#!/usr/bin/env python3
"""Generate the performance setter map (#183): the checklist a vintage set fills.

It has two parts: the equipment RATINGS (below) and the ENVELOPE, one row per
assembly, whose recipe reachability is derived from `btap.stock`'s writer and
reader (the recorded boundaries, the infiltration fields, and whether
coefficients reach `set_infiltration`) and whose legacy vintage values are
re-read with ``--legacy CHECKOUT`` from the pinned openstudio-standards.

A vintage (or retrofit) performance set replaces the NECB-derived ratings the
catalogue builds with. This map answers, for every scalar RATING field of every
SDK class `btap.modeling` constructs, who can set it:

* ``builder`` -- the catalogue builder, and from what: a performance-profile
  key, a data file, a bare literal, or a value passed in;
* ``recipe`` -- `btap.stock`'s recipe reader, after the build;
* ``necb`` -- the NECB reference rules in `btap.codes`;

plus the authored ``kind`` (``rating`` a vintage would change, or ``device``
physics it would not) and the ComStock metric that can supply it, if any.

Everything but the authored columns is DERIVED, statically:

* the classes are every ``openstudio.model.<Class>`` the modeling package
  names; their rating fields come from the SDK's C++ headers (read as text --
  no import), so a class that gains a rating field appears without an edit;
* the call sites are every call of a rating setter in ``src/btap``, including
  a setter named by a string (``_apply_dx_cop(..., 'setRatedCOP')``) or built
  by an f-string in ``getattr``;
* a site's layer is its package, EXCEPT a modeling rating helper (a public
  module-level ``set_*`` function): its layers are its callers'
  (``set_fan_efficiency_in_model`` is the recipe's, not a builder's).

A setter name shared by several classes (``setRatedCOP`` is on the DX cooling
AND heating coil) is attributed by the class the calling function names
(``getCoilCoolingDXSingleSpeeds``, ``openstudio.model.X``, ``to_X``); a site
the inference cannot place is an authored override in the map's ``sites``,
and an unplaced site fails ``--check``. That is what makes the map honest: a
new literal passed to a rating setter anywhere in `btap` fails until someone
records who sets that field.

``--check`` regenerates into memory and fails on any drift. Without the SDK it
re-derives everything but the per-class field lists, which it takes from the
committed map.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' / 'btap'
MAP = ROOT / 'tests' / 'fixtures' / 'performance_setter_map.json'
DOC = ROOT / 'docs' / 'PERFORMANCE_SETTER_MAP.md'
PROFILE = SRC / 'modeling' / 'hvac' / 'performance.py'
HEADERS = Path('/usr/local/openstudio-3.11.0/include/openstudio/model')

#: `rating`: a value a vintage set changes. `device`: equipment physics or an
#: operating limit it does not. `alias`: a deprecated duplicate of another
#: field, never to be set.
KINDS = ('rating', 'device', 'alias')
AUTHORED = ('kind', 'comstock', 'note')
#: The ComStock 2024 `out.params` metrics HBIX's building-stock service serves
#: (`/api/comstock/statistics/metrics`) that are equipment ratings.
COMSTOCK = (
    'out.params.dx_cooling_design_cop..cop',
    'out.params.dx_heating_design_cop..cop',
    'out.params.design_chiller_cop..cop',
    'out.params.heat_pump_cooling_average_cop..cop',
    'out.params.heat_pump_heating_average_cop..cop',
    'out.params.boiler_average_efficiency',
    'out.params.primary_gas_coil_average_efficiency',
    'out.params.air_system_fan_total_efficiency',
)

LAYER_OF_PACKAGE = {'modeling': 'builder', 'stock': 'recipe', 'codes': 'necb'}

#: A scalar rating setter: one numeric argument, named for a COP, efficiency,
#: EER, effectiveness, pressure rise or part-load ratio. Curves are NOT in
#: scope -- a curve is a separate axis of a vintage set (the profile's DX curve
#: keys), listed under ``profile_keys``.
_RATING = re.compile(
    r'\b(set(?!\w*Curve)\w*(?:COP|CoefficientofPerformance|CoefficientOfPerformance|'
    r'Efficiency|EER|Effectiveness\w*|PressureRise|PartLoadRatio)\w*)\s*\(\s*'
    r'(?:double|const Quantity|boost::optional<double>)')


def _modules(package: str = '') -> list[Path]:
    return sorted((SRC / package).rglob('*.py'))


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def built_classes() -> list[str]:
    """Every SDK model class the three layers name: `openstudio.model.X`
    (constructed or cast), `getXs()`/`getX()` and `to_X()`. The builders
    construct the catalogue; the recipe and the NECB rules also reach objects
    the catalogue never builds (the water heaters of an input model)."""
    found = set()
    for package in LAYER_OF_PACKAGE:
        for path in _modules(package):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if not isinstance(node, ast.Attribute):
                    continue
                if (node.attr[:1].isupper()
                        and isinstance(node.value, ast.Attribute)
                        and node.value.attr == 'model'
                        and isinstance(node.value.value, ast.Name)
                        and node.value.value.id == 'openstudio'):
                    found.add(node.attr)
                for prefix in ('get', 'to_'):
                    stem = node.attr[len(prefix):]
                    if node.attr.startswith(prefix) and stem[:1].isupper():
                        found.add(stem[:-1] if stem.endswith('s') else stem)
                        found.add(stem)
    return sorted(found)


def header_fields(classes, out_of_scope=()) -> dict[str, list[str]]:
    """Each class's scalar rating setters, from its SDK header."""
    fields = {}
    for name in classes:
        if name in out_of_scope:
            continue
        header = HEADERS / f'{name}.hpp'
        if not name.isidentifier() or not header.exists():
            continue
        text = re.sub(r'/\*.*?\*/', '', header.read_text(encoding='utf-8'),
                      flags=re.S)
        setters = sorted({m.group(1) for m in _RATING.finditer(text)})
        if setters:
            fields[name] = setters
    return fields


