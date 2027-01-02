"""`modeling.build_system` / `replace_system`: the audit trail and the #236 single-zone warning.

#236 built a 24-zone office from nothing and handed all its zones to
"PSZ RTU Gas and DX Coils and Hot Water Baseboard" in one call. That row does
not state `per_zone`, so the builder's shared default put ONE packaged
single-zone unit over the whole building, controlled from one zone, with no
word said: 60.7 cooling unmet hours in a January week against 0.0 per zone.

The default stays (flipping it collides two canonical names — see #236); the
facade now WARNS on exactly that case and records every build in the audit.
These tests pin the case that warns, the three that must not, and the record.
"""

from __future__ import annotations

import unittest
import warnings

import btap.modeling as modeling
from btap.audit import AuditLog
from tests.support import load_fixture, needs_sdk

#: A PSZ row that does NOT state `per_zone`: shared by the builder's default.
DEFAULT_SHARED = "psz-gas-hwbb-gasboiler"
#: A PSZ row that states `per_zone: false` (legacy name "Shared PSZ with gas boiler coils ...").
EXPLICIT_SHARED = "psz-hw-hwbb-gasboiler"


def _zones(model):
    return sorted(model.getThermalZones(), key=lambda z: z.nameString())


def _build(name, zones_of=None, **kwargs):
    model = load_fixture()
    zones = (zones_of or _zones)(model)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = modeling.build_system(model, name, zones, **kwargs)
    ours = [w for w in caught if "#236" in str(w.message)]
    return result, zones, ours


@needs_sdk
class TestTheSingleZoneWarning(unittest.TestCase):

    def test_a_default_shared_row_across_several_zones_WARNS(self):
        result, zones, ours = _build(DEFAULT_SHARED)
        self.assertGreater(len(zones), 1)
        # The behaviour the warning describes is real: ONE unit for all zones.
        self.assertEqual(1, len(list(result.air_loops)))
        self.assertEqual(1, len(ours), [str(w.message) for w in ours])
        message = str(ours[0].message)
        self.assertIn(f"serves {len(zones)} zones", message)
        self.assertIn("config={'per_zone': True}", message)
        # It names the provisional control zone and both ways to settle it.
        self.assertIn(f"follows '{zones[0].nameString()}' PROVISIONALLY", message)
        self.assertIn("elect_control_zones(model)", message)
        self.assertIn("control_zone=", message)
        self.assertIs(UserWarning, ours[0].category)

    def test_a_chosen_control_zone_does_not_warn(self):
        # A shared unit on a zone the user chose is a design, like a house's
        # furnace on its main-floor thermostat — not the #236 trap.
        model = load_fixture()
        zones = _zones(model)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            modeling.build_system(model, DEFAULT_SHARED, zones, control_zone=zones[2])
        self.assertEqual([], [w for w in caught if "#236" in str(w.message)])

    def test_per_zone_config_does_not_warn_and_builds_one_unit_per_zone(self):
        result, zones, ours = _build(DEFAULT_SHARED, config={"per_zone": True})
        self.assertEqual([], ours)
        self.assertEqual(len(zones), len(list(result.air_loops)))

    def test_an_explicitly_shared_row_does_not_warn(self):
        # Its data says `per_zone: false` and its name says "Shared": the
        # caller asked for exactly what they get.
        _, _, ours = _build(EXPLICIT_SHARED)
        self.assertEqual([], ours)

    def test_one_zone_does_not_warn(self):
        _, _, ours = _build(DEFAULT_SHARED, zones_of=lambda m: _zones(m)[:1])
        self.assertEqual([], ours)


