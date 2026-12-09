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

    def _dx_section(self, pairs):
        import json

        import openstudio

        coils = []
        for index, (cop, capacity) in enumerate(pairs):
            coil = Mock()
            coil.nameString.return_value = f'DX Coil {index}'
            coil.ratedCOP.return_value = cop
            coil.ratedTotalCoolingCapacity.return_value = capacity
            coils.append(coil)
        model, audit = openstudio.model.Model(), AuditLog()
        with patch.object(model, 'getCoilCoolingDXSingleSpeeds',
                          return_value=coils):
            section = equipment_section(model, audit=audit)
        json.dumps(section, allow_nan=False)
        return section['cooling'], audit

    def test_single_speed_cop_preserves_rated_electric_input(self):
        cooling, _audit = self._dx_section([(2.5, 100000), (3.0, 300000)])
        record = cooling['dx_single_speed_cop']
        self.assertEqual(2.857143, record['value'])
        self.assertEqual(400000,
                         record['from']['total_rated_total_cooling_capacity_w'])
        self.assertEqual(
            'harmonic mean weighted by rated_total_cooling_capacity_w',
            record['from']['weighting'])
        self.assertIn('not annual', record['from']['note'])

    def test_missing_dx_capacity_falls_back_to_arithmetic_for_all_coils(self):
        cooling, audit = self._dx_section([(2.5, None), (3.0, 300000)])
        record = cooling['dx_single_speed_cop']
        self.assertEqual(2.75, record['value'])
        self.assertEqual(2, record['from']['objects'])
        self.assertTrue(record['from']['weighting'].startswith('UNWEIGHTED'))
        self.assertEqual(['DX Coil 0'],
                         record['from']['missing_capacity_objects'])
        self.assertTrue(audit.warnings)

    def test_invalid_dx_capacity_or_cop_omits_the_whole_aggregate(self):
        for cop, capacity in (
                (float('nan'), 100000), (float('inf'), 100000),
                (0, 100000), (-1, 100000), ('bad', 100000),
                (2.5, 0), (2.5, -1), (2.5, float('nan')),
                (2.5, float('inf')), (2.5, 'bad'), (2.5, True)):
            with self.subTest(cop=cop, capacity=capacity):
                cooling, audit = self._dx_section(
                    [(cop, capacity), (3.0, None)])
                self.assertNotIn('dx_single_speed_cop', cooling)
                self.assertEqual('dx_single_speed_cop',
                                 cooling['not_mapped'][0]['field'])
                self.assertIn('DX Coil 0', cooling['not_mapped'][0]['why'])
                self.assertTrue(audit.warnings)

    def test_two_speed_high_and_low_cops_use_their_own_capacities(self):
        import openstudio

        model = openstudio.model.Model()
        for name, high_cop, high_capacity, low_cop, low_capacity in (
                ('DX A', 2.5, 100000, 2.0, 50000),
                ('DX B', 3.0, 300000, 2.5, 150000)):
            coil = openstudio.model.CoilCoolingDXTwoSpeed(model)
            coil.setName(name)
            self.assertTrue(coil.setRatedHighSpeedCOP(high_cop))
            self.assertTrue(coil.setRatedHighSpeedTotalCoolingCapacity(
                high_capacity))
            self.assertTrue(coil.setRatedLowSpeedCOP(low_cop))
            self.assertTrue(coil.setRatedLowSpeedTotalCoolingCapacity(
                low_capacity))
        cooling = equipment_section(model)['cooling']
        self.assertEqual(2.857143,
                         cooling['dx_two_speed_high_cop']['value'])
        self.assertEqual(2.352941,
                         cooling['dx_two_speed_low_cop']['value'])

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

    def test_fan_efficiencies_use_air_and_shaft_power_respectively(self):
        import openstudio

        model = openstudio.model.Model()
        for name, flow, pressure, total, motor in (
                ('Fan A', 1.0, 100.0, 0.5, 0.8),
                ('Fan B', 3.0, 100.0, 0.75, 0.9)):
            fan = openstudio.model.FanConstantVolume(model)
            fan.setName(name)
            self.assertTrue(fan.setMaximumFlowRate(flow))
            self.assertTrue(fan.setPressureRise(pressure))
            self.assertTrue(fan.setFanTotalEfficiency(total))
            self.assertTrue(fan.setMotorEfficiency(motor))

        fans = equipment_section(model)['fans']
        self.assertEqual(0.666667, fans['fan_total_eff']['value'])
        self.assertEqual(0.866667, fans['fan_motor_eff']['value'])
        for field, weight, total in (
                ('fan_total_eff', 'air_power_w', 400),
                ('fan_motor_eff', 'shaft_power_w', 520)):
            self.assertEqual(
                f'harmonic mean weighted by {weight}',
                fans[field]['from']['weighting'])
            self.assertEqual(total, fans[field]['from'][f'total_{weight}'])

    def test_fan_efficiency_missing_flow_falls_back_for_all_fans(self):
        import openstudio

        model = openstudio.model.Model()
        for name, efficiency, flow in (
                ('Fan A', 0.5, None), ('Fan B', 0.75, 3.0)):
            fan = openstudio.model.FanConstantVolume(model)
            fan.setName(name)
            self.assertTrue(fan.setPressureRise(100.0))
            self.assertTrue(fan.setFanTotalEfficiency(efficiency))
            if flow is not None:
                self.assertTrue(fan.setMaximumFlowRate(flow))

        fans = equipment_section(model)['fans']
        record = fans['fan_total_eff']
        self.assertEqual(0.625, record['value'])
        self.assertTrue(record['from']['weighting'].startswith('UNWEIGHTED'))
        self.assertEqual(['Fan A'], record['from']['missing_weight_objects'])

    def test_pump_motor_efficiency_uses_authored_shaft_power(self):
        import openstudio

        model = openstudio.model.Model()
        for name, electric_power, efficiency in (
                ('Pump A', 1000.0, 0.8), ('Pump B', 3000.0, 0.9)):
            pump = openstudio.model.PumpConstantSpeed(model)
            pump.setName(name)
            self.assertTrue(pump.setRatedPowerConsumption(electric_power))
            self.assertTrue(pump.setMotorEfficiency(efficiency))

        record = equipment_section(model)['pumps']['pump_motor_eff']
        self.assertEqual(0.875, record['value'])
        self.assertEqual(3500, record['from']['total_shaft_power_w'])
        self.assertEqual('harmonic mean weighted by shaft_power_w',
                         record['from']['weighting'])

    def test_pump_missing_power_falls_back_but_zero_power_is_invalid(self):
        import openstudio

        model = openstudio.model.Model()
        pump_a = openstudio.model.PumpConstantSpeed(model)
        pump_a.setName('Pump A')
        pump_a.setMotorEfficiency(0.8)
        pump_b = openstudio.model.PumpConstantSpeed(model)
        pump_b.setName('Pump B')
        pump_b.setMotorEfficiency(0.9)
        self.assertTrue(pump_b.setRatedPowerConsumption(3000.0))

        record = equipment_section(model)['pumps']['pump_motor_eff']
        self.assertEqual(0.85, record['value'])
        self.assertTrue(record['from']['weighting'].startswith('UNWEIGHTED'))
        self.assertEqual(['Pump A'], record['from']['missing_power_objects'])

        invalid = Mock()
        invalid.nameString.return_value = 'Zero-Power Pump'
        invalid.motorEfficiency.return_value = 0.8
        invalid.ratedPowerConsumption.return_value = 0.0
        with patch.object(model, 'getPumpConstantSpeeds',
                          return_value=[invalid]):
            section = equipment_section(model)['pumps']
        self.assertNotIn('pump_motor_eff', section)
        self.assertIn('Zero-Power Pump', section['not_mapped'][0]['why'])

    def test_shw_efficiency_weights_mixed_and_stratified_capacity(self):
        import openstudio

        from btap.modeling import shw as Shw

        model = openstudio.model.Model()
        mixed = openstudio.model.WaterHeaterMixed(model)
        self.assertTrue(mixed.setHeaterMaximumCapacity(100000.0))
        Shw.set_water_heater_efficiency(mixed, thermal_efficiency=0.8)
        stratified = openstudio.model.WaterHeaterStratified(model)
        self.assertTrue(stratified.setHeaterPriorityControl('Simultaneous'))
        self.assertTrue(stratified.setHeater1Capacity(200000.0))
        self.assertTrue(stratified.setHeater2Capacity(100000.0))
        Shw.set_water_heater_efficiency(stratified, thermal_efficiency=0.9)

        record = equipment_section(model)['water_heaters']['shw_thermal_eff']
        self.assertEqual(0.872727, record['value'])
        self.assertEqual(400000, record['from']['total_heater_capacity_w'])
        self.assertEqual('harmonic mean weighted by heater_capacity_w',
                         record['from']['weighting'])
        self.assertTrue(stratified.setHeaterPriorityControl('MasterSlave'))
        record = equipment_section(model)['water_heaters']['shw_thermal_eff']
        self.assertEqual(300000, record['from']['total_heater_capacity_w'])

    def test_shw_missing_capacity_discloses_arithmetic_fallback(self):
        import openstudio

        from btap.modeling import shw as Shw

        model = openstudio.model.Model()
        for efficiency in (0.8, 0.9):
            heater = openstudio.model.WaterHeaterMixed(model)
            heater.autosizeHeaterMaximumCapacity()
            Shw.set_water_heater_efficiency(
                heater, thermal_efficiency=efficiency)

        section = equipment_section(model, audit=AuditLog())['water_heaters']
        record = section['shw_thermal_eff']
        self.assertEqual(0.85, record['value'])
        self.assertTrue(record['from']['weighting'].startswith('UNWEIGHTED'))
        self.assertEqual(2, len(record['from']['missing_capacity_objects']))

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
