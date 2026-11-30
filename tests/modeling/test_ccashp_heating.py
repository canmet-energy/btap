"""#257: the catalogue's cold-climate heat pump is cold-climate by the numbers.

The `ccashp` rows' heating coil used to carry one default-constructed SDK
speed (COP 2.44 and 52.5% capacity at 5 F), so they met neither ENERGY STAR
Cold Climate nor NEEP ccASHP v4.0. The coil is now three speeds built from the
median of the EPA ENERGY STAR Certified Heat Pumps population plus RESNET
HERS Addendum 82's variable-speed ratios; the provenance is
`btap/modeling/hvac/data/provenance/ccashp_heating.json`.

These tests read the BUILT coil, the way EnergyPlus and the fingerprint
read it, not the JSON.
"""

from __future__ import annotations

import importlib.util
import unittest

from tests.support import REPO_ROOT, needs_sdk

SCRIPT = REPO_ROOT / 'scripts' / 'derive_ccashp_heating.py'
_SPEC = importlib.util.spec_from_file_location('derive_ccashp_heating', SCRIPT)
derive = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(derive)

CCASHP_ROWS = ('doas-ptac-ccashp-elecsupp-elecbb', 'doas-vrf-ccashp-elecsupp')
ASHP_SIBLINGS = ('doas-ptac-ashp-elecsupp-elecbb', 'doas-vrf-ashp-elecsupp')
ENERGY_STAR = ':cold_climate[ENERGY STAR]'
INDOOR_C = 21.1


def _f_to_c(f):
    return (f - 32.0) * 5.0 / 9.0


class TestTheDerivation(unittest.TestCase):

    def test_the_committed_table_and_curves_are_the_derivation_of_the_provenance(self):
        self.assertEqual([], derive.check())

    def test_a_changed_anchor_is_seen(self):
        """The check has teeth: one moved median makes it refuse."""
        provenance, table, _ = derive._load()
        provenance['anchors']['q5_over_q47'] = 0.69
        moved_table, moved_curves, _ = derive.derive(provenance)
        self.assertEqual(table, moved_table, 'the speed RATIOS at 47 F do not read Q5')
        self.assertNotEqual(derive.derive(derive._load()[0])[1], moved_curves)


def _build(row):
    from btap.modeling import build_system
    from tests.necb.hvac_helpers import load_fixture, sorted_zones
    model = load_fixture()
    build_system(model, row, sorted_zones(model))
    return model


@needs_sdk
class TestTheBuiltCoil(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.models = {row: _build(row) for row in CCASHP_ROWS + ASHP_SIBLINGS}

    def _coil(self, row):
        coils = self.models[row].getCoilHeatingDXVariableSpeeds()
        self.assertEqual(1, len(coils))
        return coils[0]

    def test_three_speeds_with_the_top_one_nominal(self):
        for row in CCASHP_ROWS:
            with self.subTest(row=row):
                coil = self._coil(row)
                speeds = list(coil.speeds())
                self.assertEqual(3, len(speeds))
                self.assertEqual(3, coil.nominalSpeedLevel())
                self.assertAlmostEqual(-25.0, coil.minimumOutdoorDryBulbTemperatureforCompressorOperation())
                capacities = [s.referenceUnitGrossRatedHeatingCapacity() for s in speeds]
                self.assertEqual(sorted(capacities), capacities, 'speeds rise in capacity')
                ratios = [c / capacities[-1] for c in capacities]
                for got, want in zip(ratios, (0.299559, 0.64978, 1.0), strict=True):
                    self.assertAlmostEqual(want, got, places=5)
                flows = [s.referenceUnitRatedAirFlowRate() for s in speeds]
                for got, want in zip(flows, capacities, strict=True):
                    # one flow per watt: EnergyPlus refuses a rated flow above
                    # the next speed's, and equal flows tripped it on rounding
                    self.assertAlmostEqual(flows[-1] / capacities[-1], got / want, places=12)

    def test_the_top_speed_at_47_17_and_5_F(self):
        """Pinned in the units EnergyPlus computes: capacity relative to 47 F,
        and COP = rated COP / EIR-f(T). 5 F is EXACTLY the EPA medians
        (76.44%, COP 1.98); 17 F carries the fit's disclosed residual."""
        for row in CCASHP_ROWS:
            with self.subTest(row=row):
                top = list(self._coil(row).speeds())[-1]
                cap = top.heatingCapacityFunctionofTemperatureCurve()
                eir = top.energyInputRatioFunctionofTemperatureCurve()
                cop = top.referenceUnitGrossRatedHeatingCOP()
                self.assertAlmostEqual(3.452, cop, places=3)
                want = {47.0: (1.0, 3.452), 17.0: (0.8721, 2.3571), 5.0: (0.7644, 1.98)}
                for f, (cap_want, cop_want) in want.items():
                    t = _f_to_c(f)
                    self.assertAlmostEqual(cap_want, cap.evaluate(INDOOR_C, t), places=4, msg=f'{f} F')
                    self.assertAlmostEqual(cop_want, cop / eir.evaluate(INDOOR_C, t), places=3,
                                           msg=f'{f} F')
                # the entering-air temperature does not move it (a DOAS coil
                # sees outdoor air), and it holds beyond the data
                self.assertEqual(cap.evaluate(INDOOR_C, -15.0), cap.evaluate(-15.0, -15.0))
                self.assertEqual(cap.evaluate(INDOOR_C, -25.0), cap.evaluate(INDOOR_C, -40.0))

    def test_no_default_temperature_curve_is_left_orphaned(self):
        for row in CCASHP_ROWS:
            with self.subTest(row=row):
                orphans = sorted(c.nameString() for c in self.models[row].getCurves()
                                 if c.directUseCount() == 0)
                self.assertEqual([], orphans)

    def test_the_fingerprint_reads_energy_star_cold_climate_and_neep(self):
        from btap.stock import fingerprint
        for row in CCASHP_ROWS + ASHP_SIBLINGS:
            with self.subTest(row=row):
                zone = fingerprint.model_components(self.models[row])[0][1]
                identity = {t for c in zone for t in c.identity}
                controls = {t for c in zone for t in c.controls}
                cold = any(t.endswith(ENERGY_STAR) for t in identity)
                if row in CCASHP_ROWS:
                    self.assertTrue(cold, sorted(identity))
                    self.assertTrue(any('NEEP ccASHP v4.0 met' in t for t in controls))
                    self.assertTrue(any('at 5F: COP 1.98, capacity 76%, 3 speed(s)' in t
                                        for t in controls), sorted(controls))
                else:
                    self.assertFalse(cold, 'the single-speed ASHP sibling is not cold-climate')

    def test_the_ccashp_row_is_now_told_apart_from_its_ashp_sibling(self):
        """#258 kept `ashp` and `ccashp` one class because neither met a
        cold-climate definition; the identity now separates them."""
        from btap.stock import fingerprint
        for cold_row, plain_row in zip(CCASHP_ROWS, ASHP_SIBLINGS, strict=True):
            with self.subTest(row=cold_row):
                cold = fingerprint.model_components(self.models[cold_row])[0][1]
                plain = fingerprint.model_components(self.models[plain_row])[0][1]
                self.assertNotEqual(fingerprint.signature(cold), fingerprint.signature(plain))


if __name__ == '__main__':
    unittest.main()
