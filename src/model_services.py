"""百炼排序与项目聊天模型共用的 HTTP 传输。"""
import json
from math import isfinite
import os
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from src.research_planner import CONFIG, NoRedirect

RERANK = "qwen3.7-text-rerank"


def bailian():
    token = ""
    if CONFIG.exists():
        for line in CONFIG.read_text("utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "DASHSCOPE_API_KEY":
                token = value.strip()
    token = os.environ.get("DASHSCOPE_API_KEY", token).strip()
    if not token:
        raise ValueError("请在 .env.research 填写北京地域的 DASHSCOPE_API_KEY")
    return "https://dashscope.aliyuncs.com", token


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
    data = post(base + "/api/v1/services/rerank/text-rerank/text-rerank", key,
                dict(model=RERANK, input=dict(query=query, documents=texts), parameters=dict(top_n=len(texts))))
    scores = [None] * len(texts)
    for row in data["output"]["results"]:
        i, score = row["index"], row["relevance_score"]
        if (type(i) is not int or not 0 <= i < len(scores) or scores[i] is not None
                or type(score) not in (int, float) or not isfinite(score)):
            raise ValueError("排序服务返回无效序号或分数")
        scores[i] = score
    if None in scores:
        raise ValueError("排序服务缺少候选材料")
    return scores
