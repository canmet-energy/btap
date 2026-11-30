"""D-116: 8.4.1.2.(3)/(4) per thermal block, over only the blocks
conditioned for each mode (#281).

Since D-115 a block the proposed does not cool has no cooling in the
reference either. It floats, and its hours fill the reference's Facility
cooling row (determination-01: 10.5 h to 2010 h), so a cooled block could
exceed its own limit while the Facility comparison passed. These tests build
the report sections directly, as `_run_annual` fills them, and go through the
verdict's own call sites: `_unmet_status`, `evaluate_unmet`, and
`_compare_and_iterate`, which copies the presence record into the report.
"""

import types
import unittest
from unittest import mock

from tests.support import needs_sdk

CODES = ("necb2020", "necb2025")
BLOCKS = ("THERMAL ZONE 1", "THERMAL ZONE 2", "THERMAL ZONE 3",
          "THERMAL ZONE 4", "THERMAL ZONE 5")


def _ruleset(code):
    from btap.codes import resolve
    return resolve(code)


def _report(proposed_rows, reference_rows, *, heating, cooling,
            proposed_facility, reference_facility, scope=True):
    report = {
        "proposed": {"mechanical_cooling": True,
                     "unmet_occupied_hours": proposed_facility,
                     "zone_unmet_occupied_hours": proposed_rows},
        "reference": {"unmet_occupied_hours": reference_facility,
                      "zone_unmet_occupied_hours": reference_rows},
        "capacity_iterations": [],
    }
    if scope:
        report["conditioned_blocks"] = {"heating": list(heating),
                                        "cooling": list(cooling)}
    return report


def mixed_report(scope=True):
    """One cooled block over its limit; four uncooled blocks floating.

    Block 1 is cooled and logs 60 h against its reference's 10 h. That is
    over 2025's limit (10 + 20 = 30 h) and 2020's (the reference building's
    cooled-block hours, 10 h, +10% = 11 h). Blocks 2-5 are heated only: in
    both buildings they float in cooling, ~2000 h each. The Facility rows are
    a union over all five, so the old comparison was 2005 h against
    2010 h x 1.1, a PASS.
    """
    proposed = {"THERMAL ZONE 1": {"heating": 0.0, "cooling": 60.0}}
    reference = {"THERMAL ZONE 1": {"heating": 0.0, "cooling": 10.0}}
    for i, name in enumerate(BLOCKS[1:]):
        proposed[name] = {"heating": 1.0, "cooling": 1900.0 + i}
        reference[name] = {"heating": 0.0, "cooling": 1950.0 + i}
    return _report(proposed, reference, heating=BLOCKS, cooling=BLOCKS[:1],
                   proposed_facility={"heating": 1.0, "cooling": 2005.0},
                   reference_facility={"heating": 0.0, "cooling": 2010.0},
                   scope=scope)


def all_cooled_report():
    """The control: every block heated and cooled, every block inside its
    limit in both editions, and the Facility comparison passes too."""
    proposed = {name: {"heating": 2.0, "cooling": 5.0} for name in BLOCKS}
    reference = {name: {"heating": 0.0, "cooling": 6.0} for name in BLOCKS}
    return _report(proposed, reference, heating=BLOCKS, cooling=BLOCKS,
                   proposed_facility={"heating": 2.0, "cooling": 9.0},
                   reference_facility={"heating": 0.0, "cooling": 12.0})


def unheated_report(heated_block_h=10.0):
    """Heating, the symmetric case: block 5 is unheated, so in the reference
    it floats and logs 500 heating hours; the heated blocks log
    `heated_block_h`."""
    proposed = {name: {"heating": heated_block_h, "cooling": 0.0}
                for name in BLOCKS[:4]}
    proposed["THERMAL ZONE 5"] = {"heating": 480.0, "cooling": 0.0}
    reference = {name: {"heating": 0.0, "cooling": 0.0} for name in BLOCKS[:4]}
    reference["THERMAL ZONE 5"] = {"heating": 500.0, "cooling": 0.0}
    return _report(proposed, reference, heating=BLOCKS[:4], cooling=BLOCKS,
                   proposed_facility={"heating": 480.0, "cooling": 0.0},
                   reference_facility={"heating": 500.0, "cooling": 0.0})


