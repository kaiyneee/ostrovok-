"""Acceptance checks for the agency workflow, independent of an LLM or HTTP."""

from copy import deepcopy
import unittest

from app.state import TripState
from app.travel import dispatch_tool, perform_action


class TravelWorkflowTests(unittest.TestCase):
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

    def success(self, result):
        self.assertTrue(result.get("ok"), result)
        return result

    def prepare(self, **patch):
        self.success(self.tool("update_brief", {**self.BASE, **patch}))
        options = self.success(self.tool("search_trips"))["options"]
        self.assertGreaterEqual(len(options), 2)
        return options

    def select(self, option):
        self.success(perform_action(self.state, "select", {"option_id": option["id"]}))

    def snapshot(self):
        # A rejected or read-only operation still leaves an audit event.
        return self.state.model_dump(mode="json", exclude={"tool_events"})

    @staticmethod
    def identity(option):
        return option["destination"], option["hotel"]["id"], option["transport"]["mode"]

    def test_compare_reads_current_quotes_without_changing_plan(self):
        options = self.prepare()
        self.select(options[0])
        snapshot = self.snapshot()
        requested = [option["id"] for option in options[:2]]
        compared = self.success(self.tool("compare_trips", {"option_ids": requested, "priority": "budget"}))
        self.assertEqual(self.snapshot(), snapshot)
        self.assertEqual(compared["revision"], self.state.revision)
        self.assertEqual({row["option_id"] for row in compared["comparison"]}, set(requested))
        by_id = {option["id"]: option for option in options}
        for row in compared["comparison"]:
            original = by_id[row["option_id"]]
            self.assertEqual(row["total_rub"], original["total_rub"])
            self.assertEqual(row["door_to_hotel_hours"], original["transport"]["door_to_hotel_hours"])
            self.assertEqual(row["refundable"], original["hotel"]["refundable"])
            self.assertEqual(row["tradeoffs"], original["tradeoffs"])
        self.assertEqual(by_id[compared["recommended_option_id"]]["total_rub"], min(by_id[option_id]["total_rub"] for option_id in requested))

    def test_compare_uses_price_and_time_priorities_deterministically(self):
        options = self.prepare()
        by_id = {option["id"]: option for option in options}
        for priority in ("budget", "time"):
            with self.subTest(priority=priority):
                first = self.success(self.tool("compare_trips", {"priority": priority}))
                repeated = self.success(self.tool("compare_trips", {"priority": priority}))
                self.assertEqual(first, repeated)
                recommended = by_id[first["recommended_option_id"]]
                if priority == "budget":
                    self.assertEqual(recommended["total_rub"], min(option["total_rub"] for option in options))
                else:
                    self.assertEqual(recommended["transport"]["door_to_hotel_hours"], min(option["transport"]["door_to_hotel_hours"] for option in options))

    def test_compare_rejects_unknown_quote_and_invalid_priority_without_mutation(self):
        options = self.prepare()
        self.select(options[0])
        for args in ({"option_ids": [options[0]["id"], "invented-option"]}, {"priority": "invented-priority"}):
            with self.subTest(args=args):
                snapshot = self.snapshot()
                result = self.tool("compare_trips", args)
                self.assertFalse(result["ok"], result)
                self.assertEqual(self.snapshot(), snapshot)
                self.assertNotIn("comparison", result)

    def test_compare_cannot_invent_options_before_search(self):
        snapshot = self.snapshot()
        result = self.tool("compare_trips")
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.snapshot(), snapshot)
        self.assertFalse(result.get("comparison"))

    def test_compare_exposes_actual_criteria_and_comfort_price_premium(self):
        options = self.prepare()
        by_id = {option["id"]: option for option in options}
        result = self.success(self.tool("compare_trips", {"priority": "comfort"}))
        compared = result["comparison"]
        self.assertLessEqual(len(compared), 3)
        cheapest_price = min(option["total_rub"] for option in options)
        self.assertEqual(min(row["total_rub"] for row in compared), cheapest_price)
        recommended = by_id[result["recommended_option_id"]]
        self.assertEqual(result["price_premium_rub"], recommended["total_rub"] - cheapest_price)
        self.assertTrue(result["recommendation_reason"])
        visible_ids = {row["option_id"] for row in compared}
        for criterion in result["best_by_criterion"].values():
            self.assertTrue(criterion["reason"])
            if criterion["option_id"] is not None:
                self.assertIn(criterion["option_id"], visible_ids)
        cheapest = result["best_by_criterion"]["cost"]
        self.assertEqual(cheapest["value"], by_id[cheapest["option_id"]]["total_rub"])
        fastest = result["best_by_criterion"]["time"]
        self.assertEqual(fastest["value"], by_id[fastest["option_id"]]["transport"]["door_to_hotel_hours"])

    def test_revise_preserves_agreements_and_compatible_selection_with_price_delta(self):
        options = self.prepare(children_ages=[6], pets=["собака"], pet_details=[{"species": "dog", "weight_kg": 3}])
        selected = deepcopy(options[0])
        self.select(selected)
        before = self.state.brief.model_dump(mode="json")
        revision = self.state.revision

        result = self.success(self.tool("revise_trip", {"changes": {"date_to": "2026-11-19"}}))

        self.assertEqual(self.state.brief.nights, 5)
        for field in ("origin", "destinations", "adults", "children_ages", "pets", "pet_details", "budget_total_rub"):
            self.assertEqual(self.state.brief.model_dump(mode="json")[field], before[field])
        self.assertGreater(self.state.revision, revision)
        self.assertEqual(self.identity(self.state.selected), self.identity(selected))
        self.assertNotEqual(self.state.selected["id"], selected["id"])
        self.assertEqual(result["selected"], self.state.selected)
        summary = result["change_summary"]
        self.assertTrue(summary["selection_preserved"])
        self.assertIn("date_to", {field["field"] for field in summary["fields"]})
        self.assertEqual(summary["price"]["before_rub"], selected["total_rub"])
        self.assertEqual(summary["price"]["after_rub"], self.state.selected["total_rub"])
        self.assertEqual(summary["price"]["delta_rub"], self.state.selected["total_rub"] - selected["total_rub"])
        self.assertGreater(summary["price"]["delta_rub"], 0)

    def test_revised_quote_rejects_old_confirmation_and_accepts_current_one(self):
        options = self.prepare()
        self.select(options[0])
        old_args = {"option_id": options[0]["id"], "revision": self.state.revision}
        self.success(self.tool("revise_trip", {"changes": {"nights": 5}}))

        stale = perform_action(self.state, "confirm_booking", old_args)
        self.assertFalse(stale["ok"], stale)
        self.assertEqual(stale["error"]["code"], "stale_quote")
        self.assertEqual(self.state.bookings, [])

        self.success(perform_action(self.state, "confirm_booking", {"option_id": self.state.selected["id"], "revision": self.state.revision}))
        self.assertEqual(len(self.state.bookings), 1)

    def test_revise_does_not_keep_a_selection_that_breaks_new_constraint(self):
        options = self.prepare()
        selected = next(option for option in options if option["transport"]["mode"] == "rail")
        self.select(selected)
        result = self.success(self.tool("revise_trip", {"changes": {"transport_mode": "flight"}}))
        self.assertTrue(self.state.options)
        self.assertTrue(all(option["transport"]["mode"] == "flight" for option in self.state.options))
        self.assertIsNone(self.state.selected)
        self.assertFalse(result["change_summary"]["selection_preserved"])
        self.assertTrue(result["change_summary"]["selection_reason"])

    def test_revise_errors_leave_previous_brief_quotes_and_selection_intact(self):
        options = self.prepare()
        self.select(options[0])
        for changes in ({"date_to": "2026-11-10"}, {"budget_total_rub": None}, {"origin": "Нет такого города"}):
            with self.subTest(changes=changes):
                snapshot = self.snapshot()
                result = self.tool("revise_trip", {"changes": changes})
                self.assertFalse(result["ok"], result)
                self.assertEqual(self.snapshot(), snapshot)

    def test_revise_with_impossible_budget_records_new_constraints_and_no_fit(self):
        options = self.prepare()
        self.select(options[0])
        revision = self.state.revision
        result = self.success(self.tool("revise_trip", {"changes": {"budget_total_rub": 1_000}}))
        self.assertEqual(self.state.brief.budget_total_rub, 1_000)
        self.assertEqual(self.state.brief.destinations, ["Сочи"])
        self.assertEqual(self.state.options, [])
        self.assertIsNone(self.state.selected)
        self.assertGreater(self.state.revision, revision)
        self.assertEqual(result["options"], [])
        self.assertEqual(result["change_summary"]["price"]["before_rub"], options[0]["total_rub"])
        self.assertIsNone(result["change_summary"]["price"]["after_rub"])
        self.assertTrue(result.get("rejection_reasons"))

    def test_revising_after_purchase_does_not_rewrite_or_reconfirm_archive(self):
        options = self.prepare()
        self.select(options[0])
        self.success(perform_action(self.state, "confirm_booking", {"option_id": options[0]["id"], "revision": self.state.revision}))
        archive = deepcopy(self.state.bookings)
        self.success(self.tool("revise_trip", {"changes": {"nights": 5}}))
        self.assertEqual(self.state.bookings, archive)
        self.assertNotEqual(self.state.public()["stage"], "booked")

    def test_public_stage_and_next_actions_follow_actual_workflow(self):
        public = self.state.public()
        self.assertEqual(public["stage"], "discovery")
        self.assertIn("search_trips", public["next_actions"])
        self.assertNotIn("confirm_booking", public["next_actions"])

        options = self.prepare()
        public = self.state.public()
        self.assertEqual(public["stage"], "shortlist")
        self.assertIn("compare_trips", public["next_actions"])
        self.assertIn("select_trip", public["next_actions"])
        self.assertNotIn("confirm_booking", public["next_actions"])

        self.select(options[0])
        public = self.state.public()
        self.assertEqual(public["stage"], "review")
        self.assertIn("confirm_booking", public["next_actions"])
        self.success(perform_action(self.state, "confirm_booking", {"option_id": options[0]["id"], "revision": self.state.revision}))
        public = self.state.public()
        self.assertEqual(public["stage"], "booked")
        self.assertIn("post_booking_request", public["next_actions"])
        self.assertNotIn("confirm_booking", public["next_actions"])

        self.success(perform_action(self.state, "reset_trip", {}))
        self.assertEqual(self.state.public()["stage"], "discovery")
        self.assertEqual(len(self.state.bookings), 1)

    def test_public_workflow_does_not_offer_confirmation_before_pet_details(self):
        options = self.prepare(pets=["собака"])
        self.select(options[0])
        public = self.state.public()
        self.assertEqual(public["stage"], "review")
        self.assertNotIn("confirm_booking", public["next_actions"])
        self.success(self.tool("revise_trip", {"changes": {"pet_details": [{"species": "dog", "weight_kg": 3}]}}))
        self.assertIn("confirm_booking", self.state.public()["next_actions"])


if __name__ == "__main__":
    unittest.main()
