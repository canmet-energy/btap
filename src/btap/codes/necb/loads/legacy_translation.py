"""Translate tagged NECB2011 space types to the selected edition."""

from __future__ import annotations

import math
import re
from collections import defaultdict

from btap._compat import opt, sorted_by_name
from btap.codes.compliance import PreflightError
from btap.codes.necb import loads

_AREA_RESOLVERS = {
    "office_area_25_m2",
    "storage_area_5_m2_and_schedule",
}
_GEOMETRY_RESOLVERS = {
    "atrium_geometry_and_schedule",
}
_LETTER_PATTERN = re.compile(r"\bNECB-([A-K])(?:-|$)", re.IGNORECASE)


def translate(model, ruleset, building, audit):
    """Translate recognized NECB2011 tags before the catalog pre-flight.

    The operation plans and validates every tag, destination, geometry split,
    and HVAC declaration before changing the model.
    """
    building = building or {}
    if not isinstance(building, dict):
        raise ValueError("building must be a mapping")
    edition = ruleset.edition
    table = loads.table(edition, "legacy_space_type_translations")
    mappings = {tuple(row["source"]): row for row in table}
    catalog = {
        (row["building_type"], row["space_type"])
        for row in loads.table(edition, "space_types")
    }
    overrides = _validate_overrides(building.get("space_type_overrides"), catalog)
    force_legacy = building.get("space_type_vintage")
    if force_legacy not in (None, "NECB2011"):
        raise ValueError("space_type_vintage must be 'NECB2011' when supplied")

    grouped = defaultdict(list)
    for space in sorted_by_name(model.getSpaces()):
        space_type = opt(space.spaceType())
        if space_type is not None:
            grouped[space_type.nameString()].append(space)

    used_types = []
    for space_type in sorted_by_name(model.getSpaceTypes()):
        spaces = grouped.get(space_type.nameString(), [])
        if any(space.partofTotalFloorArea() for space in spaces):
            used_types.append((space_type, spaces))

    target_pairs = {
        (opt(space_type.standardsBuildingType()),
         opt(space_type.standardsSpaceType()))
        for space_type, _ in used_types
    }
    target_pairs = {
        (building_type, space_type)
        for building_type, space_type in target_pairs
        if building_type is not None and space_type is not None
    }
    legacy_mode = force_legacy == "NECB2011" or any(
        pair not in catalog and pair in mappings for pair in target_pairs)
    if not legacy_mode and not overrides:
        return

    letters = {
        space_type.nameString(): _schedule_letter(
            space_type, mappings.get(_tag_pair(space_type)))
        for space_type, _ in used_types
    }
    dominant_letter = _dominant_letter(used_types, letters)
    plan = []
    problems = []
    zone_names = {zone.nameString() for zone in model.getThermalZones()}
    declared_zones = {}
    for key in ("kitchen_hood_zones", "refrigerated_zones"):
        if key not in building:
            continue
        value = building[key]
        if (not isinstance(value, (list, tuple))
                or any(not isinstance(name, str) or not name.strip()
                       for name in value)):
            raise ValueError(f"building[{key!r}] must be a list of zone names")
        declared_zones[key] = set(name.strip() for name in value)
        unknown = sorted(declared_zones[key] - zone_names)
        if unknown:
            problems.append(
                f"building[{key!r}] names unknown thermal zones: {unknown!r}")

    for space_type, spaces in used_types:
        source = _tag_pair(space_type)
        if source is None:
            continue
        override = overrides.get(source)
        entry = mappings.get(source)
        if override is None and (not legacy_mode or entry is None):
            if (force_legacy == "NECB2011" and entry is None
                    and source not in catalog):
                problems.append(
                    f"{space_type.nameString()!r} has unrecognized NECB2011 "
                    f"tags {source!r}; add an explicit override")
            continue

        if override is not None:
            target_groups = {override: spaces}
        elif entry["resolver"] == "explicit_override":
            problems.append(
                f"{space_type.nameString()!r} {source!r} has multiple "
                "possible destinations; add an explicit override")
            continue
        else:
            per_space = []
            for space in spaces:
                try:
                    per_space.append((
                        space,
                        _resolve_target(
                            space, source, entry, edition, catalog,
                            letters[space_type.nameString()], dominant_letter)))
                except ValueError as error:
                    problems.append(f"{space.nameString()}: {error}")
            if len(per_space) != len(spaces):
                continue
            grouped_spaces = defaultdict(list)
            for space, target in per_space:
                grouped_spaces[target].append(space)
            if len(grouped_spaces) > 1 and entry.get("resolver") != "office_area_25_m2":
                problems.append(
                    f"SpaceType {space_type.nameString()!r} straddles "
                    f"destination categories {sorted(grouped_spaces)!r}; "
                    "assign separate SpaceTypes before translating")
                continue
            target_groups = {
                target: grouped_spaces[target]
                for target in sorted(grouped_spaces)
            }

        for target, target_spaces in target_groups.items():
            if target not in catalog:
                raise ValueError(
                    f"space-type override for {source!r} targets {target!r}, "
                    f"which is not in the NECB {edition} catalog")

            required_declarations = set(
                entry["required_declarations"] if entry else [])
            target_text = " ".join(target).casefold()
            if "refrigerat" in target_text:
                required_declarations.add("refrigerated_zones")
            if "food preparation - vented" in target_text:
                required_declarations.add("kitchen_hood_zones")
            for declaration in sorted(required_declarations):
                required_zones, unzoned = _zones_for(target_spaces)
                if unzoned:
                    problems.append(
                        f"{space_type.nameString()!r} {source!r} requires "
                        f"{declaration!r}, but spaces have no thermal zone: "
                        f"{unzoned!r}")
                    continue
                supplied_zones = declared_zones.get(declaration, set())
                missing = sorted(required_zones - supplied_zones)
                if missing:
                    problems.append(
                        f"{space_type.nameString()!r} {source!r} loses a "
                        f"{'hood' if declaration == 'kitchen_hood_zones' else 'refrigeration'} "
                        f"distinction; list every affected zone under "
                        f"building[{declaration!r}]: {missing!r}")
        plan.append((space_type, source, entry, target_groups))

    if problems:
        for problem in problems:
            audit.warn("compliance", f"legacy space-type translation REFUSED: {problem}",
                       article="4.2.1.6.(1)(b)")
        raise PreflightError(
            f"NECB{edition} legacy space-type translation could not be "
            f"completed ({len(problems)} issue(s)):\n  "
            + "\n  ".join(problems))

    for space_type, source, entry, target_groups in plan:
        is_split = len(target_groups) > 1
        if not is_split:
            target, spaces = next(iter(target_groups.items()))
            target_types = [(space_type, target, spaces)]
        else:
            targets = sorted(target_groups)
            target_types = [(space_type, targets[0], target_groups[targets[0]])]
            for target in targets[1:]:
                clone = _clone_space_type_for_target(
                    model, space_type, target, edition)
                target_types.append((clone, target, target_groups[target]))

        for translated_type, target, _ in target_types:
            if not translated_type.setStandardsBuildingType(target[0]):
                raise ValueError(
                    f"could not set standardsBuildingType on "
                    f"{translated_type.nameString()!r}")
            if not translated_type.setStandardsSpaceType(target[1]):
                raise ValueError(
                    f"could not set standardsSpaceType on "
                    f"{translated_type.nameString()!r}")

        for translated_type, target, spaces in target_types:
            if not is_split and source == target:
                continue
            if is_split:
                for space in spaces:
                    if not space.setSpaceType(translated_type):
                        raise ValueError(
                            f"could not assign {space.nameString()!r} to "
                            f"{translated_type.nameString()!r}")
                message = (
                    f"NECB2011 space type {source!r} split by floor area "
                    f"and automatically translated to {target!r} "
                    f"({entry['resolver']}); review this mapping")
                inputs = {
                    "spaces": [space.nameString() for space in spaces],
                    "resolver": entry["resolver"],
                }
            else:
                classification = (
                    entry["classification"] if entry else "explicit_override")
                message = (
                    f"NECB2011 space type {source!r} automatically translated "
                    f"to {target!r} ({classification}); review this mapping")
                inputs = {
                    "spaces": len(spaces),
                    "lost_distinctions": (
                        entry["required_declarations"] if entry else []),
                }
            audit.warn(
                "compliance", message, target=translated_type.nameString(),
                inputs={"code": ruleset.id, **inputs},
                article="4.2.1.6.(1)(b)")


