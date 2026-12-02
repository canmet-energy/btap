"""The HVAC section of a recipe — and the one place it must refuse to guess.

`hvac/classify.py::characterize` does the hard part: it groups zones by air
loop, classifies the plants, and resolves a `catalog_name` where it can. This
section shapes that into a recipe and, crucially, does NOT fill in the gap
where it cannot.

**A system name is never synthesised.** Measured on the campus archetypes,
`catalog_name` is null for all 25 zone groups of
`gagetown_coldlake_Hangar_pre-1960` — and that is the classifier being
correct, not deficient. `_recognize_gem_name` resolves the air loop's NAME
against the catalogue, and a hand-built loop called `Packaged Rooftop Air
Conditioner` resolves to nothing. `classify.py` states why structural
identification cannot substitute:

    the facts a classifier needs here are DESTROYED by the time the coil scan
    runs [...] A real packaged unit and a field-erected built-up DX coil then
    both read as `loop_dx_cooling`, and nothing downstream can tell them
    apart.

So an unresolved group is emitted as `resolved: false` with the descriptive
facts the classifier DID establish, and `family_guess` is carried under that
name rather than promoted to `system`. A recipe naming a catalogue system the
source model is not would build something that silently differs from the
original — the worst failure available to a tool whose output looks
authoritative.
"""

from __future__ import annotations

import json

from btap._compat import opt
from btap.modeling.hvac import build_record, catalog, classify
from btap.stock import source_plants

# Facts worth carrying into a recipe for an UNRESOLVED group: enough for a
# human to pick a catalogue system, without pretending one was identified.
_DESCRIPTIVE = (
    'family_guess', 'heated', 'cooled', 'heating_energy_types',
    'cooling_energy_types', 'terminal_type', 'zonal_units',
    'loop_dx_cooling', 'packaged_unitary', 'heat_pump',
    'system_outdoor_air_method', 'dcv', 'ventilation_sized',
    # The loop coil's MEDIUM. `heating_energy_types` is the fuel resolved
    # through the plant, so it cannot tell a hydronic coil on a gas
    # boiler from a gas burner — the identifier's primary error.
    'supply_heating_media',
    # Two catalogue rows can differ ONLY by heat recovery, so without this the
    # signature cannot separate them and the scorer picks by tie-break (#214).
    'loop_heat_recovery',
    # Whether the AIR HANDLER cools hydronically. `loop_dx_cooling` alone made
    # the scorer call a chilled-water air handler zonally cooled and object
    # that its loop has no cooling coil (#221). Supply-scoped, because the
    # unscoped `loop_hydronic_cooling` is also set by terminal coils.
    'loop_hydronic_cooling_supply',
    # Electric or hydronic. `zonal_units` carries the KIND only, so a gas PSZ
    # with ELECTRIC baseboards scored rows whose hot-water baseboards need a
    # boiler the building has not got (#221). The zone-equipment counterpart
    # of `supply_heating_media`.
    'baseboard_media',
    # Whether a heat pump heats the group's hot water. `heat_pump` alone is
    # also set by a DX heat-pump coil on the air loop, which handed a
    # heat-pump hot-water row to a boiler building (Fable, review of #252).
    'hydronic_heat_pump',
    # Whether the loop RUNS on 100% outdoor air (#259). Two catalogue rows
    # differ only by this (`psz-gas-perzone` and `psz-gas-100oa-perzone`).
    'loop_full_outdoor_air',
    'connected_source_plants',
)


def _descriptive(group):
    """The facts an unresolved group is described, and grouped, by.

    `has_air_loop` is DERIVED here from classify's `air_loop` name (#220).
    The recipe already lists the loops beside `descriptive`, but the
    identifier reads `descriptive` alone, so it could not see that a group of
    PTACs had no air loop and handed it a row that builds a make-up air unit.
    It is part of the signature, so a looped and a loopless group never merge.
    """
    facts = {name: group[name] for name in _DESCRIPTIVE if name in group}
    if 'air_loop' in group:
        facts['has_air_loop'] = group['air_loop'] is not None
    return facts


def _hashable(value):
    """A value usable as a dict key — the descriptive facts include lists."""
    if isinstance(value, list):
        return tuple(_hashable(item) for item in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _hashable(v)) for k, v in value.items()))
    return value


def _record_of(model, group):
    """The build record on ``group``'s air loop, when it agrees with the
    loop's name; otherwise None (#240).

    The record names the system the CALLER built — a composite, not the part
    its loops are named after — with the overrides and plants that call
    carried. It is trusted only while the name still resolves to that system
    or one of its parts: a loop renamed to another row, or a record naming a
    row this catalogue no longer has, is identified by its name alone.
    """
    name = group.get('air_loop')
    if not name:
        return None
    air_loop = opt(model.getAirLoopHVACByName(name))
    record = build_record.read(air_loop) if air_loop is not None else None
    if record is None:
        return None
    try:
        row = catalog.resolve(record['system'])
    except ValueError:
        return None
    named = {row['id'], *(part['id'] for part in row.get('parts') or [])}
    return record if group.get('catalog_name') in named else None


