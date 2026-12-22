"use strict";

const LIBRARY_PATH = "/api/ui/library";
const ACTIONS_PATH = "/api/ui/object-actions";
const ACTION_LABELS = {
  duplicate: "Duplicate selected material",
  delete: "Delete selected materials",
  purge: "Purge unused materials",
};

function element(tag, attributes = {}, text = "") {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === "className") node.className = value;
    else if (name === "hidden") node.hidden = value;
    else node.setAttribute(name, value);
  }
  if (text) node.textContent = text;
  return node;
}

function describeObject(item) {
  return `${item.type}: ${item.name}`;
}

export function createLibraryWorkflow({
  state, root, api, refreshBrowser = async () => {},
}) {
  if (!root || typeof api !== "function") {
    throw new TypeError("Library workflow requires a root element and API function");
  }

  let entries = [];
  let objectActions = {
    duplicate_types: [],
    delete_types: [],
    purge_object_types: [],
  };
  let selectedEntry = null;
  let insertionTargets = [];
  let actionObjects = [];
  let pending = null;
  let requestNumber = 0;

  const title = element("h2", {}, "Built-in component library");
  const intro = element(
    "p",
    { className: "small" },
    "Browse approved built-in components and review every model change before confirming.",
  );
  const status = element("p", {
    id: "library-status",
    className: "status",
    "aria-live": "polite",
  });
  const searchLabel = element("label", { for: "library-search" }, "Filter components");
  const search = element("input", {
    id: "library-search",
    type: "search",
    autocomplete: "off",
  });
  const entryList = element("ul", {
    id: "library-items",
    className: "library-items",
    "aria-label": "Approved built-in components",
  });
  const entryPanel = element("section", {
    id: "library-entry",
    className: "card",
    hidden: true,
    "aria-labelledby": "library-entry-title",
  });
  const entryTitle = element("h3", { id: "library-entry-title" });
  const entryDescription = element("p", { id: "library-entry-description" });
  const targetLabel = element("label", { for: "library-target" }, "Construction target");
  const targetSelect = element("select", { id: "library-target" });
  const insertButton = element("button", {
    id: "library-insert-preview",
    type: "button",
    disabled: true,
  }, "Preview insertion");
  entryPanel.append(entryTitle, entryDescription, targetLabel, targetSelect, insertButton);

  const objectActionsPanel = element("section", {
    id: "library-object-actions",
    className: "card",
    "aria-labelledby": "library-object-actions-title",
  });
  const actionsTitle = element("h3", {
    id: "library-object-actions-title",
  }, "Material actions");
  const operationLabel = element("label", { for: "library-operation" }, "Action");
  const operationSelect = element("select", { id: "library-operation" });
  const typeLabel = element("label", { for: "library-object-type" }, "Material type");
  const typeSelect = element("select", { id: "library-object-type" });
  const objectList = element("ul", {
    id: "library-object-list",
    className: "library-items",
    "aria-label": "Model materials",
  });
  const actionsHelp = element("p", {
    id: "library-actions-help",
    className: "small",
  }, "Delete removes only selected unreferenced materials. Purge removes unused materials of the selected type.");
  objectActionsPanel.append(
    actionsTitle,
    operationLabel,
    operationSelect,
    typeLabel,
    typeSelect,
    actionsHelp,
    objectList,
  );

  const previewButton = element("button", {
    id: "library-action-preview",
    type: "button",
    disabled: true,
  }, "Preview action");
  const previewPanel = element("section", {
    id: "library-preview-panel",
    className: "card",
    hidden: true,
    "aria-labelledby": "library-preview-title",
  });
  const previewTitle = element("h3", { id: "library-preview-title" }, "Review model change");
  const previewSummary = element("p", { id: "library-preview-summary", tabindex: "-1" });
  const previewChanges = element("ul", { id: "library-preview-changes" });
  const controls = element("div", { className: "button-row" });
  const cancelButton = element("button", {
    id: "library-cancel",
    className: "secondary",
    type: "button",
  }, "Cancel");
  const confirmButton = element("button", {
    id: "library-confirm",
    type: "button",
  }, "Confirm change");
  const undoButton = element("button", {
    id: "library-undo",
    className: "secondary",
    type: "button",
    disabled: true,
  }, "Undo library change");
  controls.append(cancelButton, confirmButton);
  previewPanel.append(previewTitle, previewSummary, previewChanges, controls);

  root.replaceChildren(
    title,
    intro,
    searchLabel,
    search,
    status,
    entryList,
    entryPanel,
    objectActionsPanel,
    previewButton,
    previewPanel,
    undoButton,
  );

  function selectedObjectHandles() {
    return [...objectList.querySelectorAll(".library-object-select:checked")]
      .map((checkbox) => checkbox.value);
  }

  function selectedOperation() {
    return operationSelect.value;
  }

  function selectedType() {
    return typeSelect.value;
  }

  function clearPreview() {
    pending = null;
    previewPanel.hidden = true;
    previewSummary.textContent = "";
    previewChanges.replaceChildren();
    confirmButton.disabled = false;
  }

  function filteredEntries() {
    const query = search.value.trim().toLocaleLowerCase();
    return entries.filter((entry) => (
      `${entry.name} ${entry.type} ${entry.description || ""}`
        .toLocaleLowerCase()
        .includes(query)
    ));
  }

  function renderEntries() {
    entryList.replaceChildren();
    const matching = filteredEntries();
    for (const entry of matching) {
      const row = element("li", {
        className: "library-item",
        "data-library-entry-id": entry.id,
      });
      const choose = element("button", {
        type: "button",
        className: "secondary library-entry-select",
        "aria-pressed": String(selectedEntry?.id === entry.id),
      }, entry.name);
      choose.addEventListener("click", () => selectEntry(entry));
      row.append(choose, element("span", { className: "small" }, entry.type));
      if (entry.description) {
        row.append(element("p", { className: "small" }, entry.description));
      }
      entryList.append(row);
    }
    if (!matching.length) {
      entryList.append(element("li", { className: "small" }, "No matching components."));
    }
  }

  function renderTargets() {
    targetSelect.replaceChildren(new Option("Choose a construction", ""));
    const eligible = insertionTargets.filter((target) => target.type === "Construction");
    for (const target of eligible) {
      const option = new Option(`${target.type}: ${target.name}`, target.handle);
      option.dataset.objectType = target.type;
      targetSelect.append(option);
    }
    targetSelect.disabled = !state.sessionId || eligible.length === 0;
    updatePreviewAvailability();
  }

  function renderObjectTypes() {
    const allowed = selectedOperation() === "purge"
      ? objectActions.purge_object_types
      : selectedOperation() === "duplicate"
        ? objectActions.duplicate_types
        : objectActions.delete_types;
    typeSelect.replaceChildren(new Option("Choose a material type", ""));
    for (const type of allowed) typeSelect.append(new Option(type, type));
    typeSelect.disabled = !state.sessionId || allowed.length === 0;
    objectList.replaceChildren();
    actionObjects = [];
    updatePreviewAvailability();
  }

  function renderModelObjects(items) {
    actionObjects = items;
    objectList.replaceChildren();
    if (!items.length) {
      objectList.append(element("li", { className: "small" }, "No materials of this type."));
      updatePreviewAvailability();
      return;
    }
    for (const item of items) {
      const row = element("li", { className: "library-item" });
      const checkbox = element("input", {
        type: "checkbox",
        className: "library-object-select",
        value: item.handle,
      });
      checkbox.setAttribute("aria-label", `Select ${describeObject(item)}`);
      checkbox.addEventListener("change", updatePreviewAvailability);
      row.append(checkbox, element("span", {}, describeObject(item)));
      objectList.append(row);
    }
    updatePreviewAvailability();
  }

  function updatePreviewAvailability() {
    const operation = selectedOperation();
    const typeAllowed = operation === "purge"
      ? objectActions.purge_object_types.includes(selectedType())
      : operation === "duplicate"
        ? objectActions.duplicate_types.includes(selectedType())
        : objectActions.delete_types.includes(selectedType());
    const selectedTarget = targetSelect.selectedOptions[0];
    const insertEnabled = Boolean(
      state.sessionId
      && selectedEntry
      && selectedTarget?.dataset.objectType === "Construction"
      && insertionTargets.some((target) => (
        target.handle === targetSelect.value
        && target.type === "Construction"
      ))
      && selectedEntry.targets.some((target) => (
        target.type === "Construction" && target.action === "append_layer"
      )),
    );
    const actionEnabled = Boolean(
      state.sessionId
      && typeAllowed
      && (
        operation === "purge"
        || (operation === "delete" && selectedObjectHandles().length > 0)
        || (operation === "duplicate" && selectedObjectHandles().length === 1)
      ),
    );
    insertButton.disabled = !insertEnabled;
    previewButton.disabled = !actionEnabled;
  }

  async function loadTargets(entry) {
    const sessionId = state.sessionId;
    insertionTargets = [];
    targetSelect.disabled = true;
    targetSelect.replaceChildren(new Option("Loading constructions…", ""));
    if (!sessionId) {
      targetSelect.replaceChildren(new Option("Load a model to choose a target", ""));
      return;
    }
    const targetTypes = [...new Set(
      (entry.targets || [])
        .filter((target) => target.type === "Construction" && target.action === "append_layer")
        .map((target) => target.type),
    )];
    if (!targetTypes.length) {
      targetSelect.replaceChildren(new Option("No supported insertion targets", ""));
      return;
    }
    try {
      const query = new URLSearchParams({ type: targetTypes[0], limit: "500" });
      const result = await api(`/api/models/${sessionId}/objects?${query}`);
      if (sessionId !== state.sessionId || selectedEntry?.id !== entry.id) return;
      insertionTargets = (result.items || []).filter((item) => (
        item.type === "Construction"
        && typeof item.handle === "string"
        && typeof item.name === "string"
      ));
      renderTargets();
      status.textContent = `${insertionTargets.length} compatible construction target${insertionTargets.length === 1 ? "" : "s"}.`;
    } catch (error) {
      targetSelect.replaceChildren(new Option("Could not load targets", ""));
      status.textContent = error.message;
    }
  }

  async function loadActionObjects({ preserveStatus = false } = {}) {
    const type = selectedType();
    objectList.replaceChildren();
    actionObjects = [];
    const operation = selectedOperation();
    const allowedTypes = operation === "duplicate"
      ? objectActions.duplicate_types
      : objectActions.delete_types;
    if (!state.sessionId || !["duplicate", "delete"].includes(operation) || !type
      || !allowedTypes.includes(type)) {
      updatePreviewAvailability();
      return;
    }
    try {
      const query = new URLSearchParams({ type, limit: "500" });
      const result = await api(`/api/models/${state.sessionId}/objects?${query}`);
      if (selectedType() !== type || selectedOperation() !== operation) return;
      renderModelObjects((result.items || []).filter((item) => (
        item.type === type
        && typeof item.handle === "string"
        && typeof item.name === "string"
      )));
      if (!preserveStatus) {
        status.textContent = `${actionObjects.length} ${type} object${actionObjects.length === 1 ? "" : "s"} available for review.`;
      }
    } catch (error) {
      status.textContent = error.message;
    }
  }

  function selectEntry(entry) {
    selectedEntry = entry;
    entryPanel.hidden = false;
    entryTitle.textContent = `${entry.type}: ${entry.name}`;
    entryDescription.textContent = entry.description || "";
    renderEntries();
    clearPreview();
    void loadTargets(entry);
  }

  function renderObjectPreview(result, payload) {
    if (payload.action === "duplicate") {
      const items = result.created || [];
      previewChanges.replaceChildren();
      for (const item of items) {
        previewChanges.append(element("li", {}, `Create ${describeObject(item)}`));
      }
      if (items.length) {
        previewChanges.append(element("li", {}, "The original Material remains unchanged."));
      }
      confirmButton.disabled = items.length !== 1;
      pending = items.length === 1 ? {
        kind: "objects",
        payload,
        revision: result.revision,
        created: items.map(({ type, name }) => ({ type, name })),
      } : null;
      return;
    }

    const items = result.removed || [];
    previewSummary.textContent = `${items.length} object${items.length === 1 ? "" : "s"} will be removed.`;
    previewChanges.replaceChildren();
    for (const item of items) {
      previewChanges.append(element("li", {}, describeObject(item)));
    }
    if (!items.length) {
      previewChanges.append(element("li", {}, "No model objects will be removed."));
    }
    const hasRemoval = items.length > 0;
    confirmButton.disabled = !hasRemoval;
    pending = hasRemoval ? {
      kind: "objects",
      payload,
      revision: result.revision,
      removedHandles: result.removed_handles,
    } : null;
  }

  async function previewInsertion() {
    const target = insertionTargets.find((item) => item.handle === targetSelect.value);
    if (!selectedEntry || !target || target.type !== "Construction"
      || !state.sessionId
      || !selectedEntry.targets.some((item) => (
        item.type === "Construction" && item.action === "append_layer"
      ))) return;
    insertButton.disabled = true;
    status.textContent = "Preparing a non-mutating insertion preview…";
    try {
      const payload = {
        entry_id: selectedEntry.id,
        target_handle: target.handle,
      };
      const result = await api(
        `/api/models/${state.sessionId}/library/insert/preview`,
        { method: "POST", body: JSON.stringify(payload) },
      );
      if (result.entry_id !== selectedEntry.id
        || result.target?.handle !== target.handle
        || result.target?.type !== "Construction") {
        throw new Error("The insertion preview does not match the selected entry and target.");
      }
      clearPreview();
      pending = {
        kind: "insert",
        payload,
        revision: result.revision,
      };
      const inserted = result.insertion || {};
      previewSummary.textContent =
        `Append ${inserted.name || inserted.type || "component"} to ${result.target.name}.`;
      previewChanges.replaceChildren(
        element("li", {}, `Create ${inserted.type}: ${inserted.name}`),
        element("li", {}, `Update Construction: ${result.target.name}`),
      );
      for (const [name, value] of Object.entries(inserted.values || {})) {
        previewChanges.append(element("li", {}, `${name}: ${String(value)}`));
      }
      previewPanel.hidden = false;
      previewSummary.focus();
      status.textContent = "Preview ready. The model has not been changed.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      updatePreviewAvailability();
    }
  }

  async function previewObjectAction() {
    const action = selectedOperation();
    const type = selectedType();
    if (!state.sessionId || !["duplicate", "delete", "purge"].includes(action)) return;
    const payload = ["duplicate", "delete"].includes(action)
      ? { action, handles: selectedObjectHandles() }
      : { action, object_types: [type] };
    if (action === "delete" && !payload.handles.length) return;
    if (action === "duplicate" && payload.handles.length !== 1) return;
    if (
      action === "duplicate"
      && !objectActions.duplicate_types.includes(type)
    ) return;
    if (action === "purge" && !objectActions.purge_object_types.includes(type)) return;
    previewButton.disabled = true;
    status.textContent = "Preparing a non-mutating action preview…";
    try {
      const result = await api(
        `/api/models/${state.sessionId}/objects/actions/preview`,
        { method: "POST", body: JSON.stringify(payload) },
      );
      const completeDuplicate = action === "duplicate"
        && Array.isArray(result.created)
        && result.created.length === 1
        && result.created.every((item) => (
          item
          && typeof item.type === "string"
          && typeof item.name === "string"
        ));
      const completeRemoval = action !== "duplicate"
        && Array.isArray(result.removed)
        && Array.isArray(result.removed_handles)
        && result.removed_handles.length === result.removed.length
        && result.removed_handles.every((handle) => typeof handle === "string");
      if (result.action !== action || (!completeDuplicate && !completeRemoval)) {
        throw new Error("The object-action preview response is incomplete.");
      }
      clearPreview();
      renderObjectPreview(result, payload);
      const count = action === "duplicate" ? result.created.length : result.removed.length;
      previewSummary.textContent =
        `${ACTION_LABELS[action]}: ${count} object${count === 1 ? "" : "s"}.`;
      previewPanel.hidden = false;
      previewSummary.focus();
      status.textContent = "Preview ready. The model has not been changed.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      updatePreviewAvailability();
    }
  }

  async function confirmAction() {
    if (!pending || !state.sessionId) return;
    const operation = pending;
    confirmButton.disabled = true;
    try {
      let path;
      let payload;
      if (operation.kind === "insert") {
        path = `/api/models/${state.sessionId}/library/insert`;
        payload = {
          ...operation.payload,
          expected_revision: operation.revision,
        };
      } else {
        path = `/api/models/${state.sessionId}/objects/actions`;
        payload = {
          ...operation.payload,
          expected_revision: operation.revision,
          ...(operation.payload.action === "duplicate"
            ? { expected_created: operation.created }
            : { expected_removed_handles: operation.removedHandles }),
        };
      }
      const result = await api(path, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      clearPreview();
      undoButton.disabled = !result.can_undo;
      updateGlobalHistory(result);
      status.textContent = operation.kind === "insert"
        ? "Component inserted."
        : operation.payload.action === "duplicate"
          ? "Material duplicated."
          : "Object action confirmed.";
      await refreshBrowser();
      if (
        operation.kind === "objects"
        && ["duplicate", "delete"].includes(selectedOperation())
      ) {
        await loadActionObjects({ preserveStatus: true });
      }
    } catch (error) {
      confirmButton.disabled = false;
      status.textContent = error.message;
    }
  }

  function updateGlobalHistory(result) {
    const undo = document.getElementById("undo");
    const redo = document.getElementById("redo");
    if (undo) undo.disabled = !result.can_undo;
    if (redo) redo.disabled = !result.can_redo;
  }

  async function undoAction() {
    if (undoButton.disabled || !state.sessionId) return;
    undoButton.disabled = true;
    try {
      const result = await api(
        `/api/models/${state.sessionId}/history`,
        { method: "POST", body: JSON.stringify({ action: "undo" }) },
      );
      updateGlobalHistory(result);
      status.textContent = "Library change undone.";
      await refreshBrowser();
      if (["duplicate", "delete"].includes(selectedOperation())) {
        await loadActionObjects({ preserveStatus: true });
      }
    } catch (error) {
      undoButton.disabled = false;
      status.textContent = error.message;
    }
  }

  async function open() {
    const request = ++requestNumber;
    clearPreview();
    selectedEntry = null;
    insertionTargets = [];
    entryPanel.hidden = true;
    undoButton.disabled = true;
    entryList.replaceChildren();
    status.textContent = "Loading approved built-in components…";
    try {
      const [library, actions] = await Promise.all([
        api(LIBRARY_PATH),
        api(ACTIONS_PATH),
      ]);
      if (request !== requestNumber) return;
      entries = (library.items || []).filter((item) => (
        typeof item.id === "string"
        && item.type === "Material"
        && Array.isArray(item.targets)
        && item.targets.some((target) => (
          target.type === "Construction" && target.action === "append_layer"
        ))
      ));
      objectActions = {
        duplicate_types: actions.duplicate_types || library.actions?.duplicate_types || [],
        delete_types: actions.delete_types || library.actions?.delete_types || [],
        purge_object_types: actions.purge_types || library.actions?.purge_object_types || [],
      };
      renderEntries();
      operationSelect.replaceChildren(new Option("Choose an action", ""));
      for (const action of ["duplicate", "delete", "purge"]) {
        const supported = action === "delete"
          ? objectActions.delete_types.length > 0
          : action === "duplicate"
            ? objectActions.duplicate_types.length > 0
            : objectActions.purge_object_types.length > 0;
        if (supported) operationSelect.append(new Option(ACTION_LABELS[action], action));
      }
      operationSelect.disabled = !state.sessionId || operationSelect.options.length < 2;
      operationSelect.value = "";
      renderObjectTypes();
      status.textContent = `${entries.length} approved built-in component${entries.length === 1 ? "" : "s"} available.`;
    } catch (error) {
      entries = [];
      renderEntries();
      status.textContent = error.message;
    }
  }

  search.addEventListener("input", renderEntries);
  targetSelect.addEventListener("change", () => {
    clearPreview();
    updatePreviewAvailability();
  });
  operationSelect.addEventListener("change", () => {
    clearPreview();
    renderObjectTypes();
    void loadActionObjects();
  });
  typeSelect.addEventListener("change", () => {
    clearPreview();
    void loadActionObjects();
  });
  objectList.addEventListener("change", (event) => {
    if (event.target.matches(".library-object-select")) clearPreview();
  });
  insertButton.addEventListener("click", () => { void previewInsertion(); });
  previewButton.addEventListener("click", () => { void previewObjectAction(); });
  cancelButton.addEventListener("click", () => {
    clearPreview();
    updatePreviewAvailability();
    status.textContent = "Preview cancelled. The model has not been changed.";
  });
  confirmButton.addEventListener("click", () => { void confirmAction(); });
  undoButton.addEventListener("click", () => { void undoAction(); });

  return { open, refresh: open };
}
