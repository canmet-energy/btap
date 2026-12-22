from __future__ import annotations

import importlib.util
import json
import threading
import unittest
from pathlib import Path
from wsgiref.simple_server import make_server

from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_E2E_ENABLED = (
    importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _reference(kind, handle, name):
    return {"handle": handle, "type": kind, "name": name}


def _space_workspace(handle, name, space_type):
    space = _reference("Space", handle, name)
    type_ref = space_type
    office_construction = _reference(
        "DefaultConstructionSet", "office-construction", "Office construction defaults"
    )
    space_construction = _reference(
        "DefaultConstructionSet", "space-construction", "Space construction override"
    )
    office_schedule = _reference(
        "DefaultScheduleSet", "office-schedule", "Office schedule defaults"
    )
    light_schedule = _reference(
        "Schedule:Ruleset", "office-light-schedule", "Office lighting schedule"
    )
    lights_definition = _reference(
        "LightsDefinition", "lights-definition", "Office lighting definition"
    )
    wall_ref = _reference("Surface", "surface-south", "South Wall")
    wall = {
        "handle": "surface-south",
        "type": "Surface",
        "name": "South Wall",
        "values": {
            "A3": "Wall",
            "A6": "Outdoors",
            "A8": "SunExposed",
            "A9": "WindExposed",
            "N1": "0.5",
        },
        "references": {"A4": space_construction, "A5": space},
        "construction": space_construction,
        "surface_type": "Wall",
        "outside_boundary_condition": "Outdoors",
        "subsurfaces": [{
            "handle": "window-south",
            "type": "SubSurface",
            "name": "South Window",
            "values": {"A3": "FixedWindow", "N2": "1"},
            "references": {"A4": space_construction, "A5": wall_ref},
            "construction": space_construction,
            "surface_type": "FixedWindow",
        }],
    }
    return {
        "handle": handle,
        "name": name,
        "space_type": space_type,
        "thermal_zone": _reference("ThermalZone", "zone-office", "Office zone"),
        "space_type_options": [
            _reference("SpaceType", "space-type-office", "Office Space Type"),
            _reference("SpaceType", "space-type-classroom", "Classroom Space Type"),
        ],
        "defaults": {
            "explicit": {
                "construction_set": space_construction,
                "schedule_set": None,
                "design_specification_outdoor_air": None,
            },
            "inherited": {
                "construction_set": [{
                    "source": "space_type",
                    "assignment": office_construction,
                }],
                "schedule_set": [{
                    "source": "space_type",
                    "assignment": office_schedule,
                }],
                "design_specification_outdoor_air": [],
            },
            "effective": {
                "construction_set": {
                    "source": "space",
                    "assignment": space_construction,
                },
                "schedule_set": {
                    "source": "space_type",
                    "assignment": office_schedule,
                },
                "design_specification_outdoor_air": None,
            },
        },
        "loads": [
            {
                "handle": "lights-space",
                "type": "Lights",
                "name": "Space lighting",
                "values": {
                    "A3": lights_definition["handle"],
                    "A4": handle,
                    "A5": light_schedule["handle"],
                    "N1": "1",
                    "N2": "1",
                    "A6": "General",
                },
                "references": {
                    "A3": lights_definition,
                    "A4": space,
                    "A5": light_schedule,
                },
                "assigned_to": space,
            },
            {
                "handle": "lights-space-type",
                "type": "Lights",
                "name": "SpaceType lighting",
                "values": {
                    "A3": lights_definition["handle"],
                    "A4": type_ref["handle"],
                    "A5": light_schedule["handle"],
                    "N1": "1",
                    "N2": "1",
                    "A6": "General",
                },
                "references": {
                    "A3": lights_definition,
                    "A4": type_ref,
                    "A5": light_schedule,
                },
                "assigned_to": type_ref,
            },
        ],
        "surfaces": [wall],
        "revision": 0,
        "can_undo": False,
        "can_redo": False,
    }


@unittest.skipUnless(
    _E2E_ENABLED,
    "Install Playwright, Chromium and the OpenStudio SDK to run Spaces browser tests.",
)
class TestBrowserSpaces(unittest.TestCase):
    def test_properties_loads_surfaces_subsurfaces_navigation_and_editing(self):
        from playwright.sync_api import expect, sync_playwright

        office_type = _reference("SpaceType", "space-type-office", "Office Space Type")
        meeting_type = _reference(
            "SpaceType", "space-type-classroom", "Classroom Space Type"
        )
        responses = {
            "space-office": _space_workspace("space-office", "UI Office", office_type),
            "space-meeting": _space_workspace(
                "space-meeting", "UI Meeting", meeting_type
            ),
        }
        api_requests = []

        def route_space_api(route):
            request = route.request
            payload = (
                json.loads(request.post_data)
                if request.method == "POST" and request.post_data
                else None
            )
            api_requests.append({
                "method": request.method,
                "url": request.url,
                "payload": payload,
            })
            if request.method == "GET":
                handle = request.url.rsplit("/", 1)[-1]
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(responses[handle]),
                )
                return
            updated = {
                **responses["space-office"],
                "space_type": (
                    next(
                        option for option in responses["space-office"]["space_type_options"]
                        if option["handle"] == payload["space_type_handle"]
                    )
                    if payload["space_type_handle"] is not None
                    else None
                ),
                "revision": 1,
                "can_undo": True,
                "can_redo": False,
                "action": "set_space_type applied",
            }
            responses["space-office"] = updated
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(updated),
            )

        web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(_stop_server, web, thread)

        markup = """
          <section id="spaces-workflow" aria-label="Spaces">
            <p id="spaces-status" aria-live="polite"></p>
            <h2 id="spaces-selected-name"></h2>
            <nav id="spaces-view-tabs">
              <button type="button" data-spaces-view="properties">Properties</button>
              <button type="button" data-spaces-view="loads">Loads</button>
              <button type="button" data-spaces-view="surfaces">Surfaces</button>
              <button type="button" data-spaces-view="subsurfaces">Subsurfaces</button>
            </nav>
            <section id="spaces-properties"></section>
            <section id="spaces-loads"></section>
            <section id="spaces-surfaces"></section>
            <section id="spaces-subsurfaces"></section>
            <div id="toast" role="status" aria-live="polite"></div>
          </section>
        """

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            module_source = (
                Path(__file__).parents[2]
                / "src"
                / "btap"
                / "ui"
                / "static"
                / "spaces-workflow.js"
            ).read_text(encoding="utf-8")
            page.route(
                "**/static/spaces-workflow.js",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/javascript",
                    body=module_source,
                ),
            )
            page.route(
                "**/api/models/browser-session/spaces/**",
                route_space_api,
            )
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("body").evaluate(
                "(body, html) => body.insertAdjacentHTML('beforeend', html)",
                markup,
            )
            spaces = page.locator("#spaces-workflow").last
            page.evaluate(
                """async () => {
                  const { createSpacesWorkflow } = await import(
                    "/static/spaces-workflow.js"
                  );
                  const api = async (path, options = {}) => {
                    const response = await fetch(path, {
                      ...options,
                      headers: { "Content-Type": "application/json" },
                    });
                    const payload = await response.json();
                    if (!response.ok) throw new Error(payload.error || response.statusText);
                    return payload;
                  };
                  window.__spacesOpened = [];
                  window.__historyChanges = [];
                  const roots = document.querySelectorAll("#spaces-workflow");
                  const root = roots.item(roots.length - 1);
                  window.__spacesWorkflow = createSpacesWorkflow({
                    state: { sessionId: "browser-session" },
                    byId: (id) => root.querySelector(`#${id}`),
                    api,
                    openBrowserObject: async (type, handle, name) => {
                      window.__spacesOpened.push({ type, handle, name });
                    },
                    historyChanged: (result) => window.__historyChanges.push(result),
                    toast: (message) => { window.__lastToast = message; },
                  });
                  await window.__spacesWorkflow.open("space-office");
                }"""
            )

            expect(spaces.locator("#spaces-status")).to_have_text("Space loaded")
            expect(spaces.locator("#spaces-selected-name")).to_have_text("UI Office")
            expect(page.locator("#spaces-space-type")).to_have_value("space-type-office")
            construction = spaces.locator(
                '#spaces-defaults tr[data-default-field="construction_set"]'
            )
            expect(construction.locator("[data-assignment=explicit]")).to_be_visible()
            expect(construction.locator("[data-assignment=inherited]")).to_be_visible()
            expect(construction).to_contain_text("Space construction override")
            expect(construction).to_contain_text("Office construction defaults")

            spaces.get_by_role("button", name="Edit space properties").click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1)"),
                {"type": "Space", "handle": "space-office", "name": "UI Office"},
            )

            page.locator("#spaces-space-type").select_option("space-type-classroom")
            spaces.get_by_role("button", name="Save SpaceType").click()
            expect(spaces.locator("#spaces-status")).to_have_text(
                "SpaceType assignment saved"
            )
            expect(page.locator("#spaces-space-type")).to_have_value(
                "space-type-classroom"
            )
            self.assertEqual(
                api_requests[-1],
                {
                    "method": "POST",
                    "url": (
                        f"http://127.0.0.1:{web.server_port}"
                        "/api/models/browser-session/spaces/space-office/space-type"
                    ),
                    "payload": {"space_type_handle": "space-type-classroom"},
                },
            )
            self.assertEqual(
                page.evaluate("window.__historyChanges"),
                [{
                    "handle": "space-office",
                    "name": "UI Office",
                    "space_type": meeting_type,
                    "thermal_zone": _reference("ThermalZone", "zone-office", "Office zone"),
                    "space_type_options": [
                        office_type,
                        meeting_type,
                    ],
                    "defaults": responses["space-office"]["defaults"],
                    "loads": responses["space-office"]["loads"],
                    "surfaces": responses["space-office"]["surfaces"],
                    "revision": 1,
                    "can_undo": True,
                    "can_redo": False,
                    "action": "set_space_type applied",
                }],
            )
            page.evaluate("window.__spacesWorkflow.open('space-meeting')")
            expect(spaces.locator("#spaces-selected-name")).to_have_text("UI Meeting")
            page.evaluate("window.__spacesWorkflow.open('space-office')")
            expect(spaces.locator("#spaces-selected-name")).to_have_text("UI Office")

            spaces.locator('[data-spaces-view="loads"]').click()
            expect(spaces.locator("#spaces-loads")).to_be_visible()
            expect(spaces.locator("#spaces-loads")).to_contain_text("Space lighting")
            expect(spaces.locator("#spaces-loads")).to_contain_text("SpaceType lighting")
            expect(
                spaces.locator("#spaces-loads [data-assignment=explicit]")
            ).to_be_visible()
            expect(
                spaces.locator("#spaces-loads [data-assignment=inherited]")
            ).to_be_visible()
            spaces.get_by_role("button", name="Open Lights: SpaceType lighting").click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1).handle"),
                "lights-space-type",
            )

            spaces.locator('[data-spaces-view="surfaces"]').click()
            expect(spaces.locator("#spaces-surfaces")).to_be_visible()
            spaces.get_by_role("button", name="Open Surface: South Wall").click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1).type"),
                "Surface",
            )

            spaces.locator('[data-spaces-view="subsurfaces"]').click()
            expect(spaces.locator("#spaces-subsurfaces")).to_be_visible()
            spaces.get_by_role("button", name="Open SubSurface: South Window").click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1).handle"),
                "window-south",
            )
            self.assertEqual(
                [request["url"] for request in api_requests],
                [
                    f"http://127.0.0.1:{web.server_port}"
                    "/api/models/browser-session/spaces/space-office",
                    f"http://127.0.0.1:{web.server_port}"
                    "/api/models/browser-session/spaces/space-office/space-type",
                    f"http://127.0.0.1:{web.server_port}"
                    "/api/models/browser-session/spaces/space-meeting",
                    f"http://127.0.0.1:{web.server_port}"
                    "/api/models/browser-session/spaces/space-office",
                ],
            )
            self.assertEqual(page_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
