export function createHvacDiagramWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject, openHvacProperties,
  onPlantLoopDrop, onAddAirLoopZone, onRemoveAirLoopZone,
  onAddZoneEquipment, onRemoveZoneEquipment,
}) {
  let pending;
  // Loops whose demand branches the user expanded; the rest open collapsed.
  const expandedLoops = new Set();

  function cancel() {
    pending?.abort();
    pending = undefined;
  }

  function bindProperties(control, item) {
    control.dataset.hvacPropertiesHandle = item.handle;
    control.setAttribute("aria-haspopup", "dialog");
    control.setAttribute("aria-label", tf("hvac.edit_component", item));
    const open = () => { void openHvacProperties(item, control); };
    control.addEventListener("click", open);
    return open;
  }

  function bindDiagramAction(element, label, action) {
    element.setAttribute("role", "button");
    element.setAttribute("tabindex", "0");
    element.setAttribute("aria-label", label);
    element.addEventListener("click", (event) => {
      event.stopPropagation();
      action();
    });
    element.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) action();
    });
  }

  function appendTrustedHvacSvg(container, source, iconDefs, components, loop) {
    const parser = new DOMParser();
    const svgDocument = parser.parseFromString(source, "image/svg+xml");
    const iconDocument = parser.parseFromString(iconDefs, "image/svg+xml");
    const root = svgDocument.documentElement;
    const definitions = iconDocument.querySelector("defs");
    if (
      root.localName !== "svg"
      || svgDocument.querySelector("parsererror")
      || !definitions
      || iconDocument.querySelector("parsererror")
    ) {
      throw new Error("The HVAC diagram response contains invalid SVG.");
    }
    for (const element of [root, ...root.querySelectorAll("*")]) {
      if (["script", "foreignObject"].includes(element.localName)) {
        throw new Error("The HVAC diagram response contains an unsafe SVG element.");
      }
      for (const attribute of element.attributes) {
        if (/^on/i.test(attribute.name) || attribute.value.includes("url(")) {
          throw new Error("The HVAC diagram response contains an unsafe SVG attribute.");
        }
        if (
          attribute.name === "href"
          && !attribute.value.startsWith("#icon-")
          && !(element.localName === "image" && attribute.value.startsWith("data:image/png;base64,"))
        ) {
          throw new Error("The HVAC diagram response contains an external SVG reference.");
        }
      }
    }
    root.prepend(svgDocument.importNode(definitions, true));
    const svg = document.importNode(root, true);
    for (const cell of svg.querySelectorAll("g[data-component-handle]")) {
      const item = components.get(cell.dataset.componentHandle);
      if (!item || !state.catalog?.objects[item.type]) continue;
      svg.setAttribute("role", "group");
      cell.setAttribute("role", "button");
      cell.setAttribute("tabindex", "0");
      const open = bindProperties(cell, item);
      cell.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault();
        if (!event.repeat) open();
      });
    }
    if (state.catalog?.objects.ThermalZone) {
      for (const zoneCell of svg.querySelectorAll("g[data-zone-handle]")) {
        const zone = {
          type: "ThermalZone",
          handle: zoneCell.dataset.zoneHandle,
          name: zoneCell.dataset.zoneName,
        };
        svg.setAttribute("role", "group");
        zoneCell.dataset.hvacPropertiesHandle = zone.handle;
        const open = () => { void openHvacProperties(zone, zoneCell); };
        zoneCell.setAttribute("role", "button");
        zoneCell.setAttribute("tabindex", "0");
        zoneCell.setAttribute("aria-haspopup", "dialog");
        zoneCell.setAttribute("aria-label", tf("hvac.edit_zone", { name: zone.name }));
        zoneCell.addEventListener("click", (event) => {
          if (event.target.closest('[role="button"]') !== zoneCell) return;
          open();
        });
        zoneCell.addEventListener("keydown", (event) => {
          if (event.target !== zoneCell) return;
          if (event.key !== "Enter" && event.key !== " ") return;
          event.preventDefault();
          if (!event.repeat) open();
        });
      }
    }
    for (const add of svg.querySelectorAll("g[data-zone-equipment-add]")) {
      const zone = {
        handle: add.dataset.zoneEquipmentAdd,
        name: add.dataset.zoneName,
      };
      bindDiagramAction(
        add,
        tf("zone_equipment.add_for_zone", { zone: zone.name }),
        () => { void onAddZoneEquipment?.(zone, add); },
      );
    }
    for (const remove of svg.querySelectorAll("g[data-zone-equipment-remove]")) {
      const row = remove.closest("[data-component-handle]");
      const zoneCell = remove.closest("[data-zone-handle]");
      const equipment = {
        handle: remove.dataset.zoneEquipmentRemove,
        name: remove.dataset.equipmentName,
      };
      const zone = {
        handle: zoneCell?.dataset.zoneHandle,
        name: zoneCell?.dataset.zoneName,
      };
      bindDiagramAction(
        remove,
        tf("zone_equipment.remove_from_zone", {
          equipment: equipment.name,
          zone: zone.name,
        }),
        () => { void onRemoveZoneEquipment?.(zone, equipment, remove); },
      );
      if (row) row.addEventListener("click", (event) => {
        if (event.target.closest("[data-zone-equipment-remove]")) event.stopPropagation();
      });
    }
    if (loop?.kind === "air" && loop.handle) {
      const loopName = loop.name || loop.label;
      for (const add of svg.querySelectorAll("g[data-add-zone-branch]")) {
        svg.setAttribute("role", "group");
        bindDiagramAction(add, tf("air_zone.add_for_loop", { loop: loopName }), () => {
          void onAddAirLoopZone?.(loop, add);
        });
      }
      for (const remove of svg.querySelectorAll("g[data-remove-zone-branch]")) {
        const zone = { handle: remove.dataset.removeZoneBranch, name: remove.dataset.zoneName };
        svg.setAttribute("role", "group");
        bindDiagramAction(
          remove,
          tf("air_zone.remove_for_loop", { zone: zone.name, loop: loopName }),
          () => { void onRemoveAirLoopZone?.(loop, zone, remove); },
        );
      }
    } else {
      svg.querySelectorAll("g[data-add-zone-branch], g[data-remove-zone-branch]")
        .forEach((element) => element.remove());
    }
    container.append(svg);
  }

  function drawLoopDiagram(viewport, loop, iconDefs, components, focusToggle = false) {
    const key = loop.handle || loop.label;
    const collapsed = Boolean(loop.svg_collapsed) && !expandedLoops.has(key);
    viewport.replaceChildren();
    appendTrustedHvacSvg(
      viewport, collapsed ? loop.svg_collapsed : loop.svg, iconDefs, components, loop,
    );
    for (const toggle of viewport.querySelectorAll("g[data-diagram-toggle]")) {
      const expand = toggle.dataset.diagramToggle === "expand";
      viewport.querySelector("svg").setAttribute("role", "group");
      bindDiagramAction(toggle, t(expand ? "hvac.expand_branches" : "hvac.collapse_branches"), () => {
        if (expand) expandedLoops.add(key);
        else expandedLoops.delete(key);
        drawLoopDiagram(viewport, loop, iconDefs, components, true);
      });
    }
    if (focusToggle) viewport.querySelector("g[data-diagram-toggle]")?.focus();
  }

  function makePlantDropTarget(loop, side) {
    const target = document.createElement("div");
    target.className = "hvac-loop-drop-target";
    target.dataset.loopHandle = loop.handle;
    target.dataset.side = side;
    target.textContent = tf("plant.drop_target", {
      side: t(side === "Supply" ? "plant.supply" : "plant.demand"),
      loop: loop.name,
    });
    target.setAttribute("role", "region");
    target.setAttribute("aria-label", target.textContent);
    target.addEventListener("dragover", (event) => {
      if (!event.dataTransfer) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      target.classList.add("is-drop-target");
    });
    target.addEventListener("dragleave", () => {
      target.classList.remove("is-drop-target");
    });
    target.addEventListener("drop", (event) => {
      const handle = event.dataTransfer?.getData("application/x-btap-hvac-component")
        || event.dataTransfer?.getData("text/plain")
          .replace(/^btap-hvac-component:/, "");
      target.classList.remove("is-drop-target");
      if (!handle) return;
      event.preventDefault();
      void onPlantLoopDrop?.(loop.handle, side, handle);
    });
    return target;
  }

  function renderHvacDiagrams(result) {
    const content = byId("hvac-diagram-content");
    const focused = document.activeElement;
    const selected = content.contains(focused) ? focused.dataset.hvacPropertiesHandle : null;
    const addLoop = content.contains(focused) && focused.dataset.addZoneBranch
      ? focused.closest("[data-loop-handle]")?.dataset.loopHandle : null;
    const components = new Map(result.components.map((item) => [item.handle, item]));
    content.replaceChildren();
    const status = byId("hvac-diagram-status");
    status.textContent = result.empty
      ? t("hvac.diagrams_empty")
      : tf("hvac.diagrams_summary", {
        loops: String(result.loops.length),
        components: String(result.components.filter((item) => !item.structural).length),
      });

    for (const loop of result.loops) {
      const section = document.createElement("section");
      section.className = "hvac-loop-card";
      section.dataset.loopHandle = loop.handle || "";
      section.dataset.loopKind = loop.kind;
      const heading = document.createElement("h3");
      const type = loop.kind === "air" ? "AirLoopHVAC" : "PlantLoop";
      if (loop.handle && state.catalog?.objects[type]) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary hvac-loop-properties";
        button.textContent = loop.label;
        bindProperties(button, { type, name: loop.name || loop.label, handle: loop.handle });
        heading.append(button);
      } else {
        heading.textContent = loop.label;
      }
      const viewport = document.createElement("div");
      viewport.className = "hvac-loop-diagram";
      drawLoopDiagram(viewport, loop, result.icon_defs, components);
      section.append(heading);
      if (loop.kind !== "air" && loop.handle && loop.name) {
        section.append(makePlantDropTarget(loop, "Supply"));
      }
      section.append(viewport);
      if (loop.kind !== "air" && loop.handle && loop.name) {
        section.append(makePlantDropTarget(loop, "Demand"));
      }
      content.append(section);
    }
    if (result.zone_equipment_svg) {
      const section = document.createElement("section");
      section.className = "hvac-loop-card";
      const heading = document.createElement("h3");
      heading.textContent = t("hvac.zone_equipment");
      const viewport = document.createElement("div");
      viewport.className = "hvac-loop-diagram";
      appendTrustedHvacSvg(viewport, result.zone_equipment_svg, result.icon_defs, components);
      section.append(heading, viewport);
      content.append(section);
    }

    const componentSection = document.createElement("section");
    componentSection.className = "hvac-diagram-components";
    const componentHeading = document.createElement("h3");
    componentHeading.textContent = t("hvac.diagram_components");
    const componentList = document.createElement("ul");
    componentList.id = "hvac-component-list";
    for (const item of result.components) {
      if (item.structural) continue;
      const row = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "hvac-component-link secondary";
      button.dataset.componentHandle = item.handle;
      button.dataset.objectType = item.type;
      const memberships = [item.air_loop, item.plant_loop]
        .filter(Boolean)
        .map((loop) => loop.name);
      const scope = memberships.length
        ? memberships.join(" · ")
        : t("hvac.zone_equipment");
      button.textContent = `${item.type}: ${item.name} · ${scope}`;
      button.setAttribute(
        "aria-label",
        tf("hvac.open_component", { type: item.type, name: item.name, scope }),
      );
      const supported = Boolean(state.catalog?.objects[item.type]);
      button.disabled = !supported;
      if (button.disabled) button.title = t("hvac.component_unsupported");
      if (supported && !item.plant_loop) {
        button.draggable = true;
        button.title = t("plant.drag_equipment");
        button.addEventListener("dragstart", (event) => {
          event.dataTransfer?.setData("application/x-btap-hvac-component", item.handle);
          event.dataTransfer?.setData("text/plain", `btap-hvac-component:${item.handle}`);
          if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
        });
      }
      button.addEventListener("click", () => {
        if (!supported) return;
        void Promise.resolve()
          .then(() => openBrowserObject(item.type, item.handle, item.name, true))
          .catch((error) => toast(error.message));
      });
      row.append(button);
      componentList.append(row);
    }
    if (!result.components.length) {
      const empty = document.createElement("li");
      empty.textContent = t("hvac.components_empty");
      componentList.append(empty);
    }
    componentSection.append(componentHeading, componentList);
    content.append(componentSection);
    if (selected) {
      content.querySelector(`[data-hvac-properties-handle="${CSS.escape(selected)}"]`)
        ?.focus({ preventScroll: true });
    } else if (addLoop) {
      content.querySelector(`[data-loop-handle="${CSS.escape(addLoop)}"] [data-add-zone-branch]`)
        ?.focus({ preventScroll: true });
    }
  }

  async function refreshHvacDiagrams() {
    if (!state.hvacDiagramsAvailable || !state.sessionId) return;
    cancel();
    const request = new AbortController();
    pending = request;
    const { signal } = request;
    const path = `/api/models/${state.sessionId}/hvac/diagrams`;
    byId("hvac-diagram-card").hidden = false;
    byId("hvac-diagram-status").textContent = t("hvac.diagrams_loading");
    try {
      let result;
      try {
        result = await api(path, { signal });
      } catch (error) {
        // Fetch reports a dropped connection as a TypeError, not an HTTP error.
        if (signal.aborted || !(error instanceof TypeError)) throw error;
        result = await api(path, { signal });
      }
      if (!signal.aborted) renderHvacDiagrams(result);
    } catch (error) {
      if (signal.aborted) return;
      byId("hvac-diagram-content").replaceChildren();
      byId("hvac-diagram-status").textContent = tf("hvac.diagrams_error", {
        error: error.message,
      });
      toast(error.message);
    } finally {
      if (pending === request) pending = undefined;
    }
  }
  return { refresh: refreshHvacDiagrams, cancel };
}
