"""本机材料录入与历史查询页面。"""
import argparse
import json
import secrets
import sqlite3
import webbrowser
from contextlib import closing
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from app.dashboard import ASSETS
from app.intake import intake_page
from app.research import research_form, research_result
from src.research_agent import ask
from src.research_tools import open_snapshot
from app.brief import brief, brief_form

from app.preview import report, review_anchor
from src.common.replay import Replay
from src.common.storage import initialize, records, stamp
from src.ingest.materials import batch_record, ingest_batch, replay_payload
from src.verify.assessments import assessment_details
from src.verify.amount_review import DEFAULT_DB, correct_amount
from src.verify.alert_center import AlertConflict, act_on_alert, list_alerts

ROOT = Path(__file__).resolve().parents[1]

EXAMPLES = {
    "/termination-trial": ("V5.3-合同终止.json",),
    "/intake-trial": ("V5.0-接入批次.json",),
    "/cold-chain-trial": ("岚泽冷链试用.json",),
    "/trial-examples": ("F01-F03.json",),
    "/review-example": ("R01-金额复核.json",),
    "/examples": ("D1-D5.json", "D6-D8.json"),
    "/stage-three": ("来源与业绩.json", "E01-E05.json"),
    "/evidence-examples": ("E01-E05.json",),
    "/link-examples": ("B01-B08.json",),
}


def controls(token, cutoff, notice):
    secret = f'<input type="hidden" name="token" value="{token}">'
    return f"""
<p role="status">{escape(notice)}</p>
<section id="history"><h1>历史回看</h1><form method="get"><label>按披露时间回看（本地时间）
<input type="datetime-local" name="until" value="{escape(cutoff.replace(" ","T"))}"></label>
<button>查看该时点</button> <a href="/">查看全部</a></form></section><section id="imports"><h1>材料录入</h1><p><a href="/collection">材料采集</a>　<a href="/batches">查看导入批次与冲突记录</a>　<a href="/ontology">本体升级审批</a></p>
<details><summary>录入一份材料</summary><form method="post" action="/import">{secret}
<label>材料编号 <input name="编号" required></label><label>披露时间 <input type="datetime-local" name="发布时间" required></label>
<label>获取时间（可选，留空取本次接收时间） <input type="datetime-local" name="获取时间"></label>
<label>发布来源 <input name="来源" required></label><label>正文 <textarea rows="4" name="正文" required></textarea></label>
<button>导入并查看最新时间线</button></form></details>
<details><summary>使用虚构样例</summary><form method="post" action="/examples">{secret}
<button>导入八份公开示例</button></form>
<form method="post" action="/termination-trial">{secret}<button>导入合同终止与暂缓履行示例</button></form>
<form method="post" action="/intake-trial">{secret}<button>导入新增、重复与冲突示例</button></form>
<form method="post" action="/cold-chain-trial">{secret}<button>导入岚泽冷链试用材料</button></form>
<form method="post" action="/trial-examples">{secret}<button>导入第四阶段试用示例</button></form>
<form method="post" action="/review-example">{secret}<button>导入人工金额复核示例</button></form>
<form method="post" action="/link-examples">{secret}<button>导入多合同归并示例</button></form>
<form method="post" action="/evidence-examples">{secret}<button>导入澄清与金额更正示例</button></form>
<form method="post" action="/stage-three">{secret}<button>导入第三阶段双类型示例</button></form></details></section>"""

def brief_panel(rows, cutoff):
    form = brief_form(rows, cutoff)
    return '<section id="briefs"><h1>研究简报</h1>' + (form or "<p>导入包含公司名称的材料后可生成简报。</p>") + "</section>"


