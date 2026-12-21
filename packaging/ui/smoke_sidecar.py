"""Smoke-test a frozen UI sidecar outside the repository checkout."""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def _read_ready_line(process: subprocess.Popen[str], timeout: float) -> str:
    lines: queue.Queue[str | None] = queue.Queue()

    def read_line() -> None:
        assert process.stdout is not None
        lines.put(process.stdout.readline())

    threading.Thread(target=read_line, daemon=True).start()
    try:
        line = lines.get(timeout=timeout)
    except queue.Empty as exc:
        raise RuntimeError(
            f"sidecar did not print its ready line within {timeout:g} seconds"
        ) from exc
    if not line:
        raise RuntimeError(f"sidecar exited before readiness (exit code {process.poll()})")
    return line


def _get(url: str, token: str | None = None) -> tuple[int, bytes]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except URLError as exc:
        raise RuntimeError(f"sidecar request failed for {url}: {exc}") from exc


def _run(executable: Path) -> None:
    sdk = subprocess.run(
        [str(executable), "--sdk-smoke"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    print(sdk.stdout.strip())

    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("BTAP_UI_")
    }
    with tempfile.TemporaryDirectory(prefix="btap-ui-sidecar-") as working_directory:
        process = subprocess.Popen(
            [str(executable), "--desktop"],
            cwd=working_directory,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        started = time.monotonic()
        try:
            ready = json.loads(_read_ready_line(process, 30))
            if ready.get("event") != "ready":
                raise RuntimeError(f"unexpected sidecar ready event: {ready!r}")
            url = ready.get("url")
            token = ready.get("token")
            if not isinstance(url, str) or not isinstance(token, str) or not token:
                raise RuntimeError("sidecar ready line omitted its URL or token")
            parsed_url = urlsplit(url)
            if (
                parsed_url.scheme != "http"
                or parsed_url.hostname != "127.0.0.1"
                or parsed_url.port != ready.get("port")
                or parsed_url.fragment != f"token={token}"
            ):
                raise RuntimeError("sidecar ready URL is not loopback-bound with its token")
            base_url = f"{parsed_url.scheme}://{parsed_url.netloc}"

            status, _ = _get(f"{base_url}/ready")
            if status != 200:
                raise RuntimeError(f"sidecar readiness endpoint returned HTTP {status}")
            status, body = _get(f"{base_url}/api/ui/translations?locale=en", token)
            if status != 200 or json.loads(body).get("locale") != "en":
                raise RuntimeError("packaged translations endpoint did not return English")
            status, page = _get(base_url)
            if status != 200 or b"BTAP" not in page:
                raise RuntimeError("packaged browser client did not load")
            print(f"sidecar API and client ready in {time.monotonic() - started:.2f}s")
        finally:
            if process.stdin is not None:
                process.stdin.close()
            try:
                return_code = process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)
                raise RuntimeError("sidecar did not exit after its parent pipe closed")
            if return_code != 0:
                error = process.stderr.read() if process.stderr is not None else ""
                raise RuntimeError(f"sidecar exited with {return_code}: {error}")
        print("sidecar shut down cleanly")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", type=Path, required=True)
    args = parser.parse_args()
    executable = args.executable.resolve()
    if not executable.is_file():
        parser.error(f"sidecar executable not found: {executable}")
    _run(executable)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
