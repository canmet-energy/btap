"""Application-layer bridge from the generic UI to BTAP compliance."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from btap._compat import opt
from btap.codes import code_ids
from btap.codes.compliance import PreflightError, performance_compliance
from btap.ui.catalog import get_object_type

MAX_EPW_BYTES = 16 * 1024 * 1024
MAX_DDY_BYTES = 8 * 1024 * 1024
MAX_JOB_RESULT_BYTES = 8 * 1024 * 1024
MAX_ACTIVE_JOBS = 2
MAX_RETAINED_JOBS = 8
MAX_WEATHER_SESSIONS = 8
_TERMINAL_STATES = {"completed", "preflight_refused", "failed", "cancelled"}


@dataclass
class _ComplianceJob:
    id: str
    session_id: str
    source_revision: int
    options: dict[str, Any]
    snapshot: bytes
    weather: dict[str, bytes]
    request_key: str
    state: str = "queued"
    created_at: float = field(default_factory=time.time)
    error: str | None = None
    report: dict | None = None
    summary: dict | None = None
    audit_entries: list[dict] | None = None
    exit_code: int | None = None
    cancel_requested: bool = False
    process: subprocess.Popen | None = None
    future: Future | None = None


class ComplianceJobs:
    """Run preflight diagnostics and queue isolated ``btap-compliance`` jobs.

    The CLI subprocess owns compliance execution. Its Local EnergyPlus backend
    acquires the machine-wide engine slot and passes that lock to EnergyPlus.
    """

    def __init__(self, sessions, *, popen_factory=None):
        self.sessions = sessions
        self._popen_factory = popen_factory or subprocess.Popen
        self._lock = threading.RLock()
        self._weather: dict[str, dict[str, bytes]] = {}
        self._preflight_passed: dict[str, str] = {}
        self._jobs: dict[str, _ComplianceJob] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="btap-ui-compliance"
        )
        self._closed = False

    def upload_weather(self, session_id: str, kind: str, content: bytes) -> dict:
        if kind not in {"epw", "ddy"}:
            raise ValueError("Weather type must be epw or ddy")
        if not isinstance(content, bytes) or not content:
            raise ValueError(f"{kind.upper()} upload must not be empty")
        limit = MAX_EPW_BYTES if kind == "epw" else MAX_DDY_BYTES
        if len(content) > limit:
            raise ValueError(f"{kind.upper()} upload exceeds the {limit}-byte limit")
        if b"\x00" in content[:4096]:
            raise ValueError(f"{kind.upper()} upload is not a text weather file")
        if kind == "epw":
            first_line = content.splitlines()[0].decode("ascii", "replace")
            fields = [field.strip() for field in first_line.split(",")]
            if len(fields) < 10 or fields[0].upper() != "LOCATION":
                raise ValueError("EPW file must start with a LOCATION record")
            try:
                latitude, longitude, time_zone, elevation = map(float, fields[6:10])
            except ValueError as exc:
                raise ValueError("EPW LOCATION record has invalid site coordinates") from exc
            if not all(map(math.isfinite, (latitude, longitude, time_zone, elevation))):
                raise ValueError("EPW LOCATION record has invalid site coordinates")
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise ValueError("EPW LOCATION record has invalid latitude or longitude")
            if not -12 <= time_zone <= 14:
                raise ValueError("EPW LOCATION record has an invalid time zone")
        else:
            text = content.decode("utf-8-sig", "replace")
            records = [
                line.split("!", 1)[0].strip()
                for line in text.splitlines()
                if line.strip() and not line.lstrip().startswith("!")
            ]
            record_text = "\n".join(records)
            match = re.search(
                r"(?im)^\s*(?:SizingPeriod:DesignDay|DESIGNDAY)\s*,([\s\S]*?);",
                record_text,
            )
            if match is None or not match.group(1).strip():
                raise ValueError(
                    "DDY file must contain a complete design-day record"
                )
        self.sessions.get(session_id)
        with self._lock:
            if session_id not in self._weather and len(self._weather) >= MAX_WEATHER_SESSIONS:
                oldest_session = next(iter(self._weather))
                del self._weather[oldest_session]
                self._preflight_passed.pop(oldest_session, None)
            self._weather.setdefault(session_id, {})[kind] = bytes(content)
            self._preflight_passed.pop(session_id, None)
        return {"type": kind, "bytes": len(content), "ready": self._weather_ready(session_id)}

    def weather_status(self, session_id: str) -> dict:
        self.sessions.get(session_id)
        with self._lock:
            return {"ready": self._weather_ready(session_id)}

    def preflight(self, session_id: str, payload: dict) -> dict:
        options = self._options(payload)
        snapshot, revision = self.sessions.snapshot(session_id)
        weather = self._weather_snapshot(session_id)
        request_key = self._request_key(snapshot, revision, weather, options)
        with tempfile.TemporaryDirectory(prefix="btap-ui-preflight-") as directory:
            root = Path(directory)
            epw, ddy = self._write_weather(root, weather)
            run_dir = root / "run"
            model = self.sessions._load(snapshot)
            from btap.simulation.runner import attach_weather

            attach_weather(model, epw=epw, ddy=ddy)
            try:
                result = performance_compliance(
                    model,
                    code=options["code"],
                    building=options.get("building"),
                    run_dir=str(run_dir),
                    simulate="none",
                    report_html=False,
                )
            except PreflightError as exc:
                with self._lock:
                    self._preflight_passed.pop(session_id, None)
                audit = self._read_audit(run_dir)
                return {
                    "status": "refused",
                    "passed": False,
                    "source_revision": revision,
                    "message": str(exc),
                    "issues": self._preflight_issues(model, str(exc), audit),
                    "audit_entries": self._link_audit(model, audit),
                }

            audit = list(result.audit.entries) if result.audit is not None else []
            with self._lock:
                self._preflight_passed[session_id] = request_key
            return {
                "status": "passed",
                "passed": True,
                "source_revision": revision,
                "message": "Input gates passed. No sizing or annual simulation was run.",
                "issues": [],
                "warnings": list(result.report.get("warnings", [])),
                "audit_entries": self._link_audit(model, audit),
            }

    def submit(self, session_id: str, payload: dict) -> dict:
        options = self._options(payload)
        snapshot, revision = self.sessions.snapshot(session_id)
        weather = self._weather_snapshot(session_id)
        request_key = self._request_key(snapshot, revision, weather, options)

        with self._lock:
            if self._closed:
                raise ValueError("Compliance job service is shutting down")
            if self._preflight_passed.get(session_id) != request_key:
                raise ValueError(
                    "Run and pass preflight for this model revision and compliance options first"
                )
            for existing in self._jobs.values():
                if (
                    existing.session_id == session_id
                    and existing.request_key == request_key
                    and existing.state in {"queued", "running"}
                ):
                    return self._public_job(existing, deduplicated=True)
            if sum(job.state in {"queued", "running"} for job in self._jobs.values()) >= MAX_ACTIVE_JOBS:
                raise ValueError("Compliance job queue is full; wait for an active job")
            self._prune_jobs()
            job = _ComplianceJob(
                id=str(uuid.uuid4()),
                session_id=session_id,
                source_revision=revision,
                options=options,
                snapshot=snapshot,
                weather=weather,
                request_key=request_key,
            )
            self._jobs[job.id] = job
            job.future = self._executor.submit(self._run_job, job)
            return self._public_job(job)

    def get_job(self, session_id: str, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.session_id != session_id:
                raise ValueError("Compliance job does not exist in this session")
            return self._public_job(job)

    def cancel(self, session_id: str, job_id: str) -> dict:
        process = None
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.session_id != session_id:
                raise ValueError("Compliance job does not exist in this session")
            if job.state in _TERMINAL_STATES:
                return self._public_job(job)
            if job.state == "queued" and job.future is not None and job.future.cancel():
                job.state = "cancelled"
                job.snapshot = b""
                job.weather = {}
                return self._public_job(job)
            job.cancel_requested = True
            process = job.process
            if process is None:
                return self._public_job(job)
        self._terminate_process(process)
        return self.get_job(session_id, job_id)

    def remove_session(self, session_id: str) -> None:
        with self._lock:
            self._weather.pop(session_id, None)
            self._preflight_passed.pop(session_id, None)
            job_ids = [
                job.id for job in self._jobs.values()
                if job.session_id == session_id and job.state not in _TERMINAL_STATES
            ]
        for job_id in job_ids:
            self.cancel(session_id, job_id)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active = [
                (job.session_id, job.id) for job in self._jobs.values()
                if job.state not in _TERMINAL_STATES
            ]
        for session_id, job_id in active:
            self.cancel(session_id, job_id)
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _run_job(self, job: _ComplianceJob) -> None:
        with self._lock:
            if job.state == "cancelled":
                return
            if job.cancel_requested:
                job.state = "cancelled"
                job.snapshot = b""
                job.weather = {}
                return
            job.state = "running"

        try:
            with tempfile.TemporaryDirectory(prefix="btap-ui-compliance-") as directory:
                root = Path(directory)
                model_path = root / "input.osm"
                model_path.write_bytes(job.snapshot)
                epw, ddy = self._write_weather(root, job.weather)
                run_dir = root / "run"
                argv = [
                    sys.executable,
                    "-m",
                    "btap.codes.cli",
                    str(model_path),
                    "--epw",
                    str(epw),
                    "--ddy",
                    str(ddy),
                    "--code",
                    job.options["code"],
                    "--simulate",
                    "annual",
                    "--out",
                    str(run_dir),
                    "--quiet",
                    "--json",
                    "--no-report",
                ]
                if "storeys" in job.options:
                    argv.extend(["--storeys", str(job.options["storeys"])])
                process = self._popen_factory(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    cwd=os.getcwd(),
                    start_new_session=os.name != "nt",
                )
                with self._lock:
                    job.process = process
                    cancelled = job.cancel_requested
                if cancelled:
                    self._terminate_process(process)
                stdout, stderr = process.communicate()
                with self._lock:
                    job.process = None
                    cancelled = job.cancel_requested
                if cancelled:
                    self._finish_cancelled(job)
                    return

                if process.returncode not in {0, 1, 3, 6}:
                    message = stderr.strip() or f"btap-compliance exited with status {process.returncode}"
                    self._finish_failed(
                        job, message[:4000], exit_code=process.returncode
                    )
                    return

                report, audit = self._read_run_outputs(run_dir)
                summary = None
                if stdout.strip():
                    try:
                        summary = json.loads(stdout)
                    except json.JSONDecodeError:
                        summary = None
                size = len(json.dumps(report).encode()) + len(json.dumps(audit).encode())
                if size > MAX_JOB_RESULT_BYTES:
                    raise RuntimeError(
                        f"Compliance report and audit exceed the {MAX_JOB_RESULT_BYTES}-byte result limit"
                    )
                loaded_model = self.sessions._load(job.snapshot)
                linked_audit = self._link_audit(loaded_model, audit)
                with self._lock:
                    job.report = report
                    job.summary = summary
                    job.audit_entries = linked_audit
                    job.exit_code = process.returncode
                    job.state = "preflight_refused" if process.returncode == 3 else "completed"
                    job.snapshot = b""
                    job.weather = {}
        except Exception as exc:
            self._finish_failed(job, f"{type(exc).__name__}: {exc}"[:4000])

    def _options(self, payload: dict) -> dict:
        if not isinstance(payload, dict) or payload.keys() - {"code", "storeys"}:
            raise ValueError("Compliance options support only code and storeys")
        code = payload.get("code", "necb2020")
        if code not in code_ids():
            raise ValueError(f"Unknown code id: {code}")
        options: dict[str, Any] = {"code": code}
        if "storeys" in payload and payload["storeys"] is not None:
            storeys = payload["storeys"]
            if isinstance(storeys, bool) or not isinstance(storeys, int) or storeys < 1:
                raise ValueError("storeys must be a positive integer")
            options["storeys"] = storeys
            options["building"] = {"storeys": storeys}
        return options

    @staticmethod
    def _request_key(
        snapshot: bytes,
        revision: int,
        weather: dict[str, bytes],
        options: dict[str, Any],
    ) -> str:
        key_data = json.dumps(options, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(
            snapshot
            + weather["epw"]
            + weather["ddy"]
            + key_data
            + str(revision).encode()
        ).hexdigest()

    def _weather_ready(self, session_id: str) -> bool:
        uploaded = self._weather.get(session_id, {})
        return "epw" in uploaded and "ddy" in uploaded

    def _weather_snapshot(self, session_id: str) -> dict[str, bytes]:
        with self._lock:
            uploaded = self._weather.get(session_id, {})
            if not {"epw", "ddy"}.issubset(uploaded):
                raise ValueError("Upload both an EPW weather file and a DDY design-day file")
            return {"epw": uploaded["epw"], "ddy": uploaded["ddy"]}

    @staticmethod
    def _write_weather(root: Path, weather: dict[str, bytes]) -> tuple[Path, Path]:
        epw = root / "weather.epw"
        ddy = root / "weather.ddy"
        epw.write_bytes(weather["epw"])
        ddy.write_bytes(weather["ddy"])
        return epw, ddy

    def _read_audit(self, run_dir: Path) -> list[dict]:
        path = run_dir / "audit.json"
        if not path.is_file():
            raise RuntimeError("Compliance preflight did not write its audit trail")
        audit = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(audit, list):
            raise RuntimeError("btap-compliance wrote an invalid audit trail")
        return audit

    def _read_run_outputs(self, run_dir: Path) -> tuple[dict, list[dict]]:
        report_path = run_dir / "report.json"
        audit_path = run_dir / "audit.json"
        if not report_path.is_file() or not audit_path.is_file():
            raise RuntimeError("btap-compliance did not write its report and audit files")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        if not isinstance(report, dict) or not isinstance(audit, list):
            raise RuntimeError("btap-compliance wrote invalid report or audit data")
        return report, audit

    def _preflight_issues(self, model, message: str, audit: list[dict]) -> list[dict]:
        issues = []
        if "ABOVE-GROUND STOREY COUNT" in message:
            issues.append({
                "id": "storeys",
                "title": "Above-ground storey count is required",
                "message": message,
                "fix": "Set the Building storey-count field or provide the run override.",
                "objects": [self._object_link(
                    model.getBuilding(),
                    "Building",
                    ["Standards Number of Above Ground Stories"],
                )],
            })
            return issues

        if "NO thermal zone carries a thermostat" in message:
            zones = [
                zone for zone in model.getThermalZones()
                if not zone.thermostatSetpointDualSetpoint().is_initialized()
            ]
            issues.append({
                "id": "thermostat",
                "title": "At least one thermal zone needs a thermostat",
                "message": message,
                "fix": "Attach a dual-setpoint thermostat with valid heating and cooling schedules.",
                "objects": [
                    self._object_link(zone, "ThermalZone", ["Thermostat Name"])
                    for zone in zones
                ],
            })
            return issues

        if "space type(s) do not resolve" in message:
            targets = [
                str(entry.get("target") or "")
                for entry in audit
                if "UNRESOLVABLE" in str(entry.get("action", ""))
            ]
            objects = []
            for space in model.getSpaces():
                if not space.partofTotalFloorArea() or not any(
                    space.nameString() in target for target in targets
                ):
                    continue
                objects.append(self._object_link(space, "Space", ["Space Type Name"]))
                space_type = opt(space.spaceType())
                if space_type is not None:
                    objects.append(self._object_link(
                        space_type,
                        "SpaceType",
                        ["Standards Building Type", "Standards Space Type"],
                    ))
            issues.append({
                "id": "space_type",
                "title": "A floor-area space type does not resolve",
                "message": message,
                "fix": "Assign a catalogued SpaceType or correct its NECB standards tags.",
                "objects": self._unique_objects(objects),
            })
            return issues

        ground_entry = next(
            (
                entry for entry in audit
                if (entry.get("inputs") or {}).get("reason") == "ground_input_defect"
            ),
            None,
        )
        if ground_entry is not None:
            surface_by_name = {
                surface.nameString(): surface for surface in model.getSurfaces()
            }
            objects = []
            rows = ((ground_entry.get("inputs") or {}).get("surfaces") or [])
            for row in rows:
                surface = surface_by_name.get(row.get("floor"))
                if surface is not None:
                    objects.append(self._object_link(
                        surface,
                        "Surface",
                        [
                            "Outside Boundary Condition",
                            "Outside Boundary Condition Object",
                            "Construction Name",
                            "Space Name",
                        ],
                    ))
            issues.append({
                "id": "ground_floor",
                "title": "Ground-contact floor inputs need correction",
                "message": message,
                "fix": "Review the listed surface's adjacency, parent space, geometry and construction.",
                "objects": self._unique_objects(objects),
            })
            return issues

        issues.append({
            "id": "input_model",
            "title": "The input model did not pass preflight",
            "message": message,
            "fix": "Review the cited objects and correct the input model before running compliance.",
            "objects": [],
        })
        return issues

    @staticmethod
    def _object_link(obj, object_type: str, field_names: list[str]) -> dict:
        schema = get_object_type(object_type)
        editable = {
            field["name"] for field in schema["fields"]
            if field.get("editable", True)
        }
        fields = [name for name in field_names if name in editable]
        if not fields:
            fields = [
                field["name"] for field in schema["fields"]
                if field.get("editable", True) and field["name"] == "Name"
            ]
        return {
            "object_type": object_type,
            "handle": str(obj.handle()),
            "name": obj.nameString(),
            "fields": fields,
        }

    @staticmethod
    def _unique_objects(objects: list[dict]) -> list[dict]:
        seen = set()
        unique = []
        for item in objects:
            if item["handle"] not in seen:
                seen.add(item["handle"])
                unique.append(item)
        return unique

    def _link_audit(self, model, audit: list[dict]) -> list[dict]:
        objects = {}
        catalog_types = get_object_type
        for obj in model.getModelObjects():
            idd = obj.iddObject()
            object_type = idd.name().removeprefix("OS:")
            try:
                catalog_types(object_type)
            except (KeyError, ValueError):
                continue
            name_index = idd.nameFieldIndex()
            if not name_index.is_initialized():
                continue
            name = obj.getString(name_index.get(), True, True)
            if not name.is_initialized() or not name.get().strip():
                continue
            target_key = f"{object_type}: {name.get()}"
            objects[target_key] = {
                "object_type": object_type,
                "handle": str(obj.handle()),
                "name": name.get(),
                "fields": ["Name"],
            }
        linked = []
        for entry in audit:
            row = dict(entry)
            target = row.get("target")
            if isinstance(target, str):
                row["object_links"] = [
                    {**link, "fields": ["Name"]}
                    for key, link in objects.items()
                    if key in target
                ]
            linked.append(row)
        return linked

    @staticmethod
    def _public_job(job: _ComplianceJob, *, deduplicated: bool = False) -> dict:
        result = {
            "job_id": job.id,
            "state": job.state,
            "source_revision": job.source_revision,
            "created_at": job.created_at,
            "deduplicated": deduplicated,
        }
        if job.error:
            result["error"] = job.error
        if job.exit_code is not None:
            result["exit_code"] = job.exit_code
        if job.summary is not None:
            result["summary"] = job.summary
        if job.report is not None:
            result["report"] = job.report
        if job.audit_entries is not None:
            result["audit_entries"] = job.audit_entries
        return result

    def _prune_jobs(self) -> None:
        while len(self._jobs) >= MAX_RETAINED_JOBS:
            terminal = [
                job for job in self._jobs.values()
                if job.state in _TERMINAL_STATES
            ]
            if not terminal:
                raise ValueError("Compliance job history is full")
            oldest = min(terminal, key=lambda job: job.created_at)
            del self._jobs[oldest.id]

    def _finish_cancelled(self, job: _ComplianceJob) -> None:
        with self._lock:
            job.state = "cancelled"
            job.snapshot = b""
            job.weather = {}

    def _finish_failed(
        self, job: _ComplianceJob, message: str, *, exit_code: int | None = None
    ) -> None:
        with self._lock:
            job.state = "failed"
            job.error = message
            job.exit_code = exit_code
            job.snapshot = b""
            job.weather = {}

    @staticmethod
    def _terminate_process(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        if os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            except ProcessLookupError:
                return
        else:
            process.terminate()
