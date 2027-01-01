// Interactive BlooDB Browser Playground — 100% client-side WebAssembly inside a Web Worker.
// Preserves configurable WASM URL resolution, atomic serialized batching, exact 64-bit
// integer preservation, and read-only pre-executed fallback when WebAssembly is unavailable.

import { PLAYGROUND_PRESETS } from "./presets.mjs";
import { PRESET_FALLBACK_STEPS } from "./preset_fallbacks.mjs";
import {
  formatJsonPreservingNumbers,
  parseJsonForDisplay,
  splitTopLevelCommands,
} from "./json_exact.mjs";

const DEFAULT_WASM_URL = "./wasm/bloodb.wasm";
const PRE_EXECUTED_HEADER = "// [Pre-executed static snapshot — live WebAssembly unavailable]\n";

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
  if (typeof val === "boolean") return String(val);
  if (typeof val === "number") {
    return Number.isInteger(val) ? String(val) : Number(val.toFixed(4)).toString();
  }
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

function getResultPayload(body) {
  if (!body || typeof body !== "object") return null;
  return body.result && typeof body.result === "object" ? body.result : body;
}

function extractFacetGroups(docs) {
  if (!Array.isArray(docs) || docs.length !== 1) return null;
  const doc = docs[0];
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return null;
  const keys = Object.keys(doc);
  if (keys.length === 0) return null;
  const allArraysOfObjects = keys.every(
    (k) =>
      Array.isArray(doc[k]) &&
      doc[k].every((item) => item && typeof item === "object" && !Array.isArray(item))
  );
  return allArraysOfObjects ? keys.map((k) => ({ name: k, rows: doc[k] })) : null;
}

function buildRowsTable(rows, ariaLabel) {
  const colSet = new Set();
  for (const row of rows) {
    if (row && typeof row === "object" && !Array.isArray(row)) {
      for (const k of Object.keys(row)) colSet.add(k);
    } else {
      colSet.add("value");
    }
  }
  const cols = Array.from(colSet);

  // Compute max real score/similarity per column for proportional mini-bars
  const maxByScoreCol = new Map();
  for (const col of cols) {
    if (col === "score" || col === "similarity") {
      let maxVal = 0;
      for (const row of rows) {
        const v = row && typeof row === "object" ? row[col] : null;
        if (typeof v === "number" && Number.isFinite(v) && v > maxVal) {
          maxVal = v;
        }
      }
      if (maxVal > 0) maxByScoreCol.set(col, col === "similarity" ? Math.max(1, maxVal) : maxVal);
    }
  }

  const wrap = document.createElement("div");
  wrap.className = "table-wrap";
  const table = document.createElement("table");
  table.setAttribute("aria-label", ariaLabel);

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
      if (maxByScoreCol.has(col) && typeof val === "number" && Number.isFinite(val)) {
        const cell = document.createElement("span");
        cell.className = "score-cell";
        const num = document.createElement("span");
        num.textContent = val.toFixed(3);
        const track = document.createElement("span");
        track.className = "score-mini-track";
        track.setAttribute("aria-hidden", "true");
        const fill = document.createElement("span");
        fill.className = "score-mini-fill";
        const pct = Math.max(0, Math.min(100, (val / maxByScoreCol.get(col)) * 100));
        fill.style.width = `${pct.toFixed(1)}%`;
        track.appendChild(fill);
        cell.append(num, track);
        td.appendChild(cell);
      } else {
        td.textContent = summarizeValue(val);
      }
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  return wrap;
}

