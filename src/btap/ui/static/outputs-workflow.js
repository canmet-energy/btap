"use strict";

export function createOutputsWorkflow({ state, byId, api, t, tf, toast }) {
  const form = byId("outputs-form");
  const variableInput = byId("output-variable-name");
  const frequencySelect = byId("output-reporting-frequency");
  const addButton = byId("output-add");
  const status = byId("outputs-status");
  const list = byId("output-request-list");
  let request = 0;
  let frequencies = [];

  function renderItems(items) {
    list.replaceChildren();
    if (!items.length) {
      const empty = document.createElement("li");
      empty.className = "small";
      empty.textContent = t("outputs.none");
      list.append(empty);
      return;
    }
    for (const item of items) {
      const row = document.createElement("li");
      row.className = "output-request-row";
      row.dataset.variableName = item.variable_name;
      row.dataset.keyValue = item.key_value;
      row.dataset.reportingFrequency = item.reporting_frequency;
      row.textContent = `${item.variable_name} · ${item.key_value} · ${item.reporting_frequency}`;
      list.append(row);
    }
  }

  async function refresh() {
    const currentRequest = ++request;
    if (!state.sessionId) {
      status.textContent = t("outputs.load_model");
      list.replaceChildren();
      frequencySelect.disabled = true;
      addButton.disabled = true;
      return;
    }
    status.textContent = t("outputs.loading");
    frequencySelect.disabled = true;
    addButton.disabled = true;
    try {
      const result = await api(`/api/models/${state.sessionId}/output-variables`);
      if (currentRequest !== request) return;
      frequencies = result.reporting_frequencies;
      const selectedFrequency = frequencySelect.value;
      frequencySelect.replaceChildren();
      for (const frequency of frequencies) {
        frequencySelect.add(new Option(frequency, frequency));
      }
      const preferredFrequency = selectedFrequency || (
        frequencies.includes("Hourly") ? "Hourly" : frequencies[0]
      );
      if (frequencies.includes(preferredFrequency)) {
        frequencySelect.value = preferredFrequency;
      }
      frequencySelect.disabled = false;
      addButton.disabled = false;
      status.textContent = tf("outputs.count", { count: String(result.total) });
      if (result.truncated) status.textContent += ` ${t("outputs.truncated")}`;
      renderItems(result.items);
    } catch (error) {
      if (currentRequest !== request) return;
      list.replaceChildren();
      status.textContent = error.message;
      toast(error.message);
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity() || !state.sessionId) return;
    addButton.disabled = true;
    try {
      const changed = await api(`/api/models/${state.sessionId}/commands`, {
        method: "POST",
        body: JSON.stringify({
          type: "add_output_variable",
          variable_name: variableInput.value,
          reporting_frequency: frequencySelect.value,
        }),
      });
      byId("undo").disabled = !changed.can_undo;
      byId("redo").disabled = !changed.can_redo;
      variableInput.value = "";
      await refresh();
      toast(t("outputs.added"));
    } catch (error) {
      toast(error.message);
    } finally {
      addButton.disabled = !state.sessionId || !frequencies.length;
    }
  });

  return { refresh };
}
