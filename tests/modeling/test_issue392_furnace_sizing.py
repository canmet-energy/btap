import unittest

import openstudio

import btap.modeling as modeling
from tests.support import load_fixture, needs_sdk


def _zones(model):
    from btap._compat import sorted_by_name
    return sorted_by_name(model.getThermalZones())


@needs_sdk
class TestIssue392FurnaceSizing(unittest.TestCase):

    def test_no_outdoor_air_furnace_defaults_to_recirculating_sizing(self):
        for per_zone in (False, True):
            with self.subTest(per_zone=per_zone):
                model = load_fixture()
                zones = _zones(model)
                result = modeling.build_system(
                    model, 'furnace-gas-dx-nooa-shared', zones,
                    config={'per_zone': per_zone})

                self.assertEqual(len(zones) if per_zone else 1,
                                 len(result.air_loops))
                self.assertEqual(0, len(model.getAirLoopHVACOutdoorAirSystems()))
                for loop in result.air_loops:
                    sizing = loop.sizingSystem()
                    self.assertFalse(sizing.allOutdoorAirinCooling())
                    self.assertFalse(sizing.allOutdoorAirinHeating())

                translated = openstudio.energyplus.ForwardTranslator().translateModel(model)
                sizing_objects = translated.getObjectsByType(
                    openstudio.IddObjectType('Sizing:System'))
                self.assertEqual(len(result.air_loops), len(sizing_objects))
                for sizing in sizing_objects:
                    # These are the EnergyPlus IDD field indexes for the two
                    # all-outdoor-air sizing assumptions.
                    self.assertEqual('No', sizing.getString(11).get())
                    self.assertEqual('No', sizing.getString(12).get())

    def test_no_outdoor_air_composite_keeps_recirculating_sizing(self):
        model = load_fixture()
        zones = _zones(model)
        result = modeling.build_system(
            model, 'splitac-dx-elecbb-nooa', zones)

        self.assertEqual(0, len(model.getAirLoopHVACOutdoorAirSystems()))
        for loop in result.air_loops:
            self.assertFalse(loop.sizingSystem().allOutdoorAirinCooling())
            self.assertFalse(loop.sizingSystem().allOutdoorAirinHeating())

    def test_explicit_sizing_values_override_no_oa_defaults(self):
        for cooling, heating in ((True, False), (False, True)):
            with self.subTest(cooling=cooling, heating=heating):
                model = load_fixture()
                zones = _zones(model)
                result = modeling.build_system(
                    model, 'furnace-gas-dx-nooa-shared', zones,
                    config={'sizing': {
                        'all_outdoor_air_in_cooling': cooling,
                        'all_outdoor_air_in_heating': heating,
                    }})

                (loop,) = result.air_loops
                sizing = loop.sizingSystem()
                self.assertEqual(cooling, sizing.allOutdoorAirinCooling())
                self.assertEqual(heating, sizing.allOutdoorAirinHeating())
                self.assertEqual(0, len(model.getAirLoopHVACOutdoorAirSystems()))

    def test_no_catalogue_air_loop_WITHOUT_outdoor_air_is_sized_as_all_outdoor_air(self):
        """The SDK constructs Sizing:System as 100% outdoor air, so every
        family that builds no outdoor-air system must say otherwise; the CRAH
        did not, and sized its coil on outdoor design air (#392)."""
        import json

        from tests.support import REPO_ROOT

        rows = [r['id'] for r in json.loads(
            (REPO_ROOT / 'tests/fixtures/system_simulation_status.json')
            .read_text(encoding='utf-8'))['systems']]
        recirculating = set()
        for row_id in rows:
            model = load_fixture()
            modeling.build_system(model, row_id, _zones(model))
            for loop in model.getAirLoopHVACs():
                if loop.airLoopHVACOutdoorAirSystem().is_initialized():
                    continue
                recirculating.add(row_id)
                sizing = loop.sizingSystem()
                with self.subTest(row=row_id, loop=loop.nameString()):
                    self.assertFalse(sizing.allOutdoorAirinCooling())
                    self.assertFalse(sizing.allOutdoorAirinHeating())
        self.assertIn('crah-acscrollchiller', recirculating)

    def test_a_CRAH_sizing_block_that_names_the_flags_still_wins(self):
        model = load_fixture()
        result = modeling.build_system(
            model, 'crah-acscrollchiller', _zones(model),
            config={'sizing': {'all_outdoor_air_in_cooling': True}})
        (loop,) = result.air_loops
        self.assertTrue(loop.sizingSystem().allOutdoorAirinCooling())
        self.assertFalse(loop.sizingSystem().allOutdoorAirinHeating())

    def test_explicit_control_zone_is_preserved(self):
        model = load_fixture()
        zones = _zones(model)
        selected = zones[-1]
        modeling.build_system(
            model, 'furnace-gas-dx-nooa-shared', zones,
            control_zone=selected)

        (manager,) = model.getSetpointManagerSingleZoneReheats()
        self.assertEqual(selected.nameString(),
                         manager.controlZone().get().nameString())

    def test_full_outdoor_air_furnace_keeps_its_operating_and_sizing_flags(self):
        model = load_fixture()
        zones = _zones(model)
        result = modeling.build_system(
            model, 'hv-hw-100oa-gasboiler-shared', zones)

        self.assertTrue(model.getAirLoopHVACOutdoorAirSystems())
        for loop in result.air_loops:
            self.assertTrue(loop.sizingSystem().allOutdoorAirinCooling())
            self.assertTrue(loop.sizingSystem().allOutdoorAirinHeating())
            controller = (
                loop.airLoopHVACOutdoorAirSystem().get().getControllerOutdoorAir())
            for schedule in (
                    controller.minimumFractionofOutdoorAirSchedule(),
                    controller.maximumFractionofOutdoorAirSchedule()):
                self.assertTrue(schedule.is_initialized())
                constant = schedule.get().to_ScheduleConstant()
                self.assertTrue(constant.is_initialized())
                self.assertEqual(1.0, constant.get().value())


@needs_sdk
class TestIssue422CentralHeatingFlowRatio(unittest.TestCase):

    def test_ratio_autosized_without_a_sizing_block_value(self):
        model = load_fixture()
        result = modeling.build_system(model, 'furnace-gas', _zones(model))
        for loop in result.air_loops:
            self.assertTrue(loop.sizingSystem()
                            .isCentralHeatingMaximumSystemAirFlowRatioAutosized())

    def test_sizing_block_ratio_is_kept(self):
        model = load_fixture()
        result = modeling.build_system(model, 'pvav-hw-gasboiler', _zones(model))
        for loop in result.air_loops:
            self.assertAlmostEqual(
                0.3, loop.sizingSystem().centralHeatingMaximumSystemAirFlowRatio().get())
