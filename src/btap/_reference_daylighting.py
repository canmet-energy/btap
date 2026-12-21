"""Model marker for reference-only daylighting translation contracts."""

REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE = "btap_reference_daylighting_space_scope"


def mark_reference_daylighting_control(control):
    """Mark a reference control for enclosure-aware EnergyPlus translation."""
    control.additionalProperties().setFeature(
        REFERENCE_DAYLIGHTING_SPACE_SCOPE_FEATURE, True
    )
