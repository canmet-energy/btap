"""Port of btap-necb/test/test_compliance.rb: the umbrella pipeline —
proposed -> reference (HVAC + envelope, one clone, one audit) ->
sizing/annual EnergyPlus -> 8.4.1.2 comparison -> unified costing ->
report.json + audit.json."""

import inspect
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btap._compat import opt
from btap.audit import AuditLog
from btap.codes import performance_compliance, pipeline, resolve
from btap.codes.compliance import performance_compliance as compliance_pipeline
from btap.codes.necb import path as necb_path
from btap.codes.necb.path import (
    _bump_capacities,
    _next_sizing_factor,
)
from tests.necb.support import (
    DDY,
    EPW,
    load_raw_fixture,
    needs_engine,
    needs_sdk,
    proposed_with_hvac,
    zone_types_for,
)


def weather():
    return {"epw": str(EPW), "ddy": str(DDY)}


def building_for(model):
    return {"storeys": 1, "zone_types": zone_types_for(model),
            "winter_design_temp_c": -20}


def week(end_day=7):
    return {"begin_month": 1, "begin_day": 1, "end_month": 1,
            "end_day": end_day}


@needs_sdk
class TestComplianceNoEngine(unittest.TestCase):
    def test_ancillary_policy_api_defaults_to_auto(self):
        self.assertEqual(
            "auto",
            inspect.signature(compliance_pipeline).parameters[
                "ancillary_policy"].default)

    def test_empty_auto_policy_does_not_add_report_or_audit_noise(self):
        run_dir = Path("tests/necb/.issue-398-auto-run")
        self.assertFalse(run_dir.exists(), "test run directory must be unused")
        model = proposed_with_hvac()
        audit = AuditLog()
        run = pipeline._Run(
            opts={
                "necb_loads": None,
                "building": building_for(model),
                "ancillary_policy": "auto",
                "costing": None,
                "simulate": "none",
            },
            proposed=model,
            audit=audit,
            ruleset=resolve("necb2020"),
            hdd=3890,
            state={},
        )
        try:
            with mock.patch(
                    "btap.codes.necb.path._record_ideal_loads_limitation"):
                necb_path.validate(run)
            report = pipeline._base_report(run)
            self.assertNotIn("ancillary_policy", report)
            self.assertFalse(any(
                entry["action"] == "effective ancillary policy recorded"
                for entry in audit.entries))
            run_dir.mkdir(parents=True)
            pipeline._write_outputs(str(run_dir), report, audit)
            self.assertEqual(
                {"report.json", "audit.json", "audit.txt"},
                {path.name for path in run_dir.iterdir()},
            )
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def test_auto_inference_is_persisted_after_reference_selection(self):
        run_dir = Path("tests/necb/.issue-398-auto-persisted")
        self.assertFalse(run_dir.exists(), "test run directory must be unused")
        model = proposed_with_hvac()
        policy_report = {
            "policy": "auto",
            "effective_declarations": {"Server A": "Office"},
            "declaration_template": {},
            "candidate_report": {"spaces": []},
            "provenance": {
                "sha256": "test-fingerprint",
                "inferred_declarations": {"Server A": "Office"},
            },
        }
        reference_result = mock.Mock(
            model=object(), assignments=[], target_limitations=[],
            conditioned_blocks={}, building={
                "ancillary_spaces": {"Server A": "Office"}},
            ancillary_policy_report=policy_report,
            target_selection_assumptions=[{
                "blocks": ["Thermal Zone 1"],
                "selected_category": "General Area",
                "total_floor_area_m2": 100.0,
            }])
        run = mock.Mock()
        run.opts = {
            "building": {"storeys": 1},
            "ancillary_policy": "auto",
            "simulate": "none",
            "actual_roof_absorptance_used": 0.3,
            "thermal_bridging": None,
            "reference_daylighting": False,
        }
        run.audit = AuditLog()
        run.proposed = model
        run.proposed_annual_data = None
        run.ruleset = resolve("necb2020")
        run.hdd = 3890
        run.state = {"embedded_floor_inventory": {},
                     "ground_floor_perimeters": {}}
        run.report = {}
        try:
            with mock.patch(
                    "btap.codes.necb.hvac.reference._reference_hvac",
                    return_value=reference_result) as build_hvac, \
                    mock.patch(
                        "btap.codes.necb.envelope.reference._apply"), \
                    mock.patch(
                        "btap.codes.necb.lighting.Reference."
                        "_reference_lighting"), \
                    mock.patch(
                        "btap.codes.necb.shw.reference._reference_shw"):
                necb_path.build_reference(run)

            build_hvac.assert_called_once()
            self.assertEqual(
                "auto", build_hvac.call_args.kwargs["ancillary_policy"])
            self.assertEqual(
                {"Server A": "Office"},
                run.opts["building"]["ancillary_spaces"])
            self.assertEqual(policy_report, run.report["ancillary_policy"])
            self.assertEqual(
                reference_result.target_selection_assumptions,
                run.report["reference_selection_assumptions"])
            self.assertIs(model, run.proposed)

            run_dir.mkdir(parents=True)
            pipeline._write_outputs(str(run_dir), run.report, run.audit)
            self.assertEqual(
                {"Server A": "Office"},
                json.loads(Path(
                    run_dir, "effective_ancillary_spaces.json").read_text(
                        encoding="utf-8")))
            self.assertEqual(
                "test-fingerprint",
                json.loads(Path(
                    run_dir, "ancillary_provenance.json").read_text(
                        encoding="utf-8"))["sha256"])
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def test_equivalent_ancillary_hosts_are_inferred_and_persisted(self):
        import openstudio

        from btap.codes.report.sections import ancillary_policy

        model = proposed_with_hvac()
        server = model.getSpaceByName("Story 1 East Perimeter Space").get()
        office = model.getSpaceByName("Story 1 Core Space").get()
        server.setThermalZone(office.thermalZone().get())
        server_type = openstudio.model.SpaceType(model)
        server_type.setStandardsBuildingType("Space Function")
        server_type.setStandardsSpaceType("Computer/Server room-sch-A")
        server.setSpaceType(server_type)
        before = str(model)
        for code in ("necb2020", "necb2025"):
            for policy in ("auto", "strict", "explicit"):
                with self.subTest(code=code, policy=policy), \
                        tempfile.TemporaryDirectory() as run_dir:
                    declarations = {server.nameString(): office.nameString()}
                    building = {"storeys": 1, "winter_design_temp_c": -20}
                    if policy == "explicit":
                        building["ancillary_spaces"] = declarations
                    result = performance_compliance(
                        model, code=code, simulate="none", hdd=3890,
                        run_dir=run_dir, building=building,
                        ancillary_policy="auto" if policy == "auto" else "strict",
                        reference_daylighting=False)
                    report = json.loads(Path(run_dir, "report.json").read_text(
                        encoding="utf-8"))
                    ancillary = report["ancillary_policy"]
                    warnings = Path(run_dir, "audit.json").read_text(encoding="utf-8")
                    self.assertEqual(before, str(model))
                    if policy == "strict":
                        self.assertIsNone(result.compliant)
                        self.assertEqual({}, ancillary["effective_declarations"])
                        self.assertEqual([], ancillary["inferred_relationships"])
                        assumption, = report["reference_selection_assumptions"]
                        self.assertEqual("General Area",
                                         assumption["selected_category"])
                        self.assertGreater(
                            next(item["area_fraction"]
                                 for item in assumption["candidate_systems"]
                                 if item["category"] == "General Area"),
                            0.5)
                        self.assertIn('"ahj": "AHJ-33"', warnings)
                        continue
                    self.assertEqual(declarations, ancillary["effective_declarations"])
                    self.assertEqual([], ancillary["unresolved_blocks"])
                    persisted = json.loads(Path(
                        run_dir, "ancillary_provenance.json").read_text(encoding="utf-8"))
                    origin = "auto_inferred" if policy == "auto" else "explicit"
                    self.assertEqual({server.nameString(): origin},
                                     persisted["declaration_origins"])
                    if policy == "auto":
                        relationship, = ancillary["inferred_relationships"]
                        self.assertGreater(len(relationship["candidate_hosts"]), 1)
                        self.assertEqual(office.nameString(), relationship["host_space"])
                        self.assertIn("AUTO ANCILLARY POLICY ACCEPTED", warnings)
                        self.assertIn("cluster_selection_effects", warnings)
                        rendered = ancillary_policy({"report": report})
                        self.assertIn(f"Assumed host: {office.nameString()}", rendered)
                        self.assertIn("supporting evidence only", rendered)
                    else:
                        self.assertEqual([], ancillary["inferred_relationships"])
                        self.assertNotIn("AUTO ANCILLARY POLICY ACCEPTED", warnings)

    def test_auto_withholds_a_determination_for_competing_uses(self):
        import openstudio

        model = proposed_with_hvac()
        east = model.getSpaceByName("Story 1 East Perimeter Space").get()
        west = model.getSpaceByName("Story 1 West Perimeter Space").get()
        west.setThermalZone(east.thermalZone().get())
        # Equal-area spaces in one zone, with no links to a third host region.
        for space, label in ((east, "Dwelling units general"),
                             (west, "Storage garage interior")):
            space_type = openstudio.model.SpaceType(model)
            space_type.setStandardsBuildingType("Space Function")
            space_type.setStandardsSpaceType(label)
            space.setSpaceType(space_type)
            for surface in space.surfaces():
                if surface.adjacentSurface().is_initialized():
                    surface.resetAdjacentSurface()
        before = str(model)
        for code in ("necb2020", "necb2025"):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as run_dir:
                result = performance_compliance(
                    model, code=code, simulate="none", hdd=3890, run_dir=run_dir,
                    building={"storeys": 1, "winter_design_temp_c": -20},
                    reference_daylighting=False)
                report = json.loads(Path(run_dir, "report.json").read_text(
                    encoding="utf-8"))
                self.assertIsNone(result.compliant)
                self.assertEqual("no_determination", report["compliance_determination"])
                self.assertIn("reference HVAC category not established for a thermal block",
                              [cause["reason"] for cause in report["no_determination"]["causes"]])
                self.assertEqual({}, report["ancillary_policy"]["effective_declarations"])
                self.assertTrue(report["ancillary_policy"]["unresolved_blocks"])
                self.assertEqual(before, str(model))

    def test_strict_ancillary_refusal_is_persisted_before_any_simulation(self):
        run_dir = Path("tests/necb/.issue-398-strict-run")
        self.assertFalse(run_dir.exists(), "test run directory must be unused")
        model = proposed_with_hvac()
        original_types = {
            space_type.nameString(): (
                opt(space_type.standardsBuildingType()),
                opt(space_type.standardsSpaceType()))
            for space_type in model.getSpaceTypes()
        }
        policy_report = {
            "schema": 1, "policy": "strict", "code": "necb2020",
            "edition": "2020", "rule": "Table 8.4.4.7.-A Note (2)",
            "explicit_declarations": {}, "inferred_relationships": [],
            "effective_declarations": {}, "declaration_template": {},
            "declaration_origins": {}, "accepted_clusters": [],
            "rejected_clusters": [], "ambiguous_candidates": [],
            "rejected_candidates": [],
            "unresolved_blocks": [
                {"thermal_block": "Zone 1",
                 "categories": ["Data Processing Area", "General Area"]}],
            "candidate_report": {
                "schema": 1, "code": "necb2020",
                "spaces": [{"space": "Server room", "status": "ambiguous"}],
            },
            "provenance": {
                "schema": 1, "policy": "strict",
                "explicit_declarations": {},
                "inferred_declarations": {},
                "effective_declarations": {}, "sha256": "test-fingerprint",
            },
            "exports": {},
        }
        policy_result = {
            "building": building_for(model), "report": policy_report,
            "stop_before_simulation": True,
        }
        try:
            with mock.patch(
                    "btap.codes.necb.hvac.reference.resolve_ancillary_policy",
                    return_value=policy_result), \
                    mock.patch(
                        "btap.codes.pipeline._size_proposed",
                        side_effect=AssertionError("sizing must not run")), \
                    mock.patch(
                        "btap.codes.pipeline._proposed_annual",
                        side_effect=AssertionError("annual must not run")):
                result = performance_compliance(
                    model, code="necb2020", weather=weather(), hdd=3890,
                    building=building_for(model), run_dir=str(run_dir),
                    ancillary_policy="strict", simulate="annual")

            self.assertIsNone(result.compliant)
            self.assertEqual(
                "no_determination",
                result.report["compliance_determination"])
            self.assertTrue(result.report["no_determination"][
                "before_simulation"])
            self.assertIn("Server room", Path(
                run_dir, "ancillary_suggestions.json").read_text(
                    encoding="utf-8"))
            self.assertEqual({}, json.loads(Path(
                run_dir, "ancillary_spaces.template.json").read_text(
                    encoding="utf-8")))
            self.assertTrue(Path(
                run_dir, "effective_ancillary_spaces.json").is_file())
            self.assertIn(
                "strict ancillary policy",
                " ".join(entry["action"] for entry in result.audit.warnings))
            self.assertEqual(original_types, {
                space_type.nameString(): (
                    opt(space_type.standardsBuildingType()),
                    opt(space_type.standardsSpaceType()))
                for space_type in model.getSpaceTypes()
            })
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def test_failed_run_still_writes_audit_trail(self):
        # A run that aborts mid-pipeline must still flush its audit trail to
        # run_dir (a broken proposed dies before the reference is even
        # built). The missing weather['ddy'] raises the existing ValueError
        # at the weather guard, which sits inside the diagnostics-capturing
        # try.
        dir = tempfile.mkdtemp(prefix="osnecb-fail-")
        model = proposed_with_hvac()
        with self.assertRaises(ValueError) as ctx:
            performance_compliance(
                model, code="necb2020", simulate="annual",
                weather={"epw": str(EPW)},  # deliberately missing ddy
                building=building_for(model), run_dir=dir)
        self.assertIn("ddy", str(ctx.exception),
                      "original error propagates unchanged")

        self.assertTrue(os.path.exists(os.path.join(dir, "audit.txt")),
                        "audit.txt written despite the failure")
        self.assertTrue(os.path.exists(os.path.join(dir, "audit.json")),
                        "audit.json written despite the failure")
        self.assertTrue(os.path.exists(os.path.join(dir, "report.json")),
                        "partial report.json written")
        audit_txt = Path(dir, "audit.txt").read_text(encoding="utf-8")
        self.assertIn("ABORTED", audit_txt,
                      "the abort is recorded in the audit trail")
        self.assertIn("performance-path run started", audit_txt,
                      "the pre-failure narrative is preserved for debugging")

    def test_preflight_rejects_unresolvable_space_type_with_suggestions(self):
        # Pre-flight gate: a space type that does not resolve against the
        # NECB catalog must abort the run BEFORE any transform — an
        # unresolvable type silently keeps the proposed's lighting/loads in
        # the reference (the clone), waiving the allowance. The refusal must
        # be actionable (nearest catalog names) and must still flush the
        # audit trail.
        dir = tempfile.mkdtemp(prefix="osnecb-preflight-")
        model = proposed_with_hvac()
        for st in model.getSpaceTypes():
            if st.spaces():
                st.setStandardsSpaceType("Office - enclosed unknown")
        with self.assertRaises(ValueError) as ctx:
            performance_compliance(
                model, code="necb2020", simulate="none", hdd=3890,
                building=building_for(model), run_dir=dir)
        self.assertIn("pre-flight FAILED", str(ctx.exception))
        self.assertIn("Office - enclosed unknown", str(ctx.exception),
                      "names the offending type")
        self.assertIn("Office enclosed > 25 m2", str(ctx.exception),
                      "suggests the nearest real catalog names")
        audit_txt = Path(dir, "audit.txt").read_text(encoding="utf-8")
        self.assertIn("UNRESOLVABLE", audit_txt,
                      "refusal recorded in the flushed audit trail")

    def test_known_necb2011_space_type_translates_before_catalog_preflight(self):
        model = proposed_with_hvac()
        for space_type in model.getSpaceTypes():
            if space_type.spaces():
                space_type.setStandardsBuildingType("Space Function")
                space_type.setStandardsSpaceType("Office - enclosed")

        result = performance_compliance(
            model, code="necb2020", simulate="none", hdd=3890,
            building=building_for(model),
            run_dir=tempfile.mkdtemp(prefix="osnecb-legacy-space-type-"))

        translated = [
            space_type for space_type in result.proposed_model.getSpaceTypes()
            if space_type.spaces()
        ]
        self.assertTrue(translated)
        self.assertTrue(all(
            space_type.standardsSpaceType().get()
            == "Office enclosed > 25 m2" for space_type in translated))
        self.assertTrue(any(
            "NECB2011 space type" in entry["action"]
            for entry in result.audit.warnings))
        self.assertTrue(all(
            space_type.standardsSpaceType().get() == "Office - enclosed"
            for space_type in model.getSpaceTypes() if space_type.spaces()))

    def test_none_mode_transforms_without_simulation(self):
        result = performance_compliance(
            proposed_with_hvac(), code="necb2020", simulate="none", hdd=3890,
            building=building_for(load_raw_fixture()),
            run_dir=tempfile.mkdtemp(prefix="osnecb-none-"))

        self.assertIsNone(result.compliant,
                          "compliance undetermined without annual runs")
        self.assertTrue(
            list(result.reference_model.getAirLoopHVACs())
            + list(result.reference_model.getPlantLoops()),
            "reference HVAC generated")
        wall = next(s for s in result.reference_model.getSurfaces()
                    if s.outsideBoundaryCondition() == "Outdoors"
                    and s.surfaceType() == "Wall")
        self.assertIn("Lightweight", wall.construction().get().nameString(),
                      "reference envelope applied to the SAME clone")
        self.assertTrue(any("UNSIZED" in w["action"]
                            for w in result.audit.warnings),
                        "unsized path warns loudly")
        entries = result.audit.entries
        self.assertTrue(any(e.get("article") == "8.4.3.2.(1)-(2)"
                            for e in entries),
                        "8.4.3.2 loads-identity satisfied-by-clone note")
        self.assertTrue(
            any("8.4.4.5." in str(e.get("article") or "")
                and e.get("building") == "reference building"
                for e in entries),
            "reference_lighting Part 4 allowance cited, stamped reference")
        self.assertTrue(
            any("8.4.4.20." in str(e.get("article") or "")
                and e.get("building") == "reference building"
                for e in entries),
            "reference_shw Part 6 efficiencies cited, stamped reference")
        # D-51: reference daylighting is ON by default — the pipeline builds
        # the 8.4.4.5.(9)-(12) photocontrols; reference_lighting must NOT
        # claim (5)-(12) are unmodeled.
        d51 = next((e for e in entries
                    if e.get("step") == "compliance"
                    and "D-51" in str(e.get("ruling") or "")
                    and e.get("building") == "reference building"), None)
        self.assertIsNotNone(d51, "reference daylighting ran by default, "
                                  "cited as D-51 and stamped reference")
        self.assertEqual("decision", d51["level"],
                         "daylighting ON is a decision, not a warning")
        self.assertIn("8.4.4.5.(9)-(12)", str(d51.get("article")))
        self.assertFalse(
            any(w.get("step") == "lighting_reference"
                and "8.4.4.5.(5)-(12)" in str(w.get("article") or "")
                for w in result.audit.warnings),
            'the "(5)-(12) NOT modeled" warning is silenced when '
            "reference_daylighting ran")
        # the transform really ran (whether it PLACES controls depends on the
        # 4.2.2 threshold selection, which excepts this fixture's spaces)
        self.assertTrue(any(e.get("step") == "daylighting"
                            and e.get("building") == "reference building"
                            for e in entries),
                        "the reference daylighting transform ran and audited "
                        "itself")

        # The umbrella's OWN manifest is emitted at runtime (D-09): real
        # pipeline limitations warn; gap_owner "modeller" entries are info
        # scope notes. 8.4.2.2 / 8.4.2.3 are per-sentence.
        umbrella_coverage = [e for e in entries if e.get("step") == "coverage"]
        calc = next((e for e in umbrella_coverage
                     if e.get("article") == "8.4.2.2.(1)"), None)
        self.assertIsNotNone(calc, "umbrella 8.4.2.2.(1) coverage emitted")
        self.assertEqual("warning", calc["level"],
                         "(1) has a real pipeline limitation (elevators)")
        backup = next(e for e in umbrella_coverage
                      if e.get("article") == "8.4.2.2.(5)")
        self.assertEqual("modeller", backup["inputs"]["gap_owner"],
                         "(5) redundant-equipment exclusion is a modeller call")
        climate = next((e for e in umbrella_coverage
                        if e.get("article") == "8.4.2.3.(2)"), None)
        self.assertIsNotNone(climate, "umbrella 8.4.2.3.(2) coverage emitted")
        self.assertEqual("info", climate["level"],
                         "modeller-scope gap is a scope note, NOT a warning")
        self.assertEqual("modeller", climate["inputs"]["gap_owner"])
        self.assertIn("modeller scope", climate["action"])
        attach = next(e for e in umbrella_coverage
                      if e.get("article") == "8.4.2.3.(1)")
        self.assertEqual("implemented", attach["inputs"]["status"],
                         "(1) weather attach is implemented")
        determination = next((e for e in umbrella_coverage
                              if e.get("article") == "8.4.1.2."), None)
        self.assertEqual("partial",
                         determination and determination["inputs"]["status"],
                         "umbrella 8.4.1.2 declares the per-block gap")
        self.assertEqual("warning", determination.get("level"),
                         "umbrella 8.4.1.2 partial coverage warns")
        self.assertIn("Facility row", determination.get("action", ""),
                      "warning names the aggregate reading that can hide a "
                      "failing thermal block")

        report = json.loads(Path(result.run_dir,
                                 "report.json").read_text(encoding="utf-8"))
        self.assertIsNone(report["compliant"])
        self.assertTrue(os.path.exists(os.path.join(result.run_dir,
                                                    "audit.json")))
        self.assertTrue(os.path.exists(os.path.join(result.run_dir,
                                                    "audit.txt")))

    def test_input_model_validation_gates(self):
        import openstudio

        dir = tempfile.mkdtemp(prefix="osnecb-input-")
        # missing file, named
        with self.assertRaises(ValueError) as ctx:
            performance_compliance("/nope/missing.osm", code="necb2020",
                                   simulate="none", hdd=3890, run_dir=dir)
        self.assertIn("/nope/missing.osm", str(ctx.exception))

        # structurally empty model
        with self.assertRaises(ValueError) as ctx:
            performance_compliance(openstudio.model.Model(), code="necb2020",
                                   simulate="none", hdd=3890, run_dir=dir)
        self.assertIn("not simulate-able", str(ctx.exception))

        # no thermostat anywhere -> a run would free-float into a meaningless
        # determination
        bare = load_raw_fixture()
        for z in bare.getThermalZones():
            z.resetThermostatSetpointDualSetpoint()
        with self.assertRaises(ValueError) as ctx:
            performance_compliance(bare, code="necb2020", simulate="none",
                                   hdd=3890, run_dir=dir)
        self.assertIn("NO thermal zone carries a thermostat",
                      str(ctx.exception))

        # storeys undeterminable -> raise naming all three remedies; override
        # rescues
        no_storeys = load_raw_fixture()
        for st in no_storeys.getBuildingStorys():
            st.remove()
        no_storeys.getBuilding().resetStandardsNumberOfAboveGroundStories()
        with self.assertRaises(ValueError) as ctx:
            performance_compliance(no_storeys, code="necb2020", simulate="none",
                                   hdd=3890, run_dir=dir)
        self.assertIn("ABOVE-GROUND STOREY COUNT", str(ctx.exception))
        # the tagged variant with the override passes the pre-flight
        tagged = load_raw_fixture()
        for st in tagged.getBuildingStorys():
            st.remove()
        tagged.getBuilding().resetStandardsNumberOfAboveGroundStories()
        for st in tagged.getSpaceTypes():
            if st.spaces():
                st.setStandardsBuildingType("Space Function")
                st.setStandardsSpaceType("Office enclosed > 25 m2")
        result = performance_compliance(tagged, code="necb2020",
                                        simulate="none", hdd=3890,
                                        building={"storeys": 1}, run_dir=dir)
        info = next(e for e in result.audit.entries
                    if "structurally simulate-able" in e["action"])
        self.assertEqual("building: override",
                         info["inputs"]["storeys_source"])

    def test_next_sizing_factor_secant_and_fallback(self):
        # 8.4.1.2.(5) unit mechanics (no EnergyPlus): the secant step
        # extrapolates the next sizing factor from a zone's own (factor,
        # unmet-hours) history, clamped to stay incremental; without a usable
        # slope it falls back to the geometric step.
        call = _next_sizing_factor

        # First bump: no history -> geometric step.
        self.assertAlmostEqual(1.25, call([], 1.0, 400.0, 90.0, 1.25),
                               delta=1e-9)

        # Two observations with a real slope -> secant lands on target:
        # (1.0, 400 h) then (3.0, 150 h); slope -125 h/factor; target 90 h ->
        # 3.48.
        self.assertAlmostEqual(3.48, call([(1.0, 400.0)], 3.0, 150.0, 90.0,
                                          1.25), delta=1e-6)

        # A wild extrapolation is clamped to max(step, 2.0)x current.
        clamped = call([(1.0, 400.0)], 1.1, 399.0, 90.0, 1.25)
        self.assertAlmostEqual(1.1 * 2.0, clamped, delta=1e-9,
                               msg="per-round growth capped")
        clamped_step = call([(1.0, 400.0)], 1.1, 399.0, 90.0, 3.0)
        self.assertAlmostEqual(1.1 * 3.0, clamped_step, delta=1e-9,
                               msg="cap never undercuts the configured step")

        # Perverse slope (hours went UP as the factor rose) -> fallback.
        self.assertAlmostEqual(2.0 * 1.25,
                               call([(1.0, 100.0)], 2.0, 300.0, 90.0, 1.25),
                               delta=1e-9)

        # Flat history (no >= 1 h difference) cannot support a slope.
        self.assertAlmostEqual(2.0 * 1.25,
                               call([(1.0, 300.4)], 2.0, 300.0, 90.0, 1.25),
                               delta=1e-9)

    def test_bump_capacities_targets_failing_zones(self):
        # 8.4.1.2.(5) targeting (no EnergyPlus): with per-zone unmet hours
        # available, only the failing thermal blocks get Sizing:Zone factor
        # bumps; without them the bump falls back to the global
        # SizingParameters; a gate no single zone explains gets the global
        # fallback ALONGSIDE the zonal bumps (mixed).
        import openstudio

        model = openstudio.model.Model()
        z_bad = openstudio.model.ThermalZone(model)
        z_bad.setName("Zone Bad")
        z_ok = openstudio.model.ThermalZone(model)
        z_ok.setName("Zone Ok")

        report = {
            "proposed": {"zone_unmet_occupied_hours": {
                "ZONE BAD": {"heating": 400.0, "cooling": 300.0},
                "ZONE OK": {"heating": 50.0, "cooling": 100.0}}},
            "reference": {"zone_unmet_occupied_hours": {
                "ZONE BAD": {"heating": 10.0, "cooling": 100.0},
                "ZONE OK": {"heating": 10.0, "cooling": 100.0}}}}
        global_heating = model.getSizingParameters().heatingSizingFactor()
        global_cooling = model.getSizingParameters().coolingSizingFactor()
        trace = {}
        factors = _bump_capacities(model, "proposed", report,
                                   {"heating": True, "cooling": True}, "necb2020",
                                   step=1.4, trace=trace)

        self.assertEqual("zonal", factors["mode"])
        self.assertEqual(["ZONE BAD"], list(factors["zones"].keys()),
                         "only the failing thermal block is bumped (heating "
                         "> 100 h; cooling > reference +10%)")
        sz_bad = z_bad.sizingZone()
        self.assertTrue(sz_bad.zoneHeatingSizingFactor().is_initialized(),
                        "failing zone got a heating factor")
        self.assertAlmostEqual(global_heating * 1.4,
                               sz_bad.zoneHeatingSizingFactor().get(),
                               delta=1e-6,
                               msg="first bump = effective (global) x step")
        self.assertTrue(sz_bad.zoneCoolingSizingFactor().is_initialized(),
                        "failing zone got a cooling factor")
        self.assertAlmostEqual(global_cooling * 1.4,
                               sz_bad.zoneCoolingSizingFactor().get(),
                               delta=1e-6)
        self.assertFalse(
            z_ok.sizingZone().zoneHeatingSizingFactor().is_initialized(),
            "passing zone untouched")
        self.assertFalse(
            z_ok.sizingZone().zoneCoolingSizingFactor().is_initialized())
        self.assertAlmostEqual(
            global_heating, model.getSizingParameters().heatingSizingFactor(),
            delta=1e-6, msg="global factor untouched")
        self.assertEqual(
            [("proposed", "ZONE BAD", "heating")],
            [k for k in trace if k[2] == "heating"],
            "history recorded per zone/metric for the next-round secant")

        # No per-zone data at all -> global fallback, flagged as such.
        bare = openstudio.model.Model()
        openstudio.model.ThermalZone(bare)
        bare_global = bare.getSizingParameters().heatingSizingFactor()
        factors = _bump_capacities(bare, "proposed",
                                   {"proposed": {}, "reference": {}},
                                   {"heating": True, "cooling": False},
                                   "necb2020", step=1.4, trace={})
        self.assertEqual("global", factors["mode"])
        self.assertAlmostEqual(bare_global * 1.4,
                               bare.getSizingParameters().heatingSizingFactor(),
                               delta=1e-6)

        # Heating attributable to a zone, cooling gate failing with NO zone
        # over its per-zone allowance (facility union) -> mixed.
        mixed_model = openstudio.model.Model()
        mz = openstudio.model.ThermalZone(mixed_model)
        mz.setName("Zone Bad")
        mixed_report = {
            "proposed": {"zone_unmet_occupied_hours": {
                "ZONE BAD": {"heating": 400.0, "cooling": 105.0}}},
            "reference": {"zone_unmet_occupied_hours": {
                "ZONE BAD": {"heating": 10.0, "cooling": 100.0}}}}
        mixed_gc = mixed_model.getSizingParameters().coolingSizingFactor()
        mixed_gh = mixed_model.getSizingParameters().heatingSizingFactor()
        factors = _bump_capacities(mixed_model, "proposed", mixed_report,
                                   {"heating": True, "cooling": True}, "necb2020",
                                   step=1.4, trace={})
        self.assertEqual("mixed", factors["mode"])
        self.assertIn("ZONE BAD", factors["zones"])
        self.assertAlmostEqual(mixed_gc * 1.4,
                               factors["global"]["cooling_sizing_factor"],
                               delta=1e-3)
        self.assertAlmostEqual(
            mixed_gc * 1.4,
            mixed_model.getSizingParameters().coolingSizingFactor(),
            delta=1e-6)
        self.assertAlmostEqual(
            mixed_gh,
            mixed_model.getSizingParameters().heatingSizingFactor(),
            delta=1e-6, msg="heating stays zonal — global heating untouched")

    def test_caller_model_never_mutated(self):
        model = proposed_with_hvac()
        before = sorted((
            s.nameString(),
            s.construction().get().nameString(),
            s.outsideBoundaryCondition(),
            s.adjacentFoundation().is_initialized(),
        ) for s in model.getSurfaces())
        foundations_before = len(model.getFoundationKivas())
        performance_compliance(
            model, code="necb2020", simulate="none", hdd=3890,
            building=building_for(model),
            run_dir=tempfile.mkdtemp(prefix="osnecb-mut-"))
        after = sorted((
            s.nameString(),
            s.construction().get().nameString(),
            s.outsideBoundaryCondition(),
            s.adjacentFoundation().is_initialized(),
        ) for s in model.getSurfaces())
        self.assertEqual(before, after, "the pipeline works on its own copy")
        self.assertEqual(foundations_before, len(model.getFoundationKivas()))


