import contextlib
import json
import math
import os
import random
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import ai
import ailab
import doctor as doctor_mod
import local_config
import studio
import terminal_ws
from ensp_kit import MODELS, Vrp, build_topo, device_lock, layout
from learning import build_review_plan
from vrp_config import build_expected, compare_config, parse_config
from vrp_security import READ_ONLY_RE, clean_command, clean_plan, resource_path, safe_id

SESSION_TOKEN = secrets.token_urlsafe(32)
JSON_LOCK = threading.RLock()
LAB_LOCKS = {}
LAB_LOCKS_GUARD = threading.Lock()
# Bound concurrent local console status checks across all browser windows.
STATUS_WORKERS = ThreadPoolExecutor(max_workers=12, thread_name_prefix="coach-status")
INTERFACE_WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="coach-interfaces")


@contextlib.contextmanager
def lab_lock(lab_id):
    key = str(lab_id or "")
    with LAB_LOCKS_GUARD:
        lock = LAB_LOCKS.setdefault(key, threading.RLock())
    with lock:
        yield

LABS_DIR = os.path.join(BASE, "labs")
KB_DIR = os.path.join(BASE, "kb")
GEN_DIR = os.path.join(BASE, "workspace", "generated")
WORK_DIR = os.path.join(BASE, "workspace")
HIST_DIR = os.path.join(WORK_DIR, "hist")
WEB_DIR = os.path.join(BASE, "web")
os.makedirs(WORK_DIR, exist_ok=True)
os.makedirs(GEN_DIR, exist_ok=True)
os.makedirs(HIST_DIR, exist_ok=True)

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def training_modes(lab):
    if not isinstance(lab.get("training"), dict):
        return {}
    key = lab["id"]
    return {"practice": key, "timed": key + "-timed", "troubleshoot": key + "-troubleshoot"}


def training_lab(lab, mode):
    """Share one wiring diagram, with separate builds and records for each mode."""
    modes = training_modes(lab)
    spec = lab.pop("training")
    lab.update(id=modes[mode], modes=modes, mode=mode)
    if mode == "timed":
        lab.update(title=lab["title"] + " · 模拟考", minutes=spec["minutes"])
    elif mode == "troubleshoot":
        base, inject = {}, {}
        for step in lab["steps"]:
            for name, lines in step["apply"].items():
                if lines and lines[0] == "system-view":
                    base.setdefault(name, []).extend(lines)
        for task in spec["faults"]:
            for name, lines in task.pop("inject").items():
                inject.setdefault(name, []).extend(lines)
        lab.update(title=lab["title"] + " · 故障排查", minutes=45, steps=spec["faults"], verify_baseline=True,
                   base=base, inject=inject, symptom=spec["symptom"], intro=spec["symptom"],
                   subtitle="同时处理三起业务故障，并复核正常业务和专线隔离。")
        lab.pop("verified", None)
    return lab


def list_labs():
    out = []
    for folder, source in ((LABS_DIR, "classic"), (GEN_DIR, "ai")):
        if not os.path.isdir(folder):
            continue
        entries = []
        for fn in os.listdir(folder):
            if not fn.endswith(".json"):
                continue
            try:
                entries.append((os.path.getmtime(os.path.join(folder, fn)), fn))
            except OSError:
                continue
        entries.sort(key=lambda item: (-item[0] if source == "ai" else item[1]))
        for _, fn in entries:
            try:
                with open(os.path.join(folder, fn), encoding="utf-8") as f:
                    lab = json.load(f)
            except Exception:
                continue
            if not isinstance(lab, dict) or "id" not in lab or not isinstance(lab.get("steps"), list):
                continue
            try:
                safe_id(lab["id"])
            except (ValueError, TypeError):
                continue
            out.append({
                "id": lab["id"],
                "title": lab.get("title") or lab["id"],
                "subtitle": lab.get("subtitle", ""),
                "level": lab.get("level", "入门"),
                "minutes": lab.get("minutes", 20),
                "tags": lab.get("tags", []),
                "steps": len(lab["steps"]),
                "source": lab.get("source", source),
                "verified": bool(isinstance(lab.get("verified"), dict)
                                 and lab["verified"].get("ok")),
                "syllabus": lab.get("syllabus", []),
                "mode": lab.get("mode", ""),
                "modes": training_modes(lab) if folder == LABS_DIR else {},
                "variantTitle": lab.get("variant_title", ""),
                "sandbox": bool(lab.get("sandbox")),
            })
    return out


def _apply_variant(lab, variant):
    if not isinstance(variant, dict):
        return lab
    out = dict(lab)
    for key in ("symptom", "intro", "inject", "base", "steps"):
        if key in variant:
            out[key] = variant[key]
    out["variant_id"] = variant.get("id", "")
    out["variant_title"] = variant.get("title", "")
    return out


def get_lab(lab_id):
    try:
        lab_id = safe_id(lab_id)
        paths = [resource_path(folder, lab_id) for folder in (LABS_DIR, GEN_DIR)]
    except (ValueError, TypeError):
        return None
    parent, _, mode = lab_id.rpartition("-")
    if parent and mode in ("timed", "troubleshoot") and not any(os.path.isfile(p) for p in paths):
        paths = [resource_path(LABS_DIR, parent)]
        lab_id = parent
    else:
        mode = "practice"
    for p in paths:
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                lab = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
        try:
            if not isinstance(lab, dict) or not isinstance(lab.get("steps"), list):
                return None
            if lab.get("id") != lab_id:
                return None
            safe_id(lab["id"])
        except (ValueError, KeyError, TypeError):
            return None
        if os.path.dirname(p) == os.path.realpath(LABS_DIR) and training_modes(lab):
            return training_lab(lab, mode)
        if mode != "practice":
            return None
        variants = lab.get("variants")
        if isinstance(variants, list) and variants:
            state = read_json(state_path(lab["id"]), {})
            current = state.get("variant") if isinstance(state, dict) else None
            chosen = next((v for v in variants
                           if isinstance(v, dict) and v.get("id") == current), None)
            lab = _apply_variant(lab, chosen or variants[0])
        return lab
    return None


def public_lab(lab):
    d = {k: v for k, v in lab.items() if k not in ("base", "inject", "variants", "training")}
    devices, links, errors = studio.validate_topology(lab.get("devices"), lab.get("links", []))
    if errors:
        d["devices"] = [dict(device) for device in lab.get("devices", [])]
        d["links"] = lab.get("links", [])
        layout(d["devices"], d["links"])
    else:
        d["devices"], d["links"] = devices, links

    def focus_devices(step):
        if lab.get("mode") == "troubleshoot":
            return []
        names = set(step.get("apply") or {})
        names.update(c.get("dev") for c in step.get("check", []) if isinstance(c, dict))
        return [device["name"] for device in d["devices"] if device["name"] in names]

    hidden = {"apply", "hints", "check", "keep", "inject"}
    if lab.get("mode") == "timed":
        hidden.add("why")
    d["steps"] = [
        {k: v for k, v in s.items() if k not in hidden}
        | {"checks": len(s.get("check", [])) + len(s.get("keep", []) or []),
           "hintTotal": 0 if lab.get("mode") == "timed" else len(s.get("hints", []) or []),
           "focusDevices": focus_devices(s)}
        for s in lab["steps"]
    ]
    return d


def state_path(lab_id):
    return resource_path(WORK_DIR, lab_id, ".state.json")


def read_state(lab_id):
    st = read_json(state_path(lab_id), None)
    if not isinstance(st, dict):
        return None
    if not isinstance(st.get("ports"), dict):
        st["ports"] = {}
    devs = []
    for d in st.get("devices") or []:
        if not isinstance(d, dict) or not d.get("name"):
            continue
        d.setdefault("port", st["ports"].get(d["name"], 0) or 0)
        devs.append(d)
    st["devices"] = devs
    return st


def progress_path(lab_id):
    return resource_path(WORK_DIR, lab_id, ".progress.json")


def read_progress(lab_id):
    """读取并规整进度文件，避免手工编辑/旧版本文件拖垮接口。"""
    progress = read_json(progress_path(lab_id), {"done": [], "spent": {}})
    if not isinstance(progress, dict):
        progress = {}
    done = progress.get("done")
    if not isinstance(done, list):
        done = []
    progress["done"] = [item for item in done if isinstance(item, str)]
    spent = progress.get("spent")
    if not isinstance(spent, dict):
        spent = {}
    progress["spent"] = {
        sid: value for sid, value in spent.items()
        if isinstance(sid, str) and isinstance(value, dict)
    }
    return progress


GRADES = os.path.join(WORK_DIR, "grades.json")
EXAM = os.path.join(WORK_DIR, "exam.json")
PENALTY = {1: 0.05, 2: 0.12, 3: 0.22}


def bump(lab_id, sid, kind, level=0):
    # 读-改-写也必须在同一把锁里，否则同时点提示/答案时会互相覆盖。
    with JSON_LOCK:
        p = read_progress(lab_id)
        p["spent"].setdefault(sid, {})
        s = p["spent"][sid]
        if kind == "hint":
            try:
                previous = int(s.get("hint", 0))
            except (TypeError, ValueError):
                previous = 0
            s["hint"] = max(previous, level)
        else:
            s[kind] = True
        write_json(progress_path(lab_id), p)


def penalty_of(s):
    if s.get("apply"):
        return 1.0
    if s.get("answer"):
        return 0.45
    return PENALTY.get(s.get("hint", 0), 0)


def start_attempt(lab):
    if lab.get("mode") != "timed":
        return {"ok": False, "error": "请选择限时模拟考"}
    key = lab["id"]
    with lab_lock(key):
        st = read_state(key)
        if not st or not st.get("built_at"):
            return {"ok": False, "error": "请先搭建本次考试的拓扑"}
        progress = read_progress(key)
        attempt = progress.get("attempt") or {}
        if attempt.get("built_at") == st["built_at"]:
            return {"ok": True, "progress": progress}
        expected = {d["name"] for d in lab["devices"] if MODELS[d["model"]]["console"]}
        ports = {st["ports"].get(name) for name in expected}
        if not ports or len(ports) != len(expected) or not all(STATUS_WORKERS.map(probe, ports)):
            return {"ok": False, "error": "请启动 eNSP 设备，等所有控制台在线后再开始考试"}
        now = time.time()
        progress = {"done": [], "spent": {}, "attempt": {
            "started": now, "deadline": now + lab["minutes"] * 60,
            "built_at": st["built_at"], "results": {}}}
        write_json(progress_path(key), progress)
        return {"ok": True, "progress": progress}


def _attempt_error(attempt, st):
    if not attempt or attempt.get("built_at") != st.get("built_at"):
        return "请在模拟考页面点击「开始考试」"
    if attempt.get("grade"):
        return "本次考试已交卷，重新搭建可再考一次"
    if time.time() >= attempt["deadline"]:
        return "考试已到时，按截止前完成的检查计分"
    return ""


def _timed_check(lab, step, st):
    key = lab["id"]
    attempt = read_progress(key).get("attempt")
    issue = _attempt_error(attempt, st)
    if issue:
        return {"ok": False, "error": issue, "results": []}
    result = run_checks(lab, step, record=False, source="check")
    if result.get("error"):
        return result
    # A console command can finish after submission, timeout, or a fresh build.
    with lab_lock(key):
        progress = read_progress(key)
        current = progress.get("attempt")
        issue = _attempt_error(current, st)
        if issue or current["started"] != attempt["started"]:
            return {"ok": False, "error": issue or "考试场次已变更", "results": []}
        sid = step["id"]
        current["results"][sid] = {
            "ok": result["ok"], "at": time.time(),
            "fails": [f"{r['dev']} {r['cmd']}" for r in result["results"] if not r["pass"]]}
        progress["done"] = [s["id"] for s in lab["steps"]
                            if current["results"].get(s["id"], {}).get("ok")]
        write_json(progress_path(key), progress)
        return {**result, "progress": progress}


def grade(lab):
    if lab.get("mode") == "timed":
        with lab_lock(lab["id"]):
            return _grade(lab)
    return _grade(lab)


def _grade(lab):
    if lab.get("sandbox") or lab.get("mode") == "sandbox":
        return {"ok": False, "error": "沙箱实验不计分，请使用检查、终端或快照功能"}
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "还没搭环境，交不了卷"}
    prog = read_progress(lab["id"])
    timed = lab.get("mode") == "timed"
    if timed:
        attempt = prog.get("attempt") or {}
        if not st.get("built_at") or attempt.get("built_at") != st["built_at"]:
            return {"ok": False, "error": "请先开始本次模拟考"}
        if attempt.get("grade"):
            return attempt["grade"]
    elif not any(probe(d["port"], 0.3) for d in st.get("devices", []) if d.get("port")):
        return {"ok": False, "error": "一台设备都没起来，先在 eNSP 里启动设备再交卷"}
    steps = lab.get("steps") or []
    if not steps:
        return {"ok": False, "error": "这个实验没有步骤，交不了卷"}
    weighted = all(type(s.get("points")) is int and s["points"] > 0 for s in steps) and sum(
        s["points"] for s in steps) == 100
    rows = []
    total = 0.0
    for s in steps:
        per = s["points"] if weighted else 100.0 / len(steps)
        sp = prog.get("spent", {}).get(s["id"], {})
        if timed:
            saved = attempt["results"].get(s["id"])
            if saved and attempt["started"] <= saved["at"] < attempt["deadline"]:
                r, fails = saved, saved["fails"]
            else:
                r, fails = {"ok": False}, ["限时内未完成检查"]
        elif s.get("transient"):
            evidence = prog.get("observed", {})
            passed = bool(st.get("built_at") and isinstance(evidence, dict)
                          and evidence.get(s["id"]) == st["built_at"])
            r = {"ok": passed, "results": []}
            fails = [] if passed else ["需在本次搭建中按步骤完成并检查这个中间状态"]
        else:
            r = run_checks(lab, s, record=False, source="grade")
            fails = [f"{x['dev']} {x['cmd']}" for x in r.get("results", []) if not x["pass"]]
        if r.get("error"):
            return {"ok": False, "error": r["error"]}
        pen = penalty_of(sp)
        sc = round(per * (1 - pen), 1) if r["ok"] else 0.0
        total += per * (1 - pen) if r["ok"] else 0.0
        reason = ("AI 代做" if sp.get("apply") else
                  "看了答案" if sp.get("answer") else
                  f"提示用了 {sp.get('hint', 0)} 级" if sp.get("hint") else "")
        rows.append({
            "id": s["id"], "title": s["title"], "full": round(per, 1), "score": sc,
            "pass": r["ok"], "penalty": round(pen * 100), "penalty_reason": reason,
            "fails": fails,
        })
    total = round(total, 1)
    res = {"ok": True, "score": total, "full": 100, "rows": rows, "at": time.time(),
           "grade": "A" if total >= 90 else "B" if total >= 75 else "C" if total >= 60 else "D",
           "passed": total >= 60}
    with JSON_LOCK:
        if timed:
            res.update(timed=True, elapsed=round(min(res["at"], attempt["deadline"]) - attempt["started"]),
                       expired=res["at"] >= attempt["deadline"])
            attempt["grade"] = res
            write_json(progress_path(lab["id"]), prog)
        g = read_json(GRADES, {})
        if not isinstance(g, dict):
            g = {}
        g[lab["id"]] = {"score": total, "grade": res["grade"], "at": res["at"], "title": lab["title"]}
        write_json(GRADES, g)
    record_hist(lab["id"], [{"ts": res["at"], "type": "grade", "score": total, "title": lab["title"]}])
    return res


