"""Reference-building daylighting — NECB 2020 8.4.4.5.(5)-(12) (2025:
renumbered performance path). Where Subsection 4.2.2 requires photocontrols
(sentence (9)), their effect is evaluated in the reference building:

  (10)(b) reflectances: floor 0.15 / walls 0.50 / ceiling 0.80 — SET on the
          reference model's interior surfaces (visible absorptance =
          1 - reflectance); works naturally with the envelope reference
          transform's lightweight light-frame constructions.
  (10)(d) fenestration VT: the envelope reference transform preserves the
          proposed optics by construction — satisfied.
  (11)    photocontrol set-point: the proposed building's, else
          representative of the space use (the space-type
          target_illuminance_setpoint).
  (9)+(12) evaluation method: EnergyPlus performs DETAILED daylighting via
          DaylightingControl objects, so the sentence-(12) FDL-factor
          fallback (for models that cannot do detailed daylighting) is not
          needed — audited.
  (5)-(8) the analytic single-centered-window / centered-skylight
          convention for daylighted-AREA determination: the requirement
          determination uses the 4.2.2.3./4.2.2.5. threshold geometry on the
          reference's actual (FDWR/SRR-scaled) fenestration instead —
          an audited interpretation (E+ detailed daylighting evaluates the
          real scaled apertures the envelope reference produces).

WHICH 4.2.2 RULE DECIDES "where Subsection 4.2.2 requires photocontrols":
the NECB 2020/2025 one — Article 4.2.2.1., sentences (10)-(15) — per D-57.
Before D-57 this transform ran the legacy NECB 2011 criteria, which are
area/effective-aperture based and applied CONJUNCTIVELY, so a window-only
space could never qualify and the reference got no photocontrols at all on
most archetypes (L-26). ``placement='necb2011'`` still reaches the legacy rule
for the parity gate.
"""

from __future__ import annotations

import openstudio

from btap._compat import sorted_by_name
from btap._reference_daylighting import mark_reference_daylighting_control
from btap.audit import AuditLog
from btap.codes import resolve
from btap.codes.necb.lighting import daylighting as Daylighting

REFLECTANCES = {'Floor': 0.15, 'Wall': 0.50, 'RoofCeiling': 0.80}


def apply(reference, code='necb2020', proposed=None, placement='necb2020',
          office_match='any_enclosed_office', unknown_control_requirement='required', audit=None):
    """Apply reference daylighting to a reference model (after the envelope
    reference transform). Set-points come from the proposed model's controls
    when given.

    :param proposed: for (11)(a) set-points
    :param placement: which spaces get photocontrols. 'necb2020' (DEFAULT) =
        where 4.2.2.1.(10)-(15) requires them (D-57); 'necb2011' (alias
        'necb_default') = the legacy NECB 2011 threshold semantics, defects and
        all, kept for the parity gate; 'all' = every daylighted space
    :param unknown_control_requirement: 'required' | 'not_required' —
        'necb2020' only — the default for an unresolvable Table 4.2.1.6. column
        (warns)"""
    return _apply(reference, resolve(code), proposed=proposed,
                  placement=placement, office_match=office_match,
                  unknown_control_requirement=unknown_control_requirement, audit=audit)


