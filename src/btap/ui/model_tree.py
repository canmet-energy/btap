"""Read-only building hierarchy for the browser's tree view.

The tree follows the one containment chain that is a true tree in OpenStudio:
Building -> BuildingStory -> Space -> Surface -> SubSurface. Spaces without a
story sit under a virtual folder so every space stays reachable. Children are
resolved one level at a time and paged, so a large model is never serialized
whole.
"""

from __future__ import annotations

import re
from typing import Any

ROOT_NODE = "root"
BUILDING_NODE = "building"
UNASSIGNED_SPACES_NODE = "unassigned-spaces"
DEFAULT_TREE_ITEMS = 200
MAX_TREE_ITEMS = 500


def _natural_key(name: str):
    return [
        int(part) if part.isdigit() else part.casefold()
        for part in re.split(r"(\d+)", name)
    ]


def _name(obj) -> str:
    return obj.nameString() or f"{obj.iddObjectType().valueName()} ({str(obj.handle())[1:9]})"


def _sorted(objects):
    return sorted(objects, key=lambda obj: _natural_key(_name(obj)))


def _story_handle(space) -> str | None:
    story = space.buildingStory()
    return str(story.get().handle()) if story.is_initialized() else None


def _building_node(model) -> dict[str, Any]:
    building = model.building()
    spaces = model.getSpaces()
    stories = model.getBuildingStorys()
    unassigned = any(_story_handle(space) is None for space in spaces)
    if building.is_initialized():
        building = building.get()
        return {
            "id": str(building.handle()),
            "handle": str(building.handle()),
            "type": "Building",
            "name": _name(building),
            "child_count": len(stories) + int(unassigned),
            "floor_area_m2": building.floorArea(),
        }
    return {
        "id": BUILDING_NODE,
        "handle": None,
        "type": "Building",
        "name": None,
        "kind": "missing_building",
        "child_count": len(stories) + int(unassigned),
        "floor_area_m2": None,
    }


def _building_children(model) -> list:
    spaces_by_story: dict[str | None, list] = {}
    for space in model.getSpaces():
        spaces_by_story.setdefault(_story_handle(space), []).append(space)

    # Space origins are geometry; a story's nominal Z is authored and is
    # often left at 0 (the campus barracks has three stories at 0 m).
    def story_order(story):
        members = spaces_by_story.get(str(story.handle()), [])
        if members:
            z = min(space.zOrigin() for space in members)
        else:
            nominal = story.nominalZCoordinate()
            z = nominal.get() if nominal.is_initialized() else None
        return (z is None, z or 0.0, _natural_key(_name(story)))

    nodes: list = []
    for story in sorted(model.getBuildingStorys(), key=story_order):
        members = spaces_by_story.get(str(story.handle()), [])
        nodes.append(lambda story=story, members=members: {
            "id": str(story.handle()),
            "handle": str(story.handle()),
            "type": "BuildingStory",
            "name": _name(story),
            "child_count": len(members),
            "floor_area_m2": sum(
                space.floorArea() * space.multiplier() for space in members
            ),
        })
    unassigned = spaces_by_story.get(None, [])
    if unassigned:
        nodes.append(lambda: {
            "id": UNASSIGNED_SPACES_NODE,
            "handle": None,
            "type": None,
            "name": None,
            "kind": "unassigned_spaces",
            "child_count": len(unassigned),
            "floor_area_m2": sum(
                space.floorArea() * space.multiplier() for space in unassigned
            ),
        })
    return nodes


def _space_node(space) -> dict[str, Any]:
    zone = space.thermalZone()
    return {
        "id": str(space.handle()),
        "handle": str(space.handle()),
        "type": "Space",
        "name": _name(space),
        "child_count": len(space.surfaces()),
        "floor_area_m2": space.floorArea(),
        "multiplier": space.multiplier(),
        "thermal_zone": (
            {"handle": str(zone.get().handle()), "name": _name(zone.get())}
            if zone.is_initialized() else None
        ),
    }


def _surface_node(surface) -> dict[str, Any]:
    return {
        "id": str(surface.handle()),
        "handle": str(surface.handle()),
        "type": "Surface",
        "name": _name(surface),
        "child_count": len(surface.subSurfaces()),
        "surface_type": surface.surfaceType(),
        "area_m2": surface.grossArea(),
    }


def _sub_surface_node(sub_surface) -> dict[str, Any]:
    return {
        "id": str(sub_surface.handle()),
        "handle": str(sub_surface.handle()),
        "type": "SubSurface",
        "name": _name(sub_surface),
        "child_count": 0,
        "surface_type": sub_surface.subSurfaceType(),
        "area_m2": sub_surface.grossArea(),
    }


def _lookup(model, node_id: str):
    import openstudio

    if not re.fullmatch(r"\{[0-9a-fA-F-]{36}\}", node_id):
        raise ValueError("Unknown tree node")
    found = model.getObject(openstudio.toUUID(node_id))
    if not found.is_initialized():
        raise ValueError("Unknown tree node")
    return found.get()


def _object_children(model, node_id: str) -> list:
    obj = _lookup(model, node_id)
    kind = obj.iddObject().name()
    if kind == "OS:Building":
        return _building_children(model)
    if kind == "OS:BuildingStory":
        story = obj.to_BuildingStory()
        if not story.is_initialized():
            raise ValueError("OpenStudio could not read the building story")
        return [
            lambda space=space: _space_node(space)
            for space in _sorted(story.get().spaces())
        ]
    if kind == "OS:Space":
        space = obj.to_Space()
        if not space.is_initialized():
            raise ValueError("OpenStudio could not read the space")
        return [
            lambda surface=surface: _surface_node(surface)
            for surface in _sorted(space.get().surfaces())
        ]
    if kind == "OS:Surface":
        surface = obj.to_Surface()
        if not surface.is_initialized():
            raise ValueError("OpenStudio could not read the surface")
        return [
            lambda sub_surface=sub_surface: _sub_surface_node(sub_surface)
            for sub_surface in _sorted(surface.get().subSurfaces())
        ]
    raise ValueError(f"{kind.removeprefix('OS:')} has no building-tree children")


def tree_children(
    model, node_id: str = ROOT_NODE, offset: int = 0, limit: int = DEFAULT_TREE_ITEMS
) -> dict[str, Any]:
    """Return one page of a tree node's children.

    ``node_id`` is ``"root"``, a Building, BuildingStory, Space or Surface
    handle, or a virtual folder id returned by an earlier call.
    """
    if not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    if not isinstance(limit, int) or not 1 <= limit <= MAX_TREE_ITEMS:
        raise ValueError(f"limit must be between 1 and {MAX_TREE_ITEMS}")
    if node_id == ROOT_NODE:
        builders = [lambda: _building_node(model)]
    elif node_id == BUILDING_NODE:
        builders = _building_children(model)
    elif node_id == UNASSIGNED_SPACES_NODE:
        builders = [
            lambda space=space: _space_node(space)
            for space in _sorted(
                space for space in model.getSpaces() if _story_handle(space) is None
            )
        ]
    else:
        builders = _object_children(model, node_id)
    total = len(builders)
    end = min(offset + limit, total)
    return {
        "node": node_id,
        "items": [build() for build in builders[offset:end]],
        "offset": offset,
        "total": total,
        "next_offset": end if end < total else None,
    }
