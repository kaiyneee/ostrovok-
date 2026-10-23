from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

# У каждого факта в плане есть происхождение:
#   real     — взяли из источника (пишем, откуда и когда);
#   estimate — посчитали по известным данным (пишем, из чего сложилось);
#   no_data  — данных нет, так и показываем пользователю.
Kind = Literal["real", "estimate", "no_data"]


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


class Brief(BaseModel):
    origin: str | None = None
    destinations: list[str] = Field(default_factory=list)
    date_from: date | None = None
    date_to: date | None = None
    month: int | None = None
    nights: int | None = None
    adults: int | None = None
    children_ages: list[int] = Field(default_factory=list)
    pets: list[str] = Field(default_factory=list)
    budget_total_rub: int | None = None
    budget_level: Literal["low", "mid", "high"] | None = None
    max_travel_hours: float | None = None
    wishes: list[str] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)


class TripState(BaseModel):
    session_id: str
    brief: Brief = Field(default_factory=Brief)
    history: list[dict] = Field(default_factory=list)

    def public(self) -> dict:
        return {"brief": self.brief.model_dump(mode="json")}
