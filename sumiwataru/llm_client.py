from __future__ import annotations

from dataclasses import dataclass
import json
import os
import random
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

ANTHROPIC_VERSION = "2023-06-01"
RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
FENCE_EDGE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
THINK_PREFIX_RE = re.compile(r"^[\s\S]*?</think>", re.IGNORECASE)


class LLMTruncatedError(RuntimeError):
    """Raised when the LLM hits max output tokens before completing a valid JSON payload."""

# Approximate USD per 1M tokens: (input_per_1m, output_per_1m)
MODEL_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 10.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-3-7-sonnet": (3.00, 15.00),
    "claude-sonnet-4": (3.00, 15.00),
    "claude-3-5-haiku": (0.80, 4.00),
    "claude-haiku-4": (0.80, 4.00),
    "qwen-plus": (0.40, 1.20),
    "qwen-max": (1.60, 6.40),
    "glm-4-plus": (0.70, 0.70),
    "moonshot-v1": (1.60, 1.60),
}


@dataclass(frozen=True)
class LLMStats:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    total_requests: int
    failed_requests: int
    estimated_cost_usd: float


def _is_local_url(base_url: str) -> bool:
    parsed = urlparse(base_url.strip())
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
        return True
    lower = base_url.lower()
    return any(tok in lower for tok in ("ollama", "vllm", "sakura"))


def _normalize_protocol(protocol: str | None) -> str:
    proto = (protocol or "openai").strip().lower()
    if proto in {"anthropic", "claude"}:
        return "anthropic"
    return "openai"


def _build_chat_url(base_url: str, protocol: str) -> str:
    base = (base_url or "https://api.deepseek.com/v1").strip().rstrip("/")
    if protocol == "anthropic":
        if base.endswith("/v1/messages") or base.endswith("/messages"):
            return base
        if base.endswith("/v1"):
            return f"{base}/messages"
        return f"{base}/v1/messages"
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _build_models_url(base_url: str, protocol: str) -> str:
    base = (base_url or "https://api.deepseek.com/v1").strip().rstrip("/")
    if protocol == "anthropic":
        if base.endswith("/v1/messages"):
            return f"{base[:-len('/messages')]}/models"
        if base.endswith("/messages"):
            return f"{base[:-len('/messages')]}/models"
        if base.endswith("/v1"):
            return f"{base}/models"
        return f"{base}/v1/models"
    if base.endswith("/chat/completions"):
        return f"{base[:-len('/chat/completions')]}/models"
    return f"{base}/models"


def _iter_balanced_json_slices(text: str) -> list[str]:
    """Return candidate top-level balanced {...} slices in appearance order."""
    slices: list[str] = []
    n = len(text)
    pos = 0
    while pos < n:
        start = text.find("{", pos)
        if start == -1:
            break
        depth = 0
        in_string = False
        escape = False
        found_end = -1
        for idx in range(start, n):
            ch = text[idx]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    found_end = idx
                    break
        if found_end != -1:
            slices.append(text[start : found_end + 1])
            pos = found_end + 1
        else:
            end = text.rfind("}")
            if end > start:
                slices.append(text[start : end + 1])
            else:
                slices.append(text[start:])
            break
    return slices


def _extract_balanced_json_slice(text: str) -> str:
    slices = _iter_balanced_json_slices(text)
    return slices[0] if slices else text


def _repair_unescaped_quotes(text: str) -> str:
    """Secondary fallback: escape raw unescaped straight double-quotes inside JSON strings."""
    out: list[str] = []
    in_string = False
    escape = False
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if in_string:
            if escape:
                out.append(ch)
                escape = False
            elif ch == "\\":
                out.append(ch)
                escape = True
            elif ch == '"':
                j = i + 1
                while j < n and text[j] in " \t\r\n":
                    j += 1
                is_closing = False
                if j >= n or text[j] in ":}]":
                    is_closing = True
                elif text[j] == ",":
                    k = j + 1
                    while k < n and text[k] in " \t\r\n":
                        k += 1
                    if k < n and (text[k] in '"}]' or text[k] in "{[-0123456789tfn"):
                        is_closing = True
                if is_closing:
                    out.append(ch)
                    in_string = False
                else:
                    out.append('\\"')
            else:
                out.append(ch)
            i += 1
            continue

        if ch == '"':
            in_string = True
        out.append(ch)
        i += 1
    return "".join(out)


