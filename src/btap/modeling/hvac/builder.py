"""The public facade."""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field

from btap.modeling.hvac import catalog, performance, plants, sizing_verified, teardown, validation
from btap.modeling.hvac.components import schedules

# family -> (systems module basename, class name). Resolved LAZILY at build
# time so an unported system module never blocks importing this module or
# building the families that do exist.
FAMILIES = {
    'psz': ('psz', 'PSZ'),
    'vav_reheat': ('vav_reheat', 'VAVReheat'),
    'fan_coils': ('fan_coils', 'FanCoils'),
    'mau_ptac': ('mau_ptac', 'MauPtac'),
    'baseboards': ('baseboards_only', 'BaseboardsOnly'),
    'doas_pthp': ('doas_pthp', 'DoasPthp'),
    'ecm_ashp_baseboard': ('ashp_baseboard', 'AshpBaseboard'),
    'ecm_doas_vrf': ('doas_vrf', 'DoasVrf'),
    'ecm_hp_fancoils': ('hp_plant_fancoils', 'HpPlantFanCoils'),
    'zone_terminal': ('zone_terminal', 'ZoneTerminal'),
    'unit_heaters': ('unit_heaters', 'UnitHeaters'),
    'furnace': ('furnace', 'Furnace'),
    'evap_cooler': ('evap_cooler', 'EvapCooler'),
    'wshp': ('wshp', 'Wshp'),
    'doas': ('doas', 'Doas'),
    'vrf': ('vrf', 'Vrf'),
    'zone_ervs': ('zone_ervs', 'ZoneErvs'),
    'chilled_beams': ('chilled_beams', 'ChilledBeams'),
    'dual_duct': ('dual_duct', 'DualDuctVAV'),
    'crah': ('crah', 'Crah'),
}


@dataclass
class Result:
    system_name: str
    family: str
    air_loops: list
    control_zone: object
    #: Structured evidence a builder chose to record about a grouping decision,
    #: or None. The generic layer produces it and names no code family; a
    #: code layer interprets it. Sol's `127` required this handoff because the
    #: deciding method lives here and may not learn NECB ids.
    grouping_evidence: object = None
    #: With ``hw_plant`` / ``chw_plant``: the catalogue row the build
    #: reproduces, or None when the combination is no shipped row and so has
    #: not been through the catalogue sizing sweep (#261 step 5). The facade
    #: discloses the None case as a warning.
    catalogue_row: object = None
    #: The plant keywords this build was given (empty without them).
    plant_selection: dict = None
    #: With plant keywords: `sizing_status` — 'row', 'verified' (the
    #: plant-pair sweep sized this exact pair clean) or 'unverified', which
    #: the facade discloses.
    sizing_status: object = None
    #: Why a build whose configuration is a row or a verified pair is still
    #: 'unverified': it differs from the build the sweeps sized (e.g. in
    #: performance profile, plants or availability controls). None otherwise.
    sizing_reason: object = None
    #: Names of the ground loops this call built (D-117). Each carries the
    #: PROVISIONAL borefield until `btap.modeling.size_borefield` runs, which
    #: the facade discloses. Empty when the build made none.
    ground_loops: list = field(default_factory=list)
    #: Main plant loops built or reused by this result. The availability
    #: control pass expands this list to connected and newly-created loops.
    plant_loops: list = field(default_factory=list)
    #: What the build BUILT, as a catalogue id (#227): the row whose facets
    #: match the configuration, so a row plus options that equals another row
    #: reports that row. None when the configuration has no facets.
    canonical_id: object = None
    #: Whether `canonical_id` is a shipped catalogue row (and so has been
    #: through the catalogue sweeps) or only a minted name.
    canonical_is_row: bool = True


_ZONE_EQUIPMENT_AVAILABILITY_TYPES = (
    'AirLoopHVACUnitarySystem',
    'FanZoneExhaust',
    'WaterHeaterHeatPump',
    'WaterHeaterHeatPumpWrappedCondenser',
    'ZoneHVACBaseboardConvectiveElectric',
    'ZoneHVACBaseboardConvectiveWater',
    'ZoneHVACBaseboardRadiantConvectiveElectric',
    'ZoneHVACBaseboardRadiantConvectiveWater',
    'ZoneHVACCoolingPanelRadiantConvectiveWater',
    'ZoneHVACDehumidifierDX',
    'ZoneHVACEnergyRecoveryVentilator',
    'ZoneHVACEvaporativeCoolerUnit',
    'ZoneHVACFourPipeFanCoil',
    'ZoneHVACHighTemperatureRadiant',
    'ZoneHVACIdealLoadsAirSystem',
    'ZoneHVACLowTempRadiantConstFlow',
    'ZoneHVACLowTempRadiantVarFlow',
    'ZoneHVACLowTemperatureRadiantElectric',
    'ZoneHVACPackagedTerminalAirConditioner',
    'ZoneHVACPackagedTerminalHeatPump',
    'ZoneHVACUnitHeater',
    'ZoneHVACUnitVentilator',
    'ZoneHVACWaterToAirHeatPump',
)
_ZONE_EQUIPMENT_OPTIONAL_AVAILABILITY_TYPES = frozenset({
    'AirLoopHVACUnitarySystem',
    'FanZoneExhaust',
    'WaterHeaterHeatPump',
    'WaterHeaterHeatPumpWrappedCondenser',
    'ZoneHVACHighTemperatureRadiant',
    'ZoneHVACIdealLoadsAirSystem',
})


def _validate_availability_schedule(model, schedule, name):
    if schedule is None:
        return
    import openstudio

    if (not isinstance(schedule, openstudio.model.Schedule)
            or schedule.model() != model):
        raise ValueError(f'{name} must be an OpenStudio Schedule in the target model')


def _zone_equipment_with_availability(zone):
    """Return generated zone equipment whose SDK type has a schedule control."""
    from btap._compat import opt

    for equipment in zone.equipment():
        for type_name in _ZONE_EQUIPMENT_AVAILABILITY_TYPES:
            typed = opt(getattr(equipment, f'to_{type_name}')())
            if typed is not None:
                yield typed, type_name in _ZONE_EQUIPMENT_OPTIONAL_AVAILABILITY_TYPES
                break


def _plant_loop_closure(loops):
    """Include plant loops connected through water-to-water components."""
    from btap._compat import opt

    seen = set()
    pending = list(loops)
    while pending:
        loop = pending.pop()
        handle = str(loop.handle())
        if handle in seen:
            continue
        seen.add(handle)
        yield loop
        for component in (*loop.supplyComponents(), *loop.demandComponents()):
            water_to_water = opt(component.to_WaterToWaterComponent())
            if water_to_water is None:
                continue
            secondary = opt(water_to_water.secondaryPlantLoop())
            if secondary is not None and str(secondary.handle()) not in seen:
                pending.append(secondary)


