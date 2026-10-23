import json
import logging
from datetime import date

from pydantic import ValidationError

from .llm import chat
from .state import Assumption, Brief, TripState

log = logging.getLogger(__name__)

MAX_STEPS = 6

SYSTEM_PROMPT = """Ты — агент Островка. Помогаешь человеку пройти путь от идеи поездки до покупки: понять, чего он хочет, подобрать направление, отели и дорогу, сравнить варианты и собрать поездку в корзину.

Как работать:
- Каждое новое сообщение сначала разбирай через update_brief. Записывай и явные требования, и скрытые: «с ребёнком» значит семейный номер и короткий трансфер, «без долгих перелётов» — прямой рейс примерно до 5 часов.
- Если чего-то не хватает, но это можно разумно предположить, предположи сам и запиши в assumptions с объяснением. Пользователь увидит предположения и поправит.
- Спрашивай, только если без ответа нельзя двигаться дальше или неверное предположение дорого обойдётся (например, возраст ребёнка влияет на цену). Не больше двух вопросов за раз.
- Цены, расписания, погоду, условия отмены и любые другие факты бери только из инструментов, не придумывай их. Если данных нет, прямо говори: «нет данных».
- Отвечай по-русски, коротко и по делу.

Сегодня {today}.
Текущий бриф: {brief}"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "update_brief",
            "description": (
                "Обновить бриф поездки. Передавай только поля, которые изменились; "
                "списки передавай целиком."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string", "description": "Город отправления"},
                    "destinations": {"type": "array", "items": {"type": "string"}},
                    "date_from": {"type": "string", "description": "Дата заезда, YYYY-MM-DD"},
                    "date_to": {"type": "string", "description": "Дата выезда, YYYY-MM-DD"},
                    "month": {"type": "integer", "description": "Месяц, если точных дат нет"},
                    "nights": {"type": "integer"},
                    "adults": {"type": "integer"},
                    "children_ages": {"type": "array", "items": {"type": "integer"}},
                    "pets": {"type": "array", "items": {"type": "string"}},
                    "budget_total_rub": {"type": "integer", "description": "Бюджет на всю поездку"},
                    "budget_level": {"type": "string", "enum": ["low", "mid", "high"]},
                    "max_travel_hours": {"type": "number", "description": "Сколько часов в дороге в одну сторону готовы терпеть"},
                    "wishes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Пожелания и настроение: тёплое море, тихо, экскурсии",
                    },
                    "assumptions": {
                        "type": "array",
                        "description": "Что ты предположил сам, без слов пользователя",
                        "items": {
                            "type": "object",
                            "properties": {
                                "field": {"type": "string", "description": "Имя поля брифа, например origin или nights"},
                                "value": {"type": "string"},
                                "why": {"type": "string"},
                            },
                            "required": ["field", "value", "why"],
                        },
                    },
                },
            },
        },
    },
]


def _update_brief(state: TripState, args: dict) -> dict:
    new_assumptions = [Assumption.model_validate(a) for a in args.pop("assumptions", None) or []]
    changes = {k: v for k, v in args.items() if v is not None}
    merged = Brief.model_validate({**state.brief.model_dump(), **changes})

    # Если поле задали заново, старое предположение по нему больше не нужно
    touched = set(changes) | {a.field for a in new_assumptions}
    merged.assumptions = [a for a in merged.assumptions if a.field not in touched] + new_assumptions

    state.brief = merged
    return {"ok": True, "brief": merged.model_dump(mode="json", exclude_none=True)}


TOOL_HANDLERS = {"update_brief": _update_brief}


def run_tool(state: TripState, name: str, raw_args: str | None) -> dict:
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return {"ok": False, "error": f"нет инструмента {name}"}
    try:
        return handler(state, json.loads(raw_args or "{}"))
    except (json.JSONDecodeError, ValidationError) as e:
        log.warning("tool %s: bad arguments: %s", name, e)
        return {"ok": False, "error": str(e)}


async def handle_message(state: TripState, text: str) -> str:
    state.history.append({"role": "user", "content": text})
    system = SYSTEM_PROMPT.format(
        today=date.today().isoformat(),
        brief=state.brief.model_dump_json(exclude_none=True),
    )
    messages = [{"role": "system", "content": system}, *state.history[-20:]]

    for _ in range(MAX_STEPS):
        msg = await chat(messages, tools=TOOLS)
        calls = msg.get("tool_calls") or []
        if not calls:
            reply = (msg.get("content") or "").strip() or "Обновил бриф, посмотрите панель справа."
            state.history.append({"role": "assistant", "content": reply})
            return reply

        messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
        for call in calls:
            fn = call["function"]
            result = run_tool(state, fn["name"], fn.get("arguments"))
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

    log.warning("agent hit MAX_STEPS for session %s", state.session_id)
    return "Не получилось довести шаг до конца. Попробуйте переформулировать запрос."
