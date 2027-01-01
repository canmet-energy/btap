import unittest

import btap.modeling as modeling
from tests.support import load_fixture, needs_sdk


@needs_sdk
class TestEcmSystems(unittest.TestCase):
    def test_hs12_ashp_baseboard_doas(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'hs12_ashp_baseboard', zones,
                                       namer='necb_pipe_name')

        self.assertEqual(1, len(result.air_loops))
        # ASHP single-speed DX on the loop
        self.assertEqual(1, sum(1 for c in model.getCoilHeatingDXSingleSpeeds()
                                if 'ASHP' in c.nameString()))
        # PTAC (electric-off heat section, DX cooling) + electric baseboards per zone
        self.assertEqual(len(zones), len(model.getZoneHVACPackagedTerminalAirConditioners()))
        self.assertEqual(len(zones), len(model.getZoneHVACBaseboardConvectiveElectrics()))
        self.assertEqual(len(zones), sum(1 for c in model.getCoilCoolingDXSingleSpeeds()
                                         if 'PTAC' in c.nameString()))
        # legacy naming quirk: doas zone tokens read b-e/ptac
        self.assertEqual('sys_1|doas|shr>none|sc>ashp|sh>ashp|ssf>cv|zh>b-e|zc>ptac|srf>none|',
                         result.air_loops[0].nameString())

    def test_hs09_ccashp_uses_variable_speed_dx(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'hs09_ccashp_baseboard', zones,
                                       namer='necb_pipe_name')

        self.assertEqual(1, len(model.getCoilCoolingDXVariableSpeeds()))
        self.assertEqual(1, len(model.getCoilHeatingDXVariableSpeeds()))
        htg = model.getCoilHeatingDXVariableSpeeds()[0]
        self.assertAlmostEqual(
            -25.0, htg.minimumOutdoorDryBulbTemperatureforCompressorOperation(), delta=1e-6)
        self.assertIn('sc>ccashp', result.air_loops[0].nameString())
        self.assertIn('sh>ccashp', result.air_loops[0].nameString())

    def test_hs12_mixed_multizone_builds_vav(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'hs12_ashp_baseboard', zones,
                              config={'vent_type': 'mixed'})

        # multizone mixed: VV supply + return fans, VAV terminals w/ electric reheat, no PTACs
        self.assertEqual(2, len(model.getFanVariableVolumes()))
        self.assertEqual(len(zones), len(model.getAirTerminalSingleDuctVAVReheats()))
        self.assertEqual(0, len(model.getZoneHVACPackagedTerminalAirConditioners()))
        self.assertEqual(1, len(model.getSetpointManagerWarmests()))
        self.assertEqual(len(zones), len(model.getZoneHVACBaseboardConvectiveElectrics()))

    def test_hs08_ccashp_vrf(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'hs08_ccashp_vrf', zones,
                                       namer='necb_pipe_name')

        # outdoor VRF unit with hs08 settings + one terminal per zone
        units = model.getAirConditionerVariableRefrigerantFlows()
        self.assertEqual(1, len(units))
        unit = units[0]
        self.assertTrue(unit.heatPumpWasteHeatRecovery())
        self.assertAlmostEqual(-25.0, unit.minimumOutdoorTemperatureinHeatingMode(),
                               delta=1e-6)
        # #422: load priority, so a warm core cannot hold the unit in cooling.
        self.assertEqual('LoadPriority', unit.masterThermostatPriorityControlType())
        terminals = model.getZoneHVACTerminalUnitVariableRefrigerantFlows()
        self.assertEqual(len(zones), len(terminals))
        self.assertEqual(len(zones), len(unit.terminals()))
        # #287: legacy hs08's zonal electric backup, carried in each terminal
        # and autosized from the zone heating load. Without it the five-zone
        # fixture ran 144.5 occupied unmet heating hours, not 57.5.
        for terminal in terminals:
            backup = terminal.supplementalHeatingCoil()
            self.assertTrue(backup.is_initialized(),
                            f'{terminal.nameString()}: no backup heat')
            coil = backup.get().to_CoilHeatingElectric()
            self.assertTrue(coil.is_initialized())
            self.assertTrue(coil.get().isNominalCapacityAutosized())

        # DOAS with CCASHP variable-speed DX
        self.assertEqual(1, len(model.getCoilCoolingDXVariableSpeeds()))
        self.assertEqual('sys_1|doas|shr>none|sc>ccashp|sh>ccashp|ssf>cv|zh>vrf|zc>vrf|srf>none|',
                         result.air_loops[0].nameString())

    def test_vrf_terminal_backup_is_an_option_on_both_families(self):
        """#449: below the outdoor unit's -25 C cutoff only a terminal backup
        heats, so both VRF families offer none, electric or hot water."""
        from btap._compat import sorted_by_name

        cases = [('vrf', None, None),
                 ('vrf', {'terminal_backup': 'Electric'}, 'to_CoilHeatingElectric'),
                 ('vrf', {'terminal_backup': 'Hot Water', 'needs_boiler': True},
                  'to_CoilHeatingWater'),
                 ('doas-vrf-elec', {'terminal_backup': 'Electric'}, 'to_CoilHeatingElectric'),
                 ('hs13_ashp_vrf', {'terminal_backup': 'None'}, None),
                 ('hs13_ashp_vrf', {'terminal_backup': 'Hot Water', 'needs_boiler': True},
                  'to_CoilHeatingWater')]
        for row, config, cast in cases:
            with self.subTest(row=row, config=config):
                model = load_fixture()
                modeling.build_system(model, row, sorted_by_name(model.getThermalZones()),
                                      config=config)
                for terminal in model.getZoneHVACTerminalUnitVariableRefrigerantFlows():
                    backup = terminal.supplementalHeatingCoil()
                    self.assertEqual(cast is not None, backup.is_initialized())
                    if cast:
                        coil = getattr(backup.get(), cast)()
                        self.assertTrue(coil.is_initialized())
                        if cast == 'to_CoilHeatingWater':
                            self.assertTrue(coil.get().plantLoop().is_initialized())
                    # a cycling fan never starts a hot-water backup below the
                    # outdoor unit's cutoff (#449); every other build cycles
                    mode = terminal.supplyAirFanOperatingModeSchedule()
                    self.assertEqual(cast == 'to_CoilHeatingWater',
                                     mode == model.alwaysOnDiscreteSchedule())

    def test_a_hot_water_vrf_backup_without_a_boiler_is_refused(self):
        from btap._compat import sorted_by_name

        for row in ('vrf', 'doas-vrf-elec'):
            with self.subTest(row=row):
                model = load_fixture()
                with self.assertRaisesRegex(ValueError, 'needs_boiler'):
                    modeling.build_system(model, row, sorted_by_name(model.getThermalZones()),
                                          config={'terminal_backup': 'Hot Water'})

    def test_hs13_is_hs08_with_single_speed_dx(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'hs13_ashp_vrf', zones)

        self.assertEqual(1, len(model.getAirConditionerVariableRefrigerantFlows()))
        self.assertTrue(
            model.getAirConditionerVariableRefrigerantFlows()[0]
            .heatPumpWasteHeatRecovery())
        self.assertEqual(0, len(model.getCoilCoolingDXVariableSpeeds()),
                         'hs13 uses single-speed ASHP on the DOAS')
        self.assertEqual(1, sum(1 for c in model.getCoilCoolingDXSingleSpeeds()
                                if 'ASHP' in c.nameString()))


if __name__ == '__main__':
    unittest.main()
