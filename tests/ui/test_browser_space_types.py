from __future__ import annotations

import importlib.util
import os
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from wsgiref.simple_server import make_server

from btap.ui.catalog import get_object_type
from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_E2E_ENABLED = (
    os.environ.get("BTAP_UI_E2E") == "1"
    and importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)


def _space_type_model():
    import openstudio

    model = openstudio.model.Model()
    old_construction_set = openstudio.model.DefaultConstructionSet(model)
    old_construction_set.setName("UI original construction defaults")
    new_construction_set = openstudio.model.DefaultConstructionSet(model)
    new_construction_set.setName("UI replacement construction defaults")
    old_schedule_set = openstudio.model.DefaultScheduleSet(model)
    old_schedule_set.setName("UI original schedule defaults")
    new_schedule_set = openstudio.model.DefaultScheduleSet(model)
    new_schedule_set.setName("UI replacement schedule defaults")
    first_schedule = openstudio.model.ScheduleRuleset(model)
    first_schedule.setName("UI first lighting schedule")
    second_schedule = openstudio.model.ScheduleRuleset(model)
    second_schedule.setName("UI second lighting schedule")

    space_types = []
    for name in ("UI office", "UI classroom", "UI storage"):
        space_type = openstudio.model.SpaceType(model)
        space_type.setName(name)
        if not space_type.setDefaultConstructionSet(old_construction_set):
            raise AssertionError("Could not assign the initial construction defaults")
        if not space_type.setDefaultScheduleSet(old_schedule_set):
            raise AssertionError("Could not assign the initial schedule defaults")
        space_types.append(space_type)

    load_handles = []
    for index, (space_type, schedule) in enumerate(
        zip(space_types, (first_schedule, second_schedule, first_schedule), strict=True),
        start=1,
    ):
        definition = openstudio.model.LightsDefinition(model)
        definition.setName(f"UI lighting definition {index}")
        if not definition.setLightingLevel(100.0):
            raise AssertionError("Could not configure the test lighting load")
        lights = openstudio.model.Lights(definition)
        lights.setName(f"UI assigned lights {index}")
        if not lights.setSpaceType(space_type):
            raise AssertionError("Could not assign the test load to its SpaceType")
        if not lights.setSchedule(schedule):
            raise AssertionError("Could not assign the test load schedule")
        load_handles.append(str(lights.handle()))

    return model, {
        "space_types": [str(item.handle()) for item in space_types],
        "construction_sets": {
            "old": str(old_construction_set.handle()),
            "new": str(new_construction_set.handle()),
        },
        "schedule_sets": {
            "old": str(old_schedule_set.handle()),
            "new": str(new_schedule_set.handle()),
        },
        "invalid_construction": str(first_schedule.handle()),
        "loads": load_handles,
    }


def _field_id(object_type: str, name: str) -> str:
    return next(
        field["id"]
        for field in get_object_type(object_type)["fields"]
        if field["name"] == name
    )


