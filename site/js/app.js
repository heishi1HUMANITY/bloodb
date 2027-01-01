// Main entrypoint for the BlooDB static website:
// - Dark/Light theme switcher with SVG asset theme sync
// - Copy-to-clipboard buttons with live region announcements
// - Accessible ARIA tablists with keyboard navigation
// - Live Compatibility Dashboard & Benchmarks loader
// - Interactive WebAssembly Playground

import { initDashboards } from "./dashboard.js";
import { initPlayground } from "./playground.js";

function initTheme() {
  const toggleBtn = document.getElementById("theme-toggle");
  const root = document.documentElement;

  function applyTheme(theme) {
    root.dataset.theme = theme;
    if (toggleBtn) {
      const isLight = theme === "light";
      toggleBtn.setAttribute("aria-pressed", String(isLight));
      toggleBtn.textContent = isLight ? "Dark Mode" : "Light Mode";
    }
    for (const img of document.querySelectorAll("img[data-dark-src][data-light-src]")) {
      img.src = theme === "light" ? img.dataset.lightSrc : img.dataset.darkSrc;
    }
  }

  let initial = "dark";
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
        btn.textContent = "Copied!";
        if (announceEl) announceEl.textContent = `Copied "${text}" to clipboard.`;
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

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  initCopyButtons();
  initTabs();
  void initDashboards();
  initPlayground();
});