def exam_view():
    ex = read_json(EXAM, {"labs": []})
    grades = read_json(GRADES, {})
    items = []
    for lid in ex.get("labs", []):
        lab = get_lab(lid)
        if not lab:
            continue
        g = grades.get(lid)
        items.append({"id": lid, "title": lab["title"], "level": lab.get("level", ""),
                      "score": g["score"] if g else None, "grade": g["grade"] if g else None})
    got = [i for i in items if i["score"] is not None]
    return {"ok": True, "items": items, "count": len(items), "done": len(got),
            "score": round(sum(i["score"] for i in got), 1), "full": len(items) * 100}


def read_json(p, default):
    if not os.path.exists(p):
        return default
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(p, obj):
    tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
    with JSON_LOCK:
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def audit_commands(lab_id, device, commands, source, ok=True):
    path = os.path.join(WORK_DIR, "audit.jsonl")
    row = {"ts": time.time(), "lab": lab_id, "device": device,
           "source": source, "ok": bool(ok), "commands": list(commands)}
    line = json.dumps(row, ensure_ascii=False) + "\n"
    with JSON_LOCK:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)


def _is_ensp_hwnd(hwnd):
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                             wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = k.OpenProcess(0x1000, False, pid.value)
    if not h:
        return False
    try:
        n = wintypes.DWORD(512)
        b = ctypes.create_unicode_buffer(512)
        return bool(k.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(n))) and \
            b.value.lower().endswith("ensp_client.exe")
    finally:
        k.CloseHandle(h)


def _root_at(pt):
    import ctypes
    u = ctypes.windll.user32
    h = u.WindowFromPoint(pt)
    if not h:
        return 0
    root = u.GetAncestor(h, 2)
    return root or h


def _visible_ensp_window():
    import ctypes
    u = ctypes.windll.user32
    w = _ensp_hwnd()
    if w and u.IsWindowVisible(w[0]) and not u.IsIconic(w[0]):
        return w
    return None


def _ensure_maximized(timeout=20):
    import ctypes
    u = ctypes.windll.user32
    scr_w = u.GetSystemMetrics(0)
    end = time.time() + timeout
    while time.time() < end:
        w = _ensp_hwnd()
        if w:
            hwnd, left, top, ww, hh = w
            if ww < scr_w - 200:
                u.ShowWindow(hwnd, 3)
                time.sleep(0.6)
                w2 = _ensp_hwnd()
                return w2 or w
            return w
        time.sleep(0.5)
    return None


CMD_BAD = re.compile(r"Error:|Unrecognized command|Incomplete command|Wrong parameter|Too many parameters")

def _bad_lines(line, out):
    return [f"{line} → {ln.strip()}" for ln in str(out).splitlines() if CMD_BAD.search(ln)]


CONFIG_CONFIRM_RE = re.compile(r"(?:\[Y/N\]|\(Y/N\))\s*:?\s*$", re.I)
WLAN_CONFIRM_COMMAND_RE = re.compile(
    r"(?:ap-group|regulatory-domain-profile)\s+[A-Za-z0-9_-]{1,32}|country-code\s+[A-Za-z]{2}", re.I)


def _config_command(client, line, timeout=30):
    output = client.cmd(line, timeout)
    if CONFIG_CONFIRM_RE.search(str(output)):
        # These WLAN changes may reset the lab AP. Only acknowledge their known prompts.
        if not WLAN_CONFIRM_COMMAND_RE.fullmatch(line):
            client.cmd("n", timeout)
            raise RuntimeError(f"{line} 需要在设备终端确认，请手动执行后继续")
        output += client.cmd("y", timeout)
        if CONFIG_CONFIRM_RE.search(str(output)):
            client.cmd("n", timeout)
            raise RuntimeError(f"{line} 仍有未处理的设备确认提示")
    return output


def _push_cmds(port, cmds):
    with device_lock(port):
        c = Vrp("127.0.0.1", port, timeout=25)
        try:
            c.open()
            c.cmd("return", 6)
            c.cmd("screen-length 0 temporary", 6)
            bad = []
            for line in cmds:
                bad.extend(_bad_lines(str(line).strip(), _config_command(c, str(line).strip(), 20)))
            return bad
        finally:
            c.close()


def inject_lab(lab):
    # 故障注入是一次性状态迁移；检查、启动和手动注入可能并发到达，
    # 必须避免两个请求同时下发两遍注入命令。
    with lab_lock(lab["id"]):
        return _inject_lab(lab)


def _inject_lab(lab):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "还没搭环境"}
    try:
        base = clean_plan(lab.get("base") or {})
        inject = clean_plan(lab.get("inject") or {})
    except ValueError as e:
        return {"ok": False, "error": "实验命令未通过安全检查：" + str(e)}
    if not base and not inject:
        return {"ok": True, "skipped": True}
    if st.get("injected"):
        return {"ok": True, "already": True}
    rep = []
    if base and not st.get("based"):
        def configure_base(item):
            dev, cmds = item
            port = st["ports"].get(dev)
            if not port or not probe(port, 0.3):
                return {"dev": dev, "ok": False, "error": "设备没起来", "phase": "base"}
            try:
                if lab.get("verify_baseline") and not prompt_ready(port, 120):
                    raise RuntimeError("控制台尚未就绪")
                bad = _push_cmds(port, cmds)
                audit_commands(lab["id"], dev, cmds, "base", not bad)
                return {"dev": dev, "ok": not bad, "phase": "base", "error": "、".join(bad)}
            except Exception as e:
                return {"dev": dev, "ok": False, "error": str(e), "phase": "base"}

        if lab.get("verify_baseline"):
            # Each router keeps its own command order. No fault starts until all are ready.
            with ThreadPoolExecutor(max_workers=4) as pool:
                rep.extend(pool.map(configure_base, base.items()))
        else:
            rep.extend(map(configure_base, base.items()))
        if not all(r["ok"] for r in rep):
            return {"ok": False, "error": "基础配置没下发成功，先看 report", "report": rep}
        st["based"] = True
        write_json(state_path(lab["id"]), st)
        time.sleep(1)
    if lab.get("verify_baseline") and not st.get("baseline_ok"):
        # Check the control plane before the end-to-end tests on a fresh build.
        final = lab["steps"][-1]
        checks = sorted(final["keep"], key=lambda c: 0 if "ldp session" in c["cmd"] else
                        1 if "vpnv4 all peer" in c["cmd"] else 2)
        checks = [dict(c, attempts=6, retry_wait=12) if "ldp session" in c["cmd"] else c for c in checks]
        baseline = run_checks(lab, {"check": checks + final["check"]}, record=False, source="baseline")
        if not baseline["ok"]:
            return {"ok": False, "error": "基础网络尚未全部连通，等待协议收敛后重试布置",
                    "report": baseline["results"]}
        st["baseline_ok"] = True
        write_json(state_path(lab["id"]), st)
    for dev, cmds in inject.items():
        port = st["ports"].get(dev)
        if not port or not probe(port, 0.3):
            rep.append({"dev": dev, "ok": False, "error": "设备没起来", "phase": "inject"})
            continue
        try:
            bad = _push_cmds(port, cmds)
            audit_commands(lab["id"], dev, cmds, "inject", not bad)
            rep.append({"dev": dev, "ok": not bad, "phase": "inject",
                        "error": "；".join(bad)})
        except Exception as e:
            rep.append({"dev": dev, "ok": False, "error": str(e), "phase": "inject"})
    ok = all(r["ok"] for r in rep)
    if ok:
        st["injected"] = True
        write_json(state_path(lab["id"]), st)
    else:
        bad_dev = "、".join(r["dev"] for r in rep if not r["ok"])
        return {"ok": False, "error": f"故障注入失败（{bad_dev}），命令被设备拒了", "report": rep}
    return {"ok": True, "report": rep}


def sibling_ports(lab):
    return {port for lid in lab.get("modes", {}).values() if lid != lab["id"]
            for port in (read_state(lid) or {}).get("ports", {}).values() if port}


def build(lab):
    variants = [v for v in lab.get("variants") or [] if isinstance(v, dict)]
    variant_changed = False
    if variants:
        old_state = read_json(state_path(lab["id"]), {})
        previous = old_state.get("variant") if isinstance(old_state, dict) else None
        choices = [v for v in variants if v.get("id") != previous] or variants
        lab = _apply_variant(lab, random.choice(choices))
        variant_changed = lab.get("variant_id", "") != (previous or "")
    # Validate the actual variant and resolve any unspecified interfaces before
    # touching the previous project or its console/grade state.
    devices, links, errors = studio.validate_topology(lab.get("devices"), lab.get("links", []))
    if errors:
        raise ValueError("接线检查未通过。" + "；".join(errors))
    lab = dict(lab, devices=devices, links=links)
    # 上一次没退干净的设备还占着 2000+ 的 console 口时，从最大的那个端口后面开始分配，避免端口打架
    busy = [p for p in range(2000, 2101) if probe(p, 0.03)]
    base_port = (max(busy) + 1) if busy else 2000
    # Inactive projects can be reopened. Do not reuse a sibling mode's consoles.
    if lab.get("modes"):
        taken = sibling_ports(lab)
        count = sum(bool(MODELS[d["model"]]["console"]) for d in devices)
        while taken.intersection(range(base_port, base_port + count)):
            base_port += 1
    xml, devices = build_topo(lab, base_port)
    path = resource_path(WORK_DIR, lab["id"], ".topo")
    with open(path, "w", encoding="gb18030", newline="\r\n") as f:
        f.write(xml)
    ports = {d["name"]: d["com_port"] for d in devices}
    st = {
        "lab": lab["id"],
        "topo": path,
        "built_at": time.time(),
        "devices": [{"name": d["name"], "model": d["model"], "port": d["com_port"]} for d in devices],
        "ports": ports,
        "busy_ports": busy,
        "variant": lab.get("variant_id", ""),
        "variant_title": lab.get("variant_title", ""),
    }
    write_json(state_path(lab["id"]), st)
    if lab.get("mode") == "timed" or lab.get("verify_baseline"):
        write_json(progress_path(lab["id"]), {"done": [], "spent": {}})
    transient = {s["id"] for s in lab.get("steps", []) if s.get("transient")}
    if transient and not variant_changed:
        with JSON_LOCK:
            prog = read_progress(lab["id"])
            prog["done"] = [sid for sid in prog["done"] if sid not in transient]
            prog.pop("observed", None)
            write_json(progress_path(lab["id"]), prog)
    if variant_changed:
        # 变体可能拥有同样的步骤 ID，但目标状态已经不同，旧进度和成绩不能沿用。
        with JSON_LOCK:
            write_json(progress_path(lab["id"]), {
                "done": [], "spent": {}, "variant": lab.get("variant_id", "")
            })
            grades = read_json(GRADES, {})
            if isinstance(grades, dict) and lab["id"] in grades:
                grades.pop(lab["id"], None)
                write_json(GRADES, grades)
    opened = False
    if not os.environ.get("ENSP_LAB_NO_OPEN"):
        # An idle eNSP window can still contain an unsaved project. Let the
        # native client handle switching projects and any save prompt.
        try:
            install = doctor_mod.find_ensp()
            if install:
                os.startfile(os.path.join(install, "eNSP_Client.exe"), arguments=f'"{path}"')
            else:
                os.startfile(path)
            opened = True
        except Exception:
            pass
    return st, opened


def probe(port, timeout=0.5):
    if not port:
        return False
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except (OSError, TypeError, ValueError, OverflowError):
        return False
    finally:
        s.close()


def status(lab_id):
    try:
        st = read_state(lab_id)
    except ValueError:
        return {"built": False, "devices": []}
    if not st or not isinstance(st.get("devices"), list):
        return {"built": False, "devices": []}
    # Only check consoles assigned to this lab. A PC or an unbuilt device
    # doesn't have a console and must not count as offline.
    devs = [dict(d, port=d["port"] if type(d.get("port")) is int and 0 < d["port"] <= 65535 else 0)
            for d in st["devices"]]
    ports = list(dict.fromkeys(d["port"] for d in devs if d["port"]))
    ready = dict(zip(ports, STATUS_WORKERS.map(probe, ports)))
    for device in devs:
        device["up"] = ready.get(device["port"], False)
    up = sum(1 for d in devs if d["up"])
    return {"built": True, "built_at": st.get("built_at"), "injected": bool(st.get("injected")),
            "topo": st.get("topo", ""), "devices": devs, "up": up,
            "total": sum(1 for d in devs if d.get("port"))}


def console(port, cmds, ready_timeout=25, command_timeout=30):
    with device_lock(port):
        c = Vrp("127.0.0.1", port, timeout=ready_timeout)
        try:
            c.open()
            c.cmd("screen-length 0 temporary", 6)
            outs = []
            for cmd in cmds:
                outs.append((cmd, c.cmd(cmd, command_timeout)))
            return outs
        finally:
            c.close()


