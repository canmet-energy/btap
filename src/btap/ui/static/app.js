"use strict";

// A desktop shell passes its per-launch token in the URL fragment, which is
// never sent to the server; keep it for this tab and remove it from the URL.
const launchToken = new URLSearchParams(window.location.hash.slice(1)).get("token");
if (launchToken) {
  sessionStorage.setItem("btapUiToken", launchToken);
  history.replaceState(null, "", window.location.pathname + window.location.search);
}

const state = {
  token: sessionStorage.getItem("btapUiToken") || "",
  sessionId: "",
  locale: navigator.language.toLowerCase().startsWith("fr") ? "fr" : "en",
  translations: {},
  englishKeys: {},
  catalogTranslations: { labels: {}, sections: {} },
  unitSystem: "SI",
  catalog: null,
  relationshipCatalog: null,
  hvacAuthoring: false,
  hvacDiagramsAvailable: false,
  hvacDiagramRequest: 0,
  plantConnection: false,
  topology: null,
  deletionPreview: null,
  airZonePreview: null,
  airSupplyPreview: null,
  plantDisconnectPreview: null,
  priorityPreview: null,
  hvacTemplates: [],
  hvacZoneEligibility: [],
  hvacPreview: null,
  complianceAvailable: false,
  complianceWeatherReady: false,
  compliancePreflightPassed: false,
  complianceJobId: null,
  compliancePollTimer: null,
  browseMode: false,
  spec: null,
};
const byId = (id) => document.getElementById(id);
let toastTimer;
let localeRequest = 0;

function t(key) {
  return state.translations[key] || key;
}

function tf(key, values) {
  return Object.entries(values).reduce(
    (text, [name, value]) => text.replaceAll(`{${name}}`, value),
    t(key),
  );
}

function tText(text) {
  const key = state.englishKeys[text];
  return key ? t(key) : text;
}

function tCatalog(text, group) {
  return state.catalogTranslations[group]?.[text] || text;
}

function focusSummary(id) {
  byId(id)?.focus();
}

function applyTranslations(bundle) {
  state.locale = bundle.locale;
  state.translations = bundle.strings;
  state.catalogTranslations = bundle.catalog || { labels: {}, sections: {} };
  state.englishKeys = Object.fromEntries(
    Object.entries(bundle.english || {}).map(([key, source]) => [source, key]),
  );
  document.documentElement.lang = state.locale;
  byId("language").value = state.locale;
  document.querySelectorAll("[data-i18n]").forEach((element) => {
    if (element.dataset.runtimeText !== "true") {
      element.textContent = t(element.dataset.i18n);
    }
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((element) => {
    element.placeholder = t(element.dataset.i18nPlaceholder);
  });
  document.querySelectorAll("[data-i18n-aria-label]").forEach((element) => {
    element.setAttribute("aria-label", t(element.dataset.i18nAriaLabel));
  });
  document.body.dataset.translationsReady = "true";
}

async function setLocale(locale) {
  const request = ++localeRequest;
  const bundle = await api(`/api/ui/translations?locale=${encodeURIComponent(locale)}`);
  if (request !== localeRequest) return;
  applyTranslations(bundle);
  if (state.spec?.version === 2) state.spec.locale = state.locale;
  renderBrowserTree();
  if (browser.type) byId("object-pane-title").textContent = typeLabel(browser.type);
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (state.token) headers.set("Authorization", `Bearer ${state.token}`);
  if (options.body && !(options.body instanceof Blob)) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers });
  if (
    response.status === 401
    && !state.token
    && (response.headers.get("www-authenticate") || "").startsWith("Bearer")
  ) {
    state.token = window.prompt("API token (configured by the server operator)") || "";
    sessionStorage.setItem("btapUiToken", state.token);
    if (state.token) return api(path, options);
  }
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json") ? await response.json() : await response.blob();
  if (!response.ok) throw new Error(body.error || `Request failed (${response.status})`);
  if (
    state.sessionId
    && path.startsWith(`/api/models/${state.sessionId}/`)
    && Number.isInteger(body?.revision)
  ) {
    state.compliancePreflightPassed = false;
    updateComplianceButtons();
    if (state.hvacDiagramsAvailable && browser.view === "hvac") {
      void refreshHvacDiagrams();
    }
  }
  return body;
}

function toast(message) {
  const node = byId("toast");
  node.textContent = tText(message);
  if (node.dataset.i18n) delete node.dataset.i18n;
  node.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.remove("show"), 3200);
}

async function loadCatalog() {
  [state.catalog, state.relationshipCatalog] = await Promise.all([
    api("/api/catalog"),
    api("/api/relationships"),
  ]);
  renderBrowserTree();
}

async function uploadModel() {
  const file = byId("model-file").files[0];
  if (!file) return;
  const previousSession = state.sessionId;
  const result = await api("/api/models", { method: "POST", body: file });
  if (state.compliancePollTimer) clearTimeout(state.compliancePollTimer);
  state.sessionId = result.session_id;
  sessionStorage.setItem("btapUiSession", state.sessionId);
  state.complianceJobId = null;
  state.complianceWeatherReady = false;
  state.compliancePreflightPassed = false;
  byId("model-state").textContent = tf("model.loaded", {
    filename: file.name,
    count: String(result.objects.total),
  });
  byId("model-state").dataset.runtimeText = "true";
  byId("download").disabled = false;
  byId("undo").disabled = true;
  byId("redo").disabled = true;
  clearInspector();
  await startBrowser().catch((error) => toast(error.message));
  if (previousSession && previousSession !== state.sessionId) {
    try {
      await api(`/api/models/${previousSession}`, { method: "DELETE" });
    } catch (error) {
      toast(`Previous session cleanup failed: ${error.message}`);
    }
  }
  await Promise.all([
    loadHvacAuthoring().catch((error) => toast(error.message)),
    loadComplianceAuthoring().catch((error) => toast(error.message)),
  ]);
  toast("Model loaded into a temporary server-side session.");
}

function complianceOptions() {
  const options = { code: byId("compliance-code").value };
  const storeys = byId("compliance-storeys").value.trim();
  if (storeys) options.storeys = Number(storeys);
  return options;
}

function updateComplianceButtons() {
  const ready = state.sessionId && state.complianceAvailable && state.complianceWeatherReady;
  byId("compliance-preflight").disabled = !ready;
  byId("compliance-submit").disabled = !ready || !state.compliancePreflightPassed;
}

function clearComplianceResults() {
  state.compliancePreflightPassed = false;
  byId("compliance-preflight-result").hidden = true;
  byId("compliance-issues").replaceChildren();
  byId("compliance-job-result").hidden = true;
  byId("compliance-report").replaceChildren();
  byId("compliance-audit").replaceChildren();
  updateComplianceButtons();
}

async function loadComplianceAuthoring() {
  const status = await api("/api/compliance/status");
  state.complianceAvailable = status.available;
  byId("compliance-tab").hidden = !status.available || !state.sessionId;
  byId("compliance-card").hidden = !status.available || !state.sessionId || browser.view !== "compliance";
  if (!status.available || !state.sessionId) return;
  const weather = await api(
    `/api/models/${state.sessionId}/compliance/weather/epw`,
  );
  state.complianceWeatherReady = weather.ready;
  byId("compliance-weather-state").textContent = weather.ready
    ? "EPW and DDY are ready."
    : "Upload both weather files.";
  updateComplianceButtons();
}

async function uploadComplianceWeather(kind) {
  const input = byId(kind === "epw" ? "compliance-epw" : "compliance-ddy");
  const file = input.files[0];
  if (!file || !state.sessionId) return;
  clearComplianceResults();
  try {
    const result = await api(
      `/api/models/${state.sessionId}/compliance/weather/${kind}`,
      { method: "PUT", body: file },
    );
    state.complianceWeatherReady = result.ready;
    byId("compliance-weather-state").textContent = result.ready
      ? "EPW and DDY are ready."
      : `${kind.toUpperCase()} uploaded; upload the other weather file.`;
  } catch (error) {
    state.complianceWeatherReady = false;
    byId("compliance-weather-state").textContent = error.message;
  }
  updateComplianceButtons();
}

function renderComplianceObjectLinks(container, objects) {
  for (const object of objects || []) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary compliance-link";
    button.textContent = `Open ${object.object_type}: ${object.name}`;
    button.addEventListener("click", () => {
      void openComplianceObject(object).catch((error) => toast(error.message));
    });
    item.append(button);
    container.append(item);
  }
}

async function openComplianceObject(object) {
  const schema = state.catalog?.objects[object.object_type];
  if (!schema) throw new Error(`No form catalog is available for ${object.object_type}.`);
  await openBrowserObject(object.object_type, object.handle, object.name);
  const field = schema.fields.find((item) => item.name === (object.fields || [])[0]);
  const input = field && byId("form-canvas").querySelector(`[data-field-id="${field.id}"]`);
  if (input) input.focus();
}

async function runCompliancePreflight() {
  clearComplianceResults();
  byId("compliance-preflight").disabled = true;
  try {
    const result = await api(
      `/api/models/${state.sessionId}/compliance/preflight`,
      { method: "POST", body: JSON.stringify(complianceOptions()) },
    );
    state.compliancePreflightPassed = result.passed;
    byId("compliance-preflight-title").textContent = result.passed
      ? t("compliance.preflight_passed")
      : t("compliance.preflight_refused");
    byId("compliance-preflight-message").textContent = result.message;
    const list = byId("compliance-issues");
    for (const issue of result.issues || []) {
      const item = document.createElement("li");
      const title = document.createElement("strong");
      title.textContent = issue.title;
      const message = document.createElement("p");
      message.textContent = `${issue.message} ${issue.fix}`;
      const objects = document.createElement("ul");
      renderComplianceObjectLinks(objects, issue.objects);
      item.append(title, message, objects);
      list.append(item);
    }
    byId("compliance-preflight-result").hidden = false;
    focusSummary("compliance-preflight-title");
    if (result.audit_entries?.length) renderComplianceAudit(result.audit_entries);
  } catch (error) {
    byId("compliance-preflight-title").textContent = t("compliance.preflight_failed");
    byId("compliance-preflight-message").textContent = error.message;
    byId("compliance-preflight-result").hidden = false;
    focusSummary("compliance-preflight-title");
  } finally {
    updateComplianceButtons();
  }
}

function renderComplianceAudit(entries) {
  const section = document.createElement("section");
  const heading = document.createElement("h4");
  heading.textContent = t("compliance.audit_trail");
  const list = document.createElement("ul");
  for (const entry of entries || []) {
    const item = document.createElement("li");
    item.textContent = [
      entry.level,
      entry.action,
      entry.target,
      entry.value === undefined ? "" : JSON.stringify(entry.value),
      entry.article ? `Article ${entry.article}` : "",
      entry.ruling ? `Ruling ${entry.ruling}` : "",
      entry.ahj ? `AHJ ${entry.ahj}` : "",
    ].filter(Boolean).join(" · ");
    const links = document.createElement("ul");
    renderComplianceObjectLinks(links, entry.object_links);
    item.append(links);
    list.append(item);
  }
  section.append(heading, list);
  byId("compliance-audit").replaceChildren(section);
}

