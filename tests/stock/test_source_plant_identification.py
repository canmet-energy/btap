"""#328: unit-specific source evidence survives writing, scoring and acceptance."""

import copy
import unittest

import openstudio

from btap._compat import opt, sorted_by_name
from btap.audit import AuditLog
from btap.modeling import build_system
from btap.modeling.hvac import catalog, classify
from btap.stock import build_from_recipe, write_recipe
from btap.stock.hvac import hvac_section
from btap.stock.identify import identify_candidates
from btap.stock.source_plants import SourceConnections
from tests.necb.hvac_helpers import load_fixture, sorted_zones
from tests.support import needs_sdk


def _scrub(model):
    for i, loop in enumerate(sorted_by_name(model.getAirLoopHVACs())):
        loop.setName(f'Air System {i}')
    for i, loop in enumerate(sorted_by_name(model.getPlantLoops())):
        loop.setName(f'Plant {i}')
    for i, unit in enumerate(sorted_by_name(model.getZoneHVACComponents())):
        unit.setName(f'Unit {i}')


def _built(system='wshp-gasboiler', config=None):
    model = load_fixture()
    build_system(model, system, sorted_zones(model), config=config)
    _scrub(model)
    return model


def _groups(model):
    return [group for group in hvac_section(model)['zone_groups'] if not group['resolved']]


def _scores(group):
    return {hit['system']: hit for hit in identify_candidates(group, limit=300)}


def _named_wshp(model):
    zone = opt(model.getThermalZoneByName('Thermal Zone 1'))
    units = [opt(eq.to_ZoneHVACWaterToAirHeatPump()) for eq in zone.equipment()]
    return zone, next(unit for unit in units if unit is not None)


