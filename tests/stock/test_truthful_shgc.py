"""Assembly SHGC is not a pane's solar transmittance (#335)."""

from __future__ import annotations

import unittest
from contextlib import ExitStack
from unittest.mock import patch

from btap._compat import opt
from btap.audit import AuditLog
from btap.stock import build_from_recipe, envelope_section, write_recipe
from btap.stock.writer import SCHEMA
from tests.stock.test_envelope_section import _opaque_construction, _wall
from tests.support import needs_sdk

KEY = 'FixedWindow:Outdoors'


def _window(model, name, kind='simple', *, width=2.0, u=3.0,
            shgc=0.3, solar=0.5, vt=0.4):
    import openstudio as os

    space = os.model.Space(model)
    wall = _wall(model, space, _opaque_construction(model, f'{name} Wall'),
                 width=10.0)
    wall.setName(f'{name} Wall')
    points = os.Point3dVector([
        os.Point3d(1, 0, 1), os.Point3d(1 + width, 0, 1),
        os.Point3d(1 + width, 0, 2), os.Point3d(1, 0, 2)])
    window = os.model.SubSurface(points, model)
    window.setName(name)
    window.setSurface(wall)
    window.setSubSurfaceType('FixedWindow')
    if kind == 'simple':
        glazing = os.model.SimpleGlazing(model, u, shgc)
        glazing.setVisibleTransmittance(vt)
    else:
        glazing = os.model.StandardGlazing(model)
        glazing.setThickness(0.003)
        glazing.setThermalConductivity(0.9)
        glazing.setSolarTransmittanceatNormalIncidence(solar)
        glazing.setVisibleTransmittanceatNormalIncidence(vt)
    construction = os.model.Construction(model)
    construction.setName(f'{name} Construction')
    layers = [glazing]
    if kind == 'multilayer':
        second = opt(glazing.clone(model).to_StandardGlazing())
        assert second is not None
        layers += [os.model.Gas(model), second]
    assert construction.setLayers(layers)
    assert window.setConstruction(construction)
    return window


def _simple_values(window):
    construction = opt(window.construction())
    layer, = opt(construction.to_LayeredConstruction()).layers()
    glazing = opt(layer.to_SimpleGlazing())
    assert glazing is not None
    return (glazing.uFactor(), glazing.solarHeatGainCoefficient(),
            opt(glazing.visibleTransmittance()))


def _snapshot(window):
    construction = opt(window.construction())
    layers = opt(construction.to_LayeredConstruction()).layers()
    properties = []
    for layer in layers:
        simple = opt(layer.to_SimpleGlazing())
        standard = opt(layer.to_StandardGlazing())
        if simple is not None:
            values = (simple.uFactor(), simple.solarHeatGainCoefficient(),
                      opt(simple.visibleTransmittance()), simple.thickness())
        elif standard is not None:
            values = (standard.thickness(), standard.thermalConductivity(),
                      opt(standard.solarTransmittanceatNormalIncidence()),
                      opt(standard.visibleTransmittanceatNormalIncidence()))
        else:
            values = ()
        properties.append((str(layer.handle()), values))
    return str(construction.handle()), properties


def _source(kinds):
    import openstudio

    model = openstudio.model.Model()
    for name, kind, width, shgc, solar, vt in (
            ('Source A', kinds[0], 2.0, 0.2, 0.25, 0.3),
            ('Source B', kinds[1], 6.0, 0.6, 0.85, 0.7)):
        _window(model, name, kind, width=width, shgc=shgc, solar=solar, vt=vt)
    return model


def _authored(**fields):
    return {'schema': SCHEMA, 'envelope': {'fenestration': {
        KEY: {'u_si': 2.2, 'visible_transmittance': 0.4, **fields}}}}


