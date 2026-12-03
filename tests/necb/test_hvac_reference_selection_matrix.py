"""D-58 — the proposed->reference verification matrix.

Every catalog system, built as a PROPOSED on the 5-zone fixture, characterized
and selected under four discriminating scenarios in BOTH supported editions,
must produce the ADJUDICATED reference assignment vendored in
fixtures/reference_selection_matrix.json — in BOTH naming passes: 'catalog'
(name resolution) and 'scrubbed' (randomized names, forcing the structural
detector foreign models hit).

The golden was adjudicated 2026-08-02 against Table 8.4.4.7.-A fetched from the
codes MCP (all 12 category rules match the printed table) plus the 8.4.4.13
heat-pump rules. D-58 establishes the corresponding 2025 provisions and
governs both code ids; see docs/necb_decisions.md.

Default run: a representative subset (every family + every special-rule shape).
FULL_MATRIX=1 runs all 108. The golden is NEVER regenerated from Python — the
Ruby suite's UPDATE_GOLDEN escape hatch is deliberately not ported (D-79: the
adjudicated matrix is the shared contract both ports read).

SCHEMA, since D-101: each scenario lists ONE ROW PER ASSIGNMENT with
``blocks`` — the thermal blocks that assignment serves — and the rows are NOT
deduplicated. The old schema carried a ``zones`` count per DEDUPLICATED row
(`if entry not in assignments`), so five single-zone units over five thermal
blocks and one shared unit over one block produced the same row, and the
schema could not express the thing the ruling changed. The adjudicated content
— system, action, energy type, catalog — is preserved verbatim from the
pre-change file; only multiplicity was derived, by applying D-101 to the
golden's own ``*_groups`` data (the conditioned blocks are the sum of ``zones``
over groups that are heated or cooled). Renaming the key was deliberate: a
stale golden fails on the schema instead of silently comparing two different
meanings of one number. The test additionally asserts the assignments PARTITION
the retained conditioned blocks, computed from the model, because five rows
naming one block are otherwise indistinguishable from five rows naming five.

One test per system, generated below, so pytest-xdist spreads the matrix over
every worker. As a single loop it was the longest test in CI (301 s of the
verify job's 332 s suite on 36 vCPUs); the subset-matching and one-test-per-
system checks keep the split from silently testing fewer systems.
"""

from __future__ import annotations

import json
import os
import re
import unittest

import btap.modeling as modeling
from btap.codes.necb import hvac
from btap.modeling.hvac import catalog
from tests.necb.hvac_helpers import load_fixture, sorted_zones
from tests.necb.reference_matrix_support import (
    ASSIGNMENT_KEYS,
    CODES,
    GOLDEN,
    SCENARIOS,
)
from tests.support import needs_sdk

# One representative per family plus every special-rule shape the matrix
# found interesting: plant HPs (hs09/14), district variants, DOAS+fan-coil
# composite, MAU+PTAC, shared PSZ (electric AND ashp), wshp, vrf, MZ built-up.
SUBSET = [
    'bb-elecbb', 'bb-hwbb-district', 'furnace-gas',
    'psz-elec-elecbb',
    'psz-ashp-gassupp-elecbb',
    # a heat-pump HOT-WATER plant with a gas boiler: 8.4.x.13.(2)(a). Its gas
    # auxiliary is the STRUCTURAL result (the boiler is the only non-heat-pump
    # heat), not a (2)(g)(i) election: the election inventory does not yet see
    # a plant-loop heat pump (Fable, #245; tracked on #244). Added 2026-11-27.
    'bb-hwbb-awhp-gasbu',
    # the same plant under four-pipe fan coils whose make-up air unit burns
    # gas directly: a cooled, air-handler shape on 8.4.x.13.(2)(a). Added
    # 2026-11-27 (#244, second set).
    'mau-fc4-gas-awhp-gasbu-scrollchiller',
    'mau-ptac-elec-elecbb',
    'mau-fc4-gas-chw-gasboiler-scrollchiller',
    'mau-fc2-gas-chw-gasboiler-scrollchiller',
    'vav-elec-elecbb-centrifchiller',
    'doas-fc4-elec-gasboiler-acscrollchiller',
    'doas-fc4-elec-district-acscrollchiller',
    'doas-acb-elec-elecbb-acscrollchiller',
    'doas-pcb-elec-elecbb-acscrollchiller',
    'doas-vrf-elec', 'doas-wshp-elec-gasboiler-fluidcooler',
    'ddvav-hw-gasboiler-scrollchiller',
    'pvav-hw-hwbb-hrv-gasboiler',
    'vav-hw-hwbb-erv-gasboiler-scrollchiller',
    'doas-ptac-ccashp-elecsupp-elecbb', 'doas-pthp-ashp-elecsupp', 'doas-fc4-hw-chw-gshp-elecboiler',
    'doas-fc4-ashp-elecsupp-awhp-elecboiler', 'evap',
    'uh-gas', 'windowac-elecbb', 'pthp',
    'wshp-gasboiler',
    # #259 shapes, added 2026-11-28: a parallel fan-powered-box terminal, a
    # dual-duct loop on direct coils (gas hot deck, DX cold deck), and a
    # ventilation-only loop whose blocks are neither heated nor cooled, so
    # they take no reference assignment.
    'pvav-elec-pfp', 'ddvav-gas-dx', 'doas-untempered',
    # #291: a condensing gas boiler plant. Selection reads the energy type, not
    # the boiler kind, so its record equals its conventional sibling's; this
    # row also copies the proposed in the residential scenario.
    'mau-fc4-gas-condgasboiler-scrollchiller',
]

