"""OpenStudio-to-EnergyPlus translation contracts that OSM cannot encode."""

from __future__ import annotations

import math
import re

from btap._compat import opt
from btap._fan_coil_sizing import (  # noqa: F401
    FAN_COIL_MODE_SPECIFIC_AIRFLOW_FEATURE,
    mark_fan_coil_for_mode_specific_sizing,
)
from btap._reference_daylighting import REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE

# The marker is defined ONCE, at the package root, because btap.modeling's
# builders set it too and may not import btap.simulation (D-110). Re-exported
# here so every existing caller keeps working.

FAN_COIL_SIZING_SPEC_NAME = "BTAP Fan Coil Mode-Specific Sizing Airflows"


def marked_fan_coil_names(model):
    """Return fan-coil names carrying the mode-specific sizing contract."""
    names = []
    for fan_coil in model.getZoneHVACFourPipeFanCoils():
        properties = fan_coil.additionalProperties()
        if not properties.hasFeature(FAN_COIL_MODE_SPECIFIC_AIRFLOW_FEATURE):
            continue
        enabled = properties.getFeatureAsBoolean(
            FAN_COIL_MODE_SPECIFIC_AIRFLOW_FEATURE
        )
        if not enabled.is_initialized():
            raise RuntimeError(
                f"{FAN_COIL_MODE_SPECIFIC_AIRFLOW_FEATURE} on "
                f"{fan_coil.nameString()} must be boolean"
            )
        if enabled.get():
            names.append(fan_coil.nameString())
    return names


def apply_workspace_contracts(model, workspace):
    """Materialize marked model contracts in the translated EnergyPlus input."""
    names = marked_fan_coil_names(model)
    if names:
        _apply_fan_coil_sizing_contract(model, workspace, names)
    _apply_reference_daylighting_scope(model, workspace)
    stabilize_workspace_order(workspace)
    return len(names)


def stabilize_workspace_order(workspace):
    """Remove handle-order artifacts from a translated workspace (#382).

    The ForwardTranslator lists a SpaceList's spaces in the model's internal
    handle order, which a ``Model.clone()`` randomizes, so the list is sorted
    by space name; its membership is unchanged. It also turns every limits
    object whose unit type EnergyPlus lacks (ClothingInsulation) into a blank
    ``Any Number``; when the model carries its own blank ``Any Number`` the
    one translated second is renamed to its UUID, and which one that is
    follows handle order. Blank limits carry no limits at all, so every
    duplicate is merged into one, preferring a real name.
    """
    import openstudio

    for space_list in workspace.getObjectsByType(
        openstudio.IddObjectType("SpaceList")
    ):
        _sort_extensible_targets(space_list)

    blanks = [
        limits for limits in workspace.getObjectsByType(
            openstudio.IddObjectType("ScheduleTypeLimits")
        )
        if not any(
            _string(limits, index) for index in range(1, limits.numFields())
        )
    ]
    if len(blanks) < 2:
        return
    blanks.sort(key=lambda obj: (_is_uuid_name(obj.nameString()),
                                 obj.nameString()))
    keep = blanks[0]
    for duplicate in blanks[1:]:
        for source in duplicate.sources():
            for index in source.getSourceIndices(duplicate.handle()):
                if not source.setPointer(index, keep.handle()):
                    raise RuntimeError(
                        f"could not repoint {source.iddObject().name()} "
                        f"{source.nameString()} to {keep.nameString()}"
                    )
        if not workspace.removeObject(duplicate.handle()):
            raise RuntimeError(
                f"could not remove duplicate ScheduleTypeLimits "
                f"{duplicate.nameString()}"
            )


def _sort_extensible_targets(obj):
    start = obj.iddObject().numFields()
    targets = []
    for index in range(start, obj.numFields()):
        target = obj.getTarget(index)
        if not target.is_initialized():
            return
        targets.append(target.get())
    ordered = sorted(targets, key=lambda target: target.nameString())
    for index, target in zip(range(start, obj.numFields()), ordered):
        if not obj.setPointer(index, target.handle()):
            raise RuntimeError(
                f"could not reorder {obj.iddObject().name()} {obj.nameString()}"
            )


def _string(obj, index):
    value = obj.getString(index)
    return value.get() if value.is_initialized() else ""


_UUID_NAME = re.compile(
    r"^\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}$",
    re.IGNORECASE,
)


def _is_uuid_name(name):
    return bool(_UUID_NAME.match(name))