@needs_sdk
class TestSourceSHGCCoverage(unittest.TestCase):

    def test_all_simple_assemblies_are_area_weighted_with_complete_coverage(self):
        entry = envelope_section(_source(('simple', 'simple')))['fenestration'][KEY]
        self.assertAlmostEqual(0.5, entry['shgc'])
        self.assertEqual(2, entry['from']['shgc_from_surfaces'])
        self.assertEqual({
            'known_surfaces': 2, 'total_surfaces': 2,
            'known_area_m2': 8.0, 'total_area_m2': 8.0, 'complete': True,
        }, entry['from']['shgc_coverage'])

    def test_standard_and_mixed_classes_omit_SHGC_without_losing_U_or_VT(self):
        for kinds, known in ((('standard', 'standard'), 0),
                             (('simple', 'standard'), 1)):
            with self.subTest(kinds=kinds):
                audit = AuditLog()
                section = envelope_section(_source(kinds), audit=audit)
                entry = section['fenestration'][KEY]
                self.assertNotIn('shgc', entry)
                self.assertEqual(2, entry['from']['surfaces'])
                self.assertAlmostEqual(0.6, entry['visible_transmittance'])
                self.assertGreater(entry['u_si'], 0)
                coverage = entry['from']['shgc_coverage']
                self.assertEqual(known, coverage['known_surfaces'])
                self.assertEqual(2, coverage['total_surfaces'])
                self.assertEqual(2.0 if known else 0.0, coverage['known_area_m2'])
                self.assertEqual(8.0, coverage['total_area_m2'])
                self.assertFalse(coverage['complete'])
                unreadable = [row for row in section['unreadable']
                              if row.get('field') == 'shgc']
                self.assertEqual(2 - known, len(unreadable))
                self.assertIn('Source B', [row['surface'] for row in unreadable])
                self.assertTrue(any(entry['level'] == 'warning'
                                    and 'OMITTED' in entry['action']
                                    for entry in audit.entries))

    def test_the_census_precedes_parent_and_subsurface_U_exits(self):
        import openstudio

        for failure in ('parent', 'subsurface', 'no construction'):
            with self.subTest(failure=failure):
                model = openstudio.model.Model()
                _window(model, 'Readable', width=2.0)
                unknown = _window(
                    model, 'Unknown', 'multilayer' if failure == 'subsurface'
                    else 'standard', width=6.0)
                if failure == 'parent':
                    opt(unknown.surface()).resetConstruction()
                elif failure == 'no construction':
                    unknown.resetConstruction()
                section = envelope_section(model)
                entry = section['fenestration'][KEY]
                self.assertEqual(1, entry['from']['surfaces'],
                                 'the existing U aggregation still excludes unreadable U')
                self.assertNotIn('shgc', entry,
                                 'the excluded U row must not disappear from SHGC coverage')
                self.assertEqual({
                    'known_surfaces': 1, 'total_surfaces': 2,
                    'known_area_m2': 2.0, 'total_area_m2': 8.0, 'complete': False,
                }, entry['from']['shgc_coverage'])
                self.assertTrue(any(row['surface'] == 'Unknown'
                                    and row.get('field') == 'shgc'
                                    for row in section['unreadable']))

    def test_known_SHGC_under_an_unreadable_parent_still_belongs_to_the_class(self):
        model = _source(('simple', 'simple'))
        unknown_parent = opt(model.getSurfaceByName('Source B Wall'))
        unknown_parent.resetConstruction()
        entry = envelope_section(model)['fenestration'][KEY]
        self.assertEqual(1, entry['from']['surfaces'])
        self.assertAlmostEqual(0.5, entry['shgc'])
        self.assertEqual(2, entry['from']['shgc_coverage']['known_surfaces'])
        self.assertTrue(entry['from']['shgc_coverage']['complete'])

    def test_a_door_type_is_not_proof_of_an_opaque_assembly(self):
        import openstudio

        model = openstudio.model.Model()
        glazed = _window(model, 'Glazed door')
        unknown = _window(model, 'Unknown door')
        for door in (glazed, unknown):
            door.setSubSurfaceType('Door')
        unknown.resetConstruction()
        key = 'Door:Outdoors'
        entry = envelope_section(model)['fenestration'][key]
        self.assertNotIn('shgc', entry)
        self.assertEqual(2, entry['from']['shgc_coverage']['total_surfaces'])
        unknown.setConstruction(_opaque_construction(model, 'Opaque door'))
        section = envelope_section(model)
        self.assertIn(key, section['opaque'])
        entry = section['fenestration'][key]
        self.assertAlmostEqual(0.3, entry['shgc'])
        self.assertEqual(1, entry['from']['shgc_coverage']['total_surfaces'])
        self.assertTrue(entry['from']['shgc_coverage']['complete'])

    def test_rounding_does_not_turn_valid_SHGC_into_an_invalid_endpoint(self):
        import openstudio

        for shgc in (0.00001, 0.99999):
            with self.subTest(shgc=shgc):
                model = openstudio.model.Model()
                _window(model, 'Near endpoint', shgc=shgc)
                value = envelope_section(model)['fenestration'][KEY]['shgc']
                self.assertGreater(value, 0)
                self.assertLess(value, 1)
                self.assertAlmostEqual(shgc, value)


