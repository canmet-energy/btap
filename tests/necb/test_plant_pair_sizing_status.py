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
CATALOGUE_INVENTORY = FIXTURES / "catalogue_inventory.json"
SCRIPT = REPO_ROOT / "scripts" / "simulate_plant_pairs.py"
RESTAMP = REPO_ROOT / "scripts" / "restamp_runtime_basis.py"

REMEDY = (
    "Re-run the sweep from a CLEAN tree and commit its output:\n"
    "    python3 scripts/simulate_plant_pairs.py --env-file .env --fresh\n"
    "(remote; the 2,177-pair run of 2026-12-01 spent 76 min on HBIX, most of it serial "
    "transfers that #306 now runs 16 at a time; needs HBIX_API_KEY and HBIX_SIM_ENDPOINT, "
    "e.g. from .env), then record its builds with\n"
    "    PYTHONPATH=src python3 scripts/restamp_runtime_basis.py --record\n"
    "Never hand-edit the verdict.")

CATALOGUE_COUNT = len(
    json.loads(CATALOGUE_INVENTORY.read_text(encoding="utf-8"))["systems"])


# Defined in the package so pytest-xdist's controller can rebuild it (#279).
from btap.modeling.hvac.sizing_verified import StaleVerdictWarning  # noqa: E402


def _load_script(path=SCRIPT, name="plant_pair_sweep_under_test"):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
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
        from btap.modeling.hvac import sizing_verified

        sweep = self.script.SWEEP
        inputs = {
            "catalogue_sha256": sweep.CATALOGUE,
            "plants_sha256": sweep.PLANTS,
            "selection_sha256": SELECTION,
            "fixture_sha256": sweep.FIXTURE,
            "epw_sha256": sweep.EPW,
            "ddy_sha256": sweep.DDY,
        }
        moved = []
        for field, path in inputs.items():
            digest = (sizing_verified.catalogue_digest(path)
                      if field == "catalogue_sha256" else _sha256(path))
            if self.produced_by.get(field) != digest:
                moved.append(f"{field} ({path.name})")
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


