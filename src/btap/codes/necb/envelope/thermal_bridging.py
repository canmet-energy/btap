"""NECB 3.1.1.7: the Table 3.2.2.x values are EFFECTIVE overall thermal
transmittance — Ut = Uo + (Σψ·L)/A + (Σχ·n)/A — so clear-field U-values alone
under-insulate relative to code intent. The Ruby module integrates the TBD gem
(rd2/tbd: linear/point thermal-bridge derating with BETBG PSI sets) to UPRATE
each opaque assembly so its DERATED effective transmittance meets the
prescriptive target.

M7 (D-79, Option A of the M6/M7 review): the engine is **py-tbd**, the
native Python port of rd2/tbd, pinned to the ``tbd-3.5.2-compat`` branch —
a revision verified against the SAME Ruby TBD 3.5.2 / OSut 0.8.2 baseline
the family's verification oracle is frozen on (main ports 3.6.0, which
PARTIALLY uprates an infeasible construction where 3.5.2 refuses — ~43%
apart on the same wall; see py-tbd's UPSTREAM.md). No Ruby subprocess
bridge: ``tbd.process(model, argh)`` mutates the same in-process SDK model
the Ruby gem's TBD.process does.

``canmet-tbd==3.5.2`` is a DEFAULT dependency of canmet-btap since D-109, so
an ordinary install brings it. (It was the optional ``[tbd]`` extra before
that, and this paragraph said for a while that it had no PyPI release — true
before R5, stale after.) It can still be absent — a ``--no-deps`` install, a
source checkout used without installing, an environment older than D-109 —
and when it is,
``apply`` takes the SAME branch the Ruby takes without the gem: returns
False with the LOUD 3.1.1.7-not-accounted warning. Never a silent
clear-field result. Logs are CALL-LOCAL: ``_process`` returns (result,
logs) from the one operation, so concurrent calls cannot interleave.
"""

from __future__ import annotations

import os
import threading

from btap._compat import ruby_round, ruby_str
from btap.audit import AuditLog
from btap.codes import resolve
from btap.codes._thermal_bridging_options import DEFAULT_PSI_SET
from btap.codes.necb.envelope import climate
from btap.codes.necb.envelope.rules import _max_u

#: The verified engine baseline (Option A): the py-tbd tbd-3.5.2-compat
#: branch. tests/necb/test_envelope_thermal_bridging.py asserts the
#: installed engine matches — a silently different engine would compare
#: different physics against the frozen goldens.
PINNED_TBD_VERSION = "3.5.2"
PINNED_TBD_UPSTREAM_SHA = "95156a922f54e45293e1896eba11bc29cd1b5c6d"

_available: bool | None = None

#: One engine operation at a time: tbd.oslg is PROCESS-GLOBAL state, so the
#: clean -> process -> logs sequence must not interleave across threads.
#: (Ruby's TBD shares the same global-log pattern; both integrations are
#: process-safe — pytest-xdist forks processes — and this lock makes the
#: Python side thread-safe too.)
_ENGINE_LOCK = threading.Lock()


def _bridge_available() -> bool:
    """Is the py-tbd engine importable? Memoized per process, like Ruby's
    ``@available`` (the env-var opt-out is checked BEFORE this, uncached).

    Only ABSENCE of py-tbd itself is the benign fallback. An import failure
    from inside it — a missing/broken py_topolys, osut, oslg or openstudio —
    is a BROKEN configured engine and PROPAGATES: relabeling it as
    unavailability would hand a user who requested thermal bridging
    clear-field values behind a warning that claims the gem is missing
    (review, 2026-08-28; the Ruby module discriminates on LoadError#path the
    same way)."""
    global _available
    if _available is None:
        try:
            import tbd  # noqa: F401

            _available = True
        except ModuleNotFoundError as e:
            if e.name != "tbd":
                raise
            _available = False
    return _available


def is_available() -> bool:
    if os.environ.get("OPENSTUDIO_ENVELOPE_DISABLE_TBD") == "1":
        return False
    return _bridge_available()


