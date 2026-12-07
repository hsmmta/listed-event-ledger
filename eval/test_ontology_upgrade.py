import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from rdflib import Graph, RDF
from rdflib.compare import isomorphic

from app.graph_view import graph_data
from app.ontology import download
from src.common.replay import Replay
from src.common.storage import initialize
from src.graph.evidence import V, snapshot_graph
from src.graph.upgrade import EXTENSION, candidate, review
from src.ingest.materials import batch_record, ingest_batch


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = json.loads((ROOT / "data/examples/V5.3-合同终止.json").read_text(encoding="utf8"))["材料"]


class OntologyUpgrade(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)
        ingest_batch(self.db, SAMPLE)

    def decide(self, action):
        card, _ = candidate(self.db)
        return review(self.db, action, "模拟审批人", "核对原句和合同编号", card["审阅指纹"])

    def test_candidate_controls_and_stale_approval(self):
        card, _ = candidate(self.db)
        examples = [
            ("本合同拟终止。", "澄浦公司公告"),
            ("本合同未终止。", "澄浦公司公告"),
            ("本合同已终止。", "某报"),
            ("传闻如下。本合同已终止。", "澄浦公司公告"),
            ("本合同已终止。", "未归属公司公告"),
        ]
        for i, (text, source) in enumerate(examples):
            row = {**SAMPLE[-1], "编号": f"EDGE{i}", "来源": source, "正文": "合同编号为ZS-501。" + text}
            ingest_batch(self.db, [row])
        refs = candidate(self.db)[0]["依据"]
        self.assertEqual(["Z503"], [r["材料"] for r in refs if r["类型"] == "终止" and r["事项"]])
        with self.assertRaisesRegex(ValueError, "重新审阅"):
            review(self.db, "批准", "模拟审批人", "原候选单", card["审阅指纹"])

    def test_rejection_and_java_failure_preserve_graph(self):
        before = snapshot_graph(self.db)
        self.assertEqual("拒绝", self.decide("拒绝")[0])
        with patch.dict(os.environ, LEDGER_JAVA="missing-java-for-upgrade-test"):
            self.assertEqual("校验失败", self.decide("批准")[0])
        self.assertTrue(isomorphic(before, snapshot_graph(self.db)))
        self.assertEqual(0, self.db.execute("SELECT count(*) FROM ontology_release").fetchone()[0])

    def test_inconsistent_schema_then_real_release_and_replay(self):
        before = snapshot_graph(self.db)
        with tempfile.TemporaryDirectory() as folder:
            broken = Path(folder) / "broken.ttl"
            broken.write_text(EXTENSION.read_text(encoding="utf8") +
                              "\n:ContractTerminationClaim owl:disjointWith :Claim .", encoding="utf8")
            with patch("src.graph.upgrade.EXTENSION", broken):
                status, checks = self.decide("批准")
                self.assertEqual("校验失败", status)
                self.assertIn("inconsistent", checks["原因"].lower())
        self.assertTrue(isomorphic(before, snapshot_graph(self.db)))
        status, checks = self.decide("批准")
        self.assertEqual(("批准", 1), (status, len(checks["终止说法"])))
        current = snapshot_graph(self.db)
        claim, = current.subjects(RDF.type, V.ContractTerminationClaim)
        self.assertEqual("Z503", str(current.value(claim, V.claimFrom / V.documentId)))
        self.assertEqual("本合同已终止。", str(current.value(claim, V.citesExcerpt / V.quotedText)))
        self.assertIn("V5.3", str(current.value(claim, V.classifiedWith)))
        for side, graph in (("before", before), ("after", current)):
            self.assertTrue(isomorphic(graph, Graph().parse(data=download(self.db, side)[0], format="turtle")))
        self.assertTrue(isomorphic(before, snapshot_graph(self.db, replay=Replay(batch=1))))
        report = json.loads(download(self.db, "delta")[0])
        self.assertEqual(1, len(report["受影响事项"]))
        self.assertGreater(report["新增"]["事实数"], 0)
        self.assertTrue(any(edge["label"] == "公告确认终止的合同" and edge["projected"]
                            for edge in graph_data(self.db, "")["edges"]))
        with self.assertRaisesRegex(ValueError, "已发布"):
            self.decide("批准")
        next_row = {**SAMPLE[-1], "编号": "Z504", "发布时间": "2026-11-28 16:00"}
        batch, _, _ = ingest_batch(self.db, [next_row])
        self.assertEqual(2, len(list(snapshot_graph(self.db).subjects(RDF.type, V.ContractTerminationClaim))))
        self.assertTrue(self.db.execute("SELECT ontology FROM intake_batches WHERE id=?", (batch,)).fetchone()[0].startswith("V5.3"))
        self.assertTrue(isomorphic(before, Graph().parse(data=download(self.db, "before")[0], format="turtle")))
        self.assertEqual(batch_record(self.db, batch)["预警"], [])
        other = [dict(r, 编号=r["编号"] + "B", 正文=r["正文"].replace("ZS-501", "ZS-502")
                      .replace("雨水回用", "水质监测")) for r in SAMPLE]
        batch, _, _ = ingest_batch(self.db, other)
        suspended, terminated = batch_record(self.db, batch)["预警"]
        self.assertEqual(terminated["影响量"], "暂缓 → 终止")
        self.assertEqual(terminated["上一条预警"], suspended["预警编号"])
