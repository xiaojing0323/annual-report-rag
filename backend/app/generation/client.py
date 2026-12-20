from typing import Protocol

from dataclasses import dataclass

import httpx

from app.core.config import get_settings


class LLMError(RuntimeError):
    """LLM 调用超时、网络失败或响应结构异常。"""


@dataclass
class TokenUsage:
    """一次 LLM 调用的真实 token 用量（来自响应 usage 字段）。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class LLMClient(Protocol):
    model: str
    temperature: float
    last_usage: TokenUsage

    def complete(self, messages: list[dict[str, str]]) -> str: ...


class OpenAICompatibleClient:
    """最小的 OpenAI-compatible Chat Completions 客户端。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout_seconds: float | None = None,
        json_mode: bool | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = f"{(base_url or settings.llm_base_url).rstrip('/')}/"
        self.api_key = (
            api_key if api_key is not None else settings.llm_api_key
        )
        self.model = model or settings.llm_model
        self.temperature = (
            temperature
            if temperature is not None
            else settings.llm_temperature
        )
        self.max_tokens = (
            max_tokens
            if max_tokens is not None
            else settings.llm_max_tokens
        )
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.llm_timeout_seconds
        )
        self.json_mode = (
            json_mode if json_mode is not None else settings.llm_json_mode
        )
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=self.timeout_seconds
        )
        self.last_usage = TokenUsage()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "OpenAICompatibleClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _payload(self, messages: list[dict[str, str]]) -> dict:
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def complete(self, messages: list[dict[str, str]]) -> str:
        """空返回/超时/HTTP 失败最多重试 2 次，避免偶发抖动变成误拒答。"""
        if not messages:
            raise LLMError("LLM 消息不能为空")
        last_error: LLMError | None = None
        for _ in range(3):
            try:
                return self._complete_once(messages)
            except LLMError as exc:
                last_error = exc
        raise last_error or LLMError("LLM 调用失败")

    def _complete_once(self, messages: list[dict[str, str]]) -> str:
        try:
            response = self._client.post(
                f"{self.base_url}chat/completions",
                json=self._payload(messages),
                headers=self._headers(),
            )
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"LLM 调用超时：超过 {self.timeout_seconds} 秒"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(
                f"LLM 调用失败：{exc.__class__.__name__}"
            ) from exc

        if response.status_code != 200:
            raise LLMError(f"LLM 返回 HTTP {response.status_code}")

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(
                "LLM 响应结构不符合 OpenAI Chat Completions 格式"
            ) from exc
        # 记录真实 token 用量（缺失时按 0，供成本统计使用）
        usage = data.get("usage") or {}
        self.last_usage = TokenUsage(
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            total_tokens=int(usage.get("total_tokens") or 0),
        )
        if not isinstance(content, str) or not content.strip():
            raise LLMError("LLM 返回内容为空")
        return content
