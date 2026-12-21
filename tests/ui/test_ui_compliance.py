from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from wsgiref.util import setup_testing_defaults

from btap.ui.server import create_app
from btap.ui_compliance import ComplianceJobs


class _Optional:
    def __init__(self, value=None):
        self.value = value

    def is_initialized(self):
        return self.value is not None

    def get(self):
        if self.value is None:
            raise ValueError("optional is empty")
        return self.value


class _Object:
    def __init__(self, name, handle=None):
        self._name = name
        self._handle = handle or str(uuid.uuid4())

    def nameString(self):
        return self._name

    def handle(self):
        return self._handle


class _Space(_Object):
    def partofTotalFloorArea(self):
        return True

    def spaceType(self):
        return _Optional(_Object("Unresolved SpaceType"))


class _Zone(_Object):
    def thermostatSetpointDualSetpoint(self):
        return _Optional()


class _Model:
    def __init__(self):
        self.building = _Object("Building")
        self.zone = _Zone("Zone without thermostat")
        self.space = _Space("Unresolved space")
        self.surface = _Object("Ground floor")

    def getModelObjects(self):
        return []

    def getBuilding(self):
        return self.building

    def getThermalZones(self):
        return [self.zone]

    def getSpaces(self):
        return [self.space]

    def getSurfaces(self):
        return [self.surface]


class _Sessions:
    def __init__(self, session_ids=("session-1",)):
        self.live = set(session_ids)
        self.revisions = {session_id: 0 for session_id in session_ids}

    def get(self, session_id):
        if session_id not in self.live:
            raise ValueError("Unknown model session")
        return SimpleNamespace(id=session_id)

    def require_owner(self, session_id, _owner):
        self.get(session_id)

    def snapshot(self, session_id):
        self.get(session_id)
        return f"snapshot:{session_id}".encode(), self.revisions[session_id]

    def _load(self, _snapshot):
        return _Model()

    def delete(self, session_id):
        self.live.discard(session_id)


class _FakeProcess:
    def __init__(self, argv, **_kwargs):
        self.argv = argv
        self.returncode = None
        self.pid = 1

    def communicate(self):
        output = Path(self.argv[self.argv.index("--out") + 1])
        output.mkdir(parents=True)
        (output / "report.json").write_text(
            json.dumps({"compliant": True, "compliance_determination": "code"}),
            encoding="utf-8",
        )
        (output / "audit.json").write_text("[]", encoding="utf-8")
        self.returncode = 0
        return '{"compliant": true}', ""

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


class _BlockingProcess(_FakeProcess):
    def __init__(self, argv, started, release, **kwargs):
        super().__init__(argv, **kwargs)
        self.started = started
        self.release = release

    def communicate(self):
        self.started.set()
        if not self.release.wait(5):
            raise TimeoutError("test process was not released")
        return super().communicate()


def _wait_for_job(jobs, session_id, job_id, state):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = jobs.get_job(session_id, job_id)
        if result["state"] == state:
            return result
        time.sleep(0.01)
    raise AssertionError(f"job did not reach {state}: {result}")


