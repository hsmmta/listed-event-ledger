"""按工作库审批一个本体扩展，连同发布前后截面原子保存。"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from rdflib import Graph, Literal, OWL, RDF, URIRef

from src.common.storage import records
from src.extract.termination import CONDITION, COUNTEREXAMPLE, EXAMPLE, evidence
from src.graph.changes import compare
from src.graph.evidence import SCHEMA, V, add_claim, document_node, identifier, snapshot_graph
from src.ingest.materials import ontology_revision


VERSION = "V5.3"
EXTENSION = SCHEMA.with_name("contract-termination.ttl")
SNAPSHOT = URIRef("urn:listed-event-ledger:generated")


def active_extension(db, until, replay):
    # 旧版只读工作库可直接回看，无需先执行数据库迁移。
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ontology_release'").fetchone():
        return None
    return db.execute("""SELECT extension,revision FROM ontology_release s JOIN ontology_reviews r
                         ON r.id=s.review_id WHERE substr(reviewed,1,16)<=?
                         AND (?=0 OR last_batch<?) ORDER BY r.id DESC LIMIT 1""",
                      (until or "9999", replay.batch, replay.batch)).fetchone()


def extend_graph(graph, rows, extension, revision, *, materialize):
    graph.parse(data=extension, format="turtle")
    graph.add((SNAPSHOT, OWL.versionInfo, Literal(revision)))
    by_id = {row["编号"]: row for row in rows}
    for ref in evidence(rows):
        if ref["类型"] != "终止" or not ref["事项"]:
            continue
        row = by_id[ref["材料"]]
        doc = document_node(row)
        matter = identifier("matter", ref["事项"])
        claim = add_claim(graph, row, doc, matter, "公告确认合同终止", ref["起点"], ref["终点"], ref["原句"])
        graph.remove((doc, RDF.type, V.UnassignedDocument))
        # 基础抽取器只识别旧动作；本说法的事项归属已单独核实。
        graph.remove((claim, V.pendingReason, None))
        graph.add((claim, V.reportsTerminationOf, matter))
        graph.add((claim, V.classifiedWith, Literal(revision)))
        if materialize:
            graph.add((claim, RDF.type, V.ContractTerminationClaim))


def candidate(db):
    extension = EXTENSION.read_text(encoding="utf8")
    base = ontology_revision()
    revision = VERSION + " / sha256:" + sha256((base + "\n" + extension).encode()).hexdigest()
    refs = list(evidence(records(db, None)))
    card = dict(名称="合同终止", 类="合同终止说法", 关系="公告确认终止的合同",
                适用条件=CONDITION, 正例=EXAMPLE, 反例=COUNTEREXAMPLE, 依据=refs,
                基础版本=base, 候选版本=revision)
    card["审阅指纹"] = sha256(encoded(card).encode()).hexdigest()
    return card, extension


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def hermit(graph):
    spec = find_spec("owlready2")
    if not spec:
        raise ValueError("缺少 HermiT，请安装 requirements-reasoner.txt")
    jar = Path(spec.origin).parent / "hermit" / "HermiT.jar"
    # 独立反例控制用于发现把所有普通说法也推为终止的过宽公理。
    control = URIRef("urn:listed-event-ledger:test:suspension")
    expected = {str(c) for c in graph.subjects(V.reportsTerminationOf, None)}
    graph.add((control, RDF.type, OWL.NamedIndividual))
    graph.add((control, RDF.type, V.Claim))
    graph.add((control, V.pendingReason, Literal(COUNTEREXAMPLE)))
    with TemporaryDirectory() as folder:
        source = Path(folder) / "candidate.owl"
        graph.serialize(destination=source, format="xml")
        graph.remove((control, None, None))
        args = [os.environ.get("LEDGER_JAVA") or "java", "-Xmx384m", "-cp",
                os.pathsep.join(map(str, (jar.parent, jar))), "org.semanticweb.HermiT.cli.CommandLine",
                "-c", "-I", source.as_uri()]
        try:
            result = subprocess.run(args, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError(f"HermiT 未完成，请检查 Java 或重试：{exc}") from exc
    output = (result.stdout + result.stderr).decode("utf8", errors="replace")
    if result.returncode:
        raise ValueError("HermiT 校验失败：" + output.strip()[:1500])
    instances = set(re.findall(r"Type\(\s*<([^>]+)>\s+<" + re.escape(str(V.ContractTerminationClaim)) + r">\s*\)", output))
    if not expected or instances != expected:
        raise ValueError(f"HermiT 正反例校验失败：应推导 {len(expected)} 项，实际 {len(instances)} 项")
    return dict(推理器="HermiT", 一致性="通过", 终止说法=sorted(instances), 暂缓对照="未推为终止")


def review(db, decision, reviewer, reason, fingerprint):
    if decision not in ("批准", "拒绝") or not reviewer.strip() or not reason.strip():
        raise ValueError("请填写审批人、意见，并选择批准或拒绝")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM ontology_release WHERE version=?", (VERSION,)).fetchone():
            raise ValueError("此工作库已发布 V5.3")
        card, extension = candidate(db)
        if card["审阅指纹"] != fingerprint:
            raise ValueError("候选依据已改变，请刷新后重新审阅")
        if not any(ref["类型"] == "终止" for ref in card["依据"]):
            raise ValueError("尚无可审阅的终止原句")
        now = datetime.now(timezone(timedelta(hours=8))).isoformat(sep=" ", timespec="seconds")[:19]
        checks = {}
        if decision == "批准":
            before = snapshot_graph(db)
            try:
                draft = (extension, card["候选版本"])
                staged = snapshot_graph(db, extension=draft, materialize=False)
                if not any(staged.triples((None, V.reportsTerminationOf, None))):
                    raise ValueError("缺少符合适用条件且能唯一归属合同的终止原句")
                checks = hermit(staged)
                after = staged
                for iri in checks["终止说法"]:
                    after.add((URIRef(iri), RDF.type, V.ContractTerminationClaim))
                delta = compare(before, after)
                schema = Graph().parse(data=extension, format="turtle")
                delta.update(基础版本=card["基础版本"], 发布版本=card["候选版本"],
                             本体新增公理=sorted([s.n3(), p.n3(), o.n3()] for s, p, o in schema),
                             受影响事项=sorted({ref["事项"] for ref in card["依据"]
                                              if ref["类型"] == "终止" and ref["事项"]}))
            except (ValueError, OSError, SyntaxError) as exc:
                decision = "校验失败"
                checks = {"原因": str(exc)}
        review_id = db.execute("""INSERT INTO ontology_reviews
            (reviewed,reviewer,decision,reason,candidate,checks) VALUES(?,?,?,?,?,?)""",
            (now, reviewer.strip(), decision, reason.strip(), encoded(card), encoded(checks))).lastrowid
        if decision == "批准":
            last_batch = db.execute("SELECT coalesce(max(id),0) FROM intake_batches").fetchone()[0]
            db.execute("INSERT INTO ontology_release VALUES(?,?,?,?,?,?,?,?)",
                       (VERSION, review_id, card["候选版本"], extension, last_batch,
                        before.serialize(format="turtle"), after.serialize(format="turtle"), encoded(delta)))
    return decision, checks