def _set_plant_loop_availability(loop, schedule):
    """Use a PlantLoop AvailabilityManagerScheduled, its schedule control."""
    import openstudio

    from btap._compat import opt

    managers = loop.availabilityManagers()
    scheduled = [opt(manager.to_AvailabilityManagerScheduled())
                 for manager in managers]
    scheduled = [manager for manager in scheduled if manager is not None]
    # D-131: a two-pipe changeover owns its plant's availability; replacing
    # it would let the idle loop circulate and run away.
    from btap.modeling.hvac.systems import fan_coils
    if any(fan_coils.is_changeover_manager(manager) for manager in scheduled):
        return False
    changed = False
    for manager in scheduled:
        if manager.schedule().handle() == schedule.handle():
            continue
        if not manager.setSchedule(schedule):
            raise ValueError(
                f"cannot set plant-loop availability on '{loop.nameString()}'")
        changed = True
    if not scheduled:
        # A PlantLoop has no direct availabilitySchedule setter. Its normal
        # no-manager behavior is always available, so retain that default.
        if schedule.handle() == loop.model().alwaysOnDiscreteSchedule().handle():
            return False
        manager = openstudio.model.AvailabilityManagerScheduled(loop.model())
        if not manager.setSchedule(schedule) or not loop.addAvailabilityManager(manager):
            raise ValueError(
                f"cannot set plant-loop availability on '{loop.nameString()}'")
        changed = True
    return changed


def _set_zone_equipment_availability(equipment, schedule, optional_schedule):
    from btap._compat import opt

    current = equipment.availabilitySchedule()
    if optional_schedule:
        current = opt(current)
    if current is not None and current.handle() == schedule.handle():
        return False
    if not equipment.setAvailabilitySchedule(schedule):
        raise ValueError(
            f"cannot set zone-equipment availability on '{equipment.nameString()}'")
    return True


def _water_coil_handles(chw_loop):
    """Handles of the water cooling coils already on `chw_loop`, before a build."""
    if chw_loop is None:
        return set()
    from btap.modeling.hvac.systems import water_coil_design
    return {str(c.handle()) for c in water_coil_design.demand_coils(chw_loop)}


def _system_class(family):
    """Import the family's system-builder class, lazily. Returns None for an
    unregistered family; raises a clear ImportError naming the module when the
    family is registered but its module has not been ported yet."""
    entry = FAMILIES.get(family)
    if entry is None:
        return None
    module_name, class_name = entry
    qualified = f"btap.modeling.hvac.systems.{module_name}"
    try:
        module = importlib.import_module(qualified)
    except ModuleNotFoundError as error:
        if error.name == qualified:
            raise ImportError(
                f"system family '{family}' needs the module {qualified}, "
                "which is not ported yet") from error
        raise
    return getattr(module, class_name)


#: Hot-water plant options a caller may pass to ANY row with a hot-water plant.
_PLANT_SOURCE_KEYS = ('hw_source', 'hw_supply', 'hw_controls')

# ---------------------------------------------------------------------------
# Which caller `config` keys a COMPOSITE row accepts, and where they go.
#
# A composite builds each part with that part's own `config`, so before #244
# every caller key except the hot-water plant options was silently dropped:
# `config={'per_zone': True}` on a split-system composite built one shared
# unit, and a typo built the default. The rule now:
#
#   1. a key a part ACCEPTS reaches that part, and only that part, with the
#      caller's value winning over the part's own `config`;
#   2. a key NO part accepts is REFUSED, before preflight and so before any
#      teardown — never dropped;
#   3. identity and plant-STRUCTURE keys are refused outright: a part's id,
#      family or whether it builds a plant is what the composite IS, so
#      overriding one is choosing a different catalogue row;
#   4. `needs_zone_erv` is applied ONCE, by the composite, to its zones. Sent
#      to every part it would build one zone ERV per part per zone.
#
# "Accepts" means what the part's BUILDER READS, not what the catalogue rows
# of that family happen to carry. The per-family row allowlist in
# tests/modeling/test_catalog_schema.py (`FAMILY_KEYS`) was checked as the
# source and is the wrong one in both directions: builders read keys it does
# not list (`staged_coils` for psz, `mau` and `heating` for fan_coils,
# `heat_rejection` for wshp — the last two arrive through composite parts'
# own `config`), and it lists keys the family's class never reads (`boiler_fuel` on
# baseboards is read by the PLANT builder, only when the row needs a boiler).
# So the table below is declared from the builders and the plant rules, and
# tests/modeling/test_composite_config.py records every key each family's
# class actually reads while building every catalogue row, plus a source scan
# of each family module, and fails when a builder reads a key not declared
# here — the case that would silently drop it again.
# ---------------------------------------------------------------------------

#: Identity and plant-structure keys: refused on a composite (rule 3).
_COMPOSITE_REFUSED_KEYS = frozenset({
    'id', 'legacy_name', 'aliases', 'family', 'parts', 'origin', 'comment',
    'display', 'needs_boiler', 'needs_chiller'})

#: Read by `build_system` itself, for any part that builds a hot-water plant.
_HW_PLANT_KEYS = frozenset({
    'hw_source', 'hw_supply', 'hw_controls', 'boiler_fuel', 'boiler_part_load_curve_class',
    'hot_water_profile', 'boiler_type'})

#: Read by `build_system` itself, for any part that builds a chilled-water plant.
_CHW_PLANT_KEYS = frozenset({'chiller_type', 'chw_source', 'chilled_water_profile'})

#: The exchanger parameters `energy_recovery.resolve_energy_recovery` reads.
_ERV_FIELD_KEYS = frozenset({
    'erv_profile', 'erv_bypass_control_type',
    'erv_defrost_time_fraction_increase_rate', 'erv_economizer_lockout',
    'erv_fan_power_per_flow',
    'erv_frost_control_type', 'erv_frost_threshold_temperature',
    'erv_heat_exchanger_type', 'erv_initial_defrost_time_fraction',
    'erv_latent_effectiveness', 'erv_nominal_electric_power',
    'erv_sensible_effectiveness', 'erv_supply_air_outlet_temperature_control'})

#: Central recovery: `BaseSystem.attach_oa_system` reads `needs_erv`, so the
#: families that build an outdoor-air system through it take these.
_CENTRAL_ERV_KEYS = _ERV_FIELD_KEYS | {'needs_erv'}

