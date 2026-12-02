#!/usr/bin/env python3
"""Prove no plant-pair build moved, then restamp the runtime basis (#205).

The shipped sizing-verified list (`src/btap/modeling/hvac/data/
sizing_verified_pairs.json`) is honoured only while `runtime_basis_sha256`
matches the build sources (`btap.modeling.hvac.sizing_verified`). ANY edit
under `btap/modeling/hvac/` moves that digest, so every such change needed
either a fresh remote sweep or a hand-made build-and-compare proof before the
basis could be restamped (#296, #321, #317, #322), and each proof had to be
redone whenever another restamping branch merged first: it compared two
trees, so it went stale with either of them.

This script makes that proof one command against a FIXED reference: the
build digests recorded for the sealed verdict in
`tests/fixtures/plant_pair_build_digests.json`. Every sized pair and every
catalogue row is built on the fixture exactly as the sweeps build it,
forward-translated, normalized (below) and hashed. The basis is restamped
only when EVERY digest equals the recorded one; any difference refuses and
names the builds that moved, which is the signal to re-sweep instead.

The recorded digests change only with the verdict they describe. After a
fresh `simulate_plant_pairs.py` seal, re-record them from the sealed tree
(`--record`), which refuses unless that tree's runtime basis IS the stamped
one. A restamp leaves them alone: it is allowed only when the builds equal
them, so they still describe what was sized.

A documentation-only catalogue edit (a row's `comment`) also moves the
verdict's `catalogue_sha256` (#330). The recording carries the catalogue's
digest with its documentation fields removed, and a restamp carries a
`catalogue_sha256` move only when this tree's equals it AND every build is
identical. Any other input that moved still refuses. The catalogue verdict
(`system_simulation_status.json`) is not covered here: re-seal it as usual.

NORMALIZATION (version 1). Only what varies between two builds of the same
model is removed: object handles (braced UUIDs and the 32-hex form EMS names
embed), comments, whitespace, and the order of objects, which follows the
handles. ScheduleTypeLimits are renamed by their CONTENT, and every field
naming one is rewritten to match: the builders can create two identical
limits objects ("Fractional", "Fractional 1") whose naming varies run to run
(#296), and naming by content keeps a reference to a limits object with
DIFFERENT fields distinguishable, which folding the suffix away would not.

Usage::

    python3 scripts/restamp_runtime_basis.py --check            # prove, no write
    python3 scripts/restamp_runtime_basis.py --note "#NNN: what changed"
    python3 scripts/restamp_runtime_basis.py --record           # after a seal

`--jobs` (default 4, at most 4 on this shared host) builds in parallel; each
worker loads the fixture once. No EnergyPlus run and no network.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import pathlib
import re
import sys
import time

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(1, str(REPO_ROOT))


def _load_pair_sweep():
    name = "simulate_plant_pairs"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, REPO_ROOT / "scripts" / "simulate_plant_pairs.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: The pair sweep, for its pair list, its build and its verdict I/O. Imported,
#: not copied, so a pair is built here exactly as it was built to be sized.
PAIRS = _load_pair_sweep()
SWEEP = PAIRS.SWEEP

DIGESTS = REPO_ROOT / "tests" / "fixtures" / "plant_pair_build_digests.json"
NORMALIZATION = 1
#: The verdict inputs that decide WHICH pairs exist and what data they build
#: from. When one moves, the verdict no longer covers the tree: re-sweep.
INPUT_FIELDS = ("catalogue_sha256", "plants_sha256", "selection_sha256",
                "fixture_sha256", "epw_sha256", "ddy_sha256")
#: The catalogue's documentation: free text no build or selection reads
#: (builder.py and plants.py list `comment` among a row's meta keys). An edit
#: to these alone moves `catalogue_sha256` (#330) without moving what was sized.
CATALOGUE_DOC_KEYS = ("comment", "alias_config_comment")
ROW_DOC_KEYS = ("comment",)
MAX_JOBS = 4


# ---- the fingerprint ---------------------------------------------------------

_UUID = re.compile(r"\{[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\}")
_HEX32 = re.compile(r"[0-9a-f]{32}")


def normalized_objects(idf_text):
    """The IDF as a sorted list of objects, each a tuple of its fields, with
    only the run-to-run variation removed (module docstring)."""
    text = _HEX32.sub("UUID", _UUID.sub("{UUID}", idf_text))
    text = re.sub(r"!.*", "", text)
    objects = [tuple(field.strip() for field in part.split(","))
               for part in text.split(";") if part.strip()]
    limits = {obj[1]: "ScheduleTypeLimits<" + ",".join(obj[2:]) + ">"
              for obj in objects
              if obj[0] == "ScheduleTypeLimits" and len(obj) > 1}
    other_names = {obj[1] for obj in objects
                   if obj[0] != "ScheduleTypeLimits" and len(obj) > 1}
    rename = {name: canon for name, canon in limits.items() if name not in other_names}
    return sorted(tuple(rename.get(field, field) for field in obj) for obj in objects)


def fingerprint(idf_text):
    """sha256 of `normalized_objects(idf_text)`."""
    lines = (",".join(obj) for obj in normalized_objects(idf_text))
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _quiet_sdk():
    """Silence the translator's per-object advisories in a build process."""
    import openstudio

    openstudio.Logger.instance().standardOutLogger().setLogLevel(openstudio.Error)


