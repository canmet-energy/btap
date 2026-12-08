"""A recipe written from a btap-built model rebuilds it (#237).

Four defects stopped that round trip, each silent or misleading:

- a RESOLVED HVAC group — the identified system, not a guess, and what every
  model built with btap's own builder produces — was neither built nor
  listed; only `accept_candidates` candidates were ever built;
- thermostats were applied AFTER HVAC, and the builder refuses zones without
  one, so on a fresh target the HVAC was refused for lack of the thermostats
  it was about to receive;
- a recipe carries densities, not schedules, so on a target with no schedules
  the loads landed unscheduled and EnergyPlus refused them — unnamed;
- what was skipped or refused was in the RETURN value only, with zero audit
  warnings.
"""

from __future__ import annotations

import unittest

from tests.support import needs_sdk

SYSTEM = "psz-gas-perzone"


def _geometry(*, loads=True):
    from btap import modeling
    from btap.codes.necb import loads as necb_loads
    model = modeling.create(shape="rectangle", length=20.0, width=10.0, storeys=1)
    necb_loads.assign_space_types(
        model, {s.nameString(): ["Space Function", "Office enclosed > 25 m2"]
                for s in model.getSpaces()}, code="necb2020")
    modeling.seed_constructions(model)
    if loads:
        necb_loads.apply_loads(model, code="necb2020")
    return model


def _recipe():
    from btap import modeling, stock
    source = _geometry()
    modeling.build_system(source, SYSTEM, list(source.getThermalZones()))
    recipe = stock.write_recipe(source)
    groups = recipe["hvac"]["zone_groups"]
    assert groups and all(g["resolved"] for g in groups), groups
    return recipe


