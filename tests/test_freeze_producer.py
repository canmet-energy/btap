"""The frozen manifest records WHO produced it — as a record, not a gate.

The manifest pinned the SOURCE of a baseline and never its PRODUCER. Because
the scenarios' weather is committed (`tests/fixtures/weather/*.epw` and
`*.ddy` are tracked), the provenance commit already pins the weather bytes,
and the harness hashes pin the rest of the source. What was missing is the
engine stack that ran: `openstudio_cli` is a version STRING a machine reports,
so two hosts can both report `3.11.0+241b8abb4d` while running different
EnergyPlus builds — and CI never freezes, so the producer has always been
whichever developer machine ran `freeze.py`.

THE CENTRAL PROPERTY THESE TESTS PIN IS A NEGATIVE ONE: nothing compares the
recorded identities against the running machine. A baseline frozen on one host
must stay verifiable on another, which is the point of the frozen corpus. If a
future change turns these fields into an equality check, every developer's
checkout fails `test_manifest_integrity` for a reason that has nothing to do
with the baselines — so the absence of that comparison is asserted here
deliberately, not left to be noticed.

Offline: no freeze is run and no scenario is executed.
"""

from __future__ import annotations

import importlib
import json
import shutil
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = REPO_ROOT / "verification" / "scenarios"
MANIFEST = SCENARIOS / "manifest.json"

#: Every key the block must carry. `container_digest` is included and expected
#: to be null today: the CI image's tag is
#: `<openstudio version>-<sha256(Dockerfile)[:12]>`, which pins the RECIPE
#: rather than the built bytes, and a true `sha256:` digest is obtainable only
#: where the image runs. The slot exists so the follow-on fills it rather than
#: reshaping provenance again.
#: `python_driver` and `python_worker` are SEPARATE because they can differ:
#: the driver runs `freeze.py`, the worker runs the scenarios and honours
#: `BTAP_PYTHON`. One field claiming to be "the" interpreter named one that
#: produced none of the outputs (Sol, PR #80).
EXPECTED_KEYS = {"openstudio", "energyplus", "python_driver", "python_worker",
                 "platform", "container_digest"}


def _freeze():
    if str(SCENARIOS) not in sys.path:
        sys.path.insert(0, str(SCENARIOS))
    return importlib.import_module("freeze")


