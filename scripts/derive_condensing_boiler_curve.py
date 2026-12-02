#!/usr/bin/env python3
"""Derive the condensing gas boiler's efficiency curve (D-120, #291).

The ``hw-gas-boiler-condensing`` plant's boilers are ``Boiler:HotWater``
objects whose efficiency follows BOTH part-load ratio and the entering
(return) water temperature, which is the whole reason a condensing boiler
saves energy on a low-temperature loop.

The source is NECB 2025 Division B Table 8.4.6.2, row Condensing, the Code's
own part-load model for a condensing boiler and 8.4.3.8.(2)'s fallback for a
proposed boiler without manufacturer curves::

    FHeatPLC = a + b*x + c*x^2 + d*T + e*T^2 + f*x*T

with x the part-load ratio and T the return-water temperature in FAHRENHEIT.
FHeatPLC is the fraction of full-load fuel input, and the row is normalised
at full load and 80 F (FHeatPLC = 0.99993 there), the inlet temperature of
the DOE thermal-efficiency test (10 CFR 431 Subpart E Appendix A).

The target (EnergyPlus ``Boiler:HotWater``)::

    fuel = load / (nominal thermal efficiency * curve(PLR, T_entering_C))

so the curve is the part-load efficiency ratio ``PLF = x / FHeatPLC(x, T)``,
the conversion the NECB reference already applies to the PLR-only rows
(D-89). A ratio of polynomials is no EnergyPlus polynomial, so it is written
as a two-variable ``Table:Lookup`` (PLR first, then entering-water temperature
in CELSIUS, the order EnergyPlus evaluates a boiler curve in), with the
outputs listed PLR-major (the last variable varying fastest) and evaluated
exactly at the nodes. The Code gives the row no bounds; the box is PLR 0.2-1.0
(the ENERGY STAR 5:1 turndown) by 80-180 F (the DOE test's inlet and outlet),
held at its edges outside. Every number and its source is in
``data/provenance/condensing_boiler.json``, which this script reads.

Usage::

    python3 scripts/derive_condensing_boiler_curve.py --check
    python3 scripts/derive_condensing_boiler_curve.py --write
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA = REPO_ROOT / 'src' / 'btap' / 'modeling' / 'hvac' / 'data'
CURVES = DATA / 'curves.json'
PROVENANCE = DATA / 'provenance' / 'condensing_boiler.json'
#: The codes layer's copy of the same table row, cross-checked (a script may
#: read across packages; the runtime never does).
EDITION_DATA = (REPO_ROOT / 'src' / 'btap' / 'codes' / 'necb' / 'data' / 'necb2025'
                / 'efficiencies.json')

NAME = 'BOILER-CONDENSING-PLF-FPLR-TRETURN'
DIGITS = 6


def provenance():
    return json.loads(PROVENANCE.read_text(encoding='utf-8'))


def coefficients():
    """The Table 8.4.6.2 Condensing row, refused unless the provenance and the
    edition data the codes layer ships agree."""
    stated = provenance()['part_load']['coefficients']
    edition = json.loads(EDITION_DATA.read_text(encoding='utf-8'))
    row = next(r for r in edition['part_load_fheatplc']
               if r['equipment'] == 'boiler' and r['class'] == 'condensing')
    if row['table'] != '8.4.6.2' or row['coefficients'] != stated:
        raise ValueError(f'provenance coefficients {stated} are not the NECB 2025 edition '
                         f"data's Table 8.4.6.2 Condensing row {row['coefficients']}")
    return stated


def fheatplc(c, x, t_f):
    return c[0] + c[1] * x + c[2] * x * x + c[3] * t_f + c[4] * t_f * t_f + c[5] * x * t_f


def to_celsius(t_f):
    return (t_f - 32.0) / 1.8


def derive():
    prov = provenance()
    c = coefficients()
    domain = prov['part_load']['domain']
    plrs, temps_f = domain['plr'], domain['return_f']
    turndown = prov['rating']['turndown_ratio']
    if plrs[0] != round(1.0 / turndown, 9):
        raise ValueError(f'the lowest PLR {plrs[0]} is not the 1/{turndown:g} turndown')
    test = prov['test_procedure']
    if (temps_f[0], temps_f[-1]) != (test['inlet_f'], test['outlet_f']):
        raise ValueError('the temperature box is not the DOE test inlet to outlet')
    outputs = [round(x / fheatplc(c, x, t), DIGITS) + 0.0 for x in plrs for t in temps_f]
    return {NAME: {
        'type': 'table_lookup',
        'comment': ('D-120 condensing gas boiler: part-load efficiency ratio PLF = x / '
                    'FHeatPLC(x, T) from NECB 2025 Table 8.4.6.2 Condensing (T = return water, F), '
                    'normalised at full load and the 80 F DOE test inlet; PLR 0.2-1.0 (ENERGY '
                    'STAR 5:1 turndown) by 80-180 F entering water, held at the edges. '
                    'scripts/derive_condensing_boiler_curve.py, '
                    'data/provenance/condensing_boiler.json'),
        'independent_variables': [
            {'name': 'PLR', 'unit_type': 'Dimensionless', 'values': list(plrs),
             'interpolation': 'Linear', 'extrapolation': 'Constant'},
            {'name': 'Entering Water Temperature', 'unit_type': 'Temperature',
             'values': [round(to_celsius(t), DIGITS) + 0.0 for t in temps_f],
             'interpolation': 'Linear', 'extrapolation': 'Constant'},
        ],
        'output_values': outputs,
        'output_unit_type': 'Dimensionless',
        'rated_thermal_efficiency': prov['rating']['thermal_efficiency'],
    }}


def _load():
    return json.loads(CURVES.read_text(encoding='utf-8'))


def check():
    doc = _load()
    expected = derive()
    wrong = [name for name, spec in expected.items() if doc['curves'].get(name) != spec]
    if wrong:
        print(f'curves.json does not hold the derived {wrong}; run --write')
        return 1
    print(f'curves.json holds the {len(expected)} derived curve')
    return 0


def write():
    doc = _load()
    doc['curves'].update(derive())
    CURVES.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'wrote {CURVES.relative_to(REPO_ROOT)}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--check', action='store_true')
    group.add_argument('--write', action='store_true')
    args = parser.parse_args(argv)
    if args.write:
        write()
        return 0
    return check()


if __name__ == '__main__':
    raise SystemExit(main())