def _repair_json_text(text: str) -> str:
    """Repair common LLM JSON glitches (trailing commas, raw control chars inside strings)."""
    out: list[str] = []
    in_string = False
    escape = False
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if in_string:
            if escape:
                out.append(ch)
                escape = False
            elif ch == "\\":
                out.append(ch)
                escape = True
            elif ch == '"':
                out.append(ch)
                in_string = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            else:
                out.append(ch)
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == ",":
            # Look ahead past whitespace; drop trailing commas before '}' or ']'
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue

        out.append(ch)
        i += 1
    return "".join(out)


def parse_json_object(raw: str) -> dict[str, Any]:
    """Robustly extract and repair a JSON object from LLM output."""
    text = (raw or "").lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Empty response when expecting JSON object")

    no_think = THINK_BLOCK_RE.sub("", text).strip()
    if "</think>" in no_think.lower():
        no_think = THINK_PREFIX_RE.sub("", no_think).strip()

    candidates: list[str] = []
    for base in (no_think, text):
        if not base:
            continue
        fence_matches = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", base, re.IGNORECASE)
        for fm in reversed(fence_matches):
            fm_s = fm.strip()
            if fm_s and fm_s not in candidates:
                candidates.append(fm_s)
        if base not in candidates:
            candidates.append(base)
        stripped_edges = FENCE_EDGE_RE.sub("", base).strip()
        if stripped_edges and stripped_edges not in candidates:
            candidates.append(stripped_edges)

    last_err: Exception | None = None
    for cand in candidates:
        slices = _iter_balanced_json_slices(cand)
        # Prefer the last balanced slice if preamble contained a dummy {...} before the real payload.
        ordered_slices = list(dict.fromkeys([cand, *reversed(slices), *slices]))
        for piece in ordered_slices:
            repaired = _repair_json_text(piece)
            for attempt_text in (piece, repaired, _repair_unescaped_quotes(repaired)):
                try:
                    data = json.loads(attempt_text)
                    if isinstance(data, dict):
                        return data
                    last_err = ValueError(f"Expected JSON object, got {type(data).__name__}")
                except Exception as exc:  # noqa: BLE001
                    last_err = exc

    raise ValueError(f"Invalid JSON object: {last_err}")


def _lookup_model_pricing(
    model: str,
    overrides: dict[str, tuple[float, float]] | None = None,
) -> tuple[float, float] | None:
    key = (model or "").strip().lower()
    if not key:
        return None
    if overrides:
        for k, v in overrides.items():
            if k.lower() in key:
                return v
    for k, v in MODEL_PRICING_PER_M.items():
        if k in key:
            return v
    return None


