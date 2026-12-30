#!/usr/bin/env python3
"""Size every supported, non-row topology x plant pair on the remote service.

Issue #269. #265 enumerated the supported pairs
(`tests/fixtures/plant_pair_selection.json`), and #261 step 5 lets a user
build any of them with `build_system(..., hw_plant=, chw_plant=)`. Only the
shipped catalogue rows go through `scripts/simulate_all_systems.py`; this
script gives the pairs the SAME sizing check, so each one can be verified,
refused or fixed instead of carrying a "not sizing-verified" disclosure.

WHICH PAIRS. The fixture's `supported` set. It is already disjoint from
`mapped` (a pair that reproduces a shipped row, whose verdict is the
catalogue sweep's) and from `withheld` (an outcome awaiting adjudication in
#267). Withheld pairs are SKIPPED and counted in the verdict's provenance;
they are not silently absent.

HOW EACH PAIR IS BUILT. Exactly as the catalogue sweep builds a row: the
same `5ZoneNoHVAC.osm` loaded through the VersionTranslator, zones sorted by
name, `build_system` under the pair's temporary systems.json (the #265
harness, `tests/necb/plant_pair_support.py`), the same Toronto EPW + DDY
attached through `runner.attach_weather` (D-25: the design days travel
INSIDE the model) and `runner.run_energyplus(sizing_only=True)`'s simulation
control. The backend step is the `Local` backend's own preparation — the
in-process ForwardTranslator, the sizing-calculation guard and the output
requests — stopped just before EnergyPlus would start, so the IDF uploaded is
the one `Local` would have run. `--compare-local PAIR` proves that on one
pair: it runs the Local backend on the same pair and compares the IDF digest
and the Severe/Fatal counts.

WHERE IT RUNS. ~1100 EnergyPlus sizing runs are too heavy for a shared
32 GB host, so they run on the hbix simulation service (AWS Batch). Models
and the EPW go up through `btap.simulation.Remote`'s own upload routes (the
EPW once, digest-bound, so every run uses our exact bytes); submission is a
BULK job through the simulation MCP server's `submit_bulk_simulation`
(at most 500 inline items, so batches of `--batch`); results come back
through `Remote`'s results route, and only `eplusout.err` is downloaded,
because that is all the catalogue sweep's verdict reads. This is
verification, not freezing: D-98 keeps frozen scenarios local.

CLASSIFICATION is the catalogue sweep's, imported from it rather than copied:
`ok` when `runner.is_clean_run` holds on the downloaded `eplusout.err`,
`simulation_error` otherwise, with Severe/Fatal counts from the sweep's
`SEVERE_RE`/`FATAL_RE` and the first severe/fatal line as the message;
`build_error` when the pair did not build; `refused` when the builder
refuses it before teardown as incompatible (`TemperedWaterRefusal`: its
chilled water is too warm for the supply air to cool a zone) — a reported
outcome, not a sweep failure; `remote_error` when the service returned no
`eplusout.err` to judge.

RESUMABLE. Every upload, submission and result is written to a state file
OUTSIDE the tree (default `~/.cache/btap/plant_pair_sweep/state.json`), keyed
by the input digests, so an interrupted run resumes where it stopped and a
run against changed inputs refuses the stale state (`--fresh` discards it).

Usage::

    python3 scripts/simulate_plant_pairs.py --limit 5     # smoke, no write
    python3 scripts/simulate_plant_pairs.py               # all, then seal
    python3 scripts/simulate_plant_pairs.py --check       # diff, no write
    python3 scripts/simulate_plant_pairs.py --compare-local 'ID|hot_water=X'

Needs `HBIX_API_KEY` and `HBIX_SIM_ENDPOINT` exported (`set -a && source
.env && set +a`). The key is never printed, logged or written.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(1, str(REPO_ROOT))


def _load_catalogue_sweep():
    spec = importlib.util.spec_from_file_location(
        "simulate_all_systems", REPO_ROOT / "scripts" / "simulate_all_systems.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: The catalogue sweep, for its inputs and its classification. Imported, not
#: copied: a second copy of SEVERE_RE is how the fatal count was once
#: structurally zero.
SWEEP = _load_catalogue_sweep()

SELECTION = REPO_ROOT / "tests" / "fixtures" / "plant_pair_selection.json"
STATUS = REPO_ROOT / "tests" / "fixtures" / "plant_pair_sizing_status.json"
DEFAULT_STATE = (pathlib.Path.home() / ".cache" / "btap" / "plant_pair_sweep"
                 / "state.json")

SCHEMA_VERSION = 2
STATUSES = ("ok", "refused", "build_error", "simulation_error", "remote_error")
ENERGYPLUS_STATUSES = ("ok", "simulation_error")
MODE = SWEEP.SIZING_MODE

#: The service's documented inline limit is 500 items per bulk submission.
MAX_BATCH = 500
TERMINAL = ("completed", "failed", "cancelled", "canceled")


# ---- inputs ---------------------------------------------------------------

#: The source trees that decide what a pair BUILDS, by the D-77 import
#: contract: `build_system` is `btap.modeling`, which may import only
#: `btap.audit`; the IDF is prepared by `btap.simulation`; both use the
#: top-level private helpers (`btap/_compat.py`, `btap/_fan_coil_sizing.py`,
#: ...). Beside them, the #265 pair harness that authors each pair, this
#: script (it prepares the IDF) and the catalogue sweep it classifies with.
#: A whole-tree digest rather than a traced import closure: an import list
#: drifts as the builder grows (#270 added 177 lines to builder.py), and a
#: false STALE warning costs a re-sweep while a missed one costs a wrong
#: verdict.
SOURCE_TREES = ("src/btap/audit", "src/btap/modeling", "src/btap/simulation")
SOURCE_FILES = ("tests/necb/plant_pair_support.py", "scripts/simulate_plant_pairs.py",
                "scripts/simulate_all_systems.py")


#: Derived FROM the verdict, so it cannot be one of the verdict's inputs:
#: writing it would otherwise move `sources_sha256` and stale the verdict it
#: was just derived from.
VERIFIED = REPO_ROOT / "src" / "btap" / "modeling" / "hvac" / "data" / "sizing_verified_pairs.json"


def source_files():
    """The files `sources_sha256` covers, repo-relative and sorted."""
    found = set(SOURCE_FILES)
    for tree in SOURCE_TREES:
        for path in (REPO_ROOT / tree).rglob("*"):
            if (path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
                    and path != VERIFIED):
                found.add(path.relative_to(REPO_ROOT).as_posix())
    for path in (REPO_ROOT / "src" / "btap").glob("_*.py"):
        found.add(path.relative_to(REPO_ROOT).as_posix())
    found.add("src/btap/__init__.py")
    return sorted(found)


def sources_digest():
    """One digest over every file in `source_files()`, path and content."""
    digest = hashlib.sha256()
    for rel in source_files():
        digest.update(rel.encode() + b"\0" + SWEEP._sha256(REPO_ROOT / rel).encode() + b"\n")
    return digest.hexdigest()


def input_digests():
    """What the verdict is a claim about. A change to any of these moves the
    set of pairs, how they build, or the weather they size against."""
    from btap.modeling.hvac import sizing_verified

    return {
        "sources_sha256": sources_digest(),
        "catalogue_sha256": sizing_verified.catalogue_digest(SWEEP.CATALOGUE),
        "plants_sha256": SWEEP._sha256(SWEEP.PLANTS),
        "selection_sha256": SWEEP._sha256(SELECTION),
        "fixture_sha256": SWEEP._sha256(SWEEP.FIXTURE),
        "epw_sha256": SWEEP._sha256(SWEEP.EPW),
        "ddy_sha256": SWEEP._sha256(SWEEP.DDY),
    }


def verified_payload(status):
    """The shipped sizing-verified list, derived from a sealed verdict: the
    `ok` pair ids and the catalogue and plant-template digests they were
    sized against (btap.modeling.hvac.sizing_verified ignores the list when
    either no longer matches). Pure, so a test can pin the shipped file to
    the committed verdict."""
    produced = status["produced_by"]
    return {
        "comment": ("GENERATED by scripts/simulate_plant_pairs.py from "
                    "tests/fixtures/plant_pair_sizing_status.json; never hand-edit. "
                    "The supported non-row topology x plant pairs that sized clean. "
                    "Ignored at runtime when catalogue_sha256 or plants_sha256 no "
                    "longer matches the shipped systems.json or plants.json, or "
                    "runtime_basis_sha256 no longer matches the installed builder "
                    "sources and OpenStudio SDK."),
        "verdict_generated_utc": produced["generated_utc"],
        "verdict_source_revision": produced["source_revision"],
        "catalogue_sha256": produced["catalogue_sha256"],
        "plants_sha256": produced["plants_sha256"],
        # Recorded IN the verdict when it was sealed (#282 item 7), so the
        # list carries the basis the pairs were sized on, never the tree's.
        "runtime_basis_sha256": produced["runtime_basis_sha256"],
        "pairs": sorted(r["id"] for r in status["pairs"] if r["status"] == "ok"),
    }


def write_verified(status):
    VERIFIED.write_text(json.dumps(verified_payload(status), indent=1) + "\n",
                        encoding="utf-8")
    print(f"wrote {VERIFIED.relative_to(REPO_ROOT)}")


def selection_sets():
    data = json.loads(SELECTION.read_text(encoding="utf-8"))
    return sorted(data["supported"]), sorted(data["withheld"]), sorted(data["mapped"])


def pairs_to_size():
    """The supported pairs as the #265 harness authors them, in its order."""
    from tests.necb import plant_pair_support as pps

    supported, _, mapped = selection_sets()
    wanted = set(supported) - set(mapped)
    pairs = [p for p in pps.enumerate_pairs() if p["id"] in wanted]
    found = {p["id"] for p in pairs}
    if found != wanted:
        missing = sorted(wanted - found)
        sys.exit(f"{len(missing)} supported pair(s) are not produced by "
                 f"enumerate_pairs (e.g. {missing[:3]}); the selection fixture "
                 "is stale — regenerate it (#265) before sizing")
    return pairs


