# NECB questions referred to an authority, and gaps recorded beside them

**AUTHORED, not generated.** One entry per Code question this implementation
cannot answer from the acceptable-solution text, plus the closed and
tool-side dispositions that were considered and rejected as referrals — kept
so the register shows its own reasoning rather than only its conclusions.

phylroy's standing direction (2026-10-07): where Claude, Sol and Fable cannot
reach a solution *after real effort*, the tool emits a conditional result
naming the AHJ approval required rather than stalling the work. Questions
needing deeper thought by the NECB committees go to the AHJ by this route.
This file is the register that direction assumed existed; it did not, and the
first entries were recovered from `.reviews/` correspondence, which is
gitignored and therefore not a record.

## What each status means

A `referral` is ONLY for a question the acceptable-solution text does not
decide. Three other statuses exist so that settled and fixable things cannot
sit in the active set and make it look larger than it is — Sol's `122`
blocker 4 found exactly that, with two of the first six entries violating the
contract this file had just stated:

| status | meaning | sets a run conditional? |
| --- | --- | --- |
| `referral` | the text does not decide it; an authority must | yes, where it is reachable |
| `alternative-solution` | the text DOES decide it and we do not comply; an authority can accept it only as an explicitly identified non-conforming substitution | yes |
| `ruled` | settled against normative text; no authority needed | no |
| `tool-gap` | implementable; a defect to close, NOT an interpretation | no |

## Which editions an entry affects

The `editions` column lists the CODE IDS an entry applies to, explicitly —
`necb2020`, `necb2025`, both of them comma-separated, or `unverified` where it
has not been checked per edition.

**It never says "both", and never a collective noun.** An authority reading
this has to know WHICH code their project is under, and a word like "both"
stops meaning anything the moment a third edition is registered — every entry
would silently read as covering an edition nobody checked it against. The code
id is this repository's one public selector, so it is what the column carries.
The vocabulary is `code` and `edition`; "vintage" is retired everywhere here.

A listed id is asserted only where it was ESTABLISHED, not assumed. For AHJ-1 to
AHJ-3 Sol fetched both editions and reported 8.4.4.9 and 8.4.5.9 word-for-word
identical in the governing sentences. For AHJ-7 the codes service states the
chiller defect is "identical in NECB 2020 (8.4.5.5-C) and 2025 (8.4.6.5-C)".
For AHJ-8 it gives per-edition counts, "140 A and 163 B marks per edition", and
both editions' shipped tables were inspected here. AHJ-9's vintage-match
verdict is `identical` for both.

**Adding an edition means revisiting this file.** A new code id does not
retroactively join any entry's list, and `unverified` is the correct value for
an entry nobody has checked against it. `test_ahj_register.py` validates every
listed id against the editions actually registered under
`src/btap/codes/necb/data/`, so a typo or a retired id fails rather than
quietly misinforming a reader.

AHJ-10 to AHJ-16 came from the decision-log audit and were `unverified` when
first written, because the decisions they derive from carried no edition
applicability of their own. **Sol's `126` edition-verified all of them against
both texts**, which is why their rows above now read `necb2020, necb2025`; the
sentence claiming they are still unverified survived that round and was caught
by Fable's `131` F4. One known asymmetry already matters — Sol
noted NECB 2025 has an exceptional-calculation route at 8.4.2.12 with no 2020
equivalent, which bears on how AHJ-1 could be remedied in one edition and not
the other.

**The decisions now carry the same field.** As of 2026-10-07 every
`docs/decisions/D-NN.md` carries `editions`, and `articles` is nested per code
id — because the same number can name a different requirement in each edition
(`8.4.5.9` is Heating System in NECB 2025 and Fuel-Fired Service Water Heater
in NECB 2020). 98 of 99 decisions hold an `unverified` key: establishing them
means reading each decision against each edition's text, which is open work.
The id grammar was exhausted at D-99 and is now `^D-\d+$`.

Calling a tool gap a referral would launder a defect as an ambiguity. Sol
listed twelve decisions in `122` that are tool or data gaps for exactly that
reason, including D-92's variable-speed reference pumps, which are a plain
nonconformity with 8.4.x.9.(6)(e).

| id | article | status | editions | sets a run conditional |
| --- | --- | --- | --- | --- |
| AHJ-1 | 8.4.x.9.(5)(a)/(b) | alternative-solution | necb2020, necb2025 | yes — `compliance_determination: conditional` |
| AHJ-2 | the annual-energy basis 8.4.x.13.(2)(g) compares | referral | necb2020, necb2025 | yes, where the (2)(g) comparison is actually made |
| AHJ-3 | 8.4.x.9.(6) cardinality vs a two-fuel ratio | referral | necb2020, necb2025 | yes, where a hydronic plant carries both fuels |
| AHJ-4 | 8.4.2.2.(5) backup exclusion | ruled | necb2020, necb2025 | no |
| AHJ-5 | WSHP source-loop boiler energy counts for (5) | ruled | necb2020, necb2025 | no — but see the PREDICATE DEFECT in the entry |
| AHJ-6 | 8.4.x.9.(4) no oil or propane catalog variant | tool-gap | necb2020, necb2025 | no |
| AHJ-7 | Table 8.4.5.5.-C / 8.4.6.5.-C chiller EIR_FT | alternative-solution | necb2020, necb2025 | yes, where a corrected affected row is used |
| AHJ-8 | Table 4.2.1.6 Note (1) A/B control marks | tool-gap | necb2020, necb2025 | no |
| AHJ-9 | Table A-8.4.3.2.(1)-G and the '12' column heads | ruled | necb2020, necb2025 | no |
| AHJ-10 | Table 8.4.x.7.-B Note (3) corner-block grouping | referral | necb2020, necb2025 | yes, on a corner block above four storeys |
| AHJ-11 | 8.4.x.1.(5) vs Table 8.4.x.7.-B System 5 heating | referral | necb2020, necb2025 | yes, where a heated block is assigned System 5 |
| AHJ-12 | Table 8.4.x.7.-B Note (1) "where present" humidification | referral | necb2020, necb2025 | yes, on a presence CHOICE — not where the topology settles it |
| AHJ-13 | Table 5.2.12.1.-K Path A vs Path B | ruled | necb2020, necb2025 | no — Path B is express; the IPLV check is a tool gap |
| AHJ-14 | boiler/furnace part-load class selection | referral | necb2020, necb2025 | yes, where the row's own default elected the class |
| AHJ-15 | 8.4.x.9.(3) terminal-vs-plant dispatch priority | referral | necb2020, necb2025 | yes, on the System 3/4 branch where (5)(b) does not prescribe it |
| AHJ-16 | 8.4.x.14 N:1 system correspondence | referral | necb2020, necb2025 | yes, on an in-scope transfer decline |
| AHJ-17 | no air-cooled chiller curve is shipped | tool-gap | necb2020, necb2025 | no |
| AHJ-18 | the two-pipe fan-coil surrogate had no plant-side changeover (closed by D-131) | ruled | necb2020, necb2025 | no |
| AHJ-19 | real refrigeration is invisible to classification, teardown and end-use reporting | tool-gap | necb2020, necb2025 | no |
| AHJ-20 | System 5's chilled-water loop is a 7 °C comfort loop | tool-gap | necb2020, necb2025 | no |
| AHJ-21 | the archetype-EUI path applies no capacity increase under sentence (5) | tool-gap | necb2025 | no |
| AHJ-22 | cooling-tower capacity equations replaced by the engine Merkel model | alternative-solution | necb2020, necb2025 | yes, where a reference cooling tower is present |
| AHJ-23 | Table 8.4.x.7.-A residential identity branch | tool-gap | necb2020, necb2025 | no |
| AHJ-24 | no validated absorption-chiller reference catalog or efficiency applier | tool-gap | necb2020, necb2025 | no |
| AHJ-25 | cooling-only plant object: Article 13 heat pump or packaged water chiller | referral | necb2020, necb2025 | yes, where the unresolved identity changes the reference to the Article 13 air-source heat pump |
| AHJ-26 | 8.4.x.9.(3) make-up-air terminal vs fan-coil dispatch priority (System 2/5) | referral | necb2020, necb2025 | yes, on the System 2/5 branch where a make-up-air terminal and a fan coil both serve a zone |
| AHJ-27 | 8.4.x.6.(1)(a)/(2)(a) "one" representing unit, copied plus built blocks | tool-gap | necb2020, necb2025 | no |
| AHJ-28 | 8.4.x.6.(2) purchased chilled water on a DX reference | referral | necb2020, necb2025 | yes, where a district-cooled block is assigned a DX reference system |
| AHJ-29 | 8.4.x.6 purchased energy behind a heat exchanger in a copied block | tool-gap | necb2020, necb2025 | no |
| AHJ-30 | 8.4.x.1.(5) an uncooled block on reference System 2 or 5 | tool-gap | necb2020, necb2025 | no |
| AHJ-31 | 8.4.x.1.(5) conditioning equipment the classifier does not recognise | tool-gap | necb2020, necb2025 | no |
| AHJ-32 | 8.4.x.7.(1)-(3) closest type for mixed or insufficiently classified thermal blocks | referral | necb2020, necb2025 | yes, where the category affects system selection |
| AHJ-33 | interim strict-majority floor-area rule for mixed thermal blocks | referral | necb2020, necb2025 | yes, where incompatible categories select a majority |
| AHJ-34 | 8.4.x.11.(6) 29 °C tower fan cycling while the 5.2.2.9 water-side economizer runs | ruled | necb2020, necb2025 | no |

## AHJ-29 — purchased energy behind a heat exchanger in a copied residential block

**Article.** NECB 2020 8.4.4.6.(1) and (2); NECB 2025 8.4.5.6.(1) and (2),
reached through 8.4.x.9.(2) and 10.(2), as D-114 (1) applies them to a
residential block Table 8.4.x.7.-A copies.

**Status: `tool-gap`, NOT a referral.** The text decides it: the purchased
supply is represented by the Article 6 plant. The tool cannot do that when
the district object is not on the loop the copied block's coils draw on, for
example on a primary loop behind a fluid-to-fluid heat exchanger. Closing it
is implementable. It sets no run conditional.

**Established by.** Fable's review of PR #271 (2026-11-29); phylroy chose
option (a), withholding the determination, in #274.

**Runtime.** cited in `path.py` on the no-determination warning, recorded
when `reference.py`'s end-of-build sweep finds district equipment left on a
plant a copied block retained.

**What the tool does meanwhile.** It completes the diagnostic run and reports
energies, but returns NO DETERMINATION (`compliant = null`, exit 6), the
GroundFCfactorMethod precedent: a verdict would rest on a reference that
still buys district energy.

**To close it.** Follow the supply through the heat exchanger to the loop
that carries the district object, and replace it there, checking first that
the primary loop serves nothing the reference keeps for another reason
(another block, service water, process).

---

## How often a run is conditional, measured

**74% of the frozen corpus — 32 of the 43 scenarios carrying an audit — would
return a CONDITIONAL determination if run annually.** Re-measured 2026-10-14
after the Phase E re-freeze by resolving every `ahj` citation in every frozen
audit against this register's own statuses. Conditional-id counts are by unique scenario:
AHJ-15 on 16, AHJ-14 on 15, AHJ-1 on 11, AHJ-3 on 4, AHJ-22 on 3, AHJ-10,
AHJ-12 and AHJ-16 on 2 each, and AHJ-2 and AHJ-7 on 1 each.

The earlier measurements remain historical: 69% (25 of 36) on 2026-10-08 and
76% (29 of 38) on 2026-10-09. The current corpus has five more audit-bearing
scenarios. Phase E's new AHJ-7 and AHJ-22 disclosures add one newly conditional
scenario, `corpus-none-15-general-3storey`; their other frozen witnesses were
already conditional for independent choices.

