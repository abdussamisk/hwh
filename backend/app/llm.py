"""Isolated OpenAI-compatible LLM client using the existing free model configuration.

The rest of the application never imports this module on the ingestion path.
When no API key is configured (or the call fails), the Investigator degrades to
its deterministic correlation summary.
"""

from __future__ import annotations

from typing import Protocol

import httpx

from .config import Settings


class LLMError(Exception):
    """Base error for LLM calls."""


class LLMUnavailableError(LLMError):
    """Raised when the LLM client is not configured."""


class LLMRateLimitError(LLMError):
    """Raised when the provider responds with HTTP 429."""


class LLMResponseError(LLMError):
    """Raised when the provider response is empty or malformed."""


class LLMClient(Protocol):
    model_name: str

    @property
    def available(self) -> bool: ...

    async def complete_json(self, system_prompt: str, user_prompt: str, timeout: float) -> tuple[str, str]:
        """Return (raw_text, model_name)."""
        ...


class OpenAICompatibleLLMClient:
    """Minimal chat-completions client for the configured free model provider."""

    def __init__(self, settings: Settings) -> None:
        self.base_url = settings.llm_base_url.rstrip("/")
        self.model_name = settings.llm_model
        self.api_key = settings.llm_api_key
        self.temperature = settings.llm_temperature
        self.max_tokens = settings.llm_max_tokens

    @property
    def available(self) -> bool:
        return bool(self.api_key and self.base_url and self.model_name)

    async def complete_json(self, system_prompt: str, user_prompt: str, timeout: float) -> tuple[str, str]:
        if not self.available:
            raise LLMUnavailableError("LLM API key is not configured")

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, headers=headers, json=body)
        except httpx.TimeoutException as exc:
            raise LLMError("LLM request timed out") from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM request failed: {exc}") from exc

        if response.status_code == 429:
            raise LLMRateLimitError("LLM provider rate limited the request")
        if response.status_code >= 400:
            raise LLMError(f"LLM provider returned HTTP {response.status_code}")

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMResponseError("LLM provider returned an unexpected response shape") from exc

        if not isinstance(content, str) or not content.strip():
            raise LLMResponseError("LLM provider returned empty content")
        model_name = str(data.get("model") or self.model_name)
        return content, model_name
