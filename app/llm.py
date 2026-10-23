import httpx

from .config import settings


class LLMNotConfigured(RuntimeError):
    pass


async def chat(messages: list[dict], tools: list[dict] | None = None) -> dict:
    """Запрос к OpenAI-совместимому /chat/completions, возвращает message первого варианта.

    temperature не передаём: часть новых моделей принимает только значение по умолчанию.
    """
    if not settings.llm_api_key:
        raise LLMNotConfigured("LLM_API_KEY не задан")

    payload: dict = {"model": settings.llm_model, "messages": messages}
    if tools:
        payload["tools"] = tools

    async with httpx.AsyncClient(timeout=settings.llm_timeout) as client:
        resp = await client.post(
            f"{settings.llm_base_url}/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
        )
        resp.raise_for_status()
    return resp.json()["choices"][0]["message"]