def interface_status(lab, device, *, with_stp=False, expected_state=None):
    """Take one read-only sample of this lab device's wired interfaces."""
    target = next((d for d in lab["devices"] if d["name"] == device), None)
    if not target or not MODELS.get(target["model"], {}).get("console"):
        return {"ok": False, "error": "请选择当前拓扑中有控制台的设备"}
    state = read_state(lab["id"]) or {}
    port = state.get("ports", {}).get(device)
    if type(port) is not int or not 0 < port <= 65535:
        return {"ok": False, "error": "没有可用的控制台映射，请先搭建实验"}
    commands = ["display interface brief"]
    switch = target["model"] in ("S3700", "S5700")
    if with_stp and switch:
        commands.append("display stp brief")
    try:
        with device_lock(port):
            if terminal_ws.is_active(port):
                return {"ok": False, "busy": True, "error": "终端正在使用该设备，已跳过采集"}
            if expected_state is not None:
                current = read_state(lab["id"]) or {}
                if (current.get("built_at") != expected_state.get("built_at")
                        or current.get("ports", {}).get(device) != expected_state.get("ports", {}).get(device)
                        or current.get("ports", {}).get(device) != port):
                    return {"ok": False, "error": "控制台映射已改变，请刷新"}
            output = console(port, commands, ready_timeout=10, command_timeout=15)
    except Exception as exc:
        return {"ok": False, "error": f"{device} 读取接口失败，{exc}"}
    ports = studio.interface_sample(target["model"], output[0][1]) if output else {}
    if not ports:
        return {"ok": False, "error": "未读到以太网接口，请在终端核实 display interface brief 的回显"}
    if len(output) > 1:
        for name, row in studio.spanning_tree_sample(target["model"], output[1][1]).items():
            if name in ports:
                ports[name].update(row)
    return {"ok": True, "at": time.time(), "device": device, "ports": ports}


def sample_interfaces(lab, devices):
    """Read only the requested devices from one immutable lab mapping."""
    if not isinstance(devices, list) or not 1 <= len(devices) <= studio.MAX_DEVICES:
        return {"ok": False, "error": "请选择要采集的设备"}
    allowed = {d["name"] for d in lab["devices"] if MODELS.get(d["model"], {}).get("console")}
    if any(not isinstance(name, str) or name not in allowed for name in devices):
        return {"ok": False, "error": "采集范围中包含无控制台或不属于当前实验的设备"}
    state = read_state(lab["id"])
    if not state:
        return {"ok": False, "error": "请先搭建实验"}
    names = list(dict.fromkeys(devices))

    def collect(name):
        return interface_status(lab, name, with_stp=True, expected_state=state)

    results = dict(zip(names, INTERFACE_WORKERS.map(collect, names)))
    current = read_state(lab["id"]) or {}
    if current.get("built_at") != state.get("built_at") or current.get("ports") != state.get("ports"):
        return {"ok": False, "error": "采集期间工程已变更，请刷新后重新采集"}
    return {"ok": True, "built_at": state.get("built_at"), "samples": results}


def hist_path(lab_id):
    return resource_path(HIST_DIR, lab_id)


def record_hist(lab_id, entries):
    if not entries:
        return False
    try:
        os.makedirs(HIST_DIR, exist_ok=True)
        # 读-改-写必须保持在同一把锁里，否则并发检查会互相覆盖历史。
        with JSON_LOCK:
            d = read_json(hist_path(lab_id), [])
            if not isinstance(d, list):
                d = []
            d.extend(entries)
            write_json(hist_path(lab_id), d[-400:])
        return True
    except Exception as e:
        print(f"[hist] 写历史失败 {lab_id}: {e}", file=sys.stderr)
        return False


def check_retry_policy(check):
    command = str(check.get("cmd", "")).lower().strip()
    is_peer = any(token in command for token in ("ospf peer", "bgp peer", "bgp vpnv4 all peer",
                                                 "mpls ldp session", "bfd session", "display vrrp"))
    is_reachability = command.startswith(("ping ", "tracert "))
    default_attempts = 4 if is_peer else 3 if is_reachability else 1
    try:
        attempts = int(check.get("attempts", default_attempts))
    except (TypeError, ValueError, OverflowError):
        attempts = default_attempts
    attempts = max(1, min(attempts, 6))
    try:
        wait = float(check.get("retry_wait", 5 if is_peer else 3))
    except (TypeError, ValueError):
        wait = 3.0
    if not math.isfinite(wait):
        wait = 5.0 if is_peer else 3.0
    wait = max(0.0, min(wait, 15.0))
    return attempts, wait


def _expected_in_output(output, expected):
    """匹配检查回显，避免 0.00% 命中 100.00% 这类数字子串。"""
    expected = str(expected)
    if not expected:
        return False
    # VRP 的表格用空格对齐列，列宽会随型号和本行内容变化。
    pattern = r"[ \t]+".join(re.escape(part) for part in re.split(r"[ \t]+", expected))
    if expected[0].isdigit():
        pattern = r"(?<![0-9.])" + pattern
    if expected[-1].isdigit():
        pattern += r"(?![0-9.])"
    return re.search(pattern, str(output)) is not None


def _check_expectations(cmd, output, check):
    # 管道过滤词也会出现在命令回显里，不能用它证明存在匹配的数据行。
    lines = output.splitlines()
    if lines and re.sub(r"^(?:<[^>]+>|\[[^\]]+\])", "", lines[0].strip()).strip() == cmd:
        lines.pop(0)
    body = "\n".join(lines)
    # An absence is evidence only after the positive checks identify a valid table.
    if check.get("absent"):
        if not check.get("expect") or CMD_BAD.search(body):
            return False, "未读到有效的检查结果"
        unexpected = [str(x) for x in check["absent"] if _expected_in_output(body, x)]
        if unexpected:
            return False, "不应出现：" + " / ".join(unexpected)
    if "expect_any" in check:
        choices = check["expect_any"]
        if any(_expected_in_output(body, x) for x in choices):
            return True, ""
        return False, "期望出现其中之一：" + " / ".join(map(str, choices))

    exp = check["expect"] if isinstance(check["expect"], list) else [check["expect"]]
    records = [body]
    if cmd.lower() == "display nat session all" and len(exp) > 1:
        # 源、目的和转换后地址须来自同一条会话。
        records = re.split(r"(?im)(?=^[ \t]*Protocol[ \t]*:)", body)
    elif check.get("same_line") or (cmd.lower() == "display vrrp brief" and len(exp) > 1):
        records = body.splitlines() or [""]
    missing = min(([x for x in exp if not _expected_in_output(row, x)] for row in records), key=len)
    if not exp or missing:
        if check.get("same_line"):
            return False, "同一行应包含：" + " / ".join(map(str, exp))
        return False, "期望包含：" + " / ".join(map(str, missing))
    return True, ""


def run_checks(lab, step, record=True, source="check"):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "环境还没搭，先点「一键搭建」"}
    if record and lab.get("mode") == "timed":
        return _timed_check(lab, step, st)
    if source != "baseline" and lab.get("mode") == "troubleshoot" and lab.get("inject") and not st.get("injected"):
        injected = inject_lab(lab)
        if not injected.get("ok"):
            return {"ok": False, "error": injected.get("error", "故障注入失败"),
                    "results": [], "injection": injected}
        st = read_state(lab["id"]) or st
    results = []
    cks = list(step.get("check", [])) + [dict(x, keep=True) for x in step.get("keep", [])]
    for ck in cks:
        port = st["ports"].get(ck["dev"])
        item = {"dev": ck["dev"], "cmd": ck["cmd"], "pass": False, "output": "",
                "keep": bool(ck.get("keep"))}
        try:
            cmd = clean_command(ck["cmd"], read_only=True)
        except ValueError as e:
            item["message"] = "检查命令未通过安全检查：" + str(e)
            results.append(item)
            continue
        if not port:
            item["message"] = f"{ck['dev']} 没有命令行口，只能在 eNSP 界面里操作"
            results.append(item)
            continue
        if not probe(port):
            item["message"] = f"{ck['dev']} 还没启动或 console 没起来"
            results.append(item)
            continue
        attempts, retry_wait = check_retry_policy(ck)
        for attempt in range(1, attempts + 1):
            try:
                _, out = console(port, [cmd], ck.get("timeout", 25),
                                 command_timeout=ck.get("timeout", 30))[0]
            except Exception as e:
                item["message"] = f"连接 {ck['dev']} 失败：{e}"
                if attempt < attempts:
                    time.sleep(retry_wait)
                    continue
                item["attempts"] = attempt
                results.append(item)
                break
            item["output"] = out.strip()
            item["pass"], item["message"] = _check_expectations(cmd, item["output"], ck)
            if item["pass"] or attempt >= attempts:
                item["attempts"] = attempt
                results.append(item)
                break
            time.sleep(retry_wait)
    ok = bool(results) and all(r["pass"] for r in results)
    for r in results:
        if r.get("keep") and not r["pass"]:
            r["message"] = "原有业务被破坏了：" + (r.get("message") or r["cmd"])
    if source in ("check", "grade", "quiz"):
        ent = []
        ts = time.time()
        for r in results:
            if not r["pass"]:
                ent.append({"ts": ts, "type": "check", "step": step.get("id", ""),
                            "title": step.get("title", ""), "dev": r["dev"], "cmd": r["cmd"],
                            "out": (r.get("output") or r.get("message") or "")[-260:], "src": source})
        if ent:
            record_hist(lab["id"], ent)
    if ok and record:
        with JSON_LOCK:
            prog = read_progress(lab["id"])
            if step["id"] not in prog["done"]:
                prog["done"].append(step["id"])
            if step.get("transient") and st.get("built_at") and source == "check":
                if not isinstance(prog.get("observed"), dict):
                    prog["observed"] = {}
                prog["observed"][step["id"]] = st["built_at"]
            write_json(progress_path(lab["id"]), prog)
    return {"ok": ok, "results": results}


def apply_step(lab, step):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "环境还没搭"}
    try:
        plan = clean_plan(step.get("apply") or {})
    except ValueError as e:
        return {"ok": False, "error": "配置未通过安全检查：" + str(e), "report": []}
    if not any(commands for commands in plan.values()):
        return {"ok": False, "error": "这一步没有可执行的配置", "report": []}
    report = []
    for dev, cmds in plan.items():
        port = st["ports"].get(dev)
        if not port or not probe(port):
            report.append({"dev": dev, "ok": False, "message": "设备没起来"})
            continue
        try:
            with device_lock(port):
                c = Vrp("127.0.0.1", port, timeout=25)
                try:
                    c.open()
                    c.cmd("return", 6)
                    c.cmd("screen-length 0 temporary", 6)
                    bad = []
                    for line in cmds:
                        bad.extend(_bad_lines(line, _config_command(c, line, 30)))
                finally:
                    c.close()
            audit_commands(lab["id"], dev, cmds, "apply", not bad)
            report.append({"dev": dev, "ok": not bad, "message": "" if not bad else "；".join(bad)})
        except Exception as e:
            report.append({"dev": dev, "ok": False, "message": str(e)})
    return {"ok": all(r["ok"] for r in report), "report": report}


def ai_apply(lab, step):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "环境还没搭"}
    plan = step.get("apply", {})
    if not plan or not any(commands for commands in plan.values()):
        return {"ok": False, "error": "这一步没有可执行的配置"}
    if all(READ_ONLY_RE.match(str(cmd).strip()) for cmds in plan.values() for cmd in cmds):
        return {**apply_step(lab, step), "ai": False, "read_only": True}
    cfg = ai.load_config()
    if not ai.ready() or not cfg.get("cloud_enabled", True) or cfg.get("privacy") == "strict":
        r = apply_step(lab, step)
        r["ai"] = False
        if cfg.get("privacy") == "strict":
            r["note"] = "严格脱敏模式下不执行模型生成的地址类命令，已按标准配置刷入"
        elif not cfg.get("cloud_enabled", True):
            r["note"] = "本地规则模式不调用云端 AI，已按标准配置刷入"
        return r

    diff = diff_step(lab, step)
    snap = {}
    for dev in plan:
        port = st["ports"].get(dev)
        if port and probe(port, 0.3):
            try:
                _, text = console(port, ["display current-configuration"], 20)[0]
                snap[dev] = text[:3500]
            except Exception:
                pass

    prompt = f"""你是华为 VRP 设备的配置执行器。目标：让每台设备达到这一步要求的状态。

【这一步的标准配置】
{json.dumps(plan, ensure_ascii=False, indent=1)}

【程序比对出的差异（辅助参考，以真实配置为准）】
{json.dumps([{k: v for k, v in r.items() if k in ("dev", "missing", "extra")} for r in diff.get("reports", []) if r.get("ok")], ensure_ascii=False, indent=1)}

【设备当前真实配置】
""" + "\n\n".join(f"--- {k} ---\n{v}" for k, v in snap.items()) + """

请输出 JSON：{"设备名": ["命令1", "命令2", ...]}
要求：
- 是把设备从当前状态推进到目标的最小命令序列，包含 system-view / quit 这类视图切换。
- 设备已经满足的配置不要再发一遍。
- 只允许配置类命令，禁止擦除配置、重启设备。
- 只输出 JSON，不要解释。"""

    r = ai.chat([{"role": "user", "content": prompt}],
                system="你是华为 VRP 配置执行器，只输出 JSON。", json_mode=True,
                temperature=0.2, timeout=180, max_tokens=4096)
    ai_plan = None
    if r.get("ok") and (r.get("content") or "").strip():
        try:
            txt = r["content"].strip()
            i, j = txt.find("{"), txt.rfind("}")
            cand = json.loads(txt[i:j + 1], strict=False)
            if isinstance(cand, dict) and cand:
                ai_plan = {d: [str(x) for x in v] for d, v in cand.items()
                           if isinstance(v, list) and d in plan and len(v) < 80}
        except Exception:
            ai_plan = None
    blocked = []
    if ai_plan:
        safe = {}
        for dev, cmds in ai_plan.items():
            keep = []
            for c in cmds:
                try:
                    keep.append(clean_command(c))
                except ValueError:
                    blocked.append(f"{dev}: {c}")
            if keep:
                safe[dev] = keep
        ai_plan = safe or None
    if not ai_plan:
        r2 = apply_step(lab, step)
        r2["ai"] = False
        r2["note"] = "AI 没给出可用方案，已按标准配置执行"
        if blocked:
            r2["blocked"] = blocked
        return r2

    report = []
    for dev, cmds in ai_plan.items():
        port = st["ports"].get(dev)
        if not port or not probe(port, 0.3):
            report.append({"dev": dev, "ok": False, "message": "设备没起来", "cmds": cmds})
            continue
        try:
            with device_lock(port):
                c = Vrp("127.0.0.1", port, timeout=25)
                try:
                    c.open()
                    c.cmd("return", 6)
                    c.cmd("screen-length 0 temporary", 6)
                    bad = []
                    for line in cmds:
                        bad.extend(_bad_lines(line, _config_command(c, line, 30)))
                finally:
                    c.close()
            audit_commands(lab["id"], dev, cmds, "ai", not bad)
            report.append({"dev": dev, "ok": not bad, "message": "" if not bad else "；".join(bad),
                           "cmds": cmds})
        except Exception as e:
            report.append({"dev": dev, "ok": False, "message": str(e), "cmds": cmds})

    time.sleep(1)
    d2 = diff_step(lab, step)
    diff_reports = d2.get("reports") or []
    complete = (
        bool(report) and all(r["ok"] for r in report) and
        bool(d2.get("ok")) and bool(diff_reports) and
        all(r.get("ok") and not r.get("missing") for r in diff_reports)
    )
    return {"ok": complete, "ai": True, "report": report, "diff": d2,
            "plan": ai_plan, "blocked": blocked}


