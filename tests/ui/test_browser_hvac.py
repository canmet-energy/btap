from __future__ import annotations

import importlib.util
import os
import re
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
    def test_air_loop_diagram_adds_removes_and_opens_zones(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName("UI zone branch loop")
        served = openstudio.model.ThermalZone(model)
        served.setName("UI currently served zone")
        unserved = openstudio.model.ThermalZone(model)
        unserved.setName("UI currently unserved zone")
        self.assertTrue(loop.addBranchForZone(served))
        loop.zoneSplitter().setName("UI zone splitter")
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "diagram-zone-branches.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            uploaded = _capture_uploaded_sessions(sessions)
            web = make_server(
                "127.0.0.1",
                0,
                create_app(sessions, hvac_authoring=HVACAuthoring()),
            )
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(_stop_server, web, thread)
            authoring = HVACAuthoring()

            def zone_loops():
                return {
                    item["name"]: (item["air_loop"] or {}).get("handle")
                    for item in authoring.air_zones(uploaded[0].model)
                }

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(path))
                page.locator("#upload").click()
                expect(page.locator("#toast")).to_contain_text("loaded")

                page.route("**/api/hvac/templates", lambda route: route.abort(), times=1)
                page.reload()
                expect(page.locator("#model-state")).to_contain_text("Resumed model session")
                _open_hvac_operations(page)
                diagram = page.locator(f'[data-loop-handle="{loop.handle()}"]')

                diagram.get_by_role(
                    "button", name="View or edit thermal zone: UI currently served zone"
                ).click()
                dialog = page.locator("#inspector-panel")
                expect(dialog).to_contain_text("UI currently served zone")
                expect(dialog.locator(".section-card")).to_have_count(1)
                dialog.get_by_role("button", name="Close").click()
                expect(dialog).to_be_hidden()

                # The demand junction is the loop's real zone splitter; it opens
                # from the diagram but stays out of the component list.
                splitter = diagram.locator(
                    f'g[data-component-handle="{loop.zoneSplitter().handle()}"]'
                )
                expect(splitter).to_have_attribute("role", "button")
                splitter.click()
                expect(page.locator("#form-title")).to_contain_text("UI zone splitter")
                page.keyboard.press("Escape")
                expect(dialog).to_be_hidden()
                expect(page.locator(
                    f'#hvac-component-list [data-component-handle="{loop.zoneSplitter().handle()}"]'
                )).to_have_count(0)

                diagram.get_by_role("button", name="Add a thermal zone to UI zone branch loop").click()
                dialog = page.locator("dialog[open]").last
                dialog.get_by_label("Thermal zone").select_option(label="UI currently unserved zone")
                dialog.get_by_role("button", name="Preview zone edit").click()
                review = dialog.locator(".air-zone-batch-review")
                expect(review).to_contain_text("OpenStudio will make these changes")
                review.get_by_role("button", name="Confirm zone edit").click()
                expect(dialog).to_be_hidden()
                self.assertEqual(zone_loops()["UI currently unserved zone"], str(loop.handle()))

                # Two zones: the demand side opens collapsed, and expands on demand.
                remove = diagram.get_by_role(
                    "button", name="Remove UI currently served zone from UI zone branch loop"
                )
                expect(diagram.locator(".collapsed-branch")).to_contain_text("2 zones")
                expect(remove).to_have_count(0)
                diagram.locator(".collapsed-branch").click()
                collapse = diagram.get_by_role("button", name="Collapse the demand branches")
                expect(collapse).to_have_count(2)
                expect(collapse.first).to_be_focused()
                remove.click()
                dialog = page.locator("dialog[open]").last
                review = dialog.locator(".air-zone-batch-review")
                expect(review).to_contain_text("Remove:")
                confirm = review.get_by_role("button", name="Confirm zone edit")
                expect(confirm).to_be_disabled()
                review.get_by_role(
                    "checkbox", name="I reviewed the listed AirLoop equipment that will be removed"
                ).check()
                confirm.click()
                expect(dialog).to_be_hidden()
                self.assertIsNone(zone_loops()["UI currently served zone"])
                expect(
                    diagram.get_by_role("button", name="Remove UI currently served zone from UI zone branch loop")
                ).to_have_count(0)

                page.get_by_role("button", name="Undo").click()
                expect(page.get_by_role("button", name="Redo")).to_be_enabled()
                self.assertEqual(zone_loops()["UI currently served zone"], str(loop.handle()))
                self.assertEqual(zone_loops()["UI currently unserved zone"], str(loop.handle()))
                self.assertEqual(page_errors, [])
                browser.close()

    def test_zone_equipment_diagram_adds_removes_and_connects_water_baseboard(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName("UI equipment air loop")
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI equipment target zone")
        self.assertTrue(loop.addBranchForZone(zone))
        plant_loop = openstudio.model.PlantLoop(model)
        plant_loop.setName("UI equipment hot-water loop")
        reusable = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
        reusable.setName("UI reusable zone baseboard")
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "diagram-zone-equipment.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            uploaded = _capture_uploaded_sessions(sessions)
            web = make_server(
                "127.0.0.1",
                0,
                create_app(sessions, hvac_authoring=HVACAuthoring()),
            )
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(_stop_server, web, thread)
            authoring = HVACAuthoring()

            def handles():
                return {
                    item["handle"] for item in
                    authoring.zone_equipment(uploaded[0].model, str(zone.handle()))["items"]
                }

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(path))
                page.locator("#upload").click()
                expect(page.locator("#toast")).to_contain_text("loaded")
                _open_hvac_operations(page)

                zone_add = page.locator(
                    f'[data-zone-equipment-add="{zone.handle()}"]'
                ).first
                expect(zone_add).to_be_visible()
                zone_add.click()
                dialog = page.locator("dialog[open]").last
                dialog.get_by_label("Equipment", exact=True).select_option(
                    label="ZoneHVAC:Baseboard:Convective:Electric: UI reusable zone baseboard"
                )
                dialog.get_by_role("button", name="Preview equipment change").click()
                review = dialog.locator(".air-zone-batch-review")
                expect(review).to_contain_text("UI reusable zone baseboard")
                review.get_by_role("button", name="Confirm equipment change").click()
                expect(dialog).to_be_hidden()
                self.assertEqual(handles(), {str(reusable.handle())})

                zone_add = page.locator(
                    f'[data-zone-equipment-add="{zone.handle()}"]'
                ).first
                zone_add.click()
                dialog = page.locator("dialog[open]").last
                dialog.get_by_label("Equipment", exact=True).select_option("new:electric_baseboard")
                dialog.get_by_role("button", name="Preview equipment change").click()
                review = dialog.locator(".air-zone-batch-review")
                review.get_by_role("button", name="Confirm equipment change").click()
                expect(dialog).to_be_hidden()
                current = handles()
                self.assertEqual(len(current), 2)
                electric = next(handle for handle in current if handle != str(reusable.handle()))

                remove = page.locator(
                    f'[data-zone-equipment-remove="{electric}"]'
                ).first
                expect(remove).to_be_visible()
                remove.click()
                dialog = page.locator("dialog[open]").last
                expect(dialog).to_contain_text("The object remains in the model")
                dialog.get_by_role("button", name="Confirm equipment change").click()
                expect(dialog).to_be_hidden()
                self.assertEqual(handles(), {str(reusable.handle())})
                self.assertIn(
                    electric,
                    {str(item.handle()) for item in uploaded[0].model.objects()},
                )

                zone_add = page.locator(
                    f'[data-zone-equipment-add="{zone.handle()}"]'
                ).first
                zone_add.click()
                dialog = page.locator("dialog[open]").last
                dialog.get_by_label("Equipment", exact=True).select_option("new:hot_water_baseboard")
                dialog.get_by_label("Hot-water plant loop").select_option(
                    str(plant_loop.handle())
                )
                dialog.get_by_role("button", name="Preview equipment change").click()
                review = dialog.locator(".air-zone-batch-review")
                expect(review).to_contain_text("Connect the water coil to plant loop")
                review.get_by_role("button", name="Confirm equipment change").click()
                expect(dialog).to_be_hidden()
                self.assertEqual(len(handles()), 2)
                self.assertTrue(
                    any(
                        item.to_CoilHeatingWaterBaseboard().is_initialized()
                        for item in uploaded[0].model.getPlantLoops()[0].demandComponents()
                    ),
                    "the hot-water baseboard coil is connected to its plant loop",
                )
                self.assertEqual(page_errors, [])
                browser.close()

    def test_readding_a_single_zone_defaults_to_a_new_diffuser(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName("UI single zone loop")
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI only zone")
        self.assertTrue(loop.addBranchForZone(
            zone,
            openstudio.model.AirTerminalSingleDuctConstantVolumeNoReheat(
                model, model.alwaysOnDiscreteSchedule()
            ),
        ))
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "single-zone.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            uploaded = _capture_uploaded_sessions(sessions)
            web = make_server(
                "127.0.0.1", 0, create_app(sessions, hvac_authoring=HVACAuthoring()),
            )
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(_stop_server, web, thread)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(path))
                page.locator("#upload").click()
                expect(page.locator("#toast")).to_contain_text("loaded")
                _open_hvac_operations(page)
                diagram = page.locator(f'[data-loop-handle="{loop.handle()}"]')

                diagram.get_by_role(
                    "button", name="Remove UI only zone from UI single zone loop"
                ).click()
                dialog = page.locator("dialog[open]").last
                dialog.get_by_role(
                    "checkbox", name="I reviewed the listed AirLoop equipment that will be removed"
                ).check()
                dialog.get_by_role("button", name="Confirm zone edit").click()
                expect(dialog).to_be_hidden()

                diagram.get_by_role("button", name="Add a thermal zone to UI single zone loop").click()
                dialog = page.locator("dialog[open]").last
                dialog.get_by_label("Thermal zone").select_option(label="UI only zone")
                terminal = dialog.get_by_label("Air terminal")
                expect(terminal.locator("option:checked")).to_have_text(
                    "New Diffuser (uncontrolled)"
                )
                expect(terminal.locator("option")).to_contain_text([
                    "New Diffuser (uncontrolled)",
                    "No terminal (supply air goes straight to the zone)",
                ])
                dialog.get_by_role("button", name="Preview zone edit").click()
                expect(dialog.locator(".air-zone-terminal")).to_contain_text(
                    "Air terminal: Diffuser (uncontrolled)"
                )
                dialog.get_by_role("button", name="Confirm zone edit").click()
                expect(dialog).to_be_hidden()
                expect(diagram).to_contain_text("Diffuser (uncontrolled)")
                expect(diagram).not_to_contain_text("No terminal")

                restored = uploaded[0].model.getThermalZoneByName("UI only zone").get()
                self.assertEqual(
                    restored.airLoopHVACTerminal().get().iddObject().name(),
                    "OS:AirTerminal:SingleDuct:ConstantVolume:NoReheat",
                )

                diagram.get_by_role("button", name="Add a thermal zone to UI single zone loop").click()
                dialog = page.locator("dialog[open]").last
                expect(dialog).to_contain_text("Every thermal zone is already on this air loop")
                browser.close()

    def test_dx_coil_reference_dialog_edits_copies_creates_and_protects_curves(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.exampleModel()
        (coil,) = model.getCoilCoolingDXSingleSpeeds()
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "dx-reference.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            uploaded = _capture_uploaded_sessions(sessions)
            web = make_server("127.0.0.1", 0, create_app(sessions, hvac_authoring=HVACAuthoring()))
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(_stop_server, web, thread)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(path))
                page.locator("#upload").click()
                expect(page.locator("#toast")).to_have_text("Model loaded into a temporary server-side session.")
                _open_hvac_operations(page)
                page.locator(f'.hvac-loop-diagram g[data-component-handle="{coil.handle()}"]').click()
                # Component properties open in the side panel; the reference
                # picker and its own property view are modal dialogs.
                dialogs = page.locator("dialog[open]")
                parent = page.locator("#inspector-panel")
                parent.get_by_label("Name", exact=True).fill("DX coil with updated PLF")
                field_label = "Part Load Fraction Correlation Curve Name"
                parent.get_by_label(field_label, exact=True).click()
                reference = dialogs.nth(0)
                picker = reference.get_by_role("combobox", name=field_label)
                original = picker.input_value()
                self.assertTrue(original)
                reference.get_by_role("button", name="Preview deletion").click()
                expect(reference.get_by_role("status")).to_contain_text("in use")

                reference.get_by_role("button", name="View or edit properties").click()
                child = dialogs.nth(1)
                coefficient = child.get_by_label("Coefficient1 Constant", exact=True)
                expect(coefficient).to_be_enabled()
                coefficient.fill("0.81")
                child.get_by_role("button", name="Save changes").click()
                expect(child.get_by_role("status")).to_contain_text("saved")
                child.get_by_role("button", name="Close", exact=True).click()

                reference.get_by_role("button", name="Preview copy").click()
                reference.get_by_role("button", name="Confirm change").click()
                expect(picker.locator("option:checked")).to_contain_text("(copy)")
                copied = sessions.read_object(uploaded[0].id, picker.input_value())
                self.assertAlmostEqual(float(copied["values"]["N1"]), 0.81)
                reference.get_by_role("button", name="Preview deletion").click()
                reference.get_by_role("button", name="Confirm change").click()
                expect(picker).to_have_value("")

                reference.get_by_role("button", name="New object").click()
                reference.get_by_role("combobox", name="Object type").select_option("Curve:Quadratic")
                form = reference.locator("form")
                form.get_by_label("Name", exact=True).fill("New PLF curve")
                for label, value in {
                    "Coefficient1 Constant": "0.85",
                    "Coefficient2 x": "0.15",
                    "Coefficient3 x**2": "0",
                    "Minimum Value of x": "0",
                    "Maximum Value of x": "1",
                }.items():
                    form.get_by_label(label, exact=True).fill(value)
                form.get_by_role("button", name="Create object").click()
                expect(picker.locator("option:checked")).to_contain_text("New PLF curve")
                new_handle = picker.input_value()
                reference.get_by_role("button", name="Use selection").click()
                expect(parent.get_by_label("Name", exact=True)).to_have_value("DX coil with updated PLF")
                def coil_reference():
                    return sessions.read_object(
                        uploaded[0].id, str(coil.handle())
                    )["reference_links"]["A10"]["handle"]

                self.assertEqual(coil_reference(), original)
                parent.get_by_role("button", name="Save changes").click()
                expect(page.locator("#toast")).to_contain_text("saved")
                trigger = parent.get_by_label(field_label, exact=True)
                expect(trigger).to_have_text("New PLF curve")
                expect(trigger).to_have_attribute("title", re.compile(r"^Curve:Quadratic: New PLF curve\."))
                self.assertEqual(coil_reference(), new_handle)

    def test_fan_schedule_reference_dialog_copies_ruleset_parts_and_creates_schedule(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.exampleModel()
        (fan,) = model.getFanConstantVolumes()
        ruleset = openstudio.model.ScheduleRuleset(model, 1.0)
        ruleset.setName("Fan availability")
        rule = openstudio.model.ScheduleRule(ruleset)
        rule.setApplySaturday(True)
        rule.daySchedule().addValue(openstudio.Time(0, 24), 0.0)
        self.assertTrue(fan.setAvailabilitySchedule(ruleset))
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "fan-schedule-reference.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            uploaded = _capture_uploaded_sessions(sessions)
            web = make_server("127.0.0.1", 0, create_app(sessions, hvac_authoring=HVACAuthoring()))
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(_stop_server, web, thread)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(path))
                page.locator("#upload").click()
                expect(page.locator("#toast")).to_have_text("Model loaded into a temporary server-side session.")
                _open_hvac_operations(page)
                page.locator(f'.hvac-loop-diagram g[data-component-handle="{fan.handle()}"]').click()
                dialogs = page.locator("dialog[open]")
                field_label = "Availability Schedule Name"
                page.locator("#inspector-panel").get_by_label(field_label, exact=True).click()
                reference = dialogs.nth(0)
                picker = reference.get_by_role("combobox", name=field_label)
                self.assertEqual(picker.input_value(), str(ruleset.handle()))

                reference.get_by_role("button", name="Preview deletion").click()
                expect(reference.get_by_role("status")).to_contain_text("in use")

                reference.get_by_role("button", name="Preview copy").click()
                expect(reference.get_by_text("Existing objects and references will not change.")).to_be_visible()
                review = reference.locator(".object-review-list")
                expect(review).to_contain_text("Schedule:Ruleset")
                expect(review).to_contain_text("Schedule:Rule:")
                expect(review).to_contain_text("Schedule:Day")
                reference.get_by_role("button", name="Confirm change").click()
                expect(picker.locator("option:checked")).to_contain_text("(copy)")
                copy_handle = picker.input_value()
                copied = sessions.read_object(uploaded[0].id, copy_handle)
                self.assertEqual(copied["type"], "Schedule:Ruleset")
                reference.get_by_role("button", name="Preview deletion").click()
                reference.get_by_role("button", name="Confirm change").click()
                expect(picker).to_have_value("")

                reference.get_by_role("button", name="New object").click()
                reference.get_by_role("combobox", name="Object type").select_option("Schedule:Constant")
                form = reference.locator("form")
                form.get_by_label("Name", exact=True).fill("Fan always on")
                form.get_by_label("Value", exact=True).fill("1")
                form.get_by_role("button", name="Create object").click()
                expect(picker.locator("option:checked")).to_contain_text("Fan always on")
                created = sessions.read_object(uploaded[0].id, picker.input_value())
                self.assertEqual(created["type"], "Schedule:Constant")

    def test_other_hvac_lists_what_the_diagrams_do_not_draw_with_icons(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        fan = openstudio.model.FanConstantVolume(model, model.alwaysOnDiscreteSchedule())
        self.assertTrue(fan.addToNode(air_loop.supplyOutletNode()))
        plant_loop = openstudio.model.PlantLoop(model)
        pipe = openstudio.model.PipeAdiabatic(model)
        self.assertTrue(plant_loop.addSupplyBranchForComponent(pipe))
        openstudio.model.CoilHeatingElectric(model).setName("Orphan coil")

        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "other-hvac.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            sessions = ModelSessions()
            web = make_server(
                "127.0.0.1", 0, create_app(sessions, hvac_authoring=HVACAuthoring())
            )
            web_thread = threading.Thread(target=web.serve_forever, daemon=True)
            web_thread.start()
            self.addCleanup(_stop_server, web, web_thread)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                _open_hvac_operations(page)
                page.locator('#browser-subtabs button[data-nav-key="hvac-other"]').click()

                types = page.locator("#browser-types .browser-type")
                expect(types.first).to_be_visible()
                listed = types.evaluate_all("tabs => tabs.map(tab => tab.dataset.objectType)")
                # The diagram draws the fan, loops and nodes; a coil on no loop,
                # pipes and junctions are listed.
                for kind in ("Coil:Heating:Electric", "Pipe:Adiabatic", "Connector:Mixer",
                             "AirLoopHVAC:ZoneSplitter"):
                    self.assertIn(kind, listed)
                for kind in ("Fan:ConstantVolume", "AirLoopHVAC", "PlantLoop", "Node",
                             "Connection"):
                    self.assertNotIn(kind, listed)
                pipe_tab = page.locator('#browser-types [data-object-type="Pipe:Adiabatic"]')
                expect(pipe_tab.locator("img.type-icon")).to_have_count(1)
                pipe_tab.click()
                expect(page.locator("#object-list .object-row img.type-icon").first).to_be_visible()
                browser.close()
            self.assertEqual(page_errors, [])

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

                subtabs = page.locator("#browser-subtabs")
                # Loops and their equipment are reached through the diagrams.
                expect(subtabs.locator('button[data-nav-key^="hvac-"]')).to_have_count(2)
                expect(subtabs.locator('button[data-nav-key="hvac-curves"]')).to_be_visible()
                expect(subtabs.locator('button[data-nav-key="hvac-other"]')).to_be_visible()
                expect(subtabs.locator(".browser-type")).to_have_count(0)
                expect(subtabs).not_to_contain_text("DefaultSurfaceConstructions")
                expect(page.locator("#browser-types")).to_be_hidden()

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

                dialog = page.locator("#inspector-panel")
                air_loop_button = page.get_by_role(
                    "button", name="View or edit AirLoopHVAC: UI HVAC diagram air loop"
                )
                air_loop_button.press("Enter")
                expect(name_input("AirLoopHVAC")).to_have_value(air_loop.nameString())
                page.keyboard.press("Escape")
                expect(air_loop_button).to_be_focused()

                plant_loop_button = page.get_by_role(
                    "button", name="View or edit PlantLoop: UI HVAC diagram plant loop"
                )
                plant_loop_button.click()
                plant_name = name_input("PlantLoop")
                expect(plant_name).to_have_value(plant_loop.nameString())
                plant_name.fill("Renamed plant loop")
                dialog.get_by_role("button", name="Save changes").click()
                renamed_loop_button = page.get_by_role(
                    "button", name="View or edit PlantLoop: Renamed plant loop"
                )
                expect(renamed_loop_button).to_have_count(1)
                self.assertEqual(session_object_name(plant_loop.handle()), "Renamed plant loop")
                page.keyboard.press("Escape")
                expect(renamed_loop_button).to_be_focused()
                page.get_by_role("button", name="Undo").click()
                expect(plant_loop_button).to_be_visible()

                page.locator(
                    f'.hvac-loop-diagram g[data-component-handle="{boiler.handle()}"]'
                ).click()
                expect(name_input("Boiler:HotWater")).to_have_value(
                    "UI HVAC diagram boiler"
                )
                page.keyboard.press("Escape")
                expect(dialog).to_be_hidden()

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

                fan_cell = page.locator(
                    f'.hvac-loop-diagram g[data-component-handle="{fan.handle()}"]'
                )
                expect(fan_cell).to_have_attribute("role", "button")
                fan_cell.press("Enter")

                expect(dialog).to_be_visible()
                expect(dialog).to_have_accessible_name("Fan ConstantVolume: UI HVAC diagram fan")
                fan_name_input = name_input("Fan:ConstantVolume")
                expect(fan_name_input).to_have_value("UI HVAC diagram fan")
                original_fan_name = fan_name_input.input_value()
                updated_fan_name = f"{original_fan_name} Edited"
                fan_name_input.fill(updated_fan_name)
                self.assertEqual(session_object_name(fan.handle()), original_fan_name)
                dialog.get_by_role("button", name="Save changes").click()
                expect(dialog).to_have_accessible_name(
                    f"Fan ConstantVolume: {updated_fan_name}"
                )

                refreshed_fan = page.locator(
                    f'#hvac-component-list button[data-component-handle="{fan.handle()}"]'
                )
                expect(refreshed_fan).to_contain_text(updated_fan_name)
                expect_diagram_name(updated_fan_name)
                self.assertEqual(session_object_name(fan.handle()), updated_fan_name)
                # The side panel stays usable beside Undo and refreshes with it.
                expect(page.locator("#undo")).to_be_enabled()
                page.get_by_role("button", name="Undo").click()
                expect(fan_name_input).to_have_value(original_fan_name)
                page.keyboard.press("Escape")
                expect(dialog).to_be_hidden()
                expect(fan_cell).to_be_focused()
                expect(refreshed_fan).to_contain_text(original_fan_name)
                expect_diagram_name(original_fan_name)
                self.assertEqual(session_object_name(fan.handle()), original_fan_name)
                fan_cell.click()
                expect(fan_name_input).to_have_value(original_fan_name)
                dialog.get_by_role("button", name="Close", exact=True).click()
                expect(dialog).to_be_hidden()
                expect(
                    page.locator(
                        f'#hvac-component-list button[data-component-handle="{boiler.handle()}"]'
                    )
                ).to_contain_text("UI HVAC diagram plant loop")

                facility = page.get_by_role("button", name="Facility", exact=True)
                facility.click()
                page.route("**/hvac/diagrams", lambda route: None, times=1)
                # One click: "HVAC systems" already loads the diagrams, and a
                # second click would restart (and so abort) the held request early.
                with page.expect_request("**/hvac/diagrams"):
                    page.get_by_role("button", name="HVAC systems", exact=True).click()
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
                boiler_drag = page.locator(
                    f'#hvac-component-list button[data-component-handle="{boiler.handle()}"]'
                )
                expect(boiler_drag).to_be_enabled()
                expect(boiler_drag).to_have_attribute("draggable", "true")
                supply_drop = page.locator(
                    f'.hvac-loop-drop-target[data-loop-handle="{plant_loop.handle()}"]'
                    '[data-side="Supply"]'
                )
                expect(supply_drop).to_be_visible()
                page.evaluate(
                    """([source, target]) => {
                      const dataTransfer = new DataTransfer();
                      source.dispatchEvent(new DragEvent("dragstart", {
                        bubbles: true,
                        dataTransfer,
                      }));
                      target.dispatchEvent(new DragEvent("dragover", {
                        bubbles: true,
                        cancelable: true,
                        dataTransfer,
                      }));
                      target.dispatchEvent(new DragEvent("drop", {
                        bubbles: true,
                        cancelable: true,
                        dataTransfer,
                      }));
                    }""",
                    [boiler_drag.element_handle(), supply_drop.element_handle()],
                )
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
