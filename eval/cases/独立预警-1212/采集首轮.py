"""仅在 12 日冻结候选后运行；采集原始批次与工作台页面，不访问参考答案。"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread
from time import sleep
from urllib.request import urlopen

CASES = Path(__file__).resolve().parent
ROOT = CASES.parents[2]
TZ = timezone(timedelta(hours=8))


def now():
    return datetime.now(TZ).isoformat(timespec="milliseconds")


def collect(destination):
    destination.mkdir(parents=True, exist_ok=False)
    db = destination / "独立.sqlite3"
    config = ROOT / "config/alert_rules.json"
    policy = json.loads(config.read_bytes())
    watched = set(policy["关注公司"])
    if not {"渚江公司", "澄浦公司"} <= watched or "泽影公司" in watched:
        raise ValueError("参评配置与题面名单不符，请登记为前置条件失败")
    rules = policy["规则"]
    if (policy["版本"] not in ("demo-1", "demo-2") or
            not all(rules[k]["启用"] for k in ("合同履行变化", "合同金额更正", "业绩预告修正")) or
            str(rules["合同金额更正"]["升级变动百分比"]) != "10" or
            str(rules["业绩预告修正"]["升级变动百分比"]) != "20"):
        raise ValueError("规则版本、启用项或演示阈值与本组题面不符")

    def save(name, value):
        (destination / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf-8")

    def cli(name, *args):
        result = subprocess.run([sys.executable, "-X", "utf8", "-m", "src.event_tracker",
                                 "--db", str(db), *args], cwd=ROOT, capture_output=True)
        (destination / name).write_bytes(result.stdout)
        if result.stderr:
            (destination / (name + ".stderr")).write_bytes(result.stderr)
        result.check_returncode()
        return result.stdout.decode("utf-8")

    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    tracked = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT)
    (destination / "工作区状态.txt").write_bytes(tracked)
    save("冻结信息.json", {"提交": head, "开始": now(), "Python": sys.version, "配置": policy,
                      "规则SHA256": sha256(config.read_bytes()).hexdigest(),
                      "题包SHA256": {p.name: sha256(p.read_bytes()).hexdigest()
                                   for p in sorted(CASES.iterdir()) if p.is_file()}})
    sys.path.insert(0, str(ROOT))
    from app.local import make_server
    with make_server(db) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        def page(name, query=""):
            with urlopen(f"http://127.0.0.1:{server.server_port}/alerts" + query, timeout=30) as response:
                raw = response.read()
            observed = now()
            (destination / (name + ".html")).write_bytes(raw)
            return observed, raw.decode("utf-8")

        try:
            for index in range(1, 6):
                if index > 1:
                    sleep(61)
                label = f"B{index:02}"
                output = cli(label + "-导入.txt", "import", str(CASES / (label + ".json")))
                batch = re.search(r"批次 (\d+)", output).group(1)
                observed, html = page(label + "-列表")
                ids = sorted(set(re.findall(r"[?&]id=([0-9a-f]{64})", html.replace("&amp;", "&"))))
                save(label + "-观测.json", {"批次": batch, "页面响应完成": observed, "可见编号": ids})
                for key in ids:
                    page(label + "-" + key, "?id=" + key)
                cli(label + "-接入.json", "batch", batch)
                cli(label + "-提醒.json", "batch", batch, "--alerts")
                if index == 3:
                    for side in ("before", "after"):
                        page("B03-" + side, "?clock=received&batch=" + batch + "&side=" + side)
            for minute in ("09:11", "09:12", "09:30", "09:31", "10:05"):
                for clock in ("public", "received"):
                    page(clock + "-" + minute.replace(":", ""),
                         "?clock=" + clock + "&until=2026-09-09T" + minute)
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("用法：采集首轮.py 新建的输出目录")
    collect(Path(sys.argv[1]).resolve())
