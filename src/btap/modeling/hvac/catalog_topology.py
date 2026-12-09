"""Read HVAC topology from an OpenStudio model for the catalogue diagrams.

Snapshots contain only dicts, lists and scalar values: ordered air and plant
loops with supply columns and demand branches, plus per-zone equipment.
Component labels and tooltip text travel with those records; SVG layout,
escaping and HTML are the responsibility of the report renderer.
"""

from __future__ import annotations

import re

from btap._compat import sorted_by_name
from btap.modeling.hvac.components import coils

# Order matters: the first matching regex wins. In particular, heat pumps
# must not be mistaken for pumps.
COMPONENT_KINDS = [
    ('oa',           r'AirLoopHVAC_OutdoorAirSystem'),
    ('hx',           r'HeatExchanger'),
    ('cooling_coil', r'Coil_Cooling|CoilSystem_Cooling|EvaporativeCooler'),
    ('heating_coil', r'Coil_Heating|Humidifier'),
    ('fan',          r'^OS_Fan'),
    ('boiler',       r'Boiler'),
    ('water_heater', r'WaterHeater'),
    ('chiller',      r'Chiller'),
    ('tower',        r'CoolingTower|FluidCooler'),
    ('heat_pump',    r'HeatPump_WaterToWater|HeatPump_PlantLoop_EIR|HeatPump_WaterToAir'),
    ('district',     r'DistrictHeating|DistrictCooling'),
    ('pump',         r'^OS_Pump|^OS_HeaderedPumps'),
]

KIND_LABELS = {
    'oa': 'Outdoor air', 'hx': 'Heat recovery', 'cooling_coil': 'Cooling coil',
    'heating_coil': 'Heating coil', 'fan': 'Fan', 'boiler': 'Boiler',
    'water_heater': 'Water heater', 'chiller': 'Chiller', 'tower': 'Cooling tower',
    'pump': 'Pump', 'heat_pump': 'Heat pump', 'district': 'District energy',
    'zone': 'Thermal zone', 'other': 'Component',
    # Plant-demand load groups + air-loop zone-level rows.
    'baseboard': 'Baseboard (hydronic)', 'fan_coil': 'Fan-coil coil',
    'heat_pump_coil': 'Heat-pump coil', 'water_use': 'Water use',
    'terminal': 'Air terminal',
}

# Zone-equipment idd type -> human label. Ordered most-specific first so the
# first matching regex wins.
ZONE_EQUIPMENT = [
    (r'ZoneHVAC_Baseboard.*Water',                     'hot water baseboard'),
    (r'ZoneHVAC_Baseboard.*Electric',                  'electric baseboard'),
    (r'ZoneHVAC_Baseboard',                            'baseboard'),
    (r'ZoneHVAC_PackagedTerminalHeatPump',             'PTHP'),
    (r'ZoneHVAC_PackagedTerminalAirConditioner',       'PTAC'),
    (r'ZoneHVAC_TerminalUnit_VariableRefrigerantFlow', 'VRF terminal'),
    (r'ZoneHVAC_WaterToAirHeatPump',                   'water-source heat pump'),
    (r'ZoneHVAC_UnitHeater',                           'unit heater'),
    (r'ZoneHVAC_FourPipeFanCoil',                      'fan coil'),
    (r'ZoneHVAC_EnergyRecoveryVentilator',             'ERV'),
    (r'ZoneHVAC_LowTemp',                              'radiant panel'),
    (r'ZoneHVAC',                                      'zone unit'),
]

# Air-terminal idd type -> human label (most-specific first).
TERMINAL_KINDS = [
    (r'VAV_HeatAndCool_Reheat',           'VAV heat/cool reheat terminal'),
    (r'VAV_HeatAndCool_NoReheat',         'VAV heat/cool terminal'),
    (r'DualDuct_VAV',                     'Dual-duct VAV terminal'),
    (r'VAV_Reheat',                       'VAV reheat terminal'),
    (r'VAV_NoReheat',                     'VAV terminal'),
    (r'ConstantVolume_Reheat',            'CV reheat terminal'),
    (r'ConstantVolume_NoReheat',          'Diffuser (uncontrolled)'),
    (r'ConstantVolume_FourPipeInduction', 'Induction terminal'),
    (r'SeriesPIU',                        'Series PIU terminal'),
    (r'ParallelPIU',                      'Parallel PIU terminal'),
    (r'InletSideMixer',                   'Inlet-side mixer terminal'),
    (r'CooledBeam',                       'Cooled-beam terminal'),
    (r'Uncontrolled',                     'Diffuser (uncontrolled)'),
    (r'AirTerminal',                      'Air terminal'),
]


