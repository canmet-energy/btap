import re
import unittest

import btap.modeling as modeling
from tests.support import load_fixture, needs_sdk


@needs_sdk
class TestZoneTerminal(unittest.TestCase):
    def test_ptac_with_baseboard_electric(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'PTAC with baseboard electric', zones)

        self.assertEqual([], result.air_loops, 'self-ventilating: no central air system')
        ptacs = model.getZoneHVACPackagedTerminalAirConditioners()
        self.assertEqual(len(zones), len(ptacs))
        # no-heat PTAC: always-off zero-capacity electric section (baseboards do the heating)
        for ptac in ptacs:
            coil = ptac.heatingCoil().to_CoilHeatingElectric().get()
            self.assertEqual(0.0, coil.nominalCapacity().get())
            self.assertIn('Off', coil.availabilitySchedule().nameString())
        self.assertEqual(len(zones), len(model.getZoneHVACBaseboardConvectiveElectrics()))
        self.assertEqual(0, len(model.getBoilerHotWaters()))

    def test_ptac_with_baseboard_gas_boiler(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'PTAC with baseboard gas boiler', zones)

        self.assertEqual(len(zones), len(model.getZoneHVACBaseboardConvectiveWaters()))
        self.assertEqual(2, len(model.getBoilerHotWaters()))
        self.assertTrue(all(b.fuelType() == 'NaturalGas'
                            for b in model.getBoilerHotWaters()))

    def test_pthp(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'PTHP', zones)

        pthps = model.getZoneHVACPackagedTerminalHeatPumps()
        self.assertEqual(len(zones), len(pthps))
        for pthp in pthps:
            self.assertTrue(pthp.heatingCoil().to_CoilHeatingDXSingleSpeed().is_initialized())
            self.assertTrue(
                pthp.supplementalHeatingCoil().to_CoilHeatingElectric().is_initialized())

    def test_zone_ventilation_config_matches_translated_outdoor_air(self):
        import openstudio

        from btap._compat import sorted_by_name
        from btap.modeling.hvac import catalog, taxonomy

        systems = (
            ('PTHP', 'ZoneHVAC:PackagedTerminalHeatPump'),
            ('PTAC with baseboard electric',
             'ZoneHVAC:PackagedTerminalAirConditioner'),
            ('Window AC with baseboard electric',
             'ZoneHVAC:PackagedTerminalAirConditioner'),
        )
        outdoor_air_fields = (
            'Cooling Outdoor Air Flow Rate',
            'Heating Outdoor Air Flow Rate',
            'No Load Outdoor Air Flow Rate',
        )
        for system_name, idf_type in systems:
            row = catalog.resolve(system_name)
            self.assertEqual('yes', taxonomy.facets(row)['terminal_outdoor_air'])
            self.assertEqual(
                'no',
                taxonomy.facets({**row, 'zone_ventilation': False})[
                    'terminal_outdoor_air'])
            for config, expected in (
                    (None, 'Autosize'), ({'zone_ventilation': False}, '0')):
                with self.subTest(system=system_name, zone_ventilation=config):
                    model = load_fixture()
                    zones = sorted_by_name(model.getThermalZones())
                    modeling.build_system(model, system_name, zones, config=config)

                    translator = openstudio.energyplus.ForwardTranslator()
                    idf = str(translator.translateModel(model))
                    self.assertEqual([], list(translator.errors()))
                    units = re.findall(
                        rf'(?ms)^{re.escape(idf_type)},\s*(.*?);', idf)
                    self.assertEqual(len(zones), len(units))
                    for field in outdoor_air_fields:
                        values = [
                            line.split(',', 1)[0].strip()
                            for line in idf.splitlines()
                            if f'!- {field}' in line
                        ]
                        self.assertEqual(len(zones), len(values), field)
                        if expected == 'Autosize':
                            self.assertEqual({expected}, set(values), field)
                        else:
                            self.assertEqual(
                                {0.0}, {float(value) for value in values}, field)

    def test_window_ac(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'Window AC with baseboard electric', zones)

        acs = model.getZoneHVACPackagedTerminalAirConditioners()
        self.assertEqual(len(zones), len(acs))
        coil = acs[0].coolingCoil().to_CoilCoolingDXSingleSpeed().get()
        cop = coil.ratedCOP()
        if hasattr(cop, 'is_initialized'):
            cop = cop.get()
        self.assertAlmostEqual(2.49, cop, delta=0.01, msg='EER 8.5 -> COP ~2.49')
        self.assertEqual(len(zones), len(model.getZoneHVACBaseboardConvectiveElectrics()))

    def test_unit_heaters(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'Gas unit heaters', zones)

        heaters = model.getZoneHVACUnitHeaters()
        self.assertEqual(len(zones), len(heaters))
        self.assertEqual(len(zones), len(model.getCoilHeatingGass()))

    def test_composite_psz_gas_boiler(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'PSZ-AC with gas boiler', zones)

        self.assertEqual(len(zones), len(result.air_loops), 'per-zone packaged units')
        self.assertEqual(len(zones), len(model.getCoilHeatingWaters()),
                         'hot-water coils on each unit')
        self.assertEqual(2, len(model.getBoilerHotWaters()))
        self.assertTrue(all(b.fuelType() == 'NaturalGas'
                            for b in model.getBoilerHotWaters()))

    def test_composite_vav_chiller_gas_boiler_reheat(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'VAV chiller with gas boiler reheat', zones)

        self.assertEqual(len(zones), len(model.getAirTerminalSingleDuctVAVReheats()))
        self.assertEqual(1 + len(zones), len(model.getCoilHeatingWaters()),
                         'main + reheat coils')
        self.assertTrue(len(model.getChillerElectricEIRs()))
        self.assertTrue(all(b.fuelType() == 'NaturalGas'
                            for b in model.getBoilerHotWaters()))