def _apply(reference, ruleset, proposed=None, placement='necb2020',
           office_match='any_enclosed_office',
           unknown_control_requirement='required', audit=None):
    """The 8.4.x.5.(9)-(12) daylighting transform against ONE resolved edition."""
    audit = audit if audit is not None else AuditLog()
    prefix = ruleset.article('lighting_subsection')
    # `placement` is the single selector; Daylighting owns its vocabulary
    # (including the 'necb_default' alias), so normalize through IT rather
    # than keeping a second copy of the mapping here, then pass it straight
    # through. The normalized value is only used locally to say which rule ran.
    placement = Daylighting.normalize_placement(placement)

    _set_reference_reflectances(reference, prefix, audit)

    proposed_setpoints = {}
    if proposed is not None:
        for control in proposed.getDaylightingControls():
            if not control.space().is_initialized():
                continue

            proposed_setpoints[control.space().get().nameString()] = control.illuminanceSetpoint()

    created = Daylighting._add_controls(reference, ruleset, placement=placement,
                                       office_match=office_match,
                                       unknown_control_requirement=unknown_control_requirement,
                                       audit=audit)

    overridden = 0
    for control in sorted_by_name(reference.getDaylightingControls()):
        if not control.space().is_initialized():
            continue

        setpoint = proposed_setpoints.get(control.space().get().nameString())
        if setpoint is None:
            continue

        control.setIlluminanceSetpoint(setpoint)
        overridden += 1

    for zone in reference.getThermalZones():
        if zone.secondaryDaylightingControl().is_initialized():
            continue
        primary = zone.primaryDaylightingControl()
        if not primary.is_initialized() or not primary.get().space().is_initialized():
            continue
        mark_reference_daylighting_control(primary.get())

    audit.decision('lighting_reference',
                   'reference photocontrols evaluated by DETAILED daylighting (E+ DaylightingControl '
                   "objects on the reference's FDWR/SRR-scaled fenestration) — the sentence-(12) "
                   'FDL-factor fallback is unnecessary for models that can do detailed daylighting',
                   inputs={'controls': created, 'setpoints_from_proposed': overridden,
                           'placement': placement, 'office_match': office_match},
                   article=f"{prefix}.5.(9); {prefix}.5.(11); {prefix}.5.(12)")
    audit.info('lighting_reference',
               'fenestration VT identical to proposed by construction (the envelope reference transform '
               'preserves optics)', article=f"{prefix}.5.(10)(d)")
    audit.info('lighting_reference',
               'daylighted-AREA determination uses the 4.2.2.3./4.2.2.5. threshold geometry on the '
               "reference's actual scaled fenestration instead of the analytic single-centered-window/"
               'skylight convention of sentences (5)-(8) — interpretation: E+ evaluates the real apertures',
               article=f"{prefix}.5.(5)-(8)")
    if placement == 'necb2011':
        audit.warn('lighting_reference',
                   'REFERENCE PHOTOCONTROL PLACEMENT USES THE LEGACY NECB 2011 CRITERIA (placement: '
                   ':necb2011): area and effective-aperture tests, applied conjunctively, so window-only '
                   'spaces get NO photocontrols and the reference target is LOOSER than 4.2.2.1.(10)-(15) '
                   'requires. Pass placement: :necb2020 (the default) for the code rule',
                   article='4.2.2.1.(10); 4.2.2.1.(13)',
                   ruling='D-57')
    else:
        audit.decision('lighting_reference',
                       'reference photocontrols are placed where NECB 2020/2025 4.2.2.1.(10)-(15) requires '
                       'them — the Table 4.2.1.6. column for the space type, then an INPUT-POWER test inside '
                       'the unioned daylighted areas (>=150 W primary sidelighted, or >=300 W primary + '
                       'secondary, or >=150 W under skylights), sidelighting and toplighting evaluated '
                       'INDEPENDENTLY. The legacy NECB 2011 criteria this replaced could not qualify a '
                       'window-only space at all (L-26)',
                       inputs={'controls': created, 'placement': placement},
                       article='4.2.2.1.(10); 4.2.2.1.(12); 4.2.2.1.(13); 4.2.2.1.(15); Table 4.2.1.6.',
                       ruling='D-57')
    return audit


def _set_reference_reflectances(reference, prefix, audit):
    """(10)(b): floor 0.15 / wall 0.50 / ceiling 0.80 visible reflectances on
    every interior-facing surface material of the reference."""
    changed = 0
    for surface in sorted_by_name(reference.getSurfaces()):
        reflectance = REFLECTANCES.get(surface.surfaceType())
        if reflectance is None:
            continue
        if (not surface.construction().is_initialized()
                or not surface.construction().get().to_LayeredConstruction().is_initialized()):
            continue

        layers = surface.construction().get().to_LayeredConstruction().get().layers()
        inner = layers[-1].to_OpaqueMaterial()  # inside-facing layer
        if not inner.is_initialized():
            continue

        inner.get().setVisibleAbsorptance(openstudio.OptionalDouble(1.0 - reflectance))
        changed += 1
    audit.decision('lighting_reference',
                   'reference interior visible reflectances set: floor 0.15 / walls 0.50 / ceiling 0.80',
                   inputs={'surfaces': changed}, article=f"{prefix}.5.(10)(b)")
