"""按既定查询、参考答案和候选池比较三个排序器。模型按顺序加载。"""
import argparse
from functools import lru_cache
import gc
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from eval.compare_collection import FIXTURE, ROOT, read_json
from src.ingest.ranking import rank, _load_model

CASE = ROOT / "eval/expected/新动力业绩修正盲测.json"


def load_pools(case, fetch):
    import fitz
    development = {}
    for filename in read_json(FIXTURE)["样例文件"]:
        for row in read_json(ROOT / "data/examples" / filename)["材料"]:
            development[row["编号"]] = row.get("标题", row["来源"]) + "\n" + row["正文"]
    pool = dict(development)
    for item in case["材料"]:
        path = ROOT / item["PDF"]
        if fetch and not path.exists():
            import requests
            response = requests.get(item["来源地址"], timeout=30)
            response.raise_for_status()
            if sha256(response.content).hexdigest() != item["SHA256"]:
                raise ValueError("下载文件指纹不匹配")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(response.content)
        if sha256(path.read_bytes()).hexdigest() != item["SHA256"]:
            raise ValueError(f"材料指纹不匹配：{path}")
        with fitz.open(path) as doc:
            body = "\n".join(page.get_text() for page in doc)
        pool[item["编号"]] = item["标题"] + "\n" + body
    return development, pool


@lru_cache(maxsize=1)
def load_bge(path):
    import torch
    from transformers import AutoTokenizer, AutoModelForSequenceClassification
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(path)
    net = AutoModelForSequenceClassification.from_pretrained(
        path, torch_dtype=torch.float16 if device == "cuda" else torch.float32).to(device).eval()
    return tokenizer, net


def rank_bge(query, texts, path):
    import torch
    tokenizer, net = load_bge(path)
    scores = []
    with torch.inference_mode():
        for start in range(0, len(texts), 4):
            group = texts[start:start+4]
            tokens = tokenizer([query] * len(group), group, padding=True, truncation="only_second",
                               max_length=512, return_tensors="pt").to(net.device)
            scores.extend(net(**tokens).logits.flatten().float().tolist())
    return scores


def run(scoring, label, path, fixtures, case, dev, pool):
    def timed(question, candidates):
        tic = perf_counter()
        values = scoring(question, list(candidates.values()), path)
        elapsed = perf_counter() - tic
        ordered = sorted(zip(candidates, values, strict=True), key=lambda pair: (-pair[1], pair[0]))
        return elapsed, [key for key, _ in ordered]

    question = case["问题"]
    cold, ordered = timed(question, pool)
    warm = []
    for _ in range(5):
        elapsed, replay = timed(question, pool)
        if replay != ordered:
            raise RuntimeError(f"{label} 重复运行排名发生变化")
        warm.append(elapsed)
    development = {}
    for item in fixtures["查询"]:
        _, ids = timed(item["问题"], dev)
        selected = ids[:fixtures["单次预算"]]
        development[item["编号"]] = dict(前三=selected, 命中=sorted(set(selected) & set(item["关键材料"])))
    return dict(首批秒=cold, 热运行秒=warm, 热运行中位秒=median(warm),
                新案例排名=ordered, 命中=sorted(set(ordered[:case["预算"]]) & set(case["关键材料"])),
                开发集命中=sum(len(v["命中"]) for v in development.values()), 开发集详情=development)


def main():
    import torch
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch-pdfs", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    case, fixtures = read_json(CASE), read_json(FIXTURE)
    dev, pool = load_pools(case, args.fetch_pdfs)
    result = dict(设备=torch.cuda.get_device_name() if torch.cuda.is_available() else "CPU",
                  参考文件指纹=sha256(CASE.read_bytes()).hexdigest(), 开发候选数=len(dev), 新案例候选数=len(pool),
                  新案例预算=case["预算"], 方案={})
    models = ROOT / "archive/local/models"
    for label, fn, path in [("规则",rank,None),("千问",rank,models/"Qwen3-Reranker-0.6B"),
                            ("BGE",rank_bge,models/"bge-reranker-base")]:
        values = run(fn,label,path,fixtures,case,dev,pool)
        result["方案"][label] = values
        print(label, values["新案例排名"][:3], values["开发集命中"], values["热运行中位秒"], flush=True)
        _load_model.cache_clear()
        load_bge.cache_clear()
        gc.collect()
        torch.cuda.empty_cache()
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n",encoding="utf8")


if __name__ == "__main__":
    main()
