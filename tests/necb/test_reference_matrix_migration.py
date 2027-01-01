"""The D-58 golden's one-time rename is a pure relabelling (HVAC taxonomy).

D-79 forbids regenerating the D-58 reference-selection golden from Python. The
HVAC rename therefore edited it BY HAND, in its identity paths only, through
the committed legacy -> id bijection. This holds the edit to what it claims
(Astra, taxonomy review finding 4):

- inverse-mapping the committed golden reproduces the PRE-rename file
  byte-for-byte, so no assignment, count, energy type, block or ruling moved;
- every identity value in it is a catalogue id;
- and no catalogue row's CONFIGURATION changed in the rename — only names.

D-113 later RETIRED eight duplicate rows (the NECB System 4 '-necbs4' twins).
`system_retirements.json` keeps each verbatim with its positions, so these
proofs first rebuild the pre-retirement catalogue and golden — byte-checked
against the hashes recorded when they were retired — and then run unchanged.

Later decisions may change a golden VALUE (D-115: `energy_type` on the unheated
rows). Each such edit is recorded in `golden_readjudications.json` and reversed
here before the proofs run, so they still reproduce their recorded bytes and
any unrecorded change still fails them. Later catalogue-row edits are likewise
recorded and reversed: comments in `catalogue_comment_edits.json`, and aliases,
sizing selectors or an exchanger moved onto a named profile (#227) in
`catalogue_post_retirement_edits.json`.
"""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MIGRATION = json.loads((FIXTURES / "system_id_migration.json").read_text(encoding="utf-8"))
MAPPING = MIGRATION["mapping"]
RETIREMENTS = json.loads((FIXTURES / "system_retirements.json").read_text(encoding="utf-8"))
READJUDICATIONS = json.loads(
    (FIXTURES / "golden_readjudications.json").read_text(encoding="utf-8"))["edits"]
COMMENT_EDITS = json.loads(
    (FIXTURES / "catalogue_comment_edits.json").read_text(encoding="utf-8"))["edits"]
CATALOGUE_EDITS = json.loads(
    (FIXTURES / "catalogue_post_retirement_edits.json").read_text(encoding="utf-8"))["edits"]
#: Rows added AFTER the rename and the retirement; neither proof's "before"
#: file contained them.
ADDED = {a["id"] for a in json.loads(
    (FIXTURES / "system_additions.json").read_text(encoding="utf-8"))["added"]}
SYSTEMS = Path(__file__).resolve().parents[2] / "src/btap/modeling/hvac/data/systems.json"
INVERSE = {v: k for k, v in MAPPING.items()}
SCENARIOS = ("catalog_data_processing", "catalog_general_2storey", "catalog_general_3storey",
             "catalog_residential", "scrubbed_data_processing", "scrubbed_general_2storey",
             "scrubbed_general_3storey", "scrubbed_residential")


