from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from eval.test_event_tracker import sample
from eval.test_v4_acceptance import workbench
from src.common.storage import initialize
from src.ingest.materials import batch_record, ingest_batch


class IntakeAcceptance(unittest.TestCase):
    def test_reopen_conflict_and_replay(self):
        rows = sample("V5.0-接入批次.json")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "trial.sqlite3"
            with workbench(path) as read:
                token = re.search('name="token" value="([^"]+)"', read("/"))[1]
                self.assertIn("批次 1", read("/intake-trial", {"token": token}))
            with workbench(path) as read:
                self.assertIn("冲突待核", read("/batches?id=1"))
                self.assertIn("V5.0-接入批次.json", read("/batches"))
                replay = json.loads(read("/batches?id=1&download=1"))["材料"]
                self.assertEqual(replay, rows)
            with closing(sqlite3.connect(path)) as db:
                record = batch_record(db, 1)
                self.assertIn("sha256:", record["本体版本"])
                items = record["明细"]
                self.assertEqual([x["处理结果"] for x in items], ["新增", "重复", "冲突待核"])
                self.assertNotEqual(items[0]["获取时间"], rows[0]["发布时间"])
                self.assertNotEqual(items[2]["对照指纹"], items[2]["内容指纹"])
                self.assertEqual(db.execute("SELECT body FROM documents").fetchall(), [(rows[0]["正文"],)])
            with closing(sqlite3.connect(":memory:")) as db:
                initialize(db)
                other, _, _ = ingest_batch(db, replay)
                self.assertEqual(batch_record(db, other)["明细"], items)

    def test_concurrent_arrival_and_missing_acquisition_time(self):
        row = sample("E01-E05.json")[2]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "intake.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                initialize(db)
            def submit():
                with closing(sqlite3.connect(path)) as db:
                    bid, _, _ = ingest_batch(db, [row])
                    return batch_record(db, bid)
            with ThreadPoolExecutor(2) as pool:
                results = [f.result() for f in [pool.submit(submit), pool.submit(submit)]]
            self.assertEqual(sorted(r["明细"][0]["处理结果"] for r in results), ["新增", "重复"])
            for r in results:
                self.assertEqual(r["明细"][0]["获取时间"], r["接收时间"][:16])

    def test_old_database_and_invalid_input(self):
        with closing(sqlite3.connect(":memory:")) as db:
            initialize(db)
            row = sample("E01-E05.json")[2]
            ingest_batch(db, [row])
            db.executescript("DROP TABLE graph_changes; DROP TABLE intake_items; DROP TABLE intake_batches;")
            initialize(db)
            self.assertEqual(db.execute("SELECT count(*) FROM intake_batches").fetchone()[0], 0)
            bid, _, _ = ingest_batch(db, [dict(row, 获取时间="日期缺失"), row])
            items = batch_record(db, bid)["明细"]
            self.assertEqual([x["处理结果"] for x in items], ["失败", "重复"])
            self.assertIsNone(items[0]["获取时间"])
            self.assertEqual(items[0]["原始输入"]["获取时间"], "日期缺失")
            alias = dict(row, 编号="另一编号")
            bid, _, _ = ingest_batch(db, [alias, dict(alias, 正文="不同版本")])
            alias_items = batch_record(db, bid)["明细"]
            self.assertEqual([x["处理结果"] for x in alias_items], ["重复", "冲突待核"])
            self.assertEqual(alias_items[1]["对照材料"], row["编号"])