def profile_keys() -> list[str]:
    tree = ast.parse(PROFILE.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and getattr(node.targets[0], 'id', '') == 'DEFAULT_PERFORMANCE_PROFILE'):
            return [k.value for k in node.value.args[0].keys]
    raise SystemExit('DEFAULT_PERFORMANCE_PROFILE not found')


class _Function:
    def __init__(self, path, node, parents):
        self.path = path
        self.node = node
        self.name = node.name
        self.qualname = '.'.join([*parents, node.name])
        self.package = path.relative_to(SRC).parts[0]
        self.calls = set()
        self.hints = set()


def _functions():
    """Every function in `btap`, with the names it calls and the SDK classes
    it names (the attribution hints)."""
    out = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding='utf-8'))

        def visit(node, parents, path=path):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append(_Function(path, child, parents))
                    visit(child, [*parents, child.name])
                elif isinstance(child, ast.ClassDef):
                    visit(child, [*parents, child.name])

        visit(tree, [])
    for fn in out:
        for node in ast.walk(fn.node):
            if isinstance(node, ast.Call):
                callee = node.func
                name = (callee.attr if isinstance(callee, ast.Attribute)
                        else getattr(callee, 'id', None))
                if name:
                    fn.calls.add(name)
            if isinstance(node, ast.Attribute):
                fn.hints.add(node.attr)
            if isinstance(node, ast.Name):
                fn.hints.add(node.id)
    return out


def _hinted(hints, classes):
    """The classes a function names: `openstudio.model.X`, `getXs()`,
    `getX()`, `to_X()`."""
    named = set()
    for hint in hints:
        for prefix in ('get', 'to_', ''):
            if not hint.startswith(prefix):
                continue
            stem = hint[len(prefix):]
            for candidate in (stem, stem[:-1] if stem.endswith('s') else None):
                if candidate in classes:
                    named.add(candidate)
    return named


def _keys(expr: ast.AST, fn: _Function, line: int, word: str, depth=0) -> set[str]:
    """String keys of `<...word...>[key]` reads in an expression, following
    local names to their nearest earlier binding."""
    found = set()
    if depth > 2:
        return found
    for sub in ast.walk(expr):
        if (isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Constant)
                and isinstance(sub.slice.value, str)
                and word in ast.unparse(sub.value)):
            found.add(sub.slice.value)
        elif isinstance(sub, ast.Name):
            for bound in _bindings(fn, sub.id, line):
                found |= _keys(bound, fn, getattr(bound, 'lineno', line), word,
                               depth + 1)
    return found


def _source(arg: ast.AST, fn: _Function, line: int) -> tuple[str, list[str]]:
    """Where a setter's value comes from: a performance-profile key, a
    `build_system(config=)` key, or else what kind of expression it is."""
    keys = sorted(_keys(arg, fn, line, 'profile'))
    if keys:
        return 'profile', keys
    keys = sorted(_keys(arg, fn, line, 'config'))
    if keys:
        return 'config', keys
    text = ast.unparse(arg)
    if re.search(r'\bdata\(\)|\bjson\b|\brow\[|\brecord\[|_TABLE|table', text):
        return 'data', []
    params = {a.arg for a in [*fn.node.args.args, *fn.node.args.kwonlyargs]}
    names = {n.id for n in ast.walk(arg) if isinstance(n, ast.Name)}
    if names & params:
        return 'argument', []
    literal = all(
        isinstance(n, (ast.Constant, ast.UnaryOp, ast.USub, ast.Load,
                       ast.Call, ast.Attribute, ast.Name, ast.keyword))
        for n in ast.walk(arg))
    upper = names and all(n.isupper() or n == 'openstudio' for n in names)
    if isinstance(arg, ast.Constant) or upper or (literal and not names - {'openstudio'}):
        return 'literal', []
    return 'computed', []


