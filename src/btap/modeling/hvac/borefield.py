"""Size a ground-source plant's borefield with GHEDesigner (D-117, #290).

Ported from the canmet-energy/campus measure ``add_gshp_with_backup``
(``measure.py`` ``_ghedesigner_field``, ``_ground_load_profile``,
``_ground_conditions``, ``_validate_ghedesigner_field`` and the worker
``resources/size_borefield.py``; commit 0617f762), with the maintainer's
permission (phylroy, 2026-11-30).

What it does, per ground loop `systems.ground_source` built:

1. reads the heating and cooling capacities of the heat pumps on the loop's
   demand side — fixed values, or the autosized values of an attached sizing
   run. A build never simulates and `btap.modeling` may not import
   `btap.simulation`, so the CALLER runs the sizing simulation first;
2. builds the campus weather-shaped hourly ground load from the 8760 hourly
   dry-bulb temperatures of `weather`: heating extraction ramps linearly from
   zero at an 18 C balance point to the full capacity at the file's coldest
   hour, scaled by ``1 - 1/COP``; cooling rejection ramps from 18 C to the
   hottest hour, scaled by ``1 + 1/COP``. It is an OUTDOOR-TEMPERATURE PROXY,
   not a simulated building load (campus's own description);
3. runs GHEDesigner IN-PROCESS — campus needed a subprocess only because
   OpenStudio's embedded Python cannot import it — over a bounded rectangular
   site, with one optional retry over expanded caps;
4. writes the count, length, spacing-implied g-functions and the campus
   pipe/grout/soil properties into the ``GroundHeatExchangerVertical``, the
   undisturbed ground model and the loop setpoint from the weather file, and
   FIXES the loop and field design flow (autosizing doubles the pump).

GHEDesigner is the OPTIONAL extra ``canmet-btap[gshp]`` and is imported only
here, lazily. Without it this raises `GhedesignerUnavailable` naming the
install command. Nothing on the compliance path calls it (D-117).

Not carried from campus: the content-hash result cache (a sizing run is ~10 s,
and a cache is one more thing to invalidate), and the subprocess timeout (an
in-process search cannot be interrupted safely).
"""

from __future__ import annotations

import contextlib
import io
import math
from pathlib import Path

from btap._compat import opt
from btap.modeling.hvac.systems import ground_source

#: The GHEDesigner release this port was verified against; any other is
#: refused, because its search and g-function output may differ.
GHEDESIGNER_VERSION = '1.5'
INSTALL = "pip install 'canmet-btap[gshp]'"
#: 20-year design horizon (campus GHEDESIGNER_MONTHS).
GHEDESIGNER_MONTHS = 240
#: Highest entering-fluid temperature the design admits (campus).
MAX_EFT_C = 35.0
HEATING_BALANCE_TEMP_C = 18.0
COOLING_BALANCE_TEMP_C = 18.0
MONTH_NAMES = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct',
               'nov', 'dec')
MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)

#: The campus measure's argument defaults. COPs here shape the GROUND load
#: profile only (extraction 1 - 1/COP, rejection 1 + 1/COP); the heat pumps'
#: own performance comes from their curves.
DEFAULTS = {
    'heating_cop': 3.5,
    'cooling_cop': 4.5,
    'min_source_temp_c': ground_source.HEATING_MIN_SOURCE_TEMP_C,
    'ground_conductivity_w_mk': ground_source.GROUND_CONDUCTIVITY_W_MK,
    'undisturbed_ground_temp_c': None,
    'site_length_m': 40.0,
    'site_width_m': 40.0,
    'min_borehole_length_m': 60.0,
    'max_borehole_length_m': 150.0,
    'max_boreholes': 64,
    'auto_expand': False,
    'expanded_site_length_m': 100.0,
    'expanded_site_width_m': 100.0,
    'expanded_max_borehole_length_m': 300.0,
    'expanded_max_boreholes': 128,
}


class GhedesignerUnavailable(ImportError):
    """GHEDesigner, the optional `gshp` extra, is not installed."""


class BorefieldDesignNotFoundError(RuntimeError):
    """GHEDesigner completed its search but found no design within the constraints."""


