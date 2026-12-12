"""Private unmet-hours comparison logic for the NECB determination paths.

This module computes the per-block and Facility-row criteria. Simulation,
capacity iteration, audit entries, and report orchestration remain in
``necb.path``.
"""

from __future__ import annotations

from btap._compat import ruby_round

HEATING_UNMET_LIMIT_H = 100.0
COOLING_UNMET_LIMIT_H_8_4_4 = 100.0


def minimum_cooling_allowance_h(ruleset):
    """The absolute floor, in hours, under 8.4.1.2.(4)'s cooling allowance.

    Every edition declares this: 2025 allows +10% of the reference or 20 h,
    whichever is greater; 2020's wording has no floor and declares 0.0. A
    missing key raises rather than defaulting.
    """
    return float(ruleset.rules("umbrella")["unmet_cooling"]
                 ["minimum_allowance_h"])


def cooling_reference_basis(ruleset):
    """What 8.4.1.2.(4) compares a proposed cooled block against."""
    basis = ruleset.rules("umbrella")["unmet_cooling"]["reference_basis"]
    if basis not in ("thermal_block", "building"):
        raise ValueError(
            f"{ruleset.id}: unmet_cooling.reference_basis {basis!r} is not "
            "'thermal_block' or 'building'")
    return basis


def conditioned_scope(report):
    """Return normalized block presence facts, or None when not recorded."""
    scope = report.get("conditioned_blocks")
    if not isinstance(scope, dict):
        return None
    return {mode: {str(name).upper() for name in (scope.get(mode) or ())}
            for mode in ("heating", "cooling")}


def _block_rows(report, label):
    return {str(name).upper(): (hours or {}) for name, hours in
            (report[label].get("zone_unmet_occupied_hours") or {}).items()}


def _per_block_gaps(scope, p_rows, r_rows):
    """Why per-block comparison cannot be made, or [] when it can."""
    if scope is None:
        return ["the run carries no per-block presence record "
                "(conditioned_blocks)"]
    gaps = [f"the {label} building has no per-block unmet-hours rows"
            for label, rows in (("proposed", p_rows), ("reference", r_rows))
            if not rows]
    if gaps:
        return gaps
    for mode in ("heating", "cooling"):
        for label, rows in (("proposed", p_rows), ("reference", r_rows)):
            missing = sorted(name for name in scope[mode]
                             if rows.get(name, {}).get(mode) is None)
            if missing:
                gaps.append(f"{mode} block(s) with no {label} {mode} "
                            f"unmet-hours row: {', '.join(missing)}")
    return gaps


def _cooling_limits(ruleset, cooled, r_rows):
    """Return each cooled block's allowable hours and the reference basis."""
    floor = minimum_cooling_allowance_h(ruleset)
    cooled = sorted(cooled)
    if not cooled:
        return {}, None
    reference_h = max(float(r_rows[name]["cooling"]) for name in cooled)
    if cooling_reference_basis(ruleset) == "building":
        limit = reference_h + max(reference_h * 0.10, floor)
        return {name: limit for name in cooled}, reference_h
    limits = {}
    for name in cooled:
        ref_h = float(r_rows[name]["cooling"])
        limits[name] = ref_h + max(ref_h * 0.10, floor)
    return limits, reference_h


def unmet_status(report, ruleset):
    """Compute reference-path (3)/(4) status without audit side effects."""
    scope = conditioned_scope(report)
    p_rows = _block_rows(report, "proposed")
    r_rows = _block_rows(report, "reference")
    gaps = _per_block_gaps(scope, p_rows, r_rows)
    if gaps:
        status = facility_status(report, ruleset)
        status.update(basis="facility", fallback=gaps)
        return status

    def worst(rows, mode):
        return max((float(rows[name][mode]) for name in scope[mode]),
                   default=0.0)

    heating_failures = {
        label: {name: float(rows[name]["heating"])
                for name in sorted(scope["heating"])
                if float(rows[name]["heating"]) > HEATING_UNMET_LIMIT_H}
        for label, rows in (("proposed", p_rows), ("reference", r_rows))}
    proposed_heating_ok = not heating_failures["proposed"]
    reference_heating_ok = not heating_failures["reference"]

    cooling_vacuous = (report["proposed"].get("mechanical_cooling") is False
                       or not scope["cooling"])
    limits, reference_cooling_h = ({}, None) if cooling_vacuous else (
        _cooling_limits(ruleset, scope["cooling"], r_rows))
    cooling_failures = {
        name: {"proposed_h": float(p_rows[name]["cooling"]),
               "limit_h": ruby_round(limit, 2)}
        for name, limit in sorted(limits.items())
        if float(p_rows[name]["cooling"]) > limit}
    cooling_ok = cooling_vacuous or not cooling_failures

    def excess(rows, mode, block_limits):
        return {name: max(0.0, float(rows[name][mode]) - limit)
                for name, limit in block_limits.items()}

    heating_limits = {name: HEATING_UNMET_LIMIT_H for name in scope["heating"]}
    excess_by_block = {
        "proposed": {"heating": excess(p_rows, "heating", heating_limits),
                     "cooling": excess(p_rows, "cooling", limits)},
        "reference": {"heating": excess(r_rows, "heating", heating_limits),
                      "cooling": {}}}
    excess_h = {label: {mode: sum(blocks.values()) for mode, blocks in modes.items()}
                for label, modes in excess_by_block.items()}

    return {"basis": "thermal_block", "fallback": [], "excess_h": excess_h,
            "excess_by_block": excess_by_block,
            "cooling_reference_basis": cooling_reference_basis(ruleset),
            "heated_blocks": len(scope["heating"]),
            "cooled_blocks": len(scope["cooling"]),
            "proposed_heating_h": worst(p_rows, "heating"),
            "reference_heating_h": worst(r_rows, "heating"),
            "proposed_cooling_h": (None if cooling_vacuous
                                   else worst(p_rows, "cooling")),
            "reference_cooling_h": reference_cooling_h,
            "heating_failures": heating_failures,
            "cooling_failures": cooling_failures,
            "cooling_limits": limits,
            "allowance": max(float(reference_cooling_h or 0.0) * 0.10,
                             minimum_cooling_allowance_h(ruleset)),
            "indeterminate": False,
            "proposed_heating_ok": proposed_heating_ok,
            "reference_heating_ok": reference_heating_ok,
            "heating_ok": proposed_heating_ok and reference_heating_ok,
            "cooling_ok": cooling_ok, "cooling_vacuous": cooling_vacuous,
            "all_ok": (proposed_heating_ok and reference_heating_ok
                       and cooling_ok)}