def _process(model, argh, *, excluded_surfaces=()):
    """TBD.clean! + TBD.process + TBD.logs — one engine operation, under
    the engine lock (tbd.oslg is process-global).

    Excluded surfaces retain their BTAP envelope eligibility rather than TBD's
    thermostat-only eligibility.

    :return: (the TBD result dict, THAT call's logs) — logs are captured
        here, call-locally, so a later operation cannot mutate them.
    :raises RuntimeError: when the engine logged error/fatal — TBD reports
        invalid input by LOGGING it and returning a PARTIAL result
        (reproduced: an invalid PSI set returns 30 surfaces at status 5);
        narrating that partial result would record 'assemblies uprated' for
        a failed run. Same fix landed Ruby-first (review, 2026-08-28)."""
    import tbd
    import tbd.psi

    with _ENGINE_LOCK:
        original_properties = tbd.psi.geo.properties
        excluded = frozenset(excluded_surfaces)

        def properties_with_envelope_scope(surface, argh=None):
            result = original_properties(surface, argh)
            if result is not None:
                # This pinned TBD version has no per-surface eligibility input.
                result["conditioned"] = surface.nameString() not in excluded
            return result

        tbd.oslg.clean()
        try:
            if excluded:
                _isolate_shared_constructions(model, excluded)
                tbd.psi.geo.properties = properties_with_envelope_scope
            result = tbd.process(model, argh)
        finally:
            tbd.psi.geo.properties = original_properties
        logs = [dict(entry) for entry in tbd.oslg.logs()]
        status = int(tbd.oslg.status())
        failed = bool(tbd.oslg.is_fatal() or tbd.oslg.is_error())
    if failed:
        problems = "; ".join(str(entry["message"]) for entry in logs
                             if int(entry["level"]) >= 4)
        raise RuntimeError(
            f"TBD FAILED (status {status}) — NECB 3.1.1.7 effective "
            f"transmittance has NOT been applied: {problems}")
    return result, logs


def _isolate_shared_constructions(model, excluded_surfaces):
    """Detach excluded surfaces from constructions shared with TBD targets."""
    from btap._compat import opt, sorted_by_name

    excluded = set(excluded_surfaces)
    surfaces = sorted_by_name(model.getSurfaces())
    excluded_by_construction = {}
    eligible_constructions = set()

    for surface in surfaces:
        construction = opt(surface.construction())
        layered = (
            None if construction is None
            else opt(construction.to_LayeredConstruction())
        )
        if layered is None:
            continue
        key = str(layered.handle())
        if surface.nameString() in excluded:
            excluded_by_construction.setdefault(key, []).append((surface, layered))
        else:
            eligible_constructions.add(key)

    for key in sorted(eligible_constructions & excluded_by_construction.keys()):
        surfaces_and_construction = excluded_by_construction[key]
        original = surfaces_and_construction[0][1]
        clone = opt(original.clone(model).to_LayeredConstruction())
        if clone is None:
            raise RuntimeError(
                f"could not clone construction shared with excluded surface "
                f"'{surfaces_and_construction[0][0].nameString()}'")
        for surface, _ in surfaces_and_construction:
            if not surface.setConstruction(clone):
                raise RuntimeError(
                    f"could not isolate construction on excluded surface "
                    f"'{surface.nameString()}'")


def apply(model, *, code, hdd=None, psi_set=DEFAULT_PSI_SET, audit=None):
    """Uprate walls/roofs/exposed floors so the TBD-derated effective Ut meets
    the NECB maximum U at this HDD, using the given PSI set.

    :param psi_set: a TBD built-in set name or {detail: psi W/(m.K)}
    :return: the TBD result dict (:io, :surfaces), or False when tbd is
        unavailable (audited)
    """
    return _apply(model, resolve(code), hdd=hdd,
                  psi_set=psi_set, audit=audit)


def _apply(model, ruleset, *, hdd=None, psi_set=DEFAULT_PSI_SET, audit=None,
           excluded_surfaces=()):
    """The uprate against ONE resolved edition — the prescriptive pass that
    calls this already holds the ruleset (Stage 6)."""
    audit = audit if audit is not None else AuditLog()
    if not is_available():
        _warn_unavailable(audit)
        return False

    hdd = climate.hdd18(model, edition=ruleset.edition, hdd=hdd, audit=audit)
    if hdd is None:
        raise ValueError("HDD unresolvable: pass hdd: explicitly or set a weather file")

    targets = {
        "wall_ut": _max_u(ruleset=ruleset, surface="wall", boundary="outdoors", hdd=hdd),
        "roof_ut": _max_u(ruleset=ruleset, surface="roofceiling", boundary="outdoors", hdd=hdd),
        "floor_ut": _max_u(ruleset=ruleset, surface="floor", boundary="outdoors", hdd=hdd),
    }

    argh = {"uprate_walls": True, "uprate_roofs": True, "uprate_floors": True,
            "wall_option": "all wall constructions",
            "roof_option": "all roof constructions",
            "floor_option": "all floor constructions"}
    argh.update(targets)
    argh.update(_psi_options(psi_set))

    result, logs = _process(model, argh, excluded_surfaces=excluded_surfaces)
    return _record(result, logs, psi_set, hdd, targets, audit, mode="uprate")


