"use strict";

const $ = (id) => document.getElementById(id);
const charts = ["cpu", "gpu", "ram"].map((name) => $(name + "-chart"));
const labels = { idle: "Idle", loading: "Loading", ready: "Ready", stopping: "Stopping", failed: "Failed" };
const busyStates = new Set(["loading", "ready", "stopping"]);

const MODEL_PRESETS = {
  "Qwen4-35B-A3B-Q4_K_M.gguf": [
    ["qwen4-64k", "Qwen4 35B-A3B · 64K Vulkan DFlash2"],
  ],
  "Ornith-1.5-35B-A3B-CRACK-Q5_K_M.gguf": [
    ["ornith-q5-16k", "Ornith Vulkan · 16K speed"],
    ["ornith-q5-64k", "Ornith Vulkan · 64K context"],
  ],
};

let history = [];
let models = [];
let telemetry;
let runner;
let contextSnap;
let connected = false;
let pending = false;
let revision = 0;
let polling = false;
let pollTimer = null;

function put(id, text) {
  const node = $(id);
  if (node && node.textContent !== text) node.textContent = text;
}

function reading(value, unit, precision = 0) {
  return Number.isFinite(value) ? value.toFixed(precision) + unit : "–";
}

function gib(bytes, precision = 1) {
  return reading(bytes == null ? NaN : bytes / 1024 ** 3, " GiB", precision);
}

function memory(used, total) {
  return used == null || !total ? "–" : (used / 1024 ** 3).toFixed(1) + " / " + gib(total);
}

function formatInt(n) {
  return Number.isFinite(n) ? Math.round(n).toLocaleString() : "–";
}

function status(id, state, text) {
  const el = $(id);
  if (!el) return;
  el.dataset.state = state;
  put(id, text);
}

function meterLevel(pct) {
  if (pct >= 90) return "high";
  if (pct >= 75) return "warn";
  return "ok";
}

function draw(canvas, index) {
  if (!canvas) return;
  const { width, height } = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const css = getComputedStyle(canvas);
  const lineColor = css.getPropertyValue("--line").trim() || "#2a2a2a";
  const accentColor = css.getPropertyValue("--accent").trim() || "#4fa0ff";
  const y = (value) => 4 + (height - 8) * (1 - value / 100);

  ctx.strokeStyle = lineColor;
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (const tick of [0, 50, 100]) {
    const yy = Math.round(y(tick)) + 0.5;
    ctx.moveTo(0, yy);
    ctx.lineTo(width, yy);
  }
  ctx.stroke();

  const points = [];
  for (const sample of history) {
    const value = sample[index + 1];
    if (!Number.isFinite(value)) {
      points.push(null);
      continue;
    }
    const x = 3 + (width - 6) * (1 - sample[0] / 120);
    points.push([x, y(value)]);
  }

  // Subtle translucent fill under continuous segments
  let seg = [];
  const flushSegment = () => {
    if (seg.length < 2) {
      seg = [];
      return;
    }
    ctx.fillStyle = "rgba(79, 160, 255, 0.08)";
    ctx.beginPath();
    ctx.moveTo(seg[0][0], y(0));
    for (const [px, py] of seg) ctx.lineTo(px, py);
    ctx.lineTo(seg[seg.length - 1][0], y(0));
    ctx.closePath();
    ctx.fill();

    ctx.strokeStyle = accentColor;
    ctx.lineWidth = 1.75;
    ctx.lineJoin = "round";
    ctx.beginPath();
    ctx.moveTo(seg[0][0], seg[0][1]);
    for (let i = 1; i < seg.length; i++) ctx.lineTo(seg[i][0], seg[i][1]);
    ctx.stroke();
    seg = [];
  };

  let lastPoint = null;
  for (const pt of points) {
    if (pt) {
      seg.push(pt);
      lastPoint = pt;
    } else {
      flushSegment();
    }
  }
  flushSegment();

  if (lastPoint) {
    ctx.fillStyle = accentColor;
    ctx.beginPath();
    ctx.arc(lastPoint[0], lastPoint[1], 2.5, 0, Math.PI * 2);
    ctx.fill();
  }
}

