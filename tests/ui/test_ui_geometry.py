from __future__ import annotations

import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from btap.ui.models import ModelSessions
from btap.ui.server import create_app
from tests.support import needs_sdk

_OWNER = "modeller@example.com"
_PROXY_TOKEN = "p" * 32


def _geometry_model():
    import openstudio

    def points(*xyz):
        return openstudio.Point3dVector([openstudio.Point3d(*point) for point in xyz])

    model = openstudio.model.Model()
    assert model.getBuilding().setNorthAxis(37)
    stories = {}
    for name in ("Lower", "Upper", "Empty"):
        story = openstudio.model.BuildingStory(model)
        story.setName(name)
        stories[name] = story

    def room(name, width, depth, height, origin, rotation=0, story=None):
        created = openstudio.model.Space.fromFloorPrint(
            points((0, 0, 0), (0, depth, 0), (width, depth, 0), (width, 0, 0)),
            height, model, name,
        )
        assert created.is_initialized()
        space = created.get()
        assert space.setXOrigin(origin[0])
        assert space.setYOrigin(origin[1])
        assert space.setZOrigin(origin[2])
        assert space.setDirectionofRelativeNorth(rotation)
        if story is not None:
            assert space.setBuildingStory(stories[story])
        return space

    lower = room("Lower room", 4, 3, 3, (10, 20, 2), story="Lower")
    upper = room("Upper room", 3, 4, 3, (10, 23, 5), rotation=90, story="Upper")
    detached = room("Detached room", 2, 1, 2, (-5, -8, 0))
    empty_space = openstudio.model.Space(model)
    empty_space.setName("Unbuilt room")
    assert empty_space.setBuildingStory(stories["Lower"])

    surfaces = {
        surface.nameString(): surface for space in (lower, upper) for surface in space.surfaces()
    }
    ceiling = surfaces["Lower room RoofCeiling"]
    floor = surfaces["Upper room Floor"]
    assert ceiling.setAdjacentSurface(floor)
    wall = surfaces["Upper room Wall 4"]
    window = openstudio.model.SubSurface(
        points((2, 0, 2.25), (1, 0, 2.25), (1, 0, 1.25), (2, 0, 1.25)), model,
    )
    window.setName("Upper window")
    assert window.setSurface(wall)
    assert window.setSubSurfaceType("FixedWindow")

    slab = openstudio.model.Construction(model)
    slab.setName("Replacement slab")
    material = openstudio.model.StandardOpaqueMaterial(model)
    assert slab.setLayers([material])
    return model, {
        "lower_story": str(stories["Lower"].handle()),
        "upper_story": str(stories["Upper"].handle()),
        "lower_space": str(lower.handle()),
        "upper_space": str(upper.handle()),
        "detached": str(detached.handle()),
        "ceiling": str(ceiling.handle()),
        "floor": str(floor.handle()),
        "wall": str(wall.handle()),
        "window": str(window.handle()),
        "slab": str(slab.handle()),
    }


