"""Compare fixed-budget review queues. Run python -m eval.compare_collection --model PATH."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from time import perf_counter

from src.ingest.ranking import rank


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "eval" / "expected" / "采集分流对照.json"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def compare(model, budget=None):
    config = read_json(FIXTURE)
    budget = config["单次预算"] if budget is None else budget
    corpus = {}
    for file in config["样例文件"]:
        for row in read_json(ROOT / "data" / "examples" / file)["材料"]:
            key = row["编号"]
            if key in corpus:
                raise ValueError(f"候选编号重复 {key}")
            corpus[key] = row.get("标题", row["来源"]) + "\n" + row["正文"]
    if not 1 <= budget <= len(corpus):
        raise ValueError("预算必须在 1 至候选池大小之间")
    report = {"测量时间UTC": datetime.now(timezone.utc).isoformat(),
              "候选数": len(corpus), "单次预算": budget, "模型": str(model), "方案": {}}
    for label, backend in [("规则", None), ("千问", model)]:
        details = []
        counts = Counter()
        started = perf_counter()
        for case in config["查询"]:
            gold = set(case["关键材料"])
            if not gold or not gold <= corpus.keys():
                raise ValueError(f"真值引用错误 {case['编号']}")
            tic = perf_counter()
            scores = rank(case["问题"], list(corpus.values()), backend)
            elapsed = perf_counter() - tic
            ordered = sorted(zip(corpus, scores, strict=True), key=lambda item: (-item[1], item[0]))
            selected = [key for key, _ in ordered[:budget]]
            hits = sorted(gold.intersection(selected))
            counts.update({"命中": len(hits), "应召回": len(gold), "模拟Agent调用": len(selected),
                           "模拟复核全文字符": sum(len(corpus[key]) for key in selected)})
            details.append({"查询": case["编号"], "预算内": selected, "命中": hits,
                            "漏召回": sorted(gold.difference(hits)), "耗时秒": round(elapsed, 6),
                            "完整候选排序": [[key, round(score, 7)] for key, score in ordered]})
        report["方案"][label] = {**counts, "关键召回率": counts["命中"] / counts["应召回"],
                                 "排序总耗时秒": round(perf_counter() - started, 6), "明细": details}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--budget", type=int)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = compare(args.model, args.budget)
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(json.dumps({k: {m: v for m, v in table.items() if m != "明细"}
                      for k, table in result["方案"].items()}, ensure_ascii=False, indent=2))
