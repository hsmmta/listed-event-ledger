"""将同一披露时点的 OWL 实例及对象关系投影为工作台网络图。"""
from rdflib import Literal, OWL, RDF, RDFS

from src.common.citations import quote_anchor
from src.graph.evidence import V, snapshot_graph


# 兼具公司、发布者身份的个体以公司着色，保留全部本体类型。
GROUPS = (
    ("company", (V.Company,)), ("matter", (V.ContractMatter, V.EarningsMatter)),
    ("document", (V.Document,)), ("publisher", (V.Publisher,)),
    ("finding", (V.CounterEvidence, V.SubsequentSigning, V.AmountCorrection)),
    ("claim", (V.Claim,)), ("excerpt", (V.Excerpt,)),
)


def graph_data(db, cutoff):
    graph = snapshot_graph(db, cutoff)
    entities = sorted(graph.subjects(RDF.type, OWL.NamedIndividual))
    ids = {entity: f"n{index}" for index, entity in enumerate(entities)}
    nodes = []
    edges = set()

    def label(term):
        return str(graph.value(term, RDFS.label) or term.split("#")[-1])

    def connect(source, relation, target, overview=False):
        edges.add((ids[source], relation, ids[target], overview))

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
        nodes.append(node)
        for prop, target in graph.predicate_objects(entity):
            if target in ids:
                connect(entity, label(prop), target)
        if group == "claim":
            doc = document(entity)
            for matter in graph.objects(entity, V.concerns):
                connect(doc, "材料涉及事项", matter, True)
            for upstream in graph.objects(entity, V.originClaim):
                connect(doc, "转引材料", document(upstream), True)
        if group == "finding":
            new = graph.value(entity, V.newClaim)
            old = graph.value(entity, V.priorClaim)
            for kind in sorted(types):
                connect(document(new), label(kind), document(old), True)
    return {"nodes": nodes, "edges": [dict(source=s, label=r, target=t, projected=p)
                                      for s, r, t, p in sorted(edges)], "until": cutoff or "库内最新"}
