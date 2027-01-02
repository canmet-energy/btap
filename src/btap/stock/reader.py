"""Build a model from a recipe — the recipe READER (#198).

The other half of #196. The writer derives a recipe from a model; this applies
one to geometry.

**Geometry is an input, not part of the recipe.** osruby's architecture is the
precedent — `resources/*.osm` geometry per building type, one assumptions row
per variant — and it is the whole reason the writer aggregates to one value
per assembly class: a recipe that carried every surface could only ever be
re-applied to the model it came from.

Five rules, each the inverse of a writer rule:

**An absent field is left alone, never defaulted.** The writer omits what it
could not read; the reader must not invent it. Every application is reported
as applied or skipped, so a caller can see which half of the recipe reached
the model.

**A lossy aggregate stays lossy.** A field carrying a `spread_warning` is
applied as its single value AND the warning is re-emitted: averaging 76 walls
into one number does not become safe because the number is now being written.

**An ambiguous system cannot be built.** Schema-3 recipes fingerprint each
unresolved zone. The reader builds only a unique, fully determined match;
ambiguity, missing facts, and alternative compositions are explicitly
refused rather than guessed from `family_guess`.

**A RESOLVED system is always built** (#237). A `resolved: true` group names
the catalogue system the writer identified — not a guess. A resolved group
(the best case, and what every model built with btap's own builder produces)
must never be dropped.

**Scaling factors are not accepted.** The writer declares them unrecoverable,
so a recipe cannot ask for one; only the absolute form is applied.

**An untagged space type is applied and re-warned**, because a model built
from one fails NECB's space-type preflight gate — and the caller should learn
that here rather than from a refused compliance run.
"""

from __future__ import annotations

import json
import math

from btap._compat import sorted_by_name
from btap.modeling import loads as Loads
from btap.modeling import shw as Shw
from btap.modeling.envelope import constructions
from btap.modeling.hvac import efficiency as Efficiency
from btap.modeling.hvac import thermostats as Thermostats
from btap.modeling.hvac import ventilation as Ventilation
from btap.stock.equipment import RATED
from btap.stock.loads import INFILTRATION_COEFFICIENTS
from btap.stock.writer import SCHEMA


class RecipeError(ValueError):
    """A recipe that cannot be applied, with the reason."""


def _value(field):
    """The number out of an aggregate, or None when the field is absent.

    The writer wraps every aggregate as ``{'value': …, 'from': {…}}`` so the
    provenance travels with it. A bare number is accepted too, so a
    hand-authored recipe does not have to carry fake provenance.
    """
    if field is None:
        return None
    if isinstance(field, dict):
        return field.get('value')
    return float(field)


def _warn_if_lossy(field, label, audit, step='recipe'):
    if not isinstance(field, dict) or audit is None:
        return
    warning = field.get('from', {}).get('spread_warning')
    if warning:
        audit.warn(step,
                   f'{label} is applied from an aggregate that the recipe '
                   f'itself flags as lossy: {warning}',
                   inputs={'applied': field.get('value'),
                           'min': field.get('from', {}).get('min')
                           or field.get('from', {}).get('u_min'),
                           'max': field.get('from', {}).get('max')
                           or field.get('from', {}).get('u_max')})


def _warn_if_unweighted(field, label, audit, target):
    if not isinstance(field, dict) or audit is None:
        return
    weighting = field.get('from', {}).get('weighting', '')
    if weighting.startswith('UNWEIGHTED'):
        audit.warn('recipe', f'{label}: {weighting}', target=target)


def _apply_dx_cop(field, label, coils, setter, applied, skipped, audit):
    if field is None:
        return
    try:
        raw = _value(field)
        value = float(raw)
        if (isinstance(raw, bool) or not math.isfinite(value)
                or value <= 0):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        message = f'{label}: must be numeric, finite and positive'
        skipped.append(message)
        if audit is not None:
            audit.warn('recipe', message, target='equipment.cooling')
        return

    _warn_if_lossy(field, label, audit)
    if isinstance(field, dict) and audit is not None:
        weighting = (field.get('from') or {}).get('weighting', '')
        if weighting.startswith('UNWEIGHTED'):
            audit.warn('recipe', weighting, target='equipment.cooling')
    if not coils:
        skipped.append(f'{label}: no target coils')
        return
    count = 0
    for coil in sorted_by_name(coils):
        if getattr(coil, setter)(value):
            count += 1
        else:
            skipped.append(f'{label}: {coil.nameString()} refused it')
    if count:
        applied.append(f'{label} {value} on {count} coil(s)')


def _rated_value(field, label, skipped, audit, target):
    """A recipe rating as a finite positive float, or None (listed)."""
    try:
        raw = _value(field)
        value = float(raw)
        if isinstance(raw, bool) or not math.isfinite(value) or value <= 0:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        message = f'{label}: must be numeric, finite and positive'
        skipped.append(message)
        if audit is not None:
            audit.warn('recipe', message, target=target)
        return None
    _warn_if_lossy(field, label, audit)
    _warn_if_unweighted(field, label, audit, target)
    return value


def _stage_mean(stages, value_name, capacity_name):
    """A staged coil's own summary: the capacity-weighted harmonic mean of its
    stages, or their arithmetic mean when any stage has no capacity -- the
    rule the writer uses, so a round trip reproduces the recorded value."""
    values = [float(getattr(stage, value_name)()) for stage in stages]
    capacities = [_value_or_none(getattr(stage, capacity_name)())
                  for stage in stages]
    if any(c is None or c <= 0 for c in capacities):
        return math.fsum(values) / len(values)
    return math.fsum(capacities) / math.fsum(
        c / v for c, v in zip(capacities, values))


def _value_or_none(raw):
    from btap._compat import opt

    value = opt(raw) if hasattr(raw, 'is_initialized') else raw
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _apply_rated(model, equipment, applied, skipped, audit):
    """The `RATED` ratings (#183): heating, staged coils and heat pumps.

    A single-value class takes the recipe's value. A staged coil's stages are
    scaled by ONE factor, the recipe value over the coil's own summary, so the
    target keeps its stage profile; if any scaled stage would pass the rating's
    maximum (a burner efficiency above 1) or its setter refuses it, every stage
    is restored and the coil listed.
    """
    reported = set()
    for (key, field, getter, stages, value_name, capacity_name, _name,
         label, setter, maximum) in RATED:
        section = equipment.get(key, {})
        target = f'equipment.{key}'
        if key != 'cooling' and key not in reported:
            reported.add(key)
            for record in section.get('not_mapped', []):
                message = f"{record['field']} omitted: {record['why']}"
                skipped.append(message)
                if audit is not None:
                    audit.warn('recipe', message, target=target)
        if section.get(field) is None:
            continue
        value = _rated_value(section[field], label, skipped, audit, target)
        if value is None:
            continue
        if maximum is not None and value > maximum:
            skipped.append(f'{label}: {value} is above {maximum}')
            continue
        objects = sorted_by_name(getattr(model, getter)())
        if not objects:
            skipped.append(f'{label}: no target equipment')
            continue
        count = 0
        for obj in objects:
            if stages is None:
                if getattr(obj, setter)(value):
                    count += 1
                else:
                    skipped.append(f'{label}: {obj.nameString()} refused {value}')
                continue
            parts = list(getattr(obj, stages)())
            if not parts:
                skipped.append(f'{label}: {obj.nameString()} has no {stages}')
                continue
            before = [float(getattr(part, value_name)()) for part in parts]
            factor = value / _stage_mean(parts, value_name, capacity_name)
            scaled = [old * factor for old in before]
            if ((maximum is None or max(scaled) <= maximum)
                    and all(getattr(part, setter)(new)
                            for part, new in zip(parts, scaled))):
                count += 1
                continue
            for part, old in zip(parts, before):
                getattr(part, setter)(old)
            skipped.append(
                f'{label}: {obj.nameString()} refused its {stages} scaled by '
                f'{round(factor, 4)}; left as it was')
        if count:
            applied.append(f'{label} {value} on {count} object(s)')


