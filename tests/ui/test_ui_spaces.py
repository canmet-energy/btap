from __future__ import annotations

import json
import os
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from btap.ui.models import ModelSessions
from btap.ui.server import create_app
from tests.support import needs_sdk


def _request(app, method, path, body=b"", headers=None):
    target = urlsplit(path)
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": target.path,
        "QUERY_STRING": target.query,
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": "application/json",
        "wsgi.input": BytesIO(body),
        "REMOTE_ADDR": "127.0.0.1",
    }
    if headers:
        environ.update(headers)
    captured = {}

    def start_response(status, response_headers):
        captured["status"] = status
        captured["headers"] = dict(response_headers)

    response = b"".join(app(environ, start_response))
    return captured, response


def _space_workspace_model():
    import openstudio

    model = openstudio.model.Model()
    first_type = openstudio.model.SpaceType(model)
    first_type.setName("Workspace office")
    second_type = openstudio.model.SpaceType(model)
    second_type.setName("Workspace classroom")

    type_construction = openstudio.model.DefaultConstructionSet(model)
    type_construction.setName("Office construction defaults")
    first_type.setDefaultConstructionSet(type_construction)
    type_schedule = openstudio.model.DefaultScheduleSet(model)
    type_schedule.setName("Office schedule defaults")
    first_type.setDefaultScheduleSet(type_schedule)
    space_construction = openstudio.model.DefaultConstructionSet(model)
    space_construction.setName("Space construction override")

    space = openstudio.model.Space(model)
    space.setName("Workspace north")
    space.setSpaceType(first_type)
    space.setDefaultConstructionSet(space_construction)
    zone = openstudio.model.ThermalZone(model)
    zone.setName("Workspace zone")
    space.setThermalZone(zone)

    inherited_lights_definition = openstudio.model.LightsDefinition(model)
    inherited_lights_definition.setName("Office lighting definition")
    inherited_lights_definition.setLightingLevel(100.0)
    inherited_lights = openstudio.model.Lights(inherited_lights_definition)
    inherited_lights.setName("SpaceType lighting")
    inherited_lights.setSpaceType(first_type)
    direct_lights_definition = openstudio.model.LightsDefinition(model)
    direct_lights_definition.setName("Space lighting definition")
    direct_lights_definition.setLightingLevel(50.0)
    direct_lights = openstudio.model.Lights(direct_lights_definition)
    direct_lights.setName("Space lighting")
    direct_lights.setSpace(space)

    wall_points = openstudio.Point3dVector([
        openstudio.Point3d(0, 0, 0),
        openstudio.Point3d(0, 0, 3),
        openstudio.Point3d(4, 0, 3),
        openstudio.Point3d(4, 0, 0),
    ])
    wall = openstudio.model.Surface(wall_points, model)
    wall.setName("Workspace wall")
    wall.setSurfaceType("Wall")
    wall.setSpace(space)
    window_points = openstudio.Point3dVector([
        openstudio.Point3d(1, 0, 1),
        openstudio.Point3d(1, 0, 2),
        openstudio.Point3d(2, 0, 2),
        openstudio.Point3d(2, 0, 1),
    ])
    window = openstudio.model.SubSurface(window_points, model)
    window.setName("Workspace window")
    window.setSurface(wall)

    return model, {
        "space": str(space.handle()),
        "space_type": str(first_type.handle()),
        "replacement_space_type": str(second_type.handle()),
        "zone": str(zone.handle()),
        "space_construction": str(space_construction.handle()),
        "type_construction": str(type_construction.handle()),
        "type_schedule": str(type_schedule.handle()),
        "direct_lights": str(direct_lights.handle()),
        "inherited_lights": str(inherited_lights.handle()),
        "wall": str(wall.handle()),
        "window": str(window.handle()),
    }


