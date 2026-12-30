"""Sweep scripts size their local workers from the machine, not a fixed cap."""

import os
import unittest
from unittest import mock

from scripts import _simulation_batch as batch


class TestDefaultWorkers(unittest.TestCase):
    def _workers(self, *, cpus=48, load=0.0, available_gb=180.0, per_worker=0.5, env=None):
        environ = {k: v for k, v in os.environ.items() if k != batch.WORKERS_ENV}
        environ.update(env or {})
        with mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch.object(batch, "_usable_cpus", return_value=cpus), \
                mock.patch.object(batch, "_available_gb", return_value=available_gb), \
                mock.patch.object(os, "getloadavg", return_value=(load, load, load)):
            return batch.default_workers(per_worker)

    def test_an_idle_large_host_gets_every_cpu(self):
        self.assertEqual(48, self._workers())

    def test_work_already_running_takes_its_cpus(self):
        self.assertEqual(32, self._workers(load=16.2))

    def test_free_memory_caps_it(self):
        self.assertEqual(8, self._workers(available_gb=15.0, per_worker=1.5))

    def test_a_saturated_host_still_gets_one(self):
        self.assertEqual(1, self._workers(load=96.0))
        self.assertEqual(1, self._workers(available_gb=0.1))

    def test_the_environment_overrides_it(self):
        self.assertEqual(3, self._workers(env={batch.WORKERS_ENV: "3"}))
        with self.assertRaises(ValueError):
            self._workers(env={batch.WORKERS_ENV: "many"})


if __name__ == "__main__":
    unittest.main()