def build_digest(task):
    """Build one pair or catalogue row on the sweep fixture and fingerprint
    its forward-translated IDF. Runs in a worker; never raises, so a build
    that fails is recorded as its error and compared like any digest."""
    kind, item = task
    key = item["id"] if kind == "pair" else item
    try:
        import warnings

        import openstudio

        import btap.modeling as modeling

        # The builders' advisories describe the build; the digest compares it.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            if kind == "pair":
                model = PAIRS._build_model(item)
            else:
                model = SWEEP.fixture_model()
                if model is None:
                    raise RuntimeError(f"{SWEEP.FIXTURE.name} did not load")
                zones = sorted(model.getThermalZones(), key=lambda z: z.nameString())
                modeling.build_system(model, item, zones)
        workspace = openstudio.energyplus.ForwardTranslator().translateModel(model)
        return kind, key, fingerprint(str(workspace.toIdfFile()))
    except Exception as error:                                # noqa: BLE001
        first = (str(error).splitlines() or [""])[0]
        return kind, key, f"error: {type(error).__name__}: {first}"[:300]


def tasks():
    """Every SIZED pair (the verdict's subject) and every catalogue row."""
    pairs = [("pair", p) for p in PAIRS.pairs_to_size()]
    rows = [("row", r["id"]) for r in SWEEP.catalogue_rows()]
    return pairs + rows


def build_all(todo, jobs, log=print):
    """{'pairs': {id: digest}, 'rows': {id: digest}} for `todo`."""
    found = {"pairs": {}, "rows": {}}
    started = time.time()
    if jobs > 1:
        import multiprocessing

        pool = multiprocessing.get_context("spawn").Pool(jobs, initializer=_quiet_sdk)
        results = pool.imap_unordered(build_digest, todo, chunksize=8)
    else:
        _quiet_sdk()
        pool = None
        results = map(build_digest, todo)
    try:
        for index, (kind, key, digest) in enumerate(results, 1):
            found[kind + "s"][key] = digest
            if index % 250 == 0 or index == len(todo):
                log(f"  built {index}/{len(todo)} ({time.time() - started:.0f}s)")
    finally:
        if pool is not None:
            pool.close()
            pool.join()
    return found


# ---- the decisions, pure so they can be tested -------------------------------

class Refused(SystemExit):
    """The proof or the restamp cannot proceed; the message says why."""


def check_digests_describe(status, digests, sdk):
    """Refuse unless `digests` were recorded for THIS sealed verdict, with
    this normalization and this SDK. Returns nothing."""
    produced = status["produced_by"]
    if digests.get("normalization") != NORMALIZATION:
        raise Refused(f"{DIGESTS.name} uses normalization {digests.get('normalization')}, "
                      f"this script {NORMALIZATION}: re-record it (--record) on a tree "
                      "whose runtime basis is the stamped one")
    for field in ("generated_utc", "source_revision"):
        if digests.get("verdict_" + field) != produced.get(field):
            raise Refused(f"{DIGESTS.name} was recorded for another verdict "
                          f"(verdict_{field} {digests.get('verdict_' + field)!r}, the "
                          f"verdict's {produced.get(field)!r}): after a fresh seal, "
                          "re-record it with --record")
    if digests.get("openstudio_sdk") != sdk:
        raise Refused(f"the OpenStudio SDK moved ({digests.get('openstudio_sdk')!r} -> "
                      f"{sdk!r}); the basis covers the SDK, so re-sweep")


