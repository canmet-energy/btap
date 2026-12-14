"""Execution + comparison engine for the R4 frozen scenarios (D-80 R4).

Executes the scenarios `scenario_defs.py` authors and compares the results
against the frozen baselines `manifest.json` declares. Consumed by
`tests/necb/test_frozen_scenarios.py` (the CI gate) and by
`freeze.py` (which adds the Ruby seal, double-run determinism, provenance,
and the atomic write).

Strictness contract (the frozen suite must never go green-but-vacuous):
- every manifest-declared baseline file must EXIST and match its sha256
  before any comparison runs;
- a CLI scenario's run dir must contain EXACTLY the declared file set —
  undeclared extras fail too;
- stream normalization substitutes the LONGEST path first and refuses to
  run if a placeholder token already occurs in the raw output;
- newlines are canonicalized (CRLF/CR -> LF) before exact comparison;
- subprocess environments are CONSTRUCTED (infrastructure allowlist +
  authored overlay), never inherited — host HBIX_* can never leak in.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
SRC_ROOT = REPO_ROOT / "src"
EPW = (REPO_ROOT / "tests" / "fixtures" / "weather"
       / "CAN_ON_Toronto.Intl.AP.716240_CWEC2020.epw")
SEED = REPO_ROOT / "verification" / "oracle" / "fixtures" / "5ZoneNoHVAC.osm"
MANIFEST = HERE / "manifest.json"
BASELINES = HERE / "baselines"
API_WORKER = HERE / "api_worker.py"

#: What api_worker.py writes and _execute_api reads back. It is a TRANSPORT,
#: not an artifact: the parent deletes it after reading so an API run dir
#: still holds exactly the file set its scenario declares.
OBSERVATIONS = "observations.json"

DEFAULT_TIMEOUT_S = 600

#: The interpreter scenario subprocesses run under: BTAP_PYTHON wins, then
#: the repo venv (local dev — it carries the openstudio wheel), then
#: whatever is running this code (CI venvs: the wheel is already there).
def python_exe():
    if os.environ.get("BTAP_PYTHON"):
        return os.environ["BTAP_PYTHON"]
    venv = REPO_ROOT / ".venv" / "bin" / "python"
    return str(venv) if venv.exists() else sys.executable

#: Which backend scenario subprocesses execute on. "local" is the default.
#: "remote" can verify existing baselines and can produce a freeze only when
#: `freeze.py` pins and verifies the exact local EnergyPlus build and HBIX's
#: per-attempt provenance.
#:
#: Measured 2026-10-04 on the service: 112 annual runs in 270 s wall at peak
#: concurrency 112, per-job latency flat from 1 job to 112, and 14/16 sample
#: models agreeing with local output to 0.000% on Total Site Energy.
#: The only values accepted. An unrecognised one is REFUSED rather than
#: treated as local: `BTAP_SCENARIO_BACKEND=remtoe` would otherwise run the
#: whole corpus locally, match every baseline, and report success — the typo
#: silently producing the opposite of what was asked (Sol, PR #79).
SCENARIO_BACKENDS = ("local", "remote")


def scenario_backend() -> str:
    value = os.environ.get("BTAP_SCENARIO_BACKEND", "local").strip()
    if not value:
        return "local"
    if value not in SCENARIO_BACKENDS:
        raise SystemExit(
            f"BTAP_SCENARIO_BACKEND={value!r} is not a backend. Use one of "
            f"{', '.join(SCENARIO_BACKENDS)}, or unset it for local. Refusing "
            "rather than defaulting, because a typo here would run locally and "
            "match every baseline while claiming remote verification.")
    return value


#: Infrastructure vars a scenario subprocess may inherit — everything else
#: comes from the scenario's authored env.
#:
#: HBIX_* is deliberately absent from the DEFAULT set: a frozen scenario must be
#: reproducible offline, which is the same reason the geometry gem stays
#: SDK-only (D-71, D-72). `_base_env()` adds remote credentials and
#: the optional exact engine pin ONLY when the run selected remote,
#: so the offline default is preserved by construction rather than by
#: remembering.
ENV_ALLOWLIST = ("PATH", "HOME", "TMPDIR", "BTAP_ENERGYPLUS",
                 "BTAP_ENERGYPLUS_ARCHIVE", "SYSTEMROOT",
                 # the opt-in machine-wide EnergyPlus limit (#314): withheld,
                 # every scenario would bypass it. It changes WHEN the engine
                 # starts, never what it computes, and prints nothing.
                 "BTAP_ENGINE_SLOTS", "BTAP_SLOT_DIR",
                 # relocatable interpreters (actions/setup-python's
                 # tool-cache build) find their shared libpython via this
                 "LD_LIBRARY_PATH",
                 # the Ruby side of the freeze-time seal loads the SDK via
                 # these; harmless for Python subprocesses
                 "RUBYLIB", "GEM_HOME", "GEM_PATH")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_manifest():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def load_compare_runs():
    spec = importlib.util.spec_from_file_location(
        "compare_runs", REPO_ROOT / "verification" / "compare_runs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- corpus

def ensure_corpus(scratch):
    """Generate the Python sample corpus once per scratch root, stamped and
    slug-asserted both directions (the run_corpus.rb contract, ported)."""
    corpus = Path(scratch) / "_samples"
    marker = corpus / ".generated_by"
    expected = sorted(json.loads(
        (REPO_ROOT / "scripts" / "sample_manifest.json")
        .read_text(encoding="utf-8"))["samples"])
    if corpus.exists() and any(corpus.glob("*.osm")):
        stamped = marker.read_text(encoding="utf-8").strip() if marker.exists() else None
        if stamped != "python":
            who = repr(stamped) if stamped else "an unknown generator"
            raise RuntimeError(
                f"corpus at {corpus} was generated by {who} — "
                "delete it or use a fresh scratch root")
    else:
        proc = subprocess.run(
            [python_exe(), str(REPO_ROOT / "scripts" / "generate_samples.py"),
             str(corpus)],
            capture_output=True, text=True,
            env=build_env({}, {}, backend="local"),  # inherits PYTHONPATH (CI SDK)
            check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"sample generation failed:\n{proc.stderr[-2000:]}")
    actual = sorted(p.stem for p in corpus.glob("*.osm"))
    if actual != expected:
        raise RuntimeError(
            "corpus does not match sample_manifest.json:\n"
            f"  missing: {sorted(set(expected) - set(actual))}\n"
            f"  extra:   {sorted(set(actual) - set(expected))}")
    marker.write_text("python\n", encoding="utf-8")
    return corpus


def lone_epw(scratch):
    """An EPW with NO ddy sibling (the usage-missing-ddy trigger)."""
    dest = Path(scratch) / "lone" / EPW.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copyfile(EPW, dest)
    return dest


# ---------------------------------------------------------- environment

#: What a remote subprocess needs. Added to the inherited set only when
#: using the remote backend. The KEY IS NEVER PRINTED here or anywhere
#: else in this module.
#:
#: `BTAP_SCENARIO_BACKEND` ITSELF IS IN THIS LIST, and leaving it out was a
#: real defect: the API path reads the variable inside `api_worker.py`, so
#: without it `_select_backend()` saw its own default "local" and never called
#: `set_default_backend(Remote())`. The two annual parity API scenarios ran
#: LOCALLY while the run claimed remote verification — the CLI path happened to
#: work only because its selection travels on argv instead (Sol, PR #79).
REMOTE_ENV_ALLOWLIST = ("HBIX_API_KEY", "HBIX_SIM_ENDPOINT",
                        "BTAP_SCENARIO_BACKEND",
                        "BTAP_REMOTE_ENGINE_VERSION")


def _base_env(backend=None):
    backend = scenario_backend() if backend is None else backend
    allowed = ENV_ALLOWLIST
    if backend == "remote":
        allowed = allowed + REMOTE_ENV_ALLOWLIST
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    if backend == "remote":
        env["BTAP_SCENARIO_BACKEND"] = backend
    env["LANG"] = env["LC_ALL"] = "C.UTF-8"
    # The openstudio bindings print FutureWarnings to stderr with the
    # importing environment's ABSOLUTE site path (venv locally, the image
    # Python tree in CI) — unfreezable noise that is never product output.
    # Suppressed at the source so frozen streams are environment-portable.
    env["PYTHONWARNINGS"] = "ignore::FutureWarning"
    return env


def build_env(scenario, resolved_env, *, backend=None):
    env = _base_env(backend)
    # PREPEND, never clobber: in the CI containers the openstudio SDK
    # arrives via the caller's PYTHONPATH (no wheel there) — the same rule
    # run_corpus.rb documented.
    # Two roots since the src layout (#229): `btap` under src/, and `tests`
    # (whose fixtures the API scenarios import) at the repository root.
    inherited = os.environ.get("PYTHONPATH")
    ours = os.pathsep.join((str(SRC_ROOT), str(REPO_ROOT)))
    env["PYTHONPATH"] = ours + os.pathsep + inherited if inherited else ours
    env.update(resolved_env)
    return env


# --------------------------------------------------------- placeholders

def resolve(value, ctx):
    for token, repl in ctx.items():
        value = value.replace(token, str(repl))
    return value


def ddy_for(epw):
    """The design-day sibling of an EPW, derived exactly as the CLI derives
    it when --ddy is absent (btap/codes/cli.py: stem + '.ddy' for a .epw,
    otherwise the file itself) — so an API scenario's weather is the same
    pair a CLI scenario would have assembled."""
    stem, ext = os.path.splitext(str(epw))
    return stem + ".ddy" if ext.lower() == ".epw" else str(epw)


def make_ctx(run_dir, corpus, lone):
    return {"<RUN_DIR>": run_dir, "<ROOT>": REPO_ROOT, "<EPW>": EPW,
            "<DDY>": ddy_for(EPW),
            "<SEED>": SEED, "<CORPUS>": corpus, "<LONE_EPW>": lone}


# -------------------------------------------------------- normalization

def normalize(text, run_dir, scratch=None):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    tokens = ["<RUN_DIR>", "<ROOT>"] + (["<SCRATCH>"] if scratch else [])
    for token in tokens:
        if token in text:
            raise RuntimeError(
                f"raw output already contains the placeholder {token} — "
                "normalization would be ambiguous")
    # Longest path first: a run dir under the repo root (or the scratch
    # root) must not have its prefix rewritten out from under it.
    subs = [(str(run_dir), "<RUN_DIR>"), (str(REPO_ROOT), "<ROOT>")]
    if scratch:
        subs.append((str(scratch), "<SCRATCH>"))
    subs.sort(key=lambda pair: len(pair[0]), reverse=True)
    for real, token in subs:
        text = text.replace(real, token)
    return text


# ------------------------------------------------------------ execution

class ScenarioRun:
    def __init__(self, exit_code, stdout, stderr, run_dir, scratch=None,
                 observations=None, remote_provenance=None):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.run_dir = run_dir
        self.scratch = scratch
        #: In-memory observations an API scenario's worker reported —
        #: `reference_model_present`, `compliant`, the full report — the
        #: things that leave no trace in the run dir. None for every other
        #: kind. `observation_equals` assertions read this.
        self.observations = observations
        self.remote_provenance = remote_provenance or []


def execute(scenario, run_dir, ctx, *, backend=None):
    kind = scenario["kind"]
    if kind == "cli":
        run = _execute_cli(scenario, run_dir, ctx, backend=backend)
        run.scratch = _scratch_of(ctx)
        return run
    if kind == "api":
        return _execute_api(scenario, run_dir, ctx, backend=backend)
    if kind == "audit-unit":
        return _execute_audit_unit(run_dir)
    if kind == "verdict-unit":
        return _execute_verdict_unit(scenario, run_dir)
    raise ValueError(f"unknown scenario kind {kind!r}")


def _execute_cli(scenario, run_dir, ctx, argv0=None, *, backend=None):
    backend = scenario_backend() if backend is None else backend
    argv = [resolve(a, ctx) for a in scenario["argv"]]
    env = build_env(scenario,
                    {k: resolve(v, ctx) for k, v in scenario["env"].items()},
                    backend=backend)
    provenance_path = _set_remote_provenance_path(env, run_dir, backend)
    # The product already owns backend selection (`cli.py --backend`), so this
    # threads the choice rather than inventing a mechanism. Appended only when
    # asked for, and only when the scenario has not set it itself.
    if backend == "remote" and "--backend" not in argv:
        argv = [*argv, "--backend", "remote"]
    cmd = argv0 or [python_exe(), "-m", "btap.codes.cli"]
    proc = subprocess.run(
        [*cmd, *argv], capture_output=True, text=True, env=env,
        cwd=str(REPO_ROOT), timeout=scenario.get("timeout_s", DEFAULT_TIMEOUT_S),
        check=False)
    return ScenarioRun(
        proc.returncode, proc.stdout, proc.stderr, run_dir,
        remote_provenance=_consume_remote_provenance(provenance_path))


def _set_remote_provenance_path(env, run_dir, backend):
    if backend != "remote":
        return None
    path = Path(run_dir) / ".remote-provenance.jsonl"
    env["BTAP_REMOTE_PROVENANCE_PATH"] = str(path)
    return path


def _consume_remote_provenance(path):
    """Read and remove the transport sidecar before artifact validation."""
    if path is None or not path.is_file():
        return []
    try:
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError) as error:
        raise RuntimeError(
            f"remote provenance sidecar is unreadable: {error}") from error
    finally:
        path.unlink(missing_ok=True)


def _scratch_of(ctx):
    lone = ctx.get("<LONE_EPW>")
    return Path(lone).parents[1] if lone else None


def _sys_path_python():
    for root in (REPO_ROOT, SRC_ROOT):
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))


def resolve_deep(value, ctx):
    """`resolve` over every STRING in a nested api_call structure."""
    if isinstance(value, str):
        return resolve(value, ctx)
    if isinstance(value, dict):
        return {k: resolve_deep(v, ctx) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [resolve_deep(v, ctx) for v in value]
    return value



def _as_text(value):
    """Partial subprocess output as str, whether Python gave bytes or text."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _kill_process_group(proc):
    """Kill the worker AND its descendants (it runs in its own session), then
    reap it so the pipes close."""
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        proc.communicate(timeout=10)
    except Exception:  # noqa: BLE001 — it is dead; nothing more to collect
        pass