def _bindings(fn: _Function, name: str, before: int | None) -> list[ast.AST]:
    """The expression a local name is bound to at line `before`: the nearest
    earlier assignment, `for` target (the iterable) or comprehension target.
    A name bound in both arms of an `if` is placed by the arm it is used in."""
    found = []
    for node in ast.walk(fn.node):
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                found.append((node.lineno, node.value))
        elif isinstance(node, ast.For):
            if isinstance(node.target, ast.Name) and node.target.id == name:
                found.append((node.lineno, node.iter))
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            for gen in node.generators:
                if isinstance(gen.target, ast.Name) and gen.target.id == name:
                    found.append((node.lineno, gen.iter))
    if before is not None:
        earlier = [item for item in found if item[0] <= before]
        found = [max(earlier, key=lambda item: item[0])] if earlier else []
    return [expr for _, expr in found]


def _receiver_classes(expr, fn, classes, line, depth=0) -> set[str]:
    """The SDK classes an expression evidently holds, following local names."""
    if depth > 3:
        return set()
    found = set()
    for node in ast.walk(expr):
        if isinstance(node, ast.Attribute):
            found |= _hinted({node.attr}, classes)
        elif isinstance(node, ast.Name):
            found |= _hinted({node.id}, classes)
            for bound in _bindings(fn, node.id, line):
                found |= _receiver_classes(bound, fn, classes,
                                           getattr(bound, 'lineno', line), depth + 1)
    return found


def _loop_values(fn: _Function, name: str) -> list[str] | None:
    """The literal strings a `for` variable takes, if its iterable is literal."""
    for node in ast.walk(fn.node):
        if not isinstance(node, ast.For) or not isinstance(node.iter, (ast.Tuple, ast.List)):
            continue
        target, items = node.target, node.iter.elts
        if isinstance(target, ast.Name) and target.id == name:
            values = [e.value for e in items if isinstance(e, ast.Constant)]
        elif isinstance(target, ast.Tuple):
            index = [getattr(t, 'id', None) for t in target.elts]
            if name not in index:
                continue
            at = index.index(name)
            values = [e.elts[at].value for e in items
                      if isinstance(e, ast.Tuple) and isinstance(e.elts[at], ast.Constant)]
        else:
            continue
        if len(values) == len(items):
            return [str(v) for v in values]
    return None


def _expand(joined: ast.JoinedStr, fn: _Function) -> list[str] | None:
    """Every string an f-string can produce, or None if a part is not literal."""
    options = ['']
    for part in joined.values:
        if isinstance(part, ast.Constant):
            choices = [part.value]
        elif isinstance(part.value, ast.Name):
            choices = _loop_values(fn, part.value.id)
            if choices is None:
                return None
        else:
            return None
        options = [o + c for o in options for c in choices]
    return options


