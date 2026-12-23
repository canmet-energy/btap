#!/usr/bin/env python3
"""Generate the supported OpenStudio object catalog from the installed SDK IDD."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "src/btap/ui/data/catalog.json"

# The catalog covers EVERY object type in the installed SDK's OpenStudio IDD,
# so any model object can be opened in the UI. Generated, never hand-listed:
# `tests/ui/test_ui.py` fails when the SDK gains a type the catalog lacks.
#
# The established authoring workflows' types, in their original curated
# order. They are flagged `core`: the LLM composers always see them, and
# reach any other type through a search of the user's request, so the prompt
# stays bounded as the catalog covers the whole SDK.
CORE_OBJECT_NAMES = (
    "OS:Building",
    "OS:BuildingStory",
    "OS:Space",
    "OS:ThermalZone",
    "OS:Surface",
    "OS:SubSurface",
    "OS:SpaceType",
    "OS:DefaultConstructionSet",
    "OS:DefaultSurfaceConstructions",
    "OS:DefaultSubSurfaceConstructions",
    "OS:Construction",
    "OS:Material",
    "OS:Material:NoMass",
    "OS:Schedule:Constant",
    "OS:Schedule:Ruleset",
    "OS:Schedule:Rule",
    "OS:Schedule:Day",
    "OS:Schedule:Week",
    "OS:Schedule:Year",
    "OS:Schedule:Compact",
    "OS:Lights",
    "OS:Lights:Definition",
    "OS:ElectricEquipment",
    "OS:ElectricEquipment:Definition",
    "OS:People",
    "OS:People:Definition",
    "OS:DesignSpecification:OutdoorAir",
    "OS:Sizing:Zone",
    "OS:Sizing:System",
    "OS:Sizing:Plant",
    "OS:ThermostatSetpoint:DualSetpoint",
    "OS:ZoneHVAC:FourPipeFanCoil",
    "OS:ZoneHVAC:PackagedTerminalHeatPump",
    "OS:ZoneHVAC:Baseboard:Convective:Electric",
    "OS:ZoneHVAC:Baseboard:Convective:Water",
    "OS:ZoneHVAC:IdealLoadsAirSystem",
    "OS:ZoneHVAC:UnitHeater",
    "OS:ZoneHVAC:UnitVentilator",
    "OS:AirLoopHVAC",
    "OS:PlantLoop",
    "OS:Boiler:HotWater",
    "OS:Chiller:Electric:EIR",
    "OS:Pump:ConstantSpeed",
    "OS:Pump:VariableSpeed",
    "OS:Coil:Heating:Water",
    "OS:Coil:Heating:Electric",
    "OS:Coil:Heating:Gas",
    "OS:Coil:Cooling:Water",
    "OS:Fan:ConstantVolume",
    "OS:Fan:SystemModel",
    "OS:Fan:VariableVolume",
    "OS:Coil:Cooling:DX:SingleSpeed",
    "OS:Curve:Quadratic",
    "OS:Curve:Cubic",
    "OS:Curve:Biquadratic",
    "OS:AirLoopHVAC:OutdoorAirSystem",
    "OS:Controller:OutdoorAir",
    "OS:Controller:MechanicalVentilation",
    "OS:HeatExchanger:AirToAir:SensibleAndLatent",
    "OS:AirTerminal:SingleDuct:ConstantVolume:NoReheat",
    "OS:AirTerminal:SingleDuct:VAV:Reheat",
    "OS:AirTerminal:SingleDuct:ConstantVolume:Reheat",
    "OS:AirTerminal:SingleDuct:ConstantVolume:CooledBeam",
    "OS:AirTerminal:DualDuct:VAV",
    "OS:AirTerminal:SingleDuct:ParallelPIU:Reheat",
    "OS:CoolingTower:SingleSpeed",
    "OS:Coil:Heating:Water:Baseboard",
    "OS:HeatPump:PlantLoop:EIR:Heating",
    "OS:HeatPump:PlantLoop:EIR:Cooling",
    "OS:Coil:Heating:DX:SingleSpeed",
    "OS:ZoneHVAC:PackagedTerminalAirConditioner",
    "OS:Coil:Cooling:DX:TwoSpeed",
    "OS:DistrictHeating:Water",
    "OS:DistrictCooling",
    "OS:ZoneHVAC:TerminalUnit:VariableRefrigerantFlow",
    "OS:AirConditioner:VariableRefrigerantFlow",
    "OS:Coil:Heating:WaterToAirHeatPump:EquationFit",
    "OS:ZoneHVAC:WaterToAirHeatPump",
    "OS:Coil:Cooling:WaterToAirHeatPump:EquationFit",
    "OS:Coil:Heating:DX:VariableSpeed",
    "OS:Coil:Cooling:DX:VariableSpeed",
    "OS:EvaporativeCooler:Direct:ResearchSpecial",
    "OS:EvaporativeFluidCooler:SingleSpeed",
    "OS:Coil:Cooling:CooledBeam",
    "OS:HeatPump:WaterToWater:EquationFit:Heating",
    "OS:HeatPump:WaterToWater:EquationFit:Cooling",
    "OS:ZoneHVAC:EnergyRecoveryVentilator",
    "OS:ZoneHVAC:EnergyRecoveryVentilator:Controller",
    "OS:GroundHeatExchanger:Vertical",
    "OS:Coil:Cooling:DX:VariableRefrigerantFlow",
    "OS:Coil:Heating:DX:VariableRefrigerantFlow",
    "OS:Coil:Heating:DX:VariableSpeed:SpeedData",
    "OS:Coil:Cooling:DX:VariableSpeed:SpeedData",
    "OS:Curve:Linear",
    "OS:Curve:Exponent",
    "OS:Curve:Bicubic",
    "OS:ScheduleTypeLimits",
    "OS:DefaultScheduleSet",
    "OS:WindowMaterial:SimpleGlazingSystem",
    "OS:WindowMaterial:Glazing",
    "OS:WindowMaterial:Gas",
    "OS:SetpointManager:Scheduled",
    "OS:SetpointManager:Scheduled:DualSetpoint",
    "OS:SetpointManager:SingleZone:Reheat",
    "OS:SetpointManager:OutdoorAirReset",
    "OS:Construction:InternalSource",
    "OS:Construction:AirBoundary",
    "OS:Construction:CfactorUndergroundWall",
    "OS:Construction:FfactorGroundFloor",
    "OS:Construction:WindowDataFile",
    "OS:Material:AirGap",
    "OS:Material:RoofVegetation",
    "OS:Material:InfraredTransparent",
)

# Objects in these IDD groups are READ-ONLY in the UI. Their fields hold
# programs, module names or co-simulation endpoints that EnergyPlus executes,
# so a single field edit would run code inside a simulation; and the core
# version/component records are owned by the SDK.
READ_ONLY_GROUPS = {
    "Energy Management System (EMS)": "program",
    "Python Plugin System": "program",
    "External Interface": "program",
    "OpenStudio Core": "sdk",
}


def _optional(value):
    return value.get() if value.is_initialized() else None


def _field(field, index: int) -> dict:
    properties = field.properties()
    kind = properties.type.valueName().removesuffix("Type").lower()
    numeric_default = _optional(properties.numericDefault)
    if isinstance(numeric_default, float) and not math.isfinite(numeric_default):
        numeric_default = None
    choices = [{"value": key.name(), "label": key.name()} for key in field.keys()]
    # OpenStudio leaves required free-text node names blank and assigns them
    # from the loop topology on translation, so a form must not ask for them.
    topology_node = kind == "alpha" and bool(properties.required) and field.name().endswith("Node Name")
    return {
        "id": field.fieldId(),
        "index": index,
        "name": field.name(),
        "type": kind,
        "editable": kind != "handle" and not bool(properties.deprecated) and not topology_node,
        "required": bool(properties.required),
        "units": _optional(properties.units),
        "ip_units": _optional(properties.ipUnits),
        "minimum": _optional(properties.minBoundValue),
        "maximum": _optional(properties.maxBoundValue),
        "default": _optional(properties.stringDefault) or numeric_default,
        "autosizable": bool(properties.autosizable),
        "autocalculatable": bool(properties.autocalculatable),
        "deprecated": bool(properties.deprecated),
        "choices": choices,
        "object_lists": list(properties.objectLists),
        "note": properties.note,
    }


def build_catalog() -> dict:
    sdk_path = os.environ.get("OPENSTUDIO_PYTHON")
    if sdk_path:
        sys.path.insert(0, sdk_path)
    try:
        import openstudio
    except ImportError as exc:
        raise SystemExit(
            "OpenStudio SDK Python bindings are required; set OPENSTUDIO_PYTHON to the SDK Python directory"
        ) from exc

    factory = openstudio.IddFactory.instance()
    idd_file_type = openstudio.IddFileType("OpenStudio")
    by_name = {item.name(): item for item in factory.getObjects(idd_file_type)}
    missing = [name for name in CORE_OBJECT_NAMES if name not in by_name]
    if missing:
        raise SystemExit(f"SDK IDD is missing core catalog objects: {', '.join(missing)}")

    result = {}
    for idd_name in sorted(name for name in by_name if name.startswith("OS:")):
        idd_object = by_name[idd_name]
        read_only = READ_ONLY_GROUPS.get(idd_object.group())
        fields = [_field(field, index) for index, field in enumerate(idd_object.nonextensibleFields())]
        extensible = [
            _field(field, index)
            for index, field in enumerate(idd_object.extensibleGroup())
        ]
        if read_only:
            for field in fields + extensible:
                field["editable"] = False
        result[idd_name.removeprefix("OS:")] = {
            "idd_name": idd_name,
            "label": idd_name.removeprefix("OS:").replace(":", " "),
            "group": idd_object.group(),
            "name_field_index": _optional(idd_object.nameFieldIndex()),
            "minimum_extensible_groups": int(idd_object.properties().numExtensibleGroupsRequired),
            "fields": fields,
            "extensible_group": extensible,
            "reference_lists": list(idd_object.references()),
            "unique": bool(idd_object.properties().unique),
            "core": idd_name in CORE_OBJECT_NAMES,
            "read_only": read_only,
        }
    return {
        "schema_version": 1,
        "source": "OpenStudio SDK OpenStudio IDD",
        "idd_version": factory.getVersion(idd_file_type),
        "objects": result,
    }


#: Field properties whose change an upgrade review must see.
_COMPARED_PROPERTIES = (
    "type", "units", "ip_units", "required", "minimum", "maximum", "default",
    "autosizable", "autocalculatable", "deprecated", "object_lists",
)


def _field_map(item: dict) -> dict:
    fields = {f"fields:{field['name']}": field for field in item["fields"]}
    fields.update({f"extensible:{field['name']}": field for field in item["extensible_group"]})
    return fields


def diff_catalogs(old: dict, new: dict) -> dict:
    """What an OpenStudio/EnergyPlus upgrade changes in the catalog.

    Field IDs are POSITIONAL (A3, N2), so a field inserted by a new IDD shifts
    every later ID onto a different field. `moved_ids` lists each ID that now
    names a different field, because anything stored by ID (UI specs, the
    composition examples) silently changes meaning there.
    """
    old_objects, new_objects = old["objects"], new["objects"]
    changed = {}
    for name in sorted(set(old_objects) & set(new_objects)):
        before, after = old_objects[name], new_objects[name]
        entry = {}
        old_fields, new_fields = _field_map(before), _field_map(after)
        added = sorted(key.split(":", 1)[1] for key in set(new_fields) - set(old_fields))
        removed = sorted(key.split(":", 1)[1] for key in set(old_fields) - set(new_fields))
        if added:
            entry["added_fields"] = added
        if removed:
            entry["removed_fields"] = removed
        moved = []
        for group in ("fields", "extensible_group"):
            old_ids = {field["id"]: field["name"] for field in before[group]}
            new_ids = {field["id"]: field["name"] for field in after[group]}
            moved += [
                {"id": field_id, "was": old_ids[field_id], "now": new_ids.get(field_id)}
                for field_id in sorted(old_ids)
                if old_ids[field_id] != new_ids.get(field_id)
            ]
        if moved:
            entry["moved_ids"] = moved
        properties = {}
        for key in sorted(set(old_fields) & set(new_fields)):
            a, b = old_fields[key], new_fields[key]
            delta = {
                prop: {"was": a.get(prop), "now": b.get(prop)}
                for prop in _COMPARED_PROPERTIES
                if a.get(prop) != b.get(prop)
            }
            old_choices = {choice["value"] for choice in a["choices"]}
            new_choices = {choice["value"] for choice in b["choices"]}
            if old_choices != new_choices:
                delta["choices"] = {
                    "added": sorted(new_choices - old_choices),
                    "removed": sorted(old_choices - new_choices),
                }
            if delta:
                properties[key.split(":", 1)[1]] = delta
        if properties:
            entry["changed_fields"] = properties
        for flag in ("group", "unique", "read_only", "core", "minimum_extensible_groups"):
            if before.get(flag) != after.get(flag):
                entry[flag] = {"was": before.get(flag), "now": after.get(flag)}
        if entry:
            changed[name] = entry
    return {
        "idd_version": {"was": old.get("idd_version"), "now": new.get("idd_version")},
        "added_types": sorted(set(new_objects) - set(old_objects)),
        "removed_types": sorted(set(old_objects) - set(new_objects)),
        "changed_types": changed,
    }


def _stored_references(root: Path) -> dict:
    """Object types and field IDs the repository stores outside the catalog."""
    data = root / "src/btap/ui/data"
    references = {"examples": [], "overlay_types": [], "relationship_types": []}
    examples = json.loads((data / "composition_examples.json").read_text(encoding="utf-8"))
    for index, example in enumerate(examples):
        for section in example["spec"]["sections"]:
            for field_id in section.get("fields", []):
                references["examples"].append((index, section["object_type"], field_id))
    references["overlay_types"] = sorted(
        json.loads((data / "overlays.json").read_text(encoding="utf-8"))
    )
    relationships = json.loads((data / "relationships.json").read_text(encoding="utf-8"))
    references["relationship_types"] = sorted({
        item["owner_type"] for item in relationships["relationships"]
    })
    return references


def upgrade_problems(diff: dict, references: dict) -> list[str]:
    """Stored references an upgrade breaks; each must be fixed by hand."""
    problems = []
    removed = set(diff["removed_types"])
    for index, object_type, field_id in references["examples"]:
        if object_type in removed:
            problems.append(f"composition example {index} uses removed type {object_type}")
            continue
        for move in diff["changed_types"].get(object_type, {}).get("moved_ids", []):
            if move["id"] == field_id:
                problems.append(
                    f"composition example {index}: {object_type} {field_id} was "
                    f"{move['was']!r} and is now {move['now']!r}"
                )
    for kind in ("overlay_types", "relationship_types"):
        for object_type in references[kind]:
            if object_type in removed:
                problems.append(f"{kind.replace('_', ' ')[:-1]} refers to removed type {object_type}")
    return problems


def render_report(diff: dict, problems: list[str]) -> str:
    version = diff["idd_version"]
    lines = [f"# UI catalog upgrade: OpenStudio IDD {version['was']} -> {version['now']}", ""]
    lines.append(f"- Added types: {len(diff['added_types'])}")
    lines.append(f"- Removed types: {len(diff['removed_types'])}")
    lines.append(f"- Changed types: {len(diff['changed_types'])}")
    moved = sum(len(entry.get("moved_ids", [])) for entry in diff["changed_types"].values())
    lines.append(f"- Field IDs that now name a different field: {moved}")
    lines += ["", "## Must fix before merging", ""]
    lines += [f"- {problem}" for problem in problems] or ["- Nothing."]
    for title, names in (("Added types", diff["added_types"]), ("Removed types", diff["removed_types"])):
        if names:
            lines += ["", f"## {title}", ""] + [f"- `{name}`" for name in names]
    if diff["changed_types"]:
        lines += ["", "## Changed types", ""]
        for name, entry in diff["changed_types"].items():
            lines.append(f"### `{name}`")
            for field in entry.get("added_fields", []):
                lines.append(f"- added field: {field}")
            for field in entry.get("removed_fields", []):
                lines.append(f"- removed field: {field}")
            for move in entry.get("moved_ids", []):
                lines.append(f"- ID {move['id']}: was {move['was']!r}, now {move['now']!r}")
            for field, delta in entry.get("changed_fields", {}).items():
                lines.append(f"- {field}: " + "; ".join(
                    f"{prop} {value}" for prop, value in delta.items()
                ))
            for flag in ("group", "unique", "read_only", "core", "minimum_extensible_groups"):
                if flag in entry:
                    lines.append(f"- {flag}: {entry[flag]['was']} -> {entry[flag]['now']}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the committed catalog is stale")
    parser.add_argument(
        "--report", type=Path, metavar="PATH",
        help="write a Markdown report of what the installed SDK changes, and do not "
        "write the catalog; exits 1 when a stored reference breaks",
    )
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    catalog = build_catalog()
    content = json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"
    previous = (
        json.loads(args.output.read_text(encoding="utf-8")) if args.output.exists() else None
    )
    if args.report:
        diff = diff_catalogs(previous or {"objects": {}}, catalog)
        problems = upgrade_problems(diff, _stored_references(ROOT))
        args.report.write_text(render_report(diff, problems), encoding="utf-8")
        print(f"wrote {args.report}: {len(problems)} stored reference(s) to fix")
        return 1 if problems else 0
    if args.check:
        if previous is None or args.output.read_text(encoding="utf-8") != content:
            print(
                f"{args.output} is stale for the installed SDK; run "
                "scripts/generate_ui_catalog.py --report <file> to review the changes, "
                "then scripts/generate_ui_catalog.py",
                file=sys.stderr,
            )
            return 1
        return 0
    if previous is not None:
        diff = diff_catalogs(previous, catalog)
        print(
            f"IDD {diff['idd_version']['was']} -> {diff['idd_version']['now']}: "
            f"{len(diff['added_types'])} added, {len(diff['removed_types'])} removed, "
            f"{len(diff['changed_types'])} changed type(s)"
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
