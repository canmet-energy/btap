"""Suggest catalogue systems for an unidentified zone group — as CANDIDATES.

phylroy asked to try identifying the system (2026-11-04), because without it a
recipe from a hand-built model cannot regenerate the building: HVAC drives
85.6% of site energy on `Office_pre-1960` — heating alone is 71.4% — and
`catalog_name` is null for every one of its 47 zone groups, so the reader
refuses all of them and the "round trip" rebuilds only the other 14%.

**This does not overturn the refusal rule; it supplies evidence to it.**
`classify.py` is right that structural identification cannot be made reliable:

    the facts a classifier needs here are DESTROYED by the time the coil scan
    runs [...] A real packaged unit and a field-erected built-up DX coil then
    both read as `loop_dx_cooling`, and nothing downstream can tell them
    apart.

So this never writes `catalog_name` and never makes a group `resolved`. It
returns a RANKED list of candidates, each with the facts that matched and the
facts that did not, and the caller decides. A candidate that is built is
audited as a candidate.

**The catalogue already contains six `origin: campus` systems** — "Hot water
unit heaters", "PSZ MAU Hot Water with water-heated PTAC", "Shared hot water
heating-only air handler", "Shared furnace with DX cooling and no outdoor
air", "Shared hot water air handler with water reheat" and "Recirculating CRAH
chilled water with humidity control". Someone curated those from the campus
project, and they map almost one-to-one onto the Office archetype's
signatures, which is why this is worth attempting at all rather than scoring
blind.
"""

from __future__ import annotations

from btap.modeling.hvac import catalog, row_facts

# Moved to `btap.modeling.hvac.row_facts` so the catalogue taxonomy can use
# them; kept here under their old names, which identify and its tests use.
_BUILDER_COIL_DEFAULTS = row_facts.BUILDER_COIL_DEFAULTS
_ZONAL_UNIT_FAMILY = row_facts.ZONAL_UNIT_FAMILY
_composite_shape = row_facts.composite_shape
_row_heating_media = row_facts.row_heating_media

#: `family_guess` from `classify.py` -> the catalogue families that could
#: realise it. Deliberately WIDE: narrowing happens on the facts below, and a
#: family omitted here can never be suggested, which is the worse error.
FAMILY_CANDIDATES = {
    'unconditioned': (),
    'zonal_heating_only': ('baseboards', 'unit_heaters'),
    # #221: four of `_structural_family_guess`'s nine returns had no entry
    # here, and `identify_candidates` proposes NOTHING for an unmapped guess.
    # So a dual-duct or chilled-beam building got no suggestion at all, and
    # the `dual_duct` and `chilled_beams` catalogue rows could never be
    # proposed for any building.
    'dual_duct_vav': ('dual_duct', 'vav_reheat'),
    'chilled_beam': ('chilled_beams', 'doas', 'fan_coils'),
    # A multizone CONSTANT-volume loop. `crah` and `base_system` are the
    # constant-volume central shapes; `psz` is included because a per-zone
    # row serving several zones is the common substitution when no true
    # multizone CV row fits.
    'multizone_cv': ('crah', 'psz', 'furnace'),
    # Cooling with no heating at all. `evap_cooler` and `zone_terminal` are
    # the cooling-only shapes; `vrf` covers a cooling-mode heat pump.
    'zonal_cooling_only': ('zone_terminal', 'evap_cooler', 'vrf'),
    'zonal_heat_cool': ('mau_ptac', 'fan_coils', 'vrf', 'wshp', 'doas_pthp',
                        'zone_terminal', 'composite'),
    # `fan_coils`: a make-up air unit with fan coils is guessed this way (one
    # central constant-volume loop plus `zonal_units: ['fan_coil']`), and
    # without the family no fan-coil row could ever be proposed for its own
    # building (Fable, review of #252: all 18 fan-coil rows, and the two DOAS
    # + fan-coil composites, came back as a per-zone rooftop unit).
    'central_doas_or_cv': ('furnace', 'psz', 'doas', 'evap_cooler',
                           'fan_coils', 'composite'),
    'packaged_single_zone': ('psz', 'furnace', 'composite'),
    # 'furnace' belongs here: in this catalogue that family covers SHARED AIR
    # HANDLERS, and the campus row 'Shared hot water air handler with water
    # reheat' carries `reheat: 'Hot Water'` while sitting under `furnace`. A
    # mapping that admitted only `vav_reheat` excluded it by FAMILY before any
    # fact was scored — so the row built for a multizone reheat system could
    # never be proposed for one. My own test caught this.
    'multizone_vav': ('vav_reheat', 'dual_duct', 'furnace', 'composite'),
    # `composite` is on every shape that can be LAYERED, and the reason is
    # structural: a `composite` row is a LOOP PLUS ZONE EQUIPMENT on the same
    # zones, which is what 5 of the 47 groups in `Office_pre-1960` actually
    # are (a rooftop unit for ventilation and cooling, hot-water baseboards
    # under the windows). `build_system` has always built them correctly —
    # `teardown.remove_hvac_from_zones` runs ONCE at the top and each part
    # then layers on, because the recursive call does not pass
    # `remove_existing` — and all 12 shipped composites are exactly this shape
    # ('Residential AC with baseboard electric' is
    # `furnace(heating=False) + baseboards`).
    #
    # They were reachable from NO group shape, measured: 0 composite
    # candidates out of 27/25/32/25 for the four shapes above. The mechanism
    # that solves layering was built, tested and shipped, and the identifier
    # never offered it.
}

#: A zonal unit the classifier saw -> the catalogue family or attribute it
#: implies. `None` means the kind is carried as an ATTRIBUTE of a bigger row
#: (`baseboard_type`) rather than by a family of its own.
_ZONAL_FAMILY = {'unit_heater': 'unit_heaters', 'ptac': 'mau_ptac',
                 'fan_coil': 'fan_coils', 'baseboard': None,
                 'wshp': 'wshp', 'vrf_terminal': 'vrf'}



