"""Ground-method preparation for the NECB reference envelope.

The CodePath hook remains in ``necb.path`` so the pipeline phase order and
coverage pointer stay stable. This module owns the ground-floor inventory,
method-neutral gate, and symmetric method preparation.
"""

from __future__ import annotations

import math

from btap._compat import opt


def _ground_class_floors(model, prescriptive):
    """Every in-envelope ground-class floor, embedded status disregarded.

    The ordinary-floor inventory below is for the perimeter-strip machinery,
    which legitimately skips embedded floors. This one is for questions that
    apply to any ground floor regardless of what is embedded in it — whether a
    reference can be built in the submitted method at all.
    """
    from btap._compat import sorted_by_name

    floors = []
    for surface in sorted_by_name(model.getSurfaces()):
        if (surface.surfaceType() != "Floor"
                or prescriptive.boundary_of(surface) != "ground"):
            continue
        space = opt(surface.space())
        if space is None or prescriptive.inside_envelope(space):
            floors.append(surface)
    return floors


def _ordinary_ground_floors(model, inventory, prescriptive):
    from btap._compat import sorted_by_name

    floors = []
    for surface in sorted_by_name(model.getSurfaces()):
        if (surface.surfaceType() != "Floor"
                or prescriptive.boundary_of(surface) != "ground"
                or inventory.status(surface.nameString()) != "ordinary"):
            continue
        space = opt(surface.space())
        if space is None or prescriptive.inside_envelope(space):
            floors.append(surface)
    return floors


def _ground_floor_input_defects(model, floors, measured, foundations):
    coincident = {
        row["floor"]: row["coincident_surfaces"]
        for row in foundations.coincident_surfaces(model, floors)
    }
    defects = []
    for surface in floors:
        name = surface.nameString()
        boundary = surface.outsideBoundaryCondition()
        perimeter = measured["perimeters"].get(name)
        reasons = []
        if name in coincident:
            reasons.append(
                "the Ground claim contradicts an exact co-planar surface: "
                + ", ".join(
                    f"{row['surface']!r} ({row['surface_type']}, boundary "
                    f"{row['boundary_condition']!r})"
                    for row in coincident[name]
                ))
        if perimeter is None:
            reasons.append(f"could not measure the exposed perimeter of {name!r}")
        elif not math.isfinite(perimeter):
            reasons.append(
                f"exposed perimeter for {name!r} is {perimeter}, which is not "
                "a finite length")

        if reasons:
            defects.append({
                "floor": name,
                "boundary_condition": boundary,
                "exposed_perimeter_m": perimeter,
                "reasons": reasons,
            })
            continue

        # A confirmed zero edge has a zero strip fraction. Construction
        # compatibility is immaterial because no reference change is needed.
        if perimeter <= foundations.TOLERANCE_M:
            continue

        if boundary == "Foundation":
            if opt(surface.adjacentFoundation()) is None:
                reasons.append(
                    "boundary condition 'Foundation' has no adjacent "
                    "FoundationKiva object")
        elif boundary == "Ground":
            reasons.extend(foundations.kiva_blockers(
                surface, check_layers=False))
            construction = opt(surface.construction())
            layered = (
                None if construction is None
                else opt(construction.to_LayeredConstruction())
            )
            conductance = (
                None if layered is None
                else opt(layered.thermalConductance())
            )
            if construction is None:
                reasons.append("no construction assigned")
            elif layered is None:
                reasons.append(
                    "construction is not layered, so its slab-field U cannot "
                    "be established")
            elif (conductance is None or not math.isfinite(conductance)
                  or conductance <= 0):
                reasons.append(
                    f"construction conductance {conductance!r} is not a "
                    "finite positive value")
            area = float(surface.grossArea())
            if not math.isfinite(area) or area <= 0:
                reasons.append(
                    f"floor area {area!r} m2 is not a finite positive area")
        elif boundary not in (
                "GroundFCfactorMethod", "GroundSlabPreprocessorAverage"):
            reasons.append(
                f"boundary condition {boundary!r} is not a supported ground "
                "method")

        if reasons:
            defects.append({
                "floor": name,
                "boundary_condition": boundary,
                "exposed_perimeter_m": perimeter,
                "reasons": reasons,
            })
    return defects


def _record_ground_method_limit(run, floors, record_target_not_established):
    if not floors:
        return
    blocked = {
        "reason": "ground_method_not_supported",
        "ground_model": run.opts.get("ground_model", "kiva"),
        "floors": [row["floor"] for row in floors],
        "surfaces": floors,
    }
    record_target_not_established(run, blocked)
    with run.audit.with_building(None):
        run.audit.warn(
            "prepare",
            "NO BUILDING ENERGY TARGET can be established for one or more "
            "valid submitted foundation methods because BTAP has no validated "
            "translation from NECB assembly U-values and insulation extent "
            "to their whole-foundation factors; the methods are preserved "
            "and any completed energies are diagnostic",
            inputs=blocked, article="8.4.1.1.(1)", ruling="D-32")


