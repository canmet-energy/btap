"""D-114: purchased energy in a copied residential block, and on a DX reference.

(1) A residential block Table 8.4.x.7.-A copies keeps its copied system, but
the district supply it draws on is replaced by the Article 8.4.x.6 reference
equipment: one gas-fired modulating boiler, one air-cooled electric chiller.
(2) A reference system that cools by direct expansion keeps that cooling where
the proposed buys chilled water; no chiller keys ride its configuration and
the audit does not claim a chiller.

Both are exercised through the REAL selector and, for (1), the real reference
build, so deleting the call site fails them, not only deleting a helper.
"""

import copy
import unittest

from tests.support import needs_sdk

CODES = ('necb2020', 'necb2025')
DISTRICT_BOTH = 'doas-fc4-elec-district-districtchw'
DISTRICT_CHW_ONLY = 'doas-fc4-elec-gasboiler-districtchw'
BOILER_ROW = 'doas-fc4-elec-gasboiler-scrollchiller'
CHW_KEYS = ('chw_source', 'purchased_cooling_reference_cop')


def _proposed(row):
    import btap.modeling as modeling
    from tests.necb.hvac_helpers import load_fixture, sorted_zones
    model = load_fixture()
    modeling.build_system(model, row, sorted_zones(model))
    return model


def _building(model, kind, storeys):
    return {'storeys': storeys,
            'zone_types': {z.nameString(): kind for z in model.getThermalZones()},
            'winter_design_temp_c': -20}


def _reference(row, code):
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    model = _proposed(row)
    audit = AuditLog()
    result = hvac.reference_hvac(
        model, code=code, building=_building(model, 'multi-unit residential', 3),
        audit=audit)
    return result, audit


def _select(row, code, kind, storeys):
    import btap.modeling as modeling
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    model = _proposed(row)
    facts = modeling.characterize(model, audit=None)
    audit = AuditLog()
    assignments = hvac.select_reference_systems(
        facts=copy.deepcopy(facts), building=_building(model, kind, storeys),
        code=code, audit=audit)
    return assignments, audit


def _feature(component, name, kind='String'):
    value = getattr(component.additionalProperties(), f'getFeatureAs{kind}')(name)
    return value.get() if value.is_initialized() else None


@needs_sdk
class TestCopiedResidentialPurchasedSupplyIsReplaced(unittest.TestCase):
    """D-114 (1)."""

    def test_district_supply_is_replaced_under_the_copied_fan_coils(self):
        from btap._compat import opt
        from btap.modeling.hvac.systems.plant_loops import BOILER_PART_LOAD_CLASS_FEATURE
        for code in CODES:
            with self.subTest(code=code):
                result, audit = _reference(DISTRICT_BOTH, code)
                ref = result.model
                self.assertEqual({'copy_proposed'}, {a.action for a in result.assignments})
                # The copied system is KEPT: five fan coils, as proposed.
                fan_coils = list(ref.getZoneHVACFourPipeFanCoils())
                self.assertEqual(5, len(fan_coils))
                # The purchased supply is GONE.
                self.assertEqual(0, len(ref.getDistrictHeatingWaters()))
                self.assertEqual(0, len(ref.getDistrictCoolings()))
                # One gas boiler, modulating (D-89), on the loop the copied
                # fan coils' heating coils draw on.
                boilers = list(ref.getBoilerHotWaters())
                self.assertEqual(1, len(boilers))
                boiler = boilers[0]
                self.assertEqual('NaturalGas', boiler.fuelType())
                self.assertEqual('modulating',
                                 _feature(boiler, BOILER_PART_LOAD_CLASS_FEATURE))
                heating_loops = {
                    opt(opt(fc.heatingCoil().to_CoilHeatingWater()).plantLoop()).nameString()
                    for fc in fan_coils}
                self.assertEqual({opt(boiler.plantLoop()).nameString()}, heating_loops)
                # One air-cooled chiller at the Table 8.4.3.5 COP, on the loop
                # the copied cooling coils draw on.
                chillers = list(ref.getChillerElectricEIRs())
                self.assertEqual(1, len(chillers))
                chiller = chillers[0]
                self.assertEqual('AirCooled', chiller.condenserType())
                self.assertAlmostEqual(
                    2.802, _feature(chiller, 'btap_purchased_cooling_reference_cop', 'Double'))
                self.assertAlmostEqual(2.802, chiller.referenceCOP())
                cooling_loops = {
                    opt(opt(fc.coolingCoil().to_CoilCoolingWater()).plantLoop()).nameString()
                    for fc in fan_coils}
                self.assertEqual({opt(chiller.plantLoop()).nameString()}, cooling_loops)
                built = [e for e in audit.entries
                         if e['step'] == 'build' and e.get('ruling') == 'D-114']
                self.assertEqual(2, len(built))

    def test_control_a_copied_block_on_a_boiler_keeps_its_plant(self):
        for code in CODES:
            with self.subTest(code=code):
                proposed = _proposed(BOILER_ROW)
                before = sorted(b.nameString() for b in proposed.getBoilerHotWaters())
                result, audit = _reference(BOILER_ROW, code)
                self.assertEqual({'copy_proposed'}, {a.action for a in result.assignments})
                self.assertEqual({None}, {(a.config or {}).get('purchased_heating_plant')
                                          for a in result.assignments})
                self.assertFalse([e for e in audit.entries
                                  if 'D-114' in (e.get('ruling') or '')])
                self.assertEqual(len(before), len(list(result.model.getBoilerHotWaters())))