class TestTheRecordedBuildDigests(unittest.TestCase):
    """#205: a runtime-basis restamp is proved against build digests recorded
    for the sealed verdict (`scripts/restamp_runtime_basis.py`), not against
    another branch's tree. They must describe THIS verdict, and the proof's
    decisions must refuse what a restamp cannot carry."""

    @classmethod
    def setUpClass(cls):
        cls.restamp = _load_script(RESTAMP, "restamp_runtime_basis_under_test")
        cls.status = json.loads(STATUS.read_text(encoding="utf-8"))
        cls.digests = json.loads(cls.restamp.DIGESTS.read_text(encoding="utf-8"))
        cls.counts = (len(cls.status["pairs"]), CATALOGUE_COUNT)

    def test_they_were_recorded_for_THIS_verdict_and_every_pair_it_sized(self):
        remedy = ("re-record them on the sealed tree: "
                  "python3 scripts/restamp_runtime_basis.py --record")
        self.restamp.check_digests_describe(
            self.status, self.digests, self.digests["openstudio_sdk"])
        self.assertEqual(sorted(r["id"] for r in self.status["pairs"]),
                         sorted(self.digests["pairs"]), remedy)
        self.assertTrue(self.digests["rows"])
        for digest in (*self.digests["pairs"].values(), *self.digests["rows"].values()):
            self.assertRegex(digest, r"^[0-9a-f]{64}$", "a recorded build failed")

    def test_ANY_moved_missing_or_new_build_refuses_the_restamp(self):
        recorded = {"pairs": {"a|x=1": "1", "b|x=1": "2"}, "rows": {"r": "3"}}
        self.assertEqual([], self.restamp.compare(recorded, recorded))
        built = {"pairs": {"a|x=1": "1", "c|x=1": "2"}, "rows": {"r": "4"}}
        self.assertEqual(["pair b|x=1", "pair c|x=1", "row r"],
                         self.restamp.compare(recorded, built))

    def test_another_verdict_SDK_or_input_set_refuses_before_building(self):
        restamp, status = self.restamp, self.status
        sdk = self.digests["openstudio_sdk"]
        other = {**self.digests, "verdict_generated_utc": "2000-01-01T00:00:00+00:00"}
        with self.assertRaisesRegex(restamp.Refused, "another verdict"):
            restamp.check_digests_describe(status, other, sdk)
        with self.assertRaisesRegex(restamp.Refused, "SDK moved"):
            restamp.check_digests_describe(status, self.digests, "4.0.0")
        current = {f: status["produced_by"][f] for f in restamp.INPUT_FIELDS}
        restamp.check_inputs(status, current)
        with self.assertRaisesRegex(restamp.Refused, "catalogue_sha256.*re-sweep"):
            restamp.check_inputs(status, {**current, "catalogue_sha256": "0" * 64})

    def test_catalogue_fingerprint_migration_rides_along_only_when_build_data_matches(self):
        restamp, status = self.restamp, self.status
        catalogue = json.loads(restamp.SWEEP.CATALOGUE.read_text(encoding="utf-8"))
        recorded = restamp.catalogue_semantics(catalogue)
        self.assertEqual(recorded, self.digests["catalogue_semantics_sha256"],
                         "the recording describes this catalogue; re-record (--record)")
        current = {f: status["produced_by"][f] for f in restamp.INPUT_FIELDS}
        moved = {**current, "catalogue_sha256": "0" * 64}
        row = catalogue["systems"][0]
        commented = {**catalogue, "comment": "x",
                     "systems": [{**row, "comment": "reworded"}, *catalogue["systems"][1:]]}
        self.assertEqual(recorded, restamp.catalogue_semantics(commented))
        self.assertEqual(["catalogue_sha256"], restamp.check_inputs(
            status, moved, self.digests, restamp.catalogue_semantics(commented)))
        configured = {**catalogue,
                      "systems": [{**row, "family": "moved"}, *catalogue["systems"][1:]]}
        with self.assertRaisesRegex(restamp.Refused, "more than its comments"):
            restamp.check_inputs(status, moved, self.digests,
                                 restamp.catalogue_semantics(configured))
        with self.assertRaisesRegex(restamp.Refused, "plants_sha256"):
            restamp.check_inputs(status, {**moved, "plants_sha256": "0" * 64},
                                 self.digests, recorded)

    def test_a_restamp_moves_ONLY_the_basis_and_appends_its_note(self):
        new = "f" * 64
        after = self.restamp.restamped(self.status, new, "#205: test", "abcdef12",
                                       self.counts, today="2026-12-01")
        before, produced = self.status["produced_by"], after["produced_by"]
        self.assertEqual(new, produced["runtime_basis_sha256"])
        notes = produced["runtime_basis_restamp"]
        self.assertEqual(before.get("runtime_basis_restamp", []), notes[:-1])
        self.assertIn(f"(#205: test): restamped {before['runtime_basis_sha256'][:12]}",
                      notes[-1])
        total = sum(self.counts)
        self.assertIn(f"{total} of {total} identical", notes[-1])
        moved = {k for k in produced if produced[k] != before.get(k)}
        self.assertEqual({"runtime_basis_sha256", "runtime_basis_restamp"}, moved)
        self.assertIs(after["pairs"], self.status["pairs"])
        self.assertNotEqual(new, self.status["produced_by"]["runtime_basis_sha256"],
                            "the input is not modified")
        carried = self.restamp.restamped(self.status, new, "#205: test", "abcdef12",
                                         self.counts, carried={"catalogue_sha256": "e" * 64})
        produced = carried["produced_by"]
        self.assertEqual("e" * 64, produced["catalogue_sha256"])
        self.assertIn("migrated to the versioned comment-free catalogue fingerprint",
                      produced["runtime_basis_restamp"][-1])

    def test_the_fingerprint_folds_only_run_to_run_variation(self):
        def idf(handle, limits_ref, upper="1"):
            return (f"ScheduleTypeLimits,Fractional,0,1,Continuous;\n"
                    f"ScheduleTypeLimits,Fractional 1,0,{upper},Continuous;\n"
                    f"Schedule:Constant,Always On,{limits_ref},1; ! {handle}\n"
                    f"Fan:OnOff,Fan {{{handle}}},Always On;\n")
        fingerprint = self.restamp.fingerprint
        base = fingerprint(idf("01234567-89ab-cdef-0123-456789abcdef", "Fractional"))
        # Another handle, and the OTHER of two identical limits objects (#296).
        self.assertEqual(base, fingerprint(
            idf("fedcba98-7654-3210-fedc-ba9876543210", "Fractional 1")))
        # Limits that DIFFER stay distinguishable, which a suffix fold is not.
        self.assertNotEqual(
            fingerprint(idf("01234567-89ab-cdef-0123-456789abcdef", "Fractional", "2")),
            fingerprint(idf("01234567-89ab-cdef-0123-456789abcdef", "Fractional 1", "2")))


if __name__ == "__main__":
    unittest.main()