function renderKeyValueTable(obj, ariaLabel) {
  const entries = Object.entries(obj).filter(([, v]) => v !== undefined);
  const wrap = document.createElement("div");
  wrap.className = "table-wrap";
  const table = document.createElement("table");
  table.setAttribute("aria-label", ariaLabel);

  const thead = document.createElement("thead");
  const hr = document.createElement("tr");
  for (const title of ["Field", "Value"]) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = title;
    hr.appendChild(th);
  }
  thead.appendChild(hr);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  for (const [key, val] of entries) {
    const tr = document.createElement("tr");
    const th = document.createElement("th");
    th.scope = "row";
    th.textContent = key;
    const td = document.createElement("td");
    td.textContent = summarizeValue(val);
    tr.append(th, td);
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  return wrap;
}

function renderErrorBox(container, stepResult, body) {
  const box = document.createElement("div");
  box.className = "pg-error-box";
  box.setAttribute("role", "alert");

  const title = document.createElement("p");
  title.className = "pg-error-title";
  const code = body && body.code !== undefined ? ` (code ${body.code})` : "";
  title.textContent =
    stepResult.action === "parseError"
      ? "JSON syntax error"
      : `Command '${stepResult.action}' failed · HTTP ${stepResult.status}${code}`;

  const detail = document.createElement("p");
  detail.className = "pg-error-detail";
  if (body && typeof body === "object") {
    const msgParts = [];
    if (body.error) msgParts.push(String(body.error));
    if (body.message && body.message !== body.error) msgParts.push(String(body.message));
    if (body.detail) msgParts.push(String(body.detail));
    detail.textContent = msgParts.length ? msgParts.join(" — ") : stringifySafe(body);
  } else {
    detail.textContent = stepResult.bodyText || "Command returned an error response.";
  }

  box.append(title, detail);
  container.appendChild(box);
}

function renderTableInto(container, stepResult) {
  container.textContent = "";
  const body = getDisplayBody(stepResult);

  if (!stepResult.ok) {
    renderErrorBox(container, stepResult, body);
    return;
  }

  const res = getResultPayload(body);
  if (!res || typeof res !== "object") {
    const p = document.createElement("p");
    p.className = "pg-empty";
    p.textContent = "No tabular result returned for this step. Switch to JSON to inspect the raw response.";
    container.appendChild(p);
    return;
  }

  // Handle $facet results (object whose keys are arrays of documents) cleanly
  if (Array.isArray(res.documents)) {
    const facets = stepResult.action === "aggregate" && stepResult.pipelineStages?.at(-1) === "$facet"
      ? extractFacetGroups(res.documents)
      : null;
    if (facets) {
      for (const group of facets) {
        const heading = document.createElement("div");
        heading.className = "pg-subtable-title";
        heading.textContent = `${group.name} (${group.rows.length})`;
        container.appendChild(heading);
        if (group.rows.length > 0) {
          container.appendChild(buildRowsTable(group.rows, `${group.name} facet results`));
        } else {
          const empty = document.createElement("p");
          empty.className = "pg-empty";
          empty.textContent = "0 documents";
          container.appendChild(empty);
        }
      }
      return;
    }

    if (res.documents.length === 0) {
      const p = document.createElement("p");
      p.className = "pg-empty";
      p.textContent = "0 matching documents returned.";
      container.appendChild(p);
      return;
    }
    container.appendChild(buildRowsTable(res.documents, "Query result documents"));
    return;
  }

  if (Array.isArray(res.indexes)) {
    container.appendChild(buildRowsTable(res.indexes, "Collection indexes"));
    return;
  }

  if (Array.isArray(res.collections)) {
    container.appendChild(buildRowsTable(res.collections, "Collections"));
    return;
  }

  if (Array.isArray(res)) {
    if (res.length === 0) {
      const p = document.createElement("p");
      p.className = "pg-empty";
      p.textContent = "Empty array returned.";
      container.appendChild(p);
      return;
    }
    container.appendChild(buildRowsTable(res, "Result list"));
    return;
  }

  container.appendChild(renderKeyValueTable(res, "Command summary"));
}

/**
 * Extract a concise, strictly factual summary for a step chip from actual response fields.
 */
