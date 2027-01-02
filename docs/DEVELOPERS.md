# Developing canmet-btap

This guide is for contributors changing the product. To run a compliance check,
start with the [user README](../README.md).

R6 (D-84) retired the five product Ruby gems. The repository now ships one
Python distribution, `canmet-btap`, whose import package has five subpackages:
`btap.audit`, `btap.simulation`, `btap.modeling`, `btap.costing`, and
`btap.codes`. Ruby remains only for the pinned external oracle in `legacy_pin/`
and `verification/oracle/`.

## Contract

- Product code uses the OpenStudio SDK directly, not `openstudio-standards` or
  measures.
- Import direction is `necb` → `costing` → `modeling` → `audit`, with
  `simulation` beside and depending only on `audit`. Import-linter enforces it.
- `btap.audit` is SDK-free and owns the shared audit schema:
  `{step, target, action, inputs, value, article, ruling, evidence, building, level}`.
- `article` cites a code requirement; `ruling` cites a D-XX interpretation.
  Warnings are never silent. Violations are uppercase and passes lowercase
  because report classification is case-sensitive.
- Rules target NECB 2020 and 2025 only. Article-coverage manifests state every
  partial or missing sentence and emit the corresponding warning.
- An edition is selected by CODE ID: `code="necb2020"` on every public
  function, `--code necb2020` on the CLI (`btap.codes.code_ids()` is the
  list, `necb2020` the default). The per-edition data accessors take
  `edition="2020"`. `report.json` carries `edition`, `code` and
  `code_label`; audit entries that record the ruleset carry `code` and
  `edition` in `inputs` (D-87).
- Python is authoritative. Intentional output changes include a clean-tree
  frozen-scenario re-freeze and reviewed baseline diff in the same change.

## Requirements

- Python 3.11 or newer
- OpenStudio SDK 3.11.0
- EnergyPlus 25.2.0 for simulation tests
- A UTF-8 locale
- Ruby 3.2 and Bundler only when running the surviving legacy oracle

### Devcontainer

The devcontainer provides Ubuntu 24.04, OpenStudio 3.11.0, EnergyPlus 25.2.0,
Python, Ruby/Bundler for the oracle, and a UTF-8 locale. It installs staged host
certificates before network downloads, copies `.mcp.json.example` to the
gitignored `.mcp.json`, and leaves the multi-gigabyte oracle clone opt-in.

```bash
bash .devcontainer/setup.sh --no-claude
bash .devcontainer/setup.sh --serena
```

### Python environment

```bash
python3 -m venv .venv
.venv/bin/pip install -e . pytest pytest-xdist pytest-cov import-linter ruff build
```

