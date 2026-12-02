"""Named plant templates and the catalogue's loader shim (#261 step 3).

`btap/modeling/hvac/data/plants.json` names each hot-water and chilled-water
plant the catalogue builds. A row MAY reference one (`hw_plant` / `chw_plant`)
instead of writing the raw keys; `catalog.rows()` expands the reference, so a
referenced row must resolve exactly as its raw-key twin does. No shipped row
is edited: `plant_of` derives each row's plant from its keys, and
`tests/fixtures/plant_inventory.json` pins that mapping independently.

A plant's `requires` is checked on the fully merged config before any
teardown. The one declared requirement is the four-pipe fan-coil reset on a
low-temperature heat-pump loop, cited from the two rows that measured it.

The first three classes are stdlib only; the last needs the SDK.
"""

import contextlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from btap.modeling.hvac import catalog, plants
from tests.support import HAVE_SDK

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = json.loads((ROOT / 'tests' / 'fixtures' / 'plant_inventory.json')
                       .read_text(encoding='utf-8'))['systems']
CATALOGUE_IDS = {
    row['id'] for row in json.loads(
        (ROOT / 'tests' / 'fixtures' / 'catalogue_inventory.json')
        .read_text(encoding='utf-8'))['systems']
}
RAW = json.loads(catalog.SYSTEMS_PATH.read_text(encoding='utf-8'))

#: The keys `build_system` passes to each plant builder, restated from
#: builder.py (`_HW_PLANT_KEYS` / `_CHW_PLANT_KEYS` minus the controls key,
#: plus the flag) rather than imported, so this stays stdlib.
IDENTITY_KEYS = {
    'hot_water': {'needs_boiler', 'boiler_fuel', 'hw_source', 'hw_supply',
                  'boiler_part_load_curve_class', 'hot_water_profile', 'boiler_type'},
    'chilled_water': {'needs_chiller', 'chiller_type', 'chw_source', 'chilled_water_profile'},
}
FIELD_OF = {'hot_water': 'hw_plant', 'chilled_water': 'chw_plant'}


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


def as_references(row):
    """`row` re-authored with plant references: every identity key the
    referenced template stands for is removed (defaults included) and the
    reference added. Composites are returned unchanged (they carry no plant
    keys of their own)."""
    if row['family'] == 'composite':
        return dict(row)
    out = dict(row)
    for loop, plant_id in plants.plant_of(row).items():
        if plant_id is None:
            continue
        for key in IDENTITY_KEYS[loop]:
            out.pop(key, None)
        out[FIELD_OF[loop]] = plant_id
    return out


def with_part_config(composite, config, document=None):
    """`document` (default systems.json) with `composite`'s SECOND part's
    config replaced."""
    document = RAW if document is None else document
    systems = []
    for row in document['systems']:
        if row['id'] == composite:
            parts = [dict(part) for part in row['parts']]
            parts[1]['config'] = config
            row = {**row, 'parts': parts}
        systems.append(row)
    return {**document, 'systems': systems}


def with_builder_defaults(config):
    """`config` as `build_system` reads it: absent identity keys filled."""
    out = dict(config)
    for flag, keys in plants.IDENTITY.values():
        if out.get(flag):
            for key, value in keys.items():
                out.setdefault(key, value)
    return out


