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

  const sigHandlers = [];
  let child = null;
  for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) {
    const handler = () => {
      if (child && child.exitCode === null && child.signalCode === null) {
        try {
          child.kill(sig);
        } catch {
          // ignore if already exited
        }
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

  try {
    child = spawn(binPath, process.argv.slice(2), { stdio: "inherit" });
  } catch (err) {
    cleanupSignalHandlers();
    process.stderr.write(`[bloodb] Failed to spawn ${binPath}: ${err.message}\n`);
    process.exit(1);
  }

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
