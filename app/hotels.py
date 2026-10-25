"""Hotel offers, provider port and selection rules, independent of agent/session/HTTP."""

from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
from math import ceil, inf
from typing import Annotated, Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .catalog import CatalogProvider, SyntheticCatalogProvider


Age = Annotated[int, Field(ge=0, le=17, strict=True)]
HotelPriority = Literal["balanced", "price", "comfort", "location", "quiet"]
Meal = Literal["none", "breakfast", "half_board", "all_inclusive"]


class HotelPet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    species: str | None = None
    weight_kg: float | None = Field(default=None, gt=0, le=100)


class HotelQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    destination: str = Field(min_length=1)
    check_in: date
    check_out: date
    adults: int = Field(ge=1, le=12, strict=True)
    children_ages: list[Age] = Field(default_factory=list, max_length=12)
    rooms: int | None = Field(default=None, ge=1, le=12, strict=True)
    pets: list[HotelPet] = Field(default_factory=list, max_length=4)
    accessible: bool = False
    meal: Meal | None = None
    refundable: bool | None = None
    budget_total_rub: int | None = Field(default=None, ge=1, strict=True)
    budget_per_night_rub: int | None = Field(default=None, ge=1, strict=True)
    max_distance_km: float | None = Field(default=None, ge=0)
    required_amenities: list[str] = Field(default_factory=list)
    preferred_amenities: list[str] = Field(default_factory=list)
    quiet_required: bool = False
    priority: HotelPriority = "balanced"

    @model_validator(mode="after")
    def valid_dates(self):
        if not 1 <= (self.check_out - self.check_in).days <= 60:
            raise ValueError("Проживание должно длиться от 1 до 60 ночей")
        return self

    @property
    def nights(self) -> int:
        return (self.check_out - self.check_in).days


class HotelOffer(BaseModel):
    """A supplier quote for specific room/rate/guests, never a generic hotel price."""
    model_config = ConfigDict(extra="forbid")
    offer_id: str
    hotel_id: str
    room_id: str
    rate_id: str
    destination: str
    hotel_name: str
    check_in: date
    check_out: date
    adults: int = Field(ge=1, strict=True)
    children_ages: list[Age] = Field(default_factory=list)
    rooms: int = Field(default=1, ge=1, strict=True)
    total_rub: int = Field(ge=1, strict=True)
    provider: str = "local_catalog"
    currency: Literal["RUB"] = "RUB"
    price_breakdown: dict[str, Annotated[int, Field(ge=0, strict=True)]] = Field(default_factory=dict)
    mandatory_fees_included: bool = False
    nightly_room_rub: int | None = Field(default=None, ge=0)
    max_occupancy_per_room: int | None = Field(default=None, ge=1)
    max_adults_per_room: int | None = Field(default=None, ge=1)
    occupancy_confirmed: bool | None = None
    children_allowed: bool | None = None
    pet_friendly: bool | None = None
    pet_max_kg: float | None = Field(default=None, gt=0)
    pet_weight_unrestricted: bool = False
    pet_species: list[str] | None = None
    accessible: bool | None = None
    amenities: list[str] | None = None
    quiet: bool | None = None
    distance_to_center_km: float | None = Field(default=None, ge=0)
    rating: float | None = Field(default=None, ge=0, le=10)
    stars: int | None = Field(default=None, ge=0, le=5)
    meal: Meal | None = None
    refundable: bool | None = None
    free_cancellation_until: datetime | None = None
    cancellation_description: str = "Нет данных об отмене"
    availability: Literal["available", "unavailable", "unknown"] = "unknown"
    description: str = ""
    check_in_time: str = "14:00"
    check_out_time: str = "12:00"
    timezone: str = "Europe/Moscow"
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: datetime | None = None
    data_source: Literal["synthetic", "real", "estimate"] = "synthetic"
    provenance: dict = Field(default_factory=dict)
    field_sources: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def consistent_offer(self):
        if self.check_out <= self.check_in:
            raise ValueError("Дата выезда должна быть позже заезда")
        if self.price_breakdown and sum(self.price_breakdown.values()) != self.total_rub:
            raise ValueError("Составляющие цены не совпадают с полной стоимостью проживания")
        for value in (self.fetched_at, self.expires_at, self.free_cancellation_until):
            if value is not None and value.utcoffset() is None:
                raise ValueError("Время предложения и отмены должно содержать часовой пояс")
        return self

    @property
    def effective_refundable(self) -> bool:
        return self.refundable is True and (
            self.free_cancellation_until is None or self.free_cancellation_until > datetime.now(timezone.utc)
        )


