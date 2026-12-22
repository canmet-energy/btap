from __future__ import annotations

import io
import json
import os
import threading
import time
import unittest
import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from btap.ui.server import create_app
from btap.ui_simulation import (
    MAX_RETAINED_SIMULATIONS,
    MAX_SIMULATION_RESULT_BYTES,
    SimulationJobs,
)


class _Sessions:
    def __init__(self):
        self.owners = {
            str(uuid.uuid4()): "alice",
            str(uuid.uuid4()): "bob",
        }
        self.revisions = dict.fromkeys(self.owners, 7)

    def require_owner(self, session_id, owner):
        if self.owners.get(session_id) != owner:
            raise ValueError("Unknown or expired model session")

    def snapshot(self, session_id):
        if session_id not in self.owners:
            raise ValueError("Unknown or expired model session")
        return session_id.encode(), self.revisions[session_id]

    def get(self, session_id):
        return SimpleNamespace(revision=self.revisions[session_id])

    @staticmethod
    def _load(snapshot):
        return SimpleNamespace(snapshot=snapshot)


def _request(app, method, path, *, principal="alice"):
    target = urlsplit(path)
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": target.path,
        "QUERY_STRING": target.query,
        "CONTENT_LENGTH": "0",
        "CONTENT_TYPE": "application/json",
        "wsgi.input": io.BytesIO(),
        "REMOTE_ADDR": "127.0.0.1",
        "HTTP_X_BTAP_PROXY_TOKEN": "test-proxy-token",
        "HTTP_X_FORWARDED_EMAIL": principal,
    }
    captured = {}

    def start_response(status, _headers):
        captured["status"] = status

    response = b"".join(app(environ, start_response))
    return captured["status"], json.loads(response)