def _apply_space_type_loads(space_type, entry, applied, skipped, audit):
    lighting = entry.get('lighting', {})
    lpd = _value(lighting.get('lighting_power_density_w_m2'))
    if lpd is not None:
        _warn_if_lossy(lighting['lighting_power_density_w_m2'],
                       f'{space_type.nameString()} lighting power density',
                       audit)
        Loads.set_lighting(
            space_type, watts_per_area_si=lpd,
            radiant=_value(lighting.get('lighting_fraction_radiant')),
            visible=_value(lighting.get('lighting_fraction_visible')),
            return_air_fraction=_value(
                lighting.get('lighting_return_air_fraction')),
            audit=audit)
        applied.append(f'{space_type.nameString()}: lighting')
    elif lighting:
        skipped.append(f'{space_type.nameString()}: lighting — no '
                       'Watts/Area density in the recipe')

    plugs = entry.get('plugs', {})
    plug_density = _value(plugs.get('plug_power_density_w_m2'))
    if plug_density is not None:
        _warn_if_lossy(plugs['plug_power_density_w_m2'],
                       f'{space_type.nameString()} plug density', audit)
        Loads.set_electric_equipment(
            space_type, watts_per_area_si=plug_density,
            radiant=_value(plugs.get('elec_equipment_fraction_radiant')),
            latent=_value(plugs.get('elec_equipment_fraction_latent')),
            lost=_value(plugs.get('elec_equipment_fraction_lost')),
            audit=audit)
        applied.append(f'{space_type.nameString()}: plugs')

    occupancy = entry.get('occupancy', {})
    for field, kwarg in (('occupancy_people_per_m2', 'people_per_area_si'),
                         ('occupancy_m2_per_person', 'area_per_person_si'),
                         ('occupancy_number_of_people', 'number_of_people')):
        value = _value(occupancy.get(field))
        if value is None:
            continue
        # The three are mutually exclusive, so the FIRST present wins and the
        # rest are skipped rather than overwriting each other — which is what
        # passing all three would do.
        Loads.set_people(
            space_type, audit=audit,
            fraction_radiant=_value(
                occupancy.get('occupancy_fraction_radiant')),
            **{kwarg: value})
        applied.append(f'{space_type.nameString()}: occupancy ({field})')
        break

    infiltration = entry.get('infiltration', {})
    for field, kwarg in (
            ('infiltration_air_changes_per_hour', 'air_changes_per_hour'),
            ('infiltration_flow_per_exterior_area_m3_per_s_m2',
             'per_exterior_area_si'),
            ('infiltration_flow_per_space_m3_per_s_m2', 'per_floor_area_si'),
            ('infiltration_flow_per_exterior_wall_area_m3_per_s_m2',
             'per_exterior_wall_area_si'),
            ('infiltration_design_flow_rate_m3_per_s', 'design_flow_rate_si')):
        value = _value(infiltration.get(field))
        if value is None:
            continue
        coefficients = [_value(infiltration.get(name))
                        for _reader, name in INFILTRATION_COEFFICIENTS]
        if any(c is None for c in coefficients):
            if any(c is not None for c in coefficients):
                skipped.append(f'{space_type.nameString()}: infiltration '
                               'coefficients incomplete, none applied')
            coefficients = None
        Loads.set_infiltration(space_type, audit=audit,
                               coefficients=coefficients, **{kwarg: value})
        applied.append(f'{space_type.nameString()}: infiltration ({field})'
                       + (' with its coefficients' if coefficients else ''))
        break


def _fresh_fenestration(model, u, shgc, vt):
    """Stage an uncached replacement without touching any shared resource.

    SimpleGlazing has no thickness field; the generic primitive's inherited
    setThickness call is a no-op. Only its supported U/SHGC/VT fields are set.
    """
    import openstudio

    from btap._compat import opt

    glazing = openstudio.model.SimpleGlazing(model)
    for stage, setter, value in (
            ('SHGC', glazing.setSolarHeatGainCoefficient, shgc),
            ('U-factor', glazing.setUFactor, u),
            ('VT', glazing.setVisibleTransmittance, vt)):
        if not setter(value):
            return None, f'{stage} setter REFUSED'

    def properties(material):
        return (material.uFactor(), material.solarHeatGainCoefficient(),
                opt(material.visibleTransmittance()))

    expected = (u, shgc, vt)
    if properties(glazing) != expected:
        return None, 'material properties do not match the requested values'
    construction = openstudio.model.Construction(model)
    if not construction.setLayers([glazing]):
        return None, 'setLayers REFUSED'
    layers = construction.layers()
    actual = opt(layers[0].to_SimpleGlazing()) if len(layers) == 1 else None
    if (actual is None or actual.handle() != glazing.handle()
            or properties(actual) != expected):
        return None, 'layer properties do not match the staged material'
    return construction, None


def _apply_envelope(model, envelope, applied, skipped, audit):
    """Opaque and glazed assemblies, by surface class.

    Each surface's construction is replaced with one at the recipe's
    conductance, through `opaque_at_conductance` /
    `fenestration_at_conductance`. Those primitives reuse by name; a rounded
    fenestration SHGC collision instead gets fresh, checked resources.
    """
    import openstudio

    from btap._compat import opt
    from btap.stock.envelope import _shgc, _valid_shgc, film_class

    for key, field in sorted(envelope.get('opaque', {}).items()):
        if field is None:
            continue
        surface_type, boundary = key.split(':', 1)
        u = field.get('u_si')
        if u is None:
            skipped.append(f'{key}: no u_si')
            continue
        _warn_if_lossy({'value': u, 'from': field.get('from', {})},
                       f'{key} U-value', audit)
        films = constructions.film_r(film_class(surface_type),
                                     boundary.lower())
        # The recipe's U INCLUDES air films; a construction's conductance
        # excludes them, so the films come back off before it is applied.
        # Writing the U straight through would make every assembly worse than
        # the recipe says by exactly the film resistance.
        if 1.0 / u - films <= 0:
            skipped.append(
                f'{key}: U {u} is higher than the film resistance alone '
                f'({round(1.0 / films, 3) if films else "inf"}), so no '
                'assembly can achieve it')
            continue
        conductance = 1.0 / (1.0 / u - films)
        count = 0
        for surface in sorted_by_name(model.getSurfaces()):
            if (surface.surfaceType() != surface_type
                    or surface.outsideBoundaryCondition() != boundary):
                continue
            existing = opt(surface.construction())
            if existing is None:
                skipped.append(f'{surface.nameString()}: no construction to '
                               'base an assembly on')
                continue
            replacement = constructions.opaque_at_conductance(
                model, existing, conductance)
            surface.setConstruction(replacement)
            count += 1

        # SUB-surfaces with an opaque assembly reach this loop too, because
        # the writer now files them here — an exterior `Door` is opaque and
        # must keep an opaque construction. Giving it a glazing construction
        # made the ForwardTranslator reclassify it as `GlassDoor`, adding
        # solar gain to 29 doors that do not admit any.
        #
        # Matched on the sub-surface TYPE, which is what the recipe key
        # carries, and the parent surface's boundary, because a sub-surface
        # has no `outsideBoundaryCondition` of its own.
        for sub in sorted_by_name(model.getSubSurfaces()):
            if sub.subSurfaceType() != surface_type:
                continue
            parent = opt(sub.surface())
            if (parent is None
                    or parent.outsideBoundaryCondition() != boundary):
                continue
            existing = opt(sub.construction())
            if existing is None:
                skipped.append(f'{sub.nameString()}: no construction to base '
                               'an assembly on')
                continue
            replacement = constructions.opaque_at_conductance(
                model, existing, conductance)
            sub.setConstruction(replacement)
            count += 1
        if count:
            applied.append(f'{key}: U {u} on {count} surface(s)')

    for key, field in sorted(envelope.get('fenestration', {}).items()):
        if field is None:
            continue
        sub_type, boundary = key.split(':', 1)
        shgc = field.get('shgc')
        invalid_shgc = 'shgc' in field and not _valid_shgc(shgc)
        if invalid_shgc:
            skipped.append(
                f'{key}: shgc {shgc!r} REJECTED — must be a finite number with 0 < SHGC < 1')
            if audit is not None:
                audit.warn('recipe', f'{key}: INVALID authored SHGC REJECTED',
                           inputs={'shgc': repr(shgc), 'required': 'finite 0 < SHGC < 1'})
            shgc = None
        u = field.get('u_si')
        if u is None:
            skipped.append(f'{key}: no u_si')
            continue
        _warn_if_lossy({'value': u, 'from': field.get('from', {})},
                       f'{key} U-value', audit)
        # The generic primitive's StandardGlazing fallback reads solar
        # transmittance, not assembly SHGC. Stock must resolve SHGC itself
        # and pass it explicitly, or leave the entire construction unchanged.
        vt = field.get('visible_transmittance')
        count = 0
        for sub in sorted_by_name(model.getSubSurfaces()):
            if sub.subSurfaceType() != sub_type:
                continue
            surface = opt(sub.surface())
            if (surface is None
                    or surface.outsideBoundaryCondition() != boundary):
                continue
            existing = opt(sub.construction())
            if existing is None:
                skipped.append(f'{sub.nameString()}: no construction — unsupported '
                               'fenestration replacement; U/VT unchanged')
                continue
            resolved_shgc = (shgc if shgc is not None
                             else _shgc(opt(existing.to_LayeredConstruction())))
            if resolved_shgc is None:
                skipped.append(
                    f'{sub.nameString()}: unsupported fenestration replacement — neither '
                    'the recipe nor the target has valid assembly SHGC; construction and '
                    'U/VT unchanged')
                continue
            # A fenestration U IS the overall U, so it goes through as given.
            replacement = constructions.fenestration_at_conductance(
                model, existing, u, shgc=resolved_shgc, visible_transmittance=vt)
            # Rounded generic names can alias both materials and constructions.
            # Check the actual assembly value, never a name or handle, before
            # assignment. Fresh objects cannot change any generic cache user.
            if _shgc(opt(replacement.to_LayeredConstruction())) != resolved_shgc:
                resolved_vt = (vt if vt is not None
                               else constructions.fenestration_visible_transmittance(
                                   opt(existing.to_LayeredConstruction())))
                replacement, failed_stage = _fresh_fenestration(
                    model, u, resolved_shgc, resolved_vt)
                if failed_stage is not None:
                    skipped.append(
                        f'{sub.nameString()}: fresh fenestration replacement failed at '
                        f'{failed_stage}; construction and U/VT unchanged')
                    continue
            if not sub.setConstruction(replacement):
                skipped.append(f'{sub.nameString()}: construction assignment REFUSED — '
                               'fenestration replacement not applied; U/VT unchanged')
                continue
            count += 1
            if shgc is None:
                reason = 'rejected recipe shgc' if invalid_shgc else 'shgc not in the recipe'
                skipped.append(f'{sub.nameString()}: {reason} — target assembly '
                               f'SHGC {resolved_shgc} preserved; no source SHGC applied')
        if count:
            optics = ''.join(
                f' {label} {value}' for label, value in
                (('SHGC', shgc), ('VT', vt)) if value is not None)
            applied.append(f'{key}: U {u}{optics} on {count} sub-surface(s)')
            if vt is None:
                skipped.append(
                    f"{key}: visible_transmittance not in the recipe — "
                    f"the target's own kept on {count} sub-surface(s)")
    del openstudio


