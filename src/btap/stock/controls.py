"""The controls section of a recipe: setpoints, economizer, DCV, daylighting.

Covers osruby's `ecm_temp_setback`, `ecm_heating_cooling_setpoints`,
`ecm_economizers` and `ecm_dcv`, and campus's `adjust_thermostat_deadband`,
`unoccupied_temp_setback`, `economizer_control`,
`demand_controlled_ventilation`, `add_daylight_sensors` and
`daylight_and_occupancy_controls`.

For a stock building these are vintage markers as much as controls: a
pre-1980 building generally has no setback, no economizer and no daylight
control, and the recipe has to be able to say so by RECORDING the absence
rather than by staying silent about it. An omitted key and a key that says
"none" are different claims, and only the second is a measurement.
"""

from __future__ import annotations

import math

from btap._compat import opt, sorted_by_name

# 24:00 reads back as hours() == 0 because it rolls into the next day;
# totalHours() gives 24.0. Using hours() here would make a 24:00 step sort
# first and invert every schedule read.
_DAY_END_HOURS = 24.0


def _schedule_steps(schedule):
    """A ruleset's default-day steps as (hour, value), or None.

    Only a `ScheduleRuleset` is read. A `ScheduleCompact`, a
    `ScheduleConstant` or an EMS-driven schedule is reported as unreadable
    rather than approximated: a setpoint profile the writer cannot see is not
    a setpoint profile it may guess.
    """
    ruleset = opt(schedule.to_ScheduleRuleset())
    if ruleset is None:
        return None
    day = ruleset.defaultDaySchedule()
    return [(round(t.totalHours(), 4), round(v, 4))
            for t, v in zip(day.times(), day.values())]


def _occupied_window(steps, occupied):
    """(from_hour, until_hour) of the occupied block, or None.

    Steps are "value UNTIL this hour", so step ``i`` covers
    ``[steps[i-1].hour, steps[i].hour)`` from midnight. The occupied block may
    WRAP midnight — a daytime heating setback leaves the occupied value at
    both ends of the day — and is then recorded with ``from > until``. Two
    separate occupied blocks inside one day have no single window: None.
    """
    spans, start = [], 0.0
    for hour, value in steps:
        if value == occupied:
            if spans and spans[-1][1] == start:
                spans[-1] = (spans[-1][0], hour)
            else:
                spans.append((start, hour))
        start = hour
    if len(spans) == 1:
        return spans[0]
    if (len(spans) == 2 and spans[0][0] == 0.0
            and spans[1][1] == _DAY_END_HOURS):
        return spans[1][0], spans[0][1]
    return None


def _setpoint_profile(steps, which):
    """A setback profile from a step list: the two values and the hours.

    A setback is a step between two values at two hours of the day, so the
    recipe records the OCCUPIED and SETBACK values and the occupied window
    rather than only the raw step list. A profile with one step has no
    setback and says so; one with more than three steps is reported verbatim,
    because collapsing it would be a guess about which value is "the"
    setpoint.

    WHICH value is occupied depends on the setpoint (#226): a heating setback
    LOWERS the setpoint and a cooling setup RAISES it, so occupied is the
    higher heating value and the LOWER cooling one. Calling the maximum
    "occupied" for both mislabelled every cooling setup. Both ends of the
    window are recorded, because a window read as running from midnight
    added seven occupied hours to a 07:00-18:00 profile. The verbatim
    ``steps`` travel too, and are what the reader rebuilds from.
    """
    if not steps:
        return None
    values = [v for _h, v in steps]
    if len(steps) == 1:
        return {'constant_c': values[0], 'has_setback': False}
    verbatim = [[h, v] for h, v in steps]
    if len(steps) > 3:
        return {'steps': verbatim, 'has_setback': True,
                'note': 'more than three steps — reported verbatim rather '
                        'than collapsed to an occupied/setback pair'}
    if which == 'cooling':
        occupied, setback = min(values), max(values)
    else:
        occupied, setback = max(values), min(values)
    window = _occupied_window(steps, occupied)
    return {'occupied_c': occupied, 'setback_c': setback,
            'has_setback': True,
            'occupied_from_hour': window[0] if window else None,
            'occupied_until_hour': window[1] if window else None,
            'steps': verbatim}


