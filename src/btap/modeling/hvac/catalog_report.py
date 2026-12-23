"""Self-contained HTML catalog of EVERY system this gem can build. For each
catalog row the system is actually BUILT on the bundled 5-zone fixture and
its real topology is extracted, so the diagrams cannot drift from what the
builders assemble ("build-and-extract", never hand-drawn schematics).

UX: a master-detail single page. A sticky, searchable left sidebar lists all
systems grouped by family; the right pane shows ONLY the selected system,
with one TAB per loop (plus a zone-equipment tab). Every system's full detail
is embedded but hidden — selection/tab switching is plain inline JS, so the
file stays one self-contained document.

Loops are drawn as a VERTICAL CASCADE matching the OpenStudio Application's
own GridItem.cpp layout: the SUPPLY equipment as a horizontal row on TOP, a
labelled center connector band ("Supply Equipment" / "Demand Equipment"),
then the DEMAND side on the BOTTOM as a splitter -> parallel branches stacked
vertically -> mixer, closed by left/right risers with flow arrows so it reads
as circulation. Every component + demand cell carries a native SVG <title>
for a hover tooltip.

The whole report is one self-contained document: inline CSS, inline SVG and
inline JS, no external requests of any kind (no CDN, no <link>, no remote
src/href/@import/url(), no web fonts) — a test asserts this. Inline <script>
and <style> make no network requests and are the mechanism here.

This file deliberately mirrors the approach of btap-necb's
report/{model_query,svg,diagrams,html}.rb but is REIMPLEMENTED self-contained
here: this gem sits BELOW btap-necb in the dependency graph and
must not depend on it.
"""

from __future__ import annotations

import json
import math
import re
from importlib import resources
from pathlib import Path

import openstudio

from btap._compat import esc, ruby_round, sorted_by_name
from btap.modeling.hvac import builder, catalog, taxonomy
from btap.modeling.hvac.catalog_icons import ICON_DATA, ICON_FOR_IDD
from btap.modeling.hvac.components import coils

# The bundled 5-zone seed model. It is RUNTIME-owned (shipped inside the
# package, as the gem now ships it under lib/), not a test fixture reached by
# walking out of the install: the previous path resolved outside the package
# and simply did not exist in a built wheel, where it degraded into a report
# with 97 "diagram unavailable" cards instead of failing. Resolved through the
# package so it works identically from a source tree and from a wheel.
FIXTURE = str(resources.files('btap.modeling.hvac') / 'data' / '5ZoneNoHVAC.osm')

# ---- component classification (mirrors necb ModelQuery::COMPONENT_KINDS) ----
# Order matters: the FIRST matching regex wins, so specific rules precede
# broad ones. In particular 'heat_pump' (plant/water-source heat pumps) MUST
# precede 'pump' — every "HeatPump_*" idd contains the substring "Pump", so a
# bare /Pump/ rule would otherwise swallow the heat pump and hide it. The
# 'pump' rule is anchored to real pump classes (^OS_Pump / ^OS_HeaderedPumps)
# so it never catches a HeatPump.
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
    ('heat_pump',    r'HeatPump_WaterToWater|HeatPump_PlantLoop_EIR|HeatPump_WaterToAir'
                     r'|HeatPump_AirToWater|CentralHeatPumpSystem'),
    ('storage',      r'ThermalStorage'),
    ('solar',        r'SolarCollector'),
    ('district',     r'DistrictHeating|DistrictCooling'),
    ('pump',         r'^OS_Pump|^OS_HeaderedPumps'),
    ('pipe',         r'^OS_Pipe_'),
    ('duct',         r'^OS_Duct$'),
]

KIND_LABELS = {
    'oa': 'Outdoor air', 'hx': 'Heat recovery', 'cooling_coil': 'Cooling coil',
    'heating_coil': 'Heating coil', 'fan': 'Fan', 'boiler': 'Boiler',
    'water_heater': 'Water heater', 'chiller': 'Chiller', 'tower': 'Cooling tower',
    'pump': 'Pump', 'heat_pump': 'Heat pump', 'district': 'District energy',
    'storage': 'Thermal storage', 'solar': 'Solar collector', 'pipe': 'Pipe',
    'duct': 'Duct',
    'zone': 'Thermal zone', 'other': 'Component',
    # Plant-demand load groups + air-loop zone-level rows.
    'baseboard': 'Baseboard (hydronic)', 'fan_coil': 'Fan-coil coil',
    'heat_pump_coil': 'Heat-pump coil', 'water_use': 'Water use',
    'terminal': 'Air terminal',
}

# Per-kind fill colors for component glyphs.
KIND_COLORS = {
    'oa': '#7fb3d5', 'hx': '#a569bd', 'cooling_coil': '#5dade2', 'heating_coil': '#e59866',
    'fan': '#82e0aa', 'boiler': '#e57373', 'water_heater': '#e59866', 'chiller': '#5dade2',
    'tower': '#76d7c4', 'pump': '#f7dc6f', 'heat_pump': '#48c9b0', 'district': '#bb8fce',
    'storage': '#85c1e9', 'solar': '#f8c471', 'pipe': '#d5d8dc',
    'duct': '#d5d8dc',
    'zone': '#d6dbdf', 'other': '#d5d8dc',
    'baseboard': '#e59866', 'fan_coil': '#82e0aa', 'heat_pump_coil': '#76d7c4',
    'water_use': '#7fb3d5', 'terminal': '#aeb6bf',
}

# Loop track accent colors, keyed by loop kind (spec-mandated hues).
LOOP_COLORS = {
    'air': '#2874a6', 'hot_water': '#c0392b', 'chilled_water': '#17a2b8',
    'condenser': '#16a085', 'shw': '#8e44ad',
}

