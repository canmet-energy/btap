#!/usr/bin/env python3
"""Freeze the R4 scenario baselines (D-80 R4, PR-1 commit 2).

Runs every authored scenario (scenario_defs.py) and publishes
``manifest.json`` + ``baselines/`` — but only after every guarantee holds:

- CLEAN TREE: refuses to run with uncommitted changes (the baselines must
  be reproducible from a commit SHA);
- DETERMINISM: every scenario runs TWICE; 'exact' streams demand identical
  normalized output on both passes — variance forces a declared
  ``fragments`` policy or aborts the freeze;
- THE RUBY SEAL: every ``seal: ruby`` scenario also runs the Ruby CLI with
  mirrored argv and must agree — exit code equal, compare_runs-equivalent
  audit.json/report.json, audit.txt BYTE-identical. ``ruby-api:`` seals
  shell the named driver (ruby_tbd_compliance.rb / audit ruby_reference.rb)
  and compare the same way. ``python-only:<reason>`` is recorded verbatim,
  never silent;
- NON-VACUITY: annual baselines must carry energies + unmet hours; the
  thermal-bridging seal must show a thermal_bridging decision, a derated
  surface, the 3.1.1.7 article, and the infeasible-uprate warning on BOTH
  sides; exit-3's report.json must be the empty object;
- ENV HYGIENE: authored env only; any var named *KEY*/*TOKEN*/*SECRET*
  must carry a ``scenario-`` prefixed dummy;
- ATOMIC PUBLICATION: everything lands in a temp sibling, sha256'd, the
  manifest written last, then promoted — a partial freeze cannot land.

Provenance in the manifest is IMMUTABLE baseline provenance only (freeze
commit, engines, spec hash, seal tally). The validating CI run id is
EXTERNAL attestation (PR body + D-82) — never written here.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from threading import BoundedSemaphore

#: Keys this script ADDS to an authored scenario definition. The gate in
#: `tests/necb/test_frozen_scenarios.py` carries the same set, and a
#: new generated key has to be added to both.
GENERATED_SCENARIO_KEYS = frozenset({"baseline_sha256", "produced_by"})

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import runner  # noqa: E402
import scenario_defs  # noqa: E402

REPO_ROOT = runner.REPO_ROOT
sys.path.insert(0, str(REPO_ROOT))
from scripts._simulation_batch import (  # noqa: E402
    BATCH_BACKENDS,
    FREEZE_BACKEND_HELP,
    engine_records,
    select_backend,
)

RUBY_CLI = REPO_ROOT / "btap-necb" / "exe" / "btap-compliance.rb"
RUBY_TBD_DRIVER = (REPO_ROOT / "tests" / "necb" / "cross_language"
                   / "ruby_tbd_compliance.rb")
RUBY_AUDIT_DRIVER = (REPO_ROOT / "tests" / "audit"
                     / "cross_language" / "ruby_reference.rb")
TRANSITION_FIELDS = (
    "retired_seal", "last_cross_language_commit", "last_cross_language_run_id",
    "last_cross_language_run_url", "seal_transition_reason",
)
MAX_LOCAL_PREPARATION_PROCESSES = 8
MAX_REMOTE_IN_FLIGHT = 8
MAX_REMOTE_TRANSFERS = 4
MAX_PREPARED_REMOTE_JOBS = 8


#: The band a frozen scenario's energy intensity must fall in, kWh/m2.
#:
#: Deliberately WIDE. The corpus spans 3.2 (a `--quick` run simulating days
#: rather than a year) to 185 (a real full year), so this leaves roughly 30x
#: headroom below and 50x above. It is a sanity bound on a simulation result,
#: NOT a materiality threshold on a Code question — the point is to catch a
#: model that is physically absurd, never to express a view about how much
#: energy a compliant building may use.
#:
#: WHAT THIS GUARD DOES NOT CATCH, stated so nobody trusts it further than it
#: reaches. Sol's `130` measured a System 5 reference that completed with zero
#: severe and zero fatal errors AND a site EUI of about 314 kWh/m2 — squarely
#: inside this band — while refrigerating nothing: zone temperatures 9.32 to
#: 41.75 C against a 4 C setpoint, and 8,760 cooling-unmet hours in every zone.
#: A plausible total is not thermal control.
#:
#: The right check is ALL-HOURS zone control, and `report.json` does not carry
#: it — only `unmet_occupied_hours` and `zone_unmet_occupied_hours`, which a
#: real baseline legitimately pushes high (determination-01's proposed side
#: records 1,709.75 unmet cooling hours). A threshold on the occupied figure
#: would be a number I cannot justify rather than a check, so none is written
#: here. Carrying an all-hours metric is part of AHJ-19's reporting gap; when it
#: lands, this guard should grow a thermal-control arm beside the energy one.
EUI_SANE_MIN_KWH_M2 = 0.1
EUI_SANE_MAX_KWH_M2 = 10_000.0


def _implausible_eui(run):
    """Complaints about any side whose energy intensity is not a building's.

    Reads the run's own `report.json`; silent when the report carries no energy
    (a `--simulate none` scenario has none to check), because a missing number
    is not an absurd one.
    """
    report = (run.observations or {}).get("report") if run.observations else None
    if report is None:
        path = Path(run.run_dir) / "report.json"
        if not path.is_file():
            return []
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
    out = []
    for side in ("proposed", "reference"):
        block = report.get(side) or {}
        kwh = block.get("total_site_kwh")
        area = block.get("floor_area_m2") or report.get("floor_area_m2")
        # ABSENT is skipped; PRESENT AND ZERO is caught. `if not kwh` treated
        # them alike, so a `total_site_kwh` of 0 passed a guard that complains
        # about 50 (Fable's `131` F11). The docstring's reason — "a missing
        # number is not an absurd one" — does not cover zero, which is present
        # and absurd: a building that consumed nothing all year did not
        # simulate. Nothing freezes that way today; the guard simply did not
        # catch what it says it catches.
        if kwh is None or not area:
            continue
        if not kwh:
            out.append(f"  {side}: total_site_kwh is {kwh!r} — a building that "
                       f"consumed NOTHING over a year did not simulate")
            continue
        eui = kwh / area
        if not EUI_SANE_MIN_KWH_M2 <= eui <= EUI_SANE_MAX_KWH_M2:
            out.append(
                f"  {side}: {kwh:,.0f} kWh over {area:,.0f} m2 = "
                f"{eui:,.1f} kWh/m2, outside "
                f"[{EUI_SANE_MIN_KWH_M2}, {EUI_SANE_MAX_KWH_M2:,.0f}]")
    return out


def die(msg):
    sys.exit(f"FREEZE REFUSED: {msg}")


def git(*args):
    return subprocess.run(["git", "-C", str(REPO_ROOT), *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def check_env_hygiene(scenarios):
    for s in scenarios:
        for name, value in s.get("env", {}).items():
            secretish = any(t in name.upper() for t in ("KEY", "TOKEN", "SECRET"))
            if secretish and not str(value).startswith("scenario-"):
                die(f"{s['id']}: env var {name} must carry a "
                    "'scenario-' prefixed dummy, never a real value")


def seal_accounting(scenarios):
    active = {"python-only:post-handoff": 0, "python-only": 0}
    retired = {"ruby": 0, "ruby-api": 0}
    attestation = None
    for scenario in scenarios:
        seal = scenario["seal"]
        if seal == "python-only:post-handoff":
            missing = [field for field in TRANSITION_FIELDS if not scenario.get(field)]
            if missing:
                raise ValueError(f"{scenario['id']}: transition metadata missing {missing}")
            retired_seal = scenario["retired_seal"]
            if retired_seal == "ruby":
                retired["ruby"] += 1
            elif retired_seal.startswith("ruby-api:"):
                retired["ruby-api"] += 1
            else:
                raise ValueError(
                    f"{scenario['id']}: invalid retired_seal {retired_seal!r}")
            active["python-only:post-handoff"] += 1
            current = {
                "commit": scenario["last_cross_language_commit"],
                "run_id": scenario["last_cross_language_run_id"],
                "run_url": scenario["last_cross_language_run_url"],
            }
            if attestation is not None and current != attestation:
                raise ValueError("post-handoff scenarios disagree on final attestation")
            attestation = current
        elif seal.startswith("python-only:"):
            active["python-only"] += 1
        else:
            raise ValueError(f"{scenario['id']}: active product-Ruby seal {seal!r}")
    return active, retired, attestation


def check_required_python_engines(scenarios):
    if not any(scenario.get("api_call", {}).get("thermal_bridging")
               for scenario in scenarios):
        return
    try:
        import tbd

        from btap.codes.necb.envelope import thermal_bridging
    except ImportError as error:
        raise ValueError(
            "thermal-bridging scenario requires the pinned tbd engine in the "
            "FREEZER interpreter; run python/.venv/bin/python "
            "verification/scenarios/freeze.py") from error
    if tbd.VERSION != thermal_bridging.PINNED_TBD_VERSION:
        raise ValueError(
            f"thermal-bridging scenario loaded tbd {tbd.VERSION}, expected "
            f"{thermal_bridging.PINNED_TBD_VERSION}")


def _wants_energyplus(scenario):
    """Does this scenario RUN EnergyPlus? Two independent shapes: an API
    scenario simulating anything but 'none' (the kwarg defaults to
    'annual', so an absent key still means a real run), and a CLI argv
    carrying --simulate annual|sizing."""
    if scenario.get("kind") == "api":
        if scenario.get("api_call", {}).get("simulate", "annual") != "none":
            return True
    argv = scenario.get("argv", [])
    for index, token in enumerate(argv[:-1]):
        if token == "--simulate" and argv[index + 1] in ("annual", "sizing"):
            return True
    return False


def check_required_energyplus(scenarios):
    """SEPARATE from the tbd check above: those are different engines with
    different failure modes, and a freeze that silently lacks EnergyPlus
    would die deep inside a scenario instead of at the door."""
    wanting = [s["id"] for s in scenarios if _wants_energyplus(s)]
    if not wanting:
        return
    runner._sys_path_python()
    try:
        from btap.simulation.engine import ensure_energyplus
        ensure_energyplus()
    except Exception as error:  # noqa: BLE001 — every failure is the same answer
        die("scenarios need a working EnergyPlus engine in the FREEZER "
            f"interpreter and none resolved ({error!r}).\n"
            f"  affected: {', '.join(wanting)}\n"
            "  run python/.venv/bin/python verification/scenarios/freeze.py "
            "in the container image (or set BTAP_ENERGYPLUS).")


def normalized_streams(sc, run):
    return {stream: runner.normalize(getattr(run, stream),
                                     run.run_dir or "<none>", run.scratch)
            for stream in ("stdout", "stderr")}


def _scenario_with_remote_pin(sc, remote_engine_version):
    scenario_env = sc.get("env", {})
    if remote_engine_version and "BTAP_ENERGYPLUS" in scenario_env:
        # This scenario deliberately tests local engine discovery. A remote
        # backend ignores BTAP_ENERGYPLUS and would execute a different test.
        return {
            **sc,
            "argv": [*sc["argv"], "--backend", "local"],
            "env": {
                **scenario_env,
                "BTAP_SCENARIO_BACKEND": "local",
            },
        }
    if not remote_engine_version:
        return sc
    return {
        **sc,
        "env": {
            **scenario_env,
            "BTAP_REMOTE_ENGINE_VERSION": remote_engine_version,
        },
    }


def _scenario_backend(sc, backend):
    if backend == "remote" and "BTAP_ENERGYPLUS" in sc.get("env", {}):
        return "local"
    return backend


def run_python_side(sc, ctx_root, tag, remote_engine_version=None, *,
                    deferred_state_dir=None, replay=False):
    run_dir = ctx_root / "runs" / f"{sc['id']}-{tag}"
    if replay and run_dir.exists():
        if not run_dir.resolve().is_relative_to(
                (ctx_root / "runs").resolve()):
            raise RuntimeError(
                f"scenario replay directory escapes its workspace: {run_dir}"
            )
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    ctx = runner.make_ctx(run_dir, CTX_CORPUS, CTX_LONE)
    backend = _scenario_backend(sc, "remote" if remote_engine_version else "local")
    scenario = _scenario_with_remote_pin(sc, remote_engine_version)
    scenario_env = dict(scenario.get("env", {}))
    has_remote_config_override = any(
        name in scenario_env for name in ("HBIX_SIM_ENDPOINT", "HBIX_API_KEY"))
    if (backend == "remote" and deferred_state_dir is not None
            and not has_remote_config_override):
        deferred_state_dir = Path(deferred_state_dir)
        deferred_state_dir.mkdir(parents=True, exist_ok=True)
        scenario_env.update({
            "BTAP_REMOTE_DEFER_STATE_DIR": str(deferred_state_dir),
            "BTAP_REMOTE_DEFER_ATTEMPT_ROOT": str(run_dir),
        })
        scenario = {**scenario, "env": scenario_env}
    return runner.execute(
        scenario, run_dir, ctx,
        backend=backend)


def _remote_deferred_marker(run):
    evidence = run.stderr or ""
    if run.observations:
        evidence += json.dumps(run.observations, sort_keys=True, default=str)
    return "BTAP_REMOTE_SIMULATION_DEFERRED:" in evidence


def _ready_remote_states(state_dir):
    ready = []
    for path in sorted(Path(state_dir).glob("*/state.json")):
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("status") == "ready":
            ready.append(path)
    return ready


def _process_remote_job(state_path, transfer_slots):
    from btap.simulation import Remote
    from btap.simulation.backends import _write_json_atomically

    state_path = Path(state_path)
    job_dir = state_path.parent
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("schema") != 1 or state.get("status") != "ready":
        raise RuntimeError(
            f"remote queue received an invalid prepared job at {state_path}"
        )
    state["status"] = "uploading"
    _write_json_atomically(state_path, state)
    request = state["request"]
    try:
        remote = Remote(
            workflow_type=request["workflow_type"],
            engine_version=request["engine_version"],
            weather_format=request["weather_format"],
            weather_station_id=request["weather_station_id"],
            upload_weather=request["upload_weather"],
            queue=state["queue"],
            timeout_seconds=state["timeout_seconds"],
            poll_seconds=state["poll_seconds"],
            provenance_path=str(job_dir / "provenance.jsonl"),
        )
        payload_path = job_dir / "payload.bin"
        payload = payload_path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != state.get("payload_sha256"):
            raise RuntimeError(
                f"prepared remote payload is corrupt for stage {state['stage']}"
            )
        weather_path = state.get("weather_path")
        if weather_path:
            epw = Path(weather_path)
            if not epw.is_file():
                raise RuntimeError(
                    f"prepared remote weather file is missing for stage "
                    f"{state['stage']}"
                )
            if hashlib.sha256(epw.read_bytes()).hexdigest() != request.get(
                    "weather_sha256"):
                raise RuntimeError(
                    f"prepared remote weather file changed for stage "
                    f"{state['stage']}"
                )
        with transfer_slots:
            if weather_path:
                remote._weather_key = remote._upload_weather(epw)
            model_id = remote._upload(payload, state["filename"])
            job_id = remote._submit(model_id)
        state.update(status="submitted", job_id=job_id)
        _write_json_atomically(state_path, state)
        remote._poll(job_id)
        with transfer_slots:
            remote._download(job_id, job_dir / "result")
        provenance = [
            json.loads(line)
            for line in (job_dir / "provenance.jsonl").read_text(
                encoding="utf-8").splitlines()
            if line.strip()
        ]
        if len(provenance) != 1 or provenance[0].get("job_id") != job_id:
            raise RuntimeError(
                f"remote job {job_id} did not produce exactly one provenance record"
            )
        state.update(
            status="complete",
            engine_provenance_record=provenance[0],
        )
        _write_json_atomically(state_path, state)
        return state_path
    except Exception as error:
        state.update(status="failed", error=str(error))
        _write_json_atomically(state_path, state)
        raise


def run_determinism_passes(scenarios, ctx_root, backend,
                           remote_engine_version=None):
    """Prepare remotely simulated stages locally, then replay after HBIX.

    Each scenario stops at its first unfinished simulation. Its dependency
    order is therefore preserved while independent scenarios continue
    preparing; local SDK processes, remote jobs, and transfers have separate
    bounds.
    """
    if backend != "remote" or not scenarios:
        return [], []
    tasks = [(scenario, tag)
             for scenario in scenarios for tag in ("a", "b")]
    pending = deque(tasks)
    ready_jobs = deque()
    runs = {}
    local_futures = {}
    remote_futures = {}
    transfer_slots = BoundedSemaphore(MAX_REMOTE_TRANSFERS)
    failure = None

    with (ThreadPoolExecutor(
              max_workers=min(MAX_LOCAL_PREPARATION_PROCESSES, len(tasks)))
          as local_pool,
          ThreadPoolExecutor(max_workers=MAX_REMOTE_IN_FLIGHT) as remote_pool):
        while (local_futures or remote_futures
               or (failure is None and (pending or ready_jobs))):
            while (failure is None and pending
                   and len(local_futures) < MAX_LOCAL_PREPARATION_PROCESSES
                   and len(local_futures) + len(ready_jobs)
                   < MAX_PREPARED_REMOTE_JOBS):
                task = pending.popleft()
                scenario, tag = task
                task_id = hashlib.sha256(
                    f"{scenario['id']}\0{tag}".encode("utf-8")
                ).hexdigest()
                state_dir = (
                    Path(ctx_root) / "remote-jobs" / task_id)
                future = local_pool.submit(
                    run_python_side, scenario, ctx_root, tag,
                    remote_engine_version,
                    deferred_state_dir=state_dir, replay=True)
                local_futures[future] = (task, state_dir)

            while (failure is None and ready_jobs
                   and len(remote_futures) < MAX_REMOTE_IN_FLIGHT):
                task, state_path = ready_jobs.popleft()
                future = remote_pool.submit(
                    _process_remote_job, state_path, transfer_slots)
                remote_futures[future] = (task, state_path)

            futures = tuple(local_futures) + tuple(remote_futures)
            if not futures:
                if failure is None and (pending or ready_jobs):
                    failure = RuntimeError(
                        "remote scenario scheduler stalled with queued work"
                    )
                break
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                if future in local_futures:
                    task, state_dir = local_futures.pop(future)
                    try:
                        run = future.result()
                        ready = _ready_remote_states(state_dir)
                        deferred = _remote_deferred_marker(run)
                        if ready:
                            if len(ready) != 1 or not deferred:
                                raise RuntimeError(
                                    f"{task[0]['id']}/{task[1]} prepared "
                                    "a remote job without one matching deferral"
                                )
                            ready_jobs.append((task, ready[0]))
                        elif deferred:
                            raise RuntimeError(
                                f"{task[0]['id']}/{task[1]} deferred without "
                                "a prepared remote job"
                            )
                        else:
                            expected_exit = task[0].get("expect_exit")
                            if (expected_exit is not None
                                    and run.exit_code != expected_exit):
                                raise RuntimeError(
                                    f"{task[0]['id']}/{task[1]} exited "
                                    f"{run.exit_code}, expected {expected_exit}"
                                    f"\n{(run.stderr or '')[-1500:]}"
                                )
                            runs[(task[0]["id"], task[1])] = run
                    except Exception as error:
                        if failure is None:
                            failure = error
                else:
                    task, state_path = remote_futures.pop(future)
                    try:
                        future.result()
                        if failure is None:
                            pending.append(task)
                    except Exception as error:
                        if failure is None:
                            failure = error

    if failure is not None:
        die(f"remote scenario scheduling failed: {failure}")
    if len(runs) != len(tasks):
        die(f"remote scenario scheduling completed {len(runs)} of "
            f"{len(tasks)} runs")
    ordered = [runs[(scenario["id"], tag)]
               for scenario, tag in tasks]
    remote_jobs = Path(ctx_root) / "remote-jobs"
    if remote_jobs.exists():
        shutil.rmtree(remote_jobs)
    return ordered[::2], ordered[1::2]


def require_remote_engine_pin(invocation, fail):
    """The service request must name the exact local EnergyPlus pin."""
    runner._sys_path_python()
    from btap.simulation import engine

    actual = (invocation.get("producer") or {}).get("energyplus")
    if actual != engine.PINNED_BUILD:
        fail("remote freeze requires the local pinned EnergyPlus build "
             f"{engine.PINNED_BUILD}; the worker reported {actual!r}")
    return engine.PINNED_BUILD


def remote_engine_records(run, expected_engine, scenario_id, required):
    return engine_records(getattr(run, "remote_provenance", []),
                          expected_engine, scenario_id, required=required)


def _remote_identity(records):
    """Stable comparison across the two passes, ignoring per-job ids."""
    fields = ("endpoint_host", "energyplus", "container_digest", "platform",
              "architecture")
    return sorted(tuple(record[field] for field in fields)
                   for record in records)


def ruby_cli_seal(sc, ctx_root, py_run, spec, cr):
    """Mirrored-argv Ruby run; exit + spec files must agree.

    The seal demands EXACTLY what Leg B proved — audit.json/report.json
    under the spec rules plus exit-code equality. audit.txt is deliberately
    NOT cross-language-sealed for pipeline runs: nested hashes in narrative
    inputs render language-idiomatically (Ruby {:a=>1} vs Python {'a': 1}),
    which is why Leg B itself never compared it; the narrative IS still
    frozen (Python-vs-frozen-Python) as a baseline. The audit-unit
    scenario's byte contract (B6's real guarantee) is sealed separately."""
    run_dir = ctx_root / "runs" / f"{sc['id']}-ruby"
    run_dir.mkdir(parents=True)
    ctx = runner.make_ctx(run_dir, CTX_CORPUS, CTX_LONE)
    rb = runner._execute_cli(sc, run_dir, ctx, argv0=["ruby", str(RUBY_CLI)])
    problems = []
    if rb.exit_code != py_run.exit_code:
        problems.append(f"exit {rb.exit_code} (ruby) != {py_run.exit_code} (python)")
    for name in sc.get("files", []):
        diffs = []
        cr.compare_file(str(run_dir), str(py_run.run_dir), name, spec, diffs)
        problems.extend(diffs)
    return problems


def ruby_api_seal(sc, ctx_root, py_run, spec, cr):
    driver = RUBY_TBD_DRIVER if "tbd" in sc["seal"] else RUBY_AUDIT_DRIVER
    run_dir = ctx_root / "runs" / f"{sc['id']}-ruby"
    run_dir.mkdir(parents=True, exist_ok=True)  # the audit driver writes into an existing dir
    proc = subprocess.run(["ruby", str(driver), str(run_dir)],
                          capture_output=True, text=True,
                          env={**runner._base_env(),
                               "BUNDLE_GEMFILE": ""},
                          cwd=str(REPO_ROOT), check=False)
    if proc.returncode != 0:
        return [f"ruby driver failed: {proc.stderr[-1500:]}"]
    problems = []
    for name in sc.get("files", []):
        diffs = []
        cr.compare_file(str(run_dir), str(py_run.run_dir), name, spec, diffs)
        problems.extend(diffs)
    # Only "exact"-mode text (the audit-unit byte contract, B6's real
    # guarantee) is cross-language-sealed; "normalized" pipeline narratives
    # carry language-idiomatic nested-hash renderings Leg B never compared.
    for name, mode in sc.get("text_files", {}).items():
        if mode != "exact":
            continue
        a, b = run_dir / name, Path(py_run.run_dir) / name
        if not (a.is_file() and b.is_file()):
            problems.append(f"{name} missing on one side of the API seal")
        elif a.read_text(encoding="utf-8") != b.read_text(encoding="utf-8"):
            problems.append(f"{name} not byte-identical across the API seal")
    if "tbd" in sc["seal"]:
        problems.extend(tb_non_vacuity(run_dir, "ruby"))
        problems.extend(tb_non_vacuity(Path(py_run.run_dir), "python"))
    return problems


def tb_non_vacuity(run_dir, side):
    """STRUCTURED assertions (post-merge review: substring checks could be
    satisfied by coverage text alone) — the decision-level entry with a
    positive derated count, the 3.1.1.7 article on it, and the specific
    infeasible-uprate warning, on BOTH sealed sides."""
    problems = []
    audit = json.loads((run_dir / "audit.json").read_text(encoding="utf-8"))
    entries = audit if isinstance(audit, list) else audit.get("entries", [])
    tb = [e for e in entries if e.get("step") == "thermal_bridging"]
    decisions = [e for e in tb if e.get("level") == "decision"]
    if not decisions:
        problems.append(f"TB seal ({side}): no DECISION-level "
                        "thermal_bridging entry")
    else:
        d = decisions[0]
        derated = (d.get("inputs") or {}).get("surfaces_derated")
        if not (isinstance(derated, (int, float)) and derated > 0):
            problems.append(f"TB seal ({side}): surfaces_derated is "
                            f"{derated!r}, expected > 0")
        if "3.1.1.7" not in str(d.get("article", "")):
            problems.append(f"TB seal ({side}): the decision's article "
                            "does not cite 3.1.1.7")
    if not any(e.get("level") == "warning"
               and "Unable to uprate" in str(e.get("action", ""))
               for e in tb):
        problems.append(f"TB seal ({side}): no 'Unable to uprate' warning")
    return problems


#: IMMUTABLE records, guarded on EVERY path. D-84's final cross-language
#: attestation names a specific commit and CI run, and D-103 keeps it:
#: neither may be reduced nor recreated. A full freeze does not get to
#: invent one.
#:
#: My first version guarded these only when a scope carried baselines
#: forward, which left the full path unwired — mutating what `main()` passes
#: as `final_attestation` to `{"commit": "1"*40, "run_id": 2}` passed 30
#: tests, across every scoped-freeze test, the seal-transition suite and
#: manifest integrity (Sol, `237`). And my "full freeze may move all of
#: them" control ASSERTED that a fabricated attestation is accepted, which
#: contradicts the decision it was meant to respect.
IMMUTABLE_PROVENANCE = ("final_cross_language_attestation",
                        "attestation_note")

#: Fields a FULL freeze may legitimately move — it owns the whole corpus, so
#: a changed seal tally is a real result — and a SCOPE may not, because it
#: re-ran a subset and cannot speak for the rest. The one exception is a
#: scenario the scope ADDS; see `_scoped_seal_tallies`.
SCOPE_ONLY_PROVENANCE = ("active_seals", "retired_seals")

#: Declared as data so `tests/test_scoped_freeze.py` can drop one
#: field at a time and prove each is guarded.
CORPUS_WIDE_PROVENANCE = SCOPE_ONLY_PROVENANCE + IMMUTABLE_PROVENANCE


def assemble_scope(frozen, carried, baselines, previous, all_ids, runner,
                   fail):
    """Carry the unselected baselines in, verify everything, return the set.

    Extracted from `main()` so the POSITIVE scoped-freeze path can be tested
    without an engine. `228` asked for a successful synthetic scope proving
    both the selected and carried sides, and `231` recorded that the
    refusals were still only strings grepped out of this file. Neither is
    testable while the logic lives inside the function that runs
    EnergyPlus; `tests/test_scoped_freeze.py` now drives this.

    `fail` is the caller's abort — `die` in production — so a test can
    observe a refusal as an exception instead of a process exit.
    """
    for sc in carried:
        source = runner.BASELINES / sc["id"]
        if not source.is_dir():
            # A scenario with no baseline FILES has no directory: Git does
            # not store an empty one, so `internal-dead-remote` is absent on
            # every fresh clone and in every new worktree — which is where
            # DEVELOPERS.md says to freeze. Refusing there made `--scenario`
            # unusable in its documented setting (Fable, `228`).
            if sc.get("baseline_sha256"):
                fail(f"{sc['id']} declares baselines but {source} is "
                     "missing; a scoped freeze cannot carry forward a "
                     "baseline that is not there.")
            (baselines / sc["id"]).mkdir(parents=True)
            continue
        shutil.copytree(source, baselines / sc["id"])
    frozen = frozen + carried
    frozen.sort(key=lambda sc: all_ids.index(sc["id"]))

    # The guard that makes a scoped freeze safe: the manifest it is about to
    # write must describe EVERY defined scenario, and the staged tree must
    # hold a directory for each. Anything less and the promotion deletes
    # baselines while publishing a manifest that agrees with the deletion.
    written = [sc["id"] for sc in frozen]
    if written != all_ids:
        fail("refusing to promote: the manifest would describe "
             f"{len(written)} scenarios and {len(all_ids)} are defined. "
             f"Missing {sorted(set(all_ids) - set(written))}, "
             f"unexpected {sorted(set(written) - set(all_ids))}.")
    absent = [i for i in all_ids if not (baselines / i).is_dir()]
    if absent:
        fail(f"refusing to promote: no staged baseline directory for "
             f"{absent}")
    # THE verification, for every entry — carried and re-run alike. A scope
    # published a corrupted baseline under its stale hash and an undeclared
    # extra file and reported success, because nothing compared the staged
    # tree against the manifest about to describe it (Fable, `228`).
    #
    # I first wrote this as two checks, one at carry time against the
    # committed hashes and this one at promotion time. The mutation matrix
    # said the carry-time half caught nothing the staged half did not:
    # disabling it killed no test, because for a carried entry the two
    # manifests hold the same hashes. One check, in the place that covers
    # every entry, is the whole property —
    # `test_a_RE_RUN_scenario_whose_hash_is_wrong_refuses` is the case the
    # carry-time version could never have caught.
    staged_problems = []
    previous_baselines = runner.BASELINES
    runner.BASELINES = baselines
    try:
        for sc in frozen:
            staged_problems.extend(
                runner.verify_baselines(sc, {"scenarios": frozen}))
    finally:
        runner.BASELINES = previous_baselines
    if staged_problems:
        fail("refusing to promote: the staged tree does not match the "
             "manifest about to describe it:\n  "
             + "\n  ".join(staged_problems))
    return frozen


def _scoped_seal_tallies(frozen, previous):
    """The seal tallies a SCOPED freeze may publish: the previous ones, plus
    one `python-only` per scenario the scope ADDS with a first-freeze seal.

    `main()` lets a scope name a scenario the manifest does not hold yet, and
    the tallies are counted from every definition, so adding one necessarily
    moves `active_seals` by exactly its seal. Refusing that made a full freeze
    — every parity-lane annual run — the only way to add one sizing scenario
    (#228 item 5). Nothing else may move: a re-run scenario keeps its seal, and
    an added `post-handoff` seal would claim D-84's attestation for a scenario
    that post-dates it, so it is not allowed for here and is refused.
    """
    provenance = previous.get("provenance") or {}
    previous_ids = {sc["id"] for sc in previous.get("scenarios", [])}
    added = sum(1 for sc in frozen
                if sc["id"] not in previous_ids
                and sc.get("seal", "").startswith("python-only:")
                and sc.get("seal") != "python-only:post-handoff")
    expected = {field: provenance.get(field) for field in SCOPE_ONLY_PROVENANCE}
    if added and isinstance(expected["active_seals"], dict):
        active = dict(expected["active_seals"])
        active["python-only"] = active.get("python-only", 0) + added
        expected["active_seals"] = active
    return expected


def assemble_manifest(frozen, previous, carried, this_producer,
                      active_seals, retired_seals, final_attestation,
                      dirty, commit, runner, fail, spec_sha256=None,
                      sample_manifest_sha256=None):
    """Build the manifest and GUARD the corpus-wide fields a scope must keep.

    Extracted from `main()` for the same reason as `assemble_scope()`: the
    property could not be executed while it lived inside the function that
    runs EnergyPlus. `231` required a witness for the seal, attestation and
    `spec_sha256` half specifically, and `233` measured the gap — removing
    `final_cross_language_attestation` from the guarded tuple left all
    sixteen scoped-freeze tests green, because the only thing watching it
    was a source-substring assertion.

    `fail` is the caller's abort, so a test sees a refusal as an exception
    rather than a process exit.
    """
    counts = {}
    for sc in frozen:
        counts[sc["lane"]] = counts.get(sc["lane"], 0) + 1
    if spec_sha256 is None:
        spec_sha256 = runner.sha256(
            REPO_ROOT / "verification" / "spec.json")
    if sample_manifest_sha256 is None:
        sample_manifest_sha256 = runner.sha256(
            runner.REPO_ROOT / "scripts" / "sample_manifest.json")

    manifest = {
        "version": 2,
        "spec_sha256": spec_sha256,
        "provenance": {
            # `commit` is INFORMATIONAL history: which commit produced this
            # freeze. Nothing requires it to be reachable from a later HEAD
            # (Sol, `227`) — that assertion proved only that a freeze commit
            # remained in one Git lineage, and its two firings were
            # self-created outages after squash merges rewrote the history it
            # read.
            "commit": commit, "dirty": dirty,
            # The seven machinery hashes are GONE. A hash of `runner.py`
            # proved that `runner.py` changed, not whether the change
            # weakened comparison, and it made every file it covered
            # expensive to touch: 28 of 89 manifest commits here touched no
            # baseline file. The comparator's behaviour is tested directly in
            # `tests/test_comparator_contract.py`.
            #
            # `spec_sha256` above is deliberately kept: it pins the
            # adjudicated comparison RULES, which is a different claim from
            # pinning the source of the code that applies them.
            # WHO ran THIS freeze invocation. Per-scenario identity lives
            # on each scenario entry as `produced_by`, because a scoped
            # freeze leaves most baselines untouched and this block cannot
            # describe them (Sol, `228`). A record, never a gate — no test
            # compares either against the running machine, because a
            # baseline frozen on one host must stay verifiable on another.
            "openstudio_cli": this_producer["openstudio_cli"],
            "producer": this_producer["producer"],
            "producer_scope": ("this invocation only; each scenario's "
                               "`produced_by.source` records its source "
                               "commit and dirty state. `source: null` marks "
                               "legacy source provenance as unknown; never "
                               "infer it from this corpus-wide commit"),
            "active_seals": active_seals,
            "retired_seals": retired_seals,
            "final_cross_language_attestation": final_attestation,
            "attestation_note": "the final cross-language CI run validates "
                                "its own ancestor commit; its immutable run "
                                "identity is retained after product-Ruby retirement",
        },
        "corpus": {"generator": "python",
                   "sample_manifest_sha256": sample_manifest_sha256},
        "counts": counts,
        "scenarios": frozen,
        "uncovered": scenario_defs.UNCOVERED,
    }
    # A SCOPED freeze may change only what it re-ran. These fields describe
    # the whole corpus or are immutable records, so a scope that moves one has
    # a bug — and the count guard in `assemble_scope` cannot see it, because
    # the scenario count stays right while the content is destroyed.
    previous_provenance = previous.get("provenance") or {}
    # THE IMMUTABLE HALF, on every path. A full freeze may re-seal; it may
    # not mint a new D-84 attestation.
    for field in IMMUTABLE_PROVENANCE:
        if field in previous_provenance and (
                manifest["provenance"].get(field)
                != previous_provenance.get(field)):
            fail("refusing to promote: provenance." + field + " is "
                 "IMMUTABLE — D-84's final cross-language attestation names "
                 "a specific commit and CI run, and D-103 keeps it: it may "
                 "be neither reduced nor recreated.\n"
                 f"  was: {json.dumps(previous_provenance.get(field))}\n"
                 f"  now: {json.dumps(manifest['provenance'].get(field))}")
    if carried:
        expected = _scoped_seal_tallies(frozen, previous)
        for field in SCOPE_ONLY_PROVENANCE:
            if manifest["provenance"].get(field) != expected.get(field):
                fail("refusing to promote: a scoped freeze changed "
                     f"provenance.{field}, which describes the whole corpus "
                     "rather than the scenarios re-run.\n"
                     f"  was: {json.dumps(previous_provenance.get(field))}\n"
                     f"  now: {json.dumps(manifest['provenance'].get(field))}\n"
                     "D-84's attestation in particular is immutable (Sol, "
                     "`227`).")
        if manifest["spec_sha256"] != previous.get("spec_sha256"):
            fail("refusing to promote: a scoped freeze changed spec_sha256. "
                 "The comparison rules moved, so every baseline needs "
                 "re-verifying — run a full freeze.")
    return manifest


def promote(staged_baselines, staged_manifest, dest_baselines,
            dest_manifest, mover=shutil.move):
    """Backup-swap promotion (the export_goldens pattern): the previous
    valid baselines+manifest survive failures injected before each move and
    during either cross-device publication move, and a failed first
    publication leaves neither newcomer standing. The two backup moves are
    same-filesystem atomic renames in production. ``mover`` is injectable for
    the negative controls; production always uses shutil.move."""
    backup_b = Path(str(dest_baselines) + f".backup.{os.getpid()}")
    backup_m = Path(str(dest_manifest) + f".backup.{os.getpid()}")
    moved_b = moved_m = False
    existed_b = dest_baselines.exists()
    existed_m = dest_manifest.exists()
    try:
        if existed_b:
            mover(str(dest_baselines), str(backup_b))
            moved_b = True
        if existed_m:
            mover(str(dest_manifest), str(backup_m))
            moved_m = True
        mover(str(staged_baselines), str(dest_baselines))
        mover(str(staged_manifest), str(dest_manifest))
    except BaseException:
        # A cross-device move may raise after copying some or all of the
        # newcomer. Remove whatever occupies a vacated or formerly absent
        # destination before restoring the previous pair.
        if (moved_b or not existed_b) and dest_baselines.exists():
            shutil.rmtree(str(dest_baselines))
        if (moved_m or not existed_m) and dest_manifest.exists():
            os.remove(str(dest_manifest))
        if moved_b and backup_b.exists():
            shutil.move(str(backup_b), str(dest_baselines))
        if moved_m and backup_m.exists():
            shutil.move(str(backup_m), str(dest_manifest))
        raise
    for backup in (backup_b, backup_m):
        if backup.exists():
            (shutil.rmtree if backup.is_dir() else os.remove)(str(backup))


def publish_freeze(manifest, baselines):
    """Write and atomically promote one fully assembled freeze."""
    if baselines is None:
        staging = Path(tempfile.mkdtemp(prefix="freeze-out-"))
        baselines = staging / "baselines"
        baselines.mkdir()
    else:
        staging = baselines.parent
    staged_manifest = staging / "manifest.json"
    staged_manifest.write_text(
        json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    promote(baselines, staged_manifest, runner.BASELINES, runner.MANIFEST)


def producer_identity():
    """What actually produced this freeze, as far as it can be established.

    WHY THIS EXISTS. The manifest already pins the SOURCE — a commit, three
    harness hashes, the sample manifest — and because the scenarios' weather
    is COMMITTED (`tests/fixtures/weather/*.epw`/`.ddy`), that commit
    pins the weather bytes too. What it did not pin is the PRODUCER.
    `openstudio_cli` is a version STRING a machine reports; two laptops can
    report `3.11.0+241b8abb4d` while running different EnergyPlus builds, and
    CI never freezes, so the producer has always been whichever developer
    machine ran this script.

    EVERYTHING IS PROBED IN THE WORKER INTERPRETER, not this one. Scenario
    subprocesses run under `runner.python_exe()`, where `BTAP_PYTHON` takes
    precedence, and the worker's `Local.execute` calls its OWN
    `engine.ensure_energyplus()`. Probing `openstudio` and the engine here
    recorded the DRIVER's stack: under a controlled override the record said
    `python_worker=3.99.0` at `/other/python` while still reporting the
    driver's OpenStudio and EnergyPlus — false provenance whenever the two
    environments carry different builds (Sol, PR #80). The driver's own values
    are kept beside them, labelled, so a divergence is visible rather than
    hidden behind one ambiguous field.

    A BARE VERSION IS REFUSED. The build suffix is the entire reason this
    field exists — `25.2.0` is exactly what hides two engines — so a
    successful probe returning `EnergyPlus, Version 25.2.0` records NULL
    rather than a value that cannot distinguish anything.

    For a local freeze, these fields are a record, not a gate. For a remote
    freeze, the local EnergyPlus identity is additionally checked against the
    code pin before it is sent to HBIX. Verification never compares recorded
    producer identities with the current host: a baseline frozen on one host
    must remain verifiable on another.

    The local producer probe cannot fill `container_digest`. The CI image's
    tag pins the recipe, not the built bytes; a true digest is available only
    at runtime. A remote freeze records the service-reported worker digest in
    each scenario's `produced_by.remote_runs`.

    Every probe fails SOFT. A freeze must not break because an identity could
    not be read; an absent field says "unknown", which is honest, where a
    raised exception would just stop the work.
    """
    import platform
    import re

    #: A version WITH a build suffix. The suffix is mandatory: see the
    #: docstring.
    ENGINE_RE = re.compile(r"^\d+\.\d+\.\d+-[0-9A-Za-z]+$")

    identity = {
        "openstudio": None,
        "energyplus": None,
        "python_driver": platform.python_version(),
        "python_worker": None,
        "platform": platform.platform(),
        "container_digest": None,
    }

    # One probe, in the interpreter that will actually run the scenarios.
    probe = (
        "import platform, sys\n"
        "print('python', platform.python_version())\n"
        "print('exe', sys.executable)\n"
        "try:\n"
        "    import openstudio\n"
        "    print('openstudio', openstudio.openStudioLongVersion())\n"
        "except Exception: pass\n"
        "try:\n"
        "    import subprocess\n"
        "    from btap.simulation import engine\n"
        "    out = subprocess.run([str(engine.ensure_energyplus()), "
        "'--version'], capture_output=True, text=True, timeout=120)\n"
        "    if out.returncode == 0:\n"
        "        text = (out.stdout or out.stderr).strip()\n"
        "        print('energyplus', text.split()[-1] if text else '')\n"
        "except Exception: pass\n")
    try:
        runner._sys_path_python()
        worker = runner.python_exe()
        env = dict(os.environ)
        env["PYTHONPATH"] = (str(runner.SRC_ROOT) + os.pathsep
                             + env.get("PYTHONPATH", "")).rstrip(os.pathsep)
        out = subprocess.run([str(worker), "-c", probe], capture_output=True,
                             text=True, check=False, timeout=600, env=env)
        if out.returncode == 0:
            for line in out.stdout.strip().splitlines():
                key, _, value = line.partition(" ")
                value = value.strip()
                if key == "python" and re.fullmatch(r"\d+\.\d+\.\d+", value):
                    identity["python_worker"] = value
                elif key == "exe" and value:
                    identity["python_worker_executable"] = value
                elif key == "openstudio" and value:
                    identity["openstudio"] = value
                elif key == "energyplus" and ENGINE_RE.match(value):
                    identity["energyplus"] = value
    except Exception:  # noqa: BLE001 — an unknown identity is not a failure
        pass

    # The DRIVER's own stack, beside the worker's, so a divergence is visible.
    try:
        import openstudio

        identity["openstudio_driver"] = openstudio.openStudioLongVersion()
    except Exception:  # noqa: BLE001
        pass
    try:
        from btap.simulation import engine

        out = subprocess.run([str(engine.ensure_energyplus()), "--version"],
                             capture_output=True, text=True, check=False,
                             timeout=120)
        if out.returncode == 0:
            text = (out.stdout or out.stderr).strip()
            candidate = text.split()[-1] if text else ""
            if ENGINE_RE.match(candidate):
                identity["energyplus_driver"] = candidate
    except Exception:  # noqa: BLE001
        pass
    return identity


def invocation_producer():
    """The producer record for this invocation, with a soft CLI probe."""
    openstudio_cli = None
    try:
        out = subprocess.run(
            ["openstudio", "openstudio_version"], capture_output=True,
            text=True, check=False, timeout=120)
        if out.returncode == 0:
            openstudio_cli = out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return {"producer": producer_identity(),
            "openstudio_cli": openstudio_cli}


def scenario_producer(invocation, commit, dirty, backend="local",
                      remote_runs=None):
    """Attach the source revision to the producer that made one scenario.

    Older manifest entries have `source: null`: their original source commit
    and dirty state cannot be attributed from the corpus-wide last-freeze
    commit, so that provenance is explicitly unknown.
    """
    source = None
    if (isinstance(commit, str) and len(commit) == 40
            and all(char in "0123456789abcdef" for char in commit)
            and type(dirty) is bool):
        source = {"commit": commit, "dirty": dirty}
    result = {
        **invocation,
        "source": source,
    }
    if backend == "remote":
        result["backend"] = "remote"
        result["remote_runs"] = list(remote_runs or [])
    return result


def load_freeze_environment():
    """Load external state once; tests may supply the same data in memory."""
    sample_manifest = runner.REPO_ROOT / "scripts" / "sample_manifest.json"
    previous = {"scenarios": [], "provenance": {}}
    if runner.MANIFEST.is_file():
        previous = json.loads(runner.MANIFEST.read_text(encoding="utf-8"))
    return {
        "dirty": bool(git("status", "--porcelain")),
        "commit": git("rev-parse", "HEAD"),
        "slugs": json.loads(sample_manifest.read_text(
            encoding="utf-8"))["samples"],
        "previous": previous,
        "producer": invocation_producer,
        "spec_sha256": runner.sha256(
            REPO_ROOT / "verification" / "spec.json"),
        "sample_manifest_sha256": runner.sha256(sample_manifest),
        "publish": publish_freeze,
    }


def main(environment=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--allow-dirty", action="store_true",
                    help="dev override, recorded in provenance")
    ap.add_argument("--scenario", action="append", metavar="ID", default=None,
                    help="re-freeze only these scenario ids, carrying every "
                         "other baseline forward unchanged. Repeatable. "
                         "Without it, every scenario is re-frozen.")
    ap.add_argument("--backend", choices=BATCH_BACKENDS,
                    help=f"{FREEZE_BACKEND_HELP}; defaults to BTAP_SCENARIO_BACKEND "
                         "when set, otherwise auto")
    args = ap.parse_args()

    requested = args.backend or os.environ.get("BTAP_SCENARIO_BACKEND", "").strip()
    try:
        backend = select_backend(requested or "auto")
    except ValueError as error:
        die(str(error))

    environment = environment or load_freeze_environment()
    dirty = environment["dirty"]
    if dirty and not args.allow_dirty:
        die("dirty source tree — baselines must be reproducible from a "
            "commit SHA. Commit first (PR-1 commit 1), then freeze.")

    slugs = environment["slugs"]
    scenarios = scenario_defs.all_scenarios(slugs)

    # SCOPED re-freeze (Sol, `227`). A full 54-scenario freeze for one moved
    # output is what made the machinery hashes expensive enough to defer a
    # correctness fix; 28 of 89 manifest commits here were hash-only.
    #
    # The selected ids are re-run and every other baseline is carried
    # forward verbatim, including its recorded hashes. That is only safe with
    # the guard below: `promote` MOVES the whole baselines directory, so a
    # scope that forgets to carry the rest would delete 53 baselines and
    # write a manifest that agrees with the deletion.
    every_scenario = list(scenarios)
    all_ids = [sc["id"] for sc in every_scenario]
    carried = []
    # `previous` is the committed manifest, and BOTH paths pass it on: the
    # scope needs it to carry baselines forward, and the manifest assembly
    # needs it to guard the corpus-wide fields. It used to be assigned only
    # inside the `--scenario` branch below, so an ordinary FULL freeze
    # reached promotion assembly and died with
    #
    #     UnboundLocalError: cannot access local variable 'previous'
    #
    # after every expensive run (Sol, `237`). My full-freeze test called
    # `assemble_manifest()` directly with a synthetic `previous`, so it
    # never executed the branch it claimed to control — a helper test
    # standing in for a call-site test.
    #
    # A full freeze owns the whole corpus, so an absent manifest is not an
    # error here: the guards keyed on `carried` do not run, and an empty
    # prior state is the honest description of "there was nothing before".
    previous = environment["previous"]
    if args.scenario:
        wanted = list(dict.fromkeys(args.scenario))
        unknown = [i for i in wanted if i not in all_ids]
        if unknown:
            die(f"--scenario: no such scenario(s) {unknown}. Ids come from "
                "verification/scenarios/scenario_defs.py.")
        if not runner.MANIFEST.exists():
            die("--scenario needs an existing manifest to carry the "
                "unselected baselines forward; there is none, so run a full "
                "freeze first.")
        known = {s["id"]: s for s in previous["scenarios"]}
        missing = [i for i in all_ids if i not in known and i not in wanted]
        if missing:
            die(f"--scenario cannot carry {missing} forward: they are "
                "defined but absent from the current manifest, so only a "
                "full freeze can establish them.")
        # A scope may only carry forward a definition that has NOT changed.
        # Copying every unselected entry by id published the old contract for
        # any scenario edited since the last freeze and reported success:
        # `freeze.py --scenario B` after editing A froze B and silently kept
        # A's stale contract (Sol, `228`).
        #
        # `baseline_sha256` and `produced_by` are the two keys the freeze
        # adds. Removing `GENERATED_SCENARIO_KEYS` therefore leaves the exact
        # authored definition. A changed definition is ADDED to the selected
        # set rather than refused: the author's intent is unambiguous, and
        # re-running it is what makes the manifest true.
        authored = {sc["id"]: sc for sc in every_scenario}
        drifted = []
        for scenario_id in all_ids:
            if scenario_id in wanted:
                continue
            stored = {k: v for k, v in known[scenario_id].items()
                      if k not in GENERATED_SCENARIO_KEYS}
            if stored != authored[scenario_id]:
                drifted.append(scenario_id)
        if drifted:
            print(f"scoped freeze: {len(drifted)} unselected definition(s) "
                  f"changed since the last freeze, adding them: {drifted}",
                  flush=True)
            wanted = list(dict.fromkeys(wanted + drifted))
        carried = [known[i] for i in all_ids if i not in wanted]
        scenarios = [sc for sc in scenarios if sc["id"] in wanted]
        print(f"scoped freeze: re-running {len(scenarios)}, carrying "
              f"{len(carried)} forward", flush=True)
    print(f"freeze backend: {'HBIX' if backend == 'remote' else 'local'}", flush=True)
    check_env_hygiene(scenarios)
    try:
        # From EVERY defined scenario, never the scoped subset. The manifest
        # describes the whole corpus whichever scenarios were re-run, and
        # these three fields are corpus-wide facts: the seal tallies and
        # D-84's final cross-language attestation.
        #
        # Computing them from the subset is what my first `--scenario`
        # implementation did, and it wrote `active_seals` 31/23 -> 0/1,
        # `retired_seals` 29/2 -> 0/0, and
        # `final_cross_language_attestation` -> null. Sol's `227` rules that
        # attestation IMMUTABLE and says in terms not to reduce or recreate
        # it. The count guard before the promotion did not see it, because
        # the scenario COUNT was right; only the diff did.
        active_seals, retired_seals, final_attestation = seal_accounting(
            every_scenario)
        check_required_python_engines(scenarios)
    except ValueError as error:
        die(str(error))
    check_required_energyplus(scenarios)

    cr = spec = work = None
    baselines = None
    if scenarios:
        cr = runner.load_compare_runs()
        spec = cr.load_spec(REPO_ROOT / "verification" / "spec.json")
        global CTX_CORPUS, CTX_LONE
        work = Path(tempfile.mkdtemp(prefix="freeze-"))
        CTX_CORPUS = runner.ensure_corpus(work)
        CTX_LONE = runner.lone_epw(work)
        staging = Path(tempfile.mkdtemp(prefix="freeze-out-"))
        baselines = staging / "baselines"
    frozen = []
    this_producer = environment["producer"]()

    remote_engine_version = None
    if backend == "remote":
        try:
            remote_engine_version = require_remote_engine_pin(
                this_producer, die)
        except ValueError as error:
            die(str(error))

    # Remote scenarios pause at each unfinished simulation so local SDK
    # preparation is not held while HBIX runs; each replay consumes only
    # completed, fingerprint-matched results. The two independent passes
    # remain separately attested and compared below.
    if backend == "remote":
        pass_a, pass_b = run_determinism_passes(
            scenarios, work, backend, remote_engine_version)
    else:
        pass_a = pass_b = None

    for index, sc in enumerate(scenarios):
        print(f"== {sc['id']} ({sc['lane']}, seal={sc['seal'].split(':')[0]})",
              flush=True)
        if backend == "remote":
            run1, run2 = pass_a[index], pass_b[index]
        else:
            run1 = run_python_side(sc, work, "a")
            run2 = run_python_side(sc, work, "b")
        if sc.get("expect_exit") is not None:
            for r in (run1, run2):
                if r.exit_code != sc["expect_exit"]:
                    die(f"{sc['id']}: exit {r.exit_code}, expected "
                        f"{sc['expect_exit']}\n{r.stderr[-1500:]}")
        s1, s2 = normalized_streams(sc, run1), normalized_streams(sc, run2)
        for stream, mode in sc.get("streams", {}).items():
            if mode == "exact" and s1[stream] != s2[stream]:
                die(f"{sc['id']}: {stream} is NOT deterministic across two "
                    "runs — declare a fragments policy or fix the source "
                    "of variance; 'exact' cannot be frozen from unstable "
                    "output")

        remote_runs = []
        if backend == "remote":
            required_remote = (
                _wants_energyplus(sc)
                and sc.get("expect_exit") not in (2, 3, 4, 5))
            try:
                remote_runs = remote_engine_records(
                    run1, remote_engine_version, sc["id"], required_remote)
                second_pass_remote = remote_engine_records(
                    run2, remote_engine_version, sc["id"], required_remote)
            except ValueError as error:
                die(str(error))
            if _remote_identity(remote_runs) != _remote_identity(
                    second_pass_remote):
                die(f"{sc['id']}: remote engine identities differ across the "
                    "two determinism passes")

        # live-run comparisons that need no baseline (fragments, bytes, set)
        probe = runner.compare(
            {**sc, "files": [], "text_files": {}, "asserts": [],
             "streams": {k: v for k, v in sc.get("streams", {}).items()
                         if v != "exact"}},
            run1, spec, cr)
        if probe:
            die(f"{sc['id']}: live-run contract failed pre-freeze:\n"
                + "\n".join(probe))

        # NON-VACUITY, per scenario, from the scenario's own authored
        # `asserts` block — the same runner.check_assertions the normal
        # comparator runs on every later run, so this is a contract the
        # baselines keep, not a one-off freeze-time inspection. A baseline
        # that fails its own non-vacuity does not freeze.
        vacuity = runner.check_assertions(sc, run1)
        if vacuity:
            die(f"{sc['id']}: non-vacuity assertions failed — a vacuous "
                "baseline must not freeze:\n" + "\n".join(vacuity))

        # PHYSICAL SANITY, before anything is written. A run that completes
        # is not a run that makes sense, and nothing here checked the
        # difference until a fixture froze with a proposed EUI of 13.9 MILLION
        # kWh/m2 — five orders of magnitude out, reported as a number rather
        # than an error, and caught only by `parity-scenarios` noticing it was
        # not reproducible across machines.
        insane = _implausible_eui(run1)
        if insane:
            die(f"{sc['id']}: implausible energy intensity — a baseline must "
                "be a building, not merely a completed simulation:\n"
                + "\n".join(insane))

        # publish this scenario's baselines
        dest = baselines / sc["id"]
        dest.mkdir(parents=True)
        hashes = {}

        def strip_keys(node, keys):
            if isinstance(node, dict):
                return {k: strip_keys(v, keys) for k, v in node.items()
                        if k not in keys}
            if isinstance(node, list):
                return [strip_keys(v, keys) for v in node]
            return node

        for name in sc.get("files", []):
            # Store the CANONICAL form: spec strip_keys applied at freeze
            # time, so machine-local paths (run_dir) never enter the
            # committed baselines and re-freezes are byte-stable when
            # nothing real changed. compare_runs strips both sides at
            # compare time, so comparison semantics are unchanged.
            data = json.loads((Path(run1.run_dir) / name)
                              .read_text(encoding="utf-8"))
            (dest / name).write_text(
                json.dumps(strip_keys(data, set(spec.get("strip_keys", []))),
                           indent=1) + "\n", encoding="utf-8")
        for name in sc.get("text_files", {}):
            shutil.copyfile(Path(run1.run_dir) / name, dest / name)
        for stream, mode in sc.get("streams", {}).items():
            if mode == "exact":
                (dest / f"{stream}.txt").write_text(s1[stream],
                                                    encoding="utf-8")
        for f in sorted(dest.iterdir()):
            hashes[f.name] = runner.sha256(f)
        # Producer identity PER SCENARIO (Sol, `228`). The manifest used to
        # carry one global block describing "the engine stack that produced
        # the baselines", and a scoped freeze recomputed it: running one
        # scenario on host P1 rewrote the record for 53 baselines produced on
        # P0, making it true for one and false for the rest. Preserving the
        # old block globally would have been wrong the other way.
        #
        # This is evidence provenance, not a host gate: no test compares it
        # against the running machine, because a baseline frozen on one host
        # must stay verifiable on another.
        frozen.append({
            **sc,
            "baseline_sha256": hashes,
            "produced_by": scenario_producer(
                this_producer, environment["commit"], dirty,
                backend=_scenario_backend(sc, backend),
                remote_runs=remote_runs),
        })

    scope_baselines = baselines if baselines is not None else Path()
    frozen = assemble_scope(frozen, carried, scope_baselines, previous, all_ids,
                            runner, die)

    manifest = assemble_manifest(
        frozen, previous, carried, this_producer, active_seals,
        retired_seals, final_attestation, dirty, environment["commit"],
        runner, die, spec_sha256=environment["spec_sha256"],
        sample_manifest_sha256=environment["sample_manifest_sha256"])

    environment["publish"](manifest, baselines)
    print(f"frozen {len(frozen)} scenarios "
            f"({manifest['counts']}), active seals {active_seals}, "
            f"retired seals {retired_seals}; manifest written")


if __name__ == "__main__":
    main()