def extract(model, zones=None):
    """Read all loops and the zone equipment for `zones` (all zones by default)."""
    if zones is None:
        zones = sorted_by_name(model.getThermalZones())
    return {
        'air_loops': air_loops(model),
        'plant_loops': plant_loops(model),
        'zone_equipment': zone_equipment(zones),
    }


def air_loops(model):
    out = []
    for loop in sorted_by_name(model.getAirLoopHVACs()):
        # Air loops have a single supply air-handler path (typically no supply
        # splitter) — every real component becomes a series cell in flow order.
        out.append({'kind': 'air', 'name': loop.nameString(),
                    'supply': supply_columns(decompose_air_supply(loop)),
                    'demand': air_demand(loop)})
    return out


def plant_loops(model):
    out = []
    for loop in sorted_by_name(model.getPlantLoops()):
        supply = decompose_supply_plant(loop)
        out.append({'kind': plant_kind(supply), 'name': loop.nameString(),
                    'supply': supply_columns(supply),
                    'demand': demand_branch_lists(decompose_demand_plant(loop))})
    return out


def plant_kind(decomp):
    """Classify a plant loop by the equipment on its (decomposed) supply side."""
    kinds = [cell['kind'] for cell in decomp_cells(decomp)]
    if 'water_heater' in kinds:
        return 'shw'
    if 'tower' in kinds:
        return 'condenser'
    if 'chiller' in kinds:
        return 'chilled_water'
    if 'boiler' in kinds:
        return 'hot_water'

    return 'condenser'  # heat-pump / WSHP condenser loops have neither boiler nor chiller


def decomp_cells(decomp):
    """Every cell of a decomposed side (pre-series + parallel branches + post-series)."""
    return decomp['pre'] + [c for branch in decomp['branches'] for c in branch] + decomp['post']


def air_demand(loop):
    """An air loop serves thermal zones. Consistent with the "don't collapse"
    principle, its demand is drawn as ONE branch PER served zone (the diagram is
    built on 1 or 2 zones), each branch showing that zone's air terminal plus
    its ZoneHVAC* equipment. Returns one dict per zone:
    { 'kind': 'zone', 'zone_name':, 'terminal':, 'equipment': [...], 'tooltip': }."""
    try:
        zones = sorted_by_name(loop.thermalZones())
    except Exception:
        zones = []
    out = []
    for zone in zones:
        try:
            name = zone.nameString()
        except Exception:
            name = ''
        terminal = zone_terminal(zone)
        equipment = zone_hvac_equipment(zone)
        tip = ['Served thermal zone', f'Zone: {truncate(name, 40)}']
        if terminal:
            tip.append(f"Terminal: {terminal['label']}")
        for e in equipment:
            tip.append(f"Zone equipment: {e['label']}")
        out.append({'kind': 'zone', 'zone_name': name, 'terminal': terminal,
                    'equipment': equipment, 'tooltip': '\n'.join(tip)})
    return out


def zone_terminal(zone):
    """The air terminal serving a zone (from airLoopHVACTerminal, or the terminal
    object among the zone's equipment). Guarded — returns None if none."""
    try:
        obj = None
        if hasattr(zone, 'airLoopHVACTerminal'):
            o = zone.airLoopHVACTerminal()
            if hasattr(o, 'is_initialized') and o.is_initialized():
                obj = o.get()
        if obj is None:
            for e in zone.equipment():
                if re.search(r'AirTerminal', e.iddObjectType().valueName()):
                    obj = e
                    break
        if obj is None:
            return None

        idd = obj.iddObjectType().valueName()
        try:
            name = obj.nameString()
        except Exception:
            name = ''
        label = terminal_label(idd, obj)
        tip = [f'Air terminal: {label}', f'Type: {clean_idd(idd)}']
        if str(name) != '':
            tip.append(f'Name: {truncate(name, 48)}')
        return {'label': label, 'idd': idd, 'name': name,
                'tooltip': '\n'.join(tip)}
    except Exception:
        return None