LOOP_LABELS = {
    'air': 'Air loop', 'hot_water': 'Hot water loop', 'chilled_water': 'Chilled water loop',
    'condenser': 'Condenser loop', 'shw': 'Service water loop',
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



# ------------------------------------------------------------------ public

# Families whose systems are packaged/per-zone (one unit or air loop PER
# zone): building them across all fixture zones just replicates identical
# loops, so a single zone is the succinct, representative diagram. Every
# other family has a central air handler or plant genuinely serving many
# zones, so it keeps the full zone set to show that.
SINGLE_ZONE_FAMILIES = ['psz', 'zone_terminal', 'baseboards', 'unit_heaters',
                        'furnace', 'evap_cooler', 'vrf']


def to_html(path=None, fixture=FIXTURE, annotate=None):
    """Build every catalog system on the fixture, extract its topology, and
    render the whole catalog as one self-contained HTML string.

    :param path: if given, the HTML is also written here
    :param fixture: the seed .osm (default: bundled 5ZoneNoHVAC)
    :param annotate: optional row -> [label, ...] the code layer supplies,
        e.g. which NECB reference System uses a row (btap.codes.necb)
    :return: the self-contained HTML document (str)
    """
    rows = catalog.rows()
    # Load + thermostat the fixture ONCE, then clone it per system. Reloading
    # the .osm from disk costs ~2.4 s each (OSM deserialization); an in-memory
    # clone costs ~6 ms — the difference between a ~4 min and a ~6 s run.
    base = prepared_base(fixture)
    cards = [build_card(row, base, annotate) for row in rows]
    html = assemble(cards)
    if path:
        Path(path).write_text(html, encoding='utf-8')
    return html


# ------------------------------------------------- reusable diagram API
# A REUSABLE, host-agnostic diagram bundle for ANY model. A consuming report
# (e.g. btap-necb's AHJ compliance report) drives its own proposed and
# reference models through this to get the SAME OpenStudio-App-style loop
# diagrams the catalog draws, without depending on catalog internals. Returns
# PLAIN dicts (inline-SVG strings + labels) and NEVER raises — on any failure
# it returns an empty bundle carrying the error message, so a host render can
# degrade gracefully. To resolve the diagrams' <use href="#icon-…"> refs the
# host must embed `icon_defs` ONCE per document and add `DIAGRAM_CSS` to its
# stylesheet.

def model_diagrams(model, editable=False):
    """:param model: openstudio.model.Model
    :param editable: when True, air-loop demand stacks end in a "+ Add zone"
        branch and each zone branch carries a remove control. Both are inert
        markup (data attributes only); the host binds and confirms the edits.
    :return: dict { 'loops': [{ 'kind':, 'label':, 'svg': }...],
                    'zone_equipment_svg': <svg str or None>, 'empty': <bool>,
                    'error': <str, only on failure> }"""
    try:
        zones = sorted_by_name(model.getThermalZones())
        topo = extract(model, zones, editable=editable)
        loops = []
        for loop in topo['air_loops'] + topo['plant_loops']:
            entry = {'kind': loop['kind'], 'label': loop_display_label(loop)}
            # An interactive host opens a many-branch demand side collapsed and
            # toggles between the two renderings; a static report draws it all.
            if editable and len(loop['demand'] or ()) > 1:
                entry['svg'] = loop_diagram_svg(loop, editable=True, collapsed=False)
                entry['svg_collapsed'] = loop_diagram_svg(loop, editable=True, collapsed=True)
            else:
                entry['svg'] = loop_diagram_svg(loop, editable=editable)
            loops.append(entry)
        zeq = topo['zone_equipment']
        # Editable output lists equipment-free zones so they can take a first
        # unit; they draw an add control but are not HVAC.
        has_equipment = any(entry['equipment'] for entry in zeq)
        return {'loops': loops,
                'zone_equipment_svg': zone_equipment_svg(zeq, editable=editable) if zeq else None,
                'empty': not loops and not has_equipment}
    except Exception as e:
        return {'loops': [], 'zone_equipment_svg': None, 'empty': True, 'error': str(e)}


def loop_display_label(loop):
    """A DESCRIPTIVE label for a loop, so a host's dropdown chooser can tell
    loops apart. Plant loops keep their kind label ("Hot water loop",
    "Chilled water loop", "Condenser loop"). An AIR loop instead names the
    zone(s) it serves — "Air loop — Thermal Zone 1" for a single-zone (PSZ)
    air handler, "Air loop (N zones)" for a multi-zone air handler — which
    resolves the ambiguous "Air loop / Air loop 2…" problem when several
    packaged single-zone units are listed together."""
    base = LOOP_LABELS.get(loop['kind'], 'Loop')
    if loop['kind'] != 'air':
        return base

    zones = [n for n in (d.get('zone_name') for d in (loop.get('demand') or []))
             if n is not None and str(n) != '']
    if len(zones) == 1:
        return f'{base} — {zones[0]}'
    if len(zones) == 0:
        return base
    return f'{base} ({len(zones)} zones)'


# The self-contained CSS subset a HOST document needs so the reused loop/zone
# diagrams render correctly outside the catalog page: the scroll container, the
# intrinsic-size svg override (so a host's own responsive `svg { width:100% }`
# rule does not stretch a diagram), and print break-avoidance. The catalog page
# keeps its own full CSS; this is only the diagram-relevant subset. Fully
# self-contained — no url()/@import/external references (a host's
# no-external-references test must still pass).
DIAGRAM_CSS = """.diagram { overflow-x: auto; break-inside: avoid; margin: .4rem 0 1rem; }
/* Render diagram SVGs at their intrinsic size (fixed box/gap constants) so a
   component box is the same physical size in every diagram and wide loops
   scroll horizontally instead of shrinking; this MUST win over any generic
   `svg { width: 100% }` rule in the host stylesheet. */
.diagram svg { width: auto; height: auto; max-width: none; display: block; }
.diagram .note { font-size: .82rem; color: #555; font-style: italic; margin: .3rem 0; }
"""

# -------------------------------------------------------- build & extract

def prepared_base(fixture):
    model = load_model(fixture)
    for z in model.getThermalZones():
        if z.thermostatSetpointDualSetpoint().is_initialized():
            continue

        z.setThermostatSetpointDualSetpoint(
            openstudio.model.ThermostatSetpointDualSetpoint(model))
    return model


def build_card(row, base, annotate=None):
    """:param base: the prepared fixture (openstudio.model.Model) to clone
    :param annotate: optional row -> [label, ...] from a code layer (NECB
        reference use); `btap.modeling` itself knows no code
    :return: card dict: row, display, facets, annotations, topology or
        diagram_error"""
    card = {'row': row, 'display': taxonomy.display(row),
            'facets': taxonomy.facets(row),
            'annotations': list(annotate(row)) if annotate else []}
    try:
        model = base.clone(True).to_Model()
        zones = sorted_by_name(model.getThermalZones())
        # Packaged/per-zone families replicate identical loops per zone, so one
        # zone is the representative diagram. Every other family has a central
        # handler/plant genuinely serving many zones — TWO zones is enough to show
        # that (and to render two demand branches) without a busy 5-zone diagram.
        zones = zones[:1] if row['family'] in SINGLE_ZONE_FAMILIES else zones[:2]
        # Which other plants this row accepts, asked of the builder's own
        # pre-teardown checks on the untouched clone (#261 step 5).
        card['plant_options'] = builder.plant_options(model, row['id'], zones)
        card['plant_combinations'] = builder.plant_combinations(
            model, row['id'], zones, card['plant_options'])
        builder.build_system(model, row['id'], zones)
        card['topology'] = extract(model, zones)
    except Exception as e:
        # Never crash the whole report over one odd build — render the card
        # without a diagram plus a small "diagram unavailable" note.
        card['diagram_error'] = str(e)
    return card


def load_model(fixture):
    """Load the seed model, refusing an unreadable path LOUDLY.

    This must never call ``.get()`` on an unchecked Optional. In the Python
    bindings ``OptionalModel.get()`` on an EMPTY optional returns an empty
    Model rather than raising (Ruby raises), so the whole catalog rendered 97
    "diagram unavailable" cards and returned a 1 MB document that looked like
    a report. Worse, ``.get()`` on other empty Optionals raises SystemError
    and leaves the C-level error indicator set, which can segfault the
    interpreter on a later unrelated call. Check first, always.
    """
    from btap._sdk import load_model as _checked_load
    try:
        return _checked_load(fixture)
    except ValueError as e:
        raise ValueError(
            f"catalog seed model could not be read: {fixture} "
            "(pass fixture=<path to a .osm with thermal zones>)") from e


def extract(model, zones, editable=False):
    """Extract a plain-dict topology snapshot (mirrors necb ModelQuery, extended
    with supply/demand split, per-component tooltip attributes, and zone
    equipment). Never raises."""
    return {
        'air_loops': air_loops(model, editable=editable),
        'plant_loops': plant_loops(model),
        'zone_equipment': zone_equipment(zones, editable=editable),
    }


def air_loops(model, editable=False):
    out = []
    for loop in sorted_by_name(model.getAirLoopHVACs()):
        # Air loops have a single supply air-handler path (typically no supply
        # splitter) — every real component becomes a series cell in flow order.
        supply = decompose_air_supply(loop)
        out.append({'kind': 'air', 'name': loop.nameString(),
                    'supply': supply_columns(supply),
                    'demand': air_demand(loop, editable=editable),
                    'demand_series': air_demand_series(loop),
                    'setpoints': unplaced_setpoints(loop, decomp_cells(supply)),
                    'nodes': loop_nodes(loop)})
    return out


def plant_loops(model):
    out = []
    for loop in sorted_by_name(model.getPlantLoops()):
        supply = decompose_supply_plant(loop)
        demand = decompose_demand_plant(loop)
        out.append({'kind': plant_kind(supply), 'name': loop.nameString(),
                    'supply': supply_columns(supply),
                    'demand': demand_branch_lists(demand),
                    'demand_series': demand_series(demand),
                    'setpoints': unplaced_setpoints(loop, decomp_cells(supply)),
                    'nodes': loop_nodes(loop)})
    return out


def loop_nodes(loop):
    """The real splitter/mixer objects behind a loop's drawn junction dots, as
    {role: {'handle':, 'name':, 'idd':}}, so each dot opens its object. An air
    loop's demand junctions are its zone splitter (the first, for dual duct) and
    zone mixer; a plant loop has a supply and a demand pair. Guarded."""
    def describe(item):
        if item is None:
            return None
        if hasattr(item, 'is_initialized'):
            if not item.is_initialized():
                return None
            item = item.get()
        return {'handle': str(item.handle()), 'name': component_name(item),
                'idd': item.iddObjectType().valueName()}

    getters = {
        'supply_splitter': 'supplySplitter', 'supply_mixer': 'supplyMixer',
        'demand_splitter': 'demandSplitter', 'demand_mixer': 'demandMixer',
    }
    air_loop = loop.to_AirLoopHVAC() if hasattr(loop, 'to_AirLoopHVAC') else None
    if air_loop is not None and air_loop.is_initialized():
        air_loop = air_loop.get()
        getters = {'supply_splitter': 'supplySplitter'}
    else:
        air_loop = None
    nodes = {}
    for role, getter in getters.items():
        try:
            nodes[role] = describe(getattr(loop, getter)())
        except Exception:
            nodes[role] = None
    if air_loop is not None:
        try:
            splitters = air_loop.zoneSplitters()
            nodes['demand_splitter'] = describe(splitters[0]) if len(splitters) else None
            nodes['demand_mixer'] = describe(air_loop.zoneMixer())
        except Exception:
            pass
    return {role: node for role, node in nodes.items() if node}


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


def air_demand(loop, editable=False):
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
        equipment = zone_hvac_equipment(zone, editable=editable)
        tip = ['Served thermal zone', f'Zone: {truncate(name, 40)}']
        if terminal:
            tip.append(f"Terminal: {terminal['label']}")
        for e in equipment:
            tip.append(f"Zone equipment: {e['label']}")
        plenums = zone_plenums(loop, zone)
        for plenum in plenums:
            tip.append(plenum['text'])
        out.append({'kind': 'zone', 'zone_name': name, 'zone_handle': str(zone.handle()),
                    'terminal': terminal, 'equipment': equipment, 'plenums': plenums,
                    'tooltip': '\n'.join(tip)})
    return out


def zone_plenums(loop, zone):
    """The supply plenum upstream of a served zone's terminal and the return
    plenum downstream of the zone, found by walking the loop's demand path
    (the SDK has no zone -> plenum getter). Each names the plenum zone, which
    is what a modeller sets. Guarded; [] when none."""
    found = []
    try:
        upstream = []
        for splitter in loop.zoneSplitters():
            upstream.extend(loop.demandComponents(splitter, zone))
        downstream = list(loop.demandComponents(zone, loop.zoneMixer()))
    except Exception:
        return found
    seen = set()
    for components, caster, role in (
            (upstream, 'to_AirLoopHVACSupplyPlenum', 'Supply plenum'),
            (downstream, 'to_AirLoopHVACReturnPlenum', 'Return plenum')):
        for component in components:
            plenum = getattr(component, caster)()
            if not plenum.is_initialized() or str(component.handle()) in seen:
                continue
            seen.add(str(component.handle()))
            plenum = plenum.get()
            plenum_zone = plenum.thermalZone()
            where = plenum_zone.get().nameString() if plenum_zone.is_initialized() else 'no zone'
            found.append({'role': role, 'text': f'{role}: {where}',
                          'handle': str(plenum.handle()),
                          'idd': plenum.iddObjectType().valueName()})
    return found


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
        return {'label': label, 'idd': idd, 'name': name, 'handle': str(obj.handle()),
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


def zone_hvac_equipment(zone, editable=False):
    """Deduped labels + counts of the ZoneHVAC* units in one zone (its container rows)."""
    try:
        if editable:
            return [
                {
                    'label': zone_equipment_label(equip.iddObjectType().valueName())
                    or clean_idd(equip.iddObjectType().valueName()),
                    'count': None,
                    'tooltip': f"Zone equipment: {clean_idd(equip.iddObjectType().valueName())}",
                    'idd': equip.iddObjectType().valueName(),
                    'handle': str(equip.handle()),
                }
                for equip in zone.equipment()
            ]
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
            rep.setdefault(label, (idd, str(equip.handle())))
        out = []
        for label in order:
            idd, handle = rep[label]
            tip = '\n'.join([f'Zone equipment: {label}', f'Type: {clean_idd(idd)}',
                             f'{counts[label]} in this zone'])
            out.append({'label': label, 'count': counts[label], 'tooltip': tip,
                        'idd': idd, 'handle': handle if counts[label] == 1 else None})
        return out
    except Exception:
        return []


def demand_cell(component):
    """Build one drawable DEMAND cell for a served component, or None for anything
    not drawn (nodes, connectors, NOT_DRAWN). On a DEMAND side a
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
            return classify_component(component)  # air-handler coils, HX, pipes ...

        tip = [f"{spec['label']} (served load)", f'Type: {clean_idd(idd)}']
        if name != '':
            tip.append(f'Served: {truncate(name, 48)}')
        return {'kind': spec['kind'], 'name': name, 'idd': idd, 'label': spec['label'],
                'handle': str(component.handle()),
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
    Mixer, or Connector. Pipes are drawn, so a plant loop's bypass is a branch
    of its own, as in the OpenStudio Application."""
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
    through the cell builder, dropping nodes, connectors and NOT_DRAWN)."""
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
            pre = supply_cells(
                loop.supplyComponents(loop.supplyInletNode(), splitter))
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
    return {'pre': supply_cells(coils.supply_components(loop)),
            'branches': [], 'post': []}


def supply_cells(components):
    """Air supply cells, with an outdoor-air system's own equipment drawn just
    before its box: the outdoor-air stream in flow order (outdoor -> mixer),
    then relief-only equipment. supplyComponents does not descend into the
    outdoor-air system, so without this an HRV, a preheat coil or a relief fan
    would be invisible."""
    cells = []
    for component in components:
        oa_system = component.to_AirLoopHVACOutdoorAirSystem()
        if oa_system.is_initialized():
            oa_system = oa_system.get()
            seen = set()
            for stream, prefix, title in (
                    (oa_system.oaComponents(), 'OA', 'Outdoor-air stream'),
                    (oa_system.reliefComponents(), 'Relief', 'Relief-air stream')):
                for part in stream:
                    handle = str(part.handle())
                    if handle in seen or not is_real(part):
                        continue
                    seen.add(handle)
                    cell = classify_component(part)
                    if cell is not None:
                        cell['label'] = f"{prefix}: {cell['label']}"
                        cell['tooltip'] = f"{title}\n{cell['tooltip']}"
                        cells.append(cell)
        cell = classify_component(component) if is_real(component) else None
        if cell is not None:
            cells.append(cell)
    return cells


def supply_columns(decomp):
    """Flatten a decomposition into ordered supply COLUMNS for the renderer: the
    pre-series cells and post-series cells are single-cell columns; the parallel
    branches (if any) are one stacked column of branch series."""
    cols = [{'cells': [cell]} for cell in decomp['pre']]
    if decomp['branches']:
        cols.append({'parallel': True, 'branches': decomp['branches']})
    cols.extend({'cells': [cell]} for cell in decomp['post'])
    return cols


def demand_series(decomp):
    """The demand side's series cells before its splitter and after its mixer
    (a demand inlet or outlet pipe). With no parallel branches the whole side
    is already the one branch, so there are none."""
    if not decomp['branches']:
        return {'pre': [], 'post': []}
    return {'pre': decomp['pre'], 'post': decomp['post']}


def air_demand_series(loop):
    """An air loop's demand equipment before its zone splitter and after its
    zone mixer (a duct). Guarded."""
    try:
        splitters = loop.zoneSplitters()
        if len(splitters) != 1:
            return {'pre': [], 'post': []}
        return {'pre': real_cells(loop.demandComponents(loop.demandInletNode(), splitters[0]),
                                  classify_component),
                'post': real_cells(loop.demandComponents(loop.zoneMixer(), loop.demandOutletNode()),
                                   classify_component)}
    except Exception:
        return {'pre': [], 'post': []}


def demand_branch_lists(decomp):
    """Flatten a demand decomposition into a list of demand BRANCHES (each a series
    of cells) for the demand stack: the parallel branches when present, else the
    single series path as one branch (empty => "No loads")."""
    if decomp['branches']:
        return decomp['branches']

    return [] if not decomp['pre'] else [decomp['pre']]


# Setpoint managers sit on nodes rather than in the flow path, so they are
# never a cell: each is drawn as a badge on its node (setpoint_badges).
NOT_DRAWN = r'SetpointManager'


def classify_component(component):
    """Classify + label one supply component, or None for a component that is
    not drawn (NOT_DRAWN). A type no kind recognises is still drawn, as a
    generic 'other' cell labelled with its type, so no equipment the SDK can
    put on a loop silently disappears from the diagram."""
    idd = component.iddObjectType().valueName()
    kind = classify(idd)
    if kind is None:
        if re.search(NOT_DRAWN, idd):
            return None
        kind = 'other'

    try:
        name = component.nameString()
    except Exception:
        name = ''
    return {'kind': kind, 'name': name, 'idd': idd, 'label': component_label(idd, name),
            'handle': str(component.handle()),
            'tooltip': component_tooltip(component, kind, idd, name),
            'setpoints': node_setpoints(outlet_node(component))}


# How each kind of component names the node it discharges into (air side for
# a water coil, supply air for heat recovery, the mixed-air node for an
# outdoor-air system).
_OUTLET_GETTERS = (('to_StraightComponent', 'outletModelObject'),
                   ('to_WaterToAirComponent', 'airOutletModelObject'),
                   ('to_AirToAirComponent', 'primaryAirOutletModelObject'),
                   ('to_AirLoopHVACOutdoorAirSystem', 'mixedAirModelObject'),
                   ('to_WaterToWaterComponent', 'supplyOutletModelObject'))


def outlet_node(component):
    """The node a component discharges into, or None. Guarded."""
    for cast, getter in _OUTLET_GETTERS:
        try:
            typed = getattr(component, cast)()
            if not typed.is_initialized():
                continue
            outlet = getattr(typed.get(), getter)()
            if outlet.is_initialized():
                node = outlet.get().to_Node()
                if node.is_initialized():
                    return node.get()
        except Exception:
            continue
    return None


def node_setpoints(node):
    """The setpoint managers on a node, described for a badge."""
    if node is None:
        return []
    try:
        managers = node.setpointManagers()
    except Exception:
        return []
    return [{'handle': str(manager.handle()), 'name': component_name(manager),
             'idd': manager.iddObjectType().valueName(), 'node': component_name(node)}
            for manager in managers]


def loop_setpoints(loop):
    """Every setpoint manager on any node of the loop, in loop order."""
    found = []
    try:
        components = loop.components()
    except Exception:
        return found
    for component in components:
        node = component.to_Node()
        if node.is_initialized():
            found.extend(node_setpoints(node.get()))
    return found


def unplaced_setpoints(loop, cells):
    """The loop's setpoint managers not already badged on a drawn cell's
    outlet (a mixer's outlet, a demand node), so they are drawn at the end of
    the supply row rather than left out."""
    placed = {sp['handle'] for cell in cells if cell for sp in cell.get('setpoints', ())}
    return [sp for sp in loop_setpoints(loop) if sp['handle'] not in placed]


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
    kind = classify(idd)
    if kind is None:
        return type_label(idd)
    return KIND_LABELS.get(kind, 'Component')


def type_label(idd):
    """A readable label for an otherwise unrecognised type:
    OS_ThermalStorage_ChilledWater_Stratified -> 'Thermal storage chilled
    water stratified'; acronyms such as HVAC keep their case."""
    spaced = re.sub(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])', ' ', clean_idd(idd))
    words = spaced.split()
    if not words:
        return 'Component'
    # Acronyms (HVAC, VAV, DX) keep their case; other words are sentence case.
    words = [words[0]] + [word if word.isupper() else word.lower() for word in words[1:]]
    return ' '.join(words)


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


def zone_equipment(zones, editable=False):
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
        equipment = zone_hvac_equipment(zone, editable=editable)
        if not equipment and not editable:
            continue

        tip = [f'Zone: {truncate(name, 40)}']
        for e in equipment:
            tip.append(f"Zone equipment: {e['label']}")
        out.append({
            'zone_name': name,
            'zone_handle': str(zone.handle()),
            'equipment': equipment,
            'tooltip': '\n'.join(tip),
        })
    return out


def zone_equipment_label(idd_name):
    for regex, label in ZONE_EQUIPMENT:
        if re.search(regex, idd_name):
            return label
    return None


# -------------------------------------------------------------- SVG utils
# Minimal inline-SVG primitives (mirrors necb Report::SVG). No external assets.
# `esc` (HTML-escape of &, <, > and ") is imported from btap._compat — exactly
# the Ruby module's four gsubs.

def open_svg(width, height, label):
    """Emit the svg at its NATURAL pixel size: explicit width/height ATTRIBUTES
    equal to the viewBox dimensions so it renders 1:1 (no stretch-to-fit). Box
    size and spacing are fixed constants (see CELL_W/CELL_H/CELL_HGAP), so a
    component box is the same physical size in every diagram; wide loops scroll."""
    return (f'<svg width="{r(width)}" height="{r(height)}" viewBox="0 0 {r(width)} {r(height)}" '
            f'role="img" aria-label="{esc(label)}" '
            'xmlns="http://www.w3.org/2000/svg" font-family="sans-serif" font-size="11">')


def svg_attrs(opts):
    return ''.join(' {}="{}"'.format(k.replace('_', '-'), esc(v)) for k, v in opts.items())


def svg_rect(x, y, w, h, fill, **opts):
    extra = svg_attrs(opts)
    return (f'<rect x="{r(x)}" y="{r(y)}" width="{r(max(w, 0))}" height="{r(h)}" '
            f'fill="{fill}"{extra}/>')


def svg_line(x1, y1, x2, y2, stroke, **opts):
    extra = svg_attrs(opts)
    return (f'<line x1="{r(x1)}" y1="{r(y1)}" x2="{r(x2)}" y2="{r(y2)}" '
            f'stroke="{stroke}"{extra}/>')


def svg_text(x, y, string, **opts):
    extra = svg_attrs(opts)
    return f'<text x="{r(x)}" y="{r(y)}"{extra}>{esc(string)}</text>'


def r(value):
    return ruby_round(value, 1)


# ------------------------------------------------------------- OS icons
# Real OpenStudio Application component icons (BSD-3-Clause), plus BTAP line
# art for the HVAC types the application never drew, extracted into
# ICON_DATA/ICON_FOR_IDD by scripts/build_hvac_icons.py. Each icon's data-URI is
# embedded EXACTLY ONCE in a hidden master <svg><defs> as a <symbol>; every
# component cell references it by id via <use href="#icon-…">, so ~1000 cells
# add ~40 tiny <use> tags, not ~40 fat data-URIs. See THIRD_PARTY_NOTICES.md.

def icon_defs():
    """The hidden master defs: one <symbol> per icon, the data-URI embedded once.
    :return: a zero-size inline <svg> defs block (str) to embed once per page"""
    syms = ''.join(
        '<symbol id="icon-{}" viewBox="0 0 {} {}" '.format(stem, info['w'], info['h'])
        + 'preserveAspectRatio="xMidYMid meet">'
        + '<image width="{}" height="{}" href="{}"/></symbol>'.format(
            info['w'], info['h'], info['data'])
        for stem, info in ICON_DATA.items())
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="0" height="0" aria-hidden="true" '
            f'style="position:absolute;width:0;height:0;overflow:hidden"><defs>{syms}</defs></svg>')


def icon_use(idd, x, y, size):
    """A <use> reference to the embedded icon for this idd, or None if none is
    mapped (caller then falls back to the hand-drawn glyph)."""
    stem = ICON_FOR_IDD.get(idd)
    if not (stem and stem in ICON_DATA):
        return None

    return f'<use href="#icon-{stem}" x="{r(x)}" y="{r(y)}" width="{r(size)}" height="{r(size)}"/>'


