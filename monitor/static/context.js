"use strict";

const $ = (id) => document.getElementById(id);

let polling = false;
let pollTimer = null;
let busyAction = false;

function put(id, text) {
  const node = $(id);
  if (node && node.textContent !== text) node.textContent = text;
}

function formatInt(n) {
  return Number.isFinite(n) ? Math.round(n).toLocaleString() : "–";
}

function formatTime(epochSec) {
  if (!Number.isFinite(epochSec)) return "–";
  return new Date(epochSec * 1000).toLocaleTimeString([], { hour12: false });
}

function formatDuration(ms) {
  if (!Number.isFinite(ms)) return "–";
  return ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(2) + " s";
}

function meterLevel(pct) {
  if (pct >= 90) return "high";
  if (pct >= 75) return "warn";
  return "ok";
}

function status(id, state, text) {
  const el = $(id);
  if (!el) return;
  el.dataset.state = state;
  put(id, text);
}

function showFeedback(message, isError = false) {
  $("ctx-feedback").hidden = isError || !message;
  $("ctx-error").hidden = !isError || !message;
  if (isError) put("ctx-error", message || "");
  else put("ctx-feedback", message || "");
}

async function request(url, body) {
  const options = { signal: AbortSignal.timeout(8000) };
  if (body != null) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    const err = new Error(data.error || "API key required.");
    err.status = 401;
    throw err;
  }
  if (!response.ok) throw new Error(data.error || "The request failed.");
  return data;
}

function showAuthGate(show) {
  $("auth-gate").hidden = !show;
  if (show) {
    polling = false;
    if (pollTimer) clearTimeout(pollTimer);
    $("auth-key").focus();
  }
}

function renderSlots(data) {
  const modelLabel = data.model ? data.model : "No model active";
  put("ctx-model", data.available ? "Model · " + modelLabel : "Model · " + (data.state || "idle"));

  const pct = Number.isFinite(data.usage_pct) ? data.usage_pct : 0;
  put(
    "sum-occupancy",
    data.available
      ? formatInt(data.used_tokens) + " / " + formatInt(data.total_ctx) + " tok (" + pct.toFixed(1) + "%)"
      : "–",
  );
  const bar = $("sum-bar");
  bar.style.transform = "scaleX(" + (data.available ? Math.min(100, Math.max(0, pct)) / 100 : 0).toFixed(4) + ")";
  bar.dataset.level = meterLevel(pct);

  put("sum-slots", data.available ? data.active_slots + " / " + data.total_slots : "0 / 0");
  put(
    "sum-slots-sub",
    data.available ? data.idle_slots + " idle · " + data.active_slots + " generating" : "Server stopped",
  );

  const metrics = data.metrics || {};
  const pp = Number.isFinite(metrics.prompt_tps) ? metrics.prompt_tps.toFixed(1) : "–";
  const tg = Number.isFinite(metrics.predicted_tps) ? metrics.predicted_tps.toFixed(1) : "–";
  put("sum-tps", pp === "–" && tg === "–" ? "–" : pp + " / " + tg + " t/s");

  const stateLabels = { idle: "Idle", loading: "Loading", ready: "Ready", stopping: "Stopping", failed: "Failed" };
  put("sum-state", stateLabels[data.state] || data.state || "Idle");
  const hasSpec = (data.slots || []).some((s) => s.speculative);
  put("sum-spec", data.available ? (hasSpec ? "Speculative decoding active" : "Standard decoding") : "Start a model on Overview");

  const canClearAll = Boolean(
    data.available && data.slot_erase_supported && data.idle_slots > 0 && !busyAction,
  );
  $("clear-all").disabled = !canClearAll;

  const slots = data.slots || [];
  $("slots-table").hidden = slots.length === 0;
  $("slots-empty").hidden = slots.length > 0;
  if (slots.length === 0) {
    put(
      "slots-empty-text",
      data.state === "loading"
        ? "Model is loading into memory…"
        : "No active model slots. Start a model on Overview to monitor KV cache.",
    );
  } else {
    const rows = slots.map((slot) => {
      const tr = document.createElement("tr");

      const tdId = document.createElement("td");
      tdId.className = "mono";
      tdId.textContent = "#" + slot.id + (slot.id_task != null ? " · task " + slot.id_task : "");

      const tdState = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = "status";
      badge.dataset.state = slot.is_processing ? "busy" : "ready";
      badge.textContent = slot.is_processing ? "Generating" : "Idle";
      tdState.append(badge);

      const tdMeter = document.createElement("td");
      tdMeter.className = "slot-meter-cell";
      const top = document.createElement("div");
      top.className = "slot-meter-top";
      const tokSpan = document.createElement("span");
      tokSpan.textContent = formatInt(slot.cached_tokens) + " / " + formatInt(slot.n_ctx) + " tok";
      const pctSpan = document.createElement("span");
      pctSpan.className = "muted";
      pctSpan.textContent = slot.usage_pct.toFixed(1) + "%";
      top.append(tokSpan, pctSpan);
      const meter = document.createElement("div");
      meter.className = "meter";
      const fill = document.createElement("div");
      fill.className = "meter-fill";
      fill.style.transform = "scaleX(" + (Math.min(100, Math.max(0, slot.usage_pct)) / 100).toFixed(4) + ")";
      fill.dataset.level = meterLevel(slot.usage_pct);
      meter.append(fill);
      tdMeter.append(top, meter);

      const tdDecoded = document.createElement("td");
      tdDecoded.className = "num mono";
      tdDecoded.textContent = formatInt(slot.n_decoded);

      const tdTemp = document.createElement("td");
      tdTemp.className = "num mono";
      tdTemp.textContent = Number.isFinite(slot.temperature) ? slot.temperature.toFixed(2) : "–";

      const tdAction = document.createElement("td");
      tdAction.className = "num";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "compact danger";
      btn.textContent = slot.is_processing ? "Busy" : "Clear context";
      btn.disabled = busyAction || slot.is_processing || !data.slot_erase_supported;
      btn.addEventListener("click", () => clearSlot(slot.id));
      tdAction.append(btn);

      tr.append(tdId, tdState, tdMeter, tdDecoded, tdTemp, tdAction);
      return tr;
    });
    $("slots-body").replaceChildren(...rows);
  }

  const activity = data.activity || [];
  $("activity-table").hidden = activity.length === 0;
  $("activity-empty").hidden = activity.length > 0;
  if (activity.length > 0) {
    const actRows = activity.map((item) => {
      const tr = document.createElement("tr");

      const tdTime = document.createElement("td");
      tdTime.className = "mono";
      tdTime.textContent = formatTime(item.started);

      const tdSource = document.createElement("td");
      tdSource.textContent = item.source || "API client";

      const tdRoute = document.createElement("td");
      tdRoute.className = "mono";
      tdRoute.textContent = item.route || "–";

      const tdStatus = document.createElement("td");
      const st = document.createElement("span");
      st.className = "status";
      if (item.in_flight) {
        st.dataset.state = "busy";
        st.textContent = "In flight";
      } else if (item.status >= 200 && item.status < 300) {
        st.dataset.state = "ready";
        st.textContent = String(item.status);
      } else {
        st.dataset.state = "failed";
        st.textContent = String(item.status || "Error");
      }
      tdStatus.append(st);

      const tdDur = document.createElement("td");
      tdDur.className = "num mono";
      tdDur.textContent = item.in_flight ? "…" : formatDuration(item.duration_ms);

      tr.append(tdTime, tdSource, tdRoute, tdStatus, tdDur);
      return tr;
    });
    $("activity-body").replaceChildren(...actRows);
  }
}

