"""Ground-source heat-pump plant templates and borefield sizing (D-117, #290).

Ported from the canmet-energy/campus `add_gshp_with_backup` measure. These
tests need the SDK only: no EnergyPlus and no GHEDesigner. The simulated
proof is tests/modeling/test_gshp_end_to_end.py.
"""

from __future__ import annotations

import unittest
import warnings

from tests.support import EPW, load_fixture, needs_sdk

FAN_COILS = 'mau-fc4-gas-gasboiler-scrollchiller'
#: hw-gshp-* serving four-pipe fan coils requires the 60 -> 55 C reset.
FAN_COIL_CONTROLS = {'hw_controls': {'loop_reset_c': [60, 55]}}


def _zones(model):
    from btap._compat import sorted_by_name
    return sorted_by_name(model.getThermalZones())


def _build(model, row=FAN_COILS, **kwargs):
    from btap import modeling
    kwargs.setdefault('config', FAN_COIL_CONTROLS if row == FAN_COILS else None)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return modeling.build_system(model, row, _zones(model), **kwargs)


def _ground_loops(model):
    from btap.modeling.hvac.systems import ground_source
    return ground_source.ground_loops(model)


def _demand_heat_pumps(loop):
    return sorted(c.nameString() for c in loop.demandComponents()
                  if c.iddObjectType().valueName().startswith('OS_HeatPump_PlantLoop_EIR'))


@needs_sdk
class TestTheTemplates(unittest.TestCase):

    def test_three_ground_source_templates_are_listed(self):
        from btap.modeling.hvac import plants
        listed = {p['id']: p['loop'] for p in plants.listing()}
        self.assertEqual('hot_water', listed['hw-gshp-gas-backup'])
        self.assertEqual('hot_water', listed['hw-gshp-elec-backup'])
        self.assertEqual('chilled_water', listed['chw-gshp'])

    def test_a_selected_config_names_its_plants(self):
        from btap.modeling.hvac import catalog, plants
        config = plants.select(catalog.resolve(FAN_COILS),
                               {'hw_plant': 'hw-gshp-gas-backup', 'chw_plant': 'chw-gshp'}, 'x')
        self.assertEqual({'hot_water': 'hw-gshp-gas-backup', 'chilled_water': 'chw-gshp'},
                         plants.plant_of(config))

    def test_the_taxonomy_names_a_ground_source_plant(self):
        from btap.modeling.hvac import catalog, plants, taxonomy
        config = plants.select(catalog.resolve(FAN_COILS),
                               {'hw_plant': 'hw-gshp-elec-backup', 'chw_plant': 'chw-gshp'}, 'x')
        facets = taxonomy.facets(config)
        self.assertEqual(['gshp', 'electric_boiler'], facets['hw_plant'])
        self.assertEqual(['gshp'], facets['chw_plant'])
        self.assertEqual('ground', facets['heat_rejection'])
        self.assertIn('ground-source heat pump (heating and cooling)', taxonomy.display(config))