function renderComplianceJob(job) {
  byId("compliance-job-result").hidden = false;
  byId("compliance-job-state").textContent = tf("compliance.run_state", {
    state: job.state,
  });
  byId("compliance-job-message").textContent = job.error
    || (job.exit_code === null || job.exit_code === undefined
      ? "The queued run is being processed."
      : `CLI exit code ${job.exit_code}.`);
  byId("compliance-cancel").hidden = !["queued", "running"].includes(job.state);
  byId("compliance-report").replaceChildren();
  byId("compliance-audit").replaceChildren();
  if (job.report) {
    const report = job.report;
    const determination = document.createElement("p");
    determination.textContent = tf("compliance.determination", {
      value: report.compliance_determination || "not reported",
    });
    byId("compliance-report").append(determination);
    const reason = report.compliance_determination_reason;
    if (report.compliance_determination === "conditional" && reason) {
      const conditional = document.createElement("section");
      const title = document.createElement("h4");
      title.textContent = t("compliance.conditional");
      conditional.append(title);
      const lines = [
        ...(reason.conditions || []).map((item) => JSON.stringify(item)),
        ...(reason.ahj_must_approve || []),
        reason.if_not_approved,
      ].filter(Boolean);
      const list = document.createElement("ul");
      lines.forEach((text) => {
        const item = document.createElement("li");
        item.textContent = text;
        list.append(item);
      });
      conditional.append(list);
      byId("compliance-report").append(conditional);
    }
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = t("compliance.full_report");
    const pre = document.createElement("pre");
    pre.textContent = JSON.stringify(report, null, 2);
    details.append(summary, pre);
    byId("compliance-report").append(details);
  }
  if (job.audit_entries) renderComplianceAudit(job.audit_entries);
}

async function pollComplianceJob() {
  if (!state.sessionId || !state.complianceJobId) return;
  try {
    const job = await api(
      `/api/models/${state.sessionId}/compliance/jobs/${state.complianceJobId}`,
    );
    renderComplianceJob(job);
    if (["queued", "running"].includes(job.state)) {
      state.compliancePollTimer = setTimeout(pollComplianceJob, 1500);
    } else {
      state.compliancePollTimer = null;
      state.compliancePreflightPassed = false;
      updateComplianceButtons();
    }
  } catch (error) {
    byId("compliance-job-message").textContent = error.message;
    state.compliancePollTimer = null;
  }
}

async function submitComplianceRun() {
  byId("compliance-submit").disabled = true;
  try {
    const job = await api(
      `/api/models/${state.sessionId}/compliance/jobs`,
      { method: "POST", body: JSON.stringify(complianceOptions()) },
    );
    state.complianceJobId = job.job_id;
    renderComplianceJob(job);
    if (["queued", "running"].includes(job.state)) {
      state.compliancePollTimer = setTimeout(pollComplianceJob, 1200);
    }
  } catch (error) {
    byId("compliance-job-result").hidden = false;
    byId("compliance-job-state").textContent = t("compliance.run_not_queued");
    byId("compliance-job-message").textContent = error.message;
    updateComplianceButtons();
  }
}

async function cancelComplianceRun() {
  if (!state.complianceJobId) return;
  if (state.compliancePollTimer) clearTimeout(state.compliancePollTimer);
  try {
    const job = await api(
      `/api/models/${state.sessionId}/compliance/jobs/${state.complianceJobId}`,
      { method: "DELETE" },
    );
    renderComplianceJob(job);
    if (["queued", "running"].includes(job.state)) {
      state.compliancePollTimer = setTimeout(pollComplianceJob, 1000);
    } else {
      state.compliancePollTimer = null;
      updateComplianceButtons();
    }
  } catch (error) {
    byId("compliance-job-message").textContent = error.message;
  }
}

function clearHvacPreview() {
  byId("hvac-preview-result").hidden = true;
  byId("hvac-preview-summary").textContent = "";
  byId("hvac-preview-zones").textContent = "";
  byId("hvac-preview-resources").textContent = "";
  byId("hvac-preview-objects").replaceChildren();
  byId("hvac-preview-removed").replaceChildren();
  byId("hvac-review-label").hidden = true;
  byId("hvac-reviewed").checked = false;
  byId("hvac-confirm").disabled = true;
  state.hvacPreview = null;
}

async function loadHvacAuthoring() {
  clearHvacPreview();
  clearPlantPreview();
  clearTopologyPreviews();
  state.hvacDiagramsAvailable = false;
  state.hvacDiagramRequest += 1;
  byId("hvac-diagram-card").hidden = true;
  byId("hvac-diagram-status").textContent = "";
  byId("hvac-diagram-content").replaceChildren();
  const result = await api("/api/hvac/templates");
  state.hvacAuthoring = result.available && result.templates.length > 0;
  state.hvacDiagramsAvailable = Boolean(result.diagrams_available);
  state.hvacTemplates = result.templates || [];
  state.plantConnection = result.connections_available;
  renderBrowserTree();
  if (state.hvacDiagramsAvailable && browser.view === "hvac") {
    void refreshHvacDiagrams();
  }
  byId("hvac-card").hidden = !state.hvacAuthoring;
  byId("plant-connection-card").hidden = !state.plantConnection;
  for (const id of [
    "air-zone-card", "air-supply-card", "plant-disconnect-card",
    "hvac-delete-card", "zone-priority-card",
  ]) {
    byId(id).hidden = !state.plantConnection;
  }
  if (state.hvacAuthoring) {
    const template = byId("hvac-template");
    template.replaceChildren(new Option(t("hvac.choose_template"), ""));
    result.templates.forEach((item) => {
      template.append(new Option(`${item.name} · ${item.category} · ${item.scope}`, item.id));
    });
    template.disabled = false;
    await refreshHvacZones();
  }
  if (state.plantConnection) {
    await refreshPlantConnectionOptions();
    await refreshHvacTopologyOptions();
  }
}

function appendTrustedHvacSvg(container, source, iconDefs) {
  const parser = new DOMParser();
  const svgDocument = parser.parseFromString(source, "image/svg+xml");
  const iconDocument = parser.parseFromString(iconDefs, "image/svg+xml");
  const root = svgDocument.documentElement;
  const definitions = iconDocument.querySelector("defs");
  if (
    root.localName !== "svg"
    || svgDocument.querySelector("parsererror")
    || !definitions
    || iconDocument.querySelector("parsererror")
  ) {
    throw new Error("The HVAC diagram response contains invalid SVG.");
  }
  for (const element of [root, ...root.querySelectorAll("*")]) {
    if (["script", "foreignObject"].includes(element.localName)) {
      throw new Error("The HVAC diagram response contains an unsafe SVG element.");
    }
    for (const attribute of element.attributes) {
      if (/^on/i.test(attribute.name) || attribute.value.includes("url(")) {
        throw new Error("The HVAC diagram response contains an unsafe SVG attribute.");
      }
      if (
        attribute.name === "href"
        && !attribute.value.startsWith("#icon-")
        && !(element.localName === "image" && attribute.value.startsWith("data:image/png;base64,"))
      ) {
        throw new Error("The HVAC diagram response contains an external SVG reference.");
      }
    }
  }
  root.prepend(svgDocument.importNode(definitions, true));
  container.append(document.importNode(root, true));
}

function renderHvacDiagrams(result) {
  const content = byId("hvac-diagram-content");
  content.replaceChildren();
  const status = byId("hvac-diagram-status");
  status.textContent = result.empty
    ? t("hvac.diagrams_empty")
    : tf("hvac.diagrams_summary", {
      loops: String(result.loops.length),
      components: String(result.components.length),
    });

  for (const loop of result.loops) {
    const section = document.createElement("section");
    section.className = "hvac-loop-card";
    const heading = document.createElement("h3");
    heading.textContent = loop.label;
    const viewport = document.createElement("div");
    viewport.className = "hvac-loop-diagram";
    appendTrustedHvacSvg(viewport, loop.svg, result.icon_defs);
    section.append(heading, viewport);
    content.append(section);
  }
  if (result.zone_equipment_svg) {
    const section = document.createElement("section");
    section.className = "hvac-loop-card";
    const heading = document.createElement("h3");
    heading.textContent = t("hvac.zone_equipment");
    const viewport = document.createElement("div");
    viewport.className = "hvac-loop-diagram";
    appendTrustedHvacSvg(viewport, result.zone_equipment_svg, result.icon_defs);
    section.append(heading, viewport);
    content.append(section);
  }

  const componentSection = document.createElement("section");
  componentSection.className = "hvac-diagram-components";
  const componentHeading = document.createElement("h3");
  componentHeading.textContent = t("hvac.diagram_components");
  const componentList = document.createElement("ul");
  componentList.id = "hvac-component-list";
  for (const item of result.components) {
    const row = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "hvac-component-link secondary";
    button.dataset.componentHandle = item.handle;
    button.dataset.objectType = item.type;
    const memberships = [item.air_loop, item.plant_loop]
      .filter(Boolean)
      .map((loop) => loop.name);
    const scope = memberships.length
      ? memberships.join(" · ")
      : t("hvac.zone_equipment");
    button.textContent = `${item.type}: ${item.name} · ${scope}`;
    button.setAttribute(
      "aria-label",
      tf("hvac.open_component", { type: item.type, name: item.name, scope }),
    );
    button.disabled = !state.catalog?.objects[item.type];
    if (button.disabled) button.title = t("hvac.component_unsupported");
    button.addEventListener("click", () => {
      void openBrowserObject(item.type, item.handle, item.name, true);
    });
    row.append(button);
    componentList.append(row);
  }
  if (!result.components.length) {
    const empty = document.createElement("li");
    empty.textContent = t("hvac.components_empty");
    componentList.append(empty);
  }
  componentSection.append(componentHeading, componentList);
  content.append(componentSection);
}

async function refreshHvacDiagrams() {
  if (!state.hvacDiagramsAvailable || !state.sessionId) return;
  const request = ++state.hvacDiagramRequest;
  byId("hvac-diagram-card").hidden = false;
  byId("hvac-diagram-status").textContent = t("hvac.diagrams_loading");
  try {
    const result = await api(`/api/models/${state.sessionId}/hvac/diagrams`);
    if (request === state.hvacDiagramRequest) renderHvacDiagrams(result);
  } catch (error) {
    if (request === state.hvacDiagramRequest) {
      byId("hvac-diagram-content").replaceChildren();
      byId("hvac-diagram-status").textContent = tf("hvac.diagrams_error", {
        error: error.message,
      });
    }
    toast(error.message);
  }
}

async function refreshHvacZones() {
  if (!state.hvacAuthoring || !state.sessionId) return;
  const replaceExisting = byId("hvac-replace").checked;
  const result = await api(
    `/api/models/${state.sessionId}/hvac/zone-eligibility?replace_existing=${replaceExisting}`,
  );
  state.hvacZoneEligibility = result.items;
  const select = byId("hvac-zone");
  const previous = new Set([...select.selectedOptions].map((option) => option.value));
  select.replaceChildren();
  result.items.forEach((zone) => {
    const reason = zone.reasons.length
      ? ` — ${zone.reasons.join("; ")}`
      : zone.served && replaceExisting ? " — existing HVAC will be replaced" : "";
    const option = new Option(`${zone.name}${reason}`, zone.handle);
    option.disabled = !zone.eligible;
    option.selected = previous.has(zone.handle) && zone.eligible;
    select.append(option);
  });
  select.disabled = !result.items.some((zone) => zone.eligible);
  updateHvacControlZone();
  updateHvacPreviewAvailability();
}

function updateHvacPreviewAvailability() {
  const selectedZones = [...byId("hvac-zone").selectedOptions]
    .map((option) => option.value)
    .filter(Boolean);
  const template = state.hvacTemplates.find(
    (item) => item.id === byId("hvac-template").value,
  );
  const needsControlZone = template?.scope === "shared" && selectedZones.length > 1;
  byId("hvac-preview").disabled = !(
    state.hvacAuthoring
    && state.sessionId
    && template
    && selectedZones.length > 0
    && (!needsControlZone || selectedZones.includes(byId("hvac-control-zone").value))
  );
}

function updateHvacControlZone() {
  const select = byId("hvac-control-zone");
  const selected = [...byId("hvac-zone").selectedOptions]
    .map((option) => option.value)
    .filter(Boolean);
  const template = state.hvacTemplates.find(
    (item) => item.id === byId("hvac-template").value,
  );
  const show = template?.scope === "shared" && selected.length > 1;
  byId("hvac-control-zone-field").hidden = !show;
  const previous = select.value;
  select.replaceChildren(new Option(t("hvac.choose_control_zone"), ""));
  selected.forEach((handle) => {
    const zone = state.hvacZoneEligibility.find((item) => item.handle === handle);
    if (zone) select.append(new Option(zone.name, handle));
  });
  select.value = selected.includes(previous) ? previous : "";
  select.disabled = !show;
  if (!show) select.value = "";
  updateHvacPreviewAvailability();
}