def _apply_fan_coil_sizing_contract(model, workspace, names):
    import openstudio

    fan_coil_type = openstudio.IddObjectType("ZoneHVAC:FourPipeFanCoil")
    sizing_type = openstudio.IddObjectType("DesignSpecification:ZoneHVAC:Sizing")
    translated = {}
    for fan_coil in workspace.getObjectsByType(fan_coil_type):
        key = fan_coil.nameString().casefold()
        if key in translated:
            raise RuntimeError(
                "translated EnergyPlus input contains duplicate fan-coil name "
                f"{fan_coil.nameString()}"
            )
        translated[key] = fan_coil

    missing = [name for name in names if name.casefold() not in translated]
    if missing:
        raise RuntimeError(
            "marked fan coils were not translated to EnergyPlus: "
            + ", ".join(sorted(missing))
        )

    existing_names = {
        obj.nameString().casefold()
        for obj in workspace.getObjectsByType(sizing_type)
    }
    spec_name = _unique_name(FAN_COIL_SIZING_SPEC_NAME, existing_names)
    specification = openstudio.IdfObject(sizing_type)
    values = {
        "Name": spec_name,
        "Cooling Supply Air Flow Rate Method":
            "FractionOfAutosizedCoolingAirflow",
        "Cooling Fraction of Autosized Cooling Supply Air Flow Rate": "1.0",
        "No Load Supply Air Flow Rate Method": "None",
        "Heating Supply Air Flow Rate Method":
            "FractionOfAutosizedHeatingAirflow",
        "Heating Fraction of Heating Supply Air Flow Rate": "1.0",
        "Cooling Design Capacity Method":
            "FractionOfAutosizedCoolingCapacity",
        "Fraction of Autosized Cooling Design Capacity": "1.0",
        "Heating Design Capacity Method":
            "FractionOfAutosizedHeatingCapacity",
        "Fraction of Autosized Heating Design Capacity": "1.0",
    }
    for field, value in values.items():
        _set_field(specification, field, value)

    added = workspace.addObject(specification)
    if not added.is_initialized():
        raise RuntimeError(
            "could not add DesignSpecification:ZoneHVAC:Sizing for marked "
            "fan coils"
        )

    for name in names:
        _set_field(
            translated[name.casefold()],
            "Design Specification ZoneHVAC Sizing Object Name",
            spec_name,
        )


def _apply_reference_daylighting_scope(model, workspace):
    """Narrow marked reference controls when a zone has separate enclosures."""
    marked = []
    for zone in model.getThermalZones():
        primary = opt(zone.primaryDaylightingControl())
        if primary is None:
            continue
        properties = primary.additionalProperties()
        if not properties.hasFeature(REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE):
            continue
        enabled = properties.getFeatureAsBoolean(
            REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE
        )
        if not enabled.is_initialized():
            raise RuntimeError(
                f"{REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE} on "
                f"{primary.nameString()} must be boolean"
            )
        if not enabled.get():
            continue
        space = opt(primary.space())
        if space is None or opt(space.thermalZone()) is None:
            raise RuntimeError(
                f"marked reference daylighting control {primary.nameString()} "
                "must have a space assigned to a thermal zone"
            )
        marked.append((zone, primary, space))

    import openstudio

    controls = list(workspace.getObjectsByType(
        openstudio.IddObjectType("Daylighting:Controls")
    ))
    points = list(workspace.getObjectsByType(
        openstudio.IddObjectType("Daylighting:ReferencePoint")
    ))
    for zone, control, space in marked:
        if not _zone_has_multiple_enclosures(zone):
            continue

        zone_objects = [
            obj for obj in controls
            if _field_value(obj, "Zone or Space Name").casefold()
            == zone.nameString().casefold()
        ]
        if len(zone_objects) != 1:
            raise RuntimeError(
                f"expected one translated Daylighting:Controls object for "
                f"{zone.nameString()}, found {len(zone_objects)}"
            )
        daylight_controls = zone_objects[0]
        point_names = [
            _field_value(daylight_controls, "Daylighting Reference Point Name", index)
            for index in _field_indexes(
                daylight_controls, "Daylighting Reference Point Name"
            )
        ]
        if point_names != [control.nameString()]:
            raise RuntimeError(
                f"reference daylighting control {control.nameString()} in "
                f"{zone.nameString()} has unsupported reference points: "
                f"{point_names}"
            )

        zone_area = zone.floorArea()
        space_area = space.floorArea()
        zone_fraction = zone.fractionofZoneControlledbyPrimaryDaylightingControl()
        if (not math.isfinite(zone_area) or zone_area <= 0.0
                or not math.isfinite(space_area) or space_area <= 0.0
                or not math.isfinite(zone_fraction) or zone_fraction < 0.0):
            raise RuntimeError(
                f"cannot translate reference daylighting control "
                f"{control.nameString()} to {space.nameString()}: zone and "
                "space floor areas and the zone controlled fraction must be finite"
            )
        space_fraction = zone_fraction * zone_area / space_area
        if not math.isfinite(space_fraction) or space_fraction > 1.0 + 1e-9:
            raise RuntimeError(
                f"reference daylighting control {control.nameString()} in "
                f"{zone.nameString()} spans multiple enclosures, but its "
                f"controlled area exceeds {space.nameString()}'s floor area; "
                f"the required space fraction is {space_fraction:.12g} (>1). "
                "Separate the controlled daylighted area into representable "
                "spaces before sizing the reference."
            )
        space_fraction = min(space_fraction, 1.0)

        _set_field(daylight_controls, "Zone or Space Name", space.nameString())
        fraction_index = _field_index_for_value(
            daylight_controls, "Daylighting Reference Point Name",
            control.nameString(),
        ) + 1
        fraction_field = daylight_controls.iddObject().getField(fraction_index)
        if (not fraction_field.is_initialized()
                or fraction_field.get().name()
                != "Fraction of Lights Controlled by Reference Point"
                or not daylight_controls.setDouble(fraction_index, space_fraction)):
            raise RuntimeError(
                f"could not set the space-relative daylighting fraction for "
                f"{control.nameString()}"
            )

        reference_points = [
            point for point in points
            if point.nameString().casefold() == control.nameString().casefold()
        ]
        if len(reference_points) != 1:
            raise RuntimeError(
                f"expected one translated Daylighting:ReferencePoint for "
                f"{control.nameString()}, found {len(reference_points)}"
            )
        _set_field(reference_points[0], "Zone or Space Name", space.nameString())


