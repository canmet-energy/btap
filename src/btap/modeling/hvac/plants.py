"""Named plant templates, loaded from data/plants.json (#261 step 3).

A template stands for exactly the catalogue-row keys `build_system` reads to
build one hot-water or chilled-water plant. Three things use it:

- **The loader shim** (`expand`). A catalogue row MAY write ``hw_plant`` /
  ``chw_plant`` instead of the raw keys. `catalog.rows()` expands each
  reference into its template's keys, so every reader of a row — the builder,
  the taxonomy, classify, the stock identifier — still sees raw keys and
  nothing downstream learns that references exist.
- **The inventory** (`plant_of`). Which template a config's raw keys build,
  derived from the keys themselves, so no existing row had to be edited.
- **Compatibility** (`check_requirements`). What a plant needs from the FULLY
  MERGED config — row, ``alias_config`` and caller overrides — checked in
  `builder._preflight_resolved`, before any teardown.

A plant id is a DECLARATION, never a sharing key. It permits reuse and never
forces it: whether a build adopts an existing loop is decided by the reuse
predicates in `systems/plant_loops.py`, unchanged, and nothing here touches a
model.

Precedence, lowest first:

1. a reference's template keys;
2. the same layer's explicit keys, which may only AGREE with the reference's
   plant identity — restating a key is accepted, changing what the plant is
   is refused (`expand`);
3. ``alias_config`` (carried by a retired name), expanded the same way;
4. caller ``config`` overrides, as before — a caller may override any plant
   key, so the merged config's plant is derived again from its keys and its
   requirements, not the row's, are the ones checked. A caller may not pass a
   reference itself: it is a catalogue authoring form.

Identity is construction only. ``hw_controls`` is control, not identity
(#261's table), so it never selects a template; it is what a requirement may
constrain. Stdlib only, except `check_requirements`, which resolves controls
through the plant builder's own validator.
"""

from __future__ import annotations

import json
from pathlib import Path

PLANTS_PATH = Path(__file__).parent / 'data' / 'plants.json'

#: Row field -> the loop its reference must name.
REFERENCE_FIELDS = {'hw_plant': 'hot_water', 'chw_plant': 'chilled_water'}

#: Per loop: the flag that builds it, and each identity key with the default
#: `builder._build_system` reads when the key is absent. The builder reads
#: these same defaults from here, so the two cannot drift.
IDENTITY = {
    'hot_water': ('needs_boiler', {
        'boiler_fuel': 'NaturalGas',
        'hw_source': 'boiler',
        'hw_supply': 'low_temperature',
        'boiler_part_load_curve_class': None,
        'hot_water_profile': None,
    }),
    'chilled_water': ('needs_chiller', {
        'chiller_type': 'Scroll',
        'chw_source': 'water_cooled',
        'chilled_water_profile': None,
    }),
}

#: `plant_of` for a config that builds a plant no template describes.
UNLISTED = 'unlisted'

_TEMPLATE_KEYS = frozenset({'id', 'loop', 'display', 'config', 'requires'})
_REQUIREMENT_KEYS = frozenset({'when', 'when_defaults', 'hw_controls', 'reason', 'source'})

_plants = None
_by_identity = None


def default(loop, key):
    """The builder's default for one identity key of `loop`."""
    return IDENTITY[loop][1][key]


