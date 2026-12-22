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
from btap.ui_compliance import ComplianceJobs

_E2E_ENABLED = (
    importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)


def _workspace(test_case):
    directory = Path(__file__).parent / f".site-browser-{uuid4().hex}"
    directory.mkdir()
    test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    return directory


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


@unittest.skipUnless(
    _E2E_ENABLED,
    "Install Playwright and the OpenStudio SDK to run site browser tests.",
)
class TestBrowserSite(unittest.TestCase):
    def test_edit_location_attach_weather_and_reject_malformed_replacements(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        workspace = _workspace(self)
        model_path = workspace / "site.osm"
        model = openstudio.model.Model()
        model.getBuilding().setName("Site workflow building")
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))

        sessions = ModelSessions()
        weather = ComplianceJobs(sessions)
        self.addCleanup(weather.shutdown)
        web = make_server(
            "127.0.0.1",
            0,
            create_app(sessions, compliance_authoring=weather),
        )
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(_stop_server, web, thread)

        epw_path = workspace / "valid.epw"
        epw_path.write_text(
            "LOCATION,Sample Climate,Province,Canada,TMY,123,49.2827,-123.1207,-8,70\n",
            encoding="ascii",
        )
        ddy_path = workspace / "valid.ddy"
        ddy_path.write_text(
            "SizingPeriod:DesignDay,Sample Heating Design Day;\n",
            encoding="ascii",
        )
        invalid_epw_path = workspace / "invalid.epw"
        invalid_epw_path.write_text("LOCATION,Broken\n", encoding="ascii")
        invalid_ddy_path = workspace / "invalid.ddy"
        invalid_ddy_path.write_text("Not a design-day record\n", encoding="ascii")

        page_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("#model-file").set_input_files(str(model_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded site.osm")
            page.locator('.browser-group-toggle[data-group="building"]').click()
            expect(page.locator("#site-card")).to_be_visible()

            page.locator("#site-name").fill("Manual model location")
            page.locator("#site-latitude").fill("50.1")
            page.locator("#site-longitude").fill("-120.2")
            page.locator("#site-time-zone").fill("-8")
            page.locator("#site-elevation").fill("35")
            page.locator("#site-save").click()
            expect(page.locator("#toast")).to_contain_text("Site location saved")
            expect(page.locator("#site-name")).to_have_value("Manual model location")

            page.locator("#site-epw-file").set_input_files(str(epw_path))
            expect(page.locator("#site-epw-attached")).to_have_text("Attached: valid.epw")
            page.locator("#site-ddy-file").set_input_files(str(ddy_path))
            expect(page.locator("#site-ddy-attached")).to_have_text("Attached: valid.ddy")
            expect(page.locator("#site-name")).to_have_value("Manual model location")

            page.locator("#site-epw-file").set_input_files(str(invalid_epw_path))
            expect(page.locator("#site-weather-error")).to_contain_text(
                "EPW file must start with a LOCATION record"
            )
            expect(page.locator("#site-epw-attached")).to_have_text("Attached: valid.epw")

            page.locator("#site-ddy-file").set_input_files(str(invalid_ddy_path))
            expect(page.locator("#site-weather-error")).to_contain_text(
                "DDY file must contain a complete design-day record"
            )
            expect(page.locator("#site-ddy-attached")).to_have_text("Attached: valid.ddy")
            expect(page.locator("#site-name")).to_have_value("Manual model location")
            self.assertTrue(page.evaluate(
                """async () => {
                  const session = sessionStorage.getItem("btapUiSession");
                  const response = await fetch(
                    `/api/models/${session}/compliance/weather/epw`,
                  );
                  return (await response.json()).ready;
                }"""
            ))

            page.reload()
            expect(page.locator("#model-state")).to_contain_text("Resumed model session")
            page.locator('.browser-group-toggle[data-group="building"]').click()
            expect(page.locator("#site-name")).to_have_value("Manual model location")
            expect(page.locator("#site-epw-attached")).to_have_text("Attached: valid.epw")
            expect(page.locator("#site-ddy-attached")).to_have_text("Attached: valid.ddy")
            self.assertEqual(page_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
