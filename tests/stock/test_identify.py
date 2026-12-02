"""Catalogue system CANDIDATES for an unidentified zone group (#196/#198).

phylroy asked to try identifying the system, because HVAC drives 85.6% of site
energy on `Office_pre-1960` — heating alone 71.4% — and with every group
unresolved the reader rebuilds only the other 14%.

This never resolves a group. It ranks candidates and reports what matched and
what did not, so a wrong-looking candidate carries its own contradiction.
"""

from __future__ import annotations

import pathlib
import unittest

from btap.stock.identify import FAMILY_CANDIDATES, identify_candidates, suggest
from tests.support import needs_sdk


def _group(**facts):
    base = {'family_guess': None, 'heated': True, 'cooled': False,
            'heating_energy_types': [], 'cooling_energy_types': [],
            'terminal_type': 'none', 'zonal_units': [],
            # The two facts the scorer used to ignore. `loop_dx_cooling`
            # distinguishes a cooled LOOP from a group cooled only at the
            # zone; `system_outdoor_air_method` is what actually encodes OA
            # presence, where `ventilation_sized` does not.
            'loop_dx_cooling': False, 'system_outdoor_air_method': None}
    base.update(facts)
    return {'resolved': False, 'descriptive': base}


class TestItNeverResolves(unittest.TestCase):

    def test_an_already_resolved_group_gets_no_candidates(self):
        self.assertEqual([], identify_candidates(
            {'resolved': True, 'system': 'PSZ RTU Gas and DX Coils'}))

    def test_suggest_writes_candidates_but_never_a_system(self):
        section = {'zone_groups': [_group(
            family_guess='zonal_heating_only',
            heating_energy_types=['NaturalGas'],
            zonal_units=['unit_heater'])]}
        suggest(section)
        group = section['zone_groups'][0]
        self.assertFalse(group['resolved'],
                         'a candidate must not make a group resolved')
        self.assertNotIn('system', group)
        self.assertTrue(group['candidates'])
        self.assertIn('not identifications', group['candidate_note'])

    def test_an_unconditioned_group_gets_NO_candidate(self):
        section = {'zone_groups': [_group(family_guess='unconditioned',
                                          heated=False, cooled=False)]}
        suggest(section)
        group = section['zone_groups'][0]
        self.assertEqual([], group['candidates'])
        self.assertIn('unconditioned', group['candidate_note'])
        self.assertEqual((), FAMILY_CANDIDATES['unconditioned'])