class TestProducerIdentity(unittest.TestCase):
    def setUp(self):
        self.freeze = _freeze()

    def test_it_reports_every_expected_field(self):
        identity = self.freeze.producer_identity()
        # `python_worker_executable` is added only when the probe succeeds, so
        # the expected set is a floor rather than an equality.
        self.assertTrue(EXPECTED_KEYS.issubset(set(identity)),
                        f"missing: {EXPECTED_KEYS - set(identity)}")

    def test_the_energyplus_build_hash_is_kept_not_just_the_version(self):
        """A bare `25.2.0` is exactly what hides two different engines."""
        identity = self.freeze.producer_identity()
        energyplus = identity.get("energyplus")
        if energyplus is None:
            self.skipTest("no EnergyPlus provisioned in this environment")
        self.assertRegex(
            energyplus, r"^\d+\.\d+\.\d+-[0-9a-f]+$",
            "the build hash is the point — a bare version string is what two "
            "hosts can share while running different engines")

    def test_local_producer_probe_leaves_container_digest_unknown(self):
        """Only a running image can report its immutable image digest."""
        self.assertIsNone(self.freeze.producer_identity()["container_digest"])

    def test_a_FAILED_version_probe_records_absence_not_garbage(self):
        """Sol's finding: the exit status was never checked.

        `identity["energyplus"] = text.split()[-1]` took the last word of ANY
        output, so a probe printing "EnergyPlus version probe FAILED" with
        returncode 7 recorded `"energyplus": "FAILED"` — indistinguishable in
        provenance from a real build string.
        """
        from unittest import mock

        class Failed:
            returncode, stdout, stderr = 7, "EnergyPlus version probe FAILED\n", ""

        with mock.patch.object(self.freeze.subprocess, "run",
                               return_value=Failed()):
            identity = self.freeze.producer_identity()
        self.assertIsNone(identity["energyplus"],
                          "a failed probe must record absence, not the last "
                          "word of its error message")

    def test_a_WRONG_SHAPED_version_is_not_recorded(self):
        """Even on success, only a version-with-build shape is accepted."""
        from unittest import mock

        class Odd:
            returncode, stdout, stderr = 0, "EnergyPlus, Version banana\n", ""

        with mock.patch.object(self.freeze.subprocess, "run",
                               return_value=Odd()):
            identity = self.freeze.producer_identity()
        self.assertIsNone(identity["energyplus"])

    def test_the_worker_interpreter_is_recorded_separately(self):
        """Sol's finding: `BTAP_PYTHON` makes the two interpreters differ."""
        identity = self.freeze.producer_identity()
        self.assertIn("python_driver", identity)
        self.assertIn("python_worker", identity)

    def test_an_unreadable_identity_is_absent_rather_than_fatal(self):
        """A freeze must not break because a probe failed.

        The probes now run in a SUBPROCESS (the worker interpreter), so the
        soft-failure property is exercised by making that subprocess raise
        rather than by patching an in-process call — which an earlier version
        of this test did, and which the new design made vacuous.
        """
        from unittest import mock

        with mock.patch.object(self.freeze.subprocess, "run",
                               side_effect=OSError("no interpreter")):
            identity = self.freeze.producer_identity()
        self.assertIsNone(identity["energyplus"])
        self.assertIsNone(identity["python_worker"])
        self.assertIsNotNone(identity["python_driver"],
                             "one failed probe must not blank the others")
        self.assertIsNotNone(identity["platform"])

    def test_a_FAILED_worker_probe_records_absence(self):
        """A nonzero probe records nothing, not the last word of its error."""
        from unittest import mock

        class Failed:
            returncode = 7
            stdout = "energyplus FAILED\n"
            stderr = ""

        with mock.patch.object(self.freeze.subprocess, "run",
                               return_value=Failed()):
            identity = self.freeze.producer_identity()
        self.assertIsNone(identity["energyplus"])
        self.assertIsNone(identity["python_worker"])

    def test_a_missing_CLI_probe_does_not_break_the_invocation_record(self):
        """The second OpenStudio probe is soft-fail too.

        `main()` used to invoke `openstudio openstudio_version` inline,
        outside `producer_identity()`. A host without that executable failed
        before manifest assembly even when the producer probe was replaced.
        """
        from unittest import mock

        producer = {"openstudio": "3.11.0+test"}
        with mock.patch.object(self.freeze, "producer_identity",
                               return_value=producer), \
                mock.patch.object(self.freeze.subprocess, "run",
                                  side_effect=FileNotFoundError(
                                      "openstudio is not on PATH")):
            invocation = self.freeze.invocation_producer()
        self.assertEqual(producer, invocation["producer"])
        self.assertIsNone(
            invocation["openstudio_cli"],
            "an unavailable informational CLI probe is unknown, not fatal")

    def test_a_timed_out_CLI_probe_does_not_break_the_invocation_record(self):
        """A hung informational probe is unknown, not a freeze failure."""
        from unittest import mock

        producer = {"openstudio": "3.11.0+test"}
        timeout = self.freeze.subprocess.TimeoutExpired(
            ["openstudio", "openstudio_version"], 120)
        with mock.patch.object(self.freeze, "producer_identity",
                               return_value=producer), \
                mock.patch.object(self.freeze.subprocess, "run",
                                  side_effect=timeout):
            invocation = self.freeze.invocation_producer()
        self.assertEqual(producer, invocation["producer"])
        self.assertIsNone(invocation["openstudio_cli"])

    def test_scenario_producer_records_its_own_source_revision(self):
        invocation = {"producer": {"openstudio": "3.11.0+test"},
                      "openstudio_cli": None}
        recorded = self.freeze.scenario_producer(
            invocation, "a" * 40, False)
        self.assertEqual(
            {"commit": "a" * 40, "dirty": False}, recorded["source"])
        self.assertEqual(invocation, {
            key: value for key, value in recorded.items() if key != "source"})

    def test_scenario_producer_does_not_infer_missing_source_revision(self):
        invocation = {"producer": {"openstudio": "3.11.0+test"},
                      "openstudio_cli": None}
        self.assertIsNone(self.freeze.scenario_producer(
            invocation, None, None)["source"])

    def test_legacy_scenarios_mark_source_revision_unknown(self):
        scenarios = json.loads(MANIFEST.read_text(encoding="utf-8"))["scenarios"]
        for scenario in scenarios:
            with self.subTest(scenario=scenario["id"]):
                self.assertIn("source", scenario["produced_by"])
                source = scenario["produced_by"]["source"]
                if source is not None:
                    self.assertEqual({"commit", "dirty"}, set(source))
                    self.assertIsInstance(source["commit"], str)
                    self.assertEqual(40, len(source["commit"]))
                    self.assertIs(type(source["dirty"]), bool)


