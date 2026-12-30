"""Supply-air limits for a catalogue SetpointManagerSingleZoneReheat (D-136).

The SDK constructs the manager at -99/99 C. Catalogue systems also build
PROPOSED buildings, so a builder whose sizing block names no limits writes
ones that rest on the heating equipment actually on the loop:

- minimum 13 C, whatever the equipment;
- maximum 50 C when a gas, electric or hot-water coil on a loop designed for
  82 C water or hotter can heat the supply; otherwise 43 C (DX heating, a
  lower-temperature hot-water loop such as a 60 C heat-pump loop, or no
  heating coil at all).

A value the sizing block names wins, side by side.

`warmest_reset` is the load-reset manager of a 100%-outdoor-air make-up air
unit (D-138), with the same rule: the block's limits win.
"""

from __future__ import annotations

from btap._compat import opt

MIN_KEY = 'setpoint_manager_single_zone_reheat_supply_temp_min'
MAX_KEY = 'setpoint_manager_single_zone_reheat_supply_temp_max'

MINIMUM_C = 13.0
#: Fuel-fired, electric and high-temperature hot-water coils. A design
#: assumption from typical furnace temperature-rise ranges (D-136).
HIGH_MAXIMUM_C = 50.0
#: DX heating, low-temperature hot water, or no heating coil.
LOW_MAXIMUM_C = 43.0
#: Design hot-water supply at or above which a water coil counts as high
#: temperature: the 82 C the catalogue's boiler loops are designed for.
HIGH_TEMPERATURE_WATER_C = 82.0

_HIGH_COILS = frozenset((
    'OS_Coil_Heating_Gas', 'OS_Coil_Heating_Gas_MultiStage',
    'OS_Coil_Heating_Electric', 'OS_Coil_Heating_Electric_MultiStage',
))


def _heating_coils(air_loop):
    for component in air_loop.supplyComponents():
        unitary = opt(component.to_AirLoopHVACUnitarySystem())
        if unitary is not None:
            for inner in (opt(unitary.heatingCoil()),
                          opt(unitary.supplementalHeatingCoil())):
                if inner is not None:
                    yield inner
        else:
            yield component


def _coil_maximum(coil):
    kind = coil.iddObjectType().valueName()
    if kind in _HIGH_COILS:
        return HIGH_MAXIMUM_C
    if kind == 'OS_Coil_Heating_Water':
        water = opt(coil.to_WaterToAirComponent())
        loop = opt(water.plantLoop()) if water is not None else None
        if (loop is not None and loop.sizingPlant().designLoopExitTemperature()
                >= HIGH_TEMPERATURE_WATER_C):
            return HIGH_MAXIMUM_C
    return LOW_MAXIMUM_C


def equipment_maximum(air_loop):
    """The highest supply temperature the loop's heating equipment backs."""
    return max((_coil_maximum(coil) for coil in _heating_coils(air_loop)
                if coil.iddObjectType().valueName().startswith('OS_Coil_Heating')),
               default=LOW_MAXIMUM_C)


def apply_single_zone_reheat_limits(spm, air_loop, sizing):
    """Write the manager's limits: the sizing block's where it names them,
    else the D-136 equipment defaults. Call once the loop's heating coils
    are placed (and a hot-water coil is on its plant loop)."""
    minimum = sizing.get(MIN_KEY)
    maximum = sizing.get(MAX_KEY)
    spm.setMinimumSupplyAirTemperature(MINIMUM_C if minimum is None else minimum)
    spm.setMaximumSupplyAirTemperature(
        equipment_maximum(air_loop) if maximum is None else maximum)
    return spm


#: D-138: a 100%-outdoor-air make-up air unit resets its supply between these
#: on the zones' load (SetpointManager:Warmest, MaximumTemperature): as warm
#: as the neutral 20 C the zones are sized to receive, as cold as the
#: warmest-zone cooling demand needs, down to 13 C. The same reset the
#: pinned library's System 1 heat-pump make-up air unit uses.
WARMEST_MIN_KEY = 'setpoint_manager_warmest_supply_temp_min'
WARMEST_MAX_KEY = 'setpoint_manager_warmest_supply_temp_max'
WARMEST_MINIMUM_C = 13.0
WARMEST_MAXIMUM_C = 20.0


def warmest_reset(model, sizing=None, *, name=None):
    """A Warmest supply-temperature reset at the sizing block's limits where
    it names them, else 13-20 C. The caller places it on a supply outlet."""
    import openstudio

    sizing = sizing or {}
    minimum = sizing.get(WARMEST_MIN_KEY)
    maximum = sizing.get(WARMEST_MAX_KEY)
    spm = openstudio.model.SetpointManagerWarmest(model)
    if name:
        spm.setName(name)
    spm.setStrategy('MaximumTemperature')
    spm.setMinimumSetpointTemperature(WARMEST_MINIMUM_C if minimum is None else minimum)
    spm.setMaximumSetpointTemperature(WARMEST_MAXIMUM_C if maximum is None else maximum)
    return spm
