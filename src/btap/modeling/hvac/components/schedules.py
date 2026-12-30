"""Minimal SDK-only schedule helpers."""

from __future__ import annotations

import openstudio


def constant_ruleset(model, name, value):
    """Constant-value ruleset schedule (24h default day).

    :param model: openstudio.model.Model
    :param name: str
    :param value: numeric
    :return: openstudio.model.ScheduleRuleset
    """
    existing = next((s for s in model.getScheduleRulesets() if s.nameString() == name), None)
    if existing is not None:
        return existing

    sch = openstudio.model.ScheduleRuleset(model)
    sch.setName(name)
    sch.defaultDaySchedule().setName(f"{name} Default")
    sch.defaultDaySchedule().addValue(openstudio.Time(0, 24, 0, 0), value)
    return sch


def schedule_handles(model):
    """Handles of every schedule (including day schedules) now in ``model``,
    to pass to :func:`stabilize_type_limits` after a build."""
    return {str(s.handle()) for s in _all_schedules(model)}


def stabilize_type_limits(model, existing):
    """Point each schedule created since ``existing`` (from
    :func:`schedule_handles`) at one stable ScheduleTypeLimits.

    When a schedule without limits is attached, the SDK reuses the first
    compatible ScheduleTypeLimits in the model's handle order. A model that
    already has several identical ones (the shared fixture carries
    'Temperature 1' and 'Temperature 2') therefore gets a different one on
    each build (#382). Among limits with the same unit type, numeric type
    and bounds, the one with the smallest name is used instead. Only the
    reference changes, never the limits, so nothing simulates differently.
    Schedules that were already in the model are left alone.

    :return: number of schedules re-pointed
    """
    groups = {}
    for limits in model.getScheduleTypeLimitss():
        groups.setdefault(_limits_key(limits), []).append(limits)
    canonical = {key: min(found, key=lambda limits: limits.nameString())
                 for key, found in groups.items()}
    changed = 0
    for schedule in _all_schedules(model):
        if str(schedule.handle()) in existing:
            continue
        current = schedule.scheduleTypeLimits()
        if not current.is_initialized():
            continue
        current = current.get()
        chosen = canonical[_limits_key(current)]
        if chosen.handle() == current.handle():
            continue
        # Set the pointer directly: the limits are field-for-field identical,
        # and setScheduleTypeLimits re-checks every user against the type
        # registry, which throws for users it does not know (the district
        # objects' capacity fraction schedule).
        index = schedule.iddObject().getFieldIndex('Schedule Type Limits Name')
        if index.is_initialized() and schedule.setPointer(index.get(), chosen.handle()):
            changed += 1
    return changed


def _all_schedules(model):
    return list(model.getSchedules()) + list(model.getScheduleDays())


def _limits_key(limits):
    def value(optional):
        return optional.get() if optional.is_initialized() else None
    return (limits.unitType(), value(limits.numericType()),
            value(limits.lowerLimitValue()), value(limits.upperLimitValue()))


def always_off(model):
    """Always-off on/off schedule (0 all year).

    :return: openstudio.model.ScheduleRuleset
    """
    return constant_ruleset(model, 'Always Off', 0)


def seasonal_availability(model):
    """Two-pipe fan-coil seasonal availability schedules: heating Jan-Jun + Nov-Dec,
    cooling Jul-Oct (port of NECB create_heating_cooling_on_off_availability_schedule).

    :return: (cooling_availability, heating_availability) ScheduleRuleset pair
    """
    existing_clg = next((s for s in model.getScheduleRulesets()
                         if s.nameString() == 'tpfc_clg_availability'), None)
    existing_htg = next((s for s in model.getScheduleRulesets()
                         if s.nameString() == 'tpfc_htg_availability'), None)
    if existing_clg is not None and existing_htg is not None:
        return existing_clg, existing_htg

    seasons = [
        {'start_month': 1, 'start_day': 1, 'end_month': 6, 'end_day': 30, 'htg': 1, 'clg': 0},
        {'start_month': 7, 'start_day': 1, 'end_month': 10, 'end_day': 31, 'htg': 0, 'clg': 1},
        {'start_month': 11, 'start_day': 1, 'end_month': 12, 'end_day': 31, 'htg': 1, 'clg': 0},
    ]

    def build(name, key):
        sch = openstudio.model.ScheduleRuleset(model)
        sch.setName(name)
        for season in seasons:
            rule = openstudio.model.ScheduleRule(sch)
            rule.setName(f"{name}_sch_rule")
            rule.setStartDate(model.getYearDescription().makeDate(
                season['start_month'], season['start_day']))
            rule.setEndDate(model.getYearDescription().makeDate(
                season['end_month'], season['end_day']))
            for setter in ('setApplySunday', 'setApplyMonday', 'setApplyTuesday',
                           'setApplyWednesday', 'setApplyThursday', 'setApplyFriday',
                           'setApplySaturday'):
                getattr(rule, setter)(True)
            day = rule.daySchedule()
            day.setName(f"{name}_sch_rule_day")
            day.addValue(openstudio.Time(0, 24, 0, 0), season[key])
        return sch

    return build('tpfc_clg_availability', 'clg'), build('tpfc_htg_availability', 'htg')