class HotelProvider(Protocol):
    def search(self, query: HotelQuery) -> list[HotelOffer]:
        ...

    def recheck(self, offer_id: str, query: HotelQuery) -> HotelOffer | None:
        ...


class HotelEvaluation(BaseModel):
    offer: HotelOffer
    eligible: bool
    rejections: list[str]
    reasons: list[str]
    compromises: list[str]
    score_components: dict[str, float]
    score: float


class HotelSelectionPolicy:
    """Eligibility and transparent absolute scoring; supplier prices are not computed here."""

    def evaluate(self, offer: HotelOffer, query: HotelQuery) -> HotelEvaluation:
        rejects, reasons, compromises = [], [], []
        if offer.destination.casefold() != query.destination.casefold():
            rejects.append("Предложение относится к другому городу")
        if (offer.check_in, offer.check_out, offer.adults, offer.children_ages) != (query.check_in, query.check_out, query.adults, query.children_ages):
            rejects.append("Предложение рассчитано на другие даты или гостей")
        if query.rooms and offer.rooms != query.rooms:
            rejects.append("Другое число комнат")
        if offer.availability != "available":
            rejects.append("Доступность не подтверждена источником")
        if offer.expires_at and offer.expires_at <= datetime.now(timezone.utc):
            rejects.append("Срок действия предложения истёк")
        if not offer.mandatory_fees_included:
            rejects.append("Неизвестна полная стоимость с обязательными платежами")
        capacity_known = offer.max_occupancy_per_room is not None and offer.max_adults_per_room is not None
        if offer.occupancy_confirmed is False or (offer.occupancy_confirmed is not True and not capacity_known):
            rejects.append("Размещение всех гостей не подтверждено")
        if capacity_known and (query.adults + len(query.children_ages) > offer.rooms * offer.max_occupancy_per_room
                               or query.adults > offer.rooms * offer.max_adults_per_room):
            rejects.append("Гости не помещаются в выбранные комнаты")
        if query.children_ages and offer.children_allowed is not True:
            rejects.append("Размещение детей не подтверждено")
        if query.accessible and offer.accessible is not True:
            rejects.append("Доступный номер не подтверждён")
        if query.meal and offer.meal != query.meal:
            rejects.append("Нет требуемого питания")
        if query.refundable is True and offer.refundable is not True:
            rejects.append("Бесплатная отмена не подтверждена")
        if offer.refundable is True and offer.free_cancellation_until and offer.free_cancellation_until <= datetime.now(timezone.utc):
            if query.refundable is True:
                rejects.append("Срок бесплатной отмены прошёл")
            else:
                compromises.append("Срок бесплатной отмены уже прошёл")
        if query.pets:
            if offer.pet_friendly is not True:
                rejects.append("Размещение с животными не подтверждено")
            for pet in query.pets:
                if not pet.species or offer.pet_species is None or pet.species not in offer.pet_species:
                    rejects.append("Вид животного не разрешён или условия неизвестны")
                if pet.weight_kg is None:
                    rejects.append("Неизвестен вес животного")
                elif not offer.pet_weight_unrestricted and (offer.pet_max_kg is None or pet.weight_kg > offer.pet_max_kg):
                    rejects.append("Вес животного превышает лимит или лимит неизвестен")
        if query.max_distance_km is not None and (offer.distance_to_center_km is None or offer.distance_to_center_km > query.max_distance_km):
            rejects.append("Расстояние до центра неизвестно или превышает ограничение")
        known_amenities = set(offer.amenities or [])
        if not set(query.required_amenities).issubset(known_amenities):
            rejects.append("Обязательные удобства не подтверждены")
        if query.quiet_required and offer.quiet is not True:
            rejects.append("Тишина не подтверждена")
        if query.budget_total_rub and offer.total_rub > query.budget_total_rub:
            rejects.append("Полная стоимость проживания превышает общий бюджет")
        if query.budget_per_night_rub and offer.total_rub / query.nights > query.budget_per_night_rub:
            rejects.append("Все комнаты и доплаты превышают бюджет за ночь")

        refundable = offer.effective_refundable
        matched = sorted(set(query.preferred_amenities) & known_amenities)
        components = {
            "price": round(-offer.total_rub / query.nights / 1000, 4),
            "comfort": round((offer.rating or 0) * 2 + (offer.stars or 0) + (3 if refundable else 0), 4),
            "location": -offer.distance_to_center_km if offer.distance_to_center_km is not None else -20.0,
            "quiet": 4.0 if offer.quiet is True else -2.0 if offer.quiet is False else -3.0,
            "preferred_amenities": float(len(matched) * 2),
        }
        score = round(components["comfort"] + components["price"] * 0.6 + components["location"] * 0.2
                      + components["quiet"] * 0.3 + components["preferred_amenities"], 4)
        reasons.append(f"{offer.rooms} комн. на {query.nights} ноч.; полная стоимость проживания {offer.total_rub} ₽")
        if refundable:
            reasons.append("Источник подтверждает бесплатную отмену по указанным условиям")
        else:
            compromises.append("Бесплатная отмена отсутствует или не подтверждена")
        if offer.distance_to_center_km is not None:
            reasons.append(f"До центра {offer.distance_to_center_km:g} км по данным источника")
        else:
            compromises.append("Расстояние до центра неизвестно")
        if offer.quiet is True:
            reasons.append("Тишина указана в данных отеля")
        elif query.priority == "quiet" or query.quiet_required:
            compromises.append("Тишина не подтверждена: её нельзя вывести из района или расстояния до центра")
        if matched:
            reasons.append("Предпочитаемые удобства: " + ", ".join(matched))
        if set(query.preferred_amenities) - known_amenities:
            compromises.append("Часть предпочитаемых удобств не подтверждена")
        if offer.data_source != "real":
            compromises.append("Цена и доступность демонстрационные; реального бронирования нет")
        return HotelEvaluation(offer=offer, eligible=not rejects, rejections=list(dict.fromkeys(rejects)),
                               reasons=reasons, compromises=list(dict.fromkeys(compromises)), score_components=components, score=score)

    def rank(self, offers: list[HotelOffer], query: HotelQuery, limit: int = 6) -> list[HotelEvaluation]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit должен быть целым числом от 1 до 100")
        candidates = [self.evaluate(offer, query) for offer in offers]
        candidates = [item for item in candidates if item.eligible]
        keys = {
            "price": lambda e: (e.offer.total_rub, -e.score_components["comfort"], e.offer.offer_id),
            "comfort": lambda e: (-e.score_components["comfort"], -e.score_components["preferred_amenities"], e.offer.total_rub, e.offer.offer_id),
            "location": lambda e: (e.offer.distance_to_center_km if e.offer.distance_to_center_km is not None else inf,
                                    e.offer.total_rub, e.offer.offer_id),
            "quiet": lambda e: (-e.score_components["quiet"], e.offer.total_rub, e.offer.offer_id),
            "balanced": lambda e: (-e.score, e.offer.total_rub, e.offer.offer_id),
        }
        ranked, seen = [], set()
        for evaluation in sorted(candidates, key=keys[query.priority]):
            if evaluation.offer.hotel_id in seen:
                continue
            seen.add(evaluation.offer.hotel_id)
            ranked.append(evaluation)
            if len(ranked) == limit:
                break
        return ranked


