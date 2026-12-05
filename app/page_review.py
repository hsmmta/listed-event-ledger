from html import escape
from urllib.parse import urlencode

from app.collection import STYLE


def render(token, scope, company="", claim="", mode="local", rows=(), status=""):
    hidden = "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k,v in scope.items())
    options = "".join(f'<option value="{key}" {"selected" if key==mode else ""}>{name}</option>'
                      for key,name in [("local","本机千问（优先 GPU）"),("cloud","百炼 3.7"),("rule","本地规则")])
    cards = []
    scope_label = "按系统接收时间" if scope.get("clock") == "received" else "按披露时间"
    if scope.get("batch"):
        side = "入库前" if scope.get("side") == "before" else "入库后"
        scope_label += f' · 批次 {scope["batch"]} {side}'
    for index,(p,a) in enumerate(rows):
        anchor = f"original-{index}"
        quotes = "".join(f'<blockquote>{escape(q["text"])} <a href="#{anchor}">原文 · 字符 {q["start"]}</a></blockquote>' for q in a["quotes"])
        cards.append(f'<article><h3>{escape(p["id"])} · {escape(a["label"])}</h3>'
                     f'<small>{escape(p["source"])} · {escape(p["published"])} · {escape(p["location"])}</small>'
                     f'<p>{escape(a["reason"])}</p>{quotes}<details><summary>核对该页原文</summary>'
                     f'<pre id="{anchor}">{escape(p["text"])}</pre></details></article>')
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>逐页核验</title><style>{STYLE}
    label{{display:block;margin:.7rem 0}}input,textarea,select{{font:inherit;max-width:100%}}blockquote{{white-space:pre-wrap}}</style>
    <nav><a href="/?{escape(urlencode(scope))}">返回同一时点的工作台</a></nav><main><h1>逐页核验</h1>
    <p>{escape(scope_label)} · 截至 {escape(scope.get("until") or "全部")}。核验会将选中的原文页发给已配置的研究模型；百炼排序会发送候选文本。</p>
    <form method="post" action="/page-review"><input type="hidden" name="token" value="{escape(token)}">{hidden}
    <label>公司全称、原文简称或证券代码 <input required maxlength="100" name="company" value="{escape(company)}"></label>
    <label>待核验说法（写明事项、报告期、阶段和金额）<br><textarea required maxlength="2000" name="claim" rows="3" cols="65">{escape(claim)}</textarea></label>
    <label>整题排序 <select name="ranker">{options}</select></label><button>检索并核验</button></form>
    <section><h2>逐页判断</h2><p>{escape(status)}</p>{''.join(cards)}</section></main></html>"""
