"""按稳定 RDF 实例标识比较一次入库前后的业务事实。"""
from rdflib import OWL, RDF, RDFS

from src.graph.evidence import V


def facts(graph):
    return {triple for subject in graph.subjects(RDF.type, OWL.NamedIndividual)
            for triple in graph.triples((subject, None, None))}


def citation(graph, excerpt):
    doc = graph.value(excerpt, V.excerptOf)
    return dict(材料=str(graph.value(doc, V.documentId)), 引句=str(graph.value(excerpt, V.quotedText)),
                起点=int(graph.value(excerpt, V.start)), 终点=int(graph.value(excerpt, V.end)),
                披露时间=str(graph.value(doc, V.publishedAt)))


def describe(graph, changes):
    findings = []
    subjects = sorted({s for s, _, _ in changes})
    for node in subjects:
        rule = graph.value(node, V.ruleId)
        if rule is not None:
            refs = [citation(graph, graph.value(graph.value(node, role), V.citesExcerpt))
                    for role in (V.priorClaim, V.newClaim)]
            findings.append(dict(规则=str(rule), 结论=str(graph.value(node, RDFS.comment)),
                                 生效时间=str(graph.value(node, V.availableAt)), 依据=refs))
    sources = []
    for claim, prop, doc in sorted(changes):
        if prop == V.claimFrom:
            for excerpt in graph.objects(claim, V.citesExcerpt):
                if (excerpt, V.excerptOf, doc) in graph:
                    ref = citation(graph, excerpt)
                    sources.append(dict(说法=str(graph.value(claim, RDFS.label)),
                                        规则="claimFrom = citesExcerpt / excerptOf",
                                        生效时间=ref["披露时间"], 依据=ref))
    pending = [dict(对象=str(graph.value(s, RDFS.label)), 原因=str(reason))
               for s, p, reason in sorted(changes) if p == V.pendingReason]
    # N3 保留字面量的数据类型、语言和 URI，避免比较页面序号或序列化顺序。
    triples = sorted([s.n3(), p.n3(), o.n3()] for s, p, o in changes)
    return dict(事实数=len(triples), 核验判断=findings, 来源推导=sources, 待核=pending, 三元组=triples)


def compare(before, after):
    old = facts(before)
    new = facts(after)
    return {"状态": "已比较", "新增": describe(after, new - old), "移出": describe(before, old - new)}