def _clone_space_type_for_target(model, space_type, target, edition):
    clone = opt(space_type.clone(model).to_SpaceType())
    if clone is None:
        raise ValueError(
            f"could not clone SpaceType {space_type.nameString()!r}")

    name = f"{space_type.nameString()} [NECB{edition} {target[1]}]"
    if not clone.setName(name):
        raise ValueError(f"could not name cloned SpaceType {name!r}")

    schedule_set = opt(space_type.defaultScheduleSet())
    if schedule_set is not None:
        cloned_schedule_set = opt(
            schedule_set.clone(model).to_DefaultScheduleSet())
        if cloned_schedule_set is None:
            raise ValueError(
                f"could not clone DefaultScheduleSet for "
                f"{space_type.nameString()!r}")
        if not cloned_schedule_set.setName(f"{name} Schedule Set"):
            raise ValueError(f"could not name cloned schedule set for {name!r}")
        if not clone.setDefaultScheduleSet(cloned_schedule_set):
            raise ValueError(
                f"could not assign cloned schedule set to {name!r}")
    return clone


def undefined_is_unconditioned_unlit(space_type):
    """Whether an undefined floor-area type has no conditioning or lighting.

    An attached thermostat, zone HVAC component, or air loop makes the
    condition indeterminate and keeps the normal fatal pre-flight in force.
    """
    spaces = [space for space in space_type.spaces()
              if space.partofTotalFloorArea()]
    if not spaces or space_type.lights():
        return False
    for space in spaces:
        if space.lights():
            return False
        zone = opt(space.thermalZone())
        if zone is None:
            return False
        if (opt(zone.thermostatSetpointDualSetpoint()) is not None
                or zone.equipment() or zone.airLoopHVACs()):
            return False
    return True


