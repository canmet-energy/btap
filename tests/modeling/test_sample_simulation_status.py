"""Every AUTHORED sample must size with zero Severe and zero Fatal errors.

CLAUDE.md's rule for our own artifacts: a sample WE author should be clean,
because shipping one with a known Severe teaches the wrong thing. The opposite
policy governs a SUBMITTED proposed model, where a Severe does not stop the
run — see "A proposed FATAL stops the run; a proposed SEVERE does not".

This reads the committed verdict. `simulate_all_samples.py --check` re-derives
it with real EnergyPlus runs and is the gate that would catch drift; this test
is the cheap assertion that the committed verdict says what it must, and runs
with no engine at all.

Issue #68 is why it exists: `04-fancoil-chiller` and `13-district-heating`
shipped for three weeks with a `Coil:Cooling:Water` design-UA Severe, because
the catalogue sweep proves a SYSTEM on the shared bare fixture and nothing
sized the generated sample (D-107, Sol's `313`).
"""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scripts import simulate_all_samples as sweep

STATUS = Path(__file__).resolve().parents[1] / "fixtures" / "sample_simulation_status.json"
MANIFEST = (Path(__file__).resolve().parents[2] / "scripts"
            / "sample_manifest.json")


class TestSampleSimulationStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = json.loads(STATUS.read_text(encoding="utf-8"))
        cls.rows = cls.payload["samples"]

    def test_the_schema_is_pinned(self):
        self.assertEqual(1, self.payload["schema"])

    def test_every_manifest_sample_has_a_verdict_and_nothing_else_does(self):
        expected = sorted(
            json.loads(MANIFEST.read_text(encoding="utf-8"))["samples"])
        self.assertEqual(
            expected, sorted(r["name"] for r in self.rows),
            "the verdict must cover the manifest EXACTLY — a sample with no "
            "verdict is an ungated artifact, and a verdict with no sample is "
            "a stale row that would hide one")

    def test_no_authored_sample_ships_with_a_severe_or_fatal(self):
        dirty = [r for r in self.rows
                 if r["severe"] or r["fatal"] or r["status"] != "ok"]
        self.assertEqual(
            [], dirty,
            "a sample WE author must size cleanly; these do not: "
            + ", ".join(f"{r['name']}(severe={r['severe']},"
                        f"fatal={r['fatal']},{r['status']})" for r in dirty))

    def test_every_row_completed(self):
        """A Severe count of zero on a run that never finished proves nothing."""
        incomplete = [r["name"] for r in self.rows if not r["completed"]]
        self.assertEqual(
            [], incomplete,
            "EnergyPlus must report 'Completed Successfully'; a zero Severe "
            f"count on an unfinished run is not evidence: {incomplete}")

    def test_the_two_issue_68_samples_are_covered(self):
        """The gate is worthless if it does not reach the known offenders."""
        names = {r["name"] for r in self.rows}
        for slug in ("04-fancoil-chiller", "13-district-heating"):
            self.assertIn(
                slug, names,
                f"{slug} carried the issue-68 Severe and must be gated")


