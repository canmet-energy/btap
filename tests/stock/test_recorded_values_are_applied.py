"""Recipe values the writer recorded and the reader did not apply (#226).

The shape of #216 and #219: the recipe says one thing and the rebuilt model
does another, with nothing in the account to say so. Each test writes a
recipe from a model built with KNOWN values, applies it to a different target
and reads the TARGET back, because a check on the recipe alone passed against
every one of these defects.

- a heating setback read as occupied from MIDNIGHT gained seven occupied
  hours, and a cooling setup had its two values swapped;
- setpoints were written to every zone, so a plenum that floats in the source
  came back with a thermostat;
- the glazing U travelled and its SHGC and visible transmittance did not, so
  the target kept its own optics while the recipe reported the source's.

The fourth finding, a resolved HVAC group never built, was already closed by
#237 and #321 and is pinned in `test_reader_round_trip.py`.
"""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from btap.audit import AuditLog
from btap.stock import build_from_recipe, write_recipe
from btap.stock.writer import SCHEMA
from tests.support import needs_sdk

HEATING_DAY = [(7.0, 16.0), (18.0, 21.0), (24.0, 16.0)]
COOLING_DAY = [(7.0, 28.0), (18.0, 24.0), (24.0, 28.0)]
# A daytime heating setback: the occupied value sits at both ends of the day.
HEATING_WRAPPED = [(7.0, 21.0), (18.0, 16.0), (24.0, 21.0)]


def _ruleset(model, name, steps):
    import openstudio

    schedule = openstudio.model.ScheduleRuleset(model)
    schedule.setName(name)
    day = schedule.defaultDaySchedule()
    for hour, value in steps:
        day.addValue(openstudio.Time(0, int(hour), 0, 0), value)
    return schedule


def _zones(model, *names):
    import openstudio

    zones = {}
    for name in names:
        zone = openstudio.model.ThermalZone(model)
        zone.setName(name)
        zones[name] = zone
    return zones


def _steps(schedule):
    day = schedule.to_ScheduleRuleset().get().defaultDaySchedule()
    return [(round(t.totalHours(), 4), round(v, 4))
            for t, v in zip(day.times(), day.values())]


def _setpoints(zone):
    thermostat = zone.thermostatSetpointDualSetpoint()
    if thermostat.empty():
        return None
    thermostat = thermostat.get()
    return (_steps(thermostat.heatingSetpointTemperatureSchedule().get()),
            _steps(thermostat.coolingSetpointTemperatureSchedule().get()))


def _source(heating, cooling, *, floating=()):
    """A model whose 'Office' zone carries the two profiles; ``floating``
    zones carry no thermostat at all."""
    import openstudio

    from btap.modeling.hvac import thermostats as Thermostats

    model = openstudio.model.Model()
    zones = _zones(model, 'Office', *floating)
    Thermostats.set_zone_thermostat(
        zones['Office'], heating=_ruleset(model, 'H', heating),
        cooling=_ruleset(model, 'C', cooling))
    return model


