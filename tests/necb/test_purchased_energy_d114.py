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


if __name__ == '__main__':
    unittest.main()