@needs_sdk
class TestRoundTrip(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.recipe = _recipe()

    def test_an_identified_system_is_built_on_a_fresh_target(self):
        from btap import stock
        from btap.audit import AuditLog
        target, audit = _geometry(loads=False), AuditLog()
        self.assertEqual(0, sum(not z.thermostatSetpointDualSetpoint().empty()
                                for z in target.getThermalZones()))
        account = stock.build_from_recipe(self.recipe, target, audit=audit)
        self.assertEqual([], account["refused"])
        self.assertIn(f"HVAC {SYSTEM!r} (IDENTIFIED) on 10 zone(s)", account["applied"])
        self.assertEqual(10, len(target.getAirLoopHVACs()))
        self.assertTrue(any(e["action"] == "HVAC built from the identified catalogue system"
                            and e["level"] == "decision" for e in audit.entries))

    def test_a_schema_one_recipe_still_decodes(self):
        from btap import stock

        recipe = dict(self.recipe, schema=1)
        target = _geometry(loads=False)
        account = stock.build_from_recipe(recipe, target)
        self.assertEqual([], account["refused"])
        self.assertEqual(10, len(target.getAirLoopHVACs()))

    def test_an_identified_system_whose_zones_are_absent_is_refused(self):
        import openstudio

        from btap import stock
        account = stock.build_from_recipe(self.recipe, openstudio.model.Model())
        self.assertEqual(1, len(account["refused"]))
        self.assertIn("none of its 10 zone(s) exist", account["refused"][0])

    def test_unscheduled_loads_are_named_and_warned(self):
        from btap import stock
        from btap.audit import AuditLog
        target, audit = _geometry(loads=False), AuditLog()
        account = stock.build_from_recipe(self.recipe, target, audit=audit)
        named = [s for s in account["skipped"] if "has NO schedule" in s]
        self.assertEqual({"People", "ElectricEquipment"},
                         {s.split(": ")[1].split(" has")[0] for s in named})
        self.assertTrue(any("SKIPPED" in w["action"] for w in audit.warnings))

    def test_a_target_with_schedules_flags_nothing(self):
        from btap import stock
        from btap.audit import AuditLog
        target, audit = _geometry(), AuditLog()
        account = stock.build_from_recipe(self.recipe, target, audit=audit)
        self.assertEqual([], [s for s in account["skipped"] if "has NO schedule" in s])


def _census(model):
    return {"air_loops": len(model.getAirLoopHVACs()),
            "dx_coils": len(model.getCoilCoolingDXSingleSpeeds()),
            "gas_coils": len(model.getCoilHeatingGass()),
            "electric_baseboards": len(model.getZoneHVACBaseboardConvectiveElectrics())}


def _forget_build_records(model):
    """What a model built before loops carried a build record looks like."""
    from btap.modeling.hvac import build_record
    for loop in model.getAirLoopHVACs():
        loop.additionalProperties().resetFeature(build_record.FEATURE)


@needs_sdk
class TestARecipeRebuildsWhatWasBuilt(unittest.TestCase):
    """#240: a composite came back as the part its loops are named after, and
    a call's `config` was dropped — each with nothing refused."""

    def round_trip(self, build, forget=False):
        from btap import stock
        from btap._compat import sorted_by_name
        from btap.audit import AuditLog
        source = _geometry()
        build(source, sorted_by_name(source.getThermalZones()))
        if forget:
            _forget_build_records(source)
        recipe = stock.write_recipe(source)
        target, audit = _geometry(), AuditLog()
        account = stock.build_from_recipe(recipe, target, audit=audit)
        return source, recipe, target, account, audit

    def test_a_composite_is_rebuilt_as_the_composite(self):
        from btap import modeling
        source, recipe, target, account, _ = self.round_trip(
            lambda m, zones: modeling.build_system(m, "splitac-dx-elecbb-nooa", zones))
        [group] = recipe["hvac"]["zone_groups"]
        self.assertEqual("splitac-dx-elecbb-nooa", group["system"])
        self.assertEqual("build record", group["identified_by"])
        self.assertEqual([], account["refused"])
        self.assertEqual(_census(source), _census(target))
        self.assertEqual(10, _census(target)["electric_baseboards"])

    def test_the_callers_config_is_rebuilt(self):
        from btap import modeling
        source, recipe, target, account, _ = self.round_trip(
            lambda m, zones: modeling.build_system(m, "psz-gas-hwbb-gasboiler", zones,
                                                   config={"per_zone": True}))
        [group] = recipe["hvac"]["zone_groups"]
        self.assertEqual({"per_zone": True}, group["config"])
        self.assertEqual([], account["refused"])
        self.assertEqual(10, len(target.getAirLoopHVACs()))

    def test_two_calls_stay_two_systems(self):
        from btap import modeling

        def build(m, zones):
            modeling.build_system(m, "psz-gas-hwbb-gasboiler", zones[:4])
            modeling.build_system(m, "psz-gas-hwbb-gasboiler", zones[4:])

        _, recipe, target, account, _ = self.round_trip(build)
        self.assertEqual(2, len(recipe["hvac"]["zone_groups"]))
        self.assertEqual([], account["refused"])
        self.assertEqual(sorted([4, 6]), sorted(len(loop.thermalZones())
                                                for loop in target.getAirLoopHVACs()))

    def test_zones_the_target_lacks_are_reported(self):
        from btap import modeling, stock
        source = _geometry()
        modeling.build_system(source, SYSTEM, list(source.getThermalZones()))
        recipe = stock.write_recipe(source)
        target = _geometry()
        gone = sorted(z.nameString() for z in target.getThermalZones())[0]
        target.getThermalZoneByName(gone).get().remove()
        account = stock.build_from_recipe(recipe, target)
        self.assertEqual([], account["refused"])
        [note] = [s for s in account["skipped"] if s.startswith(f"HVAC {SYSTEM!r}")]
        self.assertIn("1 of its 10 zone(s) are absent", note)
        self.assertIn(gone, note)

    def test_a_part_identified_by_name_only_is_refused(self):
        from btap import modeling
        _, recipe, target, account, audit = self.round_trip(
            lambda m, zones: modeling.build_system(m, "splitac-dx-elecbb-nooa", zones),
            forget=True)
        [group] = recipe["hvac"]["zone_groups"]
        self.assertEqual(("furnace-gas", "air loop name"),
                         (group["system"], group["identified_by"]))
        [refusal] = account["refused"]
        self.assertIn("splitac-dx-elecbb-nooa", refusal)
        self.assertEqual(0, len(target.getCoilHeatingGass()))

    def test_a_dropped_override_identified_by_name_only_is_refused(self):
        from btap import modeling
        _, _, target, account, _ = self.round_trip(
            lambda m, zones: modeling.build_system(m, "psz-gas-hwbb-gasboiler", zones,
                                                   config={"per_zone": True}),
            forget=True)
        [refusal] = account["refused"]
        self.assertIn("the source had 10 air loop(s)", refusal)
        self.assertEqual(0, len(target.getAirLoopHVACs()))

    def test_a_name_only_build_that_matches_is_built_and_warned(self):
        from btap import modeling
        _, _, target, account, audit = self.round_trip(
            lambda m, zones: modeling.build_system(m, SYSTEM, zones), forget=True)
        self.assertEqual([], account["refused"])
        self.assertIn(f"HVAC {SYSTEM!r} (IDENTIFIED BY LOOP NAME ONLY) on 10 zone(s)",
                      account["applied"])
        self.assertEqual(10, len(target.getAirLoopHVACs()))
        self.assertTrue(any("NAME only" in w["action"] for w in audit.warnings))


@needs_sdk
class TestStockPSZTerminalFirstReconstruction(unittest.TestCase):

    def recipe(self, group):
        from btap.stock.writer import SCHEMA
        return {'schema': SCHEMA, 'hvac': {'zone_groups': [group]}}

    def all_zone_names(self, model):
        from btap._compat import sorted_by_name
        return [zone.nameString() for zone in sorted_by_name(model.getThermalZones())]

    def assert_terminal_first(self, model):
        for zone in model.getThermalZones():
            order = zone.equipmentInHeatingOrder()
            kinds = [item.iddObjectType().valueName() for item in order]
            self.assertEqual(2, len(kinds), zone.nameString())
            self.assertIn('AirTerminal', kinds[0], zone.nameString())
            self.assertIn('Baseboard', kinds[1], zone.nameString())

    def test_accepted_candidate_opts_in_and_records_the_config(self):
        from btap import stock
        from btap.audit import AuditLog
        from btap.modeling.hvac import build_record

        target, audit = _geometry(), AuditLog()
        group = {'resolved': False, 'zones': self.all_zone_names(target),
                 'candidates': [{'system': 'psz-gas-elecbb', 'score': 8.0,
                                 'family': 'psz', 'origin': 'catalogue'}]}
        account = stock.build_from_recipe(
            self.recipe(group), target, accept_candidates=True, audit=audit)
        self.assertEqual([], account['refused'])
        self.assert_terminal_first(target)
        [loop] = target.getAirLoopHVACs()
        self.assertEqual({'terminal_first': True},
                         build_record.read(loop)['config'])
        [entry] = [item for item in audit.warnings
                   if 'CANDIDATE' in item['action']]
        self.assertEqual({'terminal_first': True}, entry['inputs']['config'])

    def test_eligible_name_only_reconstruction_opts_in_and_audits_it(self):
        from btap import stock
        from btap.audit import AuditLog
        from btap.modeling.hvac import build_record

        target, audit = _geometry(), AuditLog()
        group = {'resolved': True, 'system': 'psz-gas-elecbb',
                 'identified_by': 'air loop name',
                 'zones': self.all_zone_names(target),
                 'air_loops': ['legacy shared PSZ']}
        account = stock.build_from_recipe(self.recipe(group), target, audit=audit)
        self.assertEqual([], account['refused'])
        self.assert_terminal_first(target)
        [loop] = target.getAirLoopHVACs()
        self.assertEqual({'terminal_first': True},
                         build_record.read(loop)['config'])
        [entry] = [item for item in audit.warnings
                   if 'NAME only' in item['action']]
        self.assertEqual({'terminal_first': True}, entry['inputs']['config'])

    def test_recorded_config_false_and_legacy_absence_are_replayed_exactly(self):
        from btap import stock
        from btap.audit import AuditLog
        from btap.modeling.hvac import build_record

        for config in ({}, {'terminal_first': False}):
            with self.subTest(config=config):
                target, audit = _geometry(), AuditLog()
                group = {'resolved': True, 'system': 'psz-gas-elecbb',
                         'identified_by': 'build record',
                         'zones': self.all_zone_names(target),
                         'config': config}
                account = stock.build_from_recipe(
                    self.recipe(group), target, audit=audit)
                self.assertEqual([], account['refused'])
                [loop] = target.getAirLoopHVACs()
                self.assertEqual(config, build_record.read(loop)['config'])
                for zone in target.getThermalZones():
                    first = zone.equipmentInHeatingOrder()[0]
                    self.assertIn('Baseboard', first.iddObjectType().valueName())
                [entry] = [item for item in audit.entries
                           if item['action'] ==
                           'HVAC built from the identified catalogue system']
                self.assertEqual(config or None, entry['inputs']['config'])


if __name__ == "__main__":
    unittest.main()
