from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from io import BytesIO, StringIO
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch
from urllib.parse import urlsplit

from btap.ui import (
    UISpecError,
    get_catalog,
    get_object_type,
    get_ui_spec_schema,
    migrate_ui_spec,
    validate_ui_spec,
)
from btap.ui.catalog import CatalogError, get_ui_translations
from btap.ui.models import ModelSessions
from btap.ui.server import (
    LLMUnavailable,
    _RequestRateLimiter,
    compose_operation,
    compose_ui,
    compose_ui_patch,
    create_app,
)
from tests.support import needs_sdk


class _CompatibleProviderHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers["Content-Length"])
        self.server.authorization = self.headers.get("Authorization")
        self.server.payload = json.loads(self.rfile.read(length))
        content = json.dumps(self.server.spec)
        response = json.dumps({
            "choices": [{"message": {"content": content}}],
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, _format, *args):
        return


def stop_test_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def wsgi_request(app, method, path, body=b"", content_type="application/json", headers=None):
    target = urlsplit(path)
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": target.path,
        "QUERY_STRING": target.query,
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": content_type,
        "wsgi.input": BytesIO(body),
        "REMOTE_ADDR": "127.0.0.1",
    }
    if headers:
        environ.update(headers)
    captured = {}

    def start_response(status, headers):
        captured["status"] = status
        captured["headers"] = dict(headers)

    response = b"".join(app(environ, start_response))
    return captured, response


