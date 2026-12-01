"""The plant-pair sizing sweep's committed evidence (#269).

`scripts/simulate_plant_pairs.py` sizes every SUPPORTED, non-row topology x
plant pair of `plant_pair_selection.json` on the remote service and seals
`plant_pair_sizing_status.json`. This test reads that verdict with the
standard library only, so it runs in every lane, and it asks two things:

- does the verdict describe EXACTLY the pairs the selection fixture now
  supports — no pair missing, no pair left over from a set that moved;
- was it produced from THESE inputs — the catalogue, the plant templates,
  the selection fixture, the five-zone model and the weather, by digest.

Only the first FAILS. A digest mismatch is a WARNING (phylroy, 2026-11-29):
re-sealing needs a remote sweep with HBIX credentials, and a catalogue edit
must not turn every lane red until someone runs one.

It does not assert that every pair is `ok`. The sweep's first job is to
report which pairs are not; what a non-ok pair becomes (refused, fixed, or a
new compatibility requirement) is decided after the results are read.
"""

import hashlib
import importlib.util
import json
import sys
import unittest
import warnings

from tests.support import FIXTURES, REPO_ROOT

STATUS = FIXTURES / "plant_pair_sizing_status.json"
SELECTION = FIXTURES / "plant_pair_selection.json"
SCRIPT = REPO_ROOT / "scripts" / "simulate_plant_pairs.py"

REMEDY = (
    "Re-run the sweep from a CLEAN tree and commit its output:\n"
    "    python3 scripts/simulate_plant_pairs.py --env-file .env --fresh\n"
    "(remote; the 2,177-pair run of 2026-12-01 spent 76 min on HBIX, most of it serial "
    "transfers that #306 now runs 16 at a time; needs HBIX_API_KEY and HBIX_SIM_ENDPOINT, "
    "e.g. from .env). Never hand-edit the verdict.")


# Defined in the package so pytest-xdist's controller can rebuild it (#279).
from btap.modeling.hvac.sizing_verified import StaleVerdictWarning  # noqa: E402


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "plant_pair_sweep_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["plant_pair_sweep_under_test"] = module
    spec.loader.exec_module(module)
    return module


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestPlantPairSizingStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = _load_script()
        cls.verdict = json.loads(STATUS.read_text(encoding="utf-8"))
        cls.produced_by = cls.verdict["produced_by"]
        cls.rows = cls.verdict["pairs"]
        cls.selection = json.loads(SELECTION.read_text(encoding="utf-8"))

    def test_the_verdict_declares_its_SCHEMA_VERSION(self):
        self.assertEqual(self.script.SCHEMA_VERSION,
                         self.produced_by.get("schema_version"))

    def test_the_verdict_covers_EXACTLY_the_supported_non_row_pairs(self):
        wanted = set(self.selection["supported"]) - set(self.selection["mapped"])
        have = [r["id"] for r in self.rows]
        self.assertEqual(len(have), len(set(have)), "duplicate pair verdicts")
        missing = sorted(wanted - set(have))
        stale = sorted(set(have) - wanted)
        self.assertFalse(
            missing or stale,
            f"the supported non-row pair set moved: {len(missing)} pair(s) "
            f"have no verdict (e.g. {missing[:3]}) and {len(stale)} verdict(s) "
            f"name a pair no longer supported (e.g. {stale[:3]}).\n" + REMEDY)

    def test_withheld_pairs_are_COUNTED_not_silently_absent(self):
        self.assertEqual(len(self.selection["withheld"]),
                         self.produced_by.get("withheld_skipped"),
                         "the withheld count moved.\n" + REMEDY)
        for row in self.rows:
            self.assertNotIn(row["id"], self.selection["withheld"])

    def test_a_STALE_verdict_WARNS_rather_than_fails(self):
        sweep = self.script.SWEEP
        inputs = {
            "catalogue_sha256": sweep.CATALOGUE,
            "plants_sha256": sweep.PLANTS,
            "selection_sha256": SELECTION,
            "fixture_sha256": sweep.FIXTURE,
            "epw_sha256": sweep.EPW,
            "ddy_sha256": sweep.DDY,
        }
        moved = [f"{field} ({path.name})" for field, path in inputs.items()
                 if self.produced_by.get(field) != _sha256(path)]
        # The SOURCES that decide a build (#273 review): a builder edit moves
        # what every pair builds without moving any data file above.
        if self.produced_by.get("sources_sha256") != self.script.sources_digest():
            moved.append("sources_sha256 (the build's source trees: "
                         + ", ".join(self.script.SOURCE_TREES) + ", ...)")
        # A STALE verdict WARNS, it does not fail (phylroy, 2026-11-29): a
        # catalogue or plant-template edit must not turn every lane red until
        # someone with HBIX credentials re-runs a remote sweep. What FAILS is
        # coverage — a pair with no verdict at all — which the test above owns.
        if moved:
            warnings.warn(StaleVerdictWarning(
                "plant_pair_sizing_status.json is STALE: sealed against "
                "different inputs (" + ", ".join(moved) + "). Its verdicts "
                "describe the old inputs, not these.\n" + REMEDY), stacklevel=2)
        self.assertTrue(all(isinstance(self.produced_by.get(f), str)
                            and len(self.produced_by[f]) == 64
                            for f in (*inputs, "sources_sha256", "runtime_basis_sha256")),
                        "every input digest must be recorded")

    def test_it_was_sealed_from_a_CLEAN_tree_by_the_remote_sizing_sweep(self):
        self.assertIs(self.produced_by.get("source_dirty"), False)
        self.assertRegex(self.produced_by.get("source_revision", ""),
                         r"^[0-9a-f]{40}$")
        self.assertEqual(self.script.MODE, self.produced_by.get("mode"))
        self.assertIn("hbix", self.produced_by.get("backend", ""))

    def test_every_row_carries_RUN_EVIDENCE_of_the_right_type(self):
        for row in self.rows:
            with self.subTest(pair=row["id"]):
                status = row.get("status")
                self.assertIn(status, self.script.STATUSES)
                substitution = row["substitution"]
                self.assertEqual(
                    row["id"], row["base"] + "|" + "+".join(
                        f"{loop}={pid}" for loop, pid in sorted(substitution.items())))
                if status != "ok":
                    self.assertTrue(row.get("detail"), "a failure says why")
                if status not in self.script.ENERGYPLUS_STATUSES:
                    continue
                for field in ("severe", "fatal"):
                    self.assertIs(type(row.get(field)), int)
                    self.assertGreaterEqual(row[field], 0)
                self.assertIsInstance(row.get("completed"), bool)
                if status == "ok":
                    self.assertEqual((row["severe"], row["fatal"], row["completed"]),
                                     (0, 0, True))


if __name__ == "__main__":
    unittest.main()
