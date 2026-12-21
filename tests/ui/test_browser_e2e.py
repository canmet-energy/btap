from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from wsgiref.simple_server import make_server

from btap.ui.catalog import get_object_type
from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_E2E_ENABLED = (
    os.environ.get("BTAP_UI_E2E") == "1"
    and importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)
_BROWSER_ENABLED = (
    os.environ.get("BTAP_UI_E2E") == "1"
    and importlib.util.find_spec("playwright") is not None
)


class _ProviderHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers["Content-Length"])
        payload = json.loads(self.rfile.read(length))
        self.server.requests.append((self.headers.get("Authorization"), payload))
        response_spec = (
            self.server.responses.pop(0)
            if getattr(self.server, "responses", None)
            else self.server.spec
        )
        content = json.dumps(response_spec).encode("utf-8")
        response = json.dumps({
            "choices": [{"message": {"content": content.decode("utf-8")}}],
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, _format, *args):
        return


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


@unittest.skipUnless(
    _BROWSER_ENABLED,
    "Install Playwright and Chromium to run browser accessibility checks.",
)
class TestBrowserAccessibility(unittest.TestCase):
    def test_skip_link_keyboard_focus_language_and_accessible_names(self):
        from playwright.sync_api import expect, sync_playwright

        web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        web_thread = threading.Thread(target=web.serve_forever, daemon=True)
        web_thread.start()
        self.addCleanup(_stop_server, web, web_thread)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.wait_for_function(
                "document.body.dataset.translationsReady === 'true'"
            )
            page.keyboard.press("Tab")
            expect(page.locator(".skip-link")).to_be_focused()
            self.assertEqual(
                page.evaluate("getComputedStyle(document.activeElement).outlineWidth"),
                "3px",
            )
            page.keyboard.press("Enter")
            expect(page.locator("#main-content")).to_be_focused()
            page.locator("#language").select_option("fr")
            expect(page.locator("html")).to_have_attribute("lang", "fr")
            expect(page.locator("h1")).to_have_text("Espace de travail du modèle")
            expect(page.get_by_role("button", name="Télécharger OSM")).to_be_disabled()
            expect(page.get_by_role("log", name="Conversation")).to_be_visible()
            expect(page.get_by_label("Langue")).to_be_visible()
            browser.close()


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserEndToEnd(unittest.TestCase):
    def test_compliance_preflight_job_report_and_audit_navigation(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model = openstudio.model.Model()
        building = model.getBuilding()
        building.setName("Compliance building")
        object_link = {
            "object_type": "Building",
            "handle": str(building.handle()),
            "name": building.nameString(),
            "fields": ["Name"],
        }

        class FakeCompliance:
            def __init__(self):
                self.weather = set()

            def weather_status(self, _session_id):
                return {"ready": len(self.weather) == 2}

            def upload_weather(self, _session_id, kind, content):
                self.weather.add(kind)
                return {
                    "type": kind,
                    "bytes": len(content),
                    "ready": len(self.weather) == 2,
                }

            def preflight(self, _session_id, _payload):
                return {
                    "passed": True,
                    "message": "Input gates passed without simulation.",
                    "issues": [],
                    "audit_entries": [],
                }

            def submit(self, _session_id, _payload):
                return {"job_id": "c0ffee00-cafe-4000-8000-000000000001", "state": "queued"}

            def get_job(self, _session_id, _job_id):
                return {
                    "job_id": "c0ffee00-cafe-4000-8000-000000000001",
                    "state": "completed",
                    "exit_code": 0,
                    "report": {
                        "compliant": None,
                        "compliance_determination": "conditional",
                        "compliance_determination_reason": {
                            "conditions": [{
                                "id": "AHJ-1",
                                "status": "referral",
                                "title": "Approval required",
                                "article": "8.4.1.2",
                            }],
                            "ahj_must_approve": ["AHJ-1 requires approval."],
                            "if_not_approved": "The result is not accepted.",
                        },
                    },
                    "audit_entries": [{
                        "level": "info",
                        "action": "Preflight passed",
                        "target": "Building: Compliance building",
                        "object_links": [object_link],
                    }],
                }

            def cancel(self, _session_id, _job_id):
                return {"state": "cancelled"}

            def remove_session(self, _session_id):
                return None

        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "compliance.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server(
                "127.0.0.1",
                0,
                create_app(
                    ModelSessions(),
                    compliance_authoring=FakeCompliance(),
                ),
            )
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#compliance-card")).to_be_visible()
                page.locator("#compliance-epw").set_input_files({
                    "name": "weather.epw",
                    "mimeType": "text/plain",
                    "buffer": b"LOCATION,Test,Province,Canada,TMY,1,45,-75,-5,100\n",
                })
                page.locator("#compliance-ddy").set_input_files({
                    "name": "weather.ddy",
                    "mimeType": "text/plain",
                    "buffer": b"DESIGNDAY,Test;\n",
                })
                expect(page.locator("#compliance-preflight")).to_be_enabled()
                page.locator("#compliance-preflight").click()
                expect(page.locator("#compliance-preflight-title")).to_have_text(
                    "Preflight passed"
                )
                page.locator("#compliance-submit").click()
                expect(page.locator("#compliance-job-state")).to_contain_text(
                    "completed", timeout=7000
                )
                expect(page.get_by_text("Conditional AHJ outcome")).to_be_visible()
                expect(page.get_by_text("AHJ-1 requires approval.", exact=True)).to_be_visible()
                page.get_by_role(
                    "button", name="Open Building: Compliance building"
                ).click()
                expect(page.locator(".section-card")).to_be_visible()
                expect(page.locator("#form-title")).to_have_text("Compliance remediation")
                self.assertEqual(page_errors, [])
                browser.close()

    def test_chat_patches_form_and_refuses_unknown_field(self):
        from playwright.sync_api import expect, sync_playwright

        schema = get_object_type("ThermalZone")
        multiplier = next(field for field in schema["fields"] if field["name"] == "Multiplier")
        name = next(field for field in schema["fields"] if field["name"] == "Name")
        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = {}
        provider.responses = [
            {
                "version": 1,
                "title": "Zone form",
                "sections": [{
                    "title": "Thermal zone",
                    "object_type": "ThermalZone",
                    "fields": [multiplier["id"]],
                }],
            },
            {
                "version": 1,
                "base_revision": 0,
                "operations": [{
                    "op": "add_fields",
                    "section_index": 0,
                    "field_ids": [name["id"]],
                }],
            },
            {
                "version": 1,
                "base_revision": 1,
                "operations": [{
                    "op": "add_fields",
                    "section_index": 0,
                    "field_ids": ["NOT_A_FIELD"],
                }],
            },
        ]
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)
        environ = patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        })
        environ.start()
        self.addCleanup(environ.stop)

        web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        web_thread = threading.Thread(target=web.serve_forever, daemon=True)
        web_thread.start()
        self.addCleanup(_stop_server, web, web_thread)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("#prompt").fill("Show the zone multiplier.")
            page.get_by_role("button", name="Create form").click()
            expect(page.locator("#form-title")).to_have_text("Zone form")
            expect(page.locator("#chat-mode").locator('option[value="patch"]')).to_be_enabled()

            page.locator("#chat-mode").select_option("patch")
            page.locator("#prompt").fill("Add the zone name.")
            page.get_by_role("button", name="Patch form").click()
            expect(page.get_by_label("Name")).to_be_visible()
            expect(page.locator("#chat")).to_contain_text("Updated the form")

            page.locator("#prompt").fill("Add an unknown field.")
            page.get_by_role("button", name="Patch form").click()
            expect(page.locator("#chat")).to_contain_text("unknown field")
            expect(page.get_by_label("Multiplier")).to_be_visible()
            expect(page.get_by_label("Name")).to_be_visible()
            self.assertEqual(len(provider.requests), 3)
            request_payload = provider.requests[1][1]
            self.assertEqual(
                request_payload["messages"][1]["content"],
                "Add the zone name.",
            )
            self.assertIn("base_revision is 0", request_payload["messages"][0]["content"])
            browser.close()

    def test_schedule_ruleset_priority_editor_and_undo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        schema = get_object_type("Schedule:Ruleset")
        name_field = next(field for field in schema["fields"] if field["name"] == "Name")
        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = {
            "version": 1,
            "title": "Weekly schedule",
            "sections": [{
                "title": "Schedule",
                "object_type": "Schedule:Ruleset",
                "fields": [name_field["id"]],
            }],
        }
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)
        environ = patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        })
        environ.start()
        self.addCleanup(environ.stop)

        model = openstudio.model.Model()
        ruleset = openstudio.model.ScheduleRuleset(model)
        ruleset.setName("UI ruleset")
        for name in ("UI rule A", "UI rule B", "UI rule C"):
            rule = openstudio.model.ScheduleRule(ruleset)
            rule.setName(name)
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "ruleset.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded ruleset.osm")
                page.locator("#prompt").fill("Show schedule rule priorities.")
                page.get_by_role("button", name="Create form").click()
                page.locator(".object-picker").select_option(label="UI ruleset")
                rows = page.locator(".schedule-rule-row")
                expect(rows).to_have_count(3)

                page.get_by_role("button", name="Move up UI rule A").click()
                expect(rows.nth(1)).to_contain_text("Priority 2: UI rule A")
                page.get_by_role("button", name="Move up UI rule A").click()
                expect(rows.first).to_contain_text("Priority 1: UI rule A")
                expect(page.locator("#undo")).to_be_enabled()
                page.get_by_role("button", name="Undo").click()
                expect(rows.nth(1)).to_contain_text("UI rule A")
                self.assertEqual(page_errors, [])
                browser.close()

    def test_ip_units_toggle_and_round_trip_edit(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        schema = get_object_type("Material")
        thickness = next(
            field for field in schema["fields"] if field["name"] == "Thickness"
        )
        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = {
            "version": 1,
            "title": "Material thickness",
            "sections": [{
                "title": "Material",
                "object_type": "Material",
                "fields": [thickness["id"]],
            }],
        }
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)
        environ = patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        })
        environ.start()
        self.addCleanup(environ.stop)

        model = openstudio.model.Model()
        material = openstudio.model.StandardOpaqueMaterial(model)
        material.setName("UI unit material")
        self.assertTrue(material.setThickness(0.1))
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "units.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded units.osm")
                page.locator("#prompt").fill("Show material thickness.")
                page.get_by_role("button", name="Create form").click()
                page.locator(".object-picker").select_option(label="UI unit material")

                card = page.locator('.section-card[data-object-type="Material"]')
                value = card.locator(f'input[data-field-id="{thickness["id"]}"]')
                expect(value).to_have_value("0.1")
                expect(card.locator(".unit")).to_have_text("m")
                page.locator("#unit-system").select_option("IP")
                expect(value).to_have_value("3.93700787401575")
                expect(card.locator(".unit")).to_have_text("in")

                value.fill("12")
                card.get_by_role("button", name="Save changes").click()
                expect(value).to_have_value("12")
                page.locator("#unit-system").select_option("SI")
                expect(value).to_have_value("0.3048")
                self.assertEqual(page_errors, [])
                browser.close()

    def test_launch_token_fragment_and_session_resume_after_server_restart(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        token = "d" * 43
        environ = patch.dict(os.environ, {"BTAP_UI_API_TOKEN": token})
        environ.start()
        self.addCleanup(environ.stop)

        model = openstudio.model.Model()
        openstudio.model.StandardOpaqueMaterial(model).setName("UI resumed material")
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "resume.osm"
            state_dir = Path(temp_dir) / "state"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server(
                "127.0.0.1", 0, create_app(ModelSessions(state_dir=state_dir))
            )
            port = web.server_port
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()

            dialogs = []
            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.dismiss()))
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{port}/#token={token}")
                expect(page.locator("body")).to_have_attribute(
                    "data-translations-ready", "true"
                )
                self.assertNotIn("token", page.url)
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded resume.osm")

                _stop_server(web, web_thread)
                web = make_server(
                    "127.0.0.1", port, create_app(ModelSessions(state_dir=state_dir))
                )
                web_thread = threading.Thread(target=web.serve_forever, daemon=True)
                web_thread.start()
                self.addCleanup(_stop_server, web, web_thread)

                page.reload()
                expect(page.locator("#model-state")).to_contain_text(
                    "Resumed model session"
                )
                expect(page.locator("#model-state")).to_contain_text("revision 0")
                expect(page.locator("#download")).to_be_enabled()
                self.assertEqual(dialogs, [])
                self.assertEqual(page_errors, [])
                browser.close()

    def test_confirm_air_loop_zone_replacement_with_removal_acknowledgement(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        first_loop = openstudio.model.AirLoopHVAC(model)
        first_loop.setName("UI original zone loop")
        replacement_loop = openstudio.model.AirLoopHVAC(model)
        replacement_loop.setName("UI replacement zone loop")
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI replacement target zone")
        schedule = model.alwaysOnDiscreteSchedule()
        original_terminal = openstudio.model.AirTerminalSingleDuctVAVNoReheat(
            model, schedule
        )
        original_terminal.setName("UI original zone terminal")
        replacement_terminal = openstudio.model.AirTerminalSingleDuctVAVNoReheat(
            model, schedule
        )
        replacement_terminal.setName("UI new zone terminal")
        self.assertTrue(first_loop.addBranchForZone(zone, original_terminal))
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "air-zone-replacement.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            sessions = ModelSessions()
            uploaded_sessions = []
            create_session = sessions.create

            def capture_session(*args, **kwargs):
                session = create_session(*args, **kwargs)
                uploaded_sessions.append(session)
                return session

            sessions.create = capture_session
            web = make_server(
                "127.0.0.1",
                0,
                create_app(sessions, hvac_authoring=HVACAuthoring()),
            )
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#air-zone-card")).to_be_visible()
                page.locator("#air-zone-target").select_option(
                    value=str(zone.handle())
                )
                page.locator("#air-zone-loop").select_option(
                    label="UI replacement zone loop"
                )
                page.locator("#air-zone-terminal").select_option(
                    label="AirTerminal:SingleDuct:VAV:NoReheat: UI new zone terminal"
                )
                page.locator("#air-zone-replace").check()
                page.get_by_role("button", name="Preview zone edit").click()
                expect(page.locator("#air-zone-preview-objects")).to_contain_text(
                    "UI original zone terminal"
                )
                expect(page.locator("#air-zone-confirm")).to_be_disabled()
                page.locator("#air-zone-reviewed").check()
                page.get_by_role("button", name="Confirm zone edit").click()
                expect(page.locator("#toast")).to_contain_text(
                    "AirLoop zone branch updated"
                )
                expect(page.locator("#undo")).to_be_enabled()
                session_id = uploaded_sessions[0].id

                def get_loop_handle(name):
                    return str(
                        next(
                            item
                            for item in sessions.get(session_id).model.getAirLoopHVACs()
                            if item.nameString() == name
                        ).handle()
                    )

                def get_zone_loop_handle():
                    return str(
                        next(
                            item
                            for item in sessions.get(session_id).model.getThermalZones()
                            if item.nameString() == "UI replacement target zone"
                        ).airLoopHVAC().get().handle()
                    )

                self.assertEqual(
                    get_zone_loop_handle(), get_loop_handle("UI replacement zone loop")
                )
                page.get_by_role("button", name="Undo").click()
                expect(page.locator("#redo")).to_be_enabled()
                self.assertEqual(
                    get_zone_loop_handle(), get_loop_handle("UI original zone loop")
                )
                page.get_by_role("button", name="Redo").click()
                self.assertEqual(
                    get_zone_loop_handle(), get_loop_handle("UI replacement zone loop")
                )
                self.assertEqual(page_errors, [])
                browser.close()

    def test_confirm_shared_air_loop_coil_to_plant_demand_and_undo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        air_loop.setName("UI shared-coil air loop")
        plant_loop = openstudio.model.PlantLoop(model)
        plant_loop.setName("UI shared-coil plant loop")
        coil = openstudio.model.CoilCoolingWater(model)
        coil.setName("UI shared water coil")
        self.assertTrue(coil.addToNode(air_loop.supplyOutletNode()))
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "shared-coil.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            sessions = ModelSessions()
            uploaded_sessions = []
            create_session = sessions.create

            def capture_session(*args, **kwargs):
                session = create_session(*args, **kwargs)
                uploaded_sessions.append(session)
                return session

            sessions.create = capture_session
            web = make_server(
                "127.0.0.1",
                0,
                create_app(sessions, hvac_authoring=HVACAuthoring()),
            )
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#plant-connection-card")).to_be_visible()
                page.locator("#plant-loop").select_option(
                    label="UI shared-coil plant loop"
                )
                page.locator("#plant-side").select_option("Demand")
                page.locator("#plant-component").select_option(
                    label="Coil:Cooling:Water: UI shared water coil"
                )
                page.get_by_role("button", name="Preview connection").click()
                expect(page.locator("#plant-preview-summary")).to_contain_text(
                    "UI shared water coil"
                )
                page.get_by_role("button", name="Confirm and connect").click()
                expect(page.locator("#toast")).to_contain_text("Connected")
                page.get_by_role("button", name="Undo").click()
                expect(page.locator("#plant-component")).to_contain_text(
                    "UI shared water coil"
                )
                page.get_by_role("button", name="Redo").click()
                expect(page.locator("#plant-component")).not_to_contain_text(
                    "UI shared water coil"
                )
                self.assertEqual(page_errors, [])
                session_id = uploaded_sessions[0].id
                air_items = sessions.list_related_objects(
                    session_id,
                    str(air_loop.handle()),
                    "air_loop_supply_components",
                )["items"]
                plant_items = sessions.list_related_objects(
                    session_id,
                    str(plant_loop.handle()),
                    "plant_loop_demand_components",
                )["items"]
                self.assertIn(str(coil.handle()), {item["handle"] for item in air_items})
                self.assertIn(str(coil.handle()), {item["handle"] for item in plant_items})
                browser.close()

    def test_confirm_plant_component_connection_and_undo_redo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        loop = openstudio.model.PlantLoop(model)
        loop.setName("UI connection plant loop")
        boiler = openstudio.model.BoilerHotWater(model)
        boiler.setName("UI connection boiler")
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "plant-connection.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server(
                "127.0.0.1",
                0,
                create_app(ModelSessions(), hvac_authoring=HVACAuthoring()),
            )
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text(
                    "Loaded plant-connection.osm"
                )
                expect(page.locator("#plant-connection-card")).to_be_visible()
                page.locator("#plant-loop").select_option(label="UI connection plant loop")
                page.locator("#plant-side").select_option("Supply")
                page.locator("#plant-component").select_option(
                    label="Boiler:HotWater: UI connection boiler"
                )
                page.get_by_role("button", name="Preview connection").click()
                expect(page.locator("#plant-preview-summary")).to_contain_text(
                    "UI connection boiler"
                )
                expect(page.locator("#plant-preview-summary")).to_be_focused()
                page.get_by_role("button", name="Confirm and connect").click()
                expect(page.locator("#toast")).to_contain_text("Connected")
                expect(page.locator("#undo")).to_be_enabled()
                page.get_by_role("button", name="Undo").click()
                expect(page.locator("#plant-component")).to_contain_text(
                    "UI connection boiler"
                )
                page.get_by_role("button", name="Redo").click()
                expect(page.locator("#plant-component")).not_to_contain_text(
                    "UI connection boiler"
                )
                self.assertEqual(page_errors, [])
                browser.close()

    def test_confirm_hvac_template_build_and_undo_redo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI HVAC target zone")
        self.assertTrue(
            zone.setThermostatSetpointDualSetpoint(
                openstudio.model.ThermostatSetpointDualSetpoint(model)
            )
        )
        second_zone = openstudio.model.ThermalZone(model)
        second_zone.setName("UI HVAC second zone")
        self.assertTrue(
            second_zone.setThermostatSetpointDualSetpoint(
                openstudio.model.ThermostatSetpointDualSetpoint(model)
            )
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "hvac.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server(
                "127.0.0.1",
                0,
                create_app(ModelSessions(), hvac_authoring=HVACAuthoring()),
            )
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded hvac.osm")
                expect(page.locator("#hvac-card")).to_be_visible()
                page.locator("#hvac-template").select_option("psz-gas-perzone")
                page.locator("#hvac-zone").select_option(
                    label=["UI HVAC target zone", "UI HVAC second zone"]
                )
                page.get_by_role("button", name="Preview system").click()
                expect(page.locator("#hvac-preview-zones")).to_contain_text(
                    "Zones served (2)"
                )
                expect(page.locator("#hvac-preview-zones")).to_contain_text(
                    "UI HVAC target zone"
                )
                expect(page.locator("#hvac-preview-resources")).to_contain_text(
                    "Air loops"
                )
                expect(page.locator("#hvac-preview-resources")).to_contain_text(
                    "Added objects by type"
                )
                self.assertGreater(page.locator("#hvac-preview-objects li").count(), 0)
                page.get_by_role("button", name="Confirm and build").click()
                expect(page.locator("#toast")).to_contain_text("Added")
                expect(page.locator("#undo")).to_be_enabled()
                expect(page.locator("#hvac-zone")).to_be_disabled()
                page.get_by_role("button", name="Undo").click()
                expect(page.locator("#hvac-zone")).to_be_enabled()
                expect(page.locator("#hvac-zone")).to_contain_text("UI HVAC target zone")
                page.get_by_role("button", name="Redo").click()
                expect(page.locator("#hvac-zone")).to_be_disabled()
                self.assertEqual(page_errors, [])
                browser.close()

    def test_air_loop_supply_list_opens_a_connected_component(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName("UI supply list loop")
        fan = openstudio.model.FanVariableVolume(
            model, model.alwaysOnDiscreteSchedule()
        )
        fan.setName("UI supply list fan")
        coil = openstudio.model.CoilCoolingDXSingleSpeed(model)
        coil.setName("UI supply list coil")
        self.assertTrue(fan.addToNode(loop.supplyOutletNode()))
        self.assertTrue(coil.addToNode(loop.supplyOutletNode()))
        expected = [
            component.nameString()
            for component in loop.supplyComponents()
            if component.to_HVACComponent().is_initialized()
            and not component.to_Node().is_initialized()
        ]
        self.assertEqual(set(expected), {"UI supply list fan", "UI supply list coil"})

        supply_section = {
            "title": "Supply equipment",
            "object_type": "AirLoopHVAC",
            "fields": [],
            "relationships": ["air_loop_supply_components"],
        }
        fan_pressure = next(
            field
            for field in get_object_type("Fan:VariableVolume")["fields"]
            if field["name"] == "Pressure Rise"
        )
        spec = {
            "version": 1,
            "title": "Air-loop supply equipment",
            "sections": [
                supply_section,
                {"title": "Fan pressure", "object_type": "Fan:VariableVolume", "fields": [fan_pressure["id"]]},
            ],
        }

        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = spec
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)

        with patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        }):
            web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            temp_dir = tempfile.TemporaryDirectory()
            self.addCleanup(temp_dir.cleanup)
            model_path = Path(temp_dir.name) / "supply.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded supply.osm")
                page.locator("#prompt").fill(
                    "List this air loop's connected supply-side equipment and show its fan pressure rise."
                )
                page.get_by_role("button", name="Create form").click()
                expect(page.locator(".section-card")).to_have_count(2)

                loop_card = page.locator('.section-card[data-object-type="AirLoopHVAC"]')
                fan_card = page.locator('.section-card[data-object-type="Fan:VariableVolume"]')
                loop_card.locator(".object-picker").select_option(label="UI supply list loop")
                rows = loop_card.locator(".related-items li")
                expect(rows).to_have_count(len(expected))
                rendered_order = rows.locator("button").all_text_contents()
                self.assertEqual(rendered_order, expected)
                self.assertTrue(all("Supply" in text for text in rows.all_text_contents()))
                rows.filter(has_text="UI supply list fan").get_by_role("button").click()
                expect(fan_card.locator(".object-picker")).to_have_value(str(fan.handle()))
                pressure = fan_card.locator(f'[data-field-id="{fan_pressure["id"]}"]')
                expect(pressure).to_be_enabled()
                original_pressure = pressure.input_value()
                pressure.fill("1200")
                fan_card.get_by_role("button", name="Save changes").click()
                expect(page.locator("#toast")).to_contain_text("Changes saved")
                page.get_by_role("button", name="Undo").click()
                expect(page.locator(".related-items li")).to_have_count(len(expected))
                expect(pressure).to_have_value(original_pressure)
                page.get_by_role("button", name="Redo").click()
                expect(page.locator(".related-items li")).to_have_count(len(expected))
                expect(pressure).to_have_value("1200")
                self.assertEqual(page_errors, [])
                self.assertNotIn("UI supply list fan", json.dumps(provider.requests))
                browser.close()

    def test_follow_linked_schedule_and_refresh_after_history(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        availability = next(
            field
            for field in get_object_type("AirLoopHVAC")["fields"]
            if field["name"] == "Availability Schedule"
        )
        value_field = next(
            field
            for field in get_object_type("Schedule:Constant")["fields"]
            if field["name"] == "Value"
        )
        spec = {
            "version": 1,
            "title": "Air-loop availability",
            "description": "Review the air loop and its linked schedule.",
            "sections": [
                {"title": "Operation", "object_type": "AirLoopHVAC", "fields": [availability["id"]]},
                {"title": "Schedule value", "object_type": "Schedule:Constant", "fields": [value_field["id"]]},
            ],
        }

        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = spec
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)

        environ = patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        })
        environ.start()
        self.addCleanup(environ.stop)

        web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        web_thread = threading.Thread(target=web.serve_forever, daemon=True)
        web_thread.start()
        self.addCleanup(_stop_server, web, web_thread)

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        model = openstudio.model.Model()
        shared = openstudio.model.ScheduleConstant(model)
        shared.setName("UI shared availability")
        other = openstudio.model.ScheduleConstant(model)
        other.setName("UI other availability")
        loops = []
        for name, schedule in (
            ("UI first air loop", shared),
            ("UI second air loop", other),
            ("UI third air loop", shared),
        ):
            loop = openstudio.model.AirLoopHVAC(model)
            loop.setName(name)
            self.assertTrue(loop.setAvailabilitySchedule(schedule))
            loops.append(loop)
        model_path = Path(temp_dir.name) / "linked.osm"
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))

        page_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("#model-file").set_input_files(str(model_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded linked.osm")
            page.locator("#prompt").fill("Show each air loop's availability schedule and its value.")
            page.get_by_role("button", name="Create form").click()
            expect(page.locator(".section-card")).to_have_count(2)

            air_loop_card = page.locator('.section-card[data-object-type="AirLoopHVAC"]')
            schedule_card = page.locator('.section-card[data-object-type="Schedule:Constant"]')
            expect(air_loop_card.locator("h3")).to_have_text("Air loop — Availability")
            air_loop_card.locator(".object-picker").select_option(label="UI first air loop")
            expect(schedule_card.locator(".object-picker")).to_have_value(str(shared.handle()))
            expect(schedule_card.locator(".object-usage")).to_have_text(
                "Shared by 2 model objects. Editing here changes all of them."
            )
            air_loop_card.get_by_role("button", name="Open linked Constant schedule").click()

            reference = air_loop_card.locator(f'[data-field-id="{availability["id"]}"]')
            reference.select_option(label="Schedule:Constant: UI other availability")
            expect(schedule_card.locator(".object-picker")).to_have_value(str(other.handle()))
            expect(schedule_card.locator(".object-usage")).to_be_hidden()
            air_loop_card.get_by_role("button", name="Save changes").click()
            expect(page.locator("#toast")).to_contain_text("Changes saved")

            page.get_by_role("button", name="Undo").click()
            expect(schedule_card.locator(".object-picker")).to_have_value(str(shared.handle()))
            expect(schedule_card.locator(".object-usage")).to_be_visible()
            page.get_by_role("button", name="Redo").click()
            expect(schedule_card.locator(".object-picker")).to_have_value(str(other.handle()))

            self.assertEqual(page_errors, [])
            self.assertEqual(len(provider.requests), 1)
            self.assertNotIn("UI shared availability", json.dumps(provider.requests[0]))
            browser.close()

    def test_chat_model_edit_undo_redo_and_download(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        zone_schema = get_object_type("ThermalZone")
        multiplier = next(field for field in zone_schema["fields"] if field["name"] == "Multiplier")
        spec = {
            "version": 1,
            "title": "Thermal zone controls",
            "description": "Review a zone multiplier.",
            "sections": [{
                "title": "Zone sizing",
                "object_type": "ThermalZone",
                "fields": [multiplier["id"]],
            }],
        }

        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = spec
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)

        environ = patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        })
        environ.start()
        self.addCleanup(environ.stop)

        web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        web_thread = threading.Thread(target=web.serve_forever, daemon=True)
        web_thread.start()
        self.addCleanup(_stop_server, web, web_thread)

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        marker = "BTAP_UI_E2E_PRIVATE_MODEL_MARKER"
        zone.setName(marker)
        model_path = Path(temp_dir.name) / "model.osm"
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))

        page_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("#model-file").set_input_files(str(model_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded model.osm")

            page.locator("#prompt").fill("Show me a thermal zone multiplier.")
            page.get_by_role("button", name="Create form").click()
            expect(page.locator("#form-title")).to_have_text("Thermal zone controls")
            object_picker = page.locator(".section-heading select")
            object_picker.select_option(label=marker)
            field = page.locator(f'input[data-field-id="{multiplier["id"]}"]')
            expect(field).to_be_enabled()
            field.fill("2")
            page.get_by_role("button", name="Save changes").click()
            expect(page.locator("#toast")).to_contain_text("Changes saved")
            expect(field).to_have_value("2")

            page.get_by_role("button", name="Undo").click()
            object_picker.select_option(label=marker)
            expect(field).to_have_value("1")
            page.get_by_role("button", name="Redo").click()
            object_picker.select_option(label=marker)
            expect(field).to_have_value("2")

            with page.expect_download() as download_info:
                page.get_by_role("button", name="Download OSM").click()
            download = download_info.value
            downloaded = Path(temp_dir.name) / download.suggested_filename
            download.save_as(downloaded)
            model_bytes = downloaded.read_bytes()
            browser.close()

        self.assertIn(marker.encode(), model_bytes)
        self.assertEqual(len(provider.requests), 1)
        authorization, payload = provider.requests[0]
        self.assertEqual(authorization, "Bearer test-provider-key")
        self.assertEqual(payload["model"], "test-model")
        self.assertNotIn(marker, json.dumps(payload))
        self.assertEqual(page_errors, [])

    def test_chat_operation_proposal_configure_and_dismiss_without_changes(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        proposal = {
            "version": 1,
            "operation": "build_hvac_template",
            "title": "Add packaged HVAC",
            "reason": "The request asks for a clean single-zone system.",
            "template_id": "psz-gas-perzone",
        }
        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = proposal
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)
        environ = patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        })
        environ.start()
        self.addCleanup(environ.stop)

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        marker = "BTAP_UI_E2E_PRIVATE_MODEL_MARKER"
        zone.setName(marker)
        zone.setThermostatSetpointDualSetpoint(
            openstudio.model.ThermostatSetpointDualSetpoint(model)
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "proposal.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            sessions = ModelSessions()
            uploaded_sessions = []
            create_session = sessions.create

            def capture_session(*args, **kwargs):
                session = create_session(*args, **kwargs)
                uploaded_sessions.append(session)
                return session

            sessions.create = capture_session
            web = make_server(
                "127.0.0.1",
                0,
                create_app(sessions, hvac_authoring=HVACAuthoring()),
            )
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded proposal.osm")
                page.locator("#chat-mode").select_option("operation")
                page.locator("#prompt").fill("Add a packaged HVAC system.")
                page.get_by_role("button", name="Propose operation").click()
                expect(page.locator("#operation-proposal-title")).to_have_text(
                    "Add packaged HVAC"
                )
                page.get_by_role("button", name="Configure proposal").click()
                expect(page.locator("#hvac-card")).to_be_visible()
                expect(page.locator("#hvac-template")).to_have_value("psz-gas-perzone")
                expect(page.locator("#undo")).to_be_disabled()
                self.assertEqual(uploaded_sessions[0].revision, 0)
                page.get_by_role("button", name="Dismiss").click()
                expect(page.locator("#operation-proposal")).to_be_hidden()
                self.assertEqual(uploaded_sessions[0].revision, 0)
                browser.close()

        self.assertEqual(len(provider.requests), 1)
        self.assertNotIn(marker, json.dumps(provider.requests[0]))
        self.assertEqual(page_errors, [])

    def test_object_picker_search_and_load_more_for_large_model(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        zone_schema = get_object_type("ThermalZone")
        multiplier = next(
            field for field in zone_schema["fields"] if field["name"] == "Multiplier"
        )
        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = {
            "version": 1,
            "title": "Zone multiplier",
            "description": "Review a zone multiplier.",
            "sections": [{
                "title": "Zone",
                "object_type": "ThermalZone",
                "fields": [multiplier["id"]],
            }],
        }
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)
        environ = patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        })
        environ.start()
        self.addCleanup(environ.stop)

        model = openstudio.model.Model()
        for index in range(101):
            zone = openstudio.model.ThermalZone(model)
            zone.setName(f"Paging zone {index:03d}")
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "large-model.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded large-model.osm")
                page.locator("#prompt").fill("Show the multiplier for a thermal zone.")
                page.get_by_role("button", name="Create form").click()

                picker = page.locator(".object-picker")
                expect(picker.locator("option")).to_have_count(101)
                page.get_by_role("button", name="Load more (1 remaining)").click()
                expect(picker.locator("option")).to_have_count(102)
                picker.select_option(label="Paging zone 100")
                expect(
                    page.locator(f'input[data-field-id="{multiplier["id"]}"]')
                ).to_be_enabled()

                page.locator(".object-search").fill("Paging zone 050")
                expect(
                    picker.locator("option", has_text="Paging zone 050")
                ).to_have_count(1)
                picker.select_option(label="Paging zone 050")
                expect(
                    page.locator(f'input[data-field-id="{multiplier["id"]}"]')
                ).to_be_enabled()
                self.assertEqual(page_errors, [])
                browser.close()

    def test_schedule_day_profile_edit_add_remove_and_undo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        schema = get_object_type("Schedule:Day")
        name_field = next(field for field in schema["fields"] if field["name"] == "Name")
        provider = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        provider.spec = {
            "version": 1,
            "title": "Daily schedule",
            "description": "Review the daily profile.",
            "sections": [{
                "title": "Daily profile",
                "object_type": "Schedule:Day",
                "fields": [name_field["id"]],
            }],
        }
        provider.requests = []
        provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        self.addCleanup(_stop_server, provider, provider_thread)
        environ = patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        })
        environ.start()
        self.addCleanup(environ.stop)

        model = openstudio.model.Model()
        day = openstudio.model.ScheduleDay(model)
        day.setName("UI daily profile")
        self.assertTrue(day.addValue(openstudio.Time(0, 6), 0.2))
        self.assertTrue(day.addValue(openstudio.Time(0, 12), 0.8))
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "schedule.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded schedule.osm")
                page.locator("#prompt").fill("Show the daily schedule profile.")
                page.get_by_role("button", name="Create form").click()
                page.locator(".object-picker").select_option(label="UI daily profile")
                expect(page.locator(".daily-profile-chart")).to_be_visible()
                rows = page.locator(".schedule-profile-table tbody tr")
                expect(rows).to_have_count(4)

                def delay_schedule_update(route):
                    command = json.loads(route.request.post_data or "{}")
                    if command.get("type") == "update_schedule_day_value":
                        threading.Event().wait(1)
                    route.continue_()

                page.route("**/api/models/*/commands", delay_schedule_update)
                existing_value = rows.nth(0).locator("input").nth(2)
                existing_value.fill("0.3")
                existing_value.press("Tab")
                add_button = page.get_by_role("button", name="Add interval")
                expect(add_button).to_be_disabled()
                expect(existing_value).to_be_disabled()
                expect(add_button).to_be_enabled()
                expect(rows.nth(0).locator("input").nth(2)).to_have_value("0.3")
                page.unroute("**/api/models/*/commands", delay_schedule_update)

                add_inputs = page.locator(
                    ".schedule-profile-table tbody tr:last-child input"
                )
                add_inputs.nth(0).fill("18")
                self.assertEqual(add_inputs.nth(0).input_value(), "18")
                add_inputs.nth(1).fill("0")
                self.assertEqual(add_inputs.nth(0).input_value(), "18")
                add_inputs.nth(2).fill("0.8")
                self.assertEqual(
                    [add_inputs.nth(index).input_value() for index in range(3)],
                    ["18", "0", "0.8"],
                )
                page.get_by_role("button", name="Add interval").click()
                expect(rows).to_have_count(5)
                page.get_by_role("button", name="Remove interval 1").click()
                expect(rows).to_have_count(4)
                page.get_by_role("button", name="Undo").click()
                expect(rows).to_have_count(5)
                self.assertEqual(page_errors, [])
                browser.close()


if __name__ == "__main__":
    unittest.main()
