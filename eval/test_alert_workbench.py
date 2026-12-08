"""沿工作台实际 HTTP 入口验证预警证据、处置持久化和历史可见范围。"""
from contextlib import contextmanager
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import build_opener, ProxyHandler

from app.local import make_server


def links(html):
    return [unescape(href) for href in re.findall(r'href="([^"]+)"', html)]


def details(html):
    return [href for href in links(html) if urlsplit(href).path == "/alerts"
            and "id" in parse_qs(urlsplit(href).query) and not urlsplit(href).fragment]


@contextmanager
def running(db):
    opener = build_opener(ProxyHandler({})).open
    with make_server(db) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def visit(path, form=None):
            url = f"http://127.0.0.1:{server.server_port}" + path
            body = urlencode(form).encode() if form is not None else None
            with opener(url, data=body, timeout=10) as response:
                return response.read().decode()

        try:
            yield visit
        finally:
            server.shutdown()
            thread.join()


class AlertWorkbench(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "alerts.sqlite3"

    def seed(self, visit):
        home = visit("/")
        token = re.search(r'name="token" value="([^"]+)"', home)[1]
        entry = next(link for link in links(home) if urlsplit(link).path == "/alerts")
        visit("/cold-chain-trial", {"token": token})
        detail = details(visit(entry))[0]
        identifier = parse_qs(urlsplit(detail).query)["id"][0]
        return token, detail, identifier

    def assert_http_error(self, code, visit, path, form=None):
        with self.assertRaises(HTTPError) as caught:
            visit(path, form)
        self.assertEqual(caught.exception.code, code)
        caught.exception.close()

    def test_from_home_to_evidence_confirmation_history_and_restart(self):
        with running(self.db) as visit:
            token, detail, identifier = self.seed(visit)
            page = visit(detail)
            self.assertIn("4.08", page)
            self.assertIn('method="post" action="/alerts"', page)
            for field, value in (("token", token), ("id", identifier), ("revision", "0")):
                self.assertIn(f'name="{field}" value="{value}"', page)
            for action in ("确认", "标记误报", "撤销"):
                self.assertIn(f'name="action" value="{action}"', page)
            for anchor, document, amount in (("source-old", "T73", "735万元"),
                                             ("source-new", "T74", "705万元")):
                self.assertTrue(any(urlsplit(link).fragment == anchor for link in links(page)))
                self.assertIn(f'id="{anchor}"', page)
                self.assertIn(document, page)
                self.assertIn(amount, re.search(fr'<mark id="{anchor}">(.*?)</mark>', page, re.S)[1])
            visit("/stage-three", {"token": token})
            for company in ("岚泽公司", "望汀公司"):
                choices = details(visit("/alerts?" + urlencode(dict(company=company, status="待处理"))))
                self.assertTrue(choices)
                self.assertEqual(any(identifier in link for link in choices), company == "岚泽公司")
            fields = dict(token=token, id=identifier, action="确认", reviewer="验收研究员",
                          reason="已逐句核对两份公告", revision=0)
            self.assert_http_error(403, visit, "/alerts", dict(fields, token=""))
            self.assert_http_error(400, visit, "/alerts", dict(fields, until="2026-11-25T11:00"))
            visit("/alerts", fields)
            self.assert_http_error(409, visit, "/alerts", fields)
            for status in ("已确认", "待处理"):
                choices = details(visit("/alerts?" + urlencode(dict(company="岚泽公司", status=status))))
                self.assertEqual(any(identifier in link for link in choices), status == "已确认")
            for minute, visible in (("10:30", False), ("11:00", True)):
                params = dict(until="2026-11-25T" + minute)
                historical_home = visit("/?" + urlencode(params))
                entry = next(href for href in links(historical_home)
                             if urlsplit(href).path == "/alerts" and "id" not in parse_qs(urlsplit(href).query))
                self.assertEqual(parse_qs(urlsplit(entry).query)["until"][0].replace("T", " "),
                                 "2026-11-25 " + minute)
                choices = details(visit(entry))
                self.assertEqual(any(identifier in link for link in choices), visible)
                path = "/alerts?" + urlencode(dict(params, id=identifier))
                if visible:
                    past = visit(path)
                    self.assertIn("705万元", past)
                    self.assertNotIn("验收研究员", past)
                    self.assertNotRegex(past, r'(?i)<form[^>]*method="post"')
                else:
                    self.assert_http_error(404, visit, path)
            scoped = dict(until="2026-11-25T11:00", clock="received", id=identifier)
            self.assert_http_error(404, visit, "/alerts?" + urlencode(scoped))
            self.assert_http_error(404, visit, "/alerts?" + urlencode(dict(batch=1, side="before", id=identifier)))
            snapshot = visit("/alerts?" + urlencode(dict(batch=1, side="after", id=identifier)))
            self.assertIn("705万元", snapshot)
            self.assertNotIn("验收研究员", snapshot)

        with running(self.db) as reopened:
            persisted = reopened(detail)
            self.assertIn("验收研究员", persisted)
            self.assertIn("已确认", persisted)
            self.assertIn("已逐句核对两份公告", persisted)

    def test_misreport_and_evidence_backed_withdrawal(self):
        with running(self.db) as visit:
            token, detail, identifier = self.seed(visit)
            fields = dict(token=token, id=identifier, revision=0, reviewer="核验员")
            reason = "原金额的适用范围需要复核"
            visit("/alerts", dict(fields, action="标记误报", reason=reason))
            self.assertIn(reason, visit(detail))
            self.assertTrue(details(visit("/alerts?" + urlencode(dict(status="误报")))))

            # 在独立提醒上撤销，避免把标记误报当作撤销的必要前置动作。
            quote = "本公司更正2026年11月25日公告：合同编号LX-712的合同金额由705万元更正为690万元。"
            visit("/import", dict(token=token, 编号="T75", 发布时间="2026-11-26T09:00",
                                  来源="岚泽公司公告", 正文=quote))
            current = next(link for link in details(visit("/alerts?" + urlencode(dict(status="待处理"))))
                           if identifier not in link)
            second_id = parse_qs(urlsplit(current).query)["id"][0]
            correction = quote.replace("25日", "26日").replace("由705万元更正为690", "由690万元更正为680")
            visit("/import", dict(token=token, 编号="T76", 发布时间="2026-11-27T09:00",
                                  来源="岚泽公司公告", 正文=correction))
            withdraw = dict(fields, id=second_id, action="撤销", reason="后续公告再次更正原金额",
                            document="T76", quote=correction)
            self.assert_http_error(400, visit, "/alerts", dict(withdraw, quote="这句话没有出现在原文"))
            visit("/alerts", withdraw)
            withdrawn = visit(current)
            for value in ("已撤销", withdraw["reason"], "T76", correction):
                self.assertIn(value, withdrawn)
