"""Offline hotel-ranking counterfactuals, with independent hand-labelled winners.

The five-hotel catalog is intentionally small enough to inspect. No language
model, current hotel availability, network or business-conversion claim is used.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, time, timedelta, timezone
import json
from math import ceil
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.hotels import HotelOffer, HotelQuery, HotelSelectionPolicy


DEFAULT_CASES = Path(__file__).with_suffix(".jsonl")


def load_fixture(path: Path = DEFAULT_CASES) -> tuple[dict, list[dict]]:
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    fixtures = [record for record in records if record.get("record_type") == "fixture"]
    if len(fixtures) != 1:
        raise ValueError("Exactly one manual fixture is required")
    pairs = [record for record in records if record.get("record_type") == "pair"]
    if not pairs:
        raise ValueError("At least one counterfactual pair is required")
    return fixtures[0], pairs


class FixtureHotelProvider:
    """A second HotelProvider implementation, without LocalCatalog dependencies."""

    def __init__(self, fixture: dict | None = None, *, reverse=False, add_dominated=False):
        self.fixture = deepcopy(fixture if fixture is not None else load_fixture()[0])
        self.hotels = list(self.fixture["hotels"])
        if add_dominated:
            self.hotels.append(deepcopy(self.fixture["dominated_hotel"]))
        if reverse:
            self.hotels.reverse()
        self.adjustments: dict[str, int] = {}
        self.unavailable: set[str] = set()
        self.search_calls: list[HotelQuery] = []
        self.recheck_calls: list[tuple[str, HotelQuery]] = []

    def search(self, query: HotelQuery) -> list[HotelOffer]:
        self.search_calls.append(query.model_copy(deep=True))
        if query.destination != self.fixture["destination"]:
            return []
        nights = (query.check_out - query.check_in).days
        guests = query.adults + len(query.children_ages)
        offers = []
        for hotel in self.hotels:
            if hotel["hotel_id"] in self.unavailable:
                continue
            rooms = query.rooms or max(ceil(guests / hotel["max_occupancy_per_room"]),
                                       ceil(query.adults / hotel["max_adults_per_room"]))
            rate = "flexible" if hotel["refundable"] else "nonrefundable"
            price = hotel["nightly_room_rub"] * nights * rooms + hotel["mandatory_fees_rub"]
            price += self.adjustments.get(hotel["hotel_id"], 0)
            metadata = {key: deepcopy(value) for key, value in hotel.items()
                        if key not in {"nightly_room_rub", "mandatory_fees_rub"}}
            offers.append(HotelOffer(
                **metadata, offer_id=hotel["hotel_id"] + "/standard/" + rate,
                room_id="standard", rate_id=rate, destination=query.destination,
                check_in=query.check_in, check_out=query.check_out,
                adults=query.adults, children_ages=list(query.children_ages), rooms=rooms,
                total_rub=price, nightly_room_rub=hotel["nightly_room_rub"],
                price_breakdown={"rooms": hotel["nightly_room_rub"] * nights * rooms,
                                 "mandatory_fees": hotel["mandatory_fees_rub"],
                                 "supplier_adjustment": self.adjustments.get(hotel["hotel_id"], 0)},
                meal="none", mandatory_fees_included=True, availability="available", provider="manual_fixture",
                free_cancellation_until=(datetime.combine(query.check_in - timedelta(days=1), time(0), timezone.utc)
                                         if hotel["refundable"] else None),
                cancellation_description="Fixture: free cancellation until the day before arrival" if hotel["refundable"] else "Fixture: nonrefundable",
                provenance={"kind": "synthetic", "source": "eval/hotels.jsonl",
                            "pricing": {"nightly_room_rub": hotel["nightly_room_rub"],
                                        "rooms": rooms, "nights": nights,
                                        "mandatory_fees_rub": hotel["mandatory_fees_rub"],
                                        "optional_extras_included": False}},
            ))
        return offers

    def recheck(self, offer_id: str, query: HotelQuery) -> HotelOffer | None:
        self.recheck_calls.append((offer_id, query.model_copy(deep=True)))
        return next((offer for offer in self.search(query) if offer.offer_id == offer_id), None)


def run_pair(fixture: dict, pair: dict) -> dict:
    started = perf_counter()
    variants = []
    for variant in pair["variants"]:
        try:
            query = HotelQuery.model_validate({**fixture["base_query"], **variant["changes"]})
            provider = FixtureHotelProvider(fixture, reverse=variant.get("reverse_catalog", False),
                                            add_dominated=variant.get("add_dominated", False))
            ranked = HotelSelectionPolicy().rank(provider.search(query), query, limit=6)
            ids = [evaluation.offer.hotel_id for evaluation in ranked]
            violations = sum(not evaluation.eligible for evaluation in ranked)
            violations += sum(evaluation.offer.hotel_id in variant.get("excluded_hotel_ids", []) for evaluation in ranked)
            chosen = ids[0] if ids else None
            variants.append({"expected_hotel_id": variant["expected_hotel_id"], "recommended_hotel_id": chosen,
                             "ranked_hotel_ids": ids, "constraint_violations": violations,
                             "passed": chosen == variant["expected_hotel_id"] and violations == 0})
        except Exception as exc:
            variants.append({"expected_hotel_id": variant["expected_hotel_id"], "recommended_hotel_id": None,
                             "constraint_violations": 0, "passed": False,
                             "error": f"{type(exc).__name__}: {exc}"})
    return {"id": pair["id"], "passed": all(variant["passed"] for variant in variants),
            "variants": variants, "duration_ms": round((perf_counter() - started) * 1000, 2)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        fixture, pairs = load_fixture(args.cases)
        results = [run_pair(fixture, pair) for pair in pairs]
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"scope": "hotel_ranking_counterfactuals", "error": str(exc)}, ensure_ascii=False))
        return 2
    variants = [variant for result in results for variant in result["variants"]]
    passed = sum(result["passed"] for result in results)
    report = {"scope": "hotel_ranking_counterfactuals", "mode": "offline", "api_calls": 0,
              "label_source": "manual independent property-based labels in eval/hotels.jsonl",
              "coverage_note": "Structured hotel matching only; no NLP evaluation, real conversion or revenue measurement.",
              "pairs": len(results), "passed": passed, "failed": len(results) - passed,
              "top1_label_accuracy": sum(variant["recommended_hotel_id"] == variant["expected_hotel_id"] for variant in variants) / len(variants),
              "constraint_violations": sum(variant["constraint_violations"] for variant in variants),
              "results": results}
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
