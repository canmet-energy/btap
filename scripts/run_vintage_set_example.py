#!/usr/bin/env python3
"""Run a worked vintage set on an archetype: baseline against vintage (#183).

Builds the `btap.stock` README office (two-storey L, 2000 m2, NECB office
space type, loads and lighting) with 30% window-to-wall ratio and one
`psz-gas-perzone` system per zone, then simulates it twice with the same
weather, ONE RUN AT A TIME:

- BASELINE: as built, at the catalogue's ratings and the seed constructions;
- VINTAGE: the same model after `btap.stock.build_from_recipe(set)`.

It prints the reader's account (applied / skipped / refused) and the annual
site energy of both, by fuel and end use. Needs the SDK and EnergyPlus.

    python3 scripts/run_vintage_set_example.py \\
        docs/reference/vintage_sets/medium_office_1970s_toronto.json --out /tmp/vset
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEATHER = ROOT / 'tests' / 'fixtures' / 'weather'
EPW = WEATHER / 'CAN_ON_Toronto.Intl.AP.716240_CWEC2020.epw'
SPACE_TYPE = ['Space Function', 'Office enclosed > 25 m2']
SYSTEM = 'psz-gas-perzone'
WWR = 0.3


def build_target():
    """The archetype both runs start from; deterministic, no weather."""
    from btap import modeling
    from btap.codes.necb import lighting, loads

    model = modeling.create(shape='l', length=40.0, width=30.0, storeys=2)
    loads.assign_space_types(model, {s.nameString(): SPACE_TYPE for s in model.getSpaces()},
                             code='necb2020')
    modeling.apply_wwr(model, WWR)
    modeling.seed_constructions(model)
    loads.apply_loads(model, code='necb2020')
    lighting.apply_lights(model, code='necb2020')
    modeling.build_system(model, SYSTEM, list(model.getThermalZones()))
    return model


def apply_set(model, recipe, audit=None):
    from btap import stock

    return stock.build_from_recipe(recipe, model, audit=audit)


def _simulate(model, run_dir):
    from btap import simulation

    result = simulation.run(model, run_dir=str(run_dir),
                            weather={'epw': str(EPW), 'ddy': str(EPW.with_suffix('.ddy'))})
    return {'clean': result.clean, 'energy': result.energy,
            'unmet_hours': result.unmet_hours}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('set', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    recipe = json.loads(args.set.read_text(encoding='utf-8'))

    baseline = build_target()
    vintage = build_target()
    account = apply_set(vintage, recipe)

    results = {'set': str(args.set), 'archetype': {
        'shape': 'l 40x30 m, 2 storeys', 'wwr': WWR, 'system': SYSTEM,
        'space_type': ' '.join(SPACE_TYPE), 'weather': EPW.name},
        'account': account}
    results['baseline'] = _simulate(baseline, args.out / 'baseline')
    results['vintage'] = _simulate(vintage, args.out / 'vintage')
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'results.json').write_text(
        json.dumps(results, indent=2, sort_keys=True, default=str), encoding='utf-8')
    print(json.dumps(results, indent=2, sort_keys=True, default=str))
    return 0 if results['baseline']['clean'] and results['vintage']['clean'] else 1


if __name__ == '__main__':
    sys.path.insert(0, str(ROOT / 'src'))
    sys.exit(main())
