"use strict";

import { createHvacDiagramWorkflow } from "./hvac-diagrams.js";
import { createScheduleWorkflow } from "./schedules.js";
import { createConstructionWorkflow } from "./construction-editor.js";
import { createLoadWorkflow } from "./loads.js";
import { createSiteWorkflow } from "./site-workflow.js";
import { createSpaceTypesWorkflow } from "./space-types-workflow.js";
import { facilityPropertyFieldIds } from "./facility-workflow.js";
import { createGeometryWorkflow } from "./geometry-workflow.js";
import { createModelTree } from "./model-tree.js";
import { createModelViewer } from "./model-viewer.js";
import { createThermalZonesWorkflow } from "./thermal-zones-workflow.js";
import { createOutputsWorkflow } from "./outputs-workflow.js";
import { createSimulationSettingsWorkflow } from "./simulation-settings-workflow.js";
import { createSpacesWorkflow } from "./spaces-workflow.js";
import { createSimulationWorkflow } from "./simulation-workflow.js";
import { createLibraryWorkflow } from "./library-workflow.js";
import { createResultsWorkflow } from "./results-workflow.js";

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
  plantConnection: false,
  plantConnectionOptions: { loops: [], components: [] },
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
const hvacDiagrams = createHvacDiagramWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject,
  openHvacProperties,
  onPlantLoopDrop: previewDroppedPlantComponent,
  onAddAirLoopZone: openAddAirLoopZone,
  onRemoveAirLoopZone: openRemoveAirLoopZone,
  onAddZoneEquipment: openZoneEquipmentDialog,
  onRemoveZoneEquipment: openZoneEquipmentRemoval,
});
const scheduleWorkflow = createScheduleWorkflow({
  state, byId, api, t, tf, toast, refreshBrowser, openBrowserObject, renderLayers,
});
const constructionWorkflow = createConstructionWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject, makeSelect,
});
const loadWorkflow = createLoadWorkflow();
const siteWorkflow = createSiteWorkflow({
  state, byId, api, t, toast,
  weatherChanged: () => loadComplianceAuthoring().catch((error) => toast(error.message)),
});
const spaceTypesWorkflow = createSpaceTypesWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject, refreshBrowser,
});
const modelTree = createModelTree({
  state, byId, api, t, tf, typeLabel, openBrowserObject,
  onSelect: (node) => modelViewer.highlight(node),
});
const modelViewer = createModelViewer({
  state, root: byId("model-viewer"), api, t, tf,
  onPick: (path) => modelTree.reveal(path),
  // Facility is a viewer and selector; set editable: true to turn on moving
  // spaces (kept for a future geometry editor).
  editable: false,
  onMove: async ({ handle, name, delta }) => {
    const result = await api(`/api/models/${state.sessionId}/commands`, {
      method: "POST",
      body: JSON.stringify({ type: "translate_space", handle, delta }),
    });
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    await Promise.all([modelTree.refresh(), modelViewer.refresh()]);
    if (browser.handle === handle) await openBrowserObject("Space", handle, name, true);
    const matched = result.value.matched_surfaces;
    toast(matched ? tf("viewer.moved_matched", { name, count: matched }) : tf("viewer.moved", { name }));
  },
});
const geometryWorkflow = createGeometryWorkflow({
  state, root: byId("geometry-workflow"), api, t, tf, openBrowserObject,
});
const thermalZonesWorkflow = createThermalZonesWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject,
});
const outputsWorkflow = createOutputsWorkflow({ state, byId, api, t, tf, toast });
const simulationSettingsWorkflow = createSimulationSettingsWorkflow({
  state, byId, api, t, tf, toast,
});
const spacesWorkflow = createSpacesWorkflow({
  state,
  byId,
  api,
  openBrowserObject: (type, handle, name) => (
    openBrowserObject(type, handle, name, true)
  ),
  historyChanged: (result) => {
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
  },
  t,
  toast,
});
const simulationWorkflow = createSimulationWorkflow({ state, byId, api, t });
const libraryWorkflow = createLibraryWorkflow({
  state, root: byId("details-library"), api, refreshBrowser,
});
const resultsWorkflow = createResultsWorkflow({
  state, root: byId("results-workflow"), api, t, tf,
});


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
    const text = state.translations[element.dataset.i18n];
    if (element.dataset.runtimeText !== "true" && text) {
      element.textContent = text;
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
  const bundle = await readWithRetry(`/api/ui/translations?locale=${encodeURIComponent(locale)}`);
  if (request !== localeRequest) return;
  applyTranslations(bundle);
  simulationSettingsWorkflow.refreshLabels();
  if (state.spec?.version === 2) state.spec.locale = state.locale;
  renderBrowserTree();
  siteWorkflow.translate();
  if (browser.type) byId("object-pane-title").textContent = typeLabel(browser.type);
  if (browser.view === "results") await resultsWorkflow.refresh();
  if (browser.view === "geometry") await geometryWorkflow.refresh();
  if (browser.view === "spaces") await spacesWorkflow.refresh();
  if (browser.view === "thermal-zones") await thermalZonesWorkflow.refresh();
  if (browser.view === "outputs") void outputsWorkflow.refresh();
  if (browser.view === "building-tree") await Promise.all([modelTree.refresh(), modelViewer.refresh()]);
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
  if (!response.ok) {
    throw Object.assign(new Error(body.error || `Request failed (${response.status})`), {
      status: response.status,
    });
  }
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

async function readWithRetry(path) {
  for (const delay of [250, 750]) {
    try {
      return await api(path);
    } catch (error) {
      if (!(error instanceof TypeError) && ![502, 503, 504].includes(error.status)) throw error;
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
  }
  return api(path);
}

function toast(message) {
  const node = byId("toast");
  node.textContent = tText(message);
  if (node.dataset.i18n) delete node.dataset.i18n;
  // A popover joins the top layer, so the message shows above an open dialog.
  if (node.showPopover) {
    if (node.matches(":popover-open")) node.hidePopover();
    node.showPopover();
  }
  node.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.classList.remove("show");
    if (node.hidePopover && node.matches(":popover-open")) node.hidePopover();
  }, 3200);
}

async function loadCatalog() {
  [state.catalog, state.relationshipCatalog, state.hvacIcons] = await Promise.all([
    readWithRetry("/api/catalog"),
    readWithRetry("/api/relationships"),
    // Icons are decoration: a page without them still works.
    readWithRetry("/api/hvac/icons").then((result) => result.icons, () => ({})),
  ]);
  renderBrowserTree();
}

async function uploadModel() {
  const file = byId("model-file").files[0];
  if (!file) return;
  const result = await api(`/api/models${replacesQuery()}`, { method: "POST", body: file });
  await openNewSession(result, file.name);
  toast("Model loaded into a temporary server-side session.");
}

// Development: a server started with --model opens that file whenever the
// page has no session of its own to resume.
async function openStartupModel() {
  const startup = await readWithRetry("/api/ui/startup-model");
  if (!startup.available) return;
  const result = await api(`/api/ui/startup-model${replacesQuery()}`, { method: "POST" });
  await openNewSession(result, result.filename);
}

// Loading replaces this page's session, which therefore does not count
// against the server's session limit and is freed by the same request.
function replacesQuery() {
  return state.sessionId ? `?replaces=${encodeURIComponent(state.sessionId)}` : "";
}