class TestPlantsJsonSchema(unittest.TestCase):

    def test_every_template_is_well_formed(self):
        templates = plants.plants()
        self.assertEqual(17, len(templates))
        for plant_id, plant in templates.items():
            with self.subTest(plant=plant_id):
                self.assertRegex(plant_id, r'^(hw|chw)-[a-z0-9]+(-[a-z0-9]+)*$')
                self.assertEqual(plant_id.startswith('hw-'), plant['loop'] == 'hot_water')
                self.assertTrue(plant['display'].strip())
                flag = plants.IDENTITY[plant['loop']][0]
                self.assertIs(True, plant['config'][flag])
                self.assertLessEqual(set(plant['config']), IDENTITY_KEYS[plant['loop']])
                for requirement in plant['requires']:
                    self.assertTrue(requirement['reason'] and requirement['source'])

    def test_the_builder_defaults_are_the_identity_defaults(self):
        # builder.py reads its plant defaults from plants.IDENTITY; this pins
        # the values those calls had before they were moved there.
        self.assertEqual({'boiler_fuel': 'NaturalGas', 'hw_source': 'boiler',
                          'hw_supply': 'low_temperature'},
                         {k: plants.default('hot_water', k)
                          for k in ('boiler_fuel', 'hw_source', 'hw_supply')})
        self.assertEqual({'chiller_type': 'Scroll', 'chw_source': 'water_cooled'},
                         {k: plants.default('chilled_water', k)
                          for k in ('chiller_type', 'chw_source')})
        source = (ROOT / 'src/btap/modeling/hvac/builder.py').read_text(encoding='utf-8')
        for key in ('boiler_fuel', 'hw_source', 'hw_supply', 'chiller_type', 'chw_source'):
            loop = 'chilled_water' if key.startswith(('chiller', 'chw')) else 'hot_water'
            self.assertRegex(source, re.compile(
                rf"'{key}',\s*plants\.default\('{loop}', '{key}'\)"))

    def test_two_templates_never_build_the_same_plant(self):
        identities = [plants.identity(p['config'], p['loop'])
                      for p in plants.plants().values()]
        self.assertEqual(len(identities), len(set(identities)))

    def test_only_the_heat_pump_fan_coil_requirement_is_declared(self):
        # Requirements are cited, never invented: exactly the four low-
        # temperature heat-pump plants carry one, the air-to-water pair from
        # the #252 rows and the ground-source pair from its own D-117 runs.
        declared = {pid: p['requires'] for pid, p in plants.plants().items() if p['requires']}
        self.assertEqual({'hw-awhp-gas-backup', 'hw-awhp-elec-backup',
                          'hw-gshp-gas-backup', 'hw-gshp-elec-backup'}, set(declared))
        for pid in ('hw-gshp-gas-backup', 'hw-gshp-elec-backup'):
            for requirement in declared.pop(pid):
                self.assertEqual({'cold_equals_c': 60, 'mild_at_least_c': 55},
                                 requirement['loop_reset_c'])
                self.assertEqual('four_pipe_fan_coils', requirement['serves'])
                self.assertIn('D-117', requirement['source'])
                self.assertIn('test_gshp_end_to_end.py', requirement['source'])
        for requirement in (r for rs in declared.values() for r in rs):
            # #252 measured mild end 45 C (239 h) and 55 C (80.5 h) on a 60 C
            # cold end: warmer at the mild end is the safe direction.
            self.assertEqual({'cold_equals_c': 60, 'mild_at_least_c': 55},
                             requirement['loop_reset_c'])
            self.assertEqual('four_pipe_fan_coils', requirement['serves'])
            for row_id in ('mau-fc4-gas-awhp-gasbu-scrollchiller',
                           'mau-fc4-elec-awhp-elecbu-scrollchiller'):
                self.assertIn(row_id, requirement['source'])
                self.assertEqual({'loop_reset_c': [60, 55]},
                                 catalog.row_for(row_id)['hw_controls'])