def _derate(model, *, psi_set=DEFAULT_PSI_SET, audit=None):
    """Apply the selected bridge losses without uprating the proposed assembly.

    The proposed building's clear-field transmittance is input data; unlike
    the reference pass, this operation must not strengthen it toward a code
    limit.
    """
    audit = audit if audit is not None else AuditLog()
    if not is_available():
        _warn_unavailable(audit)
        return False

    result, logs = _process(model, _psi_options(psi_set))
    return _record(result, logs, psi_set, None, None, audit, mode="derate")


def _psi_options(psi_set):
    if isinstance(psi_set, dict):
        return {
            "option": "(non thermal bridging)",
            "io_path": {"psis": [{"id": "custom", "building": psi_set}],
                        "building": {"psi": "custom"}},
        }
    return {"option": psi_set}


def _warn_unavailable(audit):
    # Keep the exact package/version in the remedy: PyPI's `tbd` is unrelated,
    # and later canmet-tbd releases change the physics baseline.
    audit.warn(
        "thermal_bridging",
        "NECB 3.1.1.7 EFFECTIVE transmittance NOT accounted: the "
        "thermal-bridging engine (canmet-tbd) is not installed, so this "
        "model's opaque assembly transmittances are unchanged. canmet-btap "
        "depends on it; install it with: "
        f"pip install 'canmet-tbd=={PINNED_TBD_VERSION}'",
        article="3.1.1.7.", ruling="D-123")


def _record(result, logs, psi_set, hdd, targets, audit, *, mode):
    """Narrate a TBD result into the audit (the second half of the Ruby
    ``apply``). ``logs`` are the engine logs of THIS call (call-local)."""
    surfaces = result.get("surfaces") or {}
    derated = {name: s for name, s in surfaces.items()
               if s.get("deratable") and abs(float(s.get("heatloss") or 0.0)) > 1e-9}

    # Forward every TBD warning+ into the audit — 'Unable to uprate X' means
    # the geometry's edge losses alone exceed the effective target with this
    # PSI set (physically infeasible), which must be visible, never swallowed.
    for entry in logs:
        if int(entry["level"]) >= 3:
            audit.warn("thermal_bridging", f"TBD: {entry['message']}",
                       article="3.1.1.7.", ruling="D-123")

    total_heatloss = sum(float(s.get("heatloss") or 0.0) for s in derated.values())
    action = (
        "assemblies uprated so the TBD-derated effective Ut meets the "
        "prescriptive targets"
        if mode == "uprate"
        else "proposed opaque assemblies derated for the selected thermal bridges "
             "without prescriptive uprating"
    )
    inputs = {
        "mode": mode,
        "psi_set": "custom" if isinstance(psi_set, dict) else psi_set,
        "surfaces_derated": len(derated),
    }
    if hdd is not None:
        inputs["hdd"] = hdd
    if targets is not None:
        inputs.update(targets)
    audit.decision(
        "thermal_bridging", action, inputs=inputs,
        value=(f"total edge heat loss {ruby_str(ruby_round(total_heatloss, 1))} "
               f"W/K over {len(derated)} surfaces"),
        article="3.1.1.7. (Ut = Uo + Σψ·L/A + Σχ·n/A; PSI per BETBG)",
        ruling="D-123")
    for name, s in sorted(derated.items(), key=lambda kv: str(kv[0]))[:50]:
        audit.info("thermal_bridging", "surface derated for linear thermal bridging",
                   target=str(name),
                   inputs={"heatloss_w_per_k": ruby_round(float(s.get("heatloss") or 0.0), 3)},
                   article="3.1.1.7.", ruling="D-123")
    return result
