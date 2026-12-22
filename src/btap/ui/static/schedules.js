export function createScheduleWorkflow({
  state, byId, api, t, tf, toast, refreshBrowser, openBrowserObject, renderLayers,
}) {
  function renderScheduleRuleset(container, object) {
    const editor = document.createElement("section");
    editor.className = "schedule-rule-editor";
    const heading = document.createElement("h4");
    heading.textContent = t("form.rules_priority");
    const status = document.createElement("p");
    status.className = "schedule-rule-status";
    status.textContent = t("form.loading_rules");
    const context = document.createElement("section");
    context.className = "schedule-context";
    context.setAttribute("aria-label", t("form.schedule_context"));
    const createForm = document.createElement("form");
    createForm.className = "schedule-rule-create";
    const createHeading = document.createElement("h4");
    createHeading.textContent = t("form.add_calendar_rule");
    const nameLabel = document.createElement("label");
    nameLabel.textContent = t("form.schedule_rule_name");
    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.required = true;
    nameInput.maxLength = 2000;
    nameLabel.append(nameInput);
    const dateFields = document.createElement("div");
    dateFields.className = "schedule-date-fields";
    const dateInputs = {};
    for (const [key, labelKey, min, max, initial] of [
      ["start_month", "form.schedule_start_month", 1, 12, 1],
      ["start_day", "form.schedule_start_day", 1, 31, 1],
      ["end_month", "form.schedule_end_month", 1, 12, 12],
      ["end_day", "form.schedule_end_day", 1, 31, 31],
    ]) {
      const label = document.createElement("label");
      label.textContent = t(labelKey);
      const input = document.createElement("input");
      input.type = "number";
      input.min = String(min);
      input.max = String(max);
      input.step = "1";
      input.required = true;
      input.value = String(initial);
      dateInputs[key] = input;
      label.append(input);
      dateFields.append(label);
    }
    const weekdays = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
    const dayLabels = weekdays.map((day) => {
      const label = document.createElement("label");
      label.className = "schedule-weekday";
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = day;
      input.checked = day !== "Sunday" && day !== "Saturday";
      label.append(input, document.createTextNode(t(`form.weekday_${day.toLowerCase()}`)));
      return { day, label, input };
    });
    const daysFieldset = document.createElement("fieldset");
    daysFieldset.className = "schedule-weekdays";
    const daysLegend = document.createElement("legend");
    daysLegend.textContent = t("form.schedule_weekdays");
    daysFieldset.append(daysLegend, ...dayLabels.map((item) => item.label));
    const createButton = document.createElement("button");
    createButton.type = "submit";
    createButton.textContent = t("form.add_calendar_rule");
    createForm.append(createHeading, nameLabel, dateFields, daysFieldset, createButton);
    const list = document.createElement("ol");
    list.className = "schedule-rule-list";
    editor.append(heading, context, status, createForm, list);
    container.append(editor);

    createForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!createForm.reportValidity()) return;
      const selectedDays = dayLabels
        .filter((item) => item.input.checked)
        .map((item) => item.day);
      if (!selectedDays.length) {
        toast(t("form.schedule_choose_weekday"));
        return;
      }
      createButton.disabled = true;
      try {
        const changed = await api(`/api/models/${state.sessionId}/commands`, {
          method: "POST",
          body: JSON.stringify({
            type: "add_schedule_rule",
            ruleset_handle: object.handle,
            name: nameInput.value,
            start_month: Number(dateInputs.start_month.value),
            start_day: Number(dateInputs.start_day.value),
            end_month: Number(dateInputs.end_month.value),
            end_day: Number(dateInputs.end_day.value),
            weekdays: selectedDays,
          }),
        });
        byId("undo").disabled = !changed.can_undo;
        byId("redo").disabled = !changed.can_redo;
        nameInput.value = "";
        await refreshBrowser();
        await loadRules();
      } catch (error) {
        toast(error.message);
      } finally {
        createButton.disabled = false;
      }
    });

    const loadRules = async () => {
      status.textContent = t("form.loading_rules");
      list.replaceChildren();
      context.replaceChildren();
      try {
        const result = await api(
          `/api/models/${state.sessionId}/schedule-rules?ruleset_handle=${encodeURIComponent(object.handle)}`,
        );
        const addReference = (labelKey, reference) => {
          const label = document.createElement("span");
          label.className = "schedule-context-label";
          label.textContent = `${t(labelKey)}: `;
          if (!reference) {
            label.append(document.createTextNode(t("form.not_assigned")));
            context.append(label);
            return;
          }
          const button = document.createElement("button");
          button.type = "button";
          button.className = "schedule-reference secondary";
          button.textContent = `${reference.type}: ${reference.name}`;
          button.disabled = !state.catalog?.objects[reference.type];
          button.addEventListener("click", () => {
            void openBrowserObject(reference.type, reference.handle, reference.name);
          });
          label.append(button);
          context.append(label);
        };
        addReference("form.schedule_default_day", result.default_day);
        addReference("form.schedule_type_limits", result.type_limits);
        const shared = document.createElement("div");
        shared.className = "schedule-shared";
        const sharedSummary = document.createElement("p");
        sharedSummary.textContent = result.shared_by.length
          ? tf("form.shared_by", { count: String(result.shared_by.length) })
          : t("form.schedule_no_shares");
        shared.append(sharedSummary);
        if (result.shared_by.length) {
          const sharedList = document.createElement("ul");
          for (const item of result.shared_by) {
            const row = document.createElement("li");
            const button = document.createElement("button");
            button.type = "button";
            button.className = "schedule-reference secondary";
            button.textContent = `${item.type}: ${item.name}`;
            button.disabled = !state.catalog?.objects[item.type];
            button.addEventListener("click", () => {
              void openBrowserObject(item.type, item.handle, item.name);
            });
            row.append(button);
            sharedList.append(row);
          }
          shared.append(sharedList);
        }
        context.append(shared);
        status.textContent = result.total
          ? `${result.total} rule${result.total === 1 ? "" : "s"}; lower numbers run first.`
          : "No schedule rules; the default day schedule applies.";
        if (result.truncated) {
          status.textContent += ` Showing the first ${result.items.length} rules.`;
        }
        for (const rule of result.items) {
          const row = document.createElement("li");
          row.className = "schedule-rule-row";
          const details = document.createElement("div");
          details.className = "schedule-rule-details";
          const title = document.createElement("button");
          title.type = "button";
          title.className = "schedule-rule-title secondary";
          title.textContent = tf("form.priority_rule", {
            number: String(rule.priority + 1),
            name: rule.name,
          });
          title.setAttribute("aria-label", tf("form.edit_schedule_rule", { name: rule.name }));
          title.addEventListener("click", () => {
            void openBrowserObject("Schedule:Rule", rule.handle, rule.name);
          });
          const schedule = document.createElement("span");
          schedule.textContent = tf("form.day_profile", { name: rule.day_schedule_name });
          const days = document.createElement("span");
          days.textContent = rule.applies_to.length
            ? rule.applies_to.join(", ")
            : "No weekdays selected";
          const dates = document.createElement("span");
          dates.textContent = rule.start_month && rule.start_day
            ? `Date range: ${rule.start_month}/${rule.start_day}–${rule.end_month}/${rule.end_day}`
            : `Date rule: ${rule.date_specification_type || "not specified"}`;
          details.append(title, schedule, days, dates);
          const actions = document.createElement("div");
          actions.className = "schedule-rule-actions";
          const moves = [
            [t("form.move_up"), tf("form.move_rule_up", { name: rule.name }), -1],
            [t("form.move_down"), tf("form.move_rule_down", { name: rule.name }), 1],
          ];
          for (const [label, accessibleName, delta] of moves) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "secondary";
            button.textContent = label;
            button.setAttribute("aria-label", accessibleName);
            button.disabled = rule.priority + delta < 0
              || rule.priority + delta >= result.total;
            button.addEventListener("click", async () => {
              button.disabled = true;
              try {
                const changed = await api(
                  `/api/models/${state.sessionId}/commands`,
                  {
                    method: "POST",
                    body: JSON.stringify({
                      type: "set_schedule_rule_priority",
                      ruleset_handle: object.handle,
                      rule_handle: rule.handle,
                      priority: rule.priority + delta,
                    }),
                  },
                );
                byId("undo").disabled = !changed.can_undo;
                byId("redo").disabled = !changed.can_redo;
                await loadRules();
              } catch (error) {
                button.disabled = false;
                toast(error.message);
              }
            });
            actions.append(button);
          }
          row.append(details, actions);
          list.append(row);
        }
      } catch (error) {
        status.textContent = t("form.unable_rules");
        toast(error.message);
      }
    };
    void loadRules();
  }

  function renderScheduleDay(container, schema, object) {
    const fields = schema.extensible_group || [];
    const hourField = fields.find((field) => field.name === "Hour");
    const minuteField = fields.find((field) => field.name === "Minute");
    const valueField = fields.find((field) => field.name === "Value Until Time");
    if (!hourField || !minuteField || !valueField) return;

    const groups = object.extensible_groups || [];
    const editor = document.createElement("section");
    editor.className = "schedule-editor";
    const title = document.createElement("h4");
    title.textContent = t("form.daily_profile");
    editor.append(title);
    const chart = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    chart.classList.add("daily-profile-chart");
    chart.setAttribute("viewBox", "0 0 720 220");
    chart.setAttribute("role", "img");
    chart.setAttribute("aria-label", t("form.daily_chart"));
    const completeGroups = groups.every((group) =>
      [hourField.id, minuteField.id, valueField.id].every(
        (fieldId) => String(group[fieldId] ?? "").trim() !== "",
      )
    );
    if (groups.length && completeGroups) {
      const values = groups.map((group) => ({
        time: Number(group[hourField.id]) * 60 + Number(group[minuteField.id]),
        value: Number(group[valueField.id]),
      }));
      if (
        values.every((point, index) =>
          Number.isFinite(point.time)
          && Number.isFinite(point.value)
          && point.time >= 0
          && point.time <= 1440
          && (index === 0 || point.time > values[index - 1].time)
        )
      ) {
        const min = Math.min(...values.map((point) => point.value));
        const max = Math.max(...values.map((point) => point.value));
        const range = max - min || 1;
        const x = (time) => 48 + (time / 1440) * 640;
        const y = (value) => 176 - ((value - min) / range) * 144;
        const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        let points = `M ${x(0)} ${y(values[0].value)}`;
        values.forEach((point, index) => {
          points += ` L ${x(point.time)} ${y(point.value)}`;
          if (index + 1 < values.length) {
            points += ` L ${x(point.time)} ${y(values[index + 1].value)}`;
          }
        });
        path.setAttribute("d", points);
        path.setAttribute("class", "daily-profile-line");
        chart.append(path);
        const axis = document.createElementNS("http://www.w3.org/2000/svg", "path");
        axis.setAttribute("d", "M 48 184 H 688");
        axis.setAttribute("class", "daily-profile-axis");
        chart.append(axis);
        for (const hour of [0, 6, 12, 18, 24]) {
          const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
          label.setAttribute("x", String(x(hour * 60)));
          label.setAttribute("y", "207");
          label.setAttribute("text-anchor", hour === 0 ? "start" : hour === 24 ? "end" : "middle");
          label.textContent = `${String(hour).padStart(2, "0")}:00`;
          chart.append(label);
        }
      }
    }
    if (!chart.querySelector("path")) {
      const empty = document.createElement("p");
      empty.className = "schedule-chart-empty";
      empty.textContent = t("form.empty_profile");
      editor.append(empty);
    } else {
      editor.append(chart);
    }

    const table = document.createElement("table");
    table.className = "schedule-profile-table";
    const header = document.createElement("tr");
    for (const field of [hourField, minuteField, valueField]) {
      const cell = document.createElement("th");
      cell.scope = "col";
      cell.textContent = field.name;
      header.append(cell);
    }
    const actionHeader = document.createElement("th");
    actionHeader.scope = "col";
    actionHeader.textContent = t("form.actions");
    header.append(actionHeader);
    const tableHead = document.createElement("thead");
    tableHead.append(header);
    const tableBody = document.createElement("tbody");
    table.append(tableHead, tableBody);
    editor.append(table);

    const refresh = async () => {
      const updated = await api(
        `/api/models/${state.sessionId}/objects/${encodeURIComponent(object.handle)}`,
      );
      renderLayers(container, schema, updated);
    };
    const updateHistory = (result) => {
      byId("undo").disabled = !result.can_undo;
      byId("redo").disabled = !result.can_redo;
    };
    const setBusy = (busy) => {
      editor.querySelectorAll("input, button").forEach((control) => {
        control.disabled = busy || control.dataset.disabledByMinimum === "true";
      });
    };
    const scheduleTime = (hour, minute) => {
      if (String(hour).trim() === "" || String(minute).trim() === "") return null;
      const hours = Number(hour);
      const minutes = Number(minute);
      if (
        !Number.isInteger(hours)
        || !Number.isInteger(minutes)
        || (hourField.minimum !== null && hours < hourField.minimum)
        || (hourField.maximum !== null && hours > hourField.maximum)
        || (minuteField.minimum !== null && minutes < minuteField.minimum)
        || (minuteField.maximum !== null && minutes > minuteField.maximum)
      ) {
        return null;
      }
      const total = hours * 60 + minutes;
      return total >= 0 && total <= 1440 ? total : null;
    };
    const setGroupField = async (groupIndex, field, input, previous) => {
      if (!input.value) {
        input.value = previous;
        toast(tf("message.required_field", { field: field.name }));
        return;
      }
      const nextGroups = groups.map((group) => ({ ...group }));
      nextGroups[groupIndex][field.id] = input.value;
      const newTime = scheduleTime(
        nextGroups[groupIndex][hourField.id],
        nextGroups[groupIndex][minuteField.id],
      );
      if (
        newTime === null
        || nextGroups.some((group, index) => index !== groupIndex
          && scheduleTime(group[hourField.id], group[minuteField.id]) === newTime)
      ) {
        input.value = previous;
        toast(t("message.unique_interval"));
        return;
      }
      setBusy(true);
      let committed = false;
      try {
        const result = await api(`/api/models/${state.sessionId}/commands`, {
          method: "POST",
          body: JSON.stringify({
            type: "update_schedule_day_value",
            handle: object.handle,
            group_index: groupIndex,
            hour: nextGroups[groupIndex][hourField.id],
            minute: nextGroups[groupIndex][minuteField.id],
            value: nextGroups[groupIndex][valueField.id],
          }),
        });
        committed = true;
        updateHistory(result);
        await refresh();
      } catch (error) {
        if (!committed) {
          input.value = previous;
          setBusy(false);
        }
        toast(error.message);
      }
    };

    groups.forEach((group, groupIndex) => {
      const row = document.createElement("tr");
      for (const field of [hourField, minuteField, valueField]) {
        const cell = document.createElement("td");
        const input = document.createElement("input");
        input.type = "number";
        input.value = group[field.id] ?? "";
        input.dataset.fieldId = field.id;
        input.dataset.groupIndex = String(groupIndex);
        input.setAttribute(
          "aria-label",
          tf("form.interval_field", {
            field: field.name,
            number: String(groupIndex + 1),
          }),
        );
        if (field.minimum !== null) input.min = field.minimum;
        if (field.maximum !== null) input.max = field.maximum;
        input.step = field.type === "integer" ? "1" : "any";
        input.addEventListener("change", () => {
          void setGroupField(groupIndex, field, input, group[field.id] ?? "");
        });
        cell.append(input);
        row.append(cell);
      }
      const actions = document.createElement("td");
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "secondary";
      remove.textContent = t("form.remove");
      remove.setAttribute(
        "aria-label",
        tf("form.remove_interval", { number: String(groupIndex + 1) }),
      );
      remove.dataset.disabledByMinimum = String(
        groups.length <= schema.minimum_extensible_groups
      );
      remove.disabled = remove.dataset.disabledByMinimum === "true";
      remove.addEventListener("click", async () => {
        setBusy(true);
        let committed = false;
        try {
          const result = await api(`/api/models/${state.sessionId}/commands`, {
            method: "POST",
            body: JSON.stringify({
              type: "remove_schedule_day_value",
              handle: object.handle,
              group_index: groupIndex,
            }),
          });
          committed = true;
          updateHistory(result);
          await refresh();
        } catch (error) {
          if (!committed) setBusy(false);
          toast(error.message);
        }
      });
      actions.append(remove);
      row.append(actions);
      tableBody.append(row);
    });

    const addRow = document.createElement("tr");
    const newValues = {};
    for (const field of [hourField, minuteField, valueField]) {
      const cell = document.createElement("td");
      const input = document.createElement("input");
      input.type = "number";
      input.dataset.fieldId = field.id;
      input.setAttribute("aria-label", tf("form.new_interval_field", { field: field.name }));
      if (field.minimum !== null) input.min = field.minimum;
      if (field.maximum !== null) input.max = field.maximum;
      input.step = field.type === "integer" ? "1" : "any";
      newValues[field.id] = input;
      cell.append(input);
      addRow.append(cell);
    }
    const addAction = document.createElement("td");
    const add = document.createElement("button");
    add.type = "button";
    add.textContent = t("form.add_interval");
    add.addEventListener("click", async () => {
      const inputs = Object.values(newValues);
      if (inputs.some((input) => !input.value)) {
        toast(t("message.enter_interval"));
        return;
      }
      const time = scheduleTime(
        newValues[hourField.id].value,
        newValues[minuteField.id].value,
      );
      const duplicateTime = groups.some((group) =>
        scheduleTime(group[hourField.id], group[minuteField.id]) === time
      );
      if (time === null || duplicateTime) {
        toast(t("message.unique_new_interval"));
        return;
      }
      setBusy(true);
      let committed = false;
      try {
        const result = await api(`/api/models/${state.sessionId}/commands`, {
          method: "POST",
          body: JSON.stringify({
            type: "add_schedule_day_value",
            handle: object.handle,
            hour: newValues[hourField.id].value,
            minute: newValues[minuteField.id].value,
            value: newValues[valueField.id].value,
          }),
        });
        committed = true;
        updateHistory(result);
        await refresh();
      } catch (error) {
        if (!committed) setBusy(false);
        toast(error.message);
      }
    });
    addAction.append(add);
    addRow.append(addAction);
    tableBody.append(addRow);
    container.append(editor);
  }
  return { renderRuleset: renderScheduleRuleset, renderDay: renderScheduleDay };
}
