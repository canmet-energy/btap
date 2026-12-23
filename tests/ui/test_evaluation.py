from __future__ import annotations

import unittest

from btap.ui.catalog import get_catalog
from scripts.evaluate_ui_prompts import evaluate, expected_spec, load_cases


class TestPromptEvaluation(unittest.TestCase):
    def test_corpus_has_50_valid_prompt_cases(self):
        cases = load_cases()
        self.assertEqual(len(cases), 50)
        covered_types = {
            section["object_type"]
            for case in cases
            for section in case["expected"]
        }
        # The corpus covers the established workflow types; the rest of the
        # SDK reaches a composer prompt only through a search of the request.
        self.assertEqual(covered_types, {
            name for name, item in get_catalog()["objects"].items() if item["core"]
        })

    def test_evaluator_scores_expected_specs_without_provider_calls(self):
        cases = load_cases()
        expected_by_prompt = {
            case["prompt"]: expected_spec(case)
            for case in cases
        }
        result = evaluate(cases, composer=expected_by_prompt.__getitem__)
        self.assertEqual(result["field_precision"], 1)
        self.assertEqual(result["field_recall"], 1)
        self.assertEqual(result["object_type_precision"], 1)
        self.assertEqual(result["object_type_recall"], 1)
        self.assertEqual(result["full_field_recall_cases"], 50)

    def test_invalid_spec_scores_zero_without_aborting_the_run(self):
        cases = load_cases()[:2]
        specs = {
            cases[0]["prompt"]: {"version": 1, "title": "Bad", "sections": []},
            cases[1]["prompt"]: expected_spec(cases[1]),
        }
        result = evaluate(cases, composer=specs.__getitem__)
        self.assertEqual(result["invalid_specs"], 1)
        self.assertEqual(result["case_results"][0]["field_recall"], 0)
        self.assertIn("error", result["case_results"][0])
        self.assertEqual(result["case_results"][1]["field_recall"], 1)


if __name__ == "__main__":
    unittest.main()
