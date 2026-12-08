#!/usr/bin/env python3
"""Generate edition-local NECB2011 space-type translation tables."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "src/btap/codes/necb/data"
DEFAULT_SOURCE = (
    ROOT / "vendor/bundle/ruby/3.2.0/bundler/gems/"
    "openstudio-standards-f01da13a6b89/lib/openstudio-standards/standards/necb"
)
PIN = (ROOT / "legacy_pin/REF").read_text(encoding="utf-8").strip()
MAP_PATH = "common/space_type_upgrade_map.json"
SPACE_TYPES_PATH = "NECB2011/data/space_types.json"
MAP_ARCHIVE = "legacy_space_type_upgrade_map.json"
SCHEDULE_ARCHIVE = "legacy2011_schedule_types.json"
MAP_SOURCE_PATH = (
    "lib/openstudio-standards/standards/necb/common/"
    "space_type_upgrade_map.json"
)
SCHEDULE_SOURCE_PATH = (
    "lib/openstudio-standards/standards/necb/NECB2011/data/space_types.json"
)

RESOLVERS = {
    ("Space Function", "Atrium - H < 13m"): "atrium_geometry_and_schedule",
    ("Space Function", "Atrium - H > 13m"): "atrium_geometry_and_schedule",
    ("Space Function", "Office - enclosed"): "office_area_25_m2",
    ("Space Function", "Office - enclosed - occsens"): "office_area_25_m2",
    ("Space Function", "Storage area"): "storage_area_5_m2_and_schedule",
    ("Space Function", "Storage area - occsens"):
        "storage_area_5_m2_and_schedule",
    ("Space Function", "Storage area - refrigerated"):
        "storage_area_5_m2_and_schedule",
    ("Space Function", "Storage area - refrigerated - occsens"):
        "storage_area_5_m2_and_schedule",
    ("Space Function", "TBD"): "schedule_letter",
    ("Space Function", "Transp. seating"): "schedule_letter",
    ("Space Function", "Dress./fitt. - performance arts"):
        "performance_arts_dressing",
    ("TBD", "WholeBuilding"): "explicit_override",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def normalize(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9<>.=]+", " ", value.casefold()).split())


def schedule_rows(source: dict, source_hash: str) -> dict:
    rows = source.get("table")
    if rows is None:
        rows = source.get("tables", {}).get(
            "space_types", {}).get("table", [])
    schedules = {}
    for row in rows:
        pair = (row.get("building_type"), row.get("space_type"))
        letter = row.get("necb_schedule_type")
        if not all(isinstance(part, str) and part for part in pair):
            continue
        if letter is not None:
            letter = str(letter).strip().upper()
            if letter in {"- UNDEFINED -", "UNDEFINED", "N/A"}:
                letter = None
        if letter is not None:
            if not re.fullmatch(r"[A-K]", letter):
                raise ValueError(f"invalid NECB2011 schedule letter {letter!r} for {pair!r}")
        previous = schedules.get(pair)
        if previous is not None and letter is not None and previous != letter:
            raise ValueError(f"conflicting NECB2011 schedule letters for {pair!r}")
        if letter is not None:
            schedules[pair] = letter
        else:
            schedules.setdefault(pair, None)
    return {
        "provenance": {
            "source_revision": PIN,
            "source_path": SCHEDULE_SOURCE_PATH,
            "source_sha256": source_hash,
            "table": [
                {"building_type": pair[0], "space_type": pair[1],
                 "schedule_letter": schedules[pair]}
                for pair in sorted(schedules)
            ],
        }
    }


def map_rows(source: dict, source_hash: str) -> dict:
    rows = source.get("tables", {}).get(
        "space_type_upgrade_map", {}).get("table", [])
    fields = (
        "NECB2011_building_type",
        "NECB2011_space_type",
        "NECB2020_building_type",
        "NECB2020_space_type",
    )
    return {
        "provenance": {
            "source_revision": PIN,
            "source_path": MAP_SOURCE_PATH,
            "source_sha256": source_hash,
            "table": [{field: row[field] for field in fields if field in row}
                      for row in rows],
        }
    }


def load_sources(
    edition_dir: Path, source_dir: Path, refresh: bool
) -> tuple[dict, dict, str, str]:
    map_archive = edition_dir / "provenance" / MAP_ARCHIVE
    schedule_archive = edition_dir / "provenance" / SCHEDULE_ARCHIVE
    if refresh:
        gem_root = source_dir.parents[3]
        revision = subprocess.run(
            ["git", "-C", str(gem_root), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        if revision != PIN:
            raise ValueError(
                f"legacy source revision {revision} does not match legacy_pin/REF {PIN}")
        map_source_bytes = (source_dir / MAP_PATH).read_bytes()
        schedule_bytes = (source_dir / SPACE_TYPES_PATH).read_bytes()
        map_archive.parent.mkdir(parents=True, exist_ok=True)
        map_source = json.loads(map_source_bytes.decode("utf-8"))
        write_json(
            map_archive,
            map_rows(map_source, sha256(map_source_bytes)),
        )
        source_data = json.loads(schedule_bytes.decode("utf-8"))
        write_json(schedule_archive, schedule_rows(source_data, sha256(schedule_bytes)))

    map_bytes = map_archive.read_bytes()
    map_data = json.loads(map_bytes.decode("utf-8"))
    schedule_data = read_json(schedule_archive)
    map_provenance = map_data.get("provenance", {})
    schedule_provenance = schedule_data.get("provenance", {})
    if map_provenance.get("source_revision") != PIN:
        raise ValueError(f"{map_archive} has a different source revision")
    if schedule_provenance.get("source_revision") != PIN:
        raise ValueError(f"{schedule_archive} has a different source revision")
    return (
        map_data,
        schedule_data,
        map_provenance["source_sha256"],
        sha256(map_bytes),
    )


def build_table(map_data: dict, schedule_data: dict, edition: Path) -> list:
    target_column = "NECB2020"
    map_provenance = map_data["provenance"]
    source_rows = map_provenance["table"]
    grouped = {}
    for row in source_rows:
        source = (row.get("NECB2011_building_type"),
                  row.get("NECB2011_space_type"))
        target = (row.get(f"{target_column}_building_type"),
                  row.get(f"{target_column}_space_type"))
        if not all(isinstance(part, str) and part for part in source + target):
            continue
        grouped.setdefault(source, set()).add(target)

    schedules = {
        (row["building_type"], row["space_type"]): row.get("schedule_letter")
        for row in schedule_data["provenance"]["table"]
    }
    catalog = read_json(edition / "tables/space_types.json")["table"]
    catalog_pairs = {(row["building_type"], row["space_type"]) for row in catalog}
    result = []
    for source, targets in sorted(grouped.items()):
        target_list = sorted(targets)
        absent = [target for target in target_list if target not in catalog_pairs]
        if absent:
            raise ValueError(
                f"NECB{edition.name[-4:]} is missing translation targets for "
                f"{source!r}: {absent!r}")
        names = " ".join(source).casefold()
        risks = []
        if "food preparation - vented" in names:
            risks.append("kitchen_hood_zones")
        if "refrigerat" in names:
            risks.append("refrigerated_zones")
        if len(target_list) > 1:
            classification = "ambiguous"
        elif source == target_list[0]:
            classification = "unchanged"
        elif " ".join(map(normalize, source)) == " ".join(
                map(normalize, target_list[0])):
            classification = "rename"
        else:
            classification = "function_change"
        result.append({
            "source": list(source),
            "schedule_letter": schedules.get(source),
            "targets": [list(target) for target in target_list],
            "classification": classification,
            "resolver": RESOLVERS.get(source),
            "required_declarations": risks,
        })
    return result


def catalog_payload(edition_dir: Path) -> tuple[str, str]:
    path = edition_dir / "tables/space_types.json"
    raw = path.read_bytes()
    rows = json.loads(raw.decode("utf-8"))["table"]
    pairs = sorted({
        (row["building_type"], row["space_type"])
        for row in rows
    })
    payload = {
        "provenance": {
            "edition": edition_dir.name.removeprefix("necb"),
            "source_path": "tables/space_types.json",
            "source_sha256": sha256(raw),
            "table": [
                {"building_type": building_type, "space_type": space_type}
                for building_type, space_type in pairs
            ],
        }
    }
    rendered = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    return rendered, sha256(rendered.encode())


def manifest_entry(
    schedule_data: dict,
    map_source_hash: str,
    edition: str,
    catalog_payload_hash: str,
    result_hash: str,
) -> dict:
    request = [
        {"path": MAP_SOURCE_PATH, "sha256": map_source_hash},
        {"path": SCHEDULE_SOURCE_PATH,
         "sha256": schedule_data["provenance"]["source_sha256"]},
    ]
    source_hash = sha256(
        json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    )
    return {
        "source": f"oracle:{PIN}",
        "request": request,
        "source_revision": PIN,
        "source_sha256": source_hash,
        "extractor": "scripts/generate_necb_legacy_space_types.py",
        "retrieved": "2026-12-08",
        "method": "generated",
        "source_verification": "revision_addressable",
        "note": (
            "Generated from the pinned NECB2011-to-NECB2020 legacy crosswalk "
            "and NECB2011 schedule-letter data. Targets are independently "
            "validated against this edition's own space-type catalog; the "
            "crosswalk is legacy behavior, not Code authority."),
        "inherited_reason": (
            "The Code publishes no NECB2011-to-current tag mapping; the "
            "legacy crosswalk is needed only to recognize saved model tags."),
        "verified_against": [{
            "table": "tables/space_types.json",
            "edition": edition,
            "payload": "provenance/legacy_translation_catalog.json",
            "sha256": catalog_payload_hash,
            "verdict": "partial",
            "detail": (
                "The edition-local payload records catalog pairs; generated "
                "destinations are checked against this set."),
        }],
        "result_sha256": result_hash,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--refresh-source", action="store_true")
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE)
    args = parser.parse_args(argv)
    stale = []
    for edition_name in ("necb2020", "necb2025"):
        edition_dir = DATA / edition_name
        map_data, schedule_data, map_hash, map_archive_hash = load_sources(
            edition_dir, args.source_dir, args.refresh_source)
        rows = build_table(map_data, schedule_data, edition_dir)
        catalog_rendered, catalog_hash = catalog_payload(edition_dir)
        output = {
            "source_revision": PIN,
            "source_map_sha256": map_archive_hash,
            "source_schedule_data_sha256": sha256(
                (edition_dir / "provenance" / SCHEDULE_ARCHIVE).read_bytes()),
            "table": rows,
        }
        rendered = json.dumps(output, indent=2, ensure_ascii=False) + "\n"
        output_path = edition_dir / "tables/legacy_space_type_translations.json"
        catalog_path = edition_dir / "provenance/legacy_translation_catalog.json"
        manifest_path = edition_dir / "manifest.json"
        manifest = read_json(manifest_path)
        if "tables/legacy_space_type_translations.json" not in manifest["tables"]:
            manifest["tables"].insert(1, "tables/legacy_space_type_translations.json")
        manifest.setdefault("provenance", {})[
            "tables/legacy_space_type_translations.json"
        ] = manifest_entry(
            schedule_data,
            map_hash,
            edition_dir.name.removeprefix("necb"),
            catalog_hash,
            sha256(rendered.encode()),
        )
        expected_manifest = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
        if args.check:
            if not output_path.is_file() or output_path.read_text(encoding="utf-8") != rendered:
                stale.append(str(output_path.relative_to(ROOT)))
            if not catalog_path.is_file() or catalog_path.read_text(encoding="utf-8") != catalog_rendered:
                stale.append(str(catalog_path.relative_to(ROOT)))
            if manifest_path.read_text(encoding="utf-8") != expected_manifest:
                stale.append(str(manifest_path.relative_to(ROOT)))
        else:
            output_path.write_text(rendered, encoding="utf-8")
            catalog_path.write_text(catalog_rendered, encoding="utf-8")
            manifest_path.write_text(expected_manifest, encoding="utf-8")
    if stale:
        print("stale legacy space-type translation outputs:")
        for path in stale:
            print(f"  {path}")
        return 1
    print("legacy space-type translation tables: " +
          ("up to date" if args.check else "generated"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