class TestComplianceJobs(unittest.TestCase):
    def setUp(self):
        self.sessions = _Sessions(("session-1", "session-2", "session-3"))
        self.jobs = ComplianceJobs(self.sessions, popen_factory=_FakeProcess)
        self.addCleanup(self.jobs.shutdown)
        for session_id in self.sessions.live:
            self.jobs.upload_weather(
                session_id,
                "epw",
                b"LOCATION,Test,Province,Canada,TMY,1,45,-75,-5,100\n",
            )
            self.jobs.upload_weather(session_id, "ddy", b"DESIGNDAY,Test;\n")

    def _pass_preflight(self, session_id):
        audit = SimpleNamespace(entries=[])
        result = SimpleNamespace(report={"warnings": []}, audit=audit)
        with (
            patch("btap.simulation.runner.attach_weather"),
            patch("btap.ui_compliance.performance_compliance", return_value=result) as run,
        ):
            response = self.jobs.preflight(session_id, {"code": "necb2020"})
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["simulate"], "none")
        self.assertTrue(response["passed"])
        return response

    def test_preflight_is_required_for_exact_model_and_options_before_queueing(self):
        with self.assertRaisesRegex(ValueError, "Run and pass preflight"):
            self.jobs.submit("session-1", {"code": "necb2020"})
        self._pass_preflight("session-1")
        self.sessions.revisions["session-1"] += 1
        with self.assertRaisesRegex(ValueError, "Run and pass preflight"):
            self.jobs.submit("session-1", {"code": "necb2020"})
        self._pass_preflight("session-1")

        process_calls = []

        def popen(argv, **kwargs):
            process_calls.append((argv, kwargs))
            return _FakeProcess(argv, **kwargs)

        self.jobs._popen_factory = popen
        queued = self.jobs.submit("session-1", {"code": "necb2020"})
        complete = _wait_for_job(self.jobs, "session-1", queued["job_id"], "completed")
        self.assertEqual(complete["exit_code"], 0)
        self.assertTrue(complete["report"]["compliant"])
        argv, _ = process_calls[0]
        self.assertIn("--simulate", argv)
        self.assertEqual(argv[argv.index("--simulate") + 1], "annual")

    def test_subprocess_failure_is_exposed_as_a_failed_job(self):
        self._pass_preflight("session-1")

        class FailedProcess(_FakeProcess):
            def communicate(self):
                self.returncode = 4
                return "", "EnergyPlus failed"

        self.jobs._popen_factory = FailedProcess
        queued = self.jobs.submit("session-1", {"code": "necb2020"})
        failed = _wait_for_job(self.jobs, "session-1", queued["job_id"], "failed")
        self.assertIn("EnergyPlus failed", failed["error"])
        self.assertEqual(failed["exit_code"], 4)

    def test_preflight_remediation_maps_all_four_gates_to_catalog_forms(self):
        model = _Model()
        schemas = {
            "Building": ["Standards Number of Above Ground Stories", "Name"],
            "ThermalZone": ["Thermostat Name", "Name"],
            "Space": ["Space Type Name", "Name"],
            "Surface": ["Outside Boundary Condition", "Construction Name", "Name"],
            "SpaceType": ["Standards Building Type", "Standards Space Type", "Name"],
        }

        def get_type(object_type):
            return {"fields": [
                {"name": name, "editable": True} for name in schemas[object_type]
            ]}

        with patch("btap.ui_compliance.get_object_type", side_effect=get_type):
            cases = [
                (
                    "ABOVE-GROUND STOREY COUNT is undeterminable",
                    [],
                    "Building",
                    "Standards Number of Above Ground Stories",
                ),
                (
                    "NO thermal zone carries a thermostat",
                    [],
                    "ThermalZone",
                    "Thermostat Name",
                ),
                (
                    "space type(s) do not resolve",
                    [{"target": "Space: Unresolved space", "action": "UNRESOLVABLE"}],
                    "Space",
                    "Space Type Name",
                ),
                (
                    "ground preparation refused",
                    [{
                        "inputs": {
                            "reason": "ground_input_defect",
                            "surfaces": [{"floor": "Ground floor"}],
                        },
                    }],
                    "Surface",
                    "Construction Name",
                ),
            ]
            for message, audit, object_type, field in cases:
                with self.subTest(message=message):
                    issues = self.jobs._preflight_issues(model, message, audit)
                    self.assertTrue(issues)
                    linked = [
                        obj for issue in issues for obj in issue["objects"]
                    ]
                    self.assertTrue(
                        any(
                            obj["object_type"] == object_type and field in obj["fields"]
                            for obj in linked
                        ),
                        linked,
                    )
                    if object_type == "Space":
                        self.assertTrue(
                            any(
                                obj["object_type"] == "SpaceType"
                                and "Standards Space Type" in obj["fields"]
                                for obj in linked
                            ),
                            linked,
                        )

    def test_preflight_refusal_returns_a_remediation_issue_without_running_engine(self):
        from btap.codes.compliance import PreflightError

        with (
            patch("btap.simulation.runner.attach_weather"),
            patch(
                "btap.ui_compliance.performance_compliance",
                side_effect=PreflightError(
                    "input model cannot determine its ABOVE-GROUND STOREY COUNT"
                ),
            ) as run,
            patch.object(self.jobs, "_read_audit", return_value=[]),
            patch.object(self.jobs, "_preflight_issues", return_value=[{"id": "storeys"}]),
        ):
            result = self.jobs.preflight("session-1", {"code": "necb2020"})
        self.assertFalse(result["passed"])
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["issues"], [{"id": "storeys"}])
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["simulate"], "none")

    def test_duplicate_jobs_are_coalesced_and_queue_saturation_is_reported(self):
        self._pass_preflight("session-1")
        self._pass_preflight("session-2")
        self._pass_preflight("session-3")
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        self.jobs._popen_factory = lambda argv, **kwargs: _BlockingProcess(
            argv, started, release, **kwargs
        )
        first = self.jobs.submit("session-1", {"code": "necb2020"})
        self.assertTrue(started.wait(5))
        duplicate = self.jobs.submit("session-1", {"code": "necb2020"})
        self.assertEqual(first["job_id"], duplicate["job_id"])
        self.assertTrue(duplicate["deduplicated"])
        second = self.jobs.submit("session-2", {"code": "necb2020"})
        with self.assertRaisesRegex(ValueError, "queue is full"):
            self.jobs.submit("session-3", {"code": "necb2020"})
        cancelled = self.jobs.cancel("session-2", second["job_id"])
        self.assertEqual(cancelled["state"], "cancelled")
        third = self.jobs.submit("session-3", {"code": "necb2020"})
        self.assertEqual(
            self.jobs.cancel("session-3", third["job_id"])["state"], "cancelled"
        )
        release.set()
        self.assertEqual(
            _wait_for_job(self.jobs, "session-1", first["job_id"], "completed")["state"],
            "completed",
        )


