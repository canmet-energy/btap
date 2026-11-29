"""Topology x plant pairs: enumeration, building and the real selector (#261 step 4).

A PAIR is a catalogue row with ONE of its named plants (or, where it has
both, both of them) replaced by another template of the same loop kind. It
is authored through the step-3 reference mechanism, not by mutating raw keys
in a model:

- a plain row is re-authored with that loop's identity keys removed and a
  ``hw_plant`` / ``chw_plant`` reference added, so the loader expands it
  exactly as it would expand a row authored that way;
- a composite keeps its rows and re-authors the plant-bearing PART's
  ``config`` with a reference, which the loader expands over the part row as
  the template's default-filled identity.

``hw_controls`` is the only non-identity key a plant touches. It is control
of a heat-pump loop (#261: "control, not identity"), so it travels with a
heat-pump target and is dropped for any other plant, which cannot take it.

The pair row REPLACES its base row in a temporary systems.json loaded
through the real loader, under the base row's id. A build therefore emits
the topology's id exactly as a shipped row does (D-112), and every
catalogue check the loader and the builder's preflight make runs on the pair
unchanged. A pair is SUPPORTED only when the loader accepts it and the
builder builds it on the five-zone fixture; anything else is REFUSED with
the exception's text, recorded as what #261 step 5 must refuse.

`selection_records` is `TestReferenceSelectionMatrix.compute_row` with two
differences, both stated so nobody mistakes it for a second implementation:
it builds each naming pass ONCE and runs the real selector for every code id
on that one characterization (`characterize` reads no code), and it runs the
selector with a real `AuditLog`, so the audit CONDITIONS — warnings and
`ahj` citations — are recorded beside the assignments. Its assignment keys
and its partition evidence are compute_row's; the test proves the two agree
by comparing every catalogue row's own records with the D-58 golden.

Run as a module to write the CANDIDATE records for adjudication:

    PYTHONPATH=/usr/local/openstudio-3.11.0/Python:src:. \\
        python3 -m tests.necb.plant_pair_support --out /tmp/candidates.json

That output is never the pinned fixture: the pinned file adds an
adjudication per outcome class against the Code, and is edited by hand.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import tempfile
from pathlib import Path

from btap.modeling.hvac import catalog, plants
from tests.necb.reference_matrix_support import ASSIGNMENT_KEYS, CODES, SCENARIOS
from tests.support import FIXTURES

PINNED = FIXTURES / 'plant_pair_selection.json'

#: Row keys that NAME or DESCRIBE a row and build nothing. Two rows equal on
#: everything else build the same system, which is what "a pair reproduces an
#: existing row" means — judged by configuration, never by name.
META_KEYS = frozenset({'id', 'legacy_name', 'aliases', 'display', 'comment', 'origin'})

FIELD_OF = {'hot_water': 'hw_plant', 'chilled_water': 'chw_plant'}
PASSES = ('catalog', 'scrubbed')


def raw_document():
    return json.loads(catalog.SYSTEMS_PATH.read_text(encoding='utf-8'))


def _reset_caches():
    catalog._rows = catalog._index = catalog._alias_config = None


@contextlib.contextmanager
def catalogue(document):
    """Load `document` as systems.json for the duration, through the REAL
    loader, and restore the shipped catalogue afterwards."""
    saved = catalog.SYSTEMS_PATH
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'systems.json'
        path.write_text(json.dumps(document), encoding='utf-8')
        catalog.SYSTEMS_PATH = path
        _reset_caches()
        try:
            yield
        finally:
            catalog.SYSTEMS_PATH = saved
            _reset_caches()


def templates_of(loop):
    return sorted(pid for pid, p in plants.plants().items() if p['loop'] == loop)


def _is_heat_pump_template(plant_id):
    return plants.plants()[plant_id]['config'].get('hw_source') == 'awhp'


def _strip_loop(config, loop, target):
    """`config` without `loop`'s identity keys (and without `hw_controls`
    unless the target is a heat-pump plant), plus the reference."""
    flag, keys = plants.IDENTITY[loop]
    out = {k: v for k, v in config.items() if k not in (flag, *keys)}
    if loop == 'hot_water' and not _is_heat_pump_template(target):
        out.pop('hw_controls', None)
    out[FIELD_OF[loop]] = target
    return out


def plant_bearing(row, rows_by_id):
    """``(part index or None, {loop: template id})`` for the one place in
    `row` that builds named plants, or None. A plain row builds its own; a
    composite builds through at most one part (asserted)."""
    if row['family'] != 'composite':
        found = {loop: pid for loop, pid in plants.plant_of(row).items() if pid}
        return (None, found) if found else None
    hits = []
    for index, part in enumerate(row['parts']):
        merged = {**rows_by_id[part['id']], **(part.get('config') or {})}
        found = {loop: pid for loop, pid in plants.plant_of(merged).items() if pid}
        if found:
            hits.append((index, found))
    if len(hits) > 1:
        raise AssertionError(f"{row['id']}: more than one plant-bearing part")
    return hits[0] if hits else None


def pair_id(base, substitution):
    plantsig = '+'.join(f'{loop}={pid}' for loop, pid in sorted(substitution.items()))
    return f'{base}|{plantsig}'


def enumerate_pairs():
    """Every pair, in a stable order, as dicts with ``id``, ``base``,
    ``substitution`` ({loop: target}), ``from`` ({loop: base template}) and
    the authored ``row`` that replaces the base row.

    One loop at a time for every plant a row builds, AND both loops together
    where a row builds both: a single-loop sweep cannot see an interaction
    between the two plants (district hot water beside district chilled
    water is two purchased-energy routes on one block), and the joint set is
    only the cross product of the same templates."""
    raw = raw_document()
    expanded = {r['id']: r for r in catalog.rows()}
    raw_by_id = {r['id']: r for r in raw['systems']}
    out = []
    for row_id, row in expanded.items():
        where = plant_bearing(row, expanded)
        if where is None:
            continue
        part_index, present = where
        options = {loop: [t for t in templates_of(loop) if t != pid]
                   for loop, pid in present.items()}
        substitutions = [{loop: t} for loop in sorted(options) for t in options[loop]]
        if len(present) == 2:
            substitutions += [{'hot_water': h, 'chilled_water': c}
                              for h in options['hot_water'] for c in options['chilled_water']]
        for sub in substitutions:
            authored = copy.deepcopy(raw_by_id[row_id])
            if part_index is None:
                for loop, target in sub.items():
                    authored = _strip_loop(authored, loop, target)
            else:
                part = authored['parts'][part_index]
                config = dict(part.get('config') or {})
                for loop, target in sub.items():
                    config = _strip_loop(config, loop, target)
                part['config'] = config
            out.append({'id': pair_id(row_id, sub), 'base': row_id,
                        'part': part_index, 'from': present,
                        'substitution': sub, 'row': authored})
    return out


def document_with(pair):
    """systems.json with `pair`'s row in place of its base row."""
    raw = raw_document()
    raw['systems'] = [pair['row'] if r['id'] == pair['base'] else r for r in raw['systems']]
    return raw