#: `zonal_units` kinds that can COOL a zone (`row_facts.ZONAL_UNIT_FAMILY`'s
#: vocabulary). A baseboard and a unit heater heat only. A radiant panel and a
#: unit ventilator are counted as cooling because they MAY: EnergyPlus's
#: `ZoneHVAC:UnitVentilator` takes an optional cooling coil (Fable, review of
#: #260: calling it heating-only cost `cooling: False` rows 2 points on a
#: group cooled only by unit ventilators).
_COOLING_ZONAL_UNITS = frozenset({'evap_cooler', 'fan_coil', 'ptac', 'pthp',
                                  'radiant', 'unit_ventilator', 'vrf_terminal', 'wshp'})

#: Fuel tokens no catalogue row burns. A group burning one cannot be built
#: from the catalogue without substituting the fuel, and is told so.
_NO_CATALOGUE_FUEL = frozenset({'oil', 'other'})

#: Fuels that can fire a boiler, and therefore agree with a hydronic coil.
#: `Boiler:HotWater`'s Fuel Type (E+ IDD) accepts every non-district fuel
#: below; district heat reaches a coil through a district plant instead.
_BOILER_FUELS = frozenset({'gas', 'oil', 'district', 'other'})


def _fuel_tokens(energy_types):
    """Normalise `['NaturalGas']` to the words catalogue fields use.

    EVERY fuel yields a token; none is dropped (classify's `'Purchased'`
    marker is not a fuel name, and is handled below). The vocabulary is the SDK's
    `FuelType` enum (`utilities/data/DataEnums.hpp`, OpenStudio 3.11):

    - `gas`: NaturalGas, Gas, Propane — one burner type, as before;
    - `electric`: Electricity;
    - `district`: DistrictHeating(Water), DistrictHeatingSteam, Steam,
      DistrictCooling;
    - `oil`: FuelOilNo1, FuelOilNo2 and Diesel (a distillate fuel oil);
    - `other`: Gasoline, Coal, OtherFuel1, OtherFuel2 and anything not
      recognised.

    #244: `Coal` and `OtherFuel1/2` were DROPPED, so a building burning only
    one of them scored as if it burned nothing, and `Gasoline` was read as
    `gas` because the word contains it — a natural-gas "match" for a fuel
    that is not natural gas. Oil and gasoline are tested FIRST for that
    reason.
    """
    out = set()
    for fuel in energy_types or ():
        if not fuel:
            continue
        lowered = str(fuel).lower()
        if lowered == 'unknown':
            # NOT a fuel either: `classify` writes 'Unknown' when it cannot
            # resolve one (a hydronic coil with no plant, a plant with no
            # source). Read as `other` it became "the group burns other", a
            # fabricated fact that moved scores unevenly (Fable, review of
            # #248) — absent, never defaulted.
            continue
        if lowered == 'purchased':
            # NOT a fuel name: `classify` spells district heating and district
            # cooling this way, and this function has never read it — so the
            # identifier does not see a district plant it characterized (the
            # district tests here hand-write 'DistrictHeating'). Kept dropped
            # DELIBERATELY: reading it as `district` is the right fix and moves
            # the district rows' scores, which is a measured change of its own
            # (the suggester floors), not part of the oil fix (#244).
            continue
        if 'oil' in lowered or 'diesel' in lowered:
            out.add('oil')
        elif 'gasoline' in lowered:
            out.add('other')
        elif 'gas' in lowered or 'propane' in lowered:
            out.add('gas')
        elif 'electric' in lowered:
            out.add('electric')
        elif 'district' in lowered or 'steam' in lowered:
            out.add('district')
        else:
            out.add('other')
    return out


def facts_terminal(group):
    """The group's terminal type, from either a raw or wrapped fact dict."""
    return group.get('terminal_type')


def _source_parts(row, depth=0):
    """Effective source-unit configs, including composite part overrides."""
    if depth > 3:
        raise row_facts.CatalogFactError('source-unit composite nesting exceeds three')
    family = row.get('family')
    if family in ('wshp', 'vrf'):
        return [row]
    parts = []
    for part in row.get('parts') or ():
        effective = dict(catalog.resolve(part.get('id') or part['name']))
        effective.update(part.get('config') or {})
        parts.extend(_source_parts(effective, depth + 1))
    return parts


def _score_source_plants(parts, group, matched, against):
    evidence = group.get('connected_source_plants')
    score = 0.0
    for part in parts:
        kind = 'wshp' if part['family'] == 'wshp' else 'vrf_terminal'
        if evidence is None:
            against.append(f'{kind} source plant evidence unrecorded; agreement unverified')
            continue
        units = [unit for unit in evidence['units'] if unit['kind'] == kind]
        if not units:
            continue
        if any(unit['unread'] for unit in units):
            against.append(f'{kind} source connections partial/unknown; '
                           'no homogeneous source-plant agreement established')
            continue
        if kind == 'vrf_terminal':
            if all(unit.get('condenser_type') == 'AirCooled'
                   and unit['edges']['condenser']['state'] == 'known_none'
                   for unit in units):
                matched.append('VRF outdoor units are air-cooled with no source plant')
                score += 1.0
            else:
                against.append('this row builds air-cooled VRF; observed condenser/source '
                               'configuration is unsupported by this row')
                score -= 2.0
            continue
        loops = set()
        for unit in units:
            edges = unit['edges']
            if any(edges[role]['state'] != 'connected' for role in ('heating', 'cooling')):
                break
            loops.update(edges[role]['loop'] for role in ('heating', 'cooling'))
        else:
            if len(loops) == 1:
                plant = evidence['plants'][loops.pop()]
                if plant['status'] != 'complete':
                    against.append('connected WSHP source equipment partial/unknown; '
                                   'source-plant agreement unverified')
                    continue
                rejection = part.get('heat_rejection', 'fluid_cooler')
                # The ground branch never builds a boiler, even if the inherited
                # row still carries boiler_fuel.
                boiler = (set() if rejection == 'ground' else
                          _fuel_tokens([part.get('boiler_fuel', 'NaturalGas')]))
                observed = _fuel_tokens(plant['boiler_fuels'])
                if observed == boiler and (observed or not plant['boiler_fuels']):
                    score += 2.5
                    matched.append('connected WSHP source boiler fuel matches '
                                   f'{sorted(boiler) or "no boiler"}')
                else:
                    score -= 2.0
                    against.append('connected WSHP source boiler fuel '
                                   f'{plant["boiler_fuels"]} differs from '
                                   f'{sorted(boiler) or "no boiler"}; substitution required')
                if plant['rejection_types'] == [rejection]:
                    score += 1.0
                    matched.append(f'connected WSHP source rejection matches {rejection}')
                else:
                    score -= 2.0
                    against.append('connected WSHP source rejection '
                                   f'{plant["rejection_types"]} differs from {rejection}; '
                                   'substitution required')
                continue
        score -= 2.0
        against.append('WSHP role/unit connections are incomplete or heterogeneous; '
                       'this row builds both coils on one shared Heat Pump Loop')
    return score







