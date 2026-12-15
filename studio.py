import base64
import hashlib
import io
import ipaddress
import json
import math
import os
import re
import time
import uuid
import zipfile

from ensp_kit import ENDPOINT_MODELS, MODELS, PAGER_ERASE, WIRELESS_MODELS, layout, port_index
from vrp_config import build_expected, compare_config, normalize_line, parse_config
from vrp_security import clean_command, clean_plan, resource_path, safe_id

SCHEMA_VERSION = 1
MAX_DEVICES = 32
MAX_LINKS = 64
MAX_SNAPSHOTS = 30
MAX_SNAPSHOT_BYTES = 1024 * 1024
MAX_IMPORT_BYTES = 4 * 1024 * 1024
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,15}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _ports_for(model):
    # Native projects built here use Copper lines. Serial interfaces require
    # different boards and cables and cannot be allocated to these links.
    if model == "AR1220":
        return [f"GE0/0/{i}" for i in range(2)] + [f"Ethernet0/0/{i}" for i in range(8)]
    if model == "AR2220":
        return [f"GE0/0/{i}" for i in range(3)]
    if model == "S5700":
        return [f"GE0/0/{i}" for i in range(1, 25)]
    if model == "S3700":
        return [f"Ethernet0/0/{i}" for i in range(1, 23)] + [f"GE0/0/{i}" for i in range(1, 3)]
    if model == "PC":
        return ["GE0/0/0"]
    if model == "AC6005":
        return [f"GE0/0/{i}" for i in range(1, 9)]
    if model == "AP6050":
        return ["GE0/0/0", "GE0/0/1"]
    if model == "Server":
        return ["Ethernet0/0/0"]
    return []


