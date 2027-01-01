"""Opt-in, machine-wide limits on heavy local jobs (#314).

Several agents and terminals can share one machine, each in its own worktree,
and none of them knows what the others are running. A "pool" here is N lock
files in one fixed directory. A job holds an `flock` on one of them while it
runs, and waits while all N are held.

OFF unless the pool's variable is set, so CI and ordinary users are unaffected:

* ``BTAP_ENGINE_SLOTS`` -- local EnergyPlus processes (`Local.execute`);
* ``BTAP_SUITE_SLOTS``  -- parallel pytest runs (the root ``conftest.py``);
* ``BTAP_SLOT_DIR``     -- the lock directory, if not the default.

Either pool variable may be ``auto``: the pool is then sized from the
machine's HARDWARE (`auto_limit`), not its current load, so every job on one
machine agrees on the same count. A machine much larger or smaller than the
one a fixed number was picked for then needs no edit.

What makes it safe:

* **The kernel releases a lock when its last holder exits**, however it dies,
  so nothing stale needs cleaning up. The files stay; only the lock matters.
* **A child given the descriptor holds the lock too** (``pass_fds``). Without
  that, killing btap would free its slot while EnergyPlus was still running.
* **The default directory ignores TMPDIR.** Agents can have different TMPDIRs
  and would otherwise each lock a private directory and never meet.
* **Waiting is silent here.** Frozen scenarios compare stdout and stderr, so
  `slot` prints nothing; a caller that can speak passes ``on_wait``. Each lock
  file names its latest holder: ``head /tmp/btap-slots-*/*``.

It limits how MANY jobs run, not their memory or disk use, and it does not
reach other containers unless they share the directory. Waiting is not
first-come-first-served, and it counts towards a caller's own timeout.

Every bad setting raises ``ValueError``, which the CLI reports as a usage
error. It must NOT be ``RuntimeError``: the pipeline reads that, around the
proposed's sizing run, as a defect in the user's model.
"""

from __future__ import annotations

import contextlib
import os
import stat
import time
from pathlib import Path

ENGINE = "engine"
SUITE = "suite"
VARIABLES = {ENGINE: "BTAP_ENGINE_SLOTS", SUITE: "BTAP_SUITE_SLOTS"}
DIRECTORY_VARIABLE = "BTAP_SLOT_DIR"
POLL_SECONDS = 0.25


#: `auto` sizing, per pool: (CPUs per slot, GB of installed memory per slot).
#: An EnergyPlus run takes one core and, for the catalogue's and most
#: compliance models, well under 2 GB. A parallel pytest run is `-n 8` SDK
#: workers, each loading the OpenStudio SDK.
AUTO = {ENGINE: (1, 2.0), SUITE: (8, 16.0)}


def _usable_cpus():
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


def _total_gb():
    try:
        with open("/proc/meminfo", encoding="utf-8") as meminfo:
            for line in meminfo:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1_048_576.0
    except (OSError, ValueError, IndexError):
        pass
    return None


def auto_limit(pool):
    """The pool size `auto` means on this machine: the usable CPUs and the
    INSTALLED memory each divided by the pool's share (`AUTO`), the smaller
    of the two, at least 1. Installed rather than available memory and no
    load average, so the count does not depend on when a job asks."""
    cpus_each, gb_each = AUTO[pool]
    count = _usable_cpus() // cpus_each
    total = _total_gb()
    if total is not None:
        count = min(count, int(total // gb_each))
    return max(count, 1)


def limit(pool):
    """How many jobs the pool admits, or None when it is off. A bad value is
    refused: reading it as "off" would silently remove the protection."""
    raw = os.environ.get(VARIABLES[pool], "").strip()
    if not raw:
        return None
    if raw.lower() == "auto":
        return auto_limit(pool)
    if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise ValueError(f"{VARIABLES[pool]}={raw!r}: use a whole number of at "
                         "least 1 or 'auto', or unset it to turn the limit off")
    return int(raw)


def directory():
    override = os.environ.get(DIRECTORY_VARIABLE, "").strip()
    if not override:
        return Path(f"/tmp/btap-slots-{os.getuid()}")
    if not os.path.isabs(override):
        raise ValueError(f"{DIRECTORY_VARIABLE}={override!r}: use an absolute path; a "
                         "relative one is a different directory for every caller")
    return Path(override)


def _prepare(where):
    """Create the lock directory, refusing one another user controls."""
    try:
        where.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.lstat(where)
    except OSError as error:
        raise ValueError(f"cannot use the lock directory {where}: {error}") from error
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError(f"the lock directory {where} must be a real directory that "
                         f"you own; set {DIRECTORY_VARIABLE} to another one")


@contextlib.contextmanager
def slot(pool, label="", on_wait=None):
    """Hold one of the pool's slots, waiting for one if all are taken.

    Yields the descriptors to give a child process as ``pass_fds``: empty when
    the pool is off. ``on_wait(limit, directory)`` is called once, only if the
    job has to wait.
    """
    count = limit(pool)
    if count is None:
        yield ()
        return
    try:
        import fcntl
    except ImportError:
        raise ValueError(f"{VARIABLES[pool]} needs file locks (flock), which this "
                         "platform does not have; unset it") from None

    where = directory()
    _prepare(where)
    held = None
    waited = False
    try:
        while held is None:
            for index in range(count):
                fd = os.open(where / f"{pool}.{index}",
                             os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                except BaseException:
                    os.close(fd)
                    raise
                else:
                    held = fd
                    break
            if held is None:
                if not waited and on_wait is not None:
                    on_wait(count, where)
                waited = True
                time.sleep(POLL_SECONDS)
        os.ftruncate(held, 0)
        os.pwrite(held, f"pid {os.getpid()} since {time.strftime('%Y-%m-%d %H:%M:%S')} "
                        f"{label}\n".encode(), 0)
        yield (held,)
    finally:
        # CLOSE, never LOCK_UN: an explicit unlock would also release the lock
        # for a child that still holds this descriptor.
        if held is not None:
            os.close(held)