def eui_status(report):
    """Compute 8.4.4-path (3)/(4)(a) status without audit side effects."""
    section = report["proposed"]
    blocks = section.get("zone_unmet_occupied_hours") or {}
    cooled_map = {str(k).upper(): bool(v) for k, v in
                  (section.get("zone_mechanical_cooling") or {}).items()}
    unplaceable = list(section.get("unplaceable_cooling") or [])

    heating_failures, heating_unreadable = {}, set()
    for name, hours in blocks.items():
        value = (hours or {}).get("heating")
        if value is None:
            heating_unreadable.add(name)
            continue
        if float(value) > HEATING_UNMET_LIMIT_H:
            heating_failures[name] = float(value)
    heating_known = bool(blocks) and not heating_unreadable
    heating_ok = heating_known and not heating_failures

    building_has_cooling = section.get("mechanical_cooling") is not False
    rows = {str(name).upper(): name for name in blocks}
    cooled_names = sorted(name for name, is_cooled in cooled_map.items()
                          if is_cooled)
    cooled_blocks = len(cooled_names)

    cooling_failures, cooling_unreadable, unattributed = {}, set(), set()
    unmeasured = set()
    for name in rows:
        if name not in cooled_map:
            unattributed.add(rows[name])
    for upper in cooled_names:
        original = rows.get(upper)
        if original is None:
            unmeasured.add(upper)
            continue
        value = (blocks[original] or {}).get("cooling")
        if value is None:
            cooling_unreadable.add(original)
            continue
        if float(value) > COOLING_UNMET_LIMIT_H_8_4_4:
            cooling_failures[original] = float(value)

    cooling_vacuous = (not building_has_cooling
                       or (not unplaceable and cooled_blocks == 0
                           and not unattributed))
    cooling_known = cooling_vacuous or (
        bool(blocks) and bool(cooled_map) and not unplaceable
        and not unattributed and not cooling_unreadable and not unmeasured)
    cooling_ok = cooling_vacuous or (cooling_known and not cooling_failures)

    return {"blocks": len(blocks),
            "cooled_blocks": cooled_blocks,
            "heating_failures": heating_failures,
            "cooling_failures": cooling_failures,
            "heating_unreadable": sorted(heating_unreadable),
            "cooling_unreadable": sorted(cooling_unreadable),
            "unattributed_blocks": sorted(unattributed),
            "unmeasured_cooled_blocks": sorted(unmeasured),
            "unplaceable_cooling": sorted(unplaceable),
            "worst_heating_h": max(
                (float((h or {}).get("heating") or 0.0)
                 for h in blocks.values()), default=None),
            "cooling_vacuous": cooling_vacuous,
            "heating_known": heating_known,
            "cooling_known": cooling_known,
            "heating_ok": heating_ok,
            "cooling_ok": cooling_ok,
            "all_ok": heating_ok and cooling_ok}


def facility_status(report, ruleset):
    """Compute the Facility-row fallback when per-block evidence is absent."""
    def dig(section, key):
        return (report[section].get("unmet_occupied_hours") or {}).get(key)

    proposed_heating_h = dig("proposed", "heating")
    reference_heating_h = dig("reference", "heating")
    proposed_cooling_h = dig("proposed", "cooling")
    reference_cooling_h = dig("reference", "cooling")

    allowance = max(float(reference_cooling_h or 0.0) * 0.10,
                    minimum_cooling_allowance_h(ruleset))
    proposed_heating_ok = (proposed_heating_h is not None
                           and proposed_heating_h <= HEATING_UNMET_LIMIT_H)
    reference_heating_ok = (reference_heating_h is not None
                            and reference_heating_h <= HEATING_UNMET_LIMIT_H)

    cooling_vacuous = report["proposed"].get("mechanical_cooling") is False
    cooling_ok = cooling_vacuous or (
        proposed_cooling_h is not None and reference_cooling_h is not None
        and proposed_cooling_h <= reference_cooling_h + allowance)
    indeterminate = (
        proposed_heating_h is None or reference_heating_h is None
        or (not cooling_vacuous
            and (proposed_cooling_h is None or reference_cooling_h is None)))

    return {"proposed_heating_h": proposed_heating_h,
            "reference_heating_h": reference_heating_h,
            "proposed_cooling_h": proposed_cooling_h,
            "reference_cooling_h": reference_cooling_h,
            "allowance": allowance, "indeterminate": indeterminate,
            "proposed_heating_ok": proposed_heating_ok,
            "reference_heating_ok": reference_heating_ok,
            "heating_ok": proposed_heating_ok and reference_heating_ok,
            "cooling_ok": cooling_ok, "cooling_vacuous": cooling_vacuous,
            "all_ok": (proposed_heating_ok and reference_heating_ok
                       and cooling_ok)}
