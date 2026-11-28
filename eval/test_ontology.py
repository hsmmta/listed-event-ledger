"""对照只读材料检查本体的人工开发样例。RDFLib 仅用于验收。"""
import json
from pathlib import Path
import unittest
from xml.etree import ElementTree

try:
    from rdflib import Graph, Namespace, OWL, RDF
except ImportError:
    Graph = None


ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "ontology"


@unittest.skipIf(Graph is None, "本体验收需要 RDFLib")
class OntologyReferenceTest(unittest.TestCase):
    def setUp(self):
        self.ex = Namespace("urn:listed-event-ledger:example#")
        self.v = Namespace("urn:listed-event-ledger:ontology#")
        self.data = Graph().parse(MODEL / "zhujiang.ttl")

    def test_offline_import_and_chain(self):
        catalog = ElementTree.parse(MODEL / "catalog-v001.xml")
        imports = {str(x) for x in self.data.objects(None, OWL.imports)}
        entry = next(x for x in catalog.iter() if x.get("name") in imports)
        schema = Graph().parse(MODEL / entry.get("uri"))
        chain = schema.value(self.v.claimFrom, OWL.propertyChainAxiom)
        self.assertEqual(list(schema.items(chain)), [self.v.citesExcerpt, self.v.excerptOf])

    def test_exact_evidence(self):
        g, v = self.data, self.v
        materials = json.loads((ROOT / "data/examples/E01-E05.json").read_text(encoding="utf-8-sig"))["材料"]
        self.assertEqual(set(g.subjects(RDF.type, v.Document)), {self.ex[r["编号"]] for r in materials})
        for r in materials:
            doc = self.ex[r["编号"]]
            self.assertEqual(str(g.value(doc, v.body)), r["正文"])
            self.assertEqual(g.value(doc, v.publishedAt).toPython().strftime("%Y-%m-%d %H:%M"), r["发布时间"])
            for claim in g.objects(doc, v.containsClaim):
                q = g.value(claim, v.citesExcerpt)
                self.assertEqual(g.value(q, v.excerptOf), doc)
                start, end = int(g.value(q, v.start)), int(g.value(q, v.end))
                self.assertTrue(0 <= start < end <= len(r["正文"]))
                self.assertEqual(r["正文"][start:end], str(g.value(q, v.quotedText)))
        self.assertEqual(len(set(g.subjects(RDF.type, v.Claim))), 7)

    def test_reference_judgments(self):
        g, v, ex = self.data, self.v, self.ex
        for judgment, kind, new, old in [
                (ex.R1, v.CounterEvidence, ex.Denied, ex.ReportedSigned),
                (ex.R2, v.SubsequentSigning, ex.Signed, ex.Denied),
                (ex.R3, v.AmountCorrection, ex.NewAmount, ex.OldAmount)]:
            self.assertIn((judgment, RDF.type, kind), g)
            self.assertEqual((g.value(judgment, v.newClaim), g.value(judgment, v.priorClaim)), (new, old))
            quotes = {g.value(c, v.citesExcerpt) for c in (new, old)}
            self.assertEqual(set(g.objects(judgment, v.basis)), quotes)
            latest = max(g.value(g.value(q, v.excerptOf), v.publishedAt).toPython() for q in quotes)
            self.assertEqual(g.value(judgment, v.availableAt).toPython(), latest)
        self.assertIsNone(g.value(ex.Unscoped, v.concerns))
        self.assertTrue(g.value(ex.Unscoped, v.pendingReason))
        self.assertFalse(list(g.subjects(v.newClaim, ex.Unscoped)))
