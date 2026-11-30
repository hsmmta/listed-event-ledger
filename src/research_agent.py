"""在指定公司、事项和披露分钟内回答研究问题。"""
import argparse
from collections import defaultdict
import json
import re
import sqlite3

from src.common.citations import quote_anchor
from src.research_planner import check_plan, model_plan, offline_plan
from src.research_tools import open_snapshot
from src.verify.amount_review import DEFAULT_DB


SIGN_ACTIONS = {"尚未签约", "称已签约", "拟签约", "候选"}


class AgentRun:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.calls = []
        self.evidence = {}
        self.pending = []
        self.edges = []

    def call(self, tool, **params):
        result = self.snapshot.call(tool, **params)
        self.calls.append({"工具": tool, "参数": params, "状态": result["状态"]})
        return result

    def cite(self, evidence_id):
        if evidence_id not in self.evidence:
            result = self.call("read", evidence_id=evidence_id)
            if result["状态"] != "已定位" or result["截至"] != self.snapshot.cutoff:
                raise ValueError("引用无法在当前时点复核")
            self.evidence[evidence_id] = result
        return self.evidence[evidence_id]

    def signing(self, traced):
        usable = [(claim, source) for claim, source in traced if source["状态"] == "公告披露"]
        if not usable:
            for claim, source in traced:
                self.cite(claim["证据编号"])
            self.pending.append("当前缺少明确签署进度的公司公告")
            return "现有依据不足以确认正式签约。"
        # 同一披露分钟的多条说法共同展示，避免用排列顺序覆盖候选或否定说法。
        latest = max(row["披露时间"] for row, _ in usable)
        statements = []
        for claim, source in usable:
            if claim["披露时间"] == latest:
                ref = self.cite(claim["证据编号"])
                statements.append(f'{ref["材料"]} 披露“{ref["原句"]}”')
        actions = {claim["动作"] for claim, _ in usable if claim["披露时间"] == latest}
        if {"尚未签约", "称已签约"} <= actions:
            self.pending.append("同一披露分钟存在相反的签署说法")
            verdict = "签署状态待核。"
        elif "尚未签约" in actions:
            verdict = "截至该公告披露时尚未正式签约。"
        elif "称已签约" in actions:
            verdict = "公司已公告签署。"
        else:
            verdict = "现有公告只支持候选或拟签阶段。"
            self.pending.append("缺少正式签署公告")
        return verdict + " " + "；".join(dict.fromkeys(statements))

    def origins(self, traced, requested):
        roots = defaultdict(list)
        documents = set()
        for claim, source in traced:
            doc = source["材料"]
            documents.add(doc)
            self.cite(source["本篇证据编号"])
            if not source["证据链"]:
                self.pending.append(doc + "：" + source["待核原因"])
                continue
            chain = [self.cite(key)["材料"] for key in source["证据链"]]
            for parent, child in zip(source["证据链"], source["证据链"][1:]):
                edge = {"起点": child, "关系": "引用上游", "终点": parent}
                if edge not in self.edges:
                    self.edges.append(edge)
            roots[chain[0]].append(" → ".join(chain))
        missing = sorted(requested - documents)
        if missing:
            self.pending.append("当前事项与时点没有可核对的说法：" + "、".join(missing))
        lines = [f'可追溯起点 {root}：' + "；".join(dict.fromkeys(paths)) for root, paths in roots.items()]
        if not lines:
            return "现有引句不足以确认报道同源。"
        if self.pending or len(documents) < 2:
            conclusion = "当前证据不足以确认多篇报道全部同源。"
        elif len(roots) == 1:
            conclusion = "这些说法可追溯到同一份材料。"
        else:
            conclusion = "当前可见材料显示多个报道起点，来源独立性仍需核查。"
            self.pending.append("不同可见起点不能直接证明独立采写")
        return conclusion + " " + "。".join(lines) + "。"

    def amount(self, state, traced):
        if not re.search(r"[0-9]\s*(?:亿元|万元|元)", state["披露摘要"]) and not any(
            item["规则"] == "R3" for item in state["核验"]
        ):
            self.pending.append("当前披露未给出可核对的合同金额")
            return "合同金额及其变化原因待核。"
        for claim, source in traced:
            self.cite(source["本篇证据编号"])
            if source["状态"] == "待核":
                self.pending.append(source["待核原因"])
            for key in source["证据链"]:
                self.cite(key)
        changes = [item for item in state["核验"] if item["规则"] == "R3"]
        lines = []
        for item in changes:
            old = self.cite(item["旧证据编号"])
            new = self.cite(item["新证据编号"])
            self.edges.append({"起点": new["证据编号"], "关系": "公司更正原披露", "终点": old["证据编号"],
                               "时间": item["首次可用"]})
            lines.append(f'{new["材料"]} 更正 {old["材料"]} 的原披露。{item["说明"]}。')
        for edit in state["金额修订"]:
            key = quote_anchor(state["材料"], edit["起点"], edit["终点"])
            self.cite(key)
            change = f'{edit["原值"]} → {edit["新值"]}'
            self.edges.append({"起点文字": "人工复核 " + change, "关系": "复核依据", "终点": key,
                               "时间": edit["处理时间"]})
            lines.append(f'{state["材料"]} 的抽取值经研究者复核：{change}。处理人：{edit["处理人"]}；'
                         f'处理时间：{edit["处理时间"]}；依据：{edit["理由"]}。')
        if lines:
            return " ".join(lines)
        for key in state["证据编号"]:
            self.cite(key)
        self.pending.extend(state["待核原因"])
        if any("机器抽取值待核" in reason for reason in state["待核原因"]):
            return f'{state["材料"]} 的同一句包含多个金额，目前仅有机器抽取候选，签约金额仍待人工复核。'
        self.pending.append("当前截面未找到能唯一对应原公告的公司金额更正")
        return f'{state["口径"]}（{state["材料"]}）：{state["披露摘要"]}。尚无充分依据解释为公司更正。'

    def execute(self, intent, tools, company, query, question):
        if not tools:
            self.pending.append("当前覆盖合同签署、报道出处和合同金额问题")
            return "该问题超出当前研究范围。", []
        location = self.call("locate", company=company, query=query)
        if location["状态"] != "唯一命中":
            self.pending.append("请核对公司、项目或合同编号" if location["候选"] else "当前时点未能唯一定位事项")
            for item in location["未归属材料"]:
                self.pending.extend(item["待核原因"])
                for claim in item["说法"]:
                    self.cite(claim["证据编号"])
            for candidate in location["候选"]:
                for key in candidate["归并证据编号"]:
                    self.cite(key)
            return location["状态"] + "，暂缓形成事项结论。", location["候选"]
        state = self.call("state", matter_id=location["候选"][0]["事项编号"])
        requested = set(re.findall(r"(?<![A-Za-z0-9])[A-Za-z]+[0-9]+(?![A-Za-z0-9])", question)) if intent == "出处" else set()
        if intent == "出处" and not requested and any(event["材料"] == query for event in state["时间线"]):
            requested = {query}
        traced = []
        if "trace" in tools:
            for event in state["时间线"]:
                if intent == "金额" and event["材料"] != state["材料"]:
                    continue
                if requested and event["材料"] not in requested:
                    continue
                for claim in event["说法"]:
                    if intent == "签署" and claim["动作"] not in SIGN_ACTIONS:
                        continue
                    traced.append(({**claim, "披露时间": event["披露时间"]},
                                   self.call("trace", claim_id=claim["说法编号"])))
        if intent == "签署":
            return self.signing(traced), []
        if intent == "出处":
            return self.origins(traced, requested), []
        return self.amount(state, traced), []


