# NECB compliance for OpenStudio models

> **Alpha software.** canmet-btap 0.4 is an alpha release: the command line,
> the Python API and the layout of `report.json` may change between releases,
> and each release's notes say what changed. Pin the version you build on.

> **Two READMEs, on purpose.** This one is the repository: what the tool does,
> how to install it, and how to run it. [`src/README.md`](src/README.md)
> is the distribution's own front page — it is `canmet-btap`'s
> `long_description` on PyPI, so it describes the package, not the repo.
> Contributor setup lives in [`docs/DEVELOPERS.md`](docs/DEVELOPERS.md).

Check a building against the **National Energy Code of Canada for Buildings
(NECB) 2020 or 2025, Part 8 performance path** — Article 8.4.1.2, the
proposed-versus-reference determination.

You give it an OpenStudio model. It builds the reference building for you,
simulates both in EnergyPlus, applies the Part 8 rules, and writes a
self-contained HTML report you can hand to an authority having jurisdiction,
plus a complete audit trail of every decision it made and the code article
behind each one.

```
btap-compliance my-building.osm --epw toronto.epw
```

```
------------------------------------------------------------------
                   site kWh      kWh/m2/yr      area m2
Proposed              2,725            3.4        800.0
Reference             3,025            3.8        800.0
Margin                300.0   9.9% under target   Tier 1
Unmet hours  heating 0.8 / 24.8 h    cooling 13.5 / 0.0 h    (tolerance 1.0 C)
------------------------------------------------------------------

  VERDICT: COMPLIANT   (NECB 2020, Division B, Article 8.4.1.2)
------------------------------------------------------------------
```

**This is a compliance-checking tool, not a design tool.** It tells you whether a
model passes and shows its work. It does not make a non-compliant building
compliant, and it does not repair a model that is not ready to be checked.

Licensed **GPL-3.0-or-later** — see [LICENSE](LICENSE).

---

## Contents

