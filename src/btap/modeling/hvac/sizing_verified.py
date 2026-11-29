"""Which topology x plant combinations the plant-pair sizing sweep verified.

`build_system(..., hw_plant=, chw_plant=)` discloses a combination that is no
shipped catalogue row, because the catalogue sizing sweep
(scripts/simulate_all_systems.py) gates the shipped rows only (#261 step 5).
A second sweep, scripts/simulate_plant_pairs.py, sizes every supported
non-row pair and seals a verdict, tests/fixtures/plant_pair_sizing_status.json.
That verdict is TEST evidence and does not ship; this module reads the
compact list the sweep script derives from it,
data/sizing_verified_pairs.json, which does ship and which a test pins equal
to the verdict (`simulate_plant_pairs.py --export-verified`).

The list records the digests of the catalogue (systems.json) and the plant
templates (plants.json) the verdict was sealed against. When either file no
longer matches, the pairs it names are no longer the pairs that were sized,
so the list is IGNORED and every non-row combination is disclosed again: a
stale list never silently suppresses the warning. Builder SOURCE changes are
not checked here — the installed package cannot recompute the verdict's
source digest — and are the verdict test's job (a StaleVerdictWarning in
every lane).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

VERIFIED_PATH = Path(__file__).parent / 'data' / 'sizing_verified_pairs.json'

_cache = None


class StaleVerdictWarning(UserWarning):
    """The sizing verdict covers the right pairs but was sealed against other
    inputs (catalogue, plants or source digests moved). Defined here, in the
    package, and not in a test module: pytest-xdist rebuilds a warning's class
    in the CONTROLLER process by importing its module, and the controller
    cannot import `tests` (CI runs uninstalled with only `src` on the path),
    so a test-module warning class crashed every worker the first time the
    verdict actually went stale (#279)."""


def pair_id(system_id, substitution):
    """The sweep's pair id: ``'<row id>|<loop>=<plant>+...'``, loops sorted.
    `substitution` maps loop -> plant id for the loops that CHANGED."""
    return system_id + '|' + '+'.join(f'{loop}={pid}' for loop, pid in sorted(substitution.items()))


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verified_pairs():
    """The pair ids the sweep sized clean, or an empty set when the list is
    missing or was sealed against another catalogue or plant file."""
    global _cache
    from btap.modeling.hvac import catalog, plants
    key = (str(catalog.SYSTEMS_PATH), str(plants.PLANTS_PATH), str(VERIFIED_PATH))
    stamps = tuple(Path(p).stat().st_mtime_ns if Path(p).exists() else None for p in key)
    if _cache is not None and _cache[0] == (key, stamps):
        return _cache[1]
    found = frozenset()
    if VERIFIED_PATH.exists():
        data = json.loads(VERIFIED_PATH.read_text(encoding='utf-8'))
        if (data.get('catalogue_sha256') == _sha256(catalog.SYSTEMS_PATH)
                and data.get('plants_sha256') == _sha256(plants.PLANTS_PATH)):
            found = frozenset(data['pairs'])
    _cache = ((key, stamps), found)
    return found


def is_verified(pair):
    """True when `pair` (a `pair_id`) sized clean in the current verdict."""
    return pair in verified_pairs()
