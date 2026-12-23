from __future__ import annotations

import json
import unittest
from io import BytesIO
from urllib.parse import quote

from btap.ui.models import ModelSessions
from btap.ui.server import create_app
from tests.support import needs_sdk


def _tree_model():
    import openstudio

    model = openstudio.model.Model()
    model.getBuilding().setName("Tree building")
    upper = openstudio.model.BuildingStory(model)
    upper.setName("Tree upper story")
    upper.setNominalZCoordinate(3.0)
    lower = openstudio.model.BuildingStory(model)
    lower.setName("Tree lower story")
    lower.setNominalZCoordinate(0.0)
    floor_print = openstudio.Point3dVector([
        openstudio.Point3d(0, 0, 0),
        openstudio.Point3d(0, 5, 0),
        openstudio.Point3d(4, 5, 0),
        openstudio.Point3d(4, 0, 0),
    ])
    zone = openstudio.model.ThermalZone(model)
    zone.setName("Tree zone")
    for name in ("Tree space 10", "Tree space 2"):
        space = openstudio.model.Space.fromFloorPrint(floor_print, 3.0, model).get()
        space.setName(name)
        space.setBuildingStory(lower)
        space.setThermalZone(zone)
    loose = openstudio.model.Space(model)
    loose.setName("Tree loose space")
    tripled = openstudio.model.ThermalZone(model)
    tripled.setName("Tree tripled zone")
    tripled.setMultiplier(3)
    loose.setThermalZone(tripled)
    wall = openstudio.model.Surface(openstudio.Point3dVector([
        openstudio.Point3d(0, 0, 3),
        openstudio.Point3d(0, 0, 0),
        openstudio.Point3d(4, 0, 0),
        openstudio.Point3d(4, 0, 3),
    ]), model)
    wall.setName("Tree wall")
    wall.setSpace(loose)
    window = openstudio.model.SubSurface(openstudio.Point3dVector([
        openstudio.Point3d(1, 0, 2),
        openstudio.Point3d(1, 0, 1),
        openstudio.Point3d(2, 0, 1),
        openstudio.Point3d(2, 0, 2),
    ]), model)
    window.setName("Tree window")
    window.setSurface(wall)
    return model


@needs_sdk
class TestBuildingTreeApi(unittest.TestCase):
    def setUp(self):
        self.sessions = ModelSessions()
        self.session = self.sessions.create(str(_tree_model()).encode("utf-8"))
        self.app = create_app(self.sessions)

    def children(self, node="root", **query):
        params = "&".join(f"{key}={value}" for key, value in query.items())
        path = f"/api/models/{self.session.id}/tree"
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": path,
            "QUERY_STRING": f"node={quote(node)}" + (f"&{params}" if params else ""),
            "CONTENT_LENGTH": "0",
            "wsgi.input": BytesIO(b""),
            "REMOTE_ADDR": "127.0.0.1",
        }
        captured = {}

        def start_response(status, headers):
            captured["status"] = status

        body = json.loads(b"".join(self.app(environ, start_response)))
        return captured["status"], body

    def test_tree_walks_building_stories_spaces_surfaces_and_sub_surfaces(self):
        status, root = self.children()
        self.assertTrue(status.startswith("200"), root)
        [building] = root["items"]
        self.assertEqual((building["type"], building["name"]), ("Building", "Tree building"))
        self.assertEqual(building["child_count"], 3)

        _, level = self.children(building["id"])
        self.assertEqual(
            [(item["name"], item.get("kind")) for item in level["items"]],
            [
                ("Tree lower story", None),
                ("Tree upper story", None),
                (None, "unassigned_spaces"),
            ],
            "stories are ordered by elevation and storyless spaces stay reachable",
        )
        lower = level["items"][0]
        self.assertEqual(lower["child_count"], 2)
        self.assertAlmostEqual(lower["floor_area_m2"], 40.0)

        _, spaces = self.children(lower["id"])
        self.assertEqual(
            [item["name"] for item in spaces["items"]],
            ["Tree space 2", "Tree space 10"],
        )
        self.assertEqual(spaces["items"][0]["thermal_zone"]["name"], "Tree zone")
        self.assertEqual(spaces["items"][0]["child_count"], 6)

        _, loose = self.children("unassigned-spaces")
        [space] = loose["items"]
        self.assertEqual(
            (space["name"], space["multiplier"], space["thermal_zone"]["name"]),
            ("Tree loose space", 3, "Tree tripled zone"),
            "a space's multiplier is its thermal zone's",
        )

        _, surfaces = self.children(space["id"])
        [wall] = surfaces["items"]
        self.assertEqual((wall["surface_type"], wall["child_count"]), ("Wall", 1))
        _, openings = self.children(wall["id"])
        [window] = openings["items"]
        self.assertEqual((window["type"], window["name"]), ("SubSurface", "Tree window"))
        self.assertEqual(window["child_count"], 0)

    def test_stories_follow_their_spaces_when_nominal_z_is_wrong(self):
        import openstudio

        model = openstudio.model.Model()
        for name, nominal, z in (("Story A", 0.0, 6.0), ("Story B", 0.0, 0.0),
                                 ("Story C", 9.0, 3.0)):
            story = openstudio.model.BuildingStory(model)
            story.setName(name)
            story.setNominalZCoordinate(nominal)
            space = openstudio.model.Space(model)
            space.setZOrigin(z)
            space.setBuildingStory(story)
        session = self.sessions.create(str(model).encode("utf-8"))
        self.session = session
        _, root = self.children()
        _, level = self.children(root["items"][0]["id"])
        self.assertEqual([item["name"] for item in level["items"]],
                         ["Story B", "Story C", "Story A"])

    def test_tree_children_are_paged(self):
        _, root = self.children()
        _, level = self.children(root["items"][0]["id"])
        lower = level["items"][0]["id"]
        _, first = self.children(lower, limit=1)
        self.assertEqual(([item["name"] for item in first["items"]], first["next_offset"]),
                         (["Tree space 2"], 1))
        _, second = self.children(lower, limit=1, offset=1)
        self.assertEqual(([item["name"] for item in second["items"]], second["next_offset"]),
                         (["Tree space 10"], None))

    def test_tree_rejects_unknown_and_leaf_nodes(self):
        _, root = self.children()
        _, level = self.children(root["items"][0]["id"])
        _, loose = self.children("unassigned-spaces")
        _, surfaces = self.children(loose["items"][0]["id"])
        _, openings = self.children(surfaces["items"][0]["id"])
        for node in (
            "{00000000-0000-0000-0000-000000000000}",
            "not-a-node",
            openings["items"][0]["id"],
        ):
            status, body = self.children(node)
            self.assertTrue(status.startswith("400"), (node, status, body))
        status, _ = self.children(level["items"][0]["id"], limit=0)
        self.assertTrue(status.startswith("400"))


if __name__ == "__main__":
    unittest.main()
