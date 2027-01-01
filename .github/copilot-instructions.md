# Copilot instructions

Read [CLAUDE.md](../CLAUDE.md) first. It is the repository guide, and its
package contract, commands and traps apply to every agent working here.

Each subpackage under `src/btap/` carries its own `CLAUDE.md` —
`audit/`, `codes/`, `costing/`, `modeling/` and `simulation/`. Read the one
nearest the code you are changing in addition to the root file.

## HBIX access

Follow the [HBIX installation and API workflow](https://github.com/canmet-energy/hbix/blob/main/docs/installation-copilot-api-workflow.md).
Discover services through the gateway's `/llms.txt` and per-service `llms.txt`
or `openapi.json`; do not guess endpoints. When native MCP is unavailable,
use `btap._mcp.MCPClient` from this checkout. Refresh the vendored file
verbatim from the gateway's `/mcp_client.py`; do not hand-edit it.

Use the exported `HBIX_API_KEY`; never print or commit it. The Python client
uses `HBIX_API_URL` (legacy alias `HBIX_MCP_BASE_URL`) or defaults to production.
Opt in to retries only for read-only calls. Use `attempts=1` for mutating
tools even on older clients; after a timeout, check state before resubmitting.

## One heavy job at a time

This rule is mandatory, and it matters most when tool calls run without
approval. Three concurrent test suites plus two EnergyPlus runs were going
when the 32 GB WSL2 VM went down on 2026-09-08 (recorded as out of memory).

**The one exception: the job limits (#314).** They are on for YOUR job only if
`echo "$BTAP_SUITE_SLOTS $BTAP_ENGINE_SLOTS"` prints two values (numbers or
`auto`, which sizes the pool from the machine's hardware), your tree
has the root `conftest.py`, AND
`"$PY" -c "import btap.simulation.slots as s; print(s.__file__)"` prints a
path in your own tree. Run it with the `PYTHONPATH` your job will use, and set
`PY` to its interpreter, usually
`/workspaces/openstudio-necb-gems/.venv/bin/python` (there is no bare `python`
here). Then your parallel pytest runs and local EnergyPlus runs wait for a slot
by themselves, so rules 1, 2 and 4 do not apply to those two kinds of job
UNLESS an unlimited job is running. Jobs from older worktrees are unlimited,
so still look with `ps` and `free -g` first. Use `-n 4` while other agents are
working. Freezes and parity/oracle runs stay one at a time, and everything
else below still applies. If a run says it is waiting for a slot, let it wait:
do not kill it, unset the variables or raise the limits. See `CLAUDE.md`,
Traps.

A heavy job is any of these:

- a full or broad `pytest` run (`tests/`, or any run with `-n`);
- an EnergyPlus simulation, an annual or `--simulate` compliance run, or
  `btap-compliance` on a model;
- `verification/scenarios/freeze.py` or a frozen-scenario lane;
- a parity / oracle run (`legacy_pin`, `verification/oracle/`).

Rules:

1. Run at most **one** heavy job at a time. Before starting one, check that
   none is already running (`ps aux | grep -E 'pytest|energyplus|freeze.py'`),
   including runs started by another agent or terminal.
2. Never start a heavy job in the background and then start another.
3. Use `-n auto` or a smaller explicit count, never a larger one, and never
   override `PYTEST_XDIST_AUTO_NUM_WORKERS` (the devcontainer sets it to 8).
   Every xdist worker loads the OpenStudio SDK.
4. Run simulations one at a time.
5. Prefer targeted tests (one file or `-k` expression) while iterating; run
   the full suite once, at the end.
6. Run the frozen-scenario ENGINE lanes (`BTAP_SCENARIO_LANES=verify` or
   `parity`) WITHOUT `-n`: each scenario is its own test since #310, so `-n`
   starts several EnergyPlus runs at once. The default `python` lane is
   engine-free and safe to parallelise.

## Three things the subpackage guides say that tests get wrong

They are explained in full in the files named; each has broken something.

- **The test fixture is a clone, not a fresh load**
  (`src/btap/modeling/CLAUDE.md`, Traps). A clone iterates zones, spaces and
  surfaces in a different order, so never pick an object by position
  (`next(...)`, `[0]`): select by name, or assert over the whole set.
- **Local or HBIX is a concurrency choice** (`src/btap/simulation/CLAUDE.md`,
  Traps). Remote pays for batches submitted together; runs made one after
  another are several times slower remotely.
- **Test the call site, not the helper.** A `Remote` test that wrote its own
  `in.epw` hid a bug that refused every real remote run (#311).