def hvac_section(model, audit=None):
    """The recipe's HVAC section, from `characterize`.

    :returns: ``{'zone_groups': [...], 'plants': [...], 'from': {...}}``

    The audit is PASSED THROUGH, not merely accepted. `characterize` discloses
    input defects that only it can see — a supply-air setpoint that derives
    from itself (#200) is the one that prompted this — and dropping the audit
    here made that guard silent on the recipe-writer path, which is exactly
    where a reader meets a hand-built archetype. `writer.py` was already
    threading the audit this far; this function was the break.
    """
    facts = classify.characterize(model, audit=audit)
    raw = facts.get('zone_groups', [])
    connections = source_plants.SourceConnections(model)
    for group in raw:
        evidence = connections.describe(group.get('zones', []))
        if evidence is not None:
            group['connected_source_plants'] = evidence

    # COLLAPSED BY SIGNATURE, per phylroy's constraint that the recipe be
    # generic rather than exhaustive. Measured on `Office_pre-1960`: 47 zone
    # groups reduce to 10 distinct descriptions — 15 unconditioned, 15 gas
    # baseboard, 8 unit heater, and seven singletons — so emitting all 47
    # repeats the same dictionary 4.7 times over on average and describes
    # nothing the 10 do not.
    #
    # A group whose loop carries a build record is keyed by the CALL that
    # built it (#240): its system, overrides, plants and call token. Two
    # calls are two entries, so ten `per_zone` loops stay one entry built
    # per zone, and two shared units stay two units rather than one.
    buckets, order = {}, []
    for group in raw:
        catalog_name = group.get('catalog_name')
        record = _record_of(model, group) if catalog_name is not None else None
        if record is not None:
            key = ('recorded', record['system'],
                   json.dumps(record.get('config'), sort_keys=True),
                   json.dumps(record.get('plants') or {}, sort_keys=True),
                   record.get('call'))
        elif catalog_name is not None:
            key = ('resolved', catalog_name, group.get('family'))
        else:
            key = ('unresolved', tuple(
                (name, source_plants.signature(value)
                 if name == 'connected_source_plants' else _hashable(value))
                for name, value in _descriptive(group).items()))
        if key not in buckets:
            buckets[key] = {'groups': [], 'first': group, 'record': record}
            order.append(key)
        buckets[key]['groups'].append(group)

    groups, unresolved, by_name = [], 0, 0
    for key in order:
        bucket = buckets[key]
        members, first = bucket['groups'], bucket['first']
        zones, air_loops = [], []
        for member in members:
            zones += member.get('zones', [])
            if member.get('air_loop'):
                air_loops.append(member['air_loop'])
        entry = {
            'resolved': key[0] != 'unresolved',
            'zone_groups': len(members),
            'zones': sorted(set(zones)),
            'air_loops': sorted(set(air_loops)),
        }
        if key[0] == 'recorded':
            record = bucket['record']
            entry['system'] = record['system']
            entry['family'] = catalog.resolve(record['system'])['family']
            entry['identified_by'] = 'build record'
            entry['config'] = record.get('config')
            if record.get('unrecordable'):
                entry['unrecordable'] = record['unrecordable']
            if record.get('plants'):
                entry['plants'] = record['plants']
        elif key[0] == 'resolved':
            entry['system'] = first.get('catalog_name')
            entry['family'] = first.get('family')
            entry['identified_by'] = 'air loop name'
            by_name += len(members)
        else:
            unresolved += len(members)
            entry['descriptive'] = _descriptive(first)
            if 'connected_source_plants' in first:
                entry['descriptive']['connected_source_plants'] = source_plants.merge(
                    [member['connected_source_plants'] for member in members])
            entry['evidence'] = first.get('evidence', [])[:6]
            entry['note'] = (
                'no catalogue system identified — the air loop name does not '
                'resolve to one, and structural identification would be a '
                'guess. family_guess is a GUESS and is reported as one; a '
                'reader must choose the system.')
        groups.append(entry)

    section = {
        'zone_groups': groups,
        'plants': facts.get('plants', []),
        'purchased_energy': facts.get('purchased_energy'),
        'from': {
            'built_by_gem': facts.get('built_by_gem'),
            'zone_groups': len(raw),
            'distinct_descriptions': len(groups),
            'resolved': len(raw) - unresolved,
            'unresolved': unresolved,
            'identified_by_name_only': by_name,
        },
    }
    if by_name and audit is not None:
        audit.warn('recipe',
                   f'{by_name} zone group(s) are identified by their air loop '
                   'NAME only — the loop carries no record of the build that '
                   'made it, so the recipe cannot say whether it was built as '
                   'part of a composite or with overrides',
                   inputs={'identified_by_name_only': by_name})
    if unresolved and audit is not None:
        audit.warn('recipe',
                   f'{unresolved} of {len(raw)} zone group(s) have NO '
                   'catalogue system identified — the recipe reports them as '
                   'unresolved rather than naming a system the model is not',
                   inputs={'unresolved': unresolved,
                           'resolved': len(groups) - unresolved})
    return section