#: Keys each family's builder class reads from its config (rule 1). `id` is
#: read by most and is identity, so it is not listed.
FAMILY_CONFIG_KEYS = {
    'baseboards': frozenset({'baseboard_type'}),
    'chilled_beams': frozenset({
        'baseboard_type', 'beam_design_inlet_water_temperature',
        'beam_design_outlet_water_temperature', 'beam_type',
        'chilled_water_profile', 'chw_source', 'dewpoint_margin',
        'doas_maximum_humidity_ratio', 'doas_supply_air_temperature',
        'needs_boiler', 'needs_chiller', 'sizing', 'sys_abbr'}) | _CENTRAL_ERV_KEYS,
    # crah.py calls BaseSystem.add_oa_system when `ventilation` is set, which
    # reads the central-ERV keys (Fable, review of #248).
    'crah': frozenset({
        'cooling_type', 'crah_maximum_humidity_ratio',
        'crah_supply_air_temperature', 'sizing', 'sys_abbr', 'ventilation'}) | _CENTRAL_ERV_KEYS,
    'doas': frozenset({'cooling', 'heating_type', 'sizing'}) | _CENTRAL_ERV_KEYS,
    'doas_pthp': frozenset({'sizing', 'supp_htg_fuel', 'sys_abbr'}) | _CENTRAL_ERV_KEYS,
    'dual_duct': frozenset({
        'cooling_type', 'heating_type', 'needs_boiler', 'needs_chiller', 'sizing',
        'sys_abbr'}) | _CENTRAL_ERV_KEYS,
    'ecm_ashp_baseboard': frozenset({
        'air_eqpt', 'baseboard_type', 'sizing', 'supp_htg_fuel', 'sys_abbr',
        'vent_type'}) | _CENTRAL_ERV_KEYS,
    'ecm_doas_vrf': frozenset({
        'air_eqpt', 'sizing', 'supp_htg_fuel', 'sys_abbr', 'terminal_backup'}) | _CENTRAL_ERV_KEYS,
    'ecm_hp_fancoils': frozenset({
        'air_eqpt', 'boiler_fuel', 'ground_loop_maximum_temperature',
        'ground_loop_minimum_temperature', 'plant_type', 'sizing', 'supp_htg_fuel',
        'sys_abbr'}) | _CENTRAL_ERV_KEYS,
    'evap_cooler': _CENTRAL_ERV_KEYS,
    'fan_coils': frozenset({
        'fan_coil_type', 'heating', 'mau', 'mau_cooling_type',
        'mau_heating_coil_type', 'sizing', 'sys_abbr'}) | _CENTRAL_ERV_KEYS,
    'furnace': frozenset({
        'all_outdoor_air', 'cooling', 'equipment_class', 'heating', 'heating_type', 'per_zone',
        'reheat', 'sizing', 'ventilation'}) | _CENTRAL_ERV_KEYS,
    'mau_ptac': frozenset({
        'baseboard_type', 'cooling', 'heating', 'mau_heating_coil_type', 'ptac_heating_type',
        'reference_hp', 'sizing', 'supp_htg_fuel', 'sys_abbr'}) | _CENTRAL_ERV_KEYS,
    'psz': frozenset({
        'all_outdoor_air', 'baseboard_type', 'cooling', 'heat_source', 'heating',
        'heating_coil_type', 'per_zone', 'terminal_first',
        'sizing', 'staged_coils', 'supp_htg_fuel', 'sys_abbr'}) | _CENTRAL_ERV_KEYS,
    'unit_heaters': frozenset({'heating_type'}),
    'vav_reheat': frozenset({
        'baseboard_type', 'cooling', 'cooling_type', 'heating', 'heating_coil_type', 'sizing',
        'sys_abbr', 'terminal_type'}) | _CENTRAL_ERV_KEYS,
    'vrf': frozenset({'terminal_backup', 'zone_ventilation'}),
    'wshp': frozenset({'boiler_fuel', 'heat_rejection', 'sizing', 'ventilation'}),
    'zone_ervs': _ERV_FIELD_KEYS,
    'zone_terminal': frozenset({
        'baseboard_type', 'heating_type', 'sizing', 'unit_type',
        'zone_ventilation'}),
}


def accepted_config_keys(part_resolved):
    """The caller keys one resolved, non-composite row's build reads: its
    family's own keys, plus the plant keys when it builds that plant."""
    keys = set(FAMILY_CONFIG_KEYS.get(part_resolved['family'], ()))
    if part_resolved.get('needs_boiler'):
        keys |= _HW_PLANT_KEYS
    if part_resolved.get('needs_chiller'):
        keys |= _CHW_PLANT_KEYS
    return keys


def _route_composite_config(resolved, config):
    """Apply a caller's `config` to a composite under the rule above, or refuse.

    Runs before preflight, so a refusal never follows a teardown.
    """
    config = {str(k): v for k, v in config.items()}
    refused = sorted(set(config) & _COMPOSITE_REFUSED_KEYS)
    if refused:
        raise ValueError(
            f"'{resolved['id']}' is a composite; {refused} name what its parts "
            'are and cannot be overridden per call. Choose the catalogue row '
            'that builds what you want instead.')

    # Rule 4: the composite itself takes the zone-ERV option, and with it the
    # exchanger fields that configure that device.
    composite_level = set()
    if 'needs_zone_erv' in config:
        composite_level.add('needs_zone_erv')
        if config['needs_zone_erv']:
            composite_level |= _ERV_FIELD_KEYS & set(config)

    parts, taken = [], set()
    for part in resolved['parts']:
        own = part.get('config') or {}
        part_resolved = {**catalog.resolve(part['id']),
                         **{str(k): v for k, v in own.items()}}
        accepts = accepted_config_keys(part_resolved) - {'needs_zone_erv'}
        routed = {k: v for k, v in config.items() if k in accepts}
        taken |= set(routed)
        parts.append({**part, 'config': {**own, **routed}} if routed else part)

    unaccepted = sorted(set(config) - taken - composite_level)
    if unaccepted:
        if set(unaccepted) & set(_PLANT_SOURCE_KEYS):
            raise ValueError(f"'{resolved['id']}' builds no hot-water plant; "
                             f'{unaccepted} do not apply')
        raise ValueError(
            f"'{resolved['id']}' is a composite of "
            f"{[p['id'] for p in resolved['parts']]} and none of its parts "
            f'reads {unaccepted}; refused rather than silently dropped')
    return {**resolved, **{k: config[k] for k in composite_level},
            'parts': parts}


#: Keys a caller may carry in `config` to record its OWN decision alongside
#: the build. No builder reads them; the caller reads them back from its own
#: copy. Declared, so they are not refused as unknown.
CALLER_RECORD_KEYS = frozenset({
    'purchased_heating_plant', 'purchased_cooling_plant',
    'purchased_cooling_reference_cop'})

#: A plain row's identity: refused, because overriding one is choosing a
#: different catalogue row.
_PLAIN_REFUSED_KEYS = _COMPOSITE_REFUSED_KEYS - {'needs_boiler', 'needs_chiller'}

#: Read by `build_system` itself for any plain row: whether it builds a plant,
#: and the zone ERV it adds after the family builds.
_PLAIN_COMMON_KEYS = frozenset({'needs_boiler', 'needs_chiller', 'needs_zone_erv'}) | _ERV_FIELD_KEYS

#: Read by `build_system` from a composite's own config (rule 4).
_COMPOSITE_LEVEL_KEYS = frozenset({'needs_zone_erv'}) | _ERV_FIELD_KEYS


