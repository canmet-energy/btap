"""Interior lighting — port of legacy apply_standard_lights (NECB2011 base) with
the NECB2020-lineage overrides: set_lighting_per_area WITHOUT the 2011 0.9
occupancy-sensor derate (2015+ models sensing via the lighting SCHEDULE), the
NECB2015 apply_lighting_schedule sensor-synthesis, and the NECB2017 LED
atrium equations.

LEGACY DEFECTS fixed here (both in the never-exercised atrium/LED path —
no archetype has an atrium): set_lighting_per_area_led_lighting references
an undefined `space_height` (NameError), and
get_max_space_height_for_space_type calls `select(&:surfaceType == 'Wall')`
which is `select(&false)` (TypeError). The gem computes the height correctly
and uses it.

Ruby ``ApplyLights`` — the private_class_method tail of the Ruby module is the
leading-underscore naming here (``_is_plenum`` etc.); ``apply_lights`` and
``unmatched_space_types`` are the API.
"""

from __future__ import annotations

import re
from datetime import datetime

import openstudio

from btap._compat import opt, ruby_round, sorted_by_name
from btap.audit import AuditLog, emit_coverage
from btap.codes import resolve
from btap.codes.necb import lighting as _lighting
from btap.modeling import loads as Loads

_WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday']
_TOKEN_DAYS = {'Mon': 'Monday', 'Tue': 'Tuesday', 'Wed': 'Wednesday',
               'Thu': 'Thursday', 'Fri': 'Friday', 'Sat': 'Saturday',
               'Sun': 'Sunday'}


def _f(value):
    """Ruby ``.to_f``: nil -> 0.0, numeric/string -> Float (a string that does
    not start with a number reads 0.0, as Ruby's does)."""
    if value is None:
        return 0.0
    if isinstance(value, str):
        match = re.match(r'\s*[-+]?(\d+(\.\d*)?([eE][-+]?\d+)?|\.\d+)', value)
        return float(match.group(0)) if match else 0.0
    return float(value)


def _inspect(value):
    """Ruby ``String#inspect`` / ``nil.inspect`` for the audit message."""
    return 'nil' if value is None else f'"{value}"'


def apply_lights(model, code='necb2020', lights_type='NECB_Default',
                 lights_scale=1.0, audit=None):
    """Apply NECB interior lighting to every tagged space type.

    :param lights_type: 'NECB_Default' or 'LED'
    """
    return _apply_lights(model, resolve(code), lights_type=lights_type,
                         lights_scale=lights_scale, audit=audit)


def _apply_lights(model, ruleset, lights_type='NECB_Default', lights_scale=1.0,
                  audit=None, use_proposed_schedules=False):
    """The Part 4 interior-lighting pass against ONE resolved edition (Stage 6)."""
    audit = audit if audit is not None else AuditLog()
    if lights_type is None or lights_type == 'none':
        lights_type = 'NECB_Default'
    if lights_scale is None or lights_scale == 'none' or lights_scale == 'NECB_Default':
        lights_scale = 1.0
    if isinstance(lights_scale, str):
        lights_scale = _f(lights_scale.strip())
    applied = 0
    eligible = 0

    for space_type in sorted_by_name(model.getSpaceTypes()):
        if not _is_plenum(space_type):
            eligible += 1
        if _apply_to_space_type(model, space_type, ruleset, lights_type,
                                lights_scale, audit, use_proposed_schedules):
            applied += 1
    # applied vs eligible: a numerator alone hid a total no-op — 3-of-10 and
    # 10-of-10 were indistinguishable in the log (how the reference-LPD
    # defect survived). Unmatched CONSEQUENTIAL types (ones with floor-area
    # spaces) are warned individually in _apply_to_space_type.
    audit.decision('lighting', f"interior lighting applied ({lights_type}, scale {lights_scale})",
                   inputs={'space_types_applied': applied, 'space_types_eligible': eligible,
                           'code': ruleset.id, 'edition': ruleset.edition},
                   article='4.2.1.4.; 4.2.1.5.; 4.2.1.6.')
    _emit_article_coverage(ruleset, audit)
    return audit


def _is_plenum(space_type):
    standards = space_type.standardsSpaceType()
    return ('plenum' in space_type.nameString().lower()
            or (standards.is_initialized() and 'plenum' in standards.get().lower()))


def _is_consequential(space_type):
    """A space type only matters to lighting power if a floor-area space uses
    it — the shared fixture carries six orphan space types nothing uses."""
    return any(s.partofTotalFloorArea() for s in space_type.spaces())


