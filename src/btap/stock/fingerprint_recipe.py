"""Attach equipment fingerprints to unresolved HVAC groups in a recipe."""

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
    """Build and cache every catalogue fingerprint on a lightweight probe."""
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


def add_fingerprints(model, section):
    """Record each unresolved source zone's fingerprint without guessing."""
    groups = [group for group in section.get('zone_groups', [])
              if not group.get('resolved')]
    zone_names = sorted({name for group in groups for name in group.get('zones', [])})
    if not zone_names:
        return section

    from btap.modeling.hvac import catalog
    from btap.stock import fingerprint

    components = dict(fingerprint.model_components(model))
    missing = sorted(set(zone_names) - set(components))
    if missing:
        raise RuntimeError(
            f'unresolved HVAC zones have no fingerprint components: {missing}')
    catalogue = _catalogue(catalog.rows())
    section['fingerprint'] = {
        'version': 1,
        'by_zone': {
            name: fingerprint.explain(components[name], catalogue)
            for name in zone_names
        },
    }
    return section