def _validate_overrides(raw, catalog):
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise ValueError("space_type_overrides must be a list of source/destination pairs")
    result = {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict) or set(item) != {"source", "destination"}:
            raise ValueError(
                f"space_type_overrides[{index}] must contain exactly source and destination")
        source = _pair(item["source"], f"space_type_overrides[{index}].source")
        destination = _pair(
            item["destination"], f"space_type_overrides[{index}].destination")
        if source in result:
            raise ValueError(f"duplicate space-type override for {source!r}")
        if destination not in catalog:
            raise ValueError(
                f"space-type override destination {destination!r} is not in "
                "the selected NECB catalog")
        result[source] = destination
    return result


def _pair(value, field):
    if (not isinstance(value, list) or len(value) != 2
            or any(not isinstance(part, str) or not part.strip() for part in value)):
        raise ValueError(f"{field} must be a two-item [building_type, space_type] list")
    return tuple(part.strip() for part in value)


def _tag_pair(space_type):
    building = opt(space_type.standardsBuildingType())
    standards = opt(space_type.standardsSpaceType())
    if building is None or standards is None:
        return None
    return building, standards


def _schedule_letter(space_type, entry):
    if entry and entry.get("schedule_letter"):
        return entry["schedule_letter"]
    letters = set()
    schedule_set = opt(space_type.defaultScheduleSet())
    if schedule_set is not None:
        for getter in (
            "lightingSchedule", "numberofPeopleSchedule",
            "peopleActivityLevelSchedule", "electricEquipmentSchedule",
            "gasEquipmentSchedule",
        ):
            schedule = opt(getattr(schedule_set, getter)())
            if schedule is not None:
                match = _LETTER_PATTERN.search(schedule.nameString())
                if match:
                    letters.add(match.group(1).upper())
    if len(letters) == 1:
        return next(iter(letters))
    return None


