# OpenStudio UI authoring

`btap.ui` provides an SDK-derived object catalog, a declarative UI-spec
validator, validated model commands, a local browser client and an MCP tool
endpoint. It is generic OpenStudio authoring; it does not apply NECB rules or
run simulations.

```bash
btap-ui
```

While developing, `btap-ui --model path/to/model.osm` opens that model
automatically whenever the browser has no session to resume, so there is no
upload step. A refresh keeps the current session and its edits; a new tab or
a server restart re-reads the file from disk. The option is loopback-only.

Open `http://127.0.0.1:8765` and upload an OSM. Choose a workflow on the left,
a category in the center, then an object to open its properties panel. The
panel slides in on the right and narrows the center rather than covering it:
selecting another object (including an HVAC diagram component) updates it,
**Undo** and **Redo** refresh it, and **Close** or Escape returns focus to
where you were. **Object actions** in the
header opens the built-in component library and the duplicate, delete, purge
and consolidate actions in a dialog. Use **Download OSM** to save a copy of
your edits.
**← Back** (also the browser's Back and Forward, or Alt+←) returns to where
you were before a click moved you: another workflow, a followed link or a
newly selected object. Typing, saving and refreshes add no steps.
The **Facility** workflow opens the **Building tree**: the building, its
stories (by elevation), spaces, surfaces and sub-surfaces, with spaces that
have no story in their own folder. Select an item to open its supported
fields in the properties panel; **Show spaces** expands every story, and arrow keys move
through the tree. Beside it, the **3D view** draws the model's surfaces and
windows: drag to orbit, scroll to zoom, right-drag to pan. Clicking the model
selects the story, space or surface (per **Click selects**) in the tree and in
the properties panel; selecting in the tree highlights it in 3D. **Hide stories above**
cuts the view just below the top of the selected item's story; **Ground, axes
and 6 ft figure** shows a green ground plane at z = 0, the X/Y/Z axes at
the model origin and a 6 ft stick figure for scale; **Section box**
clips to an adjustable box (**Box to selection** fits it). Facility views
and selects; it does not edit geometry. The viewer's move mode (`editable`
in `model-viewer.js`, off here) and the undoable `translate_space` command
(Building frame; warns when matched surfaces stop lining up) are kept for a
future geometry editor; the command is also available through
`apply_model_command`. The viewer uses three.js 0.188.0 and three-mesh-bvh 0.10.1 (both
MIT), vendored under `static/vendor/` because the page's content policy loads
nothing from other sites; each directory's README records the source and
hashes.
In the properties panel, a Surface or SubSurface without a construction of its own shows
**Default:** and the construction OpenStudio will apply, linking where it
comes from: the default construction set on its space, space type, story,
building or the building's space type (searched in that order), or a matched
surface's assigned construction. When nothing applies it says so, because
EnergyPlus needs one. Gross and net area (area for a sub-surface) are computed
from the geometry and shown read-only.
The Schedules workflow exposes ruleset priorities, recurring calendar rules,
day profiles, type limits and consuming objects. **HVAC systems** opens on
**Diagrams & operations**. Choose a component in a diagram, or in the list
beside it, to open its fields in the properties panel. Every component the
SDK can place on a loop is drawn; a type without its own symbol is a generic
cell labelled with its type. Outdoor-air equipment (an HRV, a preheat coil, a
relief fan) is drawn before the outdoor-air box as **OA:** or **Relief:**,
plenums appear in their zone's cell, and the splitter and mixer junctions open
the loop's real splitter and mixer objects. Pipes and ducts are drawn like any
component, so a plant bypass is its own branch, and demand-side series
components appear before the demand splitter and after the mixer. Each
setpoint manager is a small icon on its node, just past the component whose
outlet it controls (or at the end of the supply row when no drawn component
feeds that node). A demand side with more than one branch opens collapsed to
a single summary branch ("37 zones — show all"); the +/− beside its splitter
and mixer expands or collapses it, and an expanded loop stays expanded while
you edit. Static reports always draw every branch. Beside the diagrams the HVAC group has
two lists: **Performance curves**, and **Other HVAC**, which holds only what the
diagrams do not draw (controllers, sizing objects, any component on no loop)
plus the junctions and pipes. Nodes and connections are
plumbing and are not listed. Without the HVAC integration there are no
diagrams, so Other HVAC lists every HVAC type in the model. Each HVAC type
shows the icon the diagrams draw: the OpenStudio Application's where it has
one, otherwise BTAP line art (`scripts/build_hvac_icons.py`). **Space types** compares each SpaceType’s
assigned loads and their schedules with its default schedule, construction and
outdoor-air assignments. Select rows to review and confirm a shared default
construction, schedule or outdoor-air assignment; the change is atomic and
undoable. Other SpaceType fields are edited individually in the properties panel.
With the HVAC authoring integration enabled,
**Thermal zones** opens a comparison grid for air-loop and zone-equipment
assignments, heating and cooling sizing, and thermostat assignments; choose
any linked object to edit it.

