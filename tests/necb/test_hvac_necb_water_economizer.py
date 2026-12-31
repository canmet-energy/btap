"""8.4.4.12 / 8.4.5.12 Table -12 -> 5.2.2.9 (D-56): reference systems 2 and 5 get a
WATER-side economizer, not the air economizer of 5.2.2.8.

5.2.2.9.(1) — chilling the distribution fluid by direct/indirect EVAPORATION —
requires capability for 100% of the cooling load at outdoor WET-BULB <= 7 C.
(2) — by SENSIBLE heat transfer — uses outdoor DRY-BULB <= 10 C. The reference
rejects heat through an evaporative tower, so (1) binds.

Before D-56 `_apply_economizers` warned and returned for systems 2/5, the OA
controller stayed NoEconomizer, and check_part5 then flagged the very same loop for
having no economizer.

The gate at the bottom is the one that matters: EnergyPlus must actually
FREE-COOL below the 7 C wet-bulb capability point."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import openstudio

import btap.modeling as modeling
from btap._compat import opt
from btap.audit import AuditLog
from btap.codes import resolve
from btap.codes.necb import hvac
from btap.codes.necb.hvac import efficiency
from btap.simulation import runner
from tests.necb.hvac_helpers import attach_weather, load_fixture, sorted_zones
from tests.support import add_identical_temperature_limits, needs_engine, needs_sdk

# The shared DDY carries many design days; an unfiltered hourly series is mostly
# design-day hours, which are not the weather the criterion is about.
#
# Port note: Ruby writes `t.WarmupFlag = 0`. The EnergyPlus the Python engine
# provisions records WarmupFlag as NULL (not 0) on every Time row, so the literal
# comparison excludes EVERYTHING and the series comes back empty — a silently
# vacuous gate. `IS NULL` is accepted alongside 0: same intent (drop warmup rows),
# robust to both conventions.
RUN_PERIOD = ('t.EnvironmentPeriodIndex IN (SELECT EnvironmentPeriodIndex FROM '
              'EnvironmentPeriods WHERE EnvironmentType = 3) '
              'AND (t.WarmupFlag = 0 OR t.WarmupFlag IS NULL)')


@needs_sdk
class TestNecbWaterEconomizer(unittest.TestCase):

    def sys2_proposed(self):
        """a data centre above the 20 kW cooling threshold selects reference System 2"""
        model = load_fixture()
        modeling.build_system(model, 'PSZ RTU Electric and DX Coils and Electric Baseboard',
                              sorted_zones(model))
        for c in model.getCoilCoolingDXSingleSpeeds():
            c.setRatedTotalCoolingCapacity(30_000.0)
        return model

    def reference(self, model, types, code='necb2020', storeys=1):
        audit = AuditLog()
        result = hvac.reference_hvac(
            model, code=code,
            building={'storeys': storeys,
                      'zone_types': {z.nameString(): types for z in model.getThermalZones()}},
            audit=audit)
        return result, audit

    def sys2_reference(self, code='necb2020'):
        return self.reference(self.sys2_proposed(), 'Data centre', code=code)

    @staticmethod
    def d56(audit):
        return [e for e in audit.entries if 'D-56' in str(e.get('ruling') or '')]

    # ---- topology ----

    def test_system_2_reference_gets_a_water_side_economizer(self):
        result, audit = self.sys2_reference()
        self.assertEqual([2], sorted({a.reference_system for a in result.assignments}),
                         'precondition: System 2')
        hxs = result.model.getHeatExchangerFluidToFluids()
        self.assertEqual(1, len(hxs), 'one economizer heat exchanger on the chilled-water plant')
        hx = hxs[0]

        chw = next((loop for loop in result.model.getPlantLoops()
                    if loop.nameString() == 'Chilled Water Loop'), None)
        cw = next((loop for loop in result.model.getPlantLoops()
                   if loop.nameString() == 'Condenser Water Loop'), None)
        self.assertIsNotNone(chw)
        self.assertIsNotNone(cw)
        self.assertTrue(len(chw.supplyComponents(
            openstudio.model.HeatExchangerFluidToFluid.iddObjectType())),
            'the exchanger is SUPPLY equipment on the chilled-water loop (the load)')
        self.assertTrue(len(cw.demandComponents(
            openstudio.model.HeatExchangerFluidToFluid.iddObjectType())),
            'and DEMAND equipment on the condenser loop (the evaporatively-cooled source)')

        entry = next((e for e in self.d56(audit)
                      if 'water-side economizer built' in e['action']), None)
        self.assertIsNotNone(entry)
        self.assertEqual('decision', entry['level'])
        self.assertEqual('8.4.4.12. (Table -12 -> 5.2.2.9)', entry['article'])
        self.assertEqual(7.0, entry['inputs']['capability_wet_bulb_c'])
        self.assertIsNotNone(hx)

    def test_system_2_make_up_air_unit_is_full_outdoor_air_with_a_load_reset(self):
        # D-138: Note (2)'s ventilation system is a 100% outdoor-air MAU sized
        # on the ventilation requirement, its supply reset by load (18.(3)(a))
        for code, prefix in (('necb2020', '8.4.4'), ('necb2025', '8.4.5')):
            with self.subTest(code=code):
                result, audit = self.sys2_reference(code)
                loops = result.model.getAirLoopHVACs()
                self.assertEqual(1, len(loops))
                loop = loops[0]
                sizing = loop.sizingSystem()
                self.assertEqual('VentilationRequirement', sizing.typeofLoadtoSizeOn())
                self.assertTrue(sizing.allOutdoorAirinCooling() and sizing.allOutdoorAirinHeating())
                controller = loop.airLoopHVACOutdoorAirSystem().get().getControllerOutdoorAir()
                self.assertEqual(result.model.alwaysOnDiscreteSchedule().handle(),
                                 controller.minimumFractionofOutdoorAirSchedule().get().handle())
                warmest = result.model.getSetpointManagerWarmests()
                self.assertEqual(1, len(warmest))
                self.assertEqual((13.0, 20.0), (warmest[0].minimumSetpointTemperature(),
                                                warmest[0].maximumSetpointTemperature()))
                entries = [e for e in audit.entries if e.get('ruling') == 'D-138']
                self.assertEqual(['decision'], [e['level'] for e in entries])
                self.assertEqual(f'Table {prefix}.7.-B Note (2); {prefix}.9.(3); '
                                 f'{prefix}.18.(1); {prefix}.18.(3)', entries[0]['article'])

    def test_system_2_fan_coils_take_no_outdoor_air_beside_the_make_up_air_unit(self):
        # D-139: Note (2)'s single ventilation system; a fan coil that kept its
        # own outdoor air would ventilate its zone a second time
        from btap.audit import AuditLog
        from btap.codes.necb.hvac import reference

        result, audit = self.sys2_reference()
        fan_coils = result.model.getZoneHVACFourPipeFanCoils()
        self.assertTrue(fan_coils)
        self.assertEqual([0.0] * len(fan_coils),
                         [fc.maximumOutdoorAirFlowRate().get() for fc in fan_coils])
        entries = [e for e in audit.entries if e.get('ruling') == 'D-139']
        self.assertEqual(['decision'], [e['level'] for e in entries])
        self.assertEqual(len(fan_coils), entries[0]['inputs']['fan_coils'])

        fan_coils[0].autosizeMaximumOutdoorAirFlowRate()
        drifted = AuditLog()
        loop = result.model.getAirLoopHVACs()[0]
        reference._audit_fan_coil_outdoor_air(loop, entries[0]['article'], drifted)
        self.assertEqual(['warning'], [e['level'] for e in drifted.entries])
        self.assertIn('TAKE THEIR OWN OUTDOOR AIR', drifted.entries[0]['action'])
        self.assertEqual([fan_coils[0].nameString()],
                         drifted.entries[0]['inputs']['fan_coils_with_outdoor_air'])

    # "Capable of ... 100% of the cooling load" is sizing, and the reference never
    # hard-sizes (L-23): sizing factor 1.0 on autosized UA and both design flows.
    def test_economizer_is_sized_for_the_full_design_load_and_never_hard_sized(self):
        result, _ = self.sys2_reference()
        hx = result.model.getHeatExchangerFluidToFluids()[0]
        self.assertTrue(hx.isHeatExchangerUFactorTimesAreaValueAutosized())
        self.assertTrue(hx.isLoopSupplySideDesignFlowRateAutosized())
        self.assertTrue(hx.isLoopDemandSideDesignFlowRateAutosized())
        self.assertAlmostEqual(1.0, hx.sizingFactor(), delta=1e-9)
        self.assertEqual('CoolingSetpointModulated', hx.controlType())
        self.assertEqual('FreeCooling', hx.heatTransferMeteringEndUseType())

    # The control needs a setpoint to modulate onto, and it is the loop's OWN
    # 8.4.4.10.(6) design exit temperature, not an invented number.
    def test_economizer_control_setpoint_is_the_loop_design_exit_temperature(self):
        result, _ = self.sys2_reference()
        hx = result.model.getHeatExchangerFluidToFluids()[0]
        chw = next(loop for loop in result.model.getPlantLoops()
                   if loop.nameString() == 'Chilled Water Loop')
        node = hx.supplyOutletModelObject().get().to_Node().get()
        managers = [m.to_SetpointManagerScheduled().get() for m in node.setpointManagers()
                    if m.to_SetpointManagerScheduled().is_initialized()]
        self.assertEqual(1, len(managers),
                         'the modulated control has a setpoint on the exchanger outlet')
        day = managers[0].schedule().to_ScheduleRuleset().get().defaultDaySchedule()
        self.assertAlmostEqual(chw.sizingPlant().designLoopExitTemperature(),
                               day.values()[0], delta=1e-9)

    # Without the drop while economizing the economizer is inert: a tower held at
    # 29 C is never colder than the chilled-water return. Outside economizing it
    # holds 29 C by fan cycling (8.4.4.11.(6), D-142), and it economizes only with
    # a chilled-water demand, or the gate latches on with no load (#443).
    def test_condenser_holds_29c_and_drops_only_while_economizing_with_demand(self):
        result, audit = self.sys2_reference()
        cw = next(loop for loop in result.model.getPlantLoops()
                  if loop.nameString() == 'Condenser Water Loop')
        managers = cw.supplyOutletNode().setpointManagers()
        self.assertEqual(1, len(managers), 'the constant 29 C setpoint is REPLACED, not stacked')
        reset = managers[0].to_SetpointManagerScheduled()
        self.assertTrue(reset.is_initialized(), 'a scheduled value the economizer gate rewrites')
        schedule = reset.get().schedule().to_ScheduleConstant()
        self.assertTrue(schedule.is_initialized())
        self.assertAlmostEqual(cw.sizingPlant().designLoopExitTemperature(), schedule.get().value(),
                               delta=1e-9, msg='starts at the design exit temperature')
        chw = next(loop for loop in result.model.getPlantLoops()
                   if loop.nameString() == 'Chilled Water Loop')
        lines = next(p for p in result.model.getEnergyManagementSystemPrograms()
                     if p.nameString() == 'BTAP_NECB_WSE_Gate').lines()
        lines = [line.strip() for line in lines]
        sensors = {s.nameString(): (s.keyName(), s.outputVariableOrMeterName())
                   for s in result.model.getEnergyManagementSystemSensors()}
        self.assertEqual(('Environment', 'Site Outdoor Air Wetbulb Temperature'),
                         sensors['BTAP_NECB_WSE_Outdoor_T'],
                         'an evaporative tower tracks the wet bulb, not the dry bulb')
        self.assertEqual((chw.nameString(), 'Plant Supply Side Cooling Demand Rate'),
                         sensors['BTAP_NECB_WSE_Chilled_Demand'])
        low = f'{chw.sizingPlant().designLoopExitTemperature():.12g}'
        high = f'{cw.sizingPlant().designLoopExitTemperature():.12g}'
        self.assertEqual('29', high)
        approach = next(t for t in cw.supplyComponents(
            openstudio.model.CoolingTowerSingleSpeed.iddObjectType())
        ).to_CoolingTowerSingleSpeed().get().designApproachTemperature().get()
        self.assertEqual([
            f'IF ((BTAP_NECB_WSE_Outdoor_T + {approach:.12g} < BTAP_NECB_WSE_Chilled_Return_T) '
            '|| (BTAP_NECB_WSE_Condenser_Supply_T < BTAP_NECB_WSE_Chilled_Return_T)) '
            '&& (BTAP_NECB_WSE_Chilled_Demand > 0)',
            'SET BTAP_NECB_WSE_Available = 1',
            f'SET BTAP_NECB_WSE_Condenser_Setpoint = {low}',
            'ELSE',
            'SET BTAP_NECB_WSE_Available = 0',
            f'SET BTAP_NECB_WSE_Condenser_Setpoint = {high}',
            'ENDIF',
        ], lines, 'the chilled-water setpoint while economizing (#378), else 29 C (D-142)')

        entry = next((e for e in self.d56(audit)
                      if 'condenser loop setpoint' in e['action']), None)
        self.assertIsNotNone(entry)
        self.assertEqual('5.2.2.9.(1); 8.4.4.11.(6)', entry['article'])
        self.assertEqual('D-56 D-142', entry['ruling'])
        self.assertEqual('AHJ-34', entry['ahj'])

    # 8.4.x.11.(6): stated on every tower loop the reference builds, not inherited.
    def test_reference_tower_fan_cycles_to_hold_29c(self):
        for code, article in (('necb2020', '8.4.4.11.(6)'), ('necb2025', '8.4.5.11.(6)')):
            result, audit = self.sys2_reference(code=code)
            towers = result.model.getCoolingTowerSingleSpeeds()
            self.assertEqual(['FanCycling'], [t.capacityControl() for t in towers])
            entries = [e for e in audit.entries
                       if e['action'] == 'reference cooling-tower fan cycles to hold 29 C leaving water']
            self.assertEqual(['Condenser Water Loop'], [e['target'] for e in entries], code)
            self.assertEqual((article, 'D-142', 29.0),
                             (entries[0]['article'], entries[0]['ruling'],
                              entries[0]['inputs']['outlet_water_c']))
            self.assertFalse([w for w in audit.warnings if 'does NOT hold' in w['action']])

    # Sentence (2) is declared inapplicable, not silently ignored.
    def test_sentence_2_sensible_criterion_is_declared_inapplicable(self):
        _, audit = self.sys2_reference()
        entry = next((e for e in self.d56(audit)
                      if 'sensible-transfer criterion' in e['action']), None)
        self.assertIsNotNone(entry)
        self.assertEqual('info', entry['level'])
        self.assertEqual(10.0, entry['inputs']['capability_dry_bulb_c'])

    def test_2025_cites_the_renumbered_article(self):
        _, audit = self.sys2_reference(code='necb2025')
        entry = next((e for e in self.d56(audit)
                      if 'water-side economizer built' in e['action']), None)
        self.assertIsNotNone(entry)
        self.assertEqual('8.4.5.12. (Table -12 -> 5.2.2.9)', entry['article'])

    # ---- articles that must NOT change ----

    # Systems 1/3/4/6 + HP keep the 5.2.2.8 AIR economizer and gain no heat exchanger.
    def test_air_economizer_systems_are_untouched(self):
        model = load_fixture()
        # D-115: a cooled proposed, or the reference has no cooling to economize.
        modeling.build_system(model, 'psz-gas-hwbb-gasboiler', sorted_zones(model))
        result, _ = self.reference(model, 'Office - enclosed')
        self.assertEqual([3], sorted({a.reference_system for a in result.assignments}))
        self.assertEqual(0, len(result.model.getHeatExchangerFluidToFluids()),
                         'no water economizer on an air-economizer system')
        kinds = []
        for loop in result.model.getAirLoopHVACs():
            oa = loop.airLoopHVACOutdoorAirSystem()
            if oa.is_initialized():
                kinds.append(oa.get().getControllerOutdoorAir().getEconomizerControlType())
        self.assertEqual(['DifferentialEnthalpy'], sorted(set(kinds)))

    # 8.4.4.12 is IMPLEMENTED since D-62 closed the 5.2.2.8.(4)-(5) DX staging
    # floor (this pin previously asserted 'partial' and was missed when
    # test_hvac_necb_energy_recovery.py's twin pin moved with the D-62 commit —
    # caught by the 2026-08 clarity-review verification pass).
    def test_8_4_4_12_is_implemented_and_no_longer_warns(self):
        for edition in ('2020', '2025'):
            prefix = '8.4.4' if edition == '2020' else '8.4.5'
            entry = next(a for a in hvac.rules(edition)['article_coverage']['articles']
                         if a['article'] == f'{prefix}.12.')
            self.assertEqual('implemented', entry['status'])
            self.assertNotRegex(str(entry.get('gaps') or ''), r'5\.2\.2\.8\.\(4\)-\(5\)',
                                'the DX staging clauses are closed (D-62) — no longer declared as gaps')
        _, audit = self.sys2_reference()
        coverage = next((e for e in audit.entries
                         if e['step'] == 'coverage' and e.get('article') == '8.4.4.12.'), None)
        self.assertIsNotNone(coverage)
        self.assertEqual('info', coverage['level'])

    # ---- the QAQC checker must stop contradicting the builder ----

    def test_checker_no_longer_flags_a_loop_that_has_a_water_economizer(self):
        result, _ = self.sys2_reference()
        audit = hvac.check_part5(result.model, code='necb2020')
        flagged = [w for w in audit.warnings if 'NO economizer' in w['action']]
        self.assertEqual([], flagged, 'the checker no longer contradicts the reference builder')
        note = next((e for e in audit.entries
                     if 'water-side economizer' in e['action'] and e['step'] == 'check_part5'),
                    None)
        self.assertIsNotNone(note)
        self.assertEqual('info', note['level'])
        self.assertEqual('5.2.2.9.', note['article'])
        self.assertEqual('D-56', note['ruling'])

    # ...but a genuinely un-economized water-cooled loop is STILL a finding.
    def test_checker_still_flags_a_loop_with_no_economizer_at_all(self):
        result, _ = self.sys2_reference()
        for hx in list(result.model.getHeatExchangerFluidToFluids()):
            hx.remove()
        audit = hvac.check_part5(result.model, code='necb2020')
        self.assertTrue(any('NO economizer' in w['action'] for w in audit.warnings),
                        'removing the exchanger restores the 5.2.2.8 finding — the suppression '
                        'is scoped, not blanket')

    # ---- integrated arrangement (#378) ----

    def test_economizer_is_integrated_in_series_after_the_chilled_water_pump(self):
        result, audit = self.sys2_reference()
        hx = result.model.getHeatExchangerFluidToFluids()[0]
        chw = next(loop for loop in result.model.getPlantLoops()
                   if loop.nameString() == 'Chilled Water Loop')
        pump = chw.supplyComponents(openstudio.model.PumpVariableSpeed.iddObjectType())[0]
        self.assertEqual(pump.to_StraightComponent().get().outletModelObject().get().handle(),
                         hx.supplyInletModelObject().get().handle(),
                         'the exchanger precools the whole return, downstream of the pump')
        self.assertEqual(chw.supplySplitter().handle(),
                         hx.supplyOutletModelObject().get().to_Node().get()
                         .outletModelObject().get().handle(),
                         'and upstream of the chiller branches, not on a branch of its own')
        entry = next(e for e in self.d56(audit) if 'water-side economizer built' in e['action'])
        self.assertIn('series', entry['inputs']['arrangement'])

    def test_each_chiller_tracks_its_own_leaving_setpoint(self):
        result, _ = self.sys2_reference()
        chw = next(loop for loop in result.model.getPlantLoops()
                   if loop.nameString() == 'Chilled Water Loop')
        chillers = [c.to_ChillerElectricEIR().get() for c in chw.supplyComponents(
            openstudio.model.ChillerElectricEIR.iddObjectType())]
        self.assertEqual(2, len(chillers))
        for chiller in chillers:
            node = chiller.supplyOutletModelObject().get().to_Node().get()
            managers = [m.to_SetpointManagerScheduled().get() for m in node.setpointManagers()
                        if m.to_SetpointManagerScheduled().is_initialized()]
            self.assertEqual(1, len(managers), chiller.nameString())
            day = managers[0].schedule().to_ScheduleRuleset().get().defaultDaySchedule()
            self.assertAlmostEqual(chw.sizingPlant().designLoopExitTemperature(),
                                   day.values()[0], delta=1e-9)

    def test_economizer_availability_is_gated_once_per_timestep(self):
        result, _ = self.sys2_reference()
        hx = result.model.getHeatExchangerFluidToFluids()[0]
        schedule = opt(hx.availabilitySchedule()).to_ScheduleConstant()
        self.assertTrue(schedule.is_initialized(), 'an EMS-actuated availability schedule')
        actuators = [a for a in result.model.getEnergyManagementSystemActuators()
                     if a.actuatedComponent().is_initialized()
                     and a.actuatedComponent().get().handle() == schedule.get().handle()]
        self.assertEqual(1, len(actuators))
        managers = [m for m in result.model.getEnergyManagementSystemProgramCallingManagers()
                    if m.nameString() == 'BTAP_NECB_WSE_Gate_Manager']
        self.assertEqual(['BeginTimestepBeforePredictor'], [m.callingPoint() for m in managers])

    # #382: two builds of this reference referenced 'Temperature 1' and then
    # 'Temperature 2' from the WSE setpoint schedules, because the SDK took
    # whichever identical limits came first in handle order.
    def test_repeat_builds_use_the_same_temperature_limits(self):
        wse = ('WSE HX Setpoint', 'WSE Chiller Setpoint', 'WSE Condenser Setpoint')
        for _ in range(2):
            model = self.sys2_proposed()
            expected = add_identical_temperature_limits(model)
            result, _ = self.reference(model, 'Data centre')
            found = {}
            for name in wse:
                limits = result.model.getScheduleByName(name).get().scheduleTypeLimits()
                found[name] = limits.get().nameString() if limits.is_initialized() else None
            self.assertEqual(dict.fromkeys(wse, expected), found)

    def test_economizer_loop_chillers_take_constant_flow_and_the_stood_down_one_none(self):
        result, _ = self.sys2_reference()
        ruleset = resolve('necb2020')
        audit = AuditLog()
        for component in result.model.getChillerElectricEIRs():
            component.setReferenceCapacity(100_000.0)
            efficiency._apply_chiller(component, ruleset.rules('hvac_efficiencies'),
                                      ruleset.rules('hvac')['cooling_plant'], audit)
        chillers = {c.nameString().split(' WaterCooled')[0]: c
                    for c in result.model.getChillerElectricEIRs()}
        self.assertEqual({'Primary Chiller', 'Secondary Chiller'}, set(chillers))
        self.assertEqual({'NotModulated'}, {c.chillerFlowMode() for c in chillers.values()},
                         '8.4.4.10.(6)(d): constant-speed primary flow through a running chiller')
        stood_down = chillers['Secondary Chiller']
        self.assertAlmostEqual(efficiency.STOOD_DOWN_CHILLER_FLOW_M3_S,
                               stood_down.referenceChilledWaterFlowRate().get(), delta=1e-12)
        self.assertAlmostEqual(efficiency.STOOD_DOWN_CHILLER_FLOW_M3_S,
                               stood_down.referenceCondenserFluidFlowRate().get(), delta=1e-12)
        self.assertTrue(chillers['Primary Chiller'].isReferenceChilledWaterFlowRateAutosized())
        self.assertEqual(2, len([e for e in self.d56(audit) if 'constant evaporator flow' in e['action']]))

    # ---- D-141: 8.4.x.11.(4)-(5) constant-speed tower pumping ----

    @staticmethod
    def condenser_loop(model):
        return next(loop for loop in model.getPlantLoops()
                    if loop.nameString() == 'Condenser Water Loop')

    def sys6_reference(self, code='necb2020'):
        """a 3-storey water-cooled VAV office selects reference System 6 (no economizer)"""
        model = load_fixture()
        modeling.build_system(model, 'MZ BU RTU Hot Water Heating Coil Scroll Chiller and Hot Water Baseboard',
                              sorted_zones(model))
        result, audit = self.reference(model, 'Office - open plan', code=code, storeys=3)
        self.assertEqual([6], sorted({a.reference_system for a in result.assignments}), 'precondition')
        return result, audit

    def test_every_reference_tower_loop_is_pumped_at_constant_speed(self):
        for code, prefix in (('necb2020', '8.4.4'), ('necb2025', '8.4.5')):
            for build in (self.sys2_reference, self.sys6_reference):
                with self.subTest(code=code, system=build.__name__):
                    result, audit = build(code)
                    cw = self.condenser_loop(result.model)
                    pumps = efficiency._applicable_pumps(cw)
                    self.assertEqual(['OS_Pump_ConstantSpeed'],
                                     [p.iddObjectType().valueName() for p in pumps])
                    self.assertEqual('Intermittent', pumps[0].pumpControlType())
                    self.assertTrue(pumps[0].additionalProperties().hasFeature(
                        efficiency.REFERENCE_CONDENSER_PUMP_FEATURE))
                    entry = next(e for e in audit.entries
                                 if e['action'] == 'reference condenser pump modeled as constant-speed operation')
                    self.assertEqual((f'{prefix}.11.(4)', 'D-141'), (entry['article'], entry['ruling']))

    @needs_engine
    def test_only_the_economizer_loop_tower_loses_free_convection_after_sizing(self):
        result, audit = self.sys2_reference()
        model = attach_weather(result.model)
        tower = self.condenser_loop(model).supplyComponents(
            openstudio.model.CoolingTowerSingleSpeed.iddObjectType())[0].to_CoolingTowerSingleSpeed().get()
        self.assertTrue(any(e['action'] == 'economizer condenser loop tower: free-convection regime off'
                            and e.get('ruling') == 'D-56 D-141' for e in audit.entries))
        # the OpenStudio translator writes the design UA as Autosize only while
        # the free-convection UA is autosized, so the sizing run must see both
        self.assertTrue(tower.isUFactorTimesAreaValueatFreeConvectionAirFlowRateAutosized())
        with tempfile.TemporaryDirectory() as tmp:
            sizing = runner.run_energyplus(model, str(Path(tmp) / 'sizing'), sizing_only=True)
            self.assertTrue(runner.is_clean_run(sizing))
            hvac.apply_efficiencies(model, code='necb2020', audit=AuditLog())
            self.assertEqual(0.0, tower.airFlowRateinFreeConvectionRegime().get())
            self.assertEqual(0.0, tower.uFactorTimesAreaValueatFreeConvectionAirFlowRate().get())
            self.assertAlmostEqual(tower.autosizedUFactorTimesAreaValueatDesignAirFlowRate().get(),
                                   tower.uFactorTimesAreaValueatDesignAirFlowRate().get(), delta=1e-6)
            out = runner.run_energyplus(
                model, str(Path(tmp) / 'annual'), sizing_only=False,
                run_period={'begin_month': 1, 'begin_day': 1, 'end_month': 1, 'end_day': 7})
            self.assertTrue(runner.is_clean_run(out), 'the zeroed tower is accepted by EnergyPlus')
        hvac.prepare_for_resizing(model, audit=AuditLog())
        self.assertTrue(tower.isUFactorTimesAreaValueatDesignAirFlowRateAutosized())
        self.assertTrue(tower.isUFactorTimesAreaValueatFreeConvectionAirFlowRateAutosized())
        self.assertTrue(tower.isAirFlowRateinFreeConvectionRegimeAutosized())

    def test_a_tower_without_the_economizer_is_not_stamped(self):
        result, _ = self.sys6_reference()
        tower = result.model.getCoolingTowerSingleSpeeds()[0]
        self.assertFalse(tower.additionalProperties().hasFeature(efficiency.NO_FREE_CONVECTION_FEATURE))
        result, _ = self.sys2_reference()
        tower = result.model.getCoolingTowerSingleSpeeds()[0]
        self.assertTrue(tower.additionalProperties().hasFeature(efficiency.NO_FREE_CONVECTION_FEATURE))

    def test_the_post_sizing_pass_states_the_sentence_5_flow_and_resizing_releases_it(self):
        for code, prefix in (('necb2020', '8.4.4'), ('necb2025', '8.4.5')):
            with self.subTest(code=code):
                result, _ = self.sys2_reference(code)
                model = result.model
                pump = efficiency._applicable_pumps(self.condenser_loop(model))[0]
                self.assertTrue(pump.isRatedFlowRateAutosized(), 'the reference is handed back ready to size')
                for capacity_w in (100_000.0, 250_000.0):
                    for chiller in model.getChillerElectricEIRs():
                        chiller.setReferenceCapacity(capacity_w)
                    audit = AuditLog()
                    hvac.apply_efficiencies(model, code=code, audit=audit)
                    rejection = sum(c.referenceCapacity().get() * (1.0 + 1.0 / c.referenceCOP())
                                    for c in model.getChillerElectricEIRs())
                    self.assertAlmostEqual(rejection / (995.0 * 4178.0 * 6.0), pump.ratedFlowRate().get(),
                                           delta=1e-9, msg='(5): tower capacity, pure water, 6 C drop')
                    entry = next(e for e in audit.entries if e.get('ruling') == 'D-141'
                                 and e.get('target') == pump.nameString())
                    self.assertEqual(f'{prefix}.11.(4); {prefix}.11.(5)', entry['article'])
                    self.assertEqual(6.0, entry['inputs']['temperature_difference_k'])
                    audit = AuditLog()
                    hvac.prepare_for_resizing(model, audit=audit, code=code)
                    self.assertTrue(pump.isRatedFlowRateAutosized(),
                                    'a re-sizing round recomputes the flow, never freezes a stale one')
                    self.assertTrue(any(e.get('ruling') == 'D-141' for e in audit.entries))

    def test_a_catalogue_built_tower_loop_keeps_its_variable_pump(self):
        model = load_fixture()
        modeling.build_system(model, 'MZ BU RTU Hot Water Heating Coil Scroll Chiller and Hot Water Baseboard',
                              sorted_zones(model))
        for chiller in model.getChillerElectricEIRs():
            chiller.setReferenceCapacity(100_000.0)
        hvac.apply_efficiencies(model, code='necb2020', audit=AuditLog())
        pumps = efficiency._applicable_pumps(self.condenser_loop(model))
        self.assertEqual(['OS_Pump_VariableSpeed'], [p.iddObjectType().valueName() for p in pumps])

    # ---- the capability gate: EnergyPlus must actually free-cool ----

    # 5.2.2.9.(1) verified as CAPABILITY on the plant the pipeline simulates:
    # sizing run, then the post-sizing efficiency pass (pumps, chillers, tower),
    # then April. The plant-demand metric is used because HX/(HX + chiller)
    # cannot see demand that neither met (#378). At wet-bulb 5-7 C the tower's
    # own approach can leave its water above the 7 C setpoint, so the strict
    # per-hour test applies where the condenser water reaching the exchanger
    # is at or below that setpoint; the aggregate covers the whole band.
    @needs_engine
    def test_energyplus_economizer_carries_the_whole_load_below_7c_wet_bulb(self):
        result, _ = self.sys2_reference()
        model = attach_weather(result.model)
        for name in ('Site Outdoor Air Wetbulb Temperature',
                     'Fluid Heat Exchanger Heat Transfer Rate',
                     'Fluid Heat Exchanger Loop Demand Side Inlet Temperature',
                     'Plant Supply Side Cooling Demand Rate',
                     'Plant Supply Side Unmet Demand Rate'):
            openstudio.model.OutputVariable(name, model).setReportingFrequency('Hourly')
        with tempfile.TemporaryDirectory() as tmp:
            sizing = runner.run_energyplus(model, str(Path(tmp) / 'sizing'), sizing_only=True)
            self.assertTrue(runner.is_clean_run(sizing))
            hvac.apply_efficiencies(model, code='necb2020', audit=AuditLog())
            out = runner.run_energyplus(
                model, str(Path(tmp) / 'wse'), sizing_only=False,
                run_period={'begin_month': 4, 'begin_day': 1,
                            'end_month': 4, 'end_day': 30})
            self.assertTrue(runner.is_clean_run(out),
                            'System 2 reference with the 5.2.2.9 water economizer runs cleanly')
            sql = opt(model.sqlFile())
            wb = self.run_period_series(sql, 'Site Outdoor Air Wetbulb Temperature')
            hx = self.run_period_series(sql, 'Fluid Heat Exchanger Heat Transfer Rate')
            condenser = self.run_period_series(
                sql, 'Fluid Heat Exchanger Loop Demand Side Inlet Temperature')
            demand = self.run_period_series(
                sql, 'Plant Supply Side Cooling Demand Rate', 'CHILLED WATER LOOP')
            unmet = self.run_period_series(
                sql, 'Plant Supply Side Unmet Demand Rate', 'CHILLED WATER LOOP')
        n = min(len(wb), len(hx), len(condenser), len(demand), len(unmet))
        self.assertGreater(n, 100, 'a full month of hourly data')

        band = [{'wb': wb[i], 'hx': hx[i], 'condenser': condenser[i], 'load': demand[i],
                 'unmet': unmet[i]} for i in range(n)]
        band = [r for r in band if r['load'] > 100.0 and r['wb'] <= 7.0]
        self.assertGreater(len(band), 20, 'the run period must contain loaded hours at or below 7 C wet-bulb')
        share = sum(r['hx'] for r in band) / sum(r['load'] for r in band)
        self.assertGreater(share, 0.99, 'the economizer carries the band, not the chiller')
        self.assertEqual([], [r for r in band if r['unmet'] < -100.0],
                         'no chilled-water demand is left unmet in the band')
        cold = [r for r in band if r['condenser'] <= 7.0]
        self.assertTrue(cold, 'the tower reaches the chilled-water setpoint in some loaded hours')
        short = [r for r in cold if r['load'] - r['hx'] > max(0.01 * r['load'], 150.0)]
        self.assertEqual([], short,
                         f'5.2.2.9.(1): {len(short)} of {len(cold)} in-band hours with condenser '
                         'water at or below the chilled-water setpoint were NOT carried by the '
                         'economizer')

    @staticmethod
    def run_period_series(sql, name, key=None):
        query = ('SELECT d.Value FROM ReportData d '
                 'JOIN ReportDataDictionary dd ON '
                 'd.ReportDataDictionaryIndex = dd.ReportDataDictionaryIndex '
                 'JOIN Time t ON t.TimeIndex = d.TimeIndex '
                 f"WHERE dd.Name = '{name}' AND dd.ReportingFrequency = 'Hourly' "
                 f'AND {RUN_PERIOD}')
        if key:
            query += f" AND dd.KeyValue = '{key}'"
        query += ' ORDER BY d.TimeIndex'
        value = sql.execAndReturnVectorOfDouble(query)
        return list(value.get()) if value.is_initialized() else []


if __name__ == '__main__':
    unittest.main()