def catalogue_semantics(catalogue):
    """sha256 of the parsed catalogue with its documentation fields removed
    and keys sorted: equal for two catalogues that differ only in comments or
    formatting."""
    data = {k: v for k, v in catalogue.items() if k not in CATALOGUE_DOC_KEYS}
    data["systems"] = [{k: v for k, v in row.items() if k not in ROW_DOC_KEYS}
                       for row in catalogue["systems"]]
    text = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_inputs(status, current, digests=None, semantics=None):
    """Refuse when the verdict no longer covers this tree's pairs and data.

    Returns the input fields a restamp may move with the basis: only
    `catalogue_sha256`, and only when this tree's catalogue `semantics` equal
    the ones recorded for the verdict in `digests` (a documentation-only
    edit). Every other moved input refuses."""
    produced = status["produced_by"]
    moved = [f for f in INPUT_FIELDS if produced.get(f) != current[f]]
    carried = []
    if ("catalogue_sha256" in moved and semantics is not None
            and (digests or {}).get("catalogue_semantics_sha256") == semantics):
        moved.remove("catalogue_sha256")
        carried.append("catalogue_sha256")
    if moved:
        why = (" (catalogue_sha256: more than its comments moved)"
               if "catalogue_sha256" in moved and semantics is not None else "")
        raise Refused(f"the verdict was sealed against other inputs ({', '.join(moved)})"
                      f"{why}; no proof can restamp that: re-sweep "
                      "(scripts/simulate_plant_pairs.py --env-file .env --fresh)")
    return carried


def compare(recorded, built):
    """The keys whose build moved, missing or appeared, sorted; empty when
    every recorded build was reproduced exactly."""
    moved = []
    for kind in ("pairs", "rows"):
        want, have = recorded.get(kind, {}), built.get(kind, {})
        moved += [f"{kind[:-1]} {key}" for key in sorted(set(want) | set(have))
                  if want.get(key) != have.get(key)]
    return moved


def restamped(status, new_basis, note, revision, counts, today=None, carried=None):
    """`status` with `runtime_basis_sha256` set to `new_basis`, any `carried`
    input field (name -> new digest, see check_inputs) set too, and a
    `runtime_basis_restamp` note appended. Pure: does not write."""
    produced = dict(status["produced_by"])
    old = produced["runtime_basis_sha256"]
    today = today or datetime.date.today().isoformat()
    pairs, rows = counts
    also = "".join(
        f" Also {field} {produced[field][:12]}… -> {new[:12]}…: the catalogue "
        "differs from the recorded one only in its comments."
        for field, new in sorted((carried or {}).items()))
    produced.update(carried or {})
    produced["runtime_basis_sha256"] = new_basis
    produced["runtime_basis_restamp"] = [*produced.get("runtime_basis_restamp", []), (
        f"{today} ({note}): restamped {old[:12]}… -> {new_basis[:12]}….{also} No "
        f"re-sweep: scripts/restamp_runtime_basis.py built all {pairs} sized pairs and "
        f"all {rows} catalogue rows on {revision}, forward-translated each and compared "
        f"it (normalization {NORMALIZATION}) with {DIGESTS.name}, recorded for this "
        f"verdict: {pairs + rows} of {pairs + rows} identical.")]
    return {**status, "produced_by": produced}


# ---- I/O -----------------------------------------------------------------------

def _sdk():
    import openstudio

    return openstudio.openStudioLongVersion()


def _revision():
    head = PAIRS._git("rev-parse", "HEAD").strip() or "unknown"
    dirty = bool(PAIRS._git("status", "--porcelain").strip())
    return head, dirty


def _semantics():
    return catalogue_semantics(json.loads(SWEEP.CATALOGUE.read_text(encoding="utf-8")))


def _write_json(path, payload):
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    print(f"wrote {path.relative_to(REPO_ROOT)}")