class TestAMixedBuildingFailsOnItsCooledBlock(unittest.TestCase):

    def test_the_facility_comparison_would_pass(self):
        """The defect, stated: the old comparison passes this building."""
        from btap.codes.necb import path
        for code in CODES:
            with self.subTest(code=code):
                old = path._facility_unmet_status(mixed_report(), _ruleset(code))
                self.assertTrue(old["cooling_ok"])

    def test_the_cooled_block_fails_per_block(self):
        from btap.codes.necb import path
        for code in CODES:
            with self.subTest(code=code):
                status = path._unmet_status(mixed_report(), _ruleset(code))
                self.assertEqual("thermal_block", status["basis"])
                self.assertFalse(status["cooling_ok"])
                self.assertFalse(status["all_ok"])
                self.assertEqual(["THERMAL ZONE 1"],
                                 sorted(status["cooling_failures"]))

    def test_each_edition_uses_its_own_reference_basis(self):
        from btap.codes.necb import path
        limits = {code: path._unmet_status(mixed_report(), _ruleset(code))
                  ["cooling_limits"]["THERMAL ZONE 1"] for code in CODES}
        # 2020: the reference building's cooled-block hours, 10 h, +10%.
        self.assertAlmostEqual(11.0, limits["necb2020"], places=6)
        # 2025: the same block of the reference, +20 h (greater than 10%).
        self.assertAlmostEqual(30.0, limits["necb2025"], places=6)

    def test_the_verdict_says_so_and_cites_D_116(self):
        from btap.audit import AuditLog
        from btap.codes.necb import path
        for code in CODES:
            with self.subTest(code=code):
                audit = AuditLog()
                self.assertFalse(
                    path.evaluate_unmet(mixed_report(), _ruleset(code), audit))
                cooling = [e for e in audit.entries
                           if e.get("article") == "8.4.1.2.(4)"]
                self.assertEqual(1, len(cooling))
                self.assertIn("EXCEED", cooling[0]["action"])
                self.assertEqual("D-116", cooling[0]["ruling"])
                self.assertEqual(
                    ["THERMAL ZONE 1"],
                    sorted(cooling[0]["inputs"]["failing_blocks"]))


class TestTheAllCooledControlIsUnchanged(unittest.TestCase):

    def test_same_verdict_as_the_facility_comparison(self):
        from btap.codes.necb import path
        for code in CODES:
            with self.subTest(code=code):
                report = all_cooled_report()
                new = path._unmet_status(report, _ruleset(code))
                old = path._facility_unmet_status(report, _ruleset(code))
                self.assertEqual("thermal_block", new["basis"])
                self.assertTrue(new["all_ok"])
                self.assertEqual(old["all_ok"], new["all_ok"])


class TestHeatingCountsOnlyHeatedBlocks(unittest.TestCase):

    def test_an_unheated_floating_block_does_not_fail_sentence_3(self):
        from btap.codes.necb import path
        for code in CODES:
            with self.subTest(code=code):
                report = unheated_report()
                self.assertFalse(
                    path._facility_unmet_status(report, _ruleset(code))
                    ["heating_ok"], "the Facility row counted the floater")
                status = path._unmet_status(report, _ruleset(code))
                self.assertTrue(status["heating_ok"])
                self.assertTrue(status["all_ok"])

    def test_a_heated_block_over_100_h_still_fails(self):
        from btap.codes.necb import path
        for code in CODES:
            with self.subTest(code=code):
                status = path._unmet_status(unheated_report(150.0),
                                            _ruleset(code))
                self.assertFalse(status["heating_ok"])
                self.assertEqual(
                    sorted(BLOCKS[:4]),
                    sorted(status["heating_failures"]["proposed"]))

    def test_sentence_5_never_blames_a_block_not_conditioned_for_the_mode(self):
        from btap.codes.necb import path
        for code in CODES:
            with self.subTest(code=code):
                report = unheated_report(150.0)
                targets = path._failing_zone_targets(
                    "proposed", report, {"heating": True, "cooling": False},
                    _ruleset(code))
                self.assertNotIn("THERMAL ZONE 5", targets)
                self.assertEqual(sorted(BLOCKS[:4]), sorted(targets))

    def test_sentence_5_targets_the_cooled_block_at_its_own_limit(self):
        from btap.codes.necb import path
        for code in CODES:
            with self.subTest(code=code):
                status = path._unmet_status(mixed_report(), _ruleset(code))
                targets = path._failing_zone_targets(
                    "proposed", mixed_report(),
                    {"heating": False, "cooling": True}, _ruleset(code))
                self.assertEqual(["THERMAL ZONE 1"], sorted(targets))
                self.assertAlmostEqual(
                    status["cooling_limits"]["THERMAL ZONE 1"]
                    * path.SECANT_TARGET_FRACTION,
                    targets["THERMAL ZONE 1"]["cooling"], places=6)


