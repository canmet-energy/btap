"""#261 step 4 — the real NECB selector on topology x plant pairs.

A PAIR is a catalogue row with one or both of its named plants replaced by
another plants.json template of the same loop kind (`plant_pair_support`
says exactly how one is authored and built). Decision 3 of #261 lets an
unrecorded pair derive its NECB reference from facts; this file is the guard
that decision names. It replaces the withdrawn "same energy type and
heat-pump status" check, which an electric water-loop WSHP and an electric
ground-source WSHP both pass while `_heat_pump_redirects` sends them down
different branches.

What `tests/fixtures/plant_pair_selection.json` pins, and what each test
here holds it to:

- the ENUMERATION itself: every pair, each either SUPPORTED, MAPPED to the
  shipped row whose configuration it reproduces, or REFUSED with the reason
  the loader or the builder gave — the refusals are what #261 step 5 must
  refuse;
- per outcome CLASS (pairs whose records are identical): the records, per
  edition, per scenario and naming pass — the assignments WITH multiplicity
  (one row per assignment, D-101), whether the selection rests on the
  bare-DX inference (D-108), every warning and every `ahj` citation as
  ``[level, ruling, ahj, article, count]``, and the AHJ ids that make a run
  conditional — and the ADJUDICATION of that class against the NECB text
  (article, quoted clause, reasoning). The records were computed by the real
  selector and then checked against the Code, never the other way round;
- WITHHELD classes: those whose records the Code contradicts (F-1, F-2) or
  leaves undecided (U-1). Their records are NOT pinned; what is pinned is the
  finding, and a test fails when it stops reproducing, so a fix or a decision
  cannot leave the class silently unguarded. #261 step 5 must not offer these
  pairs as adjudicated;
- explicit `proposed_annual` fixtures for the 8.4.x.13.(2)(g) auxiliary-fuel
  election, which only a proposed annual run can feed, one per branch.

A MAPPED pair inherits nothing by name. It is mapped only when its build
signature equals the row's (names and descriptions removed, plant defaults
filled), and under FULL_PLANT_PAIRS its records are recomputed and compared
with that row's D-58 golden entry, so a mapping that changed the selection
would fail rather than borrow a result (Astra: equal outputs from two new
implementations are not independent correctness — the golden is the
independent side here, and it is never regenerated from Python).

Default run: one supported pair per outcome class, the election fixtures,
one refused pair per refusal reason, and the D-58 check on every base row
the default pairs use. FULL_PLANT_PAIRS=1 runs every supported pair, every
mapped pair against the golden, every refusal, and every catalogue row.
"""

from __future__ import annotations

import json
import os
import re
import unittest

from tests.necb import plant_pair_support as support
from tests.necb.reference_matrix_support import CODES, GOLDEN, SCENARIOS
from tests.support import needs_sdk

FULL = bool(os.environ.get('FULL_PLANT_PAIRS'))
PINNED = json.loads(support.PINNED.read_text(encoding='utf-8'))
GOLDEN_ROWS = {r['id']: r for r in json.loads(GOLDEN.read_text(encoding='utf-8'))}
KEYS = [f'{p}_{s}' for p in support.PASSES for s in SCENARIOS]


def _slug(text):
    return re.sub(r'[^0-9a-zA-Z]+', '_', text).strip('_').lower()


def default_pairs():
    """The first pinned pair of every class, in pinned order."""
    seen, out = set(), []
    for pid, entry in PINNED['supported'].items():
        if entry['class'] not in seen:
            seen.add(entry['class'])
            out.append(pid)
    return out


def default_refusals():
    seen, out = set(), []
    for pid, entry in PINNED['refused'].items():
        if entry['reason_class'] not in seen:
            seen.add(entry['reason_class'])
            out.append(pid)
    return out


def _pairs_by_id():
    return {p['id']: p for p in support.enumerate_pairs()}


def _zone_hvac(model):
    """What a teardown would change, as text: every zone's equipment."""
    return sorted(
        (z.nameString(), sorted(e.iddObjectType().valueName() for e in z.equipment()),
         [loop.nameString() for loop in z.airLoopHVACs()])
        for z in model.getThermalZones())


