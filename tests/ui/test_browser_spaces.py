from __future__ import annotations

import importlib.util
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


@unittest.skipUnless(
    _E2E_ENABLED,
    "Install Playwright, Chromium and the OpenStudio SDK to run Spaces browser tests.",
)
class TestBrowserSpaces(unittest.TestCase):
    def test_properties_loads_surfaces_subsurfaces_navigation_and_editing(self):
        from playwright.sync_api import expect, sync_playwright

        web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(_stop_server, web, thread)

        markup = """
          <section id="spaces-workflow" aria-label="Spaces">
            <p id="spaces-status" aria-live="polite"></p>
            <ul id="spaces-list"></ul>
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
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("body").evaluate(
                "(body, html) => body.insertAdjacentHTML('beforeend', html)",
                markup,
            )
            page.evaluate(
                """async () => {
                  const { createSpacesWorkflow } = await import(
                    "/static/spaces-workflow.js"
                  );
                  const spaces = [{
                    handle: "space-office",
                    name: "UI Office",
                    properties: [
                      {
                        field_id: "floor_area",
                        name: "Floor Area",
                        value: 80,
                        assignment: "explicit",
                        editable: true,
                        input_type: "number",
                      },
                      {
                        field_id: "lighting_level",
                        name: "Lighting Level",
                        value: 5,
                        assignment: "inherited",
                        source: {
                          type: "SpaceType",
                          handle: "space-type-office",
                          name: "Office Space Type",
                        },
                        editable: true,
                        input_type: "number",
                      },
                    ],
                    loads: [{
                      type: "Lights",
                      handle: "lights-office",
                      name: "Office Lighting",
                      assignment: "inherited",
                      source: {
                        type: "SpaceType",
                        handle: "space-type-office",
                        name: "Office Space Type",
                      },
                      references: [{
                        type: "Schedule:Ruleset",
                        handle: "schedule-office",
                        name: "Office Schedule",
                        label: "Schedule",
                      }],
                    }],
                    surfaces: [{
                      type: "Surface",
                      handle: "surface-south",
                      name: "South Wall",
                    }],
                    subsurfaces: [{
                      type: "SubSurface",
                      handle: "window-south",
                      name: "South Window",
                    }],
                  }, {
                    handle: "space-meeting",
                    name: "UI Meeting",
                    properties: [{
                      field_id: "floor_area",
                      name: "Floor Area",
                      value: 110,
                      assignment: "explicit",
                      editable: true,
                      input_type: "number",
                    }],
                    loads: [],
                    surfaces: [],
                    subsurfaces: [],
                  }];
                  window.__spacesSaved = [];
                  window.__spacesOpened = [];
                  window.__historyChanges = [];
                  window.__spacesWorkflow = createSpacesWorkflow({
                    state: { sessionId: "browser-session" },
                    byId: (id) => document.getElementById(id),
                    loadSpaces: async () => ({ items: spaces }),
                    saveSpaceProperty: async (_sessionId, payload) => {
                      window.__spacesSaved.push(payload);
                      const property = spaces[0].properties.find(
                        (item) => item.field_id === payload.field_id,
                      );
                      property.value = payload.value;
                      property.assignment = payload.value === null
                        ? "inherited"
                        : "explicit";
                      if (property.assignment === "explicit") property.source = null;
                      return { can_undo: true, can_redo: false };
                    },
                    openBrowserObject: async (type, handle, name) => {
                      window.__spacesOpened.push({ type, handle, name });
                    },
                    historyChanged: (result) => window.__historyChanges.push(result),
                    toast: (message) => { window.__lastToast = message; },
                  });
                  await window.__spacesWorkflow.load();
                }"""
            )

            expect(page.locator("#spaces-status")).to_have_text("2 spaces")
            expect(page.locator("#spaces-selected-name")).to_have_text("UI Office")
            expect(page.locator("#spaces-properties .spaces-property-row")).to_have_count(2)
            expect(page.locator(
                '#spaces-properties tr[data-field-id="floor_area"]'
            )).to_have_attribute("data-assignment", "explicit")
            expect(page.locator(
                '#spaces-properties tr[data-field-id="lighting_level"]'
            )).to_have_attribute("data-assignment", "inherited")
            expect(
                page.locator("#spaces-properties").get_by_text("Inherited default")
            ).to_be_visible()
            page.get_by_role("button", name="UI Meeting").click()
            expect(page.locator("#spaces-selected-name")).to_have_text("UI Meeting")
            expect(page.locator(".spaces-property-value")).to_have_text("110")
            page.get_by_role("button", name="UI Office").click()
            expect(page.locator("#spaces-selected-name")).to_have_text("UI Office")

            page.get_by_role("button", name="Edit space properties").click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1).handle"),
                "space-office",
            )

            page.get_by_role(
                "button", name="Open SpaceType: Office Space Type"
            ).click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1)"),
                {
                    "type": "SpaceType",
                    "handle": "space-type-office",
                    "name": "Office Space Type",
                },
            )

            page.locator('[data-spaces-view="loads"]').click()
            expect(page.locator("#spaces-loads")).to_be_visible()
            expect(page.locator("#spaces-loads")).to_contain_text("Office Lighting")
            expect(page.locator("#spaces-loads")).to_contain_text("Inherited default")
            page.get_by_role("button", name="Open Lights: Office Lighting").click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1).handle"),
                "lights-office",
            )

            page.locator('[data-spaces-view="surfaces"]').click()
            expect(page.locator("#spaces-surfaces")).to_be_visible()
            page.get_by_role("button", name="Open Surface: South Wall").click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1).type"),
                "Surface",
            )

            page.locator('[data-spaces-view="subsurfaces"]').click()
            expect(page.locator("#spaces-subsurfaces")).to_be_visible()
            page.get_by_role("button", name="Open SubSurface: South Window").click()
            self.assertEqual(
                page.evaluate("window.__spacesOpened.at(-1).handle"),
                "window-south",
            )

            page.locator('[data-spaces-view="properties"]').click()
            page.get_by_role("button", name="Edit Lighting Level").click()
            page.locator(".spaces-property-input").fill("7")
            page.get_by_role("button", name="Save").click()
            expect(page.locator(
                '#spaces-properties tr[data-field-id="lighting_level"]'
            )).to_have_attribute("data-assignment", "explicit")
            expect(page.locator(
                '#spaces-properties tr[data-field-id="lighting_level"] .spaces-property-value'
            )).to_have_text("7")
            self.assertEqual(
                page.evaluate("window.__spacesSaved"),
                [{
                    "space_handle": "space-office",
                    "field_id": "lighting_level",
                    "value": 7,
                }],
            )
            self.assertEqual(
                page.evaluate("window.__historyChanges"),
                [{"can_undo": True, "can_redo": False}],
            )
            self.assertEqual(page_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
