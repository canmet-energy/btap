"""The 8.4.x.13.(2)(g) auxiliary-fuel election sees a HOT-WATER heat pump (#244).

`classify.heating_election_inventory` recognised only DX air-loop coils and
zonal heat-pump coils as `hp`. On a heat-pump hot-water plant every terminal
read as `aux` with the plant's fuels joined, so `prepare_annual` saw no heat
pump, requested nothing, and an ANNUAL run's audit said "no proposed annual
data (simulate: :sizing/:none ...)" for every block (measured on a
`bb-hwbb-awhp-gasbu` proposed, 2026-11-27). Now the inventory names the
plant, and the umbrella splits each terminal's delivered heat by the plant's
own measured heat-pump / boiler split.
"""

from __future__ import annotations

import unittest
from unittest import mock

from tests.support import needs_sdk


def _built(system):
    from btap import modeling
    from btap._compat import sorted_by_name
    from tests.support import load_fixture
    model = load_fixture()
    modeling.build_system(model, system, sorted_by_name(model.getThermalZones()))
    return model


@needs_sdk
class TestTheInventory(unittest.TestCase):

    def test_hot_water_terminals_on_a_heat_pump_plant_name_it(self):
        from btap.modeling.hvac import classify
        inv = classify.heating_election_inventory(_built('vav-hw-hwbb-awhp-gasbu-scrollchiller'))
        self.assertEqual(['Heat Pump Hot Water Loop'], list(inv['plants']))
        self.assertEqual([{'name': 'Backup Boiler', 'fuel': 'NaturalGas'}],
                         inv['plants']['Heat Pump Hot Water Loop']['aux'])
        zone_entries = [e for es in inv['zones'].values() for e in es]
        loop_aux = [a for e in inv['loops'].values() for a in e['aux']]
        self.assertTrue(zone_entries and loop_aux)
        for e in zone_entries + loop_aux:
            self.assertEqual('Heat Pump Hot Water Loop', e.get('plant'), e)

    def test_a_boiler_plant_is_not_one(self):
        from btap.modeling.hvac import classify
        inv = classify.heating_election_inventory(_built('vav-hw-hwbb-gasboiler-scrollchiller'))
        self.assertEqual({}, inv['plants'])
        self.assertFalse(any('plant' in e for es in inv['zones'].values() for e in es))


@needs_sdk
class TestTheSplit(unittest.TestCase):
    """The arithmetic, with the run-period sums controlled (no simulation)."""

    def run_split(self, system, sums):
        from btap.audit import AuditLog
        from btap.codes.necb import path
        from btap.modeling.hvac import classify
        model = _built(system)
        inv = classify.heating_election_inventory(model)
        with mock.patch.object(path.runner, 'run_period_sums',
                               side_effect=lambda _m, variable: sums.get(variable, {})):
            return inv, path._heating_election_data(model, inv, AuditLog())

    def test_each_terminal_is_split_by_the_plants_own_shares(self):
        from btap.modeling.hvac import classify
        inv = classify.heating_election_inventory(_built('bb-hwbb-awhp-gasbu'))
        names = [e['name'].upper() for es in inv['zones'].values() for e in es]
        sums = {classify.BASEBOARD_VARIABLE: {n: 10e9 for n in names},          # 10 GJ each
                classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 30e9},
                classify.BOILER_VARIABLE: {'BACKUP BOILER': 10e9}}           # 75% / 25%
        _, data = self.run_split('bb-hwbb-awhp-gasbu', sums)
        for zone, entries in data['zones'].items():
            with self.subTest(zone=zone):
                by_role = {(e['role'], e['fuel']): e['j'] for e in entries}
                self.assertEqual({('hp', 'Electricity'), ('aux', 'NaturalGas')}, set(by_role))
                self.assertAlmostEqual(7.5e9, by_role[('hp', 'Electricity')])
                self.assertAlmostEqual(2.5e9, by_role[('aux', 'NaturalGas')])

    def test_an_air_loop_coil_on_the_plant_adds_to_the_loop_heat_pump(self):
        from btap.modeling.hvac import classify
        inv = classify.heating_election_inventory(_built('vav-hw-hwbb-awhp-gasbu-scrollchiller'))
        loop_coils = [a['name'].upper() for e in inv['loops'].values() for a in e['aux']]
        sums = {classify.COIL_VARIABLE: {n: 8e9 for n in loop_coils},
                classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 1e9},
                classify.BOILER_VARIABLE: {'BACKUP BOILER': 1e9}}            # 50% / 50%
        _, data = self.run_split('vav-hw-hwbb-awhp-gasbu-scrollchiller', sums)
        loop = next(iter(data['loops'].values()))
        self.assertAlmostEqual(4e9 * len(loop_coils), loop['hp_j'])
        self.assertEqual([('NaturalGas', 4e9)] * len(loop_coils),
                         [(a['fuel'], a['j']) for a in loop['aux']])

    def test_a_plant_that_delivered_nothing_is_left_unsplit(self):
        from btap.modeling.hvac import classify
        _, data = self.run_split('bb-hwbb-awhp-gasbu', {classify.BASEBOARD_VARIABLE: {}})
        for entries in data['zones'].values():
            self.assertEqual(['aux'], [e['role'] for e in entries])


