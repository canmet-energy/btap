"""Per-zone direct evaporative coolers (port of legacy model_add_evap_cooler,
Prototype.hvac_systems.rb at the pinned openstudio-standards revision): one
air loop per zone with a direct research-special evaporative cooler and a
supply-air setpoint that follows outdoor wet-bulb.

Three legacy behaviours are ported (phylroy, option 2 of the evap unmet-hours
review; they reverse D-66's "EMS NOT replicated" simplification):

- the loop runs on 100% outdoor air (legacy sets the minimum outdoor-air
  fraction schedule to always-on). A recirculating evap loop re-wets its own
  return air and cannot reach the wet-bulb setpoint. #449 keeps that only
  where it matters: at or above the 21.1 C design supply temperature. Below
  it the media does no work, and a cooling call on a cold day blew outdoor
  air at down to -27 C into the zone (180 unmet heating hours in a
  Yellowknife core zone), so a dry-bulb economizer mixes return air to the
  supply setpoint instead, never below the ventilation minimum
  (`add_return_air_mixing`);
- supply airflow is sized for the supply temperature the cooler can actually
  make, the 70 F (21.1 C) design minimum, at the zone and the system. The
  OpenStudio defaults (14 C zone, 12.8 C system) sized roughly a third of the
  airflow the cooler needs;
- the loop runs only on a zone cooling call: an EMS program sets the loop's
  availability schedule on while the zone's predicted sensible load to its
  cooling setpoint is negative, as legacy does. (Not the fan's: the
  OpenStudio translator overwrites an air-loop fan's availability with the
  loop's, so a fan schedule never reaches EnergyPlus.) A caller's
  `availability_schedule=` therefore cannot replace the loop schedule without
  disabling the cooling call; `set_operating_schedule` makes the program
  require both instead.

The consequence of the last two together: a zone served only by an evap loop
gets NO outdoor air outside cooling calls. `btap.modeling.build_system`
discloses it as a warning, and as an audit warning when given an audit."""

from __future__ import annotations

import openstudio

from btap._compat import sorted_by_name
from btap.modeling.hvac import equipment_class
from btap.modeling.hvac.systems.base_system import BaseSystem

#: Stamped on an evap air loop that runs only on a zone cooling call. The
#: value is the EMS name prefix of the control objects, so teardown removes
#: exactly them.
COOLING_CALL_FEATURE = 'btap_evap_cooling_call'

#: The EMS sensor legacy reads: negative while the zone needs cooling.
COOLING_CALL_VARIABLE = 'Zone Predicted Sensible Load to Cooling Setpoint Heat Transfer Rate'


class EvapCooler(BaseSystem):
    def build(self, model, zones, control_zone=None, namer='default',
              hw_loop=None, chw_loop=None):
        always_on = model.alwaysOnDiscreteSchedule()
        # The legacy evap-cooler design supply temperatures: 70 F minimum, 78 F
        # maximum, and a 3 R wet-bulb approach (Prototype.hvac_systems.rb
        # :4427-4432). The conversions are the same OpenStudio.convert calls
        # the legacy code makes, so the SI field values are bit-identical
        # (21.111111111111143 / 25.5555555555556 C, 1.6666666666666667 K).
        clg_dsgn_sup_air_temp_c = openstudio.convert(70.0, 'F', 'C').get()
        max_clg_dsgn_sup_air_temp_c = openstudio.convert(78.0, 'F', 'C').get()
        approach_k = openstudio.convert(3.0, 'R', 'K').get()
        air_loops = []
        for zone in sorted_by_name(zones):
            air_loop = openstudio.model.AirLoopHVAC(model)
            # Declared POSITIVELY, not left undeclared. A direct evaporative
            # cooler has no refrigeration cycle, so NECB Table 8.4.4.7.-A's
            # residential identity branch — air-cooled unitary, packaged
            # terminal or room AC, heat pumps, fan coils — cannot reach it. An
            # undeclared loop would fall through to an inference instead, and
            # this is a fact the catalogue row knows for certain.
            equipment_class.declare(air_loop, 'evaporative')
            air_loop.setName(f"{self.config['id']} | {zone.nameString()}")

            fan = openstudio.model.FanConstantVolume(model, always_on)
            fan.setName(f"{air_loop.nameString()} Fan")

            evap = openstudio.model.EvaporativeCoolerDirectResearchSpecial(
                model, always_on)
            evap.setName(f"{air_loop.nameString()} Evap Media")
            # The default 90% design effectiveness comes from legacy
            # model_add_evap_cooler
            # (Prototype.hvac_systems.rb:4501), which cites
            # https://basc.pnnl.gov/resource-guides/evaporative-cooling-systems#edit-group-description
            evap.setCoolerDesignEffectiveness(
                self.performance_profile[
                    'evaporative_cooler_design_effectiveness'])

            supply_inlet_node = air_loop.supplyInletNode()
            fan.addToNode(supply_inlet_node)
            evap.addToNode(supply_inlet_node)
            oa_system = self.add_oa_system(model, supply_inlet_node)
            self.run_on_full_outdoor_air(model, air_loop, oa_system)

            # Size the airflow on the warmest air the cooler is designed to
            # supply, as legacy adjust_sizing_system does for the loop.
            air_loop.sizingSystem().setCentralCoolingDesignSupplyAirTemperature(
                clg_dsgn_sup_air_temp_c)
            zone_sizing = zone.sizingZone()
            zone_sizing.setZoneCoolingDesignSupplyAirTemperatureInputMethod(
                'SupplyAirTemperature')
            zone_sizing.setZoneCoolingDesignSupplyAirTemperature(clg_dsgn_sup_air_temp_c)

            # Mirrors legacy :4451-4457.
            spm = openstudio.model.SetpointManagerFollowOutdoorAirTemperature(model)
            spm.setReferenceTemperatureType('OutdoorAirWetBulb')
            spm.setMaximumSetpointTemperature(max_clg_dsgn_sup_air_temp_c)
            spm.setMinimumSetpointTemperature(clg_dsgn_sup_air_temp_c)
            spm.setOffsetTemperatureDifference(approach_k)
            spm.addToNode(air_loop.supplyOutletNode())

            diffuser = openstudio.model.AirTerminalSingleDuctUncontrolled(model, always_on)
            air_loop.addBranchForZone(zone, diffuser.to_StraightComponent())
            # No size_zone_for_unheated_outdoor_air: the loop runs only on a
            # cooling call, so it delivers no outdoor air while the zone heats.
            add_cooling_call_control(model, air_loop, zone)
            add_return_air_mixing(model, air_loop, oa_system, clg_dsgn_sup_air_temp_c)
            air_loops.append(air_loop)
        return air_loops


