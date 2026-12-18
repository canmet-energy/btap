"""P3 gate (standalone half): prescriptive application sets each envelope
surface to its NECB target and extent; FDWR/SRR mutators hit their limits;
audit narrates everything.

Port of btap-necb/test/test_envelope_prescriptive.rb.
"""

from __future__ import annotations

import unittest

from tests.necb.support import load_raw_fixture, needs_sdk

HDD = 3890  # Toronto (Table C-1)


def print_at(z):
    import openstudio
    pts = openstudio.Point3dVector()
    for x, y in ((0, 0), (0, 10), (10, 10), (10, 0)):
        pts.append(openstudio.Point3d(x, y, z))
    return pts


def embedded_ground_floor_model(*, internal_source=True):
    import openstudio

    model = openstudio.model.Model()
    space = openstudio.model.Space.fromFloorPrint(print_at(0.0), 3.0, model).get()
    zone = openstudio.model.ThermalZone(model)
    space.setThermalZone(zone)

    slab = openstudio.model.StandardOpaqueMaterial(
        model, 'MediumRough', 0.1, 1.8, 2300, 900)
    insulation = openstudio.model.StandardOpaqueMaterial(
        model, 'MediumSmooth', 0.03, 0.03, 30, 1200)
    if internal_source:
        floor_construction = openstudio.model.ConstructionWithInternalSource(model)
        floor_construction.setLayers([insulation, slab])
        floor_construction.setSourcePresentAfterLayerNumber(1)
        floor_construction.setTemperatureCalculationRequestedAfterLayerNumber(1)
    else:
        floor_construction = openstudio.model.Construction(model)
        floor_construction.setLayers([insulation, slab])
    floor_construction.setInsulation(insulation)

    wall = openstudio.model.StandardOpaqueMaterial(
        model, 'MediumRough', 0.1, 1.0, 1000, 900)
    wall_insulation = openstudio.model.StandardOpaqueMaterial(
        model, 'MediumSmooth', 0.05, 0.05, 30, 1200)
    enclosure = openstudio.model.Construction(model)
    enclosure.setLayers([wall, wall_insulation])
    enclosure.setInsulation(wall_insulation)

    floor = None
    for surface in space.surfaces():
        if surface.surfaceType() == 'Floor':
            surface.setName('Embedded ground floor')
            surface.setOutsideBoundaryCondition('Ground')
            surface.setConstruction(floor_construction)
            floor = surface
        else:
            surface.setConstruction(enclosure)

    foundation = openstudio.model.FoundationKiva(model)
    foundation.setName('Embedded floor foundation')
    floor.setAdjacentFoundation(foundation)

    availability = openstudio.model.ScheduleConstant(model)
    availability.setValue(1.0)
    temperature_limits = openstudio.model.ScheduleTypeLimits(model)
    temperature_limits.setUnitType('Temperature')
    temperature = openstudio.model.ScheduleConstant(model)
    temperature.setScheduleTypeLimits(temperature_limits)
    temperature.setValue(20.0)
    radiant = openstudio.model.ZoneHVACLowTemperatureRadiantElectric(
        model, availability, temperature)
    radiant.setName('Embedded floor electric radiant')
    radiant.setRadiantSurfaceType('Floors')
    radiant.addToThermalZone(zone)
    return model, floor, foundation, radiant