JOBS = {}
JOBS_LOCK = threading.Lock()


def prompt_ready(port, timeout=90):
    from ensp_kit import PROMPT
    end = time.time() + timeout
    while time.time() < end:
        if probe(port):
            try:
                with device_lock(port):
                    c = Vrp("127.0.0.1", port, timeout=8)
                    try:
                        text = c.open()
                    finally:
                        c.close()
                if PROMPT.search((text or "").strip()[-120:]):
                    return True
            except Exception:
                pass
        time.sleep(3)
    return False


def autoplay(lab_id):
    job = JOBS[lab_id]
    lab = get_lab(lab_id)
    try:
        st, opened = build(lab)
        lab = get_lab(lab_id) or lab
        ports = [d for d in st["devices"] if d["port"]]
        job["stage"] = "wait"
        job["total"] = len(ports)
        job["log"].append("拓扑已生成" + ("，eNSP 已打开，去点「启动」" if opened else f"，手动打开 {st['topo']}"))

        end = time.time() + 240
        while time.time() < end:
            job["ready"] = sum(1 for d in ports if probe(d["port"]))
            if job["ready"] == job["total"]:
                break
            time.sleep(3)
        if job["ready"] < job["total"]:
            job["state"] = "failed"
            job["error"] = f"等了 4 分钟，只有 {job['ready']}/{job['total']} 台设备起来"
            return

        job["log"].append("设备都起来了，等命令行就绪")
        for d in ports:
            if not prompt_ready(d["port"], 90):
                job["state"] = "failed"
                job["error"] = f"{d['name']} 的 console 一直没出提示符"
                return

        job["stage"] = "run"
        for i, step in enumerate(lab["steps"]):
            job["log"].append(f"第 {i+1} 步 · {step['title']}")
            ap = apply_step(lab, step)
            bad = [r for r in ap.get("report", []) if not r["ok"]]
            if bad:
                job["log"].append("  配置下发报错：" + "；".join(b["dev"] + " " + b["message"] for b in bad))
            time.sleep(1.5)
            r = run_checks(lab, step, record=False, source="autoplay")
            fails = [x for x in r["results"] if not x["pass"]]
            job["results"].append({"step": step["id"], "title": step["title"], "ok": r["ok"],
                                   "detail": [{"cmd": x["cmd"], "dev": x["dev"], "message": x["message"]} for x in fails]})
            if r["ok"]:
                job["log"].append("  通过")
            else:
                job["log"].append("  没过：" + "；".join(f"{x['dev']} {x['cmd']}" for x in fails))
                job["state"] = "failed"
                job["error"] = f"第 {i+1} 步「{step['title']}」的检查点没过"
                return

        verified = {"at": time.time(), "ok": True}
        for folder in (LABS_DIR, GEN_DIR):
            p = os.path.join(folder, lab["id"] + ".json")
            if os.path.exists(p):
                # Keep the source definition, including the other training modes.
                original = read_json(p, None)
                if isinstance(original, dict):
                    write_json(p, dict(original, verified=verified))
                break
        job["state"] = "done"
        job["log"].append("全部通过，这个实验可以发给别人做了")
    except Exception as e:
        job["state"] = "failed"
        job["error"] = f"试跑中断：{e}"


def start_autoplay(lab_id):
    lab = get_lab(lab_id)
    if lab and lab.get("mode") in ("timed", "troubleshoot"):
        return {"ok": False, "state": "failed", "error": "请在分步练习模式下试跑"}
    if not lab:
        return {"state": "failed", "stage": "build", "log": [], "results": [],
                "ready": 0, "total": 0, "error": "没有这个实验"}
    with JOBS_LOCK:
        if JOBS.get(lab_id, {}).get("state") in ("running", "wait"):
            return JOBS[lab_id]
        JOBS[lab_id] = {"state": "running", "stage": "build", "log": [], "results": [],
                        "ready": 0, "total": 0, "error": ""}
        job = JOBS[lab_id]
    threading.Thread(target=autoplay, args=(lab_id,), daemon=True).start()
    return job


def discover_ports(lab):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "还没搭环境"}
    found = []
    taken = sibling_ports(lab)
    for port in range(2000, 2100):
        if port in taken or not probe(port, 0.08):
            continue
        name = ""
        try:
            with device_lock(port):
                c = Vrp("127.0.0.1", port, timeout=5)
                try:
                    c.open()
                    c.cmd("screen-length 0 temporary", 4)
                    out = c.cmd("display current-configuration | include sysname", 8)
                finally:
                    c.close()
            m = re.search(r"sysname\s+(\S+)", out)
            if m:
                name = m.group(1).strip()
        except Exception:
            pass
        found.append({"port": port, "name": name})

    console_names = [d["name"] for d in st["devices"] if d["port"]]
    changed = []
    for item in found:
        if item["name"] in console_names:
            old = st["ports"].get(item["name"])
            if old != item["port"]:
                st["ports"][item["name"]] = item["port"]
                changed.append(f"{item['name']} {old}→{item['port']}")
            else:
                changed.append(f"{item['name']} 没变({item['port']})")
    if changed:
        for d in st["devices"]:
            d["port"] = st["ports"].get(d["name"], d["port"])
        write_json(state_path(lab["id"]), st)
    return {"ok": True, "found": found, "changed": changed, "ports": st["ports"]}


def save_all(lab):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "还没搭环境"}
    report, skipped = [], []
    models = {d["name"]: d["model"] for d in st.get("devices", [])}
    for name, port in st["ports"].items():
        if models.get(name) == "AP6050":
            skipped.append({"dev": name, "message": "Fit AP 的业务配置由 AC 保存"})
            continue
        if not port:
            skipped.append({"dev": name, "message": "没有命令行口（PC 这类设备不需要保存）"})
            continue
        if not probe(port):
            report.append({"dev": name, "ok": False, "message": "设备没起来"})
            continue
        try:
            with device_lock(port):
                c = Vrp("127.0.0.1", port, timeout=20)
                try:
                    c.open()
                    c.cmd("return", 6)
                    out = c.cmd("save", 15)
                    if re.search(r"\(y/n\)|\[Y/N\]", out, re.I):
                        out += c.cmd("y", 25)
                    if re.search(r"file name|文件名|\[vrpcfg", out, re.I):
                        out += c.cmd("", 25)
                finally:
                    c.close()
            good = bool(re.search(r"successfully|成功|had been saved", out, re.I))
            report.append({"dev": name, "ok": good, "message": "" if good else out.strip()[-120:]})
        except Exception as e:
            report.append({"dev": name, "ok": False, "message": str(e)})
    return {"ok": all(r["ok"] for r in report), "report": report, "skipped": skipped}


def mermaid(lab):
    ids = {}
    lines = ["flowchart LR"]
    for i, d in enumerate(lab["devices"]):
        key = "n%d" % i
        ids[d["name"]] = key
        lines.append(f'  {key}["{d["name"]}<br/><small>{d["model"]}</small>"]')
    for l in lab.get("links", []):
        a, b = ids.get(l["a"]), ids.get(l["b"])
        if a and b:
            lines.append(f'  {a} ---|{l.get("aPort", "")}| {b}')
    return "\n".join(lines)


def _ensp_hwnd(restore=False):
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                             wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]

    cands = []

    def cb(hwnd, lp):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        try:
            size = wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                if buf.value.lower().endswith("ensp_client.exe"):
                    r = wintypes.RECT()
                    u.GetWindowRect(hwnd, ctypes.byref(r))
                    w, hh = r.right - r.left, r.bottom - r.top
                    vis = 2 if (u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd)) else 0
                    cands.append((vis, w * hh, hwnd, r.left, r.top, w, hh))
        finally:
            k.CloseHandle(h)
        return True

    u.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(cb), 0)
    if not cands:
        return None
    vis_cands = [c for c in cands if c[0] > 0 and c[1] > 40000]
    pool = vis_cands or cands
    pool.sort(key=lambda c: (c[0], c[1]), reverse=True)
    _, _, hwnd, left, top, w, h = pool[0]

    if restore and (left <= -30000 or not u.IsWindowVisible(hwnd)):
        u.ShowWindow(hwnd, 9)
        u.ShowWindow(hwnd, 5)
        time.sleep(0.8)
        r = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        left, top, w, h = r.left, r.top, r.right - r.left, r.bottom - r.top
    return (hwnd, left, top, w, h)


def _ai_changes(data, stored=None):
    if not {"provider", "model", "base_url", "api_key"}.intersection(data):
        return {}
    if stored is None:
        stored = local_config.read()
    current = ai.load_config(stored)
    current_provider = current["provider"]
    provider = data.get("provider", current_provider)
    if not isinstance(provider, str) or provider not in local_config.PROVIDERS:
        raise ValueError("AI 服务商选项无效。")
    info = local_config.PROVIDERS[provider]

    changes = {"provider": provider}
    if provider == "custom":
        raw_url = data.get("base_url")
        if raw_url is None and current_provider == "custom":
            raw_url = current.get("base_url", "")
        base_url = local_config.normalize_base(raw_url or "")
    else:
        # A preset cannot retain the old provider's URL after a switch.
        base_url = info["base_url"]
    changes["base_url"] = base_url

    model = data.get("model", current["model"] if provider == current_provider else info["model"])
    if not isinstance(model, str) or not model.strip() or not model.isprintable() or len(model) > 200:
        raise ValueError("模型名称不能为空，且不能超过 200 个字符。")
    changes["model"] = model.strip()

    keys = stored.get("api_keys")
    keys = dict(keys) if isinstance(keys, dict) else {}
    legacy_key = stored.get("api_key")
    if ("provider" not in stored and "api_keys" not in stored and current["base_url"]
            and isinstance(legacy_key, str) and legacy_key.strip()):
        keys[local_config.key_slot(current_provider, current["base_url"])] = legacy_key.strip()
        changes["api_key"] = ""
    slot = local_config.key_slot(provider, base_url)
    if "api_key" in data:
        if not isinstance(data["api_key"], str):
            raise ValueError("请输入 API Key。")
        key = data["api_key"].strip()
        if len(key) > 2048 or (key and not re.fullmatch(r"[!-~]+", key)):
            raise ValueError("请检查 API Key 是否完整，且不含空格和换行。")
        if key:
            keys[slot] = key
    changes["api_keys"] = keys
    if data.get("cloud_enabled") is True and not ai.load_config({**stored, **changes})["api_key"]:
        raise ValueError(f"请填写 {info['label']} 的 API Key，或关闭云端 AI 使用本地规则。")
    return changes


def _public_ai_status():
    status = ai.status()
    return {
        "ai": status["configured"],
        "aiCloud": status["cloud"],
        "aiPrivacy": status["privacy"],
        "aiProvider": status["provider"],
        "aiProviderLabel": status["providerLabel"],
        "aiModel": status["model"],
        "aiBaseUrl": status["baseUrl"],
        "aiProviders": status["providers"],
    }


def _ai_missing_key_message():
    return f"还没配 {ai.status()['providerLabel']} 的 API Key；也可以在助教设置中启用本地规则模式"


def _update_config(changes, *, settings=None):
    with JSON_LOCK:
        cfg = local_config.read()
        if settings is not None:
            cfg.update(_ai_changes(settings, cfg))
        cfg.update(changes)
        write_json(local_config.PATH, cfg)


def environment_settings():
    result = {"configPath": local_config.PATH}
    try:
        cfg = local_config.read()
    except (OSError, ValueError) as exc:
        return {**result, "ok": False, "error": local_config.error_message(exc)}
    return {**result, "ok": True,
            "ensp_path": doctor_mod.installation_path(cfg["ensp_path"], "eNSP_Client.exe"),
            "vbox_path": doctor_mod.installation_path(cfg["vbox_path"], "VBoxManage.exe"),
            "detected": {"ensp_path": doctor_mod.find_ensp(cfg), "vbox_path": doctor_mod.find_vbox(cfg)}}


def _installation_changes(data):
    changes = {}
    for key, exe in (("ensp_path", "eNSP_Client.exe"), ("vbox_path", "VBoxManage.exe")):
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str) or len(value) > 4096:
            raise ValueError(f"请填写 {exe} 的完整路径。")
        path = doctor_mod.installation_path(value, exe)
        if value.strip() and not path:
            raise ValueError(f"在指定位置找不到 {exe}，请检查安装目录或粘贴文件的完整路径。")
        changes[key] = path
    return changes


