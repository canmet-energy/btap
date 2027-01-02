"""Equipment, plant and sizing sections of a recipe.

Covers osruby's `ecm_fans`, `ecm_pumps`, `ecm_dhw`, `ecm_hotwater_boilers`,
`ecm_cooling_cop`, `ecm_sizing` and `ecm_exhaust_fans`, and campus's three
motor/fan efficiency measures and `upgrade_dhw_plant`; and, from `RATED`, the
heating, staged-coil and heat-pump ratings a vintage set needs (#183).

Grouped BY CLASS rather than by object, per phylroy's constraint: forty fans
in a building are one `fan_total_eff` in a recipe, not forty. The spread is
reported so a reader can see when that single number is a poor summary.
"""

from __future__ import annotations

import math

from btap._compat import opt, sorted_by_name
from btap.modeling.hvac.efficiency import fan_design_flow, fan_pressure_rise

SPREAD_WARNING_RATIO = 1.5


def _num(value):
    if value is None:
        return None
    if hasattr(value, 'is_initialized'):
        value = opt(value)
        if value is None:
            return None
    return float(value)


def _weighted_aggregate(pairs, label, weight_name):
    """A WEIGHTED mean of `(value, weight)` pairs, with its provenance.

    phylroy, 2026-11-06: **weighted averages are the way** — and the envelope
    section has always known it, aggregating U by AREA because the effective U
    of an assembly set is sum(U*A)/sum(A). This brings the equipment section
    into line.

    MEASURED, and the reason this exists (#202): fan power is P x Q, so an
    UNWEIGHTED mean of pressure is wrong whenever flows differ. On
    `Office_pre-1960` the seven exhaust fans are one 658.2 Pa fan moving
    6.8 m3/s and six 100 Pa fans moving at most 1.12 — the big one is 88% of
    the class's fan power. Unweighted mean 179.74 Pa; FLOW-WEIGHTED 403.39.
    Applying the unweighted value cost 172 GJ/yr and made the round trip
    WORSE than the global average it replaced (-6.49% against -5.23%).

    When any member lacks a weight — an autosized fan has no authored flow —
    this falls back to the UNWEIGHTED mean and says so in the provenance,
    because weighting by an invented number is worse than declining to weight.
    """
    present = [(v, w) for v, w in pairs if v is not None]
    if not present:
        return None

    weights = [w for _v, w in present]
    unweighable = [w for w in weights if w is None or w <= 0]
    values = [v for v, _w in present]

    if unweighable:
        out = _aggregate(values, label)
        if out is not None:
            out['from']['weighting'] = (
                f'UNWEIGHTED — {len(unweighable)} of {len(present)} carry no '
                f'{weight_name}, so an unweighted mean was used. Fan power is '
                'flow-weighted, so this value understates it.')
        return out

    total = sum(weights)
    mean = sum(v * w for v, w in present) / total
    lo, hi = min(values), max(values)
    out = {'value': round(mean, 6),
           'from': {'objects': len(present), 'min': round(lo, 6),
                    'max': round(hi, 6),
                    'weighting': f'weighted by {weight_name}',
                    f'total_{weight_name}': round(total, 6)}}
    if lo:
        ratio = hi / lo
        out['from']['spread_ratio'] = round(ratio, 2)
        if ratio > SPREAD_WARNING_RATIO:
            out['from']['spread_warning'] = (
                f'{len(present)} {label} span {round(ratio, 2)}x; the '
                f'{weight_name}-weighted mean preserves the aggregate they '
                'drive, but no single value reproduces each object')
    return out


def _aggregate(values, label):
    present = [v for v in values if v is not None]
    if not present:
        return None
    mean = sum(present) / len(present)
    lo, hi = min(present), max(present)
    out = {'value': round(mean, 6),
           'from': {'objects': len(present), 'min': round(lo, 6),
                    'max': round(hi, 6)}}
    if lo:
        ratio = hi / lo
        out['from']['spread_ratio'] = round(ratio, 2)
        if ratio > SPREAD_WARNING_RATIO:
            out['from']['spread_warning'] = (
                f'{len(present)} {label} span {round(ratio, 2)}x, so one '
                'value is a lossy summary')
    return out