@needs_sdk
class TestIssue422UnheatedOutdoorAirSizing(unittest.TestCase):
    """A zone ventilated with UNHEATED outdoor air by its own unit sizes its
    heater for that air; every other zone keeps zone-load-only sizing."""

    def _accounting(self, system, config=None):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, system, zones, config=config)
        # The model is returned too: zones outlive a collected model as dangling handles.
        return {z.sizingZone().accountforDedicatedOutdoorAirSystem() for z in zones}, zones, model

    def test_unheated_ventilation_is_carried_in_zone_heating_sizing(self):
        for system in ('ptac-elecbb', 'ptac-hwbb-gasboiler', 'windowac-elecbb'):
            with self.subTest(system=system):
                flags, zones, _model = self._accounting(system)
                self.assertEqual({True}, flags)
                for zone in zones:
                    sz = zone.sizingZone()
                    self.assertEqual('NeutralSupplyAir',
                                     sz.dedicatedOutdoorAirSystemControlStrategy())
                    self.assertLess(sz.dedicatedOutdoorAirLowSetpointTemperatureforDesign().get(),
                                    -40.0)
                    # The unit does not heat: its airflow is not sized on heating.
                    self.assertEqual('DesignDayWithLimit', sz.heatingDesignAirFlowMethod())
                    self.assertEqual(1.0, sz.heatingMaximumAirFlowFraction())

    def test_heated_or_absent_ventilation_is_untouched(self):
        for system, config in (('bb-elecbb', None), ('pthp', None),
                               ('ptac-elecbb', {'zone_ventilation': False}),
                               ('splitac-dx-elecbb-nooa', None),
                               # Runs only on a cooling call: no outdoor air while heating.
                               ('evap-elecbb', None)):
            with self.subTest(system=system, config=config):
                flags, _, _ = self._accounting(system, config)
                self.assertEqual({False}, flags)


if __name__ == '__main__':
    unittest.main()