@needs_sdk
class TestTheCoilMediumIsNotAFuel(unittest.TestCase):
    """The bug that inverted the VAV result.

    The `vav_reheat` family has NO gas coil — 12 rows are 'Hot Water', 8
    'Electric' — because a reheat coil is hydronic or electric and gas reaches
    it THROUGH A BOILER. A first version asked whether the coil string
    contained the fuel word, so for a gas-heated building the CORRECT
    hot-water rows were penalised exactly like the wrong electric ones and
    electric won on name order.
    """

    def test_a_gas_heated_vav_prefers_a_HOT_WATER_coil(self):
        candidates = identify_candidates(_group(
            family_guess='multizone_vav', cooled=True,
            heating_energy_types=['NaturalGas'],
            cooling_energy_types=['Electricity'],
            terminal_type='vav_reheat', zonal_units=['baseboard']), limit=5)
        self.assertTrue(candidates)
        top = candidates[0]
        # Assert the PROPERTY, not a name substring. The first version of this
        # test required 'Hot Water' in the name, which was a proxy for
        # "hydronic" — and once `boiler_fuel` was scored the winner became
        # 'pvav-hw-hwbb-hrv-gasboiler', which is hydronic AND
        # names its gas boiler but does not contain that string. The proxy
        # would have failed a better answer.
        self.assertNotIn(
            'Electric Heating Coil', top['system'],
            f"got {top['system']!r} — an electric coil cannot be fed by a "
            'gas boiler')
        self.assertTrue(
            any('boiler' in m or 'Hot Water' in m for m in top['matched']),
            f"nothing in {top['matched']} establishes a hydronic or "
            'boiler-fed heat source')

    def test_an_electric_coil_is_penalised_for_a_gas_building(self):
        # limit 30, not 20: the window only has to CONTAIN both kinds. The
        # heat-pump hot-water rows (2026-11-27) rank three below their boiler
        # twins, which still puts two of them above the electric-coil rows and
        # pushed those from 20th to 21st. The assertion below is unchanged.
        candidates = identify_candidates(_group(
            family_guess='multizone_vav', cooled=True,
            heating_energy_types=['NaturalGas'],
            cooling_energy_types=['Electricity'],
            terminal_type='vav_reheat', zonal_units=['baseboard']), limit=30)
        electric = [c for c in candidates
                    if 'Electric Heating Coil' in c['legacy_name']]
        hot_water = [c for c in candidates
                     if 'Hot Water Heating Coil' in c['legacy_name']]
        self.assertTrue(electric and hot_water, 'both kinds must be ranked')
        self.assertGreater(
            hot_water[0]['score'], electric[0]['score'],
            'the hydronic coil must outrank the electric one')
        self.assertTrue(any('no boiler can feed it' in a
                            for a in electric[0]['against']))

    def test_a_heat_pump_hot_water_building_finds_the_heat_pump_row(self):
        """2026-11-27: the heat-pump hot-water rows score on the group's heat
        pump, both ways — their boiler twins win a boiler building (the unit
        heater and baseboard tests above), and they win a heat-pump one."""
        candidates = identify_candidates(_group(
            family_guess='zonal_heating_only', cooled=False, heat_pump=True,
            heating_energy_types=['Electricity', 'NaturalGas'],
            zonal_units=['baseboard'], baseboard_media=['Hot Water']), limit=5)
        self.assertEqual('bb-hwbb-awhp-gasbu', candidates[0]['system'])
        self.assertTrue(any('heats its hot water with one' in m
                            for m in candidates[0]['matched']))

    def test_heat_pump_rows_win_only_heat_pump_hot_water_buildings(self):
        """Fable's review of #245: the first scoring let a heat-pump row win an
        electric-boiler building with no heat pump, and a DX heat-pump
        building with electric baseboards. Each case here names the row that
        must come first, or that no heat-pump row may."""
        hw = dict(family_guess='zonal_heating_only', zonal_units=['baseboard'],
                  baseboard_media=['Hot Water'])
        cases = [
            (dict(hw, heat_pump=False, heating_energy_types=['NaturalGas']), 'bb-hwbb-gasboiler'),
            (dict(hw, heat_pump=True, heating_energy_types=['Electricity', 'NaturalGas']),
             'bb-hwbb-awhp-gasbu'),
            (dict(hw, heat_pump=True, heating_energy_types=['Electricity']), 'bb-hwbb-awhp-elecbu'),
            (dict(hw, heat_pump=False, heating_energy_types=['Electricity']), None),
            (dict(family_guess='zonal_heating_only', zonal_units=['baseboard'],
                  baseboard_media=['Electric'], heat_pump=True,
                  heating_energy_types=['Electricity']), None),
            (dict(family_guess='zonal_heating_only', zonal_units=['unit_heater'], heat_pump=True,
                  heating_energy_types=['Electricity', 'NaturalGas']), 'uh-hw-awhp-gasbu'),
        ]
        # Fuel OIL is not a catalogue fuel, so no row is right for an
        # oil-backed heat pump; how it is scored is pinned by
        # TestFuelsNoCatalogueRowBurns below (#244).
        for facts, expected in cases:
            with self.subTest(facts=facts):
                top = identify_candidates(_group(cooled=False, **facts), limit=1)[0]['system']
                if expected is None:
                    self.assertNotIn('awhp', top)
                else:
                    self.assertEqual(expected, top)

    def test_the_second_set_of_heat_pump_rows_wins_its_own_buildings(self):
        """#244 (second set of named heat-pump hot-water rows, 2026-11-27).
        The facts are the ones `characterize` records for each row built on
        the five-zone fixture. Each new row comes first on its own building
        (before it existed, an electric unit heater and a chilled-water VAV
        row did), and its boiler twin still wins the boiler-only one."""
        hw = dict(zonal_units=['baseboard'], baseboard_media=['Hot Water'],
                  supply_heating_media=['hydronic'])
        cases = [
            (dict(hw, family_guess='central_doas_or_cv', cooled=True, loop_dx_cooling=True,
                  heat_pump=True, heating_energy_types=['Electricity', 'NaturalGas'],
                  cooling_energy_types=['Electricity'], system_outdoor_air_method='ZoneSum'),
             'psz-hw-hwbb-awhp-gasbu'),
            (dict(hw, family_guess='central_doas_or_cv', cooled=True, loop_dx_cooling=True,
                  heat_pump=False, heating_energy_types=['NaturalGas'],
                  cooling_energy_types=['Electricity'], system_outdoor_air_method='ZoneSum'),
             'psz-hw-hwbb-gasboiler'),
            (dict(hw, family_guess='multizone_vav', terminal_type='vav_reheat', cooled=True,
                  loop_dx_cooling=True, heat_pump=True, heating_energy_types=['Electricity'],
                  cooling_energy_types=['Electricity'], system_outdoor_air_method='ZoneSum'),
             'pvav-hw-hwbb-awhp-elecbu'),
            (dict(family_guess='zonal_heating_only', zonal_units=['unit_heater'], heat_pump=True,
                  heating_energy_types=['Electricity']), 'uh-hw-awhp-elecbu'),
        ]
        for facts, expected in cases:
            with self.subTest(expected=expected):
                top = identify_candidates(_group(**facts), limit=1)[0]['system']
                self.assertEqual(expected, top)

    def test_the_new_hydronic_facts_hold_for_the_cases_that_lacked_them(self):
        """Fable, review of #252, on hand-written facts:
        - a chilled-water VAV air loop is not handed a DX packaged row; and
        - a DX heat-pump air handler beside hot-water baseboards on a boiler
          is not a heat-pump hot-water plant (`hydronic_heat_pump` False)."""
        chw = dict(family_guess='multizone_vav', terminal_type='vav_reheat', cooled=True,
                   loop_dx_cooling=False, loop_hydronic_cooling_supply=True,
                   zonal_units=['baseboard'], baseboard_media=['Hot Water'],
                   supply_heating_media=['hydronic'], cooling_energy_types=['Electricity'],
                   system_outdoor_air_method='ZoneSum')
        for facts, expected in (
                (dict(chw, heat_pump=True, hydronic_heat_pump=True,
                      heating_energy_types=['Electricity']),
                 'vav-hw-hwbb-awhp-elecbu-scrollchiller'),
                (dict(chw, heat_pump=True, hydronic_heat_pump=True,
                      heating_energy_types=['Electricity', 'NaturalGas']),
                 'vav-hw-hwbb-awhp-gasbu-scrollchiller')):
            with self.subTest(expected=expected):
                self.assertEqual(expected, identify_candidates(_group(**facts), limit=1)[0]['system'])
        dx_heat_pump = dict(family_guess='central_doas_or_cv', cooled=True, loop_dx_cooling=True,
                            heat_pump=True, hydronic_heat_pump=False,
                            supply_heating_media=['refrigerant'], zonal_units=['baseboard'],
                            baseboard_media=['Hot Water'], heating_energy_types=['Electricity', 'NaturalGas'],
                            cooling_energy_types=['Electricity'], system_outdoor_air_method='ZoneSum')
        for candidate in identify_candidates(_group(**dx_heat_pump), limit=5):
            with self.subTest(candidate=candidate['system']):
                if 'awhp' in candidate['system']:
                    self.assertIn('the group has a heat pump but no hot-water heating; '
                                  'this row heats water with one', candidate['against'])
        self.assertNotIn('awhp', identify_candidates(_group(**dx_heat_pump), limit=1)[0]['system'])

    @needs_sdk
    def test_built_buildings_rank_their_own_row_or_its_twin_first(self):
        """The same, on facts `characterize` records from BUILT rows with every
        name scrubbed (the suggester harness's method), so the facts are the
        ones the identifier really receives."""
        from btap.modeling import build_system
        from btap.stock.hvac import hvac_section
        from tests.necb.hvac_helpers import load_fixture, sorted_zones
        for built, expected in (
                ('vav-hw-gasboiler-scrollchiller', 'vav-hw-gasboiler-scrollchiller'),
                ('vav-hw-hwbb-awhp-elecbu-scrollchiller', 'vav-hw-hwbb-awhp-elecbu-scrollchiller'),
                ('vav-hw-hwbb-awhp-gasbu-scrollchiller', 'vav-hw-hwbb-awhp-gasbu-scrollchiller'),
                # A DX heat-pump air handler with gas reheat beside hot-water
                # baseboards. Since #259 credits the DX heat pump of a
                # `heat_source: ashp` row, a heat-pump rooftop unit with the
                # same baseboards outranks the hot-water rooftop unit, which
                # substitutes the loop's heating medium. Its backup is judged
                # on the LOOP's coils, which burn nothing here (the gas is in
                # the reheat terminals and the boiler, and the facts do not
                # separate the two), so the electric-backup row ranks first:
                # the heat pump is right and the auxiliary fuel is not.
                ('cvrh-ashp-gasrh-hwbb-gasboiler', 'psz-ashp-elecsupp-hwbb-gasboiler'),
                ('psz-hw-hwbb-awhp-gasbu', 'psz-hw-hwbb-awhp-gasbu')):
            with self.subTest(built=built):
                model = load_fixture()
                build_system(model, built, sorted_zones(model))
                for i, loop in enumerate(model.getAirLoopHVACs()):
                    loop.setName(f'Air System {i + 1}')
                for i, loop in enumerate(model.getPlantLoops()):
                    loop.setName(f'Plant {i + 1}')
                group = hvac_section(model, audit=None)['zone_groups'][0]
                self.assertEqual(expected, identify_candidates(group, limit=1)[0]['system'])

    @needs_sdk
    def test_a_fan_coil_building_is_offered_a_fan_coil_row(self):
        """Fan-coil groups are guessed `central_doas_or_cv`, which did not
        admit the `fan_coils` family, so every fan-coil building — 18 rows
        and two DOAS + fan-coil composites — came back as a per-zone rooftop
        unit (Fable, review of #252). Facts are characterized from BUILT rows
        with every name scrubbed. Two-pipe vs four-pipe and the chiller type
        are not in the facts, so a fan-coil building gets A fan-coil row; the
        heat-pump ones, whose plant is in the facts, get their own."""
        from btap.modeling import build_system
        from btap.stock.hvac import hvac_section
        from tests.necb.hvac_helpers import load_fixture, sorted_zones
        for built, expected in (
                ('mau-fc4-gas-gasboiler-scrollchiller', None),
                ('mau-fc2-gas-chw-gasboiler-scrollchiller', None),
                ('mau-fc4-gas-awhp-gasbu-scrollchiller', 'mau-fc4-gas-awhp-gasbu-scrollchiller'),
                ('mau-fc4-elec-awhp-elecbu-scrollchiller', 'mau-fc4-elec-awhp-elecbu-scrollchiller')):
            with self.subTest(built=built):
                model = load_fixture()
                build_system(model, built, sorted_zones(model))
                for i, loop in enumerate(model.getAirLoopHVACs()):
                    loop.setName(f'Air System {i + 1}')
                for i, loop in enumerate(model.getPlantLoops()):
                    loop.setName(f'Plant {i + 1}')
                ranked = identify_candidates(hvac_section(model, audit=None)['zone_groups'][0],
                                             limit=40)
                top = ranked[0]
                self.assertEqual('fan_coils', top['family'], top['system'])
                if expected:
                    self.assertEqual(expected, top['system'])
                # ...and by a margin, not a half-point tie-break: the zonal
                # fan coil implies the family (+3), as unit heaters and PTACs
                # already do. Without it the fan-coil rows led 6.0 to 5.5.
                best_other = max(c['score'] for c in ranked if c['family'] != 'fan_coils')
                self.assertGreaterEqual(top['score'] - best_other, 1.5)

    @needs_sdk
    def test_a_building_WITHOUT_fan_coils_is_not_offered_one(self):
        """The negative control (Fable, review of #254): admitting
        `fan_coils` to `central_doas_or_cv` let a fan-coil row outrank a
        furnace building's own candidates — four `mau-fc4-gas-chw-*` rows at
        6.0, crediting a boiler and a chiller it did not have. A gas furnace
        with outdoor air, characterized from a built model."""
        import openstudio

        from btap.modeling import build_system
        from btap.stock.hvac import hvac_section
        from tests.necb.hvac_helpers import load_fixture, sorted_zones
        model = load_fixture()
        build_system(model, 'furnace-gas-dx-nooa-shared', sorted_zones(model))
        for loop in model.getAirLoopHVACs():
            controller = openstudio.model.ControllerOutdoorAir(model)
            openstudio.model.AirLoopHVACOutdoorAirSystem(model, controller).addToNode(
                loop.supplyInletNode())
        for i, loop in enumerate(model.getAirLoopHVACs()):
            loop.setName(f'Air System {i + 1}')
        group = hvac_section(model, audit=None)['zone_groups'][0]
        facts = group.get('descriptive') or group
        self.assertEqual('central_doas_or_cv', facts['family_guess'])
        self.assertNotIn('fan_coil', facts.get('zonal_units') or [])
        top = identify_candidates(group, limit=3)
        self.assertEqual([], [c['system'] for c in top if c['family'] == 'fan_coils'])

    def test_an_electric_heated_group_prefers_an_ELECTRIC_coil(self):
        """The inverse, so the fix is not just a thumb on one scale."""
        candidates = identify_candidates(_group(
            family_guess='multizone_vav', cooled=True,
            heating_energy_types=['Electricity'],
            cooling_energy_types=['Electricity'],
            terminal_type='vav_reheat', zonal_units=['baseboard']), limit=20)
        electric = [c for c in candidates
                    if 'Electric Heating Coil' in c['legacy_name']]
        hot_water = [c for c in candidates
                     if 'Hot Water Heating Coil' in c['legacy_name']]
        self.assertGreater(electric[0]['score'], hot_water[0]['score'])


