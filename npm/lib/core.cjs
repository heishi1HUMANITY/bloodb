"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { ensureBinary } = require("./binary.cjs");

const DB_NAME_RE = /^[a-zA-Z0-9_-]{1,63}$/;
const ALLOWED_OPTION_KEYS = new Set([
  "binaryPath",
  "host",
  "httpPort",
  "mongoPort",
  "inMemory",
  "dataDir",
  "apiKey",
  "mongoMaxConns",
  "dbName",
  "startupTimeoutMs",
  "extraArgs",
]);
const MAX_STDERR_CAPTURE = 64 * 1024;

const activeServers = new Set();
let exitHookRegistered = false;

function onProcessExit() {
  for (const srv of activeServers) {
    srv._forceKillSync();
  }
}

function registerActiveServer(srv) {
  activeServers.add(srv);
  if (!exitHookRegistered) {
    process.on("exit", onProcessExit);
    exitHookRegistered = true;
  }
}

function unregisterActiveServer(srv) {
  activeServers.delete(srv);
  if (activeServers.size === 0 && exitHookRegistered) {
    process.removeListener("exit", onProcessExit);
    exitHookRegistered = false;
  }
}

function validateDbName(dbName) {
  if (typeof dbName !== "string" || !DB_NAME_RE.test(dbName)) {
    throw new Error(
      `Invalid dbName '${String(dbName)}': must match /^[a-zA-Z0-9_-]{1,63}$/`
    );
  }
}

function validatePort(port, name) {
  if (!Number.isInteger(port) || port < 0 || port > 65535) {
    throw new Error(`Invalid ${name}: expected integer in 0..65535, got ${String(port)}`);
  }
}

function validateOptions(rawOptions) {
  if (rawOptions === undefined) {
    return validateOptions({});
  }
  if (rawOptions === null || typeof rawOptions !== "object" || Array.isArray(rawOptions)) {
    throw new Error("Options must be a plain object");
  }
  for (const key of Object.keys(rawOptions)) {
    if (!ALLOWED_OPTION_KEYS.has(key)) {
      throw new Error(`Unknown option '${key}'`);
    }
  }

  if (
    Object.prototype.hasOwnProperty.call(rawOptions, "binaryPath") &&
    rawOptions.binaryPath !== undefined
  ) {
    if (
      typeof rawOptions.binaryPath !== "string" ||
      rawOptions.binaryPath.trim().length === 0 ||
      rawOptions.binaryPath.includes("\0")
    ) {
      throw new Error("binaryPath must be a non-empty string");
    }
  }

  const host = rawOptions.host === undefined ? "127.0.0.1" : rawOptions.host;
  if (typeof host !== "string" || host.trim() === "" || /[\s\0]/.test(host)) {
    throw new Error(`Invalid host: ${String(host)}`);
  }

  const httpPort = rawOptions.httpPort === undefined ? 0 : rawOptions.httpPort;
  validatePort(httpPort, "httpPort");

  const mongoPort = rawOptions.mongoPort === undefined ? 0 : rawOptions.mongoPort;
  validatePort(mongoPort, "mongoPort");

  if (rawOptions.mongoMaxConns !== undefined) {
    if (
      !Number.isInteger(rawOptions.mongoMaxConns) ||
      rawOptions.mongoMaxConns < 1 ||
      rawOptions.mongoMaxConns > 65535
    ) {
      throw new Error(
        `Invalid mongoMaxConns: expected integer in 1..65535, got ${String(rawOptions.mongoMaxConns)}`
      );
    }
  }

  if (rawOptions.dataDir !== undefined) {
    if (typeof rawOptions.dataDir !== "string" || rawOptions.dataDir.trim() === "" || rawOptions.dataDir.includes("\0")) {
      throw new Error("dataDir must be a non-empty string");
    }
  }

  let inMemory;
  if (rawOptions.inMemory !== undefined) {
    if (typeof rawOptions.inMemory !== "boolean") {
      throw new Error("inMemory must be a boolean");
    }
    inMemory = rawOptions.inMemory;
  } else {
    inMemory = rawOptions.dataDir === undefined;
  }

  if (inMemory && rawOptions.dataDir !== undefined) {
    throw new Error("Cannot combine inMemory: true with dataDir");
  }

  if (rawOptions.dbName !== undefined) {
    validateDbName(rawOptions.dbName);
  }

  if (rawOptions.apiKey !== undefined) {
    if (typeof rawOptions.apiKey !== "string" || rawOptions.apiKey.length === 0 || rawOptions.apiKey.includes("\0")) {
      throw new Error("apiKey must be a non-empty string");
    }
  }

  const startupTimeoutMs =
    rawOptions.startupTimeoutMs === undefined ? 10000 : rawOptions.startupTimeoutMs;
  if (typeof startupTimeoutMs !== "number" || !Number.isFinite(startupTimeoutMs) || startupTimeoutMs <= 0) {
    throw new Error(`Invalid startupTimeoutMs: ${String(startupTimeoutMs)}`);
  }

  const extraArgs = rawOptions.extraArgs === undefined ? [] : rawOptions.extraArgs;
  if (!Array.isArray(extraArgs)) {
    throw new Error("extraArgs must be an array of strings");
  }
  for (const arg of extraArgs) {
    if (typeof arg !== "string" || arg.includes("\0")) {
      throw new Error("Each entry in extraArgs must be a valid string");
    }
  }

  return {
    binaryPath: rawOptions.binaryPath,
    host,
    httpPort,
    mongoPort,
    mongoMaxConns: rawOptions.mongoMaxConns,
    inMemory,
    dataDir: rawOptions.dataDir,
    apiKey: rawOptions.apiKey,
    dbName: rawOptions.dbName,
    startupTimeoutMs,
    extraArgs: [...extraArgs],
  };
}