@needs_sdk
class TestTheBuildIsAudited(unittest.TestCase):

    def test_build_system_records_the_build(self):
        audit = AuditLog()
        model = load_fixture()
        zones = _zones(model)[:1]
        modeling.build_system(model, DEFAULT_SHARED, zones, audit=audit)
        built = [e for e in audit.entries
                 if e["step"] == "hvac" and e["action"] == f"built {DEFAULT_SHARED}"]
        self.assertEqual(1, len(built), audit.entries)
        self.assertEqual(1, built[0]["inputs"]["zones"])
        self.assertEqual(1, built[0]["value"]["air_loops"])
        self.assertEqual("decision", built[0]["level"])
        self.assertEqual("default", built[0]["inputs"]["performance_profile"])

    def test_a_non_default_profile_is_named_key_by_key(self):
        audit = AuditLog()
        model = load_fixture()
        modeling.build_system(
            model, DEFAULT_SHARED, _zones(model)[:1], audit=audit,
            performance_profile={"ptac_fan_pressure_rise_pa": 500.0,
                                 "vrf_rated_heating_cop": 4.0})
        (built,) = [e for e in audit.entries if e["action"] == f"built {DEFAULT_SHARED}"]
        self.assertEqual({"ptac_fan_pressure_rise_pa": 500.0},
                         built["inputs"]["performance_profile"],
                         "a key restating its default is not an override")

    def test_the_warning_lands_in_the_audit_too(self):
        audit = AuditLog()
        model = load_fixture()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            modeling.build_system(model, DEFAULT_SHARED, _zones(model), audit=audit)
        self.assertEqual(1, len([w for w in audit.warnings if "#236" in w["action"]]))

    def test_replace_system_records_a_replacement(self):
        audit = AuditLog()
        model = load_fixture()
        zones = _zones(model)[:1]
        modeling.build_system(model, DEFAULT_SHARED, zones)
        modeling.replace_system(model, EXPLICIT_SHARED, zones, audit=audit)
        (replaced,) = [e for e in audit.entries
                       if e["action"] == f"replaced with {EXPLICIT_SHARED}"]
        self.assertEqual("default", replaced["inputs"]["performance_profile"])

    def test_no_audit_is_still_accepted(self):
        model = load_fixture()
        result = modeling.build_system(model, DEFAULT_SHARED, _zones(model)[:1])
        self.assertEqual(1, len(list(result.air_loops)))


