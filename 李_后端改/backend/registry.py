# -*- coding: utf-8 -*-
"""模型配置：读 后端核心/models.json，按环境变量判断是否可用。

模型清单写在 JSON 里，前端下拉框直接读它；换成新模型只需要改配置，不用改代码。
API Key 只从环境变量读，不落配置文件。

配置字段：
  id / name / provider / base_url / model_name / api_key_env / enabled
  temperature   默认温度                    max_tokens      输出上限（推理模型要给大）
  reasoning     是否推理模型（默认 max_tokens 2048、超时 300s）
  thinking_supported  是否支持通过 extra_body.thinking 开关思考
  timeout       单次请求超时（秒）           qps             每秒请求上限
  concurrency   默认并发                    price_per_1m   {"input": 元, "output": 元}，可选

配置写坏时直接抛 ConfigError，不再静默回退成只剩 Mock。
"""
import json
import os
import time
import threading
from urllib.parse import urlsplit

from backend import CONFIG_DIR
from backend.model_client import MockClient, OpenAICompatClient

CONFIG_PATH = os.path.join(CONFIG_DIR, "models.ollama.json" if os.getenv("BENCHMARK_LOCAL_MODELS") == "1" else "models.json")

DEFAULT_MODEL = {"id": "mock", "name": "Mock（联调用）", "provider": "local", "enabled": True}
_LOCAL_SERVERS = {"ollama", "vllm", "llamacpp"}
_PROVIDERS = _LOCAL_SERVERS | {"openai", "local", "mock"}
_CACHE = {"mtime": None, "models": None}
BASELINE_IDS = ("qwen3.5-9b", "qwen2.5-7b")
_probe_lock = threading.Lock()
_probes = {}


def record_probe(config, result):
    """记录显式试调结果。仅在配置对象未更换且五分钟内用于状态展示。"""
    summary = {k: result[k] for k in ("checked_at", "http_status", "latency_ms", "valid_option", "error")}
    with _probe_lock:
        _probes[config["id"]] = (config, time.monotonic(), summary)


def _service_status(config, enabled):
    if not enabled:
        return "disabled", None
    if config["id"] == "mock" or config.get("provider") in ("local", "mock"):
        return "mock", None
    with _probe_lock:
        previous, stamp, result = _probes.get(config["id"], (None, 0, None))
    if previous is not config:
        return "configured", None
    if time.monotonic() - stamp > 300:
        return "configured", result
    return ("verified" if result["valid_option"] else "error"), result


def course_model(model: dict) -> bool:
    """9B 同时属于基础评测和任务一，按同一套正式协议处理。"""
    return model["id"] in BASELINE_IDS or model.get("task") == "task1"


class ConfigError(ValueError):
    pass


def _validate(data, source: str) -> list:
    if not isinstance(data, list) or not data:
        raise ConfigError(f"{source} 必须是非空数组")
    seen = set()
    for index, m in enumerate(data):
        where = f"{source} 第 {index + 1} 个模型"
        if not isinstance(m, dict):
            raise ConfigError(f"{where}：不是对象")
        for key in ("id", "name"):
            if not m.get(key):
                raise ConfigError(f"{where}：缺少 {key}")
        if m["id"] in seen:
            raise ConfigError(f"{where}：id 重复（{m['id']}）")
        seen.add(m["id"])
        provider = m.get("provider", "openai")
        if provider not in _PROVIDERS:
            raise ConfigError(f"{where}：provider 不认识（{provider}）")
        if m.get("task") == "task1":
            group = m.get("task1_group")
            size = m.get("parameters_b")
            if group is not None or size is not None:
                if group not in ("qwen3.5", "open_local") or type(size) not in (int, float):
                    raise ConfigError(f"{where}：任务一需要有效的分组和参数规模")
                if (group == "qwen3.5" and size not in (0.8, 2, 4, 9, 27)) or (group == "open_local" and size < 7):
                    raise ConfigError(f"{where}：参数规模不符合任务一分组")
        if course_model(m):
            if not isinstance(m.get("deployment", {}), dict):
                raise ConfigError(f"{where}：deployment 必须是对象")
            extra = m.get("extra_body", {})
            if not isinstance(extra, dict) or {"model", "messages", "temperature", "max_tokens", "stream"}.intersection(extra):
                raise ConfigError(f"{where}：extra_body 仅用于供应商附加参数")
        if m.get("enabled", True) and (provider in _LOCAL_SERVERS or provider == "openai"):
            base = m.get("base_url", "")
            try:
                url = urlsplit(base)
                port = url.port
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"{where}：base_url 格式无效") from exc
            if (url.scheme not in ("http", "https") or not url.hostname or url.query or url.fragment
                    or port == 0 or url.username is not None or url.path.rstrip("/").endswith("/chat/completions")):
                raise ConfigError(f"{where}：请填写完整的 base_url 基础地址，不含鉴权信息和 /chat/completions")
            if course_model(m) and not m.get("model_name"):
                raise ConfigError(f"{where}：缺少部署服务实际接受的 model_name")
            if provider == "openai" and not m.get("api_key_env"):
                raise ConfigError(f"{where}：缺少 api_key_env")
        for key in ("max_tokens", "timeout"):
            if key in m and (not isinstance(m[key], int) or m[key] <= 0):
                raise ConfigError(f"{where}：{key} 必须是正整数")
        for key in ("temperature", "qps"):
            if key in m and (not isinstance(m[key], (int, float)) or m[key] < 0):
                raise ConfigError(f"{where}：{key} 必须是非负数")
        if "concurrency" in m and (not isinstance(m["concurrency"], int) or m["concurrency"] < 1):
            raise ConfigError(f"{where}：concurrency 必须是正整数")
        price = m.get("price_per_1m")
        if price is not None and not (isinstance(price, dict) and price):
            raise ConfigError(f"{where}：price_per_1m 必须是对象，如 {{\"input\": 0, \"output\": 0}}")
    return data


