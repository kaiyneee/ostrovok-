"""Reusable bounded tool-calling runtime; deliberately unaware of travel and HTTP routes."""

import asyncio
import copy
import inspect
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .contracts import ModelClient

log = logging.getLogger(__name__)


class BudgetExceeded(RuntimeError):
    pass


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, tuple[dict, Callable]] = {}

    def register(self, definition: dict, handler: Callable) -> None:
        name = definition["function"]["name"]
        if name in self._tools:
            raise ValueError(f"duplicate tool: {name}")
        self._tools[name] = (copy.deepcopy(definition), handler)

    @property
    def definitions(self) -> list[dict]:
        return [copy.deepcopy(item[0]) for item in self._tools.values()]

    async def execute(self, name: str, raw_arguments: str) -> dict:
        if name not in self._tools:
            return {"ok": False, "error": {"code": "unknown_tool", "message": "Инструмент недоступен"}}
        try:
            args = json.loads(raw_arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError("Аргументы инструмента должны быть JSON-объектом")
        except (ValueError, TypeError):
            return {"ok": False, "error": {"code": "invalid_arguments", "message": "Нужен корректный JSON-объект"}}
        try:
            result = self._tools[name][1](args)
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, timeout=15)
            if not isinstance(result, dict):
                raise TypeError("tool result must be a dict")
            return result
        except Exception:
            log.exception("Tool failed: %s", name)
            return {"ok": False, "error": {"code": "tool_failed", "message": "Не удалось выполнить инструмент"}}


@dataclass
class RunResult:
    reply: str
    messages: list[dict]
    events: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    stopped: str = "completed"
    tool_results: list[dict] = field(default_factory=list)


def add_usage(total: dict, usage: dict) -> None:
    prompt = max(0, int(usage.get("prompt_tokens") or 0))
    output = max(0, int(usage.get("completion_tokens") or 0))
    # Pricing belongs to the adapter; the runtime knows neither models nor rates.
    cost = usage.get("cost") or 0
    for key, amount in [("requests", 1), ("prompt_tokens", prompt), ("completion_tokens", output)]:
        total[key] = total.get(key, 0) + amount
    total["cost_usd"] = round(total.get("cost_usd", 0.0) + max(0, float(cost)), 10)
    total["cost_estimated"] = total.get("cost_estimated", False) or usage.get("cost_estimated", False)


class AgentRunner:
    def __init__(self, client: ModelClient, *, max_steps=6, session_budget_usd=0.25):
        self.client = client
        self.max_steps = max_steps
        self.session_budget_usd = session_budget_usd

    async def run(self, messages: list[dict], registry: ToolRegistry, usage: dict | None = None) -> RunResult:
        messages = copy.deepcopy(messages)
        usage = usage if usage is not None else {}
        events = []
        tool_results = []
        for _ in range(self.max_steps):
            if usage.get("cost_usd", 0.0) >= self.session_budget_usd:
                raise BudgetExceeded("Достигнут лимит расходов этой сессии")
            completion = await self.client.complete(messages, registry.definitions)
            add_usage(usage, completion.usage)
            message = completion.message
            if completion.finish_reason == "length":
                reply = "Ответ модели достиг лимита длины. Уточните запрос или повторите шаг; незавершённые действия не выполнены."
                messages.append({"role": "assistant", "content": reply})
                return RunResult(reply, messages, events, dict(usage), "token_limit", tool_results)
            calls = message.get("tool_calls") or []
            if not isinstance(calls, list) or len(calls) > 8:
                reply = "Модель запросила слишком много действий. Разделите запрос на несколько шагов."
                messages.append({"role": "assistant", "content": reply})
                return RunResult(reply, messages, events, dict(usage), "tool_limit", tool_results)
            if calls and any(
                not isinstance(call, dict) or not isinstance(call.get("id"), str) or not call["id"]
                or not isinstance(call.get("function"), dict)
                or not isinstance(call["function"].get("name"), str)
                or not isinstance(call["function"].get("arguments", "{}"), str)
                for call in calls
            ):
                reply = "Модель вернула некорректный вызов инструмента. Действие не выполнено; повторите запрос."
                messages.append({"role": "assistant", "content": reply})
                return RunResult(reply, messages, events, dict(usage), "invalid_tool_call", tool_results)
            # Preserve opaque reasoning_details exactly across tool continuations.
            assistant = {key: copy.deepcopy(value) for key, value in message.items()
                         if key in {"role", "content", "tool_calls", "reasoning", "reasoning_details", "provider_state"}}
            assistant["role"] = "assistant"
            messages.append(assistant)
            if not calls:
                content = message.get("content")
                reply = content.strip() if isinstance(content, str) else ""
                if not reply:
                    reply = "Модель вернула пустой ответ. Попробуйте повторить сообщение."
                    messages[-1] = {"role": "assistant", "content": reply}
                return RunResult(reply, messages, events, dict(usage), tool_results=tool_results)
            for call in calls:
                fn = call.get("function") or {}
                name = fn.get("name", "")
                started = time.monotonic()
                result = await registry.execute(name, fn.get("arguments", "{}"))
                tool_results.append({"name": name, "result": copy.deepcopy(result)})
                events.append({"name": name, "status": "ok" if result.get("ok", True) else "error",
                               "duration_ms": round((time.monotonic() - started) * 1000)})
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "content": json.dumps(result, ensure_ascii=False, default=str)})
        reply = "Достигнут лимит шагов агента. Уже полученные данные сохранены; продолжите следующим сообщением."
        messages.append({"role": "assistant", "content": reply})
        return RunResult(reply, messages, events, dict(usage), "step_limit", tool_results)
