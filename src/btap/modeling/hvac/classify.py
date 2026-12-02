"""Characterize ANY model's HVAC into a neutral facts dict — the inverse of the builder.

Works on arbitrary OSMs (structural loop-composition walk); gem-built systems are
recognized exactly via their air-loop names (default namer stamps the catalog name,
legacy NECB models are recognized by their sys_N pipe names).

The facts schema is a serializable contract consumed by NECB reference selection
(Table 8.4.4.7.-A needs heated/cooled, energy types, heat pumps, purchased energy,
cooling capacity) and by costing of foreign models.

    {
      'built_by_gem': True|False,
      'zone_groups': [
        { 'zones': ['Zone 1', ...], 'air_loop': 'name'|None,
          'family': 'psz'|None, 'catalog_name': 'psz-gas-hwbb-gasboiler'|None,
          'family_guess': 'multizone_vav'|...,
          'heated': True, 'cooled': False,
          'heating_energy_types': ['NaturalGas'], 'cooling_energy_types': ['Electricity'],
          'heat_pump': False, 'heat_pump_sources': ['air'|'water_loop'|'external'],
          'heat_pump_source_unclassified': False,
          'resolved_heat_pump': False,
          'resolved_heat_pump_sources': ['air'|'water_loop'|'external'],
          'resolved_heat_pump_source_unclassified': False,
          'unpaired_cooling_plant_heat_pumps': [
              {'name': 'Cooling HP', 'source': 'air'}],
          'hydronic_heat_pump': False, 'loop_full_outdoor_air': False,
          'terminal_type': 'vav_reheat'|'dual_duct_vav'|'cv_reheat'|'cv'|'none',
          'cooling_plants': ['Chilled Water Loop'],
          'design_cooling_kw': 42.0|None,
          'dcv': False, 'system_outdoor_air_method': 'ZoneSum'|None } ],
      'plants': [ { 'name':, 'type': 'hot_water'|'chilled_water'|'condenser'|'service_water'|'other',
                    'fuels': ['NaturalGas'],
                    'fuel_capacities_w': {'NaturalGas': 176000.0, 'Electricity': None},
                    'purchased': False, 'heat_pump': False,
                    'heat_pump_modes': ['heating'|'cooling'],
                    'resolved_heat_pumps': ['Heating HP'],
                    'unpaired_cooling_heat_pumps': ['Cooling HP'],
                    'heat_pump_contributors': [
                        {'name': 'Cooling HP', 'mode': 'cooling',
                         'resolved': False, 'source': 'air',
                         'source_loop': None}],
                    'chiller_types': ['electric_eir'|'absorption'|...],
                    # absorption plants only, one entry per chiller:
                    'absorption_generators': [
                        {'chiller':, 'type': 'absorption'|'absorption_indirect',
                         'generator_loop': 'Steam Loop'|None,
                         'fuels': ['Purchased']}],
                    # a loop that only drives absorption generators:
                    'absorption_generator_loop': True } ],
      'purchased_energy': { 'heating': False, 'cooling': False }
    }
"""

from __future__ import annotations

import re

from btap._compat import opt, sorted_by_name
from btap.modeling.hvac import catalog, equipment_class
from btap.modeling.hvac.components import coils
from btap.modeling.hvac.systems.plant_loops import DISTRICT_HEATING_TYPES

# Legacy NECB pipe-name prefix -> gem family (sys_2/5 are fan-coil systems, sys_1/4 MAU-based).
PIPE_NAME_FAMILIES = {
    'sys_1': 'mau_ptac', 'sys_2': 'fan_coils', 'sys_3': 'psz',
    'sys_4': 'psz', 'sys_5': 'fan_coils', 'sys_6': 'vav_reheat',
}


def _try_cast(obj, cast):
    """Ruby's duck-typed downcast probe, `respond_to?(cast) ? obj.send(cast) : nil`
    unwrapped: the downcast value, or None when the method is absent, the Optional
    is empty, or the receiver itself is None."""
    if obj is None or not hasattr(obj, cast):
        return None
    return opt(getattr(obj, cast)())


def _array(x):
    """Ruby Array(): Array(nil) == [], Array([a]) == [a], Array(x) == [x]."""
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def _union(existing, additions):
    """Ruby's `list |= additions` in place (order-preserving set union)."""
    for item in additions:
        if item not in existing:
            existing.append(item)



def _setpoint_reference_cycles(model):
    """Air loops whose supply-outlet setpoint derives, transitively, from
    ITSELF.

    `SetpointManager:MixedAir` computes its target from a reference node MINUS
    fan heat. That is correct on an OA system's mixed-air node, where the
    reference is the supply outlet. Point two of them at each other and the
    pair has no fixed point: each timestep subtracts fan heat again and the
    target runs away downward.

    Returns `[(air loop name, [node names in the cycle])]`.

    The walk follows `MixedAir` references only, because they are the managers
    that DERIVE a setpoint from another node. A `Scheduled`, `Warmest` or
    `SingleZoneReheat` manager terminates the chain: its target comes from a
    schedule or from zone loads, not from another node's setpoint.

    MEASURED, 2026-11-05: the three `gagetown_coldlake_Office_*` archetypes
    each carry `Node 149 <- ref Node 155` and `Node 155 <- ref Node 149` on
    their `Packaged Rooftop VAV with Reheat` loop. The consequence is a
    simulated supply-air mean of -48.5 C, a reported setpoint below -1000 C,
    about 390,000 EnergyPlus warnings, and roughly 19.5% of annual site energy
    burned as cooling against terminal reheat. EnergyPlus reports it as
    warnings, never an error, so the run COMPLETES and the numbers look
    plausible. That is the hazard this detects: not a crash, a believable wrong
    answer.
    """
    derived_from = {}
    for manager in model.getSetpointManagerMixedAirs():
        node = manager.setpointNode()
        reference = manager.referenceSetpointNode()
        if node.is_initialized() and reference.is_initialized():
            derived_from[node.get().nameString()] = (
                reference.get().nameString())

    cycles = []
    for air_loop in sorted_by_name(model.getAirLoopHVACs()):
        node = air_loop.supplyOutletNode().nameString()
        seen, order = set(), []
        while node is not None and node not in seen:
            seen.add(node)
            order.append(node)
            node = derived_from.get(node)
        if node is not None:
            cycles.append((air_loop.nameString(), order[order.index(node):]))
    return cycles


def _warn_on_setpoint_cycles(model, audit):
    """Disclose any supply-outlet setpoint cycle. Never silent.

    This WARNS rather than refusing, per phylroy's ruling that reference
    creation is not responsible for whether every aspect of the proposed model
    is correct. It is a judgement call worth revisiting: the failure mode is
    the same shape as the missing-thermostat PREFLIGHT GATE, which IS fatal
    precisely because the run completes and the determination comes out
    numerically valid and physically meaningless. Promoting this to a gate is
    an adjudicated change, so it is raised in the issue rather than taken here.
    """
    if audit is None:
        return []
    cycles = _setpoint_reference_cycles(model)
    for loop_name, nodes in cycles:
        audit.warn(
            'characterize',
            'SUPPLY-AIR SETPOINT DERIVES FROM ITSELF — the MixedAir manager '
            'chain on this loop has no fixed point, so the target runs away '
            'and the simulation completes with physically meaningless supply '
            'temperatures',
            target=loop_name,
            value=' -> '.join(nodes + [nodes[0]]),
            inputs={'cycle_length': len(nodes), 'nodes': nodes})
    return cycles

def characterize(model, audit=None):
    """Characterize a model's HVAC into the neutral facts dict (schema above).

    :param model: openstudio.model.Model — any model (gem-built or foreign)
    :param audit: AuditLog or None
    :return: dict facts — { 'built_by_gem':, 'zone_groups': [...], 'plants': [...],
        'purchased_energy': { 'heating':, 'cooling': } } (see the module docstring)
    """
    # Disclose a self-referential supply-air setpoint before anything is
    # characterized: every downstream fact is computed from a model whose
    # control target has no fixed point, and the run will COMPLETE.
    _warn_on_setpoint_cycles(model, audit)

    plants = [_plant_facts(loop, audit) for loop in sorted_by_name(model.getPlantLoops())]
    plant_by_name = {p['name']: p for p in plants}
    _annotate_heat_pump_plants(model, plant_by_name)
    _annotate_absorption_chiller_plants(model, plant_by_name)

    groups = []
    served = {}
    for air_loop in sorted_by_name(model.getAirLoopHVACs()):
        group = _air_loop_group(air_loop, plant_by_name, audit)
        for z in air_loop.thermalZones():
            served[z.nameString()] = group
        groups.append(group)

    # zones without an air loop: zonal-equipment-only (or unconditioned) singleton groups
    for zone in sorted_by_name(model.getThermalZones()):
        group = served.get(zone.nameString())
        if group is not None:
            _zone_scan(group, zone.nameString(),
                       lambda zone=zone, group=group: _merge_zonal_equipment(
                           group, zone, plant_by_name, audit))
        else:
            groups.append(_zonal_group(zone, plant_by_name, audit))

    _finish_zone_presence(groups)

    for group in groups:
        if not group['cooled']:
            group['design_cooling_kw'] = 0.0
        elif not group.pop('cooling_capacity_complete'):
            group['design_cooling_kw'] = None
            if audit is not None:
                audit.warn('characterize',
                           'cooling capacity unsized — design_cooling_kw unavailable (run a sizing run for kW-threshold rules)',
                           target=group['air_loop'] or group['zones'][0])
        group.pop('cooling_capacity_complete', None)

    # Contradiction warnings run HERE, once every group is FINAL, and NOT
    # inside `_air_loop_group`. That relocation is correct independently of the
    # feature: `_record_plant_heat_pump` has three callers and two of them —
    # terminal reheat and the zonal merge above — run after `_air_loop_group`
    # returns, so a check inside it reads facts the model has not finished
    # setting. PR #162 warned on a four-pipe fan-coil system whose heat pump
    # sits on the HOT-water plant for exactly that reason.
    for group in groups:
        if group.get('air_loop') is not None:
            _warn_on_a_contradicted_declaration(group, group['air_loop'],
                                                audit)

    # HP SOURCE loops are excluded from purchased-energy detection: a district
    # object standing in for a ground field / condenser water (the legacy
    # GLHX pattern) is not purchased heating for the building (D-58). Nor is
    # a loop that only drives absorption generators: its purchased heat is
    # the COOLING system's energy, and is counted there.
    hvac_plants = [p for p in plants
                   if not (p['type'] == 'service_water' or p.get('hp_source_loop'))]
    facts = {
        'built_by_gem': bool(groups) and all(
            g['air_loop'] is None or g['catalog_name'] is not None for g in groups),
        'zone_groups': groups,
        'plants': plants,
        'purchased_energy': {
            'heating': any(p['purchased'] and p['type'] == 'hot_water'
                           and not p.get('absorption_generator_loop')
                           for p in hvac_plants),
            'cooling': any(p['type'] == 'chilled_water' and (
                p['purchased'] or 'Purchased' in (
                    f for g in p.get('absorption_generators', ()) for f in g['fuels']))
                for p in hvac_plants),
        },
    }
    if audit is not None:
        audit.info('characterize', 'model characterized',
                   inputs={'zone_groups': len(groups), 'plants': len(plants),
                           'built_by_gem': facts['built_by_gem']})
    return facts


# ---------------- plants ----------------

ELECTRIC_CHILLER_CASTS = {
    'to_ChillerElectricEIR': 'electric_eir',
    'to_ChillerElectricReformulatedEIR': 'electric_reformulated_eir',
    'to_ChillerElectricASHRAE205': 'electric_ashrae205',
}
ABSORPTION_CHILLER_CASTS = {
    'to_ChillerAbsorption': 'absorption',
    'to_ChillerAbsorptionIndirect': 'absorption_indirect',
}

