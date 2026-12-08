"""Compare the structural HVAC suggester with equipment fingerprints."""

from __future__ import annotations

import json
import warnings
from collections.abc import Mapping

from btap._compat import opt

_CATALOGUE_ROWS = None
_CATALOGUE = None


def _plain(value):
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _catalogue(rows):
    """Build one fingerprint per row on a lightweight probe model."""
    global _CATALOGUE_ROWS, _CATALOGUE
    row_key = tuple((row['id'], json.dumps(_plain(row), sort_keys=True,
                                           separators=(',', ':')))
                    for row in rows)
    if _CATALOGUE_ROWS == row_key:
        return _CATALOGUE

    import openstudio

    from btap.modeling.hvac import builder
    from btap.stock import fingerprint

    base = openstudio.model.Model()
    if not base.getBuilding().setStandardsNumberOfAboveGroundStories(1):
        raise RuntimeError('the fingerprint probe could not set its storey count')
    zone = openstudio.model.ThermalZone(base)
    zone_name = 'Fingerprint Probe Zone'
    if not zone.setName(zone_name):
        raise RuntimeError('the fingerprint probe could not name its zone')
    thermostat = openstudio.model.ThermostatSetpointDualSetpoint(base)
    if not zone.setThermostatSetpointDualSetpoint(thermostat):
        raise RuntimeError('the fingerprint probe could not add its thermostat')

    catalogue = {}
    for row in rows:
        probe = base.clone(True).to_Model()
        probe_zone = opt(probe.getThermalZoneByName(zone_name))
        if probe_zone is None:
            raise RuntimeError(f'thermal zone {zone_name!r} did not survive cloning')
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            builder.build_system(probe, row['id'], [probe_zone], remove_existing=True)
        components = dict(fingerprint.model_components(probe))
        if zone_name not in components:
            raise RuntimeError(
                f"catalogue system {row['id']!r} did not produce components "
                f'for {zone_name!r}')
        catalogue[row['id']] = components[zone_name]

    _CATALOGUE_ROWS, _CATALOGUE = row_key, catalogue
    return catalogue


def compare_hvac(model, section):
    """Attach per-zone fingerprint results beside the legacy rankings.

    The result is evidence only: no zone group becomes resolved, and no
    candidate is promoted to a system.
    """
    groups = [group for group in section.get('zone_groups', [])
              if not group.get('resolved')]
    if not groups:
        return section

    from btap.modeling.hvac import catalog
    from btap.stock import fingerprint
    from btap.stock.identify import identify_candidates

    rows = catalog.rows()
    catalogue = _catalogue(rows)
    components = dict(fingerprint.model_components(model))

    for group in groups:
        legacy = [item['system'] for item in identify_candidates(group, limit=3)]
        by_zone = {}
        for zone_name in sorted(group.get('zones') or []):
            if zone_name not in components:
                raise RuntimeError(
                    f"zone {zone_name!r} in the HVAC recipe has no fingerprint")
            result = fingerprint.explain(components[zone_name], catalogue)
            systems = result.get('systems') or []
            unique_match = (result.get('outcome') == 'match'
                            and len(systems) == 1
                            and not result.get('undetermined'))
            by_zone[zone_name] = {
                'fingerprint': result,
                'legacy_top': legacy[0] if legacy else None,
                'legacy_candidates': legacy,
                'agrees': (systems[0] == legacy[0]
                           if unique_match and legacy else None),
            }
        group['shadow'] = {
            'version': 1,
            'by_zone': by_zone,
        }
    return section
