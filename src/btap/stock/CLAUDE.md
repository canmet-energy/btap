# CLAUDE.md — `btap.stock`

The sixth subpackage. It derives a **recipe** from an existing model and
builds a model from a recipe, for stock and retrofit work on buildings that
may never see a compliance run.

## It sits BESIDE `btap.codes`, not inside `btap.modeling`

Both consume `btap.modeling`; neither imports the other. Import-linter holds
it as a sibling layer, so **`stock` may import `modeling`, `modeling` may NOT
import `stock`, and `stock` may not import `codes`**.

The reason is not tidiness. `btap.modeling`'s value is having NO OPINION, and
`modeling/hvac` acquired 37 embedded NECB-derived values precisely because no
boundary told anyone not to — which is the defect #183 exists to fix. A recipe
layer living inside `modeling` would recreate those conditions. `btap.codes`
is the shape precedent: a neutral core plus a domain family.

## There is NO `data/` directory here, deliberately

The library ships no vintage data (phylroy, 2026-11-02: "none initially"). A
recipe is AUTHORED INPUT, not a shipped table, which keeps NECB's edition
snapshots the only authority in the distribution. The field inventory derived
from the external ECM projects is a REFERENCE artifact at
`docs/reference/ecm_field_inventory.json` — nothing in the package reads it —
and is refreshed by `scripts/fetch_ecm_field_inventory.py` through an
authenticated `gh` session, so runtime and CI stay offline.

An author adding `btap/stock/data/` should expect to be asked which authority
its numbers come from.

## Four rules the writer and reader share

These are what make the output trustworthy rather than merely plausible, and
each exists because its absence produced a measured error:

- **Generic, not exhaustive.** One value per assembly class, per space type,
  per plant. An exhaustive per-surface recipe is a second copy of the model
  and cannot be applied to different geometry. Collapsing HVAC by signature
  took `Office_pre-1960` from 47 zone groups to 10 descriptions.
- **Absent, never defaulted.** A value the writer cannot read is omitted and
  listed. This is why the readers do NOT reuse
  `envelope.constructions.fenestration_solar_transmittance`, which falls back
  to 0.60 — correct when APPLYING a construction, a fabrication when reading
  one. It is also what made a missing fenestration section visible rather
  than plausible.
- **Every aggregate carries its SPREAD.** The mean is preserved by a round
  trip and the DISTRIBUTION is destroyed: measured, `Floor:Ground` on the
  Office archetypes goes 4.22x -> 1.0x. An exact U match is therefore NOT
  evidence of a lossless round trip, only that the aggregation is idempotent.
- **Nothing invented, above all not a system name.** `catalog_name` is null
  for every zone group of every hand-built archetype, and that is
  `hvac/classify.py` being correct: it resolves the air loop's NAME against
  the catalogue, and structural identification cannot substitute because "the
  facts a classifier needs here are DESTROYED by the time the coil scan
  runs". Schema-3 recipes record per-zone equipment fingerprints. The reader
  builds only a unique, fully determined match or composition; ambiguous
  results remain refused. The legacy `identify.py` ranker is a standalone
  browsing API and is no longer used by recipe writing or reconstruction.

## Order matters in the reader, and getting it wrong is silent

`hvac.builder.build_system` is TOPOLOGY ONLY and runs with
`remove_existing=True`, so it destroys the equipment serving those zones.
HVAC is therefore built BEFORE the equipment and controls sections, or their
values land on objects that are then torn down. The first version had it the
other way; every section was correct in isolation and only an end-to-end
simulation could show the sequence was not.