# cast -> (mode, source-kind, fuel). A ``None`` mode is resolved from the
# CentralHeatPumpSystem's load-loop connections; a ``None`` fuel is read from
# the unit. This is the one plant-HP registry: recognition, mode, source
# classification and fuel cannot drift into separate hand-kept lists.
PLANT_HP_CASTS = {
    'to_HeatPumpPlantLoopEIRHeating':
        ('heating', 'condenser', 'Electricity'),
    'to_HeatPumpWaterToWaterEquationFitHeating':
        ('heating', 'loop', 'Electricity'),
    'to_HeatPumpAirToWaterHeating':
        ('heating', 'air', 'Electricity'),
    'to_HeatPumpAirToWaterFuelFiredHeating':
        ('heating', 'air', None),
    'to_HeatPumpPlantLoopEIRCooling':
        ('cooling', 'condenser', 'Electricity'),
    'to_HeatPumpWaterToWaterEquationFitCooling':
        ('cooling', 'loop', 'Electricity'),
    'to_HeatPumpAirToWaterCooling':
        ('cooling', 'air', 'Electricity'),
    'to_HeatPumpAirToWaterFuelFiredCooling':
        ('cooling', 'air', None),
    'to_CentralHeatPumpSystem':
        (None, 'loop', 'Electricity'),
}


def _plant_heat_pump(comp, loop):
    """Return ``(unit, mode, fuel, source-kind)`` for a HP serving ``loop``."""
    for cast, (mode, source_kind, declared_fuel) in PLANT_HP_CASTS.items():
        unit = _try_cast(comp, cast)
        if unit is None:
            continue

        resolved_mode = mode
        if resolved_mode is None:
            heating = opt(unit.heatingPlantLoop())
            cooling = opt(unit.coolingPlantLoop())
            if heating is not None and heating.handle() == loop.handle():
                resolved_mode = 'heating'
            elif cooling is not None and cooling.handle() == loop.handle():
                resolved_mode = 'cooling'
            else:
                continue

        fuel = unit.fuelType() if declared_fuel is None else declared_fuel
        return unit, resolved_mode, fuel, source_kind
    return None


#: The (fixed, autosized) capacity accessors of each HEATING plant heat pump,
#: from the SDK headers. HeatPumpAirToWaterHeating keeps its fixed capacity in
#: per-speed data, so only its autosized convenience value is read here.
PLANT_HP_HEATING_CAPACITY = {
    'to_HeatPumpPlantLoopEIRHeating': ('referenceCapacity', 'autosizedReferenceCapacity'),
    'to_HeatPumpWaterToWaterEquationFitHeating':
        ('ratedHeatingCapacity', 'autosizedRatedHeatingCapacity'),
    'to_HeatPumpAirToWaterHeating': (None, 'autosizedRatedHeatingCapacity'),
    'to_HeatPumpAirToWaterFuelFiredHeating':
        ('nominalHeatingCapacity', 'autosizedNominalHeatingCapacity'),
}


def _plant_heat_pump_heating_watts(comp, loop):
    """A heating plant heat pump's capacity in W, or None when it is unknown
    (autosized with no sizing run yet, or a type whose capacity is not read).

    Read like a boiler's, and only asked for the autosized value when a sizing
    run exists, for the same reason: the SDK prints a "no sql file" line per
    object otherwise, which the frozen stdout baselines would catch.
    """
    for cast, (fixed, autosized) in PLANT_HP_HEATING_CAPACITY.items():
        unit = _try_cast(comp, cast)
        if unit is None:
            continue
        watts = opt(getattr(unit, fixed)()) if fixed else None
        if watts is None and loop.model().sqlFile().is_initialized():
            watts = opt(getattr(unit, autosized)())
        return float(watts) if watts is not None else None
    return None


def _plant_heat_pump_has_heating_side(unit, mode):
    """Whether this plant heat-pump equipment carries a heating side."""
    if mode == 'heating':
        return True

    for accessor in (
            'companionHeatingHeatPump',
            'heatPumpAirToWater',
            'heatingPlantLoop'):
        method = getattr(unit, accessor, None)
        if method is not None and opt(method()) is not None:
            return True
    return False


def _plant_facts(loop, audit):
    fuels = []
    purchased = False
    heat_pump = False
    heat_pump_modes = []
    resolved_heat_pumps = []
    unpaired_cooling_heat_pumps = []
    has_boiler = has_chiller = has_rejection = False
    chiller_types = []

    #: (fuel, watts|None) per heating device on this plant — see below.
    allocation = []
    #: ...and per HEATING heat pump, kept apart because `allocation` is also
    #: the boiler count. 8.4.4.9.(5) ratios the capacity allocation of EVERY
    #: energy type on the plant, and a heat pump's was never recorded, so a
    #: hybrid heat-pump + boiler plant could never establish the ratio even
    #: once sized (Fable's review of #245; #244).
    heat_pump_allocation = []
    for comp in loop.supplyComponents():
        if comp.to_BoilerHotWater().is_initialized():
            has_boiler = True
            boiler = comp.to_BoilerHotWater().get()
            fuels.append(boiler.fuelType())
            # 8.4.4.9.(5) ratios the proposed CAPACITY ALLOCATION per energy
            # type, so the allocation is recorded here beside the fuels rather
            # than re-derived later. Autosized capacity reads as None and the
            # consumer must say "unknown" rather than guess a fraction —
            # every multi-fuel plant in the sample corpus is autosized, so the
            # unknown case is the common one, not the edge (Sol, `110`).
            # ONLY ask for the autosized value when a sizing run exists.
            # `autosizedNominalCapacity()` on an unsized model emits
            # "This model has no sql file, cannot retrieve the autosized
            # value" to the console for EVERY boiler — noise on every run of
            # every model, single-fuel ones included, which the frozen stdout
            # baselines caught when six unrelated scenarios changed.
            watts = opt(boiler.nominalCapacity())
            if watts is None and loop.model().sqlFile().is_initialized():
                watts = opt(boiler.autosizedNominalCapacity())
            allocation.append((boiler.fuelType(),
                               float(watts) if watts is not None else None))
        else:
            chiller_type = next(
                (kind for cast, kind in ELECTRIC_CHILLER_CASTS.items()
                 if _try_cast(comp, cast) is not None),
                None)
            if chiller_type is not None:
                has_chiller = True
                chiller_types.append(chiller_type)
                fuels.append('Electricity')
                continue

            chiller_type = next(
                (kind for cast, kind in ABSORPTION_CHILLER_CASTS.items()
                 if _try_cast(comp, cast) is not None),
                None)
            if chiller_type is not None:
                has_chiller = True
                chiller_types.append(chiller_type)
                continue

            hp = _plant_heat_pump(comp, loop)
            if hp is not None:
                unit, mode, fuel, _source_kind = hp
                heat_pump = True
                heat_pump_modes.append(mode)
                if mode == 'heating':
                    heat_pump_allocation.append(
                        (fuel, _plant_heat_pump_heating_watts(comp, loop)))
                if _plant_heat_pump_has_heating_side(unit, mode):
                    resolved_heat_pumps.append(unit.nameString())
                elif mode == 'cooling':
                    unpaired_cooling_heat_pumps.append(unit.nameString())
                fuels.append(fuel)
                continue

            if _district_heating(comp):
                purchased = True
                fuels.append('Purchased')
            elif comp.to_DistrictCooling().is_initialized():
                purchased = True
                fuels.append('Purchased')
            elif (comp.to_CoolingTowerSingleSpeed().is_initialized() or
                  comp.to_EvaporativeFluidCoolerSingleSpeed().is_initialized() or
                  comp.to_GroundHeatExchangerVertical().is_initialized()):
                has_rejection = True
            elif comp.to_WaterHeaterMixed().is_initialized():
                fuels.append(comp.to_WaterHeaterMixed().get().heaterFuelType())

    swh = any(c.to_WaterUseConnections().is_initialized() for c in loop.demandComponents())
    if swh:
        type_ = 'service_water'
    elif has_boiler or (purchased and _heating_loop(loop)) or 'heating' in heat_pump_modes:
        type_ = 'hot_water'
    elif has_chiller or (purchased and not _heating_loop(loop)) or 'cooling' in heat_pump_modes:
        type_ = 'chilled_water'
    elif has_rejection:
        type_ = 'condenser'
    else:
        type_ = 'other'

    # Per-energy-type capacity, summed across devices of the same fuel. A
    # fuel whose devices are all autosized maps to None: the allocation is
    # UNKNOWN until a sizing run, not zero.
    by_fuel = {}
    for fuel, watts in allocation + heat_pump_allocation:
        if fuel not in by_fuel:
            by_fuel[fuel] = watts
        elif by_fuel[fuel] is not None and watts is not None:
            by_fuel[fuel] += watts
        else:
            by_fuel[fuel] = None
    facts = {'name': loop.nameString(), 'type': type_,
             'fuels': list(dict.fromkeys(fuels)),
             'fuel_capacities_w': by_fuel,
             # BOILERS on this plant, named for what it counts. `allocation`
             # holds only `BoilerHotWater`, so the earlier name
             # `heating_device_count` lied: a plant with one gas boiler and an
             # electric WaterHeaterMixed reported two fuels and a count of 1
             # (Sol, `120`, reproduced). Sentence (6) is about boilers, which
             # is the count the (5) disclosure needs, so the field keeps that
             # scope and says so.
             'boiler_count': len(allocation),
             'purchased': purchased, 'heat_pump': heat_pump,
             'heat_pump_modes': list(dict.fromkeys(heat_pump_modes)),
             'resolved_heat_pumps': list(dict.fromkeys(resolved_heat_pumps)),
             'unpaired_cooling_heat_pumps':
                 list(dict.fromkeys(unpaired_cooling_heat_pumps)),
             'chiller_types': list(dict.fromkeys(chiller_types))}
    if audit is not None:
        audit.info('characterize', 'plant loop classified', target=loop.nameString(),
                   value=type_, inputs={'fuels': facts['fuels'],
                                        'purchased': purchased})
    return facts


def _district_heating(comp):
    """Purchased heating in any medium. By IDD type, not by the typed casts:
    DistrictHeatingWater and DistrictHeatingSteam replaced DistrictHeating at
    OS 3.7, the SDK has no steam cast, and the deprecated to_DistrictHeating()
    logs to stdout on every call."""
    return comp.iddObjectType().valueName() in DISTRICT_HEATING_TYPES


def _heating_loop(loop):
    exit_c = loop.sizingPlant().designLoopExitTemperature()
    return exit_c > 30.0  # hot loops design well above chilled/condenser temperatures


# ---------------- air-loop groups ----------------

def _air_loop_group(air_loop, plant_by_name, audit):
    group = _base_group([z.nameString() for z in air_loop.thermalZones()],
                        air_loop.nameString())
    _recognize_gem_name(group, air_loop, audit)
    _outdoor_air_facts(group, air_loop, audit)

    # Two equipment-IDENTITY facts, read from the RAW supply path and the sizing
    # object because `coils.supply_components` below is lossy by design.
    _equipment_class_facts(group, air_loop, audit)

    # coils.supply_components descends into AirLoopHVACUnitarySystem containers
    # (staged NECB reference systems) — otherwise a staged sys 3/4 reads as an
    # air loop with no coils at all.
    for comp in coils.supply_components(air_loop):
        evidence = f"{comp.iddObjectType().valueName()} on {air_loop.nameString()}"
        heats = _scan_heating_component(group, comp, plant_by_name, evidence,
                                        supply=True)
        cools = _scan_cooling_component(group, comp, plant_by_name, evidence,
                                        supply=True)
        if not (heats or cools):
            _record_unclassified(group, comp)

    # THE OUTDOOR-AIR STREAM. `supply_components` returns the OA system as ONE
    # object, so a preheat or precool coil or an evaporative cooler on it was
    # neither recognised nor recorded, and a block whose only heating or
    # cooling sits there read as lacking it (Fable, re-review of PR #280).
    # It conditions the air delivered to the block, so it counts toward the
    # block's presence of heating or cooling (D-115). Scanned as NOT the
    # loop's supply coil (`supply=False`), so the supply-path identity facts
    # are untouched.
    for comp in _outdoor_air_stream_components(air_loop):
        evidence = (f"{comp.iddObjectType().valueName()} in the outdoor-air "
                    f"stream of {air_loop.nameString()}")
        heats = _scan_heating_component(group, comp, plant_by_name, evidence)
        cools = _scan_cooling_component(group, comp, plant_by_name, evidence)
        if not (heats or cools):
            _record_unclassified(group, comp)

    # What the AIR SYSTEM delivers reaches every zone it serves; what a zone's
    # own terminal or zonal equipment does reaches that zone only (#282).
    group['air_heated'], group['air_cooled'] = group['heated'], group['cooled']
    for zone in sorted_by_name(air_loop.thermalZones()):
        def scan(zone=zone):
            for eq in zone.equipment():
                _terminal_facts(group, eq, plant_by_name)
        _zone_scan(group, zone.nameString(), scan)

    if group['family_guess'] is None:
        group['family_guess'] = _structural_family_guess(group)
    if audit is not None:
        audit.decision(
            'characterize', 'zone group characterized',
            target=air_loop.nameString(),
            inputs={'zones': len(group['zones']),
                    'terminal': group['terminal_type']},
            value=group['family'] or group['family_guess'],
            evidence='; '.join(group['evidence']))
    return group


