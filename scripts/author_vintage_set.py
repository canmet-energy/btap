#!/usr/bin/env python3
"""Author a worked vintage performance set (#183) as a partial stock recipe.

A vintage set is AUTHORED INPUT, not package data (`btap/stock/CLAUDE.md`:
the library ships none), so it lives under `docs/reference/vintage_sets/`
and every value names the source, the statistic and the model count behind
it. `btap.stock.build_from_recipe` applies it to any geometry: the reader
already takes a recipe that carries only some sections.

ONE source per field, with the other source's value, where it has one,
recorded beside it as `alternative` so a divergence is visible, not averaged:

- ENVELOPE and INFILTRATION come from the pinned legacy vintage tables
  (`BTAPPRE1980` / `BTAP1980TO2010` at `legacy_pin/REF`, committed in
  `tests/fixtures/performance_setter_map.json`). They are Canadian, binned by
  heating degree-days, and cover every assembly class, ground contact
  included; ComStock reports only wall, roof and window.
- EQUIPMENT RATINGS come from NREL ComStock (`comstock-2024` on the HBIX
  building-stock service), filtered by building type and vintage bin: the
  legacy pre-1980 dataset carries no rating the recipe can apply.

Both are MODELLED template values, not measurements, and neither is an
authority. The set states that; it does not resolve it.

    python3 scripts/author_vintage_set.py --refresh SPEC   # query ComStock (HBIX)
    python3 scripts/author_vintage_set.py SPEC             # rebuild from the record
    python3 scripts/author_vintage_set.py --check SPEC     # offline drift check

SPEC is a set file under `docs/reference/vintage_sets/`. Its `spec` block is
authored; `comstock` is the recorded query result (written by --refresh);
everything else is derived and rewritten.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAP = ROOT / 'tests' / 'fixtures' / 'performance_setter_map.json'
SETS = ROOT / 'docs' / 'reference' / 'vintage_sets'
SCHEMA = 3  # btap.stock.writer.SCHEMA; tests pin the two together
BTU_TO_SI = 5.678263  # Btu/(h ft2 F) -> W/(m2 K)
DEFAULT_BASE = 'https://3ucoopudrb.execute-api.ca-central-1.amazonaws.com/prod'
STATISTIC = 'median'  # the service's weighted inverse-CDF median

#: recipe path -> ComStock metric. The recipe field's SDK setter and the
#: metric's meaning are recorded in docs/PERFORMANCE_SETTER_MAP.md.
COMSTOCK_RATINGS = {
    ('fans', 'fan_total_eff'): 'out.params.air_system_fan_total_efficiency',
    ('heating', 'gas_coil_burner_eff'): 'out.params.primary_gas_coil_average_efficiency',
    ('heating', 'dx_heating_single_speed_cop'): 'out.params.dx_heating_design_cop..cop',
    ('cooling', 'dx_single_speed_cop'): 'out.params.dx_cooling_design_cop..cop',
    ('cooling', 'chiller_cop'): 'out.params.design_chiller_cop..cop',
    ('boilers', 'hw_boiler_thermal_eff'): 'out.params.boiler_average_efficiency',
}

#: ComStock metrics recorded only as alternatives to a legacy value.
COMSTOCK_ALTERNATIVES = {
    'wall_u': 'out.params.average_wall_u_value..btu_per_ft2_f_hr',
    'roof_u': 'out.params.average_roof_u_value..btu_per_ft2_f_hr',
    'window_u': 'out.params.average_window_u_value..btu_per_ft2_f_hr',
    'window_shgc': 'out.params.average_window_shgc',
}

#: recipe opaque key -> (legacy table key, ComStock alternative)
LEGACY_OPAQUE = {
    'Wall:Outdoors': ('outdoors/wall', 'wall_u'),
    'RoofCeiling:Outdoors': ('outdoors/roofceiling', 'roof_u'),
    'Floor:Outdoors': ('outdoors/floor', None),
    'Wall:Ground': ('ground/wall', None),
    'Floor:Ground': ('ground/floor', None),
    'RoofCeiling:Ground': ('ground/roofceiling', None),
    'Door:Outdoors': ('outdoors/door', None),
    'OverheadDoor:Outdoors': ('outdoors/door', None),
}

#: recipe fenestration key -> (legacy table key, ComStock alternative)
LEGACY_FENESTRATION = {
    'FixedWindow:Outdoors': ('outdoors/window', 'window'),
    'OperableWindow:Outdoors': ('outdoors/window', 'window'),
    'GlassDoor:Outdoors': ('outdoors/window', 'window'),
    'Skylight:Outdoors': ('outdoors/skylight', None),
}

LEGACY_INFILTRATION = {
    'infiltration_flow_per_exterior_area_m3_per_s_m2': 'infiltration_rate_m3_per_s_per_m2',
    'infiltration_constant_term_coefficient': 'infiltration_constant_term_coefficient',
    'infiltration_temperature_term_coefficient': 'infiltration_temperature_term_coefficient',
    'infiltration_velocity_term_coefficient': 'infiltration_velocity_term_coefficient',
    'infiltration_velocity_squared_term_coefficient':
        'infiltration_velocity_squared_term_coefficient',
}


def hdd_bin(by_hdd: dict, hdd: float):
    """The legacy gem's lookup (`max_u_necb`): the first bin whose bound the
    HDD is BELOW, in ascending order."""
    for bound in sorted(by_hdd, key=int):
        if hdd < int(bound):
            return bound, by_hdd[bound]
    raise SystemExit(f'HDD {hdd} is above every legacy bin {sorted(by_hdd, key=int)}')


_TERNARY = re.compile(r'\(\s*hdd\s*<\s*(\d+)\s*\)\s*\?\s*([\d.]+)\s*:\s*')


def legacy_shgc(formula: str, hdd: float) -> float:
    """Evaluate the legacy SHGC formula, a chain of `(hdd < N) ? v :` and a
    final value. Parsed, never `eval`ed."""
    rest = formula.strip()
    while True:
        match = _TERNARY.match(rest)
        if not match:
            return float(rest)
        if hdd < int(match.group(1)):
            return float(match.group(2))
        rest = rest[match.end():]


def query_comstock(spec: dict) -> dict:
    """One statistics call per metric, filtered by building type and vintage."""
    key = os.environ.get('HBIX_API_KEY')
    if not key:
        raise SystemExit('HBIX_API_KEY is not exported (set -a && . .env && set +a)')
    base = (os.environ.get('HBIX_API_URL') or os.environ.get('HBIX_MCP_BASE_URL')
            or DEFAULT_BASE).rstrip('/')
    wanted = {**{'/'.join(k): m for k, m in COMSTOCK_RATINGS.items()},
              **COMSTOCK_ALTERNATIVES}
    out = {'dataset': None, 'states': None, 'building_type': spec['comstock_building_type'],
           'vintage': spec['comstock_vintage'], 'statistic': STATISTIC, 'metrics': {}}
    for name, metric in sorted(wanted.items()):
        query = urllib.parse.urlencode({
            'metric': metric, 'building_type': spec['comstock_building_type'],
            'vintage': spec['comstock_vintage'], 'group_by': 'vintage',
            'positive_only': 'true'})
        request = urllib.request.Request(
            f'{base}/building-stock/api/comstock/statistics?{query}',
            headers={'x-api-key': key, 'Authorization': f'Bearer {key}'})
        with urllib.request.urlopen(request, timeout=120) as response:
            data = json.load(response)
        out['dataset'] = data['dataset']
        out['states'] = data['filters']['states']
        groups = data['groups']
        if len(groups) != 1:
            raise SystemExit(f'{metric}: expected one vintage group, got {len(groups)}')
        group = groups[0]
        out['metrics'][name] = {
            'metric': metric, 'unit': data['unit'],
            'percentile_method': data['percentile_method'],
            **{k: group[k] for k in ('model_count', 'valid_model_count', 'total_weight',
                                     'p10', 'median', 'p90')},
        }
    return out


def _comstock_from(comstock: dict, name: str, convert=1.0) -> dict:
    record = comstock['metrics'][name]
    return {
        'source': f"{comstock['dataset']} (HBIX building-stock)",
        'metric': record['metric'],
        'filters': {'building_type': comstock['building_type'],
                    'vintage': comstock['vintage'], 'states': comstock['states'],
                    'positive_only': True},
        'statistic': f"weighted {comstock['statistic']}",
        'model_count': record['valid_model_count'],
        'p10': round(record['p10'] * convert, 4),
        'p90': round(record['p90'] * convert, 4),
    }


def build(document: dict, legacy: dict) -> dict:
    """The set, derived from its authored `spec` and recorded `comstock`."""
    spec, comstock = document['spec'], document['comstock']
    hdd = spec['hdd']
    dataset = spec['legacy_dataset']
    tables = legacy['vintages'][dataset]
    legacy_from = {'source': f"legacy {dataset} at pinned openstudio-standards {legacy['ref'][:8]}",
                   'hdd': hdd}

    def alternative(name, convert=1.0):
        if name is None:
            return {}
        record = comstock['metrics'][name]
        return {'alternative': {'value': round(record[STATISTIC] * convert, 4),
                                **_comstock_from(comstock, name, convert)}}

    opaque = {}
    for key, (table, alt) in sorted(LEGACY_OPAQUE.items()):
        bound, u = hdd_bin(tables[table], hdd)
        opaque[key] = {'u_si': u, 'r_si': round(1.0 / u, 3),
                       'from': {**legacy_from, 'table': table, 'hdd_below': int(bound),
                                **alternative(alt, BTU_TO_SI)}}
    fenestration = {}
    shgc = legacy_shgc(tables['shgc'][0], hdd)
    for key, (table, alt) in sorted(LEGACY_FENESTRATION.items()):
        bound, u = hdd_bin(tables[table], hdd)
        entry = {'u_si': u, 'shgc': shgc,
                 'from': {**legacy_from, 'table': table, 'hdd_below': int(bound),
                          'shgc_formula': tables['shgc'][0],
                          **alternative(alt and 'window_u', BTU_TO_SI)}}
        if alt:
            entry['from']['shgc_alternative'] = alternative('window_shgc')['alternative']
        fenestration[key] = entry

    infiltration = {
        field: {'value': tables['infiltration'][constant],
                'from': {**legacy_from, 'constant': constant}}
        for field, constant in sorted(LEGACY_INFILTRATION.items())}

    equipment = {}
    for (section, field), _metric in sorted(COMSTOCK_RATINGS.items()):
        name = f'{section}/{field}'
        record = comstock['metrics'][name]
        equipment.setdefault(section, {})[field] = {
            'value': round(record[STATISTIC], 4), 'from': _comstock_from(comstock, name)}

    return {
        'schema': SCHEMA,
        'building_type': spec['building_type'],
        'vintage_name': spec['vintage_name'],
        'source': {
            'authored_by': 'scripts/author_vintage_set.py',
            'issue': '#183',
            'kind': 'vintage performance set: envelope and infiltration from the '
                    'legacy tables, equipment ratings from ComStock',
            'caveat': 'modelled template values, not measurements; neither source '
                      'is an authority',
        },
        'spec': spec,
        'comstock': comstock,
        'envelope': {'opaque': opaque, 'fenestration': fenestration, 'unreadable': []},
        'loads': {'by_space_type': {name: {'infiltration': infiltration}
                                    for name in spec['space_types']}},
        'equipment': equipment,
    }


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + '\n'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('sets', nargs='*', type=Path,
                        help='set files (default: every file in docs/reference/vintage_sets)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--refresh', action='store_true', help='re-query ComStock (HBIX)')
    mode.add_argument('--check', action='store_true', help='fail if a set is stale')
    args = parser.parse_args(argv)

    legacy = json.loads(MAP.read_text(encoding='utf-8'))['envelope']['legacy']
    paths = args.sets or sorted(SETS.glob('*.json'))
    stale = []
    for path in paths:
        text = path.read_text(encoding='utf-8')
        document = json.loads(text)
        if args.refresh:
            document['comstock'] = query_comstock(document['spec'])
        rebuilt = _dump(build(document, legacy))
        if args.check:
            if rebuilt != text:
                stale.append(path)
            continue
        path.write_text(rebuilt, encoding='utf-8')
        print(f'wrote {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}')
    for path in stale:
        print(f'STALE: {path} — run python3 scripts/author_vintage_set.py {path}',
              file=sys.stderr)
    return 1 if stale else 0


if __name__ == '__main__':
    sys.exit(main())
