"""AHJ-27's 'heating' inference reads only the selector's purchased marker.

`reference._built_purchased_kinds` says a BUILT reference block represents
purchased heating when its config carries the purchased-heating part-load
class (D-89's "modulating"). The #261 review asked whether a block that does
NOT represent purchased heating could carry that class and so over-cite
AHJ-27. It cannot, and these tests keep it so:

- the class enters a built assignment's config at ONE place,
  `_finalize`, from `_reference_energy_type`'s second return value;
- `_reference_energy_type` returns a class only from its purchased branch,
  which also records the "represented by gas-fired modulating boiler"
  decision. (That branch is reached by a block's own purchased heating OR
  by the building's: 8.4.x.9.(2) reads "where the proposed BUILDING uses
  purchased energy", so a gas block in such a building is, by the selector's
  own decision, represented as purchased — the inference follows it.)
- the only other writer, `_copied_purchased_supply`, writes a COPIED block's
  config, which `_built_purchased_kinds` skips;
- no reference rule or catalogue data carries the key.
"""

import ast
import json
import unittest

from tests.support import REPO_ROOT

REFERENCE = REPO_ROOT / 'src' / 'btap' / 'codes' / 'necb' / 'hvac' / 'reference.py'
KEY = 'boiler_part_load_curve_class'


def _selection():
    return {'special_rules': {
        'purchased_heating': {'article': '8.4.4.6.(1)', 'part_load_curve_class': 'modulating'},
        'heat_pump': {'article': '8.4.4.13.(1)-(2) + Table 8.4.4.13'}}}


class TestOnlyThePurchasedBranchCarriesTheClass(unittest.TestCase):

    def elect(self, fuels, building_purchased=False):
        from btap.audit import AuditLog
        from btap.codes.necb.hvac import reference
        audit = AuditLog()
        facts = {'plants': [], 'purchased_energy': {'heating': True} if building_purchased else {}}
        group = {'zones': ['Zone 1'], 'heating_energy_types': list(fuels)}
        energy, curve = reference._reference_energy_type(group, _selection(), facts, audit)
        said = any('represented by gas-fired modulating boiler' in e['action']
                   for e in audit.entries)
        return energy, curve, said

    def test_no_purchased_energy_no_class(self):
        for fuels in ((), ('NaturalGas',), ('Electricity',), ('FuelOilNo2',),
                      ('NaturalGas', 'Electricity')):
            with self.subTest(fuels=fuels):
                _energy, curve, said = self.elect(fuels)
                self.assertIsNone(curve)
                self.assertFalse(said)

    def test_purchased_energy_carries_the_class_and_says_so(self):
        for fuels, building in ((('Purchased',), False), (('NaturalGas',), True)):
            with self.subTest(fuels=fuels, building=building):
                energy, curve, said = self.elect(fuels, building)
                self.assertEqual(('gas', 'modulating'), (energy, curve))
                self.assertTrue(said, 'the class always comes with its decision')

    def test_the_inference_keys_on_that_class_and_skips_copied_blocks(self):
        from btap.codes.necb.hvac import reference
        built = reference.Assignment(zones=['Z'], category='x', reference_system=3,
                                     action='replace', config={KEY: 'modulating'})
        copied = reference.Assignment(zones=['Y'], category='x', reference_system=None,
                                      action='copy_proposed', config={KEY: 'modulating'})
        plain = reference.Assignment(zones=['W'], category='x', reference_system=3,
                                     action='replace', config={KEY: None})
        self.assertEqual({'heating'}, reference._built_purchased_kinds([built], 'modulating'))
        self.assertEqual(set(), reference._built_purchased_kinds([copied, plain], 'modulating'))


class TestNoOtherWriterExists(unittest.TestCase):

    def test_the_key_is_written_into_a_config_at_two_places_only(self):
        tree = ast.parse(REFERENCE.read_text(encoding='utf-8'))
        writers = []
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef):
                continue
            for node in ast.walk(func):
                if not isinstance(node, ast.Assign):
                    continue
                for t in node.targets:
                    if (isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                            and t.slice.value == KEY and isinstance(t.value, ast.Name)):
                        writers.append((func.name, t.value.id))
        self.assertEqual(
            sorted([
                # a COPIED block's config, skipped by _built_purchased_kinds
                ('_copied_purchased_supply', 'config'),
                # the built assignment's config, from _reference_energy_type
                ('_finalize', 'merged'),
                # the audit record of a built block, reporting the class
                ('_reference_hvac', 'built_inputs'),
            ]),
            sorted(set(writers)),
            'a new writer of the purchased part-load class must be checked '
            'against _built_purchased_kinds (AHJ-27)')

    def test_no_reference_or_catalogue_data_carries_the_key(self):
        roots = [REPO_ROOT / 'src' / 'btap' / 'codes' / 'necb' / 'data',
                 REPO_ROOT / 'src' / 'btap' / 'modeling' / 'hvac' / 'data']
        for root in roots:
            for path in root.rglob('*.json'):
                with self.subTest(path=path.name):
                    self.assertNotIn(f'"{KEY}"', path.read_text(encoding='utf-8'))
        json.loads((roots[1] / 'systems.json').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