def unmatched_space_types(model, code):
    """Space types (with their standards tags) that a Part 4 LPD could NOT be
    established for, restricted to ones that matter. The reference
    transform hard-fails on these: reference LPD == proposed LPD means the
    8.4.5.5.(1) allowance is silently waived."""
    return _unmatched_space_types(model, resolve(code))


def _unmatched_space_types(model, ruleset):
    from btap.codes.necb.loads import space_types as SpaceTypes
    from btap.codes.necb.loads.legacy_translation import (
        undefined_is_unconditioned_unlit,
    )

    result = []
    for space_type in sorted_by_name(model.getSpaceTypes()):
        if _is_plenum(space_type) or not _is_consequential(space_type):
            continue

        building = space_type.standardsBuildingType()
        building_type = building.get() if building.is_initialized() else None
        standards = space_type.standardsSpaceType()
        standards_type = standards.get() if standards.is_initialized() else None
        record = SpaceTypes.find(building_type=building_type, space_type=standards_type,
                                 edition=ruleset.edition)
        if (record is not None
                and (not SpaceTypes.is_undefined(record)
                     or undefined_is_unconditioned_unlit(space_type))):
            continue

        result.append({'name': space_type.nameString(), 'building_type': building_type,
                       'space_type': standards_type})
    return result


def _apply_to_space_type(model, space_type, ruleset, lights_type, lights_scale,
                         audit, use_proposed_schedules=False):
    from btap.codes.necb.loads import space_types as SpaceTypes
    from btap.codes.necb.loads.legacy_translation import (
        undefined_is_unconditioned_unlit,
    )

    name = space_type.nameString()
    if _is_plenum(space_type):
        return False

    building = space_type.standardsBuildingType()
    building_type = building.get() if building.is_initialized() else None
    standards = space_type.standardsSpaceType()
    standards_type = standards.get() if standards.is_initialized() else None
    record = SpaceTypes.find(building_type=building_type, space_type=standards_type,
                             edition=ruleset.edition)
    if record is None or SpaceTypes.is_undefined(record):
        if _is_consequential(space_type):
            if (record is not None and SpaceTypes.is_undefined(record)
                    and undefined_is_unconditioned_unlit(space_type)):
                audit.info(
                    'lighting',
                    f"undefined unconditioned space type '{name}' has no "
                    'Lights; no lighting power is present to transform')
            else:
                audit.warn('lighting',
                           f"space type '{name}' [{_inspect(building_type)}, "
                           f"{_inspect(standards_type)}] has no NECB "
                           f"{ruleset.edition} record — interior lighting power NOT applied; any existing Lights are left "
                           'untouched, so a reference built from this model would keep the proposed LPD verbatim',
                           article='4.2.1.6.')
        return False

    lpd = _f(record['lighting_per_area'])
    per_person = _f(record['lighting_per_person'])
    if lpd == 0.0 and per_person == 0.0:
        # No real catalog row hits this ('- undefined -' is caught above);
        # defensive only, but never silent if the data ever grows one.
        if _is_consequential(space_type):
            audit.warn('lighting',
                       f"space type '{name}' catalog record carries zero LPD — no Lights applied",
                       article='4.2.1.6.')
        return False

    applied_lpd_w_ft2 = None
    fractions = record
    control_factor = 1.0
    if use_proposed_schedules:
        threshold = _f(ruleset.rules("lighting")[
            "sensor_schedule_lpd_threshold_w_per_ft2"])
        if lpd > threshold:
            occupancy_factor = (1.0 - _f(record["rel_absence_occ"])
                                * _f(record["occ_sense"]))
            personal_factor = 1.0 - _f(record["personal_control"])
            control_factor = occupancy_factor * personal_factor

    if lpd != 0.0:
        if lights_type == 'LED':
            led = _lighting.led_record(building_type=building_type, space_type=standards_type,
                                       edition=ruleset.edition)
            if led is None:
                raise ValueError(
                    f"no LED lighting data for ['{building_type}', '{standards_type}']")

            applied_lpd_w_ft2 = (_led_lpd_w_ft2(
                space_type, standards_type, led, ruleset, audit)
                * lights_scale * control_factor)
            fractions = led
        else:
            applied_lpd_w_ft2 = lpd * lights_scale * control_factor

    # Down to the primitive (phase 0 of the stock plan). The NECB part — the
    # catalogue record, the LED branch, `_led_lpd_w_ft2`, the scale factor and
    # the ft^2 -> m^2 conversion — stays here; the primitive only writes.
    #
    # `instances=` carries the name partition this applier depends on: a space
    # type's lights are split into the main set and a separate "Additional"
    # one, and the primitive must not collapse them together.
    # `definition_name=` carries the LED suffix, which is on the DEFINITION
    # and not on the instance.
    # audit=None because this site emits the 'lights set' entry below, and the
    # primitive's duplicate-removal note would move every frozen baseline.
    existing_lights = {str(light.handle()) for light in space_type.lights()}
    suffix = ' - LED lighting' if lights_type == 'LED' else ''
    Loads.set_lighting(
        space_type,
        watts_per_area_si=(None if applied_lpd_w_ft2 is None else
                           openstudio.convert(applied_lpd_w_ft2, 'W/ft^2', 'W/m^2').get()),
        watts_per_person=(per_person * control_factor
                          if per_person != 0.0 else None),
        return_air_fraction=_f(fractions['lighting_fraction_to_return_air']) or None,
        radiant=_f(fractions['lighting_fraction_radiant']) or None,
        visible=_f(fractions['lighting_fraction_visible']) or None,
        definition_name=f"{space_type.nameString()} Lights Definition{suffix}",
        instances=[light for light in sorted_by_name(space_type.lights())
                   if 'Additional' not in light.nameString()])

    _add_additional_lights(space_type, record, multiplier=control_factor)
    if use_proposed_schedules:
        _set_reference_schedules(
            model, space_type, record, ruleset,
            [light for light in space_type.lights()
             if str(light.handle()) not in existing_lights], audit)
    else:
        _wire_lighting_schedule(model, space_type, record, ruleset, audit)

    audit.info('lighting', 'lights set', target=name,
               inputs={'lpd_w_per_ft2': (None if applied_lpd_w_ft2 is None
                                         else ruby_round(applied_lpd_w_ft2, 4)),
                       'type': lights_type,
                       **({'reference_control_factor': ruby_round(control_factor, 4)}
                          if use_proposed_schedules else {})},
               article='4.2.1.6.' if building_type == 'Space Function' else '4.2.1.5.')
    return True


