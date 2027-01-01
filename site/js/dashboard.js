// Data-driven Hero benchmark chart, tabbed Benchmarks section,
// progressive MongoDB Compatibility explorer, and dynamic metadata loader.
// Single Source of Truth:
//   - ./data/bench_summary.json
//   - ./data/compat_coverage.json
//   - ./data/site_meta.json

const STATUS_META = {
  supported_verified: { label: "Verified", symbol: "●", cls: "sym-verified" },
  supported_partial: { label: "Partial", symbol: "◐", cls: "sym-partial" },
  supported_http_only: { label: "HTTP / CLI", symbol: "↗", cls: "sym-http" },
  fail_closed_unsupported: { label: "Fail-Closed", symbol: "⊘", cls: "sym-failclosed" },
  unverified: { label: "Unverified", symbol: "○", cls: "sym-unverified" },
  not_implemented: { label: "Not Impl", symbol: "–", cls: "sym-notimpl" },
};

function fmtMs(val) {
  return `${Number(val).toFixed(1)} ms`;
}

function fmtRangeMs(stat) {
  return `${stat.median.toFixed(1)} ms (${stat.min.toFixed(1)}–${stat.max.toFixed(1)})`;
}

function fmtTimeRatio(baseline, candidate, suffix = "") {
  if (!baseline || !candidate || baseline <= 0 || candidate <= 0) return "";
  const ratio = baseline / candidate;
  const tail = suffix ? ` ${suffix}` : "";
  if (ratio >= 1.05) return `${ratio.toFixed(1)}× faster${tail}`;
  if (ratio <= 0.95) return `${(candidate / baseline).toFixed(1)}× slower${tail}`;
  return `~1.0×${tail}`;
}

function fmtMagnitudeRatio(baseline, candidate, lowerWord, higherWord, suffix = "") {
  if (!baseline || !candidate || baseline <= 0 || candidate <= 0) return "";
  const ratio = baseline / candidate;
  const tail = suffix ? ` ${suffix}` : "";
  if (ratio >= 10) return `~${Math.round(ratio)}× ${lowerWord}${tail}`;
  if (ratio >= 1.05) return `${ratio.toFixed(1)}× ${lowerWord}${tail}`;
  const inv = candidate / baseline;
  if (inv >= 10) return `~${Math.round(inv)}× ${higherWord}${tail}`;
  if (inv >= 1.05) return `${inv.toFixed(1)}× ${higherWord}${tail}`;
  return `~1.0×${tail}`;
}

/**
 * Render a shared-linear-scale horizontal bar chart block.
 * Every numeric value is passed directly from JSON; zero hardcoded numbers.
 */
function buildLinearBarChart({ rows, unit, scaleMax, accessibleSummary }) {
  const maxVal = scaleMax || Math.max(...rows.map((r) => r.value), 1);
  const chart = document.createElement("div");
  chart.className = "bar-chart";
  chart.setAttribute("role", "img");
  chart.setAttribute("aria-label", accessibleSummary);

  for (const row of rows) {
    const item = document.createElement("div");
    item.className = "bar-row";

    const meta = document.createElement("div");
    meta.className = "bar-row-meta";

    const labelWrap = document.createElement("span");
    labelWrap.className = row.emphasis ? "bar-label bar-label-emphasis" : "bar-label";
    labelWrap.textContent = row.label;
    if (row.sublabel) {
      const sub = document.createElement("span");
      sub.className = "bar-sublabel";
      sub.textContent = row.sublabel;
      labelWrap.appendChild(sub);
    }

    const valGroup = document.createElement("span");
    valGroup.className = "bar-value-group";
    const valSpan = document.createElement("span");
    valSpan.className = row.accentValue ? "bar-value bar-value-accent" : "bar-value";
    valSpan.textContent = row.displayValue;
    valGroup.appendChild(valSpan);

    if (row.ratioText) {
      const ratioSpan = document.createElement("span");
      ratioSpan.className = "bar-ratio";
      ratioSpan.textContent = row.ratioText;
      valGroup.appendChild(ratioSpan);
    }

    meta.append(labelWrap, valGroup);

    const track = document.createElement("div");
    track.className = "bar-track";
    const fill = document.createElement("div");
    fill.className = `bar-fill ${row.barClass || "bar-fill-baseline"}`;
    const pct = Math.max(0, Math.min(100, (row.value / maxVal) * 100));
    fill.style.width = `${pct.toFixed(4)}%`;
    track.appendChild(fill);

    item.append(meta, track);
    chart.appendChild(item);
  }

  const scale = document.createElement("div");
  scale.className = "bar-scale";
  scale.setAttribute("aria-hidden", "true");
  const ticks = [
    `0 ${unit}`,
    `${(maxVal / 2).toFixed(maxVal < 20 ? 1 : 0)} ${unit}`,
    `${maxVal.toFixed(maxVal < 20 ? 1 : 0)} ${unit}`,
  ];
  for (const t of ticks) {
    const span = document.createElement("span");
    span.textContent = t;
    scale.appendChild(span);
  }
  chart.appendChild(scale);

  return chart;
}

function buildBenchBlock({ title, direction, rows, unit, noteHtml }) {
  const block = document.createElement("div");
  block.className = "bench-chart-block";

  const head = document.createElement("div");
  head.className = "bench-chart-head";
  const h = document.createElement("h3");
  h.className = "chart-title";
  h.style.margin = "0";
  h.textContent = title;
  const dir = document.createElement("span");
  dir.className = "chart-direction";
  dir.textContent = direction;
  head.append(h, dir);

  const summary = `${title} (${direction}): ` + rows.map((r) => `${r.label} ${r.displayValue}`).join(", ");
  const chart = buildLinearBarChart({ rows, unit, accessibleSummary: summary });

  block.append(head, chart);

  if (noteHtml) {
    const p = document.createElement("p");
    p.className = "bench-chart-sub";
    p.innerHTML = noteHtml;
    block.appendChild(p);
  }

  return block;
}

