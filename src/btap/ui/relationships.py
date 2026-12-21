"""Known, safe model relationships available to declarative UI specs."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files

from btap.ui.catalog import get_catalog

MAX_RELATIONSHIP_ITEMS = 500

_STRUCTURAL_COMPONENT_TYPES = {
    "AirLoopHVAC:ZoneSplitter",
    "AirLoopHVAC:ZoneMixer",
    "Connector:Splitter",
    "Connector:Mixer",
}

_LOOP_RELATIONSHIPS = {
    "air_loop_supply_components": ("AirLoopHVAC", "Supply"),
    "air_loop_demand_components": ("AirLoopHVAC", "Demand"),
    "plant_loop_supply_components": ("PlantLoop", "Supply"),
    "plant_loop_demand_components": ("PlantLoop", "Demand"),
}


@lru_cache(maxsize=1)
def get_relationship_catalog() -> dict:
    path = files("btap.ui").joinpath("data/relationships.json")
    try:
        catalog = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unable to load UI relationship catalog: {exc}") from exc
    if catalog.get("schema_version") != 1 or not isinstance(catalog.get("relationships"), list):
        raise ValueError("Unsupported or malformed UI relationship catalog")
    seen = set()
    object_types = get_catalog()["objects"]
    for relationship in catalog["relationships"]:
        if (
            not isinstance(relationship, dict)
            or not isinstance(relationship.get("id"), str)
            or not isinstance(relationship.get("owner_type"), str)
            or relationship["owner_type"] not in object_types
            or not isinstance(relationship.get("label"), str)
            or relationship["id"] in seen
        ):
            raise ValueError("Malformed or duplicate UI relationship catalog entry")
        seen.add(relationship["id"])
    return catalog


def get_relationship(relationship_id: str) -> dict:
    for relationship in get_relationship_catalog()["relationships"]:
        if relationship["id"] == relationship_id:
            return relationship
    raise ValueError(f"Unknown model relationship: {relationship_id}")


def relationships_for_type(object_type: str) -> list[dict]:
    return [
        {
            "id": relationship["id"],
            "label": relationship["label"],
            "description": relationship["description"],
            "side": relationship["side"],
        }
        for relationship in get_relationship_catalog()["relationships"]
        if relationship["owner_type"] == object_type
    ]


def resolve_relationship(relationship: dict, owner) -> list[dict]:
    """Resolve a fixed relationship using SDK topology APIs, never model names."""
    relationship_id = relationship["id"]
    definition = _LOOP_RELATIONSHIPS.get(relationship_id)
    if definition is None:
        raise ValueError(f"Unsupported relationship resolver: {relationship['id']}")

    owner_type, side = definition
    if relationship["owner_type"] != owner_type or relationship["side"] != side:
        raise ValueError(f"Invalid metadata for model relationship: {relationship_id}")
    loop_optional = (
        owner.to_AirLoopHVAC() if owner_type == "AirLoopHVAC" else owner.to_PlantLoop()
    )
    if not loop_optional.is_initialized():
        raise ValueError(f"Relationship owner is not a {owner_type}")

    result = []
    seen = set()
    loop = loop_optional.get()
    components = (
        loop.supplyComponents() if side == "Supply" else loop.demandComponents()
    )
    if len(components) > MAX_RELATIONSHIP_ITEMS:
        raise ValueError(
            f"Relationship exceeds the {MAX_RELATIONSHIP_ITEMS}-item display limit"
        )
    catalog_objects = get_catalog()["objects"]
    for component in components:
        hvac_component = component.to_HVACComponent()
        node = component.to_Node()
        idd = component.iddObject()
        object_type = idd.name().removeprefix("OS:")
        if (
            not hvac_component.is_initialized()
            or node.is_initialized()
            or object_type in _STRUCTURAL_COMPONENT_TYPES
        ):
            continue
        handle = str(component.handle())
        if handle in seen:
            raise ValueError("SDK returned a duplicate component in the loop topology")
        seen.add(handle)
        result.append({
            "handle": handle,
            "type": object_type,
            "label": catalog_objects.get(object_type, {}).get("label", object_type),
            "name": _object_name(component, idd) or f"{object_type} ({handle[:8]})",
            "order": len(result),
            "side": relationship["side"],
            "supported": object_type in catalog_objects,
        })
    return result


def _object_name(obj, idd) -> str | None:
    index = idd.nameFieldIndex()
    if not index.is_initialized():
        return None
    value = obj.getString(index.get(), True, True)
    return value.get() if value.is_initialized() else None