def _filled(config):
    out = dict(config)
    for flag, keys in plants.IDENTITY.values():
        if out.get(flag):
            for key, value in keys.items():
                out.setdefault(key, value)
    if out.get('hw_controls') is None:
        out.pop('hw_controls', None)
    return out


def build_signature(row_id):
    """What the CURRENTLY LOADED catalogue builds for `row_id`, names and
    descriptions removed and plant defaults filled — a composite as each
    part's effective merged config. Equal signatures build the same system."""
    by_id = {r['id']: r for r in catalog.rows()}
    row = by_id[row_id]

    def effective(config):
        return {k: v for k, v in _filled(config).items() if k not in META_KEYS}

    if row['family'] != 'composite':
        body = effective(row)
    else:
        body = {k: v for k, v in row.items() if k not in META_KEYS | {'parts'}}
        body['parts'] = [
            {'id': p['id'], 'effective': effective({**by_id[p['id']], **(p.get('config') or {})})}
            for p in row['parts']]
    text = json.dumps(body, sort_keys=True, default=str)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def shipped_signatures():
    """``{signature: [row ids]}`` for the shipped catalogue."""
    out = {}
    for row in catalog.rows():
        out.setdefault(build_signature(row['id']), []).append(row['id'])
    return out


# ---- the real selector -------------------------------------------------------

