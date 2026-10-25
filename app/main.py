import asyncio
import logging
import time
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import handle_message
from .config import Settings, settings
from .llm import LLMNotConfigured, LLMResponseError
from .runtime import BudgetExceeded
from .state import TripState
from .storage import PostgreSQLSessionStore, SQLiteSessionStore, SessionStore
from .travel import perform_action

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"
SESSION_PATTERN = r"^[a-f0-9]{32}$"


class SessionIn(BaseModel):
    session_id: str | None = Field(default=None, pattern=SESSION_PATTERN)


class ChatIn(SessionIn):
    message: str = Field(min_length=1, max_length=4000)


class ActionIn(SessionIn):
    action: str = Field(min_length=1, max_length=50)
    args: dict = Field(default_factory=dict)


def create_app(*, database_path=None, client=None, catalog_provider=None, hotel_provider=None,
               repository: SessionStore | None = None,
               config: Settings = settings) -> FastAPI:
    app = FastAPI(title="Штурман", description="Travel tools on a reusable bounded agent runtime")
    store = repository
    if store is None:
        store = PostgreSQLSessionStore(config.database_url) if config.database_url and database_path is None else SQLiteSessionStore(database_path or config.database_path)
    app.state.store = store
    app.state.session_locks = {}
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def load(sid):
        data = store.load(sid)
        return TripState.model_validate(data) if data else TripState(session_id=sid)

    def save(state):
        store.save(state.session_id, state.model_dump(mode="json"))

    def envelope(state, **extra):
        return {
            "session_id": state.session_id,
            "state": state.public(),
            "messages": [{"role": item["role"], "content": item["content"]}
                         for item in state.history if item.get("role") in {"user", "assistant"}
                         and not item.get("tool_calls") and isinstance(item.get("content"), str)],
            "provider": {"configured": client is not None or bool(config.llm_api_key),
                         "model": config.llm_model, "status": "ready" if client is not None or config.llm_api_key else "not_configured"},
            **extra,
        }

    def lock_for(sid):
        # One app worker owns the turn lock. The default launch uses one worker.
        return app.state.session_locks.setdefault(sid, asyncio.Lock())

    @app.get("/health")
    def health():
        return {"status": "ok", "model_configured": client is not None or bool(config.llm_api_key), "data_source": "synthetic"}

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/state")
    async def api_state(session_id: str | None = Query(default=None, pattern=SESSION_PATTERN)):
        sid = session_id or uuid4().hex
        async with lock_for(sid):
            state = load(sid)
            save(state)
            return envelope(state)

    @app.post("/api/chat")
    async def api_chat(body: ChatIn):
        if not body.message.strip():
            return JSONResponse({"error": "empty_message", "message": "Введите сообщение"}, status_code=400)
        sid = body.session_id or uuid4().hex
        async with lock_for(sid):
            state = load(sid)
            had_options = bool(state.options)
            started = time.monotonic()
            try:
                result = await handle_message(state, body.message.strip(), client=client, provider=catalog_provider,
                                              hotel_provider=hotel_provider, config=config)
            except (LLMNotConfigured, LLMResponseError, BudgetExceeded, httpx.HTTPError) as exc:
                if isinstance(exc, LLMNotConfigured):
                    code, status, message = "model_not_configured", 503, "Модель не подключена. Задайте LLM_API_KEY в окружении сервера и перезапустите приложение."
                elif isinstance(exc, BudgetExceeded):
                    code, status, message = "session_budget", 402, str(exc)
                else:
                    code, status, message = "model_unavailable", 502, "Модель временно недоступна. Параметры поездки сохранены; повторите сообщение."
                    log.warning("Model request failed: %s", type(exc).__name__)
                state.history.append({"role": "assistant", "content": message})
                save(state)
                store.record(sid, "chat", round((time.monotonic() - started) * 1000), 0, False)
                return JSONResponse(envelope(state, error=code, message=message), status_code=status)
            elapsed = round((time.monotonic() - started) * 1000)
            save(state)
            store.record(sid, "chat", elapsed, len(result.events), result.stopped == "completed")
            if state.options and not had_options:
                store.record(sid, "recommendation", 0, 0, True)
            return envelope(state, reply=result.reply, tool_events=result.events, usage=result.usage,
                            elapsed_ms=elapsed, stopped=result.stopped)

    @app.post("/api/action")
    async def api_action(body: ActionIn):
        sid = body.session_id or uuid4().hex
        async with lock_for(sid):
            state = load(sid)
            previous_count = len(state.bookings)
            result = perform_action(state, body.action, body.args, provider=catalog_provider, hotel_provider=hotel_provider)
            if not result.get("ok", True):
                error = result.get("error") or {}
                code = error.get("code", "invalid_action")
                return JSONResponse(envelope(state, error=code, message=error.get("message", "Действие не выполнено")),
                                    status_code=409 if "stale" in code or "revision" in code else 400)
            if body.action == "reset_trip":
                state.history = []
            save(state)
            if body.action == "confirm_booking" and len(state.bookings) > previous_count:
                store.record(sid, "purchase", 0, 0, True)
            return envelope(state, reply=result.get("message") or result.get("reply"), result=result)

    @app.get("/api/metrics")
    async def api_metrics(session_id: str = Query(pattern=SESSION_PATTERN)):
        async with lock_for(session_id):
            state = load(session_id)
            return {**store.metrics(session_id), "llm_usage": state.llm_usage,
                    "catalog": "synthetic", "bookings": len(state.bookings),
                    "demo_gmv_rub": sum(item["total_rub"] for item in state.bookings),
                    "money_note": "Стоимость демонстрационных заказов; реальных платежей и выручки нет"}

    return app


app = create_app()
