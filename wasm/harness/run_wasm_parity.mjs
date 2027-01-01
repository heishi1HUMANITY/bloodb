#!/usr/bin/env node
// Executes shared parity_cases.json against dist/bloodb.wasm, verifies session
// persistence, one-click reset, live host Clock/Random imports, and trap recovery.

import fs from "node:fs";
import zlib from "node:zlib";
import { BlooDBWasmClient } from "./bloodb_wasm_client.mjs";

function parseArgs(argv) {
  const args = { wasm: "dist/bloodb.wasm", cases: "wasm/harness/parity_cases.json", out: null };
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === "--wasm" && argv[i + 1]) args.wasm = argv[++i];
    else if (argv[i] === "--cases" && argv[i + 1]) args.cases = argv[++i];
    else if (argv[i] === "--out" && argv[i + 1]) args.out = argv[++i];
  }
  return args;
}

async function main() {
  const args = parseArgs(process.argv);
  const wasmBytes = fs.readFileSync(args.wasm);
  const suite = JSON.parse(fs.readFileSync(args.cases, "utf-8"));

  // Measure bundle sizes (raw, gzip-9, brotli-11).
  const rawBytes = wasmBytes.length;
  const gzipBytes = zlib.gzipSync(wasmBytes, { level: 9 }).length;
  const brotliBytes = zlib.brotliCompressSync(wasmBytes, {
    params: { [zlib.constants.BROTLI_PARAM_QUALITY]: 11 },
  }).length;

  // 1. Deterministic parity run.
  const client = await BlooDBWasmClient.fromBytes(wasmBytes, { deterministic: true });
  const coldInitMs = client.initMs;
  const results = [];
  for (const tc of suite.cases) {
    const payload = Object.prototype.hasOwnProperty.call(tc, "raw") ? tc.raw : tc.request;
    const res = client.execJson(payload);
    results.push({
      name: tc.name,
      status: res.status,
      body: res.body,
      bodyText: res.bodyText,
      elapsedMs: Number(res.elapsedMs.toFixed(3)),
    });
  }

  // 2. Verify one-click session reset wipes all persisted state cleanly.
  const resetMs = client.reset();
  const afterReset = client.execJson({ action: "countDocuments", collection: "products", filter: {} });
  if (afterReset.status !== 200 || !afterReset.body?.ok || afterReset.body?.result?.count !== 0) {
    throw new Error(`Expected 0 documents after reset, got: ${afterReset.bodyText}`);
  }

  // 3. Verify trap detection & clean instance recovery.
  const trapped = client.triggerTrapForTest();
  if (!trapped || !client.isPoisoned) {
    throw new Error("Expected triggerTrapForTest() to trap and poison the instance");
  }
  const recoverMs = await client.recover();
  const afterRecover = client.execJson({ action: "ping" });
  if (afterRecover.status !== 200 || !afterRecover.body?.ok) {
    throw new Error(`Expected ping 200 after trap recovery, got: ${afterRecover.bodyText}`);
  }
  const dropped = client.drop();
  if (!dropped) {
    throw new Error("Expected bloodb_session_drop to return true");
  }

  // 4. Verify live browser-compatible Clock + Random host imports (deterministic=false).
  const liveClient = await BlooDBWasmClient.fromBytes(wasmBytes, { deterministic: false });
  const liveInsert = liveClient.execJson({
    action: "insertOne",
    collection: "live_test",
    document: { label: "auto_oid" },
  });
  if (liveInsert.status !== 200 || !liveInsert.body?.ok || !liveInsert.body?.result?.insertedId) {
    throw new Error(`Live host-clock/random insertOne failed: ${liveInsert.bodyText}`);
  }
  liveClient.drop();

  const report = {
    wasmPath: args.wasm,
    sizes: {
      rawBytes,
      gzipBytes,
      brotliBytes,
      rawMiB: Number((rawBytes / (1024 * 1024)).toFixed(3)),
      gzipMiB: Number((gzipBytes / (1024 * 1024)).toFixed(3)),
      brotliMiB: Number((brotliBytes / (1024 * 1024)).toFixed(3)),
    },
    timing: {
      coldInitMs: Number(coldInitMs.toFixed(3)),
      liveInitMs: Number(liveClient.initMs.toFixed(3)),
      resetMs: Number(resetMs.toFixed(3)),
      trapRecoverMs: Number(recoverMs.toFixed(3)),
      avgExecMs: Number((results.reduce((a, r) => a + r.elapsedMs, 0) / results.length).toFixed(3)),
      maxExecMs: Number(Math.max(...results.map((r) => r.elapsedMs)).toFixed(3)),
    },
    checks: {
      resetClearedState: true,
      trapRecovered: true,
      sessionDropped: true,
      liveHostImportsOk: true,
      liveInsertedId: liveInsert.body.result.insertedId,
    },
    results,
  };

  const jsonOut = JSON.stringify(report, null, 2);
  if (args.out) {
    fs.writeFileSync(args.out, jsonOut + "\n", "utf-8");
  } else {
    process.stdout.write(jsonOut + "\n");
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
