"""Catalogue single-zone reheat setpoints carry equipment-backed limits (D-136).

Fourteen rows used to keep the SDK constructor's -99/99 C. Catalogue systems
also build proposed buildings, so a builder whose sizing block names no limit
writes 13 C and a maximum the loop's heating equipment backs: 50 C for a gas,
electric or 82 C hot-water coil, 43 C otherwise. A named value still wins.
"""

import json
import unittest
from pathlib import Path

import btap.modeling as modeling
from btap._compat import sorted_by_name
from btap.modeling.hvac.components.supply_air import MAX_KEY, MIN_KEY
from tests.support import HAVE_SDK, load_fixture, needs_sdk

if HAVE_SDK:
    import openstudio

STATUS = Path(__file__).resolve().parents[1] / 'fixtures' / 'system_simulation_status.json'


def _limits(system_id, config=None):
    model = load_fixture()
    modeling.build_system(model, system_id, sorted_by_name(model.getThermalZones()),
                          config=config)
    return {(spm.minimumSupplyAirTemperature(), spm.maximumSupplyAirTemperature())
            for spm in model.getSetpointManagerSingleZoneReheats()}


@needs_sdk
class TestSingleZoneReheatLimits(unittest.TestCase):

    def test_no_catalogue_row_keeps_the_sdk_default(self):
        default = openstudio.model.SetpointManagerSingleZoneReheat(
            openstudio.model.Model())
        sdk = (default.minimumSupplyAirTemperature(),
               default.maximumSupplyAirTemperature())
        self.assertEqual((-99.0, 99.0), sdk)
        rows = [r['id'] for r in json.loads(STATUS.read_text())['systems']]
        self.assertGreater(len(rows), 100)
        with_spm = 0
        for system_id in rows:
            with self.subTest(system_id):
                limits = _limits(system_id)
                with_spm += bool(limits)
                for minimum, maximum in limits:
                    self.assertNotEqual(-99.0, minimum)
                    self.assertNotEqual(99.0, maximum)
        self.assertGreaterEqual(with_spm, 14)

    def test_the_maximum_follows_the_heating_equipment(self):
        cases = {
            'furnace-gas': (13.0, 50.0),               # gas coil
            'hv-elec': (13.0, 50.0),                   # electric coil
            'psz-gas-perzone': (13.0, 50.0),           # DX + gas coil
            'psz-hw-gasboiler-perzone': (13.0, 50.0),  # 82 C hot water
            'psz-hw-hwbb-awhp-gasbu': (13.0, 43.0),    # 60 C heat-pump loop
            'splitac-dx-elecbb-nooa': (13.0, 43.0),    # DX only
        }
        for system_id, pair in cases.items():
            with self.subTest(system_id):
                self.assertEqual({pair}, _limits(system_id))

    def test_a_named_sizing_value_wins(self):
        for system_id in ('furnace-gas', 'psz-gas-perzone'):
            with self.subTest(system_id):
                self.assertEqual(
                    {(12.0, 40.0)},
                    _limits(system_id, {'sizing': {MIN_KEY: 12.0, MAX_KEY: 40.0}}))
                self.assertEqual(
                    {(13.0, 45.0)}, _limits(system_id, {'sizing': {MAX_KEY: 45.0}}))


if __name__ == '__main__':
    unittest.main()