class TestCatalogAndSpec(unittest.TestCase):
    def test_catalog_is_curated_and_keeps_idd_constraints_separate_from_layout(self):
        catalog = get_catalog()
        self.assertEqual(catalog["idd_version"], "3.11.0")
        self.assertGreaterEqual(len(catalog["objects"]), 60)
        self.assertTrue({
            "BuildingStory",
            "Lights:Definition",
            "ElectricEquipment:Definition",
            "People:Definition",
            "DesignSpecification:OutdoorAir",
            "Sizing:Zone",
            "Sizing:System",
            "Sizing:Plant",
            "Schedule:Rule",
            "Schedule:Day",
            "ZoneHVAC:FourPipeFanCoil",
            "Coil:Heating:Water",
            "Pump:VariableSpeed",
            "Chiller:Electric:EIR",
            "SetpointManager:Scheduled",
            "Construction:InternalSource",
        }.issubset(catalog["objects"]))
        zone = get_object_type("ThermalZone")
        self.assertEqual(zone["label"], "Thermal zone")
        self.assertEqual(zone["idd_name"], "OS:ThermalZone")
        self.assertTrue(any(field["units"] for field in zone["fields"]))
        self.assertTrue(any(field["choices"] for field in zone["fields"]))
        self.assertTrue(all(not field["editable"] for field in zone["fields"] if field["type"] == "handle"))
        air_inlet = next(field for field in zone["fields"] if field["name"] == "Zone Air Inlet Port List")
        self.assertEqual(air_inlet["section"], "Air connections")
        air_loop = get_object_type("AirLoopHVAC")
        demand_inlet = next(
            field for field in air_loop["fields"] if field["name"] == "Demand Side Inlet Node A"
        )
        self.assertEqual(demand_inlet["section"], "Demand connections")
        schedule = get_object_type("Schedule:Ruleset")
        design_day = next(
            field for field in schedule["fields"] if field["name"] == "Summer Design Day Schedule Name"
        )
        self.assertEqual(design_day["section"], "Design days")
        construction = get_object_type("Construction")
        self.assertEqual([field["name"] for field in construction["extensible_group"]], ["Layer"])
        day_schedule = get_object_type("Schedule:Day")
        self.assertEqual(
            [field["name"] for field in day_schedule["extensible_group"]],
            ["Hour", "Minute", "Value Until Time"],
        )
        pump_flow = next(
            field
            for field in get_object_type("Pump:VariableSpeed")["fields"]
            if field["name"] == "Rated Flow Rate"
        )
        self.assertTrue(pump_flow["autosizable"])
        self.assertEqual(pump_flow["units"], "m3/s")
        self.assertEqual(pump_flow["ip_units"], "gal/min")

    def test_upgrade_report_flags_shifted_field_ids_and_broken_references(self):
        from scripts.generate_ui_catalog import diff_catalogs, render_report, upgrade_problems

        def field(field_id, name, **extra):
            return {"id": field_id, "name": name, "type": "real", "units": "m", "choices": [], **extra}

        def entry(fields):
            return {"group": "OpenStudio HVAC", "fields": fields, "extensible_group": []}

        old = {"idd_version": "3.11.0", "objects": {
            "Boiler:HotWater": entry([field("A2", "Name"), field("N1", "Capacity")]),
            "Gone:Type": entry([field("A2", "Name")]),
        }}
        # The new IDD inserts a field before Capacity, so N1 changes meaning.
        new = {"idd_version": "3.12.0", "objects": {
            "Boiler:HotWater": entry([
                field("A2", "Name"), field("N1", "Inserted"), field("N2", "Capacity", units="kW"),
            ]),
            "New:Type": entry([field("A2", "Name")]),
        }}
        diff = diff_catalogs(old, new)
        self.assertEqual(diff["added_types"], ["New:Type"])
        self.assertEqual(diff["removed_types"], ["Gone:Type"])
        boiler = diff["changed_types"]["Boiler:HotWater"]
        self.assertEqual(boiler["added_fields"], ["Inserted"])
        self.assertEqual(boiler["moved_ids"], [{"id": "N1", "was": "Capacity", "now": "Inserted"}])
        self.assertEqual(boiler["changed_fields"]["Capacity"], {"units": {"was": "m", "now": "kW"}})
        problems = upgrade_problems(diff, {
            "examples": [(0, "Boiler:HotWater", "N1"), (1, "Boiler:HotWater", "A2")],
            "overlay_types": ["Gone:Type"],
            "relationship_types": [],
        })
        self.assertEqual(problems, [
            "composition example 0: Boiler:HotWater N1 was 'Capacity' and is now 'Inserted'",
            "overlay type refers to removed type Gone:Type",
        ])
        report = render_report(diff, problems)
        self.assertIn("3.11.0 -> 3.12.0", report)
        self.assertIn("ID N1: was 'Capacity', now 'Inserted'", report)

    def test_composer_prompt_carries_core_types_and_searched_matches_only(self):
        from btap.ui.server import PROMPT_SEARCH_LIMIT, _prompt_object_types

        objects = get_catalog()["objects"]
        core = {name for name, item in objects.items() if item["core"]}
        chosen = _prompt_object_types("Show the refrigeration cases and walk-ins")
        self.assertTrue(core.issubset(chosen))
        self.assertIn("Refrigeration:Case", chosen)
        self.assertIn("Refrigeration:WalkIn", chosen)
        self.assertNotIn("Generator:PVWatts", chosen)
        self.assertLessEqual(len(chosen), len(core) + PROMPT_SEARCH_LIMIT)
        self.assertIn(
            "Generator:PVWatts",
            _prompt_object_types("tidy the form", ["Generator:PVWatts"]),
        )

    def test_composition_examples_are_catalog_valid_and_minimal(self):
        examples = json.loads(
            files("btap.ui").joinpath("data/composition_examples.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(len(examples), 6)
        evaluation_prompts = {
            case["prompt"]
            for case in json.loads(
                (Path(__file__).parent / "data/evaluation_prompts.json").read_text(
                    encoding="utf-8"
                )
            )
        }
        for example in examples:
            self.assertEqual(validate_ui_spec(example["spec"]), example["spec"])
            self.assertNotIn(example["prompt"], evaluation_prompts)

        reference_only = examples[0]["spec"]["sections"]
        self.assertEqual(
            [(section["object_type"], section["fields"]) for section in reference_only],
            [("Lights", ["A4"])],
        )
        linked_properties = examples[2]["spec"]["sections"]
        self.assertEqual(
            [(section["object_type"], section["fields"]) for section in linked_properties],
            [("Lights", ["A5"]), ("Schedule:Constant", ["N1"])],
        )
        self.assertEqual(
            examples[4]["spec"]["sections"][0]["relationships"],
            ["air_loop_supply_components"],
        )
        self.assertEqual(
            examples[5]["spec"]["sections"][0]["relationships"],
            ["air_loop_supply_components", "air_loop_demand_components"],
        )
        self.assertEqual(
            examples[5]["spec"]["sections"][1]["relationships"],
            ["plant_loop_supply_components", "plant_loop_demand_components"],
        )

    def test_valid_ui_spec_references_known_fields_only(self):
        self.assertEqual(get_catalog()["schema_version"], 1)
        zone = get_object_type("ThermalZone")
        name_field = next(field["id"] for field in zone["fields"] if field["name"] == "Name")
        valid = {
            "version": 1,
            "title": "Zone controls",
            "description": "Review one zone",
            "sections": [{"title": "Zone", "object_type": "ThermalZone", "fields": [name_field]}],
        }
        self.assertEqual(validate_ui_spec(valid), valid)
        relationship_only = {
            "version": 1,
            "title": "Air-loop supply equipment",
            "sections": [{
                "title": "Supply equipment",
                "object_type": "AirLoopHVAC",
                "fields": [],
                "relationships": ["air_loop_supply_components"],
            }],
        }
        self.assertEqual(validate_ui_spec(relationship_only), relationship_only)
        with self.assertRaisesRegex(UISpecError, "unknown relationship"):
            validate_ui_spec({
                **relationship_only,
                "sections": [{
                    **relationship_only["sections"][0],
                    "relationships": ["arbitrary_method_call"],
                }],
            })
        with self.assertRaisesRegex(UISpecError, "another object type"):
            validate_ui_spec({
                **relationship_only,
                "sections": [{
                    "title": "Wrong owner",
                    "object_type": "ThermalZone",
                    "fields": [name_field],
                    "relationships": ["air_loop_supply_components"],
                }],
            })
        schema = get_ui_spec_schema()
        self.assertTrue(schema["$id"].endswith("ui-spec-v2.schema.json"))
        self.assertEqual(
            schema["$defs"]["version1"]["properties"]["version"]["const"], 1
        )
        self.assertEqual(
            schema["$defs"]["version2"]["properties"]["version"]["const"], 2
        )
        self.assertIn("locale", schema["$defs"]["version2"]["required"])

    def test_ui_spec_version_1_migrates_to_localized_version_2(self):
        zone = get_object_type("ThermalZone")
        name_field = next(field["id"] for field in zone["fields"] if field["name"] == "Name")
        version1 = {
            "version": 1,
            "title": "Zone controls",
            "description": "Review one zone",
            "sections": [{
                "title": "Zone",
                "object_type": "ThermalZone",
                "fields": [name_field],
            }],
        }
        migrated = migrate_ui_spec(version1, locale="fr")
        self.assertEqual(migrated["version"], 2)
        self.assertEqual(migrated["locale"], "fr")
        self.assertEqual(migrated["sections"], version1["sections"])
        self.assertEqual(version1["version"], 1)
        self.assertEqual(migrate_ui_spec(migrated), migrated)
        with self.assertRaisesRegex(UISpecError, "locale"):
            migrate_ui_spec(version1, locale="es")
        with self.assertRaisesRegex(UISpecError, "locale"):
            validate_ui_spec({**migrated, "locale": "es"})

    def test_translation_overlay_is_complete_for_referenced_ui_copy(self):
        html = get_ui_translations("en")
        french = get_ui_translations("fr")
        self.assertEqual(french["locale"], "fr")
        self.assertEqual(french["strings"]["workspace.title"], "Espace de travail du modèle")
        self.assertEqual(
            french["catalog"]["labels"]["Thermal zone"],
            "Zone thermique",
        )
        self.assertEqual(
            set(html["strings"]),
            set(french["strings"]),
        )
        with self.assertRaises(CatalogError):
            get_ui_translations("es")

        static_dir = files("btap.ui").joinpath("static")
        index = static_dir.joinpath("index.html").read_text(encoding="utf-8")
        app = static_dir.joinpath("app.js").read_text(encoding="utf-8")
        workflow_scripts = "\n".join(
            static_dir.joinpath(name).read_text(encoding="utf-8")
            for name in (
                "hvac-diagrams.js",
                "schedules.js",
                "construction-editor.js",
                "loads.js",
                "model-tree.js",
                "model-viewer.js",
                "thermal-zones-workflow.js",
            )
        )
        html_keys = set(re.findall(r'data-i18n(?:-[\w-]+)?="([^"]+)"', index))
        script_keys = set(re.findall(r'\btf?\("([^"]+)"', app + workflow_scripts))
        self.assertFalse((html_keys | script_keys) - set(html["strings"]))
        for key, english in html["english"].items():
            self.assertTrue(english)
            self.assertTrue(french["strings"][key])

    def test_translation_api_and_locale_aware_composition_route(self):
        app = create_app(ModelSessions())
        response, body = wsgi_request(
            app,
            "GET",
            "/api/ui/translations?locale=fr",
        )
        self.assertEqual(response["status"], "200 OK")
        self.assertEqual(json.loads(body)["locale"], "fr")

        invalid, _ = wsgi_request(app, "GET", "/api/ui/translations?locale=es")
        self.assertEqual(invalid["status"], "400 Bad Request")

        spec = {
            "version": 2,
            "locale": "fr",
            "title": "Zone thermique",
            "sections": [],
        }
        with patch("btap.ui.server.compose_ui", return_value=spec) as compose:
            response, body = wsgi_request(
                app,
                "POST",
                "/api/ui/compose",
                body=json.dumps({"message": "Une zone", "locale": "fr"}).encode(),
            )
        self.assertEqual(response["status"], "200 OK")
        self.assertEqual(json.loads(body)["spec"], spec)
        compose.assert_called_once_with("Une zone", "fr")

        name_field = next(
            field["id"]
            for field in get_object_type("ThermalZone")["fields"]
            if field["name"] == "Name"
        )
        legacy_spec = {
            "version": 1,
            "title": "Zone",
            "sections": [{
                "title": "Zone",
                "object_type": "ThermalZone",
                "fields": [name_field],
            }],
        }
        patch_doc = {
            "version": 1,
            "base_revision": 0,
            "operations": [{"op": "set_title", "title": "Zone mise à jour"}],
        }
        with patch("btap.ui.server.compose_ui_patch", return_value=patch_doc) as patch_ui:
            response, body = wsgi_request(
                app,
                "POST",
                "/api/ui/patch",
                body=json.dumps({
                    "message": "Renommer le formulaire",
                    "spec": legacy_spec,
                    "revision": 0,
                }).encode(),
            )
        upgraded = json.loads(body)["spec"]
        self.assertEqual(response["status"], "200 OK")
        self.assertEqual((upgraded["version"], upgraded["locale"]), (2, "en"))
        self.assertEqual(upgraded["title"], "Zone mise à jour")
        self.assertEqual(patch_ui.call_args.args[1]["version"], 2)

    def test_ui_theme_text_and_focus_colors_meet_wcag_aa_contrast(self):
        css = files("btap.ui").joinpath("static/styles.css").read_text(encoding="utf-8")
        variables = dict(re.findall(r"--(ink|muted|accent):\s*(#[0-9a-fA-F]{6})", css))

        def luminance(color):
            channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
            linear = [
                value / 12.92
                if value <= 0.04045
                else ((value + 0.055) / 1.055) ** 2.4
                for value in channels
            ]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def contrast(foreground, background):
            high, low = sorted(
                (luminance(foreground), luminance(background)),
                reverse=True,
            )
            return (high + 0.05) / (low + 0.05)

        white = "#ffffff"
        pairs = [
            (variables["ink"], white),
            (variables["muted"], white),
            (variables["muted"], "#eaf0f3"),
            (variables["muted"], "#f2f8fa"),
            (variables["accent"], white),
            (variables["accent"], "#eaf0f3"),
            (variables["accent"], "#f2f6f8"),
            (white, variables["accent"]),
            (variables["ink"], "#e6edf1"),
            ("#825314", white),
            (white, "#263b48"),
        ]
        for foreground, background in pairs:
            with self.subTest(foreground=foreground, background=background):
                self.assertGreaterEqual(contrast(foreground, background), 4.5)
        self.assertRegex(css, r":focus-visible\s*\{[^}]*outline:\s*3px")

    def test_ui_spec_rejects_executable_unknown_or_malformed_content(self):
        base = {
            "version": 1,
            "title": "Unsafe",
            "sections": [{"title": "Zone", "object_type": "ThermalZone", "fields": ["not-a-field"]}],
        }
        with self.assertRaises(UISpecError):
            validate_ui_spec({**base, "script": "alert(1)"})
        with self.assertRaisesRegex(UISpecError, "version"):
            validate_ui_spec({**base, "version": []})
        with self.assertRaises(UISpecError):
            validate_ui_spec(base)
        malformed = {
            "version": 1,
            "title": "Malformed",
            "sections": [{"title": "Zone", "object_type": "ThermalZone", "fields": [{}]}],
        }
        with self.assertRaises(UISpecError):
            validate_ui_spec(malformed)

    @patch.dict(os.environ, {"BTAP_UI_LLM_PROVIDER": "chat-completions"})
    def test_llm_is_disabled_without_deployment_credentials(self):
        with patch.dict(os.environ, {"BTAP_UI_LLM_API_KEY": "", "BTAP_UI_LLM_MODEL": ""}):
            with self.assertRaises(LLMUnavailable):
                compose_ui("Show me thermal-zone properties")

    @patch.dict(os.environ, {"BTAP_UI_LLM_PROVIDER": "chat-completions"})
    def test_remote_llm_endpoint_requires_https(self):
        with patch.dict(os.environ, {
            "BTAP_UI_LLM_ENDPOINT": "http://provider.example/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        }):
            with self.assertRaisesRegex(LLMUnavailable, "must use HTTPS"):
                compose_ui("Show me thermal-zone properties")

    @patch.dict(os.environ, {"BTAP_UI_LLM_PROVIDER": "chat-completions"})
    def test_openai_compatible_provider_request_is_validated(self):
        field = next(
            item
            for item in get_object_type("ThermalZone")["fields"]
            if item["name"] == "Multiplier"
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), _CompatibleProviderHandler)
        server.spec = {
            "version": 1,
            "title": "Zone multiplier",
            "sections": [{
                "title": "Sizing",
                "object_type": "ThermalZone",
                "fields": [field["id"]],
            }],
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(stop_test_server, server, thread)
        with patch.dict(os.environ, {
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        }):
            result = compose_ui("Show a thermal zone multiplier field", locale="fr")

        self.assertEqual(result["title"], "Zone multiplier")
        self.assertEqual((result["version"], result["locale"]), (2, "fr"))
        prompt = server.payload["messages"][0]["content"]
        self.assertIn("user-facing titles and descriptions in French", prompt)
        self.assertIn("Zone thermique", prompt)
        self.assertEqual(server.authorization, "Bearer test-provider-key")
        self.assertEqual(server.payload["model"], "test-model")
        self.assertEqual(server.payload["response_format"], {"type": "json_object"})
        self.assertEqual(server.payload["messages"][1]["content"], "Show a thermal zone multiplier field")
        self.assertNotIn("BTAP_UI_E2E_PRIVATE_MODEL_MARKER", json.dumps(server.payload))

    @patch.dict(os.environ, {"BTAP_UI_LLM_PROVIDER": "chat-completions"})
    def test_ui_spec_patch_receives_only_current_spec_and_catalog_context(self):
        multiplier = next(
            field
            for field in get_object_type("ThermalZone")["fields"]
            if field["name"] == "Multiplier"
        )
        name = next(
            field
            for field in get_object_type("ThermalZone")["fields"]
            if field["name"] == "Name"
        )
        current_spec = {
            "version": 1,
            "title": "Zone form",
            "sections": [{
                "title": "Thermal zone",
                "object_type": "ThermalZone",
                "fields": [multiplier["id"]],
            }],
        }
        server = ThreadingHTTPServer(("127.0.0.1", 0), _CompatibleProviderHandler)
        server.spec = {
            "version": 1,
            "base_revision": 5,
            "operations": [{
                "op": "add_fields",
                "section_index": 0,
                "field_ids": [name["id"]],
            }],
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(stop_test_server, server, thread)
        with patch.dict(os.environ, {
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        }):
            patch_doc = compose_ui_patch("Add the zone name", current_spec, 5)

        self.assertEqual(server.authorization, "Bearer test-provider-key")
        self.assertEqual(patch_doc["base_revision"], 5)
        self.assertIn(
            json.dumps(
                migrate_ui_spec(current_spec),
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            server.payload["messages"][0]["content"],
        )
        self.assertEqual(
            server.payload["messages"][1]["content"],
            "Add the zone name",
        )
        self.assertNotIn("BTAP_UI_PRIVATE_MODEL_MARKER", json.dumps(server.payload))

    def test_ui_spec_patch_rejects_stale_revisions_and_unknown_fields(self):
        from btap.ui.spec import apply_ui_spec_patch

        field = next(
            field
            for field in get_object_type("ThermalZone")["fields"]
            if field["name"] == "Multiplier"
        )
        spec = {
            "version": 1,
            "title": "Zone form",
            "sections": [{
                "title": "Thermal zone",
                "object_type": "ThermalZone",
                "fields": [field["id"]],
            }],
        }
        add_name = {
            "version": 1,
            "base_revision": 2,
            "operations": [{
                "op": "add_fields",
                "section_index": 0,
                "field_ids": ["NOT_A_FIELD"],
            }],
        }
        with self.assertRaisesRegex(UISpecError, "stale"):
            apply_ui_spec_patch(spec, add_name, expected_revision=3)
        with self.assertRaisesRegex(UISpecError, "unknown field"):
            apply_ui_spec_patch(spec, add_name, expected_revision=2)
        add_valid = {
            **add_name,
            "operations": [{
                "op": "add_fields",
                "section_index": 0,
                "field_ids": [field["id"]],
            }],
        }
        with self.assertRaisesRegex(UISpecError, "duplicates"):
            apply_ui_spec_patch(spec, add_valid, expected_revision=2)

    @patch.dict(os.environ, {"BTAP_UI_LLM_PROVIDER": "chat-completions"})
    def test_operation_proposal_is_validated_without_model_context(self):
        from btap.ui.proposals import OperationProposalError

        server = ThreadingHTTPServer(("127.0.0.1", 0), _CompatibleProviderHandler)
        server.spec = {
            "version": 1,
            "operation": "build_hvac_template",
            "title": "Add packaged HVAC",
            "reason": "The request asks to add a catalogued system.",
            "template_id": "psz-gas-perzone",
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(stop_test_server, server, thread)
        templates = [{
            "id": "psz-gas-perzone",
            "name": "Packaged single-zone",
            "family": "psz",
            "scope": "per_zone",
        }]
        with patch.dict(os.environ, {
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        }):
            proposal = compose_operation("Add a packaged system", templates)

        self.assertEqual(proposal["template_id"], "psz-gas-perzone")
        self.assertEqual(server.authorization, "Bearer test-provider-key")
        sent = json.dumps(server.payload)
        self.assertIn("psz-gas-perzone", sent)
        self.assertNotIn("BTAP_UI_PRIVATE_MODEL_MARKER", sent)
        self.assertEqual(
            server.payload["messages"][1]["content"],
            "Add a packaged system",
        )
        server.spec["template_id"] = "not-in-clean-catalogue"
        with patch.dict(os.environ, {
            "BTAP_UI_LLM_ENDPOINT": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
            "BTAP_UI_LLM_API_KEY": "test-provider-key",
            "BTAP_UI_LLM_MODEL": "test-model",
        }), self.assertRaisesRegex(
            OperationProposalError, "outside the clean catalogue"
        ):
            compose_operation("Add a packaged system", templates)

    def test_bedrock_cli_uses_converse_and_validates_the_returned_spec(self):
        spec = {
            "version": 1,
            "title": "Zone multiplier",
            "sections": [{
                "title": "Sizing",
                "object_type": "ThermalZone",
                "fields": ["N2"],
            }],
        }

        def converse(args, **kwargs):
            self.assertEqual(args[:3], ["aws", "bedrock-runtime", "converse"])
            self.assertEqual(kwargs["env"]["AWS_PROFILE"], "test-profile")
            path = Path(args[args.index("--cli-input-json") + 1].removeprefix("file://"))
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["modelId"], "test-model")
            system = payload["system"][0]["text"]
            self.assertIn("ThermalZone", system)
            self.assertIn("smallest useful form", system)
            catalog_and_examples = system.split("Catalog:\n", maxsplit=1)[1]
            catalog_json, relationship_and_examples = catalog_and_examples.split(
                "\nSupported relationship definitions:\n", maxsplit=1
            )
            relationship_json, examples_text = relationship_and_examples.split(
                "\nMinimal-selection examples", maxsplit=1
            )
            catalog = json.loads(catalog_json)
            relationships = json.loads(relationship_json)
            examples = json.loads(examples_text.split(":\n", maxsplit=1)[1])
            self.assertEqual(len(examples), 6)
            self.assertEqual(
                [item["id"] for item in relationships["relationships"]],
                [
                    "air_loop_supply_components",
                    "air_loop_demand_components",
                    "plant_loop_supply_components",
                    "plant_loop_demand_components",
                ],
            )
            zone = next(item for item in catalog if item["object_type"] == "ThermalZone")
            inlet = next(field for field in zone["fields"] if field["name"] == "Zone Air Inlet Port List")
            self.assertEqual(inlet["section"], "Air connections")
            self.assertEqual(payload["messages"], [{
                "role": "user", "content": [{"text": "Show zone sizing"}],
            }])
            body = {"output": {"message": {"content": [
                {"reasoningContent": {"reasoningText": {"text": "Not part of the form"}}},
                {"text": json.dumps(spec)},
            ]}}}
            return CompletedProcess(args, 0, json.dumps(body).encode(), b"")

        with patch.dict(os.environ, {
            "BTAP_UI_LLM_PROVIDER": "bedrock-cli",
            "BTAP_UI_LLM_MODEL": "test-model",
            "BTAP_UI_LLM_API_KEY": "",
            "AWS_PROFILE": "test-profile",
        }), patch("btap.ui.server.subprocess.run", side_effect=converse):
            self.assertEqual(compose_ui("Show zone sizing"), migrate_ui_spec(spec))
            spec["sections"][0]["fields"] = ["not-in-catalog"]
            with self.assertRaises(UISpecError):
                compose_ui("Show zone sizing")

    def test_bedrock_omits_deprecated_temperature_for_claude_55_models(self):
        spec = {
            "version": 1,
            "title": "Building",
            "sections": [{"title": "Building", "object_type": "Building", "fields": ["A2"]}],
        }

        def converse(args, **kwargs):
            path = Path(args[args.index("--cli-input-json") + 1].removeprefix("file://"))
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["modelId"], model_id)
            self.assertEqual(payload["inferenceConfig"], {"maxTokens": 1600})
            body = {"output": {"message": {"content": [{"text": json.dumps(spec)}]}}}
            return CompletedProcess(args, 0, json.dumps(body).encode(), b"")

        for model_id in ("global.anthropic.claude-opus-5-5", "ca.anthropic.claude-sonnet-5-5"):
            with self.subTest(model_id=model_id), patch.dict(os.environ, {
                "BTAP_UI_LLM_PROVIDER": "bedrock-cli",
                "BTAP_UI_LLM_MODEL": model_id,
                "AWS_PROFILE": "test-profile",
            }), patch("btap.ui.server.subprocess.run", side_effect=converse):
                self.assertEqual(
                    compose_ui("Show the building name"),
                    migrate_ui_spec(spec),
                )

    def test_json_spec_is_extracted_from_prose_and_fences(self):
        from btap.ui.server import LLMInvalidResponse, _extract_json_object

        spec = {"version": 1, "title": "Zone", "sections": []}
        reply = f"Here is the form:\n\n```json\n{json.dumps(spec)}\n```\n\nIn this form: {{A2}}"
        self.assertEqual(_extract_json_object(reply), spec)
        with self.assertRaises(LLMInvalidResponse):
            _extract_json_object("I cannot build that form.")


class TestLocalApi(unittest.TestCase):
    def setUp(self):
        self.app = create_app(ModelSessions())

    def request(self, method, path, body=b"", content_type="application/json"):
        return wsgi_request(self.app, method, path, body, content_type)

    def test_health_catalog_and_static_client(self):
        result, body = self.request("GET", "/health")
        self.assertTrue(result["status"].startswith("200"))
        self.assertEqual(json.loads(body), {"status": "ok"})
        result, body = self.request("GET", "/api/relationships")
        self.assertTrue(result["status"].startswith("200"))
        relationships = json.loads(body)["relationships"]
        self.assertEqual(
            [item["id"] for item in relationships],
            [
                "air_loop_supply_components",
                "air_loop_demand_components",
                "plant_loop_supply_components",
                "plant_loop_demand_components",
            ],
        )
        result, body = self.request("GET", "/")
        self.assertTrue(result["status"].startswith("200"))
        self.assertIn(b"Model workspace", body)
        static_bodies = {}
        for asset in (
            "app.js",
            "hvac-diagrams.js",
            "schedules.js",
            "construction-editor.js",
            "loads.js",
        ):
            result, body = self.request("GET", f"/static/{asset}")
            self.assertTrue(result["status"].startswith("200"))
            self.assertTrue(body)
            static_bodies[asset] = body
        self.assertIn(b"createHvacDiagramWorkflow", static_bodies["hvac-diagrams.js"])
        self.assertIn(b"createScheduleWorkflow", static_bodies["schedules.js"])
        self.assertIn(b"createConstructionWorkflow", static_bodies["construction-editor.js"])
        self.assertIn(b"createLoadWorkflow", static_bodies["loads.js"])
        self.assertIn("Content-Security-Policy", result["headers"])
        self.assertIn("img-src 'self' data:", result["headers"]["Content-Security-Policy"])
        result, body = self.request("GET", "/api/hvac/templates")
        self.assertTrue(result["status"].startswith("200"))
        self.assertEqual(
            json.loads(body),
            {
                "available": False,
                "templates": [],
                "connections_available": False,
                "diagrams_available": False,
            },
        )

    def test_operation_proposal_api_and_mcp_do_not_mutate_model(self):
        from types import SimpleNamespace

        import openstudio

        from btap.ui.proposals import get_operation_proposal_schema

        template = {
            "id": "psz-gas-perzone",
            "name": "Packaged single-zone",
            "family": "psz",
            "scope": "per_zone",
        }
        proposal = {
            "version": 1,
            "operation": "build_hvac_template",
            "title": "Add packaged HVAC",
            "reason": "A clean catalogue template matches the request.",
            "template_id": template["id"],
        }
        model = openstudio.model.Model()
        openstudio.model.ThermalZone(model).setName("Proposal target")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "proposal.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(
            sessions,
            hvac_authoring=SimpleNamespace(templates=lambda: [template]),
        )
        before_handles = {str(obj.handle()) for obj in session.model.getModelObjects()}
        schema_status, schema_body = wsgi_request(
            app, "GET", "/api/ui/operation-proposal-schema"
        )
        self.assertTrue(schema_status["status"].startswith("200"))
        self.assertEqual(json.loads(schema_body), get_operation_proposal_schema())

        with patch("btap.ui.server.compose_operation", return_value=proposal) as compose:
            api_status, api_body = wsgi_request(
                app,
                "POST",
                "/api/ui/propose",
                json.dumps({"message": "Add packaged HVAC"}).encode(),
            )
            mcp_status, mcp_body = wsgi_request(
                app,
                "POST",
                "/mcp",
                json.dumps({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "propose_operation",
                        "arguments": {"message": "Add packaged HVAC"},
                    },
                }).encode(),
            )

        self.assertTrue(api_status["status"].startswith("200"), api_body)
        self.assertEqual(json.loads(api_body)["proposal"], proposal)
        self.assertTrue(mcp_status["status"].startswith("200"), mcp_body)
        self.assertEqual(
            json.loads(mcp_body)["result"]["structuredContent"],
            proposal,
        )
        self.assertEqual(compose.call_count, 2)
        self.assertEqual(session.revision, 0)
        self.assertEqual(
            {str(obj.handle()) for obj in session.model.getModelObjects()},
            before_handles,
        )

    def test_mcp_lists_tools_and_ui_validation_rejects_unknown_fields(self):
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        result, body = self.request("POST", "/mcp", request)
        self.assertTrue(result["status"].startswith("200"))
        tools = json.loads(body)["result"]["tools"]
        self.assertIn("apply_model_command", {tool["name"] for tool in tools})

        invalid = {
            "version": 1,
            "title": "Zone",
            "sections": [{"title": "Zone", "object_type": "ThermalZone", "fields": ["fake"]}],
        }
        result, body = self.request("POST", "/api/ui/validate", json.dumps(invalid).encode())
        self.assertTrue(result["status"].startswith("400"))
        self.assertIn("unknown field", json.loads(body)["error"])

    def test_ui_patch_api_returns_new_spec_revision_and_rejects_stale_patch(self):
        field = next(
            item
            for item in get_object_type("ThermalZone")["fields"]
            if item["name"] == "Multiplier"
        )
        current = {
            "version": 1,
            "title": "Zone form",
            "sections": [{
                "title": "Thermal zone",
                "object_type": "ThermalZone",
                "fields": [field["id"]],
            }],
        }
        patch_doc = {
            "version": 1,
            "base_revision": 4,
            "operations": [{"op": "set_title", "title": "Updated zone form"}],
        }
        payload = {"message": "Rename the form", "spec": current, "revision": 4}
        with patch("btap.ui.server.compose_ui_patch", return_value=patch_doc) as compose:
            result, body = self.request(
                "POST", "/api/ui/patch", json.dumps(payload).encode()
            )
        self.assertTrue(result["status"].startswith("200"), body)
        response = json.loads(body)
        self.assertEqual(response["revision"], 5)
        self.assertEqual(response["spec"]["title"], "Updated zone form")
        compose.assert_called_once_with(
            payload["message"], migrate_ui_spec(current), 4
        )

        stale = {**patch_doc, "base_revision": 3}
        with patch("btap.ui.server.compose_ui_patch", return_value=stale):
            result, body = self.request(
                "POST", "/api/ui/patch", json.dumps(payload).encode()
            )
        self.assertTrue(result["status"].startswith("400"), body)
        self.assertIn("stale", json.loads(body)["error"])

    def test_non_loopback_server_requires_token(self):
        with patch.dict(os.environ, {"BTAP_UI_API_TOKEN": ""}):
            from btap.ui.server import main
            with redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    main(["--host", "0.0.0.0"])

    def test_remote_server_requires_explicit_proxy_and_strong_token(self):
        from btap.ui.server import main

        with patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "x" * 32,
            "BTAP_UI_ALLOW_REMOTE": "1",
            "BTAP_UI_TLS_TERMINATED": "",
        }):
            with redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    main(["--host", "0.0.0.0"])

    def test_remote_server_requires_single_model_session(self):
        from btap.ui.server import main

        with patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "x" * 32,
            "BTAP_UI_ALLOW_REMOTE": "1",
            "BTAP_UI_TLS_TERMINATED": "1",
            "BTAP_UI_MAX_SESSIONS": "3",
        }):
            with redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    main(["--host", "0.0.0.0"])

    def test_api_responses_are_authenticated_uncached_and_rate_limited(self):
        token = "ui-test-token-" + "x" * 32
        app = create_app(
            ModelSessions(),
            rate_limiter=_RequestRateLimiter(limits={"general": 3}),
        )
        with patch.dict(os.environ, {"BTAP_UI_API_TOKEN": token}):
            denied, _ = wsgi_request(app, "GET", "/api/catalog")
            self.assertTrue(denied["status"].startswith("401"))
            self.assertIn("Content-Security-Policy", denied["headers"])

            headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
            first, _ = wsgi_request(app, "GET", "/api/catalog", headers=headers)
            second, _ = wsgi_request(app, "GET", "/api/catalog", headers=headers)
            limited, body = wsgi_request(app, "GET", "/api/catalog", headers=headers)

        self.assertTrue(first["status"].startswith("200"))
        self.assertTrue(second["status"].startswith("200"))
        self.assertTrue(limited["status"].startswith("429"))
        self.assertEqual(limited["headers"]["Retry-After"], "60")
        self.assertEqual(limited["headers"]["Cache-Control"], "no-store")
        self.assertEqual(json.loads(body)["error"], "Request rate limit exceeded")

    def test_expensive_api_routes_have_lower_rate_limits(self):
        app = create_app(
            ModelSessions(),
            rate_limiter=_RequestRateLimiter(
                limits={"general": 10, "upload": 1, "compose": 1},
            ),
        )
        with patch.dict(os.environ, {
            "BTAP_UI_API_TOKEN": "",
            "BTAP_UI_LLM_API_KEY": "",
            "BTAP_UI_LLM_MODEL": "",
        }):
            upload_first, _ = wsgi_request(
                app, "POST", "/api/models", content_type="application/octet-stream"
            )
            upload_limited, _ = wsgi_request(
                app, "POST", "/api/models", content_type="application/octet-stream"
            )
            compose_first, _ = wsgi_request(
                app, "POST", "/api/ui/compose", json.dumps({"message": "test"}).encode()
            )
            compose_limited, _ = wsgi_request(
                app, "POST", "/api/ui/compose", json.dumps({"message": "test"}).encode()
            )

        self.assertTrue(upload_first["status"].startswith("400"))
        self.assertTrue(upload_limited["status"].startswith("429"))
        self.assertTrue(compose_first["status"].startswith("503"))
        self.assertTrue(compose_limited["status"].startswith("429"))


