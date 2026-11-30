"""#282: four fail-open defects in D-114/D-115, from Fable's reproductions.

Each test builds the shape that defeated the rule on the five-zone fixture,
through the real selector and reference build, in both editions, with a
control that the fix must not move. The catalogue sweeps missed these because
they build one system per model.
"""

import unittest

from tests.support import needs_sdk

CODES = ('necb2020', 'necb2025')


def _reference(model, code, kind, storeys):
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    names = [z.nameString() for z in model.getThermalZones()]
    audit = AuditLog()
    result = hvac.reference_hvac(
        model, code=code, audit=audit,
        building={'storeys': storeys, 'zone_types': {n: kind for n in names},
                  'winter_design_temp_c': -20})
    return result, audit


def _limits(result, reason):
    return [lim for lim in result.target_limitations if lim['reason'] == reason]


@needs_sdk
class TestTheMergeKeepsPerBlockCauses(unittest.TestCase):
    """Item 1 (r1): System 2 ice rink, one cooled block and four uncooled.
    The uncooled blocks cannot be built cooling-free, and merging them into the
    cooled block's assignment must not drop that."""

    def model(self, cooled):
        import btap.modeling as modeling
        from tests.necb.hvac_helpers import load_fixture, sorted_zones
        model = load_fixture()
        zones = sorted_zones(model)
        if cooled:
            modeling.build_system(model, 'psz-gas-hwbb-gasboiler', zones[:1])
        modeling.build_system(model, 'bb-hwbb-gasboiler', zones[1:] if cooled else zones)
        return model, [z.nameString() for z in zones]

    def test_one_cooled_and_four_uncooled_blocks_withhold(self):
        for code in CODES:
            with self.subTest(code=code):
                model, names = self.model(cooled=True)
                result, _audit = _reference(model, code, 'ice rink', 1)
                self.assertEqual({2}, {a.reference_system for a in result.assignments})
                limits = _limits(result, 'presence_not_expressible')
                self.assertEqual(1, len(limits))
                self.assertEqual(sorted(names[1:]), limits[0]['blocks'])

    def test_control_all_uncooled_still_withholds(self):
        for code in CODES:
            with self.subTest(code=code):
                model, names = self.model(cooled=False)
                result, _audit = _reference(model, code, 'ice rink', 1)
                self.assertEqual(sorted(names), _limits(result, 'presence_not_expressible')[0]['blocks'])


def _heating_only_loop(with_ptac):
    """Zones 1 and 2 on a heating-only air loop; a DX PTAC in Zone 1 only."""
    import openstudio

    from tests.necb.hvac_helpers import load_fixture, sorted_zones
    M = openstudio.model
    model = load_fixture()
    zones = sorted_zones(model)[:2]
    on = model.alwaysOnDiscreteSchedule()
    loop = M.AirLoopHVAC(model)
    loop.setName('HeatOnly PSZ')
    M.CoilHeatingGas(model, on).addToNode(loop.supplyOutletNode())
    M.FanConstantVolume(model, on).addToNode(loop.supplyOutletNode())
    for zone in zones:
        loop.addBranchForZone(zone, M.AirTerminalSingleDuctConstantVolumeNoReheat(model, on))
    if with_ptac:
        M.ZoneHVACPackagedTerminalAirConditioner(
            model, on, M.FanConstantVolume(model, on), M.CoilHeatingElectric(model, on),
            M.CoilCoolingDXSingleSpeed(model)).addToThermalZone(zones[0])
    return model, [z.nameString() for z in zones]


