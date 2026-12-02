"""Physical source connections for stock recipes, independent of code policy."""

from __future__ import annotations

import json
from collections import Counter

from btap._compat import opt, sorted_by_name

_PLUMBING = frozenset({
    'Node', 'Connector_Mixer', 'Connector_Splitter', 'Pipe_Adiabatic',
    'Pipe_Indoor', 'Pipe_Outdoor', 'Pump_VariableSpeed', 'Pump_ConstantSpeed',
    'HeaderedPumps_VariableSpeed', 'HeaderedPumps_ConstantSpeed',
})
_REJECTION = {
    'EvaporativeFluidCooler_SingleSpeed': 'fluid_cooler',
    'EvaporativeFluidCooler_TwoSpeed': 'fluid_cooler',
    'CoolingTower_SingleSpeed': 'cooling_tower',
    'CoolingTower_TwoSpeed': 'cooling_tower',
    'CoolingTower_VariableSpeed': 'cooling_tower',
    'GroundHeatExchanger_Vertical': 'ground',
    'GroundHeatExchanger_HorizontalTrench': 'ground',
}


def _status(units, plants):
    if not units:
        return 'known_none'
    states = {edge['state'] for unit in units for edge in unit['edges'].values()}
    if states == {'unknown'}:
        return 'unknown'
    if any(unit.get('unread') for unit in units):
        return 'partial_unknown'
    if any(plant['status'] != 'complete' for plant in plants.values()):
        return 'partial_unknown'
    return 'complete' if 'connected' in states else 'known_none'


class SourceConnections:
    """One recipe-wide identity namespace, derived from actual equipment."""

    def __init__(self, model):
        self.plants = {}
        self._keys = {}
        self.by_zone = {}
        for zone in sorted_by_name(model.getThermalZones()):
            units = []
            for eq in sorted_by_name(zone.equipment()):
                wshp = opt(eq.to_ZoneHVACWaterToAirHeatPump())
                vrf = opt(eq.to_ZoneHVACTerminalUnitVariableRefrigerantFlow())
                if wshp is None and vrf is None:
                    continue
                unit = {'zone': zone.nameString(), 'unit': eq.nameString(),
                        'kind': 'wshp' if wshp is not None else 'vrf_terminal',
                        'edges': {}, 'unread': []}
                if wshp is not None:
                    for role, coil in (('heating', wshp.heatingCoil()),
                                       ('cooling', wshp.coolingCoil())):
                        edge = self._edge(coil)
                        unit['edges'][role] = edge
                        if edge['state'] != 'connected':
                            unit['unread'].append(f'{role} source connection incomplete')
                else:
                    parent = opt(vrf.vrfSystem())
                    unit['parent'] = self._key(parent, 'outdoor') if parent is not None else None
                    outdoor = (opt(parent.to_AirConditionerVariableRefrigerantFlow())
                               if parent is not None else None)
                    if outdoor is None:
                        unit['edges']['condenser'] = (
                            self._edge(parent) if parent is not None else {'state': 'unknown'})
                        unit['unread'].append('VRF outdoor unit/condenser type unread')
                    else:
                        unit['condenser_type'] = outdoor.condenserType()
                        edge = self._edge(outdoor)
                        unit['edges']['condenser'] = edge
                        expected = ('connected' if unit['condenser_type'] == 'WaterCooled'
                                    else 'known_none')
                        if edge['state'] != expected:
                            unit['unread'].append('VRF condenser type/source connection inconsistent')
                units.append(unit)
            self.by_zone[zone.nameString()] = units

    def _key(self, obj, prefix):
        handle = str(obj.handle())
        if handle not in self._keys:
            self._keys[handle] = f'{prefix}-{len(self._keys) + 1}'
        return self._keys[handle]

    def _edge(self, component):
        if not hasattr(component, 'plantLoop'):
            return {'state': 'unknown'}
        loop = opt(component.plantLoop())
        if loop is None:
            return {'state': 'known_none'}
        key = self._key(loop, 'loop')
        if key not in self.plants:
            fuels, rejection, unread = set(), set(), set()
            for comp in loop.supplyComponents():
                kind = comp.iddObjectType().valueName().removeprefix('OS_')
                if kind in _PLUMBING:
                    continue
                if kind == 'Boiler_HotWater':
                    boiler = opt(comp.to_BoilerHotWater())
                    if boiler is not None:
                        fuels.add(boiler.fuelType())
                    else:
                        unread.add(kind)
                elif kind in _REJECTION:
                    rejection.add(_REJECTION[kind])
                else:
                    unread.add(kind)
            self.plants[key] = {
                'name': loop.nameString(), 'boiler_fuels': sorted(fuels),
                'rejection_types': sorted(rejection), 'unread': sorted(unread),
                'status': 'partial_unknown' if unread else 'complete',
            }
        return {'state': 'connected', 'loop': key}

    def describe(self, zones):
        units = [unit for zone in sorted(zones) for unit in self.by_zone.get(zone, [])]
        if not units:
            return None
        keys = {edge['loop'] for unit in units for edge in unit['edges'].values()
                if edge['state'] == 'connected'}
        plants = {key: self.plants[key] for key in sorted(keys)}
        return {'status': _status(units, plants), 'units': units, 'plants': plants}