def _setter_tables(path: Path, fields) -> dict[str, list[tuple[str, str]]]:
    """Module-level dispatch tables naming (class, rating setter) pairs:

    * a dict ``{'ClassName': (..., 'setX'), ...}``; or
    * a tuple of rows, each naming a model getter (``'getXs'``) and a setter,
      as `btap.stock.equipment.RATED` does. A staged row's setter belongs to
      its stage class (``XStageData``/``XSpeedData``), so the pair is placed
      on whichever of the three declares it.
    """
    setters = {s for names in fields.values() for s in names}
    tables = {}
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        target = (node.targets[0] if isinstance(node, ast.Assign)
                  else node.target if isinstance(node, ast.AnnAssign) else None)
        if not isinstance(target, ast.Name):
            continue
        pairs = []
        if isinstance(node.value, ast.Dict):
            pairs = [(key.value, sub.value)
                     for key, value in zip(node.value.keys, node.value.values)
                     if isinstance(key, ast.Constant) and isinstance(key.value, str)
                     for sub in ast.walk(value)
                     if isinstance(sub, ast.Constant) and sub.value in setters]
        elif isinstance(node.value, (ast.Tuple, ast.List)):
            for row in node.value.elts:
                if not isinstance(row, (ast.Tuple, ast.List)):
                    continue
                strings = [e.value for e in row.elts
                           if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                getters = [x[3:] for x in strings if x.startswith('get')]
                for setter in (x for x in strings if x in setters):
                    for getter in getters:
                        stem = getter[:-1] if getter.endswith('s') else getter
                        for cls in (stem, getter, f'{stem}StageData', f'{stem}SpeedData'):
                            if setter in fields.get(cls, ()):
                                pairs.append((cls, setter))
                                break
        if pairs:
            tables[target.id] = pairs
    return tables


def call_sites(fields):
    """Every rating-setter call in `btap`, one record per function and setter,
    with the classes its receiver evidently holds."""
    setters = {s for names in fields.values() for s in names}
    classes = set(fields)
    functions = _functions()
    sites, dynamic = {}, []

    def add(fn, setter, arg, receiver, line, forced=None):
        key = f'{_rel(fn.path)}::{fn.qualname}::{setter}'
        source, keys = _source(arg, fn, line) if arg is not None else ('argument', [])
        site = sites.setdefault(key, {'fn': fn, 'setter': setter, 'sources': set(),
                                      'profile': set(), 'config': set(),
                                      'receivers': set(), 'forced': set()})
        site['sources'].add(source)
        if source in ('profile', 'config'):
            site[source].update(keys)
        if forced:
            site['forced'].add(forced)
        else:
            site['receivers'] |= _receiver_classes(receiver, fn, classes, line)

    # Keyed by name across modules: `btap.stock.reader` dispatches through
    # `RATED`, which `btap.stock.equipment` defines.
    tables = {}
    for path in _modules():
        tables.update(_setter_tables(path, fields))

    for fn in functions:
        own = {id(n) for inner in ast.walk(fn.node)
               if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef))
               and inner is not fn.node for n in ast.walk(inner)}
        # getattr(obj, name)(value), where `name` comes from a setter table
        # this function reads: every (class, setter) pair in the table
        used = [t for name, t in tables.items() if name in fn.hints]
        if used and any(
                isinstance(n, ast.Call) and n.args and isinstance(n.func, ast.Call)
                and getattr(n.func.func, 'id', '') == 'getattr'
                and not isinstance(n.func.args[1], (ast.Constant, ast.JoinedStr))
                for n in ast.walk(fn.node) if id(n) not in own):
            for table in used:
                for cls, setter in table:
                    add(fn, setter, None, None, fn.node.lineno, forced=cls)
        for node in ast.walk(fn.node):
            if id(node) in own or not isinstance(node, ast.Call):
                continue
            callee = node.func
            value = node.args[0] if node.args else None
            if isinstance(callee, ast.Attribute) and callee.attr in setters:
                add(fn, callee.attr, value, callee.value, node.lineno)
            if (isinstance(callee, ast.Call)
                    and getattr(callee.func, 'id', '') == 'getattr'
                    and len(callee.args) == 2
                    and isinstance(callee.args[1], ast.JoinedStr)):
                names = _expand(callee.args[1], fn)
                if names is None:
                    pattern = ''.join(
                        re.escape(part.value) if isinstance(part, ast.Constant)
                        else r'\w+' for part in callee.args[1].values)
                    if any(re.fullmatch(pattern, s) for s in setters):
                        dynamic.append(f'{_rel(fn.path)}::{fn.qualname}')
                    continue
                for setter in names:
                    if setter in setters:
                        add(fn, setter, value, callee.args[0], node.lineno)
            # a setter named by a string argument: the receivers are the
            # call's other arguments (`_apply_dx_cop(.., getXs(), 'setY')`)
            for arg in node.args:
                if isinstance(arg, ast.Constant) and arg.value in setters:
                    others = ast.Tuple(elts=[a for a in node.args if a is not arg],
                                       ctx=ast.Load())
                    add(fn, arg.value, None, others, node.lineno)
    return sites, functions, dynamic


def _is_rating_helper(fn: _Function) -> bool:
    """A public module-level `set_*` function in `btap.modeling`: the helpers
    the recipe and the NECB rules call to apply a value they supply."""
    return '.' not in fn.qualname and fn.name.startswith('set_')


