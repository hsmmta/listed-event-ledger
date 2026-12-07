"""对已抽取并归属的前后事实作只读预警裁决。输入必须来自同一可见截面。"""
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

DEFAULT_POLICY = Path(__file__).resolve().parents[2] / "config/alert_rules.json"
STATUS = "合同履行变化"
AMOUNT = "合同金额更正"
FORECAST = "业绩预告修正"
UNITS = {"元": Decimal(1), "万元": Decimal(10000), "亿元": Decimal(100000000)}


def number(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("数值须为有限金额")
    return result


def load_policy(path=DEFAULT_POLICY):
    policy = json.loads(Path(path).read_text("utf-8-sig"))
    if not policy["版本"]:
        raise ValueError("规则版本缺失")
    companies = policy.get("关注公司", [])
    if not isinstance(companies, list) or not all(isinstance(c, str) and c.strip() for c in companies):
        raise ValueError("关注公司应为公司全称列表")
    for key in (STATUS, AMOUNT, FORECAST):
        rule = policy["规则"][key]
        if type(rule["启用"]) is not bool:
            raise ValueError("启用字段应为布尔值")
        if key == STATUS:
            labels = [rule["状态级别"][k] for k in ("暂缓", "终止")]
        else:
            if number(rule["升级变动百分比"]) <= 0:
                raise ValueError("升级阈值必须为正")
            labels = [rule["普通级别"], rule["升级级别"]]
        if not all(isinstance(label, str) and label.strip() for label in labels):
            raise ValueError("提醒级别缺失")
    return policy


def interval(fact):
    if not isinstance(fact["区间"], (tuple, list)) or len(fact["区间"]) != 2:
        raise ValueError("缺少上下限")
    lo, hi = fact["区间"]
    unit = UNITS[fact["单位"]]
    lo, hi = number(lo)*unit, number(hi)*unit
    if lo > hi:
        raise ValueError("区间倒置")
    return lo, hi


def evaluate(kind, old, new, watched, policy):
    """前后事实均需携带公司、事项键、阶段、材料和引文。只计算结果，不落库。"""
    base = dict(规则=kind, 版本=policy["版本"])
    def decision(status, reason, **details):
        return dict(base, 结果=status, 原因=reason, **details)

    rule = policy["规则"][kind]
    if not rule["启用"]:
        return decision("忽略", "规则已关闭")
    if not new.get("公司"):
        return decision("待核", "缺少主体")
    if new["公司"] not in watched:
        return decision("忽略", "不在关注范围")
    if not old or any(not fact.get("事项") or not fact.get("材料") or not fact.get("引文")
                      or fact.get("来源性质") != "公告披露" or fact.get("归属已确认") is not True
                      for fact in (old, new)):
        return decision("待核", "缺少可定位的前后公告或事项归属未确认")
    if old.get("公司") != new["公司"] or old["事项"] != new["事项"]:
        return decision("待核", "主体或事项不一致")
    if old["材料"] == new["材料"]:
        if old == new:
            return decision("忽略", "同一份材料重复比较")
        return decision("待核", "同一编号下事实不一致，需确认材料身份及前序披露")
    if not old.get("披露时间") or not new.get("披露时间") or old["披露时间"] >= new["披露时间"]:
        return decision("待核", "前后披露顺序不明确")
    base.update(公司=new["公司"], 事项=new["事项"], 依据=[old["材料"],new["材料"]])
    prior, current = old.get("阶段"), new.get("阶段")
    if kind == STATUS:
        if current not in ("暂缓","终止"):
            return decision("忽略", "未披露明确的暂缓或终止")
        if prior == current:
            return decision("忽略", "状态未变")
        if prior not in ("签署","暂缓","履行"):
            return decision("待核", "前序履行状态不能支持本次变化")
        return decision("提醒", "履行状态变化", 级别=rule["状态级别"][current],
                        影响量=f"{prior} → {current}", 公司影响="待评估")
    if current != ("更正" if kind == AMOUNT else "修正"):
        return decision("忽略", "不是更正或修正披露")
    if kind == FORECAST and any(not old.get(k) or old[k] != new.get(k) for k in ("报告期","指标")):
        return decision("待核", "报告期或指标不一致")
    if prior not in (("签署","更正") if kind == AMOUNT else ("预告","修正")):
        return decision("待核", "缺少可比的前序阶段")
    try:
        a,b = interval(old)
        c,d = interval(new)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return decision("待核", "金额、区间或可比单位缺失")
    if kind == AMOUNT and (a != b or c != d or min(a,c) < 0):
        return decision("待核", "合同价须为非负单值")
    if (a,b) == (c,d):
        return decision("忽略", "折合相同单位后数值未变")
    mid = (a+b)/2
    delta = (c+d)/2-mid
    pct = 100*delta/abs(mid) if mid else None
    level = (rule["升级级别"] if pct is not None and abs(pct) >= number(rule["升级变动百分比"])
             else rule["普通级别"])
    return decision("提醒", "合同金额更正" if kind == AMOUNT else "预告区间修正",
                    级别=level, 单位="万元", 下限变化=format((c-a)/10000,"f"),
                    上限变化=format((d-b)/10000,"f"), 中点或单值变化=format(delta/10000,"f"),
                    变动百分比=format(pct,".2f") if pct is not None else None,
                    公司影响="待评估")
