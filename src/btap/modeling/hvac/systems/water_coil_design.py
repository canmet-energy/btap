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
profile, with no constant of its own:

- HUMIDITY, physics: leaving air no drier than saturation at the design
  EXIT (entering-water) temperature. A wet coil cannot dry air below the
  dew point of its coldest surface, which is the entering water. Saturation
  is ASHRAE Fundamentals (2017) ch. 1 — Hyland-Wexler over liquid water
  (eq. 6) at 0 C and above, over ice (eq. 5) below 0 C, where a coil
  surface frosts — and W = 0.621945 p_ws / (p - p_ws) (eq. 23), at the
  standard-atmosphere pressure for the model's site elevation (eq. 3), sea
  level when the model has no Site.
- TEMPERATURE, a cited design convention: leaving air no colder than the
  loop's design LEAVING-water temperature (exit plus design difference) —
  no temperature cross. The physical floor is the entering water: no coil
  of finite area makes air colder than that. Between the two, a leaving air
  below the leaving water is a temperature cross: impossible in parallel
  flow, and in counter- or cross-flow reached only as effectiveness
  approaches its limit, at disproportionate area (Incropera & DeWitt,
  Fundamentals of Heat and Mass Transfer, ch. 11, the effectiveness-NTU
  method). The coils here are written `CrossFlow` (the OpenStudio default),
  and designing without a cross is the convention that keeps the design
  inside the range a finite coil reaches. Measured on the fixture: with the
  humidity bound alone (leaving air at EnergyPlus's own 15.5 C reset) all
  five fan coils failed to size; at the no-cross 18 C, none did.

It applies ONLY where the declared water cannot reach the governing design:
the design humidity is below saturation at the exit temperature, OR the
design supply temperature is below the no-cross bound. The two are checked
INDEPENDENTLY (#282 item 6, Astra): a humid design point (0.012 kg/kg) at
13 C on a 15 C loop passed the humidity test and kept a leaving air colder
than the entering water. A zone sized by TemperatureDifference is judged at
its coolest cooling setpoint less that difference. An ordinary chilled-water
loop, profiled or not, is untouched, and so is every loop without an
explicit profile (every shipped row whose water coils sit on one). A
sub-zero (glycol) loop is therefore inert: its saturation over ice is far
below any design supply humidity, and its leaving water below any design
supply temperature.

Where the bounded supply air could not cool a served zone at all — at or
above the coolest cooling setpoint that zone's thermostat ever asks for, so
the zone's sensible design airflow would be unbounded — the build is
REFUSED with `TemperedWaterRefusal`. The builder runs this build on a clone
first for any row that declares a chilled-water profile, so the refusal
lands before teardown.

`Sizing:Zone` is ZONE-WIDE: bounding it for a fan coil also resizes every
other piece of equipment that sizes from it (in the make-up-air fan-coil
rows, the make-up-air unit). Each rewrite is disclosed with a
`TemperedWaterDesignWarning` naming the zone and the old and new design.

On an air loop the supply-air SETPOINT is the coil's operating target as
well as its design one, and it is bounded even where the design already is
(#450: the make-up-air unit designs at 20 C and its Warmest reset fell to
13 C, below 15 C water, tripping the coil controller every summer). Every
value of a scheduled temperature setpoint at the loop's supply outlet that is
colder than the bound is raised to it, on a copy of the schedule, because the
original may serve other loops; a reset between authored limits (Warmest,
SingleZoneReheat, OutdoorAirReset, FollowOutdoorAirTemperature) has each
limit below the bound raised to it in place. A
scheduled MAXIMUM humidity-ratio setpoint at the coil's outlet or the loop's
supply outlet (the CRAH's) is raised, the same way, to saturation at that
bound: a humidity-controlling coil controller shuts the water off when the
water is not colder than the ceiling's dew point.
"""

from __future__ import annotations

import math
import warnings

from btap.modeling.hvac.systems import plant_loops

#: ASHRAE Fundamentals (2017) ch. 1 eq. 6, over liquid water (0-200 C), T in K.
_C8, _C9, _C10 = -5.8002206e3, 1.3914993, -4.8640239e-2
_C11, _C12, _C13 = 4.1764768e-5, -1.4452093e-8, 6.5459673
#: Ch. 1 eq. 5, over ice (-100-0 C), T in K.
_C1, _C2, _C3, _C4 = -5.6745359e3, 6.3925247, -9.677843e-3, 6.2215701e-7
_C5, _C6, _C7 = 2.0747825e-9, -9.484024e-13, 4.1635019
#: Ratio of the molecular masses of water and dry air (ch. 1 eq. 23).
_MOLECULAR_MASS_RATIO = 0.621945
#: Standard-atmosphere sea-level pressure, Pa (ch. 1 eq. 3).
_SEA_LEVEL_PA = 101325.0


class TemperedWaterRefusal(ValueError):
    """The chilled water is too warm for the supply air to cool a served zone."""


class TemperedWaterDesignWarning(UserWarning):
    """A zone-wide or system-wide cooling design was bounded by the water."""


def saturation_pressure(t_c):
    """Saturation pressure of water vapour, Pa: over ice below 0 C, over
    liquid water from 0 C (ASHRAE Fundamentals 2017 ch. 1 eqs. 5 and 6)."""
    if not -100.0 <= t_c <= 200.0:
        raise ValueError(f'{t_c} C is outside the saturation correlations (-100-200 C)')
    t = t_c + 273.15
    if t_c < 0.0:
        return math.exp(_C1 / t + _C2 + _C3 * t + _C4 * t ** 2 + _C5 * t ** 3
                        + _C6 * t ** 4 + _C7 * math.log(t))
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
    """``(minimum leaving-air temperature C, minimum leaving humidity ratio,
    design exit temperature C)`` for the loop's declared chilled-water
    profile, or None when the loop declares none."""
    profile = plant_loops.temperature_profile(loop)
    if profile is None or profile.get('loop_kind') != 'chilled_water':
        return None
    exit_c = profile['design_exit_temperature']
    return (exit_c + profile['design_temperature_difference'],
            saturation_humidity_ratio(exit_c, _site_pressure(model)),
            exit_c)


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


def _day_schedules(schedule):
    """Every day schedule of a ScheduleRuleset, or None for another type."""
    ruleset = schedule.to_ScheduleRuleset()
    if not ruleset.is_initialized():
        return None
    ruleset = ruleset.get()
    return ([ruleset.defaultDaySchedule(), ruleset.summerDesignDaySchedule(),
             ruleset.winterDesignDaySchedule(), ruleset.holidaySchedule()]
            + [rule.daySchedule() for rule in ruleset.scheduleRules()])


def schedule_values(schedule):
    """Every value `schedule` can take, or None when its type is not read."""
    constant = schedule.to_ScheduleConstant()
    if constant.is_initialized():
        return [constant.get().value()]
    days = _day_schedules(schedule)
    if days is None:
        return None
    return [v for day in days for v in day.values()]


def _coolest_cooling_setpoint(zone):
    thermostat = zone.thermostatSetpointDualSetpoint()
    if not thermostat.is_initialized():
        return None
    schedule = thermostat.get().coolingSetpointTemperatureSchedule()
    if not schedule.is_initialized():
        return None
    values = schedule_values(schedule.get())
    return min(values) if values else None


def _zone_design_supply_temperature(zone):
    """The zone's cooling design supply-air temperature, C, or None when it
    is a TemperatureDifference whose setpoint cannot be read."""
    sizing = zone.sizingZone()
    if sizing.zoneCoolingDesignSupplyAirTemperatureInputMethod() == 'SupplyAirTemperature':
        return sizing.zoneCoolingDesignSupplyAirTemperature()
    coolest = _coolest_cooling_setpoint(zone)
    if coolest is None:
        return None
    return coolest - sizing.zoneCoolingDesignSupplyAirTemperatureDifference()


def _zone_design_is_unreachable(zone, t_min, w_min):
    sizing = zone.sizingZone()
    if sizing.zoneCoolingDesignSupplyAirHumidityRatio() < w_min:
        return True
    supply = _zone_design_supply_temperature(zone)
    return supply is not None and supply < t_min


def _refuse_if_it_cannot_cool(zone, t_min, exit_c):
    coolest = _coolest_cooling_setpoint(zone)
    if coolest is not None and t_min >= coolest:
        raise TemperedWaterRefusal(
            f"a {exit_c:g} C chilled-water loop cannot cool zone "
            f"'{zone.nameString()}': the warmest-water design supply air it "
            f"allows ({t_min:g} C, its design leaving-water temperature) is not "
            f"below the zone's coolest cooling setpoint ({coolest:g} C), so the "
            "zone's design cooling airflow is unbounded. Choose a colder "
            "chilled-water plant, or a terminal designed for this water "
            "(e.g. chilled beams).")


def _describe(sizing):
    if sizing.zoneCoolingDesignSupplyAirTemperatureInputMethod() == 'SupplyAirTemperature':
        return f'{sizing.zoneCoolingDesignSupplyAirTemperature():g} C'
    return (f'{sizing.zoneCoolingDesignSupplyAirTemperatureDifference():g} K below '
            'the zone (TemperatureDifference)')


def _bound_zone_sizing(zone, t_min, w_min, exit_c, why):
    sizing = zone.sizingZone()
    old_t, old_w = _describe(sizing), sizing.zoneCoolingDesignSupplyAirHumidityRatio()
    changed = False
    supply = _zone_design_supply_temperature(zone)
    # Never LOWER a design supply the water can already make.
    if supply is None or supply < t_min:
        sizing.setZoneCoolingDesignSupplyAirTemperatureInputMethod('SupplyAirTemperature')
        sizing.setZoneCoolingDesignSupplyAirTemperature(t_min)
        changed = True
    if old_w < w_min:
        sizing.setZoneCoolingDesignSupplyAirHumidityRatio(w_min)
        changed = True
    if changed:
        warnings.warn(TemperedWaterDesignWarning(
            f"Sizing:Zone '{zone.nameString()}': cooling design supply air "
            f"{old_t} / {old_w:.5f} kg/kg -> {t_min:g} C / {w_min:.5f} kg/kg, "
            f"because {why} is on a {exit_c:g} C chilled-water loop. Sizing:Zone "
            "is zone-wide: every other piece of equipment in this zone that "
            "sizes from it is resized too."), stacklevel=4)


def _clamped_copy(model, schedule, floor, label):
    """A copy of `schedule` with every value below `floor` raised to it,
    named with `label`.

    Only constant and ruleset schedules reach here (`schedule_values` reads no
    other kind). Every cast goes through `opt`: an empty crash-family optional
    SEGFAULTS on a bare `.get()` (D-79)."""
    from btap._compat import opt
    constant = opt(schedule.to_ScheduleConstant())
    if constant is not None:
        copy = opt(constant.clone(model).to_ScheduleConstant())
        if copy is None:
            raise RuntimeError(f'could not copy schedule {schedule.nameString()!r}')
        copy.setValue(max(copy.value(), floor))
    else:
        ruleset = opt(schedule.to_ScheduleRuleset())
        copy = opt(ruleset.clone(model).to_ScheduleRuleset()) if ruleset is not None else None
        if copy is None:
            raise RuntimeError(
                f'schedule {schedule.nameString()!r} is neither constant nor ruleset')
        for day in _day_schedules(copy):
            for time, value in zip(day.times(), day.values()):
                if value < floor:
                    day.addValue(time, floor)
    copy.setName(f'{schedule.nameString()} ({label}, tempered chilled water)')
    return copy


#: Temperature setpoint managers that compute a supply setpoint between
#: authored limits, with the getter/setter pairs of the limits that can put it
#: below the bound. Raised IN PLACE: a manager belongs to one node. #450: the
#: make-up-air unit's Warmest reset (13-20 C) on 15 C water left its coil
#: controller chasing a setpoint the water cannot make every summer.
_BOUNDED_MANAGERS = (
    ('to_SetpointManagerWarmest',
     (('minimumSetpointTemperature', 'setMinimumSetpointTemperature'),
      ('maximumSetpointTemperature', 'setMaximumSetpointTemperature'))),
    ('to_SetpointManagerWarmestTemperatureFlow',
     (('minimumSetpointTemperature', 'setMinimumSetpointTemperature'),
      ('maximumSetpointTemperature', 'setMaximumSetpointTemperature'))),
    ('to_SetpointManagerSingleZoneReheat',
     (('minimumSupplyAirTemperature', 'setMinimumSupplyAirTemperature'),
      ('maximumSupplyAirTemperature', 'setMaximumSupplyAirTemperature'))),
    ('to_SetpointManagerFollowOutdoorAirTemperature',
     (('minimumSetpointTemperature', 'setMinimumSetpointTemperature'),
      ('maximumSetpointTemperature', 'setMaximumSetpointTemperature'))),
    ('to_SetpointManagerOutdoorAirReset',
     (('setpointatOutdoorLowTemperature', 'setSetpointatOutdoorLowTemperature'),
      ('setpointatOutdoorHighTemperature', 'setSetpointatOutdoorHighTemperature'))),
)


def _raise_bounded_manager(manager, t_min):
    """Raise every limit of a bounded temperature manager that is below
    `t_min` to it; True when one was raised, None when the type is not one."""
    from btap._compat import opt
    for cast, limits in _BOUNDED_MANAGERS:
        typed = opt(getattr(manager, cast)())
        if typed is None:
            continue
        raised = False
        for getter, setter in limits:
            if getattr(typed, getter)() < t_min:
                if not getattr(typed, setter)(t_min):
                    raise RuntimeError(
                        f'could not raise {getter} of {typed.nameString()!r} to {t_min:g} C')
                raised = True
        return raised
    return None


def _raise_supply_setpoints(model, air_loop, t_min):
    """Raise every temperature setpoint at the loop's supply outlet that can
    fall below `t_min`: a scheduled one on a copy of its schedule, a bounded
    reset in place. The coil's operating target, not only its design one."""
    from btap._compat import opt
    raised = []
    for node in air_loop.supplyOutletNodes():
        for manager in node.setpointManagers():
            if manager.controlVariable() != 'Temperature':
                continue
            bounded = _raise_bounded_manager(manager, t_min)
            if bounded is not None:
                if bounded:
                    raised.append(manager.nameString())
                continue
            scheduled = opt(manager.to_SetpointManagerScheduled())
            if scheduled is None:
                continue
            old = scheduled.schedule()
            values = schedule_values(old)
            # The MINIMUM decides: a setpoint the water cannot reach for part
            # of the year is unreachable for that part.
            if values is None or min(values) >= t_min:
                continue
            scheduled.setSchedule(_clamped_copy(model, old, t_min, f'no colder than {t_min:g} C'))
            if old.directUseCount() == 0:
                old.remove()
            raised.append(scheduled.nameString())
    return raised


def _raise_humidity_ceilings(model, air_loop, coil, w_ceiling):
    """Raise every scheduled MAXIMUM humidity-ratio setpoint at the coil's air
    outlet or the loop's supply outlet to at least `w_ceiling`.

    A `Controller:WaterCoil` controlling TemperatureAndHumidityRatio turns
    to the humidity setpoint whenever the air is wetter than it, and needs
    the entering water colder than that setpoint's dew point. When it is not,
    the controller does not run the coil at full flow: it shuts the water
    off. Measured on the CRAH with a 0.009 kg/kg ceiling (12.5 C dew point)
    on 15 C water: in July the coil was off for 265 hours with 26-27 C air
    entering it, every one of them wetter than the ceiling, and on in every
    hour drier than it. A ceiling at saturation at the entering water itself
    still left 32 unmet hours; at saturation at the design leaving water,
    the bound the temperature setpoint already uses, there were none."""
    from btap._compat import opt
    nodes = list(air_loop.supplyOutletNodes())
    outlet = opt(coil.airOutletModelObject())
    node = opt(outlet.to_Node()) if outlet is not None else None
    if node is not None:
        nodes.append(node)
    raised, seen = [], set()
    for node in nodes:
        for manager in node.setpointManagers():
            scheduled = opt(manager.to_SetpointManagerScheduled())
            if scheduled is None or scheduled.controlVariable() != 'MaximumHumidityRatio':
                continue
            if str(scheduled.handle()) in seen:
                continue
            seen.add(str(scheduled.handle()))
            old = scheduled.schedule()
            values = schedule_values(old)
            if values is None or min(values) >= w_ceiling:
                continue
            copy = _clamped_copy(model, old, w_ceiling, f'no drier than {w_ceiling:.5f} kg/kg')
            # The CRAH authors its ceiling with a Temperature type limit, which
            # the constructor accepts and `setSchedule` refuses.
            if not scheduled.setSchedule(copy):
                copy.resetScheduleTypeLimits()
                if not scheduled.setSchedule(copy):
                    raise RuntimeError(
                        f'could not raise the humidity ceiling of {scheduled.nameString()!r}')
            if old.directUseCount() == 0:
                old.remove()
            raised.append(scheduled.nameString())
    return raised


def bound_to_chilled_water(model, chw_loop, coils):
    """Bound each of `coils` (CoilCoolingWater on `chw_loop`) to the design
    air its water can produce, or raise TemperedWaterRefusal when that air
    cannot cool a served zone. Returns ``[(coil name, what was bounded)]``;
    an empty list when the loop's water can reach the existing design."""
    bounds = design_bounds(model, chw_loop)
    if bounds is None:
        return []
    t_min, w_min, exit_c = bounds
    changed = []
    for coil in coils:
        loop = coil.plantLoop()
        if not loop.is_initialized() or loop.get().handle() != chw_loop.handle():
            continue
        zone = _zone_of(coil)
        if zone is not None:
            if not _zone_design_is_unreachable(zone, t_min, w_min):
                continue
            _refuse_if_it_cannot_cool(zone, t_min, exit_c)
            _bound_zone_sizing(zone, t_min, w_min, exit_c,
                               f"its water coil '{coil.nameString()}'")
            changed.append((coil.nameString(), f'Sizing:Zone {zone.nameString()}'))
            continue
        air_loop = coil.airLoopHVAC()
        if not air_loop.is_initialized():
            continue
        air_loop = air_loop.get()
        w_ceiling = saturation_humidity_ratio(t_min, _site_pressure(model))
        dried = _raise_humidity_ceilings(model, air_loop, coil, w_ceiling)
        if dried:
            warnings.warn(TemperedWaterDesignWarning(
                f"air loop '{air_loop.nameString()}': maximum humidity-ratio "
                f"setpoint(s) {', '.join(dried)} raised to no drier than "
                f"{w_ceiling:.5f} kg/kg (saturation at {t_min:g} C) on a "
                f"{exit_c:g} C chilled-water loop: a drier ceiling shuts the "
                "coil's water off."), stacklevel=2)
            changed.append((coil.nameString(),
                            f'humidity setpoint {", ".join(dried)}'))
        system = air_loop.sizingSystem()
        if (system.centralCoolingDesignSupplyAirHumidityRatio() >= w_min
                and system.centralCoolingDesignSupplyAirTemperature() >= t_min):
            # #450: a reachable DESIGN does not make the operating setpoint
            # reachable. The make-up-air unit designs at 20 C and resets down
            # to 13 C.
            raised = _raise_supply_setpoints(model, air_loop, t_min)
            if raised:
                warnings.warn(TemperedWaterDesignWarning(
                    f"air loop '{air_loop.nameString()}': supply setpoint(s) "
                    f"{', '.join(raised)} raised to no colder than {t_min:g} C "
                    f"on a {exit_c:g} C chilled-water loop: a colder setpoint "
                    "is one the water cannot make."), stacklevel=2)
                changed.append((coil.nameString(), f'setpoint {", ".join(raised)}'))
            continue
        for zone in air_loop.thermalZones():
            _refuse_if_it_cannot_cool(zone, t_min, exit_c)
        old = (system.centralCoolingDesignSupplyAirTemperature(),
               system.centralCoolingDesignSupplyAirHumidityRatio())
        if old[0] < t_min:
            system.setCentralCoolingDesignSupplyAirTemperature(t_min)
        # Never LOWER a humidity the water can already make.
        if old[1] < w_min:
            system.setCentralCoolingDesignSupplyAirHumidityRatio(w_min)
        # The zones' design airflow is what the loop's terminals are sized to
        # deliver; designed at the old supply temperature it would starve them.
        why = f"air loop '{air_loop.nameString()}' (water coil '{coil.nameString()}')"
        for zone in air_loop.thermalZones():
            _bound_zone_sizing(zone, t_min, w_min, exit_c, why)
        raised = _raise_supply_setpoints(model, air_loop, t_min)
        warnings.warn(TemperedWaterDesignWarning(
            f"Sizing:System '{air_loop.nameString()}': central cooling design "
            f"supply air {old[0]:g} C / {old[1]:.5f} kg/kg -> "
            f"{max(old[0], t_min):g} C / {max(old[1], w_min):.5f} kg/kg on a {exit_c:g} C "
            "chilled-water loop"
            + (f"; supply setpoint(s) {', '.join(raised)} raised to no colder "
               f"than {t_min:g} C" if raised else '') + '.'), stacklevel=3)
        changed.append((coil.nameString(),
                        f'Sizing:System {air_loop.nameString()}'
                        + (f'; setpoint {", ".join(raised)}' if raised else '')))
    return changed
