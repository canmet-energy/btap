"""Which topology x plant combinations the plant-pair sizing sweep verified.

`build_system(..., hw_plant=, chw_plant=)` discloses a combination that is no
shipped catalogue row, because the catalogue sizing sweep
(scripts/simulate_all_systems.py) gates the shipped rows only (#261 step 5).
A second sweep, scripts/simulate_plant_pairs.py, sizes every supported
non-row pair and seals a verdict, tests/fixtures/plant_pair_sizing_status.json.
That verdict is TEST evidence and does not ship; this module reads the
compact list the sweep script derives from it,
data/sizing_verified_pairs.json, which does ship and which a test pins equal
to the verdict (`simulate_plant_pairs.py --export-verified`).

The list records the digests of the catalogue (systems.json) and the plant
templates (plants.json) the verdict was sealed against. When either file no
longer matches, the pairs it names are no longer the pairs that were sized,
so the list is IGNORED and every non-row combination is disclosed again: a
stale list never silently suppresses the warning.

It also records `runtime_basis_sha256` (#282 item 7): a digest of what BUILDS
a pair that the installed package can recompute — every module and shipped
data file of `btap/modeling/hvac` (minus this list) and the private
top-level helpers (`btap/_*.py`), by package-relative path and content, plus
the OpenStudio SDK's version string. A builder edit or an SDK upgrade moves
it, and the list is ignored as above. It is narrower than the verdict's own
`sources_sha256` (which also covers the audit and simulation trees and the
sweep scripts, none of them installed as such); the verdict test still
guards that wider set in every lane with a StaleVerdictWarning. The export
refuses a stale verdict, so the basis it records is the one the verdict was
sealed on.
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

VERIFIED_PATH = Path(__file__).parent / 'data' / 'sizing_verified_pairs.json'
#: The package root, `btap/`; basis paths are relative to it, so a source
#: tree and an installed wheel name the same files the same way.
_PACKAGE = Path(__file__).resolve().parents[2]
#: The suffixes `pyproject.toml` ships under a `data/` directory.
_DATA_SUFFIXES = ('.json', '.csv', '.md', '.osm')
FINGERPRINT_SCHEMA = 2
AST_GRAMMAR_VERSION = (3, 11)
CATALOGUE_DOCUMENTATION_KEYS = ('comment', 'alias_config_comment')
_cache = None
_basis = None


class StaleVerdictWarning(UserWarning):
    """The sizing verdict covers the right pairs but was sealed against other
    inputs (catalogue, plants or source digests moved). Defined here, in the
    package, and not in a test module: pytest-xdist rebuilds a warning's class
    in the CONTROLLER process by importing its module, and the controller
    cannot import `tests` (CI runs uninstalled with only `src` on the path),
    so a test-module warning class crashed every worker the first time the
    verdict actually went stale (#279)."""


def pair_id(system_id, substitution):
    """The sweep's pair id: ``'<row id>|<loop>=<plant>+...'``, loops sorted.
    `substitution` maps loop -> plant id for the loops that CHANGED."""
    return system_id + '|' + '+'.join(f'{loop}={pid}' for loop, pid in sorted(substitution.items()))


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _ast_value(value):
    if isinstance(value, ast.AST):
        fields = []
        for name, child in ast.iter_fields(value):
            if name == 'type_params' and child == []:
                continue
            fields.append((name, _ast_value(child)))
        return [type(value).__name__, fields]
    if isinstance(value, list):
        return [_ast_value(child) for child in value]
    if isinstance(value, tuple):
        return [_ast_value(child) for child in value]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return ['float', value.hex()]
    if isinstance(value, complex):
        return ['complex', value.real.hex(), value.imag.hex()]
    if isinstance(value, bytes):
        return ['bytes', value.hex()]
    if value is Ellipsis:
        return ['ellipsis']
    raise TypeError(f'unsupported AST value: {type(value).__name__}')


def python_ast_digest(path):
    """Hash Python syntax, not comments or formatting.

    The parser uses the minimum supported grammar. Empty AST fields added by
    later Python versions are omitted, keeping the representation stable
    across supported interpreters. Docstrings and type comments remain part
    of the tree and therefore remain covered.
    """
    path = Path(path)
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path),
                     type_comments=True, feature_version=AST_GRAMMAR_VERSION)
    payload = json.dumps(_ast_value(tree), ensure_ascii=False,
                         separators=(',', ':')).encode('utf-8')
    prefix = f'btap-python-ast-v{FINGERPRINT_SCHEMA};grammar={AST_GRAMMAR_VERSION[0]}.{AST_GRAMMAR_VERSION[1]}\0'
    return hashlib.sha256(prefix.encode('ascii') + payload).hexdigest()