THERMOSTATS are the exception, and go BEFORE HVAC (#237): they sit on zones,
which the teardown keeps, and the builder refuses a zone without one. Applied
after, a recipe on a fresh target had its HVAC refused for want of the
thermostats it was about to receive. A RESOLVED group is always built — it
names an identified system, not a guess — and unresolved groups proceed only
when their schema-3 fingerprint yields a unique, fully determined plan.

## Which ratings a vintage set can reach (#183)

`docs/PERFORMANCE_SETTER_MAP.md` lists every scalar rating field of every SDK
class the catalogue, the recipe or the NECB rules reach, and who can set it:
a performance-profile key, a `build_system(config=)` key, this package's
recipe, or the NECB reference. A vintage performance set is authored against
it; the rows marked ⚠ are ratings nothing but the NECB rules can set today,
so a recipe cannot carry them yet. It is generated statically by
`scripts/generate_performance_map.py`, and its `--check` (run by
`tests/test_generate_performance_map.py`) fails when a rating setter is
added, moved or removed anywhere in `btap` without the map being regenerated,
and when a new site's class cannot be inferred and is not authored. A builder
field with no site keeps its SDK default: most catalogue equipment is built
at IDD defaults and rated only by the recipe or the reference rules.

Its ENVELOPE section has one row per assembly (walls, roofs, exposed floors,
windows, skylights, doors, each ground-contact class, Kiva foundations,
infiltration rate and coefficients). Whether the recipe can carry each one is
derived from the writer's `ENVELOPE_BOUNDARIES` and the reader's infiltration
call, so recording `Foundation` boundaries or passing `coefficients=` flips its
row, and a new boundary needs a row.

Kiva foundations are DISCLOSED, not carried (ruled option (a), #183). Neither
vintage source supplies Kiva insulation (R-value, depth or width, interior or
exterior): the legacy tables and ComStock give one U per ground assembly. So
the recipe keeps the equivalent-U model, and a surface on a
`DISCLOSED_BOUNDARIES` boundary (`Foundation`) is listed under the envelope's
`not_carried` with an audit warning. It is never averaged into a ground U,
because its construction excludes the soil, and it is never dropped silently.
Carrying Kiva fields is follow-up work for when a source supplies them.

The pinned legacy vintage tables (`BTAPPRE1980`, `BTAP1980TO2010`) are committed with their `legacy_pin/REF`
and re-read with `--legacy CHECKOUT`; they are evidence, not authority.

The equipment ratings beyond the original cooling COPs travel through ONE
table, `equipment.RATED`, which both the writer and the reader iterate: gas
and multi-stage gas burner efficiency, DX heating COP (single, multi-speed,
variable-speed), multi- and variable-speed DX cooling COP, and the
water-to-air, plant-loop, water-to-water and VRF heat-pump COPs. A staged
coil's stages are scaled by ONE factor, so the target keeps its own stage
profile and takes the recipe's capacity-weighted mean; the factor is applied
all-or-nothing. An efficiency's `maximum` of 1.0 is checked by the reader
because the SDK accepts 1.07. Infiltration carries its four coefficients
(`loads.INFILTRATION_COEFFICIENTS`) with the rate; a partial set is refused,
and a recipe without them leaves the target's as they were.

The ComStock column names the HBIX `building-stock` (`comstock-2024`) metric
that can supply a rating. Those are MODELLED values for northern US stock,
assigned by ComStock's own vintage templates, not measurements; a set that
uses one records the query, the statistic and the model count behind it.

A worked set is `docs/reference/vintage_sets/medium_office_1970s_toronto.json`,
written by `scripts/author_vintage_set.py` (`--refresh` queries HBIX,
`--check` rebuilds offline from the recorded query and is run by
`tests/test_author_vintage_set.py`). It is a PARTIAL recipe with one source
per field: envelope and infiltration from the legacy tables at the set's HDD,
equipment ratings from ComStock. Where the other source has a value it is
recorded as `alternative`, never averaged in; the two disagree sharply on
windows (3.35 against 5.16 W/m2K, SHGC 0.39 against 0.65).
`scripts/run_vintage_set_example.py` simulates it against the untouched
archetype, and `tests/stock/test_worked_vintage_set.py` reads every applied
value back through the writer.

## A recorded value must reach the model, or be listed (#226)

The shape of #216 and #219, three more times: the writer recorded a value and
the reader applied it differently or not at all, and the account said
nothing. Each now round-trips onto a DIFFERENT target in
`tests/stock/test_recorded_values_are_applied.py`:

- **A setback has two ends and a direction.** Heating is occupied at its
  HIGHER value and cooling at its LOWER one; the writer records both window
  hours (`from > until` wraps midnight) and the verbatim `steps`, which the
  reader rebuilds exactly. Reading the window from midnight added seven
  occupied hours; an occupied/setback pair without `occupied_from_hour` is
  skipped, never guessed.
- **Setpoints go only where the source had them.** `set_zone_thermostat`
  CREATES a thermostat, so writing model-wide equipped every floating plenum.
  The reader applies a setpoint to the zones named in `zone_names`, or to
  every zone only when the source gave it to every zone (`all_zones`).
- **Glazing optics travel with the U.** `fenestration_at_conductance`
  receives the recipe's optics explicitly. Missing recipe SHGC may preserve
  defensible target assembly SHGC, and that preservation is listed, not
  reported as applying source SHGC. Missing VT retains the existing behavior.

## Assembly SHGC is not pane solar transmittance (#335)

Only a single-layer `SimpleGlazing` construction supplies defensible assembly
SHGC here, and its value must be a finite number with `0 < SHGC < 1`.
`StandardGlazing.solarTransmittanceatNormalIncidence()` is a pane's solar
transmittance, NOT SHGC. We neither relabel it nor invent an assembly calculation.

The SHGC census runs before parent and sub-surface U-readability exits. Its
`from.shgc_coverage` records known/total surface counts and areas plus
`complete`; `shgc_from_surfaces` retains the known contributor count. U and VT
keep their separate reading and aggregation behavior. If any class member's
assembly SHGC is unknown, the class omits `shgc` rather than extrapolating its
known members. Named source-field omissions appear in `unreadable`.

The reader passes valid authored SHGC, or defensible target SHGC, explicitly
to the generic construction primitive. Invalid authored SHGC is REJECTED and
warned, not treated as an absent field; any subsequent target fallback is
reported as preservation. With neither available, the entire replacement
(including U and VT) is unsupported: leave the target construction unchanged
and name it in `skipped`. Applied counts include only successful assignments.
Opaque doors and generic modeling construction behavior are unchanged.

The generic primitive caches by rounded names. Before assignment, stock checks
the candidate's actual assembly SHGC against the unrounded resolved value.
A mismatch stages a fresh SimpleGlazing and Construction, never modifying,
renaming or deleting generic cached resources. Its U is the recipe's, SHGC
the resolved value, and VT the recipe's or the generic VT resolver's result
from the ORIGINAL target construction, not the collided candidate. Supported
material setters, actual properties, layers and final assignment are checked;
a failed stage names the unchanged target in `skipped`. SimpleGlazing has no
thickness field: the generic helper's inherited thickness attempt has no
effect, and the fresh path preserves that effective setup.

Older generated recipes may contain fabricated numeric SHGC or partial-class
means. Those numbers are indistinguishable from legitimate authored input:
regenerate the recipe from its source model rather than guessing retrospectively.

## A loop's NAME is not what built it (#240)

A composite builds each part under the PART's row, so its loops are named
after the part: a `splitac-dx-elecbb-nooa` recipe said `furnace-gas` and
rebuilt a gas furnace in place of DX cooling and electric baseboards. And the
name carries none of the call's `config`, so ten `per_zone` loops came back
as one shared unit. Neither was refused.

So `build_system` writes a BUILD RECORD on every air loop it returns
(`btap.modeling.hvac.build_record`, an `AdditionalProperties` feature that is
not forward-translated): the row the caller asked for, the overrides and
plant selection the call carried, and a per-call token. `hvac.py` reads it
while the loop's name still resolves to that row or one of its parts, and
keys the recipe entry by CALL, with `identified_by: 'build record'`, `config`
and `plants`. That is the one place HVAC is not collapsed by signature: two
calls are two systems, and merging them builds one where the source had two.
The reader rebuilds a recorded entry exactly, and lists zones the target
lacks in `skipped`.

A loop WITHOUT a record — a model built before the record existed, or an
older recipe — is `identified_by: 'air loop name'`, and the writer warns. The
reader REFUSES it when the row is also a composite part (it cannot tell which
was built), or when the row's default build, dry-run on a clone, makes a
different number of air loops than the source had (an override is missing).
Otherwise it builds the row's defaults and audits a warning. Do not relax
either refusal into a guess: each replaces a rebuild that looked correct.

## The measured limit, and why the first number was MISATTRIBUTED

A generated building is representative for loads, envelope and equipment
performance, and only approximately for HVAC. The historical candidate-based
generation measurement on `Office_pre-1960` landed about **21% below** the
source on site energy.

**Most of that gap is a DEFECT IN THE SOURCE MODEL, not a limit of
generating from a recipe.** This file previously said the 21% was
substitution rather than breakage, with no further account. The measurement
was right and the attribution was wrong, and the decomposition (2026-11-05)
is:

- the three `Office` archetypes carry TWO `SetpointManager:MixedAir` objects
  on the VAV loop that reference EACH OTHER — in `Office_pre-1960`,
  `Node 149` is set from `Node 155` and `Node 155` from `Node 149`. Each hop
  subtracts fan heat, so the target spirals: the simulated supply air
  averages **-48.5 C** and the reported setpoint falls below **-1000 C**. The
  DX coil chases it while terminal reheat fights back, burning **76.06 MWh**
  of cooling electricity where the rebuilt model uses **6.11**;
- correcting ONLY that manager, with every other source object untouched,
  takes the source from **1,468.43** to **1,182.12 MWh/yr** and leaves the
  generated model just **3.28%** lower. Heating unmet hours barely move
  (1854 -> 1853.25 h), which is what shows the change is not a capacity
  thaw. That is **88.1%** of the gap;
- the other 21 shipped archetypes are clean. No test or scenario reads the
  three Office models, so nothing we validate against is affected.

What remains is attributable rather than mysterious: rebuilt CV supply fans
take **250 Pa** where the source has **500 Pa** (the recipe does NOT capture
fan pressure rise — a real gap), the recipe's AVERAGED fan efficiency moves
retained exhaust fans from 0.60 to 0.711111 by design, and two heating plants
become one pump.

A generated model also carries **five Severes of its own** that the source
does not: retained `Fan:ZoneExhaust` inlet nodes are orphaned by the HVAC
teardown (issue #201). Count Severes against the source before reading a
generated run as evidence.

Open: #200 the archetype setpoint cycle, #201 the orphaned exhaust-fan nodes,
#202 the uncaptured fan pressure.

So: do not present a generated model as a reproduction of a specific
building, and do NOT quote a headline gap against a hand-built archetype as a
property of this package until the archetype's own HVAC has been read. On
this model the generated building is arguably the better one.

## The identifier scores FACTS, and the fuel is not the coil medium

`identify.py` ranks catalogue rows against the facts `classify.characterize`
produces, and four of those facts are easy to misread. Each of these was a
real defect, found 2026-11-04 by two independent agent reads of
`gagetown_coldlake_Office_pre-1960.osm`:

- **`heating_energy_types` is the fuel resolved THROUGH the plant, not the
  coil medium.** All four of that model's central loops report
  `['NaturalGas']` while their coil is a `Coil:Heating:Water` on a gas boiler.
  Scoring the fuel alone let a direct-gas burner take a "gas coil matches gas
  heating" credit on a hydronic building. `supply_heating_media` is the fact
  that carries the medium, recorded from the SUPPLY path only — a terminal
  reheat coil is not the loop's coil.
- **`cooled` is a UNION of loop and zonal cooling.** That model's four-zone
  loop has NO cooling coil; its `cooling_energy_types: ['Electricity']` comes
  from two zonal PTACs. `loop_dx_cooling` is what says whether the LOOP cools,
  and a row that does not cool the air handler is CORRECT for such a group.
- **`ventilation_sized` does NOT mean "has outdoor air".** It is true only
  when the sizing basis is `VentilationRequirement` — "a DOAS whose coil
  tempers make-up air". OA PRESENCE is `system_outdoor_air_method`: a string
  when a controller exists, `None` when none does. Conflating them meant a
  no-OA row was marked down only against a DOAS, never against an ordinary
  mixed-air loop, and building one DELETES the ventilation and the economizer
  (`set_economizer_in_model` skips a loop with no controller, so the reader
  cannot restore it).
- **`has_air_loop` is the only fact that says a group has NO loop (#220).**
  The recipe lists `air_loops: []` beside `descriptive`, and the identifier
  reads `descriptive` alone, so loop absence used to be INFERRED from the OA
  method and terminal type. A PTAC-only group of the Office archetype was
  handed a make-up-air loop, and over the catalogue a WSHP-only and a
  VRF-only building were handed DOAS composites. `hvac.py` now states the fact
  (and it splits signature groups), and the scorer is asymmetric: inventing a
  loop is −4 (an air handler and its fan energy the building does not have),
  omitting one is −1.5. A PTAC credits the `mau_ptac` family only where the
  group HAS a loop. Which rows build a loop is mirrored in
  `_LOOPLESS_FAMILIES`; `test_suggester_self_consistency.py` re-derives it
  from every row's build so the mirror cannot drift. A recipe without the
  fact keeps the old inference: absent, never defaulted.

A row that OMITS a coil field is not silent when its BUILDER defaults it:
`furnace.py` is `config.get('heating_type', 'Gas')`. `_BUILDER_COIL_DEFAULTS`
mirrors five builders and a test re-reads their source so the mirror cannot
drift. Heat-pump rows carry `heat_source` instead of a coil type, and
`composite` rows delegate to `parts` — which is why the medium is a SET.

**A compressor's electricity is not its source-loop boiler's fuel (#328).**
`source_plants.py` reads actual WSHP heating AND cooling coil connections and
VRF terminal → outdoor unit → source connections, never the classifier's
aggregate `heat_pump_source_loops` (which includes hydronic plant heat pumps
and can select only one WSHP coil). `connected_source_plants` retains
recipe-wide loop identity, per-unit role associations and completeness in
descriptions and grouping. Diagnostic names never influence scores.
Absent legacy evidence is not known-none; partial/unknown or heterogeneous
connections cannot establish a homogeneous plant match. The ground WSHP
part builds no boiler, regardless of its inherited `boiler_fuel`.
After ALL accepted groups are built, the reader checks actual associations:
the builder reuses `Heat Pump Loop`, so grouping alone is not evidence that
distinct source loops survived. Topology/plant substitutions and unknowns
are listed in `skipped` and audited. These are stock-local facts; classifier,
inventory and annual-election changes belong to #324.

**A unique fingerprint plan is built per zone.** A composed plan preflights
all parts on a clone and tears down existing HVAC only for its first part.
Ambiguous, incomplete, or alternative plans are refused, not ranked into a
system. Zonal equipment is still reconstructed only when the identified
catalogue plan actually builds it.

Adding a catalogue row to satisfy any of this is FOUR gates, not one: the
sizing sweep, the ADJUDICATED D-58 golden (never regenerated from Python, per
D-79), the catalog-generation names, and `tests/stock/`. Within `tests/stock/`,
`test_catalogue_lookalikes.py` refuses a row whose equipment fingerprint
equals another row's unless the pair is declared in
`tests/fixtures/catalogue_lookalikes.json` (#261 step 7). A declaration
records what is equivalent and authorises neither substitution nor NECB
inheritance.
