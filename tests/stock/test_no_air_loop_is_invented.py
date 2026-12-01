"""A building with no air loop must not be given one (#220).

In a recipe round trip of `Office_pre-1960`, four zones served only by PTACs
gained a central make-up air unit: the identifier chose
`PSZ MAU Hot Water with water-heated PTAC` for them. Two causes, the same pair
as heat recovery's (#214):

* the PTAC credited the `mau_ptac` family, which is a PTAC PLUS a loop;
* the scorer could not see that the group had no air loop. The recipe lists
  `air_loops: []` beside `descriptive`, and the identifier reads
  `descriptive` alone.

#260 fixed the PTAC case alone. Measured over the catalogue before this
change, a WSHP-only and a VRF-only building were still handed a DOAS
composite. These tests build catalogue rows on the shared fixture, not the
gitignored `models/` archetype.
"""
import unittest

from btap.modeling import build_system
from btap.stock import build_from_recipe, write_recipe
from btap.stock.hvac import hvac_section
from btap.stock.identify import identify_candidates
from tests.necb.hvac_helpers import load_fixture, sorted_zones
from tests.support import needs_sdk


def _built(system):
    """The fixture with `system` built on every zone, names scrubbed so the
    name-recognition path cannot answer and the scorer reads facts."""
    model = load_fixture()
    build_system(model, system, sorted_zones(model))
    for i, loop in enumerate(model.getAirLoopHVACs()):
        loop.setName(f'Air System {i + 1}')
    for i, loop in enumerate(model.getPlantLoops()):
        loop.setName(f'Plant {i + 1}')
    return model


def _unresolved(model):
    return [g for g in hvac_section(model, audit=None)['zone_groups']
            if not g['resolved']]


PTAC_GROUP = {
    'family_guess': 'zonal_heat_cool', 'heated': True, 'cooled': True,
    'heating_energy_types': ['NaturalGas'],
    'cooling_energy_types': ['Electricity'],
    'terminal_type': 'none', 'zonal_units': ['ptac'],
    'system_outdoor_air_method': None, 'ventilation_sized': False,
}


def _scores(facts):
    return {c['system']: c for c in identify_candidates(
        {'resolved': False, 'descriptive': facts}, limit=300)}


@needs_sdk
class TestTheFactIsRecorded(unittest.TestCase):
    def test_a_loopless_group_states_it_has_no_air_loop(self):
        groups = _unresolved(_built('ptac-hwptac-gasboiler'))
        self.assertTrue(groups)
        for group in groups:
            self.assertIs(group['descriptive']['has_air_loop'], False)

    def test_a_looped_group_states_it_has_one(self):
        groups = _unresolved(_built('mau-ptac-hw-hwptac-gasboiler'))
        self.assertTrue(groups)
        for group in groups:
            self.assertIs(group['descriptive']['has_air_loop'], True)


class TestTheScorerUsesIt(unittest.TestCase):
    def test_a_ptac_credits_the_make_up_air_row_only_where_there_is_a_loop(self):
        """Cause 1: a PTAC implies a PTAC, not a make-up air unit."""
        alone = _scores(dict(PTAC_GROUP, has_air_loop=False))
        looped = _scores(dict(PTAC_GROUP, has_air_loop=True,
                              system_outdoor_air_method='ZoneSum',
                              terminal_type='cv'))
        implied = "zonal unit 'ptac' implies family 'mau_ptac'"
        self.assertNotIn(implied, alone['mau-ptac-hw-hwptac-gasboiler']['matched'])
        self.assertIn(implied, looped['mau-ptac-hw-hwptac-gasboiler']['matched'])

    def test_every_row_that_builds_a_loop_is_marked_down_for_a_loopless_group(self):
        """Cause 2, for every family rather than PTACs alone."""
        facts = dict(PTAC_GROUP, zonal_units=['wshp'],
                     heating_energy_types=['Electricity'], has_air_loop=False)
        stated = _scores(facts)
        unstated = _scores({k: v for k, v in facts.items() if k != 'has_air_loop'})
        composite = 'doas-wshp-elec-gasboiler-tower'
        self.assertTrue(any('AIR LOOP' in line
                            for line in stated[composite]['against']))
        self.assertLess(stated[composite]['score'], unstated[composite]['score'])
        self.assertEqual(unstated['wshp-gasboiler']['score'],
                         stated['wshp-gasboiler']['score'],
                         'a loopless row must not move on a loopless group')

    def test_omitting_a_loop_the_group_has_is_a_softer_penalty(self):
        facts = dict(PTAC_GROUP, system_outdoor_air_method='ZoneSum',
                     terminal_type='cv')
        stated = _scores(dict(facts, has_air_loop=True))
        unstated = _scores(facts)
        drop = (unstated['ptac-hwptac-gasboiler']['score']
                - stated['ptac-hwptac-gasboiler']['score'])
        self.assertGreater(drop, 0)
        self.assertLess(drop, 4.0, 'omitting a loop must cost less than '
                        'inventing one')

    def test_a_recipe_without_the_fact_keeps_the_older_reading(self):
        """Absent, never defaulted: an older recipe is not penalised by a
        fact it never stated, and the #259 PTAC rule still applies to it."""
        ranked = identify_candidates(
            {'resolved': False, 'descriptive': PTAC_GROUP}, limit=5)
        self.assertEqual('ptac-hwptac-gasboiler', ranked[0]['system'])
        campus = next(c for c in ranked
                      if c['system'] == 'mau-ptac-hw-hwptac-gasboiler')
        self.assertIn('the group has no air loop; this row adds a make-up air unit',
                      campus['against'])
        self.assertFalse(any('AIR LOOP' in line for line in campus['against']))


@needs_sdk
class TestTheRoundTripAddsNoLoop(unittest.TestCase):
    """The call site: recipe written with candidates, built back with
    `accept_candidates=True` onto fresh geometry. The PTAC row is #220's own
    shape; the WSHP and VRF rows were still handed a DOAS loop before this."""

    def test_a_loopless_building_comes_back_loopless(self):
        for system in ('ptac-hwptac-gasboiler', 'wshp-gasboiler', 'vrf'):
            with self.subTest(system=system):
                source = _built(system)
                self.assertEqual(0, len(source.getAirLoopHVACs()))
                recipe = write_recipe(source, suggest_systems=True)
                target = load_fixture()
                account = build_from_recipe(recipe, target,
                                            accept_candidates=True)
                self.assertTrue(any(line.startswith('HVAC ')
                                    for line in account['applied']),
                                f"no HVAC was built: {account['refused']}")
                looped = sorted(z.nameString() for z in target.getThermalZones()
                                if len(z.airLoopHVACs()) > 0)
                self.assertEqual([], looped,
                                 f'zones gained an air loop: {account["applied"]}')
                self.assertEqual(0, len(target.getAirLoopHVACs()))


if __name__ == '__main__':
    unittest.main()