def _open_space_types(page):
    page.locator('.browser-group-toggle[data-group="space_types"]').click()


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserSpaceTypes(unittest.TestCase):
    @contextmanager
    def _open_model(self, model):
        import openstudio
        from playwright.sync_api import sync_playwright

        with TemporaryDirectory(dir=Path(__file__).parent) as temp_dir:
            model_path = Path(temp_dir) / "space-types.osm"
            self.assertTrue(model.save(openstudio.path(str(model_path)), True))
            sessions = ModelSessions()
            uploaded = []
            create_session = sessions.create

            def capture_session(*args, **kwargs):
                session = create_session(*args, **kwargs)
                uploaded.append(session)
                return session

            sessions.create = capture_session
            web = make_server("127.0.0.1", 0, create_app(sessions))
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    page = browser.new_page()
                    page_errors = []
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{web.server_port}")
                    page.locator("#model-file").set_input_files(str(model_path))
                    page.locator("#upload").click()
                    try:
                        yield page, browser, page_errors, sessions, uploaded
                    finally:
                        browser.close()
            finally:
                web.shutdown()
                thread.join(timeout=5)
                web.server_close()

    def test_selected_assignments_undo_and_reopen(self):
        from playwright.sync_api import expect

        model, handles = _space_type_model()
        field_id = _field_id("SpaceType", "Default Construction Set Name")
        with self._open_model(model) as (
            page, _browser, page_errors, sessions, uploaded,
        ):
            expect(page.locator("#model-state")).to_contain_text("Loaded")
            _open_space_types(page)
            rows = page.locator(".space-type-grid tbody tr")
            expect(rows).to_have_count(3)

            selected = handles["space_types"][:2]
            for handle in selected:
                page.locator(
                    f'tr[data-space-type-handle="{handle}"] .space-type-select'
                ).check()
            page.locator("#space-type-assignment-field").select_option(field_id)
            page.locator("#space-type-assignment-value").select_option(
                handles["construction_sets"]["new"]
            )
            page.get_by_role("button", name="Review change").click()
            summary = page.locator("#space-type-confirmation-summary")
            expect(summary).to_contain_text("UI office")
            expect(summary).to_contain_text("UI classroom")
            page.get_by_role("button", name="Confirm assignment").click()

            for handle in selected:
                expect(page.locator(
                    f'tr[data-space-type-handle="{handle}"]'
                ).locator("td").nth(5)).to_contain_text(
                    "UI replacement construction defaults"
                )
            unselected = handles["space_types"][2]
            expect(page.locator(
                f'tr[data-space-type-handle="{unselected}"]'
            ).locator("td").nth(5)).to_contain_text("UI original construction defaults")

            comparison = sessions.space_type_comparison(uploaded[0].id)
            first = next(
                item for item in comparison["items"] if item["handle"] == selected[0]
            )
            self.assertEqual(len(first["loads"]), 1)
            self.assertEqual(first["loads"][0]["handle"], handles["loads"][0])
            self.assertEqual(
                first["loads"][0]["schedules"][0]["name"],
                "UI first lighting schedule",
            )

            page.get_by_role("button", name="Undo").click()
            for handle in selected:
                expect(page.locator(
                    f'tr[data-space-type-handle="{handle}"]'
                ).locator("td").nth(5)).to_contain_text(
                    "UI original construction defaults"
                )
            page.reload()
            expect(page.locator("#model-state")).to_contain_text("Resumed model session")
            _open_space_types(page)
            for handle in handles["space_types"]:
                expect(page.locator(
                    f'tr[data-space-type-handle="{handle}"]'
                ).locator("td").nth(5)).to_contain_text(
                    "UI original construction defaults"
                )

            self.assertEqual(page_errors, [])

    def test_incompatible_assignment_is_rejected_without_partial_changes(self):
        from playwright.sync_api import expect

        model, handles = _space_type_model()
        field_id = _field_id("SpaceType", "Default Construction Set Name")
        with self._open_model(model) as (
            page, _browser, page_errors, sessions, uploaded,
        ):
            _open_space_types(page)
            selected = handles["space_types"][:2]
            for handle in selected:
                page.locator(
                    f'tr[data-space-type-handle="{handle}"] .space-type-select'
                ).check()
            page.locator("#space-type-assignment-field").select_option(field_id)
            invalid_target = page.locator("#space-type-assignment-value")
            invalid_target.evaluate(
                """(select, handle) => {
                  select.add(new Option("ScheduleRuleset: incompatible", handle));
                }""",
                handles["invalid_construction"],
            )
            invalid_target.select_option(handles["invalid_construction"])
            page.get_by_role("button", name="Review change").click()
            page.get_by_role("button", name="Confirm assignment").click()

            expect(page.locator("#toast")).to_contain_text(
                "Selected object is not allowed for Default Construction Set Name"
            )
            session = sessions.get(uploaded[0].id)
            self.assertEqual(session.revision, 0)
            comparison = sessions.space_type_comparison(session.id)
            by_handle = {item["handle"]: item for item in comparison["items"]}
            construction_field = _field_id("SpaceType", "Default Construction Set Name")
            for handle in handles["space_types"]:
                self.assertEqual(
                    by_handle[handle]["assignments"][construction_field]["handle"],
                    handles["construction_sets"]["old"],
                )
            self.assertEqual(page_errors, [])


if __name__ == "__main__":
    unittest.main()
