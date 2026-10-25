"""Refresh one offline public-API snapshot; no scraping, keys or runtime dependency."""

import argparse
import calendar
import hashlib
import json
from math import isfinite
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


LOCATIONS = [
    ("sochi", "Сочи", 43.6028, 39.7342),
    ("kazan", "Казань", 55.7961, 49.1064),
    ("petersburg", "Санкт-Петербург", 59.9343, 30.3351),
    ("kaliningrad", "Калининград", 54.7104, 20.4522),
    ("murmansk", "Мурманск", 68.9585, 33.0827),
    ("arkhyz", "Архыз", 43.5653, 41.2782),
    ("istanbul", "Стамбул", 41.0082, 28.9784),
    ("antalya", "Анталья", 36.8969, 30.7133),
    ("dubai", "Дубай", 25.2048, 55.2708),
    ("phuket", "Пхукет", 7.8804, 98.3923),
]
ENDPOINT = "https://archive-api.open-meteo.com/v1/archive"
DOCUMENTATION = "https://open-meteo.com/en/docs/historical-weather-api"


def request_url(year: int, locations=LOCATIONS) -> str:
    return ENDPOINT + "?" + urlencode({
        "latitude": ",".join(str(row[2]) for row in locations),
        "longitude": ",".join(str(row[3]) for row in locations),
        "start_date": f"{year}-01-01", "end_date": f"{year}-12-31",
        "daily": "temperature_2m_mean", "models": "era5", "timezone": "UTC",
    })


def build_snapshot(payload: list, year: int, retrieved_at: str, response_sha256: str) -> dict:
    if not isinstance(payload, list) or len(payload) != len(LOCATIONS):
        raise ValueError("API must return one location result per requested coordinate")
    snapshot = {
        "schema_version": 1, "kind": "real", "data_type": "historical_reanalysis", "year": year,
        "retrieved_at": retrieved_at, "request_url": request_url(year),
        "documentation_url": DOCUMENTATION, "response_sha256": response_sha256,
        "coverage": {"start_date": f"{year}-01-01", "end_date": f"{year}-12-31", "timezone": "UTC"},
        "model": "era5", "license": "https://creativecommons.org/licenses/by/4.0/",
        "attribution": "Weather data by Open-Meteo.com; ERA5 reanalysis (Copernicus/ECMWF). Monthly averages computed by this project.",
        "limitations": "One historical year, not a trip forecast or a multi-year climate normal. Grid-cell data, not direct observations at a hotel. Water temperature is not provided by this dataset.",
        "coordinates_note": "Approximate city-centre coordinates curated for the demo; returned model-grid coordinates are retained separately.",
        "locations": {},
    }
    expected_days = 366 if calendar.isleap(year) else 365
    for seed, response in zip(LOCATIONS, payload):
        destination_id, name, latitude, longitude = seed
        if response.get("error"):
            raise ValueError(f"API rejected {name}: {response.get('reason')}")
        daily = response.get("daily", {})
        times, temperatures = daily.get("time", []), daily.get("temperature_2m_mean", [])
        if len(times) != expected_days or len(temperatures) != expected_days:
            raise ValueError(f"Incomplete daily series for {name}")
        if response.get("daily_units", {}).get("temperature_2m_mean") != "°C":
            raise ValueError(f"Unexpected temperature unit for {name}")
        by_month = {month: [] for month in range(1, 13)}
        seen = set()
        for stamp, value in zip(times, temperatures):
            day = date.fromisoformat(stamp)
            if day.year != year or day in seen or isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                raise ValueError(f"Missing, duplicate or invalid daily value for {name}")
            seen.add(day)
            by_month[day.month].append(value)
        monthly = {}
        for month, values in by_month.items():
            if len(values) != calendar.monthrange(year, month)[1]:
                raise ValueError(f"Incomplete month for {name}: {month}")
            monthly[str(month)] = {"air_mean_c": round(sum(values) / len(values), 1), "days": len(values)}
        snapshot["locations"][destination_id] = {
            "name": name, "requested_coordinates": {"latitude": latitude, "longitude": longitude},
            "grid_coordinates": {"latitude": response["latitude"], "longitude": response["longitude"], "elevation_m": response.get("elevation")},
            "source_url": request_url(year, [seed]), "monthly": monthly,
        }
    return snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent.parent / "data" / "weather_snapshot.json")
    args = parser.parse_args()
    if not 1940 <= args.year < date.today().year:
        parser.error("year must be a complete historical year from 1940 onward")
    request = Request(request_url(args.year), headers={"User-Agent": "OstrovokHackathonWeather/1.0", "Accept": "application/json"})
    with urlopen(request, timeout=45) as response:
        raw = response.read(2_000_000)
    snapshot = build_snapshot(json.loads(raw), args.year, datetime.now(timezone.utc).isoformat(), hashlib.sha256(raw).hexdigest())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(f"Saved {len(snapshot['locations'])} locations / {12 * len(snapshot['locations'])} monthly means to {args.output}")


if __name__ == "__main__":
    main()
