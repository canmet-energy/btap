"""The opt-in machine-wide job limits (#314), with REAL processes.

The failures worth guarding are between processes: a killed holder, an engine
that outlives btap, a run that waits on itself. A mocked flock shows none of
them. Every test uses its own lock directory, so this module neither waits on
the machine's real slots nor takes one.
"""

import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from btap.simulation import slots
from tests.support import REPO_ROOT, load_fixture, needs_sdk

try:
    import fcntl
except ImportError:
    fcntl = None

HAVE_XDIST = importlib.util.find_spec("xdist") is not None
CONTROLS = (*slots.VARIABLES.values(), slots.DIRECTORY_VARIABLE, "BTAP_SUITE_SLOT_HELD",
            "PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER")
DEADLINE = 90


@unittest.skipIf(fcntl is None, "needs flock")
class SlotCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="slots-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()       # /proc reports resolved paths
        self.locks = self.tmp / "locks"

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k not in CONTROLS}
        env["PYTHONPATH"] = os.pathsep.join(
            [str(REPO_ROOT / "src"), str(REPO_ROOT), env.get("PYTHONPATH", "")])
        return {**env, "BTAP_SLOT_DIR": str(self.locks), **extra}

    def patched(self, **extra):
        return mock.patch.dict(os.environ, self.env(**extra), clear=True)

    def spawn(self, argv, **kwargs):
        proc = subprocess.Popen(argv, text=True, **kwargs)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(stop)
        return proc

    def python(self, code, *args, env):
        return self.spawn([sys.executable, "-c", textwrap.dedent(code), *map(str, args)],
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def until(self, condition, what):
        end = time.monotonic() + DEADLINE
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.02)
        self.fail(f"timed out waiting until {what}")

    def free(self, name):
        """Whether lock file ``name`` can be taken right now."""
        fd = os.open(self.locks / name, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(fd)


HOLD = """
    import pathlib, sys, time
    from btap.simulation import slots
    pool, ready, stop = sys.argv[1], *map(pathlib.Path, sys.argv[2:4])
    with slots.slot(pool):
        ready.touch()
        while not stop.exists():
            time.sleep(0.02)
"""


class TestTheSlots(SlotCase):

    def test_unset_is_off_and_touches_nothing(self):
        with self.patched(), slots.slot(slots.ENGINE) as fds:
            self.assertEqual((), fds)
        self.assertFalse(self.locks.exists())

    def test_a_bad_limit_is_refused_not_read_as_off(self):
        for variable, pool in (("BTAP_ENGINE_SLOTS", slots.ENGINE),
                               ("BTAP_SUITE_SLOTS", slots.SUITE)):
            for bad in ("0", "-1", "two", "1.5"):
                with self.subTest(variable=variable, value=bad), \
                        self.patched(**{variable: bad}), \
                        self.assertRaisesRegex(ValueError, variable):
                    with slots.slot(pool):
                        pass

    def test_auto_sizes_each_pool_from_the_hardware(self):
        with mock.patch.object(slots, "_usable_cpus", return_value=32), \
                mock.patch.object(slots, "_total_gb", return_value=123.0):
            for variable, pool, expected in (("BTAP_ENGINE_SLOTS", slots.ENGINE, 32),
                                             ("BTAP_SUITE_SLOTS", slots.SUITE, 4)):
                with self.subTest(pool=pool), self.patched(**{variable: "auto"}):
                    self.assertEqual(expected, slots.limit(pool))

    def test_auto_is_capped_by_installed_memory_and_never_zero(self):
        # The 48-core, 32 GB WSL2 machine of 2026-09-08 gets 16 engines.
        for cpus, gb, expected in ((48, 32.0, 16), (1, 0.5, 1)):
            with self.subTest(cpus=cpus, gb=gb), \
                    mock.patch.object(slots, "_usable_cpus", return_value=cpus), \
                    mock.patch.object(slots, "_total_gb", return_value=gb):
                self.assertEqual(expected, slots.auto_limit(slots.ENGINE))

    def test_a_bad_lock_directory_is_refused(self):
        real, link, file = self.tmp / "real", self.tmp / "link", self.tmp / "file"
        real.mkdir()
        link.symlink_to(real)
        file.touch()
        for bad in ("relative/dir", link, file):
            with self.subTest(directory=str(bad)), \
                    self.patched(BTAP_ENGINE_SLOTS="1", BTAP_SLOT_DIR=str(bad)), \
                    self.assertRaisesRegex(ValueError, "directory"):
                with slots.slot(slots.ENGINE):
                    pass
        with self.patched(BTAP_ENGINE_SLOTS="1", BTAP_SLOT_DIR=str(real)), \
                mock.patch.object(os, "getuid", return_value=os.getuid() + 1), \
                self.assertRaisesRegex(ValueError, "you own"):
            with slots.slot(slots.ENGINE):
                pass

    def test_no_flock_is_a_usage_error_not_a_model_defect(self):
        """Windows with the variable set. The pipeline reports a RuntimeError
        around the proposed's sizing run as a defect in the USER'S MODEL."""
        with self.patched(BTAP_ENGINE_SLOTS="1"), \
                mock.patch.dict(sys.modules, {"fcntl": None}), \
                self.assertRaisesRegex(ValueError, "BTAP_ENGINE_SLOTS.*unset it"):
            with slots.slot(slots.ENGINE):
                pass

    def test_exactly_N_run_at_once_and_every_job_gets_a_turn(self):
        job = """
            import pathlib, sys, time
            from btap.simulation import slots
            with slots.slot(slots.ENGINE):
                start = time.monotonic(); time.sleep(0.6)
                pathlib.Path(sys.argv[1]).write_text(f"{start} {time.monotonic()}")
        """
        env = self.env(BTAP_ENGINE_SLOTS="2")
        spans = [self.tmp / f"span{i}" for i in range(6)]
        procs = [self.python(job, span, env=env) for span in spans]
        for proc in procs:
            out, err = proc.communicate(timeout=DEADLINE)
            self.assertEqual(0, proc.returncode, err)
            # Most of them waited. Frozen scenarios compare both streams.
            self.assertEqual(("", ""), (out, err), "waiting for a slot must print nothing")
        times = [tuple(map(float, span.read_text().split())) for span in spans]
        peak = max(sum(a <= start < b for a, b in times) for start, _ in times)
        self.assertEqual(2, peak)

    def test_the_pools_are_independent(self):
        with self.patched(BTAP_ENGINE_SLOTS="1", BTAP_SUITE_SLOTS="1"):
            with slots.slot(slots.SUITE), slots.slot(slots.ENGINE):
                self.assertFalse(self.free("suite.0"))
                self.assertFalse(self.free("engine.0"))
            self.assertTrue(self.free("suite.0") and self.free("engine.0"))

    def test_a_killed_holder_frees_its_slot(self):
        ready = self.tmp / "ready"
        proc = self.python(HOLD, "engine", ready, self.tmp / "never",
                           env=self.env(BTAP_ENGINE_SLOTS="1"))
        self.until(ready.exists, "the holder has its slot")
        self.assertFalse(self.free("engine.0"))
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=DEADLINE)
        self.until(lambda: self.free("engine.0"), "the dead holder's slot is free")

    def test_agents_with_different_TMPDIRs_share_one_directory(self):
        code = """
            import tempfile
            from btap.simulation import slots
            print(tempfile.gettempdir()); print(slots.directory())
        """
        temps, found = set(), set()
        for name in ("a", "b"):
            # It must EXIST: tempfile ignores a missing TMPDIR and falls back
            # to /tmp, which made the first version of this test pass anyway.
            (self.tmp / name).mkdir()
            env = self.env(TMPDIR=str(self.tmp / name))
            del env["BTAP_SLOT_DIR"]
            out, err = self.python(code, env=env).communicate(timeout=DEADLINE)
            temp, where = out.split()
            temps.add(temp)
            found.add(where)
        self.assertEqual(2, len(temps), "control: the two TMPDIRs must take effect")
        self.assertEqual(1, len(found), found)

    def test_leaving_the_block_keeps_a_live_childs_lock(self):
        """Not only when btap is killed: the normal exit path must close its
        descriptor, never unlock it, while a child still holds it."""
        with self.patched(BTAP_ENGINE_SLOTS="1"):
            with slots.slot(slots.ENGINE) as fds:
                child = self.spawn([sys.executable, "-c", "input()"], pass_fds=fds,
                                   stdin=subprocess.PIPE)
            self.assertFalse(self.free("engine.0"), "freed while the child was running")
            child.communicate("\n", timeout=DEADLINE)
            self.until(lambda: self.free("engine.0"), "the child's exit frees the slot")