def _set_reference_schedules(model, space_type, record, ruleset, new_lights,
                             audit):
    """Keep the model's effective schedule on new reference lights.

    A SpaceType with no proposed Lights has no light instance whose schedule
    can be cloned. Resolve its inherited default schedule explicitly so
    EnergyPlus receives a schedule name; only fall back to the catalog
    lighting schedule when the model supplies no effective schedule.
    """
    from btap.codes.necb.loads import schedules as Schedules

    for light in new_lights:
        if not light.isScheduleDefaulted():
            continue
        schedule = opt(light.schedule())
        if schedule is None:
            schedule_name = record["lighting_schedule"]
            if not schedule_name:
                raise ValueError(
                    f"no proposed or catalog lighting schedule for "
                    f"{space_type.nameString()!r}")
            schedule = Schedules._add(
                model, schedule_name, ruleset, audit=audit)
            audit.warn(
                "lighting_reference",
                "no effective proposed lighting schedule exists for new "
                "reference Lights; using the catalog lighting schedule",
                target=space_type.nameString(),
                inputs={"schedule": schedule_name},
                article=(f"8.4.3.2.(1); "
                         f"{ruleset.article('reference_subsection')}.2.(1)"))
        if not light.setSchedule(schedule):
            raise ValueError(
                f"could not set the reference lighting schedule for "
                f"{light.nameString()!r}")


def _led_lpd_w_ft2(space_type, standards_type, led, ruleset, audit):
    """LED LPD with the atrium height rule (W/ft2 in, W/ft2 out; equations are SI
    W/m2 = intercept + slope x height, converted x0.092903 as legacy does)."""
    lpd = _f(led['lighting_per_area'])
    if 'Atrium' not in ('' if standards_type is None else str(standards_type)):
        return lpd

    height = _max_space_height(space_type)
    equations = ruleset.rules("lighting")['atrium_led']
    equation = equations['below_12m'] if height < 12.0 else equations['at_or_above_12m']
    atrium_lpd = (equation['intercept'] + equation['slope'] * height) * 0.092903
    audit.info('lighting', 'LED atrium LPD from height equation (legacy defect fixed: undefined space_height)',
               target=space_type.nameString(),
               inputs={'height_m': ruby_round(height, 2), 'intercept': equation['intercept'],
                       'slope': equation['slope']},
               value=f"{ruby_round(atrium_lpd, 4)} W/ft2", article='4.2.1.6. (atrium)')
    return atrium_lpd


