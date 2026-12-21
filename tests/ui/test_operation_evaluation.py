from __future__ import annotations

import unittest

from scripts.evaluate_ui_operations import evaluate, expected_proposal, load_cases


class TestOperationEvaluation(unittest.TestCase):
    templates = [{
        "id": "psz-gas-perzone",
        "name": "Packaged single-zone gas",
        "family": "psz",
        "scope": "per_zone",
    }]

    def test_corpus_covers_supported_operations_and_refusals(self):
        cases = load_cases(self.templates)
        operations = {case["expected_operation"] for case in cases}
        self.assertEqual(
            operations,
            {
                "build_hvac_template",
                "connect_plant_component",
                "edit_air_zone",
                "edit_air_supply",
                "disconnect_plant_component",
                "delete_hvac_component",
                "set_zone_priority",
                "unsupported",
            },
        )
        self.assertGreaterEqual(
            sum(case["expected_operation"] == "unsupported" for case in cases), 5
        )

    def test_offline_expected_proposals_score_perfectly(self):
        cases = load_cases(self.templates)
        proposals = {case["prompt"]: expected_proposal(case) for case in cases}
        result = evaluate(
            cases,
            self.templates,
            composer=lambda prompt, _templates: proposals[prompt],
        )
        self.assertEqual(result["operation_accuracy"], 1)
        self.assertEqual(result["refusal_precision"], 1)
        self.assertEqual(result["refusal_recall"], 1)
        self.assertEqual(result["invalid_proposals"], 0)

    def test_invalid_proposal_counts_as_incorrect_not_as_a_refusal(self):
        cases = load_cases(self.templates)[:2]
        result = evaluate(
            cases,
            self.templates,
            composer=lambda _prompt, _templates: {
                "version": 1,
                "operation": "build_hvac_template",
                "title": "Build",
                "reason": "Requested",
                "template_id": "not-approved",
            },
        )
        self.assertEqual(result["invalid_proposals"], 2)
        self.assertEqual(result["operation_accuracy"], 0)
        self.assertEqual(result["refusal_precision"], 0)
        self.assertEqual(result["refusal_recall"], 0)


if __name__ == "__main__":
    unittest.main()
