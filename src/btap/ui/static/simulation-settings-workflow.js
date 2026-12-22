const TIMESTEPS_PER_HOUR = [1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60];

export function createSimulationSettingsWorkflow({
  state, byId, api, t, tf, toast,
}) {
  let request = 0;

  function valuesFromForm() {
    return {
      start_month: Number(byId("simulation-start-month").value),
      start_day: Number(byId("simulation-start-day").value),
      end_month: Number(byId("simulation-end-month").value),
      end_day: Number(byId("simulation-end-day").value),
      timesteps_per_hour: Number(byId("simulation-timesteps").value),
    };
  }

  function render(settings) {
    byId("simulation-start-month").value = settings.start_month;
    byId("simulation-start-day").value = settings.start_day;
    byId("simulation-end-month").value = settings.end_month;
    byId("simulation-end-day").value = settings.end_day;
    byId("simulation-timesteps").value = settings.timesteps_per_hour;
  }

  function setEnabled(enabled) {
    for (const id of [
      "simulation-start-month",
      "simulation-start-day",
      "simulation-end-month",
      "simulation-end-day",
      "simulation-timesteps",
      "simulation-settings-save",
    ]) {
      byId(id).disabled = !enabled;
    }
  }

  function validDate(month, day) {
    if (!Number.isInteger(month) || !Number.isInteger(day) || month < 1 || month > 12) {
      return false;
    }
    const daysInMonth = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    return day >= 1 && day <= daysInMonth[month - 1];
  }

  function validate(settings) {
    if (
      !validDate(settings.start_month, settings.start_day)
      || !validDate(settings.end_month, settings.end_day)
    ) {
      return t("simulation_settings.invalid_date");
    }
    const start = settings.start_month * 100 + settings.start_day;
    const end = settings.end_month * 100 + settings.end_day;
    if (end < start) return t("simulation_settings.invalid_range");
    if (!TIMESTEPS_PER_HOUR.includes(settings.timesteps_per_hour)) {
      return t("simulation_settings.invalid_timestep");
    }
    return "";
  }

  function buildTimestepOptions() {
    const select = byId("simulation-timesteps");
    select.replaceChildren(...TIMESTEPS_PER_HOUR.map((count) => {
      const minutes = 60 / count;
      const label = tf("simulation_settings.timestep_option", {
        count: String(count),
        minutes: String(minutes),
      });
      return new Option(label, String(count));
    }));
  }

  async function open() {
    const currentRequest = ++request;
    const status = byId("simulation-settings-status");
    status.textContent = "";
    setEnabled(Boolean(state.sessionId));
    if (!state.sessionId) {
      status.textContent = t("simulation_settings.load_model");
      return;
    }
    try {
      const result = await api(
        `/api/models/${state.sessionId}/simulation-settings`,
      );
      if (currentRequest !== request) return;
      render(result);
      setEnabled(true);
    } catch (error) {
      if (currentRequest === request) {
        status.textContent = error.message;
        toast(error.message);
      }
    }
  }

  async function save(event) {
    event.preventDefault();
    const form = byId("simulation-settings-form");
    if (!state.sessionId || !form.reportValidity()) return;

    const settings = valuesFromForm();
    const invalidMessage = validate(settings);
    if (invalidMessage) {
      toast(invalidMessage);
      return;
    }

    const button = byId("simulation-settings-save");
    button.disabled = true;
    byId("simulation-settings-status").textContent = "";
    try {
      const result = await api(
        `/api/models/${state.sessionId}/simulation-settings`,
        { method: "PUT", body: JSON.stringify(settings) },
      );
      byId("undo").disabled = !result.can_undo;
      byId("redo").disabled = !result.can_redo;
      render(result.settings);
      byId("simulation-settings-status").textContent = t("simulation_settings.saved");
    } catch (error) {
      toast(error.message);
    } finally {
      button.disabled = false;
    }
  }

  buildTimestepOptions();
  byId("simulation-settings-form").addEventListener("submit", (event) => {
    void save(event);
  });

  return { open, refreshLabels: buildTimestepOptions };
}