class LocalCatalogHotelProvider:
    """Synthetic pricing adapter. Real supplier adapters must return their own totals."""

    _MEAL_DAILY = {"none": 0, "breakfast": 600, "half_board": 1400, "all_inclusive": 2500}

    def __init__(self, catalog: CatalogProvider | None = None):
        self.catalog = catalog or SyntheticCatalogProvider()

    def search(self, query: HotelQuery) -> list[HotelOffer]:
        result = []
        catalog = self.catalog.load()
        for destination in catalog["destinations"]:
            aliases = {v.casefold().replace("ё", "е") for v in [destination["name"], *destination.get("aliases", [])]}
            if query.destination.casefold().replace("ё", "е") not in aliases:
                continue
            for hotel in destination["hotels"]:
                meal = query.meal or hotel["meal"]
                if meal not in hotel["available_meals"]:
                    continue
                guests = query.adults + len(query.children_ages)
                rooms = query.rooms or max(ceil(guests / hotel["max_occupancy"]), ceil(query.adults / hotel["max_adults_per_room"]))
                price = {
                    "rooms": hotel["nightly_room_rub"] * rooms * query.nights,
                    "meal": max(0, self._MEAL_DAILY[meal] - self._MEAL_DAILY[hotel["meal"]]) * guests * query.nights,
                    "pets": len(query.pets) * hotel.get("pet_fee_per_night_rub", 0) * query.nights,
                }
                zone = ZoneInfo(destination["timezone"])
                deadline = datetime.combine(query.check_in - timedelta(days=hotel.get("free_cancellation_days_before") or 0), time(0), tzinfo=zone) if hotel["refundable"] else None
                refundable = bool(deadline and deadline > datetime.now(timezone.utc))
                room_id = hotel["id"] + (":family" if hotel["max_occupancy"] >= 4 else ":standard")
                rate_id = meal + (":flex" if hotel["refundable"] else ":restricted")
                identity = {"hotel": hotel["id"], "room": room_id, "rate": rate_id,
                            "check_in": query.check_in.isoformat(), "check_out": query.check_out.isoformat(),
                            "adults": query.adults, "children_ages": query.children_ages, "rooms": rooms,
                            "pets": [p.model_dump() for p in query.pets]}
                offer_id = "local-" + sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
                result.append(HotelOffer(
                    offer_id=offer_id, hotel_id=hotel["id"], room_id=room_id, rate_id=rate_id,
                    destination=query.destination, hotel_name=hotel["name"], check_in=query.check_in, check_out=query.check_out,
                    adults=query.adults, children_ages=query.children_ages, rooms=rooms, total_rub=sum(price.values()),
                    price_breakdown=price, nightly_room_rub=hotel["nightly_room_rub"], mandatory_fees_included=True, availability="available",
                    max_occupancy_per_room=hotel["max_occupancy"], max_adults_per_room=hotel["max_adults_per_room"],
                    occupancy_confirmed=guests <= rooms * hotel["max_occupancy"] and query.adults <= rooms * hotel["max_adults_per_room"],
                    children_allowed=hotel.get("children_allowed"), pet_friendly=hotel.get("pet_friendly"),
                    pet_max_kg=hotel.get("pet_max_kg"), pet_species=["dog", "cat"],
                    accessible=hotel.get("accessible"), amenities=deepcopy(hotel.get("amenities")), quiet=hotel.get("quiet"),
                    distance_to_center_km=hotel.get("distance_to_center_km"), rating=hotel.get("rating"), stars=hotel.get("stars"),
                    meal=meal, refundable=refundable, free_cancellation_until=deadline,
                    cancellation_description=f"Бесплатная отмена до {deadline.isoformat()}" if refundable else "Без бесплатной отмены",
                    description=hotel.get("description", ""), check_in_time=hotel["check_in"], check_out_time=hotel["check_out"],
                    timezone=destination["timezone"], data_source="synthetic",
                    provenance={"source": "data/catalog.json", "kind": "synthetic", "provider": "LocalCatalogHotelProvider",
                                "note": "Вымышленные номера, тарифы, цены и доступность. Питомцы: демонстрационные правила для кошек и собак."},
                    field_sources={"price": {"kind": "synthetic", "source": "LocalCatalogHotelProvider"},
                                   "availability": {"kind": "synthetic", "source": "data/catalog.json"}},
                ))
        return result

    def recheck(self, offer_id: str, query: HotelQuery) -> HotelOffer | None:
        return next((offer for offer in self.search(query) if offer.offer_id == offer_id), None)
