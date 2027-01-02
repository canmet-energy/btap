"""The annual sweep's realism setup and its 8.4.1.2.(5) step (#422)."""

import importlib.util
import unittest

from tests import support
from tests.support import needs_sdk

SCRIPT_PATH = support.REPO_ROOT / "scripts" / "necb_annual_sweep.py"
SPEC = importlib.util.spec_from_file_location("necb_annual_sweep", SCRIPT_PATH)
sweep = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sweep)


class TestCapacityStep(unittest.TestCase):
    GLOBAL = {"heating": 1.25, "cooling": 1.15}

    def test_only_the_failing_zone_and_mode_is_raised(self):
        row = {"zone_unmet_h": {"THERMAL ZONE 5": {"heating": 150.0, "cooling": 3.0},
                                "THERMAL ZONE 1": {"heating": 0.0, "cooling": 0.0}}}
        self.assertEqual({"THERMAL ZONE 5": {"heating": 1.5625}},
                         sweep.next_factors(row, {}, self.GLOBAL))

    def test_a_raised_zone_compounds_from_its_own_factor(self):
        row = {"zone_unmet_h": {"THERMAL ZONE 5": {"heating": 0.0, "cooling": 120.0}}}
        raised = sweep.next_factors(
            row, {"THERMAL ZONE 5": {"cooling": 2.0}}, self.GLOBAL)
        self.assertEqual({"THERMAL ZONE 5": {"cooling": 2.5}}, raised)

    def test_at_the_limit_nothing_is_raised(self):
        row = {"zone_unmet_h": {"THERMAL ZONE 5": {"heating": sweep.LIMIT_H,
                                                   "cooling": 0.0}}}
        self.assertIsNone(sweep.next_factors(row, {}, self.GLOBAL))


class TestTheKnownCauses(unittest.TestCase):

    def test_only_a_zone_over_the_limit_counts(self):
        self.assertFalse(sweep.over_limit({"zone_unmet_h": {"Z1": {"heating": 100.0}}}))
        self.assertTrue(sweep.over_limit({"zone_unmet_h": {
            "Z1": {"heating": 0.0, "cooling": 100.25}}}))

    def test_each_configuration_names_its_cause_and_others_none(self):
        self.assertIn("D-131", sweep.known_cause({"changeover": "seasonal"}))
        self.assertIn("D-101", sweep.known_cause(
            {"changeover": "simultaneous", "shared_units": 1}))
        self.assertIsNone(sweep.known_cause(
            {"changeover": "simultaneous", "shared_units": 0}))

    def test_evaporative_cooling_is_a_cause_only_when_cooling_alone_is_over(self):
        cooling = {"Z1": {"heating": 0.0, "cooling": 224.0}}
        both = {"Z1": {"heating": 131.0, "cooling": 224.0}}
        self.assertIn("#449", sweep.known_cause(
            {"evaporative_cooling": 5, "zone_unmet_h": cooling}))
        self.assertIsNone(sweep.known_cause(
            {"evaporative_cooling": 5, "zone_unmet_h": both}))
        self.assertIsNone(sweep.known_cause(
            {"evaporative_cooling": 0, "zone_unmet_h": cooling}))


    def test_a_vrf_without_backup_is_a_cause_only_when_heating_alone_is_over(self):
        heating = {"Z1": {"heating": 950.0, "cooling": 40.0}}
        both = {"Z1": {"heating": 950.0, "cooling": 140.0}}
        self.assertIn("terminal_backup", sweep.known_cause(
            {"vrf_terminals_without_backup": 5, "zone_unmet_h": heating}))
        self.assertIsNone(sweep.known_cause(
            {"vrf_terminals_without_backup": 5, "zone_unmet_h": both}))
        self.assertIsNone(sweep.known_cause(
            {"vrf_terminals_without_backup": 0, "zone_unmet_h": heating}))


class TestTheLocations(unittest.TestCase):
    def test_every_location_ships_its_weather_and_toronto_keeps_its_verdict(self):
        for name, (_zone, stem) in sweep.LOCATIONS.items():
            for suffix in (".epw", ".ddy", ".stat"):
                self.assertTrue((sweep.WEATHER / f"{stem}{suffix}").is_file(), (name, suffix))
            self.assertTrue(sweep.verdict_path(name).is_file(), name)
        self.assertEqual("annual_sweep_status.json",
                         sweep.verdict_path(sweep.DEFAULT_LOCATION).name)
        self.assertTrue(sweep.verdict_path(sweep.DEFAULT_LOCATION, pairs=True).is_file())
        for name in ("toronto", "yellowknife"):
            self.assertTrue(sweep.verdict_path(name, options=True).is_file(), name)
        self.assertEqual(["4", "5", "6", "7A", "7B", "8"],
                         sorted(zone for zone, _stem in sweep.LOCATIONS.values()))


