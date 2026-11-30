#!/usr/bin/env python3
"""Derive the catalogue's generic cold-climate heat-pump HEATING performance (#257).

Two stages, kept apart on purpose:

1. ``aggregate(csv_path)`` reads a download of the EPA "ENERGY STAR Certified
   Heat Pumps" dataset (data.energystar.gov ``83eb-xbyy``, EPA Data License:
   public domain) and returns AGGREGATES only: counts and quantiles of three
   ratios. Product rows are never written anywhere; the CSV is not committed.

2. ``derive(aggregates, method)`` turns those aggregates, plus the published
   variable-speed ratios of RESNET HERS Addendum 82 as implemented in
   OpenStudio-HPXML (BSD-3-Clause), into a three-speed
   ``Coil:Heating:DX:VariableSpeed`` description: per-speed capacity ratio,
   rated COP and the two biquadratic temperature modifiers.

Both inputs of stage 2 are recorded in
``src/btap/modeling/hvac/data/provenance/ccashp_heating.json``, so the
committed speed table and curves can be RE-DERIVED offline from it and are
checked to be exactly that (``--check``; the unit tests do the same).

Usage::

    python3 scripts/derive_ccashp_heating.py --check
    python3 scripts/derive_ccashp_heating.py --write
    python3 -I scripts/derive_ccashp_heating.py --aggregate /path/to/rows.csv

Physics, in brief (the provenance file carries the full account):

* The TOP speed is the speed ENERGY STAR rates: its 47 F point is the nominal
  H1N capacity, "the maximum speed that the system controls would operate at
  47 F", and its 5 F point is the H42 maximum-capacity test. So the top
  speed's capacity modifier passes exactly through the dataset's median
  Q5/Q47, and its EIR modifier through 47 F COP / median COP at 5 F.
* Addendum 82's ratios supply what EPA does not publish: COP at 17 and 47 F
  (from COP at 5 F along its full/max EIR chain), minimum-speed capacity and
  EIR relative to full speed at 47/17/5 F, and the slopes that carry capacity
  and EIR from 5 F down to the compressor lockout.
* The middle speed is the mean of minimum and full capacity and of their
  input POWER at each temperature: a discretisation of a continuously
  variable compressor, not a third measured point.
* Each modifier is ``1 + b*dT + c*dT**2`` in outdoor dry-bulb (dT from
  8.33 C), equal to 1 at the 47 F rating point and EXACT at 5 F (the
  cold-climate test point), least-squares at 17 F and the lockout. It has no
  indoor (entering-air) term: on a DOAS the entering air IS outdoor air, so a
  residential indoor-temperature slope would be extrapolated to -25 C.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'src/btap/modeling/hvac/data'
PROVENANCE = DATA / 'provenance/ccashp_heating.json'
SPEEDS = DATA / 'ccashp_heating.json'
CURVES = DATA / 'curves.json'

#: the dataset's own column names (EPA, 2026-11-30)
C47 = 'Heating Capacity at 47°F (Btu/h)'
C17 = 'Heating Capacity at 17°F (Btu/h)'
C5 = 'Heating Capacity at 5°F (Btu/h)'
COP5 = 'COP at 5°F'
HSPF2 = 'HSPF2 (Btu/Wh)'

#: the population: cold-climate, continuously variable, DUCTED (split and
#: single-package; the catalogue's ccASHP coil sits in a ducted DOAS).
FILTER = {
    'Cold Climate': ['Yes'],
    'Compressor Staging': ['Continuously variable'],
    'Product Type': ['HP - Split System', 'HP - Single Package'],
}
#: one AHRI-matched indoor/outdoor combination per row: the same outdoor unit
#: appears with many indoor coils, so rows are deduplicated on the outdoor unit
#: AND its rated values, giving one record per distinct rated performance.
DEDUPE_ON = ['Outdoor Unit Brand Name', 'Outdoor Unit Model Number', C47, C17, C5, COP5, HSPF2]
QUANTILES = (0.10, 0.25, 0.50, 0.75, 0.90)


def f_to_c(f):
    return (f - 32.0) * 5.0 / 9.0


def _quantile(values, p):
    """Linear-interpolation quantile (the 'inclusive' definition)."""
    v = sorted(values)
    k = (len(v) - 1) * p
    i = int(k)
    j = min(i + 1, len(v) - 1)
    return v[i] + (v[j] - v[i]) * (k - i)


def _number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def aggregate(csv_path):
    """Aggregates of the filtered, deduplicated population. Nothing
    product-identifying is returned."""
    with open(csv_path, encoding='utf-8', newline='') as handle:
        rows = list(csv.DictReader(handle))
    selected = [r for r in rows if all(r.get(k) in v for k, v in FILTER.items())]
    unique = {}
    for r in selected:
        values = [_number(r[k]) for k in (C47, C17, C5, COP5, HSPF2)]
        if None in values:
            continue
        key = tuple(r[k].strip().upper() for k in DEDUPE_ON)
        c47, c17, c5, cop5, hspf2 = values
        unique[key] = {'q17_over_q47': c17 / c47, 'q5_over_q47': c5 / c47,
                       'cop_5f': cop5, 'hspf2': hspf2, 'capacity_47f_btu_h': c47}
    records = list(unique.values())
    stats = {}
    for name in ('q17_over_q47', 'q5_over_q47', 'cop_5f', 'hspf2', 'capacity_47f_btu_h'):
        column = [r[name] for r in records]
        stats[name] = {f'p{round(p * 100):02d}': round(_quantile(column, p), 4) for p in QUANTILES}
    return {'dataset_rows': len(rows), 'rows_after_filter': len(selected),
            'distinct_rated_performances': len(records), 'quantiles': stats}


def _speed_points(anchor, m):
    """(capacity, COP) at 47/17/5 F and the lockout, per speed, relative to
    full-speed capacity at 47 F = 1."""
    q17, q5, cop5 = anchor['q17_over_q47'], anchor['q5_over_q47'], anchor['cop_5f']
    span = 5.0 - m['lockout_f']
    # full (= top) speed: EPA at 47/17/5 F; Addendum 82 EIR chain for COP
    # 17 F and 47 F; Addendum 82 slopes below 5 F.
    cop17 = cop5 * m['eirm5max'] / m['eirr17full']
    cop47 = cop17 * m['eirm17full']
    full_q = [1.0, q17, q5, q5 / (1.0 - m['qmslopeLCTmax'] * span)]
    full_c = [cop47, cop17, cop5, cop5 * (1.0 - m['eirmslopeLCTmax'] * span)]
    # minimum speed, relative to full speed at each rated temperature
    rq = [m['qr47min'] / m['qr47full'], m['qr17min'] / m['qr17full'], m['qr5min'] / m['qr5full']]
    rc = [m['eirr47full'] / m['eirr47min'], m['eirr17full'] / m['eirr17min'],
          m['eirr5full'] / m['eirr5min']]
    min_q = [full_q[i] * rq[i] for i in range(3)]
    min_q.append(min_q[2] / (1.0 - m['qmslopeLCTmin'] * span))
    min_c = [full_c[i] * rc[i] for i in range(3)]
    min_c.append(min_c[2] * (1.0 - m['eirmslopeLCTmin'] * span))
    # middle speed: mean capacity and mean input power of the two
    mid_q = [(a + b) / 2.0 for a, b in zip(min_q, full_q, strict=True)]
    mid_c = [q / ((a / ca + b / cb) / 2.0)
             for q, a, b, ca, cb in zip(mid_q, min_q, full_q, min_c, full_c, strict=True)]
    return [('min', min_q, min_c), ('mid', mid_q, mid_c), ('full', full_q, full_c)]


def _fit(d, y):
    """``1 + b*d + c*d**2`` through (0, 1) and EXACTLY through the 5 F point
    (index 2), least squares on the other two. Returns (b, c)."""
    d5, y5 = d[2], y[2]
    s = (y5 - 1.0) / d5
    others = (1, 3)
    a = [d[i] * d[i] - d5 * d[i] for i in others]
    r0 = [1.0 + s * d[i] - y[i] for i in others]
    c = -sum(ai * ri for ai, ri in zip(a, r0, strict=True)) / sum(ai * ai for ai in a)
    return s - c * d5, c


def _biquadratic(b, c, t_rated, t_low, comment):
    """The fitted modifier in the (indoor x, outdoor y) form EnergyPlus reads,
    re-centred from dT to outdoor dry-bulb, with no indoor dependence."""
    return {
        'type': 'biquadratic',
        'comment': comment,
        'coeff_1_constant': round(1.0 - b * t_rated + c * t_rated * t_rated, 10),
        'coeff_2_x': 0.0,
        'coeff_3_x2': 0.0,
        'coeff_4_y': round(b - 2.0 * c * t_rated, 10),
        'coeff_5_y2': round(c, 10),
        'coeff_6_xy': 0.0,
        'min_x': -30.0,
        'max_x': 30.0,
        # no extrapolation past the data: E+ holds the value at the bounds
        'min_y': round(t_low, 4),
        'max_y': round(t_rated, 4),
    }


def derive(provenance):
    """The speed table and curves, from the recorded aggregates and method."""
    anchor = provenance['anchors']
    m = provenance['method']['constants']
    temps_f = [47.0, 17.0, 5.0, m['lockout_f']]
    temps_c = [f_to_c(t) for t in temps_f]
    d = [t - temps_c[0] for t in temps_c]
    speeds, curves, points = [], {}, {}
    for index, (name, q, cop) in enumerate(_speed_points(anchor, m), start=1):
        cap_mod = [x / q[0] for x in q]
        eir_mod = [cop[0] / x for x in cop]
        cap_name = f'CCASHP-HEAT-CAPFT-SPD{index}'
        eir_name = f'CCASHP-HEAT-EIRFT-SPD{index}'
        note = (f'#257 generic cold-climate heat pump, {name} speed: '
                'scripts/derive_ccashp_heating.py from data/provenance/ccashp_heating.json')
        curves[cap_name] = _biquadratic(*_fit(d, cap_mod), temps_c[0], temps_c[-1], note)
        curves[eir_name] = _biquadratic(*_fit(d, eir_mod), temps_c[0], temps_c[-1], note)
        speeds.append({'speed': name,
                       'capacity_ratio': round(q[0], 6),
                       'gross_rated_heating_cop': round(cop[0], 4),
                       'capacity_curve': cap_name,
                       'eir_curve': eir_name})
        points[name] = {'capacity': [round(x, 4) for x in q], 'cop': [round(x, 4) for x in cop]}
    table = {
        'comment': ('#257: the cold-climate air-source heat pump heating coil '
                    '(Coil:Heating:DX:VariableSpeed) the catalogue builds for air_eqpt '
                    "'ccashp'. GENERATED by scripts/derive_ccashp_heating.py --write from "
                    'data/provenance/ccashp_heating.json; do not hand-edit. Speeds are '
                    'listed low to high; capacity_ratio is relative to the top speed, '
                    'which is the nominal speed level.'),
        'compressor_lockout_c': round(f_to_c(m['lockout_f']), 4),
        'nominal_speed_level': len(speeds),
        'speeds': speeds,
    }
    return table, curves, points


def _evaluate(spec, outdoor_c):
    y = min(max(outdoor_c, spec['min_y']), spec['max_y'])
    return spec['coeff_1_constant'] + spec['coeff_4_y'] * y + spec['coeff_5_y2'] * y * y


def _load():
    provenance = json.loads(PROVENANCE.read_text(encoding='utf-8'))
    table = json.loads(SPEEDS.read_text(encoding='utf-8'))
    curves = json.loads(CURVES.read_text(encoding='utf-8'))
    return provenance, table, curves


def check():
    """Problems, as strings: empty when the committed files are exactly the
    derivation of the committed provenance."""
    provenance, table, curves = _load()
    want_table, want_curves, _ = derive(provenance)
    problems = []
    if table != want_table:
        problems.append(f'{SPEEDS.relative_to(ROOT)} is not the derivation of the provenance')
    for name, spec in want_curves.items():
        if curves['curves'].get(name) != spec:
            problems.append(f'curves.json {name} is not the derivation of the provenance')
    stale = sorted(n for n in curves['curves']
                   if n.startswith('CCASHP-HEAT-') and n not in want_curves)
    problems.extend(f'curves.json {n} is derived from nothing' for n in stale)
    return problems


def write():
    provenance = json.loads(PROVENANCE.read_text(encoding='utf-8'))
    curves = json.loads(CURVES.read_text(encoding='utf-8'))
    table, new_curves, _ = derive(provenance)
    SPEEDS.write_text(json.dumps(table, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    kept = {n: s for n, s in curves['curves'].items() if not n.startswith('CCASHP-HEAT-')}
    kept.update(new_curves)
    curves['curves'] = kept
    CURVES.write_text(json.dumps(curves, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--check', action='store_true')
    group.add_argument('--write', action='store_true')
    group.add_argument('--aggregate', metavar='CSV')
    group.add_argument('--table', action='store_true',
                       help='print the per-speed points and the fitted values at them')
    args = parser.parse_args(argv)
    if args.aggregate:
        print(json.dumps(aggregate(args.aggregate), indent=2))
        return 0
    if args.write:
        write()
        return 0
    if args.table:
        provenance, _, _ = _load()
        _, curves, points = derive(provenance)
        temps = [47.0, 17.0, 5.0, provenance['method']['constants']['lockout_f']]
        for index, (name, p) in enumerate(points.items(), start=1):
            cap = curves[f'CCASHP-HEAT-CAPFT-SPD{index}']
            eir = curves[f'CCASHP-HEAT-EIRFT-SPD{index}']
            fitted_cap = [round(_evaluate(cap, f_to_c(t)) * p['capacity'][0], 4) for t in temps]
            fitted_cop = [round(p['cop'][0] / _evaluate(eir, f_to_c(t)), 4) for t in temps]
            print(f'{name}: temps F {temps}\n  capacity {p["capacity"]} fitted {fitted_cap}'
                  f'\n  COP      {p["cop"]} fitted {fitted_cop}')
        return 0
    problems = check()
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
