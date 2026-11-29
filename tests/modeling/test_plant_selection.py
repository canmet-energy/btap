"""Choosing a plant at build time (#261 step 5).

``build_system(..., hw_plant=, chw_plant=)`` replaces a row's hot-water /
chilled-water plant with a plants.json template, as the top layer over the
merged config. Refusals happen before any teardown. The pair fixture of #265
(`tests/fixtures/plant_pair_selection.json`) says which topology x plant pairs
are supported and which are refused; the keywords must agree with it. The
default run takes one pair per supported class and one per refusal class;
FULL_PLANT_PAIRS=1 runs every pair.
"""

from __future__ import annotations

import json
import os
import unittest

import btap.modeling as modeling
from tests.support import FIXTURES, needs_sdk

FULL = bool(os.environ.get('FULL_PLANT_PAIRS'))
PAIRS = json.loads((FIXTURES / 'plant_pair_selection.json').read_text(encoding='utf-8'))
KEYWORD = {'hot_water': 'hw_plant', 'chilled_water': 'chw_plant'}


def keywords_of(pair):
    """``('row', {'hw_plant': id, ...})`` for a pair id ``row|loop=id+loop=id``."""
    row, plantsig = pair.split('|')
    return row, {KEYWORD[loop]: pid for loop, pid in
                 (part.split('=') for part in plantsig.split('+'))}


def _subset(items, key):
    seen, out = set(), []
    for pair, value in sorted(items):
        if key(value) not in seen:
            seen.add(key(value))
            out.append((pair, value))
    return out


SUPPORTED = sorted(PAIRS['supported'].items())
REFUSED = sorted(PAIRS['refused'].items())
if not FULL:
    SUPPORTED = _subset(SUPPORTED, lambda cls: cls)
    REFUSED = _subset(REFUSED, lambda v: v['reason_class'])


class TestTheListing(unittest.TestCase):

    def test_plants_lists_every_template_minimally(self):
        listed = modeling.plants()
        data = json.loads((FIXTURES.parent.parent / 'src' / 'btap' / 'modeling' / 'hvac'
                           / 'data' / 'plants.json').read_text(encoding='utf-8'))['plants']
        self.assertEqual([{'id': p['id'], 'loop': p['loop'], 'display': p['display']}
                          for p in data], listed)


@needs_sdk
class TestTheKeywords(unittest.TestCase):

    def model(self):
        from btap._compat import sorted_by_name
        from tests.support import load_fixture
        model = load_fixture()
        return model, sorted_by_name(model.getThermalZones())

    def idf(self, system, **kwargs):
        import openstudio

        from tests.modeling.test_plant_templates import normalized_idf
        model, zones = self.model()
        modeling.build_system(model, system, zones, **kwargs)
        return normalized_idf(str(openstudio.energyplus.ForwardTranslator().translateModel(model)))

    def test_a_chosen_plant_builds_as_the_equivalent_raw_keys(self):
        self.assertEqual(self.idf('bb-hwbb-gasboiler', config={'hw_source': 'district'}),
                         self.idf('bb-hwbb-gasboiler', hw_plant='hw-district'))
        self.assertEqual(self.idf('vav-elec-elecbb-scrollchiller',
                                  config={'chiller_type': 'Centrifugal'}),
                         self.idf('vav-elec-elecbb-scrollchiller',
                                  chw_plant='chw-centrifugal-water-cooled'))

    def test_a_composite_applies_it_to_the_part_that_builds_the_loop(self):
        # The part's own `hw_source: district` is the lower layer replaced.
        self.assertEqual(
            self.idf('doas-fc4-elec-district-scrollchiller',
                     hw_plant='hw-gas-boiler', chw_plant='chw-scroll-air-cooled'),
            self.idf('doas-fc4-elec-gasboiler-acscrollchiller'))

    def test_refusals_leave_the_model_untouched(self):
        model, zones = self.model()
        modeling.build_system(model, 'mau-fc4-gas-awhp-gasbu-scrollchiller', zones)
        before = str(model)
        cases = [
            ('bb-hwbb-gasboiler', {'hw_plant': 'hw-coal'}, 'names no plant'),
            ('bb-hwbb-gasboiler', {'hw_plant': 'chw-district'}, 'takes a hot_water plant'),
            ('psz-gas-elecbb', {'hw_plant': 'hw-gas-boiler'}, 'builds no hot_water plant'),
            ('doas-vrf-elec', {'chw_plant': 'chw-district'}, '0 parts that build'),
            ('bb-hwbb-gasboiler', {'config': {'hw_plant': 'hw-district'}},
             r"build_system\(\.\.\., hw_plant='hw-district'\)"),
            ('bb-hwbb-gasboiler', {'hw_plant': 'hw-district', 'config': {'hw_source': 'boiler'}},
             'may not also set'),
            # R-1, R-2, R-3 of the pair fixture.
            ('mau-fc4-gas-gasboiler-scrollchiller', {'hw_plant': 'hw-awhp-gas-backup'},
             'needs hw_controls loop_reset_c'),
            ('mau-fc4-gas-awhp-gasbu-scrollchiller', {'hw_plant': 'hw-awhp-gas-backup-lift'},
             r"within the heat pump's reach.*pass config=\{'hw_controls': None\}"),
            ('doas-acb-elec-elecbb-acscrollchiller', {'chw_plant': 'chw-scroll-water-cooled'},
             'explicit chilled_water_profile'),
        ]
        for system, kwargs, message in cases:
            with self.subTest(system=system, kwargs=kwargs):
                with self.assertRaisesRegex(ValueError, message):
                    modeling.build_system(model, system, zones, remove_existing=True, **kwargs)
                self.assertEqual(before, str(model), 'the model must be untouched')

    def test_the_lift_refusal_names_a_working_remedy(self):
        model, zones = self.model()
        modeling.build_system(model, 'mau-fc4-gas-awhp-gasbu-scrollchiller', zones,
                              hw_plant='hw-awhp-gas-backup-lift', config={'hw_controls': None})


