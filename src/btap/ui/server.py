"""Local OpenStudio UI API, MCP tool endpoint and static chat client."""

from __future__ import annotations

import functools
import gzip
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
from collections import Counter, OrderedDict, deque
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from socketserver import ThreadingMixIn
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, unquote, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from btap.ui.catalog import (
    CatalogError,
    get_catalog,
    get_object_type,
    get_ui_spec_schema,
    get_ui_translations,
    search_object_types,
)
from btap.ui.geometry import MAX_GEOMETRY_ITEMS, model_geometry
from btap.ui.models import (
    MAX_MODEL_BYTES,
    ModelSessions,
    library_catalog,
    object_action_catalog,
    simulation_settings,
    update_simulation_settings,
)
from btap.ui.proposals import (
    get_operation_proposal_schema,
    validate_operation_proposal,
)
from btap.ui.relationships import get_relationship_catalog, relationships_for_type
from btap.ui.spec import (
    UISpecError,
    apply_ui_spec_patch,
    migrate_ui_spec,
    validate_ui_spec,
)

MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_UPLOAD_BYTES = MAX_MODEL_BYTES
MAX_WEATHER_UPLOAD_BYTES = 16 * 1024 * 1024
RATE_WINDOW_SECONDS = 60
AUTH_MODES = {"token", "proxy"}
PROXY_TOKEN_HEADER = "X-BTAP-Proxy-Token"
DEFAULT_IDENTITY_HEADER = "X-Forwarded-Email"
_IDENTITY = re.compile(r"[^\x00-\x20\x7f]{1,320}")
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_SESSION_PATH = re.compile(r"/api/models/([^/]+)(?:/.*)?")


class Unauthorized(Exception):
    """The request carries no acceptable credential or identity."""


def _auth_mode() -> str:
    mode = os.environ.get("BTAP_UI_AUTH_MODE", "token")
    if mode not in AUTH_MODES:
        raise RuntimeError("BTAP_UI_AUTH_MODE must be token or proxy")
    return mode


def _environ_header(name: str) -> str:
    return "HTTP_" + name.upper().replace("-", "_")


def _principal(environ) -> str | None:
    """Return the authenticated principal, or ``None`` in single-tenant mode.

    ``token`` mode checks the optional shared bearer token and has no per-user
    identity. ``proxy`` mode trusts an identity header only from the
    authenticating (OIDC) reverse proxy, proven by the shared proxy token.
    """
    token = os.environ.get("BTAP_UI_API_TOKEN")
    if _auth_mode() == "token":
        if token and not hmac.compare_digest(
            environ.get("HTTP_AUTHORIZATION", ""), f"Bearer {token}"
        ):
            raise Unauthorized("Unauthorized")
        return None
    if not token or not hmac.compare_digest(
        environ.get(_environ_header(PROXY_TOKEN_HEADER), ""), token
    ):
        raise Unauthorized("Requests must arrive through the sign-in proxy")
    header = os.environ.get("BTAP_UI_IDENTITY_HEADER", DEFAULT_IDENTITY_HEADER)
    identity = environ.get(_environ_header(header), "").strip()
    if not _IDENTITY.fullmatch(identity):
        raise Unauthorized("Sign-in required")
    return identity.lower()


