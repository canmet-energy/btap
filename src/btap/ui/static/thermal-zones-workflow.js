export function createThermalZonesWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject,
}) {
  let request = 0;

  function referenceButton(reference, label, accessibleName) {
    if (!reference) {
      return document.createTextNode(t("thermal_zones.not_assigned"));
    }
    const button = document.createElement("button");
    button.type = "button";
    button.className = "thermal-zone-reference secondary";
    button.textContent = label;
    button.setAttribute("aria-label", accessibleName || label);
    button.dataset.objectHandle = reference.handle;
    button.dataset.objectType = reference.type;
    button.disabled = !state.catalog?.objects[reference.type];
    button.addEventListener("click", () => {
      void openBrowserObject(reference.type, reference.handle, reference.name)
        .catch((error) => toast(error.message));
    });
    return button;
  }

  function sizingCell(zone, data) {
    const cell = document.createElement("td");
    if (!data) {
      cell.textContent = t("thermal_zones.not_assigned");
      return cell;
    }
    const value = document.createElement("span");
    value.className = "thermal-zone-sizing-value";
    value.textContent = tf("thermal_zones.sizing_value", {
      method: data.input_method,
      value: String(data.supply_air_temperature),
    });
    cell.append(value);
    cell.append(referenceButton(
      zone.sizing_zone,
      t("thermal_zones.open_sizing"),
      tf("thermal_zones.edit_sizing_for", { name: zone.name }),
    ));
    return cell;
  }

  function render(zones) {
    const body = byId("thermal-zones-table").querySelector("tbody");
    body.replaceChildren();
    for (const zone of zones) {
      const row = document.createElement("tr");
      row.dataset.zoneHandle = zone.handle;

      const zoneCell = document.createElement("td");
      zoneCell.append(referenceButton(
        { ...zone, type: "ThermalZone" },
        zone.name,
        tf("thermal_zones.edit_zone", { name: zone.name }),
      ));

      const airLoopCell = document.createElement("td");
      airLoopCell.append(referenceButton(
        zone.air_loop && { ...zone.air_loop, type: "AirLoopHVAC" },
        zone.air_loop
          ? `${t("thermal_zones.air_loop")}: ${zone.air_loop.name}`
          : t("thermal_zones.not_assigned"),
      ));

      const equipmentCell = document.createElement("td");
      if (zone.equipment.length) {
        const equipment = document.createElement("ul");
        equipment.className = "thermal-zone-equipment";
        for (const item of zone.equipment) {
          const entry = document.createElement("li");
          entry.append(referenceButton(
            item,
            `${item.type}: ${item.name}`,
            tf("thermal_zones.open_equipment", { name: item.name }),
          ));
          equipment.append(entry);
        }
        equipmentCell.append(equipment);
      } else {
        equipmentCell.textContent = t("thermal_zones.not_assigned");
      }

      const thermostatCell = document.createElement("td");
      thermostatCell.append(referenceButton(
        zone.thermostat,
        zone.thermostat
          ? `${zone.thermostat.type}: ${zone.thermostat.name}`
          : t("thermal_zones.not_assigned"),
        tf("thermal_zones.edit_thermostat_for", { name: zone.name }),
      ));

      row.append(
        zoneCell,
        airLoopCell,
        equipmentCell,
        sizingCell(zone, zone.heating_sizing),
        sizingCell(zone, zone.cooling_sizing),
        thermostatCell,
      );
      body.append(row);
    }
  }

  async function refresh() {
    if (!state.sessionId) return;
    const currentRequest = ++request;
    const sessionId = state.sessionId;
    const status = byId("thermal-zones-status");
    status.textContent = t("thermal_zones.loading");
    try {
      const result = await api(`/api/models/${sessionId}/hvac/zones/all`);
      if (currentRequest !== request || sessionId !== state.sessionId) return;
      render(result.items);
      status.textContent = result.items.length
        ? tf("thermal_zones.count", { count: String(result.items.length) })
        : t("thermal_zones.empty");
    } catch (error) {
      if (currentRequest !== request) return;
      byId("thermal-zones-table").querySelector("tbody").replaceChildren();
      status.textContent = error.message;
      toast(error.message);
    }
  }

  return { refresh };
}