class TestMissingEvidenceIsDisclosedNeverSilent(unittest.TestCase):

    def fallback(self, report, code="necb2025"):
        from btap.audit import AuditLog
        from btap.codes.necb import path
        audit = AuditLog()
        path.evaluate_unmet(report, _ruleset(code), audit)
        warnings = [e for e in audit.entries if e["level"] == "warning"
                    and "PER-BLOCK UNMET HOURS UNAVAILABLE" in e["action"]]
        return path._unmet_status(report, _ruleset(code)), warnings

    def test_no_presence_record_keeps_the_facility_comparison_and_warns(self):
        status, warnings = self.fallback(mixed_report(scope=False))
        self.assertEqual("facility", status["basis"])
        self.assertTrue(status["cooling_ok"], "today's behaviour is kept")
        self.assertEqual(1, len(warnings))
        self.assertEqual("D-116", warnings[0]["ruling"])
        self.assertIn("conditioned_blocks", warnings[0]["inputs"]["reasons"][0])

    def test_no_zone_rows_warns(self):
        report = mixed_report()
        report["reference"]["zone_unmet_occupied_hours"] = {}
        status, warnings = self.fallback(report)
        self.assertEqual("facility", status["basis"])
        self.assertEqual(1, len(warnings))

    def test_a_conditioned_block_without_a_row_warns_and_names_it(self):
        report = mixed_report()
        del report["proposed"]["zone_unmet_occupied_hours"]["THERMAL ZONE 1"]
        status, warnings = self.fallback(report)
        self.assertEqual("facility", status["basis"])
        self.assertTrue(any("THERMAL ZONE 1" in reason
                            for reason in warnings[0]["inputs"]["reasons"]))

    def test_the_per_block_run_does_not_warn(self):
        _status, warnings = self.fallback(mixed_report())
        self.assertEqual([], warnings)


class TestTheAnnualPhaseCarriesThePresenceRecord(unittest.TestCase):
    """The call site: `_compare_and_iterate` must hand the record the
    reference was built from to the verdict. Without it the run falls back to
    the Facility rows and this mixed building PASSES."""

    def run_annual(self, code):
        from btap.audit import AuditLog
        from btap.codes import compliance
        from btap.codes.necb import path

        source = mixed_report(scope=False)
        scope = {"heating": list(BLOCKS), "cooling": list(BLOCKS[:1])}
        run = types.SimpleNamespace(
            opts={"simulate": "annual", "run_dir": "unused",
                  "run_period": None, "max_capacity_iterations": 0,
                  "capacity_step": 1.25},
            audit=AuditLog(), ruleset=_ruleset(code),
            proposed=None, reference=None,
            report={"proposed": source["proposed"], "reference": {}},
            state={"conditioned_blocks": scope}, compliant=None)

        def fake_annual(model, dir, run_period, section, audit=None):
            section.update(source["reference"])
            section["total_site_kwh"] = 100.0
        run.report["proposed"]["total_site_kwh"] = 90.0
        with mock.patch.object(compliance, "_run_annual", fake_annual), \
                mock.patch.object(path, "_hard_sized_capacities",
                                  return_value=[]), \
                mock.patch.object(path, "_resolve_ahj_conditions"), \
                mock.patch.object(path.tiers, "energy_tier",
                                  return_value={}):
            path._compare_and_iterate(run)
        return run

    def test_the_mixed_building_is_not_compliant(self):
        for code in CODES:
            with self.subTest(code=code):
                run = self.run_annual(code)
                self.assertEqual(["THERMAL ZONE 1"],
                                 run.report["conditioned_blocks"]["cooling"])
                self.assertFalse(run.compliant)


@needs_sdk
class TestPresenceComesFromTheReferenceBuild(unittest.TestCase):
    """`ReferenceResult.conditioned_blocks` is read from the same presence
    facts D-115 strips the reference with."""

    def test_a_mixed_proposed(self):
        import btap.modeling as modeling
        from btap.audit import AuditLog
        from btap.codes.necb import hvac
        from tests.necb.hvac_helpers import load_fixture, sorted_zones

        for code in CODES:
            with self.subTest(code=code):
                model = load_fixture()
                zones = sorted_zones(model)
                modeling.build_system(model, "psz-gas-hwbb-gasboiler", zones[:1])
                modeling.build_system(model, "bb-hwbb-gasboiler", zones[1:])
                names = [z.nameString() for z in zones]
                building = {"storeys": 2,
                            "zone_types": {n: "office" for n in names},
                            "winter_design_temp_c": -20}
                result = hvac.reference_hvac(model, code=code,
                                             building=building,
                                             audit=AuditLog())
                self.assertEqual(sorted(names),
                                 result.conditioned_blocks["heating"])
                self.assertEqual([names[0]],
                                 result.conditioned_blocks["cooling"])