def _request(app, method, path, body=b"", content_type="application/json"):
    environ = {}
    setup_testing_defaults(environ)
    environ.update({
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": content_type,
        "wsgi.input": io.BytesIO(body),
        "REMOTE_ADDR": "127.0.0.1",
    })
    result = {}

    def start_response(status, headers):
        result["status"] = status
        result["headers"] = dict(headers)

    response = b"".join(app(environ, start_response))
    return result, response


class TestComplianceRoutes(unittest.TestCase):
    def test_server_main_uses_external_factory_and_shuts_down_compliance(self):
        from btap.ui.server import main

        class FakeServer:
            server_port = 8765

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def serve_forever(self):
                return None

        service = SimpleNamespace(shutdown=Mock())
        factory = Mock(return_value=service)
        with patch("btap.ui.server.make_server", return_value=FakeServer()):
            self.assertEqual(main(["--port", "0"], compliance_factory=factory), 0)
        factory.assert_called_once()
        service.shutdown.assert_called_once()

    def test_http_callsite_runs_preflight_then_queues_the_stubbed_cli(self):
        session_id = str(uuid.uuid4())
        sessions = _Sessions((session_id,))
        compliance = ComplianceJobs(sessions, popen_factory=_FakeProcess)
        self.addCleanup(compliance.shutdown)
        compliance.upload_weather(
            session_id,
            "epw",
            b"LOCATION,Test,Province,Canada,TMY,1,45,-75,-5,100\n",
        )
        compliance.upload_weather(session_id, "ddy", b"DESIGNDAY,Test;\n")
        app = create_app(sessions, compliance_authoring=compliance)

        with (
            patch("btap.simulation.runner.attach_weather"),
            patch(
                "btap.ui_compliance.performance_compliance",
                return_value=SimpleNamespace(
                    report={"warnings": []},
                    audit=SimpleNamespace(entries=[]),
                ),
            ) as run,
        ):
            result, body = _request(
                app,
                "POST",
                f"/api/models/{session_id}/compliance/preflight",
                b'{"code":"necb2020"}',
            )
        self.assertTrue(result["status"].startswith("200"), body)
        self.assertTrue(json.loads(body)["passed"])
        self.assertEqual(run.call_args.kwargs["simulate"], "none")

        result, body = _request(
            app,
            "POST",
            f"/api/models/{session_id}/compliance/jobs",
            b'{"code":"necb2020"}',
        )
        self.assertTrue(result["status"].startswith("202"), body)
        job_id = json.loads(body)["job_id"]
        completed = _wait_for_job(compliance, session_id, job_id, "completed")
        result, body = _request(
            app,
            "GET",
            f"/api/models/{session_id}/compliance/jobs/{job_id}",
        )
        self.assertTrue(result["status"].startswith("200"), body)
        self.assertEqual(json.loads(body)["report"], completed["report"])

    def test_weather_preflight_queue_poll_cancel_and_session_cleanup(self):
        session_id = str(uuid.uuid4())
        job_id = str(uuid.uuid4())

        class Adapter:
            def __init__(self):
                self.removed = []

            def weather_status(self, _session_id):
                return {"ready": True}

            def upload_weather(self, _session_id, kind, content):
                return {"type": kind, "bytes": len(content), "ready": True}

            def preflight(self, _session_id, payload):
                return {"passed": payload["code"] == "necb2020"}

            def submit(self, _session_id, _payload):
                return {"job_id": job_id, "state": "queued"}

            def get_job(self, _session_id, _job_id):
                return {"job_id": job_id, "state": "completed"}

            def cancel(self, _session_id, _job_id):
                return {"job_id": job_id, "state": "cancelled"}

            def remove_session(self, removed_session):
                self.removed.append(removed_session)

        class Sessions:
            def require_owner(self, _session_id, _owner):
                return None

            def delete(self, _session_id):
                return None

        adapter = Adapter()
        app = create_app(Sessions(), compliance_authoring=adapter)
        root = f"/api/models/{session_id}/compliance"
        result, body = _request(app, "GET", f"{root}/weather/epw")
        self.assertTrue(result["status"].startswith("200"))
        self.assertTrue(json.loads(body)["ready"])
        result, body = _request(
            app, "PUT", f"{root}/weather/ddy", b"weather", "application/octet-stream"
        )
        self.assertTrue(result["status"].startswith("200"))
        self.assertEqual(json.loads(body)["type"], "ddy")
        result, body = _request(
            app, "POST", f"{root}/preflight", b'{"code":"necb2020"}'
        )
        self.assertTrue(result["status"].startswith("200"))
        self.assertTrue(json.loads(body)["passed"])
        result, body = _request(app, "POST", f"{root}/jobs", b'{"code":"necb2020"}')
        self.assertTrue(result["status"].startswith("202"))
        self.assertEqual(json.loads(body)["state"], "queued")
        job_path = f"{root}/jobs/{job_id}"
        self.assertEqual(
            json.loads(_request(app, "GET", job_path)[1])["state"], "completed"
        )
        self.assertEqual(
            json.loads(_request(app, "DELETE", job_path)[1])["state"], "cancelled"
        )
        _request(app, "DELETE", f"/api/models/{session_id}")
        self.assertEqual(adapter.removed, [session_id])


