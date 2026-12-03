from contextlib import closing
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

from app.local import make_server
from src.ingest.collect import DDL, raw_path


class CollectionWorkbenchTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "work.db"
        override = patch("app.local.ROOT", self.root)
        override.start()
        self.addCleanup(override.stop)
        self.server = make_server(self.path)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))
        home = self.get("/")
        self.assertIn('href="/collection"', home)
        self.token = re.search('name="token" value="([^"]+)"', home)[1]

    def get(self, route, form=None):
        body = urlencode(form).encode() if form is not None else None
        with self.opener.open(self.url + route, data=body, timeout=10) as response:
            return response.read().decode()

    def test_read_only_entry_and_explicit_mode_retry(self):
        self.assertIn("尚无已采集材料", self.get("/collection"))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertFalse(db.execute("SELECT name FROM sqlite_master WHERE name='collect_item'").fetchone())
        with patch("src.ingest.collect.collect") as collect, patch("src.ingest.collect.load_config") as load:
            with self.assertRaises(HTTPError) as denied:
                self.get("/collection", {"mode": "live", "token": "wrong"})
            self.assertEqual(denied.exception.code, 403)
            collect.assert_not_called()
            collect.return_value = dict(新增=0, 重复=0, 冲突待核=0, 忽略=0, 批次=[], 错误=["failed"])
            for mode in ("live", "demo"):
                page = self.get("/collection", {"mode": mode, "token": self.token})
                self.assertIn(f'value="{mode}">重试本次采集', page)
                load.assert_called_with(self.root, demo=mode == "demo")
            self.assertEqual(collect.call_count, 2)

    def test_priority_trace_and_registered_original(self):
        raw = b"{\"sample\":1}"
        digest = sha256(raw).hexdigest()
        original = raw_path(self.root, digest)
        original.parent.mkdir(parents=True)
        original.write_bytes(raw)
        row = dict(编号="C1", 发布时间="2026-09-01 10:00", 来源="示例公司公告", 平台="本地",
                   标题="<script>标题</script>", 得分=.9, 分流="待查证", 批次=1, 正文="<script>正文</script>",
                   公司="示例公司", 地址="javascript:abc", 原件指纹=digest, 位置映射=[{"页": 2}], 处理结果="新增")
        answer = dict(结论="来源待核", 调用记录=[{}], 待核原因=["同源"], 证据=[])
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(DDL)
            for doc in (row, dict(row, 编号="C2", 标题="次优先", 得分=.2)):
                db.execute("INSERT INTO collect_item(key,digest,payload,batch,score,route,investigation) VALUES(?,?,?,?,?,?,?)",
                           (doc["编号"], digest, json.dumps(doc), 1, doc["得分"], "待查证", json.dumps(answer)))
            db.commit()
        page = self.get("/collection")
        self.assertLess(page.index("&lt;script&gt;标题"), page.index("次优先"))
        self.assertIn("1 次工具调用", page)
        self.assertIn("来源待核", page)
        self.assertIn('href="/batches?id=1"', page)
        self.assertIn("&quot;页&quot;", page)
        self.assertNotIn("<script>", page)
        self.assertNotIn('href="javascript:', page)
        link = unescape(re.search('href="([^"]+#research)"', page)[1])
        self.assertIn("askQuery=C1", link)
        self.assertIn('action="/ask"', self.get(link))
        for value, token, code in ((digest, "", 403), ("../work.db", self.token, 404),
                                   ("0" * 64, self.token, 404)):
            with self.assertRaises(HTTPError) as denied:
                self.get("/collection/raw", {"digest": value, "token": token})
            self.assertEqual(denied.exception.code, code)
        self.assertEqual(self.get("/collection/raw", {"digest": digest, "token": self.token}), raw.decode())
        original.write_bytes(b"modified")
        with self.assertRaises(HTTPError) as corrupt:
            self.get("/collection/raw", {"digest": digest, "token": self.token})
        self.assertEqual(corrupt.exception.code, 404)

    def test_demo_to_evidence_and_research(self):
        sample = Path(__file__).resolve().parents[1] / "data/examples/V5.4-采集演示.json"
        local = self.root / "data/examples" / sample.name
        local.parent.mkdir(parents=True)
        shutil.copyfile(sample, local)
        page = self.get("/collection", {"mode": "demo", "token": self.token})
        self.assertIn("新增 6", page)
        self.assertIn("查证结果", page)
        self.assertIn("成功", page)
        links = re.findall('href="([^"]+#research)"', page)
        signing = next(unescape(link) for link in links if "askQuery=Z501" in link)
        query = parse_qs(urlsplit(signing).query)
        answer = self.get("/ask", dict(token=self.token, mode="offline", company=query["askCompany"][0],
                                       until=query["until"][0], query=query["askQuery"][0], question=query["question"][0]))
        self.assertIn("原文依据", answer)
        self.assertIn("Z501", answer)
        repeat = self.get("/collection", {"mode": "demo", "token": self.token})
        self.assertIn("新增 0", repeat)
