"""Ground-source heat-pump plants and the ground loop they share (D-117, #290).

Ported from the canmet-energy/campus measure ``add_gshp_with_backup``
(src/resources/buildings/measures/add_gshp_with_backup/measure.py, commit
0617f762), with the maintainer's permission (phylroy, 2026-11-30). What came
across, and what did not:

- CARRIED: the 40% propylene-glycol ground loop held to -10 C (its EnergyPlus
  property limit) with a 40 C ceiling; the variable-speed, intermittent pump
  at the campus head; ``GroundHeatExchangerVertical`` with the campus pipe,
  grout and soil properties; the Kusuda-Achenbach undisturbed ground model and
  a scheduled loop setpoint at the mean ground temperature; one ground loop
  for EVERY heat pump of the plant (campus ``_add_ground_loop`` takes a list);
  the chilled-water heat pump under a cooling-load scheme
  (campus ``_add_cooling_loop``).
- CHANGED, dispatch: campus's heat pump LEADING a backup boiler under a
  heating-load ``SequentialLoad`` scheme on parallel branches
  (``_configure_dispatch``) left the shortfall unserved whenever the heat pump
  delivered less than its nominal capacity; the boiler is in SERIES behind it
  on its own setpoint instead, as on the air-to-water plants (`hot_water`).
- NOT CARRIED: the retrofit control flow (finding an existing boiler loop,
  converting PTACs to fan coils, replacing DX coils) — a template builds a NEW
  plant for the terminals `build_system` creates; and the design-day
  EnergyPlus run inside the measure — a build never simulates.
- KEPT, curves CHANGED: the heat pumps are campus's water-source
  ``HeatPumpPlantLoopEIRHeating`` / ``Cooling`` with campus's source-inlet
  limits (heating locked out below `HEATING_MIN_SOURCE_TEMP_C`, the borefield
  design minimum; cooling -10 to 35 C; heating max 35 C) and campus's
  minimum chilled-water supply curve. Campus's curves were FLAT (constant
  COP; source temperature only locked the unit out, its own stated
  limitation). These carry ``GSHP-EIR-*`` curves DERIVED from the
  water-to-water equation-fit curves btap ships for the hs14 row and their
  cooling companions (``HEATPUMP_WATERTOWATER_HCAPF``/``HPOWERF``/
  ``CCAPF``/``CPOWERF``) by ``scripts/derive_gshp_eir_curves.py``, which
  states the conversion; so capacity and COP follow the ground loop. The
  reference COPs are the ENERGY STAR Geothermal v3.2 closed-loop
  water-to-water minimums (data/provenance/gshp_eir.json).

The ground loop is built once per `build_system` call: each plant builder
here marks the heat pump it creates as PENDING, and `connect_pending` — run
by the builder once the whole call (every composite part included) has
built — puts every pending heat pump on ONE new ground loop. A plant ADOPTED
from an earlier call keeps the ground loop it already has.

Until `btap.modeling.size_borefield` runs, the field is PROVISIONAL
(`PROVISIONAL_FIELD`): a placeholder for the design-day sizing run that
gives the heat pumps their capacities, not a design. The loop carries
`BOREFIELD_FEATURE` = ``'provisional'`` and the facade warns.
"""

from __future__ import annotations

import openstudio

from btap._compat import opt, sorted_by_name
from btap.modeling.hvac.components import curves as curves_mod
from btap.modeling.hvac.systems import plant_loops