def _score(row, group):
    """Score one catalogue row against one zone group's facts.

    Returns ``(score, matched, against)`` where `matched` are the facts that
    agreed and `against` the facts that did not. A disagreement does NOT
    disqualify — it lowers the score and is reported, because the facts
    themselves are partly structural guesses and a hard filter on a guess
    would silently discard the right answer.
    """
    matched, against = [], []
    score = 0.0

    heat = _fuel_tokens(group.get('heating_energy_types'))
    cool = _fuel_tokens(group.get('cooling_energy_types'))
    zonal = set(group.get('zonal_units') or ())
    family = row.get('family')
    source_parts = _source_parts(row)

    # The family is the strongest single signal, and it is already filtered by
    # the caller, so agreement here is assumed rather than scored.

    for unit in zonal:
        implied = _ZONAL_FAMILY.get(unit)
        if implied is None:
            continue
        if unit == 'ptac' and not _group_has_air_loop(group):
            # #220: a PTAC implies a PTAC. `mau_ptac` is a PTAC PLUS a
            # make-up air unit, so the PTAC is evidence for it only where the
            # group has the loop too; without one the stand-alone PTAC rows
            # are credited instead (`_score_259`).
            continue
        if family == implied:
            score += 3.0
            matched.append(f'zonal unit {unit!r} implies family {implied!r}')
    # The converse, for fan coils: `central_doas_or_cv` admits the family for
    # the fan-coil buildings guessed that way, and without this a fan-coil row
    # outranked a furnace building's own candidates, crediting a boiler and a
    # chiller the building did not have (Fable, review of #254).
    if family == 'fan_coils' and 'fan_coil' not in zonal:
        score -= 3.0
        against.append('this row builds fan coils; the group has none')
    for kind, expected in (('wshp', 'wshp'), ('vrf_terminal', 'vrf')):
        if family == expected and kind not in zonal:
            score -= 3.0
            against.append(f'this row builds {kind}; the group has none')
    score += _score_source_plants(source_parts, group, matched, against)

    # TWO FIELD VOCABULARIES, and reading only one made the campus rows
    # unreachable. The NECB-shaped rows describe an air handler by
    # `heating_coil_type` and `baseboard_type`; the six `origin: campus` rows —
    # added by #152 explicitly "for reconstructing the Campus models" — use
    # `heating`, `cooling`, `heating_type`, `cooling_type`, `ventilation`,
    # `reheat`, `per_zone`, `mau_heating_coil_type` and `ptac_heating_type`
    # instead, and carry NO `baseboard_type` at all because in that
    # reconstruction the baseboards are separate zone equipment with their own
    # catalogue row.
    #
    # A scorer that read only the NECB names therefore saw nothing informative
    # on a campus row and then PENALISED it for the missing baseboard field —
    # so 'Shared furnace with DX cooling and no outdoor air', the row built for
    # exactly this group, did not reach the top eight while
    # 'PSZ RTU Gas and DX Coils and Hot Water Baseboard' led at 6.00.
    uses_baseboard_field = 'baseboard_type' in row
    if 'baseboard' in zonal:
        baseboard = row.get('baseboard_type')
        if baseboard in ('Hot Water', 'Electric'):
            score += 2.0
            matched.append(f'baseboard present; row has {baseboard!r}')
            # #221: the MEDIUM, measured, in preference to the heating fuel as
            # a proxy for it. `heating_energy_types` is the fuel resolved
            # THROUGH the plant, so a hydronic baseboard on a gas boiler
            # reports 'gas' — the proxy coincides with the medium on this
            # archetype without being a measurement of it, and a gas PSZ with
            # ELECTRIC baseboards took the hot-water credit.
            #
            # The fuel proxy is kept ONLY where the medium is unknown, which
            # is a recipe written before `baseboard_media` existed. An absent
            # fact is not evidence of agreement OR disagreement, so it scores
            # as the proxy did rather than as a penalty.
            media = group.get('baseboard_media')
            if media:
                if baseboard in media:
                    score += 1.5
                    matched.append(
                        f'baseboard medium {baseboard!r} matches the group')
                else:
                    score -= 2.0
                    against.append(
                        f'the group\'s baseboards are '
                        f'{", ".join(sorted(media))} but this row builds '
                        f'{baseboard!r} ones')
            elif baseboard == 'Hot Water' and 'gas' in heat:
                score += 1.0
                matched.append('hot-water baseboard with gas heating '
                               '(medium not recorded; fuel used as a proxy)')
            elif baseboard == 'Electric' and 'electric' in heat:
                score += 1.0
                matched.append('electric baseboard with electric heating '
                               '(medium not recorded; fuel used as a proxy)')
        elif baseboard == 'None':
            score -= 1.5
            against.append('baseboard present but row has none')
        elif not uses_baseboard_field:
            # MY RATIONALE HERE WAS FALSE. I wrote that silence was not
            # disagreement "because the group's baseboards come from their own
            # row" — but `reader._build_hvac` builds exactly ONE system per
            # group with `remove_existing=True`, and nothing builds the
            # baseboards afterwards. So picking a row that carries none DROPS
            # them silently. Until the reader can build a second row for the
            # zonal equipment, a row without baseboards is a real loss for a
            # group that has them, and it is scored as one.
            score -= 1.0
            against.append(
                'this row carries no baseboards and the reader builds ONE '
                'system per group, so the group\'s baseboards would be '
                'dropped — not merely unmodelled by this row')
    elif row.get('baseboard_type') in ('Hot Water', 'Electric'):
        score -= 1.0
        against.append(f"row has {row['baseboard_type']!r} baseboard, "
                       'none seen in the group')

    # The campus vocabulary's own facts.
    if row.get('heating') is True and heat:
        score += 1.0
        matched.append('row heats; group heats')
    elif row.get('heating') is False and heat:
        score -= 2.0
        against.append(f'row does NOT heat but the group heats with '
                       f'{sorted(heat)}')
    # A heat-pump HOT-WATER plant (plant_loops `hw_source: awhp`, 2026-11-27).
    # Only those rows are scored here, so no existing row's score moves.
    # Without it every one TIED its boiler twin and won boiler-only buildings.
    if row.get('hw_source') == 'awhp':
        # The heat pump must heat WATER: hot-water baseboards, a hydronic
        # supply coil or unit heaters are what that looks like in the facts.
        # A DX heat-pump building is not one (Fable, #245: an electric-
        # baseboard building with a heat pump was handed this row).
        # Fan coils too: a fan coil that heats is on water here, and leaving
        # them out told the fan-coil heat-pump rows "no hot-water heating" on
        # their own buildings. The cooling-only fan coil (D-39) carries a
        # zero-capacity ELECTRIC coil instead (Fable, review of #254), which
        # is why `hydronic_heat_pump`, where classify states it, decides below.
        hydronic = ('Hot Water' in (group.get('baseboard_media') or [])
                    or 'hydronic' in (group.get('supply_heating_media') or [])
                    or 'unit_heater' in zonal or 'fan_coil' in zonal)
        # ...and the heat pump must be the one heating that water. Where
        # classify states it (`hydronic_heat_pump`), that fact decides: a DX
        # heat-pump air handler beside hot-water baseboards on a boiler set
        # `heat_pump` and `hydronic` both, and was handed the heat-pump
        # rooftop row (Fable, review of #252). Hand-written facts without the
        # key keep the older reading.
        if 'hydronic_heat_pump' in group:
            hydronic = hydronic and group['hydronic_heat_pump'] is True
        if group.get('heat_pump') is True and hydronic:
            score += 2.0
            matched.append('the group has a heat pump and hot-water heating; '
                           'this row heats its hot water with one')
        elif group.get('heat_pump') is True:
            score -= 2.0
            against.append('the group has a heat pump but no hot-water '
                           'heating; this row heats water with one')
        else:
            # Large on purpose: the explicit `boiler_fuel` these rows state
            # earns up to +2.5 above that their boiler twins (which leave it
            # implied) do not, and -3 let an electric-boiler building with no
            # heat pump pick the heat-pump row (Fable, #245). Absent counts as
            # not established: it is this row's defining equipment.
            score -= 6.0
            against.append('this row heats its hot water with a heat pump; no '
                           'heat pump is established in the group')
        # ...and on its BACKUP fuel, read from the RAW energy types. The heat
        # pump itself makes the group report electricity, so the question is
        # any OTHER fuel. #245 said the tokens drop fuel oil; they never did,
        # but they dropped coal and the OtherFuels (now tokens, #244) and
        # still drop classify's 'Purchased' district marker, which this raw
        # reading counts. Moving this onto the tokens changed 28 scores on
        # district groups, measured, so it stays raw.
        # 'Unknown' is classify's marker for an unresolved fuel, not a fuel
        # burned (Fable, review of #248); it must not count here either.
        burns_other = any('electric' not in str(fuel).lower()
                          and str(fuel).lower() != 'unknown'
                          for fuel in group.get('heating_energy_types') or ())
        electric_backup = 'electric' in str(row.get('boiler_fuel', 'NaturalGas')).lower()
        if electric_backup and burns_other:
            score -= 1.5
            against.append("the group burns a non-electric fuel; this row's "
                           'backup boiler is electric')
        elif not electric_backup and not burns_other:
            score -= 1.5
            against.append("this row's backup boiler burns gas; the group "
                           'burns no fuel but electricity')
    # #221: loop cooling is NOT DX-only. A chilled-water air handler cools on
    # the supply side just as much as a DX one, and reading `loop_dx_cooling`
    # alone made `zonal_cools` true for it — producing the explicit, FALSE
    # objection that its loop has no cooling coil, against every row that puts
    # cooling on the air handler. Measured: all 8 chilled-water
    # `MZ BU RTU Hot Water` rows came back as a `cooling: False` air handler,
    # the chiller plant deleted.
    loop_cools = (group.get('loop_dx_cooling') is True
                  or group.get('loop_hydronic_cooling_supply') is True)
    zonal_cools = bool(cool) and not loop_cools
    row_cools = bool(row.get('cooling') is True
                     or row.get('cooling_type')
                     or row.get('needs_chiller')
                     or row.get('chiller_type')
                     or 'psz' in str(row.get('family') or '')
                     # The LEGACY name, deliberately: this predicate keyed on
                     # 'DX' in the name, and the HVAC rename keeps every score
                     # identical. It misses the campus water-heated-PTAC MAU,
                     # which has the same DX coil — a recorded finding
                     # (docs/plans/HVAC_TAXONOMY_PLAN.md), fixed separately.
                     or 'DX' in str(row.get('legacy_name') or ''))
    if zonal_cools and row_cools and not row.get('ptac_heating_type'):
        score -= 2.5
        against.append(
            'the GROUP is cooled only by zonal equipment '
            f'({", ".join(sorted(zonal)) or "zone units"}) — its loop has no '
            'cooling coil — but this row puts cooling on the air handler')
    elif loop_cools and row_cools:
        score += 1.0
        matched.append('the loop cools and this row cools the loop')
    elif loop_cools and not row_cools:
        score -= 2.0
        against.append('the loop has DX cooling; this row does not cool the '
                       'air handler')

    # The same union problem on the other branch: a row that does NOT cool is
    # CORRECT for a group whose cooling is zonal, and penalising it there was
    # how `Shared hot water heating-only air handler` — the right air handler
    # for the four-zone loop — scored 2.25 and never reached the top eight.
    if row.get('cooling') is True:
        if loop_cools:
            score += 1.5
            matched.append('row cools; the loop cools')
        elif zonal_cools:
            pass        # already scored by the loop/zonal test above
        else:
            score -= 1.0
            against.append('row cools but the group is not cooled')
    elif row.get('cooling') is False:
        if loop_cools:
            score -= 2.0
            against.append('row does NOT cool but the loop has DX cooling')
        elif zonal_cools and not zonal & _COOLING_ZONAL_UNITS:
            # #259: the group is cooled but no zone unit can cool it, so the
            # cooling is on the loop by a device the coil scan does not call
            # loop cooling (a direct evaporative cooler). The +2 below then
            # handed the evaporative-cooler building to the electric H&V row,
            # which builds no cooling at all.
            score -= 2.0
            against.append('row does NOT cool, and the group is cooled by no '
                           'zone unit, so its cooling is on the loop')
        elif zonal_cools:
            score += 2.0
            matched.append(
                'row does not cool the air handler, and neither does the '
                'group — its cooling is zonal')

    if row.get('reheat'):
        if facts_terminal(group) == 'vav_reheat':
            score += 2.5
            matched.append(f"row has {row['reheat']!r} reheat terminals; "
                           'group terminal is vav_reheat')
        else:
            score -= 1.0
            against.append(f"row has reheat terminals; group terminal is "
                           f'{facts_terminal(group)!r}')
    # FIX: `ventilation_sized` does NOT mean "has outdoor air". Confirmed
    # independently by two agents: it is true only when `SizingSystem` is
    # `VentilationRequirement` with all-OA sizing — i.e. "this is a DOAS whose
    # coil tempers make-up air". The fact that encodes OA PRESENCE is
    # `system_outdoor_air_method`: a string when an OA controller exists, None
    # when none does. The old test therefore penalised a no-OA row only
    # against a DOAS, never against an ordinary mixed-air loop — so
    # 'Shared furnace with DX cooling and no outdoor air' was never marked
    # down for the Gagetown loops, which all carry real ventilating OA with
    # autosized DSOA minimums and an economizer. Building it would DELETE both,
    # and the reader cannot restore the economizer because
    # `set_economizer_in_model` skips a loop with no controller.
    group_has_oa = group.get('system_outdoor_air_method') is not None
    if row.get('ventilation') is False:
        if group_has_oa:
            score -= 3.0
            against.append(
                'this row builds NO outdoor-air system, but the group has one '
                f"({group['system_outdoor_air_method']}) — building it would "
                'delete the ventilation and the economizer with it')
        else:
            score += 1.0
            matched.append('neither the row nor the group has outdoor air')
    elif row.get('ventilation') is True and not group_has_oa:
        score -= 1.0
        against.append('row builds an outdoor-air system; the group has none')

    if group.get('ventilation_sized') and row.get('family') in (
            'doas', 'doas_pthp', 'mau_ptac'):
        score += 1.0
        matched.append('group is ventilation-sized; row is a DOAS/MAU family')

    # A COIL MEDIUM IS NOT A FUEL, and conflating them inverted this test.
    # Measured: the `vav_reheat` family has NO gas coil at all — 12 rows are
    # 'Hot Water' and 8 'Electric' — because a reheat coil is hydronic or
    # electric and gas reaches it THROUGH A BOILER. A first version asked
    # whether the coil string contained the fuel word, so for a gas-heated
    # building the correct hot-water rows were penalised exactly like the wrong
    # electric ones, and electric won on name order. A hot-water coil fed by a
    # gas boiler is a gas-heated system.
    # One medium, three spellings across the two vocabularies.
    coil_name = (row.get('heating_coil_type') or row.get('heating_type')
                 or row.get('mau_heating_coil_type'))
    coil = str(coil_name or '').lower()
    boiler_fuels = _BOILER_FUELS
    if coil and heat:
        if 'electric' in coil:
            if 'electric' in heat:
                score += 2.0
                matched.append("electric heating coil matches electric "
                               "heating")
            else:
                score -= 1.5
                against.append(f'electric heating coil against {sorted(heat)} '
                               '— no boiler can feed it')
        elif 'water' in coil or 'steam' in coil:
            if heat & boiler_fuels:
                score += 2.0
                matched.append(f'{coil_name!r} coil fed by a '
                               f'{sorted(heat & boiler_fuels)} boiler')
            elif 'electric' in heat:
                # An electric boiler is legal but unusual; mildly against.
                score -= 0.5
                against.append(f'{coil_name!r} coil with '
                               'electric-only heating implies an electric '
                               'boiler')
        elif 'gas' in coil:
            if 'gas' in heat:
                score += 2.0
                matched.append('gas heating coil matches gas heating')
            else:
                score -= 1.5
                against.append(f'gas heating coil against {sorted(heat)}')

    # THE BOILER'S OWN FUEL, which is the field that breaks the tie that cost
    # 75,600 kWh. 'Baseboard gas boiler' and 'Baseboard district hot water'
    # both scored 3.50 on baseboard medium alone, so the alphabetical sort
    # picked DISTRICT for a NaturalGas building — and the generated model
    # carried 75,600 kWh of district heating the original does not use at all.
    # Nine catalogue rows declare `boiler_fuel` and one declares
    # `hw_source: district`; both were being ignored.
    boiler_fuel = _fuel_tokens([row.get('boiler_fuel')]
                               if row.get('boiler_fuel') and family != 'wshp' else [])
    # A heat-pump row's boiler is its BACKUP, and the heat pump explains the
    # group's electricity by itself. Where the group also burns a fuel no
    # catalogue row burns, that fuel is what the backup burns, so the backup
    # is judged against the non-electric fuels alone: an oil-backed heat-pump
    # building otherwise credited the ELECTRIC-backup row with "boiler fuel
    # 'Electricity' matches ['electric', 'oil']" and ranked it first (#244).
    # Scoped to the unbuildable fuels so no score on a fuel the catalogue
    # builds moves; the same credit on a gas-backed building is recorded on
    # #244, not changed here.
    judged = heat
    if row.get('hw_source') == 'awhp' and heat & _NO_CATALOGUE_FUEL:
        judged = heat - {'electric'}
    if boiler_fuel and judged:
        if boiler_fuel & judged:
            score += 2.5
            matched.append(f"boiler fuel {row['boiler_fuel']!r} matches "
                           f'{sorted(judged)}')
        else:
            score -= 2.0
            against.append(f"boiler fuel {row['boiler_fuel']!r} against "
                           f'{sorted(judged)}')

    # A condensing boiler is this row's defining equipment (D-120, #291), and
    # the facts carry no boiler efficiency, so it is never established here.
    # Larger than the +2.5 its explicit `boiler_fuel` earns, so its
    # conventional twin outranks it on every group.
    if row.get('boiler_type') == 'condensing':
        score -= 3.0
        against.append('this row builds condensing boilers; the group facts '
                       'cannot establish one')

    # A district source is a different PLANT, not a different efficiency, so
    # proposing one for a building that fires its own boiler introduces an
    # energy stream the original has none of.
    if row.get('hw_source') == 'district':
        if 'district' in heat:
            score += 2.5
            matched.append('district hot water matches district heating')
        else:
            score -= 3.0
            against.append(
                f'row is DISTRICT hot water but the group heats with '
                f'{sorted(heat) or "nothing"} — this would introduce a '
                'purchased-heat stream the building does not have')
    if row.get('chw_source') == 'district' and 'district' not in cool:
        score -= 3.0
        against.append('row is district chilled water; the group is not')

    if row.get('needs_boiler') and heat & _BOILER_FUELS:
        score += 0.5
        matched.append(f'row needs a boiler; group heats with {sorted(heat)}')
    elif row.get('needs_boiler') and heat:
        score -= 0.5
        against.append(f'row needs a boiler; group heats with {sorted(heat)}')

    # FIX: `cooled` is a UNION of loop and zonal cooling, and treating it as
    # loop cooling gave a DX rooftop to a loop with no cooling coil at all.
    # Measured on `Office_pre-1960`'s four-zone loop: supply path is OA system
    # -> Coil:Heating:Water -> CV fan, NO cooling coil, and its
    # `cooling_energy_types: ['Electricity']` comes from two zonal PTACs.
    # `loop_dx_cooling` is the fact that says whether the LOOP cools, and the
    # scorer never read it.
    # THE PRIMARY ERROR, named independently by two agent reads (2026-11-04).
    # `heating_energy_types` is the fuel resolved THROUGH the plant, so every
    # Gagetown central loop reads ['NaturalGas'] while its coil is a
    # `Coil:Heating:Water` — measured, all four loops: fuel=['NaturalGas'],
    # media=['hydronic']. Scoring the fuel alone let a direct-gas burner take
    # +2.0 for "gas coil matches gas heating" on a hydronic model, which is how
    # a row that substitutes the heating MEDIUM could win.
    media = set(group.get('supply_heating_media') or ())
    row_media = _row_heating_media(row)
    if media and row_media:
        shared = media & row_media
        if shared:
            score += 2.0
            matched.append('the loop heats with a '
                           f"{'/'.join(sorted(shared))} coil and so does "
                           'this row')
        else:
            score -= 2.5
            against.append(
                f"the loop's own heating coil is {'/'.join(sorted(media))}, "
                'but this row heats the air handler with '
                f"{'/'.join(sorted(row_media))} — that substitutes the "
                'heating MEDIUM, not just the equipment')

    # A composite carries almost no fields of its own: its behaviour is in
    # `parts`. Scoring it on absent fields would mark it down for every fact
    # it delegates, so the parts are inspected for the two that decide
    # layering — does anything cool, and does anything serve the zones.
    #
    # MERGING the parts' fields into one effective row was tried and REVERTED
    # (2026-11-04). It works mechanically — nine fields gained — but the
    # catalogue keeps loop-side and zone-side coils in one namespace
    # (`mau_heating_coil_type` beside `heating_type` and `fan_coil_type`), so
    # a merged row cannot say WHICH SIDE a coil is on. The scorer then read
    # the fan coils' cooling as cooling on the air handler and the two parts'
    # coils as one confused medium, and `DOAS with fan coil chiller with
    # boiler` scored -3.5 against a group that IS a DOAS loop with fan coils,
    # on three objections that were all false.
    #
    # Scoring a composite on its parts therefore needs the facts and the row
    # fields SPLIT by side — loop coil vs zone coil — which is a change to the
    # scoring model, not a merge. Until then a composite earns the layering
    # credit below and nothing from the field checks, so it is reachable and
    # honestly ranked rather than confidently wrong.
    if row.get('family') == 'composite' and row.get('parts'):
        part_families, part_zonal = _composite_shape(row)
        if zonal and part_zonal:
            shared_zonal = zonal & part_zonal
            if shared_zonal:
                score += 2.5
                matched.append(
                    'the group is served by '
                    f"{'/'.join(sorted(shared_zonal))} at the zone AND this "
                    'row builds it as a part, so it is not dropped')
            else:
                score -= 1.0
                against.append(
                    f"the group has {'/'.join(sorted(zonal))} at the zone; "
                    f"this row's parts build {'/'.join(sorted(part_zonal))}")
        elif zonal and not part_zonal:
            score -= 1.0
            against.append('this row builds no zone equipment, so the '
                           f"group's {'/'.join(sorted(zonal))} would be "
                           'dropped')
        if loop_cools and 'evap_cooler' in part_families:
            score -= 1.5
            against.append('the loop has DX cooling; this row cools '
                           'evaporatively, which is a different machine')

    # Heat recovery, #214. Two rows can differ ONLY by this
    # (`PVAV with gas boiler reheat` and `... and plate HRV`), so a scorer
    # blind to it picks by tie-break — and it picked the HRV variant for a
    # loop carrying no heat exchanger, adding a device worth 48.64 GJ/yr of
    # recovery to a building that has none.
    #
    # Asymmetric deliberately. Building recovery a loop has no evidence of
    # adds equipment to the model, so it is marked down. The reverse —
    # omitting recovery the loop HAS — is a smaller fidelity loss and the
    # catalogue may carry no equivalent row with it, so it is reported rather
    # than punished as hard.
    row_recovers = bool(row.get('needs_erv'))
    group_recovers = group.get('loop_heat_recovery') is True
    if row_recovers and not group_recovers:
        score -= 2.5
        against.append('this row builds HEAT RECOVERY, but the loop carries '
                       'no air-to-air heat exchanger — that adds a device the '
                       'building does not have')
    elif row_recovers and group_recovers:
        score += 2.0
        matched.append('the loop recovers heat and so does this row')
    elif group_recovers and not row_recovers:
        score -= 1.0
        against.append('the loop recovers heat; this row does not')

    cooling_medium = str(row.get('cooling_type') or '').lower()
    # A DX air loop is not a chilled-water one. Credited on any cooled group,
    # the DX packaged VAV rows out-scored the chilled-water VAV row on its own
    # building (Fable, review of #252: 11.5 against 10.5). Only the five DX
    # `vav_reheat` rows carry `cooling_type: dx`, so only their scores move.
    loop_chilled_water_only = (group.get('loop_hydronic_cooling_supply') is True
                               and group.get('loop_dx_cooling') is not True)
    if cool and cooling_medium == 'dx' and loop_chilled_water_only:
        score -= 1.0
        against.append("row cools its air loop with DX; the group's air loop "
                       'cools with chilled water')
    elif cool and cooling_medium:
        score += 1.0
        matched.append(f'row cooling type {row["cooling_type"]!r}')
    if cool:
        if row.get('needs_chiller') or row.get('chiller_type'):
            score += 0.5
            matched.append('group is cooled; row carries a chiller')
        elif 'electric' in cool:
            score += 0.5
            matched.append('group cools electrically; row is DX-capable')
    elif row.get('needs_chiller'):
        score -= 1.0
        against.append('row needs a chiller; group is not cooled')

    # A fuel the catalogue cannot build. Every row substitutes it, so every
    # row says so and pays the same amount: the penalty ranks nothing, it
    # keeps an oil- or coal-fired group from being offered a candidate with
    # nothing against it (#244).
    unbuilt = heat & _NO_CATALOGUE_FUEL
    if unbuilt:
        score -= 2.0
        against.append(f'the group burns {sorted(unbuilt)}; no catalogue '
                       'system burns it, so building this row substitutes '
                       'the fuel')

    # #259: four facts the rows added for systems the catalogue could not
    # express differ by. Each is scored only where the row states the
    # property, except the PTAC test, which is the shape both families claim.
    score += _score_259(row, group, zonal, heat, matched, against)
    score += _score_air_loop(row, group, matched, against)

    # Provenance, as a TIEBREAK and nothing more. Six rows carry
    # `origin: campus` and were curated from the project these archetypes come
    # from, so they are a better first guess for a campus model — but a
    # provenance tag is not evidence about the equipment, so it cannot
    # outweigh a fact.
    if row.get('origin') == 'campus':
        score += 0.25
        matched.append("row origin is 'campus' (tiebreak only)")

    return score, matched, against


