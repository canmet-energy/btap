from __future__ import annotations

import importlib.util
import os
import shutil
import threading
import unittest
from pathlib import Path
from uuid import uuid4
from wsgiref.simple_server import make_server

from btap.ui.catalog import get_object_type
from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_E2E_ENABLED = (
    os.environ.get("BTAP_UI_E2E") == "1"
    and importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)


def _workspace(test_case):
    directory = Path(__file__).parent / f".facility-browser-{uuid4().hex}"
    directory.mkdir()
    test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    return directory


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _facility_model(openstudio):
    model = openstudio.model.Model()
    building = model.getBuilding()
    building.setName("UI hierarchy building")
    if not building.setNorthAxis(0):
        raise AssertionError("Could not set the building north axis")

    story = openstudio.model.BuildingStory(model)
    story.setName("UI original story")
    spaces = []
    for name in ("UI lobby", "UI office"):
        space = openstudio.model.Space(model)
        space.setName(name)
        if not space.setBuildingStory(story):
            raise AssertionError(f"Could not assign {name} to the test story")
        spaces.append(space)
    return model


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserFacility(unittest.TestCase):
    def test_edit_building_and_story_save_reopen_keeps_spaces_linked(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        workspace = _workspace(self)
        model_path = workspace / "facility.osm"
        model = _facility_model(openstudio)
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))
        server = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(_stop_server, server, thread)
        page_errors = []

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.locator("#model-file").set_input_files(str(model_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded facility.osm")

            page.locator('.browser-group-toggle[data-group="facility"]').click()
            expect(page.locator("#facility-tools")).to_be_visible()
            story_card = page.locator(".facility-story").filter(
                has_text="UI original story"
            )
            expect(story_card.locator(".facility-space")).to_have_count(2)
            expect(story_card).to_contain_text("UI lobby")
            expect(story_card).to_contain_text("UI office")

            page.get_by_role(
                "button", name="Edit story: UI original story"
            ).click()
            story_name = next(
                field for field in get_object_type("BuildingStory")["fields"]
                if field["name"] == "Name"
            )
            story_name_input = page.locator(
                f'.section-card[data-object-type="BuildingStory"] '
                f'[data-field-id="{story_name["id"]}"]'
            )
            story_name_input.fill("UI renamed story")
            page.locator(
                '.section-card[data-object-type="BuildingStory"]'
            ).get_by_role("button", name="Save changes").click()
            expect(page.locator("#facility-tools")).to_contain_text("UI renamed story")

            page.get_by_role(
                "button", name="Edit building: UI hierarchy building"
            ).click()
            north_axis = next(
                field for field in get_object_type("Building")["fields"]
                if field["name"] == "North Axis"
            )
            north_axis_input = page.locator(
                f'.section-card[data-object-type="Building"] '
                f'[data-field-id="{north_axis["id"]}"]'
            )
            north_axis_input.fill("30")
            page.locator(
                '.section-card[data-object-type="Building"]'
            ).get_by_role("button", name="Save changes").click()
            expect(north_axis_input).to_have_value("30")

            with page.expect_download() as download_info:
                page.get_by_role("button", name="Download OSM").click()
            downloaded = workspace / download_info.value.suggested_filename
            download_info.value.save_as(downloaded)
            page.locator("#model-file").set_input_files(str(downloaded))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text(
                f"Loaded {downloaded.name}"
            )

            page.locator('.browser-group-toggle[data-group="facility"]').click()
            reopened_story = page.locator(".facility-story").filter(
                has_text="UI renamed story"
            )
            expect(reopened_story.locator(".facility-space")).to_have_count(2)
            expect(reopened_story).to_contain_text("UI lobby")
            expect(reopened_story).to_contain_text("UI office")
            page.get_by_role(
                "button", name="Edit building: UI hierarchy building"
            ).click()
            reopened_north_axis = page.locator(
                f'.section-card[data-object-type="Building"] '
                f'[data-field-id="{north_axis["id"]}"]'
            )
            expect(reopened_north_axis).to_have_value("30")
            self.assertEqual(page_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
