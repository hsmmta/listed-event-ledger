from contextlib import closing
from importlib.util import find_spec
import sqlite3
import unittest

from app.intake import intake_page
from eval.test_event_tracker import sample
from src.common.storage import initialize
from src.ingest.materials import ingest_batch, batch_changes


@unittest.skipUnless(find_spec("rdflib"), "图谱变化需要 RDFLib")
class BatchGraphChanges(unittest.TestCase):
    def test_correction_pending_and_duplicate(self):
        from src.graph.evidence import V, snapshot_graph
        from rdflib import OWL, RDF

        signed, correction, unclear = sample("E01-E05.json")[2:]
        with closing(sqlite3.connect(":memory:")) as db:
            initialize(db)
            ingest_batch(db, [signed])
            bid, _, _ = ingest_batch(db, [correction])
            report = batch_changes(db, bid)
            delta = report["新增"]
            judgment, = delta["核验判断"]
            self.assertEqual(judgment["规则"], "R3")
            self.assertEqual([r["材料"] for r in judgment["依据"]], ["E03", "E04"])
            self.assertIn("680万元", judgment["依据"][0]["引句"])
            self.assertIn("608万元", judgment["依据"][1]["引句"])
            self.assertTrue(judgment["生效时间"].startswith("2026-11-20T16:00"))
            self.assertTrue(delta["来源推导"])
            self.assertIn("本批图谱变化", intake_page(db, bid))
            before = snapshot_graph(db, "2026-11-20 15:59")
            self.assertFalse(list(before.subjects(RDF.type, V.AmountCorrection)))
            with closing(sqlite3.connect(":memory:")) as independent:
                initialize(independent)
                ingest_batch(independent, [correction, signed])
                after = snapshot_graph(independent)
            def triples(graph):
                return {tuple(t.n3() for t in triple) for node in graph.subjects(RDF.type, OWL.NamedIndividual)
                        for triple in graph.triples((node, None, None))}
            self.assertEqual((triples(before) - set(map(tuple, report["移出"]["三元组"])))
                             | set(map(tuple, delta["三元组"])), triples(after))
            duplicate, _, _ = ingest_batch(db, [correction])
            repeated = batch_changes(db, duplicate)
            self.assertEqual([repeated[k]["事实数"] for k in ("新增", "移出")], [0, 0])
            pending, _, _ = ingest_batch(db, [unclear])
            delta = batch_changes(db, pending)["新增"]
            self.assertEqual(delta["核验判断"], [])
            self.assertTrue(delta["待核"])
            self.assertEqual(batch_changes(db, bid), report)