def record(status, jobs):
    """Write the build digests for the committed verdict, from this tree."""
    produced = status["produced_by"]
    check_inputs(status, PAIRS.input_digests())
    basis = PAIRS._runtime_basis(_sdk())
    if basis != produced["runtime_basis_sha256"]:
        raise Refused("this tree's runtime basis is not the stamped one, so its builds "
                      "are not known to be the sized builds: record only on the sealed "
                      "tree, or on one restamped from it")
    head, dirty = _revision()
    if dirty:
        raise Refused("dirty tree: record from a commit, so the digests name one")
    todo = tasks()
    print(f"recording {len(todo)} build(s), {jobs} worker(s)", flush=True)
    built = build_all(todo, jobs)
    if PAIRS._runtime_basis(_sdk()) != basis:
        raise Refused("the runtime basis moved while building; nothing written")
    errors = [k for kind in built.values() for k, v in kind.items() if v.startswith("error")]
    if errors:
        raise Refused(f"{len(errors)} build(s) failed (e.g. {errors[:3]}); a verdict whose "
                      "builds fail cannot be recorded")
    _write_json(DIGESTS, {
        "comment": ("GENERATED by scripts/restamp_runtime_basis.py --record; never "
                    "hand-edit. The normalized forward-translated IDF digest of every "
                    "pair the verdict sized and every catalogue row, built on the "
                    "verdict's tree (or one restamped from it). The fixed reference a "
                    "runtime-basis restamp must reproduce exactly (#205)."),
        "normalization": NORMALIZATION,
        "openstudio_sdk": _sdk(),
        "verdict_generated_utc": produced["generated_utc"],
        "verdict_source_revision": produced["source_revision"],
        "recorded_on": {"revision": head, "runtime_basis_sha256": basis},
        "catalogue_semantics_sha256": _semantics(),
        "pairs": dict(sorted(built["pairs"].items())),
        "rows": dict(sorted(built["rows"].items())),
    })


def prove(status, jobs):
    """Build everything and compare. Returns (basis, built counts, carried
    input digests) or refuses."""
    digests = json.loads(DIGESTS.read_text(encoding="utf-8"))
    sdk = _sdk()
    check_digests_describe(status, digests, sdk)
    current = PAIRS.input_digests()
    carried = {f: current[f] for f in check_inputs(status, current, digests, _semantics())}
    basis = PAIRS._runtime_basis(sdk)
    todo = tasks()
    print(f"building {len(todo)} pair(s) and row(s), {jobs} worker(s)", flush=True)
    built = build_all(todo, jobs)
    if PAIRS._runtime_basis(sdk) != basis:
        raise Refused("the runtime basis moved while building; re-run on a still tree")
    moved = compare(digests, built)
    if moved:
        raise Refused(f"{len(moved)} build(s) differ from the recorded verdict's builds "
                      f"(e.g. {moved[:5]}): the change moves what was sized, so no "
                      "restamp; re-sweep (scripts/simulate_plant_pairs.py --env-file "
                      ".env --fresh) and then --record")
    print(f"all {len(todo)} builds identical to the recorded verdict's", flush=True)
    return basis, (len(built["pairs"]), len(built["rows"])), carried


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--note", help="restamp: the change being proved, e.g. "
                                     "\"#320: what moved in hvac/\"")
    mode.add_argument("--check", action="store_true",
                      help="prove only; write nothing")
    mode.add_argument("--record", action="store_true",
                      help="record the build digests for the committed verdict "
                           "(after a fresh seal; needs a clean tree on the stamped basis)")
    ap.add_argument("--jobs", type=int, default=MAX_JOBS,
                    help=f"build workers (1 to {MAX_JOBS}: a shared host)")
    args = ap.parse_args(argv)
    if not 1 <= args.jobs <= MAX_JOBS:
        sys.exit(f"--jobs must be between 1 and {MAX_JOBS} on this shared host")

    status = json.loads(PAIRS.STATUS.read_text(encoding="utf-8"))
    if args.record:
        record(status, args.jobs)
        return
    stamped = status["produced_by"]["runtime_basis_sha256"]
    basis, counts, carried = prove(status, args.jobs)
    if basis == stamped and not carried:
        print("the stamped basis is current; nothing to restamp")
        return
    moves = [f"runtime_basis_sha256 {stamped[:12]}… -> {basis[:12]}…"] + [
        f"{f} {status['produced_by'][f][:12]}… -> {v[:12]}… (comments only)"
        for f, v in sorted(carried.items())]
    if args.check:
        print("restampable: " + "; ".join(moves))
        return
    head, dirty = _revision()
    revision = head[:8] + (" with uncommitted changes" if dirty else "")
    status = restamped(status, basis, args.note, revision, counts, carried=carried)
    _write_json(PAIRS.STATUS, status)
    PAIRS.write_verified(status)
    if carried:
        print("the catalogue moved: also re-seal the catalogue verdict "
              "(scripts/simulate_all_systems.py), which this proof does not cover")


if __name__ == "__main__":
    main()
