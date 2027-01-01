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


def _build_with_profile(row_id, profile, model=None, remove_existing=False):
    """`row_id` re-authored with an explicit chilled-water `profile`, built
    through the real loader on the fixture (or on `model`)."""
    import btap.modeling as modeling
    from tests.necb import plant_pair_support as pps
    from tests.necb.hvac_helpers import load_fixture, sorted_zones

    model = model or load_fixture()
    document = pps.raw_document()
    for row in document['systems']:
        if row['id'] == row_id:
            row['chilled_water_profile'] = profile
    with pps.catalogue(document):
        modeling.build_system(model, row_id, sorted_zones(model),
                              remove_existing=remove_existing)
    return model


def _profile(exit_c, delta_k):
    return {'name': f'test {exit_c:g}/{delta_k:g}', 'design_exit_temperature': exit_c,
            'design_temperature_difference': delta_k, 'setpoint_temperature': exit_c}


@needs_sdk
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
        # Over ICE below 0 C (eq. 5): Table 3 tabulates 0.25987 kPa at -10 C.
        self.assertLess(abs(w.saturation_pressure(-10.0) / 1000.0 - 0.25987) / 0.25987, 5e-4)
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

    @staticmethod
    def _warmest_minimums(model):
        return [m.to_SetpointManagerWarmest().get().minimumSetpointTemperature()
                for loop in model.getAirLoopHVACs()
                for m in loop.supplyOutletNode().setpointManagers()
                if m.to_SetpointManagerWarmest().is_initialized()]

    def test_a_MAU_reset_on_tempered_water_never_asks_for_air_colder_than_the_bound(self):
        # #450: the MAU designs at a reachable 20 C, so its Sizing:System was
        # left alone, but its Warmest reset fell to 13 C on 15 C water and the
        # coil controller raised a Severe every summer.
        model = _build('mau-fc4-gas-chw-gasboiler-scrollchiller', TEMPERED)
        t_min, _ = self._bounds(model)
        minimums = self._warmest_minimums(model)
        self.assertTrue(minimums)
        for value in minimums:
            self.assertAlmostEqual(t_min, value)

    def test_the_SAME_MAU_on_ordinary_chilled_water_keeps_its_13_C_reset(self):
        self.assertEqual([13.0], self._warmest_minimums(
            _build('mau-fc4-gas-chw-gasboiler-scrollchiller')))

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

    @staticmethod
    def _humidity_ceilings(model):
        out = []
        for manager in model.getSetpointManagerScheduleds():
            if manager.controlVariable() == 'MaximumHumidityRatio':
                out.append(manager.schedule().to_ScheduleConstant().get().value())
        return out

    def test_a_CRAH_humidity_ceiling_on_tempered_water_is_one_the_water_can_reach(self):
        from btap.modeling.hvac.systems import water_coil_design as wcd

        model = _build('crah-acscrollchiller', TEMPERED)
        t_min, _ = self._bounds(model)
        ceilings = self._humidity_ceilings(model)
        self.assertTrue(ceilings)
        pressure = wcd.standard_pressure(model.site().get().elevation())
        for value in ceilings:
            self.assertAlmostEqual(wcd.saturation_humidity_ratio(t_min, pressure), value)

    def test_the_SAME_CRAH_row_on_ordinary_chilled_water_keeps_its_ceiling(self):
        self.assertEqual([0.009], self._humidity_ceilings(_build('crah-acscrollchiller')))

    def test_the_SAME_VAV_row_on_ordinary_chilled_water_keeps_its_13_C_design(self):
        model = _build('vav-hw-gasboiler-scrollchiller')
        for loop in model.getAirLoopHVACs():
            self.assertAlmostEqual(
                13.0, loop.sizingSystem().centralCoolingDesignSupplyAirTemperature())


