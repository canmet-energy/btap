import importlib.util
import json
import shutil
import tempfile
import unittest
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