function updateHvacConfirmAvailability() {
  const removed = state.hvacPreview?.removed_objects || [];
  byId("hvac-confirm").disabled =
    !state.hvacPreview || (removed.length > 0 && !byId("hvac-reviewed").checked);
}

function clearPlantPreview() {
  byId("plant-preview-result").hidden = true;
  byId("plant-preview-objects").replaceChildren();
  byId("plant-confirm").disabled = true;
}

async function refreshPlantConnectionOptions() {
  if (!state.plantConnection || !state.sessionId) return;
  const [loops, components] = await Promise.all([
    api(`/api/models/${state.sessionId}/hvac/plant-loops`),
    api(`/api/models/${state.sessionId}/hvac/components`),
  ]);
  const loopSelect = byId("plant-loop");
  const componentSelect = byId("plant-component");
  const previousLoop = loopSelect.value;
  const previousComponent = componentSelect.value;
  loopSelect.replaceChildren(new Option(t("plant.choose_loop"), ""));
  loops.items.forEach((loop) => loopSelect.append(new Option(loop.name, loop.handle)));
  loopSelect.value = loops.items.some((loop) => loop.handle === previousLoop)
    ? previousLoop : "";
  loopSelect.disabled = loops.items.length === 0;
  componentSelect.replaceChildren(new Option(t("form.choose_existing_component"), ""));
  components.items.forEach((component) => {
    componentSelect.append(
      new Option(`${component.type}: ${component.name}`, component.handle),
    );
  });
  componentSelect.value = components.items.some(
    (component) => component.handle === previousComponent,
  ) ? previousComponent : "";
  componentSelect.disabled = components.items.length === 0;
  byId("plant-side").disabled = loops.items.length === 0;
  updatePlantPreviewAvailability();
}

function updatePlantPreviewAvailability() {
  byId("plant-preview").disabled = !(
    state.plantConnection
    && state.sessionId
    && byId("plant-loop").value
    && byId("plant-component").value
    && byId("plant-side").value
  );
}

function invalidatePlantPreview() {
  clearPlantPreview();
  updatePlantPreviewAvailability();
}

async function previewPlantConnection() {
  const payload = {
    plant_loop_handle: byId("plant-loop").value,
    component_handle: byId("plant-component").value,
    side: byId("plant-side").value,
  };
  clearPlantPreview();
  byId("plant-preview").disabled = true;
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/connection/preview`,
      { method: "POST", body: JSON.stringify(payload) },
    );
    byId("plant-preview-summary").textContent =
      `Connect ${result.component.name} to ${result.plant_loop.name}'s ${result.side.toLowerCase()} side.`;
    const list = byId("plant-preview-objects");
    list.replaceChildren();
    result.added_objects.forEach((item) => {
      const row = document.createElement("li");
      row.textContent = `${item.type}: ${item.name}`;
      list.append(row);
    });
    byId("plant-preview-result").hidden = false;
    focusSummary("plant-preview-summary");
    byId("plant-confirm").disabled = false;
  } catch (error) {
    toast(error.message);
  } finally {
    updatePlantPreviewAvailability();
  }
}

async function confirmPlantConnection() {
  const payload = {
    plant_loop_handle: byId("plant-loop").value,
    component_handle: byId("plant-component").value,
    side: byId("plant-side").value,
  };
  byId("plant-confirm").disabled = true;
  try {
    const result = await api(`/api/models/${state.sessionId}/hvac/connection`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    clearPlantPreview();
    if (state.spec) await renderSpec(state.spec, true);
    await refreshPlantConnectionOptions();
    await refreshHvacTopologyOptions();
    toast(tf("message.connected", {
      name: result.component.name,
      side: result.side.toLowerCase(),
    }));
  } catch (error) {
    toast(error.message);
    byId("plant-confirm").disabled = false;
  }
}

function fillOptions(select, placeholder, items, valueFor, labelFor, includeDefault = false) {
  const previous = select.value;
  const options = [new Option(
    includeDefault ? "Use the SDK default terminal" : placeholder,
    "",
  )];
  items.forEach((item) => options.push(new Option(labelFor(item), valueFor(item))));
  select.replaceChildren(...options);
  if ([...select.options].some((option) => option.value === previous)) {
    select.value = previous;
  }
}

function fillList(id, items, labelFor, ordered = false) {
  const list = byId(id);
  list.replaceChildren();
  items.forEach((item) => {
    const row = document.createElement("li");
    row.textContent = labelFor(item);
    list.append(row);
  });
  if (ordered) list.setAttribute("aria-label", t("form.supply_order"));
}

async function refreshHvacTopologyOptions() {
  if (!state.plantConnection || !state.sessionId) return;
  const [airLoops, zones, terminals, components, plantLoops] = await Promise.all([
    api(`/api/models/${state.sessionId}/hvac/air-loops`),
    api(`/api/models/${state.sessionId}/hvac/zones/all`),
    api(`/api/models/${state.sessionId}/hvac/air-terminals`),
    api(`/api/models/${state.sessionId}/hvac/topology-components`),
    api(`/api/models/${state.sessionId}/hvac/plant-loops`),
  ]);
  state.topology = {
    airLoops: airLoops.items,
    zones: zones.items,
    terminals: terminals.items,
    components: components.items,
    plantLoops: plantLoops.items,
  };
  byId("air-zone-card").hidden = false;
  byId("air-supply-card").hidden = false;
  byId("plant-disconnect-card").hidden = false;
  byId("hvac-delete-card").hidden = false;
  byId("zone-priority-card").hidden = false;
  for (const id of ["air-zone-loop", "air-supply-loop"]) {
    fillOptions(
      byId(id),
      "Choose an air loop",
      state.topology.airLoops,
      (item) => item.handle,
      (item) => item.name,
    );
    byId(id).disabled = state.topology.airLoops.length === 0;
  }
  fillOptions(
    byId("air-zone-target"),
    "Choose a zone",
    state.topology.zones,
    (item) => item.handle,
    (item) => `${item.name}${item.air_loop ? ` · served by ${item.air_loop.name}` : ""}`,
  );
  byId("air-zone-target").disabled = state.topology.zones.length === 0;
  fillOptions(
    byId("air-zone-terminal"),
    "Choose an existing terminal",
    state.topology.terminals,
    (item) => item.handle,
    (item) => `${item.type}: ${item.name}`,
    true,
  );
  byId("air-zone-terminal").disabled = false;
  fillOptions(
    byId("plant-disconnect-loop"),
    "Choose a plant loop",
    state.topology.plantLoops,
    (item) => item.handle,
    (item) => item.name,
  );
  byId("plant-disconnect-loop").disabled = state.topology.plantLoops.length === 0;
  fillOptions(
    byId("priority-zone"),
    "Choose a zone",
    state.topology.zones,
    (item) => item.handle,
    (item) => item.name,
  );
  byId("priority-zone").disabled = state.topology.zones.length === 0;
  refreshAirZoneControls();
  refreshAirSupplyComponents();
  await Promise.all([
    refreshAirSupplyNodes(),
    refreshPlantDisconnectComponents(),
    refreshZoneEquipment(),
  ]);
  refreshDeleteComponents();
}

function refreshAirZoneControls() {
  const zone = state.topology?.zones.find(
    (item) => item.handle === byId("air-zone-target").value,
  );
  const action = byId("air-zone-action").value;
  if (zone?.air_loop && !byId("air-zone-loop").value) {
    byId("air-zone-loop").value = zone.air_loop.handle;
  }
  byId("air-terminal-fields").hidden = action === "disconnect";
  byId("air-zone-preview").disabled = !(
    state.sessionId && byId("air-zone-loop").value && zone
    && (action !== "disconnect" || zone.air_loop?.handle === byId("air-zone-loop").value)
    && (action !== "connect" || !zone.air_loop || byId("air-zone-replace").checked)
  );
}

function refreshAirSupplyComponents() {
  const loopHandle = byId("air-supply-loop").value;
  const action = byId("air-supply-action").value;
  const choices = (state.topology?.components || []).filter((item) => (
    action === "connect"
      ? !item.air_loop
      : item.air_loop?.handle === loopHandle
  ));
  fillOptions(
    byId("air-supply-component"),
    "Choose a component",
    choices,
    (item) => item.handle,
    (item) => `${item.type}: ${item.name}`,
  );
  byId("air-supply-component").disabled = choices.length === 0;
  byId("air-supply-node-field").hidden = action === "disconnect";
  refreshAirSupplyAvailability();
}

async function refreshAirSupplyNodes() {
  const loopHandle = byId("air-supply-loop").value;
  const select = byId("air-supply-node");
  if (!loopHandle || !state.sessionId) {
    fillOptions(select, "Choose a supply node", [], (item) => item.handle, (item) => item.name);
    select.disabled = true;
    refreshAirSupplyAvailability();
    return;
  }
  const result = await api(
    `/api/models/${state.sessionId}/hvac/supply-nodes?air_loop_handle=${encodeURIComponent(loopHandle)}`,
  );
  fillOptions(
    select,
    "Choose a supply node",
    result.items,
    (item) => item.handle,
    (item) => `${item.order + 1}. ${item.name}`,
  );
  select.disabled = result.items.length === 0;
  refreshAirSupplyAvailability();
}

function refreshAirSupplyAvailability() {
  const action = byId("air-supply-action").value;
  byId("air-supply-preview").disabled = !(
    state.sessionId
    && byId("air-supply-loop").value
    && byId("air-supply-component").value
    && (action === "disconnect" || byId("air-supply-node").value)
  );
}

async function refreshPlantDisconnectComponents() {
  const loopHandle = byId("plant-disconnect-loop").value;
  const side = byId("plant-disconnect-side").value;
  const select = byId("plant-disconnect-component");
  if (!loopHandle || !state.sessionId) {
    fillOptions(select, "Choose a component", [], (item) => item.handle, (item) => item.name);
    select.disabled = true;
    byId("plant-disconnect-preview").disabled = true;
    return;
  }
  const relationship = side === "Supply"
    ? "plant_loop_supply_components" : "plant_loop_demand_components";
  const result = await api(
    `/api/models/${state.sessionId}/relationships/${relationship}?handle=${encodeURIComponent(loopHandle)}`,
  );
  fillOptions(
    select,
    "Choose a component",
    result.items,
    (item) => item.handle,
    (item) => `${item.type}: ${item.name}`,
  );
  select.disabled = result.items.length === 0;
  byId("plant-disconnect-preview").disabled = !select.value;
}

function refreshDeleteComponents() {
  const choices = (state.topology?.components || []).filter(
    (item) => !item.air_loop && !item.plant_loop,
  );
  fillOptions(
    byId("hvac-delete-component"),
    "Choose detached equipment",
    choices,
    (item) => item.handle,
    (item) => `${item.type}: ${item.name}`,
  );
  byId("hvac-delete-component").disabled = choices.length === 0;
  byId("hvac-delete-preview").disabled = !byId("hvac-delete-component").value;
}

async function refreshZoneEquipment() {
  const zoneHandle = byId("priority-zone").value;
  const select = byId("priority-equipment");
  if (!zoneHandle || !state.sessionId) {
    fillOptions(select, "Choose equipment", [], (item) => item.handle, (item) => item.name);
    select.disabled = true;
    byId("priority-value").disabled = true;
    byId("priority-preview").disabled = true;
    return;
  }
  const result = await api(
    `/api/models/${state.sessionId}/hvac/zone-equipment?zone_handle=${encodeURIComponent(zoneHandle)}`,
  );
  fillOptions(
    select,
    "Choose equipment",
    result.items,
    (item) => item.handle,
    (item) => `${item.type}: ${item.name}`,
  );
  select.disabled = result.items.length === 0;
  byId("priority-value").max = result.items.length;
  byId("priority-value").disabled = result.items.length === 0;
  byId("priority-preview").disabled = !select.value;
}

function clearTopologyPreviews() {
  const ids = [
    "air-zone", "air-supply", "plant-disconnect", "hvac-delete", "priority",
  ];
  for (const id of ids) {
    byId(`${id}-preview-result`).hidden = true;
    byId(`${id}-confirm`).disabled = true;
  }
  byId("air-zone-reviewed").checked = false;
  byId("air-zone-review-label").hidden = true;
  byId("air-supply-reviewed").checked = false;
  byId("air-supply-review-label").hidden = true;
  byId("plant-disconnect-reviewed").checked = false;
  byId("plant-disconnect-review-label").hidden = true;
  byId("hvac-delete-reviewed").checked = false;
  byId("hvac-delete-confirm").disabled = true;
  state.deletionPreview = null;
  state.airZonePreview = null;
  state.airSupplyPreview = null;
  state.plantDisconnectPreview = null;
  state.priorityPreview = null;
}

async function previewAirZoneEdit() {
  const payload = {
    action: byId("air-zone-action").value,
    air_loop_handle: byId("air-zone-loop").value,
    zone_handle: byId("air-zone-target").value,
  };
  if (payload.action === "connect") {
    if (byId("air-zone-terminal").value) {
      payload.terminal_handle = byId("air-zone-terminal").value;
    }
    payload.replace_existing = byId("air-zone-replace").checked;
  }
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/air-zone/preview`,
      { method: "POST", body: JSON.stringify(payload) },
    );
    const removed = result.removed_objects || [];
    state.airZonePreview = {
      ...payload,
      expected_removed_handles: removed.map((item) => item.handle),
    };
    const action = result.action === "disconnect" ? "Disconnect" : "Connect";
    byId("air-zone-preview-summary").textContent =
      `${action} ${result.zone.name}${result.air_loop ? ` ${result.air_loop.name}` : ""}.`
      + (removed.length ? ` ${removed.length} existing object(s) will be removed:` : "");
    byId("air-zone-review-label").hidden = removed.length === 0;
    byId("air-zone-reviewed").checked = false;
    fillList(
      "air-zone-preview-objects",
      [
        ...removed.map((item) => ({ ...item, change: "Remove" })),
        ...(result.added_objects || []).map((item) => ({ ...item, change: "Add" })),
      ],
      (item) => `${item.change}: ${item.type}: ${item.name}`,
    );
    byId("air-zone-preview-result").hidden = false;
    focusSummary("air-zone-preview-summary");
    byId("air-zone-confirm").disabled = removed.length > 0;
  } catch (error) {
    toast(error.message);
  }
}

async function confirmAirZoneEdit() {
  if (!state.airZonePreview) return;
  try {
    const result = await api(`/api/models/${state.sessionId}/hvac/air-zone`, {
      method: "POST",
      body: JSON.stringify(state.airZonePreview),
    });
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    if (state.spec) await renderSpec(state.spec, true);
    clearTopologyPreviews();
    await refreshHvacTopologyOptions();
    toast(result.action === "disconnect"
      ? t("message.zone_disconnected")
      : t("message.air_zone_updated"));
  } catch (error) {
    toast(error.message);
  }
}

async function previewAirSupplyEdit() {
  const payload = {
    action: byId("air-supply-action").value,
    air_loop_handle: byId("air-supply-loop").value,
    component_handle: byId("air-supply-component").value,
  };
  if (payload.action !== "disconnect") payload.node_handle = byId("air-supply-node").value;
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/air-supply/preview`,
      { method: "POST", body: JSON.stringify(payload) },
    );
    const removed = result.removed_objects || [];
    state.airSupplyPreview = {
      ...payload,
      expected_removed_handles: removed.map((item) => item.handle),
    };
    byId("air-supply-preview-summary").textContent =
      `${payload.action} ${result.component.name}${result.node_handle ? " at the selected supply node" : ""}.`
      + (removed.length ? ` ${removed.length} existing object(s) will be removed:` : "");
    fillList(
      "air-supply-preview-order",
      result.supply_order || [],
      (item) => `${item.type}: ${item.name}`,
      true,
    );
    byId("air-supply-review-label").hidden = removed.length === 0;
    byId("air-supply-reviewed").checked = false;
    fillList(
      "air-supply-preview-effects",
      [
        ...removed.map((item) => ({ ...item, change: "Remove" })),
        ...(result.added_objects || []).map((item) => ({ ...item, change: "Add" })),
      ],
      (item) => `${item.change}: ${item.type}: ${item.name}`,
    );
    byId("air-supply-preview-result").hidden = false;
    focusSummary("air-supply-preview-summary");
    byId("air-supply-confirm").disabled = removed.length > 0;
  } catch (error) {
    toast(error.message);
  }
}