class TestTheCheck(unittest.TestCase):
    COMMITTED = {"systems": [
        {"id": "a", "status": "ok", "raw_status": "ok", "unmet_heat_occ_h": 10.0},
        {"id": "b", "status": "simulation_error", "raw_status": "ok"}]}

    def test_unmet_hours_move_without_failing(self):
        rows = [{"id": "a", "status": "ok", "raw_status": "ok", "unmet_heat_occ_h": 90.0},
                {"id": "b", "status": "simulation_error", "raw_status": "ok"}]
        self.assertEqual([], sweep.compare(self.COMMITTED, rows))

    def test_a_row_that_stops_running_cleanly_fails(self):
        rows = [{"id": "a", "status": "simulation_error", "raw_status": "ok"},
                {"id": "b", "status": "simulation_error", "raw_status": "ok"}]
        self.assertEqual(["a: status ok -> simulation_error"],
                         sweep.compare(self.COMMITTED, rows))

    def test_a_first_round_change_fails_even_when_the_final_matches(self):
        rows = [{"id": "a", "status": "ok", "raw_status": "ok"},
                {"id": "b", "status": "simulation_error",
                 "raw_status": "simulation_error"}]
        self.assertEqual(["b: raw_status ok -> simulation_error"],
                         sweep.compare(self.COMMITTED, rows))

    def test_added_and_missing_rows_fail(self):
        rows = [{"id": "a", "status": "ok", "raw_status": "ok"},
                {"id": "c", "status": "ok", "raw_status": "ok"}]
        self.assertEqual(["c: not in the committed verdict",
                          "b: in the committed verdict but not run"],
                         sweep.compare(self.COMMITTED, rows))


@needs_sdk
class TestRealisticSetup(unittest.TestCase):
    def test_zones_size_on_the_NECB_setback_not_the_fixture_thermostat(self):
        """The fixture's ASHRAE thermostat has a constant 21 C winter design
        day, so sizing never saw the morning recovery. The sweep must replace
        it with NECB-A, whose design day is the weekday setback profile."""
        from btap._compat import opt
        from btap.audit import AuditLog

        model, _, _, _, kiva = sweep.prepare(
            "bb-elecbb", AuditLog(), {"THERMAL ZONE 5": {"heating": 1.5}})
        for zone in model.getThermalZones():
            with self.subTest(zone=zone.nameString()):
                schedule = opt(opt(zone.thermostatSetpointDualSetpoint())
                               .heatingSetpointTemperatureSchedule())
                self.assertEqual("NECB-A-Thermostat Setpoint-Heating",
                                 schedule.nameString())
                design = opt(schedule.to_ScheduleRuleset()).winterDesignDaySchedule()
                self.assertLess(min(design.values()), max(design.values()))
        self.assertEqual(4, len(kiva), "every perimeter ground floor on Kiva")
        core = next(z for z in model.getThermalZones()
                    if z.nameString().upper() == "THERMAL ZONE 5")
        self.assertEqual(1.5, core.sizingZone().zoneHeatingSizingFactor().get())

    def test_a_PAIR_builds_its_substituted_plant_not_the_base_rows(self):
        from btap.audit import AuditLog
        from tests.necb import plant_pair_support as pps

        base = "psz-gas-hwbb-gasboiler"
        pair = next(p for p in pps.enumerate_pairs()
                    if p["id"] == f"{base}|hot_water=hw-awhp-elec-backup")
        plain = sweep.prepare(base, AuditLog())[0]
        paired = sweep.prepare(base, AuditLog(), None, pair)[0]
        self.assertEqual((2, 0), (len(plain.getBoilerHotWaters()),
                                  len(plain.getHeatPumpPlantLoopEIRHeatings())))
        self.assertEqual((1, 1), (len(paired.getBoilerHotWaters()),
                                  len(paired.getHeatPumpPlantLoopEIRHeatings())))


