from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# У каждого факта в плане есть происхождение:
#   real     — взяли из источника (пишем, откуда и когда);
#   estimate — посчитали по известным данным (пишем, из чего сложилось);
#   no_data  — данных нет, так и показываем пользователю.
Kind = Literal["real", "estimate", "synthetic", "no_data"]


class Fact(BaseModel):
    value: Any = None
    kind: Kind
    source: str | None = None
    note: str | None = None

    @classmethod
    def no_data(cls, reason: str) -> "Fact":
        return cls(kind="no_data", note=reason)


class Assumption(BaseModel):
    field: str
    value: str
    why: str


ChildAge = Annotated[int, Field(ge=0, le=17, strict=True)]


class PetDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    species: Literal["dog", "cat"]
    weight_kg: float = Field(gt=0, le=100)


class Brief(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str | None = Field(default=None, min_length=1, max_length=100)
    destinations: list[str] = Field(default_factory=list, max_length=12)
    date_from: date | None = None
    date_to: date | None = None
    month: int | None = Field(default=None, ge=1, le=12, strict=True)
    nights: int | None = Field(default=None, ge=1, le=60, strict=True)
    adults: int | None = Field(default=None, ge=1, le=12, strict=True)
    children_ages: list[ChildAge] = Field(default_factory=list, max_length=12)
    children_count: int | None = Field(default=None, ge=0, le=12, strict=True)
    pets: list[str] = Field(default_factory=list, max_length=4)
    pet_details: list[PetDetails] = Field(default_factory=list, max_length=4)
    budget_total_rub: int | None = Field(default=None, ge=1, le=100_000_000, strict=True)
    budget_per_night_rub: int | None = Field(default=None, ge=1, le=1_000_000, strict=True)
    budget_level: Literal["low", "mid", "high"] | None = None
    max_travel_hours: float | None = Field(default=None, gt=0, le=200)
    max_transfer_minutes: int | None = Field(default=None, ge=1, le=1440, strict=True)
    wishes: list[str] = Field(default_factory=list, max_length=40)
    transport_mode: Literal["any", "flight", "rail"] = "any"
    direct_only: bool = True
    warm_sea: bool = False
    accessible: bool = False
    meal: Literal["none", "breakfast", "half_board", "all_inclusive"] | None = None
    refundable: bool | None = None
    rooms: int | None = Field(default=None, ge=1, le=12, strict=True)
    search_mode: Literal["trip", "hotel"] = "trip"
    hotel_priority: Literal["balanced", "price", "comfort", "location", "quiet"] = "balanced"
    max_hotel_distance_km: float | None = Field(default=None, ge=0)
    required_amenities: list[str] = Field(default_factory=list, max_length=40)
    preferred_amenities: list[str] = Field(default_factory=list, max_length=40)
    quiet_required: bool = False
    assumptions: list[Assumption] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_trip(self) -> "Brief":
        if self.date_from and self.date_to:
            nights = (self.date_to - self.date_from).days
            if not 1 <= nights <= 60:
                raise ValueError("Выезд должен быть через 1–60 ночей после заезда")
            if self.nights is not None and self.nights != nights:
                raise ValueError("Число ночей не совпадает с датами заезда и выезда")
        if self.children_count is not None and len(self.children_ages) > self.children_count:
            raise ValueError("Возрастов детей больше, чем указанное число детей")
        if len(self.pet_details) > len(self.pets):
            raise ValueError("Параметров животных больше, чем указано питомцев")
        return self


class TripState(BaseModel):
    session_id: str
    brief: Brief = Field(default_factory=Brief)
    history: list[dict] = Field(default_factory=list)
    options: list[dict] = Field(default_factory=list)
    selected: dict | None = None
    recommendation: dict | None = None
    booking: dict | None = None
    bookings: list[dict] = Field(default_factory=list)
    revision: int = 0
    preferences: dict = Field(default_factory=dict)
    last_change: dict | None = None
    tool_events: list[dict] = Field(default_factory=list)
    llm_usage: dict = Field(default_factory=lambda: {
        "requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0,
    })

    @property
    def stage(self) -> str:
        if self.selected:
            if self.booking and self.booking.get("quote_id") == self.selected.get("id"):
                return "booked"
            return "review"
        return "shortlist" if self.options else "discovery"

    @property
    def next_actions(self) -> list[str]:
        compare = "compare_hotels" if self.brief.search_mode == "hotel" else "compare_trips"
        if self.stage == "booked":
            return ["post_booking_request", "revise_trip", "reset_trip"]
        if self.stage == "review":
            actions = ["check_trip", compare, "revise_trip"]
            if not self.selected.get("checkout_missing") and self.selected.get("revision") == self.revision:
                actions.append("confirm_booking")  # Explicit UI confirmation only, never an LLM tool.
            return actions
        if self.stage == "shortlist":
            return [compare, "select_trip", "revise_trip"]
        return ["update_brief", "search_hotels" if self.brief.search_mode == "hotel" else "search_trips"]

    def public(self) -> dict:
        return {**self.model_dump(mode="json", exclude={"history"}),
                "stage": self.stage, "next_actions": self.next_actions}