@needs_sdk
class TestWhatItFindsOnTheRealSIGNATURES(unittest.TestCase):
    """The signatures measured on `Office_pre-1960`, and what should win."""

    def test_unit_heaters_find_the_CAMPUS_row(self):
        """Six catalogue rows carry `origin: campus`, curated from the project
        these archetypes come from."""
        candidates = identify_candidates(_group(
            family_guess='zonal_heating_only',
            heating_energy_types=['NaturalGas'],
            zonal_units=['unit_heater']))
        self.assertEqual('uh-hw-gasboiler', candidates[0]['system'])
        self.assertEqual('campus', candidates[0]['origin'])

    def test_a_ptac_group_finds_the_stand_alone_hot_water_PTAC_row(self):
        """The Office archetypes' PTAC zones have no air loop, so the
        stand-alone hot-water PTAC row (#259) is the faithful answer; the
        campus make-up-air row was the closest before it existed."""
        candidates = identify_candidates(_group(
            family_guess='zonal_heat_cool', cooled=True,
            heating_energy_types=['NaturalGas'],
            cooling_energy_types=['Electricity'], zonal_units=['ptac']))
        self.assertEqual('ptac-hwptac-gasboiler', candidates[0]['system'])

    def test_a_central_cv_group_finds_a_SHARED_hydronic_psz(self):
        """Assert the PROPERTIES, not the name. My earlier version required
        'Hot Water Baseboard' as a substring, which the correct answer — the
        row added 2026-11-04 — does not contain.

        Two independent agent reads established what this group needs: ONE
        shared CV loop (not per-zone), a HOT WATER central coil on a gas
        boiler (not a direct-gas coil), and hot-water baseboards.
        """
        from btap.modeling.hvac import catalog

        candidates = identify_candidates(_group(
            family_guess='central_doas_or_cv', cooled=True,
            heating_energy_types=['NaturalGas'],
            cooling_energy_types=['Electricity'], terminal_type='cv',
            zonal_units=['baseboard'], loop_dx_cooling=True,
            system_outdoor_air_method='ZoneSum'))
        row = catalog.resolve(candidates[0]['system'])
        self.assertEqual('psz', row['family'])
        self.assertFalse(row.get('per_zone'),
                         'the model has 6-7 zones on ONE loop')
        self.assertEqual('Hot Water', row.get('heating_coil_type'),
                         "the model's central coil is Coil:Heating:Water")
        self.assertEqual('Hot Water', row.get('baseboard_type'))
        self.assertEqual('NaturalGas', row.get('boiler_fuel'))

    def test_provenance_is_a_TIEBREAK_and_cannot_outweigh_a_fact(self):
        """A provenance tag is not evidence about the equipment."""
        candidates = identify_candidates(_group(
            family_guess='zonal_heating_only',
            heating_energy_types=['Electricity'],
            zonal_units=['unit_heater']), limit=5)
        top = candidates[0]
        self.assertEqual(
            'uh-elec', top['system'],
            'the electric row must win on the FACT, not lose to the '
            'campus-origin hot-water row on provenance')
        campus = [c for c in candidates if c['origin'] == 'campus'][0]
        self.assertLess(campus['score'], top['score'])


