import json
import os
import re
import time
import urllib.error
import urllib.request

import local_config

BASE = os.path.dirname(os.path.abspath(__file__))
USAGE_PATH = os.path.join(BASE, "workspace", "ai_usage.jsonl")

TUTOR_PROMPT = """你是「小狮子网络实验陪练」，带一个在岗工程师/认证考生做华为 eNSP 实验。

规则：
1. 回答必须具体、详细，直接解决他的问题。他卡住了就是要"现在怎么办"，不要泛泛讲概念。
2. 涉及配置的，给完整可执行的命令块：从 system-view 到 return 一次给全，按执行顺序包在一个代码块里，让他能整块复制粘贴。代码块后面用简短的行说明每条命令干什么、为什么。
3. 上下文里有他设备的当前真实配置、这一步的标准配置和程序比对的差异，回答要基于这些：先指出他已经有什么、缺什么，再给命令。
4. 他贴了设备回显，先读懂回显再回答，指出回显里哪一行能说明问题。
5. 他问原理就讲透，别怕长。
6. 中文，口语，直接。不要"作为一个 AI"这类话。不确定的地方直说不确定，不要编造命令。
"""

SECRET_RE = re.compile(
    r"(?i)(\b(?:password|pre-shared-key|authentication-key|key-string|shared-key|"
    r"community(?:\s+(?:read|write))?)(?:\s+(?:cipher|simple|irreversible-cipher))?)"
    r"[ \t]+(\S+)"
)
IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6_RE = re.compile(r"\b(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}\b", re.I)


class Redactor:
    def __init__(self, level="secrets"):
        self.level = level if level in ("off", "secrets", "strict") else "secrets"
        self.ipv4 = {}
        self.ipv6 = {}

    def _map_ipv4(self, match):
        value = match.group(0)
        if value.startswith("255.") or value.startswith("0.0."):
            return value
        if value not in self.ipv4:
            index = len(self.ipv4) + 1
            self.ipv4[value] = f"192.0.2.{index % 254 or 1}"
        return self.ipv4[value]

    def _map_ipv6(self, match):
        value = match.group(0)
        if value.lower().startswith("2001:db8"):
            return value
        if value not in self.ipv6:
            index = len(self.ipv6) + 1
            self.ipv6[value] = f"2001:db8::{index:x}"
        return self.ipv6[value]

    def text(self, value):
        if self.level == "off":
            return value
        value = SECRET_RE.sub(r"\1 <已脱敏>", value)
        if self.level == "strict":
            value = IPV4_RE.sub(self._map_ipv4, value)
            value = IPV6_RE.sub(self._map_ipv6, value)
        return value

    def messages(self, messages):
        return [{"role": m.get("role", "user"), "content": self.text(str(m.get("content", "")))}
                for m in messages]


def load_config(stored=None):
    if stored is None:
        try:
            stored = local_config.read()
        except (ValueError, OSError):
            stored = {**local_config.DEFAULT, "cloud_enabled": False}
    provider = local_config.provider_id(stored)
    info = local_config.PROVIDERS[provider]
    try:
        base_url = local_config.normalize_base(stored.get("base_url", info["base_url"]))
    except ValueError:
        base_url = ""
    model = stored.get("model")
    model = model.strip() if isinstance(model, str) else ""
    model = model or info["model"]
    keys = stored.get("api_keys")
    valid = base_url and (provider == "custom" or local_config.provider_for_base(base_url) == provider)
    candidate = ""
    if valid and model:
        if isinstance(keys, dict):
            candidate = keys.get(local_config.key_slot(provider, base_url))
        elif "provider" not in stored:
            candidate = stored.get("api_key")
        if provider == "deepseek":
            candidate = os.environ.get("DEEPSEEK_API_KEY", "").strip() or candidate
    key = candidate.strip() if isinstance(candidate, str) else ""
    cfg = dict(stored)
    cfg.update({
        "provider": provider,
        "provider_label": info["label"],
        "base_url": base_url if valid else info["base_url"],
        "model": model,
        "supports_thinking": bool(info.get("thinking")),
        "api_key": key,
    })
    if cfg.get("privacy") not in ("off", "secrets", "strict"):
        cfg["privacy"] = "secrets"
    cfg["cloud_enabled"] = cfg.get("cloud_enabled", True) is True
    return cfg


def ready():
    return bool(load_config()["api_key"])


def cloud_allowed():
    cfg = load_config()
    return bool(cfg.get("cloud_enabled", True))


def status():
    cfg = load_config()
    return {
        "configured": bool(cfg["api_key"]),
        "cloud": bool(cfg["cloud_enabled"]),
        "privacy": cfg["privacy"],
        "provider": cfg["provider"],
        "providerLabel": cfg["provider_label"],
        "model": cfg["model"],
        "baseUrl": cfg["base_url"],
        "providers": local_config.provider_options(),
    }


