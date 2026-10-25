"""OpenAI-compatible model adapter. No domain or HTTP-server dependencies."""

from dataclasses import dataclass, field
from typing import Protocol

import httpx

from .config import Settings, settings


class LLMNotConfigured(RuntimeError):
    pass


class LLMResponseError(RuntimeError):
    pass


@dataclass
class Completion:
    message: dict
    usage: dict = field(default_factory=dict)
    finish_reason: str | None = None


class ModelClient(Protocol):
    async def complete(self, messages: list[dict], tools: list[dict]) -> Completion: ...


class OpenAICompatibleClient:
    def __init__(self, config: Settings = settings, transport=None):
        self.config = config
        self.transport = transport

    async def complete(self, messages: list[dict], tools: list[dict]) -> Completion:
        if not self.config.llm_api_key:
            raise LLMNotConfigured("LLM_API_KEY не задан")
        payload = {
            "model": self.config.llm_model,
            "messages": messages,
            "max_tokens": self.config.llm_max_tokens,
        }
        if tools:
            payload["tools"] = tools
        if "openrouter.ai" in self.config.llm_base_url and self.config.llm_reasoning_effort:
            payload["reasoning"] = {"effort": self.config.llm_reasoning_effort}
        async with httpx.AsyncClient(
            timeout=self.config.llm_timeout, transport=self.transport
        ) as client:
            response = await client.post(
                f"{self.config.llm_base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.config.llm_api_key}"},
            )
            response.raise_for_status()
        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
            if not isinstance(message, dict):
                raise ValueError("invalid message")
            return Completion(message, data.get("usage") or {}, choice.get("finish_reason"))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMResponseError("Провайдер вернул некорректный ответ") from exc


async def chat(messages: list[dict], tools: list[dict] | None = None) -> dict:
    """Compatibility helper for the provider smoke check."""
    return (await OpenAICompatibleClient().complete(messages, tools or [])).message
