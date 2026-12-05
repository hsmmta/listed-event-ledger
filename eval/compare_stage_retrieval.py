"""同一候选池、同一排序器、同一最终预算，对比整题排序与固定阶段子问题。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from eval.compare_collection import FIXTURE, ROOT, read_json
from eval.compare_real_forecast import CASE, load_pools
from src.ingest.ranking import rank

QUERIES = ROOT / "eval/cases/分阶段检索.json"
MODEL = ROOT / "archive/local/models/Qwen3-Reranker-0.6B"


def retrieve(queries, pool, budget):
    rankings = []
    for query in queries:
        scores = dict(zip(pool, rank(query, list(pool.values()), MODEL), strict=True))
        rankings.append(sorted(pool, key=lambda key: (-scores[key], key)))
    # 各阶段先取第一名，再依次取第二名；同一材料只占一个名额。
    selected = []
    for layer in zip(*rankings, strict=True):
        for key in layer:
            if key not in selected:
                selected.append(key)
                if len(selected) == budget:
                    return selected, [r[:budget] for r in rankings]
    return selected, [r[:budget] for r in rankings]


def compare():
    import torch
    fixture, case, stages = read_json(FIXTURE), read_json(CASE), read_json(QUERIES)
    dev, public = load_pools(case, False)
    questions = fixture["查询"] + [dict(编号="Q7", 问题=case["问题"], 关键材料=case["关键材料"])]
    assert {item["编号"] for item in questions} == stages.keys()
    start = perf_counter()
    rank("公告", ["合同公告"], MODEL)
    result = dict(设备=torch.cuda.get_device_name() if torch.cuda.is_available() else "CPU",
                  模型=MODEL.name, 首次加载及预热秒=perf_counter()-start,
                  子问题指纹=sha256(QUERIES.read_bytes()).hexdigest(), 逐题={})
    for item in questions:
        key = item["编号"]
        pool = public if key == "Q7" else dev
        budget = case["预算"] if key == "Q7" else fixture["单次预算"]
        row = dict(问题=item["问题"], 关键材料=item["关键材料"], 候选数=len(pool), 预算=budget)
        for turn in range(3):
            for group in ("AB" if turn % 2 == 0 else "BA"):
                queries = [item["问题"]] if group == "A" else stages[key]
                start = perf_counter()
                selected, ranks = retrieve(queries, pool, budget)
                elapsed = perf_counter()-start
                hit = sorted(set(selected).intersection(item["关键材料"]))
                record = row.setdefault(group, dict(入选=selected, 各查询前三=ranks, 命中=hit,
                                       找齐=len(hit)==len(item["关键材料"]), 耗时秒=[]))
                if selected != record["入选"] or ranks != record["各查询前三"]:
                    raise ValueError(f"{key} {group} 重复排序不一致")
                record["耗时秒"].append(elapsed)
        for group in "AB":
            row[group]["中位秒"] = median(row[group]["耗时秒"])
        result["逐题"][key] = row
        print(key, row["A"]["入选"], row["B"]["入选"], flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = compare()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