def _thermostats(model):
    heating, cooling, unreadable = [], [], []
    without_thermostat = []
    zones = sorted_by_name(model.getThermalZones())
    for zone in zones:
        thermostat = opt(zone.thermostatSetpointDualSetpoint())
        if thermostat is None:
            without_thermostat.append(zone.nameString())
            continue
        for schedule_opt, bucket, label in (
                (thermostat.heatingSetpointTemperatureSchedule(), heating,
                 'heating'),
                (thermostat.coolingSetpointTemperatureSchedule(), cooling,
                 'cooling')):
            schedule = opt(schedule_opt)
            if schedule is None:
                continue
            steps = _schedule_steps(schedule)
            if steps is None:
                unreadable.append(
                    {'zone': zone.nameString(), 'which': label,
                     'schedule': schedule.nameString(),
                     'why': 'not a ScheduleRuleset, so its daily profile is '
                            'not readable without approximating it'})
                continue
            bucket.append((zone.nameString(), schedule.nameString(),
                           tuple(steps)))

    out = {}
    for label, bucket in (('heating', heating), ('cooling', cooling)):
        if not bucket:
            continue
        distinct = sorted({steps for _z, _n, steps in bucket})
        profile = (_setpoint_profile(list(distinct[0]), label)
                   if distinct else None)
        out[f'{label}_setpoint'] = profile
        out[f'{label}_setpoint_from'] = {
            'zones': len(bucket),
            # WHICH zones carry it (#226): the reader applies the setpoint to
            # these, not to every zone, because a thermostat on one zone does
            # not license one on a plenum that floats in the source.
            'zone_names': [z for z, _n, _s in bucket],
            'all_zones': len(bucket) == len(zones),
            'distinct_profiles': len(distinct),
            'schedules': sorted({n for _z, n, _s in bucket})[:5],
        }
        if len(distinct) > 1:
            out[f'{label}_setpoint_from']['spread_warning'] = (
                f'{len(distinct)} distinct {label} profiles across '
                f'{len(bucket)} zones — the first is reported and one profile '
                'cannot stand for the set')
    if heating or cooling or unreadable:
        # Recorded, not omitted: a zone that floats is a measurement.
        out['zones_without_thermostat'] = without_thermostat
    if unreadable:
        out['unreadable'] = unreadable
    return out


def _dominant_control_value(rows, field):
    errors = [f"{row['air_loop']}: {row['design_flow_error']}"
              for row in rows if row.get('design_flow_error')]
    weights = [row['design_supply_air_flow_m3_s'] for row in rows]
    if errors:
        return {'value': None,
                'weighting': 'UNRESOLVED — ' + '; '.join(errors),
                'source_air_loop': None}

    values = [row[field] for row in rows]
    if any(weight is None for weight in weights):
        totals = {value: values.count(value) for value in set(values)}
        weighting = (
            f'UNWEIGHTED — {sum(weight is None for weight in weights)} of '
            f'{len(rows)} air loops carry no design_supply_air_flow_m3_s; '
            'majority count used.')
    else:
        scale = max(weights)
        totals = {value: math.fsum(weight / scale
                                   for label, weight in zip(values, weights)
                                   if label == value)
                  for value in set(values)}
        weighting = 'dominant value weighted by design_supply_air_flow_m3_s'

    largest = max(totals.values())
    winners = [value for value, total in totals.items()
               if math.isclose(total, largest, rel_tol=1e-12, abs_tol=1e-12)]
    if len(winners) != 1:
        return {'value': None,
                'weighting': f'{weighting} — tie; no dominant value',
                'source_air_loop': None}

    value = winners[0]
    matching = [row for row in rows if row[field] == value]
    source = min(
        matching,
        key=lambda row: (
            -(row['design_supply_air_flow_m3_s'] or 0.0),
            row['air_loop']))
    return {'value': value, 'weighting': weighting,
            'source_air_loop': source['air_loop']}


