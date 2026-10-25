"""Travel business rules and tool adapter, independent of LLM and HTTP clients."""

from collections import Counter
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from math import ceil
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from .catalog import CatalogProvider, SyntheticCatalogProvider
from .hotels import HotelOffer, HotelPet, HotelProvider, HotelQuery, HotelSelectionPolicy, LocalCatalogHotelProvider
from .state import Assumption, Brief, TripState
from .weather import SnapshotWeatherProvider, WeatherProvider


class DomainError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}


def _tool(name: str, description: str, properties: dict, required: list | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": required or [], "additionalProperties": False},
    }}


_brief_schema = Brief.model_json_schema()
_brief_parameters = {"type": "object", "properties": _brief_schema["properties"],
                     "$defs": _brief_schema.get("$defs", {}), "additionalProperties": False}
TOOL_DEFINITIONS = [
    {"type": "function", "function": {
        "name": "update_brief",
        "description": "Обновить только изменившиеся поля поездки. null очищает поле; списки передаются целиком. Даты — заезд/выезд. Старые варианты пересчитываются после поиска.",
        "parameters": _brief_parameters,
    }},
    _tool("search_trips", "Найти совместимые демонстрационные поездки по текущему брифу. Вернёт полную стоимость, ограничения, стыковки и причины; без дат — явно обозначенную оценку.",
          {"limit": {"type": "integer", "minimum": 1, "maximum": 20}}),
    _tool("search_hotels", "Подобрать только проживание в одном городе по текущему брифу. Город отправления и общий бюджет поездки не нужны; бюджет за ночь означает все комнаты и доплаты. Возвращает конкретные номера и тарифы, объяснение выбора и неизвестные условия.",
          {"limit": {"type": "integer", "minimum": 1, "maximum": 20}}),
    _tool("compare_trips", "Сравнить до трёх уже найденных вариантов по прозрачным критериям. Не меняет выбор, ограничения или цену; объясняет доплату за комфорт.",
          {"option_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 3, "uniqueItems": True},
           "priority": {"type": "string", "enum": ["budget", "price", "comfort", "time", "balanced", "location", "quiet"]}}),
    _tool("compare_hotels", "Сравнить до трёх найденных предложений проживания по полной цене, комфорту, локации и подтверждённой тишине. Не меняет выбор и не покупает отель.",
          {"option_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 3, "uniqueItems": True},
           "priority": {"type": "string", "enum": ["price", "budget", "comfort", "location", "quiet", "balanced"]}}),
    {"type": "function", "function": {
        "name": "revise_trip",
        "description": "Атомарно изменить существующую поездку и пересобрать варианты без потери остальных договорённостей. Если прежние отель, направление и транспорт доступны — сохранить выбор на новом расчёте. Не покупает поездку.",
        "parameters": {"type": "object", "properties": {
            "changes": {"type": "object", "properties": _brief_schema["properties"], "additionalProperties": False}},
            "$defs": _brief_schema.get("$defs", {}), "required": ["changes"], "additionalProperties": False},
    }},
    _tool("select_trip", "Добавить найденный вариант в текущий план. Это не покупка.",
          {"option_id": {"type": "string"}}, ["option_id"]),
    _tool("check_trip", "Проверить цену, даты, трансферы и ограничения выбранного или указанного варианта.",
          {"option_id": {"type": "string"}}),
    _tool("remember_preferences", "Сохранить явно согласованные предпочтения между сессиями. Не записывай предположения о человеке.",
          {"preferences": {"type": "object", "description": "Поля origin, wishes, meal, transport_mode, accessible, max_travel_hours, max_transfer_minutes, refundable, pets, hotel_priority, max_hotel_distance_km, required_amenities, preferred_amenities, quiet_required"}}, ["preferences"]),
    _tool("post_booking_request", "Создать только демонстрационную заявку к уже купленной поездке. Не гарантирует принятие отелем, возврат или изменение билетов.",
          {"type": {"type": "string", "enum": ["early_check_in", "change_dates", "transfer", "reminder", "cancellation", "other"]},
           "details": {"type": "string"}, "reference": {"type": "string"}}, ["type", "details"]),
]

_MEAL = {"none": "без питания", "breakfast": "завтрак", "half_board": "завтрак и ужин", "all_inclusive": "всё включено"}
_MEAL_DAILY = {"none": 0, "breakfast": 600, "half_board": 1400, "all_inclusive": 2500}
_PREFERENCES = {"origin", "wishes", "meal", "transport_mode", "accessible", "max_travel_hours", "max_transfer_minutes", "refundable", "pets",
                "hotel_priority", "max_hotel_distance_km", "required_amenities", "preferred_amenities", "quiet_required"}


def _normalized(value: str) -> str:
    return value.lower().strip().replace("ё", "е")


def _aliases(record: dict) -> set[str]:
    return {_normalized(v) for v in [record["name"], *record.get("aliases", [])]}


def _assumption(field: str, value, why: str) -> dict:
    return {"field": field, "value": str(value), "why": why}


