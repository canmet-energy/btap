"""The 8.4.x.13.(2)(g) auxiliary-fuel election sees a HOT-WATER heat pump (#244).

`classify.heating_election_inventory` recognised only DX air-loop coils and
zonal heat-pump coils as `hp`. On a heat-pump hot-water plant every terminal
read as `aux` with the plant's fuels joined, so `prepare_annual` saw no heat
pump, requested nothing, and an ANNUAL run's audit said "no proposed annual
data (simulate: :sizing/:none ...)" for every block (measured on a
`bb-hwbb-awhp-gasbu` proposed, 2026-11-27). Now the inventory names the
plant, and the umbrella splits each terminal's delivered heat by the plant's
own measured heat-pump / boiler split.
"""

from __future__ import annotations

import unittest
from unittest import mock

from tests.support import needs_sdk


def _built(system):
    from btap import modeling
    from btap._compat import sorted_by_name
    from tests.support import load_fixture
    model = load_fixture()
    modeling.build_system(model, system, sorted_by_name(model.getThermalZones()))
    return model


def _annual_from_sql(model, delivered):
    """Real requests and SQL aggregation; only the SDK SQL boundary is faked.

    ``delivered`` is (variable, equipment name, GJ), authored independently of
    the inventory. A missing request produces no RunPeriod rows, as in E+.
    """
    import sqlite3
    from types import SimpleNamespace

    from btap.audit import AuditLog
    from btap.codes.necb import path

    run = SimpleNamespace(proposed=model, report={"proposed": {}}, state={},
                          audit=AuditLog(), proposed_annual_data=None)
    path.prepare_annual(run)
    path.prepare_annual(run)
    requested = {(v.variableName(), v.keyValue(),
                  v.reportingFrequency().lower())
                 for v in model.getOutputVariables()}
    with sqlite3.connect(":memory:") as sql:
        sql.executescript("""
            CREATE TABLE EnvironmentPeriods (
                EnvironmentPeriodIndex INTEGER, EnvironmentType INTEGER);
            CREATE TABLE Time (TimeIndex INTEGER, EnvironmentPeriodIndex INTEGER);
            CREATE TABLE ReportDataDictionary (
                ReportDataDictionaryIndex INTEGER, Name TEXT, KeyValue TEXT,
                ReportingFrequency TEXT);
            CREATE TABLE ReportData (
                ReportDataDictionaryIndex INTEGER, TimeIndex INTEGER, Value REAL);
            INSERT INTO EnvironmentPeriods VALUES (1, 3), (2, 1), (3, 3);
            INSERT INTO Time VALUES (1, 1), (2, 2), (3, 3);
        """)
        index = 0
        for variable, name, gj in delivered:
            for frequency in ("Run Period", "Hourly"):
                if (frequency == "Run Period"
                        and (variable, "*", "runperiod") not in requested):
                    continue
                index += 1
                sql.execute("INSERT INTO ReportDataDictionary VALUES (?, ?, ?, ?)",
                            (index, variable, name.upper(), frequency))
                sql.executemany("INSERT INTO ReportData VALUES (?, ?, ?)", [
                    (index, 1, gj * 0.4e9),
                    (index, 3, gj * 0.6e9),
                    (index, 2, 999e9),
                ])

        def optional(value):
            return SimpleNamespace(is_initialized=lambda: True,
                                   get=lambda: value)

        queries = []

        def execute(query):
            queries.append(query)
            return optional([row[0] for row in sql.execute(query)])

        boundary = SimpleNamespace(execAndReturnVectorOfString=execute)
        with mock.patch.object(model, "sqlFile", return_value=optional(boundary)):
            path.consume_annual(run)
        run.sql_queries = queries
    return run


def _radiant(model, zone, kind, *, fuel="Electricity", plant=None):
    import openstudio

    from btap._compat import opt

    schedule = model.alwaysOnDiscreteSchedule()
    if kind == "high":
        unit = openstudio.model.ZoneHVACHighTemperatureRadiant(model)
        assert unit.setFuelType(fuel)
    elif kind == "electric":
        unit = openstudio.model.ZoneHVACLowTemperatureRadiantElectric(
            model, schedule, schedule)
    elif kind == "variable":
        unit = openstudio.model.ZoneHVACLowTempRadiantVarFlow(model)
        assert unit.setHeatingCoil(
            openstudio.model.CoilHeatingLowTempRadiantVarFlow(model, schedule))
    else:
        heating = openstudio.model.CoilHeatingLowTempRadiantConstFlow(
            model, schedule, schedule, schedule, schedule)
        cooling = openstudio.model.CoilCoolingLowTempRadiantConstFlow(
            model, schedule, schedule, schedule, schedule)
        unit = openstudio.model.ZoneHVACLowTempRadiantConstFlow(
            model, schedule, heating, cooling)
    unit.setName(f"{zone.nameString()} {kind} radiant")
    assert unit.addToThermalZone(zone)
    if plant is not None:
        coil = unit.heatingCoil()
        if hasattr(coil, "is_initialized"):
            coil = opt(coil)
        assert plant.addDemandBranchForComponent(coil)
    return unit


