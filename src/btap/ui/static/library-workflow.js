"use strict";

const LIBRARY_PATH = "/api/ui/library";
const ACTIONS_PATH = "/api/ui/object-actions";
const ENGLISH_COPY = {
  "library.action.duplicate": "Duplicate selected object",
  "library.action.delete": "Delete selected objects",
  "library.action.purge": "Purge unreferenced objects",
  "library.action.consolidate": "Consolidate equivalent materials",
  "library.actions_title": "Model object actions",
  "library.action_label": "Action",
  "library.object_type": "Object type",
  "library.objects_aria": "Model objects",
  "library.choose_action": "Choose an action",
  "library.choose_object_type": "Choose an object type",
  "library.consolidate.source": "Object to remove (source)",
  "library.consolidate.target": "Object to keep (surviving target)",
  "library.consolidate.choose_source": "Choose the material to remove",
  "library.consolidate.choose_target": "Choose the material to keep",
  "library.consolidate.summary": "Remove {source} and keep {target}.",
  "library.consolidate.remove": "Remove source: {object}",
  "library.consolidate.keep": "Keep surviving target: {object}",
  "library.consolidate.rewire": "Use the kept material in {type}: {name}, layer {layers}.",
  "library.consolidate.no_references": "No references need rewiring.",
  "library.select_object": "Select {object}",
  "library.no_objects": "No objects of this type.",
  "library.preview.incomplete": "The object-action preview response is incomplete.",
  "library.preview.create": "Create {object}",
  "library.preview.duplicate_note": "The original object and its references remain unchanged.",
  "library.preview.detached": "The copy is not connected: {fields}.",
  "library.preview_action": "Preview action",
  "library.preview_title": "Review model change",
  "library.confirm": "Confirm change",
  "library.cancel": "Cancel",
  "library.undo": "Undo library change",
  "library.preview.action_summary": "{action}: {count} {objects}.",
  "library.preview.objects": "object",
  "library.preview.objects_plural": "objects",
  "library.preview.no_objects_removed": "No model objects will be removed.",
  "library.status.preparing": "Preparing a non-mutating action preview…",
  "library.status.ready": "Preview ready. The model has not been changed.",
  "library.status.duplicated": "Object duplicated.",
  "library.status.available": "{count} {type} {objects} available for review.",
  "library.status.consolidated": "Materials consolidated.",
  "library.status.confirmed": "Object action confirmed.",
  "library.status.cancelled": "Preview cancelled. The model has not been changed.",
  "library.status.undone": "Library change undone.",
  "library.help.actions": "Duplicate creates a copy and retains existing references. Delete and purge are limited to unreferenced objects. Consolidation rewires references to the selected surviving material.",
};

