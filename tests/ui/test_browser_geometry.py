from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_MODULE = Path(__file__).resolve().parents[2] / "src/btap/ui/static/geometry-workflow.js"
_ORIGIN = "http://geometry.test"
_BROWSER_ENABLED = importlib.util.find_spec("playwright") is not None
_WINDOW_NAME = '<img src=x onerror="window.unsafe = true">'


def _floor(handle, x, y, z):
    return {
        "handle": handle,
        "name": "Floor",
        "surface_type": "Floor",
        "outside_boundary_condition": "Ground",
        "vertices": [[x, y, z], [x + 8, y, z], [x + 8, y + 5, z], [x, y + 5, z]],
        "subsurfaces": [],
    }


def _space(handle, name, *surfaces):
    return {
        "handle": handle,
        "name": name,
        "floor_area_m2": 40,
        "volume_m3": 120,
        "surfaces": list(surfaces),
    }


_GEOMETRY = {
    "stories": [
        {
            "handle": "story-one",
            "name": "Main floor",
            "spaces": [
                _space(
                    "space-one",
                    "Main room",
                    _floor("floor-one", 10, 20, 2),
                    {
                        "handle": "wall-one",
                        "name": "Facade",
                        "surface_type": "Wall",
                        "outside_boundary_condition": "Outdoors",
                        "vertices": [[10, 20, 2], [18, 20, 2], [18, 20, 5], [10, 20, 5]],
                        "subsurfaces": [
                            {
                                "handle": "window-one",
                                "name": _WINDOW_NAME,
                                "surface_type": "FixedWindow",
                                "vertices": [[11, 20, 3], [13, 20, 3], [13, 20, 4], [11, 20, 4]],
                            },
                        ],
                    },
                ),
                _space("space-east", "East room", _floor("floor-east", 20, 20, 2)),
            ],
        },
        {
            "handle": "story-two",
            "name": "Upper floor",
            "spaces": [_space("space-two", "Upper room", _floor("floor-two", 10, 20, 5))],
        },
        {
            "handle": None,
            "name": None,
            "spaces": [
                _space(
                    "space-unassigned",
                    "Unassigned room",
                    {**_floor("floor-unassigned", 0, 0, 0), "vertices": []},
                ),
            ],
        },
    ],
}


