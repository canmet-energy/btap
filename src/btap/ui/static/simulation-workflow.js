"use strict";

const TERMINAL_STATUSES = new Set(["succeeded", "failed", "cancelled"]);

export function createSimulationWorkflow({
  state,
  byId,
  api,
  t,
  pollIntervalMs = 1000,
}) {
  const form = byId("simulation-run-form");
  const startButton = byId("simulation-run-start");
  const cancelButton = byId("simulation-run-cancel");
  const status = byId("simulation-run-status");
  const progress = byId("simulation-run-progress");
  const errorOutput = byId("simulation-run-error");
  let generation = 0;
  let timer = null;
  let jobId = null;
  let activeStatus = null;
  let cancelPending = false;

  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  progress.setAttribute("role", "progressbar");
  progress.setAttribute("aria-label", label("progress_label", "Simulation progress"));
  progress.max = 100;
  cancelButton.disabled = true;

  function label(key, fallback) {
    if (typeof t !== "function") return fallback;
    const translated = t(`simulation_run.${key}`);
    return translated && translated !== `simulation_run.${key}`
      ? translated
      : fallback;
  }

  function messageFor(statusValue) {
    const messages = {
      queued: label("queued", "Simulation queued."),
      running: label("running", "Simulation in progress."),
      cancelling: label("cancelling", "Cancellation requested."),
      succeeded: label("succeeded", "Simulation completed."),
      failed: label("failed", "Simulation failed."),
      cancelled: label("cancelled", "Simulation cancelled."),
    };
    return messages[statusValue] || label("unknown", "Simulation status unavailable.");
  }

  function clearTimer() {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  }

  function isCurrent(token) {
    return token === generation;
  }

  function renderJob(job) {
    activeStatus = job.status || "queued";
    status.textContent = job.message || messageFor(activeStatus);
    errorOutput.textContent = job.error || "";
    const value = Number(job.progress);
    const percentage = Number.isFinite(value)
      ? Math.min(100, Math.max(0, value))
      : 0;
    progress.value = percentage;
    progress.setAttribute("aria-valuenow", String(percentage));
    cancelButton.disabled = TERMINAL_STATUSES.has(activeStatus) || cancelPending;
    startButton.disabled = !TERMINAL_STATUSES.has(activeStatus);
  }

  function showError(error, fallback) {
    status.textContent = fallback;
    errorOutput.textContent = error?.message || String(error);
  }

  function schedulePoll(token, delay = pollIntervalMs) {
    clearTimer();
    timer = setTimeout(() => {
      timer = null;
      void poll(token);
    }, delay);
  }

  async function poll(token) {
    if (!isCurrent(token) || !jobId) return;
    try {
      const job = await api(`/api/simulations/${encodeURIComponent(jobId)}`);
      if (!isCurrent(token)) return;
      renderJob(job);
      if (TERMINAL_STATUSES.has(activeStatus)) {
        clearTimer();
        return;
      }
    } catch (error) {
      if (!isCurrent(token)) return;
      showError(error, label("status_retrying", "Status unavailable; retrying."));
    }
    schedulePoll(token);
  }

  async function start(event) {
    event?.preventDefault();
    if (startButton.disabled) return;
    if (!state.sessionId) {
      showError(
        new Error(label("load_model", "Load a model before starting a simulation.")),
        label("not_started", "Simulation not started."),
      );
      return;
    }

    clearTimer();
    const token = ++generation;
    const modelId = state.sessionId;
    jobId = null;
    activeStatus = "queued";
    cancelPending = false;
    startButton.disabled = true;
    cancelButton.disabled = true;
    status.textContent = label("submitting", "Queueing simulation…");
    errorOutput.textContent = "";
    progress.value = 0;
    progress.setAttribute("aria-valuenow", "0");

    try {
      const job = await api("/api/simulations", {
        method: "POST",
        body: JSON.stringify({ model_id: modelId }),
      });
      if (!isCurrent(token)) return;
      if (!job || !job.job_id) {
        throw new Error("Simulation API response is missing job_id.");
      }
      jobId = String(job.job_id);
      renderJob(job);
      if (!TERMINAL_STATUSES.has(activeStatus)) schedulePoll(token);
    } catch (error) {
      if (!isCurrent(token)) return;
      activeStatus = "failed";
      jobId = null;
      startButton.disabled = false;
      cancelButton.disabled = true;
      showError(error, messageFor("failed"));
    }
  }

  async function cancel() {
    if (!jobId || TERMINAL_STATUSES.has(activeStatus) || cancelPending) return;
    const token = generation;
    cancelPending = true;
    cancelButton.disabled = true;
    status.textContent = label("cancelling", "Cancelling simulation…");
    try {
      const job = await api(
        `/api/simulations/${encodeURIComponent(jobId)}/cancel`,
        { method: "POST" },
      );
      if (!isCurrent(token)) return;
      renderJob(job);
      if (TERMINAL_STATUSES.has(activeStatus)) {
        clearTimer();
      } else {
        schedulePoll(token, 0);
      }
    } catch (error) {
      if (!isCurrent(token)) return;
      cancelPending = false;
      cancelButton.disabled = false;
      showError(error, label("cancel_failed", "Unable to cancel simulation."));
      schedulePoll(token);
    }
  }

  function stop() {
    generation += 1;
    clearTimer();
    jobId = null;
    activeStatus = null;
    cancelPending = false;
    startButton.disabled = !state.sessionId;
    cancelButton.disabled = true;
  }

  form.addEventListener("submit", (event) => {
    void start(event);
  });
  cancelButton.addEventListener("click", () => {
    void cancel();
  });

  return { start, cancel, stop };
}
