"""#434: suspicious design days are DISCLOSED as warnings — never refused,
never repaired — at the call site that attaches them (`attach_weather`).

Each defect is seeded into the shipped fixture and DDY, so the clean controls
and the broken cases differ only in the defect.
"""

from __future__ import annotations

import pathlib
import re
import shutil
import tempfile
import unittest

from btap.simulation import runner
from tests.support import DDY, EPW, load_fixture, needs_sdk

ANNUAL_CLG = "Toronto Intl AP Ann Clg .4% Condns DB=>MWB"
TAU = re.compile(r"[-\d.]+(,|;)(\s*!- ASHRAE Clear Sky Optical Depth for "
                 r"(?:Beam|Diffuse) Irradiance)")


def _zero_solar_ddy(test):
    """The shipped DDY with the annual cooling day's taub and taud set to 0."""
    blocks = pathlib.Path(DDY).read_text(encoding="latin-1").split(
        "SizingPeriod:DesignDay,")
    for i, block in enumerate(blocks):
        if f"{ANNUAL_CLG}," in block:
            blocks[i], n = TAU.subn(r"0\1\2", block)
            assert n == 2, "precondition: both tau fields must be rewritten"
    directory = pathlib.Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, directory, ignore_errors=True)
    path = directory / "zero-solar.ddy"
    path.write_text("SizingPeriod:DesignDay,".join(blocks), encoding="latin-1")
    return path


def _attach(model, ddy=DDY):
    from btap.audit import AuditLog

    audit = AuditLog()
    runner.attach_weather(model, epw=str(EPW), ddy=str(ddy), audit=audit)
    return [e for e in audit.warnings if e["step"] == "climate"]


def _ruleset(model, name, default, weekday, *, summer=None):
    """A year-round ruleset: `default` on the default day, `weekday` on a
    Monday-to-Friday rule, and optionally an explicit summer design day."""
    import openstudio

    sched = openstudio.model.ScheduleRuleset(model)
    sched.setName(name)
    sched.defaultDaySchedule().addValue(openstudio.Time(0, 24, 0, 0), default)
    rule = openstudio.model.ScheduleRule(sched)
    for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"):
        getattr(rule, f"setApply{day}")(True)
    rule.daySchedule().addValue(openstudio.Time(0, 24, 0, 0), weekday)
    if summer is not None:
        day = openstudio.model.ScheduleDay(model)
        day.addValue(openstudio.Time(0, 24, 0, 0), summer)
        sched.setSummerDesignDaySchedule(day)
    return sched


def _lights(model, schedule):
    import openstudio

    space = sorted(model.getSpaces(), key=lambda s: s.nameString())[0]
    definition = openstudio.model.LightsDefinition(model)
    definition.setWattsperSpaceFloorArea(10.0)
    lights = openstudio.model.Lights(definition)
    lights.setName("Probe Lights")
    lights.setSpace(space)
    lights.setSchedule(schedule)
    return lights


@needs_sdk
class TestCleanInputsStaySilent(unittest.TestCase):
    """A new warning on a normal model would move every frozen baseline."""

    def test_the_shipped_DDY_on_the_standard_fixture_warns_nothing(self):
        self.assertEqual([], _attach(load_fixture()))

    def test_a_weekday_DEFAULT_with_lighter_weekend_rules_is_not_flagged(self):
        """The NECB schedule shape: defaulted summer day, default = weekday."""
        model = load_fixture()
        _lights(model, _ruleset(model, "Weekday Default", 0.9, 0.3))
        self.assertEqual([], _attach(model))

    def test_a_ruleset_with_no_rules_is_not_flagged(self):
        import openstudio

        model = load_fixture()
        sched = openstudio.model.ScheduleRuleset(model, 0.0)
        sched.setName("Always Off")
        _lights(model, sched)
        self.assertEqual([], _attach(model))


@needs_sdk
class TestSuspiciousDesignDaysWarn(unittest.TestCase):

    def test_a_ZERO_TAU_cooling_day_warns_and_is_kept(self):
        model = load_fixture()
        warnings = _attach(model, _zero_solar_ddy(self))
        # The attached clone may carry an SDK uniqueness suffix (" 1").
        self.assertEqual(1, len(warnings))
        self.assertTrue(warnings[0]["target"].startswith(ANNUAL_CLG))
        self.assertIn("ZERO SOLAR", warnings[0]["action"])
        self.assertEqual(0.0, warnings[0]["inputs"]["tau_beam"])
        self.assertEqual(0.0, warnings[0]["inputs"]["tau_diffuse"])
        # disclosure, not repair: the day is attached exactly as supplied
        day = next(d for d in model.getDesignDays()
                   if d.nameString() == warnings[0]["target"])
        self.assertEqual(0.0, day.ashraeClearSkyOpticalDepthForBeamIrradiance())

    def test_a_DEFAULTED_summer_profile_with_an_off_default_day_warns(self):
        model = load_fixture()
        _lights(model, _ruleset(model, "Weekend Default", 0.05, 0.9))
        warnings = _attach(model)
        self.assertEqual(["Weekend Default"], [w["target"] for w in warnings])
        self.assertIn("NO SUMMER DESIGN-DAY PROFILE", warnings[0]["action"])
        self.assertEqual(["Probe Lights"], warnings[0]["inputs"]["used_by"])
        self.assertTrue(warnings[0]["inputs"]["summer_design_day_defaulted"])

    def test_an_EMPTY_explicit_summer_profile_warns(self):
        model = load_fixture()
        _lights(model, _ruleset(model, "Empty Summer", 0.9, 0.9, summer=0.0))
        warnings = _attach(model)
        self.assertEqual(["Empty Summer"], [w["target"] for w in warnings])
        self.assertIn("ALL ZERO", warnings[0]["action"])

    def test_a_DEFAULTED_cooling_setpoint_at_SETUP_warns(self):
        import openstudio

        model = load_fixture()
        zone = sorted(model.getThermalZones(), key=lambda z: z.nameString())[0]
        tstat = openstudio.model.ThermostatSetpointDualSetpoint(model)
        tstat.setCoolingSetpointTemperatureSchedule(
            _ruleset(model, "Cooling Setup Default", 35.0, 24.0))
        zone.setThermostatSetpointDualSetpoint(tstat)
        warnings = _attach(model)
        self.assertEqual(["Cooling Setup Default"],
                         [w["target"] for w in warnings])
        self.assertIn("SETUP", warnings[0]["action"])


if __name__ == "__main__":
    unittest.main()
