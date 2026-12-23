# LLM-composed OpenStudio web interfaces

**Goal:** a user describes an authoring task in chat; an LLM composes a
declarative form from a generated OpenStudio object library; a fixed browser
renderer displays it; edits are applied through validated model commands.
The LLM never emits or executes HTML/JavaScript and does not receive uploaded
OSM contents.

**Placement:** Python API, catalog and server in `src/btap/ui/`, a sibling of
`btap.modeling` that depends on `btap.audit` and the OpenStudio SDK only.
Browser assets ship with the Python package for this first iteration. The
boundaries can be rearranged or split after M1. This is a BTAP interface, not
an HBIX product surface.

## M1 — object catalog and static forms

- Generate a committed OpenStudio IDD catalog with a check mode.
- Catalog the first 20 authoring classes: Building, Space, ThermalZone,
  Surface, SubSurface, SpaceType, Construction, Material, Material:NoMass,
  Schedule:Constant, Schedule:Ruleset, Lights, ElectricEquipment, People,
  ThermostatSetpoint:DualSetpoint, AirLoopHVAC, PlantLoop, Boiler:HotWater,
  Fan:VariableVolume and Coil:Cooling:DX:SingleSpeed.
- Capture field IDs, types, choices, units, bounds, defaults, required flags,
  reference lists and extensible groups. Apply curated presentation overlays
  separately from generated constraints.
- Validate a versioned JSON UI spec against the catalog and render it with a
  fixed browser component set.

## M2 — model service and tool surface

- Upload OSM bytes into process-local sessions; list and inspect objects.
- Apply validated field, object and extensible-group commands, returning a
  revision, diff target and AuditLog entry. Include bounded undo/redo history
  and OSM download.
- Provide OpenAPI descriptions and stateless MCP JSON-RPC tools for catalog
  discovery, model reading and validated commands.

## M3 — chat and operating safeguards

- Add a chat pane and form canvas. The server calls a configured
  OpenAI-compatible chat-completions endpoint; the provider receives only the
  user's message and catalog metadata. Validate every generated spec before
  rendering it.
- Keep sessions ephemeral, bind to loopback by default, require a token for
  non-local binds, cap request and upload sizes, and use same-origin browser
  requests with a restrictive CSP and bounded rate limits.
- Add unit and SDK-backed model-command tests, browser automation, and a
  provider-agnostic 50-prompt spec evaluation harness.

### M3 follow-through

- The Playwright end-to-end lane covers OSM upload, chat-to-form composition,
  field edit, undo/redo and OSM download against a local OpenAI-compatible
  test endpoint. The test asserts the uploaded model marker is not sent to the
  provider.
- `scripts/evaluate_ui_prompts.py` scores precision/recall for 50 authored
  prompts against catalog-backed expected types and fields. Its corpus and
  scorer are checked offline; obtaining real model quality scores requires
  deployment provider configuration and may incur usage charges.
- API authentication, response no-store policy and bounded per-address rate
  limits are covered by focused tests. Remote binding is explicit, requires a
  long token and a trusted TLS proxy, and is documented as single-tenant.
- **HVAC template authoring (implemented):** the local UI exposes the BTAP
  `psz-gas-perzone` packaged rooftop template through the application-layer
  `btap.ui_hvac` adapter. It lists only zones with a dual-setpoint thermostat
  and no existing air-loop or zone equipment, previews the generated objects
  on a serialized model copy, and builds only after explicit confirmation.
  The confirmed build never replaces existing HVAC, is one undoable operation,
  rolls back on failure, and does not simulate the model. The adapter keeps
  `btap.ui` independent of `btap.modeling`; general HVAC topology edits remain
  separate work.
- **Plant-loop branch addition (implemented):** a separate explicit UI
  operation can connect an existing eligible HVAC component to a PlantLoop's
  supply or demand side. Candidates already connected to any plant loop are
  excluded and rechecked server-side; the OpenStudio SDK validates side/type
  compatibility and its resulting membership is verified. Preview uses a
  serialized copy, confirmation is one atomic undoable change, and equipment
  is never deleted. Air-loop rewiring, disconnection, removal and reordering
  remain out of scope.
- **Linked-object navigation (implemented 2026-12-20):** object-reference
  fields resolve to actual SDK targets and stable handles on the BTAP server.
  Selecting an owner follows a reference into an already-requested object card;
  the browser can also open it directly. Reference changes and undo/redo refresh
  the linked card. The UI labels focused single-field cards with the object type
  and property, and warns when editing a referenced object shared by multiple
  owners. This covers one-to-one references, not collections or topology walks.

### Relationship-aware child lists

Direct references are navigable, and relationship-aware lists now cover both
sides of AirLoopHVAC and PlantLoop. This is distinct from the catalog's
`extensible_group` support, which edits repeated IDD fields such as Construction
material layers; neither mechanism is a generic traversal expression supplied
by the LLM.

Implementation:

1. **Relationship metadata (implemented):** `data/relationships.json` is a
   versioned allowlist separate from the generated IDD catalog and presentation
   overlays. The UI spec can select known relationship IDs only; validation
   binds each one to its declared owner type. The LLM receives the relationship
   descriptions but never an SDK method, traversal expression, or model handle.
