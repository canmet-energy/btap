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
                self.assertEqual((article, 'D-115', 'AHJ-30'),
                                 (block['article'], block['ruling'], block['ahj']))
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


def _air_loop_with(component_factory):
    """The five-zone fixture's first zone on a bare air loop carrying ONE
    supply component, built by `component_factory(model)`. Returns the model
    and the characterized group of that loop."""
    import openstudio

    import btap.modeling as modeling
    from tests.necb.hvac_helpers import load_fixture, sorted_zones
    model = load_fixture()
    zone = sorted_zones(model)[0]
    loop = openstudio.model.AirLoopHVAC(model)
    loop.setName('Probe Loop')
    fan = openstudio.model.FanConstantVolume(model)
    fan.addToNode(loop.supplyOutletNode())
    component = component_factory(model)
    component.addToNode(loop.supplyInletNode())
    loop.addBranchForZone(
        zone, openstudio.model.AirTerminalSingleDuctConstantVolumeNoReheat(
            model, model.alwaysOnDiscreteSchedule()).to_StraightComponent())
    facts = modeling.characterize(model, audit=None)
    group = next(g for g in facts['zone_groups'] if g['air_loop'] == 'Probe Loop')
    return model, group


def _coil_cooling_dx(model):
    import openstudio
    mode = openstudio.model.CoilCoolingDXCurveFitOperatingMode(model)
    performance = openstudio.model.CoilCoolingDXCurveFitPerformance(model, mode)
    return openstudio.model.CoilCoolingDX(model, performance)


def _in_unitary(model):
    import openstudio
    unitary = openstudio.model.AirLoopHVACUnitarySystem(model)
    unitary.setCoolingCoil(openstudio.model.CoilSystemCoolingDXHeatExchangerAssisted(model))
    return unitary


#: Cooling components the classifier recognises since Fable's review of PR
#: #280, by constructor. Each must read as COOLED with nothing unclassified.
NEWLY_RECOGNISED_COOLING = {
    'EvaporativeCoolerIndirectResearchSpecial':
        lambda m: __import__('openstudio').model.EvaporativeCoolerIndirectResearchSpecial(m),
    'CoilCoolingDXTwoStageWithHumidityControlMode':
        lambda m: __import__('openstudio').model.CoilCoolingDXTwoStageWithHumidityControlMode(m),
    'CoilCoolingDXSingleSpeedThermalStorage':
        lambda m: __import__('openstudio').model.CoilCoolingDXSingleSpeedThermalStorage(m),
    'CoilCoolingDX': _coil_cooling_dx,
    # This wrapper does not sit bare on an air loop (`addToNode` refuses it);
    # it is a unitary system's cooling coil, which is where it is probed.
    'CoilSystemCoolingDXHeatExchangerAssisted': _in_unitary,
    'CoilSystemCoolingWaterHeatExchangerAssisted':
        lambda m: __import__('openstudio').model.CoilSystemCoolingWaterHeatExchangerAssisted(m),
    'CoilSystemCoolingWater':
        lambda m: __import__('openstudio').model.CoilSystemCoolingWater(m),
}