@needs_sdk
class TestEveryCandidateCarriesItsEvidence(unittest.TestCase):

    def test_matched_and_against_are_both_populated(self):
        candidates = identify_candidates(_group(
            family_guess='multizone_vav', cooled=True,
            heating_energy_types=['NaturalGas'],
            cooling_energy_types=['Electricity'],
            terminal_type='vav_reheat', zonal_units=['baseboard']), limit=20)
        self.assertTrue(all('matched' in c and 'against' in c
                            for c in candidates))
        self.assertTrue(any(c['against'] for c in candidates),
                        'a wrong-looking candidate must state its own '
                        'contradiction, or the ranking is unfalsifiable')

    def test_candidates_are_ranked_best_first(self):
        candidates = identify_candidates(_group(
            family_guess='psz' and 'central_doas_or_cv', cooled=True,
            heating_energy_types=['NaturalGas'],
            cooling_energy_types=['Electricity'], terminal_type='cv',
            zonal_units=['baseboard']), limit=10)
        scores = [c['score'] for c in candidates]
        self.assertEqual(sorted(scores, reverse=True), scores)


@needs_sdk
class TestItIsOffByDefault(unittest.TestCase):

    def test_write_recipe_adds_no_candidates_unless_asked(self):
        """A guess must not look like a finding to someone who did not read
        the flag."""
        import openstudio

        from btap.stock import write_recipe

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        zone = openstudio.model.ThermalZone(model)
        air_loop.addBranchForZone(zone)

        plain = write_recipe(model, building_type='Probe')
        for group in plain['hvac']['zone_groups']:
            self.assertNotIn('candidates', group)

        asked = write_recipe(model, building_type='Probe',
                             suggest_systems=True)
        for group in asked['hvac']['zone_groups']:
            self.assertIn('candidates', group)
            self.assertFalse(group['resolved'])


