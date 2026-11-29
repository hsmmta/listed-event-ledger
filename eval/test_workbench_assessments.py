from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import ProxyHandler, build_opener
import unittest

from app.local import make_server
from app.preview import quote_anchor
from eval.test_event_tracker import sample
from src.ingest.materials import ingest


class WorkbenchAssessmentTest(unittest.TestCase):
    def test_assessments_share_history_and_link_to_exact_original(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "workbench.sqlite3"
            with make_server(path) as server:
                batch = sample("E01-E05.json")
                with closing(sqlite3.connect(path)) as db:
                    ingest(db, batch)
                thread = Thread(target=server.serve_forever)
                thread.start()
                http = build_opener(ProxyHandler({}))
                try:
                    for end, count in [("11-18T15:00", 0), ("11-18T16:00", 1),
                                       ("11-20T15:59", 2), ("11-20T16:00", 3)]:
                        url = f"http://127.0.0.1:{server.server_port}/?until=2026-{end}"
                        with http.open(url, timeout=5) as response:
                            html = response.read().decode()
                        self.assertEqual(html.count('class="assessment"'), count)
                        self.assertEqual("R3 · 金额更正" in html, count == 3)
                    amount = "合同金额为680万元"
                    start = batch[2]["正文"].index(amount)
                    target = quote_anchor("E03", start, start + len(amount))
                    self.assertIn(f'href="#{target}"', html)
                    self.assertEqual(html.count(f'id="{target}">{amount}</mark>'), 1)
                    self.assertIn("首次可用 <time>2026-11-20 16:00", html)
                finally:
                    server.shutdown()
                    thread.join()