class TestRemoteSampleSweep(unittest.TestCase):
    def test_configured_sweep_submits_the_pinned_build_and_checks_verdict(self):
        from threading import Barrier

        from btap.simulation.engine import PINNED_BUILD

        # Both CLI workers must reach the stub before either can finish.
        batch = Barrier(2, timeout=10)
        samples = sweep.expected_slugs()[:2]
        payload = {"schema": 1, "samples": [
            {"name": slug, "status": "ok", "severe": 0, "fatal": 0,
             "completed": True, "exit": 6} for slug in samples]}

        def child(argv, *, env, **kwargs):
            self.assertEqual("remote", argv[argv.index("--backend") + 1])
            self.assertEqual(PINNED_BUILD, env["BTAP_REMOTE_ENGINE_VERSION"])
            batch.wait()
            out = Path(argv[argv.index("-o") + 1])
            (out / "eplusout.err").write_text(sweep.COMPLETED, encoding="utf-8")
            Path(env["BTAP_REMOTE_PROVENANCE_PATH"]).write_text(json.dumps({
                "endpoint_host": "sim.example.invalid", "job_id": out.name,
                "engine_provenance": [{
                    "phase_id": "phase-1", "batch_job_id": "batch-1", "attempt": 1,
                    "energyplus_version": PINNED_BUILD, "platform": "linux",
                    "architecture": "x86_64", "container_image_digest": "sha256:" + "a" * 64,
                }],
            }), encoding="utf-8")
            return SimpleNamespace(returncode=6)

        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as scratch:
            status = Path(scratch) / "status.json"
            status.write_text(json.dumps(payload), encoding="utf-8")
            with (mock.patch.object(sys, "argv", [
                      "simulate_all_samples.py", "--check", "--backend", "remote"]),
                  mock.patch.dict("os.environ", {
                      "HBIX_API_KEY": "scenario-key",
                      "HBIX_SIM_ENDPOINT": "https://sim.example.invalid",
                  }),
                  mock.patch.object(sweep, "STATUS", status),
                  mock.patch.object(sweep, "generate_corpus"),
                  mock.patch.object(sweep, "expected_slugs", return_value=samples),
                  mock.patch.object(sweep.subprocess, "run", side_effect=child)):
                self.assertEqual(0, sweep.main())

    def test_a_clean_remote_log_without_attestation_cannot_replace_the_verdict(self):
        from tempfile import TemporaryDirectory

        def child(argv, **kwargs):
            out = Path(argv[argv.index("-o") + 1])
            (out / "eplusout.err").write_text(sweep.COMPLETED, encoding="utf-8")
            return SimpleNamespace(returncode=6)

        with TemporaryDirectory() as scratch:
            status = Path(scratch) / "status.json"
            status.write_text("original verdict\n", encoding="utf-8")
            with (mock.patch.object(sys, "argv", [
                      "simulate_all_samples.py", "--backend", "remote"]),
                  mock.patch.dict("os.environ", {
                      "HBIX_API_KEY": "scenario-key",
                      "HBIX_SIM_ENDPOINT": "https://sim.example.invalid",
                  }),
                  mock.patch.object(sweep, "STATUS", status),
                  mock.patch.object(sweep, "generate_corpus"),
                  mock.patch.object(sweep, "expected_slugs", return_value=["sample"]),
                  mock.patch.object(sweep.subprocess, "run", side_effect=child)):
                self.assertEqual(1, sweep.main())
            self.assertEqual("original verdict\n", status.read_text(encoding="utf-8"))

    def test_configured_credentials_do_not_change_the_local_default(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as scratch:
            status = Path(scratch) / "status.json"
            payload = {"schema": 1, "samples": [{
                "name": "sample", "status": "ok", "severe": 0, "fatal": 0,
                "completed": True, "exit": 6,
            }]}
            status.write_text(json.dumps(payload), encoding="utf-8")
            with (mock.patch.object(sys, "argv", ["simulate_all_samples.py", "--check"]),
                  mock.patch.dict("os.environ", {
                      "HBIX_API_KEY": "scenario-key",
                      "HBIX_SIM_ENDPOINT": "https://sim.example.invalid",
                  }),
                  mock.patch.object(sweep, "STATUS", status),
                  mock.patch.object(sweep, "generate_corpus"),
                  mock.patch.object(sweep, "expected_slugs", return_value=["sample"]),
                  mock.patch.object(
                      sweep, "size_rows",
                      return_value=[{"name": "sample", "status": "ok",
                                     "severe": 0, "fatal": 0,
                                     "completed": True, "exit": 6}]) as size_rows):
                self.assertEqual(0, sweep.main())
            size_rows.assert_called_once()
            self.assertEqual("local", size_rows.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
