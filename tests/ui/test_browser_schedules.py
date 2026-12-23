from __future__ import annotations

import importlib.util
import json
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


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _open_object(page, group, kind, name):
    page.locator(f'.browser-group-toggle[data-group="{group}"]').click()
    page.locator(f'.browser-type[data-object-type="{kind}"]').click()
    page.locator("#object-list").get_by_role("button", name=name, exact=True).click()


def _workspace(test_case):
    directory = Path(__file__).parent / f".schedule-browser-{uuid4().hex}"
    directory.mkdir()
    test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    return directory


def _start_app(test_case):
    web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
    thread = threading.Thread(target=web.serve_forever, daemon=True)
    thread.start()
    test_case.addCleanup(_stop_server, web, thread)
    return web


def _build_linked_schedule(openstudio):
    model = openstudio.model.Model()
    ruleset = openstudio.model.ScheduleRuleset(model)
    ruleset.setName("UI schedule ruleset")
    day = ruleset.defaultDaySchedule()
    day.setName("UI linked day")
    if not day.addValue(openstudio.Time(0, 6), 0.2):
        raise AssertionError("Could not add the first test schedule interval")
    if not day.addValue(openstudio.Time(0, 12), 0.8):
        raise AssertionError("Could not add the second test schedule interval")

    limits = openstudio.model.ScheduleTypeLimits(model)
    limits.setName("UI schedule limits")
    if not limits.setNumericType("Continuous"):
        raise AssertionError("Could not set schedule numeric type")
    if not limits.setUnitType("Dimensionless"):
        raise AssertionError("Could not set schedule unit type")
    if not limits.setLowerLimitValue(0) or not limits.setUpperLimitValue(1):
        raise AssertionError("Could not set schedule value limits")
    if not ruleset.setScheduleTypeLimits(limits):
        raise AssertionError("Could not set ruleset type limits")

    definition = openstudio.model.LightsDefinition(model)
    lights = openstudio.model.Lights(definition)
    lights.setName("UI schedule-linked lights")
    if not lights.setSchedule(ruleset):
        raise AssertionError("Could not link the schedule to test lights")
    return model


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserSchedules(unittest.TestCase):
    def test_schedule_intervals_add_move_remove_validation_and_undo(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model_path = _workspace(self) / "schedule.osm"
        model = _build_linked_schedule(openstudio)
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))
        web = _start_app(self)
        command_requests = []

        def record_command(request):
            if request.method == "POST" and request.url.endswith("/commands"):
                command_requests.append(json.loads(request.post_data or "{}"))

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on("request", record_command)
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("#model-file").set_input_files(str(model_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded schedule.osm")
            _open_object(page, "schedules", "Schedule:Day", "UI linked day")

            rows = page.locator(".schedule-profile-table tbody tr")
            expect(rows.nth(2)).to_be_attached()
            initial_interval_count = rows.count() - 1
            self.assertGreaterEqual(initial_interval_count, 2)

            add_inputs = page.locator(
                ".schedule-profile-table tbody tr:last-child input"
            )
            add_button = page.get_by_role("button", name="Add interval")
            add_inputs.nth(0).fill("12")
            add_inputs.nth(1).fill("0")
            add_inputs.nth(2).fill("0.5")
            command_count = len(command_requests)
            add_button.click()
            expect(page.locator("#toast")).to_contain_text("New intervals need a unique time")
            self.assertEqual(len(command_requests), command_count)
            expect(rows).to_have_count(initial_interval_count + 1)

            add_inputs = page.locator(
                ".schedule-profile-table tbody tr:last-child input"
            )
            add_inputs.nth(0).fill("0")
            add_inputs.nth(1).fill("60")
            add_inputs.nth(2).fill("0.5")
            command_count = len(command_requests)
            add_button.click()
            expect(page.locator("#toast")).to_contain_text("New intervals need a unique time")
            self.assertEqual(len(command_requests), command_count)
            expect(rows).to_have_count(initial_interval_count + 1)

            add_inputs = page.locator(
                ".schedule-profile-table tbody tr:last-child input"
            )
            add_inputs.nth(0).fill("18")
            add_inputs.nth(1).fill("0")
            add_inputs.nth(2).fill("0.5")
            add_button.click()
            expect(rows).to_have_count(initial_interval_count + 2)

            def interval_rows():
                return page.locator(
                    ".schedule-profile-table tbody tr:not(:last-child)"
                )

            def time_values():
                return interval_rows().evaluate_all(
                    """rows => rows.map(row => {
                      const fields = row.querySelectorAll("input");
                      return `${fields[0].value}:${fields[1].value}`;
                    })"""
                )

            current_times = time_values()
            self.assertIn("6:0", current_times)
            six_am_index = current_times.index("6:0")
            six_am_row = interval_rows().nth(six_am_index)

            six_am_row.locator("input").nth(0).fill("12")
            six_am_row.locator("input").nth(0).press("Tab")
            expect(page.locator("#toast")).to_contain_text(
                "Each schedule interval must have a unique time"
            )
            self.assertEqual(len(command_requests), command_count + 1)
            self.assertIn("6:0", time_values())

            six_am_index = time_values().index("6:0")
            invalid_minute = interval_rows().nth(six_am_index).locator("input").nth(1)
            invalid_minute.fill("60")
            invalid_minute.press("Tab")
            expect(page.locator("#toast")).to_contain_text(
                "Each schedule interval must have a unique time"
            )
            self.assertEqual(len(command_requests), command_count + 1)
            self.assertIn("6:0", time_values())

            six_am_index = time_values().index("6:0")
            move_time = interval_rows().nth(six_am_index).locator("input").nth(0)
            move_time.fill("9")
            move_time.press("Tab")
            page.wait_for_function(
                """() => [...document.querySelectorAll(
                  ".schedule-profile-table tbody tr:not(:last-child)"
                )].some(row => {
                  const fields = row.querySelectorAll("input");
                  return fields[0].value === "9" && fields[1].value === "0";
                })"""
            )
            self.assertIn("9:0", time_values())
            self.assertNotIn("6:0", time_values())

            interval_times = time_values()
            twelve_index = interval_times.index("12:0")
            page.get_by_role("button", name=f"Remove interval {twelve_index + 1}").click()
            expect(rows).to_have_count(initial_interval_count + 1)
            self.assertNotIn("12:0", time_values())
            page.get_by_role("button", name="Undo").click()
            expect(rows).to_have_count(initial_interval_count + 2)
            self.assertIn("12:0", time_values())
            self.assertEqual(page_errors, [])
            browser.close()

    def test_download_and_reopen_preserves_schedule_reference_on_load(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        workspace = _workspace(self)
        source_path = workspace / "linked.osm"
        model = _build_linked_schedule(openstudio)
        self.assertTrue(model.save(openstudio.path(str(source_path)), True))
        web = _start_app(self)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("#model-file").set_input_files(str(source_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded linked.osm")
            _open_object(page, "schedules", "Schedule:Day", "UI linked day")

            add_inputs = page.locator(
                ".schedule-profile-table tbody tr:last-child input"
            )
            add_inputs.nth(0).fill("18")
            add_inputs.nth(1).fill("0")
            add_inputs.nth(2).fill("0.6")
            rows = page.locator(
                ".schedule-profile-table tbody tr:not(:last-child)"
            )
            previous_count = rows.count()
            page.get_by_role("button", name="Add interval").click()
            expect(rows).to_have_count(previous_count + 1)

            with page.expect_download() as download_info:
                page.get_by_role("button", name="Download OSM").click()
            downloaded = workspace / download_info.value.suggested_filename
            download_info.value.save_as(downloaded)
            page.locator("#model-file").set_input_files(str(downloaded))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text(
                f"Loaded {downloaded.name}"
            )

            _open_object(page, "loads", "Lights", "UI schedule-linked lights")
            lights_schema = get_object_type("Lights")
            schedule_field = next(
                field for field in lights_schema["fields"]
                if field["name"] == "Schedule Name"
            )
            schedule_reference = page.locator(
                f'.section-card[data-object-type="Lights"] '
                f'select[data-field-id="{schedule_field["id"]}"]'
            )
            expect(schedule_reference.locator("option:checked")).to_contain_text(
                "UI schedule ruleset"
            )

            _open_object(page, "schedules", "Schedule:Day", "UI linked day")
            times = page.locator(
                ".schedule-profile-table tbody tr:not(:last-child)"
            ).evaluate_all(
                """rows => rows.map(row => {
                  const fields = row.querySelectorAll("input");
                  return `${fields[0].value}:${fields[1].value}`;
                })"""
            )
            self.assertIn("18:0", times)
            self.assertEqual(page_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