@needs_sdk
class TestZoneUnitaryAnnualElection(unittest.TestCase):
    def unitary(self, *, primary="dx", supplemental="NaturalGas",
                primary_fuel=None):
        import openstudio

        from btap._compat import opt
        from tests.necb.hvac_helpers import load_fixture

        model = load_fixture()
        zone = opt(model.getThermalZoneByName("Thermal Zone 1"))
        unit = openstudio.model.AirLoopHVACUnitarySystem(model)
        unit.setName("Zone unitary")
        if primary is not None:
            cls = {"dx": openstudio.model.CoilHeatingDXSingleSpeed,
                   "gas": openstudio.model.CoilHeatingGas,
                   "unsupported": openstudio.model.CoilUserDefined}[primary]
            coil = cls(model)
            coil.setName("Unitary primary")
            if primary_fuel is not None:
                self.assertTrue(coil.setFuelType(primary_fuel))
            self.assertTrue(unit.setHeatingCoil(coil))
        if supplemental is not None:
            coil = (openstudio.model.CoilHeatingElectric(model)
                    if supplemental == "Electricity"
                    else openstudio.model.CoilHeatingGas(model))
            coil.setName("Unitary supplemental")
            if supplemental not in ("NaturalGas", "Electricity"):
                self.assertTrue(coil.setFuelType(supplemental))
            self.assertTrue(unit.setSupplementalHeatingCoil(coil))
        if primary == "dx":
            self.assertTrue(unit.setCoolingCoil(
                openstudio.model.CoilCoolingDXSingleSpeed(model)))
        self.assertTrue(unit.setControllingZoneorThermostatLocation(zone))
        self.assertTrue(unit.addToThermalZone(zone))
        return model, zone, unit

    def test_actual_primary_and_supplemental_combustion_fuels_are_not_natural_gas(self):
        from btap._compat import opt
        from btap.modeling.hvac import classify

        for primary_fuel, supplemental_fuel in (
                ("Propane", "FuelOilNo2"),
                ("FuelOilNo2", "Propane"),
                (None, "NaturalGas")):
            with self.subTest(primary=primary_fuel, supplemental=supplemental_fuel):
                model, zone, unit = self.unitary(
                    primary="gas", primary_fuel=primary_fuel,
                    supplemental=supplemental_fuel)
                expected_primary = primary_fuel or "NaturalGas"
                primary = opt(opt(unit.heatingCoil()).to_CoilHeatingGas())
                supplemental = opt(opt(unit.supplementalHeatingCoil()).to_CoilHeatingGas())
                self.assertEqual(expected_primary, primary.fuelType())
                self.assertEqual(supplemental_fuel, supplemental.fuelType())
                group = next(g for g in classify.characterize(model)["zone_groups"]
                             if g["zones"] == [zone.nameString()])
                self.assertEqual(
                    {expected_primary, supplemental_fuel},
                    set(group["heating_energy_types"]))
                self.assertEqual(
                    {("Unitary primary", "aux", expected_primary),
                     ("Unitary supplemental", "aux", supplemental_fuel)},
                    {(e["name"], e["role"], e["fuel"]) for e in
                     classify.heating_election_inventory(model)["zones"][zone.nameString()]})

    def test_distinct_combustion_fuels_reach_both_editions_before_variant_mapping(self):
        from btap.codes.necb import hvac
        from btap.modeling.hvac import classify

        for code in ("necb2020", "necb2025"):
            for fuel, supplemental_gj, elected in (
                    ("Propane", 40, "electric"),
                    ("Propane", 80, "gas"),
                    ("FuelOilNo2", 80, "gas")):
                with self.subTest(code=code, fuel=fuel, supplemental_gj=supplemental_gj):
                    model, zone, unit = self.unitary(supplemental=fuel)
                    gas_radiant = _radiant(model, zone, "high", fuel="NaturalGas")
                    electric_radiant = _radiant(model, zone, "electric")
                    group = next(g for g in classify.characterize(model)["zone_groups"]
                                 if g["zones"] == [zone.nameString()])
                    self.assertEqual(
                        {"Electricity", "NaturalGas", fuel},
                        set(group["heating_energy_types"]))
                    run = _annual_from_sql(model, [
                        ("Heating Coil Heating Energy", "Unitary primary", 100),
                        ("Heating Coil Heating Energy", "Unitary supplemental", supplemental_gj),
                        ("Zone Radiant HVAC Heating Energy", gas_radiant.nameString(), 30),
                        ("Zone Radiant HVAC Heating Energy", electric_radiant.nameString(), 50),
                    ])
                    inventory = run.state["heating_election_inventory"]
                    self.assertEqual(
                        {("Unitary primary", "hp", "Electricity"),
                         ("Unitary supplemental", "aux", fuel),
                         (gas_radiant.nameString(), "aux", "NaturalGas"),
                         (electric_radiant.nameString(), "aux", "Electricity")},
                        {(e["name"], e["role"], e["fuel"])
                         for e in inventory["zones"][zone.nameString()]})
                    self.assertEqual(
                        {"Heating Coil Heating Energy", "Zone Radiant HVAC Heating Energy"},
                        {v.variableName() for v in model.getOutputVariables()})
                    entries = run.proposed_annual_data["zones"][zone.nameString()]
                    total_gj = 100 + supplemental_gj + 30 + 50
                    self.assertEqual(total_gj * 1e9, sum(e["j"] for e in entries))
                    self.assertEqual({}, run.proposed_annual_data["loops"])
                    result = hvac.reference_hvac(
                        model, code=code, building={"storeys": 2}, audit=run.audit,
                        proposed_annual=run.proposed_annual_data)
                    election, = [e for e in run.audit.entries if "ELECTED" in e["action"]]
                    self.assertEqual(
                        {fuel: float(supplemental_gj), "NaturalGas": 30.0, "Electricity": 50.0},
                        election["inputs"]["by_fuel_gj"])
                    self.assertEqual(100.0, election["inputs"]["hp_gj"])
                    self.assertEqual(round(100 / total_gj, 3), election["inputs"]["share"])
                    self.assertGreater(election["inputs"]["share"], 0.33)
                    self.assertEqual([], election["inputs"]["scope_loops"])
                    self.assertEqual(1, election["inputs"]["scope_zone_count"])
                    self.assertEqual(zone.nameString(), election["target"])
                    self.assertEqual(
                        ("8.4.4.13" if code == "necb2020" else "8.4.5.13") + ".(2)(g)(i)",
                        election["article"])
                    self.assertEqual(elected, election["value"])
                    self.assertEqual(
                        [((zone.nameString(),), "hp", elected)],
                        [(tuple(a.zones), a.reference_system, a.energy_type)
                         for a in result.assignments])
                    self.assertEqual(
                        [(zone.nameString(),)],
                        [tuple(z.nameString() for z in loop.thermalZones())
                         for loop in result.model.getAirLoopHVACs()])
                    self.assertEqual(
                        elected == "gas", bool(result.model.getCoilHeatingGass()))
                    if elected == "gas":
                        self.assertTrue(all(c.fuelType() == "NaturalGas"
                                            for c in result.model.getCoilHeatingGass()))
                    else:
                        self.assertTrue(result.model.getCoilHeatingElectrics())

    def test_unmapped_combustion_winner_keeps_the_warning_and_structural_proxy(self):
        from btap.codes.necb import hvac

        for code in ("necb2020", "necb2025"):
            with self.subTest(code=code):
                model, zone, unit = self.unitary(supplemental="Coal")
                radiant = _radiant(model, zone, "electric")
                run = _annual_from_sql(model, [
                    ("Heating Coil Heating Energy", "Unitary primary", 100),
                    ("Heating Coil Heating Energy", "Unitary supplemental", 80),
                    ("Zone Radiant HVAC Heating Energy", radiant.nameString(), 50),
                ])
                self.assertEqual(
                    230e9, sum(e["j"] for e in
                               run.proposed_annual_data["zones"][zone.nameString()]))
                result = hvac.reference_hvac(
                    model, code=code, building={"storeys": 2}, audit=run.audit,
                    proposed_annual=run.proposed_annual_data)
                warning, = [e for e in run.audit.entries
                            if "maps to NO reference system variant" in e["action"]]
                self.assertEqual("warning", warning["level"])
                self.assertEqual({"Coal": 80.0, "Electricity": 50.0},
                                 warning["inputs"]["by_fuel_gj"])
                self.assertEqual(zone.nameString(), warning["target"])
                self.assertFalse(any("ELECTED" in e["action"] for e in run.audit.entries))
                self.assertEqual(["electric"], [a.energy_type for a in result.assignments])
                self.assertFalse(result.model.getCoilHeatingGass())
                self.assertTrue(result.model.getCoilHeatingElectrics())

    def test_both_coils_and_radiant_heat_reach_both_editions_assignments(self):
        from btap.codes.necb import hvac
        from btap.modeling.hvac import classify

        for code in ("necb2020", "necb2025"):
            for supplemental, radiant_fuel, elected in (
                    ("NaturalGas", "Electricity", "electric"),
                    ("Electricity", "NaturalGas", "gas")):
                with self.subTest(code=code, supplemental=supplemental):
                    model, zone, unit = self.unitary(supplemental=supplemental)
                    radiator = _radiant(model, zone, "high", fuel=radiant_fuel)
                    facts = classify.characterize(model)
                    group = next(g for g in facts["zone_groups"]
                                 if g["zones"] == [zone.nameString()])
                    self.assertTrue(group["heated"] and group["cooled"])
                    self.assertTrue(group["resolved_heat_pump"])
                    self.assertEqual(["air"], group["resolved_heat_pump_sources"])
                    self.assertEqual([], group["unclassified_conditioning"])
                    self.assertEqual({"Electricity", "NaturalGas"},
                                     set(group["heating_energy_types"]))
                    self.assertFalse(group["loop_dx_cooling"])
                    self.assertIsNone(group["air_loop"])
                    run = _annual_from_sql(model, [
                        (classify.COIL_VARIABLE, "Unitary primary", 80),
                        (classify.COIL_VARIABLE, "Unitary supplemental", 5),
                        (classify.RADIANT_VARIABLE, radiator.nameString(), 20),
                        (classify.COIL_VARIABLE, radiator.nameString(), 900),
                    ])
                    entries = run.state["heating_election_inventory"]["zones"]
                    self.assertEqual(
                        {("Unitary primary", "hp", "Electricity"),
                         ("Unitary supplemental", "aux", supplemental),
                         (radiator.nameString(), "aux", radiant_fuel)},
                        {(e["name"], e["role"], e["fuel"])
                         for e in entries[zone.nameString()]})
                    result = hvac.reference_hvac(
                        model, code=code, building={"storeys": 2}, audit=run.audit,
                        proposed_annual=run.proposed_annual_data)
                    assignments = [a for a in result.assignments
                                   if a.reference_system == "hp"]
                    self.assertEqual([(zone.nameString(),)],
                                     [tuple(a.zones) for a in assignments])
                    self.assertEqual([elected], [a.energy_type for a in assignments])
                    election, = [e for e in run.audit.entries
                                 if "ELECTED" in e["action"]]
                    self.assertEqual({supplemental: 5.0, radiant_fuel: 20.0},
                                     election["inputs"]["by_fuel_gj"])
                    self.assertEqual(80.0, election["inputs"]["hp_gj"])
                    self.assertEqual(0.762, election["inputs"]["share"])
                    self.assertEqual(1, election["inputs"]["scope_zone_count"])
                    self.assertEqual(zone.nameString(), election["target"])
                    self.assertIn("8.4.4.13" if code == "necb2020" else "8.4.5.13",
                                  election["article"])
                    self.assertEqual(
                        elected == "gas", bool(result.model.getCoilHeatingGass()))
                    self.assertTrue(result.model.getCoilHeatingElectrics()
                                    if elected == "electric"
                                    else result.model.getCoilHeatingGass())

    def test_missing_and_non_hp_primary_do_not_invent_a_heat_pump(self):
        from btap.modeling.hvac import classify

        for primary, supplemental, heated, hp in (
                ("dx", None, True, True),
                ("gas", None, True, False),
                ("gas", "Electricity", True, False),
                (None, "Electricity", True, False),
                (None, None, False, False)):
            with self.subTest(primary=primary, supplemental=supplemental):
                model, zone, unit = self.unitary(
                    primary=primary, supplemental=supplemental)
                group = next(g for g in classify.characterize(model)["zone_groups"]
                             if g["zones"] == [zone.nameString()])
                self.assertEqual(heated, group["heated"])
                self.assertEqual(hp, group["heat_pump"])
                self.assertEqual([], group["unclassified_conditioning"])
                run = _annual_from_sql(model, [
                    (classify.COIL_VARIABLE, "Unitary primary", 80)])
                self.assertEqual(hp, run.proposed_annual_data is not None)
                self.assertEqual(hp, bool(model.getOutputVariables()))

    def test_unsupported_unitary_child_is_disclosed_not_guessed(self):
        from btap.modeling.hvac import classify

        model, zone, unit = self.unitary(primary="unsupported", supplemental=None)
        group = next(g for g in classify.characterize(model)["zone_groups"]
                     if g["zones"] == [zone.nameString()])
        self.assertEqual(["OS_Coil_UserDefined"], group["unclassified_conditioning"])
        self.assertEqual([], group["heating_energy_types"])
        self.assertFalse(group["heat_pump"])
        self.assertEqual({}, classify.heating_election_inventory(model)["zones"])

    def test_ideal_loads_stays_unclassified_without_an_invented_fuel(self):
        import openstudio

        from btap._compat import opt
        from btap.modeling.hvac import classify
        from tests.necb.hvac_helpers import load_fixture

        model = load_fixture()
        zone = opt(model.getThermalZoneByName("Thermal Zone 1"))
        self.assertTrue(openstudio.model.ZoneHVACIdealLoadsAirSystem(
            model).addToThermalZone(zone))
        group = next(g for g in classify.characterize(model)["zone_groups"]
                     if g["zones"] == [zone.nameString()])
        self.assertEqual([], group["heating_energy_types"])
        self.assertEqual(["OS_ZoneHVAC_IdealLoadsAirSystem"],
                         group["unclassified_conditioning"])
        self.assertEqual({}, classify.heating_election_inventory(model)["zones"])

    def test_air_loop_unitary_requests_coils_without_a_zonal_entry(self):
        import openstudio

        from btap.modeling.hvac import classify

        model, zone, unit = self.unitary()
        unit.removeFromThermalZone()
        loop = openstudio.model.AirLoopHVAC(model)
        loop.setName("Air-loop unitary")
        self.assertTrue(loop.addBranchForZone(zone))
        self.assertTrue(unit.addToNode(loop.supplyInletNode()))
        run = _annual_from_sql(model, [
            (classify.COIL_VARIABLE, "Unitary primary", 80),
            (classify.COIL_VARIABLE, "Unitary supplemental", 5)])
        self.assertEqual({}, run.state["heating_election_inventory"]["zones"])
        self.assertEqual(
            {"Air-loop unitary": {"hp_j": 80e9,
                                  "aux": [{"fuel": "NaturalGas", "j": 5e9}]}},
            run.proposed_annual_data["loops"])
        self.assertEqual(
            [(classify.COIL_VARIABLE, "*", "RunPeriod")],
            [(v.variableName(), v.keyValue(), v.reportingFrequency())
             for v in model.getOutputVariables()])

    def test_including_radiant_heat_can_fail_the_threshold_and_keep_the_proxy(self):
        from btap.codes.necb import hvac
        from btap.modeling.hvac import classify

        for code in ("necb2020", "necb2025"):
            with self.subTest(code=code):
                model, zone, unit = self.unitary()
                radiator = _radiant(model, zone, "electric")
                run = _annual_from_sql(model, [
                    (classify.COIL_VARIABLE, "Unitary primary", 33),
                    (classify.COIL_VARIABLE, "Unitary supplemental", 1),
                    (classify.RADIANT_VARIABLE, radiator.nameString(), 66)])
                result = hvac.reference_hvac(
                    model, code=code, building={"storeys": 2}, audit=run.audit,
                    proposed_annual=run.proposed_annual_data)
                failure, = [e for e in run.audit.entries
                            if "NOT above" in e["action"]]
                self.assertEqual(100.0, failure["inputs"]["total_gj"])
                self.assertEqual(0.33, failure["inputs"]["share"])
                self.assertEqual(["gas"], [a.energy_type for a in result.assignments])
                self.assertFalse(any("ELECTED" in e["action"]
                                     for e in run.audit.entries))