def _equipment_class_facts(group, air_loop, audit):
    """Whether the loop's cooling is PACKAGED equipment, and whether it is a
    VENTILATION system rather than a zone-cooling one.

    Both are generic modelling facts about the OSM, not NECB judgements — the
    code-side meaning (Table 8.4.4.7.-A's "air-cooled unitary" branch) lives in
    `btap.codes`. They exist because the facts a classifier needs here are
    DESTROYED by the time the coil scan runs:

    - `coils.supply_components` REPLACES an AirLoopHVACUnitarySystem (or either
      unitary heat-pump wrapper) with the coils inside it, which it must do to
      find a staged reference system's coils at all. A real packaged unit and a
      field-erected built-up DX coil then both read as `loop_dx_cooling`, and
      nothing downstream can tell them apart: `_structural_family_guess` reads
      zone count and terminals, which are not equipment identity.
    - A ventilation system's coil TEMPERS make-up air; it is not the equipment
      that cools the space. `SizingSystem` records that intent directly, and a
      bare coil scan cannot see it.

    An arbitrary OSM is exactly where this matters. A model we authored is
    recognized by its loop NAME (`_recognize_gem_name`), so it carries its
    family regardless; a model from anywhere else has only its structure, and
    the standard OpenStudio way to model a packaged rooftop unit is the very
    container the flattener unwraps.
    """
    # A DECLARED class outranks everything inferred from topology, and is the
    # only route that works for a model this library did not build: see
    # `equipment_class` for why a loop name and a zone count do not.
    group['declared_equipment_class'] = equipment_class.read(air_loop)
    if group['declared_equipment_class'] is not None:
        group['evidence'].append(
            f"{air_loop.nameString()} declares equipment_class "
            f"{group['declared_equipment_class']!r}")
    else:
        # A declaration we cannot read is NOT the same as no declaration, and
        # staying silent about the difference sends the author back to retype
        # the value they already typed: the run refuses for the same reason and
        # nothing says a declaration was seen (Fable, PR #161 review).
        # `read` cannot raise — anyone may set the feature directly, and a
        # vocabulary we do not know is not grounds to refuse a model — so this
        # is a WARNING naming both the value and the accepted set.
        raw = equipment_class.read_raw(air_loop)
        if raw is not None and audit is not None:
            audit.warn(
                'characterize',
                f"equipment_class {raw!r} on {air_loop.nameString()} is NOT a "
                f"recognized value, so it is read as NO declaration",
                target=air_loop.nameString(),
                inputs={'declared': raw, 'accepted': list(equipment_class.VALUES)})

    for comp in air_loop.supplyComponents():
        for caster in ('to_AirLoopHVACUnitarySystem',
                       'to_AirLoopHVACUnitaryHeatPumpAirToAir',
                       'to_AirLoopHVACUnitaryHeatPumpAirToAirMultiSpeed'):
            if not hasattr(comp, caster):
                continue
            if getattr(comp, caster)().is_initialized():
                group['packaged_unitary'] = True
                group['evidence'].append(
                    f"{comp.iddObjectType().valueName()} container on "
                    f"{air_loop.nameString()} (packaged equipment)")
                break
        if group['packaged_unitary']:
            break

    # THREE fields, not one. `typeofLoadtoSizeOn` alone states the sizing BASIS
    # and does not prove the loop is all outdoor air, so concluding "its coil
    # only tempers make-up air" from it is a stronger claim than the field
    # carries (Sol, `329`). Every DOAS profile in `data/sizing.json` sets all
    # three, and `BaseSystem.apply_system_sizing` writes all three onto
    # SizingSystem, so the conjunction is available wherever the weaker proxy
    # was. A 100%-OA loop sized on Sensible is NOT caught here and falls to the
    # inference below with its warning, which is the honest outcome.
    sizing = air_loop.sizingSystem()
    if (sizing.typeofLoadtoSizeOn() == 'VentilationRequirement'
            and sizing.allOutdoorAirinCooling()
            and sizing.allOutdoorAirinHeating()):
        group['ventilation_sized'] = True
        group['evidence'].append(
            f"{air_loop.nameString()} is sized on the ventilation requirement "
            f"with all outdoor air in cooling and heating, so its coils temper "
            f"make-up air")



def _warn_on_a_contradicted_declaration(group, air_loop_name, audit):
    """Warn where the model asserts two INCOMPATIBLE things, never on silence.

    A declaration exists for equipment identity the topology CANNOT establish —
    a matched split system represented by bare components is the motivating
    case — so the ABSENCE of corroborating topology must not warn. Requiring
    the topology to prove the declaration would recreate the defect the
    declaration closes.

    Two positive mismatches are reportable, and nothing else:

    - `air_cooled_unitary` on a loop that cools by CHILLED WATER with no DX
      coil at all;
    - `built_up` or `evaporative` on a loop carrying a factory-packaged unitary
      container.

    **No per-value exemptions.** PR #162 accumulated three — `ventilation_sized`,
    `group['heat_pump']` and `cooling_plant_heat_pump` — and each existed to
    undo a wrong generalisation rather than to describe a real case. With the
    hydronic claim narrowed to the one value that is about the LOOP, the loop's
    own facts decide it and there is nothing left to exempt.
    """
    declared = group.get('declared_equipment_class')
    if declared is None or audit is None:
        return

    if (declared in equipment_class.LOOP_REFRIGERANT_CYCLE_VALUES
            and group['loop_hydronic_cooling']
            and not group['loop_dx_cooling']):
        audit.warn(
            'characterize',
            f'equipment_class {declared!r} on {air_loop_name} says the loop '
            'cools with a refrigerant cycle, but its own cooling is CHILLED '
            'WATER and it carries no DX coil',
            target=air_loop_name,
            inputs={'declared': declared, 'loop_hydronic_cooling': True,
                    'loop_dx_cooling': False})
    elif (declared in equipment_class.NOT_PACKAGED_VALUES
            and group['packaged_unitary']):
        audit.warn(
            'characterize',
            f'equipment_class {declared!r} on {air_loop_name} says the '
            'equipment is not factory-packaged, but the loop carries a '
            'packaged unitary container',
            target=air_loop_name,
            inputs={'declared': declared, 'packaged_unitary': True})

def _recognize_gem_name(group, air_loop, audit):
    name = air_loop.nameString()
    candidate = name.split(' | ')[0]
    try:
        row = catalog.resolve(candidate)
        group['catalog_name'] = row['id']
        group['family'] = row['family']
        group['evidence'].append(f"air loop name resolves to catalog entry '{row['id']}'")
        return
    except ValueError:
        pass  # not a gem catalog name
    m = re.match(r'(sys_\d)\|', name)
    if m:
        group['family_guess'] = PIPE_NAME_FAMILIES.get(m.group(1))
        group['evidence'].append(f"legacy NECB pipe name ({m.group(1)})")
        if audit is not None:
            audit.info('characterize', 'legacy NECB pipe-named loop recognized',
                       target=name, value=group['family_guess'])


def _base_group(zone_names, air_loop_name):
    return {'zones': zone_names, 'air_loop': air_loop_name,
            'family': None, 'catalog_name': None, 'family_guess': None,
            'heated': False, 'cooled': False,
            'heating_energy_types': [], 'cooling_energy_types': [],
            # IDD types of components that can heat or cool but that no
            # scanner recognised. `heated`/`cooled` False is a POSITIVE
            # finding only while this is empty (8.4.x.1.(5), D-115).
            'unclassified_conditioning': [],
            # {zone: {'heated', 'cooled'}}: presence per ZONE, which a block
            # decides 8.4.x.1.(5) on (#282). `heated`/`cooled` above are the
            # group's union.
            'zone_presence': {},
            'heat_pump': False, 'heat_pump_sources': [], 'heat_pump_source_loops': [],
            'heat_pump_source_unclassified': False,
            'resolved_heat_pump': False, 'resolved_heat_pump_sources': [],
            'resolved_heat_pump_source_unclassified': False,
            'unpaired_cooling_plant_heat_pumps': [],
            # A heat pump HEATS the water this group's hydronic coils,
            # baseboards or terminals draw on (a heat-pump hot-water plant).
            # `heat_pump` cannot say that: a DX heat-pump coil on the air
            # loop sets it too, beside hot-water baseboards on a boiler
            # (Fable, review of #252).
            'hydronic_heat_pump': False,
            'terminal_type': 'none',
            # The MEDIUM of the loop's own heating coil, which
            # `heating_energy_types` cannot express: that is the fuel
            # resolved THROUGH the plant, so a `Coil:Heating:Water` on a
            # gas boiler and a `Coil:Heating:Gas` burner both read
            # 'NaturalGas'. Two independent agent reads named losing
            # this as the recipe identifier's primary error (2026-11-04).
            'supply_heating_media': [],
            'zonal_units': [], 'loop_dx_cooling': False,
            # Symmetric with `loop_dx_cooling` and needed separately: `cooled`
            # alone cannot say the LOOP cools, because zonal units set it too.
            'loop_hydronic_cooling': False,
            'loop_hydronic_cooling_supply': False,
            'baseboard_media': [],
            # Does the loop RECOVER heat from its exhaust? Two catalogue rows
            # differ ONLY by this — `PVAV with gas boiler reheat` and `PVAV
            # with gas boiler reheat and plate HRV` — and without the fact the
            # scorer cannot tell them apart. It chose the HRV variant for a
            # loop with no heat exchanger at all, adding 48.64 GJ/yr of
            # recovery to a building that has none (#214).
            'loop_heat_recovery': False,
            # Does the loop run on 100% outdoor air in OPERATION (#259)? Not
            # `ventilation_sized`, which reads the SIZING flags only.
            'loop_full_outdoor_air': False,
            'packaged_unitary': False, 'ventilation_sized': False,
            'declared_equipment_class': None,
            'cooling_plants': [],
            'design_cooling_kw': 0.0, 'cooling_capacity_complete': True,
            'dcv': False, 'system_outdoor_air_method': None,
            'evidence': []}


def _schedule_minimum(schedule):
    """The lowest value a constant or ruleset schedule takes, or None when it
    is another kind (a compact or interval schedule is not read here)."""
    constant = opt(schedule.to_ScheduleConstant())
    if constant is not None:
        return constant.value()
    ruleset = opt(schedule.to_ScheduleRuleset())
    if ruleset is None:
        return None
    days = [ruleset.defaultDaySchedule()] + [r.daySchedule() for r in ruleset.scheduleRules()]
    values = [v for day in days for v in day.values()]
    return min(values) if values else None