def terminal_label(idd_name, terminal=None):
    if terminal is not None and re.search(r'CooledBeam', idd_name):
        cooled_beam = terminal.to_AirTerminalSingleDuctConstantVolumeCooledBeam()
        if cooled_beam.is_initialized():
            return f'{cooled_beam.get().cooledBeamType()} chilled-beam terminal'
    for regex, label in TERMINAL_KINDS:
        if re.search(regex, idd_name):
            return label
    return 'Air terminal'


def zone_hvac_equipment(zone):
    """Deduped labels + counts of the ZoneHVAC* units in one zone (its container rows)."""
    try:
        counts = {}
        order = []
        rep = {}
        for equip in zone.equipment():
            idd = equip.iddObjectType().valueName()
            label = zone_equipment_label(idd)
            if label is None:
                continue

            if label not in counts:
                order.append(label)
                counts[label] = 0
            counts[label] += 1
            rep.setdefault(label, idd)
        out = []
        for label in order:
            tip = '\n'.join([f'Zone equipment: {label}', f'Type: {clean_idd(rep[label])}',
                             f'{counts[label]} in this zone'])
            out.append({'label': label, 'count': counts[label], 'tooltip': tip,
                        'idd': rep[label]})
        return out
    except Exception:
        return []


def demand_cell(component):
    """Build one drawable DEMAND cell for a served component, or None for anything
    not drawn (nodes, connectors, pipes, unclassified — so a bypass branch of
    bare pipe yields no cell and its branch is dropped). On a DEMAND side a
    chiller means its CONDENSER is the load (a condenser-water loop cooling the
    chillers) and a water-to-water heat pump means its SOURCE side — so these
    surface as loads, suffixed "(condenser)"/"(source)". Zone-contained coils
    (four-pipe fan coil, water-source heat pump, hydronic baseboard) carry a
    "— <Zone>" suffix tracing where the coil lives. Same cell shape as a supply
    cell so the two sides share the renderer."""
    try:
        if not is_real(component):
            return None

        idd = component.iddObjectType().valueName()
        name = component_name(component)
        spec = demand_spec(component, idd, name)
        if spec is None:
            return classify_component(component)  # air-handler coils, HX, ... (None for pipes)

        tip = [f"{spec['label']} (served load)", f'Type: {clean_idd(idd)}']
        if name != '':
            tip.append(f'Served: {truncate(name, 48)}')
        return {'kind': spec['kind'], 'name': name, 'idd': idd, 'label': spec['label'],
                'tooltip': '\n'.join(tip)}
    except Exception:
        return None


def demand_spec(component, idd, name):
    """The kind + specific label for a served demand component, or None to defer to
    the generic supply classifier (air-handler water coils, heat exchangers)."""
    # A chiller on a demand side = its condenser being cooled by this loop;
    # reuse the supply-side compressor-type parse, suffixed "(condenser)".
    if re.search(r'Chiller', idd):
        return {'kind': 'chiller', 'label': f'{chiller_label(name)} (condenser)'}
    # A water-to-water / plant-loop heat pump on a demand side = its source side.
    if re.search(r'HeatPump_WaterToWater|HeatPump_PlantLoop_EIR', idd):
        return {'kind': 'heat_pump', 'label': 'Heat pump (source)'}

    if re.search(r'Coil_Heating_Water_Baseboard', idd):
        return zone_or_group(component, 'baseboard', 'Baseboard (hydronic)')
    if re.search(r'Coil_Cooling_CooledBeam', idd):
        return zone_or_group(
            component, 'cooling_coil', 'Cooled-beam cooling coil')
    if re.search(r'WaterUse_Connections', idd):
        return {'kind': 'water_use', 'label': 'Water use'}
    if re.search(r'WaterToAirHeatPump|WaterToWaterHeatPump', idd):
        return zone_or_group(component, 'heat_pump_coil', 'Heat-pump coil')

    if re.search(r'Coil_(Heating|Cooling)_Water', idd):
        z = zone_of(component)
        if z:
            return {'kind': 'fan_coil', 'label': f'Fan-coil coil — {z}'}
        if re.search(r'Cooling', idd):
            return {'kind': 'cooling_coil', 'label': 'Cooling coil (air handler)'}

        return {'kind': 'heating_coil', 'label': 'Heating coil (air handler)'}

    return None