@needs_sdk
class TestTruthfulSHGCApplication(unittest.TestCase):

    def assert_simple_values(self, window, expected):
        for actual, value in zip(_simple_values(window), expected):
            self.assertAlmostEqual(value, actual, places=4)

    def test_source_classes_round_trip_to_different_simple_and_standard_targets(self):
        import openstudio

        for kinds in (('simple', 'simple'), ('standard', 'standard'),
                      ('simple', 'standard')):
            for target_kind in ('simple', 'standard'):
                with self.subTest(source=kinds, target=target_kind):
                    recipe = write_recipe(_source(kinds))
                    field = recipe['envelope']['fenestration'][KEY]
                    target = openstudio.model.Model()
                    window = _window(target, 'Target', target_kind,
                                     u=1.8, shgc=0.77, solar=0.91, vt=0.81)
                    before = _snapshot(window)
                    account = build_from_recipe(recipe, target)
                    has_shgc = 'shgc' in field
                    if has_shgc or target_kind == 'simple':
                        self.assertNotEqual(before[0], _snapshot(window)[0])
                        self.assert_simple_values(window, (
                            field['u_si'], field['shgc'] if has_shgc else 0.77,
                            field['visible_transmittance']))
                        self.assertTrue(any(KEY in row and 'on 1 sub-surface(s)' in row
                                            for row in account['applied']))
                        if not has_shgc:
                            self.assertTrue(any('Target' in row and 'SHGC 0.77 preserved' in row
                                                for row in account['skipped']))
                            self.assertFalse(any('SHGC' in row for row in account['applied']))
                    else:
                        self.assertEqual(before, _snapshot(window),
                                         'unsupported replacement must leave handles AND properties')
                        self.assertFalse(any(KEY in row for row in account['applied']))
                        self.assertTrue(any('Target' in row and 'unsupported' in row
                                            and 'U/VT unchanged' in row for row in account['skipped']))
                        self.assertFalse(target.getSimpleGlazings(),
                                         'the fallback must not create unused SimpleGlazing either')

    def test_explicit_authored_SHGC_is_legitimate_on_a_standard_target(self):
        import openstudio

        target = openstudio.model.Model()
        window = _window(target, 'Authored target', 'standard', solar=0.9)
        account = build_from_recipe(_authored(shgc=0.31), target)
        self.assert_simple_values(window, (2.2, 0.31, 0.4))
        self.assertEqual([], account['skipped'])
        self.assertIn(f'{KEY}: U 2.2 SHGC 0.31 VT 0.4 on 1 sub-surface(s)',
                      account['applied'])

    def test_invalid_authored_SHGC_is_rejected_and_warned_not_called_absent(self):
        import openstudio

        for invalid in (None, False, True, 0, 1, -0.1, 1.1,
                        float('nan'), float('inf'), '0.3'):
            for kind in ('simple', 'standard'):
                with self.subTest(invalid=invalid, target=kind):
                    target = openstudio.model.Model()
                    window = _window(target, 'Invalid target', kind, shgc=0.72, solar=0.92)
                    before = _snapshot(window)
                    audit = AuditLog()
                    account = build_from_recipe(_authored(shgc=invalid), target, audit=audit)
                    self.assertTrue(any('shgc' in row and 'REJECTED' in row
                                        for row in account['skipped']))
                    self.assertTrue(any(entry['level'] == 'warning'
                                        and 'SHGC' in entry['action']
                                        and 'REJECTED' in entry['action']
                                        for entry in audit.entries))
                    self.assertFalse(any('shgc not in the recipe' in row
                                         for row in account['skipped']))
                    if kind == 'simple':
                        self.assert_simple_values(window, (2.2, 0.72, 0.4))
                        self.assertTrue(any('Invalid target' in row
                                            and 'SHGC 0.72 preserved' in row
                                            for row in account['skipped']))
                        self.assertFalse(any('SHGC' in row for row in account['applied']))
                    else:
                        self.assertEqual(before, _snapshot(window))
                        self.assertEqual([], account['applied'])
                        self.assertTrue(any('Invalid target' in row and 'unsupported' in row
                                            for row in account['skipped']))

    def test_mixed_targets_and_setter_refusal_count_only_successful_assignments(self):
        import openstudio

        target = openstudio.model.Model()
        windows = {
            'Supported A': _window(target, 'Supported A', shgc=0.23),
            'Supported B': _window(target, 'Supported B', shgc=0.81),
            'Unsupported': _window(target, 'Unsupported', 'standard', solar=0.94),
            'Setter refuses': _window(target, 'Setter refuses', shgc=0.65),
        }
        before = {name: _snapshot(window) for name, window in windows.items()}
        setter = openstudio.model.SubSurface.setConstruction

        def refusing_setter(window, construction):
            if window.nameString() == 'Setter refuses':
                return False
            return setter(window, construction)

        with patch.object(openstudio.model.SubSurface, 'setConstruction', refusing_setter):
            account = build_from_recipe(_authored(), target)
        self.assertIn(f'{KEY}: U 2.2 VT 0.4 on 2 sub-surface(s)', account['applied'])
        for name, shgc in (('Supported A', 0.23), ('Supported B', 0.81)):
            self.assertNotEqual(before[name][0], _snapshot(windows[name])[0])
            self.assert_simple_values(windows[name], (2.2, shgc, 0.4))
            self.assertTrue(any(name in row and 'preserved' in row for row in account['skipped']))
        for name in ('Unsupported', 'Setter refuses'):
            self.assertEqual(before[name], _snapshot(windows[name]))
            self.assertTrue(any(name in row for row in account['skipped']))
        self.assertTrue(any('Setter refuses' in row and 'REFUSED' in row
                            for row in account['skipped']))
        self.assertFalse(any('SHGC' in row for row in account['applied']))