@needs_sdk
class TestLocalExecuteTakesASlot(SlotCase):
    """The call site, through the real runner, with a stand-in engine."""

    ENGINE = """\
        #!{python}
        import os, pathlib, sys, time
        out = pathlib.Path(sys.argv[sys.argv.index("-d") + 1])
        held = [os.readlink(f"/proc/self/fd/{{n}}") for n in os.listdir("/proc/self/fd")
                if os.path.exists(f"/proc/self/fd/{{n}}")]
        seen = pathlib.Path({seen!r})
        seen.with_suffix(".tmp").write_text(f"{{os.getpid()}}\\n" + "\\n".join(held))
        seen.with_suffix(".tmp").rename(seen)
        stop = pathlib.Path({stop!r})
        while not stop.exists():
            time.sleep(0.02)
        (out / "eplusout.err").write_text("EnergyPlus Completed Successfully")
    """

    def setUp(self):
        super().setUp()
        if not Path("/proc/self/fd").is_dir():
            self.skipTest("needs /proc")
        self.seen, self.stop = self.tmp / "seen", self.tmp / "stop"
        self.binary = self.tmp / "energyplus"
        self.binary.write_text(textwrap.dedent(self.ENGINE).format(
            python=sys.executable, seen=str(self.seen), stop=str(self.stop)))
        self.binary.chmod(0o755)
        self.run_dir = self.tmp / "run"
        self.run_dir.mkdir()
        load_fixture().save(str(self.run_dir / "in.osm"), True)

    def execute(self, **env):
        code = """
            import sys
            from btap.simulation.backends import Local
            Local(energyplus=sys.argv[1]).execute(sys.argv[2])
        """
        return self.python(code, self.binary, self.run_dir, env=self.env(**env))

    def test_the_engine_itself_holds_the_slot_even_if_btap_is_killed(self):
        proc = self.execute(BTAP_ENGINE_SLOTS="1")
        self.addCleanup(self.stop.touch)          # never leave the stand-in running
        self.until(self.seen.exists, "the engine has started")
        pid, *fds = self.seen.read_text().splitlines()
        self.assertIn(str(self.locks / "engine.0"), fds)
        self.assertIn(str(self.run_dir), (self.locks / "engine.0").read_text())
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=DEADLINE)
        os.kill(int(pid), 0)                      # the orphaned engine is alive...
        self.assertFalse(self.free("engine.0"), "the slot was freed under a running engine")
        self.stop.touch()                         # ...and its exit frees the slot
        self.until(lambda: self.free("engine.0"), "the engine's exit frees the slot")

    def test_a_full_pool_delays_the_engine(self):
        with self.patched(BTAP_ENGINE_SLOTS="1"), slots.slot(slots.ENGINE):
            self.stop.touch()
            proc = self.execute(BTAP_ENGINE_SLOTS="1")
            self.until((self.run_dir / "in.idf").exists, "btap is about to start the engine")
            time.sleep(1.5)
            self.assertFalse(self.seen.exists(), "the engine started with no slot free")
        _, err = proc.communicate(timeout=DEADLINE)
        self.assertEqual(0, proc.returncode, err)
        self.assertTrue(self.seen.exists())

    def test_unset_gives_the_engine_no_lock(self):
        self.stop.touch()
        proc = self.execute()
        _, err = proc.communicate(timeout=DEADLINE)
        self.assertEqual(0, proc.returncode, err)
        self.assertNotIn("engine.0", self.seen.read_text())
        self.assertFalse(self.locks.exists())


