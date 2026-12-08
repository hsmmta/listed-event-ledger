"""工作台和证据图共用的合同判断、两端引句及历史首次可用时间。"""
from src.common.replay import Replay
from src.common.storage import records
from src.extract.contracts import AMOUNT_FIELD
from src.verify.contracts import CORRECTION, amount_key


# 规则匹配由 verify.contracts 完成。这里将同一核验结果连接到图中确切的说法。
RULES = {
    "反证": ("R1", "CounterEvidence", "称已签约", "尚未签约",
           "同一事项的公司公告明确截至披露时尚未签约，与此前已签报道相冲突。"),
    "后续签署": ("R2", "SubsequentSigning", "尚未签约", "称已签约",
             "公告明确给出签署日，签署日晚于此前澄清日，且不晚于本次公告披露日。"),
    "金额更正": ("R3", "AmountCorrection", "合同金额", "合同金额更正",
             "发布者、原公告日、合同编号和原金额唯一匹配到尚未更正的旧披露。"),
}


def findings(rows):
    for row in rows:
        for link in row["核验"]:
            if link["关系"] in RULES:
                prior, new = link["依据"]
                key = (link["关系"], prior["材料"], prior["起点"], prior["终点"],
                       new["材料"], new["起点"], new["终点"])
                yield key, link


def first_available(db, rows, current, replay):
    # 后来的别名披露或人工复核也可能使两条旧说法首次匹配。
    # 只重算可能发生变化的分钟，用相同的工作台规则确认首次可见时间。
    missing = set(current)
    times = {row["发布时间"] for row in rows}
    times.update(row["接收分钟"] for row in rows if "接收分钟" in row)
    times.update(edit["处理时间"][:16] for row in rows
                 for edit in row.get("金额复核", {}).get("记录", []))
    found = {}
    earliest = {key: current[key]["依据"][1]["发布时间"] for key in current}
    for time in sorted(times):
        if not missing:
            break
        if time < min(earliest[k] for k in missing):
            continue
        for key, _ in findings(records(db, time, replay)):
            if key in missing:
                found[key] = time
                missing.remove(key)
    if missing:
        raise ValueError("核验判断无法在披露及复核历史中重现")
    return found


def original_amount(row, ref, correction):
    old = amount_key(CORRECTION.fullmatch(correction["引句"])["old"])
    previous = CORRECTION.fullmatch(ref["引句"])
    if previous and amount_key(previous["new"]) == old:
        return "合同金额更正", ref
    for match in AMOUNT_FIELD.finditer(row["正文"], ref["起点"], ref["终点"]):
        role, number, unit = match.groups()
        if role == "合同金额" and amount_key(number + unit) == old:
            return role, dict(ref, 起点=match.start(), 终点=match.end(), 引句=match[0])
    review = row.get("金额复核")
    if review and review["记录"] and amount_key(review["记录"][-1]["新值"]) == old:
        return "复核合同金额", ref
    raise ValueError(f'{row["编号"]} 缺少与更正对应的原金额说法')


def assessment_details(db, rows, replay=Replay()):
    current = dict(findings(rows))
    available = first_available(db, rows, current, replay)
    by_id = {row["编号"]: row for row in rows}
    for key, link in current.items():
        kind = link["关系"]
        code, cls, old_action, new_action, condition = RULES[kind]
        old, new = link["依据"]
        if code == "R3":
            old_action, old = original_amount(by_id[old["材料"]], old, new)
        yield {"规则": code, "类型": cls, "关系": kind, "说明": link["说明"],
               "成立条件": condition, "首次可用": available[key], "旧动作": old_action, "新动作": new_action,
               "旧依据": old, "新依据": new}