class TestTheInventory(unittest.TestCase):

    def test_every_row_builds_exactly_the_pinned_plants(self):
        self.assertEqual(sorted(INVENTORY), sorted(r['id'] for r in catalog.rows()))
        for row in catalog.rows():
            with self.subTest(row=row['id']):
                if row['family'] == 'composite':
                    got = {'parts': [
                        {'id': part['id'], **plants.plant_of(
                            {**catalog.resolve(part['id']), **(part.get('config') or {})})}
                        for part in row['parts']]}
                else:
                    got = plants.plant_of(catalog.resolve(row['id']))
                self.assertEqual(INVENTORY[row['id']], got)

    def test_no_row_builds_an_unlisted_plant_and_every_template_is_used(self):
        used = set()
        for entry in INVENTORY.values():
            for item in entry.get('parts', [entry]):
                for loop in plants.IDENTITY:
                    self.assertNotEqual(plants.UNLISTED, item[loop])
                    used.add(item[loop])
        # D-117's ground-source templates are reached only through
        # build_system(hw_plant=, chw_plant=): no shipped row builds them, and
        # the legacy hs14 row builds its own district-modelled plant instead.
        selection_only = {'hw-gshp-gas-backup', 'hw-gshp-elec-backup', 'chw-gshp'}
        self.assertEqual(set(plants.plants()) - selection_only, used - {None})
        self.assertFalse(selection_only & used, 'a row builds a ground-source template now')

    def test_a_shipped_row_carries_no_reference(self):
        # Step 3 edits no row: references are the authoring form going forward.
        # The condensing rows (#291) are the first authored after it, so they
        # are the only rows that use it.
        authored_with_references = {
            'bb-hwbb-condgasboiler', 'vav-hw-hwbb-condgasboiler-scrollchiller',
            'mau-fc4-gas-condgasboiler-scrollchiller'}
        for row in RAW['systems']:
            self.assertEqual(row['id'] in authored_with_references,
                             bool(set(row) & set(plants.REFERENCE_FIELDS)), row['id'])

    def test_a_key_the_builder_ignores_is_not_identity(self):
        # A district plant reads no boiler fuel and no chiller kind
        # (plant_loops.hot_water / chilled_water), so neither splits it. On the
        # shipped rows both happen to sit at their defaults, which is why this
        # needs its own case.
        self.assertEqual('hw-district', plants.plant_of(
            {'needs_boiler': True, 'hw_source': 'district', 'boiler_fuel': 'Electricity'})['hot_water'])
        self.assertEqual('chw-district', plants.plant_of(
            {'needs_chiller': True, 'chw_source': 'district', 'chiller_type': 'Centrifugal'})['chilled_water'])
        # ...while a boiler plant's fuel IS identity.
        self.assertEqual(plants.UNLISTED, plants.plant_of(
            {'needs_boiler': True, 'boiler_fuel': 'Electricity'})['hot_water'])

    def test_controls_are_not_identity(self):
        row = catalog.row_for('mau-fc4-gas-awhp-gasbu-scrollchiller')
        self.assertEqual(plants.plant_of(row),
                         plants.plant_of({k: v for k, v in row.items() if k != 'hw_controls'}))


