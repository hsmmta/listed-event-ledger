"""从两份公开 PDF 的文字层导入归母净利润预告并核验提醒，可在同库重跑。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from src.common.storage import initialize
from src.extract.earnings import TABLE_TITLE
from src.ingest.feeds import pdf_text
from src.ingest.materials import ingest_batch
from src.verify.alert_center import get_alert

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "eval/fixtures/新动力公开公告来源.json"
DATE_NOTE = "来源仅给披露日期，系统按当日23:59保守占位，原始披露时分未知。"


def load_material(entry):
    data = (ROOT / entry["PDF"]).read_bytes()
    if sha256(data).hexdigest() != entry["SHA256"]:
        raise ValueError(f'{entry["PDF"]} 的 SHA256 与公开来源清单不符')
    body, spans = pdf_text(data)
    pages = [body[span["起点"]:span["终点"]] for span in spans]
    compact = re.sub(r"\s+", "", pages[0])
    header = TABLE_TITLE.match(compact)
    if not header or (header["code"], header["notice"]) != (entry["证券代码"], entry["公告编号"]):
        raise ValueError("PDF首页的证券代码或公告编号与来源清单不符")
    title = header["year"] + "年度业绩预告" + (header["revision"] or "")
    if title != entry["标题"]:
        raise ValueError("PDF标题与来源清单不符")
    return (dict(编号=entry["编号"], 来源=header["company"] + "公告", 正文=body, 位置映射=spans,
                 发布时间=entry["披露日期"] + " 23:59", 公开原件=entry, 时间口径=DATE_NOTE), pages)


def run(db):
    """接收空闲的 sqlite3.Connection。每份原件经过常规入库，各自留下批次。"""
    entries = json.loads(SOURCES.read_text("utf-8"))
    materials = [load_material(e) for e in entries]
    if db.in_transaction:
        raise ValueError("公开联调需要空闲的数据库连接")
    initialize(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        batches = []
        for row, _ in materials:
            batch, counts, errors = ingest_batch(db, [row], origin="新动力公开公告联调", outer_transaction=True)
            if errors:
                raise ValueError("；".join(errors))
            batches.append(dict(批次=batch, 材料=row["编号"], **counts))
        persisted = db.execute("SELECT id FROM alerts WHERE new_doc=? AND kind='业绩预告修正'",
                               (entries[1]["编号"],)).fetchall()
        if len(persisted) != 1:
            raise ValueError("本次公开原件未对应唯一已入库业绩修正提醒")
        alert = get_alert(db, persisted[0][0])
        evidence = []
        for entry, (row, pages), side in zip(entries, materials, ("前事实", "后事实")):
            fact = alert[side]
            page = fact["页码"]
            quote = fact["引文"]
            stored, = db.execute("SELECT body FROM documents WHERE id=?", (entry["编号"],)).fetchone()
            if (fact["材料"] != entry["编号"] or stored != row["正文"].strip()
                    or stored[fact["起点"]:fact["终点"]] != quote or pages[page - 1].count(quote) != 1):
                raise ValueError(f'{entry["编号"]}的页码或引文不唯一匹配原件')
            evidence.append(dict(**entry, 页码=page, 页内起点=pages[page - 1].index(quote),
                                 引文=quote, 单位=fact["单位"], 区间=fact["区间"], 逐字核对=True))
        return dict(批次=batches, 预警编号=alert["预警编号"], 预警=alert, 原件回查=evidence, 时间口径=DATE_NOTE)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=":memory:", help="写入 SQLite 工作库，默认使用临时内存库")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    try:
        print(json.dumps(run(conn), ensure_ascii=False, indent=2))
    finally:
        conn.close()
