// Interactive BlooDB Browser Playground (Plan A: 100% Client-Side WebAssembly in Web Worker).
// Supports configurable WASM asset URL and Plan C pre-executed static fallback if unavailable.

import { PLAYGROUND_PRESETS } from "./presets.mjs";
import { PRESET_FALLBACK_STEPS } from "./preset_fallbacks.mjs";
import {
  formatJsonPreservingNumbers,
  parseJsonForDisplay,
  splitTopLevelCommands,
} from "./json_exact.mjs";

const DEFAULT_WASM_URL = "./wasm/bloodb.wasm";
const PRE_EXECUTED_HEADER = "// [Pre-executed static snapshot — live bloodb.wasm unavailable]\n";

function resolveWasmUrl() {
  try {
    const params = new URLSearchParams(window.location.search);
    const qUrl = params.get("wasmUrl");
    if (qUrl) {
      const parsed = new URL(qUrl, window.location.href);
      if (parsed.protocol === "https:" || parsed.protocol === "http:") {
        return parsed.href;
      }
    }
  } catch {
    /* ignore malformed query override */
  }
  if (typeof window.BLOODB_WASM_URL === "string" && window.BLOODB_WASM_URL.trim()) {
    return new URL(window.BLOODB_WASM_URL.trim(), window.location.href).href;
  }
  const meta = document.querySelector('meta[name="bloodb-wasm-url"]');
  if (meta && meta.content && meta.content.trim()) {
    return new URL(meta.content.trim(), window.location.href).href;
  }
  return new URL(DEFAULT_WASM_URL, window.location.href).href;
}

function stringifySafe(val) {
  return JSON.stringify(val, (_k, v) => (typeof v === "bigint" ? v.toString() : v));
}

function summarizeValue(val) {
  if (val === null || val === undefined) return "null";
  if (typeof val === "bigint") return val.toString();
  if (typeof val === "boolean" || typeof val === "number") return String(val);
  if (typeof val === "string") return val;
  if (Array.isArray(val)) {
    if (val.length > 6 && typeof val[0] === "number") {
      return `[${val.slice(0, 3).join(", ")}, … (${val.length}d)]`;
    }
    return stringifySafe(val);
  }
  if (typeof val === "object") {
    if ("$oid" in val) return `ObjectId("${val.$oid}")`;
    if ("$numberLong" in val) return String(val.$numberLong);
    if ("$numberDecimal" in val) return `Decimal128("${val.$numberDecimal}")`;
    if ("$date" in val) {
      const d = new Date(Number(val.$date));
      return Number.isNaN(d.getTime()) ? stringifySafe(val) : d.toISOString();
    }
    if ("$binary" in val) {
      const sub = val.$binary && val.$binary.subType ? val.$binary.subType : "00";
      const b64 = val.$binary && val.$binary.base64 ? val.$binary.base64 : "";
      return `Binary(subType=${sub}, ${b64.slice(0, 12)}…)`;
    }
    return stringifySafe(val);
  }
  return String(val);
}

function extractTableRows(body) {
  if (!body || typeof body !== "object") return null;
  const res = body.result && typeof body.result === "object" ? body.result : body;
  if (Array.isArray(res.documents)) return res.documents;
  if (Array.isArray(res.indexes)) return res.indexes;
  if (Array.isArray(res.collections)) return res.collections;
  if (Array.isArray(res)) return res;
  if (res && typeof res === "object") {
    return [res];
  }
  return null;
}

function getDisplayBody(stepResult) {
  if (!stepResult) return null;
  if (typeof stepResult.bodyText === "string" && stepResult.bodyText.trim()) {
    try {
      return parseJsonForDisplay(stepResult.bodyText);
    } catch {
      /* fall back to parsed body object if bodyText is not JSON */
    }
  }
  return stepResult.body || null;
}