Everything runs from the repository root. The layout is the standard src
layout (#229): `pyproject.toml`, `tests/`, `scripts/` and the venv at the root,
the package under `src/btap/`. `pip install git+https://github.com/canmet-energy/btap`
works with no `#subdirectory=`, and because no `btap/` sits at the root, the
checkout can never shadow an installed package by accident. pytest puts `src/`
on the path itself (`pythonpath` in `pyproject.toml`), so a test run always
imports THIS checkout's `btap`, even if the venv's editable install points at
another worktree. Anything that is not pytest and runs without the install
needs `PYTHONPATH=src`.

The exact `canmet-tbd==3.5.2` thermal-bridging line is a default dependency
(D-109), so it arrives with the install above; there is no `[tbd]` extra. Do
not casually move it to upstream
3.6.x: the uprate physics differ materially and require an adjudicated
rebaseline. `test_ci_image_pin.py` fails if the dependency pin and
`PINNED_TBD_VERSION` disagree.

### MCP servers

`.mcp.json.example` is tracked and `.mcp.json` is gitignored. The template holds
no secret; Claude Code expands `HBIX_API_KEY` from the environment. One key
covers codes, geocoding, weather, building-stock, modelling, and simulation.
Python defaults to production and prefers `HBIX_API_URL` over the legacy
`HBIX_MCP_BASE_URL`. The native `.mcp.json` template uses `HBIX_MCP_BASE_URL`;
set it alone to repoint both together. BTAP's opt-in REST simulation backend
uses `HBIX_SIM_ENDPOINT` separately. See the upstream
[HBIX installation and API workflow](https://github.com/canmet-energy/hbix/blob/main/docs/installation-copilot-api-workflow.md).

```bash
cp .env.example .env
chmod 600 .env
$EDITOR .env
set -a && source .env && set +a
```

`set -a` is required in an existing shell because plain `source` does not
export values to child processes. The Python maintainer tools use the
same variables and never need `.mcp.json` (that file is Claude Code's own
native-tool config, unrelated to the Python client below):

```bash
python3 scripts/fetch_necb_8_4_text.py
python3 scripts/fetch_necb_provisions.py
python3 scripts/building_stock.py --help
```

CI uses mocked protocol tests and never requires live HBIX. MCP tool calls
default to one attempt; opt in to `attempts=3` only for read-only calls.
Do not automatically repeat submit, cancel, retry or upload registration after
a timeout: the service may already have accepted the request. The remote
backend still retries safe result reads and uploads to an already-issued URL.

`src/btap/_mcp.py` is a byte-identical vendored copy of hbix's own
`mcp_client.py` (`canmet-energy/hbix`, served at `GET <base>/mcp_client.py`;
see `canmet-energy/btap#66`). Do not hand-edit it. Check staleness and
re-sync with its own CLI:

```bash
python3 src/btap/_mcp.py --check-update   # sha256 vs the served copy
curl -fsS https://3ucoopudrb.execute-api.ca-central-1.amazonaws.com/prod/mcp_client.py \
    -o src/btap/_mcp.py                   # re-vendor if stale
```

## Testing

Fast local suite:

```bash
.venv/bin/pytest -n auto -q tests/
.venv/bin/lint-imports
.venv/bin/ruff check src tests scripts
```

### Job limits in the devcontainer

Several terminals and agents can share one container, so the devcontainer
limits how many heavy jobs run at once (#314):

| Variable | Devcontainer | Limits |
|---|---|---|
| `BTAP_SUITE_SLOTS` | 3 | parallel (pytest-xdist) runs, including `-n 1` |
| `BTAP_ENGINE_SLOTS` | `auto` | EnergyPlus simulations that btap's Python code runs locally |

`auto` sizes a pool from the host's hardware: one EnergyPlus run per usable
core, capped at installed memory / 2 GB (32 on a 32-core, 123 GB host; 16 on a
48-core, 32 GB one). Either variable also takes a whole number.

Serial runs, `--collect-only`, and a pytest run started by another that already
holds a slot do not take one.

With a variable unset, as in CI and for users, that limit is off. A container
created before #314 needs both exported by hand, for example in `~/.bashrc`;
then restart your terminals and agents. Code from before #314 ignores them.

**"waiting for a parallel-test slot" is not a hang.** Leave the run alone: it
starts when a slot frees up. EnergyPlus waits silently, because the frozen
scenarios compare printed output. To see the latest job to use each slot,
which may have finished:

```bash
head /tmp/btap-slots-*/*
```

- There is nothing to clean up: the system frees a slot when the processes
  holding it exit, however they end. A simulation holds its own slot, so it
  keeps it even if btap is killed. Test workers do not: if the main pytest
  process is force-killed (SIGKILL), its slot is freed while its workers may
  still be running. Check for leftover workers before starting another run.
- Waiting counts towards a caller's timeout, so a timeout while other jobs are
  running may only have been a wait.
- The limits count jobs, not memory or disk. They do not reach other
  containers or cover the legacy Ruby tools, and `--noconftest` or
  `--confcutdir tests` skips the pytest one. Use `-n 4` while others are
  working.
- Run freezes and parity/oracle jobs one at a time, limits or not.

The code is `src/btap/simulation/slots.py` and the root `conftest.py`. Before
relying on the limits, run the checks in the root `CLAUDE.md` (Traps).

Serial zero-install fallback:

```bash
PYTHONPATH=src python3 -m unittest discover tests
```

Line coverage of `btap` (the frozen scenarios run in subprocesses, so they are
left out as they measure nothing):

```bash
.venv/bin/pytest -n auto -q --cov=btap --cov-report=term:skip-covered \
  --ignore=tests/necb/test_frozen_scenarios.py tests/
```

CI's `verify` job measures the same, publishes a per-module summary and an
HTML report, and fails below its floor (`--cov-fail-under` in
`.github/workflows/test.yml`). The baselines are recorded in
[necb_rule_verification.md](necb_rule_verification.md).

Repository checks from the root:

```bash
python3 scripts/necb_orphan_keys.py
python3 scripts/necb_8_4_6_curve_probe.py
python3 scripts/generate_necb_coverage.py
python3 scripts/generate_necb_8_4_coverage.py
python3 scripts/generate_necb_legacy_space_types.py --check
python3 scripts/generate_decisions.py --check
python3 scripts/wheel_smoke.py
```

`generate_necb_legacy_space_types.py --refresh-source` refreshes its retained
NECB2011 crosswalk inputs from the pinned `openstudio-standards` bundle before
regenerating both edition-local tables.

The `verify` CI job is the authoritative full-runtime lane: SDK, EnergyPlus,
rasterizer, sample corpus, thermal bridging, all 97 HVAC systems, and sizing
frozen scenarios are required rather than skipped.

**NECB daylight polygons (#407).** OpenStudio still constructs the derived
aperture bands. The 1 cm extrema tolerance applies only to that construction;
Shapely/GEOS unions and clips the projected XY coordinates at double precision
without a fixed snap grid, ring repair, sliver-area cutoff, or native fallback.
The floor union clips every category, then primary takes precedence over
toplighting, and both take precedence over secondary. Touch-only lines and
points contribute no area; holes and disconnected polygons are retained.
An invalid operand or invalid/unresolved overlay stops daylighting and names
the space and failed operation in the audit. Smaller-than-1 cm overlaps or
gaps can now affect areas, so review area and controlled-fraction changes
before any rebaseline. An unsimulated comparison does not establish annual
energy neutrality.

**Running today's tests against an OLDER product tree** — to show a new test
fails without its fix — needs more than `PYTHONPATH`. The venv installs `btap`
as an editable install whose finder resolves the package to this checkout
whatever `sys.path` says, so the tests silently exercise the current code and
pass. Export the old tree (`git archive <ref> src/btap | tar -x -C <dir>`),
then, before importing `btap`, drop the editable finder and put the export
first:

```python
sys.meta_path[:] = [f for f in sys.meta_path
                    if 'editable' not in (type(f).__module__ + repr(f)).lower()]
sys.path.insert(0, EXPORT)
import btap
assert btap.__file__.startswith(EXPORT)   # never skip this check
```

## Decisions and generated docs

One decision is one file, `docs/decisions/D-NN.md`: TOML front matter
(`id`, `title`, `kind`, `articles`, `editions`, `summary`) followed by the
authored Markdown
body, whose first line is its own `## D-NN —` heading. Those files are
canonical. [necb_decisions.md](necb_decisions.md),
`src/btap/codes/data/decisions.json` and
[CODE_DECISIONS_BY_PROVISION.md](CODE_DECISIONS_BY_PROVISION.md), the Codes
Committee view by code, edition and provision, are generated from them by
`python3 scripts/generate_decisions.py`; use `--check` in gates. The
registry and the log are in numeric id order. To add or change a decision, edit
the one source file and regenerate -- never the three outputs. The registry
tests enforce the source schema, all three generated outputs, short-link
resolution and runtime citations.

A requirement may also take the structured source form planned in
[DECISION_APPLICABILITY_PLAN.md](plans/DECISION_APPLICABILITY_PLAN.md). It
keeps its key and `label`, and adds a `decided` paraphrase and one
`[[articles.<key>.sources]]` record (`code`, `edition`, `role`, `references`)
per code, edition and role.

The generator checks the references in a registered NECB edition against that
edition's provision index, which is described below. It then derives the
decision's `editions` from `governing` records only. `incorporated-reference`
and `related` records never establish an edition. A reference no index can
validate, such as one from another standard, is carried as authored and named
on a `decisions: note` line.

`decisions.json` is schema 2. Every entry keeps `id`, `title`, `kind` and
`summary`, which are all the runtime reads. A structured entry carries
`requirements` instead of `articles`.

Phase C converted the 23 decisions that carried an established per-code-id
mapping, so the view prints no Transitional summaries. Phase D's seven
batches then established 42 held decisions directly in the structured form
(D-02, D-03, D-04, D-05, D-06, D-07, D-09, D-11, D-12, D-13, D-14, D-15,
D-17, D-18, D-19, D-21, D-22, D-23, D-24, D-26, D-28, D-31, D-32, D-34,
D-35, D-37, D-41, D-42, D-43, D-45, D-53, D-55, D-58, D-59, D-60, D-61,
D-62, D-63, D-65, D-74, D-76 and D-85), for 65 in all. Every
other decision still holds `unverified` or `not_applicable`.
`tests/necb/test_decisions_registry_sync.py` pins the converted ids and each
converted mapping and fails if any other decision takes a per-code-id mapping;
`tests/necb/test_report_units.py` holds the compliance report byte-identical
across the conversion.

[CODE_DECISIONS_BY_PROVISION.md](CODE_DECISIONS_BY_PROVISION.md) lists only a
decision that cites a provision. A decision that cites none, because it is
`not_applicable` or has an empty `unverified` list, is omitted and counted. A
structured requirement makes one row per `governing` record and prints its
`decided` text; its other-edition governing records appear under Other
editions, and its `incorporated-reference` and `related` records under Other
sources, never as rows. A legacy requirement makes one row per edition and
carries the decision-wide `summary`, marked **Transitional** and printed once
per decision, until it is converted. A decision with a non-empty `unverified`
list appears only in the last section, "Edition not yet attributed". The
document is a pure function of the sources, so a conversion moves a decision
between sections on regeneration and needs no code change.

The two generated coverage documents are
[NECB_COVERAGE.md](NECB_COVERAGE.md) and
[NECB_8_4_COVERAGE.html](NECB_8_4_COVERAGE.html). Their retained filenames are
part of the evidence history; their inputs and code pointers are Python-owned
after R6. Do not edit either output by hand.

Section 8.4 source caches ship inside each edition's own snapshot at
`src/btap/codes/necb/data/necb<edition>/coverage/articles_8_4.json` for
offline, versioned use; the Crown-copyright notice and the cross-edition
disposition stay code-family-neutral in `src/btap/codes/data/coverage/`.
Refresh them only as a maintainer operation with
`python3 scripts/fetch_necb_8_4_text.py` and review the generated-doc
diff.

The bounded decision-by-provision evidence indexes ship beside those caches at
`coverage/provisions.json`. They contain identities and hierarchy, not copied
requirement text; exact authorized hbix results are retained under each
edition's `provenance/provisions.result.json`. Refresh both editions with
`python3 scripts/fetch_necb_provisions.py`, then review the index,
archive, manifest provenance, and targeted tests. Runtime and CI never call
hbix. A missing entry means `not-indexed`; only an explicit authority-backed
record or a complete parent inventory establishes `absent`.

## The AHJ register

`docs/NECB_AHJ_QUESTIONS.md` is AUTHORED, not generated — unlike
`docs/necb_decisions.md` and `NECB_COVERAGE.md`, nothing regenerates it, so
edit it directly and keep its entries in id order.

It records questions this tool does not decide, and NOT all of them are
ambiguities. Entries carry one of four statuses — `referral`,
`alternative-solution`, `ruled`, `tool-gap` — and only the first two may set a
run conditional. The register's own status table is the contract; calling a
tool gap a referral would launder a defect as somebody else's question, which
is why twelve decisions Sol audited were explicitly rejected as referrals.

A runtime condition must cite its entry (`ahj_ids` in `path.py`'s
determination reason), and `tests/necb/test_ahj_register.py` fails if the
citation does not resolve, if the file stops being tracked, if an entry omits
its article, who established it, or what the tool does in the meantime, if an
entry's own body declares a status its table row does not, or if the README's
claim about which entries change a run disagrees with the table. That last
pair exists because a status carried only in the table let one entry hold a
referral and a tool gap at once, and because the README quoted a verdict block
the CLI had stopped emitting. Those properties are the difference between a register and a
pile of correspondence: the `.reviews/` trail held the same questions for
weeks and was gitignored, so none of it was a record.

```bash
.venv/bin/python -m pytest -q tests/necb/test_ahj_register.py
```

Do not open an entry for something implementable. A requirement the tool
could satisfy is a coverage gap; a referral is for a question an authority has
to answer.

### The `editions` field

Decision front matter carries `editions`: the code ids the decision governs,
or `unverified`. Validated against the editions discovered under
`btap/codes/necb/data/`, so a typo or a retired id fails the generator rather
than quietly misinforming a reader. No collective words — list the ids.

A structured decision may omit the field. The generator derives it from the
`governing` source records. During the transition the field may still be
authored, but it must then equal that derived list exactly, order included.

```bash
.venv/bin/python -m unittest tests.necb.test_decisions_generator
```

98 of 99 decisions are `unverified`. Filling one in means checking the
decision's reasoning against that edition's own text, not inferring from the
article numbers: 2020's `8.4.4.x` and 2025's `8.4.5.x` are different spellings
of articles that may or may not say the same thing.

## Frozen scenarios

`verification/scenarios/` contains 46 scenarios in three lanes:

- `python`: engine-free, every Python-suite run
- `verify`: sizing, in the OpenStudio container
- `parity`: annual, in the dispatch-only parity job

When a deliberate behaviour change affects output, run
`verification/scenarios/freeze.py` from a clean tree and commit the resulting
baselines and provenance with the change.

Coverage declarations are output too. `emit_coverage` writes every declared
article on every reference run, whether or not that run exercises the article's
implemented behaviour. Adding or rewording a coverage row therefore moves the
audit and report baselines of every reference scenario independently of any
energy, unmet-hours, conductance or other model-result change. Treat that as an
expected declaration delta only after reviewing the structured diff; it still
requires a clean-tree re-freeze of every affected scenario.

**`--scenario ID` re-freezes one scenario and carries the rest forward.**
Repeatable. Without it every scenario is re-run, which for the annual lanes
is a long job — and a full re-freeze for one moved output is what made the
corpus expensive enough to defer correctness fixes (D-103).

```bash
# From the repository root, with the venv's python — self-contained, unlike
# the worktree recipe further down which assigns $PY first.
PYTHONPATH=src .venv/bin/python \
  verification/scenarios/freeze.py --scenario verdict-compliant
PYTHONPATH=src .venv/bin/python \
  verification/scenarios/freeze.py --scenario a --scenario b
```

What it guarantees, and what it refuses:

- A carried entry keeps its own bytes, hashes, definition and
  `produced_by` — the producer identity is PER SCENARIO, so a scope on one
  host does not relabel 53 baselines made on another.
- Corpus-wide facts — seal tallies, `final_cross_language_attestation`,
  `spec_sha256` — are computed from EVERY scenario, not the subset, and a
  field-level guard refuses if a scope would change one.
- It refuses if the staged tree disagrees with the manifest about to
  describe it: a corrupted carried baseline, an undeclared file or
  subdirectory, or a re-run entry whose own hash is wrong.
- It refuses if the manifest would describe fewer scenarios than are
  defined, because the promotion replaces the whole directory.
- If an UNSELECTED definition changed since the last freeze, that scenario
  is added to the selected set and re-run rather than carried stale.
- It refuses outright if `spec.json` moved: the comparison rules changed, so
  every baseline needs re-verifying and a scope cannot establish that.

`tests/test_scoped_freeze.py` executes these with no engine, against
two extracted helpers — and it is worth knowing which half you are relying
on:

- `assemble_scope()` owns the scenario TREE: carried bytes and hashes, the
  per-scenario `produced_by`, the refusals, and completeness.
- `assemble_manifest()` owns the CORPUS-WIDE provenance: the seal tallies,
  D-84's attestation, `attestation_note` and `spec_sha256`. Each guarded
  field has its own case, and dropping any one from
  `CORPUS_WIDE_PROVENANCE` fails a named test.
- Unselected-definition DRIFT is still source-inspected, not executed. It
  lives in `main()` beside the selection, and the module docstring labels it
  as the weaker evidence it is.

### Exact-build remote freezes (#376)

`freeze.py` uses HBIX by default when `HBIX_SIM_ENDPOINT` and `HBIX_API_KEY`
are exported (e.g. `set -a && source .env && set +a`), and runs locally
otherwise. Use `--backend local` to force the serial, offline path or
`--backend remote` to require HBIX. An explicit `--backend` takes precedence
over `BTAP_SCENARIO_BACKEND`. This changes only the freezer: frozen-scenario
verification still defaults to local.

For a remote freeze, `freeze.py` verifies that the local worker reports the pinned
EnergyPlus build, then pins every HBIX submission to that exact build. Do not
set `BTAP_REMOTE_ENGINE_VERSION` manually. HBIX's per-attempt `engine_provenance`
must report the same EnergyPlus build, a `sha256:` container image digest,
platform, architecture and endpoint host; missing or mismatched provenance
refuses publication. The scenario's `produced_by` records the backend and each
remote run identity alongside the local OpenStudio/Python producer, because
translation and Python execution still happen locally.

The two remote determinism passes share one interleaved work queue, with at
most eight local SDK workers at once. This lets pass B start before the slowest
scenario in pass A finishes, without running a scenario's dependent pipeline
steps out of order or loading the SDK in one local process per scenario. The
usual clean-tree, two-pass, non-vacuity and atomic-publication checks still
apply. A remote failure does not silently retry on the local engine.

The exact-build comparison on #376 matched all 62 frozen scenarios and all
16 samples in the historical energy comparison. When deliberately changing
baselines, review and attribute every difference; an engine build match is
not an acceptance check.

**No CI job runs `--scenario` itself**, so the above is the whole of its
automated evidence.

**"Clean" includes untracked files, so freeze in a `git worktree`.** `freeze.py`
refuses on `git status --porcelain`, which lists untracked paths — and this
repository normally has other people's work-in-progress sitting in the tree, so
your own tracked changes being committed is not enough. A worktree at the
intended commit has no untracked files, so it is clean by construction rather
than by tidying:

```bash
set -euo pipefail                 # a failing step must STOP, not continue
REPO=$(pwd)                       # the main checkout
WT=/tmp/freeze-$(git rev-parse --short HEAD)
GUARD=$(mktemp -t freeze-guard-XXXXXX.py)   # OUTSIDE $WT — see below
trap 'rm -f "$GUARD"' EXIT                  # removed on failure too
PY=$REPO/.venv/bin/python  # one interpreter for every step

git worktree add --detach "$WT" HEAD

# PYTHONPATH IS MANDATORY, not belt-and-braces. One interpreter does not mean
# one source: the venv's editable install points at the MAIN checkout.
# Measured from the old python/ directory on 2026-10-04, script mode was
# already the trap — sys.path[0] is the SCRIPT's directory, so `btap`
# resolved through the editable install. Under the src layout (#229) it is
# worse: no `btap/` sits at the worktree root, so `-c "import btap"` resolves
# there too. freeze.py's check_required_python_engines() imports btap BEFORE
# check_required_energyplus() reaches runner._sys_path_python(), so that
# module lands in sys.modules first and persists.
export PYTHONPATH="$WT/src:$WT"

# THE GUARD FILE LIVES OUTSIDE $WT. Writing it inside makes `git status
# --porcelain` report `?? _assert_source.py`, and freeze.py checks exactly
# that — so the freeze refuses immediately after the guard passes, and no
# clean-tree freeze can follow. Sol hit this by running the recipe.
#
# `mktemp`, not `/tmp/freeze-guard-$$.py`: a predictable path on a shared
# host is a symlink-following write waiting to happen, since `cat >` follows
# an existing symlink. The `trap` removes it on failure as well as success,
# so a refused freeze leaves no stale guard behind (Sol, PR #76).
cat > "$GUARD" <<'GUARD_EOF'
import pathlib, sys
import btap
p = pathlib.Path(btap.__file__).resolve()
want = pathlib.Path(sys.argv[1]).resolve() / "src"
sys.exit(0 if p.is_relative_to(want) else f"WRONG SOURCE: {p} not under {want}")
GUARD_EOF
"$PY" "$GUARD" "$WT"               # script mode, like the freezer

# ...and the worktree must still be clean at the moment of freezing.
test -z "$(git -C "$WT" status --porcelain)" || {
  echo "worktree is dirty before freezing:"; git -C "$WT" status --porcelain; exit 1; }

cd "$WT"
"$PY" verification/scenarios/freeze.py

# TRANSFER the output before removing anything — freeze.py writes tracked
# baselines and the manifest, and they exist only here until copied.
#
# NOT `rsync --delete` into the shared tree: that would delete a colleague's
# UNTRACKED files sitting in baselines/, which this note promises not to
# touch. Copy the freeze's own output, then handle tracked DELETIONS
# deliberately via git, which only ever removes files git is tracking.
cp -r "$WT/verification/scenarios/baselines/." \
      "$REPO/verification/scenarios/baselines/"
cp "$WT/verification/scenarios/manifest.json" \
   "$REPO/verification/scenarios/manifest.json"

# A shrunken scenario set leaves obsolete TRACKED baselines behind, because
# the copy above is an overlay. `git ls-files --deleted` IN THE WORKTREE is
# the only query that sees them.
#
# An earlier version compared the two checkouts' plain `git ls-files` output.
# That reads the INDEX, not the working tree, and both checkouts start at the
# same commit — so a baseline `freeze.py` removed is STILL LISTED in $WT's
# index, and the comparison printed nothing precisely when a scenario had been
# removed. Reproduced in a scratch repo: after deleting a tracked baseline,
# `git status --short` shows ` D`, plain `ls-files` still lists it, and only
# `--deleted` reports it (Sol, PR #76).
#
# And this STOPS rather than warning. A removed baseline must be reviewed and
# `git rm`-ed deliberately, and the `|| true` on the old inventory meant a
# broken query looked identical to a clean one.
DELETED=$(git -C "$WT" ls-files --deleted -- verification/scenarios/baselines)
if [ -n "$DELETED" ]; then
  echo "the freeze REMOVED tracked baselines — review them, git rm them in"
  echo "$REPO deliberately, then re-run the drift check:"
  printf '%s\n' "$DELETED"
  exit 1
fi

# THE DRIFT CHECK, from the MAIN checkout, over THE LANES YOU ACTUALLY MOVED.
# `test_frozen_scenarios.py` defaults to BTAP_SCENARIO_LANES=python, the
# engine-free lane, which holds NONE of the sizing or annual baselines — so the
# default command can pass without comparing one changed file. Find the moved
# lanes with
#   git -C "$REPO" status --porcelain verification/scenarios/baselines
# and name them here.
cd "$REPO"
# NO `-n` here: since #310 each scenario is its own test, and the verify lane
# runs EnergyPlus — one simulation at a time on this host (CLAUDE.md, Traps).
if PYTHONPATH="$REPO/src:$REPO" BTAP_SCENARIO_LANES=python,verify \
   "$PY" -m pytest -q tests/necb/test_frozen_scenarios.py; then
  echo "zero drift on python,verify — PARTIAL: parity is dispatch-only"
else
  echo "DRIFT — the worktree is KEPT at $WT; inspect it"
  exit 1
fi

# THE WORKTREE IS DELIBERATELY NOT REMOVED HERE. The check above covers only
# the lanes that run locally; `parity` and `parity-scenarios` are
# dispatch-only, so the original freeze output is still the only copy of
# evidence for those lanes. Remove it once a green exact-head full dispatch
# has verified the affected lanes:
#
#   cd "$REPO" && git worktree remove --force "$WT"
#
# (`--force` because a completed freeze leaves the worktree dirty by
# construction; plain `remove` refuses it, and leaning on that refusal makes
# the recipe safe only in the case where nothing changed.)
echo "worktree kept at $WT until a full dispatch verifies the affected lanes"
```

Four things about that sequence, each of which was wrong in an earlier version
of this note:

* **The guard file is outside the worktree.** Inside, it registers as an
  untracked file and `freeze.py` — which checks `git status --porcelain`
  immediately — refuses. The guard passed and the freeze could never run.
* **It is an `if`/`else`, not `cmd || echo`.** `pytest … || echo "DRIFT"`
  turns a failed comparison into an exit-0 `echo` and then the cleanup
  underneath runs unconditionally, the opposite of what the message says.
* **No destructive mirror into the shared tree.** `rsync --delete` would
  remove a colleague's untracked files from `baselines/`. Tracked deletions
  are reported by `git ls-files --deleted` **in the worktree** — comparing the
  two checkouts' indices printed nothing exactly when a scenario had been
  removed — and the recipe **stops** so they are removed deliberately.
* **The worktree outlives a partial check.** Local lanes are not the whole
  corpus, so the freeze output is kept until a full dispatch has verified the
  lanes that only run there.

The drift step is what proves the freeze ran against the right source: if it
hadn't, the main checkout would disagree with the baselines it was just handed.
Verify the artifact, not the environment — but verify it over the lanes that
MOVED. The command above names `python,verify` rather than taking the default,
because the default `python` lane holds none of the simulating baselines and
would agree with anything.

Note the ordering, which matters more than it looks. `freeze.py`'s output lives
only in the worktree until you copy it, so removing the worktree first — or with
`--force` while still inside it — discards the only copy of a re-freeze you may
have waited an hour for. Leave it in place if the drift check fails: it is the
evidence you need to work out why. And the local comparison runs the default
`python` lane, which may not contain the baselines your change touched; check the
full dispatch for the `verify` and `parity` lanes.

Do **not** move or stash a colleague's untracked files, and do **not** use
`--allow-dirty` for a re-freeze you intend to commit — it records `dirty: true`
in the provenance, and nothing reads that field, so its only value is that a
human believes it. Sol ruled the strict predicate stays (2026-10-04): an
untracked `conftest.py`, `sitecustomize.py`, `.pth` or globbed data file can all
affect a run, so tracked-only cleanliness would weaken the provenance claim.

**Any merge method is now fine for a freeze-carrying PR (D-103).** This used
to say "Create a merge commit", because `freeze.py` recorded the commit it
ran at and `test_manifest_integrity` required that commit to be an ancestor of
`HEAD`. A squash gives the merged commit a new SHA, so the recorded pointer
stopped being an ancestor and `main` went red *after* the merge while every
branch check was green. That happened twice, for three days across two merges.

The ancestry assertion and the machinery hashes are gone because none of
them was ever recorded first discovering a wrong compliance behaviour — they
discovered facts about Git. The recorded `provenance.commit` pointer remains
as informational history; nothing requires it to be reachable from a later
`HEAD`. What the manifest enforces is content: every baseline's sha256, the
comparison spec's sha256, and the authored scenario definitions compared
against the records CI executes. A squash does not move any of those, so it
can no longer produce that failure.

Squash freely. Rebase merging is still disabled on this repository, which is
incidental now rather than load-bearing.

The `main-red` job opens an issue naming the run and the lane that failed,
assigned to `vars.MAIN_RED_ASSIGNEE` (or whoever pushed), and closes it again
when a push run on `main` is green. It tells someone; it does not block
anything.

**Check the post-merge `main` run before calling the work done.** Green
PR-head CI is a different claim, and D-94's stop condition is the `main` run
— which is independent of merge method and survives this retirement.

The 31 scenarios that once had live
Ruby seals are now `python-only:post-handoff` and retain their retired seal plus
the final attestation identity. The other fourteen are Python-only from their first
freeze: four that were already Python-only at the handoff, four NECB 2025
scenarios first frozen after R6, the two D-89 purchased-heating scenarios, and
the four DF-17 hydronic-VAV scenarios. A scenario authored after the handoff must
carry its own `python-only:` seal rather than inherit the default, or
`all_scenarios()` converts it to `post-handoff` and it claims a cross-language
attestation that was never run for it.

## Sizing sweeps

`scripts/simulate_all_systems.py` and `scripts/simulate_all_samples.py` default
to local execution, serially. `--backend remote` explicitly opts into HBIX
with at most four local SDK workers. For short sizing checks, local usually
beats HBIX's queue and transfer overhead. Remote runs request and verify the
pinned EnergyPlus build;
remote failures leave the committed verdicts untouched. CI runs both sweeps
with `--check --backend local`. The plant-pair sweep
(`scripts/simulate_plant_pairs.py`) already uses HBIX.

`scripts/necb_annual_sweep.py` is an annual, not a sizing, check of every
catalogue system on an NECB 2020 version of the 5-zone fixture. It uses the
NECB-A thermostats, whose design day carries the night setback, and Kiva
ground. It applies the NECB 2020 minimum equipment efficiencies, but each VAV
fan keeps its own part-load curve: 8.4.x.17's curve models the reference's
fans, and under it the fan-powered rows ran about 10 K of fan heat (#426). It
applies the 8.4.1.2.(5) capacity increase per zone and reports
unmet hours before and after. `--record` writes the committed verdict,
`tests/fixtures/annual_sweep_status.json`; `--check` re-runs it, writes
nothing, and fails when a row's `status` or first-round `raw_status` changes
or a row appears or disappears. Unmet hours are recorded and printed but never
gated. Shared units have their control zone elected after sizing, as the
`--hvac-system` on-ramp does, and a row still over 100 h is tagged with its
known cause (two-pipe changeover, D-131; one shared unit, D-101; direct
evaporative cooling over only in cooling, or VRF terminals without a backup coil
over only in heating, #449); the run prints any over-limit
row without one. Locally it is a heavy job: one annual run per system per
round.

`--location` runs the same sweep on CWEC 2020 weather for one location per
NECB climate zone (#449): `vancouver` (4), `toronto` (5, the default),
`montreal` (6), `edmonton` (7A), `fort-mcmurray` (7B) and `yellowknife` (8).
Their weather is committed under `tests/fixtures/weather/climates/` (out of
the CLI's `--city` search), and each location
has its own verdict, `tests/fixtures/annual_sweep_status_<location>.json`
(Toronto keeps `annual_sweep_status.json`). `--check` and `--record` take it;
record every location when a change moves any of them. The dispatch-only
`annual-sweep` CI job runs `--check` once per location, in a matrix.

`--pairs` runs the 2622 plant-pair substitutions annually instead, first
round only (`PAIR_ROUNDS = 0`; about 40 min at 16 workers with
`--keep failures`). It has its own committed verdict,
`tests/fixtures/annual_pair_sweep_status.json`, recorded and checked at
Toronto only: the six-location run found the same verdict everywhere (#450).
`--check` fails at once for a location with no recorded verdict.

`--options` runs `OPTION_CASES`: a catalogue row built with an option no row
of its family carries, one case per family that accepts central energy
recovery (`needs_erv`, #227), so the option is simulated and not only built
by unit tests. Its verdict is `annual_option_sweep_status.json` (Toronto) and
`annual_option_sweep_status_yellowknife.json`, where exchanger frost control
acts; the `annual-sweep` matrix checks both. A family that gains the option
needs a case (`tests/test_necb_annual_sweep.py` checks), unless it ships a
named ERV row the catalogue lane already runs.

`--backend remote` (#456) sends the annual runs to HBIX, which suits a small
machine. Each round builds and sizes every pending row locally (seconds a
row), submits all their annual runs as one HBIX bulk batch, and resubmits only
the rows that need another capacity round. A batch takes about as long as its
slowest annual run, about 3.5 min for the 135 catalogue rows, whatever its
size, so it pays for whole lanes and not for one row. Every run must
report the pinned EnergyPlus build, and `--record` writes `backend` and
`energyplus` into the verdict's provenance. Export the HBIX variables first
(`set -a && source .env && set +a`). It uses HBIX credits; CI stays local.

## Pinned oracle

`legacy_pin/REF` pins one full `openstudio-standards` SHA. Python-prepared models
and the Ruby probes in `verification/oracle/` produce live Leg-C evidence; the
committed goldens are in `verification/oracle/goldens/`. The whole-building
SmallOffice gate also generates its source model through this bundle.

```bash
BUNDLE_GEMFILE=legacy_pin/Gemfile bundle install

LEGACY_PIN_REQUIRED=1 \
BUNDLE_GEMFILE="$PWD/legacy_pin/Gemfile" \
PYTHONPATH="$PWD/src:/usr/local/openstudio-3.11.0/Python" \
BTAP_PYTHON="$PWD/.venv/bin/python" \
  bash verification/live_leg_c.sh /tmp/live-leg-c
```

For a local fork checkout, set `LEGACY_PIN_REMOTE=/path/to/openstudio-standards`
for both `bundle install` and every run. Bundler compares the remote with the
lock. `LEGACY_PIN_REQUIRED=1` turns an absent oracle into failure rather than a
vacuous skip.

On a pin bump, dispatch `.github/workflows/test.yml` with
`export_goldens=true`, download the `oracle-goldens` artifact into
`verification/oracle/goldens/`, and commit `REF`, `Gemfile.lock`, goldens, and
attribution together. Never hand-edit a golden. Full instructions are in
[legacy_pin/README.md](../legacy_pin/README.md).

## CI

`.github/workflows/test.yml` has nine jobs:

| Job | Role |
|---|---|
| `lint` | orphan keys, coverage pointers and generated docs, decisions registry |
| `python` | import contracts, Ruff, full Python suite, installed-wheel smoke |
| `daylight-wheel` | daylighting tests against an installed wheel on Windows and macOS |
| `verify` | required SDK/EnergyPlus suite, NECB checks, sizing scenarios |
| `verify-sweeps` | catalogue and authored-sample sizing sweeps, re-run and diffed, beside `verify` |
| `parity` | live pinned oracle, SmallOffice gate, optional golden export |
| `parity-scenarios` | annual frozen scenarios, in parallel with `parity` |
| `annual-sweep` | the annual NECB catalogue sweep at six locations, plus the plant-pair sweep at Toronto, re-run and diffed (`--check`) |
| `main-red` | on a failed push run on `main`, opens/updates an assigned issue (D-94) |

Beside it, `.github/workflows/decisions.yml` is a **separate path-unfiltered
gate**, not a tenth job. The property it enforces is exactly: path-unfiltered and reachable on pushes to main/develop, pull requests, merge groups and manual dispatch. It carries no `paths`/`paths-ignore` deliberately, and runs
`generate_decisions.py --check` plus
`tests.necb.test_decisions_registry{,_sync}` and
`tests.necb.test_decisions_generator` through stdlib `unittest` — no venv, no
dependency install, no SDK. It exists because `docs/decisions/D-NN.md` is the
canonical source of the runtime registry while `test.yml` path-ignores
`docs/**`: editing a source without regenerating touches only ignored paths, so
`test.yml` would not run, and `main` has no branch protection to require it.
`tests/test_decisions_gate_is_path_unfiltered.py` keeps the filter
absent and the check runnable as a failing command.

What the gate does NOT do: block a merge. `main` carries no branch protection
and no rulesets, and `main-red` is a job inside `test.yml` gated on that
workflow's own jobs — so a docs-only push to `main` with stale outputs turns
`decisions` red while `test.yml` never runs and no incident issue is opened. The
gate moves that failure from invisible to visible; someone still has to look.
`[skip ci]` in a head commit message skips it as it would any workflow.

`parity`, `parity-scenarios` and `annual-sweep` are `workflow_dispatch` only;
no schedule is declared. Run the first two whenever the oracle pin changes, and
`annual-sweep` before merging an HVAC change that sizes cleanly but might not
run a year cleanly.

`verify`, `verify-sweeps`, `parity`, `parity-scenarios` and `annual-sweep` run in the CI image
`ghcr.io/canmet-energy/btap-ci`, built from `infra/ci-image/Dockerfile` by the
`ci-image` workflow under a content-addressed tag; `test_ci_image_pin.py` keeps
`test.yml` on the current one. With the repository variable
`CI_RUNNER=necb-ci`, every job but `lint` runs on a 36-vCPU AWS CodeBuild runner
([infra/aws-ci/README.md](../infra/aws-ci/README.md)).

## D-84 attestation

The final coexistence evidence is commit
`85ab14352677093e24038d933cf1071e5b03431a`, GitHub Actions run
`33544573991`: 45 Ruby parity runs / 629 assertions; Ruby SmallOffice 3 runs /
62 assertions; Python successor 4 tests; live Leg C 23/23; frozen parity
scenarios; lint, Python, verify, and every then-existing gem matrix job green;
zero parity skips. It is immutable historical evidence, not a claim that
product Ruby can still be run after R6.

The completed port chronology remains in [PORT_STATUS.md](../PORT_STATUS.md).
Do not rewrite that or the audit/decision records into present tense; update
only moved links when necessary.
