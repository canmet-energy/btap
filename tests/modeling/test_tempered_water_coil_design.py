"""Water coils on a tempered chilled-water loop are designed for air the water can make (#269).

The remote plant-pair sweep found 94 pairs with two Severe errors each, all on
`chw-scroll-air-cooled-tempered` (15 C water): fan coils whose design UA
could not be calculated and a VAV coil controller that could not reach a 13 C
supply setpoint. `btap.modeling.hvac.systems.water_coil_design` bounds the
design (and the air-loop setpoint) by the loop's declared profile. These tests
pin the design inputs it writes at the call site — `build_system` — and pin
that an ordinary chilled-water row is untouched.
"""

import unittest

from tests.support import needs_sdk

TEMPERED = 'chw-scroll-air-cooled-tempered'


def _build(row_id, chw_plant=None):
    import btap.modeling as modeling
    from tests.necb import plant_pair_support as pps
    from tests.necb.hvac_helpers import load_fixture, sorted_zones

    model = load_fixture()
    zones = sorted_zones(model)
    if chw_plant is None:
        modeling.build_system(model, row_id, zones)
        return model
    pair_id = f'{row_id}|chilled_water={chw_plant}'
    pair = next(p for p in pps.enumerate_pairs() if p['id'] == pair_id)
    with pps.catalogue(pps.document_with(pair)):
        modeling.build_system(model, row_id, zones)
    return model


class TestPsychrometrics(unittest.TestCase):
    def test_saturation_matches_ASHRAE_table(self):
        from btap.modeling.hvac.systems import water_coil_design as w

        # ASHRAE Fundamentals (2017) ch. 1 Table 3 tabulates p_ws = 1.7057 kPa
        # at 15 C and 3.1698 kPa at 25 C; the Hyland-Wexler correlation the
        # module uses agrees to within 0.05%.
        for t_c, table_kpa in ((15.0, 1.7057), (25.0, 3.1698)):
            got = w.saturation_pressure(t_c) / 1000.0
            self.assertLess(abs(got - table_kpa) / table_kpa, 5e-4, (t_c, got))
        self.assertAlmostEqual(w.saturation_humidity_ratio(15.0), 0.01065, places=5)
        # Lower pressure, more water per kg of dry air at saturation.
        self.assertGreater(w.saturation_humidity_ratio(15.0, w.standard_pressure(1000.0)),
                           w.saturation_humidity_ratio(15.0))


@needs_sdk
class TestTemperedWaterCoilDesign(unittest.TestCase):
    def _bounds(self, model):
        from btap.modeling.hvac.systems import water_coil_design as w

        site = model.site().get()
        return 15.0 + 3.0, w.saturation_humidity_ratio(15.0, w.standard_pressure(site.elevation()))

    def test_a_FAN_COIL_on_tempered_water_is_designed_for_air_15_C_water_can_make(self):
        model = _build('mau-fc4-gas-gasboiler-scrollchiller', TEMPERED)
        t_min, w_min = self._bounds(model)
        for zone in model.getThermalZones():
            with self.subTest(zone=zone.nameString()):
                sizing = zone.sizingZone()
                self.assertEqual('SupplyAirTemperature',
                                 sizing.zoneCoolingDesignSupplyAirTemperatureInputMethod())
                self.assertAlmostEqual(t_min, sizing.zoneCoolingDesignSupplyAirTemperature())
                self.assertAlmostEqual(w_min, sizing.zoneCoolingDesignSupplyAirHumidityRatio())

    def test_the_SAME_fan_coil_row_on_ordinary_chilled_water_is_untouched(self):
        model = _build('mau-fc4-gas-gasboiler-scrollchiller')
        for zone in model.getThermalZones():
            sizing = zone.sizingZone()
            self.assertEqual('TemperatureDifference',
                             sizing.zoneCoolingDesignSupplyAirTemperatureInputMethod())
            self.assertAlmostEqual(0.0085, sizing.zoneCoolingDesignSupplyAirHumidityRatio())

    def test_a_VAV_coil_on_tempered_water_gets_a_reachable_design_AND_setpoint(self):
        model = _build('vav-hw-gasboiler-scrollchiller', TEMPERED)
        t_min, w_min = self._bounds(model)
        loops = model.getAirLoopHVACs()
        self.assertTrue(loops)
        for loop in loops:
            with self.subTest(loop=loop.nameString()):
                system = loop.sizingSystem()
                self.assertAlmostEqual(t_min, system.centralCoolingDesignSupplyAirTemperature())
                self.assertAlmostEqual(w_min, system.centralCoolingDesignSupplyAirHumidityRatio())
                managers = [m.to_SetpointManagerScheduled().get()
                            for m in loop.supplyOutletNode().setpointManagers()
                            if m.to_SetpointManagerScheduled().is_initialized()]
                self.assertTrue(managers)
                for manager in managers:
                    day = manager.schedule().to_ScheduleRuleset().get().defaultDaySchedule()
                    self.assertEqual([t_min], list(day.values()))
                for zone in loop.thermalZones():
                    self.assertAlmostEqual(
                        t_min, zone.sizingZone().zoneCoolingDesignSupplyAirTemperature())

    def test_the_SAME_VAV_row_on_ordinary_chilled_water_keeps_its_13_C_design(self):
        model = _build('vav-hw-gasboiler-scrollchiller')
        for loop in model.getAirLoopHVACs():
            self.assertAlmostEqual(
                13.0, loop.sizingSystem().centralCoolingDesignSupplyAirTemperature())


if __name__ == '__main__':
    unittest.main()
