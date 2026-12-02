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

#: Pairs per generated test (#304). A per-pair loop inside ONE test method
#: pins the whole FULL lane to a single xdist worker: on the 36-vCPU runner it
#: was 32.9 of the parity-scenarios job's 40 minutes. Chunks let `-n auto`
#: spread them; each pair is still its own subTest, so a failure names it.
CHUNK = 40


def chunks(items):
    """``items`` (already sorted) cut into consecutive CHUNK-sized lists, so a
    chunk's membership is stable and a failure names the same chunk."""
    return [items[i:i + CHUNK] for i in range(0, len(items), CHUNK)]


def add_chunked(cls, name, items, method):
    """One ``test_<name>__NNN`` per chunk, each calling ``cls.<method>(chunk)``.
    Returns the chunks, so a test can prove they cover ``items`` exactly."""
    cut = chunks(items)
    for index, chunk in enumerate(cut):
        def test(self, chunk=chunk):
            getattr(self, method)(chunk)
        test.__name__ = f'test_{name}__{index:03d}'
        setattr(cls, test.__name__, test)
    return cut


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

    def test_a_pair_the_sweep_sized_clean_does_not_warn(self):
        pair = SUPPORTED[0][0]
        from btap.modeling.hvac import sizing_verified
        self.assertTrue(sizing_verified.is_verified(pair))
        row, kwargs = keywords_of(pair)
        result, said, logged = self.build(row, **kwargs)
        self.assertEqual('verified', result.sizing_status)
        self.assertEqual([], said + logged)

    def test_the_same_pair_with_other_config_is_another_build_and_warns(self):
        # Only the BARE pair was sized; a caller override builds something
        # else, which neither sweep sized. (Every supported pair is in the
        # verdict and no pair is withheld today, so this is the case left.)
        pair = next(p for p, _ in SUPPORTED if p.startswith('vav-'))
        row, kwargs = keywords_of(pair)
        result, said, logged = self.build(row, config={'sys_abbr': 'custom'}, **kwargs)
        self.assertIsNone(result.catalogue_row)
        self.assertEqual('unverified', result.sizing_status)
        self.assertEqual(1, len(said))
        self.assertEqual(said, logged)
        self.assertIn(f"'{row} + ", said[0])
        self.assertIn('check unmet hours and Severe errors', said[0])

    def test_a_stale_verified_list_suppresses_nothing(self):
        # The list names pairs of ONE plant-template file; when plants.json
        # no longer matches its digest, every non-row combination warns again.
        import tempfile
        from pathlib import Path

        from btap.modeling.hvac import plants, sizing_verified
        pair = SUPPORTED[0][0]
        saved = plants.PLANTS_PATH
        with tempfile.TemporaryDirectory() as tmp:
            edited = Path(tmp) / 'plants.json'
            edited.write_text(saved.read_text(encoding='utf-8') + '\n', encoding='utf-8')
            plants.PLANTS_PATH = edited
            try:
                self.assertFalse(sizing_verified.is_verified(pair))
                row, kwargs = keywords_of(pair)
                result, said, _ = self.build(row, **kwargs)
            finally:
                plants.PLANTS_PATH = saved
        self.assertEqual('unverified', result.sizing_status)
        self.assertEqual(1, len(said))
        self.assertTrue(sizing_verified.is_verified(pair))

    def check_shipped_row_combinations(self, chunk):
        """A combination that IS a shipped row does not warn (generated, one
        test per chunk of MAPPED: see `add_chunked`)."""
        for pair, value in chunk:
            with self.subTest(pair=pair):
                row, kwargs = keywords_of(pair)
                result, said, logged = self.build(row, **kwargs)
                self.assertEqual(value['row'], result.catalogue_row)
                self.assertEqual([], said + logged)

    def test_a_verified_pair_with_a_NON_DEFAULT_performance_profile_is_not_what_was_sized(self):
        # #279 review (Fable): the verdict is decided from configuration, and
        # the sweep sized the pair with the DEFAULT profile. Other curves or
        # efficiencies build other equipment, which no sweep sized.
        pair = SUPPORTED[0][0]
        row, kwargs = keywords_of(pair)
        result, said, logged = self.build(
            row, performance_profile={'vrf_rated_heating_cop': 3.5}, **kwargs)
        self.assertEqual('unverified', result.sizing_status)
        self.assertIn('non-default performance_profile', result.sizing_reason)
        self.assertEqual(1, len(said))
        self.assertEqual(said, logged)
        self.assertIn('AS BUILT', said[0])

    def test_a_ROW_with_a_non_default_performance_profile_is_not_what_was_sized(self):
        # The same gap applies to 'row': the catalogue sweep sized each row
        # with the default profile.
        pair, value = MAPPED[0]
        row, kwargs = keywords_of(pair)
        result, said, _ = self.build(row, performance_profile={'vrf_rated_heating_cop': 3.5},
                                     **kwargs)
        self.assertEqual(value['row'], result.catalogue_row, 'still the row by configuration')
        self.assertEqual('unverified', result.sizing_status)
        self.assertEqual(1, len(said))

    def test_the_DEFAULT_profile_passed_explicitly_is_still_verified(self):
        from btap.modeling.hvac import performance
        pair = SUPPORTED[0][0]
        row, kwargs = keywords_of(pair)
        result, said, _ = self.build(
            row, performance_profile=dict(performance.DEFAULT_PERFORMANCE_PROFILE), **kwargs)
        self.assertEqual('verified', result.sizing_status)
        self.assertEqual([], said)

    def test_a_verified_pair_that_ADOPTS_an_existing_plant_loop_is_not_what_was_sized(self):
        # The sweep built the pair on a model with no plant, so every plant it
        # sized was its own. Built beside an earlier build of the same plant,
        # the builder adopts that loop: a build no sweep sized.
        import warnings

        from btap._compat import sorted_by_name
        from tests.support import load_fixture
        pair = SUPPORTED[0][0]
        row, kwargs = keywords_of(pair)
        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            first = modeling.build_system(model, row, zones[:2], control_zone='heating', **kwargs)
            second = modeling.build_system(model, row, zones[2:], control_zone='heating', **kwargs)
        self.assertEqual('verified', first.sizing_status)
        self.assertEqual('unverified', second.sizing_status)
        self.assertIn('adopted plant loop(s)', second.sizing_reason)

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

    def test_there_are_supported_pairs_and_every_refusal_class_is_tested(self):
        self.assertTrue(SUPPORTED)
        self.assertEqual({'R-1', 'R-2', 'R-3'}, {v['reason_class'] for _, v in REFUSED})

    def check_supported_builds(self, chunk):
        """Every supported pair builds (generated, one test per chunk)."""
        for pair, _cls in chunk:
            with self.subTest(pair=pair):
                model, zones, row, kwargs = self.build(pair)
                modeling.build_system(model, row, zones, **kwargs)

    def check_refused_before_teardown(self, chunk):
        """Every refused pair is refused before teardown (generated, one test
        per chunk)."""
        for pair, value in chunk:
            with self.subTest(pair=pair):
                model, zones, row, kwargs = self.build(pair)
                modeling.build_system(model, row, zones)
                before = str(model)
                match = PAIRS['refusal_classes'][value['reason_class']]['match']
                with self.assertRaises(ValueError) as caught:
                    modeling.build_system(model, row, zones, remove_existing=True, **kwargs)
                self.assertIn(match, str(caught.exception))
                self.assertEqual(before, str(model))


