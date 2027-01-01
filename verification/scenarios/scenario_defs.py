"""The AUTHORED R4 scenario definitions (D-80 R4, PR-1).

This file is the hand-maintained half of the frozen-scenario contract:
`freeze.py` executes these definitions to produce `manifest.json` (the
frozen half — definitions echoed plus baseline hashes, counts, and
provenance), and `runner.py` executes them against the frozen baselines.
`manifest.json` is generated — never hand-edit it; edit HERE and re-freeze
(an adjudicated act, see D-82 when it lands).

Path placeholders usable in argv/env values: <RUN_DIR>, <ROOT> (repo
root), <EPW> (the Python-owned Toronto EPW), <SEED> (the durable
verification-owned 5ZoneNoHVAC seed), <CORPUS> (the generated sample
corpus directory).

Lanes: python (every PR; engine-free), verify (sizing; container+engine),
parity (annual --quick; dispatch cadence).
"""

import re

LAST_CROSS_LANGUAGE_COMMIT = "85ab14352677093e24038d933cf1071e5b03431a"
LAST_CROSS_LANGUAGE_RUN_ID = 33544573991
LAST_CROSS_LANGUAGE_RUN_URL = (
    "https://github.com/canmet-energy/btap/actions/runs/33544573991"
)
POST_HANDOFF_REASON = (
    "Ruby product retired by D-84 after the final Ruby/Leg A attestation"
)

# The corpus tiers mirror verification/run_corpus.rb's recipe exactly —
# same base args, same subsets — so the frozen baselines describe the
# same runs Leg B compared.
#: No `--storeys`. The OSM is the source of truth for its own storey count and
#: every corpus sample says: 14 and 15 set
#: `standardsNumberOfAboveGroundStories` (to 2 and 3), and the other fifteen
#: carry a BuildingStory holding their spaces, which derives 1.
#:
#: This passed `--storeys 1` to all of them, which overrode the two that
#: declare — and sample 15's own generator description is
#: "the same building at 3 storeys crosses the threshold and selects System 6".
#: The harness was preventing the fixture from demonstrating the thing it was
#: built to demonstrate, and the corpus froze System 3 for it and asserted that
#: as correct (phylroy, 2026-10-08).
BASE_ARGS = ["--hdd", "3890", "--no-report", "--quiet"]
FIXTURE_ARGS = BASE_ARGS + ["--space-type", "Space Function/Office enclosed > 25 m2"]
SIZING_SUBSET = ["01-baseboard-gas", "02-psz-gas-dx", "09-water-source-hp"]
ANNUAL_SUBSET = ["01-baseboard-gas", "02-psz-gas-dx"]

#: D-89 step 3 (R-O-a): the purchased-heating corpus model, sized (verify
#: lane) and simulated (parity lane), so the 8.4.4.6.(1) modulating
#: reference boiler is exercised by a frozen baseline. Authored after the
#: Ruby product retired: these carry their own python-only seal and NO
#: cross-language attestation (see FIRST_FREEZE_SEAL's rationale).
D89_SIZING_SUBSET = ["13-district-heating"]
D89_ANNUAL_SUBSET = ["13-district-heating"]
D89_SEAL = ("python-only:first frozen at D-89 step 3 (R-O-a) — authored "
            "after the Ruby product retired; no cross-language attestation "
            "exists for this scenario")

#: DF-17, two models, doing two different jobs. Both sized: the 8.4.x.14
#: transfer runs in the POST-SIZING efficiency pass, so the python lane never
#: reaches it and the annual tier would add EnergyPlus cost for nothing new.
#:
#: ``17-vav-hw-reheat`` is the catalog-authored one, a real NECB System 6. It
#: is the only frozen scenario where correspondence SUCCEEDS through a loop
#: resolved by air-loop coil UNION held coils — it transfers
#: ``proposed_pumps=1`` at 255.49 W/(L/s), where 18 declines and 01/02 resolve
#: through baseboards. So it witnesses the held accessor's contribution
#: reaching a transferred W/(L/s); it cannot DETECT the accessor's absence,
#: because its air-loop coil is hot water too and contributes every zone
#: through the second accessor.
#:
#: ``18-vav-hw-subset-reheat`` is the one that discriminates — hot-water reheat
#: on 3 of 5 terminals of an all-electric VAV, so the loop reaches its blocks
#: only through the held accessor and only for the zones it truly serves. Its
#: System 3 reference resolves through baseboards (first accessor) and is
#: untouched by either defect, so it is the PROPOSED set that moves: real
#: ``[Zone 1-3]`` partial-overlap decline, round one ``[]`` "no proposed
#: hot_water loop serves these thermal blocks", round two ``[Zone 1-5]`` a
#: FALSE one-to-one. Either PR #53 defect moves this baseline. Hand-built
#: because no catalog row produces the shape; all 97 were swept.
DF17_SIZING_SUBSET = ["17-vav-hw-reheat", "18-vav-hw-subset-reheat"]
DF17_SEAL = ("python-only:first frozen at DF-17 — authored after the Ruby "
             "product retired; no cross-language attestation exists for this "
             "scenario")

#: Guard-7 witnesses are authored NOW, so they cannot claim the final
#: cross-language attestation (85ab143) that `python-only:post-handoff`
#: carries. The freeze refused that seal for exactly this reason, which is the
#: gate working: a seal is a provenance claim, and these scenarios post-date
#: the evidence.
GUARD7_SEAL = ("python-only:first frozen as a guard-7 witness — authored "
               "after the Ruby product retired; no cross-language attestation "
               "exists for this scenario")

#: The 8.4.x.9.(5) conditional determination is set AFTER the annual
#: comparison, and no annual scenario was multi-energy: the dual-fuel samples
#: existed only in the `none` and `sizing` tiers, which never reach the
#: determination at all. So it had focused tests and ZERO frozen coverage
#: (Sol, `122`.5). Sample 11 joins the annual tier to pin the helper's
#: serialised output; see the subset below for what that does NOT cover.
MULTI_ENERGY_SEAL = ("python-only:first frozen for the 8.4.x.9.(5) conditional "
                     "determination — authored after the Ruby product "
                     "retired; no cross-language attestation exists for this "
                     "scenario")

#: The dual-fuel plant whose reference cannot satisfy 8.4.x.9.(5).
#:
#: WHAT THIS SCENARIO DOES AND DOES NOT COVER. The annual tier runs
#: `--simulate annual --quick --no-report`, so the baseline records
#: `annual: false`, expects the no-determination exit, and its stdout says
#: `VERDICT: NO DETERMINATION`. It therefore freezes the determination
#: HELPER's output — `compliance_determination`, its reason block and the
#: D-99 audit ruling, which is real evidence — but it never executes the
#: conditional CLI verdict line and never renders HTML at all.
#:
#: That gap is why the eighth overclaim survived on the HTML surface after
#: being removed from `path.py` and `cli.py` (Sol, clearance review of
#: be2118d). I had called this "end to end" and said it "reaches a verdict";
#: neither was true. The conditional verdict string and the report banner are
#: covered by focused tests instead, which now assert the ABSENCE of the
#: withdrawn claim and not merely the presence of the new text.
#:
#: Sample 09 joins it for AHJ-5. Sol's `126` ruled that a water-loop heat
#: pump's source-loop boiler IS a second energy type, so sample 09's twelve
#: serving groups now disclose (5) — 55 warnings became 60. Without an annual
#: tier that disclosure never reaches the determination at all, which is the
#: exact gap Sol's `122`.5 found for AHJ-1: the shape existed only in tiers
#: that stop before the verdict, so the conditional had focused tests and zero
#: frozen coverage.
MULTI_ENERGY_ANNUAL_SUBSET = ["11-staged-boilers-gas-lead", "09-water-source-hp"]

CORPUS_FILES = ["audit.json", "report.json"]
CORPUS_TEXT = {"audit.txt": "normalized"}


#: The default code id. Every scenario frozen before the multi-edition work
#: is a ``necb2020`` scenario, and for that id ``_corpus`` must stay
#: byte-identical to its pre-Stage-0 self — same id, same argv, same seal.
DEFAULT_CODE = "necb2020"

#: A first-edition seal. NO cross-language attestation exists for an edition
#: whose scenarios were authored after the Ruby product retired (D-84), so
#: ``all_scenarios()`` must leave these untouched — no ``retired_seal``, no
#: 85ab143. The seal-attestation gate in test_frozen_scenarios.py asserts it.
FIRST_FREEZE_SEAL = (
    "python-only:first frozen post-R6 for NECB {edition} — no "
    "cross-language attestation exists for this edition"
)

#: The annual tier's non-vacuity contract, in the serialisable assertion
#: schema ``runner.check_assertions`` interprets. This is the same guarantee
#: freeze.py used to hard-code for ids starting ``corpus-annual``; carrying
#: it on the scenario means the NORMAL comparator enforces it on every run,
#: not only at freeze time.
ANNUAL_ASSERTS = [
    {"op": "json_gt", "file": "report.json",
     "path": "proposed.total_site_kwh", "value": 0},
    {"op": "json_exists", "file": "report.json",
     "path": "proposed.unmet_occupied_hours"},
]