def _apply_controls(model, controls, applied, skipped, audit):
    """Economizers and daylighting — the controls that live on HVAC objects,
    so they land AFTER the HVAC build. Thermostats are `_apply_thermostats`."""
    _apply_hvac_controls(model, controls, applied, skipped, audit)


def _step_schedule(model, name, steps):
    """A daily ScheduleRuleset holding ``steps`` — (hour, value) pairs, each
    "the value UNTIL this hour" — exactly, reused by name.

    The name encodes the steps, so one profile applied to forty zones is one
    schedule and two profiles are never confused; nothing is written into the
    schedule after it is returned, which is what makes reuse by name safe.
    """
    import openstudio

    pairs = [(float(h), float(v)) for h, v in steps]
    label = ' '.join(f'{h:g}h={v:g}' for h, v in pairs)
    full = f'{name} {label}'
    existing = next((s for s in model.getScheduleRulesets()
                     if s.nameString() == full), None)
    if existing is not None:
        return existing
    schedule = openstudio.model.ScheduleRuleset(model)
    schedule.setName(full)
    day = schedule.defaultDaySchedule()
    day.setName(f'{full} Default')
    for hour, value in pairs:
        whole = int(hour)
        minutes = int(round((hour - whole) * 60))
        day.addValue(openstudio.Time(0, whole, minutes, 0), value)
    return schedule


def _profile_steps(profile):
    """The steps a setpoint profile describes, or (None, why).

    The verbatim ``steps`` win: they are what the source schedule held. A
    hand-authored occupied/setback pair is turned into steps from BOTH ends of
    its occupied window (#226) — a window assumed to start at midnight added
    seven occupied hours to a 07:00-18:00 profile — and a window with
    ``from > until`` wraps midnight. A pair without its start hour is a
    recipe written before #226 and its start is unrecoverable, so it is not
    applied rather than guessed.
    """
    if profile.get('steps'):
        steps = [(float(h), float(v)) for h, v in profile['steps']]
        hours = [h for h, _v in steps]
        if hours != sorted(set(hours)) or hours[0] <= 0 or hours[-1] != 24.0:
            return None, (f"steps {profile['steps']!r} are not strictly "
                          'increasing hours ending at 24')
        return steps, None
    if 'occupied_c' not in profile or 'setback_c' not in profile:
        return None, 'profile has neither steps, a constant nor an occupied/setback pair'
    start = profile.get('occupied_from_hour')
    end = profile.get('occupied_until_hour')
    if start is None or end is None:
        return None, ('the occupied/setback pair does not record both ends of the '
                      'occupied window (a recipe written before #226 records only '
                      'its end), so when it starts is unknown; re-write the recipe')
    occupied, setback = profile['occupied_c'], profile['setback_c']
    start, end = float(start), float(end)
    if start == end or not (0 <= start <= 24 and 0 <= end <= 24):
        return None, f'occupied window {start:g}-{end:g} h is not a window'
    if start < end:
        steps = [(start, setback)] if start > 0 else []
        steps.append((end, occupied))
        if end < 24:
            steps.append((24.0, setback))
        return steps, None
    steps = [(end, occupied), (start, setback)] if end > 0 else [(start, setback)]
    steps.append((24.0, occupied))
    return steps, None


