"""Translation must not depend on a model's internal handle order (#382)."""

import unittest

from tests.support import needs_sdk


def _translate(model):
    from btap.simulation.backends import translate_capturing_advisories

    workspace, _ = translate_capturing_advisories(model)
    return workspace


@needs_sdk
class TestTranslationIsHandleOrderIndependent(unittest.TestCase):
    def test_a_space_list_names_its_spaces_in_name_order(self):
        import openstudio

        model = openstudio.model.Model()
        space_type = openstudio.model.SpaceType(model)
        space_type.setName("Office")
        zone = openstudio.model.ThermalZone(model)
        names = [f"Space {index:02d}" for index in range(12)]
        for name in names:
            space = openstudio.model.Space(model)
            space.setName(name)
            space.setSpaceType(space_type)
            space.setThermalZone(zone)

        workspace = _translate(model)
        space_lists = [
            obj for obj in workspace.getObjectsByType(
                openstudio.IddObjectType("SpaceList"))
            if obj.nameString() == "Office"
        ]
        self.assertEqual(len(space_lists), 1)
        listed = [space_lists[0].getString(index).get()
                  for index in range(1, space_lists[0].numFields())]
        self.assertEqual(listed, names)

    def test_clothing_schedule_shares_the_models_blank_any_number_limits(self):
        import openstudio

        model = openstudio.model.Model()
        space = openstudio.model.Space(model)
        space.setThermalZone(openstudio.model.ThermalZone(model))
        people = openstudio.model.People(openstudio.model.PeopleDefinition(model))
        people.setSpace(space)
        openstudio.model.ScheduleTypeLimits(model).setName("Any Number")
        clothing = openstudio.model.ScheduleRuleset(model)
        clothing.setName("Clothing Schedule")
        self.assertTrue(people.setClothingInsulationSchedule(clothing))

        workspace = _translate(model)
        blanks = [
            limits.nameString() for limits in workspace.getObjectsByType(
                openstudio.IddObjectType("ScheduleTypeLimits"))
            if all(not limits.getString(index).is_initialized()
                   or not limits.getString(index).get()
                   for index in range(1, limits.numFields()))
        ]
        self.assertEqual(blanks, ["Any Number"])
        years = [
            obj for obj in workspace.getObjectsByType(
                openstudio.IddObjectType("Schedule:Year"))
            if obj.nameString() == "Clothing Schedule"
        ]
        self.assertEqual(len(years), 1)
        self.assertEqual(years[0].getString(1).get(), "Any Number")


if __name__ == "__main__":
    unittest.main()