function row(label, value) {
  const item = document.createElement("div");
  const name = document.createElement("dt");
  const data = document.createElement("dd");
  name.textContent = label;
  data.textContent = value;
  item.append(name, data);
  return item;
}

function listItem(text) {
  const li = document.createElement("li");
  li.textContent = text;
  return li;
}

function hardware(data) {
  const { cpu, gpu, ram, board_fans } = data;
  put("host", "Host · " + data.host);
  put("cpu-name", cpu.name);
  put("cpu-usage", reading(cpu.usage, "%"));
  put("cpu-temp", reading(cpu.temperature, " °C"));
  put("cpu-clock", reading(cpu.clock == null ? NaN : cpu.clock / 1000, " GHz", 2));
  put("cpu-load", reading(cpu.load[0], "", 2));
  if (!$("threads").max) $("threads").value = Math.min(6, cpu.logical_count);
  $("threads").max = cpu.logical_count;
  $("cpu-cores").replaceChildren(...cpu.core_temps.map(([name, value]) => row(name, reading(value, " °C"))));
  $("cpu-threads").replaceChildren(...cpu.threads.map(([i, load]) => listItem("T" + i + " · " + reading(load, "%"))));

  put("gpu-name", gpu.name);
  put("gpu-usage", reading(gpu.usage, "%"));
  const gpuTemps = [reading(gpu.temperature, " °C"), reading(gpu.hotspot, " °C")];
  put("gpu-temp", gpuTemps.every((text) => text === "–") ? "–" : gpuTemps.join(" / "));
  put("vram", memory(gpu.vram_used, gpu.vram_total));
  put("gpu-fan", reading(gpu.fan, " RPM"));
  put("gpu-clock", reading(gpu.clock, " MHz"));
  put("gpu-mem-temp", reading(gpu.memory_temp, " °C"));
  put("gpu-mem-load", reading(gpu.memory_load, "%"));

  put("ram-usage", reading(ram.usage, "%"));
  put("ram-size", memory(ram.used, ram.total));
  put("ram-free", gib(ram.available));
  put("ram-swap", ram.swap_total ? memory(ram.swap_used, ram.swap_total) : "No swap");
  put("ram-temp", ram.temperature == null ? "Unavailable" : reading(ram.temperature, " °C"));

  for (const [id, watts] of [["cpu", cpu.watts], ["gpu", gpu.watts], ["ram", ram.watts]]) {
    put(id + "-watts", watts == null ? "Unavailable" : reading(watts, " W", 1));
  }
  put("cpu-watts-note", cpu.power_restricted ? "Sensor permission required" : "");
  put("ram-watts-note", ram.power_restricted ? "Sensor permission required" : "");
  const fans = Object.entries(board_fans).map(([name, value]) => name + " " + reading(value, " RPM"));
  $("board-fans").hidden = fans.length === 0;
  put("board-fans", "Motherboard fans · " + fans.join(" · "));

  history = data.history;
  charts.forEach(draw);
}

function showContextStrip(ctx) {
  contextSnap = ctx;
  const bar = $("ctx-bar");
  if (!ctx || !ctx.available) {
    put("ctx-summary", runner?.state === "loading" ? "Model loading…" : "No active context");
    bar.style.transform = "scaleX(0)";
    bar.dataset.level = "ok";
    $("quick-clear-ctx").disabled = true;
    return;
  }
  const pct = Number.isFinite(ctx.usage_pct) ? ctx.usage_pct : 0;
  const slotWord = ctx.total_slots === 1 ? "1 slot" : ctx.total_slots + " slots";
  const stateNote = ctx.active_slots > 0 ? ctx.active_slots + " generating" : "idle";
  put(
    "ctx-summary",
    formatInt(ctx.used_tokens) + " / " + formatInt(ctx.total_ctx) + " tok (" + pct.toFixed(1) + "%) · " + slotWord + " (" + stateNote + ")",
  );
  bar.style.transform = "scaleX(" + (Math.min(100, Math.max(0, pct)) / 100).toFixed(4) + ")";
  bar.dataset.level = meterLevel(pct);
  $("quick-clear-ctx").disabled = pending || !ctx.slot_erase_supported || ctx.idle_slots === 0 || ctx.used_tokens === 0;
}