def calibrate_capture(wait=3):
    import ctypes
    from ctypes import wintypes
    time.sleep(max(0, wait))
    win = _ensp_hwnd(restore=True)
    if not win:
        return {"ok": False, "error": "没找到 eNSP 主窗口，先把它打开、不要最小化"}
    hwnd, left, top, w, h = win
    if left <= -30000:
        return {"ok": False, "error": "eNSP 还在最小化，先点任务栏把它还原再校准"}
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    dx, dy = pt.x - left, pt.y - top
    if not (0 <= dx <= w and 0 <= dy <= h):
        return {"ok": False, "error": f"鼠标不在 eNSP 窗口里（落在 {dx},{dy}），把指针放到启动按钮上再试",
                "window": [left, top, w, h]}
    try:
        _update_config({"start_offset": [dx, dy], "start_offset_rect": [w, h], "start_offset_at": time.time()})
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": local_config.error_message(exc)}
    return {"ok": True, "offset": [dx, dy], "window": [left, top, w, h]}


def _force_foreground(hwnd):
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    u.GetWindowThreadProcessId.restype = wintypes.DWORD
    u.GetForegroundWindow.restype = wintypes.HWND

    u.ShowWindow(hwnd, 9)
    time.sleep(0.2)

    tid_self = k.GetCurrentThreadId()
    fg = u.GetForegroundWindow()
    tid_fg = u.GetWindowThreadProcessId(fg, None) if fg else 0
    tid_target = u.GetWindowThreadProcessId(hwnd, None)

    attached = []
    for t in (tid_fg, tid_target):
        if t and t != tid_self and t not in attached:
            if u.AttachThreadInput(tid_self, t, True):
                attached.append(t)
    try:
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        u.SetActiveWindow(hwnd)
        u.SetFocus(hwnd)
    finally:
        for t in attached:
            u.AttachThreadInput(tid_self, t, False)

    if u.GetForegroundWindow() == hwnd:
        return True

    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.05)
    u.SetForegroundWindow(hwnd)
    return u.GetForegroundWindow() == hwnd


def _activate(hwnd):
    return _force_foreground(hwnd)


CALIB = {"state": "idle", "msg": "", "offset": None, "ready": 0, "total": 0}


def _calib_worker(timeout=90):
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    u.GetAsyncKeyState.restype = ctypes.c_short

    win = _ensp_hwnd()
    if not win:
        exe = os.path.join(doctor_mod.find_ensp() or "", "eNSP_Client.exe")
        if exe and os.path.exists(exe):
            try:
                os.startfile(exe)
                CALIB["msg"] = "eNSP 正在启动…"
                time.sleep(15)
            except Exception:
                pass
            win = _ensp_hwnd()
    if not win:
        CALIB.update(state="failed", msg="没找到 eNSP，先手动打开它，再点一次校准")
        return

    CALIB.update(state="armed", msg="点任务栏把 eNSP 切出来，然后在里面点一下启动按钮")

    end = time.time() + timeout
    pt = wintypes.POINT()
    prev = False
    while time.time() < end:
        down = bool(u.GetAsyncKeyState(0x01) & 0x8000)
        if down and not prev:
            u.GetCursorPos(ctypes.byref(pt))
            root = _root_at(pt)
            if not root or not _is_ensp_hwnd(root):
                CALIB["msg"] = "这一下点在 eNSP 外面了，再点一次里面的启动按钮"
                prev = down
                time.sleep(0.12)
                continue
            r = wintypes.RECT()
            u.GetWindowRect(root, ctypes.byref(r))
            left, top, w, h = r.left, r.top, r.right - r.left, r.bottom - r.top
            dx, dy = pt.x - left, pt.y - top
            if dy > 150:
                CALIB["msg"] = "这一下点在窗口下部，不像工具栏。再点一下顶部那排图标里的绿色三角"
                prev = down
                time.sleep(0.12)
                continue
            CALIB.update(state="testing", offset=[dx, dy],
                         msg=f"点到了 ({dx},{dy})，正在看设备起没起")
            break
        prev = down
        time.sleep(0.02)
    else:
        CALIB.update(state="failed", msg=f"{timeout} 秒内没点到 eNSP 里，重来一次")
        return

    st = current_state()
    ports = [d for d in st["devices"] if d["port"]] if st else []
    CALIB["total"] = len(ports)
    end = time.time() + 70
    while time.time() < end and ports:
        up = sum(1 for d in ports if probe(d["port"]))
        CALIB["ready"] = up
        if up == len(ports):
            break
        time.sleep(2)

    if ports and CALIB["ready"] == len(ports):
        try:
            _update_config({"start_offset": CALIB["offset"], "start_offset_rect": [w, h], "start_offset_at": time.time()})
        except (OSError, ValueError) as exc:
            CALIB.update(state="failed", msg=local_config.error_message(exc))
            return
        CALIB.update(state="done", msg=f"记下了，{len(ports)} 台设备已经起来")
    else:
        CALIB.update(state="failed",
                     msg=f"位置记下了但设备没起来（{CALIB['ready']}/{len(ports)}），可能是画布或别的按钮，再点一次真的启动按钮")


def arm_calibrate():
    if CALIB.get("state") in ("armed", "starting"):
        return CALIB
    CALIB.update({"state": "starting", "msg": "正在切到 eNSP", "offset": None,
                  "ready": 0, "total": 0})
    threading.Thread(target=_calib_worker, daemon=True).start()
    return CALIB


def _click_start(offset=None):
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    win = _visible_ensp_window() or _ensp_hwnd(restore=True)
    if not win:
        return {"ok": False, "error": "没找到 eNSP 主窗口"}
    hwnd, left, top, w, h = win
    if left <= -30000:
        return {"ok": False, "error": "eNSP 最小化了，先还原窗口再点启动"}
    if not offset:
        cfg = local_config.load()
        offset = tuple(cfg.get("start_offset") or (659, 56))
        rect = cfg.get("start_offset_rect")
        if rect and (abs(rect[0] - w) > 24 or abs(rect[1] - h) > 24):
            return {"ok": False,
                    "error": f"eNSP 窗口大小变了（校准那次 {rect[0]}×{rect[1]}，现在 {w}×{h}），"
                             f"重新点一次「校准启动按钮」"}
    if not (0 <= int(offset[0]) <= w and 0 <= int(offset[1]) <= 150):
        return {"ok": False,
                "error": f"记下的位置 ({offset[0]},{offset[1]}) 不在当前窗口的工具栏上，"
                         f"重新点一次「校准启动按钮」"}
    dx, dy = int(offset[0]), int(offset[1])
    ok_fg = _activate(hwnd)
    time.sleep(0.3)
    rect = wintypes.RECT()
    if not ok_fg or not u.GetWindowRect(hwnd, ctypes.byref(rect)):
        return {"ok": False, "error": "无法激活 eNSP 主窗口，请手动点启动"}
    left, top = rect.left, rect.top
    x, y = left + dx, top + dy
    if abs(rect.right - left - w) > 24 or abs(rect.bottom - top - h) > 24 or _root_at(wintypes.POINT(x, y)) != hwnd:
        return {"ok": False, "error": "eNSP 工具栏被遮挡或窗口尺寸改变，请手动点启动"}
    u.SetCursorPos(x, y)
    time.sleep(0.15)
    cursor = wintypes.POINT()
    if (not u.GetCursorPos(ctypes.byref(cursor)) or (cursor.x, cursor.y) != (x, y)
            or _root_at(cursor) != hwnd or u.GetForegroundWindow() != hwnd):
        return {"ok": False, "error": "鼠标位置或活动窗口已改变，请手动点启动"}
    u.mouse_event(0x0002, 0, 0, 0, 0)
    u.mouse_event(0x0004, 0, 0, 0, 0)
    return {"ok": True, "clicked": [x, y], "offset": [dx, dy],
            "window": [left, top, w, h], "foreground": ok_fg}


def current_state():
    files = [f for f in os.listdir(WORK_DIR) if f.endswith(".state.json")] if os.path.isdir(WORK_DIR) else []
    if not files:
        return None
    files.sort(key=lambda f: os.path.getmtime(os.path.join(WORK_DIR, f)), reverse=True)
    for f in files:
        st = read_state(f[:-len(".state.json")])
        if st and st.get("devices"):
            return st
    return None


def start_all_devices(lab_id=None, wait=True, click=False, timeout=150, offset=None):
    st = read_state(lab_id) if lab_id else current_state()
    if not st:
        return {"ok": False, "error": "环境还没搭，先建拓扑"}
    ports = [d for d in st["devices"] if d["port"]]
    out = {"clicked": None, "ready": 0, "total": len(ports)}
    if click:
        r = _click_start(offset)
        out["clicked"] = r
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error"), **out}
    if not wait:
        out["ok"] = True
        out["note"] = "设备启动要几十秒，建议 wait=true 等到全部就绪"
        return out
    end = time.time() + timeout
    clicked_at = time.time()
    retried = False
    while time.time() < end:
        out["ready"] = sum(1 for d in ports if probe(d["port"]))
        if out["ready"] == out["total"]:
            out["ok"] = True
            lob = get_lab(lab_id) if lab_id else None
            if lob and lob.get("inject"):
                out["inject"] = inject_lab(lob)
            return out
        if click and not retried and out["ready"] == 0 and time.time() - clicked_at > 22:
            r2 = _click_start(offset)
            out["retry"] = r2
            retried = True
            clicked_at = time.time()
        time.sleep(2)
    out["ok"] = False
    out["error"] = f"{timeout} 秒内只有 {out['ready']}/{out['total']} 台起来，需要在 eNSP 里手动点「启动」"
    return out


def _find_browser():
    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    return next((p for p in cands if os.path.exists(p)), "")


MINI_TITLE = "eNSP 陪练"
PORT = 7317


def _find_mini_hwnd():
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    found = []

    def cb(hwnd, lp):
        n = u.GetWindowTextLengthW(hwnd)
        b = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, b, n + 1)
        if b.value == MINI_TITLE:
            r = wintypes.RECT()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            found.append((hwnd, r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    u.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(cb), 0)
    return found[-1] if found else None


def open_mini_window(port=7317):
    import ctypes
    from ctypes import wintypes
    exe = _find_browser()
    if not exe:
        return {"ok": False, "error": "没找到 Edge 或 Chrome，直接用浏览器开 /mini 也行"}

    u = ctypes.windll.user32
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    u.SetWindowPos.restype = wintypes.BOOL
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetWindowLongW.restype = ctypes.c_long
    SWP = 0x0040 | 0x0010

    win = _find_mini_hwnd()
    if win:
        u.ShowWindow(wintypes.HWND(win[0]), 9)
        u.SetWindowPos(wintypes.HWND(win[0]), wintypes.HWND(-1), win[1], win[2],
                       430, 780, SWP)
        return {"ok": True, "reused": True,
                "topmost": bool(u.GetWindowLongW(wintypes.HWND(win[0]), -20) & 0x8)}

    import subprocess
    import tempfile
    scr_w = ctypes.windll.user32.GetSystemMetrics(0)
    scr_h = ctypes.windll.user32.GetSystemMetrics(1)
    x = max(0, scr_w - 460)
    y = max(0, int(scr_h * 0.08))
    subprocess.Popen([exe, f"--app=http://127.0.0.1:{port}/mini",
                      "--window-size=430,780", f"--window-position={x},{y}",
                      "--user-data-dir=" + os.path.join(tempfile.gettempdir(), "ensp-mini-profile")])

    w = None
    for _ in range(30):
        time.sleep(0.4)
        w = _find_mini_hwnd()
        if w:
            break
    if not w:
        return {"ok": True, "reused": False, "note": "窗口已拉起，但没抓到手柄，没能钉在最前"}

    hwnd = w[0]
    ensp = _ensp_hwnd()
    if ensp and ensp[1] > -30000 and ensp[3] > 400:
        x = min(max(0, ensp[1] + ensp[3] - 440), max(0, scr_w - 440))
        y = max(0, ensp[2] + 40)

    for _ in range(6):
        u.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-1), x, y, 430, 780, SWP)
        time.sleep(0.35)
        if u.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x8:
            break
    top = bool(u.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x8)
    return {"ok": True, "reused": False, "topmost": top, "at": [x, y], "hwnd": hwnd}


def collect_snapshot(lab, limit=2200):
    st = read_state(lab["id"])
    if not st:
        return {}
    out = {}
    for name, port in st["ports"].items():
        if not port or not probe(port, 0.3):
            continue
        try:
            _, cfg = console(port, ["display current-configuration"], 20)[0]
            out[name] = cfg.strip()[:limit]
        except Exception as e:
            out[name] = f"<读不到配置：{e}>"
    return out


def capture_lab_snapshot(lab, label="", protect_ids=None):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "还没搭环境，先打开并启动设备"}
    console_devices = [d for d in lab.get("devices", [])
                       if MODELS.get(d.get("model"), {}).get("console")]
    snap = {}
    for device in console_devices:
        port = st.get("ports", {}).get(device["name"])
        if not port or not probe(port, 0.3):
            continue
        try:
            _, config = console(port, ["display current-configuration"], 20)[0]
        except Exception as exc:
            return {"ok": False, "error": f"{device['name']} 配置读取失败：{exc}"}
        if len(str(config).encode("utf-8")) > studio.MAX_SNAPSHOT_BYTES:
            return {"ok": False,
                    "error": f"{device['name']} 的配置超过 1MB，拒绝保存不完整快照"}
        snap[device["name"]] = config
    missing = [device["name"] for device in console_devices
               if not snap.get(device["name"])]
    if missing:
        return {"ok": False, "error": "这些设备还没启动或配置读取失败：" + "、".join(missing)}
    configs = {device["name"]: {"model": device["model"], "config": snap[device["name"]]}
               for device in console_devices}
    try:
        item = studio.save_snapshot(WORK_DIR, lab, configs, label=label,
                                    variant=lab.get("variant_id", ""),
                                    protect_ids=protect_ids)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "snapshot": {"id": item["id"], "label": item["label"],
                                     "at": item["at"], "devices": len(item["devices"]),
                                     "topologyHash": item["topologyHash"]}}


