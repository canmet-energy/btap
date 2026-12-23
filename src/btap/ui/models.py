"""In-memory OpenStudio model sessions and IDD-validated commands."""

from __future__ import annotations

import functools
import json
import math
import os
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from btap.audit import AuditLog
from btap.ui.catalog import CatalogError, get_catalog, get_object_type

MAX_MODEL_BYTES = 50 * 1024 * 1024
MAX_HISTORY_BYTES = MAX_MODEL_BYTES
MAX_HISTORY_ITEMS = 3
MAX_SCHEDULE_RULES = 500
STATE_FORMAT_VERSION = 1
TIMESTEPS_PER_HOUR = (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60)
_M3_PER_FT3 = 0.028316846592
_M3_PER_GALLON = 0.003785411784
_PA_PER_IN_H2O = 249.08891
_M2_PER_FT2 = 0.09290304
_BTU_PER_HOUR_PER_W = 3600 / 1055.05585262
_UNIT_CONVERSION_FACTORS = {
    ("J/kg-K", "Btu/lb-R"): 1 / 4186.8,
    ("Pa", "inH2O"): 1 / _PA_PER_IN_H2O,
    ("Pa", "ftH2O"): 1 / (_PA_PER_IN_H2O * 12),
    # Pairs the full-SDK catalog adds that openstudio.convert cannot do.
    ("W-s/m3", "W-min/gal"): _M3_PER_GALLON / 60,
    ("cm2", "in2"): 1 / 6.4516,
    # A temperature DIFFERENCE, which the IDD labels plain F: no offset.
    ("deltaC", "F"): 1.8,
    ("m2/person", "ft2/person"): 1 / _M2_PER_FT2,
    ("m3/hr", "gal/hr"): 1 / _M3_PER_GALLON,
    ("m3/hr-m2", "gal/hr-ft2"): _M2_PER_FT2 / _M3_PER_GALLON,
    ("m3/hr-person", "gal/hr-person"): 1 / _M3_PER_GALLON,
    ("m3/m2", "gal/ft2"): _M2_PER_FT2 / _M3_PER_GALLON,
    ("m3/person", "gal/person"): 1 / _M3_PER_GALLON,
    ("m3/s-W", "(ft3/min)/(Btu/h)"): 60 / _M3_PER_FT3 / _BTU_PER_HOUR_PER_W,
    ("m3/s-m", "gal/min-ft"): 60 / _M3_PER_GALLON * 0.3048,
    ("W-s/m3-Pa", "W-min/ft3-inH2O"): _M3_PER_FT3 * _PA_PER_IN_H2O / 60,
    ("W-s/m3-Pa", "W-min/gal-ftH2O"): _M3_PER_GALLON * _PA_PER_IN_H2O * 12 / 60,
    ("W/(m3/s)", "W/(ft3/min)"): _M3_PER_FT3 / 60,
    ("W/(m3/s)", "W/(gal/min)"): _M3_PER_GALLON / 60,
    ("W/m-K", "Btu-in/hr-ft2-R"): 12 * 0.577789318,
    ("W/m-K", "Btu/h-ft-F"): 0.577789318,
    ("W/m2", "W/ft2"): 0.09290304,
    ("m2", "ft2"): 10.7639104167097,
    ("m3", "ft3"): 35.31466672148859,
    ("m3/s", "ft3/min"): 2118.880003,
    ("m3", "gal"): 1 / _M3_PER_GALLON,
    ("m3/s", "gal/min"): 60 / _M3_PER_GALLON,
    # Gas property temperature coefficients: one kelvin is 1.8 rankine.
    ("J/kg-K2", "Btu/lb-R2"): 1 / 4186.8 / 1.8,
    ("J/kg-K3", "Btu/lb-R3"): 1 / 4186.8 / 1.8**2,
    ("W/m-K2", "Btu-in/hr-ft2-R2"): 12 * 0.577789318 / 1.8,
    ("W/m-K3", "Btu-in/hr-ft2-R3"): 12 * 0.577789318 / 1.8**2,
}
_LIBRARY_ENTRY_ID = "ui.generic-mineral-wool.v1"
_LIBRARY_MATERIAL_VALUES = {
    "A3": "MediumRough",
    "N1": 0.1,
    "N2": 0.04,
    "N3": 40,
    "N4": 840,
    "N5": 0.9,
    "N6": 0.7,
    "N7": 0.7,
}
_SAFE_OBJECT_ACTION_TYPES = {"Material", "Schedule:Constant"}
_SAFE_OBJECT_CONSOLIDATE_TYPES = {"Material"}
_SAFE_OBJECT_CONSOLIDATION_REFERRERS = {"Construction"}
# Sizing objects belong one-to-one to their zone, system or plant loop.
_OWNED_SINGLETON_TYPES = {"Sizing:Zone", "Sizing:System", "Sizing:Plant"}
_TOPOLOGY_REFERENCE_LISTS = {
    "AirLoopOAEquipmentLists",
    "AirPrimaryLoops",
    "BranchLists",
    "ConnectionNames",
    "ConnectionObject",
    "ConnectorLists",
    "Node",
    "OutdoorAirMixers",
    "PlantLoops",
    "PortLists",
    "ZoneMixers",
}


def _is_topology_reference(field: dict) -> bool:
    return bool(_TOPOLOGY_REFERENCE_LISTS.intersection(field.get("object_lists", ())))


def _require_writable(schema: dict) -> None:
    """Refuse edits to a read-only catalog type (EMS, plugins, co-simulation)."""
    if schema.get("read_only"):
        raise ValueError(
            f"{schema['idd_name']} is read-only in this interface: its fields hold "
            "programs or endpoints that EnergyPlus runs during a simulation"
            if schema["read_only"] == "program"
            else f"{schema['idd_name']} is managed by the OpenStudio SDK and is read-only"
        )


@functools.cache
def _copyable_object_types() -> tuple[str, ...]:
    """Catalog types that copy/delete may target; each operation verifies its effects."""
    try:
        import openstudio
    except ImportError:
        return ()

    factory = openstudio.IddFactory.instance()
    result = []
    for object_type, schema in get_catalog()["objects"].items():
        idd = factory.getObject(schema["idd_name"])
        if (
            object_type not in _OWNED_SINGLETON_TYPES
            and not schema.get("read_only")
            and idd.is_initialized()
            and not idd.get().properties().unique
        ):
            result.append(object_type)
    return tuple(sorted(result))


@functools.cache
def _creatable_object_types() -> tuple[str, ...]:
    """Shareable resource types (curves, schedules, materials, definitions…) that
    can be created on their own; equipment and geometry need their own workflows."""
    try:
        import openstudio
    except ImportError:
        return ()

    factory = openstudio.IddFactory.instance()
    scratch = openstudio.model.Model()
    result = []
    for object_type in _copyable_object_types():
        idd = factory.getObject(get_object_type(object_type)["idd_name"])
        added = scratch.addObject(openstudio.IdfObject(idd.get()))
        if added.is_initialized() and added.get().to_ResourceObject().is_initialized():
            result.append(object_type)
    return tuple(result)


def library_catalog() -> dict[str, Any]:
    """Return the locally curated, typed components available for insertion."""
    return {
        "schema_version": 1,
        "items": [
            {
                "id": _LIBRARY_ENTRY_ID,
                "type": "Material",
                "name": "Generic mineral wool",
                "description": (
                    "Example layer properties for review and editing; not a "
                    "product specification or compliance determination."
                ),
                "targets": [{"type": "Construction", "action": "append_layer"}],
            }
        ],
        "actions": {
            "duplicate_types": list(_copyable_object_types()),
            "delete_types": list(_copyable_object_types()),
            "create_types": list(_creatable_object_types()),
            "purge_object_types": sorted(_SAFE_OBJECT_ACTION_TYPES),
            "consolidate_types": sorted(_SAFE_OBJECT_CONSOLIDATE_TYPES),
        },
    }


def object_action_catalog() -> dict[str, Any]:
    """Return the reversible object actions and the types they apply to."""
    return {
        "schema_version": 1,
        "duplicate_types": list(_copyable_object_types()),
        "delete_types": list(_copyable_object_types()),
        "create_types": list(_creatable_object_types()),
        "purge_object_types": sorted(_SAFE_OBJECT_ACTION_TYPES),
        "consolidate_types": sorted(_SAFE_OBJECT_CONSOLIDATE_TYPES),
        "rules": {
            "duplicate": (
                "A copy includes the objects the source owns (for example a "
                "ruleset's day schedules and rules); every created object is "
                "previewed, shared references are retained and existing "
                "objects must stay unchanged."
            ),
            "delete": (
                "Only objects nothing else references can be deleted, together "
                "with the objects they own; every removed object is previewed "
                "and the remaining objects must stay unchanged."
            ),
            "create": (
                "Shareable resource objects can be created from their required "
                "fields; equipment and geometry use their dedicated workflows."
            ),
            "purge": (
                "Only unreferenced Material and Schedule:Constant objects "
                "can be purged."
            ),
            "consolidate": (
                "Only equivalent Material objects can be consolidated; "
                "Construction layer references are rewired and verified."
            ),
        },
    }


@dataclass
class ModelSession:
    id: str
    model: Any
    audit: AuditLog = field(default_factory=AuditLog)
    revision: int = 0
    reference_usage_revision: int = -1
    reference_usage: dict[str, int] = field(default_factory=dict)
    undo_stack: list[bytes] = field(default_factory=list)
    redo_stack: list[bytes] = field(default_factory=list)
    last_access: float = field(default_factory=time.time)
    owner: str | None = None
    # Set by ModelSessions.create: the caller's previous session it replaced.
    replaced: str | None = None


def _hvac_drawn_objects(model) -> list:
    """The objects the HVAC diagrams draw, or open from a drawn cell: every
    loop and its components, outdoor-air stream equipment, zone equipment,
    and the HVAC components nested in those (a baseboard's coil). A node's
    children are its setpoint managers, which the diagrams do not draw."""
    drawn: dict[str, Any] = {}

    def add(obj) -> None:
        handle = str(obj.handle())
        if handle in drawn:
            return
        drawn[handle] = obj
        if obj.to_Node().is_initialized():
            return
        parent = obj.to_ParentObject()
        if parent.is_initialized():
            for child in parent.get().children():
                if child.to_HVACComponent().is_initialized():
                    add(child)

    for loop in [*model.getAirLoopHVACs(), *model.getPlantLoops()]:
        drawn[str(loop.handle())] = loop
        for component in loop.components():
            add(component)
    for system in model.getAirLoopHVACOutdoorAirSystems():
        add(system)
        for component in [*system.oaComponents(), *system.reliefComponents()]:
            add(component)
    for zone in model.getThermalZones():
        for equipment in zone.equipment():
            add(equipment)
    return list(drawn.values())


