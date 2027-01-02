# btap.stock

Describe an existing building as a **recipe**, then build a model from that
recipe on any geometry. It's meant for stock and retrofit work on buildings
that may never see a compliance run.

A recipe is JSON-serializable data with one value per assembly class, per
space type and per plant. It doesn't copy the model surface by surface. That
is what lets it be applied to different geometry, and it means a rebuilt model
is *representative* of its source, not a reproduction of it.

## A round trip

```python
from btap import modeling, stock
from btap.codes.necb import lighting, loads


def office(model):
    """Geometry the recipe will be applied to, with NECB space types and loads."""
    loads.assign_space_types(
        model, {s.nameString(): ["Space Function", "Office enclosed > 25 m2"]
                for s in model.getSpaces()}, code="necb2020")
    modeling.seed_constructions(model)
    loads.apply_loads(model, code="necb2020")       # also the schedules
    lighting.apply_lights(model, code="necb2020")
    return model


source = office(modeling.create(shape="l", length=40.0, width=30.0, storeys=2))
modeling.build_system(source, "psz-gas-perzone", list(source.getThermalZones()))

recipe = stock.write_recipe(source, building_type="Office")

target = office(modeling.create(shape="l", length=40.0, width=30.0, storeys=2))
account = stock.build_from_recipe(recipe, target)
account["applied"]    # what reached the model
account["skipped"]    # what did not, and why
account["refused"]    # what the reader would not do, and why
```

**Read the account.** Everything `build_from_recipe` couldn't apply is listed
in `skipped` or `refused`. When you pass `audit=`, the account is also
summarized as a warning.

## What the target must supply

The recipe holds values, not a building. The geometry is always the target's.
So is anything the recipe doesn't carry:

- **Constructions.** The envelope section adjusts an existing assembly to the
  recipe's U-value. A surface with no construction is skipped. A glazing
  replacement also requires valid assembly SHGC from the recipe or target;
  otherwise its entire construction, including U and VT, is left unchanged
  and the target is named in `skipped`.
- **Load schedules.** The recipe carries densities, not schedules. A load
  that lands with no schedule is named in `skipped`, because EnergyPlus will
  refuse it. Give the target a schedule set first, for example with the NECB
  loads above.
- **Zone names**, for HVAC. Each HVAC group is matched to the target's thermal
  zones by name. A group whose zones aren't in the target is refused.

## HVAC: identified or fingerprinted

The writer names a zone group's catalogue system only when it can identify
it, as it can for any system built with `btap.modeling.build_system`. Those
groups are rebuilt with `remove_existing=True`.

For a hand-built model, schema 3 records each unresolved zone's equipment
fingerprint against the catalogue. The reader automatically builds a unique,
fully determined match or composition, preflighting all plans on a clone
before changing the target. Ambiguous matches, unresolved notes, alternatives,
and missing results remain refused. The candidate ranker remains available
as a separate legacy browsing API; recipes no longer use it to identify or
build systems. Schema 1 and 2 recipes remain readable; schema-2 compositions
can still be explicitly built with `accept_composed=True`.

WSHP and VRF descriptions include `connected_source_plants`: physical
connections from both WSHP coils, or from the VRF terminal's outdoor unit,
with boiler fuel separate from compressor electricity. Connections carry
recipe-wide identities and role associations, so shared and distinct loops
remain distinguishable even when their plant equipment is identical.
An absent field in an older recipe means **unrecorded**, not no plant.
Known-none connections are explicit; incomplete or unread connections are
reported as partial/unknown and cannot establish a complete plant match.
Unsupported source configurations are disclosed rather than matched to a
catalogue default.

## Vintage sets

A recipe doesn't have to come from a model. A *vintage set* is a hand-authored,
partial recipe. It carries an envelope, infiltration and equipment ratings for
a building type and era, and the reader applies whichever sections it holds.
The library ships none. The worked example,
`docs/reference/vintage_sets/medium_office_1970s_toronto.json`, draws on two
sources:

- the envelope and infiltration come from the legacy `BTAPPRE1980` tables at
  Toronto's heating degree-days;
- the equipment ratings come from NREL ComStock's 1970–1979 MediumOffice
  models.

Every value names its source, statistic and model count.

```python
import json
from btap import stock

vintage_set = json.load(open("docs/reference/vintage_sets/medium_office_1970s_toronto.json"))
account = stock.build_from_recipe(vintage_set, model)
```

