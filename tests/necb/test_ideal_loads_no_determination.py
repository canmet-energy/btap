"""Ideal Loads do not provide actual equipment or a heating fuel (#324)."""

import shutil
import unittest
from pathlib import Path

from tests.support import needs_sdk

HDD = 4000


def _built(system):
    import btap.modeling as modeling
    from btap._compat import sorted_by_name
    from tests.necb.hvac_helpers import load_fixture

    model = load_fixture()
    modeling.build_system(model, system, sorted_by_name(model.getThermalZones()))
    return model


def _run(model, *, code="necb2020", path="reference", archetypes_map=None):
    from btap.codes import compliance

    building = {
        "storeys": 2,
        "zone_types": {zone.nameString(): "office"
                       for zone in model.getThermalZones()},
        "winter_design_temp_c": -20,
    }
    if path == "eui":
        building = None
    run_dir = Path(__file__).parent / ".ideal-loads-no-determination-run"
    shutil.rmtree(run_dir, ignore_errors=True)
    try:
        return compliance.performance_compliance(
            model, code=code, simulate="none", hdd=HDD, path=path,
            archetypes_map=archetypes_map,
            building=building, run_dir=run_dir)
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


@needs_sdk
class TestIdealLoadsRefuseAnyDetermination(unittest.TestCase):
    def test_ideal_loads_with_a_recognized_heat_pump_withholds_the_verdict(self):
        import openstudio

        from btap._compat import opt
        from btap.codes import cli
        from btap.modeling.hvac import classify

        model = _built("bb-hwbb-awhp-gasbu")
        self.assertTrue(classify.heating_election_inventory(model)["plants"],
                        "the control equipment includes a recognized plant heat pump")
        zone = opt(model.getThermalZoneByName("Thermal Zone 1"))
        ideal_loads = openstudio.model.ZoneHVACIdealLoadsAirSystem(model)
        ideal_loads.setName("Unfuelled ideal loads")
        self.assertTrue(ideal_loads.addToThermalZone(zone))

        result = _run(model)

        self.assertIsNone(result.compliant)
        self.assertEqual("no_determination",
                         result.report["compliance_determination"])
        self.assertEqual(6, cli.verdict_exit(result))
        block = result.report["no_determination"]
        self.assertEqual("Ideal Loads cannot establish actual heating equipment or fuel",
                         block["reason"])
        self.assertEqual("AHJ-31", block["ahj"])
        self.assertEqual("D-52 D-115", block["ruling"])
        self.assertIn("model the actual heating and/or cooling equipment and fuel",
                      block["what_would_fix_it"])
        self.assertIn("DistrictHeatingWater meter label is not evidence",
                      block["what_would_fix_it"])
        self.assertIn("a boiler is not a stand-in",
                      block["what_would_fix_it"])
        self.assertEqual(
            ["Unfuelled ideal loads"],
            block["detail"]["systems"])
        warnings = [entry for entry in result.audit.warnings
                    if entry.get("ruling") == "D-52 D-115"]
        self.assertEqual(1, len(warnings))
        self.assertIn("DistrictHeatingWater meter label does not establish",
                      warnings[0]["action"])

    def test_ideal_loads_cause_clears_a_completed_boolean_verdict(self):
        from types import SimpleNamespace

        from btap.audit import AuditLog
        from btap.codes import cli
        from btap.codes.necb import path as necb_path

        run = SimpleNamespace(
            compliant=True,
            report={"compliance_determination": "conditional",
                    "compliance_determination_reason": {"ahj_ids": ["AHJ-1"]}},
            audit=AuditLog(),
            state={},
        )
        necb_path.record_target_not_established(run, {
            "reason": "ideal_loads_not_supported",
            "systems": ["Unfuelled ideal loads"],
            "component_type": "OS_ZoneHVAC_IdealLoadsAirSystem",
        })
        necb_path._refuse_determination(
            run, run.state["target_not_established"], "necb2020")

        self.assertIsNone(run.compliant)
        self.assertEqual("no_determination",
                         run.report["compliance_determination"])
        self.assertNotIn("compliance_determination_reason", run.report)
        self.assertEqual(6, cli.verdict_exit(run))

    def test_ideal_loads_also_withholds_the_archetype_eui_path(self):
        import openstudio

        from btap._compat import opt
        from btap.codes import cli
        from tests.necb.support import proposed_with_hvac

        model = proposed_with_hvac()
        zone = opt(model.getThermalZoneByName("Thermal Zone 1"))
        ideal_loads = openstudio.model.ZoneHVACIdealLoadsAirSystem(model)
        ideal_loads.setName("Unfuelled ideal loads")
        self.assertTrue(ideal_loads.addToThermalZone(zone))

        result = _run(
            model, code="necb2025", path="eui",
            archetypes_map={"Office": "all"})

        self.assertIsNone(result.compliant)
        self.assertEqual("no_determination",
                         result.report["compliance_determination"])
        self.assertEqual("Ideal Loads cannot establish actual heating equipment or fuel",
                         result.report["no_determination"]["reason"])
        self.assertEqual(6, cli.verdict_exit(result))

    def test_actual_district_heating_plant_is_not_ideal_loads(self):
        model = _built("doas-fc4-elec-district-districtchw")
        self.assertTrue(model.getDistrictHeatingWaters(),
                        "the proposed model has real district-water plant equipment")
        self.assertFalse(model.getZoneHVACIdealLoadsAirSystems())

        result = _run(model)

        causes = result.report.get("no_determination", {}).get("causes", [])
        self.assertNotIn(
            "Ideal Loads cannot establish actual heating equipment or fuel",
            {cause["reason"] for cause in causes})
        self.assertTrue(result.proposed_model.getDistrictHeatingWaters(),
                        "the real district connection remains in the proposed model")


if __name__ == "__main__":
    unittest.main()