@needs_sdk
class TestTheSetbackWindowRoundTrips(unittest.TestCase):

    def _round_trip(self, heating, cooling):
        import openstudio

        recipe = write_recipe(_source(heating, cooling))
        target = openstudio.model.Model()
        zone = _zones(target, 'Office')['Office']
        build_from_recipe(recipe, target)
        return recipe['controls']['thermostats'], _setpoints(zone)

    def test_a_day_setback_is_rebuilt_from_its_START_not_from_midnight(self):
        thermostats, (heating, cooling) = self._round_trip(HEATING_DAY,
                                                            COOLING_DAY)
        self.assertEqual(HEATING_DAY, heating,
                         'occupied from 07:00, not from midnight')
        self.assertEqual(COOLING_DAY, cooling)
        profile = thermostats['heating_setpoint']
        self.assertEqual((7.0, 18.0), (profile['occupied_from_hour'],
                                       profile['occupied_until_hour']))

    def test_a_cooling_SETUP_is_occupied_at_its_LOWER_value(self):
        thermostats, _ = self._round_trip(HEATING_DAY, COOLING_DAY)
        profile = thermostats['cooling_setpoint']
        self.assertEqual(
            (24.0, 28.0, 7.0, 18.0),
            (profile['occupied_c'], profile['setback_c'],
             profile['occupied_from_hour'], profile['occupied_until_hour']),
            'cooling is set UP when unoccupied, so 28 C is the setback')

    def test_an_occupied_window_that_WRAPS_midnight_round_trips(self):
        thermostats, (heating, _) = self._round_trip(HEATING_WRAPPED,
                                                     COOLING_DAY)
        self.assertEqual(HEATING_WRAPPED, heating)
        profile = thermostats['heating_setpoint']
        self.assertEqual((18.0, 7.0), (profile['occupied_from_hour'],
                                       profile['occupied_until_hour']))

    def test_a_hand_authored_pair_is_built_from_BOTH_ends(self):
        import openstudio

        target = openstudio.model.Model()
        zone = _zones(target, 'Office')['Office']
        recipe = {'schema': SCHEMA, 'controls': {'thermostats': {
            'heating_setpoint': {'occupied_c': 21.0, 'setback_c': 16.0,
                                 'occupied_from_hour': 7,
                                 'occupied_until_hour': 18},
            'cooling_setpoint': {'constant_c': 24.0}}}}
        build_from_recipe(recipe, target, audit=AuditLog())
        self.assertEqual(HEATING_DAY, _setpoints(zone)[0])

    def test_a_pair_WITHOUT_its_start_hour_is_skipped_not_guessed(self):
        """A recipe written before #226 records only the window's end."""
        import openstudio

        target = openstudio.model.Model()
        zone = _zones(target, 'Office')['Office']
        recipe = {'schema': SCHEMA, 'controls': {'thermostats': {
            'heating_setpoint': {'occupied_c': 21.0, 'setback_c': 16.0,
                                 'has_setback': True,
                                 'occupied_until_hour': 18.0}}}}
        account = build_from_recipe(recipe, target)
        self.assertTrue(zone.thermostatSetpointDualSetpoint().empty())
        self.assertTrue(any('heating setpoint' in row and 'before #226' in row
                            for row in account['skipped']), account['skipped'])


@needs_sdk
class TestOnlyTheZonesThatCarriedASetpointGetOne(unittest.TestCase):

    def test_a_zone_that_FLOATS_in_the_source_stays_floating(self):
        import openstudio

        recipe = write_recipe(_source(HEATING_DAY, COOLING_DAY,
                                      floating=('Plenum',)))
        target = openstudio.model.Model()
        zones = _zones(target, 'Office', 'Plenum')
        account = build_from_recipe(recipe, target)
        self.assertIsNotNone(_setpoints(zones['Office']))
        self.assertIsNone(_setpoints(zones['Plenum']),
                          'a thermostat on one zone does not license one on '
                          'a zone the source left floating')
        self.assertIn('heating setpoint on 1 zone(s)', account['applied'])
        self.assertTrue(any('no thermostat in the source' in row
                            and 'Plenum' in row for row in account['skipped']))

    def test_an_UNNAMED_zone_is_skipped_when_the_source_was_partial(self):
        import openstudio

        recipe = write_recipe(_source(HEATING_DAY, COOLING_DAY,
                                      floating=('Plenum',)))
        target = openstudio.model.Model()
        zones = _zones(target, 'Office', 'Elsewhere')
        account = build_from_recipe(recipe, target)
        self.assertIsNone(_setpoints(zones['Elsewhere']))
        self.assertTrue(any('does not name' in row and 'Elsewhere' in row
                            for row in account['skipped']))

    def test_EVERY_zone_gets_it_when_the_source_gave_it_to_every_zone(self):
        """The generic case: different geometry, a fully conditioned source."""
        import openstudio

        recipe = write_recipe(_source(HEATING_DAY, COOLING_DAY))
        target = openstudio.model.Model()
        zones = _zones(target, 'North', 'South')
        build_from_recipe(recipe, target)
        for name, zone in zones.items():
            with self.subTest(name):
                self.assertEqual(HEATING_DAY, _setpoints(zone)[0])