function summarizeStepOutcome(step) {
  if (!step.ok) return `Err ${step.status}`;
  const body = getDisplayBody(step);
  const res = getResultPayload(body);
  if (!res || typeof res !== "object") return "OK";

  if (typeof res.insertedCount === "number" || typeof res.insertedCount === "bigint") {
    return `+${res.insertedCount} inserted`;
  }
  if (typeof res.modifiedCount === "number" || typeof res.modifiedCount === "bigint") {
    return `~${res.modifiedCount} modified`;
  }
  if (typeof res.deletedCount === "number" || typeof res.deletedCount === "bigint") {
    return `-${res.deletedCount} deleted`;
  }
  if (typeof res.count === "number" || typeof res.count === "bigint") {
    return `count: ${res.count}`;
  }
  if (Array.isArray(res.documents)) {
    return `${res.documents.length} doc${res.documents.length === 1 ? "" : "s"}`;
  }
  if (Array.isArray(res.indexes)) {
    return `${res.indexes.length} index${res.indexes.length === 1 ? "" : "es"}`;
  }
  if (typeof res.created === "string") {
    return `created`;
  }
  if (typeof res.plan === "string") {
    return res.plan.startsWith("IXSCAN") ? "IXSCAN" : res.plan;
  }
  return "OK";
}

/**
 * Render strictly real engine telemetry (query plan, examined counts, mutation counts,
 * or executed pipeline stage names) without inventing or guessing internal state.
 */
function renderStepInsight(insightEl, step) {
  if (!insightEl) return;
  insightEl.textContent = "";

  if (!step || !step.ok) {
    insightEl.classList.add("hidden");
    return;
  }

  const body = getDisplayBody(step);
  const res = getResultPayload(body);
  if (!res || typeof res !== "object") {
    insightEl.classList.add("hidden");
    return;
  }

  const items = [];
  const stats = res.stats && typeof res.stats === "object" ? res.stats : res;
  const plan = typeof stats.plan === "string" ? stats.plan : typeof res.plan === "string" ? res.plan : null;

  if (plan) {
    const span = document.createElement("span");
    const isIx = plan.startsWith("IXSCAN");
    const isColl = plan === "COLLSCAN";
    const cls = isIx ? "insight-tag insight-tag-ixscan" : isColl ? "insight-tag insight-tag-collscan" : "insight-tag insight-tag-accent";
    span.appendChild(document.createTextNode("Plan: "));
    const strong = document.createElement("span");
    strong.className = cls;
    strong.textContent = plan;
    span.appendChild(strong);
    items.push(span);
  }

  if (stats && typeof stats.keysExamined === "number") {
    const span = document.createElement("span");
    span.textContent = `keysExamined: ${stats.keysExamined}`;
    items.push(span);
  }
  if (stats && typeof stats.docsExamined === "number") {
    const span = document.createElement("span");
    span.textContent = `docsExamined: ${stats.docsExamined}`;
    items.push(span);
  }
  if (stats && typeof stats.nReturned === "number") {
    const span = document.createElement("span");
    span.textContent = `nReturned: ${stats.nReturned}`;
    items.push(span);
  }

  if (typeof res.insertedCount === "number" || typeof res.insertedCount === "bigint") {
    const span = document.createElement("span");
    const tag = document.createElement("span");
    tag.className = "insight-tag";
    tag.textContent = `+${res.insertedCount} inserted`;
    span.appendChild(tag);
    items.push(span);
  }
  if (typeof res.matchedCount === "number" || typeof res.matchedCount === "bigint") {
    const span = document.createElement("span");
    span.textContent = `matched: ${res.matchedCount} · modified: ${res.modifiedCount ?? 0}`;
    items.push(span);
  }
  if (typeof res.deletedCount === "number" || typeof res.deletedCount === "bigint") {
    const span = document.createElement("span");
    const tag = document.createElement("span");
    tag.className = "insight-tag insight-tag-accent";
    tag.textContent = `-${res.deletedCount} deleted`;
    span.appendChild(tag);
    items.push(span);
  }
  if (typeof res.lsn === "number" || typeof res.lsn === "bigint") {
    const span = document.createElement("span");
    span.textContent = `LSN ${res.lsn}`;
    items.push(span);
  }

  // If this step was an aggregation command with a parsed pipeline, show actual stage sequence
  if (Array.isArray(step.pipelineStages) && step.pipelineStages.length > 0) {
    const wrap = document.createElement("div");
    wrap.className = "insight-stages";
    const lbl = document.createElement("span");
    lbl.textContent = "Stages:";
    wrap.appendChild(lbl);
    step.pipelineStages.forEach((stageName, i) => {
      if (i > 0) {
        const arrow = document.createElement("span");
        arrow.setAttribute("aria-hidden", "true");
        arrow.textContent = "→";
        wrap.appendChild(arrow);
      }
      const tok = document.createElement("span");
      tok.className = "stage-token";
      tok.textContent = stageName;
      wrap.appendChild(tok);
    });
    items.push(wrap);
  }

  if (items.length === 0) {
    insightEl.classList.add("hidden");
    return;
  }

  for (const el of items) {
    insightEl.appendChild(el);
  }
  insightEl.classList.remove("hidden");
}