@needs_sdk
class TestTheElectionPoolsThePlantsBlocks(unittest.TestCase):
    """(g)(i): "the thermal blocks ... served by that heat pump" — ALL of them.
    Fable's case: one air-to-water plant on five blocks plus an electric
    baseboard in Zone 1. Per block, Zones 2-5 elected gas at a 40% share; pooled
    over the plant's five blocks the share is 25%, under the 33% proviso, so
    the clause elects nothing and the structural proxy decides."""

    def selection(self, sums):
        import openstudio

        from btap._compat import sorted_by_name
        from btap.audit import AuditLog
        from btap.codes.necb import hvac, path
        from btap.modeling.hvac import classify
        model = _built('bb-hwbb-awhp-gasbu')
        zone1 = sorted_by_name(model.getThermalZones())[0]
        extra = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
        extra.setName('Zone 1 Electric Baseboard')
        extra.addToThermalZone(zone1)
        inv = classify.heating_election_inventory(model)
        with mock.patch.object(path.runner, 'run_period_sums',
                               side_effect=lambda _m, variable: sums(inv).get(variable, {})):
            data = path._heating_election_data(model, inv, AuditLog())
        audit = AuditLog()
        hvac.reference_hvac(model, code='necb2020', audit=audit, proposed_annual=data)
        return data, audit

    @staticmethod
    def mixed(inv):
        from btap.modeling.hvac import classify
        water = [e['name'].upper() for es in inv['zones'].values() for e in es if e.get('plant')]
        return {classify.BASEBOARD_VARIABLE: {**{n: 10e9 for n in water},
                                              'ZONE 1 ELECTRIC BASEBOARD': 30e9},
                classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 4e9},
                classify.BOILER_VARIABLE: {'BACKUP BOILER': 6e9}}          # 40% / 60%

    def test_the_plant_names_all_five_blocks(self):
        data, _ = self.selection(self.mixed)
        self.assertEqual(5, len(data['plant_members']['Heat Pump Hot Water Loop']['zones']))

    def test_pooled_below_the_proviso_no_block_elects(self):
        _, audit = self.selection(self.mixed)
        elected = [e for e in audit.entries if 'ELECTED' in e['action']]
        refused = [e for e in audit.entries if 'NOT above' in e['action']]
        self.assertEqual([], elected, 'no block may elect: the pooled share is 25%')
        self.assertEqual(1, len(refused), 'ONE decision for the plant, not one per block')
        for e in refused:
            self.assertIn('25.0%', e['action'], e['action'])


    def test_above_the_proviso_the_plant_elects_ONCE(self):
        def strong(inv):
            from btap.modeling.hvac import classify
            water = [e['name'].upper() for es in inv['zones'].values() for e in es if e.get('plant')]
            return {classify.BASEBOARD_VARIABLE: {**{n: 10e9 for n in water},
                                                  'ZONE 1 ELECTRIC BASEBOARD': 1e9},
                    classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 9e9},
                    classify.BOILER_VARIABLE: {'BACKUP BOILER': 1e9}}      # 90% / 10%
        _, audit = self.selection(strong)
        elected = [e for e in audit.entries if 'ELECTED' in e['action']]
        self.assertEqual(1, len(elected), [e['action'] for e in elected])
        self.assertIn('NaturalGas', elected[0]['action'])


