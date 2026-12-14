import os
import shutil
import subprocess
import sys

import local_config

BASE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(BASE, "dist")
NAME = "网络实验陪练"
OUT = os.path.join(DIST, NAME)

COPY_APP = ["app.py", "ai.py", "ailab.py", "ensp_kit.py", "doctor.py", "local_config.py", "mcp_server.py",
            "vrp_security.py", "vrp_config.py", "learning.py", "studio.py", "terminal_ws.py",
            "gen_kb.py", "labs", "kb", "quiz", "web", "docs",
            "scripts/export_campus_lab.py", "scripts/verify_campus_lab.py"]
SKIP_LIB = {"test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3",
            "distutils", "pydoc_data", "site-packages", "turtledemo"}

LAUNCH = """@echo off
cd /d "%~dp0app"
start "" "%~dp0runtime\\pythonw.exe" app.py
exit
"""

CHECK = """@echo off
cd /d "%~dp0app"
chcp 65001 >nul
"%~dp0runtime\\python.exe" doctor.py
echo.
pause
"""

STOP = """@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
if exist "app\\app.pid" (
  set /p PID=<"app\\app.pid"
  if defined PID taskkill /PID !PID! /F >nul 2>&1
  del "app\\app.pid" >nul 2>&1
)
exit
"""

README = """网络实验陪练 · 绿色版

1. 完整解压后双击「启动.bat」，浏览器会自动打开界面。
2. 程序自动查找 eNSP 和 VirtualBox。若未找到，点击左上角「环境设置」，粘贴安装路径并保存。
3. 配置文件在 app\\config.json。首次启动或环境自检发现文件缺失时会自动创建，可在「环境设置」打开所在文件夹。
4. 双击「环境自检.bat」可以查看安装路径、版本和驱动状态。使用云端助教时，在「实验助教」中选择服务商并填写对应 API Key。
5. 双击「停止.bat」关闭服务。

需要自己装的东西：华为 eNSP（含 VirtualBox 5.2.x）。本程序不附带任何华为软件和镜像。

数据都在 app\\workspace 里，整个文件夹拷到别的电脑可以直接用。
"""


def size_of(p):
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def copy_runtime(src, dst):
    os.makedirs(dst, exist_ok=True)
    names = ["python.exe", "pythonw.exe", "vcruntime140.dll",
             "vcruntime140_1.dll", "python3.dll"]
    names.extend(f for f in os.listdir(src)
                 if f.lower().startswith("python3") and f.lower().endswith(".dll"))
    for f in dict.fromkeys(names):
        s = os.path.join(src, f)
        if os.path.exists(s):
            shutil.copy2(s, dst)
    lib_src, lib_dst = os.path.join(src, "Lib"), os.path.join(dst, "Lib")
    shutil.copytree(lib_src, lib_dst, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(*SKIP_LIB, "__pycache__", "*.pyc"))
    dll_src, dll_dst = os.path.join(src, "DLLs"), os.path.join(dst, "DLLs")
    shutil.copytree(dll_src, dll_dst, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("*.lib", "__pycache__"))


def main():
    os.makedirs(OUT, exist_ok=True)

    print("复制运行时…")
    copy_runtime(sys.base_prefix, os.path.join(OUT, "runtime"))

    print("复制程序…")
    app_dir = os.path.join(OUT, "app")
    os.makedirs(app_dir, exist_ok=True)
    for name in COPY_APP:
        s = os.path.join(BASE, name)
        d = os.path.join(app_dir, name)
        if os.path.isdir(s):
            shutil.copytree(s, d, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.topo",
                                                          "*.state.json", "*.progress.json"))
        elif os.path.exists(s):
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copy2(s, d)

    local_config.ensure(os.path.join(app_dir, "config.json"))
    os.makedirs(os.path.join(app_dir, "workspace", "hist"), exist_ok=True)

    manual = os.path.join(BASE, "使用手册.md")
    if os.path.exists(manual):
        shutil.copy2(manual, os.path.join(app_dir, "使用手册.md"))
        shutil.copy2(manual, os.path.join(OUT, "使用手册.md"))
    course = os.path.join(BASE, "course.json")
    if os.path.exists(course):
        shutil.copy2(course, os.path.join(app_dir, "course.json"))

    with open(os.path.join(OUT, "启动.bat"), "w", encoding="gbk", newline="\r\n") as f:
        f.write(LAUNCH)
    with open(os.path.join(OUT, "环境自检.bat"), "w", encoding="gbk", newline="\r\n") as f:
        f.write(CHECK)
    with open(os.path.join(OUT, "停止.bat"), "w", encoding="gbk", newline="\r\n") as f:
        f.write(STOP)
    with open(os.path.join(OUT, "使用说明.txt"), "w", encoding="gbk", newline="\r\n") as f:
        f.write(README)

    mb = size_of(OUT) / 1024 / 1024
    print(f"完成：{OUT}")
    print(f"体积：{mb:.1f} MB")


if __name__ == "__main__":
    main()
