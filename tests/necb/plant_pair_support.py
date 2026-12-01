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

The fixture is GENERATED, never hand-edited. Two steps, from the repo root:

    PYTHONPATH=/usr/local/openstudio-3.11.0/Python:src:. \\
        python3 -m tests.necb.plant_pair_support enumerate --out /tmp/c.json --jobs 8
    PYTHONPATH=src:. python3 -m tests.necb.plant_pair_support assemble --candidates /tmp/c.json

`enumerate` writes the CANDIDATE records (real selector, no EnergyPlus;
about 18 minutes at 8 jobs). `assemble` joins them with the HAND-AUTHORED
`tests/fixtures/plant_pair_adjudications.json` — per outcome class its
articles, quoted text, reasoning and whether each part is the Code's or the
tool's — and refuses an outcome nobody adjudicated. `assemble --check`
(no `--candidates`) re-assembles from the committed fixture's own records,
which is what the test runs. A candidate record is never its own
adjudication.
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
META_KEYS = plants.META_KEYS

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
    return plants.plants()[plant_id]['config'].get('hw_source') in plants.HEAT_PUMP_SOURCES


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


def build_signature(row_id):
    """What the CURRENTLY LOADED catalogue builds for `row_id`, names and
    descriptions removed and plant defaults filled — a composite as each
    part's effective merged config. Equal signatures build the same system.
    `plants.effective` is the product's own copy of this notion, which
    `build_system(..., hw_plant=, chw_plant=)` uses to say whether a chosen
    combination reproduces a shipped row (#261 step 5)."""
    by_id = {r['id']: r for r in catalog.rows()}
    row = by_id[row_id]
    effective = plants.effective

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


# ---- open findings: how each shows itself in a set of records ----------------

def _assignments(records):
    return [a for by_key in records.values() for rec in by_key.values()
            for a in rec['assignments']]


def _f1_wrong_edition_citation(records):
    """F-1: a 2020 article number (8.4.4.x) cited on a necb2025 run."""
    return any(c[3] and c[3].startswith('8.4.4.')
               for rec in records['necb2025'].values() for c in rec['conditions'])


def _is_purchased_surrogate(assignment):
    config = assignment['config'] or {}
    return ('purchased_cooling_reference_cop' in config
            or config.get('boiler_part_load_curve_class') == 'modulating')


def _replaces_purchased(assignment):
    """D-114 (1): the copied block carries the Article 8.4.x.6 replacement of
    its purchased supply."""
    config = assignment['config'] or {}
    return bool(config.get('purchased_heating_plant')
                or config.get('purchased_cooling_plant'))


def _f2_copy_beside_purchased(records):
    """F-2: the residential block is copied WITHOUT the 8.4.x.6 replacement of
    its purchased supply while the same proposed's purchased energy is
    represented by an 8.4.x.6 surrogate elsewhere. D-114 keeps the copy and
    replaces the supply, so a copy that carries the replacement is not the
    finding; one that does not is the defect coming back."""
    for by_key in records.values():
        purchased = any(_is_purchased_surrogate(a)
                        for rec in by_key.values() for a in rec['assignments'])
        bare_copy = any(a['action'] == 'copy_proposed' and not _replaces_purchased(a)
                        for key in ('catalog_residential', 'scrubbed_residential')
                        for a in by_key[key]['assignments'])
        if purchased and bare_copy:
            return True
    return False


def _u1_dx_purchased_cooling(records):
    """U-1: 8.4.x.6.(2)'s chiller keys on a reference that cools with DX."""
    return any(a['system'] in (1, 3, 4, 'hp')
               and 'purchased_cooling_reference_cop' in (a['config'] or {})
               for a in _assignments(records))


FINDING_WITNESSES = {
    'F-1': _f1_wrong_edition_citation,
    'F-2': _f2_copy_beside_purchased,
    'U-1': _u1_dx_purchased_cooling,
}


def findings_of(records):
    """The open findings `records` (public form) exhibit, sorted."""
    return sorted(f for f, witness in FINDING_WITNESSES.items() if witness(records))


# ---- candidates: what the real selector says, before adjudication ------------

def _row_findings(row_id):
    return row_id, findings_of(public(selection_records(row_id)))


def _election(item):
    name, pid, annual, scenario = item
    pair = {p['id']: p for p in enumerate_pairs()}[pid]
    with catalogue(document_with(pair)):
        return name, json.loads(json.dumps(
            election_records(pair['base'], annual, scenario=scenario)))


def _progress(iterable, total, start, label):
    import time
    for i, item in enumerate(iterable):
        if i % 100 == 0:
            print(f'{label} {i}/{total} {time.time() - start:.0f}s', flush=True)
        yield item