async function openNewSession(result, filename) {
  const previousSession = state.sessionId;
  if (state.compliancePollTimer) clearTimeout(state.compliancePollTimer);
  resultsWorkflow.clear();
  geometryWorkflow.clear();
  hvacDiagrams.cancel();
  state.sessionId = result.session_id;
  sessionStorage.setItem("btapUiSession", state.sessionId);
  state.complianceJobId = null;
  state.complianceWeatherReady = false;
  state.compliancePreflightPassed = false;
  byId("model-state").textContent = tf("model.loaded", {
    filename,
    count: String(result.objects.total),
  });
  byId("model-state").dataset.runtimeText = "true";
  byId("download").disabled = false;
  byId("open-library").disabled = false;
  byId("undo").disabled = true;
  byId("redo").disabled = true;
  simulationWorkflow.stop();
  clearInspector();
  await startBrowser().catch((error) => toast(error.message));
  if (previousSession && previousSession !== state.sessionId && result.replaced !== previousSession) {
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
  hvacDiagrams.cancel();
  byId("hvac-diagram-card").hidden = true;
  byId("hvac-diagram-status").textContent = "";
  byId("hvac-diagram-content").replaceChildren();
  const result = await readWithRetry("/api/hvac/templates");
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

async function refreshHvacDiagrams() {
  return hvacDiagrams.refresh();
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
  const sessionId = state.sessionId;
  const [loops, components] = await Promise.all([
    api(`/api/models/${sessionId}/hvac/plant-loops`),
    api(`/api/models/${sessionId}/hvac/components`),
  ]);
  if (sessionId !== state.sessionId) return;
  state.plantConnectionOptions = {
    loops: loops.items,
    components: components.items,
  };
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

async function previewDroppedPlantComponent(loopHandle, side, componentHandle) {
  const loop = state.plantConnectionOptions.loops.find(
    (item) => item.handle === loopHandle,
  );
  const component = state.plantConnectionOptions.components.find(
    (item) => item.handle === componentHandle,
  );
  if (!loop || !component || !["Supply", "Demand"].includes(side)) {
    toast(t("plant.drop_invalid"));
    return;
  }
  byId("plant-loop").value = loop.handle;
  byId("plant-component").value = component.handle;
  byId("plant-side").value = side;
  invalidatePlantPreview();
  await previewPlantConnection();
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
    await refreshInspector();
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
    await refreshInspector();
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
    await refreshInspector();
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
    await refreshInspector();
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
    await refreshInspector();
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
    await refreshInspector();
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
    await refreshInspector();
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
    term.textContent = tText(item.label);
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
  { id: "schedules", label: () => t("browser.tab.schedules"), matches: (type) => type.startsWith("Schedule") || type === "DefaultScheduleSet" },
  { id: "constructions", label: () => t("browser.tab.constructions"), matches: (type) => isConstructionSetType(type) || type.startsWith("Construction") || type.startsWith("Material") || type.startsWith("WindowMaterial:") },
  { id: "loads", label: () => t("browser.tab.loads"), matches: (type) => /^(Lights|ElectricEquipment|People)(:Definition)?$/.test(type) || type === "DesignSpecification:OutdoorAir" || LOAD_IDD_GROUPS.has(state.catalog?.objects[type]?.group) },
  { id: "space_types", label: () => t("browser.tab.space_types"), matches: (type) => type === "SpaceType" },
  { id: "geometry", label: () => t("workflow.geometry"), matches: (type) => ["Surface", "SubSurface"].includes(type) },
  { id: "facility", label: () => t("workflow.facility"), matches: (type) => ["Building", "BuildingStory"].includes(type) },
  { id: "spaces", label: () => t("workflow.spaces"), matches: (type) => type === "Space" },
  { id: "zones", label: () => t("browser.tab.zones"), matches: (type) => ["ThermalZone", "Sizing:Zone", "ThermostatSetpoint:DualSetpoint"].includes(type) },
  { id: "hvac", label: () => t("browser.tab.hvac"), matches: (type) => state.catalog?.objects[type]?.group === "OpenStudio HVAC" },
  // Every other OpenStudio type, by its IDD group: the catalog covers the SDK.
  { id: "more", label: () => t("browser.tab.more"), matches: () => true },
  { id: "outputs", label: () => t("workflow.outputs"), matches: () => false },
  { id: "settings", label: () => t("workflow.settings"), matches: () => false },
  { id: "run", label: () => t("workflow.run"), matches: () => false },
  { id: "results", label: () => t("workflow.results"), matches: () => false },
];
const LOAD_IDD_GROUPS = new Set(["OpenStudio Space Loads", "OpenStudio Space Load Definitions"]);
const GENERATED_OBJECT_TYPES = new Set(["Sizing:Zone", "Sizing:System", "Sizing:Plant"]);
// The HVAC diagrams are the way into loops and the equipment on them, so the
// HVAC group lists only what they do not draw (the server counts what they
// draw), plus its curves. Junctions and pipes are listed too, though drawn;
// nodes and the connections between them are plumbing and are not.
const HVAC_PLUMBING = /^(Node|Connection|PortList)$/;
const HVAC_CURVES = /^(Curve|Table):/;
const HVAC_ALWAYS_LISTED = /(Mixer|Splitter|Plenum)$|^Pipe:/;

// "More objects" subtabs: one per IDD group, labelled without the SDK prefix.
function iddGroupFamilies(categories) {
  const byGroup = new Map();
  for (const type of categories) {
    const group = state.catalog.objects[type].group;
    if (!byGroup.has(group)) byGroup.set(group, []);
    byGroup.get(group).push(type);
  }
  return [...byGroup].map(([group, kinds]) => [
    group, tCatalog(group.replace(/^OpenStudio /, ""), "sections"), kinds,
  ]).sort((a, b) => a[1].localeCompare(b[1]));
}

function isConstructionSetType(type) {
  return type.startsWith("DefaultConstruction")
    || type === "DefaultSurfaceConstructions"
    || type === "DefaultSubSurfaceConstructions";
}

function hvacFamilies(categories) {
  // Without the diagrams, nothing else reaches loops and their equipment.
  const drawn = state.hvacDiagramsAvailable ? browser.drawnCounts : {};
  const other = categories.filter((type) => browser.counts[type]
    && !HVAC_PLUMBING.test(type) && !HVAC_CURVES.test(type)
    && (HVAC_ALWAYS_LISTED.test(type) || (drawn[type] || 0) < browser.counts[type]));
  return [
    ["curves", t("browser.hvac_family.curves"), categories.filter((type) => HVAC_CURVES.test(type))],
    ["other", t("browser.hvac_family.other"), other],
  ].filter(([, , kinds]) => kinds.length);
}

// The icon the HVAC diagrams draw for this type, if it has one.
function typeIcon(type) {
  const source = state.hvacIcons?.[type];
  if (!source) return null;
  const icon = document.createElement("img");
  icon.className = "type-icon";
  icon.src = source;
  icon.alt = "";
  return icon;
}
const browser = { counts: {}, drawnCounts: {}, group: "building", type: null, handle: null, objectType: null, name: "", nextOffset: null, request: 0, view: "objects" };

// Back/forward navigation. Each browser history entry carries the app
// location it shows, so the Back button, the browser's own back and forward
// buttons and Alt+Left all return to where the user was. Only a change that
// follows a click is recorded: refreshes, saves and loads never add entries.
const NAV_INTENT_MS = 15000;
let navIntent = null;
let navRestoring = false;
let navDepth = history.state?.btapDepth || 0;
const navLabels = [];

function currentLocation() {
  const panel = inspectorOpen() ? "edit"
    : byId("library-dialog").open ? "library" : "model";
  return {
    sessionId: state.sessionId,
    view: browser.view,
    group: browser.group,
    type: browser.type,
    handle: browser.handle,
    objectType: browser.handle ? browser.objectType || browser.type : null,
    name: browser.name,
    panel,
  };
}

function sameLocation(a, b) {
  return ["sessionId", "view", "group", "type", "handle", "objectType", "panel"]
    .every((key) => a?.[key] === b?.[key]);
}

function locationLabel(location) {
  if (location.handle && location.objectType) {
    return `${typeLabel(location.objectType)}: ${location.name || location.handle}`;
  }
  if (location.view === "compliance") return t("compliance.title");
  return BROWSER_GROUPS.find((group) => group.id === location.group)?.label() || "";
}

function updateBackButton() {
  const back = byId("nav-back");
  back.disabled = navDepth < 1;
  const previous = navLabels[navDepth - 1];
  back.title = previous ? tf("nav.back_to", { place: previous }) : t("nav.back");
}

// Called wherever the visible location may have changed.
function locationChanged() {
  if (navRestoring || !state.sessionId) return;
  const location = currentLocation();
  let intent = navIntent && Date.now() - navIntent.time < NAV_INTENT_MS ? navIntent : null;
  if (intent && intent.before.sessionId !== location.sessionId) {
    // A different model: its locations are not the old one's.
    navDepth = 0;
    intent = null;
  }
  if (intent && !intent.pushed && !sameLocation(intent.before, location)) {
    intent.pushed = true;
    navDepth += 1;
    history.pushState({ btapLocation: location, btapDepth: navDepth }, "");
  } else {
    history.replaceState({ btapLocation: location, btapDepth: navDepth }, "");
  }
  navLabels.length = navDepth + 1;
  navLabels[navDepth] = locationLabel(location);
  updateBackButton();
}

document.addEventListener("click", (event) => {
  if (event.target.closest?.("#nav-back")) return;
  navIntent = { before: currentLocation(), time: Date.now(), pushed: false };
}, true);

window.addEventListener("popstate", async (event) => {
  const location = event.state?.btapLocation;
  if (!location || location.sessionId !== state.sessionId) return;
  navDepth = event.state.btapDepth || 0;
  navIntent = null;
  navRestoring = true;
  try {
    await restoreLocation(location);
  } catch (error) {
    toast(error.message);
  } finally {
    navRestoring = false;
    navIntent = null;
    updateBackButton();
  }
});

async function restoreLocation(location) {
  const { view, group, type, handle, objectType, name } = location;
  const inspect = async () => {
    if (handle) await openBrowserObject(objectType, handle, name, true);
  };
  if (view === "objects" && type) {
    await selectBrowserType(type);
    if (handle) await openBrowserObject(objectType, handle, name, objectType !== type);
  } else if (view === "building-tree") {
    Object.assign(browser, { group: "facility", type, handle, name });
    clearInspector();
    modelTree.setSelected(handle);
    showDetails("model");
    showWorkspace("building-tree");
    if (handle) modelViewer.highlight({ id: handle, type: objectType, handle });
    await inspect();
  } else if (view === "spaces" && objectType === "Space") {
    await openBrowserObject("Space", handle, name);
  } else if (view === "space-types") {
    await selectBrowserType("SpaceType");
    await inspect();
  } else if (view === "compliance") {
    showWorkspace("compliance");
  } else if (view === "hvac" && state.hvacDiagramsAvailable) {
    browser.group = "hvac";
    clearInspector();
    showWorkspace("hvac");
    renderBrowserTree();
    if (handle) await openHvacProperties({ type: objectType, name, handle }, null);
  } else {
    // A workflow page: reopen it the way its navigation button does.
    browser.group = group;
    document.querySelector(`.browser-group-toggle[data-group="${CSS.escape(group || "")}"]`)?.click();
    await inspect();
  }
  if (location.panel !== "edit" || handle) showDetails(location.panel);
}

// Alt+Left is the browser's own Back, which restores through popstate too.
byId("nav-back").addEventListener("click", () => {
  if (navDepth > 0) history.back();
});
let browserSearchTimer;

function browserGroupFor(type) {
  return BROWSER_GROUPS.find((group) => group.matches(type))?.id || "more";
}

function typeLabel(type) {
  return tCatalog(state.catalog?.objects[type]?.label || type, "labels");
}

const TOPOLOGY_REFERENCE_LISTS = new Set([
  "AirLoopOAEquipmentLists",
  "AirPrimaryLoops",
  "BranchLists",
  "ConnectionNames",
  "ConnectionObject",
  "ConnectorLists",
  "Node",
  "OutdoorAirMixers",
  "PlantLoops",
  "PortLists",
  "ZoneMixers",
]);

function isTopologyReference(field) {
  return field.type === "objectlist"
    && field.object_lists.some((list) => TOPOLOGY_REFERENCE_LISTS.has(list));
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
  const types = Object.keys(state.catalog?.objects || {}).filter(
    (type) => !GENERATED_OBJECT_TYPES.has(type),
  );
  for (const group of BROWSER_GROUPS) {
    const categories = types.filter((type) => browserGroupFor(type) === group.id);
    const selected = browser.group === group.id && browser.view !== "compliance";
    const button = navigationButton(group.label(), group.id, selected, () => {
      browser.group = group.id;
      if (group.id === "building") {
        showWorkspace("site");
        void siteWorkflow.load().catch((error) => toast(error.message));
        return;
      }
      if (group.id === "space_types") {
        browser.type = "SpaceType";
        browser.handle = null;
        clearInspector();
        showDetails("model");
        showWorkspace("space-types");
        void spaceTypesWorkflow.open();
        return;
      }
      if (group.id === "facility") {
        showWorkspace("building-tree");
        return;
      }
      if (group.id === "geometry") {
        browser.type = null;
        showWorkspace("geometry");
        return;
      }
      if (group.id === "zones" && state.hvacAuthoring) {
        browser.type = null;
        showWorkspace("thermal-zones");
        return;
      }
      if (group.id === "run") {
        showWorkspace("simulation-run");
        return;
      }
      if (group.id === "results") {
        browser.type = null;
        showWorkspace("results");
        return;
      }
      if (group.id === "outputs") {
        showWorkspace("outputs");
        void outputsWorkflow.refresh();
        return;
      }
      if (group.id === "settings") {
        showWorkspace("simulation-settings");
        void simulationSettingsWorkflow.open();
        return;
      }
      if (group.id === "hvac" && state.hvacDiagramsAvailable) {
        showWorkspace("hvac");
        return;
      }
      const families = group.id === "hvac" ? hvacFamilies(categories) : [];
      const listed = group.id === "hvac"
        ? (families.find(([key]) => key === "other") || families[0])?.[2] || [] : categories;
      const preferred = listed.find((type) => browser.counts[type]) || listed[0];
      void selectBrowserType(preferred || null);
    });
    button.className = "browser-group-toggle";
    button.dataset.group = group.id;
    tree.append(button);
    if (selected) {
      if (group.id === "settings") {
        subtabs.append(navigationButton(
          t("simulation_settings.title"),
          "simulation-settings",
          browser.view === "simulation-settings",
          () => {
            showWorkspace("simulation-settings");
            void simulationSettingsWorkflow.open();
          },
        ));
        continue;
      }
      // The Building tree replaces Facility's object-type tabs.
      if (group.id === "facility") continue;
      let activeTypes = categories;
      let typeTabs = subtabs;
      if (group.id === "geometry") {
        subtabs.append(navigationButton(
          t("geometry.overview"),
          "geometry-overview",
          browser.view === "geometry",
          () => {
            browser.type = null;
            showWorkspace("geometry");
          },
        ));
      }
      if (group.id === "zones" && state.hvacAuthoring) {
        subtabs.append(navigationButton(
          t("thermal_zones.compare"),
          "zone-comparison",
          browser.view === "thermal-zones",
          () => {
            browser.group = "zones";
            browser.type = null;
            showWorkspace("thermal-zones");
          },
        ));
      }
      if (group.id === "hvac") {
        if (state.hvacDiagramsAvailable || state.hvacAuthoring || state.plantConnection) {
          const label = t(state.hvacDiagramsAvailable ? "workflow.hvac_diagrams_and_operations" : "workflow.operations");
          subtabs.append(navigationButton(label, "operations", browser.view === "hvac",
            () => showWorkspace("hvac")));
        }
        activeTypes = [];
        for (const [key, label, kinds] of hvacFamilies(categories)) {
          const total = kinds.reduce((sum, type) => sum + (browser.counts[type] || 0), 0);
          const current = browser.view !== "hvac" && kinds.includes(browser.type);
          if (current) activeTypes = kinds;
          subtabs.append(navigationButton(`${label} (${total})`, `hvac-${key}`, current, () => {
            void selectBrowserType(kinds.find((type) => browser.counts[type]) || kinds[0]);
          }));
        }
        typeTabs = subtypes;
        subtypes.hidden = !activeTypes.length;
      }
      if (group.id === "more") {
        const families = iddGroupFamilies(categories);
        const activeKey = families.find(([, , kinds]) => kinds.includes(browser.type))?.[0];
        activeTypes = [];
        for (const [key, label, kinds] of families) {
          const total = kinds.reduce((sum, type) => sum + (browser.counts[type] || 0), 0);
          const current = key === activeKey;
          if (current) activeTypes = kinds;
          subtabs.append(navigationButton(`${label} (${total})`, `more-${key}`, current, () => {
            void selectBrowserType(kinds.find((type) => browser.counts[type]) || kinds[0]);
          }));
        }
        typeTabs = subtypes;
        subtypes.hidden = !activeTypes.length;
      }
      if (group.id === "constructions") {
        const families = [
          ["sets", t("workflow.construction_sets"), categories.filter(isConstructionSetType)],
          ["assemblies", t("workflow.construction_assemblies"), categories.filter((type) => type.startsWith("Construction"))],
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
        const tab = navigationButton(
          label,
          type,
          ["objects", "spaces"].includes(browser.view) && browser.type === type,
          () => { void selectBrowserType(type); });
        tab.className = "browser-type";
        tab.dataset.objectType = type;
        const icon = typeIcon(type);
        if (icon) tab.prepend(icon);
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
  // Moving to another part of the model closes the previous object's panel.
  button.addEventListener("click", (event) => {
    clearInspector();
    action(event);
  });
  return button;
}

function showWorkspace(view) {
  if (browser.view === "results" && view !== "results") resultsWorkflow.clear();
  if (browser.view === "geometry" && view !== "geometry") geometryWorkflow.clear();
  if (browser.view === "hvac" && view !== "hvac") hvacDiagrams.cancel();
  browser.view = view;
  byId("object-pane").hidden = ["compliance", "site", "simulation-run"].includes(view);
  byId("tools").hidden = view === "objects" || view === "space-types";
  byId("object-list-content").hidden = !["objects", "space-types", "spaces"].includes(view);
  const isSpaceTypes = view === "space-types";
  byId("object-pane-title").hidden = isSpaceTypes;
  byId("object-list-search").hidden = isSpaceTypes;
  byId("object-list-status").hidden = isSpaceTypes;
  document.querySelector(".object-table").hidden = isSpaceTypes;
  byId("object-list-more").hidden = isSpaceTypes || browser.nextOffset === null;
  byId("space-types-workflow").hidden = !isSpaceTypes;
  byId("site-card").hidden = view !== "site";
  byId("facility-card").hidden = view !== "building-tree";
  byId("geometry-workflow").hidden = view !== "geometry";
  byId("thermal-zones-card").hidden = view !== "thermal-zones";
  byId("simulation-settings-card").hidden = view !== "simulation-settings";
  byId("hvac-tools").hidden = view !== "hvac";
  byId("hvac-diagram-card").hidden = view !== "hvac" || !state.hvacDiagramsAvailable;
  byId("compliance-card").hidden = view !== "compliance" || !state.complianceAvailable;
  byId("outputs-card").hidden = view !== "outputs";
  byId("spaces-workflow").hidden = view !== "spaces";
  byId("simulation-run-card").hidden = view !== "simulation-run";
  byId("results-workflow").hidden = view !== "results";
  byId("compliance-tab").setAttribute("aria-current", String(view === "compliance"));
  renderBrowserTree();
  locationChanged();
  if (view === "results") void resultsWorkflow.refresh();
  if (view === "building-tree") {
    void modelTree.refresh();
    void modelViewer.refresh();
  }
  if (view === "geometry") void geometryWorkflow.refresh();
  if (view === "thermal-zones") void thermalZonesWorkflow.refresh();
  if (view === "spaces") void spacesWorkflow.refresh();
  if (view === "hvac" && state.hvacDiagramsAvailable) {
    void refreshHvacDiagrams();
  }
}

// "edit" is the object properties side panel, "library" the Object actions
// dialog; "model" means neither is open.
const dialogTriggers = new Map();

function activeTrigger() {
  const active = document.activeElement;
  return active && active !== document.body && !active.closest("dialog, #inspector-panel")
    ? active : null;
}

// Object properties slide in from the right as a side panel that narrows the
// centre, so the tree, list, 3D view, diagrams and Undo stay usable and a new
// selection updates it in place. Focus stays where the user was.
let inspectorHideTimer = null;

function inspectorOpen() {
  return byId("main-content").classList.contains("inspector-open");
}

function openInspector() {
  if (inspectorOpen()) return;
  const trigger = activeTrigger();
  if (trigger) dialogTriggers.set("inspector", trigger);
  clearTimeout(inspectorHideTimer);
  const panel = byId("inspector-panel");
  panel.hidden = false;
  void panel.offsetWidth; // Start the slide from the closed width.
  byId("main-content").classList.add("inspector-open");
}

function closeInspector({ restoreFocus = true } = {}) {
  if (!inspectorOpen()) return;
  const panel = byId("inspector-panel");
  const hadFocus = panel.contains(document.activeElement);
  byId("main-content").classList.remove("inspector-open");
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  inspectorHideTimer = setTimeout(() => {
    if (!inspectorOpen()) panel.hidden = true;
  }, reduced ? 0 : 220);
  const trigger = dialogTriggers.get("inspector");
  dialogTriggers.delete("inspector");
  if (restoreFocus) {
    const target = trigger?.isConnected ? trigger : document.querySelector(
      `[data-hvac-properties-handle="${CSS.escape(browser.handle || "")}"]`,
    );
    if (target) target.focus({ preventScroll: true });
    else if (hadFocus) byId("main-content").focus({ preventScroll: true });
  }
  locationChanged();
}

function showDetails(panel) {
  if (panel === "edit") openInspector();
  else closeInspector({ restoreFocus: false });
  const library = byId("library-dialog");
  if (panel === "library" && !library.open) {
    const trigger = activeTrigger();
    if (trigger) dialogTriggers.set("library-dialog", trigger);
    library.showModal();
  } else if (panel !== "library" && library.open) {
    dialogTriggers.delete("library-dialog");
    library.close();
  }
  if (panel === "library") void libraryWorkflow.open();
  locationChanged();
}

function resetBrowser() {
  modelTree.reset();
  modelViewer.clear();
  Object.assign(browser, { counts: {}, group: null, type: null, handle: null, objectType: null, name: "", nextOffset: null });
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
  browser.drawnCounts = result.hvac_drawn_counts || {};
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
    if (result.type_counts && (JSON.stringify(result.type_counts) !== JSON.stringify(browser.counts)
      || JSON.stringify(result.hvac_drawn_counts) !== JSON.stringify(browser.drawnCounts))) {
      browser.counts = result.type_counts;
      browser.drawnCounts = result.hvac_drawn_counts || {};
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
      const icon = typeIcon(item.type);
      if (icon) button.prepend(icon);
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
  browser.objectType = handle ? type : null;
  browser.name = name;
  if (type === "SpaceType") {
    clearInspector();
    showDetails("model");
    showWorkspace("space-types");
    await spaceTypesWorkflow.open();
    return;
  }
  if (browser.group === "facility") {
    clearInspector();
    modelTree.setSelected(handle);
    showDetails("model");
    showWorkspace("building-tree");
    if (handle) await openBrowserObject(type, handle, name, true);
    return;
  }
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
  const isGeometry = ["Surface", "SubSurface"].includes(type);
  const fields = schema.fields
    .filter((field) => (field.editable || (schema.read_only && field.type !== "handle")) && (!isGeometry || ["Name", "Construction Name"].includes(field.name)))
    .map((field) => field.id)
    .slice(0, 60);
  const facilityFields = facilityPropertyFieldIds(type, schema);
  const selectedFields = facilityFields || fields;
  const relationships = (state.relationshipCatalog?.relationships || [])
    .filter((item) => item.owner_type === type)
    .map((item) => item.id)
    .slice(0, 5);
  const section = {
    title: t("browser.properties"),
    object_type: type,
    fields: selectedFields,
  };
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
  if (type === "Space" && !preserveWorkspace) {
    browser.group = "spaces";
    browser.type = type;
    browser.handle = handle;
    browser.objectType = type;
    browser.name = name;
    showDetails("model");
    showWorkspace("spaces");
    await spacesWorkflow.open(handle);
    markCurrentObject();
    return;
  }
  if (!state.catalog?.objects[type]) return;
  if (browser.type !== type && !preserveWorkspace) {
    await selectBrowserType(type, handle, name);
    return;
  }
  browser.handle = handle;
  browser.objectType = type;
  const label = name
    || byId("object-list").querySelector(`.object-row[data-handle="${CSS.escape(handle)}"]`)?.textContent
    || handle;
  browser.name = label;
  showDetails("edit");
  markCurrentObject();
  inspectorRefresh = null;
  await renderSpec(inspectorSpec(type), false, { browse: true, title: byId("form-title") });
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

let propertyDialogSequence = 0;

function makePropertyDialog(label) {
  const index = ++propertyDialogSequence;
  const dialog = byId("hvac-properties-template").content.firstElementChild.cloneNode(true);
  const title = dialog.querySelector("h2");
  title.id = `property-dialog-title-${index}`;
  title.textContent = label;
  dialog.setAttribute("aria-labelledby", title.id);
  const close = dialog.querySelector("button");
  close.textContent = t("hvac.close_properties");
  close.onclick = () => dialog.close();
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  document.body.append(dialog);
  return {
    dialog, title, prefix: `property-${index}-`,
    canvas: dialog.querySelector(".form-canvas"),
    status: dialog.querySelector("[role='status']"),
  };
}

// A diagram component opens in the same properties panel as any other object.
// From inside a modal dialog (the reference picker) the panel would sit behind
// that dialog's backdrop, so there it opens as a modal pop-up instead.
async function openHvacProperties({ type, name, handle }, trigger, onName) {
  if (!state.sessionId || !state.catalog?.objects[type]) return;
  if (!trigger?.closest?.("dialog")) {
    if (trigger) dialogTriggers.set("inspector", trigger);
    Object.assign(browser, { handle, objectType: type, name });
    state.spec = null;
    state.browseMode = false;
    const title = byId("form-title");
    title.dataset.runtimeText = "true";
    title.textContent = `${typeLabel(type)}: ${name}`;
    byId("form-description").textContent = state.catalog.objects[type].description || "";
    showDetails("edit");
    const spec = inspectorSpec(type);
    delete spec.sections[0].relationships;
    const render = () => renderSpec(spec, false, {
      canvas: byId("form-canvas"),
      title,
      object: { handle, name: browser.name },
      onName: (label) => {
        if (browser.handle === handle) browser.name = label;
        onName?.(label);
      },
    });
    inspectorRefresh = { handle, render };
    await render();
    return;
  }
  const panel = makePropertyDialog(`${typeLabel(type)}: ${name}`);
  const { dialog } = panel;
  dialog.addEventListener("close", () => {
    const replacement = byId("hvac-diagram-content").querySelector(
      `[data-hvac-properties-handle="${CSS.escape(handle)}"]`,
    );
    (trigger.isConnected ? trigger : replacement)?.focus({ preventScroll: true });
  }, { once: true });
  dialog.showModal();
  const spec = inspectorSpec(type);
  delete spec.sections[0].relationships;
  await renderSpec(spec, false, { ...panel, object: { handle, name }, onName });
}

// The field label names the reference and the button shows just the selected
// object's name; its type and the available actions are in the description.
function setReferenceTrigger(button, option) {
  button.classList.add("reference-trigger");
  const selected = Boolean(option?.value);
  button.textContent = selected ? option.dataset.objectName || option.textContent : t("form.not_set");
  button.title = tf("reference.manage", {
    selection: selected ? option.textContent : t("form.not_set"),
  });
}

async function openReferenceDialog(field, input, trigger) {
  const { dialog, canvas, status } = makePropertyDialog(field.name);
  const picker = input.cloneNode(true);
  picker.removeAttribute("id");
  picker.setAttribute("aria-label", field.name);
  picker.hidden = false;
  picker.value = input.value;
  const help = document.createElement("p");
  help.textContent = t("reference.assignment_help");
  const selection = document.createElement("p");
  selection.className = "reference-selection";
  canvas.append(help, picker, selection);
  const buttons = document.createElement("div");
  buttons.className = "button-row";
  canvas.append(buttons);
  const button = (key, action, container = buttons) => {
    const node = document.createElement("button");
    node.type = "button";
    node.className = "secondary";
    node.textContent = t(key);
    node.addEventListener("click", action);
    container.append(node);
    return node;
  };
  const detail = document.createElement("p");
  canvas.append(detail);
  const review = document.createElement("div");
  canvas.append(review);
  let actions;
  const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body) });
  const endpoint = `/api/models/${state.sessionId}/objects/actions`;
  const selected = () => picker.selectedOptions[0];
  const use = button("reference.use_selection", () => {
    input.value = picker.value;
    input.dispatchEvent(new Event("change"));
    dialog.close();
  });
  const inspect = button("reference.inspect", () => {
    const option = selected();
    const { objectType: type, objectName: name } = option.dataset;
    void openHvacProperties({ type, name, handle: option.value }, inspect, (label) => {
      for (const select of [input, picker]) {
        const match = [...select.options].find((item) => item.value === option.value);
        if (!match) continue;
        match.dataset.objectName = label;
        match.textContent = `${type}: ${label}`;
      }
      if (input.value === option.value) setReferenceTrigger(trigger, [...input.options].find((item) => item.value === option.value));
    });
  });
  const addOption = ({ handle, type, name }) => {
    for (const select of [input, picker]) {
      const option = new Option(`${type}: ${name}`, handle);
      option.dataset.objectType = type;
      option.dataset.objectName = name;
      select.add(option);
    }
    picker.value = handle;
  };
  const run = async (control, action) => {
    control.disabled = true;
    status.textContent = "";
    try { await action(); } catch (error) { status.textContent = error.message; }
    finally { control.disabled = false; }
  };
  const history = (result) => {
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
  };
  const preview = (action, control) => run(control, async () => {
    const handle = picker.value;
    const payload = { action, handles: [handle] };
    const result = await post(`${endpoint}/preview`, payload);
    if (!dialog.open || picker.value !== handle) return;
    review.replaceChildren();
    const affected = action === "duplicate" ? result.created : result.removed;
    const summary = document.createElement("p");
    summary.tabIndex = -1;
    summary.textContent = tf(action === "duplicate" ? "reference.copy_review" : "reference.delete_review",
      { count: affected.length });
    const list = document.createElement("ul");
    list.className = "object-review-list";
    for (const item of affected) {
      const entry = document.createElement("li");
      entry.textContent = `${item.type}: ${item.name}`;
      list.append(entry);
    }
    review.append(summary, list);
    if (action === "duplicate" && result.detached_fields?.length) {
      const detached = document.createElement("p");
      detached.textContent = tf("reference.detached", { fields: result.detached_fields.join(", ") });
      review.append(detached);
    }
    const reviewButtons = document.createElement("div");
    reviewButtons.className = "button-row";
    review.append(reviewButtons);
    const confirm = button("reference.confirm", () => run(confirm, async () => {
      const change = await post(endpoint, {
        ...payload, expected_revision: result.revision,
        ...(action === "duplicate"
          ? { expected_created: affected.map(({ type, name }) => ({ type, name })) }
          : { expected_removed_handles: result.removed_handles }),
      });
      history(change);
      if (action === "duplicate") {
        addOption(change.created[0]);
      } else {
        for (const select of [input, picker]) {
          const wasSelected = select.value === handle;
          [...select.options].find((option) => option.value === handle)?.remove();
          if (wasSelected) select.value = "";
        }
      }
      refresh();
      picker.focus();
    }), reviewButtons);
    button("reference.cancel", () => { review.replaceChildren(); control.focus(); }, reviewButtons);
    summary.focus();
  });
  const copy = button("reference.copy", () => { void preview("duplicate", copy); });
  const remove = button("reference.delete", () => { void preview("delete", remove); });

  const compatible = (schema, objectLists) => objectLists.includes("AllObjects")
    || schema.reference_lists.some((list) => objectLists.includes(list));
  const createTypes = () => (actions?.create_types || []).filter((type) => (
    state.catalog.objects[type] && compatible(state.catalog.objects[type], field.object_lists)
  ));
  const requiredInput = async (item) => {
    let control;
    if (item.type === "objectlist") {
      const types = Object.entries(state.catalog.objects)
        .filter(([, schema]) => compatible(schema, item.object_lists))
        .map(([type]) => type);
      const pages = await Promise.all(types.map((type) => api(
        `/api/models/${state.sessionId}/objects?${new URLSearchParams({ type, limit: "500" })}`,
      )));
      control = makeSelect([
        { value: "", label: t("form.not_set") },
        ...pages.flatMap((page) => page.items).map((candidate) => ({
          value: candidate.handle, label: `${candidate.type}: ${candidate.name}`,
        })),
      ]);
    } else if (item.type === "choice" && item.choices.length) {
      control = makeSelect(item.choices.map((choice) => ({ value: choice.value, label: choice.label })),
        item.default ?? item.choices[0].value);
    } else {
      control = document.createElement("input");
      if (["integer", "real"].includes(item.type)) {
        control.type = "number";
        control.step = item.type === "integer" ? "1" : "any";
        if (item.minimum !== null) control.min = item.minimum;
        if (item.maximum !== null) control.max = item.maximum;
      }
      if (item.default !== null && item.default !== undefined) control.value = item.default;
    }
    control.name = item.id;
    control.required = true;
    return control;
  };
  const create = button("reference.new_object", () => {
    const options = createTypes();
    const form = document.createElement("form");
    const typeLabelNode = document.createElement("label");
    typeLabelNode.textContent = t("reference.object_type");
    const types = makeSelect(options.map((type) => ({ value: type, label: typeLabel(type) })), options[0]);
    typeLabelNode.append(types);
    form.append(typeLabelNode);
    const fields = document.createElement("div");
    form.append(fields);
    let renderRequest = 0;
    const renderFields = async () => {
      const request = ++renderRequest;
      const rows = [];
      for (const item of state.catalog.objects[types.value].fields.filter(
        (entry) => entry.editable && entry.required,
      )) {
        const label = document.createElement("label");
        label.textContent = item.name;
        label.append(await requiredInput(item));
        rows.push(label);
      }
      if (request === renderRequest) fields.replaceChildren(...rows);
    };
    types.addEventListener("change", () => { void renderFields().catch((error) => { status.textContent = error.message; }); });
    void renderFields().catch((error) => { status.textContent = error.message; });
    const submit = document.createElement("button");
    submit.textContent = t("reference.create");
    form.append(submit);
    button("reference.cancel", () => { review.replaceChildren(); create.focus(); }, form);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      void run(submit, async () => {
        const object_type = types.value;
        const values = Object.fromEntries(
          [...new FormData(form)].filter(([, value]) => value !== ""),
        );
        const result = await post(`/api/models/${state.sessionId}/commands`, {
          type: "add_object", object_type, values,
        });
        history(result);
        const object = await api(`/api/models/${state.sessionId}/objects/${encodeURIComponent(result.value)}`);
        addOption({ handle: result.value, type: object_type, name: object.name });
        refresh();
        picker.focus();
      });
    });
    review.replaceChildren(form);
    types.focus();
  });
  function refresh() {
    review.replaceChildren();
    const type = selected()?.dataset.objectType;
    inspect.hidden = !state.catalog.objects[type];
    copy.hidden = !actions?.duplicate_types.includes(type);
    remove.hidden = !actions?.delete_types.includes(type);
    create.hidden = createTypes().length === 0;
    use.disabled = !picker.value && field.required;
    selection.textContent = picker.value ? selected()?.textContent || "" : "";
    detail.textContent = type && !state.catalog.objects[type] ? t("reference.unsupported") : "";
  }
  picker.addEventListener("change", refresh);
  dialog.addEventListener("close", () => trigger.focus({ preventScroll: true }), { once: true });
  refresh();
  dialog.showModal();
  picker.focus();
  try {
    actions = await api("/api/ui/object-actions");
    if (dialog.open) refresh();
  } catch (error) {
    if (dialog.open) status.textContent = error.message;
  }
}

// A diagram component's panel is not a browse spec, so Undo and Redo
// re-render it through this instead.
let inspectorRefresh = null;

async function refreshInspector() {
  if (state.spec) {
    await renderSpec(state.spec, true);
  } else if (inspectorRefresh && inspectorOpen() && browser.handle === inspectorRefresh.handle) {
    await inspectorRefresh.render();
  }
}

function clearInspector() {
  inspectorRefresh = null;
  closeInspector({ restoreFocus: false });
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
  const fixedObject = options.object;
  const canvas = options.canvas ?? byId("form-canvas");
  const browse = Boolean(fixedObject) || (options.browse ?? Boolean(
    preserveSelections && spec === state.spec && state.browseMode
  ));
  canvas.classList.toggle("browse-mode", browse);
  if (!fixedObject) {
    state.browseMode = browse;
    state.spec = spec;
    byId("form-title").dataset.runtimeText = "true";
    if (!(browse && preserveSelections)) byId("form-title").textContent = spec.title;
    byId("form-description").textContent = spec.description || "";
  }
  const report = (message) => {
    if (options.status) {
      if (canvas.closest("dialog")?.open) options.status.textContent = message;
    } else {
      toast(message);
    }
  };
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
    // A read-only type (EMS, plugins, co-simulation) shows its values in a
    // disabled fieldset: its fields hold programs EnergyPlus would run.
    const fields = document.createElement(schema.read_only ? "fieldset" : "div");
    fields.className = "fields";
    if (schema.read_only) {
      fields.disabled = true;
      const note = document.createElement("p");
      note.className = "read-only-note";
      note.textContent = t(`form.read_only_${schema.read_only}`);
      card.append(note);
    }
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
      if (!field || !(field.editable || (schema.read_only && field.type !== "handle"))) continue;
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
      input.id = `${options.prefix || ""}field-${sectionIndex}-${field.id}`;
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
        if (fixedObject) {
          input.hidden = true;
          linkedAction.id = `${input.id}-reference`;
          fieldLabel.htmlFor = linkedAction.id;
        }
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
      const baseNote = isTopologyReference(field)
        ? t("hvac.topology_managed_by_diagram")
        : field.note || (field.required ? t("form.required") : "");
      note.textContent = baseNote;
      wrapper.append(note);
      fields.append(wrapper);
      fieldNodes.push({ field, input, linkedAction, modeInput, note, baseNote });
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
    save.hidden = fieldNodes.length === 0 || Boolean(schema.read_only);
    card.append(save);
    const updateLinkedAction = ({ field, input, linkedAction }) => {
      if (!linkedAction) return;
      const option = input.selectedOptions[0];
      input.title = input.value ? option?.textContent || "" : "";
      if (isTopologyReference(field)) {
        linkedAction.disabled = true;
        linkedAction.classList.add("topology-reference");
        setReferenceTrigger(linkedAction, option);
        const explanation = t("hvac.topology_managed_by_diagram");
        linkedAction.title = explanation;
        linkedAction.setAttribute("aria-description", explanation);
        return;
      }
      if (fixedObject) {
        linkedAction.disabled = input.disabled;
        setReferenceTrigger(linkedAction, option);
        return;
      }
      linkedAction.disabled = input.disabled || !input.value || !option?.dataset.objectType;
      linkedAction.textContent = option?.dataset.objectType
        ? `Open linked ${state.catalog.objects[option.dataset.objectType]?.label || option.dataset.objectType}`
        : "No linked object";
    };
    const openLinkedObject = async (targetHandle, targetType, scroll = true, targetName = "") => {
      if (fixedObject) return;
      const targetCard = [...canvas.querySelectorAll(".section-card")]
        .find((candidate) => candidate !== card && candidate.dataset.objectType === targetType);
      if (!targetCard) {
        if (browse) {
          // The inspector shows one object; follow the link only on request.
          if (scroll) await openBrowserObject(targetType, targetHandle, targetName);
          return;
        }
        const label = state.catalog.objects[targetType]?.label || targetType;
        toast(tf("message.form_missing", { label }));
        return;
      }
      await targetCard.openObject(targetHandle, false);
      if (scroll) targetCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
    };
    // A blank reference that OpenStudio fills by inheritance (a Surface's
    // construction from a default construction set): say what applies and
    // link each step of where it comes from.
    const renderInherited = ({ note, baseNote }, info) => {
      note.replaceChildren();
      note.classList.toggle("inherited-note", Boolean(info));
      note.classList.toggle("inherited-missing", Boolean(info && !info.construction));
      if (!info) {
        note.textContent = baseNote;
        return;
      }
      if (!info.construction) {
        note.textContent = t("form.inherited_missing");
        return;
      }
      const link = (target) => {
        const node = document.createElement("button");
        node.type = "button";
        node.className = "link-action inherited-link";
        node.textContent = `${typeLabel(target.type)}: ${target.name || target.handle}`;
        node.disabled = Boolean(fixedObject);
        node.addEventListener("click", () => openLinkedObject(target.handle, target.type, true, target.name || ""));
        return node;
      };
      const source = info.source;
      if (!source) {
        note.append(t("form.inherited_unknown"), " ", link(info.construction));
        return;
      }
      const lead = source.level === "adjacent" ? "form.inherited_adjacent"
        : source.level === "building_space_type" ? "form.inherited_building_space_type"
          : "form.inherited_from";
      note.append(t(lead), " ", link(source.owner));
      if (source.construction_set) note.append(" → ", link(source.construction_set));
      note.append(" → ", link(info.construction));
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
        if (fixedObject) {
          void openReferenceDialog(fieldNode.field, input, linkedAction);
          return;
        }
        const option = input.selectedOptions[0];
        if (input.value && option?.dataset.objectType) {
          void openLinkedObject(input.value, option.dataset.objectType, true, option.dataset.objectName || "");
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
        if (objectPicker.value !== selectedHandle || (fixedObject && !card.isConnected)) return;
        if (options.title && card.isConnected) {
          options.title.textContent = `${typeLabel(section.object_type)}: ${object.name}`;
          options.onName?.(object.name);
        }
        for (const fieldNode of fieldNodes) {
          const { field, input, linkedAction, modeInput } = fieldNode;
          if (isTopologyReference(field)) {
            input.disabled = true;
            input.dataset.dirty = "false";
          }
          const value = object.values[field.id] ?? "";
          const fieldMetadata = object.field_metadata?.[field.id];
          if (fieldMetadata && input.type === "number") {
            if (fieldMetadata.minimum === null) input.removeAttribute("min");
            else if (fieldMetadata.minimum !== undefined) input.min = fieldMetadata.minimum;
            if (fieldMetadata.maximum === null) input.removeAttribute("max");
            else if (fieldMetadata.maximum !== undefined) input.max = fieldMetadata.maximum;
          }
          if (field.type === "objectlist") {
            const inherited = object.inherited?.[field.id];
            const blankLabel = !inherited ? t("form.not_set")
              : inherited.construction ? tf("form.default_named", { name: inherited.construction.name })
                : t("form.default_none");
            const opts = [{ value: "", label: blankLabel }, ...(object.reference_options[field.id] || []).map((candidate) => ({
              value: candidate.handle,
              label: `${candidate.type}: ${candidate.name}`,
              objectType: candidate.type,
              objectName: candidate.name,
            }))];
            input.replaceChildren();
            opts.forEach((opt) => {
              const node = document.createElement("option");
              node.value = opt.value;
              node.textContent = opt.label;
              if (opt.objectType) node.dataset.objectType = opt.objectType;
              if (opt.objectName) node.dataset.objectName = opt.objectName;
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
          if (isTopologyReference(field)) input.disabled = true;
          updateLinkedAction(fieldNode);
          if (linkedAction && input.value && !object.reference_links[field.id]) {
            linkedAction.textContent = t("form.linked_unavailable");
          }
          if (field.type === "objectlist") renderInherited(fieldNode, object.inherited?.[field.id]);
        }
        renderLayers(layerEditor, schema, object);
        loadWorkflow.renderDefinition(card.dataset.objectType, card, fieldNodes);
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
        if (!fixedObject || card.isConnected) report(error.message);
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
      const sessionId = state.sessionId;
      if (fixedObject) save.disabled = true;
      try {
        for (const { field, input, modeInput } of fieldNodes) {
          if (input.dataset.dirty !== "true") continue;
          const raw = modeInput && modeInput.value !== "value"
            ? modeInput.value
            : input.value;
          const result = await api(`/api/models/${sessionId}/commands`, {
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
        if (fixedObject) {
          if (card.isConnected) {
            report(t("message.changes_saved"));
            await loadObject(false);
          }
        } else {
          report(t("message.changes_saved"));
          objectPicker.dispatchEvent(new Event("change"));
        }
        if (browse && !fixedObject) {
          void loadObjectList(true);
          if (browser.view === "building-tree") await Promise.all([modelTree.refresh(), modelViewer.refresh()]);
          if (browser.view === "geometry") await geometryWorkflow.refresh();
        }
      } catch (error) {
        if (!fixedObject || card.isConnected) {
          report(tf("message.save_stopped", { error: error.message }));
        }
        if (fixedObject) save.disabled = false;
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
    if (fixedObject) {
      objectPicker.add(new Option(fixedObject.name, fixedObject.handle));
      await card.openObject(fixedObject.handle, false);
    }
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
  if (!fields.length || !["OS:Construction", "OS:Construction:InternalSource"].includes(schema.idd_name)) return;
  renderConstructionLayers(container, schema, object);
}


function renderConstructionLayers(container, schema, object) {
  constructionWorkflow.renderLayers(container, schema, object);
}

function renderScheduleRuleset(container, object) {
  scheduleWorkflow.renderRuleset(container, object);
}

function renderScheduleDay(container, schema, object) {
  scheduleWorkflow.renderDay(container, schema, object);
}

// Air-loop zone branches are edited from the diagram: the trailing "+" branch
// adds (or moves) one zone, and a zone's "×" removes it. Both preview the
// SDK's effects and apply as one undoable change.
function airZoneDialog(loop, title, trigger, focusSelector) {
  const panel = makePropertyDialog(title);
  panel.dialog.addEventListener("close", () => {
    const replacement = byId("hvac-diagram-content").querySelector(focusSelector);
    (trigger?.isConnected ? trigger : replacement)?.focus({ preventScroll: true });
  }, { once: true });
  panel.dialog.showModal();
  return panel;
}

async function previewAirZoneChange(loop, change, { dialog, canvas, status }) {
  canvas.querySelector(".air-zone-batch-review")?.remove();
  status.textContent = "";
  const review = document.createElement("section");
  review.className = "air-zone-batch-review";
  canvas.append(review);
  let preview;
  try {
    preview = await api(`/api/models/${state.sessionId}/hvac/air-zones/preview`, {
      method: "POST",
      body: JSON.stringify({ air_loop_handle: loop.handle, changes: [change] }),
    });
  } catch (error) {
    review.remove();
    status.textContent = error.message;
    return;
  }
  if (!dialog.open) return;
  const summary = document.createElement("p");
  summary.tabIndex = -1;
  summary.textContent = t("air_zone.preview_effects");
  const list = document.createElement("ul");
  const outcome = preview.changes?.[0];
  let terminal = null;
  if (outcome?.action === "connect") {
    terminal = document.createElement("p");
    terminal.className = outcome.terminal ? "air-zone-terminal" : "air-zone-terminal warning";
    terminal.textContent = outcome.terminal
      ? tf("air_zone.result_terminal", { type: airTerminalLabel(outcome.terminal.type), name: outcome.terminal.name })
      : t("air_zone.result_no_terminal");
  }
  for (const item of preview.added_objects) {
    const row = document.createElement("li");
    row.textContent = tf("air_zone.added_object", item);
    list.append(row);
  }
  for (const item of preview.removed_objects) {
    const row = document.createElement("li");
    row.textContent = tf("air_zone.removed_object", item);
    list.append(row);
  }
  if (!list.children.length) summary.textContent = t("air_zone.preview_no_effects");
  const confirm = document.createElement("button");
  confirm.type = "button";
  confirm.textContent = t("air_zone.confirm");
  review.append(summary, ...(terminal ? [terminal] : []), list);
  if (preview.removed_objects.length) {
    const label = document.createElement("label");
    label.className = "check-label";
    const check = document.createElement("input");
    check.type = "checkbox";
    const text = document.createElement("span");
    text.textContent = t("review.removal_air");
    label.append(check, text);
    review.append(label);
    confirm.disabled = true;
    check.addEventListener("change", () => { confirm.disabled = !check.checked; });
  }
  review.append(confirm);
  summary.focus();
  confirm.addEventListener("click", async () => {
    confirm.disabled = true;
    status.textContent = "";
    try {
      const result = await api(`/api/models/${state.sessionId}/hvac/air-zones`, {
        method: "POST",
        body: JSON.stringify({
          air_loop_handle: loop.handle,
          changes: [change],
          expected_removed_handles: preview.removed_objects.map((item) => item.handle),
          expected_zone_assignments: preview.expected_zone_assignments,
        }),
      });
      byId("undo").disabled = !result.can_undo;
      byId("redo").disabled = !result.can_redo;
      dialog.close();
      await refreshHvacTopologyOptions();
      await refreshHvacDiagrams();
      toast(t("message.air_zone_updated"));
    } catch (error) {
      status.textContent = error.message;
      confirm.disabled = false;
    }
  });
}

// Terminals the adapter can create without a coil; it validates the same list.
const NEW_AIR_TERMINAL_TYPES = ["AirTerminal:SingleDuct:ConstantVolume:NoReheat"];

function airTerminalLabel(type) {
  return state.translations[`air_terminal.${type}`] || typeLabel(type);
}

async function openAddAirLoopZone(loop, trigger) {
  const panel = airZoneDialog(
    loop,
    tf("air_zone.add_title", { loop: loop.name || loop.label }),
    trigger,
    `[data-loop-handle="${CSS.escape(loop.handle)}"] [data-add-zone-branch]`,
  );
  const { dialog, canvas, status } = panel;
  let zones;
  let terminals;
  let loopTerminalTypes;
  try {
    const [zoneResult, terminalResult, loopResult] = await Promise.all([
      api(`/api/models/${state.sessionId}/hvac/zones/all`),
      api(`/api/models/${state.sessionId}/hvac/air-terminals`),
      api(`/api/models/${state.sessionId}/hvac/air-loops`),
    ]);
    zones = zoneResult.items.filter((zone) => zone.air_loop?.handle !== loop.handle);
    terminals = terminalResult.items;
    loopTerminalTypes = loopResult.items
      .find((item) => item.handle === loop.handle)?.terminal_types || [];
  } catch (error) {
    status.textContent = error.message;
    return;
  }
  if (!dialog.open) return;
  if (!zones.length) {
    const empty = document.createElement("p");
    empty.textContent = t("air_zone.none_available");
    canvas.append(empty);
    return;
  }
  const zoneLabel = document.createElement("label");
  zoneLabel.className = "air-zone-field";
  zoneLabel.textContent = t("air_zone.zone");
  const zoneSelect = document.createElement("select");
  zoneSelect.append(new Option(t("air_zone.choose_zone"), ""));
  for (const zone of zones) {
    zoneSelect.append(new Option(
      zone.air_loop ? tf("air_zone.zone_moves_from", { zone: zone.name, loop: zone.air_loop.name }) : zone.name,
      zone.handle,
    ));
  }
  zoneLabel.append(zoneSelect);
  const terminalLabel = document.createElement("label");
  terminalLabel.className = "air-zone-field";
  terminalLabel.textContent = t("air_zone.terminal_choice");
  // OpenStudio copies a terminal only from a zone already on the loop. An
  // empty loop would otherwise give the zone no terminal, so make it a choice.
  const terminalSelect = document.createElement("select");
  if (loopTerminalTypes.length) {
    terminalSelect.append(new Option(tf("air_zone.terminal_copy", {
      type: loopTerminalTypes.map(airTerminalLabel).join(", "),
    }), "copy"));
  }
  for (const type of NEW_AIR_TERMINAL_TYPES) {
    terminalSelect.append(new Option(tf("air_zone.terminal_new", { type: airTerminalLabel(type) }), `new:${type}`));
  }
  for (const item of terminals) {
    terminalSelect.append(new Option(
      tf("air_zone.terminal_existing", { type: airTerminalLabel(item.type), name: item.name }),
      `existing:${item.handle}`,
    ));
  }
  if (!loopTerminalTypes.length) terminalSelect.append(new Option(t("air_zone.terminal_none"), "none"));
  terminalLabel.append(terminalSelect);
  const moveNote = document.createElement("p");
  moveNote.className = "small";
  moveNote.hidden = true;
  const previewButton = document.createElement("button");
  previewButton.type = "button";
  previewButton.className = "secondary";
  previewButton.textContent = t("air_zone.preview");
  previewButton.disabled = true;
  canvas.append(zoneLabel, terminalLabel, moveNote, previewButton);

  const invalidate = () => {
    canvas.querySelector(".air-zone-batch-review")?.remove();
    const zone = zones.find((item) => item.handle === zoneSelect.value);
    moveNote.hidden = !zone?.air_loop;
    if (zone?.air_loop) moveNote.textContent = tf("air_zone.move_note", { loop: zone.air_loop.name });
    previewButton.disabled = !zone;
  };
  zoneSelect.addEventListener("change", invalidate);
  terminalSelect.addEventListener("change", invalidate);
  previewButton.addEventListener("click", async () => {
    const zone = zones.find((item) => item.handle === zoneSelect.value);
    if (!zone) return;
    const change = {
      action: "connect",
      zone_handle: zone.handle,
      replace_existing: Boolean(zone.air_loop),
    };
    const [kind, ...rest] = terminalSelect.value.split(":");
    if (kind === "new") change.new_terminal_type = rest.join(":");
    if (kind === "existing") change.terminal_handle = rest.join(":");
    previewButton.disabled = true;
    await previewAirZoneChange(loop, change, panel);
    if (dialog.open) previewButton.disabled = false;
  });
  zoneSelect.focus();
}

async function openRemoveAirLoopZone(loop, zone, trigger) {
  const panel = airZoneDialog(
    loop,
    tf("air_zone.remove_title", { zone: zone.name }),
    trigger,
    `[data-loop-handle="${CSS.escape(loop.handle)}"] [data-add-zone-branch]`,
  );
  const help = document.createElement("p");
  help.textContent = tf("air_zone.remove_help", { zone: zone.name, loop: loop.name || loop.label });
  panel.canvas.append(help);
  await previewAirZoneChange(loop, { action: "disconnect", zone_handle: zone.handle }, panel);
}

function bindZoneEquipmentDialog(zone, trigger, dialog) {
  dialog.addEventListener("close", () => {
    const selector = `[data-zone-equipment-add="${CSS.escape(zone.handle)}"]`;
    const replacement = byId("hvac-diagram-content").querySelector(selector);
    (trigger?.isConnected ? trigger : replacement)?.focus({ preventScroll: true });
  }, { once: true });
  dialog.showModal();
}

async function openZoneEquipmentDialog(zone, trigger) {
  const { dialog, canvas, status } = makePropertyDialog(
    tf("zone_equipment.add_title", { zone: zone.name }),
  );
  bindZoneEquipmentDialog(zone, trigger, dialog);
  const help = document.createElement("p");
  help.textContent = t("zone_equipment.add_help");
  const equipmentLabel = document.createElement("label");
  equipmentLabel.className = "air-zone-field";
  equipmentLabel.textContent = t("zone_equipment.select");
  const equipmentSelect = document.createElement("select");
  equipmentSelect.setAttribute("aria-label", t("zone_equipment.select"));
  equipmentSelect.append(new Option(t("zone_equipment.choose"), ""));
  const newGroup = document.createElement("optgroup");
  newGroup.label = t("zone_equipment.new");
  newGroup.append(
    new Option(t("zone_equipment.electric_baseboard"), "new:electric_baseboard"),
    new Option(t("zone_equipment.hot_water_baseboard"), "new:hot_water_baseboard"),
  );
  equipmentSelect.append(newGroup);
  let options;
  try {
    options = await api(
      `/api/models/${state.sessionId}/hvac/zone-equipment/options?zone_handle=${encodeURIComponent(zone.handle)}`,
    );
  } catch (error) {
    status.textContent = error.message;
    return;
  }
  if (!dialog.open) return;
  const available = options.available || [];
  if (available.length) {
    const existingGroup = document.createElement("optgroup");
    existingGroup.label = t("zone_equipment.existing");
    for (const item of available) {
      const loop = item.plant_loop
        ? tf("zone_equipment.on_plant_loop", { loop: item.plant_loop.name })
        : "";
      existingGroup.append(new Option(
        `${item.type}: ${item.name}${loop ? ` · ${loop}` : ""}`,
        `existing:${item.handle}`,
      ));
    }
    equipmentSelect.append(existingGroup);
  }
  equipmentLabel.append(equipmentSelect);
  const plantLabel = document.createElement("label");
  plantLabel.className = "air-zone-field";
  plantLabel.textContent = t("zone_equipment.plant_loop");
  const plantSelect = document.createElement("select");
  plantSelect.setAttribute("aria-label", t("zone_equipment.plant_loop"));
  plantSelect.append(new Option(t("plant.choose_loop"), ""));
  for (const loop of options.plant_loops || []) {
    plantSelect.append(new Option(loop.name, loop.handle));
  }
  plantLabel.append(plantSelect);
  plantLabel.hidden = true;
  const previewButton = document.createElement("button");
  previewButton.type = "button";
  previewButton.className = "secondary";
  previewButton.textContent = t("zone_equipment.preview");
  previewButton.disabled = true;
  const review = document.createElement("section");
  review.className = "air-zone-batch-review";
  review.hidden = true;
  canvas.append(help, equipmentLabel, plantLabel, previewButton, review);

  function selectedPayload() {
    const value = equipmentSelect.value;
    if (value.startsWith("existing:")) {
      return { equipment_handle: value.slice("existing:".length) };
    }
    if (value.startsWith("new:")) {
      return { equipment_type: value.slice("new:".length) };
    }
    return {};
  }

  function updateForm() {
    review.replaceChildren();
    review.hidden = true;
    const payload = selectedPayload();
    const needsPlant = payload.equipment_type === "hot_water_baseboard";
    plantLabel.hidden = !needsPlant;
    previewButton.disabled = !equipmentSelect.value || (needsPlant && !plantSelect.value);
  }
  equipmentSelect.addEventListener("change", updateForm);
  plantSelect.addEventListener("change", updateForm);
  previewButton.addEventListener("click", async () => {
    const payload = {
      action: "add",
      zone_handle: zone.handle,
      ...selectedPayload(),
    };
    if (payload.equipment_type === "hot_water_baseboard") {
      payload.plant_loop_handle = plantSelect.value;
    }
    previewButton.disabled = true;
    status.textContent = "";
    review.replaceChildren();
    try {
      const result = await api(
        `/api/models/${state.sessionId}/hvac/zone-equipment/preview`,
        { method: "POST", body: JSON.stringify(payload) },
      );
      if (!dialog.open) return;
      renderZoneEquipmentReview(review, result, payload, zone);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      if (dialog.open) updatePreviewState();
    }
  });
  function updatePreviewState() {
    previewButton.disabled = !equipmentSelect.value
      || (selectedPayload().equipment_type === "hot_water_baseboard" && !plantSelect.value);
  }
}

async function openZoneEquipmentRemoval(zone, equipment, trigger) {
  const { dialog, canvas, status } = makePropertyDialog(
    tf("zone_equipment.remove_title", { equipment: equipment.name }),
  );
  bindZoneEquipmentDialog(zone, trigger, dialog);
  const help = document.createElement("p");
  help.textContent = t("zone_equipment.remove_help");
  canvas.append(help);
  status.textContent = "";
  try {
    const result = await api(
      `/api/models/${state.sessionId}/hvac/zone-equipment/preview`,
      {
        method: "POST",
        body: JSON.stringify({
          action: "remove",
          zone_handle: zone.handle,
          equipment_handle: equipment.handle,
        }),
      },
    );
    if (dialog.open) {
      renderZoneEquipmentReview(
        canvas,
        result,
        { action: "remove", zone_handle: zone.handle, equipment_handle: equipment.handle },
        zone,
      );
    }
  } catch (error) {
    status.textContent = error.message;
  }
}

function renderZoneEquipmentReview(container, preview, payload, zone) {
  const review = container.classList.contains("air-zone-batch-review")
    ? container
    : document.createElement("section");
  review.className = "air-zone-batch-review";
  review.replaceChildren();
  review.hidden = false;
  const summary = document.createElement("p");
  summary.tabIndex = -1;
  const component = preview.equipment;
  summary.textContent = payload.action === "remove"
    ? tf("zone_equipment.remove_summary", {
      equipment: component.name,
      zone: zone.name,
    })
    : tf("zone_equipment.add_summary", {
      equipment: component.name,
      zone: zone.name,
    });
  const list = document.createElement("ul");
  for (const item of preview.added_objects || []) {
    const row = document.createElement("li");
    row.textContent = tf("air_zone.added_object", item);
    list.append(row);
  }
  if (preview.plant_loop) {
    const row = document.createElement("li");
    row.textContent = tf("zone_equipment.plant_connection", {
      loop: preview.plant_loop.name,
    });
    list.append(row);
  }
  if (payload.action === "remove" && preview.plant_loop) {
    const row = document.createElement("li");
    row.textContent = tf("zone_equipment.keeps_plant_connection", {
      loop: preview.plant_loop.name,
    });
    list.append(row);
  }
  const confirm = document.createElement("button");
  confirm.type = "button";
  confirm.textContent = t("zone_equipment.confirm");
  review.append(summary, list, confirm);
  if (review !== container) container.append(review);
  summary.focus();
  confirm.addEventListener("click", async () => {
    confirm.disabled = true;
    try {
      const result = await api(
        `/api/models/${state.sessionId}/hvac/zone-equipment`,
        {
          method: "POST",
          body: JSON.stringify({
            ...payload,
            expected_zone_equipment_handles: preview.expected_zone_equipment_handles,
          }),
        },
      );
      byId("undo").disabled = !result.can_undo;
      byId("redo").disabled = !result.can_redo;
      container.closest("dialog")?.close();
      await refreshHvacTopologyOptions();
      await refreshHvacDiagrams();
      toast(t(payload.action === "remove"
        ? "message.zone_equipment_removed"
        : "message.zone_equipment_added"));
    } catch (error) {
      confirm.disabled = false;
      const message = container.closest("dialog")?.querySelector("[role='status']");
      if (message) message.textContent = error.message;
    }
  });
}

function updateUploadAvailability() {
  byId("upload").disabled = !state.catalog || !byId("model-file").files.length;
}

byId("model-file").addEventListener("change", updateUploadAvailability);
byId("compliance-tab").addEventListener("click", () => showWorkspace("compliance"));
byId("open-library").addEventListener("click", () => showDetails("library"));
byId("library-close").addEventListener("click", () => byId("library-dialog").close());
byId("inspector-close").addEventListener("click", () => closeInspector());
// Escape closes the panel unless a modal dialog (a reference picker, Object
// actions) is open; that dialog handles its own Escape first.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented || !inspectorOpen()) return;
  if (document.querySelector("dialog[open]:modal")) return;
  event.preventDefault();
  closeInspector();
});

byId("library-dialog").addEventListener("close", () => {
  const trigger = dialogTriggers.get("library-dialog");
  dialogTriggers.delete("library-dialog");
  if (trigger?.isConnected) trigger.focus({ preventScroll: true });
  locationChanged();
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
    await refreshInspector();
    if (browser.view === "building-tree") await Promise.all([modelTree.refresh(), modelViewer.refresh()]);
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
    await refreshInspector();
    clearHvacPreview();
    clearPlantPreview();
    clearTopologyPreviews();
    await refreshHvacZones();
    await refreshPlantConnectionOptions();
    await refreshHvacTopologyOptions();
    await refreshBrowser();
    if (browser.view === "geometry") await geometryWorkflow.refresh();
    if (browser.view === "space-types") await spaceTypesWorkflow.refresh();
    if (browser.view === "thermal-zones") await thermalZonesWorkflow.refresh();
    if (browser.view === "spaces") await spacesWorkflow.refresh();
    if (browser.view === "outputs") await outputsWorkflow.refresh();
    if (browser.view === "building-tree") await Promise.all([modelTree.refresh(), modelViewer.refresh()]);
    if (byId("library-dialog").open) await libraryWorkflow.refresh();
    toast(t("message.undo"));
  } catch (error) { toast(error.message); }
});
byId("redo").addEventListener("click", async () => {
  try {
    const result = await api(`/api/models/${state.sessionId}/history`, { method: "POST", body: JSON.stringify({ action: "redo" }) });
    byId("undo").disabled = !result.can_undo;
    byId("redo").disabled = !result.can_redo;
    await refreshInspector();
    clearHvacPreview();
    clearPlantPreview();
    clearTopologyPreviews();
    await refreshHvacZones();
    await refreshPlantConnectionOptions();
    await refreshHvacTopologyOptions();
    await refreshBrowser();
    if (browser.view === "geometry") await geometryWorkflow.refresh();
    if (browser.view === "space-types") await spaceTypesWorkflow.refresh();
    if (browser.view === "thermal-zones") await thermalZonesWorkflow.refresh();
    if (browser.view === "spaces") await spacesWorkflow.refresh();
    if (browser.view === "outputs") await outputsWorkflow.refresh();
    if (browser.view === "building-tree") await Promise.all([modelTree.refresh(), modelViewer.refresh()]);
    if (byId("library-dialog").open) await libraryWorkflow.refresh();
    toast(t("message.redo"));
  } catch (error) { toast(error.message); }
});

async function resumeSession() {
  const sessionId = sessionStorage.getItem("btapUiSession");
  if (!sessionId) return openStartupModel();
  let result;
  try {
    result = await readWithRetry(`/api/models/${encodeURIComponent(sessionId)}`);
  } catch (error) {
    if (error.status !== 404) throw error;
    sessionStorage.removeItem("btapUiSession");
    return openStartupModel();
  }
  state.sessionId = result.session_id;
  simulationWorkflow.stop();
  byId("model-state").textContent = tf("model.resumed", {
    count: String(result.objects.total),
    revision: String(result.revision),
  });
  byId("model-state").dataset.runtimeText = "true";
  byId("download").disabled = false;
  byId("open-library").disabled = false;
  byId("undo").disabled = !result.can_undo;
  byId("redo").disabled = !result.can_redo;
  await startBrowser().catch((error) => toast(error.message));
  await Promise.all([
    loadHvacAuthoring().catch((error) => toast(error.message)),
    loadComplianceAuthoring().catch((error) => toast(error.message)),
  ]);
}

setLocale(state.locale)
  .then(loadCatalog)
  .then(resumeSession)
  .catch(() => { byId("startup-error").hidden = false; })
  .finally(updateUploadAvailability);