class TravelService:
    def __init__(self, provider: CatalogProvider | None = None, weather_provider: WeatherProvider | None = None,
                 hotel_provider: HotelProvider | None = None):
        self.provider = provider or SyntheticCatalogProvider()
        self.weather_provider = weather_provider or SnapshotWeatherProvider()
        self.hotel_provider = hotel_provider or LocalCatalogHotelProvider(self.provider)
        self.hotel_policy = HotelSelectionPolicy()

    def update_brief(self, state: TripState, args: dict) -> dict:
        patch = deepcopy(args)
        incoming_assumptions = patch.pop("assumptions", []) or []
        old = state.brief.model_dump()
        defaults = Brief().model_dump()
        unknown = set(patch) - set(defaults)
        if unknown:
            raise DomainError("invalid_brief", "Неизвестные поля брифа", {"fields": sorted(unknown)})
        # null means clear, including non-optional list/default fields.
        changes = {k: defaults[k] if v is None else v for k, v in patch.items()}
        merged = {**old, **changes}
        if "month" in changes and changes["month"] and not ({"date_from", "date_to"} & set(changes)):
            merged["date_from"], merged["date_to"] = None, None
        start, end = merged.get("date_from"), merged.get("date_to")
        start = date.fromisoformat(start) if isinstance(start, str) else start
        end = date.fromisoformat(end) if isinstance(end, str) else end
        duration = old.get("nights")
        if not duration and old.get("date_from") and old.get("date_to"):
            duration = (old["date_to"] - old["date_from"]).days
        if "date_from" in changes and start and "date_to" not in changes and "nights" not in changes and duration:
            end = start + timedelta(days=duration)
            merged["date_to"] = end
        elif "nights" in changes and changes["nights"] and start and "date_to" not in changes:
            end = start + timedelta(days=changes["nights"])
            merged["date_to"] = end
        if start and end:
            if "nights" not in changes:
                merged["nights"] = (end - start).days
        if "children_ages" in changes and "children_count" not in changes:
            merged["children_count"] = len(changes["children_ages"])
        if "pets" in changes and changes["pets"] != old["pets"] and "pet_details" not in changes:
            merged["pet_details"] = []
        new_assumptions = [Assumption.model_validate(a) for a in incoming_assumptions]
        touched = set(changes) | {a.field for a in new_assumptions}
        merged["assumptions"] = [a for a in state.brief.assumptions if a.field not in touched] + new_assumptions
        state.brief = Brief.model_validate(merged)
        state.options, state.selected = [], None
        state.recommendation = None
        state.last_change = None
        state.revision += 1
        return {"ok": True, "brief": state.brief.model_dump(mode="json"), "revision": state.revision,
                "message": "Бриф обновлён. Прежние расчёты сброшены; покупки сохранены."}

    def _dates(self, brief: Brief) -> tuple[date, date, list, bool]:
        assumptions, estimate = [], False
        if brief.date_from:
            start = brief.date_from
            if brief.date_to:
                end = brief.date_to
            elif brief.nights:
                end = start + timedelta(days=brief.nights)
            else:
                raise DomainError("missing_fields", "Уточните дату выезда или число ночей", {"missing_fields": ["date_to_or_nights"]})
        elif brief.date_to:
            if not brief.nights:
                raise DomainError("missing_fields", "Уточните дату заезда или число ночей", {"missing_fields": ["date_from_or_nights"]})
            end, start = brief.date_to, brief.date_to - timedelta(days=brief.nights)
        else:
            estimate = True
            today = date.today()
            month = brief.month or (today.month % 12 + 1)
            year = today.year + int(month < today.month or (month == today.month and today.day > 15))
            start = date(year, month, 15)
            nights = brief.nights or 7
            end = start + timedelta(days=nights)
            assumptions.append(_assumption("date_from", start, "Для вдохновения взята условная середина месяца; это не согласованные даты"))
            if not brief.nights:
                assumptions.append(_assumption("nights", nights, "Для сравнения взята неделя; длительность можно изменить"))
        if start < date.today():
            raise DomainError("past_dates", "Дата заезда уже прошла; уточните год или новые даты")
        return start, end, assumptions, estimate

    def _hotel_query(self, brief: Brief) -> tuple[HotelQuery, list, bool]:
        missing = []
        if not brief.destinations:
            missing.append("destinations")
        elif len(brief.destinations) != 1:
            raise DomainError("one_destination_required", "Для подбора отеля выберите один конкретный город")
        if not brief.adults:
            missing.append("adults")
        if (brief.children_count is not None and brief.children_count != len(brief.children_ages)) or (
            not brief.children_ages and brief.children_count is None and any("реб" in _normalized(w) for w in brief.wishes)
        ):
            missing.append("children_ages")
        if len(brief.pets) != len(brief.pet_details):
            missing.append("pet_details")
        if missing:
            raise DomainError("missing_fields", "Для подбора проживания уточните: " + ", ".join(missing), {"missing_fields": missing})
        start, end, assumptions, estimate = self._dates(brief)
        query = HotelQuery(
            destination=brief.destinations[0], check_in=start, check_out=end, adults=brief.adults,
            children_ages=brief.children_ages, rooms=brief.rooms,
            pets=[HotelPet(species=p.species, weight_kg=p.weight_kg) for p in brief.pet_details],
            accessible=brief.accessible, meal=brief.meal, refundable=brief.refundable,
            budget_total_rub=brief.budget_total_rub, budget_per_night_rub=brief.budget_per_night_rub,
            max_distance_km=brief.max_hotel_distance_km, required_amenities=brief.required_amenities,
            preferred_amenities=brief.preferred_amenities, quiet_required=brief.quiet_required,
            priority=brief.hotel_priority,
        )
        return query, assumptions, estimate

    def search_hotels(self, state: TripState, args: dict, *, preserve: dict | None = None) -> dict:
        limit = args.get("limit", 6)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise DomainError("invalid_arguments", "limit должен быть целым числом от 1 до 20")
        query, assumptions, estimate = self._hotel_query(state.brief)
        offers = [HotelOffer.model_validate(o) for o in self.hotel_provider.search(query)]
        evaluations = [self.hotel_policy.evaluate(o, query) for o in offers]
        ranked = self.hotel_policy.rank(offers, query, limit=limit)
        if preserve and preserve.get("kind") == "hotel_only":
            identity = preserve["hotel"]
            previous = next((e for e in evaluations if e.eligible and (
                e.offer.hotel_id, e.offer.room_id, e.offer.rate_id
            ) == (identity["id"], identity["room_id"], identity["rate_id"])), None)
            if previous and previous.offer.offer_id not in {e.offer.offer_id for e in ranked}:
                same_hotel = next((i for i, e in enumerate(ranked) if e.offer.hotel_id == previous.offer.hotel_id), None)
                if same_hotel is not None:
                    ranked[same_hotel] = previous
                elif len(ranked) < limit:
                    ranked.append(previous)
                else:
                    ranked[-1] = previous
        rejected = Counter(reason for e in evaluations if not e.eligible for reason in e.rejections)
        revision = state.revision + 1
        # Optional catalog metadata supplies weather/country, never hotel price or eligibility.
        metadata = next((d for d in self.provider.load()["destinations"] if _normalized(query.destination) in _aliases(d)), None)
        options = [self._hotel_option(e, query, revision, assumptions, estimate, metadata) for e in ranked]
        state.brief = state.brief.model_copy(update={"search_mode": "hotel"})
        state.revision, state.options, state.selected, state.recommendation = revision, options, None, None
        return {
            "ok": True, "options": deepcopy(options), "revision": revision, "kind": "hotel_only",
            "assumptions": assumptions, "is_estimate": estimate,
            "rejection_reasons": dict(rejected), "offers_evaluated": len(offers),
            "message": ("Подобрано только проживание: дорога и трансферы не включены. Цена — за все комнаты, ночи и обязательные доплаты. Покупка в приложении демонстрационная."
                        if options else "Совместимых предложений проживания нет; ограничения сохранены. Источник не вернул предложения или обязательные свойства не подтверждены."),
        }

    def _hotel_option(self, evaluation, query, revision, assumptions, estimate, metadata):
        offer = evaluation.offer
        refundable = None if offer.refundable is None else offer.effective_refundable
        cancellation = offer.cancellation_description
        if offer.refundable is True and not refundable:
            cancellation = "Срок бесплатной отмены истёк. " + cancellation
        risks = ["Выбран только отель: дорога и трансферы не включены.", "Подтверждение в приложении имитирует покупку; реального бронирования нет."]
        if offer.data_source != "real":
            risks.append("Цена, доступность и условия локального предложения синтетические.")
        checkout_missing = ["exact_dates"] if estimate else []
        if estimate:
            risks.append("Даты условные; уточните их до демонстрационной покупки.")
        tradeoffs = deepcopy(evaluation.compromises)
        if not query.budget_total_rub and not query.budget_per_night_rub:
            tradeoffs.append("Бюджет не задан: стоимость показана без ограничения по цене.")
        weather = self.weather_provider.get_weather(metadata, query.check_in) if metadata else None
        return {
            "id": f"v{revision}-hotel-{offer.offer_id}", "revision": revision, "kind": "hotel_only",
            "destination": offer.destination, "country": metadata["country"] if metadata else None,
            "hotel": {"id": offer.hotel_id, "name": offer.hotel_name, "room_id": offer.room_id, "rate_id": offer.rate_id,
                      "stars": offer.stars, "rating": offer.rating, "meal": _MEAL.get(offer.meal, "Нет данных"), "meal_code": offer.meal,
                      "refundable": refundable, "cancellation": cancellation,
                      "pet_friendly": offer.pet_friendly, "accessible": offer.accessible,
                      "check_in": offer.check_in_time, "check_out": offer.check_out_time,
                      "description": offer.description, "rooms": offer.rooms,
                      "max_occupancy": offer.max_occupancy_per_room, "quiet": offer.quiet,
                      "distance_to_center_km": offer.distance_to_center_km, "amenities": deepcopy(offer.amenities)},
            "transport": None, "transfer": None, "total_rub": offer.total_rub,
            "breakdown": {"hotel": offer.total_rub},
            "pricing": {"hotel": {"rooms": offer.rooms, "nights": query.nights, "nightly_room_rub": offer.nightly_room_rub,
                                    "supplier_breakdown": deepcopy(offer.price_breakdown),
                                    "meal_total_rub": offer.price_breakdown.get("meal"), "pet_total_rub": offer.price_breakdown.get("pets")},
                        "currency": offer.currency, "mandatory_fees_included": offer.mandatory_fees_included,
                        "scope": "all_rooms_entire_stay"},
            "hotel_offer": offer.model_dump(mode="json"), "hotel_query": query.model_dump(mode="json"),
            "reasons": deepcopy(evaluation.reasons), "tradeoffs": tradeoffs, "risks": risks,
            "fit_score": evaluation.score, "score_components": deepcopy(evaluation.score_components),
            "dates": {"check_in": query.check_in.isoformat(), "check_out": query.check_out.isoformat()},
            "weather": weather, "assumptions": deepcopy(assumptions), "checkout_missing": checkout_missing,
            "is_estimate": estimate, "data_source": offer.data_source,
            "provenance": deepcopy(offer.provenance), "field_sources": deepcopy(offer.field_sources),
        }

    def search_trips(self, state: TripState, args: dict) -> dict:
        limit = args.get("limit", 6)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise DomainError("invalid_arguments", "limit должен быть целым числом от 1 до 20")
        brief = state.brief
        catalog = self.provider.load()
        missing = []
        if not brief.origin:
            missing.append("origin")
        if not brief.adults:
            missing.append("adults")
        if not brief.budget_total_rub:
            missing.append("budget_total_rub")
        if brief.children_count is not None and brief.children_count != len(brief.children_ages):
            missing.append("children_ages")
        if not brief.children_ages and brief.children_count is None and any("реб" in _normalized(w) for w in brief.wishes):
            missing.append("children_ages")
        if missing:
            raise DomainError("missing_fields", "Для расчёта уточните: " + ", ".join(missing), {
                "missing_fields": missing,
                "inspirations": [{"destination": d["name"], "themes": d["themes"], "data_source": "synthetic"} for d in catalog["destinations"][:6]],
            })
        origin = next((o for o in catalog["origins"] if _normalized(brief.origin) in _aliases(o)), None)
        if not origin:
            raise DomainError("unsupported_origin", "Из этого города в демонстрационном каталоге нет маршрутов", {"supported_origins": [o["name"] for o in catalog["origins"]]})
        start, end, assumptions, estimate = self._dates(brief)
        desired = {_normalized(v) for v in brief.destinations}
        destinations = catalog["destinations"]
        if desired:
            known = set().union(*[_aliases(d) | {_normalized(d["country"])} for d in destinations])
            unknown = desired - known
            if unknown:
                raise DomainError("unsupported_destination", "Нет данных по направлениям: " + ", ".join(sorted(unknown)) + ". Маршрут с несколькими остановками пока не рассчитывается.", {"unsupported": sorted(unknown)})
            destinations = [d for d in destinations if desired & (_aliases(d) | {_normalized(d["country"])})]
        state.revision += 1
        state.options, state.selected = [], None
        state.recommendation = None
        state.brief = state.brief.model_copy(update={"search_mode": "trip"})
        rejected, options = Counter(), []
        for destination in destinations:
            if _normalized(origin["name"]) in _aliases(destination):
                rejected["Направление совпадает с городом отправления"] += 1
                continue
            weather = self.weather_provider.get_weather(destination, start)
            air, water = weather["air"], weather["water"]
            warm = brief.warm_sea or any("тепл" in _normalized(w) and "мор" in _normalized(w) for w in brief.wishes)
            if warm and (water is None or water < 22 or air < 24):
                rejected["Сезонная оценка не подтверждает тёплое море: воздух — исторические/резервные данные, вода — синтетика"] += 1
                continue
            for route in destination["transport"]:
                if brief.transport_mode != "any" and route["mode"] != brief.transport_mode:
                    continue
                for hotel in destination["hotels"]:
                    option, reason = self._quote(state, origin, destination, route, hotel, start, end, assumptions, estimate, catalog, weather)
                    if option:
                        options.append(option)
                    else:
                        rejected[reason] += 1
        options.sort(key=lambda o: (-o["fit_score"], o["total_rub"]))
        state.options = options[:limit]
        if not options:
            return {"ok": True, "options": [], "revision": state.revision, "rejection_reasons": dict(rejected),
                    "message": "Совместимых вариантов нет. Жёсткие ограничения сохранены.",
                    "alternatives": ["Увеличить бюджет", "Выбрать соседние даты или другое направление", "Согласовать изменение ограничения по дороге"],
                    "assumptions": assumptions, "data_source": "synthetic"}
        return {"ok": True, "options": deepcopy(state.options), "revision": state.revision,
                "assumptions": assumptions, "is_estimate": estimate, "data_source": "synthetic",
                "message": "Все цены, расписания и условия демонстрационные; реальная доступность не проверялась."}

    def _quote(self, state, origin, destination, route, hotel, start, end, assumptions, estimate, catalog, weather):
        brief = state.brief
        children = len(brief.children_ages)
        guests = brief.adults + children
        if children and not hotel.get("children_allowed", True):
            return None, "Отель не принимает детей"
        if brief.accessible and not hotel.get("accessible"):
            return None, "Нет подтверждённого в каталоге доступного номера"
        if brief.quiet_required and hotel.get("quiet") is not True:
            return None, "Тишина в отеле не подтверждена"
        if brief.max_hotel_distance_km is not None and (hotel.get("distance_to_center_km") is None or hotel["distance_to_center_km"] > brief.max_hotel_distance_km):
            return None, "Расстояние отеля до центра неизвестно или превышает ограничение"
        if not set(brief.required_amenities).issubset(set(hotel.get("amenities") or [])):
            return None, "Обязательные удобства отеля не подтверждены"
        if brief.accessible and (not route.get("accessible") or not hotel.get("transfer_accessible")):
            return None, "Нет доступного транспорта или трансфера в каталоге"
        if brief.pets and not hotel["pet_friendly"]:
            return None, "Отель не принимает животных"
        if any(p.weight_kg > min(route["pet_max_kg"], hotel["pet_max_kg"]) for p in brief.pet_details):
            return None, "Вес животного превышает ограничение транспорта или отеля"
        # Animal weights are not invented: an eligibility question remains before checkout.
        meal = brief.meal or hotel["meal"]
        if meal not in hotel["available_meals"]:
            return None, "Нет нужного питания"
        nights = (end - start).days
        required_rooms = max(ceil(guests / hotel["max_occupancy"]), ceil(brief.adults / hotel["max_adults_per_room"]))
        rooms = brief.rooms or required_rooms
        if rooms < required_rooms:
            return None, "Гости не помещаются в выбранное число комнат"
        if brief.max_transfer_minutes and hotel["transfer_minutes"] > brief.max_transfer_minutes:
            return None, "Трансфер дольше допустимого"
        factor = origin["flight_factor"] if route["mode"] == "flight" else origin["rail_factor"]
        duration = round(route["duration_hours"] * factor, 2)
        processing = 45 if route["mode"] == "flight" else 15
        journey = round(duration + (processing + hotel["transfer_minutes"]) / 60, 2)
        if brief.max_travel_hours and journey > brief.max_travel_hours:
            return None, "Полное время дороги до отеля превышает ограничение"
        tz = ZoneInfo(destination["timezone"])
        origin_tz = ZoneInfo(origin["timezone"])
        arrival = datetime.combine(start, time(10), tzinfo=tz)
        departure = (arrival.astimezone(timezone.utc) - timedelta(hours=duration)).astimezone(origin_tz)
        if departure <= datetime.now(timezone.utc):
            return None, "Отправление уже прошло: для заселения нужна более поздняя дата"
        return_departure = datetime.combine(end, time(17), tzinfo=tz)
        return_arrival = (return_departure.astimezone(timezone.utc) + timedelta(hours=duration)).astimezone(origin_tz)
        hotel_arrival = arrival + timedelta(minutes=processing + hotel["transfer_minutes"])
        check_in = datetime.combine(start, time.fromisoformat(hotel["check_in"]), tzinfo=tz)
        check_out = datetime.combine(end, time.fromisoformat(hotel["check_out"]), tzinfo=tz)
        before_departure = 120 if route["mode"] == "flight" else 45
        leave_hotel = return_departure - timedelta(minutes=hotel["transfer_minutes"] + before_departure)
        if leave_hotel < check_out:
            return None, "Обратный трансфер требует выезда раньше окончания проживания"
        refund_deadline = datetime.combine(start - timedelta(days=hotel.get("free_cancellation_days_before") or 0), time(0), tzinfo=tz)
        refundable = bool(hotel["refundable"] and datetime.now(timezone.utc) < refund_deadline)
        if brief.refundable is True and not refundable:
            return None, "Нет тарифа с действующей бесплатной отменой"
        adult_fare = round(route["round_trip_per_adult_rub"] * factor)
        child_fares = [round(adult_fare * (0.1 if age < 2 else 0.75 if age < 12 else 1)) for age in brief.children_ages]
        pet_transport = len(brief.pets) * route["pet_surcharge_roundtrip_rub"]
        transport_total = adult_fare * brief.adults + sum(child_fares) + pet_transport
        nightly = hotel["nightly_room_rub"]
        base_meal = _MEAL_DAILY[hotel["meal"]]
        meal_total = max(0, _MEAL_DAILY[meal] - base_meal) * guests * nights
        pet_hotel = len(brief.pets) * hotel.get("pet_fee_per_night_rub", 0) * nights
        hotel_total = nightly * rooms * nights + meal_total + pet_hotel
        if brief.budget_per_night_rub and hotel_total / nights > brief.budget_per_night_rub:
            return None, "Проживание превышает бюджет за ночь"
        vehicles = ceil(guests / hotel.get("transfer_capacity", 4))
        one_way = hotel["transfer_one_way_rub"] * vehicles
        transfer_total = one_way * 2
        total = transport_total + hotel_total + transfer_total
        if total > brief.budget_total_rub:
            return None, "Полная стоимость превышает общий бюджет"
        reasons = [f"Полная стоимость {total:,} ₽ укладывается в бюджет {brief.budget_total_rub:,} ₽".replace(",", " "),
                   f"{rooms} комн., {nights} ноч.; транспорт туда и обратно на всех, оба трансфера включены"]
        if brief.pets:
            reasons.append("Отель принимает животных по демонстрационным условиям; провоз требует уточнения параметров питомца")
        if children:
            reasons.append("Размещение и детские тарифы рассчитаны с учётом возрастов")
        if brief.accessible:
            reasons.append("В синтетическом каталоге указаны адаптированные номер, транспорт и трансфер")
        wishes = " ".join([*brief.wishes, *state.preferences.get("wishes", [])]).lower()
        matched = [theme for theme in destination["themes"] if theme in wishes]
        if matched:
            reasons.append("Подходит по пожеланиям: " + ", ".join(matched))
        risks = ["Синтетические цены, расписания и условия: реальная доступность не проверена.", weather["label"]]
        if departure.date() < start:
            risks.append(f"Отправление {departure.date().isoformat()} до даты заезда; даты брифа означают заезд и выезд, а не вылет")
        tradeoffs = []
        if not refundable:
            tradeoffs.append("Тариф без действующей бесплатной отмены; демонстрационная покупка не подлежит реальному возврату")
        if hotel_arrival < check_in:
            wait = round((check_in - hotel_arrival).total_seconds() / 3600, 1)
            risks.append(f"До заселения примерно {wait} ч ожидания; ранний заезд не включён и не гарантирован")
        else:
            risks.append("Прибытие к отелю после начала заселения; позднее прибытие нужно согласовывать при задержке")
        gap = round((leave_hotel - check_out).total_seconds() / 3600, 1)
        if gap > 0:
            tradeoffs.append(f"После выезда {gap} ч до трансфера; поздний выезд не включён")
        if hotel["transfer_minutes"] >= 90:
            tradeoffs.append(f"Трансфер {hotel['transfer_minutes']} мин. в каждую сторону")
        checkout_missing = []
        if brief.pets and len(brief.pet_details) != len(brief.pets):
            checkout_missing.append("pet_details")
            risks.append(f"Нужно уточнить вид и вес животного: лимит транспорта {route['pet_max_kg']} кг, отеля {hotel['pet_max_kg']} кг. Перевозка вне этих лимитов не подтверждена.")
        if brief.accessible:
            risks.append("Адаптация всей цепочки задана только в синтетическом каталоге; реальную помощь и параметры коляски нужно согласовывать с поставщиками")
        if destination["country"] != "Россия":
            risks.append("Документы и право въезда не проверялись; демонстрационный каталог не подтверждает возможность въезда")
        if destination["id"] == "murmansk" and "сияни" in wishes:
            risks.append("Северное сияние — природное явление; наблюдение не гарантируется")
        if estimate:
            risks.append("Даты условные: уточните заезд и выезд до демонстрационной покупки")
            checkout_missing.append("exact_dates")
        option_id = f"v{state.revision}-{destination['id']}-{route['mode']}-{hotel['id']}"
        return {
            "id": option_id, "revision": state.revision, "kind": "trip", "destination": destination["name"], "country": destination["country"],
            "hotel": {**deepcopy(hotel), "meal": _MEAL[meal], "meal_code": meal, "refundable": refundable,
                      "check_in": hotel["check_in"], "check_out": hotel["check_out"],
                      "cancellation": f"Бесплатная отмена до {refund_deadline.isoformat()}" if refundable else "Без бесплатной отмены",
                      "rooms": rooms},
            "transport": {"mode": route["mode"], "origin": origin["name"], "departure": departure.isoformat(), "arrival": arrival.isoformat(),
                          "return_departure": return_departure.isoformat(), "return_arrival": return_arrival.isoformat(),
                          "duration_hours": duration, "door_to_hotel_hours": journey, "direct": True,
                          "baggage_kg": route["baggage_kg"], "passengers": guests},
            "transfer": {"minutes": hotel["transfer_minutes"], "total_rub": transfer_total, "vehicles": vehicles,
                         "outbound_departure": (arrival + timedelta(minutes=processing)).isoformat(), "hotel_arrival": hotel_arrival.isoformat(),
                         "return_pickup": leave_hotel.isoformat(), "both_directions": True},
            "total_rub": total, "breakdown": {"transport": transport_total, "hotel": hotel_total, "transfer": transfer_total},
            "pricing": {"transport": {"adults": brief.adults, "children": children, "per_adult_roundtrip_rub": adult_fare, "child_roundtrip_rub": child_fares, "pets_total_rub": pet_transport},
                        "hotel": {"rooms": rooms, "nights": nights, "nightly_room_rub": nightly, "meal_total_rub": meal_total, "pet_total_rub": pet_hotel},
                        "transfer": {"outbound_rub": one_way, "inbound_rub": one_way}, "currency": "RUB", "mandatory_fees_included": True},
            "reasons": reasons, "tradeoffs": tradeoffs, "risks": risks,
            "fit_score": round(60 + len(matched) * 10 + (10 if refundable else 0) + hotel["rating"] - total / brief.budget_total_rub * 10, 2),
            "dates": {"check_in": start.isoformat(), "check_out": end.isoformat()},
            "weather": deepcopy(weather),
            "assumptions": deepcopy(assumptions), "checkout_missing": checkout_missing, "is_estimate": estimate,
            "data_source": "synthetic", "source": "data/catalog.json", "provenance": deepcopy(catalog.get("provenance", {})),
        }, None

    def _option(self, state: TripState, option_id=None) -> dict:
        if option_id is None and state.selected:
            option_id = state.selected["id"]
        option = next((o for o in state.options if o["id"] == option_id), None)
        if not option:
            raise DomainError("option_not_found", "Вариант устарел или не выбран. Выполните поиск заново.")
        if option.get("revision") != state.revision:
            raise DomainError("stale_quote", "Расчёт устарел; выполните поиск заново")
        return option

    def compare_trips(self, state: TripState, args: dict) -> dict:
        if state.brief.search_mode == "hotel" or any(o.get("kind") == "hotel_only" for o in state.options):
            return self.compare_hotels(state, args)
        priority = args.get("priority", "balanced")
        priority = "budget" if priority == "price" else priority
        if priority not in {"budget", "comfort", "time", "balanced"}:
            raise DomainError("invalid_arguments", "Приоритет сравнения: budget, comfort, time или balanced")
        ids = args.get("option_ids")
        if ids is not None:
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 3
                    or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids)):
                raise DomainError("invalid_arguments", "Укажите от одного до трёх разных идентификаторов вариантов")
            options = [self._option(state, option_id) for option_id in ids]
        else:
            options = [self._option(state, o["id"]) for o in state.options]
        if not options:
            raise DomainError("search_required", "Сначала найдите варианты поездки")

        def journey(option):
            return option["transport"]["door_to_hotel_hours"]

        keys = {
            "budget": lambda o: (o["total_rub"], journey(o), o["id"]),
            "time": lambda o: (journey(o), o["total_rub"], o["id"]),
            "comfort": lambda o: (-int(o["hotel"]["refundable"]), -o["hotel"]["rating"],
                                  -o["hotel"]["stars"], o["transfer"]["minutes"], o["total_rub"], o["id"]),
            "balanced": lambda o: (-o["fit_score"], o["total_rub"], o["id"]),
        }
        compared = sorted(options, key=keys[priority])[:3]
        # Keep the cheapest available comparator visible even for comfort ranking.
        # Otherwise a premium could be hidden by comparing only expensive options.
        cheapest_available = min(options, key=lambda o: (o["total_rub"], o["id"]))
        if cheapest_available not in compared:
            compared = sorted([*compared[:2], cheapest_available], key=keys[priority])
        cheapest = min(compared, key=lambda o: (o["total_rub"], o["id"]))
        fastest = min(compared, key=lambda o: (journey(o), o["total_rub"], o["id"]))
        cancellable = [o for o in compared if o["hotel"]["refundable"]]
        pet_friendly = [o for o in compared if o["hotel"]["pet_friendly"]]
        family = min(compared, key=lambda o: (o["pricing"]["hotel"]["rooms"],
                                              -o["hotel"]["max_occupancy"], o["total_rub"], o["id"]))

        def criterion(option, value, reason):
            return {"option_id": option["id"] if option else None, "value": value, "reason": reason}

        refund = min(cancellable, key=lambda o: (o["total_rub"], o["id"])) if cancellable else None
        pet = min(pet_friendly, key=lambda o: (len(o["checkout_missing"]), o["total_rub"], o["id"])) if pet_friendly else None
        best = {
            "cost": criterion(cheapest, cheapest["total_rub"], "Минимальная полная стоимость среди сравниваемых вариантов"),
            "time": criterion(fastest, journey(fastest), "Минимальное время до отеля, включая выход из терминала и трансфер"),
            "cancellation": criterion(refund, bool(refund), "Самый доступный тариф с действующей бесплатной отменой" if refund else "Среди сравниваемых вариантов нет бесплатной отмены"),
            "family": criterion(family, family["pricing"]["hotel"]["rooms"], "Меньше комнат для текущего состава гостей; затем вместимость и полная стоимость"),
            "pets": criterion(pet, bool(pet), "Принимает животных; неизвестный вес всё ещё требует уточнения" if pet else "Среди сравниваемых отелей нет принимающих животных"),
        }
        winner = compared[0]
        premium = winner["total_rub"] - cheapest["total_rub"]
        reason = {"budget": "Приоритет — минимальная полная стоимость",
                  "time": "Приоритет — минимальное время дороги до отеля",
                  "comfort": "Приоритет — бесплатная отмена, затем рейтинг, звёзды и короткий трансфер",
                  "balanced": "Приоритет — соответствие пожеланиям, отмена и рейтинг с учётом полной стоимости"}[priority]
        reason += f". Доплата относительно самого дешёвого сравниваемого варианта: {premium} ₽."
        rows = [{"option_id": o["id"], "destination": o["destination"], "hotel": o["hotel"]["name"],
                 "total_rub": o["total_rub"], "door_to_hotel_hours": journey(o), "refundable": o["hotel"]["refundable"],
                 "rooms": o["pricing"]["hotel"]["rooms"], "pet_friendly": o["hotel"]["pet_friendly"],
                 "stars": o["hotel"]["stars"], "rating": o["hotel"]["rating"],
                 "selection_reason": reason if o["id"] == winner["id"] else "Альтернатива по тем же ограничениям",
                 "tradeoffs": deepcopy(o["tradeoffs"]), "risks": deepcopy(o["risks"]),
                 "checkout_missing": deepcopy(o["checkout_missing"]), "data_source": o["data_source"]} for o in compared]
        return {"ok": True, "priority": priority, "comparison": rows, "best_by_criterion": best,
                "recommended_option_id": winner["id"], "recommendation_reason": reason,
                "price_premium_rub": premium, "revision": state.revision, "data_source": "synthetic",
                "message": "Сравнение не меняет выбранный план. Любую доплату нужно явно согласовать."}

    def compare_hotels(self, state: TripState, args: dict) -> dict:
        priority = args.get("priority", state.brief.hotel_priority)
        priority = "price" if priority == "budget" else priority
        if priority not in {"price", "comfort", "location", "quiet", "balanced"}:
            raise DomainError("invalid_arguments", "Для отелей доступны приоритеты price, comfort, location, quiet, balanced")
        ids = args.get("option_ids")
        if ids is not None:
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 3
                    or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids)):
                raise DomainError("invalid_arguments", "Укажите от одного до трёх разных идентификаторов вариантов")
            options = [self._option(state, option_id) for option_id in ids]
        else:
            options = [self._option(state, o["id"]) for o in state.options]
        if not options:
            raise DomainError("search_required", "Сначала найдите предложения проживания")
        if any(o.get("kind") != "hotel_only" for o in options):
            raise DomainError("hotel_search_required", "Сравнение отелей требует выдачи search_hotels; пакетные поездки сравниваются отдельно")
        query = HotelQuery.model_validate(options[0]["hotel_query"]).model_copy(update={"priority": priority})
        offers = [HotelOffer.model_validate(o["hotel_offer"]) for o in options]
        for option, offer in zip(options, offers):
            self._require_current_cancellation(option, offer)
        ranked = self.hotel_policy.rank(offers, query, limit=20)
        if not ranked:
            raise DomainError("stale_quote", "Предложения больше не соответствуют условиям; обновите поиск")
        compared = ranked[:3]
        cheapest = min(ranked, key=lambda e: (e.offer.total_rub, e.offer.offer_id))
        if cheapest.offer.offer_id not in {e.offer.offer_id for e in compared}:
            compared = [*compared[:2], cheapest]
        by_offer = {o["hotel_offer"]["offer_id"]: o for o in options}
        chosen = [by_offer[e.offer.offer_id] for e in compared]
        winner = chosen[0]
        cheapest_option = min(chosen, key=lambda o: (o["total_rub"], o["id"]))
        premium = winner["total_rub"] - cheapest_option["total_rub"]
        reason = {"price": "Минимальная полная стоимость проживания",
                  "comfort": "Приоритет — рейтинг, звёзды, подтверждённая отмена и предпочитаемые удобства",
                  "location": "Приоритет — известное расстояние до центра",
                  "quiet": "Приоритет — тишина, только если она указана в данных отеля",
                  "balanced": "Учитываются цена, комфорт, локация и подтверждённые предпочтения"}[priority]
        reason += f". Доплата к самому дешёвому сравниваемому варианту: {premium} ₽ за всё проживание."

        def criterion(items, value_key, explanation, key=None):
            option = min(items, key=key or (lambda o: (o["total_rub"], o["id"]))) if items else None
            return {"option_id": option["id"] if option else None,
                    "value": value_key(option) if option else None, "reason": explanation}

        best = {
            "cost": criterion(chosen, lambda o: o["total_rub"], "Полная цена всех комнат за весь срок"),
            "location": criterion([o for o in chosen if o["hotel"]["distance_to_center_km"] is not None], lambda o: o["hotel"]["distance_to_center_km"], "Известное расстояние до центра", lambda o: (o["hotel"]["distance_to_center_km"], o["total_rub"], o["id"])),
            "quiet": criterion([o for o in chosen if o["hotel"]["quiet"] is True], lambda o: True, "Тишина прямо указана в данных; неизвестное свойство не считается подтверждением"),
            "comfort": criterion(chosen, lambda o: o["score_components"]["comfort"], "Рейтинг, звёзды и подтверждённая отмена", lambda o: (-o["score_components"]["comfort"], o["total_rub"], o["id"])),
            "cancellation": criterion([o for o in chosen if o["hotel"]["refundable"] is True], lambda o: True, "Самый доступный вариант с подтверждённой бесплатной отменой"),
            "family": criterion(chosen, lambda o: o["hotel"]["rooms"], "Размещение проверено для текущего состава гостей", lambda o: (o["hotel"]["rooms"], o["total_rub"], o["id"])),
            "pets": criterion([o for o in chosen if o["hotel"]["pet_friendly"] is True], lambda o: True, "Наличие разрешения на животных; конкретный вид и вес проверяются для запроса"),
        }
        rows = [{"option_id": o["id"], "kind": "hotel_only", "destination": o["destination"], "hotel": o["hotel"]["name"],
                 "total_rub": o["total_rub"], "rooms": o["hotel"]["rooms"], "refundable": o["hotel"]["refundable"],
                 "pet_friendly": o["hotel"]["pet_friendly"], "stars": o["hotel"]["stars"], "rating": o["hotel"]["rating"],
                 "distance_to_center_km": o["hotel"]["distance_to_center_km"], "quiet": o["hotel"]["quiet"],
                 "selection_reason": reason if o["id"] == winner["id"] else "Альтернатива по тем же условиям проживания",
                 "tradeoffs": deepcopy(o["tradeoffs"]), "risks": deepcopy(o["risks"]), "checkout_missing": deepcopy(o["checkout_missing"]),
                 "score_components": deepcopy(o["score_components"]), "data_source": o["data_source"]} for o in chosen]
        return {"ok": True, "kind": "hotel_only", "priority": priority, "comparison": rows, "best_by_criterion": best,
                "recommended_option_id": winner["id"], "recommendation_reason": reason, "price_premium_rub": premium,
                "revision": state.revision, "message": "Сравнение относится только к проживанию и не меняет выбранный вариант."}

    def revise_trip(self, state: TripState, args: dict) -> dict:
        changes = args.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise DomainError("invalid_arguments", "Укажите непустой объект changes с изменениями брифа")
        before_brief, old_selection = state.brief.model_dump(mode="json"), deepcopy(state.selected)
        mode = changes.get("search_mode") or ("hotel" if old_selection and old_selection.get("kind") == "hotel_only" else state.brief.search_mode)
        draft = state.model_copy(deep=True)
        self.update_brief(draft, changes)
        result = self.search_hotels(draft, {"limit": 20}, preserve=old_selection) if mode == "hotel" else self.search_trips(draft, {"limit": 20})
        if not result.get("ok"):
            return result  # A provider may return a recoverable search error; never commit it.
        match = None
        if old_selection:
            if mode == "hotel" and old_selection.get("kind") == "hotel_only":
                match = next((o for o in draft.options if o["destination"] == old_selection["destination"]
                              and all(o["hotel"].get(key) == old_selection["hotel"].get(key) for key in ("id", "room_id", "rate_id"))), None)
            elif mode == "trip" and old_selection.get("kind") != "hotel_only":
                match = next((o for o in draft.options
                              if o["destination"] == old_selection["destination"]
                              and o["hotel"]["id"] == old_selection["hotel"]["id"]
                              and o["transport"]["mode"] == old_selection["transport"]["mode"]), None)
            if match:
                draft.selected = deepcopy(match)
        after_brief = draft.brief.model_dump(mode="json")
        before_total = old_selection["total_rub"] if old_selection else None
        after_total = match["total_rub"] if match else None
        selection_reason = (("Прежние отель, номер и тариф доступны: выбор перенесён на новый расчёт. Покупка требует нового подтверждения."
                             if mode == "hotel" else "Прежние отель, направление и транспорт доступны: выбор перенесён на новый расчёт. Покупка требует нового подтверждения.")
                            if match else "Прежний вариант не подходит новым ограничениям; выбор снят, выберите альтернативу."
                            if old_selection else "До изменения вариант не был выбран; новый выбор остаётся за пользователем.")
        summary = {
            "fields": [{"field": field, "before": before_brief[field], "after": value}
                       for field, value in after_brief.items() if value != before_brief[field]],
            "selection_preserved": bool(match), "selection_reason": selection_reason,
            "price": {"before_rub": before_total, "after_rub": after_total,
                      "delta_rub": after_total - before_total if after_total is not None and before_total is not None else None},
            "alternatives_from_rub": min((o["total_rub"] for o in draft.options), default=None),
        }
        draft.last_change = deepcopy(summary)
        # Only domain fields changed by this transaction are committed; history, usage,
        # preferences and confirmed booking snapshots remain untouched.
        state.brief, state.options, state.selected = draft.brief, draft.options, draft.selected
        state.revision, state.last_change = draft.revision, draft.last_change
        state.recommendation = None
        return {**result, "brief": after_brief, "selected": deepcopy(state.selected),
                "change_summary": deepcopy(summary), "message": selection_reason}

    def select_trip(self, state, args):
        state.selected = deepcopy(self._option(state, args.get("option_id")))
        return {"ok": True, "selected": deepcopy(state.selected), "revision": state.revision, "message": "Вариант добавлен в план. Покупка ещё не выполнена."}

    def check_trip(self, state, args):
        option = self._option(state, args.get("option_id"))
        if option.get("kind") == "hotel_only":
            return self._check_hotel(state, option)
        checks = {"full_price": sum(option["breakdown"].values()) == option["total_rub"],
                  "budget": option["total_rub"] <= state.brief.budget_total_rub,
                  "outbound_transfer": datetime.fromisoformat(option["transfer"]["hotel_arrival"]).date().isoformat() == option["dates"]["check_in"],
                  "return_transfer": datetime.fromisoformat(option["transfer"]["return_pickup"]) >= datetime.combine(date.fromisoformat(option["dates"]["check_out"]), time.fromisoformat(option["hotel"]["check_out"]), tzinfo=datetime.fromisoformat(option["transfer"]["return_pickup"]).tzinfo)}
        return {"ok": True, "valid": all(checks.values()), "checks": checks, "option_id": option["id"],
                "risks": deepcopy(option["risks"]), "checkout_missing": option["checkout_missing"], "revision": state.revision}

    def _check_hotel(self, state, option):
        query = HotelQuery.model_validate(option["hotel_query"])
        original = HotelOffer.model_validate(option["hotel_offer"])
        if original.expires_at and original.expires_at <= datetime.now(timezone.utc):
            raise DomainError("offer_expired", "Срок действия тарифа прошёл; обновите предложения", {"needs_new_revision": True})
        current = self.hotel_provider.recheck(original.offer_id, query)
        if current is None:
            raise DomainError("offer_unavailable", "Источник больше не подтверждает этот номер и тариф; обновите поиск", {"needs_new_revision": True})
        current = HotelOffer.model_validate(current)
        if current.availability != "available":
            raise DomainError("offer_unavailable", "Доступность номера больше не подтверждена", {"needs_new_revision": True})
        ignored_metadata = {"fetched_at", "expires_at", "provenance", "field_sources"}
        if original.model_dump(mode="json", exclude=ignored_metadata) != current.model_dump(mode="json", exclude=ignored_metadata):
            raise DomainError("offer_changed", "Цена или условия номера изменились. Обновите поиск и подтвердите новый расчёт.",
                              {"needs_new_revision": True, "previous_total_rub": original.total_rub, "new_total_rub": current.total_rub})
        self._require_current_cancellation(option, current)
        eligibility = self.hotel_policy.evaluate(current, query)
        if not eligibility.eligible:
            raise DomainError("hotel_not_eligible", "Предложение больше не соответствует условиям проживания", {"needs_new_revision": True, "reasons": eligibility.rejections})
        checks = {"provider_recheck": True, "hotel_eligibility": True,
                  "full_price": option["breakdown"] == {"hotel": current.total_rub} and option["total_rub"] == current.total_rub}
        return {"ok": True, "valid": all(checks.values()), "kind": "hotel_only", "checks": checks,
                "option_id": option["id"], "revision": state.revision, "checkout_missing": option["checkout_missing"],
                "risks": deepcopy(option["risks"]), "message": "Номер, тариф, состав гостей и полная цена проживания повторно проверены источником. Реального бронирования нет."}

    @staticmethod
    def _require_current_cancellation(option, offer):
        effective = None if offer.refundable is None else offer.effective_refundable
        if effective != option["hotel"]["refundable"]:
            raise DomainError("offer_changed", "Условия бесплатной отмены изменились или её срок прошёл. Обновите предложения и подтвердите новый расчёт.",
                              {"needs_new_revision": True, "previous_total_rub": option["total_rub"], "new_total_rub": offer.total_rub})

    def remember_preferences(self, state, args):
        preferences = args.get("preferences", {})
        if not isinstance(preferences, dict) or set(preferences) - _PREFERENCES:
            raise DomainError("invalid_preferences", "Разрешены только предпочтения поездки", {"allowed": sorted(_PREFERENCES)})
        merged = {**state.preferences, **preferences}
        for key in list(merged):
            if merged[key] is None:
                del merged[key]
        Brief.model_validate(merged)
        state.preferences = deepcopy(merged)
        return {"ok": True, "preferences": deepcopy(merged), "message": "Предпочтения сохранены; ограничения текущего плана не заменены."}

    def post_booking_request(self, state, args):
        reference = args.get("reference") or (state.booking or {}).get("reference")
        index = next((i for i, b in enumerate(state.bookings) if b["reference"] == reference), None)
        if index is None:
            raise DomainError("booking_required", "Сначала нужна демонстрационная покупка")
        kind, details = args.get("type"), args.get("details")
        kind = {"early_checkin": "early_check_in", "cancel": "cancellation", "date_change": "change_dates"}.get(kind, kind)
        allowed = {"early_check_in", "change_dates", "transfer", "reminder", "cancellation", "other"}
        if kind not in allowed or not details or not isinstance(details, (str, dict)):
            raise DomainError("invalid_request", "Укажите тип заявки и её детали")
        request = {"id": "REQ-" + uuid4().hex[:8].upper(), "type": kind, "details": deepcopy(details),
                   "status": "demo_pending", "created_at": datetime.now(timezone.utc).isoformat(),
                   "message": "Демонстрационная заявка создана. Поставщику не отправлена, исполнение и стоимость не подтверждены."}
        booking = deepcopy(state.bookings[index])
        booking["requests"] = [*booking["requests"], request]
        state.bookings[index] = booking
        if not state.booking or state.booking["reference"] == reference:
            state.booking = deepcopy(booking)
        return {"ok": True, "request": deepcopy(request), "booking": deepcopy(booking)}

    def confirm_booking(self, state, args):
        revision = args.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision != state.revision:
            raise DomainError("stale_quote", "Подтвердите текущую версию корзины; расчёт изменился")
        option = self._option(state, args.get("option_id"))
        previous = next((b for b in state.bookings if b.get("quote_id") == option["id"]), None)
        if previous:
            state.booking = deepcopy(previous)
            return {"ok": True, "booking": deepcopy(previous), "already_confirmed": True}
        if option.get("checkout_missing"):
            raise DomainError("confirmation_details_required", "Перед покупкой уточните условия из списка рисков", {"missing_fields": option["checkout_missing"]})
        checked = self.check_trip(state, {"option_id": option["id"]})
        if not checked["valid"]:
            raise DomainError("invalid_plan", "Проверка плана не пройдена", checked)
        booking = {"reference": "DEMO-" + uuid4().hex[:10].upper(), "status": "demo_confirmed", "quote_id": option["id"],
                   "total_rub": option["total_rub"], "trip": state.brief.model_dump(mode="json"), "option": deepcopy(option),
                   "requests": [], "confirmed_at": datetime.now(timezone.utc).isoformat(),
                   "message": "Покупка имитирована. Деньги не списаны, реального бронирования нет.",
                   "data_source": option.get("data_source", "synthetic"), "kind": option.get("kind", "trip"), "booking_mode": "demo"}
        state.bookings.append(deepcopy(booking))
        state.booking = deepcopy(booking)
        state.selected = deepcopy(option)
        return {"ok": True, "booking": deepcopy(booking), "revision": state.revision}

    def action(self, state, action, args):
        if action == "select":
            return self.select_trip(state, args)
        if action == "confirm_booking":
            return self.confirm_booking(state, args)
        if action == "post_booking":
            return self.post_booking_request(state, args)
        if action == "reset_trip":
            state.brief, state.options, state.selected, state.booking = Brief(), [], None, None
            state.recommendation = None
            state.last_change = None
            state.revision += 1
            return {"ok": True, "revision": state.revision, "message": "Текущий план очищен. Архив покупок и предпочтения сохранены."}
        if action == "forget_preferences":
            state.preferences = {}
            return {"ok": True, "preferences": {}}
        raise DomainError("unknown_action", "Неизвестное действие")


