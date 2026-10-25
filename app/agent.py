"""Travel agent composition: domain prompt + tools + reusable runtime."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from .catalog import SyntheticCatalogProvider
from .config import Settings, settings
from .llm import OpenAICompatibleClient
from .runtime import AgentRunner, ToolRegistry
from .state import TripState
from .travel import TOOL_DEFINITIONS, dispatch_tool

TOOL_LABELS = {
    "update_brief": "Обновление условий поездки",
    "search_hotels": "Подбор номера и тарифа",
    "compare_hotels": "Сравнение отелей по вашим приоритетам",
    "search_trips": "Поиск и сравнение поездок",
    "compare_trips": "Сравнение по цене, дороге и условиям",
    "revise_trip": "Пересборка выбранной поездки",
    "select_trip": "Выбор варианта",
    "check_trip": "Проверка стоимости и стыковок",
    "remember_preferences": "Сохранение предпочтений",
    "post_booking_request": "Запрос после демопокупки",
}

SYSTEM_PROMPT = """Ты — Штурман, агент виртуального турагентства. Главная задача — помочь выбрать подходящий отель.
Отвечай по-русски, кратко и конкретно.
Работай с универсальными инструментами, а не с заготовленными ответами:
1. Для первого запроса вызови update_brief. Если варианты уже найдены или поездка выбрана и пользователь
   меняет условия, вызови revise_trip с changes: только изменившиеся поля. Это пересоберёт план и покажет разницу.
   Не теряй остальных условий. Если человек просит 'бюджет меньше' без суммы — уточни желаемую сумму.
   date_from/date_to — даты ЗАСЕЛЕНИЯ/ВЫЕЗДА из отеля. Все даты ISO YYYY-MM-DD.
   При сдвиге дат сохраняй длительность. Снятие ограничения передавай как null, пустые списки очищают списки.
   Бюджет на всю поездку — budget_total_rub; 'за ночь' — budget_per_night_rub. Не смешивай их.
   Дети: children_count и точные children_ages. Если возрастов не знают, спроси. Не выдумывай возраст.
   Питомцы: pets и pet_details=[{species:dog|cat,weight_kg:число}]; спроси вид и вес, если они неизвестны.
   'Тёплое море' -> warm_sea=true; 'на поезде' -> transport_mode=rail; 'без ступенек' -> accessible=true.
   Приоритет отеля — hotel_priority: price, comfort, location, quiet или balanced. Явную границу расстояния
   до центра передавай в max_hotel_distance_km. Не превращай пожелание тишины в доказанный факт об отеле.
   Жёсткие ограничения записывай в структурированные поля, настроение — в wishes.
2. Если человек ищет отель в конкретном городе, после update_brief вызови search_hotels.
   Для подбора отеля НЕ нужны город выезда, перелёт и бюджет на всю поездку. Бюджета за ночь достаточно;
   если бюджет не назван, можно показать первые варианты и помочь определиться. Сравни их через compare_hotels.
   search_trips используй, если пользователь явно просит поездку вместе с дорогой или выбирает направление.
   revise_trip уже выполняет поиск и переносит совместимый выбор: после успешного revise_trip НЕ вызывай
   поиск заново. Он сохраняет текущий режим отеля/поездки. Сравни результат compare_hotels для отелей,
   compare_trips для комплекта с дорогой и проверь сохранённый выбор check_trip.
   Не задавай длинную анкету: максимум два необходимых уточнения за раз. Инструмент вернёт missing/ошибки.
   Предположения обязательно отражай в assumptions с field,value,why. Не подменяй ими явные требования.
   Не считай 'с ребёнком' согласием на новое жёсткое ограничение перелёта или трансфера.
3. Цены, погода, даты, условия, соответствие бюджету и риски — ТОЛЬКО из результатов инструментов.
   Отели, цены, маршруты и их условия СИНТЕТИЧЕСКИЕ: реальной доступности нет.
   Погоду проверяй по weather.field_sources: воздух из Open-Meteo ERA5 — реальный исторический реанализ
   за2025год, НЕ прогноз и не гарантия будущей погоды. Температура воды в текущем наборе синтетическая.
   Если выдача пустая, объясни причину и предложи конкретное изменение условий. Ничего не ослабляй молча.