def restore_lab_snapshot(lab, snapshot):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "还没搭环境，先启动设备再恢复快照"}
    try:
        configs = studio.validate_snapshot(snapshot, lab)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    report = []
    for name, info in configs.items():
        port = st.get("ports", {}).get(name)
        if not port or not probe(port, 0.3):
            report.append({"dev": name, "ok": False, "message": "设备没启动"})
            continue
        try:
            command_report = studio.config_command_report(info.get("config", ""))
        except ValueError as exc:
            report.append({"dev": name, "ok": False, "message": str(exc)})
            continue
        commands = command_report["commands"]
        if not commands:
            report.append({"dev": name, "ok": False, "message": "快照里没有可重放的配置"})
            continue
        failures = []
        warnings = []
        skipped = command_report["skipped"]
        try:
            with device_lock(port):
                c = Vrp("127.0.0.1", port, timeout=25)
                try:
                    c.open()
                    c.cmd("return", 6)
                    c.cmd("screen-length 0 temporary", 6)
                    for line in ["system-view"] + commands + ["return"]:
                        out = _config_command(c, line, 30)
                        for issue in _bad_lines(line, out):
                            if studio.restore_issue_is_warning(line, issue):
                                warnings.append(issue)
                            else:
                                failures.append(issue)
                    actual = c.cmd("display current-configuration", 30)
                finally:
                    c.close()
            missing = studio.verify_snapshot_config(info.get("config", ""), actual)
            if missing:
                failures.extend("恢复后未找到：" + line for line in missing[:10])
            audit_commands(lab["id"], name, commands, "snapshot-restore", not failures)
            report.append({"dev": name, "ok": not failures,
                           "message": "" if not failures else "；".join(failures[:8]),
                           "warnings": warnings[:8], "skipped": skipped[:20],
                           "skippedCount": len(skipped), "commands": len(commands)})
        except Exception as exc:
            report.append({"dev": name, "ok": False, "message": str(exc)})
        time.sleep(0.5)
    return {"ok": all(row["ok"] for row in report), "report": report}


def save_topology_lab(payload):
    existing = get_lab(payload.get("id")) if payload.get("id") else None
    lab = studio.build_sandbox_lab(payload, existing)
    with lab_lock(lab["id"]):
        write_json(resource_path(GEN_DIR, lab["id"]), lab)
        preserved = bool(existing and existing.get("id") == lab["id"]
                         and studio.topology_hash(existing) == studio.topology_hash(lab))
        if existing and existing.get("id") == lab["id"] and not preserved:
            for path in (state_path(lab["id"]),
                         resource_path(WORK_DIR, lab["id"], ".topo")):
                try:
                    os.remove(path)
                except (OSError, ValueError):
                    pass
    return {"ok": True, "lab": public_lab(lab), "sameTopology": preserved,
            "mappingRetained": preserved and bool(read_state(lab["id"]))}


def build_diag_prompt(lab, step, snap, diff=None):
    lines = [f"【实验】{lab['title']}：{lab['subtitle']}"]
    if step:
        idx = lab["steps"].index(step) + 1
        lines.append(f"【他正在做第 {idx}/{len(lab['steps'])} 步】{step['title']}")
        lines.append(f"【这一步的目标】{step['brief']}")
    if diff and diff.get("ok"):
        rows = []
        for rep in diff.get("reports", []):
            if not rep.get("ok"):
                continue
            if rep.get("missing"):
                rows.append(f"{rep['dev']} 缺：" + "；".join(rep["missing"][:6]))
            if rep.get("extra"):
                rows.append(f"{rep['dev']} 多出：" + "；".join(rep["extra"][:4]))
        if rows:
            lines.append("【程序比对出的配置差异（辅助参考，以设备真实状态为准）】\n" + "\n".join(rows))
    lines.append("【他所有设备当前的真实配置】")
    for name, cfg in snap.items():
        lines.append(f"--- {name} ---\n{cfg}")
    lines.append("请判断：他这一步做到哪了、还差什么、下一句该敲什么命令。"
                 "只说结论和下一步，不要复述他的配置，不要给整段答案。三到五句话。")
    return "\n\n".join(lines)


def diagnose(lab, step):
    cfg = ai.load_config()
    if not cfg.get("cloud_enabled", True):
        return {"ok": True, "content": local_diagnosis(lab, step), "read": [],
                "local": True}
    if not ai.ready():
        return {"ok": False, "error": _ai_missing_key_message()}
    snap = collect_snapshot(lab)
    if not snap:
        return {"ok": False, "error": "设备都还没起来，先把 eNSP 里的设备启动起来"}
    d = None
    if step:
        try:
            d = diff_step(lab, step)
        except Exception:
            d = None
    r = ai.chat([{"role": "user", "content": build_diag_prompt(lab, step, snap, d)}],
                temperature=0.3, timeout=90)
    if not r.get("ok"):
        return r
    return {"ok": True, "content": r["content"], "read": list(snap.keys()),
            "privacy": cfg.get("privacy", "secrets")}


def kb_all():
    out = []
    if not os.path.isdir(KB_DIR):
        return out
    for fn in os.listdir(KB_DIR):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(KB_DIR, fn), encoding="utf-8") as f:
                out.append(json.load(f))
        except Exception:
            continue
    return out


def kb_list(q="", cat=""):
    items = []
    raw = (q or "").strip().lower()
    words = [w for w in raw.split() if w]
    for d in kb_all():
        if cat and d.get("cat") != cat:
            continue
        score = 0
        if words:
            title = str(d.get("title", "")).lower()
            keys = " ".join(d.get("keys", [])).lower()
            one = str(d.get("one", "")).lower()
            body = str(d.get("body", "")).lower()[:3000]
            hay = " ".join([title, one, d.get("id", ""), keys, body])
            if not all(w in hay for w in words):
                continue
            if raw in title:
                score += 100
            elif all(w in title for w in words):
                score += 70
            if all(w in keys for w in words):
                score += 50
            if all(w in one for w in words):
                score += 30
            score += 5
        items.append((score, {k: d.get(k, "" if k != "keys" else []) for k in
                              ("id", "title", "level", "cat", "one", "keys")}))
    order = {"HCIA": 0, "HCIP": 1, "HCIE": 2}
    items.sort(key=lambda x: (-x[0], order.get(x[1].get("level"), 9), x[1].get("title", "")))
    return [x[1] for x in items]


def kb_get(kid):
    try:
        return read_json(resource_path(KB_DIR, kid), None)
    except ValueError:
        return None


def kb_add(title, level="HCIA", cat="交换"):
    import hashlib
    import gen_kb
    title = (title or "").strip()
    if len(title) < 2:
        return {"ok": False, "error": "名字太短了"}
    for d in kb_all():
        if d.get("title") == title:
            return {"ok": False, "error": "库里已经有这条了", "id": d.get("id")}
    kid = "kb-" + hashlib.md5(title.encode("utf-8")).hexdigest()[:6]
    if os.path.exists(os.path.join(KB_DIR, kid + ".json")):
        return {"ok": False, "error": "已经存在同名的条目"}
    d, err = gen_kb.gen_one(kid, title, level, cat)
    if not d:
        return {"ok": False, "error": err or "生成失败"}
    write_json(os.path.join(KB_DIR, kid + ".json"), d)
    return {"ok": True, "id": kid, "title": d.get("title")}


def _read_step_config(port, want):
    """Read operational values which VRP omits from current-configuration at defaults."""
    actual = parse_config(console(port, ["display current-configuration"], 20)[0][1])
    for path, group in want.items():
        missing = set(group["lines"]) - set(actual.get(path, {}).get("lines", []))
        if not missing:
            continue
        if not path and "stp enable" in missing:
            if "stp enable" in actual.get((), {}).get("negations", []):
                continue
            output = console(port, ["display stp brief"], 20)[0][1]
            if re.search(r"\b(?:ROOT|DESI|ALTE|BACK)\s+(?:FORWARDING|LEARNING|DISCARDING)\b", output):
                actual.setdefault(path, {"lines": [], "negations": []})["lines"].append("stp enable")
        elif len(path) == 2 and path[0] == "wlan":
            profile = re.fullmatch(r"(regulatory-domain|security)-profile ([a-z0-9_-]{1,32})", path[1])
            if not profile:
                continue
            kind, name = profile.groups()
            command = f"display {kind}-profile name {name}"
            output = console(port, [command], 20)[0][1]
            if kind == "regulatory-domain":
                country = re.search(r"Country code\s*:\s*([A-Z]{2})\b", output)
                if not country:
                    continue
                value = "country-code " + country.group(1)
            elif _expected_in_output(output, "Security policy : Open system"):
                value = "security open"
            else:
                continue
            if value in missing:
                actual.setdefault(path, {"lines": [], "negations": []})["lines"].append(value)
    return actual


def diff_step(lab, step):
    st = read_state(lab["id"])
    if not st:
        return {"ok": False, "error": "还没搭环境"}
    try:
        plan = clean_plan(step.get("apply") or {})
    except ValueError as e:
        return {"ok": False, "error": "标准配置未通过安全检查：" + str(e)}
    plan = {dev: [cmd for cmd in cmds if not READ_ONLY_RE.match(cmd)] for dev, cmds in plan.items()}
    if not any(plan.values()):
        return {"ok": False, "error": "这一步没有配置项，请用「检查」核对设备运行状态。"}
    reports = []
    for dev, cmds in plan.items():
        if not cmds:
            continue
        port = st["ports"].get(dev)
        if not port or not probe(port, 0.3):
            reports.append({"dev": dev, "ok": False, "error": "设备没起来"})
            continue
        try:
            want = build_expected(cmds)
            have = _read_step_config(port, want)
        except Exception as e:
            reports.append({"dev": dev, "ok": False, "error": str(e)})
            continue
        # 同一接口的地址、路由与 NAT 常分散在不同步骤，按设备和接口排除已知配置。
        allowed = {}
        for other in lab.get("steps", []):
            commands = (other.get("apply") or {}).get(dev, [])
            for path, group in build_expected(commands).items():
                if path in want:
                    allowed.setdefault(path, set()).update(group["lines"])
        result = compare_config(want, have, allowed)
        reports.append({"dev": dev, "ok": True, **result})
    return {"ok": True, "reports": reports}


QUIZ_DIR = os.path.join(BASE, "quiz")


def review_data():
    from collections import Counter
    hdir = HIST_DIR
    library = list_labs()
    lab_title = {l["id"]: l["title"] for l in library}
    for item in library:
        for mode, lid in item["modes"].items():
            if mode != "practice":
                lab_title[lid] = get_lab(lid)["title"]
    checks, grades, quiz = [], [], []
    if os.path.isdir(hdir):
        for fn in os.listdir(hdir):
            if not fn.endswith(".json"):
                continue
            lid = fn[:-5]
            for e in read_json(os.path.join(hdir, fn), []):
                e = dict(e, lab=lid, labTitle=lab_title.get(lid, "排错速练" if lid == "quiz" else lid))
                if e.get("type") == "grade":
                    grades.append(e)
                elif e.get("type") == "quiz":
                    quiz.append(e)
                else:
                    checks.append(e)
    checks.sort(key=lambda x: -x.get("ts", 0))
    grades.sort(key=lambda x: -x.get("ts", 0))
    by_cmd = Counter(f"{e.get('dev','')} {e.get('cmd','')}" for e in checks)
    by_cat = Counter((lab_title.get(e.get("lab"), "") or e.get("lab", "")) for e in checks)
    scores = [g.get("score", 0) for g in grades]
    adaptive = build_review_plan(checks, grades, quiz, lab_title)
    trouble = [lab["id"] for lab in library if lab.get("mode") == "troubleshoot"]
    trouble.extend(lab["modes"]["troubleshoot"] for lab in library if lab["modes"])
    return {
        "ok": True,
        "attempts": len(grades),
        "avg": round(sum(scores) / len(scores), 1) if scores else None,
        "best": max(scores) if scores else None,
        "byCmd": [{"label": k, "n": v} for k, v in by_cmd.most_common(8)],
        "byCat": [{"label": k, "n": v} for k, v in by_cat.most_common(8)],
        "quiz": {"done": len(quiz), "wrong": sum(1 for q in quiz if q.get("out") != "对")},
        "adaptive": adaptive,
        "troubleLabs": trouble,
        "recent": checks[:25],
    }


def quiz_all():
    out = []
    if not os.path.isdir(QUIZ_DIR):
        return out
    for fn in sorted(os.listdir(QUIZ_DIR)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(QUIZ_DIR, fn), encoding="utf-8") as f:
                out.append(json.load(f))
        except Exception:
            continue
    return out


def quiz_list(q="", cat="", level=""):
    words = [w for w in (q or "").lower().split() if w]
    items = []
    for d in quiz_all():
        if cat and d.get("cat") != cat:
            continue
        if level and d.get("level") != level:
            continue
        if words:
            hay = " ".join([str(d.get("title", "")), str(d.get("symptom", "")),
                            d.get("id", ""), " ".join(d.get("keys", []))]).lower()
            if not all(w in hay for w in words):
                continue
        items.append({k: d.get(k, "") for k in ("id", "title", "level", "cat", "symptom")})
    return items


def quiz_get(qid):
    try:
        return read_json(resource_path(QUIZ_DIR, qid), None)
    except ValueError:
        return None


def quiz_answer(qid, choice):
    d = quiz_get(qid)
    if not d:
        return {"ok": False, "error": "没有这道题"}
    picked, correct = "", False
    for i, o in enumerate(d.get("options", [])):
        if str(i) == str(choice) or o.get("label") == choice:
            picked = o.get("label", "")
            correct = bool(o.get("ok"))
    record_hist("quiz", [{"ts": time.time(), "type": "quiz", "quiz": qid,
                          "title": d.get("title", ""), "dev": "quiz", "cmd": picked,
                          "out": "对" if correct else "错", "src": "quiz"}])
    return {"ok": True, "correct": correct, "explain": d.get("explain", "")}