def catalogue_semantics(document):
    """Return canonical catalogue data excluding only authored comment text."""
    if isinstance(document, (str, Path)):
        document = json.loads(Path(document).read_text(encoding='utf-8'))
    data = {key: value for key, value in document.items()
            if key not in CATALOGUE_DOCUMENTATION_KEYS}
    data['systems'] = [
        {key: value for key, value in row.items() if key != 'comment'}
        for row in document['systems']
    ]
    return json.dumps(data, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'))


def catalogue_digest(document):
    """Hash catalogue meaning while ignoring the explicit documentation fields."""
    payload = catalogue_semantics(document).encode('utf-8')
    return hashlib.sha256(b'btap-catalogue-semantics-v1\0' + payload).hexdigest()


def _file_digest(root, relative):
    path = root / relative
    if path.suffix == '.py':
        return python_ast_digest(path)
    if relative == 'modeling/hvac/data/systems.json':
        return catalogue_digest(path)
    return _sha256(path)


#: Modules under `modeling/hvac` that build nothing: the catalogue page
#: generator, its icons and this verifier itself. Restyling the page, or changing how
#: verification is read, must not void the sizing evidence for every pair
#: (catalogue tree change, 2026-11-30). Anything a BUILD imports stays in.
PRESENTATION_ONLY = frozenset({'modeling/hvac/catalog_report.py',
                               'modeling/hvac/catalog_icons.py',
                               'modeling/hvac/sizing_verified.py'})


def basis_files(package=None):
    """The files `runtime_basis_digest` covers, as package-relative POSIX
    paths, sorted: every `.py` under `modeling/hvac` except the
    PRESENTATION_ONLY page generator, its shipped data files, and
    `btap/_*.py`. Never this list itself."""
    package = Path(package) if package else _PACKAGE
    hvac = package / 'modeling' / 'hvac'
    found = set()
    for path in hvac.rglob('*'):
        if not path.is_file() or '__pycache__' in path.parts or path.name == VERIFIED_PATH.name:
            continue
        rel = path.relative_to(hvac)
        if path.suffix == '.py' or (rel.parts[0] == 'data' and path.suffix in _DATA_SUFFIXES):
            found.add(path.relative_to(package).as_posix())
    found.update(path.relative_to(package).as_posix() for path in package.glob('_*.py'))
    return sorted(found - PRESENTATION_ONLY)


def row_data_files(package=None):
    """The DATA subset of `basis_files()`: every shipped file under
    `modeling/hvac/data/` a build may read (curves, the ccASHP speed table,
    sizing and energy-recovery tables, the catalogue and plants themselves).
    No `.py`: D-103 keeps machinery source hashes out of verdicts (code
    changes are caught by the verify lane RE-RUNNING the sweep with `--check`)."""
    return [rel for rel in basis_files(package) if rel.startswith('modeling/hvac/data/')]


def row_data_digest(package=None):
    """sha256 over all `row_data_files()`, path and normalized content."""
    root = Path(package) if package else _PACKAGE
    digest = hashlib.sha256()
    for rel in row_data_files(root):
        digest.update(rel.encode() + b'\0' + _file_digest(root, rel).encode() + b'\n')
    return digest.hexdigest()


def shared_row_data_digest(package=None):
    """Hash shared HVAC data, excluding systems.json's per-row configuration."""
    root = Path(package) if package else _PACKAGE
    digest = hashlib.sha256(b'btap-shared-hvac-data-v1\0')
    for rel in row_data_files(root):
        if rel == 'modeling/hvac/data/systems.json':
            continue
        digest.update(rel.encode() + b'\0' + _file_digest(root, rel).encode() + b'\n')
    return digest.hexdigest()


def _sdk_version():
    try:
        import openstudio
        return openstudio.openStudioLongVersion()
    except Exception:  # noqa: BLE001 - no SDK, no build; record that plainly
        return 'unavailable'


def runtime_basis_digest(package=None, sdk_version=None):
    """sha256 over normalized `basis_files()` and the SDK version.

    Python is represented by a versioned AST; systems.json is represented by
    canonical data without its comment fields. All other data remains byte
    hashed. Computed once per process for the installed package.
    """
    global _basis
    if package is None and sdk_version is None and _basis is not None:
        return _basis
    root = Path(package) if package else _PACKAGE
    digest = hashlib.sha256()
    digest.update(f'btap-runtime-basis-v{FINGERPRINT_SCHEMA}\0'.encode('ascii'))
    for rel in basis_files(root):
        digest.update(rel.encode() + b'\0' + _file_digest(root, rel).encode() + b'\n')
    digest.update(b'openstudio\0' + (sdk_version or _sdk_version()).encode())
    value = digest.hexdigest()
    if package is None and sdk_version is None:
        _basis = value
    return value


def verified_pairs():
    """The pair ids the sweep sized clean, or an empty set when the list is
    missing or was sealed against another catalogue, plant file, builder
    source or SDK."""
    global _cache
    from btap.modeling.hvac import catalog, plants
    key = (str(catalog.SYSTEMS_PATH), str(plants.PLANTS_PATH), str(VERIFIED_PATH))
    stamps = tuple(Path(p).stat().st_mtime_ns if Path(p).exists() else None for p in key)
    basis = runtime_basis_digest()
    if _cache is not None and _cache[0] == (key, stamps, basis):
        return _cache[1]
    found = frozenset()
    if VERIFIED_PATH.exists():
        data = json.loads(VERIFIED_PATH.read_text(encoding='utf-8'))
        if (data.get('catalogue_sha256') == catalogue_digest(catalog.SYSTEMS_PATH)
                and data.get('plants_sha256') == _sha256(plants.PLANTS_PATH)
                and data.get('runtime_basis_sha256') == basis):
            found = frozenset(data['pairs'])
    _cache = ((key, stamps, basis), found)
    return found


def is_verified(pair):
    """True when `pair` (a `pair_id`) sized clean in the current verdict."""
    return pair in verified_pairs()