def layers(sites, functions):
    """A site's layers. In `btap.modeling` it is the builder's, unless it is
    in a rating helper (`set_fan_efficiency`, ...): then it is its callers'
    (transitively), because the caller supplies the value. The recipe also
    REBUILDS the HVAC through `build_system`, but a value the builder chooses
    is still the builder's, so reaching a builder site does not count."""
    by_name = {}
    for fn in functions:
        by_name.setdefault(fn.name, []).append(fn)
    callers = {id(fn): [c for c in functions if fn.name in c.calls and c is not fn]
               for fn in functions}
    memo = {}

    def of(fn, seen=()):
        if id(fn) in memo:
            return memo[id(fn)]
        if fn in seen:
            return set()
        if fn.package != 'modeling':
            out = {LAYER_OF_PACKAGE.get(fn.package, fn.package)}
        elif not _is_rating_helper(fn):
            out = {'builder'}
        else:
            out = set()
            for caller in callers[id(fn)]:
                out |= of(caller, (*seen, fn))
            out = out or {'builder'}
        memo[id(fn)] = out
        return out

    return {key: sorted(of(site['fn'])) for key, site in sites.items()}


def derive(fields, authored):
    sites, functions, dynamic = call_sites(fields)
    site_layers = layers(sites, functions)
    overrides = authored.get('sites', {})
    classes = set(fields)
    owners = {}
    for cls, names in fields.items():
        for setter in names:
            owners.setdefault(setter, set()).add(cls)

    rows = {f'{cls}.{setter}': {'builder': [], 'recipe': [], 'necb': []}
            for cls, names in fields.items() for setter in names}
    unplaced, derived_sites = [], {}
    for key, site in sorted(sites.items()):
        candidates = owners[site['setter']]
        if key in overrides:
            placed = set(overrides[key]['classes'])
        elif site['forced']:
            placed = site['forced']
        elif len(candidates) == 1:
            placed = set(candidates)
        elif site['receivers'] & candidates:
            placed = site['receivers'] & candidates
        else:
            hinted = _hinted(site['fn'].hints, classes) & candidates
            placed = hinted if len(hinted) == 1 else set()
        if not placed or not placed <= candidates:
            unplaced.append(key)
            continue
        entry = {'classes': sorted(placed), 'layers': site_layers[key],
                 'source': sorted(site['sources']),
                 'profile': sorted(site['profile']),
                 'config': sorted(site['config'])}
        derived_sites[key] = entry
        for cls in placed:
            for layer in site_layers[key]:
                rows[f'{cls}.{site["setter"]}'][layer].append(key)
    return rows, derived_sites, unplaced, dynamic


#: The ComStock 2024 `building-stock` fields that describe the envelope. The
#: U-values are in Btu/(h ft2 F): multiply by 5.678 for W/(m2 K).
COMSTOCK_ENVELOPE = (
    'out.params.average_wall_u_value..btu_per_ft2_f_hr',
    'out.params.average_roof_u_value..btu_per_ft2_f_hr',
    'out.params.average_window_u_value..btu_per_ft2_f_hr',
    'out.params.average_window_shgc',
    'out.params.average_window_vlt',
    'out.params.window_to_wall_ratio',
    'in.wall_construction_type',
    'in.window_type',
)
LEGACY_DATA = 'lib/openstudio-standards/standards/necb/{dataset}/data/{file}'
LEGACY_VINTAGES = ('BTAPPRE1980', 'BTAP1980TO2010')


def _literal(path: Path, name: str):
    """A module-level literal assignment, evaluated."""
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if (isinstance(node, ast.Assign)
                and getattr(node.targets[0], 'id', None) == name):
            return ast.literal_eval(node.value)
    raise SystemExit(f'{name} not found in {_rel(path)}')


def envelope_facts() -> dict:
    """What the recipe can carry for the envelope, read from the code."""
    stock = SRC / 'stock'
    boundaries = list(_literal(stock / 'envelope.py', 'ENVELOPE_BOUNDARIES'))
    disclosed = list(_literal(stock / 'envelope.py', 'DISCLOSED_BOUNDARIES'))
    written = [field for _, field in _literal(stock / 'loads.py', '_INFILTRATION_READERS')]
    read, coefficients = [], False
    for node in ast.walk(ast.parse((stock / 'reader.py').read_text(encoding='utf-8'))):
        if isinstance(node, ast.For) and isinstance(node.iter, ast.Tuple):
            for item in node.iter.elts:
                if (isinstance(item, ast.Tuple) and isinstance(item.elts[0], ast.Constant)
                        and str(item.elts[0].value).startswith('infiltration_')):
                    read.append(item.elts[0].value)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'set_infiltration'):
            coefficients |= any(k.arg == 'coefficients' for k in node.keywords)
    return {'boundaries': boundaries, 'disclosed': disclosed,
            'infiltration_written': written,
            'infiltration_read': read, 'infiltration_coefficients': coefficients}


