"""NECB Table 5.2.12.1.-I minimum efficiencies for classic VRF outdoor units."""

from btap._compat import opt, ruby_round
from btap.codes.necb.hvac._efficiency_values import (
    eer_to_cop_no_fan,
    hspf_to_cop_no_fan,
    optional_f,
    seer_to_cop_no_fan,
)


def _equipment_class(unit):
    """The Table-I equipment class, from MODEL EVIDENCE only.

    None means the model carries no evidence either way: the classic VRF
    outdoor unit has no heating/cooling-only field of its own, so a unit
    serving NO terminals says nothing about its class. That is not a
    hypothetical — the reference transform strips the terminals when it
    replaces a proposed VRF system, leaving the outdoor unit behind. Reading
    that silence as 'air conditioner' would apply the cooling-only rows to a
    heat pump AND drop its heating minimum without a word, so the caller
    warns instead (the same 'never guess' rule the condenser type follows).
    """
    terminals = unit.terminals()
    if not terminals:
        return None
    for terminal in terminals:
        heating = opt(terminal.heatingCoil())
        if (heating is not None
                and heating.to_CoilHeatingDXVariableRefrigerantFlow().is_initialized()):
            return 'heat_pump'
    return 'air_conditioner'


def _table_i_row(rows, capacity_w, *, phase=None):
    capacity_kw = capacity_w / 1000.0
    return next((row for row in rows
                 if row.get('phase') == phase
                 if capacity_kw >= row['minimum_capacity_kw']
                 and (row['maximum_capacity_kw'] is None
                      or capacity_kw < row['maximum_capacity_kw'])), None)


def apply(unit, tables, audit, *, sizing_follows=False):
    """Apply the air-cooled AC or air-source HP rows of Table 5.2.12.1.-I.

    OpenStudio's classic VRF object distinguishes only AirCooled, WaterCooled,
    and EvaporativelyCooled condensers. It cannot identify the table's water,
    groundwater, and ground-source classes, so those paths warn instead of
    guessing. An attached VRF DX heating coil selects the heat-pump class;
    cooling-only terminals select the air-conditioner class; an outdoor unit
    serving no terminals at all is INDETERMINATE and warns. The classic object
    also carries no electrical-phase field. For NECB 2025 equipment below
    19 kW, the generic CSA C656 row is applied and the unselected single-phase
    Appendix M1 row is disclosed under D-104. Code minimums are assigned
    exactly, consistently with the other equipment appliers.
    """
    article = 'Table 5.2.12.1.-I'
    if unit.condenserType() != 'AirCooled':
        return audit.warn(
            'efficiency',
            'VRF source type cannot be distinguished as water, groundwater, or ground source '
            'from the OpenStudio condenser type — minimum efficiency not set',
            target=unit.nameString(), inputs={'condenser_type': unit.condenserType()},
            article=article)

    equipment_class = _equipment_class(unit)
    if equipment_class is None:
        return audit.warn(
            'efficiency',
            'VRF outdoor unit serves no terminals — Table-I equipment class indeterminate, '
            'minimums not set',
            target=unit.nameString(), inputs={'terminals': 0},
            article=article, ruling='D-85')

    cooling_w = (optional_f(unit.grossRatedTotalCoolingCapacity())
                 or optional_f(unit.autosizedGrossRatedTotalCoolingCapacity()))
    heating_w = (optional_f(unit.grossRatedHeatingCapacity())
                 or optional_f(unit.autosizedGrossRatedHeatingCapacity()))
    heat_pump = equipment_class == 'heat_pump'
    rows = tables['vrf_air_source_heat_pumps' if heat_pump else 'vrf_air_conditioners']
    applied = []

    cooling_row = _table_i_row(rows, cooling_w) if cooling_w is not None else None
    heating_row = (
        _table_i_row(rows, heating_w)
        if heat_pump and heating_w is not None
        else None
    )
    phase_ambiguous = []

    for mode, capacity_w, row in (
            ('cooling', cooling_w, cooling_row),
            ('heating', heating_w, heating_row if heat_pump else None)):
        if (capacity_w is not None and row is not None
                and _table_i_row(rows, capacity_w, phase='single-phase') is not None):
            phase_ambiguous.append(mode)
    if phase_ambiguous:
        selected_row = (
            cooling_row if 'cooling' in phase_ambiguous else heating_row
        )
        single_phase = _table_i_row(
            rows,
            cooling_w if 'cooling' in phase_ambiguous else heating_w,
            phase='single-phase',
        )
        audit.info(
            'efficiency',
            'VRF electrical phase unavailable — the CSA C656 row is used and '
            'the single-phase Appendix M1 row is not applied',
            target=unit.nameString(),
            inputs={
                'equipment_class': equipment_class,
                'applicable_modes': phase_ambiguous,
                'selected_test_standard': selected_row['test_standard'],
                'not_applied_test_standard': single_phase['test_standard'],
                'not_applied_seer2': single_phase.get('minimum_seer2'),
                'not_applied_hspf2': single_phase.get('minimum_hspf2'),
            },
            article=article,
            ruling='D-104',
        )

    if cooling_row is None:
        # Withhold only the warning: a known heating row still applies.
        if not sizing_follows:
            audit.warn('efficiency',
                       'VRF cooling capacity unavailable (model not sized?) — '
                       'Table-I cooling minimum not set',
                       target=unit.nameString(), inputs={'equipment_class': equipment_class},
                       article=article, ruling='D-85')
    else:
        if cooling_row.get('minimum_seer') is not None:
            cooling_cop = seer_to_cop_no_fan(cooling_row['minimum_seer'])
            cooling_label = f"SEER {cooling_row['minimum_seer']}"
        else:
            cooling_cop = eer_to_cop_no_fan(cooling_row['minimum_eer'], cooling_w)
            cooling_label = f"EER {cooling_row['minimum_eer']}"
        unit.setGrossRatedCoolingCOP(cooling_cop)
        applied.append(f'cooling {cooling_label} (COP {ruby_round(cooling_cop, 2)})')
    if heat_pump:
        if heating_row is None:
            if not sizing_follows:
                audit.warn('efficiency',
                           'VRF heating capacity unavailable (model not sized?) — '
                           'Table-I heating minimum not set',
                           target=unit.nameString(), inputs={'equipment_class': equipment_class},
                           article=article, ruling='D-85')
        else:
            if heating_row.get('minimum_hspf') is not None:
                heating_cop = hspf_to_cop_no_fan(heating_row['minimum_hspf'])
                heating_label = f"HSPF {heating_row['minimum_hspf']}"
            else:
                heating_cop = heating_row['minimum_heating_cop']
                heating_label = f'COP {heating_cop}'
            unit.setRatedHeatingCOP(heating_cop)
            applied.append(f'heating {heating_label}')

    if not applied:
        return None
    return audit.decision(
        'efficiency', 'VRF minimum efficiency applied', target=unit.nameString(),
        inputs={'equipment_class': equipment_class,
                'cooling_capacity_kw': (ruby_round(cooling_w / 1000.0, 1)
                                        if cooling_w is not None else None),
                'heating_capacity_kw': (ruby_round(heating_w / 1000.0, 1)
                                        if heating_w is not None else None)},
        value='; '.join(applied), article=article, ruling='D-85')
