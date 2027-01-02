"""The worked vintage sets under docs/reference/vintage_sets (#183).

Stdlib only: the sets are rebuilt from their own recorded ComStock query and
the committed legacy tables, so the check is offline.
"""

from __future__ import annotations

import ast
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "author_vintage_set", ROOT / "scripts" / "author_vintage_set.py")
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


class TestWorkedVintageSets(unittest.TestCase):

    def test_the_committed_sets_are_current(self):
        self.assertTrue(sorted(gen.SETS.glob("*.json")), "no worked set committed")
        self.assertEqual(0, gen.main(["--check"]),
                         "a set is stale: run python3 scripts/author_vintage_set.py")

    def test_the_schema_is_the_writers(self):
        tree = ast.parse((ROOT / "src/btap/stock/writer.py").read_text(encoding="utf-8"))
        (schema,) = [n.value.value for n in tree.body if isinstance(n, ast.Assign)
                     and getattr(n.targets[0], "id", None) == "SCHEMA"]
        self.assertEqual(schema, gen.SCHEMA)

    def test_the_hdd_bin_is_the_legacy_gems_strict_below(self):
        table = {"3000": 1.0, "4000": 2.0, "9999": 3.0}
        self.assertEqual(("4000", 2.0), gen.hdd_bin(table, 3999))
        self.assertEqual(("9999", 3.0), gen.hdd_bin(table, 4000))

    def test_the_shgc_formula_is_parsed_not_evaluated(self):
        formula = "( hdd < 5000) ? 0.39 : ( hdd < 7000) ? 0.49 : 0.41"
        self.assertEqual(0.39, gen.legacy_shgc(formula, 4999))
        self.assertEqual(0.49, gen.legacy_shgc(formula, 5000))
        self.assertEqual(0.41, gen.legacy_shgc(formula, 7000))
        with self.assertRaises(ValueError):
            gen.legacy_shgc("__import__('os')", 1)


if __name__ == "__main__":
    unittest.main()