One caveat on the comparison, since the number is cited elsewhere: re-running
this method over the PRE-D-101 baselines gives 24 of 36 (67%), not the recorded
25 of 36, differing by one AHJ-15 scenario. So the 69% figure is not exactly
reproducible by the method described here — either it was measured slightly
differently or a later change moved one scenario without the figure being
updated. The 76% above IS reproducible: resolve every `ahj` token in every
`verification/scenarios/baselines/*/audit.json` against
`btap/codes/data/ahj.json`, and count a scenario conditional when any resolved
status is `referral` or `alternative-solution`.

Before AHJ-14 and AHJ-15 were wired it was roughly a third. The jump is not a
regression: both questions were always live, and wiring them only made the
disclosure visible. Sol ruled in `128` that frequency is NOT a reason to
suppress a referral — the gap is common because the Code commonly requires
equipment without electing which of its published options that equipment takes.

**But the number is worth phylroy's attention, because it is a product fact
rather than a normative one.** AHJ-14 fires on every ordinary fuel-fired
boiler or furnace and AHJ-15 on every System 3/4 one-unit-per-block topology,
so an ordinary gas-baseboard office is conditional. A reviewer who sees the
label on nearly every submission may learn to disregard it, which would cost
the cases where it means something specific to that building — AHJ-1's
non-conforming substitution, for instance.

Nothing here suppresses anything. The open question is PRESENTATION, which is
phylroy's call and not Sol's: whether the report should distinguish a
STRUCTURAL question that applies to a whole class of buildings from a
BUILDING-SPECIFIC one that applies because of what this submission contains.
That would preserve the label's discriminating power without hiding a single
question. It is not implemented.

## AHJ-1 — a single-fuel reference is a NON-CONFORMING substitution

**Article.** 8.4.4.9.(5) with 8.4.4.9.(6); 8.4.5.9.(5) with 8.4.5.9.(6).

**The requirement, and why we do not meet it.** Sentence (5)(a) requires the reference heating capacities
to match the ratio of the proposed building's capacity allocation per energy
type, and (5)(b) requires the proposed operating schedule and priority of
use. Sentence (6) independently bands the reference hydronic plant's boiler
count: (6)(b) "one single-stage boiler" at or below 176 kW, (6)(c) "two
boilers of equal capacity" or one two-staged boiler to 352 kW, (6)(d) "a
boiler that is fully modulating" above. Every simulation boiler object
carries ONE fixed fuel. The acceptable-solution text does not say how a
two-fuel ratio is to be represented inside those cardinality constraints, and
Sol confirmed on fetched normative text that (6) nowhere says it replaces (5),
nor (5) that it overrides (6).

**Established by.** Sol `110`, `112`, `119`, `120`; Fable `117`, `118`. Sol
fetched both editions through the codes MCP; Fable reproduced the
implementation's behaviour with code.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** It elects ONE energy type for the reference
SELECTION and computes no capacity ratio, so it satisfies neither clause of
(5). What the reference's FINAL equipment carries is a separate question this
tool does not establish — the selected variant may REPLACE the proposed plant
with a newly built one of the elected variant, tear it down and not rebuild it
where the variant needs no boiler, or stage it by role blind to fuel. It says
so: an UNRESOLVED audit warning per serving system, `8.4.x.9.(5)` held at
`not_implemented`, and the run's determination set to `conditional` naming
this question.

**`adopted` was removed from this list on 2026-10-09**, and the removal is a
finding rather than an edit. An AHJ-1-cited choice is a block whose heating was
collapsed to ONE energy type, and such a block is always an `action == "build"`
assignment: `_finalize` returns before the election and this disclosure for a
`copy_proposed` block, so a retained block raises no AHJ-1 question at all. The
only measured adoption was an all-`copy_proposed` residential service with
ZERO AHJ-1 records, which Sol's `143` refused as evidence for this entry, and
after D-101's plant-ownership split a built block cannot reach the proposed
plant either. No conformance check exists that would let one. So `copy_proposed`
CAN retain a proposed plant — that statement stands on its own and is tested —
but it is not an outcome of the question this entry asks.

**Status: `alternative-solution`, not `referral`.** Sol's `122` corrected my
framing: (5)(a) says the capacities "shall match the ratio", so whether one
elected fuel may stand in is NOT an open reading — the text decides it, and
this tool does not comply. An authority can accept the comparison only as an
explicitly identified non-conforming modelling substitution. The runtime
condition says exactly that.

What remains a genuine `referral` is the narrower question in AHJ-3: how a
two-fuel ratio may be REPRESENTED on a hydronic plant given (6)'s cardinality
bands. That one the text does not resolve.

**D-90 folds in here.** Sol's `122`: the primary/secondary role assignment
that decides which fuel survives staging is part of this question, not a
separate one. Computing the allocation, recognising roles and verifying the
ratio remain tool-side work; only the irreconcilable equipment and cardinality
shapes are referrals.

**Not a candidate for a tool-side fix of the election.** Sol ruled that no
single-fuel basis — fossil-first cascade, capacity-dominant, lead-fuel or
annual-dominant — satisfies (5)(a). A capacity-dominant election was built,
measured and abandoned for that reason (`118`). Computing the ratio and
verifying it IS tool-side work and is not excused by this entry.

## AHJ-2 — the annual-energy basis (2)(g) compares, and an irreconcilable Article 13 case

**Article.** 8.4.4.13 and Table 8.4.4.13; 8.4.5.13 and its table; with
8.4.x.9.(5).

**Status: `referral`** — the acceptable-solution text does not decide this question.

**NARROWED by Sol's `126`.** Article 13 and Article 9 operate CONCURRENTLY —
Article 13.(2)(f) bases terminal and auxiliary capacity on the peak load *and*
the requirements of Subsections 8.4.1, 8.4.2 and 8.4.4/8.4.5, and Article 13
nowhere says Article 9 ceases to apply. So the referral is not "which article
wins". Two independent live branches remain: the ANNUAL-ENERGY BASIS, because
13.(2)(g) says "largest annual energy use" and a 33% share without saying
whether the comparison is source/input energy or delivered heat and Division A
defines consumption only at the whole-building aggregate; and an actual
IRRECONCILABLE case where Article 13.(2)'s mandated capacities cannot satisfy
(5)'s ratio. **The 33% proviso does not authorise a structural single-fuel
fallback.**

**The ambiguity.** 8.4.x.7.(4) sends heat-pump thermal blocks to Article 13
for the reference system type. Article 13 controls the ASHP topology, its
capacity and operating limits, the terminal/auxiliary capacity, and the
terminal/auxiliary energy-type election in (2)(g). Clause 13.(2)(f) expressly
incorporates Subsections 8.4.1, 8.4.2 and 8.4.4/8.4.5. Sol ruled on fetched
text that there is NO wholesale supersession and the two operate
concurrently — but whether an irreconcilable capacity-allocation case is
governed by Article 13's specific prescriptions or by (5) still needs an
authority where the two cannot both be satisfied.

**Established by.** Sol `119`, `120`, narrowing his own earlier "expressly
unresolved".

**EXTENDED 2026-10-07 to cover D-52's own assumptions**, which Sol's `122`
audit identified. Clause (2)(g) says "largest annual energy use" and does not
define the energy BASIS; D-52 reads it as delivered heat. Nor does it supply a
fallback: D-52 uses a structural fuel proxy when the heat-pump share is at or
below the 33% proviso or when annual data are absent. Both are local choices
the article does not make.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** The (5) disclosure runs on the heat-pump
path as well as the structural one, and says the allocation is NOT VERIFIED.
It does not claim the auxiliary election eliminates electric reference
heating, which was a false statement it used to make. The (2)(g) election
itself proceeds on delivered heat, audited, and falls back to the structural
proxy with its own audit entry — so the choice is visible per run, and it
SETS THE RUN CONDITIONAL wherever the (2)(g) comparison is actually made. It
does not where there is no annual data to compare, which is a mode limitation
rather than a question an authority can settle.

## AHJ-3 — whether 8.4.4.9.(6)(d) permits more than one boiler

**Article.** 8.4.4.9.(6)(d); 8.4.5.9.(6)(d).

**Status: `referral`** — the acceptable-solution text does not decide this question.

**The ambiguity.** (6)(b) says "one single-stage boiler" and (6)(c) says "two
boilers of equal capacity"; (6)(d) says only "a boiler that is fully
modulating". Sol searched for a singular/plural interpretation rule and an
Appendix A note and found neither, so whether additional boilers are
forbidden above 352 kW is not established by the text.

**Established by.** Sol `119` section C, correcting his own earlier
"conflict across every band" as too categorical.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** The (6) coverage gap states that the
applicable subclause is not established at selection time and claims none.

**Where a reader meets it.** Since D-101, AHJ-3 has its OWN audit record,
targeted at the hydronic PLANT and emitted once per plant however many serving
systems draw on it — `UNRESOLVED: ONE hydronic heating plant carries every
energy type the serving systems use`, citing the (6) sentence alone. It used
to ride on AHJ-1's allocation entry under one plant-keyed dedupe, which could
not express one plant carrying two service sets: AHJ-1 follows each proposed
heating service and allocation choice, AHJ-3 follows the plant. In the
conditional determination the two therefore appear as separate conditions, the
AHJ-1 ones naming their affected thermal blocks and the AHJ-3 one naming the
plant (Fable, `158` F7).

## AHJ-4 — the 8.4.2.2.(5) backup-equipment exclusion

**Status: `ruled`. Does not set a run conditional.**

**Article.** 8.4.2.2.(5); 8.4.2.2.(5) in the 2025 edition.

**RULED by Sol on fetched text. No referral needed.** Sol ruled on fetched text that the exclusion
requires controls ensuring the backup operates ONLY when the primary is not
operating, and that `SequentialLoad` does not establish that condition: it
permits the secondary to run while the primary is saturated. Device names,
supply order and the word "Secondary" are not qualifying controls. A project
with an explicit mutually exclusive interlock could qualify, but the modeller
must supply that control evidence. Recorded here because it was raised as a
possible referral and is not one.

**Runtime.** not cited — `reference.py` records the ruling in a DOCSTRING, which is prose and not a citation. The backup equipment is modelled as the text requires, so no runtime choice is disclosed.


## AHJ-5 — a water-loop heat pump's source-loop boiler IS an energy type

**Article.** 8.4.2.2.(5); 8.4.x.9.(5); 8.4.x.13.(1); Appendix note
A-8.4.x.13. Per-edition citations are in the register's provenance for
Sol's `126`.

**Status: `ruled`** — settled; no authority is needed.

**THE RULING, and the DEFECT it exposes.** Sol's `126` settled this against
fetched text: Division A defines a primary system as equipment converting
electricity or fuel to heating and distributing it to secondary systems,
giving boilers as the example, and the Article 13 Appendix definition says a
water-loop heat-pump system's source loop may include an auxiliary heat source,
"e.g. a boiler". Article 13.(1) routes that case back to Table 7-A and does
not exclude Article 9.

So electric compressors and an active fuel-fired source-loop boiler are TWO
energy types used by the heating service set, and 8.4.x.9.(5) fires. In Sol's
words: **"classifying only the group-local compressor fuel and ignoring the
source-loop heat is a predicate defect."**

This entry therefore stops being an open interpretation and becomes a named
TOOL DEFECT with a settled answer. It is not a `tool-gap` entry because the
Code question had to be decided first and now is; the fix is to make the
classifier count the source plant's fuels for the blocks it actually serves.

