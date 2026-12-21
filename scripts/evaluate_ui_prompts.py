#!/usr/bin/env python3
"""Run the provider-agnostic 50-prompt UI-spec evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable

from btap.ui.catalog import get_object_type
from btap.ui.server import LLMInvalidResponse, LLMUnavailable, compose_ui
from btap.ui.spec import UISpecError, validate_ui_spec

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "tests" / "ui" / "data" / "evaluation_prompts.json"


def load_cases() -> list[dict]:
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or len(cases) != 50:
        raise ValueError("The evaluation corpus must contain exactly 50 cases")
    ids = set()
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str):
            raise ValueError("Every evaluation case must have a text id")
        if case["id"] in ids:
            raise ValueError(f"Duplicate evaluation case id: {case['id']}")
        ids.add(case["id"])
        if not isinstance(case.get("prompt"), str) or not case["prompt"].strip():
            raise ValueError(f"{case['id']} needs a non-empty prompt")
        expected = case.get("expected")
        if not isinstance(expected, list) or not expected:
            raise ValueError(f"{case['id']} needs at least one expected section")
        for section in expected:
            schema = get_object_type(section["object_type"])
            editable = {field["name"] for field in schema["fields"] if field.get("editable", True)}
            if not isinstance(section.get("fields"), list) or not section["fields"]:
                raise ValueError(f"{case['id']} needs expected editable fields")
            unknown = set(section["fields"]) - editable
            if unknown:
                raise ValueError(
                    f"{case['id']} names unknown or read-only fields: {', '.join(sorted(unknown))}"
                )
    return cases


def expected_spec(case: dict) -> dict:
    sections = []
    for expected in case["expected"]:
        schema = get_object_type(expected["object_type"])
        field_ids = {field["name"]: field["id"] for field in schema["fields"]}
        sections.append({
            "title": schema["label"],
            "object_type": expected["object_type"],
            "fields": [field_ids[name] for name in expected["fields"]],
        })
    return {"version": 1, "title": case["id"], "sections": sections}


def score_spec(case: dict, spec: dict) -> dict:
    spec = validate_ui_spec(spec)
    expected_fields = {
        (section["object_type"], field_id)
        for section in case["expected"]
        for field_id in (
            {field["name"]: field["id"] for field in get_object_type(section["object_type"])["fields"]}[name]
            for name in section["fields"]
        )
    }
    actual_fields = {
        (section["object_type"], field_id)
        for section in spec["sections"]
        for field_id in section["fields"]
    }
    expected_types = {section["object_type"] for section in case["expected"]}
    actual_types = {section["object_type"] for section in spec["sections"]}
    return {
        "field_hits": len(expected_fields & actual_fields),
        "expected_fields": len(expected_fields),
        "actual_fields": len(actual_fields),
        "type_hits": len(expected_types & actual_types),
        "expected_types": len(expected_types),
        "actual_types": len(actual_types),
    }


def evaluate(
    cases: list[dict] | None = None,
    *,
    composer: Callable[[str], dict] = compose_ui,
) -> dict:
    cases = load_cases() if cases is None else cases
    totals = {
        "field_hits": 0,
        "expected_fields": 0,
        "actual_fields": 0,
        "type_hits": 0,
        "expected_types": 0,
        "actual_types": 0,
    }
    case_results = []
    invalid = 0
    for case in cases:
        try:
            score = score_spec(case, composer(case["prompt"]))
            result = {"id": case["id"]}
        except (UISpecError, LLMInvalidResponse) as exc:
            # An invalid or unparseable spec renders nothing: a total miss.
            invalid += 1
            expected = expected_spec(case)["sections"]
            score = {
                "field_hits": 0,
                "expected_fields": sum(len(section["fields"]) for section in expected),
                "actual_fields": 0,
                "type_hits": 0,
                "expected_types": len({section["object_type"] for section in expected}),
                "actual_types": 0,
            }
            result = {"id": case["id"], "error": str(exc)}
        for key in totals:
            totals[key] += score[key]
        result["field_recall"] = score["field_hits"] / score["expected_fields"]
        case_results.append(result)
    return {
        "cases": len(cases),
        "invalid_specs": invalid,
        "field_precision": totals["field_hits"] / max(1, totals["actual_fields"]),
        "field_recall": totals["field_hits"] / max(1, totals["expected_fields"]),
        "object_type_precision": totals["type_hits"] / max(1, totals["actual_types"]),
        "object_type_recall": totals["type_hits"] / max(1, totals["expected_types"]),
        "full_field_recall_cases": sum(item["field_recall"] == 1 for item in case_results),
        "case_results": case_results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=50, help="evaluate the first N cases (1-50)")
    parser.add_argument(
        "--minimum-field-recall",
        type=float,
        default=0.8,
        help="fail if aggregate expected-field recall is below this value",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="check the 50-case corpus against the local catalog without calling an LLM",
    )
    args = parser.parse_args(argv)
    try:
        cases = load_cases()
        if not 1 <= args.limit <= len(cases):
            parser.error("--limit must be between 1 and 50")
        if not 0 <= args.minimum_field_recall <= 1:
            parser.error("--minimum-field-recall must be between 0 and 1")
        if args.validate_only:
            print(f"Validated {len(cases)} UI evaluation prompts against the catalog.")
            return 0
        result = evaluate(cases[:args.limit])
    except LLMUnavailable as exc:
        print(f"UI evaluation cannot call the configured provider: {exc}", file=sys.stderr)
        return 2
    except (KeyError, TypeError, ValueError) as exc:
        print(f"UI evaluation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return int(result["field_recall"] < args.minimum_field_recall)


if __name__ == "__main__":
    raise SystemExit(main())