@needs_sdk
class TestGeometryAPI(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "BTAP_UI_AUTH_MODE": "proxy",
            "BTAP_UI_API_TOKEN": _PROXY_TOKEN,
            "BTAP_UI_IDENTITY_HEADER": "X-Forwarded-Email",
        }))
        self.app = create_app(ModelSessions())
        model, self.handles = _geometry_model()
        status, response = self.request("POST", "/api/models", str(model.toIdfFile()).encode())
        self.assertEqual(status, 201, response)
        self.model_url = f"/api/models/{response['session_id']}"
        self.geometry_url = f"{self.model_url}/geometry"

    def request(self, method, path, body=b"", *, principal=_OWNER):
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "CONTENT_LENGTH": str(len(body)),
            "CONTENT_TYPE": "application/json",
            "wsgi.input": BytesIO(body),
            "REMOTE_ADDR": "127.0.0.1",
        }
        if principal is not None:
            environ["HTTP_X_BTAP_PROXY_TOKEN"] = _PROXY_TOKEN
            environ["HTTP_X_FORWARDED_EMAIL"] = principal
        response = {}

        def start_response(status, headers):
            response["status"] = int(status.split()[0])

        payload = b"".join(self.app(environ, start_response))
        return response["status"], json.loads(payload)

    def get(self, path):
        status, response = self.request("GET", path)
        self.assertEqual(status, 200, response)
        return response

    def assert_vertices(self, polygon, expected):
        vertices = polygon["vertices"]
        self.assertEqual(len(vertices), len(expected))
        for actual, point in zip(vertices, expected, strict=True):
            self.assertEqual(len(actual), 3)
            for value, coordinate in zip(actual, point, strict=True):
                self.assertAlmostEqual(value, coordinate)

    def test_story_geometry_uses_one_building_frame_for_surfaces_and_openings(self):
        stories = {story["name"]: story for story in self.get(self.geometry_url)["stories"]}
        self.assertEqual(set(stories), {"Lower", "Upper", None})
        self.assertEqual(stories["Lower"]["handle"], self.handles["lower_story"])
        self.assertEqual(stories["Upper"]["handle"], self.handles["upper_story"])
        self.assertIsNone(stories[None]["handle"])
        self.assertEqual(
            {name: {space["name"] for space in story["spaces"]} for name, story in stories.items()},
            {"Lower": {"Lower room", "Unbuilt room"}, "Upper": {"Upper room"},
             None: {"Detached room"}},
        )
        spaces = {space["name"]: space for story in stories.values() for space in story["spaces"]}
        for name, handle, area, volume in (
            ("Lower room", "lower_space", 12, 36),
            ("Upper room", "upper_space", 12, 36),
            ("Detached room", "detached", 2, 4),
        ):
            space = spaces[name]
            self.assertEqual(space["handle"], self.handles[handle])
            self.assertAlmostEqual(space["floor_area_m2"], area)
            self.assertAlmostEqual(space["volume_m3"], volume)
            self.assertEqual(len(space["surfaces"]), 6)
        self.assertEqual(spaces["Unbuilt room"]["surfaces"], [])

        lower = {surface["handle"]: surface for surface in spaces["Lower room"]["surfaces"]}
        upper = {surface["handle"]: surface for surface in spaces["Upper room"]["surfaces"]}
        ceiling = lower[self.handles["ceiling"]]
        floor = upper[self.handles["floor"]]
        self.assertEqual(ceiling["surface_type"], "RoofCeiling")
        self.assertEqual(floor["surface_type"], "Floor")
        self.assertEqual(ceiling["outside_boundary_condition"], "Surface")
        self.assertEqual(floor["outside_boundary_condition"], "Surface")
        self.assert_vertices(ceiling, [(14, 20, 5), (14, 23, 5), (10, 23, 5), (10, 20, 5)])
        self.assert_vertices(floor, [(10, 23, 5), (14, 23, 5), (14, 20, 5), (10, 20, 5)])

        wall = upper[self.handles["wall"]]
        self.assertEqual(wall["name"], "Upper room Wall 4")
        self.assertEqual(wall["outside_boundary_condition"], "Outdoors")
        self.assert_vertices(wall, [(10, 20, 8), (10, 23, 8), (10, 23, 5), (10, 20, 5)])
        windows = {window["handle"]: window for window in wall["subsurfaces"]}
        self.assertEqual(set(windows), {self.handles["window"]})
        window = windows[self.handles["window"]]
        self.assertEqual(window["name"], "Upper window")
        self.assertEqual(window["surface_type"], "FixedWindow")
        self.assert_vertices(window, [
            (10, 21, 7.25), (10, 22, 7.25), (10, 22, 6.25), (10, 21, 6.25),
        ])

    def command(self, command):
        return self.request(
            "POST", f"{self.model_url}/commands", json.dumps(command).encode()
        )

    def space_geometry(self, name):
        return next(
            space for story in self.get(self.geometry_url)["stories"]
            for space in story["spaces"] if space["name"] == name
        )

    def test_translate_space_moves_drawn_geometry_by_the_delta_and_undoes(self):
        # Keyed by handle: undo reloads the model, which iterates surfaces in
        # a different order.
        def points(space):
            return {
                polygon["handle"]: polygon["vertices"] for surface in space["surfaces"]
                for polygon in (surface, *surface["subsurfaces"])
            }

        before = points(self.space_geometry("Upper room"))
        lower_before = points(self.space_geometry("Lower room"))
        status, result = self.command({
            "type": "translate_space", "handle": self.handles["upper_space"],
            "delta": [2, -1.5, 0.25],
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["target"], "Space:Upper room")
        # The Upper room's floor is matched to the Lower room's ceiling.
        self.assertEqual(result["value"]["matched_surfaces"], 1)
        self.assertTrue(result["can_undo"])
        # The building is rotated (north axis 37), yet the drawn geometry moves
        # by exactly the delta: both share the Building frame.
        moved = points(self.space_geometry("Upper room"))
        self.assertEqual(moved.keys(), before.keys())
        for handle, vertices in moved.items():
            for vertex, original in zip(vertices, before[handle], strict=True):
                for value, start, step in zip(vertex, original, (2, -1.5, 0.25), strict=True):
                    self.assertAlmostEqual(value, start + step)
        self.assertEqual(points(self.space_geometry("Lower room")), lower_before)
        audit = self.get(f"{self.model_url}/audit")
        self.assertTrue(any(
            entry["level"] == "warning" and entry["target"] == "Space:Upper room"
            for entry in audit
        ))

        status, result = self.request(
            "POST", f"{self.model_url}/history", json.dumps({"action": "undo"}).encode()
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(points(self.space_geometry("Upper room")), before)

    def test_translate_space_refuses_non_space_and_invalid_deltas(self):
        space = self.handles["detached"]
        for command in (
            {"type": "translate_space", "handle": self.handles["wall"], "delta": [1, 0, 0]},
            {"type": "translate_space", "handle": space, "delta": [0, 0, 0]},
            {"type": "translate_space", "handle": space, "delta": [1, 0]},
            {"type": "translate_space", "handle": space, "delta": [1, True, 0]},
            {"type": "translate_space", "handle": space, "delta": [1, 0, "2"]},
            {"type": "translate_space", "handle": space, "delta": [1001, 0, 0]},
            {"type": "translate_space", "handle": space, "delta": [1, 0, 0], "extra": 1},
        ):
            with self.subTest(command=command):
                status, result = self.command(command)
                self.assertEqual(status, 400, result)
        status, result = self.command(
            {"type": "translate_space", "handle": space, "delta": [1, 0, 0]}
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(result["value"]["matched_surfaces"], 0)

    def test_surface_inspector_explains_inherited_construction_and_area(self):
        import openstudio

        model, handles = _geometry_model()

        def named_construction(name):
            construction = openstudio.model.Construction(model)
            construction.setName(name)
            return construction

        building_set = openstudio.model.DefaultConstructionSet(model)
        building_set.setName("Building set")
        exterior = openstudio.model.DefaultSurfaceConstructions(model)
        assert exterior.setWallConstruction(named_construction("Building wall"))
        assert building_set.setDefaultExteriorSurfaceConstructions(exterior)
        assert model.getBuilding().setDefaultConstructionSet(building_set)
        story_set = openstudio.model.DefaultConstructionSet(model)
        story_set.setName("Lower story set")
        interior = openstudio.model.DefaultSurfaceConstructions(model)
        assert interior.setRoofCeilingConstruction(named_construction("Story ceiling"))
        assert story_set.setDefaultInteriorSurfaceConstructions(interior)
        story = model.getBuildingStoryByName("Lower").get()
        assert story.setDefaultConstructionSet(story_set)

        status, response = self.request("POST", "/api/models", str(model.toIdfFile()).encode())
        self.assertEqual(status, 201, response)
        model_url = f"/api/models/{response['session_id']}"

        def inherited(handle):
            result = self.get(f"{model_url}/objects/{handle}")
            return result, next(iter(result["inherited"].values()), None)

        wall, default = inherited(handles["wall"])
        self.assertEqual(default["construction"]["name"], "Building wall")
        self.assertEqual(default["source"]["level"], "building")
        self.assertEqual(default["source"]["construction_set"]["name"], "Building set")
        self.assertEqual(
            {item["label"]: float(item["value"]) for item in wall["computed"]},
            {"Gross area": 9.0, "Net area (excluding sub-surfaces)": 8.0},
        )
        _, default = inherited(handles["ceiling"])
        self.assertEqual(default["construction"]["name"], "Story ceiling")
        self.assertEqual(default["source"]["level"], "story")
        self.assertEqual(default["source"]["owner"]["handle"], handles["lower_story"])

        window, default = inherited(handles["window"])
        self.assertEqual(default, {"construction": None, "source": None})
        self.assertEqual(window["computed"], [{"label": "Area", "value": "1", "units": "m2"}])

        # A construction assigned on the matched floor wins over every default set.
        status, result = self.request("POST", f"{model_url}/commands", json.dumps({
            "type": "set_field", "handle": handles["floor"],
            "field_id": "A4",  # Construction Name
            "value": handles["slab"],
        }).encode())
        self.assertEqual(status, 200, result)
        floor = self.get(f"{model_url}/objects/{handles['floor']}")
        self.assertEqual(floor["inherited"], {})
        _, default = inherited(handles["ceiling"])
        self.assertEqual(default["construction"]["name"], "Replacement slab")
        self.assertEqual(default["source"], {
            "level": "adjacent",
            "owner": {"handle": handles["floor"], "type": "Surface", "name": "Upper room Floor"},
        })

    def test_geometry_ownership_matches_unknown_session(self):
        self.get(self.geometry_url)
        foreign = self.request("GET", self.geometry_url, principal="other@example.com")
        unknown = self.request("GET", f"/api/models/{uuid4()}/geometry")
        self.assertEqual(foreign, unknown)
        self.assertEqual(foreign[0], 400)
        self.assertEqual(self.request("GET", self.geometry_url, principal=None)[0], 401)

    def test_surface_construction_inspector_edit_preserves_geometry_and_adjacency(self):
        before = self.get(self.geometry_url)
        floor_url = f"{self.model_url}/objects/{self.handles['floor']}"
        ceiling_url = f"{self.model_url}/objects/{self.handles['ceiling']}"
        before_floor = self.get(floor_url)["reference_links"]
        before_ceiling = self.get(ceiling_url)["reference_links"]
        self.assertNotIn("A4", before_floor)  # Construction Name
        self.assertEqual(before_floor["A7"]["handle"], self.handles["ceiling"])
        self.assertEqual(before_ceiling["A7"]["handle"], self.handles["floor"])

        status, result = self.request(
            "POST", f"{self.model_url}/commands",
            json.dumps({
                "type": "set_field", "handle": self.handles["floor"],
                "field_id": "A4", "value": self.handles["slab"],
            }).encode(),
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(result["revision"], 1)
        self.assertEqual(self.get(self.geometry_url), before)
        after_floor = self.get(floor_url)["reference_links"]
        after_ceiling = self.get(ceiling_url)["reference_links"]
        self.assertEqual(after_floor["A4"]["handle"], self.handles["slab"])
        self.assertEqual(after_floor["A7"], before_floor["A7"])
        self.assertEqual(after_ceiling["A7"], before_ceiling["A7"])

    def test_oversized_geometry_returns_documented_error_not_partial_polygons(self):
        with patch("btap.ui.geometry.MAX_GEOMETRY_ITEMS", 8):
            status, response = self.request("GET", self.geometry_url)
        self.assertEqual(status, 400)
        self.assertEqual(response, {"error": "Model geometry exceeds the 8-item limit"})
        operation = self.get("/openapi.json")["paths"]["/api/models/{session_id}/geometry"]["get"]
        self.assertIn(str(status), operation["responses"])
        self.assertIn("200", operation["responses"])