def component_mark(kind, idd, x, cy, size):
    """The mark drawn on the left of a component cell: the real OS App icon when
    one is mapped for the idd, else the hand-drawn glyph fallback. Centered in a
    `size`-wide box whose left edge is at `x`, vertically centered on `cy`."""
    return icon_use(idd, x, cy - size / 2.0, size) or glyph(kind, x + size / 2.0, cy)


# ---------------------------------------------------------------- glyphs

def glyph(kind, cx, cy):
    """Tiny hand-drawn component glyphs, centered in a box of the given width.
    Pure inline SVG paths/shapes — no icon fonts, no external images. Kept as the
    FALLBACK for any idd without an OS App icon (and used by the legend)."""
    if kind == 'oa':  # arrow pointing in
        return (f'<path d="M{r(cx - 8)} {r(cy)} H{r(cx + 5)} M{r(cx + 1)} {r(cy - 4)} '
                f'L{r(cx + 6)} {r(cy)} L{r(cx + 1)} {r(cy + 4)}" '
                'fill="none" stroke="#1b4f72" stroke-width="1.6"/>')
    if kind in ('cooling_coil', 'heating_coil'):  # zigzag coil
        pts = ' '.join(f'{r(cx - 9 + i * 3)},{r(cy + (-4 if i % 2 == 0 else 4))}'
                       for i in range(7))
        stroke = '#a04000' if kind == 'heating_coil' else '#1b4f72'
        return f'<polyline points="{pts}" fill="none" stroke="{stroke}" stroke-width="1.6"/>'
    if kind in ('fan', 'pump'):  # circle with a blade tick
        return (f'<circle cx="{r(cx)}" cy="{r(cy)}" r="7" fill="none" stroke="#145a32" stroke-width="1.6"/>'
                f'<line x1="{r(cx)}" y1="{r(cy)}" x2="{r(cx + 5)}" y2="{r(cy - 3)}" '
                'stroke="#145a32" stroke-width="1.6"/>')
    if kind == 'boiler':  # flame / up-triangle
        return (f'<path d="M{r(cx)} {r(cy - 7)} L{r(cx + 6)} {r(cy + 6)} '
                f'L{r(cx - 6)} {r(cy + 6)} Z" fill="#922b21"/>')
    if kind == 'chiller':  # snowflake
        s = 7
        return ('<g stroke="#154360" stroke-width="1.5">'
                f'<line x1="{r(cx - s)}" y1="{r(cy)}" x2="{r(cx + s)}" y2="{r(cy)}"/>'
                f'<line x1="{r(cx)}" y1="{r(cy - s)}" x2="{r(cx)}" y2="{r(cy + s)}"/>'
                f'<line x1="{r(cx - 5)}" y1="{r(cy - 5)}" x2="{r(cx + 5)}" y2="{r(cy + 5)}"/>'
                f'<line x1="{r(cx - 5)}" y1="{r(cy + 5)}" x2="{r(cx + 5)}" y2="{r(cy - 5)}"/></g>')
    if kind == 'tower':  # down chevrons (heat rejection)
        return (f'<path d="M{r(cx - 7)} {r(cy - 4)} L{r(cx)} {r(cy + 1)} L{r(cx + 7)} {r(cy - 4)} '
                f'M{r(cx - 7)} {r(cy + 1)} L{r(cx)} {r(cy + 6)} L{r(cx + 7)} {r(cy + 1)}" '
                'fill="none" stroke="#0e6251" stroke-width="1.6"/>')
    if kind == 'heat_pump':  # circle with up + down arrows (bidirectional heat transfer)
        return (f'<circle cx="{r(cx)}" cy="{r(cy)}" r="7.5" fill="none" stroke="#0b5345" stroke-width="1.5"/>'
                f'<path d="M{r(cx - 3)} {r(cy + 4)} V{r(cy - 4)} M{r(cx - 5)} {r(cy - 1)} '
                f'L{r(cx - 3)} {r(cy - 4)} L{r(cx - 1)} {r(cy - 1)}" '
                'fill="none" stroke="#0b5345" stroke-width="1.3"/>'
                f'<path d="M{r(cx + 3)} {r(cy - 4)} V{r(cy + 4)} M{r(cx + 1)} {r(cy + 1)} '
                f'L{r(cx + 3)} {r(cy + 4)} L{r(cx + 5)} {r(cy + 1)}" '
                'fill="none" stroke="#0b5345" stroke-width="1.3"/>')
    if kind == 'district':  # external plant: little building with a roof
        return (f'<rect x="{r(cx - 7)}" y="{r(cy - 1)}" width="14" height="7" '
                'fill="none" stroke="#6c3483" stroke-width="1.4"/>'
                f'<path d="M{r(cx - 8)} {r(cy - 1)} L{r(cx)} {r(cy - 7)} L{r(cx + 8)} {r(cy - 1)}" '
                'fill="none" stroke="#6c3483" stroke-width="1.4"/>')
    if kind == 'hx':  # diamond
        return (f'<path d="M{r(cx)} {r(cy - 7)} L{r(cx + 7)} {r(cy)} L{r(cx)} {r(cy + 7)} '
                f'L{r(cx - 7)} {r(cy)} Z" fill="none" stroke="#6c3483" stroke-width="1.6"/>')
    if kind == 'water_heater':
        return (f'<circle cx="{r(cx)}" cy="{r(cy)}" r="7" fill="none" stroke="#6c3483" stroke-width="1.6"/>'
                f'<line x1="{r(cx)}" y1="{r(cy - 4)}" x2="{r(cx)}" y2="{r(cy + 4)}" '
                'stroke="#6c3483" stroke-width="1.6"/>')
    if kind == 'zone':  # served-zone box with a divider
        return (f'<rect x="{r(cx - 7)}" y="{r(cy - 6)}" width="14" height="12" '
                'fill="none" stroke="#566573" stroke-width="1.4"/>'
                f'<line x1="{r(cx)}" y1="{r(cy - 6)}" x2="{r(cx)}" y2="{r(cy + 6)}" '
                'stroke="#566573" stroke-width="1"/>')
    if kind in ('terminal', 'fan_coil'):  # diffuser / terminal: down-pointing wedge
        return (f'<path d="M{r(cx - 7)} {r(cy - 5)} H{r(cx + 7)} L{r(cx)} {r(cy + 6)} Z" '
                'fill="none" stroke="#5d6d7e" stroke-width="1.5"/>')
    if kind == 'baseboard':  # low finned box
        return (f'<rect x="{r(cx - 8)}" y="{r(cy - 2)}" width="16" height="7" '
                'fill="none" stroke="#a04000" stroke-width="1.4"/>'
                f'<path d="M{r(cx - 6)} {r(cy - 2)} V{r(cy - 6)} M{r(cx)} {r(cy - 2)} '
                f'V{r(cy - 6)} M{r(cx + 6)} {r(cy - 2)} V{r(cy - 6)}" '
                'stroke="#a04000" stroke-width="1.2"/>')
    if kind in ('pipe', 'duct'):  # a short pipe or duct run
        return (f'<rect x="{r(cx - 8)}" y="{r(cy - 3)}" width="16" height="6" rx="2" '
                'fill="none" stroke="#566573" stroke-width="1.4"/>')
    if kind == 'water_use':  # tap / droplet
        return (f'<path d="M{r(cx)} {r(cy - 7)} C{r(cx + 6)} {r(cy)} {r(cx + 4)} {r(cy + 6)} '
                f'{r(cx)} {r(cy + 6)} C{r(cx - 4)} {r(cy + 6)} {r(cx - 6)} {r(cy)} '
                f'{r(cx)} {r(cy - 7)} Z" fill="none" stroke="#1b4f72" stroke-width="1.4"/>')
    return f'<circle cx="{r(cx)}" cy="{r(cy)}" r="5" fill="none" stroke="#555" stroke-width="1.4"/>'


# ------------------------------------------------------------- diagrams
# Each loop is drawn as a VERTICAL CASCADE matching the OpenStudio App's
# GridItem.cpp layout: the SUPPLY equipment as a horizontal row on TOP, a
# labelled center connector band, then the DEMAND side on the BOTTOM as a
# splitter -> parallel branches (stacked vertically) -> mixer, closed by
# left/right risers with flow arrows so it reads as circulation.

# Fixed pixel geometry mirroring the OS App's ~90px GridItem grid. Every
# constant is FIXED (never derived from component count or container width) so
# a cell is the same physical size in every diagram and wide/tall loops SCROLL
# in .diagram (overflow-x:auto) instead of rescaling.
GRID      = 90    # OS App grid cell (setGridPos*100 there; scaled here)
CELL_W    = 130   # component cell width
CELL_H    = 44    # component cell height
CELL_HGAP = 30    # gap between series cells (left -> right)
CELL_VGAP = 16    # gap between vertically-stacked parallel branches
NODE_R    = 6     # splitter / mixer / connection node radius (~15px in OS App)
BUS_TAP   = 24    # splitter/mixer bus stand-off from the branch content
BAND_H    = 58    # center connector band height (Supply/Demand labels + nodes)
ZONE_W    = 156   # air-demand zone cell width
ZHEAD_H   = 24    # zone cell header height
ZROW_H    = 18    # one zone-level row (equipment) inside the zone cell
ZONE_PAD  = 10    # zone cell bottom padding
PBR_W     = 202   # plant-demand branch cell width (fits zone-labelled coils on two lines)
EDGE      = 24    # closing-riser inset from the svg edge
EDGE_GAP  = 22    # gap between a closing riser and the content
PAD_TOP   = 14    # top padding above the supply row
HP_LABEL_H = 16   # extra top room for a heat-pump bracket's label
PAD_BOT   = 16    # bottom padding below the demand block


def loop_diagram_svg(loop, editable=False, collapsed=None):
    """Dispatch: air loops draw a zone branch on demand; plant loops draw the
    served loads as parallel demand branches. Both share the vertical cascade.
    `collapsed` True draws the demand branches as one summary branch with an
    expand toggle, False draws them all with a collapse toggle, and None (a
    static report) draws them all with no toggle."""
    if loop['kind'] == 'air':
        return air_loop_diagram(loop, editable=editable, collapsed=collapsed)
    return plant_loop_diagram(loop, collapsed=collapsed)


def air_loop_diagram(loop, editable=False, collapsed=None):
    """AIR loop cascade: SUPPLY row on top (OA + coils/fan/hx), then ONE demand
    branch PER served zone (splitter -> stacked zone branches -> mixer); each
    zone branch = [air terminal cell] -> [zone cell listing the zone's ZoneHVAC*
    equipment]. Single-zone systems show 1 branch, multi-zone show 2."""
    accent = LOOP_COLORS.get('air', '#555')
    supply = loop['supply'] if loop['supply'] else None
    specs = air_demand_branches(loop['demand'], accent, editable=editable)
    if collapsed:
        count = len(loop['demand'])
        summary = collapsed_branch_spec(CELL_W + CELL_HGAP + ZONE_W,
                                        f'{count} zones', accent)
        # The trailing "+ Add zone" branch stays reachable while collapsed.
        specs = [summary] + (specs[-1:] if editable else [])
    return render_cascade('Air loop diagram', accent, supply, specs,
                          nodes=loop.get('nodes'), series=loop.get('demand_series'),
                          setpoints=loop.get('setpoints'), toggle=collapsed)


def plant_loop_diagram(loop, collapsed=None):
    """PLANT loop cascade: SUPPLY row on top (pump -> boiler/chiller/tower/...,
    setpoint managers on their nodes), DEMAND on the bottom as splitter -> PARALLEL
    branch cells (one per served-load group, incl. zone-level baseboard /
    fan-coil coils) stacked vertically -> mixer."""
    accent = LOOP_COLORS.get(loop['kind'], '#555')
    supply = loop['supply'] if loop['supply'] else None
    label = f"{LOOP_LABELS.get(loop['kind'], 'Loop')} diagram"
    specs = plant_demand_branches(loop['demand'], accent)
    if collapsed:
        specs = [collapsed_branch_spec(PBR_W, f"{len(loop['demand'])} demand branches",
                                       accent)]
    return render_cascade(label, accent, supply, specs,
                          nodes=loop.get('nodes'), series=loop.get('demand_series'),
                          setpoints=loop.get('setpoints'), toggle=collapsed)


def collapsed_branch_spec(width, summary, accent):
    """The one branch a collapsed demand side shows: what it holds, and a
    control that expands it."""
    def render(cx, cy):
        y = cy - CELL_H / 2.0
        return ''.join([
            '<g class="diagram-toggle collapsed-branch" data-diagram-toggle="expand">',
            f'<title>Show all {esc(summary)}</title>',
            svg_rect(cx, y, width, CELL_H, '#ffffff', stroke=accent, rx=6, stroke_width=1.4),
            svg_text(cx + width / 2.0, cy + 4, f'{summary} \u2014 show all',
                     font_weight='bold', font_size=11, fill=accent, text_anchor='middle'),
            '</g>',
        ])
    return {'content_w': width, 'content_h': CELL_H, 'render': render}


def demand_toggle(x, y, expand, accent):
    """The small +/\u2212 beside a demand splitter or mixer that expands or
    collapses the branches between them."""
    action = 'expand' if expand else 'collapse'
    title = 'Show every demand branch' if expand else 'Collapse the demand branches'
    return ''.join([
        f'<g class="diagram-toggle" data-diagram-toggle="{action}"><title>{title}</title>',
        f'<circle cx="{r(x)}" cy="{r(y)}" r="7" fill="#ffffff" stroke="{accent}"'
        ' stroke-width="1.2"/>',
        svg_text(x, y + 4, '+' if expand else '\u2212', font_weight='bold', font_size=12,
                 fill=accent, text_anchor='middle'),
        '</g>',
    ])


def render_cascade(title, accent, supply, demand_specs, nodes=None, series=None,
                   setpoints=None, toggle=None):
    """Assemble a full cascade: measure the supply row and the demand stack, place
    supply on TOP and demand on the BOTTOM (padded to a shared content width and
    centered), then draw the center band and the closing risers between them."""
    sup = measure_supply(supply)
    dem = measure_demand(demand_specs, series)
    content_w = max(sup['w'], dem['w'])

    content_x0 = EDGE + EDGE_GAP
    left_riser_x = EDGE
    right_riser_x = content_x0 + content_w + EDGE_GAP
    svg_w = right_riser_x + EDGE
    center_x = content_x0 + content_w / 2.0

    supply_top = PAD_TOP + (HP_LABEL_H if sup['hp_spans'] else 0)
    supply_cy = supply_top + sup['h'] / 2.0
    band_top = supply_top + sup['h']
    demand_top = band_top + BAND_H
    svg_h = demand_top + dem['h'] + PAD_BOT

    supply_x0 = content_x0 + (content_w - sup['w']) / 2.0
    demand_x0 = content_x0 + (content_w - dem['w']) / 2.0

    nodes = nodes or {}
    s = draw_supply(sup, accent, supply_x0, supply_cy, nodes=nodes, setpoints=setpoints)
    d = draw_demand(dem, accent, demand_x0, demand_top, nodes=nodes, toggle=toggle)

    out = [open_svg(svg_w, svg_h, title)]
    out.extend(closing_risers(accent, left_riser_x, right_riser_x, s, d))
    out.extend(center_band(accent, center_x, band_top, demand_top))
    out.extend(s['parts'])
    out.extend(d['parts'])
    out.append('</svg>')
    return ''.join(out)


# ---- supply row (TOP) ----