CHUNKED = {
    'supported': add_chunked(TestThePairFixture, 'every_supported_pair_builds',
                             SUPPORTED, 'check_supported_builds'),
    'refused': add_chunked(TestThePairFixture, 'every_refused_pair_is_refused_before_teardown',
                           REFUSED, 'check_refused_before_teardown'),
    'mapped': add_chunked(TestTheSizingSweepDisclosure, 'a_combination_that_is_a_shipped_row_does_not_warn',
                          MAPPED, 'check_shipped_row_combinations'),
}


class TestTheChunksCoverEveryPairOnce(unittest.TestCase):
    """The split must not change WHAT is asserted: the chunks of each list,
    concatenated, are that list exactly, and there is one generated test per
    chunk on the class that runs it."""

    def test_the_chunks_are_the_list(self):
        for name, items in (('supported', SUPPORTED), ('refused', REFUSED), ('mapped', MAPPED)):
            with self.subTest(list=name):
                cut = CHUNKED[name]
                self.assertEqual(items, [x for chunk in cut for x in chunk])
                self.assertTrue(all(0 < len(c) <= CHUNK for c in cut))

    def test_one_generated_test_per_chunk(self):
        for cls, prefix, name in (
                (TestThePairFixture, 'test_every_supported_pair_builds__', 'supported'),
                (TestThePairFixture, 'test_every_refused_pair_is_refused_before_teardown__',
                 'refused'),
                (TestTheSizingSweepDisclosure,
                 'test_a_combination_that_is_a_shipped_row_does_not_warn__', 'mapped')):
            with self.subTest(prefix=prefix):
                made = [m for m in vars(cls) if m.startswith(prefix)]
                self.assertEqual(len(CHUNKED[name]), len(made))