def topology_hash(lab):
    devices = []
    for device in sorted(lab.get("devices") or [], key=lambda item: item.get("name", "")):
        default_ip = "0.0.0.0" if device.get("model") in WIRELESS_MODELS else ""
        entry = {
            "name": device.get("name", ""),
            "model": device.get("model", ""),
            "ip": device.get("ip") or default_ip,
            "mask": device.get("mask") or default_ip,
            "gateway": device.get("gateway") or default_ip,
        }
        for key in ("mac", "serial"):
            if device.get(key):
                entry[key] = (str(device[key]).upper().replace(":", "-")
                              if key == "mac" else device[key])
        devices.append(entry)
    links = []
    for link in lab.get("links") or []:
        endpoints = sorted([
            (link.get("a", ""), link.get("aPort", "")),
            (link.get("b", ""), link.get("bPort", "")),
        ])
        links.append(endpoints)
    links.sort()
    payload = {
        "variant": lab.get("variant_id", "") or "",
        "devices": devices,
        "links": links,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _bounded_int(value, default, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(int(number), high))


def capabilities():
    labels = {"AR1220": "AR1220 路由器", "AR2220": "AR2220 路由器",
              "S5700": "S5700 交换机", "S3700": "S3700 交换机", "PC": "PC 终端",
              "AC6005": "AC6005 无线控制器", "AP6050": "AP6050 无线接入点",
              "STA": "STA 无线笔记本", "Cellphone": "Cellphone 手机", "Server": "Server 服务器"}
    return [{"model": model, "label": labels.get(model, model),
             "console": bool(spec.get("console")), "ports": _ports_for(model),
             "pc": model == "PC", "endpoint": model in ENDPOINT_MODELS,
             "wireless": model in WIRELESS_MODELS} for model, spec in MODELS.items()]


def interface_sample(model, output):
    """Use physical Ethernet rows only. Missing or unrecognized rows stay unknown."""
    ports = _ports_for(model)
    rows = {}
    for line in strip_terminal(output).splitlines():
        match = re.match(r"^\s*((?:GigabitEthernet|GE|Ethernet|Eth)\d+(?:/\d+){1,2})\s+"
                         r"(\*?down|up)(?:\(\w+\))?\s+(down|up)(?:\(\w+\))?(?:\s|$)", line, re.I)
        if not match:
            continue
        interface, phy, protocol = match.groups()
        try:
            name = ports[port_index(model, interface)]
        except (ValueError, IndexError):
            continue
        rows[name] = {"phy": phy.lower(), "protocol": protocol.lower()}
    return rows


def spanning_tree_sample(model, output):
    """Read CIST physical port state, never substitute another MST instance."""
    ports = _ports_for(model)
    rows = {}
    for line in strip_terminal(output).splitlines():
        match = re.match(r"^\s*0\s+((?:GigabitEthernet|GE|Ethernet|Eth)\d+(?:/\d+){1,2})\s+"
                         r"(ROOT|DESI(?:GNATED)?|ALTE(?:RNATE)?|BACK(?:UP)?|MAST(?:ER)?)\s+"
                         r"(DISCARDING|LEARNING|FORWARDING|BLOCKING)(?:\s|$)", line, re.I)
        if not match:
            continue
        interface, role, state = match.groups()
        try:
            port = ports[port_index(model, interface)]
        except (ValueError, IndexError):
            continue
        rows[port] = {"role": role.upper()[:4], "stp": state.upper()}
    return rows


def _coord(value, default):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    return int(max(0, min(value, 3000)))


def validate_topology(devices, links):
    errors = []
    if not isinstance(devices, list) or not (1 <= len(devices) <= MAX_DEVICES):
        return None, None, [f"设备数量必须是 1 到 {MAX_DEVICES} 台"]
    if not isinstance(links, list):
        return None, None, ["链路必须是数组"]
    if len(links) > MAX_LINKS:
        return None, None, [f"链路不能超过 {MAX_LINKS} 条"]

    cleaned_devices = []
    names = set()
    by_name = {}
    used_ports = {}
    for index, item in enumerate(devices):
        if not isinstance(item, dict):
            errors.append(f"第 {index + 1} 台设备不是对象")
            continue
        name = str(item.get("name") or "").strip()
        model = str(item.get("model") or "")
        if not NAME_RE.fullmatch(name):
            errors.append(f"设备名「{name}」无效，只能使用字母开头的 1-16 位字母、数字、_、-")
            continue
        if name in names:
            errors.append(f"设备名重复：{name}")
            continue
        if model not in MODELS:
            errors.append(f"{name} 的型号 {model or '空'} 不支持")
            continue
        device = {"name": name, "model": model,
                  "x": _coord(item.get("x"), None), "y": _coord(item.get("y"), None)}
        if model in ENDPOINT_MODELS:
            default = "0.0.0.0" if model in WIRELESS_MODELS else ""
            ip = str(item.get("ip") or default).strip()
            mask = str(item.get("mask") or default).strip()
            gateway = str(item.get("gateway") or default).strip()
            try:
                ipaddress.IPv4Address(ip)
                mask = str(ipaddress.IPv4Network("0.0.0.0/" + mask).netmask)
                ipaddress.IPv4Address(gateway)
            except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, ValueError):
                errors.append(f"{name} 的 IP、掩码或网关无效")
            device.update({"ip": ip, "mask": mask, "gateway": gateway})
        if item.get("mac"):
            mac = str(item["mac"]).upper().replace(":", "-")
            if not re.fullmatch(r"(?:[0-9A-F]{2}-){5}[0-9A-F]{2}", mac):
                errors.append(f"{name} 的 MAC 地址无效，请使用 00-E0-FC-40-00-01 格式")
            else:
                device["mac"] = mac
        if model == "AP6050" and item.get("serial"):
            serial = str(item["serial"])
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", serial):
                errors.append(f"{name} 的 AP 序列号无效")
            else:
                device["serial"] = serial
        names.add(name)
        by_name[name] = device
        cleaned_devices.append(device)

    # Reserve all explicit choices first, even if the user put an automatic
    # link earlier in the file. Port aliases refer to the same native index.
    cleaned_links = []
    for index, item in enumerate(links):
        if not isinstance(item, dict):
            errors.append(f"第 {index + 1} 条链路不是对象")
            continue
        a, b = str(item.get("a") or ""), str(item.get("b") or "")
        if a not in by_name or b not in by_name:
            errors.append(f"第 {index + 1} 条链路引用了不存在的设备")
            continue
        if a == b:
            errors.append(f"第 {index + 1} 条链路不能连接设备自身")
            continue
        link = {"a": a, "b": b}
        cleaned_links.append(link)
        for side, port_key in (("a", "aPort"), ("b", "bPort")):
            dev_name = link[side]
            model = by_name[dev_name]["model"]
            raw = item.get(port_key)
            if raw is None or raw == "":
                continue
            requested = str(raw).strip()
            try:
                if type(raw) is int and 0 <= raw < len(_ports_for(model)):
                    requested = _ports_for(model)[raw]
                port_index_value = port_index(model, requested)
            except ValueError:
                errors.append(f"{dev_name} 没有接口 {requested}")
                continue
            if requested.lower().startswith('serial'):
                errors.append(f"{dev_name} 的 {requested} 是串行接口，铜缆需要以太网接口")
                continue
            used = used_ports.setdefault(dev_name, set())
            if port_index_value in used:
                errors.append(f"{dev_name} 的接口 {requested} 已被占用")
                continue
            used.add(port_index_value)
            link[port_key] = requested
    if errors:
        return cleaned_devices, [], errors[:20]
    for link in cleaned_links:
        for side in ("a", "b"):
            key = side + "Port"
            if key in link:
                continue
            name = link[side]
            model = by_name[name]["model"]
            used = used_ports.setdefault(name, set())
            for candidate in _ports_for(model):
                index = port_index(model, candidate)
                if index not in used:
                    used.add(index)
                    link[key] = candidate
                    break
            else:
                errors.append(f"{name} 没有空闲以太网接口")
    layout(cleaned_devices, cleaned_links)
    return cleaned_devices, cleaned_links, errors[:20]