def legacy_values(checkout: Path) -> dict:
    """The pinned gem's vintage envelope tables, from a git checkout that
    holds `legacy_pin/REF` (read with `git show`, so no worktree switch)."""
    import subprocess

    ref = (ROOT / 'legacy_pin' / 'REF').read_text(encoding='utf-8').strip()

    def show(dataset, file):
        path = LEGACY_DATA.format(dataset=dataset, file=file)
        return json.loads(subprocess.run(
            ['git', '-C', str(checkout), 'show', f'{ref}:{path}'],
            check=True, capture_output=True, text=True).stdout)

    out = {'ref': ref, 'source': LEGACY_DATA.format(dataset='<dataset>', file='<file>'),
           'vintages': {}}
    for vintage in LEGACY_VINTAGES:
        table = show(vintage, 'surface_thermal_transmittance.json')[
            'tables']['surface_thermal_transmittance']['table']
        values = {f'{b}/{s}': by_hdd for b, surfaces in table.items()
                  for s, by_hdd in surfaces.items()}
        shgc = show(vintage, 'window_characteristics.json')['tables']['SHGC']['table']
        values['shgc'] = [row['formula'] for row in shgc]
        constants = show(vintage, 'constants.json')
        constants = constants.get('constants', constants)
        values['infiltration'] = {
            k: (v['value'] if isinstance(v, dict) else v)
            for k, v in constants.items() if k.startswith('infiltration')}
        out['vintages'][vintage] = values
    return out


def envelope(authored: dict, facts: dict) -> tuple[dict, list[str]]:
    """The envelope rows with their derived reachability, and any problems."""
    section = authored.get('envelope', {})
    rows, problems = [], []
    covered = set()
    legacy = section.get('legacy', {}).get('vintages', {})
    for row in section.get('rows', []):
        row = dict(row)
        kind = row['recipe']['kind']
        if kind in ('opaque', 'fenestration'):
            wanted = row['recipe']['boundaries']
            covered |= set(wanted)
            missing = [b for b in wanted if b not in facts['boundaries']]
            row['reachable'] = not missing
            silent = [b for b in missing if b not in facts['disclosed']]
            row['why'] = (f'boundary {", ".join(silent)} is not recorded by the writer'
                          if silent else
                          f'boundary {", ".join(missing)} is disclosed by the writer '
                          '(listed under not_carried, with an audit warning) but not carried'
                          if missing else '')
        elif kind == 'infiltration_rate':
            row['reachable'] = bool(facts['infiltration_read'])
            row['recipe']['keys'] = facts['infiltration_read']
            row['why'] = '' if row['reachable'] else 'no infiltration field is read'
        elif kind == 'infiltration_coefficients':
            row['reachable'] = facts['infiltration_coefficients']
            row['why'] = ('' if row['reachable'] else
                          'the writer records no coefficients and the reader '
                          'passes none to set_infiltration')
        else:
            problems.append(f'envelope row {row["id"]}: unknown recipe kind {kind}')
            continue
        for metric in row.get('comstock', []):
            if metric not in COMSTOCK_ENVELOPE:
                problems.append(f'envelope row {row["id"]}: unknown ComStock field {metric}')
        for key in row.get('legacy', []):
            for vintage in LEGACY_VINTAGES:
                if key not in legacy.get(vintage, {}):
                    problems.append(f'envelope row {row["id"]}: no legacy {key} in {vintage}')
        rows.append(row)
    problems += [f'recipe boundary {b} is covered by no envelope row'
                 for b in facts['boundaries'] + facts['disclosed'] if b not in covered]
    if set(facts['infiltration_written']) != set(facts['infiltration_read']):
        problems.append('the writer records infiltration fields the reader does '
                        f'not read, or the reverse: {facts["infiltration_written"]} '
                        f'against {facts["infiltration_read"]}')
    return {'legacy': section.get('legacy', {}), 'facts': facts, 'rows': rows}, problems


