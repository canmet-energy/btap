"""Port of btap-necb/test/test_reference_rules.rb: the reference-building
rules, each proved by a sample where the reference VISIBLY diverges from the
proposed.

These assert on the AUDIT DECISION, not on the energy numbers: the point is
which rule fired and what it decided, and an energy assertion would be a
brittle proxy for that. Everything here runs simulate='none' — no EnergyPlus
— except the two marked as needing an annual run, because the rules they
cover cannot fire without one.

The samples are the PYTHON-generated corpus (D-80 R2: Python-owned paths —
no packaging/windows read): python3 scripts/generate_samples.py
tests/generated/samples, or point BTAP_SAMPLES_DIR at an existing corpus
(.osm files are language-neutral, so a Ruby-generated corpus also works —
that cross-generator equivalence is exactly what the 2x2 matrix proves)."""

import os
import re
import tempfile
import unittest
from pathlib import Path

from btap.codes import performance_compliance
from tests.necb.support import (
    DDY,
    EPW,
    load_raw_fixture,
    needs_engine,
    needs_sdk,
)

SAMPLES = Path(os.environ.get(
    "BTAP_SAMPLES_DIR",
    Path(__file__).resolve().parents[1] / "generated" / "samples"))


def sample(test, slug):
    path = SAMPLES / f"{slug}.osm"
    if not path.exists():
        msg = ("sample not generated: run "
               "python3 scripts/generate_samples.py tests/generated/samples "
               "(or set BTAP_SAMPLES_DIR)")
        if os.environ.get("BTAP_SAMPLES_REQUIRED") == "1":
            test.fail(msg)  # the family's flag discipline: no vacuous green
        test.skipTest(msg)
    return str(path)


def compliance(test, slug, dir, **kwargs):
    return performance_compliance(sample(test, slug), code="necb2020",
                                  hdd=3890, simulate="none", run_dir=dir,
                                  **kwargs)


def article(result, prefix):
    return [e for e in result.audit.entries
            if str(e.get("article") or "").startswith(prefix)]


def said(entries, pattern):
    # The AuditLog schema names the text 'action', NOT 'message' — reading a
    # wrong key silently returns None and an assertion on it fails with a
    # misleading "the rule did not fire" when the rule fired perfectly well.
    return any(re.search(pattern, str(e.get("action") or ""))
               for e in entries)


def district_count(model):
    return sum(1 for o in model.modelObjects()
               if re.search("DistrictHeating", o.iddObjectType().valueName()))


