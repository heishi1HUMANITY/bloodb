#!/usr/bin/env node
"use strict";

const { spawn } = require("node:child_process");
const { ensureBinary } = require("../lib/binary.cjs");

async function main() {
  let binPath;
  try {
    binPath = await ensureBinary();
  } catch (err) {
    process.stderr.write(`[bloodb] ${err && err.message ? err.message : String(err)}\n`);
    process.exit(1);
  }

  const child = spawn(binPath, process.argv.slice(2), { stdio: "inherit" });

  const sigHandlers = [];
  for (const sig of ["SIGINT", "SIGTERM"]) {
    const handler = () => {
      if (child.exitCode === null && child.signalCode === null) {
        child.kill(sig);
      }
    };
    sigHandlers.push([sig, handler]);
    process.on(sig, handler);
  }

  const cleanupSignalHandlers = () => {
    for (const [sig, handler] of sigHandlers) {
      process.removeListener(sig, handler);
    }
  };

  child.on("error", (err) => {
    cleanupSignalHandlers();
    process.stderr.write(`[bloodb] Failed to spawn ${binPath}: ${err.message}\n`);
    process.exit(1);
  });

  child.on("exit", (code, signal) => {
    cleanupSignalHandlers();
    if (signal) {
      process.kill(process.pid, signal);
      return;
    }
    process.exit(code === null ? 1 : code);
  });
}

main();