def build(authored, fields, legacy=None):
    rows, sites, unplaced, dynamic = derive(fields, authored)
    authored_rows = authored.get('ratings', {})
    problems = [f'a getattr f-string setter the map cannot expand: {k}'
                for k in dynamic]
    problems += [f'unplaced call site (author its classes under "sites"): {k}'
                for k in unplaced]
    problems += [f'rating {k} has no authored kind ({"/".join(KINDS)})'
                 for k in rows if authored_rows.get(k, {}).get('kind') not in KINDS]
    problems += [f'authored rating {k} is not a field of a built class'
                 for k in authored_rows if k not in rows and authored_rows[k].get('kind')]
    problems += [f'{k}: ComStock metric {authored_rows[k]["comstock"]} is not known'
                 for k in rows if authored_rows.get(k, {}).get('comstock')
                 and authored_rows[k]['comstock'] not in COMSTOCK]
    problems += [f'authored site override {k} matches no call site'
                 for k in authored.get('sites', {}) if k not in sites and k not in unplaced]
    keys = profile_keys()
    authored_keys = authored.get('profile_keys', {})
    problems += [f'profile key {k} is not described under "profile_keys"'
                 for k in keys if k not in authored_keys]
    problems += [f'"profile_keys" names {k}, which the profile does not have'
                 for k in authored_keys if k not in keys]
    used = {k for s in sites.values() for k in s['profile']}
    for key, text in authored_keys.items():
        if text.startswith('field ') and key not in used:
            problems.append(f'profile key {key} claims a rating field but no '
                            'call site reads it')
    out = {
        'schema': 1,
        'generated_by': 'scripts/generate_performance_map.py',
        'fields': fields,
        'out_of_scope': authored.get('out_of_scope', {}),
        'profile_keys': authored_keys,
        'sites': {k: authored['sites'][k] for k in sorted(authored.get('sites', {}))},
        'ratings': {},
        'derived_sites': sites,
    }
    section = dict(authored.get('envelope', {}))
    if legacy is not None:
        section['legacy'] = legacy
    section['rows'] = [{k: v for k, v in row.items() if k not in ('reachable', 'why')}
                       for row in section.get('rows', [])]
    out['envelope'], envelope_problems = envelope({'envelope': section}, envelope_facts())
    problems += envelope_problems
    for key in sorted(rows):
        row = {field: authored_rows.get(key, {})[field] for field in AUTHORED
               if field in authored_rows.get(key, {})}
        row.update({layer: rows[key][layer] for layer in ('builder', 'recipe', 'necb')})
        out['ratings'][key] = row
    return out, problems


def _cell(sites, derived, with_source):
    parts = []
    for key in sites:
        path, function, _ = key.split('::')
        label = f'`{Path(path).name}` {function.split(".")[-1]}'
        if with_source:
            site = derived[key]
            how = (', '.join(f'`{k}`' for k in site['profile'])
                   or ', '.join(f'config `{k}`' for k in site['config'])
                   or '/'.join(site['source']))
            label += f' ({how})'
        parts.append(label)
    return '<br>'.join(parts) or '—'


def _legacy_cell(value) -> str:
    if isinstance(value, dict) and all(k.isdigit() for k in value):
        numbers = sorted(set(value.values()))
        if len(numbers) == 1:
            return f'{numbers[0]} at every HDD'
        return f'{numbers[0]}–{numbers[-1]} by HDD'
    if isinstance(value, list):
        return '<br>'.join(f'SHGC `{formula}`' for formula in value)
    if isinstance(value, dict):
        rate = value.get('infiltration_rate_m3_per_s_per_m2')
        terms = [f'{k.removeprefix("infiltration_").removesuffix("_term_coefficient")} {v}'
                 for k, v in value.items() if k.endswith('_coefficient')]
        return f'{rate} m³/s per m² exterior; ' + ', '.join(terms)
    return str(value)


def render_envelope(section) -> list[str]:
    legacy = section['legacy']
    lines = ['', '## Envelope', '',
             'One row per assembly a vintage set describes. **Recipe** is what '
             '`btap.stock` records and re-applies, and whether it can '
             '(derived from the writer and reader, so closing a gap flips the '
             'row). **Legacy** is the pinned openstudio-standards vintage table '
             f'(`{legacy["ref"][:12]}`, `{legacy["source"]}`; NREL '
             'TP-5500-46861 Tables 19–25), evidence of an approach and not an '
             'authority. A recipe U includes air films; whether a source\'s U is '
             'clear-field or already includes thermal bridging must be stated '
             'with it, or bridging is counted twice or not at all.', '',
             '| Assembly | Recipe | ComStock | Legacy pre-1980 | Legacy 1980–2010 |',
             '|---|---|---|---|---|']
    vintages = legacy['vintages']
    for row in section['rows']:
        keys = '<br>'.join(f'`{k}`' for k in row['recipe'].get('keys', []))
        recipe = keys if row['reachable'] else f'**not carried** ⚠ — {row["why"]}'
        comstock = '<br>'.join(f'`{m}`' for m in row['comstock']) or '—'
        cells = []
        for vintage in LEGACY_VINTAGES:
            cells.append('<br>'.join(_legacy_cell(vintages[vintage][key])
                                     for key in row['legacy']) or '—')
        lines.append(f'| {row["assembly"]} | {recipe} | {comstock} | {cells[0]} | {cells[1]} |')
    notes = [(row['assembly'], row['note']) for row in section['rows'] if row.get('note')]
    if notes:
        lines += ['']
        lines += [f'- **{assembly}**: {note}' for assembly, note in notes]
    return lines


