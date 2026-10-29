import json
import time
import unittest
from uuid import UUID

import httpx

from app.config import Settings
from app.gigachat import GigaChatClient
from app.llm import LLMNotConfigured, LLMResponseError
from app.runtime import AgentRunner, ToolRegistry


def config(**overrides):
    return Settings(**{**dict(llm_provider="gigachat", llm_api_key="fixture-credential",
                             llm_base_url="https://api.giga.chat/v1", llm_model="GigaChat-3-Ultra",
                             llm_input_usd_per_million=0, llm_output_usd_per_million=0), **overrides})


def authorization(token="fixture-token"):
    return httpx.Response(200, json={"access_token": token, "expires_at": (time.time() + 1800) * 1000})


def reply(message, reason="stop"):
    return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": reason}],
                                    "usage": {"prompt_tokens": 10, "completion_tokens": 3}})


class GigaChatAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_function_round_trip_and_oauth_cache_through_runtime(self):
        auth_requests = []
        generations = []

        def respond(request):
            if request.url.path == "/api/v2/oauth":
                auth_requests.append(request)
                self.assertEqual(request.headers["Authorization"], "Basic fixture-credential")
                self.assertEqual(UUID(request.headers["RqUID"]).version, 4)
                self.assertEqual(request.content, b"scope=GIGACHAT_API_PERS")
                return authorization()
            payload = json.loads(request.content)
            generations.append(payload)
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-token")
            self.assertNotIn("tools", payload)
            self.assertEqual(payload["function_call"], "auto")
            self.assertEqual(payload["functions"][0]["name"], "add")
            if len(generations) == 1:
                return reply({"role": "assistant", "content": "", "functions_state_id": "opaque-state",
                              "function_call": {"name": "add", "arguments": {"x": 2}}}, "function_call")
            assistant, result = payload["messages"][-2:]
            self.assertEqual(assistant["functions_state_id"], "opaque-state")
            self.assertEqual(assistant["function_call"]["arguments"], {"x": 2})
            self.assertEqual(result, {"role": "function", "name": "add", "content": '{"value": 3}'})
            return reply({"role": "assistant", "content": "3"})

        registry = ToolRegistry()
        registry.register({"type": "function", "function": {"name": "add", "parameters": {
            "type": "object", "properties": {"x": {"type": "integer"}}}}}, lambda args: {"value": args["x"] + 1})
        client = GigaChatClient(config(), httpx.MockTransport(respond))
        result = await AgentRunner(client).run([{"role": "user", "content": "2+1"}], registry)
        self.assertEqual(result.reply, "3")
        self.assertEqual(len(auth_requests), 1)
        self.assertEqual(len(result.events), 1)
        self.assertEqual(result.usage["requests"], 2)
        self.assertEqual(result.usage["cost_usd"], 0)

    async def test_unauthorized_request_refreshes_token_once(self):
        counts = {"auth": 0, "chat": 0}

        def respond(request):
            if request.url.path == "/api/v2/oauth":
                counts["auth"] += 1
                return authorization("token-" + str(counts["auth"]))
            counts["chat"] += 1
            if counts["chat"] == 1:
                return httpx.Response(401)
            self.assertEqual(request.headers["Authorization"], "Bearer token-2")
            return reply({"role": "assistant", "content": "OK"})

        result = await GigaChatClient(config(), httpx.MockTransport(respond)).complete([], [])
        self.assertEqual(result.message["content"], "OK")
        self.assertEqual(counts, {"auth": 2, "chat": 2})

    async def test_expired_token_is_refreshed_before_generation(self):
        count = 0

        def respond(request):
            nonlocal count
            if request.url.path == "/api/v2/oauth":
                count += 1
                return authorization()
            return reply({"role": "assistant", "content": "OK"})

        client = GigaChatClient(config(), httpx.MockTransport(respond))
        await client.complete([], [])
        client._expires_at = time.time() - 1
        await client.complete([], [])
        self.assertEqual(count, 2)

    async def test_invalid_function_arguments_and_provider_error_are_explicit(self):
        for message, reason in [({"function_call": {"name": "add", "arguments": []}}, "function_call"),
                                ({"content": "bad arguments"}, "error")]:
            def respond(request):
                return authorization() if request.url.path == "/api/v2/oauth" else reply(message, reason)
            with self.assertRaises(LLMResponseError):
                await GigaChatClient(config(), httpx.MockTransport(respond)).complete([], [])

    async def test_missing_key_makes_no_request(self):
        def respond(_):
            self.fail("Missing credentials must not make a request")
        with self.assertRaises(LLMNotConfigured):
            await GigaChatClient(config(llm_api_key=""), httpx.MockTransport(respond)).complete([], [])