class TestTheOptionCases(unittest.TestCase):
    """#227: the recovery option was built only by unit tests and never
    simulated, so a family that could not build it went unnoticed."""

    def test_every_family_that_accepts_recovery_has_a_case(self):
        from btap.modeling.hvac import builder, catalog

        covered = {catalog.resolve(base)["family"]
                   for base, options in sweep.OPTION_CASES.values()
                   if options.get("needs_erv")}
        # A named ERV row is simulated by the catalogue lane already.
        covered |= {row["family"] for row in catalog.rows() if row.get("needs_erv")}
        accepting = {family for family, keys in builder.FAMILY_CONFIG_KEYS.items()
                     if "needs_erv" in keys}
        self.assertEqual(set(), accepting - covered)
        self.assertIn("composite", covered)

    def test_no_case_repeats_a_named_row(self):
        """A case that equals a shipped row re-runs the catalogue lane."""
        from btap.modeling.hvac import catalog, taxonomy

        for name, (base, options) in sweep.OPTION_CASES.items():
            with self.subTest(case=name):
                config = {**catalog.resolve(base), **options}
                if catalog.resolve(base)["family"] == "composite":
                    continue
                self.assertFalse(taxonomy.canonical_id(config)[1],
                                 f"{name} builds a catalogue row")

    @needs_sdk
    def test_a_case_builds_its_option(self):
        from btap.audit import AuditLog

        base, options = sweep.OPTION_CASES["psz-hw-hwbb-gasboiler+needs_erv"]
        model = sweep.prepare(base, AuditLog(), None, None, options)[0]
        self.assertEqual(1, len(model.getHeatExchangerAirToAirSensibleAndLatents()))


class TestTheOneOffOptions(unittest.TestCase):
    def test_the_gated_modes_refuse_them(self):
        import sys
        from unittest import mock

        for extra in (["--limit", "3"], ["--rounds", "0"], ["--id", "x"],
                      ["--pairs", "--rounds", "3"]):
            for mode in ("--check", "--record"):
                with self.subTest(mode=mode, extra=extra), \
                        mock.patch.object(sys, "argv", ["sweep", mode, "--workers", "1", *extra]), \
                        mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                    sweep.main()


    def test_a_check_with_no_committed_verdict_refuses_before_running(self):
        import sys
        from unittest import mock

        # The pair verdict is recorded at Toronto only.
        with mock.patch.object(sys, "argv", ["sweep", "--check", "--pairs", "--workers", "1",
                                             "--location", "yellowknife"]), \
                mock.patch.object(sweep, "use_location"), \
                mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            sweep.main()


@needs_sdk
class TestTheRemoteRounds(unittest.TestCase):
    """`--backend remote` (#456) runs each round as a local build phase and
    one remote batch; the round logic must be the local path's."""

    def run_remote(self, build, annual, finish):
        import tempfile
        from unittest import mock

        class Batch:
            def __init__(self, provenance):
                self.provenance, self.idfs = provenance, {}

            def add(self, name, idf):
                self.idfs[name] = idf

            def wait(self):
                return annual(self.idfs, self.provenance)

        with tempfile.TemporaryDirectory() as out, \
                mock.patch.object(sweep, "build_for_remote", build), \
                mock.patch.object(sweep, "RemoteBatch", Batch), \
                mock.patch.object(sweep, "_finish", finish):
            return {row["id"]: row for row in sweep.run_remote(
                ["needs-a-round", "clean", "broken"], out, sweep.ROUNDS, 1, "all")}

    def test_only_rows_that_need_a_round_are_resubmitted_with_raised_factors(self):
        builds, batches = [], []

        def build(spec):
            name, _, _, _, work, factors = spec
            builds.append((name, factors))
            if name == "broken":
                return name, None, None, ("RuntimeError: no zones", "traceback")
            return name, {"global_sizing": {"heating": 1.0, "cooling": 1.0}}, \
                f"{work}/annual/in.idf", None

        def annual(idfs, _provenance):
            batches.append(sorted(idfs))
            return dict.fromkeys(idfs)

        def finish(row, run_dir):
            raised = "round1" in str(run_dir)
            hours = 150.0 if "needs-a-round" in str(run_dir) and not raised else 50.0
            return {**row, "status": "ok", "completed": True, "severe": 0,
                    "unmet_heat_occ_h": hours, "unmet_cool_occ_h": 0.0,
                    "zone_unmet_h": {"Zone 1": {"heating": hours, "cooling": 0.0}}}

        rows = self.run_remote(build, annual, finish)
        self.assertEqual([["clean", "needs-a-round"], ["needs-a-round"]], batches)
        self.assertEqual(("needs-a-round", {"ZONE 1": {"heating": 1.25}}), builds[-1])
        self.assertEqual((1, 150.0, 50.0), tuple(rows["needs-a-round"][k] for k in (
            "capacity_rounds", "raw_unmet_heat_occ_h", "unmet_heat_occ_h")))
        self.assertEqual((0, "ok"), (rows["clean"]["capacity_rounds"], rows["clean"]["status"]))
        self.assertEqual("build_error", rows["broken"]["status"])

    def test_a_remote_failure_reaches_the_row(self):
        def build(spec):
            return spec[0], {"global_sizing": {"heating": 1.0, "cooling": 1.0}}, \
                f"{spec[4]}/annual/in.idf", None

        def finish(row, _run_dir):
            return {**row, "status": "simulation_error", "completed": False}

        rows = self.run_remote(build, lambda idfs, _p: dict.fromkeys(idfs, "remote job j failed"),
                               finish)
        self.assertEqual({"simulation_error"}, {row["raw_status"] for row in rows.values()})
        self.assertEqual({"remote job j failed"}, {row["run_exception"] for row in rows.values()})


