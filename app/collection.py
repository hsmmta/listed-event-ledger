"""采集批次、原始材料和来源状态的本机工作台。"""
from hashlib import sha256
from html import escape
import json
import re
from urllib.parse import urlencode, urlsplit

from src.ingest.collect import dashboard, raw_path


def display(value):
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False, indent=2)
    return escape(str(value)) if value is not None and value != "" else "—"


def investigation_details(answer):
    reasons = "".join(f'<li>{display(reason)}</li>' for reason in answer.get("待核原因", []))
    evidence = []
    for ref in answer.get("证据", []):
        evidence.append(f'<blockquote>{display(ref.get("原句"))}<br><small>{display(ref.get("材料"))}'
                        f' · {display(ref.get("来源"))} · {display(ref.get("披露时间"))}</small></blockquote>')
    calls = len(answer.get("调用记录", []))
    return (f'<details><summary>查证结果 · {calls} 次工具调用</summary><p>{display(answer.get("结论"))}</p>'
            + (f'<h4>待核原因</h4><ul>{reasons}</ul>' if reasons else "")
            + ('<h4>原文依据</h4>' + "".join(evidence) if evidence else "") + '</details>')


def registered_original(db, root, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("原件指纹无效")
    has_registry = db.execute("SELECT 1 FROM sqlite_master WHERE name='collect_item'").fetchone()
    if not has_registry or not db.execute("SELECT 1 FROM collect_item WHERE digest=? LIMIT 1", (digest,)).fetchone():
        raise ValueError("没有登记该原件")
    data = raw_path(root, digest).read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("原件校验失败")
    return data


STYLE = """
*{box-sizing:border-box}body{margin:0;color:#203d36;background:#f4f6f2;font:15px/1.65 system-ui,sans-serif}
main,nav{max-width:1080px;margin:auto;padding:0 24px}nav{padding-top:18px}nav a,a{color:#23654e}
header,.actions,.line{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{justify-content:space-between;margin:24px 0}h1,h2,h3,p{margin:0}h1{font-size:32px}h2{font-size:21px}
section{background:white;border:1px solid #d5dfd8;margin:18px 0;padding:20px;border-radius:8px}
article{border-top:1px solid #dce4dd;margin-top:12px;padding-top:12px;overflow-wrap:anywhere}
small,.meta{color:#51665d}button{font:inherit;border:1px solid #32654e;border-radius:5px;padding:6px 12px;
color:#254f3d;background:#fff;cursor:pointer}button.primary{background:#245b46;color:#fff}
.score{color:#245b46;font-weight:700}details{margin-top:8px}summary{cursor:pointer}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f6f2;padding:10px;font:inherit}
.actions form{margin:0}section>p{margin:8px 0}[role=status]{white-space:pre-wrap;overflow-wrap:anywhere}
"""


def material_card(item, secret):
    doc_id = item["编号"]
    digest = item["原件指纹"]
    batch = item.get("批次")
    address = str(item.get("地址") or "")
    try:
        public = urlsplit(address).scheme in {"https", "http"}
    except ValueError:
        public = False
    source = (f'<a href="{escape(address)}" target="_blank" rel="noopener noreferrer">{display(address)}</a>'
              if public else display(address))
    attribution = ""
    if item.get("数据集"):
        attribution = f'<p>数据提供　{display(item["数据集"])}　{display(item.get("许可"))}</p>'
    links = []
    if batch:
        links.append(f'<a href="/batches?{urlencode({"id": batch})}">批次 {display(batch)}</a>')
    if item.get("处理结果") not in ("冲突待核", "失败"):
        params = urlencode({"askCompany": item.get("公司") or "", "askQuery": item.get("对照材料") or doc_id,
                            "until": item["发布时间"][:16], "question": "这份材料的说法能追溯到哪个出处？"})
        links.append(f'<a href="/?{escape(params)}#research">就此材料提问</a>')
    if digest:
        links.append(f'<form method="post" action="/collection/raw">{secret}'
                     f'<input type="hidden" name="digest" value="{display(digest)}"><button>下载原件</button></form>')
    investigation = item.get("查证") or {}
    findings = ""
    if investigation:
        findings = investigation_details(investigation)
    elif item.get("分流") == "待查证":
        findings = "<p>待执行查证</p>"
    score = item.get("得分")
    score_text = f"{score:.3f}" if isinstance(score, (int, float)) else "—"
    return f"""<article><div class="line"><span class="score">优先级 {score_text} · {display(item.get("分流"))}</span>
<small>{display(item.get("处理结果"))}</small></div><h3>{display(item.get("标题") or doc_id)}</h3>
<p>发布来源　{display(item.get("来源"))}　平台　{display(item.get("平台"))}　披露　{display(item.get("发布时间"))}</p>
<div class="actions">{' '.join(links)}</div>{attribution}{findings}<details><summary>查看正文与原件定位</summary>
<p>处理说明　{display(item.get("原因"))}　{display(item["原稿"]) if item.get("原稿") else ""}</p>
<p>编号 {display(doc_id)}　发现 {display(item.get("发现时间"))}　入库 {display(item.get("入库时间"))}</p>
<p>来源地址　{source}</p><p>原件指纹　<code>{display(digest)}</code></p>
<p>排序器　{display(item.get("排序器"))}　规则版本　{display(item.get("规则版本"))}</p>
<h4>位置映射</h4><pre>{display(item.get("位置映射"))}</pre>
<h4>材料正文</h4><pre>{display(item.get("正文"))}</pre></details></article>"""


def collection_page(db, token, notice="", retry=""):
    data = dashboard(db)
    secret = f'<input type="hidden" name="token" value="{escape(token)}">'

    def action(mode, label, primary=False):
        css = ' class="primary"' if primary else ""
        return (f'<form action="/collection" method="post">{secret}'
                f'<label><input name="ranker" type="checkbox" value="qwen">用本地千问排序</label> '
                f'<button name="mode" value="{mode}"{css}>{label}</button></form>')

    status = f'<p role="status">{escape(notice)}</p>' if notice else ""
    if retry in ("live", "demo"):
        status += action(retry, "重试本次采集")
    sources = []
    for source in data["信源"]:
        sources.append(f'<article><strong>{display(source["平台"])}</strong> · {display(source["状态"])}'
                       f'<p>{display(source.get("说明"))}</p><small>上次成功　{display(source.get("上次成功"))}'
                       '</small></article>')
    ordered = sorted(data["材料"], key=lambda item: item["得分"], reverse=True)
    # 问答按工作库的公司名定位，跟踪清单也可能只填写股票代码。
    for item in ordered:
        if item.get("处理结果") in ("新增", "重复"):
            found = db.execute("SELECT result FROM documents WHERE id=?",
                               (item.get("对照材料") or item["编号"],)).fetchone()
            if found:
                item["公司"] = json.loads(found[0]).get("公司") or item.get("公司")
    cards = "".join(material_card(item, secret) for item in ordered)
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>材料采集 · 上市事项研究台</title>
<style>{STYLE}</style></head><body><nav><a href="/">上市事项研究台</a>　/　材料采集</nav>
<main><header><h1>材料采集</h1><div class="actions">{action("live", "采集已配置信源", True)}
{action("demo", "导入虚构演示材料")}</div></header>{status}
<section><h2>信源状态</h2>{''.join(sources) or '<p>尚无采集记录。启动采集后可查看各信源的结果。</p>'}</section>
<section><h2>材料优先级</h2><p>规则直通的材料优先级为 1，其余材料按相关性得分排列。</p>{cards or '<p>尚无已采集材料。</p>'}</section></main></body></html>"""


def collection_notice(result):
    counts = "，".join(f"{key} {result[key]}" for key in ("新增", "重复", "冲突待核", "忽略"))
    batches = "、".join(map(str, result.get("批次", [])))
    return counts + (f"。批次 {batches}" if batches else "") + ("。" + "；".join(result["错误"]) if result["错误"] else "")