def _group_has_air_loop(group):
    """An air loop serves the group.

    `has_air_loop` states it (#220). Facts without the key — a recipe written
    before it existed, or hand-written facts — keep the older inference: an
    outdoor-air system or a terminal on a loop. That inference misses a loop
    with no outdoor air whose terminal classify does not recognise, which is
    why the stated fact is preferred."""
    if 'has_air_loop' in group:
        return group['has_air_loop'] is True
    return (group.get('system_outdoor_air_method') is not None
            or str(group.get('terminal_type') or 'none') != 'none')


#: Catalogue families whose builders make NO air loop: zone equipment and
#: plant only. A composite builds one when any of its parts does.
#: Mirrored from the builders and pinned by
#: `test_suggester_self_consistency.py`, which builds every row and fails if
#: this disagrees with the air loops the row actually makes.
_LOOPLESS_FAMILIES = frozenset({'baseboards', 'unit_heaters', 'vrf', 'wshp',
                                'zone_ervs', 'zone_terminal'})


def _row_builds_air_loop(row):
    """Whether building `row` makes at least one air loop."""
    if row.get('family') == 'composite' and row.get('parts'):
        families, _ = _composite_shape(row)
        return bool(families - _LOOPLESS_FAMILIES - {'composite'})
    return row.get('family') not in _LOOPLESS_FAMILIES