def _apply_thermostats(model, controls, applied, skipped, audit):
    """Thermostats, applied BEFORE HVAC (#237).

    They sit on ZONES, which `build_system(remove_existing=True)` does not tear
    down, and the builder REFUSES zones without a dual-setpoint thermostat. So
    with thermostats applied after HVAC, a recipe applied to a fresh target had
    its HVAC refused for lack of the thermostats it was about to receive.

    Only the zones the recipe says carried the setpoint receive it (#226).
    `set_zone_thermostat` CREATES a thermostat where there is none, so writing
    model-wide equipped every plenum and storage zone that floats in the
    source — and partial thermostat coverage is deliberately only a warning at
    the preflight gate, because such zones legitimately float. A target zone
    the recipe does not name receives the setpoint only when the source gave
    it to EVERY zone.
    """
    thermostats = controls.get('thermostats', {})
    floating = set(thermostats.get('zones_without_thermostat') or [])
    zones = sorted_by_name(model.getThermalZones())
    for which in ('heating', 'cooling'):
        profile = thermostats.get(f'{which}_setpoint')
        if not profile:
            continue
        if 'constant_c' in profile:
            value = profile['constant_c']
        else:
            steps, why = _profile_steps(profile)
            if steps is None:
                skipped.append(f'{which} setpoint: {why}')
                continue
            value = _step_schedule(model, f'Recipe {which.title()} Setpoint',
                                   steps)
        origin = thermostats.get(f'{which}_setpoint_from') or {}
        if origin.get('spread_warning') and audit is not None:
            audit.warn('recipe',
                       f'{which} setpoint is applied from one profile that the '
                       f"recipe itself flags as lossy: {origin['spread_warning']}",
                       target=f'controls.thermostats.{which}_setpoint')
        names = origin.get('zone_names')
        if names is None:
            count = Thermostats.set_thermostats_in_model(
                model, audit=audit, **{which: value})
            applied.append(f'{which} setpoint on {count} zone(s)')
            if audit is not None and count:
                audit.warn('recipe',
                           f'this recipe does not record which zones carry the '
                           f'{which} setpoint — a pre-#226 shape — so it is '
                           'applied to EVERY zone, including any that float '
                           'in the source; re-write the recipe',
                           target=f'controls.thermostats.{which}_setpoint',
                           inputs={'zones': count})
            continue
        named = set(names)
        everywhere = bool(origin.get('all_zones'))
        chosen, left_floating, unknown = [], [], []
        for zone in zones:
            name = zone.nameString()
            if name in named or (everywhere and name not in floating):
                chosen.append(zone)
            elif name in floating:
                left_floating.append(name)
            else:
                unknown.append(name)
        for zone in chosen:
            Thermostats.set_zone_thermostat(zone, audit=audit, **{which: value})
        if chosen:
            applied.append(f'{which} setpoint on {len(chosen)} zone(s)')
        if left_floating:
            skipped.append(
                f'{which} setpoint: not applied to {len(left_floating)} zone(s) '
                f'that have no thermostat in the source '
                f'({", ".join(left_floating[:3])}…)')
        if unknown:
            skipped.append(
                f'{which} setpoint: not applied to {len(unknown)} zone(s) the '
                'recipe does not name — the source did not carry it on every '
                'zone, so whether these are conditioned is unknown '
                f'({", ".join(unknown[:3])}…)')
        absent = sorted(named - {z.nameString() for z in zones})
        if absent:
            skipped.append(
                f'{which} setpoint: {len(absent)} zone(s) named in the recipe '
                f'are absent from this geometry ({", ".join(absent[:3])}…)')


def _apply_hvac_controls(model, controls, applied, skipped, audit):
    economizers = controls.get('economizers') or {}
    rows = economizers.get('by_air_loop') or []
    if rows:
        def unresolved(label, reason):
            message = f'{label}: {reason}; not applied'
            skipped.append(message)
            if audit is not None:
                audit.warn('recipe', message, target='controls.economizers')

        policy = economizers.get('from', {}).get('policy')
        if isinstance(policy, dict):
            control_policy = policy.get('economizer_control_type', {})
            dcv_policy = policy.get('dcv_enabled', {})
            for label, choice in (
                    ('economizer control type', control_policy),
                    ('demand-controlled ventilation', dcv_policy)):
                weighting = choice.get('weighting', '')
                if choice.get('value') is None:
                    unresolved(label, weighting or 'no dominant value')
                elif weighting.startswith('UNWEIGHTED') and audit is not None:
                    audit.warn('recipe', f'{label}: {weighting}',
                               target='controls.economizers')
            if audit is not None and any(
                    len({row.get(field) for row in rows}) > 1
                    and policy.get(field, {}).get('value') is not None
                    for field in ('economizer_control_type', 'dcv_enabled')):
                audit.warn(
                    'recipe', 'mixed outdoor-air controls reduced to a '
                    'building-wide policy; ventilation and occupied service '
                    'may change', target='controls.economizers')

            control_type = control_policy.get('value')
            source_loop = control_policy.get('source_air_loop')
            row = next((candidate for candidate in rows
                        if candidate.get('air_loop') == source_loop), None)
            if control_type is not None and (
                    row is None or row.get('economizer_control_type') != control_type):
                unresolved('economizer control type', 'selected source row is absent or inconsistent')
                row = None
            dcv_enabled = dcv_policy.get('value')
            if dcv_enabled is not None and not isinstance(dcv_enabled, bool):
                unresolved('demand-controlled ventilation', 'dominant value is not boolean')
        else:
            row = rows[0]
            control_type = row['economizer_control_type']
            dcv_enabled = True if any(row.get('dcv_enabled') for row in rows) else None

        if row is not None and control_type is not None:
            limits = {
                name: row.get(field)
                for name, field in (
                    ('action_type', 'economizer_control_action_type'),
                    ('maximum_limit_drybulb_c',
                     'economizer_maximum_limit_dry_bulb_temperature'),
                    ('minimum_limit_drybulb_c',
                     'economizer_minimum_limit_dry_bulb_temperature'),
                    ('maximum_limit_enthalpy_j_per_kg',
                     'economizer_maximum_limit_enthalpy'),
                    ('maximum_limit_dewpoint_c',
                     'economizer_maximum_limit_dewpoint_temperature'),
                )
                if row.get(field) is not None
            }
            count = Ventilation.set_economizer_in_model(
                model, control_type=control_type, audit=audit,
                reset_omitted=True, **limits)
            applied.append(
                f'economizer {control_type} on {count} loop(s)'
                + (f' with {len(limits)} limit(s)' if limits else ''))
        if isinstance(dcv_enabled, bool):
            for air_loop in sorted_by_name(model.getAirLoopHVACs()):
                Ventilation.set_demand_controlled_ventilation(
                    air_loop, enabled=dcv_enabled, audit=audit)
            applied.append(
                'demand-controlled ventilation '
                f"{'on' if dcv_enabled else 'off'}" if isinstance(policy, dict)
                else 'demand-controlled ventilation')

    daylighting = controls.get('daylighting') or {}
    if daylighting.get('controls'):
        skipped.append(
            f"{len(daylighting['controls'])} daylighting control(s): a "
            'sensor position is specific to the geometry it was read from, '
            'so it is not transferable to different geometry')