class LLMClient:
    """Thread-safe pooled HTTP client for OpenAI-compatible and Anthropic native APIs."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        protocol: str | None = None,
        max_retries: int = 3,
        timeout: float = 120.0,
        proxy: str | None = None,
        rps: float = 0.0,
        backoff_base: float = 0.8,
        pool_size: int = 64,
        extra_headers: dict[str, str] | None = None,
        pricing_overrides: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.getenv("LLM_API_KEY", "")).strip()
        self.base_url = (
            base_url if base_url is not None else os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
        ).strip()
        self.protocol = _normalize_protocol(
            protocol if protocol is not None else os.getenv("LLM_PROTOCOL", "openai")
        )
        self.max_retries = max(0, int(max_retries))
        self.timeout = max(1.0, float(timeout))
        env_proxy = os.getenv("LLM_PROXY", "")
        self.proxy = (proxy if proxy is not None else env_proxy).strip()
        self.rps = max(0.0, float(rps))
        self.backoff_base = max(0.05, float(backoff_base))
        self.extra_headers = dict(extra_headers or {})
        self.pricing_overrides = dict(pricing_overrides or {})

        self._stats_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._next_slot_time = 0.0

        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_requests = 0
        self.failed_requests = 0
        self.total_cost_usd = 0.0

        self.session = requests.Session()
        adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

        if self.proxy:
            self.session.proxies = {"http": self.proxy, "https": self.proxy}
        elif _is_local_url(self.base_url):
            # Avoid routing local mock servers or Ollama/vLLM through system proxies.
            self.session.trust_env = False

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> "LLMClient":
        api_cfg = cfg.get("api", {})
        pipe_cfg = cfg.get("pipeline", {})
        return cls(
            api_key=api_cfg.get("api_key") or os.getenv("LLM_API_KEY", ""),
            base_url=api_cfg.get("base_url") or os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1"),
            protocol=api_cfg.get("protocol") or os.getenv("LLM_PROTOCOL", "openai"),
            max_retries=int(pipe_cfg.get("max_retries", 3)),
            timeout=float(api_cfg.get("timeout_sec", api_cfg.get("timeout", 120.0))),
            proxy=api_cfg.get("proxy", ""),
            rps=float(api_cfg.get("rps", 0.0)),
        )

    def close(self) -> None:
        self.session.close()

    def get_stats(self) -> LLMStats:
        with self._stats_lock:
            return LLMStats(
                prompt_tokens=self.total_prompt_tokens,
                completion_tokens=self.total_completion_tokens,
                total_tokens=self.total_prompt_tokens + self.total_completion_tokens,
                total_requests=self.total_requests,
                failed_requests=self.failed_requests,
                estimated_cost_usd=round(self.total_cost_usd, 6),
            )

    def reset_stats(self) -> None:
        with self._stats_lock:
            self.total_prompt_tokens = 0
            self.total_completion_tokens = 0
            self.total_requests = 0
            self.failed_requests = 0
            self.total_cost_usd = 0.0

    def _validate_credentials(self) -> None:
        if not self.api_key and not _is_local_url(self.base_url):
            raise ValueError(
                "Missing API key for remote endpoint. Configure api_key or LLM_API_KEY first."
            )

    def _acquire_rate_slot(self, stop_event: threading.Event | None = None) -> None:
        if self.rps <= 0:
            return
        interval = 1.0 / self.rps
        with self._rate_lock:
            now = time.monotonic()
            scheduled = max(now, self._next_slot_time)
            self._next_slot_time = scheduled + interval
        delay = scheduled - now
        if delay > 0:
            if stop_event is not None:
                if stop_event.wait(timeout=delay):
                    raise InterruptedError("LLM request cancelled by stop_event")
            else:
                time.sleep(delay)

    def _record_usage(self, model: str, prompt_tokens: int, completion_tokens: int) -> None:
        pricing = _lookup_model_pricing(model, self.pricing_overrides)
        cost = 0.0
        if pricing is not None:
            cost = (prompt_tokens * pricing[0] + completion_tokens * pricing[1]) / 1_000_000.0
        with self._stats_lock:
            self.total_prompt_tokens += prompt_tokens
            self.total_completion_tokens += completion_tokens
            self.total_cost_usd += cost

    def _build_headers(self) -> dict[str, str]:
        if self.protocol == "anthropic":
            headers = {
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            }
            if self.api_key:
                headers["x-api-key"] = self.api_key
        else:
            headers = {
                "Content-Type": "application/json",
            }
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
        headers.update(self.extra_headers)
        return headers

    def _build_chat_payload(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int | None,
    ) -> dict[str, Any]:
        if self.protocol == "anthropic":
            lower_m = (model or "").lower()
            default_max = (
                4096
                if any(tok in lower_m for tok in ("claude-3-opus", "claude-3-sonnet", "claude-2"))
                else 8192
            )
            payload: dict[str, Any] = {
                "model": model,
                "max_tokens": max_tokens or default_max,
                "temperature": max(0.0, min(1.0, float(temperature))),
                "messages": [{"role": "user", "content": user_prompt}],
            }
            if system_prompt:
                payload["system"] = system_prompt
            return payload

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_prompt})
        payload = {
            "model": model,
            "messages": messages,
            "temperature": float(temperature),
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        return payload

    def _extract_response_text_and_usage(
        self,
        data: dict[str, Any],
    ) -> tuple[str, int, int]:
        usage = data.get("usage") or {}
        if self.protocol == "anthropic":
            prompt_tokens = int(usage.get("input_tokens") or 0)
            completion_tokens = int(usage.get("output_tokens") or 0)
            content = data.get("content")
            if isinstance(content, list):
                parts: list[str] = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        parts.append(str(block.get("text") or ""))
                    elif isinstance(block, str):
                        parts.append(block)
                text = "".join(parts).strip()
            elif isinstance(content, str):
                text = content.strip()
            else:
                text = str(data.get("completion") or "").strip()
            return text, prompt_tokens, completion_tokens

        prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        choices = data.get("choices") or []
        if not choices:
            raise ValueError(f"Response missing choices: {str(data)[:300]}")
        message = choices[0].get("message") or {}
        text = message.get("content")
        if isinstance(text, list):
            parts = []
            for block in text:
                if isinstance(block, dict) and "text" in block:
                    parts.append(str(block.get("text") or ""))
                elif isinstance(block, str):
                    parts.append(block)
            return "".join(parts).strip(), prompt_tokens, completion_tokens
        if text is None:
            text = choices[0].get("text") or ""
        return str(text).strip(), prompt_tokens, completion_tokens

    def _is_response_truncated(self, data: dict[str, Any]) -> bool:
        if self.protocol == "anthropic":
            return str(data.get("stop_reason") or "").strip().lower() == "max_tokens"
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return False
        return str(choices[0].get("finish_reason") or "").strip().lower() == "length"

    def _sleep_backoff(
        self,
        attempt: int,
        retry_after: str | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        delay = min(self.backoff_base * (2 ** (attempt - 1)), 20.0) + random.uniform(0.05, 0.35)
        if retry_after:
            try:
                delay = max(delay, min(float(retry_after), 60.0))
            except ValueError:
                pass
        if stop_event is not None:
            if stop_event.wait(timeout=delay):
                raise InterruptedError("LLM retry interrupted by stop_event")
        else:
            time.sleep(delay)

    def _post_chat_with_meta(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.3,
        max_tokens: int | None = None,
        timeout: float | None = None,
        max_attempts: int | None = None,
        stop_event: threading.Event | None = None,
    ) -> tuple[str, bool]:
        self._validate_credentials()
        url = _build_chat_url(self.base_url, self.protocol)
        headers = self._build_headers()
        payload = self._build_chat_payload(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        req_timeout = float(timeout or self.timeout)
        attempts = max(1, max_attempts if max_attempts is not None else self.max_retries + 1)
        last_err: Exception | None = None

        for attempt in range(1, attempts + 1):
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("LLM request cancelled by stop_event")
            self._acquire_rate_slot(stop_event=stop_event)

            with self._stats_lock:
                self.total_requests += 1

            try:
                resp = self.session.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=req_timeout,
                )
            except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
                last_err = exc
                with self._stats_lock:
                    self.failed_requests += 1
                if attempt < attempts:
                    self._sleep_backoff(attempt, stop_event=stop_event)
                    continue
                break
            except requests.RequestException as exc:
                with self._stats_lock:
                    self.failed_requests += 1
                raise RuntimeError(f"LLM request failed: {exc}") from exc

            if resp.status_code == 200:
                try:
                    data = resp.json()
                    text, p_tok, c_tok = self._extract_response_text_and_usage(data)
                    truncated = self._is_response_truncated(data)
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    with self._stats_lock:
                        self.failed_requests += 1
                    if attempt < attempts:
                        self._sleep_backoff(attempt, stop_event=stop_event)
                        continue
                    break
                self._record_usage(model, p_tok, c_tok)
                return text, truncated

            err_snippet = (resp.text or "").strip().replace("\n", " ")[:300]
            last_err = RuntimeError(f"HTTP {resp.status_code}: {err_snippet}")
            with self._stats_lock:
                self.failed_requests += 1

            if resp.status_code in RETRYABLE_STATUS_CODES and attempt < attempts:
                self._sleep_backoff(
                    attempt,
                    retry_after=resp.headers.get("Retry-After"),
                    stop_event=stop_event,
                )
                continue

            # Non-retryable 4xx (e.g., 400/401/403/404) fails fast.
            raise last_err

        raise RuntimeError(f"LLM request failed after {attempts} attempts: {last_err}")

    def _post_chat(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.3,
        max_tokens: int | None = None,
        timeout: float | None = None,
        max_attempts: int | None = None,
        stop_event: threading.Event | None = None,
    ) -> str:
        text, _ = self._post_chat_with_meta(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            max_attempts=max_attempts,
            stop_event=stop_event,
        )
        return text

    def chat_text(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.3,
        max_tokens: int | None = None,
        stop_event: threading.Event | None = None,
    ) -> str:
        return self._post_chat(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            stop_event=stop_event,
        )

    def chat_json(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        last_err: Exception | None = None
        attempts = max(1, self.max_retries + 1)
        for attempt in range(1, attempts + 1):
            prompt = user_prompt
            call_temp = float(temperature)
            if attempt > 1:
                call_temp = max(0.0, float(temperature) * (0.6 ** (attempt - 1)))
                err_hint = f"（错误摘要：{str(last_err)[:120]}）" if last_err else ""
                prompt = (
                    f"{user_prompt}\n\n"
                    f"【重要格式修正】上一次响应未能解析为合法 JSON{err_hint}。"
                    "请严格只输出一个完整合法的 JSON 对象，译文内引号请使用中文弯引号“”或正确转义，不要包含额外解释或未转义换行。"
                )
            raw, truncated = self._post_chat_with_meta(
                model=model,
                system_prompt=system_prompt,
                user_prompt=prompt,
                temperature=call_temp,
                max_tokens=max_tokens,
                stop_event=stop_event,
            )
            try:
                return parse_json_object(raw)
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if truncated:
                    raise LLMTruncatedError(
                        f"LLM output truncated before completing valid JSON: {exc}"
                    ) from exc
        raise RuntimeError(f"Failed to parse valid JSON from LLM after {attempts} attempts: {last_err}")

    def list_models(self, timeout: float | None = None) -> list[str]:
        self._validate_credentials()
        url = _build_models_url(self.base_url, self.protocol)
        headers = self._build_headers()
        req_timeout = float(timeout or min(self.timeout, 15.0))
        resp = self.session.get(url, headers=headers, timeout=req_timeout)
        if resp.status_code != 200:
            snippet = (resp.text or "").strip().replace("\n", " ")[:240]
            raise RuntimeError(f"GET {url} returned HTTP {resp.status_code}: {snippet}")
        data = resp.json()
        models: list[str] = []
        if isinstance(data, dict):
            raw_items = data.get("data") or data.get("models") or []
            if isinstance(raw_items, list):
                for item in raw_items:
                    if isinstance(item, dict):
                        mid = item.get("id") or item.get("name") or item.get("model")
                        if mid:
                            models.append(str(mid))
                    elif isinstance(item, str):
                        models.append(item)
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("id"):
                    models.append(str(item["id"]))
                elif isinstance(item, str):
                    models.append(item)

        # Deduplicate while preserving order
        seen: set[str] = set()
        unique_models: list[str] = []
        for m in models:
            if m not in seen:
                seen.add(m)
                unique_models.append(m)
        return unique_models

    def test_connection(self, model: str | None = None) -> tuple[bool, float, str]:
        t0 = time.perf_counter()
        try:
            self._validate_credentials()
            if model and model.strip():
                reply = self._post_chat(
                    model=model.strip(),
                    system_prompt="",
                    user_prompt="Reply OK.",
                    temperature=0.0,
                    max_tokens=16,
                    timeout=min(self.timeout, 20.0),
                    max_attempts=2,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                preview = reply[:40].replace("\n", " ")
                return True, round(elapsed_ms, 1), f"连接成功 ({model.strip()}, {elapsed_ms:.0f}ms, reply={preview!r})"

            models = self.list_models(timeout=min(self.timeout, 15.0))
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return True, round(elapsed_ms, 1), f"连接成功 (发现 {len(models)} 个模型, {elapsed_ms:.0f}ms)"
        except Exception as exc:  # noqa: BLE001
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return False, round(elapsed_ms, 1), str(exc)