def _score_air_loop(row, group, matched, against):
    """Score a row's air loop against whether the group HAS one (#220).

    Scored only where the group STATES `has_air_loop`: absent, never
    defaulted. Asymmetric, as heat recovery is (#214). A row that builds a
    central loop for a group with none invents an air handler and its fan
    energy — the PTAC zones of `Office_pre-1960` gained a make-up air unit
    this way, and a WSHP or VRF building with no loop was handed a DOAS
    composite. Omitting a loop the group has is a fidelity loss the
    catalogue may offer no row without, so it is marked down more softly.
    """
    if 'has_air_loop' not in group:
        return 0.0
    builds = _row_builds_air_loop(row)
    if builds and group['has_air_loop'] is not True:
        against.append('this row builds a central AIR LOOP, but the group has '
                       'none — that invents an air handler and its fan energy')
        return -4.0
    if not builds and group['has_air_loop'] is True:
        against.append('the group has an air loop; this row builds none')
        return -1.5
    return 0.0


def _score_259(row, group, zonal, heat, matched, against):
    """The scoring the #259 rows need, returned as a score delta.

    - 100% outdoor air (`row_facts.full_outdoor_air`): scored on the rows
      that state `all_outdoor_air` and, since D-138, on the fan-coil rows
      whose make-up air unit is built that way, against classify's
      `loop_full_outdoor_air`. Without it each row TIED its
      mixed-air twin and the legacy-name tiebreak gave every 100%-OA building
      to the twin.
    - A ventilation-only DOAS (`heating_type: 'None'`, `cooling: False`):
      scored on whether the group's loop has any coil. It tied the electric
      DOAS on its own building.
    - The DX heat pump of a `heat_source: 'ashp'` packaged unit: no rule
      credited it, so an electric-resistance rooftop unit outscored the heat
      pump on a heat-pump building by the +2 its explicit coil field earns.
      Its backup fuel is read the same way.
    - Parallel fan-powered boxes (`terminal_type: 'parallel_piu'`), against
      classify's `terminal_type`, so a VAV-box building is not handed them.
    - Stand-alone PTACs (`zone_terminal`) against PTACs behind a make-up air
      unit (`mau_ptac`): `_ZONAL_FAMILY` credits 'ptac' to `mau_ptac` only,
      so a building of self-ventilating PTACs with NO air loop picked the
      make-up air row, which adds a loop the building does not have.
    """
    score = 0.0
    if row_facts.full_outdoor_air(row) and 'loop_full_outdoor_air' in group:
        if group['loop_full_outdoor_air'] is True:
            score += 2.5
            matched.append('the loop runs on 100% outdoor air and so does this row')
        else:
            score -= 3.0
            against.append('this row runs on 100% outdoor air; the loop mixes '
                           'return air')

    if (row.get('family') == 'doas' and str(row.get('heating_type')) == 'None'
            and row.get('cooling') is False):
        loop_coil = (bool(group.get('supply_heating_media'))
                     or group.get('loop_dx_cooling') is True
                     or group.get('loop_hydronic_cooling_supply') is True)
        if _group_has_air_loop(group) and not loop_coil:
            score += 2.0
            matched.append('the loop has no heating or cooling coil; this row '
                           'delivers untempered outdoor air')
        else:
            score -= 3.0
            against.append('this row has no heating or cooling coil; the '
                           "group's loop tempers its air, or there is no loop")

    if row.get('heat_source') == 'ashp':
        dx_heat_pump = (group.get('heat_pump') is True
                        and group.get('hydronic_heat_pump') is not True)
        if dx_heat_pump:
            score += 2.5
            matched.append('the group heats with a DX heat pump and so does this row')
        else:
            score -= 3.0
            against.append('this row heats with a DX heat pump; none is '
                           'established in the group')
        # The backup coil is on the LOOP, so the loop's own coil media decide
        # it where classify recorded them: a gas boiler feeding hot-water
        # baseboards puts gas in the group's fuels without the loop burning
        # any. The fuels are the fallback for facts without the media.
        gas_backup = str(row.get('supp_htg_fuel', 'Electric')) in ('Gas', 'NaturalGas')
        media = set(group.get('supply_heating_media') or ())
        loop_burns = 'combustion' in media if media else 'gas' in heat
        if gas_backup and not loop_burns:
            score -= 1.5
            against.append("this row's backup coil burns gas; the loop burns none")
        elif not gas_backup and loop_burns:
            score -= 1.5
            against.append("this row's backup coil is electric; the loop burns gas")

    if row.get('terminal_type') == 'parallel_piu':
        if facts_terminal(group) == 'parallel_piu_reheat':
            score += 2.0
            matched.append('the group has parallel fan-powered boxes and so does this row')
        else:
            score -= 2.0
            against.append('this row builds parallel fan-powered boxes; the '
                           f'group terminal is {facts_terminal(group)!r}')

    if 'ptac' in zonal and not _group_has_air_loop(group):
        if row.get('family') == 'zone_terminal' and row.get('unit_type') == 'ptac':
            score += 3.0
            matched.append('self-ventilating PTACs and no air loop; this row '
                           'builds stand-alone PTACs')
        elif row.get('family') == 'mau_ptac' and 'has_air_loop' not in group:
            # Where the group states `has_air_loop`, `_score_air_loop` marks
            # down every row that adds a loop, this one included.
            score -= 2.0
            against.append('the group has no air loop; this row adds a make-up '
                           'air unit')
    return score