@needs_sdk
class TestPresenceIsPerBlockNotPerServingGroup(unittest.TestCase):
    """#282 item 3's shape (r2): Zones 1 and 2 on a heating-only air loop,
    with a DX PTAC in Zone 1 only. Presence is each block's own, so only
    Zone 1 is cooled for sentence (4); Zone 2's floating hours are excluded.
    """

    def test_only_the_block_with_the_ptac_counts_as_cooled(self):
        from btap.audit import AuditLog
        from btap.codes.necb import hvac, path
        from tests.necb.test_audit_fail_open_282 import _heating_only_loop

        for code in CODES:
            with self.subTest(code=code):
                model, (z1, z2) = _heating_only_loop(with_ptac=True)
                names = [z.nameString() for z in model.getThermalZones()]
                result = hvac.reference_hvac(
                    model, code=code, audit=AuditLog(),
                    building={"storeys": 2,
                              "zone_types": {n: "office" for n in names},
                              "winter_design_temp_c": -20})
                scope = result.conditioned_blocks
                self.assertEqual([z1], scope["cooling"])
                self.assertIn(z2, scope["heating"])

                # And the verdict: Zone 2 floats (900 h) in both buildings and
                # is not counted; Zone 1 is held to its own limit.
                rows = {name.upper(): {"heating": 0.0, "cooling": 0.0}
                        for name in names}
                p_rows = {k: dict(v) for k, v in rows.items()}
                r_rows = {k: dict(v) for k, v in rows.items()}
                p_rows[z2.upper()]["cooling"] = 900.0
                r_rows[z2.upper()]["cooling"] = 950.0
                p_rows[z1.upper()]["cooling"] = 40.0
                r_rows[z1.upper()]["cooling"] = 1.0
                report = _report(p_rows, r_rows, heating=scope["heating"],
                                 cooling=scope["cooling"],
                                 proposed_facility={"heating": 0.0,
                                                    "cooling": 900.0},
                                 reference_facility={"heating": 0.0,
                                                     "cooling": 950.0})
                status = path._unmet_status(report, _ruleset(code))
                self.assertEqual([z1.upper()], sorted(status["cooling_limits"]))
                self.assertEqual([z1.upper()],
                                 sorted(status["cooling_failures"]))


class TestStallDetectionWatchesTheFailingBlocks(unittest.TestCase):
    """Sentence (5)'s stall check must measure the FAILING blocks.

    Fable's probe (review of #281), NECB 2025 block against block: block A
    logs 300 h against a reference 290 h and PASSES (limit 319 h); block B
    logs 50 h against 5 h and FAILS (limit 25 h). After one increase B falls
    to 30 h. The worst cooled block is still A at 300 h, so a check on the
    worst block read zero improvement and stopped the loop as "not
    responding" while B had improved 20 h: a false NOT COMPLIANT.
    """

    def iterate(self, proposed_b_after):
        from btap.audit import AuditLog
        from btap.codes import compliance
        from btap.codes.necb import path

        report = _report(
            {"A": {"heating": 0.0, "cooling": 300.0},
             "B": {"heating": 0.0, "cooling": 50.0}},
            {"A": {"heating": 0.0, "cooling": 290.0},
             "B": {"heating": 0.0, "cooling": 5.0}},
            heating=("A", "B"), cooling=("A", "B"),
            proposed_facility={"heating": 0.0, "cooling": 300.0},
            reference_facility={"heating": 0.0, "cooling": 290.0})
        rounds = iter(proposed_b_after)

        def fake_annual(model, dir, run_period, section, audit=None):
            section["zone_unmet_occupied_hours"]["B"]["cooling"] = next(rounds)

        with mock.patch.object(compliance, "_run_annual", fake_annual), \
                mock.patch.object(path, "_bump_capacities",
                                  return_value={"mode": "zonal",
                                                "zones": {"B": {}}}), \
                mock.patch.object(path, "_hard_sized_capacities",
                                  return_value=[]):
            path._iterate_capacities(
                None, None, report, ruleset=_ruleset("necb2025"),
                run_dir="unused", run_period=None, max_iterations=5,
                step=1.25, audit=AuditLog())
        return report

    def test_an_improving_failing_block_keeps_iterating_to_compliance(self):
        from btap.codes.necb import path
        report = self.iterate([30.0, 20.0])
        history = report["capacity_iterations"]
        self.assertEqual(2, len(history))
        self.assertFalse(any(r.get("stalled") for r in history))
        self.assertTrue(path._unmet_status(report, _ruleset("necb2025"))
                        ["all_ok"])

    def test_a_failing_block_that_does_not_respond_still_stops(self):
        report = self.iterate([50.0, 50.0, 50.0])
        history = report["capacity_iterations"]
        self.assertEqual(1, len(history))
        self.assertTrue(history[0].get("stalled"))


