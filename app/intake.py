"""本机导入批次及原始输入，只读查看。"""
from html import escape
import json

from src.ingest.materials import batch_changes, batch_record


def changes_panel(report):
    parts = ["<section><h2>本批图谱变化</h2>"]
    if report["状态"] != "已比较":
        return "".join(parts) + f'<p>{escape(report["状态"])} · {escape(report["原因"])}</p></section>'
    parts.append(f'<p>新增 {report["新增"]["事实数"]} 条事实，移出 {report["移出"]["事实数"]} 条事实。</p>')
    bid = int(report["批次"])
    parts.append(f'<p><a href="/?batch={bid}#graph">在全局图查看本次变化</a>　'
                 f'<a href="/?batch={bid}&amp;side=before#graph">查看入库前</a></p>')
    for direction in ("新增", "移出"):
        delta = report[direction]
        for item in delta["核验判断"]:
            parts.append(f'<h3>{direction} · {escape(item["规则"])} · {escape(item["结论"])}</h3>'
                         f'<small>按披露生效 {escape(item["生效时间"])}</small>')
            for ref in item["依据"]:
                parts.append(f'<blockquote>{escape(ref["材料"])}　{escape(ref["引句"])}</blockquote>')
        if delta["待核"]:
            parts.append(f"<details><summary>{direction}待核依据（{len(delta['待核'])}）</summary>")
            for pending in delta["待核"]:
                parts.append(f'<p>{escape(pending["对象"])} · {escape(pending["原因"])}</p>')
            parts.append("</details>")
        if delta["来源推导"]:
            parts.append(f"<details><summary>{direction}来源推导（{len(delta['来源推导'])}）</summary>")
            for source in delta["来源推导"]:
                ref = source["依据"]
                parts.append(f'<p>{escape(source["说法"])} → {escape(ref["材料"])} · {escape(ref["引句"])}</p>')
            parts.append("</details>")
    return "".join(parts) + "</section>"


def intake_page(db, batch_id=None):
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" '
             'content="width=device-width,initial-scale=1"><title>导入批次</title><style>'
             'body{max-width:900px;margin:2em auto;padding:0 1em;font:16px/1.6 system-ui;color:#183d38}'
             'article{border-top:1px solid #cad7cd;padding:1em 0}pre,code{white-space:pre-wrap;overflow-wrap:anywhere}'
             'a{color:#246757}</style><a href="/#imports">返回材料录入</a>']
    if batch_id is None:
        parts.append("<h1>导入批次</h1>")
        batches = db.execute("""SELECT b.id,b.received,b.origin,count(i.position)
                                FROM intake_batches b LEFT JOIN intake_items i ON b.id=i.batch_id
                                GROUP BY b.id ORDER BY b.id DESC""").fetchall()
        if not batches:
            parts.append("<p>尚无 V5.0 导入记录。下一次导入后可在此查看。</p>")
        for bid, received, origin, size in batches:
            parts.append(f'<article><a href="/batches?id={bid}">批次 {bid}</a> · {escape(received)} · '
                         f'{escape(origin)} · {size} 项</article>')
    else:
        record = batch_record(db, batch_id)
        parts.append(f'<p><a href="/batches">全部批次</a></p><h1>导入批次 {batch_id}</h1>')
        for key in ("入口", "接收时间", "本体版本"):
            parts.append(f'<p>{key}　<code>{escape(record[key])}</code></p>')
        parts.append(f'<a href="/batches?id={batch_id}&amp;download=1">下载可重放材料 JSON</a>')
        parts.append(changes_panel(batch_changes(db, batch_id)))
        for item in record["明细"]:
            row = item["原始输入"]
            document = str(row.get("编号", "")) if isinstance(row, dict) else ""
            published = str(row.get("发布时间", "")) if isinstance(row, dict) else ""
            parts.append(f'<article><strong>第 {item["序号"]} 项 · {escape(document)} · {item["处理结果"]}</strong>'
                         f'<p>披露 {escape(published)}　获取 {escape(item["获取时间"] or "待核")}</p>')
            if item["原因"]:
                parts.append(f'<p>{escape(item["原因"])}</p>')
            for key in ("内容指纹", "对照材料", "对照指纹"):
                if item[key]:
                    parts.append(f'<small>{key}　<code>{escape(item[key])}</code></small><br>')
            parts.append('<details><summary>查看原始输入</summary><pre>'
                         + escape(json.dumps(row, ensure_ascii=False, indent=2)) + '</pre></details></article>')
    return "".join(parts) + "</html>"