FOLLOW_UPS = {"金额": "合同金额为何变化？", "出处": "这些说法是否同源？", "签署": "当时签没签？"}


def ask(snapshot, question, company, query, mode="offline", previous_intent=""):
    if not all(isinstance(value, str) and value.strip() for value in (question, company, query)):
        raise ValueError("需要问题、公司和事项检索词")
    if mode not in {"offline", "model"}:
        raise ValueError("未知的规划模式")
    effective = question.strip()
    if re.fullmatch(r"(?:那么?|这|换到)?(?:这个项目|这个|这家公司|这家|现在|当时|后来|这个时点)?呢[？?]?", effective):
        effective = FOLLOW_UPS.get(previous_intent, effective)
    plan = model_plan(effective) if mode == "model" else offline_plan(effective)
    intent, tools = check_plan(plan)
    run = AgentRun(snapshot)
    conclusion, candidates = run.execute(intent, tools, company, query, question)
    return {"局部关系": run.edges, "实际提问": effective, "截至": snapshot.cutoff, "公司": company, "检索词": query, "问题": question,
            "模式": mode, "意图": intent, "计划": tools, "结论": conclusion, "候选": candidates,
            "证据": list(run.evidence.values()), "待核原因": list(dict.fromkeys(run.pending)),
            "调用记录": run.calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--until", required=True)
    parser.add_argument("--company", required=True)
    parser.add_argument("--query", required=True, help="正在研究的项目名或合同编号")
    parser.add_argument("--mode", choices=("offline", "model"), default="offline")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("question")
    args = parser.parse_args()
    try:
        with open_snapshot(args.db, args.until) as snapshot:
            answer = ask(snapshot, args.question, args.company, args.query, args.mode)
    except (sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"问答失败：{exc}\n")
    if args.json:
        print(json.dumps(answer, ensure_ascii=False, indent=2))
        return
    print(f'{answer["截至"]} · {args.company} · {args.query} · {args.mode}\n{answer["结论"]}')
    for candidate in answer["候选"]:
        print("候选", candidate["项目"], candidate["合同编号"], candidate["事项编号"])
    for ref in answer["证据"]:
        print(f'[{ref["材料"]}] {ref["来源"]} {ref["披露时间"]}  「{ref["原句"]}」 {ref["工作台定位"]}')
    for reason in answer["待核原因"]:
        print("待核", reason)
    print("调用", " → ".join(step["工具"] for step in answer["调用记录"]))


if __name__ == "__main__":
    main()