def _rollback_kiva_conversion(surface, original_construction):
    converted = opt(surface.construction())
    surface.setConstruction(original_construction)
    if converted is None or converted.handle() == original_construction.handle():
        return
    layered = opt(converted.to_LayeredConstruction())
    layers = list(layered.layers()) if layered is not None else []
    converted.remove()
    for layer in layers:
        if layer.directUseCount() == 0:
            layer.remove()


def _raise_ground_strip_preflight(audit, mode, unrepresented):
    blocked = {
        "reason": "ground_input_defect",
        "ground_model": mode,
        "floors": [row["floor"] for row in unrepresented],
        "surfaces": unrepresented,
    }
    audit.warn(
        "prepare",
        "PREFLIGHT FAILED — the building energy target cannot be established: "
        "one or more ordinary ground-contact floors with an exposed or "
        "unmeasurable slab edge has method-neutral geometry, adjacency or "
        "construction data from which no lawful reference representation can "
        "be derived; 8.4.1.1.(1) requires a complete building energy target",
        inputs=blocked, article="8.4.1.1.(1)", ruling="D-32")
    details = []
    for row in unrepresented:
        perimeter = row["exposed_perimeter_m"]
        perimeter_text = (
            "unmeasurable"
            if perimeter is None
            else f"{perimeter!r} m"
        )
        details.append(
            f"  - {row['floor']!r}: boundary "
            f"{row['boundary_condition']!r}, exposed perimeter "
            f"{perimeter_text}; {'; '.join(row['reasons'])}")
    from btap.codes import compliance

    raise compliance.PreflightError(
        "ground-strip pre-flight FAILED: the reference target cannot derive "
        f"a lawful ground representation for {len(unrepresented)} floor(s):\n"
        + "\n".join(details)
        + "\nFix: correct each listed floor's boundary, parent space, geometry "
          "or missing/unusable construction. Correct a false Ground tag to "
          "its real adjacency instead of inventing a foundation; choosing a "
          "different BTAP ground mode cannot repair an input defect.")


