"""#261 step 4 — the real NECB selector on topology x plant pairs.

A PAIR is a catalogue row with one or both of its named plants replaced by
another plants.json template of the same loop kind (`plant_pair_support`
says exactly how one is authored and built). Decision 3 of #261 lets an
unrecorded pair derive its NECB reference from facts; this file is the guard
that decision names. It replaces the withdrawn "same energy type and
heat-pump status" check, which an electric water-loop WSHP and an electric
ground-source WSHP both pass while `_heat_pump_redirects` sends them down
different branches.

`tests/fixtures/plant_pair_selection.json` is GENERATED (`plant_pair_support
assemble`) from the real selector's candidate records and the HAND-AUTHORED
`tests/fixtures/plant_pair_adjudications.json`; a test checks the committed
file is exactly that assembly. What it holds, and what each test holds it to:

- the ENUMERATION: every pair, each SUPPORTED, MAPPED to the shipped row
  whose configuration it reproduces, WITHHELD, or REFUSED with a stable
  reason class (what #261 step 5 must refuse);
- per adjudicated outcome CLASS: the records, per edition, per scenario and
  naming pass — assignments WITH multiplicity (D-101), the config and
  articles the selector wrote, the D-108 inference flag, every warning, `ahj`
  citation and D-52 entry as ``[level, ruling, ahj, article, count]``, the
  conditional AHJ ids — and its ADJUDICATION, part by part, each with a
  `basis`: `code` where the quoted NECB text decides it, `tool` where it is a
  disclosed interim choice, a mode limitation or a registered substitution;
- WITHHELD classes: records the Code contradicts (F-1, F-2) or leaves
  undecided (U-1). Their records are kept only as `unadjudicated_records`
  and their outcome hash is a TRIPWIRE: if a withheld pair's selection
  changes, a test fails saying it needs adjudication, not a re-pin;
- the open findings each SHIPPED row exhibits (`shipped_findings`), so a
  mapped pair onto such a row is marked with the finding, never offered as
  adjudicated (the D-58 golden is not edited);
- explicit `proposed_annual` fixtures for the 8.4.x.13.(2)(g) election.

A MAPPED pair inherits nothing by name: its build signature must equal the
row's, and under FULL_PLANT_PAIRS its records are recomputed and compared
with that row's D-58 golden entry (Astra: equal outputs from two new
implementations are not independent correctness — the golden is the
independent side here, and it is never regenerated from Python).

The D-58 golden carries only the assignment keys, so a shipped row's config,
articles and conditions are NOT compared with it: nothing adjudicated them,
and pinning them from Python would be exactly the re-pin this file forbids.
What a shipped row's full records ARE checked for is the open findings.

Default run: one pair per adjudicated class and per withheld class, one
refusal per reason class, the elections, and the D-58 check on each base row
those pairs use plus every row a mapped pair stands for. FULL_PLANT_PAIRS=1 (the
dispatch-only `parity-scenarios` CI job) runs every pair and every row.
"""

from __future__ import annotations

import json
import os
import re
import unittest

from tests.necb import plant_pair_support as support
from tests.necb.reference_matrix_support import CODES, GOLDEN, SCENARIOS
from tests.support import REPO_ROOT, needs_sdk

FULL = bool(os.environ.get('FULL_PLANT_PAIRS'))
PINNED = json.loads(support.PINNED.read_text(encoding='utf-8'))
GOLDEN_ROWS = {r['id']: r for r in json.loads(GOLDEN.read_text(encoding='utf-8'))}
KEYS = [f'{p}_{s}' for p in support.PASSES for s in SCENARIOS]

#: What to do when the pair set moves. Said in full because this is a
#: CATALOGUE gate: a new plant-bearing row or a new plants.json template
#: fails here first (documented in src/btap/modeling/CLAUDE.md).
PAIR_SET_MOVED = (
    'the topology x plant pair set moved (new or removed: {diff}). To fix: '
    '(1) PYTHONPATH=/usr/local/openstudio-3.11.0/Python:src:. python3 -m '
    'tests.necb.plant_pair_support enumerate --out /tmp/c.json --jobs 8; '
    '(2) adjudicate every NEW outcome class against the NECB 2020 and 2025 text '
    '(codes MCP) in tests/fixtures/plant_pair_adjudications.json, under "classes" '
    'with each part\'s basis, or under "withheld" with its finding; (3) python3 -m '
    'tests.necb.plant_pair_support assemble --candidates /tmp/c.json. Never adopt '
    "the selector's output as its own adjudication.")


