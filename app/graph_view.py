"""将同一披露时点的 OWL 实例及对象关系投影为工作台网络图。"""
from rdflib import Literal, OWL, RDF, RDFS

from src.common.replay import Replay
from src.ingest.materials import batch_changes
from src.common.citations import quote_anchor
from src.graph.evidence import V, snapshot_graph


# 兼具公司、发布者身份的个体以公司着色，保留全部本体类型。
GROUPS = (
    ("company", (V.Company,)), ("matter", (V.ContractMatter, V.EarningsMatter)),
    ("document", (V.Document,)), ("publisher", (V.Publisher,)),
    ("finding", (V.CounterEvidence, V.SubsequentSigning, V.AmountCorrection)),
    ("claim", (V.Claim,)), ("excerpt", (V.Excerpt,)),
)


def graph_data(db, cutoff, replay=Replay()):
    cutoff = replay.cutoff(cutoff)
    graph = snapshot_graph(db, cutoff, replay)
    direction = "移出" if replay.side == "before" else "新增"
    delta = batch_changes(db, replay.batch) if replay.batch else {}
    triples = set()
    if delta.get("状态") == "已比较" and cutoff == replay.minute:
        triples = {tuple(t) for t in delta[direction]["三元组"]}
    changed_subjects = {s for s, _, _ in triples}
    contrasted = {old for finding, old in graph.subject_objects(V.priorClaim)
                  if finding.n3() in changed_subjects}
    contrasted_docs = {doc for claim in contrasted for doc in graph.objects(claim, V.claimFrom)}
    corrections = {graph.value(f, V.newClaim / V.claimFrom) for f in graph.subjects(RDF.type, V.AmountCorrection)}
    dates = {}
    for doc, published in graph.subject_objects(V.publishedAt):
        dates[doc] = str(published)[:16].replace("T", " ")
    entities = sorted(graph.subjects(RDF.type, OWL.NamedIndividual))
    ids = {entity: f"n{index}" for index, entity in enumerate(entities)}
    nodes = []
    edges = set()

    def label(term):
        return str(graph.value(term, RDFS.label) or term.split("#")[-1])

    def connect(source, relation, target, overview=False, changed=False):
        edges.add((ids[source], relation, ids[target], overview, changed))

    def touched(s, p, o):
        return (s.n3(), p.n3(), o.n3()) in triples

    def document(claim):
        return graph.value(claim, V.citesExcerpt / V.excerptOf)

    for entity in entities:
        types = set(graph.objects(entity, RDF.type)) - {OWL.NamedIndividual}
        group = next((key for key, classes in GROUPS if types.intersection(classes)), "other")
        node = dict(id=ids[entity], label=label(entity), group=group,
                    types=sorted(label(kind) for kind in types))
        attributes = [(label(prop), str(value)) for prop, value in graph.predicate_objects(entity)
                      if isinstance(value, Literal) and prop != RDFS.label]
        node["attributes"] = sorted(attributes)
        excerpt = entity if group == "excerpt" else graph.value(entity, V.citesExcerpt)
        if excerpt is not None:
            doc = graph.value(excerpt, V.excerptOf)
            node["anchor"] = quote_anchor(str(graph.value(doc, V.documentId)),
                                          int(graph.value(excerpt, V.start)), int(graph.value(excerpt, V.end)))
        elif group == "document":
            node["anchor"] = "doc-" + str(graph.value(entity, V.documentId)).encode().hex()
        doc = None
        if group == "document":
            doc = entity
        elif excerpt is not None:
            doc = graph.value(excerpt, V.excerptOf)
        elif group == "finding":
            doc = graph.value(entity, V.newClaim / V.claimFrom)
        if doc is not None:
            companies = sorted(set(graph.objects(doc, V.containsClaim / V.concerns / V.tracksCompany)))
            if len(companies) == 1:
                topic = "合同金额为何变化？" if doc in corrections else "当时签没签？"
                if (doc, V.containsClaim / V.originClaim, None) in graph:
                    topic = "这些报道是否同源？"
                node.update(company=label(companies[0]), query=str(graph.value(doc, V.documentId)), question=topic)
        node["changed"] = entity.n3() in changed_subjects
        node["prior"] = entity in contrasted or entity in contrasted_docs
        nodes.append(node)
        for prop, target in graph.predicate_objects(entity):
            if target in ids:
                connect(entity, label(prop), target, changed=touched(entity, prop, target))
        if group == "claim":
            doc = document(entity)
            for matter in graph.objects(entity, V.concerns):
                connect(doc, "材料涉及事项", matter, True, touched(entity, V.concerns, matter))
            for matter in graph.objects(entity, V.reportsTerminationOf):
                connect(doc, label(V.reportsTerminationOf), matter, True, touched(entity, V.reportsTerminationOf, matter))
            for upstream in graph.objects(entity, V.originClaim):
                connect(doc, "转引材料", document(upstream), True, touched(entity, V.originClaim, upstream))
        if group == "finding":
            new = graph.value(entity, V.newClaim)
            old = graph.value(entity, V.priorClaim)
            for kind in sorted(types):
                connect(document(new), label(kind), document(old), True, entity.n3() in changed_subjects)
    # 多条说法可投影到同一对材料，一条可见变化即可高亮该关系。
    merged = {}
    for source, relation, target, projected, changed in edges:
        key = (source, relation, target, projected)
        merged[key] = merged.get(key, False) or changed
    links = [dict(source=s, label=r, target=t, projected=p, changed=merged[s, r, t, p])
             for s, r, t, p in sorted(merged)]
    roots = {document(root) for root in graph.objects(None, V.sourceRoot)}
    latest_batch = db.execute("""SELECT max(b.id) FROM graph_changes g JOIN intake_batches b ON b.id=g.batch_id
                                 WHERE substr(b.received,1,16)<=?""", (cutoff or "9999",)).fetchone()[0]
    return dict(nodes=nodes, edges=links, until=cutoff or "库内最新", start=min(dates.values(), default="")[:10],
                last=max(dates.values(), default=""), scope=replay.title, latestBatch=latest_batch,
                roots=len(roots), unknown=len(set(graph.subjects(RDF.type, V.UnknownSourceClaim))),
                comparison=delta.get("状态", ""), direction=direction)
