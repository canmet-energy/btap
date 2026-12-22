"use strict";

export function createSpaceTypesWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject, refreshBrowser,
}) {
  let comparison = null;
  let pending = null;

  const selectedHandles = () => [...byId("space-type-rows").querySelectorAll(
    ".space-type-select:checked",
  )].map((checkbox) => checkbox.value);

  function updateReviewAvailability() {
    const value = byId("space-type-assignment-value");
    byId("space-type-review").disabled = !(
      selectedHandles().length
      && byId("space-type-assignment-field").value
      && value.value
    );
    const checkboxes = [...byId("space-type-rows").querySelectorAll(".space-type-select")];
    const checkedCount = checkboxes.filter((checkbox) => checkbox.checked).length;
    const selectAll = byId("space-type-select-all");
    selectAll.checked = checkboxes.length > 0 && checkedCount === checkboxes.length;
    selectAll.indeterminate = checkedCount > 0 && checkedCount < checkboxes.length;
  }

  function selectedNames(handles) {
    const byHandle = new Map(
      comparison.items.map((item) => [item.handle, item.name]),
    );
    return handles.map((handle) => byHandle.get(handle) || handle);
  }

  function appendValue(cell, value) {
    cell.textContent = value || t("space_types.no_assignment");
  }

  function renderRows() {
    const body = byId("space-type-rows");
    body.replaceChildren();
    for (const item of comparison.items) {
      const row = document.createElement("tr");
      row.dataset.spaceTypeHandle = item.handle;

      const selectCell = document.createElement("td");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "space-type-select";
      checkbox.value = item.handle;
      checkbox.setAttribute("aria-label", `Select ${item.name}`);
      checkbox.addEventListener("change", updateReviewAvailability);
      selectCell.append(checkbox);

      const nameCell = document.createElement("td");
      const open = document.createElement("button");
      open.type = "button";
      open.className = "space-type-open";
      open.textContent = item.name;
      open.addEventListener("click", () => {
        void openBrowserObject("SpaceType", item.handle, item.name);
      });
      nameCell.append(open);

      const loadsCell = document.createElement("td");
      const schedulesCell = document.createElement("td");
      if (!item.loads.length) {
        loadsCell.textContent = t("space_types.no_assignment");
        schedulesCell.textContent = t("space_types.no_assignment");
      } else {
        for (const load of item.loads) {
          const loadLine = document.createElement("div");
          loadLine.textContent = `${load.type}: ${load.name}`;
          loadsCell.append(loadLine);
          const scheduleLines = load.schedules.length
            ? load.schedules.map((schedule) => (
              `${load.type} · ${schedule.field}: ${
                schedule.name || t("space_types.default_schedule_used")
              }`
            ))
            : [`${load.type}: ${t("space_types.default_schedule_used")}`];
          for (const text of scheduleLines) {
            const scheduleLine = document.createElement("div");
            scheduleLine.textContent = text;
            schedulesCell.append(scheduleLine);
          }
        }
      }

      const defaultScheduleCell = document.createElement("td");
      const constructionCell = document.createElement("td");
      const outdoorAirCell = document.createElement("td");
      const fieldsByName = new Map(
        comparison.assignment_fields.map((field) => [field.name, field.id]),
      );
      const assigned = (name) => {
        const value = item.assignments[fieldsByName.get(name)];
        return value ? `${value.type}: ${value.name}` : "";
      };
      appendValue(defaultScheduleCell, assigned("Default Schedule Set Name"));
      appendValue(constructionCell, assigned("Default Construction Set Name"));
      appendValue(outdoorAirCell, assigned("Design Specification Outdoor Air Object Name"));
      row.append(
        selectCell, nameCell, loadsCell, schedulesCell,
        defaultScheduleCell, constructionCell, outdoorAirCell,
      );
      body.append(row);
    }
    byId("space-type-status").textContent = comparison.items.length
      ? tf("space_types.loaded", { count: String(comparison.items.length) })
      : t("space_types.empty");
    updateReviewAvailability();
  }

  function populateFields() {
    const select = byId("space-type-assignment-field");
    select.replaceChildren(new Option(t("space_types.choose_field"), ""));
    comparison.assignment_fields.forEach((field) => {
      const option = new Option(field.name, field.id);
      select.append(option);
    });
    populateValues();
  }

  function populateValues() {
    const field = comparison.assignment_fields.find(
      (item) => item.id === byId("space-type-assignment-field").value,
    );
    const select = byId("space-type-assignment-value");
    select.replaceChildren(new Option(t("space_types.choose_value"), ""));
    select.append(new Option(t("space_types.no_assignment"), "__unset__"));
    for (const option of field?.options || []) {
      select.append(new Option(`${option.type}: ${option.name}`, option.handle));
    }
    select.disabled = !field;
    pending = null;
    byId("space-type-confirmation").hidden = true;
    updateReviewAvailability();
  }

  async function refresh() {
    if (!state.sessionId) return;
    try {
      comparison = await api(`/api/models/${state.sessionId}/space-types`);
      populateFields();
      renderRows();
    } catch (error) {
      toast(error.message);
    }
  }

  async function open() {
    byId("space-types-workflow").hidden = false;
    byId("object-list-search").disabled = true;
    byId("object-list").replaceChildren();
    byId("object-list-more").hidden = true;
    byId("object-list-status").textContent = "";
    await refresh();
  }

  function review() {
    const handles = selectedHandles();
    const field = comparison?.assignment_fields.find(
      (item) => item.id === byId("space-type-assignment-field").value,
    );
    const selectedValue = byId("space-type-assignment-value").value;
    const option = byId("space-type-assignment-value").selectedOptions[0];
    if (!handles.length || !field || !selectedValue || !option) {
      toast(t("space_types.no_selection"));
      return;
    }
    pending = {
      handles,
      field_id: field.id,
      value: selectedValue === "__unset__" ? null : selectedValue,
    };
    byId("space-type-confirmation-summary").textContent = tf(
      "space_types.selected_summary",
      {
        field: field.name,
        value: option.textContent,
        count: String(handles.length),
        names: selectedNames(handles).join(", "),
      },
    );
    byId("space-type-confirmation").hidden = false;
    byId("space-type-confirmation-summary").focus();
  }

  async function confirm() {
    if (!pending) return;
    try {
      const result = await api(
        `/api/models/${state.sessionId}/space-types/assignments`,
        { method: "POST", body: JSON.stringify(pending) },
      );
      byId("undo").disabled = !result.can_undo;
      byId("redo").disabled = !result.can_redo;
      pending = null;
      byId("space-type-confirmation").hidden = true;
      await refresh();
      await refreshBrowser();
      toast(t("message.changes_saved"));
    } catch (error) {
      toast(error.message);
    }
  }

  byId("space-type-select-all").addEventListener("change", () => {
    byId("space-type-rows").querySelectorAll(".space-type-select")
      .forEach((checkbox) => { checkbox.checked = byId("space-type-select-all").checked; });
    updateReviewAvailability();
  });
  byId("space-type-assignment-field").addEventListener("change", populateValues);
  byId("space-type-assignment-value").addEventListener("change", updateReviewAvailability);
  byId("space-type-review").addEventListener("click", review);
  byId("space-type-cancel").addEventListener("click", () => {
    pending = null;
    byId("space-type-confirmation").hidden = true;
  });
  byId("space-type-confirm").addEventListener("click", confirm);

  return { open, refresh };
}
