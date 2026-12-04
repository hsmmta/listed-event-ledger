"""在固定公告上单独复测排序或证据判断。使用 --help 查看模型入口。"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
from statistics import median
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from eval.compare_collection import FIXTURE, ROOT, read_json
from eval.compare_real_forecast import CASE, load_pools, run
from src.research_planner import CONFIG, NoRedirect, settings

LAYA = "convaiinnovations/laya-multilingual"
REVISION = "d271d5625fc09acfb6e28398584275fdbec9134f"
WEIGHT_SHA = "9d628fd971b700382ac6f65920a86f149777b2e748e0c955fb3b19695aa8f204"
RERANK = "qwen3.7-text-rerank"
QWEN4 = "qwen4-35b-a3b"
CRITERIA = {
    "支持": "给出的公告页直接支持说法，主体、报告期、指标、阶段和数值相符。",
    "反驳": "同一主体、期间、指标和阶段下，公告明确披露与说法相矛盾的信息。",
    "证据不足": "该页缺少必要信息，或仅涉及其他主体、期间、阶段。"
}
INSTRUCTION = "仅使用所给公告页判断说法。注意区分本期与上年同期、原预告与修正后、预测与实际。"


def bailian():
    keys = ("DASHSCOPE_API_KEY", "DASHSCOPE_WORKSPACE_ID")
    values = {}
    if CONFIG.exists():
        for line in CONFIG.read_text("utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in keys:
                values[key.strip()] = value.strip()
    token, workspace = (os.environ.get(k, values.get(k, "")).strip() for k in keys)
    if not token or not re.fullmatch(r"[a-zA-Z0-9-]+", workspace):
        raise ValueError("请在 .env.research 填写 DASHSCOPE_API_KEY 和北京地域的 DASHSCOPE_WORKSPACE_ID")
    return f"https://{workspace}.cn-beijing.maas.aliyuncs.com/compatible-api/v1", token


def post(url, key, payload):
    req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf8"),
                  headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with build_opener(NoRedirect()).open(req, timeout=90) as response:
            return json.load(response)
    except HTTPError as exc:
        raise ValueError(f"模型服务返回 HTTP {exc.code}，请检查服务地址、模型权限和额度") from None


def rerank_scores(query, texts, connection):
    base, key = connection
    data = post(base + "/reranks", key, dict(model=RERANK, query=query, documents=texts, top_n=len(texts)))
    scores = [None] * len(texts)
    for row in data["results"]:
        i, score = row["index"], row["relevance_score"]
        if (type(i) is not int or not 0 <= i < len(scores) or scores[i] is not None
                or type(score) not in (int, float) or not isfinite(score)):
            raise ValueError("排序服务返回无效序号或分数")
        scores[i] = score
    if None in scores:
        raise ValueError("排序服务缺少候选材料")
    return scores


def load_pages():
    import fitz
    documents = {m["编号"]: m for m in read_json(CASE)["材料"]}
    cases = read_json(ROOT / "eval/cases/公告证据判断.json")
    gold = read_json(ROOT / "eval/expected/公告证据判断.json")
    if len(cases) != len(gold) or {c["id"] for c in cases} != gold.keys():
        raise ValueError("题号与参考答案不一致")
    pages = {}
    for case in cases:
        doc_id, page = case["document"], case["page"]
        if (doc_id, page) in pages:
            continue
        doc = documents[doc_id]
        path = ROOT / doc["PDF"]
        if sha256(path.read_bytes()).hexdigest() != doc["SHA256"]:
            raise ValueError(f"公告指纹不符 {doc_id}")
        with fitz.open(path) as pdf:
            pages[doc_id, page] = pdf[page - 1].get_text().strip()
    return cases, pages, gold


def decision_backend(name):
    if name == "laya":
        import laya
        local = ROOT / "archive/local/models/laya-multilingual"
        model = laya.load(str(local) if local.is_dir() else LAYA, revision=REVISION,
                          expected_sha256={"model.safetensors": WEIGHT_SHA})
        def classify(state):
            result = model.predict(state, {"evidence": {"type": "choice", "instructions": INSTRUCTION,
                                                        "criteria": CRITERIA}})
            return result["answers"]["evidence"]["choice"]
        return LAYA, classify
    if name == "qwen4":
        base, key = bailian()
        model = QWEN4
    else:
        cfg = settings()
        base, key, model = (cfg[k] for k in ("RESEARCH_BASE_URL", "RESEARCH_API_KEY", "RESEARCH_MODEL"))
    system = INSTRUCTION + json.dumps(CRITERIA, ensure_ascii=False) + ' 仅输出 JSON 对象，label 取上述三个键之一。'
    def classify(state):
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(state, ensure_ascii=False)}]
        payload = dict(model=model, messages=messages, response_format={"type": "json_object"})
        if name == "qwen4":
            payload["enable_thinking"] = False
        result = post(base.rstrip("/") + "/chat/completions", key, payload)
        return json.loads(result["choices"][0]["message"]["content"])["label"]
    return model, classify


def decisions(name):
    cases, pages, gold = load_pages()
    start = perf_counter()
    model, predict = decision_backend(name)
    init_time = perf_counter() - start
    rows = []
    for c in cases:
        state = {"说法": c["claim"], "公告原文": pages[c["document"], c["page"]]}
        start = perf_counter()
        label = predict(state)
        elapsed = perf_counter() - start
        if label not in CRITERIA:
            raise ValueError(f"{c['id']} 返回无效类别")
        rows.append(dict(**c, expected=gold[c["id"]], predicted=label, seconds=round(elapsed, 5)))
    correct = sum(r["predicted"] == r["expected"] for r in rows)
    return dict(model=model, revision=REVISION if name == "laya" else None, initialization_seconds=init_time,
                correct=correct, total=len(rows), median_seconds=median(r["seconds"] for r in rows),
                predictions=dict(Counter(r["predicted"] for r in rows)), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=["rerank", "laya", "research", "qwen4"])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.model == "rerank":
        connection = bailian()
        case = read_json(CASE)
        dev, pool = load_pools(case, False)
        result = dict(model=RERANK, **run(rerank_scores, RERANK, connection, read_json(FIXTURE), case, dev, pool))
    else:
        result = decisions(args.model)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(result["model"], args.out)


if __name__ == "__main__":
    main()