def zone_or_group(component, kind, base):
    """A zone-contained coil is labelled with its zone ("Fan-coil coil — Thermal
    Zone 1"), so the diagram shows WHERE each coil is; a coil not in a zone
    keeps the bare label."""
    zone = zone_of(component)
    return {'kind': kind, 'label': f'{base} — {zone}' if zone else base}


def zone_of(component):
    """The thermal-zone name a demand coil lives in, traced through its container
    ZoneHVAC unit (four-pipe fan coil, water-source heat pump, baseboard), or
    None for an air-handler coil (whose container is an HVACComponent, not a
    zone). demandComponents yields bare ModelObjects, so cast up first. Guarded."""
    try:
        if not hasattr(component, 'to_HVACComponent'):
            return None

        hvac = component.to_HVACComponent()
        if not hvac.is_initialized():
            return None

        hvac_component = hvac.get()
        cz = hvac_component.containingZoneHVACComponent()
        if not cz.is_initialized():
            container = hvac_component.containingHVACComponent()
            if not container.is_initialized():
                return None
            terminal = container.get()
            if hasattr(terminal, 'thermalZone'):
                tz = terminal.thermalZone()
                return tz.get().nameString() if tz.is_initialized() else None
            for zone in component.model().getThermalZones():
                zone_terminal = zone.airLoopHVACTerminal()
                if (zone_terminal.is_initialized()
                        and zone_terminal.get().handle() == terminal.handle()):
                    return zone.nameString()
            return None

        tz = cz.get().thermalZone()
        return tz.get().nameString() if tz.is_initialized() else None
    except Exception:
        return None


def component_name(component):
    try:
        return component.nameString()
    except Exception:
        return ''


# ---- loop decomposition (faithful to OpenStudio App GridItem.cpp) ----
# Each loop side is decomposed by walking its ACTUAL branch structure through
# the OpenStudio Model API (never by classifying a flat component list): a
# PRE-series run before the splitter, one PARALLEL branch per non-empty
# splitter outlet, and a POST-series run after the mixer. This mirrors the
# OpenStudio Application's SupplySideItem/DemandSideItem + HorizontalBranchGroup
# decomposition, so two boilers/chillers are two branches, a condenser demand's
# two chillers are two branches, and zone coils are one branch each — with NO
# counting, grouping, or collapse anywhere.

def is_real(component):
    """`is_real`: mirrors GridItem.cpp `isNotSplitterMixerNodesPred` — a component
    is part of the drawn topology iff its iddObjectType is NOT a Node, Splitter,
    Mixer, or Connector. (Pipes pass this test but yield no drawable CELL — the
    cell builders return None for them — so a bare-pipe bypass branch is empty
    and dropped.)"""
    try:
        return re.search(r'Node|Connector_Splitter|Connector_Mixer|ZoneSplitter|ZoneMixer',
                         component.iddObjectType().valueName()) is None
    except Exception:
        return False


