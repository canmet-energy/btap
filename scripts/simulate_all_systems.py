#!/usr/bin/env python3
"""Simulate every catalogue system and write the verdict file from real runs.

`tests/modeling/test_system_simulation_status.py` asserts that every
catalogue system, built on the bare fixture, completes the recorded sizing or
annual mode with zero Severe or Fatal errors. The defect class it guards is a
required performance-curve field left UNSET: the SDK models that as merely
absent, so every in-process assertion passes and the model looks fine until
EnergyPlus reaches it — the VRF defrost-EIR curve incident.

**That test reads a verdict this script produces, and this script did not
exist.** Its docstring named a Ruby twin at
`btap-modeling/test/fixtures/system_simulation_status.json` as the owner, and
the Ruby gems retired at R6 under D-84, so the file had no producer at all.
What it held was 97 rows of `{"family", "name", "status": "ok"}` — no run
directory, no error counts, no provenance, no timestamp — which is the
"handwritten `ok` entries" `docs/HVAC_MODERN_SYSTEMS_PLAN.md` warns against
in the same breath as it requires a sweep before new rows are added.

SIZING by default, and `--annual` for the stronger claim. What a sizing run
establishes is **no Severe or Fatal error on the DESIGN DAYS** — not "a model
EnergyPlus can start", which is how I first put it and which overstates it.

Each row carries a versioned input receipt over its own catalogue configuration,
the overrides selected by its build key, effective transitive composite parts,
and shared model/weather/data inputs. Unused alias overrides do not invalidate
the receipt. The status test and `--check` re-read current file-backed inputs
while retaining the recorded SDK, engine and mode. `--check`
re-runs the claim and refuses when a receipt moved, even if the status did not.
Builder source is intentionally not fingerprinted; the sweep itself checks it.

Fable's `234` built the counterexample, with controls:

    run                                   clean  severe  s
    mutated VRF CoolCapFT, SIZING         True        0  2.6
    mutated VRF CoolCapFT, ANNUAL         False       5  16.8
    unmodified VRF, annual (control)      True        0  14.3

The curve is positive at every design-day condition and negative below 17 C,
so the design days never consult the broken part. That is the same FAMILY as
the VRF defrost-EIR incident this verdict exists to catch, which makes the
gap a real one rather than a theoretical one.

Annual costs 14-19 s per system against ~4.7 s for sizing — about 28 minutes
for the whole catalogue, not the "hours" I claimed. `--annual` is therefore
affordable, and the verdict records which mode produced it so a reader is
never left guessing which claim the rows support.

Usage::

    python3 scripts/simulate_all_systems.py              # all rows
    python3 scripts/simulate_all_systems.py --name "VRF" # substring
    python3 scripts/simulate_all_systems.py --limit 5    # first N
    python3 scripts/simulate_all_systems.py --check      # no writes

Local EnergyPlus runs one at a time (CLAUDE.md, Traps). When HBIX is
configured, up to four separate SDK workers build and submit to HBIX in
parallel instead. Use `--backend local` to run offline. Each process loads
the common fixture once and builds each row on a clone (#312).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from multiprocessing import get_context

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT))

from scripts._simulation_batch import (  # noqa: E402
    BACKEND_HELP,
    BATCH_BACKENDS,
    SWEEP_WORKERS,
    read_engine_records,
    select_backend,
)

CATALOGUE = (REPO_ROOT / "src" / "btap" / "modeling" / "hvac" / "data"
             / "systems.json")
#: The plant templates a row may reference (#261 step 3). Catalogue DATA as
#: much as systems.json: `catalog.rows()` expands references from it.
PLANTS = CATALOGUE.with_name("plants.json")
FIXTURE = (REPO_ROOT / "src" / "btap" / "modeling" / "hvac" / "data"
           / "5ZoneNoHVAC.osm")
WEATHER_DIR = REPO_ROOT / "tests" / "fixtures" / "weather"
EPW = WEATHER_DIR / "CAN_ON_Toronto.Intl.AP.716240_CWEC2020.epw"
DDY = WEATHER_DIR / "CAN_ON_Toronto.Intl.AP.716240_CWEC2020.ddy"
STATUS = REPO_ROOT / "tests" / "fixtures" / "system_simulation_status.json"

#: Severity markers in `eplusout.err`, as REGEXES. EnergyPlus pads them
#: differently — `** Severe  **` has one leading space and `**  Fatal  **`
#: has two — and my first version wrote both as literals with one, so the
#: fatal count was structurally always 0 (Sol, `234`). `is_clean_run` got
#: this right with `\*\*\s*Fatal\s*\*\*`; the counts now use the same
#: shape rather than a second, worse copy of the same knowledge.
SEVERE_RE = re.compile(r"\*\*\s*Severe\s*\*\*")
FATAL_RE = re.compile(r"\*\*\s*Fatal\s*\*\*")
COMPLETED = "EnergyPlus Completed Successfully"


def catalogue_rows():
    rows = json.loads(CATALOGUE.read_text(encoding="utf-8"))["systems"]
    # Keyed by the stable `id` since the HVAC taxonomy; `legacy_name` rides
    # along so a reader of the verdict can still find the old name.
    return [{"id": r["id"], "legacy_name": r["legacy_name"], "family": r.get("family")}
            for r in rows]


#: Bumped when the verdict's SHAPE changes, so both readers can refuse an
#: unknown format instead of failing accidentally on it. The rows moved
#: under a `systems` key once already and broke a reader that iterated the
#: top level as a list.
SCHEMA_VERSION = 3

#: The statuses `simulate_one` can return. A closed vocabulary, so a row
#: carrying something else is a malformed verdict rather than a new state
#: nobody has to handle.
STATUSES = ("ok", "build_error", "simulation_error", "sweep_error",
            "fixture_error")

#: Only these statuses reached EnergyPlus, so only these rows can carry its
#: Severe/Fatal counts and completion marker.
ENERGYPLUS_STATUSES = ("ok", "simulation_error")

SIZING_MODE = "sizing-only (design days from the DDY; no run period)"
ANNUAL_MODE = "annual (full run period from the EPW)"
SUPPORTED_MODES = (SIZING_MODE, ANNUAL_MODE)


def validate_status_payload(payload):
    """Validate the committed verdict before spending a sweep against it."""
    if not isinstance(payload, dict):
        raise ValueError("top level must be an object")
    produced_by = payload.get("produced_by")
    if not isinstance(produced_by, dict):
        raise ValueError("produced_by must be an object")
    schema = produced_by.get("schema_version")
    if schema != SCHEMA_VERSION:
        raise ValueError(
            f"unsupported schema_version {schema!r}; expected "
            f"{SCHEMA_VERSION}")
    mode = produced_by.get("mode")
    if mode not in SUPPORTED_MODES:
        raise ValueError(
            f"unsupported produced_by.mode {mode!r}; expected one of "
            f"{SUPPORTED_MODES!r}")
    systems = payload.get("systems")
    if not isinstance(systems, list):
        raise ValueError("systems must be a list")

    names = set()
    for index, row in enumerate(systems):
        if not isinstance(row, dict):
            raise ValueError(f"systems[{index}] must be an object")
        name = row.get("id")
        if not isinstance(name, str) or not name:
            raise ValueError(f"systems[{index}].id must be non-empty")
        legacy = row.get("legacy_name")
        if not isinstance(legacy, str) or not legacy:
            raise ValueError(f"{name!r}: legacy_name must be non-empty")
        if name in names:
            raise ValueError(f"duplicate system verdict for {name!r}")
        names.add(name)
        status = row.get("status")
        if status not in STATUSES:
            raise ValueError(
                f"{name!r} has unsupported status {status!r}")
        receipt = row.get("input_receipt")
        if not isinstance(receipt, dict) or receipt.get("schema_version") != 1:
            raise ValueError(f"{name!r}.input_receipt must use schema_version 1")
        for field in ("catalogue_row_sha256", "shared_inputs_sha256", "sha256"):
            if not isinstance(receipt.get(field), str) or not re.fullmatch(
                    r"[0-9a-f]{64}", receipt[field]):
                raise ValueError(f"{name!r}.input_receipt.{field} must be a SHA-256 digest")
        dependencies = receipt.get("catalogue_dependencies")
        if (not isinstance(dependencies, list)
                or not dependencies
                or any(not isinstance(value, str) or not value for value in dependencies)
                or len(dependencies) != len(set(dependencies))):
            raise ValueError(
                f"{name!r}.input_receipt.catalogue_dependencies must be unique system ids")
        if receipt["sha256"] != _receipt_digest(
                receipt["catalogue_row_sha256"],
                receipt["shared_inputs_sha256"], dependencies):
            raise ValueError(f"{name!r}.input_receipt.sha256 does not match its components")
        seconds = row.get("seconds")
        if (isinstance(seconds, bool)
                or not isinstance(seconds, (int, float))
                or not math.isfinite(seconds)
                or seconds < 0):
            raise ValueError(
                f"{name!r}.seconds must be a non-negative finite number")
        if status not in ENERGYPLUS_STATUSES:
            continue
        for field in ("severe", "fatal"):
            value = row.get(field)
            if type(value) is not int or value < 0:
                raise ValueError(
                    f"{name!r}.{field} must be a non-negative integer")
        if not isinstance(row.get("completed"), bool):
            raise ValueError(f"{name!r}.completed must be a boolean")
        if status == "ok" and (
                not row["completed"]
                or row["severe"] != 0
                or row["fatal"] != 0):
            raise ValueError(
                f"{name!r} claims ok with completed={row['completed']!r}, "
                f"severe={row['severe']}, fatal={row['fatal']}")
    return systems, mode


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _shared_data_digest():
    from btap.modeling.hvac import sizing_verified

    return sizing_verified.shared_row_data_digest(REPO_ROOT / "src" / "btap")


def catalogue_dependencies(document, system_id):
    """Raw rows and carried overrides for the effective composite build."""
    from btap.modeling.hvac import catalog

    rows = {row["id"]: row for row in document["systems"]}
    if len(rows) != len(document["systems"]):
        raise ValueError("systems.json has duplicate system ids")
    keys = {}
    for row in rows.values():
        for name in (row["id"], row.get("legacy_name", ""),
                     *(row.get("aliases") or ())):
            if name:
                key = catalog._key(name)
                if key in keys and keys[key]["id"] != row["id"]:
                    raise ValueError(f"catalogue key {name!r} names two systems")
                keys[key] = row
    carried = {
        catalog._key(name): config
        for name, config in (document.get("alias_config") or {}).items()
    }
    ordered = []
    visiting = set()
    visited = set()

    def resolve(name):
        row = rows.get(name) or keys.get(catalog._key(name))
        if row is None:
            raise ValueError(
                f"catalogue row {system_id!r} references missing part {name!r}")
        return row, carried.get(catalog._key(name)) or {}

    def visit(name):
        key = catalog._key(name)
        if key in visiting:
            raise ValueError(f"composite cycle while recording {system_id!r}: {name!r}")
        if key in visited:
            return
        row, override = resolve(name)
        effective = {**row, **override}
        visiting.add(key)
        dependency = {
            "id": row["id"],
            "row": {key: value for key, value in row.items() if key != "comment"},
        }
        if override:
            dependency.update(build_key=key, alias_config=override)
        ordered.append(dependency)
        # Part config is retained in its parent's payload, not recursively
        # merged here: the builder refuses caller overrides of parts/family.
        parts = (effective.get("parts") or ()
                 if effective.get("family") == "composite" else ())
        for part in parts:
            part_id = part.get("id")
            if not isinstance(part_id, str) or not part_id:
                raise ValueError(
                    f"catalogue row {name!r} has a composite part without an id")
            config = part.get("config") or {}
            if config:
                from btap.modeling.hvac import builder

                lower, lower_override = resolve(part_id)
                refused_keys = (
                    builder._COMPOSITE_REFUSED_KEYS
                    if {**lower, **lower_override}.get("family") == "composite"
                    else builder._PLAIN_REFUSED_KEYS)
                refused = sorted(set(map(str, config)) & refused_keys)
                if refused:
                    raise ValueError(
                        f"catalogue part {part_id!r}: {refused} cannot be "
                        "overridden per call")
            visit(part_id)
        visiting.remove(key)
        visited.add(key)

    visit(system_id)
    return ordered


def input_receipt(system_id, catalogue, shared_inputs):
    """A stable per-row receipt over its transitive config and shared inputs."""
    dependencies = catalogue_dependencies(catalogue, system_id)
    row_payload = json.dumps(dependencies, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8")
    shared_payload = json.dumps(shared_inputs, sort_keys=True, ensure_ascii=False,
                                separators=(",", ":")).encode("utf-8")
    row_digest = hashlib.sha256(b"btap-catalogue-row-v1\0" + row_payload).hexdigest()
    shared_digest = hashlib.sha256(
        b"btap-sizing-shared-inputs-v1\0" + shared_payload).hexdigest()
    dependency_ids = list(dict.fromkeys(row["id"] for row in dependencies))
    return {
        "schema_version": 1,
        "catalogue_dependencies": dependency_ids,
        "catalogue_row_sha256": row_digest,
        "shared_inputs_sha256": shared_digest,
        "sha256": _receipt_digest(row_digest, shared_digest, dependency_ids),
    }


def _receipt_digest(row_digest, shared_digest, dependencies):
    payload = json.dumps(
        {"schema_version": 1, "catalogue_dependencies": dependencies,
         "catalogue_row_sha256": row_digest,
         "shared_inputs_sha256": shared_digest},
        sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(b"btap-sizing-row-receipt-v1\0" + payload).hexdigest()


def receipt_shared_inputs(producer):
    return {
        field: producer[field] for field in (
            "shared_data_sha256", "plants_sha256", "fixture_sha256", "epw_sha256",
            "ddy_sha256", "openstudio_sdk", "energyplus", "mode")
    }


def current_receipt_shared_inputs(producer):
    """Re-read file inputs while retaining the recorded engine and claim."""
    return receipt_shared_inputs({
        **producer,
        "shared_data_sha256": _shared_data_digest(),
        "plants_sha256": _sha256(PLANTS),
        "fixture_sha256": _sha256(FIXTURE),
        "epw_sha256": _sha256(EPW),
        "ddy_sha256": _sha256(DDY),
    })


def _probe(command):
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=60)
        return (done.stdout + done.stderr).strip().splitlines()[0][:120]
    except Exception:                                         # noqa: BLE001
        return "unknown"


def producer_identity(annual=False, backend="local"):
    """What produced this verdict, and from WHICH inputs.

    A record, never a gate: nothing compares it against the machine reading
    it, because evidence produced on one supported host must stay readable on
    another. That is not the same as recording nothing useful, and the first
    version recorded the wrong things (Sol, `234`):

    - it named the OpenStudio SDK and an `openstudio` CLI probe, though the
      product does not use that CLI to simulate;
    - it OMITTED EnergyPlus — the program whose success IS the verdict;
    - it omitted the DDY that supplies the design days, recording only the
      EPW;
    - it carried no source revision and no input digests, so a reader could
      not tell which builder implementation or which weather bytes the rows
      attest to;
    - and it had no timestamp, while this module's own introduction cited the
      old file's missing timestamp as part of the problem.
    """
    try:
        import openstudio
        sdk = openstudio.openStudioLongVersion()
    except Exception:                                         # noqa: BLE001
        sdk = "unknown"
    try:
        revision = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=60).stdout.strip()
        dirty = bool(subprocess.run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain"],
            capture_output=True, text=True, timeout=120).stdout.strip())
    except Exception:                                         # noqa: BLE001
        revision, dirty = "unknown", True
    if backend == "remote":
        from btap.simulation.engine import PINNED_BUILD

        # Published only after all rows attest to this exact build.
        engine_identity = {"energyplus": f"EnergyPlus, Version {PINNED_BUILD}",
                           "backend": "remote"}
    else:
        engine_identity = {"energyplus": _probe(["energyplus", "--version"])}
    return {
        "schema_version": SCHEMA_VERSION,
        "openstudio_sdk": sdk,
        # The program whose Severe/Fatal count this verdict reports.
        **engine_identity,
        "mode": ANNUAL_MODE if annual else SIZING_MODE,
        # Per-row input receipts cover each catalogue row and all composite
        # parts it builds. Shared data and model/weather inputs are recorded
        # here and included in every row receipt.
        "catalogue": CATALOGUE.name,
        "shared_data_sha256": _shared_data_digest(),
        "plants": PLANTS.name,
        "plants_sha256": _sha256(PLANTS),
        "fixture": FIXTURE.name,
        "fixture_sha256": _sha256(FIXTURE),
        "epw": EPW.name,
        "epw_sha256": _sha256(EPW),
        "ddy": DDY.name,
        "ddy_sha256": _sha256(DDY),
        "source_revision": revision,
        "source_dirty": dirty,
        "generated_utc": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).replace(
                microsecond=0).isoformat(),
    }


def _read_err(run_dir):
    """`eplusout.err`, wherever under `run_dir` the backend left it.

    The local backend nests its own run directory, so the file is not always
    at the top level — and on a failed run there is no `Result` to ask for
    the path.
    """
    run_dir = pathlib.Path(run_dir)
    direct = run_dir / "eplusout.err"
    if direct.is_file():
        return direct.read_text(encoding="utf-8", errors="replace")
    for found in sorted(run_dir.rglob("eplusout.err")):
        return found.read_text(encoding="utf-8", errors="replace")
    return ""



#: The fixture loaded through the VersionTranslator ONCE per process (#304
#: step 2): a load costs ~2.4 s against ~0.07 s for a build, and every row
#: and every plant pair (simulate_plant_pairs reuses this) used to reload it.
#: Callers get `clone(True)` of the master, never the master itself.
_FIXTURE_MASTER = {}


def fixture_model():
    """A private copy of the VersionTranslator-loaded fixture, or None if it
    does not load."""
    import openstudio
    stat = FIXTURE.stat()
    key = (str(FIXTURE), stat.st_size, stat.st_mtime_ns)
    if key not in _FIXTURE_MASTER:
        loaded = openstudio.osversion.VersionTranslator().loadModel(
            openstudio.toPath(str(FIXTURE)))
        _FIXTURE_MASTER[key] = loaded.get() if loaded.is_initialized() else None
    master = _FIXTURE_MASTER[key]
    return None if master is None else master.clone(True).to_Model()

def simulate_one(row, keep_dir=None, annual=False, backend="local"):
    """Build one system and run sizing, plus annual when requested.

    Every failure mode is CAUGHT and recorded rather than raised, because a
    sweep that stops at the first broken system tells you about one system.
    The distinction the verdict carries is between a system that could not be
    BUILT and one that built and then failed in EnergyPlus — different
    defects, in different code.
    """

    import btap.modeling as modeling
    import btap.simulation as simulation

    started = time.time()
    receipt = row.get("input_receipt")
    if receipt is None:
        producer = producer_identity(annual=annual, backend=backend)
        catalogue = json.loads(CATALOGUE.read_text(encoding="utf-8"))
        receipt = input_receipt(
            row["id"], catalogue, receipt_shared_inputs(producer))
    verdict = {"id": row["id"], "legacy_name": row["legacy_name"],
               "family": row["family"], "input_receipt": receipt}
    work = pathlib.Path(keep_dir) if keep_dir else pathlib.Path(
        tempfile.mkdtemp(prefix="sweep-"))
    try:
        model = fixture_model()
        if model is None:
            verdict.update(status="fixture_error",
                           detail=f"{FIXTURE.name} did not load")
            return verdict
        zones = sorted(model.getThermalZones(),
                       key=lambda z: z.nameString())
        try:
            modeling.build_system(model, row["id"], zones)
        except Exception as error:                            # noqa: BLE001
            verdict.update(status="build_error",
                           detail=f"{type(error).__name__}: {error}"[:400],
                           traceback=traceback.format_exc()[-600:])
            return verdict

        # THE BACKEND RAISES on a failed run, so the evidence has to be
        # gathered on the exception path too. My first version read
        # `eplusout.err` only after a successful `simulation.run`, which
        # meant a system that failed in EnergyPlus — the exact defect class
        # this script exists to catch — returned `sweep_error` with no
        # severe count, no fatal count and no completion flag (Sol, `234`).
        # The advertised diagnostic was produced only for runs that did not
        # need it.
        run_dir = work / "run"
        failed_to_run = None
        try:
            run_options = {}
            if backend == "remote":
                from btap.simulation.engine import PINNED_BUILD

                provenance = run_dir / ".remote-provenance.jsonl"
                provenance.unlink(missing_ok=True)
                run_options["backend"] = simulation.Remote(
                    engine_version=PINNED_BUILD, provenance_path=provenance)
            result = simulation.run(model, run_dir=str(run_dir),
                                    weather={"epw": str(EPW),
                                             "ddy": str(DDY)},
                                    sizing_only=not annual, **run_options)
            clean = result.is_clean()
            where = pathlib.Path(result.run_dir)
            if clean and backend == "remote":
                verdict["remote_runs"] = read_engine_records(
                    provenance, PINNED_BUILD, row["id"])
        except Exception as error:                            # noqa: BLE001
            clean = False
            failed_to_run = f"{type(error).__name__}: {error}"
            where = run_dir
        err = _read_err(where)
        severe = len(SEVERE_RE.findall(err))
        fatal = len(FATAL_RE.findall(err))
        verdict.update(status="ok" if clean else "simulation_error",
                       severe=severe, fatal=fatal,
                       completed=COMPLETED in err)
        if not clean:
            # The FIRST severe/fatal line, which is the one that explains the
            # rest. A verdict that says only "not clean" sends the next
            # reader back to a run directory this script deleted.
            for line in err.splitlines():
                if SEVERE_RE.search(line) or FATAL_RE.search(line):
                    verdict["detail"] = line.strip()[:300]
                    break
            if "detail" not in verdict:
                # No marker found: the run may not have reached EnergyPlus
                # at all. Say what went wrong rather than leaving a verdict
                # that reports a failure with no account of it.
                verdict["detail"] = (failed_to_run
                                     or "not clean, and eplusout.err holds "
                                        "no severity marker")
        return verdict
    except Exception as error:                                # noqa: BLE001
        verdict.update(status="sweep_error",
                       detail=f"{type(error).__name__}: {error}"[:400],
                       traceback=traceback.format_exc()[-600:])
        return verdict
    finally:
        verdict["seconds"] = round(time.time() - started, 1)
        if keep_dir is None:
            shutil.rmtree(work, ignore_errors=True)


def run_rows(rows, keep_dirs, annual, backend):
    run = partial(simulate_one, annual=annual)
    if backend == "local":
        yield from map(run, rows, keep_dirs)
    elif len(rows) == 1:
        yield run(rows[0], keep_dirs[0], backend="remote")
    else:
        with ProcessPoolExecutor(max_workers=min(SWEEP_WORKERS, len(rows)),
                                 mp_context=get_context("spawn")) as pool:
            yield from pool.map(partial(run, backend="remote"), rows, keep_dirs)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--name", action="append", default=None,
                    help="only systems whose name contains this (repeatable)")
    ap.add_argument("--limit", type=int, default=None,
                    help="only the first N rows, for a smoke run")
    ap.add_argument("--annual", action="store_true",
                    help="run a full year instead of design days only. "
                         "Catches curve-domain defects that the design days "
                         "never reach, at ~14-19 s per system against ~4.7 "
                         "(Fable, `234`). The verdict records the mode.")
    ap.add_argument("--check", action="store_true",
                    help="run the sweep and DIFF against the committed "
                         "verdict without writing it")
    ap.add_argument("--keep", metavar="DIR", default=None,
                    help="keep run directories under DIR for inspection")
    ap.add_argument("--backend", choices=BATCH_BACKENDS, default="auto",
                    help=BACKEND_HELP)
    args = ap.parse_args()
    try:
        backend = select_backend(args.backend)
    except ValueError as error:
        ap.error(str(error))

    for required in (CATALOGUE, FIXTURE, EPW, DDY):
        if not required.is_file():
            sys.exit(f"missing: {required}")

    committed = None
    committed_rows = None
    if args.check:
        try:
            committed = json.loads(STATUS.read_text(encoding="utf-8"))
            committed_rows, committed_mode = validate_status_payload(
                committed)
        except (OSError, ValueError) as error:
            print(f"invalid committed verdict: {error}")
            sys.exit(1)
        if args.annual and committed_mode != ANNUAL_MODE:
            print("invalid --check mode: --annual was requested but the "
                  f"committed verdict records {committed_mode!r}")
            sys.exit(1)
        # `--check` must re-run the claim the committed artifact makes. This
        # keeps the unchanged CI command valid if the stronger annual verdict
        # replaces today's sizing-only one.
        args.annual = committed_mode == ANNUAL_MODE

    rows = catalogue_rows()
    if args.name:
        rows = [r for r in rows
                if any(n.lower() in (r["id"] + " " + r["legacy_name"]).lower()
                       for n in args.name)]
    if args.limit:
        rows = rows[:args.limit]
    if not rows:
        sys.exit("no catalogue rows selected")

    if args.check:
        recorded = committed["produced_by"]
        shared_inputs = current_receipt_shared_inputs(recorded)
        producer = None
    elif args.name or args.limit:
        shared_inputs = {
            "shared_data_sha256": _shared_data_digest(),
            "plants_sha256": _sha256(PLANTS),
            "fixture_sha256": _sha256(FIXTURE),
            "epw_sha256": _sha256(EPW),
            "ddy_sha256": _sha256(DDY),
            "openstudio_sdk": "partial-run-not-recorded",
            "energyplus": "partial-run-not-recorded",
            "mode": ANNUAL_MODE if args.annual else SIZING_MODE,
        }
        producer = None
    else:
        producer = producer_identity(annual=args.annual, backend=backend)
        shared_inputs = receipt_shared_inputs(producer)
    catalogue = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    for row in rows:
        row["input_receipt"] = input_receipt(row["id"], catalogue, shared_inputs)

    mode_label = ("annual plus sizing periods" if args.annual
                  else "sizing only")
    execution = ("local, one at a time" if backend == "local"
                 else f"HBIX, up to {min(SWEEP_WORKERS, len(rows))} workers")
    print(f"sweeping {len(rows)} of {len(catalogue_rows())} catalogue "
          f"systems, {mode_label}, {execution}", flush=True)
    verdicts = []
    keep_dirs = [str(pathlib.Path(args.keep) / f"{index:03d}") if args.keep else None
                 for index in range(1, len(rows) + 1)]
    for index, verdict in enumerate(run_rows(rows, keep_dirs, args.annual, backend), 1):
        verdicts.append(verdict)
        mark = "ok  " if verdict["status"] == "ok" else "FAIL"
        print(f"  [{index:3d}/{len(rows)}] {mark} {verdict['seconds']:6.1f}s "
              f"{verdict['id'][:58]}", flush=True)
        if verdict["status"] != "ok":
            print(f"            {verdict['status']}: "
                  f"{verdict.get('detail', '')[:100]}", flush=True)

    failed = [v for v in verdicts if v["status"] != "ok"]
    print(f"\n{len(verdicts) - len(failed)}/{len(verdicts)} ok, "
          f"{len(failed)} failed")
    for verdict in failed:
        print(f"  {verdict['status']:18} {verdict['id']}")

    if args.check:
        previous = {v.get("id", v.get("name")): v["status"] for v in committed_rows}
        current = {v["id"]: v["status"] for v in verdicts}
        moved = {n: (previous.get(n), s) for n, s in current.items()
                 if previous.get(n) != s}
        # EXACT SET, both directions — but only when the whole catalogue ran.
        # Comparing names present in the newly run set left a REMOVED
        # catalogue row's old verdict unexamined: the row sits in the file
        # describing a system that no longer exists, and nothing looked
        # (Sol, `234`).
        # Independent of what THIS invocation ran: comparing the committed
        # verdict's names against the catalogue needs no runs at all. My
        # first version gated it on a full sweep, so `--check --limit 1`
        # with a planted phantom row still said "no verdict moved" and
        # exited 0 (Fable, `234`).
        catalogue = {row["id"] for row in catalogue_rows()}
        stale = sorted(set(previous) - catalogue)
        missing = sorted(catalogue - set(previous))
        if stale or missing:
            print("\nthe committed verdict does not describe this "
                  "catalogue:")
            for name in stale:
                print(f"  verdict has a row for {name!r}, which the "
                      "catalogue does not")
            for name in missing:
                print(f"  catalogue has {name!r}, which the verdict does "
                      "not")
            sys.exit(1)
        previous_receipts = {
            row["id"]: row.get("input_receipt") for row in committed_rows}
        moved_receipts = sorted(
            row["id"] for row in verdicts
            if previous_receipts.get(row["id"]) != row["input_receipt"])
        if moved_receipts:
            print("\ninput receipts that MOVED against the committed file:")
            for name in moved_receipts:
                print(f"  {name}")
            sys.exit(1)
        if moved:
            print("\nverdicts that MOVED against the committed file:")
            for name, (was, now) in sorted(moved.items()):
                print(f"  {name}: {was} -> {now}")
            sys.exit(1)
        print("\nno verdict moved")
        # Same rule: --check compares verdicts, and a system that FAILED in
        # this run is a failure whether or not its recorded status moved.
        # A newly-broken system whose committed status is already `ok` moves
        # nothing and must not exit 0.
        sys.exit(1 if failed else 0)

    if args.name or args.limit:
        print("\npartial sweep — NOT writing the verdict file. A verdict "
              "file is a claim about every catalogue row, and a subset "
              "cannot make it.")
        # EXIT STATUS STILL REPORTS THE FAILURE. The first version returned
        # here, so a smoke run that found a broken system printed FAIL and
        # exited 0 — invisible to a shell, a CI step or a `&&` chain, which
        # is every way this command is actually used (Sol, `234`). Not
        # writing the file is about the file; it says nothing about whether
        # what ran was healthy.
        sys.exit(1 if failed else 0)

    if backend == "remote" and failed:
        sys.exit("HBIX sweep failed; not replacing the committed verdict.")

    payload = {
        "produced_by": producer,
        "systems": sorted(verdicts, key=lambda v: v["id"]),
    }
    STATUS.write_text(json.dumps(payload, indent=2, ensure_ascii=False)
                      + "\n", encoding="utf-8")
    print(f"\nwrote {STATUS.relative_to(REPO_ROOT)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