@needs_sdk
class TestTheDistrictTieBreak(unittest.TestCase):
    """The tie that cost 75,600 kWh in a generated model.

    `Baseboard gas boiler` and `Baseboard district hot water` both scored 3.50
    on the baseboard medium alone, so the alphabetical sort picked DISTRICT
    for a NaturalGas building. Generating from that candidate produced a model
    carrying 75,600 kWh of district heating against the original's ZERO —
    a purchased-heat stream the building does not have.

    Nine catalogue rows declare `boiler_fuel` and one declares
    `hw_source: district`. Both were being ignored.
    """

    @staticmethod
    def _gas_baseboard_group():
        return {'resolved': False, 'descriptive': {
            'family_guess': 'zonal_heating_only',
            'heating_energy_types': ['NaturalGas'],
            'cooling_energy_types': [], 'zonal_units': ['baseboard'],
            'terminal_type': 'none'}}

    def test_a_gas_building_picks_the_GAS_BOILER_not_district(self):
        candidates = identify_candidates(self._gas_baseboard_group(),
                                         limit=10)
        self.assertEqual('bb-hwbb-gasboiler', candidates[0]['system'])
        district = next(c for c in candidates
                        if c['system'] == 'bb-hwbb-district')
        self.assertLess(
            district['score'], candidates[0]['score'],
            'district must LOSE, and not by a tie-break — by the facts')

    def test_the_district_candidate_states_WHY_it_is_wrong(self):
        candidates = identify_candidates(self._gas_baseboard_group(),
                                         limit=10)
        district = next(c for c in candidates
                        if c['system'] == 'bb-hwbb-district')
        self.assertTrue(
            any('purchased-heat stream' in a for a in district['against']),
            'the contradiction has to be legible, not just scored')

    def test_a_DISTRICT_heated_building_does_pick_district(self):
        """The inverse, so the penalty is not a blanket one."""
        group = self._gas_baseboard_group()
        group['descriptive']['heating_energy_types'] = ['DistrictHeating']
        candidates = identify_candidates(group, limit=10)
        self.assertEqual('bb-hwbb-district',
                         candidates[0]['system'])

    def test_the_boiler_fuel_field_is_what_decides_it(self):
        """An electric-heated building must not get the gas boiler."""
        group = self._gas_baseboard_group()
        group['descriptive']['heating_energy_types'] = ['Electricity']
        candidates = identify_candidates(group, limit=10)
        self.assertEqual('bb-elecbb', candidates[0]['system'])
        gas = next(c for c in candidates
                   if c['system'] == 'bb-hwbb-gasboiler')
        self.assertTrue(any("boiler fuel 'NaturalGas' against" in a
                            for a in gas['against']))


class TestTheCondensingTwinNeverOutranksItsConventionalOne(unittest.TestCase):
    """D-120 (#291): the facts carry no boiler efficiency, so the condensing
    rows' explicit `boiler_fuel` must not lift them over their twins."""

    GROUPS = {
        'bb-hwbb': {'family_guess': 'zonal_heating_only',
                    'heating_energy_types': ['NaturalGas'],
                    'cooling_energy_types': [], 'zonal_units': ['baseboard'],
                    'terminal_type': 'none'},
        'mau-fc4-gas': {'family_guess': 'central_doas_or_cv',
                        'heating_energy_types': ['NaturalGas'],
                        'cooling_energy_types': ['Electricity'],
                        'zonal_units': ['fan_coil'], 'terminal_type': 'none'},
    }
    TWINS = (('bb-hwbb', 'bb-hwbb-gasboiler', 'bb-hwbb-condgasboiler'),
             ('mau-fc4-gas', 'mau-fc4-gas-gasboiler-scrollchiller',
              'mau-fc4-gas-condgasboiler-scrollchiller'))

    def test_the_conventional_twin_scores_higher(self):
        for group, conventional, condensing in self.TWINS:
            with self.subTest(condensing=condensing):
                candidates = identify_candidates(
                    {'resolved': False, 'descriptive': dict(self.GROUPS[group])},
                    limit=200)
                score = {c['system']: c for c in candidates}
                self.assertLess(score[condensing]['score'],
                                score[conventional]['score'])
                self.assertTrue(any('condensing' in a
                                    for a in score[condensing]['against']))