# --- the campus ground-loop constants (measure.py, commit 0617f762) ---------
#: Ground-loop design temperature difference, K.
GROUND_LOOP_DELTA_T_K = 3.5
#: 60 ftH2O: openstudio-standards' ground-loop prototype head (campus comment).
GROUND_LOOP_PUMP_HEAD_PA = 179352.0
#: EnergyPlus's 40% propylene-glycol property data is valid down to -10 C
#: (30% stops at -5 C), so the loop can run below freezing.
GLYCOL_CONCENTRATION_PCT = 40
GROUND_LOOP_MIN_TEMP_C = -10.0
GROUND_LOOP_MAX_TEMP_C = 40.0
GLYCOL_DENSITY_KG_M3 = 1040.0
GLYCOL_SPECIFIC_HEAT_J_KGK = 3700.0
GROUT_CONDUCTIVITY_W_MK = 1.47
#: Campus's source-inlet limits on its EIR heat pumps (measure.py): the
#: heating unit is unavailable below the borefield's design minimum entering
#: fluid temperature (campus argument ``min_source_temp_c``, default -8 C;
#: `size_borefield` rewrites it to the minimum it designed to), the cooling
#: unit outside the glycol limit and the 35 C design maximum. Campus set no
#: heating maximum; 35 C is the same design maximum (`borefield.MAX_EFT_C`).
HEATING_MIN_SOURCE_TEMP_C = -8.0
MAX_SOURCE_TEMP_C = 35.0
#: The derived curves (scripts/derive_gshp_eir_curves.py). Their reference
#: COPs, the ENERGY STAR Geothermal v3.2 closed-loop water-to-water minimums
#: at the curves' normalisation point, are read from curves.json so the two
#: cannot drift.
HEATING_CURVES = ('GSHP-EIR-HEATING-CAPFT', 'GSHP-EIR-HEATING-EIRFT', 'GSHP-EIR-FPLR')
COOLING_CURVES = ('GSHP-EIR-COOLING-CAPFT', 'GSHP-EIR-COOLING-EIRFT', 'GSHP-EIR-FPLR')
#: Campus default undisturbed-ground conductivity.
GROUND_CONDUCTIVITY_W_MK = 2.0
#: The single-U-tube field GHEDesigner designs and EnergyPlus then simulates.
BOREFIELD_PROPERTIES = {
    'borehole_top_depth_m': 2.0,
    'borehole_radius_m': 0.075,
    'soil_heat_capacity_j_m3k': 2_343_493.0,
    'grout_conductivity_w_mk': GROUT_CONDUCTIVITY_W_MK,
    'grout_heat_capacity_j_m3k': 3_900_000.0,
    'pipe_inner_diameter_m': 0.03404,
    'pipe_outer_diameter_m': 0.04216,
    'pipe_clearance_m': 0.01856,
    'pipe_roughness_m': 1.0e-6,
    'pipe_conductivity_w_mk': 0.4,
    'pipe_heat_capacity_j_m3k': 1_770_000.0,
}

#: The PROVISIONAL field a template builds, before any sizing run. A build
#: knows no load, so this is a placeholder stated from the campus defaults,
#: not a design: the campus default 40 m x 40 m site at the 10 m maximum
#: spacing its GHEDesigner search uses (5 x 5 = 25 boreholes), at the campus
#: manual borehole length (100 m), carrying the SDK's default g-function, as
#: the campus manual mode does. The design flow is the SDK default (the
#: EnergyPlus example field's 3.3 L/s); the loop's maximum flow is autosized
#: until `size_borefield` fixes both. Ground temperature stays at the SDK
#: default until `size_borefield` reads the weather file.
PROVISIONAL_FIELD = {'borehole_count': 25, 'borehole_length_m': 100.0}

HOT_WATER_LOOP_NAME = 'Ground-Source Heat Pump Hot Water Loop'
CHILLED_WATER_LOOP_NAME = 'Ground-Source Heat Pump Chilled Water Loop'
GROUND_LOOP_NAME = 'Ground Loop'

#: On a heat pump: built by this module and not yet on a ground loop.
PENDING_FEATURE = 'btap_ground_source_pending'
#: On a chilled-water loop: what cools it (the hot-water side uses
#: `plant_loops.HOT_WATER_SOURCE_FEATURE`).
CHILLED_WATER_SOURCE_FEATURE = 'btap_chilled_water_source'
#: On a ground loop: ``'provisional'`` until `size_borefield` writes a
#: designed field, then ``'sized'``.
BOREFIELD_FEATURE = 'btap_borefield'

#: The low-temperature loop's fixed design temperature difference, as the
#: air-to-water plant's.
HOT_WATER_DELTA_T_K = plant_loops.HEAT_PUMP_LOOP_DELTA_T['low_temperature']


def _feature(obj, key):
    if not obj.hasAdditionalProperties():
        return None
    value = obj.additionalProperties().getFeatureAsString(key)
    return value.get() if value.is_initialized() and value.get() else None


