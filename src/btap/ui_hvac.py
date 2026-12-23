"""Application-layer bridge between the generic UI and BTAP HVAC builders."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from functools import lru_cache
from importlib.resources import files

from btap import modeling
from btap._compat import sorted_by_name

_MAX_PREVIEW_OBJECTS = 200
_MAX_COMPONENT_CHOICES = 500
_MAX_TEMPLATE_ZONES = 100
_PLANT_SHARING_MODES = {"reuse_compatible", "create_new"}
_STRUCTURAL_COMPONENT_TYPES = {
    "AirLoopHVAC:ZoneSplitter",
    "AirLoopHVAC:ZoneMixer",
    "Connector:Splitter",
    "Connector:Mixer",
}
# Terminals the zone dialog can create without further equipment (no coil).
# addBranchForZone(zone) only copies a terminal already on the loop; a loop with
# no zones left would otherwise get a branch with no terminal at all.
_NEW_TERMINAL_TYPES = {
    "AirTerminal:SingleDuct:ConstantVolume:NoReheat":
        lambda model, openstudio: openstudio.model.AirTerminalSingleDuctConstantVolumeNoReheat(
            model, model.alwaysOnDiscreteSchedule()
        ),
}


@lru_cache(maxsize=1)
def _clean_template_manifest() -> dict:
    try:
        raw = files("btap").joinpath("data/ui_hvac_templates.json").read_bytes()
        manifest = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("The packaged clean HVAC template manifest is unavailable") from exc
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise RuntimeError("The packaged clean HVAC template manifest has an unsupported schema")

    systems_data = files("btap.modeling").joinpath(
        "hvac/data/systems.json"
    ).read_bytes()
    plants_data = files("btap.modeling").joinpath(
        "hvac/data/plants.json"
    ).read_bytes()
    from btap.modeling.hvac import sizing_verified

    if hashlib.sha256(systems_data).hexdigest() != manifest.get("catalogue_sha256"):
        raise RuntimeError("The clean HVAC template manifest is stale for systems.json")
    if hashlib.sha256(plants_data).hexdigest() != manifest.get("plants_sha256"):
        raise RuntimeError("The clean HVAC template manifest is stale for plants.json")
    if sizing_verified.shared_row_data_digest() != manifest.get("shared_data_sha256"):
        raise RuntimeError("The clean HVAC template manifest is stale for HVAC data")

    systems = manifest.get("systems")
    if not isinstance(systems, list):
        raise RuntimeError("The clean HVAC template manifest has no systems list")
    ids = [row.get("id") for row in systems if isinstance(row, dict)]
    if len(ids) != len(systems) or any(not isinstance(item, str) for item in ids):
        raise RuntimeError("The clean HVAC template manifest contains an invalid system row")
    if len(ids) != len(set(ids)):
        raise RuntimeError("The clean HVAC template manifest contains duplicate system ids")
    return manifest


class HVACAuthoring:
    """Expose clean, confirmed HVAC template operations to the UI."""

    def templates(self) -> list[dict]:
        rows = {item["id"]: item for item in modeling.systems()}
        result = []
        for approved in _clean_template_manifest()["systems"]:
            row = rows.get(approved["id"])
            if row is None or row["family"] != approved["family"]:
                raise RuntimeError(
                    f"Clean HVAC template {approved['id']} does not match the catalogue"
                )
            result.append({
                "id": row["id"],
                "name": row["display"],
                "family": row["family"],
                "category": row["facets"]["category"],
                "scope": row["facets"]["scope"],
                "facets": row["facets"],
            })
        return sorted(result, key=lambda row: (row["category"], row["name"].casefold()))

    def diagrams(self, model) -> dict:
        result = modeling.model_hvac_diagrams(model, editable=True)
        if result.get("error"):
            raise RuntimeError(f"Unable to render HVAC diagrams: {result['error']}")
        air_loops = iter(sorted_by_name(model.getAirLoopHVACs()))
        plant_loops = iter(sorted_by_name(model.getPlantLoops()))
        for diagram in result["loops"]:
            source = next(air_loops) if diagram["kind"] == "air" else next(plant_loops)
            diagram["handle"] = str(source.handle())
            diagram["name"] = source.nameString()
        result["icon_defs"] = modeling.hvac_icon_defs()
        result["components"] = self.topology_components(model)
        return result

    def type_icons(self) -> dict[str, str]:
        """``{IDD valueName: data-URI}`` for every HVAC object type."""
        return modeling.hvac_type_icons()

    def eligible_zones(self, model) -> list[dict]:
        return [
            {"handle": row["handle"], "name": row["name"]}
            for row in self.zone_eligibility(model, replace_existing=False)
            if row["eligible"]
        ]

    def zone_eligibility(self, model, replace_existing: bool = False) -> list[dict]:
        if not isinstance(replace_existing, bool):
            raise ValueError("replace_existing must be a boolean")
        result = []
        for zone in model.getThermalZones():
            reasons = []
            if not zone.thermostatSetpointDualSetpoint().is_initialized():
                reasons.append("Missing dual-setpoint thermostat")
            air_loop = zone.airLoopHVAC()
            served = air_loop.is_initialized() or bool(zone.equipment())
            if served and not replace_existing:
                reasons.append("Already served; enable explicit HVAC replacement")
            result.append({
                "handle": str(zone.handle()),
                "name": zone.nameString(),
                "eligible": not reasons,
                "reasons": reasons,
                "served": served,
                "air_loop": (
                    {"handle": str(air_loop.get().handle()), "name": air_loop.get().nameString()}
                    if air_loop.is_initialized()
                    else None
                ),
            })
        return sorted(result, key=lambda item: (item["name"].casefold(), item["handle"]))

    def preview(
        self,
        model,
        template_id: str,
        zone_handles: list[str],
        control_zone_handle: str | None = None,
        replace_existing: bool = False,
        plant_sharing: str = "reuse_compatible",
        expected_removed_handles: list[str] | None = None,
    ) -> dict:
        return self._build(
            model, template_id, zone_handles, control_zone_handle, replace_existing,
            plant_sharing, expected_removed_handles,
        )

    def build(
        self,
        model,
        template_id: str,
        zone_handles: list[str],
        control_zone_handle: str | None = None,
        replace_existing: bool = False,
        plant_sharing: str = "reuse_compatible",
        expected_removed_handles: list[str] | None = None,
    ) -> dict:
        return self._build(
            model, template_id, zone_handles, control_zone_handle, replace_existing,
            plant_sharing, expected_removed_handles,
        )

    def plant_loops(self, model) -> list[dict]:
        loops = [
            {"handle": str(loop.handle()), "name": loop.nameString()}
            for loop in model.getPlantLoops()
        ]
        loops.sort(key=lambda item: (item["name"].casefold(), item["handle"]))
        return loops

    def plant_components(self, model) -> list[dict]:
        result = []
        plant_loops = model.getPlantLoops()
        for item in model.objects():
            component = item.to_HVACComponent()
            idd = item.iddObject()
            object_type = idd.name().removeprefix("OS:")
            if (
                not component.is_initialized()
                or item.to_Node().is_initialized()
                or object_type in _STRUCTURAL_COMPONENT_TYPES
                or self._in_plant_loop(plant_loops, item.handle())
            ):
                continue
            name = self._object_name(item, idd) or f"{object_type} ({str(item.handle())[:8]})"
            air_loop = component.get().airLoopHVAC()
            result.append({
                "handle": str(item.handle()),
                "type": object_type,
                "name": name,
                "air_loop": (
                    {"handle": str(air_loop.get().handle()), "name": air_loop.get().nameString()}
                    if air_loop.is_initialized()
                    else None
                ),
            })
            if len(result) > _MAX_COMPONENT_CHOICES:
                raise ValueError(
                    f"Model exceeds the {_MAX_COMPONENT_CHOICES}-component selection limit"
                )
        result.sort(key=lambda item: (item["type"].casefold(), item["name"].casefold(), item["handle"]))
        return result

    def topology_components(self, model) -> list[dict]:
        result = []
        for item in model.objects():
            component = item.to_HVACComponent()
            idd = item.iddObject()
            object_type = idd.name().removeprefix("OS:")
            if not component.is_initialized() or item.to_Node().is_initialized():
                continue
            hvac = component.get()
            air_loop = hvac.airLoopHVAC()
            plant_loop = hvac.plantLoop()
            result.append({
                "handle": str(item.handle()),
                "type": object_type,
                # Splitters and mixers open from their junction in the diagram;
                # the component list and drag-to-plant leave them out.
                "structural": object_type in _STRUCTURAL_COMPONENT_TYPES,
                "name": self._object_name(item, idd) or object_type,
                "air_loop": (
                    {"handle": str(air_loop.get().handle()), "name": air_loop.get().nameString()}
                    if air_loop.is_initialized()
                    else None
                ),
                "plant_loop": (
                    {"handle": str(plant_loop.get().handle()), "name": plant_loop.get().nameString()}
                    if plant_loop.is_initialized()
                    else None
                ),
            })
            if len(result) > _MAX_COMPONENT_CHOICES:
                raise ValueError(
                    f"Model exceeds the {_MAX_COMPONENT_CHOICES}-component selection limit"
                )
        return sorted(
            result,
            key=lambda item: (item["type"].casefold(), item["name"].casefold(), item["handle"]),
        )

    def preview_connection(
        self,
        model,
        plant_loop_handle: str,
        component_handle: str,
        side: str,
    ) -> dict:
        return self._connect(model, plant_loop_handle, component_handle, side)

    def connect(
        self,
        model,
        plant_loop_handle: str,
        component_handle: str,
        side: str,
    ) -> dict:
        return self._connect(model, plant_loop_handle, component_handle, side)

    def air_loops(self, model) -> list[dict]:
        result = []
        for loop in sorted(
            model.getAirLoopHVACs(),
            key=lambda item: (item.nameString().casefold(), str(item.handle())),
        ):
            terminal_types = []
            for zone in loop.thermalZones():
                terminal = zone.airLoopHVACTerminal()
                if terminal.is_initialized():
                    object_type = terminal.get().iddObject().name().removeprefix("OS:")
                    if object_type not in terminal_types:
                        terminal_types.append(object_type)
            result.append({
                "handle": str(loop.handle()),
                "name": loop.nameString(),
                "terminal_types": terminal_types,
            })
        return result

    def air_zones(self, model) -> list[dict]:
        result = []
        for zone in model.getThermalZones():
            loop = zone.airLoopHVAC()
            sizing_zone = zone.sizingZone()
            thermostat = zone.thermostatSetpointDualSetpoint()
            result.append({
                "handle": str(zone.handle()),
                "name": zone.nameString(),
                "air_loop": (
                    {"handle": str(loop.get().handle()), "name": loop.get().nameString()}
                    if loop.is_initialized()
                    else None
                ),
                "equipment": [
                    self._describe(item)
                    for item in zone.equipment()
                ],
                "sizing_zone": self._describe(sizing_zone),
                "heating_sizing": {
                    "input_method": sizing_zone.zoneHeatingDesignSupplyAirTemperatureInputMethod(),
                    "supply_air_temperature": sizing_zone.zoneHeatingDesignSupplyAirTemperature(),
                },
                "cooling_sizing": {
                    "input_method": sizing_zone.zoneCoolingDesignSupplyAirTemperatureInputMethod(),
                    "supply_air_temperature": sizing_zone.zoneCoolingDesignSupplyAirTemperature(),
                },
                "thermostat": (
                    self._describe(thermostat.get())
                    if thermostat.is_initialized()
                    else None
                ),
            })
        return sorted(result, key=lambda item: (item["name"].casefold(), item["handle"]))

    def air_terminals(self, model) -> list[dict]:
        result = []
        for item in model.objects():
            idd = item.iddObject()
            object_type = idd.name().removeprefix("OS:")
            component = item.to_HVACComponent()
            if (
                not object_type.startswith("AirTerminal:")
                or not component.is_initialized()
                or component.get().airLoopHVAC().is_initialized()
                or component.get().containingHVACComponent().is_initialized()
            ):
                continue
            result.append({
                "handle": str(item.handle()),
                "type": object_type,
                "name": self._object_name(item, idd) or object_type,
            })
        return sorted(
            result,
            key=lambda item: (item["type"].casefold(), item["name"].casefold(), item["handle"]),
        )

    def air_supply_nodes(self, model, air_loop_handle: str) -> list[dict]:
        air_loop = self._find_air_loop(model, air_loop_handle)
        result = []
        seen = set()
        for item in air_loop.supplyComponents():
            node = item.to_Node()
            if not node.is_initialized():
                continue
            handle = str(item.handle())
            if handle in seen:
                raise ValueError("AirLoop supply traversal returned duplicate node handles")
            seen.add(handle)
            idd = item.iddObject()
            result.append({
                "handle": handle,
                "name": self._object_name(item, idd) or "Air-loop supply node",
                "order": len(result),
            })
        return result

    def preview_air_zone(
        self,
        model,
        action: str,
        air_loop_handle: str,
        zone_handle: str,
        terminal_handle: str | None = None,
        replace_existing: bool = False,
        expected_removed_handles: list[str] | None = None,
    ) -> dict:
        return self._edit_air_zone(
            model,
            action,
            air_loop_handle,
            zone_handle,
            terminal_handle,
            replace_existing,
            expected_removed_handles,
        )

    def edit_air_zone(
        self,
        model,
        action: str,
        air_loop_handle: str,
        zone_handle: str,
        terminal_handle: str | None = None,
        replace_existing: bool = False,
        expected_removed_handles: list[str] | None = None,
    ) -> dict:
        return self._edit_air_zone(
            model,
            action,
            air_loop_handle,
            zone_handle,
            terminal_handle,
            replace_existing,
            expected_removed_handles,
        )

    def preview_air_zones(self, model, air_loop_handle: str, changes: list[dict]) -> dict:
        return self._edit_air_zones(model, air_loop_handle, changes)

    def edit_air_zones(
        self,
        model,
        air_loop_handle: str,
        changes: list[dict],
        expected_removed_handles: list[str],
        expected_zone_assignments: list[dict],
    ) -> dict:
        return self._edit_air_zones(
            model, air_loop_handle, changes, expected_removed_handles,
            expected_zone_assignments,
        )

    def preview_air_supply(
        self,
        model,
        action: str,
        air_loop_handle: str,
        component_handle: str,
        node_handle: str | None = None,
        expected_removed_handles: list[str] | None = None,
    ) -> dict:
        return self._edit_air_supply(
            model, action, air_loop_handle, component_handle, node_handle,
            expected_removed_handles,
        )

    def edit_air_supply(
        self,
        model,
        action: str,
        air_loop_handle: str,
        component_handle: str,
        node_handle: str | None = None,
        expected_removed_handles: list[str] | None = None,
    ) -> dict:
        return self._edit_air_supply(
            model, action, air_loop_handle, component_handle, node_handle,
            expected_removed_handles,
        )

    def disconnect_plant_component(
        self,
        model,
        plant_loop_handle: str,
        component_handle: str,
        side: str,
        expected_removed_handles: list[str] | None = None,
    ) -> dict:
        if not isinstance(side, str) or side not in {"Supply", "Demand"}:
            raise ValueError("Plant-loop side must be Supply or Demand")
        loop = self._find_plant_loop(model, plant_loop_handle)
        item = self._find_handle(model, component_handle, "HVAC component")
        component = item.to_HVACComponent()
        if not component.is_initialized():
            raise ValueError("The selected object is not HVAC equipment")
        membership = loop.component(item.handle())
        if not membership.is_initialized():
            raise ValueError("The selected component is not attached to this plant loop")
        side_membership = (
            loop.supplyComponent(item.handle())
            if side == "Supply"
            else loop.demandComponent(item.handle())
        )
        if not side_membership.is_initialized():
            raise ValueError(f"The selected component is not on the plant-loop {side.lower()} side")
        straight_component = item.to_StraightComponent()
        if not straight_component.is_initialized():
            raise ValueError("This plant-loop component cannot be disconnected safely")
        before = self._snapshot_objects(model)
        removed = straight_component.get().removeFromLoop()
        remaining = {str(candidate.handle()) for candidate in model.objects()}
        if (
            not removed
            or loop.component(item.handle()).is_initialized()
            or component_handle not in remaining
        ):
            raise ValueError("OpenStudio did not disconnect the component from the plant loop")
        removed_objects = self._removed_objects(before, model)
        self._check_expected_removals(expected_removed_handles, removed_objects)
        return {
            "component": self._describe(item),
            "plant_loop": {"handle": plant_loop_handle, "name": loop.nameString()},
            "side": side,
            "removed_objects": removed_objects,
            "value": f"disconnected:{side}:{item.iddObject().name()}",
            "simulated": False,
        }

    def zone_equipment(self, model, zone_handle: str) -> dict:
        zone = self._find_zone(model, zone_handle)
        equipment_list = self._equipment_list(model, zone)
        equipment = []
        for item in zone.equipment():
            if equipment_list is None:
                raise ValueError("The zone reports equipment without an equipment list")
            equipment.append({
                **self._describe(item),
                "heating_priority": equipment_list.heatingPriority(item),
                "cooling_priority": equipment_list.coolingPriority(item),
            })
        equipment.sort(key=lambda item: (item["name"].casefold(), item["handle"]))
        return {
            "zone": {"handle": zone_handle, "name": zone.nameString()},
            "items": equipment,
        }

    def zone_equipment_options(self, model, zone_handle: str) -> dict:
        zone = self._find_zone(model, zone_handle)
        available = []
        for item in model.objects():
            component = item.to_ZoneHVACComponent()
            if not component.is_initialized():
                continue
            hvac = component.get()
            if hvac.thermalZone().is_initialized():
                continue
            if hvac.containingHVACComponent().is_initialized():
                continue
            plant = hvac.plantLoop()
            available.append({
                **self._describe(item),
                "plant_loop": (
                    {"handle": str(plant.get().handle()), "name": plant.get().nameString()}
                    if plant.is_initialized()
                    else None
                ),
            })
        available.sort(key=lambda row: (row["type"].casefold(), row["name"].casefold()))
        if len(available) > _MAX_COMPONENT_CHOICES:
            raise ValueError(
                f"Model exceeds the {_MAX_COMPONENT_CHOICES}-component selection limit"
            )
        return {
            "zone": {"handle": str(zone.handle()), "name": zone.nameString()},
            "available": available,
            "plant_loops": [
                {"handle": str(loop.handle()), "name": loop.nameString()}
                for loop in sorted_by_name(model.getPlantLoops())
            ],
            "new_types": ["electric_baseboard", "hot_water_baseboard"],
        }

    def preview_zone_equipment(self, model, payload: dict) -> dict:
        return self._edit_zone_equipment(model, payload)

    def edit_zone_equipment(self, model, payload: dict) -> dict:
        return self._edit_zone_equipment(model, payload)

    def _edit_zone_equipment(self, model, payload: dict) -> dict:
        allowed = {
            "action", "zone_handle", "equipment_handle", "equipment_type",
            "plant_loop_handle", "expected_zone_equipment_handles",
        }
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise ValueError("Zone-equipment edit contains unsupported fields")
        action = payload.get("action")
        if action not in {"add", "remove"}:
            raise ValueError("Zone-equipment action must be add or remove")
        zone = self._find_zone(model, payload.get("zone_handle"))
        members = {str(item.handle()): item for item in zone.equipment()}
        assignment = sorted(members)
        expected = payload.get("expected_zone_equipment_handles")
        if expected is not None and (
            not isinstance(expected, list)
            or not all(isinstance(item, str) for item in expected)
            or expected != assignment
        ):
            raise ValueError(
                "Zone equipment changed after preview; preview the edit again"
            )

        before = {str(item.handle()) for item in model.objects()}
        plant_loop = None
        if action == "remove":
            handle = payload.get("equipment_handle")
            if not isinstance(handle, str) or handle not in members:
                raise ValueError("The selected component is not assigned to this zone")
            item = members[handle]
            component = item.to_ZoneHVACComponent()
            if not component.is_initialized():
                raise ValueError("The selected object is not detachable zone equipment")
            component.get().removeFromThermalZone()
            if component.get().thermalZone().is_initialized():
                raise ValueError("OpenStudio did not detach the component from the zone")
            if handle not in {str(candidate.handle()) for candidate in model.objects()}:
                raise ValueError("OpenStudio removed the equipment instead of detaching it")
            result_component = self._describe(item)
            action_message = "disconnected"
        else:
            equipment_handle = payload.get("equipment_handle")
            equipment_type = payload.get("equipment_type")
            if bool(equipment_handle) == bool(equipment_type):
                raise ValueError("Choose one existing component or one new equipment type")
            if equipment_handle:
                item = self._find_handle(model, equipment_handle, "zone HVAC component")
                component = item.to_ZoneHVACComponent()
                if not component.is_initialized():
                    raise ValueError("The selected object is not zone HVAC equipment")
                hvac = component.get()
                if hvac.thermalZone().is_initialized():
                    raise ValueError("The selected component is already attached to a zone")
                if hvac.containingHVACComponent().is_initialized():
                    raise ValueError("The selected component is owned by other HVAC equipment")
                if hvac.plantLoop().is_initialized():
                    plant = hvac.plantLoop().get()
                    plant_loop = {"handle": str(plant.handle()), "name": plant.nameString()}
                if not hvac.addToThermalZone(zone):
                    raise ValueError("OpenStudio refused to attach the component to the zone")
                result_component = self._describe(item)
            elif equipment_type == "electric_baseboard":
                import openstudio

                item = openstudio.model.ZoneHVACBaseboardConvectiveElectric(model)
                item.setName(f"{zone.nameString()} Electric Baseboard")
                if not item.addToThermalZone(zone):
                    raise ValueError("OpenStudio refused to add an electric baseboard")
                result_component = self._describe(item)
            elif equipment_type == "hot_water_baseboard":
                import openstudio

                loop_handle = payload.get("plant_loop_handle")
                if not isinstance(loop_handle, str) or not loop_handle:
                    raise ValueError("Choose a plant loop for a hot-water baseboard")
                plant = self._find_plant_loop(model, loop_handle)
                coil = openstudio.model.CoilHeatingWaterBaseboard(model)
                if not plant.addDemandBranchForComponent(coil):
                    raise ValueError("OpenStudio refused to connect the baseboard coil to the plant loop")
                item = openstudio.model.ZoneHVACBaseboardConvectiveWater(
                    model, model.alwaysOnDiscreteSchedule(), coil
                )
                item.setName(f"{zone.nameString()} Hot Water Baseboard")
                if not item.addToThermalZone(zone):
                    raise ValueError("OpenStudio refused to add a hot-water baseboard")
                plant_loop = {"handle": str(plant.handle()), "name": plant.nameString()}
                result_component = self._describe(item)
            else:
                raise ValueError("Choose a supported new zone equipment type")
            actual_component = item.to_ZoneHVACComponent()
            if not actual_component.is_initialized():
                raise ValueError("The added object is not zone HVAC equipment")
            actual_zone = actual_component.get().thermalZone()
            if (
                not actual_zone.is_initialized()
                or str(actual_zone.get().handle()) != str(zone.handle())
            ):
                raise ValueError("OpenStudio did not attach the equipment to the requested zone")
            action_message = "added"

        added_objects = [
            self._describe(candidate)
            for candidate in model.objects()
            if str(candidate.handle()) not in before
        ]
        added_objects.sort(key=lambda row: (row["type"].casefold(), row["name"].casefold()))
        equipment_state = self.zone_equipment(model, str(zone.handle()))
        return {
            "action": action,
            "zone": {"handle": str(zone.handle()), "name": zone.nameString()},
            "equipment": result_component,
            "plant_loop": plant_loop,
            "added_objects": added_objects,
            "removed_objects": [],
            "items": equipment_state["items"],
            "expected_zone_equipment_handles": assignment,
            "value": f"zone_equipment_{action_message}",
            "simulated": False,
        }

    def preview_zone_priority(
        self, model, zone_handle: str, equipment_handle: str, load: str, priority: int
    ) -> dict:
        return self._set_zone_priority(model, zone_handle, equipment_handle, load, priority)

    def set_zone_priority(
        self, model, zone_handle: str, equipment_handle: str, load: str, priority: int
    ) -> dict:
        return self._set_zone_priority(model, zone_handle, equipment_handle, load, priority)

    def preview_component_delete(self, model, component_handle: str) -> dict:
        return self._delete_component(model, component_handle)

    def delete_component(
        self, model, component_handle: str, expected_removed_handles: list[str]
    ) -> dict:
        result = self._delete_component(model, component_handle)
        actual = [item["handle"] for item in result["removed_objects"]]
        if expected_removed_handles != actual:
            raise ValueError("The component's dependent objects changed; preview the deletion again")
        return result

    def _connect(
        self,
        model,
        plant_loop_handle: str,
        component_handle: str,
        side: str,
    ) -> dict:
        if not isinstance(side, str) or side not in {"Supply", "Demand"}:
            raise ValueError("Plant-loop side must be Supply or Demand")
        plant_loop = next(
            (
                loop for loop in model.getPlantLoops()
                if str(loop.handle()) == plant_loop_handle
            ),
            None,
        )
        if plant_loop is None:
            raise ValueError("The selected plant loop does not exist in this model")
        component = next(
            (
                item for item in model.objects()
                if str(item.handle()) == component_handle
            ),
            None,
        )
        if component is None:
            raise ValueError("The selected HVAC component does not exist in this model")
        hvac_component = component.to_HVACComponent()
        idd = component.iddObject()
        object_type = idd.name().removeprefix("OS:")
        if (
            not hvac_component.is_initialized()
            or component.to_Node().is_initialized()
            or object_type in _STRUCTURAL_COMPONENT_TYPES
        ):
            raise ValueError("The selected object is not connectable HVAC equipment")
        if self._in_plant_loop(model.getPlantLoops(), component.handle()):
            raise ValueError("The selected component is already attached to a plant loop")

        before = {str(item.handle()) for item in model.objects()}
        try:
            connected = (
                plant_loop.addSupplyBranchForComponent(hvac_component.get())
                if side == "Supply"
                else plant_loop.addDemandBranchForComponent(hvac_component.get())
            )
        except RuntimeError as exc:
            raise ValueError(f"OpenStudio failed to connect the component: {exc}") from exc
        if not connected:
            raise ValueError(
                f"The SDK refused to connect {object_type} to the plant-loop {side.lower()} side"
            )
        side_component = (
            plant_loop.supplyComponent(component.handle())
            if side == "Supply"
            else plant_loop.demandComponent(component.handle())
        )
        if not side_component.is_initialized():
            raise ValueError("SDK reported success without creating the requested loop connection")
        return {
            "plant_loop": {
                "handle": str(plant_loop.handle()),
                "name": plant_loop.nameString(),
            },
            "component": {
                "handle": str(component.handle()),
                "type": object_type,
                "name": self._object_name(component, idd) or object_type,
            },
            "side": side,
            "added_objects": self._new_objects(model, before),
            "value": f"{side}:{object_type}",
            "simulated": False,
        }

    def _edit_air_zone(
        self,
        model,
        action: str,
        air_loop_handle: str,
        zone_handle: str,
        terminal_handle: str | None,
        replace_existing: bool,
        expected_removed_handles: list[str] | None,
        new_terminal_type: str | None = None,
    ) -> dict:
        if not isinstance(action, str) or action not in {"connect", "disconnect"}:
            raise ValueError("Air-loop zone action must be connect or disconnect")
        if not isinstance(replace_existing, bool):
            raise ValueError("replace_existing must be a boolean")
        if expected_removed_handles is not None and (
            not isinstance(expected_removed_handles, list)
            or not all(isinstance(item, str) for item in expected_removed_handles)
        ):
            raise ValueError("expected_removed_handles must be a list of handles")
        air_loop = self._find_air_loop(model, air_loop_handle)
        zone = self._find_zone(model, zone_handle)
        current_loop = zone.airLoopHVAC()
        current = current_loop.get() if current_loop.is_initialized() else None
        removed_objects = []
        if action == "disconnect":
            if current is None or str(current.handle()) != air_loop_handle:
                raise ValueError("The selected zone is not connected to this air loop")
            removed_objects = self._detach_zone_branch(model, air_loop, zone)
            result = {
                "action": action,
                "air_loop": {"handle": air_loop_handle, "name": air_loop.nameString()},
                "zone": {"handle": zone_handle, "name": zone.nameString()},
                "removed_objects": removed_objects,
                "value": "zone_disconnected",
                "simulated": False,
            }
            self._check_expected_removals(expected_removed_handles, removed_objects)
            return result

        if current is not None and not replace_existing:
            raise ValueError(
                "The zone is already served by an air loop; confirm replacement explicitly"
            )
        if new_terminal_type is not None and (
            terminal_handle or new_terminal_type not in _NEW_TERMINAL_TYPES
        ):
            raise ValueError(
                "Choose either an existing terminal or a supported new terminal type"
            )
        terminal = None
        if terminal_handle:
            terminal_object = self._find_handle(model, terminal_handle, "air terminal")
            terminal_component = terminal_object.to_HVACComponent()
            if (
                not terminal_object.iddObject().name().removeprefix("OS:").startswith(
                    "AirTerminal:"
                )
                or not terminal_component.is_initialized()
            ):
                raise ValueError("The selected object is not an air terminal")
            if (
                terminal_component.get().airLoopHVAC().is_initialized()
                or terminal_component.get().containingHVACComponent().is_initialized()
            ):
                raise ValueError("The selected air terminal is already in use")
            terminal = terminal_component.get()
        if current is not None:
            current_loop = self._find_air_loop(model, str(current.handle()))
            removed_objects = self._detach_zone_branch(model, current_loop, zone)
        before = {str(item.handle()) for item in model.objects()}
        if new_terminal_type is not None:
            import openstudio

            terminal = _NEW_TERMINAL_TYPES[new_terminal_type](model, openstudio)
        connected = (
            air_loop.addBranchForZone(zone, terminal)
            if terminal is not None
            else air_loop.addBranchForZone(zone)
        )
        if not connected:
            raise ValueError("OpenStudio refused the zone/terminal connection")
        actual_loop = zone.airLoopHVAC()
        if not actual_loop.is_initialized() or str(actual_loop.get().handle()) != air_loop_handle:
            raise ValueError("OpenStudio did not connect the zone to the requested air loop")
        actual_terminal = zone.airLoopHVACTerminal()
        result = {
            "action": action,
            "air_loop": {"handle": air_loop_handle, "name": air_loop.nameString()},
            "previous_air_loop": (
                {"handle": str(current.handle()), "name": current.nameString()}
                if current is not None
                else None
            ),
            "zone": {"handle": zone_handle, "name": zone.nameString()},
            "terminal": (
                self._describe(actual_terminal.get())
                if actual_terminal.is_initialized()
                else None
            ),
            "added_objects": self._new_objects(model, before),
            "removed_objects": removed_objects,
            "value": "zone_connected",
            "simulated": False,
        }
        self._check_expected_removals(expected_removed_handles, removed_objects)
        return result

    def _edit_air_zones(
        self,
        model,
        air_loop_handle: str,
        changes: list[dict],
        expected_removed_handles: list[str] | None = None,
        expected_zone_assignments: list[dict] | None = None,
    ) -> dict:
        if not isinstance(changes, list) or not changes or len(changes) > 100:
            raise ValueError("Air-zone changes must contain 1–100 zone operations")
        allowed = {
            "action", "zone_handle", "terminal_handle", "new_terminal_type", "replace_existing",
        }
        zone_handles = []
        results = []
        current_assignments = []
        for change in changes:
            if not isinstance(change, dict) or set(change) - allowed:
                raise ValueError("Each air-zone change must be an operation object")
            if not {"action", "zone_handle"}.issubset(change):
                raise ValueError("Each air-zone change requires action and zone_handle")
            if change["action"] not in {"connect", "disconnect"}:
                raise ValueError("Air-zone change action must be connect or disconnect")
            zone_handle = change["zone_handle"]
            if not isinstance(zone_handle, str) or not zone_handle:
                raise ValueError("Each air-zone change requires a zone handle")
            zone_handles.append(zone_handle)
            zone = self._find_zone(model, zone_handle)
            current_loop = zone.airLoopHVAC()
            current_assignments.append({
                "zone_handle": zone_handle,
                "air_loop_handle": (
                    str(current_loop.get().handle())
                    if current_loop.is_initialized()
                    else None
                ),
            })
            replace_existing = change.get("replace_existing", False)
            if not isinstance(replace_existing, bool):
                raise ValueError("replace_existing must be a boolean")
            terminal_handle = change.get("terminal_handle")
            if terminal_handle is not None and not isinstance(terminal_handle, str):
                raise ValueError("terminal_handle must be text")
            new_terminal_type = change.get("new_terminal_type")
            if new_terminal_type is not None and (
                new_terminal_type not in _NEW_TERMINAL_TYPES or terminal_handle is not None
            ):
                raise ValueError(
                    "Choose either an existing terminal or a supported new terminal type"
                )
            if change["action"] == "disconnect" and (
                replace_existing or terminal_handle is not None or new_terminal_type is not None
            ):
                raise ValueError("Disconnect changes cannot replace or select a terminal")
        if len(set(zone_handles)) != len(zone_handles):
            raise ValueError("Air-zone changes must select each zone only once")
        if expected_zone_assignments is not None and (
            not isinstance(expected_zone_assignments, list)
            or expected_zone_assignments != current_assignments
        ):
            raise ValueError(
                "Zone loop assignments changed after preview; preview the edit again"
            )
        for change in changes:
            results.append(self._edit_air_zone(
                model,
                change["action"],
                air_loop_handle,
                change["zone_handle"],
                change.get("terminal_handle"),
                change.get("replace_existing", False),
                None,
                change.get("new_terminal_type"),
            ))

        removed = {
            item["handle"]: item
            for result in results
            for item in result["removed_objects"]
        }
        added = {
            item["handle"]: item
            for result in results
            for item in result.get("added_objects", [])
        }
        removed_objects = sorted(removed.values(), key=lambda item: item["handle"])
        self._check_expected_removals(expected_removed_handles, removed_objects)
        loop = self._find_air_loop(model, air_loop_handle)
        return {
            "action": "batch",
            "air_loop": {"handle": air_loop_handle, "name": loop.nameString()},
            "changes": results,
            "expected_zone_assignments": current_assignments,
            "added_objects": sorted(added.values(), key=lambda item: item["handle"]),
            "removed_objects": removed_objects,
            "value": "air_loop_zones_updated",
            "simulated": False,
        }

    def _detach_zone_branch(self, model, air_loop, zone) -> list[dict]:
        before = self._snapshot_objects(model)
        if not air_loop.removeBranchForZone(zone):
            raise ValueError("OpenStudio refused to remove the zone branch")
        if zone.airLoopHVAC().is_initialized():
            raise ValueError("The zone remains attached to an air loop after branch removal")
        return self._removed_objects(before, model)

    @staticmethod
    def _check_expected_removals(
        expected_removed_handles: list[str] | None, removed_objects: list[dict]
    ) -> None:
        if expected_removed_handles is None:
            return
        actual = [item["handle"] for item in removed_objects]
        if expected_removed_handles != actual:
            raise ValueError("The HVAC edit effects changed; preview the edit again")

    @classmethod
    def _snapshot_objects(cls, model) -> dict[str, dict]:
        return {
            str(item.handle()): cls._describe(item)
            for item in model.objects()
        }

    @staticmethod
    def _removed_objects(before: dict[str, dict], model) -> list[dict]:
        remaining = {str(item.handle()) for item in model.objects()}
        removed = [row for handle, row in before.items() if handle not in remaining]
        removed.sort(key=lambda row: row["handle"])
        if len(removed) > _MAX_PREVIEW_OBJECTS:
            raise ValueError(
                f"HVAC edit would remove more than {_MAX_PREVIEW_OBJECTS} objects"
            )
        return removed

    def _edit_air_supply(
        self,
        model,
        action: str,
        air_loop_handle: str,
        component_handle: str,
        node_handle: str | None,
        expected_removed_handles: list[str] | None,
    ) -> dict:
        if not isinstance(action, str) or action not in {"connect", "disconnect", "reorder"}:
            raise ValueError("Air-loop supply action must be connect, disconnect or reorder")
        if expected_removed_handles is not None and (
            not isinstance(expected_removed_handles, list)
            or not all(isinstance(item, str) for item in expected_removed_handles)
        ):
            raise ValueError("expected_removed_handles must be a list of handles")
        air_loop = self._find_air_loop(model, air_loop_handle)
        item = self._find_handle(model, component_handle, "HVAC component")
        component = item.to_HVACComponent()
        if not component.is_initialized() or item.to_Node().is_initialized():
            raise ValueError("Select an HVAC component, not a node")
        component = component.get()
        current_loop = component.airLoopHVAC()
        current_loop_handle = (
            str(current_loop.get().handle()) if current_loop.is_initialized() else None
        )
        on_supply = any(
            str(part.handle()) == component_handle for part in air_loop.supplyComponents()
        )
        if action == "connect" and current_loop_handle is not None:
            raise ValueError("The component is already attached to an air loop")
        if action in {"disconnect", "reorder"} and (
            current_loop_handle != air_loop_handle or not on_supply
        ):
            raise ValueError("The component is not on this air loop's supply side")
        before = self._snapshot_objects(model)
        if action == "disconnect":
            straight_component = item.to_StraightComponent()
            if not straight_component.is_initialized():
                raise ValueError("This component cannot be disconnected from a supply node")
            if not straight_component.get().removeFromLoop():
                raise ValueError("OpenStudio refused to disconnect the supply component")
            if any(
                str(part.handle()) == component_handle
                for part in air_loop.supplyComponents()
            ):
                raise ValueError("The component remains on the air-loop supply side")
            if component_handle not in {
                str(candidate.handle()) for candidate in model.objects()
            }:
                raise ValueError("OpenStudio removed the component while disconnecting it")
            removed_objects = self._removed_objects(before, model)
            self._check_expected_removals(expected_removed_handles, removed_objects)
            return {
                "action": action,
                "air_loop": {"handle": air_loop_handle, "name": air_loop.nameString()},
                "component": self._describe(item),
                "removed_objects": removed_objects,
                "value": "supply_component_disconnected",
                "simulated": False,
            }
        if not node_handle:
            raise ValueError("Choose a supply node for the connection")
        allowed_nodes = {
            entry["handle"] for entry in self.air_supply_nodes(model, air_loop_handle)
        }
        if node_handle not in allowed_nodes or node_handle == component_handle:
            raise ValueError("The selected node is not on this air loop's supply side")
        if action == "reorder":
            straight_component = item.to_StraightComponent()
            if not straight_component.is_initialized():
                raise ValueError("This component cannot be reordered on the supply side")
            if not straight_component.get().removeFromLoop():
                raise ValueError("OpenStudio refused to detach the supply component")
        target_node = next(
            (
                candidate.to_Node().get()
                for candidate in model.objects()
                if str(candidate.handle()) == node_handle
                and candidate.to_Node().is_initialized()
            ),
            None,
        )
        if target_node is None:
            raise ValueError("The selected supply node no longer exists")
        if not component.addToNode(target_node):
            raise ValueError("OpenStudio refused to connect the component at this supply node")
        actual = [
            self._describe(part)
            for part in air_loop.supplyComponents()
            if not part.to_Node().is_initialized()
        ]
        if not any(row["handle"] == component_handle for row in actual):
            raise ValueError("OpenStudio did not place the component on the requested supply side")
        added_objects = self._new_objects(model, set(before))
        removed_objects = self._removed_objects(before, model)
        self._check_expected_removals(expected_removed_handles, removed_objects)
        return {
            "action": action,
            "air_loop": {"handle": air_loop_handle, "name": air_loop.nameString()},
            "component": self._describe(item),
            "node_handle": node_handle,
            "added_objects": added_objects,
            "removed_objects": removed_objects,
            "supply_order": actual,
            "value": f"supply_component_{action}ed",
            "simulated": False,
        }

    def _set_zone_priority(
        self, model, zone_handle: str, equipment_handle: str, load: str, priority: int
    ) -> dict:
        if not isinstance(load, str) or load not in {"heating", "cooling"}:
            raise ValueError("Zone-equipment load must be heating or cooling")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ValueError("Zone-equipment priority must be an integer")
        zone = self._find_zone(model, zone_handle)
        members = {str(item.handle()): item for item in zone.equipment()}
        if equipment_handle not in members:
            raise ValueError("The selected component is not assigned to this zone")
        equipment = members[equipment_handle]
        if priority < 0 or priority > len(members):
            raise ValueError(f"Priority must be between 0 and {len(members)}")
        equipment_list = self._equipment_list(model, zone)
        if equipment_list is None:
            raise ValueError("The zone has no equipment list")
        getter = (
            equipment_list.heatingPriority
            if load == "heating"
            else equipment_list.coolingPriority
        )
        setter = (
            equipment_list.setHeatingPriority
            if load == "heating"
            else equipment_list.setCoolingPriority
        )
        before = {handle: getter(item) for handle, item in members.items()}
        if not setter(equipment, priority):
            raise ValueError("OpenStudio refused to set the zone-equipment priority")
        after = {handle: getter(item) for handle, item in members.items()}
        conflicting = next(
            (
                handle for handle, value in after.items()
                if handle != equipment_handle and value == priority and priority > 0
            ),
            None,
        )
        if conflicting is not None:
            if not setter(members[conflicting], before[equipment_handle]):
                raise ValueError("OpenStudio refused to preserve unique equipment priorities")
            after = {handle: getter(item) for handle, item in members.items()}
        positive = [value for value in after.values() if value > 0]
        if len(positive) != len(set(positive)):
            raise ValueError("OpenStudio produced duplicate active zone-equipment priorities")
        return {
            "zone": {"handle": zone_handle, "name": zone.nameString()},
            "load": load,
            "equipment": self._describe(equipment),
            "priority": priority,
            "items": [
                {
                    **self._describe(item),
                    "heating_priority": equipment_list.heatingPriority(item),
                    "cooling_priority": equipment_list.coolingPriority(item),
                }
                for item in members.values()
            ],
            "value": f"{load}_priority:{priority}",
            "simulated": False,
        }

    @staticmethod
    def _equipment_list(model, zone):
        zone_handle = str(zone.handle())
        for item in model.objects():
            equipment_list = item.to_ZoneHVACEquipmentList()
            if (
                equipment_list.is_initialized()
                and str(equipment_list.get().thermalZone().handle()) == zone_handle
            ):
                return equipment_list.get()
        return None

    def _delete_component(self, model, component_handle: str) -> dict:
        item = self._find_handle(model, component_handle, "HVAC component")
        component = item.to_HVACComponent()
        if not component.is_initialized():
            raise ValueError("The selected object is not HVAC equipment")
        component = component.get()
        if component.airLoopHVAC().is_initialized() or component.plantLoop().is_initialized():
            raise ValueError("Disconnect the component from its loops before deleting it")
        if component.containingHVACComponent().is_initialized():
            raise ValueError("The component is owned by other HVAC equipment and cannot be deleted here")
        if not component.isRemovable():
            raise ValueError("OpenStudio reports that this component cannot be removed")
        before = {
            str(candidate.handle()): self._describe(candidate)
            for candidate in model.objects()
        }
        removed = component.remove()
        remaining = {str(candidate.handle()) for candidate in model.objects()}
        removed_objects = [
            row for handle, row in before.items() if handle not in remaining
        ]
        removed_objects.sort(key=lambda row: row["handle"])
        if len(removed_objects) > _MAX_PREVIEW_OBJECTS:
            raise ValueError(
                f"Deleting this component would remove more than {_MAX_PREVIEW_OBJECTS} objects"
            )
        if component_handle in remaining or not removed_objects:
            raise ValueError("OpenStudio did not remove the selected HVAC component")
        return {
            "component": before[component_handle],
            "removed_objects": removed_objects,
            "removed_count": len(removed),
            "value": "hvac_component_deleted",
            "simulated": False,
        }

    @staticmethod
    def _find_handle(model, handle: str, description: str):
        if not isinstance(handle, str) or not handle:
            raise ValueError(f"A {description} handle is required")
        item = next((obj for obj in model.objects() if str(obj.handle()) == handle), None)
        if item is None:
            raise ValueError(f"The selected {description} does not exist in this model")
        return item

    @classmethod
    def _find_air_loop(cls, model, handle: str):
        loop = next(
            (item for item in model.getAirLoopHVACs() if str(item.handle()) == handle),
            None,
        )
        if loop is None:
            raise ValueError("The selected air loop does not exist in this model")
        return loop

    @classmethod
    def _find_plant_loop(cls, model, handle: str):
        loop = next(
            (item for item in model.getPlantLoops() if str(item.handle()) == handle),
            None,
        )
        if loop is None:
            raise ValueError("The selected plant loop does not exist in this model")
        return loop

    @classmethod
    def _find_zone(cls, model, handle: str):
        zone = next(
            (item for item in model.getThermalZones() if str(item.handle()) == handle),
            None,
        )
        if zone is None:
            raise ValueError("The selected thermal zone does not exist in this model")
        return zone

    @staticmethod
    def _describe(item) -> dict:
        idd = item.iddObject()
        return {
            "handle": str(item.handle()),
            "type": idd.name().removeprefix("OS:"),
            "name": HVACAuthoring._object_name(item, idd) or idd.name().removeprefix("OS:"),
        }

    def _build(
        self,
        model,
        template_id: str,
        zone_handles: list[str],
        control_zone_handle: str | None,
        replace_existing: bool,
        plant_sharing: str,
        expected_removed_handles: list[str] | None,
    ) -> dict:
        template = next(
            (row for row in self.templates() if row["id"] == template_id),
            None,
        )
        if template is None:
            raise ValueError("The selected HVAC template is not in the clean catalogue")
        if not isinstance(zone_handles, list) or not zone_handles:
            raise ValueError("Select at least one thermal zone")
        if len(zone_handles) > _MAX_TEMPLATE_ZONES:
            raise ValueError(f"Select no more than {_MAX_TEMPLATE_ZONES} zones")
        if any(not isinstance(handle, str) or not handle for handle in zone_handles):
            raise ValueError("Every selected thermal zone must have a valid handle")
        if len(zone_handles) != len(set(zone_handles)):
            raise ValueError("A thermal zone may only be selected once")
        if not isinstance(replace_existing, bool):
            raise ValueError("replace_existing must be a boolean")
        if (
            not isinstance(plant_sharing, str)
            or plant_sharing not in _PLANT_SHARING_MODES
        ):
            raise ValueError(
                f"plant_sharing must be one of {sorted(_PLANT_SHARING_MODES)}"
            )
        if control_zone_handle is not None and (
            not isinstance(control_zone_handle, str) or not control_zone_handle
        ):
            raise ValueError("control_zone_handle must be a non-empty handle")
        if expected_removed_handles is not None and (
            not isinstance(expected_removed_handles, list)
            or not all(isinstance(item, str) for item in expected_removed_handles)
        ):
            raise ValueError("expected_removed_handles must be a list of handles")

        zone_map = {
            str(zone.handle()): zone
            for zone in model.getThermalZones()
        }
        unknown = [handle for handle in zone_handles if handle not in zone_map]
        if unknown:
            raise ValueError("One or more selected thermal zones do not exist in this model")
        zones = sorted(
            (zone_map[handle] for handle in zone_handles),
            key=lambda zone: (zone.nameString().casefold(), str(zone.handle())),
        )
        eligibility = {
            row["handle"]: row
            for row in self.zone_eligibility(model, replace_existing)
        }
        ineligible = [
            eligibility[str(zone.handle())]
            for zone in zones
            if not eligibility[str(zone.handle())]["eligible"]
        ]
        if ineligible:
            details = "; ".join(
                f"{row['name']}: {', '.join(row['reasons'])}" for row in ineligible
            )
            raise ValueError(f"Selected zones are not eligible: {details}")

        if control_zone_handle is not None and control_zone_handle not in zone_handles:
            raise ValueError("The selected control zone must also be selected for this build")
        if template["scope"] == "shared":
            if control_zone_handle is None:
                if len(zones) > 1:
                    raise ValueError(
                        "Choose which selected zone controls this shared HVAC system"
                    )
                control_zone_handle = str(zones[0].handle())
            control_zone = zone_map[control_zone_handle]
        else:
            if control_zone_handle is not None:
                raise ValueError("This HVAC template does not use a shared control zone")
            control_zone = None

        before = self._snapshot_objects(model)
        excluded_plants = (
            [str(loop.handle()) for loop in model.getPlantLoops()]
            if plant_sharing == "create_new"
            else None
        )
        built = modeling.build_system(
            model,
            template_id,
            zones,
            control_zone=control_zone,
            remove_existing=replace_existing,
            exclude_plants=excluded_plants,
        )
        if any(
            not zone.airLoopHVAC().is_initialized() and not zone.equipment()
            for zone in zones
        ):
            raise ValueError("OpenStudio did not attach HVAC equipment to every selected zone")

        added_objects, added_count, added_counts = self._new_object_summary(
            model, set(before)
        )
        removed_objects = self._removed_objects(before, model)
        self._check_expected_removals(expected_removed_handles, removed_objects)
        return {
            "template_id": template_id,
            "template_name": template["name"],
            "family": template["family"],
            "zones": [
                {"handle": str(zone.handle()), "name": zone.nameString()}
                for zone in zones
            ],
            "control_zone": (
                {"handle": control_zone_handle, "name": control_zone.nameString()}
                if control_zone is not None
                else None
            ),
            "replace_existing": replace_existing,
            "plant_sharing": plant_sharing,
            "added_objects": added_objects,
            "added_count": added_count,
            "removed_objects": removed_objects,
            "added_counts_by_type": added_counts,
            "air_loops": [
                {"handle": str(loop.handle()), "name": loop.nameString()}
                for loop in (getattr(built, "air_loops", None) or [])
            ],
            "value": template_id,
            "simulated": False,
        }

    @staticmethod
    def _in_plant_loop(plant_loops, handle) -> bool:
        return any(loop.component(handle).is_initialized() for loop in plant_loops)

    @staticmethod
    def _object_name(item, idd) -> str | None:
        index = idd.nameFieldIndex()
        if not index.is_initialized():
            return None
        value = item.getString(index.get(), True, True)
        return value.get() if value.is_initialized() else None

    @staticmethod
    def _new_objects(model, before: set[str]) -> list[dict]:
        result = []
        for item in model.objects():
            handle = str(item.handle())
            if handle in before:
                continue
            idd = item.iddObject()
            object_type = idd.name().removeprefix("OS:")
            result.append({
                "handle": handle,
                "type": object_type,
                "name": HVACAuthoring._object_name(item, idd) or object_type,
            })
            if len(result) > _MAX_PREVIEW_OBJECTS:
                raise ValueError(
                    f"HVAC operation exceeds the {_MAX_PREVIEW_OBJECTS}-object preview limit"
                )
        return result

    @staticmethod
    def _new_object_summary(model, before: set[str]) -> tuple[list[dict], int, dict]:
        details = []
        counts = Counter()
        total = 0
        for item in model.objects():
            if str(item.handle()) in before:
                continue
            idd = item.iddObject()
            object_type = idd.name().removeprefix("OS:")
            total += 1
            counts[object_type] += 1
            if len(details) < _MAX_PREVIEW_OBJECTS:
                details.append({
                    "handle": str(item.handle()),
                    "type": object_type,
                    "name": HVACAuthoring._object_name(item, idd) or object_type,
                })
        return details, total, dict(sorted(counts.items()))



def main(argv=None) -> int:
    from btap.ui.server import main as run_server
    from btap.ui_compliance import ComplianceJobs
    from btap.ui_simulation import SimulationJobs

    return run_server(
        argv,
        hvac_authoring=HVACAuthoring(),
        compliance_factory=ComplianceJobs,
        simulation_factory=SimulationJobs,
    )