def _apply_equipment(model, equipment, applied, skipped, audit):
    fans = equipment.get('fans', {})
    for record in fans.get('not_mapped', []):
        message = f"{record['field']} omitted: {record['why']}"
        skipped.append(message)
        if audit is not None:
            audit.warn('recipe', message, target='equipment.fans')
    total = _value(fans.get('fan_total_eff'))
    motor = _value(fans.get('fan_motor_eff'))
    if total is not None or motor is not None:
        _warn_if_lossy(fans.get('fan_total_eff'), 'fan total efficiency',
                       audit)
        _warn_if_lossy(fans.get('fan_motor_eff'), 'fan motor efficiency',
                       audit)
        _warn_if_unweighted(fans.get('fan_total_eff'),
                            'fan total efficiency', audit, 'equipment.fans')
        _warn_if_unweighted(fans.get('fan_motor_eff'),
                            'fan motor efficiency', audit, 'equipment.fans')
        written = Efficiency.set_fan_efficiency_in_model(
            model, total_efficiency=total, motor_efficiency=motor,
            audit=audit)
        applied.append(f'fan efficiency, {written} field(s)')

    # Issue #202. Without this a rebuilt fan took the BUILDER's default, not
    # the building's own value: measured on `Office_pre-1960`, CV supply fans
    # 500 Pa -> 250 Pa and unit-heater fans 250 Pa -> 49.82 Pa, flow and hours
    # unchanged, which is directly a fan-power difference and was the largest
    # remaining honest gap in a recipe round trip.
    #
    # The spread is wide on a real building (100-658 Pa over 27 fans), so
    # `_warn_if_lossy` matters here more than it does for efficiency — one
    # averaged pressure cannot represent a 658 Pa paint-shop exhaust and a
    # 100 Pa unit-heater fan at once. That is the recipe's declared design
    # (one value per class of thing, not forty), and the warning is how the
    # loss is disclosed rather than hidden.
    by_class = fans.get('fan_pressure_rise_pa_by_class')
    if by_class:
        resolved = {}
        for name, record in sorted(by_class.items()):
            value = _value(record)
            if value is None:
                continue
            _warn_if_lossy(record, f'{name} design pressure rise', audit)
            resolved[name] = value
        if resolved:
            written = Efficiency.set_fan_pressure_rise_by_class_in_model(
                model, resolved, audit=audit)
            applied.append(
                f'fan pressure rise per class, {written} fan(s) across '
                f'{len(resolved)} class(es)')
    else:
        # A recipe written before #202's per-class split carries one scalar.
        # Honour it rather than ignoring it, so an older recipe still builds —
        # but it loses fan energy for the reason the split exists.
        pressure = _value(fans.get('fan_pressure_rise_pa'))
        if pressure is not None:
            _warn_if_lossy(fans.get('fan_pressure_rise_pa'),
                           'fan design pressure rise', audit)
            if audit is not None:
                audit.warn(
                    'stock',
                    'this recipe carries ONE fan pressure for every class — '
                    'a pre-#202 shape. Fan power is flow-weighted, so one '
                    'value understates it; re-write the recipe to get '
                    'fan_pressure_rise_pa_by_class',
                    target='equipment.fans')
            written = Efficiency.set_fan_pressure_rise_in_model(
                model, pressure, audit=audit)
            applied.append(f'fan pressure rise, {written} fan(s)')

    pumps = equipment.get('pumps', {})
    for record in pumps.get('not_mapped', []):
        message = f"{record['field']} omitted: {record['why']}"
        skipped.append(message)
        if audit is not None:
            audit.warn('recipe', message, target='equipment.pumps')
    pump_motor = _value(pumps.get('pump_motor_eff'))
    if pump_motor is not None:
        _warn_if_lossy(pumps.get('pump_motor_eff'), 'pump motor efficiency',
                       audit)
        _warn_if_unweighted(pumps.get('pump_motor_eff'),
                            'pump motor efficiency', audit, 'equipment.pumps')
        written = Efficiency.set_pump_efficiency_in_model(
            model, motor_efficiency=pump_motor, audit=audit)
        applied.append(f'pump motor efficiency on {written} pump(s)')

    heaters = equipment.get('water_heaters', {})
    for record in heaters.get('not_mapped', []):
        message = f"{record['field']} omitted: {record['why']}"
        skipped.append(message)
        if audit is not None:
            audit.warn('recipe', message, target='equipment.water_heaters')
    efficiency = _value(heaters.get('shw_thermal_eff'))
    ua = _value(heaters.get('shw_off_cycle_ua_w_per_k'))
    _warn_if_lossy(heaters.get('shw_thermal_eff'),
                   'water-heater thermal efficiency', audit)
    _warn_if_unweighted(heaters.get('shw_thermal_eff'),
                        'water-heater thermal efficiency', audit,
                        'equipment.water_heaters')
    for heater in sorted_by_name(model.getWaterHeaterMixeds()):
        if efficiency is not None:
            Shw.set_water_heater_efficiency(
                heater, thermal_efficiency=efficiency, audit=audit)
        if ua is not None:
            Shw.set_water_heater_losses(heater, ua_w_per_k=ua, audit=audit)
    boilers = equipment.get('boilers', {})
    for record in boilers.get('not_mapped', []):
        if record.get('field') == 'hw_boiler_thermal_eff':
            skipped.append('boiler thermal efficiency omitted: ' + record['why'])
    field = boilers.get('hw_boiler_thermal_eff')
    boiler_eff = None
    if field is not None:
        try:
            raw = field.get('value') if isinstance(field, dict) else field
            boiler_eff = float(raw)
            if isinstance(raw, bool) or not math.isfinite(boiler_eff) or boiler_eff <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            boiler_eff = None
            message = 'boiler thermal efficiency: must be numeric, finite and positive'
            skipped.append(message)
            if audit is not None:
                audit.warn('recipe', message, target='equipment.boilers')
    if boiler_eff is not None:
        _warn_if_lossy(field, 'boiler thermal efficiency', audit)
        if isinstance(field, dict) and audit is not None:
            weighting = field.get('from', {}).get('weighting', '')
            if weighting.startswith('UNWEIGHTED'):
                audit.warn('recipe', weighting, target='equipment.boilers')
        count = 0
        for boiler in sorted_by_name(model.getBoilerHotWaters()):
            if boiler.setNominalThermalEfficiency(float(boiler_eff)):
                count += 1
            else:
                skipped.append(
                    f'boiler thermal efficiency: {boiler.nameString()} refused it')
        if count:
            applied.append(f'boiler thermal efficiency on {count} boiler(s)')
        elif not model.getBoilerHotWaters():
            skipped.append('boiler thermal efficiency: no target boilers')

    # The gap a simulation found: without this, a rebuilt DX coil keeps the
    # catalogue default and the generated building cools for free. Measured,
    # 2.50 in the source against 3.00 rebuilt.
    cooling = equipment.get('cooling', {})
    for record in cooling.get('not_mapped', []):
        message = f"{record['field']} omitted: {record['why']}"
        skipped.append(message)
        if audit is not None:
            audit.warn('recipe', message, target='equipment.cooling')
    _apply_dx_cop(
        cooling.get('dx_single_speed_cop'), 'DX single-speed COP',
        model.getCoilCoolingDXSingleSpeeds(), 'setRatedCOP', applied, skipped,
        audit)
    two_speed = model.getCoilCoolingDXTwoSpeeds()
    _apply_dx_cop(
        cooling.get('dx_two_speed_high_cop'), 'DX two-speed high-speed COP',
        two_speed, 'setRatedHighSpeedCOP', applied, skipped, audit)
    _apply_dx_cop(
        cooling.get('dx_two_speed_low_cop'), 'DX two-speed low-speed COP',
        two_speed, 'setRatedLowSpeedCOP', applied, skipped, audit)
    chiller_cop = _value(cooling.get('chiller_cop'))
    if chiller_cop is not None:
        count = 0
        for chiller in sorted_by_name(model.getChillerElectricEIRs()):
            if chiller.setReferenceCOP(float(chiller_cop)):
                count += 1
        if count:
            applied.append(f'chiller COP {chiller_cop} on {count} chiller(s)')
        elif not model.getChillerElectricEIRs():
            skipped.append('chiller COP: no target chillers')
    _apply_rated(model, equipment, applied, skipped, audit)

    stratified = model.getWaterHeaterStratifieds()
    for heater in sorted_by_name(stratified):
        if efficiency is not None:
            Shw.set_water_heater_efficiency(
                heater, thermal_efficiency=efficiency, audit=audit)
    if efficiency is not None or ua is not None:
        applied.append('water heater performance')
    if stratified and ua is not None:
        skipped.append(
            f'{len(stratified)} stratified tank(s): the recipe carries a '
            'mixed-tank W/K UA, which is not the quantity their flue and '
            'per-unit-area skin losses hold')


def _flag_unscheduled_loads(model, skipped):
    """Name every load instance EnergyPlus will refuse for want of a schedule.

    A recipe carries densities, not schedules, and the reader invents nothing,
    so on a target with no schedules of its own (a bare geometry model) the
    loads landed unscheduled and the run died on "Missing required property
    'schedule_name'" (#237). The schedules are the TARGET's to supply — e.g.
    `btap.codes.necb.loads.apply_loads` first — and this says so instead.
    The getters consult the space type's default schedule set.
    """
    checks = (('Lights', model.getLightss(), lambda i: i.schedule().empty()),
              ('ElectricEquipment', model.getElectricEquipments(),
               lambda i: i.schedule().empty()),
              ('People', model.getPeoples(),
               lambda i: (i.numberofPeopleSchedule().empty()
                          or i.activityLevelSchedule().empty())))
    for kind, instances, missing in checks:
        for instance in sorted_by_name(instances):
            if missing(instance):
                skipped.append(
                    f'{instance.nameString()}: {kind} has NO schedule — the '
                    'recipe carries none and the target supplied none, so '
                    'EnergyPlus will refuse it; give the target a schedule set '
                    '(e.g. NECB loads) before applying a recipe')


def _composites_with_part(system):
    """The catalogue composites that build ``system`` as a part."""
    from btap.modeling.hvac import catalog
    return sorted(row['id'] for row in catalog.rows()
                  if row.get('family') == 'composite'
                  and any(part['id'] == system for part in row.get('parts') or []))


