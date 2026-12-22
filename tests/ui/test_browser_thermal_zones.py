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


def _capture_uploaded_sessions(sessions):
    uploaded = []
    create_session = sessions.create

    def capture_session(*args, **kwargs):
        session = create_session(*args, **kwargs)
        uploaded.append(session)
        return session

    sessions.create = capture_session
    return uploaded


def _field_id(object_type, name):
    schema = get_object_type(object_type)
    return next(field["id"] for field in schema["fields"] if field["name"] == name)


def _open_zone_grid(page):
    page.get_by_role("button", name="Thermal zones", exact=True).click()
    page.get_by_role("button", name="Comparison grid", exact=True).click()


def _zone_by_name(model, name):
    return next(
        item for item in model.getThermalZones()
        if item.nameString() == name
    )


@unittest.skipUnless(
    _E2E_ENABLED,
    "Set BTAP_UI_E2E=1 and install Playwright, Chromium and the OpenStudio SDK.",
)
class TestBrowserThermalZones(unittest.TestCase):
    def test_sizing_and_thermostat_edits_undo_and_preserve_other_zone(self):
        import openstudio
        from playwright.sync_api import expect, sync_playwright

        from btap.ui_hvac import HVACAuthoring

        model = openstudio.model.Model()
        target = openstudio.model.ThermalZone(model)
        target.setName("UI thermal target zone")
        other = openstudio.model.ThermalZone(model)
        other.setName("UI thermal untouched zone")

        target_sizing = target.sizingZone()
        other_sizing = other.sizingZone()
        self.assertTrue(target_sizing.setZoneHeatingDesignSupplyAirTemperature(40))
        self.assertTrue(target_sizing.setZoneCoolingDesignSupplyAirTemperature(14))
        self.assertTrue(other_sizing.setZoneHeatingDesignSupplyAirTemperature(42))
        self.assertTrue(other_sizing.setZoneCoolingDesignSupplyAirTemperature(12))

        schedules = {}
        for name, value in (
            ("UI target heating schedule", 20),
            ("UI alternate heating schedule", 21),
            ("UI target cooling schedule", 25),
            ("UI untouched heating schedule", 19),
            ("UI untouched cooling schedule", 26),
        ):
            schedule = openstudio.model.ScheduleConstant(model)
            schedule.setName(name)
            self.assertTrue(schedule.setValue(value))
            schedules[name] = schedule

        target_thermostat = openstudio.model.ThermostatSetpointDualSetpoint(model)
        target_thermostat.setName("UI target thermostat")
        self.assertTrue(
            target_thermostat.setHeatingSetpointTemperatureSchedule(
                schedules["UI target heating schedule"]
            )
        )
        self.assertTrue(
            target_thermostat.setCoolingSetpointTemperatureSchedule(
                schedules["UI target cooling schedule"]
            )
        )
        self.assertTrue(target.setThermostatSetpointDualSetpoint(target_thermostat))

        other_thermostat = openstudio.model.ThermostatSetpointDualSetpoint(model)
        other_thermostat.setName("UI untouched thermostat")
        self.assertTrue(
            other_thermostat.setHeatingSetpointTemperatureSchedule(
                schedules["UI untouched heating schedule"]
            )
        )
        self.assertTrue(
            other_thermostat.setCoolingSetpointTemperatureSchedule(
                schedules["UI untouched cooling schedule"]
            )
        )
        self.assertTrue(other.setThermostatSetpointDualSetpoint(other_thermostat))

        equipment = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
        equipment.setName("UI target zone baseboard")
        self.assertTrue(equipment.addToThermalZone(target))

        schedule_handles = {
            name: str(schedule.handle())
            for name, schedule in schedules.items()
        }
        model_path = Path(__file__).parent / f".thermal-zones-{os.getpid()}.osm"
        self.addCleanup(lambda: model_path.unlink(missing_ok=True))
        self.assertTrue(model.save(openstudio.path(str(model_path)), True))

        sessions = ModelSessions()
        uploaded = _capture_uploaded_sessions(sessions)
        web = make_server(
            "127.0.0.1",
            0,
            create_app(sessions, hvac_authoring=HVACAuthoring()),
        )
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
            expect(page.locator("#model-state")).to_contain_text(
                f"Loaded {model_path.name}"
            )
            _open_zone_grid(page)
            expect(page.locator("#thermal-zones-table tbody tr")).to_have_count(2)

            session_id = uploaded[0].id
            target_zone = _zone_by_name(
                sessions.get(session_id).model, "UI thermal target zone"
            )
            other_zone = _zone_by_name(
                sessions.get(session_id).model, "UI thermal untouched zone"
            )
            target_zone_handle = str(target_zone.handle())
            other_zone_handle = str(other_zone.handle())
            target_sizing_handle = str(target_zone.sizingZone().handle())
            other_sizing_handle = str(other_zone.sizingZone().handle())
            target_thermostat = target_zone.thermostatSetpointDualSetpoint()
            other_thermostat = other_zone.thermostatSetpointDualSetpoint()
            self.assertTrue(target_thermostat.is_initialized())
            self.assertTrue(other_thermostat.is_initialized())
            target_thermostat_handle = str(target_thermostat.get().handle())
            other_thermostat_handle = str(other_thermostat.get().handle())
            target_row = page.locator(
                f'#thermal-zones-table tbody tr[data-zone-handle="{target_zone_handle}"]'
            )
            expect(
                target_row.locator(
                    'button[data-object-type="ZoneHVAC:Baseboard:Convective:Electric"]'
                )
            ).to_be_visible()
            target_row.locator(
                'button[data-object-type="ZoneHVAC:Baseboard:Convective:Electric"]'
            ).click()
            expect(
                page.locator(
                    '.section-card[data-object-type="ZoneHVAC:Baseboard:Convective:Electric"]'
                )
            ).to_be_visible()

            _open_zone_grid(page)
            target_row = page.locator(
                f'#thermal-zones-table tbody tr[data-zone-handle="{target_zone_handle}"]'
            )
            target_row.locator('button[data-object-type="Sizing:Zone"]').first.click()
            sizing_card = page.locator(
                '.section-card[data-object-type="Sizing:Zone"]'
            )
            heating_field = _field_id(
                "Sizing:Zone", "Zone Heating Design Supply Air Temperature"
            )
            heating_input = sizing_card.locator(
                f'input[data-field-id="{heating_field}"]'
            )
            original_heating = heating_input.input_value()
            heating_input.fill("45")
            sizing_card.get_by_role("button", name="Save changes").click()
            expect(page.locator("#toast")).to_contain_text("Changes saved")
            self.assertEqual(
                float(sessions.read_object(
                    session_id, target_sizing_handle
                )["values"][heating_field]),
                45,
            )
            self.assertEqual(
                float(sessions.read_object(
                    session_id, other_sizing_handle
                )["values"][heating_field]),
                42,
            )

            page.get_by_role("button", name="Undo").click()
            expect(heating_input).to_have_value(original_heating)
            _open_zone_grid(page)
            target_row = page.locator(
                f'#thermal-zones-table tbody tr[data-zone-handle="{target_zone_handle}"]'
            )
            target_row.locator('button[data-object-type="ThermostatSetpoint:DualSetpoint"]').click()

            thermostat_card = page.locator(
                '.section-card[data-object-type="ThermostatSetpoint:DualSetpoint"]'
            )
            heating_schedule_field = _field_id(
                "ThermostatSetpoint:DualSetpoint",
                "Heating Setpoint Temperature Schedule Name",
            )
            heating_schedule = thermostat_card.locator(
                f'select[data-field-id="{heating_schedule_field}"]'
            )
            original_schedule_handle = schedule_handles["UI target heating schedule"]
            alternate_schedule_handle = schedule_handles["UI alternate heating schedule"]
            expect(heating_schedule).to_have_value(original_schedule_handle)
            heating_schedule.select_option(alternate_schedule_handle)
            thermostat_card.get_by_role("button", name="Save changes").click()
            expect(page.locator("#toast")).to_contain_text("Changes saved")

            def heating_schedule_reference(handle):
                result = sessions.read_object(session_id, handle)
                return result["reference_links"][heating_schedule_field]["handle"]

            self.assertEqual(
                heating_schedule_reference(target_thermostat_handle),
                alternate_schedule_handle,
            )
            self.assertEqual(
                heating_schedule_reference(other_thermostat_handle),
                schedule_handles["UI untouched heating schedule"],
            )

            page.get_by_role("button", name="Undo").click()
            expect(heating_schedule).to_have_value(original_schedule_handle)
            _open_zone_grid(page)
            target_row = page.locator(
                f'#thermal-zones-table tbody tr[data-zone-handle="{target_zone_handle}"]'
            )
            target_row.locator('button[data-object-type="ThermostatSetpoint:DualSetpoint"]').click()
            expect(
                page.locator(
                    f'.section-card[data-object-type="ThermostatSetpoint:DualSetpoint"] '
                    f'select[data-field-id="{heating_schedule_field}"]'
                )
            ).to_have_value(original_schedule_handle)
            self.assertEqual(
                heating_schedule_reference(target_thermostat_handle),
                original_schedule_handle,
            )
            self.assertEqual(
                float(sessions.read_object(
                    session_id, other_sizing_handle
                )["values"][heating_field]),
                42,
            )
            self.assertEqual(page_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
