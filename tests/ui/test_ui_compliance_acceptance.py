from __future__ import annotations

import io
import json
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

from btap.ui.models import ModelSessions
from btap.ui.server import create_app
from btap.ui_compliance import ComplianceJobs


def _request(app, method, path, payload=None, *, content_type="application/json"):
    body = b"" if payload is None else (
        payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    )
    environ = {}
    setup_testing_defaults(environ)
    environ.update({
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": content_type,
        "wsgi.input": io.BytesIO(body),
        "REMOTE_ADDR": str(uuid.uuid4()),
    })
    response = {}

    def start_response(status, headers):
        response["status"] = status

    result = b"".join(app(environ, start_response))
    return int(response["status"].split()[0]), result


class _CLIProcess:
    def __init__(self, argv, calls, audit_target, **_kwargs):
        self.argv = argv
        self.calls = calls
        self.audit_target = audit_target
        self.returncode = None
        self.calls.append(self.argv)

    def communicate(self):
        output = self.argv[self.argv.index("--out") + 1]
        run_dir = Path(output)
        run_dir.mkdir(parents=True)
        (run_dir / "report.json").write_text(
            json.dumps({
                "compliant": True,
                "compliance_determination": "code",
                "annual": {"proposed": {"energy": 100}},
            }),
            encoding="utf-8",
        )
        (run_dir / "audit.json").write_text(
            json.dumps([{
                "target": self.audit_target,
                "action": "preflight passed",
                "level": "info",
            }]),
            encoding="utf-8",
        )
        self.returncode = 0
        return '{"compliant": true}', ""

    def poll(self):
        return self.returncode


class TestComplianceAcceptance(unittest.TestCase):
    def test_routes_cover_refusal_remediation_completion_and_job_isolation(self):
        from btap.codes.compliance import PreflightError
        from btap.ui.catalog import get_object_type
        from tests.necb.support import DDY, EPW, compliance_fixture

        model = compliance_fixture()
        for story in model.getBuildingStorys():
            story.remove()
        model.getBuilding().resetStandardsNumberOfAboveGroundStories()

        sessions = ModelSessions()
        session = sessions.create(ModelSessions._serialize(model))
        other_session = sessions.create(ModelSessions._serialize(model))
        building = session.model.getBuilding()
        audit_target = f"Building: {building.nameString()}"
        calls = []
        jobs = ComplianceJobs(
            sessions,
            popen_factory=lambda argv, **kwargs: _CLIProcess(
                argv, calls, audit_target, **kwargs
            ),
        )
        self.addCleanup(jobs.shutdown)
        app = create_app(sessions, compliance_authoring=jobs)
        root = f"/api/models/{session.id}/compliance"

        status, body = _request(
            app, "PUT", f"{root}/weather/epw", EPW.read_bytes(),
            content_type="application/octet-stream",
        )
        self.assertEqual(status, 200, body)
        status, body = _request(
            app, "PUT", f"{root}/weather/ddy", DDY.read_bytes(),
            content_type="application/octet-stream",
        )
        self.assertEqual(status, 200, body)
        status, body = _request(app, "GET", f"{root}/weather/epw")
        self.assertEqual(status, 200, body)
        self.assertTrue(json.loads(body)["ready"])

        with (
            patch(
                "btap.simulation.runner.attach_weather"
            ),
            patch(
                "btap.ui_compliance.performance_compliance",
                side_effect=[
                    PreflightError(
                        "input model cannot determine its ABOVE-GROUND STOREY COUNT"
                    ),
                    SimpleNamespace(
                        report={"warnings": []},
                        audit=SimpleNamespace(entries=[]),
                    ),
                ],
            ) as compliance,
            patch.object(jobs, "_read_audit", return_value=[]),
        ):
            status, body = _request(
                app, "POST", f"{root}/preflight", {"code": "necb2020"}
            )
            self.assertEqual(status, 200, body)
            refusal = json.loads(body)
            self.assertEqual(refusal["status"], "refused")
            self.assertFalse(refusal["passed"])
            storeys = next(
                issue for issue in refusal["issues"] if issue["id"] == "storeys"
            )
            building_link = storeys["objects"][0]
            building = sessions.get(session.id).model.getBuilding()
            self.assertEqual(building_link["object_type"], "Building")
            self.assertEqual(building_link["handle"], str(building.handle()))
            storeys_field = next(
                field for field in get_object_type("Building")["fields"]
                if field["name"] == "Standards Number of Above Ground Stories"
            )
            self.assertTrue(storeys_field["editable"])
            self.assertEqual(building_link["fields"], [storeys_field["name"]])

            status, body = _request(app, "POST", f"{root}/jobs", {"code": "necb2020"})
            self.assertEqual(status, 400, body)
            self.assertIn("Run and pass preflight", json.loads(body)["error"])
            self.assertEqual(calls, [])

            status, body = _request(
                app,
                "POST",
                f"/api/models/{session.id}/commands",
                {
                    "type": "set_field",
                    "handle": str(building.handle()),
                    "field_id": storeys_field["id"],
                    "value": 1,
                },
            )
            self.assertEqual(status, 200, body)
            self.assertEqual(sessions.get(session.id).revision, 1)

            status, body = _request(app, "POST", f"{root}/jobs", {"code": "necb2020"})
            self.assertEqual(status, 400, body)
            self.assertIn("Run and pass preflight", json.loads(body)["error"])
            self.assertEqual(calls, [])

            status, body = _request(
                app, "POST", f"{root}/preflight", {"code": "necb2020"}
            )
            self.assertEqual(status, 200, body)
            passed = json.loads(body)
            self.assertTrue(passed["passed"])
            self.assertEqual(passed["source_revision"], 1)
            self.assertEqual(compliance.call_count, 2)

            status, body = _request(app, "POST", f"{root}/jobs", {"code": "necb2020"})
            self.assertEqual(status, 202, body)
            job_id = json.loads(body)["job_id"]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status, body = _request(
                    app, "GET", f"{root}/jobs/{job_id}"
                )
                self.assertEqual(status, 200, body)
                completed = json.loads(body)
                if completed["state"] == "completed":
                    break
                time.sleep(0.01)
            self.assertEqual(completed["state"], "completed", completed)

            self.assertEqual(completed["source_revision"], 1)
            self.assertEqual(completed["report"]["compliance_determination"], "code")
            self.assertTrue(completed["report"]["annual"])
            self.assertEqual(len(completed["audit_entries"]), 1)
            audit_entry = completed["audit_entries"][0]
            self.assertEqual(audit_entry["target"], audit_target)
            self.assertEqual(audit_entry["object_links"][0]["object_type"], "Building")
            self.assertEqual(
                audit_entry["object_links"][0]["handle"],
                str(building.handle()),
            )
            self.assertEqual(len(calls), 1)
            self.assertIn("--simulate", calls[0])
            self.assertEqual(calls[0][calls[0].index("--simulate") + 1], "annual")

            foreign_root = (
                f"/api/models/{other_session.id}/compliance/jobs/{job_id}"
            )
            status, body = _request(app, "GET", foreign_root)
            self.assertEqual(status, 400, body)
            self.assertIn(
                "does not exist in this session", json.loads(body)["error"]
            )
            status, body = _request(app, "DELETE", foreign_root)
            self.assertEqual(status, 400, body)
            self.assertIn(
                "does not exist in this session", json.loads(body)["error"]
            )
            self.assertEqual(
                json.loads(_request(app, "GET", f"{root}/jobs/{job_id}")[1])["state"],
                "completed",
            )


if __name__ == "__main__":
    unittest.main()
