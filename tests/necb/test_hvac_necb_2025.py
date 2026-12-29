"""NECB 2025: same reference-rule VALUES as 2020 but the performance path moved
from Subsection 8.4.4 to 8.4.5 (verified via the codes MCP edition diff). Selections
must be identical across editions while citations carry the 2025 article numbers.
Efficiencies are native 2025 (necb2025/efficiencies.json, transcribed from Tables
5.2.12.1.-K/-N/-O/-A): chillers/boilers/furnaces/unitary-AC/HP cooling ladders are
verified identical to 2020; the real change is split-system HP heating HSPF 7.4 -> 7.8."""

from __future__ import annotations

import unittest

import btap.modeling as modeling
from btap._compat import sorted_by_name
from btap.codes.necb import hvac
from tests.necb.hvac_helpers import load_fixture, sorted_zones
from tests.support import needs_sdk


def group(zones=None, heated=True, cooled=True, heat_fuels=None,
          heat_pump=False, cooling_kw=10.0):
    return {'zones': zones or ['Z1'], 'air_loop': 'L1', 'family': None,
            'catalog_name': None, 'family_guess': None,
            'heated': heated, 'cooled': cooled,
            'heating_energy_types': ['NaturalGas'] if heat_fuels is None else heat_fuels,
            'cooling_energy_types': ['Electricity'] if cooled else [],
            'heat_pump': heat_pump,
            'terminal_type': 'none', 'design_cooling_kw': cooling_kw, 'evidence': []}


def _selection_records(zone_types):
    types = {
        'Office - enclosed': ('Office enclosed <= 25 m2', 'General Area'),
        'Data centre': ('Computer/Server room-sch-A', 'Wildcard'),
        'Warehouse - med/blk': (
            'Warehouse storage area medium to bulky palletized items', 'Warehouse Area'),
        'Multi-unit residential': (
            'Dwelling units general', 'Residential/Accomodation Area'),
    }
    return {
        zone: [{
            'space': f'{zone} space',
            'building_type': 'Space Function',
            'space_type': types[label][0],
            'catalog_category': types[label][1],
            'floor_area_m2': 100.0,
        }]
        for zone, label in zone_types.items()
    }


def select(groups, zone_types, storeys=1, code='necb2025'):
    return hvac.select_reference_systems(
        facts={'built_by_gem': False, 'zone_groups': groups, 'plants': [],
               'purchased_energy': {'heating': False, 'cooling': False}},
        building={'storeys': storeys,
                  'zone_space_types': _selection_records(zone_types)}, code=code)


