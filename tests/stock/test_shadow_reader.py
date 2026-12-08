"""Fingerprint shadow comparison and safe composed recipe rebuilds (#261)."""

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
class TestFingerprintShadow(unittest.TestCase):

    def test_shadow_catalogue_does_not_need_a_source_thermostat(self):
        import openstudio

        from btap import stock

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName('Z1')
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName('Hand-built loop')
        loop.addBranchForZone(zone)
        recipe = stock.write_recipe(model, shadow_fingerprint=True)
        unresolved = [group for group in recipe['hvac']['zone_groups']
                      if not group.get('resolved')]
        self.assertTrue(unresolved)
        self.assertTrue(all('shadow' in group for group in unresolved))

    def test_shadow_compares_real_zone_components_without_resolving_them(self):
        from btap import stock

        model = _model('psz-gas-perzone')
        before = _components(model)
        recipe = stock.write_recipe(model, shadow_fingerprint=True)
        groups = [group for group in recipe['hvac']['zone_groups']
                  if not group.get('resolved')]
        self.assertTrue(groups)
        self.assertTrue(all('shadow' in group for group in groups))
        for group in groups:
            shadow = group['shadow']
            self.assertTrue(shadow['by_zone'])
            for entry in shadow['by_zone'].values():
                self.assertIsInstance(entry['legacy_candidates'], list)
                self.assertIn('legacy_top', entry)
                self.assertIn(entry['fingerprint']['outcome'],
                              {'match', 'composed', 'partial', 'none', 'unserved'})
                if entry['fingerprint']['outcome'] == 'match':
                    systems = entry['fingerprint']['systems']
                    if len(systems) != 1 or entry['fingerprint'].get('undetermined'):
                        self.assertIsNone(entry['agrees'])
        entries = [entry for group in groups
                   for entry in group['shadow']['by_zone'].values()]
        self.assertTrue(any(entry['legacy_candidates'] for entry in entries))
        self.assertTrue(any(entry['agrees'] is not None for entry in entries))
        self.assertTrue(all(not group.get('resolved') for group in groups))
        self.assertEqual(before, _components(model))
        json.dumps(recipe)


@needs_sdk
class TestComposedRecipeRebuild(unittest.TestCase):

    def recipe(self, zones, fingerprint):
        from btap.stock.writer import SCHEMA
        return {
            'schema': SCHEMA,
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
        recipe = stock.write_recipe(source, shadow_fingerprint=True)
        composed = [
            entry['fingerprint']
            for group in recipe['hvac']['zone_groups']
            for entry in group.get('shadow', {}).get('by_zone', {}).values()
            if entry['fingerprint'].get('outcome') == 'composed'
        ]
        self.assertTrue(composed, 'the real model should have a composed result')

        target = load_fixture()
        zones = sorted_zones(target)
        build_system(target, 'psz-elec-perzone', zones)
        expected = _components(source)
        real_teardown = teardown.remove_hvac_from_zones
        with patch.object(teardown, 'remove_hvac_from_zones',
                          wraps=real_teardown) as remove:
            account = stock.build_from_recipe(recipe, target, accept_composed=True)

        self.assertEqual([], account['refused'])
        self.assertTrue(any('FINGERPRINT COMPOSED' in item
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
        from tests.necb.hvac_helpers import load_fixture

        target = load_fixture()
        ambiguous = {
            'outcome': 'match',
            'systems': ['bb-hwbb-gasboiler', 'bb-hwbb-awhp-gasbu'],
            'undetermined': ['plant:heating:boiler_lifts_above_heat_pump'],
        }
        account = stock.build_from_recipe(
            self.recipe(_zone_names(target), ambiguous), target,
            accept_composed=True)
        self.assertTrue(account['refused'])
        self.assertTrue(any('ambiguous or undetermined' in item
                            for item in account['refused']))
        self.assertEqual(0, len(target.getAirLoopHVACs()))


if __name__ == '__main__':
    unittest.main()
