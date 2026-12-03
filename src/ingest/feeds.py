"""公告与经授权的订阅源。游标仅在调用者成功提交批次后保存。

本地清单每轮重扫，按条目、位置及附件内容识别迟到与修订。TWSE 只提供每日
快照；RSS/Atom 按同站 rel=next 分页，停机超出源保留窗口需投递历史清单补收。
网络错误、限流、分页超限和无法解析的原件使整次 fetch 失败，旧游标仍可重试。
"""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlsplit
import xml.etree.ElementTree as ET


TWSE = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
SHANGHAI = timezone(timedelta(hours=8))
LIMIT = 32 * 1024 * 1024


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _published(value, local=False):
    value = value.strip()
    try:
        if not re.search(r"[ T]\d{2}:\d{2}", value):
            raise ValueError("缺少发布时间")
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        dt = parsedate_to_datetime(value)
    if dt.tzinfo is None:
        if not local:
            raise ValueError("网络源发布时间缺少时区")
        dt = dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")


def _position(text, where, start=0):
    return {"起点": start, "终点": start + len(text), "定位": where}


def pdf_text(raw):
    """按 PDF 页抽取可检索文字，返回正文和 0 起、半开区间字符位置。"""
    from pypdf import PdfReader
    pages, positions, start = [], [], 0
    for n, page in enumerate(PdfReader(BytesIO(raw)).pages, 1):
        content = (page.extract_text() or "").strip()
        if not content:
            raise ValueError(f"PDF 第{n}页无可抽取文字，请核对页面并提供带文本层的文件")
        pages.append(content)
        positions.append(dict(_position(content, f"第{n}页", start), 页码=n))
        start += len(content) + 1
    if not pages:
        raise ValueError("PDF 缺少页面")
    return "\n".join(pages), positions


def _manifests(source):
    path = Path(source.get("path", "data/raw/inbox")).resolve()
    files = sorted(path.rglob("*.json")) if path.is_dir() else [path]
    for file in files:
        raw = file.read_bytes()
        data = json.loads(raw)
        if isinstance(data, dict) and "材料" in data:
            rows, base = data["材料"], "/材料"
        elif isinstance(data, list):
            rows, base = data, ""
        else:
            rows, base = [data], None
        if not isinstance(rows, list):
            raise ValueError(f"{file.name} 需要材料数组")
        for index, row in enumerate(rows):
            pointer = "" if base is None else f"{base}/{index}"
            locator = pointer + "/正文"
            original = raw
            location = file.as_uri() + "#" + pointer
            if "原件路径" in row:
                attachment = (file.parent / row["原件路径"]).resolve()
                if not attachment.is_relative_to(file.parent.resolve()):
                    raise ValueError("原件路径超出清单目录")
                original = attachment.read_bytes()
                if attachment.suffix.lower() == ".pdf":
                    body, positions = pdf_text(original)
                elif attachment.suffix.lower() == ".txt":
                    body = original.decode("utf-8-sig").strip()
                    positions = [_position(body, "TXT正文")]
                else:
                    raise ValueError("原件路径仅支持 TXT 或 PDF")
                location = attachment.as_uri()
            else:
                body = row["正文"].strip()
                positions = [_position(body, locator)]
            if not body or not row["来源"].strip() or not row["编号"].strip():
                raise ValueError(f"{file.name} {pointer} 缺少编号、来源或正文")
            item = {**row, "编号":row["编号"].strip(), "发布时间":_published(row["发布时间"], True),
                    "来源":row["来源"].strip(), "正文":body, "地址":row.get("地址") or location,
                    "原件":original, "位置映射":positions, "标题":row.get("标题") or row["编号"],
                    "平台":row.get("平台") or source.get("platform") or source.get("name", "本地投递")}
            # 同一清单的其它项变动，不构成本条更新。
            yield item, [str(file), pointer, row, sha256(original).hexdigest() if "原件路径" in row else None]


class RateLimited(ValueError):
    def __init__(self, header):
        try:
            self.seconds = int(header)
        except (TypeError, ValueError):
            try:
                self.seconds = int(parsedate_to_datetime(header).timestamp() - time.time()) + 1
            except (ValueError, TypeError, OverflowError):
                self.seconds = 3600
        self.seconds = max(1, self.seconds)
        super().__init__(f"HTTP 429 限流；{self.seconds} 秒后再试")


def _download(url, source):
    import requests
    if urlsplit(url).scheme != "https":
        raise ValueError("网络订阅需要 HTTPS")
    timeout = float(source.get("timeout", 20))
    if not 0 < timeout <= 120:
        raise ValueError("timeout 范围应为 (0,120] 秒")
    headers = {"User-Agent": source.get("user_agent", "ListedCompanyFeed/1.0")}
    # 显式配置下载地址，重定向由操作者核实后更新配置。
    with requests.get(url, headers=headers, timeout=(timeout, timeout), stream=True,
                      allow_redirects=False) as response:
        if response.status_code == 429:
            raise RateLimited(response.headers.get("Retry-After"))
        if 300 <= response.status_code < 400:
            raise ValueError(f"HTTP {response.status_code}：请核对信源最新地址")
        response.raise_for_status()
        chunks = bytearray()
        for chunk in response.iter_content(65536):
            chunks.extend(chunk)
            if len(chunks) > LIMIT:
                raise ValueError("信源响应超过 32 MiB")
    return bytes(chunks)


