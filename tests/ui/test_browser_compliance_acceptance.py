from __future__ import annotations

import importlib.util
import shutil
import threading
import unittest
from pathlib import Path
from uuid import uuid4
from wsgiref.simple_server import make_server

from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_BROWSER_ENABLED = (
    importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)
_BUILDING_NAME = "Compliance acceptance building"
_STOREYS_FIELD_ID = "N4"
_STOREYS_FIELD_NAME = "Standards Number of Above Ground Stories"
_JOB_ID = "c0ffee00-cafe-4000-8000-000000000001"


def _workspace(test_case):
    directory = Path(__file__).parent / f".compliance-acceptance-{uuid4().hex}"
    directory.mkdir()
    test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    return directory


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _start_server(test_case, sessions, compliance):
    web = make_server(
        "127.0.0.1",
        0,
        create_app(sessions, compliance_authoring=compliance),
    )
    thread = threading.Thread(target=web.serve_forever, daemon=True)
    thread.start()
    test_case.addCleanup(_stop_server, web, thread)
    return web


def _model_file(workspace):
    import openstudio

    model = openstudio.model.Model()
    building = model.getBuilding()
    building.setName(_BUILDING_NAME)
    path = workspace / "compliance-acceptance.osm"
    if not model.save(openstudio.path(str(path)), True):
        raise AssertionError("Could not save the browser acceptance model")
    return path, str(building.handle())


class _FakeCompliance:
    def __init__(
        self,
        sessions,
        building_handle,
        *,
        always_pass=False,
        job_state="completed",
    ):
        self.sessions = sessions
        self.building_handle = building_handle
        self.always_pass = always_pass
        self.job_state = job_state
        self.weather = {}
        self.preflight_values = []
        self.preflight_passed = {}
        self.submissions = 0

    def _object_link(self):
        return {
            "object_type": "Building",
            "handle": self.building_handle,
            "name": _BUILDING_NAME,
            "fields": [_STOREYS_FIELD_NAME],
        }

    def weather_status(self, session_id):
        return {"ready": len(self.weather.get(session_id, set())) == 2}

    def upload_weather(self, session_id, kind, content):
        self.weather.setdefault(session_id, set()).add(kind)
        return {
            "type": kind,
            "bytes": len(content),
            "ready": len(self.weather[session_id]) == 2,
        }

    def preflight(self, session_id, _payload):
        building = self.sessions.read_object(session_id, self.building_handle)
        storeys = building["values"][_STOREYS_FIELD_ID]
        self.preflight_values.append(storeys)
        passed = self.always_pass or (
            storeys is not None and int(storeys) >= 1
        )
        self.preflight_passed[session_id] = passed
        if not passed:
            return {
                "passed": False,
                "message": "The input model needs a required property.",
                "issues": [{
                    "title": "Above-ground storey count is missing",
                    "message": "The building must declare its storeys.",
                    "fix": f"Set {_STOREYS_FIELD_NAME} to a positive integer.",
                    "objects": [self._object_link()],
                }],
                "audit_entries": [],
            }
        return {
            "passed": True,
            "message": "Input gates passed without simulation.",
            "issues": [],
            "audit_entries": [{
                "level": "info",
                "action": "Preflight passed",
                "target": f"Building: {_BUILDING_NAME}",
                "object_links": [self._object_link()],
            }],
        }

    def submit(self, session_id, _payload):
        if not self.preflight_passed.get(session_id):
            raise AssertionError("Compliance cannot queue before a passing preflight")
        self.submissions += 1
        return {"job_id": _JOB_ID, "state": "queued"}

    def get_job(self, _session_id, job_id):
        result = {
            "job_id": job_id,
            "state": self.job_state,
            "exit_code": 0 if self.job_state == "completed" else 4,
        }
        if self.job_state == "completed":
            result.update({
                "report": {
                    "compliant": None,
                    "compliance_determination": "conditional",
                    "compliance_determination_reason": {
                        "conditions": [{
                            "id": "AHJ-1",
                            "status": "referral",
                            "title": "Authority approval required",
                            "article": "8.4.1.2",
                        }],
                        "ahj_must_approve": ["AHJ-1 requires approval."],
                        "if_not_approved": "The result is not accepted.",
                        "ahj_ids": ["AHJ-1"],
                    },
                },
                "audit_entries": [{
                    "level": "info",
                    "action": "Compliance determination completed",
                    "target": f"Building: {_BUILDING_NAME}",
                    "object_links": [self._object_link()],
                }],
            })
        else:
            result["error"] = "Fake compliance simulation failed."
        return result

    def cancel(self, _session_id, _job_id):
        return {"state": "cancelled"}

    def remove_session(self, _session_id):
        self.weather.pop(_session_id, None)


def _load_model(page, base_url, model_path, expect):
    page.goto(base_url)
    page.locator("#model-file").set_input_files(str(model_path))
    page.locator("#upload").click()
    expect(page.locator("#model-state")).to_contain_text("Loaded compliance-acceptance.osm")