class TestTheEnumerationIsPinned(unittest.TestCase):
    """No SDK: the catalogue loader and plants.json only."""

    def test_every_enumerated_pair_is_pinned_exactly_once(self):
        enumerated = [p['id'] for p in support.enumerate_pairs()]
        self.assertEqual(len(enumerated), len(set(enumerated)))
        pinned = (list(PINNED['supported']) + list(PINNED['mapped'])
                  + list(PINNED['withheld']) + list(PINNED['refused']))
        self.assertEqual(len(pinned), len(set(pinned)), 'a pair is pinned twice')
        self.assertEqual(sorted(enumerated), sorted(pinned),
                         'the pair set moved: re-enumerate, then ADJUDICATE any new '
                         'outcome class against the Code before pinning it')

    def test_every_supported_pair_names_an_adjudicated_class(self):
        classes = PINNED['classes']
        for pid, entry in PINNED['supported'].items():
            with self.subTest(pair=pid):
                self.assertIn(entry['class'], classes)
        for cid, cls in classes.items():
            with self.subTest(outcome_class=cid):
                adjudication = cls['adjudication']
                for code in CODES:
                    self.assertTrue(adjudication[code], f'{cid}: no deciding text for {code}')
                    for item in adjudication[code]:
                        self.assertTrue(item['article'] and item['text'])
                self.assertTrue(adjudication['reasoning'].strip())
                self.assertEqual(sorted(CODES), sorted(cls['records']))
                for code in CODES:
                    self.assertEqual(sorted(KEYS), sorted(cls['records'][code]))
        used = {e['class'] for e in PINNED['supported'].values()}
        self.assertEqual(sorted(classes), sorted(used), 'a pinned class no pair uses')

    def test_a_mapped_pair_builds_exactly_the_row_it_names(self):
        # By configuration, never by name: the pair's build signature under
        # the real loader must equal the shipped row's.
        shipped = support.shipped_signatures()
        pairs = _pairs_by_id()
        for pid, row_id in PINNED['mapped'].items():
            with self.subTest(pair=pid):
                with support.catalogue(support.document_with(pairs[pid])):
                    signature = support.build_signature(pairs[pid]['base'])
                self.assertIn(row_id, shipped.get(signature, []))

    def test_a_novel_pair_reproduces_no_shipped_row(self):
        shipped = support.shipped_signatures()
        pairs = _pairs_by_id()
        for pid in (PINNED['supported'] if FULL else default_pairs()):
            with self.subTest(pair=pid):
                with support.catalogue(support.document_with(pairs[pid])):
                    signature = support.build_signature(pairs[pid]['base'])
                self.assertNotIn(signature, shipped)

    def test_every_withheld_pair_names_a_stated_finding(self):
        for pid, entry in PINNED['withheld'].items():
            with self.subTest(pair=pid):
                self.assertIn(entry['finding'], PINNED['findings'])
        for fid, finding in PINNED['findings'].items():
            with self.subTest(finding=fid):
                self.assertTrue(finding['kind'] and finding['summary'])
                self.assertIn(fid, WITNESS)

    def test_every_election_fixture_is_adjudicated(self):
        for name, entry in PINNED['elections'].items():
            with self.subTest(election=name):
                self.assertIn(entry['pair'], PINNED['supported'])
                adjudication = entry['adjudication']
                self.assertIsInstance(adjudication['code_decides'], bool)
                for code in CODES:
                    self.assertTrue(adjudication[code])
                self.assertTrue(adjudication['reasoning'].strip())

    def test_the_default_subset_covers_every_outcome_class(self):
        covered = {PINNED['supported'][p]['class'] for p in default_pairs()}
        self.assertEqual(sorted(PINNED['classes']), sorted(covered))


