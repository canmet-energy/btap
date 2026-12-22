"""P2 gate: NECB 2020 Table 8.4.4.7.-A selection rules, one test per rule, each
quoting the code text it implements. Pure logic — synthetic facts, no OpenStudio
model needed (but the catalog resolution test touches the SDK-free catalog)."""

from __future__ import annotations

import copy
import re
import unittest
from unittest import mock

from btap.audit import AuditLog
from btap.codes import resolve
from btap.codes.necb import hvac, loads
from btap.codes.necb.hvac import reference
from btap.modeling.hvac import catalog


def group(zones=None, heated=True, cooled=True, heat_fuels=None,
          heat_pump=False, heat_pump_sources=None, cooling_kw=10.0,
          family=None, family_guess=None, zonal_units=None,
          declared_equipment_class=None):
    """A characterized zone group.

    `zonal_units` and `declared_equipment_class` carry the EQUIPMENT, and a
    residential fixture that needs Table 8.4.4.7.-A's identity branch must set
    one of them. `family` no longer qualifies anything: it is resolved from an
    air loop's NAME against our catalogue, so reading it as an equipment fact
    made the answer depend on who authored the model (D-108; Sol, `331`). Real
    `zone_terminal` and `wshp` builds carry `['ptac']` / `['pthp']` / `['wshp']`
    here, which is why no catalogue row's assignment changed when the family
    route was removed — only synthetic fixtures using the shortcut did.
    """
    return {'zones': zones or ['Z1'], 'air_loop': 'L1', 'family': family,
            'catalog_name': None, 'family_guess': family_guess,
            'heated': heated, 'cooled': cooled,
            'heating_energy_types': ['NaturalGas'] if heat_fuels is None else heat_fuels,
            'cooling_energy_types': ['Electricity'] if cooled else [],
            'heat_pump': heat_pump, 'heat_pump_sources': heat_pump_sources or [],
            'terminal_type': 'none', 'design_cooling_kw': cooling_kw,
            'zonal_units': zonal_units or [], 'loop_dx_cooling': False,
            'packaged_unitary': False, 'ventilation_sized': False,
            'declared_equipment_class': declared_equipment_class,
            'evidence': []}


def facts_for(*groups):
    return {'built_by_gem': False, 'zone_groups': list(groups), 'plants': [],
            'purchased_energy': {'heating': False, 'cooling': False}}


_TEST_SPACE_TYPES = {
    'Office - enclosed': ('Space Function', 'Office enclosed <= 25 m2', 'General Area'),
    'Office': ('Space Function', 'Office enclosed <= 25 m2', 'General Area'),
    'Classroom/lecture/training': (
        'Space Function', 'Classroom/Lecture hall/Training room other',
        'Assembly Area'),
    'Data centre': (
        'Space Function', 'Computer/Server room-sch-A', 'Wildcard'),
    'Storage garage': (
        'Space Function', 'Storage garage interior', 'Warehouse Area'),
    'Warehouse - med/blk': (
        'Space Function', 'Warehouse storage area medium to bulky palletized items',
        'Warehouse Area'),
    'Warehouse - refrigerated': (
        'Space Function', 'Warehouse storage area medium to bulky palletized items',
        'Warehouse Area'),
    'Food preparation': (
        'Space Function', 'Food preparation area', 'Supermarket/Food Services Area'),
    'Dwelling units general': (
        'Space Function', 'Dwelling units general', 'Residential/Accomodation Area'),
    'Hotel/Motel - rooms': (
        'Hotel/Motel', 'WholeBuilding', 'Residential/Accomodation Area'),
    'Multi-unit residential': (
        'Space Function', 'Dwelling units general', 'Residential/Accomodation Area'),
    'Museum archives': (
        'Museum', 'WholeBuilding', 'Historical Collections Area'),
    'Museum general exhibition area': (
        'Space Function', 'Museum general exhibition area', 'Historical Collections Area'),
    'Museum restoration room': (
        'Space Function', 'Museum restoration room', 'Historical Collections Area'),
    'Washroom - other': (
        'Space Function', 'Washroom - other-sch-A', 'Wildcard'),
    'Convention centre exhibit space': (
        'Space Function', 'Convention centre exhibit space', 'Assembly Area'),
    'Zamboni staging pit': (
        'Space Function', 'Zamboni staging pit', 'Not in catalog'),
}


def _zone_space_types_for(zone_types):
    out = {}
    for zone, label in zone_types.items():
        building_type, space_type, category = _TEST_SPACE_TYPES[label]
        out[zone] = [{
            'space': f'{zone} space',
            'building_type': building_type,
            'space_type': space_type,
            'catalog_category': category,
            'floor_area_m2': 100.0,
        }]
    return out


def select(groups, zone_types=None, storeys=1, audit=None, **building_extra):
    building = {'storeys': storeys}
    if zone_types is not None:
        building['zone_space_types'] = _zone_space_types_for(zone_types)
    building.update(building_extra)
    return hvac.select_reference_systems(facts=facts_for(*groups), building=building,
                                         code='necb2020', audit=audit)