@needs_sdk
class TestReferenceRules(unittest.TestCase):
    def test_purchased_heating_becomes_a_gas_boiler_in_the_reference(self):
        # 8.4.4.6.(1)(a): purchased heating "shall be represented by" a
        # gas-fired boiler. The proposed has a district object and NO boiler;
        # the reference must have the reverse. The sample is deliberately a
        # SINGLE-group system (the multi-group layout is pinned separately
        # below).
        with tempfile.TemporaryDirectory() as dir:
            r = compliance(self, "13-district-heating", dir)

            self.assertEqual(1, district_count(r.proposed_model),
                             "the proposed should carry district heating")
            self.assertEqual(0, len(r.proposed_model.getBoilerHotWaters()),
                             "the proposed should have no boiler")

            self.assertEqual(0, district_count(r.reference_model),
                             "the reference must NOT keep district heating")
            boilers = list(r.reference_model.getBoilerHotWaters())
            self.assertTrue(boilers, "the reference must grow a boiler")
            self.assertEqual(["NaturalGas"],
                             sorted({b.fuelType() for b in boilers}),
                             "8.4.4.6.(1)(a) names a GAS-fired boiler")
            # D-89: the sentence says MODULATING, so the class rides the
            # boiler as a feature the efficiency pass reads back (the full
            # propagation contract is in test_reference_part_load_class.py;
            # this pins it on the CORPUS model too).
            stamped = [(b.nameString(),
                        b.additionalProperties()
                        .getFeatureAsString("btap_part_load_curve_class"))
                       for b in boilers]
            self.assertEqual(
                [], [name for name, value in stamped
                     if not value.is_initialized() or value.get() != "modulating"],
                "every reference boiler must carry the modulating class: "
                f"{[(n, v.get() if v.is_initialized() else None) for n, v in stamped]}")

            self.assertTrue(article(r, "8.4.4.6"),
                            "the purchased-energy decision must be audited")

    def test_storey_count_flips_the_reference_system(self):
        # Table 8.4.4.7.-A splits General Area at 2 vs 3 above-ground
        # storeys. Two otherwise-identical buildings must select different
        # reference systems — one sample cannot show a flip, which is why
        # these are a pair.
        with tempfile.TemporaryDirectory() as dir:
            low = compliance(self, "14-general-2storey", f"{dir}/low")
            high = compliance(self, "15-general-3storey", f"{dir}/high")

            low_sel = " ".join(str(e.get("value") or "")
                               for e in article(low, "8.4.4.7"))
            high_sel = " ".join(str(e.get("value") or "")
                                for e in article(high, "8.4.4.7"))

            self.assertRegex(low_sel, r"System 3",
                             f"2 storeys should select System 3: {low_sel}")
            self.assertRegex(high_sel, r"System 6",
                             f"3 storeys should select System 6: {high_sel}")
            self.assertNotEqual(low_sel, high_sel)

    def test_the_storey_samples_declare_their_own_storey_count(self):
        # The storey count must come from the MODEL, so the samples stand
        # alone without the CLI's --storeys override.
        from btap._sdk import load_model

        for slug, expected in (("14-general-2storey", 2),
                               ("15-general-3storey", 3)):
            model = load_model(sample(self, slug))
            declared = (model.getBuilding()
                        .standardsNumberOfAboveGroundStories())
            self.assertTrue(declared.is_initialized(),
                            f"{slug} must declare its storey count")
            self.assertEqual(expected, declared.get())

    def test_a_mixed_fuel_plant_is_REPLACED_by_the_elected_single_fuel(self):
        # 8.4.4.9.(5)/8.4.4.10.(4) multi-energy capacity ratios are still a
        # DECLARED gap, but the gap is NOT what this test used to assert.
        #
        # It was `..._passes_through_unchanged_...` and required the
        # reference's boilers to EQUAL the proposed's, on the reasoning that
        # an unimplemented (5) leaves the mixed plant alone. D-101 made that
        # false: destruction is phased ahead of construction and every plant
        # surviving teardown is reserved to whatever retained it, so a BUILT
        # block cannot join a proposed plant. Sample 11's blocks are all
        # built, nothing retains its mixed plant, and the reference gets a
        # planned single-fuel one.
        #
        # This test lives in the `verify` lane, which SKIPS on pull requests
        # and runs on push to main — so it was the ninth surface of the
        # `adopted` sweep and the one the PR could not see. Main went red on
        # it (run 37990581458).
        #
        # The gap that remains is the real one: the reference elects ONE
        # energy type and apportions no capacity by fuel, which AHJ-1
        # discloses per serving system. Implementing (5)(a) has to come here
        # and say so.
        with tempfile.TemporaryDirectory() as dir:
            r = compliance(self, "11-staged-boilers-gas-lead", dir)

            def fuels(m):
                return sorted((b.nameString(), b.fuelType())
                              for b in m.getBoilerHotWaters())

            proposed = [f for _, f in fuels(r.proposed_model)]
            self.assertEqual(sorted(["Electricity", "NaturalGas"]),
                             sorted(proposed),
                             "fixture precondition: the PROPOSED plant is "
                             "mixed-fuel")

            reference = [f for _, f in fuels(r.reference_model)]
            self.assertEqual(
                ["NaturalGas", "NaturalGas"], sorted(reference),
                "the reference builds its own plant in the ELECTED energy "
                "type; it does not inherit the proposed mix")
            self.assertNotEqual(
                fuels(r.proposed_model), fuels(r.reference_model),
                "and it is not a pass-through — that claim was withdrawn "
                "with D-101")

    def test_purchased_heating_is_replaced_whatever_the_group_layout(self):
        # The layout that hid the bug: `Baseboard district hot water` makes
        # FIVE single-zone groups, and the reference builder tears down and
        # rebuilds one group at a time; Teardown only drops a plant loop
        # whose demand side is empty, so the district loop always still
        # carried the other groups' coils and survived. It was then
        # re-adopted by a bare NAME match on 'Hot Water Loop' — so the
        # reference kept purchased heating while its energy type said gas.
        # Both layouts are asserted so the fix cannot regress on the shape
        # that is easy to miss.
        import btap.modeling as modeling
        from btap._compat import sorted_by_name
        from btap.audit import AuditLog
        from btap.codes.necb import hvac, loads

        for system in ("Baseboard district hot water",
                       "DOAS with fan coil air-cooled chiller with district "
                       "hot water"):
            model = load_raw_fixture()
            loads.apply_loads(model, code="necb2020", audit=AuditLog())
            modeling.build_system(model, system,
                                  sorted_by_name(model.getThermalZones()))

            self.assertEqual(1, district_count(model),
                             f"{system}: the proposed should carry district "
                             "heating")

            reference = hvac.reference_hvac(
                model, code="necb2020", building={"storeys": 1},
                audit=AuditLog()).model

            self.assertEqual(0, district_count(reference),
                             f"{system}: 8.4.4.6.(1)(a) — the reference must "
                             "NOT keep purchased heating")
            self.assertEqual(
                ["NaturalGas"],
                sorted({b.fuelType()
                        for b in reference.getBoilerHotWaters()}),
                f"{system}: the reference must be heated by a gas boiler")


