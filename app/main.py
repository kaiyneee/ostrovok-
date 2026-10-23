import logging
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agent import handle_message
from .llm import LLMNotConfigured
from .state import TripState

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="Штурман")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Пока сессии живут в памяти процесса; позже переедут в SQLite
sessions: dict[str, TripState] = {}


class ChatIn(BaseModel):
    session_id: str | None = None
    message: str


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/chat")
async def api_chat(body: ChatIn) -> dict:
    sid = body.session_id or uuid4().hex
    state = sessions.setdefault(sid, TripState(session_id=sid))
    try:
        reply = await handle_message(state, body.message)
    except LLMNotConfigured:
        reply = (
            "Модель не подключена: укажите LLM_API_KEY (и при необходимости LLM_BASE_URL, LLM_MODEL) "
            "в .env и перезапустите контейнер."
        )
    except httpx.HTTPError:
        log.exception("LLM request failed")
        reply = "Не удалось связаться с моделью. Подробности в логах контейнера."
    return {"session_id": sid, "reply": reply, "state": state.public()}
