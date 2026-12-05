"""复跑九道固定公告题，并在隔离的工作台中核验合同和业绩。会使用本机模型配置。"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler

from app.local import make_server
from eval.compare_model_candidates import load_pages
from eval.compare_real_forecast import CASE, ROOT, read_json
from src.ingest.materials import ingest_batch
from src.verify.page_review import judge


def run():
    cases, texts, gold = load_pages()
    metadata = {r["编号"]:r for r in read_json(CASE)["材料"]}
    rows = []
    for c in cases:
        doc = metadata[c["document"]]
        page = dict(source="巨潮资讯网", title=doc["标题"], published=doc["披露日期"],
                    text=texts[c["document"], c["page"]], offset=0)
        answer = judge("雄安新动力", c["claim"], page)
        rows.append(dict(**c, expected=gold[c["id"]], **answer))
    report = dict(逐题=rows, 命中=sum(r["expected"]==r["label"] for r in rows),
                  不足误判反驳=sum(r["expected"]=="证据不足" and r["label"]=="反驳" for r in rows))
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/"demo.sqlite3"
        with make_server(path) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                visit = build_opener(ProxyHandler({})).open
                base = f"http://127.0.0.1:{server.server_port}"
                def read(route, form=None):
                    with visit(base+route, urlencode(form).encode() if form else None, timeout=300) as res:
                        return res.read().decode()
                token = re.search('name="token" value="([^"]+)"', read("/page-review")).group(1)
                read("/cold-chain-trial", {"token":token})
                docs = []
                for key, meta in metadata.items():
                    body = texts[key,1]
                    docs.append(dict(编号=key, 发布时间=meta["披露日期"]+" 23:59", 来源="巨潮资讯网",
                                     标题=meta["标题"], 正文=body, 位置映射=[dict(起点=0, 终点=len(body), 定位="第1页")]))
                with closing(sqlite3.connect(path)) as db:
                    ingest_batch(db, docs, origin="公开公告第一页验收")
                history = "/api/graph?until=2026-11-25T10%3A30"
                brief = "/brief?"+urlencode(dict(company="岚泽公司",start="2026-11-01T00:00",
                                                  end="2026-11-25T10:30",download=1))
                before = [read(history),read(brief)]
                for label,company,claim,until,doc,locator in [
                    ("原签署","岚泽公司","岚泽公司正式签署的 LX-712 合同原签约金额为735万元。","2026-11-25T10:30","T73","录入正文"),
                    ("合同","岚泽公司","岚泽公司 LX-712 合同更正后的金额为705万元。","2026-12-05T00:00","T74","录入正文"),
                    ("业绩","雄安新动力",cases[0]["claim"],"2025-04-23T00:00","1223213503","第1页")]:
                    html = read("/page-review", dict(token=token,company=company,claim=claim,until=until,ranker="local"))
                    assert "本机 Qwen3-Reranker" in html and "核对该页原文" in html and locator in html
                    report[label] = re.findall(r"<h3>(.*?)</h3>",html)
                    assert doc+" · 支持" in report[label], report[label]
                    assert "<blockquote>" in html
                old = read("/page-review",dict(token=token,company="雄安新动力",claim=cases[0]["claim"],
                                               until="2025-02-01T00:00",ranker="rule"))
                assert "1223213503" not in old and "1222388076" in old
                assert before == [read(history),read(brief)]
                report["历史回放"]="较早核验页排除后续修正；核验前后的旧时点图和下载简报逐字一致"
            finally:
                server.shutdown()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",required=True,type=Path)
    path = parser.parse_args().out
    path.write_text(json.dumps(run(),ensure_ascii=False,indent=2)+"\n",encoding="utf8")