# ---- local build ------------------------------------------------------------

class _Prepared(Exception):
    """Raised by the capture backend once the IDF is written, so
    `run_energyplus` stops exactly where EnergyPlus would start."""


def _capture_backend():
    from btap.simulation import backends

    class Capture(backends.Backend):
        """`Local.execute` up to, and not including, running EnergyPlus."""

        def execute(self, run_dir):
            import openstudio

            from btap._compat import opt

            run_dir = pathlib.Path(run_dir).resolve()
            osm = run_dir / "in.osm"
            model = opt(openstudio.model.Model.load(openstudio.path(str(osm))))
            if model is None:
                raise RuntimeError(f"cannot load {osm}")
            workspace, advisories = backends.translate_capturing_advisories(model)
            backends._require_sizing_calculations(model, workspace, osm, advisories)
            backends._ensure_output_requests(workspace)
            workspace.save(openstudio.path(str(run_dir / "in.idf")), True)
            raise _Prepared()

    return Capture()


def _build_model(pair):
    """The pair built on the catalogue sweep's fixture, as the sweep loads it."""

    import btap.modeling as modeling
    from tests.necb import plant_pair_support as pps

    model = SWEEP.fixture_model()       # loaded once per process (#304 step 2)
    if model is None:
        raise RuntimeError(f"{SWEEP.FIXTURE.name} did not load")
    zones = sorted(model.getThermalZones(), key=lambda z: z.nameString())
    with pps.catalogue(pps.document_with(pair)):
        modeling.build_system(model, pair["base"], zones)
    return model


