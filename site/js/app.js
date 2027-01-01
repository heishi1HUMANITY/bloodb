// Main entrypoint for the BlooDB official website:
// - Dark/Light theme switcher with <meta name="color-scheme"> and brand SVG sync
// - Responsive mobile navigation drawer
// - Copy-to-clipboard buttons with live region announcements
// - Accessible ARIA tablists with keyboard navigation
// - Interactive "How it works" test lifecycle diagram
// - Data-driven Hero, Benchmark, and Compatibility visualizations
// - Interactive WebAssembly Playground

import { initDashboards } from "./dashboard.js";
import { initPlayground } from "./playground.js";

function initTheme() {
  const toggleBtn = document.getElementById("theme-toggle");
  const toggleLabel = document.getElementById("theme-toggle-label");
  const colorSchemeMeta = document.querySelector('meta[name="color-scheme"]');
  const root = document.documentElement;

  function applyTheme(theme) {
    const normalized = theme === "light" ? "light" : "dark";
    root.dataset.theme = normalized;
    if (colorSchemeMeta) {
      colorSchemeMeta.content = normalized;
    }
    if (toggleBtn) {
      const isLight = normalized === "light";
      toggleBtn.setAttribute("aria-pressed", String(isLight));
      toggleBtn.setAttribute("aria-label", isLight ? "Switch to dark theme" : "Switch to light theme");
      if (toggleLabel) {
        toggleLabel.textContent = isLight ? "Dark" : "Light";
      } else {
        toggleBtn.textContent = isLight ? "Dark" : "Light";
      }
    }
    for (const img of document.querySelectorAll("img[data-dark-src][data-light-src]")) {
      img.src = normalized === "light" ? img.dataset.lightSrc : img.dataset.darkSrc;
    }
  }

  let initial = root.dataset.theme === "light" ? "light" : "dark";
  try {
    const saved = window.localStorage.getItem("bloodb-theme");
    if (saved === "light" || saved === "dark") {
      initial = saved;
    }
  } catch {
    /* ignore storage errors */
  }

  applyTheme(initial);

  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      const next = root.dataset.theme === "light" ? "dark" : "light";
      applyTheme(next);
      try {
        window.localStorage.setItem("bloodb-theme", next);
      } catch {
        /* ignore storage errors */
      }
    });
  }

  window.addEventListener("storage", (ev) => {
    if (ev.key === "bloodb-theme" && (ev.newValue === "light" || ev.newValue === "dark")) {
      applyTheme(ev.newValue);
    }
  });
}

function initMobileNav() {
  const menuBtn = document.getElementById("nav-menu-btn");
  const drawer = document.getElementById("mobile-nav-drawer");
  if (!menuBtn || !drawer) return;

  function setOpen(open) {
    drawer.hidden = !open;
    menuBtn.setAttribute("aria-expanded", String(open));
    menuBtn.textContent = open ? "Close" : "Menu";
  }

  menuBtn.addEventListener("click", () => {
    setOpen(drawer.hidden);
  });

  for (const link of drawer.querySelectorAll("a")) {
    link.addEventListener("click", () => setOpen(false));
  }

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !drawer.hidden) {
      setOpen(false);
      menuBtn.focus();
    }
  });

  const mq = window.matchMedia("(min-width: 821px)");
  const onMediaChange = (e) => {
    if (e.matches && !drawer.hidden) setOpen(false);
  };
  if (mq.addEventListener) {
    mq.addEventListener("change", onMediaChange);
  }
}

function initCopyButtons() {
  const announceEl = document.getElementById("copy-live-region");
  for (const btn of document.querySelectorAll("[data-copy-text]")) {
    btn.addEventListener("click", async () => {
      const text = btn.dataset.copyText || "";
      const orig = btn.textContent;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        } else {
          const ta = document.createElement("textarea");
          ta.value = text;
          ta.style.position = "fixed";
          ta.style.opacity = "0";
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          ta.remove();
        }
        btn.textContent = "Copied";
        if (announceEl) announceEl.textContent = "Copied to clipboard.";
        window.setTimeout(() => {
          btn.textContent = orig;
        }, 1600);
      } catch {
        if (announceEl) announceEl.textContent = "Copy failed; select text manually.";
      }
    });
  }
}

function initTabs() {
  for (const tablist of document.querySelectorAll('[role="tablist"][data-managed-tabs]')) {
    const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));

    function activate(tab) {
      for (const t of tabs) {
        const selected = t === tab;
        t.setAttribute("aria-selected", String(selected));
        t.tabIndex = selected ? 0 : -1;
        const panelId = t.getAttribute("aria-controls");
        if (panelId) {
          const panel = document.getElementById(panelId);
          if (panel) panel.classList.toggle("hidden", !selected);
        }
      }
      if (typeof tab.scrollIntoView === "function") {
        tab.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    }

    tabs.forEach((tab, idx) => {
      tab.addEventListener("click", () => activate(tab));
      tab.addEventListener("keydown", (ev) => {
        let nextIdx = null;
        if (ev.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
        else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (ev.key === "Home") nextIdx = 0;
        else if (ev.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx !== null) {
          ev.preventDefault();
          activate(tabs[nextIdx]);
          tabs[nextIdx].focus();
        }
      });
    });
  }
}