def candidates(jobs=1, limit=None, adjudications=None):
    """The CANDIDATE records: every pair evaluated, every outcome's records,
    the open findings each shipped row's own records exhibit, and each
    election fixture's records. Nothing here is adjudicated."""
    import time
    adjudications = adjudications or load_adjudications()
    shipped = shipped_signatures()
    pairs = enumerate_pairs()[:limit]
    rows = [r['id'] for r in catalog.rows()]
    elections = [(name, e['pair'], e['proposed_annual'], e['scenario'])
                 for name, e in adjudications['elections'].items()]
    start = time.time()
    if jobs > 1:
        import multiprocessing
        with multiprocessing.get_context('spawn').Pool(jobs) as pool:
            results = list(_progress(pool.imap(evaluate, pairs, chunksize=4),
                                     len(pairs), start, 'pairs'))
            row_findings = dict(pool.imap(_row_findings, rows, chunksize=2))
            election = dict(pool.imap(_election, elections))
    else:
        results = list(_progress(map(evaluate, pairs), len(pairs), start, 'pairs'))
        row_findings = dict(map(_row_findings, rows))
        election = dict(map(_election, elections))
    out = {'pairs': [], 'outcomes': {},
           'shipped_findings': {r: f for r, f in row_findings.items() if f},
           'elections': election}
    for pair, (status, payload) in zip(pairs, results):
        entry = {'id': pair['id'], 'status': status,
                 'plants': sorted(pair['substitution'].values())}
        if status == 'refused':
            entry['reason'] = payload
        else:
            entry['same_as'] = shipped.get(payload['signature'], [])
            entry['outcome'] = outcome_key(payload['records'])
            out['outcomes'].setdefault(entry['outcome'], public(payload['records']))
        out['pairs'].append(entry)
    print(f'{len(pairs)} pairs, {len(rows)} rows in {time.time() - start:.0f}s')
    return out


# ---- assembly: candidates + hand-authored adjudications -> the fixture ------

ADJUDICATIONS = FIXTURES / 'plant_pair_adjudications.json'

#: What to do when the candidates hold an outcome the adjudications do not.
NEW_CLASS_REMEDY = (
    'adjudicate it against the NECB 2020 and 2025 text (codes MCP) and add it to '
    'tests/fixtures/plant_pair_adjudications.json under "classes" (each part with '
    'its basis, code or tool) or under "withheld" (with the finding it exhibits), '
    'then re-run `python -m tests.necb.plant_pair_support assemble --candidates '
    "<file>`. Never copy the selector's output in as its own adjudication.")


def load_adjudications():
    return json.loads(ADJUDICATIONS.read_text(encoding='utf-8'))


def _expand_parts(parts, quotes):
    out = []
    for part in parts:
        item = {'aspect': part['aspect'], 'basis': part['basis']}
        for code in CODES:
            item[code] = [quotes[q][code] for q in part['quotes']]
        for key in ('rulings', 'ahj'):
            if part.get(key):
                item[key] = part[key]
        item['reasoning'] = part['reasoning']
        out.append(item)
    return out


def _refusal_class(entry, refusals):
    if 'reason_class' in entry:
        return entry['reason_class']
    reason = entry['reason']
    hits = [rid for rid, r in refusals.items() if r['match'] in reason]
    if len(hits) != 1:
        raise ValueError(f"{entry['id']}: refusal matches {hits or 'no'} reason class: "
                         f'{reason[:200]!r}. Add or narrow a "refusals" entry.')
    rid = hits[0]
    if refusals[rid]['names_plant'] and not any(p in reason for p in entry['plants']):
        raise ValueError(f"{entry['id']}: {rid} should name the refused plant: {reason[:200]!r}")
    return rid


