"""Automatic fingerprint-based HVAC recipe reconstruction (#261)."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from tests.support import needs_sdk


def _model(*systems):
    from btap.modeling import build_system
    from tests.necb.hvac_helpers import load_fixture, sorted_zones

    model = load_fixture()
    zones = sorted_zones(model)
    for system in systems:
        build_system(model, system, zones)
    for index, loop in enumerate(model.getAirLoopHVACs()):
        loop.setName(f'Hand-built air loop {index + 1}')
    for index, loop in enumerate(model.getPlantLoops()):
        loop.setName(f'Hand-built plant loop {index + 1}')
    return model


def _zone_names(model):
    from tests.necb.hvac_helpers import sorted_zones
    return [zone.nameString() for zone in sorted_zones(model)]


def _components(model):
    from btap.stock import fingerprint
    return {name: fingerprint.signature(components)
            for name, components in fingerprint.model_components(model)}


@needs_sdk
class TestFingerprintRecipe(unittest.TestCase):

    def test_fingerprint_catalogue_does_not_need_a_source_thermostat(self):
        import openstudio

        from btap import stock

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName('Z1')
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName('Hand-built loop')
        loop.addBranchForZone(zone)
        recipe = stock.write_recipe(model)
        unresolved = [group for group in recipe['hvac']['zone_groups']
                      if not group.get('resolved')]
        self.assertTrue(unresolved)
        self.assertEqual(1, recipe['hvac']['fingerprint']['version'])
        self.assertEqual({'Z1'}, set(recipe['hvac']['fingerprint']['by_zone']))

    def test_fingerprints_are_per_zone_and_do_not_mutate_source(self):
        from btap import stock

        model = _model('psz-gas-perzone')
        before = _components(model)
        recipe = stock.write_recipe(model)
        groups = [group for group in recipe['hvac']['zone_groups']
                  if not group.get('resolved')]
        self.assertTrue(groups)
        results = recipe['hvac']['fingerprint']['by_zone']
        self.assertTrue(results)
        self.assertTrue(set(results).issubset(
            {name for group in groups for name in group['zones']}))
        self.assertTrue(all(result['outcome'] in {
            'match', 'composed', 'partial', 'none', 'unserved'}
            for result in results.values()))
        self.assertTrue(all(not group.get('resolved') for group in groups))
        self.assertEqual(before, _components(model))
        json.dumps(recipe)

    def test_unique_match_rebuilds_automatically(self):
        from btap import stock
        from tests.necb.hvac_helpers import load_fixture

        source = _model('psz-gas-perzone')
        recipe = stock.write_recipe(source)
        self.assertIn('match', {
            result['outcome']
            for result in recipe['hvac']['fingerprint']['by_zone'].values()
        })
        target = load_fixture()
        account = stock.build_from_recipe(recipe, target)
        self.assertEqual([], account['refused'])
        self.assertTrue(any('UNIQUE FINGERPRINT MATCH' in item
                            for item in account['applied']))
        self.assertEqual(_components(source), _components(target))


@needs_sdk
class TestComposedRecipeRebuild(unittest.TestCase):

    def recipe(self, zones, fingerprint):
        return {
            'schema': 2,
            'hvac': {'zone_groups': [{
                'resolved': False,
                'zones': zones,
                'shadow': {'version': 1, 'by_zone': {
                    name: {'fingerprint': fingerprint}
                    for name in zones
                }},
            }]},
        }

    def test_a_unique_composition_preflights_and_tears_down_once(self):
        from btap import stock
        from btap.modeling import build_system
        from btap.modeling.hvac import teardown
        from tests.necb.hvac_helpers import load_fixture, sorted_zones

        source = _model('psz-gas-perzone', 'uh-hw-gasboiler')
        recipe = stock.write_recipe(source)
        composed = [
            result for result in recipe['hvac']['fingerprint']['by_zone'].values()
            if result.get('outcome') == 'composed'
        ]
        self.assertTrue(composed, 'the real model should have a composed result')

        target = load_fixture()
        zones = sorted_zones(target)
        build_system(target, 'psz-elec-perzone', zones)
        expected = _components(source)
        real_teardown = teardown.remove_hvac_from_zones
        with patch.object(teardown, 'remove_hvac_from_zones',
                          wraps=real_teardown) as remove:
            account = stock.build_from_recipe(recipe, target)

        self.assertEqual([], account['refused'])
        self.assertTrue(any('COMPOSED FINGERPRINT' in item
                            for item in account['applied']))
        target_teardowns = [call for call in remove.call_args_list
                            if call.args[0] is target]
        self.assertEqual(1, len(target_teardowns))
        self.assertEqual(expected, _components(target))

    def test_failed_part_preflight_preserves_existing_hvac(self):
        from btap import stock
        from btap.modeling import build_system
        from tests.necb.hvac_helpers import load_fixture, sorted_zones

        target = load_fixture()
        zones = sorted_zones(target)
        build_system(target, 'psz-elec-perzone', zones)
        before = _components(target)
        names = [zone.nameString() for zone in zones]
        invalid = {
            'outcome': 'composed',
            'systems': [['psz-gas-perzone'], ['not-a-catalogue-system']],
            'alternatives': [],
            'parts': [
                {'systems': ['psz-gas-perzone'], 'covers': []},
                {'systems': ['not-a-catalogue-system'], 'covers': []},
            ],
        }
        account = stock.build_from_recipe(
            self.recipe(names, invalid), target, accept_composed=True)
        self.assertTrue(any('preflight refused it before the target changed' in item
                            for item in account['refused']))
        self.assertEqual(before, _components(target))

    def test_ambiguous_or_undetermined_match_is_not_built(self):
        from btap import stock
        from btap.stock.writer import SCHEMA
        from tests.necb.hvac_helpers import load_fixture

        target = load_fixture()
        ambiguous = {
            'outcome': 'match',
            'systems': ['bb-hwbb-gasboiler', 'bb-hwbb-awhp-gasbu'],
            'undetermined': ['plant:heating:boiler_lifts_above_heat_pump'],
        }
        recipe = {
            'schema': SCHEMA,
            'hvac': {
                'zone_groups': [{
                    'resolved': False,
                    'zones': _zone_names(target),
                }],
                'fingerprint': {
                    'version': 1,
                    'by_zone': {
                        name: ambiguous for name in _zone_names(target)
                    },
                },
            },
        }
        account = stock.build_from_recipe(recipe, target)
        self.assertTrue(account['refused'])
        self.assertTrue(any('ambiguous or undetermined' in item
                            for item in account['refused']))
        self.assertEqual(0, len(target.getAirLoopHVACs()))

    def test_unique_match_with_notes_is_not_built(self):
        from btap import stock
        from btap.stock.writer import SCHEMA
        from tests.necb.hvac_helpers import load_fixture

        target = load_fixture()
        zone_names = _zone_names(target)
        unresolved = {
            'outcome': 'match',
            'systems': ['psz-gas-perzone'],
            'notes': ['100% outdoor-air status is undetermined'],
        }
        recipe = {
            'schema': SCHEMA,
            'hvac': {
                'zone_groups': [{'resolved': False, 'zones': zone_names}],
                'fingerprint': {
                    'version': 1,
                    'by_zone': {name: unresolved for name in zone_names},
                },
            },
        }
        account = stock.build_from_recipe(recipe, target)
        self.assertTrue(account['refused'])
        self.assertTrue(any('unresolved notes' in item
                            for item in account['refused']))
        self.assertFalse(target.getAirLoopHVACs())


if __name__ == '__main__':
    unittest.main()
