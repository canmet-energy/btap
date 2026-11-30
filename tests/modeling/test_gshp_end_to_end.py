"""A ground-source plant, built, sized and simulated for a year (D-117, #290).

The five-zone fixture with four-pipe fan coils on `hw-gshp-elec-backup` +
`chw-gshp`, Toronto CWEC 2020: a design-day sizing run, `size_borefield`
(GHEDesigner, in-process), then ONE annual simulation.

Measured 2026-11-30 (this test's first run): 0 Severe, no Fatal; GHEDesigner
sized 10 boreholes x 130.9 m at 10 m spacing (57 g-function points) for
80.8 kW heating / 46.1 kW cooling; entering-fluid temperature -1.3 to
14.6 C; occupied unmet heating 103.25 h and cooling 13.75 h. The bounds
below are those numbers with a margin, so a change that moves them is seen.

SKIPS, by name: without GHEDesigner (`pip install 'canmet-btap[gshp]'`; the
CI image installs it, the bare `python` job does not), and without an
EnergyPlus engine (`needs_engine`).
"""

from __future__ import annotations

import importlib.util
import re
import tempfile
import unittest
import warnings
from pathlib import Path

from tests.support import DDY, EPW, load_fixture, needs_engine

HAVE_GHEDESIGNER = importlib.util.find_spec('ghedesigner') is not None
SKIP_REASON = ("needs GHEDesigner, the optional ground-source extra "
               "(pip install 'canmet-btap[gshp]')")


@unittest.skipUnless(HAVE_GHEDESIGNER, SKIP_REASON)
@needs_engine
class TestGroundSourcePlantEndToEnd(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        import openstudio

        from btap import modeling, simulation
        from btap._compat import sorted_by_name
        from btap.audit import AuditLog

        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        weather = {'epw': str(EPW), 'ddy': str(DDY)}
        model = load_fixture()
        cls.audit = AuditLog()
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            cls.build = modeling.build_system(
                model, 'mau-fc4-gas-gasboiler-scrollchiller',
                sorted_by_name(model.getThermalZones()),
                hw_plant='hw-gshp-elec-backup', chw_plant='chw-gshp',
                config={'hw_controls': {'loop_reset_c': [60, 55]}}, audit=cls.audit)
        cls.sizing = simulation.run(model, run_dir=str(root / 'size'), weather=weather,
                                    sizing_only=True)
        cls.records = modeling.size_borefield(model, EPW, audit=cls.audit)
        cls.ghx = model.getGroundHeatExchangerVerticals()[0]
        variable = openstudio.model.OutputVariable(
            'Ground Heat Exchanger Outlet Temperature', model)
        variable.setReportingFrequency('hourly')
        variable.setKeyValue(cls.ghx.nameString())
        cls.annual = simulation.run(model, run_dir=str(root / 'annual'), weather=weather)
        cls.err = (Path(cls.annual.run_dir) / 'eplusout.err').read_text(errors='replace')
        from btap.simulation import runner
        series = runner.hourly_series_by_key(model, 'Ground Heat Exchanger Outlet Temperature')
        cls.eft = [v for s in series.values() for v in s['values']]
        cls.model = model

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_sizing_run_is_clean(self):
        self.assertTrue(self.sizing.clean)

    def test_GHEDesigner_sized_ONE_field_for_both_heat_pumps(self):
        self.assertEqual(1, len(self.records))
        record = self.records[0]
        self.assertEqual('Ground Loop', record['ground_loop'])
        self.assertGreater(record['heating_capacity_w'], 0.0)
        self.assertGreater(record['cooling_capacity_w'], 0.0)
        self.assertTrue(5 <= record['borehole_count'] <= 20, record)
        self.assertTrue(60.0 <= record['borehole_length_m'] <= 150.0, record)
        self.assertFalse(record['expanded'])

    def test_the_designed_g_functions_are_IN_the_model(self):
        record = self.records[0]
        self.assertGreater(record['g_function_points'], 10)
        self.assertEqual(record['g_function_points'], len(self.ghx.gFunctions()))
        self.assertEqual(record['borehole_count'], self.ghx.numberofBoreHoles().get())
        self.assertAlmostEqual(0.075 / record['borehole_length_m'],
                               self.ghx.gFunctionReferenceRatio())

    def test_the_annual_run_has_no_fatal_and_no_severe(self):
        self.assertIn('EnergyPlus Completed Successfully', self.err)
        self.assertNotRegex(self.err, r'\*\*\s*Fatal\s*\*\*')
        self.assertEqual(0, len(re.findall(r'\*\* Severe  \*\*', self.err)))

    def test_unmet_hours_are_where_they_were_measured(self):
        unmet = self.annual.unmet_hours
        self.assertLess(unmet['heating'], 150.0, unmet)
        self.assertLess(unmet['cooling'], 50.0, unmet)

    def test_the_ground_loop_stays_inside_its_design_limits(self):
        self.assertEqual(8760, len(self.eft))
        self.assertGreaterEqual(min(self.eft), -8.0, 'below the design minimum source temperature')
        self.assertLessEqual(max(self.eft), 35.0, 'above the design maximum source temperature')

    def test_the_sizing_is_audited(self):
        decisions = [e for e in self.audit.entries
                     if e['level'] == 'decision' and e.get('ruling') == 'D-117']
        self.assertEqual(1, len(decisions))
        self.assertIn('sized borefield', decisions[0]['action'])


if __name__ == '__main__':
    unittest.main()
