"""Read-only projection of OpenStudio Space geometry for the model viewer."""

from __future__ import annotations

from math import isfinite
from typing import Any

MAX_GEOMETRY_ITEMS = 250_000


def model_geometry(model) -> dict[str, Any]:
    remaining = MAX_GEOMETRY_ITEMS
    stories: dict[str | None, dict[str, Any]] = {}

    def consume(count: int) -> None:
        nonlocal remaining
        remaining -= count
        if remaining < 0:
            raise ValueError(f"Model geometry exceeds the {MAX_GEOMETRY_ITEMS:,}-item limit")

    def finite(value: float) -> float:
        if not isfinite(value):
            raise ValueError("Model geometry contains a non-finite measurement or coordinate")
        return value

    def polygon(obj, transform, surface_type: str) -> dict[str, Any]:
        points = obj.vertices()
        consume(1 + len(points))
        vertices = []
        for point in points:
            xyz = transform * point
            vertices.append([finite(xyz.x()), finite(xyz.y()), finite(xyz.z())])
        return {
            "handle": str(obj.handle()),
            "name": obj.nameString(),
            "surface_type": surface_type,
            "vertices": vertices,
        }

    for space in model.getSpaces():
        consume(1)
        story = space.buildingStory()
        story_handle = story_name = None
        if story.is_initialized():
            assigned_story = story.get()
            story_handle = str(assigned_story.handle())
            story_name = assigned_story.nameString()
        if story_handle not in stories:
            stories[story_handle] = {"handle": story_handle, "name": story_name, "spaces": []}

        # Both surfaces and their openings store vertices in the owning Space's frame.
        transform = space.buildingTransformation()
        surfaces = []
        for surface in space.surfaces():
            item = polygon(surface, transform, surface.surfaceType())
            item["outside_boundary_condition"] = surface.outsideBoundaryCondition()
            item["subsurfaces"] = [
                polygon(subsurface, transform, subsurface.subSurfaceType())
                for subsurface in surface.subSurfaces()
            ]
            surfaces.append(item)
        stories[story_handle]["spaces"].append({
            "handle": str(space.handle()),
            "name": space.nameString(),
            "floor_area_m2": finite(space.floorArea()),
            "volume_m3": finite(space.volume()),
            "surfaces": surfaces,
        })

    return {"stories": list(stories.values())}