def make_server(db_path, port=0):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as db:
        initialize(db)
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def parse_request(self):
            if not super().parse_request():
                return False
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_error(403)
                return False
            return True

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/alerts":
                from app.alerts import alerts_page
                try:
                    with closing(sqlite3.connect(db_path)) as db:
                        db.execute("BEGIN")
                        page = alerts_page(db, parse_qs(url.query), token)
                    return self.html_response(page.encode())
                except LookupError:
                    return self.html_response("当前截面找不到这条预警或证据。".encode(), 404)
                except ValueError as exc:
                    return self.html_response(escape(str(exc)).encode(), 400)
            if url.path == "/assets/alerts.css":
                return self.respond((ASSETS / "alerts.css").read_bytes(), "text/css; charset=utf-8")
            if url.path == "/page-review":
                return self.page_review(parse_qs(url.query), execute=False)
            if url.path == "/collection":
                from app.collection import collection_page
                query = parse_qs(url.query)
                with closing(sqlite3.connect(db_path)) as db:
                    page = collection_page(db, token, query.get("notice", [""])[0], query.get("retry", [""])[0])
                return self.html_response(page.encode())
            if url.path == "/ontology":
                try:
                    from app.ontology import download, ontology_page
                    query = parse_qs(url.query)
                    with closing(sqlite3.connect(db_path)) as db:
                        db.execute("BEGIN")
                        if "download" in query:
                            data, mime, name = download(db, query["download"][0])
                            return self.respond(data.encode(), mime, filename=name)
                        return self.html_response(ontology_page(db, token, query.get("notice", [""])[0]).encode())
                except ValueError:
                    return self.send_error(404)
                except ModuleNotFoundError as err:
                    if err.name != "rdflib":
                        raise
                    return self.html_response("请安装 requirements-graph.txt 后刷新".encode(), 503)
            if url.path == "/batches":
                query = parse_qs(url.query)
                try:
                    batch_id = int(query["id"][0]) if "id" in query else None
                    if batch_id is not None and not 0 < batch_id <= 2**63 - 1:
                        raise ValueError("批次号无效")
                    with closing(sqlite3.connect(db_path)) as db:
                        if batch_id is not None and query.get("download") == ["1"]:
                            payload = replay_payload(batch_record(db, batch_id))
                            return self.respond(json.dumps(payload, ensure_ascii=False, indent=2).encode(),
                                                "application/json", filename=f"batch-{batch_id}.json")
                        return self.html_response(intake_page(db, batch_id).encode())
                except ValueError:
                    return self.send_error(404, "Unknown import batch")
            if url.path == "/brief":
                return self.show_brief(parse_qs(url.query))
            assets = {"/assets/cytoscape.js": "vendor/cytoscape-3.32.1.min.js",
                      "/assets/graph.js": "graph.js"}
            if url.path in assets:
                return self.respond((ASSETS / assets[url.path]).read_bytes(), "text/javascript; charset=utf-8")
            if url.path not in ("/", "/api/graph"):
                return self.send_error(404)
            query = parse_qs(url.query)
            cutoff = query.get("until", [""])[0].replace("T", " ")
            try:
                cutoff = stamp(cutoff) if cutoff else ""
            except ValueError:
                return self.send_error(400, "Invalid date")
            with closing(sqlite3.connect(db_path)) as db:
                db.execute("BEGIN")
                try:
                    replay = Replay.parse(db, query)
                    alert_scope = dict(replay.params())
                    if cutoff:
                        alert_scope["until"] = cutoff
                    cutoff = replay.cutoff(cutoff)
                except ValueError:
                    return self.send_error(400, "Invalid replay scope")
                if url.path == "/api/graph":
                    try:
                        from app.graph_view import graph_data
                        payload = graph_data(db, cutoff, replay)
                    except ModuleNotFoundError as exc:
                        if exc.name != "rdflib":
                            raise
                        payload = {"error": "图谱需要 RDFLib。在项目目录运行 python -m pip install -r requirements-graph.txt 后刷新。"}
                        return self.respond(json.dumps(payload).encode(), "application/json", 503)
                    return self.respond(json.dumps(payload, ensure_ascii=False).encode(), "application/json")
                rows = records(db, cutoff, replay)
                assessments = list(assessment_details(db, rows, replay))
                alerts = list_alerts(db, alert_scope.get("until", ""), replay)
            scope = urlencode(dict(until=cutoff, **replay.params()))
            data = report(rows, cutoff, controls(token, cutoff, query.get("notice", [""])[0]) + brief_panel(rows, cutoff)
                          + research_form(rows, cutoff, token),
                          review_token=None if cutoff or replay.params() else token, interactive=True,
                          assessments=assessments, review_url="/page-review?"+scope,
                          alert_url="/alerts" + ("?" + urlencode(alert_scope) if alert_scope else ""), alerts=alerts).encode()
            self.html_response(data)

        def page_review(self, form, execute):
            from app.page_review import render
            from src.verify.page_review import judge, shortlist, visible_pages
            try:
                until = form.get("until", [""])[0].replace("T", " ")
                with closing(sqlite3.connect(db_path)) as db:
                    db.execute("BEGIN")
                    replay = Replay.parse(db, form)
                    until = replay.cutoff(stamp(until) if until else "")
                    scope = dict(until=until, **replay.params())
                    pages = visible_pages(db, until, replay) if execute else []
                if not execute:
                    return self.html_response(render(token, scope).encode())
                company = form.get("company", [""])[0].strip()
                claim = form.get("claim", [""])[0].strip()
                mode = form.get("ranker", ["local"])[0]
                if not 0 < len(company) <= 100 or not 0 < len(claim) <= 2000 or mode not in ("local","cloud","rule"):
                    raise ValueError
                selected, label = shortlist(company, claim, pages, mode)
                rows = [(p, judge(company, claim, p)) for p in selected]
                return self.html_response(render(token, scope, company, claim, mode, rows,
                                          f"{label} · {len(rows)} 份材料，逐页判断仅供复核。").encode())
            except ValueError:
                return self.html_response("请检查公司、说法、截止时间和批次。".encode(), 400)

        def answer_question(self, form):
            try:
                params = {key: form[key][0].strip() for key in ("company", "query", "until", "question", "mode")}
                if any(not value or len(value) > 2000 for value in params.values()):
                    raise ValueError("请填写公司、事项、时点和问题，每项最多 2000 字")
                with open_snapshot(db_path, params.pop("until"), form) as snapshot:
                    result = ask(snapshot, **params, previous_intent=form.get("previous_intent", [""])[0])
                    start = next((r["发布时间"][:10] + " 00:00" for r in snapshot.rows
                                  if r["公司"] == params["company"]), None)
                html = research_result(result, start, snapshot.replay.params())
            except (KeyError, ValueError, sqlite3.Error) as exc:
                return self.html_response(f"<p>查询失败：{escape(str(exc))}</p>".encode(), 400)
            self.html_response(html.encode())

        def show_brief(self, query):
            company = query.get("company", [""])[0].strip()
            try:
                start, end = (stamp(query[key][0].replace("T", " ")) for key in ("start", "end"))
                if not company or start > end:
                    raise ValueError
            except (KeyError, ValueError):
                return self.html_response("<p>请选择公司及有效时点，比较起点须早于或等于截至时点。</p>".encode(), 400)
            with closing(sqlite3.connect(db_path)) as db:
                db.execute("BEGIN")
                try:
                    replay = Replay.parse(db, query)
                    end = replay.cutoff(end)
                    if start > end:
                        raise ValueError
                except ValueError:
                    return self.html_response("回看口径或时点无效".encode(), 400)
                data = brief(db, company, start, end, replay).encode()
            name = f"{company}-研究简报-{end[:10]}.html" if query.get("download") == ["1"] else ""
            self.html_response(data, filename=name)

        def html_response(self, data, status=200, filename=""):
            self.respond(data, "text/html; charset=utf-8", status, filename)

        def respond(self, data, content_type, status=200, filename=""):
            self.send_response(status)
            if filename:
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename, safe=""))
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.path not in ("/alerts", "/page-review", "/ask", "/import", "/amount-review", "/ontology", "/collection", "/collection/raw") and self.path not in EXAMPLES:
                return self.send_error(404)
            try:
                size = int(self.headers.get("Content-Length","0"))
            except ValueError:
                return self.send_error(400)
            if not 0 < size <= 1024*1024:
                return self.send_error(413)
            form = parse_qs(self.rfile.read(size).decode("utf-8", "replace"))
            if form.get("token") != [token]:
                return self.send_error(403)
            if self.path == "/alerts":
                if any(key in form for key in ("until", "clock", "batch", "side")):
                    return self.html_response("历史截面仅供回看，请回到当前工作库处理。".encode(), 400)
                try:
                    alert_id = form.get("id", [""])[0]
                    revision = int(form.get("revision", [""])[0])
                    with closing(sqlite3.connect(db_path)) as db:
                        act_on_alert(db, alert_id, form.get("action", [""])[0], revision,
                                     *(form.get(k, [""])[0] for k in ("reviewer", "reason", "document", "quote")))
                except LookupError:
                    return self.html_response("找不到这条预警。".encode(), 404)
                except AlertConflict as exc:
                    return self.html_response(escape(str(exc)).encode(), 409)
                except ValueError as exc:
                    return self.html_response(escape(str(exc)).encode(), 400)
                self.send_response(303)
                self.send_header("Location", "/alerts?" + urlencode({"id": alert_id}))
                self.end_headers()
                return
            if self.path == "/page-review":
                return self.page_review(form, execute=True)
            if self.path == "/collection/raw":
                from app.collection import registered_original
                digest = form.get("digest", [""])[0]
                try:
                    with closing(sqlite3.connect(db_path)) as db:
                        original = registered_original(db, ROOT, digest)
                except (OSError, ValueError):
                    return self.send_error(404, "Original unavailable")
                kind = original.lstrip()[:1]
                suffix = ".pdf" if original.startswith(b"%PDF") else {b"{": ".json", b"[": ".json", b"<": ".xml"}.get(kind, ".txt")
                return self.respond(original, "application/octet-stream", filename=digest + suffix)
            if self.path == "/collection":
                from app.collection import collection_notice
                from src.ingest.collect import collect, load_config
                mode = form.get("mode", [])
                if mode not in (["live"], ["demo"]):
                    return self.send_error(400, "Unknown collection mode")
                try:
                    config = load_config(ROOT, demo=mode == ["demo"])
                    with closing(sqlite3.connect(db_path, timeout=65)) as db:
                        model = "archive/local/models/Qwen3-Reranker-0.6B" if form.get("ranker") == ["qwen"] else None
                        result = collect(db, config, root=ROOT, model=model)
                    notice = collection_notice(result)
                    failed = bool(result["错误"])
                except (ValueError, OSError, sqlite3.Error) as exc:
                    notice, failed = f"采集失败：{exc}", True
                params = {"notice": notice[:800]}
                if failed:
                    params["retry"] = mode[0]
                self.send_response(303)
                self.send_header("Location", "/collection?" + urlencode(params))
                self.end_headers()
                return
            if self.path == "/ontology":
                from src.graph.upgrade import review
                try:
                    values = [form.get(k, [""])[0] for k in ("decision", "reviewer", "reason", "fingerprint")]
                    with closing(sqlite3.connect(db_path, timeout=65)) as db:
                        outcome, checks = review(db, *values)
                    message = outcome + "。" + checks.get("原因", "")
                except (ValueError, sqlite3.OperationalError) as err:
                    message = str(err)
                self.send_response(303)
                self.send_header("Location", "/ontology?" + urlencode({"notice": message}))
                self.end_headers()
                return
            if self.path == "/ask":
                return self.answer_question(form)
            if self.path == "/amount-review":
                doc = form.get("document", [""])[0]
                try:
                    revision = int(form.get("revision", ["-1"])[0])
                    with closing(sqlite3.connect(db_path)) as db:
                        correct_amount(db, doc, revision, form.get("amount", [""])[0],
                                       form.get("reviewer", [""])[0], form.get("reason", [""])[0])
                    message = "已保存人工金额复核"
                except ValueError as exc:
                    message = f"未保存：{exc}"
                    self.redirect(message)
                    return
                self.redirect(message, "#" + review_anchor(doc))
                return
            if self.path in EXAMPLES:
                rows = []
                for name in EXAMPLES[self.path]:
                    rows.extend(json.loads((ROOT/"data"/"examples"/name).read_text(encoding="utf-8-sig"))["材料"])
            else:
                row = {k: form.get(k, [""])[0] for k in ("编号","发布时间","来源","正文")}
                row["发布时间"] = row["发布时间"].replace("T"," ")
                if form.get("获取时间"):
                    row["获取时间"] = form["获取时间"][0].replace("T", " ")
                rows = [row]
            with closing(sqlite3.connect(db_path)) as db:
                origin = "、".join(EXAMPLES[self.path]) if self.path in EXAMPLES else "工作台手动录入"
                batch_id, counts, errors = ingest_batch(db, rows, origin=origin)
            msg = "，".join(f"{k} {v}" for k,v in counts.items())
            self.redirect("；".join([f"批次 {batch_id}", msg, *errors]))

        def redirect(self, message, fragment=""):
            self.send_response(303)
            self.send_header("Location", "/?" + urlencode({"notice": message}) + fragment)
            self.end_headers()

    return ThreadingHTTPServer(("127.0.0.1",port), Handler)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    with make_server(args.db,args.port) as server:
        url=f"http://127.0.0.1:{server.server_port}/"
        print(f"打开 {url} ，按 Ctrl+C 关闭。", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

if __name__=="__main__":
    main()
