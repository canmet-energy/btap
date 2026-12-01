"""Look-alike catalogue rows: the collision policy (#261 step 7).

Two catalogue rows whose equipment fingerprints are equal cannot be told
apart by reading a model. That is sometimes unavoidable (a chiller's
compressor kind is no SDK field), but it must never be silent:

- an UNDECLARED collision fails, so a new row (#173 absorption chillers, the
  condensing boiler of #291, ...) that reads like an existing one is stopped
  until someone states what is and is not equivalent;
- a DECLARATION in `tests/fixtures/catalogue_lookalikes.json` states which
  equivalence was established, re-derived here so it can claim neither more
  nor less than holds;
- a declaration AUTHORISES NOTHING: no substitution (`explain` names the
  whole class, unresolved) and no NECB inheritance (every member keeps its
  own adjudicated D-58 record, and no product code reads the declarations).

Every row is built alone on the five-zone fixture, as the fingerprint
evaluation does (`scripts/fingerprint_eval/evaluate_catalogue.py`); nothing
is simulated.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from tests.support import needs_sdk

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'tests' / 'fixtures'


def _load(path):
    return json.loads(path.read_text(encoding='utf-8'))


DECLARED = _load(FIXTURES / 'catalogue_lookalikes.json')['classes']
GOLDEN = {record['id']: record for record in _load(FIXTURES / 'reference_selection_matrix.json')}

#: The closed list of equivalences a declaration may state.
SIGNATURE = 'equipment-signature'
NECB_RECORD = 'necb-reference-record'
DECLARATION_KEYS = {'members', 'established', 'differs_in', 'indistinguishable_because'}


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def _differs_in(members):
    """The resolved configuration keys whose values differ between members,
    presentation keys excluded."""
    from btap.modeling.hvac import catalog, plants
    configs = [catalog.resolve(m) for m in members]
    keys = set().union(*configs) - plants.META_KEYS
    return sorted(k for k in keys if len({_canonical(c.get(k)) for c in configs}) > 1)


def _records_equal(members):
    return len({_canonical({k: v for k, v in GOLDEN[m].items() if k != 'id'})
                for m in members}) == 1


class TestTheDeclarations(unittest.TestCase):
    """What a declaration says, checked without the SDK."""

    def test_each_declaration_is_well_formed(self):
        from btap.modeling.hvac import catalog
        ids = {row['id'] for row in catalog.rows()}
        seen = set()
        for entry in DECLARED:
            members = entry.get('members', [])
            with self.subTest(members=members):
                self.assertEqual(DECLARATION_KEYS, set(entry))
                self.assertGreaterEqual(len(members), 2)
                self.assertEqual(sorted(set(members)), members, 'sorted and unique')
                self.assertLessEqual(set(members), ids, 'every member is a catalogue row')
                self.assertFalse(seen & set(members), 'a row is in one class at most')
                seen |= set(members)
                self.assertTrue(entry['indistinguishable_because'].strip())

    def test_a_declaration_states_exactly_what_differs(self):
        """Identical rows are a duplicate, not a look-alike."""
        for entry in DECLARED:
            with self.subTest(members=entry['members']):
                differs = _differs_in(entry['members'])
                self.assertTrue(differs, 'the members build the same configuration')
                self.assertEqual(differs, entry['differs_in'])

    def test_a_declaration_states_exactly_the_equivalences_that_hold(self):
        for entry in DECLARED:
            members = entry['members']
            with self.subTest(members=members):
                established = [SIGNATURE] + ([NECB_RECORD] if _records_equal(members) else [])
                self.assertEqual(established, entry['established'])

    def test_a_declaration_does_not_authorise_NECB_inheritance(self):
        """Every member keeps its OWN adjudicated record; an equal record is
        two adjudications that agree, never one borrowed from the other."""
        for entry in DECLARED:
            for member in entry['members']:
                with self.subTest(member=member):
                    self.assertIn(member, GOLDEN)

    def test_no_product_code_reads_the_declarations(self):
        readers = [str(path.relative_to(ROOT)) for path in (ROOT / 'src').rglob('*')
                   if path.is_file() and path.suffix in ('.py', '.json')
                   and 'catalogue_lookalikes' in path.read_text(encoding='utf-8')]
        self.assertEqual([], readers)


@needs_sdk
class TestEveryCollisionIsDeclared(unittest.TestCase):
    """Builds every catalogue row, so a new row takes part without being named."""

    @classmethod
    def setUpClass(cls):
        from btap.modeling import build_system
        from btap.modeling.hvac import catalog
        from btap.stock import fingerprint
        from tests.necb.hvac_helpers import load_fixture, sorted_zones
        cls.zone_signatures, cls.components = {}, {}
        for row in catalog.rows():
            model = load_fixture()
            build_system(model, row['id'], sorted_zones(model))
            for i, loop in enumerate(model.getAirLoopHVACs()):
                loop.setName(f'Air System {i + 1}')
            for i, loop in enumerate(model.getPlantLoops()):
                loop.setName(f'Plant {i + 1}')
            zones = dict(fingerprint.model_components(model))
            cls.zone_signatures[row['id']] = {fingerprint.signature(c) for c in zones.values()}
            cls.components[row['id']] = zones[min(zones)]

    def _classes(self):
        by_signature = {}
        for row_id, signatures in self.zone_signatures.items():
            by_signature.setdefault(tuple(sorted(signatures)), []).append(row_id)
        return sorted(sorted(ids) for ids in by_signature.values() if len(ids) > 1)

    def test_a_row_reads_the_same_on_every_zone(self):
        """Otherwise "collides" would depend on which zone was read."""
        differing = sorted(r for r, s in self.zone_signatures.items() if len(s) != 1)
        self.assertEqual([], differing)

    def test_the_collisions_are_exactly_the_declared_classes(self):
        """An undeclared collision fails; so does a declaration whose rows no
        longer collide, or that names only part of a class."""
        declared = sorted(entry['members'] for entry in DECLARED)
        found = self._classes()
        undeclared = [c for c in found if c not in declared]
        stale = [c for c in declared if c not in found]
        self.assertEqual(([], []), (undeclared, stale),
                         'undeclared look-alikes, then declarations that do not match a '
                         'collision; first ask whether the fingerprint should tell the '
                         'rows apart, then declare them in tests/fixtures/catalogue_lookalikes.json')

    def test_a_declaration_does_not_authorise_substitution(self):
        """Reading any member names the WHOLE class, never one of them."""
        from btap.stock import fingerprint
        for entry in DECLARED:
            for member in entry['members']:
                with self.subTest(member=member):
                    result = fingerprint.explain(self.components[member], self.components)
                    self.assertEqual('match', result['outcome'])
                    self.assertEqual(entry['members'], result['systems'])


if __name__ == '__main__':
    unittest.main()