@needs_sdk
class TestOpenStudioModelCommands(unittest.TestCase):
    def test_every_catalogue_system_diagram_component_has_a_property_dialog(self):
        # A diagram cell opens a dialog only when its type is in the UI catalog.
        import re

        import openstudio

        from btap.modeling.hvac.builder import build_system
        from btap.modeling.hvac.catalog import list_systems
        from btap.modeling.hvac.catalog_report import model_diagrams

        catalog = get_catalog()["objects"]
        missing = {}
        for system in list_systems():
            model = openstudio.model.exampleModel()
            build_system(model, system["id"], list(model.getThermalZones()), remove_existing=True)
            diagrams = model_diagrams(model)
            self.assertNotIn("error", diagrams, system["id"])
            svgs = [loop["svg"] for loop in diagrams["loops"]]
            svgs.append(diagrams["zone_equipment_svg"] or "")
            for handle in set(re.findall(r'data-component-handle="([^"]+)"', "".join(svgs))):
                found = model.getObject(openstudio.toUUID(handle))
                self.assertTrue(found.is_initialized(), handle)
                object_type = found.get().iddObject().name().removeprefix("OS:")
                if object_type not in catalog:
                    missing.setdefault(object_type, system["id"])
        self.assertEqual(missing, {})

    def test_schedule_ruleset_lists_and_reorders_rule_priority(self):
        import openstudio

        model = openstudio.model.Model()
        ruleset = openstudio.model.ScheduleRuleset(model)
        ruleset.setName("UI weekly schedule")
        rules = []
        for name in ("UI rule A", "UI rule B", "UI rule C"):
            rule = openstudio.model.ScheduleRule(ruleset)
            rule.setName(name)
            rules.append(rule)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "schedule-rules.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions)
        endpoint = f"/api/models/{session.id}/schedule-rules"
        status, body = wsgi_request(
            app, "GET", f"{endpoint}?ruleset_handle={ruleset.handle()}"
        )
        self.assertTrue(status["status"].startswith("200"), body)
        result = json.loads(body)
        self.assertEqual(result["total"], 3)
        self.assertEqual([item["priority"] for item in result["items"]], [0, 1, 2])
        target = next(item for item in result["items"] if item["name"] == "UI rule A")
        status, body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/commands",
            json.dumps({
                "type": "set_schedule_rule_priority",
                "ruleset_handle": str(ruleset.handle()),
                "rule_handle": target["handle"],
                "priority": 0,
            }).encode(),
        )
        self.assertTrue(status["status"].startswith("200"), body)
        reordered = sessions.list_schedule_rules(session.id, str(ruleset.handle()))
        self.assertEqual(reordered["items"][0]["name"], "UI rule A")
        self.assertEqual([item["priority"] for item in reordered["items"]], [0, 1, 2])

        status, body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(status["status"].startswith("200"), body)
        undone = sessions.list_schedule_rules(session.id, str(ruleset.handle()))
        self.assertEqual(undone["items"][-1]["name"], "UI rule A")

    def test_schedule_rule_creation_validates_dates_and_resolves_priority(self):
        import openstudio

        model = openstudio.model.Model()
        ruleset = openstudio.model.ScheduleRuleset(model)
        ruleset.setName("UI calendar schedule")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "calendar-rules.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions)
        endpoint = f"/api/models/{session.id}/commands"
        ruleset_handle = str(ruleset.handle())

        def add_rule(name, start, end, weekdays):
            command = {
                "type": "add_schedule_rule",
                "ruleset_handle": ruleset_handle,
                "name": name,
                "start_month": start[0],
                "start_day": start[1],
                "end_month": end[0],
                "end_day": end[1],
                "weekdays": weekdays,
            }
            status, body = wsgi_request(app, "POST", endpoint, json.dumps(command).encode())
            self.assertTrue(status["status"].startswith("200"), body)
            return json.loads(body)

        all_days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
        base = add_rule("Summer all days", (6, 1), (8, 31), all_days)
        weekdays = add_rule(
            "July weekdays", (7, 1), (7, 31),
            ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
        )
        winter = add_rule("Winter", (12, 1), (2, 28), all_days)
        self.assertEqual(base["value"]["priority"], 0)
        self.assertEqual(weekdays["value"]["priority"], 1)
        self.assertEqual(winter["value"]["priority"], 2)

        status, body = wsgi_request(
            app, "POST", endpoint,
            json.dumps({
                "type": "add_schedule_rule",
                "ruleset_handle": ruleset_handle,
                "name": "Invalid date",
                "start_month": 2,
                "start_day": 30,
                "end_month": 3,
                "end_day": 1,
                "weekdays": ["Monday"],
            }).encode(),
        )
        self.assertTrue(status["status"].startswith("400"), body)
        self.assertEqual(sessions.get(session.id).revision, 3)

        status, body = wsgi_request(
            app, "POST", endpoint,
            json.dumps({
                "type": "set_schedule_rule_priority",
                "ruleset_handle": ruleset_handle,
                "rule_handle": weekdays["value"]["handle"],
                "priority": 0,
            }).encode(),
        )
        self.assertTrue(status["status"].startswith("200"), body)

        def active_indices(loaded_model):
            schedule = next(
                item for item in loaded_model.getScheduleRulesets()
                if str(item.handle()) == ruleset_handle
            )
            start = openstudio.Date(openstudio.MonthOfYear(7), 1)
            end = openstudio.Date(openstudio.MonthOfYear(7), 7)
            return {"indices": list(schedule.getActiveRuleIndices(start, end))}

        active = sessions.inspect_model(session.id, active_indices)["indices"]
        self.assertEqual(active, [0, 0, 0, 1, 1, 0, 0])

        status, body = wsgi_request(
            app, "POST", f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(status["status"].startswith("200"), body)
        self.assertEqual(
            sessions.inspect_model(session.id, active_indices)["indices"],
            [0, 0, 0, 0, 0, 0, 0],
        )
        def active_winter(model, month, day):
            schedule = next(
                item for item in model.getScheduleRulesets()
                if str(item.handle()) == ruleset_handle
            )
            date = openstudio.Date(openstudio.MonthOfYear(month), day)
            return {"indices": list(schedule.getActiveRuleIndices(date, date))}

        self.assertEqual(sessions.inspect_model(
            session.id, lambda loaded: active_winter(loaded, 12, 31)
        )["indices"], [2])
        self.assertEqual(sessions.inspect_model(
            session.id, lambda loaded: active_winter(loaded, 1, 1)
        )["indices"], [2])

    def test_computed_geometry_and_zone_sizing_values_are_read_only(self):
        import openstudio

        model = openstudio.model.Model()
        space = openstudio.model.Space(model)
        space.setName("UI computed space")
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI computed zone")
        self.assertTrue(space.setThermalZone(zone))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "computed.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        space_listing = sessions.list_objects(session.id, object_type="Space", search="no match")
        self.assertEqual(space_listing["items"], [])
        # Per-type counts drive the model browser and ignore the type/search filters.
        self.assertEqual(space_listing["type_counts"]["Space"], 1)
        self.assertEqual(space_listing["type_counts"]["ThermalZone"], 1)
        space_row = next(
            row for row in sessions.list_objects(session.id, object_type="Space")["items"]
            if row["name"] == "UI computed space"
        )
        zone_row = next(
            row for row in sessions.list_objects(session.id, object_type="ThermalZone")["items"]
            if row["name"] == "UI computed zone"
        )
        space_values = sessions.read_object(session.id, space_row["handle"])["computed"]
        zone_values = sessions.read_object(session.id, zone_row["handle"])["computed"]
        self.assertEqual(
            [item["label"] for item in space_values],
            ["Floor area", "Volume"],
        )
        self.assertEqual([item["units"] for item in space_values], ["m2", "m3"])
        self.assertEqual(
            [item["label"] for item in zone_values],
            [
                "Floor area",
                "Volume",
                "Cooling design airflow",
                "Heating design airflow",
                "Cooling design load",
                "Heating design load",
            ],
        )
        self.assertEqual(zone_values[2]["value"], None)
        ip_values = sessions.read_object(
            session.id, zone_row["handle"], unit_system="IP"
        )["computed"]
        self.assertEqual(
            [item["units"] for item in ip_values],
            ["ft2", "ft3", "ft3/min", "ft3/min", "Btu/h", "Btu/h"],
        )

    def test_ip_conversion_supports_all_catalog_unit_pairs(self):
        from btap.ui.models import _convert_units

        pairs = {
            (field["units"], field["ip_units"])
            for schema in get_catalog()["objects"].values()
            for field in schema["fields"]
            if field.get("units") and field.get("ip_units")
        }
        for source, target in sorted(pairs):
            with self.subTest(source=source, target=target):
                converted = _convert_units(1.234, source, target)
                restored = _convert_units(converted, target, source)
                self.assertAlmostEqual(restored, 1.234, places=10)

    def test_ip_compound_conductivity_conversion_uses_area_and_length_units(self):
        from btap.ui.models import _convert_units

        si_per_imperial_unit = (
            1055.05585262 * 0.0254
            / (3600 * 0.3048**2 * (5 / 9))
        )
        self.assertAlmostEqual(
            _convert_units(1, "W/m-K", "Btu-in/hr-ft2-R"),
            1 / si_per_imperial_unit,
            places=6,
        )

    def test_ip_units_are_converted_on_read_and_write(self):
        import openstudio

        model = openstudio.model.Model()
        material = openstudio.model.StandardOpaqueMaterial(model)
        material.setName("UI unit conversion material")
        self.assertTrue(material.setThickness(0.1))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "units.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        schema = get_object_type("Material")
        thickness = next(
            field for field in schema["fields"] if field["name"] == "Thickness"
        )
        app = create_app(sessions)
        status, body = wsgi_request(
            app,
            "GET",
            f"/api/models/{session.id}/objects/{material.handle()}?units=IP",
        )
        self.assertTrue(status["status"].startswith("200"), body)
        displayed = json.loads(body)
        self.assertAlmostEqual(
            float(displayed["values"][thickness["id"]]), 3.93700787401575
        )
        self.assertEqual(displayed["field_metadata"][thickness["id"]]["units"], "in")

        status, body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/commands",
            json.dumps({
                "type": "set_field",
                "handle": str(material.handle()),
                "field_id": thickness["id"],
                "value": 12,
                "units": "IP",
            }).encode(),
        )
        self.assertTrue(status["status"].startswith("200"), body)
        stored = sessions.read_object(session.id, str(material.handle()))
        self.assertAlmostEqual(float(stored["values"][thickness["id"]]), 0.3048)

        revision = session.revision
        status, body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/commands",
            json.dumps({
                "type": "set_field",
                "handle": str(material.handle()),
                "field_id": thickness["id"],
                "value": 12,
                "units": "imperial-ish",
            }).encode(),
        )
        self.assertTrue(status["status"].startswith("400"), body)
        self.assertEqual(session.revision, revision)

    def test_air_loop_zone_batch_preview_apply_and_undo(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName("UI batch air loop")
        zones = []
        for name in ("UI batch zone one", "UI batch zone two"):
            zone = openstudio.model.ThermalZone(model)
            zone.setName(name)
            zones.append(zone)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "air-zone-batch.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        payload = {
            "air_loop_handle": str(loop.handle()),
            "changes": [
                {"action": "connect", "zone_handle": str(zone.handle())}
                for zone in zones
            ],
        }
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zones/preview",
            json.dumps(payload).encode(),
        )
        self.assertTrue(preview_status["status"].startswith("200"), preview_body)
        preview = json.loads(preview_body)
        self.assertEqual(len(preview["changes"]), 2)
        self.assertEqual(preview["removed_objects"], [])
        self.assertEqual(session.revision, 0)

        apply_status, apply_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zones",
            json.dumps({
                **payload,
                "expected_removed_handles": [],
                "expected_zone_assignments": preview["expected_zone_assignments"],
            }).encode(),
        )
        self.assertTrue(apply_status["status"].startswith("200"), apply_body)
        self.assertEqual(session.revision, 1)
        served = {
            item["name"]: item["air_loop"]["handle"]
            for item in sessions.inspect_model(
                session.id,
                lambda current: {"items": HVACAuthoring().air_zones(current)},
            )["items"]
            if item["air_loop"]
        }
        self.assertEqual(
            served,
            {
                "UI batch zone one": str(loop.handle()),
                "UI batch zone two": str(loop.handle()),
            },
        )

        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"), undo_body)
        self.assertEqual(session.revision, 2)
        self.assertTrue(all(
            item["air_loop"] is None
            for item in sessions.inspect_model(
                session.id,
                lambda current: {"items": HVACAuthoring().air_zones(current)},
            )["items"]
        ))

    def test_readding_the_only_zone_can_create_a_diffuser_instead_of_no_terminal(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        zone = openstudio.model.ThermalZone(model)
        self.assertTrue(loop.addBranchForZone(
            zone,
            openstudio.model.AirTerminalSingleDuctConstantVolumeNoReheat(
                model, model.alwaysOnDiscreteSchedule()
            ),
        ))
        authoring = HVACAuthoring()
        loop_handle, zone_handle = str(loop.handle()), str(zone.handle())
        diffuser = "AirTerminal:SingleDuct:ConstantVolume:NoReheat"
        self.assertEqual(authoring.air_loops(model)[0]["terminal_types"], [diffuser])

        authoring.preview_air_zones(model, loop_handle, [
            {"action": "disconnect", "zone_handle": zone_handle},
        ])
        self.assertEqual(authoring.air_loops(model)[0]["terminal_types"], [])
        copied = authoring.preview_air_zones(model, loop_handle, [
            {"action": "connect", "zone_handle": zone_handle},
        ])
        self.assertIsNone(
            copied["changes"][0]["terminal"],
            "an empty loop has no terminal for OpenStudio to copy",
        )

        authoring.preview_air_zones(model, loop_handle, [
            {"action": "disconnect", "zone_handle": zone_handle},
        ])
        created = authoring.preview_air_zones(model, loop_handle, [
            {"action": "connect", "zone_handle": zone_handle, "new_terminal_type": diffuser},
        ])
        self.assertEqual(created["changes"][0]["terminal"]["type"], diffuser)
        self.assertIn(diffuser, [item["type"] for item in created["added_objects"]])

        for change in (
            {"action": "connect", "zone_handle": zone_handle,
             "new_terminal_type": "AirTerminal:SingleDuct:VAV:Reheat"},
            {"action": "connect", "zone_handle": zone_handle,
             "new_terminal_type": diffuser, "terminal_handle": zone_handle},
            {"action": "disconnect", "zone_handle": zone_handle, "new_terminal_type": diffuser},
        ):
            with self.assertRaises(ValueError):
                authoring.preview_air_zones(model, loop_handle, [change])

    def test_catalog_covers_every_object_type_of_the_installed_sdk(self):
        # Fails on an SDK upgrade until the catalog is regenerated; run
        # scripts/generate_ui_catalog.py --report to review what changed.
        import openstudio

        factory = openstudio.IddFactory.instance()
        file_type = openstudio.IddFileType("OpenStudio")
        installed = {item.name() for item in factory.getObjects(file_type) if item.name().startswith("OS:")}
        catalog = get_catalog()
        self.assertEqual(catalog["idd_version"], factory.getVersion(file_type))
        self.assertEqual({item["idd_name"] for item in catalog["objects"].values()}, installed)

    def test_program_objects_are_read_only(self):
        import openstudio

        model = openstudio.model.Model()
        program = openstudio.model.EnergyManagementSystemProgram(model)
        program.setName("UI_read_only_program")
        schema = get_object_type("EnergyManagementSystem:Program")
        self.assertEqual(schema["read_only"], "program")
        self.assertFalse(any(item["editable"] for item in schema["fields"] + schema["extensible_group"]))
        name = next(item for item in schema["fields"] if item["name"] == "Name")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ems.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())
        app = create_app(sessions)
        for command in (
            {"type": "set_field", "handle": str(program.handle()), "field_id": name["id"], "value": "Renamed"},
            {"type": "add_object", "object_type": "EnergyManagementSystem:Program", "values": {}},
            {"type": "add_object", "object_type": "PythonPlugin:Instance", "values": {}},
        ):
            with self.subTest(command=command["type"], object_type=command.get("object_type")):
                status, body = wsgi_request(
                    app, "POST", f"/api/models/{session.id}/commands", json.dumps(command).encode(),
                )
                self.assertTrue(status["status"].startswith("400"), body)
                self.assertIn("read-only", body.decode())
        self.assertEqual(session.revision, 0)
        status, body = wsgi_request(app, "GET", "/api/ui/object-actions")
        actions = json.loads(body)
        for key in ("duplicate_types", "delete_types", "create_types"):
            self.assertNotIn("EnergyManagementSystem:Program", actions[key])

    def test_topology_node_reference_cannot_be_edited_as_a_field(self):
        import openstudio

        model = openstudio.model.exampleModel()
        manager = next(
            item for item in model.getSetpointManagerSingleZoneReheats()
            if item.nameString() == "Setpoint Manager Single Zone Reheat 1"
        )
        current_node = manager.setpointNode().get()
        replacement = next(
            item for item in model.getNodes()
            if item.nameString() == "Node 5"
        )
        schema = get_object_type("SetpointManager:SingleZone:Reheat")
        field = next(
            item for item in schema["fields"]
            if item["name"] == "Setpoint Node or NodeList Name"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "protected-node.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())
        app = create_app(sessions)
        status, body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/commands",
            json.dumps({
                "type": "set_field",
                "handle": str(manager.handle()),
                "field_id": field["id"],
                "value": str(replacement.handle()),
            }).encode(),
        )
        self.assertTrue(status["status"].startswith("400"), body)
        self.assertIn("managed through HVAC topology operations", body.decode())
        self.assertEqual(session.revision, 0)
        self.assertEqual(
            sessions.read_object(session.id, str(manager.handle()))["reference_links"][field["id"]]["handle"],
            str(current_node.handle()),
        )

    def test_air_loop_zone_terminal_attach_replace_and_disconnect(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        first_loop = openstudio.model.AirLoopHVAC(model)
        first_loop.setName("UI first air loop")
        second_loop = openstudio.model.AirLoopHVAC(model)
        second_loop.setName("UI second air loop")
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI movable zone")
        schedule = model.alwaysOnDiscreteSchedule()
        first_terminal = openstudio.model.AirTerminalSingleDuctVAVNoReheat(
            model, schedule
        )
        first_terminal.setName("UI first terminal")
        second_terminal = openstudio.model.AirTerminalSingleDuctVAVNoReheat(
            model, schedule
        )
        second_terminal.setName("UI replacement terminal")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "air-zone-branch.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        loops = json.loads(wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/air-loops"
        )[1])["items"]
        loops_by_name = {item["name"]: item["handle"] for item in loops}
        terminals = json.loads(wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/air-terminals"
        )[1])["items"]
        terminal_handles = {item["name"]: item["handle"] for item in terminals}
        zone_handle = str(zone.handle())

        first_payload = {
            "action": "connect",
            "air_loop_handle": loops_by_name["UI first air loop"],
            "zone_handle": zone_handle,
            "terminal_handle": terminal_handles["UI first terminal"],
            "expected_removed_handles": [],
        }
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zone/preview",
            json.dumps(first_payload).encode(),
        )
        self.assertTrue(preview_status["status"].startswith("200"), preview_body)
        self.assertEqual(session.revision, 0)
        connect_status, connect_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zone",
            json.dumps(first_payload).encode(),
        )
        self.assertTrue(connect_status["status"].startswith("200"), connect_body)
        self.assertEqual(
            json.loads(connect_body)["terminal"]["handle"],
            terminal_handles["UI first terminal"],
        )

        replacement_payload = {
            "action": "connect",
            "air_loop_handle": loops_by_name["UI second air loop"],
            "zone_handle": zone_handle,
            "terminal_handle": terminal_handles["UI replacement terminal"],
            "replace_existing": True,
        }
        replace_preview_status, replace_preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zone/preview",
            json.dumps(replacement_payload).encode(),
        )
        self.assertTrue(
            replace_preview_status["status"].startswith("200"),
            replace_preview_body,
        )
        replacement_payload["expected_removed_handles"] = [
            item["handle"]
            for item in json.loads(replace_preview_body)["removed_objects"]
        ]
        stale_payload = {**replacement_payload, "expected_removed_handles": []}
        stale_status, stale_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zone",
            json.dumps(stale_payload).encode(),
        )
        self.assertTrue(stale_status["status"].startswith("400"), stale_body)
        self.assertEqual(session.revision, 1)
        replace_status, replace_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zone",
            json.dumps(replacement_payload).encode(),
        )
        self.assertTrue(replace_status["status"].startswith("200"), replace_body)
        remaining_handles = {str(item.handle()) for item in session.model.objects()}
        self.assertNotIn(terminal_handles["UI first terminal"], remaining_handles)
        self.assertIn(terminal_handles["UI replacement terminal"], remaining_handles)
        zones = json.loads(wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/zones/all"
        )[1])["items"]
        moved_zone = next(item for item in zones if item["handle"] == zone_handle)
        self.assertEqual(
            moved_zone["air_loop"]["handle"],
            loops_by_name["UI second air loop"],
        )

        disconnect_payload = {
            "action": "disconnect",
            "air_loop_handle": loops_by_name["UI second air loop"],
            "zone_handle": zone_handle,
        }
        disconnect_preview_status, disconnect_preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zone/preview",
            json.dumps(disconnect_payload).encode(),
        )
        self.assertTrue(
            disconnect_preview_status["status"].startswith("200"),
            disconnect_preview_body,
        )
        disconnect_payload["expected_removed_handles"] = [
            item["handle"]
            for item in json.loads(disconnect_preview_body)["removed_objects"]
        ]
        disconnect_status, disconnect_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-zone",
            json.dumps(disconnect_payload).encode(),
        )
        self.assertTrue(disconnect_status["status"].startswith("200"), disconnect_body)
        self.assertNotIn(
            terminal_handles["UI replacement terminal"],
            {str(item.handle()) for item in session.model.objects()},
        )
        zones = json.loads(wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/zones/all"
        )[1])["items"]
        self.assertIsNone(next(
            item for item in zones if item["handle"] == zone_handle
        )["air_loop"])
        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"), undo_body)
        zones = json.loads(wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/zones/all"
        )[1])["items"]
        self.assertEqual(
            next(item for item in zones if item["handle"] == zone_handle)["air_loop"]["handle"],
            loops_by_name["UI second air loop"],
        )
        redo_status, redo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "redo"}).encode(),
        )
        self.assertTrue(redo_status["status"].startswith("200"), redo_body)

    def test_air_loop_supply_connect_reorder_and_disconnect(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        air_loop.setName("UI supply edit loop")
        fan = openstudio.model.FanVariableVolume(
            model, model.alwaysOnDiscreteSchedule()
        )
        fan.setName("UI movable supply fan")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "air-supply-edit.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        loop_handle = str(air_loop.handle())
        fan_handle = str(fan.handle())
        nodes = json.loads(wsgi_request(
            app,
            "GET",
            f"/api/models/{session.id}/hvac/supply-nodes?air_loop_handle={loop_handle}",
        )[1])["items"]
        node_handles = {item["handle"] for item in nodes}
        self.assertIn(str(air_loop.supplyOutletNode().handle()), node_handles)
        self.assertIn(str(air_loop.supplyInletNode().handle()), node_handles)

        connect_payload = {
            "action": "connect",
            "air_loop_handle": loop_handle,
            "component_handle": fan_handle,
            "node_handle": str(air_loop.supplyOutletNode().handle()),
        }
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-supply/preview",
            json.dumps(connect_payload).encode(),
        )
        self.assertTrue(preview_status["status"].startswith("200"), preview_body)
        self.assertEqual(session.revision, 0)
        connect_payload["expected_removed_handles"] = [
            item["handle"]
            for item in json.loads(preview_body)["removed_objects"]
        ]
        connect_status, connect_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-supply",
            json.dumps(connect_payload).encode(),
        )
        self.assertTrue(connect_status["status"].startswith("200"), connect_body)
        self.assertIn(
            fan_handle,
            [item["handle"] for item in json.loads(connect_body)["supply_order"]],
        )

        reorder_payload = {
            "action": "reorder",
            "air_loop_handle": loop_handle,
            "component_handle": fan_handle,
            "node_handle": str(air_loop.supplyInletNode().handle()),
        }
        reorder_preview_status, reorder_preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-supply/preview",
            json.dumps(reorder_payload).encode(),
        )
        self.assertTrue(
            reorder_preview_status["status"].startswith("200"),
            reorder_preview_body,
        )
        reorder_payload["expected_removed_handles"] = [
            item["handle"]
            for item in json.loads(reorder_preview_body)["removed_objects"]
        ]
        reorder_status, reorder_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-supply",
            json.dumps(reorder_payload).encode(),
        )
        self.assertTrue(reorder_status["status"].startswith("200"), reorder_body)
        self.assertIn(
            fan_handle,
            [item["handle"] for item in json.loads(reorder_body)["supply_order"]],
        )

        disconnect_payload = {
            "action": "disconnect",
            "air_loop_handle": loop_handle,
            "component_handle": fan_handle,
        }
        disconnect_preview_status, disconnect_preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-supply/preview",
            json.dumps(disconnect_payload).encode(),
        )
        self.assertTrue(
            disconnect_preview_status["status"].startswith("200"),
            disconnect_preview_body,
        )
        disconnect_payload["expected_removed_handles"] = [
            item["handle"]
            for item in json.loads(disconnect_preview_body)["removed_objects"]
        ]
        disconnect_status, disconnect_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/air-supply",
            json.dumps(disconnect_payload).encode(),
        )
        self.assertTrue(disconnect_status["status"].startswith("200"), disconnect_body)
        self.assertNotIn(
            fan_handle,
            {
                item["handle"]
                for item in sessions.list_related_objects(
                    session.id, loop_handle, "air_loop_supply_components"
                )["items"]
            },
        )
        self.assertIn(fan_handle, {str(item.handle()) for item in session.model.objects()})
        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"), undo_body)
        self.assertIn(
            fan_handle,
            {
                item["handle"]
                for item in sessions.list_related_objects(
                    session.id, loop_handle, "air_loop_supply_components"
                )["items"]
            },
        )
        redo_status, redo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "redo"}).encode(),
        )
        self.assertTrue(redo_status["status"].startswith("200"), redo_body)

    def test_supply_node_choices_cover_dual_duct_decks(self):
        import btap.modeling as modeling
        from btap.ui_hvac import HVACAuthoring
        from tests.support import load_fixture

        model = load_fixture()
        zones = model.getThermalZones()
        modeling.build_system(
            model,
            "Dual-duct VAV with gas boiler and water-cooled chiller",
            zones,
            namer="necb_pipe_name",
        )
        dual_loops = [
            loop for loop in model.getAirLoopHVACs() if loop.isDualDuct()
        ]
        self.assertEqual(len(dual_loops), 1)
        for loop in dual_loops:
            nodes = HVACAuthoring().air_supply_nodes(model, str(loop.handle()))
            available = {item["handle"] for item in nodes}
            deck_outlets = {str(node.handle()) for node in loop.supplyOutletNodes()}
            self.assertTrue(deck_outlets.issubset(available))

    def test_zone_equipment_priority_change_preserves_unique_order(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI priority zone")
        primary = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
        primary.setName("UI priority baseboard A")
        secondary = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
        secondary.setName("UI priority baseboard B")
        self.assertTrue(primary.addToThermalZone(zone))
        self.assertTrue(secondary.addToThermalZone(zone))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "zone-priority.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        zone_handle = str(zone.handle())
        equipment_status, equipment_body = wsgi_request(
            app,
            "GET",
            f"/api/models/{session.id}/hvac/zone-equipment?zone_handle={zone_handle}",
        )
        self.assertTrue(equipment_status["status"].startswith("200"), equipment_body)
        equipment = json.loads(equipment_body)["items"]
        rows = {item["name"]: item for item in equipment}
        selected = rows["UI priority baseboard B"]
        previous = selected["heating_priority"]
        desired = 1 if previous != 1 else 2
        payload = {
            "zone_handle": zone_handle,
            "equipment_handle": selected["handle"],
            "load": "heating",
            "priority": desired,
        }
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-priority/preview",
            json.dumps(payload).encode(),
        )
        self.assertTrue(preview_status["status"].startswith("200"), preview_body)
        self.assertEqual(session.revision, 0)
        result_status, result_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-priority",
            json.dumps(payload).encode(),
        )
        self.assertTrue(result_status["status"].startswith("200"), result_body)
        result = json.loads(result_body)
        self.assertEqual(result["priority"], desired)
        active_priorities = [
            item["heating_priority"] for item in result["items"]
            if item["heating_priority"] > 0
        ]
        self.assertEqual(len(active_priorities), len(set(active_priorities)))
        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"), undo_body)
        equipment = json.loads(wsgi_request(
            app,
            "GET",
            f"/api/models/{session.id}/hvac/zone-equipment?zone_handle={zone_handle}",
        )[1])["items"]
        self.assertEqual(
            next(item for item in equipment if item["handle"] == selected["handle"])[
                "heating_priority"
            ],
            previous,
        )
        redo_status, redo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "redo"}).encode(),
        )
        self.assertTrue(redo_status["status"].startswith("200"), redo_body)

    def test_zone_equipment_add_remove_keeps_object_and_undoes(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI equipment edit zone")
        original = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
        original.setName("UI existing detached baseboard")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "zone-equipment-edit.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        zone_handle = str(zone.handle())
        options_status, options_body = wsgi_request(
            app,
            "GET",
            f"/api/models/{session.id}/hvac/zone-equipment/options?zone_handle={zone_handle}",
        )
        self.assertTrue(options_status["status"].startswith("200"), options_body)
        options = json.loads(options_body)
        self.assertIn(
            str(original.handle()),
            {item["handle"] for item in options["available"]},
        )

        add_payload = {
            "action": "add",
            "zone_handle": zone_handle,
            "equipment_type": "electric_baseboard",
        }
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-equipment/preview",
            json.dumps(add_payload).encode(),
        )
        self.assertTrue(preview_status["status"].startswith("200"), preview_body)
        preview = json.loads(preview_body)
        self.assertEqual(preview["expected_zone_equipment_handles"], [])
        self.assertEqual(session.revision, 0)
        add_payload["expected_zone_equipment_handles"] = preview[
            "expected_zone_equipment_handles"
        ]
        add_status, add_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-equipment",
            json.dumps(add_payload).encode(),
        )
        self.assertTrue(add_status["status"].startswith("200"), add_body)
        added = json.loads(add_body)
        self.assertEqual(added["equipment"]["type"], "ZoneHVAC:Baseboard:Convective:Electric")

        existing_payload = {
            "action": "add",
            "zone_handle": zone_handle,
            "equipment_handle": str(original.handle()),
        }
        existing_preview = json.loads(wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-equipment/preview",
            json.dumps(existing_payload).encode(),
        )[1])
        existing_payload["expected_zone_equipment_handles"] = (
            existing_preview["expected_zone_equipment_handles"]
        )
        existing_status, existing_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-equipment",
            json.dumps(existing_payload).encode(),
        )
        self.assertTrue(existing_status["status"].startswith("200"), existing_body)
        self.assertEqual(
            {item["handle"] for item in json.loads(existing_body)["items"]},
            {added["equipment"]["handle"], str(original.handle())},
        )

        remove_payload = {
            "action": "remove",
            "zone_handle": zone_handle,
            "equipment_handle": str(original.handle()),
        }
        remove_preview = json.loads(wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-equipment/preview",
            json.dumps(remove_payload).encode(),
        )[1])
        remove_payload["expected_zone_equipment_handles"] = (
            remove_preview["expected_zone_equipment_handles"]
        )
        remove_status, remove_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-equipment",
            json.dumps(remove_payload).encode(),
        )
        self.assertTrue(remove_status["status"].startswith("200"), remove_body)
        self.assertEqual(json.loads(remove_body)["removed_objects"], [])
        self.assertIn(
            str(original.handle()),
            {str(item.handle()) for item in session.model.objects()},
        )
        detached = next(
            item for item in session.model.objects()
            if str(item.handle()) == str(original.handle())
        ).to_ZoneHVACComponent().get()
        self.assertFalse(detached.thermalZone().is_initialized())

        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"), undo_body)
        equipment = json.loads(wsgi_request(
            app,
            "GET",
            f"/api/models/{session.id}/hvac/zone-equipment?zone_handle={zone_handle}",
        )[1])["items"]
        self.assertIn(str(original.handle()), {item["handle"] for item in equipment})

    def test_hot_water_baseboard_add_connects_coil_to_selected_loop(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI hydronic equipment zone")
        plant_loop = openstudio.model.PlantLoop(model)
        plant_loop.setName("UI hydronic equipment loop")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "zone-equipment-water.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        payload = {
            "action": "add",
            "zone_handle": str(zone.handle()),
            "equipment_type": "hot_water_baseboard",
            "plant_loop_handle": str(plant_loop.handle()),
        }
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-equipment/preview",
            json.dumps(payload).encode(),
        )
        self.assertTrue(preview_status["status"].startswith("200"), preview_body)
        preview = json.loads(preview_body)
        self.assertEqual(preview["plant_loop"]["handle"], str(plant_loop.handle()))
        self.assertTrue(any(
            item["type"] == "Coil:Heating:Water:Baseboard"
            for item in preview["added_objects"]
        ))
        payload["expected_zone_equipment_handles"] = (
            preview["expected_zone_equipment_handles"]
        )
        status, body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/zone-equipment",
            json.dumps(payload).encode(),
        )
        self.assertTrue(status["status"].startswith("200"), body)
        result = json.loads(body)
        self.assertEqual(result["plant_loop"]["handle"], str(plant_loop.handle()))
        self.assertEqual(len(result["items"]), 1)

    def test_plant_component_disconnect_then_confirmed_delete_and_undo(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        plant_loop = openstudio.model.PlantLoop(model)
        plant_loop.setName("UI removable plant loop")
        boiler = openstudio.model.BoilerHotWater(model)
        boiler.setName("UI removable boiler")
        self.assertTrue(plant_loop.addSupplyBranchForComponent(boiler))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plant-delete.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        loop_handle = str(plant_loop.handle())
        component_handle = str(boiler.handle())
        delete_payload = json.dumps({"component_handle": component_handle}).encode()
        connected_delete_status, connected_delete_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/component-deletion/preview",
            delete_payload,
        )
        self.assertTrue(connected_delete_status["status"].startswith("400"))
        self.assertIn("Disconnect", json.loads(connected_delete_body)["error"])

        disconnect_data = {
            "plant_loop_handle": loop_handle,
            "component_handle": component_handle,
            "side": "Supply",
        }
        disconnect_payload = json.dumps(disconnect_data).encode()
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/plant-disconnection/preview",
            disconnect_payload,
        )
        self.assertTrue(preview_status["status"].startswith("200"), preview_body)
        disconnect_data["expected_removed_handles"] = [
            item["handle"]
            for item in json.loads(preview_body)["removed_objects"]
        ]
        disconnect_status, disconnect_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/plant-disconnection",
            json.dumps(disconnect_data).encode(),
        )
        self.assertTrue(disconnect_status["status"].startswith("200"), disconnect_body)
        self.assertIn(
            component_handle,
            {str(item.handle()) for item in session.model.objects()},
        )
        self.assertEqual(
            sessions.list_related_objects(
                session.id, loop_handle, "plant_loop_supply_components"
            )["items"],
            [],
        )

        delete_preview_status, delete_preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/component-deletion/preview",
            delete_payload,
        )
        self.assertTrue(delete_preview_status["status"].startswith("200"), delete_preview_body)
        deletion_preview = json.loads(delete_preview_body)
        removed_handles = [
            item["handle"] for item in deletion_preview["removed_objects"]
        ]
        self.assertIn(component_handle, removed_handles)
        stale_status, stale_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/component-deletion",
            json.dumps({
                "component_handle": component_handle,
                "expected_removed_handles": [],
            }).encode(),
        )
        self.assertTrue(stale_status["status"].startswith("400"))
        self.assertIn("preview the deletion again", json.loads(stale_body)["error"])
        self.assertIn(
            component_handle,
            {str(item.handle()) for item in session.model.objects()},
        )
        delete_status, delete_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/component-deletion",
            json.dumps({
                "component_handle": component_handle,
                "expected_removed_handles": removed_handles,
            }).encode(),
        )
        self.assertTrue(delete_status["status"].startswith("200"), delete_body)
        self.assertNotIn(
            component_handle,
            {str(item.handle()) for item in session.model.objects()},
        )
        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"), undo_body)
        self.assertIn(
            component_handle,
            {str(item.handle()) for item in session.model.objects()},
        )
        disconnect_undo_status, disconnect_undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(
            disconnect_undo_status["status"].startswith("200"),
            disconnect_undo_body,
        )
        self.assertIn(
            component_handle,
            {
                item["handle"]
                for item in sessions.list_related_objects(
                    session.id, loop_handle, "plant_loop_supply_components"
                )["items"]
            },
        )

    def test_air_loop_water_coil_can_connect_to_plant_demand_and_undo(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        air_loop.setName("UI shared-coil air loop")
        plant_loop = openstudio.model.PlantLoop(model)
        plant_loop.setName("UI shared-coil plant loop")
        coil = openstudio.model.CoilCoolingWater(model)
        coil.setName("UI shared water coil")
        self.assertTrue(coil.addToNode(air_loop.supplyOutletNode()))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shared-coil.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        loops = json.loads(wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/plant-loops"
        )[1])["items"]
        target_loop = next(
            item for item in loops if item["name"] == "UI shared-coil plant loop"
        )
        components = json.loads(wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/components"
        )[1])["items"]
        shared_coil = next(
            item for item in components if item["name"] == "UI shared water coil"
        )
        payload = json.dumps({
            "plant_loop_handle": target_loop["handle"],
            "component_handle": shared_coil["handle"],
            "side": "Demand",
        }).encode()
        original_count = len(session.model.objects())
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/connection/preview",
            payload,
        )
        self.assertTrue(preview_status["status"].startswith("200"), preview_body)
        self.assertEqual(json.loads(preview_body)["side"], "Demand")
        self.assertEqual(len(session.model.objects()), original_count)
        self.assertEqual(session.revision, 0)

        connect_status, connect_body = wsgi_request(
            app, "POST", f"/api/models/{session.id}/hvac/connection", payload
        )
        self.assertTrue(connect_status["status"].startswith("200"), connect_body)
        self.assertTrue(
            sessions.list_related_objects(
                session.id,
                target_loop["handle"],
                "plant_loop_demand_components",
            )["items"]
        )
        air_components = sessions.list_related_objects(
            session.id, str(air_loop.handle()), "air_loop_supply_components"
        )["items"]
        self.assertIn(shared_coil["handle"], {
            item["handle"] for item in air_components
        })

        duplicate_status, duplicate_body = wsgi_request(
            app, "POST", f"/api/models/{session.id}/hvac/connection", payload
        )
        self.assertTrue(duplicate_status["status"].startswith("400"))
        self.assertIn("already attached", json.loads(duplicate_body)["error"])

        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"))
        self.assertEqual(
            sessions.list_related_objects(
                session.id,
                target_loop["handle"],
                "plant_loop_demand_components",
            )["items"],
            [],
        )
        self.assertIn(shared_coil["handle"], {
            item["handle"]
            for item in sessions.list_related_objects(
                session.id, str(air_loop.handle()), "air_loop_supply_components"
            )["items"]
        })
        redo_status, redo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "redo"}).encode(),
        )
        self.assertTrue(redo_status["status"].startswith("200"))
        self.assertIn(shared_coil["handle"], {
            item["handle"]
            for item in sessions.list_related_objects(
                session.id,
                target_loop["handle"],
                "plant_loop_demand_components",
            )["items"]
        })

    def test_existing_plant_component_connection_preview_build_and_history(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        plant_loop = openstudio.model.PlantLoop(model)
        plant_loop.setName("UI target plant loop")
        boiler = openstudio.model.BoilerHotWater(model)
        boiler.setName("UI detached boiler")
        occupied_loop = openstudio.model.PlantLoop(model)
        occupied_boiler = openstudio.model.BoilerHotWater(model)
        occupied_boiler.setName("UI already-connected boiler")
        self.assertTrue(occupied_loop.addSupplyBranchForComponent(occupied_boiler))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plant-connection.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        loops_status, loops_body = wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/plant-loops"
        )
        self.assertTrue(loops_status["status"].startswith("200"))
        loops = json.loads(loops_body)["items"]
        target_loop = next(item for item in loops if item["name"] == "UI target plant loop")
        components_status, components_body = wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/components"
        )
        self.assertTrue(components_status["status"].startswith("200"))
        components = json.loads(components_body)["items"]
        component = next(item for item in components if item["name"] == "UI detached boiler")
        self.assertNotIn("UI already-connected boiler", [item["name"] for item in components])

        payload = json.dumps({
            "plant_loop_handle": target_loop["handle"],
            "component_handle": component["handle"],
            "side": "Supply",
        }).encode()
        before_count = len(session.model.objects())
        preview_status, preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/connection/preview",
            payload,
        )
        self.assertTrue(preview_status["status"].startswith("200"))
        preview = json.loads(preview_body)
        self.assertEqual(preview["side"], "Supply")
        self.assertEqual(preview["component"]["name"], "UI detached boiler")
        self.assertEqual(len(session.model.objects()), before_count)
        self.assertEqual(session.revision, 0)

        incompatible = json.dumps({
            "plant_loop_handle": target_loop["handle"],
            "component_handle": component["handle"],
            "side": "Demand",
        }).encode()
        incompatible_status, incompatible_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/connection/preview",
            incompatible,
        )
        self.assertTrue(incompatible_status["status"].startswith("400"))
        self.assertIn("SDK refused", json.loads(incompatible_body)["error"])
        self.assertEqual(len(session.model.objects()), before_count)

        malformed = json.dumps({
            "plant_loop_handle": target_loop["handle"],
            "component_handle": component["handle"],
            "side": [],
        }).encode()
        malformed_status, malformed_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/connection/preview",
            malformed,
        )
        self.assertTrue(malformed_status["status"].startswith("400"))
        self.assertIn("must be Supply or Demand", json.loads(malformed_body)["error"])

        connect_status, connect_body = wsgi_request(
            app, "POST", f"/api/models/{session.id}/hvac/connection", payload
        )
        self.assertTrue(connect_status["status"].startswith("200"))
        connected = json.loads(connect_body)
        self.assertEqual(connected["revision"], 1)
        self.assertTrue(connected["can_undo"])
        self.assertIn(
            component["handle"],
            {
                item["handle"]
                for item in sessions.list_related_objects(
                    session.id, target_loop["handle"], "plant_loop_supply_components"
                )["items"]
            },
        )

        rejected_status, rejected_body = wsgi_request(
            app, "POST", f"/api/models/{session.id}/hvac/connection", payload
        )
        self.assertTrue(rejected_status["status"].startswith("400"))
        self.assertIn("already attached", json.loads(rejected_body)["error"])
        self.assertEqual(session.revision, 1)

        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"))
        self.assertEqual(
            sessions.list_related_objects(
                session.id, target_loop["handle"], "plant_loop_supply_components"
            )["items"],
            [],
        )
        redo_status, redo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "redo"}).encode(),
        )
        self.assertTrue(redo_status["status"].startswith("200"))
        self.assertTrue(json.loads(redo_body)["can_undo"])
        self.assertIn(
            component["handle"],
            {
                item["handle"]
                for item in sessions.list_related_objects(
                    session.id, target_loop["handle"], "plant_loop_supply_components"
                )["items"]
            },
        )

    def test_autosizable_numeric_field_accepts_sdk_special_value(self):
        import openstudio

        model = openstudio.model.Model()
        pump = openstudio.model.PumpVariableSpeed(model)
        pump.setName("UI autosizable pump")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "autosizable.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        field = next(
            item
            for item in get_object_type("Pump:VariableSpeed")["fields"]
            if item["name"] == "Rated Flow Rate"
        )
        result = sessions.apply_command(session.id, {
            "type": "set_field",
            "handle": str(pump.handle()),
            "field_id": field["id"],
            "value": "Autosize",
        })
        self.assertTrue(result["can_undo"])
        stored = sessions.read_object(session.id, str(pump.handle()))["values"][field["id"]]
        self.assertEqual(stored.casefold(), "autosize")

    def test_hvac_template_preview_build_rollback_and_history(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI unserved zone")
        thermostat = openstudio.model.ThermostatSetpointDualSetpoint(model)
        self.assertTrue(zone.setThermostatSetpointDualSetpoint(thermostat))
        ineligible_zone = openstudio.model.ThermalZone(model)
        ineligible_zone.setName("UI zone without thermostat")
        second_zone = openstudio.model.ThermalZone(model)
        second_zone.setName("UI second unserved zone")
        self.assertTrue(
            second_zone.setThermostatSetpointDualSetpoint(
                openstudio.model.ThermostatSetpointDualSetpoint(model)
            )
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hvac.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        templates_status, templates_body = wsgi_request(
            app, "GET", "/api/hvac/templates"
        )
        self.assertTrue(templates_status["status"].startswith("200"))
        templates = json.loads(templates_body)
        self.assertTrue(templates["available"])
        self.assertTrue(templates["diagrams_available"])
        self.assertGreater(len(templates["templates"]), 100)
        self.assertIn("psz-gas-perzone", [item["id"] for item in templates["templates"]])
        self.assertTrue(all(item["family"] and item["facets"] for item in templates["templates"]))
        diagrams_status, diagrams_body = wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/diagrams"
        )
        self.assertTrue(diagrams_status["status"].startswith("200"), diagrams_body)
        diagrams = json.loads(diagrams_body)
        self.assertTrue(diagrams["empty"])
        self.assertEqual(diagrams["loops"], [])
        self.assertEqual(
            {item["name"] for item in diagrams["components"]},
            {"UI unserved zone", "UI zone without thermostat", "UI second unserved zone"},
        )
        self.assertTrue(all(
            item["air_loop"] is None and item["plant_loop"] is None
            for item in diagrams["components"]
        ))

        eligibility_status, eligibility_body = wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/zone-eligibility"
        )
        self.assertTrue(eligibility_status["status"].startswith("200"))
        eligibility = {
            item["name"]: item for item in json.loads(eligibility_body)["items"]
        }
        self.assertFalse(eligibility["UI zone without thermostat"]["eligible"])
        self.assertIn(
            "Missing dual-setpoint thermostat",
            eligibility["UI zone without thermostat"]["reasons"],
        )

        zones_status, zones_body = wsgi_request(
            app, "GET", f"/api/models/{session.id}/hvac/zones"
        )
        self.assertTrue(zones_status["status"].startswith("200"))
        eligible_zones = json.loads(zones_body)["items"]
        self.assertEqual(
            {item["name"] for item in eligible_zones},
            {"UI unserved zone", "UI second unserved zone"},
        )
        zone_handles = [item["handle"] for item in eligible_zones]
        shared_template = next(
            item for item in templates["templates"]
            if item["id"] == "psz-gas-hwbb-gasboiler"
        )
        self.assertEqual(shared_template["scope"], "shared")
        shared_payload = {
            "template_id": shared_template["id"],
            "zone_handles": zone_handles,
        }
        missing_control_status, missing_control_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/preview",
            json.dumps(shared_payload).encode(),
        )
        self.assertTrue(missing_control_status["status"].startswith("400"))
        self.assertIn("Choose which selected zone", json.loads(missing_control_body)["error"])
        shared_payload["control_zone_handle"] = zone_handles[0]
        shared_preview_status, shared_preview_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/preview",
            json.dumps(shared_payload).encode(),
        )
        self.assertTrue(shared_preview_status["status"].startswith("200"))
        self.assertEqual(
            json.loads(shared_preview_body)["control_zone"]["handle"],
            zone_handles[0],
        )
        before_count = len(session.model.objects())
        payload = json.dumps({
            "template_id": "psz-gas-perzone",
            "zone_handles": zone_handles,
            "plant_sharing": "create_new",
        }).encode()
        preview_status, preview_body = wsgi_request(
            app, "POST", f"/api/models/{session.id}/hvac/preview", payload
        )
        self.assertTrue(preview_status["status"].startswith("200"))
        preview = json.loads(preview_body)
        self.assertTrue(preview["added_objects"])
        self.assertEqual(len(preview["zones"]), 2)
        self.assertEqual(preview["plant_sharing"], "create_new")
        self.assertEqual(preview["removed_objects"], [])
        self.assertFalse(preview["simulated"])
        self.assertEqual(len(session.model.objects()), before_count)
        self.assertEqual(session.revision, 0)

        build_status, build_body = wsgi_request(
            app, "POST", f"/api/models/{session.id}/hvac/build",
            json.dumps({
                **json.loads(payload),
                "expected_removed_handles": [],
            }).encode(),
        )
        self.assertTrue(build_status["status"].startswith("200"))
        built = json.loads(build_body)
        self.assertTrue(built["can_undo"])
        self.assertEqual(built["revision"], 1)
        self.assertGreater(len(session.model.objects()), before_count)
        self.assertEqual(sessions.audit_entries(session.id)[0]["action"], "build_hvac_template applied")

        rejected_status, rejected_body = wsgi_request(
            app, "POST", f"/api/models/{session.id}/hvac/build",
            json.dumps({
                **json.loads(payload),
                "expected_removed_handles": [],
            }).encode(),
        )
        self.assertTrue(rejected_status["status"].startswith("400"))
        self.assertIn("Already served", json.loads(rejected_body)["error"])
        self.assertEqual(session.revision, 1)

        undo_status, undo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "undo"}).encode(),
        )
        self.assertTrue(undo_status["status"].startswith("200"))
        self.assertTrue(json.loads(undo_body)["can_redo"])
        self.assertEqual(len(session.model.objects()), before_count)
        redo_status, redo_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/history",
            json.dumps({"action": "redo"}).encode(),
        )
        self.assertTrue(redo_status["status"].startswith("200"))
        self.assertTrue(json.loads(redo_body)["can_undo"])
        self.assertGreater(len(session.model.objects()), before_count)

        replacement_payload = {
            "template_id": "psz-gas-perzone",
            "zone_handles": zone_handles,
            "replace_existing": True,
            "plant_sharing": "create_new",
        }
        replacement_status, replacement_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/preview",
            json.dumps(replacement_payload).encode(),
        )
        self.assertTrue(replacement_status["status"].startswith("200"))
        replacement_preview = json.loads(replacement_body)
        removed_handles = [
            item["handle"] for item in replacement_preview["removed_objects"]
        ]
        self.assertTrue(removed_handles)
        revision_before_stale_build = session.revision
        object_count_before_stale_build = len(session.model.objects())
        stale_status, stale_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/build",
            json.dumps({
                **replacement_payload,
                "expected_removed_handles": [],
            }).encode(),
        )
        self.assertTrue(stale_status["status"].startswith("400"))
        self.assertIn("preview the edit again", json.loads(stale_body)["error"])
        self.assertEqual(session.revision, revision_before_stale_build)
        self.assertEqual(len(session.model.objects()), object_count_before_stale_build)

        replacement_status, replacement_body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session.id}/hvac/build",
            json.dumps({
                **replacement_payload,
                "expected_removed_handles": removed_handles,
            }).encode(),
        )
        self.assertTrue(replacement_status["status"].startswith("200"))

    def test_clean_hvac_template_family_previews(self):
        import openstudio

        from btap.ui_hvac import HVACAuthoring
        from tests.support import load_fixture

        model = load_fixture()
        zones_by_name = {
            zone.nameString(): zone for zone in model.getThermalZones()
        }
        selected_names = ["Thermal Zone 1", "Thermal Zone 2"]
        self.assertTrue(all(name in zones_by_name for name in selected_names))
        zone_handles = [
            str(zones_by_name[name].handle()) for name in selected_names
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hvac-family-fixture.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        app = create_app(sessions, hvac_authoring=HVACAuthoring())
        _, body = wsgi_request(app, "GET", "/api/hvac/templates")
        by_family = {}
        for template in json.loads(body)["templates"]:
            by_family.setdefault(template["family"], template)
        self.assertGreaterEqual(len(by_family), 20)
        for family, template in sorted(by_family.items()):
            payload = {
                "template_id": template["id"],
                "zone_handles": zone_handles,
                "plant_sharing": "reuse_compatible",
            }
            if template["scope"] == "shared":
                payload["control_zone_handle"] = zone_handles[0]
            status, response = wsgi_request(
                app,
                "POST",
                f"/api/models/{session.id}/hvac/preview",
                json.dumps(payload).encode(),
            )
            result = json.loads(response)
            self.assertTrue(
                status["status"].startswith("200"),
                f"{family} ({template['id']}): {result}",
            )
            self.assertEqual(result["template_id"], template["id"])
            self.assertEqual(
                {zone["handle"] for zone in result["zones"]},
                set(zone_handles),
            )
            self.assertGreaterEqual(
                result["added_count"], len(result["added_objects"])
            )
            self.assertEqual(
                sum(result["added_counts_by_type"].values()),
                result["added_count"],
            )
            if result["added_count"] > 200:
                self.assertEqual(len(result["added_objects"]), 200)
        self.assertEqual(session.revision, 0)

    def test_air_loop_supply_relationship_uses_sdk_component_order(self):
        import openstudio

        model = openstudio.model.Model()
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName("UI supply topology")
        coil = openstudio.model.CoilCoolingDXSingleSpeed(model)
        coil.setName("UI topology coil")
        fan = openstudio.model.FanVariableVolume(model)
        fan.setName("UI topology fan")
        self.assertTrue(coil.addToNode(loop.supplyOutletNode()))
        self.assertTrue(fan.addToNode(loop.supplyOutletNode()))
        expected = [
            (str(component.handle()), component.nameString())
            for component in loop.supplyComponents()
            if component.to_HVACComponent().is_initialized()
            and not component.to_Node().is_initialized()
        ]
        self.assertEqual({name for _, name in expected}, {"UI topology coil", "UI topology fan"})

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "supply.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        row = sessions.list_objects(session.id, object_type="AirLoopHVAC")["items"][0]
        result = sessions.list_related_objects(
            session.id, row["handle"], "air_loop_supply_components"
        )
        self.assertEqual(result["total"], 2)
        self.assertEqual(
            [(item["handle"], item["name"]) for item in result["items"]],
            expected,
        )
        self.assertEqual([item["order"] for item in result["items"]], [0, 1])
        self.assertTrue(all(item["side"] == "Supply" for item in result["items"]))
        self.assertTrue(all(item["supported"] for item in result["items"]))
        with self.assertRaisesRegex(ValueError, "requires an AirLoopHVAC owner"):
            sessions.list_related_objects(
                session.id,
                sessions.list_objects(
                    session.id, object_type="Coil:Cooling:DX:SingleSpeed"
                )["items"][0]["handle"],
                "air_loop_supply_components",
            )

    def test_loop_relationships_cover_both_sides_of_air_and_plant_loops(self):
        import openstudio

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        terminal = openstudio.model.AirTerminalSingleDuctConstantVolumeNoReheat(
            model, model.alwaysOnDiscreteSchedule()
        )
        terminal.setName("UI demand terminal")
        zone = openstudio.model.ThermalZone(model)
        self.assertTrue(air_loop.addBranchForZone(zone, terminal))

        plant_loop = openstudio.model.PlantLoop(model)
        boiler = openstudio.model.BoilerHotWater(model)
        boiler.setName("UI plant boiler")
        coil = openstudio.model.CoilHeatingWater(model)
        coil.setName("UI plant coil")
        self.assertTrue(coil.addToNode(air_loop.supplyOutletNode()))
        self.assertTrue(plant_loop.addSupplyBranchForComponent(boiler))
        self.assertTrue(plant_loop.addDemandBranchForComponent(coil))
        empty_air_loop = openstudio.model.AirLoopHVAC(model)
        empty_plant_loop = openstudio.model.PlantLoop(model)

        cases = [
            (
                air_loop,
                "air_loop_supply_components",
                "Supply",
                air_loop.supplyComponents(),
            ),
            (
                air_loop,
                "air_loop_demand_components",
                "Demand",
                air_loop.demandComponents(),
            ),
            (
                plant_loop,
                "plant_loop_supply_components",
                "Supply",
                plant_loop.supplyComponents(),
            ),
            (
                plant_loop,
                "plant_loop_demand_components",
                "Demand",
                plant_loop.demandComponents(),
            ),
        ]
        structural_types = {
            "AirLoopHVAC:ZoneSplitter",
            "AirLoopHVAC:ZoneMixer",
            "Connector:Splitter",
            "Connector:Mixer",
        }
        expected = {}
        for _owner, relationship, _side, components in cases:
            expected[relationship] = [
                (str(component.handle()), component.nameString())
                for component in components
                if component.to_HVACComponent().is_initialized()
                and not component.to_Node().is_initialized()
                and component.iddObject().name().removeprefix("OS:")
                not in structural_types
            ]
        self.assertTrue(any(name == "UI demand terminal" for _, name in expected["air_loop_demand_components"]))
        self.assertTrue(any(name == "UI plant boiler" for _, name in expected["plant_loop_supply_components"]))
        self.assertTrue(any(name == "UI plant coil" for _, name in expected["plant_loop_demand_components"]))

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "loops.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        for owner, relationship, side, _components in cases:
            result = sessions.list_related_objects(
                session.id, str(owner.handle()), relationship
            )
            self.assertEqual(result["total"], len(expected[relationship]))
            self.assertEqual(
                [(item["handle"], item["name"]) for item in result["items"]],
                expected[relationship],
            )
            self.assertEqual(
                [item["order"] for item in result["items"]],
                list(range(len(expected[relationship]))),
            )
            self.assertTrue(all(item["side"] == side for item in result["items"]))
        demand_types = {
            item["type"]: item["supported"]
            for item in sessions.list_related_objects(
                session.id, str(air_loop.handle()), "air_loop_demand_components"
            )["items"]
        }
        self.assertTrue(demand_types["AirTerminal:SingleDuct:ConstantVolume:NoReheat"])
        air_coil_handles = {
            item["handle"]
            for item in sessions.list_related_objects(
                session.id, str(air_loop.handle()), "air_loop_supply_components"
            )["items"]
            if item["type"] == "Coil:Heating:Water"
        }
        plant_coil_handles = {
            item["handle"]
            for item in sessions.list_related_objects(
                session.id, str(plant_loop.handle()), "plant_loop_demand_components"
            )["items"]
            if item["type"] == "Coil:Heating:Water"
        }
        self.assertEqual(air_coil_handles, plant_coil_handles)
        self.assertTrue(air_coil_handles)
        self.assertEqual(
            sessions.list_related_objects(
                session.id, str(empty_air_loop.handle()), "air_loop_demand_components"
            )["items"],
            [],
        )
        self.assertEqual(
            sessions.list_related_objects(
                session.id, str(empty_plant_loop.handle()), "plant_loop_demand_components"
            )["items"],
            [],
        )

    def test_read_object_resolves_schedule_links_and_shared_usage(self):
        import openstudio

        model = openstudio.model.Model()
        shared_schedule = openstudio.model.ScheduleConstant(model)
        shared_schedule.setName("UI shared schedule")
        other_schedule = openstudio.model.ScheduleConstant(model)
        other_schedule.setName("UI other schedule")
        first_loop = openstudio.model.AirLoopHVAC(model)
        first_loop.setName("UI first loop")
        self.assertTrue(first_loop.setAvailabilitySchedule(shared_schedule))
        second_loop = openstudio.model.AirLoopHVAC(model)
        second_loop.setName("UI second loop")
        self.assertTrue(second_loop.setAvailabilitySchedule(shared_schedule))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "linked.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        loops = sessions.list_objects(session.id, object_type="AirLoopHVAC")["items"]
        first = next(item for item in loops if item["name"] == "UI first loop")
        second = next(item for item in loops if item["name"] == "UI second loop")
        availability = next(
            item
            for item in get_object_type("AirLoopHVAC")["fields"]
            if item["name"] == "Availability Schedule"
        )
        link = sessions.read_object(session.id, first["handle"])["reference_links"][availability["id"]]
        schedules = sessions.list_objects(session.id, object_type="Schedule:Constant")["items"]
        shared = next(item for item in schedules if item["name"] == "UI shared schedule")
        other = next(item for item in schedules if item["name"] == "UI other schedule")
        self.assertEqual((link["handle"], link["type"], link["name"]), (
            shared["handle"], "Schedule:Constant", "UI shared schedule"
        ))
        self.assertEqual(link["usage_count"], 2)
        self.assertEqual(sessions.read_object(session.id, shared["handle"])["reference_usage"], 2)

        sessions.apply_command(session.id, {
            "type": "set_field",
            "handle": second["handle"],
            "field_id": availability["id"],
            "value": other["handle"],
        })
        self.assertEqual(sessions.read_object(session.id, shared["handle"])["reference_usage"], 1)
    def test_expiry_worker_removes_idle_session(self):
        import openstudio

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI expiring session")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions(ttl_seconds=1)
            session = sessions.create(path.read_bytes())

        session.last_access -= 2
        sessions.start_reaper(interval_seconds=0.01)
        try:
            for _ in range(100):
                with sessions._lock:
                    if session.id not in sessions._sessions:
                        break
                threading.Event().wait(0.01)
            self.assertNotIn(session.id, sessions._sessions)
        finally:
            sessions.stop_reaper()

    def test_load_edit_audit_undo_and_download(self):
        import openstudio

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI test zone")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        rows = sessions.list_objects(session.id, object_type="ThermalZone")["items"]
        row = next(item for item in rows if item["name"] == "UI test zone")
        schema = get_object_type("ThermalZone")
        multiplier = next(item for item in schema["fields"] if item["name"] == "Multiplier")
        result = sessions.apply_command(session.id, {
            "type": "set_field",
            "handle": row["handle"],
            "field_id": multiplier["id"],
            "value": 2,
        })
        self.assertEqual(result["revision"], 1)
        edited = sessions.read_object(session.id, row["handle"])
        self.assertEqual(edited["values"][multiplier["id"]], "2")
        self.assertEqual(sessions.audit_entries(session.id)[0]["level"], "info")

        sessions.history(session.id, "undo")
        undone = sessions.read_object(session.id, row["handle"])
        self.assertEqual(undone["values"][multiplier["id"]], "1")
        sessions.history(session.id, "redo")
        redone = sessions.read_object(session.id, row["handle"])
        self.assertEqual(redone["values"][multiplier["id"]], "2")

        material = sessions.apply_command(session.id, {
            "type": "add_object",
            "object_type": "Material",
            "values": {
                "A2": "UI test material",
                "A3": "MediumRough",
                "N1": 0.1,
                "N2": 0.5,
                "N3": 800,
                "N4": 900,
            },
        })
        construction = sessions.apply_command(session.id, {
            "type": "add_object",
            "object_type": "Construction",
            "values": {"A2": "UI test construction"},
        })
        layer = get_object_type("Construction")["extensible_group"][0]
        sessions.apply_command(session.id, {
            "type": "set_field",
            "handle": construction["value"],
            "field_id": layer["id"],
            "group_index": 0,
            "value": material["value"],
        })
        edited_construction = sessions.read_object(session.id, construction["value"])
        self.assertEqual(edited_construction["extensible_groups"][0][layer["id"]], "UI test material")
        self.assertIn(b"OS:ThermalZone", sessions.download(session.id))

    def test_oversized_edit_is_rolled_back(self):
        import openstudio

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI size limit")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())

        sessions._max_model_bytes = sessions._serialized_size(session.model) + 64
        name_field = next(
            item
            for item in get_object_type("ThermalZone")["fields"]
            if item["name"] == "Name"
        )
        row = next(
            item
            for item in sessions.list_objects(session.id, object_type="ThermalZone")["items"]
            if item["name"] == "UI size limit"
        )
        with self.assertRaisesRegex(ValueError, "model size limit"):
            sessions.apply_command(session.id, {
                "type": "set_field",
                "handle": row["handle"],
                "field_id": name_field["id"],
                "value": "x" * 2000,
            })

        restored = sessions.read_object(session.id, row["handle"])
        self.assertEqual(restored["values"][name_field["id"]], "UI size limit")
        self.assertEqual(session.revision, 0)
        self.assertFalse(session.undo_stack)
        self.assertFalse(sessions.audit_entries(session.id))

    def test_history_byte_budget_keeps_the_most_recent_undo_snapshot(self):
        import openstudio

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("UI history limit")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            osm = path.read_bytes()
            limit = len(osm) + 4096
            sessions = ModelSessions(
                max_model_bytes=limit,
                max_history_bytes=limit,
            )
            session = sessions.create(osm)

        name_field = next(
            item
            for item in get_object_type("ThermalZone")["fields"]
            if item["name"] == "Name"
        )
        row = next(
            item
            for item in sessions.list_objects(session.id, object_type="ThermalZone")["items"]
            if item["name"] == "UI history limit"
        )
        for value in ("x" * 1000, "y" * 1000):
            sessions.apply_command(session.id, {
                "type": "set_field",
                "handle": row["handle"],
                "field_id": name_field["id"],
                "value": value,
            })

        self.assertEqual(len(session.undo_stack), 1)
        self.assertLessEqual(
            sum(map(len, session.undo_stack + session.redo_stack)),
            sessions._max_history_bytes,
        )
        sessions.history(session.id, "undo")
        restored = sessions.read_object(session.id, row["handle"])
        self.assertEqual(restored["values"][name_field["id"]], "x" * 1000)
        self.assertFalse(session.undo_stack)

    def test_schedule_day_commands_insert_update_remove_and_reject_duplicates(self):
        import openstudio

        model = openstudio.model.Model()
        day = openstudio.model.ScheduleDay(model)
        day.setName("Schedule command test")
        self.assertTrue(day.addValue(openstudio.Time(0, 6), 0.2))
        self.assertTrue(day.addValue(openstudio.Time(0, 12), 0.8))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "schedule.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())
        app = create_app(sessions)
        item = sessions.list_objects(
            session.id, object_type="Schedule:Day"
        )["items"][0]
        schema = get_object_type("Schedule:Day")
        hour = next(field for field in schema["extensible_group"] if field["name"] == "Hour")
        value = next(
            field
            for field in schema["extensible_group"]
            if field["name"] == "Value Until Time"
        )

        def command(payload):
            return wsgi_request(
                app,
                "POST",
                f"/api/models/{session.id}/commands",
                json.dumps(payload).encode(),
            )

        result, body = command({
            "type": "add_schedule_day_value",
            "handle": item["handle"],
            "hour": 18,
            "minute": 0,
            "value": 0.5,
        })
        self.assertTrue(result["status"].startswith("200"), body)
        self.assertTrue(json.loads(body)["can_undo"])
        row = sessions.read_object(session.id, item["handle"])
        self.assertEqual(
            [int(group[hour["id"]]) for group in row["extensible_groups"]],
            [6, 12, 18, 24],
        )

        result, body = command({
            "type": "update_schedule_day_value",
            "handle": item["handle"],
            "group_index": 2,
            "hour": 20,
            "minute": 0,
            "value": 0.6,
        })
        self.assertTrue(result["status"].startswith("200"), body)
        row = sessions.read_object(session.id, item["handle"])
        self.assertEqual(
            [int(group[hour["id"]]) for group in row["extensible_groups"]],
            [6, 12, 20, 24],
        )
        self.assertEqual(row["extensible_groups"][2][value["id"]], "0.6")

        result, body = command({
            "type": "remove_schedule_day_value",
            "handle": item["handle"],
            "group_index": 2,
        })
        self.assertTrue(result["status"].startswith("200"), body)
        row = sessions.read_object(session.id, item["handle"])
        self.assertEqual(
            [int(group[hour["id"]]) for group in row["extensible_groups"]],
            [6, 12, 24],
        )

        revision = session.revision
        result, body = command({
            "type": "add_schedule_day_value",
            "handle": item["handle"],
            "hour": 6,
            "minute": 0,
            "value": 0.9,
        })
        self.assertTrue(result["status"].startswith("400"), body)
        self.assertEqual(session.revision, revision)
        self.assertEqual(
            [
                int(group[hour["id"]])
                for group in sessions.read_object(
                    session.id, item["handle"]
                )["extensible_groups"]
            ],
            [6, 12, 24],
        )

    def test_schedule_day_values_obey_parent_type_limits(self):
        import openstudio

        model = openstudio.model.Model()
        ruleset = openstudio.model.ScheduleRuleset(model)
        limits = openstudio.model.ScheduleTypeLimits(model)
        self.assertTrue(limits.setLowerLimitValue(0))
        self.assertTrue(limits.setUpperLimitValue(1))
        self.assertTrue(ruleset.setScheduleTypeLimits(limits))
        day = ruleset.defaultDaySchedule()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bounded-schedule.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())
        app = create_app(sessions)
        endpoint = f"/api/models/{session.id}/commands"

        def add_value(value):
            return wsgi_request(
                app,
                "POST",
                endpoint,
                json.dumps({
                    "type": "add_schedule_day_value",
                    "handle": str(day.handle()),
                    "hour": 18,
                    "minute": 0,
                    "value": value,
                }).encode(),
            )

        invalid, body = add_value(1.1)
        self.assertTrue(invalid["status"].startswith("400"), body)
        self.assertEqual(sessions.get(session.id).revision, 0)
        accepted, body = add_value(0.8)
        self.assertTrue(accepted["status"].startswith("200"), body)
        self.assertEqual(sessions.get(session.id).revision, 1)

    def test_object_list_api_supports_search_and_offsets(self):
        import openstudio

        model = openstudio.model.Model()
        for name in ("Paging zone A", "Paging zone B", "Paging zone C"):
            zone = openstudio.model.ThermalZone(model)
            zone.setName(name)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "paged.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            session = sessions.create(path.read_bytes())
        app = create_app(sessions)

        result, body = wsgi_request(
            app,
            "GET",
            f"/api/models/{session.id}/objects?type=ThermalZone&limit=1&offset=1",
        )
        self.assertTrue(result["status"].startswith("200"))
        page = json.loads(body)
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["offset"], 1)
        self.assertEqual(page["next_offset"], 2)
        self.assertEqual([item["name"] for item in page["items"]], ["Paging zone B"])

        result, body = wsgi_request(
            app,
            "GET",
            f"/api/models/{session.id}/objects?type=ThermalZone&search=zone%20c&limit=1",
        )
        self.assertTrue(result["status"].startswith("200"))
        search_results = json.loads(body)
        self.assertEqual(search_results["total"], 1)
        self.assertIsNone(search_results["next_offset"])
        self.assertEqual(search_results["items"][0]["name"], "Paging zone C")

    def test_startup_model_opens_a_fresh_session_from_disk(self):
        import openstudio

        model = openstudio.model.Model()
        openstudio.model.ThermalZone(model).setName("Startup zone")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "startup.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            sessions = ModelSessions()
            app = create_app(sessions, startup_model=path)
            result, body = wsgi_request(app, "GET", "/api/ui/startup-model")
            self.assertEqual(json.loads(body), {"available": True, "filename": "startup.osm"})
            first_status, first = wsgi_request(app, "POST", "/api/ui/startup-model")
            openstudio.model.ThermalZone(model).setName("Zone added on disk")
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            second_status, second = wsgi_request(app, "POST", "/api/ui/startup-model")
            path.unlink()
            missing_status, _ = wsgi_request(app, "POST", "/api/ui/startup-model")
        self.assertTrue(first_status["status"].startswith("201"), first)
        self.assertTrue(second_status["status"].startswith("201"), second)
        first, second = json.loads(first), json.loads(second)
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertEqual(first["filename"], "startup.osm")

        def zones(session_id):
            items = sessions.list_objects(session_id, object_type="ThermalZone")["items"]
            return {item["name"] for item in items}

        self.assertEqual(zones(first["session_id"]), {"Startup zone"})
        self.assertEqual(
            zones(second["session_id"]), {"Startup zone", "Zone added on disk"},
            "each new session re-reads the file",
        )
        self.assertTrue(missing_status["status"].startswith("400"))

        plain = create_app(ModelSessions())
        _, body = wsgi_request(plain, "GET", "/api/ui/startup-model")
        self.assertEqual(json.loads(body), {"available": False, "filename": None})
        result, _ = wsgi_request(plain, "POST", "/api/ui/startup-model")
        self.assertTrue(result["status"].startswith("400"))

    def test_startup_model_flag_is_loopback_only(self):
        from btap.ui.server import main

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "startup.osm"
            path.write_text("", encoding="utf-8")
            with patch.dict(os.environ, {
                "BTAP_UI_API_TOKEN": "x" * 32,
                "BTAP_UI_ALLOW_REMOTE": "1",
                "BTAP_UI_TLS_TERMINATED": "1",
                "BTAP_UI_MAX_SESSIONS": "1",
            }):
                with redirect_stderr(StringIO()) as stderr:
                    with self.assertRaises(SystemExit):
                        main(["--host", "0.0.0.0", "--model", str(path)])
            self.assertIn("--model is a local development option", stderr.getvalue())
            with redirect_stderr(StringIO()) as stderr:
                with self.assertRaises(SystemExit):
                    main(["--model", str(Path(directory) / "missing.osm")])
            self.assertIn("is not a file", stderr.getvalue())

    def test_http_upload_object_read_command_and_download(self):
        import openstudio

        model = openstudio.model.Model()
        zone = openstudio.model.ThermalZone(model)
        zone.setName("HTTP test zone")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.osm"
            self.assertTrue(model.save(openstudio.path(str(path)), True))
            app = create_app(ModelSessions())
            result, body = wsgi_request(
                app, "POST", "/api/models", path.read_bytes(), "application/octet-stream"
            )
        self.assertTrue(result["status"].startswith("201"))
        session_id = json.loads(body)["session_id"]
        result, body = wsgi_request(
            app, "GET", f"/api/models/{session_id}/objects?type=ThermalZone"
        )
        target = next(item for item in json.loads(body)["items"] if item["name"] == "HTTP test zone")
        field = next(
            item
            for item in get_object_type("ThermalZone")["fields"]
            if item["name"] == "Multiplier"
        )
        result, body = wsgi_request(
            app,
            "POST",
            f"/api/models/{session_id}/commands",
            json.dumps({
                "type": "set_field",
                "handle": target["handle"],
                "field_id": field["id"],
                "value": 3,
            }).encode(),
        )
        self.assertTrue(result["status"].startswith("200"))
        result, body = wsgi_request(
            app, "GET", f"/api/models/{session_id}/objects/{target['handle']}"
        )
        self.assertEqual(json.loads(body)["values"][field["id"]], "3")
        result, body = wsgi_request(app, "GET", f"/api/models/{session_id}/download")
        self.assertTrue(result["status"].startswith("200"))
        self.assertIn(b"OS:ThermalZone", body)


