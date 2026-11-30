from contextlib import closing
from html import unescape
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler

from app.local import make_server
from eval.test_event_tracker import sample
from src.ingest.materials import ingest
from src.verify.amount_review import correct_amount


class ResearchWorkbenchTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "demo.sqlite3"
        server = make_server(path)
        self.addCleanup(server.server_close)
        with closing(sqlite3.connect(path)) as db:
            for file in ("E01-E05.json", "B01-B08.json", "R01-金额复核.json", "来源与业绩.json"):
                self.assertFalse(ingest(db, sample(file))[1])
            correct_amount(db, "R01", 0, "608万元", "演示研究员", "区分草案和签约价")
            db.execute("UPDATE amount_reviews SET reviewed='2026-11-23 10:00:00+08:00'")
            db.commit()
        thread = Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.http = build_opener(ProxyHandler({}))
        self.token = re.search('name="token" value="([^"]+)"', self.get("/")).group(1)

    def get(self, path, data=None):
        with self.http.open(self.url + path, data=data, timeout=6) as response:
            return response.read().decode()

    def ask(self, **changes):
        fields = dict(token=self.token, company="渚江公司", query="排水监测", until="2026-11-20T16:00",
                      mode="offline", question="合同金额为何变化？")
        fields.update(changes)
        return self.get("/ask", urlencode(fields).encode())

    def test_source_graph_brief_and_followup(self):
        result = self.ask()
        self.assertIn("公司更正原披露", result)
        target = unescape(re.search('href="([^"]+#quote-[^"]+)"', result)[1])
        self.assertIn('id="' + target.split("#")[1] + '"', self.get(target))
        download = unescape(re.search('href="([^"]+download=1)"', result)[1])
        with self.http.open(self.url + download) as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertIn("公司更正披露", response.read().decode())
        params = dict(company="清浦公司", query="滨海供水", question="那这家呢？", previous_intent="金额")
        before = self.ask(**params, until="2026-11-23T09:59")
        self.assertIn("待人工复核", before)
        self.assertNotIn("演示研究员", before)
        after = self.ask(**params, until="2026-11-23T10:00")
        self.assertIn("复核依据", after)
        self.assertIn("演示研究员", after)
        self.assertIn("680万元 → 608万元", after)
        self.assertNotIn("E04", after)
        download = unescape(re.search('href="([^"]+download=1)"', after)[1])
        self.assertIn("研究者修正抽取", self.get(download))

    def test_candidates_unknown_and_source_chain(self):
        params = dict(company="澄浦公司", query="北港仓储", question="当时签没签？")
        ambiguous = self.ask(**params)
        choices = re.findall('data-choice="([^"]+)"', ambiguous)
        self.assertEqual(len(choices), 2)
        params["query"] = choices[0]
        self.assertIn("已公告签署", self.ask(**params))
        empty = self.ask(until="2026-11-16T12:00")
        self.assertIn("暂缓形成事项结论", empty)
        self.assertNotIn("下载公司简报", empty)
        self.assertIn("合同金额及其变化原因待核", self.ask(until="2026-11-18T15:00"))
        origin = self.ask(company="望汀公司", query="河道遥测", question="S01、S02、S03是否同源？")
        self.assertEqual(origin.count("引用上游"), 2)
        with self.assertRaises(HTTPError) as error:
            self.ask(token="bad")
        self.assertEqual(error.exception.code, 403)