def _controls_signature(resolved):
    """The reuse key: only the controls this plant READS."""
    import json
    return json.dumps({k: resolved[k] for k in sorted(plant_loops.GROUND_SOURCE_CONTROL_KEYS)},
                      sort_keys=True)


def _pipes(model, loop):
    """The supply bypass and outlet pipes every btap plant loop carries."""
    loop.addSupplyBranchForComponent(openstudio.model.PipeAdiabatic(model))
    openstudio.model.PipeAdiabatic(model).addToNode(loop.supplyOutletNode())


def hot_water(model, backup_fuel, reuse=True, exclude=(), controls=None):
    """A low-temperature hot-water loop led by a ground-source water-to-water
    heat pump, with ONE backup boiler in SERIES downstream of it.

    Dispatch is the air-to-water plants' (`plant_loops`), NOT campus's: the
    boiler sits in SERIES downstream of the heat pump, on its own outlet
    setpoint, so it tops up whatever the heat pump actually delivered.
    Campus listed both under a heating-load ``SequentialLoad`` scheme, which
    hands each unit the load up to its NOMINAL capacity: the boiler received
    only the load above the heat pump's rated capacity, and whenever the
    heat pump delivered less than that the shortfall went unserved (509
    hours over 1 kW on the equation-fit units, D-117). The heat pump runs on
    its outlet setpoint at the loop's low-temperature outdoor reset (60 C at
    -16 C to 45 C at 0 C by default; ``hw_controls`` ``loop_reset_c`` /
    ``outdoor_reset_c`` override it) and the boiler holds
    ``backup_deadband_k`` (1 K) below it, as on the air-to-water plant. The
    heat pump's source side is left for `connect_pending`.
    """
    if backup_fuel not in plant_loops.HEAT_PUMP_BACKUP_FUELS:
        raise ValueError(f"a heat-pump plant's backup fuel must be one of "
                         f'{list(plant_loops.HEAT_PUMP_BACKUP_FUELS)!r}')
    resolved = plant_loops.plant_heat_pump_controls('gshp', None, controls)
    signature = _controls_signature(resolved)
    if reuse:
        blocked = {str(handle) for handle in exclude}
        for loop in sorted_by_name(model.getPlantLoops()):
            if (str(loop.handle()) not in blocked
                    and plant_loops.reserved_for(loop) is None
                    and _feature(loop, plant_loops.HOT_WATER_SOURCE_FEATURE) == 'gshp'
                    and plant_loops.boiler_fuels(loop) == [backup_fuel]
                    and _feature(loop, plant_loops.HEAT_PUMP_CONTROLS_FEATURE) == signature):
                return loop

    outdoor_cold, outdoor_mild = resolved['outdoor_reset_c']
    loop_cold, loop_mild = resolved['loop_reset_c']
    loop = openstudio.model.PlantLoop(model)
    loop.setName(HOT_WATER_LOOP_NAME)
    sizing = loop.sizingPlant()
    sizing.setLoopType('Heating')
    sizing.setDesignLoopExitTemperature(loop_cold)
    sizing.setLoopDesignTemperatureDifference(HOT_WATER_DELTA_T_K)
    loop.setLoadDistributionScheme('SequentialLoad')
    properties = loop.additionalProperties()
    properties.setFeature(plant_loops.HOT_WATER_SOURCE_FEATURE, 'gshp')
    properties.setFeature(plant_loops.HEAT_PUMP_CONTROLS_FEATURE, signature)
    openstudio.model.PumpVariableSpeed(model).addToNode(loop.supplyInletNode())

    heat_pump = _eir_heat_pump(model, 'heating')
    # Setpoint control as on the air-to-water plant, but campus's (and the
    # object's default) ConstantFlow, not the air-to-water plant's
    # VariableSpeedPumping: on the five-zone fixture VariableSpeedPumping ran
    # the field down to 0.8 C entering fluid and left the loop more than 1 kW
    # short in 432 hours (the deadband band), ConstantFlow 3.8 C and 70 hours,
    # for the same unmet hours (79.0 vs 78.5).
    if not (heat_pump.setControlType('Setpoint')
            and heat_pump.setFlowMode('ConstantFlow')):
        raise RuntimeError(f"'{heat_pump.nameString()}' refused setpoint control")
    if not loop.addSupplyBranchForComponent(heat_pump):
        raise RuntimeError(f"could not add '{heat_pump.nameString()}' to '{loop.nameString()}'")
    hp_outlet = plant_loops._node_after(heat_pump.supplyOutletModelObject(),
                                        'ground-source heat pump supply outlet')
    boiler = openstudio.model.BoilerHotWater(model)
    boiler.setName('Backup Boiler')
    boiler.setFuelType(backup_fuel)
    boiler.setBoilerFlowMode('LeavingSetpointModulated')
    if not boiler.addToNode(hp_outlet):
        raise RuntimeError(f"could not put '{boiler.nameString()}' behind the heat pump")
    boiler_outlet = plant_loops._node_after(boiler.outletModelObject(), 'backup boiler outlet')
    _pipes(model, loop)

    deadband = resolved['backup_deadband_k']

    def reset(node, cold, mild, label):
        manager = openstudio.model.SetpointManagerOutdoorAirReset(model)
        manager.setName(f'{loop.nameString()} {label}')
        manager.setControlVariable('Temperature')
        manager.setSetpointatOutdoorLowTemperature(cold)
        manager.setOutdoorLowTemperature(outdoor_cold)
        manager.setSetpointatOutdoorHighTemperature(mild)
        manager.setOutdoorHighTemperature(outdoor_mild)
        manager.addToNode(node)

    reset(hp_outlet, loop_cold, loop_mild, 'Heat Pump Outlet Reset')
    reset(boiler_outlet, loop_cold - deadband, loop_mild - deadband, 'Backup Boiler Outlet Reset')
    reset(loop.supplyOutletNode(), loop_cold, loop_mild, 'Reset')
    return loop


