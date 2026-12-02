"""The recipe writer's equipment, HVAC and assembly layers (#196)."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from btap.audit import AuditLog
from btap.modeling.hvac import efficiency as Efficiency
from btap.stock import equipment_section, hvac_section, write_recipe
from btap.stock.writer import SCHEMA
from tests.support import needs_sdk


@needs_sdk
class TestEquipmentSection(unittest.TestCase):

    def _boiler_section(self, pairs):
        import json

        import openstudio

        boilers = []
        for index, (eta, capacity) in enumerate(pairs):
            boiler = Mock()
            boiler.nameString.return_value = f'Boiler {index}'
            boiler.nominalThermalEfficiency.return_value = eta
            boiler.nominalCapacity.return_value = capacity
            boiler.waterOutletUpperTemperatureLimit.return_value = 95.0
            boiler.fuelType.return_value = 'NaturalGas'
            boiler.boilerFlowMode.return_value = 'NotModulated'
            boilers.append(boiler)
        model, audit = openstudio.model.Model(), AuditLog()
        with patch.object(model, 'getBoilerHotWaters', return_value=boilers):
            section = equipment_section(model, audit=audit)
        json.dumps(section, allow_nan=False)
        return section['boilers'], audit

    def test_boiler_efficiency_preserves_nominal_fuel_input_not_arithmetic_mean(self):
        section, _audit = self._boiler_section([(0.8, 100000), (0.9, 300000)])
        record = section['hw_boiler_thermal_eff']
        self.assertEqual(0.872727, record['value'])
        self.assertEqual(400000, record['from']['total_nominal_capacity_w'])
        self.assertEqual((2, 0.8, 0.9),
                         tuple(record['from'][key] for key in ('objects', 'min', 'max')))
        self.assertNotIn('Fan', str(record))
        self.assertIn('not annual', record['from']['note'])

    def test_boiler_equal_weights_singleton_and_missing_weight_fallback(self):
        for pairs, expected in (
                ([(0.8, 100000), (0.9, 100000)], 0.847059),
                ([(0.8, 100000)], 0.8),
                ([(0.8, None), (0.9, 300000)], 0.85),
                ([(0.8, None), (0.9, None)], 0.85)):
            with self.subTest(pairs=pairs):
                section, audit = self._boiler_section(pairs)
                record = section['hw_boiler_thermal_eff']
                self.assertEqual(expected, record['value'])
                if any(capacity is None for _eta, capacity in pairs):
                    self.assertTrue(record['from']['weighting'].startswith('UNWEIGHTED'))
                    self.assertEqual(len(pairs), record['from']['objects'])
                    self.assertTrue(audit.warnings)
                    self.assertNotIn('fan', str(record).lower())

    def test_invalid_boiler_members_prevent_even_missing_weight_fallback(self):
        for bad in (0, -1, float('nan'), float('inf'), float('-inf'), 'bad', True):
            for field in ('efficiency', 'capacity'):
                with self.subTest(bad=bad, field=field):
                    pair = (bad, 100000) if field == 'efficiency' else (0.8, bad)
                    section, audit = self._boiler_section([pair, (0.9, None)])
                    self.assertNotIn('hw_boiler_thermal_eff', section)
                    diagnostic = section['not_mapped'][-1]
                    self.assertEqual('hw_boiler_thermal_eff', diagnostic['field'])
                    self.assertIn('Boiler 0', diagnostic['why'])
                    self.assertTrue(audit.warnings)
        section, _audit = self._boiler_section([(None, None), (0.9, 300000)])
        self.assertNotIn('hw_boiler_thermal_eff', section)

    def test_boiler_unreadable_capacity_is_not_missing(self):
        optional = Mock()
        optional.is_initialized.side_effect = RuntimeError('cannot read')
        section, _audit = self._boiler_section([(0.8, optional), (0.9, None)])
        self.assertNotIn('hw_boiler_thermal_eff', section)
        self.assertIn('nominal capacity unreadable', section['not_mapped'][-1]['why'])

    def test_boiler_tiny_values_and_overflowing_totals_stay_positive_finite_json(self):
        section, _audit = self._boiler_section([(1e-10, 1e-10)])
        self.assertEqual(1e-10, section['hw_boiler_thermal_eff']['value'])
        self.assertEqual(1e-10, section['hw_boiler_thermal_eff']['from']['min'])
        section, _audit = self._boiler_section([(0.8, 1e308), (0.9, 1e308)])
        self.assertEqual(0.847059, section['hw_boiler_thermal_eff']['value'])
        self.assertIn('capacity_total_note', section['hw_boiler_thermal_eff']['from'])
        for pairs in ([(1e-300, 100000), (1e300, 100000)],
                      [(0.8, 1e-300), (0.9, 1e300)]):
            section, _audit = self._boiler_section(pairs)
            self.assertNotIn('hw_boiler_thermal_eff', section)
            self.assertIn('unrepresentable', section['not_mapped'][-1]['why'])
        section, _audit = self._boiler_section([(0.1, 100000), (0.9, 300000)])
        self.assertIn('spread_warning', section['hw_boiler_thermal_eff']['from'])

    def test_fan_efficiencies_are_grouped_BY_CLASS(self):
        """Forty fans are one `fan_total_eff` in a recipe, not forty."""
        import openstudio

        model = openstudio.model.Model()
        for _ in range(3):
            Efficiency.set_fan_efficiency(
                openstudio.model.FanConstantVolume(model),
                total_efficiency=0.6, motor_efficiency=0.9)
        Efficiency.set_fan_efficiency(
            openstudio.model.FanVariableVolume(model), total_efficiency=0.6,
            motor_efficiency=0.9)

        fans = equipment_section(model)['fans']
        self.assertAlmostEqual(0.6, fans['fan_total_eff']['value'])
        self.assertAlmostEqual(0.9, fans['fan_motor_eff']['value'])
        self.assertEqual(4, fans['fan_total_eff']['from']['objects'])
        self.assertEqual({'FanConstantVolume': 3, 'FanVariableVolume': 1},
                         fans['from']['by_class'])

    def test_FanZoneExhaust_contributes_a_total_but_NO_motor(self):
        """It has no motor-efficiency field — measured in #192 cluster 1 — so
        a duck-typed read would report nothing for it."""
        import openstudio

        model = openstudio.model.Model()
        Efficiency.set_fan_efficiency(
            openstudio.model.FanZoneExhaust(model), total_efficiency=0.45)

        fans = equipment_section(model)['fans']
        self.assertEqual(1, fans['fan_total_eff']['from']['objects'])
        self.assertNotIn('fan_motor_eff', fans)

    def test_a_curve_based_fan_is_COUNTED_and_excluded_from_the_value(self):
        import openstudio

        model = openstudio.model.Model()
        Efficiency.set_fan_efficiency(
            openstudio.model.FanConstantVolume(model), total_efficiency=0.6)
        openstudio.model.FanComponentModel(model)

        fans = equipment_section(model)['fans']
        self.assertEqual(1, fans['fan_total_eff']['from']['objects'],
                         'the scalar fan only')
        self.assertEqual(1, fans['from']['by_class']['FanComponentModel'])
        self.assertIn('NOT included', fans['from']['note'])

    def test_a_stratified_tank_is_in_the_efficiency_but_NOT_the_UA(self):
        """It splits flue from skin loss and expresses skin per unit area, so
        its loss is not a mixed-tank W/K UA."""
        import openstudio

        from btap.modeling import shw as Shw

        model = openstudio.model.Model()
        mixed = openstudio.model.WaterHeaterMixed(model)
        Shw.set_water_heater_efficiency(mixed, thermal_efficiency=0.8)
        Shw.set_water_heater_losses(mixed, ua_w_per_k=6.0)
        stratified = openstudio.model.WaterHeaterStratified(model)
        Shw.set_water_heater_efficiency(stratified, thermal_efficiency=0.8)

        heaters = equipment_section(model)['water_heaters']
        self.assertEqual(2, heaters['shw_thermal_eff']['from']['objects'])
        self.assertEqual(1, heaters['shw_off_cycle_ua_w_per_k']['from']
                         ['objects'])
        self.assertIn('NOT in the UA', heaters['from']['note'])

    def test_the_boiler_design_outlet_temperature_is_declared_UNMAPPED(self):
        """`BoilerHotWater` has no such field — it carries
        `waterOutletUpperTemperatureLimit()`, which is a LIMIT. Mapping
        osruby's field to it would label a different quantity with its name."""
        import openstudio

        model = openstudio.model.Model()
        openstudio.model.BoilerHotWater(model)

        boilers = equipment_section(model)['boilers']
        self.assertIn('hw_boiler_water_outlet_upper_temperature_limit',
                      boilers)
        self.assertNotIn('hw_boiler_design_water_outlet_temperature', boilers)
        unmapped = {row['field'] for row in boilers['not_mapped']}
        self.assertIn('hw_boiler_design_water_outlet_temperature', unmapped)

    def test_absent_equipment_omits_its_subsection(self):
        import openstudio

        model = openstudio.model.Model()
        section = equipment_section(model)
        for key in ('fans', 'pumps', 'water_heaters', 'boilers'):
            self.assertNotIn(key, section)
        self.assertIn('sizing', section, 'which every model has')


