# NECB questions this tool does not decide — for an authority

**GENERATED** by `scripts/generate_ahj_referrals.py` from
`docs/NECB_AHJ_QUESTIONS.md`. Do not edit: edit the register and
regenerate. Every question, article, attribution and interim
behaviour below is the register's own text, so none of it can drift;
the framing sentences are this generator's.

The register holds every question in four statuses. Two of them need
no authority — `ruled` is settled, and `tool-gap` is a defect for us
to close, not a question for anyone else. This document is the other
two: **13 `referral`** entries, where the
Code's text does not decide the question, and
**3 `alternative-solution`**
entries, where it does decide and this tool does not meet it — which
an authority can accept only as an explicitly identified
non-conforming substitution.

Every entry below states what the tool does in the meantime, so a
reader can see what an answer would change rather than only what is
being asked.

---

## `referral`

### AHJ-2 — the annual-energy basis (2)(g) compares, and an irreconcilable Article 13 case

- **Editions:** necb2020, necb2025
- **Article:** 8.4.4.13 and Table 8.4.4.13; 8.4.5.13 and its table; with 8.4.x.9.(5).
- **Makes a run conditional:** yes, where the (2)(g) comparison is actually made

**The question.** 8.4.x.7.(4) sends heat-pump thermal blocks to Article 13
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

### AHJ-3 — whether 8.4.4.9.(6)(d) permits more than one boiler

- **Editions:** necb2020, necb2025
- **Article:** 8.4.4.9.(6)(d); 8.4.5.9.(6)(d).
- **Makes a run conditional:** yes, where a hydronic plant carries both fuels

**The question.** (6)(b) says "one single-stage boiler" and (6)(c) says "two
boilers of equal capacity"; (6)(d) says only "a boiler that is fully
modulating". Sol searched for a singular/plural interpretation rule and an
Appendix A note and found neither, so whether additional boilers are
forbidden above 352 kW is not established by the text.

**Established by.** Sol `119` section C, correcting his own earlier
"conflict across every band" as too categorical.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** The (6) coverage gap states that the
applicable subclause is not established at selection time and claims none.

### AHJ-10 — how corner thermal blocks are grouped

- **Editions:** necb2020, necb2025
- **Article:** Table 8.4.x.7.-B, Note (3).
- **Makes a run conditional:** yes, on a corner block above four storeys

**The question.** The note says only that blocks are "grouped together based
on facade orientation". D-18 assigns a corner block by largest exterior-wall
area, with a north/east/south/west tie-break. Neither the metric nor the
tie-break is in the text.

**Established by.** Sol `122`, decision-log audit.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** It applies D-18's rule — largest exterior-wall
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

### AHJ-11 — heating in a two-pipe System 5 reference

- **Editions:** necb2020, necb2025
- **Article:** 8.4.x.1.(5) with Table 8.4.x.7.-B, System 5.
- **Makes a run conditional:** yes, where a heated block is assigned System 5

**The question.** A genuine internal tension in the Code, not just in our
reading: sentence (5) requires identical heating presence between proposed and
reference, while the table's System 5 row says heating "None". D-39 retains
heating when the proposed block is heated.

**Established by.** Sol `122`, who called it a genuine internal tension.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** It follows (5) and retains the heating,
audited against both the sentence and the table row.

### AHJ-12 — "where present" humidification

- **Editions:** necb2020, necb2025
- **Article:** Table 8.4.x.7.-B, Note (1).
- **Makes a run conditional:** yes, on a presence CHOICE — not where the topology settles it

**The question.** D-55 reads "where present" as requiring reference
humidification wherever the PROPOSED has it. Sol reads the note as fixing the
energy source only for humidification already present in the REFERENCE — a
materially different scope.

**Established by.** Sol `122`.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** It applies D-55's reading, which adds
reference humidification the other reading would not.

### AHJ-14 — which part-load class a reference boiler or furnace takes

- **Editions:** necb2020, necb2025
- **Article:** 8.4.x.2/.3 and Tables 5.2.12.1.-N/-O.
- **Makes a run conditional:** yes, where the row's own default elected the class

**The question.** The Code supplies multiple part-load classes and the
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

### AHJ-15 — whether (3) governs dispatch priority at all

- **Editions:** necb2020, necb2025
- **Article:** 8.4.x.9.(3) with 8.4.2.10.(2).
- **Makes a run conditional:** yes, on the System 3/4 branch where (5)(b) does not prescribe it

**The question.** Sentence (3) specifies terminal and plant CAPACITY, not an
annual dispatch sequence. D-91 selects air-terminal-first dispatch. Other
viable sequences move reference energy by about **48 MWh per year**, which
makes this the largest single unreferred assumption the audit found.

**Established by.** Sol `122`. D-91 remains the interim project ruling.

**Runtime.** cited in `reference.py`.