class TestNecbSelector(unittest.TestCase):

    def test_exact_catalog_overrides_and_wildcard_mappings_both_editions(self):
        from btap.codes.necb.hvac import reference

        for edition in ('2020', '2025'):
            rules = hvac.rules(edition)['selection']
            catalog_pairs = {
                tuple(pair) for pair in loads.SpaceTypes.list_pairs(edition)
            }
            for label, identity in rules['zone_type_aliases'].items():
                with self.subTest(edition=edition, zone_type_alias=label):
                    self.assertIn((identity['building_type'], identity['space_type']),
                                  catalog_pairs)
            for override in rules['catalog_category_overrides']:
                with self.subTest(edition=edition, override=override['space_type']):
                    self.assertIn((override['building_type'], override['space_type']),
                                  catalog_pairs)
            for mapping in rules['closest_space_types'].values():
                self.assertIn(mapping['category'],
                              {row['category'] for row in rules['categories']})

            for building_type, space_type, expected in (
                    ('Space Function',
                     'Classroom/Lecture hall/Training room other',
                     'Assembly Area'),
                    ('Space Function', 'Storage garage interior', 'Automotive Area'),
                    ('Space Function', 'Museum general exhibition area', 'Assembly Area'),
                    ('Space Function', 'Museum restoration room',
                     'Historical Collections Area'),
                    ('Sports arena', 'WholeBuilding', 'Indoor Arena'),
                    ('Space Function', 'Washroom - other-sch-A', 'General Area'),
                    ('Space Function',
                     'Washroom - space designed to ANSI/IES RP-28 '
                     '(used primarily by residents)-sch-A',
                     'Residential/Accommodation Area'),
                    ('Space Function', 'Computer/Server room-sch-A',
                     'Data Processing Area')):
                with self.subTest(edition=edition, space_type=space_type):
                    catalog_record = loads.SpaceTypes.record(
                        building_type, space_type, edition=edition)
                    audit = AuditLog()
                    category = reference._category_for(
                        {'zones': ['Z1']},
                        {'zone_space_types': {'Z1': [{
                            'building_type': building_type,
                            'space_type': space_type,
                            'catalog_category': catalog_record[
                                'necb_hvac_system_selection_type'],
                            'floor_area_m2': 10.0,
                        }]}},
                        rules, audit)
                    self.assertEqual(expected, category)
                    if building_type == 'Sports arena':
                        self.assertTrue(any(
                            entry.get('ahj') == 'AHJ-32'
                            for entry in audit.warnings))

            wildcard_bases = {
                re.sub(r'-sch-[A-K]\Z', '', record['space_type'])
                for record in loads.table(edition, 'space_types')
                if record['necb_hvac_system_selection_type'] == 'Wildcard'
            }
            self.assertEqual(wildcard_bases, set(rules['closest_space_types']))

    def test_mixed_categories_use_a_strict_floor_area_majority(self):
        from btap.codes.necb.hvac import reference
        from btap.codes.necb.path import _resolve_ahj_conditions

        records = [
            {'space': 'Office', 'building_type': 'Space Function',
             'space_type': 'Office enclosed <= 25 m2',
             'catalog_category': 'General Area', 'floor_area_m2': 70.0},
            {'space': 'Server room', 'building_type': 'Space Function',
             'space_type': 'Computer/Server room-sch-A',
             'catalog_category': 'Wildcard', 'floor_area_m2': 30.0},
        ]
        for code in ('necb2020', 'necb2025'):
            with self.subTest(code=code):
                ruleset = resolve(code)
                audit = AuditLog()
                assignments = reference._select_reference_systems(
                    facts=facts_for(group(zones=['Z1'], cooling_kw=25.0)),
                    building={'storeys': 1,
                              'zone_space_types': {'Z1': records}},
                    ruleset=ruleset, audit=audit)
                reversed_assignments = reference._select_reference_systems(
                    facts=facts_for(group(zones=['Z1'], cooling_kw=25.0)),
                    building={'storeys': 1,
                              'zone_space_types': {'Z1': list(reversed(records))}},
                    ruleset=ruleset, audit=AuditLog())

                assignment, = assignments
                self.assertEqual(3, assignment.reference_system)
                self.assertEqual('General Area', assignment.category)
                self.assertIsNone(assignment.target_selection_conflict)
                assumption = assignment.target_selection_assumption
                self.assertEqual('General Area', assumption['selected_category'])
                self.assertEqual(100.0, assumption['total_floor_area_m2'])
                self.assertEqual(0.7, next(
                    item['area_fraction'] for item in assumption['candidate_systems']
                    if item['category'] == 'General Area'))
                self.assertEqual(assignment.reference_system,
                                 reversed_assignments[0].reference_system)
                warning, = [entry for entry in audit.warnings
                            if entry.get('ahj') == 'AHJ-33']
                self.assertEqual('D-121 D-125', warning['ruling'])
                self.assertEqual(
                    {'Data Processing Area': 30.0, 'General Area': 70.0},
                    warning['inputs']['category_floor_area_m2'])

                run = type('Run', (), {
                    'report': {'annual': True, 'code': code},
                    'ruleset': ruleset,
                })()
                _resolve_ahj_conditions(run, audit)
                self.assertEqual(
                    'conditional', run.report['compliance_determination'])
                self.assertEqual(
                    ['AHJ-33'],
                    run.report['compliance_determination_reason']['ahj_ids'])

    def test_mixed_categories_without_a_strict_majority_stay_unresolved(self):
        from btap.codes.necb.hvac import reference

        office = {'space': 'Office', 'building_type': 'Space Function',
                  'space_type': 'Office enclosed <= 25 m2',
                  'catalog_category': 'General Area', 'floor_area_m2': 50.0}
        server = {'space': 'Server room', 'building_type': 'Space Function',
                  'space_type': 'Computer/Server room-sch-A',
                  'catalog_category': 'Wildcard', 'floor_area_m2': 50.0}
        no_majority = [
            office,
            dict(server, **{'floor_area_m2': 30.0}),
            {'space': 'Storage', 'building_type': 'Space Function',
             'space_type': 'Storage garage interior',
             'catalog_category': 'Warehouse Area', 'floor_area_m2': 20.0},
        ]
        missing_area = [office, dict(server, **{'floor_area_m2': None})]
        for code in ('necb2020', 'necb2025'):
            for records in ([office, server], no_majority, missing_area):
                with self.subTest(code=code, areas=[
                        item.get('floor_area_m2') for item in records]):
                    audit = AuditLog()
                    assignment, = reference._select_reference_systems(
                        facts=facts_for(group(zones=['Z1'], cooling_kw=25.0)),
                        building={'storeys': 1,
                                  'zone_space_types': {'Z1': records}},
                        ruleset=resolve(code), audit=audit)
                    self.assertIsNone(assignment.target_selection_assumption)
                    self.assertIsNotNone(assignment.target_selection_conflict)
                    self.assertTrue(any(entry.get('ahj') == 'AHJ-32'
                                        for entry in audit.warnings))
                    self.assertFalse(any(entry.get('ahj') == 'AHJ-33'
                                         for entry in audit.warnings))

    def test_different_categories_with_same_reference_system_are_not_a_conflict(self):
        audit = AuditLog()
        assignment = select(
            [group()], {'Z1': 'Office - enclosed'}, audit=audit,
            zone_space_types={
                'Z1': [
                    {'space': 'Office', 'building_type': 'Space Function',
                     'space_type': 'Office enclosed <= 25 m2',
                     'catalog_category': 'General Area',
                     'floor_area_m2': 70.0},
                    {'space': 'Classroom', 'building_type': 'Space Function',
                     'space_type': 'Classroom/Lecture hall/Training room other',
                     'catalog_category': 'Assembly Area',
                     'floor_area_m2': 30.0},
                ]})[0]
        self.assertEqual(3, assignment.reference_system)
        self.assertIsNone(assignment.target_selection_conflict)
        self.assertFalse(any(entry.get('ahj') == 'AHJ-32'
                             for entry in audit.warnings))

    def test_system_conflict_with_a_strict_majority_uses_area_category(self):
        audit = AuditLog()
        assignment = select(
            [group(cooling_kw=25.0)],
            {'Z1': 'Office - enclosed'}, audit=audit,
            zone_space_types={
                'Z1': [
                    {'space': 'Office', 'building_type': 'Space Function',
                     'space_type': 'Office enclosed <= 25 m2',
                     'catalog_category': 'General Area',
                     'floor_area_m2': 70.0},
                    {'space': 'Server room', 'building_type': 'Space Function',
                     'space_type': 'Computer/Server room-sch-A',
                     'catalog_category': 'Wildcard',
                     'floor_area_m2': 30.0},
                ]})[0]
        self.assertEqual(3, assignment.reference_system)
        self.assertEqual('General Area', assignment.category)
        self.assertIsNone(assignment.target_selection_conflict)
        self.assertEqual('General Area',
                         assignment.target_selection_assumption['selected_category'])
        self.assertTrue(any(entry.get('ahj') == 'AHJ-33'
                            for entry in audit.warnings))

    def test_incompatible_category_target_withholds_the_determination(self):
        from types import SimpleNamespace

        from btap.codes.necb import path

        for code, article in (('necb2020', '8.4.4.7.(1)'),
                              ('necb2025', '8.4.5.7.(1)')):
            with self.subTest(code=code):
                run = SimpleNamespace(
                    compliant=True, report={}, audit=AuditLog(), state={})
                path._record_reference_limitations(run, [{
                    'reason': 'mixed_reference_hvac_categories_not_resolved',
                    'blocks': ['Zone 1'],
                    'conflicts': [{'candidate_systems': [2, 3]}],
                }])
                path._refuse_determination(
                    run, run.state['target_not_established'], code)

                self.assertIsNone(run.compliant)
                self.assertEqual('no_determination',
                                 run.report['compliance_determination'])
                self.assertEqual(article,
                                 run.report['no_determination']['article'])
                warning = next(w for w in run.audit.warnings
                               if 'NO DETERMINATION' in str(w.get('action')))
                self.assertEqual('AHJ-32', warning['ahj'])

    # "(2) Small individual spaces in the proposed building that are located
    #  among larger spaces of another space type shall be considered ancillary
    #  to that larger space ... The HVAC system serving that space in the
    #  reference building shall be the same as the one for the larger space
    #  type." (Table 8.4.4.7.-A, Note (2))
    _OFFICE = {'space': 'Office', 'building_type': 'Space Function',
               'space_type': 'Office enclosed <= 25 m2',
               'catalog_category': 'General Area', 'floor_area_m2': 70.0}
    _SERVER = {'space': 'Server room', 'building_type': 'Space Function',
               'space_type': 'Computer/Server room-sch-A',
               'catalog_category': 'Wildcard', 'floor_area_m2': 30.0}

    def test_declared_ancillary_space_resolves_a_mixed_block(self):
        audit = AuditLog()
        assignment = select(
            [group(cooling_kw=25.0)], audit=audit,
            zone_space_types={'Z1': [self._OFFICE, self._SERVER]},
            ancillary_spaces={'Server room': 'Office'})[0]

        self.assertEqual((3, 'General Area'),
                         (assignment.reference_system, assignment.category))
        self.assertIsNone(assignment.target_selection_conflict)
        self.assertFalse(any(entry.get('ahj') == 'AHJ-32'
                             for entry in audit.warnings))
        decision = next(entry for entry in audit.entries
                        if entry['level'] == 'decision'
                        and entry['target'] == 'Server room')
        self.assertEqual('Table 8.4.4.7.-A Note (2)', decision['article'])
        self.assertEqual('Office', decision['inputs']['host_space'])

    def test_ancillary_space_in_its_own_block_takes_the_host_system(self):
        office = dict(self._OFFICE, adjacent_spaces=['Server room'])
        server = dict(self._SERVER, adjacent_spaces=['Office'])
        blocks = {'Z1': [office], 'Z2': [server]}

        undeclared = select([group(zones=['Z1', 'Z2'], cooling_kw=25.0)],
                            zone_space_types=blocks)
        declared = select([group(zones=['Z1', 'Z2'], cooling_kw=25.0)],
                          zone_space_types=blocks,
                          ancillary_spaces={'Server room': 'Office'})

        self.assertEqual(
            {'Z2': 2}, {zone: a.reference_system for a in undeclared
                        for zone in a.zones if zone == 'Z2'})
        self.assertEqual(
            {'Z1': 3, 'Z2': 3}, {zone: a.reference_system for a in declared
                                 for zone in a.zones})

    def test_declarations_the_model_contradicts_are_refused(self):
        apart = {'Z1': [self._OFFICE], 'Z2': [self._SERVER]}
        together = {'Z1': [self._OFFICE, self._SERVER]}
        cases = {
            'not located among': (apart, {'Server room': 'Office'}),
            'not smaller than': (
                {'Z1': [dict(self._OFFICE, floor_area_m2=30.0),
                        self._SERVER]},
                {'Server room': 'Office'}),
            'not a floor-area space': (together, {'Closet': 'Office'}),
            'itself declared ancillary': (
                together, {'Server room': 'Office', 'Office': 'Server room'}),
            'ancillary to itself': (together, {'Office': 'Office'}),
        }
        for expected, (blocks, declared) in cases.items():
            with self.subTest(expected):
                with self.assertRaisesRegex(ValueError, expected):
                    select([group(zones=sorted(blocks), cooling_kw=25.0)],
                           zone_space_types=blocks, ancillary_spaces=declared)

    def test_connected_ancillary_cluster_reaches_host_through_storage(self):
        zone_types = {
            'Z1': [dict(self._space_record(
                'Gym', 'Classroom/lecture/training', 100.0),
                        adjacent_spaces=['Storage'])],
            'Z2': [dict(self._space_record(
                'Storage', 'Warehouse - med/blk', 10.0),
                        adjacent_spaces=['Gym', 'Washroom'])],
            'Z3': [dict(self._space_record(
                'Washroom', 'Office - enclosed', 5.0),
                        adjacent_spaces=['Storage'])],
        }
        selection = resolve('necb2020').rules('hvac')['selection']
        designations, _, problems = reference._ancillary_designations(
            {'zone_space_types': zone_types,
             'ancillary_spaces': {
                 'Storage': 'Gym', 'Washroom': 'Gym'}},
            selection)

        self.assertFalse(problems)
        for space in ('Storage', 'Washroom'):
            self.assertEqual(
                ['Storage', 'Washroom'],
                designations[space]['ancillary_cluster_spaces'])
            self.assertEqual(
                15.0,
                designations[space]['ancillary_cluster_floor_area_m2'])
        self.assertEqual(
            [{'space': 'Storage', 'via': 'interior surface'},
             {'space': 'Gym', 'via': 'interior surface'}],
            designations['Washroom']['vicinity'])

    def test_ancillary_cluster_area_is_checked_in_aggregate(self):
        zone_types = {
            'Z1': [dict(self._space_record(
                'Gym', 'Classroom/lecture/training', 30.0),
                        adjacent_spaces=['Storage'])],
            'Z2': [dict(self._space_record(
                'Storage', 'Warehouse - med/blk', 20.0),
                        adjacent_spaces=['Gym', 'Washroom'])],
            'Z3': [dict(self._space_record(
                'Washroom', 'Office - enclosed', 15.0),
                        adjacent_spaces=['Storage'])],
        }
        _, _, problems = reference._ancillary_designations(
            {'zone_space_types': zone_types,
             'ancillary_spaces': {
                 'Storage': 'Gym', 'Washroom': 'Gym'}},
            resolve('necb2020').rules('hvac')['selection'])

        self.assertTrue(any('cluster' in problem
                            and 'not smaller' in problem
                            for problem in problems))

    def test_disconnected_or_mixed_host_ancillary_cluster_is_refused(self):
        gym = dict(self._space_record(
            'Gym', 'Classroom/lecture/training', 100.0),
                   adjacent_spaces=['Storage'])
        storage = dict(self._space_record(
            'Storage', 'Warehouse - med/blk', 10.0),
                       adjacent_spaces=['Gym', 'Washroom'])
        washroom = self._space_record(
            'Washroom', 'Office - enclosed', 5.0)
        selection = resolve('necb2020').rules('hvac')['selection']
        storage['adjacent_spaces'] = ['Gym']
        _, _, disconnected = reference._ancillary_designations(
            {'zone_space_types': {
                'Z1': [gym], 'Z2': [storage], 'Z3': [washroom]},
             'ancillary_spaces': {
                 'Storage': 'Gym', 'Washroom': 'Gym'}},
            selection)
        self.assertTrue(any('no same-zone or matched-interior-surface path'
                            in problem for problem in disconnected))

        office = dict(self._space_record(
            'Office', 'Office - enclosed', 100.0),
                      adjacent_spaces=['Washroom'])
        storage['adjacent_spaces'] = ['Gym', 'Washroom']
        washroom['catalog_category'] = 'Data Processing Area'
        washroom['adjacent_spaces'] = ['Storage', 'Office']
        _, _, mixed = reference._ancillary_designations(
            {'zone_space_types': {
                'Z1': [gym], 'Z2': [storage],
                'Z3': [washroom, office]},
             'ancillary_spaces': {
                 'Storage': 'Gym', 'Washroom': 'Office'}},
            selection)
        self.assertTrue(any('different host-type regions' in problem
                            for problem in mixed))

    def test_preflight_reads_vicinity_from_matched_surfaces(self):
        import openstudio

        from btap.codes import compliance, resolve
        from btap.codes.necb import path
        from btap.codes.necb.hvac import reference

        def floor_print(x0, width):
            points = openstudio.Point3dVector()
            for x, y in ((x0, 0.0), (x0, 10.0), (x0 + width, 10.0),
                         (x0 + width, 0.0)):
                points.append(openstudio.Point3d(x, y, 0.0))
            return points

        model = openstudio.model.Model()
        for name, x0, width, space_type in (
                ('Office', 0.0, 7.0, 'Office enclosed <= 25 m2'),
                ('Server room', 7.0, 3.0, 'Computer/Server room-sch-A')):
            space = openstudio.model.Space.fromFloorPrint(
                floor_print(x0, width), 3.0, model).get()
            space.setName(name)
            tagged = openstudio.model.SpaceType(model)
            tagged.setStandardsBuildingType('Space Function')
            tagged.setStandardsSpaceType(space_type)
            space.setSpaceType(tagged)
            space.setThermalZone(openstudio.model.ThermalZone(model))
        ruleset = resolve('necb2020')
        declared = {'Server room': 'Office'}

        self.assertRegex(
            '\n'.join(reference.ancillary_designation_problems(
                model, ruleset, declared)),
            'not located among')
        with self.assertRaises(compliance.PreflightError):
            path._validate_ancillary_spaces(
                model, ruleset, AuditLog(), {'ancillary_spaces': declared})

        spaces = openstudio.model.SpaceVector()
        for space in model.getSpaces():
            spaces.append(space)
        openstudio.model.matchSurfaces(spaces)
        self.assertEqual([], reference.ancillary_designation_problems(
            model, ruleset, declared))

    def test_ancillary_suggestions_are_review_only_and_show_selection_effect(self):
        zone_types = {
            'Z1': [
                self._space_record('Office', 'Office - enclosed', 70.0),
                self._space_record('Server room', 'Data centre', 30.0),
            ],
        }
        facts = facts_for(group(zones=['Z1'], cooling_kw=25.0))
        facts_before = copy.deepcopy(facts)
        zone_types_before = copy.deepcopy(zone_types)

        with mock.patch.object(reference, '_zone_space_types',
                               return_value=zone_types):
            report = reference.ancillary_space_suggestions(
                None, resolve('necb2020'), building={'storeys': 1},
                facts=facts)
            repeated = reference.ancillary_space_suggestions(
                None, resolve('necb2020'), building={'storeys': 1},
                facts=facts)
        with mock.patch.object(
                reference, '_zone_space_types',
                return_value={'Z1': list(reversed(zone_types['Z1']))}):
            reordered = reference.ancillary_space_suggestions(
                None, resolve('necb2020'), building={'storeys': 1},
                facts=facts)

        self.assertEqual(report, repeated)
        self.assertEqual(report, reordered)
        self.assertEqual(facts_before, facts)
        self.assertEqual(zone_types_before, zone_types)
        suggestion = next(row for row in report['spaces']
                          if row['space'] == 'Server room')
        self.assertEqual('unconfirmed_candidate', suggestion['status'])
        self.assertEqual('General Area',
                         suggestion['candidates'][0]['host_category'])
        self.assertEqual('thermal zone',
                         suggestion['candidates'][0]['vicinity'][0]['via'])
        effect = suggestion['candidates'][0]['selection_effect']
        self.assertTrue(effect['changed'])
        self.assertFalse(effect['before']['selection_conflict'])
        self.assertIsNotNone(effect['before']['selection_assumption'])
        self.assertFalse(effect['after']['selection_conflict'])
        self.assertIsNone(effect['after']['selection_assumption'])
        self.assertTrue(suggestion['candidates'][0]['confirmation_required'])
        confirmed = {
            suggestion['space']: suggestion['candidates'][0]['host_space']}
        designations, _, problems = reference._ancillary_designations(
            {'zone_space_types': zone_types,
             'ancillary_spaces': confirmed},
            resolve('necb2020').rules('hvac')['selection'])
        self.assertFalse(problems)
        self.assertIn('Server room', designations)
        self.assertEqual([], report['existing_declarations'])
        self.assertIn('cannot establish', report['notice'])

    def test_auto_policy_accepts_only_an_unambiguous_valid_candidate_both_editions(self):
        zone_types = {
            'Z1': [dict(self._space_record(
                'Office', 'Office - enclosed', 100.0),
                        adjacent_spaces=['Server A'])],
            'Z2': [dict(self._space_record(
                'Server A', 'Data centre', 10.0),
                        adjacent_spaces=['Office', 'Server B'])],
            'Z3': [dict(self._space_record(
                'Server B', 'Data centre', 5.0),
                        adjacent_spaces=['Server A'])],
        }
        for code in ('necb2020', 'necb2025'):
            ruleset = resolve(code)
            facts = facts_for(group(
                zones=['Z1', 'Z2', 'Z3'], cooling_kw=25.0))
            original_facts = copy.deepcopy(facts)
            with self.subTest(code=code), mock.patch.object(
                    reference, '_zone_space_types',
                    return_value=zone_types):
                result = reference.resolve_ancillary_policy(
                    None, ruleset, building={'storeys': 1},
                    policy='auto', facts=facts)
                repeated = reference.resolve_ancillary_policy(
                    None, ruleset, building={'storeys': 1},
                    policy='auto', facts=facts)

            self.assertEqual(
                {'Server A': 'Office', 'Server B': 'Office'},
                result['report']['effective_declarations'])
            self.assertEqual(result, repeated)
            self.assertEqual(original_facts, facts)
            self.assertEqual(
                ['Server A', 'Server B'],
                [record['space']
                 for record in result['report']['inferred_relationships']])
            inferred = result['report']['inferred_relationships'][0]
            self.assertEqual('auto_inferred', inferred['origin'])
            self.assertEqual(code, inferred['code'])
            self.assertEqual(ruleset.edition, inferred['edition'])
            self.assertTrue(inferred['vicinity'])
            self.assertEqual(10.0, inferred['floor_area_m2'])
            self.assertEqual(
                15.0, inferred['ancillary_cluster_floor_area_m2'])
            self.assertEqual(100.0, inferred['host_type_floor_area_m2'])
            self.assertIn('assumption', inferred['inference_rationale'])
            self.assertEqual(
                result['report']['provenance']['sha256'],
                repeated['report']['provenance']['sha256'])

            auto_audit = AuditLog()
            auto_building = {
                **result['building'], "zone_space_types": zone_types}
            auto_assignments = reference._select_reference_systems(
                facts=facts, building=auto_building, ruleset=ruleset,
                audit=auto_audit)
            explicit_assignments = reference._select_reference_systems(
                facts=facts,
                building={'storeys': 1, 'zone_space_types': zone_types,
                          'ancillary_spaces': {
                              'Server A': 'Office', 'Server B': 'Office'}},
                ruleset=ruleset, audit=AuditLog())
            self.assertEqual(
                [(a.reference_system, a.category,
                  a.target_selection_conflict) for a in explicit_assignments],
                [(a.reference_system, a.category,
                  a.target_selection_conflict) for a in auto_assignments])
            inferred_entry = next(
                entry for entry in auto_audit.entries
                if entry.get('target') == 'Server A'
                and entry.get('ruling') == 'D-121 D-124')
            self.assertEqual('AHJ-32', inferred_entry['ahj'])
            self.assertEqual('auto_inferred',
                             inferred_entry['inputs']['origin'])

    def test_reference_plan_reuses_characterization_for_auto_policy(self):
        ruleset = resolve('necb2020')
        facts = facts_for(group(zones=['Z1'], cooling_kw=25.0))
        effective = {
            'storeys': 1,
            'ancillary_spaces': {'Server room': 'Office'},
            '_inferred_ancillary_spaces': {'Server room': {
                'space': 'Server room', 'host_space': 'Office',
                'origin': 'auto_inferred'}},
        }
        policy_report = {
            'policy': 'auto', 'rule': 'Table 8.4.4.7.-A Note (2)',
            'explicit_declarations': {},
            'inferred_relationships': [
                {'space': 'Server room', 'host_space': 'Office'}],
            'provenance': {
                'sha256': 'fingerprint',
                'explicit_declarations': {},
                'inferred_declarations': {'Server room': 'Office'},
            },
        }
        ancillary = {
            'building': effective, 'report': policy_report,
            'stop_before_simulation': False,
        }
        audit = AuditLog()
        with mock.patch.object(
                reference, '_reconcile_declared_storeys'), \
                mock.patch.object(reference, '_clear_proposed_part_load_classes'), \
                mock.patch.object(reference, '_clear_proposed_capacity_ownership'), \
                mock.patch.object(
                    reference._classify, 'characterize',
                    return_value=facts) as characterize, \
                mock.patch.object(
                    reference, 'resolve_ancillary_policy',
                    return_value=ancillary) as resolve_policy, \
                mock.patch.object(
                    reference, '_reference_target_limitations',
                    return_value=[]), \
                mock.patch.object(
                    reference, '_building_info',
                    return_value={'storeys': 1}) as building_info, \
                mock.patch.object(
                    reference, '_select_reference_systems',
                    return_value=[]) as select_systems, \
                mock.patch.object(
                    reference, 'conditioned_blocks', return_value={}):
            plan = reference._select_reference_plan(
                None, ruleset, {'storeys': 1}, audit, None)

        characterize.assert_called_once_with(None, audit=audit)
        resolve_policy.assert_called_once()
        self.assertIs(facts, resolve_policy.call_args.kwargs['facts'])
        self.assertEqual(
            effective, building_info.call_args.args[1])
        self.assertEqual(
            {'storeys': 1}, select_systems.call_args.kwargs['building'])
        self.assertEqual(effective, plan.result.building)
        self.assertEqual(policy_report, plan.result.ancillary_policy_report)
        self.assertTrue(any(
            entry['action'] == 'effective ancillary policy recorded'
            for entry in audit.entries))
        self.assertTrue(any(
            'AUTO ANCILLARY POLICY ACCEPTED' in entry['action']
            for entry in audit.warnings))

    def test_auto_uses_one_representative_of_a_connected_host_region(self):
        zone_types = {
            'Z1': [
                self._space_record('Office A', 'Office - enclosed', 40.0),
                self._space_record('Office B', 'Office - enclosed', 40.0),
                self._space_record('Server room', 'Data centre', 20.0),
            ],
        }
        facts = facts_for(group(zones=['Z1'], cooling_kw=25.0))
        for code in ('necb2020', 'necb2025'):
            ruleset = resolve(code)
            with self.subTest(code=code), mock.patch.object(
                    reference, '_zone_space_types', return_value=zone_types) as census:
                result = reference.resolve_ancillary_policy(
                    None, ruleset, building={'storeys': 1}, facts=facts)
                census.return_value = {'Z1': list(reversed(zone_types['Z1']))}
                repeated = reference.resolve_ancillary_policy(
                    None, ruleset, building={'storeys': 1}, facts=facts)
                strict = reference.resolve_ancillary_policy(
                    None, ruleset, building={'storeys': 1}, facts=facts, policy='strict')
                explicit = reference.resolve_ancillary_policy(
                    None, ruleset, building={'storeys': 1, 'ancillary_spaces': {
                        'Server room': 'Office B'}}, facts=facts, policy='strict')
            self.assertEqual(result, repeated)
            report = result['report']
            self.assertEqual([], report['ambiguous_candidates'])
            self.assertEqual([], report['unresolved_blocks'])
            self.assertFalse(strict['stop_before_simulation'])
            self.assertEqual({}, strict['report']['effective_declarations'])
            self.assertEqual([], strict['report']['inferred_relationships'])
            self.assertFalse(explicit['stop_before_simulation'])
            self.assertEqual({'Server room': 'explicit'}, explicit['report']['declaration_origins'])
            inferred, = report['inferred_relationships']
            self.assertEqual('Office A', inferred['host_space'])
            self.assertEqual(['Office A', 'Office B'], inferred['candidate_hosts'])
            self.assertEqual('auto_inferred', inferred['origin'])
            self.assertEqual({'Server room': 'Office A'}, report['effective_declarations'])
            self.assertEqual(
                reference._select_reference_systems(
                    facts=facts, ruleset=ruleset, building={
                        **explicit['building'], 'zone_space_types': zone_types}),
                reference._select_reference_systems(
                    facts=facts, ruleset=ruleset, building={
                        **result['building'], 'zone_space_types': zone_types}))

    def test_auto_leaves_disconnected_and_competing_host_regions_inactive(self):
        office = self._space_record('Office A', 'Office - enclosed', 40.0)
        server = dict(self._space_record('Server room', 'Data centre', 20.0),
                      adjacent_spaces=['Other host'])
        facts = facts_for(group(zones=['Z1', 'Z2'], cooling_kw=25.0))
        for code in ('necb2020', 'necb2025'):
            for other_type in ('Office - enclosed', 'Classroom/lecture/training'):
                zone_types = {'Z1': [office, server], 'Z2': [
                    self._space_record('Other host', other_type, 60.0)]}
                with self.subTest(code=code, other=other_type), mock.patch.object(
                        reference, '_zone_space_types', return_value=zone_types):
                    report = reference.resolve_ancillary_policy(
                        None, resolve(code), building={'storeys': 1}, facts=facts)['report']
                self.assertEqual({}, report['effective_declarations'])
                row, = report['ambiguous_candidates']
                candidates = row['candidates']
                self.assertEqual([['Office A'], ['Other host']],
                                 [candidate['host_type_spaces'] for candidate in candidates])
                if other_type != 'Office - enclosed':
                    self.assertNotEqual(candidates[0]['selection_effect']['after'],
                                        candidates[1]['selection_effect']['after'])
                self.assertFalse(report['effective_declarations'])

    def test_auto_refuses_connected_cluster_when_individual_suggestions_fit_but_sum_does_not(self):
        zone_types = {'Z1': [
            self._space_record('Office A', 'Office - enclosed', 20.0),
            self._space_record('Office B', 'Office - enclosed', 30.0),
            self._space_record('Server A', 'Data centre', 25.0),
            self._space_record('Server B', 'Data centre', 25.0),
        ]}
        facts = facts_for(group(zones=['Z1'], cooling_kw=25.0))
        for code in ('necb2020', 'necb2025'):
            with self.subTest(code=code), mock.patch.object(
                    reference, '_zone_space_types', return_value=zone_types):
                report = reference.resolve_ancillary_policy(
                    None, resolve(code), building={'storeys': 1}, facts=facts)['report']
            self.assertEqual({}, report['effective_declarations'])
            self.assertTrue(report['unresolved_blocks'])
            self.assertTrue(any(
                cluster['cluster'] == ['Server A', 'Server B']
                and 'not smaller' in ' '.join(cluster.get('problems', ()))
                for cluster in report['rejected_clusters']))

    def test_auto_rechecks_alternate_configurations_with_the_complete_set(self):
        zone_types = {zone: [
            self._space_record(f'{zone} Office A', 'Office - enclosed', 40.0),
            self._space_record(f'{zone} Office B', 'Office - enclosed', 40.0),
            self._space_record(f'{zone} Server', 'Data centre', 20.0),
        ] for zone in ('Z1', 'Z2')}
        facts = facts_for(group(zones=['Z1', 'Z2'], cooling_kw=25.0))
        selections = reference._ancillary_selections

        def combined_configuration(building, facts, ruleset, proposed_annual):
            targets = selections(building, facts, ruleset, proposed_annual)
            declared = building['ancillary_spaces']
            if len(declared) == 2 and declared['Z1 Server'] == 'Z1 Office B':
                targets['Z1']['config'] = {'different_option': True}
            return targets

        for code in ('necb2020', 'necb2025'):
            with self.subTest(code=code), mock.patch.object(
                    reference, '_zone_space_types', return_value=zone_types), \
                    mock.patch.object(reference, '_ancillary_selections',
                                      side_effect=combined_configuration):
                report = reference.resolve_ancillary_policy(
                    None, resolve(code), building={'storeys': 1}, facts=facts)['report']
                self.assertEqual({}, report['effective_declarations'])
                self.assertEqual([], report['accepted_clusters'])
                self.assertEqual(2, len(report['rejected_clusters']))
                self.assertTrue(all(
                    'host representatives differ with the complete accepted set'
                    in cluster.get('problems', [])
                    for cluster in report['rejected_clusters']))

    def test_shared_or_separate_proposed_hvac_does_not_replace_vicinity(self):
        import openstudio

        zone_types = {'Z1': [self._space_record('Server', 'Data centre', 20.0)],
                      'Z2': [self._space_record('Office', 'Office - enclosed', 60.0)]}
        for code in ('necb2020', 'necb2025'):
            for layout in ('shared', 'separate', 'missing'):
                model = openstudio.model.Model()
                zones = [openstudio.model.ThermalZone(model) for _ in range(2)]
                for name, zone in zip(zone_types, zones):
                    zone.setName(name)
                if layout != 'missing':
                    loop = openstudio.model.AirLoopHVAC(model)
                    loop.setName('Server air loop')
                    self.assertTrue(loop.addBranchForZone(zones[0]))
                    control = openstudio.model.SetpointManagerSingleZoneReheat(model)
                    control.setControlZone(zones[0])
                    self.assertTrue(control.addToNode(loop.supplyOutletNode()))
                    if layout == 'separate':
                        loop = openstudio.model.AirLoopHVAC(model)
                        loop.setName('Office air loop')
                    self.assertTrue(loop.addBranchForZone(zones[1]))
                    baseboard = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
                    self.assertTrue(baseboard.addToThermalZone(zones[0]))
                facts = reference._classify.characterize(model)
                before = str(model)
                with self.subTest(code=code, layout=layout), mock.patch.object(
                        reference, '_zone_space_types', return_value=zone_types):
                    report = reference.resolve_ancillary_policy(
                        model, resolve(code), building={'storeys': 1}, facts=facts)['report']
                self.assertEqual(before, str(model))
                self.assertEqual({}, report['effective_declarations'])
                hvac = report['candidate_report'].get('proposed_hvac_evidence')
                if layout == 'shared':
                    source = hvac['thermal_blocks']['Z1']
                    self.assertEqual(source['air_loops'],
                                     hvac['thermal_blocks']['Z2']['air_loops'])
                    self.assertEqual(['Z1'], source['air_loops'][0]['control_zones'])
                    self.assertTrue(source['observed_heating'])
                    self.assertFalse(source['observed_cooling'])
                    self.assertTrue(any('Baseboard' in unit['type']
                                        for unit in source['zone_equipment']))
                    self.assertTrue(any('no same-zone' in rejected['reason']
                                        for row in report['rejected_candidates']
                                        for rejected in row['rejected']))

    def test_strict_policy_preserves_valid_explicit_declarations(self):
        zone_types = {
            'Z1': [
                self._space_record('Office', 'Office - enclosed', 70.0),
                self._space_record('Server room', 'Data centre', 30.0),
            ],
        }
        facts = facts_for(group(zones=['Z1'], cooling_kw=25.0))
        explicit = {'Server room': 'Office'}
        with mock.patch.object(reference, '_zone_space_types',
                               return_value=zone_types):
            result = reference.resolve_ancillary_policy(
                None, resolve('necb2025'),
                building={'storeys': 1, 'ancillary_spaces': explicit},
                policy='strict', facts=facts)

        self.assertFalse(result['stop_before_simulation'])
        self.assertEqual(explicit, result['report']['explicit_declarations'])
        self.assertEqual(explicit, result['report']['effective_declarations'])
        self.assertEqual([], result['report']['inferred_relationships'])
        self.assertEqual({}, result['building'][
            '_inferred_ancillary_spaces'])

    def test_ancillary_suggestions_reject_large_storage_and_report_no_vicinity(self):
        zone_types = {
            'Z1': [
                self._space_record('Office', 'Office - enclosed', 70.0),
                self._space_record('Storage', 'Storage garage', 80.0),
            ],
            'Z2': [self._space_record('Remote office', 'Office - enclosed',
                                      50.0)],
            'Z3': [self._space_record('Remote storage', 'Storage garage',
                                      20.0)],
        }
        facts = facts_for(group(zones=['Z1', 'Z2', 'Z3'], cooling_kw=25.0))

        with mock.patch.object(reference, '_zone_space_types',
                               return_value=zone_types):
            report = reference.ancillary_space_suggestions(
                None, resolve('necb2025'), building={'storeys': 1},
                facts=facts)
            policy = reference.resolve_ancillary_policy(
                None, resolve('necb2025'), building={'storeys': 1},
                policy='auto', facts=facts)

        storage = next(row for row in report['spaces']
                       if row['space'] == 'Storage')
        self.assertEqual('rejected', storage['status'])
        self.assertRegex(storage['rejected'][0]['reason'], 'not smaller')
        remote = next(row for row in report['spaces']
                      if row['space'] == 'Remote storage')
        self.assertEqual('rejected', remote['status'])
        self.assertRegex(
            remote['rejected'][0]['reason'],
            'no same-zone or matched-interior-surface path')
        self.assertEqual('necb2025', report['code'])
        effective = policy['report']['effective_declarations']
        self.assertNotIn('Storage', effective)
        self.assertNotIn('Remote storage', effective)
        rejected = {
            row['space'] for row in policy['report']['rejected_candidates']}
        self.assertTrue({'Storage', 'Remote storage'} <= rejected)

    def test_ancillary_suggestions_propagate_through_a_declared_cluster(self):
        zone_types = {
            'Z1': [dict(self._space_record(
                'Gym', 'Classroom/lecture/training', 100.0),
                        adjacent_spaces=['Storage'])],
            'Z2': [dict(self._space_record(
                'Storage', 'Warehouse - med/blk', 10.0),
                        adjacent_spaces=['Gym', 'Washroom'])],
            'Z3': [dict(self._space_record(
                'Washroom', 'Office - enclosed', 5.0),
                        adjacent_spaces=['Storage'])],
        }
        facts = facts_for(group(zones=['Z1', 'Z2', 'Z3'], cooling_kw=25.0))

        with mock.patch.object(reference, '_zone_space_types',
                               return_value=zone_types):
            report = reference.ancillary_space_suggestions(
                None, resolve('necb2020'), building={
                    'storeys': 1,
                    'ancillary_spaces': {'Storage': 'Gym'},
                }, facts=facts)
            unconfirmed_chain = reference.ancillary_space_suggestions(
                None, resolve('necb2020'), building={'storeys': 1},
                facts=facts)

        washroom = next(row for row in report['spaces']
                        if row['space'] == 'Washroom')
        gym = next(candidate for candidate in washroom['candidates']
                   if candidate['host_space'] == 'Gym')
        self.assertEqual('unconfirmed_candidate', washroom['status'])
        self.assertEqual(['Storage', 'Washroom'], gym['suggested_cluster'])
        self.assertEqual(15.0, gym['cluster_floor_area_m2'])
        self.assertTrue(gym['confirmation_required'])
        self.assertEqual(
            {'Storage': 'Gym'},
            {entry['space']: entry['host_space']
             for entry in report['existing_declarations']})
        washroom = next(row for row in unconfirmed_chain['spaces']
                        if row['space'] == 'Washroom')
        gym = next(candidate for candidate in washroom['candidates']
                   if candidate['host_space'] == 'Gym')
        self.assertEqual(['Storage', 'Washroom'], gym['suggested_cluster'])
        self.assertEqual(15.0, gym['cluster_floor_area_m2'])
        self.assertTrue(gym['confirmation_required'])
        self.assertEqual([], unconfirmed_chain['existing_declarations'])

    def test_candidate_path_does_not_cross_an_intermediate_larger_than_host(self):
        zone_types = {
            'Z1': [dict(self._space_record(
                'Gym', 'Classroom/lecture/training', 100.0),
                        adjacent_spaces=['Storage'])],
            'Z2': [dict(self._space_record(
                'Storage', 'Warehouse - med/blk', 150.0),
                        adjacent_spaces=['Gym', 'Washroom'])],
            'Z3': [dict(self._space_record(
                'Washroom', 'Office - enclosed', 5.0),
                        adjacent_spaces=['Storage'])],
        }
        facts = facts_for(group(zones=['Z1', 'Z2', 'Z3'], cooling_kw=25.0))

        with mock.patch.object(reference, '_zone_space_types',
                               return_value=zone_types):
            report = reference.ancillary_space_suggestions(
                None, resolve('necb2020'), building={'storeys': 1},
                facts=facts)

        washroom = next(row for row in report['spaces']
                        if row['space'] == 'Washroom')
        self.assertNotIn(
            'Gym', {candidate['host_space']
                    for candidate in washroom['candidates']})

    def test_multiple_hosts_are_ambiguous_and_existing_declarations_are_kept(self):
        zone_types = {
            'Z1': [
                self._space_record('Office A', 'Office - enclosed', 40.0),
                self._space_record('Office B', 'Office - enclosed', 40.0),
                self._space_record('Server room', 'Data centre', 20.0),
            ],
        }
        facts = facts_for(group(zones=['Z1'], cooling_kw=25.0))
        with mock.patch.object(reference, '_zone_space_types',
                               return_value=zone_types):
            ambiguous = reference.ancillary_space_suggestions(
                None, resolve('necb2020'), building={'storeys': 1},
                facts=facts)
            declared = reference.ancillary_space_suggestions(
                None, resolve('necb2020'),
                building={'storeys': 1,
                          'ancillary_spaces': {'Server room': 'Office A'}},
                facts=facts)

        result = next(row for row in ambiguous['spaces']
                      if row['space'] == 'Server room')
        self.assertEqual('ambiguous', result['status'])
        self.assertEqual(['Office A', 'Office B'],
                         [row['host_space'] for row in result['candidates']])
        self.assertNotIn('Server room',
                         {row['space'] for row in declared['spaces']})
        self.assertTrue(declared['existing_declarations'][0][
            'verified_model_evidence'])
        self.assertFalse(declared['unresolved_blocks'])

    @staticmethod
    def _space_record(name, label, area):
        building_type, space_type, category = _TEST_SPACE_TYPES[label]
        return {
            'space': name,
            'building_type': building_type,
            'space_type': space_type,
            'catalog_category': category,
            'floor_area_m2': area,
        }

    # "General Area: office, banking, healthcare clinic, library, retail/mall ...
    #  Maximum 2 storeys -> System 3; More than 2 storeys -> System 6" (Table 8.4.4.7.-A)
    def test_general_area_storey_split(self):
        low = select([group()], {'Z1': 'Office - enclosed'}, storeys=2)[0]
        self.assertEqual(3, low.reference_system)
        high = select([group()], {'Z1': 'Office - enclosed'}, storeys=3)[0]
        self.assertEqual(6, high.reference_system)
        self.assertRegex(''.join(high.articles), r'8\.4\.4\.7')

    # "Assembly Area ... Maximum 4 storeys -> System 3; More than 4 storeys -> System 6"
    def test_assembly_area_storey_split(self):
        self.assertEqual(3, select([group()], {'Z1': 'Classroom/lecture/training'},
                                   storeys=4)[0].reference_system)
        self.assertEqual(6, select([group()], {'Z1': 'Classroom/lecture/training'},
                                   storeys=5)[0].reference_system)

    # "Data Processing Area ... Where the proposed building or space has a cooling capacity
    #  exceeding 20 kW, the reference building or space shall use System 2; otherwise ...
    #  System 1." (Table 8.4.4.7.-A)
    def test_data_centre_cooling_threshold(self):
        big = select([group(cooling_kw=25.0)], {'Z1': 'Data centre'})[0]
        self.assertEqual(2, big.reference_system)
        small = select([group(cooling_kw=15.0)], {'Z1': 'Data centre'})[0]
        self.assertEqual(1, small.reference_system)
        # exactly 20 kW does NOT exceed 20 kW
        at = select([group(cooling_kw=20.0)], {'Z1': 'Data centre'})[0]
        self.assertEqual(1, at.reference_system)

    def test_data_centre_unsized_warns_and_takes_smaller_branch(self):
        audit = AuditLog()
        a = select([group(cooling_kw=None)], {'Z1': 'Data centre'}, audit=audit)[0]
        self.assertEqual(1, a.reference_system)
        self.assertTrue(any('needs a sized model' in w['action'] for w in audit.warnings))

    # "Automotive Area: repair garage or storage garage ... All sizes -> System 4"
    def test_automotive_area(self):
        self.assertEqual(4, select([group()], {'Z1': 'Storage garage'})[0].reference_system)

    # "Warehouse Area ... All sizes of non-refrigerated space -> System 4;
    #  All sizes of refrigerated space -> System 5"
    def test_warehouse_refrigerated_split(self):
        dry = select([group()], {'Z1': 'Warehouse - med/blk'})[0]
        self.assertEqual(4, dry.reference_system)
        cold = select([group()], {'Z1': 'Warehouse - med/blk'}, refrigerated_zones=['Z1'])[0]
        self.assertEqual(5, cold.reference_system)

    # "Supermarket/Food Service Area ... food preparation without kitchen hood -> System 3;
    #  food preparation with kitchen hood or vented appliance -> System 4"
    def test_food_service_kitchen_hood_split(self):
        no_hood = select([group()], {'Z1': 'Food preparation'})[0]
        self.assertEqual(3, no_hood.reference_system)
        hooded = select([group()], {'Z1': 'Food preparation'}, kitchen_hood_zones=['Z1'])[0]
        self.assertEqual(4, hooded.reference_system)

    # "Residential/Accommodation Area ... Where the proposed building or space is heated
    #  only, the reference building or space shall use System 1."
    def test_residential_heated_only(self):
        a = select([group(heated=True, cooled=False, cooling_kw=0.0)],
                   {'Z1': 'Dwelling units general'})[0]
        self.assertEqual(1, a.reference_system)
        self.assertEqual('build', a.action)

    # "Where ... heated as well as being cooled with an air-cooled unitary, packaged
    #  terminal or room air conditioner (or heat pumps), or fan coils, the reference ...
    #  shall be modeled as being identical to that of the proposed building or space"
    def test_residential_compatible_cooling_copies_proposed(self):
        # A packaged-terminal unit, carried as the EQUIPMENT a real
        # `zone_terminal` build puts in the model rather than as a family name.
        a = select([group(family='zone_terminal', zonal_units=['ptac'])],
                   {'Z1': 'Hotel/Motel - rooms'})[0]
        self.assertEqual('copy_proposed', a.action)
        self.assertIsNone(a.catalog_name)

    # D-34 (A1 ruled follow-legacy): a residential group WITH a heat pump takes
    # the 8.4.4.7.(4) ASHP redirect — never the copy rule, even though its
    # cooling family would otherwise qualify as compatible.
    def test_residential_heat_pump_redirects_not_copies(self):
        a = select([group(heat_pump=True, family='zone_terminal')],
                   {'Z1': 'Multi-unit residential'})[0]
        self.assertEqual('build', a.action)
        self.assertEqual('hp', a.reference_system)

    # D-37 (A2 ruled: printed split per Note A-8.4.4.13): a water-LOOP heat pump
    # (internal loop, aux boiler/tower allowed) KEEPS its Table -A selection —
    # 8.4.4.13.(1). Only air/water/ground-SOURCE heat pumps redirect ((2)).
    def test_water_loop_heat_pump_keeps_table_a_selection(self):
        a = select([group(heat_pump=True, heat_pump_sources=['water_loop'], family='wshp')],
                   {'Z1': 'Office - enclosed'})[0]
        self.assertEqual(3, a.reference_system, 'WLHP office stays on the General Area row')

    def test_external_source_heat_pump_redirects(self):
        a = select([group(heat_pump=True, heat_pump_sources=['external'], family='wshp')],
                   {'Z1': 'Office - enclosed'})[0]
        self.assertEqual('hp', a.reference_system,
                         'ground/water-source HP takes the 8.4.4.13.(2) redirect')

    def test_mixed_hp_sources_redirect(self):
        a = select([group(heat_pump=True, heat_pump_sources=['water_loop', 'air'])],
                   {'Z1': 'Office - enclosed'})[0]
        self.assertEqual('hp', a.reference_system,
                         'any non-water-loop HP in the group triggers the redirect')

    def test_hp_without_source_evidence_still_redirects(self):
        a = select([group(heat_pump=True, heat_pump_sources=[])],
                   {'Z1': 'Office - enclosed'})[0]
        self.assertEqual('hp', a.reference_system,
                         'unclassifiable source keeps the conservative redirect')

    # D-37 + D-34 composition: a residential WATER-LOOP HP is not a redirecting
    # heat pump, so it falls to the Table -A residential rules — and 'wshp' is
    # compatible cooling -> reference identical to proposed.
    def test_residential_water_loop_hp_copies_proposed(self):
        a = select([group(heat_pump=True, heat_pump_sources=['water_loop'],
                          family='wshp', zonal_units=['wshp'])],
                   {'Z1': 'Multi-unit residential'})[0]
        self.assertEqual('copy_proposed', a.action)

    # D-39 (A4 ruled conditional): Table -B System 5 heating "None" governs when
    # the proposed block is UNHEATED (cooling-only TPFC config); 8.4.4.1.(5)
    # overrides presence when the proposed block IS heated.
    def test_system5_unheated_proposed_builds_cooling_only(self):
        a = select([group(heated=False)], {'Z1': 'Warehouse - refrigerated'},
                   refrigerated_zones=['Z1'])[0]
        self.assertEqual(5, a.reference_system)
        self.assertEqual('none', a.config['heating'], 'Table -B "None" honoured')
        self.assertEqual(False, a.config['needs_boiler'])

    def test_system5_heated_proposed_keeps_heating(self):
        audit = AuditLog()
        a = select([group(heated=True)], {'Z1': 'Warehouse - refrigerated'},
                   refrigerated_zones=['Z1'], audit=audit)[0]
        self.assertEqual(5, a.reference_system)
        self.assertNotEqual('none', (a.config or {}).get('heating'),
                            '8.4.4.1.(5) presence override')
        self.assertTrue(any('8.4.4.1.(5)' in str(e.get('article') or '') for e in audit.entries))

    # "otherwise, the reference building or space shall use through-the-wall systems."
    def test_residential_otherwise_through_the_wall(self):
        a = select([group(family='vav_reheat', family_guess='multizone_vav')],
                   {'Z1': 'Multi-unit residential'})[0]
        self.assertEqual('through_the_wall', a.action)
        self.assertEqual(1, a.reference_system)

    # "Where the proposed building's HVAC system includes an air-source, water-source or
    #  ground-source heat pump ..., the reference building's HVAC system for that thermal
    #  block shall be an air-source heat pump described in Table 8.4.4.13." (8.4.4.13.(2))
    def test_heat_pump_override(self):
        a = select([group(heat_pump=True)], {'Z1': 'Office - enclosed'})[0]
        self.assertEqual('hp', a.reference_system)
        self.assertRegex(''.join(a.articles), r'8\.4\.4\.13')
        self.assertRegex(catalog.resolve(a.catalog_name)['legacy_name'], r'ASHP')

    # D-127 (#413, Reading A): a redirected System 6 block is one packaged heat
    # pump per thermal block; Table -B Note (3) grouping does not carry over.
    def test_heat_pump_redirect_of_a_system_6_block_audits_one_unit_per_block(self):
        audit = AuditLog()
        a = select([group(heat_pump=True)], {'Z1': 'Office - enclosed'}, storeys=3,
                   audit=audit)[0]
        self.assertEqual('hp', a.reference_system)
        entry = next(e for e in audit.entries if e.get('ruling') == 'D-127')
        self.assertEqual({'table_a_system': 6}, entry['inputs'])
        self.assertEqual('8.4.4.13.(2)(a); 8.4.4.13.(2)(f); Table 8.4.4.7.-B Note (3)',
                         entry['article'])
        low = AuditLog()
        select([group(heat_pump=True)], {'Z1': 'Office - enclosed'}, storeys=2, audit=low)
        self.assertFalse(any(e.get('ruling') == 'D-127' for e in low.entries),
                         'a System 3 block has no grouping to decline')

    # Table 8.4.4.13: "System 2 -> See Table 8.4.4.7.-B" (HP override does not apply)
    def test_heat_pump_does_not_override_system_2(self):
        a = select([group(heat_pump=True, cooling_kw=30.0)], {'Z1': 'Museum archives'})[0]
        self.assertEqual(2, a.reference_system)

    # 8.4.4.9.(4): "the energy type of the reference building's heating system shall be
    #  modeled as being identical to the energy type of the proposed building's heating system"
    def test_energy_type_follows_proposed(self):
        gas = select([group(heat_fuels=['NaturalGas'])], {'Z1': 'Office'})[0]
        self.assertEqual('gas', gas.energy_type)
        self.assertRegex(catalog.resolve(gas.catalog_name)['legacy_name'],
                         r'Gas|Hot Water')
        elec = select([group(heat_fuels=['Electricity'])], {'Z1': 'Office'})[0]
        self.assertEqual('electric', elec.energy_type)
        self.assertRegex(catalog.resolve(elec.catalog_name)['legacy_name'], r'Electric')

    # 8.4.4.6.(1): "one gas-fired modulating boiler ... shall be used to represent the
    #  purchased energy equipment"
    def test_purchased_heating_becomes_gas(self):
        a = select([group(heat_fuels=['Purchased'])], {'Z1': 'Office'})[0]
        self.assertEqual('gas', a.energy_type)

    # 8.4.4.7.(3): an unlisted exact catalog identity uses a disclosed
    # provisional category and makes the determination conditional.
    def test_unlisted_space_type_defaults_with_warning(self):
        audit = AuditLog()
        a = select([group()], {'Z1': 'Zamboni staging pit'}, audit=audit)[0]
        self.assertEqual('General Area', a.category)
        self.assertTrue(any('8.4.4.7.(3)' in str(w.get('article') or '')
                            for w in audit.warnings))
        self.assertTrue(any(w.get('ahj') == 'AHJ-32' for w in audit.warnings))

    def test_unconditioned_groups_get_no_assignment(self):
        a = select([group(heated=False, cooled=False, heat_fuels=[], cooling_kw=0.0)],
                   {'Z1': 'Office'})
        self.assertEqual([], a)

    # provenance lint: every selection rule block that sets a system carries article
    # citations at the file level, and all catalog names in system_definitions resolve
    def test_rules_provenance_and_catalog_names_resolve(self):
        rules = hvac.rules('2020')
        self.assertIn('8.4.4.7', rules['provenance']['articles'])
        for block in ('oversizing', 'heating_plant', 'furnace_staging', 'cooling_plant',
                      'dx_staging', 'hydronic_pumps'):
            self.assertTrue(rules[block]['article'], f'{block} missing article citation')
        for family in ('systems_1_3_4_5', 'system_6'):
            self.assertTrue(
                rules['fans'][family]['article'],
                f'fans/{family} missing article citation')
        for key, defn in rules['system_definitions'].items():
            if key == 'table':
                continue

            for fuel in ('gas', 'electric'):
                name = defn[fuel]['name']
                self.assertTrue(catalog.resolve(name),
                                f'unresolvable catalog name for system {key}/{fuel}')

    # D-45 (Table 8.4.4.7.-A): "Historical Collections Area: archival library,
    # museum and gallery archives" is a COLLECTIONS row — the archives OF museums
    # and galleries. A museum's public exhibition gallery is the "exhibit space"
    # of the Assembly Area row. Both directions pinned, and pinned so they do NOT
    # depend on the order the categories happen to sit in the ruleset.
    def test_museum_exhibition_is_assembly_and_restoration_is_collections(self):
        audit = AuditLog()
        gallery = select([group(zones=['Z1'])],
                         {'Z1': 'Museum general exhibition area'}, audit=audit)
        self.assertEqual('Assembly Area', gallery[0].category)
        self.assertEqual(3, gallery[0].reference_system, 'exhibit space, <= 4 storeys -> System 3')

        restoration = select([group(zones=['Z1'])],
                             {'Z1': 'Museum restoration room'}, audit=audit)
        self.assertEqual('Historical Collections Area', restoration[0].category)
        self.assertEqual(2, restoration[0].reference_system, 'collections space -> System 2')

        # A convention exhibit hall is an exhibit space too, with no museum wording.
        convention = select([group(zones=['Z1'])], {'Z1': 'Convention centre exhibit space'})
        self.assertEqual('Assembly Area', convention[0].category)

        # Order-independence: the exact D-45 override does not depend on the
        # position of either category in the ruleset.
        ruleset = copy.deepcopy(hvac.rules('2020'))
        ruleset['selection']['categories'].reverse()
        from btap.codes.necb.hvac import reference

        reversed_category = reference._category_for(
            {'zones': ['Z1'], 'air_loop': 'L1'},
            {'zone_space_types': _zone_space_types_for(
                {'Z1': 'Museum general exhibition area'})},
            ruleset['selection'], AuditLog())
        self.assertEqual('Assembly Area', reversed_category)

        museum_notes = [e for e in audit.entries if e.get('ruling') == 'D-45']
        self.assertEqual(2, len(museum_notes),
                         'each museum election records which row it took')
        self.assertTrue(
            all(e.get('article') == 'Table 8.4.4.7.-A' for e in museum_notes))


if __name__ == '__main__':
    unittest.main()