**The one exclusion.** 8.4.2.2.(5) can exclude a genuinely redundant source
whose controls operate it ONLY when the primary is not operating — the same
mutually-exclusive-controls test AHJ-4 settled. A normal source-loop boiler
that runs while compressors run does not qualify.

**Was the hole.** Until `126` this entry said NOTHING fires for that shape and
called it a hole rather than a disposition. That is now HISTORY, not present
behaviour: the ruling landed, the predicate is fixed, and the disclosure
fires.

**The original observation.** In sample 09 `classify` types the `Heat Pump Loop` as
hot-water with NaturalGas, while every WSHP group's heating energy types read
`['Electricity']` alone. The proposed system therefore draws gas at the loop
boiler and electricity at the compressors, and whether the loop boiler is an
energy type "used by the heating system" for (5) is a scoping question the
text does not settle.

**Established by.** Fable `117` O2.

**Runtime.** cited in `reference.py`.

**What the tool does now.** `service_set_heating_fuels` adds the source-loop
plant's fuels to the group's service set, so 8.4.x.9.(5) is disclosed as
UNRESOLVED once per affected serving group. MEASURED on frozen sample 09: its
warnings went from 55 to 60 and twelve serving groups now disclose. The
8.4.2.2.(5) backup exclusion is not detected, so a genuinely standby boiler is
OVER-disclosed.

## AHJ-6 — the catalog offers no oil or propane variant

**Status: `tool-gap`, NOT a referral.** Sol's `122`: (4) says identical energy type and Division A requires the same energy sources, so this is a catalog defect to close. It is recorded here because it was raised as a referral and is not one.

**Article.** 8.4.4.9.(4); 8.4.5.9.(4); with Division A's building-energy-target
definition.

**The gap.** (4) requires the reference energy type to be modeled as IDENTICAL
to the proposed, and Division A requires the same energy SOURCES for the same
functions. `_reference_energy_type` elects by a cascade returning `'gas'` for
any recognised fossil fuel, so oil and propane both get the GAS catalog
variant — there is no oil or propane variant to get.

**That is a SELECTION fact** (Sol, `125`.1), and the final equipment used to be
configuration-dependent. It is not any more, for a BUILT block. Re-measured on
an oil-fired proposed building on 2026-10-09, both variants give the same
answer: the proposed plant is torn down and the reference carries
`NaturalGas`, whether the proposed system is zonal baseboards or a
hot-water-baseboard PSZ.

The earlier account said the zonal variant ADOPTED the oil plant and kept
`FuelOilNo2`, so a final-fuel mismatch was "real but not universal". D-101
made it universal for a built block: destruction is phased ahead of
construction and every plant surviving teardown is reserved to whatever
retained it, so a built block cannot adopt a proposed plant. A `copy_proposed`
block does still retain its proposed plant and its fuel — a different branch,
and not this entry's subject.

The wording before that — "an oil- or propane-heated building is compared
against a natural-gas reference" — stated the selector's answer as the
reference's, which was a separate error; it happens to describe the current
built-block outcome correctly, but for the reference's reason rather than the
selector's.

Sol ruled the sources stay distinct and that this is a catalog gap, not a Code
reading. Unlike AHJ-1 it IS fixable tool-side by adding the variants, and
belongs here only until that is done. Propane's final outcome has not been
measured; only oil's has.

**Established by.** Sol `110`, confirmed against fetched text in `121`
blocker 2.

**Runtime.** not cited — the shortfall is declared in COVERAGE — 8.4.x.9.(4) is held at `partial` — and no runtime choice turns on it, because the catalog simply has no oil or propane variant to choose.

**What the tool does meanwhile.** 8.4.x.9.(4) is held at `partial` and the
collapse is stated in its coverage gap. It does NOT currently set the run's
determination to conditional, because the fix is implementation rather than
interpretation.

## AHJ-7 — three published chiller EIR_FT rows are arithmetically wrong

**Article.** Table 8.4.5.5.-C (NECB 2020); Table 8.4.6.5.-C (NECB 2025).

**Status: `alternative-solution`** — the text DOES decide it and we do not
comply. Sol's `126`: the printed coefficients are unambiguous, although
defective, so using suspected corrected values DEPARTS from the published
acceptable solution and needs approval when an affected row is used. It was
previously filed as a `referral`, which was wrong — there is no ambiguity in
the text, only an error in it.

**The requirement, and why we do not meet it.** THE DEFECT IS IN THE PUBLISHED
CODE, not in our extraction.
Three electric-chiller EIR_FT rows fail the AHRI 550/590 rating-point
normalization, which requires EIR_FT = 1.0 at 44 °F chilled water with 85 °F
condenser water or 95 °F condenser air:

| row | coefficient | printed | evaluates to | suspected correct |
| --- | --- | --- | --- | --- |
| Water-cooled Scroll | d | -0.0128136 | 0.018 | -0.00128136 |
| Water-cooled Reciprocating | b | -0.0882156 | -2.49 | -0.00882156 |
| Air-cooled Screw | a | 0.013545636 | 0.88 | 0.13545636 (approx; fit 1.005) |

All three look like a single misplaced decimal place. A rating point of 0.018
means a chiller drawing under two per cent of its rated power, and -2.49 is
not physically interpretable at all. The codes MCP flags this itself as a
`known_issue`, says the rows are "transcribed faithfully from the printed
NECB", states that "the defect is in the source publication, not this
database", that it is identical in both editions, and advises: "Do not use the
Water-cooled Scroll/Reciprocating or Air-cooled Screw EIR_FT rows without
correction; verify each polynomial at its rating point before use."

**Why an authority must weigh in.** Complying literally with the printed
coefficient produces an absurd result; using the corrected coefficient departs
from the text as published. Neither is a calculation a tool can be said to
have got right, and the choice changes modelled chiller energy. A project
relying on either needs its authority to accept which reading applies.

**Established by.** The codes service's own errata
(`services/codes/docs/errata-necb-chiller-eir-ft.md`), surfaced in the
`known_issue` of the archived payload at
`necb2020/provenance/vintage_match/8.4.5.5.-C.result.json`. Recovered into
this register on 2026-10-07 after phylroy recalled that table errors had been
found in an earlier session; they were recorded in provenance and in the
vintage-match verification, but not as an AHJ-weighable question.

**Runtime.** cited in `efficiency.py`.

**What the tool does meanwhile.** It ships the CORRECTED values for two of the
three rows, and the manifest provenance records that it does so and why: "the
water-cooled Scroll and Reciprocating rows agree only after the codes
service's own published errata for those two rows ... so the misprint is the
printed source's and the shipped curve already carries the corrected value".
That is a documented deviation from the printed Code, which is the defensible
choice and still a deviation.

**VERIFIED 2026-10-07 by evaluating the shipped surfaces, not by reading the
provenance.** Every water-cooled EIR_FT curve hits the AHRI rating point
(44 °F leaving chilled water, 85 °F entering condenser water), in both
editions:

```
  WaterCooled_Reciprocating_EIRFT   0.9999    printed coefficient gives -2.49
  WaterCooled_Scroll_EIRFT          0.9983    printed coefficient gives  0.018
  WaterCooled_Screw_EIRFT           0.9964
  WaterCooled_Centrifugal_EIRFT     0.9953
```

So the corrections are genuinely in the product data, and the two rows the
erratum names would be unusable without them.

**The Air-cooled Screw row does not reach us, because no air-cooled chiller
curve is shipped at all.** That answers the erratum for this entry; the
absence itself is a separate `tool-gap` and is now **AHJ-17**, because one
entry cannot carry a referral and a tool gap under one status without making
the taxonomy untruthful (Sol, clearance review of be2118d).

**Runtime disclosure closed in Phase E.** A water-cooled scroll or
reciprocating chiller now cites this entry when the corrected EIR_FT curve is
installed. The report therefore names the alternative solution and makes that
run conditional on acceptance of the corrected coefficient.

## AHJ-8 — Table 4.2.1.6's A and B control marks are not carried at all

**Article.** Table 4.2.1.6 and its Note (1), both editions.

**Status: `tool-gap`, NOT a referral.** The Code is clear; we do not carry what
it requires. Recorded here because the codes service warned about exactly this
consumer shape and nothing in this repository had picked the warning up.

**What the Code requires.** Note (1) defines the nine control columns' marks:
controls marked `X` must ALL be implemented, and **at least one `A` and at
least one `B` must also be**. The service's `known_issue` on this table says so
and names the consequence: "a consumer that keeps only 'X' silently drops the
A/B group requirements (140 A and 163 B marks per edition)".

**We are that consumer.** `tables/daylighting_controls_4_2_1_6.json` reduces
the nine columns to two fields, `sidelighting` and `toplighting`, with only two
states, and its own evidence strings name only the two cell kinds it read:

```
'required'      186   evidence: "Table 4.2.1.6 cell 'X'"
'not_required'    12   evidence: "Table 4.2.1.6 cell '-'"
```

No `A` or `B` value appears anywhere in either edition's shipped table.
Nothing in `btap/codes/necb/lighting/` implements an A/B group rule, and the
data could not support it if it tried.

**Established by.** The codes service's own `known_issue` on Table 4.2.1.6
(`services/codes/docs/known-limits-necb-4.2.1.6.md`), archived at
`necb2020/provenance/daylighting_controls_4_2_1_6.result.json`; the omission in
our shipped data and the absence of any A/B rule in product code were verified
here on 2026-10-07, after phylroy asked for the table errata to be surfaced.

**Coverage says `implemented`.** Both editions claim `4.2.1.6.` as implemented,
with `how` text describing only the lighting-power-density values. The article
also carries the control columns, and the id is prefix-matched, so the claim
reaches them. That is an overclaim of the same shape this register's first six
entries were created for.

**Runtime.** not cited — there is nothing to cite: the tool does not carry Table 4.2.1.6's control marks at all, so no runtime choice is made about them. The absence IS the gap.

**What the tool does meanwhile.** Nothing — and nothing warns. This is a gap to
CLOSE, not a question for an authority: carry the A and B marks, implement
Note (1)'s group requirement, and correct the coverage claim. Until then a
building is not checked against a requirement the Code states plainly.

**Also on this table, and lower severity.** The service flags one space-type
label as OCR-damaged — `Class Il facility(8)` for the printed `Class II
facility`, a capital-I followed by a lowercase-L — and two Space Category
labels as normalised rather than verbatim. Both spellings are present in our
shipped file. Its guidance is to match case-insensitively or normalise
`Il` -> `II`, and to key on Space Type plus LPD when identity matters rather
than on the synthesised category. Whether our lookups do that is unverified.

## AHJ-9 — two table-structure errata with definitive guidance

**Article.** Table A-8.4.3.2.(1)-G and the schedule tables behind
`loads_rules`, both editions.

**Status: `ruled`. No authority needed, and no run conditional.** Recorded so
the register shows it considered these and why they are not referrals.

**A-8.4.3.2.(1)-G's section labels are missing.** The printed schedule divides
into blocks — Occupants, Lighting, Receptacle Equipment, Fans, Cooling System,
Heating System, Service Water Heating — and the service's repair produced no
column to hold the labels, so its 21 rows read as repeated Mon-Fri/Sat/Sun
triples with nothing to distinguish one block from another. The guidance is
definitive: rows 1-3 Occupants, 4-6 Lighting, 7-9 Receptacle Equipment, 10-12
Fans, 13-15 Cooling System, 16-18 Heating System, 19-21 Service Water Heating,
and every sibling table A..K carries the labels in a column. The hourly values
are correct and in printed order.

**The printed table heads both noon and midnight `12`.** Rows are served keyed
by column label, which cannot hold a duplicate key, so the two are served as
`12p` for noon and `12a` for midnight. Both are recovered from the raw
extraction, not inferred.

