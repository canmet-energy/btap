from __future__ import annotations

import importlib.util
import os
import shutil
import threading
import unittest
from pathlib import Path
from uuid import uuid4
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


def _workspace(test_case):
    directory = Path(__file__).parent / f".simulation-settings-{uuid4().hex}"
    directory.mkdir()
    test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    return directory


def _start_app(test_case):
    web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
    thread = threading.Thread(target=web.serve_forever, daemon=True)
    thread.start()
    test_case.addCleanup(_stop_server, web, thread)
    return web


def _save_model(test_case, openstudio, path):
    model = openstudio.model.Model()
    test_case.assertTrue(model.save(openstudio.path(str(path)), True))


def _load_into_browser(page, web, model_path, expect):
    page.goto(f"http://127.0.0.1:{web.server_port}")
    page.locator("#model-file").set_input_files(str(model_path))
    page.locator("#upload").click()
    expect(page.locator("#model-state")).to_contain_text(f"Loaded {model_path.name}")
    page.locator('.browser-group-toggle[data-group="settings"]').click()
    expect(page.locator("#simulation-settings-card")).to_be_visible()


def _read_settings(page):
    return page.evaluate(
        """async () => {
          const sessionId = sessionStorage.getItem("btapUiSession");
          const response = await fetch(
            `/api/models/${sessionId}/simulation-settings`
          );
          return {status: response.status, settings: await response.json()};
        }"""
    )


def _read_revision(page):
    return page.evaluate(
        """async () => {
          const sessionId = sessionStorage.getItem("btapUiSession");
          const response = await fetch(`/api/models/${sessionId}`);
          return (await response.json()).revision;
        }"""
    )


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserSimulationSettings(unittest.TestCase):
    def test_valid_run_period_and_timestep_edits_round_trip_in_browser(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model_path = _workspace(self) / "settings.osm"
        _save_model(self, openstudio, model_path)
        web = _start_app(self)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            _load_into_browser(page, web, model_path, expect)

            page.locator("#simulation-start-month").fill("2")
            page.locator("#simulation-start-day").fill("29")
            page.locator("#simulation-end-month").fill("3")
            page.locator("#simulation-end-day").fill("31")
            page.locator("#simulation-timesteps").select_option("12")
            page.get_by_role("button", name="Save settings").click()
            expect(page.locator("#simulation-settings-status")).to_have_text(
                "Simulation settings saved."
            )
            self.assertEqual(
                _read_settings(page)["settings"],
                {
                    "start_month": 2,
                    "start_day": 29,
                    "end_month": 3,
                    "end_day": 31,
                    "timesteps_per_hour": 12,
                },
            )
            self.assertEqual(page_errors, [])
            browser.close()

    def test_invalid_settings_are_refused_without_mutation(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model_path = _workspace(self) / "invalid-settings.osm"
        _save_model(self, openstudio, model_path)
        web = _start_app(self)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            settings_writes = []
            page.on(
                "request",
                lambda request: settings_writes.append(request)
                if request.method == "PUT"
                and request.url.endswith("/simulation-settings")
                else None,
            )
            _load_into_browser(page, web, model_path, expect)
            before = _read_settings(page)["settings"]
            revision = _read_revision(page)

            page.locator("#simulation-end-month").fill("2")
            page.locator("#simulation-end-day").fill("30")
            page.get_by_role("button", name="Save settings").click()
            expect(page.locator("#toast")).to_contain_text(
                "Enter valid month and day values"
            )
            self.assertEqual(settings_writes, [])
            self.assertEqual(_read_settings(page)["settings"], before)
            self.assertEqual(_read_revision(page), revision)

            rejected = page.evaluate(
                """async () => {
                  const sessionId = sessionStorage.getItem("btapUiSession");
                  const response = await fetch(
                    `/api/models/${sessionId}/simulation-settings`,
                    {
                      method: "PUT",
                      headers: {"Content-Type": "application/json"},
                      body: JSON.stringify({
                        start_month: 1,
                        start_day: 1,
                        end_month: 12,
                        end_day: 31,
                        timesteps_per_hour: 7,
                      }),
                    }
                  );
                  return {status: response.status, body: await response.json()};
                }"""
            )
            self.assertEqual(rejected["status"], 400)
            self.assertIn("must be one of", rejected["body"]["error"])
            self.assertEqual(_read_settings(page)["settings"], before)
            self.assertEqual(_read_revision(page), revision)
            browser.close()

    def test_downloaded_osm_contains_saved_settings(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap._sdk import load_model

        workspace = _workspace(self)
        model_path = workspace / "download-settings.osm"
        downloaded_path = workspace / "saved-settings.osm"
        _save_model(self, openstudio, model_path)
        web = _start_app(self)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            _load_into_browser(page, web, model_path, expect)

            page.locator("#simulation-start-month").fill("4")
            page.locator("#simulation-start-day").fill("1")
            page.locator("#simulation-end-month").fill("9")
            page.locator("#simulation-end-day").fill("30")
            page.locator("#simulation-timesteps").select_option("15")
            page.get_by_role("button", name="Save settings").click()
            expect(page.locator("#simulation-settings-status")).to_have_text(
                "Simulation settings saved."
            )

            with page.expect_download() as download_info:
                page.get_by_role("button", name="Download OSM").click()
            download_info.value.save_as(downloaded_path)
            saved_model = load_model(downloaded_path)
            run_period = saved_model.runPeriod()
            timestep = saved_model.timestep()
            self.assertTrue(run_period.is_initialized())
            self.assertTrue(timestep.is_initialized())
            run_period = run_period.get()
            timestep = timestep.get()
            self.assertEqual(
                (
                    run_period.getBeginMonth(),
                    run_period.getBeginDayOfMonth(),
                    run_period.getEndMonth(),
                    run_period.getEndDayOfMonth(),
                ),
                (4, 1, 9, 30),
            )
            self.assertEqual(timestep.numberOfTimestepsPerHour(), 15)
            browser.close()


if __name__ == "__main__":
    unittest.main()
