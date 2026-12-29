import unittest

from tests.support import load_fixture, needs_sdk


@needs_sdk
class TestHpPlantFanCoils(unittest.TestCase):
    def test_hs14_gshp_plants_and_fancoils(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'hs14_cgshp_fancoils', zones,
                                       namer='necb_pipe_name')

        # zone side: 4-pipe fan coils + diffusers
        self.assertEqual(len(zones), len(model.getZoneHVACFourPipeFanCoils()))
        self.assertEqual(len(zones), len(model.getAirTerminalSingleDuctUncontrolleds()))

        # HW plant: W2W equation-fit HP with structural curves + electric boiler in series
        hps = model.getHeatPumpWaterToWaterEquationFitHeatings()
        self.assertEqual(1, len(hps))
        self.assertEqual('HEATPUMP_WATERTOWATER_HCAPF',
                         hps[0].heatingCapacityCurve().nameString())
        self.assertEqual(1, len(model.getBoilerHotWaters()))

        # CHW plant: water-cooled + series air-cooled chillers
        chillers = model.getChillerElectricEIRs()
        self.assertEqual(['ChillerAirCooled', 'ChillerWaterCooled'],
                         sorted(c.nameString() for c in chillers))
        water_cooled = next(c for c in chillers if c.nameString() == 'ChillerWaterCooled')
        self.assertEqual('WaterCooled', water_cooled.condenserType())

        # GLHX condenser loop: district heating + cooling in series, HP + chiller on demand
        glhx = next((pl for pl in model.getPlantLoops()
                     if 'GLHX' in pl.nameString()), None)
        self.assertIsNotNone(glhx)
        self.assertEqual(1, len(model.getDistrictCoolings()))
        demand_types = [c.iddObjectType().valueName() for c in glhx.demandComponents()]
        self.assertTrue(any('HeatPump' in t for t in demand_types))
        self.assertTrue(any('Chiller' in t for t in demand_types))
        self.assertEqual(3, len(model.getPlantLoops()), 'HW + CHW + GLHX')

        # all water coils (air loop + fan coils) attached to the HP plants
        self.assertTrue(all(c.plantLoop().is_initialized()
                            for c in model.getCoilHeatingWaters()))
        self.assertTrue(all(c.plantLoop().is_initialized()
                            for c in model.getCoilCoolingWaters()))

        # legacy naming (coil_chw segment dropped by the namer; sh>none for coil_hw; raw fancoil tokens)
        self.assertEqual('sys_1|doas|shr>none|sh>none|ssf>cv|zh>fancoil_4pipe|zc>fancoil_4pipe|srf>none|',
                         result.air_loops[0].nameString())

    def test_hs14_ground_loop_is_held_by_one_dual_setpoint_band(self):
        """#422: a setpoint manager on the district-heating outlet translated
        into a ComponentSetpoint scheme that left the district heating flowless
        in EnergyPlus, so the heat pump dragged the water loop to -22 C. The
        band is one 5/25 C dual-setpoint manager on the loop outlet, and the
        TRANSLATED loop must control on it (DualSetpointDeadband)."""
        import openstudio

        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        modeling.build_system(model, 'hs14_cgshp_fancoils',
                              sorted_by_name(model.getThermalZones()))
        glhx = next(pl for pl in model.getPlantLoops()
                    if pl.nameString() == 'Condenser PlantLoop GLHX')

        managers = {}
        for node in glhx.supplyComponents(openstudio.IddObjectType('OS:Node')):
            for spm in node.to_Node().get().setpointManagers():
                managers.setdefault(node.nameString(), []).append(spm)
        outlet = glhx.supplyOutletNode().nameString()
        self.assertEqual([outlet], list(managers), 'one managed node: the loop outlet')
        self.assertEqual(1, len(managers[outlet]))
        dual = managers[outlet][0].to_SetpointManagerScheduledDualSetpoint()
        self.assertTrue(dual.is_initialized(), 'the outlet manager is dual-setpoint')
        low = dual.get().lowSetpointSchedule().get().to_ScheduleConstant().get()
        high = dual.get().highSetpointSchedule().get().to_ScheduleConstant().get()
        self.assertEqual((5.0, 25.0), (low.value(), high.value()))

        idf = openstudio.energyplus.ForwardTranslator().translateModel(model)
        loop = next(o for o in idf.getObjectsByType(openstudio.IddObjectType('PlantLoop'))
                    if o.getString(0).get() == 'Condenser PlantLoop GLHX')
        self.assertEqual('DualSetpointDeadband', loop.getString(20).get())  # Demand Calculation Scheme
        self.assertEqual([], [o.nameString() for o in idf.getObjectsByType(
            openstudio.IddObjectType('PlantEquipmentOperation:ComponentSetpoint'))])

    def test_an_inverted_ground_loop_band_is_refused_before_the_model_changes(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        with self.assertRaisesRegex(ValueError, 'must be below'):
            modeling.build_system(model, 'hs14_cgshp_fancoils',
                                  sorted_by_name(model.getThermalZones()),
                                  config={'ground_loop_minimum_temperature': 25.0})
        self.assertEqual(0, len(model.getPlantLoops()))

    def test_hs15_cawhp_companion_heat_pumps(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'hs15_cawhp_fancoils', zones)

        htg_hps = model.getHeatPumpPlantLoopEIRHeatings()
        clg_hps = model.getHeatPumpPlantLoopEIRCoolings()
        self.assertEqual(1, len(htg_hps))
        self.assertEqual(1, len(clg_hps))
        hp = htg_hps[0]
        self.assertEqual('AirSource', hp.condenserType(),
                         "condenser type correct (legacy 'AirSoure' typo, fixed both sides since #2119)")
        self.assertAlmostEqual(-15.0, hp.minimumSourceInletTemperature(), delta=1e-6)
        self.assertTrue(hp.companionCoolingHeatPump().is_initialized())
        self.assertEqual('CAWHP-HS15-HCAPFT',
                         hp.capacityModifierFunctionofTemperatureCurve().nameString())
        self.assertEqual(1, len(model.getBoilerHotWaters()))
        self.assertEqual(2, len(model.getPlantLoops()), 'HW + CHW (no ground loop)')
        self.assertEqual(0, len(model.getChillerElectricEIRs()))

    def test_hs16_uses_ashp_doas(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'hs16_ashp_cawhp_fancoils', zones)

        self.assertEqual(1, sum(1 for c in model.getCoilCoolingDXSingleSpeeds()
                                if 'ASHP' in c.nameString()))
        self.assertEqual(1, sum(1 for c in model.getCoilHeatingDXSingleSpeeds()
                                if 'ASHP' in c.nameString()))
        # supplemental electric coil on the DOAS + CAWHP plants below
        self.assertEqual(1, len(model.getHeatPumpPlantLoopEIRHeatings()))
        # fan-coil water coils go to the CAWHP plants (air loop uses DX, so counts = zones)
        self.assertEqual(len(zones), len(model.getCoilHeatingWaters()))
        self.assertTrue(all(c.plantLoop().is_initialized()
                            for c in model.getCoilHeatingWaters()))


if __name__ == '__main__':
    unittest.main()
