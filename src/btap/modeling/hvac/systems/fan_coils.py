"""Fan coils + make-up air unit (port of NECB sys2 FPFC / sys5 TPFC): a constant-volume
MAU delivers ventilation through uncontrolled diffusers while per-zone four-pipe fan
coils (FPFC) or two-pipe fan coils (TPFC, via an outdoor-temperature changeover, D-131,
that also follows the zones' calls when only one mode is called for, D-140)
do the conditioning. Hot-water and chilled/condenser-water plant serve the
fan coils; the MAU cooling coil is DX (NECB curves) or hydronic per config.

The MAU is a 100% outdoor-air unit (D-138): it mixes no return air, it is
sized on the ventilation requirement (the `necb_mau` sizing block), and it
resets its supply between 13 and 20 C on the zones' load (SetpointManager:Warmest),
so it carries the ventilation load the zones' neutral-supply sizing (D-50) leaves
to it. It is the zones' ONLY ventilation path (D-139): a fan coil whose zone an
air loop with an outdoor-air intake already ventilates — this unit, or a
composite's DOAS — takes no outdoor air of its own. A sizing block that sets either all-outdoor-air flag false keeps a mixed
unit, and one that names the single-zone-reheat limits instead of the Warmest
ones keeps that manager: the block's values win.

Legacy parity notes:
- The MAU DX cooling coil uses the SEASONAL cooling availability schedule even for
  FPFC (legacy behavior, preserved). On TPFC it follows the changeover instead.
- The pinned library autosizes each fan coil's outdoor air to the zone's full
  requirement beside the unit's, ventilating every zone twice (D-139). D-139
  departs from it.
- The pinned library's MAU is a MIXED unit sized on the sensible load, with a
  single-zone-reheat manager written 13.1/13.0 (a fixed 13 C cap) and a heating
  coil that sized to 0 W (D-134). D-138 departs from it.
"""

from __future__ import annotations

import math

import openstudio

from btap._fan_coil_sizing import mark_fan_coil_for_mode_specific_sizing
from btap.modeling.hvac import naming, row_facts
from btap.modeling.hvac.components import coils, schedules, supply_air
from btap.modeling.hvac.systems.base_system import BaseSystem

#: `fan_coil_type` when the row leaves it out.
DEFAULT_FAN_COIL_TYPE = 'FPFC'

#: The sizing-block entry a two-pipe build reads its changeover from (D-131).
CHANGEOVER_KEY = 'two_pipe_changeover'
CHANGEOVER_FIELDS = ('heating_at_or_below_c', 'cooling_at_or_above_c',
                     'minimum_mode_hours', 'outdoor_averaging_hours')
#: D-140: the idle override. `idle_override` (true/false) turns it on; the
#: served zones call for a mode when their summed predicted load to that
#: setpoint (multipliers included) exceeds `idle_call_threshold_w`.
IDLE_OVERRIDE_FIELD = 'idle_override'
IDLE_THRESHOLD_FIELD = 'idle_call_threshold_w'


def ventilated_by_air_loop(zone):
    """D-139: does an air loop with an outdoor-air intake already serve this
    zone? Then that loop ventilates it, and a fan coil added beside it takes
    no outdoor air. A zone no such loop serves keeps the fan coil's autosized
    outdoor air: it has no other ventilation."""
    return any(loop.airLoopHVACOutdoorAirSystem().is_initialized()
               for loop in zone.airLoopHVACs())


def is_two_pipe(fan_coil_type):
    """True only for 'TPFC'. Every other value, None and lower case
    included, builds the four-pipe (FPFC) coils below; the plant
    requirement check (`plants.py`) asks this same question."""
    return fan_coil_type == 'TPFC'


def has_changeover(config):
    """True when a build gets the D-131 outdoor-temperature changeover: a
    two-pipe fan coil WITH a heating side. The D-39 cooling-only variant
    (`heating` 'none') has nothing to change over to, so its cooling stays
    available all year."""
    return (is_two_pipe(config.get('fan_coil_type', DEFAULT_FAN_COIL_TYPE))
            and str(config.get('heating')) != 'none')


def is_changeover_manager(manager):
    """True for the AvailabilityManagerScheduled a two-pipe changeover put on
    its plant loop (D-131)."""
    return manager.additionalProperties().hasFeature(CHANGEOVER_KEY)