export function computeHeroComparison(mongomsVal, bloodbVal) {
  const baseline = Number(mongomsVal);
  const candidate = Number(bloodbVal);
  if (!(baseline > 0) || !(candidate > 0)) return null;

  const rawRatio = baseline / candidate;
  const maxMs = Math.max(baseline, candidate);
  const mongoPct = (baseline / maxMs) * 100;
  const bloodbPct = (candidate / maxMs) * 100;

  let direction;
  let directionTitle;
  let factor;
  let multDisplay;

  if (rawRatio >= 1.05) {
    direction = "faster";
    directionTitle = "faster lifecycle";
    factor = rawRatio;
    multDisplay = factor >= 9.95 ? `${Math.round(factor)}×` : `${factor.toFixed(1)}×`;
  } else if (rawRatio <= 0.95) {
    direction = "slower";
    directionTitle = "slower lifecycle";
    factor = candidate / baseline;
    multDisplay = factor >= 9.95 ? `${Math.round(factor)}×` : `${factor.toFixed(1)}×`;
  } else {
    direction = "comparable";
    directionTitle = "comparable lifecycle";
    factor = rawRatio;
    multDisplay = "~1.0×";
  }

  // How many lifecycles of the faster engine fit in one lifecycle of the slower engine
  const cycleRatio = direction === "slower" ? candidate / baseline : rawRatio;
  const fullCycles = Math.max(1, Math.floor(cycleRatio));
  const partialFraction = Math.max(0, cycleRatio - Math.floor(cycleRatio));
  const hasVisiblePartial = direction !== "comparable" && partialFraction >= 0.05;

  // Format equivalent cycle count honestly without rounding fractional cycles up to full runs
  let equivCountDisplay;
  if (direction === "comparable") {
    equivCountDisplay = "1.0";
  } else if (cycleRatio >= 10) {
    equivCountDisplay =
      partialFraction >= 0.25 && cycleRatio < 20
        ? cycleRatio.toFixed(1)
        : String(Math.floor(cycleRatio));
  } else {
    equivCountDisplay = cycleRatio.toFixed(1);
  }

  return {
    baseline,
    candidate,
    rawRatio,
    maxMs,
    mongoPct,
    bloodbPct,
    direction,
    directionTitle,
    factor,
    multDisplay,
    cycleRatio,
    fullCycles,
    partialFraction,
    hasVisiblePartial,
    equivCountDisplay,
  };
}