class ModelSessions:
    """Thread-safe session store; models are never read from user-supplied paths.

    With ``state_dir`` each session's current model, revision, owner and audit
    trail are written after every change and restored on start, so sessions
    survive a restart. Undo/redo history is memory-only and is not restored.
    """

    def __init__(
        self,
        *,
        max_sessions: int = 3,
        ttl_seconds: int = 3600,
        max_model_bytes: int = MAX_MODEL_BYTES,
        max_history_bytes: int = MAX_HISTORY_BYTES,
        max_sessions_per_owner: int | None = None,
        state_dir: str | os.PathLike | None = None,
    ) -> None:
        if (
            max_sessions < 1
            or ttl_seconds < 1
            or max_model_bytes < 1
            or max_history_bytes < max_model_bytes
            or (max_sessions_per_owner is not None and max_sessions_per_owner < 1)
        ):
            raise ValueError(
                "session limits must be positive and history must fit one model snapshot"
            )
        self._sessions: dict[str, ModelSession] = {}
        self._lock = threading.RLock()
        self._max_sessions = max_sessions
        self._ttl_seconds = ttl_seconds
        self._max_model_bytes = max_model_bytes
        self._max_history_bytes = max_history_bytes
        self._reaper_stop = threading.Event()
        self._reaper_thread: threading.Thread | None = None
        self._max_sessions_per_owner = max_sessions_per_owner
        self._state_dir = Path(state_dir) if state_dir is not None else None
        if self._state_dir is not None:
            self._state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._restore_all()

    @property
    def persistent(self) -> bool:
        return self._state_dir is not None

    def count(self) -> int:
        with self._lock:
            self._expire()
            return len(self._sessions)

    def _replaceable(self, session_id: str | None, owner: str | None) -> str | None:
        """The id of ``owner``'s own live session ``session_id``, else None.

        Another principal's session is treated exactly like an unknown one.
        """
        session = self._sessions.get(session_id) if isinstance(session_id, str) else None
        return session_id if session is not None and session.owner == owner else None

    def _check_capacity(self, owner: str | None, replaces: str | None = None) -> None:
        # The session being replaced is freed by this load, so it does not count.
        others = [
            session for session_id, session in self._sessions.items() if session_id != replaces
        ]
        if len(others) >= self._max_sessions:
            raise ValueError(f"Model session limit reached ({self._max_sessions})")
        if self._max_sessions_per_owner is not None and sum(
            1 for session in others if session.owner == owner
        ) >= self._max_sessions_per_owner:
            raise ValueError(
                f"Model session limit per user reached ({self._max_sessions_per_owner})"
            )

    def create(
        self, osm: bytes, *, owner: str | None = None, replaces: str | None = None
    ) -> ModelSession:
        """Load a model into a new session.

        ``replaces`` names the caller's current session: it does not count
        against the limits and is deleted once the new model has loaded, so a
        failed load leaves it intact. ``session.replaced`` reports whether it was.
        """
        if not osm or len(osm) > self._max_model_bytes:
            raise ValueError("OSM upload exceeds the configured model size limit")
        with self._lock:
            self._expire()
            self._check_capacity(owner, self._replaceable(replaces, owner))
        import openstudio

        idd_version = openstudio.IddFactory.instance().getVersion(
            openstudio.IddFileType("OpenStudio")
        )
        expected_version = get_catalog()["idd_version"]
        if idd_version != expected_version:
            raise RuntimeError(
                f"UI catalog targets OpenStudio IDD {expected_version}, "
                f"but the runtime provides {idd_version}; regenerate the catalog"
            )
        from btap._sdk import load_model

        with tempfile.NamedTemporaryFile(suffix=".osm") as source:
            source.write(osm)
            source.flush()
            model = load_model(source.name)
        if self._serialized_size(model) > self._max_model_bytes:
            raise ValueError("Loaded model exceeds the configured model size limit")
        session = ModelSession(id=str(uuid.uuid4()), model=model, owner=owner)
        with self._lock:
            self._expire()
            replaced = self._replaceable(replaces, owner)
            self._check_capacity(owner, replaced)
            self._sessions[session.id] = session
            try:
                self._persist(session)
            except Exception:
                del self._sessions[session.id]
                self._remove_state(session.id)
                raise
            if replaced is not None:
                del self._sessions[replaced]
                self._remove_state(replaced)
            session.replaced = replaced
        return session

    def require_owner(self, session_id: str, owner: str | None) -> None:
        """Refuse another principal's session exactly as an unknown one."""
        session = self.get(session_id)
        if session.owner != owner:
            raise ValueError("Unknown or expired model session")

    def start_reaper(self, *, interval_seconds: float = 60) -> None:
        """Start periodic TTL cleanup for long-running server processes."""
        interval = min(interval_seconds, self._ttl_seconds)
        if interval <= 0:
            raise ValueError("reaper interval must be positive")
        with self._lock:
            if self._reaper_thread and self._reaper_thread.is_alive():
                return
            self._reaper_stop.clear()
            self._reaper_thread = threading.Thread(
                target=self._reap_expired,
                args=(interval,),
                daemon=True,
                name="btap-ui-session-reaper",
            )
            self._reaper_thread.start()

    def stop_reaper(self) -> None:
        """Stop the TTL cleanup worker and wait for it to exit."""
        self._reaper_stop.set()
        thread = self._reaper_thread
        if thread:
            thread.join()
        with self._lock:
            self._reaper_thread = None

    def _reap_expired(self, interval_seconds: float) -> None:
        while not self._reaper_stop.wait(interval_seconds):
            with self._lock:
                self._expire()

    def get(self, session_id: str) -> ModelSession:
        if not isinstance(session_id, str):
            raise ValueError("session_id must be text")
        with self._lock:
            self._expire()
            try:
                session = self._sessions[session_id]
            except KeyError as exc:
                raise ValueError("Unknown or expired model session") from exc
            session.last_access = time.time()
            return session

    def delete(self, session_id: str) -> None:
        with self._lock:
            try:
                del self._sessions[session_id]
            except KeyError as exc:
                raise ValueError("Unknown or expired model session") from exc
            self._remove_state(session_id)

    def _expire(self) -> None:
        now = time.time()
        expired = [
            session_id
            for session_id, session in self._sessions.items()
            if now - session.last_access > self._ttl_seconds
        ]
        for session_id in expired:
            del self._sessions[session_id]
            self._remove_state(session_id)

    def _session_dir(self, session_id: str) -> Path:
        assert self._state_dir is not None
        return self._state_dir / str(uuid.UUID(session_id))

    def _persist(self, session: ModelSession) -> None:
        """Atomically write a session's current model and metadata."""
        if self._state_dir is None:
            return
        directory = self._session_dir(session.id)
        directory.mkdir(mode=0o700, exist_ok=True)
        meta = {
            "format": STATE_FORMAT_VERSION,
            "id": session.id,
            "owner": session.owner,
            "revision": session.revision,
            "last_access": session.last_access,
            "audit": session.audit.entries,
        }
        for name, content in (
            ("model.osm", self._serialize(session.model)),
            ("meta.json", json.dumps(meta, ensure_ascii=False).encode("utf-8")),
        ):
            temporary = directory / f".{name}.tmp"
            temporary.write_bytes(content)
            os.replace(temporary, directory / name)

    def _remove_state(self, session_id: str) -> None:
        if self._state_dir is None:
            return
        try:
            directory = self._session_dir(session_id)
        except ValueError:
            return
        if directory.is_dir():
            for item in directory.iterdir():
                item.unlink()
            directory.rmdir()

    def _restore_all(self) -> None:
        assert self._state_dir is not None
        now = time.time()
        for directory in sorted(self._state_dir.iterdir()):
            if not directory.is_dir():
                continue
            try:
                meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
                if (
                    meta.get("format") != STATE_FORMAT_VERSION
                    or meta.get("id") != directory.name
                    or str(uuid.UUID(directory.name)) != directory.name
                ):
                    raise ValueError("unrecognized session state")
                if now - float(meta["last_access"]) > self._ttl_seconds:
                    self._remove_state(directory.name)
                    continue
                if len(self._sessions) >= self._max_sessions:
                    raise ValueError("session limit reached while restoring")
                model = self._load((directory / "model.osm").read_bytes())
            except Exception as exc:  # noqa: BLE001 - one bad entry must not stop the service
                print(
                    f"WARNING: model session state {directory.name} was not restored: {exc}",
                    file=sys.stderr,
                )
                continue
            audit = AuditLog()
            audit.entries = list(meta.get("audit", []))
            self._sessions[directory.name] = ModelSession(
                id=directory.name,
                model=model,
                audit=audit,
                revision=int(meta["revision"]),
                last_access=float(meta["last_access"]),
                owner=meta.get("owner"),
            )

    def _commit(
        self,
        session: ModelSession,
        before: bytes,
        *,
        action: str,
        target: str | None,
        inputs: dict[str, Any],
        value: Any = None,
    ) -> None:
        """Record one applied change; restore the prior state if it cannot be saved."""
        undo, redo = list(session.undo_stack), list(session.redo_stack)
        revision, audit_length = session.revision, len(session.audit.entries)
        session.undo_stack.append(before)
        del session.undo_stack[:-MAX_HISTORY_ITEMS]
        session.redo_stack.clear()
        self._trim_history(session, session.undo_stack)
        session.revision += 1
        session.audit.info(
            "ui",
            action,
            target=target,
            inputs={"revision": session.revision, **inputs},
            value=value,
        )
        try:
            self._persist(session)
        except Exception:
            session.model = self._load(before)
            session.undo_stack[:], session.redo_stack[:] = undo, redo
            session.revision = revision
            del session.audit.entries[audit_length:]
            raise

    def list_objects(
        self,
        session_id: str,
        *,
        object_type: str | None = None,
        search: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        session = self.get(session_id)
        if not isinstance(search, str):
            raise ValueError("search must be text")
        if object_type is not None:
            get_object_type(object_type)
        search = search.casefold().strip()
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        rows = []
        type_counts: dict[str, int] = {}
        with self._lock:
            supported_types = get_catalog()["objects"]
            for obj in session.model.objects():
                idd = obj.iddObject()
                kind = idd.name().removeprefix("OS:")
                if kind not in supported_types:
                    continue
                type_counts[kind] = type_counts.get(kind, 0) + 1
                name = _object_name(obj, idd)
                if object_type and kind != object_type:
                    continue
                label = name or f"{kind} ({str(obj.handle())[:8]})"
                if search and search not in label.casefold() and search not in kind.casefold():
                    continue
                rows.append({"handle": str(obj.handle()), "type": kind, "name": label})
            drawn_counts: dict[str, int] = {}
            for obj in _hvac_drawn_objects(session.model):
                kind = obj.iddObject().name().removeprefix("OS:")
                drawn_counts[kind] = drawn_counts.get(kind, 0) + 1
        rows.sort(key=lambda row: (row["type"].casefold(), row["name"].casefold(), row["handle"]))
        return {
            "items": rows[offset:offset + limit],
            "total": len(rows),
            "offset": offset,
            "next_offset": offset + limit if offset + limit < len(rows) else None,
            "type_counts": dict(sorted(type_counts.items())),
            # Objects the HVAC diagrams draw, by type: the browser lists a
            # type under "Other HVAC" only when some of its objects are not.
            "hvac_drawn_counts": dict(sorted(drawn_counts.items())),
        }

    def preview_library_insertion(
        self, session_id: str, entry_id: str, target_handle: str
    ) -> dict[str, Any]:
        with self._lock:
            session = self.get(session_id)
            preview_model = self._load(self._serialize(session.model))
            result = _insert_library_component(
                preview_model,
                entry_id=entry_id,
                target_handle=target_handle,
                include_handle=False,
            )
            result["revision"] = session.revision
            return result

    def insert_library_component(
        self,
        session_id: str,
        entry_id: str,
        target_handle: str,
        *,
        expected_revision: int,
    ) -> dict[str, Any]:
        with self._lock:
            session = self.get(session_id)
            if (
                isinstance(expected_revision, bool)
                or not isinstance(expected_revision, int)
                or expected_revision < 0
            ):
                raise ValueError("expected_revision must be a non-negative integer")
            if expected_revision != session.revision:
                raise ValueError("The model changed after the library insertion preview")
            return self.apply_model_mutation(
                session_id,
                operation="insert_library_component",
                target=f"Construction {target_handle}",
                inputs={
                    "entry_id": entry_id,
                    "target_handle": target_handle,
                    "expected_revision": expected_revision,
                },
                mutation=lambda model: _insert_library_component(
                    model, entry_id=entry_id, target_handle=target_handle
                ),
            )

    def preview_object_action(
        self,
        session_id: str,
        *,
        action: str,
        handles: list[str] | None = None,
        object_types: list[str] | None = None,
        source_handle: str | None = None,
        target_handle: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            session = self.get(session_id)
            preview_model = self._load(self._serialize(session.model))
            result = _preview_safe_object_action(
                preview_model,
                action=action,
                handles=handles,
                object_types=object_types,
                source_handle=source_handle,
                target_handle=target_handle,
            )
            result["revision"] = session.revision
            return result

    def apply_object_action(
        self,
        session_id: str,
        *,
        action: str,
        expected_revision: int,
        expected_removed_handles: list[str] | None = None,
        handles: list[str] | None = None,
        object_types: list[str] | None = None,
        expected_created: list[dict[str, str]] | None = None,
        source_handle: str | None = None,
        target_handle: str | None = None,
        expected_rewired: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            session = self.get(session_id)
            if action == "duplicate":
                if (
                    expected_created is None
                    or expected_removed_handles is not None
                    or expected_rewired is not None
                    or source_handle is not None
                    or target_handle is not None
                ):
                    raise ValueError("Duplicate confirmation requires expected_created")
                if not isinstance(expected_created, list) or not all(
                    isinstance(item, dict)
                    and set(item) == {"type", "name"}
                    and all(isinstance(value, str) for value in item.values())
                    for item in expected_created
                ):
                    raise ValueError("expected_created must contain type and name records")
            elif action == "consolidate":
                if (
                    expected_created is not None
                    or not isinstance(expected_removed_handles, list)
                    or not all(isinstance(handle, str) for handle in expected_removed_handles)
                    or expected_rewired is None
                    or not isinstance(expected_rewired, list)
                    or any(
                        not isinstance(item, dict)
                        or set(item) != {"handle", "type", "field_indices"}
                        or not isinstance(item["handle"], str)
                        or not isinstance(item["type"], str)
                        or not isinstance(item["field_indices"], list)
                        or not item["field_indices"]
                        or any(
                            isinstance(index, bool)
                            or not isinstance(index, int)
                            or index < 0
                            for index in item["field_indices"]
                        )
                        for item in expected_rewired
                    )
                ):
                    raise ValueError(
                        "Consolidation confirmation requires expected removals "
                        "and rewired fields"
                    )
                if not isinstance(source_handle, str) or not isinstance(target_handle, str):
                    raise ValueError(
                        "Consolidation confirmation requires source_handle and target_handle"
                    )
            elif expected_created is not None:
                raise ValueError("expected_created is supported only for duplicate")
            elif (
                expected_rewired is not None
                or source_handle is not None
                or target_handle is not None
            ):
                raise ValueError(
                    "Consolidation fields are supported only for consolidate"
                )
            elif not isinstance(expected_removed_handles, list) or not all(
                isinstance(handle, str) for handle in expected_removed_handles
            ):
                raise ValueError("expected_removed_handles must be an array of handles")
            if (
                isinstance(expected_revision, bool)
                or not isinstance(expected_revision, int)
                or expected_revision < 0
            ):
                raise ValueError("expected_revision must be a non-negative integer")
            if expected_revision != session.revision:
                raise ValueError("The model changed after the object-action preview")
            preview = _preview_safe_object_action(
                self._load(self._serialize(session.model)),
                action=action,
                handles=handles,
                object_types=object_types,
                source_handle=source_handle,
                target_handle=target_handle,
            )
            if action == "duplicate":
                actual_created = [
                    {"type": item["type"], "name": item["name"]}
                    for item in preview["created"]
                ]
                if expected_created != actual_created:
                    raise ValueError("Confirmed duplicates do not match the current preview")
            elif action == "consolidate":
                if expected_removed_handles != preview["removed_handles"]:
                    raise ValueError("Confirmed removals do not match the current preview")
                if expected_rewired != _rewire_contract(preview["rewired"]):
                    raise ValueError(
                        "Confirmed rewiring does not match the current preview"
                    )
                if not preview["removed_handles"]:
                    raise ValueError("The object action would not remove any objects")
            else:
                if expected_removed_handles != preview["removed_handles"]:
                    raise ValueError("Confirmed removals do not match the current preview")
                if not preview["removed_handles"]:
                    raise ValueError("The object action would not remove any objects")
            affected = (
                preview.get("created")
                or preview.get("removed")
                or [preview["target"]]
            )
            inputs = {
                "action": action,
                "handles": handles or [],
                "object_types": object_types or [],
                "expected_revision": expected_revision,
            }
            if action == "duplicate":
                inputs["expected_created"] = expected_created
            elif action == "consolidate":
                inputs.update({
                    "source_handle": source_handle,
                    "target_handle": target_handle,
                    "expected_removed_handles": expected_removed_handles,
                    "expected_rewired": expected_rewired,
                })
            else:
                inputs["expected_removed_handles"] = expected_removed_handles
            return self.apply_model_mutation(
                session_id,
                operation=f"{action}_objects",
                target=", ".join(sorted({item["type"] for item in affected})),
                inputs=inputs,
                mutation=lambda model: _apply_safe_object_action(
                    model,
                    action=action,
                    handles=handles,
                    object_types=object_types,
                    expected_removed_handles=expected_removed_handles,
                    expected_created=expected_created,
                    source_handle=source_handle,
                    target_handle=target_handle,
                    expected_rewired=expected_rewired,
                ),
            )

    def space_type_comparison(self, session_id: str) -> dict[str, Any]:
        session = self.get(session_id)
        with self._lock:
            return _space_type_comparison(session.model)

    def read_space(self, session_id: str, handle: str) -> dict[str, Any]:
        """Return one Space's assignments, inherited defaults and contents."""
        with self._lock:
            session = self.get(session_id)
            result = _space_workspace(session.model, handle)
            return {
                **result,
                "revision": session.revision,
                "can_undo": bool(session.undo_stack),
                "can_redo": bool(session.redo_stack),
            }

    def assign_space_type(
        self, session_id: str, space_handle: str, space_type_handle: str | None
    ) -> dict[str, Any]:
        """Assign a SpaceType to one Space as a validated, undoable change."""
        result = self.apply_model_mutation(
            session_id,
            operation="set_space_type",
            target="Space SpaceType assignment",
            inputs={
                "space_handle": space_handle,
                "space_type_handle": space_type_handle,
            },
            mutation=lambda model: _set_space_type(
                model, space_handle, space_type_handle
            ),
        )
        return {
            **self.read_space(session_id, space_handle),
            "action": result["action"],
        }

    def apply_space_type_assignment(
        self,
        session_id: str,
        handles: list[str],
        field_id: str,
        value: str | None,
    ) -> dict[str, Any]:
        return self.apply_model_mutation(
            session_id,
            operation="set_space_type_assignment",
            target=f"SpaceType assignment {field_id}",
            inputs={"handles": handles, "field_id": field_id, "value": value},
            mutation=lambda model: _set_space_type_assignments(
                model, handles, field_id, value
            ),
        )

    def read_model_tree(
        self, session_id: str, node: str, offset: int, limit: int
    ) -> dict[str, Any]:
        """Return one page of a building-tree node's children."""
        from btap.ui.model_tree import tree_children

        return self.inspect_model(
            session_id, lambda model: tree_children(model, node, offset, limit)
        )

    def read_facility(self, session_id: str) -> dict[str, Any]:
        """Return the building, stories and spaces linked to each story."""
        session = self.get(session_id)
        with self._lock:
            model_objects = session.model.objects()
            building = None
            stories = {}
            for obj in model_objects:
                idd = obj.iddObject()
                kind = idd.name().removeprefix("OS:")
                handle = str(obj.handle())
                name = _object_name(obj, idd) or f"{kind} ({handle[:8]})"
                if kind == "Building":
                    building = {"handle": handle, "name": name}
                elif kind == "BuildingStory":
                    stories[handle] = {
                        "handle": handle,
                        "name": name,
                        "spaces": [],
                    }

            story_field = next(
                field
                for field in get_object_type("Space")["fields"]
                if field["name"] == "Building Story Name"
            )
            unassigned_spaces = []
            for obj in model_objects:
                idd = obj.iddObject()
                if idd.name() != "OS:Space":
                    continue
                handle = str(obj.handle())
                name = _object_name(obj, idd) or f"Space ({handle[:8]})"
                story = _get_target(obj, story_field["index"])
                story_handle = str(story.handle()) if story is not None else None
                item = {"handle": handle, "name": name}
                if story_handle in stories:
                    stories[story_handle]["spaces"].append(item)
                else:
                    unassigned_spaces.append(item)

            for story in stories.values():
                story["spaces"].sort(key=lambda item: (item["name"].casefold(), item["handle"]))
            unassigned_spaces.sort(
                key=lambda item: (item["name"].casefold(), item["handle"])
            )
            return {
                "building": building,
                "stories": sorted(
                    stories.values(),
                    key=lambda item: (item["name"].casefold(), item["handle"]),
                ),
                "unassigned_spaces": unassigned_spaces,
            }

    def read_object(
        self, session_id: str, handle: str, *, unit_system: str = "SI"
    ) -> dict[str, Any]:
        if unit_system not in {"SI", "IP"}:
            raise ValueError("units must be SI or IP")
        session = self.get(session_id)
        with self._lock:
            obj = _find_object(session.model, handle)
            idd = obj.iddObject()
            kind = idd.name().removeprefix("OS:")
            schema = get_object_type(kind)
            computed = _computed_values(obj, kind, unit_system)
            values = {}
            field_metadata = {}
            for item in schema["fields"]:
                raw = _read_string(obj, item["index"])
                values[item["id"]] = _display_value(item, raw, unit_system)
                field_metadata[item["id"]] = _display_field_metadata(
                    item, unit_system
                )
            group_values = []
            group_links = []
            group_schema = schema["extensible_group"]
            reference_options = {}
            reference_links = {}
            model_objects = session.model.objects()
            if session.reference_usage_revision != session.revision:
                session.reference_usage = _reference_usage_counts(model_objects)
                session.reference_usage_revision = session.revision
            for item in [*schema["fields"], *group_schema]:
                if item["type"] == "objectlist":
                    reference_options[item["id"]] = _reference_options(item, model_objects)
            for item in schema["fields"]:
                if item["type"] != "objectlist":
                    continue
                target = _get_target(obj, item["index"])
                if target is not None:
                    target_handle = str(target.handle())
                    target_type = target.iddObject().name().removeprefix("OS:")
                    reference_links[item["id"]] = {
                        "handle": target_handle,
                        "type": target_type,
                        "name": _object_name(target, target.iddObject()),
                        "usage_count": session.reference_usage.get(target_handle, 0),
                    }
            if group_schema:
                base_count = len(idd.nonextensibleFields())
                group_count = max(0, (obj.numFields() - base_count) // len(group_schema))
                for group_index in range(group_count):
                    start = base_count + group_index * len(group_schema)
                    group_values.append({
                        item["id"]: _read_string(obj, start + relative_index)
                        for relative_index, item in enumerate(group_schema)
                    })
                    links = {}
                    for relative_index, item in enumerate(group_schema):
                        if item["type"] != "objectlist":
                            continue
                        target = _get_target(obj, start + relative_index)
                        if target is not None:
                            target_idd = target.iddObject()
                            links[item["id"]] = {
                                "handle": str(target.handle()),
                                "type": target_idd.name().removeprefix("OS:"),
                                "name": _object_name(target, target_idd),
                            }
                    group_links.append(links)
            inherited = {}
            if kind in {"Surface", "SubSurface"}:
                field = next(
                    (item for item in schema["fields"] if item["name"] == "Construction Name"), None
                )
                if field is not None and not values.get(field["id"]):
                    default = _inherited_construction(obj, kind)
                    if default is not None:
                        inherited[field["id"]] = default
            return {
                "handle": str(obj.handle()),
                "type": kind,
                "name": _object_name(obj, idd),
                "values": values,
                "inherited": inherited,
                "field_metadata": field_metadata,
                "computed": computed,
                "extensible_groups": group_values,
                "extensible_group_links": group_links,
                "reference_options": reference_options,
                "reference_links": reference_links,
                "reference_usage": session.reference_usage.get(str(obj.handle()), 0),
            }

    def list_related_objects(
        self, session_id: str, handle: str, relationship_id: str
    ) -> dict[str, Any]:
        from btap.ui.relationships import get_relationship, resolve_relationship

        relationship = get_relationship(relationship_id)
        session = self.get(session_id)
        with self._lock:
            owner = _find_object(session.model, handle)
            owner_type = owner.iddObject().name().removeprefix("OS:")
            if owner_type != relationship["owner_type"]:
                raise ValueError(
                    f"{relationship_id} requires an {relationship['owner_type']} owner"
                )
            items = resolve_relationship(relationship, owner)
            return {
                "relationship": relationship_id,
                "label": relationship["label"],
                "owner": {"handle": handle, "type": owner_type},
                "items": items,
                "total": len(items),
            }

    def list_schedule_rules(self, session_id: str, ruleset_handle: str) -> dict[str, Any]:
        session = self.get(session_id)
        with self._lock:
            ruleset_object = _find_object(session.model, ruleset_handle)
            if ruleset_object.iddObject().name() != "OS:Schedule:Ruleset":
                raise ValueError("ruleset_handle must identify a Schedule:Ruleset")
            ruleset = ruleset_object.to_ScheduleRuleset()
            if not ruleset.is_initialized():
                raise ValueError("OpenStudio could not access the Schedule:Ruleset")
            schedule_ruleset = ruleset.get()
            ruleset_schema = get_object_type("Schedule:Ruleset")
            model_objects = session.model.objects()
            by_field_name = {item["name"]: item for item in ruleset_schema["fields"]}

            def reference(field_name: str) -> dict[str, str] | None:
                field = by_field_name.get(field_name)
                if field is None:
                    return None
                target = _get_target(schedule_ruleset, field["index"])
                if target is None:
                    return None
                idd = target.iddObject()
                return {
                    "handle": str(target.handle()),
                    "type": idd.name().removeprefix("OS:"),
                    "name": _display_name(target, idd),
                }

            rules = sorted(
                schedule_ruleset.scheduleRules(),
                key=lambda rule: (rule.ruleIndex(), str(rule.handle())),
            )
            rule_schema = get_object_type("Schedule:Rule")
            items = []
            for rule in rules[:MAX_SCHEDULE_RULES]:
                values = {
                    field["name"]: _read_string(rule, field["index"])
                    for field in rule_schema["fields"]
                }
                day_schedule = rule.daySchedule()
                items.append({
                    "handle": str(rule.handle()),
                    "name": _object_name(rule, rule.iddObject()) or "Unnamed rule",
                    "priority": rule.ruleIndex(),
                    "day_schedule_name": (
                        _object_name(day_schedule, day_schedule.iddObject())
                        or "Unnamed day schedule"
                    ),
                    "applies_to": [
                        day
                        for day, enabled in (
                            ("Sunday", rule.applySunday()),
                            ("Monday", rule.applyMonday()),
                            ("Tuesday", rule.applyTuesday()),
                            ("Wednesday", rule.applyWednesday()),
                            ("Thursday", rule.applyThursday()),
                            ("Friday", rule.applyFriday()),
                            ("Saturday", rule.applySaturday()),
                        )
                        if enabled
                    ],
                    "date_specification_type": values.get("Date Specification Type"),
                    "start_month": values.get("Start Month"),
                    "start_day": values.get("Start Day"),
                    "end_month": values.get("End Month"),
                    "end_day": values.get("End Day"),
                })
            return {
                "ruleset_handle": ruleset_handle,
                "items": items,
                "total": len(rules),
                "truncated": len(rules) > MAX_SCHEDULE_RULES,
                "default_day": reference("Default Day Schedule Name"),
                "type_limits": reference("Schedule Type Limits Name"),
                "shared_by": [
                    item
                    for item in _objects_referencing(model_objects, ruleset_handle)
                    if item["type"] != "Schedule:Rule"
                ],
            }

    def list_output_variables(self, session_id: str) -> dict[str, Any]:
        session = self.get(session_id)
        import openstudio

        with self._lock:
            variables = sorted(
                session.model.getOutputVariables(),
                key=lambda item: (
                    item.variableName().casefold(),
                    item.keyValue().casefold(),
                    item.reportingFrequency().casefold(),
                ),
            )
            return {
                "items": [
                    {
                        "handle": str(item.handle()),
                        "variable_name": item.variableName(),
                        "key_value": item.keyValue(),
                        "reporting_frequency": item.reportingFrequency(),
                    }
                    for item in variables[:500]
                ],
                "total": len(variables),
                "truncated": len(variables) > 500,
                "reporting_frequencies": (
                    openstudio.model.OutputVariable.reportingFrequencyValues()
                ),
            }

    def preview_model_mutation(self, session_id: str, mutation) -> dict[str, Any]:
        """Run an injected authoring operation on a serialized model copy."""
        with self._lock:
            session = self.get(session_id)
            preview_model = self._load(self._serialize(session.model))
            result = mutation(preview_model)
            if not isinstance(result, dict):
                raise TypeError("Model preview operations must return an object")
            return result

    def inspect_model(self, session_id: str, inspection) -> dict[str, Any]:
        """Run a read-only injected inspection while holding the session lock."""
        with self._lock:
            session = self.get(session_id)
            result = inspection(session.model)
            if not isinstance(result, dict):
                raise TypeError("Model inspection operations must return an object")
            return result

    def site(self, session_id: str) -> dict[str, Any]:
        """Return the editable site location fields for a model session."""
        return self.inspect_model(session_id, lambda model: _site_values(model))

    def update_site(self, session_id: str, values: dict[str, Any]) -> dict[str, Any]:
        """Apply one validated, undoable site-location edit."""
        normalized = _normalize_site_values(values)

        def update(model):
            site = model.getSite()
            name = site.setName(normalized["name"])
            if not name.is_initialized():
                raise ValueError("OpenStudio rejected the site location name")
            for key, setter in (
                ("latitude", site.setLatitude),
                ("longitude", site.setLongitude),
                ("time_zone", site.setTimeZone),
                ("elevation", site.setElevation),
            ):
                if not setter(normalized[key]):
                    raise ValueError(f"OpenStudio rejected the site {key.replace('_', ' ')}")
            return {"value": normalized}

        result = self.apply_model_mutation(
            session_id,
            operation="site location update",
            target="Site",
            inputs=normalized,
            mutation=update,
        )
        return {
            **self.site(session_id),
            "revision": result["revision"],
            "can_undo": result["can_undo"],
            "can_redo": result["can_redo"],
        }

    def apply_model_mutation(
        self,
        session_id: str,
        *,
        operation: str,
        target: str,
        inputs: dict[str, Any],
        mutation,
    ) -> dict[str, Any]:
        """Apply an injected authoring operation as one undoable model change."""
        if not isinstance(operation, str) or not operation.strip():
            raise ValueError("Model mutation operation must be named")
        if not isinstance(target, str) or not target.strip():
            raise ValueError("Model mutation target must be named")
        if not isinstance(inputs, dict):
            raise ValueError("Model mutation inputs must be an object")
        with self._lock:
            session = self.get(session_id)
            before = self._serialize(session.model)
            try:
                result = mutation(session.model)
                if not isinstance(result, dict):
                    raise TypeError("Model mutation operations must return an object")
                if self._serialized_size(session.model) > self._max_model_bytes:
                    raise ValueError("Command would exceed the configured model size limit")
            except Exception:
                session.model = self._load(before)
                raise
            self._commit(
                session,
                before,
                action=f"{operation} applied",
                target=target,
                inputs=inputs,
                value=result.get("value"),
            )
            result["revision"] = session.revision
            result["can_undo"] = bool(session.undo_stack)
            result["can_redo"] = bool(session.redo_stack)
            return result

    def apply_command(self, session_id: str, command: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(command, dict):
            raise ValueError("Command must be a JSON object")
        operation = command.get("type")
        with self._lock:
            session = self.get(session_id)
            if operation == "set_field":
                before = self._serialize(session.model)
                result = _set_field(session.model, command)
            elif operation == "add_object":
                before = self._serialize(session.model)
                result = _add_object(session.model, command)
            elif operation == "add_extensible_group":
                before = self._serialize(session.model)
                result = _add_extensible_group(session.model, command)
            elif operation == "remove_extensible_group":
                before = self._serialize(session.model)
                result = _remove_extensible_group(session.model, command)
            elif operation == "set_construction_layers":
                before = self._serialize(session.model)
                try:
                    result = _set_construction_layers(session.model, command)
                except Exception:
                    session.model = self._load(before)
                    raise
            elif operation == "add_schedule_day_value":
                before = self._serialize(session.model)
                result = _add_schedule_day_value(session.model, command)
            elif operation == "update_schedule_day_value":
                before = self._serialize(session.model)
                result = _update_schedule_day_value(session.model, command)
            elif operation == "remove_schedule_day_value":
                before = self._serialize(session.model)
                result = _remove_schedule_day_value(session.model, command)
            elif operation == "set_schedule_rule_priority":
                before = self._serialize(session.model)
                result = _set_schedule_rule_priority(session.model, command)
            elif operation == "add_schedule_rule":
                before = self._serialize(session.model)
                result = _add_schedule_rule(session.model, command)
            elif operation == "add_output_variable":
                before = self._serialize(session.model)
                try:
                    result = _add_output_variable(session.model, command)
                except Exception:
                    session.model = self._load(before)
                    raise
            elif operation == "translate_space":
                before = self._serialize(session.model)
                try:
                    result = _translate_space(session.model, command)
                except Exception:
                    session.model = self._load(before)
                    raise
            else:
                raise ValueError(
                    "Unsupported command type; use set_field, add_object, "
                    "add_extensible_group, remove_extensible_group, a schedule command, "
                    "add_output_variable or translate_space"
                )
            try:
                if self._serialized_size(session.model) > self._max_model_bytes:
                    raise ValueError("Command would exceed the configured model size limit")
            except Exception:
                session.model = self._load(before)
                raise
            self._commit(
                session,
                before,
                action=f"{operation} applied",
                target=result["target"],
                inputs=result.get("inputs", {}),
                value=result.get("value"),
            )
            if operation == "translate_space" and result["value"]["matched_surfaces"]:
                session.audit.warn(
                    "ui",
                    "MOVED SPACE NO LONGER MEETS ITS MATCHED NEIGHBOURS",
                    target=result["target"],
                    inputs={"revision": session.revision},
                    value=result["value"]["matched_surfaces"],
                )
            result["revision"] = session.revision
            result["can_undo"] = bool(session.undo_stack)
            result["can_redo"] = bool(session.redo_stack)
            return result

    def history(self, session_id: str, action: str) -> dict[str, Any]:
        if not isinstance(action, str):
            raise ValueError("History action must be text")
        if action not in {"undo", "redo"}:
            raise ValueError("History action must be undo or redo")
        with self._lock:
            session = self.get(session_id)
            source = session.undo_stack if action == "undo" else session.redo_stack
            destination = session.redo_stack if action == "undo" else session.undo_stack
            if not source:
                raise ValueError(f"Nothing to {action}")
            restored_model = self._load(source[-1])
            current_model = self._serialize(session.model)
            undo, redo = list(session.undo_stack), list(session.redo_stack)
            source.pop()
            destination.append(current_model)
            previous_model, session.model = session.model, restored_model
            self._trim_history(session, destination)
            session.revision += 1
            session.audit.info(
                "ui",
                f"{action} applied",
                inputs={"revision": session.revision},
            )
            try:
                self._persist(session)
            except Exception:
                session.audit.entries.pop()
                session.revision -= 1
                session.undo_stack[:], session.redo_stack[:] = undo, redo
                session.model = previous_model
                raise
            return {
                "action": action,
                "revision": session.revision,
                "can_undo": bool(session.undo_stack),
                "can_redo": bool(session.redo_stack),
            }

    def download(self, session_id: str) -> bytes:
        session = self.get(session_id)
        import openstudio

        with self._lock, tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.osm"
            if not session.model.save(openstudio.path(str(path)), True):
                raise RuntimeError("OpenStudio failed to serialize the model")
            return path.read_bytes()

    def snapshot(self, session_id: str) -> tuple[bytes, int]:
        """Return one serialized model revision for background work."""
        with self._lock:
            session = self.get(session_id)
            return self._serialize(session.model), session.revision

    def audit_entries(self, session_id: str) -> list[dict[str, Any]]:
        return list(self.get(session_id).audit.entries)

    @staticmethod
    def _serialize(model) -> bytes:
        import openstudio

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.osm"
            if not model.save(openstudio.path(str(path)), True):
                raise RuntimeError("OpenStudio failed to snapshot the model")
            return path.read_bytes()

    @staticmethod
    def _serialized_size(model) -> int:
        import openstudio

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.osm"
            if not model.save(openstudio.path(str(path)), True):
                raise RuntimeError("OpenStudio failed to measure the model")
            return path.stat().st_size

    def _trim_history(self, session: ModelSession, preserve: list[bytes]) -> None:
        while sum(
            len(snapshot)
            for snapshot in session.undo_stack + session.redo_stack
        ) > self._max_history_bytes:
            other = session.undo_stack if preserve is session.redo_stack else session.redo_stack
            if other:
                other.pop(0)
            elif len(preserve) > 1:
                preserve.pop(0)
            else:
                raise RuntimeError("Model history exceeds its configured memory limit")

    @staticmethod
    def _load(osm: bytes):
        from btap._sdk import load_model

        with tempfile.NamedTemporaryFile(suffix=".osm") as source:
            source.write(osm)
            source.flush()
            return load_model(source.name)


def _find_object(model, handle: str):
    if not isinstance(handle, str) or not handle:
        raise ValueError("A model object handle is required")
    for obj in model.objects():
        if str(obj.handle()) == handle:
            return obj
    raise ValueError("Model object handle does not exist in this session")


def _object_name(obj, idd) -> str | None:
    index = idd.nameFieldIndex()
    if not index.is_initialized():
        return None
    return _read_string(obj, index.get())


def _display_name(obj, idd) -> str:
    """A readable label for any object, including unnamed ones such as node connections."""
    name = _object_name(obj, idd)
    if name:
        return name
    if idd.name() == "OS:Connection":
        source, target = _read_string(obj, 1), _read_string(obj, 3)
        if source or target:
            return f"{source or '?'} → {target or '?'}"
    return f"{idd.name().removeprefix('OS:')} ({str(obj.handle())[1:9]})"


def _read_string(obj, index: int) -> str | None:
    value = obj.getString(index, True, True)
    return value.get() if value.is_initialized() else None


def _convert_units(value: float, source: str, target: str) -> float:
    if source == target:
        return value
    factor = _UNIT_CONVERSION_FACTORS.get((source, target))
    if factor is None:
        reverse = _UNIT_CONVERSION_FACTORS.get((target, source))
        if reverse is not None:
            factor = 1 / reverse
    if factor is not None:
        result = value * factor
    else:
        import openstudio

        converted = openstudio.convert(value, source, target)
        if not converted.is_initialized():
            raise ValueError(f"OpenStudio cannot convert {source} to {target}")
        result = converted.get()
    if not math.isfinite(result):
        raise ValueError(f"OpenStudio returned a non-finite {target} value")
    return result


def _display_value(field: dict, value: str | None, unit_system: str) -> str | None:
    if (
        unit_system != "IP"
        or value is None
        or field["type"] not in {"real", "integer"}
        or not field.get("units")
        or not field.get("ip_units")
        or field["units"] == field["ip_units"]
        or value.strip().lower() in {"", "autosize", "autocalculate"}
    ):
        return value
    try:
        converted = _convert_units(
            float(value), field["units"], field["ip_units"]
        )
    except ValueError as exc:
        raise ValueError(f"Unable to display {field['name']} in IP units: {exc}") from exc
    return format(converted, ".15g")


def _display_field_metadata(field: dict, unit_system: str) -> dict[str, Any]:
    units = field.get("units")
    use_ip = unit_system == "IP" and field.get("ip_units")
    display_units = field["ip_units"] if use_ip else units
    limits = {}
    for key in ("minimum", "maximum"):
        value = field.get(key)
        if value is not None and use_ip and units and units != display_units:
            value = _convert_units(value, units, display_units)
        limits[key] = value
    return {"units": display_units, **limits}


def _computed_values(obj, kind: str, unit_system: str) -> list[dict[str, Any]]:
    def measurement(label: str, value, si_units: str, ip_units: str) -> dict[str, Any]:
        units = ip_units if unit_system == "IP" else si_units
        if value is not None and unit_system == "IP":
            value = _convert_units(value, si_units, ip_units)
        return {
            "label": label,
            "value": None if value is None else format(value, ".15g"),
            "units": units,
        }

    if kind == "Space":
        space = obj.to_Space()
        if not space.is_initialized():
            raise ValueError("OpenStudio could not access the Space computed values")
        space = space.get()
        return [
            measurement("Floor area", space.floorArea(), "m2", "ft2"),
            measurement("Volume", space.volume(), "m3", "ft3"),
        ]
    if kind == "ThermalZone":
        zone = obj.to_ThermalZone()
        if not zone.is_initialized():
            raise ValueError("OpenStudio could not access the ThermalZone computed values")
        zone = zone.get()
        volume = zone.volume()
        has_sql_file = zone.model().sqlFile().is_initialized()
        cooling_flow = zone.autosizedCoolingDesignAirFlowRate() if has_sql_file else None
        heating_flow = zone.autosizedHeatingDesignAirFlowRate() if has_sql_file else None
        cooling_load = zone.autosizedCoolingDesignLoad() if has_sql_file else None
        heating_load = zone.autosizedHeatingDesignLoad() if has_sql_file else None
        return [
            measurement("Floor area", zone.floorArea(), "m2", "ft2"),
            measurement(
                "Volume", volume.get() if volume.is_initialized() else None,
                "m3", "ft3",
            ),
            measurement(
                "Cooling design airflow",
                (
                    cooling_flow.get()
                    if cooling_flow is not None and cooling_flow.is_initialized()
                    else None
                ),
                "m3/s", "ft3/min",
            ),
            measurement(
                "Heating design airflow",
                (
                    heating_flow.get()
                    if heating_flow is not None and heating_flow.is_initialized()
                    else None
                ),
                "m3/s", "ft3/min",
            ),
            measurement(
                "Cooling design load",
                (
                    cooling_load.get()
                    if cooling_load is not None and cooling_load.is_initialized()
                    else None
                ),
                "W", "Btu/h",
            ),
            measurement(
                "Heating design load",
                (
                    heating_load.get()
                    if heating_load is not None and heating_load.is_initialized()
                    else None
                ),
                "W", "Btu/h",
            ),
        ]
    if kind == "Surface":
        surface = obj.to_Surface()
        if not surface.is_initialized():
            raise ValueError("OpenStudio could not access the Surface computed values")
        surface = surface.get()
        return [
            measurement("Gross area", surface.grossArea(), "m2", "ft2"),
            measurement("Net area (excluding sub-surfaces)", surface.netArea(), "m2", "ft2"),
        ]
    if kind == "SubSurface":
        sub_surface = obj.to_SubSurface()
        if not sub_surface.is_initialized():
            raise ValueError("OpenStudio could not access the SubSurface computed values")
        return [measurement("Area", sub_surface.get().grossArea(), "m2", "ft2")]
    return []


def _object_link(obj) -> dict[str, Any]:
    idd = obj.iddObject()
    return {
        "handle": str(obj.handle()),
        "type": idd.name().removeprefix("OS:"),
        "name": _object_name(obj, idd),
    }


# DefaultConstructionSet search order, as documented for Space::getDefaultConstruction.
_CONSTRUCTION_LEVELS = ("space", "space_type", "story", "building", "building_space_type")


def _inherited_construction(obj, kind: str) -> dict[str, Any] | None:
    """Where a Surface's or SubSurface's blank Construction Name comes from.

    None when the construction is assigned directly. Otherwise the effective
    construction (or None when nothing applies) and its source: the first
    level of the Space hierarchy whose DefaultConstructionSet supplies one,
    or a matched neighbour whose directly assigned construction OpenStudio
    prefers over every default set.
    """
    cast = obj.to_Surface() if kind == "Surface" else obj.to_SubSurface()
    if not cast.is_initialized():
        return None
    surface = cast.get()
    if not surface.isConstructionDefaulted():
        return None
    effective = surface.construction()
    effective = effective.get() if effective.is_initialized() else None
    result = {
        "construction": _object_link(effective) if effective is not None else None,
        "source": None,
    }
    if effective is None:
        return result
    adjacent = surface.adjacentSurface() if kind == "Surface" else surface.adjacentSubSurface()
    if adjacent.is_initialized() and not adjacent.get().isConstructionDefaulted():
        neighbour = adjacent.get().construction()
        if neighbour.is_initialized() and neighbour.get().handle() == effective.handle():
            result["source"] = {"level": "adjacent", "owner": _object_link(adjacent.get())}
            return result
    space = surface.space()
    if not space.is_initialized():
        return result
    space = space.get()
    owners = [("space", space)]
    space_type = space.spaceType()
    if space_type.is_initialized():
        owners.append(("space_type", space_type.get()))
    story = space.buildingStory()
    if story.is_initialized():
        owners.append(("story", story.get()))
    building = space.model().building()
    if building.is_initialized():
        owners.append(("building", building.get()))
        building_space_type = building.get().spaceType()
        if building_space_type.is_initialized():
            owners.append(("building_space_type", building_space_type.get()))
    for level, owner in owners:
        construction_set = owner.defaultConstructionSet()
        if not construction_set.is_initialized():
            continue
        found = construction_set.get().getDefaultConstruction(surface)
        if not found.is_initialized():
            continue
        if found.get().handle() == effective.handle():
            result["source"] = {
                "level": level,
                "owner": _object_link(owner),
                "construction_set": _object_link(construction_set.get()),
            }
        break
    return result


def _actual_index(schema: dict, field: dict, group_index: int | None, idd) -> int:
    if field in schema["fields"]:
        if group_index is not None:
            raise ValueError("group_index is only valid for an extensible field")
        return field["index"]
    group = schema["extensible_group"]
    if (
        field not in group
        or isinstance(group_index, bool)
        or not isinstance(group_index, int)
        or group_index < 0
    ):
        raise ValueError("A valid group_index is required for an extensible field")
    return len(idd.nonextensibleFields()) + group_index * len(group) + field["index"]


def _field_by_id(schema: dict, field_id: Any, group_index: int | None, idd) -> tuple[dict, int]:
    if not isinstance(field_id, str):
        raise ValueError("field_id must be a catalog field identifier")
    field = next(
        (item for item in schema["fields"] if item["id"] == field_id),
        None,
    )
    if field is None and group_index is not None:
        field = next(
            (item for item in schema["extensible_group"] if item["id"] == field_id),
            None,
        )
    if field is None or not field.get("editable", True):
        raise ValueError("Field is not editable or is not in the object catalog")
    return field, _actual_index(schema, field, group_index, idd)


def _normalized_value(field: dict, value: Any) -> str:
    if value is None:
        if field["required"]:
            raise ValueError(f"{field['name']} is required")
        return ""
    kind = field["type"]
    if kind in {"real", "integer"}:
        if isinstance(value, bool):
            raise ValueError(f"{field['name']} must be numeric")
        special = str(value).strip().lower()
        if special in {"autosize", "autocalculate"}:
            if not (field["autosizable"] if special == "autosize" else field["autocalculatable"]):
                raise ValueError(f"{field['name']} does not accept {special}")
            return special
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field['name']} must be numeric") from exc
        if not math.isfinite(number):
            raise ValueError(f"{field['name']} must be finite")
        if kind == "integer" and not number.is_integer():
            raise ValueError(f"{field['name']} must be an integer")
        if field["minimum"] is not None and number < field["minimum"]:
            raise ValueError(f"{field['name']} is below its minimum")
        if field["maximum"] is not None and number > field["maximum"]:
            raise ValueError(f"{field['name']} is above its maximum")
        return str(int(number)) if kind == "integer" else str(number)
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError(f"{field['name']} must be text of at most 2000 characters")
    if field["required"] and not value.strip():
        raise ValueError(f"{field['name']} is required")
    if kind == "choice" and field["choices"]:
        choices = {choice["value"] for choice in field["choices"]}
        if value not in choices:
            raise ValueError(f"{field['name']} is not one of its IDD choices")
    if kind == "objectlist" and value:
        return value
    return value


def _reference_name(model, value: str, field: dict) -> str:
    target = _find_object(model, value)
    allowed_lists = set(field["object_lists"])
    references = set(target.iddObject().references())
    if not allowed_lists.intersection(references) and "AllObjects" not in allowed_lists:
        raise ValueError(f"Selected object is not allowed for {field['name']}")
    name = _object_name(target, target.iddObject())
    if not name:
        raise ValueError("Selected reference object has no name")
    return name


def _reference_options(field: dict, model_objects) -> list[dict[str, str]]:
    allowed_lists = set(field["object_lists"])
    options = []
    for candidate in model_objects:
        idd = candidate.iddObject()
        if not allowed_lists.intersection(idd.references()) and "AllObjects" not in allowed_lists:
            continue
        options.append({
            "handle": str(candidate.handle()),
            "type": idd.name().removeprefix("OS:"),
            "name": _display_name(candidate, idd),
        })
    options.sort(key=lambda item: (item["type"].casefold(), item["name"].casefold(), item["handle"]))
    return options


def _space_type_comparison(model) -> dict[str, Any]:
    model_objects = list(model.objects())
    supported_assignments = {
        "Default Construction Set Name",
        "Default Schedule Set Name",
        "Design Specification Outdoor Air Object Name",
    }
    assignment_fields = {
        field["name"]: field
        for field in get_object_type("SpaceType")["fields"]
        if field["name"] in supported_assignments
    }
    rows = {}
    for obj in model_objects:
        idd = obj.iddObject()
        if idd.name() != "OS:SpaceType":
            continue
        handle = str(obj.handle())
        assignments = {}
        for field_item in assignment_fields.values():
            target = _get_target(obj, field_item["index"])
            assignments[field_item["id"]] = (
                {
                    "handle": str(target.handle()),
                    "type": target.iddObject().name().removeprefix("OS:"),
                    "name": _object_name(target, target.iddObject()),
                }
                if target is not None
                else None
            )
        rows[handle] = {
            "handle": handle,
            "name": _object_name(obj, idd) or f"SpaceType ({handle[:8]})",
            "assignments": assignments,
            "loads": [],
        }

    load_types = {"Lights", "ElectricEquipment", "People"}
    for obj in model_objects:
        idd = obj.iddObject()
        kind = idd.name().removeprefix("OS:")
        if kind not in load_types:
            continue
        schema = get_object_type(kind)
        owner_field = next(
            (
                field for field in schema["fields"]
                if field["name"] == "Space or SpaceType Name"
            ),
            None,
        )
        if owner_field is None:
            continue
        owner = _get_target(obj, owner_field["index"])
        if owner is None:
            continue
        row = rows.get(str(owner.handle()))
        if row is None:
            continue
        schedule_fields = [
            field for field in schema["fields"]
            if field["type"] == "objectlist"
            and any("ScheduleNames" in value for value in field["object_lists"])
        ]
        schedules = []
        for schedule_field in schedule_fields:
            target = _get_target(obj, schedule_field["index"])
            schedules.append({
                "field": schedule_field["name"],
                "name": _object_name(target, target.iddObject()) if target else None,
            })
        row["loads"].append({
            "handle": str(obj.handle()),
            "type": kind,
            "name": _object_name(obj, idd) or f"{kind} ({str(obj.handle())[:8]})",
            "schedules": schedules,
        })

    for row in rows.values():
        row["loads"].sort(
            key=lambda item: (item["type"].casefold(), item["name"].casefold(), item["handle"])
        )
    return {
        "items": sorted(
            rows.values(),
            key=lambda item: (item["name"].casefold(), item["handle"]),
        ),
        "assignment_fields": [
            {
                "id": field["id"],
                "name": field["name"],
                "options": _reference_options(field, model_objects),
            }
            for field in assignment_fields.values()
        ],
    }


_SPACE_DEFAULT_FIELDS = {
    "construction_set": "Default Construction Set Name",
    "schedule_set": "Default Schedule Set Name",
    "design_specification_outdoor_air": "Design Specification Outdoor Air Object Name",
}


def _space_workspace(model, space_handle: str) -> dict[str, Any]:
    space = _find_object(model, space_handle)
    if space.iddObject().name() != "OS:Space":
        raise ValueError("handle must identify a Space")

    model_objects = list(model.objects())
    building = next(
        (
            obj for obj in model_objects
            if obj.iddObject().name() == "OS:Building"
        ),
        None,
    )
    space_schema = get_object_type("Space")
    space_type = _target_for_field(space, space_schema, "Space Type Name")
    thermal_zone = _target_for_field(space, space_schema, "Thermal Zone Name")

    tiers = {
        "construction_set": [
            ("space", space, "Space"),
            ("space_type", space_type, "SpaceType"),
            ("building", building, "Building"),
        ],
        "schedule_set": [
            ("space", space, "Space"),
            ("space_type", space_type, "SpaceType"),
            ("building", building, "Building"),
        ],
        "design_specification_outdoor_air": [
            ("space", space, "Space"),
            ("space_type", space_type, "SpaceType"),
            ("thermal_zone", thermal_zone, "ThermalZone"),
        ],
    }
    defaults = {"explicit": {}, "inherited": {}, "effective": {}}
    for key, field_name in _SPACE_DEFAULT_FIELDS.items():
        assignments = []
        for source, owner, object_type in tiers[key]:
            if owner is None:
                continue
            target = _target_for_field(
                owner, get_object_type(object_type), field_name
            )
            if target is None:
                continue
            item = {"source": source, "assignment": _object_reference(target)}
            assignments.append(item)
            if source == "space":
                defaults["explicit"][key] = item["assignment"]
            else:
                defaults["inherited"].setdefault(key, []).append(item)
        defaults["explicit"].setdefault(key, None)
        defaults["inherited"].setdefault(key, [])
        defaults["effective"][key] = assignments[0] if assignments else None

    space_id = str(space.handle())
    space_type_id = str(space_type.handle()) if space_type is not None else None
    loads = []
    surfaces = []
    surfaces_by_handle = {}
    subsurfaces_by_parent = {}
    for obj in model_objects:
        kind = obj.iddObject().name().removeprefix("OS:")
        if kind == "Surface":
            schema = get_object_type(kind)
            owner = _target_for_field(obj, schema, "Space Name")
            if owner is None or str(owner.handle()) != space_id:
                continue
            handle = str(obj.handle())
            item = _space_surface_summary(obj, schema)
            item["subsurfaces"] = []
            surfaces.append(item)
            surfaces_by_handle[handle] = item
        elif kind == "SubSurface":
            schema = get_object_type(kind)
            parent = _target_for_field(obj, schema, "Surface Name")
            if parent is not None:
                subsurfaces_by_parent.setdefault(str(parent.handle()), []).append(
                    (obj, schema)
                )
        else:
            schema = _supported_load_schema(kind)
            if schema is None:
                continue
            owner = _target_for_field(obj, schema, "Space or SpaceType Name")
            if owner is None:
                continue
            owner_handle = str(owner.handle())
            if owner_handle not in {space_id, space_type_id}:
                continue
            owner_type = owner.iddObject().name().removeprefix("OS:")
            loads.append({
                **_space_object_summary(obj, schema),
                "assigned_to": {
                    "type": owner_type,
                    "handle": owner_handle,
                    "name": _object_name(owner, owner.iddObject())
                    or f"{owner_type} ({owner_handle[:8]})",
                },
            })

    for parent_handle, children in subsurfaces_by_parent.items():
        surface = surfaces_by_handle.get(parent_handle)
        if surface is not None:
            surface["subsurfaces"] = [
                _space_surface_summary(obj, schema, subsurface=True)
                for obj, schema in children
            ]
            surface["subsurfaces"].sort(
                key=lambda item: (
                    (item["name"] or "").casefold(),
                    item["handle"],
                )
            )

    loads.sort(
        key=lambda item: (
            item["type"].casefold(),
            item["name"].casefold(),
            item["handle"],
        )
    )
    surfaces.sort(
        key=lambda item: (
            (item["name"] or "").casefold(),
            item["handle"],
        )
    )
    space_type_options = [
        _object_reference(obj)
        for obj in model_objects
        if obj.iddObject().name() == "OS:SpaceType"
    ]
    space_type_options.sort(
        key=lambda item: (item["name"].casefold(), item["handle"])
    )
    return {
        "handle": space_id,
        "name": _object_name(space, space.iddObject())
        or f"Space ({space_id[:8]})",
        "space_type": _object_reference(space_type),
        "thermal_zone": _object_reference(thermal_zone),
        "space_type_options": space_type_options,
        "defaults": defaults,
        "loads": loads,
        "surfaces": surfaces,
    }


def _target_for_field(obj, schema: dict, field_name: str):
    field = next(
        (
            item for item in schema["fields"]
            if item["name"] == field_name and item["type"] == "objectlist"
        ),
        None,
    )
    return _get_target(obj, field["index"]) if field is not None else None


def _object_reference(obj) -> dict[str, str] | None:
    if obj is None:
        return None
    idd = obj.iddObject()
    kind = idd.name().removeprefix("OS:")
    handle = str(obj.handle())
    return {
        "handle": handle,
        "type": kind,
        "name": _object_name(obj, idd) or f"{kind} ({handle[:8]})",
    }


def _supported_load_schema(kind: str) -> dict[str, Any] | None:
    if kind not in get_catalog()["objects"]:
        return None
    schema = get_object_type(kind)
    if not any(
        field["name"] == "Space or SpaceType Name"
        and field["type"] == "objectlist"
        for field in schema["fields"]
    ):
        return None
    return schema


def _space_object_summary(obj, schema: dict) -> dict[str, Any]:
    idd = obj.iddObject()
    handle = str(obj.handle())
    values = {}
    references = {}
    for field_item in schema["fields"]:
        values[field_item["id"]] = _read_string(obj, field_item["index"])
        if field_item["type"] == "objectlist":
            reference = _object_reference(
                _get_target(obj, field_item["index"])
            )
            if reference is not None:
                references[field_item["id"]] = reference
    return {
        "handle": handle,
        "type": idd.name().removeprefix("OS:"),
        "name": _object_name(obj, idd) or f"Object ({handle[:8]})",
        "values": values,
        "references": references,
    }


def _space_surface_summary(
    obj, schema: dict, *, subsurface: bool = False
) -> dict[str, Any]:
    type_field = "Sub Surface Type" if subsurface else "Surface Type"
    construction = _target_for_field(obj, schema, "Construction Name")
    summary = _space_object_summary(obj, schema)
    summary["construction"] = _object_reference(construction)
    summary["surface_type"] = _field_string(obj, schema, type_field)
    if not subsurface:
        summary["outside_boundary_condition"] = _field_string(
            obj, schema, "Outside Boundary Condition"
        )
    return summary


def _field_string(obj, schema: dict, field_name: str) -> str | None:
    field = next(
        (item for item in schema["fields"] if item["name"] == field_name),
        None,
    )
    return _read_string(obj, field["index"]) if field is not None else None


def _set_space_type(
    model, space_handle: str, space_type_handle: str | None
) -> dict[str, Any]:
    if space_type_handle is not None and (
        not isinstance(space_type_handle, str) or not space_type_handle
    ):
        raise ValueError("space_type_handle must be a SpaceType handle or null")
    space = _find_object(model, space_handle)
    if space.iddObject().name() != "OS:Space":
        raise ValueError("space_handle must identify a Space")
    if space_type_handle is not None:
        space_type = _find_object(model, space_type_handle)
        if space_type.iddObject().name() != "OS:SpaceType":
            raise ValueError("space_type_handle must identify a SpaceType")
    schema = get_object_type("Space")
    field = next(
        item for item in schema["fields"] if item["name"] == "Space Type Name"
    )
    _, value = _assign(
        model,
        space,
        space.iddObject(),
        schema,
        field["id"],
        space_type_handle,
    )
    return {
        "action": "set_space_type applied",
        "target": "Space SpaceType assignment",
        "inputs": {
            "space_handle": space_handle,
            "field_id": field["id"],
        },
        "value": value,
    }


def _set_space_type_assignments(
    model, handles: list[str], field_id: str, value: str | None
) -> dict[str, Any]:
    if not isinstance(handles, list) or not handles:
        raise ValueError("Select one or more SpaceTypes")
    if len(handles) > 500 or any(not isinstance(handle, str) or not handle for handle in handles):
        raise ValueError("SpaceType handles must be a list of at most 500 handles")
    if len(set(handles)) != len(handles):
        raise ValueError("SpaceType handles must be unique")
    if value is not None and not isinstance(value, str):
        raise ValueError("Assignment value must be a model object handle or null")

    schema = get_object_type("SpaceType")
    supported_names = {
        "Default Construction Set Name",
        "Default Schedule Set Name",
        "Design Specification Outdoor Air Object Name",
    }
    field = next(
        (
            item for item in schema["fields"]
            if item["id"] == field_id and item["name"] in supported_names
        ),
        None,
    )
    if field is None:
        raise ValueError("Multi-edit is only available for supported SpaceType assignments")

    objects = [_find_object(model, handle) for handle in handles]
    if any(obj.iddObject().name() != "OS:SpaceType" for obj in objects):
        raise ValueError("Every selected object must be a SpaceType")
    if value:
        _reference_name(model, value, field)

    for obj in objects:
        _assign(model, obj, obj.iddObject(), schema, field_id, value)
    return {
        "target": "SpaceType assignments",
        "inputs": {"handles": handles, "field_id": field_id},
        "value": value,
        "updated_count": len(handles),
    }


def _get_target(obj, index: int):
    target = obj.getTarget(index)
    return target.get() if target.is_initialized() else None


def _reference_usage_counts(model_objects) -> dict[str, int]:
    references: dict[str, set[str]] = {}
    for source in model_objects:
        source_handle = str(source.handle())
        idd = source.iddObject()
        fields = idd.nonextensibleFields()
        for index, idd_field in enumerate(fields):
            if idd_field.properties().objectLists:
                target = _get_target(source, index)
                if target is not None:
                    references.setdefault(str(target.handle()), set()).add(source_handle)

        group_fields = idd.extensibleGroup()
        if not group_fields:
            continue
        base_count = len(fields)
        group_count = max(0, (source.numFields() - base_count) // len(group_fields))
        for group_index in range(group_count):
            start = base_count + group_index * len(group_fields)
            for relative_index, idd_field in enumerate(group_fields):
                if idd_field.properties().objectLists:
                    target = _get_target(source, start + relative_index)
                    if target is not None:
                        references.setdefault(str(target.handle()), set()).add(source_handle)
    return {handle: len(sources) for handle, sources in references.items()}


def _objects_referencing(model_objects, target_handle: str) -> list[dict[str, str]]:
    result = []
    seen = set()
    for source in model_objects:
        source_handle = str(source.handle())
        idd = source.iddObject()
        fields = idd.nonextensibleFields()
        references_target = any(
            idd_field.properties().objectLists
            and (target := _get_target(source, index)) is not None
            and str(target.handle()) == target_handle
            for index, idd_field in enumerate(fields)
        )
        if not references_target:
            group_fields = idd.extensibleGroup()
            if group_fields:
                base_count = len(fields)
                group_count = max(0, (source.numFields() - base_count) // len(group_fields))
                references_target = any(
                    idd_field.properties().objectLists
                    and (target := _get_target(
                        source,
                        base_count + group_index * len(group_fields) + relative_index,
                    )) is not None
                    and str(target.handle()) == target_handle
                    for group_index in range(group_count)
                    for relative_index, idd_field in enumerate(group_fields)
                )
        if references_target and source_handle not in seen:
            seen.add(source_handle)
            result.append({
                "handle": source_handle,
                "type": idd.name().removeprefix("OS:"),
                "name": _object_name(source, idd) or source_handle,
            })
    result.sort(key=lambda item: (item["type"].casefold(), item["name"].casefold(), item["handle"]))
    return result


def _assign(
    model, obj, idd, schema, field_id, value, group_index=None, unit_system="SI"
) -> tuple[str, str | None]:
    field, index = _field_by_id(schema, field_id, group_index, idd)
    if _is_topology_reference(field):
        raise ValueError(
            f"{field['name']} is managed through HVAC topology operations, not direct field edits"
        )
    if unit_system not in {"SI", "IP"}:
        raise ValueError("units must be SI or IP")
    if (
        unit_system == "IP"
        and value is not None
        and field["type"] in {"real", "integer"}
        and field.get("units")
        and field.get("ip_units")
        and field["units"] != field["ip_units"]
        and str(value).strip().lower() not in {"", "autosize", "autocalculate"}
    ):
        try:
            value = _convert_units(float(value), field["ip_units"], field["units"])
        except ValueError as exc:
            raise ValueError(f"Unable to convert {field['name']} from IP units: {exc}") from exc
    actual_value = _normalized_value(field, value)
    if field["type"] == "objectlist" and actual_value:
        actual_value = _reference_name(model, actual_value, field)
    if field["name"] == "Name" and group_index is None:
        result = obj.setName(actual_value)
        if not result.is_initialized():
            raise ValueError(f"OpenStudio rejected the name for {schema['idd_name']}")
        return field["id"], result.get()
    if field["type"] == "real" and actual_value not in {"autosize", "autocalculate", ""}:
        accepted = obj.setDouble(index, float(actual_value))
    elif field["type"] == "integer" and actual_value not in {"autosize", "autocalculate", ""}:
        accepted = obj.setInt(index, int(actual_value))
    else:
        accepted = obj.setString(index, actual_value)
    if not accepted:
        raise ValueError(f"OpenStudio rejected the value for {field['name']}")
    return field["id"], actual_value or None


def _set_field(model, command: dict) -> dict:
    _require_keys(command, {"type", "handle", "field_id", "value", "group_index", "units"},
                  {"type", "handle", "field_id", "value"})
    obj = _find_object(model, command.get("handle"))
    idd = obj.iddObject()
    kind = idd.name().removeprefix("OS:")
    schema = get_object_type(kind)
    _require_writable(schema)
    field_id, value = _assign(
        model, obj, idd, schema, command.get("field_id"), command.get("value"),
        command.get("group_index"), command.get("units", "SI"),
    )
    return {
        "target": f"{kind}:{_object_name(obj, idd) or str(obj.handle())}",
        "inputs": {
            "field_id": field_id,
            "group_index": command.get("group_index"),
            "units": command.get("units", "SI"),
        },
        "value": value,
    }


MAX_SPACE_TRANSLATION_M = 1000.0


def _translate_space(model, command: dict) -> dict:
    """Move a Space by a Building-frame delta in metres, as dragged in the 3D view."""
    import openstudio

    _require_keys(command, {"type", "handle", "delta"}, {"type", "handle", "delta"})
    space = model.getSpace(_find_object(model, command.get("handle")).handle())
    if not space.is_initialized():
        raise ValueError("translate_space needs a Space handle")
    space = space.get()
    delta = command.get("delta")
    if (
        not isinstance(delta, list)
        or len(delta) != 3
        or not all(
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            for value in delta
        )
    ):
        raise ValueError("delta must be three finite numbers in metres")
    if not any(delta):
        raise ValueError("delta must move the space")
    if max(abs(value) for value in delta) > MAX_SPACE_TRANSLATION_M:
        raise ValueError(f"delta may not exceed {MAX_SPACE_TRANSLATION_M:g} m on any axis")
    # Space origins and the /geometry coordinates the view draws share the
    # Building frame (buildingTransformation excludes the north axis), so the
    # drag is pre-multiplied unchanged. setTransformation, not the origin
    # setters: on a rotated Space those leave the cached transformation stale.
    moved = openstudio.Transformation.translation(
        openstudio.Vector3d(*(float(value) for value in delta))
    ) * space.transformation()
    if not space.setTransformation(moved):
        raise ValueError("OpenStudio rejected the moved Space transformation")
    origin = [space.xOrigin(), space.yOrigin(), space.zOrigin()]
    matched = sum(
        1 for surface in space.surfaces() if surface.outsideBoundaryCondition() == "Surface"
    )
    return {
        "target": f"Space:{space.nameString()}",
        "inputs": {"delta_m": [float(value) for value in delta]},
        "value": {"origin_m": origin, "matched_surfaces": matched},
    }


def simulation_settings(model) -> dict[str, Any]:
    """Return supported run-period dates and the zone timestep."""
    run_period = model.runPeriod()
    if run_period.is_initialized():
        run_period = run_period.get()
        start_month = run_period.getBeginMonth()
        start_day = run_period.getBeginDayOfMonth()
        end_month = run_period.getEndMonth()
        end_day = run_period.getEndDayOfMonth()
    else:
        start_month, start_day, end_month, end_day = 1, 1, 12, 31

    timestep = model.timestep()
    timesteps_per_hour = (
        timestep.get().numberOfTimestepsPerHour()
        if timestep.is_initialized()
        else 6
    )
    return {
        "start_month": start_month,
        "start_day": start_day,
        "end_month": end_month,
        "end_day": end_day,
        "timesteps_per_hour": timesteps_per_hour,
    }


def _simulation_settings_date(month: Any, day: Any, label: str) -> date:
    if (
        isinstance(month, bool)
        or not isinstance(month, int)
        or isinstance(day, bool)
        or not isinstance(day, int)
    ):
        raise ValueError(f"{label} month and day must be integers")
    try:
        return date(2000, month, day)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid calendar date") from exc


def _validated_simulation_settings(settings: Any) -> dict[str, int]:
    keys = {
        "start_month",
        "start_day",
        "end_month",
        "end_day",
        "timesteps_per_hour",
    }
    if not isinstance(settings, dict) or set(settings) != keys:
        raise ValueError("Simulation settings require start/end month/day and timesteps_per_hour")
    start = _simulation_settings_date(
        settings["start_month"], settings["start_day"], "Run-period start"
    )
    end = _simulation_settings_date(
        settings["end_month"], settings["end_day"], "Run-period end"
    )
    if end < start:
        raise ValueError("Run-period end must be on or after its start")
    timesteps_per_hour = settings["timesteps_per_hour"]
    if (
        isinstance(timesteps_per_hour, bool)
        or not isinstance(timesteps_per_hour, int)
        or timesteps_per_hour not in TIMESTEPS_PER_HOUR
    ):
        raise ValueError(
            "Timesteps per hour must be one of "
            + ", ".join(str(value) for value in TIMESTEPS_PER_HOUR)
        )
    return {
        "start_month": start.month,
        "start_day": start.day,
        "end_month": end.month,
        "end_day": end.day,
        "timesteps_per_hour": timesteps_per_hour,
    }


def _unique_simulation_object(model, kind: str, getter_name: str):
    optional = getattr(model, getter_name)()
    if optional.is_initialized():
        return optional.get()

    import openstudio

    idd_optional = openstudio.IddFactory.instance().getObject(f"OS:{kind}")
    if not idd_optional.is_initialized():
        raise RuntimeError(f"OpenStudio SDK no longer has OS:{kind}")
    added = model.addObject(openstudio.IdfObject(idd_optional.get()))
    if not added.is_initialized():
        raise ValueError(f"OpenStudio could not add OS:{kind}")
    optional = getattr(model, getter_name)()
    if not optional.is_initialized():
        raise ValueError(f"OpenStudio could not access OS:{kind}")
    return optional.get()


def update_simulation_settings(model, settings: Any) -> dict[str, Any]:
    """Validate and apply supported simulation settings to an OpenStudio model."""
    values = _validated_simulation_settings(settings)
    run_period = _unique_simulation_object(model, "RunPeriod", "runPeriod")
    timestep = _unique_simulation_object(model, "Timestep", "timestep")

    setters = (
        (run_period.setBeginMonth, values["start_month"], "run-period start month"),
        (run_period.setBeginDayOfMonth, values["start_day"], "run-period start day"),
        (run_period.setEndMonth, values["end_month"], "run-period end month"),
        (run_period.setEndDayOfMonth, values["end_day"], "run-period end day"),
        (
            timestep.setNumberOfTimestepsPerHour,
            values["timesteps_per_hour"],
            "timesteps per hour",
        ),
    )
    for setter, value, label in setters:
        if not setter(value):
            raise ValueError(f"OpenStudio rejected the {label}")
    return {"settings": values, "value": values}


def _set_schedule_rule_priority(model, command: dict) -> dict:
    _require_keys(
        command,
        {"type", "ruleset_handle", "rule_handle", "priority"},
        {"type", "ruleset_handle", "rule_handle", "priority"},
    )
    ruleset_object = _find_object(model, command["ruleset_handle"])
    if ruleset_object.iddObject().name() != "OS:Schedule:Ruleset":
        raise ValueError("ruleset_handle must identify a Schedule:Ruleset")
    ruleset_optional = ruleset_object.to_ScheduleRuleset()
    if not ruleset_optional.is_initialized():
        raise ValueError("OpenStudio could not access the Schedule:Ruleset")
    ruleset = ruleset_optional.get()
    rule_object = _find_object(model, command["rule_handle"])
    if rule_object.iddObject().name() != "OS:Schedule:Rule":
        raise ValueError("rule_handle must identify a Schedule:Rule")
    rule_optional = rule_object.to_ScheduleRule()
    if not rule_optional.is_initialized():
        raise ValueError("OpenStudio could not access the Schedule:Rule")
    rule = rule_optional.get()
    if str(rule.scheduleRuleset().handle()) != str(ruleset.handle()):
        raise ValueError("The Schedule:Rule does not belong to this Schedule:Ruleset")
    rules = ruleset.scheduleRules()
    priority = command["priority"]
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ValueError("priority must be an integer")
    if not 0 <= priority < len(rules):
        raise ValueError(f"priority must be between 0 and {len(rules) - 1}")
    old_priority = rule.ruleIndex()
    if old_priority == priority:
        raise ValueError("Schedule:Rule already has that priority")
    if not ruleset.setScheduleRuleIndex(rule, priority):
        raise ValueError("OpenStudio could not change the Schedule:Rule priority")
    return {
        "target": f"Schedule:Rule:{_object_name(rule, rule.iddObject()) or str(rule.handle())}",
        "inputs": {
            "ruleset_handle": str(ruleset.handle()),
            "rule_handle": str(rule.handle()),
            "old_priority": old_priority,
            "priority": priority,
        },
        "value": priority,
    }


def _add_schedule_rule(model, command: dict) -> dict:
    allowed = {
        "type", "ruleset_handle", "name", "start_month", "start_day",
        "end_month", "end_day", "weekdays",
    }
    _require_keys(command, allowed, allowed)
    ruleset_object = _find_object(model, command["ruleset_handle"])
    if ruleset_object.iddObject().name() != "OS:Schedule:Ruleset":
        raise ValueError("ruleset_handle must identify a Schedule:Ruleset")
    ruleset_optional = ruleset_object.to_ScheduleRuleset()
    if not ruleset_optional.is_initialized():
        raise ValueError("OpenStudio could not access the Schedule:Ruleset")
    ruleset = ruleset_optional.get()
    initial_rule_count = len(ruleset.scheduleRules())
    name = command["name"]
    if not isinstance(name, str) or not name.strip() or len(name) > 2000:
        raise ValueError("Schedule rule name must be non-empty text of at most 2000 characters")

    date_values = {}
    for key in ("start_month", "start_day", "end_month", "end_day"):
        value = command[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{key} must be an integer")
        date_values[key] = value
    try:
        start = date(2000, date_values["start_month"], date_values["start_day"])
        end = date(2000, date_values["end_month"], date_values["end_day"])
    except ValueError as exc:
        raise ValueError(f"Schedule rule date is invalid: {exc}") from exc

    days = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
    weekdays = command["weekdays"]
    if (
        not isinstance(weekdays, list)
        or not weekdays
        or any(not isinstance(day, str) or day not in days for day in weekdays)
        or len(weekdays) != len(set(weekdays))
    ):
        raise ValueError("weekdays must contain unique weekday names and at least one day")

    import openstudio

    rule = openstudio.model.ScheduleRule(ruleset)
    schema = get_object_type("Schedule:Rule")
    fields = {field["name"]: field for field in schema["fields"]}
    values = {
        "Name": name.strip(),
        "Date Specification Type": "DateRange",
        "Start Month": str(start.month),
        "Start Day": str(start.day),
        "End Month": str(end.month),
        "End Day": str(end.day),
        **{
            f"Apply {day}": "Yes" if day in weekdays else "No"
            for day in days
        },
    }
    idd = rule.iddObject()
    for field_name, value in values.items():
        field = fields.get(field_name)
        if field is None or not field.get("editable", True):
            raise RuntimeError(f"Schedule:Rule catalog is missing editable {field_name}")
        _assign(model, rule, idd, schema, field["id"], value)

    if not any(str(existing.handle()) == str(rule.handle()) for existing in ruleset.scheduleRules()):
        raise RuntimeError("OpenStudio did not attach the new rule to its ruleset")
    if rule.ruleIndex() != initial_rule_count and not ruleset.setScheduleRuleIndex(
        rule, initial_rule_count
    ):
        raise RuntimeError("OpenStudio could not place the new rule at the lowest priority")
    return {
        "target": f"Schedule:Rule:{name.strip()}",
        "inputs": {
            "ruleset_handle": str(ruleset.handle()),
            "start_month": start.month,
            "start_day": start.day,
            "end_month": end.month,
            "end_day": end.day,
            "weekdays": [day for day in days if day in weekdays],
        },
        "value": {
            "handle": str(rule.handle()),
            "priority": initial_rule_count,
        },
    }


def _add_output_variable(model, command: dict) -> dict:
    allowed = {"type", "variable_name", "reporting_frequency"}
    _require_keys(command, allowed, allowed)
    variable_name = command["variable_name"]
    if not isinstance(variable_name, str) or not variable_name.strip() or len(variable_name) > 2000:
        raise ValueError("Output variable name must be non-empty text of at most 2000 characters")
    variable_name = variable_name.strip()
    reporting_frequency = command["reporting_frequency"]
    if not isinstance(reporting_frequency, str):
        raise ValueError("reporting_frequency must be text")

    import openstudio

    supported_frequencies = openstudio.model.OutputVariable.reportingFrequencyValues()
    if reporting_frequency not in supported_frequencies:
        raise ValueError(
            "Unsupported reporting frequency; choose one of "
            + ", ".join(supported_frequencies)
        )
    if any(
        existing.variableName().strip().casefold() == variable_name.casefold()
        and existing.keyValue().strip() == "*"
        for existing in model.getOutputVariables()
    ):
        raise ValueError(
            f"An all-keys Output:Variable request already exists for {variable_name!r}"
        )

    variable = openstudio.model.OutputVariable(variable_name, model)
    if not variable.setKeyValue("*"):
        raise ValueError("OpenStudio could not set the Output:Variable key to all keys")
    if not variable.setReportingFrequency(reporting_frequency):
        raise ValueError("OpenStudio rejected the Output:Variable reporting frequency")
    if (
        variable.variableName() != variable_name
        or variable.keyValue() != "*"
        or variable.reportingFrequency() != reporting_frequency
    ):
        raise RuntimeError("OpenStudio did not preserve the requested Output:Variable settings")
    return {
        "target": f"Output:Variable:{variable_name}",
        "inputs": {
            "variable_name": variable_name,
            "key_value": "*",
            "reporting_frequency": reporting_frequency,
        },
        "value": {
            "handle": str(variable.handle()),
            "variable_name": variable.variableName(),
            "key_value": variable.keyValue(),
            "reporting_frequency": variable.reportingFrequency(),
        },
    }


def _add_object(model, command: dict) -> dict:
    _require_keys(command, {"type", "object_type", "values"}, {"type", "object_type"})
    object_type = command.get("object_type")
    schema = get_object_type(object_type)
    _require_writable(schema)
    values = command.get("values", {})
    if not isinstance(values, dict):
        raise ValueError("values must be an object keyed by catalog field ID")
    required = {item["id"] for item in schema["fields"] if item["required"] and item["editable"]}
    if required - values.keys():
        raise ValueError("Missing required field IDs: " + ", ".join(sorted(required - values.keys())))
    import openstudio

    idd_factory = openstudio.IddFactory.instance()
    idd_optional = idd_factory.getObject(schema["idd_name"])
    if not idd_optional.is_initialized():
        raise CatalogError(f"OpenStudio SDK no longer has {schema['idd_name']}")
    idf_object = openstudio.IdfObject(idd_optional.get())
    for field_id, value in values.items():
        _assign(model, idf_object, idf_object.iddObject(), schema, field_id, value)
    added = model.addObject(idf_object)
    if not added.is_initialized():
        raise ValueError(f"OpenStudio could not add {object_type}")
    obj = added.get()
    idd = obj.iddObject()
    return {
        "target": f"{object_type}:{_object_name(obj, idd) or str(obj.handle())}",
        "inputs": {"object_type": object_type},
        "value": str(obj.handle()),
    }


def _insert_library_component(
    model, *, entry_id: str, target_handle: str, include_handle: bool = True
) -> dict[str, Any]:
    if entry_id != _LIBRARY_ENTRY_ID:
        raise ValueError("Unknown or unsupported library entry")
    before_signatures = _model_object_signatures(model)
    target = _find_object(model, target_handle)
    if target.iddObject().name() != "OS:Construction":
        raise ValueError("This library entry can only be appended to a Construction")

    layer_handles = _construction_layer_handles(target)
    if not layer_handles:
        raise ValueError("The target Construction has no valid material layers")
    name = _unique_object_name(model, "Material", "UI Library - Generic mineral wool")
    values = {"A2": name, **_LIBRARY_MATERIAL_VALUES}
    added = _add_object(
        model,
        {"type": "add_object", "object_type": "Material", "values": values},
    )
    material_handle = added["value"]
    _set_construction_layers(
        model,
        {
            "type": "set_construction_layers",
            "handle": target_handle,
            "layer_handles": [*layer_handles, material_handle],
        },
    )
    updated_layers = _construction_layer_handles(target)
    if updated_layers != [*layer_handles, material_handle]:
        raise RuntimeError("OpenStudio did not preserve the requested construction layer order")
    after_signatures = _model_object_signatures(model)
    if set(after_signatures) - set(before_signatures) != {material_handle}:
        raise ValueError("Library insertion created unexpected model objects")
    if any(
        before_signatures[handle] != after_signatures[handle]
        for handle in before_signatures
        if handle != target_handle
    ):
        raise ValueError("Library insertion changed an unrelated model object")
    target_fixed_fields = len(target.iddObject().nonextensibleFields())
    if (
        before_signatures[target_handle][:target_fixed_fields]
        != after_signatures[target_handle][:target_fixed_fields]
    ):
        raise ValueError("Library insertion changed unrelated Construction fields")

    insertion = {"type": "Material", "name": name, "values": values}
    if include_handle:
        insertion["handle"] = material_handle
    target_descriptor = _object_descriptor(target)
    return {
        "entry_id": entry_id,
        "target": target_descriptor,
        "insertion": insertion,
        "effects": {
            "created": [{"type": "Material", "name": name}],
            "updated": [target_descriptor],
        },
    }


def _construction_layer_handles(construction) -> list[str]:
    idd = construction.iddObject()
    schema = get_object_type("Construction")
    base_count = len(idd.nonextensibleFields())
    group_fields = idd.extensibleGroup()
    if len(group_fields) != 1 or not schema["extensible_group"]:
        raise ValueError("OpenStudio returned an unsupported Construction layer schema")
    group_count = max(0, (construction.numFields() - base_count) // len(group_fields))
    result = []
    for group_index in range(group_count):
        target = _get_target(construction, base_count + group_index * len(group_fields))
        if target is None:
            raise ValueError("The target Construction contains an unresolved layer")
        if "MaterialNames" not in target.iddObject().references():
            raise ValueError("The target Construction contains an incompatible layer")
        result.append(str(target.handle()))
    return result


def _unique_object_name(model, object_type: str, base_name: str) -> str:
    names = {
        _object_name(obj, obj.iddObject())
        for obj in model.objects()
        if obj.iddObject().name().removeprefix("OS:") == object_type
    }
    if base_name not in names:
        return base_name
    suffix = 2
    while f"{base_name} ({suffix})" in names:
        suffix += 1
    return f"{base_name} ({suffix})"


def _object_descriptor(obj) -> dict[str, str]:
    idd = obj.iddObject()
    handle = str(obj.handle())
    object_type = idd.name().removeprefix("OS:")
    return {
        "handle": handle,
        "type": object_type,
        "name": _object_name(obj, idd) or f"{object_type} ({handle[:8]})",
    }


def _model_object_signatures(model) -> dict[str, tuple[str, ...]]:
    return {
        str(obj.handle()): tuple(
            _read_string(obj, index) or "" for index in range(obj.numFields())
        )
        for obj in model.objects()
    }


def _model_object_reference_signatures(model) -> dict[str, tuple[tuple[int, str], ...]]:
    signatures = {}
    for obj in model.objects():
        idd = obj.iddObject()
        fixed_fields = idd.nonextensibleFields()
        group_fields = idd.extensibleGroup()
        references = []
        for index in range(obj.numFields()):
            if index < len(fixed_fields):
                idd_field = fixed_fields[index]
            elif group_fields:
                idd_field = group_fields[
                    (index - len(fixed_fields)) % len(group_fields)
                ]
            else:
                continue
            if idd_field.properties().objectLists:
                target = _get_target(obj, index)
                if target is not None:
                    references.append((index, str(target.handle())))
        signatures[str(obj.handle())] = tuple(references)
    return signatures


def _reference_field_indexes(model, target) -> dict[str, tuple[Any, list[int]]]:
    """Return SDK-verified references to target, keyed by referencing handle."""
    model_objects = list(model.objects())
    target_handle = str(target.handle())
    field_references: dict[str, tuple[Any, list[int]]] = {}
    for obj in model_objects:
        indexes = []
        idd = obj.iddObject()
        fixed_fields = idd.nonextensibleFields()
        group_fields = idd.extensibleGroup()
        for index in range(obj.numFields()):
            if index < len(fixed_fields):
                idd_field = fixed_fields[index]
            elif group_fields:
                idd_field = group_fields[
                    (index - len(fixed_fields)) % len(group_fields)
                ]
            else:
                continue
            if not idd_field.properties().objectLists:
                continue
            referenced = _get_target(obj, index)
            if referenced is not None and str(referenced.handle()) == target_handle:
                indexes.append(index)
        if indexes:
            field_references[str(obj.handle())] = (obj, indexes)

    sdk_references = {}
    for obj in target.sources():
        handle = str(obj.handle())
        indexes = sorted(int(index) for index in obj.getSourceIndices(target.handle()))
        if not indexes:
            raise ValueError("OpenStudio reported a source without reference fields")
        sdk_references[handle] = (obj, indexes)
    if set(field_references) != set(sdk_references) or any(
        field_references[handle][1] != sdk_references[handle][1]
        for handle in field_references
    ):
        raise ValueError("OpenStudio reference relationships could not be verified")
    return {
        handle: (obj, indexes)
        for handle, (obj, indexes) in sorted(sdk_references.items())
    }


def _rewire_contract(rewired: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The confirmable part of a rewire preview; names and layers are display-only."""
    return [
        {key: item[key] for key in ("handle", "type", "field_indices")}
        for item in rewired
    ]


def _consolidate_materials(model, *, source_handle: str, target_handle: str) -> dict[str, Any]:
    source = _find_object(model, source_handle)
    target = _find_object(model, target_handle)
    source_type = source.iddObject().name().removeprefix("OS:")
    target_type = target.iddObject().name().removeprefix("OS:")
    if source_handle == target_handle:
        raise ValueError("Consolidation requires two different Material handles")
    if source_type not in _SAFE_OBJECT_CONSOLIDATE_TYPES or source_type != target_type:
        raise ValueError("Consolidation is supported only between Material objects")
    source_descriptor = _object_descriptor(source)
    target_descriptor = _object_descriptor(target)

    name_index = get_object_type(source_type)["name_field_index"]
    source_values = tuple(
        _read_string(source, index) or "" for index in range(source.numFields())
    )
    target_values = tuple(
        _read_string(target, index) or "" for index in range(target.numFields())
    )
    if len(source_values) != len(target_values) or any(
        source_values[index] != target_values[index]
        for index in range(len(source_values))
        if index not in {0, name_index}
    ):
        raise ValueError("Materials are not equivalent apart from their names")

    references = _reference_field_indexes(model, source)
    rewired = []
    for referrer, indexes in references.values():
        referrer_type = referrer.iddObject().name().removeprefix("OS:")
        if referrer_type not in _SAFE_OBJECT_CONSOLIDATION_REFERRERS:
            raise ValueError(
                f"Consolidation cannot safely rewire references from {referrer_type}"
            )
        idd = referrer.iddObject()
        fixed_fields = idd.nonextensibleFields()
        group_fields = idd.extensibleGroup()
        if not group_fields:
            raise ValueError("Construction references are not extensible as expected")
        for index in indexes:
            field = (
                fixed_fields[index]
                if index < len(fixed_fields)
                else group_fields[(index - len(fixed_fields)) % len(group_fields)]
            )
            if "MaterialNames" not in field.properties().objectLists:
                raise ValueError(
                    "Consolidation encountered a Construction field that is not a material layer"
                )
        rewired.append({
            "handle": str(referrer.handle()),
            "type": referrer_type,
            "field_indices": indexes,
            "name": _object_descriptor(referrer)["name"],
            "layers": [
                (index - len(fixed_fields)) // len(group_fields) + 1
                for index in indexes
            ],
        })

    before_handles = {str(obj.handle()) for obj in model.objects()}
    before_signatures = _model_object_signatures(model)
    for referrer, indexes in references.values():
        for index in indexes:
            if not referrer.setPointer(index, target.handle()):
                raise ValueError("OpenStudio could not rewire a Construction material layer")
            resolved = _get_target(referrer, index)
            if resolved is None or str(resolved.handle()) != target_handle:
                raise ValueError("OpenStudio did not preserve the requested material reference")
    if not model.removeObject(source.handle()):
        raise ValueError("OpenStudio could not remove the consolidated Material")

    after_handles = {str(obj.handle()) for obj in model.objects()}
    if after_handles != before_handles - {source_handle}:
        raise ValueError("Consolidation removed or created unexpected model objects")
    after_signatures = _model_object_signatures(model)
    changed_fields = {
        handle: set(indexes)
        for handle, (_, indexes) in references.items()
    }
    for handle in after_handles:
        before = before_signatures[handle]
        after = after_signatures[handle]
        allowed_indexes = changed_fields.get(handle, set())
        if len(before) != len(after) or any(
            before[index] != after[index]
            for index in range(len(before))
            if index not in allowed_indexes
        ):
            raise ValueError("Consolidation changed an unrelated model field")
    for _, (referrer, indexes) in references.items():
        for index in indexes:
            resolved = _get_target(referrer, index)
            if resolved is None or str(resolved.handle()) != target_handle:
                raise ValueError("Consolidation left an unexpected material reference")

    return {
        "action": "consolidate",
        "source": source_descriptor,
        "target": target_descriptor,
        "removed": [source_descriptor],
        "removed_handles": [source_handle],
        "rewired": rewired,
    }


def _owned_descendants(obj) -> dict[str, Any]:
    """Objects the SDK treats as owned by obj (ParentObject.children), recursively."""
    result: dict[str, Any] = {}
    pending = [obj]
    while pending:
        parent = pending.pop().to_ParentObject()
        if not parent.is_initialized():
            continue
        for child in parent.get().children():
            handle = str(child.handle())
            if handle not in result:
                result[handle] = child
                pending.append(child)
    return result


def _reference_field_index_set(obj) -> set[int]:
    idd = obj.iddObject()
    fixed_fields = idd.nonextensibleFields()
    group_fields = idd.extensibleGroup()
    indexes = set()
    for index in range(obj.numFields()):
        if index < len(fixed_fields):
            idd_field = fixed_fields[index]
        elif group_fields:
            idd_field = group_fields[(index - len(fixed_fields)) % len(group_fields)]
        else:
            continue
        if idd_field.properties().objectLists:
            indexes.add(index)
    return indexes


def _duplicate_object(model, source) -> tuple[list[dict[str, str]], list[str]]:
    """Clone source with the objects it owns.

    Returns the created objects (the copy first, then its parts) and the names
    of reference fields the copy leaves empty, such as loop connections.
    """
    object_type = source.iddObject().name().removeprefix("OS:")
    if object_type not in _copyable_object_types():
        raise ValueError(f"Duplicate is unsupported for object type {object_type}")
    source_descriptor = _object_descriptor(source)
    existing_names = {
        (_object_name(obj, obj.iddObject()) or "").casefold()
        for obj in model.objects()
        if obj.iddObject().name().removeprefix("OS:") == object_type
    }
    base_name = f"{source_descriptor['name']} (copy)"
    name = base_name
    suffix = 2
    while name.casefold() in existing_names:
        name = f"{source_descriptor['name']} (copy {suffix})"
        suffix += 1

    before_handles = {str(obj.handle()) for obj in model.objects()}
    before_signatures = _model_object_signatures(model)
    before_references = _model_object_reference_signatures(model)
    source_optional = source.to_ModelObject()
    if not source_optional.is_initialized():
        raise ValueError(
            f"OpenStudio could not access {object_type} as a ModelObject"
        )
    duplicate = source_optional.get().clone(model)
    if duplicate.iddObject().name() != source.iddObject().name():
        raise ValueError(
            f"OpenStudio duplicated {object_type} as a different object type"
        )
    actual_name = duplicate.setName(name)
    if not actual_name.is_initialized() or actual_name.get() != name:
        raise ValueError(
            f"OpenStudio could not assign a unique {object_type} duplicate name"
        )
    duplicate_handle = str(duplicate.handle())
    after_handles = {str(obj.handle()) for obj in model.objects()}
    created_handles = after_handles - before_handles
    owned = _owned_descendants(duplicate)
    if (
        duplicate_handle not in created_handles
        or created_handles != {duplicate_handle} | set(owned)
    ):
        raise ValueError(
            f"Duplicating {object_type} created objects it does not own"
        )
    reference_indexes = _reference_field_index_set(source)
    name_index = get_object_type(object_type)["name_field_index"]
    source_values = tuple(
        _read_string(source, index) or "" for index in range(source.numFields())
    )
    duplicate_values = tuple(
        _read_string(duplicate, index) or ""
        for index in range(duplicate.numFields())
    )
    if len(source_values) != len(duplicate_values) or any(
        source_values[index] != duplicate_values[index]
        for index in range(len(source_values))
        if index not in {0, name_index} | reference_indexes
    ):
        raise ValueError(f"Duplicating {object_type} changed its field values")
    after_signatures = _model_object_signatures(model)
    after_references = _model_object_reference_signatures(model)
    if any(
        before_signatures[handle] != after_signatures[handle]
        for handle in before_handles
    ):
        raise ValueError(
            f"Duplicating {object_type} changed existing model objects"
        )
    if any(
        before_references[handle] != after_references[handle]
        for handle in before_handles
    ):
        raise ValueError(
            f"Duplicating {object_type} changed existing model references"
        )
    # A shared reference is kept or, for connections such as loop nodes, left
    # empty; only references to the copy's own parts may point elsewhere.
    source_references = dict(before_references[str(source.handle())])
    copy_references = dict(after_references[duplicate_handle])
    if not set(copy_references) <= set(source_references) or any(
        copy_references[index] != target and copy_references[index] not in owned
        for index, target in source_references.items()
        if index in copy_references
    ):
        raise ValueError(
            f"Duplicating {object_type} changed its shared references"
        )
    fields = get_object_type(object_type)["fields"]
    detached = [
        fields[index]["name"] if index < len(fields) else f"Field {index}"
        for index in sorted(set(source_references) - set(copy_references))
    ]
    parts = sorted(
        (_object_descriptor(obj) for obj in owned.values()),
        key=lambda item: (item["type"].casefold(), item["name"].casefold(), item["handle"]),
    )
    return [_object_descriptor(duplicate), *parts], detached


def _preview_safe_object_action(
    model,
    *,
    action: str,
    handles: list[str] | None,
    object_types: list[str] | None,
    source_handle: str | None = None,
    target_handle: str | None = None,
) -> dict[str, Any]:
    if action not in {"duplicate", "delete", "purge", "consolidate"}:
        raise ValueError("Object action must be duplicate, delete, purge or consolidate")
    handles = [] if handles is None else handles
    object_types = [] if object_types is None else object_types
    if not isinstance(handles, list) or not all(isinstance(item, str) for item in handles):
        raise ValueError("handles must be an array of object handles")
    if not isinstance(object_types, list) or not all(
        isinstance(item, str) for item in object_types
    ):
        raise ValueError("object_types must be an array of object types")
    if action == "consolidate":
        if handles or object_types:
            raise ValueError("Consolidate uses source_handle and target_handle only")
        if not isinstance(source_handle, str) or not isinstance(target_handle, str):
            raise ValueError("Consolidate requires source_handle and target_handle")
        return _consolidate_materials(
            model, source_handle=source_handle, target_handle=target_handle
        )
    if source_handle is not None or target_handle is not None:
        raise ValueError("source_handle and target_handle are supported only for consolidate")
    if action == "duplicate":
        if len(handles) != 1 or object_types:
            raise ValueError("Duplicate requires exactly one handle and no object_types")
        source = _find_object(model, handles[0])
        created, detached = _duplicate_object(model, source)
        return {"action": action, "created": created, "detached_fields": detached}
    if action == "delete":
        if not handles or len(handles) > 100 or object_types:
            raise ValueError("Delete requires 1–100 handles and no object_types")
        if len(set(handles)) != len(handles):
            raise ValueError("Delete handles must be unique")
        candidates = [_find_object(model, handle) for handle in handles]
        unsupported = sorted({
            obj.iddObject().name().removeprefix("OS:") for obj in candidates
        } - set(_copyable_object_types()))
        if unsupported:
            raise ValueError(
                "Delete is unsupported for object types: " + ", ".join(unsupported)
            )
    else:
        if handles or not object_types:
            raise ValueError("Purge requires object_types and no handles")
        if len(set(object_types)) != len(object_types):
            raise ValueError("Purge object_types must be unique")
        unsupported = set(object_types) - _SAFE_OBJECT_ACTION_TYPES
        if unsupported:
            raise ValueError(
                "Purge is unsupported for object types: "
                + ", ".join(sorted(unsupported))
            )
        candidates = [
            obj
            for obj in model.objects()
            if obj.iddObject().name().removeprefix("OS:") in object_types
        ]

    model_objects = model.objects()
    owned = {str(obj.handle()): _owned_descendants(obj) for obj in candidates}
    # Ruleset rules, for example, point back at their ruleset; that is ownership, not use.
    users = {
        str(obj.handle()): [
            item for item in _objects_referencing(model_objects, str(obj.handle()))
            if item["handle"] not in owned[str(obj.handle())]
        ]
        for obj in candidates
    }
    referenced = {handle for handle, items in users.items() if items}
    if action == "delete" and referenced:
        names = sorted({
            f"{item['type']}: {item['name']}"
            for handle in referenced
            for item in users[handle]
        })
        raise ValueError(
            "A selected object is in use and cannot be deleted. Used by "
            + "; ".join(names[:5]) + ("…" if len(names) > 5 else "")
        )
    candidates = [
        obj for obj in candidates if str(obj.handle()) not in referenced
    ]
    to_remove = {str(obj.handle()): obj for obj in candidates}
    for obj in candidates:
        to_remove.update(owned[str(obj.handle())])
    removed = sorted(
        (_object_descriptor(obj) for obj in to_remove.values()),
        key=lambda item: item["handle"],
    )
    removed_handles = [item["handle"] for item in removed]
    if action == "purge" and not removed_handles:
        # A zero-effect preview is useful to the browser, but cannot be confirmed.
        return {
            "action": action,
            "removed": [],
            "removed_handles": [],
        }

    before_handles = {str(obj.handle()) for obj in model_objects}
    before_signatures = _model_object_signatures(model)
    for obj in candidates:
        model_object = obj.to_ModelObject()
        if model_object.is_initialized():
            model_object.get().remove()
        elif not model.removeObject(obj.handle()):
            raise ValueError(f"OpenStudio could not remove {obj.iddObject().name()}")
    after_handles = {str(obj.handle()) for obj in model.objects()}
    actually_removed = sorted(before_handles - after_handles)
    if actually_removed != removed_handles:
        raise ValueError("OpenStudio would remove additional or unexpected objects")
    after_signatures = _model_object_signatures(model)
    if any(
        before_signatures[handle] != after_signatures[handle]
        for handle in after_handles
    ):
        raise ValueError("Object removal would change other model objects")
    return {
        "action": action,
        "removed": removed,
        "removed_handles": removed_handles,
    }


def _apply_safe_object_action(
    model,
    *,
    action: str,
    handles: list[str] | None,
    object_types: list[str] | None,
    expected_removed_handles: list[str] | None,
    expected_created: list[dict[str, str]] | None,
    source_handle: str | None = None,
    target_handle: str | None = None,
    expected_rewired: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    result = _preview_safe_object_action(
        model,
        action=action,
        handles=handles,
        object_types=object_types,
        source_handle=source_handle,
        target_handle=target_handle,
    )
    if action == "duplicate":
        actual_created = [
            {"type": item["type"], "name": item["name"]}
            for item in result["created"]
        ]
        if actual_created != expected_created:
            raise ValueError("OpenStudio duplicates do not match the confirmed preview")
        return {
            **result,
            "target": ", ".join(sorted({item["type"] for item in result["created"]})),
            "value": {"created": result["created"]},
        }
    if action == "consolidate":
        if (
            result["removed_handles"] != expected_removed_handles
            or _rewire_contract(result["rewired"]) != expected_rewired
        ):
            raise ValueError("OpenStudio consolidation does not match the confirmed preview")
        return {
            **result,
            "inputs": {
                "source_handle": source_handle,
                "target_handle": target_handle,
                "expected_removed_handles": expected_removed_handles,
                "expected_rewired": expected_rewired,
            },
            "value": {
                "removed_handles": expected_removed_handles,
                "rewired": expected_rewired,
            },
        }
    if result["removed_handles"] != expected_removed_handles:
        raise ValueError("OpenStudio removals do not match the confirmed preview")
    return {
        **result,
        "target": ", ".join(sorted({item["type"] for item in result["removed"]})),
        "inputs": {
            "action": action,
            "expected_removed_handles": expected_removed_handles,
        },
        "value": {"removed_handles": expected_removed_handles},
    }


def _add_extensible_group(model, command: dict) -> dict:
    _require_keys(command, {"type", "handle", "values"}, {"type", "handle", "values"})
    obj = _find_object(model, command.get("handle"))
    idd = obj.iddObject()
    kind = idd.name().removeprefix("OS:")
    schema = get_object_type(kind)
    _require_writable(schema)
    group_schema = schema["extensible_group"]
    if not group_schema:
        raise ValueError(f"{kind} has no extensible fields")
    supplied = command.get("values", {})
    if not isinstance(supplied, dict):
        raise ValueError("values must be an object keyed by extensible field ID")
    allowed_ids = {item["id"] for item in group_schema}
    if set(supplied) - allowed_ids:
        raise ValueError("values contains a field ID outside the extensible group")
    values = []
    for item in group_schema:
        raw = supplied.get(item["id"])
        normalized = _normalized_value(item, raw)
        if item["type"] == "objectlist" and normalized:
            normalized = _reference_name(model, normalized, item)
        values.append(normalized)
    group = obj.pushExtensibleGroup(values)
    if group.empty():
        raise ValueError(f"OpenStudio could not add a {kind} group")
    group_index = len(obj.extensibleGroups()) - 1
    return {
        "target": f"{kind}:{_object_name(obj, idd) or str(obj.handle())}",
        "inputs": {"group_index": group_index},
        "value": {item["id"]: supplied.get(item["id"]) for item in group_schema},
    }


def _remove_extensible_group(model, command: dict) -> dict:
    _require_keys(command, {"type", "handle", "group_index"}, {"type", "handle", "group_index"})
    obj = _find_object(model, command.get("handle"))
    idd = obj.iddObject()
    kind = idd.name().removeprefix("OS:")
    schema = get_object_type(kind)
    _require_writable(schema)
    if not schema["extensible_group"]:
        raise ValueError(f"{kind} has no extensible fields")
    group_index = command.get("group_index")
    count = len(obj.extensibleGroups())
    if (
        isinstance(group_index, bool)
        or not isinstance(group_index, int)
        or not 0 <= group_index < count
    ):
        raise ValueError("group_index is outside the current extensible groups")
    if count <= schema["minimum_extensible_groups"]:
        raise ValueError(f"{kind} requires at least {schema['minimum_extensible_groups']} groups")
    obj.eraseExtensibleGroup(group_index)
    return {
        "target": f"{kind}:{_object_name(obj, idd) or str(obj.handle())}",
        "inputs": {"group_index": group_index},
        "value": "removed",
    }


def _set_construction_layers(model, command: dict) -> dict:
    _require_keys(
        command,
        {"type", "handle", "layer_handles"},
        {"type", "handle", "layer_handles"},
    )
    obj = _find_object(model, command["handle"])
    idd = obj.iddObject()
    kind = idd.name().removeprefix("OS:")
    if kind not in {"Construction", "Construction:InternalSource"}:
        raise ValueError("handle must identify a layered construction")

    layer_handles = command["layer_handles"]
    if not isinstance(layer_handles, list):
        raise ValueError("layer_handles must be an array")

    construction_optional = (
        obj.to_Construction()
        if kind == "Construction"
        else obj.to_ConstructionWithInternalSource()
    )
    if not construction_optional.is_initialized():
        raise ValueError("OpenStudio could not access the layered construction")
    construction = construction_optional.get()
    layers = []
    for handle in layer_handles:
        material_object = _find_object(model, handle)
        if "MaterialNames" not in material_object.iddObject().references():
            raise ValueError("Every construction layer must reference a material")
        material_optional = material_object.to_Material()
        if not material_optional.is_initialized():
            raise ValueError("Every construction layer must be a compatible material")
        layers.append(material_optional.get())

    if not construction.setLayers(layers):
        raise ValueError("OpenStudio rejected an incompatible construction layer stack")
    return {
        "target": f"{kind}:{_object_name(obj, idd) or str(obj.handle())}",
        "inputs": {"layer_handles": layer_handles},
        "value": layer_handles,
    }


def _schedule_day(model, handle: Any):
    obj = _find_object(model, handle)
    if obj.iddObject().name() != "OS:Schedule:Day":
        raise ValueError("Schedule profile commands require an OS:Schedule:Day object")
    schedule_day = obj.to_ScheduleDay()
    if not schedule_day.is_initialized():
        raise ValueError("Could not cast the selected object to ScheduleDay")
    return schedule_day.get()


def _schedule_day_fields() -> tuple[dict, dict, dict]:
    fields = get_object_type("Schedule:Day")["extensible_group"]
    by_name = {field["name"]: field for field in fields}
    try:
        return by_name["Hour"], by_name["Minute"], by_name["Value Until Time"]
    except KeyError as exc:
        raise RuntimeError(f"Schedule:Day catalog is missing the {exc.args[0]} field") from exc


def _schedule_day_time(hour_field: dict, minute_field: dict, hour: Any, minute: Any):
    import openstudio

    normalized_hour = _normalized_value(hour_field, hour)
    normalized_minute = _normalized_value(minute_field, minute)
    time = openstudio.Time(0, int(normalized_hour), int(normalized_minute))
    total_minutes = time.totalMinutes()
    if not 0 <= total_minutes <= 1440:
        raise ValueError("Schedule interval time must be within one day")
    return time


def _schedule_day_limits(model, day) -> tuple[float | None, float | None]:
    def bounds(limits) -> tuple[float | None, float | None]:
        lower_optional = limits.lowerLimitValue()
        upper_optional = limits.upperLimitValue()
        lower = lower_optional.get() if lower_optional.is_initialized() else None
        upper = upper_optional.get() if upper_optional.is_initialized() else None
        if any(value is not None and not math.isfinite(value) for value in (lower, upper)):
            raise RuntimeError("Schedule type limits contain a non-finite value")
        if lower is not None and upper is not None and lower > upper:
            raise RuntimeError("Schedule type limits have an inverted range")
        return lower, upper

    limits_optional = day.scheduleTypeLimits()
    if limits_optional.is_initialized():
        return bounds(limits_optional.get())
    else:
        day_handle = str(day.handle())
        parent_limits = []
        for ruleset in model.getScheduleRulesets():
            owns_day = str(ruleset.defaultDaySchedule().handle()) == day_handle
            if not owns_day:
                owns_day = any(
                    str(rule.daySchedule().handle()) == day_handle
                    for rule in ruleset.scheduleRules()
                )
            if owns_day:
                candidate = ruleset.scheduleTypeLimits()
                if candidate.is_initialized():
                    parent_limits.append(candidate.get())
        if not parent_limits:
            return None, None
        possible_bounds = {bounds(limit) for limit in parent_limits}
        if len(possible_bounds) != 1:
            raise ValueError("Schedule:Day is shared by incompatible schedule type limits")
        return possible_bounds.pop()


def _schedule_day_value(
    value_field: dict, value: Any, bounds: tuple[float | None, float | None]
) -> float:
    result = float(_normalized_value(value_field, value))
    lower, upper = bounds
    if lower is not None and result < lower:
        raise ValueError(f"Schedule value must be at least {lower:g}")
    if upper is not None and result > upper:
        raise ValueError(f"Schedule value must be at most {upper:g}")
    return result


def _schedule_day_group_index(command: dict, count: int) -> int:
    index = command.get("group_index")
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < count:
        raise ValueError("group_index is outside the current Schedule:Day intervals")
    return index


def _add_schedule_day_value(model, command: dict) -> dict:
    _require_keys(
        command,
        {"type", "handle", "hour", "minute", "value"},
        {"type", "handle", "hour", "minute", "value"},
    )
    hour_field, minute_field, value_field = _schedule_day_fields()
    time = _schedule_day_time(
        hour_field, minute_field, command["hour"], command["minute"]
    )
    day = _schedule_day(model, command["handle"])
    value = _schedule_day_value(
        value_field, command["value"], _schedule_day_limits(model, day)
    )
    if any(existing.totalMinutes() == time.totalMinutes() for existing in day.times()):
        raise ValueError("A Schedule:Day interval already exists at that time")
    if not day.addValue(time, value):
        raise ValueError("OpenStudio could not add the Schedule:Day interval")
    return {
        "target": f"Schedule:Day:{day.nameString()}",
        "inputs": {
            "hour": command["hour"],
            "minute": command["minute"],
        },
        "value": value,
    }


def _update_schedule_day_value(model, command: dict) -> dict:
    _require_keys(
        command,
        {"type", "handle", "group_index", "hour", "minute", "value"},
        {"type", "handle", "group_index", "hour", "minute", "value"},
    )
    day = _schedule_day(model, command["handle"])
    times = day.times()
    values = day.values()
    index = _schedule_day_group_index(command, len(times))
    if len(times) != len(values):
        raise RuntimeError("Schedule:Day returned mismatched time and value counts")
    hour_field, minute_field, value_field = _schedule_day_fields()
    new_time = _schedule_day_time(
        hour_field, minute_field, command["hour"], command["minute"]
    )
    new_value = _schedule_day_value(
        value_field, command["value"], _schedule_day_limits(model, day)
    )
    new_minutes = new_time.totalMinutes()
    if any(
        other_index != index and existing.totalMinutes() == new_minutes
        for other_index, existing in enumerate(times)
    ):
        raise ValueError("A Schedule:Day interval already exists at that time")

    old_time = times[index]
    old_value = values[index]
    if old_time.totalMinutes() == new_minutes:
        if not day.addValue(new_time, new_value):
            raise ValueError("OpenStudio could not update the Schedule:Day interval")
    else:
        removed = day.removeValue(old_time)
        if not removed.is_initialized():
            raise ValueError("OpenStudio could not locate the Schedule:Day interval")
        if not day.addValue(new_time, new_value):
            if not day.addValue(old_time, old_value):
                raise RuntimeError("Could not restore a Schedule:Day interval after update failure")
            raise ValueError("OpenStudio could not move the Schedule:Day interval")
    return {
        "target": f"Schedule:Day:{day.nameString()}",
        "inputs": {
            "group_index": index,
            "hour": command["hour"],
            "minute": command["minute"],
        },
        "value": new_value,
    }


def _remove_schedule_day_value(model, command: dict) -> dict:
    _require_keys(
        command,
        {"type", "handle", "group_index"},
        {"type", "handle", "group_index"},
    )
    day = _schedule_day(model, command["handle"])
    times = day.times()
    index = _schedule_day_group_index(command, len(times))
    removed = day.removeValue(times[index])
    if not removed.is_initialized():
        raise ValueError("OpenStudio could not remove the Schedule:Day interval")
    return {
        "target": f"Schedule:Day:{day.nameString()}",
        "inputs": {"group_index": index},
        "value": "removed",
    }


def _require_keys(command: dict, allowed: set[str], required: set[str]) -> None:
    unknown = command.keys() - allowed
    missing = required - command.keys()
    if unknown:
        raise ValueError(f"Command contains unsupported keys: {', '.join(sorted(unknown))}")
    if missing:
        raise ValueError(f"Command is missing keys: {', '.join(sorted(missing))}")


def _site_values(model) -> dict[str, Any]:
    site = model.getSite()
    return {
        "name": site.nameString(),
        "latitude": site.latitude(),
        "longitude": site.longitude(),
        "time_zone": site.timeZone(),
        "elevation": site.elevation(),
    }


def _normalize_site_values(values: dict[str, Any]) -> dict[str, Any]:
    fields = {"name", "latitude", "longitude", "time_zone", "elevation"}
    if not isinstance(values, dict) or set(values) != fields:
        raise ValueError("Site updates require name, latitude, longitude, time_zone, and elevation")
    name = values["name"]
    if not isinstance(name, str) or not name.strip() or len(name) > 2000:
        raise ValueError("Site location name must contain 1 to 2000 characters")

    normalized: dict[str, Any] = {"name": name.strip()}
    limits = {
        "latitude": (-90, 90),
        "longitude": (-180, 180),
        "time_zone": (-12, 14),
        "elevation": (-1000, 10000),
    }
    for key, (minimum, maximum) in limits.items():
        value = values[key]
        if isinstance(value, bool):
            raise ValueError(f"Site {key.replace('_', ' ')} must be a finite number")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Site {key.replace('_', ' ')} must be a finite number") from exc
        if not math.isfinite(number) or not minimum <= number <= maximum:
            raise ValueError(
                f"Site {key.replace('_', ' ')} must be between {minimum} and {maximum}"
            )
        normalized[key] = number
    return normalized
