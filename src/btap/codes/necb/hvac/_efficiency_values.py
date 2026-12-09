"""Numeric helpers shared by the NECB HVAC efficiency rules."""

W_PER_BTUH = 0.2930710701722222


# Conversions ported from OpenstudioStandards::HVAC.
def seer_to_cop_no_fan(seer):
    return (-0.0076 * seer * seer) + (0.3796 * seer)


def hspf_to_cop_no_fan(hspf):
    return (-0.0296 * hspf * hspf) + (0.7134 * hspf)


def eer_to_cop_no_fan(eer, capacity_w=None):
    if capacity_w is None:
        r = 0.12  # supply-fan fraction of total power, Thornton et al. 2011
        return ((eer * W_PER_BTUH) + r) / (1 - r)
    return (7.84E-8 * eer * (capacity_w / W_PER_BTUH)) + (0.338 * eer)


def optional_f(value):
    """Unwrap an SDK optional numeric to a float, or None when uninitialized."""
    if value is None:
        return None
    if not hasattr(value, 'is_initialized'):
        return float(value)
    return float(value.get()) if value.is_initialized() else None
