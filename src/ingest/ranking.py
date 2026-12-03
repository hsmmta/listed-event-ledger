"""Candidate relevance only. Results preserve input order, including zero scores."""
from functools import lru_cache
import re
from typing import Sequence


def _terms(text):
    terms = set()
    for token in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*|[\u3400-\u9fff]+", text.casefold()):
        if len(token) > 1 and "\u3400" <= token[0] <= "\u9fff":
            terms.update(token[i:i + 2] for i in range(len(token) - 1))
        else:
            terms.add(token)
    return terms


@lru_cache(maxsize=1)
def _load_model(name):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(name, padding_side="left")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    network = AutoModelForCausalLM.from_pretrained(name, torch_dtype=dtype).to(device).eval()
    return tokenizer, network


def rank(query: str, texts: Sequence[str], model=None) -> list[float]:
    """Return one [0,1] score per title + newline + body; use a path or HF id for Qwen."""
    if not texts:
        return []
    if model is None:
        terms = _terms(query)
        return [len(terms & _terms(text)) / max(1, len(terms)) for text in texts]

    import torch

    tokenizer, network = _load_model(str(model))
    # Follow Qwen's yes/no prompt and reserve space for its assistant suffix.
    prefix = ('<|im_start|>system\nJudge whether the Document meets the requirements based on '
              'the Query and the Instruct provided. Note that the answer can only be "yes" or "no".'
              '<|im_end|>\n<|im_start|>user\n')
    suffix = '<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'
    instruction = "Retrieve documents that provide evidence relevant to the listed company and event in the query."
    head = tokenizer.encode(prefix, add_special_tokens=False)
    tail = tokenizer.encode(suffix, add_special_tokens=False)
    labels = tokenizer.convert_tokens_to_ids(["no", "yes"])
    scores = []
    with torch.inference_mode():
        for start in range(0, len(texts), 4):
            pairs = [f"<Instruct>: {instruction}\n<Query>: {query}\n<Document>: {doc}"
                     for doc in texts[start:start + 4]]
            ids = tokenizer(pairs, add_special_tokens=False, truncation=True,
                            max_length=2048 - len(head) - len(tail))["input_ids"]
            batch = tokenizer.pad({"input_ids": [head + seq + tail for seq in ids]},
                                  padding=True, return_tensors="pt").to(network.device)
            logits = network(**batch, use_cache=False, logits_to_keep=1).logits[:, -1, labels]
            scores.extend(logits.float().softmax(dim=-1)[:, 1].tolist())
    return scores


if __name__ == "__main__":
    import json
    import sys

    query, texts, model = json.load(sys.stdin)
    print(json.dumps(rank(query, texts, model)))