def _refuse_unread_keys(row, merged, config):
    """Refuse a caller key a plain row's build does not read (#224).

    A plain row merged any key into its config, so a typo (`needs_boilr`), a
    made-up option or one of another family (`per_zone` on baseboards) built
    the default without a word. A key is read when the row's family reads it,
    or the plant the row OR the merged config builds reads it — so turning a
    row's boiler off (`needs_boiler: False`) does not make its `boiler_fuel`
    an error. Runs before preflight, so a refusal never follows a teardown.
    """
    keys = set(map(str, config))
    identity = sorted(keys & _PLAIN_REFUSED_KEYS)
    if identity:
        raise ValueError(
            f"'{row['id']}': {identity} name which catalogue row this is and "
            'cannot be overridden per call. Choose the catalogue row that builds '
            'what you want instead.')
    read = (accepted_config_keys(row) | accepted_config_keys(merged)
            | _PLAIN_COMMON_KEYS | CALLER_RECORD_KEYS)
    unread = sorted(keys - read)
    if unread:
        raise ValueError(
            f"'{row['id']}' ({row['family']}) does not read {unread}; refused "
            f'rather than silently ignored. It reads: {sorted(read - CALLER_RECORD_KEYS)}')


def _route_plant_options(resolved, config):
    """Refuse hot-water plant options on a non-composite row with no plant.

    A row with no hot-water plant accepted `hw_source` and built nothing
    (Fable, PR #243). Runs before preflight, so a refusal never follows a
    teardown. Composites go through `_route_composite_config` instead.
    """
    if (not resolved.get('needs_boiler')
            and any(k in config for k in _PLANT_SOURCE_KEYS)):
        raise ValueError(f"'{resolved['id']}' builds no hot-water plant of its own; "
                         "hw_source, hw_supply and hw_controls do not apply")
    return resolved


def _validate_option_values(resolved):
    """Refuse an option the build reads whose VALUE it does not recognise
    (#320), on the merged config. One level: a composite's own keys (rule 4),
    or a plain row's or part's; `_preflight_resolved` visits every part."""
    from btap.modeling.hvac import option_values

    if resolved['family'] == 'composite':
        keys = _COMPOSITE_LEVEL_KEYS
    else:
        keys = accepted_config_keys(resolved) | _PLAIN_COMMON_KEYS
    option_values.validate(resolved['id'], resolved['family'], resolved, keys)


def _preflight_resolved(model, resolved, zones, control_zone, namer,
                        remove_existing, performance_profile):
    """Validate a resolved row, including every composite part, without mutation."""
    _validate_option_values(resolved)
    if resolved['family'] == 'composite':
        for part in resolved['parts']:
            part_resolved = _part_config(resolved, part)
            _preflight_resolved(
                model, part_resolved, zones, control_zone, namer,
                remove_existing, performance_profile)
        return

    from btap.modeling.hvac.systems import plant_loops

    plant_loops.validate_plant_config(resolved)
    # On the FULLY MERGED config (row, alias_config, caller overrides), and
    # before any teardown: a plant's declared needs (#261 step 3).
    plants.check_requirements(resolved)
    system_class = _system_class(resolved['family'])
    if system_class is None:
        raise ValueError(f"no builder registered for family '{resolved['family']}'")
    system_class(resolved, performance_profile).preflight(
        model, zones, control_zone=control_zone, namer=namer,
        remove_existing=remove_existing)


#: The private key a composite part carries its routed plant selection under.
_PART_PLANTS = '_selected_plants'


def _select_plants(resolved, config, selection):
    """Apply ``hw_plant`` / ``chw_plant`` (#261 step 5) to a merged config, or
    refuse — before preflight, so before any teardown.

    A plain row takes the selection itself (`plants.select`). A composite
    routes each keyword to the ONE part that builds that loop, refusing when
    no part or more than one does; the part carries it to its own preflight
    and build. A caller who also passes that loop's identity keys in
    ``config`` is refused: the two would contradict each other.
    """
    for keyword, plant_id in selection.items():
        loop = plants.SELECT_KEYWORDS[keyword]
        flag, keys = plants.IDENTITY[loop]
        clash = sorted({flag, *keys} & set(map(str, config or {})))
        if clash:
            raise ValueError(f"'{resolved['id']}': {keyword}={plant_id!r} chooses the "
                             f'{loop} plant, so config may not also set {clash}')
    if resolved['family'] != 'composite':
        return plants.select(resolved, selection, f"'{resolved['id']}'")
    parts = [dict(part) for part in resolved['parts']]
    for keyword, plant_id in selection.items():
        loop = plants.SELECT_KEYWORDS[keyword]
        bearing = [index for index, part in enumerate(parts)
                   if plants.plant_of({**catalog.resolve(part['id']),
                                       **(part.get('config') or {})})[loop]]
        if len(bearing) != 1:
            raise ValueError(
                f"'{resolved['id']}' is a composite with {len(bearing)} parts that build a "
                f'{loop} plant, so {keyword}= cannot choose one'
                + ('' if bearing else '; choose a catalogue row that builds one'))
        part = parts[bearing[0]]
        part[_PART_PLANTS] = {**part.get(_PART_PLANTS, {}), keyword: plant_id}
        # The part's own identity keys for this loop are a LOWER layer the
        # selection replaces (e.g. a district part's `hw_source`); dropped
        # here so the part's build does not read them as a caller clash.
        flag, keys = plants.IDENTITY[loop]
        if part.get('config'):
            part['config'] = {k: v for k, v in part['config'].items()
                              if k not in (flag, *keys)}
    return {**resolved, 'parts': parts}


def _part_config(resolved, part):
    """A composite part's merged config, its routed plant selection applied."""
    config = {**catalog.resolve(part['id']),
              **{str(k): v for k, v in (part.get('config') or {}).items()}}
    if part.get(_PART_PLANTS):
        config = plants.select(config, part[_PART_PLANTS],
                               f"'{resolved['id']}' part '{part['id']}'")
    return config


def _signature(resolved):
    """What `resolved` builds, by configuration (`plants.effective`): the same
    notion as the #265 pair harness's `build_signature`, over resolved
    configs. A composite is its own keys plus each part's effective config."""
    import json
    if resolved['family'] != 'composite':
        body = plants.effective(resolved)
    else:
        body = {k: v for k, v in resolved.items() if k not in plants.META_KEYS | {'parts'}}
        body['parts'] = [{'id': p['id'], 'effective': plants.effective(_part_config(resolved, p))}
                         for p in resolved['parts']]
    return json.dumps(body, sort_keys=True, default=str)


_shipped_signatures = None


def catalogue_row_of(resolved):
    """The shipped catalogue row `resolved` reproduces, or None. A plant
    choice that lands on no row has not been through the catalogue sizing
    sweep (scripts/simulate_all_systems.py gates the shipped rows only)."""
    global _shipped_signatures
    rows = catalog.rows()
    # Keyed on the loaded rows, so a reloaded catalogue is never judged by
    # the previous one's signatures.
    if _shipped_signatures is None or _shipped_signatures[0] is not rows:
        found = {}
        for row in rows:
            found.setdefault(_signature(catalog.resolve(row['id'])), row['id'])
        _shipped_signatures = (rows, found)
    return _shipped_signatures[1].get(_signature(resolved))


