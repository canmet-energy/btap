from __future__ import annotations

import json
import unittest
import uuid
from io import BytesIO
from urllib.parse import urlsplit

from btap.ui.catalog import get_object_type
from btap.ui.models import ModelSession, ModelSessions, _rewire_contract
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
    schedule_limits = openstudio.model.ScheduleTypeLimits(model)
    schedule_limits.setName("Fraction limits")
    if not schedule_limits.setNumericType("Continuous"):
        raise AssertionError("OpenStudio rejected the fixture schedule numeric type")
    if not schedule_limits.setUnitType("Dimensionless"):
        raise AssertionError("OpenStudio rejected the fixture schedule units")
    if not schedule_limits.setLowerLimitValue(0) or not schedule_limits.setUpperLimitValue(1):
        raise AssertionError("OpenStudio rejected the fixture schedule bounds")
    schedule = openstudio.model.ScheduleConstant(model)
    schedule.setName("Occupancy schedule")
    if not schedule.setScheduleTypeLimits(schedule_limits):
        raise AssertionError("OpenStudio rejected the fixture schedule type limits")
    if not schedule.setValue(0.75):
        raise AssertionError("OpenStudio rejected the fixture schedule value")
    lights_definition = openstudio.model.LightsDefinition(model)
    lights_definition.setLightingLevel(100.0)
    lights_definition.setFractionRadiant(0.2)
    lights_definition.setFractionVisible(0.3)
    lights = openstudio.model.Lights(lights_definition)
    if not lights.setSchedule(schedule):
        raise AssertionError("OpenStudio rejected the fixture lighting schedule")

    sessions = ModelSessions()
    session = ModelSession(id=str(uuid.uuid4()), model=model)
    sessions._sessions[session.id] = session
    return sessions, session, {
        "used": str(used.handle()),
        "unused": str(unused.handle()),
        "construction": str(construction.handle()),
        "schedule": str(schedule.handle()),
        "schedule_limits": str(schedule_limits.handle()),
        "lights_definition": str(lights_definition.handle()),
        "building": str(model.getBuilding().handle()),
    }


def _construction_layer_handle(sessions, session_id: str, handle: str) -> str:
    construction = sessions.read_object(session_id, handle)
    return construction["extensible_group_links"][0]["A4"]["handle"]


