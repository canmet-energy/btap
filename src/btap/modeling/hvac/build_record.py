"""What built an air loop: the record `build_system` leaves on every loop.

A loop's NAME is not enough to rebuild it (#240). A composite builds each part
through the part's own row, so its loops are named after the PART: a
`splitac-dx-elecbb-nooa` loop reads as `furnace-gas`, and rebuilding that
puts a gas furnace where the source had DX cooling and electric baseboards.
And nothing in the name says which `config=` overrides the call carried, so a
`per_zone` build came back as one shared unit.

So every top-level `build_system` call writes one JSON feature on each air
loop it returns, in the loop's `AdditionalProperties` (an OpenStudio-only
object; it is not forward-translated, so no IDF changes):

- ``system``: the catalogue id the CALLER asked for — the composite, not its
  part;
- ``config``: the overrides that build carried, the caller's ``config`` over
  any a retired name carries, or None with ``unrecordable`` naming the keys
  when a value cannot be written as JSON;
- ``plants``: the ``hw_plant`` / ``chw_plant`` selection, if any;
- ``call``: a token shared by every loop of ONE call, so two calls of the same
  system on different zones are not read back as one.

Not recorded: ``control_zone``, ``namer`` and ``performance_profile``. They
change how a system is controlled, named or rated, not which system it is.

`btap.stock` reads it to write a recipe. A model built before the record
existed has none, and its loops can be identified by name only.
"""

from __future__ import annotations

import hashlib
import json

from btap.modeling.hvac._cache import thaw_json

#: The `AdditionalProperties` feature name.
FEATURE = 'btap_catalog_build'


def describe(system_id, zones, config=None, carried=None, selection=None):
    """The record for one call, as a dict (see the module docstring)."""
    overrides = thaw_json(carried or {})
    overrides.update({str(k): thaw_json(v) for k, v in (config or {}).items()})
    record = {'system': system_id, 'config': overrides,
              'plants': dict(sorted(thaw_json(selection or {}).items()))}
    try:
        json.dumps(overrides, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        record['config'] = None
        record['unrecordable'] = sorted(overrides)
    names = sorted(zone.nameString() for zone in zones)
    basis = json.dumps([system_id, names], sort_keys=True)
    record['call'] = hashlib.sha256(basis.encode('utf-8')).hexdigest()[:12]
    return record


def write(air_loops, record):
    """Write ``record`` on each of ``air_loops``."""
    text = json.dumps(record, sort_keys=True, allow_nan=False)
    for air_loop in air_loops:
        air_loop.additionalProperties().setFeature(FEATURE, text)


def read(air_loop):
    """``air_loop``'s record as a dict, or None when it has none or the
    feature is not a record this module wrote."""
    feature = air_loop.additionalProperties().getFeatureAsString(FEATURE)
    if not feature.is_initialized():
        return None
    try:
        record = json.loads(feature.get())
    except ValueError:
        return None
    if not isinstance(record, dict) or not isinstance(record.get('system'), str):
        return None
    return record
