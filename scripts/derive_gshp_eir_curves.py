#!/usr/bin/env python3
"""Derive the ground-source plant's HeatPump:PlantLoop:EIR curves (D-117, #290).

The ground-source heat pumps are ``HeatPumpPlantLoopEIRHeating`` / ``Cooling``,
as the campus measure built them. Campus gave them FLAT curves (constant
capacity and COP). These curves are instead DERIVED from the water-to-water
equation-fit curves btap already ships for the hs14 row and its cooling
companion (``HEATPUMP_WATERTOWATER_HCAPF`` / ``HPOWERF`` / ``CCAPF`` /
``CPOWERF`` in ``curves.json``), so performance follows the ground loop.

The source model (EnergyPlus HeatPump:WaterToWater:EquationFit, Engineering
Reference; ``Tref`` = 283.15 K)::

    Q/Qref = A1 + A2*TLI/Tref + A3*TSI/Tref + A4*VL/VLref + A5*VS/VSref
    P/Pref = B1 + B2*TLI/Tref + B3*TSI/Tref + B4*VL/VLref + B5*VS/VSref

with TLI, TSI the load- and source-side INLET temperatures in KELVIN and
``Pref = Qref / COPref`` (the object's reference COP: 7.5 heating, 8.0 cooling,
the SDK defaults the equation-fit templates kept).

The target (HeatPump:PlantLoop:EIR, IDD 25.2)::

    Q = Qref * CAPFT(TLO, TSI)     P = Q * EIRFT(TLO, TSI) * EIRFPLR(PLR) / COPref

with TLO the load-side OUTLET (leaving) and TSI the source-side inlet
temperature, both in CELSIUS, as ``Curve:Biquadratic`` (x = TLO, y = TSI).

The conversion, stated so it can be checked:

1. **Flows.** The EIR object is a constant-flow device at its reference flows,
   so the equation-fit flow terms are taken at VL = VLref and VS = VSref and
   fold into the constant: ``A1 + A4 + A5``.
2. **Inlet to outlet.** The EIR curves key on the LEAVING load temperature.
   They are written at the loop's design load-side temperature difference:
   TLI = TLO - 11 K heating (``plant_loops.HEAT_PUMP_LOOP_DELTA_T``
   'low_temperature'), TLO + 6 K cooling (the chilled-water loop's 6 K).
   That is an APPROXIMATION away from design flow and full load: at part
   load the true difference is smaller, so the curve reads the inlet as
   colder (heating) or warmer (cooling) than it is, a few percent of
   capacity at most on these slopes.
3. **Units.** ``T_K / Tref = (T_C + 273.15) / 283.15``, so each equation-fit
   ratio is EXACTLY linear in Celsius: a biquadratic with no square or cross
   terms. Capacity is therefore exact (step 2 aside).
4. **Normalisation and rating.** EIR curves equal 1.0 at the reference
   point, where the reference capacity and COP apply. The reference point is
   the ISO 13256-2 ground-loop water-to-water rating (cooling 12 C load /
   25 C source entering, confirmed by the standard's preview table; heating
   40 C / 0 C, corroborated by a manufacturer catalogue rated to it), so
   TLO = 51 C / 6 C. CAPFT is divided by Q/Qref there. The reference COPs
   are NOT the equation fit's (2.91 / 4.20 there): they are the ENERGY STAR
   Geothermal Heat Pumps v3.2 closed-loop water-to-water minimums, rated to
   ISO 13256-2: COP 3.1 heating, EER 16.1 / 3.412142 = 4.718 cooling. Only
   the curve SHAPES come from the equation fit. Every number and its source
   is in ``data/provenance/gshp_eir.json``, which this script reads.
5. **EIR.** EIR = P/Q = (P/Pref) / (Q/Qref) / COPref_EF, a RATIO of two
   linear functions, which no biquadratic represents exactly. EIRFT is the
   least-squares biquadratic of that ratio, normalised at the reference
   point and CONSTRAINED to equal 1.0 there exactly, over the operating box
   (heating TLO 35-65 C x TSI -10-25 C; cooling TLO 4-15 C x TSI 0-35 C), on a
   1 K grid. Its worst and RMS relative error are recorded with the curve.
6. **Part load.** EIRFPLR is 1.0 flat: the equation-fit model has no
   part-load efficiency penalty (power scales with the delivered load), so
   1.0 keeps the derived unit the same machine. It is the same flat curve
   EnergyPlus's PlantLoopHeatPump_EIR_WaterSource example ships.

Usage::

    python3 scripts/derive_gshp_eir_curves.py --check
    python3 scripts/derive_gshp_eir_curves.py --write
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA = REPO_ROOT / 'src' / 'btap' / 'modeling' / 'hvac' / 'data'
CURVES = DATA / 'curves.json'
PROVENANCE = DATA / 'provenance' / 'gshp_eir.json'

TREF_K = 283.15
KELVIN = 273.15
#: Equation-fit reference COPs (the SDK defaults), for the fit's own COP at
#: the rating point, which the provenance records for comparison only.
COP_EF = {'heating': 7.5, 'cooling': 8.0}
#: Design load-side temperature difference, K: the loops' own.
DESIGN_DT_K = {'heating': 11.0, 'cooling': 6.0}
#: name prefix, source curves, the fit box ((TLO lo, hi), (TSI lo, hi)).
SHAPES = {
    'heating': ('GSHP-EIR-HEATING', 'HEATPUMP_WATERTOWATER_HCAPF',
                'HEATPUMP_WATERTOWATER_HPOWERF', ((35.0, 65.0), (-10.0, 25.0))),
    'cooling': ('GSHP-EIR-COOLING', 'HEATPUMP_WATERTOWATER_CCAPF',
                'HEATPUMP_WATERTOWATER_CPOWERF', ((4.0, 15.0), (0.0, 35.0))),
}


def provenance():
    return json.loads(PROVENANCE.read_text(encoding='utf-8'))


def _modes():
    """``{mode: (prefix, cap curve, power curve, dT, (TLO, TSI), box)}``,
    the rating point and its leaving temperature from the provenance."""
    points = provenance()['rating_points']
    out = {}
    for mode, (prefix, cap, pwr, box) in SHAPES.items():
        point = points[mode]
        sign = 1.0 if mode == 'heating' else -1.0
        tlo = point['load_entering_c'] + sign * DESIGN_DT_K[mode]
        if tlo != point['tlo_c']:
            raise ValueError(f'{mode}: provenance tlo_c {point["tlo_c"]} is not load entering '
                             f'{point["load_entering_c"]} {"+" if sign > 0 else "-"} '
                             f'{DESIGN_DT_K[mode]} K')
        out[mode] = (prefix, cap, pwr, DESIGN_DT_K[mode], (tlo, point['source_entering_c']), box)
    return out


MODES = _modes()
DIGITS = 10


def _coefficients(spec):
    return [spec[f'coeff_{i}'] for i in range(1, 6)]


def _equation_fit(c, tli, tsi):
    """Q/Qref or P/Pref at rated flows, temperatures in C."""
    return (c[0] + c[3] + c[4] + c[1] * (tli + KELVIN) / TREF_K
            + c[2] * (tsi + KELVIN) / TREF_K)


def _biquadratic(c, x, y):
    return c[0] + c[1] * x + c[2] * x * x + c[3] * y + c[4] * y * y + c[5] * x * y


def _solve(a, b):
    """Gaussian elimination with partial pivoting (no numpy in the venv)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                m[r] = [v - f * w for v, w in zip(m[r], m[col])]
    return [m[i][n] / m[i][i] for i in range(n)]


