"""Named plant templates, loaded from data/plants.json (#261 step 3).

A template stands for exactly the catalogue-row keys `build_system` reads to
build one hot-water or chilled-water plant. Three things use it:

- **The loader shim** (`expand`). A catalogue row, a composite part's
  ``config`` or an ``alias_config`` entry MAY write ``hw_plant`` /
  ``chw_plant`` instead of the raw keys. `catalog` expands every reference
  AT LOAD, so every reader — the builder, the taxonomy, classify, the stock
  identifier — still sees raw keys, and a reference that cannot be expanded
  refuses the catalogue load, long before any model is touched.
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

1. a row's own reference, which expands to its template's keys;
2. the row's explicit keys, which may only AGREE with that reference's plant
   identity — restating a key is accepted, changing what the plant is is
   refused;
3. a composite part's ``config`` over its part row, or ``alias_config`` over
   the row a retired name resolves to. A reference HERE expands to its
   template's DEFAULT-FILLED identity — every identity key the plant reads,
   at the builder's default where the template states none — so it replaces
   whatever plant the layer below built. After merging, the result must build
   exactly the referenced plant, and a lower-layer key the referenced plant
   cannot take (``hw_supply`` or ``hw_controls`` on a non-heat-pump plant, a
   profile or part-load class on a heat pump) is refused rather than dropped;
4. caller ``config`` overrides, as before — a caller may override any plant
   key, so the merged config's plant is derived again from its keys and its
   requirements, not the row's, are the ones checked. A caller may not pass a
   reference itself: it is a catalogue authoring form.

A row's own reference is NOT default-filled, so a row authored with one
resolves exactly as its raw-key twin; it has no lower layer to replace.

Identity is construction only. ``hw_controls`` is control, not identity
(#261's table), so it never selects a template; it is what a requirement may
constrain. Stdlib only, except `check_requirements`, which asks the plant and
fan-coil builders their own questions.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from btap.modeling.hvac._cache import freeze_json, thaw_json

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
        'boiler_type': None,
    }),
    'chilled_water': ('needs_chiller', {
        'chiller_type': 'Scroll',
        'chw_source': 'water_cooled',
        'chilled_water_profile': None,
    }),
}

#: `plant_of` for a config that builds a plant no template describes.
UNLISTED = 'unlisted'

#: Hot-water sources that are a HEAT-PUMP plant with one backup boiler: they
#: take ``hw_controls`` (heat-pump control) and no boiler profile, part-load
#: class or ``boiler_type``. Only the air-to-water plant takes ``hw_supply``; the
#: ground-source plant (D-117) runs the low-temperature loop only.
HEAT_PUMP_SOURCES = ('awhp', 'gshp')

#: What a requirement's `serves` may name. Each is answered by the builder
#: that builds the terminals, so the requirement can never disagree with it.
SERVES = ('four_pipe_fan_coils',)

_TEMPLATE_KEYS = frozenset({'id', 'loop', 'display', 'config', 'requires'})
_REQUIREMENT_KEYS = frozenset({'serves', 'loop_reset_c', 'reason', 'source'})
_RESET_BOUNDS = frozenset({'cold_equals_c', 'mild_at_least_c'})

_cache_state = None


def default(loop, key):
    """The builder's default for one identity key of `loop`."""
    return IDENTITY[loop][1][key]


