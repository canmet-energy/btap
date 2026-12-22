from __future__ import annotations

import importlib.util
import os
import shutil
import threading
import unittest
from contextlib import contextmanager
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
_VARIABLE_NAME = "Zone Mean Air Temperature"
_REPORTING_FREQUENCY = "Hourly"


def _workspace(test_case):
    directory = Path(__file__).parent / f".outputs-browser-{uuid4().hex}"
    directory.mkdir()
    test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    return directory


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


@contextmanager
def _browser_model(test_case, model):
    import openstudio

    workspace = _workspace(test_case)
    model_path = workspace / "outputs.osm"
    test_case.assertTrue(model.save(openstudio.path(str(model_path)), True))
    sessions = ModelSessions()
    uploaded = []
    create_session = sessions.create

    def capture_session(*args, **kwargs):
        session = create_session(*args, **kwargs)
        uploaded.append(session)
        return session

    sessions.create = capture_session
    server = make_server("127.0.0.1", 0, create_app(sessions))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, model_path, workspace, sessions, uploaded
    finally:
        _stop_server(server, thread)


def _open_outputs(page):
    page.locator('.browser-group-toggle[data-group="outputs"]').click()


def _add_output(page):
    page.locator("#output-variable-name").fill(_VARIABLE_NAME)
    page.locator("#output-reporting-frequency").select_option(_REPORTING_FREQUENCY)
    page.get_by_role("button", name="Add output request", exact=True).click()


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserOutputs(unittest.TestCase):
    def _model(self):
        import openstudio

        model = openstudio.model.Model()
        model.getBuilding().setName("UI output building")
        return model

    def _upload(self, page, model_path):
        page.locator("#model-file").set_input_files(str(model_path))
        page.locator("#upload").click()
        page.get_by_text("Loaded outputs.osm", exact=False).wait_for()

    def test_add_output_variable_with_supported_frequency(self):
        from playwright.sync_api import expect, sync_playwright

        with _browser_model(self, self._model()) as (web, model_path, _workspace, sessions, uploaded):
            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                self._upload(page, model_path)
                _open_outputs(page)

                page.locator("#output-variable-name").fill(_VARIABLE_NAME)
                page.locator("#output-reporting-frequency").select_option(_REPORTING_FREQUENCY)
                page.get_by_role("button", name="Add output request", exact=True).click()

                row = page.locator(".output-request-row")
                expect(row).to_have_count(1)
                expect(row).to_contain_text(_VARIABLE_NAME)
                expect(row).to_contain_text(_REPORTING_FREQUENCY)
                self.assertEqual(len(sessions.get(uploaded[0].id).model.getOutputVariables()), 1)
                self.assertEqual(sessions.get(uploaded[0].id).revision, 1)
                self.assertEqual(page_errors, [])
                browser.close()

    def test_invalid_frequency_is_refused_without_mutating_the_model(self):
        from playwright.sync_api import expect, sync_playwright

        with _browser_model(self, self._model()) as (web, model_path, _workspace, sessions, uploaded):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{web.server_port}")
                self._upload(page, model_path)
                _open_outputs(page)

                page.locator("#output-variable-name").fill(_VARIABLE_NAME)
                page.locator("#output-reporting-frequency").evaluate(
                    """select => {
                      select.add(new Option("Unsupported", "NotARealFrequency"));
                      select.value = "NotARealFrequency";
                    }"""
                )
                page.get_by_role("button", name="Add output request", exact=True).click()

                expect(page.locator("#toast")).to_contain_text(
                    "Unsupported reporting frequency"
                )
                expect(page.locator(".output-request-row")).to_have_count(0)
                self.assertEqual(
                    len(sessions.get(uploaded[0].id).model.getOutputVariables()),
                    0,
                )
                self.assertEqual(sessions.get(uploaded[0].id).revision, 0)
                browser.close()

    def test_duplicate_all_keys_request_is_refused(self):
        from playwright.sync_api import expect, sync_playwright

        with _browser_model(self, self._model()) as (web, model_path, _workspace, sessions, uploaded):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{web.server_port}")
                self._upload(page, model_path)
                _open_outputs(page)
                _add_output(page)
                expect(page.locator(".output-request-row")).to_have_count(1)

                _add_output(page)

                expect(page.locator("#toast")).to_contain_text(
                    "all-keys Output:Variable request already exists"
                )
                expect(page.locator(".output-request-row")).to_have_count(1)
                self.assertEqual(len(sessions.get(uploaded[0].id).model.getOutputVariables()), 1)
                self.assertEqual(sessions.get(uploaded[0].id).revision, 1)
                browser.close()

    def test_download_and_reopen_keeps_exactly_one_configured_request(self):
        from playwright.sync_api import expect, sync_playwright

        with _browser_model(self, self._model()) as (
            web, model_path, workspace, sessions, uploaded
        ):
            page_errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{web.server_port}")
                self._upload(page, model_path)
                _open_outputs(page)
                _add_output(page)
                expect(page.locator(".output-request-row")).to_have_count(1)

                with page.expect_download() as download_info:
                    page.get_by_role("button", name="Download OSM").click()
                downloaded = workspace / download_info.value.suggested_filename
                download_info.value.save_as(downloaded)
                page.locator("#model-file").set_input_files(str(downloaded))
                page.locator("#upload").click()
                expect(page.locator("#model-state")).to_contain_text(
                    f"Loaded {downloaded.name}"
                )
                _open_outputs(page)

                rows = page.locator(".output-request-row")
                expect(rows).to_have_count(1)
                row = rows.first
                expect(row).to_have_attribute("data-variable-name", _VARIABLE_NAME)
                expect(row).to_have_attribute("data-key-value", "*")
                expect(row).to_have_attribute(
                    "data-reporting-frequency", _REPORTING_FREQUENCY
                )
                reopened = sessions.get(uploaded[-1].id).model.getOutputVariables()
                self.assertEqual(len(reopened), 1)
                self.assertEqual(reopened[0].variableName(), _VARIABLE_NAME)
                self.assertEqual(reopened[0].keyValue(), "*")
                self.assertEqual(reopened[0].reportingFrequency(), _REPORTING_FREQUENCY)
                self.assertEqual(page_errors, [])
                browser.close()


if __name__ == "__main__":
    unittest.main()