@needs_sdk
class TestGlazingOpticsTravelWithTheU(unittest.TestCase):

    def _wall_with_window(self, model, name, u, shgc, vt):
        import openstudio as os

        space = os.model.Space(model)
        space.setName(f'{name} Space')
        pts = [os.Point3d(0, 0, 3), os.Point3d(0, 0, 0),
               os.Point3d(10, 0, 0), os.Point3d(10, 0, 3)]
        wall = os.model.Surface(os.Point3dVector(pts), model)
        wall.setName(f'{name} Wall')
        wall.setSpace(space)
        wall.setSurfaceType('Wall')
        wall.setOutsideBoundaryCondition('Outdoors')
        opaque = os.model.StandardOpaqueMaterial(model)
        opaque.setThickness(0.05)
        opaque.setConductivity(0.1)
        wall.setConstruction(
            os.model.Construction(os.model.OpaqueMaterialVector([opaque])))
        spts = [os.Point3d(2, 0, 2), os.Point3d(2, 0, 1),
                os.Point3d(4, 0, 1), os.Point3d(4, 0, 2)]
        window = os.model.SubSurface(os.Point3dVector(spts), model)
        window.setName(f'{name} Window')
        window.setSurface(wall)
        window.setSubSurfaceType('FixedWindow')
        glazing = os.model.SimpleGlazing(model, u, shgc)
        glazing.setVisibleTransmittance(vt)
        construction = os.model.Construction(model)
        construction.setName(f'{name} Glass')
        construction.setLayers([glazing])
        window.setConstruction(construction)
        return window

    def _optics(self, window):
        glazing = (window.construction().get().to_LayeredConstruction().get()
                   .layers()[0].to_SimpleGlazing().get())
        return (round(glazing.uFactor(), 4),
                round(glazing.solarHeatGainCoefficient(), 4),
                round(glazing.visibleTransmittance().get(), 4))

    def test_the_SOURCE_optics_replace_the_targets(self):
        import openstudio

        source = openstudio.model.Model()
        self._wall_with_window(source, 'Source', 2.2, 0.30, 0.40)
        recipe = write_recipe(source)
        target = openstudio.model.Model()
        window = self._wall_with_window(target, 'Target', 3.5, 0.70, 0.75)
        account = build_from_recipe(recipe, target)
        self.assertEqual((2.2, 0.30, 0.40), self._optics(window))
        self.assertIn('FixedWindow:Outdoors: U 2.2 SHGC 0.3 VT 0.4 on 1 '
                      'sub-surface(s)', account['applied'])

    def test_an_ABSENT_optic_keeps_the_targets_and_says_so(self):
        import openstudio

        target = openstudio.model.Model()
        window = self._wall_with_window(target, 'Target', 3.5, 0.70, 0.75)
        recipe = {'schema': SCHEMA, 'envelope': {'fenestration': {
            'FixedWindow:Outdoors': {'u_si': 2.2, 'shgc': 0.30}}}}
        account = build_from_recipe(recipe, target)
        self.assertEqual((2.2, 0.30, 0.75), self._optics(window))
        self.assertTrue(any('visible_transmittance not in the recipe' in row
                            for row in account['skipped']), account['skipped'])


