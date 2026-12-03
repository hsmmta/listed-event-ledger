"""从工作库查询结果构建一个可独立打开的 OWL 截面。"""
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from rdflib import Graph, Literal, Namespace, OWL, RDF, RDFS, URIRef, XSD

from src.verify.assessments import assessment_details
from src.common.replay import Replay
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


def decimal_literal(value):
    lexical = format(value, "f")
    if "." not in lexical:
        lexical += ".0"
    return Literal(lexical, datatype=XSD.decimal)


def add_amount(g, claim, number, unit):
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        g.add((claim, V.pendingReason, Literal("金额格式待核")))
        return
    g.add((claim, V.amount, decimal_literal(value)))
    g.add((claim, V.unit, Literal(unit)))


def document_node(row):
    return identifier("doc", row["编号"], row["发布时间"], row["来源"], row["正文"])


EARNINGS_STAGES = {"预告": V.ProfitForecast, "修正": V.ProfitRevision, "实际": V.ActualProfit}


def source_claim_key(ref, action):
    return (ref["材料"], ref["起点"], ref["终点"], action)


def add_sources(g, rows, claims):
    for row in rows:
        for finding in row["出处判断"]:
            action = finding["动作"]
            claim = claims[source_claim_key(finding["本篇引句"], action)]
            chain = finding["报道链"]
            if not chain:
                g.add((claim, RDF.type, V.UnknownSourceClaim))
                g.add((claim, V.pendingReason, Literal(finding["说明"])))
                continue
            g.add((claim, V.sourceRoot, claims[source_claim_key(chain[0], action)]))
            if len(chain) > 1:
                g.add((claim, V.originClaim, claims[source_claim_key(chain[-2], action)]))


def build_graph(rows):
    rows = list(rows)
    g = Graph().parse(SCHEMA, format="turtle")
    g.remove((URIRef("urn:listed-event-ledger:ontology"), None, None))
    snapshot = URIRef("urn:listed-event-ledger:generated")
    g.add((snapshot, RDF.type, OWL.Ontology))
    g.add((snapshot, RDFS.label, Literal("工作库自动生成的证据图", lang="zh")))
    g.bind("data", DATA)
    claims = {}
    for row in rows:
        doc = individual(g, document_node(row),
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
            label = row["项目"] or row["事项编号"]
            if kind == V.EarningsMatter:
                label = f"{company} · {label}"
            matter = individual(g, identifier("matter", row["事项编号"]), kind, label)
            if kind == V.EarningsMatter:
                g.add((matter, V.reportPeriod, Literal(row["报告期"])))
                g.add((matter, V.earningsMetric, Literal(row["指标"])))
            if company:
                org = individual(g, identifier("org", company), V.Company, company)
                g.add((matter, V.tracksCompany, org))
        else:
            g.add((doc, RDF.type, V.UnassignedDocument))
        for statement in row["说法"]:
            action, quote = statement["动作"], statement["原句"]
            c = add_claim(g, row, doc, matter, action, statement["起点"], statement["终点"], quote)
            claims[row["编号"], statement["起点"], statement["终点"], action] = c
            value = row.get("业绩值")
            if value and action == value["阶段"]:
                g.add((c, RDF.type, EARNINGS_STAGES[action]))
                g.add((c, V.lowerBound, decimal_literal(Decimal(value["下限"]))))
                g.add((c, V.upperBound, decimal_literal(Decimal(value["上限"]))))
                g.add((c, V.unit, Literal(value["单位"])))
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
    add_sources(g, rows, claims)
    return g


def add_assessments(g, db, rows, replay=Replay()):
    by_id = {row["编号"]: row for row in rows}
    for detail in assessment_details(db, rows, replay):
        old, new = detail["旧依据"], detail["新依据"]
        code, kind = detail["规则"], detail["关系"]
        old_row, new_row = by_id[old["材料"]], by_id[new["材料"]]
        prior = identifier("claim", document_node(old_row), old["起点"], old["终点"], detail["旧动作"])
        if detail["旧动作"] == "复核合同金额":
            prior = add_claim(g, old_row, document_node(old_row), identifier("matter", old_row["事项编号"]),
                              detail["旧动作"], old["起点"], old["终点"], old["引句"])
            amount = old_row["金额"][0]
            add_amount(g, prior, amount["数值"], amount["单位"])
        latest = identifier("claim", document_node(new_row), new["起点"], new["终点"], detail["新动作"])
        node = individual(g, identifier("assessment", code, prior, latest), V[detail["类型"]],
                          f'{code} {kind}（{old["材料"]} → {new["材料"]}）')
        for prop, claim in ((V.priorClaim, prior), (V.newClaim, latest)):
            excerpt = g.value(claim, V.citesExcerpt)
            if excerpt is None:
                raise ValueError(f'{code} 缺少可定位的说法')
            g.add((node, prop, claim))
            g.add((node, V.basis, excerpt))
        g.add((node, V.ruleId, Literal(code)))
        g.add((node, RDFS.comment, Literal(detail["说明"], lang="zh")))
        timestamp = detail["首次可用"].replace(" ", "T") + ":00+08:00"
        g.add((node, V.availableAt, Literal(timestamp, datatype=XSD.dateTime)))


def snapshot_graph(db, until=None, replay=Replay(), *, extension=None, materialize=True):
    rows = records(db, until, replay)
    # 工作台的 HT 编号取自 SQLite 行号。转成业务键，使重建工作库不改变导出标识。
    base = {f"HT-{i:04d}": stable_id((company, party), "项目", project)
            for i, company, party, project in db.execute("SELECT id,company,party,project FROM matters")}
    for row in rows:
        key = row["事项编号"]
        row["事项编号"] = base.get(key, key)
    graph = build_graph(rows)
    add_assessments(graph, db, rows, replay)
    from src.graph.upgrade import active_extension, extend_graph
    if extension is None:
        extension = active_extension(db, until, replay)
    if extension:
        extend_graph(graph, rows, *extension, materialize=materialize)
    # 展开本体声明的来源属性链，复核形成的说法也使用同一规则。
    chain = graph.value(V.claimFrom, OWL.propertyChainAxiom)
    if chain is not None and list(graph.items(chain)) == [V.citesExcerpt, V.excerptOf]:
        for claim, excerpt in graph.subject_objects(V.citesExcerpt):
            for doc in graph.objects(excerpt, V.excerptOf):
                graph.add((claim, V.claimFrom, doc))
    cutoff = until or "库内最新"
    graph.add((URIRef("urn:listed-event-ledger:generated"), RDFS.comment, Literal("披露截至 " + cutoff, lang="zh")))
    return graph


def export_graph(db, until, path):
    if path.resolve() in (SCHEMA.resolve(), SCHEMA.with_name("contract-termination.ttl").resolve()):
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