def inspect_topology(devices, links):
    """Return actionable design findings separately from hard validation errors."""
    cleaned_devices, cleaned_links, errors = validate_topology(devices, links)
    if errors:
        return {"ok": False, "errors": errors, "warnings": [], "devices": [], "links": [],
                "summary": {"devices": len(devices) if isinstance(devices, list) else 0,
                            "links": len(links) if isinstance(links, list) else 0,
                            "ports": 0, "spare_ports": 0, "components": 0}}

    names = [device["name"] for device in cleaned_devices if device["model"] not in WIRELESS_MODELS]
    parent = {name: name for name in names}

    def root(name):
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    for link in cleaned_links:
        a, b = root(link["a"]), root(link["b"])
        if a != b:
            parent[b] = a
    components = len({root(name) for name in names}) if names else 0
    incidence = {name: 0 for name in names}
    for link in cleaned_links:
        incidence[link["a"]] += 1
        incidence[link["b"]] += 1
    endpoints = {item["name"] for item in cleaned_devices
                 if item["model"] in ENDPOINT_MODELS and item["model"] not in WIRELESS_MODELS}
    addresses = {}
    warnings = []
    for device in cleaned_devices:
        address = device.get("ip", "")
        if address and address != "0.0.0.0":
            addresses.setdefault(address, []).append(device["name"])
        gateway = device.get("gateway", "")
        mask = device.get("mask", "")
        if address and address != "0.0.0.0" and gateway and gateway != "0.0.0.0":
            try:
                if ipaddress.IPv4Interface(f"{address}/{mask}").network \
                        != ipaddress.IPv4Interface(f"{gateway}/{mask}").network:
                    warnings.append({"code": "gateway-outside-subnet", "devices": [device["name"]],
                                     "message": f"{device['name']} 的网关 {gateway} 不在本机网段内。"})
            except ValueError:
                pass
        if device["name"] in endpoints and not incidence[device["name"]]:
            warnings.append({"code": "unconnected-endpoint", "devices": [device["name"]],
                             "message": f"{device['name']} 还没有接入任何有线链路。"})
    for address, owners in addresses.items():
        if len(owners) > 1:
            warnings.append({"code": "duplicate-address", "devices": owners,
                             "message": f"{address} 同时分配给 {', '.join(owners)}。"})
    if components > 1:
        groups = {}
        for name in names:
            groups.setdefault(root(name), []).append(name)
        isolated = next((group for group in groups.values() if len(group) == 1), None)
        warnings.append({"code": "disconnected-topology", "devices": isolated or [],
                         "message": f"拓扑分成 {components} 个独立部分，有线链路不能跨部分通信。"})
    spare = sum(len(_ports_for(d["model"])) for d in cleaned_devices) - 2 * len(cleaned_links)
    return {"ok": True, "errors": [], "warnings": warnings,
            "devices": cleaned_devices, "links": cleaned_links,
            "summary": {"devices": len(cleaned_devices), "links": len(cleaned_links),
                        "ports": len(cleaned_links) * 2, "spare_ports": spare,
                        "components": components}}


def _text(value, limit):
    return str(value or "").strip()[:limit]


def _annotations(items):
    return [{"text": _text(tip.get("text"), 500),
             "x": _coord(tip.get("x"), 100), "y": _coord(tip.get("y"), 60),
             "w": _bounded_int(tip.get("w"), 220, 20, 1200)}
            for tip in (items if isinstance(items, list) else [])[:30]
            if isinstance(tip, dict) and tip.get("text")]


