"""Water-to-air heat pump coils carry legacy's rated COPs and curve set (#422).

The SDK constructors' curves are not normalised at rated conditions, so with
them and the SDK's COP 3.0 the effective rated COP was about 1.6. Legacy's
coil factories set COP 3.4 cooling / 4.2 heating and a normalised curve set.

SDK only; nothing here runs EnergyPlus.
"""

import unittest

import btap.modeling as modeling
from tests.support import load_fixture, needs_sdk


def _zones(model):
    from btap._compat import sorted_by_name
    return sorted_by_name(model.getThermalZones())


@needs_sdk
class TestWaterToAirHeatPumpCoils(unittest.TestCase):

    def build(self, system):
        model = load_fixture()
        modeling.build_system(model, system, _zones(model))
        return model

    def test_every_coil_carries_legacy_cop_and_curves(self):
        for system in ('wshp-gasboiler', 'doas-wshp-elec-groundloop'):
            with self.subTest(system=system):
                model = self.build(system)
                cooling = model.getCoilCoolingWaterToAirHeatPumpEquationFits()
                heating = model.getCoilHeatingWaterToAirHeatPumpEquationFits()
                self.assertEqual(len(cooling), len(_zones(model)))
                self.assertEqual(len(heating), len(_zones(model)))
                for coil in cooling:
                    self.assertEqual(coil.ratedCoolingCoefficientofPerformance(), 3.4)
                    self.assertEqual(coil.totalCoolingCapacityCurve().nameString(),
                                     'WSHP-COOL-TOTCAP')
                    self.assertEqual(coil.sensibleCoolingCapacityCurve().nameString(),
                                     'WSHP-COOL-SENSCAP')
                    self.assertEqual(coil.coolingPowerConsumptionCurve().nameString(),
                                     'WSHP-COOL-POWER')
                    self.assertEqual(coil.partLoadFractionCorrelationCurve().nameString(),
                                     'WSHP-PLF-FPLR')
                for coil in heating:
                    self.assertEqual(coil.ratedHeatingCoefficientofPerformance(), 4.2)
                    self.assertEqual(coil.heatingCapacityCurve().nameString(),
                                     'WSHP-HEAT-CAP')
                    self.assertEqual(coil.heatingPowerConsumptionCurve().nameString(),
                                     'WSHP-HEAT-POWER')
                    self.assertEqual(coil.partLoadFractionCorrelationCurve().nameString(),
                                     'WSHP-PLF-FPLR')

    def test_legacy_coefficients_and_no_orphaned_sdk_curves(self):
        model = self.build('wshp-gasboiler')
        coil = model.getCoilCoolingWaterToAirHeatPumpEquationFits()[0]
        total = coil.totalCoolingCapacityCurve().to_CurveQuadLinear().get()
        self.assertAlmostEqual(total.coefficient1Constant(), -4.30266987344639)
        self.assertAlmostEqual(total.coefficient5z(), 0.102660179888915)
        sensible = coil.sensibleCoolingCapacityCurve().to_CurveQuintLinear().get()
        self.assertAlmostEqual(sensible.coefficient2v(), 22.6300677244073)
        heating = model.getCoilHeatingWaterToAirHeatPumpEquationFits()[0]
        power = heating.heatingPowerConsumptionCurve().to_CurveQuadLinear().get()
        self.assertAlmostEqual(power.coefficient1Constant(), -3.79175529243238)
        orphans = [c.nameString() for c in model.getCurves() if c.directUseCount() == 0]
        self.assertEqual(orphans, [])


if __name__ == '__main__':
    unittest.main()
