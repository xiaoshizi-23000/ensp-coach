"""Export the screenshot lab as a native topology, command files and Coach package."""

import argparse
import io
import json
import re
import sys
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ensp_kit import MODELS, build_topo
from studio import validate_topology, zip_bytes
from vrp_security import clean_command, clean_plan


def _native_links(root):
    names = {dev.get("id"): dev.get("name") for dev in root.findall("./devices/dev")}
    for line in root.findall("./lines/line"):
        a, b = names[line.get("srcDeviceID")], names[line.get("destDeviceID")]
        for pair in line.findall("interfacePair"):
            yield (a, pair.get("srcIndex"), b, pair.get("tarIndex")), pair


def _saved_project(path, template):
    """Keep the native identities and startup files together, updating only the diagram."""
    xml = path.read_text(encoding="gb18030")
    root = ET.fromstring(re.sub(r"<\?xml[^>]+\?>", "", xml, count=1))
    layout = {dev.get("name"): dev for dev in template.findall("./devices/dev")}
    devices = root.findall("./devices/dev")
    if sorted(d.get("name", "") for d in devices) != sorted(layout):
        raise ValueError("保存的工程与实验设备清单不一致")
    files, ports, ids = {}, {}, set()
    for dev in devices:
        name, model = dev.get("name"), dev.get("model")
        original = layout[name]
        key = dev.get("id", "")
        if str(uuid.UUID(key)).upper() != key.upper() or key.upper() in ids:
            raise ValueError(f"{name} 设备 ID 无效或重复")
        ids.add(key.upper())
        if model != original.get("model"):
            raise ValueError(f"{name} 型号不一致")
        # eNSP appends IGMP options to the PC settings on save.
        settings = dict(re.findall(r"-(\w+)\s+(\S+)", dev.get("settings", "")))
        for field, value in re.findall(r"-(\w+)\s+(\S+)", original.get("settings", "")):
            if settings.get(field) != value:
                raise ValueError(f"{name} 参数 {field} 与实验不一致")
        for field in ("cx", "cy", "edit_left", "edit_top"):
            dev.set(field, original.get(field))
        if MODELS[model]["console"]:
            port = int(dev.get("com_port", 0))
            if not 1 <= port <= 65535 or port in ports.values():
                raise ValueError(f"{name} 的 console 端口无效或重复")
            ports[name] = port
        if model == "AP6050":
            files[key + "/"] = b""
            continue
        if model in ("PC", "STA", "Cellphone"):
            continue
        filename = {"S5700": "flash.efz", "Server": "PC.xml"}.get(model, "vrpcfg.zip")
        file = path.parent / key / filename
        if not file.is_file():
            raise ValueError(f"缺少 {name} 的 {filename}，请先保存设备和 eNSP 工程")
        data = file.read_bytes()
        if model == "Server":
            pc = ET.fromstring(data)
            if any(pc.findtext(".//" + k) != settings[k] for k in ("ipaddr", "ipmask", "gateway")):
                raise ValueError(f"{name} 的 PC.xml 地址不一致")
        else:
            # S5700 flash.efz contains the same embedded ZIP member as vrpcfg.zip.
            with zipfile.ZipFile(io.BytesIO(data)) as startup:
                cfg = startup.read("vrpcfg.cfg").decode("gb18030", "replace")
            if not re.search(rf"(?m)^\s*sysname\s+{re.escape(name)}\s*$", cfg):
                raise ValueError(f"{name} 启动配置的 sysname 不一致")
        files[f"{key}/{filename}"] = data

    links = dict(_native_links(template))
    for key, pair in _native_links(root):
        if key not in links:
            raise ValueError(f"保存的工程与实验接线不一致 {key}")
        for field, value in links.pop(key).items():
            if "BoundRect" in field or "Offset_" in field:
                pair.set(field, value)
    if links:
        raise ValueError("保存的工程缺少实验链路")
    tips = root.find("txttips")
    if tips is not None:
        root.remove(tips)
    root.append(template.find("txttips"))
    ET.indent(root, space="    ")
    updated = '<?xml version="1.0" encoding="UNICODE" ?>\n' + ET.tostring(root, encoding="unicode") + "\n"
    files["campus-comprehensive.topo"] = updated.replace("\n", "\r\n").encode("gb18030")
    return files, ports