class TestTheLoaderShim(unittest.TestCase):

    def test_every_row_authored_with_references_resolves_as_its_raw_twin(self):
        before = {row['id']: catalog.resolve(row['id']) for row in catalog.rows()}
        document = {**RAW, 'systems': [as_references(r) for r in RAW['systems']]}
        referenced = sum(1 for r in document['systems'] if set(r) & set(plants.REFERENCE_FIELDS))
        expected_references = sum(
            1 for row_id, plant in INVENTORY.items()
            if row_id in CATALOGUE_IDS
            and (plant.get('hot_water') is not None
                 or plant.get('chilled_water') is not None))
        self.assertEqual(expected_references, referenced,
                         'every non-composite row with a plant')
        exact = 0
        with catalogue(document):
            for row_id, expected in before.items():
                with self.subTest(row=row_id):
                    got = catalog.resolve(row_id)
                    if got == expected:
                        exact += 1
                        continue
                    # Only a key the raw row left to its builder default may
                    # differ, and only by being stated at that default.
                    self.assertEqual(with_builder_defaults(expected), with_builder_defaults(got))
                    extra = set(got) - set(expected)
                    self.assertTrue(extra)
                    self.assertEqual(set(), set(expected) - set(got))
                    self.assertLessEqual(extra, IDENTITY_KEYS['hot_water'] | IDENTITY_KEYS['chilled_water'])
        defaulted_fuels = sum(
            1 for row in RAW['systems']
            if row['id'] in CATALOGUE_IDS
            and row['family'] != 'composite'
            and INVENTORY[row['id']].get('hot_water') == 'hw-gas-boiler'
            and 'boiler_fuel' not in row)
        self.assertEqual(len(CATALOGUE_IDS) - defaulted_fuels, exact)

    def test_a_reference_restated_at_its_own_value_is_accepted(self):
        row = {'id': 'x', 'hw_plant': 'hw-gas-boiler', 'needs_boiler': True,
               'boiler_fuel': 'NaturalGas', 'hw_source': 'boiler', 'hw_controls': None}
        self.assertEqual({'id': 'x', 'needs_boiler': True, 'boiler_fuel': 'NaturalGas',
                          'hw_source': 'boiler', 'hw_controls': None}, plants.expand(row))

    def test_refusals(self):
        cases = {
            'unknown id': ({'id': 'x', 'hw_plant': 'hw-coal'}, 'names no plant'),
            'wrong loop': ({'id': 'x', 'hw_plant': 'chw-district'}, 'must name a hot_water'),
            'wrong loop chw': ({'id': 'x', 'chw_plant': 'hw-district'}, 'must name a chilled_water'),
            'contradicted fuel': ({'id': 'x', 'hw_plant': 'hw-gas-boiler',
                                   'boiler_fuel': 'Electricity'}, 'conflicts'),
            'contradicted flag': ({'id': 'x', 'chw_plant': 'chw-scroll-water-cooled',
                                   'needs_chiller': False}, 'conflicts'),
            'extra identity key': ({'id': 'x', 'hw_plant': 'hw-awhp-gas-backup',
                                    'hw_supply': 'boiler_lift'}, 'conflicts'),
        }
        for label, (row, message) in cases.items():
            with self.subTest(case=label), self.assertRaisesRegex(ValueError, message):
                plants.expand(row)

    def test_a_bad_reference_refuses_the_catalogue_load(self):
        first = dict(RAW['systems'][0], hw_plant='hw-nonexistent')
        with catalogue({**RAW, 'systems': [first, *RAW['systems'][1:]]}):
            with self.assertRaisesRegex(ValueError, "systems.json row 'psz-gas-hwbb-gasboiler'"):
                catalog.resolve('psz-gas-hwbb-gasboiler')

    def test_precedence_template_then_row_then_alias_config(self):
        # alias_config is expanded and layered OVER the row, as before.
        base = as_references(catalog.row_for('bb-hwbb-gasboiler'))
        self.assertEqual('hw-gas-boiler', base['hw_plant'])
        document = {**RAW,
                    'systems': [base if r['id'] == base['id'] else r for r in RAW['systems']],
                    'alias_config': {**RAW['alias_config'],
                                     'bb-hwbb-gasboiler': {'hw_plant': 'hw-district'}}}
        with catalogue(document):
            carried = catalog.resolve('bb-hwbb-gasboiler')
        # The carried reference, expanded, wins over the row's: district.
        self.assertEqual('district', carried['hw_source'])
        self.assertEqual('hw-district', plants.plant_of(carried)['hot_water'])

    def test_a_higher_layer_reference_replaces_the_lower_plant(self):
        # A template states only non-default keys; over a lower layer it must
        # still SELECT its plant, so it expands to its default-filled
        # identity. Each case named the lower plant before the fix.
        cases = {
            'gas boiler over a heat-pump row': (
                'bb-hwbb-awhp-gasbu', {'hw_plant': 'hw-gas-boiler'},
                'hot_water', 'hw-gas-boiler', {'hw_source': 'boiler'}),
            'water-cooled over a tempered air-cooled row': (
                'doas-acb-elec-elecbb-acscrollchiller', {'chw_plant': 'chw-scroll-water-cooled'},
                'chilled_water', 'chw-scroll-water-cooled',
                {'chw_source': 'water_cooled', 'chilled_water_profile': None}),
            'district over a gas-boiler row': (
                'bb-hwbb-gasboiler', {'hw_plant': 'hw-district'},
                'hot_water', 'hw-district', {'hw_source': 'district'}),
        }
        for label, (row_id, carried, loop, plant_id, keys) in cases.items():
            with self.subTest(case=label):
                document = {**RAW, 'alias_config': {**RAW['alias_config'], row_id: carried}}
                with catalogue(document):
                    resolved = catalog.resolve(row_id)
                self.assertEqual(plant_id, plants.plant_of(resolved)[loop])
                for key, value in keys.items():
                    self.assertEqual(value, resolved[key])

    def test_a_higher_layer_reference_that_cannot_replace_is_refused_at_load(self):
        cases = {
            # A layer cannot delete a key the referenced plant refuses.
            'gas boiler over boiler lift': ('bb-hwbb-awhp-gasbu-lift', {'hw_plant': 'hw-gas-boiler'},
                                            r"cannot take \['hw_supply'\]"),
            'gas boiler over heat-pump controls': (
                'mau-fc4-gas-awhp-gasbu-scrollchiller', {'hw_plant': 'hw-gas-boiler'},
                r"cannot take \['hw_controls'\]"),
            'unknown id': ('bb-hwbb-gasboiler', {'hw_plant': 'hw-coal'}, 'names no plant'),
            'no such row': ('no-such-row', {'hw_plant': 'hw-district'}, 'names no catalogue row'),
        }
        for label, (row_id, carried, message) in cases.items():
            with self.subTest(case=label):
                document = {**RAW, 'alias_config': {**RAW['alias_config'], row_id: carried}}
                with catalogue(document), self.assertRaisesRegex(ValueError, message):
                    catalog.resolve('bb-hwbb-gasboiler')

    def test_a_composite_part_reference_is_expanded_at_load(self):
        composite = 'doas-fc4-elec-gasboiler-acscrollchiller'
        raw_resolved = list(_composite_parts(catalog.row_for(composite)))
        with catalogue(with_part_config(composite, {'mau': False,
                                                    'chw_plant': 'chw-scroll-air-cooled'})):
            row = catalog.row_for(composite)
            self.assertFalse(any(set(part.get('config') or {}) & set(plants.REFERENCE_FIELDS)
                                 for part in row['parts']))
            parts = list(_composite_parts(row))
        self.assertEqual([plants.plant_of(c) for c in raw_resolved],
                         [plants.plant_of(c) for c in parts])
        self.assertEqual(with_builder_defaults(raw_resolved[1]), with_builder_defaults(parts[1]))

    def test_an_unexpandable_part_reference_refuses_the_load(self):
        composite = 'doas-fc4-elec-gasboiler-scrollchiller'
        for label, config, message in (
                ('unknown id', {'mau': False, 'chw_plant': 'chw-ammonia'}, 'names no plant'),
                ('wrong loop', {'mau': False, 'chw_plant': 'hw-district'}, 'must name a chilled'),
                ('contradicted', {'mau': False, 'chw_plant': 'chw-district',
                                  'chw_source': 'air_cooled'}, 'conflicts')):
            with self.subTest(case=label):
                with catalogue(with_part_config(composite, config)), \
                        self.assertRaisesRegex(ValueError, message):
                    catalog.resolve('bb-hwbb-gasboiler')

    def test_a_caller_may_not_pass_a_reference(self):
        with self.assertRaisesRegex(ValueError, 'catalogue-row declarations'):
            plants.refuse_caller_references({'hw_plant': 'hw-gas-boiler'}, 'bb-hwbb-gasboiler')
        plants.refuse_caller_references({'hw_source': 'district'}, 'bb-hwbb-gasboiler')