function extractPipelineStageNames(rawJson) {
  try {
    const parsed = JSON.parse(rawJson);
    if (parsed && parsed.action === "aggregate" && Array.isArray(parsed.pipeline)) {
      return parsed.pipeline
        .map((st) => (st && typeof st === "object" ? Object.keys(st)[0] : null))
        .filter(Boolean);
    }
  } catch {
    /* ignore */
  }
  return null;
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
  const timingEl = document.getElementById("pg-timing");
  const fallbackBanner = document.getElementById("pg-fallback-banner");
  const stepsEl = document.getElementById("pg-steps");
  const insightEl = document.getElementById("pg-insight");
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
    statusText.dataset.engineState = kind || "loading";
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
        : "// Press Run (Ctrl+Enter) to execute commands locally.";
      tablePanel.textContent = "";
      const emptyP = document.createElement("p");
      emptyP.className = "pg-empty";
      emptyP.textContent = wasmFallback
        ? "Select a preset above to view pre-executed results."
        : "Press Run (Ctrl+Enter) to execute commands.";
      tablePanel.appendChild(emptyP);
      if (insightEl) insightEl.classList.add("hidden");
      return;
    }

    if (selectedStepIndex >= lastSteps.length) {
      selectedStepIndex = lastSteps.length - 1;
    }

    lastSteps.forEach((step, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = step.ok ? "step-chip" : "step-chip step-chip-err";
      btn.dataset.stepOk = String(Boolean(step.ok));
      btn.setAttribute("aria-pressed", String(idx === selectedStepIndex));
      const outcome = summarizeStepOutcome(step);
      btn.textContent = `${idx + 1}. ${step.action} · ${outcome}`;
      btn.title = step.preExecuted
        ? `Step ${idx + 1}: ${step.action} (pre-executed)`
        : `Step ${idx + 1}: ${step.action} (${step.elapsedMs.toFixed(2)} ms)`;
      btn.addEventListener("click", () => {
        selectedStepIndex = idx;
        renderOutput();
      });
      stepsEl.appendChild(btn);
    });

    const current = lastSteps[selectedStepIndex];
    const formatted = formatStepJson(current);
    jsonPre.textContent = current.preExecuted ? `${PRE_EXECUTED_HEADER}${formatted}` : formatted;
    renderStepInsight(insightEl, current);
    renderTableInto(tablePanel, current);
  }

  function showFallbackPreset(presetId) {
    const preset = PLAYGROUND_PRESETS.find((p) => p.id === presetId) || PLAYGROUND_PRESETS[0];
    const fallbackSteps = PRESET_FALLBACK_STEPS[preset.id] || [];
    lastSteps = fallbackSteps.map((step, i) => {
      const cmdObj = preset.commands[i];
      const pipelineStages =
        cmdObj && cmdObj.action === "aggregate" && Array.isArray(cmdObj.pipeline)
          ? cmdObj.pipeline.map((st) => Object.keys(st)[0]).filter(Boolean)
          : null;
      return {
        ...step,
        elapsedMs: 0,
        preExecuted: true,
        pipelineStages,
      };
    });
    selectedStepIndex = lastSteps.length > 0 ? lastSteps.length - 1 : 0;
    renderOutput();
    timingEl.textContent = `Pre-executed · ${lastSteps.length} step${lastSteps.length === 1 ? "" : "s"}`;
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
      timingEl.textContent = "Parse error";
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
            pipelineStages: cmd.action === "aggregate" ? extractPipelineStageNames(cmd.rawJson) : null,
          });
        }
        const totalMs = performance.now() - t0;
        if (myBatchId === latestBatchId) {
          lastSteps = results;
          selectedStepIndex = results.length - 1;
          renderOutput();
          const passedCount = results.filter((r) => r.ok).length;
          timingEl.textContent = `${totalMs.toFixed(1)} ms`;
          announce(
            `Executed ${results.length} command${results.length === 1 ? "" : "s"} (${passedCount}/${results.length} OK) in ${totalMs.toFixed(1)} ms.`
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
          timingEl.textContent = "Error";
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
          timingEl.textContent = `Reset in ${resetMs.toFixed(1)} ms`;
          announce(`In-memory session reset in ${resetMs.toFixed(1)} ms.`);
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

  // Output view tabs (Table default / JSON) with keyboard arrow support
  function switchOutputView(mode) {
    const isTable = mode === "table";
    tableTab.setAttribute("aria-selected", String(isTable));
    jsonTab.setAttribute("aria-selected", String(!isTable));
    tableTab.tabIndex = isTable ? 0 : -1;
    jsonTab.tabIndex = isTable ? -1 : 0;
    tablePanel.classList.toggle("hidden", !isTable);
    jsonPanel.classList.toggle("hidden", isTable);
  }

  tableTab.addEventListener("click", () => switchOutputView("table"));
  jsonTab.addEventListener("click", () => switchOutputView("json"));
  const outputTabs = [
    { el: tableTab, mode: "table" },
    { el: jsonTab, mode: "json" },
  ];
  outputTabs.forEach((entry, idx) => {
    entry.el.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowRight" || ev.key === "ArrowLeft" || ev.key === "Home" || ev.key === "End") {
        ev.preventDefault();
        const nextIdx =
          ev.key === "Home" ? 0 : ev.key === "End" ? outputTabs.length - 1 : (idx + 1) % outputTabs.length;
        switchOutputView(outputTabs[nextIdx].mode);
        outputTabs[nextIdx].el.focus();
      }
    });
  });
  switchOutputView("table");

  // Boot local WebAssembly Web Worker
  async function bootWasm() {
    if (typeof WebAssembly === "undefined" || typeof Worker === "undefined") {
      enterStaticFallback(
        "Static preview (WebAssembly unavailable)",
        "Live WebAssembly execution is unavailable in this browser. Showing pre-executed results for each preset; custom execution is disabled."
      );
      return;
    }

    const wasmUrl = resolveWasmUrl();
    setStatus("", "Loading WebAssembly…");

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
      setStatus("ready", "Ready");
      statusText.title = `WebAssembly initialized in ${initRes.initMs.toFixed(1)} ms`;
      syncControlState();
      await runCommands({ resetFirst: false, rawInput: editorEl.value });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      enterStaticFallback(
        "Static preview (WASM unavailable)",
        `Could not load the local WebAssembly engine (${msg}). Showing pre-executed results for each preset; custom execution is disabled.`
      );
    }
  }

  void bootWasm();
}