def _max_space_height(space_type):
    """Max wall-vertex height over the space type's spaces (correct version of the
    legacy method whose select(&:surfaceType == 'Wall') is select(&false))."""
    height = 0.0
    for space in sorted_by_name(space_type.spaces()):
        for wall in space.surfaces():
            if wall.surfaceType() != 'Wall':
                continue
            top = max((v.z() for v in wall.vertices()), default=None)
            if top is not None and top > height:
                height = top
    return height


def _add_additional_lights(space_type, record, multiplier=1.0):
    additional = _f(record['additional_lighting_per_area'])
    if additional == 0.0:
        return
    if any('Additional' in light.nameString() for light in space_type.lights()):
        return

    # The other half of the name partition: this set is what the main path
    # excludes, so the primitive is pointed at exactly the "Additional"
    # instances and cannot disturb the main one.
    Loads.set_lighting(
        space_type,
        watts_per_area_si=openstudio.convert(
            additional * multiplier, 'W/ft^2', 'W/m^2').get(),
        return_air_fraction=_f(record['lighting_fraction_to_return_air']) or None,
        radiant=_f(record['lighting_fraction_radiant']) or None,
        visible=_f(record['lighting_fraction_visible']) or None,
        name=f"{space_type.nameString()} Additional Lights",
        instances=[light for light in sorted_by_name(space_type.lights())
                   if 'Additional' in light.nameString()])


def _wire_lighting_schedule(model, space_type, record, edition_rules, audit):
    """``edition_rules`` is this edition's :class:`btap.codes.Ruleset` — not
    spelled ``ruleset``, because the OpenStudio ScheduleRuleset this
    synthesizes is; nor ``code``, which is the public API's code id.

    NECB2015-lineage apply_lighting_schedule: plain schedule at/below the 8.6
    W/m2 threshold; above it, synthesize the occupancy-sensor ruleset —
    hour-by-hour, when occupancy < rel_absence_occ the lighting value is
    multiplied by (1 - rel_absence_occ x occ_sense - personal_control)."""
    from btap.codes.necb import loads
    from btap.codes.necb.loads import schedules as Schedules

    default_set = space_type.defaultScheduleSet()
    schedule_set = default_set.get() if default_set.is_initialized() else None
    if schedule_set is None:
        schedule_set = openstudio.model.DefaultScheduleSet(model)
        schedule_set.setName(f"{space_type.nameString()} Schedule Set")
        space_type.setDefaultScheduleSet(schedule_set)

    lpd = _f(record['lighting_per_area'])
    threshold = _f(edition_rules.rules("lighting")["sensor_schedule_lpd_threshold_w_per_ft2"])
    lighting_name = record['lighting_schedule']
    if lighting_name is None:
        return

    if lpd <= threshold:
        schedule_set.setLightingSchedule(
            Schedules._add(model, lighting_name, edition_rules, audit=audit))
        return

    occupancy_name = '' if record['occupancy_schedule'] is None else str(record['occupancy_schedule'])
    rel_absence = _f(record['rel_absence_occ'])
    personal = _f(record['personal_control'])
    occ_sense = _f(record['occ_sense'])
    schedules = loads.table(edition_rules.edition, 'schedules')
    occupancy_rows = [r for r in schedules if r['name'] == occupancy_name]
    lighting_rows = [r for r in schedules if r['name'] == lighting_name]
    if not occupancy_rows or not lighting_rows:
        audit.warn('lighting',
                   f"sensor-schedule synthesis needs both '{occupancy_name}' and '{lighting_name}' — "
                   'falling back to the plain lighting schedule', target=space_type.nameString())
        schedule_set.setLightingSchedule(
            Schedules._add(model, lighting_name, edition_rules, audit=audit))
        return

    ruleset_name = (f"{occupancy_name}-{lighting_name}-{_num(rel_absence)}-{_num(personal)}-"
                    f"{_num(occ_sense)}-Light Ruleset")
    existing = next((s for s in sorted_by_name(model.getSchedules())
                     if s.nameString() == ruleset_name), None)
    if existing is not None:
        schedule_set.setLightingSchedule(existing)
        return

    synthesized = _synthesize_sensor_ruleset(model, ruleset_name, occupancy_rows,
                                             lighting_rows, rel_absence, personal,
                                             occ_sense)
    schedule_set.setLightingSchedule(synthesized)
    audit.info('lighting', 'occupancy-sensor lighting schedule synthesized (LPD > 8.6 W/m2)',
               target=space_type.nameString(),
               inputs={'rel_absence_occ': rel_absence, 'personal_control': personal,
                       'occ_sense': occ_sense,
                       'occ_control_factor': ruby_round(1 - (rel_absence * occ_sense) - personal, 4)},
               # 4.2.2.1.(16)-(23), NOT 4.2.2.2. — this is the general occupancy-sensor
               # rule. 4.2.2.2. is Lighting Controls in STORAGE GARAGES and has its own
               # module; misciting it here made the storage-garage manifest entry report
               # citations it never earned.
               article='4.2.2.1.(16)-(23); 4.3.2.10. (8.4.4.5.(3) via schedule modulation)')