def _weighted_harmonic(rows, label, weight_name, note, missing_key,
                       fallback_note):
    values, weights, missing, problems = [], [], [], []
    for name, value, weight, error in rows:
        if error:
            problems.append(f'{name}: {error}')
            continue
        if isinstance(value, bool) or value is None:
            problems.append(f'{name}: {label} must be finite and positive')
            continue
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            problems.append(f'{name}: {label} must be finite and positive')
            continue
        if not math.isfinite(value) or value <= 0:
            problems.append(f'{name}: {label} must be finite and positive')
            continue
        values.append(value)
        if weight is None:
            missing.append(name)
        elif (isinstance(weight, bool) or not math.isfinite(weight)
              or weight <= 0):
            problems.append(
                f'{name}: {weight_name} must be finite and positive')
        else:
            weights.append(weight)
    if problems or not values:
        return None, problems

    lo, hi = min(values), max(values)
    provenance = {
        'objects': len(values),
        'min': round(lo, 6) or lo,
        'max': round(hi, 6) or hi,
        'note': note,
    }
    if missing:
        mean = hi * (math.fsum(value / hi for value in values) / len(values))
        provenance['weighting'] = (
            f'UNWEIGHTED — {len(missing)} of {len(values)} carry no '
            f'{weight_name}; existing arithmetic mean used. {fallback_note}')
        provenance[missing_key] = missing
    else:
        scale = max(weights)
        normalized = [weight / scale for weight in weights]
        total_weight = math.fsum(normalized)
        denominator = math.fsum(
            weight * (lo / value)
            for weight, value in zip(normalized, values)) / total_weight
        if denominator <= 0:
            return None, [f'{weight_name}/{label} reduction is unrepresentable']
        mean = lo / denominator
        provenance['weighting'] = f'harmonic mean weighted by {weight_name}'
        total_weight_value = scale * total_weight
        if math.isfinite(total_weight_value):
            provenance[f'total_{weight_name}'] = (
                round(total_weight_value, 6) or total_weight_value)
        else:
            provenance['weight_total_note'] = (
                f'Total {weight_name} exceeds the finite JSON numeric range.')
    if not math.isfinite(mean) or mean <= 0:
        return None, [f'{weight_name}/{label} reduction is unrepresentable']
    ratio = hi / lo
    if ratio > SPREAD_WARNING_RATIO:
        if math.isfinite(ratio):
            provenance['spread_ratio'] = round(ratio, 2)
        provenance['spread_warning'] = (
            f'{len(values)} {label} span '
            f'{round(ratio, 2) if math.isfinite(ratio) else "more than finite"}x; '
            'one value is a lossy summary')
    return {'value': round(mean, 6) or mean, 'from': provenance}, []


def _capacity_weighted_harmonic(rows, label, capacity_name):
    return _weighted_harmonic(
        rows, label, capacity_name,
        'Rated-capacity shares are not annual cooling dispatch; one COP '
        'cannot reproduce each coil.',
        'missing_capacity_objects',
        'This does not preserve nominal electrical input.')


