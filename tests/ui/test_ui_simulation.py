from __future__ import annotations

import io
import json
import threading
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from btap.ui.server import create_app
from btap.ui_simulation import MAX_ACTIVE_SIMULATIONS, SimulationJobs


class _Sessions:
    def __init__(self):
        self.owners = {"model-1": "alice", "model-2": "bob"}

    def require_owner(self, session_id, owner):
        if self.owners.get(session_id) != owner:
            raise ValueError("Unknown or expired model session")

    def snapshot(self, session_id):
        if session_id not in self.owners:
            raise ValueError("Unknown or expired model session")
        return session_id.encode(), 7

    @staticmethod
    def _load(snapshot):
        return SimpleNamespace(snapshot=snapshot)


def _wait_for(jobs, job_id, status):
    deadline = time.monotonic() + 5
    result = None
    while time.monotonic() < deadline:
        result = jobs.get_job(job_id, "alice")
        if result["status"] == status:
            return result
        time.sleep(0.01)
    raise AssertionError(f"job did not reach {status}: {result}")


def _request(app, method, path, payload=None, *, principal=None):
    body = b"" if payload is None else json.dumps(payload).encode()
    target = urlsplit(path)
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": target.path,
        "QUERY_STRING": target.query,
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": "application/json",
        "wsgi.input": io.BytesIO(body),
        "REMOTE_ADDR": "127.0.0.1",
    }
    if principal is not None:
        environ["HTTP_X_FORWARDED_EMAIL"] = principal
    captured = {}

    def start_response(status, headers):
        captured["status"] = status

    response = b"".join(app(environ, start_response))
    return captured["status"], json.loads(response)


class TestSimulationJobs(unittest.TestCase):
    def setUp(self):
        self.sessions = _Sessions()
        self.jobs = SimulationJobs(
            self.sessions,
            runner=lambda *_args, **_kwargs: SimpleNamespace(
                clean=True,
                energy={"total_site_kwh": 123.0},
                unmet_hours={"heating": 0.0, "cooling": 0.0},
            ),
        )
        self.addCleanup(self.jobs.shutdown)

    def test_successful_run_is_reported_with_flat_status_contract(self):
        queued = self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        self.assertEqual(queued["status"], "queued")
        result = _wait_for(self.jobs, queued["job_id"], "succeeded")
        self.assertEqual(result["progress"], 100)
        self.assertNotIn("error", result)

    def test_run_settings_are_applied_to_the_snapshot_and_forwarded_as_run_period(self):
        settings = {
            "start_month": 2,
            "start_day": 3,
            "end_month": 2,
            "end_day": 9,
            "timesteps_per_hour": 4,
        }
        call = {}

        def runner(_model, **kwargs):
            call.update(kwargs)
            return SimpleNamespace(clean=True, energy={}, unmet_hours={})

        self.jobs._runner = runner
        with patch("btap.ui_simulation.update_simulation_settings") as update:
            queued = self.jobs.submit(
                "model-1",
                {"model_id": "model-1", "settings": settings},
                "alice",
            )
            result = _wait_for(self.jobs, queued["job_id"], "succeeded")
        update.assert_called_once()
        self.assertEqual(call["run_period"], {
            "begin_month": 2,
            "begin_day": 3,
            "end_month": 2,
            "end_day": 9,
        })
        self.assertEqual(result["status"], "succeeded")

    def test_runner_exception_and_unclean_result_never_report_success(self):
        self.jobs._runner = lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("engine failed")
        )
        failed = self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        result = _wait_for(self.jobs, failed["job_id"], "failed")
        self.assertIn("engine failed", result["error"])

        self.jobs._runner = lambda *_args, **_kwargs: SimpleNamespace(
            clean=False, energy=None, unmet_hours=None
        )
        unclean = self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        result = _wait_for(self.jobs, unclean["job_id"], "failed")
        self.assertIn("clean simulation", result["error"])
        self.assertNotEqual(result["status"], "succeeded")

    def test_cancel_during_runner_call_wins_over_a_successful_return(self):
        started = threading.Event()
        release = threading.Event()

        def blocked_runner(*_args, **_kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return SimpleNamespace(clean=True, energy={}, unmet_hours={})

        self.jobs._runner = blocked_runner
        queued = self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        self.assertTrue(started.wait(5))
        cancelling = self.jobs.cancel(queued["job_id"], "alice")
        self.assertEqual(cancelling["status"], "cancelling")
        release.set()
        result = _wait_for(self.jobs, queued["job_id"], "cancelled")
        self.assertLess(result["progress"], 100)

    def test_queue_is_bounded_and_queued_cancel_is_terminal(self):
        started = threading.Event()
        release = threading.Event()

        def blocked_runner(*_args, **_kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return SimpleNamespace(clean=True, energy={}, unmet_hours={})

        self.jobs._runner = blocked_runner
        first = self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        self.assertTrue(started.wait(5))
        second = self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        self.assertEqual(MAX_ACTIVE_SIMULATIONS, 2)
        with self.assertRaisesRegex(ValueError, "queue is full"):
            self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        cancelled = self.jobs.cancel(second["job_id"], "alice")
        self.assertEqual(cancelled["status"], "cancelled")
        release.set()
        self.assertEqual(_wait_for(self.jobs, first["job_id"], "succeeded")["progress"], 100)

    def test_session_owner_is_enforced_for_submit_status_and_cancel(self):
        with self.assertRaisesRegex(ValueError, "Unknown or expired"):
            self.jobs.submit("model-1", {"model_id": "model-1"}, "bob")
        queued = self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        with self.assertRaisesRegex(ValueError, "does not exist"):
            self.jobs.get_job(queued["job_id"], "bob")
        with self.assertRaisesRegex(ValueError, "does not exist"):
            self.jobs.cancel(queued["job_id"], "bob")

    def test_server_routes_submit_poll_and_cancel_without_compliance(self):
        self.sessions.owners["model-1"] = None
        app = create_app(self.sessions, simulation_authoring=self.jobs)
        status, created = _request(
            app, "POST", "/api/simulations", {"model_id": "model-1"},
            principal="alice",
        )
        self.assertEqual(status, "202 Accepted")
        self.assertEqual(set(created), {"job_id", "status", "progress", "message"})
        self.assertIn("job_id", created)
        status, polled = _request(
            app, "GET", f"/api/simulations/{created['job_id']}",
            principal="alice",
        )
        self.assertEqual(status, "200 OK")
        self.assertEqual(polled["job_id"], created["job_id"])
        status, cancelled = _request(
            app, "POST", f"/api/simulations/{created['job_id']}/cancel",
            principal="alice",
        )
        self.assertEqual(status, "200 OK")
        self.assertIn(cancelled["status"], {"cancelling", "cancelled", "succeeded"})

    def test_invalid_payload_and_unknown_model_are_rejected(self):
        app = create_app(self.sessions, simulation_authoring=self.jobs)
        status, error = _request(
            app, "POST", "/api/simulations", {"settings": {}}, principal="alice"
        )
        self.assertEqual(status, "400 Bad Request")
        self.assertIn("model_id", error["error"])
        status, error = _request(
            app, "POST", "/api/simulations",
            {"model_id": "model-1", "extra": True}, principal="alice",
        )
        self.assertEqual(status, "400 Bad Request")
        self.assertIn("only model_id and settings", error["error"])

    def test_job_identifiers_are_unique(self):
        first = self.jobs.submit("model-1", {"model_id": "model-1"}, "alice")
        second = self.jobs.submit("model-2", {"model_id": "model-2"}, "bob")
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertNotEqual(uuid.UUID(first["job_id"]), uuid.UUID(second["job_id"]))
