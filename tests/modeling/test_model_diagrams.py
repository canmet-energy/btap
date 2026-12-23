"""The REUSABLE diagram API consumed by host reports (e.g. btap-necb's AHJ
compliance report): modeling.model_hvac_diagrams(model) draws the same
OpenStudio-App-style loop diagrams the catalog draws, for ANY model — plus the
self-contained icon defs + CSS a host document needs. SDK-only (no CLI).
"""

import unittest

import btap.modeling as modeling
from tests.support import load_fixture, needs_sdk


@needs_sdk
class TestModelDiagrams(unittest.TestCase):
    def built_model(self):
        """Build a hydronic boiler system on the fixture so there is a real hot-water
        loop (pump -> boiler supply, baseboard demand) to diagram."""
        import openstudio

        from btap._compat import sorted_by_name

        model = load_fixture()
        for z in model.getThermalZones():
            if z.thermostatSetpointDualSetpoint().is_initialized():
                continue

            z.setThermostatSetpointDualSetpoint(
                openstudio.model.ThermostatSetpointDualSetpoint(model))
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'Baseboard gas boiler', zones)
        return model

    def test_model_hvac_diagrams_returns_loops_with_svg(self):
        bundle = modeling.model_hvac_diagrams(self.built_model())
        self.assertFalse(bundle['empty'], 'a boiler system has central loops')
        self.assertGreaterEqual(len(bundle['loops']), 1, 'at least one loop diagrammed')
        loop = bundle['loops'][0]
        self.assertTrue(loop['kind'], 'loop carries its kind')
        self.assertIsInstance(loop['label'], str)
        self.assertIn('<svg', loop['svg'], 'loop diagram is inline SVG')
        # the hot-water loop demand surfaces the served hydronic baseboards
        all_svg = ''.join(loop['svg'] for loop in bundle['loops'])
        self.assertIn('Baseboard (hydronic)', all_svg, 'demand branch lists served baseboards')
        # a boiler cell references the embedded boiler icon (resolves against icon_defs)
        self.assertIn('<use href="#icon-', all_svg, 'cells reference embedded OS App icons')

    def test_air_loop_label_names_its_served_zone(self):
        """A single-zone (PSZ) air handler's loop label names the zone it serves, so a
        host dropdown chooser can tell packaged single-zone units apart instead of
        listing several ambiguous "Air loop" entries."""
        import openstudio

        from btap._compat import sorted_by_name

        model = load_fixture()
        for z in model.getThermalZones():
            if z.thermostatSetpointDualSetpoint().is_initialized():
                continue

            z.setThermostatSetpointDualSetpoint(
                openstudio.model.ThermostatSetpointDualSetpoint(model))
        zone = sorted_by_name(model.getThermalZones())[0]
        modeling.build_system(model, 'PSZ RTU Gas and DX Coils and Hot Water Baseboard', [zone])
        bundle = modeling.model_hvac_diagrams(model)
        air = next((loop for loop in bundle['loops'] if loop['kind'] == 'air'), None)
        self.assertIsNotNone(air, 'a PSZ builds an air loop')
        self.assertRegex(air['label'], r'\AAir loop — ',
                         "single-zone air loop is labelled with its served zone, "
                         f"got {air['label']!r}")
        self.assertIn(zone.nameString(), air['label'],
                      'the label carries the served zone name')

    def test_editable_diagrams_mark_zone_equipment_controls_only_for_ui(self):
        import openstudio

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName('Editable equipment loop')
        zone = openstudio.model.ThermalZone(model)
        zone.setName('Editable equipment zone')
        self.assertTrue(loop.addBranchForZone(zone))
        equipment = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
        equipment.setName('Editable equipment baseboard')
        self.assertTrue(equipment.addToThermalZone(zone))
        empty_zone = openstudio.model.ThermalZone(model)
        empty_zone.setName('Editable empty zone')

        report = modeling.model_hvac_diagrams(model)
        report_svg = ''.join(
            [*(item['svg'] for item in report['loops']), report['zone_equipment_svg'] or '']
        )
        self.assertNotIn('data-zone-equipment-add', report_svg)
        self.assertNotIn('data-zone-equipment-remove', report_svg)

        editable = modeling.model_hvac_diagrams(model, editable=True)
        editable_svg = ''.join(
            [*(item['svg'] for item in editable['loops']), editable['zone_equipment_svg'] or '']
        )
        self.assertIn(f'data-zone-equipment-add="{zone.handle()}"', editable_svg)
        self.assertIn(f'data-zone-equipment-add="{empty_zone.handle()}"', editable_svg)
        self.assertIn(f'data-zone-equipment-remove="{equipment.handle()}"', editable_svg)

    def test_editable_air_loop_marks_zones_and_ends_with_an_add_branch(self):
        import openstudio

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        zone = openstudio.model.ThermalZone(model)
        zone.setName('Editable zone')
        self.assertTrue(loop.addBranchForZone(zone))

        report = modeling.model_hvac_diagrams(model)['loops'][0]['svg']
        for marker in ('data-add-zone-branch', 'data-remove-zone-branch', 'data-zone-handle'):
            self.assertNotIn(marker, report, 'report diagrams stay free of edit controls')

        editable = modeling.model_hvac_diagrams(model, editable=True)['loops'][0]['svg']
        handle = str(zone.handle())
        self.assertIn(f'data-zone-handle="{handle}"', editable)
        self.assertIn(f'data-remove-zone-branch="{handle}"', editable)
        self.assertEqual(editable.count('data-add-zone-branch'), 1)
        self.assertLess(editable.index('data-zone-handle'),
                        editable.index('data-add-zone-branch'),
                        'the add branch is the last demand branch')

        empty_loop = openstudio.model.AirLoopHVAC(model)
        empty_loop.setName('Z empty loop')
        loops = modeling.model_hvac_diagrams(model, editable=True)['loops']
        empty = next(item['svg'] for item in loops if 'data-zone-handle' not in item['svg'])
        self.assertIn('data-add-zone-branch', empty, 'an empty loop offers only the add branch')
        self.assertNotIn('No terminal', empty)

    def test_every_loop_component_the_sdk_can_attach_is_drawn(self):
        # Sweeps every HVACComponent class the installed SDK constructs from a
        # model alone, so a component added by a new OpenStudio version is
        # drawn (as a generic cell at worst) rather than silently dropped.
        import inspect
        import re

        import openstudio

        from btap.modeling.hvac.catalog_report import NOT_DRAWN

        model_ns = openstudio.model

        def attach(component, model, zone):
            air_loop = model_ns.AirLoopHVAC(model)
            plant = model_ns.PlantLoop(model)
            hvac = component.to_HVACComponent().get()
            for attempt in (
                lambda: component.addToNode(air_loop.supplyOutletNode()),
                lambda: plant.addSupplyBranchForComponent(hvac),
                lambda: plant.addDemandBranchForComponent(hvac),
            ):
                try:
                    if attempt():
                        return True
                except Exception:
                    continue
            return False

        checked, missing = 0, []
        for name, cls in inspect.getmembers(model_ns, inspect.isclass):
            if name.endswith('_Impl') or name.startswith('Optional'):
                continue
            try:
                if not issubclass(cls, model_ns.HVACComponent) or cls is model_ns.HVACComponent:
                    continue
                if issubclass(cls, (model_ns.ZoneHVACComponent, model_ns.ThermalZone)):
                    continue  # zone equipment is drawn per zone, not on a loop
            except TypeError:
                continue
            model = model_ns.Model()
            zone = model_ns.ThermalZone(model)
            try:
                component = cls(model)
            except Exception:
                continue  # needs constructor arguments
            idd = component.iddObjectType().valueName()
            if re.search(NOT_DRAWN + r'|Node|Connector|AirTerminal|Splitter|Mixer|Plenum', idd):
                continue
            if not attach(component, model, zone):
                continue  # only lives inside a container, which is drawn
            checked += 1
            bundle = modeling.model_hvac_diagrams(model, editable=True)
            svg = ''.join(loop['svg'] for loop in bundle['loops'])
            if f'data-component-handle="{component.handle()}"' not in svg:
                missing.append(name)
        self.assertGreater(checked, 80)
        self.assertEqual(missing, [])

    def test_outdoor_air_stream_equipment_is_drawn_in_flow_order(self):
        import re

        import openstudio

        model_ns = openstudio.model
        model = model_ns.Model()
        air_loop = model_ns.AirLoopHVAC(model)
        oa_system = model_ns.AirLoopHVACOutdoorAirSystem(
            model, model_ns.ControllerOutdoorAir(model))
        oa_system.addToNode(air_loop.supplyOutletNode())
        recovery = model_ns.HeatExchangerAirToAirSensibleAndLatent(model)
        recovery.addToNode(oa_system.outboardOANode().get())
        preheat = model_ns.CoilHeatingElectric(model)
        preheat.addToNode(oa_system.outboardOANode().get())
        relief_fan = model_ns.FanSystemModel(model)
        relief_fan.addToNode(oa_system.outboardReliefNode().get())

        svg = modeling.model_hvac_diagrams(model, editable=True)['loops'][0]['svg']
        order = re.findall(r'data-component-handle="([^"]+)"', svg)
        expected = [str(item.handle()) for item in (preheat, recovery, relief_fan, oa_system)]
        self.assertEqual([handle for handle in order if handle in expected], expected)
        self.assertIn('OA: Electric', svg)
        self.assertIn('Relief: Fan', svg)

    def test_unrecognised_unitary_container_is_drawn_with_its_type(self):
        import openstudio

        model_ns = openstudio.model
        model = model_ns.Model()
        air_loop = model_ns.AirLoopHVAC(model)
        bypass = model_ns.AirLoopHVACUnitaryHeatCoolVAVChangeoverBypass(
            model, model_ns.FanConstantVolume(model),
            model_ns.CoilCoolingDXSingleSpeed(model), model_ns.CoilHeatingElectric(model))
        self.assertTrue(bypass.addToNode(air_loop.supplyOutletNode()))
        svg = modeling.model_hvac_diagrams(model, editable=True)['loops'][0]['svg']
        self.assertIn(f'data-component-handle="{bypass.handle()}"', svg)
        self.assertIn('Air loop HVAC unitary heat cool VAV changeover bypass', svg)

    def test_plenums_and_loop_junctions_open_their_objects(self):
        import openstudio

        model_ns = openstudio.model
        model = model_ns.Model()
        air_loop = model_ns.AirLoopHVAC(model)
        zones = []
        for index in range(2):
            zone = model_ns.ThermalZone(model)
            zone.setName(f'Served {index}')
            air_loop.addBranchForZone(zone, model_ns.AirTerminalSingleDuctConstantVolumeNoReheat(
                model, model.alwaysOnDiscreteSchedule()))
            zones.append(zone)
        self.assertTrue(zones[0].setReturnPlenum(model_ns.ThermalZone(model)))
        self.assertTrue(zones[1].setSupplyPlenum(model_ns.ThermalZone(model)))
        plant = model_ns.PlantLoop(model)
        for _ in range(2):
            plant.addSupplyBranchForComponent(model_ns.BoilerHotWater(model))

        bundle = modeling.model_hvac_diagrams(model, editable=True)
        svg = ''.join(loop['svg'] for loop in bundle['loops'])
        expected = [
            air_loop.zoneSplitter(), air_loop.zoneMixer(),
            model.getAirLoopHVACSupplyPlenums()[0], model.getAirLoopHVACReturnPlenums()[0],
            plant.supplySplitter(), plant.supplyMixer(), plant.demandSplitter(), plant.demandMixer(),
        ]
        for item in expected:
            with self.subTest(item=item.iddObjectType().valueName()):
                self.assertIn(f'data-component-handle="{item.handle()}"', svg)
        # A plenum is detached through its zone, not removed as zone equipment.
        for plenum in model.getAirLoopHVACReturnPlenums():
            self.assertNotIn(f'data-zone-equipment-remove="{plenum.handle()}"', svg)

    def test_pipes_ducts_and_setpoint_managers_are_drawn(self):
        import openstudio

        model_ns = openstudio.model
        model = model_ns.Model()
        air_loop = model_ns.AirLoopHVAC(model)
        duct = model_ns.Duct(model)
        self.assertTrue(duct.addToNode(air_loop.supplyOutletNode()))
        fan = model_ns.FanConstantVolume(model, model.alwaysOnDiscreteSchedule())
        self.assertTrue(fan.addToNode(air_loop.supplyOutletNode()))
        on_fan = model_ns.SetpointManagerMixedAir(model)
        self.assertTrue(on_fan.addToNode(air_loop.supplyOutletNode()))

        plant = model_ns.PlantLoop(model)
        boiler = model_ns.BoilerHotWater(model)
        bypass = model_ns.PipeAdiabatic(model)
        self.assertTrue(plant.addSupplyBranchForComponent(boiler))
        self.assertTrue(plant.addSupplyBranchForComponent(bypass))
        coil = model_ns.CoilHeatingWater(model)
        self.assertTrue(plant.addDemandBranchForComponent(coil))
        self.assertTrue(plant.addDemandBranchForComponent(model_ns.CoilHeatingWater(model)))
        demand_inlet = model_ns.PipeAdiabatic(model)
        self.assertTrue(demand_inlet.addToNode(plant.demandInletNode()))
        # On the supply mixer's outlet, which follows no drawn cell.
        on_mixer = model_ns.SetpointManagerScheduled(
            model, model_ns.ScheduleConstant(model))
        self.assertTrue(on_mixer.addToNode(plant.supplyOutletNode()))

        bundle = modeling.model_hvac_diagrams(model, editable=True)
        svg = ''.join(loop['svg'] for loop in bundle['loops'])
        for item in (duct, bypass, demand_inlet, on_fan, on_mixer):
            with self.subTest(item=item.iddObjectType().valueName()):
                self.assertIn(f'data-component-handle="{item.handle()}"', svg)
        self.assertEqual(svg.count('class="setpoint"'), 2)

    def test_an_interactive_host_gets_many_branch_demand_collapsed(self):
        import openstudio

        model_ns = openstudio.model
        model = model_ns.Model()
        air_loop = model_ns.AirLoopHVAC(model)
        for _ in range(3):
            air_loop.addBranchForZone(model_ns.ThermalZone(model))

        [loop] = modeling.model_hvac_diagrams(model, editable=True)['loops']
        collapsed, expanded = loop['svg_collapsed'], loop['svg']
        self.assertIn('3 zones', collapsed)
        self.assertNotIn('data-zone-handle', collapsed)
        self.assertIn('data-add-zone-branch', collapsed, 'a zone can still be added')
        self.assertEqual(collapsed.count('data-diagram-toggle="expand"'), 3)
        self.assertEqual(expanded.count('data-diagram-toggle="collapse"'), 2)
        self.assertEqual(expanded.count('data-zone-handle'), 3)

        [report] = modeling.model_hvac_diagrams(model)['loops']
        self.assertNotIn('svg_collapsed', report, 'a static report draws every branch')
        self.assertNotIn('data-diagram-toggle', report['svg'])

    def test_model_hvac_diagrams_never_raises_on_empty_model(self):
        import openstudio

        bundle = modeling.model_hvac_diagrams(openstudio.model.Model())
        self.assertTrue(bundle['empty'], 'a bare model has no HVAC')
        self.assertEqual([], bundle['loops'])
        self.assertIsNone(bundle['zone_equipment_svg'])

    def test_icon_defs_are_embedded_once_and_self_contained(self):
        defs = modeling.hvac_icon_defs()
        self.assertIn('<symbol id="icon-', defs, 'icon symbols defined')
        self.assertIn('data:image/png;base64,', defs, 'icons embedded as data-URIs')
        # self-contained: no url(), no <link>/@import, no remote src/href
        self.assertNotRegex(defs, r'@import|<link')
        self.assertNotRegex(defs, r'url\(')
        self.assertNotRegex(defs, r'(src|href)\s*=\s*"https?://')

    def test_diagram_css_is_self_contained_and_sizes_svgs(self):
        from btap.modeling.hvac.catalog_report import DIAGRAM_CSS

        css = DIAGRAM_CSS
        self.assertRegex(css, r'\.diagram\s*\{[^}]*overflow-x:\s*auto', 'scroll container')
        self.assertRegex(css, r'\.diagram\s+svg\s*\{[^}]*width:\s*auto',
                         'intrinsic-size override')
        self.assertRegex(css, r'break-inside:\s*avoid', 'print-friendly')
        self.assertNotRegex(css, r'url\(|@import', 'no external references')


if __name__ == '__main__':
    unittest.main()
