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

    def nameString(self):
        return self.name

    def standardsBuildingType(self):
        return OptionalValue(self.building_type)

    def standardsSpaceType(self):
        return OptionalValue(self.space_type)

    def defaultScheduleSet(self):
        return OptionalValue(None)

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


class FakeModel:
    def __init__(self, spaces, zones=()):
        self.spaces = spaces
        self.space_types = list({space.space_type for space in spaces})
        self.zones = list(zones)
        for space in spaces:
            space.space_type.associated_spaces.append(space)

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

    def test_shared_office_type_that_straddles_area_threshold_is_refused(self):
        space_type = FakeSpaceType("Space Function", "Office - enclosed")
        model = FakeModel([
            FakeSpace("Small office", space_type, 20.0),
            FakeSpace("Large office", space_type, 30.0),
        ])

        with self.assertRaisesRegex(PreflightError, "straddles"):
            self.translate(model)

        self.assertEqual("Office - enclosed", space_type.space_type)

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
