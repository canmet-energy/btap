export function createConstructionWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject, makeSelect,
}) {
  function renderConstructionLayers(container, schema, object) {
    container.replaceChildren();
    const field = schema.extensible_group[0];
    if (!field || schema.extensible_group.length !== 1) return;
    const options = (object.reference_options[field.id] || []).map((item) => ({
      value: item.handle,
      label: `${item.type}: ${item.name}`,
      name: item.name,
      type: item.type,
    }));
    const draft = (object.extensible_groups || []).map((group, index) => (
      object.extensible_group_links?.[index]?.[field.id]?.handle
        || options.find((item) => item.name === group[field.id])?.value
        || ""
    ));
    const title = document.createElement("h4");
    title.textContent = t("form.material_layers");
    container.append(title);
    const list = document.createElement("div");
    list.className = "layer-list";
    list.classList.add("construction-layer-drop-target");
    list.addEventListener("dragover", (event) => {
      if (!event.dataTransfer) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
      list.classList.add("is-drop-target");
    });
    list.addEventListener("dragleave", () => {
      list.classList.remove("is-drop-target");
    });
    list.addEventListener("drop", (event) => {
      const entryId = event.dataTransfer?.getData("application/x-btap-library-entry")
        || event.dataTransfer?.getData("text/plain")
          .replace(/^btap-library-entry:/, "");
      list.classList.remove("is-drop-target");
      if (!entryId || !document.querySelector(`[data-library-entry-id="${CSS.escape(entryId)}"]`)) return;
      event.preventDefault();
      document.dispatchEvent(new CustomEvent("btap:library-drop-target", {
        detail: {
          entry_id: entryId,
          target_handle: object.handle,
          target_type: object.type,
        },
      }));
    });
    const save = document.createElement("button");
    save.type = "button";
    save.className = "secondary construction-layer-save";
    save.textContent = t("form.save_layer_stack");
    save.disabled = true;
    const markDirty = () => { save.disabled = false; };
    const renderRows = () => {
      list.replaceChildren();
      draft.forEach((selectedHandle, groupIndex) => {
        const row = document.createElement("div");
        row.className = "layer-row construction-layer-row";
        row.append(Object.assign(document.createElement("span"), {
          textContent: tf("form.layer", { number: String(groupIndex + 1) }),
        }));
        const input = makeSelect([
          { value: "", label: t("form.choose_material") },
          ...options.map(({ value, label }) => ({ value, label })),
        ], selectedHandle);
        input.setAttribute(
          "aria-label",
          tf("form.layer_field", { number: String(groupIndex + 1), field: field.name }),
        );
        input.addEventListener("change", () => {
          draft[groupIndex] = input.value;
          markDirty();
          renderRows();
        });
        row.append(input);

        const actions = document.createElement("div");
        actions.className = "construction-layer-actions";
        const moveUp = document.createElement("button");
        moveUp.type = "button";
        moveUp.className = "secondary";
        moveUp.textContent = "↑";
        moveUp.setAttribute(
          "aria-label",
          tf("form.move_layer_up", { number: String(groupIndex + 1) }),
        );
        moveUp.disabled = groupIndex === 0;
        moveUp.addEventListener("click", () => {
          [draft[groupIndex - 1], draft[groupIndex]] = [draft[groupIndex], draft[groupIndex - 1]];
          markDirty();
          renderRows();
        });
        const moveDown = document.createElement("button");
        moveDown.type = "button";
        moveDown.className = "secondary";
        moveDown.textContent = "↓";
        moveDown.setAttribute(
          "aria-label",
          tf("form.move_layer_down", { number: String(groupIndex + 1) }),
        );
        moveDown.disabled = groupIndex === draft.length - 1;
        moveDown.addEventListener("click", () => {
          [draft[groupIndex], draft[groupIndex + 1]] = [draft[groupIndex + 1], draft[groupIndex]];
          markDirty();
          renderRows();
        });
        actions.append(moveUp, moveDown);

        const inspect = document.createElement("button");
        inspect.type = "button";
        inspect.className = "secondary";
        inspect.textContent = t("form.inspect_material");
        inspect.disabled = !selectedHandle;
        inspect.addEventListener("click", () => {
          const material = options.find((item) => item.value === draft[groupIndex]);
          if (material) {
            void openBrowserObject(material.type, material.value, material.name)
              .catch((error) => toast(error.message));
          }
        });
        actions.append(inspect);

        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "secondary";
        remove.textContent = t("form.remove");
        remove.setAttribute(
          "aria-label",
          tf("form.remove_layer", { number: String(groupIndex + 1) }),
        );
        remove.addEventListener("click", () => {
          draft.splice(groupIndex, 1);
          markDirty();
          renderRows();
        });
        actions.append(remove);
        row.append(actions);
        list.append(row);
      });
    };
    renderRows();
    container.append(list);

    const addRow = document.createElement("div");
    addRow.className = "layer-row construction-layer-add";
    const select = makeSelect([
      { value: "", label: t("form.choose_material") },
      ...options.map(({ value, label }) => ({ value, label })),
    ]);
    select.setAttribute("aria-label", t("form.choose_material"));
    const add = document.createElement("button");
    add.type = "button";
    add.textContent = t("form.add_layer");
    add.addEventListener("click", () => {
      if (!select.value) return toast(t("message.choose_material"));
      draft.push(select.value);
      select.value = "";
      markDirty();
      renderRows();
    });
    addRow.append(select, add);
    container.append(addRow, save);
    save.addEventListener("click", async () => {
      try {
        const result = await api(`/api/models/${state.sessionId}/commands`, {
          method: "POST",
          body: JSON.stringify({
            type: "set_construction_layers",
            handle: object.handle,
            layer_handles: draft,
          }),
        });
        byId("undo").disabled = !result.can_undo;
        byId("redo").disabled = !result.can_redo;
        const refreshed = await api(
          `/api/models/${state.sessionId}/objects/${encodeURIComponent(object.handle)}`,
        );
        renderConstructionLayers(container, schema, refreshed);
        toast(t("message.layers_saved"));
      } catch (error) {
        toast(error.message);
      }
    });
  }
  return { renderLayers: renderConstructionLayers };
}
