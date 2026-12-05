from unittest import TestCase
from unittest.mock import patch

from eval.compare_stage_retrieval import retrieve


class StageRetrievalTest(TestCase):
    def test_shared_first_document_occupies_one_slot_and_preserves_both_stages(self):
        pool = dict(shared="同页支持两个阶段", early="原公告", late="更正")
        with patch("eval.compare_stage_retrieval.rank", side_effect=[[1, .8, .1], [1, .1, .8]]):
            selected, rankings = retrieve(["原公告", "更正"], pool, 3)
        self.assertEqual(selected, ["shared", "early", "late"])
        self.assertEqual(rankings[1][:2], ["shared", "late"])

    def test_later_stage_gets_a_slot_before_earlier_stage_runner_up(self):
        pool = dict(a="预告", b="报道", c="修正")
        with patch("eval.compare_stage_retrieval.rank", side_effect=[[1, .9, .1], [.1, .2, 1]]):
            selected, _ = retrieve(["原公告", "更正"], pool, 2)
        self.assertEqual(selected, ["a", "c"])