def edition_of(code):
    """The 4-digit edition a code id ends with (``necb2025`` -> ``2025``)."""
    match = re.search(r"(\d{4})$", code)
    if not match:
        raise ValueError(
            f"code id {code!r} does not end in a 4-digit edition")
    return match.group(1)


def _corpus(slug, tier, lane, *, code=DEFAULT_CODE, extra=(), seal=None,
            id_suffix=""):
    sim = (["--simulate", "annual", "--quick"] if tier == "annual"
           else ["--simulate", tier])
    epw = [] if tier == "none" else ["--epw", "<EPW>"]
    model = "<SEED>" if slug == "5zone-onramp" else f"<CORPUS>/{slug}.osm"
    args = FIXTURE_ARGS if slug == "5zone-onramp" else BASE_ARGS
    # The CLI selects an edition by CODE ID (Stage 7); the default is
    # implicit, so only a non-default edition appears in argv.
    selector = [] if code == DEFAULT_CODE else ["--code", code]
    scenario = {
        # `id_suffix` distinguishes a VARIANT of the same slug and tier — a
        # different climate, say — which would otherwise collide.
        "id": ((f"corpus-{tier}-{slug}" if code == DEFAULT_CODE
                else f"corpus-{tier}-{slug}-{code}") + id_suffix),
        "lane": lane, "kind": "cli",
        "replaces": ["B1", "B2"] if tier != "annual" else ["B3", "B4", "B7"],
        "argv": [model, *sim, *epw, *args, *selector, "-o", "<RUN_DIR>", *extra],
        "env": {},
        "expect_exit": 6,
        "files": CORPUS_FILES, "text_files": CORPUS_TEXT,
        "streams": {"stdout": "exact", "stderr": "exact"},
        "seal": (seal if seal is not None
                 else "ruby" if code == DEFAULT_CODE
                 else FIRST_FREEZE_SEAL.format(edition=edition_of(code))),
    }
    if tier == "annual":
        scenario["asserts"] = [dict(a) for a in ANNUAL_ASSERTS]
    return scenario


#: The corpus slugs that existed when the final cross-language attestation
#: (85ab143) was run, so their python-lane scenarios may legitimately convert
#: to ``python-only:post-handoff`` and carry it. Anything added later may not.
R6_CORPUS_SLUGS = (
    "01-baseboard-gas", "02-psz-gas-dx", "03-vav-reheat-chiller",
    "04-fancoil-chiller", "05-ptac-electric", "06-unit-heaters-gas",
    "07-furnace-forced-air", "08-vrf", "09-water-source-hp", "10-ashp-pthp",
    "11-staged-boilers-gas-lead", "12-staged-boilers-electric-lead",
    "13-district-heating", "14-general-2storey", "15-general-3storey",
    "16-ashp-electric-supp-hw-baseboard",
)

#: Slugs whose python-lane scenario was authored AFTER the Ruby product
#: retired. Without this the default "ruby" seal is converted by
#: ``all_scenarios()`` into ``python-only:post-handoff``, which carries the
#: final cross-language attestation (85ab143) — an attestation these scenarios
#: never had. A seal is a provenance claim, so the default must not be
#: inherited by a scenario that post-dates the evidence.
#: ``test_every_post_handoff_slug_predates_the_attestation`` is the gate.
#: The two guard-7 corpus additions. A seal is a PROVENANCE CLAIM, and the
#: default "ruby" seal is converted by ``all_scenarios()`` into
#: ``python-only:post-handoff``, which carries the final cross-language
#: attestation (85ab143). These samples did not exist then, so inheriting that
#: would assert evidence they never had —
#: ``test_every_post_handoff_slug_predates_the_attestation`` is the gate that
#: caught exactly this.
GUARD7_CORPUS_SEAL = ("python-only:first frozen as a guard-7 corpus addition — "
                      "authored after the Ruby product retired; no "
                      "cross-language attestation exists for this sample")

FACTOR_METHOD_SEAL = (
    "python-only:first frozen to cover the whole-foundation method branch — "
    "no sample carried a method other than simple Ground, so the corpus "
    "never selected the no-applier path and two silent-verdict defects "
    "shipped through it; authored after the Ruby product retired, so no "
    "cross-language attestation exists for this sample")

POST_R6_PYTHON_LANE_SEALS = {
    "21-ground-f-factor": FACTOR_METHOD_SEAL,
    "22-ground-f-factor-all-non-ordinary": FACTOR_METHOD_SEAL,
    "17-vav-hw-reheat": DF17_SEAL,
    "18-vav-hw-subset-reheat": DF17_SEAL,
    "19-corner-block-5storey": GUARD7_CORPUS_SEAL,
    "20-humidified-psz": GUARD7_CORPUS_SEAL,
}


def corpus_scenarios(slugs):
    out = [_corpus(s, "none", "python", seal=POST_R6_PYTHON_LANE_SEALS.get(s))
           for s in [*slugs, "5zone-onramp"]]
    out += [_corpus(s, "sizing", "verify") for s in SIZING_SUBSET]
    out += [_corpus(s, "annual", "parity") for s in ANNUAL_SUBSET]
    out += [_corpus(s, "sizing", "verify", seal=D89_SEAL)
            for s in D89_SIZING_SUBSET]
    out += [_corpus(s, "annual", "parity", seal=D89_SEAL)
            for s in D89_ANNUAL_SUBSET]
    out += [_corpus(s, "sizing", "verify", seal=DF17_SEAL)
            for s in DF17_SIZING_SUBSET]
    out += [_corpus(s, "annual", "parity", seal=MULTI_ENERGY_SEAL)
            for s in MULTI_ENERGY_ANNUAL_SUBSET]

    # The refusal's `run.compliant = None` does nothing under `none`, because
    # nothing computes a verdict there either way — the field and the refusal
    # COINCIDE on that tier. Removing it is invisible to every scenario above.
    # On a full year the 8.4.1.2 comparison runs regardless and wins the
    # field: sample 21's proposed is 2916.7 kWh against a 3280.6 kWh
    # reference, so the report reads `compliant: true` beside
    # `compliance_determination: no_determination` — a verdict and a refusal
    # to give one, in the same report. The comparator sees it as `null` vs
    # `true`. ~20 s of EnergyPlus; this is the ONLY tier where that field is
    # load-bearing (Fable's `303`, F3/M9).
    #
    # Sample 21, NOT 22: sample 22's `unresolved` status requires the
    # floor-radiant unit to be attached to the zone (an unattached one reads
    # `ordinary`), and the ForwardTranslator drops the surface-less unit while
    # leaving it in the `ZoneHVAC:EquipmentList`, so E+ fails with
    # "GetZoneEquipmentData: Errors found" and the proposed never sizes. That
    # is inherent to the shape, not a defect in the sample.
    out += [_corpus("21-ground-f-factor", "annual", "parity",
                    seal=FACTOR_METHOD_SEAL)]

    # The full-area early return records the limitation too, and HDD 3890
    # never reaches it — the climate selects the strip branch for every
    # scenario above, so dropping that record is invisible. At 7200 the same
    # sample takes the other route (Fable's `303`, F3/M5).
    out += [_corpus("21-ground-f-factor", "none", "python",
                    seal=FACTOR_METHOD_SEAL, extra=["--hdd", "7200"],
                    id_suffix="-hdd7200")]
    return out


