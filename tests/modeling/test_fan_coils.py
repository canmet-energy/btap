import unittest

from tests.support import load_fixture, needs_sdk

FPFC_DX = 'FPFC MAU DX Coils with Scroll Chiller'
FPFC_CHW = 'FPFC MAU Chilled Water Coils with Centrifugal Chiller'
TPFC_DX = 'TPFC MAU DX Coils with Scroll Chiller'


@needs_sdk
class TestFanCoils(unittest.TestCase):
    def test_fpfc_dx_builds_mau_fan_coils_and_full_plant(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, FPFC_DX, zones)

        # one MAU air loop delivering to all zones through uncontrolled diffusers
        self.assertEqual(1, len(result.air_loops))
        self.assertEqual(len(zones), len(result.air_loops[0].thermalZones()))
        self.assertEqual(len(zones), len(model.getAirTerminalSingleDuctUncontrolleds()))

        # per-zone four-pipe fan coils with hydronic coils on both loops
        self.assertEqual(len(zones), len(model.getZoneHVACFourPipeFanCoils()))
        self.assertEqual(len(zones), len(model.getCoilHeatingWaters()))
        self.assertEqual(len(zones), len(model.getCoilCoolingWaters()),
                         'FC cooling coils only (MAU is DX)')

        # MAU: CV fan + gas heat + DX cooling with NECB curves on the seasonal cooling schedule
        self.assertEqual(1 + len(zones), len(model.getFanConstantVolumes()),
                         'MAU fan + one per fan coil')
        self.assertEqual(1, len(model.getCoilHeatingGass()))
        dxs = model.getCoilCoolingDXSingleSpeeds()
        self.assertTrue(dxs)
        dx = dxs[0]
        self.assertEqual('tpfc_clg_availability',
                         dx.availabilitySchedule().nameString(),
                         'legacy quirk preserved')

        # full plant: HW + CHW + CW
        self.assertEqual(3, len(model.getPlantLoops()))
        self.assertEqual(2, len(model.getBoilerHotWaters()))
        self.assertEqual(2, len(model.getChillerElectricEIRs()))
        self.assertEqual(1, len(model.getCoolingTowerSingleSpeeds()))

        self.assert_full_outdoor_air_mau(model, result.air_loops[0])

    def assert_full_outdoor_air_mau(self, model, air_loop):
        # D-138: 100% outdoor air, sized on the ventilation requirement, with
        # the supply reset by load between 13 and 20 degC
        controller = air_loop.airLoopHVACOutdoorAirSystem().get().getControllerOutdoorAir()
        always_on = model.alwaysOnDiscreteSchedule().handle()
        self.assertEqual(always_on, controller.minimumFractionofOutdoorAirSchedule().get().handle())
        self.assertEqual(always_on, controller.maximumFractionofOutdoorAirSchedule().get().handle())
        sizing = air_loop.sizingSystem()
        self.assertEqual('VentilationRequirement', sizing.typeofLoadtoSizeOn())
        self.assertTrue(sizing.allOutdoorAirinCooling())
        self.assertTrue(sizing.allOutdoorAirinHeating())
        self.assertAlmostEqual(20.0, sizing.centralHeatingDesignSupplyAirTemperature(), delta=1e-6)
        self.assertEqual(0, len(model.getSetpointManagerSingleZoneReheats()))
        managers = [m.to_SetpointManagerWarmest().get()
                    for m in air_loop.supplyOutletNode().setpointManagers()]
        self.assertEqual(1, len(managers))
        self.assertEqual('MaximumTemperature', managers[0].strategy())
        self.assertAlmostEqual(13.0, managers[0].minimumSetpointTemperature(), delta=1e-6)
        self.assertAlmostEqual(20.0, managers[0].maximumSetpointTemperature(), delta=1e-6)

    def test_tpfc_mau_is_full_outdoor_air_too(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        result = modeling.build_system(model, TPFC_DX, sorted_by_name(model.getThermalZones()))
        self.assert_full_outdoor_air_mau(model, result.air_loops[0])

    def test_explicit_sizing_values_win(self):
        # D-138 keeps a sizing block in charge: an all-outdoor-air flag set
        # false mixes return air, and naming only the single-zone-reheat
        # limits keeps that manager
        import btap.modeling as modeling
        from btap._compat import sorted_by_name
        from btap.modeling.hvac import catalog

        sizing = dict(catalog.resolve(FPFC_DX)['sizing'])
        for key in ('setpoint_manager_warmest_supply_temp_min',
                    'setpoint_manager_warmest_supply_temp_max'):
            sizing.pop(key)
        sizing.update({'all_outdoor_air_in_cooling': False, 'all_outdoor_air_in_heating': False,
                       'type_of_load_to_size_on': 'Sensible',
                       'setpoint_manager_single_zone_reheat_supply_temp_min': 13.1,
                       'setpoint_manager_single_zone_reheat_supply_temp_max': 13.0})
        model = load_fixture()
        result = modeling.build_system(model, FPFC_DX, sorted_by_name(model.getThermalZones()),
                                       config={'sizing': sizing})
        air_loop = result.air_loops[0]
        controller = air_loop.airLoopHVACOutdoorAirSystem().get().getControllerOutdoorAir()
        self.assertFalse(controller.minimumFractionofOutdoorAirSchedule().is_initialized())
        self.assertEqual('Sensible', air_loop.sizingSystem().typeofLoadtoSizeOn())
        self.assertFalse(air_loop.sizingSystem().allOutdoorAirinHeating())
        self.assertEqual(0, len(model.getSetpointManagerWarmests()))
        spm = model.getSetpointManagerSingleZoneReheats()[0]
        self.assertAlmostEqual(13.1, spm.minimumSupplyAirTemperature(), delta=1e-6)
        self.assertAlmostEqual(13.0, spm.maximumSupplyAirTemperature(), delta=1e-6)

        sizing = dict(catalog.resolve(FPFC_DX)['sizing'],
                      setpoint_manager_warmest_supply_temp_max=18.0)
        model = load_fixture()
        modeling.build_system(model, FPFC_DX, sorted_by_name(model.getThermalZones()),
                              config={'sizing': sizing})
        self.assertAlmostEqual(18.0, model.getSetpointManagerWarmests()[0]
                               .maximumSetpointTemperature(), delta=1e-6)

    def test_fan_coils_take_no_outdoor_air_beside_a_ventilation_loop(self):
        # D-139 (Table 8.4.x.7.-B Note (2)): the MAU, or a composite's DOAS,
        # is the single ventilation system; autosized, each fan coil took the
        # zone's full requirement again and ventilated it twice
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        for row in (FPFC_DX, TPFC_DX, 'doas-fc4-elec-gasboiler-scrollchiller'):
            with self.subTest(row=row):
                model = load_fixture()
                modeling.build_system(model, row, sorted_by_name(model.getThermalZones()))
                fan_coils = model.getZoneHVACFourPipeFanCoils()
                self.assertEqual(len(model.getThermalZones()), len(fan_coils))
                self.assertEqual([0.0] * len(fan_coils),
                                 [fc.maximumOutdoorAirFlowRate().get() for fc in fan_coils])

    def test_fan_coils_with_no_ventilation_loop_keep_their_outdoor_air(self):
        # D-139: with no loop to ventilate the zone, the fan coil is its only
        # ventilation, so its outdoor air stays autosized
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        modeling.build_system(model, FPFC_DX, sorted_by_name(model.getThermalZones()),
                              config={'mau': False})
        self.assertEqual(0, len(model.getAirLoopHVACs()))
        fan_coils = model.getZoneHVACFourPipeFanCoils()
        self.assertTrue(fan_coils)
        self.assertTrue(all(fc.isMaximumOutdoorAirFlowRateAutosized() for fc in fan_coils))

    def test_tpfc_changes_over_on_outdoor_temperature(self):
        # D-131: the coils, the MAU DX coil and both plants follow ONE
        # EMS-driven outdoor-temperature mode, not fixed dates.
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, TPFC_DX, zones)

        self.assertEqual([], [s.nameString() for s in model.getScheduleRulesets()
                              if s.nameString().startswith('tpfc_')],
                         'no fixed-date season is built')
        fc = model.getZoneHVACFourPipeFanCoils()[0]
        heating = fc.heatingCoil().to_CoilHeatingWater().get().availabilitySchedule()
        cooling = fc.coolingCoil().to_CoilCoolingWater().get().availabilitySchedule()
        self.assertTrue(heating.nameString().endswith('Two-Pipe Heating Availability'))
        self.assertTrue(cooling.nameString().endswith('Two-Pipe Cooling Availability'))
        self.assertEqual(cooling.handle(),
                         model.getCoilCoolingDXSingleSpeeds()[0].availabilitySchedule().handle(),
                         'the MAU DX coil follows the same mode')

        actuated = {str(a.actuatedComponent().get().handle()): a.nameString()
                    for a in model.getEnergyManagementSystemActuators()
                    if a.actuatedComponentType() == 'Schedule:Constant'}
        self.assertIn(str(heating.handle()), actuated)
        self.assertIn(str(cooling.handle()), actuated)
        sensor = next(s for s in model.getEnergyManagementSystemSensors()
                      if s.outputVariableOrMeterName() == 'Site Outdoor Air Drybulb Temperature')
        program = next(p for p in model.getEnergyManagementSystemPrograms()
                       if p.nameString().endswith('_Program')
                       and sensor.nameString() in '\n'.join(p.lines()))
        lines = '\n'.join(program.lines())
        mode = program.nameString().replace('_Program', '_Mode')
        # exactly one mode at a time
        self.assertIn(f'SET {actuated[str(heating.handle())]} = {mode}', lines)
        self.assertIn(f'SET {actuated[str(cooling.handle())]} = 1 - {mode}', lines)
        # the sizing block's deadband and minimum time in mode
        self.assertIn('>= 22.5', lines)
        self.assertIn('<= 14.1', lines)
        self.assertIn('>= 4.0', lines)

        managers = {}
        for loop in result.plant_loops:
            for manager in loop.availabilityManagers():
                scheduled = manager.to_AvailabilityManagerScheduled()
                if scheduled.is_initialized():
                    managers[loop.nameString()] = scheduled.get().schedule().handle()
        self.assertEqual({heating.handle(), cooling.handle()}, set(managers.values()),
                         'each plant stops when its mode is off')

    def test_tpfc_changeover_reads_the_sizing_block(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name
        from btap.modeling.hvac import catalog

        config = catalog.resolve(TPFC_DX)
        config['sizing']['two_pipe_changeover'].update(
            heating_at_or_below_c=9.5, cooling_at_or_above_c=19.5, minimum_mode_hours=6)
        model = load_fixture()
        modeling.build_system(model, TPFC_DX, sorted_by_name(model.getThermalZones()),
                              config={'sizing': config['sizing']})
        lines = '\n'.join(line for p in model.getEnergyManagementSystemPrograms()
                          for line in p.lines())
        for text in ('>= 19.5', '<= 9.5', '>= 6.0'):
            self.assertIn(text, lines)

    def _changeover_program(self, model):
        programs = [p for p in model.getEnergyManagementSystemPrograms()
                    if p.nameString().startswith('BTAP_TwoPipe')
                    and p.nameString().endswith('_Program')]
        self.assertEqual(1, len(programs))
        return [str(line) for line in programs[0].lines()]

    def test_tpfc_changeover_follows_the_zones_when_they_call_for_one_mode(self):
        # D-140: besides the outdoor rule, the plant leaves heating when the
        # served zones call for cooling and not heating, and the mirror case.
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, TPFC_DX, zones[:3])
        loads = {s.keyName(): s.nameString() for s in model.getEnergyManagementSystemSensors()
                 if s.outputVariableOrMeterName()
                 == 'Zone Predicted Sensible Load to Setpoint Heat Transfer Rate'}
        self.assertEqual({z.nameString() for z in zones[:3]}, set(loads),
                         'one load sensor per served zone, none for the others')
        lines = self._changeover_program(model)
        text = '\n'.join(lines)
        for name in loads.values():
            self.assertIn(name, text)
        to_cooling = next(line for line in lines if line.startswith('IF (') and '== 1' in line)
        to_heating = next(line for line in lines if line.startswith('ELSEIF'))
        self.assertRegex(to_cooling, r'>= 22\.5\) \|\| \(\(\S+_Qh < 100\.0\) && '
                                     r'\(\S+_Qc > 100\.0\)\)\)')
        self.assertRegex(to_heating, r'<= 14\.1\) \|\| \(\(\S+_Qc < 100\.0\) && '
                                     r'\(\S+_Qh > 100\.0\)\)\)')
        for line in (to_cooling, to_heating):
            self.assertIn('>= 4.0)', line, 'the minimum time in a mode still applies')

    def test_tpfc_idle_override_can_be_turned_off(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name
        from btap.modeling.hvac import catalog

        sizing = catalog.resolve(TPFC_DX)['sizing']
        sizing['two_pipe_changeover'].update(idle_override=False)
        del sizing['two_pipe_changeover']['idle_call_threshold_w']
        model = load_fixture()
        modeling.build_system(model, TPFC_DX, sorted_by_name(model.getThermalZones()),
                              config={'sizing': sizing})
        self.assertEqual(['Site Outdoor Air Drybulb Temperature'],
                         [s.outputVariableOrMeterName()
                          for s in model.getEnergyManagementSystemSensors()],
                         'the outdoor sensor only')
        text = '\n'.join(self._changeover_program(model))
        self.assertNotIn('_Qh', text)
        self.assertNotIn('_Qc', text)

    def test_tpfc_refuses_an_incoherent_changeover_before_teardown(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name
        from btap.modeling.hvac import catalog

        sizing = catalog.resolve(TPFC_DX)['sizing']
        sizing['two_pipe_changeover'].update(heating_at_or_below_c=20.0,
                                             cooling_at_or_above_c=18.0)
        model = load_fixture()
        before = len(model.getPlantLoops())
        with self.assertRaisesRegex(ValueError, 'deadband'):
            modeling.build_system(model, TPFC_DX, sorted_by_name(model.getThermalZones()),
                                  config={'sizing': sizing})
        self.assertEqual(before, len(model.getPlantLoops()))

    def test_tpfc_plants_keep_the_changeover_under_a_plant_schedule(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name
        from btap.modeling.hvac.components import schedules

        model = load_fixture()
        hours = schedules.constant_ruleset(model, 'plant hours', 1)
        result = modeling.build_system(model, TPFC_DX,
                                       sorted_by_name(model.getThermalZones()),
                                       plant_loop_availability_schedule=hours)
        kept = []
        for loop in result.plant_loops:
            for manager in loop.availabilityManagers():
                scheduled = manager.to_AvailabilityManagerScheduled()
                if scheduled.is_initialized() and 'Two-Pipe' in manager.nameString():
                    kept.append(scheduled.get().schedule().nameString())
        self.assertEqual(2, len(kept))
        self.assertNotIn('plant hours', kept)

    def test_tpfc_plants_are_not_shared(self):
        # D-131 (AHJ-18): a fan coil still circulates water through a coil
        # scheduled off, so each plant must switch off with its mode — which
        # only works on a loop no other system draws on.
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        tpfc = modeling.build_system(model, TPFC_DX, zones[:2])
        fpfc = modeling.build_system(model, FPFC_DX, zones[2:])
        shared = ({str(loop.handle()) for loop in tpfc.plant_loops}
                  & {str(loop.handle()) for loop in fpfc.plant_loops})
        self.assertEqual(set(), shared,
                         'a four-pipe system must not draw on a changeover plant')

    def test_tpfc_teardown_leaves_no_changeover_behind(self):
        # D-131: the changeover's EMS set, schedules and plant managers go
        # with the system that owned them.
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        def changeover_objects(model):
            groups = (model.getEnergyManagementSystemSensors(),
                      model.getEnergyManagementSystemActuators(),
                      model.getEnergyManagementSystemPrograms(),
                      model.getEnergyManagementSystemProgramCallingManagers(),
                      model.getEnergyManagementSystemGlobalVariables(),
                      model.getScheduleConstants(),
                      model.getAvailabilityManagerScheduleds())
            return sorted(item.nameString() for group in groups for item in group
                          if 'TwoPipe' in item.nameString()
                          or 'Two-Pipe' in item.nameString())

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, TPFC_DX, zones)
        self.assertEqual(17 + len(zones), len(changeover_objects(model)),
                         '1 outdoor and one load sensor per zone, 2 actuators, '
                         '6 globals, 2 programs, 2 calling managers, 2 schedules, '
                         '2 plant managers')

        modeling.build_system(model, 'PSZ RTU Electric and DX Coils and Electric Baseboard',
                              zones, remove_existing=True)
        self.assertEqual([], changeover_objects(model))

    def test_tpfc_partial_teardown_keeps_the_changeover_in_use(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, TPFC_DX, zones)
        programs = len(model.getEnergyManagementSystemPrograms())
        modeling.build_system(model, 'PSZ RTU Electric and DX Coils and Electric Baseboard',
                              zones[:1], remove_existing=True)
        self.assertEqual(programs, len(model.getEnergyManagementSystemPrograms()),
                         'the other zones still change over')
        fc = model.getZoneHVACFourPipeFanCoils()[0]
        schedule = fc.coolingCoil().to_CoilCoolingWater().get().availabilitySchedule()
        self.assertTrue(model.getScheduleConstantByName(schedule.nameString()).is_initialized())

    def test_tpfc_cooling_only_is_not_switched_by_the_changeover(self):
        # D-39's unheated System 5 has no heating side, so the D-131
        # changeover would only take its cooling away below the deadband.
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, TPFC_DX, zones,
                                       config={'heating': 'none', 'needs_boiler': False})
        self.assertEqual([], [p.nameString() for p in model.getEnergyManagementSystemPrograms()
                              if 'TwoPipe' in p.nameString()])
        always_on = model.alwaysOnDiscreteSchedule().handle()
        for fc in model.getZoneHVACFourPipeFanCoils():
            cooling = fc.coolingCoil().to_CoilCoolingWater().get()
            self.assertEqual(always_on, cooling.availabilitySchedule().handle())
        self.assertEqual(always_on,
                         model.getCoilCoolingDXSingleSpeeds()[0].availabilitySchedule().handle())
        for loop in result.plant_loops:
            self.assertEqual([], [m.nameString() for m in loop.availabilityManagers()
                                  if 'Two-Pipe' in m.nameString()])

    def test_hydronic_mau_cooling_coil_on_chw_loop(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, FPFC_CHW, zones)

        self.assertEqual(0, len(model.getCoilCoolingDXSingleSpeeds()),
                         'hydronic MAU: no DX')
        self.assertEqual(len(zones) + 1, len(model.getCoilCoolingWaters()),
                         'FC coils + MAU coil')
        self.assertTrue(all('Centrifugal' in c.nameString()
                            for c in model.getChillerElectricEIRs()))

    def test_pipe_names_match_legacy_convention(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        r1 = modeling.build_system(model, FPFC_DX, zones, namer='necb_pipe_name')
        self.assertEqual('sys_2|doas|shr>none|sc>dx|sh>c-g|ssf>cv|zh>fpfc|zc>fpfc|srf>none|',
                         r1.air_loops[0].nameString())

        m2 = load_fixture()
        z2 = sorted_by_name(m2.getThermalZones())
        r2 = modeling.build_system(m2, TPFC_DX, z2, namer='necb_pipe_name')
        self.assertEqual('sys_5|doas|shr>none|sc>dx|sh>c-g|ssf>cv|zh>tpfc|zc>tpfc|srf>none|',
                         r2.air_loops[0].nameString())

    def test_remove_existing_tears_down_fan_coil_plant(self):
        import btap.modeling as modeling
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, FPFC_DX, zones)
        self.assertEqual(3, len(model.getPlantLoops()))

        modeling.build_system(model, 'PSZ RTU Electric and DX Coils and Electric Baseboard',
                              zones, remove_existing=True)
        self.assertEqual(0, len(model.getPlantLoops()), 'HW + CHW + CW all reclaimed')
        self.assertEqual(0, len(model.getZoneHVACFourPipeFanCoils()))
        self.assertEqual(1, len(model.getAirLoopHVACs()))


if __name__ == '__main__':
    unittest.main()


class TestChangeoverParameters(unittest.TestCase):
    """D-131: the changeover is data, checked before anything is built."""

    BLOCK = {'heating_at_or_below_c': 14.1, 'cooling_at_or_above_c': 22.5,
             'minimum_mode_hours': 4.0, 'outdoor_averaging_hours': 0.0,
             'idle_override': True, 'idle_call_threshold_w': 100.0}

    def _check(self, **change):
        from btap.modeling.hvac.systems.fan_coils import changeover_parameters
        return changeover_parameters({'two_pipe_changeover': {**self.BLOCK, **change}})

    def test_the_shipped_block_is_accepted(self):
        from btap.modeling.hvac import catalog
        from btap.modeling.hvac.systems.fan_coils import changeover_parameters
        self.assertEqual(self.BLOCK, changeover_parameters(catalog.resolve(TPFC_DX)['sizing']))

    def test_refusals(self):
        from btap.modeling.hvac.systems.fan_coils import changeover_parameters
        with self.assertRaisesRegex(ValueError, 'two_pipe_changeover'):
            changeover_parameters({})
        for change, message in (({'heating_at_or_below_c': 22.5}, 'deadband'),
                                ({'minimum_mode_hours': -1}, 'negative'),
                                ({'outdoor_averaging_hours': -1}, 'negative'),
                                ({'cooling_at_or_above_c': True}, 'finite number'),
                                ({'cooling_at_or_above_c': float('nan')}, 'finite number'),
                                ({'minimum_mode_hours': None}, 'finite number'),
                                ({'idle_override': None}, 'true or false'),
                                ({'idle_override': 1}, 'true or false'),
                                ({'idle_call_threshold_w': 0}, 'positive finite'),
                                ({'idle_call_threshold_w': None}, 'positive finite'),
                                ({'idle_call_threshold_w': float('inf')}, 'positive finite')):
            with self.subTest(change), self.assertRaisesRegex(ValueError, message):
                self._check(**change)

    def test_the_override_off_needs_no_threshold(self):
        block = dict(self.BLOCK, idle_override=False)
        del block['idle_call_threshold_w']
        from btap.modeling.hvac.systems.fan_coils import changeover_parameters
        self.assertEqual({**block}, changeover_parameters({'two_pipe_changeover': block}))