def _name_only_refusal(model, group, system, zones):
    """Why a group identified by its air loop NAME only cannot be rebuilt
    faithfully, or None (#240).

    Such a group — from a model built before loops carried a build record, or
    a recipe written before recipes carried one — names the row its loops are
    named after, and nothing about the call that built them. Two things are
    then lost, and both rebuilt a different system with nothing refused:

    - a composite builds each part under the PART's name, so a split system
      reads as its `furnace-gas` part and came back as a gas furnace. When
      the row is a part of any composite, the recipe cannot tell which was
      built, so it is refused;
    - the call's overrides: ten `per_zone` loops came back as one shared
      unit. The row's default build is run on a clone, and refused when it
      does not make as many air loops as the source had.
    """
    from btap.modeling.hvac import builder

    composites = _composites_with_part(system)
    if composites:
        return (f'identified by its air loop name only, and {system!r} is also '
                f'built as a part of {composites} — the recipe cannot tell '
                'which the source was; re-write the recipe from a model whose '
                'loops carry a build record, or build the system by hand')
    source_loops = len(group.get('air_loops') or [])
    probe = model.clone(True).to_Model()
    probe_zones = [z for z in sorted_by_name(probe.getThermalZones())
                   if z.nameString() in {zone.nameString() for zone in zones}]
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        built = builder.build_system(probe, system, probe_zones, remove_existing=True)
    if len(built.air_loops) != source_loops:
        return (f'identified by its air loop name only: the source had '
                f'{source_loops} air loop(s) on these zones and {system!r} as '
                f'catalogued builds {len(built.air_loops)}, so the source was built '
                'with overrides the recipe does not record')
    return None


def _stock_reconstruction_config(system, zones, config=None):
    """Opt eligible shared, non-heat-pump PSZ stock builds into terminal-first
    ordering. Recorded builds never pass through this helper: their config is
    the source of truth, including an explicit false or an absent option.
    """
    from btap.modeling.hvac import catalog

    row = catalog.resolve(system)
    effective = {**row, **(config or {})}
    if (row['family'] != 'psz'
            or len(zones) <= 1
            or effective.get('per_zone') is True
            or effective.get('heat_source') == 'ashp'
            or effective.get('heating_coil_type') == 'DX'
            or str(effective.get('heating')) == 'none'
            or effective.get('baseboard_type') in (None, 'None')):
        return config
    return {**(config or {}), 'terminal_first': True}


def _build_identified(model, groups, applied, refused, skipped, audit):
    """Build each RESOLVED group's identified catalogue system (#237).

    The same contract as `_build_hvac`, minus the guess: zones are matched by
    NAME, the build runs with `remove_existing=True` so it is a generation and
    not an overlay, and a group whose zones are absent from this geometry is
    REFUSED by name rather than dropped.

    A group identified by its loops' BUILD RECORD (#240) is rebuilt as that
    call was: the system the caller asked for, with its overrides and plant
    selection. Zones of a group that this geometry lacks are reported in
    ``skipped``; the system is built on the rest. A group identified by its
    air loop NAME only is checked first (`_name_only_refusal`), built with
    the row's defaults when it passes, and audited as name-only.
    """
    from btap.modeling.hvac import builder

    for group in groups:
        system = group.get('system')
        zone_names = group.get('zones') or []
        if not system:
            refused.append(f'HVAC for {len(zone_names)} zone(s): marked resolved '
                           'but names no system')
            continue
        recorded = group.get('identified_by') == 'build record'
        if recorded and group.get('config') is None:
            refused.append(
                f"HVAC {system!r} on {len(zone_names)} zone(s): its build carried "
                f"overrides {group.get('unrecordable')} the recipe could not record, "
                'and building without them would be a different system')
            continue
        zones = [z for z in sorted_by_name(model.getThermalZones())
                 if z.nameString() in set(zone_names)]
        if not zones:
            refused.append(
                f"HVAC {system!r}: none of its {len(zone_names)} zone(s) exist in "
                'this geometry — a recipe matches HVAC to zones by name')
            continue
        missing = sorted(set(zone_names) - {z.nameString() for z in zones})
        if missing and not recorded:
            refused.append(
                f"HVAC {system!r}: identified by its air loop name only, and "
                f'{len(missing)} of its {len(zone_names)} zone(s) are absent from '
                f'this geometry ({", ".join(missing[:3])}…), so the build cannot '
                'be checked against the source')
            continue
        plants = group.get('plants') or {}
        config = group.get('config')
        try:
            if not recorded:
                reason = _name_only_refusal(model, group, system, zones)
                if reason is not None:
                    refused.append(f'HVAC {system!r} on {len(zones)} zone(s): {reason}')
                    continue
                config = _stock_reconstruction_config(system, zones, config)
            passed_config = config or None
            builder.build_system(model, system, zones, remove_existing=True,
                                 config=passed_config,
                                 hw_plant=plants.get('hw_plant'),
                                 chw_plant=plants.get('chw_plant'))
        except Exception as exc:
            refused.append(f"HVAC {system!r} on {len(zones)} zone(s): the builder "
                           f'refused it — {type(exc).__name__}: {exc}')
            continue
        if missing:
            skipped.append(
                f"HVAC {system!r}: {len(missing)} of its {len(zone_names)} zone(s) "
                f'are absent from this geometry ({", ".join(missing[:3])}…); built '
                f'on the other {len(zones)}')
        how = 'IDENTIFIED' if recorded else 'IDENTIFIED BY LOOP NAME ONLY'
        applied.append(f"HVAC {system!r} ({how}) on {len(zones)} zone(s)")
        if audit is None:
            continue
        inputs = {'zones': len(zones), 'zones_in_recipe': len(zone_names),
                  'identified_by': group.get('identified_by', 'air loop name'),
                  'config': passed_config}
        if plants:
            inputs['plants'] = plants
        if recorded:
            audit.decision('recipe', 'HVAC built from the identified catalogue system',
                           target=system, inputs=inputs)
        else:
            audit.warn('recipe',
                       'HVAC built from a system identified by its air loop NAME '
                       'only — any overrides the source build carried are not '
                       "recorded, so it is built with the row's defaults",
                       target=system, inputs=inputs)


def _composed_parts(result):
    """Return a uniquely identified composed system, or None if it is unsafe."""
    if (not isinstance(result, dict)
            or result.get('outcome') != 'composed'
            or result.get('alternatives') != []
            or result.get('undetermined')
            or result.get('notes')):
        return None
    parts = result.get('parts')
    if not isinstance(parts, list) or len(parts) < 2:
        return None
    systems = []
    for part in parts:
        candidates = part.get('systems') if isinstance(part, dict) else None
        if (not isinstance(candidates, list) or len(candidates) != 1
                or not isinstance(candidates[0], str) or not candidates[0]):
            return None
        systems.append(candidates[0])
    return tuple(systems)