def decompose_side(splitter, mixer, whole, pre, post, branch_walk, cell_fn):
    """Decompose one loop side into {'pre':, 'branches':, 'post':}. `branch_walk`
    walks the series of one branch (splitter outlet -> mixer); `whole`/`pre`/`post`
    are the ordered component lists for the single-path, before-splitter, and
    after-mixer runs; `cell_fn` maps a component to a drawable cell (None = not
    drawn). If the splitter/mixer yield <= 1 non-empty branch, the side is a
    single series path (pre = the whole side); otherwise it is genuinely
    parallel equipment."""
    branches = []
    for outlet in splitter.outletModelObjects():
        hvac = outlet.to_HVACComponent()
        if not hvac.is_initialized():
            continue

        cells = [cell for cell in (cell_fn(c) for c in branch_walk(hvac.get(), mixer)
                                   if is_real(c))
                 if cell is not None]
        if cells:
            branches.append(cells)
    if len(branches) <= 1:
        return {'pre': real_cells(whole, cell_fn), 'branches': [], 'post': []}

    return {'pre': real_cells(pre, cell_fn), 'branches': branches,
            'post': real_cells(post, cell_fn)}


def real_cells(components, cell_fn):
    """The drawable cells of an ordered component list (is_real components mapped
    through the cell builder, dropping nodes/connectors/pipes/unclassified)."""
    return [cell for cell in (cell_fn(c) for c in components if is_real(c))
            if cell is not None]


def decompose_supply_plant(loop):
    """A plant loop's SUPPLY side: pump(s) before the splitter, parallel equipment
    branches (two chillers/boilers, or a single heat pump / district source),
    equipment after the mixer."""
    try:
        splitter = loop.supplySplitter()
        mixer = loop.supplyMixer()
        return decompose_side(splitter, mixer,
                              loop.supplyComponents(),
                              loop.supplyComponents(loop.supplyInletNode(), splitter),
                              loop.supplyComponents(mixer, loop.supplyOutletNode()),
                              lambda start, mix: loop.supplyComponents(start, mix),
                              classify_component)
    except Exception:
        return {'pre': real_cells(loop.supplyComponents(), classify_component),
                'branches': [], 'post': []}


def decompose_demand_plant(loop):
    """A plant loop's DEMAND side: each served load (an air-handler coil, or a
    zone-level fan-coil / baseboard coil, or a cooled chiller condenser / heat
    pump source) is its OWN parallel branch — straight from the demand splitter's
    outlets, never counted or collapsed."""
    try:
        splitter = loop.demandSplitter()
        mixer = loop.demandMixer()
        return decompose_side(splitter, mixer,
                              loop.demandComponents(),
                              loop.demandComponents(loop.demandInletNode(), splitter),
                              loop.demandComponents(mixer, loop.demandOutletNode()),
                              lambda start, mix: loop.demandComponents(start, mix),
                              demand_cell)
    except Exception:
        return {'pre': real_cells(loop.demandComponents(), demand_cell),
                'branches': [], 'post': []}


def decompose_air_supply(loop):
    """Decompose a single-path supply or the two parallel decks of a dual duct."""
    if loop.isDualDuct():
        splitter = loop.supplySplitter()
        if splitter.is_initialized():
            splitter = splitter.get()
            pre = real_cells(
                loop.supplyComponents(loop.supplyInletNode(), splitter),
                classify_component)
            branches = [
                real_cells(
                    loop.supplyComponents(branch_inlet, deck_outlet),
                    classify_component)
                for branch_inlet, deck_outlet
                in zip(loop.supplySplitterOutletNodes(),
                       loop.supplyOutletNodes())
            ]
            return {'pre': pre, 'branches': branches, 'post': []}

    # AirLoopHVACUnitarySystem containers (staged NECB reference systems) are
    # expanded to the fan and coils they hold.
    return {'pre': real_cells(coils.supply_components(loop), classify_component),
            'branches': [], 'post': []}


def supply_columns(decomp):
    """Flatten a decomposition into ordered supply COLUMNS for the renderer: the
    pre-series cells and post-series cells are single-cell columns; the parallel
    branches (if any) are one stacked column of branch series."""
    cols = [{'cells': [cell]} for cell in decomp['pre']]
    if decomp['branches']:
        cols.append({'parallel': True, 'branches': decomp['branches']})
    cols.extend({'cells': [cell]} for cell in decomp['post'])
    return cols


def demand_branch_lists(decomp):
    """Flatten a demand decomposition into a list of demand BRANCHES (each a series
    of cells) for the demand stack: the parallel branches when present, else the
    single series path as one branch (empty => "No loads")."""
    if decomp['branches']:
        return decomp['branches']

    return [] if not decomp['pre'] else [decomp['pre']]


