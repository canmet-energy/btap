"""Validation for the deliberately small, declarative UI-spec language."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from btap.ui.catalog import UI_LOCALES, get_catalog
from btap.ui.relationships import get_relationship, get_relationship_catalog


class UISpecError(ValueError):
    """A UI spec contains unsupported or invalid instructions."""


def validate_ui_spec(spec: Any, catalog: dict | None = None) -> dict:
    """Validate a UI spec against the installed object catalog.

    The spec selects existing catalog fields. It cannot provide HTML, scripts,
    arbitrary widget names, API URLs, or model mutation instructions.
    """
    if not isinstance(spec, dict):
        raise UISpecError("UI spec must be a JSON object")
    version = spec.get("version")
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version not in {1, 2}
    ):
        raise UISpecError("UI spec version must be 1 or 2")
    allowed_keys = {"version", "title", "description", "sections"}
    if version == 2:
        allowed_keys.add("locale")
    _keys(spec, allowed_keys, "spec")
    if version == 2:
        if "locale" not in spec:
            raise UISpecError("spec is missing required key: locale")
        if spec["locale"] not in UI_LOCALES:
            raise UISpecError("spec.locale must be 'en' or 'fr'")
    _text(spec.get("title"), "spec.title", max_length=120, required=True)
    _text(spec.get("description", ""), "spec.description", max_length=500)
    sections = spec.get("sections")
    if not isinstance(sections, list) or not 1 <= len(sections) <= 12:
        raise UISpecError("spec.sections must contain between 1 and 12 sections")

    objects = (catalog or get_catalog()).get("objects", {})
    for section_index, section in enumerate(sections):
        path = f"spec.sections[{section_index}]"
        if not isinstance(section, dict):
            raise UISpecError(f"{path} must be an object")
        _keys(section, {"title", "object_type", "fields", "relationships"}, path)
        _text(section.get("title"), f"{path}.title", max_length=120, required=True)
        object_type = section.get("object_type")
        if not isinstance(object_type, str) or object_type not in objects:
            raise UISpecError(f"{path}.object_type is not in the catalog")
        relationship_ids = section.get("relationships", [])
        if not isinstance(relationship_ids, list) or len(relationship_ids) > 5:
            raise UISpecError(f"{path}.relationships must contain at most 5 relationship IDs")
        if any(not isinstance(relationship_id, str) for relationship_id in relationship_ids):
            raise UISpecError(f"{path}.relationships must contain string IDs")
        if len(set(relationship_ids)) != len(relationship_ids):
            raise UISpecError(f"{path}.relationships contains duplicates")
        known_relationships = {
            relationship["id"]
            for relationship in get_relationship_catalog()["relationships"]
        }
        for relationship_id in relationship_ids:
            if relationship_id not in known_relationships:
                raise UISpecError(f"{path}.relationships contains an unknown relationship ID")
            relationship = get_relationship(relationship_id)
            if relationship["owner_type"] != object_type:
                raise UISpecError(
                    f"{path}.relationships contains a relationship for another object type"
                )
        fields = section.get("fields")
        if (
            not isinstance(fields, list)
            or len(fields) > 60
            or (not fields and not relationship_ids)
        ):
            raise UISpecError(
                f"{path} must contain 1 to 60 field IDs or at least one relationship ID"
            )
        known_fields = {
            field["id"]
            for field in objects[object_type]["fields"]
            if field.get("editable", True)
        }
        if any(not isinstance(field_id, str) for field_id in fields):
            raise UISpecError(f"{path}.fields must contain string field IDs")
        if len(set(fields)) != len(fields):
            raise UISpecError(f"{path}.fields contains duplicates")
        for field_id in fields:
            if field_id not in known_fields:
                raise UISpecError(f"{path}.fields contains an unknown field ID")
    return spec


def migrate_ui_spec(spec: Any, *, locale: str | None = None) -> dict:
    """Upgrade a validated version-1 UI spec to the current version 2."""
    if locale is not None and (not isinstance(locale, str) or locale not in UI_LOCALES):
        raise UISpecError("locale must be 'en' or 'fr'")
    if not isinstance(spec, dict):
        raise UISpecError("UI spec must be a JSON object")
    version = spec.get("version")
    if version == 1 and not isinstance(version, bool):
        validate_ui_spec(spec)
        migrated = deepcopy(spec)
        migrated["version"] = 2
        migrated["locale"] = locale or "en"
    elif version == 2 and not isinstance(version, bool):
        migrated = deepcopy(validate_ui_spec(spec))
        if locale is not None:
            migrated["locale"] = locale
    else:
        raise UISpecError("Only UI spec versions 1 and 2 can be migrated")
    return validate_ui_spec(migrated)


def apply_ui_spec_patch(spec: Any, patch: Any, expected_revision: int) -> dict:
    """Apply a bounded declarative patch, then validate the resulting full spec."""
    current = deepcopy(validate_ui_spec(spec))
    if not isinstance(patch, dict):
        raise UISpecError("UI spec patch must be a JSON object")
    _patch_keys(
        patch,
        {"version", "base_revision", "operations"},
        "patch",
    )
    if isinstance(patch["version"], bool) or patch["version"] != 1:
        raise UISpecError("UI spec patch version must be 1")
    revision = patch["base_revision"]
    if (
        isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 0
        or revision != expected_revision
    ):
        raise UISpecError("UI spec patch is stale; compose against the current revision")
    operations = patch["operations"]
    if not isinstance(operations, list) or not 1 <= len(operations) <= 30:
        raise UISpecError("patch.operations must contain between 1 and 30 operations")

    for index, operation in enumerate(operations):
        path = f"patch.operations[{index}]"
        if not isinstance(operation, dict) or not isinstance(operation.get("op"), str):
            raise UISpecError(f"{path} must be an operation object")
        kind = operation["op"]
        if kind == "add_section":
            _patch_keys(operation, {"op", "section"}, path)
            if not isinstance(operation["section"], dict):
                raise UISpecError(f"{path}.section must be an object")
            current["sections"].append(deepcopy(operation["section"]))
        elif kind == "remove_section":
            _patch_keys(operation, {"op", "section_index"}, path)
            section_index = _section_index(operation["section_index"], path, current)
            current["sections"].pop(section_index)
        elif kind in {"add_fields", "remove_fields"}:
            _patch_keys(operation, {"op", "section_index", "field_ids"}, path)
            section_index = _section_index(operation["section_index"], path, current)
            field_ids = _string_list(operation["field_ids"], f"{path}.field_ids")
            fields = current["sections"][section_index]["fields"]
            if kind == "add_fields":
                fields.extend(field_ids)
            else:
                missing = set(field_ids) - set(fields)
                if missing:
                    raise UISpecError(
                        f"{path} cannot remove fields not in the section: "
                        + ", ".join(sorted(missing))
                    )
                current["sections"][section_index]["fields"] = [
                    field for field in fields if field not in set(field_ids)
                ]
        elif kind in {"add_relationships", "remove_relationships"}:
            _patch_keys(operation, {"op", "section_index", "relationship_ids"}, path)
            section_index = _section_index(operation["section_index"], path, current)
            relationship_ids = _string_list(
                operation["relationship_ids"], f"{path}.relationship_ids"
            )
            relationships = current["sections"][section_index].setdefault(
                "relationships", []
            )
            if kind == "add_relationships":
                relationships.extend(relationship_ids)
            else:
                missing = set(relationship_ids) - set(relationships)
                if missing:
                    raise UISpecError(
                        f"{path} cannot remove relationships not in the section: "
                        + ", ".join(sorted(missing))
                    )
                current["sections"][section_index]["relationships"] = [
                    relationship
                    for relationship in relationships
                    if relationship not in set(relationship_ids)
                ]
        elif kind == "set_title":
            _patch_keys(operation, {"op", "title"}, path)
            current["title"] = operation["title"]
        elif kind == "set_description":
            _patch_keys(operation, {"op", "description"}, path)
            current["description"] = operation["description"]
        else:
            raise UISpecError(f"{path}.op is unsupported")
    return validate_ui_spec(current)


def _patch_keys(value: dict, allowed: set[str], path: str) -> None:
    unknown = set(value) - allowed
    missing = allowed - value.keys()
    if unknown:
        raise UISpecError(f"{path} contains unsupported keys: {', '.join(sorted(unknown))}")
    if missing:
        raise UISpecError(f"{path} is missing required keys: {', '.join(sorted(missing))}")


def _section_index(value: Any, path: str, spec: dict) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value < len(spec["sections"])
    ):
        raise UISpecError(f"{path}.section_index is outside the current sections")
    return value


def _string_list(value: Any, path: str) -> list[str]:
    if (
        not isinstance(value, list)
        or not value
        or any(not isinstance(item, str) or not item for item in value)
    ):
        raise UISpecError(f"{path} must be a non-empty list of strings")
    return value


def _keys(value: dict, allowed: set[str], path: str) -> None:
    unknown = set(value) - allowed
    missing = allowed.intersection({"version", "title", "sections", "object_type", "fields"}) - value.keys()
    if unknown:
        raise UISpecError(f"{path} contains unsupported keys: {', '.join(sorted(unknown))}")
    if missing:
        raise UISpecError(f"{path} is missing required keys: {', '.join(sorted(missing))}")


def _text(value: Any, path: str, *, max_length: int, required: bool = False) -> None:
    if not isinstance(value, str) or len(value) > max_length or (required and not value.strip()):
        raise UISpecError(f"{path} must be text of at most {max_length} characters")