def _build_shadow_composed(model, groups, applied, refused, skipped, audit):
    """Build only unique composed fingerprints, after preflighting every part.

    All groups that describe the same target zone are reconciled first. This
    avoids rebuilding a composition once for each classifier view of it.
    """
    from btap.modeling.hvac import builder

    target_zones = {zone.nameString(): zone
                    for zone in sorted_by_name(model.getThermalZones())}
    choices = {}
    group_ids = {}
    for group in groups:
        shadow = group.get('shadow')
        if shadow is None:
            continue
        version = shadow.get('version') if isinstance(shadow, dict) else None
        if version != 1:
            refused.append(
                f'HVAC shadow data version {version!r} is not supported; '
                'the group remains unresolved')
            continue
        by_zone = shadow.get('by_zone')
        if not isinstance(by_zone, dict):
            refused.append(
                'HVAC shadow data has no per-zone results; the group remains unresolved')
            continue
        for zone_name in group.get('zones') or []:
            entry = by_zone.get(zone_name)
            result = entry.get('fingerprint') if isinstance(entry, dict) else None
            if not isinstance(result, dict) or result.get('outcome') != 'composed':
                continue
            systems = _composed_parts(result)
            if systems is None:
                refused.append(
                    f"HVAC composition for zone {zone_name!r}: the fingerprint "
                    'has ambiguous parts or alternative covers and remains unresolved')
                continue
            if zone_name not in target_zones:
                skipped.append(
                    f"HVAC composition for zone {zone_name!r}: the target geometry "
                    'has no zone with this name')
                continue
            choices.setdefault(zone_name, set()).add(systems)
            group_ids.setdefault((zone_name, systems), set()).add(id(group))

    built = {}
    buckets = {}
    for zone_name, alternatives in choices.items():
        if len(alternatives) != 1:
            refused.append(
                f"HVAC composition for zone {zone_name!r}: recipe groups contain "
                'conflicting fingerprint results and remain unresolved')
            continue
        systems = next(iter(alternatives))
        buckets.setdefault(systems, set()).add(zone_name)

    def build_parts(target_model, systems, zones):
        for index, system in enumerate(systems):
            builder.build_system(target_model, system, zones,
                                 remove_existing=(index == 0))

    if not buckets:
        return built

    probe = model.clone(True).to_Model()
    probe_zones_by_name = {
        zone.nameString(): zone
        for zone in sorted_by_name(probe.getThermalZones())
    }
    import warnings
    for systems, zone_names in sorted(buckets.items()):
        probe_zones = [probe_zones_by_name.get(name) for name in sorted(zone_names)]
        if any(zone is None for zone in probe_zones):
            raise RuntimeError('a target zone did not survive cloning the model')
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                build_parts(probe, systems, probe_zones)
        except Exception as exc:
            refused.append(
                f"HVAC composition {systems!r} on {len(zone_names)} zone(s): preflight "
                f"refused it before the target changed — {type(exc).__name__}: {exc}")
            return {}

    for systems, zone_names in sorted(buckets.items()):
        zones = [target_zones[name] for name in sorted(zone_names)]
        try:
            build_parts(model, systems, zones)
        except Exception as exc:
            raise RuntimeError(
                f"HVAC composition {systems!r} failed after successful preflight; "
                'the target may be partially changed') from exc

        applied.append(
            f"HVAC composition {' + '.join(repr(system) for system in systems)} "
            f"(FINGERPRINT COMPOSED) on {len(zones)} zone(s)")
        for zone_name in zone_names:
            for group_id in group_ids.get((zone_name, systems), ()):
                built.setdefault(group_id, set()).add(zone_name)
        if audit is not None:
            audit.decision(
                'recipe', 'HVAC built from a uniquely composed fingerprint',
                target=' + '.join(systems),
                inputs={'systems': list(systems), 'zones': len(zones),
                        'preflighted_all_parts': True,
                        'teardown_count': 1})
    return built


def _fingerprint_plan(result):
    """Return one safe system plan, or explain why the result stays unresolved."""
    if not isinstance(result, dict):
        return None, 'no fingerprint result was recorded'
    if result.get('notes'):
        return None, f"fingerprint has unresolved notes: {result['notes']!r}"
    outcome = result.get('outcome')
    if outcome == 'match':
        systems = result.get('systems')
        if (result.get('undetermined') or not isinstance(systems, list)
                or len(systems) != 1
                or not isinstance(systems[0], str) or not systems[0]):
            return None, 'fingerprint match is ambiguous or undetermined'
        return (systems[0],), None
    if outcome == 'composed':
        systems = _composed_parts(result)
        if systems is None:
            return None, 'fingerprint composition has ambiguous parts or alternatives'
        return systems, None
    if outcome == 'unserved':
        return None, 'source fingerprint has no serving HVAC equipment'
    return None, f'fingerprint outcome {outcome!r} is not a unique match'


def _accepted_source_groups(groups, built_zones):
    """Combine source-plant evidence for the zones actually reconstructed."""
    from btap.stock import source_plants

    units, plants, zonal_units = {}, {}, set()
    for group in groups:
        selected_zones = built_zones.get(id(group), set())
        if not selected_zones:
            continue
        description = group.get('descriptive') or {}
        zonal_units.update(description.get('zonal_units') or [])
        evidence = description.get('connected_source_plants')
        if not isinstance(evidence, dict):
            continue
        selected = [unit for unit in evidence.get('units', [])
                    if unit.get('zone') in selected_zones]
        for unit in selected:
            units[json.dumps(unit, sort_keys=True)] = unit
            for edge in unit.get('edges', {}).values():
                if edge.get('state') == 'connected':
                    key = edge.get('loop')
                    if key in evidence.get('plants', {}):
                        plants[key] = evidence['plants'][key]

    if not units and not zonal_units:
        return []
    selected_units = list(units.values())
    combined = {
        'zones': sorted({unit['zone'] for unit in selected_units}),
        'descriptive': {'zonal_units': sorted(zonal_units)},
    }
    if selected_units:
        combined['descriptive']['connected_source_plants'] = {
            'status': source_plants._status(selected_units, plants),
            'units': selected_units,
            'plants': plants,
        }
    return [combined]


def _build_fingerprinted(model, section, groups, applied, refused, skipped, audit):
    """Build only unique, fully determined per-zone fingerprint results."""
    from btap.modeling.hvac import builder

    fingerprint_data = section.get('fingerprint')
    by_zone = (fingerprint_data.get('by_zone')
               if isinstance(fingerprint_data, dict)
               and fingerprint_data.get('version') == 1 else None)
    if not isinstance(by_zone, dict):
        for _group in groups:
            refused.append(
                'HVAC fingerprint data is missing or unsupported; '
                'the group remains unresolved')
        return {}, {id(group): set(group.get('zones') or []) for group in groups}

    target_zones = {zone.nameString(): zone
                    for zone in sorted_by_name(model.getThermalZones())}
    handled, choices, group_ids = {}, {}, {}
    for group in groups:
        zone_names = sorted(set(group.get('zones') or []))
        handled[id(group)] = set()
        if not zone_names:
            continue
        present = [name for name in zone_names if name in target_zones]
        missing = [name for name in zone_names if name not in target_zones]
        handled[id(group)].update(missing)
        if not present:
            handled[id(group)].update(zone_names)
            refused.append(
                f"HVAC for {len(zone_names)} zone(s): none of the source zones "
                'exist in this geometry')
            continue
        if missing:
            skipped.append(
                f"HVAC: {len(missing)} source zone(s) are absent from this geometry")
        for zone_name in present:
            handled[id(group)].add(zone_name)
            plan, reason = _fingerprint_plan(by_zone.get(zone_name))
            if plan is None:
                refused.append(
                    f"HVAC for zone {zone_name!r}: {reason}; it remains unresolved")
                continue
            choices.setdefault(zone_name, set()).add(plan)
            group_ids.setdefault((zone_name, plan), set()).add(id(group))

    buckets = {}
    conflicts = set()
    for zone_name, alternatives in choices.items():
        if len(alternatives) != 1:
            conflicts.add(zone_name)
            refused.append(
                f"HVAC for zone {zone_name!r}: recipe groups contain conflicting "
                'fingerprint plans and remain unresolved')
            continue
        plan = next(iter(alternatives))
        buckets.setdefault(plan, set()).add(zone_name)

    for zone_name in conflicts:
        for plan in choices[zone_name]:
            for group_id in group_ids.get((zone_name, plan), ()):
                handled.setdefault(group_id, set()).add(zone_name)

    def build_plan(target_model, systems, zones):
        for index, system in enumerate(systems):
            builder.build_system(target_model, system, zones,
                                 remove_existing=(index == 0))

    if not buckets:
        return {}, handled

    probe = model.clone(True).to_Model()
    probe_zones = {zone.nameString(): zone
                   for zone in sorted_by_name(probe.getThermalZones())}
    import warnings
    failures = {}
    for systems, zone_names in sorted(buckets.items()):
        zones = [probe_zones.get(name) for name in sorted(zone_names)]
        if any(zone is None for zone in zones):
            raise RuntimeError('a target zone did not survive cloning the model')
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                build_plan(probe, systems, zones)
        except Exception as exc:
            failures[systems] = exc
    if failures:
        for systems, zone_names in sorted(buckets.items()):
            failure = failures.get(systems)
            if failure is not None:
                detail = (f'preflight refused it before the target changed — '
                          f'{type(failure).__name__}: {failure}')
            else:
                detail = ('withheld because another fingerprint plan failed '
                          'preflight; the target was left unchanged')
            for zone_name in sorted(zone_names):
                refused.append(
                    f"HVAC plan {systems!r} for zone {zone_name!r}: {detail}")
        return {}, handled

    existing_hp_loops = {
        str(loop.handle()) for loop in model.getPlantLoops()
        if loop.nameString() == 'Heat Pump Loop'
    }
    built = {}
    for systems, zone_names in sorted(buckets.items()):
        zones = [target_zones[name] for name in sorted(zone_names)]
        try:
            build_plan(model, systems, zones)
        except Exception as exc:
            raise RuntimeError(
                f'fingerprint HVAC plan {systems!r} failed after successful '
                'preflight; the target may be partially changed') from exc
        outcome = 'unique fingerprint match' if len(systems) == 1 else \
            'uniquely composed fingerprint'
        applied.append(
            f"HVAC {' + '.join(repr(system) for system in systems)} "
            f"({outcome.upper()}) on {len(zones)} zone(s)")
        for zone_name in zone_names:
            for group_id in group_ids.get((zone_name, systems), ()):
                built.setdefault(group_id, set()).add(zone_name)
        if audit is not None:
            audit.decision(
                'recipe', f'HVAC built from a {outcome}',
                target=' + '.join(systems),
                inputs={'systems': list(systems), 'zones': len(zones),
                        'preflighted_all_parts': True,
                        'teardown_count': 1})

    accepted = _accepted_source_groups(groups, built)
    if accepted:
        from btap.stock.source_plants import disclose_reconstruction
        disclose_reconstruction(model, accepted, skipped, audit, existing_hp_loops)
    return built, handled