2. **Loop resolvers (implemented):** the four allowlisted IDs map to
   `AirLoopHVAC`/`PlantLoop` supply/demand collections. The service calls the
   SDK's `supplyComponents()` or `demandComponents()` and preserves traversal
   order. It filters structural nodes, loop/connector splitters and mixers,
   and non-HVAC objects; guards optional casts; rejects duplicate handles;
   caps lists at 500; and returns names, types, stable handles,
   supported-detail status, side and order. Membership comes from SDK
   topology, never names or all-model type searches. The SDK
   contract is documented in [`Loop.hpp`](https://github.com/NREL/OpenStudio/blob/v3.11.0/src/model/Loop.hpp#L127-L159).
   OpenStudio Application uses supply traversal in
   [`HVACSystemsController.cpp`](https://github.com/openstudiocoalition/OpenStudioApplication/blob/b37cd5872e02a83050ab04d92e4ed8d507076785/src/openstudio_lib/HVACSystemsController.cpp#L869)
   and demand traversal for terminal branches in
   [`GridItem.cpp`](https://github.com/openstudiocoalition/OpenStudioApplication/blob/b37cd5872e02a83050ab04d92e4ed8d507076785/src/openstudio_lib/GridItem.cpp#L986).
   The desktop app is a UX reference; its code and strings are not copied.
3. **List/detail renderer (implemented):** selected air and plant loops display
   connected equipment for either side in SDK order. Supported children open
   the matching generated detail card by handle when that type is included in
   the form. Unsupported children remain visible but disabled; a supported
   type with no detail card is not silently selected or replaced. Child
   property edits use existing validated commands and survive undo/redo refresh.
4. **Coverage (implemented):** SDK-backed tests compare all four lists with
   the SDK results and cover an air-loop terminal branch, plant boiler/coil
   branches, empty demand sides, an unsupported child type and one water coil
   shared between air and plant loop lists. The resolver delegates to the same
   SDK loop methods for single- and dual-duct topology; a dedicated dual-duct
   fixture remains a useful follow-up. Playwright covers list-to-detail
   navigation and edit/undo/redo; model contents are not sent to the LLM.
5. **Plant-loop branch addition (implemented):** a selected detached
   component can be previewed and added to either side of an existing
   PlantLoop. The SDK's boolean result alone is insufficient—adding a duplicate
   supply branch can report success—so the adapter first rejects membership in
   every plant loop and then verifies `supplyComponent()` or `demandComponent()`
   after the operation. Session rollback protects against a false result,
   failed postcondition or size limit. Complete system construction remains
   available only through the dedicated BTAP template operation above.
6. **Topology edits (implemented in M4):** air-loop branch/terminal edits,
   supply-side connect, disconnect and reorder, plus reviewed HVAC deletion,
   use dedicated validated operations and topology invariants. They are not
   generic field edits or ordinary list deletions.

**Progress:** M1–M7 implementation is complete: direct-reference navigation,
read-only ordered browsing, template-based HVAC addition, PlantLoop branch
connection, reviewed HVAC topology edits, the clean multi-zone template
library, expanded authoring widgets, and chat-driven spec/operation proposals
are implemented and covered by API and browser tests. M6 and M7's offline
evaluation harnesses are provider-independent. The deployment-specific model
quality thresholds remain a release check because no LLM provider is
configured in this workspace.

## Roadmap to a complete product

M1–M3 delivered a working local vertical slice. The milestones below take it
to a supported 1.0 release. Each milestone lists its scope and the exit
criteria that close it; a milestone is not done until its tests, docs and this
plan are updated. Order reflects dependencies: topology and templates first
(they define the operation model), then breadth, then chat-driven operations,
then compliance, then governance and hosting.

**Shared rules for every new operation:** dedicated command (never a generic
field or list edit); server-side eligibility re-check; preview on a
serialized copy; explicit confirmation; one atomic, undoable revision with an
AuditLog entry; postcondition verified from SDK topology (SDK booleans alone
are not trusted). If an SDK operation removes equipment or structural objects
as a side effect, preview the exact handles, require acknowledgement, and
reject confirmation if the effects have changed. Add an SDK-backed API test
plus a Playwright workflow.

### M4 — HVAC topology editing (complete)

1. **Demand-side and shared equipment:** connect a water coil already on an
   AirLoop to a PlantLoop demand side; verify the air connection survives,
   undo/redo restores both sides, and a second plant connection is refused.
2. **AirLoop zone terminals:** add a zone to an AirLoop with a chosen terminal,
   replace its existing branch, and disconnect it. Replacement requires an
   explicit move confirmation. Since `removeBranchForZone()` can delete the
   existing terminal, preview returns the exact removed-object inventory and
   confirmation is bound to that inventory; stale effects are rejected.
3. **AirLoop supply components:** connect an eligible component at a selected
   supply node, report SDK traversal order, move it to another node, and
   disconnect it while retaining the component.
4. **PlantLoop disconnection:** remove a component from either side while
   retaining it in the model. Any nodes or connections also removed by the SDK
   are listed and acknowledged before confirmation.
5. **Delete with dependents:** list every object the SDK will remove and
   require separate acknowledgement before deleting detached HVAC equipment.
6. **Coverage:** use a dedicated dual-duct fixture and edit zone-equipment
   heating/cooling priorities while preserving unique active priorities.

**Implementation:** dedicated preview/apply routes, adapter postconditions,
server-side eligibility checks, exact removed-handle confirmation, bounded
effect inventories, atomic history/undo/redo, and browser panels are in place.
PlantLoop disconnection uses `StraightComponent.removeFromLoop()` and verifies
the equipment remains in the model; the SDK branch-removal behavior for an
AirLoop zone terminal is disclosed rather than hidden.

*Exit:* a user can build, rewire and dismantle a simple air and plant system
through the UI without generic edits, and every operation passes the shared
rules above.

**Tests:** SDK-backed API cases cover the operations, topology postconditions,
stale-preview refusal, component retention, deletion confirmation, and
undo/redo. Playwright workflows cover shared-coil PlantLoop connection and
AirLoop zone replacement with required removal acknowledgement. The UI API and
browser suites pass with no EnergyPlus runs.

### M5 — BTAP template library

1. Offer templates from `btap/modeling/hvac/data/systems.json` (127 entries),
   but only those whose committed catalogue sweep verdict in
   `tests/fixtures/system_simulation_status.json` is clean, so the UI never
   offers a system known to size badly.
2. Generalize the adapter from `psz-gas-perzone` to parameterized templates:
   multi-zone selection (VAV, DOAS, MAU), template options (fuel, chiller and
   heat-pump variants) and plant-sharing choices.
3. Show eligibility reasons per zone (missing thermostat, already served).
4. Replace existing HVAC only as an explicit operation that lists what will be
   removed; reuse the BTAP teardown path rather than UI-side deletion.
5. Preview summarises loops, equipment counts and zones served, bounded in size.

*Exit:* every clean catalogue system can be built for an eligible zone set,
with tests over a representative sample from each family.

**Tests:** SDK-backed tests cover each template family and its eligibility
failures, multi-zone operation, explicit replacement and undo/redo; Playwright
covers selecting, previewing, confirming and undoing a representative
multi-zone build. `python` runs these without simulation. `verify-sweeps`
continues to re-run the serial catalogue and authored-sample EnergyPlus
sweeps, so only systems that size cleanly remain available.

**Implementation status:** the runtime reads a packaged allowlist generated
from the committed clean sizing verdict; CI checks that generated file against
the current catalogue and receipts. The API exposes all approved variants,
eligibility reasons, multi-zone selection, explicit control zones for shared
systems, plant reuse/new-loop choice, exact replacement effects and bounded
added-object details with complete counts. SDK-backed API tests preview one
clean template from every family and exercise multi-zone build, replacement,
stale-preview refusal, undo and redo. The Playwright workflow covers a
multi-zone build and undo/redo; the browser suite passes.

### M6 — Catalog breadth and widgets (implementation complete)

1. Extend the catalog from 20 to the authoring core: load definitions
   (`LightsDefinition`, `ElectricEquipmentDefinition`, `PeopleDefinition`),
   `DesignSpecification:OutdoorAir`, `SizingZone`/`SizingSystem`/
   `SizingPlant`, `BuildingStory`, ZoneHVAC equipment, coils, fans, pumps,
   chillers, setpoint managers and construction subtypes.
2. Widgets: schedule ruleset editor (day/week/rule priorities), daily profile
   chart, autosize/autocalculate toggles, unit display in SI with optional IP,
   read-only computed values (floor area, zone volume, sizing results).
3. Overlays for each new class, authored independently of OpenStudio
   Application strings.
4. Large-model handling: server-side search and paging for object lists;
   the LLM still receives catalog metadata only.

*Exit:* the 50-prompt evaluation is extended to the new classes and keeps
field recall ≥ 0.95 and precision ≥ 0.90 on the selected deployment model.

**Tests:** `lint` checks generated catalog output for drift; `python` tests
schema/type validation, representative fields and references for every new
class, widget behavior (including schedule priority and units), and paging
without loading the entire model into a response. Browser tests exercise each
new widget family. The offline prompt evaluation checks expected types,
fields and invalid-spec rejection without requiring a provider key; live
quality scores are a manual/provider-configured release check.

**Implementation status:** the SDK 3.11.0 catalog contains 61 curated object
types, with authored overlays for the added authoring families. Generated
output passes the drift check. Numeric fields flagged by the IDD render
Value/Autosize/Autocalculate controls, and API validation accepts the SDK
special values. Object pickers query the server by type and search term, load
100 results at a time, and retain the current selection across pages and
searches. Schedule editing includes daily interval add/edit/remove with a
profile chart and ScheduleRuleset priority controls; concurrent edits are
serialized until the refreshed schedule is rendered. SI/IP fields and
read-only Space/ThermalZone geometry and sizing summaries are implemented.
The 50-prompt spec corpus now covers all 61 catalog types, and offline tests
score type/field precision and recall plus invalid-spec handling. The
configured-deployment precision/recall thresholds remain a release check;
this workspace has no provider configuration.

### M7 — Chat-driven operations (implementation complete)

1. Let the LLM *propose* operations (template build, plant/air connection,
   disconnect) as structured proposals rendered as preview cards; nothing
   mutates without a user click.
2. Spec patching so a follow-up message edits the current form instead of
   regenerating it.
3. Decide and document the model-context policy: whether bounded,
   user-approved summaries (names and types, never full OSM) may be sent to
   the provider so it can resolve "the second-floor zones".
4. Expose the same operations through MCP and OpenAPI with identical
   validation.
5. Extend the evaluation set with operation proposals and refusal cases.

*Exit:* operation proposals are validated, never self-applied, and scored by
the evaluation harness.

**Tests:** provider-contract tests assert model contents are not sent, invalid
proposals are rejected, and a proposal leaves the model revision unchanged
until the user confirms; confirmation and cancellation are covered in
Playwright. Spec-patch tests cover stale revisions and unknown fields. The
offline evaluation corpus checks operation selection and refusal cases.
These run in `python`; live-provider evaluations remain opt-in and never
block ordinary CI.

**Implementation status:** a versioned operation-proposal schema and strict
validator reject unknown keys and templates outside the clean catalogue.
Chat Completions and Bedrock composition, `/api/ui/propose`, MCP
`propose_operation`, OpenAPI documentation, and the browser proposal card are
wired. The provider receives only the user's prompt and clean-template
metadata, never model contents or target identities; the user selects targets,
previews and confirms in the UI. Proposals can configure an existing panel but
cannot apply changes. API tests confirm the model revision and objects remain
unchanged, and Playwright covers configure and dismiss. Declarative form
patching rejects stale revisions and unknown fields. A 16-prompt offline
operation corpus covers all eight proposal outcomes, including unsupported
requests; its evaluator reports operation/template accuracy and refusal
precision/recall. Deployment-model scores remain a provider-configured release
check.

### M8 — Compliance and simulation integration

1. Run the NECB preflight gates from the UI and map each failure (unresolved
   space type, undeterminable storey count, missing thermostat, ground-floor
   inputs) to the objects and forms that fix it.
2. Submit `btap-compliance` runs as queued background jobs that respect the
   engine/suite slot limits; never run simulations inside a request.
3. Display the compliance report, conditional AHJ outcomes and audit trail,
   linking cited objects back to their forms.
4. Keep edits and compliance separate: the UI never relaxes a gate.

*Exit:* a user can take an untagged model through gate fixes to a completed
compliance report without leaving the UI.

**Tests:** `python` covers every preflight-to-form mapping and queue lifecycle
with a stub subprocess, including queue saturation, cancellation, failure
reporting and duplicate coalescing. Existing slot tests cover lock inheritance
and release. `verify` adds a small real SDK/EnergyPlus compliance workflow
from a refused input through a completed report; it must use the repository's
engine-slot mechanism and must not run in a separate concurrent simulation
job.

**Status: implemented and verified (2026-12-20).** The application-layer
`btap.ui_compliance` adapter accepts bounded EPW/DDY uploads, maps storey,
thermostat, space-type and ground-floor preflight failures to catalog-backed
object forms, and runs preflight with `simulate="none"`. A full CLI job is
queued in one worker, runs in an isolated subprocess, supports cancellation
and duplicate coalescing, and returns bounded report/audit data with object
links. Submission requires a passing preflight for the exact model revision,
weather files and options; edits or changed weather require a fresh preflight.
The CLI's Local backend continues to hold the existing EnergyPlus engine slot.

The browser exposes weather upload, edition/storey options, preflight fixes,
job status/cancel, conditional AHJ details, full report data and linked audit
entries. API/queue tests use a stub subprocess, and Chromium covers the full
upload-to-report-to-form-navigation path with a fake adapter. The
`TestComplianceEngineIntegration` verify-lane test also passed with a real
annual EnergyPlus run from a refused missing-storey model to a completed
report. CI enables that test only in `verify` through
`BTAP_UI_COMPLIANCE_VERIFY=1`.

### M9 — Governance, API contract and accessibility

1. Author the D-NN decision for the UI subpackage and adapter boundary, and
   update `CLAUDE.md`'s subpackage wording.
2. Pin `btap.ui` public names in `tests/test_public_api.py`; version the UI
   spec schema with a migration path.
3. English/French labels and messages through an overlay translation layer.
4. WCAG 2.1 AA review: keyboard navigation, focus management for preview and
   confirm flows, screen-reader labels, contrast.

**Implementation:** D-126 records the code-neutral service/adapter boundary;
the existing root guide already names all seven subpackages, and the UI guide
now documents the API, migration, translation and accessibility contracts.
`btap.ui.__all__` remains pinned, including the new `migrate_ui_spec` API.
Version 2 is current; version 1 remains accepted and is upgraded on composition
and patching. English/French overlays cover authored UI copy and supported
catalog labels/sections, while official IDD field names remain unchanged.
Keyboard tests cover the skip link, focus ring, language selector and preview
summary focus; the contrast test checks the authored text/focus palette.

**Status:** implemented and validated locally. Ruff, import-linter, the UI and
public-API suites and the full Playwright browser suite pass. The first browser
run caught two M9 regressions, both fixed: the schedule-rule Move up/down
buttons had been given the "Remove" accessible name, and the empty
conversation log had zero height. Manual screen-reader and WCAG review remains
a release check; automated tests do not establish full conformance.

**Tests:** `decisions` checks the UI decision and generated decision outputs;
`python` pins `__all__`, schema-version migration and translation completeness,
and runs browser keyboard/focus/screen-reader assertions plus automated
contrast checks. Keep manual screen-reader and WCAG review findings as a
release checklist; automated checks do not prove full conformance.

### Delivery strategy: web first, desktop later

The concept is proven as a web application before any desktop packaging
(direction 2026-12-20). The browser client and Python service already exist,
so a hosted web deployment tests the product with users without also taking
on WebView differences, native installers and per-OS SDK bundling. A desktop
build is a later packaging milestone (M11) that wraps the same client and
service; it must not become a second UI or API.

To keep that wrapping cheap, M10 onward holds these desktop-ready rules:

- the client uses same-origin relative API paths only and no browser-only
  features the desktop WebViews lack;
- opening and saving models goes through the API, not browser downloads
  alone, so a desktop shell can substitute native file dialogs;
- the service can run as a local sidecar: loopback-only, an ephemeral port, a
  per-launch token handed to the client, a single machine-readable ready line,
  and shutdown when its parent process exits.

The one desktop risk worth testing early is bundling the OpenStudio SDK (and
EnergyPlus, if simulation ships) as a sidecar on Windows and Linux. M10
includes a throwaway spike for it; the result decides whether M11 proceeds
with Tauri.

### M10 — Hosted web deployment and desktop readiness

1. Persistent session storage and resumable sessions, replacing process-local
   state; per-session worker isolation for SDK memory.
2. Organization sign-in (OIDC) replacing the single bearer token; per-user
   authorization and audit retention.
3. Container image, health checks, metrics, structured logs and capacity
   limits derived from measured SDK memory, not serialized size alone.
4. Provider configuration with documented data-residency choice (for example
   the Canada-only Sonnet profile versus Global profiles).
5. Security review of the complete surface, including uploads, LLM output and
   operation endpoints.
6. Desktop readiness: the sidecar launch mode above, plus a throwaway spike
   that bundles the service with the OpenStudio SDK on Windows and Linux and
   records size, start time and failures.

*Exit:* a staging deployment passes the security review and a load test at
the target concurrent-user count, and the sidecar spike has a recorded
go/no-go for M11.

**Implementation (2026-12-20):**

- *Sign-in and isolation.* `BTAP_UI_AUTH_MODE=proxy` trusts a user identity
  header only from an OIDC-authenticating reverse proxy, proven by a shared
  proxy token, and binds each session to its uploader. Another user's session
  is indistinguishable from an unknown one over HTTP and MCP; a per-user
  session cap applies. OIDC itself stays in the proxy (for example
  oauth2-proxy), so the service carries no token-validation code.
- *Persistence and resume.* `BTAP_UI_STATE_DIR` saves each session's model,
  revision, owner and audit trail atomically after every change (rolling the
  change back if the save fails), restores them on start and still expires
  them. `GET /api/models/{id}` lets a reloaded tab resume. Undo/redo history
  stays in memory.
- *Operations.* `/ready` (catalog, writable state), token-protected
  Prometheus `/metrics`, `X-Request-Id` on every response, and
  `BTAP_UI_LOG_FORMAT=json` access logs without query strings or bodies.
- *Provider residency* is documented in the UI README: use an in-region model
  ID; cross-region profiles may process prompts outside Canada.
- *Desktop readiness.* `btap-ui --desktop` binds loopback on an ephemeral
  port with a per-launch token, prints one JSON ready line and exits when stdin
  closes; the client takes the token from the URL fragment and strips it.

**Linux sidecar spike (2026-12-20, throwaway, not committed).** PyInstaller
`--onedir` of the UI server plus the SDK's Python bindings: built in 10 s,
311 MB on disk (87 MB gzip), SDK libraries resolved inside the bundle, ready
line in 0.1 s with a clean environment, first OSM upload 0.5 s, about 229 MB
resident after loading the SDK, clean exit on stdin close. It excluded
EnergyPlus and the HVAC/compliance adapters. **Linux: go.** Windows has not
been tried and remains the open half of the spike. The
`.github/workflows/ui-sidecar-windows.yml` job builds a native Windows
`--onedir` bundle, checks SDK model construction from the frozen executable,
and exercises the desktop readiness, authenticated API, packaged browser
assets and parent-pipe shutdown from outside the checkout. Pushes to
`ui-windows-sidecar-pilot` run it before the workflow is available for manual
dispatch from the default branch. The Windows result depends on that run.

**Still open for the M10 exit:** per-session worker processes for SDK memory
isolation; a container image and staging deployment behind the OIDC proxy;
measured memory capacity and a load test; audit-retention policy; the full
security review; and a successful run of the Windows sidecar spike.

**Tests:** `python` covers OIDC claim handling, tenant/session isolation,
authorization failures, persistence recovery and provider configuration with
test doubles. Add a deployment-workflow integration job for staging health,
TLS/proxy assumptions, session isolation and bounded load; run it on manual
dispatch or release candidates, not as a simulation-heavy per-PR job. Record
the target load and measured memory ceiling before claiming capacity.

### M11 — Desktop packaging (Tauri; Windows and Linux)

Starts only after the web pilot is stable and the M10 sidecar spike is a go.
Tauri wraps the unchanged web client and launches the Python service as a
bundled sidecar in its desktop mode.

1. Windows: WebView2 (bootstrapper in the installer when absent), MSI/NSIS
   installer, code signing to avoid SmartScreen warnings; loopback binding
   avoids firewall prompts.
2. Linux: WebKitGTK, whose version varies by distribution; AppImage first,
   `.deb` second. Run the browser suite under Playwright's WebKit as well as
   Chromium to catch engine differences.
3. Native open/save dialogs through the existing model API; the sidecar exits
   when the window closes.
4. Per-OS CI build of the sidecar (SDK native libraries cannot be
   cross-compiled), and a smoke test of each installed package.

*Exit:* on Windows and Linux an installed build opens an OSM, edits it through
a composed form, saves a copy and leaves no sidecar process behind.

**Tests:** the existing browser suite against WebKit; a packaged-sidecar smoke
test per OS in a release workflow (not per PR, because of bundle size).

### M12 — 1.0 release

1. User guide and contributor docs; sample workflows in `README.md`.
2. Release notes, `canmet-btap[ui]` extra and supported-browser list.
3. Pilot with internal users; record and close blocking findings.

*Exit:* pilot findings closed and 1.0 published.

**Tests:** `python` builds and installs the wheel outside the checkout, checks
the optional UI dependencies and packaged browser/catalog assets, then runs a
headless smoke workflow against the installed package. The release checklist
requires the supported-browser matrix, clean generated artifacts, a successful
staging deployment, and pilot acceptance; the pilot itself is not a CI test.

### Test-to-CI map

The mapping below uses the repository's current workflow jobs where they fit;
items marked **add** require wiring into CI as the milestone is implemented.

| CI job | UI test responsibility |
|---|---|
| `lint` in `test.yml` | **Add:** deterministic generated UI catalog `--check` and fast schema/spec checks that need no SDK. |
| `python` in `test.yml` | SDK-backed UI/API and topology/template tests, normal Python suite, Playwright UI workflows, provider-free prompt evaluation, import/lint checks and installed-wheel smoke. No EnergyPlus simulations. |
| `verify` in `test.yml` | Real compliance/UI integration tests requiring EnergyPlus, as part of the existing SDK/engine-required suite. Use the job-slot mechanism; do not start a parallel UI simulation. |
| `verify-sweeps` in `test.yml` | Existing serial catalogue and authored-sample sweeps; establishes which templates are safe to offer. |
| `decisions` in `decisions.yml` | D-126 and its generated outputs are covered by the existing path-unfiltered decision-source and drift checks. |
| Deployment workflow **(add in M10)** | Staging integration, OIDC/session isolation, deployment health and bounded load tests; manually dispatched or release-candidate only. |

`verify`, `verify-sweeps`, and the browser suite have different resource
profiles. Keep EnergyPlus and sweep work serialized as required by the
repository's test guidance; do not make a UI test suite launch its own engine
work outside those lanes.

## OpenStudioApplication reference

Use the desktop application's layouts and interaction patterns as a design
reference, not as code to port. The upstream `OpenStudioApplication` repository
uses [`LICENSE.md`](https://github.com/openstudiocoalition/OpenStudioApplication/blob/b37cd5872e02a83050ab04d92e4ed8d507076785/LICENSE.md),
a permissive BSD-style license with additional conditions, including a
restriction on using the OpenStudio trademark for modifications and derivative
works. Do not copy its source or translated strings into BTAP; independently
author labels and layout overlays.

Reviewed the following source at
[OpenStudioApplication commit `b37cd587`](https://github.com/openstudiocoalition/OpenStudioApplication/tree/b37cd5872e02a83050ab04d92e4ed8d507076785):

- `SpacesTabController.cpp` splits Spaces into Properties, Loads, Surfaces,
  Subsurfaces, Interior Partitions and Shading views. `SpacesSpacesGridView.cpp`
  groups story, thermal-zone, space-type, default-set and floor-area
  assignments separately from airflow data. Its object references are
  drag/drop choices; the web equivalent is a typed reference picker.
- `ThermalZonesGridView.cpp` groups the main table around HVAC systems, cooling
  sizing and heating sizing, with schedule/loop relationships represented as
  selectable references. The current IDD catalog exposes core
  `OS:ThermalZone` fields, not every computed sizing parameter shown in the
  desktop grid; those derived values remain a catalog gap.
- `ConstructionsView.cpp` uses a model-object list and a type-specific detail
  inspector. `ConstructionInspectorView.cpp` presents a name, standards
  information and an outside-to-inside material stack with a library drop
  target. Separate inspectors exist for special construction subtypes. The
  current web layer stack is the closest matching interaction; special
  subtypes and standards metadata are not yet catalogued.
- `LoadsTabController.cpp` organizes the Loads tab by load object families.
  `LightsInspectorView.cpp` groups name and lighting power modes together,
  followed by radiant/visible fractions and return-air fraction. The current catalog
  includes the `Lights` instance but not its `LightsDefinition`, so the power
  editor is a known extension point rather than a surveyed equivalent.

These are interaction and grouping observations, not copied layouts or
labels. The initial Space and ThermalZone overlays already separate identity,
assignments/controls, conditioning and geometry; Construction retains its
layer-stack widget; Lights remains an assignment/operation view until
`LightsDefinition` is added.

### Desktop-style web workspace (2026-12-21)

Pilot feedback found the chat-first page unusable: after loading a model the
canvas stayed empty until the user asked for a form. Use the
[interface guide](https://openstudiocoalition.org/reference/openstudio_application_interface/)
and the pinned upstream `OSDocument.hpp` and `MainRightColumnController.cpp`
as references for an independently authored web port of the workflow:

- The left rail follows the desktop workflow order. The center has category
  tabs and a filterable, paged object table. Constructions separates
  construction sets, constructions and materials.
- The right rail had **My Model**, **Library** and **Edit**; it was later
  replaced (#415) by one properties panel that slides in on the right and
  narrows the center. Selecting a row, a tree item, a 3D surface or an HVAC
  diagram component opens its catalog-backed inspector there, and Library
  moved to a header **Object actions** dialog. Reference links and loop relationships
  navigate to the corresponding object. Library exposes curated, approved
  local components; it does not imply an online BCL connection or spreadsheet
  multi-edit. Drag-and-drop remains limited to the supported preview-backed
  material-to-construction and detached-equipment-to-plant-loop operations.
- The browser does not show chat. The composition API remains available for
  later integration. Existing HVAC operations live in the HVAC Systems
  workspace; NECB compliance has its own entry when configured.

For HVAC editor parity, start with `btap.modeling.model_hvac_diagrams` via the
application-layer adapter. Put the loop diagram in the center and use stable
object handles to open selected equipment in **Edit**. The diagram supports
only the reviewed detached-equipment-to-plant-loop drop operation; other
topology changes continue through their existing preview-and-confirm controls.

### Workflow parity milestones

These are web authoring milestones, separate from the hosting and packaging
milestones above. The pilot has integrated W0-W15 and the core W16
workflows. W16 object actions cover an explicit, test-backed type allowlist; online BCL is deferred. The table
follows the desktop rail order, not implementation priority.
Use the pinned upstream controller, view and interface guide for each section's
interaction contract.
Match the task flow, not Qt source, branded artwork or visual pixels. Chat
stays out of the acceptance flow.

| Milestone | What must work in the browser | Exit test |
|---|---|---|
| W0 — Workspace shell | Open an OSM, navigate workflow and category tabs, select an object, inspect and edit it, undo/redo, and download an OSM copy. Keep My Model, Library and Edit distinct. | Playwright completes that flow without a provider, using both the keyboard and pointer; reopen the downloaded OSM and verify the edit using the SDK. Check English/French labels and narrow layouts. |
| W1 — Site | Edit supported site/location inputs and assign weather; distinguish attached files from a location name. | Open a fixture, change the location and replace weather, verify the round trip, and refuse a malformed weather file without changing the model or its valid weather assignment. |
| W2 — Schedules | Give rulesets a dedicated editor: default day, calendar rules, weekday/date applicability, rule precedence, and a daily profile chart with a keyboard-editable time/value table. Show schedule type limits and where a schedule is shared. Reuse the current rule-priority and interval editors. | Create and edit a weekday rule with a date range; reorder overlapping rules and verify which day profile wins on representative dates. Add, move and remove intervals; reject duplicate times and out-of-range values. Undo/redo, reopen the OSM, and verify a linked load still uses the edited schedule. |
| W3 — Constructions | Implement construction sets, constructions and materials as separate subtabs. Edit default-set assignments and ordered layer stacks. | Assign a set, reorder/replace a layer and inspect a referenced material. Verify order and assignments after reopen; refuse an incompatible layer and leave the original intact. |
| W4 — Loads | Separate load definitions from instances; edit supported power/density modes, fractions, and schedule assignments. | Edit a shared lighting definition, verify both instances still reference it, then edit one instance's schedule without changing the other. Exercise invalid units and fractions. |
| W5 — Space Types | Provide a comparison grid for space types and assigned loads, schedules and construction defaults. Add confirmed multi-edit only for explicitly supported fields. | Assign a load/default to selected rows, verify unselected rows are unchanged, and verify undo and reload. An incompatible selection must not partially apply a batch. |
| W6 — Geometry | Show a model overview and selectable floor/surface geometry; distinguish computed geometry from supported edits. | Select geometry in the view and verify the matching SDK handle in Edit. Edit a supported property and verify that area/volume and adjacency are preserved; unsupported geometry edits are not offered. |
| W7 — Facility | Edit building and story properties and show the hierarchy without exposing generated or internal objects as normal controls. | Rename a story and change a supported building property; confirm the story's spaces remain attached after save and reopen. |
| W8 — Spaces | Provide Properties, Loads, Surfaces and Subsurfaces views for each space. Show inherited defaults separately from explicit assignments. | Navigate from a space to its zone, surface and load. Reassign a space type, verify effective defaults, and confirm the change does not alter other spaces. |
| W9 — Thermal Zones | Provide a comparison grid for HVAC, heating/cooling sizing and thermostat assignments; open connected equipment in Edit. | Change a sizing field and thermostat schedule, verify references and sizing values on the selected zone, then undo and reopen. Leave unselected zones unchanged. |
| W10 — HVAC Systems | Put the existing BTAP air/plant loop diagrams in the center. First make their components selectable by handle in Edit; then connect supported zone, supply and plant operations to the existing preview/confirm flow. | Select components on real air and plant loops, edit a supported property, and verify that the diagram and inspector refresh after edit and undo. Preview and cancel a topology change without mutation, then confirm one and verify SDK connections, audit entries and undo. |
| W11 — Output Variables | Browse and configure supported output requests without silently duplicating requests. | Add a variable at a specified reporting frequency, refuse an invalid request, and verify the saved OSM contains one correctly configured request. |
| W12 — Simulation Settings | Edit supported run-period and timestep settings with clear units and limits. | Round-trip a run period and timestep, refuse invalid settings, and verify the accepted values reach the simulation input in the engine lane. |
| W13 — Run Simulation | Queue, monitor and cancel a run without blocking the browser. Keep native simulation separate from NECB compliance. | Playwright exercises queue, failure and cancellation with a stub; the `verify` lane proves one real local run with the engine slot. A failure must not look like a completed run. |
| W14 — Results Summary | Show run status, diagnostics and the supported results for the selected run and model revision. | Open results from a known run, compare displayed units and totals with the saved engine outputs, and verify failed and stale runs do not appear current. |
| W15 — NECB Compliance (BTAP) | Preserve weather setup, preflight fixes, queued runs and report/audit links inside the new shell. | The browser links a preflight finding to Edit and returns to rerun preflight; stubbed job tests and the existing real-engine verification lane cover completion and report links. |
| W16 — Library and object actions (cross-cutting) | Add a browsable, approved component library and typed insertion targets. Add, duplicate, delete and purge only where dependency previews and undo are supported. Drag-and-drop is a shortcut to existing preview/confirm operations; online BCL remains a separate delivery choice. | Insert a known library component through a compatible target with pointer and keyboard; refuse an incompatible target. Preview a purge on a fixture with used and unused objects, confirm only unused objects disappear, and undo it. |

Each milestone closes only after the actual browser entry point is exercised,
the affected SDK/model state is checked (including save/reopen for edits), and
the negative case is covered. Record the fixture and test names in the pilot
checklist; verify keyboard focus and layout in the browser. Use stubbed jobs
for routine UI CI and real EnergyPlus only in the engine lane. A visible
placeholder is not completion. The desktop Ruby Scripts tab is
out of scope under the product's Python/SDK boundary.

**Status (2026-12-22):** W0's no-chat workspace shell, workflow navigation,
catalog-backed object inspector, pointer/keyboard navigation, undo/redo,
download/reopen, English/French labels and narrow viewport are covered by
Playwright. The workflow slices are integrated on `ui-windows-sidecar-pilot`,
including W6 geometry browsing and the W13 real-engine acceptance test. W2
interval add/move/remove and linked-load save/reopen acceptance is complete.
The acceptance coverage includes:

| Milestone | Fixture and tests (under `tests/ui/`) |
|---|---|
| W1 Site | `test_browser_site.py`: update location properties and attach weather files, including invalid-file refusal. |
| W2 Schedules | `test_schedule_intervals_add_move_remove_validation_and_undo` and `test_download_and_reopen_preserves_schedule_reference_on_load` in `test_browser_schedules.py`: browser add/move/remove, duplicate/out-of-range time refusal, undo, downloaded OSM reopen, and linked Lights schedule preservation. Model-level tests cover overlapping and year-wrapping rules. |
| W3 Constructions | `test_browser_constructions.py`: default construction sets and layered assemblies exercise assignment, save/reopen, linked-material inspection, and refusal without partial mutation. |
| W4 Loads | `test_browser_loads.py`: two lights share a definition while keeping independent schedules; the browser exercises calculation modes, units, fractions, undo and save/reopen. |
| W5 Space Types | `test_browser_space_types.py`: compare assigned loads/defaults, confirm a multi-row assignment and verify undo and unaffected rows. |
| W6 Geometry | `test_ui_geometry.py`, `test_browser_geometry.py`, and `test_geometry_drawing_opens_safe_surface_editor_and_saves` in `test_browser_e2e.py`: use synthetic OpenStudio spaces and adjacent faces to verify building-relative geometry, story and boundary filters, drawing-to-inspector selection, and a saved name edit that preserves area, volume and adjacency. Vertex and topology edits are not offered. |
| W7 Facility | `test_browser_facility.py`: browse the Building tree (building → stories → spaces → surfaces → sub-surfaces) by mouse and keyboard and edit supported properties without losing space relationships. |
| W8 Spaces | `test_browser_spaces.py` and `test_ui_spaces.py`: inspect properties, loads, surfaces and subsurfaces; follow object links; validate and undo space-type reassignment. |
| W9 Thermal Zones | `test_browser_thermal_zones.py`: compare HVAC/sizing/thermostat assignments, edit linked objects, and verify undo and unaffected zones. |
| W10 HVAC | `test_select_air_and_plant_components_edit_property_refresh_and_undo` verifies real OpenStudio AirLoopHVAC and PlantLoop component names in SVG tooltips, the component list, inspector and SDK model after edits and undo. `test_plant_topology_preview_cancel_confirm_audit_and_undo` verifies a real plant connection's preview/cancel/confirm, SDK membership, audit entry and undo. |
| W11 Outputs | `test_browser_outputs.py`: add output-variable requests, reject invalid/duplicate inputs and verify saved model state. |
| W12 Simulation Settings | `test_browser_simulation_settings.py`: round-trip run-period/timestep settings, reject invalid values and verify downloaded OSM contents. |
| W13 Run Simulation | `test_browser_simulation_workflow.py` and `test_ui_simulation.py`: stubbed queue, progress, failure, cancellation and ownership. The verify lane submits `5ZoneNoHVAC.osm` with the Toronto CWEC2020 EPW/DDY through the native API and checks that EnergyPlus completes cleanly and receives the configured run period and timestep. |
| W14 Results Summary | `test_ui_simulation_results.py`, `test_browser_results.py`, and `test_spaces_library_and_simulation_workflows_are_wired_to_the_shell`: retained run history is owner-checked and revision-bound; only successful jobs expose bounded results; energy and unmet-hour units, unavailable values, stale model revisions, loading/errors and selection are covered. |
| W15 NECB Compliance | `test_ui_compliance_acceptance.py` and `test_browser_compliance_acceptance.py`: fatal preflight refusal, editable remediation and fresh-preflight requirement, queued conditional report/audit, linked-object navigation, foreign-session denial and failed-job presentation. Uses an injected CLI adapter, with no EnergyPlus run in the browser tests. |
| W16 Library and object actions | `test_browser_library.py`, `test_object_actions_api.py`, and `test_browser_hvac.py::test_plant_topology_preview_cancel_confirm_audit_and_undo`: curated library insertion, material-to-construction drag preview, typed-target refusal, Material, Schedule:Constant and Construction duplication (shared references preserved), non-mutating preview, stale-confirmation refusal, safe delete and orphan purge of unreferenced Material and Schedule:Constant objects, consolidation of field-identical Materials with every rewired Construction layer previewed and verified, detached equipment-to-plant-loop drag preview, and undo. Other object types are refused until their clone/removal/rewire effects are proven by SDK-backed tests; online BCL is deferred. |

## Current implementation boundary

The first implementation is a working vertical slice, not a production-hosted
multi-user platform. Sessions are process-local, edits are applied one command
at a time, and LLM use requires deployment-supplied endpoint/model/key
configuration. The provider integration is separate from the current browser
workflow; the composition API can use an OpenAI-compatible endpoint or the
AWS CLI `bedrock-cli` provider.
The CLI server caps serialized models at 50 MiB, total undo/redo snapshots at
50 MiB per session, and remote binding at one session; it expires idle
sessions with a background TTL reaper. External deployment still requires a
long bearer token and a trusted TLS-terminating reverse proxy.

### Live prompt evaluation (2026-12-20)

The initial 50-prompt run on Bedrock `ca-central-1`,
`mistral.mistral-large-2402-v1:0`, scored field recall 0.949 and precision
0.652, with 44/50 cases at full field recall. The system prompt was then
tightened to request only explicitly relevant fields, and catalog descriptions
and field sections were passed to the model. The same Mistral run improved to
recall 0.964, precision 0.778, and 48/50 full-recall cases, with no invalid
specs.

The tuned prompt was also run on Amazon Nova Lite (`ca.amazon.nova-lite-v1:0`)
for the same 50 cases: field recall 0.841, precision 0.542, object-type recall
0.823, object-type precision 0.962, 38/50 full-recall cases, and four invalid
specs. Claude Haiku 5.5 was smoke-tested but AWS denied access due to the
account's Marketplace eligibility; no evaluation was run for it.

Opus 5.5 was used once as a prompt-design teacher to draft four compact,
contrastive examples for reference-only versus linked-object-property
requests, requested multi-field connections, and excluding unrequested
comfort schedules. The examples use new wording, not evaluation prompts, and
their UI specs are validated against the catalog before inclusion in requests.
With these examples, Mistral scored recall 0.957 and precision 0.874, with
47/50 full-recall cases and no invalid specs. Nova scored recall 0.891 and
precision 0.891, with 42/50 full-recall cases and two invalid specs. Compared
with the same prompt without examples, field precision rose by 0.096 for
Mistral and 0.349 for Nova; recall changed by -0.007 and +0.050 respectively.

Mistral used its direct in-region model ID. Nova used the Canadian `ca.` system
inference profile, whose destinations include both `ca-central-1` and
`ca-west-1`; it stays within Canada but is not single-region processing.
Claude Opus 5.5 (`global.anthropic.claude-opus-5-5`) then scored recall 0.978,
precision 0.951, object-type recall/precision 1.0, 47/50 full-recall cases and
zero invalid specs. This is the best measured quality, but the Global profile
may process prompts outside Canada and is unsuitable where Canadian residency
is mandatory. The `ca-central-1` request region does not constrain a Global
profile's inference location. With the examples, Opus scored recall 0.986,
precision 0.971, 48/50 full-recall cases and zero invalid specs. Compared to
its no-example baseline, recall improved by 0.008 and precision by 0.020; it
gained one full-recall case.

Claude Sonnet 5.5 (`ca.anthropic.claude-sonnet-5-5`) with the same examples
scored field recall 0.986, precision 0.965, object-type recall/precision 1.0,
48/50 full-recall cases and zero invalid specs. Its Canada-only profile can
route to either `ca-central-1` or `ca-west-1`.

Mistral and Opus do not support the same JSON response controls: Mistral via
Converse has no JSON mode, so the adapter extracts an object from fenced/prose
replies before schema validation. Opus 5.5 and Sonnet 5.5 reject `temperature`,
which the adapter omits for these models. The adapter recovers from prose/fences before
schema validation, so unparseable model responses are still counted as
evaluation failures rather than silently accepted.

### Session memory observations

RSS was measured in this devcontainer after importing the OpenStudio SDK, not
as a production capacity test. The SDK-ready baseline varied from about
240–261 MiB. Typical `variant_mockups` fixtures (about 722–862 KiB) added
roughly 5.7–6.7 MiB after loading. `5ZoneNoHVAC.osm` (654 KiB) instead added
about 150–162 MiB and logged an unresolved
`OS:StandardsInformation:Material` reference. Three copies loaded into one
process moved RSS from 259 MiB to 418 MiB; most of the increase happened on
the first load, so this is not a reliable per-model multiplier. This anomaly
and the narrow fixture sample mean serialized-size and session-count caps are
operational safeguards, not guarantees of bounded SDK heap use.