def _outdoor_air_facts(group, air_loop, audit):
    """8.4.4.15.(2) (2025: 8.4.5.15.(2)): the demand-control-ventilation strategy of
    the PROPOSED air loop has to be reproduced in the reference building, so the
    facts dict has to carry it across the teardown that replaces the loop.
    EnergyPlus expresses the strategy on Controller:MechanicalVentilation as the
    DCV flag plus the system outdoor-air method (ZoneSum = occupancy-based,
    IndoorAirQualityProcedure = CO2-based) — both are recorded."""
    oa_system = opt(air_loop.airLoopHVACOutdoorAirSystem())
    if oa_system is None:
        return

    mech = oa_system.getControllerOutdoorAir().controllerMechanicalVentilation()
    group['dcv'] = mech.demandControlledVentilation()
    group['system_outdoor_air_method'] = mech.systemOutdoorAirMethod()

    # Heat recovery, read here because this is where the OA system is already
    # in hand. `HeatExchangerAirToAirSensibleAndLatent` is the air-to-air
    # recovery device the SDK models on an OA stream.
    #
    # BEFORE the `dcv` early return below, deliberately: that return exists to
    # skip the DCV evidence, and putting this after it would leave
    # `loop_heat_recovery` silently False on every loop without
    # demand-controlled ventilation — which is most of them.
    for component in oa_system.oaComponents():
        if component.to_HeatExchangerAirToAirSensibleAndLatent(
                ).is_initialized():
            group['loop_heat_recovery'] = True
            group['evidence'].append(
                f'heat recovery: {component.nameString()}')
            break

    # Does the loop RUN on 100% outdoor air? #259: a unit whose controller's
    # minimum outdoor-air FRACTION schedule is 1 every hour mixes no return
    # air, whatever its sizing says. Read from the schedule's own values, so
    # a fraction below 1 at any hour of a ruleset is not 100%. Before the
    # `dcv` early return for the same reason as recovery above.
    fraction = opt(oa_system.getControllerOutdoorAir().minimumFractionofOutdoorAirSchedule())
    if fraction is not None and _schedule_minimum(fraction) is not None \
            and _schedule_minimum(fraction) >= 1.0:
        group['loop_full_outdoor_air'] = True
        group['evidence'].append(
            f'100% outdoor air: minimum outdoor-air fraction schedule '
            f'{fraction.nameString()} is 1 every hour')

    if not group['dcv']:
        return

    group['evidence'].append(
        f"demand-controlled ventilation enabled ({group['system_outdoor_air_method']})")
    if audit is not None:
        audit.info('characterize', 'proposed air loop carries demand-controlled ventilation',
                   target=air_loop.nameString(), value=group['system_outdoor_air_method'],
                   inputs={'demand_controlled_ventilation': True})


# (cast, fuel_of(coil, plant_by_name), hp_kind) — hp_kind False means "never a
# heat pump AND never a plant heat pump" (gas coils), None means "not a heat
# pump itself but its plant may BE one" (electric/hydronic coils), exactly the
# Ruby false/nil split.
HYDRONIC_HEATING_COIL_CASTS = (
    'to_CoilHeatingWater',
    'to_CoilHeatingWaterBaseboard',
    'to_CoilHeatingWaterBaseboardRadiant',
    'to_CoilHeatingFourPipeBeam',
    'to_CoilHeatingLowTempRadiantConstFlow',
    'to_CoilHeatingLowTempRadiantVarFlow',
)
HYDRONIC_COOLING_COILS = {
    'to_CoilCoolingWater': 'autosized_load',
    'to_CoilCoolingCooledBeam': None,
    'to_CoilCoolingFourPipeBeam': None,
    'to_CoilCoolingLowTempRadiantConstFlow': None,
    'to_CoilCoolingLowTempRadiantVarFlow': 'design_capacity',
    'to_CoilCoolingWaterPanelRadiant': 'design_capacity',
}


def _hydronic_coil_fuels(coil, plant_by_name):
    """A FORWARD REFERENCE, not a redundant alias.

    `HEATING_COILS` is built at module level immediately below and holds this
    function OBJECT, but `_hydronic_fuels` is defined several hundred lines
    further down. Naming it directly in that list raises `NameError` at import;
    this wrapper defers the lookup to call time. Fable read it as "a one-line
    alias with no purpose" in its re-review of #172 precisely because nothing
    said otherwise, and deleting it breaks `import btap.modeling.hvac.classify`.
    """
    return _hydronic_fuels(coil, plant_by_name)


HEATING_COILS = [
    ('to_CoilHeatingGas', lambda c, _p: c.fuelType(), False),
    # MultiStage is specifically gas-fired and has no fuelType accessor.
    ('to_CoilHeatingGasMultiStage', lambda _c, _p: 'NaturalGas', False),
    ('to_CoilHeatingDXMultiSpeed', lambda _c, _p: 'Electricity', 'air'),
    ('to_CoilHeatingElectric', lambda _c, _p: 'Electricity', None),
    ('to_CoilHeatingElectricMultiStage', lambda _c, _p: 'Electricity', None),
    ('to_CoilHeatingDesuperheater', lambda _c, _p: 'Electricity', False),
    ('to_CoilHeatingDXSingleSpeed', lambda _c, _p: 'Electricity', 'air'),
    ('to_CoilHeatingDXVariableSpeed', lambda _c, _p: 'Electricity', 'air'),
    ('to_CoilHeatingWaterToAirHeatPumpEquationFit', lambda _c, _p: 'Electricity', 'water_to_air'),
    ('to_CoilHeatingWaterToAirHeatPumpVariableSpeedEquationFit',
     lambda _c, _p: 'Electricity', 'water_to_air'),
    ('to_CoilHeatingDXVariableRefrigerantFlow', lambda _c, _p: 'Electricity', 'air'),
    ('to_CoilHeatingDXVariableRefrigerantFlowFluidTemperatureControl',
     lambda _c, _p: 'Electricity', 'air'),
] + [
    (cast, _hydronic_coil_fuels, None)
    for cast in HYDRONIC_HEATING_COIL_CASTS
]


SUPPLY_HEATING_MEDIA = {
    'to_CoilHeatingGas': 'combustion',
    'to_CoilHeatingGasMultiStage': 'combustion',
    'to_CoilHeatingElectric': 'electric',
    'to_CoilHeatingElectricMultiStage': 'electric',
    'to_CoilHeatingDesuperheater': 'refrigerant',
    'to_CoilHeatingDXSingleSpeed': 'refrigerant',
    'to_CoilHeatingDXMultiSpeed': 'refrigerant',
    'to_CoilHeatingDXVariableSpeed': 'refrigerant',
    'to_CoilHeatingWaterToAirHeatPumpEquationFit': 'refrigerant',
    'to_CoilHeatingWaterToAirHeatPumpVariableSpeedEquationFit': 'refrigerant',
    'to_CoilHeatingDXVariableRefrigerantFlow': 'refrigerant',
    'to_CoilHeatingDXVariableRefrigerantFlowFluidTemperatureControl':
        'refrigerant',
}
# Hydronic comes from HYDRONIC_HEATING_COIL_CASTS, NOT from a substring of the
# cast name: 'to_CoilHeatingWaterToAirHeatPumpEquationFit' contains "Water" and
# is a REFRIGERANT coil. That tuple already draws the line correctly, so it
# stays the one source of truth and this table does not repeat it.


def _scan_heating_component(group, comp, plant_by_name, evidence, supply=False):
    for cast, fuel_of, hp_kind in HEATING_COILS:
        coil = _try_cast(comp, cast)
        if coil is None:
            continue

        group['heated'] = True
        _union(group['heating_energy_types'], _array(fuel_of(coil, plant_by_name)))
        if supply:
            medium = ('hydronic' if cast in HYDRONIC_HEATING_COIL_CASTS
                      else SUPPLY_HEATING_MEDIA.get(cast))
            if medium is not None:
                _union(group['supply_heating_media'], [medium])
        _record_heat_pump(group, hp_kind, coil)
        if hp_kind is None:  # hydronic coils: plant may BE a heat pump
            _record_plant_heat_pump(group, coil, plant_by_name)
        group['evidence'].append(f"heated: {evidence}")
        return True
    return False


def _record_plant_heat_pump(group, coil, plant_by_name):
    """8.4.4.13.(2) reaches a heat pump that "supplies ... conditioned water to a
    hydronic loop" — a PLANT heat pump serving coils/baseboards/fan coils, not
    just a coil-level unit. When the plant a hydronic coil draws from carries
    a heat pump, the group is a heat-pump group and the plant's annotated
    source kind ('air' / 'external' / 'water_loop') governs the D-37 redirect
    split (D-58)."""
    if coil is None:
        return

    loop = opt(coil.plantLoop()) if hasattr(coil, 'plantLoop') else None
    if loop is None:
        return

    plant = plant_by_name.get(loop.nameString())
    if not (plant and plant['heat_pump']):
        return

    group['heat_pump'] = True
    if 'heating' in (plant.get('heat_pump_modes') or ()):
        group['hydronic_heat_pump'] = True
    contributors = plant.get('heat_pump_contributors') or []
    for contributor in contributors:
        source = contributor['source']
        if source is None:
            group['heat_pump_source_unclassified'] = True
        else:
            _union(group['heat_pump_sources'], [source])

        if contributor['resolved']:
            group['resolved_heat_pump'] = True
            if source is None:
                group['resolved_heat_pump_source_unclassified'] = True
            else:
                _union(group['resolved_heat_pump_sources'], [source])
        elif contributor['mode'] == 'cooling':
            _union(
                group['unpaired_cooling_plant_heat_pumps'],
                [{'name': contributor['name'], 'source': source}])

        source_loop = contributor.get('source_loop')
        if source_loop is not None:
            _union(group['heat_pump_source_loops'], [source_loop])
    group['evidence'].append(
        f"plant heat pump on '{plant['name']}'")


def _record_hydronic_plant(group, coil, key):
    if coil is None or not hasattr(coil, 'plantLoop'):
        return
    loop = opt(coil.plantLoop())
    if loop is not None:
        _union(group[key], [loop.nameString()])


def _record_heat_pump(group, hp_kind, unit):
    """D-37 (Note A-8.4.4.13): heat-pump SOURCE matters for the 8.4.4.13
    reference redirect — water-LOOP (internal loop, aux boiler/tower
    allowed) stays on Table -A; air/water/ground-SOURCE redirects."""
    if not hp_kind:
        return

    group['heat_pump'] = True
    group['resolved_heat_pump'] = True
    source = (_water_to_air_hp_source(unit)
              if hp_kind == 'water_to_air' else 'air')
    if source is None:
        group['heat_pump_source_unclassified'] = True
        group['resolved_heat_pump_source_unclassified'] = True
    else:
        _union(group['heat_pump_sources'], [source])
        _union(group['resolved_heat_pump_sources'], [source])
    # 8.4.4.13.(2)(g)(ii) needs "all the heat pumps connected to the same
    # water loop" — record the source-loop NAME so the aux-fuel election can
    # aggregate across zone groups sharing it (D-52).
    if not (hp_kind == 'water_to_air' and hasattr(unit, 'plantLoop')):
        return

    loop = unit.plantLoop()
    if loop.is_initialized():
        _union(group['heat_pump_source_loops'], [loop.get().nameString()])


GROUND_HX_CASTS = ('to_GroundHeatExchangerVertical', 'to_GroundHeatExchangerHorizontalTrench')


def _external_source_loop(loop):
    """Note A-8.4.4.13's boundary evidence: ground HX / district / temperature-
    source components mean the loop is fed by EXTERNAL water or ground
    (water-/ground-source); otherwise it is an internal water loop (aux
    boiler and/or heat-rejection device explicitly allowed)."""
    for c in loop.supplyComponents():
        if (any(_try_cast(c, cast) is not None for cast in GROUND_HX_CASTS) or
                _district_heating(c) or
                c.to_DistrictCooling().is_initialized() or
                (hasattr(c, 'to_PlantComponentTemperatureSource') and
                 c.to_PlantComponentTemperatureSource().is_initialized())):
            return True
    return False


def _water_to_air_hp_source(coil):
    """Classify a water-to-air heat pump by its SOURCE loop per Note
    A-8.4.4.13 (see _external_source_loop)."""
    loop = opt(coil.plantLoop()) if coil is not None and hasattr(coil, 'plantLoop') else None
    if loop is None:
        return None

    return 'external' if _external_source_loop(loop) else 'water_loop'


