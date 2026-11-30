import json
import os
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from eval.test_event_tracker import sample
from src.common.storage import initialize
from src.ingest.materials import ingest
from src.research_agent import ask
from src.research_planner import check_plan
from src.research_tools import open_snapshot


CASES = [
    ("渚江公司", "排水监测", ["当时签没签？", "这份合同正式签署了吗？"],
     [("2026-11-18 15:00", "不足以确认正式签约", {"E01"}),
      ("2026-11-18 16:00", "尚未正式签约", {"E02"}),
      ("2026-11-20 16:00", "公司已公告签署", {"E03"})]),
    ("望汀公司", "河道遥测", ["S01、S02、S03 是否同源？", "S01、S02、S03 引用的是同一份原稿吗？"],
     [("2026-11-02 07:59", "不足以确认", {"S01", "S02"}),
      ("2026-11-02 08:00", "同一份材料", {"S01", "S02", "S03"})]),
    ("渚江公司", "排水监测", ["合同金额为何变化？", "公司为什么改了合同价？"],
     [("2026-11-20 15:59", "680万元", {"E03"}),
      ("2026-11-20 16:00", "608万元", {"E03", "E04"})]),
]


class ResearchAgentTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "test.sqlite3"
        self.docs = {}
        with closing(sqlite3.connect(self.db)) as db:
            initialize(db)
            for name in ["E01-E05.json", "来源与业绩.json", "B01-B08.json"]:
                rows = sample(name)
                self.assertFalse(ingest(db, rows)[1])
                self.docs.update({r["编号"]: r for r in rows})

    def test_questions_paraphrases_and_historical_evidence(self):
        for company, query, questions, times in CASES:
            for cutoff, expected, docs in times:
                with open_snapshot(self.db, cutoff) as snapshot:
                    for question in questions:
                        with self.subTest(question=question, cutoff=cutoff):
                            answer = ask(snapshot, question, company, query)
                            self.assertIn(expected, answer["结论"])
                            self.assertEqual({r["材料"] for r in answer["证据"]}, docs)
                            self.assertEqual([r["证据编号"] for r in answer["证据"]],
                                             [s["参数"]["evidence_id"] for s in answer["调用记录"] if s["工具"] == "read"])
                            for r in answer["证据"]:
                                raw = self.docs[r["材料"]]
                                self.assertLessEqual(raw["发布时间"], cutoff)
                                self.assertEqual(raw["正文"][r["起点"]:r["终点"]], r["原句"])
                            if cutoff.endswith("15:59"):
                                self.assertNotIn("608", answer["结论"])

    def test_missing_source_ambiguous_and_unsupported(self):
        with open_snapshot(self.db, "2026-11-22 16:00") as snapshot:
            answer = ask(snapshot, "这篇报道的出处呢？", "望汀公司", "S04")
            self.assertEqual([r["材料"] for r in answer["证据"]], ["S04"])
            self.assertTrue(any("Z09" in reason for reason in answer["待核原因"]))
            answer = ask(snapshot, "签合同了吗？", "澄浦公司", "北港仓储")
            self.assertEqual({c["合同编号"] for c in answer["候选"]}, {"HT-01", "HT-02"})
            self.assertNotIn("state", [s["工具"] for s in answer["调用记录"]])
            self.assertFalse(ask(snapshot, "明天的天气如何？", "渚江公司", "排水监测")["调用记录"])

    def test_model_http_plan_and_bad_response(self):
        requests = []
        replies = [json.dumps({"intent": "金额", "tools": ["locate", "state", "trace", "read"]},
                              ensure_ascii=False), "bad"]
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, self.headers.get("Authorization"),
                                 json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                payload = json.dumps({"choices": [{"message": {"content": replies.pop(0)}}]}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(payload)

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            env = {"RESEARCH_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                   "RESEARCH_MODEL": "test-planner", "RESEARCH_API_KEY": "test", "no_proxy": "127.0.0.1"}
            try:
                with patch.dict(os.environ, env), open_snapshot(self.db, "2026-11-20 16:00") as snapshot:
                    answer = ask(snapshot, "合同金额为何变化？", "渚江公司", "排水监测", "model")
                    self.assertEqual(answer["模式"], "model")
                    self.assertIn("trace", [step["工具"] for step in answer["调用记录"]])
                    self.assertIn("608万元", answer["结论"])
                    with self.assertRaisesRegex(ValueError, "JSON"):
                        ask(snapshot, "合同金额？", "渚江公司", "排水监测", "model")
            finally:
                server.shutdown()
                thread.join()
        path, auth, body = requests[0]
        self.assertEqual((path, auth, body["model"]), ("/v1/chat/completions", "Bearer test", "test-planner"))
        self.assertEqual(body["messages"][-1]["content"], "合同金额为何变化？")
        with self.assertRaises(ValueError):
            check_plan({"intent": "签署", "tools": ["delete"]})