function syncPresetOptions(model) {
  const filename = model ? model.id.split("/").at(-1) : "";
  const available = runner?.preset_supported ? (MODEL_PRESETS[filename] || []) : [];
  const select = $("preset");
  const prev = select.value;
  if (available.length === 0) {
    $("preset-field").hidden = true;
    select.replaceChildren();
    return "";
  }
  const expectedKey = available.map(([k]) => k).join(",");
  if (select.dataset.key !== expectedKey) {
    const opts = [
      ...available.map(([val, label]) => new Option(label, val)),
      new Option("Manual settings", ""),
    ];
    select.replaceChildren(...opts);
    select.dataset.key = expectedKey;
    select.value = available.some(([v]) => v === prev) ? prev : available[0][0];
  }
  $("preset-field").hidden = false;
  return select.value;
}

function updateControls() {
  const model = models.find((entry) => entry.id === $("model").value);
  const busy = busyStates.has(runner?.state);
  const disabled = pending || busy || !connected;
  $("model").disabled = disabled || models.length === 0;
  const preset = syncPresetOptions(model);
  $("preset").disabled = disabled || !preset && $("preset-field").hidden;
  $("preset-parallel").disabled = disabled || !preset;
  $("manual-settings").hidden = Boolean(preset);
  for (const id of ["context", "threads", "layers", "parallel"]) $(id).disabled = disabled || Boolean(preset);
  put("start", preset ? "Start preset" : "Start model");
  $("start").disabled = disabled || !model || !runner?.binary;
  $("stop").disabled = pending || !connected || !["loading", "ready"].includes(runner?.state);

  let note = "";
  if (model && telemetry && !busy) {
    const { ram, gpu } = telemetry;
    const offload = $("layers").valueAsNumber > 0 && Number.isFinite(gpu.vram_total);
    if (preset === "qwen4-64k") {
      const slots = $("preset-parallel").valueAsNumber || 1;
      const free = (gpu.vram_total - gpu.vram_used) / 1024 ** 2;
      if (slots > 1) {
        note = "Multi-slot (" + slots + " slots) adds recurrent state VRAM on Qwen4. 1 slot is verified at 0 KiB eviction on RX 6500 XT 4 GiB.";
      } else if (Number.isFinite(free) && free < 3950) {
        note = "Qwen4 64K preset needs ~3,990 MiB free VRAM (currently " + Math.round(free) + " MiB free).";
      } else {
        note = "Tuned 64K Vulkan + DFlash2 profile (~3,990 MiB VRAM, 0 swap, 992 MiB MoE cache).";
      }
    } else if (preset) {
      const free = (gpu.vram_total - gpu.vram_used) / 1024 ** 2;
      note = Number.isFinite(free) && free < 4000
        ? "This preset needs about 4,000 MiB of free VRAM. Stop other GPU workloads before starting."
        : "Uses Vulkan with about 4,000 MiB peak VRAM in testing.";
    } else if (model.bytes > ram.available) {
      note = gib(model.bytes) + " model weights, " + gib(ram.available) +
        " RAM available. Loading may use swap or fail.";
    } else if (offload) {
      note = gib(gpu.vram_total - gpu.vram_used) + " VRAM free. GPU offload also needs space for the context cache.";
    }
  }
  $("memory-note").hidden = !note;
  put("memory-note", note);
}

