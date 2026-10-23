"""Быстрая проверка модели: отвечает ли она и умеет ли вызывать инструменты.

Запуск: python -m app.llm_check  (или make check-llm, если контейнер уже поднят)
"""
import asyncio
import sys

from .config import settings
from .llm import chat

WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Погода в городе",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}


async def main() -> int:
    print(f"Модель: {settings.llm_model} ({settings.llm_base_url})")
    msg = await chat(
        [{"role": "user", "content": "Какая сейчас погода в Казани? Узнай через инструмент."}],
        tools=[WEATHER_TOOL],
    )
    calls = msg.get("tool_calls") or []
    if calls:
        fn = calls[0]["function"]
        print(f"OK: модель вызвала {fn['name']} с аргументами {fn['arguments']}")
        return 0
    print("Модель ответила текстом и не вызвала инструмент:")
    print(msg.get("content"))
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
