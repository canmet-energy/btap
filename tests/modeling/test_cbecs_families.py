import unittest

import btap.modeling as modeling
from tests.support import load_fixture, needs_sdk


@needs_sdk
class TestCbecsFamilies(unittest.TestCase):
    """Covers CBECS system families: forced-air furnace, residential central AC,
    district hot water baseboards, PVAV with gas boiler reheat, direct evap coolers,
    WSHP, and the DOAS fan-coil/WSHP composites."""

    def test_forced_air_furnace(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'Forced air furnace', zones)

        self.assertEqual(len(zones), len(result.air_loops), 'one furnace loop per zone')
        self.assertEqual(len(zones), len(model.getCoilHeatingGass()))
        self.assertEqual(0, len(model.getCoilCoolingDXSingleSpeeds()), 'heating only')
        self.assertEqual(len(zones), len(model.getAirLoopHVACOutdoorAirSystems()), 'ventilating')

    def test_residential_ac_composite(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'Residential AC with baseboard electric', zones)

        self.assertEqual('composite', result.family)
        self.assertEqual(len(zones), len(result.air_loops))
        self.assertEqual(len(zones), len(model.getCoilCoolingDXSingleSpeeds()))
        self.assertEqual(0, len(model.getCoilHeatingGass()), 'cooling-only central AC')
        self.assertEqual(0, len(model.getAirLoopHVACOutdoorAirSystems()),
                         'no OA on residential AC')
        self.assertEqual(len(zones), len(model.getZoneHVACBaseboardConvectiveElectrics()))

    def test_baseboard_district_hot_water(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'Baseboard district hot water', zones)

        self.assertEqual(len(zones), len(model.getZoneHVACBaseboardConvectiveWaters()))
        self.assertEqual(0, len(model.getBoilerHotWaters()), 'district source, no boilers')
        districts = len(model.getDistrictHeatingWaters()) + (
            len(model.getDistrictHeatings()) if hasattr(model, 'getDistrictHeatings') else 0)
        self.assertGreaterEqual(districts, 1)

    def test_pvav_dx_cooling(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'PVAV with gas boiler reheat', zones)

        self.assertEqual(1, len(model.getCoilCoolingDXTwoSpeeds()), 'packaged DX cooling')
        self.assertEqual(0, len(model.getChillerElectricEIRs()), 'no chiller plant')
        self.assertEqual(len(zones), len(model.getAirTerminalSingleDuctVAVReheats()))
        self.assertEqual(1 + len(zones), len(model.getCoilHeatingWaters()),
                         'HW main + reheat from gas boiler')
        self.assertTrue(all(b.fuelType() == 'NaturalGas' for b in model.getBoilerHotWaters()))

    def test_direct_evap_coolers_with_baseboards(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'Direct evap coolers with baseboard electric', zones)

        self.assertEqual(len(zones), len(model.getEvaporativeCoolerDirectResearchSpecials()))
        self.assertEqual(len(zones), len(model.getZoneHVACBaseboardConvectiveElectrics()))
        spms = model.getSetpointManagerFollowOutdoorAirTemperatures()
        self.assertEqual(len(zones), len(spms))
        self.assertEqual('OutdoorAirWetBulb', spms[0].referenceTemperatureType())

    def test_doas_with_wshp_composite(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(
            model, 'DOAS with water source heat pumps fluid cooler with boiler', zones)

        # DOAS half
        self.assertEqual(1, len(result.air_loops))
        self.assertEqual(len(zones), len(model.getAirTerminalSingleDuctUncontrolleds()))
        # WSHP half: per-zone units on the heat pump loop
        wshps = model.getZoneHVACWaterToAirHeatPumps()
        self.assertEqual(len(zones), len(wshps))
        hp_loop = next((pl for pl in model.getPlantLoops()
                        if pl.nameString() == 'Heat Pump Loop'), None)
        self.assertIsNotNone(hp_loop)
        self.assertEqual(1, len(model.getEvaporativeFluidCoolerSingleSpeeds()))
        self.assertEqual(1, len(model.getBoilerHotWaters()))
        self.assertEqual(len(zones), len(model.getCoilHeatingWaterToAirHeatPumpEquationFits()))
        self.assertTrue(all(c.plantLoop().is_initialized()
                            for c in model.getCoilHeatingWaterToAirHeatPumpEquationFits()))

    def test_doas_with_fan_coils_composite(self):
        from btap._compat import sorted_by_name

        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        result = modeling.build_system(model, 'DOAS with fan coil chiller with boiler', zones)

        # exactly ONE air loop (the DOAS) — the fan-coil part must not build its MAU
        self.assertEqual(1, len(result.air_loops))
        self.assertEqual(1, len(model.getAirLoopHVACs()))
        self.assertEqual(len(zones), len(model.getZoneHVACFourPipeFanCoils()))
        # full hydronic plant from the fan-coil part
        self.assertEqual(2, len(model.getChillerElectricEIRs()))
        self.assertEqual(2, len(model.getBoilerHotWaters()))
        self.assertEqual(1, len(model.getCoolingTowerSingleSpeeds()))


if __name__ == '__main__':
    unittest.main()


@needs_sdk
class TestEvapCoolerLegacyControls(unittest.TestCase):
    """The three legacy model_add_evap_cooler behaviours (phylroy, evap option
    2): 100% outdoor air, airflow sized at the cooler's 70 F design supply,
    and a fan that runs only on a zone cooling call — with the ventilation
    gap that follows disclosed, and its EMS objects removed by teardown."""

    SUPPLY_C = 21.111111111111143

    def _build(self, model, zones, **kwargs):
        import warnings
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            result = modeling.build_system(model, 'evap', zones, **kwargs)
        return result, [str(w.message) for w in caught]

    def test_runs_on_full_outdoor_air_sized_at_its_supply_temperature(self):
        """100% outdoor air at or above the 21.1 C supply temperature, return
        air mixed below it (#449): an EMS program switches the minimum
        fraction, and a dry-bulb economizer mixes to the supply setpoint."""
        model = load_fixture()
        zones = list(model.getThermalZones())
        result, _ = self._build(model, zones)
        programs = {p.nameString(): p for p in model.getEnergyManagementSystemPrograms()}
        for loop in result.air_loops:
            controller = loop.airLoopHVACOutdoorAirSystem().get().getControllerOutdoorAir()
            self.assertEqual('FixedDryBulb', controller.getEconomizerControlType())
            minimum = controller.minimumFractionofOutdoorAirSchedule()
            self.assertTrue(minimum.is_initialized(), loop.nameString())
            name = minimum.get().nameString()
            self.assertTrue(name.endswith('_FullOA'), name)
            lines = programs[f'{name}Program'].lines()
            self.assertEqual(f'IF {name.removesuffix("_FullOA")}_OAT >= {self.SUPPLY_C!r}',
                             lines[0].strip())
            self.assertAlmostEqual(
                self.SUPPLY_C,
                loop.sizingSystem().centralCoolingDesignSupplyAirTemperature())
        for zone in zones:
            self.assertAlmostEqual(
                self.SUPPLY_C, zone.sizingZone().zoneCoolingDesignSupplyAirTemperature())

    def _cooling_call(self, model, loop):
        """The loop's availability actuator, sensor and program."""
        schedule = loop.availabilitySchedule()
        actuator = next((a for a in model.getEnergyManagementSystemActuators()
                         if a.actuatedComponent().is_initialized()
                         and a.actuatedComponent().get().handle() == schedule.handle()), None)
        self.assertIsNotNone(actuator, f'{loop.nameString()}: availability not actuated')
        prefix = actuator.nameString().rsplit('_', 1)[0]
        sensors = {s.nameString(): s for s in model.getEnergyManagementSystemSensors()}
        program = next(p for p in model.getEnergyManagementSystemPrograms()
                       if p.nameString() == f'{prefix}_Program')
        return actuator, sensors, prefix, program

    def test_loop_runs_only_on_a_zone_cooling_call(self):
        model = load_fixture()
        zones = list(model.getThermalZones())
        result, _ = self._build(model, zones)
        managers = list(model.getEnergyManagementSystemProgramCallingManagers())
        for loop in result.air_loops:
            zone = loop.thermalZones()[0]
            actuator, sensors, prefix, program = self._cooling_call(model, loop)
            self.assertEqual('Schedule Value', actuator.actuatedComponentControlType())
            sensor = sensors[f'{prefix}_Load']
            self.assertEqual(zone.nameString(), sensor.keyName())
            self.assertEqual(
                'Zone Predicted Sensible Load to Cooling Setpoint Heat Transfer Rate',
                sensor.outputVariableOrMeterName())
            self.assertEqual(f'IF {sensor.nameString()} < 0.0', program.lines()[0].strip())
            manager = next(m for m in managers
                           if any(p.handle() == program.handle() for p in m.programs()))
            self.assertEqual('AfterPredictorAfterHVACManagers', manager.callingPoint())

    def test_an_availability_schedule_composes_with_the_cooling_call(self):
        model = load_fixture()
        zones = list(model.getThermalZones())
        hours = model.alwaysOffDiscreteSchedule()
        result, _ = self._build(model, zones, availability_schedule=hours)
        for loop in result.air_loops:
            self.assertNotEqual(hours.handle(), loop.availabilitySchedule().handle(),
                                'the schedule must not replace the cooling call')
            _, sensors, prefix, program = self._cooling_call(model, loop)
            self.assertEqual(hours.nameString(), sensors[f'{prefix}_Hours'].keyName())
            self.assertIn(f'({prefix}_Hours > 0.0)', program.lines()[0])

    def test_ventilation_gap_is_an_audit_warning(self):
        from btap.audit import AuditLog
        model = load_fixture()
        zones = list(model.getThermalZones())
        audit = AuditLog()
        _, caught = self._build(model, zones, audit=audit)
        gaps = [e for e in audit.entries
                if e['level'] == 'warning' and 'NO OUTDOOR AIR' in e['action']]
        self.assertEqual(1, len(gaps), [e['action'] for e in audit.entries])
        self.assertEqual(sorted(z.nameString() for z in zones), gaps[0]['inputs']['zones'])
        self.assertTrue(any('NO OUTDOOR AIR' in m for m in caught), 'never silent')

    def test_no_gap_where_a_zone_erv_ventilates_the_zone(self):
        import openstudio

        from btap.audit import AuditLog
        model = load_fixture()
        zones = sorted(model.getThermalZones(), key=lambda z: z.nameString())
        erv = openstudio.model.ZoneHVACEnergyRecoveryVentilator(model)
        erv.addToThermalZone(zones[0])
        audit = AuditLog()
        _, caught = self._build(model, zones, audit=audit)
        gaps = [e for e in audit.entries if 'NO OUTDOOR AIR' in e['action']]
        self.assertEqual(1, len(gaps))
        self.assertEqual(sorted(z.nameString() for z in zones[1:]), gaps[0]['inputs']['zones'])

    def test_no_gap_where_every_zone_has_an_erv(self):
        import openstudio

        from btap.audit import AuditLog
        model = load_fixture()
        zones = list(model.getThermalZones())
        for zone in zones:
            openstudio.model.ZoneHVACEnergyRecoveryVentilator(model).addToThermalZone(zone)
        audit = AuditLog()
        _, caught = self._build(model, zones, audit=audit)
        self.assertFalse([e for e in audit.entries if 'NO OUTDOOR AIR' in e['action']])
        self.assertFalse([m for m in caught if 'NO OUTDOOR AIR' in m])

    def test_teardown_removes_the_cooling_call_objects(self):
        model = load_fixture()
        zones = list(model.getThermalZones())
        self._build(model, zones)
        self.assertTrue(model.getEnergyManagementSystemPrograms())
        modeling.remove_hvac_from_zones(model, zones)
        for getter in ('getEnergyManagementSystemProgramCallingManagers',
                       'getEnergyManagementSystemPrograms',
                       'getEnergyManagementSystemActuators',
                       'getEnergyManagementSystemSensors'):
            left = [o.nameString() for o in getattr(model, getter)() if 'Evap' in o.nameString()]
            self.assertEqual([], left, getter)
        self.assertEqual([], [s.nameString() for s in model.getScheduleConstants()
                              if 'Evap_Cooling_Call' in s.nameString()])
        self.assertEqual([], [s.nameString() for s in model.getScheduleConstants()
                              if s.nameString().startswith('BTAP_Evap_')])