@needs_sdk
class TestTheInventory(unittest.TestCase):

    def test_hot_water_terminals_on_a_heat_pump_plant_name_it(self):
        from btap.modeling.hvac import classify
        inv = classify.heating_election_inventory(_built('vav-hw-hwbb-awhp-gasbu-scrollchiller'))
        self.assertEqual(['Heat Pump Hot Water Loop'], list(inv['plants']))
        self.assertEqual([{'name': 'Backup Boiler', 'fuel': 'NaturalGas'}],
                         inv['plants']['Heat Pump Hot Water Loop']['aux'])
        zone_entries = [e for es in inv['zones'].values() for e in es]
        loop_aux = [a for e in inv['loops'].values() for a in e['aux']]
        self.assertTrue(zone_entries and loop_aux)
        for e in zone_entries + loop_aux:
            self.assertEqual('Heat Pump Hot Water Loop', e.get('plant'), e)

    def test_a_boiler_plant_is_not_one(self):
        from btap.modeling.hvac import classify
        inv = classify.heating_election_inventory(_built('vav-hw-hwbb-gasboiler-scrollchiller'))
        self.assertEqual({}, inv['plants'])
        self.assertFalse(any('plant' in e for es in inv['zones'].values() for e in es))


@needs_sdk
class TestTheSplit(unittest.TestCase):
    """The arithmetic, with the run-period sums controlled (no simulation)."""

    def run_split(self, system, sums):
        from btap.audit import AuditLog
        from btap.codes.necb import path
        from btap.modeling.hvac import classify
        model = _built(system)
        inv = classify.heating_election_inventory(model)
        with mock.patch.object(path.runner, 'run_period_sums',
                               side_effect=lambda _m, variable: sums.get(variable, {})):
            return inv, path._heating_election_data(model, inv, AuditLog())

    def test_each_terminal_is_split_by_the_plants_own_shares(self):
        from btap.modeling.hvac import classify
        inv = classify.heating_election_inventory(_built('bb-hwbb-awhp-gasbu'))
        names = [e['name'].upper() for es in inv['zones'].values() for e in es]
        sums = {classify.BASEBOARD_VARIABLE: {n: 10e9 for n in names},          # 10 GJ each
                classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 30e9},
                classify.BOILER_VARIABLE: {'BACKUP BOILER': 10e9}}           # 75% / 25%
        _, data = self.run_split('bb-hwbb-awhp-gasbu', sums)
        for zone, entries in data['zones'].items():
            with self.subTest(zone=zone):
                by_role = {(e['role'], e['fuel']): e['j'] for e in entries}
                self.assertEqual({('hp', 'Electricity'), ('aux', 'NaturalGas')}, set(by_role))
                self.assertAlmostEqual(7.5e9, by_role[('hp', 'Electricity')])
                self.assertAlmostEqual(2.5e9, by_role[('aux', 'NaturalGas')])

    def test_an_air_loop_coil_on_the_plant_adds_to_the_loop_heat_pump(self):
        from btap.modeling.hvac import classify
        inv = classify.heating_election_inventory(_built('vav-hw-hwbb-awhp-gasbu-scrollchiller'))
        loop_coils = [a['name'].upper() for e in inv['loops'].values() for a in e['aux']]
        sums = {classify.COIL_VARIABLE: {n: 8e9 for n in loop_coils},
                classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 1e9},
                classify.BOILER_VARIABLE: {'BACKUP BOILER': 1e9}}            # 50% / 50%
        _, data = self.run_split('vav-hw-hwbb-awhp-gasbu-scrollchiller', sums)
        loop = next(iter(data['loops'].values()))
        self.assertAlmostEqual(4e9 * len(loop_coils), loop['hp_j'])
        self.assertEqual([('NaturalGas', 4e9)] * len(loop_coils),
                         [(a['fuel'], a['j']) for a in loop['aux']])

    def test_a_plant_that_delivered_nothing_is_left_unsplit(self):
        from btap.modeling.hvac import classify
        _, data = self.run_split('bb-hwbb-awhp-gasbu', {classify.BASEBOARD_VARIABLE: {}})
        for entries in data['zones'].values():
            self.assertEqual(['aux'], [e['role'] for e in entries])