def chilled_water(model, reuse=True, exclude=(), profile=None):
    """A chilled-water loop cooled by a ground-source water-to-water heat pump
    under a cooling-load ``SequentialLoad`` scheme (campus
    ``_add_cooling_loop``), at btap's chilled-water defaults (7 C exit, 6 K,
    constant 7 C setpoint) or `profile`. No backup chiller: campus has none.
    The heat pump's source side is left for `connect_pending`."""
    profile = plant_loops._normalize_temperature_profile(profile, 'chilled_water')
    if reuse:
        blocked = {str(handle) for handle in exclude}
        for loop in sorted_by_name(model.getPlantLoops()):
            if (str(loop.handle()) not in blocked
                    and plant_loops.reserved_for(loop) is None
                    and _feature(loop, CHILLED_WATER_SOURCE_FEATURE) == 'gshp'
                    and plant_loops._temperature_profile_matches(loop, profile, 'chilled_water')):
                return loop

    loop = openstudio.model.PlantLoop(model)
    loop.setName(CHILLED_WATER_LOOP_NAME)
    sizing = loop.sizingPlant()
    sizing.setLoopType('Cooling')
    sizing.setDesignLoopExitTemperature(profile['design_exit_temperature'] if profile else 7.0)
    sizing.setLoopDesignTemperatureDifference(
        profile['design_temperature_difference'] if profile else 6.0)
    plant_loops._stamp_temperature_profile(loop, profile, 'chilled_water')
    loop.setLoadDistributionScheme('SequentialLoad')
    loop.additionalProperties().setFeature(CHILLED_WATER_SOURCE_FEATURE, 'gshp')
    openstudio.model.PumpVariableSpeed(model).addToNode(loop.supplyInletNode())

    heat_pump = _eir_heat_pump(model, 'cooling', min_supply_c=(
        profile['setpoint_temperature'] if profile else 7.0))
    if not loop.addSupplyBranchForComponent(heat_pump):
        raise RuntimeError(f"could not add '{heat_pump.nameString()}' to '{loop.nameString()}'")
    _pipes(model, loop)

    scheme = openstudio.model.PlantEquipmentOperationCoolingLoad(model)
    scheme.setName(f'{loop.nameString()} Heat Pump Operation')
    if not scheme.addEquipment(scheme.loadRangeUpperLimits()[-1], heat_pump):
        raise RuntimeError('could not add the cooling heat pump to its operation scheme')
    if not loop.setPlantEquipmentOperationCoolingLoad(scheme):
        raise RuntimeError('could not assign the cooling-load operation scheme')

    if profile:
        plant_loops._scheduled_plant_setpoint(
            model, loop, profile['setpoint_temperature'], 'Chilled Water')
    else:
        from btap.modeling.hvac.components import schedules
        setpoint = openstudio.model.SetpointManagerScheduled(
            model, schedules.constant_ruleset(model, 'GSHP CHW Temp', 7.0))
        setpoint.addToNode(loop.supplyOutletNode())
    return loop