class BloodbMemoryServer {
  constructor(state) {
    this._child = state.child;
    this._ready = state.ready;
    this._defaultDbName = state.defaultDbName;
    this._autoTempDir = state.autoTempDir;
    this._stopped = false;
    this._stopPromise = null;
    this._exited = false;
    this._exitPromise = new Promise((resolve) => {
      state.child.once("close", () => {
        this._exited = true;
        unregisterActiveServer(this);
        resolve();
      });
    });
    registerActiveServer(this);
  }

  static async create(options) {
    return start(options);
  }

  get uri() {
    return this.getUri();
  }

  get mongoUri() {
    return this._ready.mongoUri;
  }

  get httpUrl() {
    return this._ready.httpUrl;
  }

  get host() {
    return this._ready.host;
  }

  get mongoPort() {
    return this._ready.mongoPort;
  }

  get httpPort() {
    return this._ready.httpPort;
  }

  get pid() {
    return this._child.pid;
  }

  get storageMode() {
    return this._ready.storageMode;
  }

  get dataDir() {
    return this._ready.dataDir;
  }

  getUri(dbName) {
    const effDb = dbName !== undefined ? dbName : this._defaultDbName;
    if (effDb !== undefined) {
      validateDbName(effDb);
      return `${this._ready.mongoUri}/${effDb}`;
    }
    return this._ready.mongoUri;
  }

  _cleanupAutoTempDir() {
    if (this._autoTempDir) {
      try {
        fs.rmSync(this._autoTempDir, { recursive: true, force: true });
      } catch {
        // best-effort cleanup
      }
      this._autoTempDir = null;
    }
  }

  _forceKillSync() {
    if (!this._exited && this._child.exitCode === null && this._child.signalCode === null) {
      try {
        this._child.kill("SIGKILL");
      } catch {
        // ignore if already exited
      }
    }
    this._cleanupAutoTempDir();
  }

  async stop(timeoutMs = 5000) {
    if (typeof timeoutMs !== "number" || !Number.isFinite(timeoutMs) || timeoutMs < 0) {
      throw new Error(`Invalid stop timeoutMs: ${String(timeoutMs)}`);
    }
    if (this._stopped) {
      return;
    }
    if (this._stopPromise) {
      return this._stopPromise;
    }

    this._stopPromise = (async () => {
      try {
        if (!this._exited && this._child.exitCode === null && this._child.signalCode === null) {
          try {
            this._child.kill("SIGTERM");
          } catch {
            // ignore
          }
          let timer;
          const timedOut = await Promise.race([
            this._exitPromise.then(() => false),
            new Promise((resolve) => {
              timer = setTimeout(() => resolve(true), timeoutMs);
              timer.unref();
            }),
          ]);
          clearTimeout(timer);
          if (timedOut && !this._exited) {
            try {
              this._child.kill("SIGKILL");
            } catch {
              // ignore
            }
            await this._exitPromise;
          }
        } else {
          await this._exitPromise;
        }
      } finally {
        unregisterActiveServer(this);
        this._cleanupAutoTempDir();
        this._stopped = true;
      }
    })();

    return this._stopPromise;
  }
}

