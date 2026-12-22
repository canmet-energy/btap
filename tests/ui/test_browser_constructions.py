from __future__ import annotations

import importlib.util
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from wsgiref.simple_server import make_server

from btap.ui.catalog import get_object_type
from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_BROWSER_ENABLED = (
    importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)


@contextmanager
def _browser_model(test_case, model):
    import openstudio

    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp_dir:
        model_path = Path(temp_dir) / "constructions.osm"
        test_case.assertTrue(model.save(openstudio.path(str(model_path)), True))
        sessions = ModelSessions()
        uploaded_sessions = []
        create_session = sessions.create

        def capture_session(*args, **kwargs):
            session = create_session(*args, **kwargs)
            uploaded_sessions.append(session)
            return session

        sessions.create = capture_session
        server = make_server("127.0.0.1", 0, create_app(sessions))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, model_path, sessions, uploaded_sessions
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()


def _construction_model():
    import openstudio

    model = openstudio.model.Model()
    building = model.getBuilding()
    building.setName("UI construction building")

    set_object = openstudio.model.DefaultConstructionSet(model)
    set_object.setName("UI default construction set")

    first = openstudio.model.StandardOpaqueMaterial(model)
    first.setName("UI layer A")
    first.setThickness(0.1)
    second = openstudio.model.StandardOpaqueMaterial(model)
    second.setName("UI layer B")
    second.setThickness(0.2)
    replacement = openstudio.model.StandardOpaqueMaterial(model)
    replacement.setName("UI layer C")
    replacement.setThickness(0.3)

    construction = openstudio.model.Construction(model)
    construction.setName("UI layered construction")
    if not construction.setLayers([first, second]):
        raise AssertionError("OpenStudio rejected the valid opaque layer fixture")

    return model, {
        "building": str(building.handle()),
        "construction": str(construction.handle()),
        "construction_set": str(set_object.handle()),
        "first": str(first.handle()),
        "second": str(second.handle()),
        "replacement": str(replacement.handle()),
        "incompatible": str(set_object.handle()),
    }


def _open_construction(page):
    page.locator('.browser-group-toggle[data-group="constructions"]').click()
    page.get_by_role("button", name="Construction assemblies", exact=True).click()
    page.locator('.browser-type[data-object-type="Construction"]').click()
    page.locator("#object-list").get_by_role(
        "button", name="UI layered construction", exact=True
    ).click()


