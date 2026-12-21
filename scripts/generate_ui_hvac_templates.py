#!/usr/bin/env python3
"""Generate the packaged HVAC UI allowlist from the committed sizing verdict."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from scripts import simulate_all_systems as sweep  # noqa: E402

STATUS = ROOT / "tests/fixtures/system_simulation_status.json"
CATALOGUE = ROOT / "src/btap/modeling/hvac/data/systems.json"
PLANTS = ROOT / "src/btap/modeling/hvac/data/plants.json"
OUTPUT = ROOT / "src/btap/data/ui_hvac_templates.json"


def build_manifest() -> dict:
    payload = json.loads(STATUS.read_text(encoding="utf-8"))
    rows, mode = sweep.validate_status_payload(payload)
    catalogue = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    expected_rows = sorted(
        (row["id"], row.get("legacy_name"), row.get("family"))
        for row in sweep.catalogue_rows()
    )
    actual_rows = sorted(
        (row["id"], row.get("legacy_name"), row.get("family"))
        for row in rows
    )
    if actual_rows != expected_rows:
        raise ValueError("the sizing verdict does not describe the current catalogue")

    producer = payload["produced_by"]
    shared_inputs = sweep.current_receipt_shared_inputs(producer)
    stale = [
        row["id"]
        for row in rows
        if row.get("input_receipt")
        != sweep.input_receipt(row["id"], catalogue, shared_inputs)
    ]
    if stale:
        raise ValueError(
            "the sizing verdict has stale input receipts; re-run "
            f"scripts/simulate_all_systems.py: {', '.join(stale[:5])}"
        )

    clean = sorted(
        (
            {"id": row["id"], "family": row["family"]}
            for row in rows
            if row["status"] == "ok"
            and row["severe"] == 0
            and row["fatal"] == 0
            and row["completed"] is True
        ),
        key=lambda row: row["id"],
    )
    return {
        "schema_version": 1,
        "source": "tests/fixtures/system_simulation_status.json",
        "source_schema_version": producer["schema_version"],
        "source_revision": producer["source_revision"],
        "source_status_sha256": hashlib.sha256(STATUS.read_bytes()).hexdigest(),
        "sizing_mode": mode,
        "catalogue_sha256": hashlib.sha256(CATALOGUE.read_bytes()).hexdigest(),
        "plants_sha256": hashlib.sha256(PLANTS.read_bytes()).hexdigest(),
        "shared_data_sha256": producer["shared_data_sha256"],
        "systems": clean,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if packaged output is stale")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    content = json.dumps(build_manifest(), indent=2, ensure_ascii=False) + "\n"
    if args.check:
        if not args.output.exists() or args.output.read_text(encoding="utf-8") != content:
            print(f"{args.output} is stale; run scripts/generate_ui_hvac_templates.py", file=sys.stderr)
            return 1
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