@needs_sdk
class TestAnAirLoopMemberPoolsWithTheRest(unittest.TestCase):
    """Fable's re-review: a group whose only link to the plant is its air-loop
    coil got a different scope from the plant's baseboard groups. Hot-water
    rooftop units on zones 1-2 (an air-handler coil on the plant and NO zone
    terminal on it) and baseboards on zones 3-5 share one heat-pump plant;
    every group must get the same five-zone scope. (A VAV layout cannot
    witness this: its reheat coils already make its zones members.)"""

    def test_every_group_on_the_plant_gets_the_same_scope(self):
        from btap import modeling
        from btap._compat import sorted_by_name
        from btap.audit import AuditLog
        from btap.codes.necb import path
        from btap.codes.necb.hvac import reference
        from btap.modeling.hvac import classify
        from tests.support import load_fixture
        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'psz-hw-gasboiler-perzone', zones[:2],
                              config={'hw_source': 'awhp', 'boiler_fuel': 'NaturalGas'})
        modeling.build_system(model, 'bb-hwbb-awhp-gasbu', zones[2:])
        inv = classify.heating_election_inventory(model)
        self.assertEqual(1, len(inv['plants']), 'precondition: the two systems share one plant')
        linked_only_by_loop = {z.nameString() for z in zones[:2]}
        self.assertFalse(linked_only_by_loop & set(inv['zones']),
                         'precondition: zones 1-2 have no zone terminal on the plant')
        names = {classify.BASEBOARD_VARIABLE: {e['name'].upper(): 5e9 for es in inv['zones'].values()
                                               for e in es if e['variable'] == classify.BASEBOARD_VARIABLE},
                 classify.COIL_VARIABLE: {a['name'].upper(): 5e9 for e in inv['loops'].values() for a in e['aux']},
                 classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 5e9},
                 classify.BOILER_VARIABLE: {'BACKUP BOILER': 5e9}}
        with mock.patch.object(path.runner, 'run_period_sums',
                               side_effect=lambda _m, variable: names.get(variable, {})):
            data = path._heating_election_data(model, inv, AuditLog())
        facts = modeling.characterize(model, audit=None)
        scopes = {tuple(sorted(reference._election_scope(g, facts, data)[1])) for g in facts['zone_groups']}
        self.assertEqual({tuple(sorted(z.nameString() for z in zones))}, scopes)


class TestTwoPlantsSharingABlockPoolTransitively(unittest.TestCase):
    """Two plants that share a block form one pool, the same whichever block
    asks and in whatever order the plants are listed."""

    def test_the_scope_is_symmetric_and_order_independent(self):
        from btap.codes.necb.hvac import reference
        for order in ((('P1', ['X', 'Y']), ('P2', ['Y', 'Z'])),
                      (('P2', ['Y', 'Z']), ('P1', ['X', 'Y']))):
            annual = {'plant_members': {name: {'zones': zones, 'loops': []} for name, zones in order}}
            for block in ('X', 'Y', 'Z'):
                with self.subTest(order=[o[0] for o in order], block=block):
                    _, scope, _ = reference._election_scope({'zones': [block]}, {}, annual)
                    self.assertEqual(['X', 'Y', 'Z'], sorted(scope))


@needs_sdk
class TestAPlantWithAnUnmeasuredSourceIsNotSplit(unittest.TestCase):
    """Anything on the supply side that is not the measured heat pump, a boiler
    or a passive part could add heat that would be attributed pro rata to the
    heat pump and boiler, or read as 0 J. Such a plant is not split, and the
    election behaves as it did before (prepare_annual requests nothing)."""

    def add_and_check(self, make):
        import types

        from btap.codes.necb import path
        from btap.modeling.hvac import classify
        model = _built('bb-hwbb-awhp-gasbu')
        loop = next(pl for pl in model.getPlantLoops() if pl.nameString() == 'Heat Pump Hot Water Loop')
        loop.addSupplyBranchForComponent(make(model))
        inv = classify.heating_election_inventory(model)
        self.assertEqual({}, inv['plants'])
        self.assertFalse(any('plant' in e for es in inv['zones'].values() for e in es))
        run = types.SimpleNamespace(proposed=model, report={"proposed": {}}, state={})
        asked = []
        with mock.patch.object(path.runner, 'request_run_period_variables',
                               side_effect=lambda _m, variables: asked.extend(variables)):
            path.prepare_annual(run)
        self.assertEqual([], asked)

    def test_district_heat(self):
        import openstudio
        self.add_and_check(openstudio.model.DistrictHeatingWater)

    def test_a_water_heater(self):
        import openstudio
        self.add_and_check(openstudio.model.WaterHeaterMixed)

    def test_a_fuel_fired_heat_pump(self):
        import openstudio
        self.add_and_check(openstudio.model.HeatPumpAirToWaterFuelFiredHeating)

    def test_a_fluid_to_fluid_heat_exchanger(self):
        import openstudio
        self.add_and_check(openstudio.model.HeatExchangerFluidToFluid)