The **Output variables** workflow lists configured `Output:Variable` requests
and adds all-key requests at an SDK-supported reporting frequency. EnergyPlus
determines variable-name availability during simulation; the browser does not
run simulations or claim that a requested name is available in a particular
model.

The browser workspace does not include chat. The optional form-composition
API is disabled until configured:

```bash
export BTAP_UI_LLM_ENDPOINT="https://api.openai.com/v1/chat/completions"
export BTAP_UI_LLM_MODEL="your-model"
export BTAP_UI_LLM_API_KEY="..."
btap-ui
```

The configured provider receives the prompt and the catalog, not the uploaded
model. Sessions are held in server memory and disappear when the process exits
unless `BTAP_UI_STATE_DIR` names a private directory: then each session's
current model, revision, owner and audit trail are saved after every change
and restored on restart, and a reloaded browser tab resumes its session.
Undo/redo history is not restored, and idle sessions still expire. Download the
edited OSM to keep a copy. A non-loopback provider endpoint must
use HTTPS; plain HTTP is accepted only for loopback test servers.

### Amazon Bedrock with the AWS CLI

BTAP can call Bedrock Converse with the AWS CLI v2 using your existing AWS
credentials or profile. No Bedrock API key is needed. For Canada Central
(`ca-central-1`), use the direct model ID of an in-region model.
[Mistral Large](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-mistral-ai-mistral-large.html)
supports Converse in that region. GPT OSS 120B is not available there for
in-region inference.

```bash
export AWS_REGION=ca-central-1
export BTAP_UI_LLM_PROVIDER=bedrock-cli
export BTAP_UI_LLM_MODEL=mistral.mistral-large-2402-v1:0
PYTHONPATH=src python3 scripts/evaluate_ui_prompts.py --limit 1
```

Set `AWS_PROFILE` if you use a named AWS profile. For the example above, your
AWS role needs `bedrock:InvokeModel` on
`arn:aws:bedrock:ca-central-1::foundation-model/mistral.mistral-large-2402-v1:0`.
The direct model ID keeps inference in `ca-central-1`; setting the region
alone does not restrict where a cross-region inference profile can run.
To start the browser app with the same settings, run `btap-ui` in that
terminal. The CLI sends the prompt and catalog to Bedrock and BTAP validates
the returned JSON locally.

### Amazon Bedrock with an API key

Amazon Bedrock also exposes its
[OpenAI-compatible Chat Completions API](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-chat-completions.html)
using a Bedrock API key. In AWS, enable a model that supports Chat Completions
and JSON mode in your region, then configure the Runtime endpoint and model ID.
The in-region Mistral Large example above uses Converse, not Chat Completions.

```bash
export BTAP_UI_LLM_PROVIDER=chat-completions
export BTAP_UI_LLM_ENDPOINT="https://bedrock-runtime.YOUR_REGION.amazonaws.com/openai/v1/chat/completions"
export BTAP_UI_LLM_MODEL="YOUR_BEDROCK_MODEL_ID"
read -rsp "Bedrock API key: " BTAP_UI_LLM_API_KEY; printf '\n'; export BTAP_UI_LLM_API_KEY

# Make one test prompt without starting the web server or uploading a model.
PYTHONPATH=src python3 -c \
  'from btap.ui.server import compose_ui; import json; print(json.dumps(compose_ui("Show me the name and multiplier fields for a thermal zone"), indent=2))'
```

Replace `YOUR_REGION` with a region supported by your selected model.
Keep the Bedrock key out of chat, shell history, and source control; unset it
when finished with `unset BTAP_UI_LLM_API_KEY`.

### API and hosting

The HTTP API is documented at `/openapi.json`; `/mcp` serves stateless
JSON-RPC tool discovery and calls. The current browser renderer includes a
construction material-layer editor; the catalog and command API carry the
extensible-field metadata needed to add more specialized editors. API traffic
is rate-limited per remote address (120 requests/minute generally, 6 OSM
uploads/minute and 20 `/api/ui/compose` requests/minute). MCP calls use the
general limit. Each model is limited to 50 MiB both on upload and after SDK
serialization; undo/redo snapshots share a 50 MiB budget per session. The
command-line server expires idle sessions in the background.

Remote binding is a single-tenant deployment mode, not multi-user hosting. It
requires an explicitly opted-in, at-least-32-character bearer token and a
trusted TLS-terminating reverse proxy:

```bash
export BTAP_UI_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export BTAP_UI_ALLOW_REMOTE=1
export BTAP_UI_TLS_TERMINATED=1
export BTAP_UI_MAX_SESSIONS=1
btap-ui --host 0.0.0.0
```

