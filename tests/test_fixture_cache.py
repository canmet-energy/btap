"""The shared seed fixture is read from disk once per process (#304 step 2).

Loading the five-zone fixture costs ~2.4 s and building a catalogue row on it
~0.07 s, so tests and sweeps that build every row spent ~97% of their time
re-reading one file. `tests.support.load_cached` keeps ONE loaded master per
process and hands out clones. These tests pin what makes that safe:

- every call returns a PRIVATE copy: an edit to one never reaches the next
  (shared mutable state across builds is the #296/#297 hazard);
- the master itself is never returned;
- an edited file is re-read rather than served stale.

That a clone BUILDS the same model as a fresh load (normalized IDF, all 124
rows and a sample of plant pairs) was proven when this landed; see the PR.
"""

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from tests import support
from tests.support import FIXTURE_OSM, load_cached, load_fixture, needs_sdk


@needs_sdk
class TestTheFixtureCache(unittest.TestCase):

    def test_each_call_is_a_private_copy(self):
        first = load_fixture()
        zones = len(first.getThermalZones())
        first.getThermalZones()[0].remove()
        first.getBuilding().setName("EDITED BY ONE TEST")
        second = load_fixture()
        self.assertEqual(zones, len(second.getThermalZones()),
                         "a removed zone leaked into the next caller's copy")
        self.assertNotEqual("EDITED BY ONE TEST", second.getBuilding().nameString())

    def test_the_master_is_never_handed_out(self):
        load_fixture()
        masters = list(support._LOADED.values())
        self.assertTrue(masters)
        for _ in range(3):
            copy = load_fixture()
            self.assertFalse(any(copy == m for m in masters),
                             "load_fixture returned the cached master itself")

    def test_an_edited_file_is_read_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seed.osm"
            shutil.copyfile(FIXTURE_OSM, path)
            before = load_cached(path)
            original = before.getBuilding().nameString()
            before.getBuilding().setName("SAVED EDIT")
            time.sleep(0.01)                      # a distinct mtime
            before.save(str(path), True)
            after = load_cached(path)
            self.assertEqual("SAVED EDIT", after.getBuilding().nameString(),
                             f"served the stale cached copy (still {original!r})")


if __name__ == "__main__":
    unittest.main()