def prepare(task):
    """Build one pair and write its sizing IDF. Runs in a worker process.

    Returns ``{"id", "idf", "idf_sha256"}`` or ``{"id", "status":
    "build_error", "detail"}``. Never raises: one broken pair must not stop
    the sweep (the catalogue sweep's rule)."""
    pair, out_dir = task
    from btap.simulation import runner

    work = pathlib.Path(tempfile.mkdtemp(prefix="pair-", dir=out_dir))
    try:
        from btap.modeling.hvac.systems.water_coil_design import TemperedWaterRefusal
        try:
            model = _build_model(pair)
        except TemperedWaterRefusal as error:
            # A compatibility refusal the builder makes before teardown: a
            # reported outcome, not a failure of the sweep.
            return {"id": pair["id"], "status": "refused",
                    "detail": f"{type(error).__name__}: {error}"[:400]}
        except Exception as error:                            # noqa: BLE001
            return {"id": pair["id"], "status": "build_error",
                    "detail": f"{type(error).__name__}: {error}"[:400],
                    "traceback": traceback.format_exc()[-600:]}
        runner.attach_weather(model, epw=str(SWEEP.EPW), ddy=str(SWEEP.DDY))
        try:
            runner.run_energyplus(model, str(work), sizing_only=True,
                                  backend=_capture_backend())
        except _Prepared:
            pass
        idf = work / "in.idf"
        kept = pathlib.Path(out_dir) / (hashlib.sha256(
            pair["id"].encode()).hexdigest()[:16] + ".idf")
        shutil.move(str(idf), kept)
        return {"id": pair["id"], "idf": str(kept),
                "idf_sha256": SWEEP._sha256(kept)}
    except Exception as error:                                # noqa: BLE001
        return {"id": pair["id"], "status": "build_error",
                "detail": f"{type(error).__name__}: {error}"[:400],
                "traceback": traceback.format_exc()[-600:]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---- state ------------------------------------------------------------------

class State:
    def __init__(self, path, digests, fresh=False):
        self.path = pathlib.Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.idf_dir = self.path.parent / "idf"
        self.idf_dir.mkdir(exist_ok=True)
        data = None
        if self.path.is_file() and not fresh:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("inputs") != digests:
                sys.exit(f"{self.path} was recorded against different inputs "
                         "(catalogue, plants, selection, fixture, weather or "
                         "commit moved). Re-run with --fresh to discard it.")
        self.data = data or {"inputs": digests, "weather_s3_key": None,
                             "bulks": {}, "pairs": {}}

    @property
    def pairs(self):
        return self.data["pairs"]

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)


