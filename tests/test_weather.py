import calendar
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from app.catalog import SyntheticCatalogProvider
from app.state import TripState
from app.travel import dispatch_tool
from app.weather import SnapshotWeatherProvider, synthetic_weather
from scripts.refresh_weather import LOCATIONS, build_snapshot


FIXTURE_YEAR = 2024  # Leap-year fixture; independent of today's date and live APIs.
RETRIEVED_AT = "2025-01-10T12:00:00+00:00"


def daily_payload():
    first = date(FIXTURE_YEAR, 1, 1)
    stamps = [(first + timedelta(days=offset)).isoformat() for offset in range(366)]
    payload = []
    for _, _, latitude, longitude in LOCATIONS:
        # A single spike of N degrees in a month of N days adds exactly 1 C
        # to that month's mean, including leap-year February.
        temperatures = [day.month + (calendar.monthrange(FIXTURE_YEAR, day.month)[1] if day.day == 1 else 0)
                        for day in map(date.fromisoformat, stamps)]
        payload.append({"latitude": latitude + 0.05, "longitude": longitude + 0.05,
                        "elevation": 100, "daily_units": {"temperature_2m_mean": "°C"},
                        "daily": {"time": list(stamps), "temperature_2m_mean": temperatures}})
    return payload


def fixture_snapshot():
    return build_snapshot(daily_payload(), FIXTURE_YEAR, RETRIEVED_AT, "a" * 64)


def destination():
    return {"id": "sochi", "name": "Сочи", "air_by_month": [10] * 12, "water_by_month": [26] * 12}


class FixedWeatherProvider:
    def __init__(self, air, water):
        self.air, self.water = air, water
        self.calls = []

    def get_weather(self, place, trip_date):
        self.calls.append((place["id"], trip_date))
        result = synthetic_weather(place, trip_date)
        result.update(air=self.air, water=self.water)
        return result


