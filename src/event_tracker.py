"""导入材料并导出抽取结果。请从项目根目录运行 python -m src.event_tracker。"""
import argparse
import json
from pathlib import Path
import sqlite3
from app.preview import report
from src.ingest.materials import batch_changes, batch_record, ingest, ingest_batch, replay_payload
from src.common.storage import initialize, records, stamp

ROOT = Path(__file__).resolve().parents[1]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,default=ROOT/"data"/"interim"/"事件资料.sqlite3")
    cmd=parser.add_subparsers(dest="action",required=True)
    importer = cmd.add_parser("import")
    importer.add_argument("file", type=Path)
    importer.add_argument("--only", type=int, metavar="序号", help="只导入原批次指定的一项，从 1 起算")
    batch = cmd.add_parser("batch", help="查看导入批次或导出可重放材料")
    batch.add_argument("id", type=int)
    output = batch.add_mutually_exclusive_group()
    output.add_argument("--changes", action="store_true", help="查看本批次的图谱事实与推理变化")
    output.add_argument("--alerts", action="store_true", help="查看本批首次发现的预警、前后引句及待核原因")
    output.add_argument("--export", type=Path, help="将材料写入新 JSON 文件")
    show=cmd.add_parser("show")
    show.add_argument("--until",type=stamp)
    show.add_argument("--html",type=Path)
    show.add_argument("--json", type=Path, help="保存结构化结果")
    graph = cmd.add_parser("graph", help="从工作库导出包含本体定义的 Turtle 证据图")
    graph.add_argument("file", type=Path)
    graph.add_argument("--until", type=stamp)
    args=parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(args.db) as db:
        initialize(db)
        if args.action=="import":
            try:
                payload = json.loads(args.file.read_text(encoding="utf-8-sig"))
                rows = payload.get("材料") if isinstance(payload, dict) else payload
                batch_id, counts, errors = ingest_batch(db, rows, only=args.only, origin=str(args.file.resolve()))
            except json.JSONDecodeError as err:
                print(f"{args.file} 的 JSON 无法解析，请核对第 {err.lineno} 行、第 {err.colno} 列")
                return 1
            except (OSError, ValueError) as err:
                print(f"无法导入 {args.file}：{err}")
                return 1
            print(f"批次 {batch_id}")
            print(counts,*errors,sep="\n")
            return int(bool(errors))
        if args.action == "batch":
            try:
                if not 0 < args.id <= 2**63 - 1:
                    raise ValueError("批次号无效")
                if args.changes:
                    print(json.dumps(batch_changes(db, args.id), ensure_ascii=False, indent=2))
                    return 0
                record = batch_record(db, args.id)
                if args.alerts:
                    changes = batch_changes(db, args.id)
                    result = dict(批次=args.id, 预警=record["预警"], 待核=changes.get("预警待核", []),
                                  状态="已检查" if "预警待核" in changes else "该历史批次未运行预警")
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    return 0
                if args.export:
                    with args.export.open("x", encoding="utf-8") as out:
                        json.dump(replay_payload(record), out, ensure_ascii=False, indent=2)
                    print(args.export)
                else:
                    print(json.dumps(record, ensure_ascii=False, indent=2))
            except (ValueError, OSError) as err:
                print(f"批次读取或导出失败：{err}")
                return 1
            return 0
        if args.action == "graph":
            try:
                from src.graph.evidence import export_graph
            except ModuleNotFoundError as err:
                if err.name != "rdflib":
                    raise
                parser.error("导出证据图需要 RDFLib，请安装 requirements-graph.txt 中的依赖")
            if args.file.suffix.lower() != ".ttl":
                parser.error("请选择 .ttl 输出文件")
            db.execute("BEGIN")
            try:
                result = export_graph(db, args.until, args.file)
            except (OSError, ValueError) as err:
                print(f"导出失败：{err}")
                return 1
            print(f"{args.file} · {len(result)} 条 RDF 三元组（含本体定义）")
            return 0
        rows=records(db,args.until)
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
        if args.html:
            args.html.parent.mkdir(parents=True, exist_ok=True)
            args.html.write_text(report(rows,args.until),encoding="utf-8")
            print(args.html)
        elif not args.json:
            print(json.dumps(rows,ensure_ascii=False,indent=2))
    return 0

if __name__=="__main__":
    raise SystemExit(main())