# ---- remote -----------------------------------------------------------------

def _remote():
    from btap.simulation import Remote

    remote = Remote()
    if not remote.is_configured():
        sys.exit("remote is not configured: export HBIX_SIM_ENDPOINT and "
                 "HBIX_API_KEY (set -a && source .env && set +a)")
    return remote


def _mcp():
    from btap._mcp import MCPClient

    return MCPClient("simulation")


def build_phase(state, pairs, jobs):
    todo = [p for p in pairs if p["id"] not in state.pairs]
    if not todo:
        return
    print(f"building {len(todo)} pair(s) locally, {jobs} worker(s)", flush=True)
    tasks = [(p, str(state.idf_dir)) for p in todo]
    started = time.time()
    if jobs > 1:
        import multiprocessing

        pool = multiprocessing.get_context("spawn").Pool(jobs)
        results = pool.imap_unordered(prepare, tasks)
    else:
        pool = None
        results = map(prepare, tasks)
    try:
        for index, result in enumerate(results, 1):
            entry = {k: v for k, v in result.items() if k != "id"}
            state.pairs[result["id"]] = entry
            if index % 20 == 0 or index == len(tasks):
                state.save()
                print(f"  built {index}/{len(tasks)} "
                      f"({time.time() - started:.0f}s)", flush=True)
    finally:
        state.save()
        if pool is not None:
            pool.close()
            pool.join()


#: Concurrent HTTP transfers for the upload and result phases. Transfers are
#: network waits, not CPU or memory, so a thread pool is the right tool; the
#: measured serial cost was ~0.5 s per upload and ~1.2 s per result, about
#: 65 of a 76-minute remote sweep (#304, 2026-12-01). Workers only do I/O;
#: the MAIN thread alone mutates and saves the state, so resume is unchanged.
DEFAULT_TRANSFERS = 16
MAX_TRANSFERS = 32
#: Save the state every this many completed transfers (and at the end) rather
#: than after every one: a full rewrite per item is O(n^2) bytes on a 2k sweep.
SAVE_EVERY = 50


def _pooled(state, todo, work, apply, transfers, label):
    """Run `work(pid, entry)` for each (pid, entry) on a bounded thread pool and
    apply each result on the MAIN thread with `apply(pid, entry, result)`, so
    only this thread ever mutates or saves `state`. Returns the [(pid, error)]
    whose work raised. Saves and reports every SAVE_EVERY and at the end."""
    failures = []
    done = 0
    try:
        with ThreadPoolExecutor(max_workers=transfers) as pool:
            futures = {pool.submit(work, pid, entry): (pid, entry) for pid, entry in todo}
            for future in as_completed(futures):
                pid, entry = futures[future]
                try:
                    result = future.result()
                except Exception as error:                    # noqa: BLE001
                    failures.append((pid, error))
                else:
                    apply(pid, entry, result)
                done += 1
                if done % SAVE_EVERY == 0 or done == len(todo):
                    state.save()
                    print(f"  {label} {done}/{len(todo)}", flush=True)
    finally:
        # An interrupt mid-pool (Ctrl-C, a crash in `apply`) still keeps every
        # result applied so far, as the serial loop's save-per-item did.
        state.save()
    return failures


def upload_phase(state, remote, transfers=DEFAULT_TRANSFERS):
    if not state.data.get("weather_s3_key"):
        state.data["weather_s3_key"] = remote._upload_weather(SWEEP.EPW)
        state.save()
    todo = [(pid, e) for pid, e in state.pairs.items()
            if e.get("idf") and not e.get("model_id")]
    if not todo:
        return
    print(f"uploading {len(todo)} model(s), {transfers} at a time", flush=True)

    def work(_pid, entry):
        return remote._upload(pathlib.Path(entry["idf"]).read_bytes(), "in.idf")

    empty = []

    def apply(pid, entry, model_id):
        if model_id:
            entry["model_id"] = model_id
        else:
            empty.append(pid)

    failures = _pooled(state, todo, work, apply, transfers, "uploaded")
    if failures or empty:
        # Uploaded entries are already saved, so a re-run resumes with only
        # these; nothing is submitted until every upload has a model id.
        detail = [f"{pid}: {type(e).__name__}: {e}"[:200] for pid, e in failures[:3]]
        detail += [f"{pid}: no model_id" for pid in empty[:3]]
        sys.exit(f"{len(failures) + len(empty)} upload(s) failed; re-run to "
                 f"resume. e.g. {detail}")