def derive_mode(mode, curves):
    prefix, cap_name, pow_name, dt, (tlo_r, tsi_r), ((x_lo, x_hi), (y_lo, y_hi)) = MODES[mode]
    cap = _coefficients(curves[cap_name])
    pwr = _coefficients(curves[pow_name])
    shift = -dt if mode == 'heating' else dt          # TLI = TLO + shift
    cap_r = _equation_fit(cap, tlo_r + shift, tsi_r)
    pow_r = _equation_fit(pwr, tlo_r + shift, tsi_r)

    # 3 + 4: exact capacity, normalised at the reference point
    const = cap[0] + cap[3] + cap[4] + cap[1] * (shift + KELVIN) / TREF_K + cap[2] * KELVIN / TREF_K
    capft = [const / cap_r, cap[1] / TREF_K / cap_r, 0.0, cap[2] / TREF_K / cap_r, 0.0, 0.0]

    # 5: constrained least squares for the EIR ratio
    ref = [1.0, tlo_r, tlo_r ** 2, tsi_r, tsi_r ** 2, tlo_r * tsi_r]
    points = [(float(x), float(y)) for x in range(int(x_lo), int(x_hi) + 1)
              for y in range(int(y_lo), int(y_hi) + 1)]
    rows, targets = [], []
    for x, y in points:
        ratio = (_equation_fit(pwr, x + shift, y) / _equation_fit(cap, x + shift, y)) / (pow_r / cap_r)
        basis = [1.0, x, x * x, y, y * y, x * y]
        rows.append([basis[i] - ref[i] for i in range(1, 6)])
        targets.append(ratio - 1.0)
    normal = [[sum(r[i] * r[j] for r in rows) for j in range(5)] for i in range(5)]
    rhs = [sum(r[i] * t for r, t in zip(rows, targets)) for i in range(5)]
    sol = _solve(normal, rhs)
    eirft = [1.0 - sum(ref[i + 1] * sol[i] for i in range(5)), *sol]
    errors = [abs(_biquadratic(eirft, x, y) / (t + 1.0) - 1.0)
              for (x, y), t in zip(points, targets)]

    def spec(coeffs, comment, extra=None):
        out = {'type': 'biquadratic', 'comment': comment}
        for key, value in zip(('coeff_1_constant', 'coeff_2_x', 'coeff_3_x2', 'coeff_4_y',
                               'coeff_5_y2', 'coeff_6_xy'), coeffs):
            out[key] = round(value, DIGITS) + 0.0
        out.update({'min_x': x_lo, 'max_x': x_hi, 'min_y': y_lo, 'max_y': y_hi})
        out.update(extra or {})
        return out

    source = (f'scripts/derive_gshp_eir_curves.py from {cap_name} / {pow_name} at rated flows, '
              f'TLI = TLO {"-" if shift < 0 else "+"} {dt:g} K, normalised at the ISO 13256-2 '
              f'ground-loop rating (TLO {tlo_r:g} C, TSI {tsi_r:g} C)')
    rated = provenance()['reference_cop']
    if abs(rated['cooling'] - rated['cooling_eer_btu_per_wh'] / rated['btu_per_wh']) > 1e-9:
        raise ValueError('provenance cooling COP is not its EER / 3.412142')
    cop_ref = rated[mode]
    return {
        f'{prefix}-CAPFT': spec(capft, f'D-117 ground-source {mode} capacity f(TLO, TSI), EXACT: '
                                       + source),
        f'{prefix}-EIRFT': spec(eirft, f'D-117 ground-source {mode} EIR f(TLO, TSI), least squares '
                                       'constrained to 1.0 at the reference point over the '
                                       'curve box on a 1 K grid: ' + source + '; reference_cop is '
                                       'the ENERGY STAR Geothermal v3.2 closed-loop water-to-water '
                                       'minimum (data/provenance/gshp_eir.json)', {
                                           'fit_max_relative_error': round(max(errors), 4),
                                           'fit_rms_relative_error': round(
                                               (sum(e * e for e in errors) / len(errors)) ** 0.5, 4),
                                           'reference_cop': round(cop_ref, 4),
                                           'equation_fit_cop_at_reference': round(
                                               COP_EF[mode] * cap_r / pow_r, 4)}),
    }


