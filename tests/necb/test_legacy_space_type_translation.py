import tempfile
import unittest
from pathlib import Path

from btap.audit import AuditLog
from btap.codes import cli, resolve
from btap.codes.compliance import PreflightError
from btap.codes.necb import loads
from btap.codes.necb.loads import legacy_translation


class OptionalValue:
    def __init__(self, value):
        self.value = value

    def is_initialized(self):
        return self.value is not None

    def get(self):
        return self.value


class FakeZone:
    def __init__(self, name, conditioned=False):
        self.name = name
        self.conditioned = conditioned

    def nameString(self):
        return self.name

    def thermostatSetpointDualSetpoint(self):
        return OptionalValue(object() if self.conditioned else None)

    def equipment(self):
        return []

    def airLoopHVACs(self):
        return []


class FakeSpaceType:
    def __init__(self, building_type, space_type, name="legacy"):
        self.building_type = building_type
        self.space_type = space_type
        self.name = name
        self.associated_spaces = []
        self.schedule_set = None

    def nameString(self):
        return self.name

    def standardsBuildingType(self):
        return OptionalValue(self.building_type)

    def standardsSpaceType(self):
        return OptionalValue(self.space_type)

    def defaultScheduleSet(self):
        return OptionalValue(self.schedule_set)

    def spaces(self):
        return self.associated_spaces

    def lights(self):
        return []

    def setStandardsBuildingType(self, value):
        self.building_type = value
        return True

    def setStandardsSpaceType(self, value):
        self.space_type = value
        return True

    def setName(self, value):
        self.name = value
        return True

    def setDefaultScheduleSet(self, value):
        self.schedule_set = value
        return True

    def clone(self, model):
        clone = FakeSpaceType(self.building_type, self.space_type, self.name)
        clone.schedule_set = self.schedule_set
        model.space_types.append(clone)
        return clone

    def to_SpaceType(self):
        return OptionalValue(self)


class FakeSpace:
    def __init__(self, name, space_type, area, zone=None):
        self.name = name
        self.space_type = space_type
        self.area = area
        self.zone = zone
        self.lighting = []

    def nameString(self):
        return self.name

    def spaceType(self):
        return OptionalValue(self.space_type)

    def partofTotalFloorArea(self):
        return True

    def floorArea(self):
        return self.area

    def thermalZone(self):
        return OptionalValue(self.zone)

    def lights(self):
        return self.lighting

    def setSpaceType(self, space_type):
        self.space_type.associated_spaces.remove(self)
        self.space_type = space_type
        space_type.associated_spaces.append(self)
        return True


class FakeModel:
    def __init__(self, spaces, zones=()):
        self.spaces = spaces
        self.space_types = list({space.space_type for space in spaces})
        self.zones = list(zones)
        for space in spaces:
            space.space_type.associated_spaces.append(space)
        for space_type in self.space_types:
            space_type.model = self

    def getSpaces(self):
        return self.spaces

    def getSpaceTypes(self):
        return self.space_types

    def getThermalZones(self):
        return self.zones