def _audit_conditions(entries, code):
    """The audit CONDITIONS of one selector call, in a form that can be pinned:
    every warning, every entry carrying an `ahj` citation, and every D-52
    entry (which branch of the 8.4.x.13.(2)(g) election ran, including the
    no-annual-data proxy), as ``[level, ruling, ahj, article]`` with a
    count, plus whether the cited
    ids make the run conditional (resolved through `btap.codes.ahj`, which
    also rejects an id that does not govern `code`)."""
    from btap.codes import ahj
    counted = {}
    cited = set()
    for e in entries:
        if (e['level'] != 'warning' and not e.get('ahj')
                and 'D-52' not in (e.get('ruling') or '')):
            continue
        key = (e['level'], e.get('ruling'), e.get('ahj'), e.get('article'))
        counted[key] = counted.get(key, 0) + 1
        for record in ahj.resolve(e.get('ahj'), code=code):
            cited.add((record['id'], record['status']))
    approval = set(ahj.approval_required_statuses())
    conditions = [list(k) + [n] for k, n in sorted(counted.items(), key=lambda kv: json.dumps(kv[0]))]
    return {'conditions': conditions,
            'conditional': sorted(i for i, s in cited if s in approval)}


def selection_records(row_id, codes=CODES, proposed_annual=None, building_extra=None):
    """``{code: {pass_scenario: {...}}}`` for the row the loaded catalogue
    calls `row_id`, built on the five-zone fixture. See the module docstring
    for how this relates to the D-58 matrix's compute_row."""
    import btap.modeling as modeling
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    from tests.necb.hvac_helpers import load_fixture, sorted_zones

    out = {code: {} for code in codes}
    for pass_ in PASSES:
        model = load_fixture()
        zones = sorted_zones(model)
        modeling.build_system(model, row_id, zones)
        if pass_ == 'scrubbed':
            for i, loop in enumerate(model.getAirLoopHVACs()):
                loop.setName(f'Air System {i + 1}')
            for i, loop in enumerate(model.getPlantLoops()):
                loop.setName(f'Plant {i + 1}')
        facts = modeling.characterize(model, audit=None)
        zone_names, conditioned = [], []
        for g in facts['zone_groups']:
            for z in g['zones']:
                if z not in zone_names:
                    zone_names.append(z)
                if (g['heated'] or g['cooled']) and z not in conditioned:
                    conditioned.append(z)
        for label, scenario in SCENARIOS.items():
            info = {'storeys': scenario['storeys'],
                    'zone_types': {z: scenario['type'] for z in zone_names},
                    'winter_design_temp_c': -20, **(building_extra or {})}
            for code in codes:
                audit = AuditLog()
                assignments, covered = [], []
                for a in hvac.select_reference_systems(
                        facts=copy.deepcopy(facts), building=info, code=code,
                        audit=audit, proposed_annual=proposed_annual):
                    assignments.append(
                        {'system': a.reference_system, 'action': str(a.action),
                         'energy_type': a.energy_type, 'catalog': a.catalog_name,
                         'blocks': len(a.zones),
                         # Beyond the D-58 keys: what the selector WROTE into
                         # the build (8.4.x.6 purchased-energy surrogates,
                         # D-89's part-load class, D-39's System 5 heating),
                         # the articles it cited, and the D-108 inference.
                         'config': a.config,
                         'articles': [x for x in a.articles if x is not None],
                         'inferred': bool(a.equipment_class_inferred)})
                    covered.extend(a.zones)
                out[code][f'{pass_}_{label}'] = {
                    'assignments': assignments,
                    **_audit_conditions(audit.entries, code),
                    '_covered': covered, '_conditioned': conditioned}
    return out


