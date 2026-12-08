from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

from src.common.storage import link_document, stamp
from src.extract.contracts import extract
from src.extract.earnings import extract_earnings

REQUIRED = ("编号", "发布时间", "来源", "正文")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "ontology" / "ledger.ttl"


def ontology_revision(db=None):
    if db is not None:
        active = db.execute("SELECT revision FROM ontology_release ORDER BY review_id DESC LIMIT 1").fetchone()
        if active:
            return active[0]
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    version = re.search(r'owl:versionInfo\s+"([^"]+)"', schema)
    if not version:
        raise ValueError("本体缺少 owl:versionInfo")
    return version[1] + " / sha256:" + sha256(schema.encode()).hexdigest()


def import_row(db, row):
    if not isinstance(row, dict):
        raise ValueError("该项应为包含材料字段的对象")
    missing = [k for k in REQUIRED if not isinstance(row.get(k), str) or not row[k].strip()]
    if missing:
        raise ValueError("需要填写非空文本的字段为" + "、".join(missing))
    key, published, source, body = (row[k].strip() for k in REQUIRED)
    try:
        published = stamp(published)
    except ValueError:
        raise ValueError("披露时间无效，请填写有效的 YYYY-MM-DD HH:MM 日期时间") from None
    # 与原工作库共用去重口径，获取时间和批次信息不参与比对。
    fp = sha256(json.dumps([published, source, body], ensure_ascii=False).encode()).hexdigest()
    prior = db.execute("SELECT fingerprint,id FROM documents WHERE id=?", (key,)).fetchone()
    if prior is None:
        # 该编号也可能在先前批次作为同一份材料的别名出现过。
        prior = db.execute("""SELECT fingerprint,matched_id FROM intake_items WHERE submitted_id=?
                              AND status IN ('新增','重复') LIMIT 1""", (key,)).fetchone()
    if prior and prior[0] != fp:
        return "冲突待核", fp, prior[1], "编号已有不同内容，请核查版本"
    matched = db.execute("SELECT id FROM documents WHERE fingerprint=?", (fp,)).fetchone()
    if matched:
        return "重复", fp, matched[0], ""
    result = extract_earnings(source, body, row.get("位置映射")) or extract(source, body)
    db.execute("INSERT INTO documents VALUES(?,?,?,?,?,?)",
               (key, published, source, body, fp, json.dumps(result, ensure_ascii=False)))
    link_document(db, key, result)
    return "新增", fp, key, ""


def ingest_batch(db, rows, *, only=None, origin="程序导入", outer_transaction=False):
    if not isinstance(rows, list):
        raise ValueError("需要材料数组，或含“材料”数组的对象")
    if only is not None and not 1 <= only <= len(rows):
        raise ValueError(f"重试序号 {only} 超出范围，批次共有 {len(rows)} 项")
    counts = dict.fromkeys(["新增", "重复", "失败"], 0)
    errors = []
    selected = enumerate(rows, 1) if only is None else [(only, rows[only - 1])]
    if outer_transaction and not db.in_transaction:
        raise ValueError("采集批次必须在外层事务内登记")
    with nullcontext() if outer_transaction else db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        received = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        ontology = ontology_revision(db)
        batch_id = db.execute("INSERT INTO intake_batches(received,origin,ontology) VALUES(?,?,?)",
                              (received, origin, ontology)).lastrowid
        before = None
        try:
            from src.graph.evidence import snapshot_graph
            from src.graph.changes import compare
            before = snapshot_graph(db)
        except ModuleNotFoundError as exc:
            if exc.name != "rdflib":
                raise
            changes = {"状态": "未计算", "原因": "缺少 RDFLib 图谱依赖"}
        except ValueError as exc:
            changes = {"状态": "未计算", "原因": str(exc)}
        for index, row in selected:
            acquired = received[:16]
            fp = matched = None
            try:
                if isinstance(row, dict) and "获取时间" in row:
                    try:
                        acquired = stamp(row["获取时间"])
                    except (TypeError, ValueError):
                        acquired = None
                        raise ValueError("获取时间无效，请填写有效的 YYYY-MM-DD HH:MM 日期时间") from None
                status, fp, matched, reason = import_row(db, row)
            except (TypeError, ValueError) as exc:
                status, reason = "失败", str(exc)
            doc = row.get("编号") if isinstance(row, dict) else None
            submitted = doc.strip() if isinstance(doc, str) else None
            db.execute("INSERT INTO intake_items VALUES(?,?,?,?,?,?,?,?,?)",
                       (batch_id, index, json.dumps(row, ensure_ascii=False), acquired, fp, matched, submitted, status, reason))
            if reason:
                counts["失败"] += 1
                label = f"（{submitted}）" if submitted else ""
                errors.append(f"第{index}项{label}：{reason}")
            else:
                counts[status] += 1
        if before is not None:
            try:
                after = snapshot_graph(db) if counts["新增"] else before
                changes = compare(before, after)
            except ValueError as exc:
                changes = {"状态": "未计算", "原因": str(exc)}
        changes.update(批次=batch_id, 接收时间=received, 本体版本=ontology)
        from src.verify.batch_alerts import save_batch_alerts
        changes["预警待核"] = save_batch_alerts(db, batch_id, received) if counts["新增"] else []
        db.execute("INSERT INTO graph_changes VALUES(?,?)", (batch_id, json.dumps(changes, ensure_ascii=False)))
    return batch_id, counts, errors


def ingest(db, rows, *, only=None):
    _, counts, errors = ingest_batch(db, rows, only=only)
    return counts, errors


def batch_changes(db, batch_id):
    row = db.execute("SELECT report FROM graph_changes WHERE batch_id=?", (batch_id,)).fetchone()
    if row:
        return json.loads(row[0])
    if not db.execute("SELECT 1 FROM intake_batches WHERE id=?", (batch_id,)).fetchone():
        raise ValueError(f"找不到导入批次 {batch_id}")
    return {"批次": batch_id, "状态": "未记录", "原因": "此批次早于 V5.1，缺少入库前截面"}


def batch_record(db, batch_id):
    batch = db.execute("SELECT received,origin,ontology FROM intake_batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        raise ValueError(f"找不到导入批次 {batch_id}")
    entries = db.execute("""SELECT i.position,i.payload,i.acquired,i.fingerprint,i.matched_id,i.status,i.reason,
                                   d.fingerprint FROM intake_items i LEFT JOIN documents d ON d.id=i.matched_id
                            WHERE i.batch_id=? ORDER BY i.position""", (batch_id,))
    items = [dict(序号=i, 原始输入=json.loads(raw), 获取时间=t, 内容指纹=fp, 对照材料=doc,
                  对照指纹=prior, 处理结果=status, 原因=why)
             for i, raw, t, fp, doc, status, why, prior in entries]
    from src.verify.batch_alerts import batch_alerts
    return dict(批次=batch_id, 接收时间=batch[0], 入口=batch[1], 本体版本=batch[2],
                明细=items, 预警=batch_alerts(db, batch_id))


def replay_payload(record):
    rows = []
    for item in record["明细"]:
        row = item["原始输入"]
        if isinstance(row, dict) and "获取时间" not in row:
            row = dict(row, 获取时间=item["获取时间"])
        rows.append(row)
    return {"材料": rows}