def _fans(model):
    """Fan total and motor efficiency, by class.

    `FanZoneExhaust` has no motor-efficiency field and `FanComponentModel` has
    neither scalar — both measured in #192's cluster 1 — so each class is read
    for what it actually carries rather than through a duck-typed getattr
    that would silently report nothing.
    """
    classes = (
        ('FanConstantVolume', model.getFanConstantVolumes, True),
        ('FanVariableVolume', model.getFanVariableVolumes, True),
        ('FanOnOff', model.getFanOnOffs, True),
        ('FanSystemModel', model.getFanSystemModels, True),
        ('FanZoneExhaust', model.getFanZoneExhausts, False),
    )
    out, counts = {}, {}
    totals, motors = [], []
    pressure_by_class = {}
    not_mapped = []
    for name, getter, has_motor in classes:
        fans = sorted_by_name(getter())
        if not fans:
            continue
        counts[name] = len(fans)
        pressure_pairs = []
        for fan in fans:
            fan_name = fan.nameString()
            try:
                total_efficiency = _num(fan.fanTotalEfficiency())
                total_error = None
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    OverflowError):
                total_efficiency = None
                total_error = 'fan total efficiency is unreadable'
            try:
                flow = fan_design_flow(fan)
                pressure = fan_pressure_rise(fan)
                if (not math.isfinite(pressure) or pressure < 0
                        or (flow is not None
                            and (not math.isfinite(flow) or flow < 0))):
                    air_power = None
                    weight_error = 'design flow and pressure must be finite and nonnegative'
                else:
                    pressure_pairs.append((pressure, flow))
                    air_power = None if flow is None else flow * pressure
                    weight_error = None
                if name == 'FanSystemModel' and (
                        not fan.isDesignElectricPowerConsumptionAutosized()
                        or fan.designPowerSizingMethod() != 'TotalEfficiencyAndPressure'):
                    air_power = None
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    OverflowError):
                flow, pressure, air_power = None, None, None
                weight_error = 'design air power is unreadable'
            totals.append((fan_name, total_efficiency, air_power,
                           total_error or weight_error))
            if has_motor:
                try:
                    motor_efficiency = _num(fan.motorEfficiency())
                    motor_error = None
                except (AttributeError, RuntimeError, TypeError, ValueError,
                        OverflowError):
                    motor_efficiency = None
                    motor_error = 'fan motor efficiency is unreadable'
                shaft_power = None
                if air_power is not None:
                    if (total_efficiency is None or not math.isfinite(total_efficiency)
                            or total_efficiency <= 0):
                        motor_error = motor_error or 'fan total efficiency is invalid'
                    elif motor_efficiency is not None:
                        shaft_power = air_power * (motor_efficiency / total_efficiency)
                motors.append((fan_name, motor_efficiency, shaft_power,
                               motor_error or weight_error))
        # Pressure rise is aggregated PER CLASS, not globally, and that is the
        # whole point. Read via the per-class accessor because `FanSystemModel`
        # spells it `designPressureRise`, so a duck-typed `pressureRise` would
        # skip it silently.
        #
        # MEASURED (#202, round trip against the repaired source archetype):
        # a GLOBAL average loses 138 GJ/yr, 62% of the remaining -5.23% gap.
        # `Office_pre-1960` carries 27 fans spanning 100-658 Pa with its
        # constant-volume SUPPLY fans at 500 Pa; the global mean is 278.1, so
        # rebuilt supply fans dropped 500 -> 278 while unit-heater fans rose
        # 100 -> 278. Fan power is FLOW-WEIGHTED and the supply fans move by
        # far the most air, so an unweighted average of pressure does not
        # preserve fan energy. One value per CLASS keeps the recipe's declared
        # design — one value per class of thing, not forty — while preserving
        # the distinction that carries the energy.
        if len(pressure_pairs) == len(fans):
            pressure_by_class[name] = pressure_pairs

    detailed = model.getFanComponentModels()
    if detailed:
        counts['FanComponentModel'] = len(detailed)

    total, problems = _weighted_harmonic(
        totals, 'fan total efficiency', 'air_power_w',
        'Air-power shares are not annual fan dispatch; one efficiency cannot '
        'reproduce each fan.',
        'missing_weight_objects',
        'This does not preserve fan input power.')
    if total is not None:
        out['fan_total_eff'] = total
    if problems:
        not_mapped.append({'field': 'fan_total_eff', 'why': '; '.join(problems)})
    motor, problems = _weighted_harmonic(
        motors, 'fan motor efficiency', 'shaft_power_w',
        'Shaft-power shares are not annual fan dispatch; one efficiency cannot '
        'reproduce each motor.',
        'missing_weight_objects',
        'This does not preserve motor input power.')
    if motor is not None:
        out['fan_motor_eff'] = motor
    if problems:
        not_mapped.append({'field': 'fan_motor_eff', 'why': '; '.join(problems)})
    pressures = {}
    for name, pairs in pressure_by_class.items():
        aggregate = _weighted_aggregate(
            pairs, f'{name} pressure rise', 'design_flow_m3_s')
        if aggregate is not None:
            pressures[name] = aggregate
    if pressures:
        out['fan_pressure_rise_pa_by_class'] = pressures
    if not_mapped:
        out['not_mapped'] = not_mapped
    if not out:
        return None
    out['from'] = {'by_class': counts}
    if detailed:
        out['from']['note'] = (
            f'{len(detailed)} FanComponentModel fan(s) carry no scalar '
            'efficiency — their performance is in curves and is NOT included '
            'in these values')
    return out


def _pumps(model):
    classes = (('PumpConstantSpeed', model.getPumpConstantSpeeds),
               ('PumpVariableSpeed', model.getPumpVariableSpeeds),
               ('HeaderedPumpsConstantSpeed',
                model.getHeaderedPumpsConstantSpeeds),
               ('HeaderedPumpsVariableSpeed',
                model.getHeaderedPumpsVariableSpeeds))
    rows, counts, speed_types = [], {}, []
    for name, getter in classes:
        pumps = sorted_by_name(getter())
        if not pumps:
            continue
        counts[name] = len(pumps)
        speed_types.append('variable' if 'Variable' in name else 'constant')
        for pump in pumps:
            pump_name = pump.nameString()
            try:
                efficiency = _num(pump.motorEfficiency())
                error = None
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    OverflowError):
                efficiency = None
                error = 'pump motor efficiency is unreadable'
            try:
                raw_power = pump.ratedPowerConsumption()
                if isinstance(raw_power, bool):
                    raise ValueError('boolean pump power')
                power = _num(raw_power)
                shaft_power = (None if power is None or efficiency is None
                               else power * efficiency)
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    OverflowError):
                shaft_power = None
                error = error or 'rated electrical power is unreadable'
            rows.append((pump_name, efficiency, shaft_power, error))

    aggregate, problems = _weighted_harmonic(
        rows, 'pump motor efficiency', 'shaft_power_w',
        'Authored shaft-power shares are not annual pump dispatch; one '
        'efficiency cannot reproduce each pump.',
        'missing_power_objects',
        'This does not preserve nominal pump input power.')
    if not counts:
        return None
    out = {'pump_speed_type': sorted(set(speed_types)),
           'from': {'by_class': counts}}
    if aggregate is not None:
        out['pump_motor_eff'] = aggregate
    if problems:
        out['not_mapped'] = [{'field': 'pump_motor_eff',
                              'why': '; '.join(problems)}]
    return out


