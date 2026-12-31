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

function makeElement(id, initialClasses = []) {
  const classes = new Set(initialClasses);
  let _innerHTML = "";
  let _className = Array.from(classes).join(" ");
  const el = {
    id,
    value: "",
    textContent: "",
    dataset: {},
    innerHTMLWrites: 0,
    children: [],
    appendChild(child) { this.children.push(child); },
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
    },
  };
  return el;
}

function createStudioEnv({ pathname = "/", fetchHandler }) {
  const els = new Map();
  els.set("ops-auth-warn", makeElement("ops-auth-warn", ["notice", "warn", "hidden"]));
  els.set("toast", makeElement("toast", ["toast", "hidden"]));
  els.set("ops-pitr", makeElement("ops-pitr"));
  els.set("bk-dest", makeElement("bk-dest"));
  els.set("pitr-src", makeElement("pitr-src"));
  els.set("pitr-dest", makeElement("pitr-dest"));
  els.set("pitr-lsn", makeElement("pitr-lsn"));
  els.set("api-key", makeElement("api-key"));

  const getEl = (id) => {
    if (!els.has(id)) els.set(id, makeElement(id));
    return els.get(id);
  };

  const storage = new Map();
  const calls = [];
  const timers = [];
  let nextTimerId = 1;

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
    document: {
      getElementById: getEl,
      querySelectorAll: () => [],
      createElement: (tag) => makeElement(tag),
    },
    fetch: async (url, opts) => {
      const reqBody = JSON.parse(opts.body);
      calls.push({ url, headers: opts.headers, body: reqBody });
      if (reqBody.action === "stats") {
        return {
          text: async () => JSON.stringify({
            ok: true,
            result: { lastLsn: 10, checkpointGen: 1, walBytes: 128, totalDocuments: 3, collections: [] },
          }),
        };
      }
      return fetchHandler(reqBody, url, opts);
    },
  };

  vm.createContext(ctx);
  vm.runInContext(scriptCode, ctx, { filename: "studio.blood.js" });
  return { ctx, getEl, calls, timers };
}

(async () => {
  // 1. Hot backup: authIncluded=false -> visible alert + warn toast (6000ms); authIncluded=true -> clears alert + ok toast
  {
    let nextResp = null;
    const { ctx, getEl, calls, timers } = createStudioEnv({
      fetchHandler: async () => ({ text: async () => JSON.stringify(nextResp) }),
    });
    await Promise.resolve();
    calls.length = 0;

    getEl("bk-dest").value = "nightly-snap";
    nextResp = { ok: true, result: { destDir: "/backups/nightly-snap", lastLsn: 7, authIncluded: false } };
    await ctx.runBackup();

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

    // 403 error clears visible warning banner and displays sanitized error via textContent only
    const xssPayload = "<img src=x onerror=alert(1)>";
    nextResp = { ok: false, code: "FORBIDDEN", error: "Network Backup is disabled " + xssPayload };
    await ctx.runBackup();
    assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), true, "error must clear stale auth warning");
    assert.equal(getEl("ops-auth-warn").textContent, "");
    assert.equal(getEl("toast").className, "toast err");
    assert.match(getEl("toast").textContent, /FORBIDDEN: Network Backup is disabled/);
    assert.equal(getEl("ops-pitr").innerHTMLWrites, 0);
    assert.equal(getEl("ops-auth-warn").innerHTMLWrites, 0);
    assert.equal(getEl("toast").innerHTMLWrites, 0);
  }

  // 2. PITR restore: sourceDir omission/inclusion, authIncluded states, CGI endpoint detection
  {
    let nextResp = null;
    const { ctx, getEl, calls } = createStudioEnv({
      pathname: "/cgi-bin/bloodb.cgi",
      fetchHandler: async () => ({ text: async () => JSON.stringify(nextResp) }),
    });
    await Promise.resolve();
    calls.length = 0;

    // Blank sourceDir omitted; authIncluded=false surfaces PITR alert
    getEl("pitr-src").value = "   ";
    getEl("pitr-dest").value = "restored-1";
    getEl("pitr-lsn").value = "";
    nextResp = { ok: true, result: { destDir: "/backups/restored-1", restoredLsn: 42, authIncluded: false } };
    await ctx.runPitr();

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
    await ctx.runPitr();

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
    await ctx.runPitr();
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
    await ctx.runPitr();
    assert.deepEqual(calls[3].body.targetLsn, { "$numberLong": "9007199254740993" });
    assert.equal(getEl("toast").textContent, "PITR restored LSN 9007199254740993 (auth.bdb included)");

    // Exact i64::MAX is accepted as $numberLong
    getEl("pitr-lsn").value = "9223372036854775807";
    await ctx.runPitr();
    assert.deepEqual(calls[4].body.targetLsn, { "$numberLong": "9223372036854775807" });

    // Malformed / negative / scientific / decimal / overflow targetLsn MUST fail locally without invoking fetch
    const callsBeforeInvalid = calls.length;
    for (const badLsn of ["1e2", "2.9", "-1", "+5", "12abc", "9223372036854775808"]) {
      getEl("pitr-lsn").value = badLsn;
      await ctx.runPitr();
      assert.equal(calls.length, callsBeforeInvalid, `invalid targetLsn ${badLsn} must not issue RPC`);
      assert.equal(getEl("ops-auth-warn").classList.contains("hidden"), true);
      assert.equal(getEl("toast").className, "toast err");
      assert.match(getEl("toast").textContent, /targetLsn/);
    }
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
        ):
            self.assertIn(req_id, ids, msg=f"Missing required Studio element id={req_id!r}")

        self.assertRegex(
            html,
            r'<input[^>]*id="bk-dest"[^>]*aria-describedby="bk-root-hint"',
        )
        self.assertRegex(
            html,
            r'<input[^>]*id="pitr-src"[^>]*aria-describedby="pitr-root-hint"',
        )
        self.assertRegex(
            html,
            r'<input[^>]*id="pitr-dest"[^>]*aria-describedby="pitr-root-hint"',
        )
        self.assertRegex(
            html,
            r'<input[^>]*id="pitr-lsn"[^>]*type="text"[^>]*inputmode="numeric"',
        )
        self.assertRegex(
            html,
            r'<div[^>]*id="ops-auth-warn"[^>]*class="notice warn hidden"[^>]*role="alert"',
        )
        self.assertRegex(
            html,
            r'<div[^>]*id="toast"[^>]*role="status"[^>]*aria-live="polite"',
        )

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
