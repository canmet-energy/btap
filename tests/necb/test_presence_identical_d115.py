"""D-115: 8.4.x.1.(5), heating and cooling presence per thermal block.

"The presence or absence of heating and/or cooling systems in each
conditioned thermal block of the reference building shall be modeled as being
identical to those in the proposed building." The tool applied it to System 5
only (D-39). These tests put an unheated proposed (a CRAH) and an uncooled one
(hot-water baseboards; a heating-only heat-pump plant) through the REAL
selector and reference build for every reference system family, and count
the equipment that can deliver heat or cooling. A coil whose availability is
always-off is a structural placeholder (the PTAC's heating section, the
cooling-only fan coil's heating coil, a reference heat pump's cooling
section) and is not active equipment.
"""

import unittest

from tests.support import needs_sdk

CODES = ('necb2020', 'necb2025')
UNHEATED = 'crah-acscrollchiller'
UNCOOLED = 'bb-hwbb-gasboiler'
UNCOOLED_HEAT_PUMP = 'bb-hwbb-awhp-gasbu'
HEATED_AND_COOLED = 'psz-gas-hwbb-gasboiler'

#: (label, space type, storeys, refrigerated, expected reference system).
FAMILIES = (
    ('System 3', 'office', 2, False, 3),
    ('System 6', 'office', 3, False, 6),
    ('System 1', 'data centre', 1, False, 1),
    ('System 4', 'storage garage', 1, False, 4),
)

HEATING_COILS = ('getCoilHeatingElectrics', 'getCoilHeatingGass', 'getCoilHeatingWaters',
                 'getCoilHeatingDXSingleSpeeds', 'getCoilHeatingDXMultiSpeeds',
                 'getCoilHeatingGasMultiStages')
HEATING_OTHER = ('getZoneHVACBaseboardConvectiveElectrics',
                 'getZoneHVACBaseboardConvectiveWaters', 'getBoilerHotWaters')
COOLING_COILS = ('getCoilCoolingDXSingleSpeeds', 'getCoilCoolingDXMultiSpeeds',
                 'getCoilCoolingDXTwoSpeeds', 'getCoilCoolingWaters')
COOLING_OTHER = ('getChillerElectricEIRs',)


def _off(coil):
    from btap._compat import opt
    schedule = coil.availabilitySchedule()
    schedule = opt(schedule) if hasattr(schedule, 'is_initialized') else schedule
    return schedule is not None and 'Always Off' in schedule.nameString()


def active(model, coils, other):
    """``{getter: count}`` of equipment that can deliver the service."""
    out = {}
    for getter in coils:
        n = sum(1 for c in getattr(model, getter)() if not _off(c))
        if n:
            out[getter] = n
    for getter in other:
        n = len(getattr(model, getter)())
        if n:
            out[getter] = n
    return out


def heating(model):
    return active(model, HEATING_COILS, HEATING_OTHER)


def cooling(model):
    return active(model, COOLING_COILS, COOLING_OTHER)


def reference(row, code, kind, storeys, refrigerated=False):
    import btap.modeling as modeling
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    from tests.necb.hvac_helpers import load_fixture, sorted_zones
    model = load_fixture()
    modeling.build_system(model, row, sorted_zones(model))
    names = [z.nameString() for z in model.getThermalZones()]
    building = {'storeys': storeys, 'zone_types': {n: kind for n in names},
                'winter_design_temp_c': -20}
    if refrigerated:
        building['refrigerated_zones'] = names
    audit = AuditLog()
    return hvac.reference_hvac(model, code=code, building=building, audit=audit), audit


def d115(audit):
    return [e for e in audit.entries if 'D-115' in (e.get('ruling') or '')]


@needs_sdk
class TestAnUnheatedBlockGetsNoHeating(unittest.TestCase):

    def check(self, result, audit, system):
        self.assertEqual({system}, {a.reference_system for a in result.assignments})
        self.assertEqual({}, heating(result.model), 'no heating equipment')
        self.assertTrue(cooling(result.model), 'the cooling it has is kept')
        self.assertEqual({None}, {a.energy_type for a in result.assignments},
                         'no heating energy type is elected')
        self.assertFalse([e for e in audit.entries
                          if 'electric reference assumed' in e['action']])

    def test_every_built_family(self):
        for code in CODES:
            for label, kind, storeys, refrigerated, system in FAMILIES:
                with self.subTest(code=code, family=label):
                    result, audit = reference(UNHEATED, code, kind, storeys, refrigerated)
                    self.check(result, audit, system)
                    self.assertTrue([e for e in d115(audit) if e['level'] == 'decision'])

    def test_through_the_wall_and_system_5(self):
        for code in CODES:
            with self.subTest(code=code, family='through-the-wall'):
                result, audit = reference(UNHEATED, code, 'multi-unit residential', 3)
                self.assertEqual({'through_the_wall'}, {a.action for a in result.assignments})
                self.check(result, audit, 1)
            with self.subTest(code=code, family='System 5'):
                result, audit = reference(UNHEATED, code, 'warehouse', 1, refrigerated=True)
                self.check(result, audit, 5)
            with self.subTest(code=code, family='System 2'):
                result, audit = reference(UNHEATED, code, 'ice rink', 1)
                self.check(result, audit, 2)