def _current_plants(resolved):
    """``{loop: plant id}`` for each loop the row builds with ONE listed plant
    (a composite: through exactly one part)."""
    configs = ([{**catalog.resolve(p['id']), **(p.get('config') or {})}
                for p in resolved['parts']]
               if resolved['family'] == 'composite' else [resolved])
    out = {}
    for loop in plants.IDENTITY:
        found = [c for c in (plants.plant_of(config)[loop] for config in configs) if c]
        if len(found) == 1 and found[0] != plants.UNLISTED:
            out[loop] = found[0]
    return out


def sizing_pair_of(resolved, selection):
    """The plant-pair sweep's id for a build, or None.

    Only a build that is EXACTLY the bare pair — the row by its id, the
    selection, nothing else from ``config`` or a retired name's carried
    config — is the pair the sweep sized; anything else is a different build
    and has no verdict.
    """
    base = catalog.resolve(resolved['id'])
    current = _current_plants(base)
    substitution = {}
    for keyword, plant_id in selection.items():
        loop = plants.SELECT_KEYWORDS[keyword]
        if current.get(loop) != plant_id:
            substitution[loop] = plant_id
    if not substitution:
        return None
    try:
        bare = _select_plants(base, None, selection)
    except ValueError:
        return None
    if _signature(bare) != _signature(resolved):
        return None
    return sizing_verified.pair_id(base['id'], substitution)


def sizing_status(resolved, selection):
    """``'row'`` when the build reproduces a shipped catalogue row (the
    catalogue sweep sized it), ``'verified'`` when it is a pair the plant-pair
    sweep sized clean, else ``'unverified'``. One source for the build's
    disclosure and the catalogue page's marks."""
    if catalogue_row_of(resolved) is not None:
        return 'row'
    pair = sizing_pair_of(resolved, selection) if selection else None
    if pair is not None and sizing_verified.is_verified(pair):
        return 'verified'
    return 'unverified'


def _sizing_basis(verdict, performance_profile, adoption):
    """Downgrade a 'row' or 'verified' verdict to 'unverified' when the build
    is not what the sweep sized (#279 review, Fable).

    `sizing_status` decides from CONFIGURATION, and both sweeps size that
    configuration with the default performance profile on a model with no
    plant of its own, so every plant the build uses is one it created. A
    non-default `performance_profile` changes the equipment curves and
    efficiencies; adopting a plant loop the model already had sizes the new
    system against equipment no sweep built. Either way the verdict does not
    cover this build."""
    if verdict.get('sizing_status') not in ('row', 'verified'):
        return verdict
    reasons = []
    if performance_profile != performance.DEFAULT_PERFORMANCE_PROFILE:
        reasons.append('it was built with a non-default performance_profile')
    if adoption and adoption['adopted']:
        reasons.append('it adopted plant loop(s) the model already had: '
                       + ', '.join(sorted(set(adoption['adopted']))))
    if not reasons:
        return verdict
    return {**verdict, 'sizing_status': 'unverified', 'sizing_reason': '; '.join(reasons)}


def plant_options(model, system_name, zones):
    """The plants a row builds and the alternatives `build_system` accepts
    for each, decided by the SAME pre-teardown checks a build runs
    (`_select_plants`, then `_preflight_resolved`) on `model` and `zones`,
    which are not changed. Each loop is varied with the other at its own
    plant; `plant_combinations` judges both loops together.

    :return: ``{keyword: {'current': plant id, 'supported': [plant id, ...],
        'status': {plant id: `sizing_status`}}}`` for each loop the row
        builds with a listed plant
    """
    resolved = catalog.resolve(system_name)
    profile = performance.resolve(None)
    out = {}
    for loop, current in _current_plants(resolved).items():
        keyword = {v: k for k, v in plants.SELECT_KEYWORDS.items()}[loop]
        supported, status = [], {}
        for plant_id, plant in plants.plants().items():
            if plant['loop'] != loop or plant_id == current:
                continue
            try:
                selected = _select_plants(resolved, None, {keyword: plant_id})
                _preflight_resolved(model, selected, zones, zones[0], 'default', False,
                                    profile)
            except ValueError:
                continue
            supported.append(plant_id)
            status[plant_id] = sizing_status(selected, {keyword: plant_id})
        out[keyword] = {'current': current, 'supported': supported, 'status': status}
    return out


def plant_combinations(model, system_name, zones, options):
    """For a row with BOTH loops: ``{'<hw choice>|<chw choice>': status}`` over
    every pair of `options` choices (``''`` is the row's own plant), status
    being `sizing_status` or ``'refused'`` when the builder refuses the
    combination — the same pre-teardown checks, both loops at once. The page
    uses it so a two-loop choice is marked as its build would be."""
    if set(options) != set(plants.SELECT_KEYWORDS):
        return {}
    resolved = catalog.resolve(system_name)
    profile = performance.resolve(None)
    out = {}
    for hw in ['', *options['hw_plant']['supported']]:
        for chw in ['', *options['chw_plant']['supported']]:
            selection = {k: v for k, v in (('hw_plant', hw), ('chw_plant', chw)) if v}
            key = f'{hw}|{chw}'
            if len(selection) < 2:
                out[key] = ('row' if not selection
                            else options[next(iter(selection))]['status'][next(iter(selection.values()))])
                continue
            try:
                selected = _select_plants(resolved, None, selection)
                _preflight_resolved(model, selected, zones, zones[0], 'default', False,
                                    profile)
            except ValueError:
                out[key] = 'refused'
                continue
            out[key] = sizing_status(selected, selection)
    return out