@needs_sdk
class TestTheTwoFieldVocabularies(unittest.TestCase):
    """Why the Gagetown systems were unreachable although the library has them.

    `3d343f60` added SIX rows with `origin: campus` — "Six catalogue variants
    for reconstructing the Campus models" (#152). They were unreachable for two
    reasons, and only the second was mine:

    1. the archetypes' air loops are named generically — 'Packaged Rooftop Air
       Conditioner', 'AHU 2 - First Floor' — so `_recognize_gem_name`, which
       resolves the loop NAME against the catalogue, finds nothing. A naming
       gap, not a capability gap;
    2. the campus rows use a DIFFERENT field vocabulary — `heating`,
       `cooling`, `heating_type`, `cooling_type`, `ventilation`, `reheat`,
       `per_zone`, `mau_heating_coil_type`, `ptac_heating_type` — where the
       NECB-shaped rows use `baseboard_type` and `heating_coil_type`. The
       scorer read only the NECB names, so a campus row scored nothing
       informative AND was penalised 1.5 for a `baseboard_type` it never
       carries, because in that reconstruction baseboards are separate zone
       equipment with their own row.
    """

    @staticmethod
    def _ptac_group():
        return {'resolved': False, 'descriptive': {
            'family_guess': 'zonal_heat_cool', 'heated': True, 'cooled': True,
            'heating_energy_types': ['NaturalGas'],
            'cooling_energy_types': ['Electricity'],
            'terminal_type': 'none', 'zonal_units': ['ptac'],
            'ventilation_sized': False}}

    def test_the_campus_PTAC_row_is_reachable_but_not_first_without_a_loop(self):
        """This group has PTACs and NO air loop, which is what the PTAC groups
        of the three Office archetypes are (measured, #259: outdoor-air method
        None, terminal 'none'). The campus row builds a make-up air unit
        besides, so building it would add a loop the building has not got.
        Until #259 it was the only hot-water PTAC row and won; the stand-alone
        hot-water PTAC row now does, and the campus row stays ranked with the
        objection stated."""
        candidates = identify_candidates(self._ptac_group(), limit=5)
        self.assertEqual('ptac-hwptac-gasboiler', candidates[0]['system'])
        campus = next(c for c in candidates
                      if c['system'] == 'mau-ptac-hw-hwptac-gasboiler')
        self.assertEqual('campus', campus['origin'])
        self.assertIn('the group has no air loop; this row adds a make-up air unit',
                      campus['against'])

    def test_a_row_with_NO_baseboard_field_is_not_penalised_for_it(self):
        """The penalty that made the campus rows unreachable. Their baseboards
        are a separate catalogue row, so silence is not disagreement."""
        group = {'resolved': False, 'descriptive': {
            'family_guess': 'central_doas_or_cv', 'heated': True,
            'cooled': True, 'heating_energy_types': ['NaturalGas'],
            'cooling_energy_types': ['Electricity'], 'terminal_type': 'cv',
            'zonal_units': ['baseboard'], 'ventilation_sized': False}}
        candidates = identify_candidates(group, limit=30)
        campus = [c for c in candidates if c['origin'] == 'campus']
        self.assertTrue(campus, 'a campus furnace row must be RANKED at all')
        for c in campus:
            self.assertFalse(
                any('baseboard present but row has none' in a
                    for a in c['against']),
                f"{c['system']!r} penalised for a field its vocabulary does "
                'not use')

    def test_the_campus_heating_type_is_read_as_a_coil_medium(self):
        """`heating_type: 'Hot Water'` means what `heating_coil_type:
        'Hot Water'` means, and reading only the second made it invisible."""
        candidates = identify_candidates(self._ptac_group(), limit=5)
        top = candidates[0]
        self.assertTrue(
            any('Hot Water' in m or 'boiler' in m for m in top['matched']),
            f"nothing in {top['matched']} reads the row's hydronic heating")

    def test_a_non_cooling_row_loses_a_LOOP_cooled_group_and_wins_a_zonal_one(self):
        """`cooling: False` counts against only when the LOOP cools.

        My first version of this test asserted it always counts against, on a
        fact set that was incoherent: cooled=True with neither loop nor zonal
        cooling. `cooled` is a UNION, and the distinction is the whole point —
        'hv-hw-gasboiler-shared' is WRONG for a loop with a
        DX coil and RIGHT for the four-zone loop whose cooling is two PTACs.
        """
        name = 'hv-hw-gasboiler-shared'

        loop_cooled = {'resolved': False, 'descriptive': {
            'family_guess': 'central_doas_or_cv', 'heated': True,
            'cooled': True, 'heating_energy_types': ['NaturalGas'],
            'cooling_energy_types': ['Electricity'], 'terminal_type': 'cv',
            'zonal_units': [], 'loop_dx_cooling': True,
            'system_outdoor_air_method': 'ZoneSum',
            'ventilation_sized': False}}
        hit = next(c for c in identify_candidates(loop_cooled, limit=30)
                   if c['system'] == name)
        self.assertTrue(any('DX cooling' in a for a in hit['against']),
                        f"expected a cooling objection, got {hit['against']}")

        zonal_cooled = dict(loop_cooled)
        zonal_cooled['descriptive'] = dict(loop_cooled['descriptive'])
        zonal_cooled['descriptive']['loop_dx_cooling'] = False
        zonal_cooled['descriptive']['zonal_units'] = ['ptac', 'baseboard']
        hit = next(c for c in identify_candidates(zonal_cooled, limit=30)
                   if c['system'] == name)
        self.assertTrue(
            any('its cooling is zonal' in m for m in hit['matched']),
            'a row that does not cool the air handler is CORRECT when the '
            f"group's cooling is zonal; got {hit['matched']}")

    def test_the_reheat_field_matches_a_vav_reheat_terminal(self):
        group = {'resolved': False, 'descriptive': {
            'family_guess': 'multizone_vav', 'heated': True, 'cooled': False,
            'heating_energy_types': ['NaturalGas'],
            'cooling_energy_types': [], 'terminal_type': 'vav_reheat',
            'zonal_units': [], 'ventilation_sized': True}}
        candidates = identify_candidates(group, limit=30)
        reheat = [c for c in candidates
                  if c['system'] == 'cvrh-hw-gasboiler']
        self.assertTrue(reheat, 'the campus reheat row must be ranked')
        self.assertTrue(any('reheat terminals' in m
                            for m in reheat[0]['matched']))


if __name__ == '__main__':
    unittest.main()


class TestTheBuilderDefaultsAreNotGuessed(unittest.TestCase):
    """`_BUILDER_COIL_DEFAULTS` mirrors knowledge that LIVES in the builders.

    Duplicated knowledge drifts silently, so this re-reads each builder's own
    source and fails if a default moves — the table is not allowed to be a
    guess that happens to be right today.
    """

    def test_the_builder_coil_defaults_match_this_table(self):
        import re

        from btap.stock.identify import _BUILDER_COIL_DEFAULTS

        root = (pathlib.Path(__file__).resolve().parents[2]
                / 'src' / 'btap' / 'modeling' / 'hvac' / 'systems')
        pattern = re.compile(
            r"config\.get\('(?:heating_type|heating_coil_type"
            r"|mau_heating_coil_type)',\s*'([^']*)'\)")

        for family, expected in sorted(_BUILDER_COIL_DEFAULTS.items()):
            source = (root / f'{family}.py')
            self.assertTrue(source.exists(), f'no builder named {family}.py')
            found = pattern.findall(source.read_text(encoding='utf-8'))
            self.assertTrue(
                found,
                f'{family}.py no longer supplies a coil default, so '
                f'_BUILDER_COIL_DEFAULTS should not claim {expected!r}')
            self.assertEqual(
                {expected}, set(found),
                f"{family}.py's coil default is {set(found)}, but "
                f'_BUILDER_COIL_DEFAULTS says {expected!r}')

    def test_psz_and_vav_take_no_default_so_silence_is_silence(self):
        from btap.stock.identify import _BUILDER_COIL_DEFAULTS

        for family in ('psz', 'vav_reheat'):
            self.assertNotIn(
                family, _BUILDER_COIL_DEFAULTS,
                f'{family} passes no default to config.get, so a row that '
                'omits the coil field makes no claim about medium')


