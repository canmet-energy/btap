"""8.4.4.5.(5)-(12): reference photocontrol evaluation — reflectances, set-point
inheritance, placement, and the E+ comparative gate (photocontrols REDUCE
lighting energy in the reference).

Port of btap-necb/test/test_lighting_reference_daylighting.rb. The Ruby gate
skips without the openstudio CLI; here the engine skip is tests.support's
``needs_engine`` (BTAP_ENGINE_REQUIRED=1 turns it into a failure).
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from tests.necb.support import load_raw_fixture, needs_sdk
from tests.support import DDY, EPW, needs_engine

OFFICE = ["Space Function", "Office enclosed > 25 m2"]


def windowed_office_model():
    from btap.codes.necb import lighting, loads

    model = load_raw_fixture()
    map_ = {s.nameString(): list(OFFICE) for s in model.getSpaces()}
    loads.assign_space_types(model, map_, code="necb2020")
    for w in model.getSurfaces():
        if w.outsideBoundaryCondition() == "Outdoors" and w.surfaceType() == "Wall":
            w.setWindowToWallRatio(0.4)
    lighting.apply_lights(model, code="necb2020")
    return model


def add_isolated_zone_space(model, zone, space_type, name, x0, lights_name):
    import openstudio

    space = openstudio.model.Space(model)
    space.setName(name)
    space.setThermalZone(zone)
    space.setSpaceType(space_type)

    constructions = {}
    surfaces = list(space_type.model().getSurfaces())
    for surface_type in ("Floor", "RoofCeiling", "Wall"):
        candidates = [
            surface for surface in surfaces
            if surface.surfaceType() == surface_type
            and surface.construction().is_initialized()
        ]
        if candidates:
            named = min(candidates, key=lambda surface: surface.nameString())
            constructions[surface_type] = named.construction().get()
    wall_construction = constructions["Wall"]
    floor_construction = constructions.get("Floor", wall_construction)
    roof_construction = constructions.get("RoofCeiling", wall_construction)

    def add_surface(points, surface_type, construction):
        vertices = openstudio.Point3dVector([
            openstudio.Point3d(x, y, z) for x, y, z in points
        ])
        surface = openstudio.model.Surface(vertices, model)
        surface.setSpace(space)
        surface.setSurfaceType(surface_type)
        surface.setOutsideBoundaryCondition("Outdoors")
        surface.setConstruction(construction)

    x1, y0, y1, height = x0 + 10, 0, 10, 3
    add_surface([(x0, y0, 0), (x0, y1, 0), (x1, y1, 0), (x1, y0, 0)],
                "Floor", floor_construction)
    add_surface([(x0, y0, height), (x1, y0, height),
                 (x1, y1, height), (x0, y1, height)],
                "RoofCeiling", roof_construction)
    for points in (
        [(x0, y0, height), (x0, y0, 0), (x0, y1, 0), (x0, y1, height)],
        [(x1, y0, height), (x1, y1, height), (x1, y1, 0), (x1, y0, 0)],
        [(x0, y0, height), (x1, y0, height), (x1, y0, 0), (x0, y0, 0)],
        [(x0, y1, height), (x0, y1, 0), (x1, y1, 0), (x1, y1, height)],
    ):
        add_surface(points, "Wall", wall_construction)

    schedule = model.alwaysOnDiscreteSchedule()
    definition = openstudio.model.LightsDefinition(model)
    definition.setName(f"{lights_name} definition")
    definition.setLightingLevel(1000)
    lights = openstudio.model.Lights(definition)
    lights.setName(lights_name)
    lights.setSchedule(schedule)
    lights.setSpace(space)
    return space


@needs_sdk
class TestReferenceDaylighting(unittest.TestCase):
    def test_reflectances_and_setpoint_inheritance(self):
        import openstudio

        from btap._compat import sorted_by_name
        from btap._reference_daylighting import REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE
        from btap.audit import AuditLog
        from btap.codes.necb import lighting

        proposed = windowed_office_model()
        control = openstudio.model.DaylightingControl(proposed)
        control.setSpace(sorted_by_name(proposed.getSpaces())[0])
        control.setIlluminanceSetpoint(555.0)

        reference = proposed.clone(True).to_Model()
        audit = AuditLog()
        lighting.reference_daylighting(reference, code="necb2020", proposed=proposed,
                                       placement="all", audit=audit)

        # (10)(b) reflectances on interior-facing layers
        floor = next(s for s in reference.getSurfaces()
                     if s.surfaceType() == "Floor" and s.construction().is_initialized())
        inner = (floor.construction().get().to_LayeredConstruction().get()
                 .layers()[-1].to_OpaqueMaterial().get())
        self.assertAlmostEqual(0.85, inner.visibleAbsorptance(), delta=1e-6,
                               msg="floor reflectance 0.15")

        # (11)(a): the proposed control's set-point wins for its space
        marked_controls = []
        for zone in reference.getThermalZones():
            primary = zone.primaryDaylightingControl()
            if (primary.is_initialized()
                    and primary.get().additionalProperties().hasFeature(
                        REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE
                    )):
                marked_controls.append(primary.get())
        self.assertTrue(marked_controls)
        reference_controls = {item.nameString(): item
                              for item in reference.getDaylightingControls()}
        self.assertIn(control.nameString(), reference_controls)
        inherited_control = reference_controls[control.nameString()]
        self.assertAlmostEqual(555.0, inherited_control.illuminanceSetpoint(), delta=1e-6,
                               msg="proposed photocontrol set-point inherited")
        self.assertFalse(inherited_control.additionalProperties().hasFeature(
            REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE))
        self.assertFalse(control.additionalProperties().hasFeature(
            REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE))
        first_space = inherited_control.space().get()

        # (11)(b): other spaces fall back to the space-type illuminance
        other = next(c for c in reference.getDaylightingControls()
                     if c.space().is_initialized()
                     and c.space().get().nameString() != first_space.nameString())
        self.assertAlmostEqual(400.0, other.illuminanceSetpoint(), delta=1e-6)

        for sentence in ["(10)(b)", "(10)(d)", "(5)-(8)", "(12)"]:
            self.assertTrue(any(sentence in str(e.get("article")) for e in audit.entries),
                            f"sentence {sentence} audited")

    def test_necb_default_placement_flows_through(self):
        from btap.audit import AuditLog
        from btap.codes.necb import lighting

        reference = windowed_office_model()
        audit = AuditLog()
        lighting.reference_daylighting(reference, code="necb2020",
                                       placement="necb_default",
                                       office_match="legacy", audit=audit)
        # Post-#2119 legacy threshold semantics: the skylight criteria no longer
        # except a window-only space, and the >=25 m2 office exemption matches the
        # NECB2020 space-type names, so the legacy path DOES place controls.
        self.assertGreater(
            len(reference.getDaylightingControls()), 0,
            "legacy threshold semantics (as fixed by #2119): window-only spaces are no longer "
            "auto-excepted")
        self.assertTrue(any("LEGACY NECB 2011 THRESHOLD EVALUATION IN USE" in w["action"]
                            for w in audit.warnings),
                        "the 2011 rule still shouts that it is not the 2020/2025 requirement")
        self.assertFalse(any("'Office - enclosed'" in w["action"] for w in audit.warnings),
                         "the office-name-drift warning is obsolete: #2119 made the legacy "
                         "matcher a regex")

    @needs_engine
    def test_photocontrols_reduce_lighting_energy(self):
        from btap.codes.necb import lighting
        from btap.simulation.runner import attach_weather, is_clean_run, run_energyplus

        lighting_gj = {}
        for label, daylighting in [("without", False), ("with", True)]:
            model = windowed_office_model()
            if daylighting:
                lighting.reference_daylighting(model, code="necb2020", placement="all")
            for z in model.getThermalZones():
                z.setUseIdealAirLoads(True)
            with tempfile.TemporaryDirectory(prefix=f"osdl-{label}-") as dir_:
                attach_weather(model, epw=EPW, ddy=DDY)
                run_dir = run_energyplus(model, Path(dir_) / "run", sizing_only=False,
                                         run_period={"begin_month": 1, "begin_day": 1,
                                                     "end_month": 1, "end_day": 7})
                self.assertTrue(is_clean_run(run_dir), f"reference daylighting {label}")
                sql = model.sqlFile().get()
                value = sql.execAndReturnFirstDouble(
                    "SELECT SUM(Value) FROM TabularDataWithStrings WHERE "
                    "ReportName='AnnualBuildingUtilityPerformanceSummary' "
                    "AND TableName='End Uses' AND RowName='Interior Lighting' AND Units='GJ'")
                lighting_gj[label] = value.get()
                model.resetSqlFile()

        self.assertLess(lighting_gj["with"], lighting_gj["without"],
                        f"photocontrols must REDUCE lighting energy (with "
                        f"{round(lighting_gj['with'], 3)} GJ vs without "
                        f"{round(lighting_gj['without'], 3)} GJ) — the evaluation is LIVE in E+")

    @needs_engine
    def test_multi_enclosure_reference_controls_size_and_only_dim_the_target_space(self):
        import openstudio

        from btap._compat import sorted_by_name
        from btap.codes.necb import lighting
        from btap.simulation.runner import attach_weather, is_clean_run, run_energyplus

        for code in ("necb2020", "necb2025"):
            with self.subTest(code=code):
                model = windowed_office_model()
                zone = sorted_by_name(model.getThermalZones())[0]
                target = sorted_by_name(zone.spaces())[0]
                space_type = target.spaceType().get()
                add_isolated_zone_space(
                    model, zone, space_type, "Unconnected daylighting fragment",
                    80, "Unconnected fragment lights",
                )
                target_lights = openstudio.model.Lights(
                    openstudio.model.LightsDefinition(model)
                )
                target_lights.lightsDefinition().setLightingLevel(1000)
                target_lights.setName("Daylighting target lights")
                target_lights.setSchedule(model.alwaysOnDiscreteSchedule())
                target_lights.setSpace(target)

                lighting.reference_daylighting(
                    model, code=code, placement="necb2020"
                )
                control = zone.primaryDaylightingControl().get()
                control.setIlluminanceSetpoint(20)
                expected_fraction = (
                    zone.fractionofZoneControlledbyPrimaryDaylightingControl()
                    * zone.floorArea() / target.floorArea()
                )
                self.assertGreater(expected_fraction, 0.0)
                self.assertLessEqual(expected_fraction, 1.0)
                for thermal_zone in model.getThermalZones():
                    thermal_zone.setUseIdealAirLoads(True)
                for name in ("Lights Electricity Rate",
                             "Daylighting Lighting Power Multiplier"):
                    variable = openstudio.model.OutputVariable(name, model)
                    variable.setReportingFrequency("Timestep")

                with tempfile.TemporaryDirectory(
                    prefix=f"reference-daylighting-{code}-"
                ) as directory:
                    attach_weather(model, epw=EPW, ddy=DDY)
                    run_out = run_energyplus(
                        model, Path(directory) / "run", sizing_only=False,
                        run_period={"begin_month": 6, "begin_day": 14,
                                    "end_month": 6, "end_day": 20},
                    )
                    self.assertTrue(is_clean_run(run_out), code)

                    idf = (Path(directory) / "run" / "in.idf").read_text(
                        encoding="utf-8"
                    )
                    controls = list(self._idf_objects(idf, "Daylighting:Controls"))
                    zone_control = next(
                        fields for fields in controls
                        if fields[0].casefold()
                        == f"{zone.nameString()} DaylightingControls".casefold()
                    )
                    self.assertEqual(target.nameString(), zone_control[1])
                    point_index = max(
                        index for index, value in enumerate(zone_control)
                        if value == control.nameString()
                    )
                    self.assertAlmostEqual(
                        expected_fraction, float(zone_control[point_index + 1])
                    )

                    rates = self._lighting_rate_ranges(Path(run_out) / "eplusout.sql")
                    target_rates = [
                        bounds for key, bounds in rates.items()
                        if "Daylighting target lights".casefold() in key.casefold()
                    ]
                    fragment_rates = [
                        bounds for key, bounds in rates.items()
                        if "Unconnected fragment lights".casefold() in key.casefold()
                    ]
                    self.assertEqual(1, len(target_rates), rates)
                    self.assertEqual(1, len(fragment_rates), rates)
                    target_min, target_max = target_rates[0]
                    fragment_min, fragment_max = fragment_rates[0]
                    self.assertLess(target_min, target_max)
                    self.assertAlmostEqual(fragment_min, fragment_max, places=6)

    @staticmethod
    def _idf_objects(text, object_type):
        import re

        for value in re.sub(r"!.*", "", text).split(";"):
            fields = [field.strip() for field in value.split(",")]
            if fields and fields[0].casefold() == object_type.casefold():
                yield fields[1:]

    @staticmethod
    def _lighting_rate_ranges(sql_path):
        with sqlite3.connect(sql_path) as connection:
            rows = connection.execute(
                """
                SELECT d.KeyValue, MIN(r.Value), MAX(r.Value)
                FROM ReportData r
                JOIN ReportDataDictionary d USING (ReportDataDictionaryIndex)
                JOIN Time t USING (TimeIndex)
                JOIN EnvironmentPeriods e USING (EnvironmentPeriodIndex)
                WHERE d.Name = 'Lights Electricity Rate'
                  AND e.EnvironmentType = 3
                GROUP BY d.KeyValue
                """
            ).fetchall()
        return {key: (minimum, maximum) for key, minimum, maximum in rows}


if __name__ == "__main__":
    unittest.main()