Equipment the target doesn't have, such as a boiler or chiller rating on a
packaged-unit building, is listed in `skipped`.

## Limits

- Boiler thermal efficiency is a harmonic mean weighted by authored nominal
  **delivered** capacity: `sum(Q) / sum(Q / eta)`. All efficiencies and present
  capacities must be finite and positive; otherwise the whole efficiency is
  omitted with named diagnostics. Genuinely missing capacities retain the
  explicitly disclosed existing arithmetic mean across all boilers. Autosized
  capacities are not harvested. Spread and weighting provenance travel with
  the value; nominal capacity shares do **not** establish annual dispatch
  equivalence or guarantee improved annual fuel use.
- DX COPs are harmonic means weighted by their corresponding authored rated
  cooling capacities. High- and low-speed COPs use their own capacity fields.
  If any capacity is genuinely missing, the existing arithmetic mean across
  all coils is disclosed and used; invalid COPs or present capacities omit
  that aggregate with named diagnostics. Autosized capacities are not
  harvested, and rated-capacity shares do not establish annual cooling
  dispatch equivalence.
- Fan total efficiency is weighted by authored design air power (`pressure
  rise * design flow`); fan motor efficiency is weighted by inferred shaft
  output (`air power / total efficiency * motor efficiency`). These are
  harmonic means. A `FanSystemModel` whose power is specified independently of
  total efficiency does not supply a weight on this basis. Pump motor efficiency is
  weighted by authored shaft power (`rated electrical power * motor
  efficiency`). SHW thermal efficiency is weighted by authored heater output
  capacity. A stratified tank uses the sum for simultaneous operation or the
  larger capacity for master/slave operation. Passive zero-capacity tanks
  do not contribute.
  Missing weights trigger an explicitly disclosed arithmetic mean across all
  members, while invalid or unreadable values omit the aggregate. Autosized
  values are not harvested, and nominal power/capacity shares do not establish
  annual dispatch equivalence.
- A recipe records the dominant economizer type and DCV state weighted by
  authored air-loop design flow. If any flow is unavailable, the disclosed
  unweighted majority is used; a tie or invalid flow is unresolved and is not
  applied. The limits associated with the dominant economizer type come from
  its highest-flow source loop. Applying one policy to rebuilt loops is a
  lossy building-wide summary, not per-loop or annual-control equivalence.
  In a controlled Toronto comparison (#212), applying the dominant
  outdoor-air policy raised occupied heating unmet hours from 92.25 to
  115.25. Check ventilation and occupied service before using a mixed-control
  recipe to compare annual energy.
- **SHGC is an assembly property, not pane solar transmittance.** The writer
  reads it only from a single-layer SimpleGlazing construction with finite
  `0 < SHGC < 1`. StandardGlazing does not supply it. Incomplete class coverage
  omits class SHGC, with known/total counts and areas in `from.shgc_coverage`
  and named field omissions in `unreadable`; U and VT remain separate.
  A valid authored SHGC remains legitimate input. Invalid authored values
  are rejected and warned; preserving valid target SHGC is reported as
  preservation, not applying source SHGC. Rounded generic cache names are
  not proof of that preservation: a candidate with different actual SHGC
  is replaced by fresh, checked material/construction objects without changing
  any cached/shared object. Failed staging or assignment leaves the target
  unchanged and is named in `skipped`.
  **Regenerate older generated recipes from their source models:** previously
  fabricated numeric SHGC and partial-class means cannot be distinguished
  retrospectively from legitimate authored numbers.
- A rebuilt model is representative of its source for loads, envelope and
  equipment performance, and only approximately for HVAC.
- Preserving source-loop identities in a description does not preserve them
  in a build. The WSHP builder reuses `Heat Pump Loop` across accepted groups.
  The reader checks actual connections after all accepted groups are built
  and reports collapsed/split connections, changed plants, and unverified
  topology in `skipped` and the audit.
- Fan pressure rise is flow-weighted by class (#202); it remains a single
  scalar per fan class, not an individual-fan reconstruction.
- Exhaust fans the source kept are orphaned when its HVAC is torn down
  (#201), so count Severe errors against the source before you trust a
  rebuilt run.
- Every aggregate in a recipe records its spread. An exact U-value match after
  a round trip shows that the averaging is stable, not that nothing was lost.

Contributor notes, and the reasoning behind each rule, are in
[`CLAUDE.md`](CLAUDE.md).