def _economizers(model):
    """Economizer control per air loop, with absence recorded as a value."""
    from btap.modeling.hvac.ventilation import economizer_controller

    rows = []
    for air_loop in sorted_by_name(model.getAirLoopHVACs()):
        controller = economizer_controller(air_loop)
        if controller is None:
            continue
        try:
            flow = opt(air_loop.designSupplyAirFlowRate())
            design_flow = None if flow is None else float(flow)
            flow_error = None
            if design_flow is not None and (
                    not math.isfinite(design_flow) or design_flow <= 0):
                design_flow = None
                flow_error = 'design supply airflow must be finite and positive'
        except (AttributeError, RuntimeError, TypeError, ValueError,
                OverflowError):
            design_flow = None
            flow_error = 'design supply airflow is unreadable'
        rows.append({
            'air_loop': air_loop.nameString(),
            'design_supply_air_flow_m3_s': design_flow,
            'design_flow_error': flow_error,
            'economizer_control_type': controller.getEconomizerControlType(),
            'economizer_control_action_type':
                controller.getEconomizerControlActionType(),
            'economizer_maximum_limit_dry_bulb_temperature':
                opt(controller.getEconomizerMaximumLimitDryBulbTemperature()),
            'economizer_minimum_limit_dry_bulb_temperature':
                opt(controller.getEconomizerMinimumLimitDryBulbTemperature()),
            'economizer_maximum_limit_enthalpy':
                opt(controller.getEconomizerMaximumLimitEnthalpy()),
            'economizer_maximum_limit_dewpoint_temperature':
                opt(controller.getEconomizerMaximumLimitDewpointTemperature()),
            'dcv_enabled':
                controller.controllerMechanicalVentilation()
                .demandControlledVentilation(),
        })
    if not rows:
        return None
    types = sorted({r['economizer_control_type'] for r in rows})
    policy = {
        'economizer_control_type': _dominant_control_value(
            rows, 'economizer_control_type'),
        'dcv_enabled': _dominant_control_value(rows, 'dcv_enabled'),
    }
    return {
        'by_air_loop': rows,
        'from': {
            'air_loops_with_outdoor_air': len(rows),
            'distinct_control_types': types,
            # 'NoEconomizer' is the IDD default, so this is the distinction
            # between "none of these loops has one" and "we did not look".
            'any_economizer': any(t != 'NoEconomizer' for t in types),
            'any_dcv': any(r['dcv_enabled'] for r in rows),
            'policy': policy,
        },
    }


def _daylighting(model):
    controls = sorted_by_name(model.getDaylightingControls())
    if not controls:
        # Recorded, not omitted: "this building has no daylighting control"
        # is a vintage fact and a different claim from silence.
        return {'controls': [], 'from': {'count': 0,
                                         'note': 'no daylighting control in '
                                                 'this model'}}
    rows = []
    for control in controls:
        space = opt(control.space())
        rows.append({
            'name': control.nameString(),
            'space': space.nameString() if space is not None else None,
            # A plain `double`, per the header — NOT an optional. The four
            # economizer limits above ARE `boost::optional<double>`, so the
            # two cases sit a few lines apart and only the header tells them
            # apart. D-79's guard is for optionals; over-applying it raises.
            'illuminance_setpoint_lux': control.illuminanceSetpoint(),
            'control_type': control.lightingControlType(),
            'position': [round(control.positionXCoordinate(), 3),
                         round(control.positionYCoordinate(), 3),
                         round(control.positionZCoordinate(), 3)],
        })
    return {'controls': rows, 'from': {'count': len(rows)}}


def controls_section(model, audit=None):
    """The recipe's controls section.

    :returns: ``{'thermostats': {...}, 'economizers': {...}|None,
                 'daylighting': {...}}``
    """
    section = {
        'thermostats': _thermostats(model),
        'economizers': _economizers(model),
        'daylighting': _daylighting(model),
    }
    if audit is not None:
        economizers = section['economizers'] or {}
        audit.info('recipe', 'controls read',
                   inputs={
                       'air_loops_with_outdoor_air':
                           economizers.get('from', {})
                           .get('air_loops_with_outdoor_air', 0),
                       'any_economizer':
                           economizers.get('from', {}).get('any_economizer'),
                       'daylighting_controls':
                           section['daylighting']['from']['count'],
                   })
    return section