@needs_sdk
class TestDXCOPRoundTrip(unittest.TestCase):

    def _coil(self, model, name, cop, capacity):
        import openstudio

        coil = openstudio.model.CoilCoolingDXSingleSpeed(model)
        coil.setName(name)
        self.assertTrue(coil.setRatedCOP(cop))
        self.assertTrue(coil.setRatedTotalCoolingCapacity(capacity))
        return coil

    def test_capacity_weighted_cop_reaches_a_different_target_and_preserves_capacity(self):
        import json

        import openstudio

        from btap._compat import opt

        source = openstudio.model.Model()
        self._coil(source, 'Source A', 2.5, 100000)
        self._coil(source, 'Source B', 3.0, 300000)
        recipe = json.loads(json.dumps(write_recipe(source), allow_nan=False))
        record = recipe['equipment']['cooling']['dx_single_speed_cop']
        self.assertEqual(2.857143, record['value'])

        target = openstudio.model.Model()
        target_coils = {
            'Target A': self._coil(target, 'Target A', 1.5, 200000),
            'Target B': self._coil(target, 'Target B', 1.5, 400000),
        }
        capacities = {
            name: opt(coil.ratedTotalCoolingCapacity())
            for name, coil in target_coils.items()
        }
        account = build_from_recipe(recipe, target, audit=AuditLog())
        self.assertIn('DX single-speed COP 2.857143 on 2 coil(s)',
                      account['applied'])
        self.assertEqual([], account['skipped'])
        for name, coil in target_coils.items():
            self.assertEqual(2.857143, coil.ratedCOP())
            self.assertEqual(capacities[name],
                             opt(coil.ratedTotalCoolingCapacity()))

    def test_legacy_bare_scalar_remains_accepted(self):
        import openstudio

        target = openstudio.model.Model()
        coils = [self._coil(target, 'Target A', 1.5, 200000),
                 self._coil(target, 'Target B', 1.5, 400000)]
        recipe = {'schema': SCHEMA, 'equipment': {'cooling': {
            'dx_single_speed_cop': 2.75}}}
        account = build_from_recipe(recipe, target)
        self.assertIn('DX single-speed COP 2.75 on 2 coil(s)',
                      account['applied'])
        self.assertEqual([2.75, 2.75],
                         [coil.ratedCOP() for coil in coils])

    def test_invalid_recipe_cop_is_skipped_before_the_sdk_setter(self):
        import openstudio

        target = openstudio.model.Model()
        coil = self._coil(target, 'Target', 1.5, 200000)
        recipe = {'schema': SCHEMA, 'equipment': {'cooling': {
            'dx_single_speed_cop': {'value': float('nan')}}}}
        audit = AuditLog()
        account = build_from_recipe(recipe, target, audit=audit)
        self.assertEqual(1.5, coil.ratedCOP())
        self.assertIn('DX single-speed COP: must be numeric, finite and '
                      'positive', account['skipped'])
        self.assertTrue(audit.warnings)

    def test_target_setter_refusal_names_the_dx_coil(self):
        import openstudio

        target = openstudio.model.Model()
        refused = Mock()
        refused.nameString.return_value = 'Refused DX'
        refused.setRatedCOP.return_value = False
        recipe = {'schema': SCHEMA, 'equipment': {'cooling': {
            'dx_single_speed_cop': 2.75}}}
        with patch.object(target, 'getCoilCoolingDXSingleSpeeds',
                          return_value=[refused]):
            account = build_from_recipe(recipe, target)
        self.assertIn('DX single-speed COP: Refused DX refused it',
                      account['skipped'])
        self.assertFalse(any(row.startswith('DX single-speed COP ')
                             for row in account['applied']))

    def test_cop_is_applied_to_coils_created_by_hvac_reconstruction(self):
        from btap.modeling import build_system
        from tests.support import load_fixture

        source = load_fixture()
        zones = {zone.nameString(): zone
                 for zone in source.getThermalZones()}
        build_system(source, 'psz-elec-perzone', list(zones.values()))
        source_coils = source.getCoilCoolingDXSingleSpeeds()
        self.assertTrue(source_coils)
        for coil in source_coils:
            self.assertTrue(coil.setRatedCOP(2.75))
            self.assertTrue(coil.setRatedTotalCoolingCapacity(200000))
        recipe = write_recipe(source)

        target = load_fixture()
        self.assertEqual(0, len(target.getCoilCoolingDXSingleSpeeds()))
        account = build_from_recipe(recipe, target)
        target_coils = target.getCoilCoolingDXSingleSpeeds()
        self.assertTrue(target_coils)
        self.assertFalse(account['refused'], account)
        self.assertTrue(any(row.startswith('DX single-speed COP ')
                            for row in account['applied']))
        for coil in target_coils:
            self.assertEqual(2.75, coil.ratedCOP())


