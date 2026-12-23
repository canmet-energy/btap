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

# Keep this authoring catalog curated. Add exact IDD object names here, then
# review the generated diff rather than deriving UI fields from SDK guesses.
OBJECT_NAMES = (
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
    missing = [name for name in OBJECT_NAMES if name not in by_name]
    if missing:
        raise SystemExit(f"SDK IDD is missing catalog objects: {', '.join(missing)}")

    result = {}
    for idd_name in OBJECT_NAMES:
        idd_object = by_name[idd_name]
        fields = [_field(field, index) for index, field in enumerate(idd_object.nonextensibleFields())]
        extensible = [
            _field(field, index)
            for index, field in enumerate(idd_object.extensibleGroup())
        ]
        result[idd_name.removeprefix("OS:")] = {
            "idd_name": idd_name,
            "label": idd_name.removeprefix("OS:").replace(":", " "),
            "group": idd_object.group(),
            "name_field_index": _optional(idd_object.nameFieldIndex()),
            "minimum_extensible_groups": int(idd_object.properties().numExtensibleGroupsRequired),
            "fields": fields,
            "extensible_group": extensible,
            "reference_lists": list(idd_object.references()),
        }
    return {
        "schema_version": 1,
        "source": "OpenStudio SDK OpenStudio IDD",
        "idd_version": factory.getVersion(idd_file_type),
        "objects": result,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the committed catalog is stale")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    content = json.dumps(build_catalog(), indent=2, ensure_ascii=False) + "\n"
    if args.check:
        if not args.output.exists() or args.output.read_text(encoding="utf-8") != content:
            print(f"{args.output} is stale; run scripts/generate_ui_catalog.py", file=sys.stderr)
            return 1
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