def election_records(row_id, proposed_annual, scenario='general_2storey', codes=CODES):
    """``{code: {...}}`` for one explicit `proposed_annual` fixture: the
    assignments, every D-52 entry the 8.4.x.13.(2)(g) election wrote, and the
    conditional ids. Catalog pass, one scenario, no simulation: the annual
    data is the fixture."""
    import btap.modeling as modeling
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    from tests.necb.hvac_helpers import load_fixture, sorted_zones

    model = load_fixture()
    modeling.build_system(model, row_id, sorted_zones(model))
    facts = modeling.characterize(model, audit=None)
    names = sorted({z for g in facts['zone_groups'] for z in g['zones']})
    info = {'storeys': SCENARIOS[scenario]['storeys'],
            'zone_types': {z: SCENARIOS[scenario]['type'] for z in names},
            'winter_design_temp_c': -20}
    out = {}
    for code in codes:
        audit = AuditLog()
        assignments = [
            {'system': a.reference_system, 'action': str(a.action),
             'energy_type': a.energy_type, 'catalog': a.catalog_name, 'blocks': len(a.zones)}
            for a in hvac.select_reference_systems(
                facts=copy.deepcopy(facts), building=info, code=code, audit=audit,
                proposed_annual=copy.deepcopy(proposed_annual))]
        election = [
            {'level': e['level'], 'article': e.get('article'), 'ahj': e.get('ahj'),
             'value': e.get('value'),
             'share': (e.get('inputs') or {}).get('share'),
             'scope_zone_count': (e.get('inputs') or {}).get('scope_zone_count')}
            for e in audit.entries if e.get('ruling') == 'D-52']
        out[code] = {'assignments': assignments, 'election': election,
                     'conditional': _audit_conditions(audit.entries, code)['conditional']}
    return out


def public(records):
    """`records` without the partition evidence, which is checked, not pinned."""
    return {code: {key: {k: v for k, v in rec.items() if not k.startswith('_')}
                   for key, rec in by_key.items()}
            for code, by_key in records.items()}


def golden_view(records):
    """Per code, `records` in the D-58 golden's own keys."""
    return {code: {key: [{k: a[k] for k in ASSIGNMENT_KEYS} for a in rec['assignments']]
                   for key, rec in by_key.items()}
            for code, by_key in records.items()}


def outcome_key(records):
    return hashlib.sha256(json.dumps(public(records), sort_keys=True).encode()).hexdigest()[:12]


def evaluate(pair):
    """``(status, payload)``: ('refused', reason) or ('supported', records).
    A refusal is an exception from the loader or the builder; the model it
    was built on is discarded."""
    try:
        with catalogue(document_with(pair)):
            signature = build_signature(pair['base'])
            records = selection_records(pair['base'])
    except (ValueError, RuntimeError) as exc:
        return 'refused', f'{type(exc).__name__}: {exc}'
    return 'supported', {'signature': signature, 'records': records}


def _progress(iterable, total, start):
    import time
    for i, item in enumerate(iterable):
        if i % 50 == 0:
            print(f'{i}/{total} {time.time() - start:.0f}s', flush=True)
        yield item


def main(argv=None):
    import argparse
    import time
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--out', required=True)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--jobs', type=int, default=1, help='worker processes (keep <= 8)')
    args = parser.parse_args(argv)
    shipped = shipped_signatures()
    pairs = enumerate_pairs()[:args.limit]
    result = {'pairs': []}
    start = time.time()
    if args.jobs > 1:
        import multiprocessing
        with multiprocessing.get_context('spawn').Pool(args.jobs) as pool:
            outcomes = pool.imap(evaluate, pairs, chunksize=4)
            outcomes = list(_progress(outcomes, len(pairs), start))
    else:
        outcomes = list(_progress(map(evaluate, pairs), len(pairs), start))
    for pair, (status, payload) in zip(pairs, outcomes):
        entry = {k: pair[k] for k in ('id', 'base', 'from', 'substitution')}
        entry['status'] = status
        if status == 'refused':
            entry['reason'] = payload
        else:
            entry['same_as'] = shipped.get(payload['signature'], [])
            entry['records'] = public(payload['records'])
            entry['outcome'] = outcome_key(payload['records'])
        result['pairs'].append(entry)
    Path(args.out).write_text(json.dumps(result, indent=1, sort_keys=True), encoding='utf-8')
    print(f'{len(pairs)} pairs in {time.time() - start:.0f}s')


if __name__ == '__main__':
    main()