def _load() -> list:
    """读取并校验 models.json；按文件修改时间缓存，改配置不用重启。"""
    if not os.path.exists(CONFIG_PATH):
        return [DEFAULT_MODEL]
    mtime = os.path.getmtime(CONFIG_PATH)
    if _CACHE["mtime"] == mtime and _CACHE["models"] is not None:
        return _CACHE["models"]
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigError(f"models.json 第 {e.lineno} 行第 {e.colno} 列语法错误：{e.msg}") from e
    except OSError as e:
        raise ConfigError(f"models.json 无法读取：{e}") from e
    data = _validate(data, "models.json")
    _CACHE.update(mtime=mtime, models=data)
    return data


def validate() -> list:
    """启动自检用：配置有问题直接抛 ConfigError。"""
    return _load()


def config_error() -> str:
    try:
        _load()
        return ""
    except ConfigError as e:
        return str(e)


def list_models(*, demo_mode=False) -> list:
    """返回给前端的模型清单；没配 Key 的 API 模型标记为不可用。配置损坏时只返回 Mock。"""
    try:
        models = [DEFAULT_MODEL] if demo_mode else _load()
    except ConfigError:
        models = [DEFAULT_MODEL]
    out = []
    for m in models:
        item = {
            "id": m["id"],
            "baseline": m["id"] in BASELINE_IDS,
            "name": m["name"],
            "provider": m.get("provider", "openai"),
            "enabled": bool(m.get("enabled", True)),
            "thinking_supported": bool(m.get("thinking_supported")),
            "reasoning": bool(m.get("reasoning")),
            "max_tokens": _max_tokens(m),
            "concurrency": m.get("concurrency", _default_concurrency(m)),
            "is_local": m.get("provider") in _LOCAL_SERVERS or m.get("provider") == "local" or m["id"] == "mock",
        }
        key_env = m.get("api_key_env")
        if m.get("task"):
            item["task"] = m["task"]
            item["task1_group"] = m.get("task1_group")
            item["parameters_b"] = m.get("parameters_b")
        if not item["enabled"]:
            item["disabled_reason"] = "等待配置并启用模型服务"
        if item["enabled"] and key_env and not os.environ.get(key_env):
            item["enabled"] = False
            item["disabled_reason"] = f"未配置环境变量 {key_env}"
        item["service_status"], item["last_probe"] = _service_status(m, item["enabled"])
        out.append(item)
    return out


def get_model(model_id: str) -> dict:
    for m in _load():
        if m["id"] == model_id:
            return m
    raise KeyError(model_id)


def model_name(model_id: str) -> str:
    try:
        return get_model(model_id)["name"]
    except KeyError:
        return model_id


def _default_concurrency(m: dict) -> int:
    return 2 if m.get("provider") in _LOCAL_SERVERS else 4


def _max_tokens(m: dict) -> int:
    if "max_tokens" in m:
        return int(m["max_tokens"])
    return 2048 if m.get("reasoning") else 64


def _default_timeout(m: dict) -> int:
    if "timeout" in m:
        return int(m["timeout"])
    return 300 if m.get("provider") in _LOCAL_SERVERS else 60


def build_client(model_id: str, temperature: float = None, thinking: bool = None):
    """按配置创建客户端。temperature/thinking 为空时用模型默认值。"""
    m = get_model(model_id)
    if not m.get("enabled", True):
        raise ValueError(f"{m['name']} 已禁用")
    if m.get("provider") in ("local", "mock") or model_id == "mock":
        return MockClient()

    key_env = m.get("api_key_env")
    api_key = os.environ.get(key_env, "") if key_env else ""
    if key_env and not api_key:
        raise ValueError(f"{m['name']} 未配置环境变量 {key_env}")

    temp = m.get("temperature", 0.1) if temperature is None else temperature
    extra = dict(m.get("extra_body") or {})
    if thinking is not None and m.get("thinking_supported"):
        extra["thinking"] = {"type": "enabled" if thinking else "disabled"}

    return OpenAICompatClient(
        base_url=m["base_url"],
        model=m.get("model_name") or model_id,
        api_key=api_key,
        temperature=temp,
        max_tokens=_max_tokens(m),
        timeout=_default_timeout(m),
        qps=m.get("qps"),
        max_retries=m.get("max_retries", 2),
        extra_body=extra,
    )