def _water_heaters(model):
    """SHW plant: thermal efficiency, fuel, and the mixed-tank UA.

    Only a `WaterHeaterMixed` carries the on/off-cycle ambient-loss pair; a
    `WaterHeaterStratified` parameterises loss differently (flue versus skin,
    skin per unit area), so its UA is NOT read into the same field. #192's
    cluster 3 established that asymmetry.
    """
    mixed = sorted_by_name(model.getWaterHeaterMixeds())
    stratified = sorted_by_name(model.getWaterHeaterStratifieds())
    if not mixed and not stratified:
        return None

    out, efficiency_rows, not_mapped = {}, [], []
    for heater in mixed:
        name = heater.nameString()
        try:
            efficiency = _num(heater.heaterThermalEfficiency())
            error = None
        except (AttributeError, RuntimeError, TypeError, ValueError,
                OverflowError):
            efficiency = None
            error = 'thermal efficiency is unreadable'
        try:
            raw_capacity = heater.heaterMaximumCapacity()
            if isinstance(raw_capacity, bool):
                raise ValueError('boolean heater capacity')
            capacity = _num(raw_capacity)
        except (AttributeError, RuntimeError, TypeError, ValueError,
                OverflowError):
            capacity = None
            error = error or 'maximum heater capacity is unreadable'
        if capacity != 0 or error:
            efficiency_rows.append((name, efficiency, capacity, error))

    for heater in stratified:
        name = heater.nameString()
        try:
            efficiency = _num(heater.heaterThermalEfficiency())
            error = None
        except (AttributeError, RuntimeError, TypeError, ValueError,
                OverflowError):
            efficiency = None
            error = 'thermal efficiency is unreadable'
        try:
            raw_heater1 = heater.heater1Capacity()
            raw_heater2 = heater.heater2Capacity()
            if isinstance(raw_heater1, bool) or isinstance(raw_heater2, bool):
                raise ValueError('boolean heater capacity')
            heater1_capacity = _num(raw_heater1)
            heater2_capacity = _num(raw_heater2)
            if any(not math.isfinite(value) or value < 0
                   for value in (heater1_capacity, heater2_capacity)
                   if value is not None):
                raise ValueError('invalid heater capacity')
            if heater1_capacity is None:
                capacity = None
            elif heater.heaterPriorityControl() == 'Simultaneous':
                capacity = heater1_capacity + heater2_capacity
            else:
                capacity = max(heater1_capacity, heater2_capacity)
        except (AttributeError, RuntimeError, TypeError, ValueError,
                OverflowError):
            capacity = None
            error = error or 'stratified heater capacity is unreadable'
        if capacity != 0 or error:
            efficiency_rows.append((name, efficiency, capacity, error))

    efficiency, problems = _weighted_harmonic(
        efficiency_rows, 'water-heater thermal efficiency',
        'heater_capacity_w',
        'Nominal heater-capacity shares are not annual hot-water dispatch; '
        'one efficiency cannot reproduce each heater.',
        'missing_capacity_objects',
        'This does not preserve nominal fuel input.')
    if efficiency is not None:
        out['shw_thermal_eff'] = efficiency
    if problems:
        not_mapped.append({'field': 'shw_thermal_eff',
                           'why': '; '.join(problems)})

    fuels = sorted({h.heaterFuelType() for h in mixed}
                   | {h.heaterFuelType() for h in stratified})
    if fuels:
        out['shw_heater_fuel_type'] = fuels

    ua = _aggregate(
        [_num(h.offCycleLossCoefficienttoAmbientTemperature()) for h in mixed],
        'mixed tanks')
    if ua is not None:
        out['shw_off_cycle_ua_w_per_k'] = ua

    # MIXED tanks only, and for the same reason as the UA above: a
    # `WaterHeaterStratified` has no single `setpointTemperatureSchedule()` —
    # measured, its schedule accessors are per-heater plus
    # `indirectAlternateSetpointTemperatureSchedule`. Reading a stratified
    # tank's "setpoint" into this field would merge two different quantities.
    setpoints = sorted({opt(h.setpointTemperatureSchedule()).nameString()
                        for h in mixed
                        if opt(h.setpointTemperatureSchedule()) is not None})
    if setpoints:
        out['shw_setpoint_sched_name'] = setpoints

    out['from'] = {'WaterHeaterMixed': len(mixed),
                   'WaterHeaterStratified': len(stratified)}
    if stratified:
        out['from']['note'] = (
            f'{len(stratified)} stratified tank(s) are eligible for the '
            'efficiency but NOT in the UA or the setpoint schedule: they '
            'split flue from skin loss and express skin per unit area, and '
            'their setpoints are per-heater — neither is the mixed-tank '
            'quantity those fields hold')
    if not_mapped:
        out['not_mapped'] = not_mapped
    return out


def _positive_boiler_number(boiler, accessor, *, optional=False):
    try:
        raw = getattr(boiler, accessor)()
        value = _num(raw)
    except (AttributeError, TypeError, ValueError, OverflowError, RuntimeError):
        return None, 'unreadable'
    if value is None:
        return None, None if optional else 'missing'
    if isinstance(raw, bool) or not math.isfinite(value) or value <= 0:
        return None, 'must be finite and positive'
    return value, None


