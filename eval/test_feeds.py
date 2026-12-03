from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.ingest.feeds import TWSE, fetch, pdf_text


class FeedTests(unittest.TestCase):
    def test_inbox_attachment_late_arrival_and_change(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = {"type": "local", "path": tmp}
            record = dict(编号="A", 来源="发行人", 发布时间="2026-12-02 14:23", 原件路径="公告.txt")
            manifest = folder / "a.json"
            manifest.write_text(json.dumps({"材料": [record]}), encoding="utf-8")
            attachment = folder / record["原件路径"]
            attachment.write_text("合同已签署。", encoding="utf-8")
            items, cursor = fetch(source, None)
            self.assertEqual(items[0]["来源"], record["来源"])
            self.assertEqual(items[0]["原件"], attachment.read_bytes())
            self.assertEqual(items[0]["位置映射"][0]["终点"], len("合同已签署。"))
            self.assertFalse(fetch(source, cursor)[0])
            earlier = dict(编号="B", 来源="发行人", 发布时间="2026-11-20 10:00", 正文="更早的材料")
            manifest.write_text(json.dumps({"材料": [record, earlier]}), encoding="utf-8")
            items, cursor = fetch(source, cursor)
            self.assertEqual([x["编号"] for x in items], ["B"])
            self.assertEqual(items[0]["原件"], manifest.read_bytes())
            attachment.write_text("合同终止。", encoding="utf-8")
            self.assertEqual(fetch(source, cursor)[0][0]["正文"], "合同终止。")

    def test_pdf_positions_use_reported_pages(self):
        try:
            from pypdf import PdfWriter
            from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
        except ImportError:
            self.skipTest("缺少 PDF 可选依赖 pypdf")
        writer = PdfWriter()
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        for word in ["first", "second"]:
            page = writer.add_blank_page(width=400, height=500)
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
            content = DecodedStreamObject()
            content.set_data(f"BT /F1 12 Tf 20 50 Td ({word}) Tj ET".encode())
            page[NameObject("/Contents")] = content
        output = BytesIO()
        writer.write(output)
        text, positions = pdf_text(output.getvalue())
        self.assertEqual([(p["页码"], text[p["起点"]:p["终点"]]) for p in positions], [(1, "first"), (2, "second")])

    def test_twse_preserves_row_bytes_and_speaking_time(self):
        original = json.dumps({"出表日期":"1151203", "發言日期":"1151202", "發言時間":"95631",
                               "公司代號":"5706", "公司名稱":"鳳凰", "主旨 ":"法說會", "說明":"說明一"},
                              ensure_ascii=False).encode()
        with patch("src.ingest.feeds._download", return_value=b"[\n" + original + b"\n]") as download:
            items, cursor = fetch({"type": "twse"}, None)
            item = items[0]
            self.assertEqual(item["原件"], original)
            self.assertEqual((item["发布时间"], item["股票代码"]), ("2026-12-02 09:56", "5706"))
            self.assertEqual(item["位置映射"][0]["定位"], "/說明")
            self.assertEqual(item["地址"], TWSE)
            self.assertFalse(fetch({"type": "twse"}, cursor)[0])
            self.assertEqual(download.call_count, 2)

    def test_rss_and_atom_same_site_pagination(self):
        xml = b"""<rss xmlns:atom="http://www.w3.org/2005/Atom"><channel>
          <atom:link rel="next" href="/page2"/><item><guid>one</guid><title>One</title>
          <source>Issuer</source><pubDate>Wed, 02 Dec 2026 18:00:00 GMT</pubDate>
          <description><![CDATA[<p>First</p>]]></description></item></channel></rss>"""
        atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>two</id>
          <title>Two</title><link href="/articles/two"/><published>2026-12-02T20:00:00Z</published>
          <updated>2026-12-03T20:00:00Z</updated><summary>Second</summary></entry></feed>"""
        source = {"type": "rss", "url": "https://feed.example/items", "publisher": "Media"}
        with patch("src.ingest.feeds._download", side_effect=[xml, atom]), patch("src.ingest.feeds.time.sleep"):
            items, _ = fetch(source)
        self.assertEqual([r["来源"] for r in items], ["Issuer", "Media"])
        self.assertEqual([r["正文"] for r in items], ["First", "Second"])
        self.assertEqual(items[0]["发布时间"], "2026-12-03 02:00")
        self.assertEqual(items[1]["发布时间"], "2026-12-03 04:00")
        self.assertEqual(items[1]["地址"], "https://feed.example/articles/two")
        with patch("src.ingest.feeds._download", return_value=xml), self.assertRaisesRegex(ValueError, "分页"):
            fetch({**source, "max_pages": 1})

    def test_malformed_feed_fails_instead_of_empty_success(self):
        with patch("src.ingest.feeds._download", return_value=b"<html/>"), self.assertRaisesRegex(ValueError, "格式"):
            fetch({"type": "rss", "url": "https://feed.example/items"})


if __name__ == "__main__":
    unittest.main()