def _sdk_object_signatures(model):
    signatures = {}
    for obj in model.objects():
        fields = []
        for index in range(obj.numFields()):
            value = obj.getString(index, True, True)
            fields.append(value.get() if value.is_initialized() else None)
        idd = obj.iddObject()
        fixed_fields = idd.nonextensibleFields()
        group_fields = idd.extensibleGroup()
        references = []
        for index in range(obj.numFields()):
            if index < len(fixed_fields):
                idd_field = fixed_fields[index]
            elif group_fields:
                idd_field = group_fields[
                    (index - len(fixed_fields)) % len(group_fields)
                ]
            else:
                continue
            if idd_field.properties().objectLists:
                target = obj.getTarget(index)
                if target.is_initialized():
                    references.append((index, str(target.get().handle())))
        signatures[str(obj.handle())] = (tuple(fields), tuple(references))
    return signatures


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
        self.assertEqual(
            library["actions"]["duplicate_types"],
            library["actions"]["delete_types"],
        )
        self.assertEqual(
            library["actions"]["purge_object_types"],
            ["Material", "Schedule:Constant"],
        )
        self.assertEqual(library["actions"]["consolidate_types"], ["Material"])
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
        # Copy and delete are generic; IDD-unique and owned sizing types are excluded.
        self.assertTrue({
            "Construction", "Curve:Quadratic", "Fan:ConstantVolume", "Material",
            "Schedule:Ruleset", "ScheduleTypeLimits", "Lights:Definition",
        } <= set(actions["duplicate_types"]))
        self.assertFalse({"Building", "Sizing:Zone", "Sizing:System", "Sizing:Plant"}
                         & set(actions["duplicate_types"]))
        self.assertEqual(actions["delete_types"], actions["duplicate_types"])
        # Only shareable resources are created bare; equipment and geometry are not.
        self.assertTrue({
            "Curve:Biquadratic", "Schedule:Constant", "Schedule:Ruleset",
            "Material", "Lights:Definition", "ScheduleTypeLimits",
        } <= set(actions["create_types"]))
        self.assertFalse({"Fan:ConstantVolume", "Space", "Surface", "AirLoopHVAC"}
                         & set(actions["create_types"]))
        self.assertEqual(
            actions["purge_object_types"],
            ["Material", "Schedule:Constant"],
        )
        self.assertEqual(actions["consolidate_types"], ["Material"])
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

    def test_orphan_schedule_cleanup_keeps_referenced_schedule_and_undoes(self):
        import openstudio

        unused_schedule = openstudio.model.ScheduleConstant(self.session.model)
        unused_schedule.setName("Unused schedule")
        unused_schedule_handle = str(unused_schedule.handle())
        limits_object = next(
            obj
            for obj in self.session.model.objects()
            if str(obj.handle()) == self.handles["schedule_limits"]
        )
        limits = limits_object.to_ScheduleTypeLimits()
        if not limits.is_initialized():
            raise AssertionError("OpenStudio could not access the fixture schedule limits")
        if not unused_schedule.setScheduleTypeLimits(limits.get()):
            raise AssertionError("OpenStudio rejected the unused schedule type limits")
        endpoint = f"/api/models/{self.session.id}/objects/actions"
        request = {"action": "purge", "object_types": ["Schedule:Constant"]}
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        self.assertEqual(
            preview["removed_handles"], [unused_schedule_handle]
        )
        self.assertEqual(preview["removed"][0]["name"], "Unused schedule")
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Schedule:Constant"
        )["items"]), 2)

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
        self.assertEqual(response["removed_handles"], [unused_schedule_handle])
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Schedule:Constant"
        )["items"]), 1)
        self.assertTrue(any(
            str(obj.handle()) == self.handles["schedule_limits"]
            for obj in self.session.model.objects()
        ))
        self.assertEqual(self.session.audit.entries[-1]["level"], "info")
        self.assertEqual(self.session.audit.entries[-1]["step"], "ui")
        self.assertIn("purge_objects", self.session.audit.entries[-1]["action"])

        status, undone = self._api(
            "POST",
            f"/api/models/{self.session.id}/history",
            {"action": "undo"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(undone["can_redo"])
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Schedule:Constant"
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
            {"action": "duplicate", "handles": [self.handles["building"]]},
        )
        self.assertEqual(status, 400)
        self.assertIn("unsupported for object type Building", response["error"])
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

    def test_schedule_constant_duplicate_preserves_limits_and_undoes(self):
        endpoint = f"/api/models/{self.session.id}/objects/actions"
        request = {"action": "duplicate", "handles": [self.handles["schedule"]]}
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        expected_created = [
            {"type": "Schedule:Constant", "name": "Occupancy schedule (copy)"},
        ]
        self.assertEqual(
            [{key: item[key] for key in ("type", "name")} for item in preview["created"]],
            expected_created,
        )
        self.assertEqual(
            len(self.sessions.list_objects(
                self.session.id, object_type="Schedule:Constant"
            )["items"]),
            1,
        )

        status, result = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_created": expected_created,
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(result["can_undo"])
        copied = self.sessions.read_object(
            self.session.id, result["created"][0]["handle"]
        )
        original = self.sessions.read_object(self.session.id, self.handles["schedule"])
        self.assertEqual(copied["type"], "Schedule:Constant")
        self.assertNotEqual(copied["handle"], original["handle"])
        self.assertEqual(copied["name"], "Occupancy schedule (copy)")
        self.assertEqual(copied["values"]["N1"], original["values"]["N1"])
        self.assertEqual(
            copied["reference_links"]["A3"]["handle"],
            self.handles["schedule_limits"],
        )
        self.assertEqual(
            original["reference_links"]["A3"]["handle"],
            self.handles["schedule_limits"],
        )
        self.assertEqual(
            len(self.sessions.list_objects(
                self.session.id, object_type="Schedule:Constant"
            )["items"]),
            2,
        )

        status, undone = self._api(
            "POST",
            f"/api/models/{self.session.id}/history",
            {"action": "undo"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(self.sessions.list_objects(
            self.session.id, object_type="Schedule:Constant"
        )["items"]), 1)
        self.assertTrue(undone["can_redo"])

    def test_construction_duplicate_creates_one_copy_and_shares_material_layers(self):
        endpoint = f"/api/models/{self.session.id}/objects/actions"
        request = {
            "action": "duplicate",
            "handles": [self.handles["construction"]],
        }
        original_signatures = _sdk_object_signatures(self.session.model)
        original = self.sessions.read_object(
            self.session.id, self.handles["construction"]
        )
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        self.assertEqual(preview["revision"], 0)
        self.assertEqual(
            [{key: item[key] for key in ("type", "name")} for item in preview["created"]],
            [{"type": "Construction", "name": "Target construction (copy)"}],
        )
        self.assertEqual(_sdk_object_signatures(self.session.model), original_signatures)

        expected_created = [
            {"type": "Construction", "name": "Target construction (copy)"},
        ]
        status, result = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_created": expected_created,
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(result["can_undo"])
        copied_handle = result["created"][0]["handle"]
        copied = self.sessions.read_object(self.session.id, copied_handle)
        self.assertEqual(copied["type"], "Construction")
        self.assertEqual(copied["name"], "Target construction (copy)")
        self.assertEqual(
            copied["extensible_group_links"],
            original["extensible_group_links"],
        )
        self.assertEqual(
            copied["extensible_group_links"][0]["A4"]["handle"],
            self.handles["used"],
        )
        self.assertEqual(
            copied["extensible_groups"],
            original["extensible_groups"],
        )
        self.assertEqual(
            copied["reference_links"],
            original["reference_links"],
        )

        updated_signatures = _sdk_object_signatures(self.session.model)
        self.assertEqual(
            set(updated_signatures) - set(original_signatures),
            {copied_handle},
        )
        for handle, signature in original_signatures.items():
            self.assertEqual(updated_signatures[handle], signature)

        status, undone = self._api(
            "POST",
            f"/api/models/{self.session.id}/history",
            {"action": "undo"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(_sdk_object_signatures(self.session.model), original_signatures)
        self.assertTrue(undone["can_redo"])

    def test_consolidate_equivalent_materials_rewires_with_confirmation_and_undo(self):
        import openstudio

        duplicate = openstudio.model.StandardOpaqueMaterial(self.session.model)
        duplicate.setName("Equivalent material")
        duplicate.setThickness(0.1)
        consumers = []
        for name in ("Duplicate consumer A", "Duplicate consumer B"):
            construction = openstudio.model.Construction(self.session.model)
            construction.setName(name)
            if not construction.setLayers([duplicate]):
                raise AssertionError("OpenStudio rejected the duplicate material layer")
            consumers.append({
                "handle": str(construction.handle()),
                "object": construction,
            })

        endpoint = f"/api/models/{self.session.id}/objects/actions"
        request = {
            "action": "consolidate",
            "source_handle": str(duplicate.handle()),
            "target_handle": self.handles["used"],
        }
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200)
        self.assertEqual(preview["revision"], 0)
        self.assertEqual(preview["removed_handles"], [request["source_handle"]])
        self.assertEqual(preview["target"]["handle"], request["target_handle"])
        expected_rewired = [
            {
                "handle": consumer["handle"],
                "type": "Construction",
                "field_indices": [
                    len(consumer["object"].iddObject().nonextensibleFields())
                ],
            }
            for consumer in consumers
        ]
        self.assertEqual(_rewire_contract(preview["rewired"]), sorted(
            expected_rewired, key=lambda item: item["handle"]
        ))
        self.assertEqual(
            sorted((item["name"], item["layers"]) for item in preview["rewired"]),
            [("Duplicate consumer A", [1]), ("Duplicate consumer B", [1])],
        )
        self.assertEqual(
            [
                _construction_layer_handle(
                    self.sessions, self.session.id, consumer["handle"]
                )
                for consumer in consumers
            ],
            [request["source_handle"], request["source_handle"]],
        )

        mismatch = [dict(expected_rewired[0], field_indices=[999])]
        status, response = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_removed_handles": preview["removed_handles"],
                "expected_rewired": mismatch,
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("rewiring does not match", response["error"])
        self.assertTrue(any(
            item["handle"] == request["source_handle"]
            for item in self.sessions.list_objects(
                self.session.id, object_type="Material"
            )["items"]
        ))

        status, _ = self._api(
            "POST",
            f"/api/models/{self.session.id}/commands",
            {
                "type": "set_field",
                "handle": consumers[0]["handle"],
                "field_id": "A2",
                "value": "Renamed consumer",
            },
        )
        self.assertEqual(status, 200)
        status, response = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": preview["revision"],
                "expected_removed_handles": preview["removed_handles"],
                "expected_rewired": _rewire_contract(preview["rewired"]),
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("changed after", response["error"])

        status, fresh_preview = self._api(
            "POST", f"{endpoint}/preview", request
        )
        self.assertEqual(status, 200)
        status, result = self._api(
            "POST",
            endpoint,
            {
                **request,
                "expected_revision": fresh_preview["revision"],
                "expected_removed_handles": fresh_preview["removed_handles"],
                "expected_rewired": _rewire_contract(fresh_preview["rewired"]),
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["removed_handles"], [request["source_handle"]])
        self.assertEqual(result["target"]["handle"], request["target_handle"])
        self.assertEqual(result["rewired"], fresh_preview["rewired"])
        self.assertEqual(result["revision"], 2)
        self.assertTrue(result["can_undo"])
        self.assertEqual(
            [
                _construction_layer_handle(
                    self.sessions, self.session.id, consumer["handle"]
                )
                for consumer in consumers
            ],
            [request["target_handle"], request["target_handle"]],
        )
        audit_entry = self.session.audit.entries[-1]
        self.assertEqual(audit_entry["level"], "info")
        self.assertEqual(audit_entry["step"], "ui")
        self.assertIn("consolidate_objects", audit_entry["action"])
        self.assertEqual(
            audit_entry["inputs"]["expected_removed_handles"],
            [request["source_handle"]],
        )

        status, undone = self._api(
            "POST",
            f"/api/models/{self.session.id}/history",
            {"action": "undo"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(undone["can_redo"])
        self.assertEqual(
            [
                _construction_layer_handle(
                    self.sessions, self.session.id, consumer["handle"]
                )
                for consumer in consumers
            ],
            [request["source_handle"], request["source_handle"]],
        )
        self.assertTrue(any(
            item["handle"] == request["source_handle"]
            for item in self.sessions.list_objects(
                self.session.id, object_type="Material"
            )["items"]
        ))

    def test_consolidation_refuses_unequal_materials_and_non_material_types(self):
        endpoint = f"/api/models/{self.session.id}/objects/actions/preview"
        status, response = self._api(
            "POST",
            endpoint,
            {
                "action": "consolidate",
                "source_handle": self.handles["unused"],
                "target_handle": self.handles["used"],
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("not equivalent", response["error"])

        status, response = self._api(
            "POST",
            endpoint,
            {
                "action": "consolidate",
                "source_handle": self.handles["schedule"],
                "target_handle": self.handles["schedule_limits"],
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("only between Material objects", response["error"])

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

    def _confirm(self, request):
        endpoint = f"/api/models/{self.session.id}/objects/actions"
        status, preview = self._api("POST", f"{endpoint}/preview", request)
        self.assertEqual(status, 200, preview)
        expected = (
            {"expected_created": [
                {"type": item["type"], "name": item["name"]} for item in preview["created"]
            ]}
            if request["action"] == "duplicate"
            else {"expected_removed_handles": preview["removed_handles"]}
        )
        status, result = self._api(
            "POST", endpoint,
            {**request, "expected_revision": preview["revision"], **expected},
        )
        self.assertEqual(status, 200, result)
        return preview, result

    def test_ruleset_copy_includes_owned_parts_and_delete_removes_them(self):
        import openstudio

        model = self.session.model
        ruleset = openstudio.model.ScheduleRuleset(model)
        ruleset.setName("Office occupancy")
        rule = openstudio.model.ScheduleRule(ruleset)
        rule.setApplyMonday(True)
        lights = model.getLightss()[0]
        if not lights.setSchedule(ruleset):
            raise AssertionError("OpenStudio rejected the fixture ruleset")
        before = _sdk_object_signatures(model)

        preview, result = self._confirm(
            {"action": "duplicate", "handles": [str(ruleset.handle())]}
        )
        created = preview["created"]
        self.assertEqual(created[0]["type"], "Schedule:Ruleset")
        self.assertEqual(created[0]["name"], "Office occupancy (copy)")
        self.assertIn("Schedule:Rule", {item["type"] for item in created})
        self.assertIn("Schedule:Day", {item["type"] for item in created})
        self.assertEqual(preview["detached_fields"], [])
        after = _sdk_object_signatures(model)
        self.assertEqual({h: after[h] for h in before}, before)
        self.assertEqual(len(after) - len(before), len(created))

        copy_handle = result["created"][0]["handle"]
        preview, _ = self._confirm({"action": "delete", "handles": [copy_handle]})
        self.assertEqual(len(preview["removed_handles"]), len(created))
        self.assertEqual(_sdk_object_signatures(model), before)

        endpoint = f"/api/models/{self.session.id}/objects/actions/preview"
        status, response = self._api(
            "POST", endpoint, {"action": "delete", "handles": [str(ruleset.handle())]}
        )
        self.assertEqual(status, 400)
        self.assertIn("in use", response["error"])
        self.assertIn("Lights", response["error"])

    def test_definition_and_limits_copy_then_delete_and_undo(self):
        for key in ("lights_definition", "schedule_limits"):
            with self.subTest(key=key):
                before = _sdk_object_signatures(self.session.model)
                _, result = self._confirm(
                    {"action": "duplicate", "handles": [self.handles[key]]}
                )
                self.assertEqual(len(result["created"]), 1)
                self._confirm(
                    {"action": "delete", "handles": [result["created"][0]["handle"]]}
                )
                self.assertEqual(_sdk_object_signatures(self.session.model), before)
                history = f"/api/models/{self.session.id}/history"
                status, _ = self._api("POST", history, {"action": "undo"})
                self.assertEqual(status, 200)
                self.assertEqual(
                    len(_sdk_object_signatures(self.session.model)), len(before) + 1
                )
                self._api("POST", history, {"action": "undo"})
                self.assertEqual(_sdk_object_signatures(self.session.model), before)

    def test_connected_fan_copy_is_detached_and_leaves_the_loop_unchanged(self):
        import openstudio

        model = self.session.model
        loop = openstudio.model.AirLoopHVAC(model)
        fan = openstudio.model.FanConstantVolume(model)
        fan.setName("Supply fan")
        if not fan.addToNode(loop.supplyOutletNode()):
            raise AssertionError("OpenStudio rejected the fixture fan connection")
        before = _sdk_object_signatures(model)
        preview, result = self._confirm(
            {"action": "duplicate", "handles": [str(fan.handle())]}
        )
        self.assertEqual(
            [item["type"] for item in result["created"]], ["Fan:ConstantVolume"]
        )
        self.assertEqual(
            preview["detached_fields"], ["Air Inlet Node Name", "Air Outlet Node Name"]
        )
        after = _sdk_object_signatures(model)
        self.assertEqual({h: after[h] for h in before}, before)


if __name__ == "__main__":
    unittest.main()
