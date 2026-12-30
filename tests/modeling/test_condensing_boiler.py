"""The condensing gas-boiler plant (D-120, #291).

`hw-gas-boiler-condensing`: both boilers rated at the ENERGY STAR minimum,
evaluated on the return water, on a two-variable efficiency table derived
from NECB 2025 Table 8.4.6.2's Condensing row. SDK only, no EnergyPlus; the
annual evidence is in D-120.
"""

from __future__ import annotations

import importlib.util
import json
import unittest
import warnings
from pathlib import Path

from tests.support import load_fixture, needs_sdk

ROOT = Path(__file__).resolve().parents[2]
CONDENSING = 'bb-hwbb-condgasboiler'
CONVENTIONAL = 'bb-hwbb-gasboiler'
CURVE = 'BOILER-CONDENSING-PLF-FPLR-TRETURN'
PROFILE = {'name': 'condensing_low_temperature', 'design_exit_temperature': 60.0,
           'design_temperature_difference': 20.0, 'setpoint_temperature': 60.0}


def _zones(model):
    from btap._compat import sorted_by_name
    return sorted_by_name(model.getThermalZones())


def _build(model, row, zones=None):
    from btap import modeling
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        modeling.build_system(model, row, zones if zones is not None else _zones(model))


def _signatures(model):
    from btap.stock import fingerprint
    return [str(fingerprint.signature(c)) for _, c in fingerprint.model_components(model)]