@needs_sdk
class TestTheBuild(unittest.TestCase):

    def test_hot_and_chilled_water_SHARE_one_ground_loop(self):
        model = load_fixture()
        result = _build(model, hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp')
        loops = _ground_loops(model)
        self.assertEqual(['Ground Loop'], [loop.nameString() for loop in loops])
        self.assertEqual(['Ground Loop'], result.ground_loops)
        self.assertEqual(['Ground-Source Heat Pump Cooling', 'Ground-Source Heat Pump Heating'],
                         _demand_heat_pumps(loops[0]))

    def test_a_hot_water_plant_alone_gets_its_own_ground_loop(self):
        model = load_fixture()
        _build(model, hw_plant='hw-gshp-gas-backup')
        loops = _ground_loops(model)
        self.assertEqual(1, len(loops))
        self.assertEqual(['Ground-Source Heat Pump Heating'], _demand_heat_pumps(loops[0]))

    def test_a_later_call_ADOPTS_the_plant_and_builds_no_second_ground_loop(self):
        from btap import modeling
        model = load_fixture()
        zones = _zones(model)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            modeling.build_system(model, FAN_COILS, zones[:2], hw_plant='hw-gshp-elec-backup',
                                  chw_plant='chw-gshp', config=FAN_COIL_CONTROLS)
            second = modeling.build_system(model, FAN_COILS, zones[2:],
                                           hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp',
                                           config=FAN_COIL_CONTROLS)
        self.assertEqual([], second.ground_loops)
        self.assertEqual(1, len(_ground_loops(model)))
        self.assertEqual(1, len(model.getHeatPumpPlantLoopEIRHeatings()))

    def test_the_heat_pumps_are_campus_EIR_units_on_the_DERIVED_curves(self):
        from btap.modeling.hvac.components import curves
        from btap.modeling.hvac.systems import ground_source
        model = load_fixture()
        _build(model, hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp')
        self.assertEqual([], list(model.getHeatPumpWaterToWaterEquationFitHeatings()))
        heating = model.getHeatPumpPlantLoopEIRHeatings()[0]
        cooling = model.getHeatPumpPlantLoopEIRCoolings()[0]
        for unit, names in ((heating, ground_source.HEATING_CURVES),
                            (cooling, ground_source.COOLING_CURVES)):
            self.assertEqual('WaterSource', unit.condenserType())
            self.assertEqual(list(names), [
                unit.capacityModifierFunctionofTemperatureCurve().nameString(),
                unit.electricInputtoOutputRatioModifierFunctionofTemperatureCurve().nameString(),
                unit.electricInputtoOutputRatioModifierFunctionofPartLoadRatioCurve().nameString()])
            self.assertAlmostEqual(curves.data()[names[1]]['reference_cop'],
                                   unit.referenceCoefficientofPerformance())
            # y is the SOURCE inlet temperature: performance follows the ground,
            # which campus's flat curves did not.
            capft = unit.capacityModifierFunctionofTemperatureCurve().to_CurveBiquadratic().get()
            self.assertNotEqual(0.0, capft.coefficient4y())
            self.assertEqual(ground_source.MAX_SOURCE_TEMP_C, unit.maximumSourceInletTemperature())
        self.assertEqual(ground_source.HEATING_MIN_SOURCE_TEMP_C,
                         heating.minimumSourceInletTemperature())
        self.assertEqual(ground_source.GROUND_LOOP_MIN_TEMP_C,
                         cooling.minimumSourceInletTemperature())
        floor = cooling.minimumSupplyWaterTemperatureCurve().get().to_CurveLinear().get()
        self.assertEqual(7.0, floor.coefficient1Constant())

    def test_the_backup_boiler_is_in_SERIES_behind_the_heat_pump_on_its_own_setpoint(self):
        model = load_fixture()
        _build(model, hw_plant='hw-gshp-gas-backup')
        loop = model.getPlantLoopByName('Ground-Source Heat Pump Hot Water Loop').get()
        # no heating-load scheme: it handed the boiler only the load above the
        # heat pump's NOMINAL capacity (D-117)
        self.assertFalse(loop.plantEquipmentOperationHeatingLoad().is_initialized())
        heat_pump = model.getHeatPumpPlantLoopEIRHeatings()[0]
        self.assertEqual('Setpoint', heat_pump.controlType())
        boiler = model.getBoilerHotWaterByName('Backup Boiler').get()
        self.assertEqual('NaturalGas', boiler.fuelType())
        self.assertEqual('LeavingSetpointModulated', boiler.boilerFlowMode())
        hp_outlet = heat_pump.supplyOutletModelObject().get()
        self.assertEqual(boiler.inletModelObject().get().handle(), hp_outlet.handle())

        def low_setpoint(node):
            (manager,) = node.setpointManagers()
            return manager.to_SetpointManagerOutdoorAirReset().get() \
                .setpointatOutdoorLowTemperature()
        boiler_outlet = boiler.outletModelObject().get().to_Node().get()
        self.assertEqual(60.0, low_setpoint(hp_outlet.to_Node().get()))
        self.assertEqual(59.0, low_setpoint(boiler_outlet))
        self.assertEqual(60.0, low_setpoint(loop.supplyOutletNode()))

    def test_the_ground_loop_is_the_campus_glycol_loop_with_a_PROVISIONAL_field(self):
        from btap.modeling.hvac.systems import ground_source
        model = load_fixture()
        _build(model, hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp')
        loop = _ground_loops(model)[0]
        self.assertEqual('PropyleneGlycol', loop.fluidType())
        self.assertEqual(40, loop.glycolConcentration())
        self.assertEqual(-10.0, loop.minimumLoopTemperature())
        self.assertEqual('provisional', loop.additionalProperties()
                         .getFeatureAsString(ground_source.BOREFIELD_FEATURE).get())
        ghx = ground_source.borefield(loop)
        self.assertEqual(25, ghx.numberofBoreHoles().get())
        self.assertEqual(100.0, ghx.boreHoleLength().get())

    def test_the_build_DISCLOSES_the_provisional_field(self):
        from btap import modeling
        from btap.audit import AuditLog
        model = load_fixture()
        audit = AuditLog()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            modeling.build_system(model, FAN_COILS, _zones(model), config=FAN_COIL_CONTROLS,
                                  hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp',
                                  audit=audit)
        self.assertTrue(any('PROVISIONAL borefield' in str(w.message) for w in caught))
        self.assertTrue(any('PROVISIONAL borefield' in e['action'] and e.get('ruling') == 'D-117'
                            for e in audit.warnings))

    def test_it_is_classified_GROUND_SOURCE_not_purchased(self):
        from btap import modeling
        model = load_fixture()
        _build(model, hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp')
        facts = modeling.characterize(model, audit=None)
        self.assertEqual({'heating': False, 'cooling': False}, facts['purchased_energy'])
        for group in facts['zone_groups']:
            self.assertTrue(group['heated'] and group['cooled'])
            self.assertEqual(['external'], group['heat_pump_sources'])
            self.assertEqual([], group['unclassified_conditioning'])
        by_name = {p['name']: p for p in facts['plants']}
        self.assertTrue(by_name['Ground Loop'].get('hp_source_loop'))
        self.assertEqual('external', by_name['Ground-Source Heat Pump Hot Water Loop']['hp_source'])

    def test_an_ordinary_boiler_system_never_adopts_the_heat_pump_plant(self):
        from btap import modeling
        model = load_fixture()
        zones = _zones(model)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            modeling.build_system(model, FAN_COILS, zones[:2], hw_plant='hw-gshp-elec-backup',
                                  config=FAN_COIL_CONTROLS)
            modeling.build_system(model, 'bb-hwbb-gasboiler', zones[2:])
        self.assertEqual(2, len([loop for loop in model.getPlantLoops()
                                 if loop.sizingPlant().loopType() == 'Heating']))

    def test_teardown_leaves_no_stranded_heat_pump_or_ground_loop(self):
        from btap import modeling
        model = load_fixture()
        _build(model, hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp')
        modeling.remove_hvac_from_zones(model, _zones(model))
        self.assertEqual([], [loop.nameString() for loop in model.getPlantLoops()])
        self.assertEqual([], list(model.getHeatPumpPlantLoopEIRHeatings()))
        self.assertEqual([], list(model.getHeatPumpPlantLoopEIRCoolings()))
        self.assertEqual([], list(model.getGroundHeatExchangerVerticals()))


@needs_sdk
class TestRefusals(unittest.TestCase):

    def test_fan_coils_without_the_reset_are_refused_before_teardown(self):
        from btap import modeling
        model = load_fixture()
        with self.assertRaisesRegex(ValueError, 'needs hw_controls loop_reset_c'):
            modeling.build_system(model, FAN_COILS, _zones(model),
                                  hw_plant='hw-gshp-elec-backup')

    def test_air_to_water_only_controls_are_refused(self):
        from btap.modeling.hvac.systems import plant_loops
        with self.assertRaisesRegex(ValueError, 'do not apply to the ground-source plant'):
            plant_loops.validate_plant_config(
                {'needs_boiler': True, 'hw_source': 'gshp',
                 'hw_controls': {'heat_pump_max_c': 55}})
        with self.assertRaisesRegex(ValueError, "hw_supply applies only to hw_source 'awhp'"):
            plant_loops.validate_plant_config(
                {'needs_boiler': True, 'hw_source': 'gshp', 'hw_supply': 'boiler_lift'})
        with self.assertRaisesRegex(ValueError, 'does not apply to a heat-pump plant'):
            plant_loops.validate_plant_config(
                {'needs_boiler': True, 'hw_source': 'gshp', 'hot_water_profile': 'x'})


@needs_sdk
class TestSizeBorefieldContract(unittest.TestCase):
    """What `size_borefield` refuses, and what it writes, without GHEDesigner."""

    def test_it_refuses_unknown_and_invalid_options_first(self):
        from btap import modeling
        model = load_fixture()
        with self.assertRaisesRegex(ValueError, 'does not take'):
            modeling.size_borefield(model, EPW, borehole_count=4)
        with self.assertRaisesRegex(ValueError, 'min_source_temp_c must be at least -10'):
            modeling.size_borefield(model, EPW, min_source_temp_c=-12.0)

    def test_it_refuses_a_model_with_no_ground_loop(self):
        from btap import modeling
        with self.assertRaisesRegex(ValueError, 'no ground loop'):
            modeling.size_borefield(load_fixture(), EPW)

    def test_it_refuses_UNSIZED_heat_pumps_naming_the_sizing_run(self):
        from btap import modeling
        model = load_fixture()
        _build(model, hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp')
        with self.assertRaisesRegex(ValueError, 'Run a sizing simulation first'):
            modeling.size_borefield(model, EPW)

    def test_without_GHEDesigner_it_names_the_install_command(self):
        from importlib import metadata
        from unittest import mock

        from btap.modeling.hvac import borefield

        def missing(name):
            raise metadata.PackageNotFoundError(name)
        with mock.patch.object(metadata, 'version', missing):
            with self.assertRaisesRegex(borefield.GhedesignerUnavailable,
                                        r"pip install 'canmet-btap\[gshp\]'"):
                borefield._ghedesigner()
        with mock.patch.object(metadata, 'version', lambda name: '1.6'):
            with self.assertRaisesRegex(borefield.GhedesignerUnavailable, 'verified against'):
                borefield._ghedesigner()

    def test_a_designed_field_is_WRITTEN_into_the_model(self):
        from btap.modeling.hvac import borefield
        from btap.modeling.hvac.systems import ground_source
        model = load_fixture()
        _build(model, hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp')
        loop = _ground_loops(model)[0]
        g_functions = [(-8.5, -1.2), (-4.0, 1.5), (0.0, 4.2), (3.0, 6.9)]
        field = {'borehole_count': 12, 'borehole_length_m': 120.0, 'borehole_spacing_m': 7.5,
                 'g_function_reference_ratio': 0.075 / 120.0, 'g_functions': g_functions,
                 'properties': ground_source.BOREFIELD_PROPERTIES}
        borefield._write_field(loop, borefield._validate_field(field), 0.006,
                               (9.0, 11.5, 30, 'test'))
        ghx = ground_source.borefield(loop)
        self.assertEqual(12, ghx.numberofBoreHoles().get())
        self.assertEqual(120.0, ghx.boreHoleLength().get())
        self.assertAlmostEqual(0.006, ghx.designFlowRate().get())
        self.assertAlmostEqual(0.006, loop.maximumLoopFlowRate().get())
        self.assertEqual(g_functions, [(g.lnValue(), g.gValue()) for g in ghx.gFunctions()])
        self.assertAlmostEqual(0.075 / 120.0, ghx.gFunctionReferenceRatio())
        ground = ground_source.kusuda(ghx)
        self.assertAlmostEqual(9.0, ground.averageSoilSurfaceTemperature().get())
        self.assertAlmostEqual(11.5, ground.averageAmplitudeofSurfaceTemperature().get())
        self.assertEqual(9.0, ground_source.setpoint_schedule(loop).value())
        self.assertEqual('sized', loop.additionalProperties()
                         .getFeatureAsString(ground_source.BOREFIELD_FEATURE).get())

    def test_an_invalid_field_is_refused(self):
        from btap.modeling.hvac import borefield
        from btap.modeling.hvac.systems import ground_source
        field = {'borehole_count': 12, 'borehole_length_m': 120.0, 'borehole_spacing_m': 7.5,
                 'g_function_reference_ratio': 0.075 / 120.0,
                 'g_functions': [(1.0, 2.0), (0.5, 3.0)],
                 'properties': ground_source.BOREFIELD_PROPERTIES}
        with self.assertRaisesRegex(RuntimeError, 'invalid borefield'):
            borefield._validate_field(field)


class TestTheGroundLoadProfile(unittest.TestCase):
    """Campus `_ground_load_profile`, stdlib only."""

    def test_extraction_and_rejection_ramp_from_the_balance_point(self):
        from btap.modeling.hvac import borefield
        loads = borefield.ground_load_profile([-20.0, -1.0, 18.0, 25.0, 32.0],
                                              100.0, 4.0, 50.0, 5.0)
        self.assertAlmostEqual(100.0 * 0.75, loads[0])
        self.assertAlmostEqual(100.0 * 0.5 * 0.75, loads[1])
        self.assertAlmostEqual(0.0, loads[2])
        self.assertAlmostEqual(-50.0 * 0.5 * 1.2, loads[3])
        self.assertAlmostEqual(-50.0 * 1.2, loads[4])

    def test_a_climate_with_no_heating_hours_is_refused(self):
        from btap.modeling.hvac import borefield
        with self.assertRaisesRegex(ValueError, 'no heating hours'):
            borefield.ground_load_profile([20.0, 25.0], 100.0, 3.5, 0.0, 4.5)

    def test_the_design_flow_is_the_campus_source_side_flow(self):
        from btap.modeling.hvac import borefield
        flow = borefield.design_flow(100_000.0, 3.5, 50_000.0, 4.5)
        expected = (100_000.0 * (1 - 1 / 3.5) + 50_000.0 * (1 + 1 / 4.5)) / (1040.0 * 3700.0 * 3.5)
        self.assertAlmostEqual(expected, flow)


class TestTheDerivedEIRCurves(unittest.TestCase):
    """scripts/derive_gshp_eir_curves.py: stdlib only."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        import json
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location(
            'derive_gshp_eir_curves', root / 'scripts' / 'derive_gshp_eir_curves.py')
        cls.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.script)
        cls.curves = json.loads(cls.script.CURVES.read_text(encoding='utf-8'))['curves']

    def test_curves_json_holds_exactly_the_derivation(self):
        self.assertEqual(0, self.script.check())

    def test_the_plant_is_rated_at_the_ENERGY_STAR_closed_loop_minimum(self):
        # ENERGY STAR Geothermal Heat Pumps v3.2, Table 1, closed-loop
        # water-to-water: EER 16.1, COP 3.1 (data/provenance/gshp_eir.json)
        rated = self.script.provenance()['reference_cop']
        self.assertEqual(3.1, rated['heating'])
        self.assertAlmostEqual(16.1 / 3.412142, rated['cooling'], places=9)
        self.assertEqual(3.1, self.curves['GSHP-EIR-HEATING-EIRFT']['reference_cop'])
        self.assertEqual(4.7184, self.curves['GSHP-EIR-COOLING-EIRFT']['reference_cop'])

    def test_capacity_reproduces_the_equation_fit_EXACTLY(self):
        s = self.script
        for mode, sign in (('heating', -1.0), ('cooling', 1.0)):
            prefix, cap_name, _, dt, (tlo_r, tsi_r), _ = s.MODES[mode]
            cap = s._coefficients(self.curves[cap_name])
            at_ref = s._equation_fit(cap, tlo_r + sign * dt, tsi_r)
            capft = [self.curves[f'{prefix}-CAPFT'][k] for k in (
                'coeff_1_constant', 'coeff_2_x', 'coeff_3_x2', 'coeff_4_y', 'coeff_5_y2',
                'coeff_6_xy')]
            for tlo, tsi in ((tlo_r, tsi_r), (tlo_r + 4, -5.0), (tlo_r - 3, 20.0)):
                with self.subTest(mode=mode, tlo=tlo, tsi=tsi):
                    self.assertAlmostEqual(
                        s._equation_fit(cap, tlo + sign * dt, tsi) / at_ref,
                        s._biquadratic(capft, tlo, tsi), places=8)

    def test_EIR_is_ONE_at_the_reference_point_and_COP_follows_the_source(self):
        s = self.script
        for mode in ('heating', 'cooling'):
            prefix, _, _, _, (tlo_r, tsi_r), _ = s.MODES[mode]
            spec = self.curves[f'{prefix}-EIRFT']
            eirft = [spec[k] for k in ('coeff_1_constant', 'coeff_2_x', 'coeff_3_x2',
                                       'coeff_4_y', 'coeff_5_y2', 'coeff_6_xy')]
            self.assertAlmostEqual(1.0, s._biquadratic(eirft, tlo_r, tsi_r), places=6)
            self.assertLess(spec['fit_rms_relative_error'], 0.02)
        # heating COP rises with a warmer source (equation fit: 2.35 at -1.3 C,
        # 3.22 at 9 C source, 60/55 C supply)
        heat = self.curves['GSHP-EIR-HEATING-EIRFT']
        coeffs = [heat[k] for k in ('coeff_1_constant', 'coeff_2_x', 'coeff_3_x2',
                                    'coeff_4_y', 'coeff_5_y2', 'coeff_6_xy')]
        self.assertLess(s._biquadratic(coeffs, 55.0, 9.0), s._biquadratic(coeffs, 60.0, -1.3))


if __name__ == '__main__':
    unittest.main()
