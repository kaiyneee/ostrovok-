"""OpenAI-compatible model adapter. No domain or HTTP-server dependencies."""

import httpx
from functools import lru_cache

from .config import Settings, settings
from .contracts import Completion, ModelClient


class LLMNotConfigured(RuntimeError):
    pass


class LLMResponseError(RuntimeError):
    pass


class OpenAICompatibleClient:
    def __init__(self, config: Settings = settings, transport=None):
        self.config = config
        self.transport = transport

    async def complete(self, messages: list[dict], tools: list[dict]) -> Completion:
        if not self.config.llm_api_key:
            raise LLMNotConfigured("LLM_API_KEY не задан")
        payload = {
            "model": self.config.llm_model,
            "messages": [{key: value for key, value in message.items() if key != "provider_state"}
                         for message in messages],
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
            usage = data.get("usage") or {}
            if usage.get("cost") is None:
                usage["cost"] = (
                    (usage.get("prompt_tokens") or 0) * self.config.llm_input_usd_per_million
                    + (usage.get("completion_tokens") or 0) * self.config.llm_output_usd_per_million
                ) / 1_000_000
                usage["cost_estimated"] = True
            return Completion(message, usage, choice.get("finish_reason"))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMResponseError("Провайдер вернул некорректный ответ") from exc


@lru_cache(maxsize=8)
def model_client(config: Settings = settings) -> ModelClient:
    if config.llm_provider == "gigachat":
        from .gigachat import GigaChatClient
        return GigaChatClient(config)
    return OpenAICompatibleClient(config)


async def chat(messages: list[dict], tools: list[dict] | None = None) -> dict:
    """Compatibility helper for the provider smoke check."""
    return (await model_client().complete(messages, tools or [])).message