class TestTheFuelCannotStandInForTheMedium(unittest.TestCase):
    """The primary error, named independently by two agent reads.

    `heating_energy_types` is the fuel resolved THROUGH the plant, so a
    `Coil:Heating:Water` on a gas boiler and a `Coil:Heating:Gas` burner both
    report ['NaturalGas']. Scoring the fuel alone let a direct-gas row match a
    hydronic building. Measured on the Gagetown Office archetype: all four
    central loops report fuel=['NaturalGas'] AND media=['hydronic'].
    """

    GAS_FUELLED_HYDRONIC = {
        'family_guess': 'central_doas_or_cv', 'heated': True, 'cooled': True,
        'heating_energy_types': ['NaturalGas'],
        'cooling_energy_types': ['Electricity'], 'terminal_type': 'cv',
        'zonal_units': ['baseboard'], 'loop_dx_cooling': True,
        'system_outdoor_air_method': 'ZoneSum', 'ventilation_sized': False,
        'supply_heating_media': ['hydronic'],
    }
    COMBUSTION = 'psz-gas-hwbb-gasboiler'
    HYDRONIC = 'psz-hw-hwbb-gasboiler'

    def _find(self, group, name):
        return next(c for c in identify_candidates(
            {'resolved': False, 'descriptive': group}, limit=120)
            if c['system'] == name)

    def test_a_direct_gas_row_is_marked_down_for_a_hydronic_loop(self):
        hit = self._find(self.GAS_FUELLED_HYDRONIC, self.COMBUSTION)
        self.assertTrue(
            any('substitutes the heating MEDIUM' in a for a in hit['against']),
            'a direct-gas coil on a hydronic loop substitutes the medium, '
            f"which the fuel alone cannot see; got {hit['against']}")

    def test_the_hydronic_row_is_credited_for_the_same_group(self):
        hit = self._find(self.GAS_FUELLED_HYDRONIC, self.HYDRONIC)
        self.assertTrue(
            any('hydronic coil and so does this row' in m
                for m in hit['matched']), hit['matched'])

    def test_the_RANKING_FLIPS_when_only_the_medium_changes(self):
        """A flip, because "the hydronic row ranks higher" passes either way.

        My first version of this asserted exactly that, and it survived a
        mutation that blinded the scorer to the medium — the hydronic row wins
        on baseboards whatever the medium, so the assertion was measuring
        something it did not name. Two runs differing ONLY in medium must
        REVERSE the pair; a scorer that cannot see the medium returns the same
        order twice and fails here.
        """
        def order_of(media):
            group = dict(self.GAS_FUELLED_HYDRONIC, supply_heating_media=media)
            ranked = [c['system'] for c in identify_candidates(
                {'resolved': False, 'descriptive': group}, limit=120)]
            return ranked.index(self.HYDRONIC) < ranked.index(self.COMBUSTION)

        self.assertTrue(
            order_of(['hydronic']),
            'on a hydronic loop the hydronic row must rank higher')
        self.assertFalse(
            order_of(['combustion']),
            'on a combustion loop the direct-gas row must rank higher — if '
            'the order is unchanged, the medium is not being read')

    def test_CONTROL_the_MEDIUM_drives_this_and_not_the_fuel(self):
        """The control. Same fuel, same everything — only the MEDIUM flips.

        If this passed while the test above also passed on a scorer that
        ignored the medium, the assertions would be measuring the row's name
        or the group's fuel instead of the thing under test.
        """
        combustion_loop = dict(self.GAS_FUELLED_HYDRONIC,
                               supply_heating_media=['combustion'])
        self.assertEqual(
            self.GAS_FUELLED_HYDRONIC['heating_energy_types'],
            combustion_loop['heating_energy_types'],
            'the control must differ ONLY in medium')

        hit = self._find(combustion_loop, self.COMBUSTION)
        self.assertTrue(
            any('combustion coil and so does this row' in m
                for m in hit['matched']),
            f"the direct-gas row is now CORRECT; got {hit['matched']}")
        self.assertFalse(
            any('substitutes the heating MEDIUM' in a for a in hit['against']),
            'the same row must not be marked down once the loop is combustion')


class TestCompositesAreReachable(unittest.TestCase):
    """A `composite` row is a LOOP PLUS ZONE EQUIPMENT on the same zones.

    That is what 5 of the 47 groups in `Office_pre-1960` are, and
    `build_system` has always built them correctly — the teardown runs once at
    the top and each part layers on. They were reachable from NO group shape:
    measured 0 composite candidates out of 27/25/32/25 for the four layerable
    shapes.
    """

    LAYERED = {
        'family_guess': 'central_doas_or_cv', 'heated': True, 'cooled': True,
        'heating_energy_types': ['NaturalGas'],
        'cooling_energy_types': ['Electricity'], 'terminal_type': 'cv',
        'zonal_units': ['baseboard'], 'loop_dx_cooling': True,
        'system_outdoor_air_method': 'ZoneSum', 'ventilation_sized': False,
        'supply_heating_media': ['hydronic'],
    }

    def _candidates(self, **over):
        group = dict(self.LAYERED, **over)
        return identify_candidates(
            {'resolved': False, 'descriptive': group}, limit=200)

    def test_a_layered_group_can_reach_a_composite(self):
        comps = [c for c in self._candidates() if c['family'] == 'composite']
        self.assertTrue(
            comps,
            'a group with a loop AND zone equipment must be able to reach a '
            'composite row — the mechanism that builds exactly that shape')

    def test_every_layerable_shape_can_reach_one(self):
        for shape in ('central_doas_or_cv', 'packaged_single_zone',
                      'multizone_vav', 'zonal_heat_cool'):
            with self.subTest(shape=shape):
                comps = [c for c in self._candidates(family_guess=shape)
                         if c['family'] == 'composite']
                self.assertTrue(comps, f'{shape} cannot reach a composite')

    def test_CONTROL_a_group_with_no_zone_equipment_does_not_rank_one(self):
        """Reachable is not the same as preferred.

        With nothing at the zone there is nothing for a composite's second
        part to serve, so none should reach the top. If this fails, the
        reachability change is suggesting composites indiscriminately.
        """
        top = self._candidates(zonal_units=[])[:5]
        self.assertNotIn('composite', [c['family'] for c in top],
                         'a composite should not outrank simple rows for a '
                         'group with no zone equipment')

    def test_the_layering_credit_names_the_unit_it_would_build(self):
        hit = next(c for c in self._candidates()
                   if c['family'] == 'composite'
                   and 'baseboard' in c['legacy_name'].lower())
        self.assertTrue(
            any('AND this row builds it as a part' in m
                for m in hit['matched']), hit['matched'])