function copy(state, key, values = {}) {
  const template = state.translations?.[key] || ENGLISH_COPY[key] || key;
  return Object.entries(values).reduce(
    (text, [name, value]) => text.replaceAll(`{${name}}`, String(value)),
    template,
  );
}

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
    consolidate_types: [],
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
    "Browse approved built-in components. Drag a material onto a construction layer stack, or select a target below; review every change before confirming.",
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
  }, "Model object actions");
  const operationLabel = element("label", { for: "library-operation" }, "Action");
  const operationSelect = element("select", { id: "library-operation" });
  const typeLabel = element("label", { for: "library-object-type" }, copy(state, "library.object_type"));
  const typeSelect = element("select", { id: "library-object-type" });
  const sourceLabel = element("label", {
    for: "library-consolidate-source",
    hidden: true,
  }, copy(state, "library.consolidate.source"));
  const sourceSelect = element("select", {
    id: "library-consolidate-source",
    hidden: true,
    disabled: true,
  });
  const targetLabelForConsolidation = element("label", {
    for: "library-consolidate-target",
    hidden: true,
  }, copy(state, "library.consolidate.target"));
  const consolidationTargetSelect = element("select", {
    id: "library-consolidate-target",
    hidden: true,
    disabled: true,
  });
  const objectList = element("ul", {
    id: "library-object-list",
    className: "library-items",
    "aria-label": "Model objects",
  });
  const actionsHelp = element("p", {
    id: "library-actions-help",
    className: "small",
  }, copy(state, "library.help.actions"));
  objectActionsPanel.append(
    actionsTitle,
    operationLabel,
    operationSelect,
    typeLabel,
    typeSelect,
    sourceLabel,
    sourceSelect,
    targetLabelForConsolidation,
    consolidationTargetSelect,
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

  function allowedTypes(operation = selectedOperation()) {
    if (operation === "duplicate") return objectActions.duplicate_types;
    if (operation === "delete") return objectActions.delete_types;
    if (operation === "purge") return objectActions.purge_object_types;
    if (operation === "consolidate") return objectActions.consolidate_types;
    return [];
  }

  function isConsolidation() {
    return selectedOperation() === "consolidate";
  }

  function clearPreview() {
    pending = null;
    previewPanel.hidden = true;
    previewSummary.textContent = "";
    previewChanges.replaceChildren();
    confirmButton.disabled = false;
  }

  function applyLabels() {
    actionsTitle.textContent = copy(state, "library.actions_title");
    operationLabel.textContent = copy(state, "library.action_label");
    typeLabel.textContent = copy(state, "library.object_type");
    objectList.setAttribute("aria-label", copy(state, "library.objects_aria"));
    actionsHelp.textContent = copy(state, "library.help.actions");
    sourceLabel.textContent = copy(state, "library.consolidate.source");
    targetLabelForConsolidation.textContent = copy(state, "library.consolidate.target");
    previewButton.textContent = copy(state, "library.preview_action");
    previewTitle.textContent = copy(state, "library.preview_title");
    confirmButton.textContent = copy(state, "library.confirm");
    cancelButton.textContent = copy(state, "library.cancel");
    undoButton.textContent = copy(state, "library.undo");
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
      choose.draggable = true;
      choose.title = "Drag onto a compatible construction layer stack to preview insertion.";
      choose.addEventListener("dragstart", (event) => {
        event.dataTransfer?.setData("application/x-btap-library-entry", entry.id);
        event.dataTransfer?.setData("text/plain", `btap-library-entry:${entry.id}`);
        if (event.dataTransfer) event.dataTransfer.effectAllowed = "copy";
      });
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
    const allowed = allowedTypes();
    typeSelect.replaceChildren(new Option(copy(state, "library.choose_object_type"), ""));
    for (const type of allowed) typeSelect.append(new Option(type, type));
    typeSelect.disabled = !state.sessionId || allowed.length === 0;
    objectList.replaceChildren();
    objectList.hidden = isConsolidation();
    actionObjects = [];
    sourceSelect.value = "";
    consolidationTargetSelect.value = "";
    renderConsolidationSelectors();
    updatePreviewAvailability();
  }

  function renderConsolidationSelectors() {
    const visible = isConsolidation();
    sourceLabel.hidden = !visible;
    sourceSelect.hidden = !visible;
    targetLabelForConsolidation.hidden = !visible;
    consolidationTargetSelect.hidden = !visible;
    objectList.hidden = visible;
    const sourceHandle = sourceSelect.value;
    const targetHandle = consolidationTargetSelect.value;
    sourceSelect.replaceChildren(
      new Option(copy(state, "library.consolidate.choose_source"), ""),
    );
    consolidationTargetSelect.replaceChildren(
      new Option(copy(state, "library.consolidate.choose_target"), ""),
    );
    for (const item of actionObjects) {
      const option = new Option(describeObject(item), item.handle);
      if (item.handle !== targetHandle) {
        sourceSelect.append(option.cloneNode(true));
      }
      if (item.handle !== sourceHandle) {
        consolidationTargetSelect.append(option);
      }
    }
    sourceSelect.value = actionObjects.some((item) => item.handle === sourceHandle)
      ? sourceHandle
      : "";
    consolidationTargetSelect.value = actionObjects.some(
      (item) => item.handle === targetHandle && item.handle !== sourceSelect.value,
    ) ? targetHandle : "";
    sourceSelect.disabled = !state.sessionId || actionObjects.length < 2;
    consolidationTargetSelect.disabled = !state.sessionId
      || actionObjects.length < 2
      || !sourceSelect.value;
  }

  function renderModelObjects(items) {
    actionObjects = items;
    if (isConsolidation()) {
      renderConsolidationSelectors();
      updatePreviewAvailability();
      return;
    }
    objectList.replaceChildren();
    if (!items.length) {
      objectList.append(element(
        "li",
        { className: "small" },
        copy(state, "library.no_objects"),
      ));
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
      checkbox.setAttribute("aria-label", copy(state, "library.select_object", {
        object: describeObject(item),
      }));
      checkbox.addEventListener("change", updatePreviewAvailability);
      row.append(checkbox, element("span", {}, describeObject(item)));
      objectList.append(row);
    }
    updatePreviewAvailability();
  }

  function updatePreviewAvailability() {
    const operation = selectedOperation();
    const typeAllowed = allowedTypes(operation).includes(selectedType());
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
        || (operation === "consolidate"
          && sourceSelect.value
          && consolidationTargetSelect.value
          && sourceSelect.value !== consolidationTargetSelect.value)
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
      return [];
    }
    const targetTypes = [...new Set(
      (entry.targets || [])
        .filter((target) => target.type === "Construction" && target.action === "append_layer")
        .map((target) => target.type),
    )];
    if (!targetTypes.length) {
      targetSelect.replaceChildren(new Option("No supported insertion targets", ""));
      return [];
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
      return insertionTargets;
    } catch (error) {
      targetSelect.replaceChildren(new Option("Could not load targets", ""));
      status.textContent = error.message;
      return [];
    }
  }

  async function loadActionObjects({ preserveStatus = false } = {}) {
    const type = selectedType();
    objectList.replaceChildren();
    actionObjects = [];
    const operation = selectedOperation();
    const allowed = allowedTypes(operation);
    if (!state.sessionId || !["duplicate", "delete", "consolidate"].includes(operation)
      || !type || !allowed.includes(type)) {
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
        status.textContent = copy(state, "library.status.available", {
          count: actionObjects.length,
          type,
          objects: copy(state, actionObjects.length === 1
            ? "library.preview.objects"
            : "library.preview.objects_plural"),
        });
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
    if (payload.action === "consolidate") {
      const source = result.source;
      const target = result.target;
      previewSummary.textContent = copy(state, "library.consolidate.summary", {
        source: describeObject(source),
        target: describeObject(target),
      });
      previewChanges.replaceChildren(
        element("li", {}, copy(state, "library.consolidate.remove", {
          object: describeObject(source),
        })),
        element("li", {}, copy(state, "library.consolidate.keep", {
          object: describeObject(target),
        })),
      );
      for (const item of result.rewired) {
        previewChanges.append(element("li", {}, copy(state, "library.consolidate.rewire", {
          type: item.type,
          name: item.name || item.handle,
          layers: (item.layers || item.field_indices).join(", "),
        })));
      }
      if (!result.rewired.length) {
        previewChanges.append(element("li", {}, copy(state, "library.consolidate.no_references")));
      }
      pending = {
        kind: "objects",
        payload,
        revision: result.revision,
        removedHandles: result.removed_handles,
        rewired: result.rewired.map(({ handle, type, field_indices }) => (
          { handle, type, field_indices }
        )),
      };
      return;
    }

    if (payload.action === "duplicate") {
      const items = result.created || [];
      previewChanges.replaceChildren();
      for (const item of items) {
        previewChanges.append(element("li", {}, copy(state, "library.preview.create", {
          object: describeObject(item),
        })));
      }
      if (items.length) {
        previewChanges.append(
          element("li", {}, copy(state, "library.preview.duplicate_note")),
        );
      }
      if (result.detached_fields?.length) {
        previewChanges.append(element("li", {}, copy(state, "library.preview.detached", {
          fields: result.detached_fields.join(", "),
        })));
      }
      confirmButton.disabled = items.length === 0;
      pending = items.length ? {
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
      previewChanges.append(
        element("li", {}, copy(state, "library.preview.no_objects_removed")),
      );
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

  async function previewInsertion(targetHandle = targetSelect.value) {
    const target = insertionTargets.find((item) => item.handle === targetHandle);
    if (!selectedEntry || !target || target.type !== "Construction"
      || !state.sessionId
      || !selectedEntry.targets.some((item) => (
        item.type === "Construction" && item.action === "append_layer"
      ))) return;
    targetSelect.value = target.handle;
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

  async function previewDroppedLibraryEntry(detail) {
    if (
      !detail
      || typeof detail.entry_id !== "string"
      || typeof detail.target_handle !== "string"
      || detail.target_type !== "Construction"
    ) return;
    const entry = entries.find((item) => item.id === detail.entry_id);
    if (!entry || !entry.targets.some((target) => (
      target.type === "Construction" && target.action === "append_layer"
    ))) {
      status.textContent = "This library component cannot be added to a Construction.";
      return;
    }
    selectedEntry = entry;
    renderEntries();
    const targets = await loadTargets(entry);
    if (!targets.some((target) => target.handle === detail.target_handle)) {
      status.textContent = "The dropped Construction is not an available target.";
      return;
    }
    await previewInsertion(detail.target_handle);
  }

  async function previewObjectAction() {
    const action = selectedOperation();
    const type = selectedType();
    if (!state.sessionId || !["duplicate", "delete", "purge", "consolidate"].includes(action)) return;
    const payload = action === "consolidate"
      ? {
        action,
        source_handle: sourceSelect.value,
        target_handle: consolidationTargetSelect.value,
      }
      : ["duplicate", "delete"].includes(action)
        ? { action, handles: selectedObjectHandles() }
        : { action, object_types: [type] };
    if (action === "delete" && !payload.handles.length) return;
    if (action === "duplicate" && payload.handles.length !== 1) return;
    if (!allowedTypes(action).includes(type)) return;
    if (action === "consolidate" && (
      !payload.source_handle
      || !payload.target_handle
      || payload.source_handle === payload.target_handle
    )) return;
    previewButton.disabled = true;
    status.textContent = copy(state, "library.status.preparing");
    try {
      const result = await api(
        `/api/models/${state.sessionId}/objects/actions/preview`,
        { method: "POST", body: JSON.stringify(payload) },
      );
      const completeDuplicate = action === "duplicate"
        && Array.isArray(result.created)
        && result.created.length >= 1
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
      const completeConsolidation = action === "consolidate"
        && (result.action === undefined || result.action === action)
        && result.source?.handle === payload.source_handle
        && result.source?.type === type
        && typeof result.source?.name === "string"
        && result.target?.handle === payload.target_handle
        && result.target?.type === type
        && typeof result.target?.name === "string"
        && completeRemoval
        && result.removed.length === 1
        && result.removed[0]?.handle === payload.source_handle
        && result.removed[0]?.type === type
        && result.removed[0]?.name === result.source.name
        && result.removed_handles.length === 1
        && result.removed_handles[0] === payload.source_handle
        && Array.isArray(result.rewired)
        && result.rewired.every((item) => (
          item
          && typeof item.handle === "string"
          && typeof item.type === "string"
          && Array.isArray(item.field_indices)
          && item.field_indices.every(Number.isInteger)
        ))
        && Number.isInteger(result.revision);
      if ((action !== "consolidate" && result.action !== action) || (
        action === "consolidate"
          ? !completeConsolidation
          : !completeDuplicate && !completeRemoval
      )) {
        throw new Error(copy(state, "library.preview.incomplete"));
      }
      clearPreview();
      renderObjectPreview(result, payload);
      if (action !== "consolidate") {
        const count = action === "duplicate" ? result.created.length : result.removed.length;
        previewSummary.textContent = copy(state, "library.preview.action_summary", {
          action: copy(state, `library.action.${action}`),
          count,
          objects: copy(state, count === 1
            ? "library.preview.objects"
            : "library.preview.objects_plural"),
        });
      }
      previewPanel.hidden = false;
      previewSummary.focus();
      status.textContent = copy(state, "library.status.ready");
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
            : {
              expected_removed_handles: operation.removedHandles,
              ...(operation.payload.action === "consolidate"
                ? { expected_rewired: operation.rewired }
                : {}),
            }),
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
          ? copy(state, "library.status.duplicated")
          : operation.payload.action === "consolidate"
            ? copy(state, "library.status.consolidated")
            : copy(state, "library.status.confirmed");
      await refreshBrowser();
      if (
        operation.kind === "objects"
        && ["duplicate", "delete", "consolidate"].includes(selectedOperation())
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
      status.textContent = copy(state, "library.status.undone");
      await refreshBrowser();
      if (["duplicate", "delete", "consolidate"].includes(selectedOperation())) {
        await loadActionObjects({ preserveStatus: true });
      }
    } catch (error) {
      undoButton.disabled = false;
      status.textContent = error.message;
    }
  }

  async function open() {
    const request = ++requestNumber;
    applyLabels();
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
        purge_object_types: actions.purge_types
          || actions.purge_object_types
          || library.actions?.purge_object_types
          || [],
        consolidate_types: actions.consolidate_types
          || library.actions?.consolidate_types
          || [],
      };
      renderEntries();
      operationSelect.replaceChildren(new Option(copy(state, "library.choose_action"), ""));
      for (const action of ["duplicate", "delete", "purge", "consolidate"]) {
        if (allowedTypes(action).length) {
          operationSelect.append(new Option(copy(state, `library.action.${action}`), action));
        }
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
  document.addEventListener("btap:library-drop-target", (event) => {
    void previewDroppedLibraryEntry(event.detail);
  });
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
  sourceSelect.addEventListener("change", () => {
    clearPreview();
    renderConsolidationSelectors();
    updatePreviewAvailability();
  });
  consolidationTargetSelect.addEventListener("change", () => {
    clearPreview();
    renderConsolidationSelectors();
    updatePreviewAvailability();
  });
  objectList.addEventListener("change", (event) => {
    if (event.target.matches(".library-object-select")) clearPreview();
  });
  insertButton.addEventListener("click", () => { void previewInsertion(); });
  previewButton.addEventListener("click", () => { void previewObjectAction(); });
  cancelButton.addEventListener("click", () => {
    clearPreview();
    updatePreviewAvailability();
    status.textContent = copy(state, "library.status.cancelled");
    previewButton.focus();
  });
  confirmButton.addEventListener("click", () => { void confirmAction(); });
  undoButton.addEventListener("click", () => { void undoAction(); });

  return { open, refresh: open };
}