def _annotate_heat_pump_plants(model, plant_by_name):
    """Classify each heat-pump PLANT's source per Note A-8.4.4.13 (D-58): the HP
    object's source-side loop carries the evidence — external components =>
    'external' (water/ground source); a plain internal loop => 'water_loop';
    an air-source equipment class => 'air'; no loop on a water-source class
    leaves the source unclassified under D-37. The source loop is flagged
    (`hp_source_loop`) so purchased-energy detection skips it: a district
    object standing in for a ground field (the legacy GLHX pattern)
    is not purchased heating for the building."""
    for loop in model.getPlantLoops():
        plant = plant_by_name.get(loop.nameString())
        if not (plant and plant['heat_pump']):
            continue

        contributors = []
        for comp in loop.supplyComponents():
            hp_facts = _plant_heat_pump(comp, loop)
            if hp_facts is None:
                continue
            hp, mode, _fuel, source_kind = hp_facts
            source = None
            source_loop = None
            if source_kind == 'air':
                source = 'air'
            elif (source_kind == 'condenser'
                  and hasattr(hp, 'condenserType')
                  and hp.condenserType() != 'WaterSource'):
                source = 'air'
            else:
                if hasattr(hp, 'sourcePlantLoop'):
                    secondary = opt(hp.sourcePlantLoop())
                elif hasattr(hp, 'secondaryPlantLoop'):
                    secondary = opt(hp.secondaryPlantLoop())
                else:
                    secondary = None
                if secondary is not None:
                    source_loop = secondary.nameString()
                    src_plant = plant_by_name.get(source_loop)
                    if src_plant is not None:
                        src_plant['hp_source_loop'] = True
                    source = ('external' if _external_source_loop(secondary)
                              else 'water_loop')

            contributors.append({
                'name': hp.nameString(),
                'mode': mode,
                'resolved': _plant_heat_pump_has_heating_side(hp, mode),
                'source': source,
                'source_loop': source_loop,
            })

        plant['heat_pump_contributors'] = contributors
        sources = [row['source'] for row in contributors
                   if row['source'] is not None]
        plant['hp_source'] = next(
            (source for source in ('external', 'air', 'water_loop')
             if source in sources),
            None)
        source_loops = list(dict.fromkeys(
            row['source_loop'] for row in contributors
            if row['source_loop'] is not None))
        plant['hp_source_loop_names'] = source_loops
        plant['hp_source_loop_name'] = (
            source_loops[0] if source_loops else None)


#: Demand-side plumbing: what a loop carries besides the equipment it feeds.
_PLUMBING_IDD_PREFIXES = ('OS_Node', 'OS_Pipe_', 'OS_Connector_', 'OS_Pump_',
                          'OS_HeaderedPumps_')


def _feeds_only_absorption_generators(loop):
    """Every consumer on `loop`'s demand side is an absorption chiller's
    generator: the loop's heat drives cooling and heats no zone."""
    consumers = [c for c in loop.demandComponents()
                 if not c.iddObjectType().valueName().startswith(_PLUMBING_IDD_PREFIXES)]
    return bool(consumers) and all(
        any(_try_cast(c, cast) is not None for cast in ABSORPTION_CHILLER_CASTS)
        for c in consumers)


def _annotate_absorption_chiller_plants(model, plant_by_name):
    """Attribute an absorption chiller's generator energy to its cooling loop.

    Each absorption plant also records ``absorption_generators``, one entry per
    chiller: ``{'chiller', 'type', 'generator_loop', 'fuels'}`` (a chiller
    with no generator loop, or one this scan did not classify, has
    ``fuels == []``). A generator loop whose only consumers are absorption
    generators is marked ``absorption_generator_loop``: purchased heat on it
    is the cooling system's energy, not the building's heating."""
    for loop in model.getPlantLoops():
        plant = plant_by_name.get(loop.nameString())
        if not (plant and any(t.startswith('absorption')
                              for t in plant['chiller_types'])):
            continue

        generator_fuels = []
        generators = []
        for comp in loop.supplyComponents():
            chiller, kind = next(
                ((unit, kind) for cast, kind in ABSORPTION_CHILLER_CASTS.items()
                 if (unit := _try_cast(comp, cast)) is not None),
                (None, None))
            if chiller is None:
                continue
            generator = opt(chiller.generatorLoop())
            source = (plant_by_name.get(generator.nameString())
                      if generator is not None else None)
            generators.append({
                'chiller': chiller.nameString(), 'type': kind,
                'generator_loop': generator.nameString() if generator is not None else None,
                'fuels': list(source['fuels']) if source is not None else []})
            if source is not None:
                _union(generator_fuels, source['fuels'])
                if _feeds_only_absorption_generators(generator):
                    source['absorption_generator_loop'] = True

        plant['absorption_generators'] = generators
        _union(plant['fuels'], generator_fuels or ['Unknown'])


def _hydronic_cooling_coil(comp):
    for cast, capacity_kind in HYDRONIC_COOLING_COILS.items():
        coil = _try_cast(comp, cast)
        if coil is not None:
            return coil, capacity_kind
    return None


def _hydronic_cooling_kw(coil, capacity_kind):
    """The design cooling load of a hydronic coil, by its registered kind.

    Both the air-loop scan and the zonal merge need this, and until #176 item 2
    each had its own copy: `_scan_cooling_component` read `capacity_kind` from
    `HYDRONIC_COOLING_COILS` while `_add_zonal_cooling_capacity` hand-wrote
    `to_CoilCoolingWater`, `to_CoilCoolingWaterPanelRadiant` and
    `to_CoilCoolingLowTempRadiantVarFlow` branches of its own. They agreed, but
    adding a seventh hydronic coil to the registry would have been silently
    half-applied — counted on an air loop and dropped in a zone.

    A kind of None means the coil carries no capacity this tool can read, which
    is what `HYDRONIC_COOLING_COILS` records for the beams and the constant-flow
    radiant coil. The caller treats that as incomplete, exactly as an
    unrecognised coil.
    """
    if capacity_kind == 'autosized_load':
        return _optional_kw(None, coil.autosizedDesignCoilLoad())
    if capacity_kind == 'design_capacity':
        return _optional_kw(
            coil.coolingDesignCapacity(),
            _autosized_when_sized(coil, 'autosizedCoolingDesignCapacity'))
    return None


#: DX cooling coils the classifier recognises as COOLING without reading a
#: capacity. Taken from the SDK's class list (`$SDK/Python/openstudio*.py`):
#: every `CoilCoolingDX*` component class not read with a capacity above.
DX_COOLING_CAPACITY_UNREAD = (
    'to_CoilCoolingDX',
    'to_CoilCoolingDXTwoStageWithHumidityControlMode',
    'to_CoilCoolingDXSingleSpeedThermalStorage',
)

#: CoilSystem wrappers and the accessor of the cooling coil each holds. The
#: SDK declares `coolingCoil()` non-optional on all three.
COIL_SYSTEM_COOLING = (
    'to_CoilSystemCoolingDXHeatExchangerAssisted',
    'to_CoilSystemCoolingWaterHeatExchangerAssisted',
    'to_CoilSystemCoolingWater',
)


def _coil_system_cooling_coil(comp):
    for cast in COIL_SYSTEM_COOLING:
        system = _try_cast(comp, cast)
        if system is not None:
            return system.coolingCoil()
    return None


#: A component of these IDD families can heat or cool. One the scanners do not
#: recognise is recorded in `unclassified_conditioning`, because 8.4.x.1.(5)'s
#: presence rule must not read an UNRECOGNISED coil as "no heating" or
#: "no cooling" (Fable, PR #280).
CONDITIONING_IDD = re.compile(
    r'^OS_(Coil_(Heating|Cooling)|CoilSystem|Coil_UserDefined|EvaporativeCooler'
    r'|AirLoopHVAC_Unitary)')

#: Zone equipment that neither heats nor cools a zone, so an unmatched one is
#: not a classifier miss: exhaust, ventilation, energy recovery, a
#: dehumidifier and a heat-pump WATER heater (service water). Every other
#: `ZoneHVACComponent` subclass the SDK declares is either in `ZONAL` or, when
#: it appears, unclassified conditioning (an ideal-loads system or a
#: refrigeration air chiller).
NON_CONDITIONING_ZONE_EQUIPMENT = frozenset({
    'OS_Fan_ZoneExhaust',
    'OS_ZoneHVAC_EnergyRecoveryVentilator',
    'OS_ZoneHVAC_Dehumidifier_DX',
    'OS_ZoneVentilation_DesignFlowRate',
    'OS_ZoneVentilation_WindandStackOpenArea',
    'OS_WaterHeater_HeatPump',
    'OS_WaterHeater_HeatPump_WrappedCondenser',
})


#: Zone equipment families that can condition a zone. Every air terminal the
#: SDK declares is in `TERMINALS`, so an air terminal never reaches here.
ZONE_CONDITIONING_IDD = re.compile(
    r'^OS_(ZoneHVAC|AirLoopHVAC_UnitarySystem|Refrigeration_AirChiller)')


def _outdoor_air_stream_components(air_loop):
    """The components in an air loop's outdoor-air stream: its own OA
    system's `oaComponents()`, plus those of the dedicated outdoor-air system
    that OA system is attached to, if any. Both accessors are declared
    `boost::optional` in the SDK headers."""
    out = []
    oa_system = opt(air_loop.airLoopHVACOutdoorAirSystem())
    if oa_system is None:
        return out
    out.extend(oa_system.oaComponents())
    dedicated = opt(oa_system.airLoopHVACDedicatedOutdoorAirSystem())
    if dedicated is not None:
        out.extend(dedicated.airLoopHVACOutdoorAirSystem().oaComponents())
    return out


def _record_unclassified(group, comp):
    if comp is None:
        return
    idd = comp.iddObjectType().valueName()
    if CONDITIONING_IDD.match(idd):
        _union(group['unclassified_conditioning'], [idd])


