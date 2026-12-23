#!/usr/bin/env python3
"""Build ``src/btap/modeling/hvac/catalog_icons.py``: one icon per HVAC type.

Icons come from three sources, in this order:

1. the OpenStudio Application's own map (``IconLibrary.cpp``, BSD-3-Clause),
   fetched at the pinned revision below together with its 1x PNGs;
2. ``BORROWED``: an SDK type the application never drew, given the icon of
   the application type it most resembles (a VRF coil uses the DX coil icon);
3. ``GENERATED``: small line-art SVGs authored here for the families the
   application has no picture for at all (setpoint managers, controllers,
   curves, sizing objects, loops, nodes ...).

Every type in the UI catalog's "OpenStudio HVAC" group ends up with an icon;
``tests/modeling/test_model_diagrams.py`` fails when one does not. Refresh
(needs network and ``gh``; ordinary runtime stays offline):

    python3 scripts/build_hvac_icons.py
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import struct
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "src/btap/modeling/hvac/catalog_icons.py"
CATALOG = ROOT / "src/btap/ui/data/catalog.json"

OSAPP_REPO = "openstudiocoalition/OpenStudioApplication"
OSAPP_REVISION = "b37cd5872e02a83050ab04d92e4ed8d507076785"
ICON_LIBRARY = "src/shared_gui_components/IconLibrary.cpp"
IMAGES = "src/openstudio_lib/images"

# Kept from the original extraction: the application leaves this coil unmapped.
EXTRA_APP_MAP = {"OS_Coil_Heating_DX_MultiSpeed": "coil_ht_dx_singlespeed"}

# The application names two images its resources do not contain; use the
# nearest image that exists.
MISSING_APP_IMAGES = {"DXCoolingCoil": "dxcoolingcoil_singlespeed", "water_heater": "water_heater_mixed"}

# Catalog type pattern -> the application type whose icon it borrows.
BORROWED = (
    (r"^AirConditioner:VariableRefrigerantFlow", "OS_AirConditioner_VariableRefrigerantFlow"),
    (r"^AirLoopHVAC:DedicatedOutdoorAirSystem$", "OS_AirLoopHVAC_OutdoorAirSystem"),
    (r"^CentralHeatPumpSystem:Module$", "OS_CentralHeatPumpSystem"),
    (r"^Chiller:Electric", "OS_Chiller_Electric_EIR"),
    (r"^Coil:Cooling:DX(:SingleSpeed:ThermalStorage|:VariableRefrigerantFlow.*)?$",
     "OS_Coil_Cooling_DX_SingleSpeed"),
    (r"^Coil:Heating:DX(:MultiSpeed|:VariableRefrigerantFlow.*)$", "OS_Coil_Heating_DX_SingleSpeed"),
    (r"^Coil:Heating:Electric:MultiStage$", "OS_Coil_Heating_Electric"),
    (r"^CoilSystem:Cooling:Water$", "OS_Coil_Cooling_Water"),
    (r"^CoilSystem:IntegratedHeatPump", "OS_AirLoopHVAC_UnitaryHeatPump_AirToAir"),
    (r"^Coil:WaterHeating:Desuperheater$", "OS_Coil_Heating_Desuperheater"),
    (r"^(Coil:WaterHeating:AirToWaterHeatPump(:Wrapped|:VariableSpeed)?|WaterHeater:HeatPump:WrappedCondenser)$",
     "OS_WaterHeater_HeatPump"),
    (r"^DistrictHeating:Steam$", "OS_DistrictHeating_Water"),
    (r"^HeatExchanger:Desiccant:BalancedFlow$", "OS_HeatExchanger_AirToAir_SensibleAndLatent"),
    (r"^ZoneHVAC:Baseboard:RadiantConvective:Electric$", "OS_ZoneHVAC_Baseboard_Convective_Electric"),
    (r"^ZoneHVAC:Baseboard:RadiantConvective:Water$", "OS_ZoneHVAC_Baseboard_Convective_Water"),
    (r"^ZoneHVAC:LowTemperatureRadiant:Electric$", "OS_ZoneHVAC_LowTemperatureRadiant_ConstantFlow"),
    (r"^Splitter$", "OS_Connector_Splitter"),
    (r"^WaterUse:Equipment:Definition$", "OS_WaterUse_Equipment"),
)

_AIR, _WATER, _HOT, _GREY, _GREEN = "#1b4f72", "#1f77b4", "#a04000", "#555", "#145a32"
_S = 'fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="5"'

# name -> SVG body in a 100 x 100 box.
GENERATED = {
    "btap-setpoint": (
        f'<rect x="38" y="10" width="20" height="58" rx="10" {_S} stroke="{_HOT}"/>'
        f'<circle cx="48" cy="76" r="15" fill="{_HOT}"/>'
        f'<path d="M48 30V70" {_S} stroke="{_HOT}"/>'
        f'<path d="M66 34H88M80 26l8 8-8 8" {_S} stroke="{_AIR}"/>'),
    "btap-availability": (
        f'<circle cx="50" cy="52" r="36" {_S} stroke="{_GREEN}"/>'
        f'<path d="M50 30V52L66 62" {_S} stroke="{_GREEN}"/>'),
    "btap-controller": (
        f'<circle cx="50" cy="50" r="34" {_S} stroke="{_AIR}"/>'
        f'<circle cx="50" cy="50" r="8" fill="{_AIR}"/>'
        f'<path d="M50 50L72 30M50 8V16M50 84V92M8 50H16M84 50H92" {_S} stroke="{_AIR}"/>'),
    "btap-thermostat": (
        f'<rect x="14" y="14" width="72" height="72" rx="12" {_S} stroke="{_GREY}"/>'
        f'<circle cx="50" cy="50" r="22" {_S} stroke="{_HOT}"/>'
        f'<path d="M50 50L62 38" {_S} stroke="{_HOT}"/>'),
    "btap-operation": (
        f'<path d="M16 84H84" {_S} stroke="{_GREY}"/>'
        f'<rect x="20" y="58" width="16" height="20" fill="{_GREEN}"/>'
        f'<rect x="42" y="40" width="16" height="38" fill="{_GREEN}"/>'
        f'<rect x="64" y="20" width="16" height="58" fill="{_GREEN}"/>'),
    "btap-sizing": (
        f'<path d="M14 70H86M14 60V80M86 60V80" {_S} stroke="{_GREY}"/>'
        f'<path d="M20 70l8-6M20 70l8 6M80 70l-8-6M80 70l-8 6" {_S} stroke="{_GREY}"/>'
        f'<rect x="22" y="18" width="56" height="30" {_S} stroke="{_AIR}"/>'),
    "btap-performance": (
        f'<rect x="12" y="16" width="76" height="68" {_S} stroke="{_GREY}"/>'
        f'<path d="M12 38H88M12 61H88M38 16V84M63 16V84" {_S} stroke="{_GREY}"/>'),
    "btap-curve": (
        f'<path d="M14 12V86H90" {_S} stroke="{_GREY}"/>'
        f'<path d="M18 78C40 76 52 60 60 42S76 18 86 16" {_S} stroke="{_HOT}"/>'),
    "btap-list": (
        f'<path d="M36 24H86M36 50H86M36 76H86" {_S} stroke="{_GREY}"/>'
        f'<circle cx="18" cy="24" r="6" fill="{_AIR}"/><circle cx="18" cy="50" r="6" fill="{_AIR}"/>'
        f'<circle cx="18" cy="76" r="6" fill="{_AIR}"/>'),
    "btap-air-loop": (
        f'<rect x="14" y="22" width="72" height="56" rx="14" {_S} stroke="{_AIR}"/>'
        f'<path d="M44 14l10 8-10 8M56 70l-10 8 10 8" {_S} stroke="{_AIR}"/>'),
    "btap-plant-loop": (
        f'<rect x="14" y="22" width="72" height="56" rx="14" {_S} stroke="{_WATER}"/>'
        f'<path d="M44 14l10 8-10 8M56 70l-10 8 10 8" {_S} stroke="{_WATER}"/>'
        f'<path d="M50 36c-8 10-10 14-10 18a10 10 0 0 0 20 0c0-4-2-8-10-18z" fill="{_WATER}"/>'),
    "btap-node": (
        f'<path d="M8 50H92" {_S} stroke="{_GREY}"/>'
        f'<circle cx="50" cy="50" r="13" fill="#fff" stroke="{_AIR}" stroke-width="5"/>'),
    "btap-connection": (
        f'<path d="M24 50H76" {_S} stroke="{_GREY}" stroke-dasharray="8 8"/>'
        f'<circle cx="18" cy="50" r="10" fill="{_AIR}"/><circle cx="82" cy="50" r="10" fill="{_AIR}"/>'),
    "btap-zone-air": (
        f'<path d="M14 86V40L50 14 86 40V86Z" {_S} stroke="{_GREY}"/>'
        f'<path d="M26 54c8-6 14 6 22 0s14 6 22 0M26 70c8-6 14 6 22 0s14 6 22 0" {_S} stroke="{_AIR}"/>'),
    "btap-ideal-loads": (
        f'<path d="M14 86V40L50 14 86 40V86Z" {_S} stroke="{_GREY}"/>'
        f'<path d="M50 40l6 14h14l-11 9 4 15-13-9-13 9 4-15-11-9h14z" fill="{_HOT}"/>'),
    "btap-hvac": (
        f'<rect x="14" y="20" width="72" height="60" rx="8" {_S} stroke="{_GREY}"/>'
        f'<circle cx="50" cy="50" r="16" {_S} stroke="{_GREEN}"/>'
        f'<path d="M50 50l10-8" {_S} stroke="{_GREEN}"/>'),
}

GENERATED_FOR = (
    (r"^SetpointManager:", "btap-setpoint"),
    (r"^(AvailabilityManagerAssignmentList|HVACComponentList|ZoneHVAC:EquipmentList)$", "btap-list"),
    (r"^AvailabilityManager", "btap-availability"),
    (r"^(Controller:|ZoneHVAC:EnergyRecoveryVentilator:Controller$|ZoneControl:ContaminantController$)",
     "btap-controller"),
    (r"^(ThermostatSetpoint:|ZoneControl:)", "btap-thermostat"),
    (r"^PlantEquipmentOperation:", "btap-operation"),
    (r"^(Sizing:|DesignSpecification:|WaterHeater:Sizing$)", "btap-sizing"),
    (r"(SpeedData|StageData|Performance|:CurveFit:|PerformanceDataType\d)", "btap-performance"),
    (r"^(Curve:|Table:)", "btap-curve"),
    (r"^AirLoopHVAC$", "btap-air-loop"),
    (r"^PlantLoop$", "btap-plant-loop"),
    (r"^Node$", "btap-node"),
    (r"^(Connection|PortList)$", "btap-connection"),
    (r"^(ZoneMixing$|ZoneVentilation:)", "btap-zone-air"),
    (r"^ZoneHVAC:IdealLoadsAirSystem$", "btap-ideal-loads"),
    (r"", "btap-hvac"),
)


def idd_value_name(idd_name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", idd_name)


def fetch(path: str, cache: Path | None) -> bytes:
    if cache and (cache / path).exists():
        return (cache / path).read_bytes()
    url = f"https://raw.githubusercontent.com/{OSAPP_REPO}/{OSAPP_REVISION}/{path}"
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (pinned https)
        data = response.read()
    if cache:
        (cache / path).parent.mkdir(parents=True, exist_ok=True)
        (cache / path).write_bytes(data)
    return data


def app_icon_map(source: str) -> dict[str, str]:
    # m_miniIcons follow m_icons in the file; only the full-size map is used.
    full = source.split("m_miniIcons[", 1)[0]
    pairs = re.findall(
        r'm_icons\[openstudio::IddObjectType\(openstudio::IddObjectType::(\w+)\)\.value\(\)\]'
        r'\s*=\s*new QPixmap\(":/images/([^"]+)\.png"\)', full)
    mapping = {idd: MISSING_APP_IMAGES.get(stem, stem) for idd, stem in pairs if idd != "Catchall"}
    return {**mapping, **EXTRA_APP_MAP}


def png_size(data: bytes) -> tuple[int, int]:
    return struct.unpack(">II", data[16:24])


def hvac_types() -> dict[str, str]:
    objects = json.loads(CATALOG.read_text(encoding="utf-8"))["objects"]
    return {name: idd_value_name(entry["idd_name"])
            for name, entry in objects.items() if entry["group"] == "OpenStudio HVAC"}


def build(cache: Path | None) -> str:
    app_map = app_icon_map(fetch(ICON_LIBRARY, cache).decode("utf-8"))
    unknown = {target for _, target in BORROWED} - set(app_map)
    if unknown:
        raise SystemExit(f"BORROWED names application types without icons: {sorted(unknown)}")
    icon_for = dict(app_map)
    for name, idd in sorted(hvac_types().items()):
        if idd in icon_for:
            continue
        borrowed = next((app_map[target] for pattern, target in BORROWED
                         if re.search(pattern, name)), None)
        icon_for[idd] = borrowed or next(icon for pattern, icon in GENERATED_FOR
                                         if re.search(pattern, name))

    data = {}
    for stem in sorted(set(icon_for.values())):
        if stem in GENERATED:
            svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
                   f'{GENERATED[stem]}</svg>')
            uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()
            data[stem] = {"w": 100, "h": 100, "data": uri, "source": "btap"}
            continue
        png = fetch(f"{IMAGES}/{stem}.png", cache)
        width, height = png_size(png)
        uri = "data:image/png;base64," + base64.b64encode(png).decode()
        data[stem] = {"w": width, "h": height, "data": uri, "source": "openstudio-application"}

    lines = [
        '"""GENERATED by scripts/build_hvac_icons.py -- do not edit by hand.',
        "",
        "One icon per HVAC object type. Most are the OpenStudio Application's own",
        f"component icons ({OSAPP_REPO}@{OSAPP_REVISION[:12]}, BSD-3-Clause,",
        "credited in every page that embeds them); the rest are BTAP line art",
        "(``source == 'btap'``) for families the application never drew.",
        '"""',
        "",
        f"OSAPP_REVISION = {json.dumps(OSAPP_REVISION)}",
        "",
        "# IDD object type valueName -> icon stem.",
        "ICON_FOR_IDD = {",
        *(f"    {json.dumps(idd)}: {json.dumps(stem)}," for idd, stem in sorted(icon_for.items())),
        "}",
        "",
        "# icon stem -> {w, h (natural size), data (data-URI), source}.",
        "ICON_DATA = {",
        *(f"    {json.dumps(stem)}: {json.dumps(info)}," for stem, info in data.items()),
        "}",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cache", type=Path, help="reuse/download fetched files here")
    args = parser.parse_args()
    OUTPUT.write_text(build(args.cache), encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