async function clearSlot(slotId) {
  if (busyAction) return;
  busyAction = true;
  showFeedback("");
  try {
    const res = await request("/dashboard/api/slots/" + slotId + "/clear", {});
    showFeedback("Slot #" + res.id_slot + " cleared (" + formatInt(res.n_erased) + " tokens erased).");
    if (res.context) renderSlots({ ...res.context, activity: undefined });
    await pollOnce();
  } catch (error) {
    if (error.status === 401) {
      showAuthGate(true);
      return;
    }
    showFeedback(error.message || "Failed to clear slot.", true);
  } finally {
    busyAction = false;
  }
}

async function clearAllIdle() {
  if (busyAction) return;
  busyAction = true;
  showFeedback("");
  try {
    const res = await request("/dashboard/api/slots/clear-all", {});
    const count = (res.cleared || []).length;
    const skipped = (res.skipped_busy || []).length;
    let msg = "Cleared " + count + (count === 1 ? " slot" : " slots") +
      " (" + formatInt(res.total_erased) + " tokens erased).";
    if (skipped > 0) msg += " Skipped " + skipped + " generating.";
    showFeedback(msg);
    await pollOnce();
  } catch (error) {
    if (error.status === 401) {
      showAuthGate(true);
      return;
    }
    showFeedback(error.message || "Failed to clear slots.", true);
  } finally {
    busyAction = false;
  }
}

async function pollOnce() {
  try {
    const data = await request("/dashboard/api/slots");
    status("connection", "ready", "Live");
    renderSlots(data);
  } catch (error) {
    if (error.status === 401) {
      showAuthGate(true);
      return;
    }
    status("connection", "failed", "Disconnected");
  }
}

async function pollLoop() {
  if (!polling) return;
  await pollOnce();
  if (polling) pollTimer = setTimeout(pollLoop, 2000);
}

async function init() {
  try {
    const auth = await request("/dashboard/api/auth");
    $("lock-btn").hidden = !auth.auth_required;
    if (auth.auth_required && !auth.authenticated) {
      showAuthGate(true);
      return;
    }
  } catch {}
  showAuthGate(false);
  polling = true;
  pollLoop();
}

$("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("auth-error").hidden = true;
  $("auth-submit").disabled = true;
  try {
    await request("/dashboard/api/auth", { key: $("auth-key").value });
    $("auth-key").value = "";
    showAuthGate(false);
    polling = true;
    pollLoop();
  } catch (error) {
    $("auth-error").hidden = false;
    put("auth-error", error.message || "Invalid API key.");
  } finally {
    $("auth-submit").disabled = false;
  }
});

$("lock-btn").addEventListener("click", async () => {
  try {
    await request("/dashboard/api/logout", {});
  } catch {}
  showAuthGate(true);
});

$("refresh-slots").addEventListener("click", pollOnce);
$("clear-all").addEventListener("click", clearAllIdle);

init();