def _dominant_letter(used_types, letters):
    area_by_letter = defaultdict(float)
    for space_type, spaces in used_types:
        letter = letters[space_type.nameString()]
        if letter is None:
            continue
        for space in spaces:
            if not space.partofTotalFloorArea():
                continue
            area = float(space.floorArea())
            if math.isfinite(area) and area > 0:
                area_by_letter[letter] += area
    if not area_by_letter:
        return None
    maximum = max(area_by_letter.values())
    winners = sorted(letter for letter, area in area_by_letter.items()
                     if math.isclose(area, maximum, rel_tol=0.0, abs_tol=1e-9))
    return winners[0] if len(winners) == 1 else None


def _resolve_target(space, source, entry, edition, catalog, letter, dominant):
    targets = [tuple(target) for target in entry["targets"]]
    resolver = entry.get("resolver")
    if resolver in _AREA_RESOLVERS:
        area = float(space.floorArea())
        if not math.isfinite(area) or area <= 0:
            raise ValueError("floor area is not finite and positive")
        if resolver == "office_area_25_m2":
            needle = "<= 25 m2" if area <= 25 else "> 25 m2"
            candidates = [target for target in targets if needle in target[1]]
        else:
            prefix = "Storage room < 5 m2" if area < 5 else "Storage room >= 5 m2"
            candidates = [target for target in targets if target[1].startswith(prefix)]
            letter = letter or dominant
            candidates = [target for target in candidates
                          if target[1].endswith(f"-sch-{letter}")]
        if len(candidates) != 1:
            raise ValueError(
                f"could not resolve {resolver} for {area:g} m2 using "
                f"schedule letter {letter or dominant!r}")
        return candidates[0]

    if resolver in _GEOMETRY_RESOLVERS:
        height = _space_height(space)
        if height < 6:
            category = "Atrium (height < 6m)"
        elif height <= 12:
            category = "Atrium (6 =< height <= 12m)"
        else:
            category = "Atrium (height > 12m)"
        letter = letter or dominant
        candidates = [
            pair for pair in catalog
            if pair[0] == source[0] and pair[1].startswith(category)
            and pair[1].endswith(f"-sch-{letter}")
        ]
        if len(candidates) != 1:
            raise ValueError(
                f"could not resolve atrium height {height:g} m and schedule "
                f"letter {letter or dominant!r} in NECB{edition}")
        return candidates[0]

    if resolver == "schedule_letter":
        letter = letter or dominant
        candidates = [target for target in targets
                      if target[1].endswith(f"-sch-{letter}")]
        if len(candidates) != 1:
            raise ValueError(
                f"could not resolve the schedule-letter mapping; no unique "
                f"NECB letter is available (dominant: {dominant!r})")
        return candidates[0]

    if resolver == "performance_arts_dressing":
        candidates = [target for target in targets
                      if "performing arts theatre" in target[1].casefold()]
        if len(candidates) == 1:
            return candidates[0]

    if len(targets) == 1:
        return targets[0]
    raise ValueError(
        f"legacy mapping {source!r} has multiple destinations; add an explicit override")


def _space_height(space):
    elevations = [
        float(point.z())
        for surface in space.surfaces()
        for point in surface.vertices()
    ]
    if not elevations or not all(math.isfinite(value) for value in elevations):
        raise ValueError("atrium geometry does not establish a finite height")
    height = max(elevations) - min(elevations)
    if height <= 0:
        raise ValueError("atrium geometry does not establish a positive height")
    return height


def _zones_for(spaces):
    zones = set()
    missing = []
    for space in spaces:
        zone = opt(space.thermalZone())
        if zone is None:
            missing.append(space.nameString())
        else:
            zones.add(zone.nameString())
    if missing:
        return zones, missing
    return zones, []