def _num(value):
    """Ruby's ``"#{float}"`` inside the ruleset NAME: the schedule name is
    matched against existing schedules, so its float rendering is
    load-bearing (0.5 stays '0.5', 0.0 stays '0.0')."""
    from btap._compat import ruby_float_str
    return ruby_float_str(float(value))


def _synthesize_sensor_ruleset(model, name, occupancy_rows, lighting_rows,
                               rel_absence, personal, occ_sense):
    ruleset = openstudio.model.ScheduleRuleset(model)
    ruleset.setName(name)
    occ_control = 1 - (rel_absence * occ_sense) - personal

    for occupancy_row in occupancy_rows:
        day_types = '' if occupancy_row['day_types'] is None else str(occupancy_row['day_types'])
        lighting_row = next((r for r in lighting_rows
                             if r['day_types'] == occupancy_row['day_types']), None)
        if lighting_row is None:
            continue

        values = []
        for hour, occ_value in enumerate(occupancy_row['values']):
            light_value = _f(lighting_row['values'][hour])
            values.append(light_value * occ_control if _f(occ_value) < rel_absence else light_value)

        if 'Default' in day_types:
            day = ruleset.defaultDaySchedule()
            day.setName(f"{name.replace(' Ruleset', '', 1)} Default")
            _add_values(day, values)
        if any(token in day_types for token in _day_tokens()):
            rule = openstudio.model.ScheduleRule(ruleset)
            day = rule.daySchedule()
            day.setName(f"{name.replace(' Ruleset', '', 1)}-{day_types}-Light Day")
            _add_values(day, values)
            start_date = _parse_date(occupancy_row['start_date'])
            end_date = _parse_date(occupancy_row['end_date'])
            rule.setStartDate(openstudio.Date(openstudio.MonthOfYear(start_date.month),
                                              start_date.day))
            rule.setEndDate(openstudio.Date(openstudio.MonthOfYear(end_date.month),
                                            end_date.day))
            if 'Wknd' in day_types:
                rule.setApplySaturday(True)
                rule.setApplySunday(True)
            if 'Wkdy' in day_types:
                for d in _WEEKDAYS:
                    getattr(rule, f"setApply{d}")(True)
            for token, method in _TOKEN_DAYS.items():
                if token in day_types:
                    getattr(rule, f"setApply{method}")(True)
        if 'WntrDsn' in day_types:
            day = openstudio.model.ScheduleDay(model)
            ruleset.setWinterDesignDaySchedule(day)
            _add_values(ruleset.winterDesignDaySchedule(), values)
        if 'SmrDsn' in day_types:
            day = openstudio.model.ScheduleDay(model)
            ruleset.setSummerDesignDaySchedule(day)
            _add_values(ruleset.summerDesignDaySchedule(), values)
    return ruleset


def _day_tokens():
    from btap.codes.necb.loads import schedules as Schedules
    return Schedules.DAY_TOKENS


def _add_values(day_schedule, values):
    for i in range(24):
        # Ruby indexes past the end for the last hour: values[24] is nil, so
        # the 24:00 value is ALWAYS added.
        nxt = values[i + 1] if i + 1 < len(values) else None
        if values[i] == nxt:
            continue
        day_schedule.addValue(openstudio.Time(0, i + 1, 0, 0), _f(values[i]))


def _set_fraction(definition, setter, value):
    v = _f(value)
    if v != 0.0:
        getattr(definition, setter)(v)


def _emit_article_coverage(ruleset, audit):
    # The emitted prose speaks only in this edition's numbering (D-88). The
    # implementation history it used to carry: the lighting-schedule synthesis
    # and the 8.4.x.5.(3) sensor-schedule reading are the NECB 2015 method,
    # inherited unchanged by 2020 and 2025; the area-threshold occupancy-sensor
    # space-type cloning it does NOT model was NECB 2011 machinery that became a
    # no-op from 2015 on. See _wire_lighting_schedule above.
    emit_coverage(ruleset.rules("lighting")['article_coverage'], audit)


def _parse_date(text):
    """Ruby's ``Date.parse`` over the vendored ISO-8601 stamps — only month and
    day are read."""
    return datetime.fromisoformat(str(text))