def render(data) -> str:
    ratings, derived = data['ratings'], data['derived_sites']
    lines = [
        '# Performance setter map',
        '',
        '<!-- GENERATED by scripts/generate_performance_map.py from',
        '     tests/fixtures/performance_setter_map.json; do not hand-edit. -->',
        '',
        'Every scalar rating field of every SDK class the catalogue builders '
        'construct, and who can set it (#183). A vintage performance set fills '
        'the `rating` rows; `device` rows are equipment physics a vintage does '
        'not change. **Builder** shows where the catalogue takes the value from: '
        'a performance-profile key, a `build_system(config=)` key, `data` (a shipped table), `literal` (a value '
        'in code, not overridable), `argument` (passed in by the caller) or '
        '`computed`; **—** means the builder never sets it, so the field keeps '
        'its SDK (IDD) default. **Recipe** is what `btap.stock` can apply after the build; '
        '**NECB** is what the reference rules set. **ComStock** is the '
        '`building-stock` metric (HBIX `comstock-2024`) that can supply it: a '
        'modelled value for northern US stock from ComStock\'s own vintage '
        'templates, not a measurement.',
        '',
    ]
    gaps = [k for k, r in ratings.items()
            if r['kind'] == 'rating' and not r['recipe']
            and not any(derived[s]['profile'] or derived[s]['config']
                        for s in r['builder'])]
    lines += [f'**{len(ratings)} fields**, '
              f'{sum(r["kind"] == "rating" for r in ratings.values())} ratings. '
              f'**{len(gaps)} ratings** (⚠) can be set by no profile key, build-config '
              'key or recipe: a vintage set cannot reach them today.', '']
    lines += ['| Class | Field | Kind | Builder | Recipe | NECB | ComStock |',
              '|---|---|---|---|---|---|---|']
    for key, row in ratings.items():
        cls, setter = key.split('.')
        field = setter[3:]
        if key in gaps:
            field = f'**{field}** ⚠'
        comstock = f'`{row["comstock"]}`' if row.get('comstock') else '—'
        lines.append(
            f'| {cls} | {field} | {row["kind"]} | '
            f'{_cell(row["builder"], derived, True)} | '
            f'{_cell(row["recipe"], derived, False)} | '
            f'{_cell(row["necb"], derived, False)} | {comstock} |')
    lines += ['', '## Profile keys', '',
              'The performance profile (`btap.modeling.hvac.performance`) also '
              'carries keys that are not scalar ratings; what each drives:', '',
              '| Key | Drives |', '|---|---|']
    lines += [f'| `{k}` | {v} |' for k, v in data['profile_keys'].items()]
    notes = [(k, r['note']) for k, r in ratings.items() if r.get('note')]
    if notes:
        lines += ['', '## Notes', '']
        lines += [f'- **{k}**: {n}' for k, n in notes]
    lines += render_envelope(data['envelope'])
    return '\n'.join(lines) + '\n'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--check', action='store_true',
                        help='fail if the map or its document has drifted')
    parser.add_argument('--legacy', type=Path, metavar='CHECKOUT',
                        help='re-read the legacy vintage envelope tables from a '
                             'git checkout of openstudio-standards holding '
                             'legacy_pin/REF (otherwise the committed values stand)')
    args = parser.parse_args(argv)
    authored = json.loads(MAP.read_text(encoding='utf-8')) if MAP.exists() else {}
    if HEADERS.is_dir():
        fields = header_fields(built_classes(), authored.get('out_of_scope', {}))
    elif args.check and authored.get('fields'):
        fields = authored['fields']
        missing = set(fields) - set(built_classes())
        if missing:
            print(f'classes no longer built: {sorted(missing)}', file=sys.stderr)
            return 1
    else:
        print(f'SDK headers not found at {HEADERS}', file=sys.stderr)
        return 1
    legacy = legacy_values(args.legacy) if args.legacy else None
    data, problems = build(authored, fields, legacy)
    for problem in problems:
        print(problem, file=sys.stderr)
    text = json.dumps(data, indent=2, ensure_ascii=False) + '\n'
    doc = render(data) if not problems else None
    if args.check:
        stale = [p for p, new in ((MAP, text), (DOC, doc))
                 if new is not None and (not p.exists()
                                         or p.read_text(encoding='utf-8') != new)]
        for path in stale:
            print(f'{_rel(path)} is stale: run {data["generated_by"]}', file=sys.stderr)
        return 1 if problems or stale else 0
    MAP.write_text(text, encoding='utf-8')
    if doc is not None:
        DOC.write_text(doc, encoding='utf-8')
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