def _scan_cooling_component(group, comp, plant_by_name, evidence,
                            supply=False):
    kw = None
    fuels = None
    hp = None
    hp_unit = None
    plant_coil = None
    if comp.to_CoilCoolingDXSingleSpeed().is_initialized():
        c = comp.to_CoilCoolingDXSingleSpeed().get()
        fuels = 'Electricity'
        kw = _optional_kw(c.ratedTotalCoolingCapacity(), c.autosizedRatedTotalCoolingCapacity())
    elif comp.to_CoilCoolingDXMultiSpeed().is_initialized():
        # a staged coil's TOTAL capacity is its TOP stage (E+ stages are cumulative)
        stages = comp.to_CoilCoolingDXMultiSpeed().get().stages()
        top = stages[-1] if stages else None
        fuels = 'Electricity'
        kw = (_optional_kw(top.grossRatedTotalCoolingCapacity(),
                           top.autosizedGrossRatedTotalCoolingCapacity())
              if top is not None else None)
    elif comp.to_CoilCoolingDXTwoSpeed().is_initialized():
        c = comp.to_CoilCoolingDXTwoSpeed().get()
        fuels = 'Electricity'
        kw = _optional_kw(c.ratedHighSpeedTotalCoolingCapacity(),
                          c.autosizedRatedHighSpeedTotalCoolingCapacity())
    elif comp.to_CoilCoolingDXVariableSpeed().is_initialized():
        c = comp.to_CoilCoolingDXVariableSpeed().get()
        fuels = 'Electricity'
        kw = _optional_kw(c.grossRatedTotalCoolingCapacityAtSelectedNominalSpeedLevel(),
                          c.autosizedGrossRatedTotalCoolingCapacityAtSelectedNominalSpeedLevel())
    elif (hydronic := _hydronic_cooling_coil(comp)) is not None:
        c, capacity_kind = hydronic
        group['loop_hydronic_cooling'] = True
        # #221: `loop_hydronic_cooling` is set from BOTH the supply scan and
        # `_terminal_facts`, so it cannot answer "does the AIR HANDLER cool?".
        # The identifier needs that question answered, because it reads
        # `loop_dx_cooling` alone and calls everything else zonal — telling a
        # chilled-water air handler that its loop has no cooling coil.
        #
        # Scoped the same way `supply_heating_media` is, by the call site
        # rather than by inspecting the coil: a terminal reheat or cooled-beam
        # coil is not the loop's coil, and only the caller knows which path it
        # is walking. OR-ing the two flags would trade this false negative for
        # a false positive.
        if supply:
            group['loop_hydronic_cooling_supply'] = True
        fuels = _hydronic_fuels(c, plant_by_name)
        plant_coil = c
        kw = _hydronic_cooling_kw(c, capacity_kind)
    elif comp.to_CoilCoolingWaterToAirHeatPumpEquationFit().is_initialized():
        c = comp.to_CoilCoolingWaterToAirHeatPumpEquationFit().get()
        fuels = 'Electricity'
        hp = 'water_to_air'
        hp_unit = c
        kw = _optional_kw(c.ratedTotalCoolingCapacity(), c.autosizedRatedTotalCoolingCapacity())
    elif comp.to_CoilCoolingWaterToAirHeatPumpVariableSpeedEquationFit().is_initialized():
        c = comp.to_CoilCoolingWaterToAirHeatPumpVariableSpeedEquationFit().get()
        fuels = 'Electricity'
        hp = 'water_to_air'
        hp_unit = c
        kw = _optional_kw(
            c.grossRatedTotalCoolingCapacityAtSelectedNominalSpeedLevel(),
            _autosized_when_sized(
                c,
                'autosizedGrossRatedTotalCoolingCapacityAtSelectedNominalSpeedLevel'))
    elif comp.to_CoilCoolingDXVariableRefrigerantFlow().is_initialized():
        c = comp.to_CoilCoolingDXVariableRefrigerantFlow().get()
        fuels = 'Electricity'
        hp = 'air'
        kw = _optional_kw(
            c.ratedTotalCoolingCapacity(),
            _autosized_when_sized(c, 'autosizedRatedTotalCoolingCapacity'))
    elif comp.to_CoilCoolingDXVariableRefrigerantFlowFluidTemperatureControl().is_initialized():
        c = comp.to_CoilCoolingDXVariableRefrigerantFlowFluidTemperatureControl().get()
        fuels = 'Electricity'
        hp = 'air'
        kw = _optional_kw(
            c.ratedTotalCoolingCapacity(),
            _autosized_when_sized(c, 'autosizedRatedTotalCoolingCapacity'))
    elif comp.to_EvaporativeCoolerDirectResearchSpecial().is_initialized():
        fuels = 'Electricity'
        kw = 0.0
    elif _try_cast(comp, 'to_EvaporativeCoolerIndirectResearchSpecial') is not None:
        # Indirect evaporative cooling, like the direct one above: it cools,
        # its fan and pump are electric, and it has no rated capacity to read.
        fuels = 'Electricity'
        kw = 0.0
    elif any(_try_cast(comp, cast) is not None for cast in DX_COOLING_CAPACITY_UNREAD):
        # DX cooling whose capacity this tool does not read: it cools, and the
        # capacity is marked incomplete rather than guessed.
        fuels = 'Electricity'
    elif (inner := _coil_system_cooling_coil(comp)) is not None:
        # A CoilSystem wrapper holds the coil that does the cooling.
        return _scan_cooling_component(group, inner, plant_by_name, evidence,
                                       supply=supply)
    else:
        return False

    group['cooled'] = True
    _union(group['cooling_energy_types'], _array(fuels))
    _record_heat_pump(group, hp, hp_unit)
    _record_hydronic_plant(group, plant_coil, 'cooling_plants')
    _record_plant_heat_pump(group, plant_coil, plant_by_name)
    # The Table 8.4.4.7.-A residential parenthetical needs to know whether the
    # LOOP's own DX cools the zones (an air-cooled unitary/packaged shape) —
    # a fact, where the family string is only a name (D-58).
    if re.search(r'Coil_Cooling_DX', comp.iddObjectType().valueName()):
        group['loop_dx_cooling'] = True
    group['evidence'].append(f"cooled: {evidence}")
    if kw is None:
        group['cooling_capacity_complete'] = False
    else:
        group['design_cooling_kw'] += kw
    return True


def _hydronic_fuels(coil, plant_by_name):
    loop = coil.plantLoop()
    if not loop.is_initialized():
        return 'Unknown'

    plant = plant_by_name.get(loop.get().nameString())
    if plant is None or not plant['fuels']:
        return 'Unknown'

    return plant['fuels']


def _optional_kw(hard, autosized):
    for value in (hard, autosized):
        if value is None:
            continue
        if not hasattr(value, 'is_initialized'):
            return float(value) / 1000.0
        if value.is_initialized():
            return float(value.get()) / 1000.0
    return None


def _autosized_when_sized(component, accessor):
    if not component.model().sqlFile().is_initialized():
        return None
    return getattr(component, accessor)()


# ---------------- 8.4.4.13.(2)(g) heating-election inventory (D-52) ----------------

BASEBOARD_VARIABLE = 'Baseboard Total Heating Energy'
COIL_VARIABLE = 'Heating Coil Heating Energy'
RADIANT_VARIABLE = 'Zone Radiant HVAC Heating Energy'
#: The two plant-side sums that apportion a hybrid plant's delivered heat
#: between its heating heat pump(s) and its boiler(s).
PLANT_HEAT_PUMP_VARIABLE = 'Heat Pump Load Side Heat Transfer Energy'
BOILER_VARIABLE = 'Boiler Heating Energy'

DX_HEATING_CASTS = ('to_CoilHeatingDXSingleSpeed', 'to_CoilHeatingDXMultiSpeed',
                    'to_CoilHeatingDXVariableSpeed', 'to_CoilHeatingWaterToAirHeatPumpEquationFit',
                    'to_CoilHeatingWaterToAirHeatPumpVariableSpeedEquationFit',
                    'to_CoilHeatingDXVariableRefrigerantFlow',
                    'to_CoilHeatingDXVariableRefrigerantFlowFluidTemperatureControl')
AUX_COIL_FUELS = {
    'to_CoilHeatingGas': 'fuel',
    'to_CoilHeatingGasMultiStage': 'NaturalGas',
    'to_CoilHeatingElectric': 'Electricity',
    'to_CoilHeatingElectricMultiStage': 'Electricity',
    'to_CoilHeatingDesuperheater': 'Electricity',
    **{cast: 'hydronic' for cast in HYDRONIC_HEATING_COIL_CASTS},
}


def heating_election_inventory(model):
    """The SDK-side half of the 8.4.4.13.(2)(g) auxiliary-fuel election: which
    equipment on the PROPOSED delivers space heating, under which EnergyPlus
    output variable, and on which energy type. The umbrella joins these names
    with the proposed annual run's SQL sums (this package never simulates) and
    hands the joined data back to reference_hvac as `proposed_annual`.

    :param model: openstudio.model.Model — the PROPOSED model
    :return: dict
        'loops' — { air loop name: { 'hp': [coil names], 'aux': [{'name':, 'fuel':}] } }
        'zones' — { zone name: [{'name':, 'fuel':, 'variable':, 'role': 'aux' | 'hp'}] }
        'plants' — { hot-water plant name: { 'hp': [heating heat pump names],
                     'aux': [{'name': boiler, 'fuel':}] } } for every plant
                     whose heat comes partly from a heating HEAT PUMP. A
                     hydronic `aux` entry on such a plant carries `'plant'`,
                     and the umbrella apportions that entry's delivered heat
                     between the plant's heat pump and boilers by the
                     plant's own delivered-heat split.
        All heating quantities the election compares are DELIVERED heat
        (Heating Coil Heating Energy / Baseboard Total Heating Energy /
        Zone Radiant HVAC Heating Energy), one consistent basis across fuels.

    A plant heat pump was invisible here until #244: every terminal on a
    heat-pump hot-water plant read as `aux` with the plant's fuels joined, so
    the election never ran for such a building and its audit claimed there
    was no annual data.
    """
    plants = [_plant_facts(loop, None) for loop in sorted_by_name(model.getPlantLoops())]
    plant_by_name = {p['name']: p for p in plants}
    hp_plants = _heat_pump_hot_water_plants(model)

    loops = {}
    for air_loop in sorted_by_name(model.getAirLoopHVACs()):
        entry = {'hp': [], 'aux': []}
        for comp in coils.supply_components(air_loop):
            if any(_try_cast(comp, cast) is not None for cast in DX_HEATING_CASTS):
                entry['hp'].append(comp.nameString())
            else:
                aux = _aux_coil_entry(comp, plant_by_name, hp_plants)
                if aux is not None:
                    entry['aux'].append(aux)
        if entry['hp'] or entry['aux']:
            loops[air_loop.nameString()] = entry

    zones = {}
    for zone in sorted_by_name(model.getThermalZones()):
        entries = []
        for eq in zone.equipment():
            entries.extend(_zonal_heating_entries(eq, plant_by_name, hp_plants))
        if entries:
            zones[zone.nameString()] = entries
    return {'loops': loops, 'zones': zones, 'plants': hp_plants}


def _heat_pump_hot_water_plants(model):
    """``{plant name: {'hp': [...], 'aux': [{'name', 'fuel'}]}}`` for each
    plant loop whose heat comes ONLY from heat pumps and boilers this election
    can measure.

    Only `HeatPumpPlantLoopEIRHeating` is admitted: it is the one heating plant
    heat pump whose delivered-heat output (`Heat Pump Load Side Heat Transfer
    Energy`) is verified against the EnergyPlus 25.2 catalogue. A plant with
    any OTHER heating source — another heat-pump type (the fuel-fired
    air-to-water unit reports under a different name and reads as 0 J), district
    heat, a water heater — is NOT split: attributing that heat pro rata to the
    heat pump and boiler, or reading a heat pump as 0 J, would make a false
    election (Fable, review of the election fix; #244). Those plants keep the
    pre-existing behaviour.
    """
    out = {}
    for loop in sorted_by_name(model.getPlantLoops()):
        hps, boilers, unmeasured = [], [], False
        for comp in loop.supplyComponents():
            boiler = _try_cast(comp, 'to_BoilerHotWater')
            if boiler is not None:
                boilers.append({'name': boiler.nameString(), 'fuel': boiler.fuelType()})
                continue
            eir = _try_cast(comp, 'to_HeatPumpPlantLoopEIRHeating')
            if eir is not None:
                hps.append(eir.nameString())
                continue
            # ADMIT, do not exclude: anything that is not a known passive
            # part may add heat (a stratified tank, a fluid-to-fluid heat
            # exchanger, a solar collector), and an exclusion list of three
            # let those through to be attributed pro rata (Fable, re-review).
            if comp.iddObjectType().valueName() not in _PASSIVE_PLANT_PARTS:
                unmeasured = True
        if hps and not unmeasured:
            out[loop.nameString()] = {'hp': hps, 'aux': boilers}
    return out


#: Supply-side parts that move or route water and add no heat of their own.
_PASSIVE_PLANT_PARTS = frozenset({
    'OS_Node', 'OS_Connector_Mixer', 'OS_Connector_Splitter',
    'OS_Pipe_Adiabatic', 'OS_Pipe_Indoor', 'OS_Pipe_Outdoor',
    'OS_Pump_VariableSpeed', 'OS_Pump_ConstantSpeed',
    'OS_HeaderedPumps_VariableSpeed', 'OS_HeaderedPumps_ConstantSpeed',
})


def _hydronic_plant(coil, hp_plants):
    """The heat-pump plant a hydronic coil is on, or None."""
    loop = opt(coil.plantLoop()) if hasattr(coil, 'plantLoop') else None
    name = loop.nameString() if loop is not None else None
    return name if name in hp_plants else None