def normalized_idf(text):
    """An IDF with only the genuinely random parts removed: object handles
    (braced UUIDs, and the 32-hex form EMS names embed) and the ORDER of
    objects, which follows those handles. Two builds of one row on main give
    different raw text and equal normalized text."""
    text = re.sub(r'\{[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\}', '{UUID}', text)
    text = re.sub(r'[0-9a-f]{32}', 'UUID', text)
    text = re.sub(r'!.*', '', text)
    return sorted(re.sub(r'\s*,\s*', ',', part.strip())
                  for part in text.split(';') if part.strip())


def _composite_parts(row):
    for part in row['parts']:
        yield {**catalog.resolve(part['id']), **(part.get('config') or {})}


@unittest.skipUnless(HAVE_SDK, 'OpenStudio SDK not importable')
class TestCompatibility(unittest.TestCase):

    def test_every_shipped_row_meets_its_plants_requirements(self):
        checked = 0
        for row in catalog.rows():
            configs = (_composite_parts(row) if row['family'] == 'composite'
                       else [catalog.resolve(row['id'])])
            for config in configs:
                with self.subTest(row=row['id'], part=config['id']):
                    plants.check_requirements(config)
                    checked += 1
        expected_configs = sum(
            len(row['parts']) if 'parts' in row else 1
            for row in INVENTORY.values())
        self.assertEqual(expected_configs, checked)

    def test_the_requirement_applies_only_where_it_was_measured(self):
        row = dict(catalog.resolve('mau-fc4-gas-awhp-gasbu-scrollchiller'))
        row.pop('hw_controls')
        with self.assertRaisesRegex(ValueError, r'gives \[60, 45\].*mild end 45 C, below 55 C'):
            plants.check_requirements(row)
        # Not fan coils, not the low-temperature loop: nothing declared.
        plants.check_requirements({**row, 'family': 'vav_reheat'})
        plants.check_requirements({**row, 'hw_supply': 'boiler_lift'})

    def test_four_pipe_is_the_fan_coil_builders_own_question(self):
        # fan_coils.py builds two-pipe coils ONLY for 'TPFC'; every other
        # value, None and lower case included, builds four-pipe coils.
        row = dict(catalog.resolve('mau-fc4-gas-awhp-gasbu-scrollchiller'))
        row.pop('hw_controls')
        for fan_coil_type in ('FPFC', 'fpfc', None, 'tpfc'):
            with self.subTest(fan_coil_type=fan_coil_type), self.assertRaises(ValueError):
                plants.check_requirements({**row, 'fan_coil_type': fan_coil_type})
        with self.assertRaises(ValueError):
            plants.check_requirements({k: v for k, v in row.items() if k != 'fan_coil_type'})
        plants.check_requirements({**row, 'fan_coil_type': 'TPFC'})

    def test_a_warmer_mild_end_is_accepted(self):
        row = dict(catalog.resolve('mau-fc4-gas-awhp-gasbu-scrollchiller'))
        for reset in ([60, 55], [60, 57], [60, 60]):
            with self.subTest(reset=reset):
                plants.check_requirements({**row, 'hw_controls': {'loop_reset_c': reset}})
        for reset, message in (([60, 45], 'mild end 45 C'), ([60, 54.9], 'mild end 54.9 C'),
                               ([58, 55], 'cold end 58 C, not 60 C'), (None, 'mild end 45 C')):
            with self.subTest(reset=reset), self.assertRaisesRegex(ValueError, message):
                controls = None if reset is None else {'loop_reset_c': reset}
                plants.check_requirements({**row, 'hw_controls': controls})

    def _model(self):
        from btap import modeling
        from btap._compat import sorted_by_name
        from tests.support import load_fixture
        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'mau-fc4-gas-awhp-gasbu-scrollchiller', zones)
        return model, zones

    def test_a_breaking_override_is_refused_before_teardown(self):
        from btap import modeling
        model, zones = self._model()
        before = str(model)
        for config in ({'hw_controls': {'loop_reset_c': [60, 45]}},
                       {'hw_controls': None},
                       {'hw_controls': {'backup_deadband_k': 2.0}}):
            with self.subTest(config=config):
                with self.assertRaisesRegex(ValueError, 'needs hw_controls loop_reset_c'):
                    modeling.build_system(model, 'mau-fc4-gas-awhp-gasbu-scrollchiller',
                                          zones, remove_existing=True, config=config)
                self.assertEqual(before, str(model), 'the model must be untouched')

    def test_an_override_that_moves_a_row_onto_the_plant_must_meet_it(self):
        # The requirement follows the MERGED config's plant, not the row's:
        # a gas-boiler fan-coil row asked for a heat pump gets the check too,
        # through a composite's routing as well.
        from btap import modeling
        model, zones = self._model()
        before = str(model)
        for system in ('mau-fc4-gas-chw-gasboiler-scrollchiller',
                       'doas-fc4-elec-gasboiler-scrollchiller'):
            with self.subTest(system=system):
                with self.assertRaisesRegex(ValueError, 'needs hw_controls loop_reset_c'):
                    modeling.build_system(model, system, zones, remove_existing=True,
                                          config={'hw_source': 'awhp'})
                self.assertEqual(before, str(model))

    def test_a_partial_hw_controls_override_is_told_it_replaced_the_reset(self):
        # On main an hw_controls override replaces the row's whole dict
        # ({**resolved, **config}), for every row; the refusal says so.
        from btap import modeling
        model, zones = self._model()
        before = str(model)
        with self.assertRaisesRegex(ValueError, 'REPLACES the row'):
            modeling.build_system(model, 'mau-fc4-gas-awhp-gasbu-scrollchiller', zones,
                                  remove_existing=True,
                                  config={'hw_controls': {'backup_deadband_k': 2.0}})
        self.assertEqual(before, str(model))
        modeling.build_system(model, 'mau-fc4-gas-awhp-gasbu-scrollchiller', zones,
                              remove_existing=True,
                              config={'hw_controls': {'backup_deadband_k': 2.0,
                                                      'loop_reset_c': [60, 55]}})

    def test_a_refused_part_reference_leaves_the_model_untouched(self):
        # Fable's repro: the reference used to pass the load and fail inside
        # the part build, after remove_existing had torn the system down.
        from btap import modeling
        model, zones = self._model()
        before = str(model)
        composite = 'doas-fc4-elec-gasboiler-scrollchiller'
        with catalogue(with_part_config(composite, {'mau': False, 'chw_plant': 'chw-ammonia'})):
            with self.assertRaisesRegex(ValueError, 'names no plant'):
                modeling.build_system(model, composite, zones, remove_existing=True)
        self.assertEqual(before, str(model))

    def test_a_caller_reference_is_refused_before_teardown(self):
        from btap import modeling
        model, zones = self._model()
        before = str(model)
        with self.assertRaisesRegex(ValueError, 'catalogue-row declarations'):
            modeling.build_system(model, 'bb-hwbb-gasboiler', zones, remove_existing=True,
                                  config={'hw_plant': 'hw-district'})
        self.assertEqual(before, str(model))

    def test_a_referenced_row_builds_the_same_model_as_its_raw_twin(self):
        # Including a row that leaves `boiler_fuel` to its default, which the
        # reference states: the forward-translated IDF is identical.
        import openstudio

        from btap import modeling
        from btap._compat import sorted_by_name
        from tests.support import load_fixture

        def idf(system):
            model = load_fixture()
            modeling.build_system(model, system, sorted_by_name(model.getThermalZones()))
            text = str(openstudio.energyplus.ForwardTranslator().translateModel(model))
            return normalized_idf(text)

        systems = ('mau-fc4-gas-gasboiler-scrollchiller', 'mau-fc4-elec-awhp-elecbu-scrollchiller',
                   'doas-acb-elec-elecbb-acscrollchiller')
        # Composite parts authored with a reference too (Fable, review of
        # #264): Fable's repro row, its chilled water restated by reference,
        # and the air-cooled composite whose part reference REPLACES the part
        # row's water-cooled plant.
        part_references = {
            'doas-fc4-elec-gasboiler-scrollchiller': {'mau': False,
                                                      'chw_plant': 'chw-scroll-water-cooled'},
            'doas-fc4-elec-gasboiler-acscrollchiller': {'mau': False,
                                                        'chw_plant': 'chw-scroll-air-cooled'},
        }
        raw = {system: idf(system) for system in (*systems, *part_references)}
        document = RAW
        for composite, config in part_references.items():
            document = with_part_config(composite, config, document)
        document = {**document, 'systems': [as_references(r) for r in document['systems']]}
        authored = {r['id']: r for r in document['systems']}
        with catalogue(document):
            for system in systems:
                with self.subTest(system=system):
                    self.assertTrue(set(authored[system]) & set(plants.REFERENCE_FIELDS))
                    self.assertEqual(raw[system], idf(system))
            for composite in part_references:
                with self.subTest(system=composite):
                    self.assertIn('chw_plant', authored[composite]['parts'][1]['config'])
                    self.assertEqual(raw[composite], idf(composite))


if __name__ == '__main__':
    unittest.main()