@needs_sdk
class TestWeightedEquipmentRoundTrip(unittest.TestCase):

    def test_writer_recipe_reader_applies_weighted_equipment_values(self):
        import json

        import openstudio

        from btap.modeling import shw as Shw

        source = openstudio.model.Model()
        for name, flow, pressure, total, motor in (
                ('Source Fan A', 1.0, 100.0, 0.5, 0.8),
                ('Source Fan B', 3.0, 100.0, 0.75, 0.9)):
            fan = openstudio.model.FanConstantVolume(source)
            fan.setName(name)
            fan.setMaximumFlowRate(flow)
            fan.setPressureRise(pressure)
            fan.setFanTotalEfficiency(total)
            fan.setMotorEfficiency(motor)
        for name, power, efficiency in (
                ('Source Pump A', 1000.0, 0.8),
                ('Source Pump B', 3000.0, 0.9)):
            pump = openstudio.model.PumpConstantSpeed(source)
            pump.setName(name)
            pump.setRatedPowerConsumption(power)
            pump.setMotorEfficiency(efficiency)
        source_heater = openstudio.model.WaterHeaterMixed(source)
        source_heater.setHeaterMaximumCapacity(100000.0)
        Shw.set_water_heater_efficiency(
            source_heater, thermal_efficiency=0.8)
        source_stratified = openstudio.model.WaterHeaterStratified(source)
        self.assertTrue(source_stratified.setHeaterPriorityControl('Simultaneous'))
        source_stratified.setHeater1Capacity(200000.0)
        source_stratified.setHeater2Capacity(100000.0)
        Shw.set_water_heater_efficiency(
            source_stratified, thermal_efficiency=0.9)
        recipe = json.loads(json.dumps(write_recipe(source), allow_nan=False))

        equipment = recipe['equipment']
        self.assertEqual(0.666667,
                         equipment['fans']['fan_total_eff']['value'])
        self.assertEqual(0.866667,
                         equipment['fans']['fan_motor_eff']['value'])
        self.assertEqual(0.875,
                         equipment['pumps']['pump_motor_eff']['value'])
        self.assertEqual(0.872727,
                         equipment['water_heaters']['shw_thermal_eff']['value'])

        target = openstudio.model.Model()
        target_fans = [
            openstudio.model.FanConstantVolume(target),
            openstudio.model.FanConstantVolume(target),
        ]
        target_pumps = [
            openstudio.model.PumpConstantSpeed(target),
            openstudio.model.PumpConstantSpeed(target),
        ]
        target_mixed = openstudio.model.WaterHeaterMixed(target)
        target_stratified = openstudio.model.WaterHeaterStratified(target)
        account = build_from_recipe(recipe, target, audit=AuditLog())

        self.assertFalse(account['refused'])
        self.assertTrue(all('mixed-tank W/K UA' in row
                            for row in account['skipped']), account)
        for fan in target_fans:
            self.assertEqual(0.666667, fan.fanTotalEfficiency())
            self.assertEqual(0.866667, fan.motorEfficiency())
        for pump in target_pumps:
            self.assertEqual(0.875, pump.motorEfficiency())
        self.assertEqual(0.872727, target_mixed.heaterThermalEfficiency().get())
        self.assertEqual(0.872727,
                         target_stratified.heaterThermalEfficiency())