def identify_candidates(group, *, limit=3):
    """Ranked catalogue candidates for one zone group's descriptive facts.

    :param group: a zone group from `hvac_section`, resolved or not. A group
        that is already resolved returns no candidates — there is nothing to
        guess.
    :returns: a list of ``{'system', 'family', 'score', 'matched',
        'against'}``, best first, or ``[]`` when the group is unconditioned or
        no family could be proposed.
    """
    if group.get('resolved'):
        return []
    facts = group.get('descriptive') or group
    guess = facts.get('family_guess')
    families = FAMILY_CANDIDATES.get(guess)
    if not families:
        return []

    scored = []
    for row in catalog.rows():
        if row.get('family') not in families:
            continue
        score, matched, against = _score(row, facts)
        scored.append({'system': row['id'], 'legacy_name': row['legacy_name'],
                       'family': row.get('family'),
                       'origin': row.get('origin'), 'score': round(score, 2),
                       'matched': matched, 'against': against})
    # Ties keep breaking on the immutable LEGACY name, so the rename cannot
    # reorder a tie (Astra, taxonomy review finding 3).
    scored.sort(key=lambda c: (-c['score'], c['legacy_name']))
    return scored[:limit]


def suggest(section, *, limit=3):
    """Add `candidates` to every unresolved group of an `hvac_section`.

    The section is returned CHANGED IN PLACE for convenience, but nothing is
    marked resolved and no `system` key is written: a candidate stays a
    candidate until something outside this module accepts it.
    """
    for group in section.get('zone_groups', []):
        if group.get('resolved'):
            continue
        candidates = identify_candidates(group, limit=limit)
        group['candidates'] = candidates
        group['candidate_note'] = (
            'RANKED GUESSES, not identifications. classify.py establishes '
            'that structural identification cannot be made reliable because '
            'the facts needed are destroyed before the coil scan runs. Each '
            'candidate carries what matched and what did not; a caller must '
            'accept one explicitly, and building from it is audited as a '
            'candidate.' if candidates else
            'no candidate: the group is unconditioned, or its family_guess '
            'proposes no catalogue family.')
    return section