FAILURE_SCENARIOS = [
    # exit 2 — six representative trigger SITES (the 13 known triggers
    # funnel through one emitter; the rest stay covered by test_cli.py).
    {"id": "usage-unknown-flag", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["--nope"], "env": {}, "expect_exit": 2,
     "files": [], "text_files": {}, "no_run_dir": True,
     "streams": {"stdout": "exact", "stderr": "exact"}, "seal": "ruby"},
    {"id": "usage-no-model", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["--simulate", "none"], "env": {},
     "expect_exit": 2, "files": [], "text_files": {}, "no_run_dir": True,
     "streams": {"stdout": "exact", "stderr": "exact"}, "seal": "ruby"},
    {"id": "usage-missing-model-file", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["<ROOT>/nonexistent-model.osm", "--simulate", "none"],
     "env": {}, "expect_exit": 2, "files": [], "text_files": {},
     "no_run_dir": True,
     "streams": {"stdout": "exact", "stderr": "exact"}, "seal": "ruby"},
    {"id": "usage-missing-epw", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["<SEED>", "--simulate", "sizing", *FIXTURE_ARGS],
     "env": {}, "expect_exit": 2, "files": [], "text_files": {},
     "no_run_dir": True,
     "streams": {"stdout": "exact", "stderr": "exact"}, "seal": "ruby"},
    {"id": "usage-missing-ddy", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["<SEED>", "--simulate", "sizing",
                              "--epw", "<LONE_EPW>", *FIXTURE_ARGS],
     "env": {}, "expect_exit": 2, "files": [], "text_files": {},
     "no_run_dir": True,
     "streams": {"stdout": "exact", "stderr": "exact"}, "seal": "ruby"},
    {"id": "usage-unknown-city", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["<SEED>", "--simulate", "none",
                              "--city", "atlantis", *FIXTURE_ARGS],
     "env": {}, "expect_exit": 2, "files": [], "text_files": {},
     "no_run_dir": True,
     "streams": {"stdout": "exact", "stderr": "exact"}, "seal": "ruby"},

    # exit 3 — preflight rejection with the failure-flush artifacts.
    {"id": "preflight-untagged-model", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["<SEED>", "--simulate", "none",
                              "--hdd", "3890", "--storeys", "1",
                              "--no-report", "--quiet", "-o", "<RUN_DIR>"],
     "env": {}, "expect_exit": 3,
     "files": [], "text_files": {"audit.txt": "normalized"},
     "expected_run_files": ["audit.json", "audit.txt", "report.json"],
     "byte_asserts": [{"file": "report.json", "equals": "{}"}],
     "fragments": {"stderr": {"required": ["REJECTED before any simulation",
                                           "A partial audit trail was written to"],
                              "forbidden": []},
                   "audit.txt": {"required": ["ABORTED"], "forbidden": []}},
     "streams": {"stdout": "exact", "stderr": "exact"}, "seal": "ruby"},

    # exit 4 — simulation failure, deliberately engine-free.
    {"id": "simulation-bad-engine", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["<SEED>", "--simulate", "sizing",
                              "--epw", "<EPW>", *FIXTURE_ARGS,
                              "-o", "<RUN_DIR>"],
     "env": {"BTAP_ENERGYPLUS": "/nonexistent-energyplus"},
     "expect_exit": 4,
     "files": [], "text_files": {},
     "expected_run_files": ["audit.json", "audit.txt", "report.json"],
     "fragments": {"stderr": {"required": ["EnergyPlus"], "forbidden": []}},
     "streams": {"stdout": "exact", "stderr": "exact"},
     "seal": "python-only:the Ruby CLI runs EnergyPlus through the "
             "openstudio CLI and does not honour BTAP_ENERGYPLUS, so no "
             "mirrored argv reproduces this trigger"},

    # exit 5 — internal error via the dead remote backend. FRAGMENTS
    # (errno text varies); ~15s retry ladder accepted, 30s wall clock.
    {"id": "internal-dead-remote", "lane": "python", "kind": "cli",
     "replaces": [], "argv": ["<SEED>", "--simulate", "sizing",
                              "--epw", "<EPW>", "--backend", "remote",
                              *FIXTURE_ARGS, "-o", "<RUN_DIR>"],
     "env": {"HBIX_SIM_ENDPOINT": "http://127.0.0.1:1",
             "HBIX_API_KEY": "scenario-dummy"},
     "expect_exit": 5, "timeout_s": 30,
     "files": [], "text_files": {},
     "fragments": {"stderr": {"required": ["ERROR:"],
                              "forbidden": ["EnergyPlus"]}},
     "streams": {"stdout": "fragments", "stderr": "fragments"},
     "seal": "python-only:the Ruby remote backend's failure text and "
             "retry behaviour are environment-shaped; the exit-CODE "
             "classification parity is pinned by both exit maps being "
             "byte-comparable"},
]

API_SCENARIOS = [
    # Replaces B9 — the only thermal-bridging pipeline coverage; neither
    # CLI exposes thermal_bridging. Ruby API seal via ruby_tbd_compliance.rb.
    {"id": "api-thermal-bridging", "lane": "python", "kind": "api",
     "replaces": ["B9"],
     "api_call": {"code": "necb2020", "simulate": "none", "hdd": 3890,
                  "building": {"storeys": 1},
                  "thermal_bridging": "efficient (BETBG)"},
     "env": {}, "expect_exit": None,
     "files": ["audit.json", "report.json"],
     "text_files": {"audit.txt": "normalized"},
     "streams": {}, "seal": "ruby-api:ruby_tbd_compliance.rb"},

    # Replaces B5/B6 — the scripted audit scenario, audit.txt BYTE-exact.
    {"id": "audit-unit", "lane": "python", "kind": "audit-unit",
     "replaces": ["B5", "B6"], "env": {}, "expect_exit": None,
     "files": ["audit.json"], "text_files": {"audit.txt": "exact"},
     "streams": {}, "seal": "ruby-api:audit ruby_reference.rb"},
]