@needs_sdk
class TestSpaceWorkspaceApi(unittest.TestCase):
    def setUp(self):
        import openstudio

        model, self.handles = _space_workspace_model()
        self.osm_path = Path(__file__).with_name(".space-workspace-api.osm")
        self.osm_path.unlink(missing_ok=True)
        self.addCleanup(self.osm_path.unlink, missing_ok=True)
        self.assertTrue(model.save(openstudio.path(str(self.osm_path)), True))
        self.sessions = ModelSessions()
        self.session = self.sessions.create(self.osm_path.read_bytes())
        self.app = create_app(self.sessions)

    def request(self, method, path, value=None, headers=None):
        body = b"" if value is None else json.dumps(value).encode("utf-8")
        return _request(self.app, method, path, body, headers)

    def test_selected_space_exposes_defaults_loads_and_nested_surfaces(self):
        status, body = self.request(
            "GET",
            f"/api/models/{self.session.id}/spaces/{self.handles['space']}",
        )
        self.assertTrue(status["status"].startswith("200"), body)
        payload = json.loads(body)
        self.assertEqual(payload["handle"], self.handles["space"])
        self.assertEqual(payload["name"], "Workspace north")
        self.assertEqual(payload["space_type"]["name"], "Workspace office")
        self.assertEqual(payload["thermal_zone"]["name"], "Workspace zone")
        self.assertEqual(
            payload["defaults"]["explicit"]["construction_set"]["handle"],
            self.handles["space_construction"],
        )
        inherited_construction = {
            item["source"]: item["assignment"]
            for item in payload["defaults"]["inherited"]["construction_set"]
        }
        self.assertEqual(
            inherited_construction["space_type"]["handle"],
            self.handles["type_construction"],
        )
        self.assertEqual(
            payload["defaults"]["effective"]["construction_set"]["source"], "space"
        )
        self.assertEqual(
            payload["defaults"]["effective"]["schedule_set"]["source"], "space_type"
        )
        self.assertEqual(
            payload["defaults"]["effective"]["schedule_set"]["assignment"]["handle"],
            self.handles["type_schedule"],
        )

        loads = {item["handle"]: item for item in payload["loads"]}
        self.assertEqual(
            loads[self.handles["direct_lights"]]["assigned_to"]["type"], "Space"
        )
        self.assertEqual(
            loads[self.handles["inherited_lights"]]["assigned_to"]["type"],
            "SpaceType",
        )
        surfaces = {item["handle"]: item for item in payload["surfaces"]}
        self.assertEqual(set(surfaces), {self.handles["wall"]})
        subsurfaces = {
            item["handle"]: item for item in surfaces[self.handles["wall"]]["subsurfaces"]
        }
        self.assertEqual(
            set(subsurfaces),
            {self.handles["window"]},
        )

    def test_space_type_reassignment_is_validated_audited_and_undoable(self):
        path = f"/api/models/{self.session.id}/spaces/{self.handles['space']}"
        status, body = self.request(
            "POST",
            f"{path}/space-type",
            {"space_type_handle": self.handles["replacement_space_type"]},
        )
        self.assertTrue(status["status"].startswith("200"), body)
        updated = json.loads(body)
        self.assertEqual(updated["space_type"]["handle"], self.handles["replacement_space_type"])
        self.assertEqual(updated["revision"], 1)
        self.assertTrue(updated["can_undo"])
        self.assertEqual(
            self.sessions.audit_entries(self.session.id)[-1]["action"],
            "set_space_type applied",
        )

        status, body = self.request(
            "POST", f"/api/models/{self.session.id}/history", {"action": "undo"}
        )
        self.assertTrue(status["status"].startswith("200"), body)
        status, body = self.request("GET", path)
        self.assertEqual(json.loads(body)["space_type"]["handle"], self.handles["space_type"])

        status, body = self.request(
            "POST", f"/api/models/{self.session.id}/history", {"action": "redo"}
        )
        self.assertTrue(status["status"].startswith("200"), body)
        status, body = self.request("GET", path)
        self.assertEqual(
            json.loads(body)["space_type"]["handle"],
            self.handles["replacement_space_type"],
        )
        status, body = self.request(
            "POST",
            f"{path}/space-type",
            {"space_type_handle": None},
        )
        self.assertTrue(status["status"].startswith("200"), body)
        self.assertIsNone(json.loads(body)["space_type"])

    def test_reassignment_rejects_non_space_types_without_committing(self):
        before_revision = self.session.revision
        before_audit = len(self.session.audit.entries)
        status, body = self.request(
            "POST",
            f"/api/models/{self.session.id}/spaces/{self.handles['space']}/space-type",
            {"space_type_handle": self.handles["zone"]},
        )
        self.assertTrue(status["status"].startswith("400"), body)
        self.assertEqual(self.session.revision, before_revision)
        self.assertEqual(len(self.session.audit.entries), before_audit)

    def test_space_routes_enforce_session_ownership(self):
        owned_session = self.sessions.create(
            self.osm_path.read_bytes(), owner="owner@example.test"
        )
        headers = {
            "HTTP_X_BTAP_PROXY_TOKEN": "p" * 32,
            "HTTP_X_USER": "owner@example.test",
        }
        with patch.dict(os.environ, {
            "BTAP_UI_AUTH_MODE": "proxy",
            "BTAP_UI_API_TOKEN": "p" * 32,
            "BTAP_UI_IDENTITY_HEADER": "X-User",
        }):
            owned, _ = self.request(
                "GET",
                f"/api/models/{owned_session.id}/spaces/{self.handles['space']}",
                headers=headers,
            )
            foreign, foreign_body = self.request(
                "GET",
                f"/api/models/{owned_session.id}/spaces/{self.handles['space']}",
                headers={**headers, "HTTP_X_USER": "other@example.test"},
            )
            unknown, unknown_body = self.request(
                "GET",
                f"/api/models/00000000-0000-0000-0000-000000000000/spaces/{self.handles['space']}",
                headers=headers,
            )
        self.assertTrue(owned["status"].startswith("200"))
        self.assertTrue(foreign["status"].startswith("400"))
        self.assertEqual(foreign_body, unknown_body)


if __name__ == "__main__":
    unittest.main()
