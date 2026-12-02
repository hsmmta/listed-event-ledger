from contextlib import closing
from datetime import datetime
from importlib.util import find_spec
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from eval.test_event_tracker import sample
from eval.test_v4_acceptance import workbench
from src.common.storage import initialize
from src.ingest.materials import ingest_batch


def make_replay_fixture(path):
    signed, correction = sample("E01-E05.json")[2:4]
    original, reprint = sample("来源与业绩.json")[:2]
    # 开发样例的系统接收时钟，包含同一分钟的两批。每份材料仍使用原披露日期。
    schedule = [(correction, "09:00"), (signed, "09:10"), (signed, "09:10"),
                (reprint, "09:20"), (original, "09:30")]
    with closing(sqlite3.connect(path)) as db:
        initialize(db)
        for row, minute in schedule:
            with patch("src.ingest.materials.datetime") as clock:
                clock.now.return_value = datetime.fromisoformat("2026-11-25 " + minute)
                ingest_batch(db, [row], origin="虚构乱序回放")


@unittest.skipUnless(find_spec("rdflib"), "工作台图谱回放需要 RDFLib")
class UpdateReplayTest(unittest.TestCase):
    def test_graph_source_question_and_brief_share_scope(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "trial.sqlite3"
            make_replay_fixture(path)
            with workbench(path) as read:
                def graph(**params):
                    return json.loads(read("/api/graph?" + urlencode(params)))

                def edges(g, name):
                    return [e for e in g["edges"] if e["label"] == name]

                def answer(**params):
                    return read("/ask", dict(token=token, company="渚江公司", query="排水监测",
                                             mode="offline", question="金额为何变化？", **params))

                token = re.search('name="token" value="([^"]+)"', read("/"))[1]
                at = "2026-11-25 09:05"
                before_correction = graph(until="2026-11-20 15:59")
                self.assertFalse(edges(before_correction, "公告金额更正"))
                self.assertTrue(any(n["label"].startswith("E03") for n in before_correction["nodes"]))
                self.assertFalse(any(n["label"].startswith("E04") for n in before_correction["nodes"]))
                public = graph(until=at)
                received = graph(clock="received", until=at)
                self.assertTrue(edges(public, "公告金额更正"))
                self.assertFalse(edges(received, "公告金额更正"))
                self.assertFalse(any(n["label"].startswith("E03") for n in received["nodes"]))
                self.assertNotIn("E03", answer(clock="received", until=at))
                after = graph(clock="received", batch="2")
                self.assertTrue(edges(after, "公告金额更正")[0]["changed"])
                self.assertTrue(any(n["prior"] and n["label"].startswith("E03") for n in after["nodes"]))
                self.assertFalse(edges(graph(batch="2", side="before"), "公告金额更正"))
                self.assertFalse(any(e["changed"] for e in graph(batch="3")["edges"]))
                result = answer(clock="received", batch="2", until="2026-11-25 09:10")
                self.assertIn("公司更正原披露", result)
                self.assertIn("clock=received", result)
                self.assertIn("batch=2", result)
                def brief(end):
                    return read("/brief?" + urlencode(dict(company="渚江公司", start="2026-11-19 00:00",
                                                          end=end, clock="received")))
                self.assertNotIn("E03", brief(at))
                self.assertIn("公司更正披露", brief("2026-11-25 09:10"))
                self.assertIn("接收 2026-11-25 09:10", brief("2026-11-25 09:10"))
                before_source = graph(clock="received", batch="5", side="before")
                after_source = graph(clock="received", batch="5")
                self.assertEqual((before_source["roots"], before_source["unknown"]), (0, 1))
                self.assertEqual((after_source["roots"], after_source["unknown"]), (1, 0))
                self.assertTrue(edges(after_source, "转引材料")[0]["changed"])
                page = read("/?clock=received&until=2026-11-25T09:05")
                self.assertNotIn('id="doc-453033"', page)
                self.assertIn("在全局图查看本次变化", read("/batches?id=2"))