@unittest.skipUnless(
    os.environ.get("BTAP_UI_COMPLIANCE_VERIFY") == "1",
    "real compliance subprocess runs only in the serialized verify lane",
)
class TestComplianceEngineIntegration(unittest.TestCase):
    def test_refused_model_can_pass_preflight_and_complete_report(self):
        import openstudio

        from btap.ui.models import ModelSessions
        from tests.necb.support import DDY, EPW, compliance_fixture

        model = compliance_fixture()
        for story in model.getBuildingStorys():
            story.remove()
        model.getBuilding().resetStandardsNumberOfAboveGroundStories()

        sessions = ModelSessions()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "proposed.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            session = sessions.create(path.read_bytes())
            jobs = ComplianceJobs(sessions)
            self.addCleanup(jobs.shutdown)
            jobs.upload_weather(session.id, "epw", EPW.read_bytes())
            jobs.upload_weather(session.id, "ddy", DDY.read_bytes())

            refused = jobs.preflight(session.id, {"code": "necb2020"})
            self.assertEqual(refused["status"], "refused")
            self.assertEqual(refused["issues"][0]["id"], "storeys")

            options = {"code": "necb2020", "storeys": 1}
            passed = jobs.preflight(session.id, options)
            self.assertTrue(passed["passed"], passed)
            queued = jobs.submit(session.id, options)
            deadline = time.monotonic() + 600
            result = jobs.get_job(session.id, queued["job_id"])
            while result["state"] in {"queued", "running"}:
                if time.monotonic() >= deadline:
                    jobs.cancel(session.id, queued["job_id"])
                    self.fail("real compliance subprocess exceeded 10 minutes")
                time.sleep(1)
                result = jobs.get_job(session.id, queued["job_id"])

        self.assertEqual(result["state"], "completed", result)
        self.assertIn("compliance_determination", result["report"])
        self.assertTrue(result["report"].get("annual"))


if __name__ == "__main__":
    unittest.main()
