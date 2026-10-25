import copy
import json
import unittest

from app.contracts import Completion
from app.runtime import AgentRunner, BudgetExceeded, ToolRegistry


class ScriptedModel:
    def __init__(self, answers):
        self.answers = list(answers)
        self.requests = []

    async def complete(self, messages, tools):
        self.requests.append((copy.deepcopy(messages), copy.deepcopy(tools)))
        return self.answers.pop(0)


def tool_call(arguments='{"a": 3, "b": 4}', *, reasoning=None):
    message = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "sum-1", "type": "function", "function": {"name": "add", "arguments": arguments}}
    ]}
    if reasoning is not None:
        message["reasoning_details"] = reasoning
    return Completion(message, {"cost": 0.001}, "tool_calls")


class RuntimeReuseTests(unittest.IsolatedAsyncioTestCase):
    def registry(self):
        registry = ToolRegistry()
        registry.register({"type": "function", "function": {
            "name": "add", "parameters": {"type": "object", "properties": {
                "a": {"type": "integer"}, "b": {"type": "integer"}
            }}
        }}, lambda args: {"ok": True, "sum": args["a"] + args["b"]})
        return registry

    async def test_same_core_runs_unrelated_arithmetic_tool(self):
        reasoning = [{"type": "reasoning.encrypted", "data": "opaque-value", "index": 0}]
        model = ScriptedModel([tool_call(reasoning=reasoning), Completion({"content": "7"}, {"cost": 0.001}, "stop")])
        result = await AgentRunner(model).run([{"role": "user", "content": "3+4"}], self.registry())
        self.assertEqual(result.reply, "7")
        self.assertEqual(result.events[0]["name"], "add")
        second_messages, second_tools = model.requests[1]
        self.assertEqual(second_messages[-2]["reasoning_details"], reasoning)
        self.assertEqual(json.loads(second_messages[-1]["content"])["sum"], 7)
        self.assertEqual(second_messages[-1]["tool_call_id"], "sum-1")
        self.assertTrue(second_tools)
        self.assertEqual(result.usage["requests"], 2)

    async def test_invalid_json_array_returns_tool_error_and_recovers(self):
        model = ScriptedModel([tool_call('[]'), Completion({"content": "Уточните числа"})])
        result = await AgentRunner(model).run([], self.registry())
        self.assertEqual(result.events[0]["status"], "error")
        response = json.loads(model.requests[1][0][-1]["content"])
        self.assertEqual(response["error"]["code"], "invalid_arguments")

    async def test_truncated_tool_call_is_never_executed(self):
        completion = tool_call()
        completion.finish_reason = "length"
        result = await AgentRunner(ScriptedModel([completion])).run([], self.registry())
        self.assertEqual(result.stopped, "token_limit")
        self.assertEqual(result.events, [])

    async def test_budget_blocks_next_provider_request(self):
        model = ScriptedModel([tool_call()])
        with self.assertRaises(BudgetExceeded):
            await AgentRunner(model, session_budget_usd=0.001).run([], self.registry())
        self.assertEqual(len(model.requests), 1)

    async def test_step_limit_ends_loop(self):
        model = ScriptedModel([tool_call()])
        result = await AgentRunner(model, max_steps=1).run([], self.registry())
        self.assertEqual(result.stopped, "step_limit")
        self.assertEqual(len(model.requests), 1)

    async def test_unknown_tool_does_not_execute_handler(self):
        response = await self.registry().execute("shell", '{}')
        self.assertEqual(response["error"]["code"], "unknown_tool")

    async def test_malformed_call_never_reaches_handler(self):
        completion = Completion({"content": None, "tool_calls": [{"function": "invalid"}]})
        result = await AgentRunner(ScriptedModel([completion])).run([], self.registry())
        self.assertEqual(result.stopped, "invalid_tool_call")
        self.assertEqual(result.events, [])
