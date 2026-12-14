import os
import socket
import subprocess
import sys

import local_config

ENSP_HINTS = [
    r"C:\Program Files\Huawei\eNSP",
    r"C:\Program Files (x86)\Huawei\eNSP",
    r"D:\Program Files\Huawei\eNSP",
    r"D:\Huawei\eNSP",
    r"E:\Huawei\eNSP",
]
VBOX_HINTS = [
    r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe",
    r"C:\Program Files (x86)\Oracle\VirtualBox\VBoxManage.exe",
    r"D:\Program Files\Oracle\VirtualBox\VBoxManage.exe",
]


def _run(cmd, timeout=8):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return ((p.stdout or b"") + (p.stderr or b"")).decode("gbk", "replace").strip()
    except Exception as e:
        return f"<{e}>"


def installation_path(value, executable):
    """Accept a Windows 'Copy as path' value, a directory or the expected executable."""
    if not isinstance(value, str):
        return ""
    value = value.strip().strip('"').strip()
    if not value or "\0" in value:
        return ""
    path = os.path.normpath(os.path.expandvars(value))
    if not os.path.isabs(path):
        return ""
    if os.path.basename(path).lower() != executable.lower():
        path = os.path.join(path, executable)
    if not os.path.isfile(path):
        return ""
    return os.path.dirname(path) if executable == "eNSP_Client.exe" else path


def find_ensp(cfg=None):
    cfg = local_config.load() if cfg is None else cfg
    for value in [cfg.get("ensp_path"), *ENSP_HINTS]:
        path = installation_path(value, "eNSP_Client.exe")
        if path:
            return path
    return ""


def find_vbox(cfg=None):
    cfg = local_config.load() if cfg is None else cfg
    for value in [cfg.get("vbox_path"), *VBOX_HINTS]:
        path = installation_path(value, "VBoxManage.exe")
        if path:
            return path
    return ""


def ports_busy(lo=2000, hi=2010):
    busy = []
    for p in range(lo, hi + 1):
        s = socket.socket()
        s.settimeout(0.12)
        try:
            s.connect(("127.0.0.1", p))
            busy.append(p)
        except OSError:
            pass
        finally:
            s.close()
    return busy


def check_all():
    items = []
    try:
        cfg = local_config.read()
        items.append({"name": "配置文件", "ok": True, "value": local_config.PATH, "fix": ""})
    except (OSError, ValueError) as exc:
        cfg = {}
        items.append({"name": "配置文件", "ok": False, "value": local_config.PATH,
                      "fix": local_config.error_message(exc)})

    ensp = find_ensp(cfg)
    items.append({"name": "eNSP", "ok": bool(ensp), "value": ensp or "没找到",
                  "fix": "在陪练的「环境设置」粘贴 eNSP 安装目录，或在上方配置文件中填写 ensp_path。"})

    vbox = find_vbox(cfg)
    ver = _run([vbox, "--version"]) if vbox else ""
    if vbox and ver and not ver.startswith("5.2"):
        note = f"{ver}（eNSP 配套的是 5.2.x，6 以上 AR/USG 常起不来）"
    else:
        note = ver or ("没找到" if not vbox else "版本读不到")
    items.append({"name": "VirtualBox", "ok": bool(vbox) and ver.startswith("5.2"), "value": note,
                  "fix": "确认 VirtualBox 为 5.2.x，在「环境设置」粘贴 VBoxManage.exe 路径，或填写 vbox_path。"})

    if vbox and ver.startswith("5.2"):
        drv = _run(["sc.exe", "query", "VBoxDrv"])
        sup = _run(["sc.exe", "query", "VBoxSup"])
        has_drv = "RUNNING" in drv
        has_sup = "RUNNING" in sup
        driver_ok = has_drv and not has_sup
        if driver_ok:
            driver_note = "VBoxDrv 5.2 驱动运行正常"
        elif has_sup:
            driver_note = "检测到 VBoxSup 驱动但 VBoxDrv 未运行（VirtualBox 5/7 驱动混装）"
        else:
            driver_note = "VBoxDrv 未运行"
        items.append({
            "name": "VBox 驱动",
            "ok": driver_ok,
            "value": driver_note,
            "fix": "备份 .topo 后卸载现有的 VirtualBox 5/7 驱动残留，重启，再安装 VirtualBox 5.2.44；"
                   "不要在现代 VirtualBox 上直接叠加安装旧版",
        })

    hyper = _run(["bcdedit", "/enum", "{current}"])
    on = "hypervisorlaunchtype" in hyper.lower() and "auto" in hyper.lower().split("hypervisorlaunchtype")[-1][:20]
    items.append({"name": "Hyper-V", "ok": not on, "value": "开着" if on else "关着",
                  "fix": "关掉 Hyper-V 和内核隔离，否则和 VirtualBox 抢 VT-x，AR 会报 raw-mode"})

    busy = ports_busy()
    items.append({"name": "console 端口", "ok": not busy, "value": f"被占用 {busy}" if busy else "2000-2010 空闲",
                  "fix": "已启动的实验会占用控制台端口。陪练新建拓扑时会自动避开这些端口。"})

    return items


def main():
    try:
        if local_config.ensure():
            print("首次运行，已创建配置文件", local_config.PATH)
    except OSError as exc:
        print(local_config.error_message(exc))
        return 1
    items = check_all()
    print("=" * 56)
    print(" eNSP 实验环境自检")
    print("=" * 56)
    for it in items:
        print(f"[{'OK ' if it['ok'] else '!! '}] {it['name']:<12}{it['value']}")
        if not it["ok"]:
            print(f"      -> {it['fix']}")
    ok = all(i["ok"] for i in items)
    print("-" * 56)
    print("环境可用，可以开始搭实验。" if ok else "请查看标有 !! 的项目。安装路径可以在陪练的「环境设置」中修改。")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