def _attach_weather(page, expect):
    page.locator("#compliance-tab").click()
    expect(page.locator("#compliance-card")).to_be_visible()
    page.locator("#compliance-epw").set_input_files({
        "name": "acceptance.epw",
        "mimeType": "text/plain",
        "buffer": b"LOCATION,Test,Province,Canada,TMY,1,45,-75,-5,100\n",
    })
    page.locator("#compliance-ddy").set_input_files({
        "name": "acceptance.ddy",
        "mimeType": "text/plain",
        "buffer": b"SizingPeriod:DesignDay,Test Heating Design Day;\n",
    })
    expect(page.locator("#compliance-preflight")).to_be_enabled()


@unittest.skipUnless(
    _BROWSER_ENABLED,
    "Install Playwright, Chromium and the OpenStudio SDK for browser acceptance tests.",
)
class TestBrowserComplianceAcceptance(unittest.TestCase):
    def test_refusal_remediation_conditional_result_and_audit_navigation(self):
        from playwright.sync_api import expect, sync_playwright

        workspace = _workspace(self)
        model_path, building_handle = _model_file(workspace)
        sessions = ModelSessions()
        compliance = _FakeCompliance(sessions, building_handle)
        web = _start_server(self, sessions, compliance)

        page_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                base_url = f"http://127.0.0.1:{web.server_port}"
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                _load_model(page, base_url, model_path, expect)
                _attach_weather(page, expect)

                page.locator("#compliance-preflight").click()
                expect(page.locator("#compliance-preflight-title")).to_have_text(
                    "Preflight refused"
                )
                expect(page.locator("#compliance-preflight-message")).to_contain_text(
                    "required property"
                )
                expect(page.locator("#compliance-submit")).to_be_disabled()
                issue_link = page.locator("#compliance-issues").get_by_role(
                    "button",
                    name=f"Open Building: {_BUILDING_NAME}",
                    exact=True,
                )
                expect(issue_link).to_be_visible()
                issue_link.click()

                expect(page.locator(".section-card[data-object-type='Building']")).to_be_visible()
                storeys = page.get_by_role(
                    "spinbutton",
                    name=_STOREYS_FIELD_NAME,
                    exact=True,
                )
                expect(storeys).to_be_focused()
                storeys.fill("2")
                page.locator(
                    ".section-card[data-object-type='Building']"
                ).get_by_role("button", name="Save changes").click()
                expect(page.locator("#toast")).to_contain_text("Changes saved")

                page.locator("#compliance-tab").click()
                expect(page.locator("#compliance-card")).to_be_visible()
                page.locator("#compliance-preflight").click()
                expect(page.locator("#compliance-preflight-title")).to_have_text(
                    "Preflight passed"
                )
                expect(page.locator("#compliance-submit")).to_be_enabled()

                page.locator("#compliance-submit").click()
                expect(page.locator("#compliance-job-state")).to_contain_text("completed")
                expect(page.locator("#compliance-report")).to_contain_text(
                    "Determination: conditional"
                )
                expect(page.get_by_text("Conditional AHJ outcome", exact=True)).to_be_visible()
                expect(page.get_by_text("AHJ-1 requires approval.", exact=True)).to_be_visible()
                page.get_by_text("Full report data", exact=True).click()
                expect(page.locator("#compliance-report pre")).to_contain_text(
                    '"compliance_determination": "conditional"'
                )

                audit_link = page.locator("#compliance-audit").get_by_role(
                    "button",
                    name=f"Open Building: {_BUILDING_NAME}",
                    exact=True,
                )
                expect(audit_link).to_be_visible()
                audit_link.click()
                expect(page.locator(".section-card[data-object-type='Building']")).to_be_visible()
                expect(page.get_by_role(
                    "spinbutton",
                    name=_STOREYS_FIELD_NAME,
                    exact=True,
                )).to_be_focused()
                self.assertEqual(compliance.preflight_values, [None, "2"])
                self.assertEqual(compliance.submissions, 1)
                self.assertEqual(page_errors, [])
            finally:
                browser.close()

    def test_failed_job_displays_failure_without_a_success_report(self):
        from playwright.sync_api import expect, sync_playwright

        workspace = _workspace(self)
        model_path, building_handle = _model_file(workspace)
        sessions = ModelSessions()
        compliance = _FakeCompliance(
            sessions,
            building_handle,
            always_pass=True,
            job_state="failed",
        )
        web = _start_server(self, sessions, compliance)

        page_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                base_url = f"http://127.0.0.1:{web.server_port}"
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                _load_model(page, base_url, model_path, expect)
                _attach_weather(page, expect)

                page.locator("#compliance-preflight").click()
                expect(page.locator("#compliance-preflight-title")).to_have_text(
                    "Preflight passed"
                )
                page.locator("#compliance-submit").click()
                expect(page.locator("#compliance-job-state")).to_contain_text("failed")
                expect(page.locator("#compliance-job-message")).to_contain_text(
                    "Fake compliance simulation failed."
                )
                expect(page.locator("#compliance-report")).to_be_empty()
                self.assertEqual(
                    page.get_by_text("Conditional AHJ outcome", exact=True).count(),
                    0,
                )
                self.assertEqual(page_errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
