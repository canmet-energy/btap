from __future__ import annotations

import importlib.util
import threading
import unittest
from pathlib import Path
from wsgiref.simple_server import make_server

from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_PLAYWRIGHT_ENABLED = importlib.util.find_spec("playwright") is not None


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _start_app(test_case):
    web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
    thread = threading.Thread(target=web.serve_forever, daemon=True)
    thread.start()
    test_case.addCleanup(_stop_server, web, thread)
    return web


def _mount_workflow(page):
    page.evaluate(
        """async () => {
          document.body.insertAdjacentHTML("beforeend", `
            <section id="simulation-workflow-test">
              <form id="simulation-run-form">
                <button id="simulation-run-start" type="submit">Run simulation</button>
              </form>
              <button id="simulation-run-cancel" type="button">Cancel simulation</button>
              <p id="simulation-run-status"></p>
              <progress id="simulation-run-progress" max="100" value="0"></progress>
              <p id="simulation-run-error"></p>
            </section>
          `);
          const {createSimulationWorkflow} = await import(
            "/static/simulation-workflow.js"
          );
          window.simulationWorkflow = createSimulationWorkflow({
            state: {sessionId: "session-123"},
            byId: id => document.getElementById("simulation-workflow-test")
              .querySelector(`#${id}`),
            api: async (path, options = {}) => {
              const response = await fetch(path, options);
              const body = await response.json();
              if (!response.ok) throw new Error(body.error || response.statusText);
              return body;
            },
            t: key => key,
            pollIntervalMs: 250,
          });
        }"""
    )


def _stub_simulation_api(page, get_jobs, cancel_job=None):
    requests = []

    def handle(route):
        request = route.request
        requests.append(
            {
                "method": request.method,
                "url": request.url,
                "body": request.post_data_json if request.post_data else None,
            }
        )
        if request.method == "POST" and request.url.endswith("/cancel"):
            job = cancel_job or {
                "job_id": "simulation-1",
                "status": "cancelled",
                "progress": 20,
            }
        elif request.method == "POST":
            job = {
                "job_id": "simulation-1",
                "status": "queued",
                "progress": 0,
            }
        else:
            job = get_jobs.pop(0) if len(get_jobs) > 1 else get_jobs[0]
        route.fulfill(status=200, json=job)

    page.route("**/api/simulations**", handle)
    return requests


@unittest.skipUnless(
    _PLAYWRIGHT_ENABLED,
    "Install Playwright and Chromium to run the simulation workflow browser tests.",
)
class TestBrowserSimulationWorkflow(unittest.TestCase):
    def _page(self):
        from playwright.sync_api import sync_playwright

        web = _start_app(self)
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page()
        workflow_script = (
            Path(__file__).parents[2]
            / "src"
            / "btap"
            / "ui"
            / "static"
            / "simulation-workflow.js"
        )
        page.route(
            "**/static/simulation-workflow.js",
            lambda route: route.fulfill(
                body=workflow_script.read_text(encoding="utf-8"),
                content_type="text/javascript",
            ),
        )
        page.goto(f"http://127.0.0.1:{web.server_port}")
        _mount_workflow(page)
        return page

    def test_queue_progress_and_success_use_native_simulation_routes(self):
        from playwright.sync_api import expect

        page = self._page()
        requests = _stub_simulation_api(
            page,
            [
                {
                    "job_id": "simulation-1",
                    "status": "running",
                    "progress": 47,
                    "message": "Sizing the building",
                },
                {
                    "job_id": "simulation-1",
                    "status": "succeeded",
                    "progress": 100,
                    "message": "Simulation complete",
                },
            ],
        )

        page.locator("#simulation-workflow-test #simulation-run-start").click()
        expect(page.locator("#simulation-workflow-test #simulation-run-status")).to_have_text(
            "Simulation queued."
        )
        expect(page.locator("#simulation-workflow-test #simulation-run-status")).to_have_text(
            "Sizing the building", timeout=2000
        )
        self.assertEqual(
            page.locator("#simulation-workflow-test #simulation-run-progress").evaluate("element => element.value"),
            47,
        )
        expect(page.locator("#simulation-workflow-test #simulation-run-status")).to_have_text(
            "Simulation complete", timeout=2000
        )
        self.assertEqual(
            page.locator("#simulation-workflow-test #simulation-run-progress").evaluate("element => element.value"),
            100,
        )
        self.assertEqual(
            requests[0]["body"],
            {"model_id": "session-123"},
        )
        self.assertTrue(requests[0]["url"].endswith("/api/simulations"))
        self.assertTrue(requests[1]["url"].endswith("/api/simulations/simulation-1"))
        self.assertFalse(any("/compliance/" in item["url"] for item in requests))

    def test_failed_job_displays_server_error_and_can_be_retried(self):
        from playwright.sync_api import expect

        page = self._page()
        _stub_simulation_api(
            page,
            [
                {
                    "job_id": "simulation-1",
                    "status": "failed",
                    "progress": 35,
                    "error": "EnergyPlus exited with an error",
                },
            ],
        )

        page.locator("#simulation-workflow-test #simulation-run-start").click()
        expect(page.locator("#simulation-workflow-test #simulation-run-status")).to_have_text(
            "Simulation failed.", timeout=2000
        )
        expect(page.locator("#simulation-workflow-test #simulation-run-error")).to_have_text(
            "EnergyPlus exited with an error"
        )
        expect(page.locator("#simulation-workflow-test #simulation-run-start")).to_be_enabled()
        expect(page.locator("#simulation-workflow-test #simulation-run-cancel")).to_be_disabled()

    def test_running_job_can_be_cancelled(self):
        from playwright.sync_api import expect

        page = self._page()
        requests = _stub_simulation_api(
            page,
            [
                {
                    "job_id": "simulation-1",
                    "status": "running",
                    "progress": 20,
                    "message": "Running",
                },
                {
                    "job_id": "simulation-1",
                    "status": "cancelled",
                    "progress": 20,
                },
            ],
            cancel_job={
                "job_id": "simulation-1",
                "status": "cancelling",
                "progress": 20,
                "message": "Cancellation requested",
            },
        )

        page.locator("#simulation-workflow-test #simulation-run-start").click()
        expect(page.locator("#simulation-workflow-test #simulation-run-status")).to_have_text(
            "Running", timeout=2000
        )
        page.get_by_role("button", name="Cancel simulation").click()

        expect(page.locator("#simulation-workflow-test #simulation-run-status")).to_have_text(
            "Simulation cancelled."
        )
        expect(page.locator("#simulation-workflow-test #simulation-run-start")).to_be_enabled()
        expect(page.locator("#simulation-workflow-test #simulation-run-cancel")).to_be_disabled()
        self.assertTrue(
            any(
                item["method"] == "POST"
                and item["url"].endswith("/api/simulations/simulation-1/cancel")
                for item in requests
            )
        )


if __name__ == "__main__":
    unittest.main()
