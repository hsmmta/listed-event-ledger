from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from eval.test_event_tracker import sample
from src.common.storage import initialize, records
from src.ingest.materials import ingest

try:
    from rdflib import Graph, RDF
    from rdflib.compare import isomorphic
except ImportError:
    RDF = None


@unittest.skipIf(RDF is None, "图谱导出需要 RDFLib")
class GeneratedGraphTest(unittest.TestCase):
    def setUp(self):
        from src.graph.evidence import build_graph, snapshot_graph, V
        self.build, self.snapshot, self.v = build_graph, snapshot_graph, V
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.batch = sample("E01-E05.json")
        ingest(self.db, self.batch)

    def test_duplicate_and_rebuild(self):
        self.batch.extend(sample("F01-F03.json"))
        ingest(self.db, self.batch[5:])
        original = self.snapshot(self.db)
        self.assertEqual(ingest(self.db, self.batch)[0]["重复"], len(self.batch))
        self.assertTrue(isomorphic(original, self.snapshot(self.db)))
        with closing(sqlite3.connect(":memory:")) as other:
            initialize(other)
            ingest(other, self.batch[::-1])
            self.assertTrue(isomorphic(original, self.snapshot(other)))

    def test_reference_and_offsets(self):
        g, v = self.build(records(self.db, None)), self.v
        docs = {str(g.value(d, v.documentId)): d for d in g.subjects(RDF.type, v.Document)}
        self.assertEqual(set(docs), {r["编号"] for r in self.batch})
        matters = set()
        for row, count in zip(self.batch, [1, 2, 2, 1, 1]):
            d = docs[row["编号"]]
            claims = list(g.objects(d, v.containsClaim))
            self.assertEqual(len(claims), count)
            for c in claims:
                q = g.value(c, v.citesExcerpt)
                self.assertEqual(g.value(q, v.excerptOf), d)
                span = slice(int(g.value(q, v.start)), int(g.value(q, v.end)))
                self.assertEqual(row["正文"][span], str(g.value(q, v.quotedText)))
                if row["编号"] == "E05":
                    self.assertIsNone(g.value(c, v.concerns))
                    self.assertTrue(g.value(c, v.pendingReason))
                else:
                    self.assertIsNotNone(g.value(c, v.concerns))
                    matters.add(g.value(c, v.concerns))
        self.assertEqual(len(matters), 1)
        self.assertEqual(set(g.subjects(RDF.type, v.UnassignedDocument)), {docs["E05"]})
        self.assertEqual(sorted(a.toPython() for a in g.objects(None, v.amount)), [608, 680])

    def test_invalid_span_keeps_existing_export(self):
        import json
        from src.graph.evidence import export_graph

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "graph.ttl"
            export_graph(self.db, None, path)
            saved = path.read_bytes()
            self.assertTrue(isomorphic(self.snapshot(self.db), Graph().parse(path)))
            raw = self.db.execute("SELECT result FROM documents WHERE id='E01'").fetchone()[0]
            broken = json.loads(raw)
            broken["说法"][0]["终点"] += 1
            self.db.execute("UPDATE documents SET result=? WHERE id='E01'", (json.dumps(broken),))
            with self.assertRaisesRegex(ValueError, "E01"):
                export_graph(self.db, None, path)
            self.assertEqual(path.read_bytes(), saved)

    def test_cutoff_and_invalid_evidence(self):
        rows = records(self.db, "2026-11-18 15:00")
        self.assertEqual(len(set(self.build(rows).subjects(RDF.type, self.v.Document))), 1)
        rows[0]["说法"][0]["原句"] = "改写的文本"
        with self.assertRaisesRegex(ValueError, "E01"):
            self.build(rows)

    def test_contract_assessments_by_disclosure(self):
        from datetime import datetime

        v = self.v
        endpoints = {
            "R1": ("E01 · 称已签约", "E02 · 尚未签约", v.CounterEvidence, 18),
            "R2": ("E02 · 尚未签约", "E03 · 称已签约", v.SubsequentSigning, 19),
            "R3": ("E03 · 合同金额", "E04 · 合同金额更正", v.AmountCorrection, 20),
        }
        from rdflib import RDFS

        for cutoff, count, docs in [
            ("2026-11-18 15:00", 0, 1), ("2026-11-18 16:00", 1, 2),
            ("2026-11-20 15:59", 2, 3), ("2026-11-20 16:00", 3, 4), (None, 3, 5),
        ]:
            with self.subTest(cutoff=cutoff):
                g = self.snapshot(self.db, cutoff)
                self.assertEqual(len(set(g.subjects(RDF.type, v.Document))), docs)
                actual = {str(rule): a for a, rule in g.subject_objects(v.ruleId)}
                self.assertEqual(set(actual), set(list(endpoints)[:count]))
                for rule, a in actual.items():
                    old, new, kind, day = endpoints[rule]
                    self.assertIn((a, RDF.type, kind), g)
                    claims = [g.value(a, prop) for prop in (v.priorClaim, v.newClaim)]
                    self.assertEqual([str(g.value(c, RDFS.label)) for c in claims], [old, new])
                    self.assertEqual(set(g.objects(a, v.basis)), {g.value(c, v.citesExcerpt) for c in claims})
                    self.assertTrue(g.value(a, RDFS.comment))
                    self.assertEqual(g.value(a, v.availableAt).toPython(),
                                     datetime.fromisoformat(f"2026-11-{day}T16:00:00+08:00"))

    def test_correction_waits_for_old_amount_review(self):
        from src.verify.amount_review import correct_amount

        v = self.v
        with closing(sqlite3.connect(":memory:")) as db:
            initialize(db)
            original, correction = self.batch[2:4]
            original = dict(original, 正文=original["正文"].replace(
                "680万元。", "690万元系草案，最终签约价为680万元。"))
            ingest(db, [original, correction])
            correct_amount(db, "E03", 0, "680万元", "研究员", "核对最终签约价")
            db.execute("UPDATE amount_reviews SET reviewed='2026-11-22 10:00:00+08:00'")
            self.assertFalse(list(self.snapshot(db, "2026-11-22 09:59").subjects(RDF.type, v.AmountCorrection)))
            g = self.snapshot(db, "2026-11-22 10:00")
            a, = g.subjects(RDF.type, v.AmountCorrection)
            self.assertEqual(str(g.value(a, v.availableAt)), "2026-11-22T10:00:00+08:00")
            self.assertEqual(g.value(g.value(a, v.priorClaim), v.amount).toPython(), 680)