function showRunner(data) {
  runner = data;
  status("runner-state", data.binary ? data.state : "failed", data.binary ? labels[data.state] : "llama-server missing");
  put("active-model", data.model || "No model started here.");
  const meta = [];
  if (data.preset) meta.push(data.preset);
  if (data.context) meta.push(formatInt(data.context) + " ctx");
  if (data.parallel) meta.push(data.parallel + (data.parallel === 1 ? " slot" : " slots"));
  if (data.pid) meta.push("PID " + data.pid);
  if (data.state === "failed") meta.push("Exit code " + data.exit_code);
  if (data.state === "idle" && data.model) meta.push("Stopped");
  if (!data.binary) meta.push("Set executable with --llama-server");
  $("runtime-meta").hidden = meta.length === 0;
  put("runtime-meta", meta.join(" · "));

  $("open-runtime").hidden = data.state !== "ready";
  $("open-runtime").href = data.url || "/llama/";
  $("nav-llama").href = data.url || "/llama/";

  put("ep-api", data.api_base_url || (location.origin + "/v1"));
  put("ep-llama", data.url || (location.origin + "/llama/"));
  put("ep-dashboard", data.dashboard_url || (location.origin + "/dashboard"));
  put("ep-context", data.context_url || (location.origin + "/dashboard/context"));

  const log = $("log-content");
  const follow = log.scrollTop + log.clientHeight >= log.scrollHeight - 8;
  put("log-content", data.logs || "Output appears after you start a model.");
  if (follow) log.scrollTop = log.scrollHeight;

  const processes = (telemetry?.processes ?? []).filter(({ pid }) => pid !== data.pid);
  $("external").hidden = processes.length === 0;
  $("external-list").replaceChildren(...processes.map(({ model, pid, rss }) => {
    const resident = rss == null ? "" : " · " + gib(rss) + " RSS";
    return listItem((model || "llama-server") + " · PID " + pid + resident);
  }));
  updateControls();
}

function showKeyInfo(keyInfo) {
  const enabled = Boolean(keyInfo && keyInfo.configured);
  $("lock-btn").hidden = !enabled;
  $("key-disabled-note").hidden = enabled;
  $("key-controls").hidden = !enabled;
  if (!enabled) return;
  put("key-masked", keyInfo.masked || "Configured");
  put("key-path", keyInfo.path || "");
  $("key-path").title = keyInfo.path || "";
}

