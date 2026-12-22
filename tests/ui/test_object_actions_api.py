from __future__ import annotations

import json
import unittest
import uuid
from io import BytesIO
from urllib.parse import urlsplit

from btap.ui.models import ModelSession, ModelSessions
from btap.ui.server import create_app
from tests.support import needs_sdk


def _request(app, method: str, path: str, payload: dict | None = None):
    target = urlsplit(path)
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": target.path,
        "QUERY_STRING": target.query,
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": "application/json",
        "wsgi.input": BytesIO(body),
        "REMOTE_ADDR": "127.0.0.1",
    }
    response = {}

    def start_response(status, headers):
        response["status"] = int(status.split()[0])

    content = b"".join(app(environ, start_response))
    return response["status"], json.loads(content) if content else None


def _model_session():
    import openstudio

    model = openstudio.model.Model()
    used = openstudio.model.StandardOpaqueMaterial(model)
    used.setName("Used material")
    used.setThickness(0.1)
    unused = openstudio.model.StandardOpaqueMaterial(model)
    unused.setName("Unused material")
    unused.setThickness(0.2)
    construction = openstudio.model.Construction(model)
    construction.setName("Target construction")
    if not construction.setLayers([used]):
        raise AssertionError("OpenStudio rejected the fixture Construction layer")

    sessions = ModelSessions()
    session = ModelSession(id=str(uuid.uuid4()), model=model)
    sessions._sessions[session.id] = session
    return sessions, session, {
        "used": str(used.handle()),
        "unused": str(unused.handle()),
        "construction": str(construction.handle()),
    }


@needs_sdk
class TestSafeObjectActionsAPI(unittest.TestCase):
    def setUp(self):
        self.sessions, self.session, self.handles = _model_session()
        self.app = create_app(self.sessions)

    def _api(self, method: str, path: str, payload: dict | None = None):
        status, response = _request(self.app, method, path, payload)
        return status, response

    def test_library_catalog_and_typed_insertion_preview_confirm_and_undo(self):
        status, library = self._api("GET", "/api/ui/library")
        self.assertEqual(status, 200)
        self.assertEqual(library["schema_version"], 1)
        self.assertEqual(library["actions"]["purge_object_types"], ["Material"])
        entry = library["items"][0]
        self.assertEqual(entry["type"], "Material")
        self.assertEqual(entry["targets"], [
            {"type": "Construction", "action": "append_layer"}
        ])

        status, objects = self._api(
            "GET",
            f"/api/models/{self.session.id}/objects?type=Construction",
        )
        self.assertEqual(status, 200)
        self.assertEqual(objects["items"][0]["handle"], self.handles["construction"])
        self.assertEqual(objects["items"][0]["type"], "Construction")

        path = f"/api/models/{self.session.id}/library/insert"
        request = {
            "entry_id": entry["id"],
            "target_handle": self.handles["construction"],
        }
        status, preview = self._api("POST", f"{path}/preview", request)
        self.assertEqual(status, 200)
        self.assertEqual(preview["revision"], 0)
        self.assertEqual(preview["target"]["handle"], self.handles["construction"])
        self.assertEqual(preview["insertion"]["type"], "Material")
        self.assertNotIn("handle", preview["insertion"])
        self.assertEqual(len(preview["effects"]["created"]), 1)
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 2)

        status, inserted = self._api(
            "POST",
            path,
            {**request, "expected_revision": preview["revision"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(inserted["revision"], 1)
        self.assertTrue(inserted["can_undo"])
        self.assertEqual(inserted["insertion"]["type"], "Material")
        self.assertIn("handle", inserted["insertion"])
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 3)

        construction = self.sessions.read_object(
            self.session.id, self.handles["construction"]
        )
        self.assertEqual(len(construction["extensible_group_links"]), 2)
        self.assertIn(
            inserted["insertion"]["handle"],
            [
                links["A4"]["handle"]
                for links in construction["extensible_group_links"]
            ],
        )
        status, undone = self._api(
            "POST",
            f"/api/models/{self.session.id}/history",
            {"action": "undo"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(undone["revision"], 2)
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 2)
        self.assertEqual(len(self.sessions.read_object(
            self.session.id, self.handles["construction"]
        )["extensible_group_links"]), 1)

    def test_insertion_refuses_incompatible_targets_and_stale_confirmation(self):
        path = f"/api/models/{self.session.id}/library/insert"
        request = {
            "entry_id": "ui.generic-mineral-wool.v1",
            "target_handle": self.handles["used"],
        }
        status, response = self._api("POST", f"{path}/preview", request)
        self.assertEqual(status, 400)
        self.assertIn("Construction", response["error"])

        request["target_handle"] = self.handles["construction"]
        status, preview = self._api("POST", f"{path}/preview", request)
        self.assertEqual(status, 200)
        status, _ = self._api(
            "POST",
            f"/api/models/{self.session.id}/commands",
            {
                "type": "set_field",
                "handle": self.handles["construction"],
                "field_id": "A2",
                "value": "Renamed construction",
            },
        )
        self.assertEqual(status, 200)
        status, response = self._api(
            "POST",
            path,
            {**request, "expected_revision": preview["revision"]},
        )
        self.assertEqual(status, 400)
        self.assertIn("changed after", response["error"])
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 2)

    def test_purge_preview_removes_only_unused_material_and_undo_restores(self):
        status, actions = self._api("GET", "/api/ui/object-actions")
        self.assertEqual(status, 200)
        self.assertEqual(actions["purge_object_types"], ["Material"])
        endpoint = f"/api/models/{self.session.id}/objects/actions"
        request = {"action": "purge", "object_types": ["Material"]}
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        self.assertEqual(preview["revision"], 0)
        self.assertEqual(preview["removed_handles"], [self.handles["unused"]])
        self.assertEqual(preview["removed"][0]["name"], "Unused material")

        status, response = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_removed_handles": preview["removed_handles"],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(response["removed_handles"], [self.handles["unused"]])
        self.assertTrue(response["can_undo"])
        materials = self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]
        self.assertEqual([item["handle"] for item in materials], [self.handles["used"]])

        status, _ = self._api(
            "POST",
            f"/api/models/{self.session.id}/history",
            {"action": "undo"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 2)

    def test_used_delete_incompatible_purge_and_mismatched_confirm_are_refused(self):
        endpoint = f"/api/models/{self.session.id}/objects/actions"
        status, response = self._api(
            "POST",
            f"/api/models/{self.session.id}/commands",
            {"type": "remove_object", "handle": self.handles["unused"]},
        )
        self.assertEqual(status, 400)
        self.assertIn("Unsupported command", response["error"])
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 2)

        status, response = self._api(
            "POST",
            f"{endpoint}/preview",
            {"action": "delete", "handles": [self.handles["used"]]},
        )
        self.assertEqual(status, 400)
        self.assertIn("in use", response["error"])

        status, response = self._api(
            "POST",
            f"{endpoint}/preview",
            {"action": "purge", "object_types": ["Construction"]},
        )
        self.assertEqual(status, 400)
        self.assertIn("unsupported", response["error"])

        request = {"action": "purge", "object_types": ["Material"]}
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        status, response = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_removed_handles": [self.handles["used"]],
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("do not match", response["error"])
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 2)


if __name__ == "__main__":
    unittest.main()