class TestTheShippedVerifiedList(unittest.TestCase):
    """The sizing-verified list ships; the verdict it comes from does not.
    It must be exactly the projection of the committed verdict."""

    def test_the_shipped_list_is_the_committed_verdict(self):
        import importlib.util
        import sys

        from btap.modeling.hvac import sizing_verified
        from tests.support import REPO_ROOT
        spec = importlib.util.spec_from_file_location(
            'plant_pair_sweep_for_list', REPO_ROOT / 'scripts' / 'simulate_plant_pairs.py')
        script = importlib.util.module_from_spec(spec)
        sys.modules['plant_pair_sweep_for_list'] = script
        spec.loader.exec_module(script)
        verdict = json.loads((FIXTURES / 'plant_pair_sizing_status.json').read_text(encoding='utf-8'))
        shipped = json.loads(sizing_verified.VERIFIED_PATH.read_text(encoding='utf-8'))
        self.assertEqual(script.verified_payload(verdict), shipped,
                         'regenerate: python3 scripts/simulate_plant_pairs.py --export-verified')
        self.assertTrue(shipped['pairs'])
        self.assertLessEqual(set(shipped['pairs']), set(PAIRS['supported']))

    def test_the_list_names_the_RUNTIME_BASIS_this_tree_computes(self):
        # #282 item 7: the basis the list records is the one the installed
        # package recomputes; in a tree whose builder matches the sealed
        # sources they are equal, or nothing would ever be verified.
        from btap.modeling.hvac import sizing_verified
        shipped = json.loads(sizing_verified.VERIFIED_PATH.read_text(encoding='utf-8'))
        self.assertEqual(
            sizing_verified.runtime_basis_digest(), shipped['runtime_basis_sha256'],
            'a build module moved: prove no build changed and restamp with '
            'PYTHONPATH=src python3 scripts/restamp_runtime_basis.py --note "#NNN: why", '
            'or re-sweep if it refuses (src/btap/modeling/CLAUDE.md, gate 3)')
        self.assertTrue(sizing_verified.verified_pairs())

    def test_a_BUILDER_edit_moves_the_basis(self):
        import shutil
        import tempfile
        from pathlib import Path

        from btap.modeling.hvac import sizing_verified
        package = Path(sizing_verified.__file__).resolve().parents[2]
        sdk = 'test-sdk'
        before = sizing_verified.runtime_basis_digest(package, sdk)
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / 'btap'
            shutil.copytree(package, copy, ignore=shutil.ignore_patterns('__pycache__'))
            self.assertEqual(before, sizing_verified.runtime_basis_digest(copy, sdk),
                             'a byte-identical copy has the same basis')
            builder = copy / 'modeling' / 'hvac' / 'builder.py'
            original = builder.read_text(encoding='utf-8')
            builder.write_text(original + '\n# formatting-only change\n',
                               encoding='utf-8')
            self.assertEqual(before, sizing_verified.runtime_basis_digest(copy, sdk),
                             'comments and formatting do not move the AST basis')
            builder.write_text(original + '\n_BASIS_TEST_VALUE = 1\n',
                               encoding='utf-8')
            self.assertNotEqual(before, sizing_verified.runtime_basis_digest(copy, sdk))
        self.assertNotEqual(before, sizing_verified.runtime_basis_digest(package, 'other-sdk'),
                            'an SDK change moves it too')

    def test_a_moved_basis_means_NOTHING_is_verified(self):
        from unittest import mock

        from btap.modeling.hvac import sizing_verified
        pair = SUPPORTED[0][0]
        self.assertTrue(sizing_verified.is_verified(pair))
        with mock.patch.object(sizing_verified, 'runtime_basis_digest', return_value='0' * 64):
            self.assertFalse(sizing_verified.is_verified(pair))
        self.assertTrue(sizing_verified.is_verified(pair))


