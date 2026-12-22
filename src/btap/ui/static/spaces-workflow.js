"use strict";

const VIEWS = ["properties", "loads", "surfaces", "subsurfaces"];
const DEFAULT_FIELDS = {
  construction_set: "Construction set",
  schedule_set: "Schedule set",
  design_specification_outdoor_air: "Design specification outdoor air",
};
const SOURCE_TYPES = {
  space: "Space",
  space_type: "SpaceType",
  building: "Building",
  thermal_zone: "ThermalZone",
};

export function createSpacesWorkflow({
  state,
  byId,
  api,
  openBrowserObject,
  historyChanged = () => {},
  t = (key) => key,
  toast = () => {},
}) {
  let workspace = null;
  let spaceHandle = "";
  let activeView = "properties";
  let request = 0;

  const text = (key, fallback) => {
    const translated = t(`spaces.${key}`);
    return translated && translated !== `spaces.${key}` ? translated : fallback;
  };

  function openObject(reference, label = "") {
    if (!reference || !reference.handle) {
      return document.createTextNode(label || text("not_assigned", "Not assigned"));
    }
    const button = document.createElement("button");
    button.type = "button";
    button.className = "spaces-object-link";
    button.textContent = label || reference.name || reference.handle;
    button.setAttribute(
      "aria-label",
      text("open_object", "Open {type}: {name}")
        .replace("{type}", reference.type || "object")
        .replace("{name}", reference.name || reference.handle),
    );
    button.addEventListener("click", () => {
      if (!openBrowserObject) return;
      void Promise.resolve(
        openBrowserObject(
          reference.type,
          reference.handle,
          reference.name || "",
        ),
      ).catch((error) => toast(error.message));
    });
    return button;
  }

  function appendReference(container, reference) {
    if (reference) {
      container.append(openObject(reference));
    } else {
      container.textContent = text("not_assigned", "Not assigned");
    }
  }

  function assignmentBadge(source) {
    const badge = document.createElement("span");
    const explicit = source === "space";
    badge.className = "spaces-assignment";
    badge.dataset.assignment = explicit ? "explicit" : "inherited";
    badge.textContent = explicit
      ? text("explicit", "Explicit assignment")
      : text("inherited", "Inherited default");
    return badge;
  }

  function setView(view) {
    if (!VIEWS.includes(view)) return;
    activeView = view;
    for (const candidate of VIEWS) {
      const tab = byId("spaces-view-tabs").querySelector(
        `[data-spaces-view="${candidate}"]`,
      );
      const panel = byId(`spaces-${candidate}`);
      const isActive = candidate === view;
      tab?.setAttribute("aria-selected", String(isActive));
      if (tab) tab.tabIndex = isActive ? 0 : -1;
      if (panel) panel.hidden = !isActive;
    }
  }

  function renderSpaceType() {
    const select = byId("spaces-space-type");
    const save = byId("spaces-save-space-type");
    select.replaceChildren(new Option(
      text("no_space_type", "No SpaceType assignment"),
      "",
    ));
    for (const option of workspace.space_type_options || []) {
      select.append(new Option(
        option.name,
        option.handle,
      ));
    }
    select.value = workspace.space_type?.handle || "";
    save.disabled = true;
    select.disabled = !state.sessionId;
  }

  function renderDefaults() {
    const container = byId("spaces-defaults");
    container.replaceChildren();
    const table = document.createElement("table");
    table.className = "spaces-defaults-table";
    const head = document.createElement("thead");
    const header = document.createElement("tr");
    for (const label of [
      text("default_field", "Default"),
      text("explicit", "Explicit assignment"),
      text("inherited", "Inherited defaults"),
      text("effective", "Effective default"),
    ]) {
      const cell = document.createElement("th");
      cell.scope = "col";
      cell.textContent = label;
      header.append(cell);
    }
    head.append(header);
    const body = document.createElement("tbody");
    for (const [key, label] of Object.entries(DEFAULT_FIELDS)) {
      const row = document.createElement("tr");
      row.dataset.defaultField = key;
      const nameCell = document.createElement("th");
      nameCell.scope = "row";
      nameCell.textContent = text(key, label);

      const explicitCell = document.createElement("td");
      const explicit = workspace.defaults?.explicit?.[key];
      appendReference(explicitCell, explicit);

      const inheritedCell = document.createElement("td");
      const inherited = workspace.defaults?.inherited?.[key] || [];
      if (!inherited.length) {
        inheritedCell.textContent = text("none", "None");
      } else {
        for (const item of inherited) {
          const entry = document.createElement("div");
          const sourceType = SOURCE_TYPES[item.source] || item.source;
          entry.append(
            assignmentBadge(item.source),
            document.createTextNode(` ${sourceType}: `),
            openObject(item.assignment),
          );
          inheritedCell.append(entry);
        }
      }

      const effectiveCell = document.createElement("td");
      const effective = workspace.defaults?.effective?.[key];
      if (effective) {
        const source = effective.source;
        const sourceLabel = SOURCE_TYPES[source] || source;
        effectiveCell.append(
          assignmentBadge(source),
          document.createElement("br"),
          document.createTextNode(`${sourceLabel}: `),
          openObject(effective.assignment),
        );
      } else {
        effectiveCell.textContent = text("none", "None");
      }
      row.append(nameCell, explicitCell, inheritedCell, effectiveCell);
      body.append(row);
    }
    table.append(head, body);
    container.append(table);
  }

  function renderProperties() {
    const panel = byId("spaces-properties");
    panel.replaceChildren();
    if (!workspace) return;

    const editSpace = document.createElement("button");
    editSpace.type = "button";
    editSpace.className = "spaces-edit-object";
    editSpace.textContent = text("edit_space", "Edit space properties");
    editSpace.addEventListener("click", () => {
      void Promise.resolve(
        openBrowserObject?.("Space", workspace.handle, workspace.name || ""),
      ).catch((error) => toast(error.message));
    });
    panel.append(editSpace);

    const typeForm = document.createElement("form");
    typeForm.className = "spaces-space-type-form";
    const typeLabel = document.createElement("label");
    typeLabel.htmlFor = "spaces-space-type";
    typeLabel.textContent = text("space_type", "SpaceType");
    const typeSelect = document.createElement("select");
    typeSelect.id = "spaces-space-type";
    typeSelect.setAttribute("aria-label", typeLabel.textContent);
    const saveType = document.createElement("button");
    saveType.type = "submit";
    saveType.id = "spaces-save-space-type";
    saveType.textContent = text("save_space_type", "Save SpaceType");
    typeForm.append(typeLabel, typeSelect, saveType);
    panel.append(typeForm);

    const zone = document.createElement("p");
    zone.className = "spaces-thermal-zone";
    zone.append(
      document.createTextNode(`${text("thermal_zone", "Thermal zone")}: `),
      openObject(workspace.thermal_zone),
    );
    panel.append(zone);

    const defaultsHeading = document.createElement("h3");
    defaultsHeading.textContent = text("defaults", "Space defaults");
    panel.append(defaultsHeading);
    const defaults = document.createElement("div");
    defaults.id = "spaces-defaults";
    panel.append(defaults);
    renderSpaceType();
    renderDefaults();

    typeSelect.addEventListener("change", () => {
      saveType.disabled = typeSelect.value === (workspace.space_type?.handle || "");
    });
    typeForm.addEventListener("submit", (event) => {
      event.preventDefault();
      void saveSpaceType(typeSelect.value || null);
    });
  }

  function renderReferences(container, references) {
    for (const reference of Object.values(references || {})) {
      const line = document.createElement("div");
      line.className = "spaces-related-reference";
      line.append(openObject(reference));
      container.append(line);
    }
  }

  function renderLoads() {
    const panel = byId("spaces-loads");
    panel.replaceChildren();
    const loads = workspace?.loads || [];
    if (!loads.length) {
      panel.textContent = text("no_loads", "No loads assigned to this space or its SpaceType");
      return;
    }
    const list = document.createElement("ul");
    list.className = "spaces-object-list";
    for (const load of loads) {
      const item = document.createElement("li");
      item.className = "spaces-object-row";
      item.append(openObject(
        load,
        `${load.type}: ${load.name}`,
      ));
      item.append(assignmentBadge(
        load.assigned_to?.type === "Space" ? "space" : "space_type",
      ));
      const assignedTo = document.createElement("span");
      assignedTo.className = "spaces-assignment-source";
      assignedTo.append(
        document.createTextNode(`${text("assigned_to", "Assigned to")}: `),
        openObject(load.assigned_to),
      );
      item.append(assignedTo);
      renderReferences(item, load.references);
      list.append(item);
    }
    panel.append(list);
  }

  function renderSurfaces() {
    const panel = byId("spaces-surfaces");
    panel.replaceChildren();
    const surfaces = workspace?.surfaces || [];
    if (!surfaces.length) {
      panel.textContent = text("no_surfaces", "No surfaces in this space");
      return;
    }
    const list = document.createElement("ul");
    list.className = "spaces-object-list";
    for (const surface of surfaces) {
      const item = document.createElement("li");
      item.className = "spaces-object-row";
      item.append(openObject(surface, surface.name || surface.handle));
      if (surface.surface_type) {
        item.append(document.createTextNode(` · ${surface.surface_type}`));
      }
      if (surface.outside_boundary_condition) {
        item.append(document.createTextNode(` · ${surface.outside_boundary_condition}`));
      }
      const construction = document.createElement("span");
      construction.className = "spaces-construction";
      construction.append(
        document.createTextNode(`${text("construction", "Construction")}: `),
        openObject(surface.construction),
      );
      item.append(construction);
      const subsurfaces = surface.subsurfaces || [];
      if (subsurfaces.length) {
        const children = document.createElement("ul");
        children.className = "spaces-nested-subsurfaces";
        for (const subsurface of subsurfaces) {
          const child = document.createElement("li");
          child.append(openObject(
            subsurface,
            `${subsurface.name || subsurface.handle} · ${subsurface.surface_type || ""}`,
          ));
          children.append(child);
        }
        item.append(children);
      }
      list.append(item);
    }
    panel.append(list);
  }

  function renderSubsurfaces() {
    const panel = byId("spaces-subsurfaces");
    panel.replaceChildren();
    const surfaces = workspace?.surfaces || [];
    const subsurfaces = surfaces.flatMap((surface) => (
      (surface.subsurfaces || []).map((item) => ({ ...item, parent: surface }))
    ));
    if (!subsurfaces.length) {
      panel.textContent = text("no_subsurfaces", "No subsurfaces in this space");
      return;
    }
    const list = document.createElement("ul");
    list.className = "spaces-object-list";
    for (const subsurface of subsurfaces) {
      const item = document.createElement("li");
      item.className = "spaces-object-row";
      item.append(openObject(
        subsurface,
        `${subsurface.name || subsurface.handle} · ${subsurface.surface_type || ""}`,
      ));
      const parent = document.createElement("span");
      parent.className = "spaces-parent-surface";
      parent.append(
        document.createTextNode(`${text("parent_surface", "Surface")}: `),
        openObject(subsurface.parent),
      );
      item.append(parent);
      const construction = document.createElement("span");
      construction.className = "spaces-construction";
      construction.append(
        document.createTextNode(`${text("construction", "Construction")}: `),
        openObject(subsurface.construction),
      );
      item.append(construction);
      list.append(item);
    }
    panel.append(list);
  }

  function renderWorkspace() {
    byId("spaces-selected-name").textContent = workspace?.name || "";
    renderProperties();
    renderLoads();
    renderSurfaces();
    renderSubsurfaces();
    setView(activeView);
  }

  async function open(handle) {
    if (!handle || !state.sessionId) return;
    spaceHandle = handle;
    const currentRequest = ++request;
    const sessionId = state.sessionId;
    byId("spaces-status").textContent = text("loading", "Loading space…");
    try {
      const result = await api(
        `/api/models/${encodeURIComponent(sessionId)}/spaces/${encodeURIComponent(handle)}`,
      );
      if (currentRequest !== request || sessionId !== state.sessionId) return;
      workspace = result;
      renderWorkspace();
      byId("spaces-status").textContent = text("loaded", "Space loaded");
    } catch (error) {
      if (currentRequest !== request) return;
      workspace = null;
      renderWorkspace();
      byId("spaces-status").textContent = error.message;
      toast(error.message);
    }
  }

  async function saveSpaceType(spaceTypeHandle) {
    if (!workspace || !spaceHandle || !state.sessionId) return;
    const sessionId = state.sessionId;
    const save = byId("spaces-save-space-type");
    save.disabled = true;
    try {
      const result = await api(
        `/api/models/${encodeURIComponent(sessionId)}/spaces/${encodeURIComponent(spaceHandle)}/space-type`,
        {
          method: "POST",
          body: JSON.stringify({ space_type_handle: spaceTypeHandle }),
        },
      );
      if (sessionId !== state.sessionId || spaceHandle !== workspace.handle) return;
      workspace = result;
      historyChanged(result);
      renderWorkspace();
      byId("spaces-status").textContent = text("saved", "SpaceType assignment saved");
      toast(text("saved", "SpaceType assignment saved"));
    } catch (error) {
      save.disabled = false;
      byId("spaces-status").textContent = error.message;
      toast(error.message);
    }
  }

  for (const button of byId("spaces-view-tabs").querySelectorAll("[data-spaces-view]")) {
    button.addEventListener("click", () => setView(button.dataset.spacesView));
    button.setAttribute("role", "tab");
    button.setAttribute("aria-controls", `spaces-${button.dataset.spacesView}`);
  }
  byId("spaces-view-tabs").setAttribute("role", "tablist");
  byId("spaces-view-tabs").addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    const index = VIEWS.indexOf(activeView);
    const offset = event.key === "ArrowRight" ? 1 : -1;
    const next = VIEWS[(index + offset + VIEWS.length) % VIEWS.length];
    setView(next);
    byId("spaces-view-tabs").querySelector(`[data-spaces-view="${next}"]`).focus();
  });
  for (const view of VIEWS) byId(`spaces-${view}`).setAttribute("role", "tabpanel");

  return { open, refresh: () => open(spaceHandle), selectView: setView };
}