def _dump(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _sha(value):
    return hashlib.sha256(_dump(value).encode("utf-8")).hexdigest()


def catalogue_before_retirement():
    """systems.json as it was before D-113, rebuilt from the retirement record."""
    data = json.loads(SYSTEMS.read_text(encoding="utf-8"))
    # D-113 also added the overrides a retired name carries; they are new.
    data = {k: v for k, v in data.items() if k not in ("alias_config", "alias_config_comment")}
    rows = [dict(r) for r in data["systems"] if r["id"] not in ADDED]
    by_id = {r["id"]: r for r in rows}
    for edit in reversed(COMMENT_EDITS):
        row = by_id.get(edit["id"])
        if (row is None or edit["field"] != "comment" or "comment" not in row
                or row["comment"] != edit["to"]):
            raise AssertionError(f"{edit['id']}: unrecorded or non-comment edit {edit}")
        row["comment"] = edit["from"]
    for edit in reversed(CATALOGUE_EDITS):
        row = by_id.get(edit["id"])
        field = edit["field"]
        if (row is None or field not in ("aliases", "sizing", "erv_profile")
                or field not in row or row[field] != edit["to"]):
            raise AssertionError(f"{edit['id']}: unrecorded or invalid catalogue edit {edit}")
        if field == "erv_profile":
            # #227: a named profile replaced the row's inline exchanger
            # fields; they go back in its place, in their recorded order.
            items = [item for key, value in row.items()
                     for item in (edit["from"].items() if key == field else [(key, value)])]
            row.clear()
            row.update(items)
        else:
            row[field] = edit["from"]
    for item in RETIREMENTS["retired"]:
        old = item["row"]
        added = [old["id"], old["legacy_name"], *old["aliases"]]
        into = by_id[item["into"]]
        if into["aliases"][-len(added):] != added:
            raise AssertionError(f"{item['id']}: its names are not the tail of {item['into']}'s aliases")
        into["aliases"] = into["aliases"][:-len(added)]
    for item in sorted(RETIREMENTS["retired"], key=lambda i: i["catalogue_index"]):
        rows.insert(item["catalogue_index"], item["row"])
    return {**data, "systems": rows}


def golden_before_readjudication(golden):
    """The golden with every recorded value edit reversed, newest first. An
    edited field must hold the recorded `to` value; anything else is an
    unrecorded change and fails here rather than being reversed blindly."""
    out = json.loads(json.dumps(golden))
    for edit in reversed(READJUDICATIONS):
        for row in out:
            if row["id"] not in edit["rows"]:
                continue
            for key in SCENARIOS:
                for assignment in row.get(key, []):
                    if assignment[edit["field"]] != edit["to"]:
                        raise AssertionError(
                            f"{row['id']} {key}: {edit['field']} is "
                            f"{assignment[edit['field']]!r}, not {edit['decision']}'s "
                            f"{edit['to']!r}")
                    assignment[edit["field"]] = edit["from"]
    return out


def committed_golden():
    return golden_before_readjudication(
        json.loads((FIXTURES / "reference_selection_matrix.json").read_text(encoding="utf-8")))


def golden_before_retirement(golden):
    """The D-58 golden as it was before D-113: each retired row's record was
    its System 3 row's record under its own id."""
    golden = [g for g in golden if g["id"] not in ADDED]
    by_id = {g["id"]: g for g in golden}
    out = list(golden)
    for item in sorted(RETIREMENTS["retired"], key=lambda i: i["golden_index"]):
        out.insert(item["golden_index"], {**by_id[item["into"]], "id": item["id"]})
    return out


class TestTheRetirementIsLossless(unittest.TestCase):
    """D-113 removed only exact duplicates, and nothing else moved."""

    def test_the_rebuilt_files_are_the_pre_retirement_bytes(self):
        golden = committed_golden()
        self.assertEqual(RETIREMENTS["systems_json_before_sha256"], _sha(catalogue_before_retirement()))
        self.assertEqual(RETIREMENTS["d58_golden_before_sha256"], _sha(golden_before_retirement(golden)))

    def test_each_retired_row_was_its_kept_row_under_other_names(self):
        rows = {r["id"]: r for r in catalogue_before_retirement()["systems"]}
        for item in RETIREMENTS["retired"]:
            old, kept = item["row"], rows[item["into"]]
            with self.subTest(retired=item["id"]):
                self.assertEqual(["aliases", "id", "legacy_name", "sys_abbr"],
                                 sorted(k for k in set(old) | set(kept) if old.get(k) != kept.get(k)))
                self.assertEqual(("sys_4", "sys_3"), (old["sys_abbr"], kept["sys_abbr"]))

    def test_a_retired_name_still_resolves_to_the_row_it_became(self):
        from btap.modeling.hvac import catalog
        for item in RETIREMENTS["retired"]:
            for name in (item["id"], item["row"]["legacy_name"], *item["row"]["aliases"]):
                with self.subTest(name=name):
                    self.assertEqual(item["into"], catalog.resolve(name)["id"])

    def test_a_retired_name_carries_what_made_it_distinct(self):
        """Fable (PR #241): resolving an old System 4 name to the System 3
        row silently built System 3 naming. A retired name resolves to its
        row WITH the retired row's distinguishing config, so every field the
        retired row had, the resolved config has."""
        from btap.modeling.hvac import catalog
        for item in RETIREMENTS["retired"]:
            old = {k: v for k, v in item["row"].items()
                   if k not in ("id", "legacy_name", "aliases", "sizing")}
            for name in (item["id"], item["row"]["legacy_name"], *item["row"]["aliases"]):
                with self.subTest(name=name):
                    got = catalog.resolve(name)
                    self.assertEqual(old, {k: got.get(k) for k in old})


class TestTheGoldenRenameIsARelabelling(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.golden = golden_before_retirement(committed_golden())

    def test_the_mapping_is_a_bijection_over_the_catalogue(self):
        self.assertEqual(len(MAPPING), len(set(MAPPING.values())))
        self.assertEqual({r["legacy_name"]: r["id"] for r in catalogue_before_retirement()["systems"]},
                         MAPPING)

    def test_inverse_mapping_reproduces_the_pre_rename_bytes(self):
        back = []
        for row in self.golden:
            out = {}
            for key, value in row.items():
                if key == "id":
                    out["name"] = INVERSE[value]
                elif key in SCENARIOS:
                    out[key] = [{**a, "catalog": INVERSE[a["catalog"]]}
                                if a.get("catalog") is not None else a for a in value]
                else:
                    out[key] = value
            back.append(out)
        self.assertEqual(MIGRATION["d58_golden_before_sha256"],
                         hashlib.sha256(_dump(back).encode("utf-8")).hexdigest())

    def test_every_identity_value_is_an_id(self):
        ids = set(MAPPING.values())
        for row in self.golden:
            self.assertIn(row["id"], ids)
            for key in SCENARIOS:
                for assignment in row[key]:
                    if assignment.get("catalog") is not None:
                        self.assertIn(assignment["catalog"], ids)


class TestNoRowsConfigurationMoved(unittest.TestCase):

    def test_only_the_recorded_catalogue_edits_are_allowed(self):
        expected_edits = [
            {"id": "cvrh-ashp-gasrh-hwbb-gasboiler", "field": "aliases",
             "from": ["100% OA make-up air ASHP + CAV gas reheat + hot water baseboards (gas boiler)"],
             "to": ["mixed-air CAV-reheat ASHP + gas reheat + hot water baseboards (gas boiler)"]},
            {"id": "cvrh-ashp-gasrh-hwbb-gasboiler", "field": "sizing",
             "from": "necb_mau_hp", "to": "necb_mau_hp_mixed_air"},
            {"id": "cvrh-ashp-gasrh-elecbb", "field": "aliases",
             "from": ["100% OA make-up air ASHP + CAV gas reheat + electric baseboards"],
             "to": ["mixed-air CAV-reheat ASHP + gas reheat + electric baseboards"]},
            {"id": "cvrh-ashp-gasrh-elecbb", "field": "sizing",
             "from": "necb_mau_hp", "to": "necb_mau_hp_mixed_air"},
            {"id": "cvrh-ashp-elecrh-hwbb-gasboiler", "field": "aliases",
             "from": ["100% OA make-up air ASHP + CAV electric reheat + hot water baseboards (gas boiler)"],
             "to": ["mixed-air CAV-reheat ASHP + electric reheat + hot water baseboards (gas boiler)"]},
            {"id": "cvrh-ashp-elecrh-hwbb-gasboiler", "field": "sizing",
             "from": "necb_mau_hp", "to": "necb_mau_hp_mixed_air"},
            {"id": "cvrh-ashp-elecrh-elecbb", "field": "aliases",
             "from": ["100% OA make-up air ASHP + CAV electric reheat + electric baseboards"],
             "to": ["mixed-air CAV-reheat ASHP + electric reheat + electric baseboards"]},
            {"id": "cvrh-ashp-elecrh-elecbb", "field": "sizing",
             "from": "necb_mau_hp", "to": "necb_mau_hp_mixed_air"},
        ]
        self.assertEqual(expected_edits, CATALOGUE_EDITS[:len(expected_edits)])
        # #227: the two central exchanger rows name their profiles instead of
        # eleven inline values; the values themselves are in the fixture.
        self.assertEqual(
            [("vav-hw-hwbb-erv-gasboiler-scrollchiller", "erv_profile", "#227", "rotary_erv"),
             ("pvav-hw-hwbb-hrv-gasboiler", "erv_profile", "#227", "plate_hrv")],
            [(e["id"], e["field"], e.get("issue"), e["to"])
             for e in CATALOGUE_EDITS[len(expected_edits):]])

        expected_comments = {
            "cvrh-ashp-gasrh-hwbb-gasboiler": (
                "NECB reference heat pump sys1: 100% OA MAU with ASHP DX coils, CAV reheat terminals (fuel from name), baseboards",
                "cvrh mixed-air ASHP with DX coils, CAV gas reheat, and hot water baseboards",
            ),
            "cvrh-ashp-gasrh-elecbb": (
                "NECB reference heat pump sys1: 100% OA MAU with ASHP DX coils, CAV reheat terminals (fuel from name), baseboards",
                "cvrh mixed-air ASHP with DX coils, CAV gas reheat, and electric baseboards",
            ),
            "cvrh-ashp-elecrh-hwbb-gasboiler": (
                "NECB reference heat pump sys1: 100% OA MAU with ASHP DX coils, CAV reheat terminals (fuel from name), baseboards",
                "cvrh mixed-air ASHP with DX coils, CAV electric reheat, and hot water baseboards",
            ),
            "cvrh-ashp-elecrh-elecbb": (
                "NECB reference heat pump sys1: 100% OA MAU with ASHP DX coils, CAV reheat terminals (fuel from name), baseboards",
                "cvrh mixed-air ASHP with DX coils, CAV electric reheat, and electric baseboards",
            ),
        }
        comments_by_id = {edit["id"]: edit for edit in COMMENT_EDITS}
        profile_rows = {"vav-hw-hwbb-erv-gasboiler-scrollchiller", "pvav-hw-hwbb-hrv-gasboiler"}
        self.assertEqual({"zone-erv", *expected_comments, *profile_rows}, set(comments_by_id))
        self.assertEqual(len(expected_comments) + 1 + len(profile_rows), len(COMMENT_EDITS))
        self.assertTrue(all(comments_by_id[i]["issue"] == "#227" for i in profile_rows))
        self.assertEqual(
            expected_comments,
            {system_id: (comments_by_id[system_id]["from"], comments_by_id[system_id]["to"])
             for system_id in expected_comments},
        )
        self.assertTrue(all(
            comments_by_id[system_id]["field"] == "comment"
            and comments_by_id[system_id]["issue"] == "#323"
            for system_id in expected_comments
        ))

    def test_every_row_builds_what_it_built_before(self):
        projection = {}
        for row in catalogue_before_retirement()["systems"]:
            projection[row["id"]] = {
                key: ([{**{k: v for k, v in p.items() if k != "id"}, "ref": p["id"]} for p in value]
                      if key == "parts" else value)
                for key, value in row.items() if key not in ("id", "legacy_name", "aliases")}
        self.assertEqual(MIGRATION["catalogue_configuration_before_sha256"],
                         hashlib.sha256(json.dumps(projection, sort_keys=True).encode()).hexdigest())


class TestTheAdditionsAreRecorded(unittest.TestCase):
    """Every row added after the rename is in system_additions.json, in both
    files, appended at the END — so removing them restores the earlier bytes."""

    def test_additions_are_appended_in_order_to_both_files(self):
        order = [a["id"] for a in json.loads(
            (FIXTURES / "system_additions.json").read_text(encoding="utf-8"))["added"]]
        rows = [r["id"] for r in json.loads(SYSTEMS.read_text(encoding="utf-8"))["systems"]]
        golden = [g["id"] for g in json.loads(
            (FIXTURES / "reference_selection_matrix.json").read_text(encoding="utf-8"))]
        self.assertEqual(order, rows[-len(order):])
        self.assertEqual(order, golden[-len(order):])

    def test_an_added_row_has_no_retired_names(self):
        from btap.modeling.hvac import catalog
        for row in catalog.rows():
            if row["id"] in ADDED:
                with self.subTest(id=row["id"]):
                    self.assertEqual(row["id"], row["legacy_name"])
                    self.assertEqual((), tuple(row["aliases"]))


if __name__ == "__main__":
    unittest.main()