function renderHeroBenchmark(bench) {
  const multEl = document.getElementById("hero-multiplier-value");
  const labelEl = document.getElementById("hero-perf-label");
  const timelineEl = document.getElementById("hero-timeline");
  const eyebrowEl = document.getElementById("hero-tl-eyebrow");
  const scaleEl = document.getElementById("hero-tl-scale");
  const mongoMsEl = document.getElementById("hero-mongo-ms");
  const bloodbMsEl = document.getElementById("hero-bloodb-ms");
  const mongoBarEl = document.getElementById("hero-bar-mongo");
  const bloodbBarEl = document.getElementById("hero-bar-bloodb");
  const mongoCyclesSvg = document.getElementById("hero-mongo-cycles-svg");
  const bloodbCyclesSvg = document.getElementById("hero-cycles-svg");
  const equivEl = document.getElementById("hero-equiv-readout");
  const elapsedEl = document.getElementById("hero-elapsed-readout");
  const replayBtn = document.getElementById("hero-replay-btn");
  const resetBtn = document.getElementById("hero-reset-btn");
  const metaEl = document.getElementById("hero-bench-meta");
  const liveEl = document.getElementById("hero-tl-live");
  if (!multEl || !timelineEl || !mongoBarEl || !bloodbBarEl) return;

  const lc = bench.lifecycle;
  const p = bench.provenance;
  const cmp = computeHeroComparison(lc.mongoms.total_ms.median, lc.bloodb_memory.total_ms.median);
  if (!cmp) return;

  const {
    baseline: mongoms,
    candidate: bloodbMem,
    maxMs,
    mongoPct,
    bloodbPct,
    direction,
    directionTitle,
    multDisplay,
    cycleRatio,
    fullCycles,
    partialFraction,
    hasVisiblePartial,
    equivCountDisplay,
  } = cmp;

  const measuredPairText = `Measured: ${fmtMs(bloodbMem)} vs ${fmtMs(mongoms)}`;
  const equivStaticSummary =
    direction === "faster"
      ? `Equivalent lifecycles: ≈ ${equivCountDisplay}`
      : direction === "slower"
        ? `Baseline lifecycles: ≈ ${equivCountDisplay} in ${fmtMs(maxMs)}`
        : `Comparable: ≈ 1.0 lifecycle in ${fmtMs(maxMs)}`;

  // Populate final measured numbers immediately (zero count-up animation)
  multEl.textContent = multDisplay;
  multEl.setAttribute("aria-label", `${multDisplay} ${directionTitle}`);
  if (labelEl) labelEl.textContent = directionTitle;

  const accessibleSummary =
    direction === "faster"
      ? `Start + Ping + Stop median latency (lower is better): mongodb-memory-server ${fmtMs(mongoms)} vs BlooDB In-memory ${fmtMs(bloodbMem)} (${multDisplay} ${directionTitle}; approximately ${equivCountDisplay} equivalent BlooDB lifecycles fit in ${fmtMs(mongoms)}, calculated from median benchmark times).`
      : direction === "slower"
        ? `Start + Ping + Stop median latency (lower is better): mongodb-memory-server ${fmtMs(mongoms)} vs BlooDB In-memory ${fmtMs(bloodbMem)} (${multDisplay} ${directionTitle}; approximately ${equivCountDisplay} mongodb-memory-server lifecycles fit in ${fmtMs(bloodbMem)}, calculated from median benchmark times).`
        : `Start + Ping + Stop median latency (lower is better): mongodb-memory-server ${fmtMs(mongoms)} vs BlooDB In-memory ${fmtMs(bloodbMem)} (${multDisplay} ${directionTitle}, calculated from median benchmark times).`;

  timelineEl.setAttribute("aria-label", accessibleSummary);
  timelineEl.dataset.direction = direction;

  if (metaEl) {
    metaEl.textContent =
      `Median of ${p.pairs} runs · mongod ${p.mongo_version} vs BlooDB v${p.bloodb_version}. ` +
      `Equivalent lifecycles calculated from median benchmark times.`;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  const VIEW_W = 1000;
  const VIEW_H = 14;
  const DURATION_MS = 3600; // Identical linear time dilation for both series (3.6s)

  const activeCyclesSvg = direction === "slower" ? mongoCyclesSvg : bloodbCyclesSvg;
  const cycleRectClass =
    direction === "slower" ? "tl-cycle-rect tl-cycle-rect-baseline" : "tl-cycle-rect";

  let rafId = null;
  let runToken = 0;
  let renderedFullCycles = 0;
  let partialRectEl = null;

  function clearAllCycleSvgs() {
    if (bloodbCyclesSvg) bloodbCyclesSvg.textContent = "";
    if (mongoCyclesSvg) mongoCyclesSvg.textContent = "";
    renderedFullCycles = 0;
    partialRectEl = null;
  }

  function setControls({ playing, canReset }) {
    if (replayBtn) {
      replayBtn.textContent = playing ? "■ Stop" : "▶ Replay comparison";
      replayBtn.setAttribute("aria-pressed", String(playing));
    }
    if (resetBtn) {
      resetBtn.disabled = !canReset;
    }
  }

  function syncCycleTicks(elapsedMs, isComplete) {
    if (!activeCyclesSvg || direction === "comparable") return;
    const fasterMs = direction === "slower" ? mongoms : bloodbMem;
    const slotW = VIEW_W / cycleRatio;
    const gap = Math.min(slotW * 0.35, 6);
    const fullRectW = Math.max(1.2, slotW - gap);

    const targetFull = isComplete
      ? fullCycles
      : Math.min(fullCycles, Math.floor(elapsedMs / fasterMs));

    if (targetFull > renderedFullCycles) {
      const frag = document.createDocumentFragment();
      for (let i = renderedFullCycles; i < targetFull; i += 1) {
        const x = i * slotW;
        if (x >= VIEW_W) break;
        const rect = document.createElementNS(SVG_NS, "rect");
        rect.setAttribute("class", cycleRectClass);
        rect.setAttribute("data-cycle-kind", "full");
        rect.setAttribute("x", x.toFixed(2));
        rect.setAttribute("y", "0");
        rect.setAttribute("width", Math.min(fullRectW, VIEW_W - x).toFixed(2));
        rect.setAttribute("height", String(VIEW_H));
        frag.appendChild(rect);
      }
      activeCyclesSvg.appendChild(frag);
      renderedFullCycles = targetFull;
    }

    // Render any fractional remainder strictly as a translucent partial segment,
    // never pretending a fractional lifecycle completed as a whole run
    if (hasVisiblePartial && targetFull >= fullCycles) {
      const startX = fullCycles * slotW;
      const fracProgress = isComplete
        ? partialFraction
        : Math.max(0, Math.min(partialFraction, (elapsedMs - fullCycles * fasterMs) / fasterMs));
      const partialW = Math.min(Math.max(0, fracProgress * slotW), Math.max(0, VIEW_W - startX));
      if (partialW > 0.4) {
        if (!partialRectEl) {
          partialRectEl = document.createElementNS(SVG_NS, "rect");
          partialRectEl.setAttribute("class", `${cycleRectClass} tl-cycle-partial`);
          partialRectEl.setAttribute("data-cycle-kind", "partial");
          partialRectEl.setAttribute("x", startX.toFixed(2));
          partialRectEl.setAttribute("y", "0");
          partialRectEl.setAttribute("height", String(VIEW_H));
          activeCyclesSvg.appendChild(partialRectEl);
        }
        partialRectEl.setAttribute("width", partialW.toFixed(2));
      }
    }
  }

  function applyIdleState(announceReset = false) {
    runToken += 1;
    if (rafId !== null) {
      window.cancelAnimationFrame(rafId);
      rafId = null;
    }
    clearAllCycleSvgs();

    if (eyebrowEl) eyebrowEl.textContent = "START + PING + STOP";
    if (scaleEl) scaleEl.textContent = "Lower is better";
    if (mongoMsEl) mongoMsEl.textContent = fmtMs(mongoms);
    if (bloodbMsEl) bloodbMsEl.textContent = fmtMs(bloodbMem);

    mongoBarEl.style.width = `${mongoPct.toFixed(6)}%`;
    mongoBarEl.style.visibility = "visible";
    bloodbBarEl.style.width = `${bloodbPct.toFixed(6)}%`;
    bloodbBarEl.style.visibility = "visible";

    if (elapsedEl) elapsedEl.textContent = measuredPairText;
    if (equivEl) equivEl.textContent = equivStaticSummary;

    timelineEl.dataset.timelineState = "idle";
    delete timelineEl.dataset.reducedMotion;
    setControls({ playing: false, canReset: false });

    if (announceReset && liveEl) {
      liveEl.textContent = "Comparison reset to initial single-lifecycle view.";
    }
  }

  function renderCompletedState(isReducedMotion) {
    runToken += 1;
    if (rafId !== null) {
      window.cancelAnimationFrame(rafId);
      rafId = null;
    }

    if (eyebrowEl) eyebrowEl.textContent = `IN THE SAME ${fmtMs(maxMs).toUpperCase()}`;
    if (scaleEl) scaleEl.textContent = "Equivalent runs";

    if (direction === "faster") {
      if (mongoMsEl) mongoMsEl.textContent = "1 lifecycle";
      if (bloodbMsEl) bloodbMsEl.textContent = `≈ ${equivCountDisplay} lifecycles`;
      mongoBarEl.style.width = `${mongoPct.toFixed(6)}%`;
      mongoBarEl.style.visibility = "visible";
      bloodbBarEl.style.visibility = "hidden";
      syncCycleTicks(maxMs, true);
    } else if (direction === "slower") {
      if (mongoMsEl) mongoMsEl.textContent = `≈ ${equivCountDisplay} lifecycles`;
      if (bloodbMsEl) bloodbMsEl.textContent = "1 lifecycle";
      mongoBarEl.style.visibility = "hidden";
      bloodbBarEl.style.width = `${bloodbPct.toFixed(6)}%`;
      bloodbBarEl.style.visibility = "visible";
      syncCycleTicks(maxMs, true);
    } else {
      if (mongoMsEl) mongoMsEl.textContent = "1 lifecycle";
      if (bloodbMsEl) bloodbMsEl.textContent = "1 lifecycle";
      mongoBarEl.style.width = `${mongoPct.toFixed(6)}%`;
      mongoBarEl.style.visibility = "visible";
      bloodbBarEl.style.width = `${bloodbPct.toFixed(6)}%`;
      bloodbBarEl.style.visibility = "visible";
    }

    if (elapsedEl) elapsedEl.textContent = measuredPairText;
    if (equivEl) equivEl.textContent = equivStaticSummary;

    timelineEl.dataset.timelineState = "completed";
    if (isReducedMotion) {
      timelineEl.dataset.reducedMotion = "true";
    } else {
      delete timelineEl.dataset.reducedMotion;
    }
    setControls({ playing: false, canReset: true });

    if (liveEl) {
      if (direction === "faster") {
        liveEl.textContent =
          `Comparison complete: approximately ${equivCountDisplay} BlooDB in-memory lifecycles (${fmtMs(bloodbMem)} each) fit within one ${fmtMs(mongoms)} mongodb-memory-server lifecycle.`;
      } else if (direction === "slower") {
        liveEl.textContent =
          `Comparison complete: BlooDB in-memory (${fmtMs(bloodbMem)}) is ${multDisplay} slower than mongodb-memory-server (${fmtMs(mongoms)}), which fits approximately ${equivCountDisplay} lifecycles in the same window.`;
      } else {
        liveEl.textContent =
          `Comparison complete: BlooDB in-memory (${fmtMs(bloodbMem)}) and mongodb-memory-server (${fmtMs(mongoms)}) have comparable lifecycle times (${multDisplay}).`;
      }
    }
  }

  function stopPlayback() {
    runToken += 1;
    if (rafId !== null) {
      window.cancelAnimationFrame(rafId);
      rafId = null;
    }
    if (eyebrowEl) eyebrowEl.textContent = "PAUSED TIME WINDOW";
    if (elapsedEl && elapsedEl.textContent.startsWith("Elapsed:")) {
      elapsedEl.textContent = elapsedEl.textContent.replace(/^Elapsed:/, "Stopped:");
    }
    timelineEl.dataset.timelineState = "stopped";
    setControls({ playing: false, canReset: true });
    if (liveEl) {
      liveEl.textContent =
        direction === "comparable"
          ? "Comparison stopped."
          : `Comparison stopped at ${renderedFullCycles} of ${equivCountDisplay} equivalent lifecycles.`;
    }
  }

  function startPlayback() {
    const reduced =
      Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

    if (reduced) {
      clearAllCycleSvgs();
      renderCompletedState(true);
      return;
    }

    runToken += 1;
    const myToken = runToken;
    if (rafId !== null) {
      window.cancelAnimationFrame(rafId);
      rafId = null;
    }

    clearAllCycleSvgs();

    if (eyebrowEl) eyebrowEl.textContent = "SAME TIME WINDOW";
    if (scaleEl) scaleEl.textContent = "Linear axis";
    if (mongoMsEl) mongoMsEl.textContent = fmtMs(mongoms);
    if (bloodbMsEl) bloodbMsEl.textContent = fmtMs(bloodbMem);

    if (direction === "faster") {
      mongoBarEl.style.width = "0%";
      mongoBarEl.style.visibility = "visible";
      bloodbBarEl.style.visibility = "hidden";
    } else if (direction === "slower") {
      mongoBarEl.style.visibility = "hidden";
      bloodbBarEl.style.width = "0%";
      bloodbBarEl.style.visibility = "visible";
    } else {
      mongoBarEl.style.width = "0%";
      mongoBarEl.style.visibility = "visible";
      bloodbBarEl.style.width = "0%";
      bloodbBarEl.style.visibility = "visible";
    }

    if (elapsedEl) elapsedEl.textContent = `Elapsed: 0.0 / ${fmtMs(maxMs)}`;
    if (equivEl) {
      equivEl.textContent =
        direction === "faster"
          ? `Equivalent lifecycles: 0 / ${equivCountDisplay}`
          : direction === "slower"
            ? `Baseline lifecycles: 0 / ${equivCountDisplay}`
            : `Comparable: 0% of ${fmtMs(maxMs)}`;
    }

    timelineEl.dataset.timelineState = "playing";
    delete timelineEl.dataset.reducedMotion;
    setControls({ playing: true, canReset: true });
    if (liveEl) {
      liveEl.textContent = "Playing linear lifecycle time comparison.";
    }

    const startTs = performance.now();

    function frame(now) {
      if (myToken !== runToken || timelineEl.dataset.timelineState !== "playing") return;
      const progress = Math.min(1, Math.max(0, (now - startTs) / DURATION_MS));
      const elapsedMs = progress * maxMs;

      if (direction === "faster") {
        const curMongoPct = Math.min(mongoPct, (elapsedMs / maxMs) * 100);
        mongoBarEl.style.width = `${curMongoPct.toFixed(4)}%`;
        syncCycleTicks(elapsedMs, false);
        if (equivEl) {
          equivEl.textContent = `Equivalent lifecycles: ${renderedFullCycles} / ${equivCountDisplay}`;
        }
      } else if (direction === "slower") {
        const curBloodbPct = Math.min(bloodbPct, (elapsedMs / maxMs) * 100);
        bloodbBarEl.style.width = `${curBloodbPct.toFixed(4)}%`;
        syncCycleTicks(elapsedMs, false);
        if (equivEl) {
          equivEl.textContent = `Baseline lifecycles: ${renderedFullCycles} / ${equivCountDisplay}`;
        }
      } else {
        const curMongoPct = Math.min(mongoPct, (elapsedMs / maxMs) * 100);
        const curBloodbPct = Math.min(bloodbPct, (elapsedMs / maxMs) * 100);
        mongoBarEl.style.width = `${curMongoPct.toFixed(4)}%`;
        bloodbBarEl.style.width = `${curBloodbPct.toFixed(4)}%`;
        if (equivEl) {
          equivEl.textContent = `Comparable: ${Math.round(progress * 100)}% of ${fmtMs(maxMs)}`;
        }
      }

      if (elapsedEl) {
        elapsedEl.textContent = `Elapsed: ${elapsedMs.toFixed(1)} / ${fmtMs(maxMs)}`;
      }

      if (progress >= 1) {
        renderCompletedState(false);
        return;
      }

      rafId = window.requestAnimationFrame(frame);
    }

    rafId = window.requestAnimationFrame(frame);
  }

  // Initial static state: exact proportional bars visible immediately, never auto-plays
  applyIdleState(false);

  if (replayBtn && !replayBtn.dataset.boundTimeline) {
    replayBtn.dataset.boundTimeline = "true";
    replayBtn.addEventListener("click", () => {
      if (timelineEl.dataset.timelineState === "playing") {
        stopPlayback();
      } else {
        startPlayback();
      }
    });
  }

  if (resetBtn && !resetBtn.dataset.boundTimeline) {
    resetBtn.dataset.boundTimeline = "true";
    resetBtn.addEventListener("click", () => {
      applyIdleState(true);
      if (replayBtn && typeof replayBtn.focus === "function") {
        replayBtn.focus();
      }
    });
  }
}

function renderBenchmarksSection(bench) {
  const mongoVerEl = document.getElementById("bench-mongo-ver");
  const p = bench.provenance;
  const lc = bench.lifecycle;
  const crud = bench.crud_140;
  const mg = bench.mongoose_suite;
  const fp = bench.footprint;

  if (mongoVerEl) {
    mongoVerEl.textContent = `mongod ${p.mongo_version}`;
  }

  // 1. Lifecycle Panel
  const lcPanel = document.getElementById("bench-panel-lifecycle");
  if (lcPanel) {
    lcPanel.textContent = "";
    const grid = document.createElement("div");
    grid.className = "bench-group-grid";

    const mTot = lc.mongoms.total_ms.median;
    const dTot = lc.bloodb_disk.total_ms.median;
    const iTot = lc.bloodb_memory.total_ms.median;
    grid.appendChild(
      buildBenchBlock({
        title: "Start + Ping + Stop (Total)",
        direction: `Median of ${p.pairs} · Lower is better`,
        unit: "ms",
        rows: [
          { label: "mongodb-memory-server", sublabel: `mongod ${p.mongo_version}`, value: mTot, displayValue: fmtMs(mTot), barClass: "bar-fill-baseline" },
          { label: "BlooDB · Disk", sublabel: "fsync", value: dTot, displayValue: fmtMs(dTot), ratioText: fmtTimeRatio(mTot, dTot), barClass: "bar-fill-disk", emphasis: true },
          { label: "BlooDB · In-memory", sublabel: "default", value: iTot, displayValue: fmtMs(iTot), ratioText: fmtTimeRatio(mTot, iTot), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml: "End-to-end test fixture lifecycle from child process spawn through readiness ping to clean shutdown.",
      })
    );

    const mStart = lc.mongoms.startup_ms.median;
    const dStart = lc.bloodb_disk.startup_ms.median;
    const iStart = lc.bloodb_memory.startup_ms.median;
    grid.appendChild(
      buildBenchBlock({
        title: "Cold Startup to Ready",
        direction: `Median of ${p.pairs} · Lower is better`,
        unit: "ms",
        rows: [
          { label: "mongodb-memory-server", value: mStart, displayValue: fmtMs(mStart), barClass: "bar-fill-baseline" },
          { label: "BlooDB · Disk", value: dStart, displayValue: fmtMs(dStart), ratioText: fmtTimeRatio(mStart, dStart), barClass: "bar-fill-disk", emphasis: true },
          { label: "BlooDB · In-memory", value: iStart, displayValue: fmtMs(iStart), ratioText: fmtTimeRatio(mStart, iStart), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml: `Teardown medians: mongodb-memory-server ${fmtMs(lc.mongoms.teardown_ms.median)}, BlooDB Disk ${fmtMs(lc.bloodb_disk.teardown_ms.median)}, BlooDB In-memory ${fmtMs(lc.bloodb_memory.teardown_ms.median)}.`,
      })
    );
    lcPanel.appendChild(grid);
  }

  // 2. CRUD Panel (explicitly exposes both workload-only & total including disk fsync tradeoff)
  const crudPanel = document.getElementById("bench-panel-crud");
  if (crudPanel) {
    crudPanel.textContent = "";
    const grid = document.createElement("div");
    grid.className = "bench-group-grid";

    const mDefW = crud.mongoms_default.workload_ms.median;
    const mJTW = crud.mongoms_j_true.workload_ms.median;
    const dW = crud.bloodb_disk.workload_ms.median;
    const iW = crud.bloodb_memory.workload_ms.median;

    const crudTradeoffNote =
      dW > mDefW
        ? "<strong>Tradeoff disclosure:</strong> Durable disk mode executes synchronous per-append WAL <code>fsync</code>, so its workload-only latency is slower than <code>mongod</code>. In-memory mode eliminates disk sync syscalls."
        : "Durable disk mode executes synchronous per-append WAL <code>fsync</code>; in-memory mode eliminates disk sync syscalls.";

    grid.appendChild(
      buildBenchBlock({
        title: "140-op OP_MSG CRUD — Workload Only",
        direction: `Median of ${p.pairs} · Lower is better`,
        unit: "ms",
        rows: [
          { label: "mongodb-memory-server", sublabel: "w:1, j:false", value: mDefW, displayValue: fmtMs(mDefW), barClass: "bar-fill-baseline" },
          { label: "mongodb-memory-server", sublabel: "w:1, j:true", value: mJTW, displayValue: fmtMs(mJTW), barClass: "bar-fill-baseline-alt" },
          { label: "BlooDB · Disk", sublabel: "per-append fsync", value: dW, displayValue: fmtMs(dW), ratioText: fmtTimeRatio(mDefW, dW, "vs j:false"), barClass: "bar-fill-disk", emphasis: true },
          { label: "BlooDB · In-memory", sublabel: "0 sync calls", value: iW, displayValue: fmtMs(iW), ratioText: fmtTimeRatio(mDefW, iW, "vs j:false"), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml: crudTradeoffNote,
      })
    );

    const mDefT = crud.mongoms_default.total_ms.median;
    const mJTT = crud.mongoms_j_true.total_ms.median;
    const dT = crud.bloodb_disk.total_ms.median;
    const iT = crud.bloodb_memory.total_ms.median;

    grid.appendChild(
      buildBenchBlock({
        title: "140-op OP_MSG CRUD — Total (Start + Ops + Stop)",
        direction: `Median of ${p.pairs} · Lower is better`,
        unit: "ms",
        rows: [
          { label: "mongodb-memory-server", sublabel: "w:1, j:false", value: mDefT, displayValue: fmtMs(mDefT), barClass: "bar-fill-baseline" },
          { label: "mongodb-memory-server", sublabel: "w:1, j:true", value: mJTT, displayValue: fmtMs(mJTT), barClass: "bar-fill-baseline-alt" },
          { label: "BlooDB · Disk", sublabel: "fsync", value: dT, displayValue: fmtMs(dT), ratioText: fmtTimeRatio(mDefT, dT, "vs j:false"), barClass: "bar-fill-disk", emphasis: true },
          { label: "BlooDB · In-memory", sublabel: "default", value: iT, displayValue: fmtMs(iT), ratioText: fmtTimeRatio(mDefT, iT, "vs j:false"), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml:
          "Includes startup, 140 verified Wire operations (~80 writes + read/count checks), and process teardown inside the timed window.",
      })
    );

    crudPanel.appendChild(grid);
  }

  // 3. Mongoose Suite Panel
  const mgPanel = document.getElementById("bench-panel-mongoose");
  if (mgPanel) {
    mgPanel.textContent = "";
    const grid = document.createElement("div");
    grid.className = "bench-group-grid";

    const mTot = mg.mongoms.total_ms.median;
    const dTot = mg.bloodb_disk.total_ms.median;
    const iTot = mg.bloodb_memory.total_ms.median;
    grid.appendChild(
      buildBenchBlock({
        title: `Mongoose v9 Suite (${mg.cases} cases) — Total`,
        direction: `Median of ${p.pairs} · Lower is better`,
        unit: "ms",
        rows: [
          { label: "mongodb-memory-server", value: mTot, displayValue: fmtMs(mTot), barClass: "bar-fill-baseline" },
          { label: "BlooDB · Disk", sublabel: "fsync", value: dTot, displayValue: fmtMs(dTot), ratioText: fmtTimeRatio(mTot, dTot), barClass: "bar-fill-disk", emphasis: true },
          { label: "BlooDB · In-memory", sublabel: "default", value: iTot, displayValue: fmtMs(iTot), ratioText: fmtTimeRatio(mTot, iTot), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml: `Full end-to-end test run (start + all ${mg.cases} verified Mongoose v9 cases + stop).`,
      })
    );

    const mSuite = mg.mongoms.suite_ms.median;
    const dSuite = mg.bloodb_disk.suite_ms.median;
    const iSuite = mg.bloodb_memory.suite_ms.median;
    grid.appendChild(
      buildBenchBlock({
        title: `Mongoose v9 Suite (${mg.cases} cases) — Suite Only`,
        direction: `Median of ${p.pairs} · Lower is better`,
        unit: "ms",
        rows: [
          { label: "mongodb-memory-server", value: mSuite, displayValue: fmtMs(mSuite), barClass: "bar-fill-baseline" },
          { label: "BlooDB · Disk", sublabel: "fsync", value: dSuite, displayValue: fmtMs(dSuite), ratioText: fmtTimeRatio(mSuite, dSuite), barClass: "bar-fill-disk", emphasis: true },
          { label: "BlooDB · In-memory", sublabel: "default", value: iSuite, displayValue: fmtMs(iSuite), ratioText: fmtTimeRatio(mSuite, iSuite), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml: "Timed execution of CRUD, unique indexes, validation, and aggregation cases after connection is established.",
      })
    );

    mgPanel.appendChild(grid);
  }

  // 4. Memory Panel
  const memPanel = document.getElementById("bench-panel-memory");
  if (memPanel) {
    memPanel.textContent = "";
    const grid = document.createElement("div");
    grid.className = "bench-group-grid single-col";

    const mRss = mg.mongoms.peak_rss_mib;
    const dRss = mg.bloodb_disk.peak_rss_mib;
    const iRss = mg.bloodb_memory.peak_rss_mib;

    grid.appendChild(
      buildBenchBlock({
        title: "Peak Resident Memory (VmHWM · Mongoose Suite)",
        direction: "Lower is better",
        unit: "MiB",
        rows: [
          { label: "mongodb-memory-server", sublabel: `mongod ${p.mongo_version}`, value: mRss, displayValue: `${mRss.toFixed(1)} MiB`, barClass: "bar-fill-baseline" },
          { label: "BlooDB · Disk", value: dRss, displayValue: `${dRss.toFixed(1)} MiB`, ratioText: fmtMagnitudeRatio(mRss, dRss, "less", "more"), barClass: "bar-fill-disk", emphasis: true },
          { label: "BlooDB · In-memory", value: iRss, displayValue: `${iRss.toFixed(1)} MiB`, ratioText: fmtMagnitudeRatio(mRss, iRss, "less", "more"), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml:
          "Measured via Linux <code>VmHWM</code> across the 13-case Mongoose v9 suite. Both disk and in-memory modes stay under 8 MiB peak RSS for typical test workloads.",
      })
    );

    memPanel.appendChild(grid);
  }

  // 5. Binary Size Panel (fair apples-to-apples uncompressed executable comparison)
  const sizePanel = document.getElementById("bench-panel-size");
  if (sizePanel) {
    sizePanel.textContent = "";
    const grid = document.createElement("div");
    grid.className = "bench-group-grid";

    grid.appendChild(
      buildBenchBlock({
        title: "Executable Size (Uncompressed)",
        direction: "Lower is better",
        unit: "MiB",
        rows: [
          { label: `mongod ${p.mongo_version}`, sublabel: "uncompressed binary", value: fp.mongod_binary_mib, displayValue: `${fp.mongod_binary_mib.toFixed(2)} MiB`, barClass: "bar-fill-baseline" },
          { label: "BlooDB", sublabel: "uncompressed portable binary", value: fp.bloodb_portable_mib, displayValue: `${fp.bloodb_portable_mib.toFixed(2)} MiB`, ratioText: fmtMagnitudeRatio(fp.mongod_binary_mib, fp.bloodb_portable_mib, "smaller", "larger"), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml: `<strong>Download archive:</strong> ${fp.bloodb_tarball_mib.toFixed(2)} MiB (<code>.tar.gz</code>, SHA-256 verified on install). Host-native uncompressed binary: ${fp.bloodb_native_mib.toFixed(2)} MiB.`,
      })
    );

    const bloodbNpmMib = fp.bloodb_npm_kib / 1024.0;
    grid.appendChild(
      buildBenchBlock({
        title: "npm Package Size (node_modules)",
        direction: "Lower is better",
        unit: "MiB",
        rows: [
          { label: "mongodb-memory-server", sublabel: `${fp.mongoms_npm_packages} packages`, value: fp.mongoms_npm_mib, displayValue: `${fp.mongoms_npm_mib.toFixed(2)} MiB`, barClass: "bar-fill-baseline" },
          { label: "@bloodb/bloodb", sublabel: `${fp.bloodb_npm_deps} dependencies`, value: bloodbNpmMib, displayValue: `${fp.bloodb_npm_kib.toFixed(1)} KiB`, ratioText: fmtMagnitudeRatio(fp.mongoms_npm_mib, bloodbNpmMib, "smaller", "larger"), barClass: "bar-fill-memory", emphasis: true, accentValue: true },
        ],
        noteHtml:
          "<code>@bloodb/bloodb</code> ships zero transitive npm dependencies and downloads only the single platform executable on install.",
      })
    );

    sizePanel.appendChild(grid);
  }

  // Raw Data Table
  const tbody = document.getElementById("bench-table-body");
  if (tbody) {
    const rows = [
      [
        "Startup (cold to ready)",
        fmtRangeMs(lc.mongoms.startup_ms),
        fmtRangeMs(lc.bloodb_disk.startup_ms),
        fmtRangeMs(lc.bloodb_memory.startup_ms),
      ],
      [
        "Teardown (clean stop)",
        fmtRangeMs(lc.mongoms.teardown_ms),
        fmtRangeMs(lc.bloodb_disk.teardown_ms),
        fmtRangeMs(lc.bloodb_memory.teardown_ms),
      ],
      [
        "Start + Ping + Stop (Total)",
        fmtRangeMs(lc.mongoms.total_ms),
        `${fmtRangeMs(lc.bloodb_disk.total_ms)} · ${fmtTimeRatio(lc.mongoms.total_ms.median, lc.bloodb_disk.total_ms.median)}`,
        `${fmtRangeMs(lc.bloodb_memory.total_ms)} · ${fmtTimeRatio(lc.mongoms.total_ms.median, lc.bloodb_memory.total_ms.median)}`,
      ],
      [
        "140-op OP_MSG CRUD (Workload only)",
        `${fmtMs(crud.mongoms_default.workload_ms.median)} (j:false) / ${fmtMs(crud.mongoms_j_true.workload_ms.median)} (j:true)`,
        `${fmtRangeMs(crud.bloodb_disk.workload_ms)} (per-append fsync)`,
        fmtRangeMs(crud.bloodb_memory.workload_ms),
      ],
      [
        "140-op OP_MSG CRUD (Total)",
        `${fmtMs(crud.mongoms_default.total_ms.median)} (j:false) / ${fmtMs(crud.mongoms_j_true.total_ms.median)} (j:true)`,
        fmtRangeMs(crud.bloodb_disk.total_ms),
        fmtRangeMs(crud.bloodb_memory.total_ms),
      ],
      [
        `Mongoose v9 Suite (${mg.cases} cases · Suite only)`,
        fmtRangeMs(mg.mongoms.suite_ms),
        fmtRangeMs(mg.bloodb_disk.suite_ms),
        fmtRangeMs(mg.bloodb_memory.suite_ms),
      ],
      [
        `Mongoose v9 Suite (${mg.cases} cases · Total)`,
        fmtRangeMs(mg.mongoms.total_ms),
        fmtRangeMs(mg.bloodb_disk.total_ms),
        fmtRangeMs(mg.bloodb_memory.total_ms),
      ],
      [
        "Peak RSS (VmHWM · Mongoose Suite)",
        `${fp.peak_rss_mongoms_mib.toFixed(1)} MiB`,
        `${mg.bloodb_disk.peak_rss_mib.toFixed(1)} MiB`,
        `${fp.peak_rss_bloodb_mib.toFixed(1)} MiB`,
      ],
      [
        "Executable binary / npm package",
        `${fp.mongod_binary_mib.toFixed(1)} MiB / ${fp.mongoms_npm_mib.toFixed(2)} MiB (${fp.mongoms_npm_packages} pkgs)`,
        `${fp.bloodb_portable_mib.toFixed(2)} MiB / ${fp.bloodb_npm_kib.toFixed(1)} KiB (${fp.bloodb_npm_deps} deps)`,
        `${fp.bloodb_portable_mib.toFixed(2)} MiB / ${fp.bloodb_npm_kib.toFixed(1)} KiB (${fp.bloodb_npm_deps} deps)`,
      ],
    ];

    tbody.textContent = "";
    for (const r of rows) {
      const tr = document.createElement("tr");
      r.forEach((cell, idx) => {
        const el = document.createElement(idx === 0 ? "th" : "td");
        if (idx === 0) el.scope = "row";
        el.textContent = cell;
        tr.appendChild(el);
      });
      tbody.appendChild(tr);
    }
  }

  // Provenance & Methodology disclosure
  const provEl = document.getElementById("bench-provenance");
  if (provEl) {
    provEl.textContent =
      `Measured ${p.measured_date} on ${p.os} (${p.nproc} vCPU ${p.cpu_model}, Linux ${p.kernel}) ` +
      `comparing mongod ${p.mongo_version} vs BlooDB v${p.bloodb_version} (${p.bloodb_commit}, Blood ${p.blood_toolchain}) across ${p.pairs} interleaved runs.`;
  }

  const durList = document.getElementById("bench-durability-list");
  if (durList && p.durability_modes) {
    durList.textContent = "";
    const labels = [
      ["BlooDB In-memory", p.durability_modes.bloodb_memory],
      ["BlooDB Disk", p.durability_modes.bloodb_disk],
      ["mongodb-memory-server (default)", p.durability_modes.mongoms_default],
      ["mongodb-memory-server (j:true)", p.durability_modes.mongoms_j_true],
    ];
    for (const [k, v] of labels) {
      if (!v) continue;
      const dt = document.createElement("dt");
      dt.textContent = k;
      const dd = document.createElement("dd");
      dd.textContent = v;
      durList.append(dt, dd);
    }
  }

  const reproCmd = document.getElementById("bench-repro-cmd");
  const reproCopy = document.getElementById("bench-repro-copy");
  if (reproCmd && p.reproduction_command) {
    reproCmd.textContent = p.reproduction_command;
    if (reproCopy) reproCopy.dataset.copyText = p.reproduction_command;
  }
}

function renderCompatDashboard(data) {
  const mongoVerEl = document.getElementById("compat-mongo-ver");
  const overviewWrap = document.getElementById("compat-overview");
  const catWrap = document.getElementById("compat-categories");
  const explorerDetails = document.getElementById("compat-explorer");
  const explorerSummary = document.getElementById("compat-explorer-summary");
  const searchInput = document.getElementById("compat-search");
  const catSelect = document.getElementById("compat-category-filter");
  const pillsWrap = document.getElementById("compat-status-pills");
  const tbody = document.getElementById("compat-table-body");
  const metaLine = document.getElementById("compat-result-meta");

  if (!overviewWrap || !catWrap || !tbody) return;

  if (mongoVerEl && data.target_mongodb_version) {
    mongoVerEl.textContent = `mongod ${data.target_mongodb_version}`;
  }
  if (explorerSummary) {
    explorerSummary.textContent = `Explore all ${data.total_catalog_features} cataloged features`;
  }

  const m = data.metrics;
  const driver = m.driver_compatibility.overall;
  const crud = m.core_crud_coverage;
  const verified = m.verified_feature_coverage;

  // Layer 1: 3 high-level ratio bars clearly distinguishing driver parity vs catalog coverage
  const summaryItems = [
    {
      label: "Driver parity (live vs mongod)",
      ratio: `${driver.match} / ${driver.total}`,
      pct: driver.pass_rate_percent,
      partialPct: 0,
      sub: `pymongo ${data.driver_versions.pymongo} · mongodb ${data.driver_versions.node_driver} · mongoose ${data.driver_versions.mongoose_app} · ${driver.silent_ignore_violations} silent ignores`,
      barClass: "bar-fill-memory",
    },
    {
      label: "Core CRUD",
      ratio: `${crud.numerator} / ${crud.denominator}`,
      pct: crud.percent,
      partialPct: Math.max(0, crud.including_partial_percent - crud.percent),
      sub: `${crud.percent.toFixed(1)}% verified (${crud.including_partial_numerator}/${crud.denominator} incl. partial)`,
      barClass: "bar-fill-memory",
    },
    {
      label: "Verified features",
      ratio: `${verified.numerator} / ${verified.denominator}`,
      pct: verified.percent,
      partialPct: Math.max(0, verified.including_partial_percent - verified.percent),
      sub: `${verified.percent.toFixed(1)}% strict (${verified.including_partial_numerator}/${verified.denominator} = ${verified.including_partial_percent.toFixed(1)}% incl. partial)`,
      barClass: "bar-fill-disk",
    },
  ];

  overviewWrap.textContent = "";
  for (const item of summaryItems) {
    const col = document.createElement("div");
    col.className = "compat-metric";

    const head = document.createElement("div");
    head.className = "compat-metric-head";
    const lbl = document.createElement("span");
    lbl.className = "compat-metric-label";
    lbl.textContent = item.label;
    const val = document.createElement("span");
    val.className = "compat-metric-val";
    val.textContent = item.ratio;
    head.append(lbl, val);

    const bar = document.createElement("div");
    bar.className = "stacked-bar";
    bar.setAttribute("role", "img");
    bar.setAttribute("aria-label", `${item.label}: ${item.ratio} (${item.pct.toFixed(1)}%)`);
    if (item.pct > 0) {
      const seg = document.createElement("span");
      seg.className = item.barClass;
      seg.style.width = `${item.pct.toFixed(2)}%`;
      bar.appendChild(seg);
    }
    if (item.partialPct > 0) {
      const pseg = document.createElement("span");
      pseg.className = "seg-partial";
      pseg.style.width = `${item.partialPct.toFixed(2)}%`;
      bar.appendChild(pseg);
    }

    const sub = document.createElement("span");
    sub.className = "compat-metric-sub";
    sub.textContent = item.sub;

    col.append(head, bar, sub);
    overviewWrap.appendChild(col);
  }

  // Layer 2: Category breakdown rows (clicking opens Explorer filtered to that category)
  let activeStatus = "all";
  let activeCategory = "all";
  let queryText = "";

  catWrap.textContent = "";
  const catTitles = new Map();
  if (catSelect) {
    catSelect.textContent = "";
    const allOpt = document.createElement("option");
    allOpt.value = "all";
    allOpt.textContent = `All categories (${data.categories.length})`;
    catSelect.appendChild(allOpt);
  }

  for (const cat of data.categories) {
    catTitles.set(cat.id, cat.title);
    const total = Math.max(1, cat.counts.total);

    const rowBtn = document.createElement("button");
    rowBtn.type = "button";
    rowBtn.className = "compat-cat-row";
    rowBtn.dataset.catId = cat.id;

    const titleSpan = document.createElement("span");
    titleSpan.className = "compat-cat-title";
    titleSpan.textContent = cat.title;

    const barCol = document.createElement("span");
    barCol.className = "compat-cat-bar-col";
    const bar = document.createElement("span");
    bar.className = "stacked-bar";
    bar.setAttribute("role", "img");
    bar.setAttribute(
      "aria-label",
      `${cat.title}: ${cat.counts.supported_verified} verified, ${cat.counts.supported_partial} partial, ` +
        `${cat.counts.supported_http_only} HTTP/CLI only, ${cat.counts.fail_closed_unsupported} fail-closed, ` +
        `${cat.counts.unverified} unverified, ${cat.counts.not_implemented} not implemented out of ${cat.counts.total}`
    );

    const segs = [
      ["seg-verified", cat.counts.supported_verified],
      ["seg-partial", cat.counts.supported_partial],
      ["seg-http", cat.counts.supported_http_only],
      ["seg-failclosed", cat.counts.fail_closed_unsupported],
      ["seg-unverified", cat.counts.unverified],
      ["seg-notimpl", cat.counts.not_implemented],
    ];
    for (const [cls, count] of segs) {
      if (count > 0) {
        const seg = document.createElement("span");
        seg.className = cls;
        seg.style.width = `${(count / total) * 100}%`;
        bar.appendChild(seg);
      }
    }
    barCol.appendChild(bar);

    const statSpan = document.createElement("span");
    statSpan.className = "compat-cat-stat";
    if (cat.counts.fail_closed_unsupported === cat.counts.total && cat.counts.total > 0) {
      statSpan.textContent = `${cat.counts.fail_closed_unsupported}/${cat.counts.total} fail-closed`;
    } else {
      statSpan.textContent = `${cat.counts.supported_verified}/${cat.counts.total} verified`;
    }

    rowBtn.append(titleSpan, barCol, statSpan);
    rowBtn.addEventListener("click", () => {
      activeCategory = cat.id;
      if (catSelect) catSelect.value = cat.id;
      if (explorerDetails) {
        explorerDetails.open = true;
        explorerDetails.scrollIntoView({ block: "nearest" });
      }
      renderRows();
    });
    catWrap.appendChild(rowBtn);

    if (catSelect) {
      const opt = document.createElement("option");
      opt.value = cat.id;
      opt.textContent = `${cat.title} (${cat.counts.total})`;
      catSelect.appendChild(opt);
    }
  }

  // Layer 3: Status filter controls with non-color symbol + label
  if (pillsWrap) {
    pillsWrap.textContent = "";
    const statusEntries = [
      { key: "all", label: `All (${data.total_catalog_features})`, symbol: "" },
      ...Object.entries(STATUS_META).map(([key, info]) => ({
        key,
        label: `${info.label} (${data.status_counts[key] || 0})`,
        symbol: info.symbol,
        cls: info.cls,
      })),
    ];
    for (const entry of statusEntries) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "status-filter-btn";
      btn.dataset.status = entry.key;
      btn.setAttribute("aria-pressed", String(entry.key === activeStatus));
      if (entry.symbol) {
        const sym = document.createElement("span");
        sym.className = `sym ${entry.cls}`;
        sym.setAttribute("aria-hidden", "true");
        sym.textContent = entry.symbol;
        btn.appendChild(sym);
      }
      btn.appendChild(document.createTextNode(entry.label));
      btn.addEventListener("click", () => {
        activeStatus = entry.key;
        for (const b of pillsWrap.querySelectorAll(".status-filter-btn")) {
          b.setAttribute("aria-pressed", String(b.dataset.status === activeStatus));
        }
        renderRows();
      });
      pillsWrap.appendChild(btn);
    }
  }

  function renderRows() {
    const q = queryText.trim().toLowerCase();
    const filtered = data.features.filter((f) => {
      if (activeStatus !== "all" && f.status !== activeStatus) return false;
      if (activeCategory !== "all" && f.category !== activeCategory) return false;
      if (q) {
        const hay = `${f.name} ${f.id} ${f.category} ${catTitles.get(f.category) || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (metaLine) {
      metaLine.textContent = `Showing ${filtered.length} of ${data.features.length} cataloged MongoDB features`;
    }

    tbody.textContent = "";
    if (filtered.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.textContent = "No features match the current search and filter criteria.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const feat of filtered) {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const nameStrong = document.createElement("strong");
      nameStrong.textContent = feat.name;
      const idSpan = document.createElement("span");
      idSpan.className = "feat-id";
      idSpan.textContent = feat.id;
      tdName.append(nameStrong, idSpan);

      const tdCat = document.createElement("td");
      tdCat.textContent = catTitles.get(feat.category) || feat.category;

      const tdStatus = document.createElement("td");
      const meta = STATUS_META[feat.status] || { label: feat.status, symbol: "•", cls: "sym-unverified" };
      const statusWrap = document.createElement("span");
      statusWrap.className = "status-cell";
      const sym = document.createElement("span");
      sym.className = `sym ${meta.cls}`;
      sym.setAttribute("aria-hidden", "true");
      sym.textContent = meta.symbol;
      statusWrap.append(sym, document.createTextNode(meta.label));
      tdStatus.appendChild(statusWrap);

      const tdNotes = document.createElement("td");
      const parts = [];
      if (feat.evidence_count > 0) {
        parts.push(`${feat.evidence_count} live compat case${feat.evidence_count === 1 ? "" : "s"}`);
      }
      if (feat.wire_rejection_error && feat.wire_rejection_error.code !== undefined) {
        parts.push(`Wire error ${feat.wire_rejection_error.code} (${feat.wire_rejection_error.code_name || "error"})`);
      }
      if (feat.http_alternative) {
        parts.push(`Alt: ${feat.http_alternative}`);
      }
      if (Array.isArray(feat.caveats) && feat.caveats.length > 0) {
        parts.push(feat.caveats.join("; "));
      }
      tdNotes.textContent = parts.length ? parts.join(" · ") : "—";

      tr.append(tdName, tdCat, tdStatus, tdNotes);
      tbody.appendChild(tr);
    }
  }

  if (searchInput) {
    searchInput.addEventListener("input", () => {
      queryText = searchInput.value;
      renderRows();
    });
  }
  if (catSelect) {
    catSelect.addEventListener("change", () => {
      activeCategory = catSelect.value;
      renderRows();
    });
  }

  renderRows();

  // Populate Out of Scope items in Documentation -> Limitations
  const oosList = document.getElementById("docs-oos-list");
  if (oosList && Array.isArray(data.out_of_scope) && data.out_of_scope.length > 0) {
    oosList.textContent = "";
    for (const item of data.out_of_scope) {
      const li = document.createElement("li");
      const strong = document.createElement("strong");
      strong.textContent = `${item.name}: `;
      li.append(strong, document.createTextNode(item.reason));
      oosList.appendChild(li);
    }
  }
}

function renderSiteMeta(meta) {
  const tcEl = document.getElementById("doc-toolchain-ver");
  if (tcEl && meta.blood_toolchain) {
    tcEl.textContent = meta.blood_toolchain;
  }
  const colophonEl = document.getElementById("footer-colophon");
  if (colophonEl && meta.bloodb_version) {
    colophonEl.textContent =
      `v${meta.bloodb_version} · Pure safe Blood ${meta.blood_toolchain} · MIT License · Development & testing release`;
  }
}

export async function initDashboards() {
  try {
    const [compatResp, benchResp, metaResp] = await Promise.all([
      fetch("./data/compat_coverage.json"),
      fetch("./data/bench_summary.json"),
      fetch("./data/site_meta.json"),
    ]);
    if (benchResp.ok) {
      const benchData = await benchResp.json();
      renderHeroBenchmark(benchData);
      renderBenchmarksSection(benchData);
    }
    if (compatResp.ok) {
      const compatData = await compatResp.json();
      renderCompatDashboard(compatData);
    }
    if (metaResp.ok) {
      const metaData = await metaResp.json();
      renderSiteMeta(metaData);
    }
  } catch (err) {
    console.error("Failed to load site data:", err);
  }
}
