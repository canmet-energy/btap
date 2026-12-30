# CLAUDE.md — btap.modeling

Generic, code-agnostic authoring: everything that builds or edits an
OpenStudio model without knowing what a code requires. Depends on
`btap.audit` only.

[README.md](README.md) is the API guide. This file is the traps — most of
which were measured, not reasoned, and are expensive to rediscover.

## Layout

- `geometry/` — footprint wizards, the bar engine, measured footprints,
  plan/render tooling
- `hvac/` — the 127-system catalog + builders (`systems/`, `components/`,
  `data/`), classify, teardown, naming, canonical, validation
  - `catalog_report.py` builds on fixture clones and renders SVG/HTML;
    `catalog_topology.py` reads the built models into plain records. The
    same extractor and diagram renderers also serve existing models.
- `envelope/` — constructions machinery and the exposed-surface census

There is NO `lighting/` or `shw/` here: those domains had no code-free
authoring half — their "authoring" *was* applying NECB tables, so they live
wholesale in `btap.codes`. Only geometry, hvac and envelope had generic
machinery.

**A new plant-bearing catalogue row or plants.json template trips a gate in
`btap.codes`' tests.** `tests/necb/test_plant_pair_selection.py` enumerates
every topology x plant pair (#261 step 4) and fails when the set moves. The
fix is not to re-pin: run `python -m tests.necb.plant_pair_support enumerate`,
adjudicate each new outcome class against the NECB text in
`tests/fixtures/plant_pair_adjudications.json`, then `assemble` the generated
fixture. The failure message spells out the commands.

**No `article=` citation is permitted anywhere in this subpackage.** Rule
application lives in `btap.codes`; there is no article-coverage manifest here
because there is nothing to declare. `lint-imports` enforces the direction
(`btap.codes → btap.costing → btap.modeling → btap.audit`).

## Adding to the HVAC catalogue: every gate, in order

A catalogue row (`hvac/data/systems.json`) or a plant template
(`hvac/data/plants.json`) is SHIPPED PRODUCT that several layers read. Each
of the gates below has been tripped by someone who ran only the ones they
knew about. Run them all before calling the change done.

**Precedents to copy.**
- A plant template: `hw-awhp-elec-backup`. It is a config overlay
  (`hw_source`, `boiler_fuel`, …) that `plants.py` and
  `systems/plant_loops.py` interpret, plus a `requires` block. That block is
  a measured constraint on the systems the plant serves, with its reason and
  source.
- A row: any sibling in the same `family`.
- The GSHP templates of #290 (D-117), once merged, are the worked example of
  a new plant with its own source loop.

**The gates.**

1. **Catalogue sizing verdict:** `python3 scripts/simulate_all_systems.py`.
   - It must report N/N ok with `severe: 0`, and writes
     `tests/fixtures/system_simulation_status.json`.
   - Every system row carries an input receipt for its transitive composite
     rows, build-key-selected alias overrides and shared sizing inputs;
     replaced parts are followed instead of the original descendants, and
     unused alias overrides do not invalidate a receipt. The status test
     re-reads current file inputs while retaining recorded SDK/engine/mode
     identities; the producer also records `source_dirty`.
     Commit the code first, then run the sweep on a CLEAN tree, then commit
     the verdict separately.
   - `--check` re-derives the verdict without writing it.
   - The verdict also records `plants_sha256`, so a `plants.json` edit
     makes it stale too.
2. **Plant-pair selection** (#265): `tests/necb/test_plant_pair_selection.py`
   fails when the set of topology × plant pairs moves.
   - Do NOT re-pin. Run `python -m tests.necb.plant_pair_support enumerate`.
   - Adjudicate each NEW outcome class against the NECB text, both editions,
     in `tests/fixtures/plant_pair_adjudications.json` (the `PP-NN`
     classes).
   - Then run `assemble`.
3. **Plant-pair sizing verdict and the shipped verified list.** The verdict
   is `tests/fixtures/plant_pair_sizing_status.json`, and the list is
   `hvac/data/sizing_verified_pairs.json`.
   - Thousands of pairs are sized on the HBIX service, never locally:
     `python3 scripts/simulate_plant_pairs.py --env-file .env`, with
     `--fresh` to resize everything, then `--export-verified`. This needs
     `HBIX_API_KEY`; never print it.
   - The list is honoured only while `runtime_basis_sha256` matches the
     files that BUILD (`sizing_verified.basis_files()`, which excludes
     `PRESENTATION_ONLY`). Python syntax changes void it; comments and
     formatting do not.
   - Re-sweeping is unnecessary only when you PROVE no build moved. One
     command does the proof and the restamp (#205):
     `PYTHONPATH=src python3 scripts/restamp_runtime_basis.py --note "#NNN: why"`.
     It builds every sized pair and every catalogue row, forward-translates
     each and compares it with `tests/fixtures/plant_pair_build_digests.json`,
     the builds RECORDED for the sealed verdict. Only if all are identical
     does it restamp, append a `runtime_basis_restamp` note and re-export
     the list. `--check` proves without writing. About four minutes at the
     default four workers.
   - Comparing against the recorded builds, not a second tree, means a
     restamp does not go stale when another branch merges. If two branches
     both restamp, take main's verdict and list and re-run `--note`.
   - After a fresh seal (`--fresh` sweep), run `--record` on the clean,
     committed tree; it refuses otherwise. A restamp never re-records.
   - `catalogue_sha256` is a versioned semantic fingerprint: formatting and
     the explicit catalogue comment fields do not move it, while ids,
     aliases, row configuration and order remain significant. The catalogue
     sizing verdict uses per-row receipts instead; a comment-only edit does
     not change one, but a transitive row or shared-data edit requires a new
     sweep.
   - The verdict's `sources_sha256` is NOT moved by a restamp: the proof
     covers the builds, not `btap.simulation`'s IDF preparation, and that
     field only warns.
4. **The D-58 reference-selection golden**
   (`tests/fixtures/reference_selection_matrix.json`) is ADJUDICATED, never
   regenerated.
   - A new row gets a record decided against Table 8.4.4.7.-A (2020) and
     8.4.5.7.-A (2025), fetched from the codes MCP.
   - Prove the projection by reproducing existing records before you author
     a new one.
5. **Schema:** `tests/modeling/test_catalog_schema.py`. `FAMILY_KEYS` is
   PER FAMILY, so a new key goes in THAT family's entry.
6. **Three hand-edited inventories, updated in the same change:**
   - **`tests/fixtures/catalogue_inventory.json`:** every row, with its
     D-58 record hash. Adding, retiring or renaming a row edits it
     (`tests/modeling/test_catalogue_inventory.py`).
   - **`tests/fixtures/system_additions.json`:** every row added after
     D-112, APPENDED in order. Never insert, because removing the additions
     must restore the earlier bytes
     (`tests/necb/test_reference_matrix_migration.py`,
     `tests/modeling/test_canonical.py`).
   - **`tests/fixtures/plant_inventory.json`:** each row's plant keys.
     Changing those keys, or adding a template, edits it
     (`tests/modeling/test_plant_templates.py`).
7. **Stock:** `tests/stock/` scores recipes against the catalogue.
8. **Wheel smoke:** `scripts/wheel_smoke.py` checks the installed catalogue
   against `catalogue_inventory.json`. It also checks the shipped
   `sizing_verified_pairs.json`: its `catalogue_sha256` and `plants_sha256`
   must match the wheel's own `systems.json` and `plants.json`, and
   `verified_pairs()` must equal its list.
9. **Public API:** a new public name updates `tests/test_public_api.py` in
   the same change.
10. **Decisions:** a new code-facing choice is a `docs/decisions/D-NN.md`;
   check the directory AND open branches for the next free id. Then run
   `python3 scripts/generate_decisions.py` and its `--check`. An unresolved
   question is an entry in `docs/NECB_AHJ_QUESTIONS.md`, with a status,
   added in the same change that cites it.
11. **Classification:** new equipment must be recognised by
    `hvac/classify.py`. Otherwise D-115's presence check reads the zones as
    unconditioned, and AHJ-31 withholds every determination on a model that
    uses it. `stock/fingerprint.py` must also see it, as identity.
12. **Look-alikes** (#261 step 7): `tests/stock/test_catalogue_lookalikes.py`
    builds every row and fails when two rows' equipment fingerprints are
    equal but undeclared.
    - First ask whether the fingerprint SHOULD tell them apart (an identity
      field, as the beam type and boiler lift are). Declare them only when it
      cannot, in `tests/fixtures/catalogue_lookalikes.json`.
    - A declaration states what differs and which equivalences hold; the test
      re-derives both. It authorises NOTHING: a reader names the whole class,
      and every member keeps its own adjudicated D-58 record (gate 4).
13. **Frozen scenarios:** if one moves, stop. Re-freeze on a clean tree with
    `verification/scenarios/freeze.py` only when the move is intended, and
    say which lane moved.

**An annual run is not a gate yet, but it is the bar for a sample we ship.**
The sizing sweeps check Severe errors only. Measure unmet hours on the
five-zone fixture (Toronto) against NECB 8.4.1.2.(3)'s 100 h before calling
a row or plant done (#287).

**Machine rules.** This host shares 32 GB:
- EnergyPlus runs ONE process at a time;
- pytest runs at `-n 8` at most, and never two full suites at once;
- stage named paths only, never `git add -A` or a directory.

## Measured footprints — the part that is not a port

`geometry/footprint.py` has no upstream equivalent: the wizards build their
polygons analytically, so winding and validity hold by construction, which a
measured ring guarantees neither. Everything below was measured over real
NRCan building-stock records.

- **`Space.fromFloorPrint` needs CLOCKWISE-from-above vertices** and returns
  an uninitialized Optional with NO message otherwise — the caller dies later
  on a bare "Optional not initialized". `openstudio.removeSpikes` / `buffer`
  are boost-backed and want the same winding: a counter-clockwise ring comes
  back EMPTY, not reversed. `normalize` always forces winding; never hand a
  raw ring straight to the SDK.
- **`openstudio.simplify` does NOT decimate** — it only drops collinear
  points, so a 69-vertex outline survives a 1 m tolerance untouched and
  becomes 69 exterior walls per storey. `decimate` is Douglas-Peucker, split
  at the far vertex so a closed ring cannot collapse.
- **Mitred core/perimeter offset is EXACT on convex outlines** (a 50×30
  rectangle tiles to 1500.0000 m²) but adjacent perimeter quads OVERLAP at
  reflex corners, and real outlines are full of them (the Ottawa fixture: 33
  reflex of 69). So `core_and_perimeter` self-polices on **clearance** —
  every core vertex must stand ≥ depth from every wall — because the weaker
  area/winding/containment tests all pass on an inverted core from a
  symmetric over-offset. It returns a rejection reason rather than a broken
  layout, and the facade degrades to single-zone storeys with a warning.
- **What decides whether an outline can carry core/perimeter is WALL-RUN
  LENGTH against the offset depth — not vertex count, not concavity.** An
  inward offset eats `D/tan(t/2)` off both ends of every wall run, so edge i
  survives only while `L > D*(cot(t_i/2) + cot(t_{i+1}/2))`. Reflex corners
  contribute a NEGATIVE term, which is why concavity is harmless on its own
  (a 19-vertex outline with 37% reflex corners zones fine). For two convex
  right angles the term is `2D`, so **at the 15 ft default no wall run under
  9.14 m can carry a perimeter zone**. `max_perimeter_depth` returns the
  outline's own ceiling and the rejection quotes it. Over 40 consecutive
  NRCan records this separates perfectly — every accepted outline had margin
  ≥ +2.03 m, every rejected one negative — and the median outline's ceiling
  is only **2.59 m**, which is why the single-zone fallback is the common
  case on auto-extracted stock.
- **The lever is `perimeter_zone_depth`, not `decimate_tolerance`**, hence
  the `'auto'` default of `min(15 ft, 0.95 × ceiling)`. Lowering depth costs
  NO area (outlines held identical): 6/40 at a fixed 15 ft, 15/40 at 9.8 ft,
  24/40 at 6.6 ft. Decimating harder reaches 15/40 only at 4 m and 25/40 at a
  destructive 10 m (45% worst-case area loss). On full defaults the batch
  gets 14/40 core/perimeter, 6 keeping the full 15 ft, median depth 3.22 m.
  Any reduction below the convention warns — a narrowed band is no longer the
  code's daylit zone, so it must never be silent.
- **Footprint SIZE must NOT drive the depth.** Measured,
  `corr(sqrt(area), ceiling) = +0.198` (log-log +0.069) — none. The ceiling is
  set by the shortest wall run, a local feature: outlines under 15 m across
  had a HIGHER median ceiling (2.88 m) than 30–50 m ones (1.66 m). Only
  `decimate_tolerance` scales with size, and only because area LOSS does.
- **Perimeter zones merge by ORIENTATION, and it is zone membership that
  merges — not polygons.** Spaces stay one-per-edge (geometry exact, no
  polygon union, surface matching untouched) while each joins the thermal
  zone of its compass bin, so a storey presents North/East/South/West/Core
  however many edges the outline has. Across 46 records this capped zones per
  storey at 5 (was up to 20) with ZERO exterior walls in the wrong bin.
  `edge_azimuth` uses the SDK's own convention — outward normal, degrees
  clockwise from north — pinned against `Surface.azimuth`. A zone may hold
  NON-CONTIGUOUS spaces (an L has two north faces); that is legal in
  OpenStudio and is exactly why a real polygon union was not attempted.
- **Geometrically viable ≠ useful.** A 50×30 rectangle still offsets at
  14.9 m but leaves a 0.27% core, so `MIN_CORE_FRACTION` (4%) rejects
  slivers. The 4% is not invented: `create_shape_rectangle` already refuses
  core/perimeter unless both plan dims exceed 2.5× depth, which for a square
  is exactly a 4% core.
- **`MIN_USEFUL_DEPTH` is 3.0 m (~10 ft), not a token minimum.** `'auto'`
  will shrink depth to fit any outline, defeating the wizards' 2.5×-plan-dim
  convention (which presumes a FIXED depth). Over 46 records a 1 m floor
  starts handing core/perimeter to 55 m² houses — all perimeter in reality;
  at 3 m the smallest zoned outline is 104 m² and the median depth returns to
  the full 15 ft. Below the floor, callers get single-zone.
- **`decimate_tolerance` defaults to `'auto'`, and must.** A fixed tolerance
  cannot serve a whole building stock: at a flat 2 m the same batch lost
  14.8% of a small house's floor area (mean 1.60%), against 2.87% worst /
  0.67% mean once it scales as `sqrt(area)/25` clamped to [0.25, 3.0].

## Windows, thermostats, constructions

- **`apply_wwr(model, ratio)` is PURE GEOMETRY — no default, no code
  knowledge.** NECB's FDWR maximum is `btap.codes`'s envelope rule
  (`max_fdwr(code=, hdd=)`, article 3.2.1.4, code ids `'necb2020'`/
  `'necb2025'`). Accepts a float, a dict of compass bins, or bins as
  keywords (`**bins`); bins left out get NO windows.
- **THERMOSTATS gate the whole envelope pass** (D-75 — an earlier note
  blamed construction seeding, wrongly). The conditioned-space test requires
  `partofTotalFloorArea` AND a zone `thermostatSetpointDualSetpoint`, and the
  exposed-wall/roof census filters on it. So on measured massing — zones but
  NO thermostats — the census returns 0 walls and a prescriptive pass with
  `apply_fdwr=True` bails silently at 0 subsurfaces. Add a dual-setpoint
  thermostat per zone and the SAME call yields 60 windows at FDWR 0.3667 with
  60/60 constructions, on a model that started windowless.
- **The envelope domain CAN seed fenestration constructions, but NOT opaque
  ones.** The subsurface target construction builds a SimpleGlazing
  construction at the prescriptive U from nothing. Opaque has no equivalent:
  surface assignment warns "no layered construction — skipped",
  `opaque_at_conductance` deep-copies a base you must supply, and the
  reference transform skips surfaces with no construction. An opaque SEED is
  still the real missing piece.
- **Wizard and bar output has NO constructions.** Envelope passes retarget
  EXISTING constructions, so authored models need a seed construction set
  before any envelope work.
- **Bar output IS standards-TAGGED** (SpaceTypes with
  standardsBuildingType/standardsSpaceType, sliced ratio-true to 1%); wizard
  output is NOT — run the loads assignment on it.

## Before casting or unwrapping an SDK object

Root `CLAUDE.md`, "Three references for any SDK behaviour": the class tree
comes from the SWIG proxy files, return types and the `boost::optional`
surface from the C++ headers, and what a FIELD accepts from the modelling MCP.
`scripts/sdk_api.py tree|optionals|method` is the shortcut. This
subpackage holds 78 `X.method().get()` chains, 148 `.get()` calls in all.

This subpackage is where it bites. `_as_layered` in
`envelope/constructions.py` was first written with two downcasts in an order
whose documented reason was invented — one `tree LayeredConstruction
--subclasses` says the two layered types are SIBLINGS, so one
`to_LayeredConstruction` covers both. Issue #169 is the audit of the
`boost::optional` unwraps here: an empty one of the CRASH family segfaults
rather than raising, which in a test run reports as a lost xdist worker and
not as a failure.

## Traps

- **The test fixture is a CLONE, and a clone iterates in a different order.**
  Since #312, `tests.support.load_fixture` / `load_raw_fixture` (and the
  sweep scripts' `fixture_model`) read `5ZoneNoHVAC.osm` ONCE per process and
  hand every caller `clone(True)`. That cut the catalogue-wide tests by ~47%:
  a load costs ~2.4 s, a build ~0.07 s and a clone ~0.008 s. A clone builds
  the same model, proven by normalized IDF over all 124 rows and 198 plant
  pairs, except that one SpaceList lists its (identical) members in reverse,
  which EnergyPlus treats as a set. But `getThermalZones()`, `getSpaces()` and `getSurfaces()` come back
  in a different, STABLE order than a fresh load, and `space.surfaces()` /
  `story.spaces()` may even differ between clones. **Never select by
  position** (`next(...)` over a collection, `[0]`): select by name, or
  assert over the whole set. Two thermal-bridging tests checked "the first
  roof" and had only ever passed because that roof was the best one (#312).
  A test that needs the load path itself (a failing load) must clear the
  cache it goes through first: `tests.support._LOADED.clear()` for
  `load_fixture` / `load_raw_fixture` / `load_cached`, and
  `simulate_all_systems._FIXTURE_MASTER.clear()` for the sweep scripts.

- **`AirLoopHVACDedicatedOutdoorAirSystem` has three measured preconditions;
  see `tests/modeling/test_sdk_doas_preconditions.py`.** Every served air loop
  needs its own `AirLoopHVACOutdoorAirSystem`; `Fan:ConstantVolume` and
  `Fan:VariableVolume` are refused as dedicated-system components; and each
  preheat/precool coil needs a setpoint at its own outlet (the fan outlet does
  not). A missing own OA system on the first insertion-order loop can segfault
  the forward translator; on a later loop it duplicates the previous loop's
  ports, leaves the loop disconnected, and EnergyPlus sizes the IDF with zero
  Severe/Fatal errors and no mixer/splitter diagnostic. There is no product
  guard yet: OA-reading rules treat the absent system as not applicable and
  silently skip it, so engine acceptance does not validate a user-authored
  DOAS graph.
- **Floor-plan zone colours hash zone names with a local djb2, never the
  builtin `hash()`.** Python randomizes `str` hashing per process
  (`PYTHONHASHSEED`), so colours would change on every run and every diff of
  a generated plan would be noise.
- **`rotate_model` leaves world coordinates INVARIANT.** It uses
  `changeTransformation`, re-expressing each space in a rotated LOCAL frame
  while the building stays put. Anything reading geometry must go through
  `space.transformation * surface.vertices`; the `space.xOrigin + local
  vertex` shortcut is rotation-blind and produces garbage after a rotate.
- **Every glTF export runs in a child process** (`render_worker.py`) because
  the C++ translator can SEGFAULT on un-triangulatable surfaces. Never call
  `modelToGLTF` in-process on untrusted geometry. The fallback ladder is
  full → sub-surfaces removed → binary-search the crashing base surfaces.
- **The 3D viewer loads `<model-viewer>` from a CDN at view time**; the
  geometry itself is embedded. A CSP that blocks external hosts will not run
  it. The 2D floor plan deliberately has no scripts and no external
  references, which is why it passes the self-containment assertions and the
  3D renderer cannot.
- `plan_query.py` is the ONLY SDK-touching file in the plan pipeline — plain
  dicts out, never raises. `plan_svg.py` holds a LOCAL COPY of the report's
  SVG primitives, copied rather than imported upward, because importing
  upward would invert the dependency direction.
- Bar space-type entries need ABSOLUTE floor-area values, not ratios — the
  facade converts.
- Full-family composition is pinned by test: bar geometry → loads → lighting
  → shw → hvac → envelope with ONE audit. Keep that green when changing
  output structure.

## The building-stock adapter

`scripts/building_stock.py` turns NRCan footprint records into
massing. It lives in `scripts/`, NOT in the package, so the networked fetch
sits beside its consumer without shipping in an SDK-only distribution
(D-71/D-72). `footprint.py` still never learns where a ring came from.

- Transport: stateless JSON-RPC `tools/call` over the shared HBIX client
  (`btap/_mcp.py`); the reply is an SSE `data:` frame whose
  `result.content[0].text` is itself JSON.
- Auth: `HBIX_API_KEY` — one key for all six servers. `HBIX_MCP_BASE_URL`
  repoints all six; there is no per-server override for either. Nothing is
  hardcoded; the key is never printed, never written to the cache, never
  stamped on a model.
- `--cache` / `--from-cache` split so a build is reproducible offline.
- The record is stamped onto `building.additionalProperties` as `nrcan_*`,
  deliberately NOT `setStandardsBuildingType` — `building_class` is NRCan's
  heuristic, not a standards building type.
- **The multiplier defaults to mid-floor here, unlike the package facade.**
  Stock work is bulk: a 28-storey record is 336 real spaces without it and 36
  with, for the same loads and envelope.

## A COPIED rule value is still a dependency

The D-77 contract says this package is generic authoring with no NECB
anywhere, and `lint-imports` enforces the IMPORT half of that. The other half
has no linter: **restating an NECB value as a local constant is still a
semantic dependency when that value decides simulation physics.** It only
makes the dependency invisible.

This is not hypothetical. `envelope/constructions.py`'s seed construction
once carried NECB Note A-8.4.4.4.(1)'s wood-frame worked example — 40.8 kg/m2
and 45.5 kJ/(m2.K) — as its fixed layer's mass. The reasoning felt sound at
each step: the seed needs real mass, those are published values for a
lightweight assembly, and the contract forbids importing them so they were
retyped with the Note named in a comment. Sol refused it (`320`) on two
grounds worth remembering:

- the Note's numbers were SELECTED for a reference-building approximation,
  so putting them on a synthetic authoring placeholder — applied
  indiscriminately to walls, roofs, floors and ground contact, and
  deliberately non-compliant — implies an NECB identity the object does not
  have; and
- the layer was not even the Note's assembly. It combined the example's
  WHOLE-ASSEMBLY areal mass and heat capacity with the FRAMING PATH's
  resistance and treated the three as one homogeneous material.

The replacement is ordinary 16 mm gypsum board, whose every property stands
alone as a real material. `BOARD_R_SI` is DERIVED from thickness and
conductivity rather than declared, and
`tests/modeling/test_seed_constructions.py` pins that, because a declared
resistance is exactly where a borrowed code value would reappear.

**So:** when a generic default needs a physical number, justify it as physics
and name no article. If the only defensible value you can find is one the Code
publishes, that is a signal the default belongs to a code layer instead.

## Tests

```bash
.venv/bin/python -m pytest -q tests/modeling/
```

`tests/fixtures/footprint_ottawa_tower.json` is a REAL NRCan record (feature
`870226c8`, Ottawa K1P, 69 vertices / 33 reflex / 5,266 m² published /
82.65 m) kept verbatim so the traps above cannot quietly stop being tested.
Do not tidy it.
