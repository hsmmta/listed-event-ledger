"""预警列表、原文对照和人工处置页面。"""
from html import escape
import json
import re
from urllib.parse import urlencode

from src.common.replay import Replay
from src.common.storage import stamp
from src.verify.alert_center import STATES, get_alert, list_alerts


def link(params):
    query = urlencode({k: v for k, v in params.items() if v})
    return "/alerts" + ("?" + escape(query) if query else "")


def hidden(name, value):
    return f'<input type="hidden" name="{name}" value="{escape(str(value))}">'


def options(pairs, selected):
    return "".join(f'<option value="{escape(value)}"{" selected" if value == selected else ""}>'
                   f'{escape(label)}</option>' for value, label in pairs)


def quantity(fact):
    interval = fact.get("区间")
    if interval is None:
        return fact["阶段"]
    low, high = interval
    return (str(low) if low == high else f"{low}～{high}") + fact["单位"]


def filters(company, status, until, replay):
    statuses = ["待处理", *STATES.values()]
    fields = [f'<label>公司全称<input name="company" value="{escape(company)}" placeholder="全部公司"></label>',
              '<label>处理状态<select name="status">' + options([("", "全部状态")]
              + [(v, v) for v in statuses], status) + '</select></label>',
              '<label>回看口径<select name="clock">' + options(
                  [("public", "当时已公开"), ("received", "系统已收到")], replay.clock) + '</select></label>',
              '<label>截至时间<input type="datetime-local" name="until" value="'
              + escape(until.replace(" ", "T")) + '"></label>']
    if replay.batch:
        fields += [hidden("batch", replay.batch), hidden("side", replay.side)]
    return ('<form class="filters" method="get" action="/alerts">' + "".join(fields) +
            '<button>应用筛选</button><a href="/alerts">重置</a></form>')