class WeatherSnapshotTests(unittest.TestCase):
    def write_snapshot(self, directory, snapshot):
        path = Path(directory) / "weather.json"
        path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        return path

    def test_committed_snapshot_has_complete_historical_coverage_and_separate_water_source(self):
        path = Path(__file__).resolve().parents[1] / "data" / "weather_snapshot.json"
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(snapshot["year"], 2025)
        self.assertEqual(snapshot["data_type"], "historical_reanalysis")
        self.assertEqual(snapshot["model"], "era5")
        self.assertEqual(len(snapshot["response_sha256"]), 64)
        self.assertEqual(set(snapshot["locations"]), {location[0] for location in LOCATIONS})
        catalog = SyntheticCatalogProvider().load()
        provider = SnapshotWeatherProvider(path)
        for place in catalog["destinations"]:
            with self.subTest(destination=place["id"]):
                location = snapshot["locations"][place["id"]]
                self.assertEqual(set(location["monthly"]), {str(month) for month in range(1, 13)})
                self.assertEqual(sum(month["days"] for month in location["monthly"].values()), 365)
                for month in range(1, 13):
                    self.assertEqual(location["monthly"][str(month)]["days"], calendar.monthrange(2025, month)[1])
                weather = provider.get_weather(place, date(2027, 11, 14))
                air = weather["field_sources"]["air"]
                water = weather["field_sources"]["water"]
                self.assertEqual(air["kind"], "real")
                self.assertEqual(air["data_type"], "historical_reanalysis")
                self.assertEqual(air["model"], "era5")
                self.assertEqual(air["retrieved_at"], snapshot["retrieved_at"])
                self.assertTrue(air["url"].startswith("https://archive-api.open-meteo.com/"))
                self.assertEqual(air["coverage"]["start_date"], "2025-01-01")
                self.assertEqual(air["coverage"]["end_date"], "2025-12-31")
                self.assertEqual(weather["air"], location["monthly"]["11"]["air_mean_c"])
                self.assertIn("Не прогноз", air["note"])
                self.assertIn(water["kind"], {"synthetic", "no_data"})
                self.assertIsNone(water["url"])
                self.assertEqual(weather["provenance"]["air"], air)

    def test_fixture_historical_period_does_not_become_a_trip_forecast(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = SnapshotWeatherProvider(self.write_snapshot(directory, fixture_snapshot()))
            first = provider.get_weather(destination(), date(2027, 2, 15))
            later = provider.get_weather(destination(), date(2030, 2, 15))
        self.assertEqual(first["air"], 3.0)
        self.assertEqual(first["air"], later["air"])
        self.assertEqual(first["field_sources"]["air"]["coverage"], {
            "start_date": "2024-01-01", "end_date": "2024-12-31", "timezone": "UTC", "month": 2, "days": 29,
        })
        self.assertIn("2024", first["field_sources"]["air"]["note"])
        self.assertIn("Не прогноз", first["field_sources"]["air"]["note"])
        self.assertEqual(first["water"], 26)
        self.assertEqual(first["field_sources"]["water"]["kind"], "synthetic")

    def test_real_air_does_not_turn_missing_water_into_real_data(self):
        place = destination()
        place["water_by_month"] = None
        with tempfile.TemporaryDirectory() as directory:
            provider = SnapshotWeatherProvider(self.write_snapshot(directory, fixture_snapshot()))
            weather = provider.get_weather(place, date(2027, 2, 15))
        self.assertEqual(weather["field_sources"]["air"]["kind"], "real")
        self.assertIsNone(weather["water"])
        self.assertEqual(weather["field_sources"]["water"]["kind"], "no_data")

    def test_missing_file_unknown_location_and_malformed_snapshot_never_claim_real_air(self):
        good = fixture_snapshot()
        invalid_year = deepcopy(good)
        invalid_year["year"] = True
        invalid_temperature = deepcopy(good)
        invalid_temperature["locations"]["sochi"]["monthly"]["2"]["air_mean_c"] = float("nan")
        invalid_boolean_temperature = deepcopy(good)
        invalid_boolean_temperature["locations"]["sochi"]["monthly"]["2"]["air_mean_c"] = True
        missing_source = deepcopy(good)
        del missing_source["locations"]["sochi"]["source_url"]
        malformed_locations = deepcopy(good)
        malformed_locations["locations"] = []
        fixtures = [None, "invalid json", [], {}, invalid_year, invalid_temperature,
                    invalid_boolean_temperature, missing_source, malformed_locations]
        with tempfile.TemporaryDirectory() as directory:
            for index, fixture in enumerate(fixtures):
                with self.subTest(fixture=index):
                    path = Path(directory) / f"fixture-{index}.json"
                    if isinstance(fixture, str):
                        path.write_text(fixture, encoding="utf-8")
                    elif fixture is not None:
                        path.write_text(json.dumps(fixture), encoding="utf-8")
                    weather = SnapshotWeatherProvider(path).get_weather(destination(), date(2027, 2, 15))
                    self.assertEqual(weather["air"], 10)
                    self.assertEqual(weather["field_sources"]["air"]["kind"], "synthetic")
                    self.assertIsNone(weather["field_sources"]["air"]["url"])
            unknown = {**destination(), "id": "unknown-city"}
            provider = SnapshotWeatherProvider(self.write_snapshot(directory, good))
            self.assertEqual(provider.get_weather(unknown, date(2027, 2, 15))["field_sources"]["air"]["kind"], "synthetic")

    def test_consumer_cannot_mutate_cached_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = SnapshotWeatherProvider(self.write_snapshot(directory, fixture_snapshot()))
            weather = provider.get_weather(destination(), date(2027, 2, 15))
            weather["field_sources"]["air"]["coordinates"]["latitude"] = -90
            weather["field_sources"]["air"]["coverage"]["start_date"] = "changed"
            fresh = provider.get_weather(destination(), date(2027, 2, 15))
        self.assertEqual(fresh["field_sources"]["air"]["coverage"]["start_date"], "2024-01-01")
        self.assertEqual(fresh["field_sources"]["air"]["coordinates"]["latitude"], LOCATIONS[0][2])

    def test_injected_weather_controls_warm_sea_filter_without_live_requests(self):
        for air, water, expected_options in ((30, 26, True), (10, 26, False), (30, 10, False), (30, None, False)):
            with self.subTest(air=air, water=water):
                state = TripState(session_id=f"weather-{air}-{water}")
                updated = dispatch_tool(state, "update_brief", {
                    "origin": "Москва", "destinations": ["Сочи"], "date_from": "2027-07-14",
                    "nights": 3, "adults": 2, "budget_total_rub": 200_000, "warm_sea": True,
                })
                self.assertTrue(updated["ok"], updated)
                provider = FixedWeatherProvider(air, water)
                result = dispatch_tool(state, "search_trips", {}, weather_provider=provider)
                self.assertTrue(result["ok"], result)
                self.assertEqual(bool(result["options"]), expected_options)
                self.assertEqual(provider.calls, [("sochi", date(2027, 7, 14))])
                for option in result["options"]:
                    self.assertEqual(option["weather"]["air"], air)
                    self.assertEqual(option["weather"]["water"], water)


class WeatherAggregationTests(unittest.TestCase):
    def test_aggregation_uses_calendar_months_including_leap_february(self):
        snapshot = fixture_snapshot()
        self.assertEqual(snapshot["year"], FIXTURE_YEAR)
        self.assertEqual(snapshot["retrieved_at"], RETRIEVED_AT)
        self.assertEqual(snapshot["coverage"]["end_date"], "2024-12-31")
        self.assertEqual(len(snapshot["locations"]), len(LOCATIONS))
        for location in snapshot["locations"].values():
            for month in range(1, 13):
                self.assertEqual(location["monthly"][str(month)]["air_mean_c"], month + 1.0)
                self.assertEqual(location["monthly"][str(month)]["days"], calendar.monthrange(FIXTURE_YEAR, month)[1])
            self.assertEqual(sum(month["days"] for month in location["monthly"].values()), 366)

    def test_refresh_rejects_incomplete_duplicate_and_invalid_daily_inputs(self):
        for invalid in ("missing_location", "missing_day", "duplicate_day", "wrong_year", "missing_value", "nan", "bool", "wrong_unit"):
            with self.subTest(invalid=invalid):
                payload = daily_payload()
                daily = payload[0]["daily"]
                if invalid == "missing_location":
                    payload.pop()
                elif invalid == "missing_day":
                    daily["time"].pop()
                    daily["temperature_2m_mean"].pop()
                elif invalid == "duplicate_day":
                    daily["time"][1] = daily["time"][0]
                elif invalid == "wrong_year":
                    daily["time"][0] = "2023-01-01"
                elif invalid == "missing_value":
                    daily["temperature_2m_mean"][0] = None
                elif invalid == "nan":
                    daily["temperature_2m_mean"][0] = float("nan")
                elif invalid == "bool":
                    daily["temperature_2m_mean"][0] = True
                else:
                    payload[0]["daily_units"]["temperature_2m_mean"] = "°F"
                with self.assertRaises(ValueError):
                    build_snapshot(payload, FIXTURE_YEAR, RETRIEVED_AT, "a" * 64)


if __name__ == "__main__":
    unittest.main()
