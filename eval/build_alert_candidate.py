"""用开发材料生成一份可离线重开预警工作台的验收包。"""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from app.alerts import alerts_page
from app.local import EXAMPLES
from src.common.replay import Replay
from src.common.storage import initialize
from src.ingest.materials import batch_changes
from src.verify.alert_center import list_alerts

ROOT = Path(__file__).resolve().parents[1]


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build(destination):
    from eval.contract_alert_trial import run as contract_trial
    from eval.public_alert_trial import run as public_trial

    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"候选包已存在，请另选输出文件：{destination}")
    with TemporaryDirectory(dir=destination.parent) as tmp:
        staging = Path(tmp) / "workbench"
        staging.mkdir()
        with closing(sqlite3.connect(staging / "candidate.sqlite3")) as db:
            initialize(db)
            report = {"合同": contract_trial(db), "业绩": public_trial(db)}
            if not report["合同"]["通过"]:
                raise ValueError(f'合同链未通过：{report["合同"]["检查"]}')
            public = report["业绩"]
            alert = public["预警"]
            old, new = alert["前事实"], alert["后事实"]
            wanted = [entry["编号"] for entry in public["原件回查"]]
            replayed = public_trial(db)
            actual = list_alerts(db, company=alert["公司"])
            early = list_alerts(db, old["披露时间"], company=alert["公司"])
            early_received = list_alerts(db, new["披露时间"], Replay(clock="received"), company=alert["公司"])
            hits = sum(a["依据"] == wanted for a in actual)
            public["指标"] = dict(应报=1, 实报=len(actual), 漏报=int(not hits), 误报=len(actual)-hits,
                                重复提醒=max(0, hits-1), 错引=sum(not e["逐字核对"] for e in public["原件回查"]),
                                提前展示=len(early) + len(early_received))
            checks = {
                "区间报告期和方向": (old["报告期"] == new["报告期"] == "2024年度" and
                                  old["区间"] == ["-7500", "-5500"] and new["区间"] == ["-4800", "-3100"]
                                  and new["单位"] == old["单位"] == "万元"
                                  and alert["中点或单值变化"] == "2550" and alert["变动百分比"] == "39.23"),
                "公开原件重放去重": all(b["重复"] == 1 for b in replayed["批次"]),
                "入库后图谱可比较": all(batch_changes(db, b["批次"])["状态"] == "已比较" for b in public["批次"]),
            }
            public["检查"] = checks
            if not all(checks.values()) or any(public["指标"][k] for k in ("漏报", "误报", "重复提醒", "错引", "提前展示")):
                raise ValueError(f'公开业绩链未通过：{checks}，{public["指标"]}')
        # 重新建立连接，从网页详情入口逐份验证两端原文仍可定位。
        with closing(sqlite3.connect(staging / "candidate.sqlite3")) as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("候选数据库完整性校验失败")
            alerts = list_alerts(db)
            if not {"合同金额更正", "业绩预告修正"} <= {a["规则"] for a in alerts}:
                raise ValueError("两条演示链未同时进入预警中心")
            for a in alerts:
                page = alerts_page(db, {"id": [a["预警编号"]]}, "")
                if any(f'<mark id="source-{side}">' not in page for side in ("old", "new")):
                    raise ValueError("预警全文位置校验失败：" + a["预警编号"])
            report["重开验证"] = [dict(公司=a["公司"], 规则=a["规则"], 依据=a["依据"], 编号=a["预警编号"])
                                  for a in alerts]
        write_json(staging / "两条链路.json", report)
        resources = [
            "src/**/*.py", "app/**/*.py", "app/frontend/*.css", "app/frontend/*.js", "app/frontend/*.html",
            "app/frontend/vendor/*", "ontology/*.ttl", "config/alert_rules.json", "requirements-graph.txt",
            "requirements-collection.txt",
            "data/examples/岚泽合同更正联调.json",
            *["data/examples/" + name for name in sorted({n for names in EXAMPLES.values() for n in names})],
            "data/raw/公告/新动力业绩预告对照/300152_2025-002.pdf",
            "data/raw/公告/新动力业绩预告对照/300152_2025-008.pdf",
        ]
        for pattern in resources:
            for source in ROOT.glob(pattern):
                if source.is_file():
                    target = staging / source.relative_to(ROOT)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
        (staging / "启动预警演示.cmd").write_bytes(
            b'@echo off\r\ncd /d "%~dp0"\r\npython -X utf8 -m app.local --db candidate.sqlite3\r\nif errorlevel 1 pause\r\n')
        (staging / "打开说明.txt").write_text(
            "V5.13 合同更正与业绩修正联调候选包\n"
            "先完整解压到可写目录，再双击“启动预警演示.cmd”。需要本机 Python 3.10 或以上。\n"
            "进入首页左侧“预警中心”。可按公司筛选，在提醒详情分别定位新旧披露原文。\n"
            "两条链路.json 保存本次入库与校验结果。原始 PDF 随包存放于 data/raw。\n"
            "candidate.sqlite3 保存本次独立工作库，关闭窗口后可再次打开。\n"
            "可选图谱依赖见 requirements-graph.txt。SHA256.json 是初始解压内容的校验清单。\n",
            encoding="utf-8-sig")
        files = sorted(p for p in staging.rglob("*") if p.is_file())
        write_json(staging / "SHA256.json", {p.relative_to(staging).as_posix(): sha256(p.read_bytes()).hexdigest()
                                             for p in files})
        archive = Path(tmp) / "candidate.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as package:
            for path in files + [staging / "SHA256.json"]:
                package.write(path, path.relative_to(staging))
        # Windows 上 rename 在目标已存在时失败，保留已有的验收包。
        archive.rename(destination)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    args = parser.parse_args()
    result = build(args.zip)
    print(f'{args.zip} · {len(result["重开验证"])} 条预警')