def _invoke(state, name, args, *, action=False, provider=None, weather_provider=None, hotel_provider=None):
    try:
        if not isinstance(args, dict):
            raise DomainError("invalid_arguments", "Аргументы должны быть объектом")
        service = TravelService(provider, weather_provider, hotel_provider)
        if action:
            result = service.action(state, name, args)
        else:
            handlers = {"update_brief": service.update_brief, "search_trips": service.search_trips,
                        "search_hotels": service.search_hotels, "compare_hotels": service.compare_hotels,
                        "compare_trips": service.compare_trips, "revise_trip": service.revise_trip,
                        "select_trip": service.select_trip, "check_trip": service.check_trip,
                        "remember_preferences": service.remember_preferences, "post_booking_request": service.post_booking_request}
            handler = handlers.get(name)
            if not handler:
                raise DomainError("unknown_tool", f"Нет инструмента {name}")
            result = handler(state, args)
    except DomainError as error:
        result = {"ok": False, "error": {"code": error.code, "message": error.message, **error.details}}
    except (ValidationError, ValueError, TypeError) as error:
        result = {"ok": False, "error": {"code": "invalid_arguments", "message": str(error)}}
    state.tool_events.append({"name": name, "kind": "action" if action else "tool", "ok": result["ok"],
                              "revision": state.revision, "at": datetime.now(timezone.utc).isoformat()})
    state.tool_events = state.tool_events[-100:]
    return result


def dispatch_tool(state: TripState, name: str, args: dict, provider: CatalogProvider | None = None,
                  weather_provider: WeatherProvider | None = None, hotel_provider: HotelProvider | None = None) -> dict:
    return _invoke(state, name, args, provider=provider, weather_provider=weather_provider, hotel_provider=hotel_provider)


def perform_action(state: TripState, action: str, args: dict, provider: CatalogProvider | None = None,
                   weather_provider: WeatherProvider | None = None, hotel_provider: HotelProvider | None = None) -> dict:
    return _invoke(state, action, args, action=True, provider=provider, weather_provider=weather_provider, hotel_provider=hotel_provider)