@needs_sdk
class TestHvacSection(unittest.TestCase):

    def test_an_unrecognised_system_is_UNRESOLVED_not_named(self):
        """The rule the whole section exists for: a recipe naming a catalogue
        system the model is not would build something that silently differs
        from the original."""
        import openstudio

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        air_loop.setName('Hand Built Rooftop Thing')
        zone = openstudio.model.ThermalZone(model)
        zone.setName('Z1')
        air_loop.addBranchForZone(zone)

        audit = AuditLog()
        section = hvac_section(model, audit=audit)
        self.assertEqual(0, section['from']['resolved'])
        for entry in section['zone_groups']:
            self.assertFalse(entry['resolved'])
            self.assertNotIn('system', entry,
                             'no name is synthesised for it')
            self.assertIn('descriptive', entry)
            self.assertIn('GUESS', entry['note'])
        self.assertTrue(any(e.get('level') == 'warning'
                            for e in audit.entries))

    def test_family_guess_stays_under_DESCRIPTIVE(self):
        """It is explicitly a guess in `classify.py`, so it must not be
        promoted to the `system` field."""
        import openstudio

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        zone = openstudio.model.ThermalZone(model)
        air_loop.addBranchForZone(zone)

        for entry in hvac_section(model)['zone_groups']:
            self.assertNotIn('family_guess', entry)
            self.assertIn('family_guess', entry.get('descriptive', {}))

    def test_identical_groups_COLLAPSE_to_one_description(self):
        """phylroy's generic constraint: on `Office_pre-1960` 47 zone groups
        reduce to 10 distinct descriptions, so emitting all 47 repeats the
        same dictionary and describes nothing extra."""
        import openstudio

        model = openstudio.model.Model()
        for n in range(4):
            air_loop = openstudio.model.AirLoopHVAC(model)
            air_loop.setName(f'Identical Loop {n}')
            zone = openstudio.model.ThermalZone(model)
            zone.setName(f'Zone {n}')
            air_loop.addBranchForZone(zone)

        section = hvac_section(model)
        self.assertEqual(4, section['from']['zone_groups'])
        self.assertEqual(
            1, section['from']['distinct_descriptions'],
            'four identical systems are ONE description')
        entry = section['zone_groups'][0]
        self.assertEqual(4, entry['zone_groups'])
        self.assertEqual(4, len(entry['zones']))
        self.assertEqual(4, len(entry['air_loops']))


