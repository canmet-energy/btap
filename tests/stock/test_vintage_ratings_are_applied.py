"""The ratings a vintage set needs reach the rebuilt model (#183).

The performance map (`docs/PERFORMANCE_SETTER_MAP.md`) found ratings no recipe
could carry: furnace burner efficiency, DX heating COP, the staged DX coils'
COPs, and every heat pump's COP, plus the infiltration coefficients. Each test
writes a recipe from a source with KNOWN values, applies it to a DIFFERENT
target through `build_from_recipe` and reads the TARGET back, because a check
on the recipe alone would pass against a reader that drops the value.
"""

from __future__ import annotations

import unittest

from btap.audit import AuditLog
from btap.stock import build_from_recipe, write_recipe
from tests.support import needs_sdk

#: (section, field, class, value accessor, setter, source value)
SINGLE = (
    ('heating', 'gas_coil_burner_eff', 'CoilHeatingGas',
     'gasBurnerEfficiency', 'setGasBurnerEfficiency', 0.72),
    ('heating', 'dx_heating_single_speed_cop', 'CoilHeatingDXSingleSpeed',
     'ratedCOP', 'setRatedCOP', 2.4),
    ('heat_pumps', 'wshp_cooling_cop', 'CoilCoolingWaterToAirHeatPumpEquationFit',
     'ratedCoolingCoefficientofPerformance',
     'setRatedCoolingCoefficientofPerformance', 3.1),
    ('heat_pumps', 'wshp_heating_cop', 'CoilHeatingWaterToAirHeatPumpEquationFit',
     'ratedHeatingCoefficientofPerformance',
     'setRatedHeatingCoefficientofPerformance', 3.6),
    ('heat_pumps', 'plant_hp_cooling_cop', 'HeatPumpPlantLoopEIRCooling',
     'referenceCoefficientofPerformance',
     'setReferenceCoefficientofPerformance', 2.7),
    ('heat_pumps', 'plant_hp_heating_cop', 'HeatPumpPlantLoopEIRHeating',
     'referenceCoefficientofPerformance',
     'setReferenceCoefficientofPerformance', 2.9),
    ('heat_pumps', 'wwhp_cooling_cop', 'HeatPumpWaterToWaterEquationFitCooling',
     'referenceCoefficientofPerformance',
     'setReferenceCoefficientofPerformance', 4.1),
    ('heat_pumps', 'wwhp_heating_cop', 'HeatPumpWaterToWaterEquationFitHeating',
     'referenceCoefficientofPerformance',
     'setReferenceCoefficientofPerformance', 3.3),
    ('heat_pumps', 'vrf_cooling_cop', 'AirConditionerVariableRefrigerantFlow',
     'grossRatedCoolingCOP', 'setGrossRatedCoolingCOP', 3.2),
    ('heat_pumps', 'vrf_heating_cop', 'AirConditionerVariableRefrigerantFlow',
     'ratedHeatingCOP', 'setRatedHeatingCOP', 3.4),
)


def _multi_speed(model, stages):
    import openstudio

    coil = openstudio.model.CoilCoolingDXMultiSpeed(model)
    for cop, capacity in stages:
        stage = openstudio.model.CoilCoolingDXMultiSpeedStageData(model)
        stage.setGrossRatedCoolingCOP(cop)
        stage.setGrossRatedTotalCoolingCapacity(capacity)
        coil.addStage(stage)
    return coil


def _gas_multi_stage(model, stages):
    import openstudio

    coil = openstudio.model.CoilHeatingGasMultiStage(model)
    for efficiency, capacity in stages:
        stage = openstudio.model.CoilHeatingGasMultiStageStageData(model)
        stage.setGasBurnerEfficiency(efficiency)
        stage.setNominalCapacity(capacity)
        coil.addStage(stage)
    return coil