def _aux_coil_entry(comp, plant_by_name, hp_plants=None):
    for cast, fuel in AUX_COIL_FUELS.items():
        coil = _try_cast(comp, cast)
        if coil is None:
            continue

        if fuel == 'fuel':
            resolved = coil.fuelType()
        elif fuel == 'hydronic':
            resolved = '+'.join(_array(_hydronic_fuels(coil, plant_by_name)))
        else:
            resolved = fuel
        entry = {'name': coil.nameString(), 'fuel': resolved}
        plant = _hydronic_plant(coil, hp_plants or {}) if fuel == 'hydronic' else None
        if plant is not None:
            entry['plant'] = plant
        return entry
    return None


def _zonal_heating_entries(eq, plant_by_name, hp_plants=None):
    high_radiant = _try_cast(eq, 'to_ZoneHVACHighTemperatureRadiant')
    if high_radiant is not None:
        return [{'name': eq.nameString(), 'fuel': high_radiant.fuelType(),
                 'variable': RADIANT_VARIABLE, 'role': 'aux'}]
    if _try_cast(eq, 'to_ZoneHVACLowTemperatureRadiantElectric') is not None:
        return [{'name': eq.nameString(), 'fuel': 'Electricity',
                 'variable': RADIANT_VARIABLE, 'role': 'aux'}]
    for cast in ('to_ZoneHVACLowTempRadiantConstFlow',
                 'to_ZoneHVACLowTempRadiantVarFlow'):
        radiant = _try_cast(eq, cast)
        if radiant is not None:
            coil = _zonal_child_coil(radiant, 'heat')
            aux = _aux_coil_entry(coil, plant_by_name, hp_plants)
            # EnergyPlus reports the radiant UNIT's delivered heat, not its
            # OpenStudio-only child coil. Do not also count the coil below.
            return ([{**aux, 'name': eq.nameString(),
                      'variable': RADIANT_VARIABLE, 'role': 'aux'}]
                    if aux is not None else [])

    if (eq.to_ZoneHVACBaseboardConvectiveElectric().is_initialized() or
            (hasattr(eq, 'to_ZoneHVACBaseboardRadiantConvectiveElectric') and
             eq.to_ZoneHVACBaseboardRadiantConvectiveElectric().is_initialized())):
        return [{'name': eq.nameString(), 'fuel': 'Electricity',
                 'variable': BASEBOARD_VARIABLE, 'role': 'aux'}]

    water_baseboard = next(
        (o for o in (getattr(eq, cast)() for cast in
                     ('to_ZoneHVACBaseboardConvectiveWater', 'to_ZoneHVACBaseboardRadiantConvectiveWater')
                     if hasattr(eq, cast))
         if o.is_initialized()),
        None)
    if water_baseboard is not None:
        coil = water_baseboard.get().heatingCoil()
        fuel = '+'.join(_array(_hydronic_fuels(coil, plant_by_name)))
        entry = {'name': eq.nameString(), 'fuel': fuel,
                 'variable': BASEBOARD_VARIABLE, 'role': 'aux'}
        water_coil = _try_cast(coil, 'to_CoilHeatingWaterBaseboard')
        plant = _hydronic_plant(water_coil, hp_plants or {}) if water_coil is not None else None
        if plant is not None:
            entry['plant'] = plant
        return [entry]

    entries = []
    for coil, role in _zonal_heating_coils(eq):
        if role == 'hp':
            entries.append({'name': coil.nameString(), 'fuel': 'Electricity',
                            'variable': COIL_VARIABLE, 'role': 'hp'})
        else:
            aux = _aux_coil_entry(coil, plant_by_name, hp_plants)
            if aux is not None:
                entries.append({**aux, 'variable': COIL_VARIABLE, 'role': 'aux'})
    return entries


ZONAL_HEATING_UNITS = (
    ('to_AirLoopHVACUnitarySystem', ('heatingCoil', 'supplementalHeatingCoil')),
    ('to_ZoneHVACPackagedTerminalAirConditioner', ('heatingCoil',)),
    ('to_ZoneHVACPackagedTerminalHeatPump', ('heatingCoil', 'supplementalHeatingCoil')),
    ('to_ZoneHVACWaterToAirHeatPump', ('heatingCoil', 'supplementalHeatingCoil')),
    ('to_ZoneHVACTerminalUnitVariableRefrigerantFlow', ('heatingCoil', 'supplementalHeatingCoil')),
    ('to_ZoneHVACFourPipeFanCoil', ('heatingCoil',)),
    ('to_ZoneHVACUnitHeater', ('heatingCoil',)),
    ('to_ZoneHVACUnitVentilator', ('heatingCoil',)),
    ('to_ZoneHVACLowTempRadiantConstFlow', ('heatingCoil',)),
    ('to_ZoneHVACLowTempRadiantVarFlow', ('heatingCoil',)),
    ('to_AirTerminalSingleDuctVAVReheat', ('reheatCoil',)),
    ('to_AirTerminalSingleDuctConstantVolumeReheat', ('reheatCoil',)),
    ('to_AirTerminalSingleDuctParallelPIUReheat', ('reheatCoil',)),
    ('to_AirTerminalSingleDuctSeriesPIUReheat', ('reheatCoil',)),
    ('to_AirTerminalSingleDuctVAVHeatAndCoolReheat', ('reheatCoil',)),
    ('to_AirTerminalSingleDuctConstantVolumeFourPipeBeam', ('heatingCoil',)),
    ('to_AirTerminalSingleDuctConstantVolumeFourPipeInduction', ('heatingCoil',)),
)


def _zonal_heating_coils(eq):
    """(coil, 'hp' | 'aux') pairs for a zonal unit or terminal. The unit's DX
    heating coil is the heat pump itself; its supplemental coil and every
    non-DX heating coil are terminal/auxiliary heating."""
    pairs = []
    for cast, accessors in ZONAL_HEATING_UNITS:
        unit = _try_cast(eq, cast)
        if unit is None:
            continue

        for accessor in accessors:
            if not hasattr(unit, accessor):
                continue

            coil = getattr(unit, accessor)()
            if hasattr(coil, 'is_initialized'):
                coil = opt(coil)
            if not hasattr(coil, 'nameString'):
                continue

            hp = any(_try_cast(coil, c) is not None for c in DX_HEATING_CASTS)
            pairs.append((coil, 'hp' if hp else 'aux'))
        break
    return pairs


TERMINALS = {
    'to_AirTerminalDualDuctConstantVolume': ('dual_duct_cv', ()),
    'to_AirTerminalDualDuctVAV': ('dual_duct_vav', ()),
    'to_AirTerminalDualDuctVAVOutdoorAir': ('dual_duct_vav_outdoor_air', ()),
    'to_AirTerminalSingleDuctVAVReheat': (
        'vav_reheat', (('reheatCoil', 'heat'),)),
    'to_AirTerminalSingleDuctVAVNoReheat': ('vav', ()),
    'to_AirTerminalSingleDuctVAVHeatAndCoolReheat': (
        'vav_heat_cool_reheat', (('reheatCoil', 'heat'),)),
    'to_AirTerminalSingleDuctVAVHeatAndCoolNoReheat': (
        'vav_heat_cool', ()),
    'to_AirTerminalSingleDuctParallelPIUReheat': (
        'parallel_piu_reheat', (('reheatCoil', 'heat'),)),
    'to_AirTerminalSingleDuctSeriesPIUReheat': (
        'series_piu_reheat', (('reheatCoil', 'heat'),)),
    'to_AirTerminalSingleDuctInletSideMixer': ('inlet_side_mixer', ()),
    'to_AirTerminalSingleDuctConstantVolumeReheat': (
        'cv_reheat', (('reheatCoil', 'heat'),)),
    'to_AirTerminalSingleDuctConstantVolumeNoReheat': ('cv', ()),
    'to_AirTerminalSingleDuctConstantVolumeCooledBeam': (
        'chilled_beam', (('coilCoolingCooledBeam', 'cool'),)),
    'to_AirTerminalSingleDuctConstantVolumeFourPipeBeam': (
        'four_pipe_beam',
        (('heatingCoil', 'heat'), ('coolingCoil', 'cool'))),
    'to_AirTerminalSingleDuctConstantVolumeFourPipeInduction': (
        'four_pipe_induction',
        (('heatingCoil', 'heat'), ('coolingCoil', 'cool'))),
}


def _terminal_facts(group, eq, plant_by_name):
    for cast, (kind, coil_accessors) in TERMINALS.items():
        unit = _try_cast(eq, cast)
        if unit is None:
            continue

        group['terminal_type'] = kind
        for accessor, side in coil_accessors:
            coil = getattr(unit, accessor)()
            if hasattr(coil, 'is_initialized'):
                coil = opt(coil)
            if coil is None:
                continue
            evidence_kind = {
                'reheatCoil': 'reheat coil',
                'coilCoolingCooledBeam': 'cooled-beam coil',
            }.get(accessor, accessor)
            evidence = f"{evidence_kind} on terminal {eq.nameString()}"
            if side == 'heat':
                found = _scan_heating_component(group, coil, plant_by_name, evidence)
            else:
                found = _scan_cooling_component(group, coil, plant_by_name, evidence)
            if not found:
                _record_unclassified(group, coil)
        return True
    return False


# ---------------- zonal equipment ----------------

ZONAL = (
    ('to_AirLoopHVACUnitarySystem', {'heat': 'coils', 'cool': 'coil'}),
    ('to_ZoneHVACBaseboardConvectiveWater', {'heat': 'hydronic', 'kind': 'baseboard'}),
    ('to_ZoneHVACBaseboardConvectiveElectric', {'heat': 'Electricity', 'kind': 'baseboard'}),
    ('to_ZoneHVACBaseboardRadiantConvectiveWater', {'heat': 'hydronic', 'kind': 'baseboard'}),
    ('to_ZoneHVACBaseboardRadiantConvectiveElectric', {'heat': 'Electricity', 'kind': 'baseboard'}),
    ('to_ZoneHVACPackagedTerminalAirConditioner', {'cool': 'Electricity', 'heat': 'coil', 'kind': 'ptac'}),
    ('to_ZoneHVACPackagedTerminalHeatPump', {'heat': 'Electricity', 'cool': 'Electricity', 'hp': True, 'kind': 'pthp'}),
    ('to_ZoneHVACFourPipeFanCoil', {'heat': 'coil', 'cool': 'coil', 'kind': 'fan_coil'}),
    ('to_ZoneHVACTerminalUnitVariableRefrigerantFlow', {'heat': 'Electricity', 'cool': 'Electricity', 'hp': True, 'kind': 'vrf_terminal'}),
    ('to_ZoneHVACUnitHeater', {'heat': 'coil', 'kind': 'unit_heater'}),
    ('to_ZoneHVACUnitVentilator', {'heat': 'coil', 'cool': 'coil', 'kind': 'unit_ventilator'}),
    ('to_ZoneHVACWaterToAirHeatPump', {'heat': 'Electricity', 'cool': 'Electricity', 'hp': True, 'kind': 'wshp'}),
    ('to_ZoneHVACCoolingPanelRadiantConvectiveWater', {'cool': 'hydronic', 'kind': 'radiant'}),
    ('to_ZoneHVACLowTempRadiantConstFlow', {'heat': 'coil', 'cool': 'coil', 'kind': 'radiant'}),
    ('to_ZoneHVACLowTempRadiantVarFlow', {'heat': 'coil', 'cool': 'coil', 'kind': 'radiant'}),
    ('to_ZoneHVACEvaporativeCoolerUnit', {'cool': 'Electricity', 'kind': 'evap_cooler'}),
    ('to_ZoneHVACHighTemperatureRadiant', {'heat': 'fuel', 'kind': 'radiant'}),
    ('to_ZoneHVACLowTemperatureRadiantElectric', {'heat': 'Electricity', 'kind': 'radiant'}),
)


# `ZONAL`'s media vocabulary -> the catalogue's `baseboard_type` vocabulary.
_BASEBOARD_MEDIA_SPELLING = {'hydronic': 'Hot Water',
                             'Electricity': 'Electric'}


