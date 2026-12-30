"""The plant-pair sweep's uploads and result fetches run CONCURRENTLY (#304).

Measured 2026-12-01 on the #290 sweep: 2,177 serial uploads (~0.5 s each)
and result fetches (~1.2 s each, two requests) were about 65 of a 76-minute
remote phase, against ~8 minutes of simulation. `--transfers` runs them on a
bounded thread pool. These tests pin the properties that make that safe:

- transfers really overlap (and `--transfers 1` is the old serial path);
- only the MAIN thread mutates or saves the state, so a crash mid-phase
  resumes exactly as before;
- a failed transfer is reported and left for the re-run, never recorded;
- results stream in while later bulks still poll.

The fakes below stand in for the HTTP transport only; they return the
result-file LIST shape the live service returns (see
`btap.simulation.backends._result_files`). The real service was exercised by
a limited live sweep when this landed (PR body).
"""

import importlib.util
import pathlib
import sys
import tempfile
import threading
import time
import unittest

from tests.support import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "simulate_plant_pairs.py"
CLEAN_ERR = ("   ************* EnergyPlus Completed Successfully-- 0 Warning; "
             "0 Severe Errors; Elapsed Time=00hr 00min  1.00sec\n")


def _load_script():
    spec = importlib.util.spec_from_file_location("plant_pair_sweep_transfers", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["plant_pair_sweep_transfers"] = module
    spec.loader.exec_module(module)
    return module


SWEEP = _load_script()


class FakeState:
    """Records which thread mutated or saved it."""

    def __init__(self, pairs):
        # The weather upload happens once, before any model; already done here.
        self.data = {"pairs": pairs, "bulks": {}, "weather_s3_key": "weather"}
        self.save_threads = set()

    @property
    def pairs(self):
        return self.data["pairs"]

    def save(self):
        self.save_threads.add(threading.current_thread().name)


class FakeTransport:
    def __init__(self, delay, fail=()):
        self.delay = delay
        self.fail = set(fail)
        self.lock = threading.Lock()
        self.in_flight = 0
        self.peak = 0

    def _enter(self):
        with self.lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
        time.sleep(self.delay)
        with self.lock:
            self.in_flight -= 1

    def get_json(self, url):
        job = url.rsplit("/", 2)[-2]
        self._enter()
        if job in self.fail:
            raise ConnectionError(f"boom {job}")
        # The live service's LIST shape.
        return {"files": [{"name": "eplusout.err", "download_url": f"https://x/{job}.err"}]}

    def get_bytes(self, url):
        """Each job's .err is DISTINCT, so a verdict that lands on the wrong
        pair is visible: even-numbered jobs are clean, odd ones carry a Severe
        naming the job."""
        job = url.rsplit("/", 1)[-1].removesuffix(".err")
        self._enter()
        if int(job[1:]) % 2:
            return (f"   ** Severe  ** job {job} failed\n" + CLEAN_ERR.replace(
                "0 Severe Errors", "1 Severe Errors")).encode()
        return CLEAN_ERR.encode()


class FakeRemote:
    _endpoint = "https://sim"

    def __init__(self, transport, upload_fail=()):
        self._transport = transport
        self.upload_fail = set(upload_fail)

    def _with_retry(self, _label, call):
        return call()

    def _upload(self, payload, _name):
        self._transport._enter()
        key = payload.decode()
        if key in self.upload_fail:
            raise ConnectionError(f"upload {key}")
        return f"model-{key}"


def _pairs(tmp, n, **fields):
    """n pairs, each with a real IDF file; a callable field value is called
    with the pair's index."""
    out = {}
    for i in range(n):
        idf = pathlib.Path(tmp) / f"p{i}.idf"
        idf.write_text(f"p{i}")
        out[f"p{i}"] = {"idf": str(idf),
                        **{k: (v(i) if callable(v) else v) for k, v in fields.items()}}
    return out


class TestTransfersRunConcurrently(unittest.TestCase):

    def test_uploads_overlap_and_only_the_main_thread_saves(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = FakeState(_pairs(tmp, 24))
            transport = FakeTransport(delay=0.05)
            started = time.time()
            SWEEP.upload_phase(state, FakeRemote(transport), transfers=8)
            elapsed = time.time() - started
            self.assertGreater(transport.peak, 1, "uploads never overlapped")
            self.assertLessEqual(transport.peak, 8, "the pool exceeded --transfers")
            self.assertLess(elapsed, 24 * 0.05 * 0.6,
                            "24 x 50 ms uploads at 8-wide should take well under serial time")
            self.assertEqual({p: e["model_id"] for p, e in state.pairs.items()},
                             {f"p{i}": f"model-p{i}" for i in range(24)})
            self.assertEqual(state.save_threads, {threading.main_thread().name},
                             "state was saved from a worker thread")

    def test_one_transfer_is_the_old_serial_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = FakeState(_pairs(tmp, 6))
            transport = FakeTransport(delay=0.01)
            SWEEP.upload_phase(state, FakeRemote(transport), transfers=1)
            self.assertEqual(transport.peak, 1)

    def test_a_failed_upload_is_left_for_the_rerun_and_the_rest_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = FakeState(_pairs(tmp, 10))
            remote = FakeRemote(FakeTransport(delay=0), upload_fail={"p3", "p7"})
            with self.assertRaises(SystemExit) as raised:
                SWEEP.upload_phase(state, remote, transfers=4)
            self.assertIn("2 upload(s) failed", str(raised.exception))
            missing = sorted(p for p, e in state.pairs.items() if "model_id" not in e)
            self.assertEqual(missing, ["p3", "p7"])
            # The re-run uploads only what is missing.
            SWEEP.upload_phase(state, FakeRemote(FakeTransport(delay=0)), transfers=4)
            self.assertTrue(all("model_id" in e for e in state.pairs.values()))


class TestResultsPhase(unittest.TestCase):

    def _state(self, tmp, n):
        return FakeState(_pairs(tmp, n, job_id=lambda i: f"j{i}",
                                remote_status="completed"))

    def test_parallel_and_serial_record_the_same_verdicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = self._state(tmp, 12)
            SWEEP.results_phase(a, FakeRemote(FakeTransport(delay=0.01)), transfers=8)
        with tempfile.TemporaryDirectory() as tmp:
            b = self._state(tmp, 12)
            SWEEP.results_phase(b, FakeRemote(FakeTransport(delay=0.01)), transfers=1)
        self.assertEqual({p: e["verdict"] for p, e in a.pairs.items()},
                         {p: e["verdict"] for p, e in b.pairs.items()})
        # Pair p<i> was given job j<i>: its verdict must be THAT job's.
        for pid, entry in a.pairs.items():
            want_ok = int(pid[1:]) % 2 == 0
            self.assertEqual(want_ok, entry["verdict"]["status"] == "ok",
                             f"{pid} got another job's verdict: {entry['verdict']}")
            if not want_ok:
                self.assertIn(f"job j{pid[1:]}", entry["verdict"].get("detail", ""),
                              f"{pid}'s detail names another job")

    def test_fetches_overlap_and_the_spent_idf_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._state(tmp, 16)
            transport = FakeTransport(delay=0.03)
            SWEEP.results_phase(state, FakeRemote(transport), transfers=8)
            self.assertGreater(transport.peak, 1)
            self.assertFalse(any(pathlib.Path(e["idf"]).exists() for e in state.pairs.values()))
            self.assertEqual(state.save_threads, {threading.main_thread().name})

    def test_a_failed_read_records_no_verdict_and_is_fetched_next_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._state(tmp, 8)
            SWEEP.results_phase(state, FakeRemote(FakeTransport(delay=0, fail={"j2"})),
                                transfers=4)
            self.assertNotIn("verdict", state.pairs["p2"])
            self.assertTrue(pathlib.Path(state.pairs["p2"]["idf"]).exists(),
                            "an unread pair must keep its IDF")
            SWEEP.results_phase(state, FakeRemote(FakeTransport(delay=0)), transfers=4)
            self.assertEqual(state.pairs["p2"]["verdict"]["status"], "ok")   # j2: even, clean

    def test_unfinished_jobs_are_not_fetched(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._state(tmp, 3)
            state.pairs["p1"]["remote_status"] = "running"
            SWEEP.results_phase(state, FakeRemote(FakeTransport(delay=0)), transfers=4)
            self.assertNotIn("verdict", state.pairs["p1"])
            self.assertIn("verdict", state.pairs["p0"])


class TestResultsStreamDuringThePoll(unittest.TestCase):

    def test_poll_calls_fetch_on_every_tick(self):
        """Bulk A finishes on the first poll round, bulk B on the second: A's
        results must be fetched BEFORE B is done, not after the last bulk.
        The service clock advances on the POLL (each read of bulk B), never
        inside fetch, so dropping the fetch fails here instead of hanging."""
        state = FakeState({"a": {"model_id": "ma"}, "b": {"model_id": "mb"}})
        state.data["bulks"] = {"A": {"pairs": ["a"]}, "B": {"pairs": ["b"]}}
        reads_of_b = {"n": 0}

        class Client:
            def call(self, _tool, args):
                if args["bulk_id"] == "A":
                    return {"jobs": [{"model_id": "ma", "job_id": "ja", "status": "completed"}]}
                reads_of_b["n"] += 1
                if reads_of_b["n"] > 10:
                    raise AssertionError("poll never settled")   # fail, don't hang
                status = "completed" if reads_of_b["n"] >= 2 else "running"
                return {"jobs": [{"model_id": "mb", "job_id": "jb", "status": status}]}

        b_open_at_fetch = []
        SWEEP.poll_phase(state, Client(), interval=0,
                         fetch=lambda: b_open_at_fetch.append(
                             not state.data["bulks"]["B"].get("done")))
        self.assertTrue(b_open_at_fetch and b_open_at_fetch[0],
                        "no fetch ran while bulk B was still open: results "
                        "wait for the last bulk")


class TestTheEnvFile(unittest.TestCase):
    def test_the_named_file_overrides_a_stale_exported_value(self):
        import os
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            env_file = pathlib.Path(tmp) / ".env"
            env_file.write_text("# comment\nexport SWEEP_TEST_KEY='fresh'\n",
                                encoding="utf-8")
            with mock.patch.dict(os.environ, {"SWEEP_TEST_KEY": "stale"}):
                SWEEP._load_env_file(env_file)
                self.assertEqual("fresh", os.environ["SWEEP_TEST_KEY"])

    def test_a_value_derived_from_an_earlier_line_expands(self):
        import os
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            env_file = pathlib.Path(tmp) / ".env"
            env_file.write_text(
                "SWEEP_TEST_BASE=https://example.test/prod\n"
                'SWEEP_TEST_ENDPOINT="${SWEEP_TEST_BASE}/simulation/api"\n'
                "SWEEP_TEST_LITERAL='${SWEEP_TEST_BASE}'\n",
                encoding="utf-8")
            with mock.patch.dict(os.environ, {}):
                SWEEP._load_env_file(env_file)
                self.assertEqual("https://example.test/prod/simulation/api",
                                 os.environ["SWEEP_TEST_ENDPOINT"])
                self.assertEqual("${SWEEP_TEST_BASE}", os.environ["SWEEP_TEST_LITERAL"])


if __name__ == "__main__":
    unittest.main()