@needs_sdk
class TestTheElectionPoolsThePlantsBlocks(unittest.TestCase):
    """(g)(i): "the thermal blocks ... served by that heat pump" — ALL of them.
    Fable's case: one air-to-water plant on five blocks plus an electric
    baseboard in Zone 1. Per block, Zones 2-5 elected gas at a 40% share; pooled
    over the plant's five blocks the share is 25%, under the 33% proviso, so
    the clause elects nothing and the structural proxy decides."""

    def selection(self, sums):
        import openstudio

        from btap._compat import sorted_by_name
        from btap.audit import AuditLog
        from btap.codes.necb import hvac, path
        from btap.modeling.hvac import classify
        model = _built('bb-hwbb-awhp-gasbu')
        zone1 = sorted_by_name(model.getThermalZones())[0]
        extra = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
        extra.setName('Zone 1 Electric Baseboard')
        extra.addToThermalZone(zone1)
        inv = classify.heating_election_inventory(model)
        with mock.patch.object(path.runner, 'run_period_sums',
                               side_effect=lambda _m, variable: sums(inv).get(variable, {})):
            data = path._heating_election_data(model, inv, AuditLog())
        audit = AuditLog()
        hvac.reference_hvac(model, code='necb2020', audit=audit, proposed_annual=data)
        return data, audit

    @staticmethod
    def mixed(inv):
        from btap.modeling.hvac import classify
        water = [e['name'].upper() for es in inv['zones'].values() for e in es if e.get('plant')]
        return {classify.BASEBOARD_VARIABLE: {**{n: 10e9 for n in water},
                                              'ZONE 1 ELECTRIC BASEBOARD': 30e9},
                classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 4e9},
                classify.BOILER_VARIABLE: {'BACKUP BOILER': 6e9}}          # 40% / 60%

    def test_the_plant_names_all_five_blocks(self):
        data, _ = self.selection(self.mixed)
        self.assertEqual(5, len(data['plant_members']['Heat Pump Hot Water Loop']['zones']))

    def test_pooled_below_the_proviso_no_block_elects(self):
        _, audit = self.selection(self.mixed)
        elected = [e for e in audit.entries if 'ELECTED' in e['action']]
        refused = [e for e in audit.entries if 'NOT above' in e['action']]
        self.assertEqual([], elected, 'no block may elect: the pooled share is 25%')
        self.assertEqual(1, len(refused), 'ONE decision for the plant, not one per block')
        for e in refused:
            self.assertIn('25.0%', e['action'], e['action'])


    def test_above_the_proviso_the_plant_elects_ONCE(self):
        def strong(inv):
            from btap.modeling.hvac import classify
            water = [e['name'].upper() for es in inv['zones'].values() for e in es if e.get('plant')]
            return {classify.BASEBOARD_VARIABLE: {**{n: 10e9 for n in water},
                                                  'ZONE 1 ELECTRIC BASEBOARD': 1e9},
                    classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 9e9},
                    classify.BOILER_VARIABLE: {'BACKUP BOILER': 1e9}}      # 90% / 10%
        _, audit = self.selection(strong)
        elected = [e for e in audit.entries if 'ELECTED' in e['action']]
        self.assertEqual(1, len(elected), [e['action'] for e in elected])
        self.assertIn('NaturalGas', elected[0]['action'])