def _item(state, entry, remote):
    return {"model_id": entry["model_id"],
            "weather_s3_key": state.data["weather_s3_key"],
            "workflow_type": "energyplus",
            "engine_version": remote._engine_version(),
            "queue": "auto"}


def submit_phase(state, remote, client, batch):
    todo = [(pid, e) for pid, e in state.pairs.items()
            if e.get("model_id") and not e.get("bulk_id")]
    for start in range(0, len(todo), batch):
        chunk = todo[start:start + batch]
        items = [_item(state, e, remote) for _, e in chunk]
        # Explicit even with older clients: resubmitting can duplicate work.
        reply = client.call("submit_bulk_simulation", {"items": items},
                            attempts=1)
        bulk_id = (reply or {}).get("bulk_id") if isinstance(reply, dict) else None
        if not bulk_id:
            state.save()
            sys.exit(f"submit_bulk_simulation returned no bulk_id: "
                     f"{str(reply)[:300]}")
        state.data["bulks"][bulk_id] = {
            "pairs": [pid for pid, _ in chunk],
            "submitted_utc": _now()}
        for _pid, entry in chunk:
            entry["bulk_id"] = bulk_id
        state.save()
        print(f"submitted bulk {bulk_id}: {len(chunk)} item(s)", flush=True)


def _children(status):
    """`[(model_id, job_id, state)]` from a bulk status, whatever key names
    the service uses for its child list."""
    out = []
    for key in ("children", "jobs", "items", "simulations"):
        rows = status.get(key)
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                out.append((row.get("model_id"),
                            row.get("job_id") or row.get("id"),
                            str(row.get("status") or "").lower()))
            break
    return out


def poll_phase(state, client, interval, fetch=None):
    """Wait for every submitted bulk to finish; record each child's job id.
    `fetch()`, when given, runs after every tick, so finished results stream in
    while later bulks are still running instead of waiting for the last one."""
    by_model = {e["model_id"]: e for e in state.pairs.values()
                if e.get("model_id")}
    while True:
        open_bulks = [b for b, meta in state.data["bulks"].items()
                      if not meta.get("done")]
        if not open_bulks:
            return
        pending = 0
        for bulk_id in open_bulks:
            meta = state.data["bulks"][bulk_id]
            try:
                status = client.call("get_bulk_simulation_status",
                                     {"bulk_id": bulk_id})
            except Exception as error:                        # noqa: BLE001
                print(f"  bulk {bulk_id}: status read failed "
                      f"({type(error).__name__}); retrying next tick",
                      flush=True)
                pending += 1
                continue
            if not isinstance(status, dict):
                print(f"  bulk {bulk_id}: unexpected status "
                      f"{str(status)[:200]}", flush=True)
                pending += 1
                continue
            meta["last"] = {k: v for k, v in status.items()
                            if not isinstance(v, (list, dict))}
            errors = status.get("dispatch_errors")
            if errors:
                meta["dispatch_errors"] = errors
            children = _children(status)
            states = {}
            for model_id, job_id, child_state in children:
                states[child_state] = states.get(child_state, 0) + 1
                entry = by_model.get(model_id)
                if entry is None:
                    continue
                if job_id:
                    entry["job_id"] = job_id
                entry["remote_status"] = child_state
            settled = (len(children) + len(errors or [])
                       >= len(meta["pairs"])) and all(
                s in TERMINAL for _, _, s in children)
            if settled:
                meta["done"] = True
            else:
                pending += 1
            print(f"  bulk {bulk_id}: {dict(sorted(states.items()))}"
                  + (f", {len(errors)} dispatch error(s)" if errors else ""),
                  flush=True)
        state.save()
        if fetch is not None:
            fetch()
        if pending == 0:
            return
        time.sleep(interval)


def _first_marker(err):
    for line in err.splitlines():
        if SWEEP.SEVERE_RE.search(line) or SWEEP.FATAL_RE.search(line):
            return line.strip()[:300]
    return None


def classify(err):
    """The catalogue sweep's verdict for one `eplusout.err` text."""
    from btap.simulation import runner

    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "eplusout.err"
        path.write_text(err, encoding="utf-8")
        clean = runner.is_clean_run(tmp)
    verdict = {"status": "ok" if clean else "simulation_error",
               "severe": len(SWEEP.SEVERE_RE.findall(err)),
               "fatal": len(SWEEP.FATAL_RE.findall(err)),
               "completed": SWEEP.COMPLETED in err}
    if not clean:
        verdict["detail"] = (_first_marker(err)
                             or "not clean, and eplusout.err holds no "
                                "severity marker")
    return verdict