@needs_sdk
class TestSingleValueRatings(unittest.TestCase):
    def test_every_rating_reaches_a_target_built_with_other_values(self):
        import openstudio

        def populate(model, scale):
            objects = {}
            for *_keys, cls, _value, setter, value in SINGLE:
                if cls not in objects:
                    objects[cls] = getattr(openstudio.model, cls)(model)
                self.assertTrue(getattr(objects[cls], setter)(value * scale))

        source, target = openstudio.model.Model(), openstudio.model.Model()
        populate(source, 1.0)
        populate(target, 1.2)
        recipe = write_recipe(source)
        build_from_recipe(recipe, target, audit=AuditLog())

        for section, field, cls, value, _setter, expected in SINGLE:
            with self.subTest(field=field):
                self.assertEqual(expected, recipe['equipment'][section][field]['value'])
                (obj,) = getattr(target, f'get{cls}s')()
                self.assertAlmostEqual(expected, getattr(obj, value)(), places=6)


@needs_sdk
class TestStagedCoils(unittest.TestCase):
    def test_a_target_keeps_its_stage_profile_and_takes_the_recipe_mean(self):
        import openstudio

        source, target = openstudio.model.Model(), openstudio.model.Model()
        _multi_speed(source, [(3.0, 10000.0), (3.5, 20000.0)])
        coil = _multi_speed(target, [(2.0, 10000.0), (4.0, 10000.0)])
        recipe = write_recipe(source)
        recorded = recipe['equipment']['cooling']['dx_multi_speed_cop']['value']
        self.assertAlmostEqual(30000.0 / (10000.0 / 3.0 + 20000.0 / 3.5), recorded,
                               places=5)

        build_from_recipe(recipe, target)

        low, high = (stage.grossRatedCoolingCOP() for stage in coil.stages())
        self.assertAlmostEqual(2.0, high / low, places=9, msg='stage profile kept')
        self.assertAlmostEqual(recorded, 20000.0 / (10000.0 / low + 10000.0 / high),
                               places=5)

    def test_a_stage_that_refuses_its_scaled_value_leaves_the_coil_untouched(self):
        import openstudio

        source, target = openstudio.model.Model(), openstudio.model.Model()
        _gas_multi_stage(source, [(0.98, 10000.0)])
        coil = _gas_multi_stage(target, [(0.80, 10000.0), (0.95, 10000.0)])
        recipe = write_recipe(source)

        account = build_from_recipe(recipe, target)

        self.assertEqual([0.80, 0.95],
                         [stage.gasBurnerEfficiency() for stage in coil.stages()],
                         'a burner efficiency cannot exceed 1, so nothing moves')
        self.assertTrue(coil.stages()[1].setGasBurnerEfficiency(1.07),
                        'the SDK accepts it, so the reader must not rely on a refusal')
        self.assertTrue(any('multi-stage gas coil burner efficiency' in line
                            and 'left as it was' in line
                            for line in account['skipped']))


@needs_sdk
class TestInfiltrationCoefficients(unittest.TestCase):
    def _space_type(self, model, coefficients):
        import openstudio

        space_type = openstudio.model.SpaceType(model)
        space_type.setName('Office')
        space = openstudio.model.Space(model)
        space.setSpaceType(space_type)
        infiltration = openstudio.model.SpaceInfiltrationDesignFlowRate(model)
        infiltration.setSpaceType(space_type)
        infiltration.setFlowperExteriorSurfaceArea(0.001116)
        for setter, value in zip(
                ('setConstantTermCoefficient', 'setTemperatureTermCoefficient',
                 'setVelocityTermCoefficient', 'setVelocitySquaredTermCoefficient'),
                coefficients):
            getattr(infiltration, setter)(value)
        return space_type

    def test_the_wind_driven_form_survives_the_round_trip(self):
        import openstudio

        source, target = openstudio.model.Model(), openstudio.model.Model()
        self._space_type(source, (0.0, 0.0, 0.224, 0.0))
        space_type = self._space_type(target, (1.0, 0.0, 0.0, 0.0))
        recipe = write_recipe(source)

        build_from_recipe(recipe, target)

        (infiltration,) = space_type.spaceInfiltrationDesignFlowRates()
        self.assertAlmostEqual(0.001116, infiltration.flowperExteriorSurfaceArea().get())
        self.assertEqual(
            (0.0, 0.0, 0.224, 0.0),
            (infiltration.constantTermCoefficient(),
             infiltration.temperatureTermCoefficient(),
             infiltration.velocityTermCoefficient(),
             infiltration.velocitySquaredTermCoefficient()))


if __name__ == '__main__':
    unittest.main()