def build_sandbox_lab(payload, existing=None):
    if not isinstance(payload, dict):
        raise ValueError("实验数据必须是对象")
    title = _text(payload.get("title"), 40)
    if len(title) < 2:
        raise ValueError("实验名至少 2 个字")
    devices, links, errors = validate_topology(payload.get("devices"), payload.get("links"))
    if errors:
        raise ValueError("；".join(errors))
    sandbox_step = {
        "id": "s1",
        "title": "自由拓扑实验",
        "brief": "这是一张自定义沙箱拓扑，不计分。用 Web 终端或 eNSP 配置设备。",
        "why": "先把拓扑和设备状态跑通，再把它扩展成检查点实验。",
        "hints": [],
        "check": [],
        "apply": {},
    }
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    can_update = bool(existing and existing.get("sandbox") and existing.get("source") in ("user", "ai"))
    lab_id = existing.get("id") if can_update else "user-" + uuid.uuid4().hex[:8]
    lab = {
        "id": safe_id(lab_id),
        "title": title,
        "subtitle": _text(payload.get("subtitle") or "自定义拓扑沙箱", 120),
        "level": _text(payload.get("level") or "入门", 12),
        "minutes": _bounded_int(payload.get("minutes"), 20, 1, 600),
        "tags": ["自定义", "沙箱"],
        "intro": "浏览器创建的自定义拓扑。设备启动后可用 Web 终端配置，也可使用快照保存状态。",
        "devices": devices,
        "links": links,
        "steps": [sandbox_step],
        "sandbox": True,
        "source": "user",
        "mode": "sandbox",
        "createdAt": (existing or {}).get("createdAt") or now,
        "updatedAt": now,
        "txttips": _annotations(payload.get("txttips", (existing or {}).get("txttips"))),
    }
    return lab


def sanitize_checks(items, names):
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 30:
        raise ValueError("检查点格式无效或数量过多")
    out = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("检查点必须是对象")
        dev = str(item.get("dev") or "")
        if dev not in names:
            raise ValueError(f"检查点引用了不存在的设备 {dev}")
        cmd = clean_command(item.get("cmd"), read_only=True)
        clean = {"dev": dev, "cmd": cmd}
        if ("expect" in item) == ("expect_any" in item):
            raise ValueError("检查点须提供 expect 或 expect_any 中的一项")
        key = "expect" if "expect" in item else "expect_any"
        values = item[key]
        if isinstance(values, list):
            if not 1 <= len(values) <= 30 or not all(isinstance(x, str) and x.strip() and len(x) <= 500 for x in values):
                raise ValueError(f"{key} 须为非空字符串数组")
            clean[key] = [x.strip() for x in values]
        elif key == "expect" and isinstance(values, str) and values.strip() and len(values) <= 1000:
            clean[key] = values.strip()
        else:
            raise ValueError(f"{key} 的期望值为空或格式无效")
        if "same_line" in item:
            if not isinstance(item["same_line"], bool) or "expect" not in clean:
                raise ValueError("same_line 只能与 expect 配合使用，且须为布尔值")
            clean["same_line"] = item["same_line"]
        if "absent" in item:
            values = item["absent"]
            if ("expect" not in clean or not isinstance(values, list) or not 1 <= len(values) <= 30
                    or not all(isinstance(x, str) and x.strip() and len(x) <= 500 for x in values)):
                raise ValueError("absent 须为非空字符串数组，并配合 expect 核对正向结果")
            clean["absent"] = [x.strip() for x in values]
        for key, low, high in (("timeout", 1, 300), ("attempts", 1, 6), ("retry_wait", 0, 15)):
            if key in item:
                clean[key] = _bounded_int(item[key], 3, low, high)
        out.append(clean)
    return out


def _sanitize_plan(plan, names):
    cleaned = clean_plan(plan or {})
    unknown = sorted(set(cleaned) - set(names))
    if unknown:
        raise ValueError("命令计划引用了不存在的设备：" + "、".join(unknown))
    return cleaned


def _sanitize_steps(steps, names):
    if not isinstance(steps, list) or not (1 <= len(steps) <= 20):
        raise ValueError("步骤数量必须是 1 到 20")
    out = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError("步骤必须是对象")
        clean = {
            "id": f"s{index + 1}",
            "title": _text(step.get("title") or f"第 {index + 1} 步", 120),
            "brief": _text(step.get("brief"), 2000),
            "why": _text(step.get("why"), 3000),
            "hints": [_text(x, 5000) for x in (step.get("hints") or []) if str(x)][:10],
            "check": sanitize_checks(step.get("check"), names),
            "keep": sanitize_checks(step.get("keep"), names),
            "apply": _sanitize_plan(step.get("apply"), names),
        }
        if step.get("transient") is True:
            clean["transient"] = True
        if "points" in step:
            if type(step["points"]) is not int or not 1 <= step["points"] <= 100:
                raise ValueError("步骤分值必须是 1 到 100 的整数")
            clean["points"] = step["points"]
        out.append(clean)
    if any("points" in s for s in out) and (not all("points" in s for s in out)
                                           or sum(s["points"] for s in out) != 100):
        raise ValueError("请为每一步设置分值，合计应为 100 分")
    return out