def classify_component(component):
    """Classify + label one supply component, or None for unclassified nodes/pipes."""
    idd = component.iddObjectType().valueName()
    kind = classify(idd)
    if kind is None:
        return None

    try:
        name = component.nameString()
    except Exception:
        name = ''
    return {'kind': kind, 'name': name, 'idd': idd, 'label': component_label(idd, name),
            'tooltip': component_tooltip(component, kind, idd, name)}


def classify(idd_name):
    for kind, regex in COMPONENT_KINDS:
        if re.search(regex, idd_name):
            return kind
    return None


def component_label(idd, name=''):
    """The SPECIFIC human label for a component, reflecting its exact type rather
    than the coarse kind — the whole point of the extraction fix. Coils split by
    DX/electric/gas/water/heat-pump; fans and pumps by control type; chillers by
    compressor type parsed from the object NAME (the fan-coil and VAV systems
    differ ONLY by chiller type); boilers by Primary/Secondary; heat pumps vs
    pumps; district heating vs cooling. Falls back to the coarse kind label."""
    if re.search(r'Coil_Heating_DX', idd):
        return 'DX heating coil'
    if re.search(r'Coil_Heating_WaterToAirHeatPump', idd):
        return 'Heat-pump heating coil'
    if re.search(r'Coil_Heating_Water', idd):
        return 'Hot-water heating coil'
    if re.search(r'Coil_Heating_Electric', idd):
        return 'Electric heating coil'
    if re.search(r'Coil_Heating_Gas', idd):
        return 'Gas heating coil'
    if re.search(r'Coil_Cooling_DX', idd):
        return 'DX cooling coil'
    if re.search(r'Coil_Cooling_CooledBeam', idd):
        return 'Cooled-beam cooling coil'
    if re.search(r'Coil_Cooling_WaterToAirHeatPump', idd):
        return 'Heat-pump cooling coil'
    if re.search(r'Coil_Cooling_Water', idd):
        return 'Chilled-water cooling coil'
    if re.search(r'HeatPump.*Cooling', idd):
        return 'Heat pump (cooling)'
    if re.search(r'HeatPump.*Heating', idd):
        return 'Heat pump (heating)'
    if re.search(r'HeatPump', idd):
        return 'Heat pump'
    if re.search(r'DistrictHeating', idd):
        return 'District heating'
    if re.search(r'DistrictCooling', idd):
        return 'District cooling'
    if re.search(r'Boiler', idd):
        return boiler_label(name)
    if re.search(r'Chiller', idd):
        return chiller_label(name)
    if re.search(r'Fan_ConstantVolume', idd):
        return 'Constant-volume fan'
    if re.search(r'Fan_VariableVolume', idd):
        return 'Variable-volume fan'
    if re.search(r'Fan_OnOff', idd):
        return 'On/off fan'
    if re.search(r'Fan_SystemModel', idd):
        return 'Fan (system model)'
    if re.search(r'HeaderedPumps', idd):
        return 'Headered pumps'
    if re.search(r'Pump_VariableSpeed', idd):
        return 'Variable-speed pump'
    if re.search(r'Pump_ConstantSpeed', idd):
        return 'Constant-speed pump'
    return KIND_LABELS.get(classify(idd), 'Component')


def boiler_label(name):
    """Boiler label from the object name: NECB builds a lead/lag pair named
    "Primary Boiler" / "Secondary Boiler"."""
    if re.search(r'primary', name, re.I):
        return 'Primary boiler'
    if re.search(r'secondary', name, re.I):
        return 'Secondary boiler'

    return 'Boiler'


def chiller_label(name):
    """Chiller label from the compressor type encoded in the object name — the only
    thing that distinguishes the 16 fan-coil and 18 VAV chiller variants."""
    if re.search(r'centrifugal', name, re.I):
        return 'Centrifugal chiller'
    if re.search(r'reciprocat', name, re.I):
        return 'Reciprocating chiller'
    if re.search(r'screw', name, re.I):
        return 'Rotary-screw chiller'
    if re.search(r'scroll', name, re.I):
        return 'Scroll chiller'

    return 'Chiller'


