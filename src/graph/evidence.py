"""从工作库查询结果构建一个可独立打开的 OWL 截面。"""
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from rdflib import Graph, Literal, Namespace, OWL, RDF, RDFS, URIRef, XSD

from src.common.storage import records
from src.extract.contracts import AMOUNT_FIELD
from src.link.resolve import stable_id
from src.verify.contracts import CORRECTION, SIGN_DATE, iso_day


SCHEMA = Path(__file__).resolve().parents[2] / "ontology" / "ledger.ttl"
V = Namespace("urn:listed-event-ledger:ontology#")
DATA = Namespace("urn:listed-event-ledger:generated#")


def identifier(kind, *key):
    value = json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode()
    return DATA[kind + "_" + sha256(value).hexdigest()]


def individual(g, node, kind, label):
    g.add((node, RDF.type, OWL.NamedIndividual))
    g.add((node, RDF.type, kind))
    g.add((node, RDFS.label, Literal(label, lang="zh")))
    return node


def add_claim(g, row, doc, matter, action, start, end, quote):
    body = row["正文"]
    if not (0 <= start < end <= len(body) and body[start:end] == quote):
        raise ValueError(f'{row["编号"]} 的「{action}」引句与正文位置 {start}–{end} 不一致')
    q = individual(g, identifier("excerpt", doc, start, end), V.Excerpt,
                   f'{row["编号"]} 原文 [{start}, {end})')
    g.add((q, V.start, Literal(start, datatype=XSD.nonNegativeInteger)))
    g.add((q, V.end, Literal(end, datatype=XSD.nonNegativeInteger)))
    g.add((q, V.quotedText, Literal(quote)))
    g.add((q, V.excerptOf, doc))
    c = individual(g, identifier("claim", doc, start, end, action), V.Claim, f'{row["编号"]} · {action}')
    g.add((doc, V.containsClaim, c))
    g.add((c, V.citesExcerpt, q))
    if matter:
        g.add((c, V.concerns, matter))
    for reason in row["待复核"]:
        g.add((c, V.pendingReason, Literal(reason)))
    return c


def add_amount(g, claim, number, unit):
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        g.add((claim, V.pendingReason, Literal("金额格式待核")))
        return
    lexical = format(value, "f")
    if "." not in lexical:
        lexical += ".0"
    g.add((claim, V.amount, Literal(lexical, datatype=XSD.decimal)))
    g.add((claim, V.unit, Literal(unit)))


def build_graph(rows):
    g = Graph().parse(SCHEMA, format="turtle")
    g.remove((URIRef("urn:listed-event-ledger:ontology"), None, None))
    snapshot = URIRef("urn:listed-event-ledger:generated")
    g.add((snapshot, RDF.type, OWL.Ontology))
    g.add((snapshot, RDFS.label, Literal("工作库自动生成的证据图", lang="zh")))
    g.bind("data", DATA)
    for row in rows:
        doc = individual(g, identifier("doc", row["编号"], row["发布时间"], row["来源"], row["正文"]),
                         V.Document, row["编号"] + " " + row["来源"])
        body = row["正文"]
        g.add((doc, V.documentId, Literal(row["编号"])))
        g.add((doc, V.body, Literal(body)))
        g.add((doc, V.publishedAt, Literal(row["发布时间"].replace(" ", "T") + ":00+08:00", datatype=XSD.dateTime)))
        company = row["公司"]
        official = company and row["来源"] == company + "公告"
        publisher = individual(g, identifier("org", company if official else row["来源"]), V.Publisher,
                               company if official else row["来源"])
        g.add((doc, V.publishedBy, publisher))
        matter = None
        if row["事项编号"]:
            kind = V.EarningsMatter if row.get("事件类型") == "业绩" else V.ContractMatter
            matter = individual(g, identifier("matter", row["事项编号"]), kind, row["项目"] or row["事项编号"])
            if company:
                org = individual(g, identifier("org", company), V.Company, company)
                g.add((matter, V.tracksCompany, org))
        else:
            g.add((doc, RDF.type, V.UnassignedDocument))
        for statement in row["说法"]:
            action, quote = statement["动作"], statement["原句"]
            c = add_claim(g, row, doc, matter, action, statement["起点"], statement["终点"], quote)
            if action == "合同金额更正":
                correction = CORRECTION.fullmatch(quote)
                if correction and len(row["金额"]) == 1:
                    amount = row["金额"][0]
                    add_amount(g, c, amount["数值"], amount["单位"])
                    g.add((c, V.statedContractCode, Literal(correction["number"])))
            if action == "称已签约":
                signed = SIGN_DATE.search(quote)
                if signed and iso_day(signed[1]):
                    g.add((c, V.eventDay, Literal(iso_day(signed[1]))))
        # 金额可与签署动作同句，也可单独成句。只记录原文中的金额角色。
        if row.get("事件类型") != "业绩":
            for match in AMOUNT_FIELD.finditer(body):
                role, number, unit = match.groups()
                c = add_claim(g, row, doc, matter, role, match.start(), match.end(), match[0])
                if row.get("金额复核"):
                    g.add((c, V.pendingReason, Literal("同句金额有多种口径，此节点仅记录机器抽取原值")))
                add_amount(g, c, number, unit)
    return g


def snapshot_graph(db, until=None):
    rows = records(db, until)
    # 工作台的 HT 编号取自 SQLite 行号。转成业务键，使重建工作库不改变导出标识。
    base = {f"HT-{i:04d}": stable_id((company, party), "项目", project)
            for i, company, party, project in db.execute("SELECT id,company,party,project FROM matters")}
    for row in rows:
        key = row["事项编号"]
        row["事项编号"] = base.get(key, key)
    graph = build_graph(rows)
    cutoff = until or "库内最新"
    graph.add((URIRef("urn:listed-event-ledger:generated"), RDFS.comment, Literal("披露截至 " + cutoff, lang="zh")))
    return graph


def export_graph(db, until, path):
    if path.resolve() == SCHEMA.resolve():
        raise ValueError("输出文件与本体模式相同，请选择其他路径")
    graph = snapshot_graph(db, until)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        graph.serialize(destination=temporary, format="turtle")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return graph
