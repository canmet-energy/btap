import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import MappingProxyType, SimpleNamespace
from unittest import mock

import btap.modeling as modeling
from btap.audit import AuditLog
from btap.modeling.hvac import build_record, catalog, plants


class TestCatalog(unittest.TestCase):
    def test_list_all(self):
        rows = modeling.systems()
        self.assertGreaterEqual(len(rows), 8)
        self.assertTrue(all(r.get('id') and r.get('display') and r.get('family') for r in rows))

    def test_list_filtered(self):
        gas = modeling.systems(filter='Gas')
        self.assertTrue(gas)
        self.assertTrue(
            all('gas' in ' '.join([r['id'], r['display'], r['legacy_name'], *r['aliases']]).lower()
                for r in gas),
            'filter matches id, display, legacy or retired canonical names, case-insensitively')

        psz = modeling.systems(family='psz')
        self.assertTrue(psz)
        self.assertTrue(all(r['family'] == 'psz' for r in psz))

    def test_resolve_merges_sizing_block(self):
        config = catalog.resolve('PSZ RTU Gas and DX Coils and Hot Water Baseboard')
        self.assertEqual('psz', config['family'])
        self.assertEqual('Gas', config['heating_coil_type'])
        self.assertEqual(True, config['needs_boiler'])
        self.assertIsInstance(config['sizing'], dict)
        self.assertEqual('TemperatureDifference',
                         config['sizing']['zone_cooling_design_supply_air_temperature_input_method'])
        self.assertEqual(1.1, config['sizing']['zone_cooling_sizing_factor'])

    def test_cached_catalogue_is_deeply_frozen_and_public_configs_are_independent(self):
        row = catalog.row_for('mau-fc4-gas-awhp-gasbu-scrollchiller')
        self.assertIsInstance(row['hw_controls']['loop_reset_c'], tuple)
        with self.assertRaises(TypeError):
            row['hw_controls']['loop_reset_c'] = (60, 57)
        with self.assertRaises(TypeError):
            catalog.index()['mau-fc4-gas-awhp-gasbu-scrollchiller'] = {}

        first = catalog.resolve(row['id'])
        second = catalog.resolve(row['id'])
        first['hw_controls']['loop_reset_c'][1] = 57
        self.assertEqual([60, 55], second['hw_controls']['loop_reset_c'])
        self.assertIsInstance(second['hw_controls']['loop_reset_c'], list)

    def test_plants_cache_is_deeply_frozen_and_identity_accepts_mappings(self):
        template = plants.plants()['hw-awhp-gas-backup']
        with self.assertRaises(TypeError):
            template['requires'][0]['loop_reset_c']['cold_equals_c'] = 59
        by_identity = plants._templates_by_identity()
        with self.assertRaises(TypeError):
            by_identity[next(iter(by_identity))] = {}

        profile = {'name': 'custom', 'temperatures': {'values': [40, 45]}}
        frozen_profile = MappingProxyType({
            'name': profile['name'],
            'temperatures': MappingProxyType({'values': (40, 45)}),
        })
        config = {'needs_boiler': True, 'hot_water_profile': profile}
        frozen_config = MappingProxyType({
            'needs_boiler': True, 'hot_water_profile': frozen_profile,
        })
        self.assertEqual(plants.identity(config, 'hot_water'),
                         plants.identity(frozen_config, 'hot_water'))

    def test_concurrent_initialization_never_exposes_half_the_plant_cache(self):
        state_ready = Event()
        allow_publish = Event()
        pause_lock = Lock()
        paused = False
        real_freeze = plants.freeze_json

        def pause_before_identity_index_freeze(value):
            nonlocal paused
            frozen = real_freeze(value)
            if value and isinstance(next(iter(value)), tuple):
                with pause_lock:
                    should_pause = not paused
                    paused = True
                if should_pause:
                    state_ready.set()
                    if not allow_publish.wait(timeout=5):
                        raise TimeoutError('timed out waiting to publish plant indexes')
            return frozen

        config = {
            'needs_boiler': True,
            'hw_source': 'boiler',
            'boiler_fuel': 'NaturalGas',
        }
        with (mock.patch.object(plants, '_cache_state', None),
              mock.patch.object(plants, 'freeze_json', pause_before_identity_index_freeze),
              ThreadPoolExecutor(max_workers=2) as workers):
            initializer = workers.submit(plants._templates_by_identity)
            self.assertTrue(state_ready.wait(timeout=5), 'initializer did not reach publication')
            try:
                reader = workers.submit(plants.plant_of, config)
                self.assertIsNotNone(reader.result(timeout=5)['hot_water'])
            finally:
                allow_publish.set()
            self.assertTrue(initializer.result(timeout=5))

    def test_plant_loop_control_and_profile_readers_accept_mappings(self):
        from btap.modeling.hvac.systems import plant_loops

        controls = MappingProxyType({'loop_reset_c': (60, 55)})
        resolved = plant_loops.heat_pump_controls('low_temperature', controls)
        self.assertEqual((60.0, 55.0), resolved['loop_reset_c'])

        profile = MappingProxyType({
            'name': 'custom',
            'design_exit_temperature': 40,
            'design_temperature_difference': 5,
            'setpoint_temperature': 40,
        })
        self.assertEqual(
            40.0,
            plant_loops._normalize_temperature_profile(profile, 'hot_water')[
                'design_exit_temperature'])

    def test_select_thaws_nested_config_values(self):
        config = MappingProxyType({
            'needs_boiler': True,
            'hw_source': 'boiler',
            'boiler_fuel': 'NaturalGas',
            'hw_controls': MappingProxyType({'loop_reset_c': (60, 55)}),
        })
        selected = plants.select(
            config, {'hw_plant': 'hw-awhp-gas-backup'}, 'test config')
        self.assertEqual([60, 55], selected['hw_controls']['loop_reset_c'])
        selected['hw_controls']['loop_reset_c'][1] = 57
        self.assertEqual((60, 55), config['hw_controls']['loop_reset_c'])

    def test_build_record_serializes_deeply_frozen_alias_overrides(self):
        carried = MappingProxyType({
            'hw_controls': MappingProxyType({'loop_reset_c': (60, 55)}),
        })
        record = build_record.describe(
            'system-id', [], carried=carried,
            selection=MappingProxyType({'hw_plant': 'hw-awhp-gas-backup'}))
        json.dumps(record)
        self.assertEqual([60, 55], record['config']['hw_controls']['loop_reset_c'])
        record['config']['hw_controls']['loop_reset_c'][1] = 57
        self.assertEqual((60, 55), carried['hw_controls']['loop_reset_c'])

    def test_audit_serializes_cached_alias_overrides(self):
        audit = AuditLog()
        modeling._record_hvac_build(
            'psz-gas-hwbb-gasboiler-necbs4', [],
            SimpleNamespace(plant_selection={}, sizing_status='verified',
                            ground_loops=[], air_loops=[]),
            {}, audit, replaced=False)
        entry = next(e for e in audit.entries if 'legacy name' in e['action'])
        self.assertEqual({'sys_abbr': 'sys_4'}, entry['inputs']['config'])
        json.dumps(audit.entries)

    def test_reference_hp_mau_rows_use_a_dedicated_mixed_air_sizing_preset(self):
        expected_ids = {
            'cvrh-ashp-gasrh-hwbb-gasboiler',
            'cvrh-ashp-gasrh-elecbb',
            'cvrh-ashp-elecrh-hwbb-gasboiler',
            'cvrh-ashp-elecrh-elecbb',
        }
        rows = {row['id']: row for row in catalog.rows()}
        mixed_air_rows = {
            row['id'] for row in catalog.rows()
            if row['id'].startswith('cvrh-ashp-')
        }
        self.assertEqual(expected_ids, mixed_air_rows)
        self.assertEqual(expected_ids, {
            row['id'] for row in catalog.rows()
            if row.get('sizing') == 'necb_mau_hp_mixed_air'
        })

        mixed = catalog.sizing_blocks()['necb_mau_hp_mixed_air']
        original = dict(catalog.sizing_blocks()['necb_mau_hp'])
        original.pop('comment')
        mixed_values = dict(mixed)
        mixed_values.pop('comment')
        original['all_outdoor_air_in_cooling'] = False
        original['all_outdoor_air_in_heating'] = False
        self.assertEqual(original, mixed_values)
        self.assertEqual('Total', mixed['type_of_load_to_size_on'])

        for system_id in expected_ids:
            row = rows[system_id]
            config = catalog.resolve(system_id)
            self.assertEqual('necb_mau_hp_mixed_air', row['sizing'])
            self.assertEqual(row['legacy_name'], config['legacy_name'])
            self.assertEqual(mixed, config['sizing'])

        # Preserve the shared full-OA preset and its ordinary System 1 users.
        self.assertTrue(catalog.sizing_blocks()['necb_mau_hp']['all_outdoor_air_in_cooling'])
        self.assertTrue(catalog.sizing_blocks()['necb_mau_hp']['all_outdoor_air_in_heating'])
        self.assertEqual('necb_mau_ptac', rows['mau-ptac-elec-elecbb']['sizing'])
        self.assertTrue(all(row['sizing'] == 'necb_psz_hp'
                            for row in rows.values()
                            if row['id'].startswith('psz-ashp-')))

    def test_mixed_air_aliases_replace_the_old_full_outdoor_air_claim(self):
        aliases = {
            'cvrh-ashp-gasrh-hwbb-gasboiler': (
                'mixed-air CAV-reheat ASHP + gas reheat + '
                'hot water baseboards (gas boiler)',
                '100% OA make-up air ASHP + CAV gas reheat + '
                'hot water baseboards (gas boiler)',
            ),
            'cvrh-ashp-gasrh-elecbb': (
                'mixed-air CAV-reheat ASHP + gas reheat + electric baseboards',
                '100% OA make-up air ASHP + CAV gas reheat + electric baseboards',
            ),
            'cvrh-ashp-elecrh-hwbb-gasboiler': (
                'mixed-air CAV-reheat ASHP + electric reheat + '
                'hot water baseboards (gas boiler)',
                '100% OA make-up air ASHP + CAV electric reheat + '
                'hot water baseboards (gas boiler)',
            ),
            'cvrh-ashp-elecrh-elecbb': (
                'mixed-air CAV-reheat ASHP + electric reheat + electric baseboards',
                '100% OA make-up air ASHP + CAV electric reheat + electric baseboards',
            ),
        }
        rows = {row['id']: row for row in catalog.rows()}
        for system_id, (corrected_alias, old_alias) in aliases.items():
            with self.subTest(system=system_id):
                self.assertEqual((corrected_alias,), tuple(rows[system_id]['aliases']))
                self.assertEqual(system_id, catalog.resolve(corrected_alias)['id'])
                self.assertEqual(system_id, catalog.resolve(rows[system_id]['legacy_name'])['id'])
                with self.assertRaisesRegex(ValueError, 'unknown system name'):
                    catalog.resolve(old_alias)

    def test_unknown_name_raises_with_suggestions(self):
        with self.assertRaises(ValueError) as ctx:
            catalog.resolve('PSZ Gas Rooftop Thing')
        self.assertRegex(str(ctx.exception), r'unknown system name')
        self.assertRegex(str(ctx.exception), r'PSZ RTU')  # suggestions included


if __name__ == '__main__':
    unittest.main()
