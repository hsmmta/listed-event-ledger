"""采集授权来源；原件按内容存储，批次、游标和来源记录一起提交。"""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile
from time import sleep, time

from src.common.storage import initialize, stamp
from src.ingest.materials import ingest_batch
from src.verify.amount_review import DEFAULT_DB

ROOT = Path(__file__).resolve().parents[2]
LOCAL_CONFIG = Path("data/interim/collection.json")
QUERY = "所跟踪上市公司的合同签署、履行、暂缓、终止、澄清、更正及业绩变化"
DDL = """
CREATE TABLE IF NOT EXISTS collect_source(
 name TEXT PRIMARY KEY, cursor TEXT, generation INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL, message TEXT NOT NULL, success TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS collect_item(
 key TEXT PRIMARY KEY, digest TEXT NOT NULL, payload TEXT NOT NULL,
 batch INTEGER NOT NULL REFERENCES intake_batches(id), score REAL NOT NULL,
 route TEXT NOT NULL, investigation TEXT);
CREATE TABLE IF NOT EXISTS collect_backoff(name TEXT PRIMARY KEY, until_epoch INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS collect_score(key TEXT PRIMARY KEY, score REAL NOT NULL);
"""
DIRECT = re.compile(r"更正|澄清|業績預告|本合同已(?:经)?终止|本合同暂缓履行|正式签署|业绩预告")
UNCERTAIN = re.compile(r"据悉|传闻|或将|消息人士|知情人士|尚待核实|可能终止|或已终止")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value):
    return sha256(value if isinstance(value, bytes) else dumps(value).encode()).hexdigest()


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(sep=" ", timespec="seconds")[:19]


def load_config(root, demo=False):
    local = Path(root) / LOCAL_CONFIG
    if not demo and local.is_file():
        return json.loads(local.read_text(encoding="utf-8-sig"))
    if demo:
        return {"query": QUERY, "watch": ["澄浦公司"], "sources": [
            {"name": "合同采集演示", "type": "local", "path": "data/examples/V5.4-采集演示.json"}]}
    return {"query": QUERY, "sources": [
        {"name": "证交所每日重大讯息", "type": "twse", "watch": ["2330","2317","2454","2308","5706"]},
        {"name": "本地材料投递", "type": "local", "path": "data/raw/inbox"}]}