@needs_sdk
class TestAnUncooledBlockGetsNoCooling(unittest.TestCase):

    def test_every_built_family(self):
        for code in CODES:
            for label, kind, storeys, refrigerated, system in FAMILIES:
                with self.subTest(code=code, family=label):
                    result, audit = reference(UNCOOLED, code, kind, storeys, refrigerated)
                    self.assertEqual({system}, {a.reference_system for a in result.assignments})
                    self.assertEqual({}, cooling(result.model), 'no cooling equipment')
                    self.assertTrue(heating(result.model), 'the heating it has is kept')
                    self.assertEqual({'gas'}, {a.energy_type for a in result.assignments})

    def test_residential_heated_only_system_1(self):
        for code in CODES:
            with self.subTest(code=code):
                result, _audit = reference(UNCOOLED, code, 'multi-unit residential', 3)
                self.assertEqual({1}, {a.reference_system for a in result.assignments})
                self.assertEqual({}, cooling(result.model))
                self.assertTrue(heating(result.model))

    def test_a_reference_heat_pump_keeps_its_cooling_section_off(self):
        for code in CODES:
            with self.subTest(code=code):
                result, _audit = reference(UNCOOLED_HEAT_PUMP, code, 'office', 2)
                self.assertEqual({'hp'}, {a.reference_system for a in result.assignments})
                self.assertEqual({}, cooling(result.model))
                self.assertTrue(result.model.getCoilCoolingDXMultiSpeeds(),
                                'the placeholder exists, always-off')
                self.assertTrue(heating(result.model))

    def test_systems_2_and_5_cannot_be_uncooled_and_withhold(self):
        for code in CODES:
            for kind, refrigerated, system in (('warehouse', True, 5), ('ice rink', False, 2)):
                with self.subTest(code=code, system=system):
                    result, audit = reference(UNCOOLED, code, kind, 1, refrigerated)
                    self.assertEqual({system}, {a.reference_system for a in result.assignments})
                    limits = [lim for lim in result.target_limitations
                              if lim['reason'] == 'presence_not_expressible']
                    self.assertEqual(1, len(limits))
                    self.assertEqual(['cooling'], limits[0]['service'])
                    self.assertTrue([e for e in d115(audit) if e['level'] == 'warning'])

    def test_the_limitation_withholds_the_determination_per_edition(self):
        from types import SimpleNamespace

        from btap.audit import AuditLog
        from btap.codes.necb import path as necb_path
        cause = {'reason': 'presence_not_expressible', 'blocks': ['Thermal Zone 1'],
                 'service': ['cooling'], 'reference_systems': ['5']}
        for code, article in (('necb2020', '8.4.4.1.(5)'), ('necb2025', '8.4.5.1.(5)')):
            with self.subTest(code=code):
                run = SimpleNamespace(compliant=True, report={}, audit=AuditLog(), state={})
                necb_path._record_reference_limitations(run, [cause])
                necb_path._refuse_determination(run, run.state['target_not_established'], code)
                self.assertIsNone(run.compliant)
                block = run.report['no_determination']
                self.assertEqual((article, 'D-115'), (block['article'], block['ruling']))
                warning = next(w for w in run.audit.warnings
                               if 'NO DETERMINATION' in str(w.get('action')))
                self.assertEqual((article, 'D-115'), (warning['article'], warning['ruling']))


@needs_sdk
class TestAHeatedAndCooledBlockIsUnchanged(unittest.TestCase):

    def test_control(self):
        for code in CODES:
            for label, kind, storeys, _refrigerated, system in FAMILIES:
                with self.subTest(code=code, family=label):
                    result, audit = reference(HEATED_AND_COOLED, code, kind, storeys)
                    self.assertEqual({system}, {a.reference_system for a in result.assignments})
                    self.assertTrue(heating(result.model))
                    self.assertTrue(cooling(result.model))
                    self.assertEqual([], d115(audit))


if __name__ == '__main__':
    unittest.main()