@needs_sdk
class TestPresenceIsDecidedPerBlock(unittest.TestCase):
    """Item 3 (r2): presence was the SERVING GROUP's union, so a PTAC in one
    zone made every block on the loop cooled."""

    def by_zone(self, result):
        return {z: a for a in result.assignments for z in a.zones}

    def test_only_the_block_with_the_ptac_is_cooled(self):
        for code in CODES:
            with self.subTest(code=code):
                model, (z1, z2) = _heating_only_loop(with_ptac=True)
                result, _audit = _reference(model, code, 'office', 2)
                blocks = self.by_zone(result)
                self.assertNotEqual('none', (blocks[z1].config or {}).get('cooling'))
                self.assertEqual('none', (blocks[z2].config or {}).get('cooling'))

    def test_control_without_the_ptac_both_blocks_are_uncooled(self):
        for code in CODES:
            with self.subTest(code=code):
                model, (z1, z2) = _heating_only_loop(with_ptac=False)
                result, _audit = _reference(model, code, 'office', 2)
                blocks = self.by_zone(result)
                self.assertEqual('none', (blocks[z1].config or {}).get('cooling'))
                self.assertEqual('none', (blocks[z2].config or {}).get('cooling'))


def _district_behind_exchanger(with_service_water, with_exchanger=True):
    """r3: the copied fan coils' district heating moved to a primary loop
    behind a fluid-to-fluid exchanger, optionally also serving domestic water."""
    import openstudio

    from btap._compat import opt
    from tests.necb.test_purchased_energy_d114 import DISTRICT_BOTH, _proposed
    M = openstudio.model
    model = _proposed(DISTRICT_BOTH)
    hw = next(pl for pl in model.getPlantLoops()
              if any('DistrictHeating' in c.iddObjectType().valueName()
                     for c in pl.supplyComponents()))
    for component in list(hw.supplyComponents()):
        if 'DistrictHeating' in component.iddObjectType().valueName():
            hw.removeSupplyBranchWithComponent(opt(component.to_HVACComponent()))
    primary = M.PlantLoop(model)
    primary.setName('District Primary Loop')
    M.PumpVariableSpeed(model).addToNode(primary.supplyInletNode())
    primary.addSupplyBranchForComponent(M.DistrictHeatingWater(model))
    if with_exchanger:
        exchanger = M.HeatExchangerFluidToFluid(model)
        primary.addDemandBranchForComponent(exchanger)
        hw.addSupplyBranchForComponent(exchanger)
    if with_service_water:
        primary.addDemandBranchForComponent(M.WaterUseConnections(model))
    return model


@needs_sdk
class TestServiceWaterDoesNotHideHvacDistrictSupply(unittest.TestCase):
    """Item 4 (r3): one water-use connection on the district primary loop hid
    the exchanger path to the copied block's fan coils, bypassing #277."""

    def test_a_mixed_loop_is_reported_and_withholds(self):
        from btap.modeling.hvac.systems import plant_loops
        for code in CODES:
            with self.subTest(code=code):
                result, _audit = _reference(
                    _district_behind_exchanger(with_service_water=True),
                    code, 'multi-unit residential', 3)
                self.assertIn('District Primary Loop',
                              [name for name, _kind in plant_loops.district_objects_left(result.model)])
                self.assertEqual(1, len(_limits(result, 'purchased_energy_reference_not_established')))

    def test_control_a_service_water_only_loop_is_still_excluded(self):
        import openstudio

        from btap.modeling.hvac.systems import plant_loops
        from tests.necb.hvac_helpers import load_fixture
        M = openstudio.model
        model = load_fixture()
        loop = M.PlantLoop(model)
        loop.setName('District SWH Only')
        M.PumpVariableSpeed(model).addToNode(loop.supplyInletNode())
        loop.addSupplyBranchForComponent(M.DistrictHeatingWater(model))
        loop.addDemandBranchForComponent(M.WaterUseConnections(model))
        self.assertEqual([], plant_loops.district_objects_left(model))


