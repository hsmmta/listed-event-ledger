"""面向研究问答的四个只读工具；同一会话固定工作库事务与披露截止分钟。"""
import argparse
from collections import defaultdict
from contextlib import closing, contextmanager
import json
from pathlib import Path
from urllib.parse import urlencode
import sqlite3

from src.common.citations import quote_anchor
from src.common.replay import Replay
from src.common.storage import SCHEMA_VERSION, records, stamp
from src.extract.contracts import AMOUNT_FIELD
from src.verify import amount_review
from src.verify.assessments import assessment_details
from src.verify.judgment import judgment
from src.verify.sources import CITE


PARAMETERS = {
    "locate": ("company", "query"),
    "state": ("matter_id",),
    "trace": ("claim_id",),
    "read": ("evidence_id",),
}


@contextmanager
def open_snapshot(path, until, params=None):
    if not isinstance(until, str) or not until.strip():
        raise ValueError("需要明确的查询截止分钟")
    cutoff = stamp(until.replace("T", " "))
    path = Path(path).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if path == amount_review.DEFAULT_DB.resolve():
            audit = amount_review.audit_path().resolve()
            db.execute("ATTACH DATABASE ? AS audit", (audit.as_uri() + "?mode=ro",))
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            raise ValueError("请先通过工作台打开并升级旧工作库")
        replay = Replay.parse(db, params or {})
        yield ResearchSnapshot(db, replay.cutoff(cutoff), replay)


