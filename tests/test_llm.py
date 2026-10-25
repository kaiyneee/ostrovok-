import json
import unittest

import httpx

from app.config import Settings
from app.llm import LLMNotConfigured, LLMResponseError, OpenAICompatibleClient


class ModelAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_openrouter_request_and_usage(self):
        def respond(request):
            payload = json.loads(request.content)
            self.assertEqual(request.url.path, "/api/v1/chat/completions")
            self.assertEqual(payload["model"], "openai/gpt-6-luna")
            self.assertEqual(payload["max_tokens"], 1600)
            self.assertEqual(payload["reasoning"], {"effort": "low"})
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 2, "cost": 0.000002},
            })
        client = OpenAICompatibleClient(Settings(llm_api_key="test-key"), httpx.MockTransport(respond))
        result = await client.complete([{"role": "user", "content": "test"}], [])
        self.assertEqual(result.message["content"], "ok")
        self.assertEqual(result.usage["cost"], 0.000002)

    async def test_missing_key_does_not_make_request(self):
        client = OpenAICompatibleClient(Settings(llm_api_key=""))
        with self.assertRaises(LLMNotConfigured):
            await client.complete([], [])

    async def test_malformed_response_is_explicit(self):
        client = OpenAICompatibleClient(Settings(llm_api_key="test-key"), httpx.MockTransport(
            lambda _: httpx.Response(200, json={"choices": []})
        ))
        with self.assertRaises(LLMResponseError):
            await client.complete([], [])

    async def test_http_errors_are_not_successful_completions(self):
        client = OpenAICompatibleClient(Settings(llm_api_key="test-key"), httpx.MockTransport(
            lambda _: httpx.Response(402, json={"error": {"message": "credits exhausted"}})
        ))
        with self.assertRaises(httpx.HTTPStatusError):
            await client.complete([], [])
