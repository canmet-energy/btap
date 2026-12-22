"""Application-layer bridge from the generic UI to native BTAP simulation."""

from __future__ import annotations

import tempfile
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from btap.simulation import run as run_simulation
from btap.ui.models import _validated_simulation_settings, update_simulation_settings

MAX_ACTIVE_SIMULATIONS = 2
MAX_RETAINED_SIMULATIONS = 16
_ACTIVE_STATUSES = {"queued", "running", "cancelling"}
_TERMINAL_STATUSES = {"succeeded", "failed", "cancelled"}


@dataclass
class _SimulationJob:
    id: str
    session_id: str
    owner: str | None
    source_revision: int
    snapshot: bytes
    settings: dict[str, int] | None
    status: str = "queued"
    progress: int = 0
    message: str | None = "Simulation queued."
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    cancel_requested: bool = False
    future: Future | None = None


class SimulationJobs:
    """Run isolated native simulations in a bounded, process-local queue.

    The runner is injectable so queue and lifecycle tests never start an
    EnergyPlus process. Cancellation is cooperative while a runner call is
    active; a cancellation request always wins over a subsequently returned
    result.
    """

    def __init__(self, sessions, *, runner=None):
        self.sessions = sessions
        self._runner = runner or run_simulation
        self._lock = threading.RLock()
        self._jobs: dict[str, _SimulationJob] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="btap-ui-simulation"
        )
        self._closed = False

    def submit(self, model_id: str, payload: dict, owner: str | None) -> dict:
        if not isinstance(payload, dict) or set(payload) - {"model_id", "settings"}:
            raise ValueError("Simulation request supports only model_id and settings")
        if payload.get("model_id") != model_id:
            raise ValueError("model_id is required and must identify the requested session")
        self.sessions.require_owner(model_id, owner)
        settings = payload.get("settings")
        if settings is not None:
            settings = _validated_simulation_settings(settings)
        snapshot, revision = self.sessions.snapshot(model_id)

        with self._lock:
            if self._closed:
                raise ValueError("Simulation service is shutting down")
            active = sum(job.status in _ACTIVE_STATUSES for job in self._jobs.values())
            if active >= MAX_ACTIVE_SIMULATIONS:
                raise ValueError("Simulation queue is full; wait for an active job")
            self._prune_jobs()
            job = _SimulationJob(
                id=str(uuid.uuid4()),
                session_id=model_id,
                owner=owner,
                source_revision=revision,
                snapshot=snapshot,
                settings=settings,
            )
            self._jobs[job.id] = job
            job.future = self._executor.submit(self._run_job, job)
            return self._public_job(job)

    def get_job(self, job_id: str, owner: str | None) -> dict:
        with self._lock:
            job = self._authorized_job(job_id, owner)
            return self._public_job(job)

    def cancel(self, job_id: str, owner: str | None) -> dict:
        with self._lock:
            job = self._authorized_job(job_id, owner)
            if job.status in _TERMINAL_STATUSES:
                return self._public_job(job)
            if job.status == "queued" and job.future is not None and job.future.cancel():
                self._finish_cancelled(job)
            else:
                job.cancel_requested = True
                job.status = "cancelling"
                job.message = "Cancellation requested."
            return self._public_job(job)

    def remove_session(self, session_id: str) -> None:
        with self._lock:
            jobs = [
                job for job in self._jobs.values()
                if job.session_id == session_id and job.status in _ACTIVE_STATUSES
            ]
            for job in jobs:
                if job.status == "queued" and job.future is not None and job.future.cancel():
                    self._finish_cancelled(job)
                else:
                    job.cancel_requested = True
                    job.status = "cancelling"
                    job.message = "Model session was deleted; cancellation requested."

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active = [job for job in self._jobs.values() if job.status in _ACTIVE_STATUSES]
            for job in active:
                if job.status == "queued" and job.future is not None and job.future.cancel():
                    self._finish_cancelled(job)
                else:
                    job.cancel_requested = True
                    job.status = "cancelling"
                    job.message = "Server is shutting down; cancellation requested."
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _authorized_job(self, job_id: str, owner: str | None) -> _SimulationJob:
        job = self._jobs.get(job_id)
        if job is None or job.owner != owner:
            raise ValueError("Simulation job does not exist")
        self.sessions.require_owner(job.session_id, owner)
        return job

    def _run_job(self, job: _SimulationJob) -> None:
        with self._lock:
            if job.cancel_requested or job.status == "cancelled":
                self._finish_cancelled(job)
                return
            job.status = "running"
            job.progress = 10
            job.message = "Simulation is running."

        try:
            model = self.sessions._load(job.snapshot)
            run_period = None
            if job.settings is not None:
                update_simulation_settings(model, job.settings)
                run_period = {
                    "begin_month": job.settings["start_month"],
                    "begin_day": job.settings["start_day"],
                    "end_month": job.settings["end_month"],
                    "end_day": job.settings["end_day"],
                }
            with tempfile.TemporaryDirectory(prefix="btap-ui-simulation-") as directory:
                result = self._runner(
                    model,
                    run_dir=Path(directory) / "run",
                    run_period=run_period,
                )
                if result.clean is not True:
                    raise RuntimeError("EnergyPlus did not complete a clean simulation")
            with self._lock:
                if job.cancel_requested:
                    self._finish_cancelled(job)
                else:
                    job.status = "succeeded"
                    job.progress = 100
                    job.message = "Simulation completed."
                    job.snapshot = b""
        except Exception as exc:
            with self._lock:
                if job.cancel_requested:
                    self._finish_cancelled(job)
                else:
                    job.status = "failed"
                    job.progress = min(job.progress, 99)
                    job.message = "Simulation failed."
                    job.error = f"{type(exc).__name__}: {exc}"[:4000]
                    job.snapshot = b""

    def _prune_jobs(self) -> None:
        while len(self._jobs) >= MAX_RETAINED_SIMULATIONS:
            terminal = [
                job for job in self._jobs.values()
                if job.status in _TERMINAL_STATUSES
            ]
            if not terminal:
                raise ValueError("Simulation job history is full")
            oldest = min(terminal, key=lambda job: job.created_at)
            del self._jobs[oldest.id]

    @staticmethod
    def _finish_cancelled(job: _SimulationJob) -> None:
        job.status = "cancelled"
        job.progress = min(job.progress, 99)
        job.message = "Simulation cancelled."
        job.snapshot = b""

    @staticmethod
    def _public_job(job: _SimulationJob) -> dict:
        result = {
            "job_id": job.id,
            "status": job.status,
            "progress": job.progress,
        }
        if job.message is not None:
            result["message"] = job.message
        if job.error is not None:
            result["error"] = job.error
        return result