def _boiler_efficiency(boilers):
    rows, problems, missing = [], [], []
    for boiler in boilers:
        name = boiler.nameString()
        eta, error = _positive_boiler_number(boiler, 'nominalThermalEfficiency')
        if error:
            problems.append(f'{name}: nominal thermal efficiency {error}')
        capacity, error = _positive_boiler_number(
            boiler, 'nominalCapacity', optional=True)
        if error:
            problems.append(f'{name}: nominal capacity {error}')
        elif capacity is None:
            missing.append(name)
        rows.append((eta, capacity))
    if problems:
        return None, '; '.join(problems)

    values = [eta for eta, _capacity in rows]
    lo, hi = min(values), max(values)
    provenance = {'objects': len(rows),
                  'min': round(lo, 6) or lo, 'max': round(hi, 6) or hi,
                  'note': 'Nominal delivered-capacity shares are not annual '
                          'dispatch equivalence; one value cannot reproduce '
                          'each boiler.'}
    if missing:
        # Scale before summing, including for the existing arithmetic fallback.
        mean = hi * (math.fsum(eta / hi for eta in values) / len(rows))
        provenance['weighting'] = (
            f'UNWEIGHTED — {len(missing)} of {len(rows)} carry no '
            'nominal_capacity_w; existing arithmetic mean used. This does '
            'not preserve nominal fuel input or annual dispatch.')
        provenance['missing_capacity_objects'] = missing
    else:
        capacities = [capacity for _eta, capacity in rows]
        scale = max(capacities)
        weights = [capacity / scale for capacity in capacities]
        total_weight = math.fsum(weights)
        # Scaling by the smallest efficiency keeps reciprocal terms finite.
        terms = [weight * (lo / eta) for weight, eta in zip(weights, values)]
        denominator = math.fsum(terms) / total_weight
        if any(term <= 0 for term in terms) or denominator <= 0:
            return None, 'nominal capacity/efficiency reduction is unrepresentable'
        mean = lo / denominator
        provenance['weighting'] = (
            'harmonic mean weighted by nominal delivered capacity '
            '(nominal_capacity_w)')
        total = scale * total_weight
        if math.isfinite(total):
            provenance['total_nominal_capacity_w'] = round(total, 6) or total
        else:
            provenance['capacity_total_note'] = (
                'Total nominal capacity exceeds the finite JSON numeric range.')
    if not math.isfinite(mean) or mean <= 0:
        return None, 'nominal capacity/efficiency reduction is unrepresentable'
    ratio = hi / lo
    if math.isfinite(ratio):
        provenance['spread_ratio'] = round(ratio, 2)
    if ratio > SPREAD_WARNING_RATIO:
        provenance['spread_warning'] = (
            f'{len(rows)} boilers have a wide efficiency spread; one value '
            'is a lossy summary, not annual dispatch equivalence')
    return {'value': round(mean, 6) or mean, 'from': provenance}, None


def _boilers(model):
    boilers = sorted_by_name(model.getBoilerHotWaters())
    if not boilers:
        return None
    out = {}
    efficiency, problem = _boiler_efficiency(boilers)
    if efficiency is not None:
        out['hw_boiler_thermal_eff'] = efficiency
    # NOT osruby's `hw_boiler_design_water_outlet_temperature`. `BoilerHotWater`
    # has no such field — measured, it carries
    # `waterOutletUpperTemperatureLimit()`, which is a LIMIT, not a design
    # setpoint. The design outlet temperature is a property of the plant loop's
    # setpoint manager, so mapping osruby's field to this one would label a
    # different quantity with its name. Reported under its own name instead,
    # and osruby's field is declared unmapped below.
    limit = _aggregate(
        [_num(b.waterOutletUpperTemperatureLimit()) for b in boilers],
        'boilers')
    if limit is not None:
        out['hw_boiler_water_outlet_upper_temperature_limit'] = limit
    out['hw_boiler_fuel_type'] = sorted({b.fuelType() for b in boilers})
    out['hw_boiler_flow_mode'] = sorted({b.boilerFlowMode()
                                         for b in boilers})
    out['from'] = {'boilers': len(boilers)}
    out['not_mapped'] = [
        {'field': 'hw_boiler_design_water_outlet_temperature',
         'why': 'BoilerHotWater has no design-outlet-temperature field; the '
                'design supply temperature belongs to the plant loop setpoint '
                'manager, so it is not a boiler property to read'},
    ]
    if problem:
        out['not_mapped'].append(
            {'field': 'hw_boiler_thermal_eff', 'why': problem})
    return out


