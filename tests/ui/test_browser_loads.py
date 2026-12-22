from __future__ import annotations

import importlib.util
import os
import threading
import unittest
from pathlib import Path
from wsgiref.simple_server import make_server

from btap.ui.catalog import get_object_type
from btap.ui.models import ModelSessions
from btap.ui.server import create_app

_E2E_ENABLED = (
    os.environ.get("BTAP_UI_E2E") == "1"
    and importlib.util.find_spec("playwright") is not None
    and importlib.util.find_spec("openstudio") is not None
)


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _field_id(object_type, name):
    return next(
        field["id"]
        for field in get_object_type(object_type)["fields"]
        if field["name"] == name
    )


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserLoads(unittest.TestCase):
    def test_load_definitions_instances_validation_undo_and_round_trip(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        model = openstudio.model.Model()
        original_schedule = openstudio.model.ScheduleRuleset(model)
        original_schedule.setName("UI original load schedule")
        alternate_schedule = openstudio.model.ScheduleRuleset(model)
        alternate_schedule.setName("UI alternate load schedule")

        definition = openstudio.model.LightsDefinition(model)
        definition.setName("UI shared lighting definition")
        self.assertTrue(definition.setLightingLevel(100.0))
        self.assertTrue(definition.setFractionRadiant(0.2))
        self.assertTrue(definition.setFractionVisible(0.3))
        first = openstudio.model.Lights(definition)
        first.setName("UI lighting instance A")
        self.assertTrue(first.setSchedule(original_schedule))
        second = openstudio.model.Lights(definition)
        second.setName("UI lighting instance B")
        self.assertTrue(second.setSchedule(original_schedule))

        definition_handle = str(definition.handle())
        first_handle = str(first.handle())
        second_handle = str(second.handle())
        original_schedule_handle = str(original_schedule.handle())
        alternate_schedule_handle = str(alternate_schedule.handle())
        definition_mode = _field_id(
            "Lights:Definition", "Design Level Calculation Method"
        )
        area_power = _field_id("Lights:Definition", "Watts per Space Floor Area")
        fraction_radiant = _field_id("Lights:Definition", "Fraction Radiant")
        fraction_visible = _field_id("Lights:Definition", "Fraction Visible")
        instance_definition = _field_id("Lights", "Lights Definition Name")
        instance_schedule = _field_id("Lights", "Schedule Name")

        model_path = Path(__file__).with_name(".w4-loads-input.osm")
        round_trip_path = Path(__file__).with_name(".w4-loads-round-trip.osm")
        self.addCleanup(lambda: model_path.unlink(missing_ok=True))
        self.addCleanup(lambda: round_trip_path.unlink(missing_ok=True))
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))

        sessions = ModelSessions()
        web = make_server("127.0.0.1", 0, create_app(sessions))
        web_thread = threading.Thread(target=web.serve_forever, daemon=True)
        web_thread.start()
        self.addCleanup(_stop_server, web, web_thread)

        page_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{web.server_port}")
            page.locator("#model-file").set_input_files(str(model_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded")

            page.locator('.browser-group-toggle[data-group="loads"]').click()
            page.locator(
                '.browser-type[data-object-type="Lights:Definition"]'
            ).click()
            page.locator("#object-list").get_by_role(
                "button", name="UI shared lighting definition", exact=True
            ).click()
            card = page.locator(
                '.section-card[data-object-type="Lights:Definition"]'
            )
            expect(card.locator(".object-usage")).to_contain_text(
                "Shared by 2 model objects"
            )

            card.locator(f'select[data-field-id="{definition_mode}"]').select_option(
                "Watts/Area"
            )
            expect(
                card.locator('.field[data-load-calculation-mode="Watts/Area"]')
            ).to_be_visible()
            expect(
                card.locator('.field[data-load-calculation-mode="LightingLevel"]')
            ).to_be_hidden()
            expect(
                card.locator('.field[data-load-calculation-mode="Watts/Person"]')
            ).to_be_hidden()
            card.locator(f'input[data-field-id="{area_power}"]').fill("8.5")
            card.locator(f'input[data-field-id="{fraction_radiant}"]').fill("0.45")
            card.get_by_role("button", name="Save changes").click()
            expect(card.locator(f'select[data-field-id="{definition_mode}"]')).to_have_value(
                "Watts/Area"
            )

            def read_object(handle):
                return page.evaluate(
                    """async (handle) => {
                      const sessionId = sessionStorage.getItem("btapUiSession");
                      const response = await fetch(
                        `/api/models/${sessionId}/objects/${encodeURIComponent(handle)}`
                      );
                      return response.json();
                    }""",
                    handle,
                )

            first_object = read_object(first_handle)
            second_object = read_object(second_handle)
            self.assertEqual(
                first_object["reference_links"][instance_definition]["handle"],
                definition_handle,
            )
            self.assertEqual(
                second_object["reference_links"][instance_definition]["handle"],
                definition_handle,
            )

            card.locator(f'input[data-field-id="{fraction_visible}"]').fill("1.01")
            card.get_by_role("button", name="Save changes").click()
            expect(page.locator("#toast")).to_contain_text("above its maximum")
            saved_definition = read_object(definition_handle)
            self.assertEqual(saved_definition["values"][fraction_visible], "0.3")

            invalid_units = page.evaluate(
                """async ({handle, fieldId}) => {
                  const sessionId = sessionStorage.getItem("btapUiSession");
                  const response = await fetch(`/api/models/${sessionId}/commands`, {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({
                      type: "set_field",
                      handle,
                      field_id: fieldId,
                      value: 120,
                      units: "BTU",
                    }),
                  });
                  return {status: response.status, body: await response.json()};
                }""",
                {"handle": definition_handle, "fieldId": area_power},
            )
            self.assertEqual(invalid_units["status"], 400)
            self.assertIn("units must be SI or IP", invalid_units["body"]["error"])
            self.assertEqual(read_object(definition_handle)["values"][area_power], "8.5")

            page.locator(
                '.browser-type[data-object-type="Lights"]'
            ).click()
            page.locator("#object-list").get_by_role(
                "button", name="UI lighting instance A", exact=True
            ).click()
            instance_card = page.locator('.section-card[data-object-type="Lights"]')
            schedule = instance_card.locator(
                f'select[data-field-id="{instance_schedule}"]'
            )
            schedule.select_option(alternate_schedule_handle)
            instance_card.get_by_role("button", name="Save changes").click()
            first_object = read_object(first_handle)
            second_object = read_object(second_handle)
            self.assertEqual(
                first_object["reference_links"][instance_schedule]["handle"],
                alternate_schedule_handle,
            )
            self.assertEqual(
                second_object["reference_links"][instance_schedule]["handle"],
                original_schedule_handle,
            )

            page.get_by_role("button", name="Undo").click()
            first_object = read_object(first_handle)
            self.assertEqual(
                first_object["reference_links"][instance_schedule]["handle"],
                original_schedule_handle,
            )
            expect(
                instance_card.locator(f'select[data-field-id="{instance_schedule}"]')
            ).to_have_value(original_schedule_handle)

            schedule = instance_card.locator(
                f'select[data-field-id="{instance_schedule}"]'
            )
            schedule.select_option(alternate_schedule_handle)
            instance_card.get_by_role("button", name="Save changes").click()
            with page.expect_download() as download_info:
                page.get_by_role("button", name="Download OSM").click()
            download_info.value.save_as(str(round_trip_path))
            page.locator("#model-file").set_input_files(str(round_trip_path))
            page.locator("#upload").click()
            expect(page.locator("#model-state")).to_contain_text("Loaded")

            page.locator('.browser-group-toggle[data-group="loads"]').click()
            page.locator(
                '.browser-type[data-object-type="Lights:Definition"]'
            ).click()
            page.locator("#object-list").get_by_role(
                "button", name="UI shared lighting definition", exact=True
            ).click()
            reopened_definition = page.locator(
                '.section-card[data-object-type="Lights:Definition"]'
            )
            expect(
                reopened_definition.locator(
                    f'select[data-field-id="{definition_mode}"]'
                )
            ).to_have_value("Watts/Area")
            expect(
                reopened_definition.locator(
                    f'input[data-field-id="{area_power}"]'
                )
            ).to_have_value("8.5")
            expect(
                reopened_definition.locator(
                    f'input[data-field-id="{fraction_radiant}"]'
                )
            ).to_have_value("0.45")

            reopened_first = read_object(first_handle)
            reopened_second = read_object(second_handle)
            self.assertEqual(
                reopened_first["reference_links"][instance_definition]["handle"],
                definition_handle,
            )
            self.assertEqual(
                reopened_second["reference_links"][instance_definition]["handle"],
                definition_handle,
            )
            self.assertEqual(
                reopened_first["reference_links"][instance_schedule]["handle"],
                alternate_schedule_handle,
            )
            self.assertEqual(
                reopened_second["reference_links"][instance_schedule]["handle"],
                original_schedule_handle,
            )
            self.assertEqual(page_errors, [])
            browser.close()
