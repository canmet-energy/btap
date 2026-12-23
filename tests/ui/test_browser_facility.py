from __future__ import annotations

import importlib.util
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


def _workspace(test_case):
    directory = Path(__file__).parent / f".facility-browser-{uuid4().hex}"
    directory.mkdir()
    test_case.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    return directory


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _viewer_server(test_case, openstudio, prepare=None):
    """Serve two side-by-side 4 m rooms on a ground story and one above the east room."""
    def room(model, name, x0, z0, story):
        floor_print = openstudio.Point3dVector([
            openstudio.Point3d(x0, 0, z0),
            openstudio.Point3d(x0, 4, z0),
            openstudio.Point3d(x0 + 4, 4, z0),
            openstudio.Point3d(x0 + 4, 0, z0),
        ])
        space = openstudio.model.Space.fromFloorPrint(floor_print, 3.0, model).get()
        space.setName(name)
        space.setBuildingStory(story)
        return str(space.handle())

    model = openstudio.model.Model()
    model.getBuilding().setName("UI viewer building")
    ground = openstudio.model.BuildingStory(model)
    ground.setName("UI ground story")
    ground.setNominalZCoordinate(0)
    upper = openstudio.model.BuildingStory(model)
    upper.setName("UI upper story")
    upper.setNominalZCoordinate(3)
    handles = {
        "UI west room": room(model, "UI west room", 0, 0, ground),
        "UI east room": room(model, "UI east room", 4, 0, ground),
        "UI upper room": room(model, "UI upper room", 4, 3, upper),
    }
    if prepare is not None:
        prepare(model)
    model_path = _workspace(test_case) / "viewer.osm"
    test_case.assertTrue(model.save(openstudio.path(str(model_path)), True))
    server = make_server("127.0.0.1", 0, create_app(ModelSessions(), startup_model=model_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    test_case.addCleanup(_stop_server, server, thread)
    return server, handles


def _facility_model(openstudio):
    model = openstudio.model.Model()
    building = model.getBuilding()
    building.setName("UI hierarchy building")
    if not building.setNorthAxis(0):
        raise AssertionError("Could not set the building north axis")

    story = openstudio.model.BuildingStory(model)
    story.setName("UI original story")
    spaces = []
    for name in ("UI lobby", "UI office"):
        space = openstudio.model.Space(model)
        space.setName(name)
        if not space.setBuildingStory(story):
            raise AssertionError(f"Could not assign {name} to the test story")
        spaces.append(space)
    return model


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserFacility(unittest.TestCase):
    def test_edit_building_and_story_save_reopen_keeps_spaces_linked(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        workspace = _workspace(self)
        model_path = workspace / "facility.osm"
        model = _facility_model(openstudio)
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))
        server = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(_stop_server, server, thread)
        page_errors = []

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.locator("#model-file").set_input_files(str(model_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded facility.osm")

            page.locator('.browser-group-toggle[data-group="facility"]').click()
            tree = page.get_by_role("tree", name="Building tree")

            def item(name):
                return tree.get_by_role("treeitem", name=name, exact=True)

            def story_spaces(name):
                return item(name).locator(":scope > [role=group] > [role=treeitem]")

            expect(page.locator("#browser-subtabs button")).to_have_count(0)
            page.get_by_role("button", name="Show spaces").click()
            expect(story_spaces("UI original story")).to_have_count(2)
            expect(item("UI lobby")).to_be_visible()
            expect(item("UI office")).to_be_visible()

            item("UI original story").locator(":scope > .model-tree-row").click()
            story_name = next(
                field for field in get_object_type("BuildingStory")["fields"]
                if field["name"] == "Name"
            )
            story_name_input = page.locator(
                f'.section-card[data-object-type="BuildingStory"] '
                f'[data-field-id="{story_name["id"]}"]'
            )
            story_name_input.fill("UI renamed story")
            page.locator(
                '.section-card[data-object-type="BuildingStory"]'
            ).get_by_role("button", name="Save changes").click()
            expect(item("UI renamed story")).to_be_visible()

            item("UI hierarchy building").locator(":scope > .model-tree-row").click()
            north_axis = next(
                field for field in get_object_type("Building")["fields"]
                if field["name"] == "North Axis"
            )
            north_axis_input = page.locator(
                f'.section-card[data-object-type="Building"] '
                f'[data-field-id="{north_axis["id"]}"]'
            )
            north_axis_input.fill("30")
            page.locator(
                '.section-card[data-object-type="Building"]'
            ).get_by_role("button", name="Save changes").click()
            expect(north_axis_input).to_have_value("30")

            with page.expect_download() as download_info:
                page.get_by_role("button", name="Download OSM").click()
            downloaded = workspace / download_info.value.suggested_filename
            download_info.value.save_as(downloaded)
            page.locator("#model-file").set_input_files(str(downloaded))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text(
                f"Loaded {downloaded.name}"
            )

            page.locator('.browser-group-toggle[data-group="facility"]').click()
            page.get_by_role("button", name="Show spaces").click()
            expect(story_spaces("UI renamed story")).to_have_count(2)
            expect(item("UI lobby")).to_be_visible()
            expect(item("UI office")).to_be_visible()
            item("UI hierarchy building").locator(":scope > .model-tree-row").click()
            reopened_north_axis = page.locator(
                f'.section-card[data-object-type="Building"] '
                f'[data-field-id="{north_axis["id"]}"]'
            )
            expect(reopened_north_axis).to_have_value("30")
            self.assertEqual(page_errors, [])
            browser.close()

    def test_startup_model_opens_without_upload_and_reload_resumes_it(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        workspace = _workspace(self)
        model_path = workspace / "startup.osm"
        self.assertTrue(
            _facility_model(openstudio).save(openstudio.path(str(model_path)), True)
        )
        server = make_server(
            "127.0.0.1", 0, create_app(ModelSessions(), startup_model=model_path)
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(_stop_server, server, thread)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            expect(page.locator("#model-state")).to_contain_text("Loaded startup.osm")
            page.locator('.browser-group-toggle[data-group="facility"]').click()
            tree = page.get_by_role("tree", name="Building tree")
            expect(
                tree.get_by_role("treeitem", name="UI hierarchy building", exact=True)
            ).to_be_visible()

            page.reload()
            expect(page.locator("#model-state")).to_contain_text("Resumed model session")
            self.assertEqual(page_errors, [])
            browser.close()

    def test_3d_view_and_building_tree_select_each_other(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        server, handles = _viewer_server(self, openstudio)
        west, upper_room = handles["UI west room"], handles["UI upper room"]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
            )
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            expect(page.locator("#model-state")).to_contain_text("Loaded viewer.osm")
            page.locator('.browser-group-toggle[data-group="facility"]').click()
            viewer = page.locator("#model-viewer")
            canvas = viewer.locator("canvas")
            expect(viewer).to_have_attribute("data-state", "ready", timeout=30000)
            expect(canvas).to_be_visible()
            expect(viewer).to_have_attribute("data-highlight-count", "0")
            expect(viewer).to_have_attribute("data-reference", "on")
            reference = viewer.get_by_label("Ground, axes and 6 ft figure")
            reference.uncheck()
            expect(viewer).to_have_attribute("data-reference", "")
            reference.check()
            tree = page.get_by_role("tree", name="Building tree")

            def item(name):
                return tree.get_by_role("treeitem", name=name, exact=True)

            def click_canvas(fraction_x):
                box = canvas.bounding_box()
                page.mouse.click(
                    box["x"] + box["width"] * fraction_x, box["y"] + box["height"] / 2
                )

            viewer.get_by_role("button", name="Top view").click()
            click_canvas(0.42)
            expect(item("UI west room")).to_have_attribute("aria-selected", "true")
            expect(page.locator("#form-title")).to_contain_text("UI west room")
            expect(viewer).to_have_attribute("data-highlight", f"Space:{west}")

            page.get_by_role("button", name="Show spaces").click()
            item("UI upper room").locator(":scope > .model-tree-row").click()
            expect(viewer).to_have_attribute("data-highlight", f"Space:{upper_room}")

            item("UI east room").locator(":scope > .model-tree-row").click()
            viewer.get_by_label("Hide stories above").check()
            expect(viewer).not_to_have_attribute("data-cut", "")
            item("UI west room").locator(":scope > .model-tree-row").click()
            # The properties pop-up floats over the view; close it to pick.
            page.keyboard.press("Escape")
            click_canvas(0.58)
            expect(item("UI east room")).to_have_attribute("aria-selected", "true")

            page.keyboard.press("Escape")
            viewer.get_by_label("Click selects").select_option("story")
            click_canvas(0.42)
            expect(item("UI ground story")).to_have_attribute("aria-selected", "true")
            expect(page.locator("#form-title")).to_contain_text("UI ground story")
            self.assertEqual(page_errors, [])
            browser.close()

    def test_3d_section_box_clips_picking_and_the_view_does_not_edit(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        server, _handles = _viewer_server(self, openstudio)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
            )
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            expect(page.locator("#model-state")).to_contain_text("Loaded viewer.osm")
            page.locator('.browser-group-toggle[data-group="facility"]').click()
            viewer = page.locator("#model-viewer")
            expect(viewer).to_have_attribute("data-state", "ready", timeout=30000)
            canvas = viewer.locator("canvas")
            tree = page.get_by_role("tree", name="Building tree")
            west_item = tree.get_by_role("treeitem", name="UI west room", exact=True)

            page.get_by_role("button", name="Show spaces").click()
            west_item.locator(":scope > .model-tree-row").click()
            # Facility views and selects; it offers no geometry editing.
            expect(viewer.locator(".model-viewer-move")).to_have_count(0)
            expect(viewer.get_by_role("button", name="Drag in 3D")).to_have_count(0)
            page.keyboard.press("Escape")
            viewer.get_by_role("button", name="Top view").click()

            # The section box fits the selection; the east room is clipped away,
            # so clicking where it is drawn does not pick it.
            viewer.get_by_role("button", name="Box to selection").click()
            expect(viewer.get_by_label("Section box")).to_be_checked()
            expect(viewer).to_have_attribute("data-clip-planes", "6")
            expect(viewer).to_have_attribute(
                "data-section-box", "-0.50,-0.50,-0.50,4.50,4.50,3.50"
            )
            box = canvas.bounding_box()
            page.mouse.click(box["x"] + box["width"] * 0.58, box["y"] + box["height"] / 2)
            page.wait_for_timeout(300)
            expect(west_item).to_have_attribute("aria-selected", "true")
            viewer.get_by_label("Section box").uncheck()
            expect(viewer).to_have_attribute("data-clip-planes", "0")
            box = canvas.bounding_box()  # hiding the sliders moved the canvas up
            page.mouse.click(box["x"] + box["width"] * 0.58, box["y"] + box["height"] / 2)
            # Unclipped, the room above the east room is what the top view hits.
            expect(
                tree.get_by_role("treeitem", name="UI upper room", exact=True)
            ).to_have_attribute("aria-selected", "true")
            self.assertEqual(page_errors, [])
            browser.close()

    def test_surface_shows_its_inherited_construction_and_area(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        def story_default_wall(model):
            story = model.getBuildingStoryByName("UI ground story").get()
            construction_set = openstudio.model.DefaultConstructionSet(model)
            construction_set.setName("UI story set")
            exterior = openstudio.model.DefaultSurfaceConstructions(model)
            wall = openstudio.model.Construction(model)
            wall.setName("UI story wall")
            assert exterior.setWallConstruction(wall)
            assert construction_set.setDefaultExteriorSurfaceConstructions(exterior)
            assert story.setDefaultConstructionSet(construction_set)
            west = model.getSpaceByName("UI west room").get()
            south = next(
                surface for surface in west.surfaces()
                if surface.surfaceType() == "Wall" and surface.outwardNormal().y() < -0.9
            )
            south.setName("UI west south wall")

        server, _ = _viewer_server(self, openstudio, story_default_wall)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 1200})
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            expect(page.locator("#model-state")).to_contain_text("Loaded viewer.osm")
            page.locator('.browser-group-toggle[data-group="facility"]').click()
            tree = page.get_by_role("tree", name="Building tree")
            page.get_by_role("button", name="Show spaces").click()
            room = tree.get_by_role("treeitem", name="UI west room", exact=True)
            room.locator(":scope > .model-tree-row .model-tree-toggle").click()
            room.get_by_role("treeitem", name="UI west south wall", exact=True).locator(
                ":scope > .model-tree-row"
            ).click()
            expect(page.locator("#form-title")).to_contain_text("UI west south wall")

            construction = page.get_by_label("Construction Name")
            expect(construction.locator("option:checked")).to_have_text("Default: UI story wall")
            note = page.locator(".inherited-note")
            expect(note).to_contain_text("Inherited from")
            expect(note.get_by_role("button")).to_have_text([
                "Building story: UI ground story",
                "DefaultConstructionSet: UI story set",
                "Construction: UI story wall",
            ])
            computed = page.locator(".computed-value-list")
            expect(computed).to_contain_text("Gross area")
            expect(computed).to_contain_text("12 m2")

            note.get_by_role("button", name="DefaultConstructionSet: UI story set").click()
            expect(page.locator("#form-title")).to_contain_text("UI story set")
            self.assertEqual(page_errors, [])
            browser.close()

    def test_back_returns_through_followed_links_and_workflow_changes(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        server, _ = _viewer_server(self, openstudio)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 1100})
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            expect(page.locator("#model-state")).to_contain_text("Loaded viewer.osm")
            back = page.get_by_role("button", name="← Back")
            title = page.locator("#form-title")
            current_group = page.locator(".browser-group-toggle[aria-current=true]")
            expect(back).to_be_disabled()

            page.locator('.browser-group-toggle[data-group="facility"]').click()
            tree = page.get_by_role("tree", name="Building tree")
            page.get_by_role("button", name="Show spaces").click()
            tree.get_by_role("treeitem", name="UI west room", exact=True).locator(
                ":scope > .model-tree-row"
            ).click()
            expect(title).to_have_text("Space: UI west room")
            page.get_by_role("button", name="Open linked Building story").click()
            expect(title).to_have_text("Building story: UI ground story")
            expect(back).to_have_attribute("title", "Back to Space: UI west room (Alt+←)")
            page.locator('.browser-group-toggle[data-group="building"]').click()
            expect(current_group).to_have_text("Site")
            # Typing and saving are not navigation: no entry is added.
            page.locator("#site-name").fill("Back test site")

            back.click()
            expect(current_group).to_have_text("Facility")
            expect(title).to_have_text("Building story: UI ground story")
            back.click()
            expect(title).to_have_text("Space: UI west room")
            expect(tree.get_by_role("treeitem", name="UI west room", exact=True)).to_have_attribute(
                "aria-selected", "true"
            )
            # The browser's own Forward and Back use the same entries.
            page.go_forward()
            expect(title).to_have_text("Building story: UI ground story")
            page.go_back()
            expect(title).to_have_text("Space: UI west room")
            back.click()
            back.click()
            expect(current_group).not_to_have_text("Facility")
            expect(back).to_be_disabled()
            self.assertEqual(page_errors, [])
            browser.close()

    def test_building_tree_navigates_selects_and_survives_edits(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        workspace = _workspace(self)
        model_path = workspace / "tree.osm"
        model = _facility_model(openstudio)
        office = model.getSpaceByName("UI office").get()
        wall = openstudio.model.Surface(openstudio.Point3dVector([
            openstudio.Point3d(0, 0, 3),
            openstudio.Point3d(0, 0, 0),
            openstudio.Point3d(4, 0, 0),
            openstudio.Point3d(4, 0, 3),
        ]), model)
        wall.setName("UI office wall")
        wall.setSpace(office)
        loose = openstudio.model.Space(model)
        loose.setName("UI loose space")
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))
        server = make_server("127.0.0.1", 0, create_app(ModelSessions()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(_stop_server, server, thread)
        page_errors = []

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.locator("#model-file").set_input_files(str(model_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded tree.osm")

            page.locator('.browser-group-toggle[data-group="facility"]').click()
            tree = page.get_by_role("tree", name="Building tree")
            expect(tree).to_be_visible()

            def item(name):
                return tree.get_by_role("treeitem", name=name, exact=True)

            building = item("UI hierarchy building")
            story = item("UI original story")
            expect(building).to_have_attribute("aria-expanded", "true")
            expect(story).to_have_attribute("aria-expanded", "false")
            expect(item("Spaces without a story")).to_be_visible()

            page.get_by_role("button", name="Show spaces").click()
            expect(item("UI lobby")).to_be_visible()
            expect(item("UI loose space")).to_be_visible()
            self.assertIn("No thermal zone", item("UI lobby").locator(":scope > .model-tree-row").get_attribute("title"))

            story.locator(":scope > .model-tree-row").click()
            expect(story).to_have_attribute("aria-selected", "true")
            expect(page.locator("#form-title")).to_contain_text("UI original story")
            story.press("ArrowLeft")
            expect(item("UI lobby")).to_be_hidden()
            story.press("ArrowRight")
            expect(item("UI lobby")).to_be_visible()
            story.press("ArrowRight")
            expect(item("UI lobby")).to_be_focused()
            item("UI lobby").press("ArrowDown")
            office_item = item("UI office")
            expect(office_item).to_be_focused()
            office_item.press("ArrowRight")
            expect(item("UI office wall")).to_be_visible()
            office_item.press("ArrowDown")
            item("UI office wall").press("Enter")
            expect(page.locator("#form-title")).to_contain_text("UI office wall")

            story.locator(":scope > .model-tree-row").click()
            story_name = next(
                field for field in get_object_type("BuildingStory")["fields"]
                if field["name"] == "Name"
            )
            card = page.locator('.section-card[data-object-type="BuildingStory"]')
            card.locator(f'[data-field-id="{story_name["id"]}"]').fill("UI renamed story")
            card.get_by_role("button", name="Save changes").click()
            renamed = item("UI renamed story")
            expect(renamed).to_be_visible()
            expect(renamed).to_have_attribute("aria-selected", "true")
            expect(item("UI office wall")).to_be_visible()

            page.get_by_role("button", name="Collapse all").click()
            expect(item("UI renamed story")).to_be_hidden()
            self.assertEqual(page_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