MIXED_AIR_REFERENCE_HP_ROWS = (
    'cvrh-ashp-gasrh-hwbb-gasboiler',
    'cvrh-ashp-gasrh-elecbb',
    'cvrh-ashp-elecrh-hwbb-gasboiler',
    'cvrh-ashp-elecrh-elecbb',
)

#: `blocks` replaced `zones` with D-101. The old key counted the zones of
#: ONE assignment under serving-set grouping; this one counts the thermal
#: blocks of one assignment with every assignment listed, so the schema
#: change itself fails a stale golden instead of silently comparing two
#: different meanings of the same number.
_KEYS = ASSIGNMENT_KEYS

#: The prefix every generated per-system test carries.
PER_SYSTEM_PREFIX = 'test_reference_assignments_match_the_adjudicated_golden__'


def names_under_test():
    """``(ids, unmatched subset entries)``. Subset entries are catalogue ids,
    matched exactly. (Before the HVAC taxonomy they were legacy names matched
    prefix-or-exact; an id is short and stable, so a prefix match would only
    let one entry silently stand for a different row.)"""
    all_names = [r['id'] for r in catalog.rows()]
    if os.environ.get('FULL_MATRIX'):
        return all_names, []
    names, unmatched = [], []
    for want in SUBSET:
        found = next((n for n in all_names if n == want), None)
        if found is None:
            unmatched.append(want)
        elif found not in names:
            names.append(found)
    return names, unmatched


def _test_name(index, name):
    slug = re.sub(r'[^0-9a-zA-Z]+', '_', name).strip('_').lower()
    return f'{PER_SYSTEM_PREFIX}{index:03d}_{slug}'


