"""PyInstaller entry point for the Windows UI sidecar spike."""

from __future__ import annotations

import sys


def main() -> int:
    if sys.argv[1:] == ["--sdk-smoke"]:
        import openstudio

        model = openstudio.model.Model()
        print(f"OpenStudio SDK loaded; model has {len(model.objects())} objects")
        return 0

    from btap.ui.server import main as run_server

    return run_server()


if __name__ == "__main__":
    raise SystemExit(main())