@needs_sdk
class TestSHGCCacheSafety(unittest.TestCase):

    def _observer(self, model, name, construction):
        observer = _window(model, name)
        observer.setSubSurfaceType('GlassDoor')
        assert observer.setConstruction(construction)
        return observer

    def _material(self, window):
        layer, = opt(opt(window.construction()).to_LayeredConstruction()).layers()
        return opt(layer.to_SimpleGlazing())

    def test_absent_SHGC_close_targets_do_not_share_a_rounded_material(self):
        import openstudio

        model = openstudio.model.Model()
        first = _window(model, 'Close A', shgc=0.2301, vt=0.4)
        second = _window(model, 'Close B', shgc=0.2302, vt=0.4)
        observers = [
            self._observer(model, 'Original A', opt(first.construction())),
            self._observer(model, 'Original B', opt(second.construction())),
        ]
        original_snapshots = [_snapshot(observer) for observer in observers]
        account = build_from_recipe(_authored(), model)
        self.assertEqual((2.2, 0.2301, 0.4), _simple_values(first))
        self.assertEqual((2.2, 0.2302, 0.4), _simple_values(second))
        self.assertNotEqual(self._material(first).handle(), self._material(second).handle())
        self.assertNotEqual(opt(first.construction()).handle(), opt(second.construction()).handle())
        self.assertEqual(original_snapshots, [_snapshot(observer) for observer in observers])
        self.assertEqual(f'{KEY}: U 2.2 VT 0.4 on 2 sub-surface(s)', account['applied'][0])
        for name, shgc in (('Close A', 0.2301), ('Close B', 0.2302)):
            self.assertTrue(any(name in row and f'SHGC {shgc} preserved' in row
                                for row in account['skipped']))
        self.assertEqual(self._material(first).thickness(), self._material(second).thickness())

    def test_authored_close_classes_sharing_an_original_do_not_share_cached_construction(self):
        import openstudio

        model = openstudio.model.Model()
        first = _window(model, 'Authored A', shgc=0.75, vt=0.81)
        original = opt(first.construction())
        second = _window(model, 'Authored B')
        second.setSubSurfaceType('OperableWindow')
        assert second.setConstruction(original)
        observer = self._observer(model, 'Shared original', original)
        before = _snapshot(observer)
        recipe = _authored(shgc=0.2301)
        recipe['envelope']['fenestration']['OperableWindow:Outdoors'] = {
            'u_si': 2.2, 'shgc': 0.2302, 'visible_transmittance': 0.4}
        account = build_from_recipe(recipe, model)
        self.assertEqual((2.2, 0.2301, 0.4), _simple_values(first))
        self.assertEqual((2.2, 0.2302, 0.4), _simple_values(second))
        self.assertNotEqual(self._material(first).handle(), self._material(second).handle())
        self.assertNotEqual(opt(first.construction()).handle(), opt(second.construction()).handle())
        self.assertEqual(before, _snapshot(observer))
        self.assertEqual([], account['skipped'])
        for key, shgc in ((KEY, 0.2301), ('OperableWindow:Outdoors', 0.2302)):
            self.assertIn(f'{key}: U 2.2 SHGC {shgc} VT 0.4 on 1 sub-surface(s)',
                          account['applied'])

    def test_fresh_fallback_resolves_missing_VT_from_original_not_collided_candidate(self):
        import openstudio

        model = openstudio.model.Model()
        first = _window(model, 'Original VT A', shgc=0.2301, vt=0.4101)
        second = _window(model, 'Original VT B', shgc=0.2302, vt=0.4102)
        observer = self._observer(model, 'Original VT shared', opt(second.construction()))
        before = _snapshot(observer)
        recipe = _authored()
        del recipe['envelope']['fenestration'][KEY]['visible_transmittance']
        account = build_from_recipe(recipe, model)
        self.assertEqual((2.2, 0.2301, 0.4101), _simple_values(first))
        self.assertEqual((2.2, 0.2302, 0.4102), _simple_values(second))
        self.assertEqual(before, _snapshot(observer))
        self.assertTrue(any('visible_transmittance not in the recipe' in row
                            for row in account['skipped']))

    def test_fallback_refusals_and_unverified_properties_leave_originals_and_cache_unchanged(self):
        import openstudio

        from btap.modeling.envelope import constructions

        cases = (
            ('setSolarHeatGainCoefficient', False, 'SHGC setter'),
            ('setUFactor', False, 'U-factor setter'),
            ('setVisibleTransmittance', False, 'VT setter'),
            ('setLayers', False, 'setLayers'),
            ('setConstruction', False, 'assignment'),
            ('setSolarHeatGainCoefficient', True, 'material properties'),
            ('setLayers', True, 'layer properties'),
        )
        for method, result, stage in cases:
            with self.subTest(stage=stage, result=result):
                model = openstudio.model.Model()
                target = _window(model, 'Fallback target', u=3.5, shgc=0.2302, vt=0.61)
                original = opt(target.construction())
                cached = constructions.fenestration_at_conductance(
                    model, original, 2.2, shgc=0.2301, visible_transmittance=0.4)
                original_observer = self._observer(model, 'Original assignment', original)
                cache_observer = self._observer(model, 'Cached assignment', cached)
                before = [_snapshot(window)
                          for window in (target, original_observer, cache_observer)]
                cache_names = (cached.nameString(), self._material(cache_observer).nameString())
                setter = openstudio.model.SubSurface.setConstruction
                assignments = []

                def tracked_assignment(window, construction, *, assignments=assignments,
                                       method=method, setter=setter, cached=cached):
                    assignments.append(window.nameString())
                    layer, = opt(construction.to_LayeredConstruction()).layers()
                    material = opt(layer.to_SimpleGlazing())
                    self.assertEqual((2.2, 0.2302, 0.4), (
                        material.uFactor(), material.solarHeatGainCoefficient(),
                        opt(material.visibleTransmittance())))
                    self.assertNotEqual(cached.handle(), construction.handle())
                    if method == 'setConstruction':
                        return False
                    return setter(window, construction)

                with ExitStack() as stack:
                    stack.enter_context(patch.object(
                        openstudio.model.SubSurface, 'setConstruction', tracked_assignment))
                    if method != 'setConstruction':
                        owner = (openstudio.model.Construction if method == 'setLayers'
                                 else openstudio.model.SimpleGlazing)
                        stack.enter_context(patch.object(owner, method, return_value=result))
                    account = build_from_recipe(_authored(shgc=0.2302), model)
                self.assertEqual(before, [_snapshot(window)
                                         for window in (target, original_observer, cache_observer)])
                self.assertEqual(cache_names, (cached.nameString(),
                                               self._material(cache_observer).nameString()))
                self.assertEqual([], account['applied'])
                self.assertTrue(any('Fallback target' in row and stage in row
                                    for row in account['skipped']), account)
                self.assertEqual(['Fallback target'] if method == 'setConstruction' else [],
                                 assignments)


if __name__ == '__main__':
    unittest.main()
