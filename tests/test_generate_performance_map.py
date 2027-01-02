"""The performance setter map (#183): the checklist a vintage set fills.

`scripts/generate_performance_map.py` derives, statically, every scalar rating
field of every SDK class the three layers reach and who can set it. The map is
only worth having if it cannot fall behind the code, so:

* the committed map and document must equal a regeneration; and
* an envelope row's reachability follows the code: recording Kiva
  foundations or dropping the infiltration coefficients flips it, and a new
  recipe boundary needs a row;
* a rating set in a builder from a bare literal -- the way the heat-pump COPs
  arrived outside the profile after #209 -- must change the map, so it fails
  ``--check`` until someone records it.

Stdlib only: without the SDK the generator takes the per-class field lists
from the committed map and re-derives everything else.
"""

from __future__ import annotations

import importlib.util
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.support import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "generate_performance_map.py"
_SPEC = importlib.util.spec_from_file_location("generate_performance_map", SCRIPT)
gen = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gen)

GAS_COIL = "src/btap/modeling/hvac/components/ecm_air.py"
GAS_COIL_BUILD = ("        coil = openstudio.model.CoilHeatingGas(model, always_on)\n"
                  "        coil.setName('CoilHeatingGas')\n")


class TestTheMap(unittest.TestCase):
    def test_the_committed_map_and_document_are_current(self):
        self.assertEqual(gen.main(["--check"]), 0,
                         "run python3 scripts/generate_performance_map.py")


class TestALiteralRatingIsCaught(unittest.TestCase):
    def setUp(self):
        self._saved = (gen.ROOT, gen.SRC, gen.PROFILE)
        self._tmp = TemporaryDirectory()
        root = Path(self._tmp.name)
        shutil.copytree(REPO_ROOT / "src" / "btap", root / "src" / "btap",
                        ignore=shutil.ignore_patterns("__pycache__", "data"))
        gen.ROOT, gen.SRC = root, root / "src" / "btap"
        gen.PROFILE = gen.SRC / "modeling" / "hvac" / "performance.py"
        self.source = root / GAS_COIL

    def tearDown(self):
        gen.ROOT, gen.SRC, gen.PROFILE = self._saved
        self._tmp.cleanup()

    def _build(self):
        authored = gen.json.loads(gen.MAP.read_text(encoding="utf-8"))
        return gen.build(authored, authored["fields"])

    def test_the_unmodified_copy_reproduces_the_committed_map(self):
        data, problems = self._build()
        committed = gen.json.loads(gen.MAP.read_text(encoding="utf-8"))
        self.assertEqual(problems, [])
        self.assertEqual(data["ratings"], committed["ratings"])

    def test_a_literal_burner_efficiency_is_placed_on_the_gas_coil(self):
        text = self.source.read_text(encoding="utf-8")
        self.assertIn(GAS_COIL_BUILD, text)
        self.source.write_text(text.replace(
            GAS_COIL_BUILD,
            GAS_COIL_BUILD + "        coil.setGasBurnerEfficiency(0.78)\n"),
            encoding="utf-8")

        data, problems = self._build()

        self.assertEqual(problems, [])
        site = f"{GAS_COIL}::air_heating_eqpt::setGasBurnerEfficiency"
        self.assertEqual(data["derived_sites"][site]["classes"], ["CoilHeatingGas"])
        self.assertEqual(data["derived_sites"][site]["source"], ["literal"])
        self.assertEqual(data["derived_sites"][site]["layers"], ["builder"])
        self.assertIn(site, data["ratings"]["CoilHeatingGas.setGasBurnerEfficiency"]["builder"])

    def test_a_setter_on_an_unplaceable_receiver_is_a_problem(self):
        text = self.source.read_text(encoding="utf-8")
        self.source.write_text(
            text + "\n\ndef _stray(thing):\n    thing.setRatedCOP(3.2)\n",
            encoding="utf-8")

        _, problems = self._build()

        self.assertIn(f"unplaced call site (author its classes under \"sites\"): "
                      f"{GAS_COIL}::_stray::setRatedCOP", problems)


    def _envelope(self):
        data, problems = self._build()
        self.assertEqual(problems, [])
        return {row["id"]: row for row in data["envelope"]["rows"]}

    def test_recording_kiva_foundations_makes_the_row_reachable(self):
        self.assertFalse(self._envelope()["kiva_foundation"]["reachable"])
        path = gen.SRC / "stock" / "envelope.py"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("    'Outdoors',\n", "    'Outdoors',\n    'Foundation',\n", 1),
                        encoding="utf-8")

        self.assertTrue(self._envelope()["kiva_foundation"]["reachable"])

    def test_a_foundation_boundary_the_writer_stops_disclosing_is_named(self):
        row = self._envelope()["kiva_foundation"]
        self.assertIn("disclosed by the writer", row["why"])
        path = gen.SRC / "stock" / "envelope.py"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("    'Foundation',\n)", ")", 1), encoding="utf-8")

        row = self._envelope()["kiva_foundation"]
        self.assertFalse(row["reachable"])
        self.assertEqual("boundary Foundation is not recorded by the writer", row["why"])

    def test_dropping_the_coefficients_makes_the_row_unreachable(self):
        self.assertTrue(self._envelope()["infiltration_coefficients"]["reachable"])
        path = gen.SRC / "stock" / "reader.py"
        text = path.read_text(encoding="utf-8")
        old = "                               coefficients=coefficients, **{kwarg: value})"
        self.assertIn(old, text)
        path.write_text(text.replace(old, "                               **{kwarg: value})"),
                        encoding="utf-8")

        self.assertFalse(self._envelope()["infiltration_coefficients"]["reachable"])

    def test_a_new_recipe_boundary_needs_an_envelope_row(self):
        path = gen.SRC / "stock" / "envelope.py"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("    'Outdoors',\n", "    'Outdoors',\n    'OtherSideCoefficients',\n", 1),
                        encoding="utf-8")

        _, problems = self._build()

        self.assertIn("recipe boundary OtherSideCoefficients is covered by no envelope row",
                      problems)


if __name__ == "__main__":
    unittest.main()