def build_system(model, system_name, zones, control_zone=None, remove_existing=False,
                 namer='default', config=None, exclude_plants=None,
                 performance_profile=None, hw_plant=None, chw_plant=None, *,
                 availability_schedule=None, night_cycle=None,
                 plant_loop_availability_schedule=None,
                 zone_equipment_availability_schedule=None):
    """Build a complete HVAC system on a set of thermal zones by descriptive
    name.

    ``exclude_plants`` names plant-loop handles this build must NOT adopt even
    when they match. The NECB reference path uses it to keep a reference system
    off ANY proposed plant that survived its teardown pass, whatever retained
    it — a `copy_proposed` block, process or service water on a
    ``WaterUseConnections``, or another non-zone demand. The retaining demand
    keeps the plant; a replaced block does not join it (D-101). It applies to
    hot-water, chilled-water and district loops alike, and travels into
    composite parts. The default adopts as before.

    The builder applies the selected ``performance_profile`` while creating
    equipment. With no profile, the current builder defaults are reproduced
    exactly. Run code-efficiency passes afterwards when building a compliance
    reference.

    :param model: openstudio.model.Model
    :param system_name: a catalog name (see btap.modeling.systems)
    :param zones: list of openstudio.model.ThermalZone to serve
    :param control_zone: the zone a shared single-zone unit follows. A
        ThermalZone is the user's choice and final. Omitted, or one of
        ``"heating"`` (the default rule) or ``"cooling"``, the
        unit follows zones[0] PROVISIONALLY and its loop is marked with the
        rule, which ``btap.modeling.elect_control_zones`` carries out after a
        sizing run (see ``btap.modeling.hvac.control_zones``).
    :param remove_existing: tear down HVAC serving these zones first, so the new
        system replaces rather than stacks (zone-scoped; other zones untouched).
        Controls from removed air loops are not inherited by new loops.
    :param namer: 'default' or 'necb_pipe_name'
    :param config: per-call overrides merged over the catalog row (dict or
        None). A key the row's build does not read is refused before any
        teardown (#224); `CALLER_RECORD_KEYS` are the caller's own notes and
        pass through unread.
    :param performance_profile: partial mapping of performance overrides,
        merged over the current builder defaults
    :param hw_plant: a plants.json id (``btap.modeling.plants()``) that
        replaces the row's hot-water plant, applied over ``config``. The row
        must build a hot-water plant; a composite applies it to the one part
        that does. Refused before any teardown when unknown, of the other
        loop, or incompatible with the row (the plant requirement check and
        the family preflight decide, as for any build).
    :param chw_plant: the same for the chilled-water plant
    :param availability_schedule: an OpenStudio Schedule in ``model`` to
        assign to every new air loop in the result. ``None`` keeps the
        builder default (always available).
    :param night_cycle: ``"CycleOnAny"``, ``"CycleOnAnyZoneFansOnly"``, or
        ``"StayOff"``, applied to every new air loop in the result. ``None``
        keeps the builder default (no night cycling).
    :param plant_loop_availability_schedule: an OpenStudio Schedule in
        ``model`` to control every plant loop used or created by the result,
        including connected condenser and ground-source loops. Plant loops use
        an AvailabilityManagerScheduled, not air-loop night cycling. A
        two-pipe fan coil's plants keep their changeover control (D-131).
    :param zone_equipment_availability_schedule: an OpenStudio Schedule in
        ``model`` to assign to each newly-created zone HVAC component whose
        SDK type supports an availability schedule.
    :return: Result(system_name, family, air_loops, control_zone)
    """
    _validate_availability_schedule(model, availability_schedule, 'availability_schedule')
    _validate_availability_schedule(
        model, plant_loop_availability_schedule, 'plant_loop_availability_schedule')
    _validate_availability_schedule(
        model, zone_equipment_availability_schedule,
        'zone_equipment_availability_schedule')
    if night_cycle is not None and night_cycle not in ('StayOff', 'CycleOnAny', 'CycleOnAnyZoneFansOnly'):
        raise ValueError('night_cycle must be StayOff, CycleOnAny, or CycleOnAnyZoneFansOnly')

    old_schedule_handles = schedules.schedule_handles(model)
    old_equipment_handles = {
        str(equipment.handle())
        for zone in zones for equipment in zone.equipment()
    } if zone_equipment_availability_schedule is not None else set()
    old_plant_loop_handles = {
        str(loop.handle()) for loop in model.getPlantLoops()
    } if plant_loop_availability_schedule is not None else set()
    result = _build_system(model, system_name, zones, control_zone=control_zone,
                           remove_existing=remove_existing, namer=namer, config=config,
                           exclude_plants=exclude_plants,
                           performance_profile=performance_profile,
                           hw_plant=hw_plant, chw_plant=chw_plant)
    schedules.stabilize_type_limits(model, old_schedule_handles)
    if (availability_schedule is None and night_cycle is None
            and plant_loop_availability_schedule is None
            and zone_equipment_availability_schedule is None):
        return result

    air_loop_changed = False
    from btap.modeling.hvac.systems import evap_cooler
    for loop in result.air_loops:
        if availability_schedule is not None and evap_cooler.has_cooling_call_control(loop):
            # The loop's availability IS its cooling call; replacing it would
            # run the evap loop whenever the schedule is on.
            air_loop_changed |= evap_cooler.set_operating_schedule(loop, availability_schedule)
        elif (availability_schedule is not None
                and loop.availabilitySchedule().handle() != availability_schedule.handle()):
            if not loop.setAvailabilitySchedule(availability_schedule):
                raise ValueError(f"cannot set availability_schedule on air loop '{loop.nameString()}'")
            air_loop_changed = True
        # The SDK creates a manager even for StayOff. Don't add one to a
        # loop that already has night cycling off.
        if night_cycle is not None and loop.nightCycleControlType() != night_cycle:
            if not loop.setNightCycleControlType(night_cycle):
                raise ValueError(f"cannot set night_cycle on air loop '{loop.nameString()}'")
            air_loop_changed = True

    plant_loop_changed = False
    if plant_loop_availability_schedule is not None:
        plant_loops = list(result.plant_loops)
        plant_loops.extend(
            loop for loop in model.getPlantLoops()
            if str(loop.handle()) not in old_plant_loop_handles)
        result.plant_loops = list(_plant_loop_closure(plant_loops))
        for loop in result.plant_loops:
            plant_loop_changed |= _set_plant_loop_availability(
                loop, plant_loop_availability_schedule)

    zone_equipment_changed = False
    if zone_equipment_availability_schedule is not None:
        for zone in zones:
            for equipment, optional_schedule in _zone_equipment_with_availability(zone):
                if str(equipment.handle()) in old_equipment_handles:
                    continue
                zone_equipment_changed |= _set_zone_equipment_availability(
                    equipment, zone_equipment_availability_schedule,
                    optional_schedule)

    if ((air_loop_changed or plant_loop_changed or zone_equipment_changed)
            and result.sizing_status in ('row', 'verified')):
        result.sizing_status = 'unverified'
        if air_loop_changed and (plant_loop_changed or zone_equipment_changed):
            result.sizing_reason = (
                'it was built with non-default air-loop and component availability controls')
        elif air_loop_changed:
            result.sizing_reason = 'it was built with non-default air-loop controls'
        else:
            result.sizing_reason = (
                'it was built with non-default plant-loop or zone-equipment availability controls')
    return result


