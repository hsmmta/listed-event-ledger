"""用公开原件验证表格列、亏损及工作台证据；仓库未配原件时跳过实件检查。"""
import importlib.util
import json
import sqlite3
import unittest

from app.alerts import detail
from eval.public_alert_trial import ROOT, SOURCES, load_material, run
from src.extract.earnings import extract_earnings
from src.ingest.feeds import pdf_text
from src.verify.alert_center import list_alerts


class PublicEarnings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entries = json.loads(SOURCES.read_text("utf-8"))
        if not importlib.util.find_spec("pypdf") or not all((ROOT / e["PDF"]).is_file() for e in cls.entries):
            raise unittest.SkipTest("公开原件联调需要清单所列两份 PDF 和 pypdf")

    def test_regular_pdf_feed_and_column_boundaries(self):
        row, _ = load_material(self.entries[1])
        body, spans = pdf_text((ROOT / self.entries[1]["PDF"]).read_bytes())
        self.assertEqual(body, row["正文"])
        self.assertTrue(body.startswith("证券代码"))
        source = row["来源"]
        # 改动目标单元格使金额随之改变，修正文内的前次数字和同期列均不参与。
        v = extract_earnings(source, body.replace("3,100万元~4,800万元", "2,100万元~3,800万元"), spans)
        self.assertEqual(v["业绩值"], dict(阶段="修正", 下限="-3800", 上限="-2100", 单位="万元"))
        self.assertEqual(v["说法"][0]["页码"], 1)
        for changed in (body.replace("本报告期 上年同期", "上年同期 本报告期"),
                        body.replace("3,100万元~4,800万元", "3,100万元~4,800亿元"),
                        body.replace("3,100万元~4,800万元", "4,800万元~3,100万元"),
                        body.replace("2024 年 12 月 31 日", "2023 年 12 月 31 日")):
            self.assertNotEqual(changed, body)
            self.assertTrue(extract_earnings(source, changed)["待复核"])
        self.assertTrue(extract_earnings("其他媒体", body)["待复核"])
        with self.assertRaisesRegex(ValueError, "SHA256"):
            load_material(dict(self.entries[1], SHA256=self.entries[0]["SHA256"]))

    def test_ingest_replay_and_originals(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        first = run(db)
        second = run(db)
        self.assertEqual(first["预警编号"], second["预警编号"])
        self.assertEqual([b["重复"] for b in second["批次"]], [1, 1])
        self.assertEqual(len(list_alerts(db)), 1)
        self.assertFalse(list_alerts(db, "2025-04-22 23:58"))
        alert, = list_alerts(db, "2025-04-22 23:59")
        self.assertEqual(alert["前事实"]["报告期"], "2024年度")
        self.assertEqual([alert[side]["区间"] for side in ("前事实", "后事实")],
                         [["-7500", "-5500"], ["-4800", "-3100"]])
        self.assertEqual(alert["中点或单值变化"], "2550")
        self.assertEqual(alert["变动百分比"], "39.23")
        html = detail(db, alert, {}, "")
        for end in first["原件回查"]:
            self.assertTrue(end["逐字核对"])
            self.assertIn(end["来源地址"] + "#page=1", html)
            self.assertIn(end["PDF"], html)
        self.assertEqual(html.count("查看公开 PDF 第1页"), 2)
        self.assertIn("原始披露时分未知", html)
