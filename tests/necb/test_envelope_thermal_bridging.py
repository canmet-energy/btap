"""P3b gate: NECB 3.1.1.7 effective transmittance via TBD — assemblies are
uprated so the derated Ut meets the table targets; unavailability/omission is
loud, never silent.

Port of btap-necb/test/test_envelope_thermal_bridging.rb, plus the M7
(D-79 Option A) gates: the engine is py-tbd's ``tbd-3.5.2-compat`` branch —
verified against the SAME Ruby TBD 3.5.2 / OSut 0.8.2 baseline the family's
oracle is frozen on — and its identity is asserted, so a silently different
engine cannot compare different physics against the frozen goldens.
BTAP_TBD_REQUIRED=1 turns the engine's absence from a skip into a failure
(CI's verify job sets it)."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from tests.necb.support import load_raw_fixture, needs_sdk
from tests.support import needs_tbd

ROOF_TARGET = 0.156


def _roof_set(model):
    """``(area-weighted U-factor, lowest U-factor)`` over EVERY outdoor roof,
    films included (NECB 1.4.1.2 overall transmittance; `surface.uFactor()`).

    TBD's "all roof constructions" uprate sizes the SHARED construction so the
    roof SET meets the effective target. Per-surface derated copies of the
    perimeter roofs stay above it and the uprated core roof sits below. The
    first version of these tests checked ONE roof (``next(...)`` over
    `getSurfaces()`) by its film-less conductance. That roof was the uprated
    core roof only because of the fixture's object order: a cloned fixture
    (#304 step 2) iterates differently and put a perimeter roof first, at
    0.1717, while the set's effective U was unchanged at 0.1560. The check is
    now order-free and in the target's own terms."""
    from btap._compat import opt
    roofs = [s for s in model.getSurfaces()
             if s.outsideBoundaryCondition() == 'Outdoors'
             and s.surfaceType() == 'RoofCeiling']
    assert roofs, 'no outdoor roofs'
    factors = [(s.netArea(), opt(s.uFactor())) for s in roofs]
    assert all(u is not None for _, u in factors), 'a roof has no U-factor'
    area = sum(a for a, _ in factors)
    return sum(a * u for a, u in factors) / area, min(u for _, u in factors)

HDD = 3890


@needs_sdk
class TestThermalBridging(unittest.TestCase):
    @property
    def n(self):
        from btap.codes.necb import envelope
        return envelope

    def test_not_requested_warns(self):
        model = load_raw_fixture()
        audit = self.n.apply_prescriptive(model, code='necb2020', hdd=HDD)
        warning = next((w for w in audit.warnings
                        if 'thermal bridging not requested' in w['action']), None)
        self.assertIsNotNone(warning)
        self.assertEqual('3.1.1.7.', warning['article'])

    def test_unavailable_is_loud(self):
        from btap.audit import AuditLog

        os.environ['OPENSTUDIO_ENVELOPE_DISABLE_TBD'] = '1'
        try:
            audit = AuditLog()
            result = self.n.thermal_bridging.apply(load_raw_fixture(), code='necb2020',
                                                   hdd=HDD, audit=audit)
            self.assertEqual(False, result)
            self.assertTrue(any('NOT accounted' in w['action']
                                and w['article'] == '3.1.1.7.'
                                for w in audit.warnings))
        finally:
            os.environ.pop('OPENSTUDIO_ENVELOPE_DISABLE_TBD', None)

    def test_the_warning_names_the_package_a_user_must_INSTALL(self):
        """#229: the remedy is the part a user acts on, so it must be right.

        The message said "Install tbd". `pip install tbd` installs an UNRELATED
        PyPI package — PyPI blocked the py-tbd name as too similar to it, which
        is why this engine ships as `canmet-tbd`. phylroy: people would not
        know to add the extra. The one place they are told must name it.
        """
        from btap.audit import AuditLog

        os.environ['OPENSTUDIO_ENVELOPE_DISABLE_TBD'] = '1'
        try:
            audit = AuditLog()
            self.n.thermal_bridging.apply(load_raw_fixture(), code='necb2020',
                                          hdd=HDD, audit=audit)
            message = next(w['action'] for w in audit.warnings
                           if w['article'] == '3.1.1.7.')
        finally:
            os.environ.pop('OPENSTUDIO_ENVELOPE_DISABLE_TBD', None)

        # Since D-109 the engine is a default dependency, so the remedy names
        # the engine itself, PINNED: an unpinned `canmet-tbd` could fetch a
        # later release, and upstream 3.6.x changes the physics ~43%.
        from btap.codes.necb.envelope.thermal_bridging import PINNED_TBD_VERSION
        self.assertIn(f"pip install 'canmet-tbd=={PINNED_TBD_VERSION}'", message)
        self.assertNotIn('Install tbd', message,
                         'a bare "tbd" names the wrong PyPI package')

    def test_coverage_manifest_reflects_tbd_status(self):
        for v in ('2020', '2025'):
            art = next(a for a in self.n.rules(v)['article_coverage']['articles']
                       if a['article'] == '3.1.1.7.')
            self.assertEqual('implemented', art['status'])
            self.assertRegex(art['gaps'], r'tbd gem')


@needs_tbd
class TestThermalBridgingEngine(unittest.TestCase):
    """The gates that need the pinned engine (M7)."""

    @property
    def n(self):
        from btap.codes.necb import envelope
        return envelope

    def test_engine_identity_matches_the_option_a_pin(self):
        # A silently different engine (e.g. py-tbd main, which ports upstream
        # 3.6.0 and PARTIALLY uprates where 3.5.2 refuses) would compare
        # different physics against the frozen oracle goldens. The pin is a
        # verification baseline, so its identity is asserted, not assumed.
        import tbd

        tb = self.n.thermal_bridging
        self.assertEqual(tb.PINNED_TBD_VERSION, tbd.VERSION)
        self.assertEqual(tb.PINNED_TBD_VERSION, tbd.UPSTREAM_VERSION)
        self.assertEqual(tb.PINNED_TBD_UPSTREAM_SHA, tbd.UPSTREAM_SHA)
        self.assertEqual("https://github.com/rd2/tbd", tbd.UPSTREAM_REPO)
        # the engine's own dependency versions are part of the baseline
        # identity (the compat branch pins them exactly; review, 2026-08-28)
        from importlib.metadata import version
        self.assertEqual("0.9.1", version("osut"))
        self.assertEqual("0.4.0", version("oslg"))

    def test_uprate_derate_meets_effective_targets(self):
        # The Ruby gate, verbatim: with tbd available,
        # apply_prescriptive(thermal_bridging='efficient (BETBG)') must log a
        # thermal_bridging decision citing Σψ, land the derated roof U
        # at/below 0.156, and surface TBD's 'Unable to uprate' refusal on
        # this fixture's tiny walls as an audit WARNING.
        from btap.audit import AuditLog

        model = load_raw_fixture()
        audit = self.n.apply_prescriptive(model, code='necb2020', hdd=HDD,
                                          thermal_bridging='efficient (BETBG)',
                                          audit=AuditLog())

        decision = next((e for e in audit.entries
                         if e['step'] == 'thermal_bridging'
                         and e['level'] == 'decision'), None)
        self.assertIsNotNone(decision, 'TBD uprate/derate decision logged')
        self.assertGreater(decision['inputs']['surfaces_derated'], 0)
        self.assertRegex(decision['article'], 'Σψ')

        # ROOFS: uprating succeeds -- the roof SET's effective U lands at/below
        # the target, and the shared construction was uprated below it
        set_u, lowest = _roof_set(model)
        self.assertLessEqual(set_u, ROOF_TARGET + 1e-3,
                             f'the derated roof set U ({round(set_u, 4)}) meets the '
                             f'effective target {ROOF_TARGET}')
        self.assertLess(lowest, ROOF_TARGET - 0.01,
                        'no roof construction was uprated below the target')

        # WALLS: this fixture's tiny walls have edge losses alone above the
        # target — physically infeasible — and TBD's refusal must be LOUD
        infeasible = next((w for w in audit.warnings
                           if 'Unable to uprate' in w['action']), None)
        self.assertIsNotNone(infeasible,
                             'infeasible uprate must surface as a warning')

        per_surface = [e for e in audit.entries
                       if 'surface derated' in e['action']]
        self.assertTrue(per_surface,
                        'per-surface derating evidence in the audit')

    def test_excluded_interzone_surface_keeps_shared_assembly_unchanged(self):
        import openstudio

        from btap.audit import AuditLog
        from btap.codes import resolve
        from btap.codes.necb.envelope import thermal_bridging

        def floor_print(z, x0=0.0):
            points = openstudio.Point3dVector()
            for x, y in ((x0, 0), (x0, 10), (x0 + 10, 10), (x0 + 10, 0)):
                points.append(openstudio.Point3d(x, y, z))
            return points

        model = openstudio.model.Model()
        lower = openstudio.model.Space.fromFloorPrint(
            floor_print(0.0), 3.0, model).get()
        upper = openstudio.model.Space.fromFloorPrint(
            floor_print(3.0), 3.0, model).get()
        roof_space = openstudio.model.Space.fromFloorPrint(
            floor_print(0.0, 20.0), 3.0, model).get()
        spaces = openstudio.model.SpaceVector()
        for space in (lower, upper, roof_space):
            spaces.append(space)
        openstudio.model.matchSurfaces(spaces)

        for space in (lower, roof_space):
            zone = openstudio.model.ThermalZone(model)
            space.setThermalZone(zone)
            setpoint = openstudio.model.ScheduleConstant(model)
            setpoint.setValue(20.0)
            thermostat = openstudio.model.ThermostatSetpointDualSetpoint(model)
            thermostat.setHeatingSetpointTemperatureSchedule(setpoint)
            thermostat.setCoolingSetpointTemperatureSchedule(setpoint)
            zone.setThermostatSetpointDualSetpoint(thermostat)

        concrete = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumRough', 0.2, 1.5, 2200, 900)
        insulation = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.1, 0.04, 30, 1200)
        tile = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.02, 0.05, 800, 900)
        shared = openstudio.model.Construction(model)
        shared.setLayers([concrete, insulation, tile])
        reverse = openstudio.model.Construction(model)
        reverse.setLayers([tile, insulation, concrete])
        for surface in model.getSurfaces():
            surface.setConstruction(shared)

        ceiling = next(
            surface for surface in lower.surfaces()
            if surface.outsideBoundaryCondition() == 'Surface'
            and surface.surfaceType() == 'RoofCeiling')
        ceiling.setName('Interzone ceiling')
        floor = ceiling.adjacentSurface().get()
        floor.setName('Interzone floor')
        floor.setConstruction(reverse)
        roof = next(
            surface for surface in roof_space.surfaces()
            if surface.outsideBoundaryCondition() == 'Outdoors'
            and surface.surfaceType() == 'RoofCeiling')
        roof.setName('Target roof')
        unthermostated_wall = next(
            surface for surface in upper.surfaces()
            if surface.outsideBoundaryCondition() == 'Outdoors'
            and surface.surfaceType() == 'Wall')
        unthermostated_wall.setName('In-scope wall without setpoints')

        original_layers = tuple(layer.nameString()
                                for layer in ceiling.construction().get()
                                .to_Construction().get().layers())
        original_conductance = ceiling.construction().get() \
            .to_Construction().get().thermalConductance().get()
        roof_construction = roof.construction().get()
        original_roof_conductance = roof_construction.thermalConductance().get()

        result = thermal_bridging._apply(
            model, resolve('necb2020'), hdd=4670, audit=AuditLog(),
            excluded_surfaces=('Interzone ceiling', 'Interzone floor'))

        self.assertEqual(
            original_layers,
            tuple(layer.nameString() for layer in ceiling.construction().get()
                  .to_Construction().get().layers()))
        self.assertAlmostEqual(
            original_conductance,
            ceiling.construction().get().to_Construction().get()
            .thermalConductance().get(),
            delta=1e-9)
        self.assertLess(
            roof.construction().get().to_Construction().get()
            .thermalConductance().get(),
            original_roof_conductance - 0.01,
            'the shared construction remains eligible for roof uprating')
        self.assertFalse(result['surfaces']['Interzone ceiling']['deratable'])
        self.assertFalse(result['surfaces']['Interzone floor']['deratable'])
        self.assertTrue(
            result['surfaces']['In-scope wall without setpoints']['deratable'],
            'BTAP envelope membership, not thermostat coverage, controls scope')

    def test_reference_envelope_keeps_the_effective_target_after_rebuild(self):
        # The reference path REBUILDS opaque constructions as lightweight
        # assemblies after the prescriptive/TBD step — a later transform
        # erasing the uprate would leave the standalone TBD gate green while
        # the assembled reference silently reverts to clear-field. Assert the
        # FINAL post-rebuild reference still carries the effective roof
        # target.
        from btap.audit import AuditLog

        model = load_raw_fixture()
        audit = AuditLog()
        self.n.reference_envelope(model, code='necb2020', hdd=HDD,
                                  thermal_bridging='efficient (BETBG)',
                                  audit=audit)

        self.assertTrue(any(e['step'] == 'thermal_bridging'
                            and e['level'] == 'decision'
                            for e in audit.entries),
                        'the TBD pass ran inside the reference sequence')
        set_u, lowest = _roof_set(model)
        self.assertLessEqual(
            set_u, ROOF_TARGET + 1e-3,
            f'the FINAL reference roof set (after the lightweight rebuild) must '
            f'still meet the effective target, got {round(set_u, 4)}')
        self.assertLess(
            lowest, ROOF_TARGET - 0.01,
            'nothing downstream may erase the uprate: no roof is uprated below '
            'the target after the rebuild')

    def test_invalid_psi_set_aborts_through_the_real_engine(self):
        # Review finding (2026-08-28), reproduced BEFORE the fix: TBD
        # reports an invalid PSI set by LOGGING fatal and returning a
        # PARTIAL result (status 5, all 30 surfaces present) — and the
        # adapter narrated it as 'assemblies uprated'. The mocked-exception
        # negative control below cannot see that path; this one drives the
        # REAL engine. Fixed Ruby-first (the Ruby module had the identical
        # flaw, pinned by its own test).
        from btap.audit import AuditLog

        audit = AuditLog()
        with self.assertRaises(RuntimeError) as ctx:
            self.n.thermal_bridging.apply(load_raw_fixture(), code='necb2020',
                                          hdd=HDD, psi_set='no such set',
                                          audit=audit)
        self.assertIn('TBD FAILED', str(ctx.exception))
        self.assertIn('NOT been applied', str(ctx.exception))
        self.assertFalse(any(e['step'] == 'thermal_bridging'
                             and e['level'] == 'decision'
                             for e in audit.entries),
                         'no uprated decision may be recorded for a failed run')
        self.assertFalse(any('NOT accounted' in w['action']
                             for w in audit.warnings),
                         'a processing failure must never be relabeled as '
                         'unavailability')

    def test_broken_engine_install_propagates_never_relabels(self):
        # Review finding (2026-08-28): a BROKEN py-tbd installation (a
        # missing/broken transitive dep) must propagate as an error, never
        # take the benign 'tbd is not available' fallback — only absence of
        # the top-level package does. Simulated by making the import of tbd
        # fail from INSIDE (ModuleNotFoundError naming a dependency).
        import builtins
        import sys

        tb = self.n.thermal_bridging
        real_import = builtins.__import__

        def broken(name, *args, **kwargs):
            if name == 'tbd':
                raise ModuleNotFoundError("No module named 'py_topolys'",
                                          name='py_topolys')
            return real_import(name, *args, **kwargs)

        saved_memo = tb._available
        saved_module = sys.modules.pop('tbd', None)
        try:
            tb._available = None
            with mock.patch('builtins.__import__', side_effect=broken):
                with self.assertRaises(ModuleNotFoundError):
                    tb.is_available()
            # absence of tbd ITSELF still takes the benign branch
            def absent(name, *args, **kwargs):
                if name == 'tbd':
                    raise ModuleNotFoundError("No module named 'tbd'",
                                              name='tbd')
                return real_import(name, *args, **kwargs)
            tb._available = None
            with mock.patch('builtins.__import__', side_effect=absent):
                self.assertFalse(tb.is_available())
        finally:
            tb._available = saved_memo
            if saved_module is not None:
                sys.modules['tbd'] = saved_module

    def test_available_engine_failure_aborts_never_degrades(self):
        # Negative control (review gate 9): an AVAILABLE engine that FAILS
        # must abort the run — relabeling a processing failure as mere
        # unavailability would silently produce clear-field values behind a
        # warning that claims the gem is missing.
        from btap.audit import AuditLog

        audit = AuditLog()
        with mock.patch('btap.codes.necb.envelope.thermal_bridging._process',
                        side_effect=RuntimeError('forced engine failure')):
            with self.assertRaises(RuntimeError) as ctx:
                self.n.thermal_bridging.apply(load_raw_fixture(),
                                              code='necb2020', hdd=HDD,
                                              audit=audit)
        self.assertIn('forced engine failure', str(ctx.exception))
        self.assertFalse(any('NOT accounted' in w['action']
                             for w in audit.warnings),
                         'a processing failure must never be relabeled as '
                         'unavailability')