#: Feature on each changeover schedule naming the EMS prefix that drives it,
#: so teardown can find the whole set once nothing uses the schedules.
CHANGEOVER_EMS_FEATURE = 'two_pipe_changeover_ems'
_CHANGEOVER_EMS_SUFFIXES = ('OAT', 'Heating', 'Cooling', 'Env', 'Avg', 'Hours', 'Mode',
                            'Init', 'Program', 'Init_Manager', 'Program_Manager',
                            'Qh', 'Qc')
#: D-140: the idle override's per-zone load sensors are `{prefix}_Load{i}`.
_CHANGEOVER_ZONE_SENSOR = 'Load'
#: Objects that point at a changeover schedule without USING it.
_CHANGEOVER_SELF_REFERENCES = ('OS:AdditionalProperties', 'OS:EnergyManagementSystem:Actuator')


def remove_orphaned_changeovers(model):
    """Teardown half of D-131: drop each changeover whose loops and coils are
    gone — its availability managers left without a loop, then, once no
    coil or manager uses either schedule, the schedules and every EMS object
    of the set (sensors, actuators, globals, programs, calling managers)."""
    for manager in list(model.getAvailabilityManagerScheduleds()):
        if is_changeover_manager(manager) and not manager.loop().is_initialized():
            manager.remove()

    groups = {}
    for schedule in model.getScheduleConstants():
        prefix = schedule.additionalProperties().getFeatureAsString(CHANGEOVER_EMS_FEATURE)
        if prefix.is_initialized():
            groups.setdefault(prefix.get(), []).append(schedule)
    for prefix, group in groups.items():
        if any(source.iddObject().name() not in _CHANGEOVER_SELF_REFERENCES
               for schedule in group for source in schedule.sources()):
            continue
        names = {f'{prefix}_{suffix}' for suffix in _CHANGEOVER_EMS_SUFFIXES}
        zone_sensor = f'{prefix}_{_CHANGEOVER_ZONE_SENSOR}'
        for objects in (model.getEnergyManagementSystemProgramCallingManagers(),
                        model.getEnergyManagementSystemPrograms(),
                        model.getEnergyManagementSystemActuators(),
                        model.getEnergyManagementSystemSensors(),
                        model.getEnergyManagementSystemGlobalVariables()):
            for item in list(objects):
                name = item.nameString()
                if name in names or (name.startswith(zone_sensor)
                                     and name[len(zone_sensor):].isdigit()):
                    item.remove()
        for schedule in group:
            schedule.remove()


def changeover_parameters(sizing):
    """D-131: the two-pipe changeover from the sizing block, validated,
    with the D-140 idle override.

    :return: dict of the four `CHANGEOVER_FIELDS` (floats), `idle_override`
        (bool) and, when it is on, `idle_call_threshold_w` (float)
    :raise ValueError: a field is missing or not a finite number, the
        deadband is not positive, a duration is negative, `idle_override` is
        not true/false, or the override is on without a positive threshold
    """
    block = (sizing or {}).get(CHANGEOVER_KEY)
    if not isinstance(block, dict):
        raise ValueError(
            f"a two-pipe (TPFC) fan coil needs '{CHANGEOVER_KEY}' in its sizing block "
            f'(D-131), with {list(CHANGEOVER_FIELDS) + [IDLE_OVERRIDE_FIELD]}')
    values = {}
    for field in CHANGEOVER_FIELDS:
        value = block.get(field)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value)):
            raise ValueError(
                f"'{CHANGEOVER_KEY}.{field}' must be a finite number, not {value!r}")
        values[field] = float(value)
    if values['heating_at_or_below_c'] >= values['cooling_at_or_above_c']:
        raise ValueError(
            f"'{CHANGEOVER_KEY}': heating_at_or_below_c "
            f"({values['heating_at_or_below_c']}) must be below cooling_at_or_above_c "
            f"({values['cooling_at_or_above_c']}); the deadband keeps the plant from "
            'chattering between modes')
    for field in ('minimum_mode_hours', 'outdoor_averaging_hours'):
        if values[field] < 0:
            raise ValueError(f"'{CHANGEOVER_KEY}.{field}' must not be negative")
    override = block.get(IDLE_OVERRIDE_FIELD)
    if not isinstance(override, bool):
        raise ValueError(
            f"'{CHANGEOVER_KEY}.{IDLE_OVERRIDE_FIELD}' must be true or false (D-140), "
            f'not {override!r}')
    values[IDLE_OVERRIDE_FIELD] = override
    if override:
        threshold = block.get(IDLE_THRESHOLD_FIELD)
        if (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                or not math.isfinite(threshold) or threshold <= 0):
            raise ValueError(
                f"'{CHANGEOVER_KEY}.{IDLE_THRESHOLD_FIELD}' must be a positive finite "
                f'number when {IDLE_OVERRIDE_FIELD} is on (D-140), not {threshold!r}')
        values[IDLE_THRESHOLD_FIELD] = float(threshold)
    return values


