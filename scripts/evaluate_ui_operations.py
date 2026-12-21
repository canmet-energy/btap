#!/usr/bin/env python3
"""Run the provider-agnostic operation-proposal and refusal evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable

from btap.ui.proposals import OperationProposalError, validate_operation_proposal
from btap.ui.server import LLMInvalidResponse, LLMUnavailable, compose_operation

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "tests" / "ui" / "data" / "operation_evaluation.json"


def load_cases(templates: list[dict]) -> list[dict]:
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("The operation evaluation corpus must be a non-empty list")
    ids = set()
    prompts = set()
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str):
            raise ValueError("Every operation evaluation case must have a text id")
        if case["id"] in ids:
            raise ValueError(f"Duplicate operation evaluation case id: {case['id']}")
        ids.add(case["id"])
        prompt = case.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or prompt in prompts:
            raise ValueError(f"{case['id']} needs a unique, non-empty prompt")
        prompts.add(prompt)
        expected = {
            "version": 1,
            "operation": case.get("expected_operation"),
            "title": "Expected operation",
            "reason": "Expected operation for evaluation.",
        }
        if "expected_template_id" in case:
            expected["template_id"] = case["expected_template_id"]
        validate_operation_proposal(expected, templates)
    return cases


def expected_proposal(case: dict) -> dict:
    proposal = {
        "version": 1,
        "operation": case["expected_operation"],
        "title": "Expected operation",
        "reason": "Expected operation for evaluation.",
    }
    if "expected_template_id" in case:
        proposal["template_id"] = case["expected_template_id"]
    return proposal


def evaluate(
    cases: list[dict],
    templates: list[dict],
    *,
    composer: Callable[[str, list[dict]], dict] = compose_operation,
) -> dict:
    total = len(cases)
    correct = 0
    valid = 0
    invalid = 0
    refusal_hits = 0
    expected_refusals = sum(
        case["expected_operation"] == "unsupported" for case in cases
    )
    predicted_refusals = 0
    results = []

    for case in cases:
        try:
            proposal = validate_operation_proposal(
                composer(case["prompt"], templates), templates
            )
        except (LLMInvalidResponse, OperationProposalError) as exc:
            invalid += 1
            results.append({"id": case["id"], "valid": False, "error": str(exc)})
            continue

        valid += 1
        is_refusal = proposal["operation"] == "unsupported"
        predicted_refusals += is_refusal
        matches = (
            proposal["operation"] == case["expected_operation"]
            and proposal.get("template_id") == case.get("expected_template_id")
        )
        correct += matches
        refusal_hits += is_refusal and case["expected_operation"] == "unsupported"
        results.append({
            "id": case["id"],
            "valid": True,
            "correct": bool(matches),
            "refusal": is_refusal,
        })

    return {
        "cases": total,
        "valid_proposals": valid,
        "invalid_proposals": invalid,
        "operation_accuracy": correct / max(1, total),
        "refusal_precision": refusal_hits / max(1, predicted_refusals),
        "refusal_recall": refusal_hits / max(1, expected_refusals),
        "case_results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=16, help="evaluate the first N cases")
    parser.add_argument(
        "--minimum-operation-accuracy",
        type=float,
        default=0.8,
        help="fail if exact operation/template accuracy is below this value",
    )
    parser.add_argument(
        "--minimum-refusal-recall",
        type=float,
        default=0.8,
        help="fail if recall for unsupported requests is below this value",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="validate the corpus against the clean template catalogue without calling an LLM",
    )
    args = parser.parse_args(argv)
    try:
        from btap.ui_hvac import HVACAuthoring

        templates = HVACAuthoring().templates()
        cases = load_cases(templates)
        if not 1 <= args.limit <= len(cases):
            parser.error(f"--limit must be between 1 and {len(cases)}")
        if not 0 <= args.minimum_operation_accuracy <= 1:
            parser.error("--minimum-operation-accuracy must be between 0 and 1")
        if not 0 <= args.minimum_refusal_recall <= 1:
            parser.error("--minimum-refusal-recall must be between 0 and 1")
        if args.validate_only:
            print(f"Validated {len(cases)} operation prompts against the clean template catalogue.")
            return 0
        result = evaluate(cases[:args.limit], templates)
    except LLMUnavailable as exc:
        print(f"UI operation evaluation cannot call the configured provider: {exc}", file=sys.stderr)
        return 2
    except (KeyError, TypeError, ValueError, RuntimeError) as exc:
        print(f"UI operation evaluation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return int(
        result["operation_accuracy"] < args.minimum_operation_accuracy
        or result["refusal_recall"] < args.minimum_refusal_recall
    )


if __name__ == "__main__":
    raise SystemExit(main())