def ground_source_heat_pumps(model):
    """Every plant-loop EIR heat pump this module built or that is on a water
    source, heating then cooling, each sorted by name: PENDING units (not on a
    source loop yet) and ``WaterSource`` ones. The air-to-water plants' EIR
    units are ``AirSource`` and never pending, so they are not among them."""
    def ours(hp):
        return (_feature(hp, PENDING_FEATURE) is not None
                or hp.condenserType() == 'WaterSource')
    return ([hp for hp in sorted_by_name(model.getHeatPumpPlantLoopEIRHeatings()) if ours(hp)]
            + [hp for hp in sorted_by_name(model.getHeatPumpPlantLoopEIRCoolings()) if ours(hp)])


def _eir_heat_pump(model, mode, min_supply_c=None):
    """A water-source plant-loop EIR heat pump on the derived ``GSHP-EIR-*``
    curves, at their reference COP, with campus's source-inlet limits, marked
    PENDING for `connect_pending`. Load-controlled at the constant load-side
    flow EnergyPlus gives the object (its defaults, as campus left them)."""
    names = HEATING_CURVES if mode == 'heating' else COOLING_CURVES
    curves = [curves_mod.build(model, name) for name in names]
    kind = (openstudio.model.HeatPumpPlantLoopEIRHeating if mode == 'heating'
            else openstudio.model.HeatPumpPlantLoopEIRCooling)
    heat_pump = kind(model, *curves)
    heat_pump.setName(f'Ground-Source Heat Pump {mode.capitalize()}')
    # The condenser type becomes WaterSource in `add_ground_loop`: the SDK
    # refuses WaterSource until a source loop is connected.
    checks = [
        heat_pump.setReferenceCoefficientofPerformance(
            curves_mod.data()[names[1]]['reference_cop']),
        heat_pump.setMinimumSourceInletTemperature(
            HEATING_MIN_SOURCE_TEMP_C if mode == 'heating' else GROUND_LOOP_MIN_TEMP_C),
        heat_pump.setMaximumSourceInletTemperature(MAX_SOURCE_TEMP_C),
    ]
    if min_supply_c is not None:
        # campus _add_cooling_loop: the unit does not supply colder than the
        # loop's chilled-water setpoint
        floor = openstudio.model.CurveLinear(model)
        floor.setName(f'{heat_pump.nameString()} Minimum Supply Temperature')
        floor.setCoefficient1Constant(min_supply_c)
        floor.setCoefficient2x(0.0)
        checks.append(heat_pump.setMinimumSupplyWaterTemperatureCurve(floor))
    if not all(checks):
        raise RuntimeError(f"'{heat_pump.nameString()}' refused a campus setting")
    heat_pump.additionalProperties().setFeature(PENDING_FEATURE, mode)
    return heat_pump


def pending(model):
    """The heat pumps this module built that are not on a ground loop yet."""
    return [hp for hp in ground_source_heat_pumps(model)
            if _feature(hp, PENDING_FEATURE) is not None]


def connect_pending(model):
    """Put every PENDING heat pump on ONE new ground loop and return it, or
    None when there is none. Called once per `build_system` call, after all
    its plants exist, so a hot-water and a chilled-water ground-source plant
    built together share one borefield."""
    heat_pumps = pending(model)
    if not heat_pumps:
        return None
    loop = add_ground_loop(model, heat_pumps)
    for heat_pump in heat_pumps:
        heat_pump.additionalProperties().resetFeature(PENDING_FEATURE)
    return loop


def kusuda(ghx):
    """The field's Kusuda-Achenbach undisturbed ground model, or None."""
    return opt(ghx.undisturbedGroundTemperatureModel()
               .to_SiteGroundTemperatureUndisturbedKusudaAchenbach())