def sanitize_import_lab(data):
    if not isinstance(data, dict):
        raise ValueError("lab.json 必须是对象")
    devices, links, errors = validate_topology(data.get("devices"), data.get("links"))
    if errors:
        raise ValueError("；".join(errors))
    names = {d["name"] for d in devices}
    steps = _sanitize_steps(data.get("steps"), names)
    lab = {
        "id": "import-" + uuid.uuid4().hex[:8],
        "title": _text(data.get("title") or "导入实验", 40) or "导入实验",
        "subtitle": _text(data.get("subtitle"), 120),
        "level": _text(data.get("level") or "入门", 12),
        "minutes": _bounded_int(data.get("minutes"), 20, 1, 600),
        "tags": [_text(x, 30) for x in (data.get("tags") or []) if str(x)][:8],
        "intro": _text(data.get("intro"), 4000),
        "symptom": _text(data.get("symptom"), 2000),
        "devices": devices,
        "links": links,
        "steps": steps,
        "mode": ("troubleshoot" if data.get("mode") == "troubleshoot" else
                 "timed" if data.get("mode") == "timed" else
                 "sandbox" if data.get("sandbox") or data.get("mode") == "sandbox" else ""),
        "variant_id": _text(data.get("variant_id"), 80),
        "variant_title": _text(data.get("variant_title"), 120),
        "sandbox": bool(data.get("sandbox") or data.get("mode") == "sandbox"),
        "source": "user",
        "txttips": _annotations(data.get("txttips")),
        "importedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if lab["mode"] == "troubleshoot":
        try:
            lab["base"] = _sanitize_plan(data.get("base"), names)
            lab["inject"] = _sanitize_plan(data.get("inject"), names)
        except ValueError as exc:
            raise ValueError("故障注入配置无效：" + str(exc))
        if data.get("verify_baseline") is True:
            if not lab["base"] or not lab["inject"] or not steps[-1]["check"] or not steps[-1]["keep"]:
                raise ValueError("布置故障前需提供基础配置、故障命令及末步的业务和保护检查")
            lab["verify_baseline"] = True
    return lab


def validate_snapshot(obj, lab, require_topology=True):
    if not isinstance(obj, dict):
        raise ValueError("快照格式无效")
    expected = {d["name"]: d["model"] for d in lab.get("devices", [])
                if MODELS.get(d.get("model"), {}).get("console")}
    configs = obj.get("devices")
    if not isinstance(configs, dict) or not configs:
        raise ValueError("快照没有设备配置")
    provided = set(configs)
    missing = sorted(set(expected) - provided)
    extra = sorted(provided - set(expected))
    if missing or extra:
        detail = []
        if missing:
            detail.append("缺少 " + "、".join(missing))
        if extra:
            detail.append("多出 " + "、".join(extra))
        raise ValueError("快照设备与当前拓扑不一致：" + "；".join(detail))
    if require_topology:
        stored_hash = str(obj.get("topologyHash") or "")
        if not stored_hash:
            raise ValueError("旧快照没有拓扑绑定信息，请重新创建快照")
        if stored_hash != topology_hash(lab):
            raise ValueError("快照的拓扑、设备型号或故障变体与当前实验不一致")
    clean = {}
    for name, value in configs.items():
        if isinstance(value, dict):
            text = value.get("config", "")
            stored_model = str(value.get("model") or "")
            if stored_model and stored_model != expected[name]:
                raise ValueError(f"{name} 的型号已从 {stored_model} 变为 {expected[name]}")
        else:
            text = value
        text = str(text)
        if len(text.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
            raise ValueError(f"{name} 的配置超过 1MB")
        clean[name] = {"model": expected[name], "config": text}
    return clean


def zip_bytes(lab, snapshots):
    buf = io.BytesIO()
    current_hash = topology_hash(lab)
    snapshots = [item for item in snapshots
                 if isinstance(item, dict) and item.get("topologyHash") == current_hash]
    manifest = {
        "format": "ensp-coach-sandbox",
        "schemaVersion": SCHEMA_VERSION,
        "exportedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "labId": lab.get("id"),
        "title": lab.get("title"),
        "snapshotCount": len(snapshots),
    }
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("lab.json", json.dumps(lab, ensure_ascii=False, indent=2))
        zf.writestr("README.txt",
                    "网络实验陪练沙箱包\n\n"
                    "导入后设备需要重新启动。快照和配置可能包含口令等敏感信息，请勿公开分享。\n")
        for item in snapshots[:MAX_SNAPSHOTS]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            try:
                snapshot_id = safe_id(item["id"])
            except ValueError:
                continue
            zf.writestr("snapshots/" + snapshot_id + ".json",
                        json.dumps(item, ensure_ascii=False, indent=2))
    return buf.getvalue()


def read_import_package(data):
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("沙箱文件为空")
    if len(data) > MAX_IMPORT_BYTES:
        raise ValueError("沙箱文件超过 4MB")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return _read_import_zip(zf)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ValueError("不是有效或未加密的 ZIP 沙箱包") from exc


def _read_import_zip(zf):
    names = zf.namelist()
    if len(names) > 64:
        raise ValueError("沙箱文件条目过多")
    if len(names) != len(set(names)):
        raise ValueError("沙箱包含重复条目")
    total = 0
    for info in zf.infolist():
        normalized = info.filename.replace("\\", "/")
        if normalized.startswith("/") or ".." in normalized.split("/") or info.is_dir():
            raise ValueError("沙箱包含非法路径")
        total += info.file_size
        if info.file_size > MAX_IMPORT_BYTES or total > MAX_IMPORT_BYTES * 2:
            raise ValueError("沙箱解压后过大")
    try:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("沙箱缺少有效的 manifest.json") from exc
    if (not isinstance(manifest, dict)
            or manifest.get("format") != "ensp-coach-sandbox"
            or manifest.get("schemaVersion") != SCHEMA_VERSION):
        raise ValueError("沙箱版本或格式不受支持")
    try:
        lab_data = json.loads(zf.read("lab.json").decode("utf-8"))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("沙箱缺少有效的 lab.json") from exc
    lab = sanitize_import_lab(lab_data)
    snapshots = []
    snapshot_ids = set()
    for name in names:
        if not re.fullmatch(r"snapshots/[A-Za-z0-9_-]{1,128}\.json", name):
            continue
        try:
            item = json.loads(zf.read(name).decode("utf-8"))
            clean = validate_snapshot(item, lab)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"沙箱快照 {name} 无效：{exc}") from exc
        snapshot_id = safe_id(item.get("id") or os.path.splitext(os.path.basename(name))[0])
        if snapshot_id in snapshot_ids:
            raise ValueError("沙箱包含重复快照 ID")
        snapshot_ids.add(snapshot_id)
        try:
            snapshot_at = float(item.get("at") or time.time())
        except (TypeError, ValueError, OverflowError):
            snapshot_at = time.time()
        if not math.isfinite(snapshot_at):
            snapshot_at = time.time()
        snapshots.append({
            "schemaVersion": SCHEMA_VERSION,
            "id": snapshot_id,
            "label": _text(item.get("label") or "导入快照", 80),
            "at": snapshot_at,
            "variant": _text(item.get("variant"), 80),
            "topologyHash": item.get("topologyHash", ""),
            "devices": clean,
        })
    return lab, snapshots[:MAX_SNAPSHOTS]


def encode_base64(data):
    return base64.b64encode(data).decode("ascii")


def decode_base64(text):
    try:
        return base64.b64decode(text, validate=True)
    except Exception as exc:
        raise ValueError("沙箱文件编码无效") from exc


def snapshots_dir(work_dir, lab_id):
    return os.path.join(work_dir, "snapshots", safe_id(lab_id))


def snapshot_path(work_dir, lab_id, snapshot_id):
    return resource_path(snapshots_dir(work_dir, lab_id), snapshot_id)


def save_snapshot(work_dir, lab, configs, label="", variant="", protect_ids=None):
    clean = validate_snapshot({"devices": configs}, lab, require_topology=False)
    snapshot_id = "snap-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    item = {
        "schemaVersion": SCHEMA_VERSION,
        "id": snapshot_id,
        "label": _text(label or "手动快照", 80),
        "at": time.time(),
        "variant": _text(variant or lab.get("variant_id", ""), 80),
        "topologyHash": topology_hash(lab),
        "devices": clean,
    }
    folder = snapshots_dir(work_dir, lab["id"])
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, snapshot_id + ".json")
    temp = target + f".{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(item, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    protected = set()
    for value in protect_ids or []:
        try:
            protected.add(os.path.realpath(snapshot_path(work_dir, lab["id"], value)))
        except ValueError:
            continue
    _prune_snapshots(folder, protected)
    return item