def _build_system(model, system_name, zones, control_zone=None, remove_existing=False,
                  namer='default', config=None, exclude_plants=None,
                  performance_profile=None, hw_plant=None, chw_plant=None, _probe=False,
                  _adoption=None):
    """`build_system`, with the private `_probe` switch the zone-ERV dry run
    uses. Kept off the public signature so no caller, through the facade's
    `**kwargs` included, can turn the dry run off (Fable, review of #253)."""
    # Materialised once: the dry run must not consume a one-shot iterable
    # before the real build reads it.
    if exclude_plants is not None:
        exclude_plants = list(exclude_plants)
    performance_profile = performance.resolve(performance_profile)
    validation.require_zones(zones)
    validation.require_thermostats(zones)
    from btap.modeling.hvac import control_zones
    rule = control_zones.LARGEST_HEATING_LOAD
    if isinstance(control_zone, str):
        rule = control_zones.rule_of(control_zone)
        control_zone = None
    elect = control_zone is None
    if elect:
        control_zone = zones[0]
    validation.require_control_zone(zones, control_zone)

    resolved = catalog.resolve(system_name)
    if config:
        plants.refuse_caller_references(config, resolved['id'])
    if config and resolved['family'] == 'composite':
        resolved = _route_composite_config(resolved, config)
    elif config:
        row = resolved
        resolved = {**resolved, **{str(k): v for k, v in config.items()}}
        resolved = _route_plant_options(resolved, config)
        _refuse_unread_keys(row, resolved, config)
    selection = {keyword: plant_id for keyword, plant_id
                 in (('hw_plant', hw_plant), ('chw_plant', chw_plant)) if plant_id is not None}
    if selection:
        resolved = _select_plants(resolved, config, selection)
    # Decided from configuration alone, before anything is built.
    verdict = {'catalogue_row': catalogue_row_of(resolved) if selection else None,
               'plant_selection': selection,
               'sizing_status': sizing_status(resolved, selection) if selection else None}

    _preflight_resolved(
        model, resolved, zones, control_zone, namer, remove_existing,
        performance_profile)
    # #244 and #269: refusals only a BUILD can decide run on a clone first,
    # so they land before teardown — a zone ERV on a system that ventilates
    # centrally, and supply air too warm to cool a zone on a declared
    # chilled-water profile (`water_coil_design.TemperedWaterRefusal`).
    if not _probe and (resolved.get('needs_zone_erv')
                       or _declares_chilled_water_profile(resolved)):
        _probe_build(model, system_name, zones, None if elect else control_zone,
                     remove_existing, namer, config, exclude_plants,
                     performance_profile, selection)

    if remove_existing:
        teardown.remove_hvac_from_zones(model, zones)

    # Which plant loops existed before THIS build (a composite's parts share
    # the record), so a part adopting one is known. Only with plant keywords,
    # the only builds that carry a sizing verdict.
    top_level = _adoption is None
    if top_level and selection:
        _adoption = {'before': {str(loop.handle()) for loop in model.getPlantLoops()},
                     'adopted': []}

    # Composite: a name that builds several catalog parts on the same zones
    # (e.g. 'DOAS with fan coil chiller with boiler' = DOAS part + no-MAU fan-coil part).
    if resolved['family'] == 'composite':
        air_loops = []
        plant_loops = []
        for part in resolved['parts']:
            # The exclusion travels into the parts. A composite is where the
            # plants actually get built for several families at once, so
            # dropping it here left the documented contract unmet for exactly
            # the systems that need it most (Sol, `145`).
            part_result = _build_system(
                model, part['id'], zones,
                control_zone=control_zone, namer=namer,
                config=part.get('config'),
                exclude_plants=exclude_plants,
                performance_profile=performance_profile,
                _adoption=_adoption or {'before': set(), 'adopted': []},
                **part.get(_PART_PLANTS, {}))
            air_loops.extend(part_result.air_loops)
            plant_loops.extend(part_result.plant_loops)
        if resolved.get('needs_zone_erv'):
            _add_zone_ervs(model, system_name, zones, air_loops, resolved)
        if elect:
            _mark_shared_loops(air_loops, rule)
        if top_level:
            verdict = _sizing_basis(verdict, performance_profile, _adoption)
            verdict['ground_loops'] = _connect_ground_source(model)
            _record_build(air_loops, system_name, resolved, zones, config, selection)
            verdict.update(_canonical(resolved, config))
        return Result(system_name=system_name, family='composite',
                      air_loops=air_loops, control_zone=control_zone,
                      plant_loops=plant_loops, **verdict)

    system_class = _system_class(resolved['family'])
    if system_class is None:
        raise ValueError(f"no builder registered for family '{resolved['family']}'")

    from btap.modeling.hvac.systems import plant_loops

    system = system_class(resolved, performance_profile)
    # D-131 (AHJ-18): a two-pipe fan coil's changeover switches its plants
    # off by mode, so they are loops of its own that no other system shares
    # or adopts. The cooling-only variant has no changeover.
    from btap.modeling.hvac.systems import fan_coils
    dedicated = (resolved['family'] == 'fan_coils'
                 and fan_coils.has_changeover(resolved))
    hw_loop = None
    if resolved.get('needs_boiler'):
        hw_loop = plant_loops.hot_water(model,
                                        fuel=resolved.get(
                                            'boiler_fuel', plants.default('hot_water', 'boiler_fuel')),
                                        source=resolved.get(
                                            'hw_source', plants.default('hot_water', 'hw_source')),
                                        part_load_curve_class=resolved.get(
                                            'boiler_part_load_curve_class'),
                                        profile=resolved.get('hot_water_profile'),
                                        boiler_type=resolved.get('boiler_type'),
                                        supply=resolved.get(
                                            'hw_supply', plants.default('hot_water', 'hw_supply')),
                                        controls=resolved.get('hw_controls'),
                                        minimum_part_load_ratio=performance_profile[
                                            'plant_heating_heat_pump_minimum_part_load_ratio'],
                                        exclude=exclude_plants or (),
                                        reuse=not dedicated)
    chw_loop = None
    if resolved.get('needs_chiller'):
        chw_loop = plant_loops.chilled_water(model,
                                             chiller_type=resolved.get(
                                                 'chiller_type',
                                                 plants.default('chilled_water', 'chiller_type')),
                                             source=resolved.get(
                                                 'chw_source',
                                                 plants.default('chilled_water', 'chw_source')),
                                             profile=resolved.get('chilled_water_profile'),
                                             exclude=exclude_plants or (),
                                             reuse=not dedicated)

    if _adoption is not None:
        _adoption['adopted'].extend(
            loop.nameString() for loop in (hw_loop, chw_loop)
            if loop is not None and str(loop.handle()) in _adoption['before'])
    existing_coils = _water_coil_handles(chw_loop)
    # The INSTANCE is kept, not discarded: a builder may record structured
    # evidence about a decision only it can see.
    air_loops = system.build(model, zones,
                             control_zone=control_zone,
                             namer=namer,
                             hw_loop=hw_loop,
                             chw_loop=chw_loop)
    # #269: a water coil THIS build put on a tempered chilled-water loop is
    # designed for air its water can make. A no-op unless the loop declares a
    # chilled-water profile too warm for the design supply humidity; coils a
    # model already had are never touched.
    # #227: an exchanger's fan penalty scales with the outdoor air it
    # handles, which is known only once the family has attached its zones.
    from btap.modeling.hvac import energy_recovery
    energy_recovery.apply_fan_power(air_loops, resolved)
    if chw_loop is not None:
        from btap.modeling.hvac.systems import water_coil_design
        new_coils = [c for c in water_coil_design.demand_coils(chw_loop)
                     if str(c.handle()) not in existing_coils]
        if new_coils:
            water_coil_design.bound_to_chilled_water(model, chw_loop, new_coils)

    # #217, phylroy: "we can apply an ERV to any system, right?" — nearly, and
    # it takes TWO devices. `BaseSystem.attach_oa_system` puts an exchanger on
    # an air loop's outdoor-air stream, which the eleven OA-bearing families
    # reach. The other twelve build no outdoor air at all, and for those the
    # device is a per-zone ERV with its own fans.
    #
    # Hooked HERE, at the single place a family's `build` is called, rather
    # than in each family: a zone ERV attaches to a ThermalZone and needs
    # nothing from the family that conditions it, so nine near-identical edits
    # would buy nothing. An earlier attempt to migrate ten call sites by regex
    # broke two files, which is the other reason to prefer one hook.
    #
    # `needs_zone_erv` is SEPARATE from `needs_erv` deliberately: they are
    # different devices with different parameters, and reusing the flag would
    # silently change what the two shipped `needs_erv` rows build.
    if resolved.get('needs_zone_erv'):
        _add_zone_ervs(model, system_name, zones, air_loops, resolved)

    if elect:
        _mark_shared_loops(air_loops, rule)
    if top_level:
        verdict = _sizing_basis(verdict, performance_profile, _adoption)
        verdict['ground_loops'] = _connect_ground_source(model)
        _record_build(air_loops, system_name, resolved, zones, config, selection)
        verdict.update(_canonical(resolved, config))
    return Result(system_name=system_name, family=resolved['family'],
                  air_loops=air_loops, control_zone=control_zone,
                  grouping_evidence=getattr(system, 'grouping_evidence', None),
                  plant_loops=[loop for loop in (hw_loop, chw_loop) if loop is not None],
                  **verdict)


