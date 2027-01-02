"""The worked vintage set reaches the model it is applied to (#183).

Applies `docs/reference/vintage_sets/medium_office_1970s_toronto.json` to the
archetype `scripts/run_vintage_set_example.py` simulates, and reads the
values back through the recipe WRITER, so a value that is accepted but lands
nowhere fails here rather than in a silent annual run.
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

from tests.support import needs_sdk

ROOT = Path(__file__).resolve().parents[2]
SET = ROOT / "docs" / "reference" / "vintage_sets" / "medium_office_1970s_toronto.json"
_spec = importlib.util.spec_from_file_location(
    "run_vintage_set_example", ROOT / "scripts" / "run_vintage_set_example.py")
example = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(example)


@needs_sdk
class TestTheWorkedSetIsApplied(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from btap import stock

        cls.recipe = json.loads(SET.read_text(encoding="utf-8"))
        model = example.build_target()
        cls.account = example.apply_set(model, cls.recipe)
        cls.after = stock.write_recipe(model, building_type="Office")

    def test_nothing_is_refused(self):
        self.assertEqual([], self.account["refused"])

    def test_the_envelope_the_archetype_has_is_the_sets(self):
        opaque = self.after["envelope"]["opaque"]
        for key in ("Wall:Outdoors", "RoofCeiling:Outdoors", "Floor:Ground"):
            self.assertAlmostEqual(self.recipe["envelope"]["opaque"][key]["u_si"],
                                   opaque[key]["u_si"], places=3, msg=key)
        (window,) = self.after["envelope"]["fenestration"].values()
        wanted = self.recipe["envelope"]["fenestration"]["FixedWindow:Outdoors"]
        self.assertAlmostEqual(wanted["u_si"], window["u_si"], places=3)
        self.assertAlmostEqual(wanted["shgc"], window["shgc"], places=3)

    def test_the_equipment_ratings_reach_the_systems(self):
        equipment = self.after["equipment"]
        for section, field in (("fans", "fan_total_eff"),
                               ("heating", "gas_coil_burner_eff"),
                               ("cooling", "dx_single_speed_cop")):
            self.assertAlmostEqual(self.recipe["equipment"][section][field]["value"],
                                   equipment[section][field]["value"], places=3,
                                   msg=f"{section}.{field}")

    def test_infiltration_and_its_coefficients_reach_the_space_type(self):
        (name,) = self.recipe["spec"]["space_types"]
        wanted = self.recipe["loads"]["by_space_type"][name]["infiltration"]
        got = self.after["loads"]["by_space_type"][name]["infiltration"]
        for field, record in wanted.items():
            self.assertAlmostEqual(record["value"], got[field]["value"], places=6, msg=field)

    def test_equipment_the_archetype_lacks_is_skipped_not_invented(self):
        skipped = " ".join(self.account["skipped"])
        self.assertIn("no target boilers", skipped)
        self.assertIn("chiller COP: no target chillers", skipped)


if __name__ == "__main__":
    unittest.main()