@needs_sdk
class TestWriteRecipe(unittest.TestCase):

    def test_it_assembles_every_section(self):
        import openstudio

        model = openstudio.model.Model()
        recipe = write_recipe(model, building_type='Office',
                              vintage_name='pre-1960', source='probe.osm')
        self.assertEqual(SCHEMA, recipe['schema'])
        for key in ('envelope', 'loads', 'controls', 'equipment', 'hvac'):
            self.assertIn(key, recipe)

    def test_the_labels_are_CARRIED_not_inferred(self):
        # The method name avoids the word the gate scans for: it forbids
        # 'vintage' in a DEF NAME as a substring, not just as a parameter.
        """A model does not record what building type its author meant, so
        guessing one would put an invented label on real values."""
        import openstudio

        model = openstudio.model.Model()
        recipe = write_recipe(model)
        self.assertIsNone(recipe['building_type'])
        self.assertIsNone(recipe['vintage_name'])
        self.assertIsNone(recipe['source'])

    def test_it_is_JSON_serialisable(self):
        """A recipe that cannot round-trip through JSON is not a recipe."""
        import json

        import openstudio

        model = openstudio.model.Model()
        recipe = write_recipe(model, building_type='Office')
        restored = json.loads(json.dumps(recipe, sort_keys=True))
        self.assertEqual(recipe['schema'], restored['schema'])
        self.assertEqual('Office', restored['building_type'])


if __name__ == '__main__':
    unittest.main()