#: GUARD 7 witnesses: one FULL-YEAR frozen artifact per approval-required AHJ
#: id, which is Sol's `127` requirement. `--quick` is never a determination
#: (Article 8.4.1.2 wants a simulated year) and the sizing tier has no verdict,
#: so an id can be wired, cited and resolvable while nothing proves it survives
#: a real year — which was true of every id but AHJ-14 and AHJ-15.
#:
#: `determination-01-baseboard-gas-necb2025` is a witness too and stays below
#: with the NECB 2025 evidence it was authored as; it predates this list and its
#: own comment explains that placement.
DETERMINATION_SCENARIOS = [
    # GUARD 7 for AHJ-16, and the artifact that proves D-101 fixed the
    # topology rather than only the audit text.
    #
    # Sample 18's full-year run was the DIAGNOSIS of the defect, not a
    # baseline: one "single-zone" System 3 air loop served five retained
    # thermal blocks, its supply temperature followed one elected control
    # zone, and the reference building logged 932.25 unmet heating hours
    # against Article 8.4.1.2.(3)'s 100 h. The run reported NOT COMPLIANT for
    # the REFERENCE's failure. Sol's `139` item 7 therefore held guard 7 unmet
    # and refused that artifact; `143` accepted the corrected measurements and
    # required this freeze.
    #
    # It is a FULL YEAR, deliberately not `--quick`: Article 8.4.1.2 makes a
    # quick run a non-determination, which is the whole reason the other
    # annual-tier scenarios cannot serve as guard-7 witnesses.
    #
    # Every value below was originally read off two consecutive runs of the
    # unmodified product that agreed on every reported figure (necb2020,
    # Toronto CWEC2020). D-32's 2026-10-22 common Kiva ground method moved
    # reference cooling unmet hours from 4.75 to 10.5 and proposed cooling
    # unmet hours from 4.0 to 1.25; reference heating remains 0.0. The
    # comparison basis still holds setpoint. The remaining NOT COMPLIANT is the
    # proposed building at 113.4% of target — a statement
    # about the proposed building, which is what a performance path is for.
    #
    # 112.3 -> 112.2 on 2026-10-10, and the freeze gate REFUSED the baseline
    # until this number was authored rather than absorbed. D-102 put the PLF
    # floor on the OUTPUT axis, so the cycling penalty now applies below PLR
    # 0.7. This reference runs five multi-speed DX cooling coils carrying
    # DXCOOL-REF-COOLPLFFPLR, so the reference burns MORE at low load, the
    # target grows, and proposed/target falls. The direction was predicted
    # before the number was read.
    #
    # 112.2 -> 112.9 on 2026-10-22 when D-32 put both buildings on Kiva
    # before sizing. The common method changes both annual ground loads; it
    # does not restore the former simple-Ground ratio.
    #
    # 112.9 -> 113.4 after D-11's no-demand reference-pump shutdown, then
    # 114.0 with the refined variable-flow curve and 1% cutoff. The reference
    # still has zero heating unmet hours; the revised pump energy shifts the
    # comparison without changing the proposed-building verdict.
    #
    # 114.0 -> 107.9 after D-123 applies the default thermal-bridge set to the
    # reference envelope; reference cooling unmet hours move 10.5 -> 10.25.
    #
    # 107.9 -> 105.7 after D-129 (#413) keeps the reference's staged PSZ
    # units at full design airflow on every stage: low-stage fan energy
    # rises, the target grows and proposed/target falls, the predicted
    # direction. Reference cooling unmet hours move 10.25 -> 13.75; heating
    # stays 0.0.
    #
    # #417 alone moved 10.25 -> 10.0 after it raised the SHW tank setpoint to the fixture
    # target plus its deadband. That plant has no heat path into any zone (tank
    # ambient is a 22 C schedule; water-use equipment carries no zone gain), so
    # this one-timestep shift at the cooling threshold is numerical, not a
    # change in any zone load.
    #
    # 105.7 -> 105.6 with D-129 and #417 combined: both buildings carry the
    # same SHW plant, so the added tank energy grows proposed and target
    # alike and the ratio dips. Combined reference cooling unmet hours stay
    # at D-129's 13.75; the #417-only 10.0 does not survive the merge.
    #
    # 105.6 -> 108.2 after D-132 (#420) adds the May-September monthly 0.4%
    # cooling design days. Cooling unmet hours fall as intended: reference
    # 13.75 -> 8.25, proposed 1.25 -> 0.0, and the proposed no longer needs
    # the capacity iteration (Zone 1 had been bumped to 1.375; the September
    # day now sizes it). Larger VAV airflow costs the proposed more reheat
    # (gas +10.6%) and fan energy (+10%), site +3.6%, against reference +1.1%,
    # so proposed/target rises.
    #
    # D-135 (#391) counts unmet hours at a 1.0 C reporting tolerance instead
    # of EnergyPlus's 0.2 C: reference cooling unmet 8.25 -> 0.0 h. No energy
    # moves (it changes the count, not the operation): still 108.2%.
    #
    # 108.2 -> 108.3 after #227 (D-15) moves the reference exchanger's defrost
    # rate from the gem's 1.44 /K cutoff to 0.012 /K. Thermal Zone 5's
    # reference unit (71.5% OA) gets a rotary HX; it now keeps recovering in
    # the coldest hours, so the target falls and proposed/target rises.
    {"id": "determination-03-18-vav-hw-subset-reheat-annual",
     "lane": "parity", "kind": "cli", "replaces": [],
     "argv": ["<CORPUS>/18-vav-hw-subset-reheat.osm",
              "--simulate", "annual", "--epw", "<EPW>",
              *BASE_ARGS, "-o", "<RUN_DIR>"],
     "env": {}, "expect_exit": 1, "timeout_s": 5400,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT,
     "streams": {"stdout": "exact", "stderr": "exact"},
     "seal": GUARD7_SEAL,
     "asserts": [
         {"op": "json_equals", "file": "report.json", "path": "annual",
          "value": True},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination", "value": "conditional"},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination_reason.ahj_ids",
          "value": ["AHJ-1", "AHJ-14", "AHJ-16"]},
         # The guard's substance: the reference holds setpoint.
         {"op": "json_equals", "file": "report.json",
          "path": "reference.unmet_occupied_hours.heating", "value": 0.0},
         {"op": "json_equals", "file": "report.json",
           "path": "reference.unmet_occupied_hours.cooling", "value": 0.0},
         {"op": "json_equals", "file": "report.json",
           "path": "proposed.unmet_occupied_hours.cooling", "value": 0.0},
         # Per block, because an aggregate can hide four drifting blocks.
         {"op": "json_equals", "file": "report.json",
          "path": "reference.zone_unmet_occupied_hours.THERMAL ZONE 5.heating",
          "value": 0.0},
         {"op": "json_equals", "file": "report.json",
          "path": "reference.zone_unmet_occupied_hours.THERMAL ZONE 3.heating",
          "value": 0.0},
         # And the verdict is about the PROPOSED building.
         {"op": "json_equals", "file": "report.json",
          "path": "percent_of_target", "value": 108.3},
         {"op": "json_equals", "file": "report.json", "path": "compliant",
          "value": False},
     ]},

    # GUARD 7 for AHJ-2 (Sol's `127`: one ANNUAL frozen artifact per
    # approval-required id). AHJ-2 fired in NO frozen audit at all — not even a
    # corpus-tier one — because its branch reads the ANNUAL per-zone heating
    # energy to weigh the (2)(g) comparison, and under `--simulate none` the
    # structural 8.4.x.9.(4) proxy answers instead. Sample 16's own generator
    # note says exactly that: "Needs --simulate annual: under :none it cannot
    # run and the structural 8.4.4.9.(4) proxy answers instead."
    #
    # The shape is an air-source heat pump with BOTH an electric supplementary
    # coil and a hot-water baseboard, so there IS auxiliary heating energy for
    # (2)(g) to weigh — `aux_by_fuel` non-empty is the precondition the branch
    # returns early on.
    #
    # Sample 16 is one heat-pump unit PER ZONE since 2026-11-24 (phylroy:
    # "the sample should include good design"). Built shared, its one
    # thermostat left the other zones unheatable, and the capacity search
    # stalled — which this scenario froze as the D-43 stall witness. That was
    # an accident of a poor design, not this scenario's purpose (the (2)(g)
    # election reaching a determination), so the stall is now witnessed on
    # purpose by a test with hard-sized equipment; see UNCOVERED. As a good
    # design the proposed COMPLIES (0 / 160.75 h unmet, 69.3 % of target), so
    # this determination is exit 0, still conditional on AHJ-1, AHJ-2, AHJ-14.
    {"id": "determination-04-16-ashp-supp-aux-election-annual",
     "lane": "parity", "kind": "cli", "replaces": [],
     "argv": ["<CORPUS>/16-ashp-electric-supp-hw-baseboard.osm",
              "--simulate", "annual", "--epw", "<EPW>",
              *BASE_ARGS, "-o", "<RUN_DIR>"],
     "env": {}, "expect_exit": 0, "timeout_s": 5400,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT,
     "streams": {"stdout": "exact", "stderr": "exact"},
     "seal": GUARD7_SEAL,
     "asserts": [
         {"op": "json_equals", "file": "report.json", "path": "annual",
          "value": True},
         # The guard's substance, in two halves. First that AHJ-2 was CITED
         # at the deciding rule site, which D-100 makes the thing that
         # declares applicability — `json_in` is the wrong op here, it checks
         # that a value is one of a list rather than that a list contains one.
         # ONE election per heat-pump unit: five, since sample 16 is built
         # one unit per zone (2026-11-24); the shared unit made one.
         {"op": "audit_entry", "ahj": "AHJ-2", "count": 5},
         # Second that this run reaches a DETERMINATION, which is the one
         # thing no frozen artifact proved for AHJ-2. Measured on a full-year
         # probe before this was authored, so the id list is pinned rather
         # than left to whatever the freeze happened to produce.
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination", "value": "conditional"},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination_reason.ahj_ids",
          "value": ["AHJ-1", "AHJ-2", "AHJ-14"]},
     ]},

    # GUARD 7 for AHJ-10. The corpus-none scenario for sample 19 is useful
    # evidence but NOT a guard-7 witness: `127` is explicit that
    # `none`/`sizing` artifacts do not prove verdict wiring, and that scenario
    # exits 6 with no `annual` and no `compliance_determination`. Adding the
    # sample was not the same as witnessing the id — the distinction I kept
    # for AHJ-2 and lost here (Sol, `181`).
    {"id": "determination-05-19-corner-block-annual",
     "lane": "parity", "kind": "cli", "replaces": [],
     "argv": ["<CORPUS>/19-corner-block-5storey.osm",
              "--simulate", "annual", "--epw", "<EPW>",
              *BASE_ARGS, "-o", "<RUN_DIR>"],
     "env": {}, "expect_exit": 0, "timeout_s": 5400,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT,
     "streams": {"stdout": "exact", "stderr": "exact"},
     "seal": GUARD7_SEAL,
     "asserts": [
         {"op": "json_equals", "file": "report.json", "path": "annual",
          "value": True},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination", "value": "conditional"},
         # System 6 reaches both retained alternative solutions: corrected
         # water-cooled chiller coefficients and the Merkel tower model.
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination_reason.ahj_ids",
          "value": ["AHJ-7", "AHJ-10", "AHJ-14", "AHJ-22"]},
         # The corner election itself, at its DECIDING site — not merely the
         # id appearing somewhere in the audit.
         {"op": "audit_entry", "step": "selection", "level": "decision",
          "ahj": "AHJ-10", "count": 1},
     ]},

    # GUARD 7 for AHJ-12. Same tier correction, plus the sample itself could
    # not be simulated at all until `181`: a humidistat with no outlet
    # setpoint manager fatals in the PROPOSED sizing run.
    {"id": "determination-06-20-humidified-annual",
     "lane": "parity", "kind": "cli", "replaces": [],
     "argv": ["<CORPUS>/20-humidified-psz.osm",
              "--simulate", "annual", "--epw", "<EPW>",
              *BASE_ARGS, "-o", "<RUN_DIR>"],
     "env": {}, "expect_exit": 1, "timeout_s": 5400,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT,
     "streams": {"stdout": "exact", "stderr": "exact"},
     "seal": GUARD7_SEAL,
     "asserts": [
         {"op": "json_equals", "file": "report.json", "path": "annual",
          "value": True},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination", "value": "conditional"},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination_reason.ahj_ids",
          "value": ["AHJ-12", "AHJ-14", "AHJ-15"]},
         # EXACTLY ONE positive rebuild, not five uses of the id: the
         # degenerate version of this sample fired AHJ-12 five times with
         # every one a refusal.
         {"op": "audit_entry", "level": "decision", "ahj": "AHJ-12",
          "count": 1},
         {"op": "audit_entry", "level": "warning", "ahj": "AHJ-12",
          "count": 4},
         # The truth about this comparison, pinned rather than dressed up:
         # the PROPOSED building misses on unmet hours while the reference
         # holds. A non-compliant annual determination still proves the
         # conditional wiring; a fatal sizing run cannot.
         {"op": "json_equals", "file": "report.json", "path": "compliant",
          "value": False},
     ]},

    # GUARD 7 for AHJ-1 and AHJ-3 (Sol's `127`: one ANNUAL frozen artifact per
    # approval-required id). Both fired only in tiers that structurally cannot
    # reach a determination — the annual tier runs `--quick`, which Article
    # 8.4.1.2 makes a non-determination, and the sizing tier has no verdict at
    # all. So the ids were wired, cited and resolvable with nothing proving
    # they survive a real year.
    #
    # Sample 11 is the shape: a staged gas-lead plant whose ONE hot-water loop
    # carries the group's fuels, which is exactly the `covers` branch AHJ-3
    # needs — the (6) cardinality question requires such a plant to exist.
    # AHJ-1 rides with it, and this is ALSO its first full-year witness: it is
    # the only `alternative-solution` in the register, the most serious status,
    # and it had no determination-reaching artifact either.
    #
    # Every value below was read off an authoring run of the unmodified
    # product on 2026-10-08 (necb2020, Toronto CWEC2020, ONTARIO) and is
    # asserted, not assumed. `compliant: True` WITH `conditional` is the
    # combination an authority actually meets, and the one a later
    # simplification is most likely to break: the condition must not move the
    # exit code.
    {"id": "determination-02-staged-boilers-gas-lead",
     "lane": "parity", "kind": "api", "replaces": [],
     "api_call": {"code": "necb2020", "simulate": "annual",
                  "province_state": "ONTARIO",
                  "model": "<CORPUS>/11-staged-boilers-gas-lead.osm",
                  "weather": {"epw": "<EPW>", "ddy": "<DDY>"}},
     "env": {}, "expect_exit": 0, "timeout_s": 5400,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT, "streams": {},
     "seal": GUARD7_SEAL,
     "asserts": [
         {"op": "json_equals", "file": "report.json", "path": "annual",
          "value": True},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination", "value": "conditional"},
         # The ids the RESOLVER made this run conditional on — not the ids the
         # register says could. Pinned as the EXACT list, so a new id
         # appearing or one of these dropping both fail loudly.
         #
         # (`json_in` is the inverse of what this needs: it asserts the value
         # AT the path is one of a given list. Membership of a list at the path
         # is `json_equals` on the whole list.)
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination_reason.ahj_ids",
          "value": ["AHJ-1", "AHJ-3", "AHJ-14"]},
         # 8.4.1.2.(3): a reference that cannot hold setpoint is not a valid
         # comparison basis, so the witness pins BOTH sides' unmet hours.
         {"op": "json_exists", "file": "report.json",
          "path": "proposed.unmet_occupied_hours"},
         {"op": "json_exists", "file": "report.json",
          "path": "reference.unmet_occupied_hours"},
         {"op": "json_gt", "file": "report.json",
          "path": "proposed.total_site_kwh", "value": 0},
         {"op": "json_gt", "file": "report.json",
          "path": "reference.total_site_kwh", "value": 0},
         {"op": "json_equals", "file": "report.json", "path": "tier",
          "value": 1},
         {"op": "audit_entry", "step": "compliance", "level": "decision",
          "action": "unmet heating hours within 100 h for both buildings",
          "article": "8.4.1.2.(3)", "count": 1},
         # The exit code is deliberately UNCHANGED by the conditional label.
         {"op": "observation_equals", "key": "compliant", "value": True},
         {"op": "observation_equals", "key": "reference_model_present",
          "value": True},
     ]},
]