@needs_sdk
class TestAnAirLoopMemberPoolsWithTheRest(unittest.TestCase):
    """Fable's re-review: a group whose only link to the plant is its air-loop
    coil got a different scope from the plant's baseboard groups. Hot-water
    rooftop units on zones 1-2 (an air-handler coil on the plant and NO zone
    terminal on it) and baseboards on zones 3-5 share one heat-pump plant;
    every group must get the same five-zone scope. (A VAV layout cannot
    witness this: its reheat coils already make its zones members.)"""

    def test_every_group_on_the_plant_gets_the_same_scope(self):
        from btap import modeling
        from btap._compat import sorted_by_name
        from btap.audit import AuditLog
        from btap.codes.necb import path
        from btap.codes.necb.hvac import reference
        from btap.modeling.hvac import classify
        from tests.support import load_fixture
        model = load_fixture()
        zones = sorted_by_name(model.getThermalZones())
        modeling.build_system(model, 'psz-hw-gasboiler-perzone', zones[:2],
                              config={'hw_source': 'awhp', 'boiler_fuel': 'NaturalGas'})
        modeling.build_system(model, 'bb-hwbb-awhp-gasbu', zones[2:])
        inv = classify.heating_election_inventory(model)
        self.assertEqual(1, len(inv['plants']), 'precondition: the two systems share one plant')
        linked_only_by_loop = {z.nameString() for z in zones[:2]}
        self.assertFalse(linked_only_by_loop & set(inv['zones']),
                         'precondition: zones 1-2 have no zone terminal on the plant')
        names = {classify.BASEBOARD_VARIABLE: {e['name'].upper(): 5e9 for es in inv['zones'].values()
                                               for e in es if e['variable'] == classify.BASEBOARD_VARIABLE},
                 classify.COIL_VARIABLE: {a['name'].upper(): 5e9 for e in inv['loops'].values() for a in e['aux']},
                 classify.PLANT_HEAT_PUMP_VARIABLE: {'AIR-TO-WATER HEAT PUMP': 5e9},
                 classify.BOILER_VARIABLE: {'BACKUP BOILER': 5e9}}
        with mock.patch.object(path.runner, 'run_period_sums',
                               side_effect=lambda _m, variable: names.get(variable, {})):
            data = path._heating_election_data(model, inv, AuditLog())
        facts = modeling.characterize(model, audit=None)
        scopes = {tuple(sorted(reference._election_scope(g, facts, data)[1])) for g in facts['zone_groups']}
        self.assertEqual({tuple(sorted(z.nameString() for z in zones))}, scopes)


