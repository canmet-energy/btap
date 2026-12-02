import importlib.util
import json
import shutil
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from btap.modeling.hvac import sizing_verified

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "simulate_all_systems.py"
spec = importlib.util.spec_from_file_location("sizing_receipt_sweep", SCRIPT)
sweep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sweep)


class TestSizingVerifiedFingerprints(unittest.TestCase):
    def test_python_ast_fingerprint_ignores_comments_and_formatting(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "module.py"
            path.write_text('"""module docs"""\ndef value(x):\n    return x + 1\n',
                            encoding="utf-8")
            baseline = sizing_verified.python_ast_digest(path)
            path.write_text(
                '"""module docs"""\n\n# comment\ndef value( x ) : return x+1\n',
                encoding="utf-8")
            self.assertEqual(baseline, sizing_verified.python_ast_digest(path))
            path.write_text('"""changed docs"""\ndef value(x):\n    return x + 1\n',
                            encoding="utf-8")
            self.assertNotEqual(baseline, sizing_verified.python_ast_digest(path))
            path.write_text('"""module docs"""\ndef value(x):\n    return x + 2\n',
                            encoding="utf-8")
            self.assertNotEqual(baseline, sizing_verified.python_ast_digest(path))

    def test_catalogue_fingerprint_ignores_only_comment_fields(self):
        document = json.loads(
            (sizing_verified._PACKAGE / "modeling" / "hvac" / "data" /
             "systems.json").read_text(encoding="utf-8"))
        baseline = sizing_verified.catalogue_digest(document)
        document["comment"] = "description changed"
        document["alias_config_comment"] = "description changed"
        document["systems"][0]["comment"] = "description changed"
        self.assertEqual(baseline, sizing_verified.catalogue_digest(document))

        for field, value in (("id", "different-id"), ("aliases", ["different-alias"]),
                             ("family", "different-family")):
            changed = json.loads(json.dumps(document))
            changed["systems"][0][field] = value
            with self.subTest(field=field):
                self.assertNotEqual(baseline, sizing_verified.catalogue_digest(changed))

    def test_catalogue_array_order_remains_significant(self):
        document = json.loads(
            (sizing_verified._PACKAGE / "modeling" / "hvac" / "data" /
             "systems.json").read_text(encoding="utf-8"))
        baseline = sizing_verified.catalogue_digest(document)
        document["systems"].reverse()
        self.assertNotEqual(baseline, sizing_verified.catalogue_digest(document))

    def test_shared_data_digest_excludes_catalogue_but_includes_curves(self):
        package = sizing_verified._PACKAGE
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "btap"
            shutil.copytree(package, copy, ignore=shutil.ignore_patterns("__pycache__"))
            before = sizing_verified.shared_row_data_digest(copy)
            catalogue = copy / "modeling" / "hvac" / "data" / "systems.json"
            document = json.loads(catalogue.read_text(encoding="utf-8"))
            document["systems"][0]["family"] += "-changed"
            catalogue.write_text(json.dumps(document), encoding="utf-8")
            self.assertEqual(before, sizing_verified.shared_row_data_digest(copy))
            curves = copy / "modeling" / "hvac" / "data" / "curves.json"
            curves.write_bytes(curves.read_bytes() + b"\n")
            self.assertNotEqual(before, sizing_verified.shared_row_data_digest(copy))

    def test_row_receipts_follow_transitive_composite_inputs(self):
        catalogue = {
            "systems": [
                {"id": "base", "family": "psz", "comment": "authored text"},
                {"id": "composite", "family": "composite",
                 "parts": [{"id": "base", "config": {"cooling": "DX"}}]},
                {"id": "unrelated", "family": "baseboards"},
            ],
        }
        shared = {"shared_data_sha256": "shared"}
        original = {
            name: sweep.input_receipt(name, catalogue, shared)
            for name in ("base", "composite", "unrelated")
        }

        documented = json.loads(json.dumps(catalogue))
        documented["systems"][0]["comment"] = "reworded"
        self.assertEqual(original["base"],
                         sweep.input_receipt("base", documented, shared))

        changed = json.loads(json.dumps(catalogue))
        changed["systems"][0]["family"] = "different"
        self.assertNotEqual(original["base"],
                            sweep.input_receipt("base", changed, shared))
        self.assertNotEqual(original["composite"],
                            sweep.input_receipt("composite", changed, shared))
        self.assertEqual(original["unrelated"],
                         sweep.input_receipt("unrelated", changed, shared))

    def test_shared_data_changes_invalidate_every_row_receipt(self):
        catalogue = {"systems": [{"id": "one"}, {"id": "two"}]}
        before = {
            name: sweep.input_receipt(name, catalogue, {"shared": "a"})
            for name in ("one", "two")
        }
        for name in ("one", "two"):
            self.assertNotEqual(
                before[name],
                sweep.input_receipt(name, catalogue, {"shared": "b"}))

    def test_receipts_select_only_the_last_normalized_build_key_override(self):
        catalogue = {"systems": [
            {"id": "base", "family": "baseboards", "legacy_name": "Base",
             "aliases": ["alias one", "alias two"]},
            {"id": "composite", "family": "composite", "parts": [{"id": "base"}]},
            {"id": "unrelated", "family": "baseboards"},
        ], "alias_config": {
            " BASE ": {"baseboard_type": "ignored"},
            "base": {"baseboard_type": "Electric"},
            "alias one": {"baseboard_type": "Hot Water"},
            "alias two": {"baseboard_type": "Electric"},
        }}
        names = ("base", "composite", "unrelated", "alias one", "alias two")
        before = {name: sweep.input_receipt(name, catalogue, {}) for name in names}
        self.assertEqual(before["base"], sweep.input_receipt("  BaSe  ", catalogue, {}))
        self.assertNotEqual(before["alias one"], before["alias two"])
        changed = deepcopy(catalogue)
        changed["alias_config"][" BASE "]["baseboard_type"] = "first does not win"
        changed["alias_config"]["unused alias"] = {"parts": [{"id": "missing"}]}
        changed["alias_config_comment"] = "documentation"
        for name in names:
            self.assertEqual(before[name], sweep.input_receipt(name, changed, {}))
        changed["alias_config"]["base"]["baseboard_type"] = "Hot Water"
        for name in names:
            with self.subTest(name=name):
                receipt = sweep.input_receipt(name, changed, {})
                if name in ("base", "composite"):
                    self.assertNotEqual(before[name], receipt)
                else:
                    self.assertEqual(before[name], receipt)
        changed = deepcopy(catalogue)
        changed["systems"][1]["parts"] = [{"id": "alias one"}, {"id": "alias two"}]
        both = sweep.input_receipt("composite", changed, {})
        self.assertEqual(["composite", "base"], both["catalogue_dependencies"])
        for name in ("alias one", "alias two"):
            altered = deepcopy(changed)
            altered["alias_config"][name]["baseboard_type"] = "changed"
            with self.subTest(alias=name):
                self.assertNotEqual(both, sweep.input_receipt("composite", altered, {}))

    def test_receipts_follow_only_effective_replacement_descendants(self):
        catalogue = {"systems": [
            {"id": "root", "family": "composite", "parts": [{"id": "nested"}]},
            {"id": "nested", "family": "composite", "parts": [{"id": "removed"}]},
            {"id": "replacement", "family": "composite", "parts": [{"id": "leaf"}]},
            {"id": "leaf", "family": "baseboards", "baseboard_type": "Electric"},
            {"id": "removed", "family": "baseboards", "baseboard_type": "Electric"},
        ], "alias_config": {"nested": {"parts": [{"id": "replacement"}]}}}
        before = sweep.input_receipt("root", catalogue, {})
        self.assertEqual(["root", "nested", "replacement", "leaf"],
                         before["catalogue_dependencies"])
        changed = deepcopy(catalogue)
        changed["systems"][-1]["baseboard_type"] = "Hot Water"
        self.assertEqual(before, sweep.input_receipt("root", changed, {}))
        changed["systems"][-2]["baseboard_type"] = "Hot Water"
        self.assertNotEqual(before, sweep.input_receipt("root", changed, {}))
        for target, message in (("missing", "missing part"), ("root", "composite cycle")):
            changed = deepcopy(catalogue)
            changed["alias_config"]["nested"]["parts"] = [{"id": target}]
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, message):
                sweep.input_receipt("root", changed, {})

    def test_part_config_cannot_recursively_replace_identity_or_parts(self):
        catalogue = {"systems": [
            {"id": "root", "family": "composite", "parts": [{
                "id": "nested", "config": {"parts": [{"id": "missing"}]}}]},
            {"id": "nested", "family": "composite", "parts": [{"id": "leaf"}]},
            {"id": "leaf", "family": "baseboards"},
        ], "alias_config": {"nested": {"parts": [{"id": "leaf"}]}}}
        for config in ({"parts": [{"id": "missing"}]}, {"family": "baseboards"}):
            catalogue["systems"][0]["parts"][0]["config"] = config
            with self.subTest(config=config), self.assertRaisesRegex(
                    ValueError, "cannot be overridden per call"):
                sweep.input_receipt("root", catalogue, {})
        catalogue["systems"][0]["parts"][0]["config"] = {"needs_zone_erv": True}
        receipt = sweep.input_receipt("root", catalogue, {})
        self.assertEqual(["root", "nested", "leaf"], receipt["catalogue_dependencies"])
        # A resolve-time family override wins before caller config routing:
        # a now-plain part does not recursively build its old composite parts.
        catalogue["alias_config"]["nested"]["family"] = "baseboards"
        receipt = sweep.input_receipt("root", catalogue, {})
        self.assertEqual(["root", "nested"], receipt["catalogue_dependencies"])

    def test_status_validator_requires_versioned_row_receipts(self):
        catalogue = {"systems": [{"id": "system"}]}
        shared = {"shared": "a"}
        receipt = sweep.input_receipt("system", catalogue, shared)
        payload = {
            "produced_by": {
                "schema_version": 3,
                "mode": sweep.SIZING_MODE,
            },
            "systems": [{
                "id": "system", "legacy_name": "System", "status": "build_error",
                "seconds": 0.1, "detail": "build failed", "input_receipt": receipt,
            }],
        }
        rows, _mode = sweep.validate_status_payload(payload)
        self.assertEqual(payload["systems"], rows)
        payload["systems"][0]["input_receipt"]["catalogue_row_sha256"] = "invalid"
        with self.assertRaisesRegex(ValueError, "catalogue_row_sha256"):
            sweep.validate_status_payload(payload)
        payload["systems"][0]["input_receipt"] = sweep.input_receipt(
            "system", catalogue, shared)
        payload["systems"][0]["input_receipt"]["catalogue_dependencies"] = ["other"]
        with self.assertRaisesRegex(ValueError, "sha256 does not match"):
            sweep.validate_status_payload(payload)


if __name__ == "__main__":
    unittest.main()