VERDICT_SCENARIOS = [
    # Exits 0 and 1 — the CLI's two determination statuses, frozen at the
    # verdict/emit unit level (live Leg B never covered them end-to-end
    # either; the full-year e2e is declared uncovered).
    {"id": "verdict-compliant", "lane": "python", "kind": "verdict-unit",
     "replaces": [], "compliant": True, "env": {}, "expect_exit": 0,
     "files": [], "text_files": {},
     "streams": {"stdout": "exact"},
     "seal": "python-only:synthetic result construction is "
             "implementation-internal; rendering equivalence was held by "
             "Leg B at the freeze commit"},
    {"id": "verdict-not-compliant", "lane": "python", "kind": "verdict-unit",
     "replaces": [], "compliant": False, "env": {}, "expect_exit": 1,
     "files": [], "text_files": {},
     "streams": {"stdout": "exact"},
     "seal": "python-only:synthetic result construction is "
             "implementation-internal; rendering equivalence was held by "
             "Leg B at the freeze commit"},
]

UNCOVERED = [
    {"branch": "8.4.1.2.(5) capacity-iteration FAILURE paths, stall "
               "detection included",
     "why": "the stall, failed-bump, post-bump nonconvergence, "
            "cap-exhaustion and zero-iteration-warning branches require a "
            "real annual run engineered to reach each state; no CLI flag "
            "exposes max_capacity_iterations",
     "witness": "the D-43 STALL branch is witnessed on purpose by "
                "tests/necb/test_compliance.py::TestComplianceWithEngine::"
                "test_capacity_iteration_STALLS_on_hard_sized_equipment (hard-"
                "sized electric baseboards, a 4-week run; it fails when stall "
                "detection is disabled). determination-04 froze it only by "
                "accident — sample 16's shared heat pump stalled its search — "
                "and lost it when that sample became one unit per zone "
                "(2026-11-24). The other failure branches remain covered only "
                "by existing unit tests",
     "option": "a future API-level scenario (parity lane) is a named "
               "OPTION, not a witness; nothing is frozen unless it "
               "appears in this manifest"},
]

#: Branches this suite USED to declare uncovered and now covers. The record
#: stays here — beside UNCOVERED, in the same authored file — so a reader
#: sees what closed a gap and, precisely, what the closure does and does not
#: claim.
NEWLY_COVERED = [
    {"branch": "full-year determination (exits 0/1 through a real annual "
               "run)",
     "covered_by": "API pipeline execution of a full-year determination, "
                   "classified by the SHARED cli.verdict_exit — NOT a "
                   "literal CLI end-to-end run. The scenario calls "
                   "performance_compliance in an isolated worker "
                   "subprocess and maps the ComplianceResult to an exit "
                   "code through the very function the CLI uses, so the "
                   "classification is the product's, not the harness's; "
                   "the CLI's own argument parsing and process wiring are "
                   "outside what this freezes",
     "scenario": "determination-01-baseboard-gas-necb2025",
     "cost": "about 1 minute on the corpus model since D-90 + D-91 (57 s, no "
             "capacity iterations, 2026-09-15; 189 s with three reference "
             "capacity iterations when authored on 2026-09-08) — the 40-90 "
             "minute figure that kept it uncovered was the oracle archetypes' "
             "cost, not the corpus's; it stays parity-lane by policy (a real "
             "EnergyPlus annual run), not by cost",
     "still_unit_level": "CLI RENDERING of both determinations stays "
                         "covered by the verdict-unit scenarios "
                         "(verdict-compliant / verdict-not-compliant); "
                         "the API scenario does not exercise cli.emit"},
]


# ------------------------------------------------------------ NECB 2025
#: The first frozen evidence for a second edition (multi-edition plan,
#: Stage 0 / R-A). Four scenarios: two no-simulation corpus runs in the
#: python lane, and two real annual API runs in the parity lane — the
#: first full-year determination this suite has ever frozen, and the only
#: frozen witness of the 2025 archetype-EUI path. Every value pinned below
#: (expect_exit, compliant, ghg.level, tier) was read off an authoring run
#: of the unmodified product on 2026-09-08 and is asserted, not assumed:
#: a baseline that fails its own asserts does not freeze.
NECB2025_EDITION = "necb2025"

_WEATHER_2025 = {"epw": "<EPW>", "ddy": "<DDY>"}

#: The corpus selects reference System 3 (310 baseline entries) and System 6
#: (6), and NEVER System 2 or 5. That gap is why issue #113 survived every
#: signal at once: 54 frozen scenarios, the live pinned oracle at 23/23 and the
#: whole-building archetype gate were simultaneously green while reference
#: cooling coils were being rated at the HEATING airflow, and a failed UA
#: inversion fell back to `UA0 * 10` — simulating an invented coil at
#: 10953 W/K against a 4 kW load. The freeze for the fix moved zero bytes
#: BECAUSE nothing reached the path.
#:
#: Reaching System 2 needs three things at once, which is why no existing
#: scenario does. The zones must classify as a Data Processing Area, which the
#: selector decides by matching `zone_types` against Table 8.4.x.7's category
#: keywords ('computer', 'server room'); the proposed must carry HVAC, or every
#: zone characterizes as `unconditioned` and no reference system is selected at
#: all; and the tier must SIZE, because Table 8.4.x.7.-A's "cooling capacity
#: exceeding 20 kW" cannot be evaluated against an unsized model — under
#: `--simulate none` the same inputs select System 1.
#:
#: WHAT THIS SCENARIO DOES NOT COVER. It is NOT a #113 regression guard. The
#: UA inversion fails only when HEATING dominates, so the fan-coil maximum is
#: the heating flow and the cooling coil is rated above its own design flow.
#: A Computer/Server room carries large equipment loads and is therefore
#: COOLING-dominated: measured here, zone 1 sizes to 2.3245 m3/s cooling
#: against 0.5161 heating and zone 5 to 3.9130 against 0.5278. Deleting the
#: `_apply_reference_fan_coil_sizing` call leaves ENERGYPLUS clean here — the
#: scenario itself does fail, but only because that stub also removes the D-106
#: audit entry, which is a different fact from the UA inversion. It would not
#: have caught the bug.
#:
#: Covering the FAILURE needs an `api` scenario, because the CLI has no
#: `zone_types` flag: `--space-type` sets the loads AND the classification
#: together, and the heating-dominated case needs them to disagree — office
#: loads with the classification overridden. (An earlier version of this
#: comment credited `winter_design_temp_c: -20` with the dominance. Fable's
#: `306` found that key INERT — no runtime consumer, output byte-identical
#: without it — so it is not what makes the difference; see
#: `_SYSTEM_25_FAILURE_BUILDING` below.) What this
#: scenario does cover is the System 2 selection path and the D-106 translation
#: contract on it, both of which had NO frozen coverage at all.
#: The 5ZoneNoHVAC seed's own names, hardcoded because an `api_call` is a
#: serialisable record and cannot compute them. Verified against the fixture:
#: five floor-area spaces and five thermal zones.
_SEED_SPACES = [
    "Story 1 Core Space",
    "Story 1 East Perimeter Space",
    "Story 1 North Perimeter Space",
    "Story 1 South Perimeter Space",
    "Story 1 West Perimeter Space",
]
_SEED_ZONES = [f"Thermal Zone {n}" for n in range(1, 6)]