@needs_sdk
class TestTheRecordedBuildsReproduce(unittest.TestCase):
    """#205: a restamp is proved by rebuilding every pair and row and matching
    `plant_pair_build_digests.json`. While this tree's basis IS the stamped
    one (TestTheShippedVerifiedList pins that), a sample of builds must match
    them already, through the script's own build, or a proof could never pass
    and a stale record would go unnoticed."""

    def test_a_sample_of_pairs_and_rows_builds_to_its_recorded_digest(self):
        import importlib.util
        import sys

        from btap.modeling.hvac import sizing_verified
        from tests.support import REPO_ROOT
        spec = importlib.util.spec_from_file_location(
            'restamp_runtime_basis_for_sample', REPO_ROOT / 'scripts' / 'restamp_runtime_basis.py')
        script = importlib.util.module_from_spec(spec)
        sys.modules['restamp_runtime_basis_for_sample'] = script
        spec.loader.exec_module(script)
        status = json.loads(script.PAIRS.STATUS.read_text(encoding='utf-8'))
        if sizing_verified.runtime_basis_digest() != status['produced_by']['runtime_basis_sha256']:
            self.skipTest('basis not restamped yet; TestTheShippedVerifiedList fails for that')
        recorded = json.loads(script.DIGESTS.read_text(encoding='utf-8'))
        todo = script.tasks()
        pairs = [t for t in todo if t[0] == 'pair']
        rows = [t for t in todo if t[0] == 'row']
        # Spread over the families, plus MAU fan-coil pairs, whose duplicate
        # ScheduleTypeLimits naming varies run to run (#296).
        sample = (pairs[::150] + [t for t in pairs if t[1]['id'].startswith('mau-fc')][:3]
                  + rows[::25])
        for kind, key, digest in map(script.build_digest, sample):
            with self.subTest(**{kind: key}):
                self.assertEqual(recorded[kind + 's'][key], digest,
                                 'run scripts/restamp_runtime_basis.py --check')


@needs_sdk
class TestTwoLoopChoicesAreMarkedAsTheyBuild(unittest.TestCase):
    """#261 review: the page judged each loop alone, so a two-loop choice the
    build warned about showed no mark. `plant_combinations` now gives the
    page every combination's status; each must equal the build's own."""

    def test_every_combination_on_a_two_loop_row(self):
        import warnings

        from btap._compat import sorted_by_name
        from btap.modeling.hvac import builder
        from tests.support import load_fixture
        row = 'vav-hw-hwbb-gasboiler-scrollchiller'
        probe = load_fixture()
        zones = sorted_by_name(probe.getThermalZones())[:2]
        options = builder.plant_options(probe, row, zones)
        combos = builder.plant_combinations(probe, row, zones, options)
        self.assertEqual((1 + len(options['hw_plant']['supported']))
                         * (1 + len(options['chw_plant']['supported'])), len(combos))
        for key, status in sorted(combos.items()):
            hw, chw = key.split('|')
            kwargs = {k: v for k, v in (('hw_plant', hw), ('chw_plant', chw)) if v}
            with self.subTest(combination=key):
                model = load_fixture()
                these = sorted_by_name(model.getThermalZones())[:2]
                if status == 'refused':
                    with self.assertRaises(ValueError):
                        modeling.build_system(model, row, these, control_zone='heating', **kwargs)
                    continue
                with warnings.catch_warnings():
                    warnings.simplefilter('ignore')
                    result = modeling.build_system(model, row, these, control_zone='heating',
                                                   **kwargs)
                self.assertEqual(status, result.sizing_status or 'row')


@needs_sdk
class TestReviewNits(unittest.TestCase):

    def model(self):
        from btap._compat import sorted_by_name
        from tests.support import load_fixture
        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'bb-hwbb-gasboiler', zones)
        return model, zones

    def test_a_non_string_plant_id_names_no_plant(self):
        model, zones = self.model()
        before = str(model)
        for bad in (['hw-district'], {'id': 'hw-district'}, 7):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'names no plant'):
                modeling.build_system(model, 'bb-hwbb-gasboiler', zones,
                                      remove_existing=True, hw_plant=bad)
            self.assertEqual(before, str(model))

    def test_a_layer_reference_says_what_clears_a_key(self):
        from btap.modeling.hvac import catalog, plants
        from tests.modeling.test_plant_templates import RAW, catalogue
        row = 'mau-fc4-gas-awhp-gasbu-scrollchiller'
        document = {**RAW, 'alias_config': {**RAW['alias_config'],
                                            row: {'hw_plant': 'hw-gas-boiler'}}}
        with catalogue(document), self.assertRaisesRegex(ValueError, '"hw_controls": null'):
            catalog.resolve(row)
        # ...and the remedy it names works.
        document['alias_config'][row] = {'hw_plant': 'hw-gas-boiler', 'hw_controls': None}
        with catalogue(document):
            self.assertEqual('hw-gas-boiler', plants.plant_of(catalog.resolve(row))['hot_water'])
        lift = 'bb-hwbb-awhp-gasbu-lift'
        document['alias_config'] = {**RAW['alias_config'], lift: {'hw_plant': 'hw-gas-boiler'}}
        with catalogue(document), self.assertRaisesRegex(
                ValueError, 'hw_supply cannot be cleared by any layer'):
            catalog.resolve(lift)


if __name__ == '__main__':
    unittest.main()