def measure_supply(cols):
    """Measure the supply row: a mix of single-cell SERIES columns and a stacked
    PARALLEL column (genuinely parallel equipment, each branch itself a short
    left->right series). Columns may differ in width, so widths are summed; row
    height grows to fit the tallest parallel column."""
    if cols is None or not cols:
        cols = [{'cells': [None]}]
    dims = [supply_col_dims(col) for col in cols]
    return {'cols': cols, 'dims': dims, 'hp_spans': heat_pump_spans(cols),
            'w': sum(d[0] for d in dims) + (len(cols) - 1) * CELL_HGAP,
            'h': max(d[1] for d in dims)}


def heat_pump_spans(cols):
    """``[(first, last, label)]`` column indices of each air-source heat pump
    on a supply row: a DX cooling coil and a DX heating coil in ADJACENT
    series columns, either order. EnergyPlus has no single air-loop heat-pump
    object, so the two coils ARE the heat pump (one outdoor unit, two modes);
    drawn side by side they read as two unrelated units without a bracket
    (phylroy, 2026-11-30). The cold-climate rows name their coils _CCASHP."""
    def series(i):
        col = cols[i]
        return None if col.get('parallel') or not col.get('cells') else col['cells'][0]
    spans, i = [], 0
    while i + 1 < len(cols):
        a, b = series(i), series(i + 1)
        kinds = {c['idd'] for c in (a, b) if c}
        if (len(kinds) == 2 and any('Coil_Cooling_DX' in k for k in kinds)
                and any('Coil_Heating_DX' in k for k in kinds)):
            cold = any('CCASHP' in (c.get('name') or '').upper() for c in (a, b))
            spans.append((i, i + 1, 'Cold-climate air-source heat pump' if cold
                          else 'Air-source heat pump'))
            i += 2
            continue
        i += 1
    return spans


def supply_col_dims(col):
    """[width, height] of one supply column: a series cell is one CELL_W box; a
    parallel column is as wide as its longest branch series and as tall as its
    stacked branches."""
    if not col.get('parallel'):
        return [CELL_W, CELL_H]

    n = len(col['branches'])
    max_len = max(len(b) for b in col['branches'])
    return [max_len * CELL_W + (max_len - 1) * CELL_HGAP,
            n * CELL_H + (n - 1) * CELL_VGAP]


def draw_supply(sup, accent, x0, cy, nodes=None, setpoints=None):
    """Draw the supply row left->right in flow order. Series columns (one cell) are
    joined by horizontal pipes with flow arrows; a parallel column is drawn as
    its branch series stacked vertically between a splitter (left) and mixer
    (right) node — straight from the loop's real splitter, never from a count.
    Returns the row's inlet/outlet points for the closing risers."""
    parts = []
    inlet = None
    outlet = None
    prev_right = None
    col_x = x0
    col_xs = []
    for i, col in enumerate(sup['cols']):
        col_w = sup['dims'][i][0]
        col_xs.append(col_x)
        if col.get('parallel'):
            left_pt, right_pt = draw_supply_parallel(parts, col, accent, col_x, col_w, cy,
                                                     nodes=nodes or {})
        else:
            parts.append(supply_cell(col_x, cy - CELL_H / 2.0, col['cells'][0], accent))
            parts.append(cell_setpoints(col['cells'][0], col_x + CELL_W, cy, accent))
            left_pt = [col_x, cy]
            right_pt = [col_x + CELL_W, cy]
        if prev_right:
            parts.append(svg_line(prev_right[0], cy, left_pt[0], cy, accent, stroke_width=2))
            parts.append(flow_arrow((prev_right[0] + left_pt[0]) / 2.0, cy, 'right', accent))
        if inlet is None:
            inlet = left_pt
        outlet = right_pt
        prev_right = right_pt
        col_x += col_w + CELL_HGAP
    for first, last, label in sup.get('hp_spans', ()):
        left = col_xs[first] - 7
        right = col_xs[last] + sup['dims'][last][0] + 7
        top = cy - CELL_H / 2.0 - 7
        parts.append(
            '<g class="hp-bracket"><title>{}: the DX cooling and DX heating coils are one '
            'heat pump (one outdoor unit, cooling and heating modes)</title>'.format(esc(label))
            + svg_rect(left, top, right - left, CELL_H + 14, 'none', stroke=accent,
                       stroke_width=1.4, stroke_dasharray='5 3', rx=7)
            + svg_text(left + 4, top - 4, label, font_size=10, font_weight=600, fill=accent)
            + '</g>')
    if setpoints and outlet:
        parts.append(setpoint_badges(setpoints, outlet[0] + 11, cy, accent))
    return {'parts': parts, 'inlet': inlet, 'outlet': outlet}


def draw_supply_parallel(parts, col, accent, col_x, col_w, cy, nodes=None):
    """Draw a parallel supply column: N branches (each a left->right series of
    cells) stacked vertically between a splitter dot (left) and mixer dot
    (right). Returns the column's [left, right] connection points."""
    branches = col['branches']
    n = len(branches)
    col_h = n * CELL_H + (n - 1) * CELL_VGAP
    top = cy - col_h / 2.0
    sx = col_x - CELL_HGAP * 0.45
    mx = col_x + col_w + CELL_HGAP * 0.45
    for j, cells in enumerate(branches):
        cyj = top + j * (CELL_H + CELL_VGAP) + CELL_H / 2.0
        bx = col_x
        for k, branch_cell in enumerate(cells):
            if k > 0:
                parts.append(svg_line(bx - CELL_HGAP, cyj, bx, cyj, accent, stroke_width=1.4))
                parts.append(flow_arrow(bx - CELL_HGAP / 2.0, cyj, 'right', accent))
            parts.append(supply_cell(bx, cyj - CELL_H / 2.0, branch_cell, accent))
            parts.append(cell_setpoints(branch_cell, bx + CELL_W, cyj, accent))
            bx += CELL_W + CELL_HGAP
        branch_right = col_x + len(cells) * CELL_W + (len(cells) - 1) * CELL_HGAP
        parts.append(svg_line(sx, cy, col_x, cyj, accent, stroke_width=1.2))
        parts.append(svg_line(branch_right, cyj, mx, cy, accent, stroke_width=1.2))
    nodes = nodes or {}
    parts.append(node_dot(sx, cy, accent, 'Supply splitter (parallel equipment)',
                          node=nodes.get('supply_splitter')))
    parts.append(node_dot(mx, cy, accent, 'Supply mixer (parallel equipment)',
                          node=nodes.get('supply_mixer')))
    return [sx, cy], [mx, cy]


def supply_cell(x, y, data, accent):
    """One supply cell for a classified component. The visible line is the SPECIFIC
    label (e.g. "DX heating coil" vs "Electric heating coil", "Centrifugal
    chiller", "Constant-volume fan"), truncated to the fixed cell width; the
    full label + raw iddObjectType + object name live in the <title> tooltip."""
    if data is None:
        return cell(x, y, CELL_W, CELL_H, 'other', 'No components', '',
                    'No classified supply components on this loop', accent)

    return cell(x, y, CELL_W, CELL_H, data['kind'], data['label'], None,
                data['tooltip'], accent, idd=data['idd'], handle=data.get('handle'))


def _component_handle_attr(handle):
    return f' data-component-handle="{esc(handle)}"' if handle else ''


def cell(x, y, w, h, kind, line1, _line2, tooltip, accent, idd=None, handle=None):
    """A single component cell: the real OS App icon (or the hand-drawn glyph
    fallback) on the left, one or two text lines, and a native <title> tooltip.
    Fixed geometry; used by supply and plant demand. The loop-kind color remains
    the box fill/border.
    The type label is word-wrapped to fit the cell so specific types are never
    truncated; the object name is intentionally omitted (it is noise here and
    already lives in the <title> tooltip). `_line2` is retained for signature
    compatibility but ignored."""
    fill = KIND_COLORS.get(kind, '#d5d8dc')
    tx = x + 32
    budget = max(math.floor((w - 40) / 5.7), 8)
    lines = wrap_label(line1, budget, 2)
    parts = [f'<g class="cell"{_component_handle_attr(handle)}>', f'<title>{esc(tooltip)}</title>']
    parts.append(svg_rect(x, y, w, h, fill, stroke=accent, rx=6, stroke_width=1.4))
    parts.append(component_mark(kind, idd, x + 4, y + h / 2.0, 24))
    if len(lines) <= 1:
        parts.append(svg_text(tx, y + h / 2.0 + 3.5, str(lines[0]),
                              font_weight='bold', font_size=10))
    else:
        parts.append(svg_text(tx, y + h / 2.0 - 2.5, lines[0],
                              font_weight='bold', font_size=10))
        parts.append(svg_text(tx, y + h / 2.0 + 9.5, lines[1],
                              font_weight='bold', font_size=10))
    parts.append('</g>')
    return ''.join(parts)


# ---- demand stack (BOTTOM) ----

def measure_demand(branch_specs, series=None):
    """Measure the demand block: a shared content width (branches padded to match)
    and the total stacked height. Width includes the splitter/mixer bus taps and
    any series cells before the splitter and after the mixer."""
    series = series or {}
    pre, post = series.get('pre') or [], series.get('post') or []
    content_w = max(b['content_w'] for b in branch_specs)
    stack_h = sum(b['content_h'] for b in branch_specs) + (len(branch_specs) - 1) * CELL_VGAP
    series_w = (len(pre) + len(post)) * (CELL_W + CELL_HGAP)
    return {'branches': branch_specs, 'content_w': content_w, 'pre': pre, 'post': post,
            'w': 2 * NODE_R + 2 * BUS_TAP + content_w + series_w,
            'h': max(stack_h, CELL_H if pre or post else 0)}


def draw_demand(dem, accent, x0, top, nodes=None, toggle=None):
    """Draw the demand block: a splitter node + vertical bus on the LEFT, N branches
    stacked vertically (each its own horizontal row rendered by its spec), and a
    mixer node + vertical bus on the RIGHT. Small tap dots where branches meet
    the buses. Returns the splitter/mixer points for the closing risers."""
    dcy = top + dem['h'] / 2.0
    parts = []
    pre_x = x0
    for series_cell in dem["pre"]:
        parts.append(supply_cell(pre_x, dcy - CELL_H / 2.0, series_cell, accent))
        parts.append(svg_line(pre_x + CELL_W, dcy, pre_x + CELL_W + CELL_HGAP, dcy, accent,
                              stroke_width=2))
        parts.append(flow_arrow(pre_x + CELL_W + CELL_HGAP / 2.0, dcy, 'right', accent))
        pre_x += CELL_W + CELL_HGAP
    split_x = pre_x + NODE_R
    content_x = split_x + BUS_TAP
    mixer_x = content_x + dem['content_w'] + BUS_TAP

    centers = []
    y = top
    for b in dem['branches']:
        centers.append(y + b['content_h'] / 2.0)
        y += b['content_h'] + CELL_VGAP

    parts.append(svg_line(split_x, centers[0], split_x, centers[-1], accent, stroke_width=2))
    parts.append(svg_line(mixer_x, centers[0], mixer_x, centers[-1], accent, stroke_width=2))
    for i, b in enumerate(dem['branches']):
        bcy = centers[i]
        parts.append(svg_line(split_x, bcy, content_x, bcy, accent, stroke_width=1.4))
        parts.append(svg_line(content_x + b['content_w'], bcy, mixer_x, bcy, accent,
                              stroke_width=1.4))
        parts.append(flow_arrow(content_x - 8, bcy, 'right', accent))
        parts.append(tap_dot(split_x, bcy, accent))
        parts.append(tap_dot(mixer_x, bcy, accent))
        parts.append('<g class="demand-branch">{}</g>'.format(b['render'](content_x, bcy)))
    nodes = nodes or {}
    parts.append(node_dot(split_x, dcy, accent, 'Demand splitter (inlet)', css='demand-splitter',
                          node=nodes.get('demand_splitter')))
    parts.append(node_dot(mixer_x, dcy, accent, 'Demand mixer (outlet)', css='demand-mixer',
                          node=nodes.get('demand_mixer')))
    if toggle is not None:
        for tx in (split_x - 11, mixer_x + 11):
            parts.append(demand_toggle(tx, dcy - 16, toggle, accent))
    post_x = mixer_x + CELL_HGAP
    for series_cell in dem['post']:
        parts.append(svg_line(post_x - CELL_HGAP, dcy, post_x, dcy, accent, stroke_width=2))
        parts.append(flow_arrow(post_x - CELL_HGAP / 2.0, dcy, 'right', accent))
        parts.append(supply_cell(post_x, dcy - CELL_H / 2.0, series_cell, accent))
        post_x += CELL_W + CELL_HGAP
    left = [x0, dcy] if dem['pre'] else [split_x, dcy]
    right = [post_x - CELL_HGAP, dcy] if dem['post'] else [mixer_x, dcy]
    return {'parts': parts, 'splitter': left, 'mixer': right}


def air_demand_branches(zones, accent, editable=False):
    """The air-loop demand: one branch PER served zone = [air terminal cell] ->
    [zone cell listing that zone's ZoneHVAC* equipment], stacked vertically
    between the demand splitter and mixer. One branch for single-zone systems,
    two for multi-zone (the diagram is built on at most 2 zones). An editable
    diagram ends the stack with an "add zone" branch instead of a placeholder."""
    if editable:
        zone_list = list(zones or [])
    else:
        zone_list = [None] if zones is None or not zones else zones
    specs = []
    for zone in zone_list:
        rows = zone_container_rows(zone)
        zone_h = ZHEAD_H + len(rows) * ZROW_H + ZONE_PAD + (ZROW_H if editable else 0)
        content_h = max(CELL_H, zone_h)

        def render(cx, cy, zone=zone, rows=rows, zone_h=zone_h):
            term = zone['terminal'] if zone else None
            tk = 'terminal' if term else 'other'
            t_label = term['label'] if term else 'No terminal'
            t_tip = term['tooltip'] if term else 'No air terminal on this zone'
            t_idd = term['idd'] if term else None
            zx = cx + CELL_W + CELL_HGAP
            parts = [cell(cx, cy - CELL_H / 2.0, CELL_W, CELL_H, tk, t_label, None,
                          t_tip, accent, idd=t_idd, handle=term.get('handle') if term else None)]
            parts.append(svg_line(cx + CELL_W, cy, zx, cy, accent, stroke_width=1.4))
            parts.append(flow_arrow((cx + CELL_W + zx) / 2.0, cy, 'right', accent))
            parts.append(zone_cell(zx, cy - zone_h / 2.0, zone_h, zone, rows, accent,
                                   editable=editable,
                                   handle=zone['zone_handle'] if editable and zone else None))
            if editable and zone:
                parts.append(remove_zone_control(zx + ZONE_W, cy - zone_h / 2.0, zone, accent))
            return ''.join(parts)

        specs.append({'content_w': CELL_W + CELL_HGAP + ZONE_W,
                      'content_h': content_h, 'render': render})
    if editable:
        specs.append({'content_w': CELL_W + CELL_HGAP + ZONE_W, 'content_h': CELL_H,
                      'render': lambda cx, cy: add_zone_branch(cx, cy, accent)})
    return specs


def add_zone_branch(x, cy, accent):
    """The trailing, dashed "+ Add zone" branch of an editable air-loop diagram."""
    w = CELL_W + CELL_HGAP + ZONE_W
    y = cy - CELL_H / 2.0
    return ''.join([
        '<g class="add-zone-branch" data-add-zone-branch="true">',
        '<title>Add a thermal zone to this air loop</title>',
        svg_rect(x, y, w, CELL_H, '#ffffff', stroke=accent, rx=6, stroke_width=1.4,
                 stroke_dasharray='5 4'),
        svg_text(x + w / 2.0, cy + 5, '+ Add zone', font_weight='bold', font_size=12,
                 fill=accent, text_anchor='middle'),
        '</g>',
    ])