`BTAP_UI_TLS_TERMINATED=1` is an operator attestation; this development server
does not provide or verify TLS. Remote token-mode binding is limited to one
model session; this and the model/history byte caps are safeguards, not a
production memory guarantee. Do not expose its plain-HTTP listener directly to
an untrusted network.

#### Signed-in users (OIDC proxy mode)

For several users, put an OIDC-authenticating reverse proxy (for example
oauth2-proxy) in front of the server and set `BTAP_UI_AUTH_MODE=proxy`. The
proxy must send the signed-in user's identity in `X-Forwarded-Email` (or the
header named by `BTAP_UI_IDENTITY_HEADER`) and prove it is the proxy by sending
`X-BTAP-Proxy-Token` equal to `BTAP_UI_API_TOKEN`; it must also strip both
headers from client requests. Each model session then belongs to the user who
uploaded it; another user's session answers exactly like an unknown one, over
the HTTP API and MCP. `BTAP_UI_MAX_SESSIONS_PER_USER` (default 1) caps each
user, and `BTAP_UI_MAX_SESSIONS` (default 3) caps the process. Loading a model
replaces the page's own session (`?replaces=`), which does not count against
either limit and is freed only once the new model has loaded; each new browser
tab still opens a session of its own, and an idle one expires after an hour.

```bash
export BTAP_UI_AUTH_MODE=proxy
export BTAP_UI_API_TOKEN="<shared with the proxy only>"
export BTAP_UI_ALLOW_REMOTE=1 BTAP_UI_TLS_TERMINATED=1
export BTAP_UI_MAX_SESSIONS=8 BTAP_UI_STATE_DIR=/var/lib/btap-ui
btap-ui --host 0.0.0.0
```

#### Operations

`/health` reports that the process answers; `/ready` also checks the catalog
and, when configured, that the session directory is writable (503 otherwise).
`/metrics` serves Prometheus counters (requests by status class, rate-limited
requests, active sessions); it requires the API token when one is configured.
Every response carries `X-Request-Id` (a safe incoming value is kept). With
`BTAP_UI_LOG_FORMAT=json` the server writes one JSON access-log line per
request to stderr, without query strings or request bodies.

The LLM provider decides where prompts are processed. For Canadian data
residency use an in-region model ID, as in the Bedrock examples above; a
cross-region or global inference profile may process prompts outside Canada.

#### Desktop sidecar

`btap-ui --desktop` is for a desktop shell such as Tauri. It binds loopback on
an ephemeral port, generates a per-launch token, prints one JSON line on stdout
(`{"event": "ready", "url": ..., "port": ..., "token": ...}`) and exits when
its stdin closes. The `url` carries the token in its fragment; the client keeps
it for the tab and removes it from the address bar.

#### Testing

For browser automation, install the `ui-test` extra and
Chromium, then run `BTAP_UI_E2E=1 pytest -q tests/ui/test_browser_e2e.py`.
Thermal-zone editing is covered by
`BTAP_UI_E2E=1 pytest -q tests/ui/test_browser_thermal_zones.py`.
The 50-prompt evaluation is `PYTHONPATH=src python3
scripts/evaluate_ui_prompts.py`; it calls the configured provider and can incur
usage charges. Validate the corpus offline with `--validate-only`.

The core library and server use only the Python standard library in addition
to the SDK already required by BTAP.

The object catalog covers every object type in the installed OpenStudio SDK
(564 in 3.11.0). Types outside the established workflows appear under
**More objects**, grouped as the SDK groups them. EMS, Python plugin and
External Interface objects are shown read-only, because their fields hold
programs or endpoints that EnergyPlus runs during a simulation.

### Upgrading OpenStudio / EnergyPlus

The catalog is generated, so a new SDK version is adopted by regenerating it.
Review first: field IDs such as `N2` are positional, and a field inserted by
a new IDD silently moves every later ID onto a different field.

```bash
export OPENSTUDIO_PYTHON=/usr/local/openstudio-<new>/Python
# 1. Review what the new SDK changes; exits 1 if a stored reference breaks.
python3 scripts/generate_ui_catalog.py --report /tmp/ui-catalog-upgrade.md
# 2. Fix every "Must fix" item (overlays, relationships, composition
#    examples), then regenerate and check.
python3 scripts/generate_ui_catalog.py
python3 scripts/generate_ui_catalog.py --check
```

The report lists added, removed and changed types, field property changes
(units, choices, limits, required), and each field ID that now names a
different field. The server refuses to start when the installed IDD version
differs from the catalog's, and `test_catalog_covers_every_object_type_of_the_installed_sdk`
fails until the catalog is regenerated, so an upgrade cannot pass unnoticed.
Translate the new types' group names in `data/translations.json`, and note
that the HVAC templates and their sizing sweep are regenerated separately
(`scripts/generate_ui_hvac_templates.py`, `scripts/simulate_all_systems.py`).
