"""Tushare Pro 获授权的 A 股公告接口；密钥仅发送至固定的 HTTPS API。"""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import os
import re
from urllib.parse import urlsplit

import requests

from src.ingest.feeds import RateLimited, pdf_text

API = "https://api.tushare.pro"
FIELDS = "ann_date,ts_code,name,title,url,rec_time"
MAX_PDF = 32 * 1024 * 1024


def download_pdf(session, url, hosts):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or parts.hostname not in hosts or parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError("公告附件需要配置获准的下载域名")
    # 公开索引的一些附件地址以 http 开头，下载使用 TLS。
    url = parts._replace(scheme="https").geturl()
    with session.get(url, stream=True, timeout=(8, 30), allow_redirects=False) as response:
        if response.status_code == 429:
            raise RateLimited(response.headers.get("Retry-After"))
        if response.status_code != 200:
            raise ValueError(f"附件下载未完成 HTTP {response.status_code}")
        raw = bytearray()
        for chunk in response.iter_content(65536):
            raw.extend(chunk)
            if len(raw) > MAX_PDF:
                raise ValueError("公告超过单件 32 MiB 限额，需单独投递")
        if not raw.startswith(b"%PDF"):
            raise ValueError("公告附件没有有效 PDF 文件头")
        return bytes(raw)


def fetch_announcements(source, cursor):
    codes = source.get("codes")
    if not isinstance(codes, list) or not 1 <= len(codes) <= 10 or not all(
        isinstance(code, str) and re.fullmatch(r"[0-9]{6}\.(SZ|SH|BJ)", code) for code in codes
    ):
        raise ValueError("Tushare 公告源需配置 1 至 10 个 A 股代码")
    token = os.environ.get("TUSHARE_TOKEN")
    if not token:
        raise ValueError("请在本机设置已开通公告数据权限的 TUSHARE_TOKEN")
    today = datetime.now(timezone(timedelta(hours=8))).date()
    start = date.fromisoformat(source["start_date"])
    last = date.fromisoformat(cursor["through"]) if cursor else start
    first = max(start, last - timedelta(days=1))
    end = min(today, first + timedelta(days=6))
    if end < first:
        raise ValueError("开始日期晚于今天")
    hosts = source.get("attachment_hosts", ["static.cninfo.com.cn"])
    previous = cursor.get("seen", {}) if cursor else {}
    seen, items = {}, []
    publishers = source.get("publishers", {})
    with requests.Session() as session:
        for code in dict.fromkeys(codes):
            payload = {"api_name": "anns_d", "token": token, "params": {"ts_code": code,
                       "start_date": first.strftime("%Y%m%d"), "end_date": end.strftime("%Y%m%d")}, "fields": FIELDS}
            response = session.post(API, json=payload, timeout=(8, 30), allow_redirects=False)
            if response.status_code == 429:
                raise RateLimited(response.headers.get("Retry-After"))
            if response.status_code != 200:
                raise ValueError(f"Tushare 公告接口 HTTP {response.status_code}")
            result = response.json()
            if result.get("code") != 0:
                raise ValueError(f"Tushare 返回状态 {result.get('code')}，请核对账号公告权限或频率额度")
            data = result["data"]
            if len(data["items"]) >= 2000 or data.get("has_more"):
                raise ValueError("公告接口触及单次上限，游标保留。请缩短采集时间范围")
            for values in data["items"]:
                row = dict(zip(data["fields"], values))
                identity = sha256(str([row[k] for k in ("ts_code","url","title","rec_time")]).encode()).hexdigest()
                seen[identity] = row["ann_date"]
                if identity in previous:
                    continue
                published = datetime.fromisoformat(row["rec_time"])
                if published.tzinfo:
                    published = published.astimezone(timezone(timedelta(hours=8)))
                original = download_pdf(session, row["url"], hosts)
                body, spans = pdf_text(original)
                items.append(dict(编号="TS-" + identity[:24], 发布时间=published.strftime("%Y-%m-%d %H:%M"),
                                  来源=publishers.get(code, row["name"]) + "公告", 类型="公司公告", 平台="Tushare Pro",
                                  正文=body, 原件=original, 地址=row["url"], 标题=row["title"],
                                  位置映射=spans, 股票代码=code))
    floor = (end - timedelta(days=1)).strftime("%Y%m%d")
    return items, {"through": end.isoformat(), "seen": {k:v for k,v in seen.items() if v >= floor}}
