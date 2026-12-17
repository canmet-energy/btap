"""Thermal-bridging costing — port of BTAP::BridgingData#gen_tallies (edge
normalization) + cost_audit_thermal_bridging (nrcan 6bfdfd6), keyed on the
vendored thermal_bridging.csv ($/ft piecework recipes per BTAP edge type x
wall reference "<assembly> <quality>", BETB detail provenance).

Tallies are keyed by the five BTAP-costed edge types only (rimjoist,
parapet, fenestration, corner, grade); TBD's other types are recast or
dropped when the tallies are built, never at costing time. Legacy raises on
a tally with no recipe row; this port warns and leaves it uncosted.

Materials are matched BY ID. Legacy before PR #2144 priced every edge as
materials_opaque row 1 (its ``find`` block ignored the id); the pinned legacy
matches by id as well.

Per legacy comment, NO regional factors apply: edge piecework is costed
nationwide.

The edge TALLIES consume a precomputed TBD.process result (or a pre-built
tallies dict) — a live TBD run needs the pinned py-tbd engine (M7, the
[tbd] extra); the quantity/table
math here is TBD-free.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict

from btap._compat import ruby_round, ruby_str
from btap.costing.envelope.database import to_f, to_s

ADMISSIBLE_EDGES = ("rimjoist", "parapet", "fenestration", "corner", "grade")
# gen_tallies' recasts, in its case order: first match wins; "" drops the edge
RECASTS = (("balcony", "rimjoist"), ("roof", "parapet"), ("sky", "fenestration"),
           ("sill", "fenestration"), ("jamb", "fenestration"),
           ("head", "fenestration"), ("door", ""), ("party", ""), ("joint", ""))
MIN_LENGTH_M = 0.025


def edge_type_of(tbd_type) -> str:
    edge_type = re.sub(r"concave|convex", "", to_s(tbd_type))
    return next((cast for key, cast in RECASTS if key in edge_type), edge_type)


def tallies_from_tbd(tbd_result, wall_reference, model=None):
    """Port of gen_tallies: TBD io edges -> {BTAP edge type: {wall_reference:
    length m}}. Edges shorter than 25 mm are ignored; with ``model``, each
    length is scaled by the largest space multiplier among its surfaces and,
    for fenestration, the largest sub-surface multiplier. Every edge is
    referenced to one wall assembly+quality (legacy reads it from each edge's
    PSI set, which BTAP's TBD inputs name the same way). Totals are rounded
    to cm, as legacy stores them; totals under 25 mm are dropped."""
    edges = None
    if isinstance(tbd_result, dict):
        io = tbd_result.get("io")
        if isinstance(io, dict):
            edges = io.get("edges")
    if edges is None:
        return None

    tallies = defaultdict(lambda: defaultdict(float))
    for edge in edges:
        length = to_f(edge.get("length"))
        if length < MIN_LENGTH_M:
            continue
        edge_type = edge_type_of(edge.get("type"))
        if edge_type not in ADMISSIBLE_EDGES:
            continue
        tallies[edge_type][wall_reference] += (
            length * _multipliers(model, edge, edge_type))

    out = defaultdict(lambda: defaultdict(float))
    for edge_type, references in tallies.items():
        for reference, length in references.items():
            if length >= MIN_LENGTH_M:
                out[edge_type][reference] = ruby_round(length, 2)
    return out


def _multipliers(model, edge, edge_type) -> int:
    if model is None:
        return 1
    from btap._compat import opt

    sub_multiplier = 1
    space_multiplier = 1
    for name in edge.get("surfaces") or ():
        if edge_type == "fenestration":
            sub = opt(model.getSubSurfaceByName(to_s(name)))
            if sub is not None:
                sub_multiplier = max(sub_multiplier, sub.multiplier())
        surface = opt(model.getSurfaceByName(to_s(name)))
        space = opt(surface.space()) if surface is not None else None
        if space is not None:
            space_multiplier = max(space_multiplier, space.multiplier())
    return sub_multiplier * space_multiplier


def cost(tallies, *, database, audit=None) -> dict:
    """tallies: {edge_type: {"<assembly> <quality>": length_m}}.
    Returns the thermal_bridging section of the report."""
    import openstudio  # SDK needed only for unit conversion at costing time

    quantities, tally_rows = material_quantities(tallies, database, audit)

    total = 0.0
    by_material = []
    for material_id, quantity_m in sorted(quantities.items()):
        if to_s(material_id) == "0" or to_s(material_id).strip() == "":
            if audit is not None:
                audit.warn(
                    "costing_thermal_bridging",
                    f"thermal_bridging.csv references material id '{material_id}' "
                    "which has no materials_opaque row — skipped "
                    f"(quantity {ruby_str(ruby_round(quantity_m, 2))} m)")
            continue

        material = next((row for row in database.materials_opaque
                         if row.get("materials_opaque_id") == to_s(material_id)),
                        None)
        if material is None:
            if audit is not None:
                audit.warn("costing_thermal_bridging",
                           f"material id {material_id} not found in "
                           "materials_opaque — skipped")
            continue

        costs = database.cost_record(material["id"])
        material_cost = costs["materialOpCost"] * to_f(material.get("material_mult"))
        labour_cost = costs["laborOpCost"] * to_f(material.get("labour_mult"))
        quantity_ft = openstudio.convert(quantity_m, "m", "ft").get()
        # materials_opaque quantities are ft2; piecework recipes price per ft
        # of edge, hence the legacy sqrt (ft2 -> ft)
        per_ft_divisor = math.sqrt(to_f(material.get("quantity")))
        line = ruby_round((material_cost + labour_cost + costs["equipmentOpCost"])
                          * (quantity_ft / per_ft_divisor), 2)
        total += line
        by_material.append({"materials_opaque_id": material_id,
                            "description": material.get("description"),
                            "quantity_m": ruby_round(quantity_m, 2),
                            "cost": line})

    if audit is not None:
        audit.decision(
            "costing_thermal_bridging",
            "thermal-bridge edges costed via thermal_bridging.csv piecework recipes, materials matched BY ID",
            inputs={"edge_rows": tally_rows, "materials": len(by_material)},
            value=f"${ruby_str(ruby_round(total, 2))}",
            evidence="legacy before PR #2144 priced every edge as "
                     "materials_opaque row 1 (gypsum wallboard): its find "
                     "block ignored the id. The pinned legacy matches by id.")

    return {"total_thermal_bridging_cost": ruby_round(total, 2),
            "by_material": by_material}


def material_quantities(tallies, database, audit):
    """Edge tallies -> materials_opaque id => accumulated quantity (m), via
    the CSV's id_layers x multipliers (cost_audit_thermal_bridging)."""
    quantities = defaultdict(float)
    rows_used = 0

    for edge_type, references in tallies.items():
        normalized = to_s(edge_type)
        for wall_reference, quantity_m in references.items():
            row = next((r for r in database.thermal_bridging
                        if r.get("edge_type") == normalized
                        and r.get("wall_reference") == wall_reference), None)
            if row is None:
                if audit is not None:
                    audit.warn(
                        "costing_thermal_bridging",
                        f"no thermal_bridging.csv entry for edge '{normalized}' "
                        f"with wall reference '{wall_reference}' — skipped "
                        f"({ruby_str(ruby_round(quantity_m, 2))} m uncosted)")
                continue

            rows_used += 1
            ids = _ruby_split(row.get("material_opaque_id_layers"))
            multipliers = _ruby_split(row.get("id_layers_quantity_multipliers"))
            # Ruby ids.zip(multipliers): length of ids, missing multipliers nil
            for index, material_id in enumerate(ids):
                scale = multipliers[index] if index < len(multipliers) else None
                quantities[material_id.strip()] += to_f(scale) * quantity_m
    return quantities, rows_used


def _ruby_split(value, sep=","):
    """Ruby ``to_s.split(sep)``: nil → [], and trailing empty fields drop."""
    text = to_s(value)
    if text == "":
        return []
    parts = text.split(sep)
    while parts and parts[-1] == "":
        parts.pop()
    return parts