def _material_osm(name="UI hosted material"):
    import openstudio

    model = openstudio.model.Model()
    material = openstudio.model.StandardOpaqueMaterial(model)
    material.setName(name)
    material.setThickness(0.1)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "hosted.osm"
        if not model.save(openstudio.path(str(path)), True):
            raise RuntimeError("could not save the test model")
        return path.read_bytes(), str(material.handle())


_PROXY_ENV = {"BTAP_UI_AUTH_MODE": "proxy", "BTAP_UI_API_TOKEN": "p" * 32}


def _as_user(email=None, proxy_token="p" * 32):
    headers = {}
    if proxy_token is not None:
        headers["HTTP_X_BTAP_PROXY_TOKEN"] = proxy_token
    if email is not None:
        headers["HTTP_X_FORWARDED_EMAIL"] = email
    return headers


class TestHostedOperations(unittest.TestCase):
    def test_proxy_mode_admits_only_proxied_signed_in_requests(self):
        app = create_app(ModelSessions())
        with patch.dict(os.environ, _PROXY_ENV):
            direct, _ = wsgi_request(app, "GET", "/api/catalog")
            anonymous, body = wsgi_request(
                app, "GET", "/api/catalog", headers=_as_user()
            )
            forged, _ = wsgi_request(
                app, "GET", "/api/catalog",
                headers=_as_user("alice@example.com", proxy_token="q" * 32),
            )
            signed_in, _ = wsgi_request(
                app, "GET", "/api/catalog", headers=_as_user("alice@example.com")
            )
        self.assertTrue(direct["status"].startswith("401"))
        self.assertNotIn("WWW-Authenticate", direct["headers"])
        self.assertTrue(anonymous["status"].startswith("401"))
        self.assertIn("Sign-in", json.loads(body)["error"])
        self.assertTrue(forged["status"].startswith("401"))
        self.assertTrue(signed_in["status"].startswith("200"))

    def test_token_mode_challenge_advertises_bearer(self):
        app = create_app(ModelSessions())
        with patch.dict(os.environ, {"BTAP_UI_API_TOKEN": "t" * 32}):
            result, _ = wsgi_request(app, "GET", "/api/catalog")
        self.assertTrue(result["status"].startswith("401"))
        self.assertTrue(result["headers"]["WWW-Authenticate"].startswith("Bearer"))

    def test_ready_metrics_request_id_and_structured_log(self):
        app = create_app(ModelSessions())
        result, body = wsgi_request(app, "GET", "/ready")
        self.assertTrue(result["status"].startswith("200"), body)
        ready = json.loads(body)
        self.assertEqual(ready["status"], "ready")
        self.assertFalse(ready["persistent_sessions"])

        stderr = StringIO()
        with patch.dict(os.environ, {"BTAP_UI_LOG_FORMAT": "json"}), redirect_stderr(stderr):
            echoed, _ = wsgi_request(
                app, "GET", "/api/catalog?search=secret",
                headers={"HTTP_X_REQUEST_ID": "trace-123"},
            )
            replaced, _ = wsgi_request(
                app, "GET", "/health", headers={"HTTP_X_REQUEST_ID": "bad id\n"}
            )
        self.assertEqual(echoed["headers"]["X-Request-Id"], "trace-123")
        self.assertRegex(replaced["headers"]["X-Request-Id"], r"^[0-9a-f]{32}$")
        records = [json.loads(line) for line in stderr.getvalue().splitlines()]
        self.assertEqual(
            [(item["request_id"], item["path"], item["status"]) for item in records],
            [("trace-123", "/api/catalog", 200),
             (replaced["headers"]["X-Request-Id"], "/health", 200)],
        )
        self.assertNotIn("secret", stderr.getvalue())

        result, body = wsgi_request(app, "GET", "/metrics")
        self.assertTrue(result["status"].startswith("200"))
        text = body.decode("utf-8")
        self.assertIn("btap_ui_sessions 0", text)
        self.assertIn('btap_ui_requests_total{method="GET",status="2xx"} 3', text)
        with patch.dict(os.environ, {"BTAP_UI_API_TOKEN": "t" * 32}):
            denied, _ = wsgi_request(app, "GET", "/metrics")
            allowed, _ = wsgi_request(
                app, "GET", "/metrics",
                headers={"HTTP_AUTHORIZATION": "Bearer " + "t" * 32},
            )
        self.assertTrue(denied["status"].startswith("401"))
        self.assertTrue(allowed["status"].startswith("200"))

    def test_readiness_fails_when_session_state_is_not_writable(self):
        with tempfile.TemporaryDirectory() as directory:
            sessions = ModelSessions(state_dir=directory)
            with patch.object(Path, "write_bytes", side_effect=PermissionError(13, "denied")):
                result, body = wsgi_request(create_app(sessions), "GET", "/ready")
        self.assertTrue(result["status"].startswith("503"), body)
        self.assertIn("not writable", json.loads(body)["checks"]["state_dir"])

    def test_server_startup_refuses_unsafe_hosted_and_desktop_configurations(self):
        from btap.ui.server import main

        cases = [
            ({"BTAP_UI_AUTH_MODE": "oidc"}, []),
            ({"BTAP_UI_AUTH_MODE": "proxy", "BTAP_UI_API_TOKEN": "short"}, []),
            ({"BTAP_UI_AUTH_MODE": "proxy", "BTAP_UI_API_TOKEN": "p" * 32},
             ["--desktop"]),
            ({}, ["--desktop", "--host", "0.0.0.0"]),
        ]
        for environment, argv in cases:
            with self.subTest(environment=environment, argv=argv):
                with patch.dict(os.environ, environment), redirect_stderr(StringIO()):
                    with self.assertRaises(SystemExit):
                        main(argv)

    def test_idle_browser_connections_do_not_stall_the_preview(self):
        # Browsers pre-open spare connections; the page's module scripts must
        # still load while those sockets sit idle within the handler timeout.
        from contextlib import ExitStack
        from socket import create_connection
        from time import monotonic
        from urllib.request import urlopen

        from btap.ui.server import _make_preview_server

        server = _make_preview_server("127.0.0.1", 0, create_app(ModelSessions()))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with ExitStack() as idle:
                for _ in range(4):
                    idle.enter_context(create_connection(("127.0.0.1", server.server_port), timeout=2))
                started = monotonic()
                for path in ("/health", "/static/app.js", "/static/hvac-diagrams.js"):
                    with urlopen(f"{base}{path}", timeout=2) as response:
                        self.assertEqual(response.status, 200)
                self.assertLess(monotonic() - started, 2)
        finally:
            stop_test_server(server, worker)

    def test_desktop_sidecar_reports_ready_requires_its_token_and_exits_with_parent(self):
        import subprocess
        import sys
        import urllib.error
        import urllib.request

        root = Path(__file__).resolve().parents[2]
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("BTAP_UI_")
        }
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, [str(root / "src"), env.get("PYTHONPATH")])
        )
        process = subprocess.Popen(
            [sys.executable, "-m", "btap.ui.server", "--desktop"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        self.addCleanup(lambda: process.poll() is None and process.kill())
        ready = json.loads(process.stdout.readline())
        self.assertEqual(ready["event"], "ready")
        base = f"http://127.0.0.1:{ready['port']}"
        self.assertEqual(ready["url"], f"{base}/#token={ready['token']}")
        self.assertGreaterEqual(len(ready["token"]), 32)

        with urllib.request.urlopen(f"{base}/health", timeout=10) as response:
            self.assertEqual(json.load(response), {"status": "ok"})
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"{base}/api/ui/spec-schema", timeout=10)
        self.assertEqual(refused.exception.code, 401)
        request = urllib.request.Request(
            f"{base}/api/ui/spec-schema",
            headers={"Authorization": f"Bearer {ready['token']}"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            self.assertEqual(response.status, 200)

        process.stdin.close()
        self.assertEqual(process.wait(timeout=15), 0)


@needs_sdk
class TestHostedSessions(unittest.TestCase):
    def test_loading_a_model_replaces_the_callers_own_session_at_the_limit(self):
        osm, _ = _material_osm()
        app = create_app(ModelSessions(max_sessions=2))
        with patch.dict(os.environ, _PROXY_ENV):
            def load(user, replaces=None, body=osm):
                query = f"?replaces={replaces}" if replaces else ""
                response, payload = wsgi_request(
                    app, "POST", f"/api/models{query}", body, "application/octet-stream",
                    headers=_as_user(user),
                )
                return response["status"][:3], json.loads(payload)

            status, alice = load("alice@example.com")
            self.assertEqual(status, "201")
            self.assertIsNone(alice["replaced"])
            status, bob = load("bob@example.com")
            self.assertEqual(status, "201")
            # Full: a plain load, or one naming another user's session, is refused.
            for replaces in (None, bob["session_id"]):
                with self.subTest(replaces=replaces):
                    status, refused = load("alice@example.com", replaces)
                    self.assertEqual(status, "400")
                    self.assertIn("session limit reached", refused["error"])
            # A load that cannot be read leaves the session it would replace.
            status, _ = load("alice@example.com", alice["session_id"], b"not a model")
            self.assertEqual(status, "400")
            # Replacing one's own session fits, and frees it.
            status, replaced = load("alice@example.com", alice["session_id"])
            self.assertEqual(status, "201", replaced)
            self.assertEqual(replaced["replaced"], alice["session_id"])
            old, _ = wsgi_request(
                app, "GET", f"/api/models/{alice['session_id']}",
                headers=_as_user("alice@example.com"),
            )
            self.assertTrue(old["status"].startswith("400"))
            other, _ = wsgi_request(
                app, "GET", f"/api/models/{bob['session_id']}",
                headers=_as_user("bob@example.com"),
            )
            self.assertTrue(other["status"].startswith("200"))

    def test_sessions_are_isolated_by_signed_in_user(self):
        osm, handle = _material_osm()
        sessions = ModelSessions(max_sessions=4, max_sessions_per_owner=1)
        app = create_app(sessions)
        with patch.dict(os.environ, _PROXY_ENV):
            created, body = wsgi_request(
                app, "POST", "/api/models", osm, "application/octet-stream",
                headers=_as_user("Alice@Example.com"),
            )
            self.assertTrue(created["status"].startswith("201"), body)
            session_id = json.loads(body)["session_id"]
            own, body = wsgi_request(
                app, "GET", f"/api/models/{session_id}",
                headers=_as_user("alice@example.com"),
            )
            self.assertTrue(own["status"].startswith("200"), body)
            self.assertEqual(json.loads(body)["revision"], 0)

            for method, path in (
                ("GET", f"/api/models/{session_id}"),
                ("GET", f"/api/models/{session_id}/objects/{handle}"),
                ("GET", f"/api/models/{session_id}/download"),
                ("DELETE", f"/api/models/{session_id}"),
            ):
                with self.subTest(method=method, path=path):
                    other, body = wsgi_request(
                        app, method, path, headers=_as_user("bob@example.com")
                    )
                    self.assertTrue(other["status"].startswith("400"), body)
                    self.assertIn("Unknown or expired", json.loads(body)["error"])
            call = {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {
                    "name": "read_model_object",
                    "arguments": {"session_id": session_id, "handle": handle},
                },
            }
            result, body = wsgi_request(
                app, "POST", "/mcp", json.dumps(call).encode(),
                headers=_as_user("bob@example.com"),
            )
            self.assertTrue(json.loads(body)["result"]["isError"], body)

            second, body = wsgi_request(
                app, "POST", "/api/models", osm, "application/octet-stream",
                headers=_as_user("alice@example.com"),
            )
            self.assertTrue(second["status"].startswith("400"), body)
            self.assertIn("per user", json.loads(body)["error"])
        self.assertEqual(sessions.get(session_id).owner, "alice@example.com")

    def test_persistent_sessions_resume_after_restart_and_expire(self):
        osm, handle = _material_osm()
        thickness = next(
            field["id"] for field in get_object_type("Material")["fields"]
            if field["name"] == "Thickness"
        )
        with tempfile.TemporaryDirectory() as directory:
            first = ModelSessions(state_dir=directory)
            session = first.create(osm, owner="alice@example.com")
            first.apply_command(session.id, {
                "type": "set_field", "handle": handle,
                "field_id": thickness, "value": 0.25,
            })
            stored = Path(directory) / session.id
            self.assertEqual(stored.stat().st_mode & 0o777, 0o700)

            restarted = ModelSessions(state_dir=directory)
            resumed = restarted.get(session.id)
            self.assertEqual(resumed.revision, 1)
            self.assertEqual(resumed.owner, "alice@example.com")
            self.assertEqual(resumed.audit.entries, session.audit.entries)
            self.assertFalse(resumed.undo_stack)
            values = restarted.read_object(session.id, handle)["values"]
            self.assertAlmostEqual(float(values[thickness]), 0.25)

            meta_path = stored / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["last_access"] -= 7200
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            expired = ModelSessions(state_dir=directory, ttl_seconds=3600)
            with self.assertRaises(ValueError):
                expired.get(session.id)
            self.assertFalse(stored.exists())

    def test_unsaved_change_is_rolled_back_and_deletion_removes_state(self):
        osm, handle = _material_osm()
        thickness = next(
            field["id"] for field in get_object_type("Material")["fields"]
            if field["name"] == "Thickness"
        )
        with tempfile.TemporaryDirectory() as directory:
            sessions = ModelSessions(state_dir=directory)
            session = sessions.create(osm)
            audit = list(session.audit.entries)
            with patch.object(sessions, "_persist", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    sessions.apply_command(session.id, {
                        "type": "set_field", "handle": handle,
                        "field_id": thickness, "value": 0.25,
                    })
            current = sessions.get(session.id)
            self.assertEqual(current.revision, 0)
            self.assertEqual(current.audit.entries, audit)
            self.assertFalse(current.undo_stack)
            values = sessions.read_object(session.id, handle)["values"]
            self.assertAlmostEqual(float(values[thickness]), 0.1)

            sessions.delete(session.id)
            self.assertEqual(list(Path(directory).iterdir()), [])


@needs_sdk
class TestHvacIconsAndDrawnCounts(unittest.TestCase):
    def test_every_hvac_type_has_the_icon_the_diagrams_draw(self):
        import gzip

        from btap.ui_hvac import HVACAuthoring

        app = create_app(ModelSessions(), hvac_authoring=HVACAuthoring())
        result, body = wsgi_request(
            app, "GET", "/api/hvac/icons", headers={"HTTP_ACCEPT_ENCODING": "gzip"}
        )
        self.assertEqual(result["headers"]["Content-Encoding"], "gzip")
        icons = json.loads(gzip.decompress(body))["icons"]
        hvac_types = {
            name for name, entry in get_catalog()["objects"].items()
            if entry["group"] == "OpenStudio HVAC"
        }
        self.assertEqual(hvac_types - set(icons), set(), "run scripts/build_hvac_icons.py")
        self.assertTrue(icons["AirLoopHVAC:ZoneMixer"].startswith("data:image/png;base64,"))
        self.assertTrue(icons["SetpointManager:Scheduled"].startswith("data:image/svg+xml;base64,"))

        _, body = wsgi_request(create_app(ModelSessions()), "GET", "/api/hvac/icons")
        self.assertEqual(json.loads(body), {"icons": {}})

    def test_object_listing_counts_what_the_hvac_diagrams_draw(self):
        import openstudio

        model = openstudio.model.Model()
        air_loop = openstudio.model.AirLoopHVAC(model)
        fan = openstudio.model.FanConstantVolume(model, model.alwaysOnDiscreteSchedule())
        self.assertTrue(fan.addToNode(air_loop.supplyOutletNode()))
        openstudio.model.FanConstantVolume(model, model.alwaysOnDiscreteSchedule())
        zone = openstudio.model.ThermalZone(model)
        coil = openstudio.model.CoilHeatingWaterBaseboard(model)
        baseboard = openstudio.model.ZoneHVACBaseboardConvectiveWater(
            model, model.alwaysOnDiscreteSchedule(), coil
        )
        self.assertTrue(baseboard.addToThermalZone(zone))
        manager = openstudio.model.SetpointManagerMixedAir(model)
        self.assertTrue(manager.addToNode(air_loop.supplyOutletNode()))

        sessions = ModelSessions()
        session = sessions.create(str(model).encode("utf-8"))
        result = sessions.list_objects(session.id, limit=1)
        drawn, counts = result["hvac_drawn_counts"], result["type_counts"]
        self.assertEqual((counts["Fan:ConstantVolume"], drawn["Fan:ConstantVolume"]), (2, 1))
        self.assertEqual(drawn["AirLoopHVAC"], 1)
        self.assertEqual(drawn["ZoneHVAC:Baseboard:Convective:Water"], 1)
        self.assertEqual(drawn["Coil:Heating:Water:Baseboard"], 1, "a baseboard's own coil")
        self.assertEqual(drawn["SetpointManager:MixedAir"], 1, "drawn on its node")
