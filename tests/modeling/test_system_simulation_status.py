"""The catalogue sweep's committed evidence.

Every catalogue system, built on the bare fixture, must complete the recorded
sizing or annual mode with zero Severe or Fatal errors. This does not certify
the seeded samples: the humidified-PSZ incident is the live case where a clean
catalogue system became an unsimulable sample after generation modified it.
The defect class this guards is a required performance-curve field left UNSET
— the SDK models that as merely absent, so every in-process assertion passes
and the model looks fine until EnergyPlus reaches it.

Simulating 108 systems takes about nine minutes one at a time, so the sweep
lives in `scripts/simulate_all_systems.py` and this test reads the
verdict it writes. That script is PYTHON and owns the file: the Ruby twin
this docstring used to name retired at R6 under D-84, which left the verdict
with no producer at all — and 97 hand-written `"ok"` rows carrying no run
evidence (Claude, 2026-10-12).

This test is hard in BOTH directions: a newly-broken system fails here, and
so does a system that starts working, because a stale exemption would hide
the next regression behind it. It is also hard about the verdict ITSELF —
rows that reached EnergyPlus must carry its error counts and completion flag,
every row must carry elapsed time, and the file must say what produced it.
"""

import importlib.util
import json
import pathlib
import sys
import unittest
from unittest import mock

from tests.support import FIXTURES, REPO_ROOT, needs_sdk

STATUS = FIXTURES / "system_simulation_status.json"
SCRIPT = REPO_ROOT / "scripts" / "simulate_all_systems.py"

# Known broken, with the root cause. EMPTY, and the goal is to keep it that
# way: every one of the 108 catalog systems completes the recorded mode cleanly.
KNOWN_BAD: dict = {}