def _cooling(model):
    """Cooling COP, by equipment class — osruby's `ecm_cooling_cop`.

    THE GAP A SIMULATION FOUND. The writer carried no cooling efficiency at
    all, so a reader that rebuilt the HVAC got the catalogue default: measured
    on `Office_pre-1960`, every DX coil in the source model is COP 2.50 and
    every rebuilt one came out 3.00 — a 20% efficiency gift the recipe had no
    way to prevent, and the field was in the inventory
    (`ecm_cooling_cop: ['cop']`) the whole time.

    All three accessors are plain doubles, not optionals — `ratedCOP()`,
    `ratedHighSpeedCOP()`, `referenceCOP()` — which is worth stating because
    `opt()` on any of them raises.
    """
    out, not_mapped = {}, []

    def add_capacity_cop(field, coils, value_reader, capacity_reader,
                         capacity_name, label):
        rows = []
        for coil in coils:
            name = coil.nameString()
            errors = []
            try:
                value = value_reader(coil)
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    OverflowError):
                value = None
                errors.append(f'{label} is unreadable')
            try:
                raw_capacity = capacity_reader(coil)
                if isinstance(raw_capacity, bool):
                    raise ValueError('boolean capacity')
                capacity = _num(raw_capacity)
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    OverflowError):
                capacity = None
                errors.append(f'{capacity_name} is unreadable')
            rows.append((name, value, capacity, '; '.join(errors)))
        if not rows:
            return
        aggregate, problems = _capacity_weighted_harmonic(
            rows, label, capacity_name)
        if aggregate is not None:
            out[field] = aggregate
        if problems:
            not_mapped.append({'field': field, 'why': '; '.join(problems)})

    single = sorted_by_name(model.getCoilCoolingDXSingleSpeeds())
    add_capacity_cop(
        'dx_single_speed_cop', single, lambda c: c.ratedCOP(),
        lambda c: c.ratedTotalCoolingCapacity(),
        'rated_total_cooling_capacity_w', 'DX single-speed COP')

    two_speed = sorted_by_name(model.getCoilCoolingDXTwoSpeeds())
    add_capacity_cop(
        'dx_two_speed_high_cop', two_speed,
        lambda c: c.ratedHighSpeedCOP(),
        lambda c: c.ratedHighSpeedTotalCoolingCapacity(),
        'rated_high_speed_total_cooling_capacity_w',
        'DX two-speed high-speed COP')
    add_capacity_cop(
        'dx_two_speed_low_cop', two_speed,
        lambda c: c.ratedLowSpeedCOP(),
        lambda c: c.ratedLowSpeedTotalCoolingCapacity(),
        'rated_low_speed_total_cooling_capacity_w',
        'DX two-speed low-speed COP')

    chillers = [c.referenceCOP() for c in sorted_by_name(
        model.getChillerElectricEIRs())]
    agg = _aggregate(chillers, 'chillers')
    if agg is not None:
        out['chiller_cop'] = agg
        out['chiller_type'] = sorted({c.condenserType() for c in
                                      model.getChillerElectricEIRs()})
    if not_mapped:
        out['not_mapped'] = not_mapped
    return out or None