def course_data(track=None):
    p = os.path.join(BASE, "course.json")
    if not os.path.exists(p):
        return {"ok": False, "error": "没有路线文件"}
    c = read_json(p, None)
    if not c:
        return {"ok": False, "error": "路线文件坏了"}
    courses = c.get("courses") if isinstance(c.get("courses"), list) else [c]
    cur = next((x for x in courses if track and x.get("id") == track), courses[0] if courses else None)
    if not cur:
        return {"ok": False, "error": "路线是空的"}
    grades = read_json(GRADES, {})
    quiz_hist = read_json(os.path.join(HIST_DIR, "quiz.json"), [])
    if not isinstance(quiz_hist, list):
        quiz_hist = []
    q_ok = {e.get("quiz") for e in quiz_hist if isinstance(e, dict) and e.get("out") == "对"}
    stages = []
    for s in cur.get("stages", []):
        labs = []
        for lid in s.get("labs", []):
            lab = get_lab(lid)
            g = grades.get(lid)
            if lab and lab.get("modes"):
                # Practice and timed cover the same tasks. Keep both attempts in history.
                g = max((grades.get(k) for k in (lid, lab["modes"]["timed"]) if grades.get(k)),
                        key=lambda item: item["score"], default=None)
            labs.append({
                "id": lid, "title": (lab or {}).get("title", lid),
                "level": (lab or {}).get("level", ""),
                "score": g["score"] if g else None,
                "done": bool(g and g.get("score", 0) >= 60),
            })
        qids = s.get("quiz", [])
        q_done = sum(1 for qid in qids if qid in q_ok)
        stages.append({"name": s.get("name", ""), "syllabus": s.get("syllabus", ""),
                       "labs": labs, "quizTotal": len(qids),
                       "quizDone": q_done,
                       "done": all(l["done"] for l in labs) if labs else False})
    for i, s in enumerate(stages):
        s["unlocked"] = i == 0 or stages[i - 1]["done"]
    meta_keys = ("certVersion", "examCode", "sourceUrl", "lastVerified",
                 "validFrom", "retireAt", "contentNote")
    track_meta = {key: cur.get(key, "") for key in meta_keys if cur.get(key)}
    return {"ok": True, "title": cur.get("title", ""), "stages": stages,
            "trackMeta": track_meta,
            "tracks": [{"id": x.get("id"), "title": x.get("title")} for x in courses]}


def local_diagnosis(lab, step):
    diff = diff_step(lab, step) if step else {"ok": False}
    lines = ["本地规则模式：没有把设备配置发送到云端。"]
    if diff.get("ok"):
        for report in diff.get("reports", []):
            if not report.get("ok"):
                lines.append(f"{report.get('dev')}：{report.get('error', '读不到配置')}")
                continue
            missing = report.get("missing") or []
            extra = report.get("extra") or []
            lines.append(f"{report.get('dev')} 对上 {report.get('hit', 0)}/{report.get('total', 0)} 条")
            if missing:
                lines.append("还缺：" + "；".join(missing[:8]))
            if extra:
                lines.append("多出：" + "；".join(extra[:5]))
    else:
        lines.append(diff.get("error", "还没有可比较的标准配置"))
    if step:
        checks = [c.get("cmd", "") for c in (step.get("check") or [])[:3]]
        if checks:
            lines.append("建议先自己执行只读检查：" + "；".join(checks))
        hint = (step.get("hints") or [""])[0]
        if hint:
            lines.append("方向提示：" + str(hint))
    return "\n".join(lines)


def local_chat_answer(lab, step, question):
    ask_principle = any(word in question for word in ("原理", "为什么", "是什么", "区别"))
    if lab and step and not ask_principle:
        return local_diagnosis(lab, step)
    found = kb_list((question or "").strip()[:40])[:3] if question else []
    if found:
        return ("本地规则模式：没有把问题发送到云端。原理库中相关条目：\n" +
                "\n".join(f"· {item.get('title')}（{item.get('level')}）" for item in found) +
                "\n可在「原理库」中查看全文。")
    return "当前是本地规则模式，只做配置差异和知识库检索，不调用云端模型。需要自由问答时请在助教设置中开启云端 AI。"


def _chat_messages(data):
    lab = get_lab(data.get("lab_id", ""))
    ctx = []
    step = None
    if lab:
        step = next((s for s in lab["steps"] if s["id"] == data.get("step_id")), None)
        ctx.append(f"实验：{lab['title']}（{lab['subtitle']}）")
        ctx.append("设备：" + "、".join(f"{d['name']}({d['model']})" for d in lab["devices"]))
        if step:
            ctx.append(f"当前步骤 {step['id']}：{step['title']}")
            ctx.append(f"这一步要做的：{step['brief']}")
            if step.get("why"):
                ctx.append("为什么这么做：" + step["why"])
            if step.get("apply"):
                ctx.append("这一步的标准配置（做完后应该达成的命令）：\n" +
                           json.dumps(step["apply"], ensure_ascii=False))
            hints = step.get("hints") or []
            if len(hints) >= 3 and hints[2]:
                ctx.append("第三级提示里的完整命令：\n" + str(hints[2])[:800])
        st = read_state(lab["id"])
        if st and st.get("devices"):
            snap = []
            for d in st["devices"]:
                if not d.get("port") or not probe(d["port"], 0.3):
                    continue
                try:
                    _, text = console(d["port"], ["display current-configuration"], 15)[0]
                    snap.append(f"--- {d['name']} 当前配置 ---\n" + text[:2200])
                except Exception:
                    pass
            if snap:
                ctx.append("他设备的当前真实配置：\n" + "\n".join(snap))
    if data.get("last_output"):
        ctx.append("他刚才跑检查命令拿到的回显：\n" + str(data["last_output"])[:1500])
    msgs = [{"role": "user", "content": "【当前进度】\n" + "\n".join(ctx)}]
    history = data.get("history")
    history = history[-6:] if isinstance(history, list) else []
    for h in history:
        if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content"):
            msgs.append({"role": h["role"], "content": str(h["content"])[:2000]})
    q = str(data.get("question") or "").strip()
    msgs.append({"role": "user", "content": q or "我卡在这一步了，帮我看看从哪下手。"})
    return msgs, lab, step, q