class ResearchSnapshot:
    def __init__(self, db, cutoff, replay=Replay()):
        self.replay = replay
        self.db = db
        self.cutoff = cutoff
        self.rows = records(db, cutoff, replay)
        self.docs = {row["编号"]: row for row in self.rows}
        self.groups = defaultdict(list)
        self.evidence = {}
        self.claims = {}
        self.by_doc = defaultdict(list)
        self.money_refs = defaultdict(list)
        for row in self.rows:
            doc = row["编号"]
            if row["事项编号"]:
                self.groups[row["事项编号"]].append(row)
            for ref in row["归并证据"]:
                self.register(self.docs[ref["材料"]], ref["起点"], ref["终点"], ref["引句"])
            for claim in row["说法"]:
                evidence = self.register(row, claim["起点"], claim["终点"], claim["原句"])
                key = f'{evidence}/{claim["动作"]}'
                self.claims[key] = (row, claim, evidence)
                self.by_doc[doc].append({"说法编号": key, "动作": claim["动作"], "证据编号": evidence})
            if row.get("事件类型") != "业绩":
                for match in AMOUNT_FIELD.finditer(row["正文"]):
                    self.money_refs[doc].append(self.register(row, *match.span(), match[0]))
            task = row.get("金额复核")
            if task:
                self.money_refs[doc].append(self.register(row, task["起点"], task["终点"], task["原句"]))

    def register(self, row, start, end, text):
        if not 0 <= start < end <= len(row["正文"]) or row["正文"][start:end] != text:
            raise ValueError(f'{row["编号"]} 引句与原文位置不一致')
        key = quote_anchor(row["编号"], start, end)
        self.evidence[key] = (row["编号"], start, end)
        return key

    def call(self, tool, **params):
        if tool not in PARAMETERS or set(params) != set(PARAMETERS[tool]):
            raise ValueError("工具名或参数不符合调用约定")
        if any(not isinstance(value, str) or not value.strip() for value in params.values()):
            raise ValueError("工具参数必须为非空文本")
        return {"截至": self.cutoff, **getattr(self, tool)(**params)}

    def locate(self, company, query):
        candidates, pending = [], []
        groups = defaultdict(list)
        for row in self.rows:
            if row["公司"] != company or not any(
                query.casefold() in str(row.get(field) or "").casefold()
                for field in ("项目", "事项编号", "合同编号", "编号")
            ):
                continue
            if row["事项编号"]:
                groups[row["事项编号"]].append(row)
            else:
                pending.append({"材料": row["编号"], "待核原因": row["待复核"],
                                "候选合同编号": row["候选合同编号"], "说法": self.by_doc[row["编号"]]})
        for matter, matches in groups.items():
            row = matches[-1]
            refs = [quote_anchor(ref["材料"], ref["起点"], ref["终点"])
                    for match in matches for ref in match["归并证据"]]
            candidates.append({"事项编号": matter, "项目": row["项目"], "合同编号": row["合同编号"],
                               "对手": row["对手"], "归并证据编号": list(dict.fromkeys(refs)),
                               "命中材料": [r["编号"] for r in matches],
                               "说法": self.by_doc[row["编号"]]})
        status = "未命中"
        if len(candidates) > 1:
            status = "多个候选"
        elif candidates:
            status = "唯一命中"
        elif pending:
            status = "待核"
        return {"状态": status, "公司": company, "候选": candidates, "未归属材料": pending}

    def state(self, matter_id):
        events = self.groups.get(matter_id)
        if not events:
            return {"状态": "未命中", "原因": "此时点未找到该事项，请重新定位"}
        official = [row for row in events if row["材料性质"] == "公告披露"]
        latest = (official or events)[-1]
        details = []
        for item in assessment_details(self.db, self.rows, self.replay):
            if self.docs[item["新依据"]["材料"]]["事项编号"] != matter_id:
                continue
            detail = {key: item[key] for key in ("规则", "关系", "说明", "成立条件", "首次可用")}
            for side in ("旧", "新"):
                ref = item[side + "依据"]
                detail[side + "证据编号"] = self.register(self.docs[ref["材料"]], ref["起点"], ref["终点"], ref["引句"])
            details.append(detail)
        doc = latest["编号"]
        basis = [c["证据编号"] for c in self.by_doc[doc]] + self.money_refs[doc]
        pending = list(latest["待复核"])
        review = latest.get("金额复核")
        if review and not review["记录"]:
            pending.append("同句存在多种金额，机器抽取值待核")
        return {"状态": "已定位", "事项编号": matter_id, "公司": latest["公司"], "项目": latest["项目"],
                "口径": "最近公告所述" if official else "仅见报道或转述", "材料": doc,
                "披露时间": latest["发布时间"], "披露摘要": judgment(latest),
                "证据编号": list(dict.fromkeys(basis)), "待核原因": pending,
                "金额修订": review["记录"] if review else [],
                "时间线": [{"材料": r["编号"], "披露时间": r["发布时间"], "说法": self.by_doc[r["编号"]]}
                         for r in events], "核验": details}

    def trace(self, claim_id):
        if claim_id not in self.claims:
            return {"状态": "未命中", "原因": "此时点没有该说法"}
        row, claim, evidence = self.claims[claim_id]
        base = {"说法编号": claim_id, "本篇证据编号": evidence, "材料": row["编号"]}
        if row["材料性质"] == "公告披露":
            return {**base, "状态": "公告披露", "证据链": [evidence]}
        finding = next(f for f in row["出处判断"] if f["动作"] == claim["动作"]
                       and f["本篇引句"]["起点"] == claim["起点"] and f["本篇引句"]["终点"] == claim["终点"])
        chain = [quote_anchor(r["材料"], r["起点"], r["终点"]) for r in finding["报道链"]]
        if chain:
            return {**base, "状态": "可追溯", "证据链": chain, "起点证据编号": chain[0]}
        result = {**base, "状态": "待核", "待核原因": finding["说明"], "证据链": []}
        cite = CITE.match(claim["原句"])
        if cite:
            result["所引来源"], result["所引稿号"] = cite.groups()
            if cite[2] not in self.docs:
                result["待核原因"] = f"截至此时未见{cite[1]}原稿 {cite[2]}"
        return result

    def read(self, evidence_id):
        if evidence_id not in self.evidence:
            return {"状态": "未命中", "原因": "此时点没有该证据编号"}
        doc, start, end = self.evidence[evidence_id]
        row = self.docs[doc]
        return {"状态": "已定位", "证据编号": evidence_id, "材料": doc, "来源": row["来源"],
                "披露时间": row["发布时间"], "起点": start, "终点": end, "原句": row["正文"][start:end],
                "工作台定位": "/?" + urlencode({"until": self.cutoff, **self.replay.params()}) + "#" + evidence_id}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=amount_review.DEFAULT_DB)
    parser.add_argument("--until", required=True, help="北京时间 YYYY-MM-DD HH:MM")
    commands = parser.add_subparsers(dest="tool", required=True)
    for tool, fields in PARAMETERS.items():
        command = commands.add_parser(tool)
        for field in fields:
            command.add_argument(field)
    args = parser.parse_args()
    try:
        with open_snapshot(args.db, args.until) as tools:
            result = tools.call(args.tool, **{field: getattr(args, field) for field in PARAMETERS[args.tool]})
    except (ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"查询失败：{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
