from __future__ import annotations

import json
import unittest
import uuid
from io import BytesIO
from urllib.parse import urlsplit

from btap.ui.catalog import get_object_type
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
        self.assertEqual(library["actions"]["duplicate_types"], ["Material"])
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
        self.assertEqual(actions["duplicate_types"], ["Material"])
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

    def test_material_duplicate_previews_copies_confirms_and_undoes(self):
        endpoint = f"/api/models/{self.session.id}/objects/actions"
        request = {"action": "duplicate", "handles": [self.handles["used"]]}
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        self.assertEqual(preview["revision"], 0)
        self.assertEqual(
            [{key: item[key] for key in ("type", "name")} for item in preview["created"]],
            [{"type": "Material", "name": "Used material (copy)"}],
        )
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 2)

        expected_created = [
            {"type": "Material", "name": "Used material (copy)"},
        ]
        status, first = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_created": expected_created,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(first["revision"], 1)
        self.assertTrue(first["can_undo"])
        duplicate_handle = first["created"][0]["handle"]
        source = self.sessions.read_object(self.session.id, self.handles["used"])
        duplicate = self.sessions.read_object(self.session.id, duplicate_handle)
        self.assertEqual(duplicate["type"], "Material")
        fields = get_object_type("Material")["fields"]
        name_id = next(item["id"] for item in fields if item["name"] == "Name")
        identity_ids = {
            item["id"]
            for item in fields
            if item["name"] in {"Handle", "Name"}
        }
        self.assertEqual(duplicate["values"][name_id], "Used material (copy)")
        self.assertEqual(
            {
                key: value for key, value in duplicate["values"].items()
                if key not in identity_ids
            },
            {
                key: value for key, value in source["values"].items()
                if key not in identity_ids
            },
        )
        construction = self.sessions.read_object(
            self.session.id, self.handles["construction"]
        )
        self.assertEqual(
            construction["extensible_group_links"][0]["A4"]["handle"],
            self.handles["used"],
        )

        status, second_preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        expected_second = [
            {"type": "Material", "name": "Used material (copy 2)"},
        ]
        self.assertEqual(
            [{key: item[key] for key in ("type", "name")} for item in second_preview["created"]],
            expected_second,
        )
        status, second = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": second_preview["revision"],
                "expected_created": expected_second,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 4)
        self._api(
            "POST",
            f"/api/models/{self.session.id}/history",
            {"action": "undo"},
        )
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 3)
        self._api(
            "POST",
            f"/api/models/{self.session.id}/history",
            {"action": "undo"},
        )
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Material"
        )["items"]), 2)

    def test_duplicate_refuses_unsupported_or_changed_preview(self):
        endpoint = f"/api/models/{self.session.id}/objects/actions"
        status, response = self._api(
            "POST",
            f"{endpoint}/preview",
            {"action": "duplicate", "handles": [self.handles["construction"]]},
        )
        self.assertEqual(status, 400)
        self.assertIn("only for Material", response["error"])
        status, response = self._api(
            "POST",
            f"{endpoint}/preview",
            {
                "action": "duplicate",
                "handles": [self.handles["used"], self.handles["unused"]],
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("exactly one handle", response["error"])

        request = {"action": "duplicate", "handles": [self.handles["used"]]}
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        status, response = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_created": [{"type": "Material", "name": "Wrong name"}],
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("do not match", response["error"])

        self._api(
            "POST",
            f"/api/models/{self.session.id}/commands",
            {
                "type": "set_field",
                "handle": self.handles["construction"],
                "field_id": "A2",
                "value": "Changed construction",
            },
        )
        status, response = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_created": [
                    {"type": "Material", "name": "Used material (copy)"},
                ],
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("changed after", response["error"])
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
