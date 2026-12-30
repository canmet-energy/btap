"""The unmet-hours reporting tolerance (D-135, #391).

BTAP counts an hour as unmet at 1.0 C from setpoint, not EnergyPlus's 0.2 C.
Models BTAP creates carry it, every BTAP simulation fills it where the model
leaves the default, a value the model writes is kept, and a compliance run
gives the proposed and the reference the same one.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from btap import _reporting_tolerance as tolerance
from tests.support import needs_sdk


def _tolerances(model):
    return tolerance.effective(model)


@needs_sdk
class TestApply(unittest.TestCase):
    def test_defaulted_fields_take_the_btap_default(self):
        import openstudio

        model = openstudio.model.Model()
        self.assertEqual({"heating": 0.2, "cooling": 0.2}, _tolerances(model))
        self.assertEqual({"heating": 1.0, "cooling": 1.0}, tolerance.apply(model))
        self.assertEqual({"heating": True, "cooling": True}, tolerance.authored(model))

    def test_a_value_the_model_writes_is_kept_even_at_the_energyplus_default(self):
        import openstudio

        model = openstudio.model.Model()
        model.getOutputControlReportingTolerances() \
            .setToleranceforTimeHeatingSetpointNotMet(0.2)
        self.assertEqual({"heating": 0.2, "cooling": 1.0}, tolerance.apply(model))

    def test_an_explicit_value_overrides_both_fields(self):
        import openstudio

        model = openstudio.model.Model()
        model.getOutputControlReportingTolerances() \
            .setToleranceforTimeHeatingSetpointNotMet(0.2)
        self.assertEqual({"heating": 0.5, "cooling": 0.5},
                         tolerance.apply(model, 0.5))

    def test_a_value_outside_the_idd_range_is_refused_and_nothing_is_written(self):
        import openstudio

        model = openstudio.model.Model()
        for bad in (-0.1, 10.5, "warm", float("nan")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                tolerance.apply(model, bad)
        self.assertEqual({"heating": False, "cooling": False},
                         tolerance.authored(model))


@needs_sdk
class TestModelsBtapCreates(unittest.TestCase):
    def test_every_creator_writes_one_degree(self):
        import openstudio

        import btap.modeling as modeling
        from btap.modeling.geometry import footprint

        square = footprint.clockwise([openstudio.Point3d(x, y, 0) for x, y in
                                      [(0, 0), (0, 20), (20, 20), (20, 0)]])
        built = {
            "create": modeling.create(shape="rectangle", length=20.0, width=10.0,
                                      storeys=1),
            "create_from_footprint": modeling.create_from_footprint(
                points=square, storeys=1, zoning="single"),
            "bar": modeling.bar(space_type_ratios={("Space Function", "Office enclosed > 25 m2"): 1.0}, length=20.0,
                                width=10.0, num_stories_above_grade=1),
        }
        for name, model in built.items():
            with self.subTest(creator=name):
                self.assertEqual({"heating": 1.0, "cooling": 1.0}, _tolerances(model))
                self.assertEqual({"heating": True, "cooling": True},
                                 tolerance.authored(model))

    def test_a_model_passed_in_keeps_its_own_tolerance(self):
        import openstudio

        import btap.modeling as modeling

        model = openstudio.model.Model()
        model.getOutputControlReportingTolerances() \
            .setToleranceforTimeCoolingSetpointNotMet(0.4)
        modeling.create(shape="rectangle", length=20.0, width=10.0, storeys=1,
                        model=model)
        self.assertEqual({"heating": 0.2, "cooling": 0.4}, _tolerances(model))


class _Stop(Exception):
    pass


class _ReadsInOsm:
    """A backend that records the tolerance EnergyPlus would have been given."""

    def execute(self, run_dir):
        import openstudio

        written = openstudio.model.Model.load(
            openstudio.toPath(str(Path(run_dir) / "in.osm"))).get()
        self.seen = _tolerances(written)
        raise _Stop


@needs_sdk
class TestEverySimulationFillsTheDefault(unittest.TestCase):
    def run_with(self, model):
        from btap.simulation import runner

        backend = _ReadsInOsm()
        with tempfile.TemporaryDirectory(prefix="tolerance-") as run_dir, \
                self.assertRaises(_Stop):
            runner.run_energyplus(model, run_dir, sizing_only=True, backend=backend)
        return backend.seen

    def test_the_model_energyplus_runs_carries_one_degree(self):
        import openstudio

        self.assertEqual({"heating": 1.0, "cooling": 1.0},
                         self.run_with(openstudio.model.Model()))

    def test_an_authored_tolerance_reaches_energyplus_unchanged(self):
        import openstudio

        model = openstudio.model.Model()
        model.getOutputControlReportingTolerances() \
            .setToleranceforTimeHeatingSetpointNotMet(0.2)
        self.assertEqual({"heating": 0.2, "cooling": 1.0}, self.run_with(model))


@needs_sdk
class TestComplianceUsesOneToleranceForBoth(unittest.TestCase):
    def run_none(self, model, **kwargs):
        from btap.codes import compliance
        from tests.necb.support import zone_types_for

        with tempfile.TemporaryDirectory(prefix="tolerance-compliance-") as run_dir:
            return compliance.performance_compliance(
                model, code="necb2020", simulate="none", hdd=3890,
                building={"storeys": 1, "zone_types": zone_types_for(model),
                          "winter_design_temp_c": -20},
                run_dir=run_dir, **kwargs)

    def decision(self, result):
        entries = [entry for entry in result.audit.entries
                   if entry.get("ruling") == "D-135"]
        self.assertEqual(1, len(entries))
        return entries[0]

    def test_default_explicit_and_authored(self):
        from tests.necb.support import proposed_with_hvac

        authored = proposed_with_hvac()
        authored.getOutputControlReportingTolerances() \
            .setToleranceforTimeHeatingSetpointNotMet(0.3)
        authored.getOutputControlReportingTolerances() \
            .setToleranceforTimeCoolingSetpointNotMet(0.3)
        for label, model, kwargs, expected, source in (
                ("default", proposed_with_hvac(), {}, 1.0, "BTAP default"),
                ("explicit", proposed_with_hvac(), {"unmet_tolerance": 0.5}, 0.5,
                 "explicit (unmet_tolerance)"),
                ("authored", authored, {}, 0.3, "the input model")):
            with self.subTest(label):
                result = self.run_none(model, **kwargs)
                both = {"heating": expected, "cooling": expected}
                self.assertEqual(both, _tolerances(result.proposed_model))
                self.assertEqual(both, _tolerances(result.reference_model))
                entry = self.decision(result)
                self.assertEqual(source, entry["inputs"]["source"])
                self.assertIn("8.4.3.7", entry["article"])

    def test_an_invalid_tolerance_is_refused_before_any_work(self):
        from btap.codes import compliance

        with tempfile.TemporaryDirectory() as parent:
            run_dir = Path(parent) / "never"
            with self.assertRaises(ValueError):
                compliance.performance_compliance(
                    None, simulate="none", run_dir=run_dir, unmet_tolerance=11)
            self.assertFalse(run_dir.exists())

    def test_the_eui_path_applies_it_too(self):
        from btap.codes import performance_compliance
        from tests.necb.support import proposed_with_hvac

        with tempfile.TemporaryDirectory(prefix="tolerance-eui-") as run_dir:
            result = performance_compliance(
                proposed_with_hvac(), code="necb2025", path="eui",
                simulate="none", hdd=3890, archetypes_map={"Office": "all"},
                run_dir=run_dir, unmet_tolerance=0.7)
        self.assertEqual({"heating": 0.7, "cooling": 0.7},
                         _tolerances(result.proposed_model))
        self.decision(result)


class TestCli(unittest.TestCase):
    def test_the_flag_is_forwarded_and_validated(self):
        import io

        from btap.codes import cli
        from tests.necb.support import FIXTURE_OSM

        out, err = io.StringIO(), io.StringIO()
        base = [str(FIXTURE_OSM), "--simulate", "none", "--hdd", "3890"]
        options, early = cli.parse(base, out, err)
        self.assertIsNone(early)
        self.assertNotIn("unmet_tolerance", cli.compliance_kwargs(options)[1])
        options, early = cli.parse([*base, "--unmet-tolerance", "0.5"], out, err)
        self.assertIsNone(early)
        self.assertEqual(0.5, cli.compliance_kwargs(options)[1]["unmet_tolerance"])
        self.assertEqual(2, cli.run([*base, "--unmet-tolerance", "11"],
                                    out=out, err=err))
        self.assertIn("between 0 and 10", err.getvalue())

    def test_the_summary_line_names_the_tolerance(self):
        from btap.codes import cli

        section = {"unmet_occupied_hours": {"heating": 1.0, "cooling": 2.0},
                   "unmet_tolerance_c": {"heating": 1.0, "cooling": 1.0}}
        self.assertTrue(cli.unmet_line(section, section).endswith("(tolerance 1.0 C)"))


if __name__ == "__main__":
    unittest.main()
