"""Weather data boundary: offline official historical air data and explicit fallback."""

import json
from math import isfinite
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Protocol


class WeatherProvider(Protocol):
    def get_weather(self, destination: dict, trip_date: date) -> dict:
        ...


def synthetic_weather(destination: dict, trip_date: date, reason: str | None = None) -> dict:
    month = trip_date.month - 1
    air = destination["air_by_month"][month]
    water = (destination.get("water_by_month") or [None] * 12)[month]
    fields = {
        "air": {"kind": "synthetic", "source": "data/catalog.json", "url": None,
                "retrieved_at": None, "coverage": {"month": trip_date.month},
                "note": "Вымышленная сезонная температура воздуха, не прогноз"},
        "water": {"kind": "synthetic" if water is not None else "no_data",
                  "source": "data/catalog.json", "url": None, "retrieved_at": None,
                  "coverage": {"month": trip_date.month},
                  "note": "Вымышленная сезонная температура воды, не прогноз" if water is not None else "Температура воды неизвестна"},
    }
    label = "Воздух: синтетическая сезонная оценка. Вода: " + ("синтетическая оценка." if water is not None else "нет данных.")
    if reason:
        label += " " + reason
    return {"air": air, "water": water, "label": label, "field_sources": fields,
            "provenance": {"air": deepcopy(fields["air"]), "water": deepcopy(fields["water"])}}


class SnapshotWeatherProvider:
    """Reads a committed snapshot; never sends HTTP requests while searching a trip."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else Path(__file__).parent.parent / "data" / "weather_snapshot.json"
        self._snapshot: dict | None = None

    def _load(self) -> dict:
        if self._snapshot is None:
            try:
                content = json.loads(self.path.read_text(encoding="utf-8"))
                self._snapshot = content if isinstance(content, dict) else {}
            except (OSError, ValueError):
                self._snapshot = {}
        return self._snapshot

    def get_weather(self, destination: dict, trip_date: date) -> dict:
        result = synthetic_weather(destination, trip_date)
        snapshot = self._load()
        locations = snapshot.get("locations", {})
        location = locations.get(destination["id"], {}) if isinstance(locations, dict) else {}
        location = location if isinstance(location, dict) else {}
        months = location.get("monthly", {})
        monthly = months.get(str(trip_date.month), {}) if isinstance(months, dict) else {}
        monthly = monthly if isinstance(monthly, dict) else {}
        value = monthly.get("air_mean_c")
        if (snapshot.get("kind") != "real" or isinstance(value, bool) or not isinstance(value, (float, int)) or not isfinite(value)
                or type(snapshot.get("year")) is not int or not 1940 <= snapshot["year"] < date.today().year
                or not snapshot.get("retrieved_at")
                or not all(key in location for key in ("source_url", "requested_coordinates", "grid_coordinates"))):
            result["label"] += " Открытые исторические данные воздуха недоступны для этого места/месяца."
            return result
        coverage = deepcopy(snapshot.get("coverage", {}))
        coverage.update({"month": trip_date.month, "days": monthly.get("days")})
        year = snapshot["year"]
        source = {
            "kind": "real", "data_type": "historical_reanalysis", "source": "Open-Meteo / ERA5",
            "url": location["source_url"], "retrieved_at": snapshot["retrieved_at"],
            "coverage": coverage, "model": "era5", "unit": "°C",
            "aggregation": "Среднее дневных средних temperature_2m_mean за календарный месяц",
            "coordinates": deepcopy(location["requested_coordinates"]),
            "grid_coordinates": deepcopy(location["grid_coordinates"]),
            "license": snapshot.get("license"), "attribution": snapshot.get("attribution"),
            "note": f"Реанализ {year} года для выбранного месяца. Не прогноз поездки, не прямое измерение в отеле и не многолетняя климатическая норма.",
        }
        result["air"] = value
        result["field_sources"]["air"] = source
        result["provenance"]["air"] = deepcopy(source)
        result["label"] = (f"Воздух: среднемесячный реанализ Open-Meteo/ERA5 за {year}, не прогноз. Вода: "
                           + ("синтетическая оценка." if result["water"] is not None else "нет данных."))
        return result