def ledger(items, scope):
    if not items:
        return '<p class="empty">当前范围没有预警。可调整公司、处理状态或截至时间。</p>'
    rows = []
    for a in items:
        href = link(dict(scope, id=a["预警编号"]))
        rows.append(f'<tr><td><a href="{href}">{escape(a["公司"])}</a><small>{escape(a["规则"])}</small></td>'
                    f'<td>{escape(quantity(a["前事实"]))} → {escape(quantity(a["后事实"]))}</td>'
                    f'<td>{escape(a["级别"])}</td><td><span class="badge">{escape(a["状态"])}</span></td>'
                    f'<td>{escape(a["披露时间"])}</td><td><a href="{href}">查看详情</a></td></tr>')
    headings = "".join(f"<th>{s}</th>" for s in ("公司与事项变化", "前后值", "级别", "处理状态", "披露时间", ""))
    return (f'<div class="table-wrap"><table><caption>{len(items)} 条预警</caption>'
            f'<thead><tr>{headings}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def evidence_card(fact, label, anchor):
    page = f" · 第{fact['页码']}页" if type(fact.get("页码")) is int else ""
    return (f'<article class="fact"><small>{label} · {escape(fact["阶段"])}</small>'
            f'<h3>{escape(quantity(fact))}</h3><blockquote>{escape(fact["引文"])}</blockquote>'
            f'<p>{escape(fact["来源"])} · {escape(fact["材料"])}<br>{escape(fact["披露时间"])}</p>'
            f'<a href="#{anchor}">定位公告原文{page}</a></article>')


def public_pdf(db, key, page):
    if type(page) is not int:
        return ""
    record = db.execute("SELECT payload FROM intake_items WHERE matched_id=? AND status='新增' LIMIT 1",
                        (key,)).fetchone()
    if not record:
        return ""
    payload = json.loads(record[0])
    entry = payload.get("公开原件")
    if not isinstance(entry, dict):
        return ""
    url = entry.get("来源地址")
    if not isinstance(url, str) or not re.fullmatch(
            r"https://static\.cninfo\.com\.cn/finalpage/[0-9-]+/[0-9]+\.PDF", url):
        return ""
    return (f'<p>公告编号 {escape(str(entry.get("公告编号", "")))} · '
            f'<a href="{escape(url)}#page={page}">查看公开 PDF 第{page}页</a><br>'
            f'本地原件 {escape(str(entry.get("PDF", "")))}<br>'
            f'{escape(str(payload.get("时间口径", "")))}</p>')


def source(db, key, quote, start, end, anchor, page=None):
    row = db.execute("SELECT body,source,published FROM documents WHERE id=?", (key,)).fetchone()
    if not row or row[0][start:end] != quote:
        return f'<p id="{anchor}">{escape(key)} 的引文位置待核。</p>'
    body, publisher, published = row
    return (f'<article class="source"><h3>{escape(key)} · {escape(publisher)}</h3><small>{escape(published)}</small>'
            f'{public_pdf(db, key, page)}<p>{escape(body[:start])}<mark id="{anchor}">{escape(body[start:end])}</mark>'
            f'{escape(body[end:])}</p></article>')


def actions(a, token):
    if a["状态"] not in ("待处理", "已确认"):
        return ""
    common = (hidden("id", a["预警编号"]) + hidden("token", token) + hidden("revision", a["修订号"])
              + '<label>处理人<input required name="reviewer" maxlength="80"></label>')
    forms = []
    if a["状态"] == "待处理":
        forms.append('<form method="post" action="/alerts">' + common +
                     '<label>处理说明（标记误报时必填）<textarea name="reason" rows="2" maxlength="1000"></textarea></label>'
                     '<button name="action" value="确认">确认提醒</button> '
                     '<button class="secondary" name="action" value="标记误报">标记误报</button></form>')
    forms.append('<details><summary>依据后续公告撤销提醒</summary><form method="post" action="/alerts">' + common +
                 '<label>后续公告编号<input required name="document"></label>'
                 '<label>后续公告原文引句<textarea required name="quote" rows="2"></textarea></label>'
                 '<label>撤销原因<textarea required name="reason" rows="2" maxlength="1000"></textarea></label>'
                 '<button class="secondary" name="action" value="撤销">撤销提醒</button></form></details>')
    return '<section><h2>处理提醒</h2>' + "".join(forms) + '</section>'


def detail(db, a, scope, token):
    facts = ((a["前事实"], "前次披露", "source-old"), (a["后事实"], "本次披露", "source-new"))
    cards = "".join(evidence_card(*item) for item in facts)
    texts = [source(db, f["材料"], f["引文"], f["起点"], f["终点"], anchor, f.get("页码")) for f, _, anchor in facts]
    parts = [f'<p><a href="{link(scope)}">← 返回预警列表</a></p>',
             f'<h1>{escape(a["公司"])} · {escape(a["规则"])}</h1>',
             f'<p><span class="badge">{escape(a["状态"])}</span>　{escape(a["级别"])}'
             f'　·　公司影响{escape(a["公司影响"])}</p>',
             '<section><h2>触发依据</h2>', f'<p>{escape(a["原因"])}　·　规则版本 {escape(a["版本"])}</p>']
    if "中点或单值变化" in a:
        diff = a["中点或单值变化"]
        pct = a.get("变动百分比")
        parts.append(f'<p>金额或区间中点变化 <b>{escape(diff)} 万元</b>　相对变化 '
                     + (escape(pct) + "%" if pct is not None else "原值为零，无法计算") + '</p>')
    parts += [f'<div class="pair">{cards}</div>', f'<p>事项编号　{escape(a["事项"])}</p>']
    for field in ("接收时间", "发现时间"):
        if a.get(field):
            parts.append(f'<p>{field}　{escape(a[field])}</p>')
    if a.get("上一条预警"):
        parts.append(f'<a href="{link(dict(scope, id=a["上一条预警"]))}">查看上一次关联提醒</a>')
    parts.append('</section><section><h2>处理历史</h2>')
    for i, entry in enumerate(a["处理历史"]):
        parts.append(f'<article><b>{escape(entry["操作"])}</b>　{escape(entry["处理人"])}'
                     f'　<small>{escape(entry["时间"])}</small>')
        if entry.get("原因"):
            parts.append(f'<p>{escape(entry["原因"])}</p>')
        if entry.get("依据材料"):
            anchor = f"review-source-{i}"
            parts.append(f'<p><a href="#{anchor}">核对撤销依据 · {escape(entry["依据材料"])}</a></p>')
            texts.append(source(db, entry["依据材料"], entry["引文"], entry["起点"], entry["终点"], anchor))
        parts.append('</article>')
    if not a["处理历史"]:
        parts.append('<p>当前时点尚无人工处理记录。</p>')
    parts.append('</section>')
    if token:
        parts.append(actions(a, token))
    parts.append('<section><h2>公告原文</h2>' + "".join(texts) + '</section>')
    return "".join(parts)


def alerts_page(db, params, token):
    replay = Replay.parse(db, params)
    raw_until = params.get("until", [""])[0].replace("T", " ")
    until = stamp(raw_until) if raw_until else ""
    cutoff = replay.cutoff(until)
    company = params.get("company", [""])[0].strip()
    status = params.get("status", [""])[0]
    if status not in ("", "待处理", *STATES.values()):
        raise ValueError("请选择有效的预警处理状态")
    scope = dict(replay.params(), until=until, company=company, status=status)
    historical = bool(cutoff or replay.params())
    home = urlencode({k: v for k, v in dict(replay.params(), until=until).items() if v})
    content = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width,initial-scale=1">'
               '<title>预警中心 · 上市公司事件追踪</title><link rel="stylesheet" href="/assets/alerts.css">'
               f'</head><body><header><nav><a href="/?{escape(home)}">事项追踪工作台</a>'
               ' <span>/</span> 预警中心</nav></header><main>']
    if historical:
        content.append(f'<p class="context">只读回看　{escape(replay.title)}　{escape(cutoff)}</p>')
    key = params.get("id", [""])[0]
    if key:
        alert = get_alert(db, key, until, replay)
        content.append(detail(db, alert, scope, None if historical else token))
    else:
        alerts = list_alerts(db, until, replay, company=company, status=status)
        content += ['<h1>预警中心</h1>', filters(company, status, until, replay), ledger(alerts, scope)]
    content.append('</main></body></html>')
    return "".join(content)
