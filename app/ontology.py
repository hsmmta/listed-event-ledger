"""工作台中的本体候选单、人工审批记录与可下载截面。"""
from html import escape
import json

from src.common.citations import quote_anchor
from src.graph.upgrade import VERSION, candidate


def ontology_page(db, token, message=""):
    card, _ = candidate(db)
    release = db.execute("SELECT revision, delta FROM ontology_release WHERE version=?", (VERSION,)).fetchone()
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
             '<title>本体升级审批</title><style>body{max-width:54rem;margin:2rem auto;padding:0 1rem;font:16px/1.65 system-ui;color:#182e42}'
             'blockquote{margin:.4em 0}fieldset,article{border:1px solid #c7d1da;padding:1rem;margin:.7rem 0}'
             'button,input{padding:.45em;margin:.3em}code{overflow-wrap:anywhere}</style>',
             '<a href="/#imports">返回工作台</a><h1>本体升级审批</h1>']
    if message:
        parts.append(f'<p role="status">{escape(message)}</p>')
    parts.append('<h2>V5.3 · 合同终止</h2><p>类为“合同终止说法”。说法通过“公告确认终止的合同”指向具体合同事项。</p>'
                 f'<p>{escape(card["适用条件"])}</p><p>正例「{card["正例"]}」　反例「{card["反例"]}」</p>')
    for ref in card["依据"]:
        anchor = quote_anchor(ref["材料"], ref["起点"], ref["终点"])
        label = escape(" · ".join([ref["材料"], ref["来源"], ref["归属"]]))
        references = []
        for match in ref["合同归属依据"]:
            target = quote_anchor(match["材料"], match["起点"], match["终点"])
            references.append(f'<a href="/#{target}">{escape(match["材料"])} 合同编号依据</a>')
        parts.append(f'<article><a href="/#{anchor}">{label}</a><blockquote>{escape(ref["原句"])}</blockquote>'
                     f'合同 {escape(ref["合同编号"])}　{escape(ref["事项"])}　{"　".join(references)}</article>')
    if not card["依据"]:
        parts.append('<p>当前库暂无候选原句。可在材料录入的“使用虚构样例”中导入合同终止示例。</p>')
    if release:
        delta = json.loads(release[1])
        parts.append(f'<p>当前已发布 <code>{escape(release[0])}</code></p>'
                     f'<p>业务事实新增 {delta["新增"]["事实数"]} 条，移出 {delta["移出"]["事实数"]} 条。</p>')
        for side, label in (("before", "升级前证据图"), ("after", "升级后证据图"), ("delta", "逐条变化"), ("review", "候选单和推理结果")):
            parts.append(f'<a href="/ontology?download={side}">{label}</a>　')
    elif any(ref["类型"] == "终止" for ref in card["依据"]):
        parts.append(f'<form method="post" action="/ontology"><fieldset><legend>人工审批</legend>'
                     f'<input type="hidden" name="token" value="{escape(token)}">'
                     f'<input type="hidden" name="fingerprint" value="{card["审阅指纹"]}">'
                     '<label>审批人 <input name="reviewer" required></label><label>意见 <input name="reason" required></label>'
                     '<button name="decision" value="批准">批准并运行 HermiT</button>'
                     '<button name="decision" value="拒绝">拒绝候选</button></fieldset></form>')
    parts.append('<h2>审批记录</h2>')
    for when, who, decision, reason, checks in db.execute(
            "SELECT reviewed,reviewer,decision,reason,checks FROM ontology_reviews ORDER BY id DESC"):
        result = json.loads(checks)
        detail = result.get("原因") or ("HermiT 一致性通过，推导终止说法 %d 条。" % len(result["终止说法"]) if "终止说法" in result else "")
        parts.append(f'<p>{escape(" · ".join((when, who, decision, reason)))} {escape(detail)}</p>')
    return "".join(parts) + "</html>"


def download(db, side):
    fields = {"before": "before_graph", "after": "after_graph", "delta": "delta"}
    if side == "review":
        row = db.execute("""SELECT candidate, reviewed, reviewer, reason, checks FROM ontology_reviews r
                            JOIN ontology_release s ON s.review_id=r.id WHERE version=?""", (VERSION,)).fetchone()
        if row:
            return (json.dumps(dict(候选单=json.loads(row[0]), 时间=row[1], 审批人=row[2],
                                    意见=row[3], 校验=json.loads(row[4])), ensure_ascii=False, indent=2),
                    "application/json", "V5.3-review.json")
    if side in fields:
        row = db.execute(f"SELECT {fields[side]} FROM ontology_release WHERE version=?", (VERSION,)).fetchone()
        if row:
            mime, suffix = ("application/json", "json") if side == "delta" else ("text/turtle", "ttl")
            return row[0], mime, f"V5.3-{side}.{suffix}"
    raise ValueError("找不到该发布产物")