@needs_engine
class TestReferenceRulesAnnual(unittest.TestCase):
    """These need a real annual run; the rules cannot fire without one."""

    def test_auxiliary_fuel_election_runs_on_an_annual_run(self):
        # 8.4.4.13.(2)(g)/D-52. Proof that the ELECTION ran rather than the
        # structural 8.4.4.9.(4) proxy is the (g)(i)/(g)(ii) suffix plus the
        # ELECTED wording — NOT the elected fuel, which may legitimately
        # match what the proxy would have said.
        with tempfile.TemporaryDirectory() as dir:
            r = performance_compliance(
                sample(self, "16-ashp-electric-supp-hw-baseboard"),
                code="necb2020", hdd=3890,
                weather={"epw": str(EPW), "ddy": str(DDY)},
                simulate="annual",
                run_period={"begin_month": 1, "begin_day": 1, "end_month": 1,
                            "end_day": 7},
                building={"storeys": 1}, run_dir=dir)

            elected = article(r, "8.4.4.13.(2)(g)(")
            self.assertTrue(elected,
                            "the election should have run — only the bare "
                            "(g) proxy entry was emitted")
            self.assertTrue(
                # "annual" came out of this wording (Fable's `131` F12): a
            # `--quick` run simulates seven days, and the cited action called
            # them annual on an AHJ-facing surface. The ELECTED/proxy
            # distinction this test exists for is unchanged.
            said(elected, r"ELECTED from the proposed run's simulated period"),
                "expected the ELECTED wording, which distinguishes the "
                "election from the proxy")

    def test_sentence_four_is_vacuous_without_mechanical_cooling(self):
        # 8.4.1.2.(4) is formally vacuous when the proposed has no mechanical
        # cooling — otherwise passive-overheating hours would be read as a
        # cooling-capacity shortfall. mechanical_cooling is only populated on
        # an annual run.
        with tempfile.TemporaryDirectory() as dir:
            r = performance_compliance(
                sample(self, "01-baseboard-gas"), code="necb2020", hdd=3890,
                weather={"epw": str(EPW), "ddy": str(DDY)},
                simulate="annual",
                run_period={"begin_month": 1, "begin_day": 1, "end_month": 1,
                            "end_day": 7},
                building={"storeys": 1}, run_dir=dir)

            self.assertEqual(False,
                             r.report["proposed"]["mechanical_cooling"])
            vacuous = [e for e in article(r, "8.4.1.2.(4)")
                       if re.search("vacuous", str(e.get("action") or ""))]
            self.assertTrue(vacuous,
                            "sentence (4) should be declared vacuous for a "
                            "heating-only proposed")


if __name__ == "__main__":
    unittest.main()


class TestTheUnmetCoolingFloorIsPerEdition(unittest.TestCase):
    """2025's 8.4.1.2.(4) floor must reach the VERDICT, not just the data.

    This class exists because the floor was silently disabled during
    development — `_minimum_cooling_allowance_h` was reduced to `return 0.0`,
    ignoring the ruleset — and the whole suite stayed green: 1676 tests passed
    and the ONLY failure was `necb_orphan_keys`, which noticed the rule key
    had stopped being read. A behavioural guarantee that nothing behavioural
    asserts is not a guarantee, so these tests go through `_unmet_status`,
    the call site the verdict and the capacity loop both use, rather than
    through the helper.
    """

    #: A reference logging few unmet cooling hours is where the floor decides
    #: the verdict: +10% of 4.75 is 0.475 h, while the floor is 20 h.
    REFERENCE_COOLING_H = 4.75
    PROPOSED_COOLING_H = 10.0

    def status(self, code):
        from btap.codes import resolve
        from btap.codes.necb import _unmet

        report = {
            "proposed": {"unmet_occupied_hours": {
                "heating": 0.0, "cooling": self.PROPOSED_COOLING_H},
                "mechanical_cooling": True},
            "reference": {"unmet_occupied_hours": {
                "heating": 0.0, "cooling": self.REFERENCE_COOLING_H}},
        }
        return _unmet.unmet_status(report, resolve(code))

    def test_the_declared_floor_reaches_the_allowance(self):
        for code, expected in (("necb2020", 0.475), ("necb2025", 20.0)):
            with self.subTest(code=code):
                self.assertAlmostEqual(
                    expected, self.status(code)["allowance"], places=6,
                    msg=f"{code}: the allowance is max(+10% of the reference, "
                        "this edition's declared floor); a hardcoded 0.0 in "
                        "_minimum_cooling_allowance_h makes both editions 0.475")

    def test_the_SAME_hours_pass_2025_and_fail_2020(self):
        """The discriminating case, which is the point of the floor.

        10 unmet cooling hours against a reference logging 4.75: over 2020's
        5.225 h ceiling, inside 2025's 24.75 h. If both editions agree here,
        the floor is not being applied.
        """
        self.assertFalse(
            self.status("necb2020")["cooling_ok"],
            "necb2020 allows +10% and no floor, so 10 h must FAIL")
        self.assertTrue(
            self.status("necb2025")["cooling_ok"],
            "necb2025 allows 20 h, so the same 10 h must PASS")