class TestItIsARecordAndNotAGate(unittest.TestCase):
    """The negative property, pinned BEHAVIOURALLY. See the module docstring.

    An earlier version of this class pinned it with two greps — one scanning
    test files for `"producer"` on the same line as `assertEqual`/`assertIn`,
    the other checking that `test_frozen_scenarios.py` never spells
    `producer`. Neither holds the door shut: an equality check added inside
    `runner.load_manifest()` would make `test_manifest_integrity`
    host-dependent while both greps stayed green (Sol, PR #80).

    So the contract is exercised instead: take the committed manifest, replace
    its producer identities with values that CANNOT match this host, and
    require the real integrity path to still pass as long as the source and
    baseline hashes agree. That is the property — a baseline frozen on one
    machine remains verifiable on another — and it fails if anyone ever makes
    the producer load-bearing, wherever they put the comparison.
    """

    #: Identities no machine can have, so a comparison against the host must
    #: fail if one is ever introduced.
    IMPOSSIBLE = {
        "openstudio": "0.0.0+notarealbuild",
        "energyplus": "0.0.0-notarealbuild",
        "python_driver": "0.0.0",
        "python_worker": "0.0.0",
        "platform": "NotARealPlatform-0",
        "container_digest": "sha256:" + "0" * 64,
    }

    def test_the_manifest_carries_the_block(self):
        provenance = json.loads(MANIFEST.read_text(encoding="utf-8"))["provenance"]
        self.assertIn("producer", provenance,
                      "re-freeze: the manifest predates the producer block")
        for key in ("openstudio", "energyplus", "python_driver",
                    "python_worker", "platform", "container_digest"):
            self.assertIn(key, provenance["producer"])

    def _integrity_with(self, producer, guard=None):
        """Run the REAL `test_manifest_integrity` against a manifest whose
        producer block is `producer`, optionally with `guard` wrapping
        `load_manifest`.

        THE INJECTION HAPPENS BEFORE `load_manifest`, which is Sol's
        correction. My first version called `setUpClass()` — which calls the
        real `runner.load_manifest()` on the UNMODIFIED manifest — and only
        then swapped the class attribute. So a host-equality check inside
        `load_manifest` never saw the impossible value: he installed exactly
        such a check in memory and the test STILL PASSED, with instrumentation
        showing the guard saw only the real `25.2.0-cf7368216c`. The claim
        that this test detects a comparison "wherever someone puts it" was
        false — and it missed the same path as the two greps before it.

        The runner's `MANIFEST` is a module global read by `load_manifest`, so
        pointing it at a temporary, otherwise-identical file puts the
        impossible producer on the real load path. The tracked file is never
        written, which is asserted at the end.
        """
        import importlib.util
        import shutil
        import tempfile

        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        manifest["provenance"]["producer"] = dict(producer)

        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        injected = directory / "manifest.json"
        injected.write_text(json.dumps(manifest, indent=1) + "\n",
                            encoding="utf-8")
        before = MANIFEST.read_bytes()
        before_mtime = MANIFEST.stat().st_mtime_ns

        spec_path = (REPO_ROOT / "tests" / "necb"
                     / "test_frozen_scenarios.py")
        spec = importlib.util.spec_from_file_location(
            "frozen_scenarios_under_test", spec_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
            original_load = module._load

            def patched_load(name, path):
                loaded = original_load(name, path)
                if name == "scenario_runner":
                    loaded.MANIFEST = injected
                    if guard is not None:
                        inner = loaded.load_manifest
                        loaded.load_manifest = lambda: guard(inner())
                return loaded

            module._load = patched_load
            case = module.TestFrozenScenarios
            try:
                case.setUpClass()
            except unittest.SkipTest as skip:
                self.skipTest(f"frozen-scenario prerequisites absent: {skip}")
            try:
                case("test_manifest_integrity").test_manifest_integrity()
            finally:
                case.tearDownClass()
        finally:
            sys.modules.pop(spec.name, None)

        self.assertEqual(before, MANIFEST.read_bytes(),
                         "the tracked manifest must never be written")
        # MTIME AS WELL AS BYTES. A write-and-restore with IDENTICAL bytes
        # evades a byte-only check, and Sol verified exactly that. It is not a
        # hypothetical refactor hazard: I had this assertion, then deleted it
        # by replacing this block by line range, and did not notice until he
        # filed it. A parallel worker reading the file mid-write sees a
        # truncated document whether or not the bytes end up the same.
        self.assertEqual(before_mtime, MANIFEST.stat().st_mtime_ns,
                         "the tracked manifest must not even be REWRITTEN "
                         "with identical bytes")

    def test_integrity_still_passes_with_an_IMPOSSIBLE_producer(self):
        """The property: a baseline frozen on one host verifies on another."""
        self._integrity_with(self.IMPOSSIBLE)

    def test_the_negative_test_DETECTS_a_host_gate_in_load_manifest(self):
        """PROOF that the test above can fail — Sol's requirement.

        A negative test nobody has seen fail is a claim, not a check. This
        installs the future mistake it exists to prevent — a host comparison
        inside `load_manifest` — and requires the path to go RED. Without it,
        the test above passes on the freezer's own host whatever the loader
        does, which is precisely how the previous two attempts were hollow.
        """
        import platform

        def host_gate(manifest):
            producer = manifest["provenance"]["producer"]
            if producer.get("python_driver") != platform.python_version():
                raise AssertionError(
                    "this manifest was frozen on a different host")
            return manifest

        with self.assertRaises(AssertionError) as caught:
            self._integrity_with(self.IMPOSSIBLE, guard=host_gate)
        self.assertIn("different host", str(caught.exception),
                      "the injected gate must be what failed, not something "
                      "incidental")

    def test_the_guard_harness_does_not_fail_on_its_own(self):
        """The control for the control: a PASS-THROUGH guard must not break
        the path, or the test above could be red for an unrelated reason."""
        self._integrity_with(self.IMPOSSIBLE, guard=lambda manifest: manifest)

    def test_the_field_shapes_are_checked_separately(self):
        """The POSITIVE check, kept apart from the negative one above.

        Shape is worth asserting; equality with the host is not.
        """
        provenance = json.loads(MANIFEST.read_text(encoding="utf-8"))["provenance"]
        producer = provenance["producer"]
        if producer.get("energyplus") is not None:
            self.assertRegex(producer["energyplus"],
                             r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z]+)?$")
        if producer.get("python_driver") is not None:
            self.assertRegex(producer["python_driver"], r"^\d+\.\d+\.\d+$")
        self.assertIsNone(producer["container_digest"],
                          "only CI can supply a real image digest")


