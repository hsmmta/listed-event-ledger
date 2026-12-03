import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.ingest.collect import collect, dashboard, raw_path
from src.ingest.tushare_feed import fetch_announcements


class CollectionPipeline(unittest.TestCase):
    def test_fault_then_resume_conflict_and_original(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            inbox = root / "in"
            inbox.mkdir()
            source = inbox / "a.json"
            config = {"sources": [{"type": "local", "name": "投递", "path": "in"}]}
            row = dict(编号="A", 发布时间="2026-11-25 12:00", 来源="甲公司公告", 正文="原始正文")
            source.write_text(json.dumps(row), "utf8")
            db = sqlite3.connect(root / "db")
            self.addCleanup(db.close)
            first = collect(db, config, root=root)
            self.assertEqual(first["新增"], 1)
            original = dashboard(db)["材料"][0]["原件指纹"]
            source.write_text("{", "utf8")
            self.assertTrue(collect(db, config, root=root)["错误"])
            source.write_text(json.dumps({**row, "正文":"同编号的不同正文"}), "utf8")
            db.close()
            db = sqlite3.connect(root / "db")
            self.addCleanup(db.close)
            self.assertEqual(collect(db, config, root=root)["冲突待核"], 1)
            self.assertEqual(collect(db, config, root=root)["批次"], [])
            self.assertEqual(json.loads(raw_path(root, original).read_bytes())["正文"], "原始正文")
            with patch("src.ingest.collect.apply_model", side_effect=RuntimeError("模拟离线")):
                result = collect(db, config, root=root, model="失效模型")
                self.assertTrue(result["错误"])
                self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 1)
            db.close()

    def test_exception_during_registration_rolls_back_batch_and_cursor(self):
        from contextlib import closing
        with TemporaryDirectory() as folder, closing(sqlite3.connect(":memory:")) as db:
            root = Path(folder)
            inbox = root / "in"
            inbox.mkdir()
            config = {"sources": [{"type":"local","name":"接入","path":"in"}]}
            collect(db, config, root=root)
            row = dict(编号="A", 发布时间="2026-11-25 12:00", 来源="甲公司公告", 正文="示例")
            (inbox/"a.json").write_text(json.dumps(row),"utf8")
            before = db.execute("SELECT cursor FROM collect_source").fetchone()
            db.execute("CREATE TRIGGER fail BEFORE INSERT ON collect_item BEGIN SELECT raise(abort,'验收中断'); END")
            self.assertTrue(collect(db, config, root=root)["错误"])
            self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT cursor FROM collect_source").fetchone(), before)
            db.execute("DROP TRIGGER fail")
            self.assertEqual(collect(db, config, root=root)["新增"], 1)

    def test_tushare_requires_specific_grant_and_reads_fields(self):
        source = dict(type="tushare", codes=["000001.SZ"], start_date="2026-11-15")
        with patch.dict("os.environ", {"TUSHARE_TOKEN":""}):
            with self.assertRaisesRegex(ValueError, "TUSHARE_TOKEN"):
                fetch_announcements(source, None)
        with patch.dict("os.environ", {"TUSHARE_TOKEN":"fixture"}), patch("requests.Session") as session, \
             patch("src.ingest.tushare_feed.download_pdf", return_value=b"fixture"), \
             patch("src.ingest.tushare_feed.pdf_text", return_value=("正文", [{"页码":1}])):
            response = session.return_value.__enter__.return_value.post.return_value
            response.status_code = 200
            response.json.return_value = {"code":0, "data":{"fields":["ts_code","ann_date","title","name","url","rec_time"],
                "items":[["000001.SZ","20261121","公告","例公司","https://example.test/a.pdf","2026-11-21 13:20:00"]]}}
            items, cursor = fetch_announcements(source,None)
            self.assertEqual(items[0]["来源"], "例公司公告")
            self.assertEqual(items[0]["发布时间"], "2026-11-21 13:20")
            self.assertEqual(fetch_announcements(source,cursor)[0], [])