def results_phase(state, remote, keep_err=None, transfers=DEFAULT_TRANSFERS):
    """Fetch and classify every finished job that has no verdict yet. Safe to
    call repeatedly (poll_phase calls it each tick, so results stream in while
    later bulks still run); a read that fails is reported and left for the
    next call or a re-run."""
    from btap.simulation import backends

    todo = [(pid, e) for pid, e in state.pairs.items()
            if e.get("job_id") and "verdict" not in e
            and e.get("remote_status") in TERMINAL]
    if not todo:
        return
    print(f"fetching {len(todo)} result(s), {transfers} at a time", flush=True)

    def work(_pid, entry):
        job = entry["job_id"]
        res = remote._with_retry("results", lambda: remote._transport.get_json(
            f"{remote._endpoint}/simulations/{job}/results"))
        files, _ = backends._result_files(res)
        url = files.get("eplusout.err")
        if url is None:
            return files, None
        return files, remote._with_retry(
            "results-err", lambda: remote._transport.get_bytes(url)).decode(
                "utf-8", "replace")

    def apply(pid, entry, result):
        files, err = result
        if err is None:
            entry["verdict"] = {
                "status": "remote_error",
                "detail": (f"service status {entry.get('remote_status')!r}; "
                           "no eplusout.err among "
                           f"{sorted(files)[:8]}")[:300]}
        else:
            entry["verdict"] = classify(err)
            if keep_err:
                target = pathlib.Path(keep_err)
                target.mkdir(parents=True, exist_ok=True)
                (target / (hashlib.sha256(pid.encode()).hexdigest()[:16]
                           + ".err")).write_text(err, encoding="utf-8")
        # The IDF is spent once its verdict is in; its digest stays.
        idf = entry.get("idf")
        if idf and pathlib.Path(idf).is_file():
            pathlib.Path(idf).unlink()

    for pid, error in _pooled(state, todo, work, apply, transfers, "fetched"):
        print(f"  {pid}: results read failed ({type(error).__name__})",
              flush=True)


# ---- verdict ----------------------------------------------------------------

def _now():
    return datetime.datetime.now(datetime.timezone.utc).replace(
        microsecond=0).isoformat()


def verdict_rows(state, pairs):
    rows = []
    for pair in pairs:
        entry = state.pairs.get(pair["id"]) or {}
        if entry.get("status") in ("build_error", "refused"):
            row = {"status": entry["status"], "detail": entry["detail"]}
        elif "verdict" in entry:
            row = dict(entry["verdict"])
        else:
            continue
        rows.append({"id": pair["id"], "base": pair["base"],
                     "substitution": pair["substitution"], **row})
    return rows


def _git(*args):
    import subprocess

    return subprocess.run(["git", "-C", str(REPO_ROOT), *args],
                          capture_output=True, text=True, timeout=120).stdout


def _runtime_basis(sdk):
    from btap.modeling.hvac import sizing_verified

    return sizing_verified.runtime_basis_digest(REPO_ROOT / "src" / "btap", sdk)


def producer_identity(remote, withheld):
    try:
        import openstudio
        sdk = openstudio.openStudioLongVersion()
    except Exception:                                         # noqa: BLE001
        sdk = "unknown"
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": MODE,
        "backend": ("hbix simulation service (AWS Batch), bulk submission; "
                    "workflow_type energyplus, IDF translated locally"),
        "engine_version": remote._engine_version(),
        "openstudio_sdk": sdk,
        "catalogue": SWEEP.CATALOGUE.name,
        "plants": SWEEP.PLANTS.name,
        "selection": SELECTION.name,
        "fixture": SWEEP.FIXTURE.name,
        "epw": SWEEP.EPW.name,
        "ddy": SWEEP.DDY.name,
        **input_digests(),
        # What the INSTALLED package can recompute of the build's basis
        # (#282 item 7); the shipped list carries it, and the runtime ignores
        # the list when it no longer matches. A subset of sources_sha256's
        # files, so it is the sealed one whenever sources_sha256 is.
        "runtime_basis_sha256": _runtime_basis(sdk),
        "withheld_skipped": len(withheld),
        "withheld_reason": ("withheld outcomes await adjudication (#267); "
                            "they are not sized until they are supported"),
        "source_revision": _git("rev-parse", "HEAD").strip() or "unknown",
        "source_dirty": bool(_git("status", "--porcelain").strip()),
        "generated_utc": _now(),
    }