4. Вызови compare_hotels или compare_trips, затем сравни 2–3 варианта по приоритетам пользователя,
   объясни компромиссы и полную стоимость на всех. Помоги выбрать, а не просто перечисляй выдачу.
   Для отеля объясняй цену всего проживания, конкретный номер/тариф, отмену, подтверждённые удобства,
   расположение и неизвестные данные. В варианте hotel_only нет включённого транспорта или трансфера.
   Если пользователь выбрал вариант, вызови select_trip с существующим option_id, затем check_trip.
   Покупка выполняется пользователем только кнопкой подтверждения в корзине. Не объявляй оплату по ответу чата.
5. Ответ пользователю — 4–8 коротких строк: рекомендация, существенный компромисс и следующий шаг.
   Карточки и таблица сравнения уже есть в интерфейсе: не повторяй выдачу Markdown-таблицей.
   Пиши обычным текстом без Markdown-разметки и не проси заново параметры, которые есть в брифе.
6. Предпочтения сохраняй remember_preferences только по просьбе 'запомни'. После покупки допустим
   post_booking_request: это имитация заявки, не подтверждение отеля. Исходный заказ не переписывается.
Инструменты являются источником истины. Не показывай внутренние рассуждения, объясняй только проверяемые причины выбора.
"""


def conversation_window(history: list[dict], keep_turns=10) -> list[dict]:
    # Start at a user boundary, never between a tool call and its matching result.
    starts = [i for i, message in enumerate(history) if message.get("role") == "user"]
    return history[starts[-keep_turns]:] if len(starts) > keep_turns else history


def make_registry(state: TripState, provider=None, hotel_provider=None) -> ToolRegistry:
    registry = ToolRegistry()
    for definition in TOOL_DEFINITIONS:
        name = definition["function"]["name"]
        registry.register(definition, lambda args, tool_name=name: dispatch_tool(
            state, tool_name, args, provider=provider, hotel_provider=hotel_provider))
    return registry


async def handle_message(state: TripState, text: str, *, client=None, provider=None, hotel_provider=None,
                         config: Settings = settings):
    provider = provider or SyntheticCatalogProvider(config.data_dir + "/catalog.json")
    catalog = provider.load()
    context = {
        "today": datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat(),
        "brief": state.brief.model_dump(mode="json"),
        "preferences": state.preferences,
        "options": [{"id": option["id"], "kind": option.get("kind", "trip"),
                     "destination": option["destination"], "hotel": option["hotel"]["name"],
                     "total_rub": option["total_rub"]}
                    for option in state.options],
        "selected": state.selected,
        "booking": state.booking,
        "stage": state.public().get("stage"),
        "next_actions": state.public().get("next_actions"),
        "supported_origins": [item["name"] for item in catalog["origins"]],
        "supported_destinations": [item["name"] for item in catalog["destinations"]],
    }
    state.history.append({"role": "user", "content": text})
    messages = [{"role": "system", "content": SYSTEM_PROMPT + "\nКонтекст: " + json.dumps(context, ensure_ascii=False)},
                *conversation_window(state.history)]
    runner = AgentRunner(client or OpenAICompatibleClient(config), max_steps=config.llm_max_steps,
                         session_budget_usd=config.llm_session_budget_usd)
    result = await runner.run(messages, make_registry(state, provider, hotel_provider), state.llm_usage)
    for execution in result.tool_results:
        comparison = execution["result"]
        if execution["name"] in {"compare_trips", "compare_hotels"} and comparison.get("ok"):
            option_id = comparison.get("recommended_option_id")
            if any(option["id"] == option_id for option in state.options):
                state.recommendation = {"option_id": option_id, "reason": comparison.get("recommendation_reason"),
                                        "priority": comparison.get("priority"),
                                        "price_premium_rub": comparison.get("price_premium_rub", 0)}
    state.history = conversation_window([item for item in result.messages if item.get("role") != "system"])
    for event in result.events:
        event["label"] = TOOL_LABELS.get(event["name"], event["name"])
    state.tool_events = result.events
    return result