@needs_sdk
class TestAbsenceIsAPositiveFinding(unittest.TestCase):
    """Fable's review of PR #280: `cooled` False used to mean only "no scanner
    recognised a cooling component". Since D-115 strips the reference's
    cooling on it, a classifier miss must withhold, never strip."""

    def test_each_newly_recognised_cooling_component_reads_as_cooled(self):
        for name, factory in NEWLY_RECOGNISED_COOLING.items():
            with self.subTest(component=name):
                _model, group = _air_loop_with(factory)
                self.assertTrue(group['cooled'], name)
                self.assertEqual([], group['unclassified_conditioning'])

    def test_a_component_that_conditions_nothing_is_not_counted(self):
        import openstudio
        _model, group = _air_loop_with(
            lambda m: openstudio.model.HeatExchangerAirToAirSensibleAndLatent(m))
        self.assertEqual([], group['unclassified_conditioning'])

    def _uncooled_with_ideal_loads(self):
        import openstudio

        import btap.modeling as modeling
        from tests.necb.hvac_helpers import load_fixture, sorted_zones
        model = load_fixture()
        modeling.build_system(model, UNCOOLED, sorted_zones(model))
        for zone in sorted_zones(model):
            openstudio.model.ZoneHVACIdealLoadsAirSystem(model).addToThermalZone(zone)
        return model

    def test_an_unrecognised_conditioning_component_is_recorded(self):
        import btap.modeling as modeling
        facts = modeling.characterize(self._uncooled_with_ideal_loads(), audit=None)
        recorded = {t for g in facts['zone_groups'] for t in g['unclassified_conditioning']}
        self.assertEqual({'OS_ZoneHVAC_IdealLoadsAirSystem'}, recorded)

    def test_it_withholds_and_strips_nothing(self):
        from btap.audit import AuditLog
        from btap.codes.necb import hvac
        for code in CODES:
            with self.subTest(code=code):
                model = self._uncooled_with_ideal_loads()
                names = [z.nameString() for z in model.getThermalZones()]
                audit = AuditLog()
                result = hvac.reference_hvac(
                    model, code=code, audit=audit,
                    building={'storeys': 2, 'zone_types': {n: 'office' for n in names},
                              'winter_design_temp_c': -20})
                self.assertTrue(cooling(result.model), 'the reference keeps its cooling')
                limits = [lim for lim in result.target_limitations
                          if lim['reason'] == 'presence_not_established']
                self.assertEqual(1, len(limits))
                self.assertEqual(['OS_ZoneHVAC_IdealLoadsAirSystem'],
                                 limits[0]['unclassified_conditioning'])
                warned = [e for e in d115(audit) if e['level'] == 'warning']
                self.assertEqual({'AHJ-31'}, {e.get('ahj') for e in warned})

    def test_the_limitation_withholds_per_edition_citing_AHJ_31(self):
        from types import SimpleNamespace

        from btap.audit import AuditLog
        from btap.codes.necb import path as necb_path
        cause = {'reason': 'presence_not_established', 'blocks': ['Thermal Zone 1'],
                 'unclassified_conditioning': ['OS_ZoneHVAC_IdealLoadsAirSystem']}
        for code, article in (('necb2020', '8.4.4.1.(5)'), ('necb2025', '8.4.5.1.(5)')):
            with self.subTest(code=code):
                run = SimpleNamespace(compliant=True, report={}, audit=AuditLog(), state={})
                necb_path._record_reference_limitations(run, [cause])
                necb_path._refuse_determination(run, run.state['target_not_established'], code)
                self.assertIsNone(run.compliant)
                block = run.report['no_determination']
                self.assertEqual((article, 'D-115', 'AHJ-31'),
                                 (block['article'], block['ruling'], block['ahj']))


def _probe_loop(model, *, supply=None, outdoor_air=None):
    """Thermal Zone 1 on a probe air loop: `supply(model)` on the supply path
    (optional) and `outdoor_air(model)` in its OUTDOOR-AIR stream."""
    import openstudio

    from tests.necb.hvac_helpers import sorted_zones
    zone = sorted_zones(model)[0]
    loop = openstudio.model.AirLoopHVAC(model)
    loop.setName('Probe Loop')
    openstudio.model.FanConstantVolume(model).addToNode(loop.supplyOutletNode())
    if supply is not None:
        supply(model).addToNode(loop.supplyInletNode())
    oa = openstudio.model.AirLoopHVACOutdoorAirSystem(
        model, openstudio.model.ControllerOutdoorAir(model))
    oa.addToNode(loop.supplyInletNode())
    if outdoor_air is not None:
        outdoor_air(model).addToNode(oa.outboardOANode().get())
    loop.addBranchForZone(zone, openstudio.model.AirTerminalSingleDuctConstantVolumeNoReheat(
        model, model.alwaysOnDiscreteSchedule()).to_StraightComponent())
    return zone.nameString()


