"""Exercise travel rules directly; these tests never call a language model."""

from copy import deepcopy
from datetime import date
import unittest

from app.catalog import SyntheticCatalogProvider
from app.state import TripState
from app.travel import dispatch_tool, perform_action


class MemoryCatalog:
    """A deterministic provider swap, independent of the live/default source."""

    def __init__(self, catalog):
        self.catalog = catalog

    def load(self):
        return deepcopy(self.catalog)


class TravelDomainTests(unittest.TestCase):
    BASE = {
        "origin": "Москва",
        "destinations": ["Сочи"],
        "date_from": "2026-11-14",
        "date_to": "2026-11-17",
        "adults": 2,
        "budget_total_rub": 200_000,
    }

    def setUp(self):
        self.state = TripState(session_id=self.id())

    def tool(self, name, args=None):
        return dispatch_tool(self.state, name, args or {})

    def action(self, name, **args):
        return perform_action(self.state, name, args)

    def success(self, result):
        self.assertTrue(result.get("ok"), result)
        return result

    def prepare(self, **changes):
        return self.success(self.tool("update_brief", {**self.BASE, **changes}))

    def search(self):
        return self.success(self.tool("search_trips"))

    def select(self):
        options = self.search()["options"]
        self.assertTrue(options, "Fixture must provide at least one synthetic trip")
        option = options[0]
        self.success(self.action("select", option_id=option["id"]))
        return option

    def book(self):
        option = self.select()
        self.success(self.tool("check_trip"))
        args = {"option_id": option["id"], "revision": self.state.revision}
        result = self.success(self.action("confirm_booking", **args))
        return option, args, result

    def test_full_trip_total_equals_all_three_components(self):
        self.prepare()
        options = self.search()["options"]
        self.assertTrue(options)
        for option in options:
            self.assertEqual(set(option["breakdown"]), {"transport", "hotel", "transfer"})
            self.assertEqual(option["total_rub"], sum(option["breakdown"].values()))
            self.assertGreater(option["total_rub"], 0)
            self.assertLessEqual(option["total_rub"], self.BASE["budget_total_rub"])
            self.assertEqual(option["data_source"], "synthetic")

    def test_pets_accessibility_duration_and_nightly_budget_are_hard_filters(self):
        self.prepare(pets=["собака"], accessible=True, max_travel_hours=6, budget_per_night_rub=7_000)
        options = self.search()["options"]
        self.assertTrue(options)
        for option in options:
            self.assertTrue(option["hotel"]["pet_friendly"])
            self.assertTrue(option["hotel"]["accessible"])
            self.assertLessEqual(option["transport"]["door_to_hotel_hours"], 6)
            self.assertLessEqual(option["breakdown"]["hotel"] / option["pricing"]["hotel"]["nights"], 7_000)

    def test_family_price_includes_round_trip_for_every_passenger(self):
        self.prepare(children_ages=[6, 10])
        options = self.search()["options"]
        self.assertTrue(options)
        for option in options:
            price = option["pricing"]["transport"]
            self.assertEqual(price["adults"], 2)
            self.assertEqual(price["children"], 2)
            self.assertEqual(len(price["child_roundtrip_rub"]), 2)
            expected = 2 * price["per_adult_roundtrip_rub"] + sum(price["child_roundtrip_rub"])
            self.assertEqual(option["breakdown"]["transport"], expected)

    def test_hotel_price_covers_every_night_room_and_surcharge(self):
        self.prepare(children_ages=[6, 10], pets=["собака"])
        options = self.search()["options"]
        self.assertTrue(options)
        for option in options:
            price = option["pricing"]["hotel"]
            self.assertEqual(price["nights"], 3)
            self.assertGreaterEqual(price["rooms"], 1)
            expected = price["rooms"] * price["nights"] * price["nightly_room_rub"]
            expected += price["meal_total_rub"] + price["pet_total_rub"]
            self.assertEqual(option["breakdown"]["hotel"], expected)
            self.assertGreater(price["pet_total_rub"], 0)

    def test_impossible_budget_returns_no_fabricated_fit(self):
        self.prepare(adults=4, budget_total_rub=1_000, warm_sea=True, max_travel_hours=2)
        result = self.search()
        self.assertEqual(result["options"], [])
        self.assertIsNone(self.state.selected)
        self.assertIsNone(self.state.booking)

    def test_family_without_child_age_needs_clarification(self):
        self.prepare(children_count=1, children_ages=[])
        result = self.tool("search_trips")
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.state.options, [])

    def test_pet_without_weight_blocks_confirmation_until_clarified(self):
        self.prepare(pets=["собака"])
        option = self.select()
        result = self.action("confirm_booking", option_id=option["id"], revision=self.state.revision)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "confirmation_details_required")
        self.assertIn("pet_details", result["error"]["missing_fields"])
        self.assertEqual(self.state.bookings, [])

        self.success(self.tool("update_brief", {"pet_details": [{"species": "dog", "weight_kg": 3}]}))
        self.book()
        self.assertEqual(len(self.state.bookings), 1)

    def test_pet_weight_over_transport_or_hotel_limit_has_no_fit(self):
        self.prepare(pets=["собака"], pet_details=[{"species": "dog", "weight_kg": 100}])
        result = self.search()
        self.assertEqual(result["options"], [])

    def test_accessible_trip_checks_the_complete_chain_before_purchase(self):
        self.prepare(accessible=True)
        option, _, _ = self.book()
        self.assertTrue(option["hotel"]["accessible"])
        self.assertTrue(option["hotel"]["transfer_accessible"])
        self.assertEqual(option["checkout_missing"], [])

    def test_accessible_hotel_cannot_hide_inaccessible_transport_or_transfer(self):
        self.prepare(accessible=True)
        for inaccessible_leg in ("transport", "transfer"):
            with self.subTest(inaccessible_leg=inaccessible_leg):
                catalog = SyntheticCatalogProvider().load()
                for destination in catalog["destinations"]:
                    if inaccessible_leg == "transport":
                        for route in destination["transport"]:
                            route["accessible"] = False
                    else:
                        for hotel in destination["hotels"]:
                            hotel["transfer_accessible"] = False
                result = dispatch_tool(self.state, "search_trips", {}, provider=MemoryCatalog(catalog))
                self.success(result)
                self.assertEqual(result["options"], [])

    def test_dates_derive_number_of_paid_nights(self):
        self.prepare()
        self.assertEqual(self.state.brief.nights, 3)
        self.success(self.tool("update_brief", {"date_from": "2026-11-20", "date_to": "2026-11-25"}))
        self.assertEqual(self.state.brief.nights, 5)
        for option in self.search()["options"]:
            self.assertEqual(option["pricing"]["hotel"]["nights"], 5)

    def test_start_and_nights_derive_checkout_date(self):
        self.success(self.tool("update_brief", {"origin": "Москва", "date_from": "2026-11-14", "nights": 5, "adults": 2}))
        self.assertEqual(self.state.brief.date_to, date(2026, 11, 19))

    def test_changing_only_nights_moves_checkout(self):
        self.prepare()
        self.success(self.tool("update_brief", {"nights": 5}))
        self.assertEqual(self.state.brief.date_from, date(2026, 11, 14))
        self.assertEqual(self.state.brief.date_to, date(2026, 11, 19))
        self.assertEqual(self.state.brief.nights, 5)

    def test_inconsistent_explicit_dates_and_nights_are_rejected(self):
        result = self.tool("update_brief", {**self.BASE, "nights": 2})
        self.assertFalse(result["ok"], result)
        self.assertIsNone(self.state.brief.date_from)

    def test_invalid_patch_is_atomic(self):
        self.prepare()
        snapshot = self.state.model_dump(mode="json", exclude={"tool_events"})
        result = self.tool("update_brief", {"date_to": "2026-11-13", "origin": "Казань"})
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.state.model_dump(mode="json", exclude={"tool_events"}), snapshot)

    def test_invalid_search_does_not_erase_current_quotes(self):
        self.prepare()
        self.select()
        snapshot = self.state.model_dump(mode="json", exclude={"tool_events"})
        result = self.tool("search_trips", {"limit": 0})
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.state.model_dump(mode="json", exclude={"tool_events"}), snapshot)

    def test_invalid_ranges_are_rejected(self):
        for patch in ({"adults": 0}, {"children_ages": [-1]}, {"nights": 0}, {"month": 13}, {"budget_total_rub": -5}, {"max_travel_hours": -1}):
            with self.subTest(patch=patch):
                self.assertFalse(self.tool("update_brief", patch)["ok"])

    def test_patch_preserves_agreed_constraints(self):
        self.prepare(children_ages=[6], pets=["собака"], max_travel_hours=5)
        self.success(self.tool("update_brief", {"budget_total_rub": 150_000}))
        self.assertEqual(self.state.brief.origin, "Москва")
        self.assertEqual(self.state.brief.children_ages, [6])
        self.assertEqual(self.state.brief.pets, ["собака"])
        self.assertEqual(self.state.brief.max_travel_hours, 5)
        self.assertEqual(self.state.brief.budget_total_rub, 150_000)

    def test_explicit_null_clears_optional_constraint(self):
        self.prepare(max_travel_hours=5)
        self.success(self.tool("update_brief", {"max_travel_hours": None, "budget_total_rub": None}))
        self.assertIsNone(self.state.brief.max_travel_hours)
        self.assertIsNone(self.state.brief.budget_total_rub)
        self.assertEqual(self.state.brief.adults, 2)

    def test_changed_constraints_invalidate_selection_and_old_quotes(self):
        self.prepare()
        option = self.select()
        revision = self.state.revision
        self.success(self.tool("update_brief", {"pets": ["собака"]}))
        self.assertGreater(self.state.revision, revision)
        self.assertIsNone(self.state.selected)
        self.assertEqual(self.state.options, [])
        result = self.action("confirm_booking", option_id=option["id"], revision=revision)
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.state.bookings, [])

    def test_wrong_quote_revision_cannot_be_confirmed(self):
        self.prepare()
        option = self.select()
        result = self.action("confirm_booking", option_id=option["id"], revision=self.state.revision - 1)
        self.assertFalse(result["ok"], result)
        self.assertIsNone(self.state.booking)

    def test_repeated_confirmation_is_idempotent(self):
        self.prepare()
        _, args, first = self.book()
        repeated = self.success(self.action("confirm_booking", **args))
        self.assertEqual(repeated["booking"], first["booking"])
        self.assertEqual(len(self.state.bookings), 1)

    def test_unknown_option_cannot_be_confirmed(self):
        self.prepare()
        self.search()
        result = self.action("confirm_booking", option_id="unknown-option", revision=self.state.revision)
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.state.bookings, [])

    def test_unknown_option_does_not_change_selection(self):
        self.prepare()
        self.select()
        before = deepcopy(self.state.selected)
        self.assertFalse(self.action("select", option_id="unknown-option")["ok"])
        self.assertEqual(self.state.selected, before)

    def test_reset_preserves_purchases_and_saved_preferences(self):
        self.prepare()
        self.book()
        self.success(self.tool("remember_preferences", {"preferences": {"transport_mode": "rail"}}))
        purchases = deepcopy(self.state.bookings)
        preferences = deepcopy(self.state.preferences)
        self.success(self.action("reset_trip"))
        self.assertEqual(self.state.bookings, purchases)
        self.assertEqual(self.state.preferences, preferences)
        self.assertIsNone(self.state.booking)
        self.assertIsNone(self.state.selected)
        self.assertEqual(self.state.options, [])

    def test_later_constraints_do_not_rewrite_purchase_archive(self):
        self.prepare()
        self.book()
        archived = deepcopy(self.state.bookings)
        self.success(self.tool("update_brief", {"destinations": ["Казань"], "pets": ["собака"]}))
        self.assertEqual(self.state.bookings, archived)

    def test_post_booking_service_is_only_a_request(self):
        self.prepare()
        self.book()
        before = deepcopy(self.state.bookings[0])
        result = self.success(self.action("post_booking", type="early_check_in", details="Приезжаем в 7 утра"))
        self.assertIn("request", result)
        request = result["request"]
        self.assertNotIn(request.get("status"), {"confirmed", "approved", "fulfilled"})
        self.assertEqual(request["type"], "early_check_in")
        self.assertEqual(self.state.bookings[0]["option"], before["option"])

    def test_post_booking_requires_an_existing_purchase(self):
        self.prepare()
        self.assertFalse(self.action("post_booking", type="early_check_in", details="В 7 утра")["ok"])

    def test_multi_city_request_is_not_returned_as_single_city_trip(self):
        self.prepare(destinations=["Калининград", "Светлогорск"])
        result = self.tool("search_trips")
        self.assertFalse(result.get("options"), result)
        self.assertEqual(self.state.brief.destinations, ["Калининград", "Светлогорск"])


if __name__ == "__main__":
    unittest.main()