class TestScenarioSubprocessesSeeTheLimit(unittest.TestCase):

    def test_the_scenario_environment_carries_it(self):
        spec = importlib.util.spec_from_file_location(
            "slots_scenario_runner", REPO_ROOT / "verification" / "scenarios" / "runner.py")
        runner = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = runner
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(runner)
        wanted = {"BTAP_ENGINE_SLOTS": "4", "BTAP_SLOT_DIR": "/somewhere"}
        with mock.patch.dict(os.environ, wanted):
            env = runner.build_env({}, {})
        self.assertEqual(wanted, {k: env.get(k) for k in wanted})


@unittest.skipUnless(HAVE_XDIST, "needs pytest-xdist")
class TestParallelRunsTakeASlot(SlotCase):
    """The repository's own conftest.py, in real pytest runs."""

    QUICK = "tests/test_ci_image_pin.py"

    def pytest(self, *args, cwd=REPO_ROOT, **env):
        return self.spawn(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
            cwd=cwd, env=self.env(BTAP_SUITE_SLOTS="1", **env),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def finish(self, proc):
        out, err = proc.communicate(timeout=DEADLINE)
        self.assertEqual(0, proc.returncode, out + err)
        return out, err

    def test_a_parallel_run_waits_says_so_and_then_runs(self):
        with self.patched(BTAP_SUITE_SLOTS="1"), slots.slot(slots.SUITE):
            log = self.tmp / "stderr"
            with log.open("w") as stream:
                proc = self.spawn(
                    [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                     "-n", "2", self.QUICK],
                    cwd=REPO_ROOT, env=self.env(BTAP_SUITE_SLOTS="1"),
                    stdout=subprocess.PIPE, stderr=stream)
            self.until(lambda: "waiting for a parallel-test slot" in log.read_text(),
                       "the run reports that it is waiting")
            time.sleep(1)
            self.assertIsNone(proc.poll(), "the run did not wait")
        out, _ = proc.communicate(timeout=DEADLINE)
        self.assertEqual(0, proc.returncode, out + log.read_text())
        self.assertTrue(self.free("suite.0"))

    def test_a_serial_or_collect_only_run_never_waits(self):
        with self.patched(BTAP_SUITE_SLOTS="1"), slots.slot(slots.SUITE):
            for args in ((self.QUICK,), ("-n", "0", self.QUICK),
                         ("-n", "2", "--collect-only", self.QUICK)):
                with self.subTest(args=args):
                    self.finish(self.pytest(*args))

    def test_a_nested_parallel_run_uses_its_parents_slot(self):
        """One slot, held by the outer run, whose WORKER starts another
        parallel run. Without the marker the inner run waits for ever."""
        (self.tmp / "conftest.py").write_text((REPO_ROOT / "conftest.py").read_text())
        inner = self.tmp / "inner"
        inner.mkdir()
        (inner / "conftest.py").write_text((REPO_ROOT / "conftest.py").read_text())
        (inner / "test_inner.py").write_text("def test_ok():\n    pass\n")
        (self.tmp / "test_outer.py").write_text(textwrap.dedent(f"""
            import fcntl, os, subprocess, sys
            def test_nested():
                fd = os.open({str(self.locks / "suite.0")!r}, os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    raise AssertionError("the outer run holds no slot")
                subprocess.run([sys.executable, "-m", "pytest", "-q", "-n", "2",
                                "-p", "no:cacheprovider", "test_inner.py"],
                               cwd={str(inner)!r}, check=True, timeout=30)
        """))
        self.finish(self.pytest("-n", "2", "test_outer.py", cwd=self.tmp))
        self.assertTrue(self.free("suite.0"))


class TestWorkersNeverTakeASlot(unittest.TestCase):
    """Directly, because a real worker also inherits the holder's marker,
    which hides a missing check."""

    def test_only_a_parallel_controller_qualifies(self):
        spec = importlib.util.spec_from_file_location(
            "slots_root_conftest", REPO_ROOT / "conftest.py")
        conftest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(conftest)
        parallel = {"dist": "load", "tx": ["popen"], "collectonly": False}

        def config(worker=False, **changes):
            found = types.SimpleNamespace(option=types.SimpleNamespace(**{**parallel, **changes}))
            if worker:
                found.workerinput = {}
            return found

        qualifies = conftest._is_parallel_controller
        self.assertTrue(qualifies(config()))
        self.assertFalse(qualifies(config(worker=True)))
        self.assertFalse(qualifies(config(dist="no")))
        self.assertFalse(qualifies(config(tx=[])))
        self.assertFalse(qualifies(config(collectonly=True)))


class TestWhereTheLimitsAreSet(unittest.TestCase):

    def test_the_devcontainer_sets_them_and_CI_does_not(self):
        devcontainer = (REPO_ROOT / ".devcontainer" / "devcontainer.json").read_text("utf-8")
        for variable in slots.VARIABLES.values():
            self.assertRegex(devcontainer, rf'"{variable}": "(auto|[1-9]\d*)"')
            for workflow in (REPO_ROOT / ".github" / "workflows").glob("*.yml"):
                with self.subTest(variable=variable, workflow=workflow.name):
                    self.assertNotIn(variable, workflow.read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