# --------------------------------------------------------- tooltip attrs
# Cheap, sizing-free attribute reads for the hover tooltip. Every getter is
# guarded — extraction must never raise.

def clean_idd(idd):
    return re.sub(r'\AOS[_:]', '', str(idd)).replace('_', ' ').strip()


def component_tooltip(component, kind, idd, name=None):
    if name is None:
        try:
            name = component.nameString()
        except Exception:
            name = ''
    # First line = the SPECIFIC label; the full iddObjectType + object name are
    # kept below so the hover tooltip always carries the raw truth.
    lines = [component_label(idd, name), f'Type: {clean_idd(idd)}']
    if str(name) != '':
        lines.append(f'Name: {truncate(name, 48)}')
    for k, v in component_attrs(component, kind, name).items():
        lines.append(f'{k}: {v}')
    return '\n'.join(lines)


def component_attrs(component, kind, name):
    attrs = {}
    add_opt_attr(attrs, 'Fuel', component, 'to_BoilerHotWater', 'fuelType')
    add_opt_attr(attrs, 'Fuel', component, 'to_CoilHeatingGas', 'fuelType')
    add_opt_attr(attrs, 'Fuel', component, 'to_WaterHeaterMixed', 'heaterFuelType')
    add_flag_attr(attrs, 'Fuel', 'Electricity', component, 'to_CoilHeatingElectric')
    if kind == 'fan':
        type_ = fan_type(component)
        if type_:
            attrs['Control'] = type_
    if kind == 'chiller':
        if re.search(r'air.?cool', name, re.I):
            attrs['Condenser'] = 'air-cooled'
        if re.search(r'water.?cool', name, re.I):
            attrs['Condenser'] = 'water-cooled'
    return attrs


def add_opt_attr(attrs, key, component, caster, getter):
    try:
        if key in attrs:
            return
        if not hasattr(component, caster):
            return

        o = getattr(component, caster)()
        if not (hasattr(o, 'is_initialized') and o.is_initialized()):
            return

        obj = o.get()
        if not hasattr(obj, getter):
            return

        val = str(getattr(obj, getter)())
        if val != '':
            attrs[key] = val
    except Exception:
        pass


def add_flag_attr(attrs, key, value, component, caster):
    try:
        if key in attrs:
            return
        if not hasattr(component, caster):
            return

        o = getattr(component, caster)()
        if hasattr(o, 'is_initialized') and o.is_initialized():
            attrs[key] = value
    except Exception:
        pass


def fan_type(component):
    try:
        for type_ in ['VariableVolume', 'ConstantVolume', 'OnOff', 'SystemModel']:
            caster = f'to_Fan{type_}'
            if not hasattr(component, caster):
                continue

            o = getattr(component, caster)()
            if hasattr(o, 'is_initialized') and o.is_initialized():
                return re.sub(r'([a-z])([A-Z])', r'\1 \2', type_)
        return None
    except Exception:
        return None


def zone_equipment(zones):
    """Per-zone equipment — NOT collapsed across zones. Each built zone keeps its
    own ZoneHVAC* units (same shape as an air-demand zone), so the Zone
    equipment tab shows one container per zone instead of one aggregated count.
    :return: [{ 'zone_name':, 'equipment':, 'tooltip': }] ordered as encountered"""
    out = []
    for zone in zones:
        try:
            name = zone.nameString()
        except Exception:
            name = ''
        equipment = zone_hvac_equipment(zone)
        if not equipment:
            continue

        tip = [f'Zone: {truncate(name, 40)}']
        for e in equipment:
            tip.append(f"Zone equipment: {e['label']}")
        out.append({'zone_name': name, 'equipment': equipment, 'tooltip': '\n'.join(tip)})
    return out


def zone_equipment_label(idd_name):
    for regex, label in ZONE_EQUIPMENT:
        if re.search(regex, idd_name):
            return label
    return None


def truncate(string, max_len):
    s = '' if string is None else str(string)
    return f'{s[:max_len - 1]}…' if len(s) > max_len else s
