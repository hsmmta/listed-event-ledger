"""从同一批次入库前后的已核事实生成变化提醒，并保留发现时的证据。"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import groupby
import json
import re

from src.common.replay import Replay
from src.common.storage import records
from src.extract.termination import evidence
from src.verify.alert_rules import AMOUNT, FORECAST, STATUS, evaluate, load_policy
from src.verify.contracts import CORRECTION, amount_key


def fact(row, quote, stage, matter, **values):
    text = quote.get("原句", quote.get("引句"))
    if not text or row["正文"][quote["起点"]:quote["终点"]] != text:
        raise ValueError(f'{row["编号"]} 的预警引句无法定位')
    if "页码" in quote:
        values["页码"] = quote["页码"]
    return dict(公司=row["公司"], 事项=matter, 材料=row["编号"], 来源=row["来源"],
                来源性质=row["材料性质"], 归属已确认=True, 披露时间=row["发布时间"],
                引文=text, 起点=quote["起点"], 终点=quote["终点"], 阶段=stage, **values)


def amount_fact(row, quote):
    values = [v for v in row["金额"] if v["原文角色"] in ("合同金额", "更正后合同金额")]
    if len(values) == 1 and row["事项编号"] and not row["待复核"]:
        v, = values
        stage = "更正" if v["原文角色"] == "更正后合同金额" else "签署"
        return fact(row, quote, stage, row["事项编号"], 区间=[v["数值"]]*2, 单位=v["单位"])


def paired_changes(history):
    # 同分钟的多份前序公告无法排序，保留歧义，避免靠编号决定先后。
    prior = None
    for _, items in groupby(history, key=lambda item: item["披露时间"]):
        group = list(items)
        for current in group:
            yield prior if len(group) == 1 else None, current
        prior = group[0] if len(group) == 1 else None


def decisions(rows, policy, termination_enabled):
    watched = set(policy["关注公司"])
    by_id = {r["编号"]: r for r in rows}
    statuses = {ref["材料"]: ref for ref in evidence(rows)}
    histories = defaultdict(list)
    pairs = []
    pending = {}
    for row in rows:
        key, matter = row["编号"], row["事项编号"]
        if row["公司"] and row["公司"] not in watched:
            continue
        official = row["材料性质"] == "公告披露" and row["来源"] == row["公司"] + "公告"
        if not official or row.get("引述来源"):
            if re.search("更正|修正|暂缓|暂停履行|终止|已签约|已签署|已与", row["正文"]):
                pending[key] = "需以同主体公告核对报道、传闻或转载"
            continue
        ref = statuses.get(key)
        if ref:
            known = any(r["发布时间"] < row["发布时间"] for r in ref["合同归属依据"])
            if not ref["事项"] or not known:
                pending[key] = "缺少披露在先且唯一对应的合同归属依据"
            elif ref["类型"] == "终止" and not termination_enabled:
                pending[key] = "合同终止本体扩展尚未批准"
            else:
                histories[STATUS, row["公司"], ref["事项"]].append(
                    fact(row, ref, ref["类型"], ref["事项"]))
        elif row["待复核"] or not matter:
            if re.search("更正|修正|暂缓|暂停履行|终止", row["正文"]):
                pending[key] = "；".join(row["待复核"]) or "事项归属未确认"
        elif row.get("业绩值"):
            v = row["业绩值"]
            histories[FORECAST, row["公司"], matter].append(fact(
                row, row["说法"][0], v["阶段"], matter, 区间=[v["下限"], v["上限"]],
                单位=v["单位"], 报告期=row["报告期"], 指标=row["指标"]))
        else:
            for claim in row["说法"]:
                if claim["动作"] == "称已签约":
                    histories[STATUS, row["公司"], matter].append(fact(row, claim, "签署", matter))
            for link in row["核验"]:
                if link["关系"] == "金额更正":
                    old, new = link["依据"]
                    old_fact = amount_fact(by_id[old["材料"]], old)
                    new_fact = amount_fact(row, new)
                    if new_fact:
                        pairs.append((AMOUNT, old_fact, new_fact))
                    else:
                        pending[key] = "缺少可比的已核实合同金额"

    for (kind, _, _), history in histories.items():
        for old, new in paired_changes(history):
            if new["阶段"] in ("暂缓", "终止", "修正"):
                pairs.append((kind, old, new))
    confirmed = {}
    for kind, old, new in pairs:
        result = evaluate(kind, old, new, watched, policy)
        if result["结果"] == "提醒":
            identity = [new["公司"], new["事项"], kind,
                        [[f[k] for k in ("材料", "起点", "终点", "引文")] for f in (old, new)]]
            key = sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            confirmed[key] = dict(result, 前事实=old, 后事实=new)
        elif result["结果"] == "待核":
            pending[new["材料"]] = result["原因"]
    return confirmed, pending


def save_batch_alerts(db, batch, received):
    policy = load_policy()
    enabled = bool(db.execute("SELECT 1 FROM ontology_release WHERE version='V5.3'").fetchone())
    before, old_pending = decisions(records(db, "", Replay(batch=batch, side="before")), policy, enabled)
    rows = records(db, "")
    after, pending = decisions(rows, policy, enabled)
    # 等值换算会生成核验关系，但没有独立预警。沿已核实的等值披露回到前次变动。
    equivalent_to = {}
    for row in rows:
        for link in row["核验"]:
            if link["关系"] == "金额更正":
                old_ref, new_ref = link["依据"]
                correction = CORRECTION.fullmatch(new_ref["引句"])
                if correction and amount_key(correction["old"]) == amount_key(correction["new"]):
                    equivalent_to[new_ref["材料"]] = old_ref["材料"]
    discovered = datetime.now(timezone(timedelta(hours=8))).isoformat(sep=" ", timespec="milliseconds")
    for key, alert in sorted(after.items(), key=lambda item: item[1]["后事实"]["披露时间"]):
        if key in before:
            continue
        company, matter, kind = alert["公司"], alert["事项"], alert["规则"]
        old, new = alert["前事实"], alert["后事实"]
        predecessor = old["材料"]
        if kind == AMOUNT:
            while predecessor in equivalent_to:
                predecessor = equivalent_to[predecessor]
        prior = db.execute("SELECT id FROM alerts WHERE company=? AND matter=? AND kind=? AND new_doc=?",
                           (company, matter, kind, predecessor)).fetchone()
        previous = prior[0] if prior else None
        detail = dict(alert, 预警编号=key, 上一条预警=previous, 批次=batch,
                      接收时间=received, 发现时间=discovered, 披露时间=new["披露时间"])
        db.execute("""INSERT INTO alerts(id,batch_id,company,matter,kind,new_doc,previous_id,detail)
                      VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                   (key, batch, company, matter, kind, new["材料"], previous,
                    json.dumps(detail, ensure_ascii=False)))
    return [dict(材料=key, 原因=why) for key, why in pending.items() if old_pending.get(key) != why]


def batch_alerts(db, batch):
    # 兼容在工作台以只读连接查看尚未迁移的老库。
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='alerts'").fetchone():
        return []
    return [json.loads(row[0]) for row in db.execute(
        "SELECT detail FROM alerts WHERE batch_id=? ORDER BY rowid", (batch,))]
