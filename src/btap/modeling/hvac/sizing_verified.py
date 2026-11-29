"""Sizing-verdict helpers shared by the package and its tests."""

from __future__ import annotations


class StaleVerdictWarning(UserWarning):
    """The sizing verdict covers the right pairs but was sealed against other
    inputs (catalogue, plants or source digests moved). Defined here, in the
    package, and not in a test module: pytest-xdist rebuilds a warning's class
    in the CONTROLLER process by importing its module, and the controller
    cannot import `tests` (CI runs uninstalled with only `src` on the path),
    so a test-module warning class crashed every worker the first time the
    verdict actually went stale (#279)."""
