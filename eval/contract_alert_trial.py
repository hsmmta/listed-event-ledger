"""岚泽虚构开发样例的合同预警联调，从原件回查两端证据。"""
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from html import escape
import json
from pathlib import Path

from app.alerts import alerts_page
from src.common.replay import Replay
from src.common.storage import records
from src.ingest.materials import batch_changes, batch_record, ingest_batch, replay_payload
from src.verify.alert_center import list_alerts

ROOT = Path(__file__).resolve().parents[1]
FIRST = ("T73", "T74")
SECOND = ("T75U", "T76U")
EVIDENCE_AMOUNTS = {"T73": ("735万元",), "T74": ("735万元", "705万元"),
                    "T75U": ("7050000元", "0.0705亿元"), "T76U": ("705万元", "6900000元")}


def run(db):
    originals, locations = {}, {}
    for name in ("岚泽冷链试用", "岚泽合同更正联调"):
        path = ROOT / "data" / "examples" / (name + ".json")
        raw = path.read_bytes()
        for index, row in enumerate(json.loads(raw)["材料"]):
            key = row["编号"]
            originals[key] = row
            locations[key] = dict(路径=path.relative_to(ROOT).as_posix(), 文件SHA256=sha256(raw).hexdigest(),
                                  JSON指针=f"/材料/{index}/正文")

    batches, observations, checks = [], [], {}
    def put(label, rows, expected=None):
        batch, counts, errors = ingest_batch(db, rows, origin="开发联调：" + label)
        record = batch_record(db, batch)
        alerts = record["预警"]
        changes = batch_changes(db, batch)
        batches.append(dict(场景=label, 批次=batch, 入库=counts, 错误=errors,
                            明细=[dict(提交=i["原始输入"]["编号"], 对照=i["对照材料"], 结果=i["处理结果"])
                                  for i in record["明细"]],
                            图谱状态=changes["状态"], 图谱原因=changes.get("原因", ""),
                            新增核验判断=changes.get("新增", {}).get("核验判断", []),
                            预警待核=changes["预警待核"],
                            预警=[a["预警编号"] for a in alerts], 应报依据=list(expected) if expected else []))
        observations.extend((label, a) for a in alerts)
        return record

    news = put("报道及同源转载", [originals[k] for k in ("T71", "T71-R", "T72")])
    before = put("先收到更正", [originals["T74"]])
    late = put("旧公告晚到", [originals["T73"]], FIRST)
    replay = put("重放更正及原公告别名", replay_payload(before)["材料"] + [dict(originals["T73"], 编号="T73-R")])
    equal = put("跨单位等值", [originals["T75U"]])
    changed = put("跨单位减少", [originals["T76U"]], SECOND)

    domain = {r["编号"]: r for r in records(db, "") if r["编号"] in originals}
    repost = domain.get("T71-R", {})
    checks["转载回溯同一报道"] = any([ref["材料"] for ref in claim["报道链"]] == ["T71", "T71-R"]
                                 for claim in repost.get("出处判断", []))
    checks["缺旧公告时更正待核"] = any(row["材料"] == "T74" for row in batches[1]["预警待核"])
    checks["重放及别名命中原件"] = [(r["处理结果"], r["对照材料"]) for r in replay["明细"]] == [
        ("重复", "T74"), ("重复", "T73")]
    checks["等值更正已关联原公告"] = any(
        link["关系"] == "金额更正" and [ref["材料"] for ref in link["依据"]] == ["T74", "T75U"]
        for link in domain.get("T75U", {}).get("核验", []))

    snapshots = []
    def view(label, expected, until="", replay=Replay()):
        observed = [a["依据"] for a in list_alerts(db, until, replay, company="岚泽公司")]
        wanted = [list(pair) for pair in expected]
        snapshots.append(dict(场景=label, 截至=until, 口径=replay.clock, 批次=replay.batch, 边界=replay.side,
                              应见=wanted, 实见=observed))

    view("更正披露前", [], originals["T73"]["发布时间"])
    view("更正披露时", [FIRST], originals["T74"]["发布时间"])
    view("实际收到公告前", [], originals["T74"]["发布时间"], Replay(clock="received"))
    for record, expected in ((news, []), (before, []), (late, [FIRST]), (replay, [FIRST]),
                             (equal, [FIRST]), (changed, [FIRST, SECOND])):
        scoped = Replay.parse(db, dict(clock=["received"], batch=[str(record["批次"])]))
        view("实收批次后", expected, replay=scoped)
    checks["历史截面符合预期"] = all(sorted(v["应见"]) == sorted(v["实见"]) for v in snapshots)

    citations, results = [], []
    for label, a in observations:
        page = alerts_page(db, {"id": [a["预警编号"]]}, "")
        pair = tuple(a["依据"])
        expected = {FIRST[1]: FIRST, SECOND[1]: SECOND}.get(a["后事实"]["材料"], ())
        for index, (field, side) in enumerate((("前事实", "old"), ("后事实", "new"))):
            fact = a[field]
            key = fact["材料"]
            row = originals.get(key, {})
            start, end, quote = fact["起点"], fact["终点"], fact["引文"]
            valid = (pair == expected and bool(expected) and expected[index] == key and
                     row.get("来源") == fact["来源"] and row.get("发布时间") == fact["披露时间"] and
                     0 <= start < end <= len(row.get("正文", "")) and row["正文"][start:end] == quote and
                     all(token in quote for token in ("LX-712", *EVIDENCE_AMOUNTS[key])) and
                     f'<mark id="source-{side}">{escape(quote)}</mark>' in page)
            citations.append(dict(预警编号=a["预警编号"], 端=field, 材料=key, 起点=start, 终点=end,
                                  引文=quote, 原件=locations.get(key), 通过=valid))
        results.append(a)
    expected_by_label = {"旧公告晚到": FIRST, "跨单位减少": SECOND}
    actual = Counter(tuple(a["依据"]) for _, a in observations)
    expected_pairs = set(expected_by_label.values())
    metrics = dict(应报=len(expected_pairs), 实报=len(observations),
                   漏报=sum(pair not in actual for pair in expected_pairs),
                   误报=sum(n for pair, n in actual.items() if pair not in expected_pairs),
                   重复提醒=sum(max(n-1, 0) for n in actual.values()),
                   错引=sum(not c["通过"] for c in citations),
                   提前展示=sum(sum(pair not in v["应见"] for pair in v["实见"]) for v in snapshots))
    checks["触发批次正确"] = all(expected_by_label.get(label) == tuple(a["依据"]) for label, a in observations)
    expected_changes = {FIRST: (Decimal("-30"), "-4.08"), SECOND: (Decimal("-15"), "-2.13")}
    checks["金额与百分比"] = all(
        a["单位"] == "万元" and expected_changes.get(tuple(a["依据"])) == (
            Decimal(a["中点或单值变化"]), a["变动百分比"]) for a in results)
    checks["无导入失败"] = all(not b["错误"] for b in batches)
    checks["各批图谱已比较"] = all(b["图谱状态"] == "已比较" for b in batches)
    changes_by_scene = {b["场景"]: [[ref["材料"] for ref in finding["依据"]] for finding in b["新增核验判断"]]
                        for b in batches}
    checks["三次更正均写入图谱"] = all(list(pair) in changes_by_scene[label] for label, pair in (
        ("旧公告晚到", FIRST), ("跨单位等值", ("T74", "T75U")), ("跨单位减少", SECOND)))
    by_pair = {tuple(a["依据"]): a for a in results}
    checks["跨过等值更正关联上次预警"] = (
        FIRST in by_pair and SECOND in by_pair and by_pair[SECOND]["上一条预警"] == by_pair[FIRST]["预警编号"])
    passed = all(checks.values()) and all(metrics[k] == 0 for k in ("漏报", "误报", "重复提醒", "错引", "提前展示"))
    return dict(通过=passed, 指标=metrics, 批次=batches, 检查=checks, 历史截面=snapshots,
                预警=results, 原件定位=citations)
