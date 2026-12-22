export function createSiteWorkflow({ state, byId, api, t, toast, weatherChanged }) {
  let weatherSession = "";
  let attached = { epw: "", ddy: "" };
  let weatherReady = false;

  function readAttached() {
    if (weatherSession !== state.sessionId) {
      weatherSession = state.sessionId;
      weatherReady = false;
      try {
        attached = JSON.parse(
          sessionStorage.getItem(`btapUiSiteWeather:${weatherSession}`) || "{}",
        );
      } catch {
        attached = {};
      }
      attached = {
        epw: typeof attached.epw === "string" ? attached.epw : "",
        ddy: typeof attached.ddy === "string" ? attached.ddy : "",
      };
    }
  }

  function renderAttached() {
    readAttached();
    for (const kind of ["epw", "ddy"]) {
      const label = byId(`site-${kind}-attached`);
      label.textContent = attached[kind]
        ? t("site.weather_attached").replace("{file}", attached[kind])
        : weatherReady
          ? t("site.weather_attached_unknown")
          : t("site.weather_not_attached");
      label.dataset.runtimeText = "true";
    }
  }

  async function load() {
    if (!state.sessionId) return;
    byId("site-weather-error").textContent = "";
    const site = await api(`/api/models/${state.sessionId}/site`);
    byId("site-name").value = site.name;
    byId("site-latitude").value = String(site.latitude);
    byId("site-longitude").value = String(site.longitude);
    byId("site-time-zone").value = String(site.time_zone);
    byId("site-elevation").value = String(site.elevation);

    readAttached();
    const status = await api("/api/compliance/status");
    byId("site-weather-fields").hidden = !status.available;
    if (!status.available) return;
    const weather = await api(
      `/api/models/${state.sessionId}/compliance/weather/epw`,
    );
    weatherReady = weather.ready;
    renderAttached();
  }

  async function save() {
    if (!byId("site-form").reportValidity()) return;
    const payload = {
      name: byId("site-name").value,
      latitude: Number(byId("site-latitude").value),
      longitude: Number(byId("site-longitude").value),
      time_zone: Number(byId("site-time-zone").value),
      elevation: Number(byId("site-elevation").value),
    };
    byId("site-save").disabled = true;
    try {
      const result = await api(`/api/models/${state.sessionId}/site`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      byId("site-name").value = result.name;
      byId("site-latitude").value = String(result.latitude);
      byId("site-longitude").value = String(result.longitude);
      byId("site-time-zone").value = String(result.time_zone);
      byId("site-elevation").value = String(result.elevation);
      byId("undo").disabled = !result.can_undo;
      byId("redo").disabled = !result.can_redo;
      toast(t("site.saved"));
    } catch (error) {
      toast(error.message);
    } finally {
      byId("site-save").disabled = false;
    }
  }

  async function attachWeather(kind) {
    const input = byId(`site-${kind}-file`);
    const file = input.files[0];
    if (!file || !state.sessionId) return;
    try {
      const weather = await api(
        `/api/models/${state.sessionId}/compliance/weather/${kind}`,
        { method: "PUT", body: file },
      );
      readAttached();
      attached[kind] = file.name;
      weatherReady = weather.ready;
      sessionStorage.setItem(
        `btapUiSiteWeather:${state.sessionId}`,
        JSON.stringify(attached),
      );
      renderAttached();
      byId("site-weather-error").textContent = "";
      input.value = "";
      if (weatherChanged) await weatherChanged();
    } catch (error) {
      byId("site-weather-error").textContent = error.message;
      toast(error.message);
    }
  }

  byId("site-save").addEventListener("click", save);
  byId("site-epw-file").addEventListener("change", () => attachWeather("epw"));
  byId("site-ddy-file").addEventListener("change", () => attachWeather("ddy"));

  return { load, translate: renderAttached };
}