def _prune_snapshots(folder, protected=None):
    protected = protected or set()
    files = [os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".json")]
    if len(files) <= MAX_SNAPSHOTS:
        return
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    removable = [path for path in files if os.path.realpath(path) not in protected]
    for path in removable[MAX_SNAPSHOTS - len(protected):]:
        try:
            os.remove(path)
        except OSError:
            pass


def load_snapshot(work_dir, lab_id, snapshot_id):
    path = snapshot_path(work_dir, lab_id, snapshot_id)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def list_snapshots(work_dir, lab_id):
    folder = snapshots_dir(work_dir, lab_id)
    if not os.path.isdir(folder):
        return []
    out = []
    for name in os.listdir(folder):
        if not name.endswith(".json"):
            continue
        try:
            item = load_snapshot(work_dir, lab_id, name[:-5])
        except ValueError:
            continue
        if not item:
            continue
        out.append({
            "id": item.get("id", ""),
            "label": item.get("label", ""),
            "at": item.get("at", 0),
            "variant": item.get("variant", ""),
            "topologyHash": item.get("topologyHash", ""),
            "devices": len(item.get("devices") or {}),
        })
    out.sort(key=lambda x: x.get("at", 0), reverse=True)
    return out


def delete_snapshot(work_dir, lab_id, snapshot_id):
    path = snapshot_path(work_dir, lab_id, snapshot_id)
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return False