@needs_sdk
class TestPrescriptive(unittest.TestCase):
    @property
    def n(self):
        from btap.codes.necb import envelope
        return envelope

    def applied_model(self, **kwargs):
        model = load_raw_fixture()
        audit = self.n.apply_prescriptive(model, code='necb2020', hdd=HDD, **kwargs)
        return model, audit

    def test_walls_and_roofs_hit_table_values(self):
        model, audit = self.applied_model()
        # HDD 3890 -> zone 5 bin (hdd < 4000): table wall 0.265, roof 0.156 as
        # OVERALL U incl. films (1.4.1.2 definition; default include_films: True)
        # -> construction-only conductance 1/(1/U - R_films): wall 0.2759, roof
        # 0.1594 — the same values the legacy OSut path (TBD.genConstruction)
        # produces on NECB2020 archetypes.
        for surface in model.getSurfaces():
            if surface.outsideBoundaryCondition() != 'Outdoors':
                continue

            c = surface.construction().get().to_Construction().get()
            if surface.surfaceType() == 'Wall':
                self.assertAlmostEqual(0.27595, c.thermalConductance().get(),
                                       delta=1e-4, msg=surface.nameString())
            elif surface.surfaceType() == 'RoofCeiling':
                self.assertAlmostEqual(0.15942, c.thermalConductance().get(),
                                       delta=1e-4, msg=surface.nameString())
        # Table 3.2.3.1 floors row below zone 8 prescribes only a 1.2 m
        # minimum extent. Plain Ground represents that through D-32's uniform
        # equivalent UA; a measured-zero floor has fraction zero and stays put.
        ground = [s for s in model.getSurfaces()
                  if s.isGroundSurface() and s.surfaceType() == 'Floor']
        self.assertTrue(ground)
        # PORT NOTE: the pristine model MUST be held in a local — the SWIG
        # wrappers keep no reference to the owning Model, so iterating the
        # surfaces of a temporary (Ruby's `load_raw_fixture.getSurfaces`)
        # segfaults the moment CPython collects it mid-comprehension.
        pristine = load_raw_fixture()
        before = {
            s.nameString(): (
                s.construction().get().to_LayeredConstruction().get()
                .thermalConductance().get())
                  for s in pristine.getSurfaces()
                  if s.isGroundSurface() and s.surfaceType() == 'Floor'}
        after = {
            surface.nameString(): (
                surface.construction().get().to_LayeredConstruction().get()
                .thermalConductance().get())
            for surface in ground
        }
        self.assertLess(after["Surface 7"], before["Surface 7"])
        self.assertAlmostEqual(
            after["Surface 25"], before["Surface 25"], delta=1e-9)
        self.assertTrue(
            any(e.get('article') == '3.2.3.3.(3)'
                and e.get('ruling') == 'D-32'
                and 'uniform equivalent UA' in e.get('action', '')
                for e in audit.entries),
            'plain Ground must receive the equivalent-UA transform')
        self.assertTrue(any(e['step'] == 'prescriptive'
                            and '3.2.2.2' in str(e.get('article', ''))
                            for e in audit.entries))

    # D-32: Table 3.2.3.1 floors row is zone-conditional — zones 4-7B keep the
    # slab field and get a 1.2 m Kiva perimeter strip sized to the 0.757
    # target; zone 8 retargets the full area to 0.379 (both as overall U incl.
    # film).
    def test_ground_floor_strip_vs_full_area(self):
        import openstudio

        from btap.modeling.envelope import constructions as Constructions

        def build():
            model = openstudio.model.Model()
            space = openstudio.model.Space.fromFloorPrint(print_at(0.0), 3.0, model).get()
            slab_mat = openstudio.model.StandardOpaqueMaterial(
                model, 'MediumRough', 0.1, 1.8, 2300, 900)
            slab = openstudio.model.Construction(model)
            slab.setLayers([slab_mat])
            seed_mat = openstudio.model.StandardOpaqueMaterial(
                model, 'MediumSmooth', 0.05, 0.05, 100, 1000)
            seed = openstudio.model.Construction(model)
            seed.setLayers([seed_mat])
            kiva = openstudio.model.FoundationKiva(model)
            floor = None
            for s in space.surfaces():
                if s.surfaceType() == 'Floor':
                    s.setConstruction(slab)
                    s.setAdjacentFoundation(kiva)
                    floor = s
                else:
                    s.setConstruction(seed)
            return model, kiva, floor

        model, kiva, floor = build()
        slab_before = floor.construction().get().nameString()
        audit = self.n.apply_prescriptive(model, code='necb2020', hdd=HDD)  # zone 5 -> strip
        self.assertEqual(slab_before, floor.construction().get().nameString(),
                         'strip zone: slab field construction untouched')
        ins = kiva.interiorHorizontalInsulationMaterial()
        self.assertTrue(ins.is_initialized(),
                        'strip zone: Kiva interior horizontal insulation set')
        self.assertAlmostEqual(1.2, kiva.interiorHorizontalInsulationWidth().get(),
                               delta=1e-9)
        mat = ins.get().to_StandardOpaqueMaterial().get()
        strip_target = 1.0 / ((1.0 / 0.757) - Constructions.film_r('floor', 'ground'))
        expected_r = (1.0 / strip_target) - (0.1 / 1.8)
        self.assertAlmostEqual(expected_r, mat.thickness() / mat.thermalConductivity(),
                               delta=1e-3,
                               msg='strip insulation R brings the strip assembly to the table U')
        self.assertTrue(any(e.get('article') == '3.2.3.3.(3)'
                            and e.get('ruling') == 'D-32'
                            for e in audit.entries))

        model8, kiva8, floor8 = build()
        self.n.apply_prescriptive(model8, code='necb2020', hdd=8170)  # zone 8 -> full area
        full_target = 1.0 / ((1.0 / 0.379) - Constructions.film_r('floor', 'ground'))
        self.assertAlmostEqual(
            full_target,
            floor8.construction().get().to_Construction().get().thermalConductance().get(),
            delta=1e-4, msg='zone 8: slab retargeted full-area to the 0.379 overall U')
        self.assertFalse(kiva8.interiorHorizontalInsulationMaterial().is_initialized(),
                         'zone 8: no strip — full-area requirement instead')

    # D-105: Sentence (4) overrides the ordinary Sentence (3) perimeter
    # option in EVERY climate zone. The actual SDK radiant-surface
    # relationship is derived from the ConstructionWithInternalSource; the
    # inventory captures that construction evidence before HVAC teardown.
    def test_embedded_ground_floor_is_full_area_in_both_editions(self):
        from btap.modeling.envelope import constructions as Constructions

        for code in ('necb2020', 'necb2025'):
            with self.subTest(code=code):
                model, floor, foundation, radiant = embedded_ground_floor_model()
                self.assertEqual(
                    [floor.nameString()],
                    [surface.nameString() for surface in radiant.surfaces()])

                audit = self.n.apply_prescriptive(model, code=code, hdd=HDD)
                construction = floor.construction().get()
                internal = construction.to_ConstructionWithInternalSource()
                self.assertTrue(
                    internal.is_initialized(),
                    'direct prescriptive use must retain the embedded source')
                self.assertEqual(
                    1, internal.get().sourcePresentAfterLayerNumber(),
                    'retargeting must preserve the embedded source location')
                self.assertEqual(
                    1,
                    internal.get().temperatureCalculationRequestedAfterLayerNumber(),
                    'retargeting must preserve the source temperature plane')
                target = 1.0 / (
                    (1.0 / 0.757) - Constructions.film_r('floor', 'ground'))
                self.assertAlmostEqual(
                    target, internal.get().thermalConductance().get(), delta=1e-4,
                    msg='3.2.3.3.(4): the table U applies over the full slab')
                self.assertFalse(
                    foundation.interiorHorizontalInsulationMaterial().is_initialized(),
                    'the ordinary 1.2 m Sentence (3) strip must not return')
                self.assertTrue(
                    foundation.interiorVerticalInsulationMaterial().is_initialized(),
                    'Sentence (5): full-area insulation continues vertically')
                self.assertGreater(
                    foundation.interiorVerticalInsulationDepth().get(), 0.0)
                self.assertTrue(any(
                    entry.get('article') == '3.2.3.3.(4)(b)'
                    and entry.get('ruling') == 'D-105'
                    and entry.get('level') == 'decision'
                    for entry in audit.entries))
                self.assertTrue(any(
                    entry.get('article') == '3.2.3.3.(5)'
                    and entry.get('ruling') == 'D-105'
                    for entry in audit.entries))
                engine_warning = [
                    entry for entry in audit.warnings
                    if entry.get('article') == '3.2.3.3.(5)'
                    and entry.get('ruling') == 'D-105'
                    and 'ENERGYPLUS REJECTS' in entry['action']
                ]
                self.assertEqual(1, len(engine_warning))
                self.assertEqual(floor.nameString(), engine_warning[0]['target'])

    def test_foundation_wall_height_is_included_in_vertical_continuation(self):
        model, floor, foundation, _radiant = embedded_ground_floor_model()
        for surface in floor.space().get().surfaces():
            if surface.surfaceType() == 'Wall':
                self.assertTrue(surface.setAdjacentFoundation(foundation))

        import openstudio

        shallow_exterior = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.05, 0.04, 30, 1200)
        self.assertTrue(
            foundation.setExteriorVerticalInsulationMaterial(shallow_exterior))
        self.assertTrue(foundation.setExteriorVerticalInsulationDepth(0.2))

        audit = self.n.apply_prescriptive(model, code='necb2020', hdd=HDD)
        construction = floor.construction().get().to_LayeredConstruction().get()
        floor_thickness = sum(
            material.to_StandardOpaqueMaterial().get().thickness()
            for material in construction.layers()
        )
        expected_depth = 3.0 + floor_thickness

        self.assertTrue(
            foundation.interiorVerticalInsulationMaterial().is_initialized(),
            '0.2 m exterior insulation cannot exempt a floor over 3 m below wall top')
        self.assertAlmostEqual(
            expected_depth,
            foundation.interiorVerticalInsulationDepth().get(),
            delta=1e-6,
            msg='Kiva depth runs from foundation-wall top to the slab bottom')
        decision = next(
            entry for entry in audit.entries
            if entry.get('article') == '3.2.3.3.(5)'
            and entry.get('level') == 'decision'
        )
        self.assertEqual(
            3.0, decision['inputs']['adjoining_foundation_wall_height_m'])
        self.assertEqual(
            round(expected_depth, 4),
            decision['inputs']['required_vertical_depth_m'])
        self.assertFalse(any(
            entry.get('article') == '3.2.3.3.(5)'
            and 'exception applies' in entry['action']
            for entry in audit.entries
        ))
        self.assertFalse(any(
            entry.get('article') == '3.2.3.3.(5)'
            and 'PARTIAL-PERIMETER wall condition' in entry['action']
            for entry in audit.warnings
        ))

        openstudio.model.SurfacePropertyExposedFoundationPerimeter(
            floor, 'TotalExposedPerimeter', 40.0005)
        submillimetre_audit = self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD)
        self.assertFalse(any(
            entry.get('article') == '3.2.3.3.(5)'
            and 'PARTIAL-PERIMETER wall condition' in entry['action']
            for entry in submillimetre_audit.warnings
        ))

    def test_mixed_foundation_wall_heights_use_the_tallest_and_warn(self):
        import openstudio

        model, floor, foundation, _radiant = embedded_ground_floor_model()
        walls = [
            surface for surface in floor.space().get().surfaces()
            if surface.surfaceType() == 'Wall'
        ]
        for index, wall in enumerate(walls, start=1):
            wall.setName(f'Foundation wall {index}')
            self.assertTrue(wall.setAdjacentFoundation(foundation))

        for wall in walls[:2]:
            vertices = openstudio.Point3dVector()
            base = min(vertex.z() for vertex in wall.vertices())
            for vertex in wall.vertices():
                vertices.append(openstudio.Point3d(
                    vertex.x(), vertex.y(), min(vertex.z(), base + 1.0)))
            self.assertTrue(wall.setVertices(vertices))

        audit = self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD)
        construction = floor.construction().get().to_LayeredConstruction().get()
        floor_thickness = sum(
            material.to_StandardOpaqueMaterial().get().thickness()
            for material in construction.layers()
        )
        expected_depth = 3.0 + floor_thickness
        self.assertAlmostEqual(
            expected_depth,
            foundation.interiorVerticalInsulationDepth().get(),
            delta=1e-6,
            msg='the one Kiva depth must satisfy the tallest wall instance')

        mixed = [
            entry for entry in audit.warnings
            if entry.get('article') == '3.2.3.3.(5)'
            and 'MIXED adjoining wall heights' in entry['action']
        ]
        self.assertEqual(1, len(mixed))
        self.assertEqual(
            [
                {'height_m': 1.0,
                 'walls': ['Foundation wall 1', 'Foundation wall 2']},
                {'height_m': 3.0,
                 'walls': ['Foundation wall 3', 'Foundation wall 4']},
            ],
            mixed[0]['inputs']['wall_instances'])
        self.assertEqual(
            [{'height_m': 1.0,
              'walls': ['Foundation wall 1', 'Foundation wall 2']}],
            mixed[0]['inputs']['over_reached_wall_instances'])

    def test_partial_perimeter_wall_warns_about_zero_height_remainder(self):
        import openstudio

        model, floor, foundation, _radiant = embedded_ground_floor_model()
        wall = next(
            surface for surface in floor.space().get().surfaces()
            if surface.surfaceType() == 'Wall'
        )
        wall.setName('Partial-perimeter foundation wall')
        self.assertTrue(wall.setAdjacentFoundation(foundation))

        audit = self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD)
        construction = floor.construction().get().to_LayeredConstruction().get()
        floor_thickness = sum(
            material.to_StandardOpaqueMaterial().get().thickness()
            for material in construction.layers()
        )
        self.assertAlmostEqual(
            3.0 + floor_thickness,
            foundation.interiorVerticalInsulationDepth().get(),
            delta=1e-6)

        partial = [
            entry for entry in audit.warnings
            if entry.get('article') == '3.2.3.3.(5)'
            and 'PARTIAL-PERIMETER wall condition' in entry['action']
        ]
        self.assertEqual(1, len(partial))
        self.assertEqual(
            {
                'floor': 'Embedded ground floor',
                'selected_wall_perimeter_m': 10.0,
                'exposed_floor_perimeter_m': 40.0,
                'zero_wall_height_remainder_m': 30.0,
            },
            partial[0]['inputs'])

        openstudio.model.SurfacePropertyExposedFoundationPerimeter(
            floor, 'TotalExposedPerimeter', 10.0)
        matching_audit = self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD)
        self.assertFalse(any(
            entry.get('article') == '3.2.3.3.(5)'
            and 'PARTIAL-PERIMETER wall condition' in entry['action']
            for entry in matching_audit.warnings
        ))

    def test_shared_foundation_uses_only_the_floor_zone_walls_and_warns(self):
        import openstudio

        model, floor, foundation, _radiant = embedded_ground_floor_model()
        other = openstudio.model.Space.fromFloorPrint(
            print_at(0.0), 3.0, model).get()
        other.setXOrigin(20.0)
        other_zone = openstudio.model.ThermalZone(model)
        other.setThermalZone(other_zone)

        slab_material = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumRough', 0.1, 1.8, 2300, 900)
        plain_slab = openstudio.model.Construction(model)
        plain_slab.setLayers([slab_material])
        enclosure = next(
            surface.construction().get()
            for surface in floor.space().get().surfaces()
            if surface.surfaceType() == 'Wall'
        )
        other_floor = None
        wall_number = 0
        for surface in other.surfaces():
            if surface.surfaceType() == 'Floor':
                surface.setName('Other plain ground floor')
                surface.setConstruction(plain_slab)
                self.assertTrue(surface.setAdjacentFoundation(foundation))
                other_floor = surface
            else:
                surface.setConstruction(enclosure)
                if surface.surfaceType() == 'Wall':
                    wall_number += 1
                    surface.setName(f'Other-zone foundation wall {wall_number}')
                    self.assertTrue(surface.setAdjacentFoundation(foundation))
        self.assertIsNotNone(other_floor)

        audit = self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD)
        construction = floor.construction().get().to_LayeredConstruction().get()
        floor_thickness = sum(
            material.to_StandardOpaqueMaterial().get().thickness()
            for material in construction.layers()
        )
        self.assertAlmostEqual(
            floor_thickness,
            foundation.interiorVerticalInsulationDepth().get(),
            delta=1e-6,
            msg='walls from another zone do not adjoin this floor in EnergyPlus')

        decision = next(
            entry for entry in audit.entries
            if entry.get('article') == '3.2.3.3.(5)'
            and entry.get('level') == 'decision'
        )
        self.assertEqual(
            0.0, decision['inputs']['adjoining_foundation_wall_height_m'])
        shared = [
            entry for entry in audit.warnings
            if entry.get('article') == '3.2.3.3.(5)'
            and 'SHARED by multiple floor surfaces' in entry['action']
        ]
        self.assertEqual(1, len(shared))
        self.assertEqual(
            ['Other plain ground floor'],
            shared[0]['inputs']['other_floor_instances'])
        self.assertEqual([], shared[0]['inputs']['same_zone_floor_instances'])
        self.assertNotIn('ENERGYPLUS REPORTS', shared[0]['action'])
        self.assertNotIn('run as not clean', shared[0]['action'])

    def test_same_zone_shared_foundation_warns_that_run_is_not_clean(self):
        import openstudio

        model, floor, foundation, _radiant = embedded_ground_floor_model()
        other = openstudio.model.Space.fromFloorPrint(
            print_at(0.0), 3.0, model).get()
        other.setXOrigin(20.0)
        other.setThermalZone(floor.space().get().thermalZone().get())
        other_floor = next(
            surface for surface in other.surfaces()
            if surface.surfaceType() == 'Floor'
        )
        other_floor.setName('Same-zone shared ground floor')
        self.assertTrue(other_floor.setAdjacentFoundation(foundation))

        audit = self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD)
        shared = [
            entry for entry in audit.warnings
            if entry.get('article') == '3.2.3.3.(5)'
            and 'SHARED by multiple floor surfaces' in entry['action']
        ]
        self.assertEqual(1, len(shared))
        self.assertIn('ENERGYPLUS REPORTS', shared[0]['action'])
        self.assertIn('BTAP CLASSIFIES the run as not clean', shared[0]['action'])
        self.assertNotIn('REJECTS', shared[0]['action'])
        self.assertIn(
            'only one floor per Foundation:Kiva Object allowed',
            shared[0]['action'])
        self.assertEqual(
            ['Same-zone shared ground floor'],
            shared[0]['inputs']['same_zone_floor_instances'])

    def test_internal_source_roof_is_retargeted_without_classifying_ground_floor(self):
        import openstudio

        from btap.audit import AuditLog
        from btap.modeling.envelope import constructions as Constructions

        model, floor, foundation, radiant = embedded_ground_floor_model(
            internal_source=False)
        radiant.remove()
        roof = next(
            surface for surface in model.getSurfaces()
            if surface.surfaceType() == 'RoofCeiling'
        )
        original = roof.construction().get().to_Construction().get()
        internal = openstudio.model.ConstructionWithInternalSource(model)
        internal.setName('Internal-source roof')
        self.assertTrue(internal.setLayers(original.layers()))
        self.assertTrue(internal.setSourcePresentAfterLayerNumber(1))
        self.assertTrue(
            internal.setTemperatureCalculationRequestedAfterLayerNumber(1))
        self.assertTrue(internal.setInsulation(original.insulation().get()))
        self.assertTrue(roof.setConstruction(internal))

        audit = AuditLog()
        self.n.reference_envelope(
            model, code='necb2020', hdd=HDD, audit=audit)

        target = 1.0 / (
            (1.0 / 0.156) - Constructions.film_r('roofceiling', 'outdoors'))
        rebuilt = roof.construction().get()
        self.assertTrue(
            rebuilt.to_Construction().is_initialized(),
            'the reference lightweight rebuild accepts internal-source roofs')
        self.assertAlmostEqual(
            target,
            rebuilt.to_Construction().get().thermalConductance().get(),
            delta=1e-4,
            msg='internal-source roof reaches the Table 3.2.2.2 target')
        self.assertTrue(
            foundation.interiorHorizontalInsulationMaterial().is_initialized(),
            'an unrelated internal-source roof must not classify the plain slab')
        self.assertAlmostEqual(
            1.2, foundation.interiorHorizontalInsulationWidth().get(),
            delta=1e-9)
        self.assertFalse(any(
            entry.get('ruling') == 'D-105' for entry in audit.entries))
        self.assertFalse(any(
            entry.get('target') == roof.nameString()
            and 'no layered construction' in entry['action']
            for entry in audit.warnings))

    def test_unresolved_radiant_floor_does_not_guess_the_ordinary_strip(self):
        from btap.audit import AuditLog
        from btap.codes import resolve

        model, floor, foundation, _radiant = embedded_ground_floor_model(
            internal_source=False)
        inventory = self.n.prescriptive._embedded_floor_inventory(model)
        self.assertEqual('unresolved', inventory.status(floor.nameString()))

        # Clone and remove the radiant object exactly as the reference-HVAC
        # phase does. Only the pre-teardown inventory can now preserve the
        # unresolved applicability result.
        reference = model.clone().to_Model()
        for equipment in reference.getZoneHVACLowTemperatureRadiantElectrics():
            equipment.remove()
        reference_floor = reference.getSurfaceByName(floor.nameString()).get()
        reference_foundation = reference_floor.adjacentFoundation().get()
        before = reference_floor.construction().get().nameString()
        audit = AuditLog()
        self.n.prescriptive._apply(
            reference, resolve('necb2020'), hdd=HDD, audit=audit,
            embedded_floor_inventory=inventory)

        self.assertEqual(before, reference_floor.construction().get().nameString())
        self.assertFalse(
            reference_foundation.interiorHorizontalInsulationMaterial().is_initialized(),
            'an unresolved embedded-floor signal must not fall through to D-32')
        self.assertTrue(any(
            warning.get('article') == '3.2.3.3.(4)(b)'
            and warning.get('ruling') == 'D-105'
            and 'UNRESOLVED' in warning['action']
            for warning in audit.warnings))

    def test_ground_floor_extent_can_express_an_embedded_system(self):
        for code in ('necb2020', 'necb2025'):
            with self.subTest(code=code):
                ordinary = self.n.ground_floor_extent(code=code, hdd=HDD)
                embedded = self.n.ground_floor_extent(
                    code=code, hdd=HDD, embedded_system=True)
                self.assertEqual(
                    {'extent': 'perimeter_strip', 'width_m': 1.2}, ordinary)
                self.assertEqual({'extent': 'full_area'}, embedded)

    def test_legacy_naming_and_reuse_conventions(self):
        model, _ = self.applied_model()
        walls = [s for s in model.getSurfaces()
                 if s.outsideBoundaryCondition() == 'Outdoors' and s.surfaceType() == 'Wall']
        names = list(dict.fromkeys(s.construction().get().nameString() for s in walls))
        self.assertEqual(1, len(names),
                         'identical base constructions share ONE customized copy')
        self.assertRegex(names[0], r':U-0\.27',
                         'legacy BTAP naming convention (costing keys on it)')

    def test_fdwr_and_srr_mutators(self):
        from btap.modeling.envelope import geometry as Geometry

        model, audit = self.applied_model(apply_fdwr=True, apply_srr=True)
        census = Geometry.exposed_walls(model)
        # (2000-778)/3000 = 0.4074
        limit = self.n.max_fdwr(code='necb2020', hdd=HDD)
        self.assertAlmostEqual(limit, census['fdwr'], delta=0.03,
                               msg='windows rebuilt to the FDWR limit')
        for wall in census['walls']:
            for ss in wall.subSurfaces():
                self.assertEqual('FixedWindow', ss.subSurfaceType())

        roofs = Geometry.exposed_roofs(model)
        self.assertAlmostEqual(0.02, roofs['srr'], delta=0.002,
                               msg='skylights at 2% of gross roof area')
        self.assertTrue(any(e['step'] == 'geometry'
                            and '3.2.1.4' in str(e.get('article', ''))
                            for e in audit.entries))

    def test_film_convention_default_and_optout(self):
        from btap.modeling.envelope import constructions as Constructions

        films_model, audit = self.applied_model()  # default include_films: True
        btap_model, btap_audit = self.applied_model(include_films=False)
        films_wall = next(s for s in films_model.getSurfaces()
                          if s.outsideBoundaryCondition() == 'Outdoors'
                          and s.surfaceType() == 'Wall')
        btap_wall = next(s for s in btap_model.getSurfaces()
                         if s.nameString() == films_wall.nameString())
        films_c = films_wall.construction().get().to_Construction().get() \
            .thermalConductance().get()
        btap_c = btap_wall.construction().get().to_Construction().get() \
            .thermalConductance().get()
        self.assertGreater(
            films_c, btap_c,
            'default (films) mode: construction conductance is higher so the OVERALL '
            '(with films) U meets the table')
        # default: overall U with films equals the table value (1.4.1.2 definition)
        r_films = Constructions.film_r('wall', 'outdoors')
        overall_u = 1.0 / ((1.0 / films_c) + r_films)
        self.assertAlmostEqual(0.265, overall_u, delta=1e-3)
        # opt-out: construction-only conductance equals the table value (old BTAP)
        self.assertAlmostEqual(0.265, btap_c, delta=1e-4)
        self.assertTrue(any(e['action'] == 'film convention'
                            and e.get('article') == 'Division A 1.4.1.2.(1)'
                            and 'code-literal' in str(e.get('value', ''))
                            for e in audit.entries))
        self.assertTrue(any(e['action'] == 'film convention'
                            and 'BTAP' in str(e.get('value', ''))
                            for e in btap_audit.entries))

    # 1.4.1.2 "building envelope" scope: an unconditioned attic's deck/gables
    # are NOT envelope (constructions untouched); the ceiling below IS — set to
    # the ROOF row by the inclination rule. The model cannot prove that the
    # attic is unvented, so the Note's exclusion withholds the enclosure credit
    # and the exterior requirement applies conservatively. BOTH sentence
    # numbers are edition-owned: NECB 2020 numbers them (6) and (4), NECB 2025
    # (4) and (3).
    # See test_interzone_citation_is_edition_owned below.
    @needs_sdk
    def test_interzone_citation_is_edition_owned(self):
        """The D-24 interzone citation must name EACH edition's own sentences.

        Article 3.1.1.7 keeps its number across editions but was restructured
        from eight sentences to four, so the two clauses D-24 rests on MOVED:

            enclosed unconditioned space, U = 6.25   2020 (4)  ->  2025 (3)
            inclination, wall versus roof at 60 deg  2020 (6)  ->  2025 (4)

        The site emitted the literal `3.1.1.7.(4)` for both editions, so on a
        2025 run the report cited the INCLINATION clause while claiming the
        enclosure credit, and never cited inclination at all. An article number
        surviving unchanged is not evidence its sentences did (Sol, D-100
        envelope batch).
        """
        import openstudio

        from btap.audit import AuditLog
        from btap.codes import resolve

        expected = {
            "necb2020": ("3.1.1.7.(4)", "3.1.1.7.(6)"),
            "necb2025": ("3.1.1.7.(3)", "3.1.1.7.(4)"),
        }
        for code, (credit, inclination) in expected.items():
            with self.subTest(code=code):
                ruleset = resolve(code)
                self.assertEqual(credit, ruleset.article("enclosed_unconditioned_credit"))
                self.assertEqual(inclination, ruleset.article("assembly_inclination"))

                model = openstudio.model.Model()
                cond = openstudio.model.Space.fromFloorPrint(
                    print_at(0.0), 3.0, model).get()
                attic = openstudio.model.Space.fromFloorPrint(
                    print_at(3.0), 2.0, model).get()
                spaces = openstudio.model.SpaceVector()
                for s in (cond, attic):
                    spaces.append(s)
                openstudio.model.matchSurfaces(spaces)
                attic.setPartofTotalFloorArea(False)
                mat = openstudio.model.StandardOpaqueMaterial(
                    model, 'MediumSmooth', 0.02, 0.5, 800, 1000)
                ins = openstudio.model.StandardOpaqueMaterial(
                    model, 'MediumSmooth', 0.2, 0.03, 45, 1000)
                seed = openstudio.model.Construction(model)
                seed.setLayers([mat, ins, mat])
                for s in model.getSurfaces():
                    s.setConstruction(seed)

                audit = AuditLog()
                self.n.apply_prescriptive(model, code=code, hdd=HDD, audit=audit)
                cited = [e.get("article", "") for e in audit.entries
                         if e.get("ruling") == "D-24" and e.get("article")]
                self.assertTrue(cited, "D-24 emitted no article citation")
                joined = " ".join(cited)
                self.assertIn(f"Note A-{credit}", joined,
                              f"{code} must cite its own enclosure-credit exclusion")
                self.assertIn(inclination, joined,
                              f"{code} must cite its own inclination sentence")
                other = expected["necb2025" if code == "necb2020" else "necb2020"]
                stray = [n for n in other if n not in (credit, inclination)
                         and n in joined]
                self.assertEqual([], stray,
                                 f"{code} cited the other edition's numbering: {stray}")

    def test_attic_scope_deck_untouched_ceiling_retargeted(self):
        import openstudio

        from btap.audit import AuditLog
        from btap.modeling.envelope import constructions as Constructions

        model = openstudio.model.Model()
        cond = openstudio.model.Space.fromFloorPrint(print_at(0.0), 3.0, model).get()
        attic = openstudio.model.Space.fromFloorPrint(print_at(3.0), 2.0, model).get()
        spaces = openstudio.model.SpaceVector()
        for s in (cond, attic):
            spaces.append(s)
        openstudio.model.matchSurfaces(spaces)
        attic.setPartofTotalFloorArea(False)

        # seed every surface with a real layered construction
        mat = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.02, 0.5, 800, 1000)
        ins = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.2, 0.03, 45, 1000)
        seed = openstudio.model.Construction(model)
        seed.setLayers([mat, ins, mat])
        for s in model.getSurfaces():
            s.setConstruction(seed)
        deck = next(s for s in attic.surfaces()
                    if s.surfaceType() == 'RoofCeiling'
                    and s.outsideBoundaryCondition() == 'Outdoors')
        deck_before = deck.construction().get().nameString()

        audit = AuditLog()
        self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD, audit=audit)

        self.assertEqual(deck_before, deck.construction().get().nameString(),
                         'attic deck is not envelope — construction untouched')
        ceiling = next(s for s in cond.surfaces()
                       if s.surfaceType() == 'RoofCeiling'
                       and s.outsideBoundaryCondition() == 'Surface')
        target = 1.0 / ((1.0 / 0.156)
                        - Constructions.film_r('roofceiling', 'outdoors'))
        self.assertAlmostEqual(
            target,
            ceiling.construction().get().to_Construction().get().thermalConductance().get(),
            delta=1e-4,
            msg='ceiling to attic uses the exterior roof row without an unsupported credit')
        attic_floor = next(s for s in attic.surfaces() if s.surfaceType() == 'Floor')
        self.assertEqual(ceiling.construction().get().nameString(),
                         attic_floor.construction().get().nameString(),
                         'paired surface carries the same construction')
        scope = next(
            entry for entry in audit.entries
            if entry.get('ruling') == 'D-24'
            and 'not part of the building envelope' in entry['action']
        )
        self.assertEqual('Division A 1.4.1.2.(1)', scope['article'])

    def test_conditioned_interzone_temperature_limb_is_disclosed(self):
        import openstudio

        from btap.audit import AuditLog

        model = openstudio.model.Model()
        lower = openstudio.model.Space.fromFloorPrint(print_at(0.0), 3.0, model).get()
        upper = openstudio.model.Space.fromFloorPrint(print_at(3.0), 3.0, model).get()
        spaces = openstudio.model.SpaceVector()
        for space in (lower, upper):
            spaces.append(space)
        openstudio.model.matchSurfaces(spaces)
        material = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.2, 0.03, 45, 1000)
        seed = openstudio.model.Construction(model)
        seed.setLayers([material])
        for surface in model.getSurfaces():
            surface.setConstruction(seed)

        audit = AuditLog()
        self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD, audit=audit)

        disclosures = [
            entry for entry in audit.warnings
            if entry.get('ruling') == 'D-24'
            and entry.get('article') == 'Division A 1.4.1.2.(1)'
        ]
        self.assertEqual(1, len(disclosures),
                         'the paired boundary is disclosed once, not once per face')
        self.assertIn('greater than 10 C', disclosures[0]['action'])

    def test_thermal_bridging_preserves_inside_interzone_pair(self):
        import openstudio

        from btap.audit import AuditLog

        model = openstudio.model.Model()
        lower = openstudio.model.Space.fromFloorPrint(
            print_at(0.0), 3.0, model).get()
        upper = openstudio.model.Space.fromFloorPrint(
            print_at(3.0), 3.0, model).get()
        lower.setName('Lower conditioned space')
        upper.setName('Upper space without setpoints')
        zone = openstudio.model.ThermalZone(model)
        lower.setThermalZone(zone)
        setpoint = openstudio.model.ScheduleConstant(model)
        setpoint.setValue(20.0)
        thermostat = openstudio.model.ThermostatSetpointDualSetpoint(model)
        thermostat.setHeatingSetpointTemperatureSchedule(setpoint)
        thermostat.setCoolingSetpointTemperatureSchedule(setpoint)
        zone.setThermostatSetpointDualSetpoint(thermostat)

        spaces = openstudio.model.SpaceVector()
        spaces.append(lower)
        spaces.append(upper)
        openstudio.model.matchSurfaces(spaces)

        concrete = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumRough', 0.2, 1.5, 2200, 900)
        insulation = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.1, 0.04, 30, 1200)
        tile = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.02, 0.05, 800, 900)
        ceiling_construction = openstudio.model.Construction(model)
        ceiling_construction.setLayers([concrete, insulation, tile])
        floor_construction = openstudio.model.Construction(model)
        floor_construction.setLayers([tile, insulation, concrete])
        ceiling = next(
            surface for surface in lower.surfaces()
            if surface.outsideBoundaryCondition() == 'Surface'
            and surface.surfaceType() == 'RoofCeiling')
        floor = ceiling.adjacentSurface().get()
        ceiling.setName('Interzone ceiling')
        floor.setName('Interzone floor')
        ceiling.setConstruction(ceiling_construction)
        floor.setConstruction(floor_construction)
        for surface in model.getSurfaces():
            if surface != ceiling and surface != floor:
                surface.setConstruction(ceiling_construction)

        before = {
            surface.nameString(): (
                tuple(layer.nameString()
                      for layer in surface.construction().get()
                      .to_Construction().get().layers()),
                surface.construction().get().to_Construction().get()
                .thermalConductance().get(),
            )
            for surface in (ceiling, floor)
        }
        reference = model.clone().to_Model()
        audit = AuditLog()
        self.n.apply_prescriptive(
            reference, code='necb2020', hdd=HDD,
            thermal_bridging='regular (BETBG)', audit=audit)

        reference_pair = (
            reference.getSurfaceByName('Interzone ceiling').get(),
            reference.getSurfaceByName('Interzone floor').get(),
        )
        after = {
            surface.nameString(): (
                tuple(layer.nameString()
                      for layer in surface.construction().get()
                      .to_Construction().get().layers()),
                surface.construction().get().to_Construction().get()
                .thermalConductance().get(),
            )
            for surface in reference_pair
        }
        self.assertEqual(before, after)
        self.assertEqual(
            before,
            {
                surface.nameString(): (
                    tuple(layer.nameString()
                    for layer in surface.construction().get()
                    .to_Construction().get().layers()),
                    surface.construction().get().to_Construction().get()
                    .thermalConductance().get(),
                )
                for surface in (ceiling, floor)
            },
            'the submitted model remains unchanged when its reference clone is transformed')
        self.assertTrue(any(
            entry.get('ruling') == 'D-24'
            and 'greater than 10 C' in entry.get('action', '')
            for entry in audit.warnings))
        self.assertFalse(any(
            entry.get('target') in ('Interzone ceiling', 'Interzone floor')
            and 'surface derated for linear thermal bridging' in entry.get('action', '')
            for entry in audit.entries))

    def test_simple_ground_equivalent_ua_is_one_decision_naming_every_floor(self):
        """The approximation is disclosed once without losing floor inputs."""
        from btap.audit import AuditLog

        model = load_raw_fixture()
        audit = AuditLog()
        self.n.apply_prescriptive(model, code='necb2020', hdd=HDD, audit=audit)

        no_kiva = [s.nameString() for s in model.getSurfaces()
                   if s.isGroundSurface() and s.surfaceType() == 'Floor'
                   and not s.adjacentFoundation().is_initialized()]
        self.assertTrue(no_kiva, 'the fixture must exercise the no-Kiva path')

        strip = [
            entry for entry in audit.entries
            if entry.get('article') == '3.2.3.3.(3)'
            and entry.get('ruling') == 'D-32'
            and 'uniform equivalent UA' in entry['action']
        ]
        self.assertEqual(
            1, len(strip),
            f'{len(no_kiva)} simple floors must be ONE decision; got '
            f'{len(strip)}')

        inputs = strip[0].get('inputs') or {}
        self.assertEqual(len(no_kiva), inputs.get('floors'),
                         'the count is stated so a reader need not tally')
        self.assertEqual(
            sorted(no_kiva),
            sorted(row['floor'] for row in inputs.get('surfaces') or []),
            'every floor is named with its actual equivalent-UA inputs')
        self.assertIn('NOT an exact geometric band', strip[0]['action'])
        self.assertFalse(any(
            'NO Kiva foundation' in warning.get('action', '')
            for warning in audit.warnings))

    def test_many_interzone_pairs_are_disclosed_in_ONE_warning(self):
        """90 identical sentences is one fact told ninety times.

        A real office archetype produced 90 of these — 40% of all 228
        warnings, every one the same sentence with a different surface pair.
        The condition is a property of the MODEL (no intended >10 C difference
        is established anywhere), so the per-pair warning buried the rest of
        the trail an AHJ reader needs.

        `test_conditioned_interzone_temperature_limb_is_disclosed` cannot
        catch this: its model has ONE pair, so aggregated and per-pair output
        are indistinguishable. This one stacks four spaces for three pairs.

        No disclosure is lost — the pairs ride in `inputs`.
        """
        import openstudio

        from btap.audit import AuditLog

        model = openstudio.model.Model()
        spaces = openstudio.model.SpaceVector()
        for z in (0.0, 3.0, 6.0, 9.0):
            spaces.append(
                openstudio.model.Space.fromFloorPrint(print_at(z), 3.0,
                                                      model).get())
        openstudio.model.matchSurfaces(spaces)
        material = openstudio.model.StandardOpaqueMaterial(
            model, 'MediumSmooth', 0.2, 0.03, 45, 1000)
        seed = openstudio.model.Construction(model)
        seed.setLayers([material])
        for surface in model.getSurfaces():
            surface.setConstruction(seed)

        audit = AuditLog()
        self.n.apply_prescriptive(
            model, code='necb2020', hdd=HDD, audit=audit)

        disclosures = [
            entry for entry in audit.warnings
            if entry.get('ruling') == 'D-24'
            and entry.get('article') == 'Division A 1.4.1.2.(1)'
            and 'greater than 10 C' in str(entry.get('action'))
        ]
        self.assertEqual(
            1, len(disclosures),
            'four stacked spaces make three interzone pairs and must be '
            'disclosed in ONE warning, not three: got '
            + repr([d.get('target') for d in disclosures]))

        inputs = disclosures[0].get('inputs') or {}
        self.assertEqual(3, inputs.get('assemblies'),
                         'the count is stated so a reader need not tally')
        self.assertEqual(3, len(inputs.get('pairs') or []),
                         'every pair is still named — aggregating must not '
                         'drop the disclosure it summarises')

    def test_windows_preserve_shgc(self):
        import openstudio

        model = load_raw_fixture()
        # give one wall a window with a known SHGC before applying
        wall = next(s for s in model.getSurfaces()
                    if s.outsideBoundaryCondition() == 'Outdoors'
                    and s.surfaceType() == 'Wall')
        wall.setWindowToWallRatio(0.3)
        glazing = openstudio.model.SimpleGlazing(model)
        glazing.setUFactor(3.5)
        glazing.setSolarHeatGainCoefficient(0.42)
        construction = openstudio.model.Construction(model)
        construction.setLayers([glazing])
        for ss in wall.subSurfaces():
            ss.setSubSurfaceType('FixedWindow')
            ss.setConstruction(construction)

        self.n.apply_prescriptive(model, code='necb2020', hdd=HDD)
        ss = wall.subSurfaces()[0]
        new_glazing = ss.construction().get().to_Construction().get() \
            .layers()[0].to_SimpleGlazing().get()
        self.assertAlmostEqual(1.9, new_glazing.uFactor(), delta=1e-6,
                               msg='window U at Table 3.2.2.3 value')
        self.assertAlmostEqual(0.42, new_glazing.solarHeatGainCoefficient(), delta=1e-6,
                               msg='SHGC preserved')

    def test_unresolvable_hdd_raises(self):
        with self.assertRaises(ValueError):
            self.n.apply_prescriptive(load_raw_fixture(), code='necb2020')


if __name__ == '__main__':
    unittest.main()