def _remaining_groups(groups, built):
    """Remove zones already rebuilt from every classifier view of a group."""
    remaining = []
    for group in groups:
        original_zones = group.get('zones') or []
        if not original_zones:
            remaining.append(group)
            continue
        zones = [name for name in original_zones
                 if name not in built.get(id(group), set())]
        if zones:
            entry = dict(group)
            entry['zones'] = zones
            remaining.append(entry)
    return remaining


def _shadow_match_refusals(group):
    """Explain why a shadow match was not promoted to an identification."""
    shadow = group.get('shadow')
    by_zone = shadow.get('by_zone') if isinstance(shadow, dict) else None
    if (not isinstance(shadow, dict) or shadow.get('version') != 1
            or not isinstance(by_zone, dict)):
        return [], set()
    refusals, zones = [], set()
    for zone_name in sorted(group.get('zones') or []):
        entry = by_zone.get(zone_name)
        result = entry.get('fingerprint') if isinstance(entry, dict) else None
        if not isinstance(result, dict) or result.get('outcome') != 'match':
            continue
        systems = result.get('systems') or []
        zones.add(zone_name)
        if result.get('undetermined') or len(systems) != 1:
            refusals.append(
                f"HVAC for zone {zone_name!r}: fingerprint match is ambiguous "
                f"or undetermined ({systems!r}); it remains unresolved")
        else:
            refusals.append(
                f"HVAC for zone {zone_name!r}: fingerprint match "
                f"{systems[0]!r} is shadow-only and is not promoted")
    return refusals, zones


def build_from_recipe(recipe, model, *, accept_composed=False, audit=None):
    """Apply ``recipe`` to ``model``, which supplies the geometry.

    :returns: ``{'applied': [...], 'skipped': [...], 'refused': [...]}`` —
        a per-field account, because a caller has to be able to see which half
        of a recipe reached the model.
    :param accept_composed: build uniquely composed fingerprint results from
        a schema-2 shadow recipe. Schema-3 fingerprints are used automatically.
    :raises RecipeError: on an unknown schema.
    """
    schema = recipe.get('schema')
    if schema not in (1, 2, SCHEMA):
        raise RecipeError(
            f'recipe schema {schema!r} is not supported — refusing rather than '
            'guessing which fields moved')

    applied, skipped, refused = [], [], []

    for field in recipe.get('loads', {}).get('not_recoverable', []):
        if field.get('field') in recipe.get('loads', {}):
            refused.append(f"{field['field']}: declared unrecoverable by the "
                           'writer, so it may not be applied')

    space_types = {st.nameString(): st
                   for st in sorted_by_name(model.getSpaceTypes())}
    for name, entry in sorted(recipe.get('loads', {})
                              .get('by_space_type', {}).items()):
        space_type = space_types.get(name)
        if space_type is None:
            skipped.append(f'{name}: no such space type in the geometry')
            continue
        _apply_space_type_loads(space_type, entry, applied, skipped, audit)

    _apply_envelope(model, recipe.get('envelope', {}), applied, skipped, audit)

    # ORDER MATTERS, and getting it wrong cost 21% of site energy.
    #
    # `build_system` is TOPOLOGY ONLY — its own docstring says "run your
    # sizing and code-efficiency passes afterwards" — and it is called with
    # `remove_existing=True`, so it DESTROYS the equipment serving those
    # zones and creates new objects carrying SDK defaults.
    #
    # The first version applied the equipment and controls sections BEFORE
    # building, so the recipe's fan, pump and water-heater efficiencies, its
    # economizer and its DCV were written onto equipment that was then torn
    # down. The generated model ran on defaults, and the end uses showed it:
    # fans -18.4%, pumps -41.5%, heating -21.1%, cooling -84.0% against the
    # original. Each section was correct in isolation; only an end-to-end
    # simulation could show that the SEQUENCE was not.
    #
    # So HVAC is built first, then the performance sections land on the
    # equipment that will actually run.
    _flag_unscheduled_loads(model, skipped)
    _apply_thermostats(model, recipe.get('controls', {}), applied, skipped, audit)
    groups = recipe.get('hvac', {}).get('zone_groups', [])
    _build_identified(model, [g for g in groups if g.get('resolved')],
                      applied, refused, skipped, audit)
    unresolved = [group for group in groups if not group.get('resolved')]
    if schema == SCHEMA:
        _, handled = _build_fingerprinted(
            model, recipe.get('hvac', {}), unresolved, applied, refused,
            skipped, audit)
        unresolved = _remaining_groups(unresolved, handled)
    else:
        rebuilt = (_build_shadow_composed(model, unresolved, applied, refused,
                                          skipped, audit)
                   if accept_composed and schema == 2 else {})
        unresolved = _remaining_groups(unresolved, rebuilt)

    _apply_controls(model, recipe.get('controls', {}), applied, skipped, audit)
    _apply_equipment(model, recipe.get('equipment', {}), applied, skipped,
                     audit)

    for group in unresolved:
        shadow_refusals, matched_zones = (
            _shadow_match_refusals(group) if schema == 2 else ([], set()))
        refused.extend(shadow_refusals)
        remaining_zones = [name for name in group.get('zones', [])
                           if name not in matched_zones]
        if group.get('zones') and not remaining_zones:
            continue
        refused.append(
            f"HVAC for {len(remaining_zones)} zone(s) "
            f"({', '.join(remaining_zones[:3])}…): no unique, fully determined "
            'fingerprint identifies a system; the group remains unresolved')

    untagged = (recipe.get('space_types', {}).get('from', {})
                .get('untagged_space_types', 0))
    if untagged and audit is not None:
        audit.warn('recipe',
                   f'{untagged} space type(s) in this recipe carry no '
                   'standards building/space type — a model built from it '
                   'will fail an NECB space-type preflight gate',
                   inputs={'untagged_space_types': untagged})

    if audit is not None:
        audit.info('recipe', 'recipe applied',
                   inputs={'applied': len(applied), 'skipped': len(skipped),
                           'refused': len(refused)})
        # #237: the account is in the RETURN value, and a caller that ignores
        # it got a model with no constructions or no HVAC and an audit with 0
        # warnings. What did NOT reach the model is now a warning too.
        if skipped or refused:
            audit.warn('recipe',
                       f'{len(skipped)} recipe field(s) SKIPPED and {len(refused)} '
                       'REFUSED — they did not reach the model; see the returned '
                       "account's 'skipped' and 'refused'",
                       inputs={'skipped': len(skipped), 'refused': len(refused)},
                       value=(refused + skipped)[:5])
    return {'applied': applied, 'skipped': skipped, 'refused': refused}