| If you want to… | Go to |
|---|---|
| install it | [Installing](#installing) |
| install it on Windows | [Installing on Windows](#installing-on-windows) |
| run your first check | [Running a check](#running-a-check) |
| understand what it decided and why | [Reading the results](#reading-the-results) |
| know which code articles are covered | [What is implemented](#what-is-implemented) |
| know where it makes a judgement call | [Decisions and assumptions](#decisions-and-assumptions) |
| know which readings **your authority** must approve | [Questions this tool does not decide](#questions-this-tool-does-not-decide) |
| know what it does **not** do | [Known limits](#known-limits) |
| work on the code itself | [docs/DEVELOPERS.md](docs/DEVELOPERS.md) |

---

## Installing

```bash
pip install --pre canmet-btap
```

`--pre` is needed because 0.4 is an alpha: without it, pip skips pre-releases
and installs the older 0.3.0. Installing from GitHub
(`pip install git+https://github.com/canmet-energy/btap`) needs no flag.

That gives you the `btap-compliance` command, and on Windows or Linux
**EnergyPlus comes with it** — there is nothing else to install, no separate
download, and no first-run surprise.

- You need **Python 3.11 or newer**. The OpenStudio SDK and the EnergyPlus
  engine both arrive as ordinary dependencies.
- **The engine is included on Windows x86-64 and Linux x86-64 (glibc 2.35 or
  newer)** — that is Ubuntu 22.04 and later, RHEL 9 and later, and anything
  comparable. It is the exact EnergyPlus build this tool is verified against,
  shipped as the [`canmet-energyplus`](https://pypi.org/project/canmet-energyplus/)
  wheel.
- **On macOS, and on musl or older-glibc Linux**, the engine is downloaded and
  version-verified on first use instead. If that machine is offline or behind
  a TLS-intercepting proxy, point at an engine you already have with
  `BTAP_ENERGYPLUS`, or at a downloaded archive with `BTAP_ENERGYPLUS_ARCHIVE`.
- Thermal bridging (Article 3.1.1.7) is included: its engine, `canmet-tbd`,
  is an ordinary dependency (D-109).

Prefer to work from source? `git clone https://github.com/canmet-energy/btap.git`
then `cd btap/python && pip install '.[tbd]'`.

## Installing on Windows

Not a Python user? Download `btap-compliance-setup-<version>.exe` from the
[releases page](https://github.com/canmet-energy/btap/releases) and run it. You
need nothing else on the machine — not Python, not OpenStudio, not EnergyPlus.

The installer carries its own **Python 3.12, OpenStudio 3.11.0 and EnergyPlus
25.2.0**, so it cannot disturb anything you already have.

- It installs **per user** and needs **no administrator rights**, so there is no
  UAC prompt and it works on a locked-down machine.
- It writes nothing to system folders or the registry, and nothing to `PATH`
  unless you ask.
- Everything lives in one directory you can delete.

Then open **NECB Compliance (console)** from the Start menu and type
`btap-compliance --help`, or double-click `samples\run-demo.cmd` for a worked
example.

---

## Running a check

```bash
btap-compliance MODEL.osm --epw weather.epw
```

Pass the weather explicitly with `--epw path/to/file.epw`. A matching `.ddy`
must sit beside it, because the sizing runs need design days. Canadian CWEC
files come from [climate.onebuilding.org](https://climate.onebuilding.org).

`--city toronto` is a shortcut for weather that ships **with the Windows
installer**; `btap-compliance --list-cities` shows what your install carries.
A `pip install` carries none, so use `--epw` there.

**Thermal bridging:** The default `regular (BETBG)` set adjusts the reference
envelope for both editions and adds bridge losses to the proposed opaque
assemblies for NECB 2025 only. To use a different assumption, pass a named set
such as `--thermal-bridging "efficient (BETBG)"`. If your NECB 2025 model
already includes bridge losses, `--thermal-bridging none` avoids counting them
twice, but it also disables the reference adjustment. See the
[thermal bridging guide](src/README.md#thermal-bridging).

**Unmet hours:** an hour counts as unmet when a zone is more than 1.0 °C from
its heating or cooling setpoint, the +1 °C range of Article 8.4.3.7. A
tolerance written in your model's `OutputControl:ReportingTolerances` is kept;
`--unmet-tolerance C` sets another for both the proposed and the reference
(D-135). Models created with BTAP carry 1.0 °C.

**Expect it to take 40–90 minutes.** A determination is four EnergyPlus
simulations — proposed sizing, proposed annual, reference sizing, reference
annual — plus up to three more if Article 8.4.1.2.(5) has to increase capacities
to meet the unmet-hours limits. Progress is printed as each phase starts.

`--quick` shortens the run to a single week so you can watch the pipeline work in
a few minutes. **It is not a code determination** and the tool refuses to report
a verdict for it — 8.4.1.2 requires a simulated year.

### The exit code is the answer

Useful if you are scripting this over many models:

| | |
|---|---|
| `0` | compliant |
| `1` | **not** compliant — a verdict, not an error |
| `2` | bad input (missing file, bad option) |
| `3` | the model was rejected before any simulation ran — see below |
| `4` | the simulation failed |
| `5` | internal error |
| `6` | no determination made — you did not ask for an annual run (`--quick`, `--simulate sizing`/`none`), or the tool could not establish the reference it would compare against: see below |

### If you get exit 3: space types

The reference building can only be generated when every space type resolves
against the NECB catalog, so the tool checks that **before** spending an hour
simulating, and names every type it could not match along with the closest
catalog entries.

Models built by hand in the OpenStudio Application usually do not carry NECB
tags. Recognized NECB2011 tags are translated automatically, with an audit
warning for each changed mapping. To force translation when all tags also
exist in the selected edition, pass `--space-type-vintage NECB2011`. Schedule
assignments already on the proposed model are preserved; the reference
lighting power is adjusted without replacing those schedules.

Office and storage mappings that depend on area use each space's measured
floor area. A shared SpaceType spanning both sides of a threshold is refused;
split it into separate SpaceTypes. Ambiguous space functions need an explicit
override file:

```json
{
  "overrides": [
    {
      "source": ["TBD", "WholeBuilding"],
      "destination": ["Long-term care - other", "WholeBuilding"]
    }
  ]
}
```

Pass it with `--space-type-overrides overrides.json`. Mappings that discard
food-preparation hood or refrigerated-warehouse distinctions also require
`--kitchen-hood-zones` or `--refrigerated-zones` to name every affected
thermal zone. Two ways forward for models without usable NECB tags:

- tag the model — set `standardsBuildingType` and `standardsSpaceType` on each
  space type to NECB catalog names; or
- let the tool apply NECB space-use loads for you:
  `--space-type "Space Function/Office enclosed > 25 m2"` for a uniform
  building, or `--space-type-map mymap.json` for a per-space mapping.

### If you get exit 6: the reference could not be established

Exit 6 is not a failure and not a verdict — it means no determination was
made. Most often that is simply because you did not ask for an annual run.

But the tool also returns 6 when it ran both models and still cannot stand
behind a comparison, and then the report says which. Article 8.4.1.2 compares
your building against a reference building; where the reference cannot be
derived from what your model states, a pass or a fail would be a number
without a target behind it. The report's `no_determination` block names every
reason, and the terminal prints each one with its own fix.

The terminal and report name each reason that applied; three of them follow.

**"reference system not established for a residential block."** NECB Table
8.4.4.7.-A models the reference identically to the proposed where a
residential space is heated *and* cooled by one of a closed list of equipment
types — an air-cooled unitary, a packaged terminal or room air conditioner, a
heat pump, or fan coils — and sends anything else to through-the-wall systems.
A bare DX cooling coil on a constant-volume air loop does not say which it is:
the same objects describe a packaged rooftop unit and a field-erected built-up
system. Rather than guess and hand you a verdict resting on the guess, the
tool reports the energies and withholds the determination.

Two ways forward:

- **model the equipment so its class is visible.** A packaged unit modelled as
  an `AirLoopHVACUnitarySystem`, or the zonal units the table names
  (`ZoneHVAC:PackagedTerminalAirConditioner`,
  `ZoneHVAC:PackagedTerminalHeatPump`, a four-pipe fan coil, a water-source
  heat pump), are read directly and need no declaration; or
- **declare the class.** Set an `AdditionalProperties` feature named
  `equipment_class` on the air loop. It is an ordinary OpenStudio feature, it
  survives saving and reloading the OSM, and it does not reach EnergyPlus — so
  declaring changes nothing about how your own model simulates. (It does change
  which reference building the tool builds to compare against, which is the
  whole point.)

  ```python
  # Python bindings — additionalProperties() is a method call
  air_loop.additionalProperties().setFeature("equipment_class",
                                             "air_cooled_unitary")
  ```

  ```ruby
  # Ruby drops the parentheses
  air_loop.additionalProperties.setFeature("equipment_class",
                                           "air_cooled_unitary")
  ```

  The accepted values, which name a physical equipment class rather than any
  one code's wording:

  | value | what it means |
  |---|---|
  | `air_cooled_unitary` | factory-made packaged OR matched split equipment |
  | `packaged_terminal` | a packaged terminal air conditioner or heat pump |
  | `room_air_conditioner` | a room or through-the-wall unit |
  | `heat_pump` | any heat pump — note this sends the reference to Article 8.4.4.13's air-source heat-pump rule rather than copying your system |
  | `fan_coil` | a fan-coil unit |
  | `built_up` | field-erected, central-station equipment |
  | `evaporative` | evaporative cooling |

  A declaration answers in **both** directions: `built_up` or `evaporative`
  tells the tool the identity branch does not apply, which is an answer rather
  than a silence.

  A value outside this table reads as **no** declaration — the convention is
  open, so a vocabulary the tool does not know is not grounds to refuse your
  model. It does not fail silently, though: the run warns that it saw a
  declaration it could not read and lists what it accepts, so a typo says so
  instead of sending you back to retype the same value.

**"reference HVAC category not resolved for a mixed block."** One thermal
block holds spaces whose NECB Table 8.4.x.7.-A categories select different
reference systems — say an office with a server room on the same zone.
`--ancillary-policy auto` is the default: BTAP applies only an unambiguous
suggestion whose connected cluster passes the existing vicinity and aggregate
area checks. Several named hosts are interchangeable only within one
connected host-type region and only if assigning the full cluster to each
gives the same reference HVAC selection. Proposed HVAC layout is supporting
evidence, not proof of use or a way to break ties. BTAP warns prominently and
records each accepted relationship as
an **inferred functional-ancillary assumption**; geometry cannot prove that a
space serves its host. The resulting annual determination is conditional on
AHJ-32 where the inferred category affects system selection. Ambiguous hosts,
invalid clusters, and unresolved blocks are never auto-accepted.

If the resolved categories in a retained block still select incompatible
systems, BTAP uses the category with **strictly more than half** of the
block's floor area as an interim selection rule. This is not a NECB threshold
or proof of ancillary use, so the annual result is conditional on AHJ-33.
The report records every category's area and candidate system. A tie, no
majority, unresolved category, or invalid area evidence stays unresolved
(AHJ-32). No thermal blocks, proposed loads, or schedules are changed.

Use `--ancillary-policy strict` to keep suggestions inactive. If a mixed
selection remains unresolved, BTAP writes the candidate report and editable
declaration template, reports `no_determination`, and stops before sizing or
annual simulation. Valid explicit declarations may proceed. Explicit
declarations are always checked first and are never silently replaced. To
provide confirmed declarations, pass a JSON mapping each ancillary space to a
space of the type it serves with `--ancillary-spaces FILE`:

```json
{"Server room": "Open office"}
```

The tool accepts declarations only if model-evidenced same-zone or matched
interior-surface links connect the declared ancillary cluster to the host's
space-type region, and the cluster's combined floor area is smaller than that
region. Each member names a non-ancillary host in the same region; a member
need not touch the host directly. For example, both a washroom and its
connected storage space can name the gym as host, allowing the washroom to
reach the gym through the declared storage space. The cluster then gets the
host's reference HVAC system; lighting and loads keep each space's own type.
A declaration the model contradicts stops the run before simulation (exit 3)
and says why. Mixed blocks without an area majority stay withheld (AHJ-32).

To review possible relationships before a compliance run, generate a
local-only candidate report and a separate declaration template:

```sh
btap-compliance my-building.osm --code necb2025 \
  --suggest-ancillary-spaces candidates.json \
  --ancillary-spaces-template declarations.json
```

This mode needs no weather file and does not size, simulate, or change the
model. It reads the space types already present in the model; it does not
apply `--space-type`, legacy-tag translation, or other compliance on-ramps.
The report lists catalog categories, areas, nearby and connected-cluster host
candidates, the model-evidenced path and combined cluster area, rejected
alternatives, and the selector's before/after effect where it can be
established. A path may pass through a confirmed declaration or another
unconfirmed candidate that independently meets the model checks; every member
still requires the submitter's confirmation. Multiple plausible hosts remain
ambiguous. The declaration template contains only declarations already
supplied with `--ancillary-spaces` (or `{}` when there are none); suggestions
never enter it automatically. Review the report and confirm each functional
relationship yourself, then edit the template and pass it to the ordinary
compliance command with the required weather file. geometry cannot prove that a space serves its host or establish a universal
"small" threshold. A compliance run also exports
`effective_ancillary_spaces.json` and a separate `ancillary_provenance.json`;
the map alone never turns an inferred assumption into a confirmed fact.

**"building energy target not established."** Your model uses a
whole-foundation method — `GroundFCfactorMethod` or
`GroundSlabPreprocessorAverage` — that this tool cannot yet translate into an
NECB reference. Your input is valid and you should **not** replace it; the
limitation is ours. See `docs/NECB_AHJ_QUESTIONS.md` (AHJ-23 and D-32) and
`docs/necb_decisions.md` for the full reasoning behind both.

---

## Reading the results

Every run writes four things to the output directory:

| File | What it is |
|---|---|
| `compliance_report.html` | the AHJ-facing report — verdict, both buildings side by side, an article-by-article checklist, floor plans, HVAC schematics. One self-contained file. |
| `audit.txt` | every decision in order, each tagged with the code article behind it |
| `audit.json` | the same, machine-readable |
| `report.json` | the energy results and the determination |

**Read `audit.txt` when you want to know *why*.** Each line carries the article
it applied and, where the code needed interpreting, the decision id (`D-XX`)
that records how we read it. Warnings are never silent, and violations are
SHOUTED so they are greppable.

Both files survive a crash: if a simulation fails, the audit trail up to that
point is still written.

---

## What is implemented

Coverage is generated from the code, not hand-maintained:

- **[NECB_COVERAGE.md](docs/NECB_COVERAGE.md)** — every
  article each rule domain declares, with its status and its gaps. The filename
  is retained for continuity with the pre-R6 evidence record.
- **[NECB_8_4_COVERAGE.html](docs/NECB_8_4_COVERAGE.html)** —
  Section 8.4 article by article, down to sentence and clause text, showing
  where each is applied in the code. One collapsible part per edition, each in
  its own article numbering — 2020's 8.4.4 is the reference building where
  2025's is the EUI path, so nothing is renumbered across editions.

As generated today, the rollup reports (the coverage document itself opens
with this table, then a collapsible section per edition in that edition's own
article numbering):

| | NECB 2020 | NECB 2025 |
|---|---|---|
| Implemented | 63 | 65 |
| Partial (warns every run) | 27 | 28 |
| Not implemented (warns every run) | 4 | 4 |
| Satisfied by construction (clone) | 3 | 3 |
| Host / other-package scope | 12 | 12 |
| Field / document verification (modeller scope, does not warn) | 10 | 10 |
| **Total entries** | **119** | **122** |

Counts are per-edition rows, and coverage is declared **per sentence** where
the underlying work distinguishes sentences — so one article can contribute
several rows. The not-implemented rows are individual *sentences* — the
multi-energy capacity ratios (heating (5), cooling (4)) and two supply-air fan
clauses (8.4.4.18.(5)-(6)) — not whole articles; every article is at least
partially implemented.

Every partial and not-implemented entry **warns on every run** and appears in the
audit, so nothing in this list is hidden from a reviewer. These counts come from
the coverage document itself — follow the link for the current figures and, more
usefully, for each partial article's specific gap.

---

## Decisions and assumptions

Where the code needs interpreting, the interpretation is written down rather than
buried in the source. **142 decisions** are recorded in
**[necb_decisions.md](docs/necb_decisions.md)** — 85 of them
active at runtime, tagging the audit entries they govern.

A decision records what the code says, how we read it, what we rejected, and why.
They cover things such as which reference system a given proposed system maps to,
how the auxiliary-fuel election is decided for a heat pump, and how purchased
energy is represented.

The HTML report's **"Decisions and assumptions applied"** appendix lists the ones
that actually fired in *your* run — so a reviewer sees the judgement calls that
affected this building, not all 142.

---

## Questions this tool does not decide

Some questions the Code does not answer, and some it answers in a way this
tool does not yet meet. Neither is ours to REINTERPRET, so both are written
down rather than resolved quietly — but a tool gap is still ours to FIX, and
the status table below says which is which.

They are listed in
**[NECB_AHJ_QUESTIONS.md](docs/NECB_AHJ_QUESTIONS.md)**, each entry naming
what the question is, who established it, what this tool does in the meantime,
and where you meet it in a run. Entries carry one of FOUR statuses, and only
the first two need an **authority having jurisdiction**:

| status | what it means |
|---|---|
| `referral` | the acceptable-solution text does not decide the question, so no tool can |
| `alternative-solution` | the text DOES decide it and this tool does not comply; an authority can accept that only as an explicitly identified non-conforming substitution |
| `ruled` | settled against the text; no authority needed |
| `tool-gap` | implementable, so it is a defect to close — never an interpretation |

That distinction is the point of the register. Calling a tool gap an
ambiguity would launder a defect as a question for someone else, and twelve
decisions Sol audited were rejected as referrals for exactly that reason.

**Sixteen of them change what a run reports: AHJ-1, AHJ-2, AHJ-3, AHJ-7,
AHJ-10, AHJ-11, AHJ-12, AHJ-14, AHJ-15, AHJ-16, AHJ-22, AHJ-25, AHJ-26,
AHJ-28, AHJ-32 and AHJ-33.** Where they apply,
the verdict is still reported, marked as not a determination, and the report
names what your authority must accept:

```
  *** NOT A CODE-COMPLIANT DETERMINATION ***
  2 question(s) in the AHJ register (AHJ-1, AHJ-3) were raised by this
  run's modelling choices and require approval before the comparison above
  can support compliance. It is INFORMATIONAL only and is not evidence of
  compliance.
  Governing: 8.4.4.9.(5); 8.4.4.9.(6)
    - Hot Water Loop

  CONDITIONAL: the authority having jurisdiction must accept the conditions
  below. Each says whether it is an ALTERNATIVE SOLUTION — the text decides
  the requirement and this tool does not meet it — or an INTERPRETATION the
  text does not settle.
    - AHJ-1 (alternative-solution): a single-fuel reference is a
      NON-CONFORMING substitution — an ALTERNATIVE SOLUTION, which
      the text DECIDES and this tool does not meet — accepting it
      means accepting an explicitly identified non-conforming
      substitution. Applies to: Hot Water Loop — what the
      reference's final heating equipment carries is NOT established
      by this tool
    - AHJ-3 (referral): whether 8.4.4.9.(6)(d) permits more than one
      boiler — an INTERPRETATION the acceptable-solution text does
      not settle. Applies to: Hot Water Loop — whether that
      conflicts with the boiler-count sentence is NOT established
      here

  VERDICT: COMPLIANT - INFORMATIONAL, AND CONDITIONAL ON APPROVAL BY THE
           AUTHORITY HAVING JURISDICTION
  (NECB 2020, Division B, Article 8.4.1.2; see docs/NECB_AHJ_QUESTIONS.md)
```

**The other eighteen never make a run conditional, and not all of them reach
you at all.** The register's status column says which: `no` where the question
does not bear on a run's outcome, `not yet` where its runtime treatment is still
being established. Read it rather than assuming a listed question surfaces.
Three of them, AHJ-29, AHJ-30 and AHJ-31, still change the outcome another way:
they are tool gaps that WITHHOLD the determination altogether (no determination,
exit 6), because the reference they would compare against cannot be built.

One caution it states against itself: where an entry says the underlying
decision is audited, that means the modelling action is recorded — it does NOT
mean the audit tells you an authority's approval is wanted. AHJ-1, AHJ-2,
AHJ-3, AHJ-5, AHJ-7, AHJ-10, AHJ-11, AHJ-12, AHJ-14, AHJ-15, AHJ-16,
AHJ-22, AHJ-25, AHJ-26, AHJ-27, AHJ-28, AHJ-29, AHJ-30, AHJ-31, AHJ-32,
AHJ-33 and AHJ-34 are cited in product output today. AHJ-5 and AHJ-34 are
settled RULINGS that explain why a choice was made rather than a condition on it.

The HTML report carries the same thing as a **CONDITIONAL — AHJ APPROVAL
REQUIRED** badge beside the pass/fail badge, so it travels with the submission.
`report.json` carries it as `compliance_determination`, with the conditions and
what follows if approval is not given.

The report also carries a **"Code questions referred to an authority"**
appendix, beside the decisions appendix, listing EVERY disposition the run
applied — not only the ones that made it conditional. A `ruled` row records a
judgement call that is settled; a `tool-gap` row records a requirement this
tool does not implement, which you need to know even though it changes no
verdict. Each row states its bearing on the verdict rather than leaving you to
work it out from the status.

The commonest case today is a **proposed heating plant using two fuels**: the
Code requires the reference building to carry both in the same capacity ratio,
and this tool elects one energy type at SELECTION and computes no ratio. What
the reference ends up carrying is not established by that election. Where the
plant is hydronic there is a further
question the text does not resolve — how a two-fuel ratio can be represented
when each simulated boiler has one fixed fuel. The exit code is unchanged for
these runs; the qualification is in the verdict, not the status code.

---

## Known limits

Stated plainly, because a compliance tool that hides these is worse than useless:

- **It does not make a model compliant.** It checks and explains.
- **A model must be simulate-able and NECB-tagged** before it can be checked —
  see exit 3 above.
- **`--quick` is never a determination.** Article 8.4.1.2 requires a simulated
  year.
- **Your model must say how many above-ground storeys it has.** The count
  selects the reference system — Table 8.4.x.7.-A assigns a General Area
  building System 3 at two storeys and System 6 at three — so this tool will
  not assume it. A run stops, naming the omission, when the model declares no
  **Standards Number of Above Ground Stories** on the Building AND has no
  **BuildingStory** holding a space at or above grade. Either source satisfies
  it. `--storeys N` remains a deliberate override, and where it contradicts a
  count the model declares, the run says so and the override wins. This used
  to default silently to one storey, so a multi-storey model missing the field
  was compared against the wrong reference building and the result still read
  as a determination.
- **Multi-energy capacity ratios (8.4.4.9.(5) / 8.4.4.10.(4)) are not
  modelled.** A plant drawing on more than one energy source is elected into
  ONE energy type at selection, and no capacity ratio is computed. What the
  reference's final equipment carries is a separate question the tool does not
  establish — an adopted plant has been measured keeping BOTH proposed fuels, a
  replaced one carries only the elected fuel, and some variants need no boiler
  at all.
- **No article is wholly unimplemented.** Four individual *sentences* are —
  the multi-energy capacity ratios (8.4.4.9.(5) and 8.4.4.10.(4)) and two
  supply-air fan clauses (8.4.4.18.(5)-(6)) — and each is named as its own row
  in the coverage document and warns on every run.
- **Seven requirements are verified outside the model**, not by it — the
  whole-building air-leakage test (3.2.4.1, 3.2.4.2), service-water piping
  insulation and heat trace (6.2.3.1, 6.2.4.3), fixture flow limits (6.2.6),
  radiant space-temperature control, and the choice of climatic data set. These
  are code requirements on the *building*; an energy model has nothing to
  inspect. They are declared on every run so a reviewer sees them accounted for
  rather than absent.
- **Vintages 2020 and 2025 only.** 2011–2017 are not supported.
- **Costing is off unless you supply priced data.** The installer ships no
  priced cost tables; `--costs-csv` takes your own.

The full, current list — including every partial article's specific gap — is in
the coverage documents linked above. They are regenerated from the code and
checked in CI, so they cannot drift from what the software actually does.

---

## Sample models

The installer includes worked examples in `samples\`: one building with ten
different HVAC systems, plus six cases chosen to show the reference-building
rules doing something visible — purchased heating becoming a gas-fired boiler,
the storey count changing which reference system is selected, a staged
mixed-fuel plant, and the heat-pump auxiliary-fuel election.

Each is described in `samples\README.txt` with the article it exercises.

---

## Architecture

The product is one Python distribution, `canmet-btap` (import package `btap`),
with five subpackages and one-way dependencies:

| Subpackage | Responsibility |
|---|---|
| `btap.audit` | shared audit log and article-coverage evidence; SDK-free |
| `btap.modeling` | generic OpenStudio model authoring, geometry, constructions, and HVAC topology builders |
| `btap.costing` | capital costing and the licensed-data boundary; priced data is runtime-injected, never redistributed |
| `btap.codes` | code families (`btap.codes.necb` — NECB 2020/2025): rules, reference-building pipeline, determination, coverage, report, and CLI |
| `btap.simulation` | local EnergyPlus execution and the HBIX remote backend |

The former product Ruby gems were retired by D-84. Ruby remains only in
`legacy_pin/` and `verification/oracle/` to run the pinned
`openstudio-standards` oracle; it is verification infrastructure, not a second
product implementation. [docs/README.md](docs/README.md) explains the decision
and evidence registers.

---

## Working on the code

See **[docs/DEVELOPERS.md](docs/DEVELOPERS.md)** — the package contract,
requirements, devcontainer, MCP configuration, test suites, frozen scenarios,
and live-oracle gates.
