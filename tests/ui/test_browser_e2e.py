from __future__ import annotations

import importlib.util
import json
import os
import re
import tempfile
import threading
import unittest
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


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _open_object(page, group, kind, name):
    page.locator(f'.browser-group-toggle[data-group="{group}"]').click()
    if group == "constructions":
        page.get_by_role("button", name="Materials", exact=True).click()
    page.locator(f'.browser-type[data-object-type="{kind}"]').click()
    page.locator("#object-list").get_by_role("button", name=name, exact=True).click()


def _open_hvac_operations(page):
    page.locator('.browser-group-toggle[data-group="hvac"]').click()
    page.get_by_role("button", name="Diagrams & operations").click()


@unittest.skipUnless(
    _BROWSER_ENABLED,
    "Install Playwright and Chromium to run browser accessibility checks.",
)
class TestBrowserAccessibility(unittest.TestCase):
    def test_refresh_recovers_from_a_dropped_translation_request(self):
        from playwright.sync_api import expect, sync_playwright

        web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        web_thread = threading.Thread(target=web.serve_forever, daemon=True)
        web_thread.start()
        self.addCleanup(_stop_server, web, web_thread)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(locale="fr-CA")
            page.goto(f"http://127.0.0.1:{web.server_port}")
            expect(page.locator("body")).to_have_attribute("data-translations-ready", "true")
            page.route("**/api/ui/translations?locale=fr", lambda route: route.abort(), times=1)
            page.reload()
            expect(page.locator("#browser-tree")).to_contain_text("Horaires")
            expect(page.locator("#browser-tree")).not_to_contain_text("browser.tab.")
            expect(page.locator("#toast")).not_to_contain_text("Failed to fetch")

            page.route("**/api/ui/translations?locale=fr", lambda route: route.abort())
            page.reload()
            expect(page.locator("#startup-error")).to_be_visible()
            expect(page.locator("#browser-tree")).to_be_empty()
            browser.close()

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
            expect(page.get_by_role("button", name="Actions sur les objets")).to_be_disabled()
            expect(page.locator("#chat-form")).to_have_count(0)
            expect(page.get_by_label("Langue")).to_be_visible()
            browser.close()


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserEndToEnd(unittest.TestCase):
    def test_geometry_drawing_opens_safe_surface_editor_and_saves(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model = openstudio.model.Model()
        story = openstudio.model.BuildingStory(model)
        story.setName("Geometry ground story")
        spaces = {}
        for z, name in [(0, "Lower"), (3, "Upper")]:
            ring = openstudio.Point3dVector()
            for x, y in [(0, 0), (0, 4), (5, 4), (5, 0)]:
                ring.append(openstudio.Point3d(x, y, z))
            generated = openstudio.model.Space.fromFloorPrint(ring, 3.0, model)
            self.assertTrue(generated.is_initialized())
            space = generated.get()
            space.setName(name)
            spaces[name] = space
        lower = spaces["Lower"]
        self.assertTrue(lower.setBuildingStory(story))
        surface = next(s for s in lower.surfaces() if s.surfaceType() == "RoofCeiling")
        floor = next(s for s in spaces["Upper"].surfaces() if s.surfaceType() == "Floor")
        self.assertTrue(surface.setAdjacentSurface(floor))
        surface.setName("Shared ceiling")
        area_and_volume = (lower.floorArea(), lower.volume())
        fields = {f["name"]: f["id"] for f in get_object_type("Surface")["fields"]}

        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "geometry.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text("Loaded geometry.osm")
                page.get_by_role("button", name="Geometry", exact=True).click()

                geometry = page.locator("#geometry-workflow")
                geometry.get_by_label("Building story").select_option(label="Geometry ground story")
                geometry.get_by_label("Outside boundary").select_option(label="Surface")
                geometry.get_by_label("Projection").select_option(label="Axonometric")
                geometry.locator(f'svg [data-geometry-handle="{surface.handle()}"]').click(timeout=5000)
                expect(page.locator("#form-title")).to_have_text("Surface: Shared ceiling")
                card = page.locator('.section-card[data-object-type="Surface"]')
                expect(card.locator(f'[data-field-id="{fields["Number of Vertices"]}"]')).to_have_count(0)
                expect(card.locator(f'[data-field-id="{fields["Outside Boundary Condition"]}"]')).to_have_count(0)
                name_input = card.locator(f'[data-field-id="{fields["Name"]}"]')
                expect(name_input).to_have_value("Shared ceiling")
                name_input.fill("Renamed ceiling")
                card.get_by_role("button", name="Save changes").click()
                expect(page.locator("#toast")).to_contain_text("Changes saved")
                expect(geometry.get_by_role("button", name="Renamed ceiling")).to_be_visible()
                page.set_viewport_size({"width": 390, "height": 844})
                self.assertTrue(
                    page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                )

                with page.expect_download() as result:
                    page.get_by_role("button", name="Download OSM").click()
                downloaded = Path(temp_dir) / "renamed.osm"
                result.value.save_as(downloaded)
                page.locator("#language").select_option("fr")
                expect(geometry.get_by_label("Étage", exact=True)).to_be_visible()
                browser.close()

            translator = openstudio.osversion.VersionTranslator()
            translated = translator.loadModel(openstudio.path(str(downloaded)))
            self.assertTrue(translated.is_initialized())
            reopened = translated.get()
            found = reopened.getSurfaceByName("Renamed ceiling")
            self.assertTrue(found.is_initialized())
            renamed = found.get()
            self.assertEqual(renamed.handle(), surface.handle())
            adjacent, owner = renamed.adjacentSurface(), renamed.space()
            self.assertTrue(adjacent.is_initialized())
            self.assertTrue(owner.is_initialized())
            self.assertEqual(adjacent.get().handle(), floor.handle())
            restored_space = owner.get()
            self.assertEqual((restored_space.floorArea(), restored_space.volume()), area_and_volume)

    def test_spaces_library_and_simulation_workflows_are_wired_to_the_shell(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model = openstudio.model.Model()
        space = openstudio.model.Space(model)
        space.setName("UI integrated space")
        space_type = openstudio.model.SpaceType(model)
        space_type.setName("UI integrated space type")
        self.assertTrue(space.setSpaceType(space_type))

        class FakeSimulation:
            def submit(self, _model_id, _payload, _owner):
                return {
                    "job_id": "a8d1c93a-1499-4961-a980-b4538aa22010",
                    "status": "queued",
                    "progress": 0,
                    "message": "Integration simulation queued.",
                }

            def get_job(self, _job_id, _owner):
                return {
                    "job_id": "a8d1c93a-1499-4961-a980-b4538aa22010",
                    "status": "succeeded",
                    "progress": 100,
                    "message": "Integration simulation completed.",
                }

            def cancel(self, _job_id, _owner):
                return {
                    "job_id": "a8d1c93a-1499-4961-a980-b4538aa22010",
                    "status": "cancelled",
                    "progress": 0,
                }

            def list_session(self, _session_id, _owner):
                return [{
                    "job_id": "a8d1c93a-1499-4961-a980-b4538aa22010",
                    "status": "succeeded",
                    "progress": 100,
                    "message": "Integration simulation completed.",
                    "source_revision": 0,
                    "created_at": "2026-12-22T00:00:00+00:00",
                }]

            def get_results(self, job_id, _owner):
                return {
                    "job_id": job_id,
                    "source_revision": 0,
                    "current_revision": 0,
                    "stale": False,
                    "clean": True,
                    "energy": {
                        "total_site_kwh": 123.4,
                        "electricity_kwh": 123.4,
                        "natural_gas_kwh": None,
                        "district_heating_kwh": None,
                        "district_cooling_kwh": None,
                        "floor_area_m2": 25.0,
                        "eui_kwh_per_m2": 4.9,
                        "end_uses_kwh": {
                            "heating": 10.0,
                            "cooling": 0.0,
                            "fans": 0.0,
                            "pumps": 0.0,
                            "interior_lighting": 5.0,
                            "interior_equipment": 8.0,
                            "water_systems": 0.0,
                        },
                    },
                    "unmet_hours": {"heating": 0.0, "cooling": 0.0},
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "integrated-workflows.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            web = make_server(
                "127.0.0.1",
                0,
                create_app(ModelSessions(), simulation_authoring=FakeSimulation()),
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
                    "Loaded integrated-workflows.osm"
                )

                page.locator('.browser-group-toggle[data-group="spaces"]').click()
                page.locator('.browser-type[data-object-type="Space"]').click()
                page.locator("#object-list").get_by_role(
                    "button", name="UI integrated space", exact=True
                ).click()
                expect(page.locator("#spaces-workflow")).to_be_visible()
                expect(page.locator("#spaces-selected-name")).to_have_text(
                    "UI integrated space"
                )

                page.get_by_role("button", name="Object actions", exact=True).click()
                expect(page.locator("#details-library")).to_contain_text(
                    "approved built-in component"
                )
                page.locator("#library-close").click()
                expect(page.locator("#library-dialog")).to_be_hidden()

                page.locator('.browser-group-toggle[data-group="run"]').click()
                expect(page.locator("#simulation-run-card")).to_be_visible()
                page.locator("#simulation-run-start").click()
                expect(page.locator("#simulation-run-status")).to_have_text(
                    "Integration simulation queued."
                )
                expect(page.locator("#simulation-run-status")).to_have_text(
                    "Integration simulation completed.", timeout=3000
                )
                page.locator('.browser-group-toggle[data-group="results"]').click()
                expect(page.locator("#results-workflow")).to_be_visible()
                result_run = page.get_by_role(
                    "button", name="a8d1c93a-1499-4961-a980-b4538aa22010", exact=False
                )
                expect(result_run).to_be_visible()
                result_run.click()
                expect(page.locator(".results-revision-disclosure")).to_contain_text(
                    "match the current model revision"
                )
                expect(page.locator(".results-energy-totals")).to_contain_text(
                    "123.4 kWh"
                )
                self.assertEqual(page_errors, [])
                browser.close()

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
                page.locator("#compliance-tab").click()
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
                expect(page.locator("#form-title")).to_contain_text("Compliance building")
                self.assertEqual(page_errors, [])
                browser.close()

    def test_schedule_ruleset_priority_editor_and_undo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model = openstudio.model.Model()
        ruleset = openstudio.model.ScheduleRuleset(model)
        ruleset.setName("UI ruleset")
        limits = openstudio.model.ScheduleTypeLimits(model)
        limits.setName("UI fractional limits")
        self.assertTrue(limits.setNumericType("Continuous"))
        self.assertTrue(limits.setUnitType("Dimensionless"))
        self.assertTrue(limits.setLowerLimitValue(0))
        self.assertTrue(limits.setUpperLimitValue(1))
        self.assertTrue(ruleset.setScheduleTypeLimits(limits))
        definition = openstudio.model.LightsDefinition(model)
        lights = openstudio.model.Lights(definition)
        lights.setName("UI shared lighting")
        self.assertTrue(lights.setSchedule(ruleset))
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
                _open_object(page, "schedules", "Schedule:Ruleset", "UI ruleset")
                rows = page.locator(".schedule-rule-row")
                expect(rows).to_have_count(3)
                expect(page.locator(".schedule-context")).to_contain_text("Default day")
                expect(page.locator(".schedule-context")).to_contain_text(
                    "Type limits"
                )
                expect(page.locator(".schedule-context")).to_contain_text(
                    "UI fractional limits"
                )
                expect(page.locator(".schedule-context")).to_contain_text(
                    "Shared by 1 model objects"
                )
                expect(page.locator(".schedule-context")).to_contain_text(
                    "UI shared lighting"
                )

                page.get_by_role("button", name="Move up UI rule A").click()
                expect(rows.nth(1)).to_contain_text("Priority 2: UI rule A")
                page.get_by_role("button", name="Move up UI rule A").click()
                expect(rows.first).to_contain_text("Priority 1: UI rule A")
                expect(page.locator("#undo")).to_be_enabled()
                page.get_by_role("button", name="Undo").click()
                expect(rows.nth(1)).to_contain_text("UI rule A")

                page.get_by_role("button", name="Edit schedule rule UI rule A").click()
                rule_card = page.locator('.section-card[data-object-type="Schedule:Rule"]')
                sunday = rule_card.locator('select[data-field-id="A5"]')
                original_sunday = sunday.input_value()
                sunday.select_option("No" if original_sunday == "Yes" else "Yes")
                rule_card.get_by_role("button", name="Save changes").click()
                expect(sunday).to_have_value("No" if original_sunday == "Yes" else "Yes")
                page.get_by_role("button", name="Undo").click()
                expect(sunday).to_have_value(original_sunday)

                page.locator(
                    '.browser-type[data-object-type="Schedule:Ruleset"]'
                ).click()
                page.locator("#object-list").get_by_role(
                    "button", name="UI ruleset", exact=True
                ).click()
                page.get_by_role("textbox", name="Rule name").fill("UI added weekdays")
                page.get_by_label("Start month", exact=True).fill("12")
                page.get_by_label("Start day", exact=True).fill("1")
                page.get_by_label("End month", exact=True).fill("2")
                page.get_by_label("End day", exact=True).fill("28")
                page.get_by_role("button", name="Add calendar rule", exact=True).click()
                expect(rows).to_have_count(4)
                expect(rows.last).to_contain_text("Priority 4: UI added weekdays")
                page.get_by_role(
                    "button", name="Edit schedule rule UI added weekdays"
                ).click()
                added_rule = page.locator(
                    '.section-card[data-object-type="Schedule:Rule"]'
                )
                expect(added_rule.locator('input[data-field-id="N2"]')).to_have_value("12")
                expect(added_rule.locator('input[data-field-id="N3"]')).to_have_value("1")
                expect(added_rule.locator('input[data-field-id="N4"]')).to_have_value("2")
                expect(added_rule.locator('input[data-field-id="N5"]')).to_have_value("28")
                expect(added_rule.locator('select[data-field-id="A12"]')).to_have_value(
                    "DateRange"
                )
                self.assertEqual(page_errors, [])
                browser.close()

    def test_ip_units_toggle_and_round_trip_edit(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        schema = get_object_type("Material")
        thickness = next(
            field for field in schema["fields"] if field["name"] == "Thickness"
        )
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
                _open_object(page, "constructions", "Material", "UI unit material")

                card = page.locator('.section-card[data-object-type="Material"]')
                value = card.locator(f'input[data-field-id="{thickness["id"]}"]')
                expect(value).to_have_value("0.1")
                expect(value.locator("xpath=../span[@class='unit']")).to_have_text("m")
                page.locator("#unit-system").select_option("IP")
                expect(value).to_have_value("3.93700787401575")
                expect(value.locator("xpath=../span[@class='unit']")).to_have_text("in")

                value.fill("12")
                card.get_by_role("button", name="Save changes").click()
                expect(value).to_have_value("12")
                page.locator("#unit-system").select_option("SI")
                expect(value).to_have_value("0.3048")
                self.assertEqual(page_errors, [])
                browser.close()

    def test_browse_model_and_follow_link_without_chat(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model = openstudio.model.Model()
        space = openstudio.model.Space(model)
        space.setName("UI browse space")
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI browse zone")
        self.assertTrue(space.setThermalZone(zone))
        fields = {field["name"]: field["id"] for field in get_object_type("Space")["fields"]}
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "browse.osm"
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

                spaces = page.locator('.browser-group-toggle[data-group="spaces"]')
                expect(spaces).to_have_attribute("aria-current", "true")
                zones = page.locator('.browser-group-toggle[data-group="zones"]')
                zones.focus()
                page.keyboard.press("Enter")
                expect(zones).to_have_attribute("aria-current", "true")
                spaces.focus()
                page.keyboard.press("Enter")
                expect(spaces).to_have_attribute("aria-current", "true")
                page.get_by_role("button", name="Object actions", exact=True).click()
                expect(page.locator("#details-library")).to_contain_text(
                    "Built-in component library"
                )
                page.keyboard.press("Escape")
                expect(page.locator("#library-dialog")).to_be_hidden()
                expect(
                    page.locator('.browser-type[data-object-type="Space"]')
                ).to_have_attribute("aria-current", "true")
                page.locator(".object-row", has_text="UI browse space").click()
                page.get_by_role("button", name="Edit space properties").click()

                card = page.locator('.section-card[data-object-type="Space"]')
                expect(page.locator("#inspector-panel")).to_be_visible()
                expect(page.locator("#form-title")).to_have_text("Space: UI browse space")
                expect(card.locator(".object-picker")).to_be_hidden()
                expect(card.locator(".field-group").first).to_be_visible()
                name = card.locator(f'[data-field-id="{fields["Name"]}"]')
                expect(name).to_have_value("UI browse space")
                name.fill("UI renamed space")
                card.get_by_role("button", name="Save changes").click()
                expect(page.locator(".object-row", has_text="UI renamed space")).to_be_visible()

                # The properties panel slides in on the right and narrows the
                # centre; Escape closes it and focus returns to its opener.
                def workspace_width():
                    return page.locator(".workspace").evaluate(
                        "node => node.getBoundingClientRect().width"
                    )

                # Reduced motion makes the slide instant, so widths are final.
                page.emulate_media(reduced_motion="reduce")
                page.keyboard.press("Escape")
                page.get_by_role("button", name="Edit space properties").click()
                expect(page.locator("#inspector-panel")).to_be_visible()
                narrowed = workspace_width()
                page.keyboard.press("Escape")
                expect(page.locator("#inspector-panel")).to_be_hidden()
                expect(page.get_by_role("button", name="Edit space properties")).to_be_focused()
                page.wait_for_function(
                    "width => document.querySelector('.workspace')"
                    ".getBoundingClientRect().width > width + 200",
                    arg=narrowed,
                )
                page.get_by_role("button", name="Edit space properties").click()
                expect(page.locator("#inspector-panel")).to_be_visible()
                page.wait_for_function(
                    "width => document.querySelector('.workspace')"
                    ".getBoundingClientRect().width <= width + 1",
                    arg=narrowed,
                )

                zone_link = card.locator(
                    ".input-row", has=page.locator(f'[data-field-id="{fields["Thermal Zone Name"]}"]')
                ).locator(".link-action")
                zone_link.click()
                expect(page.locator("#form-title")).to_contain_text("UI browse zone")
                expect(
                    page.locator('.browser-group-toggle[data-group="zones"]')
                ).to_have_attribute("aria-current", "true")
                expect(
                    page.locator(".object-row", has_text="UI browse zone")
                ).to_have_attribute("aria-current", "true")

                page.locator("#undo").click()
                page.locator('.browser-group-toggle[data-group="spaces"]').click()
                expect(page.locator(".object-row", has_text="UI browse space")).to_be_visible()
                page.set_viewport_size({"width": 390, "height": 844})
                self.assertTrue(
                    page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                )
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

                page.route(re.compile(r"/api/models/[0-9a-f-]+$"), lambda route: route.abort(), times=1)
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
                _open_hvac_operations(page)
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
                _open_hvac_operations(page)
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
                _open_hvac_operations(page)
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
                expect(page.locator("#toast")).to_contain_text("Model loaded")
                page.get_by_role("button", name="HVAC systems", exact=True).click()
                expect(page.get_by_role("button", name="Diagrams & operations")).to_have_attribute(
                    "aria-current", "true"
                )
                expect(page.locator("#hvac-diagram-status")).to_contain_text(
                    "No air loops, plant loops or zone equipment"
                )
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
                expect(page.locator("#hvac-diagram-card")).to_be_visible()
                expect(page.locator(".hvac-loop-card")).not_to_have_count(0)
                component = page.locator(
                    '#hvac-component-list button[data-object-type="Fan:ConstantVolume"]'
                ).filter(has_text="psz-gas-perzone").first
                expect(component).to_be_enabled()
                component_handle = component.get_attribute("data-component-handle")
                component_type = component.get_attribute("data-object-type")
                component_schema = get_object_type(component_type)
                name_field = next(
                    field for field in component_schema["fields"]
                    if field["name"] == "Name"
                )
                component.click()
                expect(page.locator("#form-canvas .section-card")).to_be_visible()
                self.assertEqual(
                    page.locator("#hvac-diagram-card").is_visible(),
                    True,
                )
                edited_card = page.locator(
                    f'.section-card[data-object-type="{component_type}"]'
                )
                name_input = edited_card.locator(
                    f'input[data-field-id="{name_field["id"]}"]'
                )
                original_name = name_input.input_value()
                name_input.fill(f"{original_name} Edited")
                edited_card.get_by_role("button", name="Save changes").click()
                updated_component = page.locator(
                    f'#hvac-component-list button[data-component-handle="{component_handle}"]'
                )
                expect(updated_component).to_contain_text(f"{original_name} Edited")
                page.get_by_role("button", name="Undo").click()
                expect(updated_component).to_contain_text(original_name)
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

        fan_pressure = next(
            field
            for field in get_object_type("Fan:VariableVolume")["fields"]
            if field["name"] == "Pressure Rise"
        )
        with patch.dict(os.environ, {"BTAP_UI_API_TOKEN": ""}):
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
                _open_object(page, "hvac", "AirLoopHVAC", "UI supply list loop")
                loop_card = page.locator('.section-card[data-object-type="AirLoopHVAC"]')
                fan_card = page.locator('.section-card[data-object-type="Fan:VariableVolume"]')
                rows = loop_card.locator('[data-relationship-id="air_loop_supply_components"] li')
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
                expect(pressure).to_have_value(original_pressure)
                page.get_by_role("button", name="Redo").click()
                expect(pressure).to_have_value("1200")
                self.assertEqual(page_errors, [])
                browser.close()

    def test_follow_linked_schedule_and_refresh_after_history(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        availability = next(
            field
            for field in get_object_type("AirLoopHVAC")["fields"]
            if field["name"] == "Availability Schedule"
        )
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
            _open_object(page, "hvac", "AirLoopHVAC", "UI first air loop")
            air_loop_card = page.locator('.section-card[data-object-type="AirLoopHVAC"]')
            schedule_card = page.locator('.section-card[data-object-type="Schedule:Constant"]')
            link = air_loop_card.get_by_role("button", name="Open linked Constant schedule")
            link.click()
            expect(schedule_card.locator(".object-usage")).to_have_text(
                "Shared by 2 model objects. Editing here changes all of them."
            )

            _open_object(page, "hvac", "AirLoopHVAC", "UI first air loop")
            reference = air_loop_card.locator(f'[data-field-id="{availability["id"]}"]')
            reference.select_option(label="Schedule:Constant: UI other availability")
            air_loop_card.get_by_role("button", name="Save changes").click()
            expect(page.locator("#toast")).to_contain_text("Changes saved")
            page.get_by_role("button", name="Undo").click()
            expect(reference).to_have_value(str(shared.handle()))
            page.get_by_role("button", name="Redo").click()
            expect(reference).to_have_value(str(other.handle()))
            link.click()
            expect(schedule_card.locator(".object-usage")).to_be_hidden()
            self.assertEqual(page_errors, [])
            browser.close()

    def test_model_edit_undo_redo_and_download(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        zone_schema = get_object_type("ThermalZone")
        multiplier = next(field for field in zone_schema["fields"] if field["name"] == "Multiplier")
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

            _open_object(page, "zones", "ThermalZone", marker)
            field = page.locator(f'input[data-field-id="{multiplier["id"]}"]')
            expect(field).to_be_enabled()
            field.fill("2")
            page.get_by_role("button", name="Save changes").click()
            expect(page.locator("#toast")).to_contain_text("Changes saved")
            expect(field).to_have_value("2")

            page.get_by_role("button", name="Undo").click()
            expect(field).to_have_value("1")
            page.get_by_role("button", name="Redo").click()
            expect(field).to_have_value("2")

            with page.expect_download() as download_info:
                page.get_by_role("button", name="Download OSM").click()
            download = download_info.value
            downloaded = Path(temp_dir.name) / download.suggested_filename
            download.save_as(downloaded)
            model_bytes = downloaded.read_bytes()
            page.locator("#model-file").set_input_files(str(downloaded))
            page.locator("#upload").click()
            _open_object(page, "zones", "ThermalZone", marker)
            expect(page.locator(f'input[data-field-id="{multiplier["id"]}"]')).to_have_value("2")
            browser.close()

        self.assertIn(marker.encode(), model_bytes)
        self.assertEqual(page_errors, [])

    def test_more_objects_opens_any_sdk_type_and_shows_programs_read_only(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model = openstudio.model.Model()
        site = model.getSite()
        site.setName("UI site")
        program = openstudio.model.EnergyManagementSystemProgram(model)
        program.setName("UI_read_only_program")
        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "more-objects.osm"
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
                expect(page.locator("#model-state")).to_contain_text("Loaded more-objects.osm")
                page.locator('.browser-group-toggle[data-group="more"]').click()
                subtabs = page.locator("#browser-subtabs")
                subtabs.get_by_role("button", name="Site (", exact=False).click()
                page.locator('.browser-type[data-object-type="Site"]').click()
                page.locator(".object-row", has_text="UI site").click()
                panel = page.locator("#inspector-panel")
                expect(page.locator("#form-title")).to_have_text("Site: UI site")
                expect(panel.locator("fieldset.fields")).to_have_count(0)

                subtabs.get_by_role(
                    "button", name="Energy Management System (EMS) (", exact=False,
                ).click()
                page.locator(
                    '.browser-type[data-object-type="EnergyManagementSystem:Program"]'
                ).click()
                page.locator(".object-row", has_text="UI_read_only_program").click()
                expect(page.locator("#form-title")).to_contain_text("UI_read_only_program")
                expect(panel.get_by_role("textbox", name="Name")).to_be_disabled()
                expect(panel.locator(".read-only-note")).to_contain_text("Read-only here")
                expect(panel.get_by_role("button", name="Save changes")).to_be_hidden()
                self.assertEqual(page_errors, [])
                browser.close()

    def test_object_table_search_and_load_more_for_large_model(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        zone_schema = get_object_type("ThermalZone")
        multiplier = next(
            field for field in zone_schema["fields"] if field["name"] == "Multiplier"
        )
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
                page.locator('.browser-group-toggle[data-group="zones"]').click()
                page.locator('.browser-type[data-object-type="ThermalZone"]').click()
                rows = page.locator(".object-row")
                expect(rows).to_have_count(100)
                page.locator("#object-list-more").click()
                expect(rows).to_have_count(101)
                rows.get_by_text("Paging zone 100", exact=True).click()
                field = page.locator(f'input[data-field-id="{multiplier["id"]}"]')
                expect(field).to_be_enabled()
                page.keyboard.press("Escape")
                expect(page.locator("#inspector-panel")).to_be_hidden()
                page.locator("#object-list-search").fill("Paging zone 050")
                expect(rows).to_have_count(1)
                rows.get_by_text("Paging zone 050", exact=True).click()
                expect(field).to_be_enabled()
                self.assertEqual(page_errors, [])
                browser.close()

    def test_schedule_day_profile_edit_add_remove_and_undo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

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
                _open_object(page, "schedules", "Schedule:Day", "UI daily profile")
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
