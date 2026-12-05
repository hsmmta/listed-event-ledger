import json
from unittest import TestCase
from unittest.mock import patch

from src.verify.page_review import judge, shortlist


class PageReviewTest(TestCase):
    page = dict(id="X", source="甲公司公告", title="2024年度业绩预告", location="第1页",
                published="2025-01-01 00:00", offset=10, text="2024年度归母净利润为\n650万元。")

    @patch("src.verify.page_review.post")
    def test_wrong_scope_keeps_page_pending_without_network(self, post):
        for company, claim in [("乙公司","2024年度业绩"), ("甲公司","2023年度业绩"),
                               ("甲公司","2024年度修正后归母净利润")]:
            self.assertEqual(judge(company,claim,self.page)["label"], "证据不足")
        post.assert_not_called()

    @patch("src.verify.page_review.settings", return_value=dict(RESEARCH_BASE_URL="https://example.invalid",
           RESEARCH_API_KEY="test", RESEARCH_MODEL="mock"))
    @patch("src.verify.page_review.post")
    def test_quote_and_offsets(self, post, settings):
        for quote, expected in [("归母净利润为650万元","支持"), ("归母净利润为800万元","证据不足"),
                                ("650万元","证据不足")]:
            data = json.dumps(dict(label="支持",reason="本期金额",quotes=[quote]))
            post.return_value = {"choices":[{"message":{"content":data}}]}
            result = judge("甲公司","2024年度归母净利润650万元",self.page)
            self.assertEqual(result["label"],expected)
            if result["quotes"]:
                q = result["quotes"][0]
                self.assertTrue(self.page["text"].startswith(q["text"], q["start"]-10))

    @patch("src.verify.page_review.bailian", side_effect=ValueError("未配置"))
    def test_failed_cloud_still_returns_readable_original(self, config):
        rows,label = shortlist("甲公司","年度业绩",[self.page,self.page],"cloud")
        self.assertEqual(rows,[self.page])
        self.assertIn("本地规则",label)