**Runtime.** not cited — the service hands us the disambiguated form, so the structure is settled before any product code runs and no choice is left to disclose.

**What the tool does meanwhile.** It consumes the service's disambiguated form
as given — `12p`/`12a` as served, and the 21 rows in printed order — and adds
no reading instruction of its own. Nothing verifies either mapping, which is
the risk recorded below.

**Established by.** The codes service's `known_issue` on each table, archived
at `necb2020/provenance/vintage_match/A-8.4.3.2.(1)-G.result.json` and
`necb2020/provenance/loads_rules.result.json`. Surfaced into this register on
2026-10-07.

**Why these are not referrals.** Neither is an ambiguity in what the Code
REQUIRES — the values and their order are known, and the service states them.
They are reading instructions for a consumer of the data. They are recorded
because getting either wrong would silently shift a whole schedule: mapping
the 21 rows to the wrong blocks, or reading `12a` as noon, would move every
hourly profile by twelve hours or attribute one block's values to another.
**VERIFIED 2026-10-07, and both are honoured.** The vintage-match pass
compares `tables/schedules.json` against the MCP payloads for all eleven
schedule tables, the label-less G table among them, and the verdict is
**identical** in BOTH editions with zero differing leaves. Our values therefore
equal the served form, so the 21-row block mapping and the noon/midnight
disambiguation were carried correctly at extraction. No `12p`/`12a` key appears
in our shipped data and no product code reads one; the schedules are stored as
24-value hourly series.

A weaker check was tried first and rejected: flagging occupancy-type rows whose
value at 00:00 exceeds the value at noon. It returns 23 rows, and inspection
shows they are flat 24/7 profiles and legitimately night-occupied building
types, not shifted schedules. It cannot distinguish the two, so it is not
evidence either way. The vintage-match verdict is.

---

# Referrals from the decision-log audit

Sol audited all 60 `runtime`, `data` and `runtime_unwired` decisions against
normative text on 2026-10-07, after phylroy observed that decisions he had
adjudicated might embed readings an authority should weigh in on. Nine needed
referral; the other 51 are text-settled, modelling mechanics, historical
record, or outside NECB interpretation. **Twelve were explicitly rejected as
referrals and named as tool or data gaps** — D-05, D-14, D-22, D-35, D-41,
D-47, D-48, D-49, D-50, D-57, D-92 and AHJ-6 — because calling a defect an
ambiguity would launder it.

**That paragraph is now history.** It used to say none of these set a run
conditional and that wiring them was follow-on work. All seven are wired —
AHJ-2, AHJ-10, AHJ-11, AHJ-12, AHJ-14, AHJ-15 and AHJ-16 — each at the site
that makes the choice, with the narrowing Sol's `126`/`127` established and a
boundary negative for every exclusion. Two of them, AHJ-14 and AHJ-15, reach a
real annual determination in the frozen corpus.

