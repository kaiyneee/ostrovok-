"""GigaChat OAuth and native function protocol behind the shared model port."""

import asyncio
import json
import ssl
import time
from uuid import uuid4

import httpx

from .config import Settings
from .contracts import Completion
from .llm import LLMNotConfigured, LLMResponseError


class GigaChatClient:
    def __init__(self, config: Settings, transport=None):
        self.config = config
        self.transport = transport
        self._token = ""
        self._expires_at = 0.0
        # The personal freemium subscription permits one simultaneous request.
        self._lock = asyncio.Lock()
        self._tls = ssl.create_default_context()
        self._tls.load_verify_locations(config.gigachat_ca_bundle_file)

    async def _authorize(self, client):
        if self._token and time.time() < self._expires_at - 60:
            return self._token
        response = await client.post(
            self.config.gigachat_auth_url,
            headers={"Authorization": "Basic " + self.config.llm_api_key,
                     "RqUID": str(uuid4())},
            data={"scope": self.config.gigachat_scope},
        )
        response.raise_for_status()
        try:
            data = response.json()
            token = data["access_token"]
            expires = float(data["expires_at"])
            if not isinstance(token, str) or not token:
                raise ValueError("invalid access token")
            self._token = token
            self._expires_at = expires / 1000 if expires > 100_000_000_000 else expires
            return token
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMResponseError("Некорректный ответ авторизации GigaChat") from exc

    @staticmethod
    def _arguments(raw):
        value = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(value, dict):
            raise ValueError("function arguments must be an object")
        return value

    @classmethod
    def _messages(cls, messages):
        wire = []
        pending = {}
        for message in messages:
            role = message["role"]
            if role == "assistant" and message.get("tool_calls"):
                for call in message["tool_calls"]:
                    native = {"role": "assistant", "content": message.get("content") or "",
                              "function_call": {"name": call["function"]["name"],
                                                "arguments": cls._arguments(call["function"]["arguments"])}}
                    state = message.get("provider_state", {}).get("gigachat_functions_state_id")
                    if state:
                        native["functions_state_id"] = state
                    pending[call["id"]] = native
            elif role == "tool":
                native = pending.pop(message["tool_call_id"])
                wire.extend([native, {"role": "function", "name": native["function_call"]["name"],
                                      "content": message["content"]}])
            else:
                if pending:
                    raise ValueError("missing function result")
                native = {"role": role, "content": message.get("content") or ""}
                state = message.get("provider_state", {}).get("gigachat_functions_state_id")
                if role == "assistant" and state:
                    native["functions_state_id"] = state
                wire.append(native)
        if pending:
            raise ValueError("missing function result")
        return wire

    async def complete(self, messages: list[dict], tools: list[dict]) -> Completion:
        if not self.config.llm_api_key:
            raise LLMNotConfigured("Ключ GigaChat не задан")
        try:
            payload = {"model": self.config.llm_model, "messages": self._messages(messages),
                       "max_tokens": self.config.llm_max_tokens}
            if tools:
                payload.update(functions=[tool["function"] for tool in tools], function_call="auto")
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMResponseError("Некорректный контекст функций GigaChat") from exc
        async with self._lock:
            async with httpx.AsyncClient(timeout=self.config.llm_timeout, verify=self._tls,
                                         transport=self.transport) as client:
                for attempt in range(2):
                    token = await self._authorize(client)
                    response = await client.post(
                        self.config.llm_base_url + "/chat/completions", json=payload,
                        headers={"Authorization": "Bearer " + token},
                    )
                    if response.status_code != 401 or attempt:
                        response.raise_for_status()
                        break
                    self._token = ""
                    self._expires_at = 0
        try:
            data = response.json()
            choice = data["choices"][0]
            native = choice["message"]
            if not isinstance(native, dict) or choice.get("finish_reason") == "error":
                raise ValueError("invalid completion")
            message = {"role": "assistant", "content": native.get("content") or ""}
            if native.get("functions_state_id"):
                message["provider_state"] = {"gigachat_functions_state_id": native["functions_state_id"]}
            if native.get("function_call"):
                function = native["function_call"]
                name = function["name"]
                if not isinstance(name, str) or not name:
                    raise ValueError("invalid function name")
                message["tool_calls"] = [{"id": "giga_" + uuid4().hex, "type": "function",
                                          "function": {"name": name, "arguments": json.dumps(
                                              self._arguments(function["arguments"]), ensure_ascii=False)}}]
            usage = dict(data.get("usage") or {})
            if usage.get("cost") is None:
                usage["cost"] = ((usage.get("prompt_tokens") or 0) * self.config.llm_input_usd_per_million
                                 + (usage.get("completion_tokens") or 0) * self.config.llm_output_usd_per_million) / 1_000_000
                usage["cost_estimated"] = True
            return Completion(message, usage, choice.get("finish_reason"))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMResponseError("Провайдер GigaChat вернул некорректный ответ") from exc