def _merge_zonal_equipment(group, zone, plant_by_name, _audit):
    for eq in zone.equipment():
        if _terminal_like(eq):
            continue

        for cast, roles in ZONAL:
            unit = _try_cast(eq, cast)
            if unit is None:
                continue

            evidence = f"{eq.iddObjectType().valueName()} in {zone.nameString()}"
            if roles.get('kind'):
                _union(group['zonal_units'], [roles['kind']])
            # #221: the KIND alone said 'baseboard' for both the electric and
            # the hydronic classes, so a gas PSZ with ELECTRIC baseboards
            # scored rows whose hot-water baseboards need a boiler the
            # building has not got. The distinction is already in this
            # table — `heat` is 'Electricity' or 'hydronic' per class — and
            # was simply not carried out.
            #
            # Reported in the CATALOGUE's spelling of `baseboard_type`,
            # because that is what every consumer compares against. This
            # table says 'hydronic' and 'Electricity'; `baseboard_type` says
            # 'Hot Water' and 'Electric'.
            #
            # Translating only the hydronic half was my first version, and the
            # scorer then penalised the CORRECT electric row for "building
            # 'Electric' where the group has Electricity" — the identical
            # vocabulary mismatch that an Astra review had just found in my
            # heat-recovery test fixture. Verify a fix by asking whether the
            # right row WINS, never by asking whether the penalty fires.
            if roles.get('kind') == 'baseboard' and roles.get('heat'):
                medium = _BASEBOARD_MEDIA_SPELLING.get(
                    roles['heat'], roles['heat'])
                _union(group['baseboard_media'], [medium])
            if roles.get('heat') == 'coils':
                for coil, _role in _zonal_heating_coils(unit):
                    if not _scan_heating_component(
                            group, coil, plant_by_name, evidence):
                        _record_unclassified(group, coil)
            elif roles.get('heat'):
                fuels = _zonal_fuels(
                    unit, roles['heat'], 'heat', plant_by_name)
                if fuels is not None:
                    group['heated'] = True
                    _union(group['heating_energy_types'], fuels)
                    group['evidence'].append(f"heated: {evidence}")
                    _record_plant_heat_pump(
                        group, _zonal_water_coil(unit, 'heat'),
                        plant_by_name)
            if roles.get('cool'):
                fuels = _zonal_fuels(
                    unit, roles['cool'], 'cool', plant_by_name)
                if fuels is not None:
                    group['cooled'] = True
                    _union(group['cooling_energy_types'], fuels)
                    if roles.get('heat') == 'coils' and 'Unknown' in fuels:
                        _record_unclassified(
                            group, _zonal_child_coil(unit, 'cool'))
                    group['evidence'].append(f"cooled: {evidence}")
                    _add_zonal_cooling_capacity(group, unit)
                    water_coil = _zonal_water_coil(unit, 'cool')
                    _record_hydronic_plant(
                        group, water_coil, 'cooling_plants')
                    _record_plant_heat_pump(
                        group, water_coil, plant_by_name)
            _record_heat_pump(group,
                              _zonal_hp_kind(unit) if roles.get('hp') else None,
                              _zonal_hp_coil(unit))
            break
        else:
            idd = eq.iddObjectType().valueName()
            if (idd not in NON_CONDITIONING_ZONE_EQUIPMENT
                    and ZONE_CONDITIONING_IDD.match(idd)):
                _union(group['unclassified_conditioning'], [idd])
    return group


def _terminal_like(eq):
    return any(hasattr(eq, cast) and getattr(eq, cast)().is_initialized()
               for cast in TERMINALS)


def _zonal_hp_kind(unit):
    """PTHP/VRF terminals are air-source; ZoneHVAC WSHP units are water-to-air
    (their SOURCE loop decides 'water_loop' vs 'external' — see
    _water_to_air_hp_source)."""
    return 'water_to_air' if unit.to_ZoneHVACWaterToAirHeatPump().is_initialized() else 'air'


WTA_COIL_CASTS = ('to_CoilCoolingWaterToAirHeatPumpEquationFit',
                  'to_CoilHeatingWaterToAirHeatPumpEquationFit',
                  'to_CoilCoolingWaterToAirHeatPumpVariableSpeedEquationFit',
                  'to_CoilHeatingWaterToAirHeatPumpVariableSpeedEquationFit')


def _zonal_hp_coil(unit):
    wshp = opt(unit.to_ZoneHVACWaterToAirHeatPump())
    if wshp is None:
        return None

    for coil in (wshp.coolingCoil(), wshp.heatingCoil()):
        for cast in WTA_COIL_CASTS:
            c = _try_cast(coil, cast)
            if c is not None:
                return c
    return None


def _zonal_child_coil(unit, side):
    accessor = 'heatingCoil' if side == 'heat' else 'coolingCoil'
    if not hasattr(unit, accessor):
        return None
    coil = getattr(unit, accessor)()
    if hasattr(coil, 'is_initialized'):
        coil = opt(coil)
    return coil


def _zonal_water_coil(unit, side):
    """The hydronic child coil a zonal unit draws from its plant, if any."""
    coil = _zonal_child_coil(unit, side)
    casts = (HYDRONIC_HEATING_COIL_CASTS
             if side == 'heat' else HYDRONIC_COOLING_COILS)
    return next(
        (water_coil for cast in casts
         if (water_coil := _try_cast(coil, cast)) is not None),
        None)


def _zonal_fuels(unit, role, side, plant_by_name):
    if role == 'fuel':
        return [unit.fuelType()]
    if role in ('hydronic', 'coil'):
        coil = _zonal_child_coil(unit, side)
        if coil is None:
            return None
        if side == 'heat':
            for cast, fuel_of, _hp_kind in HEATING_COILS:
                heating_coil = _try_cast(coil, cast)
                if heating_coil is not None:
                    return _array(fuel_of(heating_coil, plant_by_name))
        else:
            water_coil = _zonal_water_coil(unit, side)
            if water_coil is not None:
                return _array(_hydronic_fuels(water_coil, plant_by_name))
            if any(_try_cast(coil, cast) is not None for cast in (
                    'to_CoilCoolingDXSingleSpeed',
                    'to_CoilCoolingDXMultiSpeed',
                    'to_CoilCoolingDXTwoSpeed',
                    'to_CoilCoolingDXVariableSpeed',
                    'to_CoilCoolingWaterToAirHeatPumpEquationFit',
                    'to_CoilCoolingWaterToAirHeatPumpVariableSpeedEquationFit',
                    'to_CoilCoolingDXVariableRefrigerantFlow',
                    'to_CoilCoolingDXVariableRefrigerantFlowFluidTemperatureControl')):
                return ['Electricity']
        return ['Unknown']
    if isinstance(role, str):  # a literal energy type ('Electricity')
        return [role]
    return ['Unknown']


def _add_zonal_cooling_capacity(group, unit):
    coil = _zonal_child_coil(unit, 'cool')
    if coil is None:
        group['cooling_capacity_complete'] = False
        return

    if coil.to_CoilCoolingDXSingleSpeed().is_initialized():
        c = coil.to_CoilCoolingDXSingleSpeed().get()
        kw = _optional_kw(c.ratedTotalCoolingCapacity(), c.autosizedRatedTotalCoolingCapacity())
    elif (hydronic := _hydronic_cooling_coil(coil)) is not None:
        kw = _hydronic_cooling_kw(*hydronic)
    elif coil.to_CoilCoolingWaterToAirHeatPumpEquationFit().is_initialized():
        c = coil.to_CoilCoolingWaterToAirHeatPumpEquationFit().get()
        kw = _optional_kw(c.ratedTotalCoolingCapacity(), c.autosizedRatedTotalCoolingCapacity())
    elif coil.to_CoilCoolingWaterToAirHeatPumpVariableSpeedEquationFit().is_initialized():
        c = coil.to_CoilCoolingWaterToAirHeatPumpVariableSpeedEquationFit().get()
        kw = _optional_kw(
            c.grossRatedTotalCoolingCapacityAtSelectedNominalSpeedLevel(),
            _autosized_when_sized(
                c,
                'autosizedGrossRatedTotalCoolingCapacityAtSelectedNominalSpeedLevel'))
    elif coil.to_CoilCoolingDXVariableRefrigerantFlow().is_initialized():
        c = coil.to_CoilCoolingDXVariableRefrigerantFlow().get()
        kw = _optional_kw(c.ratedTotalCoolingCapacity(), c.autosizedRatedTotalCoolingCapacity())
    elif coil.to_CoilCoolingDXVariableRefrigerantFlowFluidTemperatureControl().is_initialized():
        c = coil.to_CoilCoolingDXVariableRefrigerantFlowFluidTemperatureControl().get()
        kw = _optional_kw(
            c.ratedTotalCoolingCapacity(),
            _autosized_when_sized(c, 'autosizedRatedTotalCoolingCapacity'))
    else:
        kw = None
    if kw is None:
        group['cooling_capacity_complete'] = False
    else:
        group['design_cooling_kw'] += kw


def _zone_scan(group, zone_name, scan):
    """Run `scan` (a terminal or zonal-equipment pass over ONE zone) and
    record the heating and cooling IT found against that zone, while still
    OR-ing it into the group's flags exactly as before."""
    heated, cooled = group['heated'], group['cooled']
    group['heated'] = group['cooled'] = False
    scan()
    zone_heated, zone_cooled = group['heated'], group['cooled']
    group['heated'], group['cooled'] = heated or zone_heated, cooled or zone_cooled
    record = group['zone_presence'].setdefault(
        zone_name, {'heated': False, 'cooled': False})
    record['heated'] = record['heated'] or zone_heated
    record['cooled'] = record['cooled'] or zone_cooled


def _finish_zone_presence(groups):
    """PRESENCE PER ZONE (8.4.x.1.(5) is per thermal block, #282). A zone on
    an air system is heated or cooled when that system's own path is, or when
    its own terminal or zonal equipment is. The group's `heated`/`cooled`
    stay the union, which is what shared facts (plant, fuels, equipment class)
    describe. A zonal-only group is one zone, and its flags are that zone's."""
    for group in groups:
        air_heated = group.pop('air_heated', False)
        air_cooled = group.pop('air_cooled', False)
        presence = group['zone_presence']
        for zone in group['zones']:
            record = presence.setdefault(zone, {'heated': False, 'cooled': False})
            if group['air_loop'] is None:
                record['heated'], record['cooled'] = group['heated'], group['cooled']
            else:
                record['heated'] = bool(record['heated'] or air_heated)
                record['cooled'] = bool(record['cooled'] or air_cooled)


def _zonal_group(zone, plant_by_name, audit):
    group = _base_group([zone.nameString()], None)
    _merge_zonal_equipment(group, zone, plant_by_name, audit)
    group['family_guess'] = _structural_family_guess(group)
    if audit is not None:
        audit.decision('characterize', 'zonal-only group characterized', target=zone.nameString(),
                       inputs={'heated': group['heated'], 'cooled': group['cooled']},
                       value=group['family_guess'],
                       evidence='; '.join(group['evidence']))
    return group


def _structural_family_guess(group):
    """Coarse structural guess for foreign systems (gem-built groups carry exact 'family')."""
    if group['air_loop'] is not None:
        if group['terminal_type'] in (
                'chilled_beam', 'four_pipe_beam', 'four_pipe_induction'):
            return 'chilled_beam'
        if group['terminal_type'].startswith('dual_duct'):
            return 'dual_duct_vav'
        if group['terminal_type'] in (
                'vav_reheat', 'vav', 'vav_heat_cool_reheat',
                'vav_heat_cool', 'parallel_piu_reheat',
                'series_piu_reheat'):
            return 'multizone_vav'
        if group['terminal_type'] == 'cv_reheat':
            return 'multizone_cv'
        return 'central_doas_or_cv' if len(group['zones']) > 1 else 'packaged_single_zone'
    if group['heated'] and group['cooled']:
        return 'zonal_heat_cool'
    if group['heated']:
        return 'zonal_heating_only'
    if group['cooled']:
        return 'zonal_cooling_only'
    return 'unconditioned'