@needs_sdk
class TestDxReferenceKeepsItsOwnCooling(unittest.TestCase):
    """D-114 (2)."""

    def test_purchased_chilled_water_adds_no_chiller_keys_to_a_dx_reference(self):
        for code in CODES:
            with self.subTest(code=code):
                assignments, audit = _select(DISTRICT_CHW_ONLY, code, 'office', 2)
                self.assertEqual({3}, {a.reference_system for a in assignments})
                for a in assignments:
                    for key in CHW_KEYS:
                        self.assertNotIn(key, a.config or {})
                actions = [e['action'] for e in audit.entries]
                self.assertFalse([t for t in actions if 'represented by air-cooled' in t])
                honest = [e for e in audit.entries if e.get('ruling') == 'D-114'
                          and 'DIRECT-EXPANSION' in e['action']]
                self.assertEqual(len(assignments), len(honest))
                prefix = '8.4.4' if code == 'necb2020' else '8.4.5'
                self.assertEqual({f'{prefix}.10.(2); {prefix}.6.(2)'},
                                 {e['article'] for e in honest})
                # The `ruled` register entry is cited where the line is emitted.
                self.assertEqual({'AHJ-28'}, {e.get('ahj') for e in honest})

    def test_control_a_chilled_water_reference_still_takes_the_chiller(self):
        for code in CODES:
            with self.subTest(code=code):
                assignments, audit = _select(DISTRICT_CHW_ONLY, code, 'office', 3)
                self.assertEqual({6}, {a.reference_system for a in assignments})
                for a in assignments:
                    self.assertEqual('air_cooled', a.config['chw_source'])
                    self.assertEqual(2.802, a.config['purchased_cooling_reference_cop'])
                self.assertTrue([e for e in audit.entries
                                 if 'represented by air-cooled' in e['action']])


def _d114(audit, level=None):
    return [e for e in audit.entries if 'D-114' in (e.get('ruling') or '')
            and (level is None or e['level'] == level)]


def _reference_of(model, code='necb2020', kinds=None, storeys=3):
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    audit = AuditLog()
    names = sorted(z.nameString() for z in model.getThermalZones())
    kinds = kinds or {}
    building = {'storeys': storeys, 'winter_design_temp_c': -20,
                'zone_types': {n: kinds.get(n, 'multi-unit residential') for n in names}}
    return hvac.reference_hvac(model, code=code, building=building, audit=audit), audit


def _district_condenser_wshp():
    """A residential water-loop heat pump whose CONDENSER loop is heated by a
    district object instead of its boiler: a heat source, not purchased hot
    water delivered to the zones."""
    import openstudio

    from btap._compat import opt
    model = _proposed('wshp-gasboiler')
    loop = next(pl for pl in model.getPlantLoops()
                if pl.supplyComponents(openstudio.model.BoilerHotWater.iddObjectType()))
    for boiler in loop.supplyComponents(openstudio.model.BoilerHotWater.iddObjectType()):
        loop.removeSupplyBranchWithComponent(opt(boiler.to_HVACComponent()))
    loop.addSupplyBranchForComponent(openstudio.model.DistrictHeatingWater(model))
    return model, loop.nameString()