def summarise(rows):
    counts = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    print(f"\n{len(rows)} pair verdict(s): {dict(sorted(counts.items()))}")
    groups = {}
    for row in rows:
        if row["status"] != "ok":
            groups.setdefault(row.get("detail", ""), []).append(row["id"])
    for detail, ids in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        print(f"  {len(ids):4d} x {detail[:160]}")
        for pid in ids[:3]:
            print(f"         {pid}")
    return counts


def compare_local(pair_id, keep):
    """Run the Local backend on one pair; print its IDF digest and verdict,
    to set beside the remote state's entry for the same pair."""
    import btap.simulation as simulation
    from tests.necb import plant_pair_support as pps

    pair = next((p for p in pps.enumerate_pairs() if p["id"] == pair_id), None)
    if pair is None:
        sys.exit(f"no such pair {pair_id!r}")
    work = pathlib.Path(keep or tempfile.mkdtemp(prefix="pair-local-"))
    model = _build_model(pair)
    try:
        result = simulation.run(model, run_dir=str(work / "run"),
                                weather={"epw": str(SWEEP.EPW),
                                         "ddy": str(SWEEP.DDY)},
                                sizing_only=True)
        where = pathlib.Path(result.run_dir)
    except Exception as error:                                # noqa: BLE001
        print(f"local run raised {type(error).__name__}: {error}"[:300])
        where = work / "run"
    err = SWEEP._read_err(where)
    out = {"id": pair_id,
           "idf_sha256": SWEEP._sha256(work / "run" / "in.idf"),
           **classify(err)}
    print(json.dumps(out, indent=1))
    return out