class TestSimulationResults(unittest.TestCase):
    def setUp(self):
        self.sessions = _Sessions()
        self.model_a, self.model_b = self.sessions.owners
        self.jobs = SimulationJobs(
            self.sessions,
            runner=lambda *_args, **_kwargs: SimpleNamespace(
                clean=True,
                energy={"total_site_kwh": 123.5, "end_uses_kwh": {"heating": 90.0}},
                unmet_hours={"heating": 1.25, "cooling": 0.0},
            ),
        )
        self.addCleanup(self.jobs.shutdown)
        self.env_patch = patch.dict(os.environ, {
            "BTAP_UI_AUTH_MODE": "proxy",
            "BTAP_UI_API_TOKEN": "test-proxy-token",
            "BTAP_UI_IDENTITY_HEADER": "X-Forwarded-Email",
        })
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        # The injected runner does not use a filesystem. Avoid creating a
        # scratch directory while exercising the queue lifecycle.
        self.temp_patch = patch(
            "btap.ui_simulation.tempfile.TemporaryDirectory",
            return_value=nullcontext("in-memory-run"),
        )
        self.temp_patch.start()
        self.addCleanup(self.temp_patch.stop)
        self.app = create_app(self.sessions, simulation_authoring=self.jobs)

    def _submit(self, model_id=None, owner="alice"):
        model_id = model_id or self.model_a
        return self.jobs.submit(model_id, {"model_id": model_id}, owner)

    def _wait_for(self, job_id, status, owner="alice"):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.jobs.get_job(job_id, owner)
            if job["status"] == status:
                return job
            time.sleep(0.005)
        self.fail(f"job did not reach {status}")

    def test_results_are_available_only_after_success_and_mark_stale_revisions(self):
        started = threading.Event()
        release = threading.Event()

        def runner(*_args, **_kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return SimpleNamespace(
                clean=True,
                energy={"total_site_kwh": 123.5},
                unmet_hours={"heating": 1.25, "cooling": 0.0},
            )

        self.jobs._runner = runner
        queued = self._submit()
        self.assertTrue(started.wait(5))
        status, unavailable = _request(
            self.app, "GET", f"/api/simulations/{queued['job_id']}/results"
        )
        self.assertEqual(status, "409 Conflict")
        self.assertEqual(unavailable["status"], "running")
        self.assertIn("running", unavailable["error"])

        release.set()
        self._wait_for(queued["job_id"], "succeeded")
        self.sessions.revisions[self.model_a] += 1
        status, result = _request(
            self.app, "GET", f"/api/simulations/{queued['job_id']}/results"
        )
        self.assertEqual(status, "200 OK")
        self.assertEqual(result, {
            "job_id": queued["job_id"],
            "source_revision": 7,
            "current_revision": 8,
            "stale": True,
            "clean": True,
            "energy": {"total_site_kwh": 123.5},
            "unmet_hours": {"heating": 1.25, "cooling": 0.0},
        })

    def test_failed_and_cancelled_jobs_never_expose_results(self):
        self.jobs._runner = lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("engine failed")
        )
        failed = self._submit()
        self._wait_for(failed["job_id"], "failed")
        status, response = _request(
            self.app, "GET", f"/api/simulations/{failed['job_id']}/results"
        )
        self.assertEqual(status, "409 Conflict")
        self.assertEqual(response["status"], "failed")

        started = threading.Event()
        release = threading.Event()

        def blocked_runner(*_args, **_kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return SimpleNamespace(clean=True, energy={}, unmet_hours={})

        self.jobs._runner = blocked_runner
        active = self._submit()
        self.assertTrue(started.wait(5))
        queued = self._submit()
        self.jobs.cancel(queued["job_id"], "alice")
        status, response = _request(
            self.app, "GET", f"/api/simulations/{queued['job_id']}/results"
        )
        self.assertEqual(status, "409 Conflict")
        self.assertEqual(response["status"], "cancelled")
        release.set()
        self._wait_for(active["job_id"], "succeeded")

    def test_results_reject_foreign_owner_and_list_is_session_scoped_newest_first(self):
        first = self._submit()
        self._wait_for(first["job_id"], "succeeded")
        second = self._submit()
        self._wait_for(second["job_id"], "succeeded")
        other = self._submit(self.model_b, "bob")
        self._wait_for(other["job_id"], "succeeded", "bob")

        status, response = _request(
            self.app, "GET", f"/api/simulations/{first['job_id']}/results",
            principal="bob",
        )
        self.assertEqual(status, "400 Bad Request")
        self.assertIn("does not exist", response["error"])

        status, response = _request(
            self.app, "GET", f"/api/models/{self.model_a}/simulations"
        )
        self.assertEqual(status, "200 OK")
        self.assertEqual(
            [item["job_id"] for item in response["items"]],
            [second["job_id"], first["job_id"]],
        )
        self.assertTrue(all(
            item["source_revision"] == 7
            and item["status"] == "succeeded"
            and "created_at" in item
            for item in response["items"]
        ))

        status, response = _request(
            self.app, "GET", f"/api/models/{self.model_b}/simulations"
        )
        self.assertEqual(status, "400 Bad Request")
        self.assertEqual(response["error"], "Unknown or expired model session")
        self.assertEqual(
            [item["job_id"] for item in self.jobs.list_session(self.model_b, "bob")],
            [other["job_id"]],
        )

    def test_results_reject_non_json_or_oversized_runner_output(self):
        for energy in (
            {"bad": float("nan")},
            {"payload": "x" * MAX_SIMULATION_RESULT_BYTES},
        ):
            with self.subTest(energy_size=len(str(energy))):
                self.jobs._runner = lambda *_, result_energy=energy, **__: SimpleNamespace(
                    clean=True, energy=result_energy, unmet_hours={}
                )
                invalid = self._submit()
                self._wait_for(invalid["job_id"], "failed")
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    self.jobs.get_results(invalid["job_id"], "alice")

    def test_pruning_removes_old_results_from_retained_jobs(self):
        created = []
        for _ in range(MAX_RETAINED_SIMULATIONS + 1):
            job = self._submit()
            created.append(job["job_id"])
            self._wait_for(job["job_id"], "succeeded")

        self.assertNotIn(created[0], self.jobs._jobs)
        with self.assertRaisesRegex(ValueError, "does not exist"):
            self.jobs.get_results(created[0], "alice")


if __name__ == "__main__":
    unittest.main()