def _probe_reference(code, **components):
    from btap.audit import AuditLog
    from btap.codes.necb import hvac
    from tests.necb.hvac_helpers import load_fixture
    model = load_fixture()
    zone = _probe_loop(model, **components)
    names = [z.nameString() for z in model.getThermalZones()]
    audit = AuditLog()
    result = hvac.reference_hvac(
        model, code=code, audit=audit,
        building={'storeys': 2, 'zone_types': {n: 'office' for n in names},
                  'winter_design_temp_c': -20})
    block = [a for a in result.assignments if zone in a.zones]
    return result, block, audit


def _electric_coil(m):
    import openstudio
    return openstudio.model.CoilHeatingElectric(m)


def _dx_coil(m):
    import openstudio
    return openstudio.model.CoilCoolingDXSingleSpeed(m)


def _user_defined(m):
    import openstudio
    return openstudio.model.CoilUserDefined(m)


@needs_sdk
class TestTheOutdoorAirStreamCounts(unittest.TestCase):
    """Fable's re-review of PR #280: the OA system came back from the supply
    scan as ONE object, so a preheat or precool coil in its stream read as
    absent and the reference was stripped. A coil in the OA stream conditions
    the air delivered to the block, so it counts toward the block's presence
    of heating or cooling (D-115)."""

    def test_an_OA_preheat_coil_makes_the_block_heated_and_is_not_stripped(self):
        for code in CODES:
            with self.subTest(code=code):
                result, block, _audit = _probe_reference(
                    code, supply=_dx_coil, outdoor_air=_electric_coil)
                self.assertEqual(1, len(block))
                self.assertNotEqual('none', (block[0].config or {}).get('heating'))
                self.assertTrue(heating(result.model))

    def test_an_OA_precool_coil_makes_the_block_cooled_and_is_not_stripped(self):
        for code in CODES:
            with self.subTest(code=code):
                result, block, _audit = _probe_reference(
                    code, supply=_electric_coil, outdoor_air=_dx_coil)
                self.assertEqual(1, len(block))
                self.assertNotEqual('none', (block[0].config or {}).get('cooling'))
                self.assertTrue(cooling(result.model))

    def test_an_unknown_OA_component_withholds(self):
        for code in CODES:
            with self.subTest(code=code):
                result, block, _audit = _probe_reference(
                    code, supply=_dx_coil, outdoor_air=_user_defined)
                self.assertNotEqual('none', (block[0].config or {}).get('heating'))
                limits = [lim for lim in result.target_limitations
                          if lim['reason'] == 'presence_not_established']
                self.assertEqual(['OS_Coil_UserDefined'],
                                 limits[0]['unclassified_conditioning'])

    def test_an_unknown_component_on_an_otherwise_unconditioned_block_withholds(self):
        result, block, _audit = _probe_reference('necb2020', outdoor_air=_user_defined)
        self.assertEqual([], block, 'the block reads as unconditioned and is skipped')
        limits = [lim for lim in result.target_limitations
                  if lim['reason'] == 'presence_not_established']
        self.assertEqual(1, len(limits), 'but it is not silently dropped')


@needs_sdk
class TestTheShippedCatalogueIsFullyClassified(unittest.TestCase):
    """Fable's sweep, pinned: every shipped catalogue row characterises with
    NO unclassified conditioning, so D-115 never withholds on a system this
    library builds itself."""

    def test_every_row(self):
        import warnings

        import btap.modeling as modeling
        from btap.modeling.hvac import catalog
        from tests.necb.hvac_helpers import load_fixture, sorted_zones
        rows = catalog.rows()
        self.assertGreater(len(rows), 100)
        found = {}
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            for row in rows:
                model = load_fixture()
                modeling.build_system(model, row['id'], sorted_zones(model))
                facts = modeling.characterize(model, audit=None)
                types = sorted({t for g in facts['zone_groups']
                                for t in g['unclassified_conditioning']})
                if types:
                    found[row['id']] = types
        self.assertEqual({}, found)


if __name__ == '__main__':
    unittest.main()
