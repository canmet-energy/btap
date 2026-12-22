from __future__ import annotations

import importlib.util
import os
import tempfile
import threading
import unittest
from pathlib import Path
from wsgiref.simple_server import make_server

from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_E2E_ENABLED = (
    os.environ.get("BTAP_UI_E2E") == "1"
    and importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _capture_uploaded_sessions(sessions):
    uploaded = []
    create_session = sessions.create

    def capture_session(*args, **kwargs):
        session = create_session(*args, **kwargs)
        uploaded.append(session)
        return session

    sessions.create = capture_session
    return uploaded


def _open_hvac_operations(page):
    page.get_by_role("button", name="HVAC systems", exact=True).click()
    page.get_by_role("button", name="Diagrams & operations").click()


def _find_object_by_handle(model, handle):
    return next(item for item in model.objects() if str(item.handle()) == handle)


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserHvac(unittest.TestCase):
    def test_select_air_and_plant_components_edit_property_refresh_and_undo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui.catalog import get_object_type
        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        air_loop.setName("UI HVAC diagram air loop")
        fan = openstudio.model.FanConstantVolume(
            model, model.alwaysOnDiscreteSchedule()
        )
        fan.setName("UI HVAC diagram fan")
        self.assertTrue(fan.addToNode(air_loop.supplyOutletNode()))

        plant_loop = openstudio.model.PlantLoop(model)
        plant_loop.setName("UI HVAC diagram plant loop")
        boiler = openstudio.model.BoilerHotWater(model)
        boiler.setName("UI HVAC diagram boiler")
        self.assertTrue(plant_loop.addSupplyBranchForComponent(boiler))

        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "hvac-diagram-selection.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            sessions = ModelSessions()
            uploaded = _capture_uploaded_sessions(sessions)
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
                page.route(
                    "**/hvac/diagrams", lambda route: route.abort("connectionreset"), times=1
                )
                _open_hvac_operations(page)

                fan_button = page.locator(
                    f'#hvac-component-list button[data-component-handle="{fan.handle()}"]'
                )
                boiler_button = page.locator(
                    f'#hvac-component-list button[data-component-handle="{boiler.handle()}"]'
                )
                expect(fan_button).to_be_enabled()
                expect(fan_button).to_contain_text("UI HVAC diagram air loop")
                expect(boiler_button).to_be_enabled()
                expect(boiler_button).to_contain_text("UI HVAC diagram plant loop")
                expect(page.locator(".hvac-loop-card")).to_have_count(2)

                def expect_diagram_name(name):
                    page.wait_for_function(
                        """expected => [
                          ...document.querySelectorAll(
                            "#hvac-diagram-content .hvac-loop-diagram svg title"
                          )
                        ].some(title => title.textContent.includes(expected))""",
                        arg=f"Name: {name}",
                    )

                def session_object_name(handle):
                    optional = uploaded[0].model.getModelObject(str(handle))
                    self.assertTrue(optional.is_initialized())
                    return optional.get().nameString()

                def name_input(object_type):
                    schema = get_object_type(object_type)
                    field = next(
                        item for item in schema["fields"]
                        if item["name"] == "Name"
                    )
                    return page.locator(
                        f'.section-card[data-object-type="{object_type}"] '
                        f'input[data-field-id="{field["id"]}"]'
                    )

                expect_diagram_name("UI HVAC diagram fan")
                expect_diagram_name("UI HVAC diagram boiler")

                boiler_button.click()
                boiler_name_input = name_input("Boiler:HotWater")
                expect(boiler_name_input).to_be_visible()
                expect(boiler_name_input).to_have_value("UI HVAC diagram boiler")
                original_boiler_name = boiler_name_input.input_value()
                updated_boiler_name = f"{original_boiler_name} Edited"
                boiler_name_input.fill(updated_boiler_name)
                page.locator(
                    '.section-card[data-object-type="Boiler:HotWater"]'
                ).get_by_role("button", name="Save changes").click()
                expect(boiler_name_input).to_have_value(updated_boiler_name)
                expect(boiler_button).to_contain_text(updated_boiler_name)
                expect_diagram_name(updated_boiler_name)
                self.assertEqual(
                    session_object_name(boiler.handle()),
                    updated_boiler_name,
                )
                page.get_by_role("button", name="Undo").click()
                expect(boiler_name_input).to_have_value(original_boiler_name)
                expect(boiler_button).to_contain_text(original_boiler_name)
                expect_diagram_name(original_boiler_name)
                self.assertEqual(
                    session_object_name(boiler.handle()),
                    original_boiler_name,
                )

                fan_button.click()

                fan_name_input = name_input("Fan:ConstantVolume")
                expect(fan_name_input).to_have_value("UI HVAC diagram fan")
                original_fan_name = fan_name_input.input_value()
                updated_fan_name = f"{original_fan_name} Edited"
                fan_name_input.fill(updated_fan_name)
                page.locator(
                    '.section-card[data-object-type="Fan:ConstantVolume"]'
                ).get_by_role("button", name="Save changes").click()
                expect(fan_name_input).to_have_value(updated_fan_name)

                refreshed_fan = page.locator(
                    f'#hvac-component-list button[data-component-handle="{fan.handle()}"]'
                )
                expect(refreshed_fan).to_contain_text(updated_fan_name)
                expect_diagram_name(updated_fan_name)
                self.assertEqual(session_object_name(fan.handle()), updated_fan_name)
                expect(page.locator("#undo")).to_be_enabled()
                page.get_by_role("button", name="Undo").click()
                expect(fan_name_input).to_have_value(original_fan_name)
                expect(refreshed_fan).to_contain_text(original_fan_name)
                expect_diagram_name(original_fan_name)
                self.assertEqual(session_object_name(fan.handle()), original_fan_name)
                expect(
                    page.locator(
                        f'#hvac-component-list button[data-component-handle="{boiler.handle()}"]'
                    )
                ).to_contain_text("UI HVAC diagram plant loop")

                facility = page.get_by_role("button", name="Facility", exact=True)
                facility.click()
                page.route("**/hvac/diagrams", lambda route: None, times=1)
                with page.expect_request("**/hvac/diagrams"):
                    _open_hvac_operations(page)
                with page.expect_event(
                    "requestfailed", predicate=lambda request: request.url.endswith("/hvac/diagrams")
                ):
                    facility.click()
                expect(page.locator("#hvac-diagram-card")).to_be_hidden()
                _open_hvac_operations(page)
                expect(fan_button).to_be_visible()
                expect(page.locator("#hvac-diagram-status")).not_to_contain_text("Failed to fetch")

                self.assertEqual(page_errors, [])
                browser.close()

    def test_plant_topology_preview_cancel_confirm_audit_and_undo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        plant_loop = openstudio.model.PlantLoop(model)
        plant_loop.setName("UI HVAC connection loop")
        boiler = openstudio.model.BoilerHotWater(model)
        boiler.setName("UI HVAC connectable boiler")

        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "hvac-topology-preview.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            sessions = ModelSessions()
            uploaded = _capture_uploaded_sessions(sessions)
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
                page.locator("#plant-loop").select_option(label="UI HVAC connection loop")
                page.locator("#plant-side").select_option("Supply")
                page.locator("#plant-component").select_option(
                    label="Boiler:HotWater: UI HVAC connectable boiler"
                )
                page.get_by_role("button", name="Preview connection").click()
                expect(page.locator("#plant-preview-summary")).to_contain_text(
                    "UI HVAC connectable boiler"
                )
                expect(page.locator("#plant-preview-summary")).to_be_focused()

                session_id = uploaded[0].id

                def plant_membership(side):
                    current_model = sessions.get(session_id).model
                    current_loop = next(
                        item for item in current_model.getPlantLoops()
                        if item.nameString() == "UI HVAC connection loop"
                    )
                    current_component = _find_object_by_handle(
                        current_model, str(boiler.handle())
                    )
                    membership = (
                        current_loop.supplyComponent(current_component.handle())
                        if side == "Supply"
                        else current_loop.demandComponent(current_component.handle())
                    )
                    return membership.is_initialized()

                revision = sessions.get(session_id).revision
                audit_count = len(sessions.audit_entries(session_id))
                self.assertFalse(plant_membership("Supply"))
                self.assertFalse(plant_membership("Demand"))

                # Changing the selection dismisses the proposal without applying it.
                page.locator("#plant-component").select_option(value="")
                expect(page.locator("#plant-preview-result")).to_be_hidden()
                self.assertEqual(sessions.get(session_id).revision, revision)
                self.assertEqual(len(sessions.audit_entries(session_id)), audit_count)
                self.assertFalse(plant_membership("Supply"))

                page.locator("#plant-component").select_option(
                    label="Boiler:HotWater: UI HVAC connectable boiler"
                )
                page.get_by_role("button", name="Preview connection").click()
                expect(page.locator("#plant-confirm")).to_be_enabled()
                self.assertFalse(plant_membership("Supply"))
                page.get_by_role("button", name="Confirm and connect").click()
                expect(page.locator("#toast")).to_contain_text("Connected")
                expect(page.locator("#undo")).to_be_enabled()
                self.assertTrue(plant_membership("Supply"))

                entries = sessions.audit_entries(session_id)
                self.assertTrue(
                    any(
                        entry["action"] == "connect_hvac_component applied"
                        and entry["target"] == f"PlantLoop {plant_loop.handle()}"
                        and entry["inputs"]["side"] == "Supply"
                        for entry in entries
                    ),
                    entries,
                )

                page.get_by_role("button", name="Undo").click()
                expect(page.locator("#redo")).to_be_enabled()
                self.assertFalse(plant_membership("Supply"))
                self.assertEqual(page_errors, [])
                browser.close()
