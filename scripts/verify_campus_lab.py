"""Run the campus lab checks against the current Coach consoles without recording grades."""

import argparse
import datetime
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app


# Keep operational evidence, never entire device configurations or security profiles.
EVIDENCE = re.compile(
    r"^(?:\d+ packet\(s\)|[\d.]+% packet loss|Protocol\s+:|(?:New )?(?:Src|Dest)Addr\s+|"
    r"CIST RootPortId|0\s+GigabitEthernet|GigabitEthernet0/0/0\s+2000|RIP version\s+|Summary\s+:|"
    r"Country code\s+:|Security policy\s+:|Forward mode\s+:|Service VLAN ID\s+:|"
    r"(?:SSID|Security) profile\s+:|0\s+(?:00e0-fc40-0001|AP1)\s+|5489-9840-001[12]\s+|"
    r"\d+\s+192\.168\.40\.\d+\s+[\da-f-]+\s+DHCP\s+|[\d.]+/\d+\s+RIP\s+)"
)


def verify():
    lab = app.get_lab("campus-comprehensive")
    status = app.status(lab["id"])
    expected = {(d["name"], d["model"]) for d in lab["devices"]}
    if {(d["name"], d["model"]) for d in status["devices"]} != expected:
        raise SystemExit("请先在陪练中搭建园区网综合实验，并启动 eNSP 设备。")
    if status["up"] != status["total"]:
        raise SystemExit(f'目前仅 {status["up"]}/{status["total"]} 个控制台在线，请等待设备启动。')
    report = {"lab": lab["id"], "started": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
              "steps": [], "passed": 0, "total": 0}
    for step in lab["steps"]:
        result = app.run_checks(lab, step, record=False, source="autoplay")
        rows = result.get("results", [])
        if not rows:
            raise SystemExit(result.get("error") or "未收到设备检查结果")
        for row in rows:
            output = row.pop("output")
            row.pop("keep", None)
            if row["pass"]:
                row.pop("message", None)
            else:
                print(row["dev"], row["cmd"], row["message"], flush=True)
            evidence = [line.strip() for line in output.splitlines() if EVIDENCE.match(line.strip())]
            if evidence:
                row["evidence"] = evidence
        passed = sum(row["pass"] for row in rows)
        print(step["id"], step["title"], f"{passed}/{len(rows)}", flush=True)
        report["steps"].append({"id": step["id"], "title": step["title"], "ok": result["ok"], "results": rows})
        report["passed"] += passed
        report["total"] += len(rows)
    report["ok"] = report["passed"] == report["total"] > 0
    report["finished"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    report["at"] = int(time.time())
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "workspace" / "campus-comprehensive" / "last-checks.json")
    args = parser.parse_args()
    result = verify()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f'通过 {result["passed"]}/{result["total"]}', args.out, result["at"])
    sys.exit(0 if result["ok"] else 1)
