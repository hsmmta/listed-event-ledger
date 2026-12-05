"""用现有开发材料复算提醒口径，并输出四组可回查的输入与裁决。"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from eval.compare_collection import ROOT, read_json
from src.common.storage import initialize, records
from src.extract.termination import evidence
from src.ingest.materials import ingest
from src.verify.alert_rules import AMOUNT, DEFAULT_POLICY, FORECAST, STATUS, evaluate, load_policy


def examples():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize(db)
        for name in ("V5.3-合同终止", "岚泽冷链试用", "来源与业绩"):
            ingest(db, read_json(ROOT / "data/examples" / (name+".json"))["材料"])
        rows = records(db, "")
    by_id = {r["编号"]:r for r in rows}
    states = {v["材料"]:v for v in evidence(rows)}
    facts = {}
    for key in ("Z501","Z502","Z503","T73","T74","P01","P02"):
        row = by_id[key]
        status = states.get(key)
        quote = status or row["说法"][0]
        assert row["正文"][quote["起点"]:quote["终点"]] == quote["原句"]
        fact = dict(公司=row["公司"], 材料=key, 事项=status["事项"] if status else row["事项编号"],
                    归属已确认=bool(status["事项"]) if status else not row["待复核"],
                    来源性质=row["材料性质"], 披露时间=row["发布时间"], 引文=quote["原句"],
                    起点=quote["起点"], 终点=quote["终点"])
        if row.get("业绩值"):
            v = row["业绩值"]
            fact.update(阶段=v["阶段"], 区间=[v["下限"],v["上限"]], 单位=v["单位"],
                        指标=row["指标"], 报告期=row["报告期"])
        elif row["金额"]:
            v = row["金额"][0]
            fact.update(阶段="更正" if v["原文角色"]=="更正后合同金额" else "签署",
                        区间=[v["数值"]]*2, 单位=v["单位"])
        else:
            fact["阶段"] = status["类型"] if status else "签署"
        facts[key] = fact
    return facts


def replay(policy):
    facts = examples()
    watched = {f["公司"] for f in facts.values()}
    return [dict(前事实=facts[a], 后事实=facts[b], 裁决=evaluate(kind,facts[a],facts[b],watched,policy))
            for kind,a,b in [(STATUS,"Z501","Z502"),(STATUS,"Z502","Z503"),
                             (AMOUNT,"T73","T74"),(FORECAST,"P01","P02")]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = replay(load_policy(args.policy))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n",encoding="utf8")
