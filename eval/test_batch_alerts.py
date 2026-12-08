import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from src.common.storage import initialize
from src.ingest.materials import batch_changes, batch_record, ingest_batch, replay_payload


def sample(name):
    path = Path(__file__).resolve().parents[1] / "data/examples" / (name + ".json")
    return json.loads(path.read_text("utf-8"))["材料"]


class BatchAlerts(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "alerts.db"
        self.connect()
        self.old, self.new = sample("岚泽冷链试用")[-2:]

    def connect(self):
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)

    def put(self, *rows):
        batch, _, _ = ingest_batch(self.db, list(rows))
        return batch_record(self.db, batch)

    def test_correction_chain_replay_and_restart(self):
        self.assertEqual(self.put(self.old)["预警"], [])
        record = self.put(self.new)
        first, = record["预警"]
        self.assertEqual(first["变动百分比"], "-4.08")
        self.assertEqual(first["接收时间"], record["接收时间"])
        self.assertGreaterEqual(first["发现时间"], record["接收时间"])
        self.assertEqual(first["披露时间"], self.new["发布时间"])
        self.assertEqual(first["版本"], "demo-2")
        self.db.close()
        self.connect()
        self.assertEqual(self.put(*replay_payload(record)["材料"], dict(self.new, 编号="别名"))["预警"], [])
        again = dict(self.new, 编号="T75", 发布时间="2026-11-26 09:00",
                     正文=self.new["正文"].replace("705万元", "690万元").replace("735万元", "705万元"))
        updated = self.put(again)
        second, = updated["预警"]
        links = batch_changes(self.db, updated["批次"])["新增"]["核验判断"]
        self.assertTrue(any([ref["材料"] for ref in link["依据"]] == ["T74", "T75"] for link in links))
        self.assertEqual(second["上一条预警"], first["预警编号"])
        self.assertEqual(second["依据"], ["T74", "T75"])
        for fact, row in zip((second["前事实"], second["后事实"]), (self.new, again)):
            self.assertEqual(fact["引文"], row["正文"][fact["起点"]:fact["终点"]])
        self.assertEqual(self.db.execute("SELECT count(*) FROM alerts").fetchone()[0], 2)

    def test_late_evidence_and_unconfirmed_sources(self):
        wrong = dict(self.new, 编号="错主体", 来源="望汀公司公告")
        rumor = dict(self.new, 编号="转述", 来源="市场简讯")
        initial = self.put(self.new, wrong, rumor)
        self.assertEqual(initial["预警"], [])
        pending = batch_changes(self.db, initial["批次"])["预警待核"]
        self.assertEqual({r["材料"] for r in pending}, {"T74", "错主体", "转述"})
        alert, = self.put(self.old)["预警"]
        self.assertEqual(alert["依据"], ["T73", "T74"])

    def test_cross_unit_signature_quote_in_graph(self):
        correction = dict(self.new, 正文=self.new["正文"].replace("735万元", "7350000元"))
        batch = self.put(self.old, correction)
        alert, = batch["预警"]
        self.assertEqual(alert["变动百分比"], "-4.08")
        changes = batch_changes(self.db, batch["批次"])
        self.assertEqual(changes["状态"], "已比较")
        judgment, = changes["新增"]["核验判断"]
        self.assertEqual(judgment["依据"][0]["引句"], "合同金额为735万元")

    def test_development_contract_trial(self):
        from eval.contract_alert_trial import run
        result = run(self.db)
        self.assertTrue(result["通过"], (result["指标"], result["检查"]))
        self.assertEqual((result["指标"]["实报"], len(result["原件定位"])), (2, 4))

    def test_forecast_and_status_follow_approved_scope(self):
        alerts = self.put(*sample("来源与业绩"), *sample("V5.3-合同终止"))["预警"]
        self.assertEqual({tuple(a["依据"]) for a in alerts}, {("P01", "P02"), ("Z501", "Z502")})

    def test_rollback_is_atomic(self):
        self.db.execute("BEGIN IMMEDIATE")
        batch, _, _ = ingest_batch(self.db, [self.old, self.new], outer_transaction=True)
        self.assertEqual(len(batch_record(self.db, batch)["预警"]), 1)
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM alerts").fetchone()[0], 0)
        self.assertEqual(len(self.put(self.old, self.new)["预警"]), 1)

    def test_unwatched_company(self):
        alerts = self.put(*(dict(row, 来源="未关注公司公告") for row in (self.old, self.new)))["预警"]
        self.assertEqual(alerts, [])

    def test_upgrade_does_not_reannounce_existing_history(self):
        archived = self.put(self.old, self.new)
        # 仅在临时测试库模拟 V5.10 的表结构与批次报告。
        self.db.execute("DROP TABLE alerts")
        original = batch_changes(self.db, archived["批次"])
        del original["预警待核"]
        self.db.execute("UPDATE graph_changes SET report=? WHERE batch_id=?",
                        (json.dumps(original), archived["批次"]))
        self.db.commit()
        self.db.close()
        self.connect()
        old_record = batch_record(self.db, archived["批次"])
        self.assertEqual(old_record["明细"], archived["明细"])
        self.assertEqual(old_record["预警"], [])
        self.assertEqual(self.put(sample("来源与业绩")[0])["预警"], [])