class TestTheDerivedCurve(unittest.TestCase):
    """scripts/derive_condensing_boiler_curve.py: stdlib only."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            'derive_condensing_boiler_curve',
            ROOT / 'scripts' / 'derive_condensing_boiler_curve.py')
        cls.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.script)
        curves = ROOT / 'src' / 'btap' / 'modeling' / 'hvac' / 'data' / 'curves.json'
        cls.curve = json.loads(curves.read_text(encoding='utf-8'))['curves'][CURVE]

    def test_curves_json_holds_exactly_the_derivation(self):
        self.assertEqual(0, self.script.check())

    def test_the_plant_is_rated_at_the_ENERGY_STAR_minimum(self):
        # ENERGY STAR Commercial Packaged Boilers v1.0, 3.A(a): TE >= 94.0 %
        self.assertEqual(0.94, self.curve['rated_thermal_efficiency'])

    def test_a_colder_return_and_full_load_are_both_more_efficient(self):
        plr, temp = (v['values'] for v in self.curve['independent_variables'])
        out = self.curve['output_values']

        def at(i, j):
            return out[i * len(temp) + j]

        full = len(plr) - 1
        self.assertGreater(at(full, 0), at(full, len(temp) - 1),
                           'condensing: a colder return must be more efficient')
        self.assertAlmostEqual(1.0, at(full, 0), places=3,
                               msg='normalised at full load and the 80 F test inlet')


@needs_sdk
class TestThePlant(unittest.TestCase):

    def test_both_boilers_condense(self):
        model = load_fixture()
        _build(model, CONDENSING)
        boilers = list(model.getBoilerHotWaters())
        self.assertEqual(2, len(boilers))
        for boiler in boilers:
            with self.subTest(boiler=boiler.nameString()):
                self.assertAlmostEqual(0.94, boiler.nominalThermalEfficiency())
                self.assertEqual('EnteringBoiler',
                                 boiler.efficiencyCurveTemperatureEvaluationVariable().get())
                curve = boiler.normalizedBoilerEfficiencyCurve().get()
                self.assertEqual(CURVE, curve.nameString())
                self.assertEqual(2, curve.numVariables())
                self.assertTrue(curve.to_TableLookup().is_initialized())

    def test_condensing_boilers_run_variable_flow(self):
        """D-137: constant flow sent the surplus round the demand bypass and
        held the return at 53-58 C, above the flue dew point."""
        model = load_fixture()
        _build(model, CONDENSING)
        self.assertEqual(['LeavingSetpointModulated'] * 2,
                         [b.boilerFlowMode() for b in model.getBoilerHotWaters()])

    def test_the_conventional_plant_is_unchanged(self):
        model = load_fixture()
        _build(model, CONVENTIONAL)
        for boiler in model.getBoilerHotWaters():
            self.assertFalse(boiler.normalizedBoilerEfficiencyCurve().is_initialized())
            self.assertEqual('ConstantFlow', boiler.boilerFlowMode())
            self.assertNotIn('btap_boiler_type',
                             boiler.additionalProperties().featureNames())

    def test_the_loop_runs_at_60_C_with_a_40_C_return(self):
        model = load_fixture()
        _build(model, CONDENSING)
        loop = next(pl for pl in model.getPlantLoops() if pl.supplyComponents(
            model.getBoilerHotWaters()[0].iddObjectType()))
        sizing = loop.sizingPlant()
        self.assertAlmostEqual(60.0, sizing.designLoopExitTemperature())
        self.assertAlmostEqual(20.0, sizing.loopDesignTemperatureDifference())

    def test_the_table_translates_with_the_part_load_ratio_first(self):
        import openstudio

        model = load_fixture()
        _build(model, CONDENSING)
        workspace = openstudio.energyplus.ForwardTranslator().translateModel(model)
        tables = workspace.getObjectsByType(openstudio.IddObjectType('Table:Lookup'))
        self.assertEqual(1, len({t.nameString() for t in tables}))
        lists = workspace.getObjectsByType(
            openstudio.IddObjectType('Table:IndependentVariableList'))
        names = [lists[0].getString(i).get() for i in range(1, lists[0].numFields())]
        self.assertEqual([f'{CURVE} PLR', f'{CURVE} Entering Water Temperature'], names)


@needs_sdk
class TestReuse(unittest.TestCase):
    """The boiler type is plant identity: never shared with a conventional
    plant, always shared with another condensing one."""

    def test_condensing_and_conventional_plants_are_never_merged(self):
        from btap.modeling.hvac.systems import plant_loops

        model = load_fixture()
        conventional = plant_loops.hot_water(model, profile=PROFILE)
        condensing = plant_loops.hot_water(model, profile=PROFILE, boiler_type='condensing')
        self.assertNotEqual(conventional.handle(), condensing.handle())
        self.assertIsNone(plant_loops.loop_boiler_type(conventional))
        self.assertEqual('condensing', plant_loops.loop_boiler_type(condensing))
        again = plant_loops.hot_water(model, profile=PROFILE, boiler_type='condensing')
        self.assertEqual(condensing.handle(), again.handle())
        plain = plant_loops.hot_water(model, profile=PROFILE)
        self.assertEqual(conventional.handle(), plain.handle())

    def test_two_rows_on_one_model_build_two_plants(self):
        model = load_fixture()
        zones = _zones(model)
        _build(model, CONVENTIONAL, zones[:2])
        _build(model, CONDENSING, zones[2:])
        self.assertEqual(4, len(model.getBoilerHotWaters()))
        self.assertEqual(2, sum(1 for b in model.getBoilerHotWaters()
                                if b.normalizedBoilerEfficiencyCurve().is_initialized()))


class TestRefusals(unittest.TestCase):

    def test_the_plant_config_refuses_what_cannot_condense(self):
        from btap.modeling.hvac.systems import plant_loops

        for config, message in (
                ({'hw_source': 'district'}, "only to hw_source 'boiler'"),
                ({'boiler_fuel': 'Electricity'}, 'burns'),
                ({'boiler_type': 'atmospheric'}, 'must be one of')):
            config = {'needs_boiler': True, 'boiler_type': 'condensing', **config}
            with self.subTest(config=config):
                with self.assertRaisesRegex(ValueError, message):
                    plant_loops.validate_plant_config(config)

    def test_a_heat_pump_plant_takes_no_boiler_type(self):
        from btap.modeling.hvac import plants

        stray = plants._inapplicable({'needs_boiler': True, 'hw_source': 'awhp',
                                      'boiler_type': 'condensing'}, 'hot_water')
        self.assertIn('boiler_type', stray)
        stray = plants._inapplicable({'needs_boiler': True, 'hw_source': 'district',
                                      'boiler_type': 'condensing'}, 'hot_water')
        self.assertEqual(['boiler_type'], stray)

    def test_the_identity_drops_boiler_type_off_a_boiler_source(self):
        from btap.modeling.hvac import plants

        self.assertEqual('hw-district', plants.plant_of(
            {'needs_boiler': True, 'hw_source': 'district', 'boiler_type': None})['hot_water'])
        self.assertEqual('hw-gas-boiler-condensing', plants.plant_of(
            {'needs_boiler': True, 'boiler_type': 'condensing',
             'hot_water_profile': PROFILE})['hot_water'])


@needs_sdk
class TestTheFingerprintSeesTheDifference(unittest.TestCase):

    def test_a_condensing_plant_is_not_a_conventional_one(self):
        condensing, conventional = load_fixture(), load_fixture()
        _build(condensing, CONDENSING)
        _build(conventional, CONVENTIONAL)
        self.assertTrue(all('efficiency=f(PLR,return)' in s for s in _signatures(condensing)))
        self.assertFalse(any('efficiency=f(PLR,return)' in s for s in _signatures(conventional)))

    def test_a_part_load_only_curve_on_the_return_stays_conventional(self):
        # The NECB reference evaluates on EnteringBoiler too, with a PLR-only
        # curve: that is not a condensing boiler.
        import openstudio

        model = load_fixture()
        _build(model, CONVENTIONAL)
        for boiler in model.getBoilerHotWaters():
            curve = openstudio.model.CurveQuadratic(model)
            boiler.setNormalizedBoilerEfficiencyCurve(curve)
            boiler.setEfficiencyCurveTemperatureEvaluationVariable('EnteringBoiler')
        self.assertFalse(any('efficiency=f(PLR,return)' in s for s in _signatures(model)))


if __name__ == '__main__':
    unittest.main()