@needs_sdk
class TestAirLoopControls(unittest.TestCase):
    DOAS = "doas-vrf-ccashp-elecsupp"

    def schedule(self, model):
        import openstudio

        schedule = openstudio.model.ScheduleRuleset(model)
        day = schedule.defaultDaySchedule()
        for hour, value in ((8, 0), (18, 1), (24, 0)):
            day.addValue(openstudio.Time(0, hour, 0, 0), value)
        return schedule

    def setUp(self):
        self.model = load_fixture()
        self.zones = _zones(self.model)
        old = modeling.build_system(self.model, DEFAULT_SHARED, self.zones,
                                    control_zone="heating")
        self.old_handles = {loop.handle() for loop in old.air_loops}
        old_schedule = self.schedule(self.model)
        for loop in old.air_loops:
            self.assertTrue(loop.setAvailabilitySchedule(old_schedule))
            self.assertTrue(loop.setNightCycleControlType("CycleOnAny"))

    def assert_replaced(self, result):
        self.assertEqual(1, len(result.air_loops))
        self.assertTrue(self.old_handles.isdisjoint(loop.handle() for loop in result.air_loops))
        self.assertEqual({loop.handle() for loop in result.air_loops},
                         {loop.handle() for loop in self.model.getAirLoopHVACs()})

    def test_explicit_schedule_and_night_cycle_on_the_replacement(self):
        schedule = self.schedule(self.model)
        result = modeling.build_system(
            self.model, self.DOAS, self.zones, remove_existing=True,
            availability_schedule=schedule, night_cycle="CycleOnAny")
        self.assert_replaced(result)
        for loop in result.air_loops:
            self.assertEqual(schedule.handle(), loop.availabilitySchedule().handle())
            self.assertEqual("CycleOnAny", loop.nightCycleControlType())
            managers = [m.to_AvailabilityManagerNightCycle() for m in loop.availabilityManagers()]
            night_cycles = [m.get() for m in managers if m.is_initialized()]
            self.assertEqual(["CycleOnAny"], [m.controlType() for m in night_cycles])
            for manager in night_cycles:
                fan_schedule = manager.fanSchedule()
                self.assertTrue(fan_schedule.is_initialized())
                self.assertEqual(schedule.handle(), fan_schedule.get().handle())

    def test_scheduled_ventilation_replacement_can_stay_off_at_night(self):
        schedule = self.schedule(self.model)
        result = modeling.replace_system(
            self.model, self.DOAS, self.zones,
            availability_schedule=schedule, night_cycle="StayOff")
        self.assert_replaced(result)
        for loop in result.air_loops:
            self.assertEqual(schedule.handle(), loop.availabilitySchedule().handle())
            self.assertEqual("StayOff", loop.nightCycleControlType())
            self.assertFalse(any(m.to_AvailabilityManagerNightCycle().is_initialized()
                                 for m in loop.availabilityManagers()))

    def test_controls_apply_to_every_new_loop(self):
        schedule = self.schedule(self.model)
        result = modeling.replace_system(
            self.model, DEFAULT_SHARED, self.zones, config={"per_zone": True},
            availability_schedule=schedule, night_cycle="CycleOnAnyZoneFansOnly")
        self.assertEqual(len(self.zones), len(result.air_loops))
        for loop in result.air_loops:
            self.assertEqual(schedule.handle(), loop.availabilitySchedule().handle())
            self.assertEqual("CycleOnAnyZoneFansOnly", loop.nightCycleControlType())

    def test_replacement_without_overrides_does_not_inherit_old_controls(self):
        result = modeling.replace_system(self.model, self.DOAS, self.zones)
        self.assert_replaced(result)
        for loop in result.air_loops:
            self.assertEqual(self.model.alwaysOnDiscreteSchedule().handle(),
                             loop.availabilitySchedule().handle())
            self.assertEqual("StayOff", loop.nightCycleControlType())
            self.assertFalse(any(m.to_AvailabilityManagerNightCycle().is_initialized()
                                 for m in loop.availabilityManagers()))

    def test_invalid_controls_are_refused_before_existing_hvac_is_removed(self):
        import openstudio

        other_model = openstudio.model.Model()
        for kwargs, message in (
            ({"availability_schedule": self.schedule(other_model)}, "availability_schedule"),
            ({"availability_schedule": "not a schedule"}, "availability_schedule"),
            ({"night_cycle": "CycleOnAnything"}, "night_cycle"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    modeling.replace_system(self.model, self.DOAS, self.zones, **kwargs)
                self.assertEqual(self.old_handles,
                                 {loop.handle() for loop in self.model.getAirLoopHVACs()})

    def test_non_default_controls_are_not_covered_by_the_plant_sizing_verdict(self):
        with self.assertWarnsRegex(UserWarning, "non-default air-loop controls"):
            result = modeling.replace_system(
                self.model, DEFAULT_SHARED, self.zones, control_zone="heating",
                availability_schedule=self.schedule(self.model), hw_plant="hw-gas-boiler")
        self.assertEqual(DEFAULT_SHARED, result.catalogue_row)
        self.assertEqual("unverified", result.sizing_status)


@needs_sdk
class TestPlantAndZoneEquipmentAvailability(unittest.TestCase):

    def setUp(self):
        self.model = load_fixture()
        self.zones = _zones(self.model)

    def schedule(self):
        import openstudio

        schedule = openstudio.model.ScheduleRuleset(self.model)
        day = schedule.defaultDaySchedule()
        for hour, value in ((8, 0), (18, 1), (24, 0)):
            day.addValue(openstudio.Time(0, hour, 0, 0), value)
        return schedule

    def test_schedule_controls_apply_to_hydronic_zone_units_and_their_plant(self):
        from btap._compat import opt

        modeling.build_system(self.model, "bb-elecbb", self.zones)
        schedule = self.schedule()
        with self.assertWarnsRegex(
                UserWarning, "non-default plant-loop or zone-equipment availability controls"):
            result = modeling.replace_system(
                self.model, "bb-hwbb-gasboiler", self.zones,
                hw_plant="hw-gas-boiler",
                plant_loop_availability_schedule=schedule,
                zone_equipment_availability_schedule=schedule)

        self.assertEqual("unverified", result.sizing_status)
        baseboards = [
            opt(equipment.to_ZoneHVACBaseboardConvectiveWater())
            for zone in self.zones for equipment in zone.equipment()
        ]
        baseboards = [baseboard for baseboard in baseboards if baseboard is not None]
        self.assertEqual(len(self.zones), len(baseboards))
        for baseboard in baseboards:
            self.assertEqual(schedule.handle(), baseboard.availabilitySchedule().handle())

        self.assertTrue(result.plant_loops)
        for loop in result.plant_loops:
            managers = [
                opt(manager.to_AvailabilityManagerScheduled())
                for manager in loop.availabilityManagers()
            ]
            managers = [manager for manager in managers if manager is not None]
            self.assertEqual(1, len(managers), loop.nameString())
            self.assertEqual(schedule.handle(), managers[0].schedule().handle())

    def test_chilled_water_control_includes_its_condenser_loop(self):
        from btap._compat import opt

        schedule = self.schedule()
        result = modeling.build_system(
            self.model, "vav-hw-hwbb-gasboiler-scrollchiller", self.zones,
            plant_loop_availability_schedule=schedule)

        loop_names = {loop.nameString() for loop in result.plant_loops}
        self.assertTrue(
            {"Hot Water Loop", "Chilled Water Loop", "Condenser Water Loop"}
            <= loop_names,
            loop_names)
        for loop in result.plant_loops:
            managers = [
                opt(manager.to_AvailabilityManagerScheduled())
                for manager in loop.availabilityManagers()
            ]
            managers = [manager for manager in managers if manager is not None]
            self.assertEqual(1, len(managers), loop.nameString())
            self.assertEqual(schedule.handle(), managers[0].schedule().handle())

    def test_omitted_plant_and_zone_schedules_keep_builder_defaults(self):
        from btap._compat import opt

        result = modeling.build_system(
            self.model, "bb-hwbb-gasboiler", self.zones)
        default_schedule = self.model.alwaysOnDiscreteSchedule()
        self.assertTrue(result.plant_loops)
        for loop in result.plant_loops:
            self.assertEqual((), loop.availabilityManagers())
        baseboards = [
            opt(equipment.to_ZoneHVACBaseboardConvectiveWater())
            for zone in self.zones for equipment in zone.equipment()
        ]
        baseboards = [baseboard for baseboard in baseboards if baseboard is not None]
        self.assertEqual(len(self.zones), len(baseboards))
        for baseboard in baseboards:
            self.assertEqual(default_schedule.handle(),
                             baseboard.availabilitySchedule().handle())

    def test_replacement_without_overrides_keeps_zone_equipment_default(self):
        from btap._compat import opt

        schedule = self.schedule()
        modeling.build_system(
            self.model, "bb-hwbb-gasboiler", self.zones,
            plant_loop_availability_schedule=schedule,
            zone_equipment_availability_schedule=schedule)
        result = modeling.replace_system(self.model, "bb-elecbb", self.zones)

        baseboards = [
            opt(equipment.to_ZoneHVACBaseboardConvectiveElectric())
            for zone in self.zones for equipment in zone.equipment()
        ]
        baseboards = [baseboard for baseboard in baseboards if baseboard is not None]
        self.assertEqual(len(self.zones), len(baseboards))
        default_schedule = self.model.alwaysOnDiscreteSchedule()
        for baseboard in baseboards:
            self.assertEqual(default_schedule.handle(),
                             baseboard.availabilitySchedule().handle())
        self.assertFalse(result.plant_loops)

    def test_invalid_component_schedules_are_refused_before_teardown(self):
        import openstudio

        other_model = openstudio.model.Model()
        invalid_schedule = openstudio.model.ScheduleRuleset(other_model)
        modeling.build_system(self.model, DEFAULT_SHARED, self.zones)
        old_handles = {loop.handle() for loop in self.model.getAirLoopHVACs()}
        for kwargs, message in (
            ({"plant_loop_availability_schedule": invalid_schedule},
             "plant_loop_availability_schedule"),
            ({"zone_equipment_availability_schedule": "not a schedule"},
             "zone_equipment_availability_schedule"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    modeling.replace_system(
                        self.model, "bb-hwbb-gasboiler", self.zones, **kwargs)
                self.assertEqual(old_handles,
                                 {loop.handle() for loop in self.model.getAirLoopHVACs()})


if __name__ == "__main__":
    unittest.main()