async function confirmAirSupplyEdit() {
  if (!state.airSupplyPreview) return;
  try {
    const result = await api(`/api/models/${state.sessionId}/hvac/air-supply`, {
      method: "POST",
      body: JSON.stringify(state.airSupplyPreview),
    });
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    if (state.spec) await renderSpec(state.spec, true);
    clearTopologyPreviews();
    await refreshHvacTopologyOptions();
    const successMessage = {
      connect: t("message.supply_connected"),
      reorder: t("message.supply_reordered"),
      disconnect: t("message.supply_disconnected"),
    }[result.action];
    if (!successMessage) throw new Error("Unsupported AirLoop supply action in the response.");
    toast(successMessage);
  } catch (error) {
    toast(error.message);
  }
}

async function previewPlantDisconnection() {
  const payload = {
    plant_loop_handle: byId("plant-disconnect-loop").value,
    component_handle: byId("plant-disconnect-component").value,
    side: byId("plant-disconnect-side").value,
  };
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/plant-disconnection/preview`,
      { method: "POST", body: JSON.stringify(payload) },
    );
    const removed = result.removed_objects || [];
    state.plantDisconnectPreview = {
      ...payload,
      expected_removed_handles: removed.map((item) => item.handle),
    };
    byId("plant-disconnect-preview-summary").textContent =
      `Disconnect ${result.component.name} from ${result.plant_loop.name}'s ${result.side.toLowerCase()} side. The component remains in the model.`
      + (removed.length ? ` ${removed.length} existing object(s) will be removed:` : "");
    byId("plant-disconnect-review-label").hidden = removed.length === 0;
    byId("plant-disconnect-reviewed").checked = false;
    fillList(
      "plant-disconnect-preview-objects",
      removed,
      (item) => `${item.type}: ${item.name}`,
    );
    byId("plant-disconnect-preview-result").hidden = false;
    focusSummary("plant-disconnect-preview-summary");
    byId("plant-disconnect-confirm").disabled = removed.length > 0;
  } catch (error) {
    toast(error.message);
  }
}

async function confirmPlantDisconnection() {
  if (!state.plantDisconnectPreview) return;
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/plant-disconnection`,
      { method: "POST", body: JSON.stringify(state.plantDisconnectPreview) },
    );
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    if (state.spec) await renderSpec(state.spec, true);
    clearTopologyPreviews();
    await refreshHvacTopologyOptions();
    toast(t("message.plant_disconnected"));
  } catch (error) {
    toast(error.message);
  }
}

async function previewComponentDeletion() {
  const payload = { component_handle: byId("hvac-delete-component").value };
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/component-deletion/preview`,
      { method: "POST", body: JSON.stringify(payload) },
    );
    state.deletionPreview = {
      component_handle: payload.component_handle,
      expected_removed_handles: result.removed_objects.map((item) => item.handle),
    };
    byId("hvac-delete-preview-summary").textContent =
      `Deleting ${result.component.name} will remove ${result.removed_count} model object(s):`;
    fillList(
      "hvac-delete-preview-objects",
      result.removed_objects,
      (item) => `${item.type}: ${item.name}`,
    );
    byId("hvac-delete-preview-result").hidden = false;
    focusSummary("hvac-delete-preview-summary");
    byId("hvac-delete-confirm").disabled = true;
  } catch (error) {
    toast(error.message);
  }
}

async function confirmComponentDeletion() {
  if (!state.deletionPreview || !byId("hvac-delete-reviewed").checked) return;
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/component-deletion`,
      { method: "POST", body: JSON.stringify(state.deletionPreview) },
    );
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    if (state.spec) await renderSpec(state.spec, true);
    clearTopologyPreviews();
    await refreshHvacTopologyOptions();
    toast(tf("message.deleted_objects", { count: String(result.removed_count) }));
  } catch (error) {
    toast(error.message);
  }
}

async function previewZonePriority() {
  const priority = Number(byId("priority-value").value);
  if (!Number.isInteger(priority)) {
    toast(t("message.priority_integer"));
    return;
  }
  const payload = {
    zone_handle: byId("priority-zone").value,
    equipment_handle: byId("priority-equipment").value,
    load: byId("priority-load").value,
    priority,
  };
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/zone-priority/preview`,
      { method: "POST", body: JSON.stringify(payload) },
    );
    state.priorityPreview = payload;
    byId("priority-preview-summary").textContent =
      `Set ${result.equipment.name} to heating/cooling priority ${result.priority} in ${result.zone.name}.`;
    byId("priority-preview-result").hidden = false;
    focusSummary("priority-preview-summary");
    byId("priority-confirm").disabled = false;
  } catch (error) {
    toast(error.message);
  }
}