#: The spaces are tagged OFFICE while `zone_types` is overridden to
#: `data centre`, and that combination is the whole trick. Tagging them with
#: the real `Computer/Server room` NECB type brings real data-centre equipment
#: loads, which makes the zones COOLING-dominated — measured, zone 1 at
#: 2.3245 m3/s cooling against 0.5161 heating — and the #113 UA inversion fails
#: only when HEATING dominates. Before D-32's symmetric Kiva preparation,
#: office loads with the classification overridden gave zone 1 a 2.31x and
#: zone 3 a 5.77x heating/cooling design-flow ratio. Kiva changed the ground
#: load and reduced the maximum to 4.53x, but deleting only D-106's sizing
#: marker still produces `Bad starting values for UA` in both editions. The
#: focused engine test pins the maximum above 4x, and the `fragments` check on
#: the engine's own error file guards the frozen scenario rather than relying
#: on audit assertions alone.
#: `winter_design_temp_c` is NOT here: Fable's `306` found it has no runtime
#: consumer at all, and the scenario without it is byte-identical. Issue #113's
#: witness passes it, and I had attributed the heating dominance to it — the
#: dominance comes from office loads against the Toronto DDY, nothing else.
#:
#: The api kind is needed because the CLI has no `zone_types` flag:
#: `--space-type` applies ONE NECB type to every floor-area space, which sets
#: the loads AND the classification together, and this scenario needs them to
#: disagree.
_SYSTEM_25_FAILURE_BUILDING = {
    "storeys": 1,
    "zone_types": {zone: "data centre" for zone in _SEED_ZONES},
}

PROPOSED_FAN_COIL_SYSTEM = "psz-gas-hwbb-gasboiler"

#: The heating-dominated pair's proposed: ONE multi-zone air handler over the
#: five office-loaded zones. Table 8.4.4.7.-A gives a Data Processing Area
#: System 2 only where the proposed "has a cooling capacity exceeding 20 kW",
#: and since `--hvac-system` builds a shared-by-default PSZ row one unit per
#: thermal block (D-101) each office-loaded unit falls under 20 kW and the
#: reference becomes System 1 — no fan coils, nothing for D-106 or D-111 to
#: witness. These scenarios used to get their one large unit by stretching a
#: single-zone PSZ over five zones; a central VAV air handler is the good
#: design that is genuinely one system above 20 kW (2026-11-24).
HEATING_DOMINATED_PROPOSED = "vav-hw-hwbb-gasboiler-scrollchiller"

SYSTEM_25_SEAL = ("python-only:first frozen to cover reference System 2/5 "
                  "after issue #113 — authored after the Ruby product "
                  "retired; no cross-language attestation exists for this "
                  "scenario")

SYSTEM_25_SCENARIOS = [
    {"id": "corpus-sizing-5zone-data-processing-system2",
     "lane": "verify", "kind": "cli", "replaces": [],
     "argv": ["<SEED>", "--simulate", "sizing", "--epw", "<EPW>",
              *BASE_ARGS,
              "--space-type", "Space Function/Computer/Server room-sch-A",
              "--hvac-system", PROPOSED_FAN_COIL_SYSTEM,
              "-o", "<RUN_DIR>"],
     "env": {}, "expect_exit": 6,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT,
     "streams": {"stdout": "exact", "stderr": "exact"},
     "seal": SYSTEM_25_SEAL,
     "asserts": [
         # The scenario exists to reach System 2. If a future selection change
         # moves it, these fail rather than the scenario quietly becoming
         # another System 3 run that proves nothing about #113.
         {"op": "audit_entry", "step": "selection",
          "action": "reference system selected",
          "inputs": {"category": "Data Processing Area"}, "count": 5},
         # D-106's marker reaches the trail on the path it governs.
         {"op": "audit_entry", "ruling": "D-106", "count": 1},
     ]},

    # The HEATING-dominated companion, which IS the #113 regression guard.
    # Proven rather than assumed: with only D-106's marker loop deleted while
    # its audit entry remains, this exact post-Kiva call produces the issue's
    # `Calculation of cooling coil design UA failed` Severe for COIL COOLING
    # WATER 4 and `Bad starting values for UA` in both editions. The audit and
    # sizing report do NOT expose that Severe, so the engine fragment below is
    # the behavior witness.
    #
    # It needs the API path: the classification override and the office
    # space-type tagging cannot both be expressed through the CLI, which
    # applies ONE space type to every floor-area space.
    {"id": "api-sizing-system2-heating-dominated", "lane": "verify",
     "kind": "api", "replaces": [],
     "api_call": {"code": "necb2020", "simulate": "sizing", "hdd": 3890,
                  "model": "<SEED>",
                  "hvac_system": HEATING_DOMINATED_PROPOSED,
                  "weather": {"epw": "<EPW>", "ddy": "<DDY>"},
                  "necb_loads": {"space_type_map": {
                      space: ["Space Function", "Office enclosed > 25 m2"]
                      for space in _SEED_SPACES}},
                  "building": _SYSTEM_25_FAILURE_BUILDING},
     "env": {}, "expect_exit": 6,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT, "streams": {},
     "seal": SYSTEM_25_SEAL,
     # THE GUARD. Nothing else here reads the ENGINE's result: the frozen
     # artifacts are the audit and the report, `_size_reference` never calls
     # `is_clean_run`, and a sizing report's `proposed`/`reference` blocks are
     # empty — so sizing-mode Severes are invisible to every frozen comparison.
     # Fable's `306` proved the consequence: keep the D-106 audit entry and
     # delete only the physics (the marking loop, or the
     # `apply_workspace_contracts` call site) and this scenario passed with
     # ZERO problems while `eplusout.err` carried the issue's UA Severe. My
     # own mutation had stubbed the whole function, which removes
     # the entry too — so it proved the asserts detect a missing LOG LINE, not
     # a missing correction.
     "fragments": {"reference_sizing/run/eplusout.err": {
         "required": ["; 0 Severe Errors; Elapsed Time"]}},
     "asserts": [
         {"op": "audit_entry", "step": "selection",
          "action": "reference system selected",
          "inputs": {"category": "Data Processing Area"}, "count": 5},
         # The D-106 facts, which prove the specification reached all five
         # coils. Necessary and NOT sufficient — see `fragments` above.
         {"op": "audit_entry", "ruling": "D-106",
          "inputs": {"fan_coils": 5, "reference_system": 2,
                     "sizing_specification":
                         "DesignSpecification:ZoneHVAC:Sizing"},
          "count": 1},
     ]},

    # The FULL-YEAR witness for D-111 / AHJ-26 (#237's follow-up). D-111 puts
    # each reference System 2/5 zone's make-up-air terminal before its fan
    # coil, and until this scenario only sizing runs saw it — so nothing
    # frozen showed the order deciding a DETERMINATION.
    #
    # It does. The same call with the terminal-first order removed (and the
    # dispatch guard that would refuse it disabled), authored 2026-11-20:
    #
    #                          D-111      order removed
    #   reference heating h       79.0          1280.0
    #   reference cooling h       15.75         1289.75
    #   reference site kWh    286825.0        460938.9
    #   AHJ-26 cited              yes             no
    #   tier                        2               4
    #
    # So the reference holds setpoint BECAUSE of the order, and the exact
    # report.json baseline sees the physics rather than only the audit line.
    #
    # The proposed is ONE central VAV air handler (HEATING_DOMINATED_PROPOSED)
    # since 2026-11-24, and as a good design it COMPLIES: 0 / 1.25 h unmet.
    # The earlier proposed stretched a single-zone PSZ over all five zones and
    # failed on its own unmet hours, which also put
    # AHJ-16 (8.4.x.14 N:1 system correspondence) in the conditions. None of
    # that touched the reference this scenario witnesses. With the #374
    # treatment limited to hot-water loops, its unmet hours were 79.0 /
    # 15.75 h. D-123's default reference thermal-bridge set moves them to
    # 81.75 / 15.5 h. The all-loop metered variant changed chilled-water
    # delivery; that separate flow-floor/economizer tradeoff is tracked in #378.
    # D-132 (#420) adds the May-September monthly cooling design days:
    # reference cooling unmet falls 15.5 -> 4.5 h, heating moves 81.75 ->
    # 82.25 h, the proposed's 1.25 h cooling unmet clears, and the proposed
    # stays tier 2 (56.2 -> 57.2% of target).
    # D-135 (#391) counts unmet hours at a 1.0 C reporting tolerance instead
    # of 0.2 C: reference heating 82.25 -> 75.5 h, cooling 4.5 -> 0.0 h.
    # D-138 (#430) makes the reference make-up-air unit 100% outdoor air,
    # sized to the ventilation requirement, with a warmest-zone 13-20 C reset.
    # It moves no more air than ventilation needs, so reference site energy
    # falls and the proposed's share of target rises 57.2 -> 81.0%: tier
    # 2 -> 1, still compliant. Reference unmet hours move 75.5 / 0.0 ->
    # 53.25 / 3.0 h. The AHJ conditions and the clean run are unchanged.
    # D-139 (#437) stops the fan coils taking their own outdoor air beside
    # that unit, which ventilated every zone twice. Reference site energy
    # falls 222958 -> 179514 kWh and the unchanged proposed lands at 100.6%
    # of target: it NO LONGER COMPLIES (exit 1, no tier). That is the honest
    # consequence of a leaner reference, so the pins follow it. The scenario
    # still witnesses what it exists for: the D-111 order and AHJ-26 in the
    # conditions, with reference unmet hours of 11.25 / 2.25 h.
    # #227 (D-15): the reference exchanger's defrost rate moves from the
    # gem's 1.44 /K cutoff to 0.012 /K; reference heating unmet hours move
    # 11.25 -> 11.0 h. Still not compliant.
    {"id": "determination-07-system2-terminal-first-annual",
     "lane": "parity", "kind": "api", "replaces": [],
     "api_call": {"code": "necb2020", "simulate": "annual", "hdd": 3890,
                  "model": "<SEED>",
                  "hvac_system": HEATING_DOMINATED_PROPOSED,
                  "weather": {"epw": "<EPW>", "ddy": "<DDY>"},
                  "necb_loads": {"space_type_map": {
                      space: ["Space Function", "Office enclosed > 25 m2"]
                      for space in _SEED_SPACES}},
                  "building": _SYSTEM_25_FAILURE_BUILDING},
     "env": {}, "expect_exit": 1, "timeout_s": 5400,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT, "streams": {},
     "seal": SYSTEM_25_SEAL,
     "fragments": {"reference_annual/run/eplusout.err": {
         "required": ["; 0 Severe Errors; Elapsed Time"]}},
     "asserts": [
         {"op": "audit_entry", "step": "selection",
          "action": "reference system selected",
          "inputs": {"category": "Data Processing Area"}, "count": 5},
         {"op": "audit_entry", "ruling": "D-111", "ahj": "AHJ-26",
          "action": "zone dispatch: the make-up-air terminal runs before "
                    "the fan coil", "count": 1},
         {"op": "json_equals", "file": "report.json", "path": "annual",
          "value": True},
         {"op": "json_equals", "file": "report.json",
          "path": "reference.unmet_occupied_hours",
          "value": {"heating": 11.0, "cooling": 2.25}},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination", "value": "conditional"},
         {"op": "json_equals", "file": "report.json",
          "path": "compliance_determination_reason.ahj_ids",
          "value": ["AHJ-7", "AHJ-14", "AHJ-22", "AHJ-26"]},
         {"op": "json_equals", "file": "report.json", "path": "tier",
          "value": None},
         {"op": "observation_equals", "key": "compliant", "value": False},
     ]},
]