def _verification_files(folder, lab):
    """Include only the lab's selected reports, logs and topology screenshot."""
    report = json.loads((folder / "cold-start/checks.json").read_text(encoding="utf-8"))
    recorded = [(row["dev"], row["cmd"]) for step in report["steps"] for row in step["results"]]
    expected = [(row["dev"], row["cmd"]) for step in lab["steps"] for row in step["check"]]
    if report["lab"] != lab["id"] or recorded != expected or not report["ok"] or (
            report["at"] != lab.get("verified", {}).get("at")):
        raise ValueError("冷启动验收记录与当前实验版本不一致")
    names = ["startup.json", "cold-start/topology.png"]
    for prefix in ("", "cold-start/"):
        names.extend(prefix + filename for filename in (
            "checks.json", "endpoints.json", "PC1.txt", "PC2.txt", "PC3.txt", "PC4.txt", "STA1.txt", "Cellphone1.txt"))
    return {"verification/" + name: (folder / name).read_bytes() for name in names}


def export_lab(output, base_port=2000, saved_topo=None, include_verification=False):
    source = ROOT / "labs" / "campus-comprehensive.json"
    lab = json.loads(source.read_text(encoding="utf-8"))
    _, _, errors = validate_topology(lab["devices"], lab["links"])
    if errors:
        raise ValueError("；".join(errors))
    by_name = {device["name"]: device for device in lab["devices"]}
    configs = {}
    for step in lab["steps"]:
        for name, commands in clean_plan(step.get("apply", {})).items():
            if commands and commands[0] == "system-view":
                configs.setdefault(name, []).extend(commands)
        for check in step.get("check", []):
            clean_command(check["cmd"], read_only=True)
            if not MODELS[by_name[check["dev"]]["model"]]["console"]:
                raise ValueError(f"检查设备 {check['dev']} 没有 console")

    xml, devices = build_topo(lab, base_port)
    parsed = ET.fromstring(re.sub(r"<\?xml[^>]+\?>", "", xml, count=1))
    output = Path(output)
    reports = _verification_files(output / "verification", lab) if include_verification else {}
    if saved_topo is not None:
        saved_topo = Path(saved_topo)
        if saved_topo.resolve() == (output / "campus-comprehensive.topo").resolve():
            raise ValueError("练习拓扑输出路径与已保存的工程相同，请另选 --out 目录")
        saved_files, saved_ports = _saved_project(saved_topo, parsed)
    output.mkdir(parents=True, exist_ok=True)
    with (output / "campus-comprehensive.topo").open("w", encoding="gb18030", newline="\r\n") as stream:
        stream.write(xml)
    (output / "lab.json").write_text(json.dumps(lab, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "campus-comprehensive.zip").write_bytes(zip_bytes(lab, []))
    commands_dir = output / "configs"
    commands_dir.mkdir(exist_ok=True)
    for name, commands in configs.items():
        (commands_dir / (name + ".txt")).write_text("\n".join(commands) + "\n", encoding="utf-8")
    (output / "README.md").write_text(
        (ROOT / "docs" / "campus-comprehensive.md").read_text(encoding="utf-8"), encoding="utf-8")
    manifest = {
        "lab": lab["id"],
        "devices": len(devices),
        "wired_links": len(lab["links"]),
        "steps": len(lab["steps"]),
        "checks": sum(len(step.get("check", [])) for step in lab["steps"]),
        "console_ports": {device["name"]: device["com_port"] for device in devices if device["com_port"]},
        "configuration_files": sorted(configs),
        "project": "practice",
        "lab_verification": lab.get("verified"),
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with zipfile.ZipFile(output / "campus-comprehensive-ensp.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for filename in ("campus-comprehensive.topo", "README.md", "manifest.json"):
            archive.write(output / filename, filename)
        for name in sorted(configs):
            archive.write(commands_dir / (name + ".txt"), "configs/" + name + ".txt")
        for filename, data in reports.items():
            archive.writestr(filename, data)
    if saved_topo is not None:
        saved_manifest = dict(manifest, project="configured", console_ports=saved_ports,
                              configuration_files=sorted(k for k in saved_files if "/" in k and not k.endswith("/")))
        with zipfile.ZipFile(output / "campus-comprehensive-configured.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            for filename, data in {**saved_files, **reports}.items():
                archive.writestr(filename, data)
            archive.write(output / "README.md", "README.md")
            archive.writestr("manifest.json", json.dumps(saved_manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "workspace" / "campus-comprehensive")
    parser.add_argument("--base-port", type=int, default=2000)
    parser.add_argument("--saved-topo", type=Path, help="Also package a saved eNSP project and its device directories")
    parser.add_argument("--include-verification", action="store_true", help="Bundle the matching reference reports in --out/verification")
    args = parser.parse_args()
    if not 1024 <= args.base_port <= 65526:
        parser.error("base port must be between 1024 and 65526")
    print(json.dumps(export_lab(args.out, args.base_port, args.saved_topo, args.include_verification),
                     ensure_ascii=False, indent=2))