class _Metrics:
    """Process counters exposed in Prometheus text format."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._requests: Counter[tuple[str, str]] = Counter()
        self._rate_limited = 0
        self._started = monotonic()

    def record(self, method: str, status: int) -> None:
        with self._lock:
            self._requests[(method, f"{status // 100}xx")] += 1
            if status == 429:
                self._rate_limited += 1

    def render(self, sessions: ModelSessions) -> bytes:
        with self._lock:
            lines = [
                "# HELP btap_ui_requests_total HTTP requests by method and status class.",
                "# TYPE btap_ui_requests_total counter",
            ]
            lines += [
                f'btap_ui_requests_total{{method="{method}",status="{status}"}} {count}'
                for (method, status), count in sorted(self._requests.items())
            ]
            lines += [
                "# HELP btap_ui_rate_limited_total Requests refused by the rate limiter.",
                "# TYPE btap_ui_rate_limited_total counter",
                f"btap_ui_rate_limited_total {self._rate_limited}",
                "# HELP btap_ui_sessions Active model sessions.",
                "# TYPE btap_ui_sessions gauge",
                f"btap_ui_sessions {sessions.count()}",
                "# HELP btap_ui_uptime_seconds Seconds since the application started.",
                "# TYPE btap_ui_uptime_seconds gauge",
                f"btap_ui_uptime_seconds {monotonic() - self._started:.3f}",
            ]
        return ("\n".join(lines) + "\n").encode("utf-8")


def _log_request(**fields) -> None:
    if os.environ.get("BTAP_UI_LOG_FORMAT") != "json":
        return
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "level": "error" if fields.get("status", 0) >= 500 else "info",
        "event": "request",
        **fields,
    }
    print(json.dumps(record, ensure_ascii=False), file=sys.stderr, flush=True)


class _RequestRateLimiter:
    """Bounded per-client request windows for the local web API."""

    def __init__(
        self,
        *,
        limits: dict[str, int] | None = None,
        window_seconds: int = RATE_WINDOW_SECONDS,
        max_clients: int = 1024,
    ) -> None:
        self._limits = {"general": 120, "upload": 6, "compose": 20}
        self._limits["compliance"] = 4
        self._limits["simulation"] = 2
        if limits:
            self._limits.update(limits)
        if (
            any(not isinstance(value, int) or value < 1 for value in self._limits.values())
            or window_seconds < 1
            or max_clients < 1
        ):
            raise ValueError("Rate limits, window and client capacity must be positive integers")
        self._window_seconds = window_seconds
        self._max_clients = max_clients
        self._requests: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()
        self._lock = Lock()

    def allow(self, client: str, category: str) -> bool:
        limit = self._limits[category]
        now = monotonic()
        key = (client or "unknown", category)
        with self._lock:
            requests = self._requests.get(key)
            if requests is None:
                if len(self._requests) >= self._max_clients:
                    self._requests.popitem(last=False)
                requests = deque()
                self._requests[key] = requests
            else:
                self._requests.move_to_end(key)
            while requests and now - requests[0] >= self._window_seconds:
                requests.popleft()
            if len(requests) >= limit:
                return False
            requests.append(now)
            return True


class LLMUnavailable(RuntimeError):
    """The configured chat-completions service is unavailable or not configured."""


class LLMInvalidResponse(LLMUnavailable):
    """The provider answered, but its reply contained no parseable JSON object."""


def _extract_json_object(content) -> dict:
    """Return the first JSON object in a reply, tolerating surrounding prose or fences.

    Models without a JSON response mode (e.g. Mistral via Converse) often wrap
    the object in a markdown fence. The result is still fully validated.
    """
    if not isinstance(content, str):
        raise LLMInvalidResponse("LLM API did not return a JSON UI spec")
    decoder = json.JSONDecoder()
    start = content.find("{")
    while start != -1:
        try:
            value, _ = decoder.raw_decode(content, start)
        except json.JSONDecodeError:
            start = content.find("{", start + 1)
            continue
        if isinstance(value, dict):
            return value
        start = content.find("{", start + 1)
    raise LLMInvalidResponse("LLM API did not return a JSON UI spec")


def compose_ui(message: str, locale: str = "en") -> dict:
    provider = os.environ.get("BTAP_UI_LLM_PROVIDER", "chat-completions")
    model = os.environ.get("BTAP_UI_LLM_MODEL")
    if provider not in {"chat-completions", "bedrock-cli"}:
        raise LLMUnavailable("BTAP_UI_LLM_PROVIDER must be chat-completions or bedrock-cli")
    if not model:
        raise LLMUnavailable("Set BTAP_UI_LLM_MODEL to enable chat-based form composition")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise ValueError("message must contain 1 to 4000 characters")
    translations = get_ui_translations(locale)
    catalog_translations = translations.get("catalog", {})

    objects = _prompt_object_types(message)
    catalog_summary = [
        {
            "object_type": name,
            "label": catalog_translations.get("labels", {}).get(
                item["label"], item["label"]
            ),
            "description": item.get("description", ""),
            "fields": [
                {
                    "id": field["id"],
                    "name": field["name"],
                    "section": catalog_translations.get("sections", {}).get(
                        field.get("section", "Properties"),
                        field.get("section", "Properties"),
                    ),
                    "type": field["type"],
                }
                for field in item["fields"]
                if field.get("editable", True)
            ],
            "relationships": relationships_for_type(name),
        }
        for name, item in objects.items()
    ]
    examples_path = files("btap.ui").joinpath("data/composition_examples.json")
    try:
        examples = json.loads(examples_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogError(f"Unable to load UI composition examples: {exc}") from exc
    if not isinstance(examples, list) or not examples:
        raise CatalogError("UI composition examples must be a non-empty list")
    for index, example in enumerate(examples):
        if (
            not isinstance(example, dict)
            or not isinstance(example.get("prompt"), str)
            or not example["prompt"].strip()
        ):
            raise CatalogError(f"UI composition example {index} needs a non-empty prompt")
        try:
            validate_ui_spec(example.get("spec"), catalog={"objects": objects})
        except UISpecError as exc:
            raise CatalogError(f"UI composition example {index} is invalid: {exc}") from exc
    examples = [
        {
            **example,
            "spec": migrate_ui_spec(example["spec"], locale=locale),
        }
        for example in examples
    ]
    language = "French" if locale == "fr" else "English"
    system = (
        "Compose a useful OpenStudio form by returning only one JSON object. "
        "Do not return HTML, JavaScript, markdown, API calls, or instructions. "
        "Use only catalog object_type names and field IDs. "
        "Return the smallest useful form: include only fields explicitly requested "
        "or strictly necessary to express the requested task. Do not add common, "
        "adjacent, identity, default, or 'helpful' fields unless asked. "
        "Include a relationship ID only when the user explicitly asks to browse "
        "connected child equipment or related collections. Relationship IDs must "
        "come from the catalog; they resolve in the model on the BTAP server. "
        "Do not include a linked object's section just because an object-reference "
        "field points to it; add it only when the user asks to inspect or edit that "
        "linked object's properties. For multi-object requests, include each "
        "requested object type and only its requested fields. "
        "Use catalog descriptions and field sections to distinguish field roles; "
        "they are hints, not a reason to include extra fields. "
        f"Write all user-facing titles and descriptions in {language}. "
        "The exact shape is {\"version\":2,\"locale\":"
        + json.dumps(locale)
        + ",\"title\":string,\"description\":string,"
        "\"sections\":[{\"title\":string,\"object_type\":string,\"fields\":[field_id,...],"
        "\"relationships\":[relationship_id,...]}]}. Relationships are optional; "
        "a section represents one object type, fields and relationships are selected "
        "by stable IDs. "
        "Never invent field IDs, field values, or model data. Catalog:\n"
        + json.dumps(catalog_summary, ensure_ascii=False, separators=(",", ":"))
        + "\nSupported relationship definitions:\n"
        + json.dumps(get_relationship_catalog(), ensure_ascii=False, separators=(",", ":"))
        + "\nMinimal-selection examples (use only when applicable; otherwise follow the request):\n"
        + json.dumps(examples, ensure_ascii=False, separators=(",", ":"))
    )
    content = (
        _bedrock_cli(model, system, message)
        if provider == "bedrock-cli"
        else _chat_completions(model, system, message)
    )
    return migrate_ui_spec(_extract_json_object(content), locale=locale)


def compose_ui_patch(message: str, current_spec: dict, revision: int) -> dict:
    provider = os.environ.get("BTAP_UI_LLM_PROVIDER", "chat-completions")
    model = os.environ.get("BTAP_UI_LLM_MODEL")
    if provider not in {"chat-completions", "bedrock-cli"}:
        raise LLMUnavailable("BTAP_UI_LLM_PROVIDER must be chat-completions or bedrock-cli")
    if not model:
        raise LLMUnavailable("Set BTAP_UI_LLM_MODEL to enable UI-spec patching")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise ValueError("message must contain 1 to 4000 characters")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise ValueError("revision must be a non-negative integer")
    current_spec = migrate_ui_spec(current_spec)
    language = "French" if current_spec["locale"] == "fr" else "English"
    catalog = [
        {
            "object_type": name,
            "label": item["label"],
            "fields": [
                {"id": field["id"], "name": field["name"]}
                for field in item["fields"]
                if field.get("editable", True)
            ],
        }
        for name, item in _prompt_object_types(
            message, [section["object_type"] for section in current_spec["sections"]]
        ).items()
    ]
    system = (
        "Return only a version-1 JSON patch for the current BTAP OpenStudio UI form. "
        "Do not return a replacement spec, HTML, JavaScript, model values, or API calls. "
        "Preserve every section and field not explicitly changed by the request. "
        f"Keep user-facing titles and descriptions in {language}. "
        "Use base_revision exactly as supplied. The shape is "
        '{"version":1,"base_revision":integer,"operations":[...]} . '
        "Operations are add_section with section, remove_section with section_index, "
        "add_fields/remove_fields with section_index and field_ids, "
        "add_relationships/remove_relationships with section_index and relationship_ids, "
        "set_title with title, or set_description with description. "
        "Sections use {title,object_type,fields,relationships?}. "
        "Indices refer to the current section order after earlier operations. "
        "Only use object types and editable field IDs in the catalog; use relationship "
        "IDs in the supported relationship catalog. "
        f"base_revision is {revision}. Current validated spec:\n"
        + json.dumps(current_spec, ensure_ascii=False, separators=(",", ":"))
        + "\nCatalog:\n"
        + json.dumps(catalog, ensure_ascii=False, separators=(",", ":"))
        + "\nSupported relationships:\n"
        + json.dumps(get_relationship_catalog(), ensure_ascii=False, separators=(",", ":"))
    )
    content = (
        _bedrock_cli(model, system, message)
        if provider == "bedrock-cli"
        else _chat_completions(model, system, message)
    )
    patch = _extract_json_object(content)
    apply_ui_spec_patch(current_spec, patch, revision)
    return patch


def compose_operation(message: str, templates: list[dict]) -> dict:
    provider = os.environ.get("BTAP_UI_LLM_PROVIDER", "chat-completions")
    model = os.environ.get("BTAP_UI_LLM_MODEL")
    if provider not in {"chat-completions", "bedrock-cli"}:
        raise LLMUnavailable("BTAP_UI_LLM_PROVIDER must be chat-completions or bedrock-cli")
    if not model:
        raise LLMUnavailable("Set BTAP_UI_LLM_MODEL to enable chat-based operation proposals")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise ValueError("message must contain 1 to 4000 characters")

    template_catalog = [
        {
            "id": row["id"],
            "name": row["name"],
            "family": row["family"],
            "scope": row["scope"],
        }
        for row in templates
    ]
    system = (
        "Return exactly one JSON operation proposal. Do not return HTML, scripts, "
        "API calls, model handles, zone names, or field values. Propose an operation "
        "only when the request clearly asks to change model topology or add/remove "
        "HVAC equipment; otherwise use operation 'unsupported' and explain why. "
        "A proposal never applies itself. The user must choose targets, preview the "
        "operation and explicitly confirm it. The LLM receives no model contents. "
        "Use one operation from build_hvac_template, connect_plant_component, "
        "edit_air_zone, edit_air_supply, disconnect_plant_component, "
        "delete_hvac_component, set_zone_priority, unsupported. Only a "
        "build_hvac_template proposal may include template_id, and that ID must "
        "come from the supplied clean catalogue. The exact shape is "
        '{"version":1,"operation":string,"title":string,"reason":string,'
        '"template_id":string only for build_hvac_template}. Clean HVAC templates:\n'
        + json.dumps(template_catalog, ensure_ascii=False, separators=(",", ":"))
    )
    content = (
        _bedrock_cli(model, system, message)
        if provider == "bedrock-cli"
        else _chat_completions(model, system, message)
    )
    return validate_operation_proposal(_extract_json_object(content), template_catalog)


def _chat_completions(model: str, system: str, message: str) -> str:
    endpoint = os.environ.get("BTAP_UI_LLM_ENDPOINT", "https://api.openai.com/v1/chat/completions")
    api_key = os.environ.get("BTAP_UI_LLM_API_KEY")
    if not api_key:
        raise LLMUnavailable("Set BTAP_UI_LLM_API_KEY to enable Chat Completions")
    parsed_endpoint = urlsplit(endpoint)
    if (
        parsed_endpoint.scheme not in {"https", "http"}
        or not parsed_endpoint.hostname
        or (parsed_endpoint.scheme == "http" and parsed_endpoint.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise LLMUnavailable(
            "BTAP_UI_LLM_ENDPOINT must use HTTPS; plain HTTP is allowed only for a loopback test server"
        )
    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": message},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.1,
        "max_tokens": 1600,
    }).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            body = json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise LLMUnavailable(f"LLM API returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise LLMUnavailable(f"LLM API request failed: {exc}") from exc
    try:
        return body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMUnavailable("LLM API did not return a JSON UI spec") from exc


def _bedrock_cli(model: str, system: str, message: str) -> str:
    inference_config = {"maxTokens": 1600}
    if not model.endswith(("claude-opus-5-5", "claude-sonnet-5-5")):
        inference_config["temperature"] = 0.1
    payload = {
        "modelId": model,
        "system": [{"text": system}],
        "messages": [{"role": "user", "content": [{"text": message}]}],
        "inferenceConfig": inference_config,
    }
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "request.json"
        path.write_text(json.dumps(payload), encoding="ascii")
        try:
            result = subprocess.run(
                [
                    "aws", "bedrock-runtime", "converse", "--cli-input-json", f"file://{path}",
                    "--output", "json", "--no-cli-pager", "--no-cli-auto-prompt",
                ],
                env={**os.environ, "AWS_MAX_ATTEMPTS": "1", "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true"},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=45,
                check=False,
            )
        except OSError as exc:
            raise LLMUnavailable("Cannot start the AWS CLI for Bedrock Converse") from exc
        except subprocess.TimeoutExpired as exc:
            raise LLMUnavailable("Bedrock Converse timed out") from exc
    if result.returncode:
        if b"AccessDeniedException" in result.stderr:
            raise LLMUnavailable(
                "Bedrock Converse access denied; check bedrock:InvokeModel permission for the selected model"
            )
        raise LLMUnavailable(f"AWS CLI Bedrock Converse failed (exit {result.returncode})")
    try:
        blocks = json.loads(result.stdout)["output"]["message"]["content"]
        text = "".join(block["text"] for block in blocks if "text" in block)
    except (KeyError, TypeError, ValueError) as exc:
        raise LLMUnavailable("Bedrock Converse did not return text") from exc
    if not text:
        raise LLMUnavailable("Bedrock Converse did not return text")
    return text


def _tools() -> list[dict]:
    return [
        {
            "name": "list_object_types",
            "description": "List supported OpenStudio object types.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "describe_object_type",
            "description": "Return catalog fields, units, bounds, choices and reference lists for one type.",
            "inputSchema": {
                "type": "object",
                "properties": {"object_type": {"type": "string"}},
                "required": ["object_type"],
                "additionalProperties": False,
            },
        },
        {
            "name": "search_object_types",
            "description": "Search supported OpenStudio types by name or label.",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        {
            "name": "compose_ui",
            "description": "Ask the configured LLM to compose a validated form spec from chat text.",
            "inputSchema": {
                "type": "object",
                "properties": {"message": {"type": "string"}},
                "required": ["message"],
                "additionalProperties": False,
            },
        },
        {
            "name": "propose_operation",
            "description": (
                "Propose a validated model operation; the user must select targets, "
                "preview and confirm it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"message": {"type": "string"}},
                "required": ["message"],
                "additionalProperties": False,
            },
        },
        {
            "name": "list_model_objects",
            "description": "List objects in an uploaded model session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "object_type": {"type": "string"},
                    "search": {"type": "string"},
                },
                "required": ["session_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "read_model_object",
            "description": "Read the IDD fields of one object in an uploaded model session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "handle": {"type": "string"},
                },
                "required": ["session_id", "handle"],
                "additionalProperties": False,
            },
        },
        {
            "name": "apply_model_command",
            "description": (
                "Apply an IDD-validated object or extensible-group command, or "
                "translate_space ({handle, delta: [dx, dy, dz] metres in the Building frame})."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "command": {"type": "object"},
                },
                "required": ["session_id", "command"],
                "additionalProperties": False,
            },
        },
    ]


def _call_tool(
    name: str,
    args: dict,
    sessions: ModelSessions,
    hvac_authoring=None,
    principal: str | None = None,
):
    if isinstance(args, dict) and "session_id" in args:
        sessions.require_owner(args["session_id"], principal)
    if name == "list_object_types":
        _tool_keys(args, set())
        return [
            {"object_type": key, "label": item["label"], "group": item["group"]}
            for key, item in get_catalog()["objects"].items()
        ]
    if name == "describe_object_type":
        _tool_keys(args, {"object_type"}, {"object_type"})
        return get_object_type(args.get("object_type"))
    if name == "search_object_types":
        _tool_keys(args, {"query"}, {"query"})
        return search_object_types(args.get("query", ""))
    if name == "compose_ui":
        _tool_keys(args, {"message"}, {"message"})
        return compose_ui(args.get("message"))
    if name == "propose_operation":
        _tool_keys(args, {"message"}, {"message"})
        if hvac_authoring is None:
            raise ValueError("Operation proposals are not enabled")
        return compose_operation(args.get("message"), hvac_authoring.templates())
    if name == "list_model_objects":
        _tool_keys(args, {"session_id", "object_type", "search"}, {"session_id"})
        return sessions.list_objects(
            args.get("session_id"),
            object_type=args.get("object_type"),
            search=args.get("search", ""),
        )
    if name == "read_model_object":
        _tool_keys(args, {"session_id", "handle"}, {"session_id", "handle"})
        return sessions.read_object(args.get("session_id"), args.get("handle"))
    if name == "apply_model_command":
        _tool_keys(args, {"session_id", "command"}, {"session_id", "command"})
        return sessions.apply_command(args.get("session_id"), args.get("command"))
    raise KeyError(f"Unknown tool: {name}")


def _tool_keys(args: dict, allowed: set[str], required: set[str] = frozenset()) -> None:
    if not isinstance(args, dict):
        raise ValueError("Tool arguments must be a JSON object")
    unknown = args.keys() - allowed
    missing = required - args.keys()
    if unknown:
        raise ValueError(f"Tool arguments contain unsupported keys: {', '.join(sorted(unknown))}")
    if missing:
        raise ValueError(f"Tool arguments are missing keys: {', '.join(sorted(missing))}")


def _mcp(
    payload: dict,
    sessions: ModelSessions,
    hvac_authoring=None,
    principal: str | None = None,
) -> tuple[int, dict | None]:
    method = payload.get("method")
    request_id = payload.get("id")
    if not isinstance(method, str):
        return 200, {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32600, "message": "JSON-RPC method must be text"},
        }
    if method in {"notifications/initialized", "notifications/cancelled"}:
        return 202, None
    if method == "initialize":
        result = {
            "protocolVersion": payload.get("params", {}).get("protocolVersion", "2025-03-26"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "btap-openstudio-ui", "version": "0.1.0"},
        }
    elif method == "tools/list":
        result = {"tools": _tools()}
    elif method == "tools/call":
        params = payload.get("params", {})
        if not isinstance(params, dict) or not isinstance(params.get("arguments", {}), dict):
            return 200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": "tools/call params must contain an arguments object"},
            }
        try:
            output = _call_tool(
                params.get("name"),
                params.get("arguments", {}),
                sessions,
                hvac_authoring,
                principal,
            )
            result = {
                "content": [{"type": "text", "text": json.dumps(output, ensure_ascii=False)}],
                "structuredContent": output,
                "isError": False,
            }
        except (ValueError, KeyError, LLMUnavailable) as exc:
            result = {
                "content": [{"type": "text", "text": str(exc)}],
                "isError": True,
            }
    else:
        return 200, {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": f"Unsupported method: {method}"},
        }
    if request_id is None:
        return 202, None
    return 200, {"jsonrpc": "2.0", "id": request_id, "result": result}


def create_app(
    sessions: ModelSessions | None = None,
    *,
    rate_limiter: _RequestRateLimiter | None = None,
    hvac_authoring=None,
    compliance_authoring=None,
    simulation_authoring=None,
    startup_model: str | os.PathLike | None = None,
):
    """Create the stdlib WSGI application used by the CLI and embedders.

    Optional authoring integrations are injected by an application-layer
    adapter so this code-agnostic package does not import BTAP modeling.
    ``startup_model`` is a local OSM the browser opens when it has no session
    to resume; it is re-read from disk for every new session.
    """
    startup_model = Path(startup_model) if startup_model is not None else None
    sessions = sessions or ModelSessions(
        max_sessions=int(os.environ.get("BTAP_UI_MAX_SESSIONS", "3")),
        ttl_seconds=int(os.environ.get("BTAP_UI_SESSION_TTL_SECONDS", "3600")),
    )
    rate_limiter = rate_limiter or _RequestRateLimiter()
    metrics = _Metrics()

    def app(environ, start_response):
        started = monotonic()
        method = environ.get("REQUEST_METHOD", "GET").upper()
        path = unquote(environ.get("PATH_INFO", "/"))
        supplied_id = environ.get("HTTP_X_REQUEST_ID", "")
        request_id = (
            supplied_id if _REQUEST_ID.fullmatch(supplied_id) else uuid.uuid4().hex
        )
        headers = {"Content-Type": "application/json"}
        try:
            if path.startswith(("/api/", "/mcp")):
                client = environ.get("REMOTE_ADDR", "unknown")
                category = (
                    "upload"
                    if method == "POST" and path in {"/api/models", "/api/ui/startup-model"}
                    else "compose"
                    if method == "POST" and path in {
                        "/api/ui/compose", "/api/ui/propose", "/api/ui/patch"
                    }
                    else "upload"
                    if method == "PUT" and "/compliance/weather/" in path
                    else "compliance"
                    if method == "POST" and (
                        path.endswith("/compliance/preflight")
                        or path.endswith("/compliance/jobs")
                    )
                    else "simulation"
                    if method == "POST" and path == "/api/simulations"
                    else None
                )
                if not rate_limiter.allow(client, "general") or (
                    category and not rate_limiter.allow(client, category)
                ):
                    status, body = 429, {"error": "Request rate limit exceeded"}
                    headers["Retry-After"] = str(rate_limiter._window_seconds)
                else:
                    principal = _principal(environ)
                    session_path = _SESSION_PATH.fullmatch(path)
                    if session_path:
                        sessions.require_owner(session_path.group(1), principal)
                    status, headers, body = _route(
                        method, path, environ, sessions, hvac_authoring,
                        compliance_authoring, principal, simulation_authoring,
                        startup_model=startup_model,
                    )
            elif method == "GET" and path == "/metrics":
                if os.environ.get("BTAP_UI_API_TOKEN"):
                    _proxy_or_bearer(environ)
                status, headers, body = 200, {
                    "Content-Type": "text/plain; version=0.0.4; charset=utf-8"
                }, metrics.render(sessions)
            elif method == "GET" and path == "/ready":
                status, headers, body = _readiness(sessions)
            else:
                status, headers, body = _route(
                    method, path, environ, sessions, hvac_authoring,
                    compliance_authoring, simulation_authoring=simulation_authoring,
                )
        except Unauthorized as exc:
            status, headers, body = 401, {"Content-Type": "application/json"}, _json({"error": str(exc)})
            if _auth_mode() == "token":
                headers["WWW-Authenticate"] = 'Bearer realm="btap-ui"'
        except (ValueError, KeyError) as exc:
            status, headers, body = 400, {"Content-Type": "application/json"}, _json({"error": str(exc)})
        except LLMUnavailable as exc:
            status, headers, body = 503, {"Content-Type": "application/json"}, _json({"error": str(exc)})
        except Exception:
            _log_request(
                request_id=request_id, method=method, path=path, status=500,
                duration_ms=round((monotonic() - started) * 1000, 1),
                error="unhandled exception",
            )
            metrics.record(method, 500)
            raise
        headers["X-Request-Id"] = request_id
        metrics.record(method, status)
        _log_request(
            request_id=request_id, method=method, path=path, status=status,
            duration_ms=round((monotonic() - started) * 1000, 1),
        )
        if path.startswith(("/api/", "/mcp")):
            headers.setdefault("Cache-Control", "no-store")
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        return _respond(start_response, status, body, headers)

    return app


def _proxy_or_bearer(environ) -> None:
    """Admit a metrics scrape through the proxy or directly with the token."""
    token = os.environ.get("BTAP_UI_API_TOKEN", "")
    if not token or not (
        hmac.compare_digest(environ.get("HTTP_AUTHORIZATION", ""), f"Bearer {token}")
        or hmac.compare_digest(
            environ.get(_environ_header(PROXY_TOKEN_HEADER), ""), token
        )
    ):
        raise Unauthorized("Unauthorized")


def _readiness(sessions: ModelSessions):
    """Report whether this process can serve model work, without model data."""
    checks = {}
    try:
        get_catalog()
        checks["catalog"] = "ok"
    except CatalogError as exc:
        checks["catalog"] = str(exc)
    if sessions.persistent:
        try:
            probe = sessions._state_dir / f".ready-{uuid.uuid4().hex}"
            probe.write_bytes(b"")
            probe.unlink()
            checks["state_dir"] = "ok"
        except OSError as exc:
            checks["state_dir"] = f"not writable: {exc.strerror}"
    ready = all(value == "ok" for value in checks.values())
    return 200 if ready else 503, {"Content-Type": "application/json"}, _json({
        "status": "ready" if ready else "not ready",
        "checks": checks,
        "sessions": sessions.count(),
        "persistent_sessions": sessions.persistent,
    })


def _route(
    method: str,
    path: str,
    environ,
    sessions: ModelSessions,
    hvac_authoring=None,
    compliance_authoring=None,
    principal: str | None = None,
    simulation_authoring=None,
    startup_model: Path | None = None,
):
    if method == "GET" and path in {"/", "/index.html"}:
        return 200, {"Content-Type": "text/html; charset=utf-8"}, _asset("index.html")
    static_asset = path.removeprefix("/static/")
    if method == "GET" and static_asset in {
        "app.js",
        "construction-editor.js",
        "facility-workflow.js",
        "geometry-workflow.js",
        "hvac-diagrams.js",
        "loads.js",
        "model-tree.js",
        "model-viewer.js",
        "outputs-workflow.js",
        "schedules.js",
        "site-workflow.js",
        "space-types-workflow.js",
        "spaces-workflow.js",
        "thermal-zones-workflow.js",
        "simulation-settings-workflow.js",
        "simulation-workflow.js",
        "library-workflow.js",
        "results-workflow.js",
        "styles.css",
    }:
        return 200, {
            "Content-Type": "text/javascript; charset=utf-8"
            if static_asset.endswith(".js")
            else "text/css; charset=utf-8"
        }, _asset(static_asset)
    if method == "GET" and static_asset in _VENDOR_ASSETS:
        # The version is in the path, so these files never change in place.
        return 200, {
            "Content-Type": "text/javascript; charset=utf-8",
            "Cache-Control": "public, max-age=31536000, immutable",
        }, _asset(static_asset)
    if method == "GET" and path == "/health":
        return 200, {"Content-Type": "application/json"}, _json({"status": "ok"})
    if method == "GET" and path == "/openapi.json":
        return 200, {"Content-Type": "application/json"}, _json(_openapi())
    if method == "POST" and path == "/mcp":
        payload = _read_json(environ)
        status, response = _mcp(payload, sessions, hvac_authoring, principal)
        return status, {"Content-Type": "application/json"}, b"" if response is None else _json(response)
    if method == "GET" and path == "/api/catalog":
        # The catalog covers every OpenStudio type (~3 MB of JSON); it is
        # static, so it is compressed once and sent compressed when accepted.
        if "gzip" in environ.get("HTTP_ACCEPT_ENCODING", ""):
            return 200, {
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
                "Vary": "Accept-Encoding",
            }, _gzipped_catalog()
        return 200, {"Content-Type": "application/json", "Vary": "Accept-Encoding"}, _json(get_catalog())
    if method == "GET" and path == "/api/relationships":
        return 200, {"Content-Type": "application/json"}, _json(get_relationship_catalog())
    if method == "GET" and path == "/api/ui/spec-schema":
        return 200, {"Content-Type": "application/schema+json"}, _json(get_ui_spec_schema())
    if method == "GET" and path == "/api/ui/translations":
        locale = parse_qs(environ.get("QUERY_STRING", "")).get("locale", ["en"])[0]
        return 200, {"Content-Type": "application/json"}, _json(
            get_ui_translations(locale)
        )
    if method == "GET" and path == "/api/ui/library":
        return 200, {"Content-Type": "application/json"}, _json(library_catalog())
    if method == "GET" and path == "/api/ui/object-actions":
        return 200, {"Content-Type": "application/json"}, _json(
            object_action_catalog()
        )
    if method == "GET" and path == "/api/ui/operation-proposal-schema":
        return 200, {"Content-Type": "application/schema+json"}, _json(
            get_operation_proposal_schema()
        )
    if method == "GET" and path.startswith("/api/schema/"):
        object_type = path.removeprefix("/api/schema/")
        return 200, {"Content-Type": "application/json"}, _json(get_object_type(object_type))
    if method == "POST" and path == "/api/ui/validate":
        spec = validate_ui_spec(_read_json(environ))
        return 200, {"Content-Type": "application/json"}, _json({"valid": True, "spec": spec})
    if method == "POST" and path == "/api/ui/compose":
        payload = _read_json(environ)
        if (
            not isinstance(payload, dict)
            or set(payload) - {"message", "locale"}
            or "message" not in payload
        ):
            raise ValueError("UI composition requires message and optional locale")
        return 200, {"Content-Type": "application/json"}, _json({
            "spec": compose_ui(payload["message"], payload.get("locale", "en"))
        })
    if method == "POST" and path == "/api/ui/patch":
        payload = _read_json(environ)
        if (
            not isinstance(payload, dict)
            or set(payload) - {"message", "spec", "revision", "locale"}
            or not {"message", "spec", "revision"}.issubset(payload)
        ):
            raise ValueError("UI-spec patch requires message, spec, revision, and optional locale")
        current_spec = migrate_ui_spec(payload["spec"], locale=payload.get("locale"))
        patch = compose_ui_patch(
            payload["message"], current_spec, payload["revision"]
        )
        updated = apply_ui_spec_patch(current_spec, patch, payload["revision"])
        return 200, {"Content-Type": "application/json"}, _json({
            "spec": updated,
            "patch": patch,
            "revision": payload["revision"] + 1,
        })
    if method == "POST" and path == "/api/ui/propose":
        if hvac_authoring is None:
            raise ValueError("Operation proposals are not enabled")
        payload = _read_json(environ)
        if not isinstance(payload, dict) or set(payload) != {"message"}:
            raise ValueError("Operation proposal requires only a message")
        proposal = compose_operation(payload["message"], hvac_authoring.templates())
        return 200, {"Content-Type": "application/json"}, _json({
            "proposal": proposal,
        })
    def replaces():
        # The page's own current session, freed by this load (see create()).
        return parse_qs(environ.get("QUERY_STRING", "")).get("replaces", [None])[0]

    def forget_replaced(session):
        if session.replaced is None:
            return
        if compliance_authoring is not None:
            compliance_authoring.remove_session(session.replaced)
        if simulation_authoring is not None:
            simulation_authoring.remove_session(session.replaced)

    if method == "POST" and path == "/api/models":
        session = sessions.create(
            _read_body(environ, MAX_UPLOAD_BYTES), owner=principal, replaces=replaces()
        )
        forget_replaced(session)
        return 201, {"Content-Type": "application/json"}, _json({
            "session_id": session.id,
            "revision": session.revision,
            "replaced": session.replaced,
            "objects": sessions.list_objects(session.id),
        })
    if path == "/api/ui/startup-model" and method in {"GET", "POST"}:
        if method == "GET":
            return 200, {"Content-Type": "application/json"}, _json({
                "available": startup_model is not None,
                "filename": startup_model.name if startup_model else None,
            })
        if startup_model is None:
            raise ValueError("No startup model is configured")
        try:
            if startup_model.stat().st_size > MAX_UPLOAD_BYTES:
                raise ValueError("The startup model exceeds the upload size limit")
            osm = startup_model.read_bytes()
        except OSError as exc:
            raise ValueError(f"The startup model could not be read: {exc.strerror}") from exc
        session = sessions.create(osm, owner=principal, replaces=replaces())
        forget_replaced(session)
        return 201, {"Content-Type": "application/json"}, _json({
            "session_id": session.id,
            "revision": session.revision,
            "replaced": session.replaced,
            "filename": startup_model.name,
            "objects": sessions.list_objects(session.id),
        })
    model_simulations_match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/simulations", path
    )
    if method == "GET" and model_simulations_match:
        if simulation_authoring is None:
            return 503, {"Content-Type": "application/json"}, _json({
                "error": "Native simulation is not enabled"
            })
        return 200, {"Content-Type": "application/json"}, _json({
            "items": simulation_authoring.list_session(
                model_simulations_match.group(1), principal
            )
        })
    if path == "/api/simulations":
        if simulation_authoring is None:
            return 503, {"Content-Type": "application/json"}, _json({
                "error": "Native simulation is not enabled"
            })
        if method == "POST":
            payload = _read_json(environ)
            model_id = payload.get("model_id") if isinstance(payload, dict) else None
            if not isinstance(model_id, str) or not model_id:
                raise ValueError("Simulation request requires model_id")
            return 202, {"Content-Type": "application/json"}, _json(
                simulation_authoring.submit(model_id, payload, principal)
            )
    simulation_match = re.fullmatch(
        r"/api/simulations/([0-9a-f-]+)(?:/(cancel|results))?", path
    )
    if simulation_match:
        if simulation_authoring is None:
            return 503, {"Content-Type": "application/json"}, _json({
                "error": "Native simulation is not enabled"
            })
        job_id, action = simulation_match.groups()
        if method == "GET" and action == "results":
            try:
                result = simulation_authoring.get_results(job_id, principal)
            except ValueError as exc:
                job_status = getattr(exc, "job_status", None)
                if job_status is None:
                    raise
                return 409, {"Content-Type": "application/json"}, _json({
                    "error": str(exc),
                    "status": job_status,
                })
            return 200, {"Content-Type": "application/json"}, _json(result)
        if method == "GET" and action is None:
            return 200, {"Content-Type": "application/json"}, _json(
                simulation_authoring.get_job(job_id, principal)
            )
        if method == "POST" and action == "cancel":
            return 200, {"Content-Type": "application/json"}, _json(
                simulation_authoring.cancel(job_id, principal)
            )
    if method == "GET" and path == "/api/hvac/templates":
        if hvac_authoring is None:
            return 200, {"Content-Type": "application/json"}, _json({
                "available": False,
                "templates": [],
                "connections_available": False,
                "diagrams_available": False,
            })
        return 200, {"Content-Type": "application/json"}, _json({
            "available": True,
            "templates": hvac_authoring.templates(),
            "connections_available": True,
            "diagrams_available": True,
        })
    if method == "GET" and path == "/api/hvac/icons":
        # Keyed by catalog type: the same icons the HVAC diagrams draw.
        headers = {"Content-Type": "application/json", "Cache-Control": "max-age=3600"}
        body = _json({"icons": _hvac_icons(hvac_authoring)})
        if "gzip" in environ.get("HTTP_ACCEPT_ENCODING", ""):
            headers["Content-Encoding"] = "gzip"
            body = gzip.compress(body, compresslevel=6, mtime=0)
        return 200, headers, body
    if method == "GET" and path == "/api/compliance/status":
        return 200, {"Content-Type": "application/json"}, _json({
            "available": compliance_authoring is not None,
        })
    site_match = re.fullmatch(r"/api/models/([0-9a-f-]+)/site", path)
    if site_match and method == "GET":
        session = sessions.get(site_match.group(1))
        return 200, {"Content-Type": "application/json"}, _json({
            **sessions.site(session.id),
            "revision": session.revision,
        })
    if site_match and method == "PUT":
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.update_site(site_match.group(1), _read_json(environ))
        )
    weather_match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/compliance/weather/(epw|ddy)", path
    )
    if method == "GET" and weather_match:
        if compliance_authoring is None:
            return 503, {"Content-Type": "application/json"}, _json({
                "error": "Compliance integration is not enabled"
            })
        return 200, {"Content-Type": "application/json"}, _json(
            compliance_authoring.weather_status(weather_match.group(1))
        )
    if method == "PUT" and weather_match:
        if compliance_authoring is None:
            return 503, {"Content-Type": "application/json"}, _json({
                "error": "Compliance integration is not enabled"
            })
        content = _read_body(environ, MAX_WEATHER_UPLOAD_BYTES)
        result = compliance_authoring.upload_weather(
            weather_match.group(1), weather_match.group(2), content
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)", path)
    if method == "GET" and match:
        session = sessions.get(match.group(1))
        return 200, {"Content-Type": "application/json"}, _json({
            "session_id": session.id,
            "revision": session.revision,
            "objects": sessions.list_objects(session.id),
            "can_undo": bool(session.undo_stack),
            "can_redo": bool(session.redo_stack),
        })
    if method == "DELETE" and match:
        sessions.delete(match.group(1))
        if compliance_authoring is not None:
            compliance_authoring.remove_session(match.group(1))
        if simulation_authoring is not None:
            simulation_authoring.remove_session(match.group(1))
        return 200, {"Content-Type": "application/json"}, _json({"deleted": True})

    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/facility", path)
    if method == "GET" and match:
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.read_facility(match.group(1))
        )

    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/tree", path)
    if method == "GET" and match:
        query = parse_qs(environ.get("QUERY_STRING", ""))
        try:
            offset = int(query.get("offset", ["0"])[0])
            limit = int(query.get("limit", ["200"])[0])
        except ValueError as exc:
            raise ValueError("offset and limit must be integers") from exc
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.read_model_tree(
                match.group(1), query.get("node", ["root"])[0], offset, limit
            )
        )

    match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/compliance/preflight", path
    )
    if method == "POST" and match:
        if compliance_authoring is None:
            return 503, {"Content-Type": "application/json"}, _json({
                "error": "Compliance integration is not enabled"
            })
        return 200, {"Content-Type": "application/json"}, _json(
            compliance_authoring.preflight(match.group(1), _read_json(environ))
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/compliance/jobs", path)
    if method == "POST" and match:
        if compliance_authoring is None:
            return 503, {"Content-Type": "application/json"}, _json({
                "error": "Compliance integration is not enabled"
            })
        return 202, {"Content-Type": "application/json"}, _json(
            compliance_authoring.submit(match.group(1), _read_json(environ))
        )
    match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/compliance/jobs/([0-9a-f-]+)", path
    )
    if match:
        if compliance_authoring is None:
            return 503, {"Content-Type": "application/json"}, _json({
                "error": "Compliance integration is not enabled"
            })
        if method == "GET":
            result = compliance_authoring.get_job(match.group(1), match.group(2))
            return 200, {"Content-Type": "application/json"}, _json(result)
        if method == "DELETE":
            result = compliance_authoring.cancel(match.group(1), match.group(2))
            return 200, {"Content-Type": "application/json"}, _json(result)

    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/space-types", path)
    if method == "GET" and match:
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.space_type_comparison(match.group(1))
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/space-types/assignments", path)
    if method == "POST" and match:
        payload = _read_json(environ)
        if set(payload) != {"handles", "field_id", "value"}:
            raise ValueError("SpaceType assignment requires handles, field_id and value")
        result = sessions.apply_space_type_assignment(
            match.group(1),
            payload["handles"],
            payload["field_id"],
            payload["value"],
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/geometry", path)
    if method == "GET" and match:
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(match.group(1), model_geometry)
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/spaces/([^/]+)", path)
    if method == "GET" and match:
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.read_space(match.group(1), match.group(2))
        )
    match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/spaces/([^/]+)/space-type", path
    )
    if method == "POST" and match:
        payload = _read_json(environ)
        if not isinstance(payload, dict) or set(payload) != {"space_type_handle"}:
            raise ValueError("SpaceType reassignment requires space_type_handle")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.assign_space_type(
                match.group(1), match.group(2), payload["space_type_handle"]
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/objects", path)
    if method == "GET" and match:
        query = parse_qs(environ.get("QUERY_STRING", ""))
        object_type = query.get("type", [None])[0]
        search = query.get("search", [""])[0]
        limit = query.get("limit", ["100"])[0]
        offset = query.get("offset", ["0"])[0]
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.list_objects(
                match.group(1), object_type=object_type, search=search,
                limit=int(limit), offset=int(offset),
            )
        )
    match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/library/insert/preview", path
    )
    if method == "POST" and match:
        payload = _read_json(environ)
        if not isinstance(payload, dict) or set(payload) != {
            "entry_id", "target_handle"
        }:
            raise ValueError("Library insertion preview requires entry_id and target_handle")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_library_insertion(
                match.group(1), payload["entry_id"], payload["target_handle"]
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/library/insert", path)
    if method == "POST" and match:
        payload = _read_json(environ)
        if not isinstance(payload, dict) or set(payload) != {
            "entry_id", "target_handle", "expected_revision"
        }:
            raise ValueError(
                "Library insertion requires entry_id, target_handle and expected_revision"
            )
        result = sessions.insert_library_component(
            match.group(1),
            payload["entry_id"],
            payload["target_handle"],
            expected_revision=payload["expected_revision"],
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/objects/actions/preview", path
    )
    if method == "POST" and match:
        payload = _read_json(environ)
        if not isinstance(payload, dict) or "action" not in payload:
            raise ValueError("Object-action preview requires action")
        action = payload["action"]
        allowed = (
            {"action", "handles"}
            if action in {"duplicate", "delete"}
            else {"action", "object_types"}
            if action == "purge"
            else {"action", "source_handle", "target_handle"}
            if action == "consolidate"
            else {"action"}
        )
        if set(payload) != allowed:
            raise ValueError("Object-action preview contains unsupported fields")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_object_action(
                match.group(1),
                action=action,
                handles=payload.get("handles"),
                object_types=payload.get("object_types"),
                source_handle=payload.get("source_handle"),
                target_handle=payload.get("target_handle"),
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/objects/actions", path)
    if method == "POST" and match:
        payload = _read_json(environ)
        if not isinstance(payload, dict) or "action" not in payload:
            raise ValueError("Object action requires action")
        allowed = (
            {
                "action", "handles", "expected_revision", "expected_created",
            }
            if payload["action"] == "duplicate"
            else {
                "action", "source_handle", "target_handle", "expected_revision",
                "expected_removed_handles", "expected_rewired",
            }
            if payload["action"] == "consolidate"
            else {
                "action", "handles", "expected_revision",
                "expected_removed_handles",
            }
            if payload["action"] == "delete"
            else {
                "action", "object_types", "expected_revision",
                "expected_removed_handles",
            }
            if payload["action"] == "purge"
            else {"action"}
        )
        if set(payload) != allowed:
            raise ValueError("Object action contains unsupported fields")
        result = sessions.apply_object_action(
            match.group(1),
            action=payload["action"],
            handles=payload.get("handles"),
            object_types=payload.get("object_types"),
            expected_revision=payload.get("expected_revision"),
            expected_removed_handles=payload.get("expected_removed_handles"),
            expected_created=payload.get("expected_created"),
            source_handle=payload.get("source_handle"),
            target_handle=payload.get("target_handle"),
            expected_rewired=payload.get("expected_rewired"),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/simulation-settings", path)
    if method == "GET" and match:
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(match.group(1), simulation_settings)
        )
    if method == "PUT" and match:
        settings = _read_json(environ)
        result = sessions.apply_model_mutation(
            match.group(1),
            operation="update_simulation_settings",
            target="Simulation run period and timestep",
            inputs=settings,
            mutation=lambda model: update_simulation_settings(model, settings),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/objects/([^/]+)", path)
    if method == "GET" and match:
        query = parse_qs(environ.get("QUERY_STRING", ""))
        unit_system = query.get("units", ["SI"])[0]
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.read_object(match.group(1), match.group(2), unit_system=unit_system)
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/schedule-rules", path)
    if method == "GET" and match:
        query = parse_qs(environ.get("QUERY_STRING", ""))
        ruleset_handle = query.get("ruleset_handle", [""])[0]
        if not ruleset_handle:
            raise ValueError("A Schedule:Ruleset handle is required")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.list_schedule_rules(match.group(1), ruleset_handle)
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/output-variables", path)
    if method == "GET" and match:
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.list_output_variables(match.group(1))
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/diagrams", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC diagrams are not enabled")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                hvac_authoring.diagrams,
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/relationships/([a-z0-9_-]+)", path)
    if method == "GET" and match:
        query = parse_qs(environ.get("QUERY_STRING", ""))
        handle = query.get("handle", [""])[0]
        if not handle:
            raise ValueError("A model object handle is required")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.list_related_objects(match.group(1), handle, match.group(2))
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/zones", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC template authoring is not enabled")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {"items": hvac_authoring.eligible_zones(model)},
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/zone-eligibility", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC template authoring is not enabled")
        query = parse_qs(environ.get("QUERY_STRING", ""))
        replace_existing = query.get("replace_existing", ["false"])[0]
        if replace_existing not in {"true", "false"}:
            raise ValueError("replace_existing must be true or false")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {
                    "items": hvac_authoring.zone_eligibility(
                        model, replace_existing == "true"
                    )
                },
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/plant-loops", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC template authoring is not enabled")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {"items": hvac_authoring.plant_loops(model)},
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/components", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC template authoring is not enabled")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {"items": hvac_authoring.plant_components(model)},
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/topology-components", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {"items": hvac_authoring.topology_components(model)},
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/air-loops", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {"items": hvac_authoring.air_loops(model)},
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/zones/all", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {"items": hvac_authoring.air_zones(model)},
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/air-terminals", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {"items": hvac_authoring.air_terminals(model)},
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/supply-nodes", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        query = parse_qs(environ.get("QUERY_STRING", ""))
        air_loop_handle = query.get("air_loop_handle", [""])[0]
        if not air_loop_handle:
            raise ValueError("An air_loop_handle query parameter is required")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: {
                    "items": hvac_authoring.air_supply_nodes(model, air_loop_handle)
                },
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/zone-equipment", path)
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        query = parse_qs(environ.get("QUERY_STRING", ""))
        zone_handle = query.get("zone_handle", [""])[0]
        if not zone_handle:
            raise ValueError("A zone_handle query parameter is required")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: hvac_authoring.zone_equipment(model, zone_handle),
            )
        )
    match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/hvac/zone-equipment/options", path
    )
    if method == "GET" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        query = parse_qs(environ.get("QUERY_STRING", ""))
        zone_handle = query.get("zone_handle", [""])[0]
        if not zone_handle:
            raise ValueError("A zone_handle query parameter is required")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.inspect_model(
                match.group(1),
                lambda model: hvac_authoring.zone_equipment_options(model, zone_handle),
            )
        )
    match = re.fullmatch(
        r"/api/models/([0-9a-f-]+)/hvac/zone-equipment/preview", path
    )
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        allowed = {
            "action", "zone_handle", "equipment_handle", "equipment_type",
            "plant_loop_handle",
        }
        if (
            not isinstance(payload, dict)
            or not {"action", "zone_handle"}.issubset(payload)
            or set(payload) - allowed
        ):
            raise ValueError(
                "Zone-equipment preview requires action and zone_handle, with "
                "optional equipment selection fields"
            )
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(
                match.group(1),
                lambda model: hvac_authoring.preview_zone_equipment(model, payload),
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/zone-equipment", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        required = {"action", "zone_handle", "expected_zone_equipment_handles"}
        optional = {"equipment_handle", "equipment_type", "plant_loop_handle"}
        if (
            not isinstance(payload, dict)
            or not required.issubset(payload)
            or set(payload) - required - optional
        ):
            raise ValueError(
                "Zone-equipment edit requires action, zone_handle and the previewed "
                "expected_zone_equipment_handles"
            )
        if (
            not isinstance(payload["expected_zone_equipment_handles"], list)
            or not all(
                isinstance(item, str)
                for item in payload["expected_zone_equipment_handles"]
            )
        ):
            raise ValueError("expected_zone_equipment_handles must be a list of handles")
        result = sessions.apply_model_mutation(
            match.group(1),
            operation=f"{payload['action']}_zone_equipment",
            target=f"ThermalZone {payload['zone_handle']}",
            inputs=payload,
            mutation=lambda model: hvac_authoring.edit_zone_equipment(model, payload),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/air-zone/preview", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        required = {"action", "air_loop_handle", "zone_handle"}
        optional = {"terminal_handle", "replace_existing", "expected_removed_handles"}
        if not required.issubset(payload) or set(payload) - required - optional:
            raise ValueError("Air-zone preview requires action, air_loop_handle and zone_handle")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(
                match.group(1),
                lambda model: hvac_authoring.preview_air_zone(
                    model,
                    payload["action"],
                    payload["air_loop_handle"],
                    payload["zone_handle"],
                    payload.get("terminal_handle"),
                    payload.get("replace_existing", False),
                    payload.get("expected_removed_handles"),
                ),
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/air-zone", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        required = {
            "action", "air_loop_handle", "zone_handle", "expected_removed_handles"
        }
        optional = {"terminal_handle", "replace_existing"}
        if not required.issubset(payload) or set(payload) - required - optional:
            raise ValueError(
                "Air-zone edit requires action, air_loop_handle, zone_handle and "
                "expected_removed_handles"
            )
        if (
            not isinstance(payload["expected_removed_handles"], list)
            or not all(isinstance(item, str) for item in payload["expected_removed_handles"])
        ):
            raise ValueError("expected_removed_handles must be a list of handles")
        result = sessions.apply_model_mutation(
            match.group(1),
            operation=f"{payload['action']}_air_loop_zone",
            target=f"AirLoopHVAC {payload['air_loop_handle']}",
            inputs=payload,
            mutation=lambda model: hvac_authoring.edit_air_zone(
                model,
                payload["action"],
                payload["air_loop_handle"],
                payload["zone_handle"],
                payload.get("terminal_handle"),
                payload.get("replace_existing", False),
                payload["expected_removed_handles"],
            ),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/air-zones/preview", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        if set(payload) != {"air_loop_handle", "changes"}:
            raise ValueError("Air-zone batch preview requires air_loop_handle and changes")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(
                match.group(1),
                lambda model: hvac_authoring.preview_air_zones(
                    model, payload["air_loop_handle"], payload["changes"]
                ),
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/air-zones", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        required = {
            "air_loop_handle", "changes", "expected_removed_handles",
            "expected_zone_assignments",
        }
        if set(payload) != required:
            raise ValueError(
                "Air-zone batch edit requires air_loop_handle, changes and "
                "expected_removed_handles"
            )
        if (
            not isinstance(payload["expected_removed_handles"], list)
            or not all(isinstance(item, str) for item in payload["expected_removed_handles"])
        ):
            raise ValueError("expected_removed_handles must be a list of handles")
        result = sessions.apply_model_mutation(
            match.group(1),
            operation="edit_air_loop_zones",
            target=f"AirLoopHVAC {payload['air_loop_handle']}",
            inputs=payload,
            mutation=lambda model: hvac_authoring.edit_air_zones(
                model,
                payload["air_loop_handle"],
                payload["changes"],
                payload["expected_removed_handles"],
                payload["expected_zone_assignments"],
            ),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/air-supply/preview", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        required = {"action", "air_loop_handle", "component_handle"}
        optional = {"node_handle"}
        if not required.issubset(payload) or set(payload) - required - optional:
            raise ValueError(
                "Air-supply preview requires action, air_loop_handle and component_handle"
            )
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(
                match.group(1),
                lambda model: hvac_authoring.preview_air_supply(
                    model,
                    payload["action"],
                    payload["air_loop_handle"],
                    payload["component_handle"],
                    payload.get("node_handle"),
                ),
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/air-supply", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        required = {
            "action", "air_loop_handle", "component_handle", "expected_removed_handles"
        }
        optional = {"node_handle"}
        if not required.issubset(payload) or set(payload) - required - optional:
            raise ValueError(
                "Air-supply edit requires action, air_loop_handle, component_handle and "
                "expected_removed_handles"
            )
        if (
            not isinstance(payload["expected_removed_handles"], list)
            or not all(isinstance(item, str) for item in payload["expected_removed_handles"])
        ):
            raise ValueError("expected_removed_handles must be a list of handles")
        result = sessions.apply_model_mutation(
            match.group(1),
            operation=f"{payload['action']}_air_loop_supply_component",
            target=f"AirLoopHVAC {payload['air_loop_handle']}",
            inputs=payload,
            mutation=lambda model: hvac_authoring.edit_air_supply(
                model,
                payload["action"],
                payload["air_loop_handle"],
                payload["component_handle"],
                payload.get("node_handle"),
                payload["expected_removed_handles"],
            ),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/plant-disconnection/preview", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        if set(payload) != {"plant_loop_handle", "component_handle", "side"}:
            raise ValueError("Plant disconnection preview requires loop, component and side")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(
                match.group(1),
                lambda model: hvac_authoring.disconnect_plant_component(
                    model,
                    payload["plant_loop_handle"],
                    payload["component_handle"],
                    payload["side"],
                ),
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/plant-disconnection", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        required = {
            "plant_loop_handle", "component_handle", "side", "expected_removed_handles"
        }
        if set(payload) != required:
            raise ValueError(
                "Plant disconnection requires loop, component, side and "
                "expected_removed_handles"
            )
        if (
            not isinstance(payload["expected_removed_handles"], list)
            or not all(isinstance(item, str) for item in payload["expected_removed_handles"])
        ):
            raise ValueError("expected_removed_handles must be a list of handles")
        result = sessions.apply_model_mutation(
            match.group(1),
            operation="disconnect_plant_component",
            target=f"PlantLoop {payload['plant_loop_handle']}",
            inputs=payload,
            mutation=lambda model: hvac_authoring.disconnect_plant_component(
                model,
                payload["plant_loop_handle"],
                payload["component_handle"],
                payload["side"],
                payload["expected_removed_handles"],
            ),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/zone-priority/preview", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        if set(payload) != {"zone_handle", "equipment_handle", "load", "priority"}:
            raise ValueError("Priority preview requires zone, equipment, load and priority")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(
                match.group(1),
                lambda model: hvac_authoring.preview_zone_priority(
                    model,
                    payload["zone_handle"],
                    payload["equipment_handle"],
                    payload["load"],
                    payload["priority"],
                ),
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/zone-priority", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        if set(payload) != {"zone_handle", "equipment_handle", "load", "priority"}:
            raise ValueError("Priority update requires zone, equipment, load and priority")
        result = sessions.apply_model_mutation(
            match.group(1),
            operation="set_zone_equipment_priority",
            target=f"ThermalZone {payload['zone_handle']}",
            inputs=payload,
            mutation=lambda model: hvac_authoring.set_zone_priority(
                model,
                payload["zone_handle"],
                payload["equipment_handle"],
                payload["load"],
                payload["priority"],
            ),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/component-deletion/preview", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        if set(payload) != {"component_handle"}:
            raise ValueError("Component deletion preview requires component_handle")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(
                match.group(1),
                lambda model: hvac_authoring.preview_component_delete(
                    model, payload["component_handle"]
                ),
            )
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/component-deletion", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC topology editing is not enabled")
        payload = _read_json(environ)
        if (
            set(payload) != {"component_handle", "expected_removed_handles"}
            or not isinstance(payload["expected_removed_handles"], list)
            or not all(isinstance(item, str) for item in payload["expected_removed_handles"])
        ):
            raise ValueError(
                "Component deletion requires component_handle and expected_removed_handles"
            )
        result = sessions.apply_model_mutation(
            match.group(1),
            operation="delete_hvac_component",
            target=f"HVACComponent {payload['component_handle']}",
            inputs=payload,
            mutation=lambda model: hvac_authoring.delete_component(
                model,
                payload["component_handle"],
                payload["expected_removed_handles"],
            ),
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/preview", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC template authoring is not enabled")
        payload = _read_json(environ)
        required = {"template_id", "zone_handles"}
        optional = {
            "control_zone_handle", "replace_existing", "plant_sharing"
        }
        if not required.issubset(payload) or set(payload) - required - optional:
            raise ValueError(
                "Preview requires template_id and zone_handles, with optional "
                "control_zone_handle, replace_existing and plant_sharing"
            )

        def preview_mutation(model):
            return hvac_authoring.preview(
                model,
                payload["template_id"],
                payload["zone_handles"],
                payload.get("control_zone_handle"),
                payload.get("replace_existing", False),
                payload.get("plant_sharing", "reuse_compatible"),
            )

        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(match.group(1), preview_mutation)
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/connection/preview", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC template authoring is not enabled")
        payload = _read_json(environ)
        if set(payload) != {"plant_loop_handle", "component_handle", "side"}:
            raise ValueError(
                "Connection preview requires only plant_loop_handle, component_handle and side"
            )

        def preview_connection(model):
            return hvac_authoring.preview_connection(
                model,
                payload["plant_loop_handle"],
                payload["component_handle"],
                payload["side"],
            )

        return 200, {"Content-Type": "application/json"}, _json(
            sessions.preview_model_mutation(match.group(1), preview_connection)
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/build", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC template authoring is not enabled")
        payload = _read_json(environ)
        required = {
            "template_id", "zone_handles", "expected_removed_handles"
        }
        optional = {
            "control_zone_handle", "replace_existing", "plant_sharing"
        }
        if not required.issubset(payload) or set(payload) - required - optional:
            raise ValueError(
                "Build requires template_id, zone_handles and "
                "expected_removed_handles"
            )
        if (
            not isinstance(payload["expected_removed_handles"], list)
            or not all(isinstance(item, str) for item in payload["expected_removed_handles"])
        ):
            raise ValueError("expected_removed_handles must be a list of handles")
        template_id = payload["template_id"]

        def build_mutation(model):
            return hvac_authoring.build(
                model,
                template_id,
                payload["zone_handles"],
                payload.get("control_zone_handle"),
                payload.get("replace_existing", False),
                payload.get("plant_sharing", "reuse_compatible"),
                payload["expected_removed_handles"],
            )

        result = sessions.apply_model_mutation(
            match.group(1),
            operation="build_hvac_template",
            target=f"HVAC template {template_id}",
            inputs=payload,
            mutation=build_mutation,
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/hvac/connection", path)
    if method == "POST" and match:
        if hvac_authoring is None:
            raise ValueError("HVAC template authoring is not enabled")
        payload = _read_json(environ)
        if set(payload) != {"plant_loop_handle", "component_handle", "side"}:
            raise ValueError(
                "Connection requires only plant_loop_handle, component_handle and side"
            )
        plant_loop_handle = payload["plant_loop_handle"]
        component_handle = payload["component_handle"]
        side = payload["side"]

        def connect_component(model):
            return hvac_authoring.connect(
                model, plant_loop_handle, component_handle, side
            )

        result = sessions.apply_model_mutation(
            match.group(1),
            operation="connect_hvac_component",
            target=f"PlantLoop {plant_loop_handle}",
            inputs={
                "plant_loop_handle": plant_loop_handle,
                "component_handle": component_handle,
                "side": side,
            },
            mutation=connect_component,
        )
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/commands", path)
    if method == "POST" and match:
        result = sessions.apply_command(match.group(1), _read_json(environ))
        return 200, {"Content-Type": "application/json"}, _json(result)
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/audit", path)
    if method == "GET" and match:
        return 200, {"Content-Type": "application/json"}, _json(sessions.audit_entries(match.group(1)))
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/history", path)
    if method == "POST" and match:
        action = _read_json(environ).get("action")
        return 200, {"Content-Type": "application/json"}, _json(
            sessions.history(match.group(1), action)
        )
    match = re.fullmatch(r"/api/models/([0-9a-f-]+)/download", path)
    if method == "GET" and match:
        return 200, {
            "Content-Type": "application/octet-stream",
            "Content-Disposition": 'attachment; filename="openstudio-model.osm"',
        }, sessions.download(match.group(1))
    return 404, {"Content-Type": "application/json"}, _json({"error": "Not found"})


def _read_body(environ, maximum: int) -> bytes:
    try:
        length = int(environ.get("CONTENT_LENGTH") or "0")
    except ValueError as exc:
        raise ValueError("Invalid Content-Length") from exc
    if length <= 0 or length > maximum:
        raise ValueError(f"Request body must be between 1 and {maximum} bytes")
    body = environ["wsgi.input"].read(length)
    if len(body) != length:
        raise ValueError("Request body ended before Content-Length")
    return body


def _read_json(environ) -> dict:
    body = _read_body(environ, MAX_JSON_BYTES)
    try:
        value = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ValueError("Request body must be valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("Request JSON must be an object")
    return value


_VENDOR_ASSETS = frozenset({
    "vendor/three-0.188.0/three.core.js",
    "vendor/three-0.188.0/three.module.js",
    "vendor/three-0.188.0/OrbitControls.js",
    "vendor/three-0.188.0/TransformControls.js",
    "vendor/three-mesh-bvh-0.10.1/index.module.js",
})


def _asset(name: str) -> bytes:
    return files("btap.ui").joinpath("static", name).read_bytes()


#: Non-core object types a composer prompt may add from a search of the request.
PROMPT_SEARCH_LIMIT = 20
_PROMPT_STOP_WORDS = frozenset({
    "with", "that", "this", "from", "show", "edit", "want", "form", "into", "only",
    "have", "each", "make", "list", "field", "fields", "pour", "avec", "dans",
    "afficher", "modifier", "formulaire", "the", "and",
})


def _prompt_object_types(message: str, extra_types=()) -> dict:
    """The catalog entries a composer prompt carries.

    The catalog covers every OpenStudio type, which is far too much for one
    prompt, so a prompt carries the established workflow (`core`) types, any
    type the current form already uses, and at most PROMPT_SEARCH_LIMIT other
    types whose name or label matches a word of the request.
    """
    objects = get_catalog()["objects"]
    chosen = {name for name, item in objects.items() if item.get("core")}
    chosen.update(name for name in extra_types if name in objects)
    words = {
        word[:-1] if word.endswith("s") else word
        for word in re.findall(r"[\w:-]{4,}", message.casefold())
    } - _PROMPT_STOP_WORDS
    scored = []
    for name, item in objects.items():
        if name in chosen:
            continue
        haystack = f"{name} {item['label']}".casefold()
        score = sum(word in haystack for word in words)
        if score:
            scored.append((-score, name))
    found = [name for _, name in sorted(scored)[:PROMPT_SEARCH_LIMIT]]
    chosen.update(found)
    return {name: item for name, item in objects.items() if name in chosen}


@functools.cache
def _hvac_icons(hvac_authoring) -> dict[str, str]:
    if hvac_authoring is None:
        return {}
    icons = hvac_authoring.type_icons()
    by_type = {}
    for name, entry in get_catalog()["objects"].items():
        icon = icons.get(re.sub(r"[^A-Za-z0-9]", "_", entry["idd_name"]))
        if icon:
            by_type[name] = icon
    return by_type


def _gzipped_catalog() -> bytes:
    return gzip.compress(_json(get_catalog()), compresslevel=6, mtime=0)


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _respond(start_response, status: int, body, headers=None):
    if isinstance(body, dict):
        body = _json(body)
    headers = dict(headers or {})
    headers.setdefault("Content-Length", str(len(body)))
    message = {
        200: "OK",
        201: "Created",
        202: "Accepted",
        400: "Bad Request",
        401: "Unauthorized",
        409: "Conflict",
        429: "Too Many Requests",
        404: "Not Found",
        503: "Service Unavailable",
    }.get(status, "Internal Server Error")
    start_response(f"{status} {message}", list(headers.items()))
    return [body]


def _geometry_operation() -> dict:
    def array(items: dict) -> dict:
        return {"type": "array", "items": items}

    def record(**properties: dict) -> dict:
        return {"type": "object", "properties": properties, "required": list(properties)}

    string = {"type": "string"}
    nullable_string = {"type": ["string", "null"]}
    number = {"type": "number"}
    vertex = {
        **array(number),
        "minItems": 3,
        "maxItems": 3,
        "description": "[x, y, z] in metres in the building coordinate frame.",
    }
    polygon = {
        "handle": string, "name": string, "surface_type": string, "vertices": array(vertex),
    }
    surface = record(
        **polygon, outside_boundary_condition=string, subsurfaces=array(record(**polygon)),
    )
    space = record(
        handle=string, name=string, floor_area_m2=number, volume_m3=number, surfaces=array(surface),
    )
    story = record(handle=nullable_string, name=nullable_string, spaces=array(space))
    return {
        "summary": "Read OpenStudio model geometry by story and Space",
        "description": (
            "Read-only Space surfaces and their openings, in building-relative metres "
            "(the building north axis is not applied). Empty stories are omitted; "
            "unassigned Spaces are grouped in a single story with null handle and name. "
            "The complete result is returned or the request fails; no geometry is truncated."
        ),
        "parameters": [
            {"name": "session_id", "in": "path", "required": True, "schema": string},
        ],
        "responses": {
            "200": {
                "description": "SDK geometry and Space floor area and volume, without multipliers",
                "content": {"application/json": {"schema": record(stories=array(story))}},
            },
            "400": {
                "description": (
                    "Unknown, expired or inaccessible model session; non-finite geometry; "
                    f"or over {MAX_GEOMETRY_ITEMS:,} geometry items "
                    "(Spaces, surfaces, subsurfaces and vertices combined)."
                ),
                "content": {"application/json": {"schema": record(error=string)}},
            },
            "401": {"description": "Missing or invalid credentials"},
        },
    }


def _openapi() -> dict:
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "BTAP OpenStudio UI API",
            "version": "0.1.0",
            "description": "Catalog-driven forms and validated OpenStudio model commands.",
        },
        "paths": {
            "/api/catalog": {"get": {"summary": "Get the generated IDD object catalog"}},
            "/api/relationships": {"get": {"summary": "Get supported model relationship definitions"}},
            "/api/ui/library": {"get": {"summary": "List locally approved typed library entries and safe object-action types"}},
            "/api/ui/object-actions": {"get": {"summary": "List supported reversible object actions"}},
            "/api/models": {"post": {
                "summary": (
                    "Upload an OSM and create a model session; ?replaces=<your session id> "
                    "frees that session in the same request"
                ),
            }},
            "/api/simulations": {
                "post": {
                    "summary": "Queue a native EnergyPlus simulation for a model session",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["model_id"],
                                    "properties": {
                                        "model_id": {"type": "string"},
                                        "settings": {
                                            "type": "object",
                                            "description": (
                                                "Optional run settings: start_month, start_day, "
                                                "end_month, end_day and timesteps_per_hour."
                                            ),
                                        },
                                    },
                                }
                            }
                        },
                    },
                    "responses": {
                        "202": {
                            "description": "Queued simulation",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["job_id", "status", "progress"],
                                        "properties": {
                                            "job_id": {"type": "string"},
                                            "status": {
                                                "enum": [
                                                    "queued", "running", "cancelling",
                                                    "succeeded", "failed", "cancelled",
                                                ]
                                            },
                                            "progress": {
                                                "type": "integer",
                                                "minimum": 0,
                                                "maximum": 100,
                                            },
                                            "message": {"type": "string"},
                                            "error": {"type": "string"},
                                        },
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/api/simulations/{job_id}": {
                "get": {"summary": "Read the native simulation job status"}
            },
            "/api/models/{session_id}/simulations": {
                "get": {
                    "summary": "List retained simulations for a model session",
                    "parameters": [{
                        "name": "session_id",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                    }],
                    "responses": {
                        "200": {
                            "description": "Retained jobs, newest first",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["items"],
                                        "properties": {
                                            "items": {
                                                "type": "array",
                                                "items": {
                                                    "type": "object",
                                                    "required": [
                                                        "job_id", "status", "progress",
                                                        "message", "source_revision",
                                                        "created_at",
                                                    ],
                                                    "properties": {
                                                        "job_id": {"type": "string"},
                                                        "status": {"type": "string"},
                                                        "progress": {"type": "integer"},
                                                        "message": {"type": "string"},
                                                        "error": {"type": "string"},
                                                        "source_revision": {
                                                            "type": "integer",
                                                        },
                                                        "created_at": {
                                                            "type": "string",
                                                            "format": "date-time",
                                                        },
                                                    },
                                                },
                                            },
                                        },
                                    },
                                },
                            },
                        },
                        "400": {"description": "Unknown or unauthorized model session"},
                    },
                },
            },
            "/api/simulations/{job_id}/results": {
                "get": {
                    "summary": "Read output from a completed, successful simulation",
                    "parameters": [{
                        "name": "job_id",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                    }],
                    "responses": {
                        "200": {
                            "description": "Simulation output and source revision state",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": [
                                            "job_id", "source_revision",
                                            "current_revision", "stale", "clean",
                                            "energy", "unmet_hours",
                                        ],
                                        "properties": {
                                            "job_id": {"type": "string"},
                                            "source_revision": {"type": "integer"},
                                            "current_revision": {"type": "integer"},
                                            "stale": {"type": "boolean"},
                                            "clean": {"type": "boolean"},
                                            "energy": {
                                                "type": ["object", "null"],
                                            },
                                            "unmet_hours": {
                                                "type": ["object", "null"],
                                            },
                                        },
                                    },
                                },
                            },
                        },
                        "400": {"description": "Unknown or unauthorized simulation job"},
                        "409": {
                            "description": "Results unavailable for the current job status",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["error", "status"],
                                        "properties": {
                                            "error": {"type": "string"},
                                            "status": {"type": "string"},
                                        },
                                    },
                                },
                            },
                        },
                    },
                },
            },
            "/api/simulations/{job_id}/cancel": {
                "post": {"summary": "Cancel a queued or running native simulation"}
            },
            "/api/models/{session_id}": {
                "get": {"summary": "Resume a model session: revision, objects and history state"},
                "delete": {"summary": "Delete a model session and its stored state"}
            },
            "/api/compliance/status": {"get": {"summary": "Check compliance integration availability"}},
            "/api/models/{session_id}/compliance/weather/{kind}": {
                "get": {"summary": "Check weather-file readiness"},
                "put": {"summary": "Upload an EPW or DDY for preflight and compliance"}
            },
            "/api/models/{session_id}/site": {
                "get": {"summary": "Read site location fields"},
                "put": {"summary": "Update supported site location fields"}
            },
            "/api/models/{session_id}/compliance/preflight": {
                "post": {"summary": "Run NECB input gates without sizing or simulation"}
            },
            "/api/models/{session_id}/compliance/jobs": {
                "post": {"summary": "Queue a full compliance determination"}
            },
            "/api/models/{session_id}/compliance/jobs/{job_id}": {
                "get": {"summary": "Read a compliance job and its report/audit"},
                "delete": {"summary": "Cancel a queued or running compliance job"}
            },
            "/api/models/{session_id}/objects": {"get": {"summary": "List model objects"}},
            "/api/models/{session_id}/library/insert/preview": {
                "post": {"summary": "Preview appending a curated Material layer to a Construction"}
            },
            "/api/models/{session_id}/library/insert": {
                "post": {"summary": "Insert a curated Material layer as one undoable change"}
            },
            "/api/models/{session_id}/objects/actions/preview": {
                "post": {"summary": "Preview supported duplication, orphan cleanup or Material consolidation effects"}
            },
            "/api/models/{session_id}/objects/actions": {
                "post": {"summary": "Confirm a matching object-action preview as one undoable change"}
            },
            "/api/models/{session_id}/space-types": {
                "get": {"summary": "Compare SpaceType loads and default assignments"}
            },
            "/api/models/{session_id}/space-types/assignments": {
                "post": {"summary": "Apply one confirmed SpaceType assignment to selected rows"}
            },
            "/api/models/{session_id}/geometry": {"get": _geometry_operation()},
            "/api/models/{session_id}/spaces/{space_handle}": {
                "get": {
                    "summary": "Read a Space's zone, SpaceType, effective defaults, loads and surfaces"
                }
            },
            "/api/models/{session_id}/spaces/{space_handle}/space-type": {
                "post": {
                    "summary": "Assign or clear a SpaceType on one Space as an undoable change"
                }
            },
            "/api/models/{session_id}/facility": {
                "get": {"summary": "Read the building, stories and story-space relationships"}
            },
            "/api/ui/startup-model": {
                "get": {"summary": "Report whether the server was started with a model to open"},
                "post": {"summary": "Open the startup model in a new session (re-read from disk)"},
            },
            "/api/models/{session_id}/tree": {
                "get": {
                    "summary": (
                        "Page one building-tree node's children "
                        "(Building, story, space, surface, sub-surface)"
                    )
                }
            },
            "/api/models/{session_id}/simulation-settings": {
                "get": {"summary": "Read supported run-period and timestep settings"},
                "put": {"summary": "Update supported run-period and timestep settings"},
            },
            "/api/models/{session_id}/schedule-rules": {
                "get": {"summary": "List rules and priorities in a Schedule:Ruleset"}
            },
            "/api/models/{session_id}/output-variables": {
                "get": {"summary": "List configured Output:Variable requests and supported reporting frequencies"}
            },
            "/api/models/{session_id}/hvac/diagrams": {
                "get": {"summary": "Render model HVAC loop diagrams and list selectable components"}
            },
            "/api/models/{session_id}/relationships/{relationship_id}": {
                "get": {"summary": "Resolve a supported relationship for a model object"}
            },
            "/api/hvac/templates": {"get": {"summary": "List supported HVAC authoring templates"}},
            "/api/hvac/icons": {"get": {"summary": "Get the icon of every HVAC object type"}},
            "/api/models/{session_id}/hvac/zones": {
                "get": {"summary": "List thermal zones eligible for a non-replacing HVAC build"}
            },
            "/api/models/{session_id}/hvac/zone-eligibility": {
                "get": {"summary": "List zone eligibility and replacement reasons"}
            },
            "/api/models/{session_id}/hvac/plant-loops": {
                "get": {"summary": "List plant loops available for an explicit branch connection"}
            },
            "/api/models/{session_id}/hvac/components": {
                "get": {"summary": "List existing HVAC components not already on a plant loop"}
            },
            "/api/models/{session_id}/hvac/topology-components": {
                "get": {"summary": "List HVAC equipment with current air and plant loop membership"}
            },
            "/api/models/{session_id}/hvac/air-loops": {
                "get": {"summary": "List air loops for explicit zone and supply edits"}
            },
            "/api/models/{session_id}/hvac/zones/all": {
                "get": {"summary": "List zone HVAC, sizing and thermostat assignments"}
            },
            "/api/models/{session_id}/hvac/air-terminals": {
                "get": {"summary": "List detached air terminals available for zone branches"}
            },
            "/api/models/{session_id}/hvac/supply-nodes": {
                "get": {"summary": "List ordered supply nodes for an air loop"}
            },
            "/api/models/{session_id}/hvac/zone-equipment": {
                "get": {"summary": "List zone equipment and heating/cooling priorities"},
                "post": {"summary": "Add or disconnect a zone equipment component"}
            },
            "/api/models/{session_id}/hvac/zone-equipment/options": {
                "get": {"summary": "List reusable equipment and plant loops for a zone"}
            },
            "/api/models/{session_id}/hvac/zone-equipment/preview": {
                "post": {"summary": "Preview adding or disconnecting zone equipment"}
            },
            "/api/models/{session_id}/hvac/air-zone/preview": {
                "post": {"summary": "Preview an AirLoop zone attach, move or disconnect"}
            },
            "/api/models/{session_id}/hvac/air-zone": {
                "post": {"summary": "Apply a confirmed AirLoop zone branch edit"}
            },
            "/api/models/{session_id}/hvac/air-zones/preview": {
                "post": {"summary": "Preview one undoable batch of AirLoop zone changes"}
            },
            "/api/models/{session_id}/hvac/air-zones": {
                "post": {"summary": "Apply a confirmed batch of AirLoop zone changes"}
            },
            "/api/models/{session_id}/hvac/air-supply/preview": {
                "post": {"summary": "Preview an AirLoop supply component edit"}
            },
            "/api/models/{session_id}/hvac/air-supply": {
                "post": {"summary": "Connect, disconnect or reorder a supply component"}
            },
            "/api/models/{session_id}/hvac/plant-disconnection/preview": {
                "post": {"summary": "Preview disconnecting a PlantLoop component"}
            },
            "/api/models/{session_id}/hvac/plant-disconnection": {
                "post": {"summary": "Disconnect a PlantLoop component without deleting it"}
            },
            "/api/models/{session_id}/hvac/zone-priority/preview": {
                "post": {"summary": "Preview a zone-equipment priority change"}
            },
            "/api/models/{session_id}/hvac/zone-priority": {
                "post": {"summary": "Set a zone-equipment heating or cooling priority"}
            },
            "/api/models/{session_id}/hvac/component-deletion/preview": {
                "post": {"summary": "Preview component deletion and dependent objects"}
            },
            "/api/models/{session_id}/hvac/component-deletion": {
                "post": {"summary": "Delete a confirmed detached HVAC component"}
            },
            "/api/models/{session_id}/hvac/preview": {
                "post": {"summary": "Preview a clean HVAC template build across selected zones"}
            },
            "/api/models/{session_id}/hvac/build": {
                "post": {"summary": "Build a reviewed HVAC template as one undoable change"}
            },
            "/api/models/{session_id}/hvac/connection/preview": {
                "post": {"summary": "Preview connecting an existing component to a plant loop"}
            },
            "/api/models/{session_id}/hvac/connection": {
                "post": {"summary": "Connect an existing component to a plant loop as one undoable change"}
            },
            "/api/models/{session_id}/commands": {"post": {"summary": "Apply a validated model command"}},
            "/api/models/{session_id}/history": {"post": {"summary": "Undo or redo a model command"}},
            "/api/models/{session_id}/download": {"get": {"summary": "Download the current OSM"}},
            "/api/ui/translations": {
                "get": {"summary": "Get English or French UI translations"}
            },
            "/api/ui/operation-proposal-schema": {
                "get": {"summary": "Return the operation-proposal JSON Schema"}
            },
            "/api/ui/compose": {"post": {"summary": "Compose a validated form using the configured LLM"}},
            "/api/ui/patch": {
                "post": {"summary": "Patch the current form spec using the configured LLM"}
            },
            "/api/ui/propose": {
                "post": {
                    "summary": "Propose a validated user-confirmed model operation"
                }
            },
            "/mcp": {"post": {"summary": "Stateless MCP JSON-RPC endpoint"}},
        },
    }


class _ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    """Read each connection on its own thread.

    Browsers open spare connections and may leave them idle; on a serial
    server one such socket stalls every other request, including the page's
    module scripts.
    """

    daemon_threads = True


def _serialized(app):
    """Run the application one request at a time, as the serial server did."""
    lock = Lock()

    def serialized_app(environ, start_response):
        with lock:
            response = app(environ, start_response)
            try:
                return [b"".join(response)]
            finally:
                close = getattr(response, "close", None)
                if close is not None:
                    close()

    return serialized_app


class _PreviewRequestHandler(WSGIRequestHandler):
    # Bound how long an idle connection keeps its handler thread.
    timeout = 5

    def handle(self):
        try:
            super().handle()
        except TimeoutError:
            return


class _QuietHandler(_PreviewRequestHandler):
    """Leave access logging to the application's structured log line."""

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        return