@needs_sdk
class TestPlantPairSelection(unittest.TestCase):
    """The REAL selector on each built pair, per edition."""

    @classmethod
    def setUpClass(cls):
        cls.pairs = _pairs_by_id()

    def check_pair(self, pid):
        pair = self.pairs[pid]
        expected = PINNED['classes'][PINNED['supported'][pid]['class']]['records']
        with support.catalogue(support.document_with(pair)):
            records = support.selection_records(pair['base'])
        self.assertPartition(pid, records)
        actual = support.public(records)
        for code in CODES:
            for key in KEYS:
                self.assertEqual(
                    expected[code][key], actual[code][key],
                    f'{pid} / {code} / {key}: the reference selection moved from the '
                    'adjudicated record. Re-adjudicate against the Code; do NOT re-pin '
                    'from Python')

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
        pair = self.pairs[pid]
        row_id = PINNED['mapped'][pid]
        with support.catalogue(support.document_with(pair)):
            records = support.selection_records(pair['base'])
        self.assertPartition(pid, records)
        self.assertGolden(pid, row_id, records)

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

    def check_refusal(self, pid):
        """Refused at catalogue load, or by the builder BEFORE teardown: a
        model already carrying HVAC is left exactly as it was."""
        import btap.modeling as modeling
        from tests.necb.hvac_helpers import load_fixture, sorted_zones

        entry = PINNED['refused'][pid]
        pair = self.pairs[pid]
        model = load_fixture()
        zones = sorted_zones(model)
        modeling.build_system(model, 'bb-elecbb', zones)
        before = (_zone_hvac(model), len(model.getPlantLoops()), len(model.getAirLoopHVACs()))
        with self.assertRaises((ValueError, RuntimeError)) as caught:
            with support.catalogue(support.document_with(pair)):
                modeling.build_system(model, pair['base'], zones, remove_existing=True)
        self.assertEqual(entry['reason'], f'{type(caught.exception).__name__}: {caught.exception}')
        self.assertEqual(before, (_zone_hvac(model), len(model.getPlantLoops()),
                                  len(model.getAirLoopHVACs())),
                         f'{pid}: the refusal came after the model was changed')

    def check_withheld(self, finding):
        """A WITHHELD class is one whose records the Code contradicts or
        leaves undecided, so nothing about it is pinned as correct. What is
        pinned is that the finding still reproduces on its first pair: when a
        decision or a fix moves it, this fails, and the class must then be
        adjudicated and pinned rather than silently left unguarded."""
        pid = next(p for p, e in PINNED['withheld'].items() if e['finding'] == finding)
        pair = self.pairs[pid]
        with support.catalogue(support.document_with(pair)):
            records = support.public(support.selection_records(pair['base']))
        self.assertTrue(WITNESS[finding](records),
                        f'{finding} no longer reproduces on {pid}: adjudicate its classes '
                        'against the Code and pin them')

    def check_election(self, name):
        entry = PINNED['elections'][name]
        pair = self.pairs[entry['pair']]
        with support.catalogue(support.document_with(pair)):
            actual = support.election_records(pair['base'], entry['proposed_annual'],
                                              scenario=entry['scenario'])
        self.assertEqual(entry['records'], json.loads(json.dumps(actual)),
                         f'{name}: the 8.4.x.13.(2)(g) election moved from the adjudicated record')


def _dx_purchased_cooling(records):
    return any(a['system'] in (1, 3, 4, 'hp') and 'purchased_cooling_reference_cop' in (a['config'] or {})
               for by_key in records.values() for rec in by_key.values()
               for a in rec['assignments'])


def _copy_beside_purchased(records):
    for by_key in records.values():
        purchased = any(
            'purchased_cooling_reference_cop' in (a['config'] or {})
            or (a['config'] or {}).get('boiler_part_load_curve_class') == 'modulating'
            for rec in by_key.values() for a in rec['assignments'])
        copied = any(a['action'] == 'copy_proposed'
                     for a in by_key['catalog_residential']['assignments'])
        if purchased and copied:
            return True
    return False


#: How each finding shows itself in a withheld class's records.
WITNESS = {
    # F-1: a 2020 article number on a necb2025 run.
    'F-1': lambda records: any(c[3] and c[3].startswith('8.4.4.')
                               for rec in records['necb2025'].values() for c in rec['conditions']),
    # F-2: the residential block is copied while the same proposed's
    # purchased energy is represented by an 8.4.x.6 surrogate elsewhere.
    'F-2': _copy_beside_purchased,
    # U-1: 8.4.x.6.(2)'s chiller keys on a reference that cools with DX.
    'U-1': _dx_purchased_cooling,
}


def _golden_rows_under_test():
    if FULL:
        from btap.modeling.hvac import catalog
        return [r['id'] for r in catalog.rows()]
    pairs = {p['id']: p for p in support.enumerate_pairs()}
    out = []
    for pid in default_pairs():
        base = pairs[pid]['base']
        if base not in out:
            out.append(base)
    return out


def _add_tests():
    def add(prefix, items, method):
        for index, item in enumerate(items):
            def test(self, item=item):
                getattr(self, method)(item)
            test.__name__ = f'test_{prefix}__{index:04d}_{_slug(item)[:80]}'
            setattr(TestPlantPairSelection, test.__name__, test)

    add('pair_matches_its_adjudicated_class',
        list(PINNED['supported']) if FULL else default_pairs(), 'check_pair')
    add('refused_pair_is_refused_before_teardown',
        list(PINNED['refused']) if FULL else default_refusals(), 'check_refusal')
    add('shipped_row_matches_the_d58_golden', _golden_rows_under_test(), 'check_row')
    add('withheld_finding_still_reproduces', sorted(PINNED['findings']), 'check_withheld')
    add('annual_election_matches_its_adjudication', sorted(PINNED['elections']), 'check_election')
    if FULL:
        add('mapped_pair_matches_its_rows_d58_golden', list(PINNED['mapped']), 'check_mapped')


_add_tests()