async function confirmZonePriority() {
  if (!state.priorityPreview) return;
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/zone-priority`,
      { method: "POST", body: JSON.stringify(state.priorityPreview) },
    );
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    if (state.spec) await renderSpec(state.spec, true);
    clearTopologyPreviews();
    await refreshHvacTopologyOptions();
    toast(t("message.priority_updated"));
  } catch (error) {
    toast(error.message);
  }
}

function invalidateHvacPreview() {
  clearHvacPreview();
  updateHvacPreviewAvailability();
}

async function previewHvacBuild() {
  const payload = {
    template_id: byId("hvac-template").value,
    zone_handles: [...byId("hvac-zone").selectedOptions]
      .map((option) => option.value)
      .filter(Boolean),
    replace_existing: byId("hvac-replace").checked,
    plant_sharing: byId("hvac-plant-sharing").value,
  };
  if (!byId("hvac-control-zone-field").hidden) {
    payload.control_zone_handle = byId("hvac-control-zone").value;
  }
  clearHvacPreview();
  byId("hvac-preview").disabled = true;
  try {
    const result = await api(`/api/models/${state.sessionId}/hvac/preview`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.hvacPreview = result;
    byId("hvac-preview-summary").textContent =
      `${result.template_name} will add ${result.added_count} objects and remove ${result.removed_objects.length} object(s).`;
    if (result.added_count > result.added_objects.length) {
      byId("hvac-preview-summary").textContent +=
        ` The object detail list is limited to ${result.added_objects.length} entries.`;
    }
    byId("hvac-preview-zones").textContent =
      `Zones served (${result.zones.length}): ${result.zones.map((zone) => zone.name).join(", ")}.`;
    const counts = Object.entries(result.added_counts_by_type)
      .map(([type, count]) => `${type}: ${count}`)
      .join("; ");
    const loops = result.air_loops.map((loop) => loop.name).join(", ") || "none";
    byId("hvac-preview-resources").textContent =
      `Air loops (${result.air_loops.length}): ${loops}. Added objects by type: ${counts || "none"}.`;
    const list = byId("hvac-preview-objects");
    list.replaceChildren();
    result.added_objects.forEach((item) => {
      const row = document.createElement("li");
      row.textContent = `${item.type}: ${item.name}`;
      list.append(row);
    });
    const removed = byId("hvac-preview-removed");
    removed.replaceChildren();
    result.removed_objects.forEach((item) => {
      const row = document.createElement("li");
      row.textContent = `${item.type}: ${item.name} (${item.handle})`;
      removed.append(row);
    });
    byId("hvac-review-label").hidden = result.removed_objects.length === 0;
    byId("hvac-preview-result").hidden = false;
    focusSummary("hvac-preview-summary");
    updateHvacConfirmAvailability();
  } catch (error) {
    toast(error.message);
  } finally {
    updateHvacPreviewAvailability();
  }
}

async function confirmHvacBuild() {
  if (!state.hvacPreview) return;
  const payload = {
    template_id: state.hvacPreview.template_id,
    zone_handles: state.hvacPreview.zones.map((zone) => zone.handle),
    replace_existing: state.hvacPreview.replace_existing,
    plant_sharing: state.hvacPreview.plant_sharing,
    expected_removed_handles: state.hvacPreview.removed_objects.map((item) => item.handle),
  };
  if (state.hvacPreview.control_zone) {
    payload.control_zone_handle = state.hvacPreview.control_zone.handle;
  }
  if (payload.expected_removed_handles.length && !byId("hvac-reviewed").checked) return;
  byId("hvac-confirm").disabled = true;
  try {
    const result = await api(`/api/models/${state.sessionId}/hvac/build`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    clearHvacPreview();
    if (state.spec) await renderSpec(state.spec, true);
    await refreshHvacZones();
    await refreshPlantConnectionOptions();
    await refreshHvacTopologyOptions();
    toast(tf("message.hvac_added", { count: String(result.added_count) }));
  } catch (error) {
    toast(error.message);
    byId("hvac-confirm").disabled = false;
  }
}

function makeSelect(options, selected) {
  const select = document.createElement("select");
  options.forEach((option) => {
    const node = document.createElement("option");
    node.value = option.value;
    node.textContent = option.label;
    select.append(node);
  });
  select.value = selected ?? "";
  return select;
}

function sectionHeading(section, schema) {
  const label = tCatalog(schema.label, "labels");
  if (section.fields.length === 1) {
    const field = schema.fields.find((item) => item.id === section.fields[0]);
    if (field) return `${label} — ${field.name.replace(/\s+schedule$/i, "")}`;
  }
  return `${label} — ${section.title}`;
}

function renderRelatedItems(container, relationship, items) {
  container.replaceChildren();
  const heading = document.createElement("h4");
  heading.textContent = relationship.label;
  container.append(heading);
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "relationship-empty";
    empty.textContent = t("form.no_connected_equipment");
    container.append(empty);
    return;
  }
  const list = document.createElement("ol");
  list.className = "related-items";
  items.forEach((item) => {
    const row = document.createElement("li");
    row.dataset.relatedHandle = item.handle;
    const open = document.createElement("button");
    open.type = "button";
    open.className = "related-item";
    open.disabled = !item.supported;
    open.textContent = item.name;
    const detail = document.createElement("span");
    detail.textContent = `${item.side} · ${item.label}`;
    row.append(open, detail);
    if (!item.supported) {
      const unsupported = document.createElement("small");
      unsupported.textContent = t("form.unsupported_details");
      row.append(unsupported);
    }
    open.addEventListener("click", async () => {
      const cards = [...container.closest(".form-canvas").querySelectorAll(".section-card")]
        .filter((candidate) => candidate !== container.closest(".section-card")
          && candidate.dataset.objectType === item.type);
      const target = cards.find((candidate) => candidate.querySelector(".object-picker").value === item.handle)
        || cards[0];
      if (!target && state.browseMode) {
        await openBrowserObject(item.type, item.handle, item.name);
        return;
      }
      if (!target) {
        toast(tf("message.form_missing_object", { label: item.label }));
        return;
      }
      await target.openObject(item.handle, false);
      target.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
    list.append(row);
  });
  container.append(list);
}

function renderComputedValues(container, values) {
  container.replaceChildren();
  container.hidden = !values.length;
  if (!values.length) return;
  const heading = document.createElement("h4");
  heading.textContent = t("form.computed_values");
  const list = document.createElement("dl");
  list.className = "computed-value-list";
  for (const item of values) {
    const term = document.createElement("dt");
    term.textContent = item.label;
    const value = document.createElement("dd");
    value.textContent = item.value === null
      ? t("form.not_available")
      : `${item.value} ${item.units}`;
    list.append(term, value);
  }
  container.append(heading, list);
}

// Model browser: OpenStudio Application-style sections, an object list, and an
// inspector rendered through the same validated form renderer.
const BROWSER_GROUPS = [
  { id: "building", label: () => t("workflow.site"), matches: () => false },
  { id: "schedules", label: () => t("browser.tab.schedules"), matches: (type) => type.startsWith("Schedule:") },
  { id: "constructions", label: () => t("browser.tab.constructions"), matches: (type) => type.startsWith("Construction") || type.startsWith("Material") },
  { id: "loads", label: () => t("browser.tab.loads"), matches: (type) => /^(Lights|ElectricEquipment|People)(:Definition)?$/.test(type) || type === "DesignSpecification:OutdoorAir" },
  { id: "space_types", label: () => t("browser.tab.space_types"), matches: (type) => type === "SpaceType" },
  { id: "geometry", label: () => t("workflow.geometry"), matches: (type) => ["Surface", "SubSurface"].includes(type) },
  { id: "facility", label: () => t("workflow.facility"), matches: (type) => ["Building", "BuildingStory"].includes(type) },
  { id: "spaces", label: () => t("workflow.spaces"), matches: (type) => type === "Space" },
  { id: "zones", label: () => t("browser.tab.zones"), matches: (type) => ["ThermalZone", "Sizing:Zone", "ThermostatSetpoint:DualSetpoint"].includes(type) },
  { id: "hvac", label: () => t("browser.tab.hvac"), matches: (type) => state.catalog?.objects[type]?.group === "OpenStudio HVAC" },
  { id: "outputs", label: () => t("workflow.outputs"), matches: () => false },
  { id: "settings", label: () => t("workflow.settings"), matches: () => false },
  { id: "run", label: () => t("workflow.run"), matches: () => false },
  { id: "results", label: () => t("workflow.results"), matches: () => false },
];
const browser = { counts: {}, group: "building", type: null, handle: null, nextOffset: null, request: 0, view: "objects" };
let browserSearchTimer;

function browserGroupFor(type) {
  return BROWSER_GROUPS.find((group) => group.matches(type))?.id || "hvac";
}

function typeLabel(type) {
  return tCatalog(state.catalog?.objects[type]?.label || type, "labels");
}

function renderBrowserTree() {
  const tree = byId("browser-tree");
  const subtabs = byId("browser-subtabs");
  const subtypes = byId("browser-types");
  const active = document.activeElement;
  const focusKey = (tree.contains(active) || subtabs.contains(active) || subtypes.contains(active))
    && active.dataset.navKey;
  tree.replaceChildren();
  subtabs.replaceChildren();
  subtypes.replaceChildren();
  subtypes.hidden = true;
  const types = Object.keys(state.catalog?.objects || {});
  for (const group of BROWSER_GROUPS) {
    const categories = types.filter((type) => browserGroupFor(type) === group.id);
    const selected = browser.group === group.id && browser.view !== "compliance";
    const button = navigationButton(group.label(), group.id, selected, () => {
      browser.group = group.id;
      if (group.id === "hvac" && state.hvacDiagramsAvailable) {
        showWorkspace("hvac");
        return;
      }
      const preferred = categories.find((type) => browser.counts[type]) || categories[0];
      void selectBrowserType(preferred || null);
    });
    button.className = "browser-group-toggle";
    button.dataset.group = group.id;
    tree.append(button);
    if (selected) {
      let activeTypes = categories;
      let typeTabs = subtabs;
      if (group.id === "hvac" && (state.hvacDiagramsAvailable || state.hvacAuthoring || state.plantConnection)) {
        const label = t(state.hvacDiagramsAvailable ? "workflow.hvac_diagrams_and_operations" : "workflow.operations");
        subtabs.append(navigationButton(label, "operations", browser.view === "hvac",
          () => showWorkspace("hvac")));
      }
      if (group.id === "constructions") {
        const families = [
          ["sets", t("workflow.construction_sets"), []],
          ["assemblies", t("workflow.constructions"), categories.filter((type) => type.startsWith("Construction"))],
          ["materials", t("workflow.materials"), categories.filter((type) => type.startsWith("Material"))],
        ];
        activeTypes = [];
        for (const [key, label, kinds] of families) {
          const current = browser.type === null ? key === "sets" : kinds.includes(browser.type);
          if (current) activeTypes = kinds;
          subtabs.append(navigationButton(label, key, current, () => {
            void selectBrowserType(kinds.find((type) => browser.counts[type]) || kinds[0] || null);
          }));
        }
        typeTabs = subtypes;
        subtypes.hidden = !activeTypes.length;
      }
      for (const type of activeTypes) {
        const label = `${typeLabel(type)} (${browser.counts[type] || 0})`;
        const tab = navigationButton(label, type, browser.view === "objects" && browser.type === type,
          () => { void selectBrowserType(type); });
        tab.className = "browser-type";
        tab.dataset.objectType = type;
        typeTabs.append(tab);
      }
    }
  }
  if (focusKey) [...tree.children, ...subtabs.children, ...subtypes.children]
    .find((button) => button.dataset.navKey === focusKey)?.focus();
}

function navigationButton(label, key, current, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.dataset.navKey = key;
  button.setAttribute("aria-current", String(current));
  button.addEventListener("click", action);
  return button;
}

function showWorkspace(view) {
  browser.view = view;
  byId("object-pane").hidden = view === "compliance";
  byId("tools").hidden = view === "objects";
  byId("object-list-content").hidden = view !== "objects";
  byId("hvac-tools").hidden = view !== "hvac";
  byId("hvac-diagram-card").hidden = view !== "hvac" || !state.hvacDiagramsAvailable;
  byId("compliance-card").hidden = view !== "compliance" || !state.complianceAvailable;
  byId("compliance-tab").setAttribute("aria-current", String(view === "compliance"));
  renderBrowserTree();
  if (view === "hvac" && state.hvacDiagramsAvailable) {
    void refreshHvacDiagrams();
  }
}

function showDetails(panel) {
  document.querySelectorAll("button[data-panel]").forEach((button) => {
    const selected = button.dataset.panel === panel;
    button.setAttribute("aria-current", String(selected));
    byId(`details-${button.dataset.panel}`).hidden = !selected;
  });
}

function resetBrowser() {
  Object.assign(browser, { counts: {}, group: null, type: null, handle: null, nextOffset: null });
  browser.request += 1;
  byId("object-list").replaceChildren();
  byId("object-list-status").textContent = "";
  byId("object-list-more").hidden = true;
  byId("object-list-search").value = "";
  byId("object-list-search").disabled = true;
  const title = byId("object-pane-title");
  delete title.dataset.runtimeText;
  title.textContent = t("browser.choose_type");
}

async function startBrowser() {
  resetBrowser();
  showDetails("model");
  await refreshBrowserCounts();
  const preferred = ["Space", "ThermalZone", "Building"].find((type) => browser.counts[type]);
  const first = preferred || Object.keys(state.catalog.objects).find((type) => browser.counts[type]);
  if (first) await selectBrowserType(first);
  else await selectBrowserType(null);
}

async function refreshBrowserCounts() {
  if (!state.sessionId) {
    renderBrowserTree();
    return;
  }
  const result = await api(`/api/models/${state.sessionId}/objects?limit=1`);
  browser.counts = result.type_counts || {};
  const contents = byId("details-model");
  contents.replaceChildren();
  for (const [type, count] of Object.entries(browser.counts)) {
    contents.append(navigationButton(`${typeLabel(type)} (${count})`, type, false,
      () => { void selectBrowserType(type); }));
  }
  renderBrowserTree();
}

async function refreshBrowser() {
  if (!state.sessionId) return;
  await refreshBrowserCounts();
  if (browser.type) await loadObjectList(true);
}

function markCurrentObject() {
  byId("object-list").querySelectorAll(".object-row").forEach((row) => {
    row.setAttribute("aria-current", String(row.dataset.handle === browser.handle));
  });
}

async function loadObjectList(reset = false) {
  const type = browser.type;
  if (!state.sessionId || !type) return;
  const offset = reset ? 0 : browser.nextOffset;
  if (offset === null) return;
  const request = ++browser.request;
  const query = new URLSearchParams({
    type,
    search: byId("object-list-search").value.trim(),
    limit: "100",
    offset: String(offset),
  });
  try {
    const result = await api(`/api/models/${state.sessionId}/objects?${query.toString()}`);
    if (request !== browser.request) return;
    const list = byId("object-list");
    if (reset) list.replaceChildren();
    if (result.type_counts && JSON.stringify(result.type_counts) !== JSON.stringify(browser.counts)) {
      browser.counts = result.type_counts;
      renderBrowserTree();
    }
    for (const item of result.items) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "object-row";
      button.dataset.handle = item.handle;
      button.textContent = item.name;
      button.addEventListener("click", () => { void openBrowserObject(item.type, item.handle, item.name); });
      cell.append(button);
      row.append(cell);
      list.append(row);
    }
    markCurrentObject();
    browser.nextOffset = result.next_offset;
    byId("object-list-more").hidden = result.next_offset === null;
    byId("object-list-status").textContent = result.total
      ? tf("browser.showing", { shown: String(list.children.length), total: String(result.total) })
      : t("browser.no_objects");
  } catch (error) {
    if (request === browser.request) toast(error.message);
  }
}

async function selectBrowserType(type, handle = null, name = "") {
  browser.type = type;
  if (type) browser.group = browserGroupFor(type);
  browser.handle = handle;
  browser.nextOffset = null;
  browser.request += 1;
  clearInspector();
  byId("object-list").replaceChildren();
  byId("object-list-more").hidden = true;
  const search = byId("object-list-search");
  search.value = "";
  search.disabled = !state.sessionId || !type;
  const title = byId("object-pane-title");
  title.dataset.runtimeText = "true";
  title.textContent = type ? typeLabel(type) : browser.group === "constructions"
    ? t("workflow.construction_sets") : BROWSER_GROUPS.find((group) => group.id === browser.group).label();
  byId("object-list-status").textContent = !state.sessionId ? t("browser.load_first")
    : !type ? t("workflow.not_available") : "";
  showWorkspace("objects");
  const sessionId = state.sessionId;
  await loadObjectList(true);
  if (handle && browser.type === type && browser.handle === handle && state.sessionId === sessionId) {
    await openBrowserObject(type, handle, name);
  }
}

function inspectorSpec(type) {
  const schema = state.catalog.objects[type];
  const fields = schema.fields.filter((field) => field.editable).map((field) => field.id).slice(0, 60);
  const relationships = (state.relationshipCatalog?.relationships || [])
    .filter((item) => item.owner_type === type)
    .map((item) => item.id)
    .slice(0, 5);
  const section = { title: t("browser.properties"), object_type: type, fields };
  if (relationships.length) section.relationships = relationships;
  return {
    version: 2,
    locale: state.locale,
    title: typeLabel(type),
    description: schema.description || "",
    sections: [section],
  };
}

async function openBrowserObject(type, handle, name = "", preserveWorkspace = false) {
  if (!state.catalog?.objects[type]) return;
  if (browser.type !== type && !preserveWorkspace) {
    await selectBrowserType(type, handle, name);
    return;
  }
  browser.handle = handle;
  showDetails("edit");
  markCurrentObject();
  const label = name
    || byId("object-list").querySelector(`.object-row[data-handle="${CSS.escape(handle)}"]`)?.textContent
    || handle;
  await renderSpec(inspectorSpec(type), false, { browse: true });
  if (browser.handle !== handle || (browser.type !== type && !preserveWorkspace)) return;
  const card = byId("form-canvas").querySelector(".section-card");
  if (!card) return;
  const picker = card.querySelector(".object-picker");
  if (![...picker.options].some((option) => option.value === handle)) {
    picker.add(new Option(label, handle));
  }
  byId("form-title").textContent = `${typeLabel(type)}: ${label}`;
  await card.openObject(handle, false);
}

function clearInspector() {
  if (!state.browseMode) return;
  state.spec = null;
  state.browseMode = false;
  const canvas = byId("form-canvas");
  canvas.classList.remove("browse-mode");
  const empty = document.createElement("div");
  empty.className = "empty-state";
  const heading = document.createElement("strong");
  heading.textContent = t("canvas.empty_title");
  const help = document.createElement("span");
  help.textContent = t("canvas.empty_help");
  empty.append(heading, help);
  canvas.replaceChildren(empty);
  const title = byId("form-title");
  delete title.dataset.runtimeText;
  title.textContent = t("canvas.title");
  byId("form-description").textContent = "";
}

async function renderSpec(spec, preserveSelections = false, options = {}) {
  const browse = options.browse ?? Boolean(preserveSelections && spec === state.spec && state.browseMode);
  state.browseMode = browse;
  byId("form-canvas").classList.toggle("browse-mode", browse);
  state.spec = spec;
  byId("form-title").dataset.runtimeText = "true";
  if (!(browse && preserveSelections)) byId("form-title").textContent = spec.title;
  byId("form-description").textContent = spec.description || "";
  const canvas = byId("form-canvas");
  const previousSelections = new Map();
  if (preserveSelections) {
    canvas.querySelectorAll(".section-card").forEach((card) => {
      const picker = card.querySelector(".object-picker");
      const selected = picker?.value;
      if (selected) {
        previousSelections.set(card.dataset.sectionIndex, {
          value: selected,
          label: picker.selectedOptions[0]?.textContent || selected,
        });
      }
    });
  }
  canvas.replaceChildren();
  for (const [sectionIndex, section] of spec.sections.entries()) {
    const schema = state.catalog.objects[section.object_type];
    const schemaLabel = tCatalog(schema.label, "labels");
    const card = document.createElement("section");
    card.className = "section-card";
    card.dataset.objectType = section.object_type;
    card.dataset.sectionIndex = String(sectionIndex);
    const heading = document.createElement("div");
    heading.className = "section-heading";
    const title = document.createElement("h3");
    title.textContent = sectionHeading(section, schema);
    heading.append(title);
    const objectPicker = document.createElement("select");
    objectPicker.className = "object-picker";
    objectPicker.setAttribute("aria-label", tf("form.choose_object", { label: schemaLabel }));
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = tf("form.choose_object", { label: schemaLabel });
    objectPicker.append(empty);
    heading.append(objectPicker);
    card.append(heading);
    const pickerControls = document.createElement("div");
    pickerControls.className = "object-picker-controls";
    pickerControls.hidden = !state.sessionId;
    const objectSearch = document.createElement("input");
    objectSearch.type = "search";
    objectSearch.className = "object-search";
    objectSearch.setAttribute(
      "aria-label",
      tf("form.search_object_aria", { label: schemaLabel }),
    );
    objectSearch.placeholder = t("form.search_objects");
    const loadMore = document.createElement("button");
    loadMore.type = "button";
    loadMore.className = "secondary object-load-more";
    loadMore.textContent = t("form.load_more");
    loadMore.hidden = true;
    pickerControls.append(objectSearch, loadMore);
    card.append(pickerControls);
    const pageSize = 100;
    let nextOffset = 0;
    let resultTotal = 0;
    let pageRequest = 0;
    let searchTimer;
    const loadObjectPage = async (reset = false) => {
      if (!state.sessionId || (!reset && nextOffset === null)) return;
      const request = ++pageRequest;
      const selectedValue = objectPicker.value;
      const selectedOption = objectPicker.selectedOptions[0]?.cloneNode(true);
      const offset = reset ? 0 : nextOffset;
      if (reset) {
        objectPicker.replaceChildren(empty.cloneNode(true));
        if (selectedValue && selectedOption) objectPicker.append(selectedOption);
      }
      objectPicker.disabled = true;
      loadMore.disabled = true;
      const query = new URLSearchParams({
        type: section.object_type,
        search: objectSearch.value.trim(),
        limit: String(pageSize),
        offset: String(offset),
      });
      try {
        const results = await api(
          `/api/models/${state.sessionId}/objects?${query.toString()}`,
        );
        if (request !== pageRequest) return;
        const knownHandles = new Set(
          [...objectPicker.options].map((option) => option.value),
        );
        for (const object of results.items) {
          if (knownHandles.has(object.handle)) continue;
          const option = document.createElement("option");
          option.value = object.handle;
          option.textContent = object.name;
          objectPicker.append(option);
          knownHandles.add(object.handle);
        }
        if (selectedValue && !knownHandles.has(selectedValue) && selectedOption) {
          objectPicker.append(selectedOption);
        }
        objectPicker.value = selectedValue;
        resultTotal = results.total;
        nextOffset = results.next_offset;
        loadMore.hidden = nextOffset === null;
        if (nextOffset !== null) {
          loadMore.textContent = tf("form.load_more_remaining", {
            count: String(resultTotal - nextOffset),
          });
        }
      } catch (error) {
        if (request === pageRequest) toast(error.message);
      } finally {
        if (request === pageRequest) {
          objectPicker.disabled = false;
          loadMore.disabled = false;
        }
      }
    };
    if (state.sessionId && !browse) await loadObjectPage(true);
    const previousSelection = previousSelections.get(String(sectionIndex));
    if (previousSelection) {
      if (![...objectPicker.options].some(
        (option) => option.value === previousSelection.value,
      )) {
        objectPicker.add(new Option(previousSelection.label, previousSelection.value));
      }
      objectPicker.value = previousSelection.value;
    }
    objectSearch.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { void loadObjectPage(true); }, 200);
    });
    loadMore.addEventListener("click", () => { void loadObjectPage(); });
    const usageNote = document.createElement("p");
    usageNote.className = "object-usage";
    usageNote.hidden = true;
    card.append(usageNote);
    const fields = document.createElement("div");
    fields.className = "fields";
    const fieldNodes = [];
    const relationshipLists = [];
    for (const relationshipId of section.relationships || []) {
      const relationship = state.relationshipCatalog.relationships
        .find((item) => item.id === relationshipId);
      const container = document.createElement("section");
      container.className = "relationship-list";
      container.dataset.relationshipId = relationshipId;
      card.append(container);
      relationshipLists.push({ relationship, container });
    }
    let fieldGroup = null;
    for (const fieldId of section.fields) {
      const field = schema.fields.find((item) => item.id === fieldId);
      if (!field || !field.editable) continue;
      if (browse && field.section && field.section !== fieldGroup) {
        fieldGroup = field.section;
        const groupHeading = document.createElement("h4");
        groupHeading.className = "field-group";
        groupHeading.textContent = tCatalog(field.section, "sections");
        fields.append(groupHeading);
      }
      const wrapper = document.createElement("div");
      wrapper.className = "field";
      const fieldLabel = document.createElement("label");
      fieldLabel.textContent = field.name;
      const row = document.createElement("div");
      row.className = "input-row";
      let input;
      let modeInput = null;
      if (field.type === "choice" && field.choices.length) {
        input = makeSelect([{ value: "", label: t("form.not_set") }, ...field.choices.map((item) => ({ value: item.value, label: item.label }))]);
      } else if (field.type === "objectlist") {
        input = makeSelect([{ value: "", label: t("form.not_set") }]);
      } else {
        input = document.createElement("input");
        input.type = field.type === "real" || field.type === "integer" ? "number" : "text";
        if (field.minimum !== null) input.min = field.minimum;
        if (field.maximum !== null) input.max = field.maximum;
        if (field.type === "integer") input.step = "1";
        else if (field.type === "real") input.step = "any";
      }
      if (
        ["real", "integer"].includes(field.type)
        && (field.autosizable || field.autocalculatable)
      ) {
        modeInput = document.createElement("select");
        modeInput.className = "numeric-mode";
        modeInput.setAttribute(
          "aria-label",
          tf("form.field_mode", { field: field.name }),
        );
        modeInput.append(new Option(t("form.value"), "value"));
        if (field.autosizable) modeInput.append(new Option(t("form.autosize"), "autosize"));
        if (field.autocalculatable) {
          modeInput.append(new Option(t("form.autocalculate"), "autocalculate"));
        }
        modeInput.disabled = true;
      }
      input.dataset.fieldId = field.id;
      input.dataset.fieldType = field.type;
      input.id = `field-${sectionIndex}-${field.id}`;
      fieldLabel.htmlFor = input.id;
      input.disabled = true;
      if (modeInput) row.append(modeInput);
      row.append(input);
      let linkedAction;
      if (field.type === "objectlist") {
        linkedAction = document.createElement("button");
        linkedAction.type = "button";
        linkedAction.className = "link-action";
        linkedAction.disabled = true;
        linkedAction.textContent = t("form.no_linked_object");
        row.append(linkedAction);
      }
      if (field.units) {
        const unit = document.createElement("span");
        unit.className = "unit";
        unit.textContent = state.unitSystem === "IP" && field.ip_units
          ? field.ip_units
          : field.units;
        row.append(unit);
      }
      wrapper.append(fieldLabel, row);
      const note = document.createElement("small");
      note.textContent = field.note || (field.required ? t("form.required") : "");
      wrapper.append(note);
      fields.append(wrapper);
      fieldNodes.push({ field, input, linkedAction, modeInput });
    }
    card.append(fields);
    const computedValues = document.createElement("section");
    computedValues.className = "computed-values";
    computedValues.hidden = true;
    card.append(computedValues);
    const layerEditor = document.createElement("div");
    layerEditor.className = "layer-editor";
    card.append(layerEditor);
    const save = document.createElement("button");
    save.className = "field-actions";
    save.textContent = t("form.save_changes");
    save.disabled = true;
    save.hidden = fieldNodes.length === 0;
    card.append(save);
    const updateLinkedAction = ({ input, linkedAction }) => {
      if (!linkedAction) return;
      const option = input.selectedOptions[0];
      linkedAction.disabled = input.disabled || !input.value || !option?.dataset.objectType;
      linkedAction.textContent = option?.dataset.objectType
        ? `Open linked ${state.catalog.objects[option.dataset.objectType]?.label || option.dataset.objectType}`
        : "No linked object";
    };
    const openLinkedObject = async (targetHandle, targetType, scroll = true) => {
      const targetCard = [...canvas.querySelectorAll(".section-card")]
        .find((candidate) => candidate !== card && candidate.dataset.objectType === targetType);
      if (!targetCard) {
        if (browse) {
          // The inspector shows one object; follow the link only on request.
          if (scroll) await openBrowserObject(targetType, targetHandle);
          return;
        }
        const label = state.catalog.objects[targetType]?.label || targetType;
        toast(tf("message.form_missing", { label }));
        return;
      }
      await targetCard.openObject(targetHandle, false);
      if (scroll) targetCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
    };
    for (const fieldNode of fieldNodes) {
      const { input, linkedAction } = fieldNode;
      if (!linkedAction) continue;
      input.addEventListener("change", () => {
        updateLinkedAction(fieldNode);
        const option = input.selectedOptions[0];
        if (input.value && option?.dataset.objectType) {
          void openLinkedObject(input.value, option.dataset.objectType, false);
        }
      });
      linkedAction.addEventListener("click", () => {
        const option = input.selectedOptions[0];
        if (input.value && option?.dataset.objectType) {
          void openLinkedObject(input.value, option.dataset.objectType);
        }
      });
    }
    const loadObject = async (followLinks = true) => {
      save.disabled = true;
      fieldNodes.forEach(({ input, modeInput }) => {
        input.disabled = true;
        input.value = "";
        if (modeInput) {
          modeInput.disabled = true;
          modeInput.value = "value";
        }
      });
      fieldNodes.forEach(updateLinkedAction);
      layerEditor.replaceChildren();
      usageNote.hidden = true;
      relationshipLists.forEach(({ container }) => container.replaceChildren());
      if (!objectPicker.value) return;
      try {
        const selectedHandle = objectPicker.value;
        const object = await api(
          `/api/models/${state.sessionId}/objects/${encodeURIComponent(selectedHandle)}?units=${state.unitSystem}`,
        );
        if (objectPicker.value !== selectedHandle) return;
        for (const fieldNode of fieldNodes) {
          const { field, input, linkedAction, modeInput } = fieldNode;
          const value = object.values[field.id] ?? "";
          const fieldMetadata = object.field_metadata?.[field.id];
          if (fieldMetadata && input.type === "number") {
            if (fieldMetadata.minimum === null) input.removeAttribute("min");
            else if (fieldMetadata.minimum !== undefined) input.min = fieldMetadata.minimum;
            if (fieldMetadata.maximum === null) input.removeAttribute("max");
            else if (fieldMetadata.maximum !== undefined) input.max = fieldMetadata.maximum;
          }
          if (field.type === "objectlist") {
            const opts = [{ value: "", label: "Not set" }, ...(object.reference_options[field.id] || []).map((candidate) => ({
              value: candidate.handle,
              label: `${candidate.type}: ${candidate.name}`,
              objectType: candidate.type,
            }))];
            input.replaceChildren();
            opts.forEach((opt) => {
              const node = document.createElement("option");
              node.value = opt.value;
              node.textContent = opt.label;
              if (opt.objectType) node.dataset.objectType = opt.objectType;
              input.append(node);
            });
            const link = object.reference_links[field.id];
            const current = opts.find((opt) => opt.value === link?.handle);
            if (value && !current) {
              const unresolved = document.createElement("option");
              unresolved.value = "";
              unresolved.textContent = tf("form.unresolved_reference", { value });
              input.append(unresolved);
            }
            input.value = current ? current.value : "";
          } else {
            const special = String(value).trim().toLowerCase();
            if (
              modeInput
              && ["autosize", "autocalculate"].includes(special)
            ) {
              modeInput.value = special;
              input.value = "";
            } else {
              if (modeInput) modeInput.value = "value";
              input.value = value;
            }
          }
          input.dataset.dirty = "false";
          if (modeInput) {
            modeInput.disabled = false;
            input.disabled = modeInput.value !== "value";
          } else input.disabled = false;
          updateLinkedAction(fieldNode);
          if (linkedAction && input.value && !object.reference_links[field.id]) {
            linkedAction.textContent = t("form.linked_unavailable");
          }
        }
        renderLayers(layerEditor, schema, object);
        renderComputedValues(computedValues, object.computed || []);
        if (object.reference_usage > 1) {
          usageNote.textContent = tf("form.shared_by", {
            count: String(object.reference_usage),
          });
          usageNote.hidden = false;
        }
        save.disabled = false;
        for (const { relationship, container } of relationshipLists) {
          const result = await api(
            `/api/models/${state.sessionId}/relationships/${encodeURIComponent(relationship.id)}?handle=${encodeURIComponent(selectedHandle)}`,
          );
          if (objectPicker.value !== selectedHandle) return;
          renderRelatedItems(container, relationship, result.items);
        }
        if (followLinks) await card.syncLinkedObjects();
      } catch (error) {
        toast(error.message);
      }
    };
    card.openObject = async (handle, followLinks = true) => {
      objectPicker.value = handle;
      await loadObject(followLinks);
    };
    card.syncLinkedObjects = async () => {
      for (const { field, input } of fieldNodes) {
        if (field.type !== "objectlist") continue;
        const option = input.selectedOptions[0];
        if (input.value && option?.dataset.objectType) {
          await openLinkedObject(input.value, option.dataset.objectType, false);
        }
      }
    };
    objectPicker.addEventListener("change", () => { void loadObject(); });
    save.addEventListener("click", async () => {
      if (!objectPicker.value) return;
      try {
        for (const { field, input, modeInput } of fieldNodes) {
          if (input.dataset.dirty !== "true") continue;
          const raw = modeInput && modeInput.value !== "value"
            ? modeInput.value
            : input.value;
          const result = await api(`/api/models/${state.sessionId}/commands`, {
            method: "POST",
            body: JSON.stringify({
              type: "set_field",
              handle: objectPicker.value,
              field_id: field.id,
              value: raw === "" ? null : raw,
              units: state.unitSystem,
            }),
          });
          input.dataset.dirty = "false";
          byId("undo").disabled = !result.can_undo;
          byId("redo").disabled = !result.can_redo;
        }
        toast(t("message.changes_saved"));
        objectPicker.dispatchEvent(new Event("change"));
        if (browse) void loadObjectList(true);
      } catch (error) {
        toast(tf("message.save_stopped", { error: error.message }));
      }
    });
    fieldNodes.forEach(({ input }) => {
      input.addEventListener("input", () => { input.dataset.dirty = "true"; });
      input.addEventListener("change", () => { input.dataset.dirty = "true"; });
    });
    fieldNodes.forEach(({ input, modeInput }) => {
      if (!modeInput) return;
      modeInput.addEventListener("change", () => {
        input.disabled = modeInput.value !== "value";
        input.dataset.dirty = "true";
      });
    });
    canvas.append(card);
  }
  if (preserveSelections) {
    for (const card of canvas.querySelectorAll(".section-card")) {
      const selected = previousSelections.get(card.dataset.sectionIndex);
      if (selected && [...card.querySelectorAll(".object-picker option")].some((option) => option.value === selected.value)) {
        await card.openObject(selected.value, false);
      }
    }
    for (const card of canvas.querySelectorAll(".section-card")) {
      await card.syncLinkedObjects();
    }
  }
}

function renderLayers(container, schema, object) {
  container.replaceChildren();
  const fields = schema.extensible_group || [];
  if (schema.idd_name === "OS:Schedule:Day") {
    renderScheduleDay(container, schema, object);
    return;
  }
  if (schema.idd_name === "OS:Schedule:Ruleset") {
    renderScheduleRuleset(container, object);
    return;
  }
  if (!fields.length || schema.idd_name !== "OS:Construction") return;
  const title = document.createElement("h4");
  title.textContent = t("form.material_layers");
  container.append(title);
  const list = document.createElement("div");
  list.className = "layer-list";
  (object.extensible_groups || []).forEach((group, groupIndex) => {
    const row = document.createElement("div");
    row.className = "layer-row";
    row.append(Object.assign(document.createElement("span"), {
      textContent: tf("form.layer", { number: String(groupIndex + 1) }),
    }));
    for (const field of fields) {
      const options = (object.reference_options[field.id] || []).map((item) => ({
        value: item.handle, label: `${item.type}: ${item.name}`, name: item.name,
      }));
      const input = makeSelect([{ value: "", label: t("form.choose_material") }, ...options], "");
      const existing = options.find((item) => item.name === group[field.id]);
      input.value = existing ? existing.value : "";
      input.disabled = false;
      input.setAttribute(
        "aria-label",
        tf("form.layer_field", { number: String(groupIndex + 1), field: field.name }),
      );
      input.addEventListener("change", async () => {
        if (!input.value) return;
        try {
          const result = await api(`/api/models/${state.sessionId}/commands`, {
            method: "POST",
            body: JSON.stringify({
              type: "set_field", handle: object.handle, field_id: field.id,
              group_index: groupIndex, value: input.value,
            }),
          });
          byId("undo").disabled = !result.can_undo;
          byId("redo").disabled = !result.can_redo;
          toast(t("message.layer_updated"));
        } catch (error) {
          toast(error.message);
        }
      });
      row.append(input);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "secondary";
    remove.textContent = t("form.remove");
    remove.setAttribute(
      "aria-label",
      tf("form.remove_layer", { number: String(groupIndex + 1) }),
    );
    remove.addEventListener("click", async () => {
      try {
        const result = await api(`/api/models/${state.sessionId}/commands`, {
          method: "POST",
          body: JSON.stringify({
            type: "remove_extensible_group", handle: object.handle, group_index: groupIndex,
          }),
        });
        byId("undo").disabled = !result.can_undo;
        byId("redo").disabled = !result.can_redo;
        const refreshed = await api(`/api/models/${state.sessionId}/objects/${encodeURIComponent(object.handle)}`);
        renderLayers(container, schema, refreshed);
      } catch (error) {
        toast(error.message);
      }
    });
    row.append(remove);
    list.append(row);
  });
  container.append(list);
  if (schema.idd_name === "OS:Construction" && fields.length === 1) {
    const addRow = document.createElement("div");
    addRow.className = "layer-row";
    const select = makeSelect([
      { value: "", label: "Choose material to add" },
      ...(object.reference_options[fields[0].id] || []).map((item) => ({
        value: item.handle, label: `${item.type}: ${item.name}`,
      })),
    ]);
    const add = document.createElement("button");
    add.type = "button";
    add.textContent = t("form.add_layer");
    add.addEventListener("click", async () => {
      if (!select.value) return toast(t("message.choose_material"));
      try {
        const result = await api(`/api/models/${state.sessionId}/commands`, {
          method: "POST",
          body: JSON.stringify({
            type: "add_extensible_group",
            handle: object.handle,
            values: { [fields[0].id]: select.value },
          }),
        });
        byId("undo").disabled = !result.can_undo;
        byId("redo").disabled = !result.can_redo;
        const refreshed = await api(`/api/models/${state.sessionId}/objects/${encodeURIComponent(object.handle)}`);
        renderLayers(container, schema, refreshed);
      } catch (error) {
        toast(error.message);
      }
    });
    addRow.append(select, add);
    container.append(addRow);
  }
}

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
  const setGroupField = async (groupIndex, field, input, previous) => {
    if (!input.value) {
      input.value = previous;
      toast(tf("message.required_field", { field: field.name }));
      return;
    }
    const nextGroups = groups.map((group) => ({ ...group }));
    nextGroups[groupIndex][field.id] = input.value;
    const newTime = Number(nextGroups[groupIndex][hourField.id]) * 60
      + Number(nextGroups[groupIndex][minuteField.id]);
    if (
      !Number.isFinite(newTime)
      || newTime < 0
      || newTime > 1440
      || nextGroups.some((group, index) => index !== groupIndex
        && Number(group[hourField.id]) * 60 + Number(group[minuteField.id]) === newTime)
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
    const time = Number(newValues[hourField.id].value) * 60
      + Number(newValues[minuteField.id].value);
    const duplicateTime = groups.some((group) =>
      Number(group[hourField.id]) * 60 + Number(group[minuteField.id]) === time
    );
    if (!Number.isFinite(time) || time < 0 || time > 1440 || duplicateTime) {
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

byId("model-file").addEventListener("change", () => { byId("upload").disabled = !byId("model-file").files.length; });
byId("compliance-tab").addEventListener("click", () => showWorkspace("compliance"));
document.querySelectorAll("button[data-panel]").forEach((button) => {
  button.addEventListener("click", () => showDetails(button.dataset.panel));
});
byId("object-list-search").addEventListener("input", () => {
  clearTimeout(browserSearchTimer);
  browserSearchTimer = setTimeout(() => { void loadObjectList(true); }, 200);
});
byId("object-list-more").addEventListener("click", () => { void loadObjectList(); });
byId("unit-system").addEventListener("change", async () => {
  const previous = state.unitSystem;
  state.unitSystem = byId("unit-system").value;
  try {
    if (state.spec) await renderSpec(state.spec, true);
  } catch (error) {
    state.unitSystem = previous;
    byId("unit-system").value = previous;
    toast(error.message);
  }
});
byId("upload").addEventListener("click", async () => {
  try { await uploadModel(); } catch (error) { toast(error.message); }
});
byId("hvac-template").addEventListener("change", () => {
  clearHvacPreview();
  updateHvacControlZone();
});
byId("hvac-zone").addEventListener("change", () => {
  clearHvacPreview();
  updateHvacControlZone();
});
byId("hvac-replace").addEventListener("change", async () => {
  invalidateHvacPreview();
  try {
    await refreshHvacZones();
  } catch (error) {
    toast(error.message);
  }
});
byId("hvac-control-zone").addEventListener("change", invalidateHvacPreview);
byId("hvac-plant-sharing").addEventListener("change", invalidateHvacPreview);
byId("hvac-reviewed").addEventListener("change", updateHvacConfirmAvailability);
byId("hvac-preview").addEventListener("click", async () => {
  await previewHvacBuild();
});
byId("hvac-confirm").addEventListener("click", async () => {
  await confirmHvacBuild();
});
byId("plant-loop").addEventListener("change", invalidatePlantPreview);
byId("plant-component").addEventListener("change", invalidatePlantPreview);
byId("plant-side").addEventListener("change", invalidatePlantPreview);
byId("plant-preview").addEventListener("click", async () => {
  await previewPlantConnection();
});
byId("plant-confirm").addEventListener("click", async () => {
  await confirmPlantConnection();
});
byId("air-zone-action").addEventListener("change", () => {
  clearTopologyPreviews();
  refreshAirZoneControls();
});
byId("air-zone-loop").addEventListener("change", () => {
  clearTopologyPreviews();
  refreshAirZoneControls();
});
byId("air-zone-target").addEventListener("change", () => {
  clearTopologyPreviews();
  const zone = state.topology?.zones.find(
    (item) => item.handle === byId("air-zone-target").value,
  );
  if (zone?.air_loop) byId("air-zone-loop").value = zone.air_loop.handle;
  refreshAirZoneControls();
});
byId("air-zone-terminal").addEventListener("change", clearTopologyPreviews);
byId("air-zone-replace").addEventListener("change", () => {
  clearTopologyPreviews();
  refreshAirZoneControls();
});
byId("air-zone-preview").addEventListener("click", previewAirZoneEdit);
byId("air-zone-confirm").addEventListener("click", confirmAirZoneEdit);
byId("air-zone-reviewed").addEventListener("change", () => {
  byId("air-zone-confirm").disabled = !(
    state.airZonePreview
    && (state.airZonePreview.expected_removed_handles.length === 0
      || byId("air-zone-reviewed").checked)
  );
});
byId("air-supply-reviewed").addEventListener("change", () => {
  byId("air-supply-confirm").disabled = !(
    state.airSupplyPreview
    && (state.airSupplyPreview.expected_removed_handles.length === 0
      || byId("air-supply-reviewed").checked)
  );
});
byId("plant-disconnect-reviewed").addEventListener("change", () => {
  byId("plant-disconnect-confirm").disabled = !(
    state.plantDisconnectPreview
    && (state.plantDisconnectPreview.expected_removed_handles.length === 0
      || byId("plant-disconnect-reviewed").checked)
  );
});

byId("air-supply-action").addEventListener("change", () => {
  clearTopologyPreviews();
  refreshAirSupplyComponents();
});
byId("air-supply-loop").addEventListener("change", async () => {
  clearTopologyPreviews();
  refreshAirSupplyComponents();
  await refreshAirSupplyNodes();
});
byId("air-supply-component").addEventListener("change", () => {
  clearTopologyPreviews();
  refreshAirSupplyAvailability();
});
byId("air-supply-node").addEventListener("change", () => {
  clearTopologyPreviews();
  refreshAirSupplyAvailability();
});
byId("air-supply-preview").addEventListener("click", previewAirSupplyEdit);
byId("air-supply-confirm").addEventListener("click", confirmAirSupplyEdit);

byId("plant-disconnect-loop").addEventListener("change", async () => {
  clearTopologyPreviews();
  await refreshPlantDisconnectComponents();
});
byId("plant-disconnect-side").addEventListener("change", async () => {
  clearTopologyPreviews();
  await refreshPlantDisconnectComponents();
});
byId("plant-disconnect-component").addEventListener("change", () => {
  clearTopologyPreviews();
  byId("plant-disconnect-preview").disabled = !byId("plant-disconnect-component").value;
});
byId("plant-disconnect-preview").addEventListener("click", previewPlantDisconnection);
byId("plant-disconnect-confirm").addEventListener("click", confirmPlantDisconnection);

byId("hvac-delete-component").addEventListener("change", clearTopologyPreviews);
byId("hvac-delete-preview").addEventListener("click", previewComponentDeletion);
byId("hvac-delete-reviewed").addEventListener("change", () => {
  byId("hvac-delete-confirm").disabled = !(
    state.deletionPreview && byId("hvac-delete-reviewed").checked
  );
});
byId("hvac-delete-confirm").addEventListener("click", confirmComponentDeletion);

byId("priority-zone").addEventListener("change", async () => {
  clearTopologyPreviews();
  await refreshZoneEquipment();
});
byId("priority-equipment").addEventListener("change", clearTopologyPreviews);
byId("priority-load").addEventListener("change", clearTopologyPreviews);
byId("priority-value").addEventListener("input", clearTopologyPreviews);
byId("priority-preview").addEventListener("click", previewZonePriority);
byId("priority-confirm").addEventListener("click", confirmZonePriority);
byId("compliance-epw").addEventListener("change", () => uploadComplianceWeather("epw"));
byId("compliance-ddy").addEventListener("change", () => uploadComplianceWeather("ddy"));
for (const id of ["compliance-code", "compliance-storeys"]) {
  byId(id).addEventListener("input", () => {
    state.compliancePreflightPassed = false;
    updateComplianceButtons();
  });
  byId(id).addEventListener("change", () => {
    state.compliancePreflightPassed = false;
    updateComplianceButtons();
  });
}
byId("compliance-preflight").addEventListener("click", runCompliancePreflight);
byId("compliance-submit").addEventListener("click", submitComplianceRun);
byId("compliance-cancel").addEventListener("click", cancelComplianceRun);
byId("language").addEventListener("change", () => {
  setLocale(byId("language").value).catch((error) => toast(error.message));
});
byId("download").addEventListener("click", async () => {
  try {
    const blob = await api(`/api/models/${state.sessionId}/download`);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "openstudio-model.osm";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (error) { toast(error.message); }
});
byId("undo").addEventListener("click", async () => {
  try {
    const result = await api(`/api/models/${state.sessionId}/history`, { method: "POST", body: JSON.stringify({ action: "undo" }) });
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    if (state.spec) await renderSpec(state.spec, true);
    clearHvacPreview();
    clearPlantPreview();
    clearTopologyPreviews();
    await refreshHvacZones();
    await refreshPlantConnectionOptions();
    await refreshHvacTopologyOptions();
    await refreshBrowser();
    toast(t("message.undo"));
  } catch (error) { toast(error.message); }
});
byId("redo").addEventListener("click", async () => {
  try {
    const result = await api(`/api/models/${state.sessionId}/history`, { method: "POST", body: JSON.stringify({ action: "redo" }) });
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    if (state.spec) await renderSpec(state.spec, true);
    clearHvacPreview();
    clearPlantPreview();
    clearTopologyPreviews();
    await refreshHvacZones();
    await refreshPlantConnectionOptions();
    await refreshHvacTopologyOptions();
    await refreshBrowser();
    toast(t("message.redo"));
  } catch (error) { toast(error.message); }
});

async function resumeSession() {
  const sessionId = sessionStorage.getItem("btapUiSession");
  if (!sessionId) return;
  let result;
  try {
    result = await api(`/api/models/${encodeURIComponent(sessionId)}`);
  } catch (error) {
    sessionStorage.removeItem("btapUiSession");
    return;
  }
  state.sessionId = result.session_id;
  byId("model-state").textContent = tf("model.resumed", {
    count: String(result.objects.total),
    revision: String(result.revision),
  });
  byId("model-state").dataset.runtimeText = "true";
  byId("download").disabled = false;
  byId("undo").disabled = !result.can_undo;
  byId("redo").disabled = !result.can_redo;
  await startBrowser().catch((error) => toast(error.message));
  await Promise.all([
    loadHvacAuthoring().catch((error) => toast(error.message)),
    loadComplianceAuthoring().catch((error) => toast(error.message)),
  ]);
}

setLocale(state.locale)
  .catch((error) => toast(error.message))
  .finally(() => loadCatalog()
    .then(resumeSession)
    .catch((error) => toast(error.message)));