async function start(rawOptions) {
  const opts = validateOptions(rawOptions);
  const binPath = await ensureBinary(opts.binaryPath);

  let autoTempDir = null;
  let effectiveDataDir = opts.dataDir;
  if (!opts.inMemory && !effectiveDataDir) {
    autoTempDir = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-"));
    effectiveDataDir = autoTempDir;
  }

  const args = [
    "serve",
    "--host",
    opts.host,
    "--port",
    String(opts.httpPort),
    "--mongo-port",
    String(opts.mongoPort),
    "--ready-json",
  ];
  if (opts.inMemory) {
    args.push("--in-memory");
  } else {
    args.push("--data", effectiveDataDir);
  }
  if (opts.apiKey !== undefined) {
    args.push("--api-key", opts.apiKey);
  }
  if (opts.mongoMaxConns !== undefined) {
    args.push("--mongo-max-conns", String(opts.mongoMaxConns));
  }
  args.push(...opts.extraArgs);

  let child;
  try {
    child = spawn(binPath, args, {
      stdio: ["ignore", "pipe", "pipe"],
    });
  } catch (err) {
    if (autoTempDir) {
      fs.rmSync(autoTempDir, { recursive: true, force: true });
    }
    throw err;
  }

  let stderrBuf = "";
  child.stderr.on("data", (chunk) => {
    if (stderrBuf.length < MAX_STDERR_CAPTURE) {
      stderrBuf += chunk.toString("utf8").slice(0, MAX_STDERR_CAPTURE - stderrBuf.length);
    }
  });

  const killAndCleanup = () => {
    if (child.exitCode === null && child.signalCode === null) {
      try {
        child.kill("SIGKILL");
      } catch {
        // ignore
      }
    }
    if (autoTempDir) {
      try {
        fs.rmSync(autoTempDir, { recursive: true, force: true });
      } catch {
        // ignore
      }
      autoTempDir = null;
    }
  };

  let ready;
  try {
    ready = await new Promise((resolve, reject) => {
      let settled = false;
      let stdoutBuf = "";

      const finishErr = (err) => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          reject(err);
        }
      };

      const timer = setTimeout(() => {
        finishErr(
          new Error(
            `Timed out after ${opts.startupTimeoutMs}ms waiting for bloodb --ready-json` +
              (stderrBuf.trim() ? `\nstderr: ${stderrBuf.trim()}` : "")
          )
        );
      }, opts.startupTimeoutMs);
      timer.unref();

      child.on("error", (err) => {
        finishErr(new Error(`Failed to start bloodb (${binPath}): ${err.message}`));
      });

      child.on("exit", (code, signal) => {
        const detail = signal ? `signal ${signal}` : `exit code ${code}`;
        finishErr(
          new Error(
            `bloodb exited before becoming ready (${detail})` +
              (stderrBuf.trim() ? `\nstderr: ${stderrBuf.trim()}` : "")
          )
        );
      });

      child.stdout.on("data", (chunk) => {
        if (settled) return;
        stdoutBuf += chunk.toString("utf8");
        let nlIdx;
        while ((nlIdx = stdoutBuf.indexOf("\n")) !== -1) {
          const line = stdoutBuf.slice(0, nlIdx).trim();
          stdoutBuf = stdoutBuf.slice(nlIdx + 1);
          if (!line) continue;
          let parsed;
          try {
            parsed = JSON.parse(line);
          } catch (err) {
            finishErr(
              new Error(
                `Invalid JSON on bloodb stdout during startup: ${line} (${err.message})` +
                  (stderrBuf.trim() ? `\nstderr: ${stderrBuf.trim()}` : "")
              )
            );
            return;
          }
          if (parsed && parsed.ready === true) {
            settled = true;
            clearTimeout(timer);
            resolve(parsed);
            return;
          }
        }
      });
    });
  } catch (err) {
    killAndCleanup();
    throw err;
  }

  // Drain stdout after startup so pipe never fills
  child.stdout.resume();

  return new BloodbMemoryServer({
    child,
    ready,
    defaultDbName: opts.dbName,
    autoTempDir,
  });
}

module.exports = {
  start,
  BloodbMemoryServer,
};
