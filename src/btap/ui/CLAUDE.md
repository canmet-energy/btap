# `btap.ui`

Code-agnostic OpenStudio authoring surfaces. This subpackage depends on the
OpenStudio SDK and `btap.audit` only; it must not import `btap.modeling`,
`btap.codes`, `btap.costing`, `btap.stock` or `btap.simulation`.

- `data/catalog.json` is generated from the OpenStudio SDK's OpenStudio IDD
  and covers EVERY `OS:` type; never hand-list types. `core` marks the
  established workflow types (`CORE_OBJECT_NAMES`), which LLM prompts always
  carry; others reach a prompt only by searching the request. EMS, Python
  plugin and External Interface types are `read_only`: their fields hold code
  EnergyPlus runs, so the server refuses to edit, create, copy or delete them.
- Field IDs (`A3`, `N2`) are POSITIONAL. An IDD that inserts a field shifts
  later IDs onto different fields, silently changing stored specs and
  composition examples. On an SDK upgrade, run
  `scripts/generate_ui_catalog.py --report <file>` BEFORE regenerating; it
  lists added, removed and changed types, every shifted ID, and the stored
  references that break (exit 1).
- `data/overlays.json` contains authored presentation hints only. It must not
  change IDD field constraints, allowed object references or model values.
- `data/composition_examples.json` contains a few catalog-validated prompt/spec
  examples for LLM composition. Keep them concise and distinct from the
  evaluation corpus; validate every referenced object and field.
- A UI spec chooses known type and field IDs. It never contains executable
  HTML/JavaScript or direct model mutation instructions.
- All model writes go through `models.py`, which validates catalog fields and
  uses SDK workspace operations. Guard every optional before unwrapping it.
- The optional HVAC-template integration belongs in the application-layer
  `btap.ui_hvac` adapter, not in this package. The adapter may call
  `btap.modeling`; `btap.ui` must remain independent of it. Preview mutators
  run against serialized model copies, and confirmed mutations must use the
  session history/rollback hooks. Topology changes must use explicit SDK
  connection APIs, verify their postconditions, and reject existing loop
  membership rather than treating a relationship list as editable CRUD.
- Sessions are process-local unless `BTAP_UI_STATE_DIR` is set; then every
  change is persisted through `ModelSessions._commit` (or the history path),
  which rolls the change back if the save fails. New mutation paths must go
  through those, never write session state directly. Undo/redo is not
  persisted.
- Bind to loopback by default. A non-loopback bind requires a 32-character
  token, `BTAP_UI_ALLOW_REMOTE=1`, and a trusted TLS-terminating reverse proxy
  acknowledged with `BTAP_UI_TLS_TERMINATED=1`. Token mode is single-tenant;
  `BTAP_UI_AUTH_MODE=proxy` is multi-user: identity comes only from the OIDC
  proxy's header, proven by `X-BTAP-Proxy-Token`. The app layer checks session
  ownership for every `/api/models/{id}...` path and every MCP tool taking a
  `session_id`; a new session route or tool must stay under those checks, and
  a foreign session must look exactly like an unknown one.
- `--desktop` is the sidecar contract for a desktop shell (one JSON ready line
  on stdout, per-launch token, exit on stdin close). Keep the client
  same-origin and free of browser-only features so the shell stays a wrapper.
- The CLI server limits serialized models to 50 MiB, total history snapshots
  to 50 MiB per session, and remote binding to one session. It runs a
  background TTL reaper; these serialized-size limits do not guarantee an
  equivalent cap on SDK process memory.
- `__all__` is the supported Python API and is pinned in
  `tests/test_public_api.py`. UI-spec version 2 is current; version 1 remains
  accepted for compatibility and `migrate_ui_spec` upgrades it without
  changing its selected objects or fields. Version changes need an explicit,
  tested migration and schema update; unknown versions fail closed.
- `data/translations.json` is the English/French presentation overlay. Keep
  every referenced UI-copy key in both locales and test completeness. Catalog
  label/section translations are presentation-only: object and field IDs,
  constraints, choices and model values remain unchanged. Preserve official
  OpenStudio field names unless an authored translation is added and reviewed.
- Keep keyboard focus visible, give generated controls programmatic labels,
  and move focus to a preview summary when a preview opens. Automated contrast
  and browser checks run in the Python UI tests; they do not replace manual
  screen-reader and WCAG review.
- API requests are rate-limited per remote address, with stricter limits for
  uploads and LLM composition. Do not trust forwarded client-IP headers.
- The LLM receives the user's prompt and catalog metadata only, never OSM
  contents. The default Chat Completions provider uses an endpoint, model and
  key; non-loopback endpoints must use HTTPS. The optional `bedrock-cli`
  provider uses AWS CLI credentials and the configured Bedrock model instead.
- No NECB values, article citations or compliance policy belong here.