@needs_sdk
class TestTheSwapIsKeyedOnTheDistrictObjectAndVerified(unittest.TestCase):
    """Fable's review of PR #271: the swap keyed on `SizingPlant.loopType`,
    which the selector never reads, and nothing checked the swap happened."""

    def test_a_default_typed_chilled_water_loop_is_still_replaced(self):
        import openstudio
        for code in CODES:
            with self.subTest(code=code):
                model = _proposed(DISTRICT_BOTH)
                chw = next(pl for pl in model.getPlantLoops()
                           if pl.supplyComponents(openstudio.model.DistrictCooling.iddObjectType()))
                chw.sizingPlant().setLoopType('Heating')  # the SDK default
                self.assertEqual('Heating', chw.sizingPlant().loopType())
                result, audit = _reference_of(model, code)
                self.assertEqual(0, len(result.model.getDistrictCoolings()))
                chillers = list(result.model.getChillerElectricEIRs())
                self.assertEqual(1, len(chillers))
                self.assertEqual('AirCooled', chillers[0].condenserType())
                self.assertEqual([], _d114(audit, 'warning'))

    def test_a_requested_swap_that_cannot_happen_is_SHOUTED(self):
        """The post-swap check. A replacement requested of a block whose only
        district object sits on a heat-pump SOURCE loop is not made, and it
        must not pass silently."""
        from btap.audit import AuditLog
        from btap.codes.necb.hvac import reference
        model, loop_name = _district_condenser_wshp()
        zones = sorted(model.getThermalZones(), key=lambda z: z.nameString())
        assignment = reference.Assignment(
            zones=[z.nameString() for z in zones], action='copy_proposed',
            config={'purchased_heating_plant': 'boiler',
                    'boiler_part_load_curve_class': 'modulating'})
        audit = AuditLog()
        reference._replace_copied_purchased_supply(model, assignment, zones, audit)
        self.assertEqual(1, len(model.getDistrictHeatingWaters()), 'not swapped')
        warnings = _d114(audit, 'warning')
        self.assertEqual(1, len(warnings))
        self.assertIn('WAS NOT REPLACED', warnings[0]['action'])
        self.assertEqual([loop_name],
                         warnings[0]['inputs']['heat_pump_source_loops_not_swapped'])

    def test_a_district_condenser_loop_is_never_swapped(self):
        for code in CODES:
            with self.subTest(code=code):
                # Through the real pipeline a district-heated source loop reads
                # as an EXTERNAL heat-pump source, so selection redirects the
                # block (Article 13) rather than copying it; whichever branch
                # it takes, D-114 must swap nothing on that loop. The guard
                # itself is witnessed by the direct call above.
                model, _loop = _district_condenser_wshp()
                _result, audit = _reference_of(model, code)
                self.assertEqual([], [e for e in _d114(audit) if e['step'] == 'build'])
                self.assertEqual([], [e for e in audit.entries
                                      if e['step'] == 'build'
                                      and 'replaced on its own plant' in e['action']])

    def test_a_district_object_behind_a_heat_exchanger_is_SHOUTED_not_swapped(self):
        """What happens: `classify` reads the coil's own loop, which carries
        the exchanger, so the block's cooling energy type is 'Unknown' and no
        cooling replacement is requested. The district object one loop away
        stays in the reference, and the end-of-build sweep says so."""
        import openstudio

        from btap._compat import opt
        model = _proposed(DISTRICT_BOTH)
        chw = next(pl for pl in model.getPlantLoops()
                   if pl.supplyComponents(openstudio.model.DistrictCooling.iddObjectType()))
        for c in chw.supplyComponents(openstudio.model.DistrictCooling.iddObjectType()):
            chw.removeSupplyBranchWithComponent(opt(c.to_HVACComponent()))
        primary = openstudio.model.PlantLoop(model)
        primary.setName('District Primary Loop')
        openstudio.model.PumpVariableSpeed(model).addToNode(primary.supplyInletNode())
        primary.addSupplyBranchForComponent(openstudio.model.DistrictCooling(model))
        hx = openstudio.model.HeatExchangerFluidToFluid(model)
        primary.addDemandBranchForComponent(hx)
        chw.addSupplyBranchForComponent(hx)
        result, audit = _reference_of(model)
        self.assertEqual(1, len(result.model.getDistrictCoolings()))
        self.assertEqual(0, len(result.model.getChillerElectricEIRs()))
        left = [e for e in _d114(audit, 'warning') if 'REMAINS' in e['action']]
        self.assertEqual(1, len(left))
        self.assertEqual([['District Primary Loop', 'OS_DistrictCooling']],
                         left[0]['inputs']['district_objects'])
        # #274 (a): the reference still buys district energy, so the run must
        # withhold its determination rather than give a verdict.
        self.assertIn({'reason': 'purchased_energy_reference_not_established',
                       'district_objects': [['District Primary Loop', 'OS_DistrictCooling']]},
                      result.target_limitations)

    def test_service_water_behind_an_exchanger_warns_but_does_not_withhold(self):
        """Control (#277 review): a district loop that feeds SERVICE water
        through a heat exchanger reaches no copied block's coil, so it stays
        a warning and the determination is not withheld."""
        import openstudio

        model = _proposed(DISTRICT_BOTH)
        primary = openstudio.model.PlantLoop(model)
        primary.setName('District SHW Primary')
        openstudio.model.PumpVariableSpeed(model).addToNode(primary.supplyInletNode())
        primary.addSupplyBranchForComponent(openstudio.model.DistrictHeating(model))
        hx = openstudio.model.HeatExchangerFluidToFluid(model)
        primary.addDemandBranchForComponent(hx)
        shw = openstudio.model.PlantLoop(model)
        shw.setName('Service Water Loop')
        openstudio.model.PumpConstantSpeed(model).addToNode(shw.supplyInletNode())
        shw.addSupplyBranchForComponent(hx)
        shw.addDemandBranchForComponent(openstudio.model.WaterUseConnections(model))
        result, audit = _reference_of(model)
        left = [e for e in _d114(audit, 'warning') if 'REMAINS' in e['action']]
        self.assertTrue(any(['District SHW Primary', 'OS_DistrictHeating_Water'] in e['inputs']['district_objects']
                            for e in left), 'the leftover is still SHOUTED')
        self.assertFalse(any(lim.get('reason') == 'purchased_energy_reference_not_established'
                             for lim in result.target_limitations))

    def test_the_limitation_withholds_the_determination_and_cites_D114_AHJ29(self):
        """#274 (a), phylroy 2026-11-29: no pass/fail on a reference the
        tool knows still buys district energy (the GroundFCfactorMethod
        precedent). Per edition, the audit cites the edition's 8.4.x.6.(1),
        D-114 and AHJ-29."""
        from types import SimpleNamespace

        from btap.audit import AuditLog
        from btap.codes.necb import path as necb_path
        cause = {'reason': 'purchased_energy_reference_not_established',
                 'district_objects': [['District Primary Loop', 'OS_DistrictHeating_Water']]}
        for code, article in (('necb2020', '8.4.4.6.(1)'), ('necb2025', '8.4.5.6.(1)')):
            with self.subTest(code=code):
                run = SimpleNamespace(compliant=True, report={}, audit=AuditLog(),
                                      state={})
                necb_path._record_reference_limitations(run, [cause])
                necb_path._refuse_determination(
                    run, run.state['target_not_established'], code)
                self.assertIsNone(run.compliant)
                self.assertEqual('no_determination', run.report['compliance_determination'])
                block = run.report['no_determination']
                self.assertEqual(article, block['article'])
                self.assertEqual('D-114', block['ruling'])
                self.assertEqual('AHJ-29', block['ahj'])
                warning = next(w for w in run.audit.warnings
                               if 'NO DETERMINATION' in str(w.get('action')))
                self.assertEqual((article, 'D-114', 'AHJ-29'),
                                 (warning['article'], warning['ruling'], warning['ahj']))


