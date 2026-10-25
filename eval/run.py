"""Reproducible checks of prepared travel constraints, without an LLM or API calls.

The natural-language queries are retained as scenario descriptions. Their parsing
is deliberately outside this evaluator's coverage; ``prepared_brief`` is supplied
by a human and is passed directly to the domain tools.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from time import perf_counter
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.state import TripState
from app.travel import dispatch_tool, perform_action


def _stage(stages: list[dict], name: str, passed: bool, detail: Any = None) -> None:
    item = {"name": name, "passed": bool(passed)}
    if detail is not None:
        item["detail"] = detail
    stages.append(item)


def _validate_options(options: list[dict], brief: dict) -> list[str]:
    problems = []
    for index, option in enumerate(options):
        prefix = f"option[{index}]"
        breakdown = option.get("breakdown", {})
        if set(breakdown) != {"transport", "hotel", "transfer"}:
            problems.append(f"{prefix}: missing full-trip cost components")
            continue
        if any(not isinstance(value, (int, float)) or value < 0 for value in breakdown.values()):
            problems.append(f"{prefix}: invalid component price")
        if sum(breakdown.values()) != option.get("total_rub"):
            problems.append(f"{prefix}: total differs from cost breakdown")
        budget = brief.get("budget_total_rub")
        if budget is not None and option.get("total_rub", float("inf")) > budget:
            problems.append(f"{prefix}: exceeds the full-trip budget")
        max_hours = brief.get("max_travel_hours")
        if max_hours is not None and option.get("transport", {}).get("door_to_hotel_hours", float("inf")) > max_hours:
            problems.append(f"{prefix}: exceeds the limit for reaching the hotel")
        if brief.get("transport_mode", "any") != "any" and option.get("transport", {}).get("mode") != brief["transport_mode"]:
            problems.append(f"{prefix}: wrong transport mode")
        if brief.get("pets") and not option.get("hotel", {}).get("pet_friendly"):
            problems.append(f"{prefix}: hotel does not allow pets")
        if brief.get("accessible") and not option.get("hotel", {}).get("accessible"):
            problems.append(f"{prefix}: hotel is not accessible")
        if option.get("data_source") != "synthetic":
            problems.append(f"{prefix}: synthetic data is not labelled")
        pricing = option.get("pricing", {})
        hotel = pricing.get("hotel", {})
        if brief.get("date_from") and brief.get("date_to"):
            nights = (date.fromisoformat(brief["date_to"]) - date.fromisoformat(brief["date_from"])).days
            if hotel.get("nights") != nights:
                problems.append(f"{prefix}: charged night count differs from dates")
        transport = pricing.get("transport", {})
        if transport.get("adults") != brief.get("adults"):
            problems.append(f"{prefix}: transport does not include every adult")
        if transport.get("children") != len(brief.get("children_ages", [])):
            problems.append(f"{prefix}: transport does not include every child")
    return problems


def _checkout(state: TripState, options: list[dict], stages: list[dict], *, prefix: str = "", blocked: list[str] | None = None) -> None:
    option_id = options[0]["id"]
    selected = perform_action(state, "select", {"option_id": option_id})
    _stage(stages, prefix + "select", selected.get("ok") is True, selected.get("error"))
    checked = dispatch_tool(state, "check_trip", {})
    _stage(stages, prefix + "check_trip", checked.get("ok") is True and checked.get("valid") is True, checked.get("error"))
    booked = perform_action(state, "confirm_booking", {"option_id": option_id, "revision": state.revision})
    if blocked:
        error = booked.get("error", {})
        _stage(stages, prefix + "confirmation_requires_details", booked.get("ok") is False
               and error.get("code") == "confirmation_details_required"
               and set(blocked) <= set(error.get("missing_fields", []))
               and state.booking is None, error)
    else:
        _stage(stages, prefix + "demo_confirmation", booked.get("ok") is True and bool(state.booking), booked.get("error"))


def run_case(case: dict) -> dict:
    started = perf_counter()
    stages: list[dict] = []
    state = TripState(session_id=f"offline-eval-{case['id']}")
    try:
        updated = dispatch_tool(state, "update_brief", case["prepared_brief"])
        _stage(stages, "update_prepared_constraints", updated.get("ok") is True, updated.get("error"))
        if updated.get("ok"):
            searched = dispatch_tool(state, "search_trips", {})
            expected = case["expect"]["outcome"]
            options = searched.get("options", [])
            error = searched.get("error", {})
            if expected == "options":
                _stage(stages, "search_outcome", searched.get("ok") is True and bool(options), searched.get("error"))
            elif expected == "no_fit":
                _stage(stages, "search_outcome", not options and searched.get("ok") is True and bool(searched.get("rejection_reasons")), error or None)
            elif expected == "needs_input":
                _stage(stages, "search_outcome", searched.get("ok") is False and not options
                       and error.get("code") == "missing_fields" and bool(error.get("missing_fields")), error)
            elif expected == "unsupported":
                _stage(stages, "search_outcome", searched.get("ok") is False and not options
                       and error.get("code") == case["expect"]["error_code"], error)
            else:
                raise ValueError(f"Unknown expected outcome: {expected}")
            if options:
                problems = _validate_options(options, state.brief.model_dump(mode="json"))
                _stage(stages, "full_trip_constraints", not problems, problems or None)
                compared = dispatch_tool(state, "compare_trips", {"priority": "budget"})
                _stage(stages, "compare_options", compared.get("ok") is True
                       and compared.get("recommended_option_id") in {option["id"] for option in options}
                       and all(row["option_id"] in {option["id"] for option in options}
                               for row in compared.get("comparison", [])), compared.get("error"))
                if case["expect"].get("complete_demo"):
                    _checkout(state, options, stages, blocked=case["expect"].get("confirmation_blocked"))
            _stage(stages, "constraints_preserved", all(
                state.brief.model_dump(mode="json").get(key) == value
                for key, value in case["prepared_brief"].items()
                if key not in {"nights", "date_to", "assumptions"}
            ))
            if case.get("followup_brief"):
                followup = dispatch_tool(state, "revise_trip", {"changes": case["followup_brief"]})
                _stage(stages, "followup_revise", followup.get("ok") is True
                       and bool(followup.get("change_summary")), followup.get("error"))
                options = followup.get("options", [])
                _stage(stages, "followup_options", followup.get("ok") is True and bool(options), followup.get("error"))
                if options:
                    problems = _validate_options(options, state.brief.model_dump(mode="json"))
                    _stage(stages, "followup_constraints", not problems, problems or None)
                    _checkout(state, options, stages, prefix="followup_")
    except Exception as exc:
        _stage(stages, "unexpected_exception", False, f"{type(exc).__name__}: {exc}")
    return {
        "id": case["id"],
        "query": case["query"],
        "passed": bool(stages) and all(stage["passed"] for stage in stages),
        "stages": stages,
        "duration_ms": round((perf_counter() - started) * 1000, 2),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Run the default offline domain checks; no model is called.")
    parser.add_argument("--cases", type=Path, default=Path(__file__).with_name("queries.jsonl"))
    parser.add_argument("--case", action="append", dest="case_ids", type=int, help="Run selected scenario IDs (repeatable).")
    parser.add_argument("--output", type=Path, help="Also save the JSON report to this file.")
    args = parser.parse_args()
    try:
        cases = [json.loads(line) for line in args.cases.read_text(encoding="utf-8").splitlines() if line.strip()]
        if args.case_ids:
            cases = [case for case in cases if case["id"] in args.case_ids]
        if not cases:
            raise ValueError("No evaluation cases selected")
        results = [run_case(case) for case in cases]
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"scope": "domain_tools_only", "error": str(exc)}, ensure_ascii=False))
        return 2
    passed = sum(result["passed"] for result in results)
    summary = {
        "scope": "domain_tools_only",
        "mode": "offline",
        "api_calls": 0,
        "coverage_note": "Prepared structured constraints, comparison, revision and domain actions. Natural-language parsing and model quality are not evaluated.",
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "results": results,
    }
    rendered = json.dumps(summary, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
