"""Reference daylighting must target one enclosure, not a split thermal zone."""

import tempfile
import unittest
from pathlib import Path

import openstudio

from btap.codes.necb.lighting import reference_daylighting
from btap.simulation import Local, Remote
from btap.simulation.backends import translate_capturing_advisories
from tests.necb.test_lighting_reference_daylighting import windowed_office_model
from tests.support import needs_sdk


@needs_sdk
class TestReferenceDaylightingTranslation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _model(self, *, mark_reference=True):
        model = windowed_office_model()
        zone = min(model.getThermalZones(), key=lambda item: item.nameString())
        space = min(zone.spaces(), key=lambda item: item.nameString())

        fragment = openstudio.model.Space(model)
        fragment.setName("Unconnected daylighting fragment")
        fragment.setThermalZone(zone)
        points = openstudio.Point3dVector([
            openstudio.Point3d(80, 0, 3),
            openstudio.Point3d(80, 0, 0),
            openstudio.Point3d(90, 0, 0),
            openstudio.Point3d(90, 0, 3),
        ])
        wall = openstudio.model.Surface(points, model)
        wall.setName("Unconnected daylighting fragment wall")
        wall.setSpace(fragment)
        wall.setSurfaceType("Wall")
        wall.setOutsideBoundaryCondition("Outdoors")
        construction = next(
            surface.construction().get()
            for surface in space.surfaces()
            if surface.surfaceType() == "Wall"
            and surface.outsideBoundaryCondition() == "Outdoors"
            and surface.construction().is_initialized()
        )
        wall.setConstruction(construction)

        if mark_reference:
            reference_daylighting(model, code="necb2020", placement="all")
            control = zone.primaryDaylightingControl().get()
        else:
            control = openstudio.model.DaylightingControl(model)
            control.setName(f"{space.nameString()} daylighting control")
            control.setSpace(space)
            control.setPosition(openstudio.Point3d(1, 1, 1))
            zone.setPrimaryDaylightingControl(control)
        zone.setFractionofZoneControlledbyPrimaryDaylightingControl(0.4)

        simulation = model.getSimulationControl()
        simulation.setDoZoneSizingCalculation(True)
        simulation.setDoSystemSizingCalculation(True)
        simulation.setDoPlantSizingCalculation(True)
        model.save(openstudio.path(str(Path(self.tmp.name) / "seed.osm")), True)
        return model, zone, space, control

    @staticmethod
    def _objects(text, object_type):
        import re

        for value in re.sub(r"!.*", "", text).split(";"):
            fields = [field.strip() for field in value.split(",")]
            if fields and fields[0].casefold() == object_type.casefold():
                yield fields[1:]

    def _assert_space_scoped(self, text, zone, space, control, expected_fraction):
        controls = list(self._objects(text, "Daylighting:Controls"))
        match = next(
            fields for fields in controls
            if fields[0].casefold()
            == f"{zone.nameString()} DaylightingControls".casefold()
        )
        self.assertEqual(space.nameString(), match[1])
        point_index = max(
            index for index, value in enumerate(match)
            if value == control.nameString()
        )
        self.assertAlmostEqual(expected_fraction, float(match[point_index + 1]))

        points = list(self._objects(text, "Daylighting:ReferencePoint"))
        point = next(fields for fields in points if fields[0] == control.nameString())
        self.assertEqual(space.nameString(), point[1])

    def test_local_and_remote_translation_preserve_controlled_area(self):
        model, zone, space, control = self._model()
        expected_fraction = (
            zone.fractionofZoneControlledbyPrimaryDaylightingControl()
            * zone.floorArea() / space.floorArea()
        )
        self.assertGreater(expected_fraction, 0.0)
        self.assertLessEqual(expected_fraction, 1.0)

        for backend_name in ("local", "remote"):
            with self.subTest(backend=backend_name):
                directory = Path(self.tmp.name) / backend_name
                directory.mkdir()
                model.save(openstudio.path(str(directory / "in.osm")), True)
                if backend_name == "local":
                    with self.assertRaises(FileNotFoundError):
                        Local(energyplus="/nonexistent/energyplus").execute(directory)
                    text = (directory / "in.idf").read_text(encoding="utf-8")
                else:
                    remote = Remote(
                        endpoint="https://example.invalid",
                        api_key="x",
                        transport=_ExplodingTransport(),
                    )
                    payload, filename = remote._prepare_payload(directory)
                    self.assertEqual("in.idf", filename)
                    text = payload.decode("utf-8")

                self._assert_space_scoped(
                    text, zone, space, control, expected_fraction
                )

    def test_unmarked_model_keeps_the_existing_zone_target(self):
        model, zone, space, _ = self._model(mark_reference=False)
        workspace, _ = translate_capturing_advisories(model)
        daylight_controls = list(workspace.getObjectsByType(
            openstudio.IddObjectType("Daylighting:Controls")
        ))
        zone_control = next(
            obj for obj in daylight_controls
            if obj.nameString().casefold()
            == f"{zone.nameString()} DaylightingControls".casefold()
        )
        self.assertEqual(zone.nameString(), zone_control.getString(1).get())
        self.assertNotEqual(zone.nameString(), space.nameString())


class _ExplodingTransport:
    def _boom(self, name):
        raise AssertionError(f"transport.{name} was called")

    def post_json(self, *args, **kwargs):
        self._boom("post_json")

    def put_bytes(self, *args, **kwargs):
        self._boom("put_bytes")

    def get_json(self, *args, **kwargs):
        self._boom("get_json")

    def get_bytes(self, *args, **kwargs):
        self._boom("get_bytes")


if __name__ == "__main__":
    unittest.main()