@needs_sdk
class TestTheBoundsEdges(unittest.TestCase):
    """The #273 review: a sub-zero profile, a profile too warm to cool, the
    zone-wide disclosure, and a seasonal setpoint."""

    def test_a_SUB_ZERO_glycol_profile_builds_and_is_inert(self):
        model = _build_with_profile('mau-fc4-gas-gasboiler-scrollchiller', _profile(-5.0, 5.0))
        for zone in model.getThermalZones():
            sizing = zone.sizingZone()
            self.assertEqual('TemperatureDifference',
                             sizing.zoneCoolingDesignSupplyAirTemperatureInputMethod())
            self.assertAlmostEqual(0.0085, sizing.zoneCoolingDesignSupplyAirHumidityRatio())

    def test_water_too_warm_to_cool_the_zone_is_REFUSED_before_teardown(self):
        import btap.modeling as modeling
        from btap.modeling.hvac.systems.water_coil_design import TemperedWaterRefusal
        from tests.necb.hvac_helpers import load_fixture, sorted_zones

        model = load_fixture()
        modeling.build_system(model, 'mau-fc4-gas-gasboiler-scrollchiller', sorted_zones(model))
        # By HANDLE: a rebuilt loop takes the same name, so names cannot see a
        # teardown that a refusal followed.
        before = sorted(str(o.handle()) for o in model.getModelObjects())
        # 16 C exit + 8 K: no-cross supply air of 24 C, the fixture's coolest
        # cooling setpoint — a fan coil on it can remove no sensible heat.
        with self.assertRaisesRegex(TemperedWaterRefusal, r"cannot cool zone .*24 C"):
            _build_with_profile('mau-fc4-gas-gasboiler-scrollchiller', _profile(16.0, 8.0),
                                model=model, remove_existing=True)
        self.assertEqual(before, sorted(str(o.handle()) for o in model.getModelObjects()),
                         'the refusal must land before teardown')

    def test_the_zone_wide_rewrite_is_DISCLOSED_with_old_and_new_design(self):
        from btap.modeling.hvac.systems.water_coil_design import TemperedWaterDesignWarning

        with self.assertWarns(TemperedWaterDesignWarning) as caught:
            _build('mau-fc4-gas-gasboiler-scrollchiller', TEMPERED)
        messages = [str(w.message) for w in caught.warnings
                    if issubclass(w.category, TemperedWaterDesignWarning)]
        zones = {f"Sizing:Zone 'Thermal Zone {i}'" for i in range(1, 6)}
        self.assertEqual(zones, {m.split(':', 2)[0] + ':' + m.split(':', 2)[1] for m in messages})
        for message in messages:
            self.assertIn('11 K below the zone (TemperatureDifference)', message)
            self.assertIn('-> 18 C', message)
            self.assertIn('zone-wide', message)

    def test_a_HUMID_design_still_gets_the_TEMPERATURE_bound(self):
        # #282 item 6 (Astra): a design humidity the water CAN make (0.012
        # kg/kg on a 15 C loop) skipped the temperature check, so the 13 C
        # design leaving air stayed below the entering water, undisclosed.
        import warnings

        import btap.modeling as modeling
        from btap.modeling.hvac import catalog
        from btap.modeling.hvac.systems.water_coil_design import TemperedWaterDesignWarning
        from tests.necb.hvac_helpers import load_fixture, sorted_zones

        row = 'vav-hw-gasboiler-scrollchiller'
        sizing = {**catalog.resolve(row)['sizing'],
                  'central_cooling_design_supply_air_temperature': 13.0,
                  'central_cooling_design_supply_air_humidity_ratio': 0.012}
        model = load_fixture()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            modeling.build_system(model, row, sorted_zones(model), chw_plant=TEMPERED,
                                  config={'sizing': sizing})
        disclosed = [str(w.message) for w in caught
                     if issubclass(w.category, TemperedWaterDesignWarning)
                     and 'Sizing:System' in str(w.message)]
        for loop in model.getAirLoopHVACs():
            with self.subTest(loop=loop.nameString()):
                system = loop.sizingSystem()
                self.assertAlmostEqual(18.0, system.centralCoolingDesignSupplyAirTemperature())
                self.assertAlmostEqual(0.012, system.centralCoolingDesignSupplyAirHumidityRatio(),
                                       msg='a humidity the water can make is never lowered')
        self.assertTrue(disclosed, 'the tempered rewrite is disclosed')
        self.assertIn('13 C / 0.01200 kg/kg -> 18 C / 0.01200 kg/kg', disclosed[0])

    def test_a_SEASONAL_setpoint_colder_than_the_bound_for_PART_of_the_year_is_raised(self):
        import openstudio

        from btap.modeling.hvac.systems import water_coil_design as w

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        schedule = openstudio.model.ScheduleRuleset(model, 20.0)
        summer = openstudio.model.ScheduleRule(schedule)
        summer.setStartDate(openstudio.Date(openstudio.MonthOfYear(6), 1))
        summer.setEndDate(openstudio.Date(openstudio.MonthOfYear(9), 30))
        summer.daySchedule().addValue(openstudio.Time(0, 24, 0, 0), 13.0)
        manager = openstudio.model.SetpointManagerScheduled(model, schedule)
        manager.addToNode(loop.supplyOutletNode())

        self.assertEqual([manager.nameString()], w._raise_supply_setpoints(model, loop, 18.0))
        values = w.schedule_values(manager.schedule())
        self.assertEqual(18.0, min(values), 'the summer 13 C is raised to the bound')
        self.assertIn(20.0, values, 'a value already above the bound is kept')


if __name__ == '__main__':
    unittest.main()