def remove_zone_control(right_x, top_y, zone, accent):
    """A small "×" at a zone cell's top-right corner, for an editable diagram."""
    cx, cy = right_x - 9, top_y + 9
    name = str(zone['zone_name'])
    return ''.join([
        f'<g class="remove-zone-branch" data-remove-zone-branch="{esc(zone["zone_handle"])}"'
        f' data-zone-name="{esc(name)}">',
        f'<title>Remove {esc(truncate(name, 40))} from this air loop</title>',
        f'<circle cx="{r(cx)}" cy="{r(cy)}" r="7" fill="#ffffff" stroke="{accent}"'
        ' stroke-width="1.2"/>',
        svg_text(cx, cy + 3.5, '×', font_weight='bold', font_size=11, fill=accent,
                 text_anchor='middle'),
        '</g>',
    ])


def plant_demand_branches(branch_lists, accent):
    """The plant-loop demand: one stacked branch per PARALLEL demand branch, drawn
    straight from the demand splitter's outlets (never a count). Each branch is a
    left->right series of served-load cells (a fan-coil / baseboard coil, an
    air-handler coil, a cooled chiller condenser, a heat-pump source, water use);
    in practice a served branch is a single cell, but a multi-cell series draws
    faithfully. An empty demand shows a single "No loads" note."""
    branch_list = [None] if branch_lists is None or not branch_lists else branch_lists
    specs = []
    for cells in branch_list:
        n = 1 if cells is None else len(cells)
        content_w = n * PBR_W + (n - 1) * CELL_HGAP

        def render(cx, cy, cells=cells):
            if cells is None:
                return plant_branch_cell(cx, cy - CELL_H / 2.0, None, accent)

            bx = cx
            parts = []
            for k, c in enumerate(cells):
                if k > 0:
                    parts.append(svg_line(bx - CELL_HGAP, cy, bx, cy, accent, stroke_width=1.4))
                    parts.append(flow_arrow(bx - CELL_HGAP / 2.0, cy, 'right', accent))
                parts.append(plant_branch_cell(bx, cy - CELL_H / 2.0, c, accent))
                bx += PBR_W + CELL_HGAP
            return ''.join(parts)

        specs.append({'content_w': content_w, 'content_h': CELL_H, 'render': render})
    return specs


def plant_branch_cell(x, y, branch, accent):
    if branch is None:
        branch = {'kind': 'other', 'label': 'No loads',
                  'tooltip': 'No demand-side loads on this loop'}
    return cell(x, y, PBR_W, CELL_H, branch.get('kind') or 'other', str(branch['label']), None,
                branch['tooltip'], accent, idd=branch.get('idd'), handle=branch.get('handle'))


def zone_container_rows(zone):
    """The zone-equipment rows listed inside an air-loop zone cell: each ZoneHVAC*
    unit (baseboard, PTAC, fan coil, unit heater). The air TERMINAL is drawn as
    its own upstream cell, so it is NOT repeated here. Never empty."""
    rows = []
    plenums = (zone.get('plenums') if zone else None) or []
    for plenum in plenums:
        if plenum['role'] == 'Supply plenum':
            rows.append(plenum_row(plenum))
    for eq in (zone['equipment'] if zone else None) or []:
        kind = 'baseboard' if re.search(r'baseboard', eq['label'], re.I) else 'other'
        rows.append({'kind': kind, 'text': eq['label'], 'count': eq['count'],
                     'tooltip': eq['tooltip'], 'idd': eq['idd'], 'handle': eq.get('handle')})
    if not any(row['kind'] != 'plenum' for row in rows):
        rows.append({'kind': 'zone', 'text': 'no zone equipment', 'count': None})
    for plenum in plenums:
        if plenum['role'] == 'Return plenum':
            rows.append(plenum_row(plenum))
    return rows


def plenum_row(plenum):
    """A zone-cell row for a plenum. It opens the plenum but has no remove
    control: a plenum is detached through the zone, not as zone equipment."""
    return {'kind': 'plenum', 'text': plenum['role'], 'count': None,
            'tooltip': f"{plenum['text']}\nType: {clean_idd(plenum['idd'])}",
            'idd': plenum['idd'], 'handle': plenum['handle'], 'removable': False}


def zone_cell(x, y, h, zone, rows, accent, handle=None, editable=False):
    """The air-loop demand zone cell: header = the served zone's name, with the
    zone-equipment rows stacked inside it. One cell per served zone. A handle
    (editable diagrams only) marks the cell so a host can open the zone."""
    name = str(zone['zone_name']) if zone else ''
    head = 'Served zone' if name == '' else f'Zone: {truncate(name, 18)}'
    tip = zone['tooltip'] if zone else 'Served zone'
    zone_attrs = (f' data-zone-handle="{esc(handle)}" data-zone-name="{esc(name)}"'
                  if handle else '')
    parts = [f'<g class="cell zone-cell"{zone_attrs}>', f'<title>{esc(tip)}</title>']
    parts.append(svg_rect(x, y, ZONE_W, h, '#eef2f5', stroke=accent, rx=6, stroke_width=1.6))
    parts.append(icon_use('OS_ThermalZone', x + 5, y + 4, 16) or glyph('zone', x + 14, y + 13))
    parts.append(svg_text(x + 26, y + 16, head, font_weight='bold', font_size=9, fill=accent))
    parts.append(svg_line(x + 6, y + ZHEAD_H - 3, x + ZONE_W - 6, y + ZHEAD_H - 3,
                          '#c9d3da', stroke_width=1))
    for i, row in enumerate(rows):
        ry = y + ZHEAD_H + i * ZROW_H + ZROW_H / 2.0
        parts.append(f'<g{_component_handle_attr(row.get("handle"))}>')
        if row.get('handle'):
            parts.append(svg_rect(x + 6, ry - ZROW_H / 2, ZONE_W - 12, ZROW_H, 'transparent'))
        if row.get('tooltip'):
            parts.append('<title>{}</title>'.format(esc(row['tooltip'])))
        parts.append(icon_use(row.get('idd'), x + 7, ry - 8, 16)
                     or row_glyph(row['kind'], x + 15, ry))
        count = row['count'] if row['count'] is not None else 0
        text = '{} ×{}'.format(row['text'], row['count']) if count > 1 else row['text']
        parts.append(svg_text(x + 28, ry + 3.5, truncate(text, 22), font_size=9))
        if editable and row.get('handle') and row.get('removable', True):
            parts.append(zone_equipment_remove_control(x + ZONE_W - 12, ry, row))
        parts.append('</g>')
    if editable and zone and zone.get('zone_handle'):
        add_y = y + h - ZROW_H / 2.0
        parts.append(zone_equipment_add_control(x + ZONE_W / 2.0, add_y, zone))
    parts.append('</g>')
    return ''.join(parts)


def zone_equipment_add_control(cx, cy, zone):
    name = str(zone['zone_name'])
    handle = str(zone['zone_handle'])
    return ''.join([
        f'<g class="zone-equipment-add" data-zone-equipment-add="{esc(handle)}"',
        f' data-zone-name="{esc(name)}">',
        '<title>Add equipment to this thermal zone</title>',
        f'<rect x="{r(cx - 45)}" y="{r(cy - 7)}" width="90" height="14" rx="4" '
        'fill="#ffffff" stroke="#5d6d7e" stroke-dasharray="3 2" stroke-width="1"/>',
        svg_text(cx, cy + 3, '+ Add equipment', font_weight='bold', font_size=8,
                 fill="#34495e", text_anchor='middle'),
        '</g>',
    ])


def zone_equipment_remove_control(cx, cy, row):
    handle = str(row['handle'])
    name = str(row['text'])
    return ''.join([
        f'<g class="zone-equipment-remove" data-zone-equipment-remove="{esc(handle)}"',
        f' data-equipment-name="{esc(name)}">',
        f'<title>Disconnect {esc(truncate(name, 40))} from this zone</title>',
        f'<circle cx="{r(cx)}" cy="{r(cy)}" r="6" fill="#ffffff" stroke="#9b2226"'
        ' stroke-width="1"/>',
        svg_text(cx, cy + 3, '×', font_weight='bold', font_size=10, fill="#9b2226",
                 text_anchor='middle'),
        '</g>',
    ])


# ---- center band + closing risers ----

def center_band(accent, center_x, band_top, band_bot):
    """The center connector band between supply and demand: the "Supply Equipment"
    / "Demand Equipment" labels, the supply-outlet and demand-inlet nodes, and a
    central feed pipe carrying flow down from the supply block into the demand."""
    mid = (band_top + band_bot) / 2.0
    return [
        svg_line(center_x, band_top, center_x, band_bot, accent,
                 stroke_width=1.6, stroke_dasharray='4 3'),
        flow_arrow(center_x, mid + 4, 'down', accent),
        band_label('Supply Equipment', center_x, band_top + 18, accent),
        band_label('Demand Equipment', center_x, band_bot - 7, accent),
        node_dot(center_x, band_top, accent, 'Supply outlet node'),
        node_dot(center_x, band_bot, accent, 'Demand inlet node'),
    ]


def band_label(text, cx, y, accent):
    """A band label with a white halo so the central feed pipe does not strike
    through the text."""
    w = len(text) * 5.7 + 8
    return (svg_rect(cx - w / 2.0, y - 10, w, 14, '#ffffff')
            + svg_text(cx, y, text, text_anchor='middle', font_weight='bold',
                       font_size=10, fill=accent))


def closing_risers(accent, lx, rx, s, d):
    """The closing risers that make it read as a closed loop: the supply OUTLET
    runs out to the right edge and DOWN to the demand mixer (arrow down); the
    demand splitter runs to the left edge and UP to the supply INLET (arrow up)."""
    w = 2
    s_in = s['inlet']
    s_out = s['outlet']
    d_split = d['splitter']
    d_mix = d['mixer']
    return [
        svg_line(lx, s_in[1], s_in[0], s_in[1], accent, stroke_width=w),
        svg_line(lx, d_split[1], d_split[0], d_split[1], accent, stroke_width=w),
        svg_line(lx, s_in[1], lx, d_split[1], accent, stroke_width=w),
        flow_arrow(lx, (s_in[1] + d_split[1]) / 2.0, 'up', accent),
        svg_line(s_out[0], s_out[1], rx, s_out[1], accent, stroke_width=w),
        svg_line(d_mix[0], d_mix[1], rx, d_mix[1], accent, stroke_width=w),
        svg_line(rx, s_out[1], rx, d_mix[1], accent, stroke_width=w),
        flow_arrow(rx, (s_out[1] + d_mix[1]) / 2.0, 'down', accent),
    ]


def tap_dot(x, y, accent):
    """A small filled node where a branch taps a splitter/mixer bus."""
    return f'<circle cx="{r(x)}" cy="{r(y)}" r="2.6" fill="{accent}"/>'


def row_glyph(kind, cx, cy):
    """Small in-container row glyph (terminal wedge, baseboard fins, or generic dot)."""
    if kind == 'terminal':
        return (f'<path d="M{r(cx - 6)} {r(cy - 4)} H{r(cx + 6)} L{r(cx)} {r(cy + 5)} Z" '
                'fill="none" stroke="#1a5276" stroke-width="1.3"/>')
    if kind == 'baseboard':
        return (f'<rect x="{r(cx - 6)}" y="{r(cy - 2)}" width="12" height="5" '
                'fill="none" stroke="#a04000" stroke-width="1.2"/>')
    return f'<circle cx="{r(cx)}" cy="{r(cy)}" r="3.4" fill="none" stroke="#555" stroke-width="1.3"/>'


def node_dot(x, y, accent, label, css=None, node=None):
    """A loop node (splitter / mixer / connection point) — a hollow dot with a
    tooltip and an optional CSS class for the demand splitter/mixer markers.
    With `node` (the real splitter/mixer object) the dot carries its handle so
    a host can open it, plus a transparent 24 px target around the 12 px dot."""
    cls = f' class="{css}"' if css else ''
    attrs = _component_handle_attr(node['handle']) if node else ''
    title = f"{label}\nType: {clean_idd(node['idd'])}\nName: {node['name']}" if node else label
    target = (f'<circle cx="{r(x)}" cy="{r(y)}" r="12" fill="transparent"/>'
              if node else '')
    return (f'<g{cls}{attrs}><title>{esc(title)}</title>{target}'
            f'<circle cx="{r(x)}" cy="{r(y)}" r="{NODE_R}" fill="#fff" '
            f'stroke="{accent}" stroke-width="1.8"/></g>')


def cell_setpoints(data, right_x, cy, accent):
    """The badges of the setpoint managers on a cell's outlet node, drawn just
    past the cell, where that node is on the line."""
    return setpoint_badges((data or {}).get('setpoints') or [], right_x + 11, cy, accent)