#: The ratings beyond `_cooling`'s, one record per equipment class (#183):
#: ``(section, field, model getter, stages accessor, value accessor,
#: capacity accessor, capacity name, label, setter, maximum)``; ``maximum`` is
#: 1.0 for an efficiency, which the SDK does NOT enforce (it accepts 1.07). A class with a
#: ``stages`` accessor is a staged coil: each stage is one row, weighted by
#: its own capacity, and the reader scales every stage of a target coil by
#: one factor, which keeps that coil's stage profile rather than flattening
#: it. Each is a capacity-weighted harmonic mean, as the cooling COPs are.
RATED = (
    ('heating', 'gas_coil_burner_eff', 'getCoilHeatingGass', None,
     'gasBurnerEfficiency', 'nominalCapacity', 'nominal_capacity_w',
     'gas coil burner efficiency', 'setGasBurnerEfficiency', 1.0),
    ('heating', 'gas_multi_stage_burner_eff', 'getCoilHeatingGasMultiStages',
     'stages', 'gasBurnerEfficiency', 'nominalCapacity',
     'stage_nominal_capacity_w', 'multi-stage gas coil burner efficiency',
     'setGasBurnerEfficiency', 1.0),
    ('heating', 'dx_heating_single_speed_cop', 'getCoilHeatingDXSingleSpeeds',
     None, 'ratedCOP', 'ratedTotalHeatingCapacity',
     'rated_total_heating_capacity_w', 'DX heating single-speed COP',
     'setRatedCOP', None),
    ('heating', 'dx_heating_multi_speed_cop', 'getCoilHeatingDXMultiSpeeds',
     'stages', 'grossRatedHeatingCOP', 'grossRatedHeatingCapacity',
     'stage_gross_rated_heating_capacity_w', 'DX heating multi-speed COP',
     'setGrossRatedHeatingCOP', None),
    ('heating', 'dx_heating_variable_speed_cop',
     'getCoilHeatingDXVariableSpeeds', 'speeds',
     'referenceUnitGrossRatedHeatingCOP',
     'referenceUnitGrossRatedHeatingCapacity',
     'speed_reference_unit_gross_rated_heating_capacity_w',
     'DX heating variable-speed COP', 'setReferenceUnitGrossRatedHeatingCOP', None),
    ('cooling', 'dx_multi_speed_cop', 'getCoilCoolingDXMultiSpeeds', 'stages',
     'grossRatedCoolingCOP', 'grossRatedTotalCoolingCapacity',
     'stage_gross_rated_total_cooling_capacity_w', 'DX multi-speed COP',
     'setGrossRatedCoolingCOP', None),
    ('cooling', 'dx_variable_speed_cop', 'getCoilCoolingDXVariableSpeeds',
     'speeds', 'referenceUnitGrossRatedCoolingCOP',
     'referenceUnitGrossRatedTotalCoolingCapacity',
     'speed_reference_unit_gross_rated_total_cooling_capacity_w',
     'DX variable-speed COP', 'setReferenceUnitGrossRatedCoolingCOP', None),
    ('heat_pumps', 'wshp_cooling_cop',
     'getCoilCoolingWaterToAirHeatPumpEquationFits', None,
     'ratedCoolingCoefficientofPerformance', 'ratedTotalCoolingCapacity',
     'rated_total_cooling_capacity_w', 'water-to-air heat pump cooling COP',
     'setRatedCoolingCoefficientofPerformance', None),
    ('heat_pumps', 'wshp_heating_cop',
     'getCoilHeatingWaterToAirHeatPumpEquationFits', None,
     'ratedHeatingCoefficientofPerformance', 'ratedHeatingCapacity',
     'rated_heating_capacity_w', 'water-to-air heat pump heating COP',
     'setRatedHeatingCoefficientofPerformance', None),
    ('heat_pumps', 'plant_hp_cooling_cop', 'getHeatPumpPlantLoopEIRCoolings',
     None, 'referenceCoefficientofPerformance', 'referenceCapacity',
     'reference_capacity_w', 'plant heat pump cooling COP',
     'setReferenceCoefficientofPerformance', None),
    ('heat_pumps', 'plant_hp_heating_cop', 'getHeatPumpPlantLoopEIRHeatings',
     None, 'referenceCoefficientofPerformance', 'referenceCapacity',
     'reference_capacity_w', 'plant heat pump heating COP',
     'setReferenceCoefficientofPerformance', None),
    ('heat_pumps', 'wwhp_cooling_cop',
     'getHeatPumpWaterToWaterEquationFitCoolings', None,
     'referenceCoefficientofPerformance', 'ratedCoolingCapacity',
     'rated_cooling_capacity_w', 'water-to-water heat pump cooling COP',
     'setReferenceCoefficientofPerformance', None),
    ('heat_pumps', 'wwhp_heating_cop',
     'getHeatPumpWaterToWaterEquationFitHeatings', None,
     'referenceCoefficientofPerformance', 'ratedHeatingCapacity',
     'rated_heating_capacity_w', 'water-to-water heat pump heating COP',
     'setReferenceCoefficientofPerformance', None),
    ('heat_pumps', 'vrf_cooling_cop',
     'getAirConditionerVariableRefrigerantFlows', None,
     'grossRatedCoolingCOP', 'grossRatedTotalCoolingCapacity',
     'gross_rated_total_cooling_capacity_w', 'VRF outdoor unit cooling COP',
     'setGrossRatedCoolingCOP', None),
    ('heat_pumps', 'vrf_heating_cop',
     'getAirConditionerVariableRefrigerantFlows', None,
     'ratedHeatingCOP', 'grossRatedHeatingCapacity',
     'gross_rated_heating_capacity_w', 'VRF outdoor unit heating COP',
     'setRatedHeatingCOP', None),
)


def _rated_rows(objects, stages, value_name, capacity_name_accessor, label,
                capacity_name):
    """One `(name, value, capacity, error)` row per object, or per stage."""
    rows = []
    for obj in sorted_by_name(objects):
        parts = ([(obj.nameString(), obj)] if stages is None else
                 [(f'{obj.nameString()} / {stages} {index + 1}', part)
                  for index, part in enumerate(getattr(obj, stages)())])
        for name, part in parts:
            errors = []
            try:
                value = getattr(part, value_name)()
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    OverflowError):
                value = None
                errors.append(f'{label} is unreadable')
            try:
                raw = getattr(part, capacity_name_accessor)()
                if isinstance(raw, bool):
                    raise ValueError('boolean capacity')
                capacity = _num(raw)
            except (AttributeError, RuntimeError, TypeError, ValueError,
                    OverflowError):
                capacity = None
                errors.append(f'{capacity_name} is unreadable')
            rows.append((name, value, capacity, '; '.join(errors)))
    return rows