def signature(evidence):
    """Keep identities/role associations, but not diagnostic labels or counts."""
    units = {
        json.dumps({key: value for key, value in unit.items()
                    if key not in ('zone', 'unit')}, sort_keys=True)
        for unit in evidence['units']
    }
    plants = {key: {field: value for field, value in plant.items() if field != 'name'}
              for key, plant in evidence['plants'].items()}
    return evidence['status'], tuple(sorted(units)), json.dumps(plants, sort_keys=True)


def merge(evidences):
    units = [unit for evidence in evidences for unit in evidence['units']]
    plants = {key: plant for evidence in evidences
              for key, plant in evidence['plants'].items()}
    return {'status': _status(units, plants), 'units': units, 'plants': plants}


def disclose_reconstruction(model, groups, skipped, audit, existing_hp_loops=()):
    """Check all accepted groups together: a later build may reuse an earlier loop."""
    actual = SourceConnections(model)
    forward, reverse = {}, {}
    notes = set()
    for group in groups:
        evidence = group.get('descriptive', {}).get('connected_source_plants')
        if evidence is None:
            if set(group.get('descriptive', {}).get('zonal_units', [])) & {
                    'wshp', 'vrf_terminal'}:
                notes.add('source connection evidence absent; reconstructed topology is unverified')
            continue
        if evidence['status'] in ('partial_unknown', 'unknown'):
            notes.add('source connections incomplete; reconstructed topology is unverified')
        counts = Counter((unit['zone'], unit['kind']) for unit in evidence['units'])
        for unit in evidence['units']:
            targets = [candidate for candidate in actual.by_zone.get(unit['zone'], [])
                       if candidate['kind'] == unit['kind']]
            if len(targets) != counts[unit['zone'], unit['kind']]:
                notes.add('source unit count changed during reconstruction')
            if len(targets) != 1:
                notes.add('source unit/role associations were not reconstructed unambiguously')
                continue
            target = targets[0]
            if target['unread']:
                notes.add('rebuilt source connections incomplete; topology is unverified')
            if unit.get('condenser_type') != target.get('condenser_type'):
                notes.add('VRF condenser type changed during reconstruction')
            for role, edge in unit['edges'].items():
                rebuilt = target['edges'].get(role, {'state': 'unknown'})
                if edge['state'] != rebuilt['state']:
                    notes.add('source connection presence changed during reconstruction')
                if edge['state'] == rebuilt['state'] == 'connected':
                    source_key, target_key = edge['loop'], rebuilt['loop']
                    forward.setdefault(source_key, set()).add(target_key)
                    reverse.setdefault(target_key, set()).add(source_key)
                    source_plant = evidence['plants'][source_key]
                    target_plant = actual.plants[target_key]
                    if target_plant['status'] != 'complete':
                        notes.add('rebuilt source equipment partial/unknown; plant match is unverified')
                    for field in ('boiler_fuels', 'rejection_types'):
                        if source_plant[field] != target_plant[field]:
                            notes.add('connected source plant differs from the accepted rebuild')
            if unit.get('parent') is not None and target.get('parent') is not None:
                forward.setdefault(unit['parent'], set()).add(target['parent'])
                reverse.setdefault(target['parent'], set()).add(unit['parent'])
    if any(len(keys) > 1 for key, keys in reverse.items() if key.startswith('loop-')):
        notes.add('distinct source connections COLLAPSED during reconstruction; '
                  'the WSHP builder reuses Heat Pump Loop across accepted groups')
    if any(len(keys) > 1 for key, keys in reverse.items() if key.startswith('outdoor-')):
        notes.add('distinct VRF outdoor units COLLAPSED during reconstruction')
    if any(len(keys) > 1 for keys in forward.values()):
        notes.add('shared source connections SPLIT during reconstruction')
    if any(actual._keys.get(handle) in reverse for handle in existing_hp_loops):
        notes.add('accepted WSHP source connections reuse an existing target Heat Pump Loop')
    for note in sorted(notes):
        skipped.append(f'HVAC source topology: {note}')
        if audit is not None:
            audit.warn('recipe', note,
                       inputs={'source_connections': {key: sorted(value)
                                                      for key, value in forward.items()},
                               'rebuilt_connections': {key: sorted(value)
                                                       for key, value in reverse.items()}})