def _zone_has_multiple_enclosures(zone):
    """Mirror EnergyPlus's space grouping through matched interzone surfaces."""
    spaces = list(zone.spaces())
    if len(spaces) < 2:
        return False

    parents = {str(space.handle()): str(space.handle())
               for space in spaces}

    def find(key):
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    def join(left, right):
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parents[right_root] = left_root

    loose_floors = []
    for space in spaces:
        key = str(space.handle())
        surfaces = list(space.surfaces())
        has_only_floors = all(surface.surfaceType() == "Floor"
                              for surface in surfaces)
        has_matched_surface = False
        for surface in surfaces:
            if surface.outsideBoundaryCondition() != "Surface":
                continue
            adjacent = opt(surface.adjacentSurface())
            other_space = opt(adjacent.space()) if adjacent is not None else None
            if other_space is None:
                continue
            other_zone = opt(other_space.thermalZone())
            if other_zone is None or str(other_zone.handle()) != str(zone.handle()):
                continue
            join(key, str(other_space.handle()))
            has_matched_surface = True
        if has_only_floors and not has_matched_surface:
            loose_floors.append(key)

    for key in loose_floors[1:]:
        join(loose_floors[0], key)
    return len({find(key) for key in parents}) > 1


def _set_field(obj, field_name, value):
    idd = obj.iddObject()
    for index in range(idd.numFields()):
        field = idd.getField(index)
        if field.is_initialized() and field.get().name() == field_name:
            if not obj.setString(index, value):
                raise RuntimeError(
                    f"could not set {idd.name()} field {field_name} to {value!r}"
                )
            return
    raise RuntimeError(f"{idd.name()} has no field named {field_name}")


def _field_indexes(obj, field_name):
    indexes = []
    idd = obj.iddObject()
    for index in range(obj.numFields()):
        field = idd.getField(index)
        if field.is_initialized() and field.get().name() == field_name:
            indexes.append(index)
    return indexes


def _field_value(obj, field_name, index=None):
    indexes = _field_indexes(obj, field_name)
    if index is None:
        if len(indexes) != 1:
            raise RuntimeError(
                f"expected one {field_name} field on {obj.iddObject().name()}, "
                f"found {len(indexes)}"
            )
        index = indexes[0]
    value = obj.getString(index)
    return value.get() if value.is_initialized() else ""


def _field_index_for_value(obj, field_name, expected):
    expected = expected.casefold()
    matches = [
        index for index in _field_indexes(obj, field_name)
        if _field_value(obj, field_name, index).casefold() == expected
    ]
    if len(matches) != 1:
        raise RuntimeError(
            f"expected one {field_name}={expected!r} on {obj.iddObject().name()}, "
            f"found {len(matches)}"
        )
    return matches[0]


def _unique_name(base, existing):
    if base.casefold() not in existing:
        return base
    suffix = 2
    while f"{base} {suffix}".casefold() in existing:
        suffix += 1
    return f"{base} {suffix}"
