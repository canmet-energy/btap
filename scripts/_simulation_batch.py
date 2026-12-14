"""Backend selection and engine attestation for repository simulation batches."""

import json
import os
import re

BATCH_BACKENDS = ("auto", "local", "remote")
SWEEP_BACKENDS = ("local", "remote")
SWEEP_WORKERS = 4
HBIX_CONFIG = ("HBIX_SIM_ENDPOINT", "HBIX_API_KEY")
FREEZE_BACKEND_HELP = (
    "auto uses HBIX when HBIX_SIM_ENDPOINT and HBIX_API_KEY are exported")
SWEEP_BACKEND_HELP = (
    "local runs serially; remote submits to HBIX with bounded concurrency")


def select_backend(requested):
    if requested not in BATCH_BACKENDS:
        raise ValueError(
            f"{requested!r} is not a batch backend; use auto, local, or remote")
    if requested == "local":
        return "local"
    configured = all(os.environ.get(key, "").strip() for key in HBIX_CONFIG)
    if requested == "remote" and not configured:
        raise ValueError("remote requires exported HBIX_SIM_ENDPOINT and HBIX_API_KEY")
    return "remote" if configured else "local"


def read_engine_records(path, expected_engine, label):
    try:
        submissions = [json.loads(line) for line in
                       path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError) as error:
        raise ValueError(f"{label}: missing or unreadable HBIX provenance") from error
    return engine_records(submissions, expected_engine, label)


def engine_records(submissions, expected_engine, label, *, required=True):
    """Validate HBIX's per-attempt provenance; never infer missing identity."""
    records = []
    for submission in submissions:
        attempts = submission.get("engine_provenance") if isinstance(submission, dict) else None
        if not isinstance(attempts, list) or not attempts:
            if required:
                raise ValueError(f"{label}: HBIX returned no engine_provenance")
            continue
        host = submission.get("endpoint_host")
        if not isinstance(host, str) or not host:
            if required:
                raise ValueError(f"{label}: remote endpoint host is missing")
            continue
        for attempt in attempts:
            if not isinstance(attempt, dict):
                if required:
                    raise ValueError(f"{label}: malformed HBIX engine provenance")
                continue
            version = attempt.get("energyplus_version")
            if isinstance(version, str):
                version = version.removeprefix("EnergyPlus, Version ").strip()
            digest = attempt.get("container_image_digest")
            platform_name = attempt.get("platform")
            architecture = attempt.get("architecture")
            attempt_id = attempt.get("attempt")
            if (not submission.get("job_id")
                    or not attempt.get("phase_id")
                    or type(attempt_id) is not int
                    or not attempt.get("batch_job_id")
                    or version != expected_engine
                    or not isinstance(digest, str)
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                    or not isinstance(platform_name, str) or not platform_name
                    or not isinstance(architecture, str) or not architecture):
                if required:
                    raise ValueError(
                        f"{label}: incomplete or mismatched HBIX "
                        f"engine provenance (expected {expected_engine!r}, "
                        f"got {version!r}, digest {digest!r})")
                continue
            records.append({
                "endpoint_host": host,
                "job_id": submission["job_id"],
                "phase_id": attempt["phase_id"],
                "attempt": attempt_id,
                "batch_job_id": attempt["batch_job_id"],
                "energyplus": version,
                "container_digest": digest,
                "platform": platform_name,
                "architecture": architecture,
            })
    if required and not records:
        raise ValueError(
            f"{label}: expected a remote EnergyPlus run but received "
            "no attested engine provenance")
    return records