class TestTheFreezeRefusesAnAbsurdBaseline(unittest.TestCase):
    """A run that COMPLETES is not a run that makes sense.

    Nothing checked the difference until a fixture froze carrying a proposed
    EUI of 13.9 MILLION kWh/m2 — five orders of magnitude out, reported as a
    number rather than an error, and caught only because `parity-scenarios`
    noticed it was not reproducible across machines. The claim at the time was
    "zero severe and zero fatal errors", which is evidence the solver did not
    complain and nothing more.

    The bound is a sanity check on a simulation result, never a view about how
    much energy a compliant building may use: the corpus spans 3.2 kWh/m2 (a
    `--quick` run simulating days) to 185 (a real full year), and the band is
    0.1 to 10,000.
    """

    def setUp(self):
        self.freeze = _freeze()

    def _run(self, report):
        import tempfile

        class _Run:
            observations = None

        run = _Run()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        (Path(directory) / "report.json").write_text(
            json.dumps(report), encoding="utf-8")
        run.run_dir = directory
        return run

    def test_the_absurd_fixture_is_REFUSED(self):
        problems = self.freeze._implausible_eui(self._run(
            {"proposed": {"total_site_kwh": 11_127_465_412,
                          "floor_area_m2": 800.0}}))
        self.assertTrue(problems)
        self.assertIn("13,909,331.8 kWh/m2", problems[0])

    def test_every_real_corpus_baseline_PASSES(self):
        """The control, over the committed baselines rather than invented
        numbers: a bound that rejected a real scenario would be a tuning knob
        instead of a sanity check."""
        import json

        root = REPO_ROOT / "verification" / "scenarios" / "baselines"
        checked = 0
        for directory in sorted(root.iterdir()):
            report = directory / "report.json"
            if not report.is_file():
                continue
            data = json.loads(report.read_text(encoding="utf-8"))
            if not any((data.get(side) or {}).get("total_site_kwh")
                       for side in ("proposed", "reference")):
                continue
            checked += 1
            with self.subTest(directory.name):
                self.assertEqual(
                    [], self.freeze._implausible_eui(self._run(data)),
                    f"{directory.name} is a real frozen baseline")
        self.assertGreater(checked, 3,
                           "no baseline carried energy — the scan is vacuous")

    def test_the_guard_is_documented_as_INSUFFICIENT_for_thermal_validity(self):
        """Sol's `130` measured a reference inside this band — about 314
        kWh/m² — that refrigerated nothing: 8,760 cooling-unmet hours per zone
        and temperatures to 41.75 °C against a 4 °C setpoint. A guard whose
        limits are not written down gets trusted past them, which is how the
        fixture it was built for got called coherent in the first place."""
        source = (REPO_ROOT / "verification" / "scenarios"
                  / "freeze.py").read_text(encoding="utf-8")
        self.assertIn("WHAT THIS GUARD DOES NOT CATCH", source)
        self.assertIn("A plausible total is not thermal control", source)
        self.assertIn("AHJ-19", source,
                      "and it names where the missing metric is tracked")

    def test_a_report_with_NO_energy_is_not_an_absurd_one(self):
        """A `--simulate none` scenario has nothing to check, and a missing
        number must not be treated as an out-of-range one."""
        for report in ({"proposed": {}},
                       {"proposed": {"total_site_kwh": 1000,
                                     "floor_area_m2": 0}},
                       {}):
            with self.subTest(str(report)[:40]):
                self.assertEqual([], self.freeze._implausible_eui(self._run(report)))