def _slug(text):
    return re.sub(r'[^0-9a-zA-Z]+', '_', text).strip('_').lower()


def _first_per(mapping, key=lambda v: v):
    seen, out = set(), []
    for pid, value in mapping.items():
        if key(value) not in seen:
            seen.add(key(value))
            out.append(pid)
    return out


def default_pairs():
    """The first pinned pair of every adjudicated class, in pinned order."""
    return _first_per(PINNED['supported'])


def default_withheld():
    """The first pair of every WITHHELD class."""
    return _first_per(PINNED['withheld'])


def default_refusals():
    return _first_per(PINNED['refused'], key=lambda v: v['reason_class'])


def _pairs_by_id():
    return {p['id']: p for p in support.enumerate_pairs()}


_CACHE = {}


def _pairs_by_id_cached():
    """`_pairs_by_id()` once per worker: the novel-pair chunks would otherwise
    re-enumerate every pair once per chunk."""
    if 'pairs' not in _CACHE:
        _CACHE['pairs'] = _pairs_by_id()
    return _CACHE['pairs']


def _shipped_signatures():
    if 'shipped' not in _CACHE:
        _CACHE['shipped'] = support.shipped_signatures()
    return _CACHE['shipped']


#: Novel pairs per generated test (#304): the FULL lane looped over all of
#: them inside ONE test, pinning it to a single xdist worker on the 36-vCPU
#: runner. Each pair stays its own subTest.
NOVEL_CHUNK = 40
NOVEL_UNDER_TEST = (list(PINNED['supported']) + list(PINNED['withheld']) if FULL
                    else default_pairs() + default_withheld())
NOVEL_CHUNKS = [NOVEL_UNDER_TEST[i:i + NOVEL_CHUNK]
                for i in range(0, len(NOVEL_UNDER_TEST), NOVEL_CHUNK)]


def _zone_hvac(model):
    """What a teardown would change: every zone's equipment and air loops."""
    return sorted(
        (z.nameString(), sorted(e.iddObjectType().valueName() for e in z.equipment()),
         [loop.nameString() for loop in z.airLoopHVACs()])
        for z in model.getThermalZones())