def assemble(cands, adjudications):
    """The fixture, from candidate records and the hand-authored
    adjudications. Refuses an outcome with no adjudication, an adjudication
    no outcome uses, and a class whose records contradict its disposition
    (a pinned class exhibiting an open finding, a withheld one not)."""
    quotes = adjudications['quotes']
    pinned_adj = adjudications['classes']
    withheld_adj = adjudications['withheld']
    findings = adjudications['findings']
    counts, example = {}, {}
    for p in cands['pairs']:
        if p['status'] == 'supported' and not p['same_as']:
            counts[p['outcome']] = counts.get(p['outcome'], 0) + 1
            example.setdefault(p['outcome'], p['id'])
    for outcome in counts:
        if outcome not in pinned_adj and outcome not in withheld_adj:
            raise ValueError(f'new outcome class {outcome} ({counts[outcome]} pairs, e.g. '
                             f'{example[outcome]!r}): {NEW_CLASS_REMEDY}')
    stale = sorted(o for o in set(pinned_adj) | set(withheld_adj) if o not in counts)
    if stale:
        raise ValueError(f'adjudications for outcome classes no pair produces any more: {stale}')
    classes, withheld_classes = {}, {}
    for outcome in sorted(counts, key=lambda o: (-counts[o], o)):
        records = cands['outcomes'][outcome]
        exhibited = findings_of(records)
        if outcome in pinned_adj:
            adj = pinned_adj[outcome]
            if exhibited:
                raise ValueError(f"class {adj['id']} ({outcome}) exhibits open finding(s) "
                                 f'{exhibited}: withhold it instead of pinning it')
            classes[adj['id']] = {
                'outcome': outcome, 'label': adj['label'], 'pairs': counts[outcome],
                'records': records,
                'adjudication': _expand_parts(adj['parts'], quotes)}
        else:
            adj = withheld_adj[outcome]
            if adj['finding'] not in exhibited or adj['finding'] not in findings:
                raise ValueError(f"withheld class {outcome} is filed under {adj['finding']} "
                                 f'but exhibits {exhibited}')
            withheld_classes[outcome] = {
                'finding': adj['finding'], 'note': adj['note'], 'pairs': counts[outcome],
                'unadjudicated_records': records}
    class_of = {c['outcome']: cid for cid, c in classes.items()}
    out = {
        '_comment': adjudications['fixture_comment'],
        'enumeration': adjudications['enumeration'],
        'classes': classes,
        'withheld_classes': withheld_classes,
        'supported': {}, 'withheld': {}, 'mapped': {}, 'refused': {},
        'shipped_findings': dict(sorted(cands['shipped_findings'].items())),
        'findings': findings,
        'refusal_classes': adjudications['refusals'],
        'elections': {},
    }
    for p in cands['pairs']:
        if p['status'] == 'refused':
            out['refused'][p['id']] = {
                'reason_class': _refusal_class(p, adjudications['refusals']),
                'plants': p['plants']}
        elif p['same_as']:
            row = p['same_as'][0]
            out['mapped'][p['id']] = {
                'row': row, 'findings': cands['shipped_findings'].get(row, [])}
        elif p['outcome'] in class_of:
            out['supported'][p['id']] = class_of[p['outcome']]
        else:
            out['withheld'][p['id']] = p['outcome']
    for name, e in adjudications['elections'].items():
        if e['pair'] not in out['supported']:
            raise ValueError(f"election {name!r} runs on {e['pair']!r}, which is not an "
                             'adjudicated supported pair')
        out['elections'][name] = {
            'pair': e['pair'], 'scenario': e['scenario'],
            'proposed_annual': e['proposed_annual'],
            'records': cands['elections'][name],
            'adjudication': _expand_parts(e['parts'], quotes)}
    return out


def extract_candidates(fixture):
    """The candidate records a committed fixture was assembled from, so the
    test can check ``assemble(extract_candidates(f), adjudications) == f``."""
    outcomes = {c['outcome']: c['records'] for c in fixture['classes'].values()}
    outcomes.update({o: c['unadjudicated_records']
                     for o, c in fixture['withheld_classes'].items()})
    by_class = {cid: c['outcome'] for cid, c in fixture['classes'].items()}
    pairs = []
    for pair in enumerate_pairs():
        pid = pair['id']
        entry = {'id': pid, 'plants': sorted(pair['substitution'].values())}
        if pid in fixture['refused']:
            entry.update(status='refused', **fixture['refused'][pid])
        elif pid in fixture['mapped']:
            entry.update(status='supported', same_as=[fixture['mapped'][pid]['row']])
        elif pid in fixture['supported']:
            entry.update(status='supported', same_as=[],
                         outcome=by_class[fixture['supported'][pid]])
        elif pid in fixture['withheld']:
            entry.update(status='supported', same_as=[], outcome=fixture['withheld'][pid])
        else:
            raise ValueError(f'{pid} is enumerated but not in the fixture')
        pairs.append(entry)
    return {'pairs': pairs, 'outcomes': outcomes,
            'shipped_findings': fixture['shipped_findings'],
            'elections': {n: e['records'] for n, e in fixture['elections'].items()}}


def dump(fixture):
    return json.dumps(fixture, indent=1, ensure_ascii=False) + '\n'


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    enum = sub.add_parser('enumerate', help='write candidate records (SDK, no EnergyPlus)')
    enum.add_argument('--out', required=True)
    enum.add_argument('--limit', type=int)
    enum.add_argument('--jobs', type=int, default=1, help='worker processes (keep <= 8)')
    asm = sub.add_parser('assemble', help='candidates + adjudications -> the fixture')
    asm.add_argument('--candidates', help='an `enumerate` output; default: the committed '
                     "fixture's own, which re-assembles after an adjudication edit")
    asm.add_argument('--check', action='store_true', help='compare, do not write')
    args = parser.parse_args(argv)
    if args.command == 'enumerate':
        Path(args.out).write_text(json.dumps(candidates(args.jobs, args.limit), indent=1),
                                  encoding='utf-8')
        return 0
    if args.candidates:
        cands = json.loads(Path(args.candidates).read_text(encoding='utf-8'))
    else:
        cands = extract_candidates(json.loads(PINNED.read_text(encoding='utf-8')))
    text = dump(assemble(cands, load_adjudications()))
    if args.check:
        same = PINNED.read_text(encoding='utf-8') == text
        print('the fixture is the assembly' if same else 'the fixture differs from the assembly')
        return 0 if same else 1
    PINNED.write_text(text, encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
