import unittest

import btap.modeling as modeling
from btap.modeling.hvac import catalog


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
                'mixed-air make-up air ASHP + CAV gas reheat + '
                'hot water baseboards (gas boiler)',
                '100% OA make-up air ASHP + CAV gas reheat + '
                'hot water baseboards (gas boiler)',
            ),
            'cvrh-ashp-gasrh-elecbb': (
                'mixed-air make-up air ASHP + CAV gas reheat + electric baseboards',
                '100% OA make-up air ASHP + CAV gas reheat + electric baseboards',
            ),
            'cvrh-ashp-elecrh-hwbb-gasboiler': (
                'mixed-air make-up air ASHP + CAV electric reheat + '
                'hot water baseboards (gas boiler)',
                '100% OA make-up air ASHP + CAV electric reheat + '
                'hot water baseboards (gas boiler)',
            ),
            'cvrh-ashp-elecrh-elecbb': (
                'mixed-air make-up air ASHP + CAV electric reheat + electric baseboards',
                '100% OA make-up air ASHP + CAV electric reheat + electric baseboards',
            ),
        }
        rows = {row['id']: row for row in catalog.rows()}
        for system_id, (corrected_alias, old_alias) in aliases.items():
            with self.subTest(system=system_id):
                self.assertIn(corrected_alias, rows[system_id]['aliases'])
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
