"""Schema lint for data/systems.json — the catalog is a CLOSED, hand-maintained
vocabulary, so a typo'd key ('heating_coil_typ') or an invented value ('gas')
would otherwise sail through silently: builders read rows with ``[]``/``fetch``
defaults, so a misspelled key just means the default quietly wins.

The allowlists below were DERIVED FROM THE DATA as it stands (every key that
actually occurs in each family), then frozen. They are not aspirational — they
describe today's rows exactly. Adding a key to a row must therefore be a
CONSCIOUS act: add it here, to that row's family entry (see
src/btap/modeling/CLAUDE.md, "Adding to the HVAC catalogue"). Same for a new
value in any closed vocabulary."""

import unittest
from collections import Counter

from btap.modeling.hvac import catalog

ROWS = catalog.rows()

# #227: the named DOAS and make-up-air energy-recovery rows take a profile by
# name, never the inline erv_* values.
_NAMED_ERV = ('needs_erv', 'erv_profile')

# family => every key any row of that family may carry (frozen from the data)
FAMILY_KEYS = {
    # 'boiler_type' / 'hot_water_profile' since #291: the condensing rows
    # (plants.json hw-gas-boiler-condensing, D-120).
    'baseboards': ['baseboard_type', 'boiler_fuel', 'boiler_type', 'comment', 'family', 'hot_water_profile',
                   'hw_source', 'hw_supply', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin'],
    'chilled_beams': ['baseboard_type', 'beam_design_inlet_water_temperature',
                      'beam_design_outlet_water_temperature', 'beam_type',
                      'chilled_water_profile', 'chiller_type', 'chw_source',
                      'comment', 'dewpoint_margin', 'doas_maximum_humidity_ratio',
                      'doas_supply_air_temperature', 'family', 'id', 'legacy_name', 'aliases',
                      'needs_boiler', 'needs_chiller', 'origin', 'sizing', 'sys_abbr',
                      *_NAMED_ERV],
    'composite': ['comment', 'family', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin', 'parts'],
    # 'cooling' since #259: `cooling: false` builds no DX coil (with
    # `heating_type: 'None'`, a ventilation-only loop).
    'doas': ['comment', 'cooling', 'family', 'heating_type', 'id', 'legacy_name', 'aliases', 'needs_boiler',
             'origin', 'sizing', *_NAMED_ERV],
    'doas_pthp': ['comment', 'family', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin', 'sizing',
                  'supp_htg_fuel', 'sys_abbr', *_NAMED_ERV],
    # 'heating_type'/'cooling_type' since #259: a direct-fired hot deck and a
    # DX cold deck instead of the hydronic coils.
    'dual_duct': ['boiler_fuel', 'chiller_type', 'comment', 'cooling_type', 'family', 'heating_type', 'id',
                  'legacy_name', 'aliases', 'needs_boiler', 'needs_chiller', 'origin', 'sizing', 'sys_abbr'],
    'ecm_ashp_baseboard': ['air_eqpt', 'baseboard_type', 'comment', 'family', 'id', 'legacy_name', 'aliases',
                           'needs_boiler', 'origin', 'sizing', 'supp_htg_fuel',
                           'sys_abbr', 'vent_type', *_NAMED_ERV],
    'ecm_doas_vrf': ['air_eqpt', 'comment', 'family', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin',
                     'sizing', 'supp_htg_fuel', 'sys_abbr', *_NAMED_ERV],
    'ecm_hp_fancoils': ['air_eqpt', 'boiler_fuel', 'comment', 'family', 'id', 'legacy_name', 'aliases',
                        'needs_boiler', 'origin', 'plant_type', 'sizing',
                        'supp_htg_fuel', 'sys_abbr', *_NAMED_ERV],
    'evap_cooler': ['family', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin'],
    'fan_coils': ['boiler_fuel', 'boiler_type', 'chiller_type', 'comment', 'family', 'fan_coil_type',
                  'hot_water_profile', 'hw_controls', 'hw_source',
                  'mau_cooling_type', 'mau_heating_coil_type', 'id', 'legacy_name', 'aliases', 'needs_boiler',
                  'needs_chiller', 'origin', 'sizing', 'sys_abbr', *_NAMED_ERV],
    # 'all_outdoor_air' since #259: the unit RUNS on 100% outdoor air.
    'furnace': ['all_outdoor_air', 'comment', 'cooling', 'equipment_class', 'family', 'heating',
                'heating_type', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin', 'per_zone',
                'reheat', 'ventilation'],
    'mau_ptac': ['baseboard_type', 'comment', 'family', 'mau_heating_coil_type', 'id', 'legacy_name', 'aliases',
                 'needs_boiler', 'origin', 'ptac_heating_type', 'reference_hp',
                 'sizing', 'supp_htg_fuel', 'sys_abbr', *_NAMED_ERV],
    # 'heat_source' is the reference-ASHP marker (was: heating_coil_type 'DX').
    # 'all_outdoor_air' since #259: the unit RUNS on 100% outdoor air.
    'psz': ['all_outdoor_air', 'baseboard_type', 'boiler_fuel', 'comment', 'family', 'heat_source',
            'heating_coil_type', 'hw_source', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin', 'per_zone', 'sizing',
            'supp_htg_fuel', 'sys_abbr'],
    'unit_heaters': ['boiler_fuel', 'comment', 'family', 'heating_type', 'hw_source', 'hw_supply', 'id', 'legacy_name',
                     'aliases', 'needs_boiler', 'origin'],
    'vav_reheat': ['baseboard_type', 'boiler_fuel', 'boiler_type', 'chiller_type', 'comment',
                   'hot_water_profile', 'hw_source', 'hw_supply',
                   'cooling_type', 'erv_bypass_control_type',
                   'erv_defrost_time_fraction_increase_rate',
                   'erv_economizer_lockout', 'erv_frost_control_type',
                   'erv_frost_threshold_temperature', 'erv_heat_exchanger_type',
                   'erv_initial_defrost_time_fraction',
                   'erv_latent_effectiveness', 'erv_nominal_electric_power',
                   # #217: names a profile in data/energy_recovery.json
                   # instead of restating the eleven erv_* values. The
                   # profile's values are validated by
                   # `energy_recovery.resolve_energy_recovery`, and an
                   # explicit erv_* key still overrides it.
                   'erv_profile',
                   'erv_sensible_effectiveness',
                   'erv_supply_air_outlet_temperature_control', 'family',
                   'heating_coil_type', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'needs_chiller',
                   'needs_erv', 'origin', 'sizing', 'sys_abbr',
                   # #259: 'parallel_piu' builds parallel fan-powered boxes
                   'terminal_type'],
    'vrf': ['comment', 'family', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin', 'zone_ventilation'],
    'wshp': ['boiler_fuel', 'comment', 'family', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin',
             'sizing', 'ventilation'],
    'crah': ['chiller_type', 'chw_source', 'comment', 'cooling', 'cooling_type',
             'crah_maximum_humidity_ratio', 'crah_supply_air_temperature',
             'family', 'heating', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'needs_chiller',
             'origin', 'sizing', 'sys_abbr', 'ventilation'],
    # 'erv_profile' since #217: the row names a profile in
    # data/energy_recovery.json rather than carrying eleven erv_* keys.
    'zone_ervs': ['comment', 'erv_profile', 'family', 'id', 'legacy_name', 'aliases',
                  'needs_boiler', 'origin'],
    'zone_terminal': ['baseboard_type', 'boiler_fuel', 'comment', 'family',
                      'heating_type', 'id', 'legacy_name', 'aliases', 'needs_boiler', 'origin', 'unit_type'],
}

# Closed value vocabularies. Exact-match strings — case included (the dialects
# differ by source vocabulary: 'Gas' vs 'dx' vs 'ashp').
ENUMS = {
    'family': list(FAMILY_KEYS.keys()),
    'heating_coil_type': ['Gas', 'Electric', 'Hot Water'],  # 'DX' RETIRED -> heat_source
    'terminal_type': ['vav_reheat', 'parallel_piu'],
    'heat_source': ['ashp'],
    'baseboard_type': ['Hot Water', 'Electric', 'None'],
    'chiller_type': ['Scroll', 'Centrifugal', 'Rotary Screw', 'Reciprocating'],
    'mau_cooling_type': ['DX', 'Hydronic'],  # DX IS a real coil type here — cooling
    'unit_type': ['ptac', 'pthp', 'window_ac'],
    'origin': ['cbecs', 'campus', 'generic', 'necb_ecm', 'necb_reference_hp'],
    #: Mirrors `btap.modeling.hvac.equipment_class.VALUES`. A row declares this
    #: only where it names real equipment; an absent key means the class is not
    #: established and the selector says so rather than inferring silently.
    #: Kept LITERAL like every other vocabulary here, so a reviewer reading the
    #: schema sees what a row may say — and asserted equal to
    #: `equipment_class.VALUES` by `test_the_equipment_class_enum_matches_its_source`,
    #: because the two drifting apart fails in the dangerous direction: a value
    #: removed from VALUES is still accepted here, so a row declares a class
    #: that `equipment_class.declare` then REFUSES at build time, turning a
    #: schema gate into a runtime error (#157).
    'equipment_class': ['air_cooled_unitary', 'packaged_terminal',
                        'room_air_conditioner', 'heat_pump', 'fan_coil',
                        'built_up', 'evaporative'],
    'beam_type': ['Active', 'Passive'],
    'erv_heat_exchanger_type': ['Plate', 'Rotary'],
    # Not hardcoded: read from the profile file, so adding a profile does not
    # need this test edited, and a row naming one that does not exist fails
    # HERE rather than at build time.
    'erv_profile': sorted(
        __import__('btap.modeling.hvac.energy_recovery', fromlist=['x'])
        .profiles()),
    'erv_frost_control_type': [
        'None', 'ExhaustAirRecirculation', 'ExhaustOnly',
        'MinimumExhaustTemperature'],
    'erv_bypass_control_type': [
        'BypassWhenWithinEconomizerLimits',
        'BypassWhenOAFlowGreaterThanMinimum'],
}


class TestCatalogSchema(unittest.TestCase):
    def test_the_equipment_class_enum_matches_its_source(self):
        """The schema's closed vocabulary IS `equipment_class.VALUES`.

        A row's `equipment_class` is handed to
        `btap.modeling.hvac.equipment_class.declare`, which refuses anything
        outside `VALUES` — deliberately, so a typo cannot read as "no
        declaration" and fall back to inference. The schema therefore has to
        admit exactly that set, and the failure is asymmetric:

        - ADD to `VALUES` and this schema rejects a row using it, which at
          least fails loudly at the gate;
        - REMOVE from `VALUES` and this schema still accepts the row, so the
          catalogue passes its own lint and `declare` raises during the build.

        Asserted rather than derived because every vocabulary in `ENUMS` is
        literal on purpose: a reviewer reads the schema to see what is allowed.
        """
        from btap.modeling.hvac import equipment_class

        self.assertEqual(
            sorted(equipment_class.VALUES),
            sorted(ENUMS['equipment_class']),
            "the catalogue schema and equipment_class.VALUES have drifted; a "
            "value in one and not the other is accepted by the gate and "
            "refused by the builder, or the reverse")

    def test_every_family_has_an_allowlist(self):
        families = sorted({r['family'] for r in ROWS})
        self.assertEqual(
            sorted(FAMILY_KEYS.keys()), families,
            'a family appeared/disappeared in systems.json — add or remove its key '
            'allowlist here')

    def test_row_keys_are_allowlisted(self):
        for row in ROWS:
            allowed = FAMILY_KEYS[row['family']]
            unknown = [k for k in row if k not in allowed]
            self.assertEqual(
                unknown, [],
                f"'{row['id']}' ({row['family']}) carries unknown key(s) {unknown!r}. "
                f"If deliberate: add them to FAMILY_KEYS[{row['family']!r}] "
                'here. The allowlist is PER FAMILY, so the key belongs to '
                "this row's family, not to whichever family already carries "
                'its siblings.')

    def test_every_row_has_the_universal_keys(self):
        for row in ROWS:
            for key in ['id', 'legacy_name', 'family', 'needs_boiler']:
                self.assertIn(key, row,
                              f"'{row.get('id', row)!r}' is missing required key '{key}'")
            self.assertIsInstance(row['id'], str)
            self.assertIsInstance(row['legacy_name'], str)
            self.assertNotIn('name', row, "rows carry `id` and `legacy_name` since the "
                             "HVAC taxonomy; a `name` key would be read by nothing")
            self.assertIn(row['needs_boiler'], [True, False],
                          f"'{row['id']}': needs_boiler must be a boolean")

    def test_names_are_unique(self):
        for key in ('id', 'legacy_name'):
            names = [r[key] for r in ROWS]
            duplicates = [n for n, c in Counter(names).items() if c > 1]
            self.assertEqual(duplicates, [], f"duplicate catalog {key}s: {duplicates!r}")

    def test_closed_vocabularies(self):
        for row in ROWS:
            for key, allowed in ENUMS.items():
                if key not in row:
                    continue

                self.assertIn(
                    row[key], allowed,
                    f"'{row['id']}': {key} = {row[key]!r} is outside the closed "
                    f"vocabulary {allowed!r}")

    def test_sizing_blocks_resolve(self):
        blocks = catalog.sizing_blocks()
        for row in ROWS:
            if 'sizing' not in row:
                continue

            self.assertIn(row['sizing'], blocks,
                          f"'{row['id']}': sizing block '{row['sizing']}' is not in "
                          'sizing.json')

    # ---- the heat_source rename (the reference-ASHP marker) ----

    def test_reference_ashp_rows_carry_heat_source(self):
        ashp = [r for r in ROWS if r.get('heat_source') == 'ashp']
        # The 4 NECB reference-ASHP rows (their System 4 twins were retired as
        # duplicates, D-113), plus the generic per-zone PSZ-HP of #259.
        self.assertEqual(5, len(ashp), 'expected the 4 psz reference-ASHP rows and the '
                         'generic per-zone heat pump')
        self.assertEqual(
            ['psz-ashp-elecsupp-perzone'],
            [r['id'] for r in ashp if r['origin'] != 'necb_reference_hp'],
            'only the #259 per-zone heat pump may carry heat_source without the '
            'NECB reference-HP origin')
        for row in ashp:
            self.assertEqual('psz', row['family'],
                             f"'{row['id']}': heat_source is a psz-family key")
            self.assertNotIn(
                'heating_coil_type', row,
                f"'{row['id']}': heat_source rows must NOT also carry heating_coil_type")
            self.assertIn(row['supp_htg_fuel'], ['Gas', 'Electric'],
                          f"'{row['id']}': an ASHP build needs a supplemental coil fuel")
        self.assertEqual(['sys_3'], sorted({r['sys_abbr'] for r in ashp}))

    def test_no_row_uses_dx_as_a_heating_coil_type(self):
        offenders = [r['id'] for r in ROWS if r.get('heating_coil_type') == 'DX']
        self.assertEqual(
            offenders, [],
            "'DX' is not a heating coil type — it was the old spelling of the "
            "reference-ASHP marker. Use heat_source: 'ashp'. "
            f"Offending rows: {offenders!r}")

    def test_reference_hp_flag_is_confined_to_mau_ptac(self):
        """mau_ptac keeps its own older marker by ruling — pinned so it neither spreads
        to other families nor silently disappears."""
        flagged = [r for r in ROWS if 'reference_hp' in r]
        self.assertEqual(4, len(flagged))
        self.assertTrue(all(r['family'] == 'mau_ptac' and r['reference_hp'] is True
                            for r in flagged))


if __name__ == '__main__':
    unittest.main()
