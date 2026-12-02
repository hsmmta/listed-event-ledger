from contextlib import closing
from importlib.util import find_spec
import sqlite3
import unittest

from eval.test_event_tracker import sample
from src.common.storage import initialize
from src.ingest.materials import ingest


@unittest.skipUnless(find_spec("rdflib"), "全局图谱需要 RDFLib")
class GlobalGraphTest(unittest.TestCase):
    def test_whole_library_and_disclosure_boundary(self):
        from app.graph_view import graph_data

        with closing(sqlite3.connect(":memory:")) as db:
            initialize(db)
            self.assertEqual(graph_data(db, "")["nodes"], [])
            for filename in ("E01-E05.json", "来源与业绩.json"):
                _, errors = ingest(db, sample(filename))
                self.assertFalse(errors)
            early = graph_data(db, "2026-11-20 15:59")
            late = graph_data(db, "2026-11-20 16:00")

        by_id = {node["id"]: node for node in late["nodes"]}
        companies = {node["label"] for node in by_id.values() if node["group"] == "company"}
        self.assertTrue({"渚江公司", "望汀公司"} <= companies)
        self.assertFalse(any("E04" in node["label"] for node in early["nodes"]))
        self.assertFalse(any(edge["label"] == "公告金额更正" for edge in early["edges"]))
        corrections = [e for e in late["edges"] if e["projected"] and e["label"] == "公告金额更正"]
        self.assertEqual(len(corrections), 1)
        correction = corrections[0]
        self.assertTrue(by_id[correction["source"]]["label"].startswith("E04 "))
        self.assertTrue(by_id[correction["target"]]["label"].startswith("E03 "))
        self.assertTrue(any(e["label"] == "转引材料" for e in late["edges"]))
        self.assertTrue(any(n["group"] == "excerpt" and n["anchor"].startswith("quote-") for n in by_id.values()))
        self.assertTrue(all(e["source"] in by_id and e["target"] in by_id for e in late["edges"]))