#: Issue #228 item 5: until this scenario no frozen run built either shipped
#: `needs_erv` catalogue row, so a change to the exchanger they emit was not a
#: scenario diff — every ERV identity check in #217 had to be a purpose-built
#: ForwardTranslator comparison instead.
#:
#: WHY THE VERIFY LANE, NOT THE ENGINE-FREE PYTHON LANE. Measured on the same
#: argv at `--simulate none`: the row builds, and the frozen audit names the
#: exchanger (`heat recovery: ... Rotary ERV` in the characterization
#: evidence), but nothing the `none` tier writes carries a single one of the
#: row's eleven `erv_*` values — the run dir holds only audit.json,
#: audit.txt and report.json, and no audit entry records effectiveness, frost,
#: bypass or power. So it would catch the exchanger VANISHING and miss every
#: change to what it is. The sizing tier translates the proposed and leaves
#: `proposed_sizing/in.idf` in the run dir, and the `fragments` below read the
#: row's values off the ForwardTranslator's own output — the same evidence the
#: #217 checks built by hand. Cost: about 15 s of EnergyPlus for both sizing
#: runs on the five-zone seed.
#:
#: The ROTARY row, not the plate HRV: it is the one with a non-zero latent
#: effectiveness, so it pins all four effectiveness fields at distinct values
#: and the ERV-vs-HRV distinction rather than a sensible-only exchanger.
#:
#: The fragments are whole lines including the IDF field comment, so each one
#: names its field; the proposed holds exactly one exchanger, and the bypass
#: control type sits on the outdoor-air controller rather than on the
#: exchanger. Node names are deliberately NOT pinned — they move with any
#: unrelated topology change.
#:
#: Since #227 the row names the `rotary_erv` profile: latent 0.74 and a -15 C
#: wheel threshold (it carried the plate's -23.3 C inline), and the IDD
#: defrost rate 0.012 /K instead of the gem's 1.44 /K. #227 item 4 then
#: flow-scaled its parasitic power: 50 W fixed plus 717.5 W per m3/s of design
#: outdoor air (the PNNL-20405 surrogate the reference recipe uses), 297.8532 W
#: on this seed, where the uncited 200 W stood.
ERV_ROW = "vav-hw-hwbb-erv-gasboiler-scrollchiller"

ERV_SEAL = ("python-only:first frozen to cover a catalogue needs_erv row "
            "(#228 item 5) — authored after the Ruby product retired; no "
            "cross-language attestation exists for this scenario")

_ERV_IDF_LINES = [
    "HeatExchanger:AirToAir:SensibleAndLatent,\n"
    f"  {ERV_ROW} | Thermal Zone 1 Rotary ERV, !- Name",
    "  0.75,                                   !- Sensible Effectiveness at "
    "100% Heating Air Flow {dimensionless}",
    "  0.74,                                   !- Latent Effectiveness at "
    "100% Heating Air Flow {dimensionless}",
    "  0.75,                                   !- Sensible Effectiveness at "
    "100% Cooling Air Flow {dimensionless}",
    "  0.74,                                   !- Latent Effectiveness at "
    "100% Cooling Air Flow {dimensionless}",
    "  297.8532,                               !- Nominal Electric Power {W}",
    "  Yes,                                    !- Supply Air Outlet "
    "Temperature Control",
    "  Rotary,                                 !- Heat Exchanger Type",
    "  ExhaustOnly,                            !- Frost Control Type",
    "  -15,                                    !- Threshold Temperature {C}",
    "  0.167,                                  !- Initial Defrost Time "
    "Fraction {dimensionless}",
    "  0.012,                                  !- Rate of Defrost Time "
    "Fraction Increase {1/K}",
    "  Yes,                                    !- Economizer Lockout",
    "  BypassWhenOAFlowGreaterThanMinimum,     !- Heat Recovery Bypass "
    "Control Type",
]

ERV_SCENARIOS = [
    {"id": "corpus-sizing-5zone-rotary-erv",
     "lane": "verify", "kind": "cli", "replaces": [],
     "argv": ["<SEED>", "--simulate", "sizing", "--epw", "<EPW>",
              *FIXTURE_ARGS, "--hvac-system", ERV_ROW, "-o", "<RUN_DIR>"],
     "env": {}, "expect_exit": 6,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT,
     "streams": {"stdout": "exact", "stderr": "exact"},
     "seal": ERV_SEAL,
     "fragments": {
         "proposed_sizing/in.idf": {"required": _ERV_IDF_LINES},
         # Our own authored row: it must translate and size cleanly.
         "proposed_sizing/run/eplusout.err": {
             "required": ["; 0 Severe Errors; Elapsed Time"]},
     },
     "asserts": [
         {"op": "audit_entry", "step": "hvac", "level": "info",
          "action": f"proposed HVAC built from the catalog: '{ERV_ROW}'",
          "count": 1},
     ]},
]