def two_pipe_changeover(model, name, parameters, zones=()):
    """D-131: one heating/cooling mode for a two-pipe plant, switched on the
    outdoor dry-bulb, and (D-140) on the zones' calls when the plant idles.

    Two EMS-actuated availability schedules, one the complement of the other,
    so exactly one is on at any time. Erl keeps the mode between timesteps:
    the outdoor temperature, optionally averaged over
    `outdoor_averaging_hours`, moves the plant to cooling at or above
    `cooling_at_or_above_c` and to heating at or below
    `heating_at_or_below_c`, but only after `minimum_mode_hours` in the
    current mode. Each simulation environment starts in the mode its first
    outdoor temperature is nearer to.

    D-140, when `idle_override` is on: the plant also moves to cooling when
    the served zones call for cooling and not for heating, and back to
    heating in the mirror case, whatever the outdoor temperature. The zones
    call for a mode when their summed predicted sensible load to that
    setpoint (multipliers included) exceeds `idle_call_threshold_w`. The
    minimum time in a mode still applies.

    :param name: unique per system; the schedules are named after it
    :param parameters: `changeover_parameters` output
    :param zones: the zones the plant's fan coils serve; the idle override
        reads their loads
    :return: (cooling_availability, heating_availability) ScheduleConstant pair
    """
    from btap.modeling.hvac.systems.plant_loops import _ems_identifier

    heat = parameters['heating_at_or_below_c']
    cool = parameters['cooling_at_or_above_c']
    dwell = parameters['minimum_mode_hours']
    averaging = parameters['outdoor_averaging_hours']
    prefix = _ems_identifier(f'BTAP_TwoPipe_{name}')

    on_off = model.getScheduleTypeLimitsByName('OnOff')
    on_off = on_off.get() if on_off.is_initialized() else None
    schedules = {}
    for mode in ('Cooling', 'Heating'):
        schedule = openstudio.model.ScheduleConstant(model)
        schedule.setName(f'{name} Two-Pipe {mode} Availability')
        schedule.setValue(1.0 if mode == 'Heating' else 0.0)
        if on_off is not None:
            schedule.setScheduleTypeLimits(on_off)
        schedule.additionalProperties().setFeature(CHANGEOVER_EMS_FEATURE, prefix)
        schedules[mode] = schedule

    sensor = openstudio.model.EnergyManagementSystemSensor(
        model, 'Site Outdoor Air Drybulb Temperature')
    sensor.setName(f'{prefix}_OAT')
    sensor.setKeyName('Environment')
    actuators = {}
    for mode, schedule in schedules.items():
        actuator = openstudio.model.EnergyManagementSystemActuator(
            schedule, 'Schedule:Constant', 'Schedule Value')
        actuator.setName(f'{prefix}_{mode}')
        actuators[mode] = actuator
    idle = bool(parameters.get(IDLE_OVERRIDE_FIELD)) and bool(zones)
    names = {}
    for var in ('Env', 'Avg', 'Hours', 'Mode') + (('Qh', 'Qc') if idle else ()):
        variable = openstudio.model.EnergyManagementSystemGlobalVariable(
            model, f'{prefix}_{var}')
        names[var] = variable.nameString()

    oat = sensor.nameString()
    env, avg, hours, mode = names['Env'], names['Avg'], names['Hours'], names['Mode']
    average = (f'SET {avg} = {avg} + ({oat} - {avg}) * (@Min (ZoneTimeStep / {averaging!r}) 1)'
               if averaging > 0 else f'SET {avg} = {oat}')
    to_cooling, to_heating = f'({avg} >= {cool!r})', f'({avg} <= {heat!r})'
    loads = []
    if idle:
        qh, qc = names['Qh'], names['Qc']
        threshold = parameters[IDLE_THRESHOLD_FIELD]
        loads = [f'SET {qh} = 0', f'SET {qc} = 0']
        for index, zone in enumerate(zones):
            # Positive: the zone needs heat to reach its heating setpoint;
            # negative: it needs cooling to reach its cooling setpoint.
            load = openstudio.model.EnergyManagementSystemSensor(
                model, 'Zone Predicted Sensible Load to Setpoint Heat Transfer Rate')
            load.setName(f'{prefix}_{_CHANGEOVER_ZONE_SENSOR}{index}')
            load.setKeyName(zone.nameString())
            term = f'{load.nameString()} * {zone.multiplier()}'
            loads += [f'IF {load.nameString()} > 0',
                      f'  SET {qh} = {qh} + {term}',
                      'ELSE',
                      f'  SET {qc} = {qc} - {term}',
                      'ENDIF']
        to_cooling = (f'({to_cooling} || (({qh} < {threshold!r}) '
                      f'&& ({qc} > {threshold!r})))')
        to_heating = (f'({to_heating} || (({qc} < {threshold!r}) '
                      f'&& ({qh} > {threshold!r})))')
    lines = [
        # Mode 1 is heating, 0 cooling.
        f'IF CurrentEnvironment <> {env}',
        f'  SET {env} = CurrentEnvironment',
        f'  SET {avg} = {oat}',
        f'  SET {hours} = {dwell!r}',
        f'  IF {oat} >= {(heat + cool) / 2.0!r}',
        f'    SET {mode} = 0',
        '  ELSE',
        f'    SET {mode} = 1',
        '  ENDIF',
        'ENDIF',
        average,
        *loads,
        f'SET {hours} = {hours} + ZoneTimeStep',
        f'IF ({mode} == 1) && {to_cooling} && ({hours} >= {dwell!r})',
        f'  SET {mode} = 0',
        f'  SET {hours} = 0',
        f'ELSEIF ({mode} == 0) && {to_heating} && ({hours} >= {dwell!r})',
        f'  SET {mode} = 1',
        f'  SET {hours} = 0',
        'ENDIF',
        f"SET {actuators['Heating'].nameString()} = {mode}",
        f"SET {actuators['Cooling'].nameString()} = 1 - {mode}",
    ]
    # Erl refuses to read a global no program has set, so each environment
    # first zeroes them; the main program then sees a new environment.
    init = openstudio.model.EnergyManagementSystemProgram(model)
    init.setName(f'{prefix}_Init')
    init.setLines([f'SET {variable} = 0' for variable in names.values()])
    program = openstudio.model.EnergyManagementSystemProgram(model)
    program.setName(f'{prefix}_Program')
    program.setLines(lines)
    for point, item in (('BeginNewEnvironment', init),
                        ('BeginTimestepBeforePredictor', program)):
        manager = openstudio.model.EnergyManagementSystemProgramCallingManager(model)
        manager.setName(f'{item.nameString()}_Manager')
        manager.setCallingPoint(point)
        manager.addProgram(item)
    return schedules['Cooling'], schedules['Heating']


