"""预警回看与研究员处置。原始触发证据和后续处置分别保存。"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import re

from src.common.replay import Replay
from src.common.storage import records


STATES = {"确认": "已确认", "标记误报": "误报", "撤销": "已撤销"}
ALLOWED = {"待处理": set(STATES), "已确认": {"撤销"}}


class AlertConflict(ValueError):
    """表单版本过期或当前状态已经不允许再次执行该操作。"""


class AlertNotFound(LookupError, ValueError):
    """当前时间和批次范围内没有该提醒。"""


def has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def _alerts(db, until, replay, company="", status="", alert_id=""):
    if not has_table(db, "alerts"):
        return []
    cutoff = replay.cutoff(until)
    conditions, params = [], []
    if company:
        conditions.append("a.company=?")
        params.append(company)
    if alert_id:
        conditions.append("a.id=?")
        params.append(alert_id)
    if replay.batch:
        conditions.append("a.batch_id<=?")
        params.append(replay.batch - int(replay.side == "before"))
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    history = defaultdict(list)
    if has_table(db, "alert_actions"):
        sql = """SELECT h.alert_id,h.revision,h.action,h.actor,h.reason,h.acted,h.last_batch,h.evidence
                 FROM alert_actions h JOIN alerts a ON a.id=h.alert_id"""
        for key, revision, action, actor, why, at, last_batch, raw in db.execute(
                sql + where + " ORDER BY h.alert_id,h.revision", params):
            # 处置发生在 last_batch 提交之后，即使在同一分钟也不能出现在其前后截面。
            if (replay.batch and last_batch >= replay.batch) or (cutoff and at[:16] > cutoff):
                continue
            evidence = json.loads(raw)
            if cutoff and evidence.get("依据披露时间", "") > cutoff:
                continue
            history[key].append(dict(修订号=revision, 操作=action, 状态=STATES[action], 时间=at,
                                     处理人=actor, 原因=why, **evidence))
    result = []
    for key, raw in db.execute("SELECT a.id,a.detail FROM alerts a" + where, params):
        item = json.loads(raw)
        discovery = item["发现时间"][:16]
        if cutoff and item["披露时间"] > cutoff:
            continue
        # 入库后截面包含本事务的结果。若计算跨分钟，收件分钟可能早于发现分钟。
        # 用户另填的时点仍然约束发现时间。
        discovery_cutoff = (until if replay.batch == item["批次"] and replay.side == "after" else cutoff)
        if discovery_cutoff and discovery > discovery_cutoff:
            if replay.clock == "received":
                continue
            item.update(接收时间="", 发现时间="", 批次=None)
        actions = history[key]
        current = actions[-1]["状态"] if actions else "待处理"
        if not status or current == status:
            result.append(dict(item, 状态=current, 修订号=actions[-1]["修订号"] if actions else 0,
                               处理历史=actions))
    time_field = "发现时间" if replay.clock == "received" else "披露时间"
    return sorted(result, key=lambda row: (row[time_field], row["预警编号"]), reverse=True)


def list_alerts(db, until="", replay=Replay(), *, company="", status=""):
    return _alerts(db, until, replay, company, status)


def get_alert(db, alert_id, until="", replay=Replay()):
    rows = _alerts(db, until, replay, alert_id=alert_id) if alert_id else []
    if not rows:
        raise AlertNotFound("当前截面找不到这条预警")
    return rows[0]


def _retraction(db, alert, document, quote):
    if not document or not quote:
        raise ValueError("撤销需填写后续公告编号和支持撤销的原文")
    row = next((r for r in records(db, "") if r["编号"] == document), None)
    if not row or row["公司"] != alert["公司"] or row["来源"] != alert["公司"] + "公告" or (
            row["材料性质"] != "公告披露" or row.get("引述来源") or row["发布时间"] <= alert["披露时间"]):
        raise ValueError("撤销依据须为同一公司在触发公告之后披露的公告")
    if row["事项编号"] != alert["事项"]:
        # 撤回公告可能只有一条澄清语句，缺少原合同的对手与项目。
        # 此时要求引句明确点名本次触发公告，且不能已归属其他事项。
        ref = re.escape(alert["后事实"]["材料"])
        cited = re.search(r"(?:公告(?:编号)?[（(：:\s]*" + ref + r"(?![\w-])|(?<![A-Za-z0-9_-])"
                          + ref + r"(?:号)?公告)", quote)
        if row["事项编号"] or not cited:
            raise ValueError("撤销公告须对应同一事项，或在撤销引句中明确引用触发公告编号")
    start = row["正文"].find(quote)
    if start < 0 or row["正文"].find(quote, start + 1) >= 0:
        raise ValueError("撤销引句须能在依据公告中唯一定位")
    return dict(依据材料=document, 依据披露时间=row["发布时间"], 引文=quote, 起点=start, 终点=start+len(quote))


def act_on_alert(db, alert_id, action, revision, reviewer, reason="", document="", quote=""):
    reviewer, reason = reviewer.strip(), reason.strip()
    if not reviewer or len(reviewer) > 80:
        raise ValueError("请填写处理人（最多 80 字）")
    if action not in STATES:
        raise ValueError("未知的预警操作")
    if (action in ("撤销", "标记误报") and not reason) or len(reason) > 1000:
        raise ValueError("请填写处理原因（最多 1000 字）")
    with db:
        db.execute("BEGIN IMMEDIATE")
        alert = get_alert(db, alert_id)
        if alert["修订号"] != revision:
            raise AlertConflict("预警状态已经变更，请刷新后核对")
        if action not in ALLOWED.get(alert["状态"], ()):
            raise AlertConflict("预警当前状态不支持该操作")
        evidence = dict(依据材料="", 引文="", 起点=None, 终点=None)
        if action == "撤销":
            evidence = _retraction(db, alert, document.strip(), quote.strip())
        at = datetime.now(timezone(timedelta(hours=8))).isoformat(sep=" ", timespec="milliseconds")
        db.execute("""INSERT INTO alert_actions(alert_id,revision,action,actor,reason,acted,last_batch,evidence)
                      VALUES(?,?,?,?,?,?,(SELECT coalesce(max(id),0) FROM intake_batches),?)""",
                   (alert_id, revision+1, action, reviewer, reason, at, json.dumps(evidence, ensure_ascii=False)))
        return get_alert(db, alert_id)