class TestTheZonalVocabularyIsComplete(unittest.TestCase):
    """`_ZONAL_UNIT_FAMILY` mirrors classify's zone-equipment table.

    An incomplete mirror does not fail — it silently under-credits. Using the
    3-entry `_ZONAL_FAMILY` for this starved every DOAS+fan-coil, DOAS+VRF and
    DOAS+WSHP composite (10 of the 12 shipped) because their zone equipment
    mapped to nothing.
    """

    def test_every_kind_classify_can_emit_is_mapped(self):
        import re

        from btap.stock.identify import _ZONAL_UNIT_FAMILY

        source = (pathlib.Path(__file__).resolve().parents[2] / 'src' / 'btap'
                  / 'modeling' / 'hvac' / 'classify.py').read_text(
                      encoding='utf-8')
        kinds = set(re.findall(r"'kind': '([a-z_]+)'", source))
        self.assertTrue(kinds, 'found no zone-equipment kinds to check')
        self.assertEqual(
            set(), kinds - set(_ZONAL_UNIT_FAMILY),
            'classify can emit these zonal_units kinds and '
            '_ZONAL_UNIT_FAMILY does not map them, so a composite carrying '
            'one earns no credit')
        self.assertEqual(
            set(), set(_ZONAL_UNIT_FAMILY) - kinds,
            'these mapped kinds are not emitted by classify any more')

    def test_every_named_family_exists_in_the_catalogue(self):
        import json

        from btap.stock.identify import _ZONAL_UNIT_FAMILY

        rows = json.loads(
            (pathlib.Path(__file__).resolve().parents[2] / 'src' / 'btap' / 'modeling'
             / 'hvac' / 'data' / 'systems.json').read_text(encoding='utf-8')
        )['systems']
        families = {r['family'] for r in rows}
        for kind, family in sorted(_ZONAL_UNIT_FAMILY.items()):
            if family is None:
                continue
            with self.subTest(kind=kind):
                self.assertIn(family, families,
                              f'{kind} maps to {family!r}, which no '
                              'catalogue row has')


def _scrubbed_group(system):
    """The first zone group `hvac_section` records for `system` built on the
    five-zone fixture with every loop name scrubbed."""
    from btap.modeling import build_system
    from btap.stock.hvac import hvac_section
    from tests.necb.hvac_helpers import load_fixture, sorted_zones
    model = load_fixture()
    build_system(model, system, sorted_zones(model))
    for i, loop in enumerate(model.getAirLoopHVACs()):
        loop.setName(f'Air System {i + 1}')
    for i, loop in enumerate(model.getPlantLoops()):
        loop.setName(f'Plant {i + 1}')
    return hvac_section(model, audit=None)['zone_groups'][0]


@needs_sdk
class TestTheIssue259RowsAreFoundOnTheirOwnBuildings(unittest.TestCase):
    """#259 added nine rows for systems the catalogue could not express.
    Measured over 124 built rows x 124 rows, names scrubbed: before the
    scoring below, five of the nine lost their own building. The 100%-OA
    units and the ventilation-only DOAS TIED their twins and lost the
    legacy-name tiebreak, stand-alone PTACs went to the make-up-air PTAC row,
    and the per-zone heat pump went to an electric-resistance rooftop unit."""

    def test_each_new_row_ranks_first_on_its_own_building(self):
        for system in ('ptac-hwptac-gasboiler', 'psz-ashp-elecsupp-perzone',
                       'pvav-elec-pfp', 'vav-elec-pfp-scrollchiller', 'hv-elec',
                       'doas-untempered', 'psz-gas-100oa-perzone',
                       'hv-hw-100oa-gasboiler-shared', 'ddvav-gas-dx'):
            with self.subTest(system=system):
                top = identify_candidates(_scrubbed_group(system), limit=1)[0]['system']
                self.assertEqual(system, top)

    def test_the_twins_outscore_the_new_rows_on_their_own_buildings(self):
        """The negative controls: each new row's property is scored against
        the fact, so a mixed-air, VAV-box, tempered or make-up-air building
        does not rank the new row above its own."""
        for system, not_this in (
                ('psz-gas-perzone', 'psz-gas-100oa-perzone'),
                ('hv-hw-gasboiler-shared', 'hv-hw-100oa-gasboiler-shared'),
                ('doas-elec', 'doas-untempered'),
                ('vav-elec-elecbb-scrollchiller', 'vav-elec-pfp-scrollchiller')):
            with self.subTest(system=system):
                ranked = identify_candidates(_scrubbed_group(system), limit=200)
                score = {c['system']: c['score'] for c in ranked}
                self.assertGreater(score[system], score[not_this])

    def test_a_ptac_group_with_an_air_loop_is_not_credited_as_stand_alone(self):
        """The stand-alone PTAC credit needs the group to have NO air loop."""
        facts = dict(family_guess='zonal_heat_cool', cooled=True,
                     heating_energy_types=['NaturalGas'],
                     cooling_energy_types=['Electricity'], zonal_units=['ptac'])
        alone = {c['system']: c for c in identify_candidates(_group(**facts), limit=200)}
        looped = {c['system']: c for c in identify_candidates(
            _group(**facts, system_outdoor_air_method='ZoneSum', terminal_type='cv'),
            limit=200)}
        self.assertEqual(3.0, alone['ptac-hwptac-gasboiler']['score']
                         - looped['ptac-hwptac-gasboiler']['score'])

    def test_an_evaporative_cooler_is_not_handed_a_row_that_does_not_cool(self):
        """`evap-elecbb`'s loop cools evaporatively, which the coil scan does
        not call loop cooling, so the group looked zonally cooled and every
        `cooling: False` row took +2. The electric H&V row then outranked the
        rooftop unit the building had before #259."""
        top = identify_candidates(_scrubbed_group('evap-elecbb'), limit=1)[0]['system']
        self.assertEqual('psz-elec-elecbb', top)
