from __future__ import annotations

import importlib.util
import threading
import unittest
from pathlib import Path
from wsgiref.simple_server import make_server

from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_BROWSER_ENABLED = importlib.util.find_spec("playwright") is not None


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


@unittest.skipUnless(
    _BROWSER_ENABLED,
    "Install Playwright and Chromium to run library browser tests.",
)
class TestBrowserLibrary(unittest.TestCase):
    def test_browse_insert_delete_purge_preview_confirm_and_undo(self):
        from playwright.sync_api import expect, sync_playwright

        web = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(_stop_server, web, thread)

        page_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            module_path = (
                Path(__file__).resolve().parents[2]
                / "src/btap/ui/static/library-workflow.js"
            )
            module_source = module_path.read_text(encoding="utf-8")
            page.route(
                "**/static/library-workflow.js",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/javascript; charset=utf-8",
                    body=module_source,
                ),
            )
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator('button[data-panel="library"]').click()
            page.evaluate(
                """async () => {
                  const { createLibraryWorkflow } = await import(
                    "/static/library-workflow.js"
                  );
                  const entry = {
                    id: "ui.generic-mineral-wool.v1",
                    type: "Material",
                    name: "Generic mineral wool",
                    description: "An approved built-in material layer.",
                    targets: [{ type: "Construction", action: "append_layer" }],
                  };
                  const construction = {
                    handle: "construction-1",
                    type: "Construction",
                    name: "Exterior wall",
                  };
                  const materials = [
                    { handle: "material-1", type: "Material", name: "Old layer" },
                    { handle: "material-2", type: "Material", name: "Unused layer" },
                  ];
                  window.libraryCalls = [];
                  window.libraryRefreshes = 0;
                  window.emptyPurgePreview = false;
                  window.libraryWorkflow = createLibraryWorkflow({
                    state: { sessionId: "session-1" },
                    root: document.getElementById("details-library"),
                    refreshBrowser: async () => { window.libraryRefreshes += 1; },
                    api: async (path, options = {}) => {
                      const body = options.body ? JSON.parse(options.body) : null;
                      window.libraryCalls.push({ path, method: options.method || "GET", body });
                      if (path === "/api/ui/library") {
                        return {
                          items: [entry],
                          actions: {
                            duplicate_types: ["Material"],
                            delete_types: ["Material"],
                            purge_object_types: ["Material"],
                          },
                        };
                      }
                      if (path === "/api/ui/object-actions") {
                        return {
                          schema_version: 1,
                          duplicate_types: ["Material"],
                          delete_types: ["Material"],
                          purge_types: ["Material"],
                        };
                      }
                      if (path.includes("/objects?type=Construction")) {
                        return {
                          items: [
                            construction,
                            {
                              handle: "internal-construction-1",
                              type: "Construction:InternalSource",
                              name: "Internal source construction",
                            },
                          ],
                        };
                      }
                      if (path.includes("/objects?type=Material")) {
                        return { items: materials };
                      }
                      if (path.endsWith("/library/insert/preview")) {
                        return {
                          entry_id: body.entry_id,
                          revision: 7,
                          target: { ...construction },
                          insertion: {
                            type: "Material",
                            name: "Generic mineral wool",
                            values: { Thickness: 0.1 },
                          },
                          effects: {
                            created: [{ type: "Material", name: "Generic mineral wool" }],
                            updated: [{ ...construction }],
                          },
                        };
                      }
                      if (path.endsWith("/library/insert")) {
                        return { revision: 8, can_undo: true, can_redo: false };
                      }
                      if (path.endsWith("/objects/actions/preview")) {
                        if (body.action === "duplicate") {
                          return {
                            action: body.action,
                            revision: 8,
                            created: [{
                              handle: "preview-material-copy",
                              type: "Material",
                              name: "Old layer (copy)",
                            }],
                          };
                        }
                        const removed = body.action === "delete"
                          ? materials.filter((item) => body.handles.includes(item.handle))
                          : window.emptyPurgePreview ? [] : [materials[1]];
                        return {
                          action: body.action,
                          revision: 8,
                          removed,
                          removed_handles: removed.map((item) => item.handle).sort(),
                        };
                      }
                      if (path.endsWith("/objects/actions")) {
                        return { revision: 9, can_undo: true, can_redo: false };
                      }
                      if (path.endsWith("/history")) {
                        return { can_undo: false, can_redo: true };
                      }
                      throw new Error(`Unexpected API request: ${path}`);
                    },
                  });
                  await window.libraryWorkflow.open();
                }"""
            )

            expect(page.locator("#library-items")).to_contain_text(
                "Generic mineral wool"
            )
            expect(page.locator("#library-items [data-library-entry-id]")).to_have_count(1)
            page.get_by_role("button", name="Generic mineral wool").click()
            expect(page.locator("#library-target option")).to_have_count(2)
            expect(page.locator("#library-target")).not_to_contain_text(
                "Internal source construction"
            )
            page.locator("#library-target").select_option("construction-1")
            page.locator("#library-insert-preview").click()
            expect(page.locator("#library-preview-panel")).to_be_visible()
            expect(page.locator("#library-preview-summary")).to_contain_text(
                "Append Generic mineral wool to Exterior wall"
            )
            expect(page.locator("#library-preview-summary")).to_be_focused()
            insert_preview = page.evaluate(
                """() => window.libraryCalls.find((call) =>
                  call.path.endsWith("/library/insert/preview")
                )"""
            )
            self.assertEqual(
                insert_preview["body"],
                {
                    "entry_id": "ui.generic-mineral-wool.v1",
                    "target_handle": "construction-1",
                },
            )
            self.assertFalse(page.evaluate(
                """() => window.libraryCalls.some((call) =>
                  call.path.endsWith("/library/insert")
                )"""
            ))
            page.locator("#library-confirm").click()
            expect(page.locator("#library-undo")).to_be_enabled()
            self.assertEqual(
                page.evaluate(
                    """() => window.libraryCalls.find((call) =>
                      call.path.endsWith("/library/insert")
                    ).body"""
                ),
                {
                    "entry_id": "ui.generic-mineral-wool.v1",
                    "target_handle": "construction-1",
                    "expected_revision": 7,
                },
            )
            page.locator("#library-undo").click()
            expect(page.locator("#library-status")).to_have_text(
                "Library change undone."
            )

            page.locator("#library-operation").select_option("duplicate")
            page.locator("#library-object-type").select_option("Material")
            expect(page.locator("#library-object-list .library-object-select")).to_have_count(2)
            expect(page.locator("#library-action-preview")).to_be_disabled()
            page.locator("#library-object-list .library-object-select").first.check()
            page.locator("#library-object-list .library-object-select").nth(1).check()
            expect(page.locator("#library-action-preview")).to_be_disabled()
            page.locator("#library-object-list .library-object-select").nth(1).uncheck()
            expect(page.locator("#library-action-preview")).to_be_enabled()
            page.locator("#library-action-preview").click()
            expect(page.locator("#library-preview-summary")).to_have_text(
                "Duplicate selected material: 1 object."
            )
            expect(page.locator("#library-preview-changes")).to_contain_text(
                "The original Material remains unchanged."
            )
            self.assertFalse(page.evaluate(
                """() => window.libraryCalls.some((call) =>
                  call.path.endsWith("/objects/actions")
                )"""
            ))
            page.locator("#library-confirm").click()
            duplicate_call = page.evaluate(
                """() => window.libraryCalls.find((call) =>
                  call.path.endsWith("/objects/actions")
                )"""
            )
            self.assertEqual(
                duplicate_call["body"],
                {
                    "action": "duplicate",
                    "handles": ["material-1"],
                    "expected_revision": 8,
                    "expected_created": [
                        {"type": "Material", "name": "Old layer (copy)"},
                    ],
                },
            )
            expect(page.locator("#library-status")).to_have_text("Material duplicated.")
            page.locator("#library-undo").click()

            page.locator("#library-operation").select_option("delete")
            page.locator("#library-object-type").select_option("Material")
            expect(page.locator("#library-object-list .library-object-select")).to_have_count(2)
            page.locator("#library-object-list .library-object-select").first.check()
            page.locator("#library-action-preview").click()
            expect(page.locator("#library-preview-summary")).to_have_text(
                "Delete selected materials: 1 object."
            )
            delete_preview = page.evaluate(
                """() => window.libraryCalls.find((call) =>
                  call.path.endsWith("/objects/actions/preview")
                  && call.body.action === "delete"
                )"""
            )
            self.assertEqual(
                delete_preview["body"],
                {"action": "delete", "handles": ["material-1"]},
            )
            self.assertFalse(page.evaluate(
                """() => window.libraryCalls.some((call) =>
                  call.path.endsWith("/objects/actions")
                  && call.body.action === "delete"
                )"""
            ))
            page.locator("#library-confirm").click()
            delete_call = page.evaluate(
                """() => window.libraryCalls.filter((call) =>
                  call.path.endsWith("/objects/actions")
                  && call.body.action === "delete"
                ).at(-1)"""
            )
            self.assertEqual(delete_call["body"]["expected_revision"], 8)
            self.assertEqual(delete_call["body"]["expected_removed_handles"], ["material-1"])
            page.locator("#library-undo").click()

            page.locator("#library-operation").select_option("purge")
            expect(page.locator("#library-object-type option")).to_have_count(2)
            expect(page.locator("#library-object-type option").nth(1)).to_have_text(
                "Material"
            )
            page.locator("#library-object-type").select_option("Material")
            page.locator("#library-action-preview").click()
            expect(page.locator("#library-preview-summary")).to_have_text(
                "Purge unused materials: 1 object."
            )
            purge_preview = page.evaluate(
                """() => window.libraryCalls.filter((call) =>
                  call.path.endsWith("/objects/actions/preview")
                ).at(-1)"""
            )
            self.assertEqual(
                purge_preview["body"],
                {"action": "purge", "object_types": ["Material"]},
            )
            page.locator("#library-confirm").click()
            purge_call = page.evaluate(
                """() => window.libraryCalls.filter((call) =>
                  call.path.endsWith("/objects/actions")
                ).at(-1)"""
            )
            self.assertEqual(purge_call["body"]["action"], "purge")
            self.assertEqual(purge_call["body"]["object_types"], ["Material"])
            self.assertEqual(purge_call["body"]["expected_removed_handles"], ["material-2"])
            page.evaluate("window.emptyPurgePreview = true")
            page.locator("#library-action-preview").click()
            expect(page.locator("#library-preview-summary")).to_have_text(
                "Purge unused materials: 0 objects."
            )
            expect(page.locator("#library-confirm")).to_be_disabled()
            self.assertEqual(
                page.evaluate("window.libraryRefreshes"),
                7,
            )
            self.assertTrue(page.evaluate(
                """() => window.libraryCalls.every((call) =>
                  call.path.startsWith("/api/")
                )"""
            ))
            self.assertEqual(page_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
