"""Hotel matching acceptance from independent labels, without an agent or HTTP."""

from copy import deepcopy
import unittest

from pydantic import ValidationError

from app.hotels import HotelOffer, HotelQuery, HotelSelectionPolicy
from eval.hotels import FixtureHotelProvider, load_fixture, run_pair


class HotelMatchingTests(unittest.TestCase):
    def setUp(self):
        self.fixture, self.pairs = load_fixture()
        self.provider = FixtureHotelProvider(self.fixture)
        self.policy = HotelSelectionPolicy()

    def query(self, **changes):
        return HotelQuery.model_validate({**self.fixture["base_query"], **changes})

    def offer(self, query, hotel_id):
        return next(offer for offer in self.provider.search(query) if offer.hotel_id == hotel_id)

    def test_five_independently_labelled_counterfactual_pairs(self):
        self.assertEqual(len(self.pairs), 5)
        for pair in self.pairs:
            with self.subTest(pair=pair["id"]):
                result = run_pair(self.fixture, pair)
                self.assertTrue(result["passed"], result)

    def test_multi_rate_shortlist_has_distinct_hotels_and_best_rate(self):
        query = self.query(priority="comfort")
        offers = self.provider.search(query)
        comfort = next(offer for offer in offers if offer.hotel_id == "B-comfort")
        for index in range(3):
            offers.append(comfort.model_copy(update={"offer_id": f"B-more-expensive-{index}",
                                                     "rate_id": f"more-expensive-{index}",
                                                     "total_rub": comfort.total_rub + 100 * (index + 1),
                                                     "price_breakdown": {}}))
        ranked = self.policy.rank(offers, query, limit=3)
        ids = [evaluation.offer.hotel_id for evaluation in ranked]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 3, "Different rates of one hotel must not fill the shortlist")
        self.assertEqual(ranked[0].offer.offer_id, comfort.offer_id)
        reordered = self.policy.rank(list(reversed(offers)), query, limit=3)
        self.assertEqual([item.offer.offer_id for item in ranked], [item.offer.offer_id for item in reordered])

    def test_unknown_properties_do_not_satisfy_hard_requirements(self):
        cases = [
            ({"children_ages": [6]}, "B-comfort", "children_allowed"),
            ({"accessible": True}, "B-comfort", "accessible"),
            ({"refundable": True}, "B-comfort", "refundable"),
            ({"required_amenities": ["pool"]}, "B-comfort", "amenities"),
            ({"quiet_required": True}, "D-quiet", "quiet"),
            ({"max_distance_km": 1}, "B-comfort", "distance_to_center_km"),
            ({"pets": [{"species": "dog", "weight_kg": 3}]}, "B-comfort", "pet_friendly"),
        ]
        for changes, hotel_id, field in cases:
            with self.subTest(field=field):
                query = self.query(**changes)
                offer = self.offer(query, hotel_id)
                self.assertTrue(self.policy.evaluate(offer, query).eligible)
                unknown = offer.model_copy(update={field: None})
                result = self.policy.evaluate(unknown, query)
                self.assertFalse(result.eligible, result)
                self.assertTrue(result.rejections)

    def test_nightly_budget_includes_all_rooms_and_mandatory_stay_fees(self):
        query = self.query(rooms=2, budget_per_night_rub=12_200)
        offer = self.offer(query, "A-budget")
        self.assertEqual(offer.total_rub, 36_600)
        self.assertEqual(offer.total_rub, sum(offer.price_breakdown.values()))
        self.assertTrue(self.policy.evaluate(offer, query).eligible)
        lower_limit = query.model_copy(update={"budget_per_night_rub": 12_199})
        self.assertFalse(self.policy.evaluate(offer, lower_limit).eligible)
        unknown_final_price = offer.model_copy(update={"mandatory_fees_included": False})
        self.assertFalse(self.policy.evaluate(unknown_final_price, query).eligible)

    def test_offer_for_other_guests_dates_or_unavailable_cannot_rank(self):
        query = self.query()
        offer = self.offer(query, "B-comfort")
        for change in ({"adults": 1}, {"destination": "Другой город"}, {"children_ages": [6]},
                       {"availability": "unknown"}, {"availability": "unavailable"}):
            with self.subTest(change=change):
                mismatched = offer.model_copy(update=change)
                self.assertEqual(self.policy.rank([mismatched], query), [])

    def test_provider_quotes_are_typed_and_recheck_returns_current_supplier_total(self):
        query = self.query(priority="price")
        offer = self.offer(query, "A-budget")
        before = deepcopy(offer.model_dump(mode="json"))
        self.provider.adjustments["A-budget"] = 1_200
        current = self.provider.recheck(offer.offer_id, query)
        self.assertIsInstance(current, HotelOffer)
        self.assertEqual(current.total_rub, offer.total_rub + 1_200)
        self.assertEqual(offer.model_dump(mode="json"), before)
        self.provider.unavailable.add("A-budget")
        self.assertIsNone(self.provider.recheck(offer.offer_id, query))
        with self.assertRaises(ValidationError):
            HotelOffer.model_validate({**offer.model_dump(), "total_rub": 1})


if __name__ == "__main__":
    unittest.main()