def raw_path(root, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("原件指纹无效")
    return Path(root) / "data/raw/collection" / digest[:2] / digest


def archive(root, digest, raw):
    target = raw_path(root, digest)
    if target.exists():
        if sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError("已保存原件与指纹不一致")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as file:
        temporary = Path(file.name)
        file.write(raw)
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def dashboard(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='collect_item'").fetchone():
        return {"材料": [], "信源": []}
    items = []
    for payload, result in db.execute("SELECT payload,investigation FROM collect_item ORDER BY batch DESC,rowid DESC"):
        items.append({**json.loads(payload), "查证": json.loads(result) if result else None})
    sources = [dict(zip(("平台", "状态", "说明", "上次成功"), row))
               for row in db.execute("SELECT name,status,message,success FROM collect_source ORDER BY name")]
    return {"材料": items, "信源": sources}


def route_for(item):
    text = item["标题"] + " " + item["正文"]
    if UNCERTAIN.search(text):
        return "待查证"
    if DIRECT.search(text) and (item["来源"].endswith("公告") or item.get("类型") == "公司公告"):
        return "规则核验"
    return "相关性排序"


def prepare(db, source, items, watch, root, query, model):
    from src.ingest.ranking import rank
    rows, missing, seen = [], {}, set()
    ignored = 0
    for item in items:
        body = item["正文"]
        # 清洗只用于检索排序，入库正文保留定位偏移。
        text = item["标题"] + "\n" + body
        scope = " ".join((text, item["来源"], str(item.get("股票代码", ""))))
        matches = [word for word in watch if
                   (word == str(item["股票代码"]) if item.get("股票代码") and re.fullmatch(r"[0-9.]+(?:SH|SZ|BJ)?", word)
                    else word.casefold() in scope.casefold())]
        if watch and not matches:
            ignored += 1
            continue
        for field in ("编号", "发布时间", "来源", "正文"):
            if not isinstance(item[field], str) or not item[field].strip():
                raise ValueError(f"采集材料缺少{field}")
        stamp(item["发布时间"])
        digest = fingerprint(item["原件"])
        key = fingerprint([source, item["地址"], item["编号"], item["来源"], item["发布时间"], item["标题"], digest, body])
        if key in seen or db.execute("SELECT 1 FROM collect_item WHERE key=?", (key,)).fetchone():
            ignored += 1
            continue
        seen.add(key)
        archive(root, digest, item["原件"])
        clean = re.sub(r"\s+", " ", text).strip()
        route = route_for(item)
        score_key = fingerprint([query, str(model or "规则-V5.4"), clean])
        cached = db.execute("SELECT score FROM collect_score WHERE key=?", (score_key,)).fetchone()
        if route == "规则核验":
            cached = (1.0,)
        if not cached:
            missing[score_key] = clean
        row = {k: v for k, v in item.items() if k != "原件"}
        row.update(采集入口=source, 平台=item.get("平台") or source, 原件指纹=digest, 发现时间=item.get("发现时间") or now(),
                   公司=next(iter(matches), ""), 排序器="规则直通" if route == "规则核验" else str(model or "规则"),
                   规则版本="V5.4", 分流=route)
        rows.append((key, row, score_key, cached))
    scores = rank(query, list(missing.values()), model=model) if missing else []
    if len(scores) != len(missing) or any(not math.isfinite(float(s)) for s in scores):
        raise ValueError("排序器未返回全部材料的有效分数")
    return rows, dict(zip(missing, map(float, scores))), ignored


def save_batch(db, name, generation, cursor, rows, scores, ignored):
    with db:
        db.execute("BEGIN IMMEDIATE")
        actual = db.execute("SELECT generation FROM collect_source WHERE name=?", (name,)).fetchone()
        if (actual[0] if actual else 0) != generation:
            return {"跳过": "其他采集运行已更新该信源"}
        batch = None
        counts = Counter()
        if rows:
            payloads = [dict(row, 获取时间=row["发现时间"][:16]) for _, row, _, _ in rows]
            batch, _, _ = ingest_batch(db, payloads, origin="采集 · " + name, outer_transaction=True)
            results = db.execute("SELECT status,reason,matched_id FROM intake_items WHERE batch_id=? ORDER BY position", (batch,))
            for (key, row, cache_key, cached), (status, reason, matched) in zip(rows, results):
                score = cached[0] if cached else scores[cache_key]
                route = status if status != "新增" else row["分流"]
                row.update(得分=score, 分流=route, 批次=batch, 入库时间=now(), 处理结果=status,
                           原因=reason, 对照材料=matched)
                db.execute("INSERT INTO collect_item VALUES(?,?,?,?,?,?,NULL)",
                           (key, row["原件指纹"], dumps(row), batch, score, route))
                counts[status] += 1
            db.executemany("INSERT OR IGNORE INTO collect_score VALUES(?,?)", scores.items())
        message = f"登记 {len(rows)} 份，已见或范围外 {ignored} 份"
        db.execute("""INSERT INTO collect_source VALUES(?,?,?,'成功',?,?)
          ON CONFLICT(name) DO UPDATE SET cursor=excluded.cursor,generation=excluded.generation,
          status=excluded.status,message=excluded.message,success=excluded.success""",
                   (name, dumps(cursor), generation + 1, message, now()))
    return {"批次": batch, "忽略": ignored, **counts}


def link_reposts(db):
    """只有点名原发布者、正文逐字相同、原稿唯一且披露更早时才复用分析。"""
    rows = [(key, json.loads(data)) for key, data in db.execute(
        "SELECT key,payload FROM collect_item WHERE route IN ('待查证','相关性排序','规则核验','转引原稿')")]
    sources = {}
    for _, row in rows:
        sources.setdefault((row["来源"], row["正文"].strip()), []).append(row)
    with db:
        for key, row in rows:
            cited = re.fullmatch(r"(?:转载自|转引)(.{1,40}?)报道[：:]\s*(.+)", row["正文"].strip(), re.S)
            if not cited:
                continue
            originals = [r for r in sources.get((cited[1], cited[2].strip()), [])
                         if r["发布时间"] < row["发布时间"]]
            if len(originals) == 1:
                row.update(分流="转引原稿", 原稿=originals[0]["编号"], 原因="明确转引，正文与更早的原稿逐字一致")
            elif row["分流"] == "转引原稿":
                row.update(分流=route_for(row), 原因="出现多个可能的原稿，重新核查")
                row.pop("原稿", None)
            else:
                continue
            db.execute("UPDATE collect_item SET route=?,payload=? WHERE key=?", (row["分流"], dumps(row), key))


def apply_model(db, root, names, query, model):
    """先提交材料，再给当前信源积压的候选打分。失败时下一轮继续。"""
    from src.ingest.ranking import rank
    slots = ",".join("?" for _ in names)
    rows = db.execute(f"""SELECT key,payload FROM collect_item WHERE route IN ('待查证','相关性排序')
        AND json_extract(payload,'$.采集入口') IN ({slots})""", names)
    revision = fingerprint([query, str(model)])
    jobs, inputs, scores = [], {}, {}
    for key, payload in rows:
        row = json.loads(payload)
        if row.get("排序签名") == revision:
            continue
        text = re.sub(r"\s+", " ", row["标题"] + " " + row["正文"]).strip()
        cache = fingerprint([revision, text])
        prior = db.execute("SELECT score FROM collect_score WHERE key=?", (cache,)).fetchone()
        if prior:
            scores[cache] = prior[0]
        else:
            inputs[cache] = text
        jobs.append((key, row, cache))
    if inputs:
        python = root / ".venv/Scripts/python.exe"
        local = root / model
        backend = str(local.resolve()) if local.is_dir() else str(model)
        if python.is_file() and python.resolve() != Path(sys.executable).resolve():
            worker = subprocess.run([str(python), "-X", "utf8", "-m", "src.ingest.ranking"],
                                    cwd=ROOT, input=dumps([query, list(inputs.values()), backend]),
                                    encoding="utf8", capture_output=True, timeout=300)
            if worker.returncode:
                raise ValueError("排序进程执行失败：" + worker.stderr[-500:])
            values = json.loads(worker.stdout)
        else:
            values = rank(query, list(inputs.values()), model=backend)
        if len(values) != len(inputs) or any(not math.isfinite(v) or not 0 <= v <= 1 for v in values):
            raise ValueError("模型返回无效分数")
        scores.update(zip(inputs, values))
    with db:
        db.executemany("INSERT OR IGNORE INTO collect_score VALUES(?,?)", scores.items())
        for key, row, cache in jobs:
            row.update(排序器=str(model), 得分=scores[cache], 排序签名=revision)
            db.execute("UPDATE collect_item SET score=?,payload=? WHERE key=?", (scores[cache], dumps(row), key))


def investigate(db, budget, names):
    """用已有只读工具回查待核材料；每轮限量，结果随材料保留。"""
    from src.research_agent import ask
    from src.research_tools import ResearchSnapshot
    runs = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        slots = ",".join("?" for _ in names)
        pending = db.execute(f"""SELECT key,payload FROM collect_item WHERE route='待查证'
            AND json_extract(payload,'$.采集入口') IN ({slots})
            AND investigation IS NULL ORDER BY score DESC,rowid LIMIT ?""", (*names, budget)).fetchall()
        for key, payload in pending:
            row = json.loads(payload)
            snapshot = ResearchSnapshot(db, now()[:16])
            current = next((r for r in snapshot.rows if r["编号"] == row["编号"]), {})
            company = current.get("公司") or row.get("公司")
            answer = (ask(snapshot, "这些报道是否同源？", company, row["编号"]) if company else
                      {"结论": "未能唯一识别公司，保留原文待核", "调用记录": []})
            db.execute("UPDATE collect_item SET investigation=? WHERE key=?", (dumps(answer), key))
            runs += bool(company)
    return runs


def collect(db, config, *, root, model=None):
    from src.ingest.feeds import RateLimited, fetch
    root = Path(root)
    initialize(db)
    db.executescript(DDL)
    if not isinstance(config, dict):
        raise ValueError("采集配置需要 JSON 对象")
    query = config.get("query", QUERY)
    model = model or config.get("model")
    watch = config.get("watch", [])
    sources = config.get("sources")
    budget = config.get("agent_budget", 3)
    if not isinstance(query, str) or not query.strip() or not isinstance(watch, list) or not all(isinstance(w,str) and w.strip() for w in watch):
        raise ValueError("需要跟踪问题和公司名称或代码列表")
    if not isinstance(sources, list) or not sources or not isinstance(budget, int) or not 0 <= budget <= 50:
        raise ValueError("需要信源列表；每轮查证预算为 0 至 50")
    if any(not isinstance(s, dict) or not isinstance(s.get("name"), str) or not s["name"].strip()
           or not isinstance(s.get("type"), str) for s in sources):
        raise ValueError("每个信源都需要名称 name 和类型 type")
    names = [s["name"] for s in sources]
    if len(set(names)) != len(names):
        raise ValueError("信源名称须唯一")
    summary = dict(新增=0, 重复=0, 冲突待核=0, 忽略=0, 错误=[], 批次=[], 模型=str(model or "规则"))
    for source in sources:
        name = source["name"]
        backoff = db.execute("SELECT until_epoch FROM collect_backoff WHERE name=?", (name,)).fetchone()
        if backoff and backoff[0] > time():
            summary["错误"].append(name + " · 信源限流，等待重试窗口")
            continue
        state = db.execute("SELECT cursor,generation FROM collect_source WHERE name=?", (name,)).fetchone()
        cursor, generation = (json.loads(state[0]) if state[0] else None, state[1]) if state else (None, 0)
        try:
            source = dict(source)
            if source["type"] == "local":
                local = root / source["path"]
                if source["path"] == "data/raw/inbox":
                    local.mkdir(parents=True, exist_ok=True)
                source["path"] = str(local)
            selected_watch = source.get("watch", watch)
            if not isinstance(selected_watch, list) or not all(isinstance(w,str) and w.strip() for w in selected_watch):
                raise ValueError("信源的 watch 必须为公司名或代码数组")
            scope_key = fingerprint([source, selected_watch])
            previous = cursor["value"] if cursor and cursor["scope"] == scope_key else None
            items, next_cursor = fetch(source, previous)
            rows, scores, ignored = prepare(db, name, items, selected_watch, root, query, None)
            result = save_batch(db, name, generation, {"scope": scope_key, "value": next_cursor}, rows, scores, ignored)
            if result.get("批次"):
                summary["批次"].append(result["批次"])
            for k in ("新增","重复","冲突待核","忽略"):
                summary[k] += result.get(k, 0)
        except Exception as exc:
            message = f"{type(exc).__name__}：{exc}"
            summary["错误"].append(f"{name} · {message}")
            with db:
                if isinstance(exc, RateLimited):
                    db.execute("INSERT OR REPLACE INTO collect_backoff VALUES(?,?)", (name, int(time()) + exc.seconds))
                db.execute("""INSERT INTO collect_source(name,status,message) VALUES(?,'失败',?)
                    ON CONFLICT(name) DO UPDATE SET status='失败',message=excluded.message
                    WHERE collect_source.generation=?""", (name, message, generation))
    link_reposts(db)
    if model:
        try:
            apply_model(db, root, names, query, model)
        except (ValueError, RuntimeError, OSError, ImportError, subprocess.SubprocessError) as exc:
            summary["错误"].append(f"千问排序失败，材料及规则得分已保存，下次运行可重试：{exc}")
    summary["查证调用"] = investigate(db, budget, names) if budget else 0
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--config", type=Path)
    group.add_argument("--demo", action="store_true")
    parser.add_argument("--model", help="本地千问排序模型路径")
    parser.add_argument("--interval", type=int, metavar="秒", help="周期执行，默认只运行一次")
    args = parser.parse_args()
    if args.interval is not None and args.interval < 60:
        parser.error("轮询间隔至少 60 秒，按信源额度配置")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    while True:
        config = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else load_config(ROOT, args.demo)
        with sqlite3.connect(args.db, timeout=60) as db:
            result = collect(db, config, root=ROOT, model=args.model)
        db.close()
        print(dumps(result), flush=True)
        if not args.interval:
            return int(bool(result["错误"]))
        sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
