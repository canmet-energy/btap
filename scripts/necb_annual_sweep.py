#!/usr/bin/env python3
"""Annual NECB sweep of every catalogue HVAC system (#422).

A heavy job: one annual EnergyPlus run per system per round. It is a
builder-realism check, not a compliance run: each system is built as a
proposed design on an NECB 2020 version of the 5-zone office fixture.

Per system:

- NECB 2020 space types, loads and lighting, and the NECB-A thermostat
  schedules. The fixture's ASHRAE prototype thermostats are removed first:
  their winter design day is a constant 21 C, so sizing never saw the
  morning recovery from the night setback. NECB-A has no design-day profile,
  so sizing uses the weekday profile, setback included.
- The NECB 2020 reference envelope at the site's HDD, and Kiva for every
  ground floor Kiva accepts. A floor with no exposed perimeter (the core)
  stays on simple ground.
- The system, one unit per zone for single-zone rows (D-101's on-ramp rule).
  Heating-only, cooling-only and ventilation-only rows get an unreachable
  setpoint on the side they do not serve.
- A sizing run, NECB 2020 minimum efficiencies on the sized equipment
  (each VAV fan keeps its own part-load curve, and a typed catalogue boiler,
  the condensing plant's, its own efficiency, curve and flow mode, below),
  and an annual run.
- The 8.4.1.2.(5) rule, applied to this one building: any zone over
  `LIMIT_H` occupied unmet heating or cooling hours has its zone sizing
  factor raised by `STEP` and the system is rebuilt, resized and rerun, at
  most `ROUNDS` times. Compliance judges unmet hours after that iteration, so
  the row reports both the first run's hours (`raw_*`) and the final ones.
  Cooling uses the heating limit here because there is no reference
  building to take 8.4.1.2.(4)'s allowance from.

Usage, from the repository root::

    PYTHONPATH=src python3 scripts/necb_annual_sweep.py --out /tmp/sweep
    PYTHONPATH=src python3 scripts/necb_annual_sweep.py --out /tmp/sweep \
        --id vav-hw-hwbb-gasboiler-scrollchiller --workers 1
    # every supported plant pair, first round only, keep only problem runs
    PYTHONPATH=src python3 scripts/necb_annual_sweep.py --out /tmp/pairs \
        --pairs --check --keep failures

`--workers` defaults to what the machine can take now (free CPUs less the
load average, capped by available memory; `BTAP_SWEEP_WORKERS` overrides).
`--pairs` sweeps the plant-pair substitutions `simulate_plant_pairs.py`
sizes (2622) instead of the catalogue rows, each built as that sweep builds
it; `--id` then takes pair ids (`base|plant_kind=plant`). The pairs run
`PAIR_ROUNDS` (0) capacity rounds unless told otherwise. `--rounds` caps
the capacity-increase rounds, `--keep failures` deletes the run folder of a
clean row within the limit, and `--limit N` takes the first N. `--id`,
`--limit` and a non-default `--rounds` are for one-off runs: `--check` and
`--record` refuse them.

`--record` re-runs the whole catalogue and writes the committed verdict,
`tests/fixtures/annual_sweep_status.json`; `--check` re-runs it and fails
when a row's `status` or `raw_status` (its first round's) differs, or a row
appears or disappears. Unmet hours are recorded and printed, never gated:
they move with most modelling changes. A row still over the limit after the
capacity increase is tagged with its `known_cause` — a two-pipe changeover
(D-131), one shared unit over dissimilar zones (D-101), or direct evaporative
cooling over only in cooling, or VRF terminals without a backup coil over only
in heating (#449) — and the run prints any over-limit row
WITHOUT one. Shared units have their control zone elected after sizing, as the
on-ramp does.

`--location` picks the CWEC 2020 weather, one location per NECB climate zone
(`LOCATIONS`, #449); Toronto is the default. Each location has its own
committed verdict (`verdict_path`), and `--check`/`--record` take it. The
dispatch-only `annual-sweep` CI job runs `--check` at every location.

`--options` sweeps `OPTION_CASES`: a catalogue row built with an option a
row does not carry, one case per family that accepts it (#227). Today the
option is central energy recovery (`needs_erv`), which any family with an
outdoor-air stream accepts; without these cases the option was built only by
unit tests and never simulated. `--id` then takes case ids (`row+needs_erv`).
Its verdict is `annual_option_sweep_status[_<location>].json`; the
`annual-sweep` matrix checks it at Toronto and Yellowknife, where frost
control acts.

With `--pairs`, `--check`/`--record` use the pair sweep's own verdict,
`tests/fixtures/annual_pair_sweep_status.json` for Toronto (#450). The
`annual-sweep` matrix checks it at Toronto only: the six-location run found
the same verdict at every location, so the other five would buy nothing for
about 40 minutes each.

Each EnergyPlus run takes an engine slot where the job limits are on (#314).
Results go to `<out>/results.json`, one row per system.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sqlite3
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "src/btap/modeling/hvac/data/5ZoneNoHVAC.osm"
WEATHER = REPO / "tests/fixtures/weather"
#: One CWEC 2020 location per NECB climate zone (#449). Toronto is the
#: committed gate the sizing sweeps share; the others find what only another
#: climate exercises (deep cold, a mild marine winter). Each has its own
#: committed verdict, `verdict_path(name)`.
#: Their weather sits in `weather/climates/`, out of the CLI's `--city`
#: search, which reads only the top level of `tests/fixtures/weather/`.
LOCATIONS = {
    "vancouver": ("4", "climates/CAN_BC_Vancouver.Intl.AP.718920_CWEC2020"),
    "toronto": ("5", "CAN_ON_Toronto.Intl.AP.716240_CWEC2020"),
    "montreal": ("6", "climates/CAN_QC_Montreal-Trudeau.Intl.AP.716270_CWEC2020"),
    "edmonton": ("7A", "climates/CAN_AB_Edmonton.Intl.AP.711230_CWEC2020"),
    "fort-mcmurray": ("7B", "climates/CAN_AB_Fort.Mcmurray.AP.716890_CWEC2020"),
    "yellowknife": ("8", "climates/CAN_NT_Yellowknife.AP.719360_CWEC2020"),
}
DEFAULT_LOCATION = "toronto"
_LOCATION = os.environ.get("BTAP_SWEEP_LOCATION", DEFAULT_LOCATION)
EPW = WEATHER / f"{LOCATIONS[_LOCATION][1]}.epw"
DDY = WEATHER / f"{LOCATIONS[_LOCATION][1]}.ddy"
CODE = "necb2020"
SPACE_MAP = {
    "Story 1 Core Space": ["Space Function", "Office open plan"],
    "Story 1 East Perimeter Space": ["Space Function", "Office open plan"],
    "Story 1 North Perimeter Space": ["Space Function", "Office open plan"],
    "Story 1 South Perimeter Space": ["Space Function", "Office open plan"],
    "Story 1 West Perimeter Space": ["Space Function", "Office open plan"],
}
LIMIT_H = 100.0
STEP = 1.25
ROUNDS = 3
#: The pair sweep's capacity rounds. It gates only whether each pair runs a
#: year cleanly (`GATED`), which the first round decides; a fourfold run of
#: 2622 pairs would buy unmet hours that are never gated (#450).
PAIR_ROUNDS = 0
#: `--options`: a catalogue row plus an option no row of its family carries,
#: one case per family that accepts central energy recovery (#227). A family
#: with a named ERV row gets a DIFFERENT row here, so the lane widens what is
#: simulated rather than repeating the named row; `doas_pthp` has no other
#: row, so its named row is its only case. `crah` has outdoor air only
#: with `ventilation`. Two composites, because their options are routed to
#: the parts (`builder._route_composite_config`).
ERV = {"needs_erv": True}
OPTION_CASES = {f"{row}+needs_erv": (row, options) for row, options in (
    ("doas-pcb-elec-elecbb-acscrollchiller", ERV),
    ("doas-vrf-elec", ERV),
    ("doas-wshp-elec-gasboiler-tower", ERV),
    ("crah-acscrollchiller", {**ERV, "ventilation": True}),
    ("doas-untempered", ERV),
    ("ddvav-hw-gasboiler-scrollchiller", ERV),
    ("doas-ptac-ashp-elecsupp-elecbb", ERV),
    ("doas-vrf-ashp-elecsupp", ERV),
    ("doas-fc4-hw-chw-gshp-elecboiler", ERV),
    ("evap", ERV),
    ("mau-fc4-gas-chw-gasboiler-scrollchiller", ERV),
    ("furnace-gas", ERV),
    ("mau-ptac-elec-elecbb", ERV),
    ("psz-hw-hwbb-gasboiler", ERV),
    ("vav-elec-elecbb-scrollchiller", ERV),
)}
SEVERE = re.compile(r"\*\*\s+Severe\s+\*\*")
FATAL = re.compile(r"\*\*\s+Fatal\s+\*\*")


def use_location(name):
    """Point the sweep at one of LOCATIONS. Workers are SPAWNED and re-import
    this module, so the choice travels in the environment, not a global."""
    global EPW, DDY
    os.environ["BTAP_SWEEP_LOCATION"] = name
    EPW = WEATHER / f"{LOCATIONS[name][1]}.epw"
    DDY = WEATHER / f"{LOCATIONS[name][1]}.ddy"


def verdict_path(name, pairs=False, options=False):
    """Toronto keeps the original verdict file; each other location has its
    own. The plant-pair sweep (`pairs`, #450) and the option sweep
    (`options`, #227) have their own beside them."""
    stem = ("annual_pair_sweep_status" if pairs
            else "annual_option_sweep_status" if options
            else "annual_sweep_status")
    if name == DEFAULT_LOCATION:
        return REPO / f"tests/fixtures/{stem}.json"
    return REPO / f"tests/fixtures/{stem}_{name}.json"


def prepare(system_id, audit, zone_factors=None, pair=None, options=None):
    import openstudio

    import btap.modeling as modeling
    from btap.codes import resolve
    from btap.codes.necb import lighting, loads
    from btap.codes.necb.envelope import hdd18, reference_envelope
    from btap.codes.necb.path import onramp_hvac_config
    from btap.simulation import runner

    ruleset = resolve(CODE)
    model = openstudio.osversion.VersionTranslator().loadModel(
        openstudio.path(str(FIXTURE))).get()
    runner.attach_weather(model, epw=str(EPW), ddy=str(DDY))
    for zone in model.getThermalZones():
        zone.resetThermostatSetpointDualSetpoint()
    loads.Apply._assign_space_types(model, SPACE_MAP, ruleset, audit=audit)
    loads.Apply._apply_loads(model, ruleset, audit=audit)
    lighting.ApplyLights._apply_lights(model, ruleset, audit=audit)
    hdd = hdd18(model, edition=ruleset.edition)
    reference_envelope(model, code=CODE, hdd=hdd, audit=audit)
    kiva = ground_with_kiva(model)
    with _pair_catalogue(pair):
        config = onramp_hvac_config(system_id)
        if options:
            config = {**(config or {}), **options}
        zones = sorted(model.getThermalZones(), key=lambda z: z.nameString())
        modeling.build_system(model, system_id, zones, config=config)
        changeover = restrict_thermostats(model, system_id)
    for zone in model.getThermalZones():
        for side, factor in (zone_factors or {}).get(zone.nameString().upper(), {}).items():
            getattr(zone.sizingZone(), f"setZone{side.title()}SizingFactor")(factor)
    return model, hdd, config, changeover, kiva


def _pair_catalogue(pair):
    """The pair's systems.json for the build, as the plant-pair sizing sweep
    builds it (`tests/necb/plant_pair_support.py`); a plain row needs none."""
    import contextlib

    if pair is None:
        return contextlib.nullcontext()
    import sys
    sys.path.insert(0, str(REPO))
    from tests.necb import plant_pair_support as pps
    return pps.catalogue(pps.document_with(pair))


def ground_with_kiva(model):
    """Kiva for each ground floor it accepts; returns the floors converted."""
    from btap.modeling.envelope.foundations import create_kiva_foundation

    converted = []
    for surface in sorted(model.getSurfaces(), key=lambda s: s.nameString()):
        if (surface.surfaceType() == "Floor"
                and surface.outsideBoundaryCondition() == "Ground"):
            if create_kiva_foundation(model, surface)["created"]:
                converted.append(surface.nameString())
    return converted


#: A setpoint the system cannot reach, for the side it does not provide.
OFF = {"heating": -50.0, "cooling": 50.0}


def restrict_thermostats(model, system_id):
    """Heating-only rows get no reachable cooling setpoint, cooling-only rows
    no reachable heating setpoint, ventilation-only rows neither, so a zone is
    never counted unmet for a service its system does not provide."""
    import openstudio

    from btap.modeling.hvac import catalog, taxonomy

    changeover = taxonomy.facets(catalog.row_for(system_id))["changeover"]
    off = {"heating_only": ("cooling",), "cooling_only": ("heating",),
           "ventilation_only": ("heating", "cooling")}.get(changeover, ())
    if not off:
        return changeover
    constant = {}
    for side in off:
        sch = openstudio.model.ScheduleConstant(model)
        sch.setName(f"sweep {side} off")
        sch.setValue(OFF[side])
        constant[side] = sch
    for zone in model.getThermalZones():
        old = zone.thermostatSetpointDualSetpoint()
        new = openstudio.model.ThermostatSetpointDualSetpoint(model)
        new.setName(f"{zone.nameString()} {changeover} thermostat")
        for side in ("heating", "cooling"):
            get = getattr(old.get(), f"{side}SetpointTemperatureSchedule")() \
                if old.is_initialized() else None
            sch = constant.get(side) or (get.get() if get and get.is_initialized() else None)
            if sch is not None:
                getattr(new, f"set{side.title()}SetpointTemperatureSchedule")(sch)
        zone.setThermostatSetpointDualSetpoint(new)
    return changeover


def metrics(sql_path):
    c = sqlite3.connect(str(sql_path))

    def tab(report, table, row, col):
        r = c.execute(
            "select Value from TabularDataWithStrings where ReportName=? and "
            "TableName=? and RowName=? and ColumnName=?",
            (report, table, row, col)).fetchone()
        try:
            return float(r[0])
        except (TypeError, ValueError):
            return None

    out = {
        "site_gj": tab("AnnualBuildingUtilityPerformanceSummary",
                       "Site and Source Energy", "Total Site Energy", "Total Energy"),
        "unmet_heat_occ_h": tab("SystemSummary", "Time Setpoint Not Met",
                                "Facility", "During Occupied Heating"),
        "unmet_cool_occ_h": tab("SystemSummary", "Time Setpoint Not Met",
                                "Facility", "During Occupied Cooling"),
    }
    zones = c.execute(
        "select RowName, ColumnName, Value from TabularDataWithStrings where "
        "ReportName='SystemSummary' and TableName='Time Setpoint Not Met' and "
        "RowName!='Facility' and ColumnName in "
        "('During Occupied Heating','During Occupied Cooling')").fetchall()
    worst = {}
    per_zone = {}
    for zone, col, value in zones:
        per_zone.setdefault(zone, {})["heating" if "Heating" in col else "cooling"] = float(value)
        key = "worst_zone_heat_h" if "Heating" in col else "worst_zone_cool_h"
        v = float(value)
        if v >= worst.get(key, (-1, ""))[0]:
            worst[key] = (v, zone)
    for key, (v, zone) in worst.items():
        out[key] = v
        out[key[:-2] + "_zone"] = zone
    for use in ("Heating", "Cooling", "Fans", "Pumps"):
        total = 0.0
        for (v,) in c.execute(
                "select Value from TabularDataWithStrings where "
                "ReportName='AnnualBuildingUtilityPerformanceSummary' and "
                "TableName='End Uses' and RowName=? and ColumnName in "
                "('Electricity','Natural Gas','District Heating Water',"
                "'District Cooling')", (use,)):
            try:
                total += float(v)
            except ValueError:
                pass
        out[f"{use.lower()}_gj"] = round(total, 2)
    out["zone_unmet_h"] = per_zone
    return out


def err_counts(err_path):
    text = err_path.read_text(errors="replace") if err_path.exists() else ""
    tail = re.search(r"Completed Successfully-- (\d+) Warning; (\d+) Severe", text)
    first = next((line.strip()[:300] for line in text.splitlines()
                  if SEVERE.search(line) or FATAL.search(line)), None)
    return {"severe": len(SEVERE.findall(text)), "fatal": len(FATAL.findall(text)),
            "warnings": int(tail.group(1)) if tail else None,
            "completed": tail is not None, "first_error": first}


def run_once(system_id, work, zone_factors, pair=None, options=None):
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    from btap.simulation import runner

    row = {}
    audit = AuditLog()
    model, hdd, config, changeover, kiva = prepare(system_id, audit, zone_factors, pair,
                                                   options)
    row.update(hdd=hdd, changeover=changeover, per_zone=bool(config),
               air_loops=len(model.getAirLoopHVACs()),
               plant_loops=len(model.getPlantLoops()), kiva_floors=len(kiva))
    sizing = model.getSizingParameters()
    row["global_sizing"] = {"heating": sizing.heatingSizingFactor(),
                            "cooling": sizing.coolingSizingFactor()}
    runner.run_energyplus(model, str(work / "sizing"), sizing_only=True)
    # The on-ramp elects a shared unit's control zone after the proposed
    # sizing run (D-101, #424); the sweep builds the same way, so it does too.
    import btap.modeling as modeling
    row["shared_units"] = len(modeling.elect_control_zones(model, audit=audit))
    row["evaporative_cooling"] = len(model.getEvaporativeCoolerDirectResearchSpecials())
    row["vrf_terminals_without_backup"] = sum(
        not t.supplementalHeatingCoil().is_initialized()
        for t in model.getZoneHVACTerminalUnitVariableRefrigerantFlows())
    with own_fan_curves(model), own_boiler_performance(model):
        hvac.efficiency.apply(model, code=CODE, audit=audit)
    row["efficiency_decisions"] = sum(
        1 for e in audit.entries if e.get("step") == "efficiency"
        and e.get("level") == "decision")
    row["efficiency_warnings"] = sum(
        1 for e in audit.entries if e.get("step") == "efficiency"
        and e.get("level") == "warning")
    try:
        run_dir = Path(runner.run_energyplus(model, str(work / "annual")))
    except Exception as error:                                # noqa: BLE001
        row["run_exception"] = f"{type(error).__name__}: {error}"[:300]
        run_dir = next((p.parent for p in (work / "annual").rglob("eplusout.err")),
                       work / "annual")
    row.update(err_counts(run_dir / "eplusout.err"))
    sql = run_dir / "eplusout.sql"
    if row.get("completed") and sql.exists():
        row.update(metrics(sql))
    row["status"] = ("ok" if row.get("completed") and not row["severe"]
                     and not row["fatal"] else "simulation_error")
    return row


#: `FanVariableVolume` part-load fields the NECB efficiency pass overwrites
#: with the 8.4.x.17 REFERENCE fan curve.
_FAN_CURVE_FIELDS = ("fanPowerMinimumFlowRateInputMethod", "fanPowerMinimumFlowFraction",
                     *(f"fanPowerCoefficient{i}" for i in range(1, 6)))


@contextlib.contextmanager
def own_fan_curves(model):
    """Keep each VAV fan's part-load curve across the NECB efficiency pass (#426).

    8.4.x.17 says how to model the REFERENCE building's fans: below a flow
    fraction D a fan draws E of its rated power (68% below 47% flow, or 50%
    below 35%). The sweep builds catalogue systems as proposed designs, and a
    proposed keeps the curve it was built with. Under the reference curve the
    fan-powered (PFP) rows, whose boxes take 3-8% primary air, ran 9.5-10.7 K
    of fan heat and about 6x the fan energy; a VAV reheat row ran 7.7x."""
    saved = {str(f.handle()): {name: _optional_value(getattr(f, name)())
                               for name in _FAN_CURVE_FIELDS}
             for f in model.getFanVariableVolumes()}
    try:
        yield
    finally:
        for fan in model.getFanVariableVolumes():
            for name, value in saved.get(str(fan.handle()), {}).items():
                if value is not None:
                    getattr(fan, "set" + name[0].upper() + name[1:])(value)


#: The boiler fields a catalogue plant DECLARES for a typed boiler (D-120,
#: D-137) and the NECB efficiency pass overwrites with the reference's.
_BOILER_FIELDS = ("nominalThermalEfficiency", "efficiencyCurveTemperatureEvaluationVariable",
                  "normalizedBoilerEfficiencyCurve", "boilerFlowMode")


@contextlib.contextmanager
def own_boiler_performance(model):
    """Keep a typed catalogue boiler's own performance across the NECB
    efficiency pass (#429), as `own_fan_curves` does for fans.

    The pass gives every boiler the edition's minimum efficiency, its part-load
    curve and constant flow: the REFERENCE's boiler. A condensing plant
    (`btap_boiler_type`) declares its own 0.94 efficiency, return-temperature
    curve and variable flow; under the pass it ran a seasonal efficiency of
    about 0.6 and 29-47 % more gas. A boiler with no declared type keeps the
    pass's values, as before: the catalogue states no performance for it."""
    from btap.modeling.hvac.systems.plant_loops import BOILER_TYPE_FEATURE

    def typed(boiler):
        if not boiler.hasAdditionalProperties():
            return False
        feature = boiler.additionalProperties().getFeatureAsString(BOILER_TYPE_FEATURE)
        return feature.is_initialized() and bool(feature.get())

    saved = {str(b.handle()): {name: _optional_value(getattr(b, name)())
                               for name in _BOILER_FIELDS}
             for b in model.getBoilerHotWaters() if typed(b)}
    try:
        yield
    finally:
        for boiler in model.getBoilerHotWaters():
            for name, value in saved.get(str(boiler.handle()), {}).items():
                if value is not None:
                    getattr(boiler, "set" + name[0].upper() + name[1:])(value)


def _optional_value(value):
    if hasattr(value, "is_initialized"):
        return value.get() if value.is_initialized() else None
    return value


def next_factors(row, factors, global_factors):
    """8.4.1.2.(5) for one building: each zone over LIMIT_H for a mode gets
    that mode's zone sizing factor raised by STEP. Returns None when no zone
    fails."""
    failing = {zone: [m for m, h in hours.items() if h > LIMIT_H]
               for zone, hours in (row.get("zone_unmet_h") or {}).items()}
    failing = {zone: modes for zone, modes in failing.items() if modes}
    if not failing:
        return None
    raised = json.loads(json.dumps(factors))
    for zone, modes in failing.items():
        for mode in modes:
            current = raised.get(zone.upper(), {}).get(mode, global_factors[mode])
            raised.setdefault(zone.upper(), {})[mode] = round(current * STEP, 4)
    return raised


#: Configurations that cannot hold every zone of the fixture, whatever the
#: capacity: a cause recorded for each row over the limit, so a row over it
#: WITHOUT one stands out (#424).
KNOWN_CAUSES = {
    "seasonal": "two-pipe: one mode at a time (D-131)",
    "shared": "one shared unit, one thermostat for dissimilar zones (D-101)",
    "evaporative": "an evaporative cooler cannot meet every design day (#449)",
    "vrf_no_backup": "VRF terminals with no backup below the outdoor unit's -25 C "
                     "cutoff; the terminal_backup option adds one (#449)",
}


def over_limit(row):
    """True when any zone ends over LIMIT_H for either mode."""
    return any(hours > LIMIT_H for zone in (row.get("zone_unmet_h") or {}).values()
               for hours in zone.values())


def known_cause(row):
    """Why a row over the limit is expected to stay there, or None."""
    if row.get("changeover") == "seasonal":
        return KNOWN_CAUSES["seasonal"]
    if row.get("shared_units"):
        return KNOWN_CAUSES["shared"]
    # Only cooling is over: a larger evaporative cooler still cannot cool past
    # the outdoor wet bulb, so the capacity increase cannot fix it (#449).
    over = {mode for zone in (row.get("zone_unmet_h") or {}).values()
            for mode, hours in zone.items() if hours > LIMIT_H}
    if row.get("evaporative_cooling") and over == {"cooling"}:
        return KNOWN_CAUSES["evaporative"]
    if row.get("vrf_terminals_without_backup") and over == {"heating"}:
        return KNOWN_CAUSES["vrf_no_backup"]
    return None


def one(task, out_root, rounds=ROUNDS, keep="all"):
    """`task` is a catalogue id, a plant pair dict (`--pairs`) or an
    `OPTION_CASES` id (`--options`)."""
    import shutil

    pair = task if isinstance(task, dict) else None
    options = None
    if pair:
        system_id, name = pair["base"], pair["id"]
    elif task in OPTION_CASES:
        (system_id, options), name = OPTION_CASES[task], task
    else:
        system_id = name = task
    row = _one(system_id, out_root, rounds, pair, name, options)
    if keep == "failures" and row.get("status") == "ok" and not row.get("over_limit"):
        shutil.rmtree(Path(out_root) / re.sub(r"[^A-Za-z0-9._-]+", "_", name),
                      ignore_errors=True)
    return row


def _one(system_id, out_root, rounds, pair, name, options=None):
    started = time.time()
    row = {"id": name}
    if pair:
        row.update(base=pair["base"], substitution=pair["substitution"])
    if options:
        row.update(base=system_id, options=options)
    work = Path(out_root) / re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    try:
        factors, history = {}, []
        for index in range(rounds + 1):
            result = run_once(system_id, work / f"round{index}", factors, pair, options)
            history.append({"factors": factors, "status": result["status"],
                            "severe": result.get("severe"),
                            "unmet_heat_occ_h": result.get("unmet_heat_occ_h"),
                            "unmet_cool_occ_h": result.get("unmet_cool_occ_h")})
            if index == 0:
                # A Severe that appears only once capacity is raised is a
                # finding in itself, so the first round's state is kept.
                row["raw_status"] = result["status"]
                row["raw_unmet_heat_occ_h"] = result.get("unmet_heat_occ_h")
                row["raw_unmet_cool_occ_h"] = result.get("unmet_cool_occ_h")
            if result["status"] != "ok" or index == rounds:
                break
            raised = next_factors(result, factors, result["global_sizing"])
            if raised is None:
                break
            factors = raised
        row.update(result)
        row["over_limit"] = over_limit(row)
        row["known_cause"] = known_cause(row) if row["over_limit"] else None
        row["capacity_rounds"] = len(history) - 1
        row["capacity_history"] = history
    except Exception as error:                                # noqa: BLE001
        row.update(status="build_error",
                   detail=f"{type(error).__name__}: {error}"[:400],
                   traceback=traceback.format_exc()[-800:])
    row["seconds"] = round(time.time() - started, 1)
    return row


#: The committed Toronto verdict; `verdict_path` names each location's.
VERDICT = verdict_path(DEFAULT_LOCATION)
#: Gated per row: a run that stops completing cleanly fails the check.
GATED = ("status", "raw_status")
#: Recorded for reading, never gated: they move with most modelling changes.
REPORTED = ("severe", "fatal", "capacity_rounds", "raw_unmet_heat_occ_h",
            "raw_unmet_cool_occ_h", "unmet_heat_occ_h", "unmet_cool_occ_h",
            "over_limit", "known_cause")


def verdict(rows, rounds=ROUNDS):
    import datetime
    import subprocess

    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO,
                              capture_output=True, text=True).stdout.strip()
    return {
        "provenance": {
            "script": "scripts/necb_annual_sweep.py", "code": CODE,
            "location": os.environ.get("BTAP_SWEEP_LOCATION", DEFAULT_LOCATION),
            "epw": EPW.name, "ddy": DDY.name, "limit_h": LIMIT_H,
            "step": STEP, "rounds": rounds, "source_revision": revision,
            "generated_utc": datetime.datetime.now(datetime.timezone.utc)
            .isoformat(timespec="seconds"),
        },
        "systems": [{"id": row["id"],
                     **{key: row.get(key) for key in GATED + REPORTED}}
                    for row in sorted(rows, key=lambda r: r["id"])],
    }


def compare(committed, rows):
    """The check's findings: a gated field that differs, or a row present on
    one side only. Unmet hours are printed by the caller, never gated."""
    old = {row["id"]: row for row in committed["systems"]}
    new = {row["id"]: row for row in rows}
    problems = [f"{name}: not in the committed verdict" for name in sorted(new.keys() - old.keys())]
    problems += [f"{name}: in the committed verdict but not run"
                 for name in sorted(old.keys() - new.keys())]
    for name in sorted(old.keys() & new.keys()):
        for key in GATED:
            if old[name].get(key) != new[name].get(key):
                problems.append(f"{name}: {key} {old[name].get(key)} -> "
                                f"{new[name].get(key)}")
    return problems


def main():
    import tempfile

    ap = argparse.ArgumentParser()
    ap.add_argument("--id", action="append")
    ap.add_argument("--workers", type=int, default=None,
                    help="default: sized from the free CPUs and memory, or "
                         "BTAP_SWEEP_WORKERS")
    ap.add_argument("--out", help="run directory (default: a temporary one)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="re-run every system and diff the gated fields "
                           "against the committed verdict; writes nothing")
    mode.add_argument("--record", action="store_true",
                      help="re-run every system and write the committed verdict")
    lane = ap.add_mutually_exclusive_group()
    lane.add_argument("--pairs", action="store_true",
                      help="the supported plant pairs (simulate_plant_pairs.py's "
                           "set) instead of the catalogue rows")
    lane.add_argument("--options", action="store_true",
                      help="OPTION_CASES: catalogue rows built with an option "
                           "(#227) instead of the catalogue rows")
    ap.add_argument("--rounds", type=int, default=None,
                    help=f"capacity-increase rounds (default {ROUNDS}, "
                         f"{PAIR_ROUNDS} with --pairs)")
    ap.add_argument("--keep", choices=("all", "failures"), default="all",
                    help="run folders to keep: all, or only rows not clean "
                         "or over the limit")
    ap.add_argument("--limit", type=int, help="first N tasks only (smoke)")
    ap.add_argument("--location", choices=sorted(LOCATIONS), default=DEFAULT_LOCATION,
                    help="CWEC 2020 weather (one per NECB climate zone); each "
                         "location has its own committed verdict")
    args = ap.parse_args()
    use_location(args.location)
    verdict_file = verdict_path(args.location, pairs=args.pairs, options=args.options)
    default_rounds = PAIR_ROUNDS if args.pairs else ROUNDS
    if args.workers is None:
        import sys
        sys.path.insert(0, str(REPO))
        from scripts._simulation_batch import ANNUAL_WORKER_GB, default_workers
        args.workers = default_workers(ANNUAL_WORKER_GB)
    if (args.check or args.record) and (args.id or args.limit
                                        or args.rounds not in (None, default_rounds)):
        ap.error("--check and --record run the whole catalogue (or every "
                 "pair) as recorded; drop --id, --limit and --rounds")
    if args.rounds is None:
        args.rounds = default_rounds
    if args.check and not verdict_file.is_file():
        ap.error(f"no committed verdict to check against: "
                 f"{verdict_file.relative_to(REPO)} (record it with --record)")
    if args.pairs:
        import importlib.util
        import sys
        sys.path.insert(0, str(REPO))
        spec = importlib.util.spec_from_file_location(
            "simulate_plant_pairs", REPO / "scripts/simulate_plant_pairs.py")
        plant_pairs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plant_pairs)
        ids = plant_pairs.pairs_to_size()
        if args.id:
            ids = [p for p in ids if p["id"] in args.id]
    elif args.options:
        ids = [case for case in OPTION_CASES if not args.id or case in args.id]
    else:
        catalogue = json.loads((REPO / "tests/fixtures/system_simulation_status.json")
                               .read_text())["systems"]
        ids = args.id or [r["id"] for r in catalogue]
    ids = ids[:args.limit] if args.limit else ids
    out = Path(args.out or tempfile.mkdtemp(prefix="necb-annual-sweep-"))
    out.mkdir(parents=True, exist_ok=True)
    print(f"runs in {out}, {args.workers} worker(s)", flush=True)
    rows = []
    with ProcessPoolExecutor(max_workers=args.workers,
                             mp_context=get_context("spawn")) as pool:
        n = len(ids)
        for i, row in enumerate(pool.map(one, ids, [str(out / "runs")] * n,
                                          [args.rounds] * n, [args.keep] * n), 1):
            rows.append(row)
            print(f"[{i:3d}/{len(ids)}] {row['status']:16s} {row['seconds']:6.1f}s "
                  f"{row['id']}  heat={row.get('raw_unmet_heat_occ_h')}"
                  f"->{row.get('unmet_heat_occ_h')} "
                  f"cool={row.get('raw_unmet_cool_occ_h')}"
                  f"->{row.get('unmet_cool_occ_h')} "
                  f"rounds={row.get('capacity_rounds')}", flush=True)
            (out / "results.json").write_text(json.dumps(rows, indent=1))
    unexplained = sorted(row["id"] for row in rows
                         if row.get("over_limit") and not row.get("known_cause"))
    print(f"over {LIMIT_H:g} h after the capacity increase: "
          f"{sum(1 for row in rows if row.get('over_limit'))}, "
          f"of which without a known cause: {len(unexplained)} {unexplained}")
    if args.record:
        verdict_file.write_text(json.dumps(verdict(rows, args.rounds), indent=2) + "\n")
        print(f"wrote {verdict_file.relative_to(REPO)}")
    if args.check:
        problems = compare(json.loads(verdict_file.read_text()), rows)
        for problem in problems:
            print(f"CHANGED {problem}")
        print(f"annual sweep: {len(rows)} systems, {len(problems)} gated change(s)")
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    import btap
    print(f"btap from {btap.__file__}", flush=True)
    raise SystemExit(main())
