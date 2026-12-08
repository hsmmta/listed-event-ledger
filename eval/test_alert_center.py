from contextlib import closing
import json
import sqlite3
import unittest

from eval.test_batch_alerts import sample
from src.common.replay import Replay
from src.common.storage import initialize
from src.ingest.materials import ingest_batch
from src.verify.alert_center import AlertConflict, AlertNotFound, act_on_alert, get_alert, list_alerts


class AlertCenterTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.old, self.new = sample("岚泽冷链试用")[-2:]
        self.batch, _, _ = ingest_batch(self.db, [self.old, self.new])
        self.alert, = list_alerts(self.db)
        self.key = self.alert["预警编号"]

    def test_public_and_received_replay_have_separate_meanings(self):
        self.assertEqual(list_alerts(self.db, self.old["发布时间"]), [])
        public = get_alert(self.db, self.key, self.new["发布时间"])
        self.assertEqual((public["状态"], public["发现时间"], public["批次"]), ("待处理", "", None))
        with self.assertRaises(AlertNotFound):
            get_alert(self.db, self.key, self.new["发布时间"], Replay(clock="received"))
        now = self.alert["发现时间"][:16]
        self.assertEqual(len(list_alerts(self.db, now, Replay(clock="received"))), 1)

    def test_actions_after_batch_are_not_in_the_batch_snapshot(self):
        change = act_on_alert(self.db, self.key, "确认", 0, "研究员")
        self.assertEqual(change["状态"], "已确认")
        with self.assertRaises(AlertConflict):
            act_on_alert(self.db, self.key, "标记误报", 0, "另一人", "过期表单")
        self.assertEqual(get_alert(self.db, self.key, self.new["发布时间"])["处理历史"], [])
        self.assertEqual(get_alert(self.db, self.key, replay=Replay(batch=self.batch))["处理历史"], [])
        batch, _, _ = ingest_batch(self.db, [self.old])
        self.assertEqual(get_alert(self.db, self.key, replay=Replay(batch=batch, side="before"))["状态"], "已确认")

    def test_batch_after_includes_discovery_across_minute_boundary(self):
        item = self.alert.copy()
        item["发现时间"] = "2026-12-07 15:01:02.000+08:00"
        self.db.execute("UPDATE alerts SET detail=? WHERE id=?", (json.dumps(item), self.key))
        scope = Replay(clock="received", batch=self.batch, side="after", minute="2026-12-07 15:00")
        self.assertEqual(get_alert(self.db, self.key, replay=scope)["发现时间"], item["发现时间"])
        with self.assertRaises(AlertNotFound):
            get_alert(self.db, self.key, "2026-12-07 15:00", scope)

    def test_retraction_requires_later_same_matter_and_unique_text(self):
        later = dict(self.new, 编号="T75", 发布时间="2026-11-26 09:00",
                     正文=self.new["正文"].replace("705万元", "690万元").replace("735万元", "705万元"))
        ingest_batch(self.db, [later])
        for doc, quote in [(self.old["编号"], self.old["正文"]), ("T75", "不存在的原文")]:
            with self.assertRaises(ValueError):
                act_on_alert(self.db, self.key, "撤销", 0, "核验员", "后续公告澄清", doc, quote)
        corrected = act_on_alert(self.db, self.key, "撤销", 0, "核验员", "后续公告澄清", "T75", "690万元")
        change, = corrected["处理历史"]
        self.assertEqual(change["依据材料"], "T75")
        self.assertEqual(later["正文"][change["起点"]:change["终点"]], "690万元")
        self.assertEqual(corrected["依据"], ["T73", "T74"])
        self.assertEqual(list_alerts(self.db, company="岚泽公司", status="已撤销"), [corrected])

    def test_older_read_only_schema_is_empty(self):
        with closing(sqlite3.connect(":memory:")) as legacy:
            self.assertEqual(list_alerts(legacy), [])

    def test_explicit_withdrawal_notice_without_full_contract_fields(self):
        quote = "公司撤回T74号公告，原签署金额仍然有效。"
        notice = dict(self.new, 编号="T76", 发布时间="2026-11-27 10:00", 正文=quote)
        ingest_batch(self.db, [notice])
        result = act_on_alert(self.db, self.key, "撤销", 0, "研究员", "触发公告已撤回", "T76", quote)
        self.assertEqual(result["状态"], "已撤销")