def borefield(loop):
    """The `GroundHeatExchangerVertical` on `loop`'s supply side, or None."""
    for component in loop.supplyComponents():
        ghx = opt(component.to_GroundHeatExchangerVertical())
        if ghx is not None:
            return ghx
    return None


def ground_loops(model):
    """Every ground loop this module built, sorted by name."""
    return [loop for loop in sorted_by_name(model.getPlantLoops())
            if _feature(loop, BOREFIELD_FEATURE) is not None]


def add_ground_loop(model, heat_pumps):
    """The campus ``_add_ground_loop``, with the PROVISIONAL field: a glycol
    condenser loop whose one supply branch is a vertical borefield, every
    heat pump in `heat_pumps` on its demand side."""
    loop = openstudio.model.PlantLoop(model)
    loop.setName(GROUND_LOOP_NAME)
    loop.setFluidType('PropyleneGlycol')
    loop.setGlycolConcentration(GLYCOL_CONCENTRATION_PCT)
    loop.setMinimumLoopTemperature(GROUND_LOOP_MIN_TEMP_C)
    loop.setMaximumLoopTemperature(GROUND_LOOP_MAX_TEMP_C)
    # Autosized only while provisional: autosizing sums the borefield and the
    # heat pumps' design flows and doubles the pump (campus comment), so
    # `size_borefield` fixes it.
    loop.autosizeMaximumLoopFlowRate()
    loop.additionalProperties().setFeature(BOREFIELD_FEATURE, 'provisional')

    pump = openstudio.model.PumpVariableSpeed(model)
    pump.setName(f'{loop.nameString()} Pump')
    pump.setRatedPumpHead(GROUND_LOOP_PUMP_HEAD_PA)
    pump.setPumpControlType('Intermittent')
    pump.addToNode(loop.supplyInletNode())

    ghx = openstudio.model.GroundHeatExchangerVertical(model)
    ghx.setName(f'{loop.nameString()} Vertical Borefield')
    ghx.setNumberofBoreHoles(PROVISIONAL_FIELD['borehole_count'])
    ghx.setBoreHoleLength(PROVISIONAL_FIELD['borehole_length_m'])
    ghx.setGroundThermalConductivity(GROUND_CONDUCTIVITY_W_MK)
    ghx.setGroutThermalConductivity(GROUT_CONDUCTIVITY_W_MK)
    ground = kusuda(ghx)
    if ground is not None:
        ground.setName(f'{ghx.nameString()} Undisturbed Ground Temperature')
        ground.setSoilThermalConductivity(GROUND_CONDUCTIVITY_W_MK)
    if not loop.addSupplyBranchForComponent(ghx):
        raise RuntimeError('could not add the vertical borefield to the ground loop')

    mean = opt(ghx.groundTemperature())
    sizing = loop.sizingPlant()
    sizing.setLoopType('Condenser')
    sizing.setDesignLoopExitTemperature(mean)
    sizing.setLoopDesignTemperatureDifference(GROUND_LOOP_DELTA_T_K)
    schedule = openstudio.model.ScheduleConstant(model)
    schedule.setName(f'{loop.nameString()} Setpoint')
    schedule.setValue(mean)
    manager = openstudio.model.SetpointManagerScheduled(model, schedule)
    manager.setName(f'{loop.nameString()} Supply Outlet Setpoint')
    manager.addToNode(loop.supplyOutletNode())

    for heat_pump in heat_pumps:
        if not loop.addDemandBranchForComponent(heat_pump):
            raise RuntimeError(f"could not connect '{heat_pump.nameString()}' to the ground loop")
        if (heat_pump.condenserType() != 'WaterSource'
                and not heat_pump.setCondenserType('WaterSource')):
            raise RuntimeError(f"'{heat_pump.nameString()}' refused a WaterSource condenser")
    return loop


def setpoint_schedule(loop):
    """The ScheduleConstant behind the ground loop's supply-outlet setpoint."""
    for manager in loop.supplyOutletNode().setpointManagers():
        scheduled = opt(manager.to_SetpointManagerScheduled())
        if scheduled is not None:
            return opt(scheduled.schedule().to_ScheduleConstant())
    return None
