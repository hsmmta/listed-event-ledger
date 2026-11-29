"""重放三组真实工具调用，将证据与同一数据库、同一时点的工作台逐条对照。"""
from contextlib import closing
from html.parser import HTMLParser
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

from app.local import make_server
from app.preview import marked_body
from src.common.storage import initialize
from src.ingest.materials import ingest
from src.research_tools import open_snapshot
from src.verify import amount_review


ROOT = Path(__file__).resolve().parents[1]
REPLAY = ROOT / "eval/reports/V4.9-只读工具调用记录.json"


class Highlights(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.texts = {}
        self.active = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == "mark":
            key = dict(attrs)["id"]
            self.active.append(key)
            self.texts[key] = ""

    def handle_data(self, data):
        for key in self.active:
            self.texts[key] += data

    def handle_endtag(self, tag):
        if tag == "mark":
            self.active.pop()


class ResearchToolsTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "working.sqlite3"
        self.replay = json.loads(REPLAY.read_text("utf8"))
        self.materials = {}
        with closing(sqlite3.connect(self.path)) as db:
            initialize(db)
            for name in self.replay["输入文件"]:
                rows = json.loads((ROOT / "data/examples" / name).read_text("utf-8-sig"))["材料"]
                self.assertFalse(ingest(db, rows)[1])
                self.materials.update({r["编号"]: r for r in rows})

    def test_replay_against_live_workbench(self):
        http = build_opener(ProxyHandler({}))
        with make_server(self.path) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                for case in self.replay["场景"]:
                    cutoff = case["截至"]
                    url = f"http://127.0.0.1:{server.server_port}/?" + urlencode({"until": cutoff})
                    with http.open(url, timeout=5) as response:
                        page = response.read().decode()
                    marks = Highlights(page).texts
                    with open_snapshot(self.path, cutoff) as session:
                        for step in case["调用"]:
                            result = session.call(step["工具"], **step["参数"])
                            self.assertEqual(result, step["输出"])
                            if step["工具"] == "read":
                                raw = self.materials[result["材料"]]
                                self.assertEqual(raw["正文"][result["起点"]:result["终点"]], result["原句"])
                                self.assertEqual(marks[result["证据编号"]], result["原句"])
                            elif step["工具"] == "locate":
                                for item in result["候选"]:
                                    self.assertIn('id="matter-' + item["事项编号"] + '"', page)
                            elif step["工具"] == "state":
                                self.assertIn("608万元", result["披露摘要"])
                                for item in result["核验"]:
                                    self.assertIn(item["说明"], page)
                                    self.assertIn(item["首次可用"], page)
                            elif result["状态"] == "待核":
                                self.assertEqual(result["所引稿号"], "Z09")
                                self.assertIn("原稿缺失或引句无法唯一对应", page)
            finally:
                server.shutdown()
                thread.join()

    def test_cutoff_scope_and_trace(self):
        with open_snapshot(self.path, "2026-11-20 16:00") as late:
            matter = late.call("locate", company="渚江公司", query="排水监测")["候选"][0]
            final = late.call("state", matter_id=matter["事项编号"])
            correction = final["时间线"][-1]["说法"][0]
            choices = late.call("locate", company="澄浦公司", query="北港仓储")
            self.assertEqual({c["合同编号"] for c in choices["候选"]}, {"HT-01", "HT-02"})
            self.assertIn("B05", [item["材料"] for item in choices["未归属材料"]])
            self.assertEqual(choices["状态"], "多个候选")
            src = late.call("locate", company="望汀公司", query="S03")["候选"][0]["说法"][0]
            trace = late.call("trace", claim_id=src["说法编号"])
            self.assertEqual([late.call("read", evidence_id=i)["材料"] for i in trace["证据链"]],
                             ["S01", "S02", "S03"])
        with open_snapshot(self.path, "2026-11-20 15:59") as early:
            state = early.call("state", matter_id=matter["事项编号"])
            self.assertIn("680万元", state["披露摘要"])
            self.assertNotIn("608", json.dumps(state, ensure_ascii=False))
            self.assertEqual(early.call("trace", claim_id=correction["说法编号"])["状态"], "未命中")
            self.assertEqual(early.call("read", evidence_id=correction["证据编号"])["状态"], "未命中")
        with open_snapshot(self.path, "2026-03-18 17:59") as early:
            matter = early.call("locate", company="望汀公司", query="2025年度")["候选"][0]
            self.assertIn("620 至 700万元", early.call("state", matter_id=matter["事项编号"])["披露摘要"])

    def test_cross_line_amount_highlights(self):
        body = "公司已签约，合同金额为\\n20万元。"
        end = body.index("\\n")
        html = marked_body(body, {(0, end): "claim", (6, len(body)-1): "amount"})
        self.assertEqual(Highlights(html).texts, {"claim": body[:end], "amount": body[6:-1]})

    def test_readonly_files_and_input_validation(self):
        absent = self.path.with_name("absent.db")
        with self.assertRaises(sqlite3.OperationalError), open_snapshot(absent, "2026-11-01 00:00"):
            pass
        self.assertFalse(absent.exists())
        audit = self.path.with_name("audit.db")
        with closing(sqlite3.connect(audit)) as db:
            db.execute("CREATE TABLE amount_reviews" + amount_review.COLUMNS)
        with patch.object(amount_review, "DEFAULT_DB", self.path), patch.object(amount_review, "audit_path", return_value=audit):
            before = [path.read_bytes() for path in (self.path, audit)]
            with open_snapshot(self.path, "2026-11-01 00:00") as session:
                for sql in ["DELETE FROM documents", "DELETE FROM audit.amount_reviews"]:
                    with self.assertRaises(sqlite3.OperationalError):
                        session.db.execute(sql)
                with self.assertRaises(ValueError):
                    session.call("execute", sql="DELETE FROM documents")
            self.assertEqual(before, [path.read_bytes() for path in (self.path, audit)])
