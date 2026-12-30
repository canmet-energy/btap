"""The unmet-hours reporting tolerance every BTAP model uses (D-135, #391).

EnergyPlus counts a zone hour as "setpoint not met" when the zone is more
than a tolerance away from its setpoint, set by the unique
`OutputControl:ReportingTolerances` object (0.2 C unless written). BTAP
defaults it to 1.0 C for heating and cooling: models BTAP creates carry it,
and every simulation BTAP runs fills it wherever the model leaves the field
at the EnergyPlus default. A value written in the model, or passed
explicitly, is kept. It changes what is counted as unmet, not how the
thermostat or equipment operates.
"""

from __future__ import annotations

#: deltaC, heating and cooling.
DEFAULT_C = 1.0
#: The IDD's bounds for both fields, deltaC.
MINIMUM_C, MAXIMUM_C = 0.0, 10.0


def validate(value):
    """`value` as a float in the IDD's range, or ValueError."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"unmet-hours tolerance must be a number of deltaC, "
                         f"got {value!r}") from None
    if not MINIMUM_C <= number <= MAXIMUM_C:
        raise ValueError(f"unmet-hours tolerance must be between {MINIMUM_C:g} and "
                         f"{MAXIMUM_C:g} deltaC, got {number:g}")
    return number


def effective(model):
    """``{'heating': C, 'cooling': C}`` as the model will run."""
    tolerances = model.getOutputControlReportingTolerances()
    return {"heating": tolerances.toleranceforTimeHeatingSetpointNotMet(),
            "cooling": tolerances.toleranceforTimeCoolingSetpointNotMet()}


def authored(model):
    """Which fields the model itself writes: ``{'heating': bool, 'cooling': bool}``."""
    tolerances = model.getOutputControlReportingTolerances()
    return {"heating": not tolerances.isToleranceforTimeHeatingSetpointNotMetDefaulted(),
            "cooling": not tolerances.isToleranceforTimeCoolingSetpointNotMetDefaulted()}


def apply(model, value=None):
    """Write `value` (validated) to both fields, or with None, write
    `DEFAULT_C` to each field the model leaves at the EnergyPlus default.
    Returns the effective tolerances."""
    tolerances = model.getOutputControlReportingTolerances()
    if value is not None:
        value = validate(value)
        tolerances.setToleranceforTimeHeatingSetpointNotMet(value)
        tolerances.setToleranceforTimeCoolingSetpointNotMet(value)
    else:
        if tolerances.isToleranceforTimeHeatingSetpointNotMetDefaulted():
            tolerances.setToleranceforTimeHeatingSetpointNotMet(DEFAULT_C)
        if tolerances.isToleranceforTimeCoolingSetpointNotMetDefaulted():
            tolerances.setToleranceforTimeCoolingSetpointNotMet(DEFAULT_C)
    return effective(model)