function showChatApi(api) {
  $("chat-api").hidden = !api;
  if (!api) return;
  const state = api.model ? "ready" : api.checked ? "failed" : "loading";
  status("chat-api-state", state, { ready: "Ready", failed: "Unavailable", loading: "Checking" }[state]);
  put("chat-api-route", "POST " + new URL(api.base_url).pathname + "/chat/completions");
  for (const [id, value] of [["chat-api-url", api.base_url], ["chat-api-model", api.model || "–"]]) {
    if ($(id).value !== value) $(id).value = value;
  }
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

function showError(error) {
  $("form-error").hidden = !error;
  put("form-error", error?.message || "");
}

function showAuthGate(show) {
  $("auth-gate").hidden = !show;
  if (show) {
    polling = false;
    if (pollTimer) clearTimeout(pollTimer);
    $("auth-key").focus();
  }
}

async function loadModels() {
  $("refresh").disabled = true;
  try {
    const selected = $("model").value;
    models = await request("/dashboard/api/models");
    const prompt = models.length ? "Choose a model" : "No GGUF models found";
    const entries = models.map(({ id, name, folder, bytes }) => {
      const description = folder === "." ? name : folder + " / " + name;
      const size = bytes < 1024 ** 3 ? reading(bytes / 1024 ** 2, " MiB", 1) : gib(bytes, 2);
      return new Option(description + " · " + size, id);
    });
    $("model").replaceChildren(new Option(prompt, ""), ...entries);
    if (models.some(({ id }) => id === selected)) {
      $("model").value = selected;
    } else if (models.length === 1) {
      $("model").value = models[0].id;
    }
    showError(null);
  } catch (error) {
    if (error.status === 401) {
      showAuthGate(true);
      return;
    }
    showError(error);
  } finally {
    $("refresh").disabled = false;
    updateControls();
  }
}

async function poll() {
  if (!polling) return;
  const current = revision;
  try {
    const data = await request("/dashboard/api/live");
    const fresh = Date.now() - data.updated * 1000 < 8000;
    const reconnected = fresh && !connected;
    connected = fresh;
    status("connection", fresh ? "ready" : "failed", fresh ? "Live" : "Delayed");
    telemetry = data;
    hardware(data);
    showChatApi(data.chat_api);
    showKeyInfo(data.key);
    if (current === revision && !pending) showRunner(data.runner);
    showContextStrip(data.context);
    if (reconnected && models.length === 0 && !$("refresh").disabled) loadModels();
  } catch (error) {
    if (error.status === 401) {
      showAuthGate(true);
      return;
    }
    connected = false;
    status("connection", "failed", "Disconnected");
    updateControls();
  } finally {
    if (polling) pollTimer = setTimeout(poll, 2000);
  }
}

async function action(url, body) {
  if (pending) return;
  revision++;
  pending = true;
  updateControls();
  showError(null);
  try {
    showRunner(await request(url, body));
  } catch (error) {
    if (error.status === 401) {
      showAuthGate(true);
      return;
    }
    showError(error);
  } finally {
    revision++;
    pending = false;
    updateControls();
  }
}

async function initAuthAndStart() {
  try {
    const auth = await request("/dashboard/api/auth");
    if (auth.auth_required && !auth.authenticated) {
      showAuthGate(true);
      return;
    }
  } catch {
    // Proceed to poll; error state will surface cleanly
  }
  showAuthGate(false);
  polling = true;
  await loadModels();
  poll();
}

$("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("auth-error").hidden = true;
  $("auth-submit").disabled = true;
  try {
    await request("/dashboard/api/auth", { key: $("auth-key").value });
    $("auth-key").value = "";
    const next = new URLSearchParams(location.search).get("next");
    if (next && next.startsWith("/") && !next.startsWith("//")) {
      location.assign(next);
      return;
    }
    showAuthGate(false);
    polling = true;
    await loadModels();
    poll();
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

$("launch").addEventListener("submit", (event) => {
  event.preventDefault();
  const preset = $("preset-field").hidden ? "" : $("preset").value;
  const parallel = preset ? ($("preset-parallel").valueAsNumber || 1) : ($("parallel").valueAsNumber || 1);
  action("/dashboard/api/start", {
    model: $("model").value,
    preset,
    context: $("context").valueAsNumber,
    threads: $("threads").valueAsNumber,
    layers: $("layers").valueAsNumber,
    parallel,
  });
});

$("stop").addEventListener("click", () => action("/dashboard/api/stop", {}));
$("refresh").addEventListener("click", loadModels);
$("model").addEventListener("change", updateControls);
$("layers").addEventListener("input", updateControls);
$("preset").addEventListener("change", updateControls);
$("preset-parallel").addEventListener("input", updateControls);

$("quick-clear-ctx").addEventListener("click", async () => {
  $("quick-clear-ctx").disabled = true;
  try {
    const res = await request("/dashboard/api/slots/clear-all", {});
    if (res.context) showContextStrip(res.context);
  } catch (error) {
    showError(error);
  }
});

async function updateApiKey(payload) {
  $("key-error").hidden = true;
  $("save-key-btn").disabled = true;
  $("gen-key-btn").disabled = true;
  try {
    const res = await request("/dashboard/api/key", payload);
    $("new-key").value = "";
    showKeyInfo(res);
    put("key-reveal-val", res.key);
    $("key-reveal").hidden = false;
  } catch (error) {
    $("key-error").hidden = false;
    put("key-error", error.message || "Could not update API key.");
  } finally {
    $("save-key-btn").disabled = false;
    $("gen-key-btn").disabled = false;
  }
}

$("key-form").addEventListener("submit", (event) => {
  event.preventDefault();
  updateApiKey({ key: $("new-key").value });
});

$("gen-key-btn").addEventListener("click", () => {
  updateApiKey({ generate: true });
});

for (const btn of document.querySelectorAll(".copy-btn")) {
  btn.addEventListener("click", async () => {
    const target = $(btn.dataset.copy);
    if (!target) return;
    try {
      await navigator.clipboard.writeText(target.textContent.trim());
      const orig = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => { btn.textContent = orig; }, 1400);
    } catch {}
  });
}

for (const id of ["chat-api-url", "chat-api-model"]) {
  $(id).addEventListener("focus", (event) => event.currentTarget.select());
}

const resize = new ResizeObserver(() => charts.forEach(draw));
for (const chart of charts) resize.observe(chart);

initAuthAndStart();