@unittest.skipUnless(
    _BROWSER_ENABLED,
    "Install Playwright and the OpenStudio SDK to run construction browser tests.",
)
class TestBrowserConstructions(unittest.TestCase):
    def test_default_set_assignment_edit_and_save_reopen(self):
        from playwright.sync_api import expect, sync_playwright

        model, handles = _construction_model()
        with _browser_model(self, model) as (web, model_path, _sessions, _uploaded):
            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text(
                    "Loaded constructions.osm"
                )

                page.locator(
                    '.browser-group-toggle[data-group="constructions"]'
                ).click()
                expect(page.get_by_role(
                    "button", name="Construction sets", exact=True
                )).to_be_visible()
                expect(page.get_by_role(
                    "button", name="Construction assemblies", exact=True
                )).to_be_visible()
                expect(page.get_by_role(
                    "button", name="Materials", exact=True
                )).to_be_visible()
                page.get_by_role(
                    "button", name="Construction sets", exact=True
                ).click()
                page.locator('.browser-type[data-object-type="DefaultConstructionSet"]').click()
                expect(page.locator("#object-list")).to_contain_text(
                    "UI default construction set"
                )

                page.locator('.browser-group-toggle[data-group="facility"]').click()
                page.locator('.browser-type[data-object-type="Building"]').click()
                page.locator("#object-list").get_by_role(
                    "button", name="UI construction building", exact=True
                ).click()
                building_field = next(
                    field for field in get_object_type("Building")["fields"]
                    if field["name"] == "Default Construction Set Name"
                )
                assignment = page.locator(
                    f'.section-card[data-object-type="Building"] '
                    f'[data-field-id="{building_field["id"]}"]'
                )
                assignment.select_option(value=handles["construction_set"])
                page.locator(
                    '.section-card[data-object-type="Building"]'
                ).get_by_role("button", name="Save changes").click()
                expect(assignment).to_have_value(handles["construction_set"])

                assignment.locator("xpath=..").locator(".link-action").click()
                expect(page.locator("#form-title")).to_have_text(
                    "DefaultConstructionSet: UI default construction set"
                )
                set_name = next(
                    field for field in get_object_type("DefaultConstructionSet")["fields"]
                    if field["name"] == "Name"
                )
                name_input = page.locator(
                    f'.section-card[data-object-type="DefaultConstructionSet"] '
                    f'[data-field-id="{set_name["id"]}"]'
                )
                name_input.fill("UI edited construction set")
                page.locator(
                    '.section-card[data-object-type="DefaultConstructionSet"]'
                ).get_by_role("button", name="Save changes").click()
                expect(name_input).to_have_value("UI edited construction set")

                page.reload()
                expect(page.locator("#model-state")).to_contain_text(
                    "Resumed model session"
                )
                page.locator('.browser-group-toggle[data-group="facility"]').click()
                page.locator('.browser-type[data-object-type="Building"]').click()
                page.locator("#object-list").get_by_role(
                    "button", name="UI construction building", exact=True
                ).click()
                reopened_assignment = page.locator(
                    f'.section-card[data-object-type="Building"] '
                    f'[data-field-id="{building_field["id"]}"]'
                )
                expect(reopened_assignment).to_have_value(handles["construction_set"])
                reopened_assignment.locator("xpath=..").locator(".link-action").click()
                expect(page.locator("#form-title")).to_have_text(
                    "DefaultConstructionSet: UI edited construction set"
                )
                self.assertEqual(page_errors, [])
                browser.close()

    def test_edit_replace_reorder_and_reopen_layer_stack(self):
        from playwright.sync_api import expect, sync_playwright

        model, handles = _construction_model()
        with _browser_model(self, model) as (web, model_path, _sessions, _uploaded):
            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                _open_construction(page)

                rows = page.locator(".construction-layer-row")
                expect(rows).to_have_count(2)
                page.get_by_role("button", name="Move layer 2 up").click()
                rows = page.locator(".construction-layer-row")
                rows.nth(1).locator("select").select_option(
                    value=handles["replacement"]
                )
                page.get_by_role("button", name="Save layer stack").click()
                expect(page.locator("#toast")).to_contain_text(
                    "Construction layer stack saved"
                )

                page.reload()
                expect(page.locator("#model-state")).to_contain_text(
                    "Resumed model session"
                )
                _open_construction(page)
                rows = page.locator(".construction-layer-row")
                expect(rows).to_have_count(2)
                self.assertEqual(
                    rows.nth(0).locator("select").evaluate(
                        "(select) => select.selectedOptions[0].textContent"
                    ),
                    "Material: UI layer B",
                )
                self.assertEqual(
                    rows.nth(1).locator("select").evaluate(
                        "(select) => select.selectedOptions[0].textContent"
                    ),
                    "Material: UI layer C",
                )
                self.assertEqual(page_errors, [])
                browser.close()

    def test_linked_material_inspection(self):
        from playwright.sync_api import expect, sync_playwright

        model, _handles = _construction_model()
        with _browser_model(self, model) as (web, model_path, _sessions, _uploaded):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                _open_construction(page)

                page.get_by_role("button", name="Inspect material").first.click()
                expect(page.locator("#form-title")).to_have_text("Material: UI layer A")
                thickness = next(
                    field for field in get_object_type("Material")["fields"]
                    if field["name"] == "Thickness"
                )
                expect(page.locator(
                    f'.section-card[data-object-type="Material"] '
                    f'[data-field-id="{thickness["id"]}"]'
                )).to_have_value("0.1")
                browser.close()

    def test_incompatible_layer_refusal_keeps_original_stack(self):
        from playwright.sync_api import expect, sync_playwright

        model, handles = _construction_model()
        with _browser_model(self, model) as (web, model_path, sessions, uploaded):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{web.server_port}")
                page.locator("#model-file").set_input_files(str(model_path))
                page.locator("#upload").click()
                _open_construction(page)

                layer = page.locator(".construction-layer-row select").first
                layer.evaluate(
                    """(select, value) => {
                      select.add(new Option("Default construction set", value));
                      select.value = value;
                      select.dispatchEvent(new Event("change", { bubbles: true }));
                    }""",
                    handles["incompatible"],
                )
                page.get_by_role("button", name="Save layer stack").click()
                expect(page.locator("#toast")).to_contain_text(
                    "must reference a material"
                )
                expect(page.locator(".construction-layer-row")).to_have_count(2)
                saved = sessions.get(uploaded[0].id).model.getConstructionByName(
                    "UI layered construction"
                )
                self.assertTrue(saved.is_initialized())
                original_layers = saved.get().layers()
                self.assertEqual(
                    [str(layer.handle()) for layer in original_layers],
                    [handles["first"], handles["second"]],
                )
                self.assertEqual(sessions.get(uploaded[0].id).revision, 0)
                browser.close()

