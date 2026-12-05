import unittest
from unittest.mock import patch

from eval.compare_model_candidates import rerank_scores


class RerankResponseTest(unittest.TestCase):
    def scores(self, rows):
        with patch("eval.compare_model_candidates.post", return_value={"output": {"results": rows}}):
            return rerank_scores("业绩修正", ["原公告", "修正公告"], ("https://example.invalid", "test"))

    def test_scores_follow_input_order(self):
        rows = [{"index": 1, "relevance_score": .9}, {"index": 0, "relevance_score": .5}]
        self.assertEqual(self.scores(rows), [.5, .9])

    def test_incomplete_or_invalid_response_never_yields_a_ranking(self):
        row = {"index": 0, "relevance_score": .5}
        for tail in ([], [row], [{"index": 2, "relevance_score": .1}],
                     [{"index": 1, "relevance_score": float("nan")}]):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                self.scores([row, *tail])