class TestTheEnumerationIsPinned(unittest.TestCase):
    """No SDK: the catalogue loader, plants.json and the two fixtures."""

    def test_every_enumerated_pair_is_pinned_exactly_once(self):
        enumerated = [p['id'] for p in support.enumerate_pairs()]
        self.assertEqual(len(enumerated), len(set(enumerated)))
        pinned = (list(PINNED['supported']) + list(PINNED['mapped'])
                  + list(PINNED['withheld']) + list(PINNED['refused']))
        self.assertEqual(len(pinned), len(set(pinned)), 'a pair is pinned twice')
        diff = sorted(set(enumerated) ^ set(pinned))
        self.assertEqual([], diff, PAIR_SET_MOVED.format(diff=diff[:6]))

    def test_the_fixture_is_the_assembly_of_the_adjudications(self):
        # The fixture is generated: candidates (its own records) + the
        # hand-authored adjudications must reproduce it byte for byte, so no
        # adjudication text, basis, finding marker or refusal key in it can
        # have been edited by hand.
        assembled = support.dump(support.assemble(
            support.extract_candidates(PINNED), support.load_adjudications()))
        self.assertEqual(support.PINNED.read_text(encoding='utf-8'), assembled,
                         'plant_pair_selection.json is not the assembly of '
                         'plant_pair_adjudications.json: edit the adjudications and '
                         'run `python -m tests.necb.plant_pair_support assemble`')

    def test_every_adjudication_part_states_its_basis(self):
        for cid, cls in PINNED['classes'].items():
            with self.subTest(outcome_class=cid):
                self.assertEqual(sorted(CODES), sorted(cls['records']))
                for code in CODES:
                    self.assertEqual(sorted(KEYS), sorted(cls['records'][code]))
                self.assertTrue(cls['adjudication'])
                for part in cls['adjudication']:
                    self.assertIn(part['basis'], ('code', 'tool'))
                    self.assertTrue(part['reasoning'].strip())
                    for code in CODES:
                        self.assertTrue(part[code], f"{cid}: {part['aspect']} quotes nothing")
                        for item in part[code]:
                            self.assertTrue(item['article'] and item['text'])
                    if part['basis'] == 'tool':
                        self.assertTrue(part.get('rulings') or part.get('ahj'),
                                        f"{cid}: tool behaviour {part['aspect']!r} names "
                                        'no ruling or AHJ entry')

    def test_a_pinned_class_exhibits_no_open_finding(self):
        for cid, cls in PINNED['classes'].items():
            with self.subTest(outcome_class=cid):
                self.assertEqual([], support.findings_of(cls['records']))
        for outcome, cls in PINNED['withheld_classes'].items():
            with self.subTest(withheld=outcome):
                self.assertIn(cls['finding'], support.findings_of(cls['unadjudicated_records']))
                self.assertEqual(outcome, support.outcome_key(cls['unadjudicated_records']))

    def test_no_pinned_necb2025_record_cites_a_2020_article(self):
        """#266: a hardcoded '8.4.4.9.(4)' cited the 2020 sentence on every
        necb2025 run. The live test holds the selector to these records, so a
        2020 number here would be pinned as adjudicated. In NECB 2025 the
        HVAC requirements are Subsection 8.4.5; 8.4.4 is the archetype path."""
        import re
        found = []
        for cid, cls in PINNED['classes'].items():
            text = json.dumps(cls['records'].get('necb2025', {}))
            for match in sorted(set(re.findall(r'8\.4\.4\.\d+[^"]*', text))):
                found.append(f'{cid}: {match}')
        self.assertEqual([], found)

    def test_a_pinned_class_hash_is_its_records(self):
        for cid, cls in PINNED['classes'].items():
            with self.subTest(outcome_class=cid):
                self.assertEqual(cls['outcome'], support.outcome_key(cls['records']))

    def test_a_mapped_pair_builds_exactly_the_row_it_names(self):
        # By configuration, never by name: the pair's build signature under
        # the real loader must equal the shipped row's. A row carrying an open
        # finding passes that finding to the pair, so it is never offered as
        # adjudicated.
        shipped = support.shipped_signatures()
        pairs = _pairs_by_id()
        for pid, entry in PINNED['mapped'].items():
            with self.subTest(pair=pid):
                with support.catalogue(support.document_with(pairs[pid])):
                    signature = support.build_signature(pairs[pid]['base'])
                self.assertIn(entry['row'], shipped.get(signature, []))
                self.assertEqual(PINNED['shipped_findings'].get(entry['row'], []),
                                 entry['findings'])

    def check_novel_pairs(self, chunk):
        """No novel pair reproduces a shipped row (generated, one test per
        chunk of NOVEL_UNDER_TEST: see `_add_novel_chunks`)."""
        shipped = _shipped_signatures()
        pairs = _pairs_by_id_cached()
        for pid in chunk:
            with self.subTest(pair=pid):
                with support.catalogue(support.document_with(pairs[pid])):
                    signature = support.build_signature(pairs[pid]['base'])
                self.assertNotIn(signature, shipped)

    def test_the_findings_are_stated(self):
        for fid, finding in PINNED['findings'].items():
            with self.subTest(finding=fid):
                self.assertTrue(finding['kind'] and finding['summary'])
                self.assertIn(fid, support.FINDING_WITNESSES)

    def test_every_election_fixture_is_adjudicated(self):
        for name, entry in PINNED['elections'].items():
            with self.subTest(election=name):
                self.assertIn(entry['pair'], PINNED['supported'])
                for part in entry['adjudication']:
                    self.assertIn(part['basis'], ('code', 'tool'))
                    self.assertTrue(part['reasoning'].strip())

    def test_the_default_subset_covers_every_class(self):
        self.assertEqual(sorted(PINNED['classes']),
                         sorted({PINNED['supported'][p] for p in default_pairs()}))
        self.assertEqual(sorted(PINNED['withheld_classes']),
                         sorted({PINNED['withheld'][p] for p in default_withheld()}))

    def test_the_full_lane_is_wired_into_ci(self):
        lines = (REPO_ROOT / '.github' / 'workflows' / 'test.yml').read_text(
            encoding='utf-8').splitlines()
        wired = [i for i, line in enumerate(lines) if 'FULL_PLANT_PAIRS=1' in line
                 and not line.lstrip().startswith('#')
                 and any('tests/necb/test_plant_pair_selection.py' in later
                         for later in lines[i:i + 4])]
        self.assertTrue(wired, 'the FULL plant-pair lane has no CI executor in test.yml')
        # It runs even when an earlier step of its job failed: without
        # `if: always()`, a red frozen-scenarios step skipped it silently.
        step = max(j for j in range(wired[0]) if lines[j].lstrip().startswith('- name:'))
        self.assertIn('if: always()', [line.strip() for line in lines[step:wired[0]]],
                      f'the FULL plant-pair step ({lines[step].strip()}) must run if: always()')