def _prefix(air_loop):
    return f"BTAP_Evap_{str(air_loop.handle()).strip('{}').replace('-', '')}"


def _program_lines(load, status, hours=None):
    call = f'{load} < 0.0' if hours is None else f'({load} < 0.0) && ({hours} > 0.0)'
    return (f'IF {call}', f'SET {status} = 1', 'ELSE', f'SET {status} = 0', 'ENDIF')


def add_cooling_call_control(model, air_loop, zone):
    """Make `air_loop` available only while `zone` calls for cooling (legacy
    model_add_evap_cooler's availability EMS, Prototype.hvac_systems.rb).

    An EMS program sets a constant schedule, the loop's availability, to 1
    while the zone's predicted sensible load to its cooling setpoint is
    negative and to 0 otherwise, at legacy's calling point."""
    prefix = _prefix(air_loop)
    schedule = openstudio.model.ScheduleConstant(model)
    schedule.setName(f'{prefix}_Schedule')
    schedule.setValue(1.0)
    air_loop.setAvailabilitySchedule(schedule)

    sensor = openstudio.model.EnergyManagementSystemSensor(model, COOLING_CALL_VARIABLE)
    sensor.setName(f'{prefix}_Load')
    sensor.setKeyName(zone.nameString())

    actuator = openstudio.model.EnergyManagementSystemActuator(
        schedule, 'Schedule:Constant', 'Schedule Value')
    actuator.setName(f'{prefix}_Status')

    program = openstudio.model.EnergyManagementSystemProgram(model)
    program.setName(f'{prefix}_Program')
    for line in _program_lines(sensor.nameString(), actuator.nameString()):
        program.addLine(line)

    manager = openstudio.model.EnergyManagementSystemProgramCallingManager(model)
    manager.setName(f'{prefix}_Manager')
    manager.setCallingPoint('AfterPredictorAfterHVACManagers')
    manager.addProgram(program)

    air_loop.additionalProperties().setFeature(COOLING_CALL_FEATURE, prefix)
    return program


#: The mixing objects' name suffixes, under the loop's `_prefix`.
_MIXING_SUFFIXES = ('FullOA', 'OAT', 'FullOAStatus', 'FullOAProgram', 'FullOAManager')