EDITION_SCENARIOS = [
    # Reference build audited at 2025: the envelope prescriptive decision
    # cites 8.4.5.1.(2) (8.4.4.1.(2) at 2020), and every emitter that
    # records the edition records 2025.
    {**_corpus("01-baseboard-gas", "none", "python", code=NECB2025_EDITION),
     "replaces": [],
     "asserts": [
         {"op": "json_equals", "file": "report.json", "path": "edition",
          "value": "2025"},
         {"op": "audit_entry", "article": "8.4.5.1.(2)", "count": 1},
         {"op": "audit_entry", "inputs": {"code": "necb2025"}, "count": 4},
     ]},
    # D-85 at 2025: the proposed VRF outdoor unit that serves no reference
    # zone is purged, audited once, at info.
    {**_corpus("08-vrf", "none", "python", code=NECB2025_EDITION),
     "replaces": [],
     "asserts": [
         {"op": "json_equals", "file": "report.json", "path": "edition",
          "value": "2025"},
         {"op": "audit_entry", "step": "build", "level": "info",
          "action": "proposed VRF outdoor unit serves no reference zone — "
                    "removed",
          "ruling": "D-85", "inputs": {"terminals": 0}, "count": 1},
     ]},
    # The full-year determination, as an API scenario: the CLI has no
    # province argument, and the Part 11 GHG binding (Stage 5) is only
    # frozen if the run scores GHG against a reference. Authoring run:
    # exit 1 / not compliant because the REFERENCE building's unmet
    # heating hours (801 h) exceed the 8.4.1.2.(3) 100 h limit after three
    # capacity increases (8.4.1.2.(5)); the energy verdict itself passes
    # (76.0 % of target, tier 1); GHG level "F" at 95.3 % of the GHG
    # target. The asserts tie the pinned exit to that reason.
    # R-O (D-89, 2026-09-11): the reference building's own-edition part-load
    # curves raise its energy, so the proposed's ratio crosses the tier-2
    # boundary and the GHG level moves one step; tier and level re-pinned
    # from the R-O freeze run. exit and compliant unchanged.
    # D-90 + D-91 (DF-1, 2026-09-15): the reference boiler follows the
    # reference's own sizing (D-90) and its per-zone System 3 rooftop
    # terminals run before the baseboards (D-91), so the reference meets
    # its heating setpoint without capacity increases: reference unmet
    # heating 0.0 h (was 802.25 h), 147,977.8 kWh. The building is now
    # COMPLIANT: exit 0, tier 1 (79.7 % of target), GHG level E, no
    # 8.4.1.2.(5) warning. Re-pinned from the authoring run on the D-90 +
    # D-91 tree; the asserts tie the exit to the new reason.
    # D-11's refined variable-flow curve changes the reference GHG comparison:
    # the reported ratio is 90.0% and the level returns to E. The energy tier
    # and determination remain compliant, with zero reference heating unmet
    # hours.
    # D-123 accounts for thermal bridges on both sides under NECB 2025; the
    # proposed losses move the GHG ratio to 98.0% and level F. Tier 1 and the
    # compliant determination remain unchanged.
    # D-129 (#413) keeps the reference's System 3 rooftop units at full
    # design airflow on every stage: reference fans 13.0 -> 20.9 MWh, and
    # that fan heat displaces reference gas heating 72.5 -> 64.0 MWh. On the
    # Ontario grid the reference's GHG falls 18.7 -> 17.6 t, so the proposed
    # is 104.3% of the GHG target and earns no GHG level. Energy tier 1 and
    # the compliant determination are unchanged (95.6 -> 96.1% of target).
    # D-132 (#420) sizes the reference units on the warm-season monthly
    # cooling days: reference fans 20.9 -> 22.0 MWh displace gas heating
    # 64.0 -> 63.3 MWh, so the reference's GHG falls again and the proposed
    # is 104.6% of the GHG target. Energy 96.1 -> 95.8% of target, tier 1.
    # #227 (D-15): the reference exchanger's defrost rate moves from the
    # gem's 1.44 /K cutoff to 0.012 /K, so it keeps recovering in the coldest
    # hours; the reference's gas falls and the proposed is 104.7% of the GHG
    # target. Tier 1 and the compliant determination are unchanged.
    {"id": f"determination-01-baseboard-gas-{NECB2025_EDITION}",
     "lane": "parity", "kind": "api", "replaces": [],
     "api_call": {"code": NECB2025_EDITION, "simulate": "annual",
                  "province_state": "ONTARIO",
                  "model": "<CORPUS>/01-baseboard-gas.osm",
                  "weather": _WEATHER_2025, "building": {"storeys": 1}},
     "env": {}, "expect_exit": 0, "timeout_s": 5400,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT, "streams": {},
     "seal": FIRST_FREEZE_SEAL.format(edition="2025"),
     "asserts": [
         {"op": "json_gt", "file": "report.json",
          "path": "proposed.total_site_kwh", "value": 0},
         {"op": "json_gt", "file": "report.json",
          "path": "reference.total_site_kwh", "value": 0},
         {"op": "json_exists", "file": "report.json",
          "path": "proposed.unmet_occupied_hours"},
         {"op": "json_exists", "file": "report.json",
          "path": "reference.unmet_occupied_hours"},
         {"op": "json_equals", "file": "report.json", "path": "annual",
          "value": True},
         {"op": "json_equals", "file": "report.json", "path": "edition",
          "value": "2025"},
         {"op": "json_equals", "file": "report.json", "path": "tier",
          "value": 1},
         {"op": "json_exists", "file": "report.json", "path": "ghg"},
         {"op": "json_equals", "file": "report.json", "path": "ghg.level",
          "value": None},
         {"op": "json_equals", "file": "report.json",
          "path": "ghg.percent_of_ghg_target", "value": 104.7},
         {"op": "audit_entry", "step": "compliance", "level": "decision",
          "action": "proposed does not exceed the building energy target",
          "article": "8.4.1.2.(2)", "count": 1},
         {"op": "audit_entry", "step": "compliance", "level": "decision",
          "action": "unmet heating hours within 100 h for both buildings",
          "article": "8.4.1.2.(3)", "count": 1},
         {"op": "audit_entry", "level": "warning", "article": "8.4.1.2.(5)",
          "count": 0},
         {"op": "audit_entry", "step": "rules", "level": "decision",
          "ruling": "D-91", "count": 5},
         {"op": "audit_entry", "step": "efficiency", "level": "info",
          "ruling": "D-90", "count": 1},
         {"op": "observation_equals", "key": "compliant", "value": True},
         {"op": "observation_equals", "key": "reference_model_present",
          "value": True},
     ]},
    # The 2025 archetype-EUI path: no reference building is built, so no
    # reference_sizing/ or reference_annual/ appears, the target comes from
    # Table 8.4.4.1 (140 000 kWh for 800 m2 of Office at 175 kWh/m2), and
    # the proposed's own GHG mass is reported without a comparative level.
    # Authoring run: exit 0 / compliant, 93.1 % of target, tier 1, 37 s.
    {"id": f"api-eui-path-{NECB2025_EDITION}",
     "lane": "parity", "kind": "api", "replaces": [],
     "api_call": {"code": NECB2025_EDITION, "path": "eui",
                  "archetypes_map": {"Office": "all"},
                  "simulate": "annual", "province_state": "ONTARIO",
                  "model": "<CORPUS>/01-baseboard-gas.osm",
                  "weather": _WEATHER_2025, "building": {"storeys": 1}},
     "env": {}, "expect_exit": 0, "timeout_s": 5400,
     "files": CORPUS_FILES, "text_files": CORPUS_TEXT, "streams": {},
     "seal": FIRST_FREEZE_SEAL.format(edition="2025"),
     "asserts": [
         {"op": "json_gt", "file": "report.json",
          "path": "proposed.total_site_kwh", "value": 0},
         {"op": "json_gt", "file": "report.json",
          "path": "reference.building_energy_target_kwh", "value": 0},
         {"op": "json_gt", "file": "report.json", "path": "percent_of_target",
          "value": 0},
         {"op": "json_equals", "file": "report.json", "path": "tier",
          "value": 1},
         {"op": "json_equals", "file": "report.json", "path": "annual",
          "value": True},
         {"op": "json_equals", "file": "report.json", "path": "edition",
          "value": "2025"},
         {"op": "json_gt", "file": "report.json",
          "path": "proposed.ghg_kg_co2e", "value": 0},
         {"op": "path_absent", "relative": "reference_sizing"},
         {"op": "path_absent", "relative": "reference_annual"},
         {"op": "observation_equals", "key": "reference_model_present",
          "value": False},
         {"op": "observation_equals", "key": "compliant", "value": True},
     ]},
]


def all_scenarios(slugs):
    scenarios = (corpus_scenarios(slugs) + API_SCENARIOS + FAILURE_SCENARIOS
                 + VERDICT_SCENARIOS + DETERMINATION_SCENARIOS
                 + EDITION_SCENARIOS + SYSTEM_25_SCENARIOS + ERV_SCENARIOS)
    for scenario in scenarios:
        seal = scenario["seal"]
        if seal == "ruby" or seal.startswith("ruby-api:"):
            scenario.update({
                "seal": "python-only:post-handoff",
                "retired_seal": seal,
                "last_cross_language_commit": LAST_CROSS_LANGUAGE_COMMIT,
                "last_cross_language_run_id": LAST_CROSS_LANGUAGE_RUN_ID,
                "last_cross_language_run_url": LAST_CROSS_LANGUAGE_RUN_URL,
                "seal_transition_reason": POST_HANDOFF_REASON,
            })
    return scenarios