def setpoint_badges(setpoints, x, cy, accent):
    """One small icon per setpoint manager on a node at (x, cy): the first
    above the line, the second below, further ones beside them. Each carries
    its handle so a host can open it."""
    parts = []
    for i, sp in enumerate(setpoints):
        bx = x + (i // 2) * 20
        by = cy - 15 if i % 2 == 0 else cy + 15
        title = (f"Setpoint manager on {sp['node']}\nType: {clean_idd(sp['idd'])}"
                 f"\nName: {sp['name']}")
        icon = (icon_use(sp['idd'], bx - 7, by - 7, 14)
                or f'<circle cx="{r(bx)}" cy="{r(by)}" r="3" fill="{accent}"/>')
        parts.append(f'<g class="setpoint"{_component_handle_attr(sp["handle"])}>'
                     f'<title>{esc(title)}</title>'
                     f'<circle cx="{r(bx)}" cy="{r(by)}" r="9" fill="#fff" stroke="{accent}" '
                     f'stroke-width="1.2"/>{icon}</g>')
    return ''.join(parts)


def flow_arrow(x, y, direction, color):
    if direction == 'down':
        return (f'<path d="M{r(x - 5)} {r(y - 4)} L{r(x + 5)} {r(y - 4)} '
                f'L{r(x)} {r(y + 5)} Z" fill="{color}"/>')
    if direction == 'up':
        return (f'<path d="M{r(x - 5)} {r(y + 4)} L{r(x + 5)} {r(y + 4)} '
                f'L{r(x)} {r(y - 5)} Z" fill="{color}"/>')
    if direction == 'right':
        return (f'<path d="M{r(x - 4)} {r(y - 5)} L{r(x - 4)} {r(y + 5)} '
                f'L{r(x + 5)} {r(y)} Z" fill="{color}"/>')
    if direction == 'left':
        return (f'<path d="M{r(x + 4)} {r(y - 5)} L{r(x + 4)} {r(y + 5)} '
                f'L{r(x - 5)} {r(y)} Z" fill="{color}"/>')
    return None


def zone_equipment_svg(zones_data, editable=False):
    """The Zone equipment tab: one zone container per built zone (reusing the
    air-demand zone_cell), stacked vertically — NOT collapsed into counts."""
    if not zones_data:
        return '<p class="note">No zone equipment on this system.</p>'

    accent = '#5d6d7e'
    gap = 14
    metrics = []
    for z in zones_data:
        rows = zone_container_rows(z)
        metrics.append([z, rows, ZHEAD_H + len(rows) * ZROW_H + 8 + (ZROW_H if editable else 0)])
    total_h = sum(m[2] for m in metrics) + (len(metrics) - 1) * gap + 16
    parts = [open_svg(ZONE_W + 20, total_h, 'Zone equipment')]
    y = 8
    for z, rows, h in metrics:
        parts.append(zone_cell(
            10, y, h, z, rows, accent,
            handle=z.get('zone_handle') if editable else None,
            editable=editable,
        ))
        y += h + gap
    parts.append('</svg>')
    return ''.join(parts)


def truncate(string, max_len):
    s = '' if string is None else str(string)
    return f'{s[:max_len - 1]}…' if len(s) > max_len else s


def wrap_label(string, max_chars, max_lines=2):
    """Word-wrap a label into at most `max_lines` lines of ~`max_chars` each so the
    full specific type (e.g. "Chilled-water cooling coil") shows instead of
    being truncated. Overflowing words hard-truncate as a last resort."""
    lines = ['']
    for word in re.split(r'\s+', '' if string is None else str(string)):
        if not lines[-1]:
            lines[-1] = word
        elif len(lines[-1]) + 1 + len(word) <= max_chars:
            lines[-1] = f'{lines[-1]} {word}'
        elif len(lines) < max_lines:
            lines.append(word)
        else:
            lines[-1] = f'{lines[-1]} {word}'
    return [f'{line[:max_chars - 1]}…' if len(line) > max_chars else line for line in lines]


# ---------------------------------------------------------------- HTML
#
# The catalogue page is how most engineers meet the HVAC taxonomy
# (docs/plans/HVAC_TAXONOMY_PLAN.md): search plus facet filters over a
# Category > System type > variant tree. One self-contained, offline file:
# no external references, one small inline script. With scripting off every
# system is still listed and readable.

#: Short, accurate descriptions per system type, shown on each card.
TYPE_BLURB = {
    'psz': 'A packaged rooftop unit: one constant-volume air handler with DX cooling and a '
           'heating coil (or air-source heat pump). Built one unit per zone, or one unit '
           'serving several zones from a single control zone.',
    'pvav': 'A packaged variable-air-volume unit with DX cooling serving several zones '
            'through VAV terminals with reheat.',
    'vav': 'A built-up variable-air-volume air handler on a chilled-water plant, serving '
           'several zones through VAV terminals with reheat.',
    'ddvav': 'A two-deck variable-air-volume system with hydronic hot and cold decks feeding '
             'dual-duct zone terminals.',
    'cvrh': 'A constant-volume air handler serving several zones, each with its own reheat '
            'terminal.',
    'furnace': 'A forced-air gas furnace, optionally with DX cooling.',
    'hv': 'A heating and ventilating unit: a ducted air handler that heats and ventilates '
          'but does not cool.',
    'splitac': 'A ducted split-system air conditioner; heating, if any, comes from elsewhere.',
    'evap': 'One direct evaporative cooler per zone, with outdoor air.',
    'mau-ptac': 'A make-up air unit ventilates; a packaged terminal air conditioner cools '
                'each zone.',
    'doas-ptac': 'A dedicated outdoor air system ventilates; a packaged terminal air '
                 'conditioner cools each zone.',
    'mau-fc4': 'A central air handler (mixed air, not 100% outdoor air) ventilates; four-pipe fan coils heat and cool each zone '
               'from a boiler and chiller plant.',
    'mau-fc2': 'A central air handler (mixed air, not 100% outdoor air) ventilates; two-pipe fan coils heat or cool each zone by '
               'season.',
    'doas-fc4': 'A dedicated outdoor air system ventilates; four-pipe fan coils heat and cool '
                'each zone.',
    'doas-pthp': 'A dedicated outdoor air system ventilates; packaged terminal heat pumps heat '
                 'and cool each zone.',
    'doas-wshp': 'A dedicated outdoor air system ventilates; water-source heat pump units on a '
                 'common water loop heat and cool each zone.',
    'doas-vrf': 'A dedicated outdoor air system ventilates; variable-refrigerant-flow '
                'terminals heat and cool each zone.',
    'doas-acb': 'A dehumidifying outdoor air system supplies active chilled beams.',
    'doas-pcb': 'A dehumidifying outdoor air system ventilates; passive chilled beams cool '
                'each zone.',
    'ptac': 'A packaged terminal air conditioner in each zone, ventilating itself.',
    'pthp': 'A packaged terminal heat pump in each zone, ventilating itself.',
    'windowac': 'A window air conditioner in each zone.',
    'vrf': 'A variable-refrigerant-flow outdoor unit with heat recovery serving a terminal '
           'in each zone.',
    'wshp': 'Water-to-air heat pumps in each zone on a common water loop.',
    'bb': 'Perimeter baseboard heating only; no air system.',
    'uh': 'A unit heater in each zone; no cooling or ventilation system.',
    'doas': 'A dedicated outdoor air system that ventilates only; zone conditioning is '
            'separate.',
    'zone-erv': 'An energy recovery ventilator in each zone; nothing else.',
    'crah': 'A computer-room air handler: one chilled-water unit with humidity control '
            'serving several zones at a fixed supply temperature.',
}

#: Facet filter groups shown on the page, in order, with their labels.
FILTER_GROUPS = [
    ('category', 'Category'),
    ('ahu_heating', 'Air handler heating'),
    ('ahu_cooling', 'Air handler cooling'),
    ('terminal', 'Zone terminal'),
    ('zone_heating', 'Zone heating'),
    ('hw_plant', 'Hot water plant'),
    ('chw_plant', 'Chilled water plant'),
    ('outdoor_air', 'Outdoor air'),
    ('vent_heat_recovery', 'Ventilation heat recovery'),
    ('scope', 'Scope'),
    ('distribution', 'Distribution'),
    ('necb_lineage', 'NECB system (lineage)'),
    ('origin', 'Origin'),
]

#: Human labels for facet values (a value absent here is shown humanised).
VALUE_LABELS = {
    'central': 'Central ducted', 'oa_plus_zone': 'Zone terminals + outdoor-air unit',
    'zone_only': 'Zone equipment only', 'heating_only': 'Heating only',
    'ventilation_only': 'Ventilation only', 'process': 'Process and special',
    'gas': 'Gas', 'electric': 'Electric', 'hot_water': 'Hot water', 'ashp': 'Air-source HP',
    'ccashp': 'Cold-climate ASHP', 'none': 'None', 'dx': 'DX', 'chilled_water': 'Chilled water',
    'evaporative': 'Evaporative', 'mixed': 'Mixed air', 'dedicated': '100% outdoor air',
    'erv': 'ERV', 'hrv': 'HRV', 'diffuser': 'Diffusers only', 'vav_reheat': 'VAV reheat',
    'cv_reheat': 'CV reheat', 'dual_duct': 'Dual-duct', 'ptac': 'PTAC', 'pthp': 'PTHP',
    'window_ac': 'Window AC', 'fc4': 'Four-pipe fan coil', 'fc2': 'Two-pipe fan coil',
    'vrf': 'VRF', 'wshp': 'Water-source HP', 'active_beam': 'Active chilled beam',
    'passive_beam': 'Passive chilled beam', 'unit_heater': 'Unit heater',
    'hw_baseboard': 'Hot water baseboard', 'elec_baseboard': 'Electric baseboard',
    'gas_boiler': 'Gas boiler', 'condensing_gas_boiler': 'Condensing gas boiler',
    'electric_boiler': 'Electric boiler', 'district': 'District',
    'gshp': 'Ground-source HP', 'awhp': 'Air-to-water HP',
    'water_cooled_chiller': 'Water-cooled chiller', 'air_cooled_chiller': 'Air-cooled chiller',
    'all_air': 'All-air', 'air_and_water': 'Air and water', 'all_water': 'All-water',
    'unitary': 'Unitary (zone units)', 'per_zone': 'One per zone',
    'shared': 'One unit, several zones', 'multizone': 'Central, zone terminals',
    '1': 'System 1', '2': 'System 2', '3': 'System 3', '4': 'System 4', '5': 'System 5',
    '6': 'System 6', 'necb': 'NECB', 'necb_reference_hp': 'NECB reference HP',
    'necb_ecm': 'NECB ECM', 'cbecs': 'CBECS', 'campus': 'Campus', 'generic': 'Generic',
}

#: Words engineers search with, mapped to the words the names actually use.
SYNONYMS = {
    'rtu': 'rooftop', 'rooftop': 'rtu', 'fpfc': 'four-pipe fan coil',
    'tpfc': 'two-pipe fan coil', 'fcu': 'fan coil', 'ahu': 'air handler',
    'mau': 'make-up air unit', 'ccashp': 'cold-climate', 'hp': 'heat pump',
    'gshp': 'ground-source', 'awhp': 'air-to-water', 'shared': 'several zones',
    'erv': 'energy recovery', 'hrv': 'heat recovery', 'cav': 'constant-volume',
    'chw': 'chilled water', 'hw': 'hot water', 'bb': 'baseboard',
    'psz-ac': 'rooftop', 'psz-hp': 'heat pump', 'wlhp': 'water-loop',
    'vrf-hr': 'heat recovery', 'dec': 'evaporative',
}


def _label(value):
    return VALUE_LABELS.get(value, str(value).replace('_', ' ').capitalize())


def _search_text(card):
    row, facets = card['row'], card['facets']
    _, title, abbr = taxonomy.TYPES[facets['system_type']]
    words = [row['id'], card['display'], row['legacy_name'], *(row.get('aliases') or []),
             title, abbr, *card.get('annotations', [])]
    for key, _ in FILTER_GROUPS:
        values = facets[key] if key in taxonomy.MULTI else [facets[key]]
        words += [_label(v) for v in values if v != 'none']
    text = ' '.join(words).lower()
    return text + ' ' + ' '.join(v for k, v in SYNONYMS.items() if k in text.split())


def assemble(cards):
    order = {t: i for i, t in enumerate(taxonomy.TYPES)}
    cats = {c: i for i, c in enumerate(taxonomy.CATEGORIES)}
    display_cards = sorted(
        cards, key=lambda c: (cats[c['facets']['category']],
                              order[c['facets']['system_type']], c['display'].lower()))
    for i, card in enumerate(display_cards):
        card['dom_id'] = f'sys-{i}'
    total = len(cards)
    types = len({c['facets']['system_type'] for c in cards})
    out = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">']
    out.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    out.append('<title>HVAC System Catalog</title>')
    out.append(f'<style>{CSS}</style></head><body>')
    out.append(icon_defs())
    out.append(topbar(total, types))
    out.append('<div class="app">')
    out.append(sidebar(display_cards, total))
    out.append('<div class="splitter" id="splitter" role="separator" tabindex="0" '
               'aria-orientation="vertical" aria-controls="sidebar" '
               'aria-label="Resize the system list (arrow keys; double-click resets)" '
               'title="Drag to resize; double-click to reset"></div>')
    out.append('<main class="detail-pane" id="detail-pane">')
    out.append(''.join(detail_html(c, i == 0) for i, c in enumerate(display_cards)))
    out.append('</main></div>')
    out.append(footer())
    out.append(f'<script>{SCRIPT_JS}</script>')
    out.append('</body></html>')
    return ''.join(out)


def topbar(total, types):
    return (f'<header class="topbar"><h1>HVAC System Catalog</h1>'
            f'<p class="meta">{total} buildable systems in {types} system types. Search, or narrow '
            'with the filters; select a system to see what it builds. Every diagram is extracted '
            'from a system actually built on the bundled 5-zone fixture.</p>'
            f'{legend()}</header>')


def legend():
    loop_keys = ''.join(
        f'<span class="lk"><span class="sw" style="background:{color}"></span>{esc(LOOP_LABELS[kind])}</span>'
        for kind, color in LOOP_COLORS.items())
    return (f'<div class="legend"><strong>Loops</strong>{loop_keys}'
            '<span class="lk-note">Component symbols are OpenStudio Application icons; '
            'hover any for details.</span></div>')


def _filters(cards):
    groups = []
    for key, title in FILTER_GROUPS:
        counts = {}
        for card in cards:
            values = card['facets'][key] if key in taxonomy.MULTI else [card['facets'][key]]
            for value in values:
                counts[value] = counts.get(value, 0) + 1
        vocab = [v for v in taxonomy.FACETS[key] if v in counts and v != 'none']
        if len(vocab) < 2:
            continue
        boxes = ''.join(
            '<label class="chip"><input type="checkbox" id="f-{k}-{v}" data-facet="{k}" '
            'data-value="{v}"><span>{label}</span> <span class="n" data-count="{k}:{v}">{n}'
            '</span></label>'.format(k=key, v=esc(v), label=esc(_label(v)), n=counts[v])
            for v in vocab)
        groups.append(f'<details class="fgroup"><summary>{esc(title)}</summary>'
                      f'<div class="chips">{boxes}</div></details>')
    return '<div class="filters">{}</div>'.format(''.join(groups))


#: A type with more variants than this gets a second tree level, grouped by
#: the variants' first distinguishing phrase.
SUBGROUP_ABOVE = 6


def _tree_phrase(phrase):
    """A tree label may abbreviate what the full name spells out: a
    water-cooled chiller always comes with its cooling tower."""
    return phrase.replace(" chiller with cooling tower", " chiller")


def _without_shared(phrase_lists):
    if len(phrase_lists) < 2:
        return [], phrase_lists
    shared = [p for p in phrase_lists[0] if all(p in other for other in phrase_lists[1:])]
    return shared, [[p for p in own if p not in shared] for own in phrase_lists]


#: What a variant LACKS that a sibling has, said plainly ("without X, Y"
#: misread as "without X, with Y" — Fable, naming review).
_ABSENCE = (("zone_heating", "no baseboards"), ("vent_heat_recovery", "no heat recovery"))


def _own_label(own, mine, siblings):
    """A variant's label: its own distinguishing phrases, plus a "no ..."
    note for anything its siblings have and it does not."""
    notes = [text for key, text in _ABSENCE
             if mine[key] == "none" and any(f[key] != "none" for f in siblings)]
    return ', '.join(list(own) + notes) or 'base configuration'


def _tree_labels(members):
    """Terse labels for one system type's variants (phylroy, 2026-11-26: the
    tree repeated itself on the way down). Each variant says only what its
    siblings do NOT share; the heading already names the type, and the full
    name stays in the tooltip and the detail pane. A type with more than
    SUBGROUP_ABOVE variants is split once more by the first distinguishing
    phrase.

    Returns ``(shared, entries)``: ``entries`` is one ``(subgroup or None,
    subgroup_shared, label)`` per member, in member order."""
    phrases, facets = [], []
    for card in members:
        _, body, plant = taxonomy.display_parts(card['row'])
        phrases.append([_tree_phrase(p) for p in body + plant])
        facets.append(taxonomy.facets(card['row']))
    if len(members) == 1:
        return [], [(None, [], ', '.join(phrases[0]))]

    def label(i, own, group):
        return _own_label(own, facets[i], [facets[j] for j in group if j != i])

    shared, rest = _without_shared(phrases)
    everyone = range(len(members))
    keys = [own[0] if own else 'base configuration' for own in rest]
    if len(members) <= SUBGROUP_ABOVE or len(set(keys)) in (1, len(members)):
        return shared, [(None, [], label(i, own, everyone)) for i, own in enumerate(rest)]
    entries = [None] * len(members)
    for key in dict.fromkeys(keys):
        idx = [i for i, k in enumerate(keys) if k == key]
        if len(idx) == 1:
            entries[idx[0]] = (None, [], label(idx[0], rest[idx[0]], everyone))
            continue
        sub_shared, sub_rest = _without_shared([rest[i][1:] for i in idx])
        for i, own in zip(idx, sub_rest):
            entries[i] = (key, sub_shared, label(i, own, idx))
    return shared, entries


def _nav_item(card, label, detail=None):
    more = f'<span class="nav-detail">{esc(detail)}</span>' if detail else ''
    return ('<button type="button" class="nav-item" data-target="{}" data-id="{}" '
            'data-facets="{}" data-search="{}" title="{}">{}{}</button>'.format(
                card['dom_id'], esc(card['row']['id']), esc(json.dumps(card['facets'])),
                esc(_search_text(card)), esc(card['display']), esc(label), more))


def sidebar(cards, total):
    tree = []
    by_cat = {}
    for card in cards:
        by_cat.setdefault(card['facets']['category'], {}).setdefault(
            card['facets']['system_type'], []).append(card)
    def head_of(system_type):
        _, title, abbr = taxonomy.TYPES[system_type]
        return title if abbr == title else f'{title} ({abbr})'

    # Categories keep their deliberate order; everything below them is
    # alphabetical — types, subgroups and variants (phylroy, 2026-11-26).
    for cat in [c for c in taxonomy.CATEGORIES if c in by_cat]:
        types = by_cat[cat]
        type_html = []
        for system_type in sorted(types, key=lambda s: head_of(s).casefold()):
            members = types[system_type]
            head = head_of(system_type)
            if len(members) == 1:
                # One variant still gets its own type node, so every branch of
                # the tree has the same shape: Category > System type >
                # variant (phylroy, 2026-11-30). Its leaf is labelled by its
                # equipment, which the type name alone hid (2026-11-26).
                _, entries = _tree_labels(members)
                label = entries[0][2] or members[0]['row']['id']
                type_html.append(
                    f'<details class="nav-type" open><summary>{esc(head)} '
                    f'<span class="n">1</span></summary>{_nav_item(members[0], label)}</details>')
                continue
            shared, entries = _tree_labels(members)
            nodes, done = [], set()      # (sort key, html), loose leaves and subgroups together
            for card, (sub, sub_shared, label) in zip(members, entries):
                if sub is None:
                    nodes.append((label, _nav_item(card, label)))
                elif sub not in done:
                    done.add(sub)
                    group = sorted(((c, e[2]) for c, e in zip(members, entries) if e[0] == sub),
                                   key=lambda pair: pair[1].casefold())
                    note = (f'<div class="nav-shared">all: {esc(", ".join(sub_shared))}</div>'
                            if sub_shared else '')
                    nodes.append((sub,
                        f'<details class="nav-sub"><summary>{esc(sub)} '
                        f'<span class="n">{len(group)}</span></summary>{note}'
                        + ''.join(_nav_item(c, lab) for c, lab in group) + '</details>'))
            items = ''.join(html for _, html in sorted(nodes, key=lambda n: n[0].casefold()))
            common = (f'<div class="nav-shared">all: {esc(", ".join(shared))}</div>'
                      if shared else '')
            type_html.append(
                f'<details class="nav-type" open><summary>{esc(head)} '
                f'<span class="n">{len(members)}</span></summary>{common}{items}</details>')
        count = sum(len(rows) for rows in types.values())
        tree.append(f'<details class="nav-cat" open><summary>{esc(taxonomy.CATEGORIES[cat])} '
                    f'<span class="n">{count}</span></summary>{"".join(type_html)}</details>')
    return ('<aside class="sidebar" id="sidebar">'
            '<div class="search-wrap"><label for="system-search" class="sr">Search systems</label>'
            '<input type="search" id="system-search" placeholder="Search: gas rooftop, System 6, PSZ RTU"'
            ' autocomplete="off">'
            f'<div class="search-meta"><span id="search-count">{total} of {total}</span>'
            '<button type="button" id="clear-all">Clear all</button></div>'
            '<div class="tree-tools"><button type="button" id="expand-all">Expand all</button>'
            '<button type="button" id="collapse-all">Collapse all</button></div></div>'
            f'{_filters(cards)}<nav class="nav-list">{"".join(tree)}</nav></aside>')


def _facet_table(facets):
    rows = []
    for key, title in FILTER_GROUPS[1:]:
        values = facets[key] if key in taxonomy.MULTI else [facets[key]]
        shown = ', '.join(_label(v) for v in values if v != 'none') or 'None'
        rows.append(f'<tr><th>{esc(title)}</th><td>{esc(shown)}</td></tr>')
    return '<table class="facts">{}</table>'.format(''.join(rows))


def detail_html(card, first):
    row, facets = card['row'], card['facets']
    chips = []
    if facets['necb_lineage'] != 'none':
        chips.append(f'NECB System {facets["necb_lineage"]} (lineage)')
    if facets['ecm'] != 'none':
        chips.append(f'NECB ECM {facets["ecm"]}')
    chips.append(_label(facets['origin']))
    chips += card.get('annotations', [])
    chip_html = ''.join(f'<span class="badge">{esc(c)}</span>' for c in chips)
    aliases = row.get('aliases') or []
    also = (f'<p class="aka">Also accepted: {esc(", ".join(aliases))}</p>' if aliases else '')
    call = f'modeling.build_system(model, "{row["id"]}", zones'
    build = call + ')'
    active = ' active' if first else ''
    return (f'<article class="system-detail{active}" id="{card["dom_id"]}">'
            f'<h2 class="display">{esc(card["display"])}</h2>'
            f'<div class="detail-head"><code class="sysid">{esc(row["id"])}</code>{chip_html}</div>'
            f'<p class="aka">Formerly: {esc(row["legacy_name"])}</p>{also}'
            f'<p class="desc">{esc(TYPE_BLURB[facets["system_type"]])}</p>'
            f'{plants_html(card)}'
            f'<pre class="build"><code data-call="{esc(call)}">{esc(build)}</code></pre>'
            f'<details class="facts-wrap"><summary>What it builds</summary>'
            f'{_facet_table(facets)}</details>'
            f'{tabs_html(card)}</article>')


PLANT_LABELS = {'hw_plant': 'Hot-water plant', 'chw_plant': 'Chilled-water plant'}


#: What each sizing status adds to an option's label. The catalogue sweep
#: sized a shipped row and the plant-pair sweep a verified pair, so neither is
#: marked (#261 step 5).
STATUS_MARKS = {'row': '', 'verified': '', 'unverified': ' (not sizing-verified)',
                'refused': ' (refused with the other choice)'}


def plants_html(card):
    """The row's named plants, each with a `<select>` of the alternatives the
    builder accepts for it (`builder.plant_options`). Picking one rewrites the
    card's `build_system(...)` line with `hw_plant=` / `chw_plant=`; with
    scripts off the select is inert and the line stays the row's default.

    An option is marked as its build would be (`builder.sizing_status`). The
    static marks judge each loop with the other at the row's own plant; on a
    two-loop row the page also embeds every combination's status
    (`builder.plant_combinations`), and the script re-marks both selects
    whenever one changes, so a two-loop choice is marked as its build warns."""
    options = card.get('plant_options') or {}
    if not options:
        return ''
    from btap.modeling.hvac import plants
    templates = plants.plants()
    lines = []
    for keyword, choice in options.items():
        label = PLANT_LABELS[keyword]
        current = esc(templates[choice['current']]['display'])
        if not choice['supported']:
            lines.append(f'<p class="plant">{label}: {current}</p>')
            continue
        opts = (f'<option value="" selected data-label="{current} (this row)">'
                f'{current} (this row)</option>'
                + ''.join(f'<option value="{esc(pid)}" '
                          f'data-label="{esc(templates[pid]["display"])}">'
                          f'{esc(templates[pid]["display"])}'
                          f'{STATUS_MARKS[choice["status"][pid]]}</option>'
                          for pid in choice['supported']))
        lines.append(f'<p class="plant"><label>{label}: <select class="plant-pick" '
                     f'data-keyword="{keyword}">{opts}</select></label></p>')
    combos = card.get('plant_combinations') or {}
    data = (f' data-combos="{esc(json.dumps(combos, sort_keys=True))}"'
            f' data-marks="{esc(json.dumps(STATUS_MARKS, sort_keys=True))}"' if combos else '')
    return f'<div class="plants"{data}>{"".join(lines)}</div>'


def tabs_html(card):
    """Render the system's loops as TABS (one per loop present), plus a
    zone-equipment tab if there is any. Tab switching is scoped per system by
    the inline JS, so switching tabs on the shown system can't affect others."""
    if card.get('topology') is None:
        note = ': {}'.format(esc(card['diagram_error'])) if card.get('diagram_error') else ''
        return ('<p class="note note-err">Diagram unavailable — this system did not build '
                f'on the fixture{note}.</p>')

    topology = card['topology']
    loops = topology['air_loops'] + topology['plant_loops']
    tabs = []
    seen = {}
    for loop in loops:
        base = LOOP_LABELS.get(loop['kind'], 'Loop')
        seen[base] = seen.get(base, 0) + 1
        label = f'{base} {seen[base]}' if seen[base] > 1 else base
        tabs.append({'label': label, 'body': loop_diagram_svg(loop)})
    if topology['zone_equipment']:
        tabs.append({'label': 'Zone equipment',
                     'body': zone_equipment_svg(topology['zone_equipment'])})

    if not tabs:
        return '<p class="note">No central loops or zone equipment were assembled for this system.</p>'

    sys_id = card['dom_id']
    bar = ''.join(
        '<button type="button" class="tab{}" data-tab="{}-t{}">{}</button>'.format(
            ' active' if i == 0 else '', sys_id, i, esc(t['label']))
        for i, t in enumerate(tabs))
    panels = ''.join(
        '<div class="tab-panel{}" id="{}-t{}"><div class="diagram">{}</div></div>'.format(
            ' active' if i == 0 else '', sys_id, i, t['body'])
        for i, t in enumerate(tabs))
    return f'<div class="tabs"><div class="tab-bar">{bar}</div>{panels}</div>'


def footer():
    try:
        version = openstudio.openStudioVersion()
    except Exception:
        version = '?'
    return ('<footer><p>Generated by BtapModeling::CatalogReport — self-contained, '
            f'no external requests. OpenStudio {version}.</p>'
            '<p>Component icons &copy; the OpenStudio Coalition, from the OpenStudio Application '
            '(BSD-3-Clause). See THIRD_PARTY_NOTICES.md.</p></footer>')


# The page script. `BtapCatalog` holds PURE functions (no DOM), exported when
# run outside a browser so a test can exercise this exact code under node; the
# DOM wiring below only calls them. Search words AND together; ticks inside a
# filter group OR; groups AND. Counts are disjunctive: a group's counts are
# computed with every OTHER group (and the search) applied, so each number is
# what ticking that chip would show.
SCRIPT_JS = r"""var BtapCatalog = (function(){
  function asList(v){ return Object.prototype.toString.call(v) === '[object Array]' ? v : [v]; }
  function matchesQuery(item, words){
    for (var i = 0; i < words.length; i++){ if (item.search.indexOf(words[i]) < 0) return false; }
    return true;
  }
  function matchesFilters(item, selected, skip){
    for (var facet in selected){
      if (facet === skip || !selected[facet].length) continue;
      var values = asList(item.facets[facet]), hit = false;
      for (var i = 0; i < values.length; i++){ if (selected[facet].indexOf(values[i]) >= 0) hit = true; }
      if (!hit) return false;
    }
    return true;
  }
  function filterItems(items, query, selected){
    var words = (query || '').toLowerCase().split(/\s+/).filter(function(w){ return w; });
    var visible = [], counts = {};
    for (var i = 0; i < items.length; i++){
      var item = items[i];
      if (!matchesQuery(item, words)) continue;
      if (matchesFilters(item, selected, null)) visible.push(item.id);
      for (var facet in item.facets){
        if (!matchesFilters(item, selected, facet)) continue;
        var values = asList(item.facets[facet]);
        counts[facet] = counts[facet] || {};
        for (var j = 0; j < values.length; j++){
          counts[facet][values[j]] = (counts[facet][values[j]] || 0) + 1;
        }
      }
    }
    return {visible: visible, counts: counts};
  }
  function parseHash(hash){
    var state = {q: '', selected: {}, sys: null};
    (hash || '').replace(/^#/, '').split('&').forEach(function(part){
      if (!part) return;
      var kv = part.split('='), key, value;
      // A hand-typed fragment (`#q=100%`) must not kill the page.
      try { key = decodeURIComponent(kv[0]); value = decodeURIComponent(kv[1] || ''); }
      catch (e) { return; }
      if (key === 'q') state.q = value;
      else if (key === 'sys') state.sys = value;
      else state.selected[key] = value ? value.split(',') : [];
    });
    return state;
  }
  function buildHash(state){
    var parts = [];
    if (state.q) parts.push('q=' + encodeURIComponent(state.q));
    Object.keys(state.selected).sort().forEach(function(k){
      if (state.selected[k].length) parts.push(encodeURIComponent(k) + '=' + state.selected[k].map(encodeURIComponent).join(','));
    });
    if (state.sys) parts.push('sys=' + encodeURIComponent(state.sys));
    return parts.length ? '#' + parts.join('&') : '';
  }
  // The card's build line with the chosen plants: `call` is everything
  // before the closing parenthesis; `picks` is [[keyword, plant id], ...].
  // A two-loop card's option labels: every option is marked with the status
  // of ITS combination with the other select's current value. `combos` maps
  // "<hw>|<chw>" ('' = the row's own plant) to a status; `marks` maps a
  // status to its label suffix.
  function comboMarks(combos, marks, hwOptions, chwOptions, hw, chw){
    function mark(key){ return marks[combos[key]] || ''; }
    return {hw: hwOptions.map(function(v){ return mark(v + '|' + chw); }),
            chw: chwOptions.map(function(v){ return mark(hw + '|' + v); })};
  }
  function buildCall(call, picks){
    var out = call;
    picks.forEach(function(p){ if (p[1]) out += ', ' + p[0] + '="' + p[1] + '"'; });
    return out + ')';
  }
  return {filterItems: filterItems, parseHash: parseHash, buildHash: buildHash,
          buildCall: buildCall, comboMarks: comboMarks};
})();
if (typeof module !== 'undefined' && module.exports){ module.exports = BtapCatalog; }
if (typeof document !== 'undefined'){ (function(C){
  var nav = [].slice.call(document.querySelectorAll('.nav-item'));
  var items = nav.map(function(b){
    return {id: b.getAttribute('data-id'), facets: JSON.parse(b.getAttribute('data-facets')),
            search: b.getAttribute('data-search'), el: b};
  });
  var byId = {}; items.forEach(function(it){ byId[it.id] = it; });
  var search = document.getElementById('system-search');
  var boxes = [].slice.call(document.querySelectorAll('.chip input'));
  var state = C.parseHash(location.hash);
  function select(id){
    var it = byId[id] || items[0]; if (!it) return;
    state.sys = it.id;
    [].forEach.call(document.querySelectorAll('.system-detail'), function(d){ d.classList.remove('active'); });
    document.getElementById(it.el.getAttribute('data-target')).classList.add('active');
    items.forEach(function(x){ x.el.classList.toggle('active', x === it); });
    // Open EVERY enclosing level (category, type, subgroup), so a system
    // selected after "Collapse all" (or from a link) is visible in the tree.
    for (var g = it.el.parentElement; g; g = g.parentElement) {
      if (g.tagName === 'DETAILS') g.open = true;
    }
  }
  function clearSelection(){
    [].forEach.call(document.querySelectorAll('.system-detail'), function(d){ d.classList.remove('active'); });
    items.forEach(function(x){ x.el.classList.remove('active'); });
  }
  function render(){
    var r = C.filterItems(items, state.q, state.selected), shown = {};
    r.visible.forEach(function(id){ shown[id] = true; });
    items.forEach(function(it){ it.el.style.display = shown[it.id] ? '' : 'none'; });
    [].forEach.call(document.querySelectorAll('.nav-sub, .nav-type, .nav-cat'), function(g){
      g.style.display = g.querySelector('.nav-item:not([style*="none"])') ? '' : 'none';
    });
    // While searching or filtering, a closed subgroup must not hide a match.
    var narrowed = !!state.q || Object.keys(state.selected).some(function(k){ return state.selected[k].length; });
    if (narrowed) [].forEach.call(document.querySelectorAll('.nav-cat, .nav-type, .nav-sub'), function(g){
      if (g.style.display !== 'none') g.open = true;
    });
    boxes.forEach(function(b){
      var f = b.getAttribute('data-facet'), v = b.getAttribute('data-value');
      var n = (r.counts[f] && r.counts[f][v]) || 0;
      b.parentNode.querySelector('.n').textContent = n;
      b.parentNode.classList.toggle('zero', !n && !b.checked);
      b.disabled = !n && !b.checked;
    });
    document.getElementById('search-count').textContent = r.visible.length + ' of ' + items.length;
    if (!r.visible.length) { state.sys = null; clearSelection(); }
    else if (!state.sys || !shown[state.sys]) select(r.visible[0]); else select(state.sys);
    history.replaceState(null, '', C.buildHash(state) || location.pathname);
  }
  function readControls(){
    state.q = search.value;
    state.selected = {};
    boxes.forEach(function(b){
      if (!b.checked) return;
      var f = b.getAttribute('data-facet');
      (state.selected[f] = state.selected[f] || []).push(b.getAttribute('data-value'));
    });
  }
  search.value = state.q;
  boxes.forEach(function(b){
    var sel = state.selected[b.getAttribute('data-facet')] || [];
    b.checked = sel.indexOf(b.getAttribute('data-value')) >= 0;
    b.addEventListener('change', function(){ readControls(); render(); });
  });
  search.addEventListener('input', function(){ readControls(); render(); });
  function setTree(open){
    [].forEach.call(document.querySelectorAll('.nav-list details'), function(g){ g.open = open; });
  }
  document.getElementById('expand-all').addEventListener('click', function(){ setTree(true); });
  document.getElementById('collapse-all').addEventListener('click', function(){ setTree(false); });
  document.getElementById('clear-all').addEventListener('click', function(){
    search.value = ''; boxes.forEach(function(b){ b.checked = false; });
    readControls(); render(); search.focus();
  });
  (function(){
    // A draggable splitter between the system list and the detail pane.
    var app = document.querySelector('.app'), bar = document.getElementById('splitter');
    if (!app || !bar) return;
    var KEY = 'btap-catalog-sidebar-width', DEFAULT = 320;
    function clamp(w){ return Math.max(200, Math.min(w, Math.round(window.innerWidth * 0.7))); }
    function setWidth(w, save){
      w = clamp(w); app.style.setProperty('--sidebar-w', w + 'px');
      bar.setAttribute('aria-valuenow', w);
      if (save) { try { localStorage.setItem(KEY, String(w)); } catch (e) {} }
    }
    var saved = null;
    try { saved = parseInt(localStorage.getItem(KEY), 10); } catch (e) {}
    setWidth(saved > 0 ? saved : DEFAULT, false);
    var startX = 0, startW = 0;
    function move(e){ setWidth(startW + (e.clientX - startX), false); }
    function stop(e){
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', stop);
      bar.classList.remove('dragging'); document.body.classList.remove('resizing');
      setWidth(document.getElementById('sidebar').getBoundingClientRect().width, true);
    }
    bar.addEventListener('pointerdown', function(e){
      e.preventDefault(); startX = e.clientX;
      startW = document.getElementById('sidebar').getBoundingClientRect().width;
      bar.classList.add('dragging'); document.body.classList.add('resizing');
      document.addEventListener('pointermove', move);
      document.addEventListener('pointerup', stop);
    });
    bar.addEventListener('dblclick', function(){ setWidth(DEFAULT, true); });
    bar.addEventListener('keydown', function(e){
      var w = document.getElementById('sidebar').getBoundingClientRect().width;
      if (e.key === 'ArrowLeft') { e.preventDefault(); setWidth(w - 24, true); }
      else if (e.key === 'ArrowRight') { e.preventDefault(); setWidth(w + 24, true); }
    });
  })();
  document.addEventListener('keydown', function(e){
    if (e.key === '/' && document.activeElement !== search){ e.preventDefault(); search.focus(); }
    else if (e.key === 'Escape' && document.activeElement === search){ search.value = ''; readControls(); render(); }
  });
  document.addEventListener('change', function(e){
    if (!e.target.classList || !e.target.classList.contains('plant-pick')) return;
    var card = e.target.closest('.system-detail'), code = card.querySelector('pre.build code');
    var picks = [].map.call(card.querySelectorAll('.plant-pick'), function(s){
      return [s.getAttribute('data-keyword'), s.value];
    });
    code.textContent = C.buildCall(code.getAttribute('data-call'), picks);
    var box = e.target.closest('.plants');
    if (!box || !box.getAttribute('data-combos')) return;
    var hwSel = box.querySelector('[data-keyword="hw_plant"]'),
        chwSel = box.querySelector('[data-keyword="chw_plant"]');
    function values(sel){ return [].map.call(sel.options, function(o){ return o.value; }); }
    var got = C.comboMarks(JSON.parse(box.getAttribute('data-combos')),
                           JSON.parse(box.getAttribute('data-marks')),
                           values(hwSel), values(chwSel), hwSel.value, chwSel.value);
    [[hwSel, got.hw], [chwSel, got.chw]].forEach(function(pair){
      [].forEach.call(pair[0].options, function(o, i){
        o.textContent = o.getAttribute('data-label') + pair[1][i];
      });
    });
  });
  document.addEventListener('click', function(e){
    var tab = e.target.closest ? e.target.closest('.tab') : null;
    if (tab){
      var bar = tab.parentNode, box = bar.parentNode;
      [].forEach.call(bar.querySelectorAll('.tab'), function(t){ t.classList.remove('active'); });
      tab.classList.add('active');
      [].forEach.call(box.querySelectorAll('.tab-panel'), function(p){ p.classList.remove('active'); });
      var target = document.getElementById(tab.getAttribute('data-tab'));
      if (target) target.classList.add('active');
      return;
    }
    var it = e.target.closest ? e.target.closest('.nav-item') : null;
    if (it){ select(it.getAttribute('data-id')); history.replaceState(null, '', C.buildHash(state)); window.scrollTo(0, 0); }
  });
  document.documentElement.classList.add('js');
  render();
})(BtapCatalog); }
"""


CSS = """* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
       color: #111; background: #f4f6f8; line-height: 1.45; font-size: 14px; }
.topbar { background: #fff; border-bottom: 1px solid #d0d7de; padding: 1rem 1.5rem; }
h1 { font-size: 1.45rem; margin-bottom: .2rem; }
p.meta { color: #444; font-size: .85rem; max-width: 60rem; margin-bottom: .5rem; }
.legend { font-size: .78rem; margin: .25rem 0; display: flex; flex-wrap: wrap; gap: .7rem; align-items: center; }
.legend strong { margin-right: .2rem; }
.lk-note { color: #667; font-style: italic; }
.lk, .gk { display: inline-flex; align-items: center; gap: .3rem; white-space: nowrap; }
.sw { display: inline-block; width: .9rem; height: .9rem; border-radius: .2rem; }
.gk-svg { width: 20px; height: 20px; }

.app { display: flex; align-items: flex-start; gap: 0; padding: 1rem 1.5rem; --sidebar-w: 320px; }
.sidebar { flex: 0 0 var(--sidebar-w); width: var(--sidebar-w); position: sticky; top: 1rem;
           max-height: calc(100vh - 2rem); overflow-y: auto; background: #fff;
           border: 1px solid #d0d7de; border-radius: .5rem; padding: .6rem; }
.search-wrap { position: sticky; top: 0; background: #fff; padding-bottom: .5rem;
               display: flex; flex-direction: column; gap: .25rem; }
#system-search { width: 100%; padding: .45rem .6rem; font-size: .9rem; border: 1px solid #b8c0c8;
                 border-radius: .4rem; }
#search-count { font-size: .72rem; color: #667; padding-left: .1rem; }
.nav-type .nav-item { display: block; width: 100%; text-align: left; border: none; background: none;
            font: inherit; font-size: .8rem; color: #24313c; padding: .3rem .5rem; border-radius: .35rem;
            cursor: pointer; word-break: break-word; }
.nav-item:hover { background: #eef2f5; }
.nav-item.active { background: #1a5276; color: #fff; font-weight: 600; }

.detail-pane { flex: 1; min-width: 0; background: #fff; border: 1px solid #d0d7de;
               border-radius: .5rem; padding: 1rem 1.2rem; }
.system-detail { display: none; }
.system-detail.active { display: block; }
.detail-head { display: flex; flex-wrap: wrap; gap: .5rem; align-items: center; }
.detail-head code { font-size: 1rem; font-weight: 700; background: #eef2f5; padding: .2rem .5rem;
                    border-radius: .3rem; word-break: break-word; }
.badge { display: inline-block; padding: .1rem .5rem; border-radius: .3rem; font-weight: 700;
         font-size: .72rem; color: #fff; }
.badge-family { background: #34495e; } .badge-sys { background: #1a5276; }
.desc { font-size: .85rem; color: #444; margin-bottom: .8rem; }

.tabs { margin-top: .4rem; }
.tab-bar { display: flex; flex-wrap: wrap; gap: .2rem; border-bottom: 2px solid #d0d7de; margin-bottom: .6rem; }
.tab { border: none; background: none; font: inherit; font-size: .82rem; font-weight: 600; color: #555;
       padding: .4rem .8rem; cursor: pointer; border-bottom: 2px solid transparent; margin-bottom: -2px; }
.tab:hover { color: #1a5276; }
.tab.active { color: #1a5276; border-bottom-color: #1a5276; }
.tab-panel { display: none; }
.tab-panel.active { display: block; }
.diagram { overflow-x: auto; }
/* Render SVGs at their intrinsic size (fixed box/gap constants) so a
   component box is the same physical size in every system; wide loops
   scroll horizontally in .diagram instead of shrinking to fit. */
.diagram svg { width: auto; height: auto; max-width: none; display: block; }

.chips { display: flex; flex-wrap: wrap; gap: .4rem; }
.chip-eq { display: inline-block; background: #e8f0f3; border: 1px solid #aebfc9; border-radius: 1rem;
           padding: .15rem .7rem; font-size: .8rem; font-weight: 600; color: #21618c; }
.note { font-size: .82rem; color: #555; font-style: italic; margin: .3rem 0; }
.note-err { color: #9a6700; font-style: normal; font-weight: 600; }
footer { margin: 1.5rem; font-size: .75rem; color: #555; }

.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
.search-meta { display: flex; justify-content: space-between; align-items: center; }
#clear-all { border: 1px solid #b8c0c8; background: #fff; border-radius: .35rem; font: inherit;
             font-size: .72rem; padding: .1rem .5rem; cursor: pointer; }
#clear-all:hover, #clear-all:focus-visible { border-color: #1a5276; color: #1a5276; }
.filters { margin: .3rem 0 .6rem; border-top: 1px solid #e3e8ec; }
.fgroup { border-bottom: 1px solid #e3e8ec; padding: .25rem 0; }
.fgroup summary { cursor: pointer; font-size: .72rem; font-weight: 700; text-transform: uppercase;
                  letter-spacing: .04em; color: #4a5866; padding: .2rem .1rem; }
.fgroup .chips { padding: .3rem 0 .2rem; gap: .3rem; }
.chip { display: inline-flex; align-items: center; gap: .25rem; border: 1px solid #c5cfd6;
        border-radius: 1rem; padding: .1rem .55rem; font-size: .75rem; cursor: pointer; background: #fff; }
.chip input { margin: 0; }
.chip:has(input:checked) { background: #1a5276; border-color: #1a5276; color: #fff; }
.chip .n { color: #6b7884; font-variant-numeric: tabular-nums; }
.chip:has(input:checked) .n { color: #d6e4ef; }
.chip.zero { opacity: .45; cursor: default; }
.chip:focus-within { outline: 2px solid #1a5276; outline-offset: 1px; }
/* The tree: Category > System type > (subgroup >) variant. Every level is a
   <details> with the same disclosure marker; each child level is indented by
   one step and hangs off a guide line, so nesting reads at a glance. */
.nav-list details > summary { list-style: none; cursor: pointer; display: flex; align-items: baseline;
                              gap: .35rem; padding: .18rem .3rem; border-radius: .3rem; }
.nav-list details > summary::-webkit-details-marker { display: none; }
.nav-list details > summary::before { content: "▸"; flex: 0 0 .7rem; color: #6b7884;
                                      transition: transform .12s; display: inline-block; }
.nav-list details[open] > summary::before { transform: rotate(90deg); }
.nav-list details > summary:hover { background: #eef2f5; }
.nav-list details > summary:focus-visible { outline: 2px solid #1a5276; outline-offset: 1px; }
.nav-list .n { margin-left: auto; color: #6b7884; font-weight: 400; font-size: .72rem;
               font-variant-numeric: tabular-nums; }
.nav-cat { margin-top: .35rem; }
.nav-cat > summary { font-size: .72rem; text-transform: uppercase; letter-spacing: .05em;
                     font-weight: 700; color: #4a5866; }
.nav-type > summary { font-size: .8rem; font-weight: 600; color: #24313c; }
.nav-sub > summary { font-size: .78rem; color: #34495e; }
.nav-cat > .nav-type, .nav-type > .nav-item, .nav-type > .nav-sub, .nav-type > .nav-shared,
.nav-sub > .nav-item, .nav-sub > .nav-shared {
  margin-left: .65rem; padding-left: .55rem; border-left: 1px solid #d8dee4; }
.nav-item { padding-top: .2rem; padding-bottom: .2rem; padding-right: .3rem; }
.nav-type > .nav-item, .nav-sub > .nav-item { width: calc(100% - .65rem); }
.nav-detail { display: block; font-weight: 400; font-size: .74rem; color: #55626e; }
.nav-item.active .nav-detail { color: #dbe7f0; }
.nav-shared { font-size: .7rem; color: #6b7884; padding-top: 0; padding-bottom: .15rem; }
.tree-tools { display: flex; gap: .35rem; }
.tree-tools button { border: 1px solid #b8c0c8; background: #fff; border-radius: .35rem; font: inherit;
                     font-size: .75rem; padding: .15rem .5rem; cursor: pointer; }
.tree-tools button:hover, .tree-tools button:focus-visible { border-color: #1a5276; color: #1a5276; }
.splitter { flex: 0 0 .9rem; align-self: stretch; cursor: col-resize; position: relative;
            touch-action: none; }
.splitter::after { content: ""; position: absolute; top: 0; bottom: 0; left: 50%; width: 3px;
                   margin-left: -1.5px; border-radius: 2px; background: #d0d7de; }
.splitter:hover::after, .splitter.dragging::after, .splitter:focus-visible::after {
  background: #1a5276; }
.splitter:focus-visible { outline: none; }
body.resizing { cursor: col-resize; user-select: none; }
.nav-item:focus-visible { outline: 2px solid #1a5276; }
h2.display { font-size: 1.1rem; color: #12344d; margin-bottom: .35rem; text-wrap: balance; }
.detail-head { display: flex; flex-wrap: wrap; gap: .4rem; align-items: center; margin-bottom: .3rem; }
code.sysid { font-size: .95rem; font-weight: 700; background: #eef2f5; padding: .15rem .45rem;
             border-radius: .3rem; }
.badge { background: #e3ebf1; color: #1f3a4d; font-weight: 600; }
.plants p.plant { margin: .2rem 0; font-size: .9rem; }
.plants select { font: inherit; max-width: 100%; }
.aka { font-size: .8rem; color: #55626e; }
pre.build { background: #f6f8fa; border: 1px solid #e1e6ea; border-radius: .35rem;
            padding: .35rem .6rem; font-size: .8rem; overflow-x: auto; margin: .5rem 0; }
.facts-wrap { margin: .3rem 0 .8rem; font-size: .82rem; }
.facts-wrap summary { cursor: pointer; font-weight: 600; color: #1a5276; }
table.facts { border-collapse: collapse; margin-top: .3rem; }
table.facts th { text-align: left; font-weight: 600; color: #4a5866; padding: .1rem .8rem .1rem 0; }
table.facts td { padding: .1rem 0; }
html:not(.js) .system-detail { display: block; border-top: 1px solid #d0d7de; padding-top: 1rem;
                               margin-top: 1rem; }

@media (max-width: 760px) {
  .app { flex-direction: column; gap: 1rem; }
  .splitter { display: none; }
  .sidebar { position: static; width: 100%; flex-basis: auto; max-height: 40vh; }
}
@media print {
  .sidebar, .splitter, .topbar .legend { display: none; }
  .system-detail { display: block; break-inside: avoid; }
  .tab-panel { display: block; }
  * { print-color-adjust: exact; -webkit-print-color-adjust: exact; }
}
"""
