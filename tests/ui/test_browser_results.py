from __future__ import annotations

import importlib.util
import threading
import unittest
from pathlib import Path
from wsgiref.simple_server import make_server

from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_PLAYWRIGHT_ENABLED = importlib.util.find_spec("playwright") is not None
_MODULE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "btap"
    / "ui"
    / "static"
    / "results-workflow.js"
)


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


@unittest.skipUnless(
    _PLAYWRIGHT_ENABLED,
    "Install Playwright and Chromium to run the results browser tests.",
)
class TestBrowserResults(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        self.web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        self.thread = threading.Thread(target=self.web.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(_stop_server, self.web, self.thread)

        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        self.browser = self.playwright.chromium.launch()
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page()
        self.page.route(
            f"http://127.0.0.1:{self.web.server_port}/",
            lambda route: route.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                body=(
                    "<!doctype html><html lang='en'><body>"
                    "<main><section id='results'></section></main>"
                    "</body></html>"
                ),
            ),
        )
        self.page.route(
            "**/static/results-workflow.js",
            lambda route: route.fulfill(
                status=200,
                content_type="text/javascript; charset=utf-8",
                body=_MODULE.read_text(encoding="utf-8"),
            ),
        )
        self.page.goto(f"http://127.0.0.1:{self.web.server_port}/")
        self.page.evaluate(
            """async () => {
              const {createResultsWorkflow} = await import(
                "/static/results-workflow.js"
              );
              window.apiCalls = [];
              window.historyResponse = {items: []};
              window.resultsResponse = null;
              window.apiFailure = null;
              window.resultsFailure = null;
              const state = {sessionId: "session/one"};
              const api = async path => {
                window.apiCalls.push(path);
                if (window.apiFailure) throw new Error(window.apiFailure);
                if (path.endsWith("/simulations")) {
                  if (window.historyPending) {
                    return await new Promise(resolve => {
                      window.releaseHistory = resolve;
                    });
                  }
                  return window.historyResponse;
                }
                if (window.resultsFailure) throw new Error(window.resultsFailure);
                if (path.endsWith("/results")) return window.resultsResponse;
                throw new Error(`Unexpected API request: ${path}`);
              };
              window.resultsWorkflow = createResultsWorkflow({
                state,
                root: document.getElementById("results"),
                api,
                t: key => key,
                tf: (key, values) => Object.entries(values).reduce(
                  (text, [name, value]) => text.replaceAll(`{${name}}`, value),
                  key,
                ),
              });
            }"""
        )

    def test_keyboard_history_selection_discloses_staleness_and_keeps_missing_values_unavailable(self):
        from playwright.sync_api import expect

        self.page.evaluate(
            """() => {
              window.historyResponse = {items: [
                {
                  job_id: "failed-1",
                  status: "failed",
                  progress: 15,
                  message: "<img src=x onerror=alert(1)>",
                  error: "Engine stopped",
                  source_revision: 3,
                  created_at: "2026-12-20T14:30:00Z",
                },
                {
                  job_id: "cancelled-1",
                  status: "cancelled",
                  progress: 30,
                  source_revision: 4,
                  created_at: "2026-12-21T14:30:00Z",
                },
                {
                  job_id: "success-1",
                  status: "succeeded",
                  progress: 100,
                  source_revision: 4,
                  created_at: "2026-12-22T14:30:00Z",
                },
              ]};
              window.resultsResponse = {
                job_id: "success-1",
                source_revision: 4,
                current_revision: 5,
                stale: true,
                clean: false,
                energy: {
                  total_site_kwh: 1234.5,
                  electricity_kwh: 500,
                  natural_gas_kwh: null,
                  floor_area_m2: 100,
                  eui_kwh_per_m2: 12.3,
                  end_uses_kwh: {
                    heating: 0,
                    cooling: null,
                    fans: 30,
                    pumps: 20,
                    interior_lighting: 40,
                    interior_equipment: 50,
                    water_systems: 60,
                  },
                },
                unmet_hours: {heating: 0, cooling: null},
              };
            }"""
        )
        self.page.evaluate("() => window.resultsWorkflow.refresh()")

        expect(self.page.get_by_text("failed-1", exact=False)).to_be_visible()
        expect(self.page.get_by_text("cancelled-1", exact=False)).to_be_visible()
        expect(self.page.locator("#results img")).to_have_count(0)
        expect(self.page.locator("#results")).to_contain_text("Engine stopped")

        run = self.page.get_by_role("button", name="success-1", exact=False)
        run.focus()
        run.press("Enter")
        expect(self.page.locator(".results-revision-disclosure")).to_contain_text(
            "Stale results"
        )
        expect(self.page.locator(".results-revision-disclosure")).to_have_attribute(
            "data-stale", "true"
        )
        expect(self.page.locator(".results-revisions")).to_contain_text("4")
        expect(self.page.locator(".results-revisions")).to_contain_text("5")
        expect(self.page.locator(".results-clean")).to_contain_text(
            "Run contains errors or warnings"
        )
        expect(self.page.locator(".results-energy-totals")).to_contain_text(
            "1,234.5 kWh"
        )
        expect(self.page.locator(".results-end-use-list")).to_contain_text("0 kWh")
        expect(self.page.locator(".results-end-use-list")).to_contain_text("Unavailable")
        expect(self.page.locator(".results-unmet-hour-list")).to_contain_text("0 h")
        expect(self.page.locator(".results-unmet-hour-list")).to_contain_text("Unavailable")
        expect(
            self.page.locator(".results-run-select[data-job-id='failed-1']")
        ).to_contain_text(
            "<img src=x onerror=alert(1)>"
        )
        self.assertEqual(
            self.page.evaluate("() => window.apiCalls"),
            [
                "/api/models/session%2Fone/simulations",
                "/api/simulations/success-1/results",
            ],
        )
        self.assertEqual(
            self.page.locator("script[src*='app.js']").count(),
            0,
            "the workflow test harness must not load app.js",
        )

    def test_loading_empty_api_failure_and_clear_are_distinct(self):
        from playwright.sync_api import expect

        self.page.evaluate(
            """() => {
              window.historyPending = true;
              window.resultsWorkflow.refresh();
            }"""
        )
        expect(self.page.locator(".results-status")).to_have_text(
            "Loading simulation history…"
        )
        self.page.evaluate(
            """() => {
              window.releaseHistory({items: []});
              window.historyPending = false;
            }"""
        )
        expect(self.page.locator(".results-status")).to_have_text(
            "No simulation runs are available for this model."
        )

        self.page.evaluate(
            """() => {
              window.apiFailure = "Network unavailable";
              window.resultsWorkflow.refresh();
            }"""
        )
        expect(self.page.locator(".results-status")).to_have_text(
            "Network unavailable"
        )
        expect(self.page.locator(".results-status")).to_have_attribute(
            "data-state", "error"
        )

        self.page.evaluate(
            """() => {
              window.apiFailure = null;
              window.resultsFailure = "Results temporarily unavailable";
              window.historyResponse = {items: [{
                job_id: "success-2",
                status: "succeeded",
                source_revision: 6,
              }]};
              window.resultsWorkflow.refresh();
            }"""
        )
        self.page.get_by_role("button", name="success-2", exact=False).click()
        expect(self.page.locator(".results-empty-detail")).to_have_text(
            "Results temporarily unavailable"
        )

        self.page.evaluate("() => window.resultsWorkflow.clear()")
        expect(self.page.locator("#results").locator("> *")).to_have_count(0)


if __name__ == "__main__":
    unittest.main()