def strip_terminal(text):
    text = ANSI_RE.sub("", PAGER_ERASE.sub("", str(text or "")))
    text = CONTROL_RE.sub("", text.replace("\r", ""))
    return text.replace("\b", "")


VIEW_HEADER_RE = re.compile(
    r"^(?:interface\s+\S+|ospf\s+\d+(?:\s+router-id\s+\S+)?|bgp\s+\d+|isis(?:\s+\d+)?|"
    r"rip(?:\s+\d+)?|acl\s+\S+|vlan\s+\d+|area\s+\S+|ipv4-family(?:\s+\S+)?|"
    r"ip\s+vpn-instance\s+\S+|ip\s+pool\s+\S+|aaa|route-policy\s+\S+|user-interface\s+\S+|"
    r"nat\s+address-group\s+\S+|key-chain\s+\S+|"
    r"firewall\s+zone\s+\S+|wlan\s+ac|[\w-]+-profile\s+name\s+\S+|ap-group\s+name\s+\S+|"
    r"ap-id\s+\d+|radio\s+\d+|"
    r"traffic\s+(?:classifier|behavior|policy)\s+\S+|qos\s+policy\s+\S+)(?:\s|$)",
    re.I,
)
EXACT_VIEW_HEADERS = {"segment-routing", "wlan"}
RESTORE_SKIP_RE = re.compile(
    r"^(?:\[[A-Z0-9]{6,}\]|board\s+add\b|portal\s+local-server\s+load\b|"
    r"drop\s+illegal-mac\b|set\s+cpu-usage\b)", re.I)
OPTIONAL_RESTORE_RE = re.compile(
    r"^(?:snmp-agent$|clock\s+timezone\b|wlan\s+ac$|firewall\s+zone\b|priority\s+\d+\b)",
    re.I)
BENIGN_RESTORE_RE = re.compile(r"already exists|The configuration has been", re.I)


def restore_issue_is_warning(command, issue):
    return bool(OPTIONAL_RESTORE_RE.match(command) or BENIGN_RESTORE_RE.search(issue))


def _config_lines(text):
    text = strip_terminal(text)
    lines = text.splitlines()
    if lines and "display current-configuration" in lines[0]:
        lines = lines[1:]
    if lines and re.fullmatch(r"[<\[].{0,60}[>\]]", lines[-1].strip()):
        lines = lines[:-1]
    out = []
    for line in lines:
        value = line.strip()
        if not value or value == "!":
            continue
        if re.match(r"^(?:Info|Warning|Error):", value, re.I):
            continue
        if value.startswith("screen-length") or re.fullmatch(r"\[[A-Z0-9]{6,}\]", value):
            continue
        out.append(line)
    return out


def clean_config_output(text, device=""):
    return "\n".join(line.strip() for line in _config_lines(text)
                     if line.strip() != "#" and line.strip().lower() != "return")


