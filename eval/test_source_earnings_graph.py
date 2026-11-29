"""验证正式导出的报道链和业绩披露能逐条回到原文。"""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from eval.test_event_tracker import sample
from src.common.storage import initialize
from src.ingest.materials import ingest

try:
    from rdflib import Graph, Literal, RDF
except ImportError:
    Graph = None


@unittest.skipIf(Graph is None, "图谱导出需要 RDFLib")
class SourceEarningsGraph(unittest.TestCase):
    def setUp(self):
        from src.graph.evidence import export_graph, V
        self.export, self.v = export_graph, V
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.batch = sample("来源与业绩.json")
        self.assertFalse(ingest(self.db, self.batch[::-1])[1])

    def load(self, cutoff=None):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "evidence.ttl"
            self.export(self.db, cutoff, path)
            return Graph().parse(path)

    def claims(self, g, doc_id):
        doc = g.value(predicate=self.v.documentId, object=Literal(doc_id))
        return set(g.objects(doc, self.v.containsClaim)) if doc else set()

    def test_source_roots_and_quotes(self):
        v = self.v
        g = self.load()
        first, second, third, missing, vague = [
            next(iter(self.claims(g, doc))) for doc in ("S01", "S02", "S03", "S04", "S05")
        ]
        self.assertEqual(set(g.subject_objects(v.originClaim)), {(third, second), (second, first)})
        self.assertEqual(set(g.subjects(v.sourceRoot, first)), {first, second, third})
        self.assertEqual(set(g.subjects(RDF.type, v.UnknownSourceClaim)), {missing, vague})
        for c in (missing, vague):
            self.assertIsNone(g.value(c, v.sourceRoot))
            self.assertTrue(g.value(c, v.pendingReason))
        for claim in (first, second, third, missing, vague):
            quote = g.value(claim, v.citesExcerpt)
            body = str(g.value(g.value(quote, v.excerptOf), v.body))
            self.assertEqual(body[int(g.value(quote, v.start)):int(g.value(quote, v.end))],
                             str(g.value(quote, v.quotedText)))
        early = self.load("2026-11-02 07:59")
        self.assertEqual(set(early.subject_objects(v.originClaim)), {(second, first)})

    def test_earnings_scope_and_cutoff(self):
        v = self.v
        g = self.load()
        claims = [next(iter(self.claims(g, f"P0{i}"))) for i in range(1, 6)]
        matters = [g.value(c, v.concerns) for c in claims]
        self.assertEqual(matters[:3], [matters[0]] * 3)
        self.assertEqual(len(set(matters)), 3)
        self.assertNotEqual(g.value(matters[0], v.reportPeriod), g.value(matters[3], v.reportPeriod))
        self.assertNotEqual(g.value(matters[0], v.tracksCompany), g.value(matters[4], v.tracksCompany))
        self.assertEqual(str(g.value(matters[0], v.earningsMetric)), "归母净利润")
        for c, (stage, low, high) in zip(claims, [
            (v.ProfitForecast, 800, 1000), (v.ProfitRevision, 620, 700), (v.ActualProfit, 658, 658),
            (v.ProfitForecast, 90, 110), (v.ActualProfit, 318, 318),
        ]):
            self.assertIn((c, RDF.type, stage), g)
            self.assertEqual(g.value(c, v.lowerBound).toPython(), low)
            self.assertEqual(g.value(c, v.upperBound).toPython(), high)
            self.assertEqual(str(g.value(c, v.unit)), "万元")
        self.assertFalse(self.claims(g, "P06"))
        for cutoff, count in [("2026-02-12 17:59", 1), ("2026-03-18 17:59", 2), ("2026-03-18 18:00", 3)]:
            early = self.load(cutoff)
            self.assertEqual(set(early.subjects(v.concerns, matters[0])), set(claims[:count]))
            self.assertEqual(any(obj.toPython() == 658 for obj in early.objects(None, v.lowerBound)), count == 3)