MAPPED = sorted(PAIRS['mapped'].items())
if not FULL:
    MAPPED = MAPPED[:3]


@needs_sdk
class TestTheSizingSweepDisclosure(unittest.TestCase):
    """A combination that is no shipped row has not been through the catalogue
    sizing sweep (scripts/simulate_all_systems.py gates shipped rows only), so
    the build says so; one that reproduces a row does not. "Reproduces" is the
    #265 harness's mapping (`plants.effective`, shared)."""

    def build(self, system, **kwargs):
        import warnings

        from btap._compat import sorted_by_name
        from btap.audit import AuditLog
        from tests.support import load_fixture
        model = load_fixture()
        audit = AuditLog()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            result = modeling.build_system(model, system,
                                           sorted_by_name(model.getThermalZones()),
                                           audit=audit, control_zone='heating', **kwargs)
        said = [str(w.message) for w in caught if 'sizing-verified' in str(w.message)]
        logged = [e['action'] for e in audit.warnings if 'sizing-verified' in e['action']]
        return result, said, logged

    def test_a_new_combination_warns(self):
        pair, _cls = SUPPORTED[0]
        row, kwargs = keywords_of(pair)
        result, said, logged = self.build(row, **kwargs)
        self.assertIsNone(result.catalogue_row)
        self.assertEqual(1, len(said))
        self.assertEqual(said, logged)
        self.assertIn(f"'{row} + ", said[0])
        self.assertIn('check unmet hours and Severe errors', said[0])

    def test_a_combination_that_is_a_shipped_row_does_not_warn(self):
        for pair, value in MAPPED:
            with self.subTest(pair=pair):
                row, kwargs = keywords_of(pair)
                result, said, logged = self.build(row, **kwargs)
                self.assertEqual(value['row'], result.catalogue_row)
                self.assertEqual([], said + logged)

    def test_no_plant_keyword_no_disclosure(self):
        result, said, logged = self.build('vav-elec-elecbb-scrollchiller')
        self.assertEqual({}, result.plant_selection)
        self.assertEqual([], said + logged)


@needs_sdk
class TestThePairFixture(unittest.TestCase):

    def build(self, pair):
        from btap._compat import sorted_by_name
        from tests.support import load_fixture
        row, kwargs = keywords_of(pair)
        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        return model, zones, row, kwargs

    def test_every_supported_pair_builds(self):
        self.assertTrue(SUPPORTED)
        for pair, _cls in SUPPORTED:
            with self.subTest(pair=pair):
                model, zones, row, kwargs = self.build(pair)
                modeling.build_system(model, row, zones, **kwargs)

    def test_every_refused_pair_is_refused_before_teardown(self):
        self.assertEqual({'R-1', 'R-2', 'R-3'}, {v['reason_class'] for _, v in REFUSED})
        for pair, value in REFUSED:
            with self.subTest(pair=pair):
                model, zones, row, kwargs = self.build(pair)
                modeling.build_system(model, row, zones)
                before = str(model)
                match = PAIRS['refusal_classes'][value['reason_class']]['match']
                with self.assertRaises(ValueError) as caught:
                    modeling.build_system(model, row, zones, remove_existing=True, **kwargs)
                self.assertIn(match, str(caught.exception))
                self.assertEqual(before, str(model))


if __name__ == '__main__':
    unittest.main()