class TestLegacySpaceTypeTranslation(unittest.TestCase):
    def setUp(self):
        self.ruleset = resolve("necb2020")

    def translate(self, model, building=None):
        return legacy_translation.translate(
            model, self.ruleset, building or {}, AuditLog())

    def test_legacy_office_maps_by_each_space_area(self):
        space_type = FakeSpaceType("Space Function", "Office - enclosed")
        model = FakeModel([FakeSpace("Office 1", space_type, 70.0)])

        self.translate(model)

        self.assertEqual("Office enclosed > 25 m2", space_type.space_type)

    def test_shared_office_type_splits_at_25_m2_in_both_editions(self):
        for code in ("necb2020", "necb2025"):
            with self.subTest(code=code):
                space_type = FakeSpaceType(
                    "Space Function", "Office - enclosed")
                spaces = {
                    "Small office": FakeSpace("Small office", space_type, 20.0),
                    "Boundary office": FakeSpace(
                        "Boundary office", space_type, 25.0),
                    "Large office": FakeSpace("Large office", space_type, 30.0),
                }
                model = FakeModel(list(spaces.values()))

                legacy_translation.translate(
                    model, resolve(code), {}, AuditLog())

                self.assertEqual(
                    "Office enclosed <= 25 m2",
                    spaces["Small office"].space_type.space_type)
                self.assertIs(
                    spaces["Small office"].space_type,
                    spaces["Boundary office"].space_type)
                self.assertEqual(
                    "Office enclosed > 25 m2",
                    spaces["Large office"].space_type.space_type)
                self.assertIsNot(
                    spaces["Small office"].space_type,
                    spaces["Large office"].space_type)
                self.assertEqual(2, len(model.getSpaceTypes()))

    def test_invalid_office_area_refuses_without_splitting(self):
        space_type = FakeSpaceType("Space Function", "Office - enclosed")
        model = FakeModel([
            FakeSpace("Invalid office", space_type, 0.0),
            FakeSpace("Large office", space_type, 30.0),
        ])

        with self.assertRaisesRegex(PreflightError, "not finite and positive"):
            self.translate(model)

        self.assertEqual("Office - enclosed", space_type.space_type)
        self.assertTrue(all(
            space.space_type is space_type for space in model.getSpaces()))
        self.assertEqual(1, len(model.getSpaceTypes()))

    def test_working_copy_split_preserves_default_lighting_schedule(self):
        from unittest.mock import patch

        import openstudio

        from btap._compat import opt
        from btap.codes import pipeline
        from btap.codes.compliance import _load_model
        from btap.codes.necb import path

        model = openstudio.model.Model()
        space_type = openstudio.model.SpaceType(model)
        space_type.setName("Shared office")
        space_type.setStandardsBuildingType("Space Function")
        space_type.setStandardsSpaceType("Office - enclosed")
        schedule = openstudio.model.ScheduleConstant(model)
        schedule.setName("Shared office lighting schedule")
        schedule.setValue(0.5)
        schedule_set = openstudio.model.DefaultScheduleSet(model)
        schedule_set.setName("Shared office schedules")
        schedule_set.setLightingSchedule(schedule)
        space_type.setDefaultScheduleSet(schedule_set)

        definition = openstudio.model.LightsDefinition(model)
        definition.setWattsperSpaceFloorArea(10.0)
        lights = openstudio.model.Lights(definition)
        lights.setName("Shared office lights")
        lights.setSpaceType(space_type)

        for name, area, offset in (
                ("Small office", 20.0, 0.0),
                ("Large office", 30.0, 10.0)):
            space = openstudio.model.Space(model)
            space.setName(name)
            space.setSpaceType(space_type)
            width = area / 5.0
            points = openstudio.Point3dVector([
                openstudio.Point3d(offset, 0.0, 0.0),
                openstudio.Point3d(offset + width, 0.0, 0.0),
                openstudio.Point3d(offset + width, 5.0, 0.0),
                openstudio.Point3d(offset, 5.0, 0.0),
            ])
            floor = openstudio.model.Surface(points, model)
            floor.setSpace(space)
            floor.setSurfaceType("Floor")

        working = _load_model(model)
        working_spaces = {
            space.nameString(): space for space in working.getSpaces()}
        working_source = opt(working_spaces["Small office"].spaceType())
        original_working_schedule = opt(
            working_source.defaultScheduleSet())

        run = pipeline._Run(
            opts={"necb_loads": {}, "building": {}, "simulate": "none",
                  "costing": False},
            proposed=working, audit=AuditLog(), ruleset=resolve("necb2020"),
            report={})
        with patch("btap.codes.necb.path.pipeline._validate_input_model"):
            path.validate(run)

        self.assertTrue(any(
            entry["level"] == "warning"
            and "split by floor area" in entry["action"]
            for entry in run.audit.entries))

        small_type = opt(working_spaces["Small office"].spaceType())
        large_type = opt(working_spaces["Large office"].spaceType())
        self.assertEqual(
            "Office enclosed <= 25 m2",
            small_type.standardsSpaceType().get())
        self.assertEqual(
            "Office enclosed > 25 m2",
            large_type.standardsSpaceType().get())
        self.assertEqual(1, len(small_type.lights()))
        self.assertEqual(1, len(large_type.lights()))

        small_schedule_set = opt(small_type.defaultScheduleSet())
        large_schedule_set = opt(large_type.defaultScheduleSet())
        self.assertNotEqual(
            str(small_schedule_set.handle()),
            str(large_schedule_set.handle()))
        self.assertEqual(
            str(original_working_schedule.handle()),
            str(small_schedule_set.handle()))
        self.assertEqual(
            "Shared office lighting schedule",
            opt(large_schedule_set.lightingSchedule()).nameString())

        original_spaces = {
            space.nameString(): space for space in model.getSpaces()}
        original_small_type = opt(
            original_spaces["Small office"].spaceType())
        original_large_type = opt(
            original_spaces["Large office"].spaceType())
        self.assertEqual(
            "Office - enclosed",
            original_small_type.standardsSpaceType().get())
        self.assertEqual(
            str(original_small_type.handle()),
            str(original_large_type.handle()))
        self.assertEqual(1, len(model.getSpaceTypes()))

    def test_ambiguous_server_room_uses_dominant_legacy_schedule_letter(self):
        office_type = FakeSpaceType("Space Function", "Office - enclosed", "office")
        server_type = FakeSpaceType("Space Function", "TBD", "server")
        model = FakeModel([
            FakeSpace("Office", office_type, 70.0),
            FakeSpace("Server", server_type, 20.0),
        ])

        self.translate(model)

        self.assertEqual("Computer/Server room-sch-A", server_type.space_type)

    def test_ambiguous_long_term_care_requires_override(self):
        space_type = FakeSpaceType("TBD", "WholeBuilding")
        model = FakeModel([FakeSpace("Long term care", space_type, 70.0)])
        destination = ["Long-term care - other", "WholeBuilding"]

        with self.assertRaisesRegex(PreflightError, "explicit override"):
            self.translate(model)
        self.assertEqual("WholeBuilding", space_type.space_type)

        self.translate(model, {"space_type_overrides": [{
            "source": ["TBD", "WholeBuilding"],
            "destination": destination,
        }]})
        self.assertEqual(destination[0], space_type.building_type)
        self.assertEqual(destination[1], space_type.space_type)

    def test_vented_food_mapping_requires_every_zone_to_be_declared(self):
        zone = FakeZone("Kitchen Zone")
        space_type = FakeSpaceType(
            "Space Function", "Food preparation - vented")
        model = FakeModel(
            [FakeSpace("Kitchen", space_type, 70.0, zone)], [zone])

        with self.assertRaisesRegex(PreflightError, "kitchen_hood_zones"):
            self.translate(model)
        self.assertEqual("Food preparation - vented", space_type.space_type)

        self.translate(model, {"kitchen_hood_zones": ["Kitchen Zone"]})
        self.assertEqual("Food preparation area", space_type.space_type)

    def test_refrigerated_warehouse_mapping_requires_zone_declaration(self):
        zone = FakeZone("Cold Storage")
        space_type = FakeSpaceType("Warehouse - refrigerated", "WholeBuilding")
        model = FakeModel(
            [FakeSpace("Warehouse", space_type, 70.0, zone)], [zone])

        with self.assertRaisesRegex(PreflightError, "refrigerated_zones"):
            self.translate(model)
        self.translate(model, {"refrigerated_zones": ["Cold Storage"]})
        self.assertEqual("Warehouse", space_type.building_type)

    def test_invalid_override_destination_is_rejected_before_mutation(self):
        space_type = FakeSpaceType("TBD", "WholeBuilding")
        model = FakeModel([FakeSpace("Long term care", space_type, 70.0)])
        with self.assertRaisesRegex(ValueError, "not in the selected NECB catalog"):
            self.translate(model, {"space_type_overrides": [{
                "source": ["TBD", "WholeBuilding"],
                "destination": ["Not a building", "Not a space"],
            }]})
        self.assertEqual("WholeBuilding", space_type.space_type)

    def test_override_file_rejects_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "overrides.json")
            path.write_text(
                '{"overrides":[{"source":["TBD","WholeBuilding"],'
                '"source":["Space Function","TBD"],'
                '"destination":["Long-term care - other","WholeBuilding"]}]}',
                encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                cli._space_type_overrides(path)

    def test_cli_marshals_translation_and_zone_options(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "overrides.json")
            path.write_text(
                '{"overrides":[{"source":["TBD","WholeBuilding"],'
                '"destination":["Long-term care - other","WholeBuilding"]}]}',
                encoding="utf-8")
            options = {
                "code": "necb2020", "run_dir": "run", "simulate": "none",
                "report_html": False, "report_options": {}, "necb_loads": {},
                "ground_model": "kiva", "model": "model.osm",
            }
            cli._collect(options, cli.build_parser().parse_args([
                "--space-type-vintage", "NECB2011",
                "--space-type-overrides", str(path),
                "--kitchen-hood-zones", "Kitchen A, Kitchen B",
            ]))

            model, kwargs = cli.compliance_kwargs(options)

        self.assertEqual("model.osm", model)
        self.assertEqual("NECB2011", kwargs["building"]["space_type_vintage"])
        self.assertEqual(
            ["Kitchen A", "Kitchen B"],
            kwargs["building"]["kitchen_hood_zones"])
        self.assertEqual(
            [[["TBD", "WholeBuilding"],
              ["Long-term care - other", "WholeBuilding"]]],
            [[item["source"], item["destination"]]
             for item in kwargs["building"]["space_type_overrides"]])

    def test_each_edition_has_a_complete_local_crosswalk(self):
        for edition in ("2020", "2025"):
            rows = loads.table(edition, "legacy_space_type_translations")
            self.assertEqual(225, len(rows))
            self.assertEqual(
                len(rows),
                len({tuple(row["source"]) for row in rows}))
            catalog = {
                (row["building_type"], row["space_type"])
                for row in loads.table(edition, "space_types")
            }
            self.assertTrue(all(
                tuple(target) in catalog
                for row in rows for target in row["targets"]))

    def test_undefined_type_is_allowed_only_when_unconditioned_and_unlit(self):
        from btap.codes.necb import path
        from btap.codes.necb.lighting.apply_lights import (
            _unmatched_space_types,
        )

        zone = FakeZone("Unconditioned")
        space_type = FakeSpaceType("Space Function", "- undefined -")
        model = FakeModel([FakeSpace("Unconditioned space", space_type, 70, zone)],
                          [zone])
        path._validate_space_types(model, self.ruleset, AuditLog())
        self.assertEqual([], _unmatched_space_types(model, self.ruleset))

        conditioned = FakeZone("Conditioned", conditioned=True)
        conditioned_type = FakeSpaceType("Space Function", "- undefined -")
        conditioned_model = FakeModel([
            FakeSpace("Conditioned space", conditioned_type, 70, conditioned)],
            [conditioned])
        with self.assertRaisesRegex(PreflightError, "pre-flight FAILED"):
            path._validate_space_types(
                conditioned_model, self.ruleset, AuditLog())

        unconditioned = FakeZone("Unconditioned with Lights")
        lit_type = FakeSpaceType("Space Function", "- undefined -")
        lit_space = FakeSpace("Lit undefined space", lit_type, 70, unconditioned)
        lit_space.lighting.append(object())
        lit_model = FakeModel([lit_space], [unconditioned])
        with self.assertRaisesRegex(PreflightError, "pre-flight FAILED"):
            path._validate_space_types(lit_model, self.ruleset, AuditLog())

    def test_eui_path_refuses_legacy_translation_options(self):
        from btap.codes import pipeline

        with self.assertRaisesRegex(ValueError, "only on the reference-building path"):
            pipeline.run(
                None, code="necb2025", path="eui",
                building={"space_type_vintage": "NECB2011"},
                run_dir="unused", simulate="none")


if __name__ == "__main__":
    unittest.main()