function initDisclosureAnchors() {
  function openTargetDetails(id, scrollIntoView = false) {
    if (!id) return;
    const el = document.getElementById(id);
    if (!el) return;
    const details = el.tagName === "DETAILS" ? el : el.closest("details");
    if (details) details.open = true;
    if (scrollIntoView) {
      const reduced =
        Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
      window.requestAnimationFrame(() => {
        el.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
      });
    }
  }

  for (const link of document.querySelectorAll("[data-open-details]")) {
    link.addEventListener("click", (ev) => {
      const targetId = link.dataset.openDetails;
      if (!targetId) return;
      const el = document.getElementById(targetId);
      if (!el) return;
      ev.preventDefault();
      openTargetDetails(targetId, true);
      if (window.location.hash !== `#${targetId}`) {
        try {
          window.history.pushState(null, "", `#${targetId}`);
        } catch {
          window.location.hash = `#${targetId}`;
        }
      }
      const summary = el.tagName === "DETAILS" ? el.querySelector(":scope > summary") : null;
      if (summary && typeof summary.focus === "function") {
        summary.focus({ preventScroll: true });
      }
    });
  }

  const openFromHash = (shouldScroll) => {
    const hash = window.location.hash.replace(/^#/, "");
    if (hash) openTargetDetails(hash, shouldScroll);
  };
  openFromHash(false);
  window.addEventListener("hashchange", () => openFromHash(true));

  return () => {
    const hash = window.location.hash.replace(/^#/, "");
    if (!hash) return;
    const el = document.getElementById(hash);
    if (el && (el.tagName === "DETAILS" || el.closest("details"))) {
      openTargetDetails(hash, true);
    }
  };
}

function initLifecycleDiagram() {
  const stepItems = Array.from(document.querySelectorAll("#lifecycle-steps .lifecycle-step"));
  const svgs = Array.from(document.querySelectorAll(".arch-svg"));
  const playBtn = document.getElementById("lifecycle-play-btn");
  const resetBtn = document.getElementById("lifecycle-reset-btn");
  const statusEl = document.getElementById("lifecycle-status");
  if (!stepItems.length || !playBtn) return;

  const DEFAULT_CAPTION_HTML = statusEl ? statusEl.innerHTML : "";
  const STEP_CAPTIONS = [
    "01 Start — await start() spawns a local bloodb child process on an ephemeral port.",
    "02 Connect — Your MongoDB driver opens a Wire Protocol TCP session to db.getUri().",
    "03 Query → — Tests → Driver → BlooDB Engine → Storage (OP_MSG BSON request).",
    "04 ← Result — Storage → BlooDB Engine → Driver → Tests (BSON response).",
    "05 Dispose — await db.stop() terminates the process and releases memory.",
  ];

  let timer = null;
  let activeIndex = -1;

  function clearDiagramHighlights() {
    for (const svg of svgs) {
      svg.classList.remove("has-active-step");
    }
    for (const el of document.querySelectorAll(".arch-node.is-active, .arch-edge.is-active")) {
      el.classList.remove("is-active");
    }
  }

  function stopPlayback() {
    if (timer !== null) {
      window.clearInterval(timer);
      timer = null;
    }
    playBtn.textContent = "▶ Run lifecycle";
    playBtn.setAttribute("aria-pressed", "false");
  }

  function setStep(idx) {
    activeIndex = idx;
    clearDiagramHighlights();
    stepItems.forEach((item, i) => {
      const btn = item.querySelector(".lifecycle-step-btn");
      if (btn) btn.setAttribute("aria-pressed", String(i === idx));
    });

    if (idx < 0 || idx >= stepItems.length) {
      if (statusEl) statusEl.innerHTML = DEFAULT_CAPTION_HTML;
      return;
    }

    for (const svg of svgs) {
      svg.classList.add("has-active-step");
    }

    const item = stepItems[idx];
    const nodes = (item.dataset.nodes || "").split(",").filter(Boolean);
    const edges = (item.dataset.edges || "").split(",").filter(Boolean);

    for (const n of nodes) {
      for (const svgNode of document.querySelectorAll(`[data-arch-node="${n}"]`)) {
        svgNode.classList.add("is-active");
      }
    }
    for (const e of edges) {
      for (const svgEdge of document.querySelectorAll(`[data-arch-edge="${e}"]`)) {
        svgEdge.classList.add("is-active");
      }
    }

    if (statusEl) {
      statusEl.textContent = STEP_CAPTIONS[idx] || "";
    }
  }

  stepItems.forEach((item, idx) => {
    const btn = item.querySelector(".lifecycle-step-btn");
    if (!btn) return;
    btn.addEventListener("click", () => {
      stopPlayback();
      setStep(activeIndex === idx ? -1 : idx);
    });
  });

  playBtn.addEventListener("click", () => {
    if (timer !== null) {
      stopPlayback();
      return;
    }
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const intervalMs = reduced ? 1500 : 1100;
    let current = 0;
    setStep(current);
    playBtn.textContent = "■ Stop";
    playBtn.setAttribute("aria-pressed", "true");
    timer = window.setInterval(() => {
      current += 1;
      if (current >= stepItems.length) {
        stopPlayback();
        return;
      }
      setStep(current);
    }, intervalMs);
  });

  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      stopPlayback();
      setStep(-1);
    });
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  initMobileNav();
  initCopyButtons();
  initTabs();
  const resyncDisclosureHash = initDisclosureAnchors();
  initLifecycleDiagram();
  void initDashboards().then(() => {
    resyncDisclosureHash();
  });
  initPlayground();
});
