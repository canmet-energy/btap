"use strict";

const COPY = {
  "results.load_model": "Load a model to view simulation results.",
  "results.loading": "Loading simulation history…",
  "results.load_failed": "Simulation history could not be loaded.",
  "results.empty": "No simulation runs are available for this model.",
  "results.history": "Simulation history",
  "results.refresh": "Refresh simulation history",
  "results.select_success": "Select a successful run to view its results.",
  "results.not_successful": "Results are available only for successful runs.",
  "results.failed": "Simulation results could not be loaded.",
  "results.invalid_history": "Simulation history response is unavailable.",
  "results.unknown_status": "Status unavailable",
  "results.status_queued": "Queued",
  "results.status_running": "Running",
  "results.status_succeeded": "Succeeded",
  "results.status_failed": "Failed",
  "results.status_cancelled": "Cancelled",
  "results.status_cancelling": "Cancellation requested",
  "results.progress": "{progress}% complete",
  "results.revision": "Run source revision: {revision}",
  "results.revision_unknown": "Run source revision not recorded",
  "results.result_heading": "Results",
  "results.stale": "Stale results — the model has changed since this run.",
  "results.current": "These results match the current model revision.",
  "results.revision_status_unknown": "Could not determine whether these results are current.",
  "results.source_revision": "Source revision",
  "results.current_revision": "Current model revision",
  "results.clean": "Run quality",
  "results.clean_yes": "Clean",
  "results.clean_no": "Run contains errors or warnings",
  "results.clean_unknown": "Unavailable",
  "results.energy": "Energy summary",
  "results.total_site": "Total site energy",
  "results.electricity": "Electricity",
  "results.natural_gas": "Natural gas",
  "results.district_heating": "District heating",
  "results.district_cooling": "District cooling",
  "results.floor_area": "Floor area",
  "results.eui": "Energy use intensity",
  "results.end_uses": "End-use energy",
  "results.heating": "Heating",
  "results.cooling": "Cooling",
  "results.fans": "Fans",
  "results.pumps": "Pumps",
  "results.interior_lighting": "Interior lighting",
  "results.interior_equipment": "Interior equipment",
  "results.water_systems": "Water systems",
  "results.unmet_hours": "Unmet occupied hours",
  "results.unavailable": "Unavailable",
  "results.hours_heating": "Heating",
  "results.hours_cooling": "Cooling",
};

const ENERGY_FIELDS = [
  ["total_site_kwh", "results.total_site", "kWh"],
  ["electricity_kwh", "results.electricity", "kWh"],
  ["natural_gas_kwh", "results.natural_gas", "kWh"],
  ["district_heating_kwh", "results.district_heating", "kWh"],
  ["district_cooling_kwh", "results.district_cooling", "kWh"],
  ["floor_area_m2", "results.floor_area", "m²"],
  ["eui_kwh_per_m2", "results.eui", "kWh/m²"],
];

const END_USE_FIELDS = [
  ["heating", "results.heating"],
  ["cooling", "results.cooling"],
  ["fans", "results.fans"],
  ["pumps", "results.pumps"],
  ["interior_lighting", "results.interior_lighting"],
  ["interior_equipment", "results.interior_equipment"],
  ["water_systems", "results.water_systems"],
];