class TestANetZeroRoundIsNotAStall(unittest.TestCase):
    """#282 (Fable, review of #284): two failing blocks, one improving by
    exactly what the other worsens. The summed excess does not move, so the
    loop read the round as "not responding" and stopped with a shouted false
    NOT COMPLIANT, although a sizing factor had moved a failing block."""

    def iterate(self, rounds, max_iterations=5):
        from btap.audit import AuditLog
        from btap.codes import compliance
        from btap.codes.necb import path

        # NECB 2025: each block's limit is its reference hours + 20 h, so
        # B and C (reference 5 h) fail at 50 h against 25 h.
        report = _report(
            {"B": {"heating": 0.0, "cooling": 50.0},
             "C": {"heating": 0.0, "cooling": 50.0}},
            {"B": {"heating": 0.0, "cooling": 5.0},
             "C": {"heating": 0.0, "cooling": 5.0}},
            heating=("B", "C"), cooling=("B", "C"),
            proposed_facility={"heating": 0.0, "cooling": 100.0},
            reference_facility={"heating": 0.0, "cooling": 10.0})
        steps = iter(rounds)

        def fake_annual(model, dir, run_period, section, audit=None):
            if "mechanical_cooling" not in section:
                return  # the reference re-runs only when it is bumped
            b, c = next(steps)
            section["zone_unmet_occupied_hours"]["B"]["cooling"] = b
            section["zone_unmet_occupied_hours"]["C"]["cooling"] = c

        audit = AuditLog()
        with mock.patch.object(compliance, "_run_annual", fake_annual), \
                mock.patch.object(path, "_bump_capacities",
                                  return_value={"mode": "zonal",
                                                "zones": {"B": {}, "C": {}}}), \
                mock.patch.object(path, "_hard_sized_capacities",
                                  return_value=[]):
            path._iterate_capacities(
                None, None, report, ruleset=_ruleset("necb2025"),
                run_dir="unused", run_period=None,
                max_iterations=max_iterations, step=1.25, audit=audit)
        return report, audit

    def test_a_NET_ZERO_round_continues_and_reaches_compliance(self):
        from btap.codes.necb import path
        # Round 1: B better by 20 h, C worse by 20 h (sum unchanged).
        # Round 2: both inside their limits.
        report, audit = self.iterate([(30.0, 70.0), (20.0, 20.0)])
        history = report["capacity_iterations"]
        self.assertEqual(2, len(history))
        self.assertFalse(any(r.get("stalled") for r in history))
        self.assertTrue(path._unmet_status(report, _ruleset("necb2025"))["all_ok"])
        self.assertFalse([w for w in audit.warnings if "not responding" in w["action"]])

    def test_a_TRUE_stall_still_stops_after_one_round(self):
        report, audit = self.iterate([(50.0, 50.0), (50.0, 50.0)])
        history = report["capacity_iterations"]
        self.assertEqual(1, len(history))
        self.assertTrue(history[0].get("stalled"))
        self.assertTrue([w for w in audit.warnings if "not responding" in w["action"]])

    def test_a_round_that_worsens_MORE_than_it_improves_is_a_stall(self):
        report, _ = self.iterate([(40.0, 80.0), (20.0, 20.0)])
        history = report["capacity_iterations"]
        self.assertEqual(1, len(history))
        self.assertTrue(history[0].get("stalled"))

    def test_a_loop_trading_hours_back_and_forth_is_bounded_by_max_iterations(self):
        report, _ = self.iterate([(30.0, 70.0), (70.0, 30.0)] * 3, max_iterations=4)
        history = report["capacity_iterations"]
        self.assertEqual(4, len(history))
        self.assertFalse(any(r.get("stalled") for r in history))


if __name__ == "__main__":
    unittest.main()