**What the tool does meanwhile.** It dispatches air-terminal-first per D-91
and audits it. The magnitude is why this entry exists rather than sitting in
the decision log alone.

### AHJ-16 — N:1 system correspondence for hydronic pumps

- **Editions:** necb2020, necb2025
- **Article:** 8.4.x.14 and its Appendix A note.
- **Makes a run conditional:** yes, on an in-scope transfer decline

**The question.** The note explains multiple pumps WITHIN one proposed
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

### AHJ-25 — whether cooling-only plant equipment is an Article 13 heat pump

- **Editions:** necb2020, necb2025
- **Article:** NECB 2020 Article 8.4.4.13.(2), Table 5.2.12.1.-K and Tables 5.2.12.1.-L/-M; NECB 2025 Article 8.4.5.13.(2) and the corresponding packaged-water-chiller and heat-pump performance tables.
- **Makes a run conditional:** yes, where the unresolved identity changes the reference to the Article 13 air-source heat pump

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

### AHJ-26 — dispatch priority between a make-up-air terminal and a fan coil

- **Editions:** necb2020, necb2025
- **Article:** 8.4.x.9.(3) with 8.4.2.10.(2); the System 2/5 descriptions of Table 8.4.x.7.-B.
- **Makes a run conditional:** yes, on the System 2/5 branch where a make-up-air terminal and a fan coil both serve a zone

**The question.** As for AHJ-15: Sentence (3) specifies terminal and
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

### AHJ-28 — purchased chilled water where the reference cools by direct expansion

- **Editions:** necb2020, necb2025
- **Article:** NECB 2020 8.4.4.10.(1) and (2), 8.4.4.6.(2) and 8.4.4.7.(1); NECB 2025 8.4.5.10.(1) and (2), 8.4.5.6.(2) and 8.4.5.7.(1); the Systems 1, 3 and 4 rows of Table 8.4.x.7.-B, and the Table 8.4.x.13 packaged heat pump.
- **Makes a run conditional:** yes, where a district-cooled block is assigned a DX reference system

**The question.** Two readings fit the text.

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

### AHJ-32 — closest type for mixed or insufficiently classified thermal blocks

- **Editions:** necb2020, necb2025
- **Article:** NECB 2020 8.4.4.7.(1)-(3) and Table 8.4.4.7.-A; NECB 2025 8.4.5.7.(1)-(3) and Table 8.4.5.7.-A.
- **Makes a run conditional:** yes, where the category affects system selection

**The question.** What category governs when a thermal block contains
multiple listed space types, and which Table -A type most closely corresponds
to catalog identities that do not distinguish their actual use?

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

### AHJ-33 — whether a strict floor-area majority may select a mixed-block target

- **Editions:** necb2020, necb2025
- **Article:** NECB 2020 8.4.4.1.(4)(c), 8.4.4.7.(1) and Table 8.4.4.7.-A; NECB 2025 8.4.5.1.(4)(c), 8.4.5.7.(1) and Table 8.4.5.7.-A.
- **Makes a run conditional:** yes, where incompatible categories select a majority

**The question.** Where multiple resolved space-type categories remain in
one proposed thermal block and select incompatible reference HVAC systems,
may the category occupying strictly more than half of that block's floor area
be used as an interim reference target-selection rule when Note (2) does not
establish an ancillary relationship?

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

---

## `alternative-solution`

### AHJ-1 — a single-fuel reference is a NON-CONFORMING substitution

- **Editions:** necb2020, necb2025
- **Article:** 8.4.4.9.(5) with 8.4.4.9.(6); 8.4.5.9.(5) with 8.4.5.9.(6).
- **Makes a run conditional:** yes — `compliance_determination: conditional`

**The question.** Sentence (5)(a) requires the reference heating capacities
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

### AHJ-7 — three published chiller EIR_FT rows are arithmetically wrong

- **Editions:** necb2020, necb2025
- **Article:** Table 8.4.5.5.-C (NECB 2020); Table 8.4.6.5.-C (NECB 2025).
- **Makes a run conditional:** yes, where a corrected affected row is used

**The question.** THE DEFECT IS IN THE PUBLISHED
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

### AHJ-22 — cooling-tower capacity equations replaced by the engine Merkel model

- **Editions:** necb2020, necb2025
- **Article:** 8.4.5.6.(1)-(6) in NECB 2020; 8.4.6.6.(1)-(6) in NECB 2025.
- **Makes a run conditional:** yes, where a reference cooling tower is present

**The question.** The six sentences define the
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

---

## How a run says this out loud

Only `referral` and `alternative-solution` make a result
conditional. Where one applies to a final choice, the report carries
`compliance_determination: conditional` with a reason block naming
the approval required, one record per unique final choice, and the
exit code is deliberately unchanged. The CLI prints it inside the
verdict string and the HTML report badges it beside the pass/fail
badge, because the report is the artifact an authority reads.
