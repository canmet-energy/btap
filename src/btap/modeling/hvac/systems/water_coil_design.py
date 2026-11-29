"""Water cooling coils on a TEMPERED chilled-water loop: design air the water can make.

A `Coil:Cooling:Water` takes its design leaving-air state from the sizing
object that governs it: `Sizing:Zone` (cooling design supply-air temperature
and humidity ratio) for a zone-equipment coil such as a fan coil, and
`Sizing:System` (central cooling design supply-air temperature and humidity
ratio) for an air-loop coil. Its design entering-water temperature is the
loop's `Sizing:Plant` design exit temperature. The catalogue's sizing blocks
were written for ordinary 6-7 C chilled water: 13 C / 0.0085 kg/kg design
supply air.

On the tempered 15 C loop that the chilled-beam rows use, that design point
is outside what the water can produce, and the coil cannot be sized (#269,
measured on the five-zone fixture):

- the design leaving air (13 C) is colder than the entering water (15 C).
  EnergyPlus warns "leaving air temperature < entering water temperature"
  and resets the leaving air to 15.5 C, a 0.5 K approach;
- the design leaving humidity ratio (0.0085) is below saturation at the
  coldest surface the coil has, the entering water (0.0107 at 15 C, sea
  level), so wherever the entering air is wetter than that, the apparatus
  dew point falls below the water temperature. EnergyPlus revises the outlet
  state at constant capacity, which puts it BELOW the water temperature, and
  then reports "Calculation of cooling coil design UA failed" (88 fan-coil
  pairs). On an air loop the same 13 C setpoint left a coil controller
  unable to reach its setpoint at all ("FindRootSimpleController ...
  entering chilled water temperature should be below the setpoint", six VAV
  pairs). The remaining air-loop pairs sized with a 11.6 C design leaving
  air from 15 C water: no Severe, and no physical meaning.

The design point this module writes comes from the loop's own declared
profile, not from a new constant:

- leaving air no colder than the loop's design RETURN temperature (design
  exit plus design temperature difference). In a counter-flow coil the
  leaving air meets the entering water, so this gives an approach equal to
  the loop's own design temperature difference;
- leaving air no drier than saturation at the design EXIT (entering-water)
  temperature: a wet coil cannot dry air below the dew point of its coldest
  surface. Saturation is ASHRAE Fundamentals (2017) ch. 1 — the Hyland-Wexler
  saturation pressure over liquid water (eq. 6) and W = 0.621945 p_ws /
  (p - p_ws) (eq. 23) — at the standard-atmosphere pressure for the model's
  site elevation (eq. 3), sea level when the model has no Site.

It applies ONLY where the declared water cannot reach the governing design
humidity — saturation at the exit temperature above the design humidity
ratio — so an ordinary chilled-water loop, profiled or not, is untouched,
and so is every loop without an explicit profile (every shipped row whose
water coils sit on one).

On an air loop the supply-air SETPOINT is the coil's operating target as
well as its design one; a scheduled temperature setpoint at the loop's
supply outlet that is colder than the bound is raised to it, on a new
schedule, because the shared one may serve other loops.
"""

from __future__ import annotations

import math

from btap.modeling.hvac.components import schedules
from btap.modeling.hvac.systems import plant_loops

#: ASHRAE Fundamentals (2017) ch. 1 eq. 6, over liquid water (0-200 C), T in K.
_C8, _C9, _C10 = -5.8002206e3, 1.3914993, -4.8640239e-2
_C11, _C12, _C13 = 4.1764768e-5, -1.4452093e-8, 6.5459673
#: Ratio of the molecular masses of water and dry air (ch. 1 eq. 23).
_MOLECULAR_MASS_RATIO = 0.621945
#: Standard-atmosphere sea-level pressure, Pa (ch. 1 eq. 3).
_SEA_LEVEL_PA = 101325.0


def saturation_pressure(t_c):
    """Saturation pressure of water vapour over liquid water, Pa."""
    if not 0.0 <= t_c <= 200.0:
        raise ValueError(f'{t_c} C is outside the liquid-water correlation (0-200 C)')
    t = t_c + 273.15
    return math.exp(_C8 / t + _C9 + _C10 * t + _C11 * t ** 2 + _C12 * t ** 3
                    + _C13 * math.log(t))


def standard_pressure(elevation_m):
    """Standard-atmosphere barometric pressure at an elevation, Pa."""
    return _SEA_LEVEL_PA * (1.0 - 2.25577e-5 * elevation_m) ** 5.2559


def saturation_humidity_ratio(t_c, pressure_pa=_SEA_LEVEL_PA):
    """Humidity ratio of saturated moist air, kg water per kg dry air."""
    p_ws = saturation_pressure(t_c)
    return _MOLECULAR_MASS_RATIO * p_ws / (pressure_pa - p_ws)


