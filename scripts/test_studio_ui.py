#!/usr/bin/env python3
"""Behavioral HTML and JavaScript tests for embedded BlooDB Studio (`app/bloodb/studio.blood`)."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
STUDIO_BLOOD_PATH = REPO_ROOT / "app" / "bloodb" / "studio.blood"


def extract_studio_html_and_script() -> tuple[str, str]:
    src = STUDIO_BLOOD_PATH.read_text(encoding="utf-8")
    head_m = re.search(r'priv const STUDIO_HTML_HEAD: str = r#"(.*?)"#', src, re.DOTALL)
    tail_m = re.search(r'priv const STUDIO_HTML_TAIL: str = r#"(.*?)"#', src, re.DOTALL)
    if not head_m or not tail_m:
        raise AssertionError("Failed to extract STUDIO_HTML_HEAD / STUDIO_HTML_TAIL from app/bloodb/studio.blood")
    html = f"{head_m.group(1)}0.3.2-test{tail_m.group(1)}"
    script_m = re.search(r"<script>(.*?)</script>", html, re.DOTALL)
    if not script_m:
        raise AssertionError("Failed to extract <script> block from Studio HTML")
    return html, script_m.group(1)


NODE_HARNESS = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const payload = JSON.parse(fs.readFileSync(0, "utf8"));
const scriptCode = payload.script;

function makeElement(id, initialClasses = [], tagName = "div") {
  const classes = new Set(initialClasses);
  const attrs = new Map();
  let _innerHTML = "";
  let _className = Array.from(classes).join(" ");
  const el = {
    id,
    tagName: String(tagName).toUpperCase(),
    type: "",
    value: "",
    checked: false,
    textContent: "",
    dataset: {},
    style: {},
    open: false,
    innerHTMLWrites: 0,
    children: [],
    focusCount: 0,
    _doc: null,
    appendChild(child) {
      child.parentNode = el;
      this.children.push(child);
      return child;
    },
    contains(target) {
      if (target === el) return true;
      for (const ch of this.children) {
        if (ch === target || (ch.contains && ch.contains(target))) return true;
      }
      return false;
    },
    setAttribute(k, v) { attrs.set(String(k), String(v)); },
    getAttribute(k) { return attrs.has(String(k)) ? attrs.get(String(k)) : null; },
    removeAttribute(k) { attrs.delete(String(k)); },
    focus() {
      el.focusCount += 1;
      if (el._doc) el._doc.activeElement = el;
    },
    showModal() { el.open = true; attrs.set("open", ""); },
    close() { el.open = false; attrs.delete("open"); },
    querySelector(sel) {
      if (sel === "[data-edit-box]") {
        if (!el._editBox) {
          el._editBox = makeElement("", ["hidden"], "div");
          el._editBox._doc = el._doc;
          el._editTa = makeElement("", [], "textarea");
          el._editTa._doc = el._doc;
          el._editBox.appendChild(el._editTa);
          el._editBox.querySelector = (s) => (s === "textarea" ? el._editTa : null);
          el.appendChild(el._editBox);
        }
        return el._editBox;
      }
      if (sel === '[data-act="edit"]') {
        if (!el._editBtn) { el._editBtn = makeElement("", ["sm"], "button"); el._editBtn._doc = el._doc; el.appendChild(el._editBtn); }
        return el._editBtn;
      }
      if (sel === '[data-act="del"]') {
        if (!el._delBtn) { el._delBtn = makeElement("", ["sm"], "button"); el._delBtn._doc = el._doc; el.appendChild(el._delBtn); }
        return el._delBtn;
      }
      if (sel === '[data-act="save"]') {
        if (!el._saveBtn) { el._saveBtn = makeElement("", ["sm", "primary"], "button"); el._saveBtn._doc = el._doc; el.appendChild(el._saveBtn); }
        return el._saveBtn;
      }
      if (sel === '[data-act="cancel"]') {
        if (!el._cancelBtn) { el._cancelBtn = makeElement("", ["sm"], "button"); el._cancelBtn._doc = el._doc; el.appendChild(el._cancelBtn); }
        return el._cancelBtn;
      }
      return null;
    },
    classList: {
      add(...xs) {
        for (const x of xs) classes.add(x);
        _className = Array.from(classes).join(" ");
      },
      remove(...xs) {
        for (const x of xs) classes.delete(x);
        _className = Array.from(classes).join(" ");
      },
      contains(x) { return classes.has(x); },
      toggle(x, force) {
        const on = force === undefined ? !classes.has(x) : Boolean(force);
        if (on) classes.add(x); else classes.delete(x);
        _className = Array.from(classes).join(" ");
        return on;
      },
    },
    get className() { return _className; },
    set className(v) {
      _className = String(v);
      classes.clear();
      for (const tok of _className.split(/\s+/).filter(Boolean)) classes.add(tok);
    },
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) {
      el.innerHTMLWrites += 1;
      _innerHTML = String(v);
      if (_innerHTML === "") el.children.length = 0;
    },
  };
  return el;
}

function createStudioEnv({ pathname = "/", fetchHandler, statsHandler, initialCollections = [] }) {
  const els = new Map();
  const doc = {
    activeElement: null,
    getElementById: null,
    querySelectorAll: null,
    createElement: null,
    addEventListener: () => {},
  };

  const reg = (id, classes = [], tag = "div") => {
    const e = makeElement(id, classes, tag);
    e._doc = doc;
    els.set(id, e);
    return e;
  };

  reg("ops-auth-warn", ["notice", "warn", "hidden"]);
  reg("toast", ["toast", "hidden"]);
  reg("toast-alert", ["toast", "err", "hidden"]);
  reg("toast-alert-msg", [], "span");
  reg("toast-alert-close", ["sm"], "button");
  reg("confirm-dialog", ["confirm-dlg"], "dialog");
  reg("confirm-title", ["dlg-title"], "h2");
  reg("confirm-msg", ["dlg-msg"], "p");
  reg("confirm-ok", ["sm", "primary"], "button");
  reg("confirm-cancel", ["sm"], "button");
  reg("ops-pitr", [], "pre");
  const bkDest = reg("bk-dest", [], "input");
  bkDest.setAttribute("aria-describedby", "bk-root-hint");
  const pitrSrc = reg("pitr-src", [], "input");
  pitrSrc.setAttribute("aria-describedby", "pitr-root-hint");
  const pitrDest = reg("pitr-dest", [], "input");
  pitrDest.setAttribute("aria-describedby", "pitr-root-hint");
  reg("pitr-lsn", [], "input");
  reg("api-key", [], "input");
  reg("new-col", [], "input");
  reg("col-list", ["col-list"]);
  reg("insert-box", ["hidden"]);
  reg("insert-json", [], "textarea").value = '{"name":"Ada"}';
  reg("btn-toggle-insert", [], "button");
  reg("btn-run-query", ["primary"], "button");
  reg("q-filter", [], "textarea").value = "{}";
  reg("q-sort", [], "textarea").value = "{}";
  reg("q-proj", [], "textarea").value = "{}";
  reg("q-limit", [], "input").value = "25";
  reg("docs-out");
  reg("ix-list");
  reg("ix-keys", [], "input").value = '{"name":1}';
  reg("ix-name", [], "input");
  reg("ix-unique", [], "input");
  reg("ix-sparse", [], "input");
  reg("sc-json", [], "textarea").value = '{"type":"object"}';
  reg("sc-level", [], "select").value = "strict";
  reg("btn-set-schema", ["primary", "sm"], "button");
  reg("btn-run-pitr", ["sm"], "button");
  reg("btn-tx-begin", ["sm"], "button");
  reg("btn-tx-commit", ["sm", "primary", "hidden"], "button");
  reg("btn-tx-abort", ["sm", "hidden"], "button");
  reg("tx-badge", ["badge", "tx", "hidden"], "span");

  const tabNames = ["explorer", "agg", "indexes", "search", "schema", "ops", "tx"];
  const tabButtons = tabNames.map((t, i) => {
    const b = reg("tab-btn-" + t, i === 0 ? ["tab", "active"] : ["tab"], "button");
    b.dataset.tab = t;
    b.setAttribute("role", "tab");
    b.setAttribute("aria-selected", i === 0 ? "true" : "false");
    b.setAttribute("tabindex", i === 0 ? "0" : "-1");
    reg("tab-" + t, i === 0 ? [] : ["hidden"]);
    return b;
  });

  const getEl = (id) => {
    if (!els.has(id)) reg(id);
    return els.get(id);
  };

  doc.getElementById = getEl;
  doc.querySelectorAll = (sel) => {
    if (sel === ".tab") return tabButtons;
    if (sel === ".col-item") return getEl("col-list").children;
    return [];
  };
  doc.createElement = (tag) => {
    const e = makeElement("", [], tag);
    e._doc = doc;
    return e;
  };

  const storage = new Map();
  const calls = [];
  const timers = [];
  let nextTimerId = 1;
  let statsCollections = initialCollections;

  const ctx = {
    console,
    BigInt,
    Number,
    JSON,
    Object,
    Array,
    String,
    Error,
    RegExp,
    Promise,
    location: { pathname },
    sessionStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    setTimeout: (fn, ms) => {
      const id = nextTimerId++;
      timers.push({ id, ms, fn, cleared: false });
      return id;
    },
    clearTimeout: (id) => {
      const t = timers.find((x) => x.id === id);
      if (t) t.cleared = true;
    },
    document: doc,
    fetch: async (url, opts) => {
      const reqBody = JSON.parse(opts.body);
      calls.push({ url, headers: opts.headers, body: reqBody });
      if (reqBody.action === "stats") {
        if (statsHandler) return statsHandler(reqBody, url, opts);
        return {
          text: async () => JSON.stringify({
            ok: true,
            result: { lastLsn: 10, checkpointGen: 1, walBytes: 128, totalDocuments: 3, collections: statsCollections },
          }),
        };
      }
      return fetchHandler(reqBody, url, opts);
    },
  };

  vm.createContext(ctx);
  vm.runInContext(scriptCode, ctx, { filename: "studio.blood.js" });
  return {
    ctx,
    doc,
    getEl,
    calls,
    timers,
    tabButtons,
    setCollections: (cols) => { statsCollections = cols; },
    async confirmNext(accept = true) {
      await Promise.resolve();
      const btn = getEl(accept ? "confirm-ok" : "confirm-cancel");
      assert.equal(getEl("confirm-dialog").open, true, "confirm dialog must be open");
      assert.equal(doc.activeElement, getEl("confirm-cancel"), "Cancel button must receive initial dialog focus");
      btn.onclick();
    },
  };
}

(async () => {
  // 1. Hot backup: authIncluded=false -> visible alert + warn toast (6000ms); authIncluded=true -> clears alert + ok toast; errors -> manual-dismiss #toast-alert (no auto-hide timer)
  {
    let nextResp = null;
    const { ctx, getEl, calls, timers } = createStudioEnv({
      fetchHandler: async () => ({ text: async () => JSON.stringify(nextResp) }),
    });
    await Promise.resolve();
    calls.length = 0;

    // Empty bk-dest fails locally with field-level aria-invalid & preserves bk-root-hint
    getEl("bk-dest").value = "   ";
    await ctx.runBackup();
    assert.equal(calls.length, 0);
    assert.equal(getEl("bk-dest").getAttribute("aria-invalid"), "true");
    assert.equal(getEl("bk-dest").getAttribute("aria-describedby"), "bk-root-hint bk-dest-err");
    assert.equal(getEl("toast-alert").classList.contains("hidden"), false);

    getEl("bk-dest").value = "nightly-snap";
    nextResp = { ok: true, result: { destDir: "/backups/nightly-snap", lastLsn: 7, authIncluded: false } };
    await ctx.runBackup();

    assert.equal(getEl("bk-dest").getAttribute("aria-invalid"), null);
    assert.equal(getEl("bk-dest").getAttribute("aria-describedby"), "bk-root-hint");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/api");
    assert.deepEqual(calls[0].body, { action: "backup", destDir: "nightly-snap" });
    assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), false, "alert must be visible on authIncluded=false");
    assert.match(getEl("ops-auth-warn").textContent, /Hot backup succeeded with authIncluded=false/);
    assert.match(getEl("ops-auth-warn").textContent, /auth\.bdb/);
    assert.equal(getEl("toast").className, "toast warn");
    assert.match(getEl("toast").textContent, /authIncluded=false/);
    assert.equal(timers[timers.length - 1].ms, 6000);
    assert.equal(getEl("ops-auth-warn").innerHTMLWrites, 0);
    assert.equal(getEl("toast").innerHTMLWrites, 0);

    // Next backup with authIncluded=true clears prior alert
    nextResp = { ok: true, result: { destDir: "/backups/root-snap", lastLsn: 8, authIncluded: true } };
    await ctx.runBackup();
    assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), true, "alert must hide on authIncluded=true");
    assert.equal(getEl("ops-auth-warn").textContent, "");
    assert.equal(getEl("toast").className, "toast ok");
    assert.equal(getEl("toast").textContent, "Backup created (auth.bdb included)");
    assert.equal(timers[timers.length - 1].ms, 3400);

    // Fail-closed on missing, null, string "true", or numeric 1 authIncluded
    for (const badResult of [
      { destDir: "/backups/missing", lastLsn: 9 },
      { destDir: "/backups/null", lastLsn: 9, authIncluded: null },
      { destDir: "/backups/str", lastLsn: 9, authIncluded: "true" },
      { destDir: "/backups/num", lastLsn: 9, authIncluded: 1 },
    ]) {
      nextResp = { ok: true, result: badResult };
      await ctx.runBackup();
      assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), false, "missing/non-bool authIncluded must fail closed");
      assert.match(getEl("ops-auth-warn").textContent, /authIncluded was not confirmed/);
      assert.equal(getEl("toast").className, "toast warn");
      assert.match(getEl("toast").textContent, /authIncluded unverified/);
    }

    // 403 error clears visible warning banner and displays sanitized error in manual-dismiss #toast-alert (NO auto-hide timer)
    const timersBeforeErr = timers.length;
    const xssPayload = "<img src=x onerror=alert(1)>";
    nextResp = { ok: false, code: "FORBIDDEN", error: "Network Backup is disabled " + xssPayload };
    await ctx.runBackup();
    assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), true, "error must clear stale auth warning");
    assert.equal(getEl("ops-auth-warn").textContent, "");
    assert.equal(getEl("toast-alert").className, "toast err");
    assert.match(getEl("toast-alert-msg").textContent, /FORBIDDEN: Network Backup is disabled/);
    assert.equal(timers.length, timersBeforeErr, "error alert must NOT auto-hide via setTimeout");
    assert.equal(getEl("ops-pitr").innerHTMLWrites, 0);
    assert.equal(getEl("ops-auth-warn").innerHTMLWrites, 0);
    assert.equal(getEl("toast-alert").innerHTMLWrites, 0);
    assert.equal(getEl("toast-alert-msg").innerHTMLWrites, 0);
    ctx.dismissAlert();
    assert.equal(getEl("toast-alert").classList.contains("hidden"), true);
    assert.equal(getEl("toast-alert-msg").textContent, "");
  }

  // 2. PITR restore: confirmation dialog gating, sourceDir omission/inclusion, authIncluded states, CGI endpoint detection
  {
    let nextResp = null;
    const { ctx, doc, getEl, calls, confirmNext } = createStudioEnv({
      pathname: "/cgi-bin/bloodb.cgi",
      fetchHandler: async () => ({ text: async () => JSON.stringify(nextResp) }),
    });
    await Promise.resolve();
    calls.length = 0;

    // Cancelling PITR confirmation dialog must NOT issue RPC and must restore focus to #btn-run-pitr
    getEl("pitr-src").value = "   ";
    getEl("pitr-dest").value = "restored-1";
    getEl("pitr-lsn").value = "";
    const pitrCancel = ctx.runPitr();
    await confirmNext(false);
    await pitrCancel;
    assert.equal(calls.length, 0, "cancelling PITR confirmation must not invoke fetch");
    assert.equal(doc.activeElement, getEl("btn-run-pitr"));

    // Confirming PITR with blank sourceDir omitted; authIncluded=false surfaces PITR alert
    nextResp = { ok: true, result: { destDir: "/backups/restored-1", restoredLsn: 42, authIncluded: false } };
    const p1 = ctx.runPitr();
    await confirmNext(true);
    await p1;

    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/cgi-bin/bloodb.cgi");
    assert.deepEqual(calls[0].body, { action: "restorePitr", destDir: "restored-1" });
    assert.equal("sourceDir" in calls[0].body, false);
    assert.equal("targetLsn" in calls[0].body, false);
    assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), false);
    assert.match(getEl("ops-auth-warn").textContent, /PITR restore succeeded with authIncluded=false/);
    assert.equal(getEl("toast").className, "toast warn");
    assert.match(getEl("toast").textContent, /PITR restored LSN 42 \(authIncluded=false/);

    // Explicit sourceDir + valid targetLsn + authIncluded=true
    getEl("pitr-src").value = "nightly-snap";
    getEl("pitr-dest").value = "restored-2";
    getEl("pitr-lsn").value = "0";
    nextResp = { ok: true, result: { destDir: "/backups/restored-2", restoredLsn: 0, authIncluded: true } };
    const p2 = ctx.runPitr();
    await confirmNext(true);
    await p2;

    assert.deepEqual(calls[1].body, {
      action: "restorePitr",
      destDir: "restored-2",
      sourceDir: "nightly-snap",
      targetLsn: 0,
    });
    assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), true);
    assert.equal(getEl("toast").className, "toast ok");
    assert.equal(getEl("toast").textContent, "PITR restored LSN 0 (auth.bdb included)");

    // Missing authIncluded and null restoredLsn on PITR fail closed and format '?' cleanly
    nextResp = { ok: true, result: { destDir: "/backups/restored-3", restoredLsn: null } };
    const p3 = ctx.runPitr();
    await confirmNext(true);
    await p3;
    assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), false);
    assert.match(getEl("ops-auth-warn").textContent, /PITR restore succeeded, but authIncluded was not confirmed/);
    assert.equal(getEl("toast").className, "toast warn");
    assert.match(getEl("toast").textContent, /PITR restored LSN \? \(authIncluded unverified/);

    // Large >53-bit LSN encodes as Extended JSON $numberLong and formats cleanly in toast
    getEl("pitr-lsn").value = "9007199254740993";
    nextResp = {
      ok: true,
      result: { destDir: "/backups/restored-big", restoredLsn: { "$numberLong": "9007199254740993" }, authIncluded: true },
    };
    const p4 = ctx.runPitr();
    await confirmNext(true);
    await p4;
    assert.deepEqual(calls[3].body.targetLsn, { "$numberLong": "9007199254740993" });
    assert.equal(getEl("toast").textContent, "PITR restored LSN 9007199254740993 (auth.bdb included)");

    // Exact i64::MAX is accepted as $numberLong
    getEl("pitr-lsn").value = "9223372036854775807";
    const p5 = ctx.runPitr();
    await confirmNext(true);
    await p5;
    assert.deepEqual(calls[4].body.targetLsn, { "$numberLong": "9223372036854775807" });

    // Malformed / negative / scientific / decimal / overflow targetLsn MUST fail locally with aria-invalid without opening dialog or invoking fetch
    const callsBeforeInvalid = calls.length;
    for (const badLsn of ["1e2", "2.9", "-1", "+5", "12abc", "9223372036854775808"]) {
      getEl("pitr-lsn").value = badLsn;
      await ctx.runPitr();
      assert.equal(calls.length, callsBeforeInvalid, `invalid targetLsn ${badLsn} must not issue RPC`);
      assert.equal(getEl("confirm-dialog").open, false, "invalid targetLsn must not open confirmation dialog");
      assert.equal(getEl("pitr-lsn").getAttribute("aria-invalid"), "true");
      assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), true);
      assert.equal(getEl("toast-alert").className, "toast err");
      assert.match(getEl("toast-alert-msg").textContent, /targetLsn/);
    }
  }

  // 3. WCAG 2.2 AA behaviors: tabs keyboard nav, semantic sidebar buttons + focus restoration, non-silent guards, disclosure aria-expanded, and destructive confirmations
  {
    const { ctx, doc, getEl, calls, tabButtons, confirmNext } = createStudioEnv({
      initialCollections: [{ name: "users", docs: 2 }, { name: "orders", docs: 1 }],
      fetchHandler: async (reqBody) => {
        if (reqBody.action === "find") {
          return {
            text: async () => JSON.stringify({
              ok: true,
              result: {
                stats: { plan: "COLLSCAN", keysExamined: 0, docsExamined: 1, nReturned: 1, elapsedUs: 12 },
                documents: [{ _id: "u1", name: "Ada" }],
              },
            }),
          };
        }
        if (reqBody.action === "listIndexes") {
          return {
            text: async () => JSON.stringify({
              ok: true,
              result: { indexes: [{ name: "_id_", key: { _id: 1 } }, { name: "name_1", key: { name: 1 } }] },
            }),
          };
        }
        if (reqBody.action === "beginTransaction") {
          return { text: async () => JSON.stringify({ ok: true, result: { txId: "tx-1", readLsn: 10 } }) };
        }
        return { text: async () => JSON.stringify({ ok: true, result: {} }) };
      },
    });
    await new Promise((r) => setImmediate(r));

    // Sidebar collection items must be semantic <button type="button"> with aria-current="true" on active
    const colBtns = getEl("col-list").children;
    assert.equal(colBtns.length, 2);
    assert.equal(colBtns[0].tagName, "BUTTON");
    assert.equal(colBtns[0].type, "button");
    assert.equal(colBtns[0].getAttribute("aria-current"), "true");
    assert.equal(colBtns[1].getAttribute("aria-current"), null);
    assert.match(colBtns[0].getAttribute("aria-label"), /users \(2 documents\)/);

    // Focus restoration on refreshStats() when focus is on a collection button
    colBtns[1].focus();
    await ctx.refreshStats();
    assert.equal(doc.activeElement.dataset.name, "orders", "refreshStats must restore focus to the previously focused collection button");

    // WAI-ARIA tabs keyboard navigation (ArrowRight, End, Home, ArrowLeft)
    let prevented = false;
    ctx.onTabKeydown({ key: "ArrowRight", target: tabButtons[0], preventDefault: () => { prevented = true; } });
    assert.equal(prevented, true);
    assert.equal(tabButtons[1].getAttribute("aria-selected"), "true");
    assert.equal(tabButtons[1].getAttribute("tabindex"), "0");
    assert.equal(tabButtons[0].getAttribute("aria-selected"), "false");
    assert.equal(tabButtons[0].getAttribute("tabindex"), "-1");
    assert.equal(doc.activeElement, tabButtons[1]);

    ctx.onTabKeydown({ key: "End", target: tabButtons[1], preventDefault: () => {} });
    assert.equal(tabButtons[6].getAttribute("aria-selected"), "true");
    assert.equal(doc.activeElement, tabButtons[6]);

    ctx.onTabKeydown({ key: "Home", target: tabButtons[6], preventDefault: () => {} });
    assert.equal(tabButtons[0].getAttribute("aria-selected"), "true");
    assert.equal(doc.activeElement, tabButtons[0]);

    // + Insert Doc disclosure aria-expanded + focus management
    ctx.toggleInsert();
    assert.equal(getEl("btn-toggle-insert").getAttribute("aria-expanded"), "true");
    assert.equal(doc.activeElement, getEl("insert-json"));
    ctx.toggleInsert();
    assert.equal(getEl("btn-toggle-insert").getAttribute("aria-expanded"), "false");
    assert.equal(doc.activeElement, getEl("btn-toggle-insert"));

    // Empty addCol() surfaces inline field error instead of silent return
    getEl("new-col").value = "   ";
    ctx.addCol();
    assert.equal(getEl("new-col").getAttribute("aria-invalid"), "true");
    assert.equal(doc.activeElement, getEl("new-col"));
    assert.match(getEl("toast-alert-msg").textContent, /collection name/i);

    // Invalid JSON in #q-filter sets aria-invalid + focuses #q-filter
    getEl("q-filter").value = "{bad json";
    await ctx.runFind();
    assert.equal(getEl("q-filter").getAttribute("aria-invalid"), "true");
    assert.equal(doc.activeElement, getEl("q-filter"));
    getEl("q-filter").value = "{}";

    // Transaction focus restoration + abortTransaction confirmation dialog
    await ctx.txBegin();
    assert.equal(doc.activeElement, getEl("btn-tx-commit"), "txBegin must move focus to Commit button");
    calls.length = 0;
    const abortCancel = ctx.txAbort();
    await confirmNext(false);
    await abortCancel;
    assert.equal(calls.length, 0, "cancelling abortTransaction must not call RPC");
    assert.equal(doc.activeElement, getEl("btn-tx-abort"));

    const abortOk = ctx.txAbort();
    await confirmNext(true);
    await abortOk;
    assert.equal(calls[0].body.action, "abortTransaction");
    assert.equal(doc.activeElement, getEl("btn-tx-begin"), "txAbort must restore focus to Begin Tx button");

    // setSchema confirmation dialog gating
    calls.length = 0;
    const scCancel = ctx.saveSchema();
    await confirmNext(false);
    await scCancel;
    assert.equal(calls.length, 0, "cancelling setSchema must not call RPC");
    const scOk = ctx.saveSchema();
    await confirmNext(true);
    await scOk;
    assert.equal(calls[0].body.action, "setSchema");

    // deleteOne confirmation dialog gating + contextual labels
    await ctx.runFind();
    const docCard = getEl("docs-out").children[0];
    assert.match(docCard.innerHTML, /aria-label="Edit document &quot;u1&quot;"/);
    assert.match(docCard.innerHTML, /aria-label="Delete document &quot;u1&quot;"/);
    assert.match(docCard.innerHTML, /aria-label="Save document &quot;u1&quot;"/);
    assert.match(docCard.innerHTML, /aria-label="Cancel editing document &quot;u1&quot;"/);
    assert.match(docCard.innerHTML, /<pre tabindex="0" role="region" aria-label="Document &quot;u1&quot; JSON">/);
    assert.match(docCard.innerHTML, /<label for="doc-edit-ta-0" class="lbl">Edit document &quot;u1&quot; JSON<\/label>/);

    // Inline Edit / Cancel disclosure state & focus restoration
    docCard._editBtn.onclick();
    assert.equal(docCard._editBtn.getAttribute("aria-expanded"), "true");
    assert.equal(doc.activeElement, docCard._editTa);
    docCard._cancelBtn.onclick();
    assert.equal(docCard._editBtn.getAttribute("aria-expanded"), "false");
    assert.equal(doc.activeElement, docCard._editBtn);

    // Delete confirmation
    calls.length = 0;
    const delCancel = docCard._delBtn.onclick();
    await confirmNext(false);
    await delCancel;
    assert.equal(calls.length, 0, "cancelling deleteOne must not call RPC");
    const delOk = docCard._delBtn.onclick();
    await confirmNext(true);
    await delOk;
    assert.equal(calls[0].body.action, "deleteOne");

    // dropIndex confirmation dialog gating + contextual label
    await ctx.loadIndexes();
    const ixRows = getEl("ix-list").children;
    const dropBtn = ixRows[1].children[0];
    assert.equal(dropBtn.getAttribute("aria-label"), "Drop index name_1 on users");
    calls.length = 0;
    const dropCancel = dropBtn.onclick();
    await confirmNext(false);
    await dropCancel;
    assert.equal(calls.length, 0, "cancelling dropIndex must not call RPC");
    const dropOk = dropBtn.onclick();
    await confirmNext(true);
    await dropOk;
    assert.equal(calls[0].body.action, "dropIndex");

    // Non-silent !activeCol guard
    ctx.selectCol("");
    ctx.dismissAlert();
    await ctx.runExplain();
    assert.equal(getEl("toast-alert").classList.contains("hidden"), false);
    assert.match(getEl("toast-alert-msg").textContent, /Select or create a collection first/);
  }

  // 4. Required JSON fields reject blank/whitespace input (zero RPCs, aria-invalid, focus) while preserving explicit '{}' and optional query defaults
  {
    const { ctx, doc, getEl, calls, confirmNext } = createStudioEnv({
      initialCollections: [{ name: "users", docs: 1 }],
      fetchHandler: async (reqBody) => {
        if (reqBody.action === "find") {
          return {
            text: async () => JSON.stringify({
              ok: true,
              result: {
                stats: { plan: "COLLSCAN", keysExamined: 0, docsExamined: 1, nReturned: 1, elapsedUs: 5 },
                documents: [{ _id: "u1", name: "Ada" }],
              },
            }),
          };
        }
        if (reqBody.action === "explain") {
          return {
            text: async () => JSON.stringify({
              ok: true,
              result: { plan: "COLLSCAN", keysExamined: 0, docsExamined: 1, nReturned: 1, elapsedUs: 3 },
            }),
          };
        }
        if (reqBody.action === "insertOne") {
          return { text: async () => JSON.stringify({ ok: true, result: { insertedId: "u2" } }) };
        }
        return { text: async () => JSON.stringify({ ok: true, result: {} }) };
      },
    });
    await new Promise((r) => setImmediate(r));
    await ctx.runFind();
    const docCard = getEl("docs-out").children[0];
    calls.length = 0;

    // 4a. Blank/whitespace #insert-json must NOT send insertOne
    for (const blank of ["", "   \n\t "]) {
      getEl("insert-json").value = blank;
      await ctx.doInsert();
      assert.equal(calls.length, 0, "blank #insert-json must issue zero RPC writes");
      assert.equal(getEl("insert-json").getAttribute("aria-invalid"), "true");
      assert.equal(doc.activeElement, getEl("insert-json"));
    }
    // Explicit '{}' in #insert-json must still succeed
    getEl("insert-json").value = "{}";
    await ctx.doInsert();
    assert.equal(calls[0].body.action, "insertOne");
    assert.deepEqual(calls[0].body.document, {});
    assert.equal(getEl("insert-json").getAttribute("aria-invalid"), null);

    // 4b. Blank/whitespace inline document editor must NOT send updateOne
    await ctx.runFind();
    const editCard = getEl("docs-out").children[0];
    calls.length = 0;
    editCard._editBtn.onclick();
    for (const blank of ["", "   "]) {
      editCard._editTa.value = blank;
      await editCard._saveBtn.onclick();
      assert.equal(calls.length, 0, "blank inline doc editor must issue zero RPC writes");
      assert.equal(editCard._editTa.getAttribute("aria-invalid"), "true");
      assert.equal(doc.activeElement, editCard._editTa);
    }
    // Explicit '{}' in inline document editor must still send updateOne
    editCard._editTa.value = "{}";
    await editCard._saveBtn.onclick();
    assert.equal(calls[0].body.action, "updateOne");
    assert.deepEqual(calls[0].body.update, {});

    // 4c. Blank/whitespace #sc-json must NOT open confirmation dialog or send setSchema
    calls.length = 0;
    for (const blank of ["", "  \n "]) {
      getEl("sc-json").value = blank;
      await ctx.saveSchema();
      assert.equal(calls.length, 0, "blank #sc-json must issue zero RPC writes");
      assert.equal(getEl("confirm-dialog").open, false, "blank #sc-json must not open confirmation dialog");
      assert.equal(getEl("sc-json").getAttribute("aria-invalid"), "true");
      assert.equal(doc.activeElement, getEl("sc-json"));
    }
    // Explicit '{}' in #sc-json must open confirmation dialog and send setSchema
    getEl("sc-json").value = "{}";
    const scEmptyObj = ctx.saveSchema();
    await confirmNext(true);
    await scEmptyObj;
    assert.equal(calls[0].body.action, "setSchema");
    assert.deepEqual(calls[0].body.schema, {});

    // 4d. Other required JSON fields (#agg-pipe, #ix-keys, #tx-ops, #vec-q) reject blank input
    calls.length = 0;
    getEl("agg-pipe").value = "  ";
    await ctx.runAgg();
    assert.equal(calls.length, 0);
    assert.equal(getEl("agg-pipe").getAttribute("aria-invalid"), "true");
    assert.equal(doc.activeElement, getEl("agg-pipe"));

    getEl("ix-keys").value = "";
    await ctx.doCreateIndex();
    assert.equal(calls.length, 0);
    assert.equal(getEl("ix-keys").getAttribute("aria-invalid"), "true");
    assert.equal(doc.activeElement, getEl("ix-keys"));

    getEl("tx-ops").value = "   ";
    await ctx.runTxBatch();
    assert.equal(calls.length, 0);
    assert.equal(getEl("tx-ops").getAttribute("aria-invalid"), "true");
    assert.equal(doc.activeElement, getEl("tx-ops"));

    getEl("vec-q").value = "";
    await ctx.runVector();
    assert.equal(calls.length, 0);
    assert.equal(getEl("vec-q").getAttribute("aria-invalid"), "true");
    assert.equal(doc.activeElement, getEl("vec-q"));

    // 4e. Optional query fields (#q-filter, #q-sort, #q-proj) still default blank input to '{}'
    calls.length = 0;
    getEl("q-filter").value = "  ";
    getEl("q-sort").value = "";
    getEl("q-proj").value = "   ";
    await ctx.runFind();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].body.action, "find");
    assert.deepEqual(calls[0].body.filter, {});
    assert.deepEqual(calls[0].body.sort, {});
    assert.deepEqual(calls[0].body.projection, {});

    calls.length = 0;
    getEl("q-filter").value = "";
    await ctx.runExplain();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].body.action, "explain");
    assert.deepEqual(calls[0].body.filter, {});
  }

  // 5. Delayed RPC focus checks in refreshStats(), loadIndexes(), and runFind() (moving into/out of list while pending, plus post-drop/save/delete targets)
  {
    let pendingStatsResolve = null;
    let pendingIndexesResolve = null;
    let pendingFindResolve = null;
    let delayStats = false;
    let delayIndexes = false;
    let delayFind = false;
    let currentIndexes = [
      { name: "_id_", key: { _id: 1 } },
      { name: "name_1", key: { name: 1 } },
      { name: "email_1", key: { email: 1 } },
    ];
    let currentDocs = [
      { _id: "u1", name: "Ada" },
      { _id: "u2", name: "Grace" },
    ];

    const { ctx, doc, getEl, confirmNext } = createStudioEnv({
      initialCollections: [{ name: "users", docs: 2 }, { name: "orders", docs: 1 }],
      statsHandler: async () => {
        if (delayStats) {
          await new Promise((resolve) => { pendingStatsResolve = resolve; });
        }
        return {
          text: async () => JSON.stringify({
            ok: true,
            result: {
              lastLsn: 20,
              checkpointGen: 2,
              walBytes: 256,
              totalDocuments: 3,
              collections: [{ name: "users", docs: 2 }, { name: "orders", docs: 1 }],
            },
          }),
        };
      },
      fetchHandler: async (reqBody) => {
        if (reqBody.action === "listIndexes") {
          if (delayIndexes) {
            await new Promise((resolve) => { pendingIndexesResolve = resolve; });
          }
          return {
            text: async () => JSON.stringify({
              ok: true,
              result: { indexes: currentIndexes },
            }),
          };
        }
        if (reqBody.action === "dropIndex") {
          currentIndexes = currentIndexes.filter((ix) => ix.name !== reqBody.name);
          return { text: async () => JSON.stringify({ ok: true, result: { dropped: reqBody.name } }) };
        }
        if (reqBody.action === "find") {
          if (delayFind) {
            await new Promise((resolve) => { pendingFindResolve = resolve; });
          }
          return {
            text: async () => JSON.stringify({
              ok: true,
              result: {
                stats: { plan: "COLLSCAN", keysExamined: 0, docsExamined: currentDocs.length, nReturned: currentDocs.length, elapsedUs: 1 },
                documents: currentDocs,
              },
            }),
          };
        }
        if (reqBody.action === "deleteOne") {
          currentDocs = currentDocs.filter((d) => d._id !== reqBody.filter._id);
          return { text: async () => JSON.stringify({ ok: true, result: { deletedCount: 1 } }) };
        }
        return { text: async () => JSON.stringify({ ok: true, result: {} }) };
      },
    });
    await new Promise((r) => setImmediate(r));

    // 5a. refreshStats: focus starts OUTSIDE #col-list, user tabs INTO #col-list while RPC is pending -> focus restored to new button
    delayStats = true;
    getEl("new-col").focus();
    const oldOrdersBtn = getEl("col-list").children[1];
    const refreshInPromise = ctx.refreshStats();
    assert.ok(pendingStatsResolve, "stats RPC must be pending");
    oldOrdersBtn.focus();
    pendingStatsResolve();
    pendingStatsResolve = null;
    await refreshInPromise;
    assert.notEqual(doc.activeElement, oldOrdersBtn, "focus must move to the newly rendered collection button");
    assert.equal(getEl("col-list").contains(doc.activeElement), true, "focus must remain inside #col-list");
    assert.equal(doc.activeElement.dataset.name, "orders");

    // 5b. refreshStats: focus starts INSIDE #col-list, user moves OUT to #q-filter while RPC is pending -> focus stays on #q-filter
    getEl("col-list").children[1].focus();
    const refreshOutPromise = ctx.refreshStats();
    assert.ok(pendingStatsResolve, "stats RPC must be pending");
    getEl("q-filter").focus();
    pendingStatsResolve();
    pendingStatsResolve = null;
    await refreshOutPromise;
    assert.equal(doc.activeElement, getEl("q-filter"), "refreshStats must not pull focus back when user moved out during RPC");

    // 5c. loadIndexes: focus starts OUTSIDE #ix-list, user tabs INTO #ix-list while RPC is pending -> focus restored to new Drop button
    delayIndexes = true;
    getEl("ix-keys").focus();
    const oldEmailDropBtn = getEl("ix-list").children[2].children[0];
    assert.equal(oldEmailDropBtn.dataset.indexName, "email_1");
    const ixInPromise = ctx.loadIndexes();
    assert.ok(pendingIndexesResolve, "listIndexes RPC must be pending");
    oldEmailDropBtn.focus();
    pendingIndexesResolve();
    pendingIndexesResolve = null;
    await ixInPromise;
    assert.notEqual(doc.activeElement, oldEmailDropBtn, "focus must move to the newly rendered Drop button");
    assert.equal(getEl("ix-list").contains(doc.activeElement), true, "focus must remain inside #ix-list");
    assert.equal(doc.activeElement.dataset.indexName, "email_1");

    // 5d. loadIndexes: focus starts INSIDE #ix-list, user moves OUT to #ix-name while RPC is pending -> focus stays on #ix-name
    getEl("ix-list").children[2].children[0].focus();
    const ixOutPromise = ctx.loadIndexes();
    assert.ok(pendingIndexesResolve, "listIndexes RPC must be pending");
    getEl("ix-name").focus();
    pendingIndexesResolve();
    pendingIndexesResolve = null;
    await ixOutPromise;
    assert.equal(doc.activeElement, getEl("ix-name"), "loadIndexes must not pull focus back when user moved out during RPC");

    // 5e. Post-drop loadIndexes({ dropIndex: 1 }): user moves OUT to #ix-name while RPC is pending -> focus stays on #ix-name
    getEl("ix-list").children[2].children[0].focus();
    const ixDropOutPromise = ctx.loadIndexes({ dropIndex: 1 });
    assert.ok(pendingIndexesResolve, "listIndexes RPC must be pending");
    getEl("ix-name").focus();
    pendingIndexesResolve();
    pendingIndexesResolve = null;
    await ixDropOutPromise;
    assert.equal(doc.activeElement, getEl("ix-name"), "post-drop loadIndexes must not pull focus back when user moved out during RPC");

    // 5f. Post-drop full confirmation flow: focus stays inside #ix-list -> neighboring Drop button receives focus (and #ix-keys when last dropped)
    delayIndexes = false;
    const emailDropBtn = getEl("ix-list").children[2].children[0];
    assert.equal(emailDropBtn.dataset.indexName, "email_1");
    emailDropBtn.focus();
    const dropEmailFlow = emailDropBtn.onclick();
    await confirmNext(true);
    await dropEmailFlow;
    assert.equal(getEl("ix-list").contains(doc.activeElement), true, "focus must move to neighboring Drop button inside #ix-list");
    assert.equal(doc.activeElement.dataset.indexName, "name_1");

    const lastDropBtn = getEl("ix-list").children[1].children[0];
    assert.equal(lastDropBtn.dataset.indexName, "name_1");
    const dropLastFlow = lastDropBtn.onclick();
    await confirmNext(true);
    await dropLastFlow;
    assert.equal(doc.activeElement, getEl("ix-keys"), "dropping the last index while focused inside #ix-list must fall back to #ix-keys");

    // 5g. runFind({ docId }) (post-save): moving OUT to #q-filter while pending preserves #q-filter; staying INSIDE focuses updated doc Edit button
    delayFind = true;
    getEl("docs-out").children[0]._saveBtn.focus();
    const findSaveOutPromise = ctx.runFind({ docId: JSON.stringify("u1") });
    assert.ok(pendingFindResolve, "find RPC must be pending");
    getEl("q-filter").focus();
    pendingFindResolve();
    pendingFindResolve = null;
    await findSaveOutPromise;
    assert.equal(doc.activeElement, getEl("q-filter"), "post-save runFind must not pull focus back when user moved out during RPC");

    getEl("docs-out").children[0]._saveBtn.focus();
    const findSaveInPromise = ctx.runFind({ docId: JSON.stringify("u1") });
    assert.ok(pendingFindResolve, "find RPC must be pending");
    pendingFindResolve();
    pendingFindResolve = null;
    await findSaveInPromise;
    assert.equal(doc.activeElement, getEl("docs-out").children[0]._editBtn, "post-save runFind must focus updated doc Edit button when focus stayed inside");

    // 5h. runFind({ docIndex }) (post-delete): moving OUT to #q-filter while pending preserves #q-filter (both non-empty and empty); staying INSIDE focuses neighbor / #btn-toggle-insert
    getEl("docs-out").children[1]._delBtn.focus();
    const findDelOutPromise = ctx.runFind({ docIndex: 1 });
    assert.ok(pendingFindResolve, "find RPC must be pending");
    getEl("q-filter").focus();
    pendingFindResolve();
    pendingFindResolve = null;
    await findDelOutPromise;
    assert.equal(doc.activeElement, getEl("q-filter"), "post-delete runFind must not pull focus back when user moved out during RPC");

    // Empty-result post-delete when user moved OUT while pending must also preserve #q-filter
    const savedDocs = currentDocs;
    currentDocs = [];
    getEl("docs-out").children[0]._delBtn.focus();
    const findDelEmptyOutPromise = ctx.runFind({ docIndex: 0 });
    assert.ok(pendingFindResolve, "find RPC must be pending");
    getEl("q-filter").focus();
    pendingFindResolve();
    pendingFindResolve = null;
    await findDelEmptyOutPromise;
    assert.equal(doc.activeElement, getEl("q-filter"), "empty post-delete runFind must not pull focus back when user moved out during RPC");

    // Full deleteOne confirmation flow when user does NOT move focus away -> neighboring Edit button, then #btn-toggle-insert when last doc is deleted
    currentDocs = savedDocs;
    delayFind = false;
    delayStats = false;
    await ctx.runFind();
    const secondDelBtn = getEl("docs-out").children[1]._delBtn;
    secondDelBtn.focus();
    const delSecondFlow = secondDelBtn.onclick();
    await confirmNext(true);
    await delSecondFlow;
    assert.equal(doc.activeElement, getEl("docs-out").children[0]._editBtn, "deleting focused doc must move focus to neighboring doc Edit button");

    const lastDelBtn = getEl("docs-out").children[0]._delBtn;
    const delLastFlow = lastDelBtn.onclick();
    await confirmNext(true);
    await delLastFlow;
    assert.equal(doc.activeElement, getEl("btn-toggle-insert"), "deleting the last doc while focused inside #docs-out must fall back to #btn-toggle-insert");
  }

  console.log("STUDIO_UI_JS_TESTS_OK");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


class StudioUiTests(unittest.TestCase):
    def test_studio_html_structure_ids_and_accessibility_attributes(self) -> None:
        html, _ = extract_studio_html_and_script()
        markup = html.split("<script>", 1)[0]

        # No duplicate element IDs in rendered Studio markup
        ids = re.findall(r'\bid="([^"]+)"', html)
        dups = {k: v for k, v in Counter(ids).items() if v > 1}
        self.assertEqual(dups, {}, msg=f"Duplicate HTML element IDs found in Studio: {dups}")

        for req_id in (
            "bk-root-hint",
            "bk-dest",
            "pitr-root-hint",
            "pitr-src",
            "pitr-dest",
            "pitr-lsn",
            "ops-auth-warn",
            "ops-pitr",
            "toast",
            "toast-alert",
            "toast-alert-msg",
            "toast-alert-close",
            "confirm-dialog",
            "confirm-title",
            "confirm-msg",
            "confirm-ok",
            "confirm-cancel",
            "studio-tablist",
            "btn-toggle-insert",
        ):
            self.assertIn(req_id, ids, msg=f"Missing required Studio element id={req_id!r}")

        # Every static form control has an explicit <label for="...">
        label_fors = set(re.findall(r'<label[^>]*\bfor="([^"]+)"', markup))
        static_controls = re.findall(r'<(?:input|textarea|select)\b[^>]*\bid="([^"]+)"', markup)
        self.assertGreaterEqual(len(static_controls), 23)
        for ctrl_id in static_controls:
            self.assertIn(ctrl_id, label_fors, msg=f"Static form control #{ctrl_id} lacks <label for=\"{ctrl_id}\">")

        # No orphan <label> elements without a `for` attribute
        orphan_labels = [m.group(0) for m in re.finditer(r"<label\b[^>]*>", markup) if 'for="' not in m.group(0)]
        self.assertEqual(orphan_labels, [], msg=f"Orphan <label> elements without for=: {orphan_labels}")

        # Auth/login inputs have valid autocomplete attributes
        self.assertRegex(markup, r'<input[^>]*id="auth-user"[^>]*autocomplete="username"')
        self.assertRegex(markup, r'<input[^>]*id="auth-pass"[^>]*autocomplete="current-password"')
        self.assertRegex(markup, r'<input[^>]*id="api-key"[^>]*autocomplete="off"')

        # All 9 static <pre> panels are keyboard-scrollable regions with accessible names
        pre_tags = re.findall(r"<pre\b[^>]*>", markup)
        self.assertEqual(len(pre_tags), 9, msg=f"Expected 9 static <pre> panels, found {len(pre_tags)}")
        for tag in pre_tags:
            self.assertIn('tabindex="0"', tag, msg=f"<pre> missing tabindex=0: {tag}")
            self.assertIn('role="region"', tag, msg=f"<pre> missing role=region: {tag}")
            self.assertTrue(
                'aria-label="' in tag or 'aria-labelledby="' in tag,
                msg=f"<pre> missing aria-label/aria-labelledby: {tag}",
            )

        # WAI-ARIA Tabs & tabpanels across all 7 tabs
        self.assertRegex(markup, r'<div[^>]*id="studio-tablist"[^>]*role="tablist"')
        for idx, tab in enumerate(("explorer", "agg", "indexes", "search", "schema", "ops", "tx")):
            sel = "true" if idx == 0 else "false"
            tidx = "0" if idx == 0 else "-1"
            self.assertRegex(
                markup,
                rf'<button[^>]*id="tab-btn-{tab}"[^>]*role="tab"[^>]*aria-selected="{sel}"[^>]*aria-controls="tab-{tab}"[^>]*tabindex="{tidx}"',
            )
            self.assertRegex(
                markup,
                rf'<div[^>]*id="tab-{tab}"[^>]*role="tabpanel"[^>]*aria-labelledby="tab-btn-{tab}"',
            )

        # Disclosure and contextual button attributes
        self.assertRegex(markup, r'<button[^>]*id="btn-add-col"[^>]*aria-label="Add collection"')
        self.assertRegex(markup, r'<button[^>]*id="btn-toggle-insert"[^>]*aria-expanded="false"[^>]*aria-controls="insert-box"')

        # Live regions & existing ops backup/PITR contracts
        self.assertRegex(markup, r'<input[^>]*id="bk-dest"[^>]*aria-describedby="bk-root-hint"')
        self.assertRegex(markup, r'<input[^>]*id="pitr-src"[^>]*aria-describedby="pitr-root-hint"')
        self.assertRegex(markup, r'<input[^>]*id="pitr-dest"[^>]*aria-describedby="pitr-root-hint"')
        self.assertRegex(markup, r'<input[^>]*id="pitr-lsn"[^>]*type="text"[^>]*inputmode="numeric"')
        self.assertRegex(markup, r'<div[^>]*id="ops-auth-warn"[^>]*class="notice warn hidden"[^>]*role="alert"')
        self.assertRegex(markup, r'<div[^>]*id="toast"[^>]*role="status"[^>]*aria-live="polite"')
        self.assertRegex(markup, r'<div[^>]*id="toast-alert"[^>]*role="alert"[^>]*aria-live="assertive"')
        for live_id in ("active-col-badge", "tx-badge", "plan-badge", "stats-text"):
            self.assertRegex(markup, rf'<span[^>]*id="{live_id}"[^>]*role="status"[^>]*aria-live="polite"')
        self.assertRegex(markup, r'<dialog[^>]*id="confirm-dialog"[^>]*aria-labelledby="confirm-title"[^>]*aria-describedby="confirm-msg"')

    def test_studio_dark_mode_contrast_focus_landmarks_and_reflow(self) -> None:
        html, _ = extract_studio_html_and_script()
        markup = html.split("<script>", 1)[0]
        style_m = re.search(r"<style>(.*?)</style>", markup, re.DOTALL)
        self.assertIsNotNone(style_m, "Studio HTML must include embedded <style> block")
        css = style_m.group(1)

        # 1. Dark-mode color-scheme & accessible placeholder contrast (>= 4.5:1)
        self.assertIn('<meta name="color-scheme" content="dark">', markup)
        self.assertRegex(css, r":root\{[^}]*color-scheme:\s*dark")
        self.assertRegex(css, r"::placeholder\{[^}]*color:\s*#949eb8[^}]*opacity:\s*1")

        # 2. High-contrast :focus-visible outlines across interactive controls, links, tabs, .col-item, and <pre>
        focus_m = re.search(r"([^{}]*:focus-visible[^{}]*)\{([^}]*)\}", css)
        self.assertIsNotNone(focus_m, "Studio CSS must define a :focus-visible rule")
        focus_sel, focus_body = focus_m.group(1), focus_m.group(2)
        for token in (
            "a:focus-visible",
            "button:focus-visible",
            "input:focus-visible",
            "textarea:focus-visible",
            "select:focus-visible",
            ".col-item:focus-visible",
            ".tab:focus-visible",
            "pre:focus-visible",
        ):
            self.assertIn(token, focus_sel, msg=f":focus-visible selector missing {token}")
        self.assertIn("outline:2px solid var(--blue)", focus_body)
        self.assertIn("outline-offset:2px", focus_body)

        # 3. Accessible control/input border contrast token (>= 3:1)
        self.assertIn("--border-control:#636e8c", css)
        self.assertRegex(css, r"button,input,textarea,select\{[^}]*border:1px solid var\(--border-control\)")
        self.assertRegex(css, r"\.tab\.active\{[^}]*border-color:var\(--border-control\)")

        # 4. Skip link, top-level <header>, <nav>, <main id="main-content">, and <h1>/<h2>/<h3> headings
        self.assertRegex(markup, r"""<a[^>]*class="skip-link"[^>]*href=['"]#main-content['"][^>]*>Skip to main content</a>""")
        self.assertIn(".skip-link:focus", css)
        self.assertRegex(markup, r'<nav[^>]*aria-label="Collections"')
        self.assertRegex(markup, r'<main[^>]*id="main-content"')
        self.assertNotIn('<section class="main">', markup)

        # Top-level <header class="top"> must not be nested inside <main> or <aside>
        body_markup = markup.split("<body>", 1)[1]
        header_idx = body_markup.find('<header class="top">')
        header_end = body_markup.find("</header>")
        aside_idx = body_markup.find("<aside ")
        main_idx = body_markup.find('<main id="main-content"')
        self.assertGreaterEqual(header_idx, 0, "Missing <header class=\"top\">")
        self.assertGreater(header_end, header_idx)
        self.assertLess(header_end, aside_idx, "<header class=\"top\"> must close before <aside>")
        self.assertLess(header_end, main_idx, "<header class=\"top\"> must close before <main>")

        # Logical heading hierarchy: exactly one <h1>, plus <h2> and <h3> headings
        h1_matches = re.findall(r"<h1\b[^>]*>.*?</h1>", body_markup, re.DOTALL)
        h2_matches = re.findall(r"<h2\b[^>]*>.*?</h2>", body_markup, re.DOTALL)
        h3_matches = re.findall(r"<h3\b[^>]*>.*?</h3>", body_markup, re.DOTALL)
        self.assertEqual(len(h1_matches), 1, msg=f"Expected exactly 1 <h1>, found {len(h1_matches)}")
        self.assertIn('class="brand"', h1_matches[0])
        self.assertIn("0.3.2-test", h1_matches[0], "<h1> brand must preserve BLOODB_VERSION concatenation")
        self.assertGreaterEqual(len(h2_matches), 8)
        self.assertGreaterEqual(len(h3_matches), 8)

        # 5. Responsive 400% zoom reflow rules
        self.assertRegex(css, r"\.tabs\{[^}]*flex-wrap:\s*wrap")
        self.assertIn("calc(100vw - 32px)", css)
        m768 = re.search(r"@media\s*\(max-width:\s*768px\)\{(.*?)\n\}", css, re.DOTALL)
        self.assertIsNotNone(m768, "Missing @media (max-width:768px) block")
        css768 = m768.group(1)
        self.assertRegex(css768, r"\.app\{[^}]*grid-template-columns:\s*1fr")
        self.assertRegex(css768, r"\.app\{[^}]*min-height:\s*100vh")
        self.assertRegex(css768, r"\.main\{[^}]*overflow:\s*visible")
        self.assertRegex(css768, r"\.grid2\{[^}]*grid-template-columns:\s*1fr")
        self.assertRegex(css, r"@media\s*\(max-width:\s*480px\)\{")
        # Fixed pixel widths on inputs must be accompanied by fluid max-width constraints
        for inp_id in ("q-limit", "bk-dest", "pitr-src", "pitr-dest", "pitr-lsn"):
            self.assertRegex(markup, rf'<input[^>]*id="{inp_id}"[^>]*max-width:')
        # Long unbroken collection names must shrink and wrap in header badge and collection list without truncation
        badge_m = re.search(r"\.badge\{([^}]*)\}", css)
        self.assertIsNotNone(badge_m, "Missing .badge CSS rule")
        self.assertIn("min-width:0", badge_m.group(1))
        self.assertIn("max-width:100%", badge_m.group(1))
        self.assertIn("overflow-wrap:anywhere", badge_m.group(1))
        self.assertNotIn("text-overflow:ellipsis", badge_m.group(1))
        self.assertNotIn("overflow:hidden", badge_m.group(1))
        self.assertRegex(css, r"\.col-list\{[^}]*min-width:0")
        self.assertRegex(css, r"\.col-item\{[^}]*min-width:0")
        col_span_m = re.search(r"\.col-item>span:first-child\{([^}]*)\}", css)
        self.assertIsNotNone(col_span_m, "Missing .col-item>span:first-child CSS rule")
        self.assertIn("min-width:0", col_span_m.group(1))
        self.assertIn("overflow-wrap:anywhere", col_span_m.group(1))
        self.assertNotIn("text-overflow:ellipsis", col_span_m.group(1))
        self.assertNotIn("overflow:hidden", col_span_m.group(1))
        self.assertRegex(css, r"\.col-item \.badge\{[^}]*flex-shrink:0")
        self.assertRegex(css, r"\.row\{[^}]*min-width:0[^}]*max-width:100%")

    def test_studio_narrow_viewport_long_collection_name_reflow(self) -> None:
        chrome_bin = (
            shutil.which("google-chrome")
            or shutil.which("chromium")
            or shutil.which("chromium-browser")
        )
        if not chrome_bin:
            self.skipTest("Headless Chrome/Chromium not available on PATH")
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required to drive headless Chrome CDP check")

        html, _ = extract_studio_html_and_script()
        long_col = "customer_order_processing_events_archive_2026_01"
        cdp_driver = r"""
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const payload = JSON.parse(fs.readFileSync(0, "utf8"));
const chromeBin = payload.chromeBin;
const longCol = payload.longCol;

const mockScript = `<script>
const LONG_COL = ${JSON.stringify(longCol)};
window.fetch = async (url, opts) => {
  const body = JSON.parse(opts.body);
  if (body.action === "stats") {
    return {
      text: async () => JSON.stringify({
        ok: true,
        result: {
          lastLsn: 10,
          checkpointGen: 1,
          walBytes: 128,
          totalDocuments: 3,
          collections: [{ name: LONG_COL, docs: 3 }, { name: "users", docs: 12 }],
        },
      }),
    };
  }
  if (body.action === "find") {
    return { text: async () => JSON.stringify({ ok: true, result: { documents: [], stats: { plan: "COLLSCAN", scanned: 0, returned: 0 } } }) };
  }
  if (body.action === "listIndexes") {
    return { text: async () => JSON.stringify({ ok: true, result: { indexes: [] } }) };
  }
  if (body.action === "metrics") {
    return { text: async () => JSON.stringify({ ok: true, result: { queries: 1 } }) };
  }
  if (body.action === "watch") {
    return { text: async () => JSON.stringify({ ok: true, result: { events: [] } }) };
  }
  return { text: async () => JSON.stringify({ ok: true, result: {} }) };
};
</script>`;

const html = payload.html.replace("<script>", mockScript + "\n<script>");
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "studio-reflow-"));
const htmlPath = path.join(tmpDir, "studio.html");
fs.writeFileSync(htmlPath, html, "utf8");

(async () => {
  const chrome = spawn(chromeBin, [
    "--headless=new",
    "--no-sandbox",
    "--disable-gpu",
    "--remote-debugging-port=0",
    `--user-data-dir=${path.join(tmpDir, "profile")}`,
    "about:blank",
  ], { stdio: ["ignore", "pipe", "pipe"] });

  const exitPromise = new Promise((resolve) => chrome.once("close", resolve));
  try {
    const wsUrl = await new Promise((resolve, reject) => {
      let stderr = "";
      const timer = setTimeout(() => reject(new Error("Timed out waiting for Chrome DevTools:\n" + stderr)), 15000);
      chrome.stderr.on("data", (chunk) => {
        stderr += chunk.toString();
        const m = stderr.match(/DevTools listening on (ws:\/\/\S+)/);
        if (m) { clearTimeout(timer); resolve(m[1]); }
      });
      chrome.once("exit", (code) => { clearTimeout(timer); reject(new Error(`Chrome exited ${code}: ${stderr}`)); });
    });

    const port = new URL(wsUrl).port;
    const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    const pageTarget = targets.find((t) => t.type === "page");
    assert.ok(pageTarget, "Chrome did not expose a page target");

    const ws = new WebSocket(pageTarget.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });

    let seq = 1;
    const pending = new Map();
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && pending.has(msg.id)) {
        const { resolve, reject } = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      }
    };
    const send = (method, params = {}) => new Promise((resolve, reject) => {
      const id = seq++;
      pending.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    });

    await send("Page.enable");
    await send("Runtime.enable");
    await send("Emulation.setDeviceMetricsOverride", { width: 320, height: 640, deviceScaleFactor: 1, mobile: false });
    await send("Page.navigate", { url: `file://${htmlPath}` });
    await new Promise((r) => setTimeout(r, 400));

    const evalRes = await send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const longCol = ${JSON.stringify(longCol)};
        const inp = document.getElementById("new-col");
        inp.value = longCol;
        document.getElementById("btn-add-col").click();
        const badge = document.getElementById("active-col-badge");
        const colItem = Array.from(document.querySelectorAll(".col-item")).find((el) => el.dataset.name === longCol);
        const colSpan = colItem ? colItem.querySelector("span") : null;
        const badgeCs = getComputedStyle(badge);
        const colSpanCs = colSpan ? getComputedStyle(colSpan) : null;
        const tabs = ["explorer", "agg", "indexes", "search", "schema", "ops", "tx"];
        const tabScrollWidths = {};
        for (const t of tabs) {
          switchTab(t);
          tabScrollWidths[t] = document.documentElement.scrollWidth;
        }
        switchTab("explorer");
        return {
          innerWidth: window.innerWidth,
          scrollWidth: document.documentElement.scrollWidth,
          tabScrollWidths,
          badgeText: badge.textContent,
          badgeRect: badge.getBoundingClientRect().toJSON(),
          badgeScrollWidth: badge.scrollWidth,
          badgeClientWidth: badge.clientWidth,
          badgeOverflow: badgeCs.overflow,
          badgeTextOverflow: badgeCs.textOverflow,
          badgeOverflowWrap: badgeCs.overflowWrap,
          colItemRect: colItem ? colItem.getBoundingClientRect().toJSON() : null,
          colSpanText: colSpan ? colSpan.textContent : null,
          colSpanRect: colSpan ? colSpan.getBoundingClientRect().toJSON() : null,
          colSpanScrollWidth: colSpan ? colSpan.scrollWidth : null,
          colSpanClientWidth: colSpan ? colSpan.clientWidth : null,
          colSpanOverflow: colSpanCs ? colSpanCs.overflow : null,
          colSpanTextOverflow: colSpanCs ? colSpanCs.textOverflow : null,
          colSpanOverflowWrap: colSpanCs ? colSpanCs.overflowWrap : null,
        };
      })()`,
    });
    const m = evalRes.result.value;
    assert.equal(m.innerWidth, 320, "Viewport width must be 320 CSS px");
    assert.ok(m.scrollWidth <= m.innerWidth, `Page overflowed 320px viewport: scrollWidth=${m.scrollWidth}`);
    for (const [tab, sw] of Object.entries(m.tabScrollWidths)) {
      assert.ok(sw <= m.innerWidth, `Tab ${tab} overflowed 320px viewport: scrollWidth=${sw}`);
    }

    assert.equal(m.badgeText, "collection: " + longCol);
    assert.ok(m.badgeRect.right <= m.innerWidth, `Active collection badge exceeded viewport: right=${m.badgeRect.right}`);
    assert.ok(m.badgeScrollWidth <= m.badgeClientWidth + 1, `Active collection badge overflowed its box: ${m.badgeScrollWidth} > ${m.badgeClientWidth}`);
    assert.equal(m.badgeOverflow, "visible", "Active collection badge must not clip or truncate text");
    assert.notEqual(m.badgeTextOverflow, "ellipsis", "Active collection badge must not ellipsize text");
    assert.equal(m.badgeOverflowWrap, "anywhere");

    assert.ok(m.colItemRect, "Long collection item must be rendered in #col-list");
    assert.equal(m.colSpanText, longCol);
    assert.ok(m.colItemRect.right <= m.innerWidth, `Collection list item exceeded viewport: right=${m.colItemRect.right}`);
    assert.ok(m.colSpanRect.right <= m.colItemRect.right + 1, `Collection name span exceeded .col-item: ${m.colSpanRect.right} > ${m.colItemRect.right}`);
    assert.ok(m.colSpanScrollWidth <= m.colSpanClientWidth + 1, `Collection name span overflowed its box: ${m.colSpanScrollWidth} > ${m.colSpanClientWidth}`);
    assert.equal(m.colSpanOverflow, "visible", "Collection list item must not clip or truncate text");
    assert.notEqual(m.colSpanTextOverflow, "ellipsis", "Collection list item must not ellipsize text");
    assert.equal(m.colSpanOverflowWrap, "anywhere");

    ws.close();
    console.log("STUDIO_REFLOW_320PX_OK");
  } finally {
    chrome.kill();
    await exitPromise;
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", cdp_driver],
            input=json.dumps({"chromeBin": chrome_bin, "html": html, "longCol": long_col}),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"320px narrow-viewport reflow check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("STUDIO_REFLOW_320PX_OK", proc.stdout)

    def test_studio_backup_and_pitr_js_behavior(self) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required to execute Studio UI behavioral tests")
        _, script = extract_studio_html_and_script()
        proc = subprocess.run(
            [node_bin, "-e", NODE_HARNESS],
            input=json.dumps({"script": script}),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"Studio JS behavioral harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("STUDIO_UI_JS_TESTS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