def add_return_air_mixing(model, air_loop, oa_system, full_outdoor_air_c):
    """Run `air_loop` on 100% outdoor air only at or above `full_outdoor_air_c`
    (#449); below it a FixedDryBulb economizer mixes return air to the
    supply setpoint, down to the controller's ventilation minimum.

    An EMS program sets the controller's minimum-fraction schedule to 1 at or
    above the switch and to 0 below it. The schedule is a fraction of SUPPLY
    air, so 0 falls back to the autosized minimum outdoor-air flow, the
    ventilation rate, not to none. Call after `add_cooling_call_control`:
    the objects share its prefix, so `remove_cooling_call_control` removes
    them too."""
    prefix = _prefix(air_loop)
    schedule = openstudio.model.ScheduleConstant(model)
    schedule.setName(f'{prefix}_FullOA')
    schedule.setValue(1.0)
    controller = oa_system.getControllerOutdoorAir()
    controller.setMinimumFractionofOutdoorAirSchedule(schedule)
    controller.setEconomizerControlType('FixedDryBulb')

    sensor = openstudio.model.EnergyManagementSystemSensor(
        model, 'Site Outdoor Air Drybulb Temperature')
    sensor.setName(f'{prefix}_OAT')
    sensor.setKeyName('Environment')
    actuator = openstudio.model.EnergyManagementSystemActuator(
        schedule, 'Schedule:Constant', 'Schedule Value')
    actuator.setName(f'{prefix}_FullOAStatus')
    program = openstudio.model.EnergyManagementSystemProgram(model)
    program.setName(f'{prefix}_FullOAProgram')
    for line in (f'IF {sensor.nameString()} >= {full_outdoor_air_c!r}',
                 f'SET {actuator.nameString()} = 1', 'ELSE',
                 f'SET {actuator.nameString()} = 0', 'ENDIF'):
        program.addLine(line)
    manager = openstudio.model.EnergyManagementSystemProgramCallingManager(model)
    manager.setName(f'{prefix}_FullOAManager')
    manager.setCallingPoint('BeginTimestepBeforePredictor')
    manager.addProgram(program)
    return program


def has_cooling_call_control(air_loop):
    """Is `air_loop` an evap loop that runs only on a zone cooling call?"""
    return air_loop.additionalProperties().getFeatureAsString(
        COOLING_CALL_FEATURE).is_initialized()


def _named(model, getter, name):
    return next((item for item in getattr(model, getter)() if item.nameString() == name),
                None)


def operating_schedule(air_loop):
    """The schedule `set_operating_schedule` gave `air_loop`, or None."""
    stored = air_loop.additionalProperties().getFeatureAsString(COOLING_CALL_FEATURE)
    if not stored.is_initialized():
        return None
    sensor = _named(air_loop.model(), 'getEnergyManagementSystemSensors',
                    f'{stored.get()}_Hours')
    if sensor is None:
        return None
    schedule = air_loop.model().getScheduleByName(sensor.keyName())
    return schedule.get() if schedule.is_initialized() else None


def set_operating_schedule(air_loop, schedule):
    """Run a cooling-call evap loop only while `schedule` is also on.

    Replacing the loop's availability schedule would discard the cooling call,
    so the schedule is read by the EMS program instead. Returns True if the
    program changed."""
    prefix = air_loop.additionalProperties().getFeatureAsString(COOLING_CALL_FEATURE).get()
    model = air_loop.model()
    current = operating_schedule(air_loop)
    if current is not None and current.handle() == schedule.handle():
        return False
    sensor = _named(model, 'getEnergyManagementSystemSensors', f'{prefix}_Hours')
    if sensor is None:
        sensor = openstudio.model.EnergyManagementSystemSensor(model, 'Schedule Value')
        sensor.setName(f'{prefix}_Hours')
    sensor.setKeyName(schedule.nameString())
    program = _named(model, 'getEnergyManagementSystemPrograms', f'{prefix}_Program')
    program.setLines(list(_program_lines(f'{prefix}_Load', f'{prefix}_Status',
                                         sensor.nameString())))
    return True


def remove_cooling_call_control(air_loop):
    """Remove the EMS objects `add_cooling_call_control` made for `air_loop`,
    so teardown does not strand them. A loop that remains is put back on
    always-on availability."""
    stored = air_loop.additionalProperties().getFeatureAsString(COOLING_CALL_FEATURE)
    if not stored.is_initialized():
        return
    prefix = stored.get()
    model = air_loop.model()
    names = {f'{prefix}_{suffix}' for suffix in
             ('Manager', 'Program', 'Status', 'Load', 'Hours', 'Schedule',
              *_MIXING_SUFFIXES)}
    for getter in ('getEnergyManagementSystemProgramCallingManagers',
                   'getEnergyManagementSystemPrograms',
                   'getEnergyManagementSystemActuators',
                   'getEnergyManagementSystemSensors'):
        for item in list(getattr(model, getter)()):
            if item.nameString() in names:
                item.remove()
    schedule = _named(model, 'getScheduleConstants', f'{prefix}_Schedule')
    if schedule is not None:
        if air_loop.availabilitySchedule().handle() == schedule.handle():
            air_loop.setAvailabilitySchedule(model.alwaysOnDiscreteSchedule())
        schedule.remove()
    full_oa = _named(model, 'getScheduleConstants', f'{prefix}_FullOA')
    if full_oa is not None:
        # a loop that remains goes back to legacy's 100% outdoor air
        controller = air_loop.airLoopHVACOutdoorAirSystem()
        if controller.is_initialized():
            controller = controller.get().getControllerOutdoorAir()
            controller.setMinimumFractionofOutdoorAirSchedule(model.alwaysOnDiscreteSchedule())
            controller.setEconomizerControlType('NoEconomizer')
        full_oa.remove()
    air_loop.additionalProperties().resetFeature(COOLING_CALL_FEATURE)