def _site_pressure(model):
    site = model.site()
    if site.is_initialized():
        return standard_pressure(site.get().elevation())
    return _SEA_LEVEL_PA


def design_bounds(model, loop):
    """``(minimum leaving-air temperature C, minimum leaving humidity ratio)``
    the loop's declared chilled-water profile can produce, or None when the
    loop declares no chilled-water profile."""
    profile = plant_loops.temperature_profile(loop)
    if profile is None or profile.get('loop_kind') != 'chilled_water':
        return None
    exit_c = profile['design_exit_temperature']
    return (exit_c + profile['design_temperature_difference'],
            saturation_humidity_ratio(exit_c, _site_pressure(model)))


def demand_coils(loop):
    """The CoilCoolingWater objects on `loop`'s demand side."""
    out = []
    for component in loop.demandComponents():
        coil = component.to_CoilCoolingWater()
        if coil.is_initialized():
            out.append(coil.get())
    return out


def _zone_of(coil):
    component = coil.containingZoneHVACComponent()
    if not component.is_initialized():
        return None
    zone = component.get().thermalZone()
    return zone.get() if zone.is_initialized() else None


def _bound_zone_sizing(zone, t_min, w_min):
    sizing = zone.sizingZone()
    if (sizing.zoneCoolingDesignSupplyAirTemperatureInputMethod() != 'SupplyAirTemperature'
            or sizing.zoneCoolingDesignSupplyAirTemperature() < t_min):
        sizing.setZoneCoolingDesignSupplyAirTemperatureInputMethod('SupplyAirTemperature')
        sizing.setZoneCoolingDesignSupplyAirTemperature(t_min)
    if sizing.zoneCoolingDesignSupplyAirHumidityRatio() < w_min:
        sizing.setZoneCoolingDesignSupplyAirHumidityRatio(w_min)


def _max_value(schedule):
    constant = schedule.to_ScheduleConstant()
    if constant.is_initialized():
        return constant.get().value()
    ruleset = schedule.to_ScheduleRuleset()
    if not ruleset.is_initialized():
        return None
    days = [ruleset.get().defaultDaySchedule()]
    days += [rule.daySchedule() for rule in ruleset.get().scheduleRules()]
    return max(v for day in days for v in day.values())


def _raise_supply_setpoints(model, air_loop, t_min):
    raised = []
    for node in air_loop.supplyOutletNodes():
        for manager in node.setpointManagers():
            scheduled = manager.to_SetpointManagerScheduled()
            if not scheduled.is_initialized():
                continue
            scheduled = scheduled.get()
            if scheduled.controlVariable() != 'Temperature':
                continue
            current = _max_value(scheduled.schedule())
            if current is None or current >= t_min:
                continue
            old = scheduled.schedule()
            new = schedules.constant_ruleset(
                model, f'{old.nameString()} {t_min:g} C (tempered chilled water)', t_min)
            scheduled.setSchedule(new)
            if old.directUseCount() == 0:
                old.remove()
            raised.append(scheduled.nameString())
    return raised


def bound_to_chilled_water(model, chw_loop, coils):
    """Bound each of `coils` (CoilCoolingWater on `chw_loop`) to the design
    air its water can produce. Returns ``[(coil name, what was bounded)]``;
    an empty list when the loop's water can reach the existing design."""
    bounds = design_bounds(model, chw_loop)
    if bounds is None:
        return []
    t_min, w_min = bounds
    changed = []
    for coil in coils:
        loop = coil.plantLoop()
        if not loop.is_initialized() or loop.get().handle() != chw_loop.handle():
            continue
        zone = _zone_of(coil)
        if zone is not None:
            if zone.sizingZone().zoneCoolingDesignSupplyAirHumidityRatio() >= w_min:
                continue
            _bound_zone_sizing(zone, t_min, w_min)
            changed.append((coil.nameString(), f'Sizing:Zone {zone.nameString()}'))
            continue
        air_loop = coil.airLoopHVAC()
        if not air_loop.is_initialized():
            continue
        air_loop = air_loop.get()
        system = air_loop.sizingSystem()
        if system.centralCoolingDesignSupplyAirHumidityRatio() >= w_min:
            continue
        if system.centralCoolingDesignSupplyAirTemperature() < t_min:
            system.setCentralCoolingDesignSupplyAirTemperature(t_min)
        system.setCentralCoolingDesignSupplyAirHumidityRatio(w_min)
        # The zones' design airflow is what the loop's terminals are sized to
        # deliver; designed at the old supply temperature it would starve them.
        for zone in air_loop.thermalZones():
            _bound_zone_sizing(zone, t_min, w_min)
        raised = _raise_supply_setpoints(model, air_loop, t_min)
        changed.append((coil.nameString(),
                        f'Sizing:System {air_loop.nameString()}'
                        + (f'; setpoint {", ".join(raised)}' if raised else '')))
    return changed