class TestTwoPlantsSharingABlockPoolTransitively(unittest.TestCase):
    """Two plants that share a block form one pool, the same whichever block
    asks and in whatever order the plants are listed."""

    def test_the_scope_is_symmetric_and_order_independent(self):
        from btap.codes.necb.hvac import reference
        for order in ((('P1', ['X', 'Y']), ('P2', ['Y', 'Z'])),
                      (('P2', ['Y', 'Z']), ('P1', ['X', 'Y']))):
            annual = {'plant_members': {name: {'zones': zones, 'loops': []} for name, zones in order}}
            for block in ('X', 'Y', 'Z'):
                with self.subTest(order=[o[0] for o in order], block=block):
                    _, scope, _ = reference._election_scope({'zones': [block]}, {}, annual)
                    self.assertEqual(['X', 'Y', 'Z'], sorted(scope))


@needs_sdk
class TestAPlantWithAnUnmeasuredSourceIsNotSplit(unittest.TestCase):
    """Anything on the supply side that is not the measured heat pump, a boiler
    or a passive part could add heat that would be attributed pro rata to the
    heat pump and boiler, or read as 0 J. Such a plant is not split, and the
    election behaves as it did before (prepare_annual requests nothing)."""

    def add_and_check(self, make):
        import types

        from btap.codes.necb import path
        from btap.modeling.hvac import classify
        model = _built('bb-hwbb-awhp-gasbu')
        loop = next(pl for pl in model.getPlantLoops() if pl.nameString() == 'Heat Pump Hot Water Loop')
        loop.addSupplyBranchForComponent(make(model))
        inv = classify.heating_election_inventory(model)
        self.assertEqual({}, inv['plants'])
        self.assertFalse(any('plant' in e for es in inv['zones'].values() for e in es))
        run = types.SimpleNamespace(proposed=model, report={"proposed": {}}, state={})
        asked = []
        with mock.patch.object(path.runner, 'request_run_period_variables',
                               side_effect=lambda _m, variables: asked.extend(variables)):
            path.prepare_annual(run)
        self.assertEqual([], asked)

    def test_district_heat(self):
        import openstudio
        self.add_and_check(openstudio.model.DistrictHeatingWater)

    def test_a_water_heater(self):
        import openstudio
        self.add_and_check(openstudio.model.WaterHeaterMixed)

    def test_a_fuel_fired_heat_pump(self):
        import openstudio
        self.add_and_check(openstudio.model.HeatPumpAirToWaterFuelFiredHeating)

    def test_a_fluid_to_fluid_heat_exchanger(self):
        import openstudio
        self.add_and_check(openstudio.model.HeatExchangerFluidToFluid)