class FanCoils(BaseSystem):
    def preflight(self, model, zones, control_zone=None, namer='default',
                  remove_existing=False):
        """A two-pipe build refuses a missing or incoherent changeover before
        any teardown (D-131)."""
        if has_changeover(self.config):
            changeover_parameters(self.sizing)

    def build(self, model, zones, control_zone=None, namer='default',
              hw_loop=None, chw_loop=None):
        """:param control_zone: unused (legacy MAU sets no control zone); accepted for
            the shared build contract
        :param hw_loop: fan-coil heating (always hydronic)
        :param chw_loop: fan-coil cooling
        :return: list of openstudio.model.AirLoopHVAC
        """
        # D-39 (A4): config 'heating' => 'none' builds the COOLING-ONLY variant
        # (Table 8.4.4.7.-B System 5 heating "None") — no hot-water loop, no MAU
        # heating coil, zone fan coils with a zero-capacity always-off
        # placeholder heating coil (the FourPipeFanCoil object requires one).
        heating_none = str(self.config.get('heating')) == 'none'
        if hw_loop is None and not heating_none:
            raise ValueError('FanCoils requires a hot water loop (needs_boiler)')
        if chw_loop is None:
            raise ValueError('FanCoils requires a chilled water loop (needs_chiller)')

        always_on = model.alwaysOnDiscreteSchedule()
        fan_coil_type = self.config.get('fan_coil_type', DEFAULT_FAN_COIL_TYPE)
        mau_cooling_type = self.config.get('mau_cooling_type', 'DX')
        mau_heating_coil_type = ('None' if heating_none
                                 else self.config.get('mau_heating_coil_type', 'Gas'))
        with_mau = self.config.get('mau', True)

        if is_two_pipe(fan_coil_type) and heating_none:
            # D-131: no heating side, so nothing to change over to; the
            # cooling-only variant cools whenever the zones call for it.
            clg_avail_sch = htg_avail_sch = always_on
        elif is_two_pipe(fan_coil_type):
            # D-131: the outdoor temperature, not the date, picks the mode.
            clg_avail_sch, htg_avail_sch = two_pipe_changeover(
                model, chw_loop.nameString(), changeover_parameters(self.sizing), zones)
            self._changeover_plants(((hw_loop, htg_avail_sch),
                                     (chw_loop, clg_avail_sch)))
        else:
            clg_avail_sch, htg_avail_sch = schedules.seasonal_availability(model)

        # --- fan coils only (no MAU): ventilation comes from elsewhere, e.g. a DOAS
        #     composite part (the CBECS 'DOAS with fan coil ...' pattern) ---
        if not with_mau:
            for zone in zones:
                self.apply_zone_sizing(zone)
                self._add_zone_fan_coil(model, zone, fan_coil_type, always_on,
                                        htg_avail_sch, clg_avail_sch,
                                        hw_loop=hw_loop, chw_loop=chw_loop,
                                        ventilated=ventilated_by_air_loop(zone))
            return []

        # --- make-up air unit ---
        air_loop = openstudio.model.AirLoopHVAC(model)
        self.apply_system_sizing(air_loop)

        fan = openstudio.model.FanConstantVolume(model, always_on)
        fan.setName(f"{self.config['sys_abbr']} MAU Supply Fan")

        htg_coil = (None if mau_heating_coil_type == 'None'
                    else coils.heating_coil(model, mau_heating_coil_type, always_on,
                                            hw_loop=hw_loop,
                                            performance_profile=self.performance_profile))

        if mau_cooling_type == 'DX':
            clg_coil = coils.dx_cooling_single_speed(
                model, clg_avail_sch,
                performance_profile=self.performance_profile)
        elif mau_cooling_type in ('Hydronic', 'Hot Water', 'HotWater', 'Chilled Water'):
            clg_coil = openstudio.model.CoilCoolingWater(model, clg_avail_sch)
            chw_loop.addDemandBranchForComponent(clg_coil)
        else:
            raise ValueError(f"'{mau_cooling_type}' is not a valid MAU cooling type")

        oa_system = self.build_oa_system(model)

        supply_inlet_node = air_loop.supplyInletNode()
        fan.addToNode(supply_inlet_node)
        if htg_coil is not None:
            htg_coil.addToNode(supply_inlet_node)
        clg_coil.addToNode(supply_inlet_node)
        # #217: attach through BaseSystem so energy recovery reaches
        # the OA nodes, which only exist once attached.
        self.attach_oa_system(model, oa_system, supply_inlet_node)
        if self._full_outdoor_air():
            self.run_on_full_outdoor_air(model, air_loop, oa_system)
        self._supply_manager(model, air_loop).addToNode(air_loop.supplyOutletNode())

        # --- zones: sizing, fan coils, diffusers ---
        for zone in zones:
            self.apply_zone_sizing(zone)
            fan_coil = self._add_zone_fan_coil(model, zone, fan_coil_type, always_on,
                                               htg_avail_sch, clg_avail_sch,
                                               hw_loop=hw_loop, chw_loop=chw_loop,
                                               ventilated=True)
            diffuser = openstudio.model.AirTerminalSingleDuctUncontrolled(model, always_on)
            air_loop.addBranchForZone(zone, diffuser.to_StraightComponent())
            # D-111: the make-up-air terminal first, the fan coil after it.
            # The legacy order (the pinned gem's add_sys2_FPFC_sys5_TPFC) is
            # the reverse; see BaseSystem.terminal_first for why it fails.
            self.terminal_first(zone, diffuser, fan_coil)

        # parts insertion order matches legacy sys2/5: hr, clg, htg, sf, zone_htg, zone_clg, rf
        mau_clg_part = ('Hydronic'
                        if mau_cooling_type in ('Hydronic', 'Hot Water', 'HotWater',
                                                'Chilled Water')
                        else 'DX')
        naming.apply(namer, air_loop,
                     system_name=self.config['id'],
                     sys_abbr=self.config['sys_abbr'],
                     sys_oa='doas',
                     parts={
                         'sys_hr': 'none',
                         'sys_clg': mau_clg_part,
                         'sys_htg': self._legacy_htg_part(mau_heating_coil_type),
                         'sys_sf': 'cv',
                         'zone_htg': fan_coil_type,
                         'zone_clg': fan_coil_type,
                         'sys_rf': 'none',
                     },
                     suffix=None)
        return [air_loop]

    def _full_outdoor_air(self):
        """D-138: 100% outdoor air unless the sizing block says otherwise."""
        return row_facts.mau_full_outdoor_air(self.sizing)

    def _supply_manager(self, model, air_loop):
        """D-138: the Warmest load reset, unless the sizing block names only
        the single-zone-reheat limits (the legacy realisation)."""
        sizing = self.sizing
        single_zone_reheat = any(sizing.get(key) is not None
                                 for key in (supply_air.MIN_KEY, supply_air.MAX_KEY))
        warmest = any(sizing.get(key) is not None
                      for key in (supply_air.WARMEST_MIN_KEY, supply_air.WARMEST_MAX_KEY))
        if single_zone_reheat and not warmest:
            spm = openstudio.model.SetpointManagerSingleZoneReheat(model)
            return supply_air.apply_single_zone_reheat_limits(spm, air_loop, sizing)
        return supply_air.warmest_reset(
            model, sizing, name=f"{self.config['sys_abbr']} MAU Supply Air Temp Reset")

    def _add_zone_fan_coil(self, model, zone, fan_coil_type, always_on,
                           htg_avail_sch, clg_avail_sch, *, hw_loop, chw_loop,
                           ventilated):
        fc_fan = openstudio.model.FanConstantVolume(model, always_on)
        if hw_loop is None:  # D-39 cooling-only: zero-capacity always-off placeholder
            fc_htg_coil = openstudio.model.CoilHeatingElectric(
                model, model.alwaysOffDiscreteSchedule())
            fc_htg_coil.setNominalCapacity(0.0)
            fc_clg_coil = openstudio.model.CoilCoolingWater(
                model, clg_avail_sch if is_two_pipe(fan_coil_type) else always_on)
        elif is_two_pipe(fan_coil_type):
            fc_htg_coil = openstudio.model.CoilHeatingWater(model, htg_avail_sch)
            fc_clg_coil = openstudio.model.CoilCoolingWater(model, clg_avail_sch)
        else:  # FPFC
            fc_htg_coil = openstudio.model.CoilHeatingWater(model, always_on)
            fc_clg_coil = openstudio.model.CoilCoolingWater(model, always_on)
        if hw_loop is not None:
            hw_loop.addDemandBranchForComponent(fc_htg_coil)
        chw_loop.addDemandBranchForComponent(fc_clg_coil)

        fan_coil = openstudio.model.ZoneHVACFourPipeFanCoil(
            model, always_on, fc_fan, fc_clg_coil, fc_htg_coil)
        if ventilated:
            # D-139 (Table 8.4.x.7.-B Note (2)): one ventilation system.
            fan_coil.setMaximumOutdoorAirFlowRate(0.0)
        fan_coil.addToThermalZone(zone)
        # D-110: a fan coil this builder AUTHORS carries the mode-specific
        # sizing contract, so its cooling coil rates at the cooling airflow;
        # unmarked, a heating-dominated zone's cooling-coil UA inversion can
        # fail (#68, #236). Authoring, not re-sizing a submission: a model
        # merely loaded is never marked by this.
        mark_fan_coil_for_mode_specific_sizing(fan_coil)
        return fan_coil

    def _changeover_plants(self, loops):
        """D-131 (AHJ-18): each two-pipe plant is available only in its own
        mode. A fan coil still requests full water flow through a coil whose
        own availability schedule is off, so the idle loop circulated with no
        heat sink and pump heat ran the hot-water loop away
        (CheckForRunawayPlantTemps). The loops are this system's alone
        (`builder` builds them unshared)."""
        from btap.modeling.hvac.systems import plant_loops
        for loop, availability in loops:
            if loop is None:
                continue
            model = loop.model()
            manager = openstudio.model.AvailabilityManagerScheduled(model)
            manager.setName(f"{loop.nameString()} Two-Pipe Changeover")
            manager.setSchedule(availability)
            manager.additionalProperties().setFeature(CHANGEOVER_KEY, True)
            loop.addAvailabilityManager(manager)
            plant_loops.reserve_plant(loop, self.config['id'])

    def _legacy_htg_part(self, mau_heating_coil_type):
        """Legacy sys2 emits short fuel tokens ('g'/'e') for the MAU heating coil."""
        if mau_heating_coil_type in ('Gas', 'NaturalGas'):
            return 'g'
        if mau_heating_coil_type in ('Electric', 'Electricity', 'FuelOilNo2'):
            return 'e'
        if mau_heating_coil_type == 'None':
            return 'none'
        return mau_heating_coil_type