def plr_curve():
    return {'GSHP-EIR-FPLR': {
        'type': 'quadratic',
        'comment': ('D-117 ground-source EIR f(PLR), flat 1.0: the equation-fit source model has '
                    'no part-load efficiency penalty, so 1.0 keeps the derived unit the same '
                    'machine (as EnergyPlus PlantLoopHeatPump_EIR_WaterSource ships it).'),
        'coeff_1_constant': 1.0, 'coeff_2_x': 0.0, 'coeff_3_x2': 0.0,
        'min_x': 0.0, 'max_x': 1.0}}


def derive(curves):
    out = {}
    for mode in MODES:
        out.update(derive_mode(mode, curves))
    out.update(plr_curve())
    return out


def reference_cop(curves, mode):
    return derive(curves)[f'{MODES[mode][0]}-EIRFT']['reference_cop']


def _load():
    return json.loads(CURVES.read_text(encoding='utf-8'))


def check():
    doc = _load()
    expected = derive(doc['curves'])
    wrong = [name for name, spec in expected.items() if doc['curves'].get(name) != spec]
    if wrong:
        print(f'curves.json does not hold the derived {wrong}; run --write')
        return 1
    print(f'curves.json holds the {len(expected)} derived curves')
    return 0


def write():
    doc = _load()
    doc['curves'].update(derive(doc['curves']))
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
    sys.exit(main())
