"""工作台问答表单，以及从时点答复到原句和公司简报的入口。"""
from datetime import datetime
from html import escape
from urllib.parse import urlencode


def research_form(rows, cutoff, token):
    scopes = sorted({(row["公司"], row["项目"]) for row in rows if row["公司"] and row["项目"]})
    companies = sorted({row["公司"] for row in rows if row["公司"]})
    end = cutoff or max(datetime.now().strftime("%Y-%m-%d %H:%M"), rows[-1]["发布时间"] if rows else "")
    choices = "".join(f'<option value="{escape(c)}"></option>' for c in companies)
    projects = "".join(f'<option data-company="{escape(c)}" value="{escape(p)}"></option>' for c, p in scopes)
    return f"""<section id="research"><h1>研究问答</h1>
<form id="ask-form" action="/ask" method="post">
<input type="hidden" name="token" value="{token}">
<div class="ask-fields"><label>研究公司<input list="companies" name="company" required></label>
<datalist id="companies">{choices}</datalist>
<label>项目、合同或材料编号<input list="projects" name="query" required></label>
<template id="project-options">{projects}</template><datalist id="projects"></datalist>
<label>披露截至<input name="until" type="datetime-local" required value="{end.replace(' ', 'T')}"></label>
<label>答复模式<select name="mode"><option value="offline">本地规则</option>
<option value="model">模型规划</option></select></label></div>
<label>研究问题<input name="question" placeholder="例如：合同金额为何变化？" required maxlength="2000"></label>
<button type="submit">查询依据</button></form><div id="ask-result" aria-live="polite"></div></section>"""


def research_result(answer, brief_start, scope=None):
    refs = {r["证据编号"]: r for r in answer["证据"]}

    def source(key):
        ref = refs[key]
        return (f'<a target="_blank" rel="noopener" href="{escape(ref["工作台定位"])}">'
                f'{escape(ref["材料"])} · {escape(ref["来源"])}</a>')

    parts = [f'<article data-intent="{escape(answer["意图"])}"><small>{escape(answer["公司"])} · '
             f'{escape(answer["检索词"])} · 截至 {escape(answer["截至"])}</small>',
             f'<h2>{escape(answer["实际提问"])}</h2><p class="ask-conclusion">{escape(answer["结论"])}</p>']
    if scope:
        clock = "系统已收到" if scope.get("clock") == "received" else "当时已公开"
        batch = f' · 批次 {int(scope["batch"])}' if scope.get("batch") else ""
        side = ("入库前" if scope.get("side") == "before" else "入库后") if batch else ""
        parts.append(f'<small>{clock}{batch}{side}</small>')
    for reason in answer["待核原因"]:
        parts.append(f'<p class="pending">待核 · {escape(reason)}</p>')
    for item in answer["候选"]:
        label = " · ".join(filter(None, (item["项目"], item["对手"], item["合同编号"] or item["事项编号"])))
        parts.append(f'<button type="button" data-choice="{escape(item["事项编号"])}">选择 {escape(label)}</button>')
    if refs:
        parts.append('<h3>局部证据图</h3><div class="relation-list">')
        for edge in answer["局部关系"]:
            left = source(edge["起点"]) if "起点" in edge else escape(edge["起点文字"])
            parts.append(f'<div class="relation"><b>{left}</b><span>— {escape(edge["关系"])} →</span>'
                         f'<b>{source(edge["终点"])}</b><small>{escape(edge.get("时间", ""))}</small></div>')
        if not answer["局部关系"]:
            for key in refs:
                parts.append(f'<div class="relation"><b>{source(key)}</b><span>→ 本篇证据</span>'
                             f'<span>{escape(refs[key]["原句"])}</span></div>')
        parts.append("</div><h3>原文依据</h3>")
        for key, ref in refs.items():
            parts.append(f'<blockquote>{escape(ref["原句"])}</blockquote><p>{source(key)} · '
                         f'{escape(ref["披露时间"])} · 第 {ref["起点"] + 1} 至 {ref["终点"]} 字</p>')
    if brief_start and refs and not answer["候选"]:
        params = dict(company=answer["公司"], start=brief_start, end=answer["截至"], **(scope or {}))
        parts.append(f'<p><a target="_blank" rel="noopener" href="/brief?{escape(urlencode(params))}">查看同一时点公司简报</a>'
                     f'　<a href="/brief?{escape(urlencode(dict(params, download=1)))}">下载公司简报</a></p>')
    steps = " → ".join(step["工具"] for step in answer["调用记录"])
    if steps:
        parts.append(f'<details><summary>工具调用记录</summary><p>{escape(steps)}</p></details>')
    return "".join(parts) + "</article>"
