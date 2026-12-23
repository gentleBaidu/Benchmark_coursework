# -*- coding: utf-8 -*-
"""模型适配层：评测引擎只调用 complete()，换模型/换供应商不影响上层。

- MockClient：本地假模型，用于在真实 API 就绪前跑通闭环。
- OpenAICompatClient：任何 OpenAI 兼容接口（OpenAI、DeepSeek、vLLM、Ollama 等）。

错误分类：接口失败统一抛 ModelAPIError，kind ∈
  rate_limit / auth / timeout / server / network / client / bad_response
错误信息格式 "[kind] 说明"，存进逐题结果的 error_msg，报告按 kind 统计。
"""
import json
import random
import threading
import time
import urllib.error
import urllib.request

SYSTEM_PROMPT = "你是一名初中老师，正在做选择题。你只需给出正确选项的字母，不解释。"
MIXED_PROMPT = "按照题目要求的格式只输出最终答案，不要解释。"
RETRY_STATUS = {429, 500, 502, 503, 504}


class ModelAPIError(RuntimeError):
    def __init__(self, kind: str, message: str, http_status=None):
        super().__init__(f"[{kind}] {message}")
        self.kind = kind
        self.http_status = http_status


def error_kind(error_msg: str) -> str:
    """从 "[kind] 说明" 里取 kind；不是接口错误返回 ""。"""
    if error_msg and error_msg.startswith("[") and "]" in error_msg:
        return error_msg[1:error_msg.index("]")]
    return ""


class MockClient:
    """按题目哈希确定性地“答对/答错”，默认 70% 正确，用来看指标是否正常。"""

    name = "mock"

    def __init__(self, accuracy: float = 0.7):
        self.accuracy = accuracy

    def complete(self, prompt: str, meta: dict = None) -> dict:
        meta = meta or {}
        gold = meta.get("answer") or "A"
        rnd = random.Random(f"{meta.get('id', '')}|{gold}")
        if rnd.random() < self.accuracy:
            letter = gold
        else:
            letter = rnd.choice([x for x in meta.get("labels", "ABCD") if x != gold] or [gold])
        if meta.get("qtype") == "填空题":
            if rnd.random() >= self.accuracy:
                letter = json.dumps(["?"] * len(json.loads(gold)))
            return {"text": letter, "tokens_in": len(prompt), "tokens_out": 4}
        if meta.get("qtype") == "多选题" or (meta.get("qtype") == "单选题" and meta.get("strict")):
            return {"text": letter, "tokens_in": len(prompt), "tokens_out": 4}
        return {"text": f"答案：{letter}", "tokens_in": len(prompt), "tokens_out": 4}


class OpenAICompatClient:
    """POST {base_url}/chat/completions，兼容本地部署。

    timeout        单次请求超时（秒）；本地推理模型建议 300 以上
    qps            每秒请求数上限（None 不限）
    max_retries    网络错误 / 429 / 5xx 的最大重试次数（不含首发）
    """

    def __init__(self, base_url: str, model: str, api_key: str = "EMPTY",
                 temperature: float = 0.0, timeout: float = 60,
                 max_tokens: int = 512, extra_body: dict = None,
                 qps: float = None, max_retries: int = 2, backoff: float = 1.5):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.temperature = temperature
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.extra_body = dict(extra_body or {})
        self.qps = qps
        self.max_retries = max(0, int(max_retries))
        self.backoff = backoff
        self.name = model
        self._qps_lock = threading.Lock()
        self._last_call = 0.0

    def _throttle(self):
        if not self.qps:
            return
        with self._qps_lock:
            wait = self._last_call + 1.0 / self.qps - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()

    @staticmethod
    def _message_text(message: dict) -> tuple:
        """返回 (content 文本, reasoning 文本)。content 可能是字符串或分段数组。"""
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        if isinstance(reasoning, list):
            reasoning = "".join(part.get("text", "") for part in reasoning if isinstance(part, dict))
        return content or "", reasoning or ""

    def complete(self, prompt: str, meta: dict = None) -> dict:
        self._throttle()
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": MIXED_PROMPT if (meta or {}).get("qtype") in ("多选题", "填空题") else SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        # 供应商特有参数（如豆包 thinking.type=disabled）
        payload.update(self.extra_body)
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        data = None
        # 网络错误 / 429 / 5xx 重试；4xx（鉴权、参数）不重试，直接分类上报
        for attempt in range(self.max_retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    http_status = getattr(r, "status", None)
                    try:
                        data = json.loads(r.read().decode("utf-8"))
                    except (UnicodeDecodeError, ValueError) as exc:
                        raise ModelAPIError("bad_response", "响应不是有效 JSON", http_status) from exc
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "ignore")[:200]
                if e.code == 429:
                    kind = "rate_limit"
                elif e.code in (401, 403):
                    kind = "auth"
                elif e.code >= 500:
                    kind = "server"
                else:
                    kind = "client"
                retry_after = e.headers.get("Retry-After") if e.headers else None
                if e.code in RETRY_STATUS and attempt < self.max_retries:
                    time.sleep(self._backoff(attempt, retry_after))
                    continue
                raise ModelAPIError(kind, f"HTTP {e.code}: {body}", e.code) from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                reason = e.reason if isinstance(e, urllib.error.URLError) and e.reason else e
                kind = "timeout" if isinstance(reason, (TimeoutError,)) or "timed out" in str(reason).lower() else "network"
                if attempt < self.max_retries:
                    time.sleep(self._backoff(attempt))
                    continue
                raise ModelAPIError(kind, f"网络错误：{reason}") from e
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ModelAPIError("bad_response", "响应缺少 choices", http_status)
        choice = choices[0]
        if not isinstance(choice.get("message"), dict):
            raise ModelAPIError("bad_response", "响应缺少 message", http_status)
        content, reasoning = self._message_text(choice["message"])
        usage = data.get("usage") or {}
        return {
            "text": content,
            "http_status": http_status,
            "reasoning": reasoning,
            "finish_reason": choice.get("finish_reason"),
            "tokens_in": usage.get("prompt_tokens") or 0,
            "tokens_out": usage.get("completion_tokens") or 0,
        }

    def _backoff(self, attempt: int, retry_after: str = None) -> float:
        """优先按 Retry-After，否则指数退避；加随机抖动避免多线程同时重试。"""
        try:
            if retry_after:
                return max(0.0, float(retry_after))
        except ValueError:
            pass
        return self.backoff * (2 ** attempt) + random.uniform(0, self.backoff)
