from datetime import datetime
import json

from src.common.replay import Replay

from src.extract.earnings import extract_earnings
from src.link.resolve import resolve, stable_id
from src.verify.amount_review import apply_reviews, initialize_reviews
from src.verify.sources import trace
from src.verify.contracts import verify
from src.extract.contracts import NEGATED_PARTY_SIGNING, SIGNING_TOPIC, extract


SCHEMA_VERSION = 4

DDL = """
CREATE TABLE IF NOT EXISTS documents(
 id TEXT PRIMARY KEY, published TEXT NOT NULL, source TEXT NOT NULL,
 body TEXT NOT NULL, fingerprint TEXT UNIQUE NOT NULL, result TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS published_idx ON documents(published);
CREATE TABLE IF NOT EXISTS matters(
 id INTEGER PRIMARY KEY, company TEXT NOT NULL, party TEXT NOT NULL, project TEXT NOT NULL,
 UNIQUE(company, party, project));
CREATE TABLE IF NOT EXISTS document_matters(
 document_id TEXT PRIMARY KEY REFERENCES documents(id), matter_id INTEGER NOT NULL REFERENCES matters(id));
CREATE TABLE IF NOT EXISTS intake_batches(
 id INTEGER PRIMARY KEY, received TEXT NOT NULL, origin TEXT NOT NULL, ontology TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS graph_changes(
 batch_id INTEGER PRIMARY KEY REFERENCES intake_batches(id), report TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts(
 id TEXT PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES intake_batches(id),
 company TEXT NOT NULL, matter TEXT NOT NULL, kind TEXT NOT NULL, new_doc TEXT NOT NULL,
 previous_id TEXT REFERENCES alerts(id), detail TEXT NOT NULL,
 UNIQUE(company,matter,kind,new_doc));
CREATE INDEX IF NOT EXISTS alerts_batch ON alerts(batch_id);
CREATE TABLE IF NOT EXISTS alert_actions(
 alert_id TEXT NOT NULL REFERENCES alerts(id), revision INTEGER NOT NULL,
 action TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, acted TEXT NOT NULL,
 last_batch INTEGER NOT NULL, evidence TEXT NOT NULL,
 PRIMARY KEY(alert_id, revision));
CREATE TABLE IF NOT EXISTS ontology_reviews(
 id INTEGER PRIMARY KEY, reviewed TEXT NOT NULL, reviewer TEXT NOT NULL, decision TEXT NOT NULL,
 reason TEXT NOT NULL, candidate TEXT NOT NULL, checks TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ontology_release(
 version TEXT PRIMARY KEY, review_id INTEGER NOT NULL REFERENCES ontology_reviews(id),
 revision TEXT NOT NULL, extension TEXT NOT NULL, last_batch INTEGER NOT NULL,
 before_graph TEXT NOT NULL, after_graph TEXT NOT NULL, delta TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS intake_items(
 batch_id INTEGER NOT NULL REFERENCES intake_batches(id), position INTEGER NOT NULL,
 payload TEXT NOT NULL, acquired TEXT, fingerprint TEXT, matched_id TEXT, submitted_id TEXT,
 status TEXT NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(batch_id, position));
CREATE INDEX IF NOT EXISTS intake_identity ON intake_items(submitted_id) WHERE status IN ('新增','重复');

"""


def stamp(value):
    return datetime.strptime(value, "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")


def link_document(db, document_id, result):
    fields = tuple(result[k] for k in ("公司", "对手", "项目"))
    if result["待复核"] or not all(fields):
        return
    db.execute("INSERT INTO matters(company, party, project) VALUES(?, ?, ?) "
               "ON CONFLICT(company, party, project) DO NOTHING", fields)
    db.execute("INSERT INTO document_matters(document_id, matter_id) "
               "SELECT ?, id FROM matters WHERE company=? AND party=? AND project=?",
               (document_id, *fields))


def initialize(db):
    db.executescript(DDL)
    initialize_reviews(db)
    if db.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version >= SCHEMA_VERSION:
            return
        rows = db.execute("SELECT id, source, body, result FROM documents ORDER BY published, id")
        for document_id, source, body, stored in rows:
            earnings = extract_earnings(source, body) if version < 3 else None
            if earnings or (version < 2 and SIGNING_TOPIC.search(body)) or (
                NEGATED_PARTY_SIGNING.search(body) and not extract_earnings(source, body)
            ):
                result = earnings or extract(source, body)
                db.execute("UPDATE documents SET result=? WHERE id=?",
                           (json.dumps(result, ensure_ascii=False), document_id))
                db.execute("DELETE FROM document_matters WHERE document_id=?", (document_id,))
            elif version == 0:
                result = json.loads(stored)
            else:
                continue
            link_document(db, document_id, result)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def records(db, until, replay=Replay()):
    until = replay.cutoff(until)
    scoped = replay.batch or replay.clock == "received"
    join = ""
    received = "NULL"
    conditions = ["d.published <= ?"]
    args = [until or "9999"]
    if scoped:
        join = """LEFT JOIN intake_items i ON i.matched_id=d.id AND i.status='新增'
                  LEFT JOIN intake_batches b ON b.id=i.batch_id"""
        received = "substr(b.received,1,16)"
        if replay.batch:
            conditions.append("(b.id IS NULL OR b.id <= ?)")
            args.append(replay.batch - int(replay.side == "before"))
        if replay.clock == "received":
            conditions.append(received + " <= ?")
            args.append(until or "9999")
    query = f"""SELECT d.id,d.published,d.source,d.body,d.result,m.matter_id,{received}
                FROM documents d LEFT JOIN document_matters m ON d.id=m.document_id {join}
                WHERE {' AND '.join(conditions)} ORDER BY d.published,d.id"""
    rows = []
    for key, published, source, body, result, matter, arrival in db.execute(query, args):
        row = {"编号": key, "发布时间": published, "来源": source, "正文": body, **json.loads(result),
               "事项编号": f"HT-{matter:04d}" if matter is not None else None}
        if replay.clock == "received":
            row["接收分钟"] = arrival
        rows.append(row)
    resolve(rows)
    for row in rows:
        if row.get("事件类型") == "业绩" and not row["待复核"]:
            row["事项编号"] = stable_id((row["公司"], row["报告期"]), "业绩", row["指标"])
            row["归并依据"] = "按公告公司、报告期和指标归属"
    apply_reviews(db, rows, until)
    return verify(trace(rows))