@needs_sdk
class TestBoilerEfficiencyRoundTrip(unittest.TestCase):

    def _target(self):
        import openstudio

        model = openstudio.model.Model()
        boilers = {}
        for name in ('Target A', 'Target B'):
            boiler = openstudio.model.BoilerHotWater(model)
            boiler.setName(name)
            boiler.setNominalCapacity(250000)
            boiler.setNominalThermalEfficiency(0.7)
            boilers[name] = boiler
        return model, boilers

    def test_writer_json_reader_applies_every_target_without_changing_other_fields(self):
        import json

        import openstudio

        source = openstudio.model.Model()
        for eta, capacity in ((0.8, 100000), (0.9, 300000)):
            boiler = openstudio.model.BoilerHotWater(source)
            boiler.setNominalThermalEfficiency(eta)
            boiler.setNominalCapacity(capacity)
        recipe = json.loads(json.dumps(write_recipe(source), allow_nan=False))
        target, boilers = self._target()
        before = {name: (boiler.nominalCapacity().get(), boiler.fuelType(),
                         boiler.waterOutletUpperTemperatureLimit(),
                         boiler.normalizedBoilerEfficiencyCurve().empty())
                  for name, boiler in boilers.items()}
        account = build_from_recipe(recipe, target)
        self.assertIn('boiler thermal efficiency on 2 boiler(s)', account['applied'])
        for name, boiler in boilers.items():
            self.assertEqual(0.872727, boiler.nominalThermalEfficiency())
            self.assertEqual(before[name], (
                boiler.nominalCapacity().get(), boiler.fuelType(),
                boiler.waterOutletUpperTemperatureLimit(),
                boiler.normalizedBoilerEfficiencyCurve().empty()))
        self.assertEqual(0.872727, write_recipe(target)['equipment']['boilers']
                         ['hw_boiler_thermal_eff']['value'])

    def test_omitted_invalid_and_legacy_recipe_values(self):
        for value in (None, {}, {'value': None}, 0, -1, float('nan'), float('inf'),
                      'bad', True, 0.82, {'value': 0.83}):
            with self.subTest(value=value):
                target, boilers = self._target()
                record = {'hw_boiler_thermal_eff': value}
                if value is None:
                    record = {'not_mapped': [
                        {'field': 'hw_boiler_thermal_eff', 'why': 'Source A: invalid capacity'}]}
                recipe = {'schema': SCHEMA, 'equipment': {'boilers': record}}
                audit = AuditLog()
                account = build_from_recipe(recipe, target, audit=audit)
                valid = value == 0.82 or value == {'value': 0.83}
                expected = (value if isinstance(value, float) else value['value']) if valid else 0.7
                for boiler in boilers.values():
                    self.assertEqual(expected, boiler.nominalThermalEfficiency())
                if not valid:
                    self.assertTrue(account['skipped'])
                    self.assertTrue(audit.warnings)

    def test_missing_capacity_fallback_and_spread_are_disclosed_on_read(self):
        import openstudio

        source = openstudio.model.Model()
        for eta in (0.4, 0.9):
            boiler = openstudio.model.BoilerHotWater(source)
            boiler.setNominalThermalEfficiency(eta)
            boiler.autosizeNominalCapacity()
        recipe = write_recipe(source)
        target, boilers = self._target()
        audit = AuditLog()
        build_from_recipe(recipe, target, audit=audit)
        self.assertTrue(any('UNWEIGHTED' in entry['action'] for entry in audit.warnings))
        self.assertTrue(any('lossy' in entry['action'] for entry in audit.warnings))
        for boiler in boilers.values():
            self.assertEqual(0.65, boiler.nominalThermalEfficiency())

    def test_named_setter_refusals_do_not_hide_partial_success(self):
        for success in (True, False):
            with self.subTest(success=success):
                target, _boilers = self._target()
                accepted, refused = Mock(), Mock()
                accepted.nameString.return_value = 'Accepted'
                accepted.setNominalThermalEfficiency.return_value = success
                refused.nameString.return_value = 'Refused'
                refused.setNominalThermalEfficiency.return_value = False
                recipe = {'schema': SCHEMA, 'equipment': {'boilers': {
                    'hw_boiler_thermal_eff': 0.82}}}
                with patch.object(target, 'getBoilerHotWaters', return_value=[accepted, refused]):
                    account = build_from_recipe(recipe, target)
                self.assertIn('boiler thermal efficiency: Refused refused it', account['skipped'])
                self.assertEqual(success, 'boiler thermal efficiency on 1 boiler(s)'
                                 in account['applied'])
                if not success:
                    self.assertIn('boiler thermal efficiency: Accepted refused it', account['skipped'])

    def test_efficiency_reaches_the_boiler_created_by_real_hvac_reconstruction(self):
        from btap.modeling import build_system
        from tests.support import load_fixture

        source = load_fixture()
        zones = {zone.nameString(): zone for zone in source.getThermalZones()}
        build_system(source, 'psz-gas-hwbb-gasboiler', list(zones.values()))
        for boiler in source.getBoilerHotWaters():
            boiler.setNominalThermalEfficiency(0.81)
            boiler.setNominalCapacity(100000)
        recipe = write_recipe(source)
        self.assertTrue(recipe['hvac']['zone_groups'])
        target = load_fixture()
        self.assertEqual(0, len(target.getBoilerHotWaters()))
        account = build_from_recipe(recipe, target)
        self.assertFalse(account['refused'], account)
        self.assertGreater(len(target.getBoilerHotWaters()), 0)
        for boiler in target.getBoilerHotWaters():
            self.assertEqual(0.81, boiler.nominalThermalEfficiency())
        self.assertTrue(any(row.startswith('HVAC ') for row in account['applied']))
        self.assertTrue(any(row.startswith('boiler thermal efficiency on ')
                            for row in account['applied']))


if __name__ == '__main__':
    unittest.main()
