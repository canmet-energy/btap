"use strict";

const VIEWS = ["properties", "loads", "surfaces", "subsurfaces"];

export function createSpacesWorkflow({
  state,
  byId,
  loadSpaces,
  saveSpaceProperty,
  openBrowserObject,
  historyChanged = () => {},
  t = (key) => key,
  toast = () => {},
}) {
  let spaces = [];
  let selectedHandle = "";
  let activeView = "properties";
  let request = 0;

  const text = (key, fallback) => {
    const translated = t(`spaces.${key}`);
    return translated && translated !== `spaces.${key}` ? translated : fallback;
  };

  function linkedObject(reference, label = "") {
    if (!reference || typeof reference !== "object" || !reference.handle) {
      return document.createTextNode(label || String(reference ?? ""));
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

  function appendValue(container, value) {
    if (value && typeof value === "object" && value.handle) {
      container.append(linkedObject(value));
    } else {
      container.textContent = value === null || value === undefined || value === ""
        ? text("not_assigned", "Not assigned")
        : String(value);
    }
  }

  function assignmentLabel(assignment) {
    if (assignment === "inherited") return text("inherited", "Inherited default");
    if (assignment === "explicit") return text("explicit", "Explicit assignment");
    if (assignment === "unset") return text("unset", "Not assigned");
    return "";
  }

  function assignmentBadge(assignment) {
    const badge = document.createElement("span");
    badge.className = "spaces-assignment";
    badge.dataset.assignment = assignment || "none";
    badge.textContent = assignmentLabel(assignment);
    return badge;
  }

  function selectedSpace() {
    return spaces.find((space) => space.handle === selectedHandle) || null;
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

  function renderSpaceList() {
    const list = byId("spaces-list");
    list.replaceChildren();
    for (const space of spaces) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "spaces-list-item";
      button.dataset.spaceHandle = space.handle;
      button.textContent = space.name || space.handle;
      button.setAttribute("aria-current", String(space.handle === selectedHandle));
      button.addEventListener("click", () => selectSpace(space.handle));
      item.append(button);
      list.append(item);
    }
  }

  function renderProperties(space) {
    const panel = byId("spaces-properties");
    panel.replaceChildren();
    if (!space) return;

    const editSpace = document.createElement("button");
    editSpace.type = "button";
    editSpace.className = "spaces-edit-object";
    editSpace.textContent = text("edit_space", "Edit space properties");
    editSpace.addEventListener("click", () => {
      if (openBrowserObject) {
        void Promise.resolve(
          openBrowserObject("Space", space.handle, space.name || ""),
        ).catch((error) => toast(error.message));
      }
    });
    panel.append(editSpace);

    const table = document.createElement("table");
    table.className = "spaces-property-table";
    const head = document.createElement("thead");
    const header = document.createElement("tr");
    for (const label of [
      text("property", "Property"),
      text("value", "Effective value"),
      text("assignment", "Assignment"),
      text("source", "Source"),
      text("actions", "Actions"),
    ]) {
      const cell = document.createElement("th");
      cell.scope = "col";
      cell.textContent = label;
      header.append(cell);
    }
    head.append(header);
    const body = document.createElement("tbody");
    for (const property of space.properties || []) {
      const row = document.createElement("tr");
      row.className = "spaces-property-row";
      row.dataset.fieldId = property.field_id;
      row.dataset.assignment = property.assignment || "unset";

      const nameCell = document.createElement("th");
      nameCell.scope = "row";
      nameCell.textContent = property.name || property.field_id;
      const valueCell = document.createElement("td");
      valueCell.className = "spaces-property-value";
      appendValue(valueCell, property.value);
      const assignmentCell = document.createElement("td");
      assignmentCell.append(assignmentBadge(property.assignment));
      const sourceCell = document.createElement("td");
      if (property.source) {
        sourceCell.append(linkedObject(
          property.source,
          property.source.name || property.source.type || "",
        ));
      } else {
        sourceCell.textContent = text("no_source", "—");
      }
      const actionsCell = document.createElement("td");
      if (property.editable) {
        const edit = document.createElement("button");
        edit.type = "button";
        edit.className = "spaces-property-edit";
        edit.textContent = text("edit", "Edit");
        edit.setAttribute(
          "aria-label",
          text("edit_property", "Edit {property}")
            .replace("{property}", property.name || property.field_id),
        );
        edit.addEventListener("click", () => renderPropertyEditor(row, space, property));
        actionsCell.append(edit);
      }
      row.append(nameCell, valueCell, assignmentCell, sourceCell, actionsCell);
      body.append(row);
    }
    table.append(head, body);
    panel.append(table);
  }

  function editorValue(property) {
    const value = property.value;
    return value && typeof value === "object" ? value.handle : value;
  }

  function renderPropertyEditor(row, space, property) {
    const actions = row.cells[4];
    actions.replaceChildren();
    const form = document.createElement("form");
    form.className = "spaces-property-editor";
    const inputId = `spaces-editor-${property.field_id}`;
    const label = document.createElement("label");
    label.htmlFor = inputId;
    label.textContent = property.name || property.field_id;
    const inputType = property.input_type || "text";
    let input;
    if (inputType === "select") {
      input = document.createElement("select");
      input.append(new Option(text("choose_value", "Choose a value"), ""));
      for (const option of property.options || []) {
        const value = option.value && typeof option.value === "object"
          ? option.value.handle
          : option.value;
        input.append(new Option(
          option.label || option.name || String(value),
          String(value ?? ""),
        ));
      }
      const selectedValue = editorValue(property);
      if (selectedValue !== null && selectedValue !== undefined
        && ![...input.options].some((option) => option.value === String(selectedValue))) {
        input.append(new Option(
          property.value?.name || String(selectedValue),
          String(selectedValue),
        ));
      }
      input.value = selectedValue === null || selectedValue === undefined
        ? ""
        : String(selectedValue);
    } else {
      input = document.createElement("input");
      input.type = ["number", "checkbox"].includes(inputType) ? inputType : "text";
      if (input.type === "checkbox") {
        input.checked = Boolean(property.value);
      } else {
        input.value = property.value === null || property.value === undefined
          ? ""
          : String(property.value);
        if (input.type === "number") {
          input.required = true;
          if (property.step !== undefined) input.step = String(property.step);
          if (property.min !== undefined) input.min = String(property.min);
          if (property.max !== undefined) input.max = String(property.max);
        }
      }
    }
    input.id = inputId;
    input.className = "spaces-property-input";
    input.setAttribute("aria-label", property.name || property.field_id);

    const save = document.createElement("button");
    save.type = "submit";
    save.className = "spaces-save-property";
    save.textContent = text("save", "Save");
    save.disabled = true;
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "spaces-cancel-property secondary";
    cancel.textContent = text("cancel", "Cancel");
    const isInherited = property.assignment === "inherited";
    const initialValue = input.type === "checkbox" ? input.checked : input.value;
    const isDirty = () => {
      const value = input.type === "checkbox" ? input.checked : input.value;
      return value !== initialValue;
    };
    const updateSave = () => { save.disabled = !isDirty(); };
    input.addEventListener("input", updateSave);
    input.addEventListener("change", updateSave);

    if (property.assignment === "explicit" && property.source) {
      const inherit = document.createElement("button");
      inherit.type = "button";
      inherit.className = "spaces-inherit-property secondary";
      inherit.textContent = text("use_default", "Use inherited default");
      inherit.addEventListener("click", () => {
        void persistProperty(space, property, null);
      });
      form.append(inherit);
    } else if (isInherited && property.input_type === "select") {
      input.append(new Option(text("use_default", "Use inherited default"), "__inherit__"));
    }

    cancel.addEventListener("click", () => renderProperties(selectedSpace()));
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!input.reportValidity()) return;
      let value;
      if (input.type === "checkbox") {
        value = input.checked;
      } else if (input.type === "number") {
        value = Number(input.value);
        if (!Number.isFinite(value)) return;
      } else if (input.value === "__inherit__") {
        value = null;
      } else {
        value = input.value;
      }
      void persistProperty(space, property, value);
    });
    form.append(label, input, save, cancel);
    actions.append(form);
    input.focus();
  }

  async function persistProperty(space, property, value) {
    const sessionId = state.sessionId;
    const saveButton = byId("spaces-properties").querySelector(".spaces-save-property");
    if (saveButton) saveButton.disabled = true;
    try {
      const result = await saveSpaceProperty(sessionId, {
        space_handle: space.handle,
        field_id: property.field_id,
        value,
      });
      historyChanged(result);
      await load();
      toast(text("saved", "Space property saved"));
    } catch (error) {
      if (saveButton) saveButton.disabled = false;
      toast(error.message);
      byId("spaces-status").textContent = error.message;
    }
  }

  function renderCollection(targetId, items, fallbackType) {
    const panel = byId(targetId);
    panel.replaceChildren();
    const records = Array.isArray(items) ? items : [];
    if (!records.length) {
      panel.textContent = text("empty", "No items");
      return;
    }
    const list = document.createElement("ul");
    list.className = "spaces-object-list";
    for (const record of records) {
      const entry = document.createElement("li");
      entry.className = "spaces-object-row";
      const type = record.type || fallbackType;
      entry.append(linkedObject(
        { ...record, type },
        `${type ? `${type}: ` : ""}${record.name || record.handle}`,
      ));
      if (record.assignment) entry.append(assignmentBadge(record.assignment));
      if (record.source) {
        const source = document.createElement("span");
        source.className = "spaces-assignment-source";
        source.append(
          document.createTextNode(`${text("from", "from")} `),
          linkedObject(
            record.source,
            `${record.source.type || ""}${record.source.type ? ": " : ""}${record.source.name || record.source.handle}`,
          ),
        );
        entry.append(source);
      }
      for (const reference of record.references || []) {
        const related = document.createElement("span");
        related.className = "spaces-related-reference";
        related.append(
          document.createTextNode(`${reference.label || text("reference", "Reference")}: `),
          linkedObject(reference),
        );
        entry.append(related);
      }
      list.append(entry);
    }
    panel.append(list);
  }

  function renderSelected() {
    const space = selectedSpace();
    byId("spaces-selected-name").textContent = space
      ? space.name || space.handle
      : text("choose_space", "Choose a space");
    renderProperties(space);
    renderCollection("spaces-loads", space?.loads, "Load");
    renderCollection("spaces-surfaces", space?.surfaces, "Surface");
    renderCollection("spaces-subsurfaces", space?.subsurfaces, "SubSurface");
    setView(activeView);
  }

  function selectSpace(handle) {
    if (!spaces.some((space) => space.handle === handle)) return;
    selectedHandle = handle;
    renderSpaceList();
    renderSelected();
  }

  async function load() {
    const currentRequest = ++request;
    const sessionId = state.sessionId;
    if (!sessionId) {
      spaces = [];
      selectedHandle = "";
      renderSpaceList();
      renderSelected();
      byId("spaces-status").textContent = text("load_model", "Load a model to browse spaces");
      return;
    }
    byId("spaces-status").textContent = text("loading", "Loading spaces…");
    try {
      const result = await loadSpaces(sessionId);
      if (currentRequest !== request || sessionId !== state.sessionId) return;
      spaces = Array.isArray(result) ? result : result.items;
      if (!Array.isArray(spaces)) throw new TypeError("Spaces response must contain an items array");
      if (!spaces.some((space) => space.handle === selectedHandle)) {
        selectedHandle = spaces[0]?.handle || "";
      }
      renderSpaceList();
      renderSelected();
      byId("spaces-status").textContent = spaces.length
        ? text("loaded_count", "{count} spaces").replace("{count}", String(spaces.length))
        : text("no_spaces", "No spaces in this model");
    } catch (error) {
      if (currentRequest !== request) return;
      spaces = [];
      selectedHandle = "";
      renderSpaceList();
      renderSelected();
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

  return { load, refresh: load, selectSpace };
}