@needs_sdk
class TestReferenceSelectionMatrix(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with open(GOLDEN, encoding='utf-8') as f:
            cls.golden = json.load(f)

    def compute_row(self, name, code='necb2020'):
        row = next(r for r in catalog.rows() if r['id'] == name)
        record = {'id': name, 'family': row['family']}
        for pass_ in ('catalog', 'scrubbed'):
            model = load_fixture()
            zones = sorted_zones(model)
            modeling.build_system(model, name, zones)
            if pass_ == 'scrubbed':
                for i, loop in enumerate(model.getAirLoopHVACs()):
                    loop.setName(f'Air System {i + 1}')
                for i, loop in enumerate(model.getPlantLoops()):
                    loop.setName(f'Plant {i + 1}')
            facts = modeling.characterize(model, audit=None)
            for label, scenario in SCENARIOS.items():
                zone_names = []
                for g in facts['zone_groups']:
                    for z in g['zones']:
                        if z not in zone_names:
                            zone_names.append(z)
                # The retained CONDITIONED blocks — what the assignments must
                # partition. An unheated, uncooled group gets no system.
                conditioned = []
                for g in facts['zone_groups']:
                    if not (g['heated'] or g['cooled']):
                        continue
                    for z in g['zones']:
                        if z not in conditioned:
                            conditioned.append(z)
                zone_types = {z: scenario['type'] for z in zone_names}
                info = {'storeys': scenario['storeys'], 'zone_types': zone_types,
                        'winter_design_temp_c': -20}
                assignments = []
                covered = []
                for a in hvac.select_reference_systems(
                        facts=facts, building=info, code=code, audit=None):
                    # NO DEDUPE. Multiplicity is the point since D-101: five
                    # single-zone units over five thermal blocks is a different
                    # reference from one unit over five, and collapsing
                    # identical rows hid exactly that. `blocks` replaces
                    # `zones` so a stale golden fails loudly rather than
                    # comparing a count against a count that now means
                    # something else.
                    assignments.append(
                        {'system': a.reference_system, 'action': str(a.action),
                         'energy_type': a.energy_type, 'catalog': a.catalog_name,
                         'blocks': len(a.zones)})
                    covered.extend(a.zones)
                record[f'{pass_}_{label}'] = assignments
                record[f'{pass_}_{label}__covered'] = covered
                record[f'{pass_}_{label}__conditioned'] = conditioned
        return record

    @staticmethod
    def normalize(assignments):
        out = []
        for a in (assignments or []):
            out.append({k: a.get(k) for k in _KEYS})
        return out

    def check_system(self, name):
        expected = next((r for r in self.golden if r['id'] == name), None)
        self.assertIsNotNone(
            expected,
            f"'{name}' missing from the golden. The golden is NEVER regenerated "
            f"from Python (D-79): ADD the row and adjudicate it against Table "
            f"8.4.x.7.-A, or remove the catalogue entry. 'Regenerate' is what "
            f"the file header forbids, and this message used to say it")
        for code in CODES:
            actual = self.compute_row(name, code=code)
            for pass_ in ('catalog', 'scrubbed'):
                for label in SCENARIOS:
                    key = f'{pass_}_{label}'
                    self.assertEqual(
                        self.normalize(expected[key]),
                        self.normalize(actual[key]),
                        f'{name} / {code} / {key}: reference assignment '
                        'drifted from the adjudicated matrix')
                    # D-101: the assignments must PARTITION the retained
                    # conditioned blocks — every one covered, none twice. The
                    # row comparison above would accept five assignments that
                    # all name the same block, or four that leave one
                    # unconditioned.
                    covered = actual[f'{key}__covered']
                    conditioned = actual[f'{key}__conditioned']
                    self.assertEqual(
                        sorted(conditioned), sorted(covered),
                        f'{name} / {code} / {key}: the assignments must cover '
                        'every retained conditioned block exactly once')
                    self.assertEqual(
                        len(set(covered)), len(covered),
                        f'{name} / {code} / {key}: a block is served by two '
                        'assignments')

    def test_every_subset_entry_matches_a_catalog_system(self):
        _names, unmatched = names_under_test()
        self.assertEqual([], unmatched,
                         'SUBSET entries that match no catalog id — the matrix would '
                         'silently test fewer systems')

    def test_one_generated_test_per_system_under_test(self):
        names, _unmatched = names_under_test()
        generated = sorted(n for n in dir(type(self)) if n.startswith(PER_SYSTEM_PREFIX))
        self.assertEqual(sorted(_test_name(i, n) for i, n in enumerate(names)), generated)

    def test_catalog_and_scrubbed_passes_agree_in_the_golden(self):
        for row in self.golden:
            for label in SCENARIOS:
                self.assertEqual(
                    self.normalize(row[f'catalog_{label}']),
                    self.normalize(row[f'scrubbed_{label}']),
                    f"{row['id']} / {label}: the golden itself carries a naming-pass divergence — "
                    'foreign proposeds would get a different reference than gem-built ones')

    def test_golden_covers_the_whole_catalog(self):
        golden_names = {r['id'] for r in self.golden}
        missing = [r['id'] for r in catalog.rows() if r['id'] not in golden_names]
        self.assertEqual(
            [], missing,
            'catalog systems missing from the adjudicated golden (new system added? re-run D-58)')

    def test_mixed_air_reference_hp_rows_keep_the_psz_redirect_in_both_editions(self):
        scenario = SCENARIOS['general_2storey']
        for name in MIXED_AIR_REFERENCE_HP_ROWS:
            expected_row = next(row for row in self.golden if row['id'] == name)
            expected = self.normalize(expected_row['catalog_general_2storey'])
            self.assertTrue(expected)
            self.assertTrue(all(item['catalog'].startswith('psz-ashp-')
                                for item in expected))
            for item in expected:
                self.assertEqual('necb_psz_hp',
                                 catalog.row_for(item['catalog'])['sizing'])

            model = load_fixture()
            zones = sorted_zones(model)
            modeling.build_system(model, name, zones)
            facts = modeling.characterize(model, audit=None)
            zone_names = [zone.nameString() for zone in zones]
            building = {
                'storeys': scenario['storeys'],
                'zone_types': {zone_name: scenario['type'] for zone_name in zone_names},
                'winter_design_temp_c': -20,
            }
            for code in CODES:
                with self.subTest(system=name, code=code):
                    assignments = hvac.select_reference_systems(
                        facts=facts, building=building, code=code, audit=None)
                    actual = [{
                        'system': assignment.reference_system,
                        'action': str(assignment.action),
                        'energy_type': assignment.energy_type,
                        'catalog': assignment.catalog_name,
                        'blocks': len(assignment.zones),
                    } for assignment in assignments]
                    self.assertEqual(expected, actual)


def _add_per_system_tests():
    names, _unmatched = names_under_test()
    for index, name in enumerate(names):
        def test(self, name=name):
            self.check_system(name)
        test.__name__ = _test_name(index, name)
        test.__doc__ = f'D-58 matrix: {name}'
        setattr(TestReferenceSelectionMatrix, test.__name__, test)


_add_per_system_tests()
