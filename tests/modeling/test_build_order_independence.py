"""A catalogue row builds the same model whatever was built before it (#285).

#285 reported `mau-fc4-gas-awhp-gasbu-scrollchiller` forward-translating to
a different normalised IDF across two catalogue sweeps in one process. It did
not reproduce (13e46e55 and fd8fd9e0: two full sweeps each, 150 solo builds,
eleven hash seeds, and the row built after every one of the 124 rows), so
these tests pin the property itself on a small set of plant-bearing rows,
and pin the one channel through which a build COULD reach the next one: the
catalogue's process-wide cache. `catalog.resolve` and `catalog.list_systems`
handed out shallow copies, so a caller editing a nested value
(`hw_controls`, `parts`, the sizing block) changed every later build of
that row.

Builds are compared by `normalized_idf`, the proof used by #264 and #288.
"""

import copy
import random
import unittest

from btap.modeling.hvac import catalog
from tests.support import HAVE_SDK

TARGET = 'mau-fc4-gas-awhp-gasbu-scrollchiller'
#: Rows that share the target's plants or families, and a composite: the
#: likeliest to leave something behind that the target would pick up.
PREDECESSORS = (
    'mau-fc4-elec-awhp-elecbu-scrollchiller',
    'psz-hw-hwbb-awhp-gasbu',
    'mau-fc4-gas-chw-gasboiler-scrollchiller',
    'doas-fc4-elec-gasboiler-scrollchiller',
    'bb-hwbb-gasboiler',
)


def _fresh_catalogue(test):
    """Drop the catalogue's process-wide caches after `test`, so a leak one
    test provokes cannot become another test's baseline (under the mutation
    it did: the edited reset was the next test's "fresh" build)."""
    def reset():
        catalog._rows = catalog._index = catalog._alias_config = None
        catalog._sizing_blocks = None
    test.addCleanup(reset)


class TestTheCatalogueHandsOutCopies(unittest.TestCase):
    """Stdlib: no SDK needed to show the cache cannot be edited from outside.
    Each baseline is a DEEP copy: a shallow one shares the nested dict under
    edit and moves with it, so the comparison could never fail."""

    def setUp(self):
        _fresh_catalogue(self)

    def test_editing_a_resolved_config_does_not_reach_the_next_resolve(self):
        before = copy.deepcopy(catalog.resolve(TARGET))
        edited = catalog.resolve(TARGET)
        edited['hw_controls']['loop_reset_c'] = [60, 57]
        edited['sizing'][next(iter(edited['sizing']))] = 'edited'
        self.assertEqual(before, catalog.resolve(TARGET))

    def test_editing_a_resolved_composite_part_does_not_reach_the_next_resolve(self):
        composite = 'doas-fc4-elec-gasboiler-scrollchiller'
        before = copy.deepcopy(catalog.resolve(composite))
        edited = catalog.resolve(composite)
        edited['parts'][0]['config'] = {'mau': True}
        self.assertEqual(before, catalog.resolve(composite))

    def test_editing_a_listed_row_does_not_reach_the_catalogue(self):
        before = copy.deepcopy(catalog.resolve(TARGET))
        listed = next(r for r in catalog.list_systems() if r['id'] == TARGET)
        listed['hw_controls']['loop_reset_c'] = [60, 57]
        self.assertEqual(before, catalog.resolve(TARGET))
        self.assertEqual([60, 55], next(r for r in catalog.list_systems()
                                        if r['id'] == TARGET)['hw_controls']['loop_reset_c'])


@unittest.skipUnless(HAVE_SDK, 'OpenStudio SDK not importable')
class TestBuildOrderIndependence(unittest.TestCase):

    def setUp(self):
        _fresh_catalogue(self)

    @staticmethod
    def _idf(system, **kwargs):
        import openstudio

        from btap import modeling
        from btap._compat import sorted_by_name
        from tests.modeling.test_plant_templates import normalized_idf
        from tests.support import load_fixture

        model = load_fixture()
        modeling.build_system(model, system, sorted_by_name(model.getThermalZones()), **kwargs)
        return normalized_idf(str(openstudio.energyplus.ForwardTranslator().translateModel(model)))

    def test_the_row_builds_the_same_after_each_predecessor(self):
        fresh = self._idf(TARGET)
        for predecessor in PREDECESSORS:
            with self.subTest(after=predecessor):
                self._idf(predecessor)
                self.assertEqual(fresh, self._idf(TARGET))

    def test_a_shuffled_order_builds_what_a_fresh_build_does(self):
        rows = (TARGET, *PREDECESSORS[:3])
        fresh = {row: self._idf(row) for row in rows}
        order = list(rows) * 2
        random.Random(285).shuffle(order)
        for row in order:
            with self.subTest(row=row):
                self.assertEqual(fresh[row], self._idf(row))

    def test_a_caller_editing_a_resolved_config_does_not_change_the_next_build(self):
        # The leak this pins was real on main: the edited reset reached the
        # next build of the row through the catalogue cache.
        fresh = self._idf(TARGET)
        catalog.resolve(TARGET)['hw_controls']['loop_reset_c'] = [60, 57]
        self.assertEqual(fresh, self._idf(TARGET))

    def test_baseline_custom_baseline_build_order_is_independent(self):
        baseline = self._idf(TARGET)
        custom = self._idf(TARGET, config={'hw_controls': {'loop_reset_c': [60, 57]}})
        self.assertNotEqual(baseline, custom)
        self.assertEqual(baseline, self._idf(TARGET))


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(HAVE_SDK, 'OpenStudio SDK not importable')
class TestBuiltSchedulesShareOneTemperatureLimits(unittest.TestCase):
    """#382: with several identical temperature ScheduleTypeLimits in the
    model, the SDK attached whichever came first in handle order, so the
    same build referenced 'Temperature 1' on one run and 'Temperature 2' on
    the next. Every schedule a build creates now uses the first by name."""

    def test_new_temperature_schedules_use_the_first_named_identical_limits(self):
        from btap import modeling
        from btap._compat import sorted_by_name
        from tests.support import add_identical_temperature_limits, load_fixture

        for _ in range(2):
            model = load_fixture()
            expected = add_identical_temperature_limits(model)
            before = {str(s.handle()) for s in model.getSchedules()}
            modeling.build_system(model, 'vav-hw-hwbb-gasboiler-scrollchiller',
                                  sorted_by_name(model.getThermalZones()))
            found = {}
            for schedule in model.getSchedules():
                limits = schedule.scheduleTypeLimits()
                if (str(schedule.handle()) not in before and limits.is_initialized()
                        and limits.get().unitType() == 'Temperature'):
                    found[schedule.nameString()] = limits.get().nameString()
            self.assertIn('CHW Temp', found)
            self.assertIn('Supply Air Temp', found)
            self.assertEqual({name: expected for name in found}, found)
