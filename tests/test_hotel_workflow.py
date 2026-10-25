"""Hotel-only workflow acceptance through the same domain tool/action adapter."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts import Completion
from app.main import create_app
from app.state import TripState
from app.travel import dispatch_tool, perform_action
from eval.hotels import FixtureHotelProvider


class ExpiredCancellationProvider(FixtureHotelProvider):
    def search(self, query):
        return [offer.model_copy(update={"free_cancellation_until": datetime(2020, 1, 1, tzinfo=timezone.utc),
                                          "cancellation_description": "Free cancellation ended 2020-01-01"})
                if offer.refundable else offer for offer in super().search(query)]


class MultipleRatesProvider(FixtureHotelProvider):
    def search(self, query):
        offers = super().search(query)
        comfort = next(offer for offer in offers if offer.hotel_id == "B-comfort")
        discounted = comfort.total_rub * 4 // 5
        offers.append(comfort.model_copy(update={
            "offer_id": comfort.offer_id + "/discount", "rate_id": "discount",
            "refundable": False, "free_cancellation_until": None,
            "cancellation_description": "Nonrefundable discount",
            "total_rub": discounted, "price_breakdown": {"rooms": discounted},
        }))
        return offers


class AfterCancellationDeadline(datetime):
    @classmethod
    def now(cls, tz=None):
        value = datetime(2027, 11, 13, 0, 1, tzinfo=timezone.utc)
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)


class HotelWorkflowTests(unittest.TestCase):
    BASE = {"search_mode": "hotel", "destinations": ["Тестоград"], "adults": 2,
            "date_from": "2027-11-14", "date_to": "2027-11-17", "hotel_priority": "price"}

    def setUp(self):
        self.state = TripState(session_id=self.id())
        self.provider = FixtureHotelProvider()

    def tool(self, name, args=None):
        return dispatch_tool(self.state, name, args or {}, hotel_provider=self.provider)

    def action(self, name, **args):
        return perform_action(self.state, name, args, hotel_provider=self.provider)

    def success(self, result):
        self.assertTrue(result.get("ok"), result)
        return result

    def prepare(self, **changes):
        self.success(self.tool("update_brief", {**self.BASE, **changes}))
        return self.success(self.tool("search_hotels"))["options"]

    def select(self, option):
        self.success(self.action("select", option_id=option["id"]))

    def snapshot(self):
        return self.state.model_dump(mode="json", exclude={"tool_events"})

    def test_hotel_search_needs_neither_origin_nor_budget_and_uses_injected_provider(self):
        options = self.prepare()
        self.assertEqual(len(options), 5)
        self.assertIsNone(self.state.brief.origin)
        self.assertIsNone(self.state.brief.budget_total_rub)
        self.assertIsNone(self.state.brief.budget_per_night_rub)
        self.assertTrue(self.provider.search_calls)
        self.assertEqual(options[0]["hotel_offer"]["hotel_id"], "E-adults")
        self.assertTrue(all(option["hotel_offer"]["provider"] == "manual_fixture" for option in options))

        capped = self.prepare(budget_per_night_rub=6_000)
        # A's advertised room is 6000, but its mandatory 600 fee makes a
        # three-night stay cost 6200/night. The whole-stay cap must exclude it.
        self.assertEqual({option["hotel_offer"]["hotel_id"] for option in capped}, {"E-adults"})
        self.assertIsNone(self.state.brief.budget_total_rub)

    def test_hotel_purchase_contains_only_explicit_stay_price_and_no_fake_legs(self):
        option = self.prepare()[0]
        self.select(option)
        self.assertEqual(option["kind"], "hotel_only")
        self.assertIsNone(option["transport"])
        self.assertIsNone(option["transfer"])
        self.assertEqual(option["breakdown"], {"hotel": option["hotel_offer"]["total_rub"]})
        self.assertEqual(option["total_rub"], option["hotel_offer"]["total_rub"])
        self.assertNotIn("origin", option["hotel_query"])
        self.success(self.tool("check_trip"))
        self.success(self.action("confirm_booking", option_id=option["id"], revision=self.state.revision))
        self.assertEqual(self.state.booking["total_rub"], option["hotel_offer"]["total_rub"])
        self.assertEqual(self.state.booking["option"]["breakdown"], {"hotel": option["total_rub"]})
        self.assertTrue(self.provider.recheck_calls)
        self.success(self.action("post_booking", type="transfer", details="Уточнить стоимость трансфера, пока не покупать"))
        self.assertEqual(self.state.booking["total_rub"], option["hotel_offer"]["total_rub"])
        self.assertIsNone(self.state.booking["option"]["transfer"])
        self.assertEqual(self.state.booking["requests"][-1]["status"], "demo_pending")

    def test_supplier_price_change_requires_new_quote_and_unavailability_blocks_purchase(self):
        option = self.prepare()[0]
        self.select(option)
        old_args = {"option_id": option["id"], "revision": self.state.revision}
        self.provider.adjustments["E-adults"] = 1_200
        changed = self.action("confirm_booking", **old_args)
        self.assertFalse(changed["ok"], changed)
        self.assertEqual(changed["error"]["code"], "offer_changed")
        self.assertTrue(changed["error"]["needs_new_revision"])
        self.assertEqual(self.state.bookings, [])

        refreshed = self.success(self.tool("search_hotels"))["options"][0]
        self.assertEqual(refreshed["total_rub"], option["total_rub"] + 1_200)
        self.assertGreater(self.state.revision, old_args["revision"])
        self.assertFalse(self.action("confirm_booking", **old_args)["ok"])
        self.select(refreshed)
        self.provider.unavailable.add("E-adults")
        unavailable = self.action("confirm_booking", option_id=refreshed["id"], revision=self.state.revision)
        self.assertFalse(unavailable["ok"], unavailable)
        self.assertEqual(unavailable["error"]["code"], "offer_unavailable")
        self.assertEqual(self.state.bookings, [])

        self.provider.unavailable.clear()
        self.success(self.action("confirm_booking", option_id=refreshed["id"], revision=self.state.revision))
        self.assertEqual(self.state.booking["total_rub"], refreshed["total_rub"])
        self.assertEqual(len(self.state.bookings), 1)

    def test_revise_preserves_hotel_choice_updates_full_price_and_invalidates_old_confirmation(self):
        option = self.prepare()[0]
        self.select(option)
        old_revision = self.state.revision
        result = self.success(self.tool("revise_trip", {"changes": {"nights": 5}}))
        self.assertEqual(self.state.selected["hotel_offer"]["hotel_id"], "E-adults")
        self.assertEqual(self.state.selected["kind"], "hotel_only")
        self.assertIsNone(self.state.selected["transport"])
        self.assertEqual(self.state.brief.destinations, ["Тестоград"])
        self.assertIsNone(self.state.brief.origin)
        self.assertTrue(result["change_summary"]["selection_preserved"])
        self.assertEqual(result["change_summary"]["price"], {
            "before_rub": 15_000, "after_rub": 25_000, "delta_rub": 10_000,
        })
        self.assertFalse(self.action("confirm_booking", option_id=option["id"], revision=old_revision)["ok"])
        self.assertEqual(self.state.bookings, [])

    def test_invalid_revision_is_atomic_and_new_child_excludes_adults_only_selection(self):
        option = self.prepare()[0]
        self.select(option)
        before = deepcopy(self.snapshot())
        invalid = self.tool("revise_trip", {"changes": {"date_to": "2027-11-10"}})
        self.assertFalse(invalid["ok"], invalid)
        self.assertEqual(self.snapshot(), before)

        changed = self.success(self.tool("revise_trip", {"changes": {"children_ages": [6]}}))
        self.assertFalse(changed["change_summary"]["selection_preserved"])
        self.assertIsNone(self.state.selected)
        self.assertEqual(self.state.options[0]["hotel_offer"]["hotel_id"], "A-budget")
        self.assertNotIn("E-adults", {option["hotel_offer"]["hotel_id"] for option in self.state.options})
        self.assertIsNone(self.state.brief.budget_total_rub)
        self.assertIsNone(self.state.brief.origin)
        self.assertEqual(self.state.brief.date_from.isoformat(), "2027-11-14")

    def test_expired_free_cancellation_is_not_presented_or_ranked_as_refundable(self):
        self.provider = ExpiredCancellationProvider()
        options = self.prepare(hotel_priority="comfort")
        self.assertTrue(options)
        self.assertTrue(any(option["hotel_offer"]["refundable"] for option in options), "Keep the supplier's original policy flag for provenance")
        self.assertTrue(all(option["hotel"]["refundable"] is False for option in options))
        compared = self.success(self.tool("compare_hotels"))
        self.assertIsNone(compared["best_by_criterion"]["cancellation"]["option_id"])
        self.assertTrue(all(row["refundable"] is False for row in compared["comparison"]))
        self.assertEqual(self.prepare(hotel_priority="comfort", refundable=True), [])

    def test_free_cancellation_expiring_after_search_requires_a_new_quote(self):
        option = self.prepare(hotel_priority="comfort")[0]
        self.assertTrue(option["hotel"]["refundable"])
        self.select(option)
        with patch("app.hotels.datetime", AfterCancellationDeadline), patch("app.travel.datetime", AfterCancellationDeadline):
            expired = self.action("confirm_booking", option_id=option["id"], revision=self.state.revision)
            self.assertFalse(expired["ok"], expired)
            self.assertEqual(expired["error"]["code"], "offer_changed")
            self.assertTrue(expired["error"]["needs_new_revision"])
            self.assertEqual(self.state.bookings, [])

            refreshed = self.success(self.tool("search_hotels"))["options"][0]
            self.assertFalse(refreshed["hotel"]["refundable"])
            self.select(refreshed)
            self.success(self.action("confirm_booking", option_id=refreshed["id"], revision=self.state.revision))
            self.assertFalse(self.state.booking["option"]["hotel"]["refundable"])

    def test_revise_preserves_explicit_rate_even_when_another_rate_of_same_hotel_ranks_higher(self):
        self.provider = MultipleRatesProvider()
        options = self.prepare(hotel_priority="price")
        selected = next(option for option in options if option["hotel_offer"]["hotel_id"] == "B-comfort")
        self.assertEqual(selected["hotel_offer"]["rate_id"], "discount")
        self.select(selected)
        result = self.success(self.tool("revise_trip", {"changes": {"hotel_priority": "comfort"}}))
        self.assertTrue(result["change_summary"]["selection_preserved"])
        self.assertEqual(self.state.selected["hotel_offer"]["rate_id"], "discount")
        self.assertEqual(self.state.selected["hotel_offer"]["room_id"], selected["hotel_offer"]["room_id"])
        self.assertEqual(self.state.selected["total_rub"], selected["total_rub"])
        self.assertIn(self.state.selected["id"], {option["id"] for option in self.state.options})
        hotel_ids = [option["hotel_offer"]["hotel_id"] for option in self.state.options]
        self.assertEqual(len(hotel_ids), len(set(hotel_ids)))


class ScriptedHotelModel:
    """Composition fixture with no NLP scoring or external model requests."""

    def __init__(self):
        self.steps = [
            ("update_brief", deepcopy(HotelWorkflowTests.BASE)),
            ("search_hotels", {}),
            ("compare_hotels", {"priority": "price"}),
            None,
            ("search_hotels", {}),
            ("compare_hotels", {"priority": "price"}),
            None,
        ]
        self.requests = 0

    async def complete(self, messages, tools):
        step = self.steps[self.requests]
        self.requests += 1
        if step is None:
            return Completion({"role": "assistant", "content": "Сравнение отелей готово."}, {"cost": 0}, "stop")
        name, args = step
        assert name in {tool["function"]["name"] for tool in tools}
        return Completion({"role": "assistant", "content": None, "tool_calls": [{
            "id": f"hotel-test-{self.requests}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }]}, {"cost": 0}, "tool_calls")


class HotelHTTPCompositionTests(unittest.TestCase):
    def test_injected_provider_recommendation_recheck_checkout_and_restore(self):
        provider = FixtureHotelProvider()
        model = ScriptedHotelModel()
        config = Settings(llm_api_key="", database_url="", llm_max_steps=6,
                          llm_session_budget_usd=1, data_dir=str(Path(__file__).resolve().parents[1] / "data"))
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "hotels.sqlite3")
            with TestClient(create_app(database_path=database, client=model,
                                       hotel_provider=provider, config=config)) as client:
                sid = client.get("/api/state").json()["session_id"]
                response = client.post("/api/chat", json={"session_id": sid, "message": "Подбери отель"})
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                self.assertEqual(model.requests, 4)
                self.assertNotIn("tool_results", data)
                self.assertNotIn("history", data["state"])
                recommendation = data["state"]["recommendation"]
                option = next(option for option in data["state"]["options"] if option["id"] == recommendation["option_id"])
                self.assertEqual(option["kind"], "hotel_only")
                self.assertEqual(option["hotel_offer"]["hotel_id"], "E-adults")
                self.assertEqual(client.post("/api/action", json={"session_id": sid, "action": "select", "args": {"option_id": option["id"]}}).status_code, 200)
                old_args = {"option_id": option["id"], "revision": data["state"]["revision"]}

                provider.adjustments["E-adults"] = 1_200
                refused = client.post("/api/action", json={"session_id": sid, "action": "confirm_booking", "args": old_args})
                self.assertEqual(refused.status_code, 400, refused.text)
                self.assertEqual(refused.json()["error"], "offer_changed")
                self.assertEqual(refused.json()["state"]["bookings"], [])

                refreshed = client.post("/api/chat", json={"session_id": sid, "message": "Обнови цены"})
                self.assertEqual(refreshed.status_code, 200, refreshed.text)
                current = refreshed.json()["state"]
                self.assertGreater(current["revision"], old_args["revision"])
                new_option = next(option for option in current["options"] if option["id"] == current["recommendation"]["option_id"])
                self.assertEqual(new_option["total_rub"], option["total_rub"] + 1_200)
                self.assertEqual(client.post("/api/action", json={"session_id": sid, "action": "select", "args": {"option_id": new_option["id"]}}).status_code, 200)
                confirmed = client.post("/api/action", json={"session_id": sid, "action": "confirm_booking", "args": {
                    "option_id": new_option["id"], "revision": current["revision"],
                }})
                self.assertEqual(confirmed.status_code, 200, confirmed.text)
                booking = confirmed.json()["state"]["booking"]
                self.assertEqual(booking["total_rub"], new_option["total_rub"])

            with TestClient(create_app(database_path=database, client=model,
                                       hotel_provider=provider, config=config)) as restarted:
                restored = restarted.get("/api/state", params={"session_id": sid}).json()["state"]
                self.assertEqual(restored["stage"], "booked")
                self.assertEqual(len(restored["bookings"]), 1)
                self.assertEqual(restored["booking"]["reference"], booking["reference"])
                self.assertEqual(restored["booking"]["total_rub"], new_option["total_rub"])
                self.assertEqual(model.requests, 7)


if __name__ == "__main__":
    unittest.main()