@needs_sdk
class TestSourcePlantIdentification(unittest.TestCase):
    def test_gas_wshp_and_vrf_reconstruct_the_units_and_actual_plants(self):
        for system, kind in (('wshp-gasboiler', 'wshp'), ('vrf', 'vrf_terminal')):
            with self.subTest(system=system):
                source = _built(system)
                recipe = write_recipe(source, suggest_systems=True)
                for group in recipe['hvac']['zone_groups']:
                    self.assertFalse(group['resolved'])
                    self.assertEqual(system, group['candidates'][0]['system'])
                    self.assertEqual(['Electricity'], group['descriptive']['heating_energy_types'])
                target = load_fixture()
                audit = AuditLog()
                result = build_from_recipe(recipe, target, accept_candidates=True, audit=audit)
                self.assertFalse(result['refused'])
                self.assertFalse([line for line in result['skipped'] if 'source topology' in line])
                facts = SourceConnections(target)
                for zone in sorted_zones(target):
                    units = facts.by_zone[zone.nameString()]
                    self.assertEqual([kind], [unit['kind'] for unit in units])
                self.assertEqual(0, len(target.getAirLoopHVACs()))
                if kind == 'wshp':
                    self.assertEqual(1, len(facts.plants))
                    for plant in facts.plants.values():
                        self.assertEqual(['NaturalGas'], plant['boiler_fuels'])
                        self.assertEqual(['fluid_cooler'], plant['rejection_types'])
                    for units in facts.by_zone.values():
                        for unit in units:
                            self.assertEqual(unit['edges']['heating'], unit['edges']['cooling'])
                else:
                    self.assertEqual({}, facts.plants)
                    self.assertEqual(1, len(target.getAirConditionerVariableRefrigerantFlows()))
                self.assertTrue(any('CANDIDATE' in line for line in result['applied']))
                self.assertTrue(any('CANDIDATE' in entry['action']
                                    for entry in audit.entries))
                refusal = build_from_recipe(recipe, load_fixture())
                self.assertTrue(refusal['refused'])

    def test_both_coils_are_read_when_cooling_is_unconnected(self):
        model = _built()
        zone, unit = _named_wshp(model)
        loop = opt(unit.coolingCoil().plantLoop())
        self.assertTrue(loop.removeDemandBranchWithComponent(unit.coolingCoil()))
        group = next(group for group in _groups(model) if zone.nameString() in group['zones'])
        evidence = group['descriptive']['connected_source_plants']
        self.assertEqual('partial_unknown', evidence['status'])
        for observed in evidence['units']:
            self.assertEqual('connected', observed['edges']['heating']['state'])
            self.assertEqual('known_none', observed['edges']['cooling']['state'])
        hit = _scores(group)['wshp-gasboiler']
        self.assertTrue(any('partial/unknown' in line for line in hit['against']))
        self.assertFalse(any('source boiler fuel matches' in line for line in hit['matched']))

    def test_different_coil_loops_are_not_a_homogeneous_union(self):
        model = _built()
        zone, unit = _named_wshp(model)
        old = opt(unit.coolingCoil().plantLoop())
        self.assertTrue(old.removeDemandBranchWithComponent(unit.coolingCoil()))
        different = openstudio.model.PlantLoop(model)
        boiler = openstudio.model.BoilerHotWater(model)
        different.addSupplyBranchForComponent(boiler)
        different.addDemandBranchForComponent(unit.coolingCoil())
        group = next(group for group in _groups(model) if zone.nameString() in group['zones'])
        evidence = group['descriptive']['connected_source_plants']
        self.assertEqual('complete', evidence['status'])
        self.assertEqual(2, len(evidence['plants']))
        hit = _scores(group)['wshp-gasboiler']
        self.assertTrue(any('heterogeneous' in line for line in hit['against']))
        self.assertFalse(any('source boiler fuel matches' in line for line in hit['matched']))
        result = build_from_recipe(write_recipe(model, suggest_systems=True),
                                   load_fixture(), accept_candidates=True)
        self.assertTrue(any('COLLAPSED' in line for line in result['skipped']))

    def test_distinct_equal_loops_remain_distinct_and_acceptance_discloses_reuse(self):
        model = _built()
        zone, _ = _named_wshp(model)
        build_system(model, 'wshp-gasboiler', [zone], remove_existing=True)
        _scrub(model)
        groups = _groups(model)
        self.assertEqual(2, len(groups))
        identities = [set(group['descriptive']['connected_source_plants']['plants'])
                      for group in groups]
        self.assertFalse(identities[0] & identities[1])
        recipe = write_recipe(model, suggest_systems=True)
        target = load_fixture()
        audit = AuditLog()
        result = build_from_recipe(recipe, target, accept_candidates=True, audit=audit)
        self.assertFalse(result['refused'])
        self.assertTrue(any('COLLAPSED' in line and 'Heat Pump Loop' in line
                            for line in result['skipped']))
        self.assertTrue(any('COLLAPSED' in entry['action'] for entry in audit.entries))
        facts = SourceConnections(target)
        self.assertEqual(1, len(facts.plants))
        self.assertEqual(5, sum(len(units) for units in facts.by_zone.values()))

    def test_distinct_gas_electric_loops_and_existing_target_reuse_are_disclosed(self):
        source = _built()
        zone, _ = _named_wshp(source)
        build_system(source, 'wshp-gasboiler', [zone], remove_existing=True,
                     config={'boiler_fuel': 'Electricity'})
        _scrub(source)
        groups = _groups(source)
        self.assertEqual(2, len(groups))
        fuels = {tuple(plant['boiler_fuels']) for group in groups
                 for plant in group['descriptive']['connected_source_plants']['plants'].values()}
        self.assertEqual({('NaturalGas',), ('Electricity',)}, fuels)
        target = load_fixture()
        build_system(target, 'wshp-gasboiler', sorted_zones(target))
        result = build_from_recipe(write_recipe(source, suggest_systems=True), target,
                                   accept_candidates=True)
        self.assertTrue(any('COLLAPSED' in line for line in result['skipped']))
        self.assertTrue(any('existing target Heat Pump Loop' in line for line in result['skipped']))
        self.assertTrue(any('source plant differs' in line for line in result['skipped']))
        actual = SourceConnections(target)
        self.assertEqual(1, len(actual.plants))
        for units in actual.by_zone.values():
            self.assertEqual(['wshp'], [unit['kind'] for unit in units])

    def test_rename_and_unrelated_gas_dhw_do_not_change_scores(self):
        model = _built('wshp-gasboiler', config={'boiler_fuel': 'Electricity'})
        before = [_scores(group) for group in _groups(model)]
        unrelated = openstudio.model.PlantLoop(model)
        unrelated.addSupplyBranchForComponent(openstudio.model.BoilerHotWater(model))
        unrelated.addSupplyBranchForComponent(openstudio.model.WaterHeaterMixed(model))
        unrelated.addDemandBranchForComponent(openstudio.model.WaterUseConnections(model))
        _scrub(model)
        after = [_scores(group) for group in _groups(model)]
        self.assertEqual(before, after)
        for hits in after:
            self.assertTrue(any('substitution' in line
                                for line in hits['wshp-gasboiler']['against']))

    def test_colocated_hydronic_heat_pump_does_not_supply_wshp_evidence(self):
        model = _built()
        zone, _ = _named_wshp(model)
        load = openstudio.model.PlantLoop(model)
        source = openstudio.model.PlantLoop(model)
        hp = openstudio.model.HeatPumpPlantLoopEIRHeating(model)
        load.addSupplyBranchForComponent(hp)
        source.addDemandBranchForComponent(hp)
        hp.setCondenserType('WaterSource')
        coil = openstudio.model.CoilHeatingWaterBaseboard(model)
        load.addDemandBranchForComponent(coil)
        bb = openstudio.model.ZoneHVACBaseboardConvectiveWater(
            model, model.alwaysOnDiscreteSchedule(), coil)
        bb.addToThermalZone(zone)
        raw = classify.characterize(model)
        group = next(group for group in raw['zone_groups'] if zone.nameString() in group['zones'])
        self.assertIn(source.nameString(), group['heat_pump_source_loops'])
        actual = SourceConnections(model).describe([zone.nameString()])
        self.assertEqual(1, len(actual['plants']))
        self.assertNotIn(source.nameString(), [plant['name'] for plant in actual['plants'].values()])

    def test_ground_override_never_credits_an_inherited_boiler(self):
        model = _built(config={'heat_rejection': 'ground'})
        for group in _groups(model):
            hits = _scores(group)
            ground = hits['doas-wshp-elec-groundloop']
            self.assertTrue(any('no boiler' in line for line in ground['matched']))
            self.assertFalse(any('boiler fuel matches' in line
                                 for line in hits['wshp-gasboiler']['matched']))
            self.assertTrue(any('substitution' in line
                                for line in hits['wshp-gasboiler']['against']))

    def test_vrf_known_none_water_connection_and_unknown_parent(self):
        model = _built('vrf')
        evidence = _groups(model)[0]['descriptive']['connected_source_plants']
        self.assertEqual('known_none', evidence['status'])
        for parent in model.getAirConditionerVariableRefrigerantFlows():
            parent.setCondenserType('WaterCooled')
        for group in _groups(model):
            self.assertEqual('partial_unknown',
                             group['descriptive']['connected_source_plants']['status'])
        for parent in model.getAirConditionerVariableRefrigerantFlows():
            loop = openstudio.model.PlantLoop(model)
            loop.addDemandBranchForComponent(parent)
            parent.setCondenserType('WaterCooled')
        for group in _groups(model):
            hit = _scores(group)['vrf']
            self.assertTrue(any('unsupported' in line for line in hit['against']))
        for terminal in model.getZoneHVACTerminalUnitVariableRefrigerantFlows():
            parent = opt(terminal.vrfSystem())
            opt(parent.to_AirConditionerVariableRefrigerantFlow()).removeTerminal(terminal)
        for group in _groups(model):
            evidence = group['descriptive']['connected_source_plants']
            self.assertEqual('unknown', evidence['status'])
            self.assertTrue(any('partial/unknown' in line
                                for line in _scores(group)['vrf']['against']))

    def test_unknown_source_equipment_cannot_establish_a_complete_plant_match(self):
        model = _built()
        _, unit = _named_wshp(model)
        loop = opt(unit.heatingCoil().plantLoop())
        loop.addSupplyBranchForComponent(openstudio.model.PlantComponentTemperatureSource(model))
        for group in _groups(model):
            evidence = group['descriptive']['connected_source_plants']
            self.assertEqual('partial_unknown', evidence['status'])
            hit = _scores(group)['wshp-gasboiler']
            self.assertFalse(any('source boiler fuel matches' in line for line in hit['matched']))
            self.assertTrue(any('equipment partial/unknown' in line for line in hit['against']))

    def test_older_missing_field_is_not_known_no_plant(self):
        group = copy.deepcopy(_groups(_built())[0])
        del group['descriptive']['connected_source_plants']
        hit = _scores(group)['wshp-gasboiler']
        self.assertTrue(any('unrecorded' in line for line in hit['against']))
        self.assertFalse(any('source boiler fuel matches' in line for line in hit['matched']))

    def test_affected_rows_are_ranked_per_group_not_by_an_aggregate_floor(self):
        # DOAS+VRF improves from sixth to fourth; the existing air-side scorer
        # still favours a rooftop substitution. Do not pretend it is top-one.
        positions = {'doas-vrf-elec': 3}
        for row in catalog.rows():
            if row['id'] not in {
                'wshp-gasboiler', 'vrf', 'doas-wshp-elec-gasboiler-fluidcooler',
                'doas-wshp-elec-gasboiler-tower', 'doas-wshp-elec-groundloop',
                'doas-vrf-elec',
            }:
                continue
            with self.subTest(row=row['id']):
                for group in _groups(_built(row['id'])):
                    ranked = identify_candidates(group, limit=300)
                    position = [hit['system'] for hit in ranked].index(row['id'])
                    self.assertEqual(positions.get(row['id'], 0), position,
                                     [(hit['system'], hit['score'])
                                                 for hit in ranked[:5]])