@needs_sdk
@needs_tbd
class TestThermalBridgingCompliancePath(unittest.TestCase):
    def test_selected_default_derates_proposed_only_for_necb2025(self):
        from btap.codes.compliance import performance_compliance
        from tests.necb.support import proposed_with_hvac, zone_types_for

        model = proposed_with_hvac()
        building = {
            "storeys": 1,
            "zone_types": zone_types_for(model),
            "winter_design_temp_c": -20,
        }
        for code, proposed_mode in (
                ("necb2020", None), ("necb2025", "derate")):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as run_dir:
                result = performance_compliance(
                    model, code=code, simulate="none", hdd=HDD,
                    building=building, run_dir=run_dir,
                )
            bridge = [
                entry for entry in result.audit.entries
                if entry["step"] == "thermal_bridging"
            ]
            proposed = [
                entry for entry in bridge
                if entry["building"] == "proposed building"
                and entry["level"] == "decision"
            ]
            if proposed_mode is None:
                self.assertFalse(proposed)
            else:
                self.assertEqual(1, len(proposed))
                self.assertEqual(proposed_mode, proposed[0]["inputs"]["mode"])
                self.assertEqual(
                    "regular (BETBG)", proposed[0]["inputs"]["psi_set"])
            reference = [
                entry for entry in bridge
                if entry["building"] == "reference building"
                and entry["level"] == "decision"
            ]
            self.assertTrue(reference)
            self.assertEqual("uprate", reference[-1]["inputs"]["mode"])

    def test_explicit_none_discloses_proposed_effective_u_assumption(self):
        from btap.codes.compliance import performance_compliance
        from tests.necb.support import proposed_with_hvac, zone_types_for

        model = proposed_with_hvac()
        with tempfile.TemporaryDirectory() as run_dir:
            result = performance_compliance(
                model, code="necb2025", simulate="none", hdd=HDD,
                building={"storeys": 1, "zone_types": zone_types_for(model),
                          "winter_design_temp_c": -20},
                thermal_bridging=None, run_dir=run_dir,
            )
        warning = next(
            entry for entry in result.audit.warnings
            if entry["step"] == "thermal_bridging"
            and entry["building"] == "proposed building"
        )
        self.assertIn("input transmittances must already include", warning["action"])

    def test_eui_path_also_accounts_for_necb2025_proposed_bridges(self):
        from btap.codes.compliance import performance_compliance
        from tests.necb.support import proposed_with_hvac

        with tempfile.TemporaryDirectory() as run_dir:
            result = performance_compliance(
                proposed_with_hvac(), code="necb2025", path="eui",
                simulate="none", hdd=HDD, archetypes_map={"Office": "all"},
                run_dir=run_dir,
            )
        decision = next(
            entry for entry in result.audit.entries
            if entry["step"] == "thermal_bridging"
            and entry["building"] == "proposed building"
            and entry["level"] == "decision"
        )
        self.assertEqual("derate", decision["inputs"]["mode"])


if __name__ == '__main__':
    unittest.main()