def _canonical(value):
    """A hashable, number-normalised form: 15 and 15.0 are one profile."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return json.dumps({str(k): _canonical(v) for k, v in value.items()}, sort_keys=True)
    if isinstance(value, (list, tuple)):
        return json.dumps([_canonical(v) for v in value])
    return repr(value)


def identity(config, loop):
    """What plant `config` builds on `loop`, as a hashable tuple, or None when
    it builds none. Defaults are filled exactly as the builder fills them, and
    keys the builder ignores for the chosen source are dropped: a district
    plant reads no boiler fuel or chiller kind, `hw_supply` applies only to a
    heat pump, and a heat pump takes no profile or part-load class."""
    flag, keys = IDENTITY[loop]
    if not config.get(flag):
        return None
    values = {key: config.get(key, fallback) for key, fallback in keys.items()}
    if loop == 'hot_water':
        source = values['hw_source']
        if source != 'awhp':
            values.pop('hw_supply')
        else:
            values.pop('boiler_part_load_curve_class')
            values.pop('hot_water_profile')
        if source == 'district':
            values.pop('boiler_fuel')
    elif values['chw_source'] == 'district':
        values.pop('chiller_type')
    return tuple(sorted((key, _canonical(value)) for key, value in values.items()))


def _validate(plants):
    by_id, by_identity = {}, {}
    for plant in plants:
        where = f"plants.json entry {plant.get('id')!r}"
        unknown = sorted(set(plant) - _TEMPLATE_KEYS)
        missing = sorted(_TEMPLATE_KEYS - set(plant))
        if unknown or missing:
            raise RuntimeError(f'{where}: unknown keys {unknown}, missing {missing}')
        if not isinstance(plant['id'], str) or not plant['id'] or plant['id'] == UNLISTED:
            raise RuntimeError(f'{where}: id must be a non-empty string other than {UNLISTED!r}')
        if plant['id'] in by_id:
            raise RuntimeError(f'{where}: duplicate id')
        loop = plant['loop']
        if loop not in IDENTITY:
            raise RuntimeError(f'{where}: loop must be one of {sorted(IDENTITY)}')
        flag, keys = IDENTITY[loop]
        stray = sorted(set(plant['config']) - {flag} - set(keys))
        if stray:
            raise RuntimeError(f'{where}: config keys {stray} are not {loop} plant identity')
        if plant['config'].get(flag) is not True:
            raise RuntimeError(f'{where}: config must set {flag}: true')
        key = identity(plant['config'], loop)
        if key in by_identity:
            raise RuntimeError(
                f'{where}: builds the same plant as {by_identity[key]["id"]!r}')
        for requirement in plant['requires']:
            odd = sorted(set(requirement) - _REQUIREMENT_KEYS)
            if odd or not requirement.get('reason') or not requirement.get('source'):
                raise RuntimeError(
                    f'{where}: a requirement needs a reason and a source '
                    f'(unknown keys {odd})')
            if requirement.get('hw_controls') and loop != 'hot_water':
                raise RuntimeError(f'{where}: hw_controls applies to a hot-water plant')
        by_id[plant['id']] = plant
        by_identity[key] = plant
    return by_id, by_identity


def plants():
    """``{id: template}``, validated on first load."""
    global _plants, _by_identity
    if _plants is None:
        data = json.loads(PLANTS_PATH.read_text(encoding='utf-8'))['plants']
        _plants, _by_identity = _validate(data)
    return _plants


def _templates_by_identity():
    plants()
    return _by_identity


def expand(layer, where='a catalogue row'):
    """Replace a layer's ``hw_plant`` / ``chw_plant`` references with the keys
    they stand for. Returns `layer` itself when it carries none.

    Refuses an unknown id, a reference on the wrong field, and explicit keys
    in the same layer that would build a DIFFERENT plant than the reference
    names. Explicit keys that agree are kept, so restating one is harmless.
    """
    refs = {field: layer[field] for field in REFERENCE_FIELDS if field in layer}
    if not refs:
        return layer
    out = {key: value for key, value in layer.items() if key not in REFERENCE_FIELDS}
    templates = plants()
    for field, plant_id in refs.items():
        plant = templates.get(plant_id)
        if plant is None:
            raise ValueError(
                f'{where}: {field} {plant_id!r} names no plant in plants.json; '
                f'known: {sorted(templates)}')
        loop = REFERENCE_FIELDS[field]
        if plant['loop'] != loop:
            raise ValueError(
                f'{where}: {field} must name a {loop} plant, and {plant_id!r} is '
                f"a {plant['loop']} plant")
        merged = {**plant['config'], **out}
        if identity(merged, loop) != identity(plant['config'], loop):
            flag, keys = IDENTITY[loop]
            clashing = sorted(k for k in (flag, *keys)
                              if k in out and out[k] != plant['config'].get(k, keys.get(k)))
            raise ValueError(
                f'{where}: {field} {plant_id!r} conflicts with its explicit keys '
                f'{clashing}; a reference may be restated, never contradicted')
        out = merged
    return out


def plant_of(config):
    """``{'hot_water': id, 'chilled_water': id}`` for the plants `config`'s raw
    keys build: an id, None when it builds no such plant, or UNLISTED when it
    builds one no template describes. Derived, never declared, so it reads
    rows that carry no reference exactly as rows that do."""
    by_identity = _templates_by_identity()
    out = {}
    for loop in IDENTITY:
        key = identity(config, loop)
        if key is None:
            out[loop] = None
        else:
            plant = by_identity.get(key)
            out[loop] = plant['id'] if plant else UNLISTED
    return out


def _applies(requirement, config):
    defaults = requirement.get('when_defaults') or {}
    return all(config.get(key, defaults.get(key)) == wanted
               for key, wanted in (requirement.get('when') or {}).items())


def check_requirements(config):
    """Refuse a fully merged, non-composite config whose plant declares a
    requirement the config does not meet. Mutates nothing."""
    for plant_id in plant_of(config).values():
        if plant_id in (None, UNLISTED):
            continue
        for requirement in plants()[plant_id]['requires']:
            if not _applies(requirement, config):
                continue
            wanted = requirement.get('hw_controls')
            if not wanted:
                continue
            from btap.modeling.hvac.systems import plant_loops
            supply = config.get('hw_supply', default('hot_water', 'hw_supply'))
            actual = plant_loops.heat_pump_controls(supply, config.get('hw_controls'))
            needed = plant_loops.heat_pump_controls(supply, wanted)
            short = {key: list(actual[key]) if isinstance(actual[key], tuple) else actual[key]
                     for key in wanted if actual[key] != needed[key]}
            if short:
                raise ValueError(
                    f"'{config.get('id')}': plant {plant_id!r} requires hw_controls "
                    f'{wanted} here, and the merged config has {short}: '
                    f"{requirement['reason']} ({requirement['source']}). "
                    'Refused before any model change.')


def refuse_caller_references(config, system_id):
    """A caller passes raw plant keys, never a reference: a reference is a
    catalogue authoring form, and accepting one per call would add a fifth
    layer to the precedence above. Refused before preflight."""
    passed = sorted(set(map(str, config)) & set(REFERENCE_FIELDS))
    if passed:
        raise ValueError(
            f"'{system_id}': {passed} are catalogue-row declarations; pass the "
            "plant's keys (see btap/modeling/hvac/data/plants.json) instead")