def _execute_api(scenario, run_dir, ctx, *, backend=None):
    """An API scenario in an ISOLATED WORKER SUBPROCESS.

    In-process execution ignored `timeout_s` entirely (it reaches only the
    subprocess.run in _execute_cli), so a hung full-year determination hung
    the whole suite. Out of process it is a failed run instead. The worker
    also reports the exit code the PRODUCT's cli.verdict_exit computes, so
    `expect_exit` is checked by the same run.exit_code comparison in
    `compare` that every CLI scenario goes through.
    """
    backend = scenario_backend() if backend is None else backend
    call = resolve_deep(scenario["api_call"], ctx)
    env = build_env(scenario, {k: resolve(v, ctx)
                               for k, v in scenario.get("env", {}).items()},
                    backend=backend)
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    provenance_path = _set_remote_provenance_path(env, run_dir, backend)
    handle, payload = tempfile.mkstemp(prefix="api-call-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            json.dump(call, fh)
        timeout_s = scenario.get("timeout_s", DEFAULT_TIMEOUT_S)
        # The worker starts its OWN process group so that a timeout kills
        # everything it spawned — an EnergyPlus descendant must not outlive
        # the worker that was waiting on it (review Medium).
        proc = subprocess.Popen(
            [python_exe(), str(API_WORKER), payload, str(run_dir)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=str(REPO_ROOT), start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
            returncode = proc.returncode
        except subprocess.TimeoutExpired as expired:
            # A timeout is a FAILED RUN, never a hang and never a silent
            # pass: no observations to read, so the run carries the error
            # `compare` turns into a problem. Python hands back the partial
            # output as BYTES even under text=True (review Medium), so it is
            # decoded before it can touch a str.
            _kill_process_group(proc)
            return ScenarioRun(
                None, _as_text(expired.stdout),
                _as_text(expired.stderr) + f"\nTIMEOUT after {timeout_s}s\n",
                run_dir,
                observations={"error": f"api worker timed out after "
                                       f"{timeout_s}s"},
                remote_provenance=_consume_remote_provenance(
                    provenance_path))
    finally:
        os.unlink(payload)

    written = run_dir / OBSERVATIONS
    if not written.is_file():
        return ScenarioRun(
            returncode, stdout, stderr, run_dir,
            observations={"error": "the api worker wrote no "
                                   f"{OBSERVATIONS} (exit {returncode})"},
            remote_provenance=_consume_remote_provenance(provenance_path))
    obs = json.loads(written.read_text(encoding="utf-8"))
    # Transport, not artifact — remove it so the run dir still holds
    # exactly the file set the scenario declares.
    written.unlink()
    if "error" in obs:
        return ScenarioRun(returncode, stdout, stderr, run_dir,
                           observations=obs,
                           remote_provenance=_consume_remote_provenance(
                               provenance_path))
    return ScenarioRun(obs["exit"], stdout, stderr, run_dir,
                       observations=obs,
                       remote_provenance=_consume_remote_provenance(
                           provenance_path))


def _execute_audit_unit(run_dir):
    _sys_path_python()
    spec = importlib.util.spec_from_file_location(
        "audit_scenario", HERE / "audit_scenario.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    audit = module.build_scenario()
    run_dir = Path(run_dir)
    (run_dir / "audit.json").write_text(audit.to_json(), encoding="utf-8")
    (run_dir / "audit.txt").write_text(str(audit), encoding="utf-8")
    return ScenarioRun(None, "", "", run_dir)


def _execute_verdict_unit(scenario, run_dir):
    _sys_path_python()
    from types import SimpleNamespace

    from btap.codes import cli

    report = {
        "annual": True, "edition": "2020", "code": "necb2020",
        "code_label": "NECB 2020", "hdd": 3890, "tier": 1,
        "percent_of_target": 90.1 if scenario["compliant"] else 109.9,
        "proposed": {"total_site_kwh": 2725.0, "eui_kwh_per_m2": 3.4,
                     "floor_area_m2": 800.0,
                     "unmet_occupied_hours": {"heating": 0.8, "cooling": 13.5},
                     "clean_run": True},
        "reference": {"total_site_kwh": 3025.0 if scenario["compliant"] else 2478.0,
                      "eui_kwh_per_m2": 3.8 if scenario["compliant"] else 3.1,
                      "floor_area_m2": 800.0,
                      "unmet_occupied_hours": {"heating": 24.8, "cooling": 0.0},
                      "clean_run": True},
    }
    result = SimpleNamespace(compliant=scenario["compliant"], report=report,
                             run_dir=str(run_dir), audit=None)
    out = io.StringIO()
    cli.emit(result, {"json": False, "report_html": False}, out)
    return ScenarioRun(cli.verdict_exit(result), out.getvalue(), "", run_dir)


# ------------------------------------------------------------ assertions

#: The complete assertion vocabulary. It is a SERIALISABLE SCHEMA — it is
#: echoed into the generated manifest.json — so no lambdas and no
#: freeze-only logic: exactly these ops, one interpreter, called from
#: freeze.py before publishing AND from `compare` on every later run. An
#: assertion that only ran at freeze time could regress silently.
ASSERT_OPS = ("json_exists", "json_equals", "json_gt", "json_in",
              "audit_entry", "path_absent", "observation_equals")

_MISSING = object()


def _dig(data, dotted):
    """Walk a dotted path; :return: the value or the _MISSING sentinel."""
    node = data
    for key in dotted.split("."):
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list) and key.lstrip("-").isdigit():
            index = int(key)
            if -len(node) <= index < len(node):
                node = node[index]
            else:
                return _MISSING
        else:
            return _MISSING
    return node


def _load_json(run_dir, name, problems, label):
    path = Path(run_dir) / name
    if not path.is_file():
        problems.append(f"{label}: {name} does not exist")
        return _MISSING
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        problems.append(f"{label}: {name} is not readable JSON ({error})")
        return _MISSING


def _subset_match(expected, actual):
    """`inputs` matches as a SUBSET, recursively: every key the assertion
    names must be present and equal; keys it does not name are free."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(key in actual and _subset_match(value, actual[key])
                   for key, value in expected.items())
    return expected == actual


def _audit_entries(run_dir, problems, label):
    audit = _load_json(run_dir, "audit.json", problems, label)
    if audit is _MISSING:
        return None
    return audit if isinstance(audit, list) else audit.get("entries", [])


def check_assertions(scenario, run):
    """Interpret a scenario's `asserts` block. :return: problem strings
    (empty means every assertion held). Unknown ops RAISE — a typo must
    never read as a vacuous pass."""
    problems = []
    label = scenario["id"]
    run_dir = run.run_dir
    for assertion in scenario.get("asserts", []):
        op = assertion["op"]
        if op not in ASSERT_OPS:
            raise ValueError(
                f"{label}: unknown assertion op {op!r} — the vocabulary is "
                f"{list(ASSERT_OPS)}")
        if run_dir is None and op != "observation_equals":
            problems.append(f"{label}: {op} needs a run dir and this "
                            "scenario produced none")
            continue

        if op in ("json_exists", "json_equals", "json_gt", "json_in"):
            data = _load_json(run_dir, assertion["file"], problems, label)
            if data is _MISSING:
                continue
            path = assertion["path"]
            value = _dig(data, path)
            if value is _MISSING:
                problems.append(f"{label}: {assertion['file']} has no "
                                f"{path}")
                continue
            if op == "json_exists":
                continue
            if op == "json_equals":
                if value != assertion["value"]:
                    problems.append(
                        f"{label}: {assertion['file']} {path} is "
                        f"{value!r}, expected {assertion['value']!r}")
            elif op == "json_gt":
                if not (isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        and value > assertion["value"]):
                    problems.append(
                        f"{label}: {assertion['file']} {path} is "
                        f"{value!r}, expected > {assertion['value']!r}")
            elif op == "json_in":
                if value not in assertion["values"]:
                    problems.append(
                        f"{label}: {assertion['file']} {path} is "
                        f"{value!r}, expected one of "
                        f"{assertion['values']!r}")

        elif op == "audit_entry":
            entries = _audit_entries(run_dir, problems, label)
            if entries is None:
                continue
            fields = {k: v for k, v in assertion.items()
                      if k not in ("op", "count")}
            matches = [
                entry for entry in entries
                if all(_subset_match(value, entry.get(field))
                       if field == "inputs" else entry.get(field) == value
                       for field, value in fields.items())]
            if len(matches) != assertion["count"]:
                problems.append(
                    f"{label}: audit.json has {len(matches)} entries "
                    f"matching {fields!r}, expected exactly "
                    f"{assertion['count']}")

        elif op == "path_absent":
            if (Path(run_dir) / assertion["relative"]).exists():
                problems.append(f"{label}: {assertion['relative']} exists "
                                "but was asserted absent")

        elif op == "observation_equals":
            if run.observations is None:
                problems.append(
                    f"{label}: observation_equals {assertion['key']!r} but "
                    "the run carries NO observations (only API scenarios "
                    "produce them)")
                continue
            value = _dig(run.observations, assertion["key"])
            if value is _MISSING:
                problems.append(f"{label}: no observation "
                                f"{assertion['key']!r}")
            elif value != assertion["value"]:
                problems.append(
                    f"{label}: observation {assertion['key']!r} is "
                    f"{value!r}, expected {assertion['value']!r}")
    return problems


# ------------------------------------------------------------ comparison

def verify_baselines(scenario, manifest):
    """Every declared baseline exists and matches its manifest sha256."""
    problems = []
    base = BASELINES / scenario["id"]
    declared = scenario.get("baseline_sha256", {})
    if not declared and _compared_names(scenario):
        problems.append(f"{scenario['id']}: no baselines recorded in the "
                        "manifest — was this scenario ever frozen?")
    for name, digest in declared.items():
        path = base / name
        if not path.is_file():
            problems.append(f"{scenario['id']}: baseline {name} is MISSING "
                            f"({path}) — never fall back to a silent pass")
        elif sha256(path) != digest:
            problems.append(f"{scenario['id']}: baseline {name} does not "
                            "match its manifest sha256 — hand-edited?")
    if base.is_dir():
        # EVERY entry, not just files. `is_file()` meant an undeclared
        # SUBDIRECTORY was published with exit 0, blind to both the freeze
        # and this gate (Fable, `231` R1). It cannot change a comparison —
        # nothing reads it — but "a frozen directory is an exact set" was
        # the claim, and it was false for anything that is not a file.
        extras = {entry.name for entry in base.iterdir()} - set(declared)
        if extras:
            problems.append(f"{scenario['id']}: undeclared entr(ies) in the "
                            f"baseline dir: {sorted(extras)} — frozen "
                            "directories are exact sets, like live run dirs")
    return problems


def _compared_names(scenario):
    names = list(scenario.get("files", [])) + list(scenario.get("text_files", {}))
    for stream in ("stdout", "stderr"):
        if scenario.get("streams", {}).get(stream) == "exact":
            names.append(f"{stream}.txt")
    return names


def compare(scenario, run, spec, cr):
    problems = []
    base = BASELINES / scenario["id"]
    run_dir = Path(run.run_dir) if run.run_dir else None

    if scenario.get("expect_exit") is not None and run.exit_code != scenario["expect_exit"]:
        problems.append(f"{scenario['id']}: exit {run.exit_code}, expected "
                        f"{scenario['expect_exit']}\nstderr: {run.stderr[-800:]}")

    if scenario.get("no_run_dir"):
        if run_dir and run_dir.exists() and any(run_dir.iterdir()):
            problems.append(f"{scenario['id']}: expected NO artifacts, found "
                            f"{[p.name for p in run_dir.iterdir()]}")
    elif run_dir:
        expected = set(scenario.get("expected_run_files")
                       or (list(scenario.get("files", []))
                           + list(scenario.get("text_files", {}))))
        if expected:
            actual = {p.name for p in run_dir.iterdir() if p.is_file()}
            if actual != expected:
                problems.append(
                    f"{scenario['id']}: run dir holds {sorted(actual)}, "
                    f"declared {sorted(expected)} — extras and absences both "
                    "fail (freeze what you emit)")

    for name in scenario.get("files", []):
        diffs = []
        cr.compare_file(str(base), str(run.run_dir), name, spec, diffs)
        problems.extend(f"{scenario['id']}: {d}" for d in diffs)

    for name, mode in scenario.get("text_files", {}).items():
        baseline = (base / name).read_text(encoding="utf-8") if (base / name).is_file() else None
        live_path = Path(run.run_dir) / name
        live = live_path.read_text(encoding="utf-8") if live_path.is_file() else None
        if baseline is None or live is None:
            problems.append(f"{scenario['id']}: {name} missing on "
                            f"{'baseline' if baseline is None else 'live'} side")
            continue
        if mode == "normalized":
            baseline_n, live_n = baseline, normalize(live, run.run_dir, run.scratch)
        else:
            baseline_n, live_n = baseline, live.replace("\r\n", "\n").replace("\r", "\n")
        if baseline_n != live_n:
            problems.append(f"{scenario['id']}: {name} differs from the "
                            f"frozen baseline ({mode})")

    for stream in ("stdout", "stderr"):
        mode = scenario.get("streams", {}).get(stream)
        live = getattr(run, stream)
        if mode == "exact":
            frozen = (base / f"{stream}.txt")
            if not frozen.is_file():
                problems.append(f"{scenario['id']}: frozen {stream} missing")
                continue
            if frozen.read_text(encoding="utf-8") != normalize(live, run.run_dir or "<none>", run.scratch):
                problems.append(f"{scenario['id']}: {stream} differs from "
                                "the frozen stream")
        frags = scenario.get("fragments", {}).get(stream, {})
        for needle in frags.get("required", []):
            if needle not in live:
                problems.append(f"{scenario['id']}: {stream} lacks required "
                                f"fragment {needle!r}")
        for needle in frags.get("forbidden", []):
            if needle in live:
                problems.append(f"{scenario['id']}: {stream} contains "
                                f"forbidden fragment {needle!r}")

    frag_files = scenario.get("fragments", {})
    for name, frags in frag_files.items():
        if name in ("stdout", "stderr"):
            continue
        path = Path(run.run_dir) / name
        content = path.read_text(encoding="utf-8") if path.is_file() else ""
        for needle in frags.get("required", []):
            if needle not in content:
                problems.append(f"{scenario['id']}: {name} lacks required "
                                f"fragment {needle!r}")

    for assertion in scenario.get("byte_asserts", []):
        path = Path(run.run_dir) / assertion["file"]
        actual = path.read_text(encoding="utf-8") if path.is_file() else None
        if actual != assertion["equals"]:
            got = repr(actual)[:60]
            problems.append(f"{scenario['id']}: {assertion['file']} != "
                            f"{assertion['equals']!r} (got {got})")

    # An API worker that timed out or crashed reports it here — with
    # expect_exit possibly None, this is what keeps a dead run from
    # reading as a pass.
    if isinstance(run.observations, dict) and "error" in run.observations:
        problems.append(f"{scenario['id']}: api worker failed — "
                        f"{run.observations['error']}")

    # The authored `asserts` block, on EVERY run — the same interpreter
    # freeze.py calls before publishing, so an assertion cannot be a
    # freeze-time-only guarantee.
    problems.extend(check_assertions(scenario, run))
    return problems