@needs_engine
class TestComplianceWithEngine(unittest.TestCase):
    def test_sizing_mode_with_costing(self):
        dir = tempfile.mkdtemp(prefix="osnecb-sizing-")
        result = performance_compliance(
            proposed_with_hvac(), code="necb2020", simulate="sizing",
            weather=weather(), building=building_for(load_raw_fixture()),
            costing=True, run_dir=dir)

        self.assertIsNone(result.compliant)
        for label in ("proposed", "reference"):
            cost = result.report[label]["cost"]
            self.assertGreater(cost["hvac"], 0,
                               f"{label} HVAC costed on sized model")
            self.assertGreater(cost["envelope"], 0, f"{label} envelope costed")
            self.assertAlmostEqual(cost["hvac"] + cost["envelope"],
                                   cost["total"], delta=0.02)
            self.assertEqual("TORONTO", cost["city"],
                             "cost location resolved from the EPW site")
        self.assertIn("incremental_cost_proposed_vs_reference", result.report)

        # ONE audit spans every domain of the pipeline
        steps = {e["step"] for e in result.audit.entries}
        for step in ("compliance", "selection", "build", "efficiency",
                     "coverage", "prescriptive", "reference",
                     "costing_envelope"):
            self.assertIn(step, steps)
        self.assertTrue(any(str(e["step"]).startswith("costing_")
                            and e["level"] == "decision"
                            for e in result.audit.entries))

    def test_annual_mode_week_run_full_determination(self):
        from btap.codes import decisions as Decisions

        dir = tempfile.mkdtemp(prefix="osnecb-annual-")
        result = performance_compliance(
            proposed_with_hvac(), code="necb2020", simulate="annual",
            weather=weather(), building=building_for(load_raw_fixture()),
            run_dir=dir, run_period=week())

        for label in ("proposed", "reference"):
            section = result.report[label]
            self.assertTrue(section["clean_run"],
                            f"{label} EnergyPlus run is clean")
            self.assertGreater(section["total_site_kwh"], 0,
                               f"{label} consumed energy")
            self.assertGreater(section["end_uses_kwh"]["heating"], 0,
                               f"{label} heated in a Toronto January week")
            self.assertIsNotNone(
                section["unmet_occupied_hours"]["heating"],
                f"{label} unmet-hours read from SQL")
            self.assertGreater(section["eui_kwh_per_m2"], 0)

        self.assertIsNotNone(result.compliant, "a determination was made")
        self.assertEqual([], result.report["capacity_iterations"],
                         "well-sized buildings need no 8.4.1.2.(5) capacity "
                         "increases")
        self.assertEqual(False, result.report["annual"],
                         "shortened run period flagged")
        self.assertTrue(any("SHORTENED" in w["action"]
                            for w in result.audit.warnings),
                        "week-long run loudly flagged as not code-compliant")

        target = next((
            e for e in result.audit.entries
            if e.get("step") == "compliance"
            and e.get("article") == "8.4.1.2.(2)"
        ), None)
        self.assertIsNotNone(target, "building-energy-target decision cited")
        self.assertGreater(
            target["inputs"]["reference_building_energy_target_kwh"], 0)
        self.assertTrue(any(e.get("article") == "8.4.1.2.(3)"
                            for e in result.audit.entries))
        self.assertTrue(any(e.get("article") == "8.4.1.2.(4)"
                            for e in result.audit.entries))

        report = json.loads(Path(dir, "report.json").read_text(
            encoding="utf-8"))
        self.assertEqual(report["compliant"], result.compliant)
        audit_json = json.loads(Path(dir, "audit.json").read_text(
            encoding="utf-8"))
        self.assertGreater(len(audit_json), 80,
                           "the unified audit is substantial")

        # D-44: ruled code paths name the decision that governs them, in the
        # persisted audit and in the human-readable narrative. D-14
        # (reference air systems inherit the proposed operating schedule)
        # fires on every run that builds a reference air system.
        rulings = [e["ruling"] for e in audit_json if e.get("ruling")]
        self.assertTrue(rulings, "ruling tags reach audit.json")
        fired = {id for r in rulings for id in Decisions.ids_in(r)}
        self.assertIn("D-14", fired,
                      "D-14 (operating-schedule inheritance) fired")
        for id in fired:
            self.assertIsNotNone(Decisions.lookup(id),
                                 f"audited ruling {id} resolves")
        self.assertRegex(Path(dir, "audit.txt").read_text(encoding="utf-8"),
                         r"\| ruling D-\d+",
                         "audit.txt narrative carries the ruling segment")

    def test_hp_proposed_runs_the_2g_election_machinery(self):
        # D-52: an HP proposed drives the 8.4.4.13.(2)(g) machinery end to
        # end — the proposed annual runs BEFORE the reference build, the
        # per-equipment heating energy is extracted from its SQL, and the
        # election (or its audited fallback) decides the reference hp
        # variant's aux fuel.
        dir = tempfile.mkdtemp(prefix="osnecb-hp-election-")
        result = performance_compliance(
            proposed_with_hvac(
                "PSZ RTU ASHP with Gas and ASHP with Gas Supp. Heat Coils "
                "and Electric Baseboard"),
            code="necb2020", simulate="annual", weather=weather(),
            building=building_for(load_raw_fixture()), run_dir=dir,
            run_period=week())

        extraction = next(
            (e for e in result.audit.entries
             if "per-equipment heating energy extracted" in e["action"]), None)
        self.assertIsNotNone(extraction,
                             "the election data was extracted from the "
                             "proposed annual SQL")
        self.assertGreaterEqual(extraction["inputs"]["heat_pump_gj"], 0.0)
        self.assertGreaterEqual(extraction["inputs"]["air_loops"], 1,
                                "the ASHP loop was inventoried")

        election = [e for e in result.audit.entries
                    if "8.4.4.13.(2)(g)" in str(e.get("article") or "")]
        self.assertTrue(election,
                        "a (2)(g) determination fired — elected or fallback")
        self.assertTrue(all("D-52" in str(e.get("ruling") or "")
                            for e in election))
        # Whatever path elected, the reference hp system was actually built
        # with a concrete variant (the fixture ASHP redirects per Table
        # 8.4.4.13).
        redirect = next(
            (e for e in result.audit.entries
             if "reference is an air-source heat pump" in e["action"]),
            None)
        self.assertIsNotNone(redirect)
        self.assertEqual("8.4.4.13.(2)(a)", redirect["article"])
        self.assertEqual("hp", redirect["value"])
        self.assertTrue(result.report["proposed"]["clean_run"],
                        "proposed ran clean with the requested variables")
        self.assertTrue(result.report["reference"]["clean_run"])

    def test_capacity_iteration_STALLS_on_hard_sized_equipment(self):
        # D-43's stall branch, witnessed ON PURPOSE. 8.4.1.2.(5) increases
        # capacity through sizing factors, which cannot reach a HARD-SIZED
        # capacity — so a proposed whose only heat source is electric
        # baseboards hard-sized far too small must stop with a stall that names
        # them, not loop to the cap. (A hard-sized BOILER is not enough: its
        # hot-water baseboards stay autosized, so a zone bump still buys an
        # hour or more and the search continues.) This was frozen only by ACCIDENT before: sample 16's
        # shared heat pump happened to stall its search, and making that sample
        # a good design (one unit per zone, 2026-11-24) removed the stall.
        dir = tempfile.mkdtemp(prefix="osnecb-stall-")
        proposed = proposed_with_hvac("Baseboard electric")
        heaters = list(proposed.getZoneHVACBaseboardConvectiveElectrics())
        self.assertTrue(heaters)
        for heater in heaters:
            heater.setNominalCapacity(200.0)  # W per zone, in a Toronto January

        result = performance_compliance(
            proposed, code="necb2020", simulate="annual", weather=weather(),
            building=building_for(proposed), run_dir=dir,
            max_capacity_iterations=3, capacity_step=3.0,
            run_period=week(end_day=28))

        history = result.report["capacity_iterations"]
        self.assertTrue(history, "the undersized proposed required an increase")
        self.assertTrue(history[-1].get("stalled"), history)
        self.assertLess(len(history), 3, "a stall stops the search before the cap")
        warning = next(e for e in result.audit.entries
                       if "produced no unmet-hours improvement" in e["action"])
        self.assertIn("hard-sized capacities", warning["action"])
        self.assertTrue(any(h.nameString() in warning["action"] for h in heaters),
                        warning["action"])
        self.assertEqual("D-43", warning["ruling"])

    def test_capacity_iteration_converges_undersized_building(self):
        # 8.4.1.2.(5): a deliberately UNDERSIZED proposed building (global
        # heating sizing factor 0.25 — the reference inherits it through the
        # min(proposed, 1.3) oversizing rule, so BOTH buildings fail sentence
        # (3) initially) must converge through audited capacity increases
        # over a 4-week Toronto January run.
        dir = tempfile.mkdtemp(prefix="osnecb-iter-")
        proposed = proposed_with_hvac()
        proposed.getSizingParameters().setHeatingSizingFactor(0.25)

        result = performance_compliance(
            proposed, code="necb2020", simulate="annual", weather=weather(),
            building=building_for(proposed), run_dir=dir,
            max_capacity_iterations=3, capacity_step=3.0,
            run_period=week(end_day=28))

        history = result.report["capacity_iterations"]
        self.assertTrue(history,
                        "the undersized building required capacity increases")
        self.assertFalse(any(h.get("stalled") for h in history),
                         "autosized equipment responds to sizing factors")
        first = history[0]
        self.assertIn("proposed", first["bumped"],
                      "proposed heating capacity was increased")
        self.assertGreater(first["bumped"]["proposed"]["heating_sizing_factor"],
                           0.25)
        self.assertEqual("zonal", first["bumped"]["proposed"]["mode"],
                         "per-zone unmet hours attributed the failure to "
                         "specific thermal blocks")
        self.assertTrue(first["bumped"]["proposed"]["zones"],
                        "the failing zones are named in the history")
        self.assertTrue(
            any(z.sizingZone().zoneHeatingSizingFactor().is_initialized()
                for z in result.proposed_model.getThermalZones()),
            "Sizing:Zone heating factors set on the failing zones")

        final = result.report["proposed"]["unmet_occupied_hours"]["heating"]
        self.assertLessEqual(final, 100.0,
                             f"converged: {final} unmet heating hours")
        ref_final = result.report["reference"]["unmet_occupied_hours"]["heating"]
        self.assertLessEqual(ref_final, 100.0, "reference converged too")

        bump_decisions = [e for e in result.audit.entries
                          if e.get("article") == "8.4.1.2.(5)"
                          and e["level"] == "decision"]
        self.assertTrue(bump_decisions,
                        "every capacity increase is an audited decision")
        self.assertTrue(any("converged" in e["action"]
                            for e in result.audit.entries))
        self.assertTrue(os.path.isdir(os.path.join(dir,
                                                   "proposed_annual_iter1")),
                        "iteration run evidence kept")

    def test_reference_zone_dispatch_meets_heating_without_increases(self):
        # D-91: the gas-baseboard proposed gets a one-unit-per-block System 3
        # reference (five per-zone rooftop units). With the rooftop terminal
        # running before the baseboard, the reference meets its heating
        # setpoint without 8.4.1.2.(5) increases over a 4-week Toronto
        # January; with the legacy order (baseboard first) it did not.
        dir = tempfile.mkdtemp(prefix="osnecb-d91-")
        proposed = proposed_with_hvac()
        result = performance_compliance(
            proposed, code="necb2025", simulate="annual", weather=weather(),
            building=building_for(proposed), run_dir=dir,
            max_capacity_iterations=2, run_period=week(end_day=28))

        self.assertTrue([e for e in result.audit.entries if e.get("ruling") == "D-91"],
                        "the reference zones were dispatched under D-91")
        for zone in result.reference_model.getThermalZones():
            self.assertEqual("SequentialLoad", zone.loadDistributionScheme())
            first = zone.equipmentInHeatingOrder()[0].iddObjectType().valueName()
            self.assertIn("AirTerminal", first, zone.nameString())
        reference_h = result.report["reference"]["unmet_occupied_hours"]["heating"]
        self.assertLessEqual(reference_h, 100.0,
                             f"reference unmet heating {reference_h} h")
        self.assertFalse(
            any("reference" in (h.get("bumped") or {})
                for h in result.report["capacity_iterations"]),
            "the reference needed no capacity increase")

    def test_reference_boiler_follows_capacity_iteration(self):
        # D-90: the reference plant capacity comes from the reference's own
        # sizing on every pass. Before D-90 the build-time efficiency pass read
        # the proposed's sizing through the clone and hard-set it, nothing
        # released it, and every reference sizing run carried a User-Specified
        # boiler capacity frozen at the proposed's value.
        dir = tempfile.mkdtemp(prefix="osnecb-d90-")
        proposed = proposed_with_hvac()
        proposed.getSizingParameters().setHeatingSizingFactor(0.25)
        result = performance_compliance(
            proposed, code="necb2025", simulate="annual", weather=weather(),
            building=building_for(proposed), run_dir=dir,
            max_capacity_iterations=2, capacity_step=3.0,
            run_period=week(end_day=28))

        def sizing_runs():
            iterated = sorted((p for p in Path(dir).glob("reference_annual_iter*_sizing")),
                              key=lambda p: int(p.name.split("iter")[1].split("_")[0]))
            return [Path(dir) / "reference_sizing", *iterated]

        last_design_w = None
        for sizing in sizing_runs():
            with sqlite3.connect(str(sizing / "run" / "eplusout.sql")) as con:
                rows = con.execute(
                    "select CompName, Description, Value from ComponentSizes "
                    "where CompType like 'Boiler:HotWater%' "
                    "and Description like '%Nominal Capacity%'").fetchall()
            self.assertFalse([r for r in rows if r[1].startswith("User-Specified")],
                             f"{sizing.name}: a user-specified boiler capacity "
                             f"reached a reference sizing run: {rows}")
            primary = [r[2] for r in rows
                       if "PRIMARY" in r[0].upper() and r[1].startswith("Design Size")]
            self.assertTrue(primary, f"{sizing.name}: no primary boiler design size")
            last_design_w = primary[0]

        final = next(b for b in result.reference_model.getBoilerHotWaters()
                     if "Primary" in b.nameString())
        self.assertLessEqual(last_design_w, 176_000.0,
                             "fixture precondition: a single-boiler plant")
        self.assertAlmostEqual(last_design_w, final.nominalCapacity().get(), delta=1.0,
                               msg="the final plant is staged from the last sizing run")
        self.assertFalse(any(h.get("stalled") for h in result.report["capacity_iterations"]))

    def test_bare_geometry_on_ramp(self):
        # The bare-geometry on-ramp: strip the fixture of loads AND HVAC,
        # hand the pipeline only geometry + a space-type map, and get a full
        # compliance run.
        bare = load_raw_fixture()
        for objs in (bare.getThermostatSetpointDualSetpoints(),
                     bare.getPeoples(), bare.getPeopleDefinitions(),
                     bare.getLightss(), bare.getLightsDefinitions(),
                     bare.getElectricEquipments(),
                     bare.getElectricEquipmentDefinitions(),
                     bare.getSpaceTypes()):
            for obj in list(objs):
                obj.remove()

        map_ = {s.nameString(): ["Space Function", "Office enclosed > 25 m2"]
                for s in bare.getSpaces()}
        dir = tempfile.mkdtemp(prefix="osnecb-onramp-")
        result = performance_compliance(
            bare, code="necb2020", simulate="sizing", weather=weather(),
            building=building_for(bare),
            necb_loads={"space_type_map": map_, "shw_fuel": "NaturalGas",
                        "hvac_system": "Baseboard gas boiler"},
            run_dir=dir)

        self.assertTrue(list(result.proposed_model.getPeoples()),
                        "loads applied")
        self.assertTrue(list(result.proposed_model.getLightss()),
                        "lighting applied")
        self.assertTrue(list(result.proposed_model.getWaterUseEquipments()),
                        "SHW applied")
        self.assertTrue(list(result.proposed_model.getPlantLoops()),
                        "HVAC built")
        steps = {e["step"] for e in result.audit.entries}
        for s in ("loads", "lighting", "shw", "selection"):
            self.assertIn(s, steps, "on-ramp steps in ONE audit")
        wall = next(s for s in result.reference_model.getSurfaces()
                    if s.outsideBoundaryCondition() == "Outdoors"
                    and s.surfaceType() == "Wall")
        self.assertIn("Lightweight", wall.construction().get().nameString(),
                      "reference generated from the on-ramped proposed")


if __name__ == "__main__":
    unittest.main()