export function createResultsWorkflow({ state, root, api, t, tf }) {
  let generation = 0;
  let items = [];
  let selectedJobId = null;
  let statusNode;
  let historyList;
  let resultsNode;

  function text(key, values = {}) {
    let translated = typeof t === "function" ? t(key) : key;
    if ((!translated || translated === key) && COPY[key]) translated = COPY[key];
    if (typeof tf === "function" && translated !== key) {
      const formatted = tf(key, values);
      if (formatted && formatted !== key) return formatted;
    }
    return String(translated || key).replace(
      /\{(\w+)\}/g,
      (token, name) => values[name] ?? token,
    );
  }

  function node(tag, className, content) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (content !== undefined) element.textContent = content;
    return element;
  }

  function valueText(value, digits = 1) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      return text("results.unavailable");
    }
    return new Intl.NumberFormat(document.documentElement.lang || undefined, {
      maximumFractionDigits: digits,
    }).format(value);
  }

  function makeShell() {
    root.replaceChildren();
    root.classList.add("results-workflow");
    root.style.display = "grid";
    root.style.gap = "1rem";

    const heading = node("h2", "results-heading", text("results.history"));
    const refreshButton = node("button", "secondary results-refresh", text("results.refresh"));
    refreshButton.type = "button";
    refreshButton.addEventListener("click", () => { void refresh(); });
    const header = node("div", "results-header");
    header.style.display = "flex";
    header.style.flexWrap = "wrap";
    header.style.alignItems = "center";
    header.style.justifyContent = "space-between";
    header.style.gap = ".5rem";
    header.append(heading, refreshButton);

    statusNode = node("p", "status results-status");
    statusNode.setAttribute("role", "status");
    statusNode.setAttribute("aria-live", "polite");
    historyList = node("ol", "results-history");
    historyList.setAttribute("aria-label", text("results.history"));
    historyList.style.display = "grid";
    historyList.style.gap = ".5rem";
    historyList.style.margin = "0";
    historyList.style.paddingInlineStart = "1.5rem";
    resultsNode = node("section", "results-detail");
    resultsNode.setAttribute("aria-live", "polite");
    resultsNode.setAttribute("aria-atomic", "true");
    root.append(header, statusNode, historyList, resultsNode);
  }

  function setStatus(message, kind = "") {
    statusNode.textContent = message;
    statusNode.dataset.state = kind;
  }

  function renderHistory() {
    historyList.replaceChildren();
    for (const item of items) {
      const row = node("li", "results-run");
      const status = item.status || "";
      const statusKey = `results.status_${status}`;
      const statusLabel = status && COPY[statusKey]
        ? text(statusKey)
        : status || text("results.unknown_status");
      const runName = item.job_id === null || item.job_id === undefined || item.job_id === ""
        ? text("results.unknown_status")
        : String(item.job_id);
      const sourceRevision = item.source_revision === null
        || item.source_revision === undefined
        || item.source_revision === ""
        ? text("results.revision_unknown")
        : text("results.revision", { revision: String(item.source_revision) });
      const created = item.created_at === null || item.created_at === undefined
        ? ""
        : String(item.created_at);
      const message = item.message ? String(item.message) : "";
      const progress = typeof item.progress === "number" && Number.isFinite(item.progress)
        ? text("results.progress", { progress: valueText(item.progress, 0) })
        : "";
      const error = item.error ? String(item.error) : "";
      const details = [runName, statusLabel, created, sourceRevision, progress, message, error]
        .filter(Boolean)
        .join(" · ");

      const button = node("button", `secondary results-run-select results-run-${status || "unknown"}`, details);
      button.type = "button";
      button.dataset.jobId = String(item.job_id ?? "");
      button.setAttribute("aria-pressed", String(String(item.job_id) === selectedJobId));
      button.addEventListener("click", () => {
        if (status === "succeeded" && item.job_id !== undefined && item.job_id !== null) {
          void selectRun(String(item.job_id));
        } else {
          selectUnsuccessful(item, statusLabel);
        }
      });
      row.append(button);
      historyList.append(row);
    }
  }

  function appendMetric(list, label, value, unit, digits = 1) {
    const term = node("dt", "", label);
    const display = valueText(value, digits);
    const definition = node("dd", "results-value", display);
    if (unit && display !== text("results.unavailable")) {
      definition.append(document.createTextNode(` ${unit}`));
    }
    list.append(term, definition);
  }

  function renderMetricList(fields, data, unit, className) {
    const list = node("dl", className);
    list.style.display = "grid";
    list.style.gridTemplateColumns = "minmax(0, 1fr) auto";
    list.style.gap = ".25rem 1rem";
    for (const [field, labelKey, fieldUnit = unit] of fields) {
      appendMetric(list, text(labelKey), data?.[field], fieldUnit);
    }
    return list;
  }

  function renderResults(result) {
    resultsNode.replaceChildren();
    const heading = node("h3", "", text("results.result_heading"));
    resultsNode.append(heading);

    const disclosure = node("p", "results-revision-disclosure");
    disclosure.dataset.stale = result.stale === true ? "true"
      : result.stale === false ? "false" : "unknown";
    disclosure.textContent = result.stale === true
      ? text("results.stale")
      : result.stale === false
        ? text("results.current")
        : text("results.revision_status_unknown");
    resultsNode.append(disclosure);

    const revisionList = node("dl", "results-revisions");
    revisionList.style.display = "grid";
    revisionList.style.gridTemplateColumns = "minmax(0, 1fr) auto";
    revisionList.style.gap = ".25rem 1rem";
    for (const [label, value] of [
      [text("results.source_revision"), result.source_revision],
      [text("results.current_revision"), result.current_revision],
    ]) {
      revisionList.append(
        node("dt", "", label),
        node("dd", "results-value", value === null || value === undefined || value === ""
          ? text("results.revision_unknown")
          : String(value)),
      );
    }
    resultsNode.append(revisionList);

    const quality = node("p", "results-clean");
    quality.textContent = `${text("results.clean")}: ${
      result.clean === true
        ? text("results.clean_yes")
        : result.clean === false
          ? text("results.clean_no")
          : text("results.clean_unknown")
    }`;
    resultsNode.append(quality);

    const energy = node("section", "results-energy");
    energy.append(node("h4", "", text("results.energy")));
    energy.append(renderMetricList(ENERGY_FIELDS, result.energy, undefined, "results-energy-totals"));
    const endUses = node("section", "results-end-uses");
    endUses.append(node("h4", "", text("results.end_uses")));
    const endUseData = result.energy?.end_uses_kwh;
    const endUseList = node("dl", "results-end-use-list");
    endUseList.style.display = "grid";
    endUseList.style.gridTemplateColumns = "minmax(0, 1fr) auto";
    endUseList.style.gap = ".25rem 1rem";
    for (const [field, labelKey] of END_USE_FIELDS) {
      appendMetric(endUseList, text(labelKey), endUseData?.[field], "kWh");
    }
    endUses.append(endUseList);

    const unmet = node("section", "results-unmet-hours");
    unmet.append(node("h4", "", text("results.unmet_hours")));
    const unmetFields = [
      ["heating", "results.hours_heating"],
      ["cooling", "results.hours_cooling"],
    ];
    unmet.append(renderMetricList(
      unmetFields,
      result.unmet_hours,
      "h",
      "results-unmet-hour-list",
    ));
    resultsNode.append(energy, endUses, unmet);
  }

  function renderEmptyResults(message = text("results.select_success")) {
    resultsNode.replaceChildren(node("p", "results-empty-detail", message));
  }

  async function selectRun(jobId) {
    const token = generation;
    selectedJobId = jobId;
    renderHistory();
    renderEmptyResults(text("results.loading"));
    try {
      const result = await api(`/api/simulations/${encodeURIComponent(jobId)}/results`);
      if (token !== generation || selectedJobId !== jobId) return;
      if (!result || String(result.job_id) !== jobId) {
        throw new Error(text("results.failed"));
      }
      renderResults(result);
    } catch (error) {
      if (token !== generation || selectedJobId !== jobId) return;
      renderEmptyResults(error?.message || text("results.failed"));
    }
  }

  function selectUnsuccessful(item, statusLabel) {
    selectedJobId = String(item.job_id ?? "");
    renderHistory();
    resultsNode.replaceChildren(
      node("h3", "", statusLabel),
      node("p", "results-empty-detail", text("results.not_successful")),
    );
    if (item.error) resultsNode.append(node("p", "results-run-error", String(item.error)));
  }

  async function refresh() {
    const token = ++generation;
    items = [];
    selectedJobId = null;
    makeShell();
    renderEmptyResults(text("results.select_success"));
    if (!state.sessionId) {
      setStatus(text("results.load_model"), "empty");
      return;
    }

    setStatus(text("results.loading"), "loading");
    try {
      const response = await api(
        `/api/models/${encodeURIComponent(state.sessionId)}/simulations`,
      );
      if (token !== generation) return;
      if (!response || !Array.isArray(response.items)) {
        throw new Error(text("results.invalid_history"));
      }
      items = response.items;
      renderHistory();
      if (items.length) {
        setStatus("", "ready");
      } else {
        setStatus(text("results.empty"), "empty");
      }
    } catch (error) {
      if (token !== generation) return;
      items = [];
      renderHistory();
      setStatus(error?.message || text("results.load_failed"), "error");
    }
  }

  function clear() {
    generation += 1;
    items = [];
    selectedJobId = null;
    root.replaceChildren();
  }

  return { refresh, clear };
}
