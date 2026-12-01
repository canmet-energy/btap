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


if __name__ == '__main__':
    unittest.main()