class TestTheFanCurve(unittest.TestCase):
    def test_a_VAV_fan_keeps_its_own_curve_through_the_NECB_efficiency_pass(self):
        """8.4.x.17's curve models the REFERENCE's fans; under it the PFP rows
        ran ~10 K of fan heat at minimum flow (#426)."""
        from btap.audit import AuditLog
        from btap.codes.necb import hvac

        def curve(fan):
            return (fan.fanPowerMinimumFlowRateInputMethod(), fan.fanPowerMinimumFlowFraction(),
                    *(getattr(fan, f"fanPowerCoefficient{i}")().get() for i in range(1, 6)))

        model = sweep.prepare("vav-elec-pfp-scrollchiller", AuditLog())[0]
        fans = model.getFanVariableVolumes()
        self.assertTrue(fans)
        for fan in fans:
            fan.setMaximumFlowRate(5.0)  # sized enough for the curve to be chosen
        built = {fan.nameString(): curve(fan) for fan in fans}
        with sweep.own_fan_curves(model):
            hvac.efficiency.apply(model, code=sweep.CODE, audit=AuditLog())
            self.assertNotEqual(built, {f.nameString(): curve(f) for f in fans},
                                "the pass no longer writes a fan curve; drop own_fan_curves")
        self.assertEqual(built, {f.nameString(): curve(f) for f in fans})


@needs_sdk
class TestTheBoilerPerformance(unittest.TestCase):
    def test_a_condensing_boiler_keeps_its_own_performance_through_the_NECB_efficiency_pass(self):
        """The pass writes the REFERENCE's boiler: under it the condensing rows
        ran a seasonal efficiency of about 0.6 (#429, D-137)."""
        from btap.audit import AuditLog
        from btap.codes.necb import hvac

        def performance(model):
            return {b.nameString().split(" ")[0]: (
                b.nominalThermalEfficiency(),
                b.normalizedBoilerEfficiencyCurve().get().nameString()
                if b.normalizedBoilerEfficiencyCurve().is_initialized() else None,
                b.boilerFlowMode()) for b in model.getBoilerHotWaters()}

        def sized(row):
            model = sweep.prepare(row, AuditLog())[0]
            for boiler in model.getBoilerHotWaters():
                boiler.setNominalCapacity(50000.0)
            return model

        condensing = sized("bb-hwbb-condgasboiler")
        built = performance(condensing)
        with sweep.own_boiler_performance(condensing):
            hvac.efficiency.apply(condensing, code=sweep.CODE, audit=AuditLog())
            self.assertNotEqual(built, performance(condensing),
                                "the pass no longer writes a boiler; drop own_boiler_performance")
        self.assertEqual(built, performance(condensing))

        conventional = sized("bb-hwbb-gasboiler")
        with sweep.own_boiler_performance(conventional):
            hvac.efficiency.apply(conventional, code=sweep.CODE, audit=AuditLog())
        passed = performance(conventional)
        self.assertTrue(all(curve for _eff, curve, _mode in passed.values()),
                        "a boiler with no declared type keeps the pass's curve")


if __name__ == "__main__":
    unittest.main()