@needs_sdk
class TestPrepareAnnualAsksForThem(unittest.TestCase):
    """The call site: without this, nothing is requested and the election
    never runs on an annual run, which is the defect."""

    def prepare(self, system):
        import types

        from btap.codes.necb import path
        run = types.SimpleNamespace(proposed=_built(system), report={"proposed": {}}, state={})
        asked = []
        with mock.patch.object(path.runner, 'request_run_period_variables',
                               side_effect=lambda _m, variables: asked.extend(variables)):
            path.prepare_annual(run)
        return run, asked

    def test_a_heat_pump_hot_water_plant_requests_the_plant_sums(self):
        from btap.modeling.hvac import classify
        run, asked = self.prepare('bb-hwbb-awhp-gasbu')
        self.assertIsNotNone(run.state["heating_election_inventory"])
        self.assertIn(classify.PLANT_HEAT_PUMP_VARIABLE, asked)
        self.assertIn(classify.BOILER_VARIABLE, asked)

    def test_a_boiler_only_building_requests_nothing(self):
        run, asked = self.prepare('bb-hwbb-gasboiler')
        self.assertIsNone(run.state["heating_election_inventory"])
        self.assertEqual([], asked)


@needs_sdk
class TestTheElectionSeesVrfTerminals(unittest.TestCase):
    """#303: a VRF terminal's DX heating coil and its supplemental coil were
    absent from the inventory, so an all-VRF proposed requested nothing and
    never ran the 8.4.x.13.(2)(g) election, and a DOAS+VRF proposed weighed
    only the DOAS coils."""

    prepare = TestPrepareAnnualAsksForThem.prepare

    def test_both_coils_of_every_vrf_terminal_reach_the_election(self):
        from btap.audit import AuditLog
        from btap.codes.necb import path
        from btap.modeling.hvac import classify
        run, asked = self.prepare('doas-vrf-ccashp-elecsupp')
        inv = run.state["heating_election_inventory"]
        self.assertIn(classify.COIL_VARIABLE, asked)
        terminals = run.proposed.getZoneHVACTerminalUnitVariableRefrigerantFlows()
        self.assertTrue(terminals)
        expected = {}
        for t in terminals:
            zone = t.thermalZone().get().nameString()
            expected.setdefault(zone, set()).update({
                (t.heatingCoil().get().nameString(), 'hp', 'Electricity'),
                (t.supplementalHeatingCoil().get().nameString(), 'aux', 'Electricity')})
        self.assertEqual(expected, {
            zone: {(e['name'], e['role'], e['fuel']) for e in entries}
            for zone, entries in inv['zones'].items()})

        sums = {classify.COIL_VARIABLE: {
            e['name'].upper(): (9e9 if e['role'] == 'hp' else 1e9)
            for es in inv['zones'].values() for e in es}}
        with mock.patch.object(path.runner, 'run_period_sums',
                               side_effect=lambda _m, v: sums.get(v, {})):
            data = path._heating_election_data(run.proposed, inv, AuditLog())
        for zone in expected:
            with self.subTest(zone=zone):
                self.assertEqual(
                    sorted([('aux', 1e9), ('hp', 9e9)] * (len(expected[zone]) // 2)),
                    sorted((e['role'], e['j']) for e in data['zones'][zone]))

    def test_an_all_vrf_building_requests_the_coil_sums(self):
        from btap.modeling.hvac import classify
        run, asked = self.prepare('vrf')
        self.assertIsNotNone(run.state["heating_election_inventory"])
        self.assertIn(classify.COIL_VARIABLE, asked)


if __name__ == "__main__":
    unittest.main()