@needs_sdk
class TestAHJ27CountsRepresentingUnits(unittest.TestCase):
    """Item 5 (r8): AHJ-27 keyed on assignment labels (a built block beside a
    copied one), so two COPIED district systems gave two representing boilers
    and no citation."""

    def model(self, split):
        import btap.modeling as modeling
        from tests.necb.hvac_helpers import load_fixture, sorted_zones
        from tests.necb.test_purchased_energy_d114 import DISTRICT_BOTH
        model = load_fixture()
        zones = sorted_zones(model)
        if split:
            modeling.build_system(model, DISTRICT_BOTH, zones[:2])
            for plant in model.getPlantLoops():
                plant.setName('A ' + plant.nameString())
            modeling.build_system(model, DISTRICT_BOTH, zones[2:])
        else:
            modeling.build_system(model, DISTRICT_BOTH, zones)
        return model

    def cites(self, audit):
        return [e for e in audit.entries if e.get('ahj') == 'AHJ-27']

    def test_two_copied_plants_cite_AHJ_27(self):
        for code in CODES:
            with self.subTest(code=code):
                result, audit = _reference(self.model(split=True), code,
                                           'multi-unit residential', 3)
                self.assertEqual(2, len(result.model.getBoilerHotWaters()))
                cites = self.cites(audit)
                self.assertEqual(['heating'], sorted({e['inputs']['kind'] for e in cites}))

    def test_control_one_copied_plant_cites_nothing(self):
        for code in CODES:
            with self.subTest(code=code):
                _result, audit = _reference(self.model(split=False), code,
                                            'multi-unit residential', 3)
                self.assertEqual([], self.cites(audit))


@needs_sdk
class TestTheAHJ29CitationNamesTheService(unittest.TestCase):
    """Item 5: a cooling-only purchased-energy cause cites 8.4.x.6.(2)."""

    def test_a_cooling_only_cause_cites_sentence_2(self):
        from types import SimpleNamespace

        from btap.audit import AuditLog
        from btap.codes.necb import path as necb_path
        cooling = {'reason': 'purchased_energy_reference_not_established',
                   'district_objects': [['District Primary Loop', 'OS_DistrictCooling']]}
        heating = {'reason': 'purchased_energy_reference_not_established',
                   'district_objects': [['District Primary Loop', 'OS_DistrictHeating_Water']]}
        for code, prefix in (('necb2020', '8.4.4'), ('necb2025', '8.4.5')):
            for cause, sentence in ((cooling, '(2)'), (heating, '(1)')):
                with self.subTest(code=code, sentence=sentence):
                    run = SimpleNamespace(compliant=True, report={}, audit=AuditLog(), state={})
                    necb_path._record_reference_limitations(run, [cause])
                    necb_path._refuse_determination(run, run.state['target_not_established'], code)
                    article = f'{prefix}.6.{sentence}'
                    self.assertEqual(article, run.report['no_determination']['article'])
                    warning = next(w for w in run.audit.warnings
                                   if 'NO DETERMINATION' in str(w.get('action')))
                    self.assertEqual(article, warning['article'])


def _district_through_a_tank(to_fan_coils):
    """District heating on a primary loop feeding a storage TANK (a
    WaterHeaterMixed's source side). The tank's use side either heats the
    copied fan coils' hot-water loop, or a service-water loop with only a
    water-use connection on it (#283)."""
    import openstudio

    from btap._compat import opt
    from tests.necb.test_purchased_energy_d114 import DISTRICT_BOTH, _proposed
    M = openstudio.model
    model = _proposed(DISTRICT_BOTH)
    hw = next(pl for pl in model.getPlantLoops()
              if any('DistrictHeating' in c.iddObjectType().valueName()
                     for c in pl.supplyComponents()))
    primary = M.PlantLoop(model)
    primary.setName('District Primary Loop')
    M.PumpVariableSpeed(model).addToNode(primary.supplyInletNode())
    primary.addSupplyBranchForComponent(M.DistrictHeatingWater(model))
    tank = M.WaterHeaterMixed(model)
    primary.addDemandBranchForComponent(tank)
    if to_fan_coils:
        for component in list(hw.supplyComponents()):
            if 'DistrictHeating' in component.iddObjectType().valueName():
                hw.removeSupplyBranchWithComponent(opt(component.to_HVACComponent()))
        hw.addSupplyBranchForComponent(tank)
    else:
        swh = M.PlantLoop(model)
        swh.setName('Service Water Loop')
        M.PumpVariableSpeed(model).addToNode(swh.supplyInletNode())
        swh.addSupplyBranchForComponent(tank)
        swh.addDemandBranchForComponent(M.WaterUseConnections(model))
    return model