def _load_sweep():
    spec = importlib.util.spec_from_file_location(
        "status_sweep_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["status_sweep_under_test"] = module
    spec.loader.exec_module(module)
    return module


@needs_sdk
class TestSystemSimulationStatus(unittest.TestCase):
    def setUp(self):
        self.sweep = _load_sweep()
        self.verdict = json.loads(STATUS.read_text(encoding="utf-8"))
        self.rows = self.verdict["systems"]
        self.failing = sorted(r["id"] for r in self.rows if r["status"] != "ok")

    def test_the_verdict_declares_a_SCHEMA_VERSION(self):
        """So both readers can refuse an unknown shape rather than fail on it.

        The rows moved under a `systems` key once already and broke
        `generate_samples.py`'s gate with `TypeError: string indices must be
        integers`. A declared version makes the next migration explicit
        (Sol, `234`).
        """
        self.assertEqual(
            self.sweep.SCHEMA_VERSION,
            self.verdict["produced_by"].get("schema_version"),
            "unknown verdict schema — a reader must refuse it, not guess")

    def test_the_verdict_describes_this_catalogue_EXACTLY(self):
        """Both directions, on `(name, family)`, with no duplicates.

        Checking only for MISSING rows let three fabrications through: an
        extra invented system, a duplicate of a real row, and a real row
        carrying the wrong family (Sol, `234`). A verdict that describes a
        system the catalogue does not have is not evidence about this
        catalogue.
        """
        from btap.modeling.hvac import catalog

        catalogue = sorted((row["id"], row.get("family"))
                           for row in catalog.rows())
        recorded = sorted((row["id"], row.get("family"))
                          for row in self.rows)
        self.assertEqual(
            len(recorded), len(set(recorded)),
            "a duplicated row means one system was verdicted twice, and "
            "which verdict stands is undefined")
        self.assertEqual(
            catalogue, recorded,
            "the verdict must describe exactly this catalogue — re-run "
            "scripts/simulate_all_systems.py")

    def test_each_verdict_has_a_receipt_for_its_transitive_inputs(self):
        catalogue = json.loads(
            self.sweep.CATALOGUE.read_text(encoding="utf-8"))
        produced = self.verdict["produced_by"]
        shared_inputs = self.sweep.current_receipt_shared_inputs(produced)
        for row in self.rows:
            with self.subTest(system=row["id"]):
                self.assertEqual(
                    self.sweep.input_receipt(row["id"], catalogue, shared_inputs),
                    row.get("input_receipt"))

    def test_receipt_assertion_rejects_each_changed_file_input(self):
        import shutil
        import tempfile

        with tempfile.TemporaryDirectory(dir=REPO_ROOT) as scratch:
            root = pathlib.Path(scratch)
            data = root / "src/btap/modeling/hvac/data"
            shutil.copytree(self.sweep.CATALOGUE.parent, data)
            weather = root / "weather"
            weather.mkdir()
            for path in (self.sweep.EPW, self.sweep.DDY):
                shutil.copyfile(path, weather / path.name)
            replacements = {
                "REPO_ROOT": root,
                "CATALOGUE": data / self.sweep.CATALOGUE.name,
                "PLANTS": data / self.sweep.PLANTS.name,
                "FIXTURE": data / self.sweep.FIXTURE.name,
                "EPW": weather / self.sweep.EPW.name,
                "DDY": weather / self.sweep.DDY.name,
            }
            with mock.patch.multiple(self.sweep, **replacements):
                def check_receipts():
                    reader = TestSystemSimulationStatus(
                        "test_each_verdict_has_a_receipt_for_its_transitive_inputs")
                    result = unittest.TestResult()
                    with mock.patch(__name__ + "._load_sweep", return_value=self.sweep):
                        reader.run(result)
                    self.assertFalse(result.errors, result.errors)
                    return result

                baseline = check_receipts()
                self.assertTrue(baseline.wasSuccessful(), baseline.failures)
                recorded = self.sweep.receipt_shared_inputs(self.verdict["produced_by"])
                current = self.sweep.current_receipt_shared_inputs(self.verdict["produced_by"])
                for field in ("openstudio_sdk", "energyplus", "mode"):
                    self.assertEqual(recorded[field], current[field])
                for category, path in (
                    ("shared data", data / "curves.json"),
                    ("plants", replacements["PLANTS"]),
                    ("fixture", replacements["FIXTURE"]),
                    ("EPW", replacements["EPW"]),
                    ("DDY", replacements["DDY"]),
                ):
                    with self.subTest(category=category):
                        original = path.read_bytes()
                        try:
                            path.write_bytes(original + b"\n")
                            # Invoke the actual committed-evidence assertion,
                            # keeping its recorded receipts completely unchanged.
                            changed = check_receipts()
                            self.assertEqual(len(self.rows), len(changed.failures))
                        finally:
                            path.write_bytes(original)

    def test_the_verdict_describes_THIS_PLANT_TEMPLATE_FILE(self):
        """`plants.json` is catalogue data too: a row may reference it, and
        `catalog.rows()` expands it (#261 step 3). The producer records its
        digest in each row's transitive input receipt.

        The committed verdict predates the field, and only a full sweep can
        write it, so a verdict WITHOUT the field is accepted for now. Once a
        sweep has sealed it, a plants.json edit fails here.
        """
        import hashlib

        from btap.modeling.hvac import plants

        produced_by = self.verdict["produced_by"]
        if "plants_sha256" not in produced_by:
            self.assertNotIn("plants", produced_by)
            return
        self.assertEqual(
            hashlib.sha256(plants.PLANTS_PATH.read_bytes()).hexdigest(),
            produced_by["plants_sha256"],
            "plants.json has changed since this verdict was produced — re-run "
            "scripts/simulate_all_systems.py and commit the moved verdict")

    def test_ROW_DATA_is_data_not_builder_source(self):
        """A curve edit moves the digest; a builder `.py` edit does not
        (D-103: no machinery hashes; the verify lane re-runs the sweep)."""
        import shutil
        import tempfile

        from btap.modeling.hvac import sizing_verified
        package = pathlib.Path(sizing_verified.__file__).resolve().parents[2]
        files = sizing_verified.row_data_files(package)
        for needed in ("modeling/hvac/data/curves.json",
                       "modeling/hvac/data/ccashp_heating.json"):
            self.assertIn(needed, files)
        self.assertFalse([f for f in files if f.endswith(".py")])
        self.assertNotIn("modeling/hvac/data/sizing_verified_pairs.json", files,
                         "derived from the OTHER sweep's verdict, never an input")
        with tempfile.TemporaryDirectory() as tmp:
            copy = pathlib.Path(tmp) / "btap"
            shutil.copytree(package, copy, ignore=shutil.ignore_patterns("__pycache__"))
            before = sizing_verified.row_data_digest(copy)
            builder = copy / "modeling" / "hvac" / "builder.py"
            builder.write_bytes(builder.read_bytes() + b"\n")
            self.assertEqual(before, sizing_verified.row_data_digest(copy))
            curves = copy / "modeling" / "hvac" / "data" / "curves.json"
            curves.write_bytes(curves.read_bytes() + b"\n")
            self.assertNotEqual(before, sizing_verified.row_data_digest(copy))

    def test_row_data_ignores_only_catalogue_documentation(self):
        import shutil
        import tempfile

        from btap.modeling.hvac import sizing_verified

        package = pathlib.Path(sizing_verified.__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp:
            copy = pathlib.Path(tmp) / "btap"
            shutil.copytree(package, copy, ignore=shutil.ignore_patterns("__pycache__"))
            catalogue = copy / "modeling" / "hvac" / "data" / "systems.json"
            document = json.loads(catalogue.read_text(encoding="utf-8"))
            before = sizing_verified.row_data_digest(copy)
            document["comment"] += " changed"
            document["systems"][0]["comment"] = "description changed"
            catalogue.write_text(json.dumps(document), encoding="utf-8")
            self.assertEqual(before, sizing_verified.row_data_digest(copy))
            document["systems"][0]["id"] += "-changed"
            catalogue.write_text(json.dumps(document), encoding="utf-8")
            self.assertNotEqual(before, sizing_verified.row_data_digest(copy))

    def test_the_producer_records_the_plant_template_digest(self):
        source = (pathlib.Path(__file__).resolve().parents[2] / "scripts"
                  / "simulate_all_systems.py").read_text(encoding="utf-8")
        self.assertIn('"plants_sha256": _sha256(PLANTS)', source)
        self.assertIn('"shared_data_sha256": _shared_data_digest()', source)
        self.assertIn('PLANTS = CATALOGUE.with_name("plants.json")', source)

    def test_every_row_carries_RUN_EVIDENCE_OF_THE_RIGHT_TYPE(self):
        """Apply the producer's schema instead of maintaining a second one.

        A build or fixture failure never reached EnergyPlus, so requiring its
        counters fabricated evidence the producer cannot emit. `ok` and
        `simulation_error` did reach it and retain the strict counter and
        completion contract.
        """
        try:
            rows, mode = self.sweep.validate_status_payload(self.verdict)
        except ValueError as error:
            self.fail(f"invalid producer verdict: {error}")
        self.assertEqual(self.rows, rows)
        self.assertEqual(self.verdict["produced_by"]["mode"], mode)

    def _assert_valid_producer(self, produced):
        self.assertIsInstance(produced, dict)
        for field in ("openstudio_sdk", "energyplus", "fixture", "epw",
                      "ddy", "mode", "source_revision", "generated_utc"):
            with self.subTest(field=field):
                self.assertTrue(produced.get(field),
                                f"`produced_by.{field}` is missing")
        self.assertRegex(
            produced["openstudio_sdk"], r"^\d+\.\d+\.\d+",
            "the SDK version must look like a version")
        self.assertRegex(
            produced["energyplus"], r"EnergyPlus.*\d+\.\d+\.\d+",
            "EnergyPlus is the program whose Severe/Fatal count this "
            "verdict reports, and its build must be identified")
        self.assertIn(
            produced["mode"], self.sweep.SUPPORTED_MODES,
            "the mode must identify one supported sweep claim exactly")
        for digest in ("shared_data_sha256", "plants_sha256", "fixture_sha256",
                       "epw_sha256", "ddy_sha256"):
            with self.subTest(field=digest):
                self.assertRegex(
                    produced.get(digest, ""), r"^[0-9a-f]{64}$",
                    f"`{digest}` identifies WHICH bytes the rows attest to")
        self.assertRegex(
            produced["source_revision"], r"^[0-9a-f]{40}$",
            "the source revision says which builder implementation ran")
        self.assertRegex(
            produced["generated_utc"],
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}",
            "a timestamp, whose absence this module cited as part of the "
            "problem it was fixing")

    def test_produced_by_names_the_PRODUCER_and_the_INPUTS(self):
        """Semantically validated, not merely non-empty.

        Replacing every value with the string "fabricated" passed the first
        version. And the record named the SDK and an `openstudio` CLI probe
        while OMITTING EnergyPlus — the program whose success is the verdict
        — and the DDY that supplies the design days (Sol, `234`).

        Validated against the artifact's own contract, NOT against this
        host: evidence produced on one supported machine must stay readable
        on another.
        """
        self._assert_valid_producer(self.verdict.get("produced_by"))

    def test_ANNUAL_is_an_admissible_stronger_verdict_mode(self):
        """An annual sweep includes the sizing periods and may be committed."""
        produced = dict(self.verdict["produced_by"])
        produced["mode"] = self.sweep.ANNUAL_MODE
        self._assert_valid_producer(produced)

    def test_the_status_file_covers_every_catalog_system(self):
        from btap.modeling.hvac import catalog
        catalog_names = {r["id"] for r in catalog.rows()}
        recorded = {r["id"] for r in self.rows}
        missing = sorted(catalog_names - recorded)
        stale = sorted(recorded - catalog_names)
        self.assertFalse(
            missing or stale,
            f"the verdict must cover exactly the catalogue: missing={missing[:5]}, "
            f"stale={stale[:5]}; re-run the sweep")

    def test_no_system_has_newly_broken(self):
        regressions = [n for n in self.failing if n not in KNOWN_BAD]
        self.assertEqual([], regressions,
                         "system(s) whose recorded simulation used to be clean "
                         "now fail: "
                         + ", ".join(regressions))

    def test_no_stale_exemptions(self):
        # A fixed system left on the list would silently absorb the next
        # regression in its family.
        fixed = [n for n in sorted(KNOWN_BAD) if n not in self.failing]
        self.assertEqual([], fixed,
                         "system(s) now simulate — remove them from KNOWN_BAD: "
                         + ", ".join(fixed))

    def test_every_non_heat_pump_family_is_clean(self):
        # Pins the blast radius: the conventional families are the ones a
        # user reaches for first and none of them may regress.
        dirty = list(dict.fromkeys(r["family"] for r in self.rows if r["status"] != "ok"))
        conventional = ["psz", "vav_reheat", "fan_coils", "mau_ptac", "baseboards",
                        "zone_terminal", "unit_heaters", "furnace", "evap_cooler",
                        "doas", "wshp", "zone_ervs"]
        broken = [f for f in dirty if f in conventional]
        self.assertEqual([], broken, "a conventional family broke: " + ", ".join(broken))


if __name__ == "__main__":
    unittest.main()