def prepare_model(run, record_target_not_established):
    """Prepare ground floors after HDD resolution and before any sizing.

    Kiva remains the higher-fidelity symmetric method. A valid simple-Ground
    floor that Kiva cannot represent stays simple on both sides; the reference
    uses D-32's equivalent-UA approximation. Whole-foundation factor methods
    are preserved but withhold the determination until a validated NECB
    translation exists.
    """
    from btap.codes.necb import envelope
    from btap.codes.necb.envelope.rules import _ground_floor_extent
    from btap.modeling.envelope import constructions as modeling_constructions
    from btap.modeling.envelope import foundations

    proposed = run.proposed
    audit = run.audit
    mode = run.opts.get("ground_model", "kiva")
    inventory = envelope.prescriptive._embedded_floor_inventory(proposed)
    run.state["embedded_floor_inventory"] = inventory
    floors = _ordinary_ground_floors(
        proposed, inventory, envelope.prescriptive)
    run.state["ground_floor_perimeters"] = {}
    # The method limitation is NOT restricted to ordinary floors. `floors`
    # excludes embedded and unresolved-embedded floors because they need no
    # perimeter strip — but whether a reference can be built in the SUBMITTED
    # method at all is a different question, and 8.4.1.1.(1) asks it of every
    # ground floor. An embedded floor's requirement is 3.2.3.3.(4)(b) full-area
    # insulation; if BTAP cannot express that in the submitted method, the
    # target omits a required component exactly as it does for an ordinary
    # floor. Built from every ground-class floor in the envelope, so an
    # exposed embedded factor floor no longer gets a verdict in silence.
    # Fable's `300`, attributed to #134.
    method_limits = [
        {
            "floor": surface.nameString(),
            "boundary_condition": surface.outsideBoundaryCondition(),
            "embedded_status": inventory.status(surface.nameString()),
            "reason": (
                "a validated NECB reference applier for this whole-foundation "
                "method is not implemented"
            ),
        }
        for surface in _ground_class_floors(proposed, envelope.prescriptive)
        if surface.outsideBoundaryCondition() in (
            "GroundFCfactorMethod", "GroundSlabPreprocessorAverage")
    ]

    extent = _ground_floor_extent(
        ruleset=run.ruleset, hdd=run.hdd, embedded_system=False)
    if extent["extent"] != "perimeter_strip":
        _record_ground_method_limit(
            run, method_limits, record_target_not_established)
        return
    if not floors:
        # The method limitation must STILL be recorded here. `floors` is the
        # ORDINARY list, while `method_limits` is now built from every
        # ground-class floor, so a model whose ground floors are all embedded
        # or unresolved has an empty `floors` and a non-empty limitation at
        # once. Returning without recording gave that model a verdict in
        # silence while the prescriptive pass warned the target was not
        # established — the contradiction this change exists to remove, by the
        # one route it did not test. Fable's `302`, probe B4.
        _record_ground_method_limit(
            run, method_limits, record_target_not_established)
        return

    measured = foundations.exposed_perimeters(proposed, floors)
    run.state["ground_floor_perimeters"] = dict(measured["perimeters"])
    defects = _ground_floor_input_defects(
        proposed, floors, measured, foundations)
    if defects:
        with audit.with_building("input model"):
            _raise_ground_strip_preflight(audit, mode, defects)
    # Only a floor whose prescribed treatment IS the strip can be excused by a
    # zero edge. An embedded floor takes full area under 3.2.3.3.(4)(b)
    # whatever its edge measures, so it stays on the list — the same
    # distinction `prescriptive._assign_ground_floor` draws. A floor absent
    # from `measured` was never measured and is not a measured zero.
    # Drop a floor ONLY when all three hold: its prescribed treatment is the
    # strip, its edge was actually measured, and that measurement is a zero.
    #
    # Each clause carries weight. An embedded floor takes full area under
    # 3.2.3.3.(4)(b), so a zero edge excuses nothing — and it is never in
    # `measured` anyway, because that is computed from ordinary floors alone,
    # so a `.get(..., 0.0)` default would silently treat every embedded floor
    # as zero-edge. And an ABSENT measurement is not a measured zero: the same
    # distinction `prescriptive._assign_ground_floor` draws, which Fable's Z3
    # mutation caught there.
    perimeters = measured["perimeters"]
    method_limits = [
        row for row in method_limits
        if not (row["embedded_status"] == "ordinary"
                and row["floor"] in perimeters
                and perimeters[row["floor"]] <= foundations.TOLERANCE_M)
    ]

    converted = []
    created = []
    zero_edge = []
    fallbacks = []
    if mode == "kiva":
        for surface in floors:
            if surface.outsideBoundaryCondition() != "Ground":
                continue
            name = surface.nameString()
            perimeter = measured["perimeters"][name]
            if perimeter <= foundations.TOLERANCE_M:
                zero_edge.append({
                    "floor": name,
                    "boundary_condition": "Ground",
                    "exposed_perimeter_m": perimeter,
                    "reasons": ["measured exposed perimeter is zero"],
                })
                continue

            blockers = modeling_constructions.kiva_legalization_blockers(
                surface)
            if blockers:
                fallbacks.append({
                    "floor": name,
                    "boundary_condition": "Ground",
                    "exposed_perimeter_m": perimeter,
                    "reasons": blockers,
                })
                continue

            original_construction = opt(surface.construction())
            change = modeling_constructions.kiva_legal(proposed, surface)
            result = foundations.create_kiva_foundation(
                proposed, surface, perimeter_m=perimeter)
            if not result["created"]:
                if change is not None and original_construction is not None:
                    _rollback_kiva_conversion(
                        surface, original_construction)
                fallbacks.append({
                    "floor": name,
                    "boundary_condition": surface.outsideBoundaryCondition(),
                    "exposed_perimeter_m": perimeter,
                    "reasons": result["refusals"],
                })
                continue
            if change is not None:
                converted.append({"surface": name, **change})
            created.append({
                "floor": result["floor"],
                "exposed_perimeter_m": result["perimeter_m"],
            })

    if converted:
        audit.warn(
            "prepare",
            "the pipeline's PROPOSED copy replaces known CP02 carpet-pad "
            "no-mass layers with the pinned thin-carpet material needed by "
            "Kiva; thermal resistance and submitted absorptances are "
            "preserved, while the sourced carpet heat capacity is disclosed",
            inputs={"floors": len(converted), "surfaces": converted},
            article="8.4.1.2.(2)", ruling="D-32")
    if created:
        audit.decision(
            "prepare",
            "eligible ordinary perimeter-strip floors use the EnergyPlus "
            "Kiva ground method in BOTH proposed and reference before sizing, "
            "so the 8.4.1.2 comparison isolates the prescribed strip instead "
            "of also carrying a ground-model difference",
            inputs={"floors": len(created), "foundations": created},
            article="8.4.1.2.(2)", ruling="D-32")
    if mode == "simple":
        simple = [
            surface.nameString() for surface in floors
            if surface.outsideBoundaryCondition() == "Ground"
        ]
        if simple:
            with audit.with_building(None):
                audit.decision(
                    "prepare",
                    "simple Ground retained on the proposed and reference; "
                    "the reference applies D-32's uniform equivalent-UA "
                    "approximation for the 1.2 m minimum extent",
                    inputs={"floors": len(simple), "surfaces": simple,
                            "ground_model": mode},
                    article="8.4.1.2.(2)", ruling="D-32")
    if fallbacks:
        with audit.with_building(None):
            audit.warn(
                "prepare",
                "Kiva was requested but one or more otherwise valid simple-"
                "Ground floors cannot be converted without inventing physical "
                "properties; those floors retain simple Ground on both sides "
                "and the reference uses the equivalent-UA approximation",
                inputs={"floors": len(fallbacks), "surfaces": fallbacks},
                article="8.4.1.2.(2)", ruling="D-32")
    if zero_edge:
        audit.warn(
            "prepare",
            f"{len(zero_edge)} ordinary ground-contact floor(s) have a "
            "measured zero exposed edge; their strip-area fraction is zero, "
            "so no Kiva foundation or reference construction change applies",
            inputs={"floors": len(zero_edge), "surfaces": zero_edge},
            article="3.2.3.3.(3)", ruling="D-32")

    _record_ground_method_limit(
        run, method_limits, record_target_not_established)
