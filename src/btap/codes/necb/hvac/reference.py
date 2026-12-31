"""NECB performance-path helpers: reference HVAC selection (Table 8.4.4.7.-A/-B) and
the proposed->reference transform (port of btap-necb's hvac/reference.rb).

All rule content lives in each edition's own reference_rules.json (vendored, with
article-level provenance); this code is a rules interpreter, not a rules store.

Port notes (D-79): Ruby's symbol keys collapse to str throughout — the
characterization facts dict, the building info dict and the assignment actions
are all str-keyed/str-valued.

SELECTION produces one of three actions: 'build', 'copy_proposed' or
'through_the_wall'. A RETURNED post-merge assignment may carry a fourth,
`MIXED_SOURCE_ACTIONS` ('mixed'), because the merge keys on
``[catalog_name, config]`` and not on action, so one construction can cover
blocks that reached it by different branches. Its `source_actions` map holds
the per-block truth; see that field and the constant.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field

import openstudio

from btap._compat import NullAudit, opt, ruby_round, sorted_by_name
from btap.audit import emit_coverage
from btap.codes import resolve
from btap.codes.necb import code_id, rulesdata
from btap.costing.hvac import geometry as _costing_geometry
from btap.modeling.hvac import classify as _classify
from btap.modeling.hvac import efficiency as _efficiency
from btap.modeling.hvac import ventilation as _ventilation
from btap.modeling.hvac.components import coils as _coils
from btap.modeling.hvac.components import schedules as _schedules
from btap.modeling.hvac.systems import evap_cooler as _evap_cooler
from btap.modeling.hvac.systems import plant_loops
from btap.modeling.hvac.systems.plant_loops import BOILER_PART_LOAD_CLASS_FEATURE
from btap.simulation import translation as _simulation_translation


def rules(edition):
    """This edition's HVAC reference ruleset — a shim over the family's ONE
    loader (:func:`btap.codes.necb.rulesdata.load`), which owns the cache.

    :param edition: the NECB edition ('2020' or '2025')
    :return: dict — the edition's manifest-declared ``hvac`` rule file
    """
    return rulesdata.load("hvac", code_id(edition))


#: `Assignment.action` when a merge absorbed assignments whose SELECTION
#: branches differed. The merge keys on `[catalog_name, config]` and not on
#: action — adding action would split one Note (2) common ventilation system
#: into two central MAUs — so one construction can cover blocks that reached
#: it by different branches, and no single branch describes it.
#:
#: It is deliberately not `None` (which reads as "never set") and deliberately
#: not one of the branch names. `source_actions` carries the per-block truth.
#: Every post-merge consumer compares against `'copy_proposed'`, and a copied
#: assignment is never merged, so this value behaves as "replaced" everywhere
#: it is tested (Sol, `162`).
MIXED_SOURCE_ACTIONS = 'mixed'


@dataclass
class Assignment:
    """One reference-system assignment for a group of zones."""

    zones: list = field(default_factory=list)
    category: str | None = None
    reference_system: object = None
    catalog_name: str | None = None
    config: dict | None = None
    energy_type: str | None = None
    action: str | None = None
    articles: list = field(default_factory=list)
    #: True when this assignment's `copy_proposed` rests on the bare-DX
    #: INFERENCE rather than on observed equipment (D-108, AHJ-23). It travels
    #: on the assignment because the verdict is withheld in `path.py`, which
    #: has no view of the group facts by then.
    equipment_class_inferred: bool = False
    #: D-115: the service ('cooling') 8.4.x.1.(5) requires ABSENT that this
    #: reference system cannot be built without; the run withholds its
    #: determination rather than compare against a reference that has it.
    presence_not_expressible: str | None = None
    #: D-115: unrecognised conditioning component types that make this block's
    #: absence of heating or cooling unestablished; the run withholds.
    presence_not_established: list | None = None
    #: Categories in one retained thermal block selected incompatible reference
    #: systems. The chosen assignment is diagnostic only; the verdict is withheld.
    target_selection_conflict: dict | None = None
    #: A strict-majority floor-area rule selected the category for this block;
    #: the assumption requires AHJ approval.
    target_selection_assumption: dict | None = None
    #: ``{block: action}`` for every selection assignment this one absorbed.
    #: The merge keys on ``[catalog_name, config]`` and NOT on ``action``,
    #: deliberately — adding action would split one Note (2) common ventilation
    #: system into two central MAUs — so one construction can legitimately
    #: cover blocks whose SELECTION branches differed. `action` is then a
    #: scalar that cannot describe all of them, so a HETEROGENEOUS merge sets
    #: it to `MIXED_SOURCE_ACTIONS` and this map carries which block took
    #: which branch; a homogeneous merge keeps its common branch there.
    #: Publishing the first absorbed branch for the whole
    #: construction claimed one branch applied to every block: a `build` Data
    #: Processing block and a `through_the_wall` residential block on one
    #: proposed VAV loop resolve to the same gas System 1 catalogue and config,
    #: and whichever sorted first supplied the label for both (Sol, `160`).
    source_actions: dict = field(default_factory=dict)


def select_reference_systems(*, facts, building, code='necb2020', audit=None,
                             proposed_annual=None):
    """Select the NECB reference HVAC system for every zone group of a characterized
    model. Pure logic: no model access — everything comes from the facts dict (see
    btap.modeling.characterize) and the building info.

    :param facts: dict — btap.modeling.characterize output
    :param building: dict — 'storeys' (above-ground count), optional
        'zone_space_types' ({zone name => catalogued space records}), 'kitchen_hood_zones',
        'refrigerated_zones' (lists of zone names for conditions the model cannot express),
        'ancillary_spaces' ({space name => host space name}: Table -A Note (2)
        declarations, checked against the model's vicinity and floor areas)
    :param code: the code id, e.g. 'necb2020'
    :param audit: AuditLog or None
    :return: list[Assignment]
    """
    return _select_reference_systems(facts=facts, building=building,
                                     ruleset=resolve(code),
                                     audit=audit, proposed_annual=proposed_annual)


def _select_reference_systems(*, facts, building, ruleset, audit=None,
                              proposed_annual=None):
    """The Table 8.4.4.7.-A selection against ONE resolved edition (Stage 6)."""
    audit = audit if audit is not None else NullAudit()
    rules_data = ruleset.rules("hvac")
    selection = rules_data['selection']
    building = _resolve_legacy_zone_types(
        building, selection, ruleset.edition, audit)
    building = _apply_ancillary_designations(building, selection, audit)
    definitions = rules_data['system_definitions']
    hp_rules = rules_data['heat_pump_reference']

    assignments = []
    # The multi-energy disclosure dedupes per serving system. The set is
    # scoped to THIS call rather than written into `facts`, which is the
    # caller's dict and documented as pure input — two calls on one dict used
    # to yield one disclosure (Fable, `117`).
    disclosed: set = set()
    #: Article 13.(2)(g) elections already made in THIS selector call,
    #: keyed by `_election_scope`. Call-scoped for the same reason
    #: `disclosed` is: `facts` is the caller's dict and documented as
    #: pure input, so two calls on one dict must not share state.
    elected: dict = {}
    for group in facts['zone_groups']:
        if not (group['heated'] or group['cooled']):
            continue  # unconditioned: no reference system

        # ONE ASSIGNMENT PER THERMAL BLOCK, not per serving system.
        #
        # This iterated the GROUP — zones sharing one PROPOSED air loop — and
        # treated it as the unit Sentence 8.4.x.7.(1) assigns a system to. It
        # is not: it is a serving set. The consequence was a reference
        # "single-zone" System 3 built as ONE air loop over five thermal
        # blocks, its supply temperature following one elected control zone
        # while the other four drifted — 932 unmet heating hours in sample
        # 18's reference, which fails 8.4.1.2.(3) and made the run report NOT
        # COMPLIANT for the reference's failure rather than the proposed
        # building's performance.
        #
        # Sol's `139` ruled it, against the Code and the NRC User's Guide
        # rather than the legacy gem: Division A defines a single-zone
        # secondary system as one serving only ONE thermal block; 8.4.x.1.(4)(c)
        # keeps the proposed building's thermal blocks in the reference; and the
        # Guide's Figures 8-3, 8-4 and 8-7 each say "each thermal block is
        # considered separate from all other thermal blocks". Its Example 8-4
        # is decisive: to serve two proposed zones with one System 4 unit the
        # modeller must MERGE the zones, not attach two retained zones to one
        # "single-zone" unit.
        #
        # The architecture already separated these concerns and only this
        # iteration conflated them: the merge step below re-groups by catalogue
        # identity, so selecting per block gives Systems 3 and 4 and the
        # heat-pump redirects one unit each while 1/2/5/6 recombine.
        #
        # System 1 MERGES, which the first version of this comment had wrong.
        # Only Systems 3 and 4 are labelled "Single-zone" in Table 8.4.x.7.-B;
        # System 1 is a "Unitary air conditioner" whose Note (2) central
        # make-up air unit serves its blocks together, and Note (3)'s facade
        # split belongs to System 6 alone (Sol, `143`/`145`).
        #
        # The serving GROUP stays the source of truth for service-set facts —
        # fuels, plant correspondence, DCV, dispatch, Article 9/10 allocation —
        # which is Sol's first disposition item: keep `zone_groups`, stop using
        # it as the block partition.
        # The Article 13 election's scope, computed from the ORIGINAL group
        # BEFORE it is split: `_election_scope` reads `group['zones']`, and a
        # block view has one. (g)(ii) also reaches sibling groups sharing a
        # source water loop, which only the unsplit group can see.
        scope_loops, scope_zones, scope_sentence = _election_scope(group, facts, proposed_annual)
        election_key = (tuple(sorted(scope_loops)), tuple(sorted(scope_zones)),
                        scope_sentence)
        # TWO PASSES over the blocks, because the 8.4.x.9.(5) disclosure must
        # name the blocks that actually RECEIVE the single-fuel substitution.
        # A mixed service set — one residential block retained by
        # `copy_proposed`, four replaced — kept both proposed fuels on the
        # copied block, so listing it among the affected blocks over-claims the
        # reach of a question it never faced (Sol, `143`). `_finalize` for one
        # block cannot see the others' actions, so the actions are decided
        # first and the substituted set is stamped on every view.
        planned = []
        unsized = []
        for block in _blocks_of(group, election_key):
            category = _category_for(block, building, selection, audit)
            assignment = _assign(block, category, building, selection, audit,
                                 unsized=unsized)
            assignment.target_selection_conflict = block.get(
                '_category_selection_conflict')
            assignment.target_selection_assumption = block.get(
                '_category_selection_assumption')
            planned.append((block, assignment))
        if unsized:
            # ONE warning per serving system, naming exactly the blocks whose
            # smaller-system branch was assumed — not the first block, and not
            # every block on the system.
            reached = sorted({name for zones, _ in unsized for name in zones})
            articles = sorted({article for _, article in unsized})
            audit.warn(
                'selection',
                'cooling-capacity threshold rule needs a sized model — '
                'smaller-system branch assumed',
                target=','.join(reached),
                inputs={'blocks_assigned_on_this_basis': reached,
                        'serving_system': group['air_loop'] or reached[0]},
                article='; '.join(articles))
        substituted = sorted(
            name for block, assignment in planned
            if assignment is not None and assignment.action != 'copy_proposed'
            for name in block['zones'])
        for block, assignment in planned:
            block['_substituted_blocks'] = substituted
            result = _finalize(assignment, block, definitions, selection, facts,
                               audit, hp_rules=hp_rules,
                               proposed_annual=proposed_annual,
                               ruleset=ruleset, disclosed=disclosed,
                               elected=elected)
            if result is not None:
                assignments.append(result)
    return assignments


def _blocks_of(group, election_key=None):
    """One view per retained thermal block in ``group``.

    Each view narrows ``zones`` to a single block and inherits every other
    key, so the block carries its serving system's facts without the group
    pretending to be one block.

    ``design_cooling_kw`` is inherited UNCHANGED, deliberately. It is a
    group-level quantity and the one rule that reads it — Table 8.4.x.7.-A's
    "Where the proposed building or space has a cooling capacity exceeding
    20 kW" for a Data Processing Area — turns on whether "building or space"
    means the serving system or the block. That is a separate Code reading,
    not something to decide by inheritance: this change alters WHICH blocks get
    their own unit, not WHAT a capacity threshold measures. Splitting it would
    silently move a Code threshold's basis.
    """
    serving = tuple(group['zones'])
    # `_origin_group` is the UNSPLIT group, carried because some questions are
    # not the block's to answer. The Article 13 election is one: it weighs the
    # proposed heat pump's auxiliary energy over every block that heat pump
    # serves, so handing it a one-block view makes it elect from one block's
    # auxiliary fuel and call that the answer for all of them.
    extra = {'_serving_zones': serving, '_election_key': election_key,
             '_origin_group': group}
    if len(serving) == 1:
        return [dict(group, **_block_presence(group, serving[0]), **extra)]
    return [dict(group, zones=[zone], **_block_presence(group, zone), **extra)
            for zone in serving]


def _block_presence(group, zone):
    """`heated`/`cooled` for ONE block: its own zone's presence, not the
    serving group's union (#282). A heating-only air loop on two zones with a
    PTAC in one of them is a cooled block and an uncooled one, and 8.4.x.1.(5)
    is decided per block. Everything else (plant, fuels, equipment class)
    stays the group's. Facts without `zone_presence` keep the group's flags."""
    record = (group.get('zone_presence') or {}).get(zone)
    if record is None:
        return {}
    return {'heated': bool(record['heated']), 'cooled': bool(record['cooled'])}


def conditioned_blocks(facts):
    """``{'heating': [block, ...], 'cooling': [block, ...]}``: the thermal
    blocks the proposed building heats, and the ones it cools.

    D-116 counts 8.4.1.2.(3)/(4) unmet hours only over these blocks. The facts
    are the same 8.4.x.1.(5) presence facts `_apply_presence` reads (D-115),
    taken from the same `_blocks_of` views, whose `heated`/`cooled` are each
    block's own (`_block_presence`, #282) rather than its serving group's. So
    a block's reference has a service exactly when it is in that service's
    list here. This is the ONE place the verdict reads presence.
    """
    heating, cooling = set(), set()
    for group in facts['zone_groups']:
        for block in _blocks_of(group):
            if block['heated']:
                heating.update(block['zones'])
            if block['cooled']:
                cooling.update(block['zones'])
    return {'heating': sorted(heating), 'cooling': sorted(cooling)}




# ---- category election from exact catalog identities across a thermal block ----

def _selection_article_base(selection):
    return selection["article"].split(".(", 1)[0]


def _selection_table_citation(selection):
    return f"Table {selection['table']}"


def _configured_zone_type_alias(selection, label):
    aliases = selection.get('zone_type_aliases', {})
    if label in aliases:
        return aliases[label]
    normalized = str(label or '').casefold()
    return next((value for key, value in aliases.items()
                 if key.casefold() == normalized), None)


def _resolve_legacy_zone_types(building, selection, edition, audit):
    """Translate legacy string overrides only through exact catalog identities."""
    legacy_types = (building or {}).get('zone_types')
    if not legacy_types:
        return building

    from btap.codes.necb import loads

    info = dict(building)
    zone_space_types = {
        zone: [dict(record) for record in records]
        for zone, records in (info.get('zone_space_types') or {}).items()
    }
    resolved = {}
    unresolved = {}

    for zone, label in legacy_types.items():
        label = str(label or '')
        records = zone_space_types.get(zone, [])
        alias = _configured_zone_type_alias(selection, label)
        pair = ((alias['building_type'], alias['space_type'])
                if alias else None)
        if pair is None and records:
            matches = {
                (record['building_type'], label)
                for record in records
                if record.get('building_type')
                and loads.SpaceTypes.find(record['building_type'], label,
                                          edition=edition)
            }
            if len(matches) == 1:
                pair = next(iter(matches))
        if pair is None and not records:
            matches = {
                (row['building_type'], row['space_type'])
                for row in loads.table(edition, 'space_types')
                if row['space_type'] == label
            }
            if len(matches) == 1:
                pair = next(iter(matches))

        catalog_record = (loads.SpaceTypes.find(*pair, edition=edition)
                          if pair else None)
        if catalog_record is None:
            unresolved[zone] = label
            if not records:
                records = [{
                    'space': None,
                    'building_type': None,
                    'space_type': label,
                    'catalog_category': None,
                    'floor_area_m2': 1.0,
                }]
            for record in records:
                record['unresolved_override'] = label
            zone_space_types[zone] = records
            continue

        zone_space_types[zone] = [{
            **record,
            'building_type': pair[0],
            'space_type': pair[1],
            'catalog_category': catalog_record[
                'necb_hvac_system_selection_type'],
        } for record in records] or [{
            'space': None,
            'building_type': pair[0],
            'space_type': pair[1],
            'catalog_category': catalog_record[
                'necb_hvac_system_selection_type'],
            'floor_area_m2': 1.0,
        }]
        resolved[zone] = {'requested': label,
                          'building_type': pair[0],
                          'space_type': pair[1]}

    info.pop('zone_types', None)
    info['zone_space_types'] = zone_space_types
    if resolved:
        audit.info(
            'characterize',
            'legacy zone_types overrides resolved through exact catalog pairs',
            inputs={'resolved_zone_types': resolved}, ruling='D-121')
    if unresolved:
        audit.warn(
            'characterize',
            'legacy zone_types overrides do not resolve to an exact catalog '
            'pair; their affected thermal blocks will use a provisional '
            'category and conditional determination',
            inputs={'unresolved_zone_types': unresolved}, ruling='D-121')
    return info


_SPACE_TYPE_SCHEDULE_SUFFIX = re.compile(r'-sch-[A-K]\Z')


def _record_category(record, selection):
    """One space record's Table -A category from its exact catalog identity.

    :return: dict — ``category``, ``basis``, ``ruling`` and ``unresolved``
        (True where the category is provisional and cites AHJ-32)
    """
    categories = {entry['category'] for entry in selection['categories']}
    aliases = selection.get('catalog_category_aliases', {})
    overrides = {
        (entry['building_type'], entry['space_type']): entry
        for entry in selection.get('catalog_category_overrides', ())
    }
    closest_types = selection.get('closest_space_types', {})
    building_type = record.get('building_type')
    space_type = record.get('space_type')
    override = overrides.get((building_type, space_type))
    raw_category = record.get('catalog_category')
    ruling = 'D-121'
    unresolved = False
    if override:
        category = override['category']
        basis = override['basis']
        ruling = override.get('ruling', ruling)
        unresolved = bool(override.get('conditional'))
    elif raw_category == 'Wildcard':
        base_type = _SPACE_TYPE_SCHEDULE_SUFFIX.sub('', space_type or '')
        mapping = closest_types.get(base_type)
        category = mapping['category'] if mapping else None
        basis = (mapping['basis'] if mapping else
                 'no authored closest-type mapping for this Wildcard row')
    else:
        category = aliases.get(raw_category, raw_category)
        basis = ('exact configured space-type alias'
                 if record.get('catalog_alias') else
                 'NECB space-type catalog classification')

    if category not in categories:
        unresolved = True
        category = selection['default_category']
        basis = 'explicit fallback: no supported catalog category was resolved'
    if record.get('unresolved_override'):
        unresolved = True
    return {'category': category, 'basis': basis, 'ruling': ruling,
            'unresolved': unresolved}


# ---- Table -A Notes (1) and (2): declared ancillary spaces ----

def _ancillary_designations(building, selection):
    """Check the submitter's Table -A Note (2) declarations against the model.

    ``building['ancillary_spaces']`` maps an ancillary space's name to the
    name of a space of the larger type it serves. Note (2) makes "small
    individual spaces ... located among larger spaces of another space type"
    take that larger type's system. The tool verifies the parts the model can
    show and leaves "small" and "serving" to the declaration, because the Code
    gives no threshold for either:

    * both names are floor-area spaces, distinct, and the host is not itself
      declared ancillary;
    * VICINITY (Note (1)): the connected cluster of declared ancillary
      spaces reaches the host's type region — the host plus every linked
      space of the host's category — through same-zone or matched-interior-
      surface links;
    * "larger spaces": the cluster's combined floor area is less than that
      region's.

    :return: (designations, moot, problems) — ``designations`` maps each
        accepted space to its evidence, ``moot`` lists declarations whose
        space already has the host's category, ``problems`` lists refusals
    """
    declared = building.get('ancillary_spaces')
    if not declared:
        return {}, [], []
    if not isinstance(declared, Mapping) or not all(
            isinstance(space, str) and isinstance(host, str)
            for space, host in declared.items()):
        return {}, [], ['ancillary_spaces must map each ancillary space name '
                        'to the name of the host space it serves']

    index, links = _ancillary_space_index(
        building.get('zone_space_types') or {}, selection)

    def area(name):
        return float(index[name][1].get('floor_area_m2') or 0.0)

    designations, moot, problems = {}, [], []
    pending = {}
    for space, host in sorted(declared.items()):
        missing = [name for name in (space, host) if name not in index]
        if missing:
            problems.append(
                f"'{space}' -> '{host}': "
                + ', '.join(f"'{name}'" for name in missing)
                + ' is not a floor-area space in the model')
            continue
        if space == host:
            problems.append(f"'{space}' is declared ancillary to itself")
            continue
        if host in declared:
            problems.append(
                f"'{space}' -> '{host}': '{host}' is itself declared ancillary "
                f"to '{declared[host]}'; declare each ancillary space against "
                'a space of the larger type')
            continue
        own = index[space][2]
        host_category = index[host][2]
        if own['category'] == host_category['category']:
            moot.append({'space': space, 'host_space': host,
                         'category': own['category']})
            continue
        pending[space] = (host, own, host_category)

    active = set(pending)
    region_by_space = {}
    for space, (host, _own, host_category) in pending.items():
        region = _ancillary_host_region(
            host, index, links, excluded=active)
        region_by_space[space] = {
            'region': region,
            'category': host_category,
            'area': sum(area(name) for name in sorted(region)),
        }

    for cluster in _connected_components(active, links):
        region_keys = {
            tuple(sorted(region_by_space[space]['region']))
            for space in cluster
        }
        if len(region_keys) != 1:
            for space in cluster:
                host = pending[space][0]
                problems.append(
                    f"'{space}' -> '{host}': connected ancillary cluster "
                    f"{cluster!r} maps to different host-type regions")
            continue

        region_data = region_by_space[cluster[0]]
        region = region_data['region']
        category = region_data['category']
        region_area = region_data['area']
        cluster_area = sum(area(name) for name in cluster)
        if not any(set(links[name]) & region for name in cluster):
            for space in cluster:
                host = pending[space][0]
                problems.append(
                    f"'{space}' -> '{host}': ancillary cluster {cluster!r} "
                    f"is not located among the {category['category']} spaces "
                    f"around '{host}' — no same-zone or matched-interior-"
                    "surface path connects it to that host region")
            continue
        if cluster_area >= region_area:
            for space in cluster:
                host = pending[space][0]
                problems.append(
                    f"'{space}' -> '{host}': ancillary cluster {cluster!r} "
                    f"({cluster_area:.1f} m2) is not smaller than the "
                    f"{category['category']} host region "
                    f"({region_area:.1f} m2)")
            continue

        for space in cluster:
            host, own, host_category = pending[space]
            vicinity = _path_to_region(space, cluster, region, links)
            designations[space] = {
                'host_space': host,
                'own_category': own['category'],
                'host_category': host_category['category'],
                'host_basis': host_category['basis'],
                'host_ruling': host_category['ruling'],
                'host_unresolved': host_category['unresolved'],
                'floor_area_m2': area(space),
                'host_type_spaces': sorted(region),
                'host_type_floor_area_m2': region_area,
                'ancillary_cluster_spaces': cluster,
                'ancillary_cluster_floor_area_m2': cluster_area,
                'vicinity': vicinity,
            }
    return designations, moot, problems


def _ancillary_space_index(zone_space_types, selection):
    """Index floor-area spaces and the exact Note (1) vicinity evidence."""
    index = {}
    zone_members = {}
    for zone, records in zone_space_types.items():
        for record in records:
            name = record.get('space')
            if not name:
                continue
            index[name] = (zone, record, _record_category(record, selection))
            zone_members.setdefault(zone, set()).add(name)

    links = {name: {} for name in index}
    for name, (zone, record, _) in index.items():
        for other in zone_members[zone] - {name}:
            links[name][other] = 'thermal zone'
        for other in record.get('adjacent_spaces') or ():
            if other in index and other != name:
                links[name].setdefault(other, 'interior surface')
                links[other].setdefault(name, 'interior surface')
    return index, links


def _ancillary_host_region(host, index, links, *, excluded):
    """Host plus linked, same-category, non-ancillary floor-area spaces."""
    category = index[host][2]['category']
    region, frontier = {host}, [host]
    while frontier:
        current = frontier.pop()
        for other in sorted(links[current]):
            if (other not in region and other not in excluded
                    and index[other][2]['category'] == category):
                region.add(other)
                frontier.append(other)
    return region


def _connected_components(names, links):
    """Connected components of a named-space subset, in stable order."""
    remaining = set(names)
    components = []
    while remaining:
        root = min(remaining)
        remaining.remove(root)
        component, pending = {root}, [root]
        while pending:
            current = pending.pop()
            for other in sorted(links[current]):
                if other in remaining:
                    remaining.remove(other)
                    component.add(other)
                    pending.append(other)
        components.append(sorted(component))
    return components


def _path_to_region(space, cluster, region, links):
    """Shortest stable vicinity path from a cluster member to its host region."""
    allowed = set(cluster) | region
    parent = {space: None}
    frontier = deque([space])
    target = None
    while frontier:
        current = frontier.popleft()
        if current in region:
            target = current
            break
        for other in sorted(links[current]):
            if other in allowed and other not in parent:
                parent[other] = current
                frontier.append(other)
    if target is None:
        return []

    path_nodes = [target]
    while path_nodes[-1] != space:
        path_nodes.append(parent[path_nodes[-1]])
    path_nodes.reverse()
    return [{'space': other, 'via': links[current][other]}
            for current, other in zip(path_nodes, path_nodes[1:])]


def _ancillary_selections(building, facts, ruleset, proposed_annual):
    """Compare block selections including build configuration, not just system number."""
    by_zone = {}
    for assignment in _select_reference_systems(
            facts=facts, building=building, ruleset=ruleset, audit=NullAudit(),
            proposed_annual=proposed_annual):
        conflict = assignment.target_selection_conflict
        detail = {
            'category': assignment.category,
            'reference_system': assignment.reference_system,
            'action': assignment.action,
            'catalog_name': assignment.catalog_name,
            'config': assignment.config,
            'energy_type': assignment.energy_type,
            'equipment_class_inferred': assignment.equipment_class_inferred,
            'presence_not_expressible': assignment.presence_not_expressible,
            'presence_not_established': assignment.presence_not_established,
            'selection_conflict': bool(conflict),
            'selection_assumption': assignment.target_selection_assumption,
        }
        if conflict:
            detail['conflicting_categories'] = sorted({
                entry['category'] for entry in conflict['candidate_systems']})
            detail['conflicting_systems'] = conflict['candidate_systems']
        for zone in assignment.zones:
            by_zone[zone] = detail
    return by_zone


_ANCILLARY_HVAC_LIMIT = (
    'Proposed HVAC connections are supporting evidence only. Shared equipment '
    'does not establish functional service; absent or simplified HVAC does not '
    'rule it out. HVAC evidence does not establish vicinity or break ties.')


def _ancillary_hvac_evidence(model, facts, zones):
    from btap.modeling.hvac import control_zones

    evidence = {zone: {'air_loops': [], 'zone_equipment': [],
                       'observed_heating': None, 'observed_cooling': None}
                for zone in sorted(zones)}
    for group in facts.get('zone_groups', ()):
        for zone in zones.intersection(group['zones']):
            presence = group.get('zone_presence', {}).get(zone, {})
            for role, flag in (('heating', 'heated'), ('cooling', 'cooled')):
                if flag in presence:
                    key = f'observed_{role}'
                    evidence[zone][key] = bool(evidence[zone][key] or presence[flag])
    if model is not None:
        controls = {}
        for zone in sorted_by_name(model.getThermalZones()):
            name = zone.nameString()
            if name not in evidence:
                continue
            for loop in sorted_by_name(zone.airLoopHVACs()):
                key = str(loop.handle())
                if key not in controls:
                    controls[key] = sorted({
                        control_zone.nameString()
                        for control in control_zones.controls(loop)
                        if (control_zone := control_zones._control_zone(control)) is not None})
                evidence[name]['air_loops'].append({
                    'name': loop.nameString(), 'control_zones': controls[key]})
            evidence[name]['zone_equipment'] = [
                {'name': unit.nameString(), 'type': unit.iddObjectType().valueName()}
                for unit in sorted_by_name(zone.equipment())]
    return {'limitation': _ANCILLARY_HVAC_LIMIT, 'thermal_blocks': evidence}


def ancillary_space_suggestions(model, ruleset, *, building=None, facts=None,
                                proposed_annual=None):
    """Return deterministic, unconfirmed Table -A Note (2) candidates.

    Geometry is used only for the same vicinity and relative-area checks as
    declarations. Neither those checks nor this report establish that a space
    is functionally ancillary or serves its proposed host. A multi-space path
    may pass only through confirmed declarations or spaces that are themselves
    smaller, resolved candidate members for the same host region.
    """
    from btap.modeling.geometry.helpers import UndeterminedStoreys

    selection = ruleset.rules('hvac')['selection']
    supplied = dict(building or {})
    declared = supplied.get('ancillary_spaces') or {}
    supplied['zone_space_types'] = _zone_space_types(
        model, ruleset, adjacency=True)
    supplied['ancillary_spaces'] = declared
    designations, moot, problems = _ancillary_designations(supplied, selection)
    if problems:
        raise ValueError(
            f'{len(problems)} existing ancillary-space declaration(s) '
            'contradict the model:\n  ' + '\n  '.join(problems))

    index, links = _ancillary_space_index(
        supplied['zone_space_types'], selection)
    active_declarations = set(designations)
    storeys_problem = None
    if supplied.get('storeys') is None:
        try:
            supplied['storeys'] = _costing_geometry.above_ground_storeys(model)
        except UndeterminedStoreys as error:
            storeys_problem = str(error)

    if facts is None:
        from btap.modeling import characterize

        facts = characterize(model)

    def selections_for(current_building):
        return _ancillary_selections(current_building, facts, ruleset, proposed_annual)

    baseline = (selections_for(supplied) if storeys_problem is None else {})
    serving_zones = {}
    for group in facts.get('zone_groups', ()):
        zones = sorted(group.get('zones') or ())
        for zone in zones:
            serving_zones.setdefault(zone, set()).update(zones)

    def selection_effect(zone, after_by_zone):
        if storeys_problem is not None:
            return {'available': False, 'reason': storeys_problem}
        after = after_by_zone.get(zone)
        before = baseline.get(zone)
        effect = {
            'available': True,
            'thermal_block': zone,
            'before': before,
            'after': after,
            'changed': before != after,
        }
        if before is None and after is None:
            effect['reason'] = (
                'no reference system is selected for this thermal block')
        return effect

    mixed_category_blocks = []
    for zone, records in sorted(supplied['zone_space_types'].items()):
        by_category = {}
        for record in records:
            category = _record_category(record, selection)
            by_category.setdefault(category['category'], []).append(
                record.get('space'))
        if len(by_category) > 1:
            mixed_category_blocks.append({
                'thermal_block': zone,
                'categories': [
                    {'category': category, 'spaces': sorted(
                        name for name in names if name)}
                    for category, names in sorted(by_category.items())],
                'selection_conflict': bool(
                    baseline.get(zone, {}).get('selection_conflict')),
            })

    unresolved_blocks = [
        {'thermal_block': zone,
         'categories': value.get('conflicting_categories', [])}
        for zone, value in sorted(baseline.items())
        if value.get('selection_conflict')
    ]

    existing = []
    for space, host in sorted(declared.items()):
        designation = designations.get(space)
        if designation:
            evidence = designation
        else:
            evidence = next(
                (entry for entry in moot if entry['space'] == space), {})
        existing.append({
            'space': space,
            'host_space': host,
            'verified_model_evidence': bool(evidence),
            'evidence': evidence,
        })

    report_spaces = []
    unresolved_zones = {entry['thermal_block']
                        for entry in unresolved_blocks}
    regions = {}
    for host, (_, _, category) in sorted(index.items()):
        if host not in regions and host not in declared and not category['unresolved']:
            region = _ancillary_host_region(
                host, index, links, excluded=active_declarations)
            regions.update((member, region) for member in region if member not in declared)
    for space, (zone, record, own) in sorted(index.items()):
        if space in declared:
            continue
        related_zones = serving_zones.get(zone, {zone}) | {zone}
        possible_hosts = set(links.get(space, {}))
        for related_zone in related_zones:
            possible_hosts.update(
                row.get('space') for row in
                supplied['zone_space_types'].get(related_zone, ())
                if row.get('space'))
        different_category_hosts = [
            host for host in sorted(possible_hosts)
            if host in index
            and index[host][2]['category'] != own['category']]
        host_paths = []
        if not own['unresolved']:
            paths_by_region = {}
            for host, (_, _, host_category) in sorted(index.items()):
                if (host in declared or host_category['unresolved']
                        or host_category['category'] == own['category']):
                    continue
                region = regions[host]
                key = tuple(sorted(region))
                if key in paths_by_region:
                    if paths_by_region[key]:
                        host_paths.append((host, region, paths_by_region[key]))
                    continue
                region_area = sum(
                    float(index[name][1].get('floor_area_m2') or 0.0)
                    for name in region)
                candidate_members = {
                    name for name, (_, member_record, member_category)
                    in index.items()
                    if (name not in region and name not in declared
                        and not member_category['unresolved']
                        and member_category['category']
                        != host_category['category']
                        and float(member_record.get('floor_area_m2') or 0.0)
                        < region_area)
                }
                for member in active_declarations:
                    member_host = declared[member]
                    if member_host not in index:
                        continue
                    member_region = regions.get(member_host)
                    if member_region == region:
                        candidate_members.add(member)
                path = _path_to_region(
                    space, candidate_members | {space}, region, links)
                paths_by_region[key] = path
                if path:
                    host_paths.append((host, region, path))
        relevant = bool(
            host_paths or different_category_hosts or own['unresolved']
            or zone in unresolved_zones)
        if not relevant:
            continue

        candidates, rejected = [], []
        if own['unresolved']:
            rejected.append({
                'reason': 'the space catalog category is unresolved, so no '
                          'host category can be compared reliably'})
        else:
            for host, region, path in host_paths:
                host_zone, host_record, host_category = index[host]
                path_spaces = [space, *(entry['space'] for entry in path)]
                proposed_cluster = sorted(
                    {member for member in path_spaces
                     if member not in region and member not in declared})

                candidate_building = dict(supplied)
                candidate_building['ancillary_spaces'] = {
                    **declared,
                    **{member: host for member in proposed_cluster}}
                candidate_designations, _, candidate_problems = (
                    _ancillary_designations(candidate_building, selection))
                if candidate_problems:
                    rejected.append({
                        'host_space': host,
                        'reason': candidate_problems[0].split(': ', 1)[-1]})
                    continue

                designation = candidate_designations[space]
                after = (selections_for(candidate_building)
                         if storeys_problem is None else {})
                candidates.append({
                    'host_space': host,
                    'host_zone': host_zone,
                    'suggested_cluster': sorted(
                        set(path_spaces) - region),
                    'host_space_type': host_record.get('space_type'),
                    'host_catalog_category': host_record.get(
                        'catalog_category'),
                    'host_category': designation['host_category'],
                    'host_category_basis': designation['host_basis'],
                    'host_floor_area_m2': float(
                        host_record.get('floor_area_m2') or 0.0),
                    'host_type_spaces': designation['host_type_spaces'],
                    'host_type_floor_area_m2':
                        designation['host_type_floor_area_m2'],
                    'cluster_floor_area_m2':
                        designation['ancillary_cluster_floor_area_m2'],
                    'vicinity': designation['vicinity'],
                    'selection_effect': selection_effect(zone, after),
                    'cluster_selection_effects': [
                        selection_effect(block, after) for block in sorted({
                            index[member][0] for member in set(path_spaces) - region})],
                    'confirmation_required': True,
                })

            reachable_hosts = {host for host, _, _ in host_paths}
            for host in different_category_hosts:
                if host not in reachable_hosts:
                    rejected.append({
                        'host_space': host,
                        'reason': 'no same-zone or matched-interior-surface '
                                  'path connects the proposed cluster to the '
                                  'host region'})

        if len(candidates) > 1:
            status = 'ambiguous'
        elif candidates:
            status = 'unconfirmed_candidate'
        elif rejected:
            status = 'rejected'
        else:
            status = 'no_candidate'
            rejected.append({
                'reason': 'no different-category host region is reachable '
                          'through model-evidenced vicinity links'})

        report_spaces.append({
            'space': space,
            'thermal_block': zone,
            'space_type': record.get('space_type'),
            'building_type': record.get('building_type'),
            'catalog_category': record.get('catalog_category'),
            'category': own['category'],
            'category_basis': own['basis'],
            'category_unresolved': own['unresolved'],
            'floor_area_m2': float(record.get('floor_area_m2') or 0.0),
            'status': status,
            'candidates': candidates,
            'rejected': rejected,
        })

    evidence_zones = {
        index[name][0]
        for row in report_spaces
        for name in (row['space'], *(item['host_space']
                                     for item in row['candidates'] + row['rejected']
                                     if 'host_space' in item))}
    return {
        'schema': 1,
        'code': ruleset.id,
        'article': (
            f"{_selection_table_citation(selection)} Notes (1) and (2)"),
        'ruling': 'D-121',
        'notice': (
            'Suggestions are unconfirmed and are not compliance declarations. '
            'Model geometry can show vicinity and relative floor area, but it '
            'cannot establish that a space is functionally ancillary or that '
            'it serves a host. Confirm each relationship before using the '
            'separate declaration template.'),
        'existing_declarations': existing,
        'mixed_category_blocks': mixed_category_blocks,
        'unresolved_blocks': unresolved_blocks,
        'spaces': report_spaces,
        **({'proposed_hvac_evidence': _ancillary_hvac_evidence(
            model, facts, evidence_zones)} if evidence_zones else {}),
    }


def _ancillary_region_candidates(row):
    regions = {}
    for candidate in row['candidates']:
        region = tuple(candidate['host_type_spaces'])
        regions.setdefault(region, []).append(candidate)
    return regions


def _infer_ancillary_regions(suggestions, building, facts, ruleset, proposed_annual):
    rows = {row['space']: row for row in suggestions['spaces']}
    explicit = building['ancillary_spaces']
    zone_types = building['zone_space_types']
    selection = ruleset.rules('hvac')['selection']
    index, links = _ancillary_space_index(zone_types, selection)

    def select(declarations):
        return _ancillary_selections(
            {**building, 'ancillary_spaces': declarations}, facts, ruleset, proposed_annual)

    def validate(declarations, regions):
        designations, _, problems = _ancillary_designations(
            {**building, 'ancillary_spaces': declarations}, selection)
        if not problems and any(designations[member]['host_type_spaces'] != region
                                for member, region in regions.items()):
            return ['the declaration set changes a validated host-type region']
        return problems

    eligible, rejected = [], []
    regions_by_space = {space: _ancillary_region_candidates(row)
                        for space, row in rows.items()}
    members_by_region = {}
    for regions in regions_by_space.values():
        for region, candidates in regions.items():
            members = members_by_region.setdefault(region, set())
            for candidate in candidates:
                members.update(candidate['suggested_cluster'])
    before = select(explicit)
    for region, members in sorted(members_by_region.items()):
        for cluster in _connected_components(members, links):
            pending = [member for member in cluster if member not in explicit]
            member_regions = {member: regions_by_space.get(member, {}) for member in pending}
            candidates = [candidate for regions in member_regions.values()
                          for candidate in regions.get(region, ())]
            hosts = sorted({candidate['host_space'] for candidate in candidates})
            candidate_regions = [
                {'spaces': list(key), 'candidate_hosts': sorted({
                    candidate['host_space'] for regions in member_regions.values()
                    for candidate in regions.get(key, ())})}
                for key in sorted({key for regions in member_regions.values() for key in regions})]
            group = {'cluster': cluster, 'host_region': list(region),
                     'candidate_hosts': hosts, 'candidate_regions': candidate_regions}
            if any(set(regions) != {region} for regions in member_regions.values()):
                rejected.append({**group, 'reason':
                                 'cluster members do not share one eligible host-type region'})
                continue
            if len(hosts) > 1 and any(index[name][2]['unresolved'] for name in region):
                rejected.append({**group, 'reason':
                                 'the host-type region includes unresolved catalog categories'})
                continue
            outcomes = {}
            for host in hosts:
                trial = {**explicit, **dict.fromkeys(pending, host)}
                problems = validate(trial, dict.fromkeys(pending, list(region)))
                if problems:
                    rejected.append({
                        **group, 'host_space': host,
                        'reason': 'the complete accepted set fails Note (2) validation',
                        'problems': problems})
                    break
                outcomes[host] = select(trial)
            else:
                if not outcomes:
                    continue
                host = hosts[0]
                after = outcomes[host]
                cluster_zones = {index[member][0] for member in cluster}
                blocks = sorted(set(before) | {
                    block for outcome in outcomes.values() for block in outcome})
                comparisons = [
                    {'thermal_block': block, 'before': before.get(block),
                     'by_host': {name: outcome.get(block)
                                 for name, outcome in outcomes.items()}}
                    for block in blocks if (
                        any(outcome.get(block) != before.get(block)
                            for outcome in outcomes.values())
                        or block in cluster_zones)
                ]
                if any(outcome != after for outcome in outcomes.values()):
                    rejected.append({**group, 'reason':
                                     'host representatives select different reference targets',
                                     'selection_comparisons': comparisons})
                    continue
                if any(value['selection_conflict']
                       and not before.get(block, {}).get('selection_conflict')
                       for block, value in after.items()):
                    rejected.append({**group, 'reason':
                                     'the complete cluster introduces a selection conflict',
                                     'selection_comparisons': comparisons})
                    continue
                if after == before:
                    continue
                decision = {**group, 'host_space': host, 'selection_comparisons': comparisons}
                eligible.append((set(pending), decision))

    # Do not let iteration order decide which of two individually valid
    # proposals gets to use the other as part of its host region.
    accepted, evidence = [], {}
    for members, decision in eligible:
        region = set(decision['host_region'])
        neighbors = {other for name in decision['cluster'] for other in links[name]}
        if any(other is not decision and (
                other_members & (members | region | neighbors)
                or members.intersection(other['host_region']))
               for other_members, other in eligible):
            rejected.append({**decision, 'reason':
                             'interacting clusters cannot be inferred independently'})
            continue
        accepted.append(decision)
        evidence.update(dict.fromkeys(members, decision))
    effective = {**explicit, **{member: item['host_space'] for member, item in evidence.items()}}
    if not evidence:
        return effective, accepted, rejected, evidence, before, before
    regions = {member: item['host_region'] for member, item in evidence.items()}
    problems = validate(effective, regions)
    if not problems:
        after = select(effective)
        if any(value['selection_conflict'] and not before.get(block, {}).get('selection_conflict')
               for block, value in after.items()):
            problems = ['the complete accepted set introduces a selection conflict']
        elif len(accepted) > 1:
            for decision in accepted:
                members = [member for member in decision['cluster'] if member in evidence]
                for host in decision['candidate_hosts'][1:]:
                    trial = {**effective, **dict.fromkeys(members, host)}
                    problems = validate(trial, regions)
                    if not problems and select(trial) != after:
                        problems = ['host representatives differ with the complete accepted set']
                    if problems:
                        break
                if problems:
                    break
    if problems:
        rejected.extend({**decision, 'reason': 'the complete accepted set failed validation',
                         'problems': problems} for decision in accepted)
        return dict(explicit), [], rejected, {}, before, before
    return effective, accepted, rejected, evidence, before, after


def resolve_ancillary_policy(model, ruleset, *, building=None, policy="auto",
                             facts=None, proposed_annual=None):
    """Resolve the effective Note (2) map using the existing suggestion rules.

    Explicit relationships are validated by the caller before this function.
    Auto requires one connected host-type region for every cluster member and
    equivalent reference selections for every representative of the full cluster.
    """
    if policy not in ("auto", "strict"):
        raise ValueError(
            "ancillary_policy must be 'auto' or 'strict', "
            f"got {policy!r}")

    supplied = dict(building or {})
    explicit = dict(supplied.get("ancillary_spaces") or {})
    if facts is None:
        from btap.modeling import characterize

        facts = characterize(model)

    suggestions = ancillary_space_suggestions(
        model, ruleset, building=supplied, facts=facts, proposed_annual=proposed_annual)
    zone_space_types = _zone_space_types(model, ruleset, adjacency=True)
    selection = ruleset.rules("hvac")["selection"]
    effective = dict(explicit)
    accepted_groups = []
    rejected_groups = []
    group_by_space, before, after = {}, {}, {}
    rows = {row["space"]: row for row in suggestions["spaces"]}
    if policy == "auto" and any(
            candidate["selection_effect"]["available"] for row in rows.values()
            for candidate in row["candidates"]):
        from btap.modeling.geometry.helpers import above_ground_storeys

        selection_building = {**supplied, "zone_space_types": zone_space_types,
                              "ancillary_spaces": explicit}
        if selection_building.get("storeys") is None:
            selection_building["storeys"] = above_ground_storeys(model)
        effective, accepted_groups, rejected_groups, group_by_space, before, after = (
            _infer_ancillary_regions(
                suggestions, selection_building, facts, ruleset, proposed_annual))

    designations, _, problems = _ancillary_designations(
        {"zone_space_types": zone_space_types,
         "ancillary_spaces": effective},
        selection)
    if problems:
        # This should already be caught by explicit preflight and complete-set
        # checks above. Refuse rather than letting a stale candidate report
        # override the submitted declarations.
        raise ValueError(
            "effective ancillary-space relationships failed validation:\n  "
            + "\n  ".join(problems))

    inferred = {}
    for space in sorted(set(effective) - set(explicit)):
        evidence = dict(designations[space])
        group = group_by_space[space]
        cluster_blocks = {rows[member]["thermal_block"]
                          for member in group["cluster"] if member in rows}
        comparisons = group["selection_comparisons"]
        relevant_blocks = cluster_blocks | {item["thermal_block"] for item in comparisons}
        effects = [{
            "available": True, "thermal_block": block,
            "before": before.get(block), "after": after.get(block),
            "changed": before.get(block) != after.get(block),
        } for block in sorted(relevant_blocks)]
        record = {
            **evidence,
            "space": space,
            "host_space": effective[space],
            "origin": "auto_inferred",
            "code": ruleset.id,
            "edition": ruleset.edition,
            "rule": suggestions["article"],
            "inference_rationale": (
                "One eligible host-type region passed the edition's vicinity "
                "and aggregate-area checks. All eligible representatives select "
                "the same reference targets for the complete cluster; the first "
                "by name is recorded. Functional service remains an assumption."),
            "candidate_hosts": group["candidate_hosts"],
            "candidate_regions": group["candidate_regions"],
            "selection_effect": next(effect for effect in effects
                                     if effect["thermal_block"] == rows[space]["thermal_block"]),
            "cluster_selection_effects": effects,
            "proposed_hvac_evidence": {
                "limitation": _ANCILLARY_HVAC_LIMIT,
                "thermal_blocks": {
                    block: item for block, item in suggestions.get(
                        "proposed_hvac_evidence", {}).get("thermal_blocks", {}).items()
                    if block in relevant_blocks or any(
                        candidate["host_zone"] == block
                        for candidate in rows[space]["candidates"])},
            },
        }
        inferred[space] = record

    if inferred:
        effective_suggestions = ancillary_space_suggestions(
            model, ruleset,
            building={**supplied, "ancillary_spaces": effective},
            facts=facts, proposed_annual=proposed_annual)
    else:
        effective_suggestions = suggestions

    provenance_inputs = {
        "policy": policy,
        "code": ruleset.id,
        "explicit_declarations": dict(sorted(explicit.items())),
        "inferred_declarations": {
            space: record["host_space"]
            for space, record in sorted(inferred.items())},
        "effective_declarations": dict(sorted(effective.items())),
    }
    fingerprint = hashlib.sha256(json.dumps(
        provenance_inputs, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    provenance = {
        "schema": 1,
        **provenance_inputs,
        "sha256": fingerprint,
        "declaration_origins": {
            **{space: "explicit" for space in sorted(explicit)},
            **{space: "auto_inferred" for space in sorted(inferred)},
        },
    }
    unresolved = effective_suggestions.get("unresolved_blocks", [])
    policy_report = {
        "schema": 1,
        "policy": policy,
        "code": ruleset.id,
        "edition": ruleset.edition,
        "rule": suggestions["article"],
        "explicit_declarations": dict(sorted(explicit.items())),
        "inferred_relationships": list(inferred.values()),
        "effective_declarations": dict(sorted(effective.items())),
        "declaration_template": dict(sorted(explicit.items())),
        "declaration_origins": provenance["declaration_origins"],
        "accepted_clusters": accepted_groups,
        "rejected_clusters": rejected_groups,
        "ambiguous_candidates": [
            row for row in suggestions["spaces"]
            if row.get("status") == "ambiguous" and row["space"] not in inferred],
        "rejected_candidates": [
            row for row in suggestions["spaces"]
            if row.get("status") in ("rejected", "no_candidate")],
        "unresolved_blocks": unresolved,
        "candidate_report": suggestions,
        "provenance": provenance,
        "exports": {
            "effective_declarations": "effective_ancillary_spaces.json",
            "provenance": "ancillary_provenance.json",
            "suggestions": "ancillary_suggestions.json",
            "declaration_template": "ancillary_spaces.template.json",
        },
    }
    effective_building = dict(supplied)
    if effective or "ancillary_spaces" in effective_building:
        effective_building["ancillary_spaces"] = dict(sorted(effective.items()))
    effective_building["_inferred_ancillary_spaces"] = inferred
    return {
        "building": effective_building,
        "report": policy_report,
        "stop_before_simulation": policy == "strict" and bool(unresolved),
    }


def ancillary_policy_has_disclosure(report):
    """Keep empty default-policy diagnostics out of ordinary run outputs."""
    candidate_rows = (report.get("candidate_report") or {}).get("spaces") or []
    return bool(
        report.get("policy") == "strict"
        or report.get("explicit_declarations")
        or report.get("inferred_relationships")
        or report.get("unresolved_blocks")
        or report.get("ambiguous_candidates")
        or report.get("rejected_clusters")
        or any(row.get("status") in {"unconfirmed_candidate", "rejected"}
               for row in candidate_rows)
    )


def record_ancillary_policy(ancillary, audit):
    """Record the effective declarations and any geometry-based assumption."""
    policy_report = ancillary["report"]
    explicit = policy_report["explicit_declarations"]
    inferred = policy_report["inferred_relationships"]
    if explicit or inferred or policy_report["policy"] == "strict":
        provenance = policy_report["provenance"]
        audit.info(
            "compliance", "effective ancillary policy recorded",
            inputs={
                "policy": policy_report["policy"],
                "explicit_declarations": provenance[
                    "explicit_declarations"],
                "inferred_declarations": provenance[
                    "inferred_declarations"],
                "provenance_sha256": provenance["sha256"],
            })
    if inferred:
        provenance = policy_report["provenance"]
        audit.warn(
            "compliance",
            "AUTO ANCILLARY POLICY ACCEPTED INFERRED FUNCTIONAL "
            "RELATIONSHIPS — geometry verifies vicinity and aggregate "
            "area only; it does not verify that a space serves its host. "
            "Review the assumptions and provenance in the run report.",
            inputs={
                "relationships": [
                    {"space": item["space"],
                     "host_space": item["host_space"]}
                    for item in inferred],
                "provenance_sha256": provenance["sha256"],
            },
            article=policy_report["rule"],
            ruling="D-121 D-124")
    ambiguous = policy_report.get("ambiguous_candidates") or []
    rejected = policy_report.get("rejected_clusters") or []
    if ambiguous or rejected:
        candidate_report = policy_report["candidate_report"]
        audit.info(
            "compliance", "ancillary candidates left inactive; review the "
            "host regions and declare functional use where known",
            inputs={
                "ambiguous_candidates": ambiguous,
                "rejected_clusters": rejected,
                "proposed_hvac_evidence": candidate_report.get("proposed_hvac_evidence"),
            })


def ancillary_designation_problems(model, ruleset, declared):
    """Pre-flight form of :func:`_ancillary_designations` on a model.

    :return: list[str] — every refused declaration, empty when all pass
    """
    selection = ruleset.rules('hvac')['selection']
    building = {
        'zone_space_types': _zone_space_types(model, ruleset, adjacency=True),
        'ancillary_spaces': declared,
    }
    return _ancillary_designations(building, selection)[2]


def _apply_ancillary_designations(building, selection, audit):
    """Accept the declared Note (2) relations, or raise with every refusal."""
    if not (building or {}).get('ancillary_spaces'):
        return building
    designations, moot, problems = _ancillary_designations(building, selection)
    if problems:
        raise ValueError(
            f'{len(problems)} ancillary-space declaration(s) refused under '
            f"{_selection_table_citation(selection)} Note (2):\n  "
            + '\n  '.join(problems))
    note = f"{_selection_table_citation(selection)} Note (2)"
    inferred = (building or {}).get('_inferred_ancillary_spaces') or {}
    for space, provenance in inferred.items():
        if space in designations:
            designations[space].update(provenance)
    for entry in moot:
        audit.info(
            'selection',
            'declared ancillary space already has its host space\'s category '
            '— the declaration does not change the reference HVAC system',
            target=entry['space'], inputs=entry, value=entry['category'],
            article=note, ruling='D-121')
    for space, entry in sorted(designations.items()):
        if entry.get('origin') == 'auto_inferred':
            audit.decision(
                'selection',
                f"space is ASSUMED functionally ancillary to "
                f"'{entry['host_space']}' under auto policy — reference HVAC "
                "selection uses the host region's category; vicinity and "
                "aggregate area were checked, but geometry cannot establish "
                "that this space serves its host",
                target=space,
                inputs={key: value for key, value in entry.items()
                        if key not in ('host_basis', 'host_ruling')},
                value=entry['host_category'], article=note,
                ruling='D-121 D-124',
                ahj='AHJ-32')
            continue
        audit.decision(
            'selection',
            f"space is ancillary to '{entry['host_space']}' — its reference "
            f"HVAC system is selected from {entry['host_category']}, the "
            'larger space type its declared cluster is located among; the '
            'tool verified the cluster path and aggregate relative floor '
            'area, and "small" and "serving" '
            'rest on the submitter\'s declaration',
            target=space,
            inputs={key: value for key, value in entry.items()
                    if key not in ('host_basis', 'host_ruling')},
            value=entry['host_category'], article=note, ruling='D-121')
    return dict(building, _ancillary=designations)


def _category_for(group, building, selection, audit):
    """Resolve all catalogued spaces in one thermal block to one table category.

    Catalog identities, not fragments of display names, drive the ordinary
    path. A space accepted as ancillary under Table -A Note (2) takes its
    host's category. When categories select the same reference system, their
    difference does not affect the target. Incompatible selections are
    disclosed and withheld as a determination rather than resolved by area or
    ordering.
    """
    records = []
    zone_space_types = building.get('zone_space_types') or {}
    for zone_name in sorted(group['zones']):
        records.extend(zone_space_types.get(zone_name, ()))

    ancillary = building.get('_ancillary') or {}
    details = []
    area_by_category = {}
    invalid_area_categories = set()
    unresolved = []

    for record in sorted(records, key=lambda row: (
            row.get('building_type') or '', row.get('space_type') or '',
            row.get('space') or '', float(row.get('floor_area_m2') or 0.0))):
        designation = ancillary.get(record.get('space'))
        if designation:
            category = designation['host_category']
            basis = (f"{_selection_table_citation(selection)} Note (2): "
                     f"ancillary to '{designation['host_space']}'")
            ruling = 'D-121'
            is_unresolved = designation['host_unresolved']
        else:
            resolved = _record_category(record, selection)
            category = resolved['category']
            basis = resolved['basis']
            ruling = resolved['ruling']
            is_unresolved = resolved['unresolved']
        if is_unresolved:
            unresolved.append(record)

        try:
            area = (float(record['floor_area_m2'])
                    if record.get('floor_area_m2') is not None else math.nan)
        except (TypeError, ValueError):
            area = math.nan
        area_valid = math.isfinite(area) and area >= 0
        if not area_valid:
            invalid_area_categories.add(category)
        area_by_category[category] = (
            area_by_category.get(category, 0.0) + (area if area_valid else 0.0))
        detail = {
            'space': record.get('space'),
            'building_type': record.get('building_type'),
            'space_type': record.get('space_type'),
            'catalog_alias': record.get('catalog_alias'),
            'catalog_category': record.get('catalog_category'),
            'effective_category': category,
            'floor_area_m2': area if area_valid else None,
            'basis': basis,
            'ruling': ruling,
            'unresolved_override': record.get('unresolved_override'),
        }
        if designation:
            detail['ancillary_to'] = designation['host_space']
            detail['own_category'] = designation['own_category']
        details.append(detail)

    if not area_by_category:
        category = selection['default_category']
        unresolved.append({'space_type': None, 'catalog_category': None})
    else:
        candidate_categories = sorted(area_by_category)
        category = candidate_categories[0]

    target = ','.join(sorted(group['zones']))
    article = f"{_selection_article_base(selection)}.(3)"
    if len(area_by_category) > 1:
        candidate_assignments = [
            _assign(group, candidate, building, selection, NullAudit(),
                    unsized=[])
            for candidate in candidate_categories
        ]
        signatures = [
            (candidate.reference_system, candidate.action)
            for candidate in candidate_assignments
        ]
        candidate_specs = [
            {'category': candidate, 'reference_system': spec[0],
             'action': spec[1],
             'floor_area_m2': (
                 None if candidate in invalid_area_categories
                 else area_by_category[candidate])}
            for candidate, spec in zip(candidate_categories, signatures)
        ]
        total_area = sum(area_by_category.values())
        valid_areas = (
            not unresolved
            and not invalid_area_categories
            and total_area > 0
            and math.isfinite(total_area)
            and all(math.isfinite(area) and area >= 0
                    for area in area_by_category.values()))
        for item in candidate_specs:
            item['area_fraction'] = (
                item['floor_area_m2'] / total_area if valid_areas else None)
        if len(set(signatures)) == 1:
            audit.info(
                'selection',
                'thermal block contains multiple Table -A categories, but '
                'they select the same reference HVAC system',
                target=target,
                inputs={'candidate_systems': candidate_specs,
                        'spaces': details},
                value=signatures[0][0],
                article=_selection_table_citation(selection),
                ruling='D-121')
        else:
            majority = next((
                item for item in candidate_specs
                if valid_areas
                and item['floor_area_m2'] > total_area / 2), None)
            if majority:
                category = majority['category']
                assumption = {
                    'blocks': sorted(group['zones']),
                    'basis': 'largest category exceeds half of the total '
                             'floor area in this thermal block',
                    'threshold_fraction': 0.5,
                    'total_floor_area_m2': total_area,
                    'category_floor_area_m2': dict(sorted(
                        area_by_category.items())),
                    'candidate_systems': candidate_specs,
                    'selected_category': category,
                    'selected_reference_system': majority['reference_system'],
                    'selected_action': majority['action'],
                }
                group['_category_selection_assumption'] = assumption
                audit.warn(
                    'selection',
                    'FLOOR-AREA MAJORITY USED AS AN INTERIM REFERENCE HVAC '
                    'CATEGORY RULE — NECB does not specify this tie-break; '
                    f'{category} exceeds half of the thermal block floor area. '
                    'This target is conditional on AHJ-33 approval.',
                    target=target,
                    inputs=assumption,
                    value=category,
                    article=f"{_selection_article_base(selection)}.(1)",
                    ruling='D-121 D-125',
                    ahj='AHJ-33')
            else:
                conflict = {
                    'blocks': sorted(group['zones']),
                    'candidate_systems': candidate_specs,
                    'spaces': details,
                    'basis': 'no Table -A Note (2) ancillary-space declaration '
                             'resolves the competing categories',
                    'remedy': "declare the smaller spaces in "
                              "building['ancillary_spaces'] (CLI: "
                              '--ancillary-spaces FILE) if Note (2) applies',
                    'diagnostic_category': category,
                }
                group['_category_selection_conflict'] = conflict
                audit.warn(
                    'selection',
                    'multiple space-type categories select incompatible reference '
                    'HVAC systems; no Table -A basis establishes one category. '
                    f'{category} is used only to build a diagnostic reference; '
                    'the building energy target is not established',
                    target=target,
                    inputs=conflict,
                    value=category,
                    article=f"{_selection_article_base(selection)}.(1)",
                    ruling='D-121',
                    ahj='AHJ-32')

    if unresolved:
        audit.warn(
            'selection',
            'one or more catalog records or configured overrides do not '
            f'establish a definitive category; {category} is used provisionally '
            'and the result depends on AHJ acceptance',
            target=target,
            inputs={'category_floor_area_m2': area_by_category,
                    'unresolved_space_types': [
                        {'building_type': row.get('building_type'),
                         'space_type': row.get('space_type'),
                         'catalog_category': row.get('catalog_category'),
                         'unresolved_override': row.get('unresolved_override')}
                        for row in unresolved],
                    'selected_category': category},
            value=category,
            article=article,
            ruling='D-121',
            ahj='AHJ-32')

    audit.info('selection', 'space-type categories resolved for thermal block',
               target=target,
               inputs={'spaces': details,
                       'category_floor_area_m2': area_by_category},
               value=category,
               article=_selection_table_citation(selection), ruling='D-121')
    _audit_museum_row(group, details, category, selection, audit)
    return category


def _audit_museum_row(group, details, category, selection, audit):
    """D-45: a museum space can read as two Table 8.4.4.7.-A rows — Assembly Area
    lists "exhibit space", Historical Collections Area lists "archival library,
    museum and gallery archives". The ruling reads the latter as the ARCHIVES of
    museums and galleries (the row is a COLLECTIONS row, and System 2's close
    control suits stored collections), so a museum's public exhibition gallery is
    an exhibit space -> Assembly Area, while its archives and
    restoration/conservation rooms -> Historical Collections. Recorded whenever a
    museum space is elected so the reader sees which row was taken and why, rather
    than having to infer it from the system number."""
    museum_rows = [entry for entry in details if entry['ruling'] == 'D-45']
    if not museum_rows:
        return

    audit.info('selection',
               'museum space classified under D-45',
               target=','.join(sorted(group['zones'])),
               inputs={'space_types': [
                   {'space_type': entry['space_type'],
                    'category': entry['effective_category']}
                   for entry in museum_rows],
                   'block_category': category},
               article=_selection_table_citation(selection), ruling='D-45')


# ---- rule application per category ----

def _assign(group, category, building, selection, audit, unsized=None):
    # Every `Assignment` COPIES `group['zones']`. It used to share the list
    # object, and `_blocks_of` copies the group dict shallowly — so for a
    # single-zone group an assignment's `zones` WAS
    # `facts['zone_groups'][i]['zones']`, and the merge's
    # `existing[1].zones.extend(...)` mutated the characterised facts:
    #
    #   before merge  [['Zone 1'], ['Zone 2'], ...]
    #   after  merge  [['Zone 1','Zone 2','Zone 3','Zone 4','Zone 5'], ['Zone 2'], ...]
    #
    # Nothing visible changed today — the one post-merge reader of group zones
    # is a superset either way — but D-101 made single-zone views the normal
    # shape and added System 1 to the merged set, so this was one reader away
    # from a real defect (Fable, `158` F4).

    cat = next(c for c in selection['categories'] if c['category'] == category)
    articles = [selection['article']]
    storeys = int(building.get('storeys') or 0)

    for rule in cat['rules']:
        if rule.get('special') == 'residential':
            return _residential_assignment(group, category, selection, articles, audit)
        if rule.get('max_storeys') and storeys > rule['max_storeys']:
            continue
        if rule.get('min_storeys') and storeys < rule['min_storeys']:
            continue
        if not _condition_met(rule, group, building, selection, audit):
            continue

        if rule.get('min_cooling_kw_exclusive'):
            kw = group['design_cooling_kw']
            if kw is None:
                # COLLECTED, NOT EMITTED HERE. Keying this on the first block
                # made the disclosure depend on SELECTION ORDER: an office
                # block never visits the data-processing threshold rule, so
                # when it sorted first the data block that did visit was
                # silenced, and when the data block sorted first the warning
                # claimed both blocks were assigned on this basis. Selection
                # order cannot decide whether a material assumption is
                # disclosed (Sol, `145`).
                #
                # The caller aggregates the blocks that ACTUALLY reached the
                # rule and emits once per serving system. A direct call with
                # no accumulator still warns immediately, so unit-testing
                # `_assign` alone keeps working.
                if unsized is None:
                    audit.warn('selection',
                               'cooling-capacity threshold rule needs a sized model — smaller-system branch assumed',
                               target=group['air_loop'] or group['zones'][0],
                               inputs={'blocks_assigned_on_this_basis':
                                       list(group['zones'])},
                               article=rule['article'])
                else:
                    unsized.append((tuple(group['zones']), rule['article']))
                continue
            # THE BASIS IS THE SERVING SYSTEM'S TOTAL, AND SAYING SO IS THE
            # POINT. `design_cooling_kw` is a group-level quantity, and this
            # rule asks whether "the proposed building or space has a cooling
            # capacity exceeding" the threshold — so whether "building or
            # space" means the serving system or the one thermal block being
            # assigned is a Code reading D-101 does not settle. Selection is
            # per block, so the threshold now decides ONE block's system from a
            # total that may include other spaces' capacity; that cannot be
            # resolved by inheritance, and it must not be silent either
            # (Sol, `143`).
            serving = tuple(group.get('_serving_zones') or group['zones'])
            if len(serving) > len(group['zones']):
                audit.warn(
                    'selection',
                    'the cooling-capacity threshold deciding THIS thermal '
                    f"block's system was measured on the whole serving "
                    f'system ({len(serving)} blocks), because '
                    '"the proposed building or space" is not established as '
                    'the block or the serving system. Another space on the '
                    'same system may be contributing the capacity that put '
                    'this block over the threshold',
                    target=','.join(group['zones']),
                    inputs={'threshold_kw': rule['min_cooling_kw_exclusive'],
                            'measured_kw': kw,
                            'measured_over_blocks': sorted(serving),
                            'assigned_block': list(group['zones']),
                            'basis': 'serving system total (unresolved: '
                                     '"building or space")'},
                    article=rule['article'], ruling='D-101')
            if not kw > rule['min_cooling_kw_exclusive']:
                continue

        if rule.get('article'):
            articles.append(rule['article'])
        return Assignment(zones=list(group['zones']), category=category,
                          reference_system=rule['reference_system'],
                          action='build', articles=[a for a in articles if a is not None])

    # no rule matched (e.g. storey band gap) — fall back to the last, most general rule
    fallback = [r for r in cat['rules'] if not r.get('special')][-1]
    return Assignment(zones=list(group['zones']), category=category,
                      reference_system=fallback['reference_system'],
                      action='build', articles=[a for a in articles if a is not None])


def _condition_met(rule, group, building, selection, audit):
    condition = rule.get('condition')
    if condition == 'kitchen_hood':
        # A hood is a condition the MODEL cannot express — only the
        # building['kitchen_hood_zones'] override can assert it. Electing the
        # unhooded row without the override ever being provided is an ASSUMPTION
        # the audit must state, not a silent default: the hooded row selects
        # System 4 instead of 3 (Table -A Supermarket/Food row).
        if 'kitchen_hood_zones' not in building:
            audit.warn('selection',
                       'no kitchen_hood_zones override provided — food-preparation spaces in this '
                       'block are ASSUMED to have no kitchen hood or vented appliance (the hooded '
                       'row would select System 4); pass building: {kitchen_hood_zones: [...]} if '
                       'any space has one',
                       target=','.join(group['zones']),
                       article=_selection_table_citation(selection))
        zones = set(group['zones'])
        return any(z in zones for z in (building.get('kitchen_hood_zones') or []))
    if condition == 'refrigerated':
        if 'refrigerated_zones' not in building:
            audit.warn('selection',
                       'no refrigerated_zones override provided — warehouse spaces in this block '
                       'are ASSUMED non-refrigerated (a refrigerated space would select System 5 '
                       'instead of 4); pass building: {refrigerated_zones: [...]} if any space is',
                       target=','.join(group['zones']),
                       article=_selection_table_citation(selection))
        zones = set(group['zones'])
        return any(z in zones for z in (building.get('refrigerated_zones') or []))
    return True


def _residential_assignment(group, category, selection, articles, audit):
    res = selection['special_rules']['residential']
    articles = articles + [res['article']]
    article = f"{_selection_article_base(selection)}.(4)"
    # D-34 (A1, phylroy 2026-07-27): follow legacy — a residential block whose
    # proposed system includes a heat pump takes the 8.4.4.7.(4) ASHP redirect,
    # NOT the Table -A "(or heat pumps)" identical-to-proposed parenthetical.
    # (Legacy's necb_reference_hp flag builds the reference-hp variant for every
    # family, residential included; it has no copy branch at all — L-11.) The
    # System-1 assignment below is flipped to 'hp' by finalize's override.
    # D-37 narrows this to REDIRECTING heat pumps: a residential water-loop HP
    # stays on the Table -A residential rules (8.4.4.13.(1)) — its 'wshp'
    # family lands in the compatible-cooling copy branch.
    if _heat_pump_redirects(group):
        audit.decision('selection',
                       'residential with heat pump -> ASHP reference redirect (A1/D-34: follow legacy)',
                       target=','.join(group['zones']), article=article, ruling='D-34')
        return Assignment(zones=list(group['zones']), category=category, reference_system=1,
                          action='build', articles=articles + [article])
    if group['heated'] and not group['cooled']:
        audit.decision('selection', 'residential heated-only -> System 1',
                       target=','.join(group['zones']), article=res['article'])
        return Assignment(zones=list(group['zones']), category=category, reference_system=1,
                          action='build', articles=articles)
    # Table -A's identity branch reads "heated AS WELL AS being cooled with
    # [the list]". BOTH conditions, and the heated one was missing: a
    # cooling-only block carrying listed equipment took the copy, where the
    # printed text sends it to `otherwise` (Sol, `331`). The heated-only branch
    # above already handles the other asymmetry, so this is the pair that was
    # never tested together.
    route = (_residential_cooling_route(group)
             if (group['heated'] and group['cooled']) else None)
    if route is not None:
        # WHICH route qualified is the thing an AHJ reader needs, because one of
        # them is an inference. It comes FROM the predicate rather than being
        # recomputed here: the two expressions drifted apart once already, and
        # only one weakly-covered test noticed (Fable, `331`).
        inferred = route == 'inferred'
        audit.decision('selection', 'residential with compatible cooling -> reference identical to proposed',
                       target=','.join(group['zones']),
                       inputs={'zonal_units': group.get('zonal_units'),
                               'loop_dx_cooling': group.get('loop_dx_cooling'),
                               'packaged_unitary': group.get('packaged_unitary'),
                               'equipment_class': ('inferred from bare DX'
                                                   if inferred else 'observed'),
                               'route': route,
                               'family': group.get('family') or group.get('family_guess')},
                       article=res['article'], ruling='D-58 D-108',
                       ahj='AHJ-23' if inferred else None)
        if inferred:
            audit.warn(
                'selection',
                'residential reference IDENTITY rests on an INFERENCE: a bare DX '
                'coil does not establish unitary equipment',
                target=','.join(group['zones']),
                inputs={'loop_dx_cooling': True,
                        'terminal_type': group.get('terminal_type')},
                article=res['article'], ruling='D-108', ahj='AHJ-23')
        return Assignment(zones=list(group['zones']), category=category, reference_system=None,
                          action='copy_proposed', articles=articles,
                          equipment_class_inferred=inferred)
    audit.decision('selection', 'residential otherwise -> through-the-wall systems',
                   target=','.join(group['zones']),
                   inputs={'zonal_units': group.get('zonal_units'),
                           'loop_dx_cooling': group.get('loop_dx_cooling'),
                           'family': group.get('family') or group.get('family_guess')},
                   article=res['article'], ruling='D-58')
    return Assignment(zones=list(group['zones']), category=category, reference_system=1,
                      action='through_the_wall', articles=articles)


def _is_heat_pump(group):
    """Is this group's equipment a heat pump, by EITHER route?

    The characterized boolean comes from detecting heat-pump coils and plant.
    A serialized `heat_pump` declaration says the same thing about equipment
    the topology may not reveal, and it is accepted as positive evidence for
    Table 8.4.4.7.-A's identity branch — so it cannot simultaneously be
    ignored by Article 13.

    Reading only the boolean let a declared-only heat pump SKIP the D-34
    redirect and reach the identity branch, which returned `copy_proposed`
    where D-37 requires the conservative ASHP reference (Sol, `333`, exercised
    at `460faf6a`). One predicate, used everywhere the question is asked.
    """
    return bool(group.get('heat_pump')) or (
        group.get('declared_equipment_class') == 'heat_pump')


def _heat_pump_redirects(group):
    """D-37 (A2 ruled, phylroy 2026-07-28): the printed 8.4.4.13 split, with the
    boundary from Note A-8.4.4.13 — a water-LOOP heat pump (internal loop; aux
    boiler and/or cooling tower explicitly allowed) KEEPS its Table -A selection
    per sentence (1); air-, water- and ground-SOURCE heat pumps redirect to the
    ASHP reference per sentence (2). A detected heat pump with no source evidence
    keeps the redirect (pre-D-37 behavior — the conservative reading when the
    source loop is unclassifiable)."""
    if not _is_heat_pump(group):
        return False

    # A DECLARED-only heat pump has no source evidence, so it takes the same
    # conservative redirect as a detected one whose source is unclassifiable.
    if group.get('heat_pump_source_unclassified'):
        return True

    sources = group.get('heat_pump_sources') or []
    if not sources:
        return True

    return any(s != 'water_loop' for s in sources)


def _cooling_only_plant_heat_pump_identity_is_unresolved(group):
    """Whether unpaired cooling equipment is decisive for the HP redirect."""
    resolved = {
        'heat_pump': group.get('resolved_heat_pump'),
        'heat_pump_sources': group.get('resolved_heat_pump_sources'),
        'heat_pump_source_unclassified':
            group.get('resolved_heat_pump_source_unclassified'),
        'declared_equipment_class': group.get('declared_equipment_class'),
    }
    return (
        bool(group.get('unpaired_cooling_plant_heat_pumps'))
        and not _heat_pump_redirects(resolved)
        and _heat_pump_redirects(group)
    )


# 'air-cooled unitary, packaged terminal or room air conditioner, or fan coils'
# (the "(or heat pumps)" parenthetical is superseded by the 8.4.4.7.(4)
# redirect per D-34 — REDIRECTING heat-pump groups never reach this check;
# water-loop HPs do per D-37 and 'wshp' is in the allowlist).
#
# D-58: the test is FACT-based, not name-based. The 97-system matrix showed
# three ways the old family-string allowlist got Table -A wrong:
#  * legacy pipe names put family STRINGS into 'family_guess', which the old
#    symbol test never matched — the fleet hotels' 53-zone MAU+PTAC guest
#    blocks (zc>ptac, verbatim "packaged terminal air conditioner" in the
#    parenthetical) were getting through-the-wall instead of the copy the
#    printed table requires;
#  * a scrubbed-name (foreign) MAU + fan-coil/PTAC building lost the copy
#    because the structural guess reads the AIR LOOP only;
#  * DOAS + fan-coil composites cool their zones with fan coils but carry a
#    'doas'/'composite' family.
# The facts: zones cooled by packaged-terminal/room units or fan coils
# ('zonal_units'), or by the loop's own DX on a no-reheat constant-volume shape
# ('loop_dx_cooling').
#
# D-108 narrowed this further. A family allow-list — `psz`, `mau_ptac`,
# `zone_terminal`, `fan_coils`, `wshp`, `vrf` — used to be a positive route,
# and it is GONE rather than retained unused: `family` is resolved from an air
# loop's NAME against this repository's catalogue, so reading it as an
# equipment fact made the determination depend on who authored the model
# (Sol, `331`). The Code's own list is recorded in D-108 and in
# `_residential_cooling_route`'s comments, which is where a reader looking for
# it should land; a tuple in the source invites being used as a shortcut again.
COMPATIBLE_ZONAL_UNITS = ('ptac', 'pthp', 'fan_coil', 'vrf_terminal', 'wshp')

#: Declared equipment classes (`btap.modeling.hvac.equipment_class`) that ARE
#: one of Table -A's printed identities. This mapping is the NECB meaning of a
#: generic modelling fact, which is why it lives here and not beside the
#: declaration: another code family reads the same declarations its own way.
#: `built_up` and `evaporative` are deliberately absent — a declaration of
#: either is positive evidence that the branch does NOT apply.
DECLARED_COMPATIBLE_CLASSES = ('air_cooled_unitary', 'packaged_terminal',
                               'room_air_conditioner', 'heat_pump', 'fan_coil')


def _residential_compatible_cooling(group):
    """Does the proposed carry one of Table -A's cooling identities at all?

    A thin wrapper over `_residential_cooling_route` for callers and tests that
    only need the yes/no. The BRANCH also requires the block to be heated, and
    that prerequisite lives at the call site because it is a thermal-mode
    condition rather than an equipment one.
    """
    return _residential_cooling_route(group) is not None


def _residential_cooling_route(group):
    # ORDER IS LOAD-BEARING, and these three comments say why each step sits
    # where it does. Fable found the first version of this function had the
    # ventilation exclusion FOURTH, behind two clauses that return True, so a
    # ONE-ZONE ventilation-only block still qualified: `_structural_family_guess`
    # calls any single-zone no-reheat loop `packaged_single_zone`, and that
    # matched before the exclusion was reached. The matrix fixture has five
    # zones, so nothing in the suite could see it (`PR #153` review).

    # FIRST, the equipment Table -A NAMES. Fan coils, packaged-terminal and room
    # units and heat pumps qualify however the air loop is sized, which is why
    # the DOAS-plus-fan-coil and DOAS-plus-WSHP composites keep the copy.
    if any(u in COMPATIBLE_ZONAL_UNITS for u in (group.get('zonal_units') or [])):
        return 'zonal_units'

    # THEN the exclusion, because Table -A's identity branch asks what the space
    # is COOLED WITH. A loop sized on the ventilation requirement with all its
    # air from outdoors TEMPERS make-up air, so its coil is not the equipment
    # that cools the space and no later clause may read it as such — D-48 draws
    # the same boundary for unitary staging. Nothing below this line can revive
    # a ventilation system, which is the property the one-zone defect broke.
    if group.get('ventilation_sized') is True:
        return None

    # POSITIVE evidence: the loop carries a factory-packaged unitary container, so
    # "air-cooled unitary" is an observed equipment fact rather than an inference.
    # Part 5's Table 5.2.12.1.-A puts split-system AND single-package equipment
    # under that heading, so neither zone count nor package count narrows it.
    if (group.get('packaged_unitary') is True
            and group.get('loop_dx_cooling') is True):
        return 'packaged_unitary'

    # A DECLARED class, which is what the submitted model SAYS its equipment is.
    # Positive in both directions: a declaration of `built_up` or `evaporative`
    # is not on `DECLARED_COMPATIBLE_CLASSES`, so it falls through to
    # `otherwise` rather than reaching the inference — the model answered the
    # question, and the answer was no.
    declared = group.get('declared_equipment_class')
    if declared is not None:
        return ('declared' if declared in DECLARED_COMPATIBLE_CLASSES else None)

    # NEITHER the catalogue-resolved `family` NOR the structural `family_guess`
    # is positive evidence any more, and removing them is the whole point.
    #
    # `classify._recognize_gem_name` resolves an air loop's NAME against this
    # repository's catalogue and writes `family`. Reading that as an equipment
    # fact made the determination depend on WHO AUTHORED THE MODEL: two OSMs
    # with identical bare-DX topology got different answers because one loop
    # kept a BTAP name — a named `psz` was "observed" and got an ordinary
    # verdict, the same loop with its name scrubbed was "inferred" and exited 6
    # (Sol, `331`). A name is not a fact about the building.
    #
    # `family_guess` is structural but still not an equipment identity:
    # `packaged_single_zone` is a zone count, and `zonal_heat_cool` only
    # restates the `zonal_units` test above less precisely — every zonal entry
    # with a cooling role already carries a Code-listed kind, so it qualified
    # nothing on its own (Fable's census: 33 of 33 zonal routes).
    #
    # What remains is what D-108 and AHJ-23 say it is: Code-listed zonal
    # equipment, or a serialized unitary container. Everything else reaches the
    # inference below and is LABELLED as inferred.

    # A BARE DX coil on a no-reheat constant-volume loop. Nothing in the model
    # distinguishes certified unitary equipment from a field-erected built-up DX
    # system here — `coils.supply_components` has already replaced any container
    # with its children — so this is an INFERENCE, not an equipment fact (Sol,
    # `327`). It is retained as the DIAGNOSTIC fallback because direct expansion
    # is overwhelmingly packaged equipment in practice while built-up
    # central-station systems use chilled water, so the inference is sound far
    # more often than not — but it does NOT support a determination. An earlier
    # version of this comment argued that withholding one was worse than
    # inferring; Sol rejected that (`329`) and the rejection is right, because
    # a built-up DX residential system would have its reference copied from
    # ITSELF and receive a full verdict. `path.py` withholds the determination
    # wherever this route selected a residential reference.
    if (group.get('air_loop') is not None and group.get('loop_dx_cooling') is True
            and group.get('terminal_type') in ('none', 'cv')):
        return 'inferred'
    return None


# ---- finalize: heat-pump override, energy type, catalog name ----

def _subsection(ruleset):
    """This edition's reference subsection prefix — `8.4.4` or `8.4.5`.

    Read from the edition's manifest, never written as a literal: the same
    article NUMBER names a different requirement in each edition, so a
    hardcoded citation is wrong for every edition but the one it was written
    against. `None` falls back to 2020's, which is what the hardcoded value
    already was — but the fallback is now visible instead of implicit.
    """
    if ruleset is None:
        return '8.4.4'
    return ruleset.article('reference_subsection')


def _audit_corner_block_grouping(result, assignment, prefix, audit):
    """AHJ-10: which facade a CORNER block was assigned to, and that we chose it.

    The register used to claim this choice was audited. It was not — Sol's `127`
    traced the deciding code to `VAVReheat._dominant_orientation`, which has no
    audit object, and the later `multizone selection groups merged` entry
    records neither the corner block's identity nor the elected facade. So a
    reviewer could not see which facade a corner block was given.

    The fix is the metadata handoff Sol specified, not a second copy of the
    rule: the generic builder records WHAT it measured and elected, and this
    function — in `btap.codes`, where NECB ids belong — decides whether that
    raises a question and writes it down.

    Table -B Note (3) says only that blocks are "grouped together based on
    facade orientation". It supplies neither the metric nor the tie-break, so a
    block with exposure on MORE THAN ONE orientation is assigned by a rule we
    chose. A single-facade block is unambiguous and raises nothing.
    """
    evidence = getattr(result, 'grouping_evidence', None)
    if not evidence or assignment.reference_system != 6:
        return
    corners = [record for record in evidence
               if len(record.get('facade_areas_m2') or {}) > 1]
    if not corners:
        return
    audit.decision(
        'selection',
        'corner thermal blocks assigned to ONE facade group by largest '
        'exterior wall area, with an N/E/S/W tie-break — Note (3) says only '
        'that blocks are grouped by facade orientation and supplies neither '
        'the metric nor the tie-break, so this assignment is ours',
        target=','.join(record['zone'] for record in corners),
        inputs={'corner_blocks': {record['zone']: {
                    'facade_areas_m2': record['facade_areas_m2'],
                    'elected': record['elected']} for record in corners},
                'tie_break': corners[0].get('tie_break')},
        article=f'Table {prefix}.7.-B Note (3)', ruling='D-18',
        ahj='AHJ-10')


#: The reference systems whose cooling is DIRECT EXPANSION in Table
#: 8.4.x.7.-B (Systems 1, 3 and 4) or Table 8.4.x.13 (the packaged rooftop
#: heat pump). None of them has a chilled-water plant, so 8.4.x.6.(2)'s
#: air-cooled chiller has nowhere to sit (D-114).
DX_COOLED_REFERENCE_SYSTEMS = (1, 3, 4, 'hp')


def _copied_purchased_supply(assignment, group, selection, audit, ruleset=None):
    """D-114 (1): a block Table 8.4.x.7.-A copies keeps its copied SYSTEM, but
    the purchased energy that system draws on is still replaced. 8.4.x.9.(1)
    and 10.(1) open "Except as provided in Sentence (2)", and (2) sends a
    proposed building that uses purchased energy to Article 8.4.x.6 with no
    space-type carve-out. The replacement rides the assignment's config, and
    the build swaps the retained plant's district supply for it.

    Keyed on THIS block's own energy types, not the building's: what is
    replaced is the purchased supply of the plant the copied system draws on,
    and a copied block on a boiler has none."""
    prefix = _subsection(ruleset)
    rules = selection['special_rules']
    config = {}
    if 'Purchased' in (group.get('heating_energy_types') or ()):
        ph = rules['purchased_heating']
        config['purchased_heating_plant'] = 'boiler'
        config['boiler_part_load_curve_class'] = ph['part_load_curve_class']
        assignment.articles.append(ph['article'])
        audit.decision(
            'selection',
            'residential block copied, but its PURCHASED heating is replaced: '
            'the copied system draws on a gas-fired modulating boiler',
            target=','.join(group['zones']),
            inputs={'heating_energy_types': group.get('heating_energy_types'),
                    'part_load_curve_class': ph['part_load_curve_class']},
            article=f"{prefix}.9.(2); {ph['article']}; Table {prefix}.7.-A",
            ruling='D-114 D-89')
    if 'Purchased' in (group.get('cooling_energy_types') or ()):
        pc = rules['purchased_cooling']
        config['purchased_cooling_plant'] = 'air_cooled_chiller'
        config['purchased_cooling_reference_cop'] = pc['reference_cop']
        assignment.articles.append(pc['article'])
        audit.decision(
            'selection',
            'residential block copied, but its PURCHASED cooling is replaced: '
            'the copied system draws on one air-cooled electric chiller',
            target=','.join(group['zones']),
            inputs={'cooling_energy_types': group.get('cooling_energy_types'),
                    'reference_cop': pc['reference_cop']},
            article=f"{prefix}.10.(2); {pc['article']}; Table {prefix}.7.-A",
            ruling='D-114')
    if config:
        assignment.config = config
    return assignment


#: Reference systems whose builder cannot omit COOLING: Table 8.4.x.7.-B's
#: Systems 2 and 5 are fan coils on a water-cooled chiller, and a four-pipe or
#: two-pipe fan coil cannot be built without a chilled-water coil on a
#: chilled-water plant. An uncooled block assigned one is a no-determination
#: cause (D-115), never a reference that cools anyway.
COOLING_REQUIRED_SYSTEMS = (2, 5)


def _apply_presence(assignment, group, audit, ruleset=None):
    """D-115: 8.4.x.1.(5), "The presence or absence of heating and/or cooling
    systems in each conditioned thermal block of the reference building shall
    be modeled as being identical to those in the proposed building."

    Applied to EVERY built reference system, through the catalogue options the
    builders accept: `heating: 'none'` (no heating coil, supplemental coil,
    reheat or baseboard, and no boiler) and `cooling: 'none'` (no cooling coil
    and no chiller). System 5's unheated branch keeps its own D-39 record,
    which also honours Table -B's "None"; this generalises the sentence
    beyond it. A copied block copies presence already.
    """
    prefix = _subsection(ruleset)
    # ABSENCE IS A POSITIVE FINDING, or it is not a finding. `heated`/`cooled`
    # False means "no scanner recognised a heating/cooling component"; with a
    # component that can condition but was NOT recognised, it does not mean
    # the block lacks the service, and stripping the reference's would lower
    # the target on a classifier miss (Fable, PR #280). Nothing is stripped,
    # and the run withholds its determination naming the component types.
    unclassified = sorted(group.get('unclassified_conditioning') or ())
    if unclassified and (not group['heated'] or not group['cooled']):
        assignment.presence_not_established = unclassified
        audit.warn(
            'selection',
            'PRESENCE OF HEATING OR COOLING NOT ESTABLISHED: the proposed block '
            'carries conditioning equipment this tool does not recognise, so '
            'its absence of heating or cooling is not a finding and the '
            'reference keeps both',
            target=','.join(group['zones']),
            inputs={'unclassified_conditioning': unclassified,
                    'heated': group['heated'], 'cooled': group['cooled']},
            article=f'{prefix}.1.(5)', ruling='D-115', ahj='AHJ-31')
        return
    merged = dict(assignment.config or {})
    absent = []
    if not group['heated'] and assignment.reference_system != 5:
        merged.update({'heating': 'none', 'needs_boiler': False})
        absent.append('heating')
    if not group['cooled']:
        if assignment.reference_system in COOLING_REQUIRED_SYSTEMS:
            assignment.presence_not_expressible = 'cooling'
            audit.warn(
                'selection',
                f'NO COOLING-FREE SYSTEM {assignment.reference_system}: the proposed '
                'block is not cooled, but this reference system cannot be built '
                'without its chilled-water fan coils, so the building energy target '
                'is not established',
                target=','.join(group['zones']),
                inputs={'reference_system': assignment.reference_system},
                article=f'{prefix}.1.(5)', ruling='D-115', ahj='AHJ-30')
        else:
            merged.update({'cooling': 'none', 'needs_chiller': False})
            absent.append('cooling')
    if not absent:
        return
    assignment.config = merged
    audit.decision(
        'selection',
        f"reference built WITHOUT {' or '.join(absent)}: the proposed block has "
        f"no {' or '.join(absent)}, and its presence must be identical",
        target=','.join(group['zones']),
        inputs={'reference_system': assignment.reference_system,
                'heated': group['heated'], 'cooled': group['cooled'],
                'absent': absent},
        article=f'{prefix}.1.(5)', ruling='D-115')


def _audit_purchased_absorption(assignment, group, facts, audit, ruleset=None):
    """D-119: an absorption chiller whose generator heat is purchased energy
    alone makes the cooling system one that "uses purchased energy", so
    8.4.x.10.(2) sends it to 8.4.x.6.(2) like district chilled water, and no
    absorption reference is built (the AHJ-24 gap is not reached). Records
    that reading for the block's purchased-driven absorption plants, if any."""
    plants = sorted(
        plant['name'] for plant in facts.get('plants', ())
        if plant['name'] in group.get('cooling_plants', ())
        and _absorption_driven_by_purchased_energy(plant))
    if not plants:
        return
    prefix = _subsection(ruleset)
    audit.decision(
        'selection',
        'absorption chiller driven by purchased heat -> the cooling system '
        f'uses purchased energy and is represented under Article {prefix}.6, '
        'not by an absorption reference',
        target=','.join(group['zones']),
        inputs={'plants': plants,
                'reference_system': assignment.reference_system},
        article=f'{prefix}.10.(2); {prefix}.6.(2)', ruling='D-119')


def _disclose_two_pipe_changeover(assignment, group, audit, prefix):
    """D-131: the System 5 two-pipe plant serves one mode at a time and
    changes over on the outdoor temperature, and (D-140) on the zones' calls
    when they call for only the other mode; the values are the ones the
    builder reads from the row's sizing block. The D-39 cooling-only variant
    (heating 'none') has no changeover, so nothing is recorded for it."""
    from btap.modeling.hvac import catalog
    from btap.modeling.hvac.systems import fan_coils

    config = catalog.resolve(assignment.catalog_name)
    config.update(assignment.config or {})
    if not fan_coils.has_changeover(config):
        return
    changeover = fan_coils.changeover_parameters(config.get('sizing'))
    audit.decision('selection',
                   'System 5 two-pipe plant serves one mode at a time, changing over on the '
                   f"outdoor temperature: cooling at or above {changeover['cooling_at_or_above_c']:g} "
                   f"degC, heating at or below {changeover['heating_at_or_below_c']:g} degC, "
                   f"at least {changeover['minimum_mode_hours']:g} h in a mode",
                   target=','.join(group['zones']),
                   inputs=changeover,
                   article=f'Table {prefix}.7.-B',
                   ruling='D-131')
    if changeover[fan_coils.IDLE_OVERRIDE_FIELD]:
        threshold = changeover[fan_coils.IDLE_THRESHOLD_FIELD]
        audit.decision('selection',
                       'System 5 two-pipe plant also changes over when the zones call for '
                       'only the other mode (summed load to setpoint above '
                       f'{threshold:g} W, the current mode\'s below it), whatever the '
                       'outdoor temperature',
                       target=','.join(group['zones']),
                       inputs={field: changeover[field] for field in (
                           fan_coils.IDLE_OVERRIDE_FIELD, fan_coils.IDLE_THRESHOLD_FIELD,
                           'minimum_mode_hours')},
                       article=f'Table {prefix}.7.-B; 8.4.1.2.(3)',
                       ruling='D-140')


def _finalize(assignment, group, definitions, selection, facts, audit,
              hp_rules=None, proposed_annual=None, ruleset=None,
              disclosed=None, elected=None):
    if assignment.action == 'copy_proposed':
        if 'Purchased' in (group.get('cooling_energy_types') or ()):
            _audit_purchased_absorption(assignment, group, facts, audit,
                                        ruleset=ruleset)
        return _copied_purchased_supply(assignment, group, selection, audit,
                                        ruleset=ruleset)

    hp_rule = selection['special_rules']['heat_pump']
    hp_article = heat_pump_article_base(selection)
    if _heat_pump_redirects(group) and assignment.reference_system in hp_rule['applies_to_systems']:
        if _cooling_only_plant_heat_pump_identity_is_unresolved(group):
            inputs = {
                'unpaired_cooling_plant_heat_pumps':
                    group.get('unpaired_cooling_plant_heat_pumps'),
                'interim_reference': 'air-source heat pump',
            }
            text = (
                'UNRESOLVED: cooling-only plant equipment has no heating '
                'companion, so its identity as a heat pump rather than a '
                'packaged water chiller is not established; the conservative '
                'interim choice applies the air-source heat-pump reference')
            if ruleset is not None and ruleset.id == 'necb2025':
                audit.warn('selection', text, target=','.join(group['zones']),
                           inputs=inputs, article='8.4.5.13.(2)(a)',
                           ruling='D-37', ahj='AHJ-25')
            elif ruleset is None or ruleset.id == 'necb2020':
                audit.warn('selection', text, target=','.join(group['zones']),
                           inputs=inputs, article='8.4.4.13.(2)(a)',
                           ruling='D-37', ahj='AHJ-25')
            else:
                raise ValueError(
                    f"AHJ-25 has no literal Article 13 citation for {ruleset.id}")
        audit.decision('selection',
                       'proposed heat pump -> reference is an air-source heat pump '
                       f"({hp_rule['article']})",
                       target=','.join(group['zones']),
                       # The unclassified flag belongs beside the sources:
                       # without it a mixed group audits as
                       # `heat_pump_sources: ['water_loop']` -> `value: 'hp'`,
                       # which reads as a contradiction of D-37's own split
                       # (Fable, re-review of PR #177).
                       inputs={'selected_system': assignment.reference_system,
                               'heat_pump_sources': group.get('heat_pump_sources'),
                               'heat_pump_source_unclassified':
                                   group.get('heat_pump_source_unclassified')},
                       value='hp', article=hp_rule['article'], ruling='D-37')
        if assignment.reference_system == 6:
            # D-127: Table 8.4.x.13 is self-contained (its own notes, one
            # "constant volume" packaged-unitary row for Systems 1 and 3 to 6)
            # and (2)(f) sizes auxiliary heat on "the thermal block"; Table -B
            # Note (3)'s multizone grouping is marked on System 6's Table -B
            # row and does not travel with the redirect.
            audit.decision('selection',
                           'heat-pump redirect of a System 6 block: one packaged heat pump '
                           'serves this thermal block; the Table -B Note (3) multizone '
                           'grouping does not carry into the heat-pump table',
                           target=','.join(group['zones']),
                           inputs={'table_a_system': 6},
                           article=(f"{hp_article}.(2)(a); {hp_article}.(2)(f); "
                                    f"Table {hp_article.rsplit('.', 1)[0]}.7.-B Note (3)"),
                           ruling='D-127')
        assignment.reference_system = 'hp'
        assignment.articles.append(hp_rule['article'])
    elif _is_heat_pump(group) and not _heat_pump_redirects(group):
        audit.decision('selection',
                       f"water-loop heat pump — "
                       f"{_selection_table_citation(selection)} selection retained "
                       "(no ASHP redirect)",
                       target=','.join(group['zones']),
                       # The unclassified flag belongs beside the sources:
                       # without it a mixed group audits as
                       # `heat_pump_sources: ['water_loop']` -> `value: 'hp'`,
                       # which reads as a contradiction of D-37's own split
                       # (Fable, re-review of PR #177).
                       inputs={'selected_system': assignment.reference_system,
                               'heat_pump_sources': group.get('heat_pump_sources'),
                               'heat_pump_source_unclassified':
                                   group.get('heat_pump_source_unclassified')},
                       article=f'{hp_article}.(1)', ruling='D-37')

    assignment.energy_type = None
    boiler_part_load_curve_class = None
    # D-115: an UNHEATED proposed block has no heating energy type to make
    # identical, because its reference carries no heating at all (8.4.x.1.(5),
    # applied below). Neither election runs for it: the Article 13 auxiliary
    # election would elect a fuel for heating that is not built, and
    # `_reference_energy_type` used to warn "electric reference assumed" and
    # pick the electric variant BECAUSE the reference was going to heat.
    heated = bool(group['heated'])
    if assignment.reference_system == 'hp' and heated:
        # ONE ELECTION PER HEAT PUMP OR SOURCE-LOOP SET, reused on every block
        # it serves. (2)(g) states its own comparison scope and it is not the
        # thermal block: see `_election_scope`. Without this, five blocks served
        # by one ASHP ran five identical annual comparisons and audited five
        # times, which is not five questions — it is one question, obscured
        # (Sol, `141`; D-52's existing contract).
        scope = group.get('_election_key')
        if elected is not None and scope is not None and scope in elected:
            assignment.energy_type = elected[scope]
        else:
            # The ORIGINAL proposed group, not this block's view. Keying the
            # cache on the full scope stopped a second call; it did not make
            # the FIRST call full-scope. Measured on one ASHP over two blocks
            # with 10 GJ of auxiliary gas on the first and 100 GJ of
            # auxiliary electricity on the second: the one-block view elects
            # `gas` from `{'NaturalGas': 10.0}` with `scope_zone_count: 1`,
            # where (g)(i)'s proposed-heat-pump scope elects `electric` from
            # `{'NaturalGas': 10.0, 'Electricity': 100.0}` (Sol, `143`).
            assignment.energy_type = heat_pump_aux_energy_type(
                group.get('_origin_group') or group, facts, hp_rules,
                proposed_annual, audit, article_base=hp_article)
            if elected is not None and scope is not None:
                elected[scope] = assignment.energy_type
    if assignment.energy_type is None and heated:
        assignment.energy_type, boiler_part_load_curve_class = \
            _reference_energy_type(group, selection, facts, audit, ruleset=ruleset)
    # The 8.4.x.9.(5) disclosure runs on EVERY election path, not only the
    # structural one. It used to live inside _reference_energy_type, which
    # `_finalize` skips whenever heat_pump_aux_energy_type elects a type —
    # so an ANNUAL run of a mixed ASHP group produced the 8.4.4.13.(2)(g)
    # election and NO multi-energy disclosure at all (Sol, `114`).
    #
    # The scope question is now RULED (`119`, on fetched normative text):
    # 8.4.x.13 does NOT supersede 8.4.x.9.(5). They operate concurrently,
    # with Article 13 controlling heat-pump topology and the terminal or
    # auxiliary energy-type election under its own (2)(g), while (5)'s
    # capacity-allocation and operating-characteristic obligations survive
    # for the serving system. Clause 13.(2)(f) expressly incorporates
    # Subsections 8.4.1, 8.4.2 and 8.4.4/8.4.5. So the disclosure belongs on
    # this path as a matter of ruling, not of caution — and it must not say
    # the auxiliary election eliminates electric reference heating.
    _disclose_multi_energy(group, selection, facts, audit,
                           ruleset=ruleset, disclosed=disclosed)
    definition = definitions[str(assignment.reference_system)]
    # An unheated block builds the variant with no heating plant of its own;
    # its heating is then removed altogether below (D-115).
    variant = definition[assignment.energy_type or 'electric']
    assignment.catalog_name = variant['name']
    assignment.config = variant.get('config')

    # D-89: the ONE part-load curve class the Code itself selects. 8.4.4.6.(1)
    # (2025: 8.4.5.6.(1)) names a "gas-fired MODULATING boiler" for purchased
    # heating, so the class travels with the selection rather than being
    # inferred from the equipment row. It rides the assignment's config exactly
    # as `purchased_cooling_reference_cop` does (below), and the build site
    # stamps it onto the boilers `replace_system` creates. Nothing else
    # propagates a class: a proposed condensing boiler does NOT make the
    # reference condensing (8.4.4.9.(4) transfers the ENERGY TYPE, not the
    # equipment kind).
    if boiler_part_load_curve_class is not None:
        merged = dict(assignment.config or {})
        merged['boiler_part_load_curve_class'] = boiler_part_load_curve_class
        assignment.config = merged

    # D-39 (A4 ruled conditional, phylroy 2026-07-28): Table 8.4.4.7.-B lists
    # System 5's heating as "None", but 8.4.4.1.(5) requires the presence or
    # absence of heating per thermal block to be IDENTICAL to the proposed.
    # Reconciliation: the table's "None" governs the default composition
    # (cooling-only TPFC when the proposed block is unheated); sentence (5)
    # overrides presence when the proposed block IS heated.
    #
    # "THE EXISTING TWO-PIPE CHANGEOVER HEATING IS KEPT — NO SYSTEM INVENTED"
    # was the old wording here and it was false (Sol, `129`.4). There is no
    # existing changeover heating to keep: this path BUILDS a hot-water loop, a
    # boiler and heating coils — and an MAU heating coil — inside a FOUR-PIPE
    # fan-coil surrogate. The Code does not select that topology, which is the
    # substance of the AHJ-11 referral. The surrogate's plant-side changeover,
    # once missing (AHJ-18), is D-131's outdoor-temperature changeover below.
    if assignment.reference_system == 5:
        # PER EDITION. These were hardcoded to 2020's numbering, so a necb2025
        # run told an authority its System-5 condition came from 8.4.4.1.(5)
        # and Table 8.4.4.7.-B — the other edition's articles (Sol, `129`.5).
        # `8.4.5.9` naming a different requirement in each edition is the exact
        # collision the repository contract warns about, and here it reached
        # product output.
        prefix = _subsection(ruleset)
        presence_article = f'{prefix}.1.(5); Table {prefix}.7.-B'
        if group['heated']:
            audit.decision('selection',
                           'System 5 reference MODELS HEATING in the two-pipe surrogate — the '
                           f'proposed block is heated, so {prefix}.1.(5)\'s presence requirement '
                           'overrides the Table -B "None" heating column. The Code does not '
                           'select the topology of that heating: a hot-water loop, boiler and '
                           'heating coils are BUILT here, inside a four-pipe fan-coil surrogate',
                           target=','.join(group['zones']),
                           article=presence_article,
                           ruling='D-39',
                           # AHJ-11, on THIS branch only. Sentence (5) requires
                           # identical heating presence while Table -B's cell
                           # for this system says "None" — a genuine internal
                           # tension Sol's `126` confirmed in both editions.
                           # The `else` branch below honours the table on an
                           # UNHEATED block, which is text-consistent and must
                           # not cite anything (Sol, `127`).
                           ahj='AHJ-11')
        else:
            merged = dict(assignment.config or {})
            merged.update({'heating': 'none', 'needs_boiler': False,
                           'mau_heating_coil_type': 'None'})
            assignment.config = merged
            audit.decision('selection',
                           f'System 5 reference built COOLING-ONLY — Table {prefix}.7.-B heating '
                           '"None" honoured (proposed block is unheated)',
                           target=','.join(group['zones']),
                           article=f'Table {prefix}.7.-B; {prefix}.1.(5)', ruling='D-39')
        _disclose_two_pipe_changeover(assignment, group, audit, prefix)

    _apply_presence(assignment, group, audit, ruleset=ruleset)

    # D-118 (#240): the fan-coil Systems 2 and 5 share the gas-boiler row, whose
    # make-up air coil is gas; the electric variant overrides it, because
    # 8.4.x.9.(4) gives the WHOLE reference heating system the proposed's
    # energy type. Recorded only where that coil is actually built.
    config = assignment.config or {}
    if (assignment.reference_system in (2, 5)
            and config.get('mau_heating_coil_type') == 'Electric'
            and config.get('heating') != 'none'):
        prefix = _subsection(ruleset)
        audit.decision('selection',
                       'electric reference -> make-up air unit heated by electric resistance, '
                       'the energy type of the proposed heating system',
                       target=','.join(group['zones']),
                       inputs={'reference_system': assignment.reference_system,
                               'boiler_fuel': config.get('boiler_fuel'),
                               'mau_heating_coil_type': 'Electric'},
                       article=f'{prefix}.9.(4); Table {prefix}.7.-B', ruling='D-118')

    # 8.4.4.6.(2)/8.4.5.6.(2): purchased cooling is represented by an air-cooled
    # electric chiller — on a reference system that HAS a chilled-water plant,
    # and only for a block that is cooled at all (D-115).
    purchased_cooling = bool(group['cooled']) and (
        (facts.get('purchased_energy') or {}).get('cooling')
        or 'Purchased' in group['cooling_energy_types'])
    if purchased_cooling:
        _audit_purchased_absorption(assignment, group, facts, audit, ruleset=ruleset)
    if purchased_cooling and assignment.reference_system in DX_COOLED_REFERENCE_SYSTEMS:
        # D-114 (2), phylroy 2026-11-29. Article 6.(2) adjusts "the reference
        # building's corresponding system", and the system Table -A (or
        # 8.4.x.13.(2)(a)) selected for this block cools by direct expansion:
        # there is no chilled-water loop for the chiller to sit on. The DX unit
        # IS the reference's own cooling, so it stands. This used to append
        # 8.4.x.6.(2)'s chw_source and COP to a DX build that has no chiller to
        # receive them, and audit "represented by air-cooled electric
        # chiller" for a reference that contains none.
        prefix = _subsection(ruleset)
        audit.decision(
            'selection',
            'purchased cooling energy -> the reference keeps its own DIRECT-EXPANSION '
            'cooling; the selected system has no chilled-water plant for an '
            'air-cooled chiller',
            target=','.join(group['zones']),
            inputs={'reference_system': assignment.reference_system,
                    'cooling_energy_types': group.get('cooling_energy_types')},
            article=f'{prefix}.10.(2); {prefix}.6.(2)', ruling='D-114',
            # A `referral` since 2026-11-30 (#282): the text does not settle
            # whether 6.(2)(a)'s chiller replaces the DX cooling, so a run
            # that reaches this branch is conditional on the authority.
            ahj='AHJ-28')
    elif purchased_cooling:
        pc = selection['special_rules']['purchased_cooling']
        merged = dict(assignment.config or {})
        merged['chw_source'] = pc['chiller_source']
        merged['purchased_cooling_reference_cop'] = pc['reference_cop']
        assignment.config = merged
        assignment.articles.append(pc['article'])
        audit.decision('selection', 'purchased cooling energy -> represented by air-cooled electric chiller',
                       target=','.join(group['zones']), article=pc['article'])

    # THE TARGET IS THE THERMAL BLOCK. This is the record OF the 8.4.x.7.(1)
    # decision, which D-101 makes per block, and it inherited `air_loop` from
    # the group — so five blocks on one proposed loop wrote five byte-identical
    # records with no block identity anywhere in them. In a heterogeneous
    # serving set the audit then held one System 2 and four System 6 records
    # all targeted at the same loop, and nothing said which block was the
    # museum: a reader could not reconstruct the per-block assignment from the
    # per-block audit (Fable, `158` F1). The serving system moves into `inputs`,
    # where it is still available and no longer impersonates the subject.
    audit.decision('selection', 'reference system selected',
                   target=','.join(group['zones']),
                   inputs={'category': assignment.category, 'energy_type': assignment.energy_type,
                           'serving_system': group['air_loop'],
                           'heated': group['heated'], 'cooled': group['cooled'],
                           'cooling_kw': group['design_cooling_kw']},
                   value=f"System {assignment.reference_system} -> '{assignment.catalog_name}'",
                   article='; '.join(_uniq([a for a in assignment.articles if a is not None])))
    _disclose_configured_build(assignment, audit)
    return assignment


def _disclose_configured_build(assignment, audit):
    """Say what an override actually builds when it changes the system.

    A catalogue id names its BASE row and is what the reference's loops are
    called (D-112). NECB System 2 and 5 electric are the gas-boiler fan-coil
    rows with ``boiler_fuel: Electricity``, so the id says "gasboiler" on an
    electric-boiler build (Fable, PR #239 review). The id stays — it is what
    classifies the reference's own loops — and this entry states the build,
    only when the override changes what the taxonomy would call it.
    """
    if not assignment.config:
        return
    from btap.modeling.hvac import catalog, taxonomy
    base = catalog.resolve(assignment.catalog_name)
    merged = {**base, **assignment.config}
    configured = taxonomy.mint_id(merged)
    if configured == base['id']:
        return
    overrides = ', '.join(f'{k}={v}' for k, v in sorted(assignment.config.items()))
    audit.info('selection',
               f"'{base['id']}' built with {overrides}: {taxonomy.display(merged)}",
               target=base['id'],
               inputs={'config': dict(sorted(assignment.config.items())),
                       'configured_as': configured})


def _uniq(items):
    """Ruby Array#uniq — order-preserving."""
    seen = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


# ==================== the proposed -> reference HVAC transform ====================

@dataclass
class ReferenceResult:
    model: object = None
    assignments: list = field(default_factory=list)
    audit: object = None
    target_limitations: list = field(default_factory=list)
    #: `conditioned_blocks(facts)` of the proposed (D-116): the blocks whose
    #: unmet heating, and cooling, hours 8.4.1.2.(3)/(4) count.
    conditioned_blocks: dict | None = None
    building: dict | None = None
    ancillary_policy_report: dict | None = None
    target_selection_assumptions: list = field(default_factory=list)


@dataclass
class _ReferencePlan:
    """Selection output and its evidence, ready for the model rebuild."""

    result: ReferenceResult
    facts: dict
    selected_flags: list


def _select_reference_plan(reference, ruleset, building, audit, proposed_annual,
                           ancillary_policy="auto"):
    """Resolve reference targets and representability before constructing them.

    The assignments remain block-scoped here. Construction may later merge
    compatible assignments, so target limitations are captured against the
    original selections before that transformation.
    """
    _reconcile_declared_storeys(reference, building, audit, ruleset)
    _clear_proposed_part_load_classes(reference, audit)
    _clear_proposed_capacity_ownership(reference, audit)

    facts = _classify.characterize(reference, audit=audit)
    effective_building = dict(building or {})
    ancillary_policy_report = None
    if ancillary_policy == "auto":
        ancillary = resolve_ancillary_policy(
            reference, ruleset, building=effective_building, policy="auto",
            facts=facts, proposed_annual=proposed_annual)
        effective_building = ancillary["building"]
        report = ancillary["report"]
        if ancillary_policy_has_disclosure(report):
            ancillary_policy_report = report
            record_ancillary_policy(ancillary, audit)
    elif ancillary_policy != "strict":
        raise ValueError(
            "ancillary_policy must be 'auto' or 'strict', "
            f"got {ancillary_policy!r}")
    target_limitations = _reference_target_limitations(facts)
    info = _building_info(reference, effective_building, audit, ruleset)
    assignments = _select_reference_systems(
        facts=facts, building=info, ruleset=ruleset, audit=audit,
        proposed_annual=proposed_annual)
    # Capture per-block limitations before construction merges assignments.
    selected_flags = [
        (list(a.zones), a.reference_system, a.presence_not_expressible,
         a.presence_not_established, a.target_selection_conflict)
        for a in assignments
    ]
    selection_conflicts = [flag[4] for flag in selected_flags if flag[4]]
    selection_assumptions = [
        assignment.target_selection_assumption
        for assignment in assignments
        if assignment.target_selection_assumption]
    if selection_conflicts:
        target_limitations.append({
            'reason': 'mixed_reference_hvac_categories_not_resolved',
            'blocks': sorted({
                zone for conflict in selection_conflicts
                for zone in conflict['blocks']}),
            'conflicts': selection_conflicts,
        })

    result = ReferenceResult(
        model=reference, assignments=assignments, audit=audit,
        target_limitations=target_limitations,
        conditioned_blocks=conditioned_blocks(facts),
        building=effective_building,
        ancillary_policy_report=ancillary_policy_report,
        target_selection_assumptions=selection_assumptions)
    return _ReferencePlan(
        result=result, facts=facts, selected_flags=selected_flags)


def _absorption_driven_by_purchased_energy(plant):
    """D-119: every absorption chiller on `plant` draws its generator heat
    from purchased energy alone, so the cooling system "uses purchased
    energy" and 8.4.x.10.(2) sends it to Article 8.4.x.6.(2), whose air-cooled
    electric chiller needs no absorption performance data. A chiller with an
    unknown, fuel-fired or MIXED generator supply keeps the AHJ-24 gate: part
    of its energy is not purchased, and that part has no established
    reference."""
    generators = plant.get('absorption_generators') or ()
    return bool(generators) and all(
        g['fuels'] == ['Purchased'] for g in generators)


def _reference_target_limitations(facts):
    cooling_plants = {
        plant
        for group in facts['zone_groups']
        for plant in group.get('cooling_plants', ())
    }
    absorption_plants = [
        {'plant': plant['name'], 'chiller_types': plant['chiller_types']}
        for plant in facts['plants']
        if plant['name'] in cooling_plants
        if any(kind.startswith('absorption')
               for kind in plant.get('chiller_types', ()))
        if not _absorption_driven_by_purchased_energy(plant)
    ]
    if not absorption_plants:
        return []
    return [{
        'reason': 'absorption_chiller_reference_not_supported',
        'plants': absorption_plants,
    }]


def reference_hvac(model, code='necb2020', building=None, audit=None, proposed_annual=None):
    """Generate the NECB reference HVAC for a proposed model (any OSM). The proposed
    model is untouched: the reference is built on a clone.

    Pipeline (all article-tagged in the audit): characterize the proposed HVAC ->
    select reference systems per Table 8.4.4.7.-A -> replace each zone group's HVAC
    with the mapped catalog system (energy type follows proposed) -> apply the
    reference modeling rules (8.4.4.8 oversizing caps, 8.4.4.18 fan specs, 8.4.4.13
    heat-pump operating limits) -> apply the edition's minimum efficiencies.

    Sizing: the package never runs simulations. Capacity-threshold selection rules and
    the proposed-oversizing comparison use sized values when present and warn when
    not; run your sizing pass on the proposed model first for full fidelity, and on
    the returned reference model before applying downstream (efficiencies re-apply
    cleanly via apply_efficiencies after sizing).

    The returned reference is READY TO SIZE (D-90): the build-time efficiency pass
    reads the proposed's sizing through the clone, so before returning,
    prepare_for_resizing releases the plant capacities that pass derived from sizing
    — capacities the model supplied as INPUTS are kept — and, deliberately, EVERY
    hard-set pump power, including one carried in with a plant this reference COPIED
    from the proposed (the D-58 residential identity).

    Pump power is released because 8.4.4.14 (2025: 8.4.5.14) assigns the reference's
    rated power to this pass rather than letting it be inherited as a number: (1)
    inherits the corresponding proposed pump's head and efficiency, (2) combines
    multiple pumps' peak shaft power, and (3) falls back to the proposed's W/(L/s)
    where head or efficiency is NOT known. Ownership tracking could not preserve a
    value anyway: the post-sizing pass re-derives power for every non-SWH pump it
    finds, whoever set the old one. Releasing BEFORE sizing is what avoids the
    EnergyPlus FATAL on 'Calculated Pump Efficiency > 100%' — a frozen power and head
    meeting a freshly sized flow, found on the SmallHotel gas variant.

    The RELEASE is settled (Sol, 2026-09-16: a hard wattage must not survive a change
    of reference flow). The value that REPLACES it is not. D-11 implements (1)-(3)
    through one mechanism — a whole-building, loop-type W/(L/s) blend, which is (3)'s
    metric — and on a COPIED loop the corresponding pump is the SAME pump, with known
    head and efficiency, so (1) governs there instead. DF-11 tracks the branch;
    behaviour is unchanged here.

    So a direct sizing run of the returned model sizes the reference's own plant, but
    pump power comes back AUTOSIZED and is NOT recoverable from the model: call
    apply_efficiencies(reference, code=..., proposed=proposed) after sizing, as the
    pipeline does, so the transfer lands on the sized flows. WITHOUT proposed= the
    Table curves still apply but no power is transferred (the skip is audited) and
    EnergyPlus sizes each pump from its own head and flow. A service-water circulator
    is released here too, yet left 'as built' by that pass (D-27, outside 8.4.4.14),
    so it simply stays autosized.

    :param model: the proposed openstudio.model.Model
    :param code: the code id, e.g. 'necb2020'
    :param building: dict or None — overrides for 'storeys', 'zone_space_types',
        'kitchen_hood_zones', 'refrigerated_zones', 'ancillary_spaces'
        (defaults derived from the model)
    :param audit: AuditLog or None
    :return: ReferenceResult — model (clone), assignments, audit, and any
        recognized equipment limitation that prevents a target determination
    """
    return _reference_hvac(model, resolve(code), building=building,
                           audit=audit, proposed_annual=proposed_annual)


def _reconcile_declared_storeys(reference, building, audit, ruleset=None):
    """Stamp the storey count the SELECTOR used onto the reference's Building.

    The two halves of the System 6 grouping disagreed (Fable's `131` F2). The
    selector reads `building['storeys']` — the `--storeys` override — while
    `VAVReheat` reads `helpers.above_ground_storeys(model)`, which falls back to
    a BuildingStory count and then to 1. Nothing wrote the override onto the
    model, so a building the selector had just classified as more than four
    storeys was GROUPED as one storey: one whole-building VAV, no facade split,
    no Note (3) corner assignment, and no AHJ-10 citation.

    That is worse than the missing citation. `pipeline.py`'s own preflight
    warns that the fallback "would silently treat the building as ONE storey";
    with the override supplied it did exactly that, one layer down.

    Writing it on the REFERENCE only, never the proposed: the selector's
    premise is what the reference must be built on, and the caller's model is
    not ours to edit.

    THE OVERRIDE WINS, including over a model that declares its own count.
    The first version skipped those, calling it deference to the model — and
    Fable's `133` G4 showed that reproduces the very defect F2 fixed: a model
    declaring 2 with `--storeys 6` selected on 6 and GROUPED on 2, one
    whole-building VAV, no facade split, no citation, and no audit entry
    either. As he put it, that is not deference, it is the same split with the
    roles swapped — because `_building_info` already lets the override win in
    the selector. Deference would have to mean refusing the override there
    too.

    So the override wins in both halves, and a CONTRADICTION is warned with
    both numbers named. The audit contract is that warnings are never silent,
    and holding two storey counts while saying nothing breaks it whichever
    number wins.
    """
    declared = (building or {}).get('storeys')
    if not declared:
        return
    article = f"Table {_subsection(ruleset)}.7.-B Note (3)"
    declared = int(declared)
    existing = opt(reference.getBuilding().standardsNumberOfAboveGroundStories())
    if existing is not None and int(existing) != declared:
        audit.warn('build',
                   f'the supplied building data says {declared} above-ground '
                   f'storeys and the model DECLARES {int(existing)} — the '
                   'supplied value is an override and wins, here and in the '
                   'reference-system selection, so both halves group on one '
                   'premise; correct the model or drop the override if that '
                   'is not intended',
                   inputs={'storeys': declared,
                           'model_declared_storeys': int(existing)},
                   article=article, ruling='D-18')
    elif existing is not None:
        return
    reference.getBuilding().setStandardsNumberOfAboveGroundStories(declared)
    audit.info('build',
               'declared above-ground storey count stamped on the reference '
               'from the supplied building data — the selector and the system '
               'builder must group on the SAME premise',
               inputs={'storeys': declared}, article=article, ruling='D-18')


def _reference_hvac(model, ruleset, building=None, audit=None, proposed_annual=None,
                    sizing_follows=False, ancillary_policy="strict"):
    """The proposed -> reference HVAC transform against ONE resolved edition.

    Everything under it — the selection, the per-assignment rules, the
    humidification rebuild, the efficiencies pass and the coverage emission —
    reads this same :class:`btap.codes.Ruleset` (Stage 6).
    """
    import btap.modeling as modeling
    from btap.audit import AuditLog
    from btap.codes.necb.hvac import efficiency as _efficiency

    audit = audit if audit is not None else AuditLog()
    reference = _clone_model(model)
    proposed_schedules = _schedules.schedule_handles(reference)
    plan = _select_reference_plan(
        reference, ruleset, building, audit, proposed_annual,
        ancillary_policy=ancillary_policy)
    selection_result = plan.result
    facts = plan.facts
    assignments = selection_result.assignments
    target_limitations = selection_result.target_limitations
    selected_flags = plan.selected_flags

    rules_data = ruleset.rules("hvac")
    zones_by_name = {z.nameString(): z for z in reference.getThermalZones()}
    # 8.4.3.2.(1): operating schedules identical in both buildings — capture
    # each zone's PROPOSED air-system availability schedule now, while the
    # clone still carries the proposed HVAC (D-14; feeds the reference fan
    # operation AND the 5.2.10.1 continuous/non-continuous classification).
    proposed_availability = {}
    for loop_ in reference.getAirLoopHVACs():
        schedule = _proposed_operating_schedule(loop_)
        for z in loop_.thermalZones():
            proposed_availability[z.nameString()] = schedule
    # 8.4.4.15.(2) (D-54): the proposed's demand-control-ventilation strategy must be
    # reproduced in the reference, but the loops that carry it are about to be torn
    # down. Index it per zone off the characterization, which ran while the clone
    # still held the proposed HVAC.
    proposed_dcv = {}
    for group in facts['zone_groups']:
        if group['air_loop'] is None:
            continue

        for zone_name in group['zones']:
            proposed_dcv[zone_name] = {'dcv': group['dcv'],
                                       'method': group['system_outdoor_air_method'],
                                       'air_loop': group['air_loop']}
    # T7 (8.4.4.15.(1)): OA identity rests on cloned DesignSpecification:OutdoorAir;
    # a hard-set proposed minimum-OA controller value would silently diverge.
    for c in reference.getControllerOutdoorAirs():
        if not c.minimumOutdoorAirFlowRate().is_initialized():
            continue

        article = f"{_subsection(ruleset)}.15.(1)"
        audit.warn('build',
                   f"proposed OA controller '{c.nameString()}' carries a HARD-SET minimum OA "
                   f"({ruby_round(c.minimumOutdoorAirFlowRate().get() * 1000, 0)} L/s) — the rebuilt reference "
                   f"autosizes OA from the space DSOA; verify {article} identity",
                   article=article, ruling='D-22')
    # Table 8.4.4.7.-B note (1) (D-55): record every proposed thermal block's
    # humidification and its energy source BEFORE the teardown destroys the loops
    # that carry it — the rebuild happens once the reference loops exist.
    proposed_humidification = _capture_humidification(
        reference, audit, table=f'Table {_subsection(ruleset)}.7.-B')
    # D-28 (LargeOffice end-use isolation): Note (3) to Table 8.4.4.7.-B
    # scopes a MULTIZONE reference system to the thermal blocks of ALL
    # storeys — one system at <=4 above-ground storeys, per-facade splits
    # (inside the builder's zone_groups) above. The proposed archetypes
    # partition their zones per STOREY, and building one reference system
    # per selection group leaked that partition into the reference: the
    # 12-storey LargeOffice got 3 storey-groups x (4 facades + internal)
    # = 17 systems instead of ~6, multiplying fans and dodging the
    # per-loop 5.2.10.1/5.2.2.7 flow thresholds. Merge same-catalog
    # assignments for Systems 1, 2, 5 and 6; Systems 3 and 4 — the rows
    # Table 8.4.x.7.-B labels "Single-zone" — and the heat-pump redirects,
    # including System 6 blocks (D-127), keep one unit per thermal block.
    # System 1 joined this list under Note (2) at D-101; it is not a
    # single-zone family.
    merged = []
    for a in assignments:
        # SYSTEM 1 MERGES TOO. Only Systems 3 and 4 are labelled
        # "Single-zone" in Table 8.4.x.7.-B, which is the wording Sol's `139`
        # turns on; System 1 is a "Unitary air conditioner with baseboard
        # heating" whose Note (2) central make-up air unit serves the blocks
        # together. Selecting per block and merging 1 alongside 2/5/6 keeps
        # that one central unit while 3, 4 and the heat-pump redirects get one
        # unit per block.
        #
        # Splitting System 1 was the one thing my per-block change got wrong:
        # `test_hvac_necb_through_the_wall_build` asserts "System 1 = one
        # central MAU for ventilation air" and saw five.
        # `through_the_wall` is System 1 too — `_residential_assignment`
        # returns it with `reference_system=1`, realised as a central MAU plus
        # per-zone PTACs. Keying on the action alone excluded it, so five
        # blocks produced five MAUs where the Note (2) central unit is one.
        key = ([a.catalog_name, a.config]
               if a.action in ('build', 'through_the_wall')
               and a.reference_system in (1, 2, 5, 6)
               else None)
        if not a.source_actions:
            a.source_actions = {zone: a.action for zone in a.zones}
        existing = None
        if key is not None:
            existing = next((m for m in merged if m[0] == key), None)
        if existing is not None:
            existing[1].zones.extend([z for z in a.zones if z not in existing[1].zones])
            existing[1].articles.extend(a.articles)
            existing[1].source_actions.update(a.source_actions)
            # THE RETURNED OBJECT TOO, not only the audit. `existing[1]` is
            # published in `ReferenceResult.assignments`, so leaving the first
            # absorbed assignment's scalar there kept an order-dependent false
            # label on the public API: the same merged construction reported
            # `build` or `through_the_wall` purely by which block sorted first.
            # A truthful map beside a contradictory scalar does not make the
            # scalar true for existing callers (Sol, `162`).
            if len(set(existing[1].source_actions.values())) > 1:
                existing[1].action = MIXED_SOURCE_ACTIONS
            # PER-KEY multiplicity. A global `len(merged) < len(assignments)`
            # only says SOMETHING merged; it cannot say which key did, and a
            # family that survived as one assignment was then reported as a
            # merge. One Museum-archive System 2 beside four merging Office
            # System 6 blocks produced a Note (2) record claiming a common
            # ventilation system for ONE block (Sol, `147`).
            existing[2] += 1
        else:
            merged.append([key, a, 1])
    # TWO NOTES, NOT ONE. Note (3) is marked on System 6 ALONE and is what
    # authorizes one multizone system to span groups of thermal blocks. Systems
    # 1, 2 and 5 reach a COMMON VENTILATION SYSTEM through Note (2); they do not
    # acquire System 6's facade/internal/underground grouping, and auditing a
    # merged System 1 under Note (3) cited a permission that does not apply to
    # it (Sol, `143`). Selection stays per block for every row — what differs is
    # whether the selected units remain separate at CONSTRUCTION.
    # ONE RECORD PER MERGED CONSTRUCTION KEY, not per system number.
    #
    # Measuring multiplicity per key and then grouping the survivors by
    # `reference_system` threw the identity away again: two independent
    # proposed serving systems whose blocks all select System 6 — a gas
    # hot-water variant over three blocks and an electric variant over two —
    # are two legitimate Note (3) merges that CANNOT become one construction,
    # because their heating realisations differ. The audit claimed one system
    # spanned all five, with `merged_groups: 2` beside a singular value
    # contradicting it, and erased the gas/electric boundary an AHJ-facing
    # audit has to preserve (Sol, `149`).
    #
    # Each record's counts are its OWN scope. Whole-building
    # `len(assignments)`/`len(merged)` numbers in a per-key record invite the
    # same conflation from the other direction.
    subsection = _subsection(ruleset)
    for key, assignment, absorbed in merged:
        # Only a key that ABSORBED another assignment merged. A singleton
        # survivor is not a merge, whatever happened elsewhere in the building.
        if key is None or absorbed < 2:
            continue
        blocks = sorted(assignment.zones)
        # THE COMPLETE MERGE KEY, not half of it. The runtime identity is
        # `[catalog_name, config]`, and serializing only the catalogue left two
        # records that differ solely by config — Systems 2 and 5 use one
        # catalogue name for their gas and electric variants — exposing the
        # same system and catalogue with nothing saying why they are separate
        # (Sol, `151`). `energy_type` rides along because it is what a reader
        # is usually after, and `config` covers the differences that do not
        # reduce to it, such as purchased-energy overrides and System 5's
        # cooling-only realisation.
        scope = {'reference_system': assignment.reference_system,
                 'catalogue': assignment.catalog_name,
                 'config': (dict(sorted(assignment.config.items()))
                            if isinstance(assignment.config, dict)
                            else assignment.config),
                 'energy_type': assignment.energy_type,
                 'selection_assignments_absorbed': absorbed,
                 'thermal_blocks_spanned': len(blocks),
                 'thermal_blocks': blocks}
        if assignment.reference_system == 6:
            audit.decision(
                'build',
                'multizone selection groups merged into ONE multizone system',
                inputs=scope,
                value='Note (3) permits one multizone system to span these '
                      'thermal blocks; the facade/internal/underground split '
                      'is applied inside this construction. Another merged '
                      'System 6 construction elsewhere in the building is a '
                      'SEPARATE record, because a different catalogue '
                      'realisation cannot be the same system',
                article=f'Table {subsection}.7.-B Note (3)',
                ruling='D-28')
        else:
            audit.decision(
                'build',
                'one COMMON VENTILATION SYSTEM serves these thermal blocks; '
                'the heating and cooling equipment stays block-level',
                inputs=scope,
                value='Note (2) permits a common ventilation system for '
                      'Systems 1, 2 and 5 and distinguishes it from the '
                      'block-level systems; it grants none of Note (3)\'s '
                      'facade/internal/underground grouping, which is '
                      'marked on System 6 alone',
                article=f'Table {subsection}.7.-B Note (2)',
                ruling='D-101')
    assignments = [m[1] for m in merged]
    selection_result.assignments = assignments

    purchased_cooling_chillers = []
    # DESTRUCTION IS PHASED AHEAD OF CONSTRUCTION, for the whole affected
    # closure at once.
    #
    # `replace_system` is `build_system(..., remove_existing=True)`, so a
    # per-assignment call tore down and built in one step. That was harmless
    # while one assignment covered a whole serving system, and wrong once
    # selection became per thermal block: five block assignments tore down five
    # times, and a plant SHARED by those blocks survived whichever teardown ran
    # first and was then re-adopted by name. Sample 13's own fixture
    # description had warned of exactly that — "with several single-zone groups
    # the district loop survives the per-group teardown and is adopted by name,
    # so the article is only half-applied" — and the multi-energy witnesses
    # caught it: a plant the Code REPLACES kept its proposed markers.
    #
    # Sol's `141`: "Destructive replacement must be planned for the whole
    # affected HVAC closure and completed before replacement construction
    # begins." Phasing it also makes the outcome assignment-order invariant,
    # which a per-assignment teardown can never be.
    replaced_zone_names = [name for assignment in assignments
                           if assignment.action != 'copy_proposed'
                           for name in assignment.zones]
    if replaced_zone_names:
        modeling.remove_hvac_from_zones(
            reference, [zones_by_name[name] for name in replaced_zone_names])
        audit.info('build',
                   'proposed HVAC torn down for every thermal block the '
                   'reference replaces, in ONE pass before any reference '
                   'system is built — a plant shared by several blocks must '
                   'not survive one block\'s teardown and be re-adopted',
                   target=','.join(replaced_zone_names),
                   inputs={'blocks': len(replaced_zone_names),
                           'assignments': sum(1 for a in assignments
                                              if a.action != 'copy_proposed')},
                   ruling='D-101')

    # PLANT OWNERSHIP ACROSS A MIXED CLOSURE. Phasing the teardown fixed the
    # all-build ordering defect and not this one: `remove_hvac_from_zones`
    # removes a plant only when its demand side empties, so a plant shared by a
    # RETAINED `copy_proposed` block and replaced blocks correctly survives for
    # the copied block — and the first reference builder then finds it by
    # boiler presence and part-load class and connects the built blocks to it.
    #
    # Measured on one four-pipe fan-coil serving group over five blocks, block 1
    # residential (`copy_proposed`) and blocks 2-5 office (System 3): the marked
    # PROPOSED plant ended up with `Coil Heating Water 1` plus four
    # `Coil Heating Water Baseboard` objects on its demand side — four
    # `action == 'build'` blocks drawing on proposed equipment, now through
    # retained demand rather than teardown order (Sol, `143`).
    #
    # The two ownership outcomes are therefore explicit: a copied block may
    # retain its proposed plant, and a built block connects to a planned
    # REFERENCE plant. `copy_proposed` is the only retention branch the Code
    # gives us, and no conformance check exists that would let a built block
    # adopt proposed plant equipment.
    retained_plants = []
    if replaced_zone_names:
        # EVERY SURVIVOR, whatever kept it alive. Nothing of the reference has
        # been built yet, so any plant still present after the teardown pass is
        # a PROPOSED plant that something retained — and what retained it does
        # not change whether a replaced block may join it.
        #
        # Gating this on `copy_proposed` missed the other retainers.
        # `remove_hvac_from_zones` drops a plant only when its DEMAND SIDE
        # empties, and zone coils are not the only demand: a
        # `WaterUseConnections` carrying process or service water keeps the loop
        # alive with no copied block anywhere. Measured on five office blocks
        # all selected as build System 3, with 0.001 m3/s of process water on
        # the proposed loop: the marked plant kept the process demand AND all
        # five newly built reference baseboards, with no reservation audit at
        # all (Sol, `147`).
        #
        # Reference systems built later still share one another's plants,
        # because this list is captured BEFORE construction and holds only
        # pre-existing loops.
        surviving = list(reference.getPlantLoops())
        retained_plants = [str(plant.handle()) for plant in surviving]
        # THE EXCLUSION STAYS BROAD; THE AUDIT DOES NOT. Every corpus model
        # carries a `Main Service Water Loop`, which teardown skips by design,
        # so an unclassified record fired on all 35 corpus scenarios with
        # `copied_blocks: 0` and told an AHJ that proposed plant equipment had
        # been reserved — making the one run where it MATTERS indistinguishable
        # from the ones where nothing could have been adopted anyway
        # (Fable, `158` F2). An SWH loop was never a candidate for
        # `find_hot_water` or `find_chilled_water`.
        #
        # So the audit reports only the survivors a reference build could
        # actually have adopted, and counts the rest separately. Reserving them
        # all is still right: the exclusion costs nothing and a loop this
        # classifier misjudges would otherwise be adoptable.
        adoptable = [plant for plant in surviving
                     if modeling.plant_is_hvac_candidate(plant)]
        if adoptable:
            audit.decision(
                'build',
                'proposed plant equipment RESERVED to whatever retained it: a '
                'reference system built for a replaced block may not connect '
                'to a plant that survived teardown, whether a copied block, '
                'process or service water, or another non-zone demand is '
                'keeping it alive',
                target=','.join(sorted(p.nameString() for p in adoptable)),
                inputs={'retained_plants': len(adoptable),
                        # NOT "non-HVAC": this counts survivors NO REUSE PATH
                        # CAN RETURN, which is a different set. A copied
                        # residential WSHP block retains its CONDENSER loop —
                        # `wshp` is in both compatible sets — and a condenser
                        # loop carries no boiler, district object, chiller or
                        # builder hot/chilled-water name, so it fails all five
                        # branches while being plainly HVAC (Fable, `167` G3).
                        'retained_unadoptable_plants':
                            len(surviving) - len(adoptable),
                        'reserved_plants': len(retained_plants),
                        'copied_blocks': sum(len(a.zones) for a in assignments
                                             if a.action == 'copy_proposed'),
                        'replaced_blocks': len(replaced_zone_names)},
                value='a built block connects to a planned reference plant; '
                      'proposed equipment stays with the demand that retained '
                      'it',
                ruling='D-101')

    # The purchased-energy kinds a BUILT block's reference also represents.
    # A copied block's replacement then sits beside a second representing
    # unit, where 8.4.x.6 names "one" (AHJ-27).
    built_purchased = _built_purchased_kinds(
        assignments,
        rules_data['selection']['special_rules']['purchased_heating']['part_load_curve_class'])
    swapped_purchased = {}
    for assignment in assignments:
        if assignment.action == 'copy_proposed':
            audit.info('build', 'proposed system retained in reference (residential rule)',
                       target=','.join(assignment.zones),
                       article='; '.join(a for a in assignment.articles if a is not None))
            purchased_cooling_chillers.extend(_replace_copied_purchased_supply(
                reference, assignment, [zones_by_name[n] for n in assignment.zones],
                audit, built_purchased=built_purchased, swapped=swapped_purchased))
            continue

        zones = [zones_by_name[n] for n in assignment.zones]
        existing_chillers = {str(chiller.handle())
                             for chiller in reference.getChillerElectricEIRs()}
        existing_boilers = {str(boiler.handle())
                            for boiler in reference.getBoilerHotWaters()}
        existing_fan_coils = {
            str(fan_coil.handle())
            for fan_coil in reference.getZoneHVACFourPipeFanCoils()
        }
        existing_loops = {str(plant.handle()) for plant in reference.getPlantLoops()}
        _reset_inherited_zone_outdoor_air_sizing(zones)
        # NOT `replace_system`: the teardown already ran above for the whole
        # closure. Removing again here would destroy a plant another block's
        # system has already been built onto.
        result = modeling.build_system(reference, assignment.catalog_name, zones,
                                       config=assignment.config,
                                       exclude_plants=retained_plants)
        _apply_constant_speed_condenser_pumps(reference, existing_loops,
                                              rules_data['cooling_tower'], audit)
        _apply_tower_fan_cycling(reference, existing_loops, rules_data['cooling_tower'], audit)
        if assignment.reference_system in (2, 5):
            built_fan_coils = [
                fan_coil
                for fan_coil in reference.getZoneHVACFourPipeFanCoils()
                if str(fan_coil.handle()) not in existing_fan_coils
            ]
            _apply_reference_fan_coil_sizing(
                built_fan_coils, assignment.reference_system, ruleset, audit)
            _record_fan_coil_dispatch(
                built_fan_coils, assignment.reference_system, ruleset, audit)

        _audit_corner_block_grouping(result, assignment,
                                     _subsection(ruleset), audit)
        purchased_cooling_cop = (assignment.config or {}).get(
            'purchased_cooling_reference_cop')
        if purchased_cooling_cop is not None:
            new_purchased_chillers = [
                (chiller, purchased_cooling_cop)
                for chiller in reference.getChillerElectricEIRs()
                if str(chiller.handle()) not in existing_chillers
            ]
            purchased_cooling_chillers.extend(new_purchased_chillers)
            for chiller, cop in new_purchased_chillers:
                chiller.additionalProperties().setFeature(
                    'btap_purchased_cooling_reference_cop', cop)
        # D-89: persist the selected part-load curve class ON the boiler. The
        # efficiency pass runs AGAIN after reference sizing, so a class held
        # only in this function's locals would be silently overwritten before
        # the annual run (the purchased-cooling COP above is the precedent for
        # exactly that trap). additionalProperties survives clone, save/load
        # and the second pass; the applier reads it back.
        boiler_class = (assignment.config or {}).get('boiler_part_load_curve_class')
        if boiler_class is not None:
            for boiler in reference.getBoilerHotWaters():
                if str(boiler.handle()) not in existing_boilers:
                    boiler.additionalProperties().setFeature(
                        BOILER_PART_LOAD_CLASS_FEATURE, boiler_class)
        # PER-BLOCK ACTIONS, not a scalar. This record targets every block it
        # built, so a scalar label claimed one selection branch applied to all
        # of them. `assignment.action` WAS the first absorbed branch when this
        # comment was written; a heterogeneous merge now sets it to
        # `MIXED_SOURCE_ACTIONS` and a homogeneous one keeps its common
        # branch, so it no longer lies — but the map is still what this record
        # publishes, because a sentinel cannot say WHICH block took which
        # branch. Where every block agrees the map says so once.
        source_actions = assignment.source_actions or {
            zone: assignment.action for zone in assignment.zones}
        distinct_actions = sorted({str(action) for action in source_actions.values()})
        built_inputs = {'system': assignment.reference_system,
                        'source_actions': {zone: source_actions[zone]
                                           for zone in sorted(source_actions)},
                        'selection_branches': distinct_actions}
        if boiler_class is not None:
            built_inputs['boiler_part_load_curve_class'] = boiler_class
        audit.decision('build', 'reference system built', target=','.join(assignment.zones),
                       inputs=built_inputs,
                       value=assignment.catalog_name,
                       article='; '.join(_uniq([a for a in assignment.articles if a is not None])))
        _apply_fan_rules(result.air_loops, assignment.reference_system, rules_data, audit)
        _apply_system6_supply_air_controls(result.air_loops, assignment.reference_system,
                                           rules_data, _subsection(ruleset), audit)
        _audit_make_up_air_unit(result.air_loops, assignment.reference_system,
                                _subsection(ruleset), audit)
        _apply_zone_fan_rules(zones, assignment.reference_system, rules_data, audit)
        if assignment.reference_system == 'hp':
            _apply_heat_pump_limits(result.air_loops, rules_data, audit)
        _apply_supplemental_heat_setpoint(result.air_loops, rules_data,
                                          _subsection(ruleset), audit)
        _apply_economizers(reference, result.air_loops, assignment.reference_system,
                           ruleset.id, rules_data, audit)
        _apply_dcv(result.air_loops, zones, proposed_dcv, ruleset.id, audit)
        _apply_operating_schedules(result.air_loops, proposed_availability, audit)
        _audit_terminal_secondary_split(zones, assignment.reference_system,
                                        ruleset.id, audit)
        # The (5)(b) fact, for THIS ASSIGNMENT'S groups.
        #
        # This read `group`, which the assignment loop never binds — its only
        # binding is the DCV capture loop far above, so every assignment got
        # whichever zone group iterated LAST. Fable's `131` F1 reproduced both
        # directions through the real build: four single-fuel System 3 zones
        # lost the citation they are owed when a multi-fuel zonal group
        # iterated last, and a multi-fuel zone carried AHJ-1 and AHJ-15
        # together — the claim that its priority is prescribed and the claim
        # that it is not — when it iterated first.
        #
        # The comment that stood here said the fact "is established HERE, where
        # the group's energy types are known". It was established for one group
        # and applied to all of them.
        assignment_zones = set(assignment.zones)
        prescribed = any(
            len(service_set_heating_fuels(candidate, facts)[0]) > 1
            for candidate in (facts.get('zone_groups') or ())
            if assignment_zones & set(candidate.get('zones') or ()))
        _apply_zone_dispatch(zones, assignment.reference_system, ruleset.id,
                             audit, priority_prescribed=prescribed)

    # D-115: a block whose reference system cannot omit a service the
    # proposed lacks withholds the determination instead of comparing against
    # a reference that has it.
    unexpressible = [f for f in selected_flags if f[2]]
    if unexpressible:
        target_limitations = target_limitations + [{
            'reason': 'presence_not_expressible',
            'blocks': sorted(z for f in unexpressible for z in f[0]),
            'service': sorted({f[2] for f in unexpressible}),
            'reference_systems': sorted({str(f[1]) for f in unexpressible}),
        }]
    unestablished = [f for f in selected_flags if f[3]]
    # A group that reads as NEITHER heated nor cooled gets no assignment at
    # all (the selector skips it as unconditioned), so an unrecognised
    # conditioning component there would otherwise drop out silently: the
    # block may be conditioned and its reference would then have nothing.
    unconditioned = [g for g in facts['zone_groups']
                     if not (g['heated'] or g['cooled'])
                     and g.get('unclassified_conditioning')]
    if unestablished or unconditioned:
        target_limitations = target_limitations + [{
            'reason': 'presence_not_established',
            'blocks': sorted({z for f in unestablished for z in f[0]}
                             | {z for g in unconditioned for z in g['zones']}),
            'unclassified_conditioning': sorted(
                {t for f in unestablished for t in f[3]}
                | {t for g in unconditioned for t in g['unclassified_conditioning']}),
        }]
    _audit_representing_units(
        reference, audit, ruleset,
        rules_data['selection']['special_rules']['purchased_heating']['part_load_curve_class'])
    target_limitations = target_limitations + _audit_purchased_equipment_left(
        reference, assignments, audit)
    _rebuild_humidification(reference, proposed_humidification, rules_data,
                            ruleset.id, audit)
    _purge_orphaned_ems(reference, audit)
    _purge_orphaned_vrf(reference, audit)
    _apply_oversizing_caps(model, reference, rules_data, audit)
    # `sizing_follows`: `_size_reference` sizes this model and runs the
    # efficiency pass AGAIN, which is where every capacity-binned
    # determination is actually made. Telling this pass so keeps it from
    # reporting the expected pre-sizing state as a finding. With
    # `simulate: none` the second pass never runs, so the flag is False and
    # these warnings remain the only, correct disclosure.
    _efficiency._apply(reference, ruleset=ruleset, audit=audit,
                       sizing_follows=sizing_follows)
    for chiller, cop in purchased_cooling_chillers:
        chiller.setReferenceCOP(cop)
        audit.decision('efficiency', 'purchased-cooling reference chiller COP applied',
                       target=chiller.nameString(), value=f'COP {cop}',
                       article='Table 8.4.3.5')
    _emit_article_coverage(rules_data, audit)
    # D-90: hand back a model ready to size — the pass above read the proposed's
    # sizing through the clone, so its plant capacities and pump powers are released
    _efficiency.prepare_for_resizing(reference, audit=audit, code=ruleset.id)
    _schedules.stabilize_type_limits(reference, proposed_schedules)

    selection_result.target_limitations = target_limitations
    return selection_result


def _replace_copied_purchased_supply(reference, assignment, zones, audit,
                                     built_purchased=None, swapped=None):
    """D-114 (1) at build time: swap the PURCHASED supply of the retained
    proposed plant a copied block draws on for the Article 8.4.x.6 reference
    equipment. Returns ``[(chiller, cop)]`` for the purchased-cooling COP pass.

    THE SUPPLY OBJECT IS SWAPPED, NOT THE BLOCK RE-HOMED. The copied block's
    terminals, coils, air system, pumps and loop controls are exactly what
    Table 8.4.x.7.-A's identity cell keeps; Article 6 replaces only "the
    purchased energy equipment". Swapping the district object on the loop the
    copy already uses changes that one thing and nothing else. Re-homing the
    coils onto a newly built reference plant would also replace the copied
    distribution (pumps, setpoint managers, sizing), which the identity cell
    protects, and would leave the drained proposed loop to tear down.

    The loop stays RESERVED to the copied block (D-101): its handle was
    captured before construction, so a replaced block still cannot adopt it.
    Both persisted identities ride the new equipment as `additionalProperties`
    because the efficiency pass runs again after reference sizing.

    WHICH LOOPS: the same criterion the selector's 'Purchased' came from, a
    district object on the supply side of a loop the block's coils draw on.
    Never `SizingPlant().loopType()`: a model may leave it at the SDK default
    ('Heating' on a chilled-water loop), and keying on it once left the
    district cooling in place while the audit said it was replaced (Fable,
    PR #271). A loop on which only water-to-air HEAT-PUMP coils draw (a ground
    or condenser loop modelled with a district object) is a heat source or
    sink, not delivered hot or chilled water, and is never swapped.

    THEN VERIFY. A requested replacement that did not happen is SHOUTED, never
    left behind a selection record that says it did. It warns rather than
    refuses: the copied block is the submitter's own system, which the
    reference does not babysit, and the run still builds a reference; the
    warning names the block and every district loop left in place so a
    reader can see the comparison is partly self-referential."""
    config = assignment.config or {}
    requested = {kind for kind, key in (('heating', 'purchased_heating_plant'),
                                         ('cooling', 'purchased_cooling_plant'))
                 if config.get(key)}
    if not requested:
        return []
    built_purchased = built_purchased or set()
    # Several copied blocks share one proposed loop: the FIRST block's call
    # swaps it, and the others find no district object left. `swapped` is the
    # call-spanning record of which loops already carry the replacement, so a
    # later block counts its loop as replaced rather than warning falsely.
    swapped = swapped if swapped is not None else {}
    chillers = []
    article = '; '.join(_uniq([a for a in assignment.articles if a is not None]))
    for kind in sorted(requested):
        supply, source = plant_loops.district_loops_serving_zones(reference, zones, kind)
        replaced = []
        done = swapped.setdefault(kind, set())
        for loop in supply:
            replace = (plant_loops.replace_district_heating if kind == 'heating'
                       else plant_loops.replace_district_cooling)
            unit = replace(reference, loop)
            if unit is None:
                continue  # the post-swap check below reports it
            if kind == 'heating':
                unit.additionalProperties().setFeature(
                    BOILER_PART_LOAD_CLASS_FEATURE,
                    config['boiler_part_load_curve_class'])
            else:
                cop = config['purchased_cooling_reference_cop']
                unit.additionalProperties().setFeature(
                    'btap_purchased_cooling_reference_cop', cop)
                chillers.append((unit, cop))
            replaced.append(loop)
            done.add(str(loop.handle()))
            mixed = kind in built_purchased
            audit.decision(
                'build',
                'purchased-energy supply of the COPIED system replaced on its own '
                'plant: the terminals and loop are kept, the district equipment is not',
                target=loop.nameString(),
                inputs={'blocks': sorted(assignment.zones), 'kind': kind,
                        'replaced_by': unit.nameString(),
                        'boiler_part_load_curve_class':
                            config.get('boiler_part_load_curve_class'),
                        'purchased_cooling_reference_cop':
                            config.get('purchased_cooling_reference_cop'),
                        'also_represented_by_a_built_block': mixed},
                article=article, ruling='D-114')
        # The POST-SWAP CHECK. Covered: some loop delivering water to this
        # block now carries the replacement (this call's or an earlier
        # block's). Left: a district object still delivers to it.
        covered = [loop.nameString()
                   for loop in plant_loops.water_loops_serving_zones(reference, zones)
                   if str(loop.handle()) in done]
        left = [loop.nameString()
                for loop in plant_loops.district_loops_serving_zones(reference, zones, kind)[0]]
        if not covered or left:
            audit.warn(
                'build',
                f'PURCHASED {kind.upper()} OF A COPIED BLOCK WAS NOT REPLACED: the '
                'selection requested the 8.4.x.6 reference equipment, but no '
                'district object on a loop delivering water to this block was '
                'swapped, so the reference keeps the proposed purchased supply',
                target=','.join(sorted(assignment.zones)),
                inputs={'kind': kind, 'replaced_loops': covered,
                        'district_loops_left': left,
                        'heat_pump_source_loops_not_swapped':
                            [loop.nameString() for loop in source]},
                article=article, ruling='D-114')
    return chillers


def _audit_purchased_equipment_left(reference, assignments, audit):
    """D-114: SHOUT any purchased-energy equipment a reference with copied
    blocks still carries once construction is done.

    The selector's 'Purchased' comes from `classify`, which reads a district
    object on the supply side of the loop a coil draws on. A district object
    one loop away, behind a fluid-to-fluid heat exchanger, is not seen there:
    the coil's loop reports an unknown energy type, nothing is requested, and
    the copy would keep the district equipment with no record at all. This
    sweep finds it by the plant, whatever the selector saw. Built blocks need
    no sweep: their teardown removed their plants. Service water (8.4.x.6.(3),
    out of this scope) and heat-pump source loops are not purchased HVAC
    supply and are not reported.

    Returns the target limitations it found (#274, phylroy 2026-11-29: option
    (a)). A reference that still buys district energy where D-114 says the
    Article 6 plant represents it is not the reference the Code describes, so
    the run withholds its determination rather than give a verdict the tool
    knows rests on the wrong reference: the GroundFCfactorMethod precedent."""
    copied = [a for a in assignments if a.action == 'copy_proposed']
    if not copied:
        return []
    left = plant_loops.district_objects_left(reference)
    if left:
        audit.warn(
            'build',
            'PURCHASED-ENERGY EQUIPMENT REMAINS IN THE REFERENCE: a district '
            'object still supplies a plant a copied block retained, and no '
            'Article 6 replacement was made for it',
            target=','.join(sorted({name for name, _ in left})),
            inputs={'district_objects': [list(item) for item in left]},
            ruling='D-114')
        # Withhold only where the leftover purchased energy actually reaches
        # a COPIED block's coils, directly or through heat exchangers. A
        # district loop feeding service water, a condenser or a process load
        # through an exchanger stays a warning: it says nothing about the
        # copied block's reference (Fable, review of #277).
        names = {z for a in copied for z in a.zones}
        zones = [z for z in reference.getThermalZones() if z.nameString() in names]
        reaching = [item for item in left
                    if plant_loops.district_reaches_zones(reference, item[0], zones)]
        if reaching:
            return [{
                'reason': 'purchased_energy_reference_not_established',
                'district_objects': [list(item) for item in reaching],
            }]
    return []


def _audit_representing_units(reference, audit, ruleset, purchased_class):
    """AHJ-27, counted from the MODEL: the plants that carry equipment
    representing purchased energy, per kind. Article 8.4.x.6 names ONE boiler
    and ONE chiller; more than one plant is cited.

    It used to be decided from assignment labels (a copied block beside a
    built one), so two COPIED district systems gave two representing boilers
    and no citation at all (#282). The equipment carries its identity, which is
    what is counted: a boiler stamped with the purchased-heating part-load
    class, a chiller stamped with the purchased-cooling COP. Run after
    construction and before the efficiency pass, which can stamp a capacity-
    band class of its own."""
    prefix = _subsection(ruleset)
    plants = {'heating': set(), 'cooling': set()}
    for boiler in reference.getBoilerHotWaters():
        if not boiler.hasAdditionalProperties():
            continue
        stamped = boiler.additionalProperties().getFeatureAsString(BOILER_PART_LOAD_CLASS_FEATURE)
        loop = opt(boiler.plantLoop())
        if loop is not None and stamped.is_initialized() and stamped.get() == purchased_class:
            plants['heating'].add(loop.nameString())
    for chiller in reference.getChillerElectricEIRs():
        if not chiller.hasAdditionalProperties():
            continue
        cop = chiller.additionalProperties().getFeatureAsDouble(
            'btap_purchased_cooling_reference_cop')
        loop = opt(chiller.plantLoop())
        if loop is not None and cop.is_initialized():
            plants['cooling'].add(loop.nameString())
    for kind, names in sorted(plants.items()):
        if len(names) < 2:
            continue
        sentence = '(1)' if kind == 'heating' else '(2)'
        audit.decision(
            'build',
            f'{len(names)} plants represent the purchased {kind} where Article '
            f'{prefix}.6 names ONE representing unit',
            target=','.join(sorted(names)),
            inputs={'kind': kind, 'plants': sorted(names)},
            article=f'{prefix}.6.{sentence}', ruling='D-114', ahj='AHJ-27')


def _built_purchased_kinds(assignments, purchased_class):
    """The purchased-energy kinds a BUILT (not copied) reference system
    represents with 8.4.x.6 equipment: 'heating' for the part-load class
    the edition's purchased-heating rule names (D-89), 'cooling' for the
    purchased-cooling COP."""
    kinds = set()
    for a in assignments:
        if a.action == 'copy_proposed':
            continue
        config = a.config or {}
        if config.get('purchased_cooling_reference_cop') is not None:
            kinds.add('cooling')
        if config.get('boiler_part_load_curve_class') == purchased_class:
            kinds.add('heating')
    return kinds


def _reset_inherited_zone_outdoor_air_sizing(zones):
    """D-50 (#422): a built reference zone starts from the default Sizing:Zone
    outdoor-air treatment, not the proposed model's. The zone's Sizing:Zone
    survives teardown, so dedicated-outdoor-air accounting the PROPOSED carried
    (a make-up-air design, or the builder's unheated-outdoor-air sizing with
    its heating-airflow cap) reached a System 3, 4, 6 or hp reference — which
    mixes its outdoor air and has no such accounting. Systems 1, 2 and 5 set
    the accounting again through their builder's sizing block."""
    for zone in zones:
        sz = zone.sizingZone()
        sz.setAccountforDedicatedOutdoorAirSystem(False)
        sz.setDedicatedOutdoorAirSystemControlStrategy('NeutralSupplyAir')
        sz.autosizeDedicatedOutdoorAirLowSetpointTemperatureforDesign()
        sz.autosizeDedicatedOutdoorAirHighSetpointTemperatureforDesign()
        sz.resetHeatingDesignAirFlowMethod()
        sz.resetHeatingMaximumAirFlowperZoneFloorArea()
        sz.resetHeatingMaximumAirFlow()
        sz.resetHeatingMaximumAirFlowFraction()


def _audit_terminal_secondary_split(zones, reference_system, code, audit):
    """8.4.4.9.(3) / 8.4.4.10.(7) (2025: 8.4.5.9.(3)/8.4.5.10.(7)) — the
    terminal/secondary capacity split, D-50. Reference systems 1, 2 and 5 put
    heating and/or cooling in BOTH a zone terminal (PTAC / four- or two-pipe
    fan coil) and a make-up-air secondary system, so the sentences bind. The
    builder realizes them through Sizing:Zone dedicated-outdoor-air accounting
    with a neutral supply-air strategy: the terminal's design load excludes the
    ventilation air, and the combined pair still meets the design-day peak
    because both are sized on the same design day. Systems 3, 4 and 6 mix
    outdoor air into the supply stream instead of feeding it to the zone
    separately, so EnergyPlus has no equivalent accounting for them — declared,
    not silently assumed."""
    prefix = resolve(code).article('reference_subsection')
    article = f'{prefix}.9.(3); {prefix}.10.(7)'
    accounted = sum(1 for z in zones if z.sizingZone().accountforDedicatedOutdoorAirSystem())
    if accounted > 0:
        audit.decision('rules', 'terminal/secondary capacity split accounted at zone sizing',
                       target=','.join(z.nameString() for z in zones),
                       inputs={'zones': accounted, 'reference_system': reference_system,
                               'strategy': 'NeutralSupplyAir'},
                       value='terminal sized on the space load alone; the make-up-air unit carries the '
                             'ventilation load at system level',
                       article=article, ruling='D-50')
        return
    if reference_system not in (3, 4, 6, 'hp'):
        return

    audit.info('rules', f'system {reference_system} mixes outdoor air into the supply stream, so the '
                        'terminal/secondary split is approximated by ordinary mixed-air zone sizing '
                        '(baseboards take the residual space load the air system does not meet)',
               target=','.join(z.nameString() for z in zones),
               inputs={'zones': len(zones), 'reference_system': reference_system},
               article=article, ruling='D-50')


#: D-91 scope: the constant-volume rooftop terminals Systems 3 and 4 build.
_CONSTANT_VOLUME_TERMINALS = ('OS_AirTerminal_SingleDuct_ConstantVolume_NoReheat',
                              'OS_AirTerminal_SingleDuct_Uncontrolled')


def _visibly_zero_capacity(component):
    """True only when a component's capacity is KNOWN and is zero.

    Unknown is not zero. An autosized component has no capacity before sizing,
    and treating that as zero would silently drop AHJ-15 on the ordinary
    unsized path — under-disclosing a question, which is the direction that
    hides things. So an unreadable capacity counts as present.
    """
    baseboard = component.to_ZoneHVACBaseboardConvectiveElectric()
    if baseboard.is_initialized():
        value = baseboard.get().nominalCapacity()
        return bool(value.is_initialized()) and float(value.get()) <= 0.0
    water = component.to_ZoneHVACBaseboardConvectiveWater()
    if water.is_initialized():
        coil = water.get().heatingCoil().to_CoilHeatingWaterBaseboard()
        if coil.is_initialized():
            value = coil.get().heatingDesignCapacity()
            return bool(value.is_initialized()) and float(value.get()) <= 0.0
    return False


def _dispatch_ahj(priority_prescribed, ordered, zeroed):
    """AHJ-15's narrowing, applied where the dispatch order is chosen.

    Sol's `126` narrowed it to the case where Article 9.(5)(b) does NOT already
    prescribe the proposed priority — where it does, the priority is carried
    over rather than chosen by us, and there is nothing to refer. `127` adds
    that a zero-capacity component is not a second competing path.

    The (5)(b) fact is CARRIED IN from the selection rather than rediscovered
    here: this function knows the final topology but not the proposed group's
    energy types, and rebuilding that knowledge would be the duplicated
    predicate D-100 exists to remove.
    """
    if priority_prescribed:
        return None
    if not [zone for zone in ordered if zone not in set(zeroed)]:
        return None
    return 'AHJ-15'


def _apply_zone_dispatch(zones, reference_system, code, audit,
                         priority_prescribed=False):
    """D-91 — zone equipment dispatch for one-unit-per-block Systems 3 and 4.

    Legacy creation order puts the baseboard first in `SequentialLoad`, so it
    answers the zone load predicted before the supply air arrives, and the
    always-on constant-volume rooftop then delivers outdoor-air-cooled air with
    little load left to meet: the corpus 01 reference missed its heating
    setpoint for ~800 occupied hours. 8.4.4.9.(3) (2025: 8.4.5.9.(3)) sets
    installed capacities, not an operating order, and 8.4.2.10.(2) requires
    limited capacities to be represented — so the order is adjudicated here:
    the rooftop terminal is offered the full load first in both orders and the
    baseboard, the more controllable device, serves the residual.

    Everything is set explicitly — scheme, both priorities and all four
    sequential fractions — because a proposed `UniformLoad` scheme or other
    fractions survive the clone and the equipment teardown. Only a zone with its
    own System 3/4 loop and exactly one constant-volume terminal and one
    baseboard as its conditioning equipment is in scope. A zone exhaust fan does
    not condition the zone and teardown deliberately keeps it (a kitchen hood
    selects System 4), so it is ignored in that test and ends up after the
    terminal and baseboard. Shared units (D-28 grouping), the heat-pump
    reference, System 6 and zones with any other conditioning equipment are left
    untouched."""
    if reference_system not in (3, 4):
        return
    ordered, zeroed = [], []
    for zone in zones:
        loop = zone.airLoopHVAC()
        if not loop.is_initialized() or len(loop.get().thermalZones()) != 1:
            continue
        equipment = [e for e in zone.equipmentInHeatingOrder()
                     if not e.to_FanZoneExhaust().is_initialized()]
        terminals = [e for e in equipment
                     if e.iddObjectType().valueName() in _CONSTANT_VOLUME_TERMINALS]
        baseboards = [e for e in equipment
                      if e.to_ZoneHVACBaseboardConvectiveWater().is_initialized()
                      or e.to_ZoneHVACBaseboardConvectiveElectric().is_initialized()]
        if len(equipment) != 2 or len(terminals) != 1 or len(baseboards) != 1:
            continue
        terminal, baseboard = terminals[0], baseboards[0]
        # AHJ-15 needs BOTH to be able to serve overlapping demand, so a
        # component whose capacity is visibly ZERO excludes the zone — it is
        # not a second path competing for the load (Sol, `127`).
        if _visibly_zero_capacity(baseboard):
            zeroed.append(zone.nameString())
        zone.setLoadDistributionScheme('SequentialLoad')
        zone.setHeatingPriority(terminal, 1)
        zone.setCoolingPriority(terminal, 1)
        zone.setHeatingPriority(baseboard, 2)
        zone.setCoolingPriority(baseboard, 2)
        for component in (terminal, baseboard):
            zone.setSequentialHeatingFraction(component, 1.0)
            zone.setSequentialCoolingFraction(component, 1.0)
        ordered.append(zone.nameString())
    if not ordered:
        return

    prefix = resolve(code).article('reference_subsection')
    audit.decision('rules', 'zone dispatch: the rooftop air terminal runs before the baseboard',
                   target=','.join(ordered),
                   inputs={'zones': len(ordered), 'reference_system': reference_system,
                           'load_distribution': 'SequentialLoad',
                           'air_terminal_priority': 1, 'baseboard_priority': 2,
                           'sequential_fractions': 1.0},
                   value='the rooftop unit is offered the full zone load and the baseboard serves '
                         'the residual; heating energy moves from the baseboards and hot-water plant '
                         'to the rooftop coil — accepted, because the article sets installed '
                         'capacities, not annual shares',
                   article=f'{prefix}.9.(3); 8.4.2.10.(2)', ruling='D-91',
                   ahj=_dispatch_ahj(priority_prescribed, ordered, zeroed))


def _apply_zone_fan_rules(zones, reference_system, rules_data, audit):
    """T10 (audit 2026-07-25): 8.4.4.18.(3) fan spec (640 Pa / 40% combined)
    covers HVAC systems 1-5 — including their ZONE-equipment supply fans
    (fan coils, PTAC/PTHP OnOff fans), which previously kept SDK defaults."""
    if reference_system == 6:
        return

    spec = (rules_data.get('fans') or {}).get('systems_1_3_4_5') or {}
    pressure = spec['supply_pa']
    eff = spec['supply_efficiency']
    touched = 0
    for zone in zones:
        for eq in zone.equipment():
            for opt_ in (eq.to_ZoneHVACFourPipeFanCoil(),
                         eq.to_ZoneHVACPackagedTerminalAirConditioner(),
                         eq.to_ZoneHVACPackagedTerminalHeatPump()):
                if opt_.empty():
                    continue

                fan = opt_.get().supplyAirFan()
                for f in (fan.to_FanOnOff(), fan.to_FanConstantVolume(),
                          fan.to_FanVariableVolume()):
                    if f.empty():
                        continue

                    f.get().setPressureRise(pressure)
                    f.get().setFanTotalEfficiency(eff)
                    touched += 1
    if touched == 0:
        return

    audit.decision('build', 'zone-equipment supply fans set to the systems 1-5 spec',
                   inputs={'fans': touched, 'pressure_pa': pressure, 'total_efficiency': eff},
                   value=f'{touched} zone fan(s) at {pressure} Pa / {ruby_round(eff * 100)}%',
                   article=spec['article'], ruling='D-22')


def _record_fan_coil_dispatch(fan_coils, reference_system, ruleset, audit):
    """System 2/5 zone dispatch: the make-up-air terminal before the fan coil.

    The ORDER is set by the builder (`BaseSystem.terminal_first`, D-111); this
    WITNESSES it on the zones actually built and records the choice, because
    it is the same question AHJ-15 refers for System 3/4 — Sentence 9.(3) sets
    terminal and secondary-system CAPACITIES, not an annual dispatch sequence —
    and AHJ-15 says a different topology must not silently inherit its
    predicate. So it carries its own referral, AHJ-26.

    Narrowed to zones where a make-up-air terminal and a fan coil BOTH serve
    the zone; a fan coil with no make-up-air terminal beside it chose nothing.
    A zone built in any other order is a builder regression, not a choice, so
    it raises rather than being recorded as if it had been made.
    """
    zones, wrong = [], []
    for fan_coil in fan_coils:
        zone_opt = fan_coil.thermalZone()
        if not zone_opt.is_initialized():
            continue
        zone = zone_opt.get()
        order = [e for e in zone.equipmentInHeatingOrder()
                 if not e.to_FanZoneExhaust().is_initialized()]
        terminals = [e for e in order
                     if e.iddObjectType().valueName() in _CONSTANT_VOLUME_TERMINALS]
        if not terminals:
            continue
        if order.index(terminals[0]) > order.index(fan_coil):
            wrong.append(zone.nameString())
            continue
        zones.append(zone.nameString())
    if wrong:
        raise RuntimeError(
            f"reference System {reference_system}: the fan coil precedes the "
            f"make-up-air terminal in {sorted(wrong)} — D-111 builds them terminal first")
    if not zones:
        return

    prefix = _subsection(ruleset)
    audit.decision('rules', 'zone dispatch: the make-up-air terminal runs before the fan coil',
                   target=','.join(sorted(zones)),
                   inputs={'zones': len(zones), 'reference_system': reference_system,
                           'load_distribution': 'SequentialLoad',
                           'air_terminal_priority': 1, 'fan_coil_priority': 2,
                           'sequential_fractions': 1.0},
                   value='the make-up-air unit\'s air is offered to the zone first and the fan '
                         'coil trims the residual, so ventilation air the zone cannot refuse is '
                         'corrected rather than left below setpoint',
                   article=f'{prefix}.9.(3); 8.4.2.10.(2)', ruling='D-111', ahj='AHJ-26')


def _apply_reference_fan_coil_sizing(fan_coils, reference_system, ruleset, audit):
    """Keep EnergyPlus water-coil sizing on each operating mode's airflow."""
    if not fan_coils:
        raise RuntimeError(
            f"reference System {reference_system} built no fan coils to size"
        )
    for fan_coil in fan_coils:
        _simulation_translation.mark_fan_coil_for_mode_specific_sizing(fan_coil)

    prefix = _subsection(ruleset)
    audit.decision(
        'build',
        'reference fan-coil water coils use mode-specific design airflow',
        target=','.join(sorted(fc.nameString() for fc in fan_coils)),
        inputs={
            'fan_coils': len(fan_coils),
            'reference_system': reference_system,
            'sizing_specification': 'DesignSpecification:ZoneHVAC:Sizing',
        },
        value=(
            'cooling-coil UA uses cooling design airflow and heating-coil '
            'sizing uses heating design airflow while unit flow remains the '
            'larger mode'
        ),
        article=(
            f'Table {prefix}.7.-B; {prefix}.8.(1); {prefix}.8.(2)'
        ),
        ruling='D-106',
    )


def apply_economizer_thresholds(model, audit=None, code=None):
    """Post-sizing 5.2.2.7 economizer threshold check.

    :param model: sized reference openstudio.model.Model (modified in place)
    :param audit: AuditLog or None (a new one is created if None)
    :param code: retained for the public facade; the Part 5 trigger citation
        has the same identifier in both supported editions
    :return: AuditLog — the audit carrying every keep/strip decision
    """
    from btap.audit import AuditLog

    audit = audit if audit is not None else AuditLog()
    for air_loop in sorted_by_name(model.getAirLoopHVACs()):
        oa = air_loop.airLoopHVACOutdoorAirSystem()
        if oa.empty():
            continue

        ctrl = oa.get().getControllerOutdoorAir()
        if ctrl.getEconomizerControlType() == 'NoEconomizer':
            continue

        supply = (optional_flow(air_loop.designSupplyAirFlowRate())
                  or optional_flow(air_loop.autosizedDesignSupplyAirFlowRate()))
        # coils.supply_components descends into AirLoopHVACUnitarySystem containers:
        # a staged reference system's DX capacity lives on the TOP stage inside the
        # unitary, invisible to a plain supplyComponents scan.
        components = _coils.supply_components(air_loop)
        cooling_w = 0.0
        for c in components:
            single = c.to_CoilCoolingDXSingleSpeed()
            if not single.empty():
                cooling_w += (optional_flow(single.get().ratedTotalCoolingCapacity())
                              or optional_flow(single.get().autosizedRatedTotalCoolingCapacity())
                              or 0.0)
                continue
            staged = c.to_CoilCoolingDXMultiSpeed()
            if staged.empty():
                continue

            stages = staged.get().stages()
            top = stages[-1] if len(stages) else None
            if top is None:
                continue

            cooling_w += (optional_flow(top.grossRatedTotalCoolingCapacity())
                          or optional_flow(top.autosizedGrossRatedTotalCoolingCapacity())
                          or 0.0)
        chw = any(c.to_CoilCoolingWater().is_initialized() for c in components)
        if supply is None:
            audit.warn('rules', f'{air_loop.nameString()}: supply flow not sized — 5.2.2.7 economizer trigger '
                                'not evaluated (economizer retained)',
                       article='5.2.2.7.(1)', ruling='D-22')
            continue
        # chilled-water systems (sys 2/5/6) are large by construction; the kW
        # branch is only decidable for DX. Trigger: >1500 L/s or >20 kW.
        triggered = (supply * 1000.0 > 1500.0 or cooling_w > 20_000.0
                     or (chw and supply * 1000.0 > 1500.0))
        if triggered:
            audit.decision('rules', 'economizer retained (5.2.2.7 trigger met)',
                           target=air_loop.nameString(),
                           inputs={'supply_l_s': ruby_round(supply * 1000, 0),
                                   'cooling_kw': ruby_round(cooling_w / 1000.0, 1)},
                           value=ctrl.getEconomizerControlType(),
                           article='5.2.2.7.(1)', ruling='D-22')
        else:
            ctrl.setEconomizerControlType('NoEconomizer')
            audit.decision('rules', 'economizer REMOVED — below the 5.2.2.7 trigger (<=1500 L/s and <=20 kW)',
                           target=air_loop.nameString(),
                           inputs={'supply_l_s': ruby_round(supply * 1000, 0),
                                   'cooling_kw': ruby_round(cooling_w / 1000.0, 1)},
                           value='NoEconomizer', article='5.2.2.7.(1)', ruling='D-22')
    return audit


_UUID_RE = re.compile(r'\{[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{27}\}')


def _purge_orphaned_ems(model, audit):
    """D-16: proposed-model EMS artifacts (optimum-start programs etc.) whose
    referenced objects were removed with the proposed HVAC would reach
    EnergyPlus as unresolvable {UUID} tokens and FATAL the reference sizing
    run (found by the archetype breadth sweep: legacy sys_4 archetypes).
    Programs with dangling handle references are removed along with their
    calling managers; actuators whose targets are gone likewise. Every
    removal is audited — the reference's controls come from the reference
    ruleset, never from proposed EMS overrides."""
    def dangling(text):
        return any(model.getModelObject(openstudio.toUUID(u)).empty()
                   for u in _UUID_RE.findall(str(text)))

    removed = []
    for prog in list(model.getEnergyManagementSystemPrograms()):
        if not any(dangling(ln) for ln in prog.lines()):
            continue

        removed.append(f'program {prog.nameString()}')
        for mgr in list(model.getEnergyManagementSystemProgramCallingManagers()):
            for i, p in enumerate(mgr.programs()):
                if p.handle() == prog.handle():
                    mgr.eraseProgram(i)
            if len(mgr.programs()):
                continue

            removed.append(f'calling manager {mgr.nameString()}')
            mgr.remove()
        prog.remove()
    for act in list(model.getEnergyManagementSystemActuators()):
        if not act.actuatedComponent().empty():
            continue

        removed.append(f'actuator {act.nameString()}')
        act.remove()
    if not removed:
        return

    ellipsis = ' …' if len(removed) > 6 else ''
    audit.warn('build', 'proposed EMS artifacts with DANGLING references removed from the reference '
                        f"({len(removed)}): {'; '.join(removed[:6])}{ellipsis} — "
                        'reference controls come from the reference ruleset, not proposed EMS overrides',
               article='8.4.4.1.', ruling='D-16')


def _purge_orphaned_vrf(model, audit):
    """A proposed VRF outdoor unit whose terminals left with the proposed HVAC.

    replace_system removes the zone terminals, but the outdoor unit is neither
    zone equipment nor on a loop, so it stays behind serving nothing. That
    leftover is not harmless: the classic VRF object carries no
    heating/cooling-only field of its own, so the terminals were also the only
    evidence of its Table 5.2.12.1.-I class, and a condenser serving no zones
    reaches EnergyPlus as dead input. The reference has no VRF system — say so
    and remove it, rather than leaving the efficiency pass to reason about a
    unit that serves nothing (D-85).
    """
    orphans = [unit for unit in sorted_by_name(model.getAirConditionerVariableRefrigerantFlows())
               if not unit.terminals()]
    for unit in orphans:
        audit.info('build', 'proposed VRF outdoor unit serves no reference zone — removed',
                   target=unit.nameString(), inputs={'terminals': 0},
                   article='Table 5.2.12.1.-I', ruling='D-85')
        unit.remove()
    return orphans


def _apply_unitary_operating_schedule(loop_, chosen):
    """A staged system's fan lives INSIDE its AirLoopHVACUnitarySystem, where the
    loop's availability schedule does not reach it — the unitary carries its own.
    Left at the always-on default, a staged reference fan runs 8760 h no matter
    what 8.4.3.2.(1) says the system's hours are: measured at 2.7x the proposed's
    fan energy on the Warehouse, against 0.98x for the same building before
    staging. So the unitary inherits the SAME schedule the loop just got. (Only
    the availability: the fan OPERATING MODE stays continuous, as a
    constant-volume system's does, and EnergyPlus rejects a mode schedule
    containing zeros for that field outright.)"""
    for comp in loop_.supplyComponents():
        unitary = comp.to_AirLoopHVACUnitarySystem()
        if unitary.empty():
            continue

        unitary.get().setAvailabilitySchedule(chosen)


def _proposed_operating_schedule(loop_):
    """The proposed loop's OPERATING schedule (8.4.3.2.(1)), or None.

    An evap loop that runs only on a zone cooling call (#422) carries an
    EMS-driven availability schedule. That schedule is a control signal, not
    an operating schedule, and teardown deletes it with the evap loop, so
    reading it would leave the reference holding a dangling handle. Its
    operating schedule is the one `set_operating_schedule` gave it, if any."""
    if _evap_cooler.has_cooling_call_control(loop_):
        return _evap_cooler.operating_schedule(loop_)
    return loop_.availabilitySchedule()


def _apply_operating_schedules(air_loops, proposed_availability, audit):
    """D-14: reference air systems inherit the proposed's operating schedule
    (8.4.3.2.(1) — operating schedules identical in both buildings). One
    schedule among the loop's zones -> applied; none (proposed had no air
    system there, e.g. baseboards) -> builder default retained with an info
    note; several -> the schedule serving the most zones wins, with a loud
    warning. Schedules survive replace_system (removing a loop never deletes
    shared schedules)."""
    for loop_ in air_loops:
        schedules = [proposed_availability[z.nameString()] for z in loop_.thermalZones()
                     if proposed_availability.get(z.nameString()) is not None]
        if not schedules:
            # T5: harmless with Always On, correct once scheduled
            loop_.setNightCycleControlType('CycleOnAny')
            audit.info('build', 'no proposed air-system operating schedule to inherit — builder default retained',
                       target=loop_.nameString(), article='8.4.3.2.(1)', ruling='D-14')
            continue
        tally: dict = {}
        for s in schedules:
            tally.setdefault(s.nameString(), []).append(s)
        chosen = max(tally.items(), key=lambda kv: len(kv[1]))[1][0]
        loop_.setAvailabilitySchedule(chosen)
        # T5 (audit 2026-07-25, legacy parity): night-cycle pickup during the
        # off-schedule hours, and the motorized-OA-damper behaviour — minimum
        # OA follows the operating schedule so the reference does not
        # ventilate 24/7 through a scheduled-off system.
        loop_.setNightCycleControlType('CycleOnAny')
        oa = loop_.airLoopHVACOutdoorAirSystem()
        if oa.is_initialized():
            oa.get().getControllerOutdoorAir().setMinimumOutdoorAirSchedule(chosen)
        _apply_unitary_operating_schedule(loop_, chosen)
        if len(tally) > 1:
            audit.warn('build', f'zones carried {len(tally)} DIFFERENT proposed operating schedules — '
                                f"'{chosen.nameString()}' (most zones) applied to the whole reference loop",
                       target=loop_.nameString(), article='8.4.3.2.(1)', ruling='D-14')
        else:
            audit.decision('build', 'reference system operates on the proposed operating schedule',
                           target=loop_.nameString(), inputs={'schedule': chosen.nameString()},
                           value=chosen.nameString(), article='8.4.3.2.(1)', ruling='D-14')


def _emit_article_coverage(rules_data, audit):
    """Completeness accounting: every article of the reference subsection is written
    to the audit with its handling status and how many decisions cited it this run —
    unimplemented or partially-implemented articles surface as warnings, so a missed
    requirement is visible in every log rather than discovered by review."""
    emit_coverage(rules_data['article_coverage'], audit)


def _clear_proposed_part_load_classes(reference, audit):
    """D-89 forbids proposed-to-reference class propagation: the ONLY class
    the reference carries is the one its own selection elects (purchased
    heating -> modulating). A boiler cloned from the proposed may arrive
    tagged — by a user, a tool, or a previous reference pass — and the
    efficiency pass gives a present tag precedence over the row, so every
    incoming tag is removed here, before any reference system is built."""
    cleared = []
    # Every object the efficiency pass resolves a class for: boilers and
    # both gas heating coil types (single- and multi-stage). A new consumer
    # in efficiency.py must be added here too — the propagation test asserts
    # the two lists agree.
    consumers = (list(reference.getBoilerHotWaters())
                 + list(reference.getCoilHeatingGass())
                 + list(reference.getCoilHeatingGasMultiStages()))
    for component in consumers:
        props = component.additionalProperties()
        feature = props.getFeatureAsString(BOILER_PART_LOAD_CLASS_FEATURE)
        if feature.is_initialized() and feature.get():
            cleared.append(f"{component.nameString()}={feature.get()}")
            props.resetFeature(BOILER_PART_LOAD_CLASS_FEATURE)
    if cleared:
        audit.info('build', 'proposed part-load class tags not carried into the reference',
                   target=','.join(c.split('=')[0] for c in cleared),
                   inputs={'cleared': cleared}, ruling='D-89')


def _clear_proposed_capacity_ownership(reference, audit):
    """D-90: plant capacity ownership is re-derived from the REFERENCE's own
    sizing. A boiler, chiller or tower cloned from the input model may carry the
    ownership features of an efficiency pass it already went through; a stale
    'autosized' basis would make the reference stage from another run's sizing
    and a stale base name would rename it, so every incoming feature is removed
    before any reference system is built."""
    from btap.codes.necb.hvac import efficiency as _efficiency

    cleared = []
    for component in (list(reference.getBoilerHotWaters())
                      + list(reference.getChillerElectricEIRs())
                      + list(reference.getCoolingTowerSingleSpeeds())
                      + list(reference.getPumpConstantSpeeds())):
        props = component.additionalProperties()
        present = [f for f in _efficiency.OWNERSHIP_FEATURES if props.hasFeature(f)]
        for feature in present:
            props.resetFeature(feature)
        if present:
            cleared.append(component.nameString())
    if cleared:
        audit.info('build', 'plant capacity ownership carried in with the model not used in the '
                            "reference — re-derived from the reference's own sizing",
                   target=','.join(cleared), inputs={'components': len(cleared)}, ruling='D-90')


def _clone_model(model):
    clone = model.clone()
    return clone.to_Model() if hasattr(clone, 'to_Model') else clone


def _building_info(model, overrides, audit, ruleset):
    """Building info defaults derived from the model, overridable by the caller."""
    # DERIVED LAZILY. The model is the source of truth for its own storey
    # count, and asking it now raises when it cannot say — so a caller who has
    # already supplied the count must not be made to answer for the model's
    # silence. Computing first and overriding second would fail the very runs
    # the override exists for.
    zone_space_types = _zone_space_types(
        model, ruleset,
        adjacency=bool((overrides or {}).get('ancillary_spaces')))
    info = {'zone_space_types': zone_space_types}
    if overrides:
        info.update(overrides)
    if info.get('storeys') is None:
        info['storeys'] = _costing_geometry.above_ground_storeys(model)
    audit.info('characterize', 'building info for selection',
               inputs={'storeys': info['storeys'],
                       'typed_zones': sum(
                           1 for records in info['zone_space_types'].values()
                           if any(record.get('space_type') for record in records))})
    return info


def _zone_space_types(model, ruleset, adjacency=False):
    """Return every floor-area space's exact NECB catalog identity and area.

    With ``adjacency``, each record also lists the spaces that share a matched
    interior surface with it: the Table -A Note (1) vicinity evidence a
    Note (2) declaration is checked against.
    """
    from btap.codes.necb import loads

    edition = ruleset.edition
    selection = ruleset.rules('hvac')['selection']
    catalog = {
        (row['building_type'], row['space_type']): row
        for row in loads.table(edition, 'space_types')
    }
    out = {}
    for zone in sorted_by_name(model.getThermalZones()):
        records = []
        for space in sorted_by_name(zone.spaces()):
            if not space.partofTotalFloorArea():
                continue
            space_type = opt(space.spaceType())
            building_type = (opt(space_type.standardsBuildingType())
                             if space_type is not None else None)
            standards_space_type = (opt(space_type.standardsSpaceType())
                                    if space_type is not None else None)
            catalog_record = catalog.get((building_type, standards_space_type))
            catalog_alias = None
            alias = _configured_zone_type_alias(selection, standards_space_type)
            if catalog_record is None and alias:
                building_type = alias['building_type']
                standards_space_type = alias['space_type']
                catalog_record = catalog.get((building_type, standards_space_type))
                catalog_alias = opt(space_type.standardsSpaceType())
            records.append({
                'space': space.nameString(),
                'building_type': building_type,
                'space_type': standards_space_type,
                'catalog_alias': catalog_alias,
                'catalog_category': (
                    catalog_record['necb_hvac_system_selection_type']
                    if catalog_record else None),
                'floor_area_m2': float(space.floorArea()),
            })
            if adjacency:
                records[-1]['adjacent_spaces'] = _adjacent_space_names(space)
        out[zone.nameString()] = records
    return out


def _adjacent_space_names(space):
    """Names of the other spaces sharing a matched surface with ``space``."""
    names = set()
    for surface in space.surfaces():
        other = opt(surface.adjacentSurface())
        other_space = opt(other.space()) if other is not None else None
        if other_space is not None and other_space.handle() != space.handle():
            names.add(other_space.nameString())
    return sorted(names)


def _apply_economizers(model, air_loops, reference_system, code, rules_data, audit):
    """8.4.4.12 (2025: 8.4.5.12): reference cooling-with-outside-air. Table -12
    routes systems 1/3/4/6 and all heat-pump systems to 5.2.2.8 (air economizer:
    up to 100% outdoor air, differential reversion) and systems 2/5 to 5.2.2.9
    (WATER-side economizer, built since D-56)."""
    prefix = resolve(code).article('reference_subsection')
    if reference_system in (2, 5):
        _apply_water_economizer(model, reference_system, code, rules_data, audit)
        return
    # D-20 records the current System 1 omission as an implementation choice,
    # not an established Code exception. An economizer cannot increase OA on
    # the all-outdoor-air makeup system, and its winter signal would lock out
    # required energy recovery, but the unconditional exception remains held.
    if reference_system == 1:
        audit.warn(
            'build',
            'System 1 economizer OMITTED as an unestablished implementation '
            'choice — the all-outdoor-air system cannot increase OA and an '
            'economizer signal would lock out required energy recovery',
            article=f'{prefix}.12.',
            ruling='D-20')
        return

    for air_loop in _array(air_loops):
        oa_system = air_loop.airLoopHVACOutdoorAirSystem()
        if oa_system.empty():
            continue

        has_cooling = any(re.search(r'Coil_Cooling|CoilSystem_Cooling',
                                    component.iddObjectType().valueName())
                          for component in _coils.supply_components(air_loop))
        if not has_cooling:
            continue

        controller = oa_system.get().getControllerOutdoorAir()
        controller.setEconomizerControlType('DifferentialEnthalpy')
        audit.decision('build',
                       'air economizer applied (5.2.2.8: up to 100% outdoor air, differential-enthalpy reversion)',
                       target=air_loop.nameString(),
                       article='5.2.2.8.(1)', ruling='D-20')


def _array(x):
    """Ruby Array(): Array(nil) == [], Array(x) == [x]."""
    if x is None:
        return []
    return list(x) if isinstance(x, (list, tuple)) else [x]


# ============ 5.2.2.9 water-side economizer, reference systems 2/5 (D-56) ============
#
# Table -12 sends reference systems 2 and 5 — the fan-coil systems, whose Table
# 8.4.4.7.-B row prescribes a WATER-COOLED water chiller — to 5.2.2.9 rather than
# to the air economizer of 5.2.2.8. 5.2.2.9 has two sentences, and WHICH ONE binds
# follows from the heat-rejection equipment:
#
#   (1) chilling the distribution fluid by direct or indirect EVAPORATION ->
#       capable of 100% of the cooling load at outdoor WET-BULB <= 7 C;
#   (2) chilling it by SENSIBLE heat transfer -> at outdoor DRY-BULB <= 10 C.
#
# The reference plant rejects heat through a CoolingTowerSingleSpeed, which is an
# evaporative device, so the economizer chills the chilled water by INDIRECT
# evaporation and sentence (1) governs. Sentence (2) would bind a dry-cooler
# arrangement, which the reference never builds — declared, not silently ignored.
#
# Realized as a plate heat exchanger between the condenser loop (source) and the
# chilled-water loop (load), plus the tower setpoint reset WITHOUT WHICH the
# economizer is inert: the builder pins the condenser loop at its 29 C design exit
# temperature, and a tower held at 29 C can never deliver water colder than the
# chilled-water return.

def _apply_constant_speed_condenser_pumps(reference, existing_loops, tower_rule, audit):
    """D-141: 8.4.4.11.(4) (2025: 8.4.5.11.(4)) — the reference's tower pumping
    system is modeled as constant-speed operation. Every cooling-tower loop this
    assignment BUILT (not one retained with a copied proposed system) has its
    variable-speed supply pump replaced by a constant-speed one carrying the same
    hydraulic statement; the post-sizing pass then states its flow from (5).

    Measured on determination-07 (#440): the variable pump with no minimum let
    the economizer starve the condenser loop to a trickle that the tower's free
    convection froze, 32,222 exchanger iteration warnings per year."""
    from btap.codes.necb.hvac import efficiency as _necb_efficiency

    spec = tower_rule.get('pumping')
    if spec is None:
        return
    for plant in sorted_by_name(reference.getPlantLoops()):
        if (str(plant.handle()) in existing_loops
                or plant.sizingPlant().loopType() != 'Condenser'
                or not plant.supplyComponents(openstudio.model.CoolingTowerSingleSpeed.iddObjectType())):
            continue
        inlet = plant.supplyInletNode().handle()
        for component in plant.supplyComponents(openstudio.model.PumpVariableSpeed.iddObjectType()):
            variable = opt(component.to_PumpVariableSpeed())
            if variable is None:
                continue
            source = variable.inletModelObject()
            if not (source.is_initialized() and source.get().handle() == inlet):
                continue
            pump = openstudio.model.PumpConstantSpeed(reference)
            pump.setRatedPumpHead(variable.ratedPumpHead())
            pump.setMotorEfficiency(variable.motorEfficiency())
            pump.setFractionofMotorInefficienciestoFluidStream(
                variable.fractionofMotorInefficienciestoFluidStream())
            pump.setDesignPowerSizingMethod(variable.designPowerSizingMethod())
            pump.setDesignElectricPowerPerUnitFlowRate(variable.designElectricPowerPerUnitFlowRate())
            pump.setDesignShaftPowerPerUnitFlowRatePerUnitHead(
                variable.designShaftPowerPerUnitFlowRatePerUnitHead())
            pump.setPumpControlType('Intermittent')
            replaced = variable.nameString()
            variable.remove()
            pump.addToNode(plant.supplyInletNode())
            pump.setName(f'{plant.nameString()} Constant Speed Pump')
            pump.additionalProperties().setFeature(
                _necb_efficiency.REFERENCE_CONDENSER_PUMP_FEATURE, 'constant_speed')
            audit.decision('build', 'reference condenser pump modeled as constant-speed operation',
                           target=pump.nameString(),
                           inputs={'loop': plant.nameString(), 'replaced': replaced,
                                   'pump_type': 'PumpConstantSpeed', 'control': 'Intermittent'},
                           value='constant speed; flow stated from the tower capacity after sizing',
                           article=spec['constant_speed_article'], ruling='D-141')
            break


def _apply_tower_fan_cycling(reference, existing_loops, tower_rule, audit):
    """D-142: 8.4.4.11.(6) (2025: 8.4.5.11.(6)) — each reference tower cell's
    fan cycles to hold 29 C leaving water. Every cooling-tower loop this
    assignment BUILT gets FanCycling capacity control stated rather than
    inherited from the SDK default, and its supply-outlet setpoint is checked
    against 29 C. A loop retained with a copied proposed system keeps its own
    control. On a loop that carries the D-56 water-side economizer the setpoint
    later drops to the chilled-water setpoint while the plant economizes, and
    only then (`_reset_condenser_setpoint`)."""
    spec = tower_rule.get('fan_control')
    if spec is None:
        return
    for plant in sorted_by_name(reference.getPlantLoops()):
        if str(plant.handle()) in existing_loops or plant.sizingPlant().loopType() != 'Condenser':
            continue
        towers = [opt(c.to_CoolingTowerSingleSpeed()) for c in plant.supplyComponents(
            openstudio.model.CoolingTowerSingleSpeed.iddObjectType())]
        towers = [t for t in towers if t is not None]
        if not towers:
            continue
        held = _scheduled_setpoint_c(plant.supplyOutletNode())
        for tower in towers:
            tower.setCapacityControl(spec['capacity_control'])
        if held is None or abs(held - spec['outlet_water_c']) > 1e-6:
            audit.warn('build', f"reference cooling-tower loop does NOT hold {spec['outlet_water_c']:g} C "
                                'leaving water: its supply-outlet setpoint is not a constant at that value',
                       target=plant.nameString(),
                       inputs={'setpoint_c': held, 'required_c': spec['outlet_water_c']},
                       article=spec['article'], ruling='D-142')
            continue
        audit.decision('build', 'reference cooling-tower fan cycles to hold 29 C leaving water',
                       target=plant.nameString(),
                       inputs={'towers': [t.nameString() for t in towers],
                               'capacity_control': spec['capacity_control'],
                               'outlet_water_c': held},
                       value=f"{spec['capacity_control']} at {held:g} C",
                       article=spec['article'], ruling='D-142')


def _scheduled_setpoint_c(node):
    """The constant value a node's single scheduled setpoint manager holds, or None."""
    managers = list(node.setpointManagers())
    if len(managers) != 1:
        return None
    scheduled = opt(managers[0].to_SetpointManagerScheduled())
    if scheduled is None:
        return None
    schedule = scheduled.schedule()
    constant = opt(schedule.to_ScheduleConstant())
    if constant is not None:
        return constant.value()
    ruleset = opt(schedule.to_ScheduleRuleset())
    if ruleset is None or len(ruleset.scheduleRules()):
        return None
    values = set(ruleset.defaultDaySchedule().values())
    return values.pop() if len(values) == 1 else None


def _apply_water_economizer(model, reference_system, code, rules_data, audit):
    prefix = resolve(code).article('reference_subsection')
    article = f'{prefix}.12. (Table -12 -> 5.2.2.9)'
    spec = rules_data['water_economizer']
    loops = _chilled_water_loops(model)
    if not loops:
        audit.warn('build', f'reference system {reference_system} routes to the 5.2.2.9 water economizer but the '
                            'reference has NO chilled-water loop with a chiller — no economizer built',
                   article=article, ruling='D-56')
        return

    for chw in loops:
        _build_water_economizer(chw, reference_system, spec, article, prefix, audit)


def _chilled_water_loops(model):
    return [plant_loop for plant_loop in model.getPlantLoops()
            if len(plant_loop.supplyComponents(
                openstudio.model.ChillerElectricEIR.iddObjectType()))]


def _condenser_loop_for(chw):
    """The condenser loop is the one the chilled-water loop's water-cooled chillers
    reject into (their secondary plant loop)."""
    for c in chw.supplyComponents(openstudio.model.ChillerElectricEIR.iddObjectType()):
        secondary = c.to_ChillerElectricEIR().get().secondaryPlantLoop()
        if secondary.is_initialized():
            return secondary.get()
    return None


def _build_water_economizer(chw, reference_system, spec, article, prefix, audit):
    if len(chw.supplyComponents(openstudio.model.HeatExchangerFluidToFluid.iddObjectType())):
        audit.info('build', 'water-side economizer already present on this chilled-water loop — plant shared with '
                            'another reference system group', target=chw.nameString(),
                   article=article, ruling='D-56')
        return
    cw = _condenser_loop_for(chw)
    if cw is None:
        audit.warn('build', f'reference system {reference_system} routes to the 5.2.2.9 water economizer, but this '
                            'chilled-water loop rejects heat with NO condenser loop (air-cooled or purchased '
                            'cooling) — there is no evaporatively-cooled fluid to economize with, so none is built',
                   target=chw.nameString(), article=article, ruling='D-56')
        return

    hx = openstudio.model.HeatExchangerFluidToFluid(chw.model())
    hx.setName('Water-Side Economizer HX')
    hx.setHeatExchangeModelType(spec['heat_exchanger_model_type'])
    hx.setHeatTransferMeteringEndUseType(spec['metering_end_use'])
    # Capability, not a guess: sizing factor 1.0 on autosized UA and both design
    # flows sizes the exchanger to the loop's FULL design cooling load, which is
    # what "capable of ... 100% of the cooling load" asks for. Never hard-sized
    # (L-23) — the reference sizing run and the D-43 capacity iteration still govern.
    hx.autosizeHeatExchangerUFactorTimesAreaValue()
    hx.autosizeLoopSupplySideDesignFlowRate()
    hx.autosizeLoopDemandSideDesignFlowRate()
    hx.setSizingFactor(spec['sizing_factor'])
    hx.setControlType(spec['control_type'])
    # INTEGRATED, not parallel (#378): in series after the chilled-water pump,
    # so the exchanger precools the whole return and the chillers trim the
    # rest. On a parallel branch EnergyPlus credits the exchanger with its
    # design flow, starves the load-dispatched chillers, and leaves demand
    # unmet whenever the exchanger can carry only part of the load.
    pump = _supply_inlet_pump(chw)
    outlet = _node(pump.outletModelObject()) if pump is not None else None
    placed = hx.addToNode(outlet if outlet is not None else chw.supplyInletNode())
    if not (placed and cw.addDemandBranchForComponent(hx)):
        hx.remove()
        audit.warn('build', 'the SDK REFUSED the water-side economizer topology on this plant — no economizer built',
                   target=chw.nameString(), article=article, ruling='D-56')
        return

    setpoint_c = chw.sizingPlant().designLoopExitTemperature()
    openstudio.model.SetpointManagerScheduled(
        chw.model(), _schedules.constant_ruleset(chw.model(), 'WSE HX Setpoint', setpoint_c)
    ).addToNode(hx.supplyOutletModelObject().get().to_Node().get())

    chillers = _dispatch_chillers_on_setpoint(chw, setpoint_c)
    _disable_tower_free_convection(cw, spec, article, audit)
    reset, reset_schedule = _reset_condenser_setpoint(cw, spec, audit, setpoint_c, prefix)
    _gate_water_economizer(hx, chw, cw, reset, reset_schedule)
    audit.decision('build', 'water-side economizer built (5.2.2.9: indirect evaporation, capable of 100% of the '
                            'cooling load at outdoor wet-bulb 7 C or lower)',
                   target=chw.nameString(),
                   inputs={'reference_system': reference_system, 'source_loop': cw.nameString(),
                           'control': spec['control_type'], 'setpoint_c': setpoint_c,
                           'sizing_factor': spec['sizing_factor'],
                           'capability_wet_bulb_c': spec['capability_wet_bulb_c'],
                           'condenser_setpoint_reset': reset,
                           'arrangement': 'integrated: in series after the chilled-water pump',
                           'chillers_on_component_setpoint': chillers,
                           'availability': 'chilled-water demand, and the tower can make water colder '
                                           'than the chilled-water return (previous timestep); while '
                                           'economizing the condenser setpoint drops to the '
                                           'chilled-water setpoint'},
                   value='HeatExchangerFluidToFluid between the condenser and chilled-water loops, sized for '
                         'the full design cooling load, upstream of the chillers',
                   article=article, ruling='D-56')
    audit.info('build', 'the 5.2.2.9.(2) sensible-transfer criterion (outdoor dry-bulb 10 C or lower) does not '
                        'apply: the reference rejects heat through an evaporative cooling tower, so the '
                        'economizer chills the distribution fluid by indirect evaporation and sentence (1) binds',
               target=chw.nameString(),
               inputs={'capability_dry_bulb_c': spec['capability_dry_bulb_c']},
               article=article, ruling='D-56')


def _disable_tower_free_convection(cw, spec, article, audit):
    """D-141: no free-convection regime on the economizer loop's tower. While
    economizing the condenser setpoint drops to the chilled-water setpoint, and
    with the fan off the tower's free convection kept cooling a low-flow loop
    below freezing ("water too cold", tower outlet below its minimum, the
    exchanger's demand-side iteration failing). Measured on determination-07
    (#440): with this and the constant-speed (5) pump the 34,976 recurring
    warnings fall to the 27 of the input boilerplate, free cooling unchanged.

    Stamped here and applied by the post-sizing pass: the OpenStudio 3.11
    translator writes the DESIGN UA as Autosize only while the free-convection
    UA is itself autosized, so a hard 0 before sizing leaves the design UA
    blank and EnergyPlus refuses the tower."""
    from btap.codes.necb.hvac import efficiency as _necb_efficiency

    if not spec.get('tower_free_convection_off'):
        return
    for component in sorted_by_name(cw.supplyComponents(openstudio.model.CoolingTowerSingleSpeed.iddObjectType())):
        tower = opt(component.to_CoolingTowerSingleSpeed())
        if tower is None:
            continue
        tower.additionalProperties().setFeature(_necb_efficiency.NO_FREE_CONVECTION_FEATURE, True)
        audit.decision('build', 'economizer condenser loop tower: free-convection regime off',
                       target=tower.nameString(),
                       inputs={'loop': cw.nameString(),
                               'free_convection_air_flow_m3_s': 0.0,
                               'free_convection_ua_w_k': 0.0},
                       value='fan off means no heat rejection; applied after each sizing run',
                       article=article, ruling='D-56 D-141')


def _node(model_object):
    """The Node an optional ModelObject holds, or None."""
    found = opt(model_object)
    return opt(found.to_Node()) if found is not None else None


def _supply_inlet_pump(chw):
    """The pump on the chilled-water loop's supply inlet branch, if any."""
    inlet = chw.supplyInletNode().handle()
    for kind in (openstudio.model.PumpVariableSpeed, openstudio.model.PumpConstantSpeed):
        for component in chw.supplyComponents(kind.iddObjectType()):
            pump = opt(component.to_StraightComponent())
            if pump is None:
                continue
            source = pump.inletModelObject()
            if source.is_initialized() and source.get().handle() == inlet:
                return pump
    return None


def _dispatch_chillers_on_setpoint(chw, setpoint_c):
    """Give every chiller its own outlet setpoint so OpenStudio's default
    operation puts it on component-setpoint dispatch. With the exchanger
    upstream, a chiller dispatched by load range is still handed the loop load
    net of the exchanger's design-flow credit and is starved; a chiller that
    tracks its own leaving setpoint trims whatever the exchanger leaves (#378)."""
    names = []
    schedule = _schedules.constant_ruleset(chw.model(), 'WSE Chiller Setpoint', setpoint_c)
    for component in sorted_by_name(chw.supplyComponents(openstudio.model.ChillerElectricEIR.iddObjectType())):
        chiller = opt(component.to_ChillerElectricEIR())
        node = _node(chiller.supplyOutletModelObject()) if chiller is not None else None
        if node is None:
            continue
        for manager in list(node.setpointManagers()):
            manager.remove()
        openstudio.model.SetpointManagerScheduled(chw.model(), schedule).addToNode(node)
        names.append(chiller.nameString())
    return names


def _gate_water_economizer(hx, chw, cw, reset, reset_schedule):
    """Once per timestep, decide whether the plant is economizing and set both
    the exchanger's availability and the condenser setpoint from that.

    The plant economizes when the chilled-water loop had a cooling demand in
    the previous timestep AND the tower can make water colder than the
    chilled-water return: either the outdoor wet bulb plus the tower's design
    approach is below the return, or the condenser supply already is.
    Evaluated here rather than inside the plant iteration because an exchanger
    that is merely available requests a trial condenser flow on every first
    HVAC iteration (EnergyPlus issue 4959); in series that trial perturbs loop
    flow after the air-side coils are solved, and a coil then reported less
    heat to the water than its node flow and temperatures carried, about
    9 MWh a year the chillers had to remove (#378).

    While economizing, the condenser setpoint drops to the chilled-water
    setpoint so the tower makes the coldest water that buys free cooling.
    Otherwise it is the condenser design exit temperature, 29 C, which the
    tower holds by fan cycling as 8.4.x.11.(6) requires (D-142). The demand
    term matters: tested on the condenser temperature alone, the gate latched
    on, because a loop held at 7 C stays colder than the return, and the tower
    fan held 7 C through 5,392 hours of no load a year on determination-07
    (#443). The setpoint is a scheduled value the program writes: a node
    setpoint written by EMS is overwritten by any setpoint manager on the node
    on the next HVAC iteration."""
    model = hx.model()
    em = openstudio.model
    schedule = em.ScheduleConstant(model)
    schedule.setName('WSE Availability')
    schedule.setValue(1.0)
    hx.setAvailabilitySchedule(schedule)
    condenser = em.EnergyManagementSystemSensor(model, 'Plant Supply Side Outlet Temperature')
    condenser.setName('BTAP_NECB_WSE_Condenser_Supply_T')
    condenser.setKeyName(cw.nameString())
    chilled = em.EnergyManagementSystemSensor(model, 'Plant Supply Side Inlet Temperature')
    chilled.setName('BTAP_NECB_WSE_Chilled_Return_T')
    chilled.setKeyName(chw.nameString())
    outdoor = em.EnergyManagementSystemSensor(model, _RESET_REFERENCE_VARIABLES[reset['reference']])
    outdoor.setName('BTAP_NECB_WSE_Outdoor_T')
    outdoor.setKeyName('Environment')
    demand = em.EnergyManagementSystemSensor(model, 'Plant Supply Side Cooling Demand Rate')
    demand.setName('BTAP_NECB_WSE_Chilled_Demand')
    demand.setKeyName(chw.nameString())
    available = em.EnergyManagementSystemActuator(schedule, 'Schedule:Constant', 'Schedule Value')
    available.setName('BTAP_NECB_WSE_Available')
    setpoint = em.EnergyManagementSystemActuator(reset_schedule, 'Schedule:Constant', 'Schedule Value')
    setpoint.setName('BTAP_NECB_WSE_Condenser_Setpoint')
    program = em.EnergyManagementSystemProgram(model)
    program.setName('BTAP_NECB_WSE_Gate')
    can_economize = (f"(({outdoor.nameString()} + {reset['approach_k']:.12g} < {chilled.nameString()}) "
                     f'|| ({condenser.nameString()} < {chilled.nameString()}))')
    program.setLines([
        f'IF {can_economize} && ({demand.nameString()} > 0)',
        f'SET {available.nameString()} = 1',
        f"SET {setpoint.nameString()} = {reset['while_economizing_c']:.12g}",
        'ELSE',
        f'SET {available.nameString()} = 0',
        f"SET {setpoint.nameString()} = {reset['otherwise_c']:.12g}",
        'ENDIF',
    ])
    manager = em.EnergyManagementSystemProgramCallingManager(model)
    manager.setName('BTAP_NECB_WSE_Gate_Manager')
    manager.setCallingPoint('BeginTimestepBeforePredictor')
    manager.addProgram(program)


_RESET_REFERENCE_VARIABLES = {
    'OutdoorAirWetBulb': 'Site Outdoor Air Wetbulb Temperature',
    'OutdoorAirDryBulb': 'Site Outdoor Air Drybulb Temperature',
}


def _reset_condenser_setpoint(cw, spec, audit, minimum, prefix):
    """Without this the economizer cannot operate at all: a tower held at the
    condenser loop's 29 C design exit temperature never makes water colder than
    the chilled-water return. The setpoint stays at 29 C, held by fan cycling
    as 8.4.x.11.(6) requires, except while the plant economizes, when it drops
    to the chilled-water setpoint so the tower makes the coldest water that
    buys free cooling. That exception is the only hours 5.2.2.9.(1) and
    sentence (6) cannot both hold (D-142, AHJ-34). The outdoor WET BULB plus
    the tower's design approach, the quantity an evaporative tower tracks,
    predicts when the tower can beat the return.

    The setpoint manager follows a constant schedule that the economizer gate
    rewrites every timestep (see _gate_water_economizer); the schedule starts
    at the maximum."""
    maximum = cw.sizingPlant().designLoopExitTemperature()
    # designApproachTemperature is an OptionalDouble — unwrap, never pass it through.
    approach = None
    for t in cw.supplyComponents(openstudio.model.CoolingTowerSingleSpeed.iddObjectType()):
        value = optional_flow(t.to_CoolingTowerSingleSpeed().get().designApproachTemperature())
        if value is not None:
            approach = value
            break
    if approach is None:
        approach = spec['condenser_reset_fallback_approach_k']
    for manager in list(cw.supplyOutletNode().setpointManagers()):
        manager.remove()
    schedule = openstudio.model.ScheduleConstant(cw.model())
    schedule.setName('WSE Condenser Setpoint')
    schedule.setValue(maximum)
    manager = openstudio.model.SetpointManagerScheduled(cw.model(), schedule)
    manager.setName(f'{cw.nameString()} Economizer Reset')
    manager.addToNode(cw.supplyOutletNode())
    reset = {'reference': spec['condenser_reset_reference'], 'approach_k': approach,
             'while_economizing_c': minimum, 'otherwise_c': maximum,
             'economizes_when': 'chilled-water demand, and the outdoor wet bulb plus the approach or '
                                'the condenser supply is colder than the chilled-water return'}
    audit.decision('build', 'condenser loop setpoint: the tower holds its 29 C design exit temperature by fan '
                            'cycling, and drops to the chilled-water setpoint only while the plant economizes',
                   target=cw.nameString(), inputs=reset,
                   value=f'{maximum} C by fan cycling; {minimum} C while economizing',
                   article=f'5.2.2.9.(1); {prefix}.11.(6)', ruling='D-56 D-142', ahj='AHJ-34')
    return reset, schedule


# ==================== Table 8.4.4.7.-B note (1): humidification (D-55) ====================
#
# "Where present, humidification systems in the reference building shall use the
# same energy source as the corresponding humidification system in the proposed
# building." Humidification was previously COUNTED before the teardown and merely
# warned about — which warned even about humidifiers that go on to survive
# untouched on 'copy_proposed' loops, and let the ones on replaced loops be
# destroyed as a side effect of `air_loop.remove` rather than deliberately.
#
# Now: capture per thermal block before the teardown, rebuild on the serving
# reference loop afterwards, on the same energy source, WITH a control that
# actually operates it. An uncontrolled humidifier is silently inert in
# EnergyPlus, so a rebuild without a working setpoint would be worse than the
# warning it replaces.

def _humidifier_kind(component):
    """HumidifierSteamGas is Humidifier:Steam:Gas, which EnergyPlus burns as natural
    gas (the object carries no fuel-type field); HumidifierSteamElectric is
    resistance steam. Those are the only two humidifier classes the SDK offers on
    an air loop, so the energy source is always determinable for an attributable
    humidifier — the undeterminable case is one we cannot attribute to a block."""
    if hasattr(component, 'to_HumidifierSteamGas') and component.to_HumidifierSteamGas().is_initialized():
        return 'gas'
    if (hasattr(component, 'to_HumidifierSteamElectric')
            and component.to_HumidifierSteamElectric().is_initialized()):
        return 'electric'

    return None


def _air_loop_humidifier(air_loop):
    for component in _coils.supply_components(air_loop):
        if _humidifier_kind(component):
            return component
    return None


def _capture_humidification(reference, audit, table='Table 8.4.4.7.-B'):
    """Record, per zone, the humidification of the proposed loop serving it, plus the
    material needed to rebuild a working control: the proposed's own scheduled
    minimum-humidity setpoint, if it used one. (A ZoneControlHumidistat lives on the
    THERMAL ZONE, which the teardown does not touch, so it needs no capture.)"""
    captured = {}
    attributed = []
    for air_loop in sorted_by_name(reference.getAirLoopHVACs()):
        component = _air_loop_humidifier(air_loop)
        if component is None:
            continue

        attributed.append(str(component.handle()))
        record = {'kind': _humidifier_kind(component), 'air_loop': air_loop.nameString(),
                  'name': component.nameString(),
                  'scheduled_setpoint': _scheduled_humidity_setpoint(air_loop)}
        for zone in air_loop.thermalZones():
            captured[zone.nameString()] = record
        audit.info('build', 'proposed humidification recorded for the reference rebuild',
                   target=air_loop.nameString(),
                   inputs={'energy_source': _humidifier_energy_source(record['kind']),
                           'zones': len(air_loop.thermalZones()),
                           'scheduled_setpoint': record['scheduled_setpoint'] is not None},
                   value=component.nameString(),
                   article=f'{table} Note (1)', ruling='D-55')

    orphans = [h for h in (list(reference.getHumidifierSteamElectrics())
                           + list(reference.getHumidifierSteamGass()))
               if str(h.handle()) not in attributed]
    if orphans:
        names = ', '.join(sorted(h.nameString() for h in orphans))
        audit.warn('build', f'{len(orphans)} proposed humidifier(s) sit on NO air loop serving a thermal block '
                            f'({names}) — the reference humidification they '
                            'correspond to CANNOT be determined and is not rebuilt',
                   article=f'{table} Note (1)', ruling='D-55')
    return captured


def _humidifier_energy_source(kind):
    return 'NaturalGas' if kind == 'gas' else 'Electricity'


def _scheduled_humidity_setpoint(air_loop):
    """A scheduled minimum-humidity-ratio setpoint on the proposed loop is the only
    humidity control that does NOT survive the teardown (it lives on a loop node);
    keep the SCHEDULE so the rebuilt control uses the proposed's own setpoint."""
    for spm in air_loop.model().getSetpointManagerScheduleds():
        if (spm.controlVariable() == 'MinimumHumidityRatio'
                and spm.setpointNode().is_initialized()
                and spm.setpointNode().get().airLoopHVAC().is_initialized()
                and spm.setpointNode().get().airLoopHVAC().get().handle() == air_loop.handle()):
            return spm.schedule()
    return None


def _rebuild_humidification(reference, captured, rules_data, code, audit):
    """Rebuild humidification on the reference loops, after they exist."""
    if not captured:
        return

    spec = rules_data['humidification']
    prefix = resolve(code).article('reference_subsection')
    table = f'Table {prefix}.7.-B'
    article = f'{table} Note (1)'
    served = []
    for air_loop in sorted_by_name(reference.getAirLoopHVACs()):
        records = [captured[zone.nameString()] for zone in air_loop.thermalZones()
                   if captured.get(zone.nameString()) is not None]
        if not records:
            continue

        for name in [r['air_loop'] for r in records]:
            if name not in served:
                served.append(name)
        if _air_loop_humidifier(air_loop):
            # NO AHJ-12 here, deliberately. The reference kept the proposed
            # loop, so its identity independently settles whether
            # humidification is present and no choice was made — Sol's `127`
            # excludes exactly that case. A missing citation looks identical to
            # a forgotten one, which is the risk site-owned applicability
            # trades for removing a duplicated predicate, so the reason sits
            # here rather than only in the register.
            audit.info('build', 'proposed humidification retained on this reference loop — the loop was not replaced',
                       target=air_loop.nameString(), article=article, ruling='D-55')
            continue
        _build_reference_humidifier(air_loop, records, spec, article, audit)

    missed = [n for n in _uniq([r['air_loop'] for r in captured.values()]) if n not in served]
    if not missed:
        return

    # TARGETED. Fable's `131` F10: this passed no `target=`, so the condition
    # reached the report as ('AHJ-12', None) and its approval line carried no
    # "Applies to" — the loop names existed only inside the action text, where
    # the resolver cannot and must not read them.
    audit.warn('build', f"the proposed humidification on {', '.join(sorted(missed))} has NO reference loop to carry "
                        'it — the thermal blocks it served are unconditioned or zonally served in the reference, '
                        'so it is not rebuilt',
               target=','.join(sorted(missed)),
               article=article, ruling='D-55', ahj='AHJ-12')


def _build_reference_humidifier(air_loop, records, spec, article, audit):
    kind = _elect_humidifier_kind(air_loop, records, article, audit)
    source = _humidifier_energy_source(kind)
    humidifier = (openstudio.model.HumidifierSteamGas(air_loop.model()) if kind == 'gas'
                  else openstudio.model.HumidifierSteamElectric(air_loop.model()))
    humidifier.setName(f'{air_loop.nameString()} {source} Steam Humidifier')
    # Never hard-size reference equipment (L-23): capacity follows the sizing run.
    if spec['autosize']:
        humidifier.autosizeRatedCapacity()
    if spec['autosize'] and hasattr(humidifier, 'autosizeRatedPower'):
        humidifier.autosizeRatedPower()
    if not humidifier.addToNode(air_loop.supplyOutletNode()):
        humidifier.remove()
        audit.warn('build', 'the SDK REFUSED the reference humidifier on this supply path — humidification is NOT '
                            'rebuilt on this loop', target=air_loop.nameString(),
                   article=article, ruling='D-55', ahj='AHJ-12')
        return

    control = _attach_humidity_control(air_loop, humidifier, records, spec)
    if control is None:
        humidifier.remove()
        audit.warn('build', 'the proposed humidification on this thermal block has NO determinable humidity '
                            'control (no zone humidistat survives and the proposed used no scheduled minimum-humidity '
                            'setpoint) — an uncontrolled humidifier is INERT, so none is rebuilt',
                   target=air_loop.nameString(), article=article,
                   ruling='D-55', ahj='AHJ-12')
        return

    audit.decision('build', 'reference humidification rebuilt on the proposed energy source',
                   target=air_loop.nameString(),
                   inputs={'energy_source': source,
                           'proposed_systems': _uniq([r['air_loop'] for r in records]),
                           'control': control, 'capacity': 'autosized'},
                   value=humidifier.nameString(), article=article,
                   ruling='D-55', ahj='AHJ-12')


def _elect_humidifier_kind(air_loop, records, article, audit):
    """Note (1) binds the SOURCE; where a reference system merges blocks whose proposed
    humidifiers disagree, the majority source is taken and the divergence is shouted."""
    votes: dict = {}
    for r in records:
        votes[r['kind']] = votes.get(r['kind'], 0) + 1
    elected = max(votes.items(),
                  key=lambda kv: (kv[1], 1 if kv[0] == 'gas' else 0))[0]
    if len(votes) == 1:
        return elected

    sources = ', '.join(sorted(_humidifier_energy_source(k) for k in votes))
    audit.warn('build', 'the proposed thermal blocks merged onto this reference system used DIFFERENT '
                        f'humidification energy sources ({sources}) '
                        f'— note (1) is satisfied for the majority source ({_humidifier_energy_source(elected)}) only',
               target=air_loop.nameString(), article=article, ruling='D-55')
    return elected


def _attach_humidity_control(air_loop, humidifier, records, spec):
    """The control has to come from the PROPOSED (8.4.3.2 identity), not be invented:
    either a zone humidistat that survived the teardown on the zone, or the
    proposed loop's own scheduled minimum-humidity setpoint."""
    node = humidifier.outletModelObject().get().to_Node().get()
    zone = next((z for z in sorted_by_name(air_loop.thermalZones())
                 if z.zoneControlHumidistat().is_initialized()), None)
    if zone is not None:
        manager = openstudio.model.SetpointManagerSingleZoneHumidityMinimum(air_loop.model())
        manager.setName(f'{air_loop.nameString()} Min Humidity Setpoint Manager')
        manager.setControlZone(zone)
        manager.addToNode(node)
        return f"{spec['control']} on {zone.nameString()}'s humidistat"

    schedule = next((r['scheduled_setpoint'] for r in records
                     if r['scheduled_setpoint'] is not None), None)
    if schedule is None:
        return None

    manager = openstudio.model.SetpointManagerScheduled(air_loop.model(), schedule)
    manager.setName(f'{air_loop.nameString()} Min Humidity Setpoint Manager')
    manager.setControlVariable('MinimumHumidityRatio')
    manager.addToNode(node)
    return f"{spec['fallback_control']} on the proposed's schedule '{schedule.nameString()}'"


# ==================== 8.4.4.15: demand-controlled ventilation follows the proposed ====
#
# 8.4.4.15.(2) (2025: 8.4.5.15.(2)), D-54 — "where demand control ventilation
# strategies required by Article 5.2.3.4. are implemented in the proposed
# building, the reference building shall be modeled with those same
# strategies". The reference OA controller is rebuilt from scratch
# (build_oa_system) with the package's ZoneSum convention and DCV off, so the
# proposed's strategy has to be copied back onto it.
#
# The strategy is the DCV FLAG plus, where it is itself a demand-control
# method, the system outdoor-air method: CO2-based DCV rides
# IndoorAirQualityProcedure and occupancy-proportional DCV rides the
# ProportionalControl* methods, so copying only the flag would silently
# substitute occupancy-based control for the proposed's strategy. The
# PEAK-rate methods (ZoneSum, Standard 62.1 Ventilation Rate Procedure) are
# NOT copied: those determine the peak ventilation rate, which is sentence
# (1)'s subject, and the reference realizes (1) through the cloned
# DesignSpecification:OutdoorAir under ZoneSum.
DCV_METHODS = ('IndoorAirQualityProcedure', 'IndoorAirQualityProcedureGenericContaminant',
               'IndoorAirQualityProcedureCombined', 'ProportionalControlBasedOnOccupancySchedule',
               'ProportionalControlBasedOnDesignOccupancy', 'ProportionalControlBasedOnDesignOARate')


def _apply_dcv(air_loops, zones, proposed_dcv, code, audit):
    prefix = resolve(code).article('reference_subsection')
    article = f'{prefix}.15.(2)'
    sources = [proposed_dcv[z.nameString()] for z in zones
               if proposed_dcv.get(z.nameString()) is not None]
    enabled = [s for s in sources if s['dcv']]

    for air_loop in _array(air_loops):
        oa_system = air_loop.airLoopHVACOutdoorAirSystem()
        if oa_system.empty():
            continue

        if not enabled:
            audit.info('rules', 'no demand-controlled ventilation on the proposed systems serving these thermal '
                                'blocks — none modeled in the reference',
                       target=air_loop.nameString(),
                       inputs={'proposed_loops': _uniq([s['air_loop'] for s in sources])},
                       article=article, ruling='D-54')
            continue

        methods = _uniq([s['method'] for s in enabled if s['method'] is not None])
        copied = [m for m in methods if m in DCV_METHODS]
        # Down to the primitive (phase 0 of the stock plan): turning DCV
        # on is a modelling act, while WHETHER the reference gets it and
        # which outdoor-air method it inherits are D-54's call and stay
        # here. audit=None deliberately — this site owns the trail, with
        # its article and ruling, and the primitive's own entry would
        # double it and move every frozen baseline.
        mech = _ventilation.set_demand_controlled_ventilation(
            air_loop, enabled=True,
            system_outdoor_air_method=(
                copied[0] if len(copied) == 1 else None))
        audit.decision('rules', 'proposed demand-controlled ventilation strategy copied to the reference system',
                       target=air_loop.nameString(),
                       inputs={'proposed_loops': _uniq([s['air_loop'] for s in enabled]),
                               'proposed_system_outdoor_air_method': methods,
                               'blocks_with_dcv': f'{len(enabled)} of {len(sources)}'},
                       value='demand-controlled ventilation on, system outdoor air method '
                             f'{mech.systemOutdoorAirMethod()}',
                       article=article, ruling='D-54')
        _audit_dcv_caveats(air_loop, mech, sources, enabled, copied, article, audit)


def _audit_dcv_caveats(air_loop, mech, sources, enabled, copied, article, audit):
    """Everything about the copy that a reader must not have to infer: a partly-DCV
    merged system, an ambiguous set of demand-control methods, and a CO2-based
    strategy whose contaminant balance did not survive into the reference."""
    if len(enabled) < len(sources):
        audit.warn('rules', f'only {len(enabled)} of {len(sources)} proposed thermal blocks served by this '
                            'reference system carry demand-controlled ventilation — the reference system is a '
                            'single controller, so the strategy is applied to ALL of its blocks',
                   target=air_loop.nameString(), article=article, ruling='D-54')
    if len(copied) > 1:
        audit.warn('rules', f"the proposed thermal blocks use DIFFERENT demand-control methods ({', '.join(copied)}) "
                            f'— the reference keeps {mech.systemOutdoorAirMethod()} and the other strategies are '
                            'NOT reproduced',
                   target=air_loop.nameString(), article=article, ruling='D-54')
    if not mech.systemOutdoorAirMethod().startswith('IndoorAirQualityProcedure'):
        return

    # getZoneAirContaminantBalance CREATES the unique object when absent — probe
    # the optional accessor so a diagnostic never mutates the reference model.
    balance = mech.model().getOptionalZoneAirContaminantBalance()
    if balance.is_initialized() and balance.get().carbonDioxideConcentration():
        return

    audit.warn('rules', 'CO2-based demand-controlled ventilation copied, but the reference model has NO carbon '
                        'dioxide concentration balance — the strategy will NOT operate in EnergyPlus',
               target=air_loop.nameString(), article=article, ruling='D-54')


# ==================== 8.4.4.18: reference fan specifications ====================
# 8.4.4.18.(3): systems 1/3/4/5 -> supply fan 640 Pa @ 40% combined efficiency, no
# return fan. 8.4.4.18.(4): system 6 -> supply 1000 Pa @ 55%, return 250 Pa @ 30%.

def _apply_fan_rules(air_loops, reference_system, rules_data, audit):
    fans = rules_data['fans']
    spec = fans['system_6'] if reference_system == 6 else fans['systems_1_3_4_5']
    for air_loop in _array(air_loops):
        for comp in _coils.supply_components(air_loop):
            fan = comp.to_FanConstantVolume().get() if comp.to_FanConstantVolume().is_initialized() else None
            if fan is None:
                fan = (comp.to_FanVariableVolume().get()
                       if comp.to_FanVariableVolume().is_initialized() else None)
            if fan is None:
                continue

            is_return = re.search(r'return', fan.nameString(), re.IGNORECASE) is not None
            pa = spec.get('return_pa') if is_return else spec['supply_pa']
            eff = spec.get('return_efficiency') if is_return else spec['supply_efficiency']
            if pa is None:
                continue  # sys 1/3/4/5 has no return-fan spec

            fan.setPressureRise(pa)
            _set_fan_total_efficiency(fan, eff)
            audit.decision('rules', f"{'return' if is_return else 'supply'} fan set to reference spec",
                           target=fan.nameString(),
                           value=f'{pa} Pa @ {ruby_round(eff * 100)}% combined fan-motor efficiency',
                           article=spec['article'])


def _apply_system6_supply_air_controls(air_loops, reference_system, rules_data,
                                       subsection, audit):
    """8.4.x.18.(4)(a): System 6 supplies 13 degC "with the supply air
    temperature reset in accordance with Article 5.2.8.9." (D-128).

    5.2.8.9.(1) resets the cool supply of a REHEAT system "to the highest
    temperature that will satisfy the temperature-control zone requiring the
    coolest air": a SetpointManagerWarmest from the design 13 degC up to the
    ceiling the rules carry (22 degC; 5.2.8.9 names none, so the ceiling is a
    BTAP ruling, D-128). A loop whose terminals do not reheat (a System 6
    without heating) is outside 5.2.8.9.(1) and keeps the constant 13 degC.

    Every VAV terminal also controls for outdoor air: its minimum rises from
    the constant fraction to the zone's current outdoor-air requirement whenever
    that is higher. A constant 13 degC deck with a fixed 30% minimum left the
    zones below their required outdoor air at part load and drove the
    System 6 energy recovery to a 2:1 supply/exhaust imbalance (#413)."""
    if reference_system != 6:
        return
    spec = rules_data['fans']['system_6']
    low = spec['supply_air_temp_c']
    high = spec['supply_air_temp_reset_max_c']
    for air_loop in _array(air_loops):
        terminals, reheat = [], []
        for component in sorted_by_name(air_loop.demandComponents()):
            with_coil = component.to_AirTerminalSingleDuctVAVReheat()
            if with_coil.is_initialized():
                terminals.append(with_coil.get())
                reheat.append(with_coil.get())
                continue
            without_coil = component.to_AirTerminalSingleDuctVAVNoReheat()
            if without_coil.is_initialized():
                terminals.append(without_coil.get())
        for terminal in terminals:
            terminal.setControlForOutdoorAir(True)
        if terminals:
            audit.decision('rules', 'System 6 VAV terminals control for outdoor air: each zone\'s '
                                    'minimum flow rises to its current outdoor-air requirement when that '
                                    'exceeds the constant minimum fraction',
                           target=air_loop.nameString(),
                           inputs={'terminals': len(terminals)},
                           article=f'{subsection}.18.(4)(a); 5.2.8.9.(1)',
                           ruling='D-128')
            audit.info('rules', 'System 6 zone outdoor air may fall a few percent short of a zone\'s '
                                'requirement in some hours: a terminal sized to exactly its zone\'s '
                                'outdoor air delivers that flow times the loop\'s outdoor-air fraction, '
                                'while the loop meets the sum of its zones\' requirements',
                       target=air_loop.nameString(),
                       article=f'{subsection}.15.(1); {subsection}.18.(4)(a)',
                       ruling='D-54 D-128')
        if not reheat:
            audit.info('rules', 'System 6 without reheat terminals keeps the constant '
                                f'{ruby_round(low, 1)} degC supply air: 5.2.8.9.(1) resets the '
                                'cool supply of systems that reheat',
                       target=air_loop.nameString(),
                       article=f'{subsection}.18.(4)(a); 5.2.8.9.(1)', ruling='D-128')
            continue
        outlet = air_loop.supplyOutletNode()
        for manager in list(outlet.setpointManagers()):
            if manager.controlVariable() == 'Temperature':
                manager.remove()
        warmest = openstudio.model.SetpointManagerWarmest(air_loop.model())
        warmest.setName(f'{air_loop.nameString()} SAT Warmest Reset')
        warmest.setControlVariable('Temperature')
        warmest.setStrategy('MaximumTemperature')
        warmest.setMinimumSetpointTemperature(low)
        warmest.setMaximumSetpointTemperature(high)
        warmest.addToNode(outlet)
        audit.decision('rules', 'System 6 supply air reset to the warmest temperature that satisfies '
                                'the zone requiring the coolest air',
                       target=air_loop.nameString(),
                       inputs={'minimum_c': low, 'maximum_c': high, 'reheat_terminals': len(reheat)},
                       value=f'{ruby_round(low, 1)}-{ruby_round(high, 1)} degC warmest reset',
                       article=f'{subsection}.18.(4)(a); 5.2.8.9.(1)', ruling='D-128')


def _audit_make_up_air_unit(air_loops, reference_system, subsection, audit):
    """Table 8.4.x.7.-B Note (2), 8.4.x.9.(3), 8.4.x.18.(1) and (3)(a): the
    System 2/5 ventilation unit, D-138. Note (2) asks for one ventilation
    system able to meet the outside-air rates, 8.4.x.9.(3) leaves the zone
    terminal the envelope load, and (3)(a) resets the supply by the block's
    load. The fan-coil builder realises that as a 100% outdoor-air make-up air
    unit sized on the ventilation requirement with a 13-20 degC warmest reset;
    this READS the built loop and reports what it is, so a build that drifted
    back to a mixed unit is a warning rather than a silent claim."""
    if reference_system not in (2, 5):
        return
    article = (f'Table {subsection}.7.-B Note (2); {subsection}.9.(3); '
               f'{subsection}.18.(1); {subsection}.18.(3)')
    for air_loop in _array(air_loops):
        _audit_fan_coil_outdoor_air(air_loop, article, audit)
        sizing = air_loop.sizingSystem()
        oa_system = opt(air_loop.airLoopHVACOutdoorAirSystem())
        fraction = None
        if oa_system is not None:
            schedule = opt(oa_system.getControllerOutdoorAir().minimumFractionofOutdoorAirSchedule())
            constant = opt(schedule.to_ScheduleConstant()) if schedule is not None else None
            fraction = constant.value() if constant is not None else None
        full_outdoor_air = (
            sizing.typeofLoadtoSizeOn() == 'VentilationRequirement'
            and sizing.allOutdoorAirinCooling() and sizing.allOutdoorAirinHeating()
            and fraction is not None and fraction >= 1.0)
        warmest = [opt(m.to_SetpointManagerWarmest())
                   for m in air_loop.supplyOutletNode().setpointManagers()]
        warmest = [m for m in warmest if m is not None]
        if not (full_outdoor_air and warmest):
            audit.warn('rules', 'System 2/5 ventilation unit is NOT the 100% outdoor-air make-up air '
                                'unit with a load reset that D-138 requires',
                       target=air_loop.nameString(),
                       inputs={'sizing_basis': sizing.typeofLoadtoSizeOn(),
                               'full_outdoor_air': bool(full_outdoor_air),
                               'warmest_reset': bool(warmest)},
                       article=article, ruling='D-138')
            continue
        low = warmest[0].minimumSetpointTemperature()
        high = warmest[0].maximumSetpointTemperature()
        audit.decision('rules', 'System 2/5 make-up air unit runs on 100% outdoor air, sized on the '
                                'ventilation requirement, with its supply reset by load',
                       target=air_loop.nameString(),
                       inputs={'sizing_basis': 'VentilationRequirement', 'outdoor_air_fraction': 1.0,
                               'minimum_c': low, 'maximum_c': high},
                       value=f'100% outdoor air; {ruby_round(low, 1)}-{ruby_round(high, 1)} degC '
                             'warmest reset',
                       article=article, ruling='D-138')


def _audit_fan_coil_outdoor_air(air_loop, article, audit):
    """D-139, Table 8.4.x.7.-B Note (2): the make-up air unit is the blocks'
    single ventilation system, so the zone fan coils it serves take no
    outdoor air. READS the built fan coils: one left autosized, or set above
    zero, ventilates its zone a second time and is a warning."""
    fan_coils = [fc for zone in air_loop.thermalZones()
                 for fc in (opt(e.to_ZoneHVACFourPipeFanCoil()) for e in zone.equipment())
                 if fc is not None]
    if not fan_coils:
        return
    ventilating = []
    for fan_coil in fan_coils:
        flow = opt(fan_coil.maximumOutdoorAirFlowRate())
        if flow is None or flow > 0.0:
            ventilating.append(fan_coil.nameString())
    if ventilating:
        audit.warn('rules', 'ZONE FAN COILS TAKE THEIR OWN OUTDOOR AIR beside the System 2/5 '
                            'make-up air unit, ventilating their zones twice',
                   target=air_loop.nameString(),
                   inputs={'fan_coils': len(fan_coils),
                           'fan_coils_with_outdoor_air': sorted(ventilating)},
                   article=article, ruling='D-139')
        return
    audit.decision('rules', 'zone fan coils take no outdoor air: the make-up air unit is the '
                            'single ventilation system',
                   target=air_loop.nameString(),
                   inputs={'fan_coils': len(fan_coils), 'fan_coil_outdoor_air_m3_s': 0.0},
                   value='single ventilation system',
                   article=article, ruling='D-139')


def _set_fan_total_efficiency(fan, efficiency):
    """Down to the primitive (#192), which also retires this guard.

    The `hasattr(fan, 'setFanTotalEfficiency')` test with a
    `setFanEfficiency` fallback assumed some fan class carries only the old
    name. Measured on 3.11, none does: all five scalar fan classes declare
    `setFanTotalEfficiency`, `setFanEfficiency` is documented as "Deprecated,
    forwards to setFanTotalEfficiency", and the sixth class
    (`FanComponentModel`) declares NEITHER — so the fallback was dead for
    every class that could use it and an AttributeError for the one that
    reached it.
    """
    _efficiency.set_fan_efficiency(fan, total_efficiency=efficiency)


def _apply_heat_pump_limits(air_loops, rules_data, audit):
    """8.4.4.13.(2)(d): the reference heat pump shall not operate in heating mode
    below -10 degC."""
    cutoff = rules_data['heat_pump_reference']['heating_cutoff_oat_c']
    for air_loop in _array(air_loops):
        for comp in _coils.supply_components(air_loop):
            staged = comp.to_CoilHeatingDXMultiSpeed()
            if not (comp.to_CoilHeatingDXSingleSpeed().is_initialized() or staged.is_initialized()):
                continue

            coil = staged.get() if staged.is_initialized() else comp.to_CoilHeatingDXSingleSpeed().get()
            coil.setMinimumOutdoorDryBulbTemperatureforCompressorOperation(cutoff)
            audit.decision('rules', 'heat pump heating cutoff set', target=coil.nameString(),
                           value=f'compressor off below {cutoff} degC',
                           article=rules_data['heat_pump_reference']['article'])


_LOOP_HEATING_COILS = ('to_CoilHeatingGas', 'to_CoilHeatingElectric', 'to_CoilHeatingWater')


def _apply_supplemental_heat_setpoint(air_loops, rules_data, subsection, audit):
    """8.4.x.18.(3)(a): Systems 1 to 5 reset supply air to the block's load (D-130).

    A staged reference heat pump is a load-controlled unitary with its
    supplemental heater on the loop downstream, and that heater follows the
    loop outlet's single-zone reheat setpoint. With the setpoint floored at
    13 degC, the heater reheated air the unit had cooled below 13 degC, so
    delivered cooling stopped at 13 degC supply while the coil ran at full
    capacity (#413). The outlet floor now sits below any DX leaving
    temperature, so the heater only ever heats. The economizer's mixed-air
    setpoint is re-pointed at a 13 degC single-zone reheat setpoint on the
    unit's outlet, which keeps its previous target: lowering the shared
    floor instead drew colder outdoor air and RAISED annual gas use."""
    floor = rules_data['fans']['systems_1_3_4_5']['supplemental_heat_setpoint_min_c']
    for air_loop in _array(air_loops):
        components = list(air_loop.supplyComponents())
        position = next((i for i, c in enumerate(components)
                         if opt(c.to_AirLoopHVACUnitarySystem()) is not None), None)
        if position is None or position + 1 >= len(components):
            continue
        unitary = opt(components[position].to_AirLoopHVACUnitarySystem())
        heaters = [c for c in components[position + 1:]
                   if any(getattr(c, cast)().is_initialized() for cast in _LOOP_HEATING_COILS)]
        unit_outlet = opt(components[position + 1].to_Node())
        if unitary.controlType() != 'Load' or not heaters or unit_outlet is None:
            continue
        managers = [opt(m.to_SetpointManagerSingleZoneReheat())
                    for m in air_loop.supplyOutletNode().setpointManagers()]
        managers = [m for m in managers if m is not None]
        if len(managers) != 1:
            continue
        outlet = managers[0]
        previous = outlet.minimumSupplyAirTemperature()
        if previous <= floor:
            continue

        reference = openstudio.model.SetpointManagerSingleZoneReheat(air_loop.model())
        reference.setName(f'{air_loop.nameString()} Economizer Reference SAT')
        control_zone = opt(outlet.controlZone())
        if control_zone is not None:
            reference.setControlZone(control_zone)
        reference.setMinimumSupplyAirTemperature(previous)
        reference.setMaximumSupplyAirTemperature(outlet.maximumSupplyAirTemperature())
        reference.addToNode(unit_outlet)
        oa_system = opt(air_loop.airLoopHVACOutdoorAirSystem())
        mixed = opt(oa_system.mixedAirModelObject()) if oa_system is not None else None
        mixed_node = opt(mixed.to_Node()) if mixed is not None else None
        if mixed_node is not None:
            for manager in list(mixed_node.setpointManagers()):
                if manager.controlVariable() == 'Temperature':
                    manager.remove()
            mixed_air = openstudio.model.SetpointManagerMixedAir(air_loop.model())
            mixed_air.setName(f'{air_loop.nameString()} Mixed Air SAT')
            mixed_air.addToNode(mixed_node)
            mixed_air.setReferenceSetpointNode(unit_outlet)
            openstudio.model.SetpointManagerMixedAir.updateFanInletOutletNodes(air_loop)
        outlet.setMinimumSupplyAirTemperature(floor)
        audit.decision('rules', 'staged heat pump supply air reset to the block load: the loop '
                                'supplemental heater no longer reheats air the unit has cooled',
                       target=air_loop.nameString(),
                       inputs={'supplemental_heaters': [h.nameString() for h in heaters],
                               'previous_minimum_c': previous,
                               'economizer_reference_minimum_c': previous},
                       value=f'supplemental heater setpoint floor {ruby_round(floor, 1)} degC',
                       article=f'{subsection}.18.(3)(a)', ruling='D-130')


def optional_flow(value):
    """Unwrap an SDK optional numeric (flow, capacity, ...) to a value or None.

    :param value: OptionalDouble, numeric or None
    :return: the contained value, or None when uninitialized"""
    if not hasattr(value, 'is_initialized'):
        return value

    return value.get() if value.is_initialized() else None


# ==================== 8.4.4.8: oversizing caps + D-52 (2)(b) ====================
# The builders' GENERIC per-zone sizing factors. These sentinels MUST match
# the zone_heating/zone_cooling_sizing_factor values the sizing blocks in
# data/sizing.json stamp on generic systems (1.3/1.1) and on the HP builds
# (cooling 1.0, required "without oversizing" by 8.4.4.13.(2)(b)) — if
# sizing.json changes, change these WITH it, or the 8.4.4.8 cap below
# silently stops clearing the zone stamps (zone factors override the
# global Sizing:Parameters).
GENERIC_ZONE_HEATING_FACTOR = 1.3
GENERIC_ZONE_COOLING_FACTOR = 1.1
HP_ZONE_COOLING_FACTOR = 1.0


def _apply_oversizing_caps(proposed, reference, rules_data, audit):
    """8.4.4.8: reference oversizing = the lesser of the proposed oversizing and the
    cap (30% heating / 10% cooling), applied via the model-wide sizing factors."""
    caps = rules_data['oversizing']
    sizing = proposed.getSizingParameters()
    heat_prop = sizing.heatingSizingFactor()
    cool_prop = sizing.coolingSizingFactor()
    heat_ref = min(heat_prop, 1.0 + caps['heating_max_fraction'])
    cool_ref = min(cool_prop, 1.0 + caps['cooling_max_fraction'])
    ref_sizing = reference.getSizingParameters()
    ref_sizing.setHeatingSizingFactor(heat_ref)
    ref_sizing.setCoolingSizingFactor(cool_ref)
    # T1 (audit 2026-07-25): zone-level sizing factors OVERRIDE the global
    # Sizing:Parameters in EnergyPlus, so the builders' generic 1.3/1.1 zone
    # stamps silently defeated this cap. Reset the GENERIC zone factors so
    # the capped globals govern; PRESERVE any non-generic factor (the HP
    # zone cooling factor 1.0 required by 8.4.4.13.(2)(b) "without
    # oversizing").
    cleared = 0
    hp_pinned = 0
    for sz in reference.getSizingZones():
        # Ruby guards this block with `rescue StandardError; next` because .get on an
        # empty OptionalDouble raises. The Python wheel raises a SystemError there AND
        # leaves the C-level error indicator set, which then poisons the next unrelated
        # C call — so the empty case is tested, not rescued. Same outcome, same `next`:
        # nothing stamped, nothing to clear.
        heating = opt(sz.zoneHeatingSizingFactor())
        cooling = opt(sz.zoneCoolingSizingFactor())
        if heating is None or cooling is None:
            continue

        if abs(heating - GENERIC_ZONE_HEATING_FACTOR) < 1e-9:
            sz.resetZoneHeatingSizingFactor()
            cleared += 1
        if abs(cooling - GENERIC_ZONE_COOLING_FACTOR) < 1e-9:
            sz.resetZoneCoolingSizingFactor()
            cleared += 1
        elif abs(cooling - HP_ZONE_COOLING_FACTOR) < 1e-9:
            hp_pinned += 1  # the HP builders' deliberate 1.0 — preserved
    audit.decision('rules', 'equipment oversizing capped',
                   inputs={'proposed_heating': heat_prop, 'proposed_cooling': cool_prop,
                           'generic_zone_factors_cleared': cleared},
                   value=f'heating sizing factor {ruby_round(heat_ref, 3)} = min(proposed '
                         f"{ruby_round(heat_prop, 3)}, cap {ruby_round(1.0 + caps['heating_max_fraction'], 2)}); "
                         f'cooling {ruby_round(cool_ref, 3)} = min(proposed {ruby_round(cool_prop, 3)}, cap '
                         f"{ruby_round(1.0 + caps['cooling_max_fraction'], 2)})",
                   article=caps['article'], ruling='D-22')
    if hp_pinned == 0:
        return

    # 8.4.4.13.(2)(b): "the heat pump's cooling capacity shall be set based on
    # the peak cooling load, without oversizing". The HP builders stamp a
    # Sizing:Zone cooling factor of 1.0, which OVERRIDES (does not multiply
    # with) the capped global above — measured on the sized DX coil: identical
    # capacity with the global at 1.10 vs 1.00 (A/B ratio 1.0000), while
    # clearing the zone factor grew it 4.15%, proving the probe's sensitivity.
    audit.decision('rules', 'heat pump cooling sized at the peak cooling load, without oversizing',
                   inputs={'zones_pinned': hp_pinned, 'global_cooling_factor': cool_ref},
                   value='per-zone cooling sizing factor 1.0 overrides the global factor (measured: sized DX '
                         'capacity identical with the global at 1.10 vs 1.00)',
                   article=f"{heat_pump_article_base(rules_data.get('selection') or {})}.(2)(b)", ruling='D-52')


_ARTICLE_NUMBER_RE = re.compile(r'\d+\.\d+\.\d+\.\d+')


def heat_pump_article_base(selection):
    """The heat-pump article is 8.4.4.13 in 2020 and 8.4.5.13 in 2025. BOTH
    rulesets already carry the correct spelling in
    selection.special_rules.heat_pump.article, so derive it rather than
    hardcoding — a 2025 run was citing the 2020 article number to the AHJ.

    Same trade-off as _audit_terminal_secondary_split: the coverage generator
    only scans for a QUOTED literal after `article:`, so a computed article is
    not picked up as a "Cited at" link. The article is declared in the
    article_coverage manifests either way, and citing the wrong number is worse
    than citing fewer times."""
    raw = ((selection.get('special_rules') or {}).get('heat_pump') or {}).get('article')
    match = _ARTICLE_NUMBER_RE.search('' if raw is None else str(raw))
    return match.group(0) if match else '8.4.4.13'


# ==================== 8.4.4.13.(2)(g): the HP auxiliary-fuel election (D-52) ==========
# 8.4.4.13.(2)(g)/(h) — the reference heat pump's terminal/auxiliary heating
# energy type (D-52). The election is ANNUAL-ENERGY-based: among the energy
# types used for terminal or auxiliary heating of the thermal blocks the
# heat pump serves, elect the one with the largest annual energy use —
# PROVIDED the heat pump exceeds the vendored threshold (33%) of the total
# annual space-heating energy use for those blocks. (g)(i) scopes an
# air-source HP to its own blocks; (g)(ii) scopes a water-/ground-source HP
# to the blocks of ALL heat pumps connected to the same water loop. All
# quantities are DELIVERED heat (one consistent basis across fuels).
#
# Returns None — falling back to the structural 8.4.4.9.(4) proxy, audited —
# when there is no annual data (simulate: 'sizing'/'none'), when the blocks
# have no terminal/aux heating at all, or when the 33% proviso fails (the
# sentence then simply does not elect).
#
# (h) forces electricity when the HP is not air-, water- or ground-source.
# Our taxonomy classifies every detected HP as 'air', 'water_loop' or
# 'external' (water/ground), so (h) is only ever AFFIRMATIVELY established
# for a source-less detection — which keeps the proxy instead, with the
# inapplicability recorded, rather than guessing.

def heat_pump_aux_energy_type(group, facts, hp_rules, annual, audit, article_base='8.4.4.13'):
    """:param group: one classify.characterize group (the heat-pump system)
    :param facts: the full classify.characterize output
    :param hp_rules: the ruleset's heat-pump rules block (threshold source), or None
    :param annual: proposed-annual delivered-heat data or None
        ({'loops': {name: {'hp_j':, 'aux': [{'fuel':, 'j':}]}},
          'zones': {name: [{'role':, 'fuel':, 'j':}]}})
    :param audit: AuditLog or None
    :return: str or None — elected reference energy-type variant ('gas', 'electric'),
        or None when sentence (g) does not elect (proxy applies)"""
    # The STRUCTURAL proxy lives in a different article from the one
    # article_base names, so it needs the subsection on its own. Fable's `131`
    # F6: these said '8.4.4.9.(4)' on a 2025 run whose `article=` correctly
    # said 8.4.5.13, and the resolver quotes the action verbatim as the
    # condition detail — so an authority was handed a 2020 number, which in
    # 2025 is the archetype-EUI subsection entirely.
    #
    # This block sat ABOVE the docstring, which made it a leading comment and
    # left `__doc__` None (Fable's `133` G6).
    proxy = '.'.join(article_base.split('.')[:3]) + '.9.(4)'
    audit = audit if audit is not None else NullAudit()
    threshold = (hp_rules or {}).get('aux_energy_type_threshold_fraction') or 0.33
    if annual is None:
        # NO AHJ-2. Sol's `127`: the absence of annual data in a `none` or
        # `sizing` run is a MODE limitation, not a question an authority can
        # settle — (2)(g)'s basis is only live once the comparison is actually
        # made.
        audit.info('selection',
                   'no proposed annual data (simulate: :sizing/:none, or the annual run predates this '
                   f'feature) — the {article_base}.(2)(g) auxiliary-fuel election cannot run; the '
                   f'structural {proxy} proxy elects the fuel instead',
                   target=','.join(group['zones']), article=f'{article_base}.(2)(g)', ruling='D-52')
        return None

    scope_loops, scope_zones, sentence = _election_scope(group, facts, annual)
    hp_j = 0.0
    aux_by_fuel: dict = {}
    for loop_name in scope_loops:
        entry = (annual.get('loops') or {}).get(loop_name) or {}
        hp_j += float(entry.get('hp_j') or 0.0)
        for a in _array(entry.get('aux')):
            aux_by_fuel[a['fuel']] = aux_by_fuel.get(a['fuel'], 0.0) + float(a.get('j') or 0.0)
    for zone_name in scope_zones:
        for e in _array((annual.get('zones') or {}).get(zone_name)):
            if e['role'] == 'hp':
                hp_j += float(e.get('j') or 0.0)
            else:
                aux_by_fuel[e['fuel']] = aux_by_fuel.get(e['fuel'], 0.0) + float(e.get('j') or 0.0)

    total_j = hp_j + sum(aux_by_fuel.values())
    if not aux_by_fuel or total_j <= 0.0:
        # NO AHJ-2 either: with no auxiliary energy there is nothing for the
        # (2)(g) comparison to weigh, so no basis question arises.
        audit.info('selection',
                   'the proposed thermal blocks have no terminal or auxiliary heating energy in the annual '
                   f'run — {article_base}.(2)(g) has nothing to elect; the structural {proxy} '
                   'proxy elects the fuel',
                   target=','.join(group['zones']),
                   inputs={'hp_gj': ruby_round(hp_j / 1e9, 2)},
                   article=f'{article_base}.(2)(g)', ruling='D-52')
        return None

    share = hp_j / total_j
    if share <= threshold:
        audit.decision('selection',
                       f"the heat pump carries {ruby_round(share * 100, 1)}% of the blocks' annual space-heating "
                       f'energy — NOT above the {ruby_round(threshold * 100)}% proviso, so sentence (g) does not '
                       f'elect; the structural {proxy} proxy elects the fuel',
                       target=','.join(group['zones']),
                       inputs={'hp_gj': ruby_round(hp_j / 1e9, 2), 'total_gj': ruby_round(total_j / 1e9, 2),
                               'share': ruby_round(share, 3), 'threshold': threshold, 'sentence': sentence},
                       article=f'{article_base}.(2){sentence}', ruling='D-52',
                       ahj='AHJ-2')
        return None

    elected_fuel, elected_j = max(aux_by_fuel.items(), key=lambda kv: kv[1])
    variant = _energy_type_variant(elected_fuel)
    if variant is None:
        audit.warn('selection',
                   f"the largest terminal/aux energy type is '{elected_fuel}', which maps to NO reference "
                   f'system variant — the structural {proxy} proxy elects the fuel instead',
                   target=','.join(group['zones']),
                   inputs={'by_fuel_gj': {f: ruby_round(j / 1e9, 2) for f, j in aux_by_fuel.items()}},
                   article=f'{article_base}.(2){sentence}', ruling='D-52',
                   # CITES, even though the election could not be carried out.
                   # Fable's `131` F5: by this point BOTH of Sol's `127`
                   # positive conditions have happened — the (2)(g) share
                   # comparison was made and the largest auxiliary type was
                   # elected on the delivered-heat basis AHJ-2 is about. That
                   # the elected fuel then maps to no variant is a mapping
                   # limitation, not a reason the disposition stops applying.
                   # `_energy_type_variant` covers gas|oil|propane|purchased
                   # and electric, so a hydronic coil on a loop with no
                   # recognised fuel ('Unknown') lands here.
                   ahj='AHJ-2')
        return None
    audit.decision('selection',
                   "auxiliary heating energy type ELECTED from the proposed run's simulated period: "
                   f'the terminal/aux energy type with the largest energy use over that period is {elected_fuel} '
                   f"({ruby_round(elected_j / 1e9, 2)} GJ delivered), and the heat pump's "
                   f'{ruby_round(share * 100, 1)}% share exceeds the {ruby_round(threshold * 100)}% proviso '
                   '((h) inapplicable: the source is classified air/water/ground)',
                   target=','.join(group['zones']),
                   inputs={'by_fuel_gj': {f: ruby_round(j / 1e9, 2) for f, j in aux_by_fuel.items()},
                           'hp_gj': ruby_round(hp_j / 1e9, 2), 'share': ruby_round(share, 3),
                           'sentence': sentence, 'scope_loops': scope_loops,
                           'scope_zone_count': len(scope_zones)},
                   value=variant, article=f'{article_base}.(2){sentence}',
                   ruling='D-52', ahj='AHJ-2')
    return variant


def _election_scope(group, facts, annual=None):
    """(g)(i) vs (g)(ii): an 'external'-source (water/ground) heat pump elects over
    the thermal blocks of ALL heat pumps connected to the same source water loop, so
    sibling zone groups sharing a source loop are pulled in.

    A heat-pump HOT-WATER plant serves every block with a terminal on it, so
    (g)(i) elects over all of them together: the annual data names each
    plant's member zones and air loops, and a group on such a plant takes in
    the plant's other members (#244; Fable found five blocks on one plant
    electing separately, which a mixed building turns into a wrong answer)."""
    loops = [group['air_loop']] if group.get('air_loop') is not None else []
    zones = list(group['zones'])
    # To a FIXPOINT: two plants sharing a block pool together, and every block
    # in the connected set gets the same scope whichever one asks and in
    # whatever order the plants are listed (Fable, re-review).
    plants = list(((annual or {}).get('plant_members') or {}).values())
    grown = True
    while grown:
        grown = False
        for members in plants:
            if (set(members['zones']) & set(zones)) or (set(members['loops']) & set(loops)):
                for name in members['loops']:
                    if name not in loops:
                        loops.append(name)
                        grown = True
                for z in members['zones']:
                    if z not in zones:
                        zones.append(z)
                        grown = True
    if ('external' in (group.get('heat_pump_sources') or [])
            and group.get('heat_pump_source_loops')):
        for other in (facts.get('zone_groups') or []):
            if other is group:
                continue
            shared = [x for x in _array(other.get('heat_pump_source_loops'))
                      if x in group['heat_pump_source_loops']]
            if not shared:
                continue

            for name in ([other['air_loop']] if other.get('air_loop') is not None else []):
                if name not in loops:
                    loops.append(name)
            for z in other['zones']:
                if z not in zones:
                    zones.append(z)
        return loops, zones, '(g)(ii)'
    return loops, zones, '(g)(i)'


def _energy_type_variant(fuel):
    """Map an elected proposed energy type onto the reference system-definition
    variant. Purchased heating is represented by a gas-fired boiler (8.4.4.6.(1));
    an unknown type cannot elect (None -> structural proxy)."""
    if re.search(r'gas|oil|propane|purchased', str(fuel), re.IGNORECASE):
        return 'gas'
    if re.search(r'electric', str(fuel), re.IGNORECASE):
        return 'electric'

    return None


def _heating_plant(group, facts):
    """The single hot-water plant serving this group, by fuel-set intersection.

    Intersection finds the plant that carries ANY of the group's heating
    energy types, which is NOT the same as a plant that carries them all:
    samples 16/17/18 have a GAS-ONLY hot-water plant plus electric heating
    elsewhere in the serving group, and they intersect on NaturalGas alone.
    Callers must therefore ask `_plant_is_multi_fuel` before saying anything
    about boilers per energy type (Sol, `113`).
    """
    wanted = {str(f) for f in group.get('heating_energy_types') or ()}
    candidates = [pl for pl in (facts.get('plants') or ())
                  if pl.get('type') == 'hot_water'
                  and wanted & set(pl.get('fuels') or ())]
    return candidates[0] if len(candidates) == 1 else None


def _heating_plant_name(group, facts):
    plant = _heating_plant(group, facts)
    return None if plant is None else plant.get('name')


def _plant_covers_group(plant, group, facts=None):
    """True when ONE plant carries EVERY energy type the serving group uses.

    `len(plant.fuels) > 1` is NOT enough, and Sol built the counter-example
    (`114`): a group of {Electricity, NaturalGas, FuelOilNo2} served by a
    gas+oil plant took the plant-specific branch and reported shares of
    {NaturalGas: 0.6, FuelOilNo2: 0.4} — electricity dropped out of the
    DENOMINATOR entirely. A plant-only allocation may be described as the
    group's allocation only when the plant accounts for the whole group.
    """
    if plant is None:
        return False
    plant_fuels = {str(f) for f in (plant.get('fuels') or ())}
    # The SERVICE SET, per AHJ-5. A water-loop heat-pump group's service set
    # includes its source-loop boiler's fuel, which the terminal hot-water
    # plant does not carry — so this correctly reports NO coverage there and
    # the (6) cardinality condition does not fire for that shape.
    if facts is None:
        group_fuels = {str(f) for f in (group.get('heating_energy_types') or ())}
    else:
        group_fuels, _added = service_set_heating_fuels(group, facts)
    return len(plant_fuels) > 1 and group_fuels <= plant_fuels


def multi_energy_articles(selection, ruleset=None):
    """``(capacity_ratio, single_boiler)`` for the RESOLVED edition.

    8.4.4.9.(5)/(6)(b) in 2020 and 8.4.5.9.(5)/(6)(b) in 2025. A hardcoded
    literal here cited 2020's numbers to the AHJ on every 2025 run (Sol,
    `113`).

    The subsection comes from the manifest's own `reference_subsection`
    registry when a ruleset is in hand, as `_audit_terminal_secondary_split`
    already does. Deriving it from the heat-pump article instead had a SILENT
    2020 fallback: `heat_pump_article_base` returns '8.4.4.13' when that rule
    value is missing or malformed, so a 2025 selection would have cited 2020
    without a word (Fable, `117`). The derivation is kept only as the
    fallback for a caller with no ruleset, and it is the narrower risk of the
    two.
    """
    if ruleset is not None:
        subsection = ruleset.article('reference_subsection')
    else:
        subsection = heat_pump_article_base(selection).rsplit('.', 1)[0]
    return f'{subsection}.9.(5)', f'{subsection}.9.(6)(b)'


def _heating_allocation(group, facts):
    """``(shares, watts_by_fuel)`` for a multi-energy heating group, or None.

    8.4.4.9.(5) ratios the proposed building's heating equipment CAPACITY
    allocation per energy type. `classify` records that allocation on the
    plant it belongs to; this finds the plant serving THIS group by fuel-set
    intersection and returns the shares when every capacity is known.

    Returns None when the allocation cannot be established — an autosized
    plant, no sizing run, or more than one candidate plant. That is the common
    case rather than the edge: every multi-fuel plant in the sample corpus is
    autosized, and a `--simulate none` run never sizes at all. The caller must
    say UNKNOWN rather than guess a fraction (Sol, `110`).
    """
    wanted = {str(f) for f in group.get('heating_energy_types') or ()}
    candidates = [pl for pl in (facts.get('plants') or ())
                  if pl.get('type') == 'hot_water'
                  and wanted & set(pl.get('fuels') or ())]
    if len(candidates) != 1:
        return None
    watts = candidates[0].get('fuel_capacities_w') or {}
    known = {f: w for f, w in watts.items() if w}
    if len(known) < 2 or len(known) != len(watts):
        return None
    total = sum(known.values())
    if total <= 0:
        return None
    return {f: w / total for f, w in known.items()}, known


#: What was ACTUALLY measured, named precisely enough to be checked. My
#: previous wording said the annual result was "unchanged at the legacy gem's
#: 0.5 sizing factor", which is false: it changed by -616.6 kWh. What was
#: unchanged across BOTH experiments is that the secondary boiler never
#: fired. Sol caught the conflation (`114`), and the two statements are not
#: the same claim.
#:
#: Both experiments ran on sample 11's necb2020 reference model (gas-primary)
#: with CWEC2020 Toronto weather. Neither says anything about a 2025 runtime,
#: a different sample, or a cooling plant.
#: The subsection the measurement was taken under. The experiments ran on one
#: edition, so the note travels only to that edition: attaching it elsewhere
#: would present it as verifying a model it never touched (Sol, `114`).
_MEASURED_SUBSECTION = '8.4.4'
_FIXTURE_MEASUREMENT = (
    'MEASURED on sample 11 only, necb2020, gas-primary, annual, on the model '
    'FED TO THE SIZING RUN (both boilers autosized, 64,396 W each) — which is '
    'NOT the model the annual pipeline runs, where the staging pass has '
    'already driven the secondary to ~0 W: '
    '(i) BOILER COUNT at sizingFactor 1.0 — two boilers 158,219.4 kWh vs one '
    'boiler 158,219.4 kWh, identical to 0.1 kWh; (ii) SIZING FACTOR at two '
    'boilers — 1.0 gives 158,219.4 kWh and 0.5 gives 157,602.8 kWh, a CHANGE '
    'of -616.6 kWh (-0.39%). What held in BOTH experiments is that the '
    'secondary boiler never fired, which is NOT the same statement as the '
    'annual kWh being unchanged. These are measurements on that one fixture, '
    'edition and model state, NOT a property of this model.')


def service_set_heating_fuels(group, facts):
    """The energy types a group's HEATING SERVICE SET uses, which is not the
    same as the energy types its own terminal equipment burns.

    AHJ-5, ruled by Sol's `126` against fetched text. A water-loop heat-pump
    group's own `heating_energy_types` carries only the compressor fuel, but
    Division A defines a primary system as equipment converting fuel or
    electricity to heating and distributing it to secondary systems — giving
    boilers as the example — and the Article 13 Appendix note says a water-loop
    heat-pump system's source loop may include an auxiliary heat source, "e.g.
    a boiler". Article 13.(1) routes that case back to Table 7-A and does not
    exclude Article 9. So an active fuel-fired source-loop boiler is a SECOND
    energy type used by the heating service set, and 8.4.x.9.(5) fires.

    In Sol's words: "classifying only the group-local compressor fuel and
    ignoring the source-loop heat is a predicate defect."

    **The 8.4.2.2.(5) exclusion is NOT detected.** A genuinely redundant source
    whose controls operate it only when the primary is not operating may be
    excluded — the mutually-exclusive-controls test AHJ-4 settled — and nothing
    here inspects control schemes. A normal source-loop boiler that runs while
    compressors run does not qualify for that exclusion, so including it is the
    right default; a true standby boiler is OVER-disclosed, and that direction
    is deliberate because it over-reports a question rather than hiding one.
    """
    fuels = {str(f) for f in (group.get('heating_energy_types') or ())}
    loops = {str(n) for n in (group.get('heat_pump_source_loops') or ())}
    if not loops:
        return fuels, set()
    added = set()
    for plant in (facts.get('plants') or ()):
        if str(plant.get('name')) not in loops:
            continue
        for fuel in (plant.get('fuels') or ()):
            text = str(fuel)
            if text and text not in fuels:
                added.add(text)
    return fuels | added, added


def _disclosure_ahj(source_loop_fuels, covers):
    """The register ids this multi-energy disclosure branch owns.

    SITE-OWNED applicability (Sol's `127`): this branch has the selected
    topology, so it declares which dispositions apply rather than letting the
    final collector re-characterize the model to guess. `path.py` previously
    recomputed a `multi_energy_serving_systems` helper for exactly that, which
    was a
    second source of truth beside the branch that already knew.

    * AHJ-1 always — an affected run's single-fuel reference is the
      non-conforming substitution an authority must accept.
    * AHJ-3 only where ONE hydronic plant carries the group's fuels, because
      the (6) cardinality question needs such a plant to exist.
    * AHJ-5 only where the SOURCE LOOP contributed a fuel, as the `ruled`
      explanation of why this group entered scope. It adds no condition.
    """
    ids = ['AHJ-1']
    if source_loop_fuels:
        ids.append('AHJ-5')
    return ' '.join(ids)


def _plant_cardinality_ahj():
    """AHJ-3 alone, because its scope is the PLANT and not the service set.

    It used to ride on the AHJ-1 entry, which forced one dedupe key for two
    different questions: AHJ-1 follows each proposed heating service and
    allocation choice, AHJ-3 follows the hydronic plant cardinality choice, and
    one plant can carry two service sets. Keying the pair by plant collapsed
    the two AHJ-1 records into one (Sol, `143`).
    """
    return 'AHJ-3'


def multi_energy_serving_groups(facts):
    """Serving groups whose PROPOSED heating system uses more than one energy
    type, excluding the purchased-energy route.

    These are exactly the groups 8.4.x.9.(5) governs and this tool does not
    implement: it elects ONE reference energy type, and Sol ruled on fetched
    normative text (`119`) that no single-fuel basis satisfies (5)(a)'s
    capacity ratio. A run containing any of them therefore cannot carry an
    unqualified Code-compliance determination.

    A pure function of `facts`, deliberately: the caller needs this to label
    the verdict, and deriving it by scanning audit prose would couple the
    determination to wording. It is the same predicate
    `_disclose_multi_energy` applies per group.
    """
    out = []
    for group in facts.get('zone_groups') or ():
        fuels, _added = service_set_heating_fuels(group, facts)
        if 'Purchased' in fuels or len(fuels) < 2:
            continue
        out.append(group)
    return out


def _disclose_multi_energy(group, selection, facts, audit, ruleset=None,
                           disclosed=None):
    """8.4.x.9.(5): disclose a multi-energy proposed heating system.

    Called from `_finalize` on EVERY election path. It states what is
    UNRESOLVED and nothing else — four separate corrections from Sol's `113`
    and `114` all came from this entry claiming more than the model supports:

    * a gas-only plant was described as holding one boiler per energy type;
    * a plant covering only part of the group had its fuels reported as the
      group's whole allocation;
    * the ratio was called NOT MET when it is not verified or enforced —
      sample 16's reference does carry electric ASHP heating stages, so
      "the other types carry no reference capacity" was simply false;
    * (6)(b) was cited as a demonstrated departure without any capacity to
      establish which of (6)(b)/(c)/(d) even applies.
    """
    fuels, source_loop_fuels = service_set_heating_fuels(group, facts)
    # 8.4.x.6 is the separate route for THIS group only. The building-wide
    # `facts.purchased_energy.heating` flag used to suppress the diagnostic
    # everywhere, so district heat on one primary system hid the (5) finding
    # for an unrelated gas+electric serving system. 8.4.x.6 governs the
    # purchased-energy system's CORRESPONDING system, not every group
    # (Sol, `119`/`120`).
    if 'Purchased' in fuels:
        return
    distinct = {str(f) for f in fuels}
    if len(distinct) < 2:
        return

    ratio_article, boiler_article = multi_energy_articles(selection, ruleset)
    sentence_six = boiler_article.split('(')[0] + '(6)'
    plant = _heating_plant(group, facts)
    covers = _plant_covers_group(plant, group, facts)
    plant_name = (plant or {}).get('name')
    # ONE DISCLOSURE PER CODE DECISION SCOPE, listing every affected block.
    #
    # The scope is the proposed HEATING SERVICE/ALLOCATION choice, not the
    # thermal block: 8.4.x.9.(5) transfers one capacity allocation and one
    # operating priority from one proposed heating system. One multi-energy
    # plant and one control sequence serving five blocks is ONE unresolved
    # choice affecting five block-level reference systems — "repeating the
    # same warning five times does not disclose five questions; it obscures
    # one question" (Sol, `141`).
    #
    # Where a plant COVERS the service set, the plant is that scope and the key
    # was already right — which is why a shared plant stayed at one disclosure
    # through the block refactor. Where no plant covers it, the scope is the
    # SERVICE SET, so the key must name the original serving zones rather than
    # the narrowed block. Sol is explicit that `plant:<name>` is not a
    # universal service identity: 8.4.x.9.(6)(a) distinguishes a plant from the
    # systems it serves, so both keys are kept.
    service_set = tuple(group.get('_serving_zones') or group['zones'])
    # THE AHJ-1 SCOPE IS THE SERVICE SET, ALWAYS. `plant:<name>` was used
    # whenever a plant covered the group, which is not a service identity: two
    # independent proposed serving systems drawing on ONE dual-fuel hot-water
    # plant are two 8.4.x.9.(5) allocation choices, and the plant key emitted a
    # single warning for both. 8.4.x.9.(6)(a) itself distinguishes a plant from
    # the systems it serves, and AHJ-3's cardinality question — which IS
    # per-plant — is emitted separately below.
    key = 'service:' + ','.join(sorted(service_set))
    # `disclosed` is the caller's call-scoped set; the `facts` fallback keeps
    # a direct unit-test call working without leaking into a pipeline run.
    seen = facts.setdefault('_multi_energy_warned', set()) \
        if disclosed is None else disclosed
    if key in seen:
        return
    seen.add(key)

    # Every affected block is listed, so a reader sees the one question's full
    # reach rather than one block of it.
    # The TARGET is the affected blocks, not the plant: a plant name told a
    # reader nothing about this question's reach, and the test that was meant
    # to prove the entry "names every affected block" only required the target
    # to be non-empty, which a plant name satisfies.
    # The blocks that RECEIVE the substitution, which is not always the whole
    # service set: a `copy_proposed` block keeps the proposed system and both
    # its fuels, so it faces no single-fuel substitution and must not be
    # counted among the affected.
    affected = list(group.get('_substituted_blocks') or service_set)
    target = ','.join(affected)
    inputs = {'proposed_energy_types': sorted(distinct),
              'serving_system': target,
              'affected_blocks': sorted(affected),
              'affected_block_count': len(affected),
              'service_set': sorted(service_set),
              'reconciled': False}
    if plant is not None:
        # The fuels are recorded whenever a plant is IDENTIFIED. Gating this on
        # the name meant an unnamed plant silently lost the one input a reader
        # needs to check the claim.
        inputs['plant_energy_types'] = sorted(
            {str(f) for f in (plant.get('fuels') or ())})
        if plant_name:
            inputs['serving_plant'] = plant_name
    if not covers:
        # Nothing may be said about boilers per energy type, nor about the
        # group's shares, because the plant does not account for the group.
        inputs['group_shares'] = (
            'UNRESOLVED: no single plant carries every energy type this '
            'group uses, so a plant-only capacity split would omit the '
            'others from the denominator')
        audit.warn(
            'selection',
            'UNRESOLVED: the heating equipment serving this group uses MORE '
            f'THAN ONE ENERGY TYPE. {ratio_article} requires the reference '
            'heating capacities to follow the proposed energy-type '
            'allocation, and this tool does NOT compute or enforce that '
            'allocation — it elects ONE energy type for the group. Whether '
            'the reference happens to match the proposed allocation is '
            'therefore NOT VERIFIED here, in either direction, and a '
            'passing annual result is not evidence that it does',
            target=target, inputs=inputs, article=ratio_article,
            ahj=_disclosure_ahj(source_loop_fuels, covers=False))
        return

    allocation = _heating_allocation(group, facts)
    if allocation is None:
        inputs['proposed_capacity_shares'] = 'unavailable without sizing'
    else:
        shares, watts = allocation
        inputs['proposed_capacity_shares'] = {
            f: round(s, 4) for f, s in sorted(shares.items())}
        inputs['proposed_capacity_w'] = {
            f: round(w, 1) for f, w in sorted(watts.items())}
    # Which of (6)(b)/(c)/(d) applies depends on the REFERENCE plant's
    # heating capacity, which does not exist at selection time. Cite the
    # sentence, never a subclause we cannot establish (Sol, `114`.4).
    inputs['plant_boiler_count'] = plant.get('boiler_count')
    inputs['boiler_count_subclause'] = (
        f'NOT ESTABLISHED: {sentence_six} bands the requirement by the '
        f'reference plant capacity, which is not known at selection time, '
        f'so no subclause is claimed')
    # NOTHING about the reference plant is asserted here. Sol reproduced four
    # outcomes (`120`, `121`) and the entry listed them rather than choosing;
    # ADOPTION is no longer among them, which is a finding rather than an edit.
    #
    # This disclosure only ever fires for a block whose heating was collapsed
    # to one energy type, and such a block is always a REPLACED assignment —
    # `build` or `through_the_wall`, both of which reach the election, which
    # the earlier wording narrowed to `build` alone (Fable, `167` G4) — `_finalize` returns before the election and before this
    # function for a `copy_proposed` block, so a retained block raises no
    # question here at all. The one measured adoption was an
    # all-`copy_proposed` residential service with ZERO records from this
    # branch, which Sol's `143` refused as evidence for AHJ-1, and D-101's
    # plant-ownership split now keeps a built block off the proposed plant
    # besides. No conformance check exists that would let one adopt it.
    #
    # So the remaining outcomes are: torn down and REPLACED by a newly built
    # plant of the selected variant (a one-group mixed gas/electric loop
    # became a different two-boiler NaturalGas plant, with no proposed handle
    # on either boiler); torn down and not rebuilt where the variant needs no
    # boiler; and, if a hydronic plant does result, the post-sizing staging
    # pass acting on primary/secondary ROLE blind to fuel, whose effect differs
    # by capacity band and by whether any role is recognised at all --
    # `_plant_role` returns None unless there are exactly two boilers.
    inputs['live_capacity_outcome'] = (
        'NOT ESTABLISHED at selection time. The reference plant may be a '
        'DIFFERENT plant, built by the selected '
        'variant after this one is torn down, holding none of these devices; '
        'or may not exist at all, where the variant needs no boiler. If a '
        'hydronic plant does result, the post-sizing '
        'staging pass acts on primary/secondary ROLE and is blind to energy '
        'type: an equal role-labelled pair in the two-boiler band is '
        'PRESERVED, a recognised secondary below the single-boiler threshold '
        'is driven to ~0 W, and a plant whose devices take no recognised '
        'role is not staged at all. Which of these applies, and therefore '
        'whether the proposed allocation survives, is not known here')
    if ratio_article.startswith(_MEASURED_SUBSECTION):
        inputs['fixture_measurement'] = _FIXTURE_MEASUREMENT
    else:
        inputs['fixture_measurement'] = (
            'NONE for this edition: the boiler-count and sizing-factor '
            'experiments were run under '
            f'{_MEASURED_SUBSECTION} and say nothing about this one')
    audit.warn(
        'selection',
        'UNRESOLVED: the PROPOSED heating system puts MORE THAN ONE ENERGY '
        'TYPE on ONE BOILER PLANT that carries every energy type the group '
        'uses. What the REFERENCE plant ends up with is not established '
        'here: it depends on the selected system variant and on a '
        'post-sizing staging pass '
        'that acts on primary/secondary ROLE blind to energy type and whose '
        'effect differs by capacity band and by whether any role is '
        'recognised at all. '
        f'Whether that conflicts with {sentence_six} is NOT established '
        f'here, because its applicable subclause depends on the reference '
        f'plant capacity. NEITHER {ratio_article}\'s capacity-ratio clause '
        f'(a) nor its operating-priority clause (b) is computed or enforced, '
        'so the allocation is NOT VERIFIED in either direction, and a '
        'passing annual result is not evidence that it is satisfied',
        target=target, inputs=inputs,
        article=f'{ratio_article}; {sentence_six}',
        ahj=_disclosure_ahj(source_loop_fuels, covers=True))

    # AHJ-3 IS A SEPARATE RECORD, SCOPED TO THE PLANT. The (6) cardinality
    # question is asked once of the hydronic plant however many serving systems
    # draw on it, so it dedupes on the plant while the allocation disclosure
    # above dedupes on the service set. One plant with two multi-energy service
    # sets therefore yields two AHJ-1 records and ONE AHJ-3 record, a shape the
    # single combined entry could not express (Sol, `143`).
    plant_key = f'plant:{plant_name}'
    if plant_key not in seen:
        seen.add(plant_key)
        audit.warn(
            'selection',
            'UNRESOLVED: ONE hydronic heating plant carries every energy type '
            f'the serving systems use, so {sentence_six} bands a requirement '
            'on the REFERENCE plant by its heating capacity — which does not '
            'exist at selection time, so no subclause is claimed. How many '
            'reference boiler plants correspond to this proposed plant is an '
            'N:1 correspondence question the acceptable-solution text does '
            'not settle',
            target=plant_name or 'unnamed hydronic plant',
            inputs={'serving_plant': plant_name,
                    'plant_energy_types': sorted(
                        {str(f) for f in (plant.get('fuels') or ())}),
                    'plant_boiler_count': plant.get('boiler_count'),
                    'service_sets_drawing_on_it': 'NOT ESTABLISHED at '
                    'selection time: each serving system is disclosed '
                    'separately, and this record is the plant-scoped question',
                    'boiler_count_subclause': inputs[
                        'boiler_count_subclause']},
            article=sentence_six,
            ahj=_plant_cardinality_ahj())


def _reference_energy_type(group, selection, facts, audit, ruleset=None):
    """8.4.4.9.(4)/8.4.4.10.(3): reference energy type follows the proposed system;
    8.4.4.6.(1): purchased heating is represented by a gas-fired boiler.

    Returns ``(energy_type, boiler_part_load_curve_class)``. The class is
    ``None`` for every selection but purchased heating — D-89: the Code names
    a MODULATING boiler only there, and the class it names is read from the
    rule file (never a literal here), so a future edition that names a
    different class changes data, not code.
    """
    # GROUP-LOCAL on purpose. AHJ-5's service set decides whether 8.4.x.9.(5)
    # FIRES; it does not decide the reference's energy type. Electing a
    # source-loop boiler's gas here would change a water-loop heat-pump
    # group's whole reference system type, which Sol's `126` ruling does not
    # ask for and no measurement supports.
    fuels = group['heating_energy_types']
    if 'Purchased' in fuels or (facts.get('purchased_energy') or {}).get('heating'):
        purchased_heating = selection['special_rules']['purchased_heating']
        part_load_curve_class = purchased_heating.get('part_load_curve_class')
        audit.decision('selection', 'purchased heating energy -> represented by gas-fired modulating boiler',
                       target=','.join(group['zones']),
                       inputs={'part_load_curve_class': part_load_curve_class},
                       article=purchased_heating['article'], ruling='D-89')
        return 'gas', part_load_curve_class
    # MULTI-ENERGY: this function ELECTS one energy type and says nothing
    # about 8.4.x.9.(5). The disclosure moved out to
    # `_disclose_multi_energy`, which `_finalize` calls after EVERY election
    # path — including the heat-pump auxiliary election, which used to skip
    # this function entirely and so emitted no disclosure at all (Sol, `114`).
    #
    # The cascade below prefers a fossil fuel whenever one is present. It does
    # NOT weigh the proposed capacity allocation: a capacity-dominant election
    # was written, measured to flip the reference's whole system type on a
    # sized electric-dominant plant, and separated onto its own branch because
    # no frozen scenario exercised it (Sol, `113`).
    #
    # Sol's `112` REJECTED the hydronic carve-out I proposed, and Fable's
    # `117` confirmed the reading against the live text of both editions: (5)
    # is conditioned on the PROPOSED system's energy types with no hydronic
    # exclusion, (6) constrains a reference plant without replacing (5), and
    # (4) shows the Code writes "Except as provided in Sentence (5)" when it
    # intends an exception. Table -B's System 2 is inherently hydronic and
    # dual-fuel-capable, so a carve-out would silently exempt it.
    if any(re.search(r'gas|oil|propane', str(f), re.IGNORECASE) for f in fuels):
        return 'gas', None
    if 'Electricity' in fuels:
        return 'electric', None

    # The edition's own sentence: a hardcoded '8.4.4.9.(4)' cited the 2020
    # number on every necb2025 run (#266; found by #265's plant-pair test).
    # `_subsection` is the form the coverage scanner resolves per edition.
    prefix = _subsection(ruleset)
    audit.warn('selection', 'no proposed heating energy type detected — electric reference assumed',
               target=','.join(group['zones']), article=f'{prefix}.9.(4)')
    return 'electric', None
