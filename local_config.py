"""Shared on-disk settings for the launcher, environment check and Coach."""

import json
import os
from urllib.parse import urlsplit


PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
# All entries use the OpenAI Chat Completions wire format.  The endpoint and
# model are defaults only; users can still select the custom entry for any
# compatible gateway, self-hosted model, or regional service.
PROVIDERS = {
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "thinking": True,
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4.1-mini",
        "thinking": False,
    },
    "qwen": {
        "label": "阿里云百炼 / 通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "thinking": False,
    },
    "zhipu": {
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-5.4",
        "thinking": False,
    },
    "custom": {
        "label": "自定义 OpenAI 兼容",
        "base_url": "",
        "model": "",
        "thinking": False,
    },
}

DEFAULT = {
    "ensp_path": "",
    "vbox_path": "",
    "api_key": "",
    "model": PROVIDERS["deepseek"]["model"],
    "base_url": PROVIDERS["deepseek"]["base_url"],
    "temperature": 0.4,
    "privacy": "secrets",
    "cloud_enabled": True,
}


def ensure(path=None):
    """Create a template only if absent. Never persist environment overrides."""
    path = path or PATH
    try:
        with open(path, "x", encoding="utf-8") as stream:
            json.dump(DEFAULT, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except FileExistsError:
        return False
    return True


def read():
    if not os.path.exists(PATH):
        ensure()
    try:
        with open(PATH, encoding="utf-8-sig") as stream:
            stored = json.load(stream)
    except json.JSONDecodeError as exc:
        raise ValueError(f"config.json 第 {exc.lineno} 行、第 {exc.colno} 列的 JSON 格式有误。Windows 路径可使用 /。") from exc
    except UnicodeDecodeError as exc:
        raise ValueError("请将 config.json 保存为 UTF-8 编码。") from exc
    if not isinstance(stored, dict):
        raise ValueError("config.json 最外层需要是 JSON 对象。")
    preset = PROVIDERS[provider_id(stored)]
    return {**DEFAULT, "base_url": preset["base_url"], "model": preset["model"], **stored}


def load():
    """Read with defaults for features that can run without a usable config file."""
    try:
        return read()
    except (OSError, ValueError):
        return dict(DEFAULT)


def normalize_base(value):
    """Canonicalize a gateway URL. Path case can identify a tenant, so keep it."""
    if not isinstance(value, str):
        raise ValueError("请填写 OpenAI 兼容接口地址。")
    value = value.strip().strip('"').strip()
    if len(value) > 2048 or not value.isascii() or any(c.isspace() or not c.isprintable() for c in value):
        raise ValueError("请检查接口地址的长度、空格与字符编码。")
    if '?' in value or '#' in value:
        raise ValueError("接口地址不能包含查询参数或片段，请单独填写 API Key。")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("请检查接口地址的域名和端口。") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname or port == 0 or '\\' in value:
        raise ValueError("接口地址必须以 http:// 或 https:// 开头，并包含服务器地址。")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("接口地址不能包含用户名或密码，请单独填写 API Key。")
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        path = path[:-len("/chat/completions")].rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc.lower()}{path}"


def provider_for_base(value):
    """Infer a preset from an old config that has no provider field."""
    if not value:
        return "deepseek"
    try:
        identity = normalize_base(value)
    except ValueError:
        return "custom"
    if identity == PROVIDERS["deepseek"]["base_url"] + "/v1":
        return "deepseek"
    for provider, info in PROVIDERS.items():
        if identity == info["base_url"]:
            return provider
    return "custom"


def provider_id(cfg):
    """Resolve the active provider while retaining old base_url-only configs."""
    explicit = cfg.get("provider") if isinstance(cfg, dict) else None
    if isinstance(explicit, str) and explicit in PROVIDERS:
        return explicit
    return provider_for_base((cfg or {}).get("base_url"))


def provider_options():
    """Metadata safe to send to the browser; it never contains a Key."""
    return [
        {"id": provider, "label": info["label"], "base_url": info["base_url"],
         "model": info["model"], "thinking": bool(info.get("thinking"))}
        for provider, info in PROVIDERS.items()
    ]


def key_slot(provider, base_url):
    """Keep a distinct Key for each custom gateway, even within one provider."""
    if provider == "custom":
        return "custom@" + normalize_base(base_url)
    return provider


def error_message(exc):
    if isinstance(exc, OSError):
        return f"无法读写 {PATH}。请将程序解压到可写目录，检查文件权限后重试。"
    return str(exc)