def prepare_messages(messages, level=None):
    cfg = load_config()
    redactor = Redactor(level or cfg["privacy"])
    return redactor.messages(messages), cfg


def _log_usage(cfg, started, ok, usage=None, error=""):
    row = {
        "ts": time.time(),
        "provider": cfg["provider"],
        "model": cfg.get("model", ""),
        "privacy": cfg.get("privacy", ""),
        "ok": bool(ok),
        "elapsed_ms": round((time.time() - started) * 1000),
        "error": str(error)[:160],
    }
    if isinstance(usage, dict):
        row.update({
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "cache_hit_tokens": usage.get("prompt_cache_hit_tokens"),
            "cache_miss_tokens": usage.get("prompt_cache_miss_tokens"),
        })
    try:
        os.makedirs(os.path.dirname(USAGE_PATH), exist_ok=True)
        with open(USAGE_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _chat_endpoint(base_url):
    """Accept either a provider base URL or a pasted full endpoint."""
    return local_config.normalize_base(base_url) + "/chat/completions"


def _request_body(messages, cfg, temperature, max_tokens, system, json_mode, thinking, stream=False):
    system_prompt = system or TUTOR_PROMPT
    if cfg.get("privacy") == "strict":
        system_prompt += (
            "\n隐私说明：发送前已把真实 IP 地址替换为 192.0.2.0/24 等文档地址，"
            "这些地址只用于保持拓扑关系。回答时不要把它们当作设备真实地址，"
            "请引用界面里的真实地址，或只给出命令结构并提醒用户替换地址。"
        )
    body = {
        "model": cfg["model"],
        "messages": [{"role": "system", "content": system_prompt}] + messages,
        "temperature": cfg["temperature"] if temperature is None else temperature,
        "stream": bool(stream),
        "max_tokens": max_tokens,
    }
    if thinking is not None and cfg.get("supports_thinking"):
        body["thinking"] = {"type": "enabled" if thinking else "disabled"}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    return body


def _request(messages, cfg, temperature, max_tokens, system, json_mode, thinking, stream=False):
    if not cfg["cloud_enabled"]:
        raise RuntimeError("已开启本地规则模式，云端 AI 请求已关闭。")
    if not cfg["api_key"]:
        raise RuntimeError(f"请点击「实验助教」填写 {cfg['provider_label']} API Key。")
    body = _request_body(messages, cfg, temperature, max_tokens, system, json_mode, thinking, stream)
    req = urllib.request.Request(_chat_endpoint(cfg["base_url"]), data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    req.add_unredirected_header("Authorization", "Bearer " + cfg["api_key"])
    return req


def _failure(cfg, started, exc):
    # Some gateways echo the authorization header in the error body.
    code = getattr(exc, "code", None)
    _log_usage(cfg, started, False, error=f"HTTP {code}" if code else type(exc).__name__)
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()
        details = {400: "请核对模型名称和接口支持的参数", 401: "请核对该服务商的 API Key",
                   402: "请检查账户余额", 403: "请检查模型访问权限和 Key 所属区域",
                   404: "请核对接口地址和模型名称", 429: "请求过于频繁或额度不足"}
        reason = details.get(code, "服务暂时不可用，请稍后重试")
        return f"{cfg['provider_label']} 返回 HTTP {code}，{reason}。"
    if isinstance(exc, RuntimeError):
        return str(exc)
    return f"{cfg['provider_label']} 调用失败，请检查网络、接口地址和模型（{type(exc).__name__}）。"


def chat(messages, temperature=None, timeout=60, system=None, json_mode=False, max_tokens=8192,
         thinking=None):
    protected, cfg = prepare_messages(messages)
    started = time.time()
    try:
        req = _request(protected, cfg, temperature, max_tokens, system, json_mode, thinking)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        choice = data["choices"][0]
        content = choice["message"]["content"]
        _log_usage(cfg, started, True, data.get("usage"))
        return {"ok": True, "content": content or "",
                "finish": choice.get("finish_reason", "")}
    except Exception as e:
        return {"ok": False, "error": _failure(cfg, started, e)}


def chat_stream(messages, temperature=None, timeout=120, system=None, max_tokens=8192,
                thinking=None):
    protected, cfg = prepare_messages(messages)
    started = time.time()
    try:
        req = _request(protected, cfg, temperature, max_tokens, system, False, thinking, stream=True)
        with urllib.request.urlopen(req, timeout=timeout) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    payload = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if payload.get("error"):
                    raise RuntimeError(f"{cfg['provider_label']} 返回错误，请检查模型名称和账户额度。")
                choices = payload.get("choices") or []
                if not choices:
                    continue
                delta = (choices[0].get("delta") or {}).get("content") or ""
                if delta:
                    yield delta
        _log_usage(cfg, started, True)
    except Exception as e:
        raise RuntimeError(_failure(cfg, started, e)) from e
