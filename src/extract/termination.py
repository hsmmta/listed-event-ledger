"""候选原句保留字符位置。V5.3 只覆盖一份公告内指代单一合同的独立陈述。"""
import re
from collections import defaultdict

from src.link.resolve import SENTENCE, number_field


POSITIVE = re.compile(r"(?:该|本|上述)合同(?:已|已经)(?:正式)?终止[。；]?")
SUSPENDED = re.compile(r"(?:该|本|上述)合同(?:暂缓|暂停)履行[。；]?")
CONDITION = "公司直接发布两句式补充公告，首句声明合同编号、同公司该编号唯一对应已归属事项，整句明确合同已终止。"
EXAMPLE = "本合同已终止。"
COUNTEREXAMPLE = "本合同暂缓履行。"


def clauses(row):
    for sentence in SENTENCE.finditer(row["正文"]):
        text = sentence[0].strip()
        if POSITIVE.fullmatch(text) or SUSPENDED.fullmatch(text):
            start = sentence.start() + len(sentence[0]) - len(sentence[0].lstrip())
            yield dict(材料=row["编号"], 来源=row["来源"], 原句=text, 起点=start,
                       终点=start + len(text), 类型="终止" if POSITIVE.fullmatch(text) else "暂缓")


def evidence(rows):
    contracts = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row.get("合同编号") and row["事项编号"] and row["来源"] == row["公司"] + "公告":
            number, ref, issue = number_field(row)
            if number == row["合同编号"] and ref and not issue:
                contracts[row["公司"], number][row["事项编号"]].append(ref)
    for row in rows:
        if row.get("事件类型") == "业绩" or row["来源"] != row["公司"] + "公告" or row.get("引述来源"):
            continue
        number, _, issue = number_field(row)
        matters = contracts.get((row["公司"], number), {})
        unique = len(matters) == 1 and not issue and number
        # 本阶段只发布单合同的两句式补充公告：编号声明 + 状态原句。
        # 复述传闻、附条件的上下文或一文多事项仍可审阅，但不自动归属。
        sentences = [s[0].strip() for s in SENTENCE.finditer(row["正文"]) if s[0].strip()]
        simple = (len(sentences) == 2 and
                  re.fullmatch(r"(?:本)?合同编号(?:为|是)?[：:]?\s*" + re.escape(number) + r"[。；]?",
                               sentences[0]) is not None)
        unique = unique and simple
        matter = next(iter(matters)) if unique else ""
        for ref in clauses(row):
            yield {**ref, "合同编号": number, "事项": matter, "合同归属依据": matters.get(matter, []),
                   "归属": "公告编号唯一匹配" if unique else "公告形式超出范围，或编号缺失、歧义、缺少同公司合同依据"}