@needs_sdk
class TestPrepareAnnualAsksForThem(unittest.TestCase):
    """The call site: without this, nothing is requested and the election
    never runs on an annual run, which is the defect."""

    def prepare(self, system):
        import types

        from btap.codes.necb import path
        run = types.SimpleNamespace(proposed=_built(system), report={"proposed": {}}, state={})
        asked = []
        with mock.patch.object(path.runner, 'request_run_period_variables',
                               side_effect=lambda _m, variables: asked.extend(variables)):
            path.prepare_annual(run)
        return run, asked

    def test_a_heat_pump_hot_water_plant_requests_the_plant_sums(self):
        from btap.modeling.hvac import classify
        run, asked = self.prepare('bb-hwbb-awhp-gasbu')
        self.assertIsNotNone(run.state["heating_election_inventory"])
        self.assertIn(classify.PLANT_HEAT_PUMP_VARIABLE, asked)
        self.assertIn(classify.BOILER_VARIABLE, asked)

    def test_a_boiler_only_building_requests_nothing(self):
        run, asked = self.prepare('bb-hwbb-gasboiler')
        self.assertIsNone(run.state["heating_election_inventory"])
        self.assertEqual([], asked)


@needs_sdk
class TestTheElectionSeesVrfTerminals(unittest.TestCase):
    """#303: a VRF terminal's DX heating coil and its supplemental coil were
    absent from the inventory, so an all-VRF proposed requested nothing and
    never ran the 8.4.x.13.(2)(g) election, and a DOAS+VRF proposed weighed
    only the DOAS coils."""

    prepare = TestPrepareAnnualAsksForThem.prepare

    def test_both_coils_of_every_vrf_terminal_reach_the_election(self):
        from btap.audit import AuditLog
        from btap.codes.necb import path
        from btap.modeling.hvac import classify
        run, asked = self.prepare('doas-vrf-ccashp-elecsupp')
        inv = run.state["heating_election_inventory"]
        self.assertIn(classify.COIL_VARIABLE, asked)
        terminals = run.proposed.getZoneHVACTerminalUnitVariableRefrigerantFlows()
        self.assertTrue(terminals)
        expected = {}
        for t in terminals:
            zone = t.thermalZone().get().nameString()
            expected.setdefault(zone, set()).update({
                (t.heatingCoil().get().nameString(), 'hp', 'Electricity'),
                (t.supplementalHeatingCoil().get().nameString(), 'aux', 'Electricity')})
        self.assertEqual(expected, {
            zone: {(e['name'], e['role'], e['fuel']) for e in entries}
            for zone, entries in inv['zones'].items()})

        sums = {classify.COIL_VARIABLE: {
            e['name'].upper(): (9e9 if e['role'] == 'hp' else 1e9)
            for es in inv['zones'].values() for e in es}}
        with mock.patch.object(path.runner, 'run_period_sums',
                               side_effect=lambda _m, v: sums.get(v, {})):
            data = path._heating_election_data(run.proposed, inv, AuditLog())
        for zone in expected:
            with self.subTest(zone=zone):
                self.assertEqual(
                    sorted([('aux', 1e9), ('hp', 9e9)] * (len(expected[zone]) // 2)),
                    sorted((e['role'], e['j']) for e in data['zones'][zone]))

    def test_an_all_vrf_building_requests_the_coil_sums(self):
        from btap.modeling.hvac import classify
        run, asked = self.prepare('vrf')
        self.assertIsNotNone(run.state["heating_election_inventory"])
        self.assertIn(classify.COIL_VARIABLE, asked)


if __name__ == "__main__":
    unittest.main()