@needs_sdk
class TestPlantPairSelection(unittest.TestCase):
    """The REAL selector on each built pair, per edition."""

    @classmethod
    def setUpClass(cls):
        cls.pairs = _pairs_by_id()

    def _records(self, pid):
        pair = self.pairs[pid]
        with support.catalogue(support.document_with(pair)):
            records = support.selection_records(pair['base'])
        self.assertPartition(pid, records)
        return records

    def check_pair(self, pid):
        cid = PINNED['supported'][pid]
        expected = PINNED['classes'][cid]['records']
        actual = support.public(self._records(pid))
        for code in CODES:
            for key in KEYS:
                self.assertEqual(
                    expected[code][key], actual[code][key],
                    f'{pid} / {code} / {key}: the reference selection moved from the '
                    f'adjudicated record of {cid}. Re-adjudicate against the Code; do NOT '
                    're-pin from Python')

    def check_withheld(self, pid):
        """The TRIPWIRE: a withheld pair's selection must still be exactly the
        unadjudicated outcome its class was withheld on."""
        outcome = PINNED['withheld'][pid]
        finding = PINNED['withheld_classes'][outcome]['finding']
        records = self._records(pid)
        self.assertEqual(
            outcome, support.outcome_key(records),
            f'{pid}: withheld class {outcome} (finding {finding}) CHANGED. Its records '
            'were never adjudicated, so the change needs ADJUDICATION against the Code '
            '(does it resolve the finding, or move it?) — NOT a re-pin of the new output')

    def assertPartition(self, pid, records):
        # D-101, as the D-58 matrix asserts it: the assignments partition the
        # retained conditioned blocks, each covered once.
        for code, by_key in records.items():
            for key, record in by_key.items():
                covered, conditioned = record['_covered'], record['_conditioned']
                self.assertEqual(sorted(conditioned), sorted(covered),
                                 f'{pid} / {code} / {key}: blocks not partitioned')
                self.assertEqual(len(set(covered)), len(covered),
                                 f'{pid} / {code} / {key}: a block served twice')

    def check_mapped(self, pid):
        entry = PINNED['mapped'][pid]
        records = self._records(pid)
        self.assertGolden(pid, entry['row'], records)
        self.assertEqual(entry['findings'], support.findings_of(support.public(records)),
                         f"{pid} maps to {entry['row']!r}: its open findings moved")

    def assertGolden(self, label, row_id, records):
        golden = GOLDEN_ROWS[row_id]
        view = support.golden_view(records)
        for code in CODES:
            for key in KEYS:
                self.assertEqual(
                    [{k: a.get(k) for k in support.ASSIGNMENT_KEYS} for a in golden[key]],
                    view[code][key],
                    f'{label} / {code} / {key}: differs from the D-58 golden for {row_id!r}')

    def check_row(self, row_id):
        records = support.selection_records(row_id)
        self.assertPartition(row_id, records)
        self.assertGolden(row_id, row_id, records)
        self.assertEqual(
            PINNED['shipped_findings'].get(row_id, []), support.findings_of(support.public(records)),
            f'{row_id}: the open findings this shipped row exhibits moved; re-adjudicate, '
            'then re-assemble the fixture')

    def check_refusal(self, pid):
        """Refused at catalogue load, or by the builder BEFORE teardown: a
        model already carrying HVAC is left exactly as it was. The reason is
        held to its stable first clause (and plant id where the message names
        one), not to its full wording."""
        import btap.modeling as modeling
        from tests.necb.hvac_helpers import load_fixture, sorted_zones

        entry = PINNED['refused'][pid]
        reason = PINNED['refusal_classes'][entry['reason_class']]
        pair = self.pairs[pid]
        model = load_fixture()
        zones = sorted_zones(model)
        modeling.build_system(model, 'bb-elecbb', zones)
        before = (_zone_hvac(model), len(model.getPlantLoops()), len(model.getAirLoopHVACs()))
        with self.assertRaises((ValueError, RuntimeError)) as caught:
            with support.catalogue(support.document_with(pair)):
                modeling.build_system(model, pair['base'], zones, remove_existing=True)
        message = str(caught.exception)
        self.assertIn(reason['match'], message, f"{pid}: not refused for {entry['reason_class']}")
        if reason['names_plant']:
            self.assertTrue(any(p in message for p in entry['plants']),
                            f'{pid}: the refusal does not name the plant')
        self.assertEqual(before, (_zone_hvac(model), len(model.getPlantLoops()),
                                  len(model.getAirLoopHVACs())),
                         f'{pid}: the refusal came after the model was changed')

    def check_election(self, name):
        entry = PINNED['elections'][name]
        pair = self.pairs[entry['pair']]
        with support.catalogue(support.document_with(pair)):
            actual = support.election_records(pair['base'], entry['proposed_annual'],
                                              scenario=entry['scenario'])
        self.assertEqual(entry['records'], json.loads(json.dumps(actual)),
                         f'{name}: the 8.4.x.13.(2)(g) election moved from the adjudicated record')


