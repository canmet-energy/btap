"""Root pytest hooks: the opt-in limit on parallel test runs (#314).

Three concurrent full suites, about 150 SDK-loaded workers, were running when
the WSL VM went down on 2026-09-08. With ``BTAP_SUITE_SLOTS`` set, a parallel
run takes one machine-wide slot (`btap.simulation.slots`) and waits if all are
taken. Unset, which is the case in CI, this file does nothing.

Only the xdist CONTROLLER takes a slot, in ``pytest_configure``: after xdist
has resolved ``-n`` and before it starts a worker. Workers must never take
one, or a run could wait on itself. Nor may a run started BY a slot holder
(``scripts/mutate.py`` nests pytest), so the holder marks its environment and
its children use its slot.

Known gaps: ``--noconftest`` and ``--confcutdir tests`` skip this file, and a
SIGKILLed controller frees its slot while its workers are still shutting down.
"""

import os
import sys

#: Set while this process tree holds a suite slot.
HELD = "BTAP_SUITE_SLOT_HELD"


def _is_parallel_controller(config):
    option = config.option
    return (not hasattr(config, "workerinput")
            and not getattr(option, "collectonly", False)
            and getattr(option, "dist", "no") != "no"
            and bool(getattr(option, "tx", None)))


def pytest_configure(config):
    if not os.environ.get("BTAP_SUITE_SLOTS", "").strip() or os.environ.get(HELD):
        return
    if not _is_parallel_controller(config):
        return
    from btap.simulation import slots

    def waiting(count, where):
        print(f"btap: waiting for a parallel-test slot ({count} in use; see {where}/suite.*)",
              file=sys.__stderr__, flush=True)

    holder = slots.slot(slots.SUITE, label=f"pytest in {config.rootpath}", on_wait=waiting)
    holder.__enter__()
    os.environ[HELD] = str(os.getpid())

    def release():
        os.environ.pop(HELD, None)
        holder.__exit__(None, None, None)

    config.add_cleanup(release)