def _load_env_file(path):
    """`KEY=VALUE` lines into os.environ, never echoing a value. The named
    file WINS over the environment: a stale exported key otherwise shadowed
    a refreshed one in the file and every request came back 403. `$VAR` and
    `${VAR}` expand as `source` would, in file order, so a value derived
    from an earlier line (HBIX_SIM_ENDPOINT from HBIX_MCP_BASE_URL) works."""
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        quoted_literal = len(value) >= 2 and value[0] == value[-1] == "'"
        value = value.strip("'\"")
        os.environ[key] = value if quoted_literal else os.path.expandvars(value)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only-failed", action="store_true",
                    help="only the pairs the COMMITTED verdict records as not "
                         "ok, to check a fix (no write)")
    ap.add_argument("--limit", type=int, default=None,
                    help="only the first N pairs, for a smoke run (no write)")
    ap.add_argument("--check", action="store_true",
                    help="re-derive and DIFF against the committed verdict "
                         "without writing it")
    ap.add_argument("--jobs", type=int, default=None,
                    help="local build workers (default: sized from the free "
                         "CPUs and memory, or BTAP_SWEEP_WORKERS)")
    ap.add_argument("--transfers", type=int, default=DEFAULT_TRANSFERS,
                    help="concurrent HTTP uploads/result fetches (network I/O "
                         f"only; 1 = the old serial behaviour, at most {MAX_TRANSFERS})")
    ap.add_argument("--batch", type=int, default=250,
                    help=f"items per bulk submission (at most {MAX_BATCH})")
    ap.add_argument("--poll", type=int, default=60,
                    help="seconds between bulk status reads")
    ap.add_argument("--state", default=str(DEFAULT_STATE),
                    help="resumable state file (outside the tree)")
    ap.add_argument("--fresh", action="store_true",
                    help="discard the state file and start over")
    ap.add_argument("--keep-err", metavar="DIR", default=None,
                    help="also keep each downloaded eplusout.err under DIR")
    ap.add_argument("--compare-local", metavar="PAIR", default=None,
                    help="run ONE pair on the Local backend and print its "
                         "IDF digest and verdict, then exit")
    ap.add_argument("--env-file", metavar="PATH", default=None,
                    help="read HBIX_* variables from a KEY=VALUE file (e.g. "
                         ".env) without exporting them to a shell; the "
                         "file's values override the environment's")
    ap.add_argument("--export-verified", action="store_true",
                    help="derive the shipped sizing-verified pair list from the "
                         "COMMITTED verdict (no simulation), then exit")
    args = ap.parse_args()

    if args.export_verified:
        # No simulation, so nothing is re-sealed: the list is a projection of
        # the committed verdict, refused when the verdict describes another
        # catalogue, plant set or selection than the tree's.
        status = json.loads(STATUS.read_text(encoding="utf-8"))
        current = input_digests()
        moved = [k for k in ("catalogue_sha256", "plants_sha256", "selection_sha256")
                 if status["produced_by"].get(k) != current[k]]
        if moved:
            sys.exit(f"the committed verdict was sealed against other inputs ({moved}); "
                     "re-run the sweep before exporting")
        write_verified(status)
        return

    if args.env_file:
        _load_env_file(args.env_file)
    if args.jobs is None:
        from scripts._simulation_batch import BUILD_WORKER_GB, default_workers
        args.jobs = default_workers(BUILD_WORKER_GB)
    if args.jobs < 1:
        sys.exit("--jobs must be at least 1")
    if not 1 <= args.transfers <= MAX_TRANSFERS:
        sys.exit(f"--transfers must be between 1 and {MAX_TRANSFERS}")
    if not 1 <= args.batch <= MAX_BATCH:
        sys.exit(f"--batch must be between 1 and {MAX_BATCH}")
    state_path = pathlib.Path(args.state).resolve()
    if REPO_ROOT in state_path.parents:
        sys.exit("--state must live outside the repository: a file in the "
                 "tree makes it dirty, and a dirty tree cannot seal")

    if args.compare_local:
        compare_local(args.compare_local, args.keep_err)
        return

    committed = None
    if args.check:
        try:
            committed = json.loads(STATUS.read_text(encoding="utf-8"))
        except OSError as error:
            sys.exit(f"no committed verdict: {error}")

    _, withheld, _ = selection_sets()
    pairs = pairs_to_size()
    total = len(pairs)
    if args.only_failed:
        failing = {r["id"] for r in json.loads(STATUS.read_text(encoding="utf-8"))["pairs"]
                   if r["status"] != "ok"}
        pairs = [p for p in pairs if p["id"] in failing]
    if args.limit:
        pairs = pairs[:args.limit]
    print(f"{len(pairs)} of {total} supported non-row pair(s); "
          f"{len(withheld)} withheld pair(s) skipped (#267)", flush=True)

    remote = _remote()
    client = _mcp()
    # Keyed by the input digests, which cover the build's sources: results
    # are resumed exactly when nothing that decides a build has moved, so a
    # run made on a dirty tree can be sealed once that tree is committed.
    state = State(state_path, input_digests(), fresh=args.fresh)
    started = time.time()
    build_phase(state, pairs, args.jobs)
    upload_phase(state, remote, args.transfers)
    submit_phase(state, remote, client, args.batch)
    fetch = lambda: results_phase(state, remote, keep_err=args.keep_err,  # noqa: E731
                                  transfers=args.transfers)
    poll_phase(state, client, args.poll, fetch=fetch)
    fetch()
    print(f"remote phases done in {time.time() - started:.0f}s", flush=True)

    rows = verdict_rows(state, pairs)
    counts = summarise(rows)
    unjudged = [p["id"] for p in pairs
                if p["id"] not in {r["id"] for r in rows}]
    if unjudged:
        print(f"\n{len(unjudged)} pair(s) have no verdict yet "
              f"(e.g. {unjudged[:3]}); re-run to resume")
        sys.exit(1)
    failed = sum(n for s, n in counts.items() if s != "ok")

    if args.check:
        previous = {r["id"]: r["status"] for r in committed.get("pairs", [])}
        current = {r["id"]: r["status"] for r in rows}
        moved = {k: (previous.get(k), v) for k, v in current.items()
                 if previous.get(k) != v}
        stale = sorted(set(previous) - {p["id"] for p in pairs_to_size()})
        for pid in stale:
            print(f"  verdict has {pid!r}, which is no longer a supported "
                  "non-row pair")
        for pid, (was, now) in sorted(moved.items()):
            print(f"  MOVED {pid}: {was} -> {now}")
        print("\nno verdict moved" if not (moved or stale) else "")
        sys.exit(1 if (moved or stale) else 0)

    if args.limit or args.only_failed:
        print("\npartial sweep — NOT writing the verdict file")
        sys.exit(1 if failed else 0)

    identity = producer_identity(remote, withheld)
    if identity["source_dirty"]:
        print("\nthe tree is DIRTY — NOT writing the verdict. It seals from a "
              "clean tree only, so its source_revision names what ran. The "
              f"results are kept in {state_path}. Commit, then re-run with the "
              f"same --state and WITHOUT --fresh (--fresh discards them): the "
              "saved results are reused without resubmitting, provided no file "
              "in sources_sha256 (and no other input digest) changed since the "
              "run; if one did, the run refuses the state and only a --fresh "
              "sweep can seal.")
        sys.exit(1)
    payload = {"produced_by": identity,
               "pairs": sorted(rows, key=lambda r: r["id"])}
    STATUS.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    print(f"\nwrote {STATUS.relative_to(REPO_ROOT)}")
    write_verified(payload)
    sys.exit(0)


if __name__ == "__main__":
    main()