def _golden_rows_under_test():
    if FULL:
        from btap.modeling.hvac import catalog
        return [r['id'] for r in catalog.rows()]
    pairs = _pairs_by_id()
    out = []
    for pid in default_pairs():
        if pairs[pid]['base'] not in out:
            out.append(pairs[pid]['base'])
    # Every row a mapped pair stands for, so a finding marker dropped from
    # the fixture (row and pairs together) still fails in the default lane.
    for row in list(PINNED['shipped_findings']) + [e['row'] for e in PINNED['mapped'].values()]:
        if row not in out:
            out.append(row)
    return out


def _add_novel_chunks():
    for index, chunk in enumerate(NOVEL_CHUNKS):
        def test(self, chunk=chunk):
            self.check_novel_pairs(chunk)
        test.__name__ = f'test_a_novel_pair_reproduces_no_shipped_row__{index:03d}'
        setattr(TestTheEnumerationIsPinned, test.__name__, test)


def _add_tests():
    def add(prefix, items, method):
        for index, item in enumerate(items):
            def test(self, item=item):
                getattr(self, method)(item)
            test.__name__ = f'test_{prefix}__{index:04d}_{_slug(item)[:80]}'
            setattr(TestPlantPairSelection, test.__name__, test)

    add('pair_matches_its_adjudicated_class',
        list(PINNED['supported']) if FULL else default_pairs(), 'check_pair')
    add('withheld_pair_is_unchanged',
        list(PINNED['withheld']) if FULL else default_withheld(), 'check_withheld')
    add('refused_pair_is_refused_before_teardown',
        list(PINNED['refused']) if FULL else default_refusals(), 'check_refusal')
    add('shipped_row_matches_the_d58_golden', _golden_rows_under_test(), 'check_row')
    add('annual_election_matches_its_adjudication', sorted(PINNED['elections']), 'check_election')
    if FULL:
        add('mapped_pair_matches_its_rows_d58_golden', list(PINNED['mapped']), 'check_mapped')


_add_tests()
_add_novel_chunks()


class TestTheNovelChunksCoverEveryPairOnce(unittest.TestCase):
    """Splitting must not change what is asserted (#304)."""

    def test_the_chunks_are_the_list(self):
        self.assertTrue(NOVEL_UNDER_TEST)
        self.assertEqual(NOVEL_UNDER_TEST, [p for c in NOVEL_CHUNKS for p in c])
        made = [m for m in vars(TestTheEnumerationIsPinned)
                if m.startswith('test_a_novel_pair_reproduces_no_shipped_row__')]
        self.assertEqual(len(NOVEL_CHUNKS), len(made))