@unittest.skipUnless(_BROWSER_ENABLED, "Install Playwright and Chromium for geometry tests.")
class TestBrowserGeometry(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 390, "height": 760})
        self.page.set_default_timeout(5000)
        self.page_errors = []
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.page.route(
            f"{_ORIGIN}/",
            lambda route: route.fulfill(
                content_type="text/html; charset=utf-8",
                headers={"Content-Security-Policy": "default-src 'self'; object-src 'none'"},
                body=(
                    '<!doctype html><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1">'
                    '<main id="geometry"></main>'
                ),
            ),
        )
        self.page.route(
            f"{_ORIGIN}/geometry-workflow.js",
            lambda route: route.fulfill(
                content_type="text/javascript; charset=utf-8",
                body=_MODULE.read_text(encoding="utf-8"),
            ),
        )
        self.page.goto(f"{_ORIGIN}/")
        self.page.evaluate(
            """async () => {
              const { createGeometryWorkflow } = await import("/geometry-workflow.js");
              window.geometryState = { sessionId: "model-a", locale: "en" };
              window.geometryRoot = document.getElementById("geometry");
              window.inspected = [];
              window.geometryApi = async (path, options) => {
                const response = await fetch(path, options);
                if (!response.ok) throw new Error(await response.text());
                return response.json();
              };
              window.geometry = createGeometryWorkflow({
                state: geometryState, root: geometryRoot,
                api: (...args) => geometryApi(...args),
                t: (key) => key === "workflow.geometry" ? "Geometry overview" : key,
                tf: (key) => key,
                openBrowserObject: (...args) => inspected.push(args),
              });
            }"""
        )

    def test_world_projections_filters_and_inspector_selection(self):
        from playwright.sync_api import expect

        page = self.page
        requests = []

        def geometry_response(route):
            requests.append((route.request.method, route.request.url))
            route.fulfill(json=_GEOMETRY)

        page.route("**/api/models/**/geometry", geometry_response)
        page.evaluate("geometry.refresh()")
        self.assertEqual(requests, [("GET", f"{_ORIGIN}/api/models/model-a/geometry")])
        expect(page.get_by_role("heading", name="Geometry overview")).to_be_visible()
        story = page.get_by_label("Building story")
        expect(story.locator("option:checked")).to_have_text("Main floor")
        expect(page.get_by_role("status")).to_have_text("Spaces: 2 · Surfaces: 3 · Subsurfaces: 1")
        expect(page.locator(".geometry-metrics").first).to_have_text("Floor area: 40 m² · Volume: 120 m³")
        floor = page.locator('svg [data-geometry-handle="floor-one"]')
        east = page.locator('svg [data-geometry-handle="floor-east"]')
        x, width, height = floor.evaluate(
            "(node) => { const { x, width, height } = node.getBBox(); return [x, width, height]; }"
        )
        self.assertAlmostEqual(width / height, 8 / 5, places=2)
        self.assertGreater(east.evaluate("(node) => node.getBBox().x"), x + width)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        expect(page.locator('#geometry img, #geometry [contenteditable], #geometry input')).to_have_count(0)

        page.get_by_label("Space", exact=True).select_option(label="Main room")
        expect(east).to_have_count(0)
        view = page.get_by_label("Projection")
        view.select_option("elevation_x")
        wall = page.locator('svg [data-geometry-handle="wall-one"]')
        opening = page.locator('svg [data-geometry-handle="window-one"]')
        expect(opening).to_have_attribute("data-object-type", "SubSurface")
        self.assertGreater(opening.bounding_box()["height"], 10)
        wall.click()
        opening.click()
        expect(opening).to_have_class("geometry-selected")
        expect(page.get_by_role("button", name=_WINDOW_NAME)).to_have_attribute("aria-current", "true")
        self.assertEqual(page.evaluate("inspected"), [
            ["Surface", "wall-one", "Facade", True],
            ["SubSurface", "window-one", _WINDOW_NAME, True],
        ])

        outside = page.get_by_label("Outside boundary")
        outside.select_option(label="Outdoors")
        expect(floor).to_have_count(0)
        expect(page.locator(".geometry-object-meta").last).to_have_text(
            "FixedWindow · Outdoors · Gross area: 2 m²"
        )
        view.focus()
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name="Facade")).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name=_WINDOW_NAME)).to_be_focused()
        page.keyboard.press("Space")
        self.assertEqual(page.evaluate("inspected.at(-1)"), ["SubSurface", "window-one", _WINDOW_NAME, True])

        page.evaluate("geometry.refresh()")
        expect(view).to_have_value("elevation_x")
        expect(outside.locator("option:checked")).to_have_text("Outdoors")
        story.select_option(label="Upper floor")
        expect(outside.locator("option:checked")).to_have_text("All boundaries")
        expect(opening).to_have_count(0)
        page.get_by_role("button", name="Floor", exact=True).press("Enter")
        self.assertEqual(page.evaluate("inspected.at(-1)"), ["Surface", "floor-two", "Floor", True])
        story.select_option(label="No story assigned")
        expect(page.get_by_text("No drawable surfaces match these filters.")).to_be_visible()
        expect(page.get_by_role("button", name="Floor", exact=True)).to_be_visible()
        self.assertTrue(all(method == "GET" for method, _ in requests))
        self.assertEqual(self.page_errors, [])

    def test_pending_requests_cannot_repopulate_cleared_or_replaced_geometry(self):
        from playwright.sync_api import expect

        page = self.page
        page.evaluate(
            """() => {
              window.tasks = [];
              window.replies = [];
              window.geometryApi = (_path, { signal }) => new Promise((resolve, reject) => {
                replies.push({ resolve, reject, signal });
              });
              tasks.push(geometry.refresh());
              geometry.clear();
              tasks.push(geometry.refresh());
            }"""
        )
        self.assertTrue(page.evaluate("replies[0].signal.aborted"))
        # An API client can resolve despite an abort. Even with the same model
        # open again, a reply from the previous visit must not win.
        page.evaluate("async (result) => { replies[0].resolve(result); await tasks[0]; }", _GEOMETRY)
        expect(page.get_by_role("status")).to_have_text("Loading geometry…")
        expect(page.locator("svg")).to_have_count(0)
        page.evaluate(
            """async (result) => {
              geometryState.sessionId = "model-b";
              replies[1].resolve(result);
              await tasks[1];
            }""",
            _GEOMETRY,
        )
        expect(page.get_by_role("status")).to_have_text("Loading geometry…")
        expect(page.locator("svg")).to_have_count(0)
        page.evaluate(
            """async () => {
              tasks.push(geometry.refresh());
              replies[2].resolve({ stories: [] });
              await tasks[2];
            }"""
        )
        expect(page.get_by_role("status")).to_have_text("No spaces to display.")
        expect(page.locator("svg")).to_have_count(0)
        page.evaluate(
            """async () => {
              tasks.push(geometry.refresh());
              geometry.clear();
              geometryRoot.hidden = true;
              replies[3].reject(new Error("Late failure"));
              await tasks[3];
            }"""
        )
        expect(page.locator("#geometry")).to_be_empty()
        self.assertEqual(self.page_errors, [])

    def test_missing_model_and_request_failure_are_not_shown_as_empty_geometry(self):
        from playwright.sync_api import expect

        page = self.page
        page.evaluate(
            """async () => {
              geometryState.sessionId = "";
              window.called = false;
              geometryApi = () => {
                called = true;
                throw new Error("<b>Service unavailable</b>");
              };
              await geometry.refresh();
            }"""
        )
        expect(page.get_by_role("status")).to_have_text("Load a model to view its geometry.")
        self.assertFalse(page.evaluate("called"))
        page.evaluate('geometryState.sessionId = "model-a"; geometry.refresh()')
        status = page.get_by_role("status")
        expect(status).to_have_text("Could not load geometry: <b>Service unavailable</b>")
        expect(status.locator("b")).to_have_count(0)
        expect(page.locator("svg")).to_have_count(0)
        self.assertEqual(self.page_errors, [])