def _make_preview_server(host, port, app, *, handler_class=None):
    return make_server(
        host,
        port,
        _serialized(app),
        server_class=_ThreadingWSGIServer,
        handler_class=handler_class or _PreviewRequestHandler,
    )


def _watch_stdin(server) -> None:
    """Stop the server when the parent closes stdin (desktop sidecar)."""

    def watch():
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except (OSError, ValueError):
            pass
        server.shutdown()

    threading.Thread(target=watch, daemon=True, name="btap-ui-parent-watch").start()


def main(
    argv=None,
    *,
    hvac_authoring=None,
    compliance_authoring=None,
    compliance_factory=None,
    simulation_authoring=None,
    simulation_factory=None,
) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Run the local BTAP OpenStudio UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument(
        "--desktop",
        action="store_true",
        help=(
            "Run as a desktop sidecar: loopback on an ephemeral port with a "
            "per-launch token, print one JSON ready line on stdout and exit "
            "when stdin closes."
        ),
    )
    parser.add_argument(
        "--model",
        metavar="OSM",
        help=(
            "Development: open this OSM automatically whenever the browser has "
            "no session to resume. It is re-read from disk for each new session. "
            "Loopback only."
        ),
    )
    args = parser.parse_args(argv)
    port = args.port if args.port is not None else (0 if args.desktop else 8765)
    remote = args.host not in {"127.0.0.1", "localhost", "::1"}
    try:
        mode = _auth_mode()
    except RuntimeError as exc:
        parser.error(str(exc))
    startup_model = None
    if args.model:
        if remote or mode == "proxy":
            parser.error("--model is a local development option; bind to loopback without proxy auth")
        startup_model = Path(args.model).expanduser().resolve()
        if not startup_model.is_file():
            parser.error(f"--model {args.model} is not a file")
    if args.desktop:
        if remote:
            parser.error("--desktop binds to loopback only")
        if mode != "token":
            parser.error("--desktop uses its own per-launch token; unset BTAP_UI_AUTH_MODE")
        os.environ["BTAP_UI_API_TOKEN"] = secrets.token_urlsafe(32)
    if mode == "proxy" and len(os.environ.get("BTAP_UI_API_TOKEN", "")) < 32:
        parser.error("proxy authentication requires a BTAP_UI_API_TOKEN of at least 32 characters")
    max_sessions = int(os.environ.get("BTAP_UI_MAX_SESSIONS", "3"))
    per_user = (
        int(os.environ.get("BTAP_UI_MAX_SESSIONS_PER_USER", "1"))
        if mode == "proxy"
        else None
    )
    if remote:
        token = os.environ.get("BTAP_UI_API_TOKEN", "")
        if len(token) < 32:
            parser.error("non-local binding requires a BTAP_UI_API_TOKEN of at least 32 characters")
        if os.environ.get("BTAP_UI_ALLOW_REMOTE") != "1":
            parser.error("non-local binding requires explicit BTAP_UI_ALLOW_REMOTE=1")
        if os.environ.get("BTAP_UI_TLS_TERMINATED") != "1":
            parser.error("non-local binding requires TLS termination at a trusted reverse proxy")
        if mode == "token" and max_sessions != 1:
            parser.error(
                "non-local token binding requires BTAP_UI_MAX_SESSIONS=1; "
                "use BTAP_UI_AUTH_MODE=proxy for per-user sessions"
            )
        print(
            "Remote binding enabled; expose this HTTP server only behind the configured TLS proxy.",
            file=sys.stderr,
        )
    sessions = ModelSessions(
        max_sessions=max_sessions,
        ttl_seconds=int(os.environ.get("BTAP_UI_SESSION_TTL_SECONDS", "3600")),
        max_sessions_per_owner=per_user,
        state_dir=os.environ.get("BTAP_UI_STATE_DIR") or None,
    )
    if compliance_authoring is not None and compliance_factory is not None:
        raise ValueError("Provide either compliance_authoring or compliance_factory")
    if compliance_factory is not None:
        compliance_authoring = compliance_factory(sessions)
    if simulation_authoring is not None and simulation_factory is not None:
        raise ValueError("Provide either simulation_authoring or simulation_factory")
    if simulation_factory is not None:
        simulation_authoring = simulation_factory(sessions)
    sessions.start_reaper()
    handler = (
        _QuietHandler
        if os.environ.get("BTAP_UI_LOG_FORMAT") == "json"
        else _PreviewRequestHandler
    )
    try:
        with _make_preview_server(
            args.host,
            port,
            create_app(
                sessions,
                hvac_authoring=hvac_authoring,
                compliance_authoring=compliance_authoring,
                simulation_authoring=simulation_authoring,
                startup_model=startup_model,
            ),
            handler_class=handler,
        ) as server:
            url = f"http://{args.host}:{server.server_port}"
            print(f"BTAP OpenStudio UI listening at {url}", file=sys.stderr)
            if args.desktop:
                token = os.environ["BTAP_UI_API_TOKEN"]
                print(json.dumps({
                    "event": "ready",
                    "url": f"{url}/#token={token}",
                    "port": server.server_port,
                    "token": token,
                }), flush=True)
                _watch_stdin(server)
            server.serve_forever()
    finally:
        sessions.stop_reaper()
        if hasattr(compliance_authoring, "shutdown"):
            compliance_authoring.shutdown()
        if hasattr(simulation_authoring, "shutdown"):
            simulation_authoring.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