MAX_RESTORE_COMMANDS = 500
VERIFY_CONFIG_RE = re.compile(
    r"^(?:sysname\s+|ip\s+route-static\s+|ip\s+address\s+|ospf\s+\d+|area\s+\S+|"
    r"network\s+\S+|bgp\s+\d+|peer\s+\S+|vlan\s+\S+|"
    r"port\s+(?:link-type|default|trunk)\s+|acl\s+\S+|rule\s+\d+|nat\s+\S+|"
    r"route-policy\s+\S+|traffic\s+\S+|qos\s+\S+|ipv4-family(?:\s|$)|"
    r"isis\s+|rip\s+\d+|description\s+)", re.I)


def _config_entries(config_text, skipped=None):
    entries = []
    skip_ui_indent = None
    skipped = skipped if skipped is not None else []
    for raw in _config_lines(config_text):
        indentation = len(raw) - len(raw.lstrip(" \t"))
        indentation += raw[:indentation].count("\t") * 3
        value = raw.strip()
        if not value:
            continue
        if value == "#":
            entries.append(("break", indentation, None))
            skip_ui_indent = None
            continue
        if skip_ui_indent is not None:
            if indentation > skip_ui_indent:
                skipped.append({"line": value, "reason": "管理入口配置不重放"})
                continue
            skip_ui_indent = None
        if value.lower().startswith("user-interface"):
            skip_ui_indent = indentation
            skipped.append({"line": value, "reason": "管理入口配置不重放"})
            continue
        if value.lower() in ("return", "quit", "system-view"):
            continue
        if RESTORE_SKIP_RE.match(value) or OPTIONAL_RESTORE_RE.match(value):
            skipped.append({"line": value, "reason": "平台默认或只读配置"})
            continue
        try:
            value = clean_command(value)
        except ValueError as exc:
            skipped.append({"line": value, "reason": str(exc)})
            continue
        entries.append(("command", indentation, value))
    return entries


def config_command_report(config_text):
    skipped = []
    entries = _config_entries(config_text, skipped)
    command_indents = [indent for kind, indent, _ in entries if kind == "command"]
    base_indent = min(command_indents) if command_indents else 0
    commands = []
    levels = []

    def close_levels(indent=0):
        while levels and levels[-1] >= indent:
            commands.append("quit")
            levels.pop()

    for index, (kind, indentation, value) in enumerate(entries):
        indentation = max(0, indentation - base_indent)
        if kind == "break":
            # BGP 的缩进分隔符只结束当前地址族，后续地址族仍属于同一 AS。
            close_levels(indentation)
            if not levels and commands and commands[-1] not in ("return", "system-view"):
                commands.extend(["return", "system-view"])
            continue
        next_indent = None
        for next_index in range(index + 1, len(entries)):
            next_kind, next_value, _ = entries[next_index]
            if next_kind == "break":
                break
            next_indent = next_value - base_indent
            break
        # 全局 mpls、mpls ldp 会进入子视图，同样的接口命令则不会。
        is_view = (value.lower() in EXACT_VIEW_HEADERS or bool(VIEW_HEADER_RE.match(value))
                   or (not indentation and value.lower() in ("mpls", "mpls ldp"))
                   or (next_indent is not None and next_indent > indentation))
        close_levels(indentation)
        commands.append(value)
        if is_view:
            levels.append(indentation)
    if len(commands) > MAX_RESTORE_COMMANDS:
        raise ValueError(f"快照重放命令超过 {MAX_RESTORE_COMMANDS} 条，已拒绝执行")
    return {"commands": commands, "skipped": skipped}


def config_commands(config_text):
    return config_command_report(config_text)["commands"]


def verify_snapshot_config(config_text, actual_text):
    # 用和恢复阶段相同的“视图路径”比对，不能把某接口下的地址误认为
    # 另一个接口下的地址已经恢复。旧实现把配置拍平成 set，正好会产生这种
    # 跨接口误通过。
    report = config_command_report(config_text)
    commands = ["system-view"] + report["commands"] + ["return"]
    expected = build_expected(commands)
    actual = parse_config(actual_text)
    # 对外保持旧接口返回“缺少的配置行”，内部比较仍然保留视图路径，
    # 这样调用方不会因为展示格式变化而失效，同时不会牺牲定位准确性。
    return [item.split(" → ", 1)[-1] for item in compare_config(expected, actual)["missing"]]


def prepare_snapshot_config(configs):
    for values in configs.values():
        config = values.get("config") if isinstance(values, dict) else values
        commands = config_commands(config or "")
        if commands:
            values["commands"] = ["system-view"] + commands + ["return"]
    return configs