def _rated(model, section):
    """The `RATED` records of every class present in the model, into
    `section` (a dict of sub-sections), with the omitted ones listed."""
    for (key, field, getter, stages, value_name, capacity_accessor,
         capacity_name, label, _setter, _maximum) in RATED:
        objects = list(getattr(model, getter)())
        if not objects:
            continue
        rows = _rated_rows(objects, stages, value_name, capacity_accessor,
                           label, capacity_name)
        if not rows:
            continue
        aggregate, problems = _capacity_weighted_harmonic(
            rows, label, capacity_name)
        sub = section.setdefault(key, {})
        if aggregate is not None:
            if stages is not None:
                aggregate['from']['staged'] = (
                    f'{len(objects)} coil(s), {len(rows)} {stages}; the '
                    'reader scales each target coil\'s stages by one factor')
            sub[field] = aggregate
        if problems:
            sub.setdefault('not_mapped', []).append(
                {'field': field, 'why': '; '.join(problems)})


def _sizing(model):
    sizing = model.getSizingParameters()
    out = {}
    for field, reader in (
            ('heating_sizing_factor', 'heatingSizingFactor'),
            ('cooling_sizing_factor', 'coolingSizingFactor')):
        value = _num(getattr(sizing, reader)())
        if value is not None:
            out[field] = value

    zone_heating, zone_cooling = [], []
    for zone in sorted_by_name(model.getThermalZones()):
        # `SizingZone sizingZone()` — by value, NOT an optional, so no
        # `opt()`. Its two factors ARE `boost::optional<double>`, which `_num`
        # absorbs.
        zone_sizing = zone.sizingZone()
        zone_heating.append(_num(
            zone_sizing.zoneHeatingSizingFactor()))
        zone_cooling.append(_num(
            zone_sizing.zoneCoolingSizingFactor()))
    for field, values in (('zone_heating_sizing_factor', zone_heating),
                          ('zone_cooling_sizing_factor', zone_cooling)):
        agg = _aggregate(values, 'zones')
        if agg is not None:
            out[field] = agg
    return out or None


def equipment_section(model, audit=None):
    """The recipe's equipment, plant and sizing section.

    A sub-section is omitted when the model has none of that equipment, and
    present-but-unreadable fields are left out of their sub-section rather
    than defaulted.
    """
    section = {}
    for key, reader in (('fans', _fans), ('pumps', _pumps),
                        ('water_heaters', _water_heaters),
                        ('boilers', _boilers), ('cooling', _cooling),
                        ('sizing', _sizing)):
        got = reader(model)
        if got is not None:
            section[key] = got
    _rated(model, section)
    if audit is not None:
        for key in sorted({entry[0] for entry in RATED} - {'cooling'}):
            for record in section.get(key, {}).get('not_mapped', []):
                audit.warn('recipe', f"{record['field']} omitted: {record['why']}",
                           target=f'equipment.{key}')
        for key, field, *_rest in RATED:
            weighting = section.get(key, {}).get(field, {}).get(
                'from', {}).get('weighting', '')
            if weighting.startswith('UNWEIGHTED'):
                audit.warn('recipe', weighting, target=f'equipment.{key}')
        for key in ('fans', 'pumps', 'water_heaters'):
            subsection = section.get(key, {})
            for record in subsection.get('not_mapped', []):
                audit.warn(
                    'recipe',
                    f"{record['field']} omitted: {record['why']}",
                    target=f'equipment.{key}')
        for key, fields in (
                ('fans', ('fan_total_eff', 'fan_motor_eff')),
                ('pumps', ('pump_motor_eff',)),
                ('water_heaters', ('shw_thermal_eff',))):
            subsection = section.get(key, {})
            for field in fields:
                weighting = subsection.get(field, {}).get(
                    'from', {}).get('weighting', '')
                if weighting.startswith('UNWEIGHTED'):
                    audit.warn('recipe', weighting,
                               target=f'equipment.{key}')
        boilers = section.get('boilers', {})
        for record in boilers.get('not_mapped', []):
            if record['field'] == 'hw_boiler_thermal_eff':
                audit.warn('recipe', 'boiler thermal efficiency omitted: '
                           + record['why'], target='equipment.boilers')
        record = boilers.get('hw_boiler_thermal_eff', {})
        weighting = record.get('from', {}).get('weighting', '')
        if weighting.startswith('UNWEIGHTED'):
            audit.warn('recipe', weighting, target='equipment.boilers')
        cooling = section.get('cooling', {})
        for record in cooling.get('not_mapped', []):
            audit.warn(
                'recipe',
                f"{record['field']} omitted: {record['why']}",
                target='equipment.cooling')
        for field in ('dx_single_speed_cop', 'dx_two_speed_high_cop',
                      'dx_two_speed_low_cop'):
            weighting = cooling.get(field, {}).get('from', {}).get(
                'weighting', '')
            if weighting.startswith('UNWEIGHTED'):
                audit.warn('recipe', weighting, target='equipment.cooling')
        audit.info('recipe', 'equipment and plant read',
                   inputs={'sections': sorted(section)})
    return section