def _ghedesigner():
    """The GHEDesigner manager class, imported lazily and version-checked."""
    try:
        from importlib.metadata import PackageNotFoundError, version
        installed = version('ghedesigner')
    except PackageNotFoundError:
        installed = None
    if installed is None:
        raise GhedesignerUnavailable(
            'size_borefield needs GHEDesigner, the optional ground-source extra: '
            f'{INSTALL}')
    if installed != GHEDESIGNER_VERSION:
        raise GhedesignerUnavailable(
            f'size_borefield is verified against GHEDesigner {GHEDESIGNER_VERSION}, and '
            f'{installed} is installed: {INSTALL}')
    from ghedesigner.manager import GHEManager
    return GHEManager


def _validate_options(o):
    """The campus measure's argument checks, raised as ValueError before any
    model change."""
    for name in ('heating_cop', 'cooling_cop', 'min_borehole_length_m',
                 'max_borehole_length_m', 'site_length_m', 'site_width_m',
                 'expanded_site_length_m', 'expanded_site_width_m',
                 'expanded_max_borehole_length_m', 'ground_conductivity_w_mk'):
        value = o[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or value <= 0.0:
            raise ValueError(f'{name} must be finite and greater than zero')
    if o['heating_cop'] <= 1.0 or o['cooling_cop'] <= 1.0:
        raise ValueError('heating_cop and cooling_cop must be greater than 1.0')
    if o['max_borehole_length_m'] < o['min_borehole_length_m']:
        raise ValueError('max_borehole_length_m must be at least min_borehole_length_m')
    if o['site_length_m'] < 5.0 or o['site_width_m'] < 5.0:
        raise ValueError('site_length_m and site_width_m must each be at least 5 m for '
                         'the GHEDesigner spacing bounds')
    for name in ('max_boreholes', 'expanded_max_boreholes'):
        if isinstance(o[name], bool) or not isinstance(o[name], int) or o[name] <= 0:
            raise ValueError(f'{name} must be an integer greater than zero')
    if o['auto_expand']:
        if (o['expanded_site_length_m'] < o['site_length_m']
                or o['expanded_site_width_m'] < o['site_width_m']
                or o['expanded_max_borehole_length_m'] < o['max_borehole_length_m']
                or o['expanded_max_boreholes'] < o['max_boreholes']):
            raise ValueError('expanded borefield search caps must be at least the configured '
                             'site, maximum borehole length and maximum borehole count')
        if (o['expanded_site_length_m'] == o['site_length_m']
                and o['expanded_site_width_m'] == o['site_width_m']
                and o['expanded_max_borehole_length_m'] == o['max_borehole_length_m']
                and o['expanded_max_boreholes'] == o['max_boreholes']):
            raise ValueError('at least one expanded borefield search cap must exceed its '
                             'configured GHEDesigner bound')
    if o['min_source_temp_c'] < ground_source.GROUND_LOOP_MIN_TEMP_C:
        raise ValueError(f'min_source_temp_c must be at least '
                         f'{ground_source.GROUND_LOOP_MIN_TEMP_C:.0f} C, the ground-loop '
                         'glycol property limit')
    if o['min_source_temp_c'] >= MAX_EFT_C:
        raise ValueError(f'min_source_temp_c must be below {MAX_EFT_C:.0f} C')


def _epw_path(weather):
    """`weather` as an EPW path: a path, or ``{'epw': ...}`` as `btap.simulation.run` takes."""
    if isinstance(weather, dict):
        weather = weather.get('epw')
    if weather is None:
        raise ValueError('size_borefield needs a weather file: an EPW path or {"epw": path}')
    path = Path(weather)
    if not path.is_file():
        raise ValueError(f'weather file {path} does not exist')
    return path


def _weather(path):
    """``(8760 hourly dry-bulb temperatures, the EpwFile)``."""
    import openstudio
    epw = openstudio.EpwFile(openstudio.path(str(path)))
    temps = [opt(point.dryBulbTemperature()) for point in epw.data()]
    temps = [t for t in temps if t is not None]
    if len(temps) != 8760:
        raise ValueError(f'GHEDesigner needs 8760 hourly weather values; {path.name} has '
                         f'{len(temps)}')
    return temps, epw


def ground_conditions(epw, temps_by_month, override=None):
    """``(mean, surface amplitude, day of minimum, source)`` of the undisturbed
    ground (campus ``_ground_conditions``): the amplitude and phase from the
    monthly mean dry-bulb; the mean from `override`, else the EPW header's
    deepest ground-temperature depth, else the annual mean dry-bulb."""
    means = {month: sum(v) / len(v) for month, v in temps_by_month.items() if v}
    amplitude, phase = 0.0, 1
    if len(means) == 12:
        amplitude = (max(means.values()) - min(means.values())) / 2.0
        coldest = min(means, key=means.get)
        phase = sum(MONTH_DAYS[: coldest - 1]) + 15
    if override is not None:
        return float(override), amplitude, phase, 'caller override'
    depths = list(epw.groundTemperatureDepths())
    if depths:
        deepest = max(depths, key=lambda depth: depth.groundTemperatureDepth())
        values = [getattr(deepest, f'{m}GroundTemperature')() for m in MONTH_NAMES]
        return (sum(values) / 12.0, amplitude, phase,
                f'EPW {deepest.groundTemperatureDepth():g} m ground-temperature mean')
    return sum(means.values()) / len(means), amplitude, phase, 'EPW annual mean dry-bulb'


def ground_load_profile(outdoor_temps, heating_capacity, heating_cop, cooling_capacity,
                        cooling_cop):
    """The campus hourly ground load, W (positive = extraction)."""
    design_heating_temp = min(outdoor_temps)
    if design_heating_temp >= HEATING_BALANCE_TEMP_C:
        raise ValueError('the weather file has no heating hours below the 18 C balance '
                         'temperature')
    design_cooling_temp = max(outdoor_temps)
    if cooling_capacity > 0.0 and design_cooling_temp <= COOLING_BALANCE_TEMP_C:
        raise ValueError('the weather file has no cooling hours above the 18 C balance '
                         'temperature')
    extraction = 1.0 - 1.0 / heating_cop
    rejection = 1.0 + 1.0 / cooling_cop
    heating_span = HEATING_BALANCE_TEMP_C - design_heating_temp
    cooling_span = design_cooling_temp - COOLING_BALANCE_TEMP_C
    return [
        heating_capacity * max(0.0, min(1.0, (HEATING_BALANCE_TEMP_C - t) / heating_span))
        * extraction
        - (cooling_capacity * max(0.0, min(1.0, (t - COOLING_BALANCE_TEMP_C) / cooling_span))
           * rejection if cooling_capacity > 0.0 else 0.0)
        for t in outdoor_temps
    ]


def design_flow(heating_capacity, heating_cop, cooling_capacity, cooling_cop):
    """The fixed loop and field design flow, m3/s (campus): the source-side
    flow of each heat pump at the 3.5 K ground-loop temperature difference."""
    rho_cp_dt = (ground_source.GLYCOL_DENSITY_KG_M3 * ground_source.GLYCOL_SPECIFIC_HEAT_J_KGK
                 * ground_source.GROUND_LOOP_DELTA_T_K)
    heating = heating_capacity * (1.0 - 1.0 / heating_cop) / rho_cp_dt
    cooling = cooling_capacity * (1.0 + 1.0 / cooling_cop) / rho_cp_dt
    return max(heating + cooling, 1e-5)


def _validate_field(field):
    """Campus ``_validate_ghedesigner_field``."""
    try:
        count = int(field['borehole_count'])
        length = float(field['borehole_length_m'])
        spacing = float(field['borehole_spacing_m'])
        ratio = float(field['g_function_reference_ratio'])
        g_functions = [(float(p[0]), float(p[1])) for p in field['g_functions']]
        properties = field['properties']
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise RuntimeError('GHEDesigner returned an incomplete borefield') from exc
    if (count <= 0 or length <= 0.0 or spacing <= 0.0 or ratio <= 0.0
            or any(not math.isfinite(v) for v in (length, spacing, ratio))
            or properties != ground_source.BOREFIELD_PROPERTIES
            or not math.isclose(ratio, ground_source.BOREFIELD_PROPERTIES['borehole_radius_m']
                                / length)
            or len(g_functions) < 2
            or any(not math.isfinite(x) or not math.isfinite(y) for x, y in g_functions)
            or any(a[0] >= b[0] for a, b in zip(g_functions, g_functions[1:]))):
        raise RuntimeError('GHEDesigner returned an incomplete or invalid borefield')
    return {'borehole_count': count, 'borehole_length_m': length,
            'borehole_spacing_m': spacing, 'g_function_reference_ratio': ratio,
            'g_functions': g_functions, 'properties': properties}


def _design(manager_class, inputs):
    """One GHEDesigner search (campus worker ``design``), in-process."""
    p = ground_source.BOREFIELD_PROPERTIES
    manager = manager_class()
    manager.set_fluid('PROPYLENEGLYCOL', ground_source.GLYCOL_CONCENTRATION_PCT,
                      temperature=20.0)
    manager.set_grout(p['grout_conductivity_w_mk'], p['grout_heat_capacity_j_m3k'])
    manager.set_soil(inputs['ground_conductivity_w_mk'], p['soil_heat_capacity_j_m3k'],
                     inputs['ground_temp_c'])
    manager.set_single_u_tube_pipe(
        p['pipe_inner_diameter_m'], p['pipe_outer_diameter_m'], p['pipe_clearance_m'],
        p['pipe_roughness_m'], p['pipe_conductivity_w_mk'], p['pipe_heat_capacity_j_m3k'])
    manager.set_borehole(inputs['max_borehole_length_m'], p['borehole_top_depth_m'],
                         p['borehole_radius_m'] * 2.0)
    manager.set_simulation_parameters(
        GHEDESIGNER_MONTHS, MAX_EFT_C, inputs['min_source_temp_c'],
        inputs['max_borehole_length_m'], inputs['min_borehole_length_m'],
        max_boreholes=inputs['max_boreholes'])
    manager.set_ground_loads_from_hourly_list(inputs['loads_w'])
    manager.set_geometry_constraints_rectangle(
        inputs['site_length_m'], inputs['site_width_m'], 5.0, 10.0)
    manager.set_design(inputs['flow_m3_s'] * 1000.0, 'SYSTEM')
    search_output = io.StringIO()
    try:
        with contextlib.redirect_stdout(search_output):
            status = manager.find_design()
    except ValueError as exc:
        if (str(exc) == 'Search failed.'
                and 'requires more or deeper boreholes' in search_output.getvalue()):
            raise BorefieldDesignNotFoundError(
                'no borefield design fits the configured search constraints') from exc
        raise
    if status != 0:
        raise RuntimeError(f'GHEDesigner could not initialize the search (status {status})')
    with contextlib.redirect_stdout(io.StringIO()):
        manager.prepare_results('btap GSHP', 'Weather-shaped ground load', '', inputs['loop'])
    system = manager.results.output_dict['ghe_system']
    length = float(system['active_borehole_length']['value'])
    return _validate_field({
        'borehole_count': int(system['number_of_boreholes']),
        'borehole_length_m': length,
        'borehole_spacing_m': float(system['borehole_spacing']['value']),
        'g_function_reference_ratio': p['borehole_radius_m'] / length,
        # The fluid-response column includes borehole resistance, which
        # EnergyPlus models itself (campus worker comment).
        'g_functions': [[float(row[0]), float(row[2])]
                        for row in manager.results.g_function_data_rows[1:]],
        'properties': p,
    })


def _capacities(loop, model):
    """``(heating W, cooling W)`` of the heat pumps on `loop`'s demand side.
    Fixed values, else the autosized values of an attached sizing run."""
    has_sql = model.sqlFile().is_initialized()
    heating = cooling = 0.0
    missing = []
    for component in loop.demandComponents():
        for cast in ('to_HeatPumpPlantLoopEIRHeating', 'to_HeatPumpPlantLoopEIRCooling'):
            unit = opt(getattr(component, cast)())
            if unit is None:
                continue
            value = opt(unit.referenceCapacity())
            if value is None and has_sql:
                value = opt(unit.autosizedReferenceCapacity())
            if value is None:
                missing.append(unit.nameString())
            elif cast.endswith('Heating'):
                heating += value
            else:
                cooling += value
    if missing:
        raise ValueError(
            f"'{loop.nameString()}': the capacities of {missing} are not known yet. Run a "
            'sizing simulation first (btap.simulation.run(model, run_dir=..., weather=..., '
            'sizing_only=True)), or hard-size them, then call size_borefield.')
    if heating <= 0.0 and cooling <= 0.0:
        raise ValueError(f"'{loop.nameString()}' serves no heat pump with a capacity")
    return heating, cooling


def _write_field(loop, field, flow, ground):
    """Campus ``_add_ground_loop``'s field branch, on the existing objects."""
    mean, amplitude, phase, _source = ground
    ghx = ground_source.borefield(loop)
    p = field['properties']
    loop.setMaximumLoopFlowRate(flow)
    ghx.setDesignFlowRate(flow)
    ghx.setNumberofBoreHoles(field['borehole_count'])
    ghx.setBoreHoleLength(field['borehole_length_m'])
    ghx.setBoreHoleTopDepth(p['borehole_top_depth_m'])
    ghx.setBoreHoleRadius(p['borehole_radius_m'])
    ghx.setGroundThermalHeatCapacity(p['soil_heat_capacity_j_m3k'])
    ghx.setGroutThermalConductivity(p['grout_conductivity_w_mk'])
    ghx.setPipeThermalConductivity(p['pipe_conductivity_w_mk'])
    ghx.setPipeOutDiameter(p['pipe_outer_diameter_m'])
    ghx.setPipeThickness((p['pipe_outer_diameter_m'] - p['pipe_inner_diameter_m']) / 2.0)
    ghx.setUTubeDistance(p['pipe_outer_diameter_m'] + p['pipe_clearance_m'])
    ghx.setMaximumLengthofSimulation(GHEDESIGNER_MONTHS // 12)
    if mean > 0.0:
        # The IDD admits only a positive value here; the undisturbed ground
        # model below is what EnergyPlus reads.
        ghx.setGroundTemperature(mean)
    ghx.removeAllGFunctions()
    if not ghx.setGFunctionReferenceRatio(field['g_function_reference_ratio']):
        raise RuntimeError('could not set the GHEDesigner g-function reference ratio')
    for ln_time, g_value in field['g_functions']:
        if not ghx.addGFunction(ln_time, g_value):
            raise RuntimeError('could not add a GHEDesigner g-function point')
    kusuda = ground_source.kusuda(ghx)
    if kusuda is not None:
        # EnergyPlus otherwise falls back to Site:GroundTemperature:Shallow,
        # not the weather file (campus comment).
        kusuda.setSoilSpecificHeat(p['soil_heat_capacity_j_m3k'] / kusuda.soilDensity())
        kusuda.setAverageSoilSurfaceTemperature(mean)
        kusuda.setAverageAmplitudeofSurfaceTemperature(amplitude)
        kusuda.setPhaseShiftofMinimumSurfaceTemperature(phase)
    loop.sizingPlant().setDesignLoopExitTemperature(mean)
    schedule = ground_source.setpoint_schedule(loop)
    if schedule is not None:
        schedule.setValue(mean)
    loop.additionalProperties().setFeature(ground_source.BOREFIELD_FEATURE, 'sized')


def size_borefield(model, weather, *, audit=None, **options):
    """Size every ground loop `build_system` made (D-117). See the module
    docstring; `DEFAULTS` lists the options (the campus measure's argument
    defaults). Returns one dict per ground loop: its name, the field
    (``borehole_count``, ``borehole_length_m``, ``borehole_spacing_m``,
    ``g_function_points``), the capacities and COPs it was sized for, the
    design flow, the undisturbed ground temperature and its source, and
    whether the expanded search was used.

    Refuses, before changing anything: an unknown option, an invalid one, a
    model with no ground loop, and a heat pump whose capacity is unknown.
    Raises `GhedesignerUnavailable` without the `gshp` extra and
    `BorefieldDesignNotFoundError` when no design fits (after the expanded
    retry, when ``auto_expand`` asks for one).
    """
    unknown = sorted(set(options) - set(DEFAULTS))
    if unknown:
        raise ValueError(f'size_borefield does not take {unknown}; it takes {sorted(DEFAULTS)}')
    o = {**DEFAULTS, **options}
    _validate_options(o)
    loops = ground_source.ground_loops(model)
    if not loops:
        raise ValueError('the model has no ground loop to size: build a ground-source plant '
                         '(hw_plant= or chw_plant= a gshp template) first')
    capacities = {loop.nameString(): _capacities(loop, model) for loop in loops}
    manager_class = _ghedesigner()
    path = _epw_path(weather)
    temps, epw = _weather(path)
    by_month = {}
    for point in epw.data():
        value = opt(point.dryBulbTemperature())
        if value is not None:
            by_month.setdefault(point.month(), []).append(value)
    ground = ground_conditions(epw, by_month, o['undisturbed_ground_temp_c'])

    out = []
    for loop in loops:
        heating, cooling = capacities[loop.nameString()]
        loads = ground_load_profile(temps, heating, o['heating_cop'], cooling, o['cooling_cop'])
        flow = design_flow(heating, o['heating_cop'], cooling, o['cooling_cop'])
        inputs = {
            'loop': loop.nameString(), 'loads_w': loads, 'flow_m3_s': flow,
            'ground_temp_c': ground[0],
            **{k: o[k] for k in ('ground_conductivity_w_mk', 'min_source_temp_c',
                                 'site_length_m', 'site_width_m', 'min_borehole_length_m',
                                 'max_borehole_length_m', 'max_boreholes')}}
        expanded = False
        try:
            field = _design(manager_class, inputs)
        except BorefieldDesignNotFoundError:
            if not o['auto_expand']:
                raise
            expanded = True
            inputs.update(site_length_m=o['expanded_site_length_m'],
                          site_width_m=o['expanded_site_width_m'],
                          max_borehole_length_m=o['expanded_max_borehole_length_m'],
                          max_boreholes=o['expanded_max_boreholes'])
            try:
                field = _design(manager_class, inputs)
            except BorefieldDesignNotFoundError as error:
                raise BorefieldDesignNotFoundError(
                    'GHEDesigner found no design within either the configured bounds or the '
                    f"expanded caps ({o['expanded_site_length_m']:g} x "
                    f"{o['expanded_site_width_m']:g} m, up to {o['expanded_max_boreholes']} "
                    f"boreholes and {o['expanded_max_borehole_length_m']:g} m active depth)"
                ) from error
        _write_field(loop, field, flow, ground)
        # The heating unit locks out below the entering-fluid minimum this
        # field was designed to (campus: min_source_temp_c on its EIR unit).
        for component in loop.demandComponents():
            unit = opt(component.to_HeatPumpPlantLoopEIRHeating())
            if unit is not None:
                unit.setMinimumSourceInletTemperature(o['min_source_temp_c'])
        record = {
            'ground_loop': loop.nameString(),
            'borehole_count': field['borehole_count'],
            'borehole_length_m': field['borehole_length_m'],
            'borehole_spacing_m': field['borehole_spacing_m'],
            'g_function_points': len(field['g_functions']),
            'heating_capacity_w': heating, 'heating_cop': o['heating_cop'],
            'cooling_capacity_w': cooling, 'cooling_cop': o['cooling_cop'],
            'design_flow_m3_s': flow,
            'ground_temperature_c': ground[0], 'ground_temperature_source': ground[3],
            'expanded': expanded,
        }
        out.append(record)
        if audit is not None:
            if expanded:
                audit.warn('hvac', f"'{loop.nameString()}': the configured GHEDesigner bounds fit "
                           'no borefield; the EXPANDED caps were used, and that site must be '
                           'verified for project use', target=loop.nameString(),
                           inputs={k: o[k] for k in DEFAULTS if k.startswith('expanded')})
            audit.decision(
                'hvac', f"sized borefield: {field['borehole_count']} boreholes x "
                f"{field['borehole_length_m']:.1f} m at {field['borehole_spacing_m']:.1f} m "
                f'spacing (GHEDesigner {GHEDESIGNER_VERSION}, 20 years, weather-shaped ground '
                'load)', target=loop.nameString(),
                inputs={'weather': path.name, **{k: o[k] for k in DEFAULTS}},
                value=record, ruling='D-117')
    return out