class TestRemoteFreezeProvenance(unittest.TestCase):
    def setUp(self):
        self.freeze = _freeze()

    def _run(self, payload):
        from types import SimpleNamespace

        return SimpleNamespace(remote_provenance=payload)

    def _submission(self, version=None, digest=None, host="sim.test"):
        from btap.simulation.engine import PINNED_BUILD

        return {
            "endpoint_host": host,
            "job_id": "job-1",
            "engine_provenance": [{
                "phase_id": "phase-1",
                "attempt": 1,
                "batch_job_id": "batch-1",
                "energyplus_version": version or PINNED_BUILD,
                "container_image_digest": (
                    digest or "sha256:" + "a" * 64),
                "platform": "Linux-6.1",
                "architecture": "x86_64",
            }],
        }

    def test_deferred_remote_job_transfers_polls_and_records_results(self):
        import hashlib
        import json
        import tempfile
        from threading import BoundedSemaphore
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / "job"
            job_dir.mkdir()
            payload = b"prepared IDF"
            (job_dir / "payload.bin").write_bytes(payload)
            epw = Path(tmp) / "weather.epw"
            epw.write_bytes(b"weather")
            request = {
                "workflow_type": "energyplus",
                "engine_version": "25.2.0-build",
                "weather_format": "CWEC2020",
                "weather_station_id": None,
                "upload_weather": True,
                "weather_sha256": hashlib.sha256(epw.read_bytes()).hexdigest(),
            }
            state_path = job_dir / "state.json"
            state_path.write_text(json.dumps({
                "schema": 1,
                "stage": "annual",
                "status": "ready",
                "request": request,
                "weather_path": str(epw),
                "payload_sha256": hashlib.sha256(payload).hexdigest(),
                "filename": "in.idf",
                "queue": "auto",
                "timeout_seconds": 10,
                "poll_seconds": 0,
            }), encoding="utf-8")
            calls = []

            class FakeRemote:
                def __init__(self, **opts):
                    self.opts = opts
                    self._weather_key = None

                def _upload_weather(self, path):
                    calls.append(("weather", Path(path).read_bytes()))
                    return "weather-key"

                def _upload(self, data, filename):
                    calls.append(("model", data, filename))
                    return "model-id"

                def _submit(self, model_id):
                    calls.append(("submit", model_id, self._weather_key))
                    return "job-1"

                def _poll(self, job_id):
                    calls.append(("poll", job_id))

                def _download(self, job_id, result_dir):
                    calls.append(("download", job_id))
                    run_dir = Path(result_dir) / "run"
                    run_dir.mkdir(parents=True)
                    (run_dir / "eplusout.sql").write_bytes(b"sql")
                    (run_dir / "eplusout.err").write_bytes(b"err")
                    provenance = {
                        "endpoint_host": "sim.test",
                        "job_id": job_id,
                        "engine_provenance": [{"phase_id": "phase-1"}],
                    }
                    Path(self.opts["provenance_path"]).write_text(
                        json.dumps(provenance) + "\n", encoding="utf-8")

            with mock.patch("btap.simulation.Remote", FakeRemote):
                result = self.freeze._process_remote_job(
                    state_path, BoundedSemaphore(1))

            final = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state_path, result)
            self.assertEqual("complete", final["status"])
            self.assertEqual("job-1", final["job_id"])
            self.assertEqual("job-1",
                             final["engine_provenance_record"]["job_id"])
            self.assertEqual(
                ["weather", "model", "submit", "poll", "download"],
                [call[0] for call in calls])

    def test_deferred_remote_job_failure_is_persisted_and_raised(self):
        import hashlib
        import json
        import tempfile
        from threading import BoundedSemaphore
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / "job"
            job_dir.mkdir()
            payload = b"prepared IDF"
            (job_dir / "payload.bin").write_bytes(payload)
            state_path = job_dir / "state.json"
            state_path.write_text(json.dumps({
                "schema": 1,
                "stage": "annual",
                "status": "ready",
                "request": {
                    "workflow_type": "energyplus",
                    "engine_version": "25.2.0-build",
                    "weather_format": "CWEC2020",
                    "weather_station_id": "716240",
                    "upload_weather": True,
                    "weather_sha256": None,
                },
                "weather_path": None,
                "payload_sha256": hashlib.sha256(payload).hexdigest(),
                "filename": "in.idf",
                "queue": "auto",
                "timeout_seconds": 10,
                "poll_seconds": 0,
            }), encoding="utf-8")

            class FailingRemote:
                def __init__(self, **opts):
                    pass

                def _upload(self, data, filename):
                    return "model-id"

                def _submit(self, model_id):
                    return "job-failed"

                def _poll(self, job_id):
                    raise RuntimeError("remote job failed")

            with mock.patch("btap.simulation.Remote", FailingRemote):
                with self.assertRaisesRegex(RuntimeError, "remote job failed"):
                    self.freeze._process_remote_job(
                        state_path, BoundedSemaphore(1))
            final = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual("failed", final["status"])
            self.assertIn("remote job failed", final["error"])

    def test_freeze_auto_selection_reaches_both_worker_invocations(self):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest import mock

        from btap.simulation.engine import PINNED_BUILD

        scenario = {"id": "sizing", "kind": "cli", "lane": "verify",
                    "seal": "python-only:test", "env": {},
                    "argv": ["<SEED>", "--simulate", "sizing"]}
        for legacy, argv, expected in (
            ("", [], "remote"),
            ("local", [], "local"),
            ("remote", ["--backend", "local"], "local"),
        ):
            publish = mock.Mock()
            environment = {
                "dirty": False, "commit": "1" * 40, "slugs": [],
                "previous": {"scenarios": [], "provenance": {}},
                "producer": lambda: {"openstudio_cli": None,
                                     "producer": {"energyplus": PINNED_BUILD}},
                "spec_sha256": "a" * 64, "sample_manifest_sha256": "b" * 64,
                "publish": publish,
            }

            def worker(command, *, env, expected=expected, **kwargs):
                if expected == "remote":
                    self.assertEqual(["--backend", "remote"], command[-2:])
                    self.assertEqual("remote", env["BTAP_SCENARIO_BACKEND"])
                    self.assertEqual(PINNED_BUILD, env["BTAP_REMOTE_ENGINE_VERSION"])
                    Path(env["BTAP_REMOTE_PROVENANCE_PATH"]).write_text(
                        json.dumps(self._submission()), encoding="utf-8")
                else:
                    self.assertNotIn("--backend", command)
                    self.assertNotIn("HBIX_API_KEY", env)
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with (self.subTest(legacy=legacy, argv=argv),
                  TemporaryDirectory() as scratch,
                  mock.patch.dict("os.environ", {
                      "BTAP_SCENARIO_BACKEND": legacy, "HBIX_API_KEY": "scenario-key",
                      "HBIX_SIM_ENDPOINT": "https://sim.example.invalid",
                  }),
                  mock.patch.object(sys, "argv", ["freeze.py", *argv]),
                  mock.patch.object(self.freeze.scenario_defs, "all_scenarios",
                                    return_value=[scenario]),
                  mock.patch.object(self.freeze, "check_required_energyplus"),
                  mock.patch.object(self.freeze.runner, "ensure_corpus"),
                  mock.patch.object(self.freeze.runner, "lone_epw", return_value=None),
                  mock.patch.object(self.freeze.tempfile, "mkdtemp",
                                    side_effect=[scratch, str(Path(scratch) / "staging")]),
                  mock.patch.object(self.freeze.runner.subprocess, "run",
                                    side_effect=worker) as run):
                (Path(scratch) / "staging" / "baselines").mkdir(parents=True)
                self.freeze.main(environment)
                self.assertEqual(2, run.call_count)
                publish.assert_called_once()
                producer = publish.call_args.args[0]["scenarios"][0]["produced_by"]
                self.assertEqual(expected, producer.get("backend", "local"))

    def test_exact_engine_and_immutable_image_provenance_are_required(self):
        from btap.simulation.engine import PINNED_BUILD

        records = self.freeze.remote_engine_records(
            self._run([self._submission()]), PINNED_BUILD,
            "annual-scenario", True)
        self.assertEqual(1, len(records))
        self.assertEqual(PINNED_BUILD, records[0]["energyplus"])
        self.assertEqual("sim.test", records[0]["endpoint_host"])
        self.assertEqual("sha256:" + "a" * 64,
                         records[0]["container_digest"])

    def test_energyplus_version_banner_is_normalized_before_exact_build_check(self):
        from btap.simulation.engine import PINNED_BUILD

        submission = self._submission(
            version=f"EnergyPlus, Version {PINNED_BUILD}")
        records = self.freeze.remote_engine_records(
            self._run([submission]), PINNED_BUILD, "annual-scenario", True)
        self.assertEqual(PINNED_BUILD, records[0]["energyplus"])

    def test_a_different_engine_build_is_refused(self):
        from btap.simulation.engine import PINNED_BUILD

        with self.assertRaisesRegex(ValueError, "mismatched HBIX"):
            self.freeze.remote_engine_records(
                self._run([self._submission(version="25.2.0-other")]),
                PINNED_BUILD, "annual-scenario", True)

    def test_a_malformed_container_digest_is_refused(self):
        from btap.simulation.engine import PINNED_BUILD

        with self.assertRaisesRegex(ValueError, "incomplete or mismatched"):
            self.freeze.remote_engine_records(
                self._run([self._submission(digest="sha256:short")]),
                PINNED_BUILD, "annual-scenario", True)

    def test_an_unidentified_remote_attempt_is_refused(self):
        from btap.simulation.engine import PINNED_BUILD

        submission = self._submission()
        submission["engine_provenance"][0].pop("batch_job_id")
        with self.assertRaisesRegex(ValueError, "incomplete or mismatched"):
            self.freeze.remote_engine_records(
                self._run([submission]), PINNED_BUILD,
                "annual-scenario", True)

    def test_missing_engine_identity_cannot_pass_vacuously(self):
        from btap.simulation.engine import PINNED_BUILD

        with self.assertRaisesRegex(ValueError, "no engine_provenance"):
            self.freeze.remote_engine_records(
                self._run([{"endpoint_host": "sim.test",
                            "engine_provenance": None}]),
                PINNED_BUILD, "annual-scenario", True)
        with self.assertRaisesRegex(ValueError, "no attested engine"):
            self.freeze.remote_engine_records(
                self._run([]), PINNED_BUILD, "annual-scenario", True)

    def test_unknown_provenance_is_tolerated_only_for_expected_non_runs(self):
        from btap.simulation.engine import PINNED_BUILD

        self.assertEqual([], self.freeze.remote_engine_records(
            self._run([{"endpoint_host": "sim.test",
                        "engine_provenance": None}]),
            PINNED_BUILD, "expected-preflight-failure", False))

    def test_local_pin_must_match_the_worker_identity(self):
        from btap.simulation.engine import PINNED_BUILD

        invocation = {"producer": {"energyplus": PINNED_BUILD}}
        self.assertEqual(PINNED_BUILD, self.freeze.require_remote_engine_pin(
            invocation, lambda message: self.fail(message)))
        with self.assertRaisesRegex(ValueError, "requires the local pinned"):
            self.freeze.require_remote_engine_pin(
                {"producer": {"energyplus": "25.2.0-unpinned"}},
                lambda message: (_ for _ in ()).throw(ValueError(message)))

    def test_remote_producer_records_backend_and_per_job_identity(self):
        runs = [{"energyplus": "25.2.0-cf7368216c",
                 "container_digest": "sha256:" + "b" * 64}]
        produced = self.freeze.scenario_producer(
            {"producer": {"openstudio": "3.11.0+test"},
             "openstudio_cli": "3.11.0"},
            "a" * 40, False, backend="remote", remote_runs=runs)
        self.assertEqual("remote", produced["backend"])
        self.assertEqual(runs, produced["remote_runs"])
        self.assertEqual("3.11.0+test", produced["producer"]["openstudio"])

    def test_local_engine_probe_stays_local_during_remote_freeze(self):
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock

        scenario = {
            "id": "simulation-bad-engine",
            "argv": ["model.osm", "-o", "<RUN_DIR>"],
            "env": {"BTAP_ENERGYPLUS": "/nonexistent-energyplus"},
        }
        prepared = self.freeze._scenario_with_remote_pin(
            scenario, "25.2.0-cf7368216c")
        self.assertEqual("local", prepared["env"]["BTAP_SCENARIO_BACKEND"])
        self.assertNotIn("BTAP_REMOTE_ENGINE_VERSION", prepared["env"])
        self.assertEqual(["--backend", "local"], prepared["argv"][-2:])
        self.assertEqual("local", self.freeze._scenario_backend(
            scenario, "remote"))

        with (mock.patch.object(self.freeze.runner, "scenario_backend",
                                return_value="remote"),
              mock.patch.object(
                  self.freeze.runner.subprocess, "run",
                  return_value=SimpleNamespace(
                      returncode=0, stdout="", stderr="")) as run):
            self.freeze.runner._execute_cli(
                prepared, Path("/tmp/simulation-bad-engine"), {})
        self.assertEqual(["--backend", "local"],
                         run.call_args.args[0][-2:])

        ordinary = {"id": "annual-scenario", "env": {}}
        pinned = self.freeze._scenario_with_remote_pin(
            ordinary, "25.2.0-cf7368216c")
        self.assertEqual("25.2.0-cf7368216c",
                         pinned["env"]["BTAP_REMOTE_ENGINE_VERSION"])
        self.assertEqual("remote", self.freeze._scenario_backend(
            ordinary, "remote"))

    def test_remote_config_override_bypasses_deferred_submission(self):
        import tempfile
        from unittest import mock

        scenario = {
            "id": "internal-dead-remote",
            "kind": "cli",
            "argv": ["model.osm", "--backend", "remote"],
            "env": {
                "HBIX_SIM_ENDPOINT": "http://127.0.0.1:1",
                "HBIX_API_KEY": "scenario-dummy",
            },
        }
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(self.freeze, "CTX_CORPUS", Path(root),
                                  create=True), \
                mock.patch.object(self.freeze, "CTX_LONE", None,
                                  create=True), \
                mock.patch.object(self.freeze.runner, "make_ctx",
                                  return_value=object()), \
                mock.patch.object(self.freeze.runner, "execute") as execute:
            self.freeze.run_python_side(
                scenario, Path(root), "a", "25.2.0-build",
                deferred_state_dir=Path(root) / "jobs", replay=True)

        passed_scenario = execute.call_args.args[0]
        self.assertEqual(scenario["env"]["HBIX_SIM_ENDPOINT"],
                         passed_scenario["env"]["HBIX_SIM_ENDPOINT"])
        self.assertEqual(scenario["env"]["HBIX_API_KEY"],
                         passed_scenario["env"]["HBIX_API_KEY"])
        self.assertNotIn("BTAP_REMOTE_DEFER_STATE_DIR",
                         passed_scenario["env"])
        self.assertNotIn("BTAP_REMOTE_DEFER_ATTEMPT_ROOT",
                         passed_scenario["env"])

    def test_remote_passes_share_one_interleaved_queue(self):
        import json
        import tempfile
        import threading
        from threading import Event
        from types import SimpleNamespace
        from unittest import mock

        first_pass_started = Event()
        second_pass_started = Event()
        calls = {}
        calls_lock = threading.Lock()

        def fake_run(scenario, ctx_root, tag, remote_engine_version, *,
                     deferred_state_dir, replay):
            task = (scenario["id"], tag)
            with calls_lock:
                calls[task] = calls.get(task, 0) + 1
                attempt = calls[task]
            state_dir = Path(deferred_state_dir)
            if attempt == 1 and scenario["id"] == "first" and tag == "a":
                first_pass_started.set()
                self.assertTrue(
                    second_pass_started.wait(timeout=2),
                    "pass B must overlap pass A")
            elif attempt == 1 and scenario["id"] == "first" and tag == "b":
                second_pass_started.set()
                self.assertTrue(
                    first_pass_started.wait(timeout=2),
                    "pass A must overlap pass B")
            completed = sum(
                json.loads(path.read_text(encoding="utf-8"))["status"]
                == "complete"
                for path in state_dir.glob("*/state.json"))
            if completed < 2:
                stage_dir = state_dir / f"stage-{completed}"
                stage_dir.mkdir(parents=True, exist_ok=True)
                state_path = stage_dir / "state.json"
                state_path.write_text(json.dumps({
                    "stage": completed,
                    "status": "ready",
                }), encoding="utf-8")
                return SimpleNamespace(
                    id=scenario["id"], tag=tag, engine=remote_engine_version,
                    stderr="BTAP_REMOTE_SIMULATION_DEFERRED: stage",
                    observations=None)
            return SimpleNamespace(id=scenario["id"], tag=tag,
                                   engine=remote_engine_version, stderr="",
                                   observations=None)

        def fake_remote_job(state_path, transfer_slots):
            state_path = Path(state_path)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual("ready", state["status"])
            if state["stage"] == 1:
                first = state_path.parents[1] / "stage-0" / "state.json"
                self.assertEqual(
                    "complete",
                    json.loads(first.read_text(encoding="utf-8"))["status"],
                    "dependent work must wait for its prior remote result")
            state["status"] = "complete"
            state_path.write_text(json.dumps(state), encoding="utf-8")
            return state_path

        scenarios = [{"id": "first"}, {"id": "second"}]
        with (mock.patch.object(self.freeze, "run_python_side",
                                side_effect=fake_run),
              mock.patch.object(self.freeze, "_process_remote_job",
                                side_effect=fake_remote_job)):
            with tempfile.TemporaryDirectory() as root:
                pass_a, pass_b = self.freeze.run_determinism_passes(
                    scenarios, root, "remote", "25.2.0-cf7368216c")
        self.assertEqual(["first", "second"], [run.id for run in pass_a])
        self.assertEqual(["first", "second"], [run.id for run in pass_b])
        self.assertEqual(["a", "a"], [run.tag for run in pass_a])
        self.assertEqual(["b", "b"], [run.tag for run in pass_b])
        self.assertEqual(["25.2.0-cf7368216c"] * 4,
                         [run.engine for run in pass_a + pass_b])
        self.assertEqual({("first", "a"): 3, ("first", "b"): 3,
                          ("second", "a"): 3, ("second", "b"): 3}, calls)

    def test_prepared_remote_queue_bound_includes_local_preparation(self):
        import json
        import tempfile
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        from unittest import mock

        lock = threading.Lock()
        remote_started = threading.Event()
        release_remote = threading.Event()
        calls = {}
        prepared = 0
        submitted = 0
        max_waiting = 0

        def fake_run(scenario, _ctx_root, tag, _engine, *,
                     deferred_state_dir, replay):
            nonlocal prepared, max_waiting
            task = (scenario["id"], tag)
            with lock:
                calls[task] = calls.get(task, 0) + 1
                attempt = calls[task]
            if attempt > 1:
                return SimpleNamespace(stderr="", observations=None)
            state_path = Path(deferred_state_dir) / "stage" / "state.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({"status": "ready"}),
                                  encoding="utf-8")
            with lock:
                prepared += 1
                max_waiting = max(max_waiting, prepared - submitted)
            return SimpleNamespace(
                stderr="BTAP_REMOTE_SIMULATION_DEFERRED: stage",
                observations=None)

        def fake_remote_job(state_path, _transfer_slots):
            nonlocal submitted, max_waiting
            with lock:
                submitted += 1
                first = submitted == 1
                max_waiting = max(max_waiting, prepared - submitted)
                if first:
                    remote_started.set()
            if first:
                release_remote.wait(timeout=5)
            path = Path(state_path)
            state = json.loads(path.read_text(encoding="utf-8"))
            state["status"] = "complete"
            path.write_text(json.dumps(state), encoding="utf-8")
            return path

        with (mock.patch.object(
                  self.freeze, "MAX_LOCAL_PREPARATION_PROCESSES", 2),
              mock.patch.object(self.freeze, "MAX_REMOTE_IN_FLIGHT", 1),
              mock.patch.object(self.freeze, "MAX_PREPARED_REMOTE_JOBS", 2),
              mock.patch.object(self.freeze, "run_python_side",
                                side_effect=fake_run),
              mock.patch.object(self.freeze, "_process_remote_job",
                                side_effect=fake_remote_job),
              tempfile.TemporaryDirectory() as root,
              ThreadPoolExecutor(max_workers=1) as caller):
            future = caller.submit(
                self.freeze.run_determinism_passes,
                [{"id": str(index)} for index in range(4)],
                root, "remote", "25.2.0-build")
            self.assertTrue(remote_started.wait(timeout=5))
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                with lock:
                    if prepared >= 3:
                        break
                time.sleep(0.01)
            time.sleep(0.05)
            release_remote.set()
            pass_a, pass_b = future.result(timeout=10)

        self.assertEqual(4, len(pass_a))
        self.assertEqual(4, len(pass_b))
        self.assertEqual(2, max_waiting)


if __name__ == "__main__":
    unittest.main(verbosity=2)