def _json_objects(raw):
    """保留每条 JSON 原件的准确字节，用 JSON 解码器确定对象结束位置。"""
    text = raw.decode("utf-8-sig")
    # 前置完整校验，避免截断的清单提交部分记录。
    if not isinstance(json.loads(text), list):
        raise ValueError("TWSE 应返回 JSON 数组")
    decoder = json.JSONDecoder()
    pos = text.index("[") + 1
    while True:
        pos = re.compile(r"\s*").match(text, pos).end()
        if text[pos] == "]":
            return
        row, end = decoder.raw_decode(text, pos)
        yield row, text[pos:end].encode("utf-8")
        pos = re.compile(r"\s*").match(text, end).end()
        if text[pos] == ",":
            pos += 1


def _twse(source):
    for data, original in _json_objects(_download(TWSE, source)):
        row = {key.strip(): value for key, value in data.items()}
        day, clock = row["發言日期"], row["發言時間"].zfill(6)
        dt = datetime.strptime(str(1911 + int(day[:-4])) + day[-4:] + clock, "%Y%m%d%H%M%S")
        title, body = row["主旨"].strip(), row["說明"].strip()
        if not title or not body:
            raise ValueError("TWSE 记录缺少主旨或说明")
        code = row["公司代號"]
        key = f"TWSE-{code}-{day}-{clock}-{_digest(title)[:12]}"
        item = dict(编号=key, 发布时间=dt.strftime("%Y-%m-%d %H:%M"), 来源=row["公司名稱"],
                    平台="臺灣證券交易所", 股票代码=code, 类型="公司公告", 标题=title, 正文=body,
                    地址=TWSE, 原件=original, 位置映射=[_position(body, "/說明")],
                    数据集="金融監督管理委員會證券期貨局 · 上市公司每日重大訊息",
                    许可="https://data.gov.tw/license")
        yield item, data


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _rss_page(raw, url, source):
    root = ET.fromstring(raw)
    if root.tag == "{http://www.w3.org/2005/Atom}feed":
        channel, entry_tag = root, "entry"
    elif root.tag == "rss" and root.find("channel") is not None:
        channel, entry_tag = root.find("channel"), "item"
    else:
        raise ValueError("未知订阅格式，需要 RSS 2.0 或 Atom 1.0")
    items = []
    for index, entry in enumerate(channel.findall("{*}" + entry_tag)):
        def field(*names):
            for name in names:
                value = entry.findtext("{*}" + name)
                if value and value.strip():
                    return value.strip()
            return ""

        link = field("link") or next((el.get("href") for el in entry.findall("{*}link")
                                      if el.get("rel", "alternate") == "alternate"), "")
        key = field("guid", "id") or link
        if not key:
            raise ValueError("订阅条目缺少 GUID、ID 或链接")
        title = field("title")
        for tag in ["encoded", "content", "description", "summary"]:
            node = entry.find("{*}" + tag)
            if node is not None and "".join(node.itertext()).strip():
                break
        else:
            raise ValueError(f"{key} 缺少订阅正文或摘要")
        content = "".join(node.itertext()).strip()
        if tag in ("encoded", "description") or node.get("type") == "html":
            parser = _HTMLText()
            parser.feed(content)
            parser.close()
            content = " ".join(t.strip() for t in parser.parts if t.strip())
        if not content:
            raise ValueError(f"{key} 订阅正文或摘要为空")
        publisher = entry.findtext("{*}source/{*}title") or field("source") or source.get("publisher")
        if not publisher or not publisher.strip():
            raise ValueError("缺少原发布者，请为原创订阅配置 publisher 或提供 source 字段")
        # updated 是最后修改时间，不能充当首次披露时间。
        date = _published(field("pubDate", "published", "date"))
        address = urljoin(url, link) if link else url
        item = dict(编号="RSS-" + _digest([source["url"], key])[:24], 发布时间=date, 来源=publisher.strip(),
                    平台=source.get("platform") or source.get("name", urlsplit(url).netloc),
                    正文=content, 标题=title or key, 地址=address, 原件=raw, 类型="订阅材料",
                    位置映射=[_position(content, f"{entry_tag}[{index+1}]/{tag}")])
        items.append((item, [ET.tostring(entry, encoding="unicode"), address]))
    next_url = next((el.get("href") for el in channel.findall("{*}link") if el.get("rel") == "next"), None)
    return items, urljoin(url, next_url) if next_url else None


def _rss(source):
    url = source["url"]
    seen = set()
    while url:
        if url in seen or len(seen) >= int(source.get("max_pages", 10)):
            raise ValueError("订阅分页循环或超过 max_pages，请核对来源")
        if urlsplit(url).netloc != urlsplit(source["url"]).netloc:
            raise ValueError("订阅 next 指向其他站点，请核对授权范围")
        if seen:
            time.sleep(1)
        seen.add(url)
        records, url = _rss_page(_download(url, source), url, source)
        yield from records


def fetch(source, cursor=None):
    """返回新增/变更记录和 JSON 游标；清空游标可重放当前可见窗口。"""
    if source["type"] == "tushare":
        from src.ingest.tushare_feed import fetch_announcements
        return fetch_announcements(source, cursor)
    adapter = {"twse": _twse, "local": _manifests, "rss": _rss}.get(source["type"])
    if adapter is None:
        raise ValueError(f"未知信源类型 {source['type']}")
    old = set((cursor or {}).get("seen", []))
    current, result = set(), []
    for item, evidence in adapter(source):
        version = _digest(evidence)
        if version not in old and version not in current:
            result.append(item)
        current.add(version)
    return result, {"seen": sorted(current)}