@needs_sdk
class TestNecb2025(unittest.TestCase):

    # selections are identical across 2020/2025 for a spread of scenarios
    def test_2025_selections_match_2020(self):
        scenarios = [
            ([group()], {'Z1': 'Office - enclosed'}, 2),
            ([group()], {'Z1': 'Office - enclosed'}, 5),
            ([group(cooling_kw=25.0)], {'Z1': 'Data centre'}, 1),
            ([group()], {'Z1': 'Warehouse - med/blk'}, 1),
            ([group(heat_pump=True)], {'Z1': 'Office - enclosed'}, 1),
            ([group(heated=True, cooled=False, cooling_kw=0.0)],
             {'Z1': 'Multi-unit residential'}, 3),
        ]
        for groups, types_, storeys in scenarios:
            a20 = select([dict(g) for g in groups], types_, storeys=storeys, code='necb2020')
            a25 = select([dict(g) for g in groups], types_, storeys=storeys, code='necb2025')
            self.assertEqual([a.reference_system for a in a20],
                             [a.reference_system for a in a25],
                             f'selection diverged for {list(types_.values())[0]} @ {storeys} storeys')
            self.assertEqual([a.catalog_name for a in a20], [a.catalog_name for a in a25])
            self.assertEqual([a.action for a in a20], [a.action for a in a25])

    # 2025 citations carry the renumbered articles (8.4.5.x, Table 8.4.5.7.-A)
    def test_2025_article_renumbering(self):
        a = select([group(heat_pump=True)], {'Z1': 'Office - enclosed'})[0]
        joined = '; '.join(a.articles)
        self.assertRegex(joined, r'8\.4\.5\.7')
        self.assertRegex(joined, r'8\.4\.5\.13')
        self.assertNotRegex(joined, r'8\.4\.4\.\d',
                            '2020 article numbers must not leak into 2025 output')

        rules = hvac.rules('2025')
        self.assertEqual('8.4.5.8.(1)-(2)', rules['oversizing']['article'])
        self.assertEqual('2025', rules['provenance']['edition'])

    # end-to-end reference_hvac at NECB 2025: correct topology, native efficiencies,
    # and NO fallback warning
    def test_reference_hvac_2025_native_efficiencies(self):
        model = load_fixture()
        modeling.build_system(model, 'Baseboard gas boiler', sorted_zones(model))
        types_ = {z.nameString(): 'Office - enclosed' for z in model.getThermalZones()}

        result = hvac.reference_hvac(model, code='necb2025',
                                     building={'storeys': 1, 'zone_types': types_})

        self.assertEqual([3], sorted({a.reference_system for a in result.assignments}))
        self.assertTrue(len(result.model.getAirLoopHVACs()))
        selection = next(e for e in result.audit.entries
                         if e['step'] == 'selection' and e['level'] == 'decision')
        self.assertRegex(selection['article'], r'8\.4\.5')
        self.assertEqual([], [w for w in result.audit.warnings if 'fall back' in w['action']],
                         '2025 efficiencies are native — no fallback warning')

    # Table 5.2.12.1.-A specifies SEER 15 for the small HP cooling class in both editions.
    def test_small_heat_pump_cooling_is_seer_15_in_both_editions(self):
        cops = {}
        for code in ('necb2020', 'necb2025'):
            model = load_fixture()
            modeling.build_system(
                model,
                'PSZ RTU ASHP with Electric and ASHP with Electric Supp. Heat Coils and '
                'Electric Baseboard', sorted_zones(model))
            for c in model.getCoilCoolingDXSingleSpeeds():
                c.setRatedTotalCoolingCapacity(12_000.0)
            for c in model.getCoilHeatingDXSingleSpeeds():
                c.setRatedTotalHeatingCapacity(12_000.0)
            hvac.apply_efficiencies(model, code=code)
            coil = sorted_by_name(model.getCoilCoolingDXSingleSpeeds())[0]
            value = coil.ratedCOP()
            cops[code] = value.get() if hasattr(value, 'is_initialized') else value
        # seer_to_cop_no_fan(15) = -0.0076*225 + 0.3796*15 = 3.984
        self.assertAlmostEqual(3.984, cops['necb2020'], delta=0.01)
        self.assertAlmostEqual(3.984, cops['necb2025'], delta=0.01)
        # heating side unchanged: 7.4 HSPF (Single Package) both editions

    def test_2025_boiler_and_chiller_values_unchanged(self):
        model = load_fixture()
        modeling.build_system(
            model, 'MZ BU RTU Hot Water Heating Coil Scroll Chiller and Hot Water Baseboard',
            sorted_zones(model))
        for b in model.getBoilerHotWaters():
            b.setNominalCapacity(100_000.0)
        for c in model.getChillerElectricEIRs():
            c.setReferenceCapacity(200_000.0)
        hvac.apply_efficiencies(model, code='necb2025')

        primary = next(b for b in model.getBoilerHotWaters() if 'Primary' in b.nameString())
        # -N: AFUE 90, unchanged
        self.assertAlmostEqual(0.90, primary.nominalThermalEfficiency(), delta=1e-6)
        chiller = sorted_by_name(model.getChillerElectricEIRs())[0]
        # -K Path B, unchanged
        self.assertAlmostEqual(3.517 / 0.77927, chiller.referenceCOP(), delta=1e-3)


if __name__ == '__main__':
    unittest.main()


@needs_sdk
class TestReferenceHotWaterReset(unittest.TestCase):
    """D-133: 8.4.x.9.(6)(h) prescribes the reference's hot-water reset
    word for word, and the reference keeps it although terminals are sized at
    the 82 C design water. Checked on the built reference against each
    edition's own `heating_plant.hw_reset`, so the builder default and the
    rule data cannot drift apart unnoticed."""

    def test_reference_boiler_loop_resets_82_to_60_C(self):
        import openstudio

        from btap._compat import opt
        from btap.codes import resolve

        for code in ('necb2020', 'necb2025'):
            with self.subTest(code=code):
                rule = resolve(code).rules('hvac')['heating_plant']['hw_reset']
                model = load_fixture()
                modeling.build_system(model, 'Baseboard gas boiler',
                                      sorted_zones(model))
                types_ = {z.nameString(): 'Office - enclosed'
                          for z in model.getThermalZones()}
                result = hvac.reference_hvac(
                    model, code=code,
                    building={'storeys': 1, 'zone_types': types_})
                loops = [loop for loop in result.model.getPlantLoops()
                         if loop.supplyComponents(
                             openstudio.model.BoilerHotWater.iddObjectType())]
                self.assertTrue(loops, 'the reference must carry a boiler loop')
                for loop in loops:
                    resets = [opt(spm.to_SetpointManagerOutdoorAirReset())
                              for spm in loop.supplyOutletNode().setpointManagers()]
                    resets = [r for r in resets if r is not None]
                    self.assertEqual(1, len(resets), loop.nameString())
                    reset = resets[0]
                    self.assertEqual(
                        (rule['at_oat_c'], rule['supply_c']),
                        ([reset.outdoorLowTemperature(),
                          reset.outdoorHighTemperature()],
                         [reset.setpointatOutdoorLowTemperature(),
                          reset.setpointatOutdoorHighTemperature()]),
                        loop.nameString())