def _canonical(resolved, config):
    """`Result.canonical_id` and `canonical_is_row` for a top-level build.
    Without `config` the build is the row itself."""
    if not config:
        return {'canonical_id': resolved['id'], 'canonical_is_row': True}
    from btap.modeling.hvac import taxonomy
    try:
        canonical, is_row = taxonomy.canonical_id(resolved)
    except taxonomy.TaxonomyUnsupported:
        return {'canonical_id': None, 'canonical_is_row': False}
    return {'canonical_id': canonical, 'canonical_is_row': is_row}


def _record_build(air_loops, system_name, resolved, zones, config, selection):
    """Write what this call built on each of its air loops (#240): the row the
    caller asked for, the overrides it carried and the plants it chose, so
    a recipe rebuilds the composite rather than the part its loops are named
    after, with the same options. See `build_record`."""
    from btap.modeling.hvac import build_record
    carried = catalog.alias_config().get(catalog._key(system_name), {})
    build_record.write(air_loops, build_record.describe(
        resolved['id'], zones, config=config, carried=carried, selection=selection))


def _connect_ground_source(model):
    """Put every ground-source heat pump THIS call built on one ground loop
    (D-117), once the whole call has built — so a composite's hot-water and
    chilled-water parts share it too. Returns the new loop's name in a list,
    or an empty list."""
    from btap.modeling.hvac.systems import ground_source
    loop = ground_source.connect_pending(model)
    return [] if loop is None else [loop.nameString()]


def _declares_chilled_water_profile(resolved):
    """True when the row, or any composite part, declares an explicit
    chilled-water temperature profile (#269)."""
    if resolved['family'] == 'composite':
        return any(_declares_chilled_water_profile(_part_config(resolved, part))
                   for part in resolved['parts'])
    return bool(resolved.get('needs_chiller')) and resolved.get('chilled_water_profile') is not None


def _probe_build(model, system_name, zones, control_zone, remove_existing,
                 namer, config, exclude_plants, performance_profile, selection=None):
    """Run the build on a throwaway clone, so a refusal only a build can
    decide lands BEFORE the real model is touched (#244, #269).

    Whether a system ventilates centrally is known only once its families
    have built: ten builders add an outdoor-air system, each under its own
    conditions (a `ventilation` flag, the `mau` part, an else-branch). So the
    refusal ran after `remove_existing` had torn the old system down, and a
    refused rebuild left the zones with neither. Predicting it from the
    config would copy all ten conditions and drift; instead the same build
    runs, refusal included, on a throwaway clone. Only rows asking for zone
    ERVs pay for it: measured, it doubles that build (2.2 s to 4.4 s on a
    59-zone archetype; the clone itself is 0.02 s).
    """
    from btap._compat import opt

    probe = model.clone(True).to_Model()
    probe_zones = [opt(probe.getThermalZone(zone.handle())) for zone in zones]
    if any(zone is None for zone in probe_zones):
        raise RuntimeError('a zone did not survive cloning the model')
    probe_control = None
    if control_zone is not None:
        probe_control = opt(probe.getThermalZone(control_zone.handle()))
    import warnings
    # The real build discloses what it does; the clone's copy would say it twice.
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        _build_system(probe, system_name, probe_zones, control_zone=probe_control,
                      remove_existing=remove_existing, namer=namer, config=config,
                      exclude_plants=exclude_plants,
                      performance_profile=performance_profile, _probe=True,
                      **(selection or {}))


def _mark_shared_loops(air_loops, rule):
    """Mark every loop that serves several zones FROM ONE control zone, so its
    control zone can be elected after sizing. A multi-zone system with no
    single-zone control (VAV, DOAS) has nothing to elect and is not marked."""
    from btap.modeling.hvac import control_zones
    for loop in air_loops:
        if len(loop.thermalZones()) > 1 and control_zones.controls(loop):
            control_zones.mark_for_election(loop, rule)


def _add_zone_ervs(model, system_name, zones, air_loops, resolved):
    """One zone ERV per zone, refused where the system already ventilates.

    Called once per BUILD: by a plain row after its family builds, and by a
    composite after ALL its parts build, with every part's air loops — so a
    composite never gets one device per part per zone (#244).
    """
    from btap._compat import sorted_by_name
    from btap.modeling.hvac import energy_recovery

    # A zone ERV is that zone's VENTILATION SOURCE, with its own supply
    # and exhaust fans — not an accessory. So a family that already
    # ventilates centrally does not benefit from one, it DOUBLE-ventilates.
    # Measured before this guard: `psz`, `doas` and `vav_reheat` each
    # built a central outdoor-air system AND five zone ERVs, silently.
    #
    # Refused rather than warned, because the result is a model that
    # simulates and reports plausible numbers while moving roughly twice
    # the outdoor air the building asked for. Use `needs_erv` for a
    # central exchanger on those families.
    ventilating = [
        loop.nameString() for loop in air_loops
        if loop.airLoopHVACOutdoorAirSystem().is_initialized()
    ]
    if ventilating:
        raise ValueError(
            f"{system_name!r} cannot take `needs_zone_erv`: it already "
            f'ventilates centrally through '
            f"{', '.join(sorted(ventilating))}, and a zone ERV brings its "
            'own outdoor air, so the result would ventilate twice. Use '
            '`needs_erv` for an exchanger on the central outdoor-air '
            'stream instead.')

    # The OPTION resolves a profile, exactly as the central path does, so
    # `needs_zone_erv` cannot quietly inherit the SDK's defaults —
    # sensible 0.76, latent 0.68 and `frostControlType 'None'`, which
    # leaves an exchanger with no frost protection in a climate reaching
    # -40 C. The standalone "Zone ERVs" catalogue row still builds on
    # those defaults; migrating it changes its output and needs the
    # catalogue's gates.
    recovery = energy_recovery.resolve_energy_recovery(resolved)
    for zone in sorted_by_name(zones):
        energy_recovery.add_zone_energy_recovery(model, zone, recovery)