Every one of them, and every `ruled` and `tool-gap` disposition besides, now
reaches a reader through the HTML report's "Code questions referred to an
authority" appendix. Sol's `127` guard 6 asked for it and nothing implemented
it: the renderer read only the conditional reason block, so AHJ-5's fifteen
citations per corpus reached `report.json` and the audit text and stopped there
(Fable's `131` F7). The appendix lists each fired id with its status, what is
unsettled, how many times the run applied it, a link to the first audit entry,
and its bearing on the verdict — stated per row, because a status alone does
not tell a reader whether the verdict moved.

What remains open is EVIDENCE, not wiring — but NOT all for the same reason.
The single explanation this paragraph used to give, that "the annual tier runs
`--quick` and the shapes sit in tiers that stop earlier", was true of ONE of
the four. Measured per id, 2026-10-10:

| id | why it had no determination-reaching artifact |
| --- | --- |
| AHJ-2 | the TIER, as described. Its branch reads the ANNUAL per-zone heating energy to weigh the (2)(g) comparison, and under `--simulate none` the structural `8.4.x.9.(4)` proxy answers instead. Sample 16 run full-year is the witness. |
| AHJ-10 | the SHAPE did not exist. Grouping evidence is recorded only ABOVE four storeys, and the shared `5ZoneNoHVAC` fixture's four perimeter zones each face exactly ONE way (S 152, W 76, N 152, E 76 m², core none), so no corner block existed at ANY storey count. `19-corner-block-5storey` is the witness. |
| AHJ-12 | the SHAPE did not exist. No sample carried humidification and `btap.modeling` builds none, so nothing reached Note (1)'s question at all. `20-humidified-psz` is the witness, and it reaches BOTH branches — the rebuild and the no-control refusal. |
| AHJ-11 | NEITHER. It is **blocked**, not merely unwitnessed — but each blocker has its own scope, and an earlier version of this row overstated them as one universal prerequisite (Sol, `181`). **AHJ-19 blocks every current real-refrigeration witness**: a valid one needs real refrigeration plus genuine low-limit space heating, and refrigeration is invisible to classification, teardown and end-use reporting. **AHJ-20 additionally blocks the demonstrated 2/4 °C archetype**, and no further: its evidence is that a 7 °C comfort loop cannot serve that cooler, while Table 7-A says "all sizes of refrigerated space" and supplies no temperature bound, so nothing establishes that every legitimate heated refrigerated block uses that condition. **AHJ-18 remains a System-5 topology defect** that must close first *if* it prevents the eventual valid reference from completing or conditioning — `130` made that conditional deliberately. Adding another comfort-DX sample cannot witness AHJ-11; claiming all three must close before any witness is possible would need evidence that every legitimate archetype hits AHJ-18 and AHJ-20, which does not exist. |

The distinction matters because "needs a frozen artifact" and "cannot have one
yet" are different states, and the earlier wording made AHJ-11 look like the
first when it is the second.

AHJ-1, AHJ-3 and AHJ-16 DO have one. AHJ-1 and AHJ-3 ride on
`determination-02` (sample 11, full year, Sol's `127`), and AHJ-16 on
`determination-03` (sample 18, full year) — the latter only once D-101 gave
that run a reference building that holds setpoint.

## AHJ-10 — how corner thermal blocks are grouped

**Article.** Table 8.4.x.7.-B, Note (3).

**Status: `referral`** — the acceptable-solution text does not decide this question.

**The ambiguity.** The note says only that blocks are "grouped together based
on facade orientation". D-18 assigns a corner block by largest exterior-wall
area, with a north/east/south/west tie-break. Neither the metric nor the
tie-break is in the text.

**Established by.** Sol `122`, decision-log audit.

**Runtime.** cited in `reference.py`.

**What the tool does now.** It applies D-18's rule — largest exterior-wall
area with an N/E/S/W tie-break — and **the choice IS audited**, since the
metadata handoff landed. `VAVReheat` records structured grouping evidence
(per external zone: the exterior wall area in each compass bin, the elected
facade, the tie-break rule) and `btap.codes` emits the entry citing
Table 8.4.x.7.-B Note (3) with `ahj='AHJ-10'`.

This entry said for one round that the choice was NOT audited, which was true
when Sol wrote `127` and false once the handoff shipped. Fable's `131` F4 caught
the stale sentence. Before the handoff a reviewer could not see which facade a
corner block was given; now the corner block's identity, its facade areas and
the elected facade are all in the audit.

## AHJ-11 — heating in a two-pipe System 5 reference

**Article.** 8.4.x.1.(5) with Table 8.4.x.7.-B, System 5.

**Status: `referral`** — the acceptable-solution text does not decide this question.

**Reachable in the Code, NOT YET EVALUABLE by this tool.** `129` claimed a
coherent refrigerated model completed the full `necb2025` path. Sol WITHDREW
that in `130`: the fixture it rested on established only that four EnergyPlus
runs terminated, and a matched reference probe is thermally invalid despite
completing — 8,760 cooling-unmet hours per zone, temperatures to 41.75 °C
against a 4 °C setpoint. I had repeated the claim here, so it was false on this
surface too.

The truthful statement: the branch is normatively and physically reachable —
`130` identifies the archetype, a medium-temperature cool-storage block with
real refrigeration evaporators plus a low-limit unit heater — but **no coherent
BTAP annual artifact has yet evaluated it.** Three separate tool gaps stand in
the way: AHJ-18 (no plant-side changeover; closed by D-131 since), AHJ-19 (refrigeration invisible to
classification, teardown and end-use reporting) and AHJ-20 (a 7 °C comfort
chilled-water loop that cannot condition a 2/4 °C cooler). None is part of this
ambiguity.

**Narrowed reachability** (`130`): a thermal block selected as refrigerated
space that has GENUINE SPACE-HEATING equipment in addition to its refrigeration
cooling. A cooling-only freezer or cooler does not raise AHJ-11.

**The ambiguity.** A genuine internal tension in the Code, not just in our
reading: sentence (5) requires identical heating presence between proposed and
reference, while the table's System 5 row says heating "None". D-39 retains
heating when the proposed block is heated.

**Established by.** Sol `122`, who called it a genuine internal tension.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** It follows (5) and retains the heating,
audited against both the sentence and the table row.

**Where a reader meets it.** A refrigerated block is selected only where the
caller names its zones: the model cannot express refrigerated space, so there
is an explicit override. Until now it existed on the PYTHON API only, which
meant the reachability stated above was true of `performance_compliance` and
false of `btap-compliance` — every CLI run took the "ASSUMED non-refrigerated"
branch, and a reader of this register met a referral they could not trigger
(Fable's `131` F9). `--refrigerated-zones NAME[,NAME...]` closes that; a tool
gap is a defect, not an interpretation. What remains open is EVIDENCE, below.

## AHJ-12 — "where present" humidification

**Article.** Table 8.4.x.7.-B, Note (1).

**Status: `referral`** — the acceptable-solution text does not decide this question.

**REFRAMED by Sol's `126`.** Note (1) clearly governs the energy SOURCE once
humidification is present in the reference; it does not say whether reference
humidification is present at all. That silence is the live question, not the
source rule. Reachable where a proposed thermal block has humidification and
the selected reference topology does not independently establish presence.

**The ambiguity.** D-55 reads "where present" as requiring reference
humidification wherever the PROPOSED has it. Sol reads the note as fixing the
energy source only for humidification already present in the REFERENCE — a
materially different scope.

**Established by.** Sol `122`.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** It applies D-55's reading, which adds
reference humidification the other reading would not.

## AHJ-13 — Path B is permitted; whether we meet its IPLV is unverified

**Article.** Table 5.2.12.1.-K.

**Status: `ruled`** — settled; no authority is needed.

**The question, and the ruling.** The table supplies both Path A and Path B,
and D-59 elects Path B. Sol's `126` ruled that both are EXPRESS table paths
and Path B is permitted, so electing it needs no authority — the table offering
two compliant paths is not the same as the Code failing to decide.

**What remains is a TOOL-VERIFICATION gap, not a referral.** Path B carries
both a full-load COP and an IPLV. D-59 treats full-load COP plus the reference
curves as the IPLV realisation, and whether the tool actually MEETS Path B's
IPLV has not been verified. Reachable where the reference holds a packaged
water chiller whose applicable Table K row has Path B populated and the tool
selects Path B; rows carrying only Path A present no choice.

**Established by.** Sol `122`, re-dispositioned in `126` against fetched text.

**Runtime.** not cited — the runtime cites D-59 on the `ruling` axis instead. Path B is applied unconditionally, so there is no AHJ-facing choice, and the open question is whether we MEET its IPLV, not which path to take.

**What the tool does meanwhile.** It applies Path B, recorded in D-59.

## AHJ-14 — which part-load class a reference boiler or furnace takes

**Article.** 8.4.x.2/.3 and Tables 5.2.12.1.-N/-O.

**Status: `referral`** — the acceptable-solution text does not decide this question.

**NARROWED by Sol's `126`.** Only equipment for which NO provision elects a
curve class. A purchased boiler is explicitly modulating under Article 6, and
an ordinary boiler above 352 kW is explicitly modulating too — neither is a
referral. What remains: an ordinary non-purchased fuel-fired boiler at or below
352 kW required by 9.(6)(b) or (c), where condensing versus non-condensing is
unresolved; or a fuel-fired furnace where no provision identifies its Part 8
curve class, since 9.(7)'s stage count does not decide atmospheric versus
condensing. Electric equipment is not conditioned.

**The ambiguity.** The Code supplies multiple part-load classes and the
efficiency tables do not select one for the reference. D-89 assumes ordinary
boilers non-condensing and furnaces atmospheric, from LEGACY PRECEDENT rather
than from the text — and the pinned gem has already been caught shipping the
non-condensing curve on every boiler row, so the precedent is weak evidence.

**Established by.** Sol `122`, who added one caution: keep the
purchased-energy case separate, because 8.4.x.6 explicitly specifies a
MODULATING boiler, so there the Code does elect.

**Runtime.** cited in `efficiency.py`.

**What the tool does meanwhile.** It applies D-89's classes, and the purchased
route separately applies the modulating class the article names (D-89's own
scope note).

## AHJ-15 — whether (3) governs dispatch priority at all

**Article.** 8.4.x.9.(3) with 8.4.2.10.(2).

**Status: `referral`** — the acceptable-solution text does not decide this question.

**NARROWED by Sol's `126`.** Only where Article 9.(5)(b) does not already
prescribe the proposed multi-energy priority — where it does, the priority is
carried over rather than chosen. Reachable where the reference selection
requires BOTH secondary-system heating and terminal heating under 9.(3), both
with non-zero capacity serving overlapping demand: concretely the System 3/4
furnace-plus-baseboard topology under D-91's current scope. A shared unit needs
its own analysis and must not silently inherit this predicate.

**The ambiguity.** Sentence (3) specifies terminal and plant CAPACITY, not an
annual dispatch sequence. D-91 selects air-terminal-first dispatch. Other
viable sequences move reference energy by about **48 MWh per year**, which
makes this the largest single unreferred assumption the audit found.

**Established by.** Sol `122`. D-91 remains the interim project ruling.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** It dispatches air-terminal-first per D-91
and audits it. The magnitude is why this entry exists rather than sitting in
the decision log alone.

## AHJ-16 — N:1 system correspondence for hydronic pumps

**Article.** 8.4.x.14 and its Appendix A note.

**Status: `referral`** — the acceptable-solution text does not decide this question.

**The ambiguity.** The note explains multiple pumps WITHIN one proposed
system. It does not address several proposed hydronic systems corresponding to
one grouped reference system, nor the case where no unique correspondence
exists. D-93 and D-97 decline in those cases and retain a simulator default.

**Established by.** Sol `122`, as one combined referral for both decisions.

**Runtime.** cited in `efficiency.py`.

**What the tool does meanwhile.** It DECLINES rather than guessing, emitting an
unresolved warning per affected loop and leaving the simulator default in
place. That is NOT a conservative bound, which this entry previously
claimed: D-97's runtime warning and Sol's `126` both say the retained
default may bias the reference in EITHER direction. Declining to guess is
defensible; calling the result conservative was not.

**Where a reader meets it.** The frozen full-year parity scenario below, and
the Guard-7 history of how that artifact was obtained.

**Guard 7 is MET since 2026-10-09, and how it was unmet is a finding worth
keeping.** Sol's `127` requires one full-year frozen artifact per
approval-required id. AHJ-16 fires on exactly one corpus model, sample 18
(`18-vav-hw-subset-reheat`), and only in the SIZING tier, which reaches no
determination. Driven through a real annual run on 2026-10-08 it reached one —
`conditional`, with AHJ-16 on the Hot Water Loop — so the wiring was sound.

That run was still refused as a baseline, because its REFERENCE building did
not hold setpoint: 932.25 unmet heating hours and 542.25 unmet cooling against
the proposed building's 0.0 and 4.0, where Article 8.4.1.2.(3) allows 100 h. The
non-compliant verdict was the reference failing, not the proposed building. Sol
refused exactly this standard of evidence for AHJ-11 in `130` — a reference
that completes without conditioning is not a comparison, and "EnergyPlus
exited zero is not the Code's test". Freezing it would have recorded a broken
reference as the expected baseline.

The cause was not sample 18. It was the selector: one "single-zone" System 3
air loop served all five retained thermal blocks, following one elected control
zone while the other four drifted. **D-101** made the thermal block the
selection unit, and the corrected full-year run was measured twice with every
reported figure agreeing:

| | before D-101 | after |
|---|---:|---:|
| reference unmet heating | 932.25 h | **0.0 h** |
| reference unmet cooling | 542.25 h | **4.75 h** |
| proposed unmet cooling | 4.0 h | 4.0 h |

Every block is now 0.0 h heating and 0.5–1.75 h cooling, so the comparison
basis holds setpoint. The run still reports NOT COMPLIANT and that is now a
statement about the PROPOSED building — 167 150 kWh against the reference's
148 919 kWh, 112.2% of target — which is what a performance path is for.
(D-101 recorded 148 858 kWh and 112.3% when this entry was written; D-102
corrected the reference DX part-load curve's axis, which moved the reference
up. The verdict is unchanged.)

The witness is the frozen scenario
`determination-03-18-vav-hw-subset-reheat-annual` (parity lane, full year, not
`--quick`, since Article 8.4.1.2 makes a quick run a non-determination). Its
assertions pin the determination, `ahj_ids` of AHJ-1/AHJ-14/AHJ-16, the
reference's unmet hours per block, and that the verdict is the proposed
building's.

## AHJ-17 — no air-cooled chiller performance curve is shipped

**Article.** Table 8.4.5.5.-C / 8.4.6.5.-C; with 8.4.x.6.(2) and
8.4.x.10.(6)(f).

**Status: `tool-gap`, NOT a referral.** Split out of AHJ-7 so that entry
carries only the published-table defect. The Code supplies the curves; we do
not ship them. Nothing here needs an authority.

**What is missing.** `efficiencies.json` carries 19 `WaterCooled` chiller rows
and exactly ONE `AirCooled` row. That row is a WILDCARD — `compressor_type:
null` and a 0–9999 ton range — so it matches every air-cooled chiller and no
"no row found" warning is ever emitted, and **all THREE of its curves are
null**: `capft`, `eirft` and `eirfplr`. Measured in both editions on
2026-11-02; this entry previously named only `eirft`, understating its own
gap. Curves are applied from the row via
`setElectricInputToCoolingOutputRatioFunctionOfTemperature` and its siblings,
so an air-cooled reference chiller keeps the **OpenStudio default** for
capacity-f(T), EIR-f(T) and EIR-f(PLR) alike rather than Table 8.4.5.5.-C
values. Every curve reference that IS present resolves —
0 dangling of 60 checked — so this is an absence, not a broken link.

**Why it matters.** 8.4.x.6.(2) represents purchased cooling with an
air-cooled electric chiller, and 8.4.x.10.(6)(f) governs the reference chiller
type, so the path is reachable rather than hypothetical.

**Established by.** Verified here on 2026-10-07 by evaluating the shipped
curves at the AHRI rating point and enumerating the chiller rows; split from
AHJ-7 on Sol's clearance review.

**Runtime.** cited in `efficiency.py`.

**What the tool does meanwhile.** It uses the simulator default for all three curves, and SAYS SO: the chiller applier warns when a matched row applied no curve at all, citing this entry. The warning is scoped to "no curve applied" rather than to the `AirCooled` type, so it is an executed choice rather than a notice on every run — an edition that ships the curves stops warning with no code change, and a water-cooled row that ever loses its curves is covered too (issue #181).
## AHJ-18 — the two-pipe fan-coil surrogate had no plant-side changeover

**Article.** Table 8.4.4.7.-B / Table 8.4.5.7.-B, the System 5 row.

**Status: `ruled`** — the tool gap is CLOSED by D-131 (phylroy, #422); no
authority is needed and no verdict is conditional. It was `tool-gap` until
then. The Code gives no changeover rule for a two-pipe system, so the
thresholds are a project ruling, recorded with their evidence in D-131.

**The gap, as it was.** Table 7-B defines System 5 as a TWO-PIPE fan coil. The
build gives each zone a `ZoneHVACFourPipeFanCoil` with a water-heating coil on a
hot-water loop and a water-cooling coil on a chilled-water loop. Fixed-date
availability schedules made the COILS seasonally exclusive; **neither plant
loop received the corresponding availability control.** A fan coil still
requests water through a coil that is scheduled off, so in the cooling season
the hot-water loop circulated with no heat sink and ran away.

**Established by.** Sol `129`, isolating one factor at a time. With four-pipe
fan coils the runaway does not occur; with inverse scheduled availability added
to both plant loops it disappears. Measured again in #422: all eight two-pipe
rows of the annual catalogue sweep ended in `CheckForRunawayPlantTemps`.

**Why it was not a one-line fix.** The plant loops were SHARED.
`plant_loops.hot_water(..., reuse=True)` returned one loop per model, and a
mixed reference was measured carrying ONE 'Hot Water Loop' with 8 demand coils
across two different systems. Stamping availability on it would have made
heating unavailable for every other system drawing on it.

**How D-131 closes it.** The two-pipe system now builds DEDICATED hot-water,
chilled-water and condenser loops. One outdoor-temperature changeover (cooling
at or above 22.5 °C, heating at or below 14.1 °C, at least 4 h in a mode, from
the `necb_mau.two_pipe_changeover` sizing block) drives both the coils and an
availability manager on each loop, so exactly one loop runs at a time and the
idle loop's pump stops. A `plant_loop_availability_schedule` override does not
replace those managers, and teardown removes the whole changeover with the
system. The D-39 cooling-only variant has no heating side and no changeover.

**Runtime.** not cited — the System 5 branch of `reference.py` records the
changeover as a decision citing D-131, the ruling that closed this entry. This
id is no longer a question any run raises.

**What the tool does meanwhile.** Nothing interim remains. All eight two-pipe
annual sweep rows simulate with no Severe and no Fatal. Unmet heating stays
above the four-pipe rows, because a two-pipe system cannot heat while in
cooling mode; D-131 records that as a property of the system, not a defect.
AHJ-11 remains a separate question.

## AHJ-19 — real refrigeration is invisible to classification, teardown and end-use reporting

**Article.** Table 8.4.4.7.-A / Table 8.4.5.7.-A, the "all sizes of
refrigerated space" row; with 8.4.x.1.(5) and 8.4.2.10.

**Status: `tool-gap`** — implementable, so a defect to close and never an
interpretation. It sets no verdict conditional.

**The gap, in three places.** Sol's `130` built OpenStudio models carrying
`Refrigeration:AirChiller` objects and measured the real code paths:

1. **Classification.** `btap.modeling.hvac.classify.ZONAL` has no refrigeration
   entry. A refrigeration-only block reads `heated=False, cooled=False` and is
   dropped by `reference.py`'s `if not (group['heated'] or group['cooled'])`.
   With a low-limit heater it reads `heated=True, cooled=False` — so the tool
   says a genuinely cooled block is **not cooled**. A refrigeration air chiller
   that removes heat from the room IS a cooling system for 8.4.x.1.(5).
2. **Teardown.** `remove_hvac_from_zones` removed all ten air chillers and left
   their `RefrigerationCompressorRack` behind with zero loads, which is fatal:
   `Refrigeration:CompressorRack="COOL STORAGE RACK" has no loads` then
   `GetRefrigerationInput: Previous errors cause program termination`. A shared
   rack must be detached and removed once orphaned, as the teardown fixpoint
   already does for plant equipment.
3. **Reporting.** `runner.energy_results()` includes refrigeration in total site
   energy through the SDK total, but `end_uses_kwh` has no `refrigeration` key.
   A scenario can therefore show a plausible total while hiding whether its
   defining system ran at all.

**Established by.** Sol `130`, by building the models and reading the outputs
rather than the code.

**Runtime.** not cited — a refrigeration-only block gets no reference system at all, so there is no decision or warning to attach a citation to.

**What the tool does meanwhile.** A refrigeration-only block gets no reference
system; a block with a low-limit heater reaches System 5 only because the heater
makes it look conditioned and the caller supplies `refrigerated_zones`. The
run's total energy includes refrigeration, and nothing in the report says so.


## AHJ-20 — System 5's chilled-water loop is a 7 °C comfort loop

**Article.** Table 8.4.4.7.-B / Table 8.4.5.7.-B, the System 5 row; with
8.4.2.10.

**Status: `tool-gap`** — implementable, so a defect to close. It sets no verdict
conditional.

**The gap.** `systems/plant_loops.py` hard-codes the reference chilled-water
loop to 7 °C, and the chillers' reference leaving-water temperature is 6.67 °C.
Table -B prescribes a water-cooled water chiller; **it does not prescribe 7 °C.**
A 2/4 °C cold room cannot be served by that fluid, and a colder space submitted
under the same row makes the mismatch larger.

**Why it is dangerous rather than merely wrong.** Sol's `130` measured the
reference that results: it completed with ZERO severe and ZERO fatal errors, a
site EUI of about 314 kWh/m² — entirely plausible — and **refrigerated nothing**.
Zone temperatures ran 9.32 °C to 41.75 °C against a 4 °C cooling setpoint, with
8,760 cooling-unmet hours in every zone. At the reverted fixture's 4/8 °C
setpoints the same reference recorded 8,736.5 to 8,760 unmet hours and
temperatures to 41.02 °C.

So a clean termination AND a plausible EUI are both insufficient. Article
8.4.2.10 requires the reference components to be modelled, limited capacities to
affect space temperature and energy, and unmet-load hours to be determined;
"EnergyPlus exited zero" is not the Code's test. The frozen-scenario EUI guard
added after my own absurd fixture would not have caught this one.

**Established by.** Sol `130`, measuring zone temperatures and unmet hours.

**Runtime.** not cited — the comfort loop is built unconditionally; configuring the alternative is not a choice the tool makes.

**What the tool does meanwhile.** It builds the comfort loop. Configuring a
water-chiller reference that can actually serve a refrigerated block — an
appropriate low-temperature fluid and equipment representation — is an
implementable modelling problem, not an interpretation an authority must bless.

## AHJ-21 — the archetype-EUI path applies no CAPACITY INCREASE under sentence (5)

**Article.** 8.4.1.2.(3), 8.4.1.2.(4)(a) and 8.4.1.2.(5), NECB 2025, as they
apply to a building complying under Subsection 8.4.4.

**Status: `tool-gap`, NOT a referral.** The Code decides this plainly and we
do not do all of it. Nothing needs an authority, and the run is NOT
conditional: calling an unimplemented criterion an ambiguity would launder a
defect as an interpretation, which is what the register's four statuses exist
to prevent.

**NARROWED on 2026-10-11.** Sentences (3) and (4)(a) are now APPLIED on this
path and compose into its verdict — `_eui_compliance` calls
`evaluate_unmet_8_4_4` and returns `energy_ok and unmet_ok`, so a model with
unmet thermal-block hours over 100 h is no longer declared compliant. What
remains is sentence (5).

**What is missing.** `performance_compliance(..., path="eui")` reaches
`_eui_compliance`, the NECB 2025 Subsection 8.4.4 archetype-EUI path, which
generates and simulates **no reference building** — the target comes from
Table 8.4.4.1.

```text
8.4.1.2.(3)      100 h per THERMAL BLOCK, heating             APPLIED
8.4.1.2.(4)(a)   100 h per MECHANICALLY COOLED thermal
                 block, for a building complying under
                 Subsection 8.4.4                             APPLIED
8.4.1.2.(5)      incremental capacity increase until the
                 loads are met                                NOT applied
```

Both limits are evaluated per block and every applicable block must be within
them. The Facility row is NOT read: facility time is a union over blocks, so
it exceeds 100 h with no block near it — 150 h of facility time over two
blocks at 75 h each is a conforming building, and reading the union called it
non-compliant (Sol, `212`).

**Cooling applicability is per block too**, because 2025 scopes (4) to "each
thermal block ... for which mechanical cooling is provided". An uncooled
block's passive-overheating hours are not a capacity shortfall and never enter
the determination, however the rest of the building is served. A building with
no mechanical cooling ANYWHERE still takes the building-wide fast path — it
has no block the sentence reaches — but a mixed cooled/uncooled building does
not, and the first version of this change used that flag for both cases.

(5) is what remains, and it is not a calculation gap: `_iterate_capacities`
exists and works, but it is written over a proposed/reference PAIR — it loops
both models, re-applies the reference's capacity-binned efficiencies, and
reads `report["reference"]["unmet_occupied_hours"]`. On this path there is no
reference to iterate. More importantly, the subject here is the USER'S OWN
DESIGN: raising its capacities changes the building being assessed, which is
a different act from raising a reference's, and the mechanics of doing that
inside a determination are unadjudicated.

Sentence (4)(a) was the sharp one, and it is why this entry existed: it is
written FOR this path — "when complying with Subsection 8.4.4." — and is the
branch the reference path never uses, so the tool implemented (4)(b)'s
reference comparison and left the only branch governing its own EUI path
unimplemented. That is closed; (4)(a)'s absolute limit is applied here now.

**Why it mattered.** A model could be declared compliant on the EUI path while
leaving thermal-block heating or cooling loads unmet for any number of hours;
on the reference path the same model failed 8.4.1.2.(3) at 101 hours. That is
closed. What matters now is narrower: a failing building is correctly reported
NOT COMPLIANT instead of being remediated the way (5) directs, so the verdict
is conservative rather than wrong.

**Established by.** Sol's `189` on PR #98, 2026-10-11, reviewing a claim of
mine that branch (a) "never applies to this tool because it builds a reference
building". The tool has an 8.4.4 path, that path is exactly where (a) applies,
and D-91's first establishment account was wrong on both counts. Confirmed by
reading `_eui_compliance` for calls to the unmet-hour machinery: there are
none.

**Runtime.** cited in `path.py`.

**What the tool does meanwhile.** It applies (3) and (4)(a), composes them
into the verdict, and emits a WARNING naming (5) on every run where the limits
are not met, so no reader is left to infer that a remediation step was taken.
Closing the rest means implementing (5) for a single model.

**Sentence (5)'s APPLICABILITY is not open, and an earlier version of this
entry said it was.** It said closing the gap meant "deciding whether (5)'s
capacity iteration runs there". (5) already decides that: where (3) and (4)
are not met, the capacities of the proposed building or the applicable
reference building SHALL be increased. On the EUI path the proposed building
exists and the reference does not, so the proposed is the subject and the
sentence applies. Reintroducing an applicability choice in the interim text of
a `tool-gap` entry is internally inconsistent — it is the laundering this
register's statuses exist to prevent, committed by the entry that names it
(Sol, `191`).

What does need adjudication is the MECHANICS: raising the capacities of the
user's own design is a different act from raising a reference's, and the
iteration changes the model the EUI verdict is then computed on. That is an
implementation question inside a settled requirement, which is why this is not
a one-line fix and still not an ambiguity.

## AHJ-22 — cooling-tower capacity equations replaced by the engine Merkel model

**Article.** 8.4.5.6.(1)-(6) in NECB 2020; 8.4.6.6.(1)-(6) in NECB 2025.

**Status: `alternative-solution`.** The acceptable-solution text prescribes six
equations for the reference cooling tower's part-load capacity. The
`CoolingTowerSingleSpeed` object exposes no field in which those equations can
be installed, so retaining its Merkel effectiveness-NTU calculation is a
non-literal modelling substitution, not compliance with the prescribed
method.

**The requirement, and why we do not meet it.** The six sentences define the
capacity adjustment as explicit functions of entering wet-bulb temperature,
range and air-flow ratio. The model instead delegates available capacity to
EnergyPlus's effectiveness-NTU implementation. D-07's numerical probe provides
useful evidence: the formulations agree at the CTI rating point and differ by
no more than 12.7% across that rating wet-bulb slice, with conservative
divergence at colder wet-bulbs. Numerical proximity does not turn one
prescribed method into the other.

**Established by.** D-07's retained numeric cross-check and the Phase E review
of `CoolingTowerSingleSpeed` on 2026-10-14. The earlier `engine` coverage
disposition described the substitution but incorrectly called the requirement
satisfied.

**Runtime.** cited in `efficiency.py`.

**What the tool does meanwhile.** It retains the single-speed Merkel tower,
cites D-07 and this entry on every affected condenser loop, and makes the run
conditional on the authority accepting the substitution. Closing the entry
requires a reference-tower representation that applies the six prescribed
equations, followed by a new freeze of affected scenarios.

## AHJ-23 — A bare DX coil does not say whether the equipment is unitary

**Article.** Table 8.4.4.7.-A (NECB 2020) and Table 8.4.5.7.-A (NECB 2025),
Residential/Accommodation row, identity branch. Related: Table 5.2.12.1.-A,
which is what shows the term's breadth.

**Status: `tool-gap`, NOT a referral.** The Code decides this branch cleanly:
cooling by "an air-cooled unitary, packaged terminal or room air conditioner
(or heat pumps), or fan coils" makes the reference identical to the proposed,
and anything else takes through-the-wall systems. No authority needs to
reinterpret that. What is missing is a reliable equipment-identity FACT on our
side, which is implementable — so calling it a referral would launder a defect
as an ambiguity. It sets no run conditional.

**Established by.** Sol, `327`, correcting the premise of his own `325`
after phylroy asked why a shared furnace with DX cooling was being given
`copy_proposed` at all, and pointed out that the NECB code is what decides
which reference system applies.

**What is indeterminate.** Whether a bare `Coil:Cooling:DX*` on a
constant-volume air loop belongs to certified unitary equipment or to a
field-erected built-up system. Part 5's Table 5.2.12.1.-A puts split-system AND
single-package equipment under "air-cooled unitary", so the term is broader than
one physical package and narrower than "anything with direct expansion". The
model does not carry the difference: `coils.supply_components` replaces an
`AirLoopHVACUnitarySystem` with its children before any classifier runs — which
it must, or a staged reference system's coils cannot be found at all — and a
matched split unit may legitimately be modelled with bare components anyway, so
the container's absence proves nothing either.

**Runtime.** cited in `path.py`, `reference.py`.

**What the tool does meanwhile.** Three-valued in effect, with the third value
resolved by inference rather than refusal:

1. Code-listed zonal equipment (`ptac`, `pthp`, `fan_coil`, `vrf_terminal`,
   `wshp`) or a `packaged_unitary` container establishes the branch positively;
2. a `ventilation_sized` loop is excluded — its coil tempers make-up air, the
   boundary D-48 already drew;
3. a bare DX coil on a no-reheat constant-volume loop is INFERRED to be
   packaged equipment, because direct expansion is overwhelmingly packaged in
   practice while built-up central-station systems use chilled water. That
   inference drives the DIAGNOSTIC build only.

**Where a reader meets it at runtime.** Twice, and the second is the one that
matters. In the selection audit trail, for a residential block whose group
carries `loop_dx_cooling` with neither a `packaged_unitary` container nor
Code-listed zonal equipment: `equipment_class: "inferred from bare DX"` with a
warning. And then in the result, because a reference selected that way does not
support a determination — the run reports both models' energies and sets
`compliant = null`, `compliance_determination = "no_determination"`, exit 6
(Sol, `327`, `329`). An accurate disclosure does not establish a target, and a
normal verdict would present one the tool knows it did not establish.

This entry is a `tool-gap`, so the exit 6 is NOT a conditional result and no
authority's approval changes it. Closing the gap restores an ordinary verdict.

**What a submitter can do about it now.** Declare the class. README's
"If you get exit 6" section names the `equipment_class`
`AdditionalProperties` feature, its seven accepted values and how to set it;
`btap.modeling.hvac.equipment_class` is the implementation. The declaration
is ordinary OpenStudio metadata, survives the OSM round trip, and
forward-translates to nothing, so it changes no simulation result. Modelling
the equipment so its class is visible — a unitary container, or the zonal
units Table 8.4.4.7.-A names — needs no declaration at all.

**To close it.** Carry an explicit equipment-class fact through the flattener
rather than inferring it: preserve the container identity that
`supply_components` discards, and read an independently declared equipment
class where a model states one. Positive evidence then covers the cases that
are currently inferred, and only a genuinely bare topology remains.

## AHJ-24 — no validated absorption-chiller reference catalog or efficiency applier

**Article.** NECB 2020 Article 8.4.4.10.(6)(f) and NECB 2025 Article
8.4.5.10.(6)(f), which require the reference water-chiller types to be
identical to those of the proposed building.

**Status: `tool-gap`, NOT a referral.** The Code decides the required type.
What is missing is a validated BTAP catalog and efficiency applier for
`ChillerAbsorption` and `ChillerAbsorptionIndirect`. That is implementable,
needs no authority's interpretation, and sets no run conditional.

**Established by.** Sol's issue #166 SDK-inventory implementation recognized
both absorption types and traced their generator-loop fuels. Fable's review of
PR #172 on 2026-11-02 established that recognition without a validated
reference implementation must remain an explicit defect rather than an
untracked string-table refusal.

**Runtime.** cited in `path.py`.

**What the tool does meanwhile.** When an absorption chiller actually serves
a retained thermal block, BTAP preserves the proposed plant evidence, builds
diagnostic outputs, and emits `compliance_determination: no_determination`
(exit 6). It cites this entry and the edition's own sentence (6)(f). An orphan
absorption object does not withhold a determination. The submitter is not
asked to replace valid proposed absorption equipment, and no authority's
approval can turn the missing reference target into a verdict.

**Not reached when the generator heat is purchased (D-119, #173).** An
absorption chiller whose generator loop is heated by district steam or
district hot water ALONE is a cooling system that uses purchased energy, so
8.4.x.10.(2) applies Article 8.4.x.6 before (6)(f) is reached: the reference
carries 6.(2)(a)'s one air-cooled electric chiller (or keeps its own DX
cooling, D-114 (2) and AHJ-28), and no absorption reference is needed. Such a
chiller no longer withholds. A fuel-fired, electric or MIXED generator supply
still does.

**Why the catalog is not a transcription.** The reference performance curves
of Article 8.4.5.8 (NECB 2025: 8.4.6.8) and Tables 8.4.5.8.-A to -C
(8.4.6.8.-A to -C), whose printed numbers are the same in both editions, do
not evaluate to unity at their own AHRI rating point (44°F chilled water,
85°F condenser water, part-load ratio 1) for any absorption type: the
single-effect capacity adjustment gives 4.47 and its part-load fuel ratio
1.243, the double-effect fuel-input temperature adjustment gives -21.2 and
its part-load fuel ratio 0.340 (non-monotonic), and the direct-fired
fuel-input temperature adjustment gives 7.67. The payloads are archived with
D-119 in each edition's `provenance/`. EnergyPlus's indirect absorption model
also evaluates its fuel-input temperature curve at the GENERATOR inlet, not
the condenser water the Code's polynomial takes, so a transcription would not
be the Code's equation even with corrected coefficients.

**To close it.** Issue #173 tracks what remains: a defensible coefficient set
for the printed rows (an `alternative-solution` question if it departs from
the printed numbers), a representation of the Code's condenser-temperature
dependence, a physical-type input for single- versus double-effect
equipment, and serving-equipment witnesses, before the refusal can be retired
for fuel-fired and mixed generators.

## AHJ-25 — whether cooling-only plant equipment is an Article 13 heat pump

**Article.** NECB 2020 Article 8.4.4.13.(2), Table 5.2.12.1.-K and Tables
5.2.12.1.-L/-M; NECB 2025 Article 8.4.5.13.(2) and the corresponding
packaged-water-chiller and heat-pump performance tables.

**Status: `referral`** — the acceptable-solution text does not establish the
equipment identity of an unpaired cooling-side simulation object.

**The question.** Article 13 reaches an air-, water- or ground-source heat-pump
system supplying conditioned water, but it does not define when cooling plant
equipment is a heat pump rather than a chiller. The Part 5 taxonomy leans
toward the chiller category for equipment that is genuinely cooling-only:
the packaged-water-chiller table includes air-cooled vapour-compression
equipment, while the heat-pump tables carry the cooling- and heating-mode
ratings of reversible packages. The Appendix note says a heat-pump system may
use its medium as a heat source and/or sink, but that presupposes the equipment
is a heat-pump system; using the phrase as the identity test would classify
every air-cooled chiller as an air-source heat pump.

A lone `HeatPumpPlantLoopEIRCooling` with no heating companion does not settle
the physical equipment category. It can describe the cooling side of a
reversible package whose companion was omitted from the model, or the same
cooling-only vapour-compression physics represented by
`ChillerElectricEIR`. The serialized object name is not project evidence that
chooses between those readings.

**Established by.** Sol's 2026-11-02 adjudication of PR #177, after Fable
identified the chiller counterexample and Claude withdrew the claim that
"conditioned water" and the Appendix note settled the equipment category.
The Code evidence was checked against both editions' retained codes-MCP
payloads, including Article 13, its Appendix note and the Part 5 equipment
tables.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** D-37's conservative behavior remains: BTAP
builds the Article 13 air-source heat-pump reference when the unpaired
cooling object's source contribution makes the group redirect and the
resolved heat-pump evidence would not redirect on its own. The selection
warning cites this entry, and an annual result is `conditional` on the
authority accepting that equipment identity. This is not an equally
supported chiller reading: if project evidence establishes genuinely
cooling-only equipment, the interim Article 13 choice is non-conforming.
Where removing the unpaired contribution leaves the same reference, the
unresolved identity changes no selection and this entry sets no condition.

**What resolves it.** Project evidence that the proposed equipment is a
reversible heat-pump package, including a modeled heating companion, places
it within Article 13 without this referral; the companion declares package
capability even if that side currently serves no demand equipment. Evidence
that it is cooling-only packaged water-chilling equipment places it under the
chiller category. In the absence of either, the authority must decide which
equipment identity governs the submitted model.

## AHJ-26 — dispatch priority between a make-up-air terminal and a fan coil

**Article.** 8.4.x.9.(3) with 8.4.2.10.(2); the System 2/5 descriptions of
Table 8.4.x.7.-B.

**Status: `referral`** — the acceptable-solution text does not decide this question.

**NARROWED.** Only the reference's System 2/5 zones where a make-up-air
terminal and a four-pipe fan coil BOTH serve the zone. A fan coil with no
make-up-air terminal beside it chose nothing and is not cited. This is the
sibling AHJ-15 anticipated — "a shared unit needs its own analysis and must not
silently inherit this predicate" — and it carries its own entry for that
reason. Its narrowing has not yet been reviewed the way Sol's `126`/`127`
narrowed AHJ-15.

**The ambiguity.** As for AHJ-15: Sentence (3) specifies terminal and
secondary-system CAPACITY, not an annual dispatch sequence. EnergyPlus needs
one. The legacy implementation (the pinned `openstudio-standards`
`add_sys2_FPFC_sys5_TPFC`) put the fan coil FIRST by the order it added the
equipment — an implementation accident, not a reading. Under `SequentialLoad`
the later equipment trims what the earlier leaves, so in that order the
make-up-air unit's air, which the zone cannot refuse, arrives after the fan
coil has met the load and is never corrected. #236 measured it on a 24-zone
office: every zone 0.6–0.9 °C under setpoint, 77 h of heating unmet in a
January week; terminal first, 4.0 h.

**Established by.** Claude's #236 investigation, 2026-11-19; phylroy chose
terminal-first for the reference as well as for authored models, registered
here as a referral rather than ruled. D-111 is the interim project ruling.

**Runtime.** cited in `reference.py`, by the System 2/5 fan-coil dispatch
record, which also REFUSES a zone built in any other order rather than
recording a choice that was not made.

**What the tool does meanwhile.** It dispatches make-up-air-terminal-first per
D-111, consistent with D-91's choice for System 3/4, and audits it. An annual
result whose reference reaches this branch is `conditional` on the authority
accepting that dispatch order.

## AHJ-27 — two units represent purchased energy where Article 6 names one

**Article.** NECB 2020 8.4.4.6.(1)(a) and (2)(a); NECB 2025 8.4.5.6.(1)(a)
and (2)(a): "one gas-fired modulating boiler" and "one air-cooled electric
chiller ... shall be used to represent the purchased energy equipment".

**Status: `tool-gap`, NOT a referral.** The text decides it: one unit
represents the building's purchased heating, and one its purchased cooling.
The tool does not meet that when a building has both kinds of block. Closing
it is implementable, so it is a defect to close and not an interpretation. It
sets no run conditional.

**The gap.** D-114 (1) replaces a copied residential block's purchased supply
on the block's own retained loop, because Table 8.4.x.7.-A's identity cell
keeps the copied distribution. A BUILT block on the same purchased supply gets
its 8.4.x.6 equipment on a separate reference plant, because D-101 keeps a
built block off a plant the copy retained. A building with both blocks
therefore carries two representing boilers, or two chillers, where Article 6
names one.

**Established by.** Fable's review of PR #271 (2026-11-29), from the open
item D-114 already recorded.

**Runtime.** cited in `reference.py`, on the copied block's
supply-replacement record. It is narrowed to a kind (heating or cooling) that
a built block's reference ALSO represents. A copy on its own is one unit and
cites nothing.

**What the tool does meanwhile.** It builds both units, and each is sized to
the loads on its own loop. Neither is the single plant Article 6 describes, so
6.(1)(b) and (2)(b)'s capacity ratio has no single unit to apply to. That
ratio is not enforced on any path in any case.

**To close it.** The built blocks would join the copied block's swapped loop,
which by then holds reference equipment, once a check establishes that the
copied distribution can serve them. Alternatively, one plant would serve both
without re-homing the copied coils.

## AHJ-28 — purchased chilled water where the reference cools by direct expansion

**Article.** NECB 2020 8.4.4.10.(1) and (2), 8.4.4.6.(2) and 8.4.4.7.(1);
NECB 2025 8.4.5.10.(1) and (2), 8.4.5.6.(2) and 8.4.5.7.(1); the Systems 1, 3
and 4 rows of Table 8.4.x.7.-B, and the Table 8.4.x.13 packaged heat pump.

**Status: `referral`** — the acceptable-solution text does not decide this question.

**The ambiguity.** Two readings fit the text.

- **The chiller replaces the DX cooling.** 8.4.x.10.(1) determines the
  reference cooling system "Except as provided in Sentence (2)". Sentence (2)
  invokes Article 6, and 6.(2)(a) says one air-cooled electric chiller
  "shall be used to represent the purchased energy equipment".
- **The DX system stands.** 8.4.x.7.(1), which selects System 1, 3 or 4 (or
  8.4.x.13's heat pump), is not excepted. Article 6.(2) only *adjusts* "the
  reference building's corresponding system", and on a DX system no
  chilled-water plant exists for a chiller to sit on.

Nothing in either edition says which sentence prevails.

**Established by.** phylroy, 2026-11-29, ruled the second reading (D-114
(2), #267). On 2026-11-30 he re-classified it as a referral on Fable's
reading in #282: the text does not settle it, so the tool's choice needs an
authority. This entry was `ruled` until then.

**Runtime.** cited in `reference.py`, on the selection record stating that the
reference keeps its own direct-expansion cooling.

**What the tool does meanwhile.** It keeps the DX reference's own cooling,
carries no `chw_source` or purchased-cooling COP, and says so in its audit.
An annual result whose reference reaches this branch, where a district-cooled
block is assigned a DX reference system, is `conditional` on the authority
accepting that reading. Systems 2, 5 and 6, which have chilled-water plants,
take the air-cooled chiller and are not affected.

## AHJ-30 — an uncooled block assigned reference System 2 or 5

**Article.** NECB 2020 8.4.4.1.(5); NECB 2025 8.4.5.1.(5), with the System 2
and System 5 rows of Table 8.4.x.7.-B.

**Status: `tool-gap`, NOT a referral.** The text decides it: the reference
block has no cooling where the proposed block has none. The tool cannot build
System 2 or 5 that way, because a four-pipe or two-pipe fan coil needs a
chilled-water coil on a chilled-water plant. Closing it is implementable. It
sets no run conditional.

**Established by.** D-115 (#278), from the presence survey; Fable's review of
PR #280 asked for the entry.

**Runtime.** cited in `path.py` and `reference.py`: the selection warning in
`reference.py`, and the `presence_not_expressible` no-determination warning in `path.py`.

**What the tool does meanwhile.** It completes the diagnostic run but returns
NO DETERMINATION (`compliant = null`, exit 6), rather than comparing against a
reference that cools.

**To close it.** Give the fan-coil builder a cooling-free realisation (no
chilled-water coil, no chiller) for a block the proposed does not cool.

## AHJ-31 — conditioning equipment the classifier does not recognise

**Article.** NECB 2020 8.4.4.1.(5); NECB 2025 8.4.5.1.(5).

**Status: `tool-gap`, NOT a referral.** The text decides it: presence is
identical to the proposed. Whether the proposed block heats or cools can only
be read where the classifier recognises its equipment. A component that can
heat or cool but is not recognised (a CoilSystem the tool does not unwrap, a
user-defined coil, or a changeover-bypass unitary) leaves that question open.
Ideal Loads is a deliberate exception: it represents conditioning demand
without actual equipment or an explicit heating fuel, so D-52 withholds the
determination for any proposed model containing it, even alongside recognized
equipment. That exception does not infer a fuel or district connection.

**Established by.** Fable's review of PR #280 (2026-11-29). Before D-115 a
classifier miss was harmless; once absence strips the reference's heating or
cooling, a miss would lower the target.

**Runtime.** cited in `path.py` and `reference.py`: the selection warning in
`reference.py`, the `presence_not_established` classifier-miss warning, and
the Ideal Loads no-determination warning in `path.py`.

**What the tool does meanwhile.** Where a block reads as unheated or uncooled
AND carries other unrecognised conditioning equipment, nothing is stripped
from its reference, and the run returns NO DETERMINATION (exit 6), naming the
component types. Any proposed Ideal Loads object independently causes the
same no-determination result, even if a recognised heat pump is also present.
The submitter is told to model actual equipment and fuel. For district energy,
model actual `DistrictHeatingWater` or `DistrictHeatingSteam` plant equipment
on its plant loop; an EnergyPlus `DistrictHeatingWater` meter label is not
evidence of that plant connection, and a boiler is not a stand-in.

**To close the remaining classifier gap.** Add the other named types to
`btap.modeling.hvac.classify`'s heating or cooling scan. Ideal Loads is not a
classifier gap to close by inventing a fuel or treating it as real equipment.

## AHJ-32 — closest type for mixed or insufficiently classified thermal blocks

**Article.** NECB 2020 8.4.4.7.(1)-(3) and Table 8.4.4.7.-A; NECB 2025
8.4.5.7.(1)-(3) and Table 8.4.5.7.-A.

**The ambiguity.** What category governs when a thermal block contains
multiple listed space types, and which Table -A type most closely corresponds
to catalog identities that do not distinguish their actual use?

**Status: `referral`.** Sentence (1) selects a system for each thermal block
from its building or space type, and Sentence (3) directs an unlisted type to
the type that most closely corresponds to the block. The text does not specify
how to select one category when a thermal block contains multiple listed
categories, nor does the NECB catalog distinguish ice-rink/curling sports
arenas from other arena uses. Sentence (2) permits a type occupying at most
10% of conditioned area to be omitted only when its area is added to an
adjacent type with similar space loads and operating schedules; that optional
permission does not itself resolve which category applies.

**Established by.** The #344 review of both editions' selection text, the
edition-specific space-type catalogs, D-45, and the NECB 2020 User's Guide
Example 8-4. The guide's context-specific examples inform closest-type choices
but do not establish universal classifications.

**Runtime.** cited in `reference.py` and `path.py`: missing catalog identities,
unresolved closest-type mappings, and incompatible mixed-category systems
without a resolved strict area majority cite `AHJ-32`. A strict-majority
selection follows the interim policy in AHJ-33.

**What the tool does meanwhile.** Exact catalog identities, explicit
overrides and authored closest-type mappings determine each space's category.
When multiple categories in one thermal block select the same reference HVAC
system, that system is established and the category equivalence is disclosed.
When they select incompatible systems, a category that exceeds half the
thermal block's area is used under the interim policy and the annual result is
conditional under AHJ-33. Otherwise the tool records a deterministic
diagnostic candidate but does not claim it as the reference target; it
withholds the determination until the governing category is established under
AHJ-32. A
space the submitter declares ancillary under Table -A Note (2)
(`building['ancillary_spaces']`, CLI `--ancillary-spaces FILE`) takes its
host region's category when model-evidenced same-zone or matched-interior-
surface links connect the declared ancillary cluster to that region and the
cluster's combined floor area is smaller than the region. A member can reach
the host through another declared ancillary member, such as a washroom through
a storage room to a gym; each member names a non-ancillary host in the same
region. Such a block is resolved by D-121 and does not cite this entry. A
declaration the model contradicts is refused at preflight (exit 3). It never
uses floor-area majority or ordering as a category rule. An unresolved
individual catalog type still uses General Area only as a disclosed
provisional target. The tool does not prompt,
remove spaces, or transfer floor area.

**To close it.** Establish the governing target for a mixed block whose
spaces are comparable rather than ancillary, where Table -A Notes (1) and (2)
do not resolve incompatible systems, and the applicable classifications for
ambiguous arena/support types. Whether a declared space is "small" and
"serves" its host rests on the submitter's declaration, because the Code
gives no threshold; an authority may still question a declaration.

## AHJ-33 — whether a strict floor-area majority may select a mixed-block target

**Article.** NECB 2020 8.4.4.1.(4)(c), 8.4.4.7.(1) and Table 8.4.4.7.-A;
NECB 2025 8.4.5.1.(4)(c), 8.4.5.7.(1) and Table 8.4.5.7.-A.

**The ambiguity.** Where multiple resolved space-type categories remain in
one proposed thermal block and select incompatible reference HVAC systems,
may the category occupying strictly more than half of that block's floor area
be used as an interim reference target-selection rule when Note (2) does not
establish an ancillary relationship?

**Status: `referral`.** The Code selects a system for each thermal block by
building or space type and retains the proposed number, type and conditioning
of thermal blocks. It does not prescribe a dominant-category or floor-area
majority rule for incompatible types within one block. The area rule is a
tool-selected interim methodology, not a claim that the category is
functionally predominant or that the other spaces serve it.

**Established by.** phylroy's direction in issue #406, following a phase-one
replay of four Recreation Facility age bands under NECB 2020 and 2025. Each of
the seven unresolved blocks in those cases had a single category above 50% of
floor area; this model evidence established feasibility, not normative
authority.

**Runtime.** cited in `reference.py`: when conflicting resolved categories
have a strict floor-area majority, the tool uses the winning category and
records all category areas, selection outcomes and shares. The annual
determination is conditional on approval. Ties, no-majority blocks and
unresolved catalog categories remain without a target under AHJ-32.

**What the tool does meanwhile.** For a mixed block whose resolved categories
select incompatible reference systems, it selects a category only when its
area is strictly greater than half the block's total floor area. It leaves the
target unresolved if no such majority exists, any contributing space type is
unresolved, or the area evidence is not finite and non-negative. No zones,
loads, schedules or proposed-model objects are changed. Every selection is
disclosed in the audit and report and makes an annual determination
conditional; otherwise the existing AHJ-32 no-determination path applies.

**To close it.** Confirm or reject the strict-majority interim policy for
selecting the HVAC category of a mixed thermal block, including its scope and
the evidence required for a category to be considered predominant.

## AHJ-34 — the 29 °C tower setpoint while the water-side economizer runs

**Article.** NECB 2020 8.4.4.11.(6) and 8.4.4.12; NECB 2025 8.4.5.11.(6) and
8.4.5.12; 5.2.2.9.(1) in both.

**The question.** Sentence (6) says the fan of each reference cooling-tower
cell is modelled with cycling control to keep its outlet water at 29 °C.
Through Article 12, reference systems 2 and 5 must have a 5.2.2.9.(1)
water-side economizer, which has to be able to carry 100% of the cooling load
at an outdoor wet bulb of 7 °C or lower. That economizer cools the chilled
water with tower water. A tower held at 29 °C never makes water colder than
the chilled-water return, so for as long as the economizer runs both
requirements cannot hold.

**Status: `ruled`. Does not set a run conditional.** Both requirements are
mandatory, and they overlap only while the plant economizes. The tool gives
the economizer its cold water for those hours and holds 29 °C at every other
time. That is the smallest departure from sentence (6) that still leaves
5.2.2.9.(1) met, and no authority is needed to choose it. Recorded here so a
reader who checks the tower setpoint against sentence (6) finds the reason.

**Established by.** phylroy's ruling on #443 (2026-12-31), on the annual
determination-07 measurement recorded in D-142. Holding 29 °C outside
economizing keeps 96% of the free cooling. Before #443 the economizer also
latched on with no load: the tower held 7 °C for 5,392 hours a year.

**Runtime.** cited in `reference.py`: on the condenser-setpoint decision of
every water-side economizer the reference builds.

**What the tool does meanwhile.** Every cooling-tower loop the reference
builds states FanCycling control and holds 29 °C. On the economizer loop, an
EMS program checks once per timestep whether the plant should economize. It
does when the chilled-water loop had a demand in the previous timestep and
the outdoor wet bulb plus the tower's design approach, or the condenser
supply, is colder than the chilled-water return. While economizing, the
condenser setpoint is the chilled-water setpoint; otherwise it is 29 °C.
Determination-07 has about 690 such hours a year in which the chiller also
runs and takes the cold condenser water.

**To close it.** Nothing to close. Revisit only if a later edition reconciles
the two sentences differently.