@needs_sdk
class TestTwoRepresentingUnitsCiteTheToolGap(unittest.TestCase):
    """AHJ-27: a copied block's replacement beside a BUILT block's 8.4.x.6
    equipment is two units where Article 6 names one."""

    def test_the_mixed_case_cites_AHJ_27_and_a_copy_alone_does_not(self):
        model = _proposed(DISTRICT_BOTH)
        names = sorted(z.nameString() for z in model.getThermalZones())
        offices = {n: 'office' for n in names[1:]}
        result, audit = _reference_of(model, kinds=offices)
        actions = {a.action for a in result.assignments}
        self.assertEqual({'copy_proposed', 'build'}, actions)
        # #282: AHJ-27 is counted from the representing PLANTS in the model,
        # one record per kind with two or more, not from assignment labels.
        cites = [e for e in audit.entries if e.get('ahj') == 'AHJ-27']
        self.assertEqual(['cooling', 'heating'], sorted(e['inputs']['kind'] for e in cites))
        self.assertTrue(all(len(e['inputs']['plants']) == 2 for e in cites))

        alone, audit = _reference_of(_proposed(DISTRICT_BOTH))
        swaps = [e for e in _d114(audit) if e['step'] == 'build' and e['level'] == 'decision']
        self.assertTrue(swaps)
        self.assertEqual([], [e for e in audit.entries if e.get('ahj') == 'AHJ-27'])


if __name__ == '__main__':
    unittest.main()