class Handler(BaseHTTPRequestHandler):
    server_version = "ensp-lab/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(b)

    def _host_allowed(self):
        host = self.headers.get("Host") or ""
        try:
            u = urlparse("//" + host)
            port = u.port
        except ValueError:
            return False
        if (u.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
            return False
        return port == self.server.server_port

    def _origin_allowed(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        try:
            u = urlparse(origin)
        except ValueError:
            return False
        return ((u.scheme or "http") == "http" and
                (u.hostname or "").lower() in ("127.0.0.1", "localhost", "::1") and
                u.port == self.server.server_port)

    def _authorized(self):
        if not self._host_allowed() or not self._origin_allowed():
            return False
        token = self.headers.get("X-Ensp-Token") or ""
        return secrets.compare_digest(token, SESSION_TOKEN)

    def body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            raise ValueError("Content-Length 无效")
        if n < 0 or n > 6 * 1024 * 1024:
            raise ValueError("请求体过大")
        if not n:
            return {}
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            raise ValueError("请求体必须是 application/json")
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("JSON 请求体格式错误")
        if not isinstance(data, dict):
            raise ValueError("JSON 请求体必须是对象")
        return data

    def do_GET(self):
        if not self._host_allowed():
            return self.send_json({"ok": False, "error": "请在 127.0.0.1 或 localhost 打开"}, 403)
        path = urlparse(self.path).path
        if path == "/ws/terminal":
            return self.handle_terminal()
        if path == "/api/session":
            return self.send_json({"ok": True, "token": SESSION_TOKEN})
        if path == "/api/environment":
            if not self._authorized():
                return self.send_json({"ok": False, "error": "请刷新页面后重试"}, 403)
            return self.send_json(environment_settings())
        if path == "/api/ai/providers":
            if not self._authorized():
                return self.send_json({"ok": False, "error": "请刷新页面后重试"}, 403)
            return self.send_json({"ok": True, **_public_ai_status()})
        if path == "/api/topology/capabilities":
            return self.send_json({"ok": True, "models": studio.capabilities(),
                                   "maxDevices": studio.MAX_DEVICES, "maxLinks": studio.MAX_LINKS})
        m = re.fullmatch(r"/api/lab/([^/]+)/snapshots", path)
        if m:
            lab = get_lab(m.group(1))
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            try:
                items = studio.list_snapshots(WORK_DIR, lab["id"])
            except ValueError:
                return self.send_json({"ok": False, "error": "实验 ID 无效"}, 400)
            current_hash = studio.topology_hash(lab)
            for item in items:
                item["compatible"] = item.get("topologyHash") == current_hash
            return self.send_json({"ok": True, "items": items})
        m = re.fullmatch(r"/api/lab/([^/]+)/snapshots/([^/]+)", path)
        if m:
            lab = get_lab(m.group(1))
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            try:
                item = studio.load_snapshot(WORK_DIR, lab["id"], m.group(2))
            except ValueError:
                item = None
            return self.send_json(item) if item else self.send_json(
                {"ok": False, "error": "没有这个快照"}, 404)
        m = re.fullmatch(r"/api/lab/([^/]+)/export-sandbox", path)
        if m:
            lab = get_lab(m.group(1))
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            if lab.get("mode") == "timed":
                return self.send_json({"ok": False, "error": "请切换到练习模式导出实验"}, 400)
            metas = studio.list_snapshots(WORK_DIR, lab["id"])
            snapshots = []
            for meta in metas:
                item = studio.load_snapshot(WORK_DIR, lab["id"], meta["id"])
                if item:
                    snapshots.append(item)
            data = studio.zip_bytes(lab, snapshots)
            filename = "sandbox-" + lab["id"] + ".zip"
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            self.wfile.write(data)
            return
        m = re.fullmatch(r"/api/lab/([^/]+)", path)
        if m:
            lab = get_lab(m.group(1))
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            prog = read_progress(lab["id"])
            return self.send_json({"ok": True, "lab": public_lab(lab), "progress": prog})
        if path == "/api/labs":
            return self.send_json({"ok": True, "labs": list_labs(),
                                   **_public_ai_status(),
                                   "calibrated": bool(local_config.load().get("start_offset"))})
        if path == "/api/exam":
            return self.send_json(exam_view())
        if path == "/manual.md":
            p = os.path.join(BASE, "使用手册.md")
            if not os.path.exists(p):
                return self.send_json({"ok": False, "error": "手册文件不在"}, 404)
            b = open(p, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)
            return

        if path.startswith("/api/kb"):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            m = re.fullmatch(r"/api/kb/([^/]+)", u.path)
            if m:
                d = kb_get(m.group(1))
                return self.send_json(d) if d else self.send_json({"ok": False, "error": "没有这条"}, 404)
            cats = sorted({d.get("cat", "") for d in kb_all() if d.get("cat")})
            return self.send_json({"ok": True, "cats": cats,
                                   "items": kb_list(qs.get("q", [""])[0], qs.get("cat", [""])[0])})

        if path == "/api/review":
            return self.send_json(review_data())

        if path == "/api/course":
            qs = parse_qs(urlparse(self.path).query)
            return self.send_json(course_data((qs.get("track") or [None])[0]))

        if path.startswith("/api/quiz"):
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            m = re.fullmatch(r"/api/quiz/([^/]+)/answer", u.path)
            if m:
                return self.send_json(quiz_answer(m.group(1), (qs.get("choice") or [""])[0]))
            m = re.fullmatch(r"/api/quiz/([^/]+)", u.path)
            if m:
                d = quiz_get(m.group(1))
                return self.send_json(d) if d else self.send_json({"ok": False, "error": "没有这道题"}, 404)
            cats = sorted({d.get("cat", "") for d in quiz_all() if d.get("cat")})
            levels = sorted({d.get("level", "") for d in quiz_all() if d.get("level")})
            return self.send_json({"ok": True, "cats": cats, "levels": levels,
                                   "items": quiz_list(qs.get("q", [""])[0], qs.get("cat", [""])[0],
                                                      qs.get("level", [""])[0])})

        m = re.fullmatch(r"/api/lab/([^/]+)/status", path)
        if m:
            if not get_lab(m.group(1)):
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            return self.send_json({"ok": True, **status(m.group(1))})
        m = re.fullmatch(r"/api/lab/([^/]+)/mermaid", path)
        if m:
            lab = get_lab(m.group(1))
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            b = mermaid(lab).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if path.startswith("/api/"):
            return self.send_json({"ok": False, "error": "no route"}, 404)
        return self.static(path)

    def do_POST(self):
        if not self._authorized():
            return self.send_json({"ok": False, "error": "本地会话校验失败，请刷新页面后重试"}, 403)
        path = urlparse(self.path).path
        try:
            data = self.body()
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        parts = path.strip("/").split("/")

        if path in ("/api/chat", "/api/chat/stream") and (get_lab(data.get("lab_id")) or {}).get("mode") == "timed":
            return self.send_json({"ok": False, "error": "模拟考期间暂停实验助教"}, 400)
        if path == "/api/chat":
            return self.handle_chat(data)
        if path == "/api/chat/stream":
            return self.handle_chat_stream(data)

        if path == "/api/topology/validate":
            report = studio.inspect_topology(data.get("devices"), data.get("links"))
            if report["ok"] and data.get("arrange") is True:
                layout(report["devices"], report["links"], arrange=True)
            return self.send_json(report)

        if path == "/api/topology/save":
            try:
                return self.send_json(save_topology_lab(data))
            except (ValueError, TypeError, OverflowError) as exc:
                return self.send_json({"ok": False, "error": str(exc)}, 400)

        if path == "/api/sandbox/import":
            imported_id = ""
            try:
                raw = studio.decode_base64(str(data.get("data") or ""))
                lab, snapshots = studio.read_import_package(raw)
                imported_id = lab["id"]
                for item in snapshots:
                    studio.save_snapshot(WORK_DIR, lab, item.get("devices") or {},
                                         label=item.get("label", ""),
                                         variant=item.get("variant", ""))
                write_json(resource_path(GEN_DIR, lab["id"]), lab)
            except (ValueError, TypeError, OverflowError, OSError) as exc:
                if imported_id:
                    folder = studio.snapshots_dir(WORK_DIR, imported_id)
                    if os.path.isdir(folder):
                        for name in os.listdir(folder):
                            try:
                                os.remove(os.path.join(folder, name))
                            except OSError:
                                pass
                        try:
                            os.rmdir(folder)
                        except OSError:
                            pass
                    try:
                        os.remove(resource_path(GEN_DIR, imported_id))
                    except (OSError, ValueError):
                        pass
                status = 500 if isinstance(exc, OSError) else 400
                message = ("写入沙箱失败：" if status == 500 else "") + str(exc)
                return self.send_json({"ok": False, "error": message}, status)
            return self.send_json({"ok": True, "lab": public_lab(lab),
                                   "snapshots": len(snapshots)})

        m = re.fullmatch(r"/api/lab/([^/]+)/snapshots", path)
        if m:
            lab = get_lab(m.group(1))
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            with lab_lock(lab["id"]):
                result = capture_lab_snapshot(lab, str(data.get("label") or ""))
            return self.send_json(result)

        m = re.fullmatch(r"/api/lab/([^/]+)/snapshots/([^/]+)/restore", path)
        if m:
            lab = get_lab(m.group(1))
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            if lab.get("mode") == "timed":
                return self.send_json({"ok": False, "error": "模拟考不支持恢复快照"}, 400)
            if data.get("confirm") is not True:
                return self.send_json({"ok": False, "error": "恢复快照需要明确确认"}, 400)
            try:
                item = studio.load_snapshot(WORK_DIR, lab["id"], m.group(2))
            except ValueError:
                item = None
            if not item:
                return self.send_json({"ok": False, "error": "没有这个快照"}, 404)
            with lab_lock(lab["id"]):
                backup = capture_lab_snapshot(lab, "恢复前自动快照",
                                              protect_ids=[m.group(2)])
                if not backup.get("ok"):
                    return self.send_json({"ok": False,
                                           "error": "恢复前无法自动留档：" + backup.get("error", "")})
                result = restore_lab_snapshot(lab, item)
                result["backup"] = backup.get("snapshot")
            return self.send_json(result)

        m = re.fullmatch(r"/api/lab/([^/]+)/snapshots/([^/]+)/delete", path)
        if m:
            lab = get_lab(m.group(1))
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            try:
                with lab_lock(lab["id"]):
                    removed = studio.delete_snapshot(WORK_DIR, lab["id"], m.group(2))
            except ValueError:
                removed = False
            if not removed:
                return self.send_json({"ok": False, "error": "没有这个快照"}, 404)
            return self.send_json({"ok": True})

        if path == "/api/config/open-folder":
            try:
                os.startfile(os.path.dirname(local_config.PATH))
            except (AttributeError, OSError):
                return self.send_json({"ok": False, "error": "无法打开文件夹，请复制上方路径到文件资源管理器。"})
            return self.send_json({"ok": True})

        if path == "/api/config":
            try:
                changes = _installation_changes(data)
            except ValueError as exc:
                return self.send_json({"ok": False, "error": str(exc)}, 400)
            if "privacy" in data:
                privacy = str(data.get("privacy") or "")
                if privacy not in ("off", "secrets", "strict"):
                    return self.send_json({"ok": False, "error": "隐私级别无效"}, 400)
                changes["privacy"] = privacy
            if "cloud_enabled" in data:
                if not isinstance(data.get("cloud_enabled"), bool):
                    return self.send_json({"ok": False, "error": "cloud_enabled 必须是布尔值"}, 400)
                changes["cloud_enabled"] = data["cloud_enabled"]
            try:
                _update_config(changes, settings=data)
            except (OSError, ValueError) as exc:
                return self.send_json({"ok": False, "error": local_config.error_message(exc)},
                                      500 if isinstance(exc, OSError) else 400)
            return self.send_json({"ok": True, **_public_ai_status(),
                                   "pathsReady": bool(doctor_mod.find_ensp() and doctor_mod.find_vbox())})

        if path == "/api/doctor":
            items = doctor_mod.check_all()
            return self.send_json({"ok": all(i["ok"] for i in items), "items": items})

        if path == "/api/calibrate/arm":
            return self.send_json({"ok": True, **arm_calibrate()})

        if path == "/api/calibrate/status":
            return self.send_json({"ok": True, **CALIB})

        if path == "/api/calibrate":
            return self.send_json(calibrate_capture(float(data.get("wait", 3))))

        if path == "/api/float":
            return self.send_json({"ok": True, **open_mini_window(PORT)})

        if path == "/api/kb/add":
            return self.send_json(kb_add(str(data.get("title") or ""),
                                         str(data.get("level") or "HCIA"),
                                         str(data.get("cat") or "交换")))

        m = re.fullmatch(r"/api/quiz/([^/]+)/answer", path)
        if m:
            qs = parse_qs(urlparse(self.path).query)
            choice = (qs.get("choice") or [str(data.get("choice", ""))])[0]
            return self.send_json(quiz_answer(m.group(1), choice))

        m = re.fullmatch(r"/api/lab/([^/]+)/reset-spent", path)
        if m:
            if not get_lab(m.group(1)):
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            try:
                progress = progress_path(m.group(1))
            except ValueError:
                return self.send_json({"ok": False, "error": "实验 ID 无效"}, 400)
            with JSON_LOCK:
                p2 = read_progress(m.group(1))
                p2["spent"] = {}
                write_json(progress, p2)
            return self.send_json({"ok": True})

        if path == "/api/exam":
            raw_ids = data.get("lab_ids")
            if not isinstance(raw_ids, list):
                return self.send_json({"ok": False, "error": "lab_ids 必须是数组"}, 400)
            ids = [i for i in raw_ids if isinstance(i, str) and get_lab(i)]
            write_json(EXAM, {"labs": ids, "at": time.time()})
            return self.send_json(exam_view())

        if path == "/api/lab/generate":
            brief = str(data.get("brief") or "").strip()
            if len(brief) < 4:
                return self.send_json({"ok": False, "error": "多说两句，比如「练链路聚合和 VLAN 互通」"})
            if len(brief) > 4000:
                return self.send_json({"ok": False, "error": "需求描述不能超过 4000 个字符"}, 400)
            r = ailab.generate(brief)
            if not r.get("ok"):
                return self.send_json(r)
            lab = r["lab"]
            write_json(os.path.join(GEN_DIR, lab["id"] + ".json"), lab)
            return self.send_json({"ok": True, "id": lab["id"], "lab": public_lab(lab)})

        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "lab":
            lab = get_lab(parts[2])
            if not lab:
                return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
            action = parts[3] if len(parts) > 3 else ""
            if action == "interfaces":
                if "devices" in data:
                    return self.send_json(sample_interfaces(lab, data["devices"]))
                return self.send_json(interface_status(lab, data.get("device")))
            if action == "build":
                with lab_lock(lab["id"]):
                    try:
                        st, opened = build(lab)
                    except ValueError as exc:
                        return self.send_json({"ok": False, "error": str(exc)}, 400)
                    active = get_lab(lab["id"]) or lab
                # The saved state uses lab for the ID. The UI needs the full active lab here.
                return self.send_json({**st, "ok": True, "opened": opened,
                                       "lab": public_lab(active), "progress": read_progress(lab["id"])})
            if action == "reset":
                with lab_lock(lab["id"]):
                    try:
                        os.remove(state_path(lab["id"]))
                    except FileNotFoundError:
                        pass
                    if data.get("progress"):
                        try:
                            os.remove(progress_path(lab["id"]))
                        except FileNotFoundError:
                            pass
                return self.send_json({"ok": True})
            if action == "inject":
                return self.send_json(inject_lab(lab))
            if action == "start":
                try:
                    wait_t = max(10, int(data.get("timeout") or 150))
                except (TypeError, ValueError):
                    wait_t = 150
                return self.send_json({"ok": True, **start_all_devices(
                    lab_id=lab["id"], wait=data.get("wait", True),
                    click=data.get("click", False), timeout=wait_t)})
            if action == "begin":
                return self.send_json(start_attempt(lab))
            if action == "grade":
                return self.send_json(grade(lab))
            if action == "autoplay":
                if len(parts) > 4 and parts[4] == "status":
                    return self.send_json({"ok": True, **(JOBS.get(lab["id"]) or {"state": "idle"})})
                return self.send_json({"ok": True, **start_autoplay(lab["id"])})
            if action == "discover":
                return self.send_json(discover_ports(lab))
            if action == "save":
                return self.send_json(save_all(lab))
            if action == "delete":
                if lab.get("source") not in ("ai", "user") and not lab.get("sandbox"):
                    return self.send_json({"ok": False, "error": "内置实验不能删"})
                with lab_lock(lab["id"]):
                    for p in (resource_path(GEN_DIR, lab["id"]), state_path(lab["id"]),
                              progress_path(lab["id"]), hist_path(lab["id"]),
                              resource_path(WORK_DIR, lab["id"], ".topo")):
                        try:
                            os.remove(p)
                        except (OSError, ValueError):
                            pass
                    folder = studio.snapshots_dir(WORK_DIR, lab["id"])
                    if os.path.isdir(folder):
                        for name in os.listdir(folder):
                            try:
                                os.remove(os.path.join(folder, name))
                            except OSError:
                                pass
                        try:
                            os.rmdir(folder)
                        except OSError:
                            pass
                    JOBS.pop(lab["id"], None)
                return self.send_json({"ok": True})
            if action == "step" and len(parts) >= 6:
                if lab.get("mode") == "timed" and parts[5] != "check":
                    return self.send_json({"ok": False, "error": "模拟考只允许独立配置与分步检查"}, 400)
                step = next((s for s in lab["steps"] if s["id"] == parts[4]), None)
                if not step:
                    return self.send_json({"ok": False, "error": "没有这一步"}, 404)
                if parts[5] == "diagnose":
                    return self.send_json(diagnose(lab, step))
                if parts[5] == "diff":
                    return self.send_json(diff_step(lab, step))
                if parts[5] == "check":
                    return self.send_json(run_checks(lab, step))
                if parts[5] == "hint":
                    try:
                        level = int(data.get("level", 1))
                    except (TypeError, ValueError):
                        level = 1
                    hints = step.get("hints") or []
                    if not hints:
                        return self.send_json({"ok": True, "level": 0, "hint": "",
                                               "total": 0, "note": "这一步没有提示"})
                    level = max(1, min(min(3, len(hints)), level))
                    bump(lab["id"], step["id"], "hint", level)
                    return self.send_json({"ok": True, "level": level,
                                           "hint": hints[level - 1],
                                           "total": len(hints)})
                if parts[5] == "answer":
                    bump(lab["id"], step["id"], "answer")
                    return self.send_json({"ok": True, "answer": step.get("apply", {})})
                if parts[5] == "apply":
                    if (data.get("mode") or "") == "ai":
                        r = ai_apply(lab, step)
                    else:
                        r = apply_step(lab, step)
                        r["ai"] = False
                    # 只有真的下发成功（至少一台设备接受了命令）才记代做扣分
                    if r.get("ok") or any(x.get("ok") for x in r.get("report", []) or []):
                        bump(lab["id"], step["id"], "apply")
                    return self.send_json(r)
        return self.send_json({"ok": False, "error": "no route"}, 404)

    def handle_terminal(self):
        query = parse_qs(urlparse(self.path).query)
        token = (query.get("token") or [""])[0]
        if not self._origin_allowed() or not secrets.compare_digest(token, SESSION_TOKEN):
            return self.send_json({"ok": False, "error": "终端会话校验失败"}, 403)
        lab = get_lab((query.get("lab_id") or [""])[0])
        device = (query.get("device") or [""])[0]
        if not lab:
            return self.send_json({"ok": False, "error": "没有这个实验"}, 404)
        state = read_state(lab["id"])
        port = (state or {}).get("ports", {}).get(device)
        try:
            terminal_ws.serve(self, int(port or 0), lab["id"], device)
        except ValueError as exc:
            try:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            except OSError:
                pass
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def handle_chat(self, data):
        msgs, lab, step, question = _chat_messages(data)
        if not ai.cloud_allowed():
            return self.send_json({"ok": True, "local": True,
                                   "content": local_chat_answer(lab, step, question)})
        if not ai.ready():
            return self.send_json({"ok": False, "error": _ai_missing_key_message()})
        return self.send_json(ai.chat(msgs, timeout=120))

    def handle_chat_stream(self, data):
        msgs, lab, step, question = _chat_messages(data)
        if not ai.cloud_allowed():
            return self.send_json({"ok": True, "local": True,
                                   "content": local_chat_answer(lab, step, question)})
        if not ai.ready():
            return self.send_json({"ok": False, "error": _ai_missing_key_message()})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for delta in ai.chat_stream(msgs, timeout=120):
                payload = json.dumps({"text": delta}, ensure_ascii=False)
                self.wfile.write(f"event: delta\ndata: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
            self.wfile.write(b"event: done\ndata: {}\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as e:
            payload = json.dumps({"error": str(e)}, ensure_ascii=False)
            try:
                self.wfile.write(f"event: error\ndata: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

    def static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        if path == "/mini":
            path = "/mini.html"
        if path == "/kb":
            path = "/kb.html"
        if path == "/quiz":
            path = "/quiz.html"
        if path == "/course":
            path = "/course.html"
        if path == "/help":
            path = "/help.html"
        web_root = os.path.realpath(WEB_DIR)
        fp = os.path.realpath(os.path.join(web_root, path.lstrip("/")))
        try:
            inside = os.path.commonpath((web_root, fp)) == web_root
        except ValueError:
            inside = False
        if not inside or not os.path.isfile(fp):
            self.send_error(404)
            return
        ext = os.path.splitext(fp)[1]
        with open(fp, "rb") as f:
            b = f.read()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "connect-src 'self' ws://127.0.0.1:* ws://localhost:*; "
                         "frame-ancestors 'none'")
        if ext in (".html", ".js", ".css"):
            self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(b)


def main():
    global PORT
    try:
        created = local_config.ensure()
        print("已创建配置文件" if created else "配置文件", local_config.PATH)
    except OSError as exc:
        print(local_config.error_message(exc))
    base = int(os.environ.get("ENSP_LAB_PORT", "7317"))
    srv = None
    for p in range(base, base + 12):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            PORT = p
            break
        except OSError:
            continue
    if not srv:
        print(f"端口 {base}-{base+11} 都被占用了，换个端口再试")
        return
    print(f"网络实验陪练已启动： http://127.0.0.1:{PORT}")
    provider_status = ai.status()
    if not provider_status["cloud"]:
        print("实验助教已启用本地规则模式。")
    elif provider_status["configured"]:
        print(f"{provider_status['providerLabel']} 已配置")
    else:
        print("使用云端助教时，点击「实验助教」选择服务商并填写对应的 API Key。")
    try:
        with open(os.path.join(BASE, "app.pid"), "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    if not os.environ.get("ENSP_LAB_NO_OPEN"):
        threading.Timer(1.0, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