@needs_sdk
class TestAStorageTankIsFollowedToWhatItSupplies(unittest.TestCase):
    """Fable's re-review of #283: listing water heaters as service-water
    consumers hid a district loop whose TANK heats the copied fan coils, so
    the reference kept district heat with no boiler and nothing withheld."""

    def test_district_through_a_tank_to_the_copied_fan_coils_withholds(self):
        from btap.modeling.hvac.systems import plant_loops
        for code in CODES:
            with self.subTest(code=code):
                result, _audit = _reference(_district_through_a_tank(to_fan_coils=True),
                                            code, 'multi-unit residential', 3)
                self.assertIn('District Primary Loop',
                              [name for name, _kind in plant_loops.district_objects_left(result.model)])
                self.assertTrue(plant_loops.district_reaches_zones(
                    result.model, 'District Primary Loop', list(result.model.getThermalZones())))
                self.assertEqual(1, len(_limits(result, 'purchased_energy_reference_not_established')))

    def test_control_district_through_a_tank_to_service_water_only_is_excluded(self):
        from btap.modeling.hvac.systems import plant_loops
        model = _district_through_a_tank(to_fan_coils=False)
        self.assertNotIn('District Primary Loop',
                         [name for name, _kind in plant_loops.district_objects_left(model)])
        self.assertFalse(plant_loops.district_reaches_zones(
            model, 'District Primary Loop', list(model.getThermalZones())))


@needs_sdk
class TestAHJ28MakesTheRunConditional(unittest.TestCase):
    """AHJ-28 became a `referral` (#282): a district-chilled-water office on
    a System 3 (DX) reference is conditional on an authority accepting that
    the DX cooling stands. Isolated through the policy function itself."""

    def resolve(self):
        import copy

        import btap.modeling as modeling
        from btap.audit import AuditLog
        from btap.codes import resolve
        from btap.codes.necb import hvac
        from btap.codes.necb import path as necb_path
        from tests.necb.test_purchased_energy_d114 import DISTRICT_CHW_ONLY, _proposed
        model = _proposed(DISTRICT_CHW_ONLY)
        names = [z.nameString() for z in model.getThermalZones()]
        audit = AuditLog()
        assignments = hvac.select_reference_systems(
            facts=copy.deepcopy(modeling.characterize(model, audit=None)),
            building={'storeys': 2, 'zone_types': {n: 'office' for n in names},
                      'winter_design_temp_c': -20},
            code='necb2020', audit=audit)
        self.assertEqual({3}, {a.reference_system for a in assignments})

        class _Run:
            pass

        run = _Run()
        run.proposed = model
        run.ruleset = resolve('necb2020')
        run.report = {'annual': True, 'code': 'necb2020'}
        necb_path._resolve_ahj_conditions(run, audit)
        return run.report

    def test_AHJ_28_is_among_the_conditions(self):
        report = self.resolve()
        self.assertEqual('conditional', report['compliance_determination'])
        self.assertIn('AHJ-28', report['compliance_determination_reason']['ahj_ids'])

    def test_without_its_referral_status_AHJ_28_drops_out(self):
        import copy
        from unittest import mock

        from btap.codes import ahj
        registry = copy.deepcopy(ahj.registry())
        entries = registry['entries'] if 'entries' in registry else registry
        for entry in entries:
            if entry['id'] == 'AHJ-28':
                entry['status'] = 'ruled'
        with mock.patch.object(ahj, '_registry', registry):
            report = self.resolve()
        ids = (report.get('compliance_determination_reason') or {}).get('ahj_ids') or []
        self.assertNotIn('AHJ-28', ids)


if __name__ == '__main__':
    unittest.main()
