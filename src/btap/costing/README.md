# btap.costing

Capital costing for OpenStudio models — HVAC equipment BOMs, envelope
assemblies, lighting fixtures, and SHW — consolidated into one subpackage
(D-77) so a single place owns the licensed-data seam.

## The licensed-data contract

The vendored CSVs are **unpriced placeholder schema copies** (RS-Means-derived
column layout). Real licensed values are injected at runtime and are **never
committed, never redistributed, never staged into the installer**:

Set `BTAP_COSTING_DIR` before starting BTAP to use your own `costs.csv` and
`costs_local_factors.csv`. The legacy name `OPENSTUDIO_COSTING_DIR` also
works. Missing tables fall back to the placeholders in [`data/`](data/).
An explicit `costs_csv=` overrides unit-cost rows by ID. The Python envelope
and lighting APIs also accept `local_factors_csv=` to replace the regional
factors table; HVAC and SHW read that table from the configured directory.

## Costing a model

### Quickstart: cost a proposed/reference pair from the CLI

With [`btap-compliance` installed](../../../README.md#installing), start
with a simulation-ready OpenStudio model tagged for NECB. The CLI adds HVAC
and envelope costs to both the proposed and NECB reference models.

Set `BTAP_COSTING_DIR` to the directory containing `costs.csv` and
`costs_local_factors.csv`, then pass the unit-cost file with `--costs-csv`:

```bash
export BTAP_COSTING_DIR=/secure/costing
btap-compliance building.osm --epw weather.epw \
  --costs-csv "$BTAP_COSTING_DIR/costs.csv" \
  --simulate sizing -o runs/building-cost
```

`--costs-csv` enables costing; setting the directory alone does not.
The CLI has no separate flag for the local-factors table, so keep both
licensed files in the configured directory outside your checkout.

`--simulate sizing` sizes the proposed and reference models, then costs them
without running the annual energy comparison. Exit code `6` (no
determination) is expected for a successful sizing-only run. Omit the
flag for the default annual compliance run. The `.ddy` beside the `.epw`
is used by default; pass `--ddy` if it is elsewhere. You can use
`--city NAME` **instead of** `--epw` to select installed weather
(`btap-compliance --list-cities`). The CLI uses the costing location
nearest the weather site's coordinates.

The run directory defaults to `./necb_run_<model>`; `-o` sets it explicitly.
Inspect:

- `report.json` for `proposed.cost` and `reference.cost` (HVAC, envelope,
  total, and resolved location) and `incremental_cost_proposed_vs_reference`;
- `audit.json` and `audit.txt` for costing classifications, location
  resolution, and warnings;
- `compliance_report.html` for the HTML report unless `--no-report` was used.

The CLI reports totals, not the complete priced bill of materials. For
itemized HVAC/envelope results, or to cost lighting and service hot water, use
the Python APIs below.

### Costing from Python

Every domain is costed with `btap.costing.<domain>.cost(model, …)` for
`envelope`, `hvac`, `lighting` and `shw`. Location selection follows the same
rules for each domain (#237):

- `city=` / `province_state=` name a row of [`data/locations.csv`](data/locations.csv), matched
  ignoring case; a place the table does not list is REFUSED with the nearest
  spellings, rather than priced at the 100 % regional fallback;
- if either value is omitted, the missing value comes from the location
  nearest the model's site. A model with no site (latitude 0, longitude 0)
  needs an explicit city and province or state. Attaching weather sets the site.

Lighting takes the code id, `code="necb2020"`, like every public function.

**HVAC costing needs equipment capacities.** Autosized capacities are not
available before sizing, so affected items can price at or near zero.
With `model` already loaded and `epw` and `ddy` set to your weather paths,
run sizing and costing on the same model in the same Python session:

```python
from btap import simulation
from btap.costing import hvac

simulation.run(model, run_dir="runs/size", weather={"epw": epw, "ddy": ddy},
               sizing_only=True)
result = hvac.cost(model, city="Toronto", province_state="Ontario")
print(result.total, result.by_category, result.items, result.warnings)
```

The HVAC report's `items` is the priced bill of materials. For envelope
costs, `envelope.cost(model, hdd=...).envelope` carries one
`surface_type_costs` row per construction, surface type and U-value, and a
`construction_costs` total per construction. Pass `hdd` (HDD18) so a slab on
grade below 7000 HDD also costs its 1.2 m Isoboard perimeter strip.
Basement floors are not costed.
Lighting and service-water heating have their own reports from
`lighting.cost(model, ...)` and `shw.cost(model)`. For models with daylighting
controls, lighting costing requires a `daylighting_areas` provider.

### HVAC inventory

To inspect the HVAC equipment and topology in a loaded OpenStudio model, use
`characterize` from
[`btap.modeling.hvac.classify`](../modeling/hvac/classify.py):

```python
from btap.modeling.hvac.classify import characterize

inventory = characterize(model)
print(inventory["zone_groups"])
print(inventory["plants"])
```

It returns serializable facts about zone groups, air loops, plant loops,
heating/cooling equipment and fuels. Costing also classifies air loops; any
structural guesses or loops it cannot place are reported as audit warnings.

## Layout

```
btap/costing/
  hvac/       Database, equipment quantifier, ventilation, ledger, report, geometry
  envelope/   Database, assemblies, quantities, thermal-bridging costs
  lighting/   Database, fixture sets + daylighting-sensor BOM
  shw.py      SHW costing on the hvac engine
  data/       shared placeholder pair + locations.csv; per-domain sheets below it
```

Dependencies: `btap.modeling` (it prices MODEL OBJECTS) and `btap.audit`.
**Never `btap.codes`** — import-linter's layered contract fails the build if
that ever changes. Where a costing rule needs NECB-owned geometry (the
daylighted-area sensors), the NECB layer passes a `daylighting_areas`
provider in, and `fixtures.cost` **raises** if controls exist and none was
given, rather than silently under-costing.

## Tests

```bash
.venv/bin/python -m pytest -q tests/costing/
```