function renderTableInto(container, stepResult) {
  container.textContent = "";
  const rows = extractTableRows(getDisplayBody(stepResult));
  if (!rows || rows.length === 0) {
    const p = document.createElement("p");
    p.className = "kpi-sub";
    p.textContent = "No tabular rows returned for this step. Switch to JSON view to inspect the raw envelope.";
    container.appendChild(p);
    return;
  }

  const colSet = new Set();
  for (const row of rows) {
    if (row && typeof row === "object" && !Array.isArray(row)) {
      for (const k of Object.keys(row)) colSet.add(k);
    } else {
      colSet.add("value");
    }
  }
  const cols = Array.from(colSet);

  const wrap = document.createElement("div");
  wrap.className = "table-wrap";
  const table = document.createElement("table");
  table.setAttribute("aria-label", "Playground query result table");

  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const col of cols) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = col;
    headRow.appendChild(th);
  }
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  for (const row of rows) {
    const tr = document.createElement("tr");
    for (const col of cols) {
      const td = document.createElement("td");
      const val = row && typeof row === "object" && !Array.isArray(row) ? row[col] : row;
      td.textContent = summarizeValue(val);
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  container.appendChild(wrap);
}

export function initPlayground() {
  const presetsEl = document.getElementById("pg-presets");
  const descEl = document.getElementById("pg-preset-desc");
  const editorEl = document.getElementById("pg-editor");
  const runBtn = document.getElementById("pg-run-btn");
  const formatBtn = document.getElementById("pg-format-btn");
  const resetBtn = document.getElementById("pg-reset-btn");
  const statusDot = document.getElementById("pg-status-dot");
  const statusText = document.getElementById("pg-status-text");
  const timingBadge = document.getElementById("pg-timing");
  const fallbackBanner = document.getElementById("pg-fallback-banner");
  const stepsEl = document.getElementById("pg-steps");
  const jsonTab = document.getElementById("pg-tab-json");
  const tableTab = document.getElementById("pg-tab-table");
  const jsonPanel = document.getElementById("pg-panel-json");
  const tablePanel = document.getElementById("pg-panel-table");
  const jsonPre = document.getElementById("pg-json-output");
  const liveRegion = document.getElementById("pg-live-region");

  if (!presetsEl || !editorEl || !runBtn) return;

  let worker = null;
  let reqCounter = 1;
  const pending = new Map();
  let wasmReady = false;
  let wasmFallback = false;
  let activePresetId = PLAYGROUND_PRESETS[0].id;
  let lastSteps = [];
  let selectedStepIndex = 0;
  let batchQueue = Promise.resolve();
  let inFlightCount = 0;
  let latestBatchId = 0;

  function announce(msg) {
    if (liveRegion) liveRegion.textContent = msg;
  }

  function setStatus(kind, text) {
    statusDot.className = `status-dot ${kind}`;
    statusText.textContent = text;
  }

  function syncControlState() {
    const busy = inFlightCount > 0;
    runBtn.disabled = !wasmReady || busy;
    resetBtn.disabled = !wasmReady || busy;
  }

  function enqueueBatch(taskFn) {
    inFlightCount += 1;
    syncControlState();
    const run = batchQueue.then(async () => {
      try {
        return await taskFn();
      } finally {
        inFlightCount = Math.max(0, inFlightCount - 1);
        syncControlState();
      }
    });
    batchQueue = run.catch(() => {});
    return run;
  }

  function postWorker(payload) {
    return new Promise((resolve, reject) => {
      if (!worker) {
        reject(new Error("Web Worker is not running"));
        return;
      }
      const id = reqCounter++;
      pending.set(id, { resolve, reject });
      worker.postMessage({ id, ...payload });
    });
  }

  function formatStepJson(step) {
    if (typeof step.bodyText === "string" && step.bodyText.length > 0) {
      try {
        return formatJsonPreservingNumbers(step.bodyText, 2);
      } catch {
        return step.bodyText;
      }
    }
    if (step.body !== null && step.body !== undefined) {
      return JSON.stringify(step.body, null, 2);
    }
    return "";
  }

  function renderOutput() {
    stepsEl.textContent = "";
    if (!lastSteps.length) {
      jsonPre.textContent = wasmFallback
        ? `${PRE_EXECUTED_HEADER}// Select a preset above to inspect pre-executed results.`
        : "// Press Run (Ctrl+Enter) to execute commands in bloodb.wasm";
      tablePanel.textContent = "";
      return;
    }

    if (selectedStepIndex >= lastSteps.length) {
      selectedStepIndex = lastSteps.length - 1;
    }

    lastSteps.forEach((step, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "step-chip";
      btn.setAttribute("aria-pressed", String(idx === selectedStepIndex));
      const okMark = step.ok ? "OK" : `HTTP ${step.status}`;
      const suffix = step.preExecuted ? "pre-executed" : `${step.elapsedMs.toFixed(2)} ms`;
      btn.textContent = `#${idx + 1} ${step.action} · ${okMark} (${suffix})`;
      btn.addEventListener("click", () => {
        selectedStepIndex = idx;
        renderOutput();
      });
      stepsEl.appendChild(btn);
    });

    const current = lastSteps[selectedStepIndex];
    const formatted = formatStepJson(current);
    jsonPre.textContent = current.preExecuted ? `${PRE_EXECUTED_HEADER}${formatted}` : formatted;
    renderTableInto(tablePanel, current);
  }

  function showFallbackPreset(presetId) {
    const preset = PLAYGROUND_PRESETS.find((p) => p.id === presetId) || PLAYGROUND_PRESETS[0];
    const fallbackSteps = PRESET_FALLBACK_STEPS[preset.id] || [];
    lastSteps = fallbackSteps.map((step) => ({
      ...step,
      elapsedMs: 0,
      preExecuted: true,
    }));
    selectedStepIndex = lastSteps.length > 0 ? lastSteps.length - 1 : 0;
    renderOutput();
    timingBadge.textContent = `Pre-executed · ${lastSteps.length} step${lastSteps.length === 1 ? "" : "s"} (read-only)`;
    announce(
      `Showing pre-executed static results for ${preset.label} (${lastSteps.length} steps). Live custom execution is disabled.`
    );
  }

  function enterStaticFallback(statusLabel, detailText) {
    wasmFallback = true;
    wasmReady = false;
    setStatus("fallback", statusLabel);
    fallbackBanner.classList.remove("hidden");
    const detail = document.getElementById("pg-fallback-detail");
    if (detail) {
      detail.textContent = detailText;
    }
    syncControlState();
    showFallbackPreset(activePresetId);
  }

  function selectPreset(presetId, { autoRun = false } = {}) {
    const preset = PLAYGROUND_PRESETS.find((p) => p.id === presetId) || PLAYGROUND_PRESETS[0];
    activePresetId = preset.id;
    descEl.textContent = preset.shortDesc;
    editorEl.value = JSON.stringify(preset.commands, null, 2);

    for (const btn of presetsEl.querySelectorAll(".preset-btn")) {
      btn.setAttribute("aria-pressed", String(btn.dataset.presetId === preset.id));
    }

    if (wasmFallback) {
      showFallbackPreset(preset.id);
      return;
    }

    if (autoRun && wasmReady) {
      void runCommands({ resetFirst: true, rawInput: editorEl.value });
    }
  }

  function resolveStepOk(res) {
    if (res.status !== 200) return false;
    if (res.body && typeof res.body === "object") {
      return Boolean(res.body.ok);
    }
    if (typeof res.bodyText === "string" && res.bodyText.trim()) {
      try {
        const parsed = JSON.parse(res.bodyText);
        return Boolean(parsed && parsed.ok);
      } catch {
        return false;
      }
    }
    return false;
  }

  async function runCommands({ resetFirst = false, rawInput = null } = {}) {
    if (!wasmReady) {
      if (wasmFallback) {
        announce("Live WebAssembly engine is unavailable; custom execution is disabled in static preview mode.");
      }
      return;
    }

    const sourceText = rawInput !== null ? rawInput : editorEl.value;
    let commands;
    try {
      commands = splitTopLevelCommands(sourceText);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      lastSteps = [
        {
          action: "parseError",
          status: 400,
          ok: false,
          elapsedMs: 0,
          body: { ok: false, error: "Invalid JSON in editor", detail: msg },
          bodyText: "",
        },
      ];
      selectedStepIndex = 0;
      renderOutput();
      timingBadge.textContent = "Parse error";
      announce(`Invalid JSON in editor: ${msg}`);
      return;
    }

    if (commands.length === 0) {
      announce("Command list is empty.");
      return;
    }

    const myBatchId = ++latestBatchId;

    return enqueueBatch(async () => {
      const t0 = performance.now();
      const results = [];

      try {
        if (resetFirst) {
          await postWorker({ type: "reset" });
        }
        for (const cmd of commands) {
          const res = await postWorker({ type: "exec", request: cmd.rawJson });
          results.push({
            action: cmd.action,
            status: res.status,
            ok: resolveStepOk(res),
            elapsedMs: typeof res.elapsedMs === "number" ? res.elapsedMs : 0,
            body: res.body || null,
            bodyText: typeof res.bodyText === "string" ? res.bodyText : "",
          });
        }
        const totalMs = performance.now() - t0;
        if (myBatchId === latestBatchId) {
          lastSteps = results;
          selectedStepIndex = results.length - 1;
          renderOutput();
          const passedCount = results.filter((r) => r.ok).length;
          timingBadge.textContent = `${results.length} step${results.length === 1 ? "" : "s"} · ${totalMs.toFixed(2)} ms`;
          announce(
            `Executed ${results.length} command${results.length === 1 ? "" : "s"} (${passedCount}/${results.length} OK) in ${totalMs.toFixed(2)} ms.`
          );
        }
      } catch (err) {
        if (myBatchId === latestBatchId) {
          const msg = err instanceof Error ? err.message : String(err);
          lastSteps = [
            {
              action: "workerError",
              status: 500,
              ok: false,
              elapsedMs: 0,
              body: { ok: false, error: msg },
              bodyText: "",
            },
          ];
          selectedStepIndex = 0;
          renderOutput();
          timingBadge.textContent = "Error";
          announce(`Execution error: ${msg}`);
        }
      }
    });
  }

  async function resetSession() {
    if (!wasmReady || inFlightCount > 0 || resetBtn.disabled) return;
    const myBatchId = ++latestBatchId;

    return enqueueBatch(async () => {
      try {
        const res = await postWorker({ type: "reset" });
        if (myBatchId === latestBatchId) {
          lastSteps = [];
          selectedStepIndex = 0;
          renderOutput();
          const resetMs = typeof res.resetMs === "number" ? res.resetMs : 0;
          timingBadge.textContent = `Reset in ${resetMs.toFixed(2)} ms`;
          announce(`In-memory WASM session reset cleanly in ${resetMs.toFixed(2)} ms.`);
        }
      } catch (err) {
        if (myBatchId === latestBatchId) {
          const msg = err instanceof Error ? err.message : String(err);
          announce(`Reset failed: ${msg}`);
        }
      }
    });
  }

  // Render preset buttons
  for (const preset of PLAYGROUND_PRESETS) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "preset-btn";
    btn.dataset.presetId = preset.id;
    btn.setAttribute("aria-pressed", String(preset.id === activePresetId));
    btn.textContent = preset.label;
    btn.addEventListener("click", () => selectPreset(preset.id, { autoRun: true }));
    presetsEl.appendChild(btn);
  }
  selectPreset(activePresetId, { autoRun: false });

  // Wire buttons & shortcuts
  runBtn.addEventListener("click", () => {
    if (!wasmReady || inFlightCount > 0 || runBtn.disabled) return;
    void runCommands({ resetFirst: false });
  });
  resetBtn.addEventListener("click", () => void resetSession());
  formatBtn.addEventListener("click", () => {
    try {
      editorEl.value = formatJsonPreservingNumbers(editorEl.value, 2);
      announce("Formatted JSON commands.");
    } catch {
      announce("Cannot format: editor contains invalid JSON.");
    }
  });
  editorEl.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
      ev.preventDefault();
      if (wasmFallback) {
        announce("Live WebAssembly engine is unavailable; custom execution is disabled in static preview mode.");
        return;
      }
      if (!wasmReady || inFlightCount > 0 || runBtn.disabled) {
        return;
      }
      void runCommands({ resetFirst: false });
    }
  });

  // Output view tabs (JSON / Table)
  function switchOutputView(mode) {
    const isJson = mode === "json";
    jsonTab.setAttribute("aria-selected", String(isJson));
    tableTab.setAttribute("aria-selected", String(!isJson));
    jsonPanel.classList.toggle("hidden", !isJson);
    tablePanel.classList.toggle("hidden", isJson);
  }
  jsonTab.addEventListener("click", () => switchOutputView("json"));
  tableTab.addEventListener("click", () => switchOutputView("table"));

  // Boot Plan A WebAssembly Worker
  async function bootWasm() {
    if (typeof WebAssembly === "undefined" || typeof Worker === "undefined") {
      enterStaticFallback(
        "Static Preview · Pre-Executed Results (WebAssembly unavailable)",
        "Live WebAssembly execution is unavailable in this browser. Showing clearly labeled pre-executed preset results; custom command execution is disabled."
      );
      return;
    }

    const wasmUrl = resolveWasmUrl();
    setStatus("", "Loading bloodb.wasm in Web Worker…");

    try {
      worker = new Worker(new URL("./playground_worker.mjs", import.meta.url), { type: "module" });
      worker.onmessage = (event) => {
        const msg = event.data || {};
        const waiter = pending.get(msg.id);
        if (!waiter) return;
        pending.delete(msg.id);
        if (msg.ok) {
          waiter.resolve(msg);
        } else {
          waiter.reject(new Error(msg.error || "Worker error"));
        }
      };
      worker.onerror = (ev) => {
        for (const [, waiter] of pending) {
          waiter.reject(new Error(ev.message || "Worker crashed"));
        }
        pending.clear();
      };

      const initRes = await postWorker({ type: "init", wasmUrl, deterministic: false });
      wasmReady = true;
      setStatus("ready", `Live WASM · Ready (${initRes.initMs.toFixed(1)} ms cold init)`);
      syncControlState();
      // Auto-run the initial active preset so visitors see live output immediately.
      await runCommands({ resetFirst: false, rawInput: editorEl.value });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      enterStaticFallback(
        "Static Preview · Pre-Executed Results (bloodb.wasm unavailable)",
        `Could not initialize WASM engine (${msg}). Showing clearly labeled pre-executed preset results; custom command execution is disabled. Build and stage bloodb.wasm via python3 scripts/build_site.py sync --build-wasm or configure ?wasmUrl=...`
      );
    }
  }

  void bootWasm();
}