def _canonical(value):
    """A hashable, number-normalised form: 15 and 15.0 are one profile."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, Mapping):
        return json.dumps({str(k): _canonical(v) for k, v in value.items()}, sort_keys=True)
    if isinstance(value, (list, tuple)):
        return json.dumps([_canonical(v) for v in value])
    return repr(value)


def _relevant(config, loop):
    """``{key: value}`` of the identity keys the builder READS for `config`'s
    plant on `loop`, defaults filled. Keys it ignores for the chosen source
    are dropped: a district plant reads no boiler fuel or chiller kind,
    `hw_supply` applies only to a heat pump, and a heat pump takes no profile,
    part-load class or boiler type."""
    values = {key: config.get(key, fallback) for key, fallback in IDENTITY[loop][1].items()}
    if loop == 'hot_water':
        source = values['hw_source']
        if source != 'awhp':
            values.pop('hw_supply')
        if source in HEAT_PUMP_SOURCES:
            values.pop('boiler_part_load_curve_class')
            values.pop('hot_water_profile')
        if source != 'boiler':
            values.pop('boiler_type')
        if source == 'district':
            values.pop('boiler_fuel')
    elif values['chw_source'] in ('district', 'gshp'):
        # Neither builds a chiller, so neither reads a chiller kind.
        values.pop('chiller_type')
    return values


def identity(config, loop):
    """What plant `config` builds on `loop`, as a hashable tuple, or None when
    it builds none."""
    if not config.get(IDENTITY[loop][0]):
        return None
    return tuple(sorted((key, _canonical(value))
                        for key, value in _relevant(config, loop).items()))


def filled(plant):
    """A template's DEFAULT-FILLED identity: its flag and every identity key
    its plant reads, at the builder default where the template states none."""
    flag = IDENTITY[plant['loop']][0]
    return thaw_json({flag: True, **_relevant(plant['config'], plant['loop'])})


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
            if requirement.get('serves') not in SERVES:
                raise RuntimeError(f'{where}: a requirement serves one of {list(SERVES)}')
            bounds = requirement.get('loop_reset_c')
            if not bounds or set(bounds) - _RESET_BOUNDS or loop != 'hot_water':
                raise RuntimeError(
                    f'{where}: loop_reset_c takes {sorted(_RESET_BOUNDS)} on a hot-water plant')
        by_id[plant['id']] = plant
        by_identity[key] = plant
    return by_id, by_identity


def _cached_state():
    """The complete immutable pair of plant indexes, published atomically."""
    global _cache_state
    state = _cache_state
    if state is None:
        data = json.loads(PLANTS_PATH.read_text(encoding='utf-8'))['plants']
        by_id, by_identity = _validate(data)
        frozen_by_id = {plant_id: freeze_json(plant)
                        for plant_id, plant in by_id.items()}
        state = (freeze_json(frozen_by_id), freeze_json({
            identity: frozen_by_id[plant['id']]
            for identity, plant in by_identity.items()
        }))
        _cache_state = state
    return state


def plants():
    """``{id: template}``, validated on first load."""
    return _cached_state()[0]


def _templates_by_identity():
    return _cached_state()[1]


def _inapplicable(merged, loop):
    """Keys `merged` carries that its own plant cannot take — refused by
    `plant_loops.validate_plant_config` at preflight, so refused here at load
    instead, where a reference brought them together."""
    if loop != 'hot_water' or not merged.get('needs_boiler'):
        return []
    source = merged.get('hw_source', default('hot_water', 'hw_source'))
    if source not in HEAT_PUMP_SOURCES:
        stray = [k for k in ('hw_supply', 'hw_controls')
                 if k in merged and (k == 'hw_supply' or merged[k] is not None)]
        if source != 'boiler' and merged.get('boiler_type') is not None:
            stray.append('boiler_type')
        return sorted(stray)
    stray = [k for k in ('boiler_part_load_curve_class', 'hot_water_profile', 'boiler_type')
             if merged.get(k) is not None]
    if source != 'awhp' and 'hw_supply' in merged:
        stray.append('hw_supply')
    return sorted(stray)


def _remedy(stray):
    """What a layer CAN do about lower-layer keys its plant cannot take.
    `validate_plant_config` refuses only a non-None ``hw_controls``,
    ``boiler_part_load_curve_class``, ``hot_water_profile`` or ``boiler_type``, so setting one
    to null in this layer works; it refuses ``hw_supply`` whenever the key is
    PRESENT, so no layer can clear it."""
    nullable = [k for k in stray if k != 'hw_supply']
    parts = []
    if nullable:
        parts.append('Set ' + ', '.join(f'"{k}": null' for k in nullable)
                     + ' in this layer to clear '
                     + ('it' if len(nullable) == 1 else 'them') + '.')
    if 'hw_supply' in stray:
        parts.append('hw_supply cannot be cleared by any layer: author this '
                     "plant's raw keys on a row of its own instead of a reference "
                     'over the row below.')
    return ' '.join(parts)


def expand(layer, where='a catalogue row', lower=None):
    """Replace a layer's ``hw_plant`` / ``chw_plant`` references with the keys
    they stand for. Returns `layer` itself when it carries none.

    With no `lower`, the layer is a ROW: a reference expands to its
    template's keys. With `lower` — the config this layer is merged over — it
    expands to the template's default-filled identity, so it replaces the
    lower layer's plant, and the merged result must build exactly that plant.

    Refuses an unknown id, a reference on the wrong field, explicit keys in
    the same layer that would build a different plant than the reference
    names, and (with `lower`) a merge that does not build the referenced plant
    or keeps a lower key that plant cannot take.
    """
    refs = {field: layer[field] for field in REFERENCE_FIELDS if field in layer}
    if not refs:
        return layer
    out = thaw_json({key: value for key, value in layer.items()
                     if key not in REFERENCE_FIELDS})
    explicit = dict(out)
    templates = plants()
    for field, plant_id in refs.items():
        plant = templates.get(plant_id) if isinstance(plant_id, str) else None
        if plant is None:
            raise ValueError(
                f'{where}: {field} {plant_id!r} names no plant in plants.json; '
                f'known: {sorted(templates)}')
        loop = REFERENCE_FIELDS[field]
        if plant['loop'] != loop:
            raise ValueError(
                f'{where}: {field} must name a {loop} plant, and {plant_id!r} is '
                f"a {plant['loop']} plant")
        base = thaw_json(plant['config']) if lower is None else filled(plant)
        merged = {**base, **out}
        if identity(merged, loop) != identity(plant['config'], loop):
            flag, keys = IDENTITY[loop]
            clashing = sorted(k for k in (flag, *keys)
                              if k in explicit and explicit[k] != base.get(k, keys.get(k)))
            raise ValueError(
                f'{where}: {field} {plant_id!r} conflicts with its explicit keys '
                f'{clashing}; a reference may be restated, never contradicted')
        out = merged
    if lower is not None:
        combined = {**lower, **out}
        for field, plant_id in refs.items():
            loop = REFERENCE_FIELDS[field]
            built = plant_of(combined)[loop]
            if built != plant_id:
                raise ValueError(
                    f'{where}: {field} {plant_id!r} merged over its lower layer '
                    f'builds {built!r}, not the plant it names')
            stray = _inapplicable(combined, loop)
            if stray:
                raise ValueError(
                    f'{where}: {field} {plant_id!r} cannot take {stray} from the '
                    f'layer below, and a layer cannot delete a key. {_remedy(stray)}')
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


def _serves(what, config):
    """Ask the builder of the served terminals. `four_pipe_fan_coils` is the
    fan-coil family's own predicate: anything but 'TPFC' — None, lower case —
    builds four-pipe coils."""
    if what == 'four_pipe_fan_coils':
        from btap.modeling.hvac.systems import fan_coils
        return (config.get('family') == 'fan_coils' and not fan_coils.is_two_pipe(
            config.get('fan_coil_type', fan_coils.DEFAULT_FAN_COIL_TYPE)))
    raise ValueError(f'unknown requirement target {what!r}')


def check_requirements(config):
    """Refuse a fully merged, non-composite config whose plant declares a
    requirement the config does not meet. Mutates nothing."""
    for plant_id in plant_of(config).values():
        if plant_id in (None, UNLISTED):
            continue
        for requirement in plants()[plant_id]['requires']:
            if not _serves(requirement['serves'], config):
                continue
            from btap.modeling.hvac.systems import plant_loops
            supply = config.get('hw_supply', default('hot_water', 'hw_supply'))
            cold, mild = plant_loops.heat_pump_controls(
                supply, config.get('hw_controls'))['loop_reset_c']
            bounds = requirement['loop_reset_c']
            short = []
            if 'cold_equals_c' in bounds and cold != float(bounds['cold_equals_c']):
                short.append(f"cold end {cold:g} C, not {bounds['cold_equals_c']:g} C")
            if 'mild_at_least_c' in bounds and mild < float(bounds['mild_at_least_c']):
                short.append(f"mild end {mild:g} C, below {bounds['mild_at_least_c']:g} C")
            if short:
                raise ValueError(
                    f"'{config.get('id')}': plant {plant_id!r} serving "
                    f"{requirement['serves'].replace('_', ' ')} needs hw_controls "
                    f'loop_reset_c with {bounds}, and the merged config gives '
                    f"[{cold:g}, {mild:g}] ({'; '.join(short)}): "
                    f"{requirement['reason']} ({requirement['source']}). An "
                    'hw_controls override REPLACES the row\'s whole hw_controls '
                    '(it is not merged key by key), so restate loop_reset_c with '
                    'any other hw_controls key. Refused before any model change.')


def refuse_caller_references(config, system_id):
    """A caller does not pass a reference inside ``config``: there it is a
    catalogue authoring form. A caller chooses a plant with
    ``build_system(..., hw_plant=, chw_plant=)`` instead. Refused before
    preflight."""
    passed = sorted(set(map(str, config)) & set(REFERENCE_FIELDS))
    if passed:
        keywords = ', '.join(f'{k}={config[k]!r}' for k in passed)
        raise ValueError(
            f"'{system_id}': {passed} inside config are catalogue-row declarations; "
            f'choose a plant with build_system(..., {keywords}) instead '
            '(btap.modeling.plants() lists them)')


#: `build_system`'s keyword for each loop (#261 step 5).
SELECT_KEYWORDS = {'hw_plant': 'hot_water', 'chw_plant': 'chilled_water'}

#: Row keys that NAME or DESCRIBE a row and build nothing. Two configs equal
#: on everything else build the same system — "reproduces a catalogue row",
#: judged by configuration, never by name (the #265 pair harness's notion,
#: tests/necb/plant_pair_support.py, which uses this function).
META_KEYS = frozenset({'id', 'legacy_name', 'aliases', 'display', 'comment', 'origin'})


def effective(config):
    """`config` as it builds: plant defaults filled, an unset ``hw_controls``
    dropped, and the naming keys removed."""
    out = thaw_json(config)
    for flag, keys in IDENTITY.values():
        if out.get(flag):
            for key, value in keys.items():
                out.setdefault(key, value)
    if out.get('hw_controls') is None:
        out.pop('hw_controls', None)
    return {k: v for k, v in out.items() if k not in META_KEYS}


def listing():
    """``[{'id', 'loop', 'display'}]`` for every template, in plants.json order."""
    return [{'id': p['id'], 'loop': p['loop'], 'display': p['display']}
            for p in plants().values()]


def select(config, selection, where):
    """`config` with each selected loop's plant replaced by a template
    (`build_system(..., hw_plant=, chw_plant=)`, #261 step 5).

    The selection is the TOP layer, applied over the fully merged config the
    way a higher-layer reference expands (`expand` with `lower`): the
    template's default-filled identity, then a check that the result builds
    exactly that plant. Unlike a catalogue layer it REPLACES the loop rather
    than refusing what it cannot delete: the loop's identity keys are removed
    first, and ``hw_controls`` — heat-pump control — is kept only when the
    target is a heat-pump plant. That is how the plant-pair enumeration
    authors a pair (tests/necb/plant_pair_support.py `_strip_loop`).

    Refuses, mutating nothing: an unknown id, an id of the other loop, and a
    config that builds no such loop. A template never ADDS a loop: whether a
    terminal is wired to a plant is the family builder's decision, so a plant
    on a row whose terminals use none would be a loop nothing serves.
    """
    out = thaw_json(config)
    templates = plants()
    for keyword, plant_id in selection.items():
        loop = SELECT_KEYWORDS[keyword]
        same_loop = sorted(pid for pid, p in templates.items() if p['loop'] == loop)
        # Only a string can name a plant: a list or dict is unhashable and
        # used to escape as a bare TypeError (Fable, review of #270).
        plant = templates.get(plant_id) if isinstance(plant_id, str) else None
        if plant is None:
            raise ValueError(f'{where}: {keyword}={plant_id!r} names no plant; '
                             f'choose from {same_loop}')
        if plant['loop'] != loop:
            raise ValueError(f'{where}: {keyword}= takes a {loop} plant, and '
                             f"{plant_id!r} is a {plant['loop']} plant; choose from {same_loop}")
        if plant_of(out)[loop] is None:
            raise ValueError(f'{where} builds no {loop} plant, so {keyword}= has nothing '
                             'to replace; choose a catalogue row that builds one')
        flag, keys = IDENTITY[loop]
        out = {k: v for k, v in out.items() if k not in (flag, *keys)}
        heat_pump = plant['config'].get('hw_source') in HEAT_PUMP_SOURCES
        if loop == 'hot_water' and not heat_pump:
            out.pop('hw_controls', None)
        out.update(filled(plant))
        if plant_of(out)[loop] != plant_id:
            raise RuntimeError(f'{where}: {keyword}={plant_id!r} did not select its plant')
        if heat_pump and out.get('hw_controls') is not None:
            from btap.modeling.hvac.systems import plant_loops
            supply = out.get('hw_supply', default('hot_water', 'hw_supply'))
            try:
                plant_loops.plant_heat_pump_controls(
                    plant['config']['hw_source'], supply, out['hw_controls'])
            except ValueError as error:
                fallback = list(plant_loops.HEAT_PUMP_LOOP_RESET_DEFAULTS[supply])
                raise ValueError(
                    f'{where}: {error}. The row\'s hw_controls {out["hw_controls"]} are '
                    f'heat-pump control and travel to {plant_id!r}, whose hw_supply is '
                    f"{supply!r}: pass config={{'hw_controls': None}} to take that plant's "
                    f'default reset {fallback}, or an hw_controls valid for {supply!r}.'
                ) from error
    return out
