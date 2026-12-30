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

const MANAGED_SIGNALS = ["SIGINT", "SIGTERM", "SIGHUP"];
const SIGNAL_GRACE_MS = 1000;
const SIGNAL_KILL_CAP_MS = 250;
const PROCESS_REGISTRY_KEY = Symbol.for("bloodb.processRegistry.v1");

function cleanupTempDirPath(dir) {
  if (!dir) {
    return;
  }
  try {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 3, retryDelay: 10 });
  } catch {
    // best-effort cleanup
  }
}

function getProcessRegistry() {
  let registry = globalThis[PROCESS_REGISTRY_KEY];
  if (registry) {
    return registry;
  }

  const signalHandlers = Object.create(null);

  const onProcessExit = () => {
    for (const m of registry.drainingEntries) {
      m.forceKillSync();
    }
    for (const m of Array.from(registry.activeChildren)) {
      m.forceKillSync();
    }
    registry.activeChildren.clear();
    registry.drainingEntries = [];
  };

  const onNewListener = (event, listener) => {
    if (!MANAGED_SIGNALS.includes(event) || listener === signalHandlers[event] || registry.reprepending) {
      return;
    }
    queueMicrotask(() => {
      if (!registry.hooksRegistered || registry.reprepending) {
        return;
      }
      const cur = process.rawListeners(event);
      if (cur.length > 0 && cur[0] !== signalHandlers[event] && cur.includes(signalHandlers[event])) {
        registry.reprepending = true;
        try {
          process.removeListener(event, signalHandlers[event]);
          process.prependListener(event, signalHandlers[event]);
        } finally {
          registry.reprepending = false;
        }
      }
    });
  };

  const registerHooks = () => {
    if (!process.rawListeners("exit").includes(onProcessExit)) {
      process.on("exit", onProcessExit);
    }
    if (!process.rawListeners("newListener").includes(onNewListener)) {
      process.on("newListener", onNewListener);
    }
    for (const sig of MANAGED_SIGNALS) {
      if (!process.rawListeners(sig).includes(signalHandlers[sig])) {
        process.prependListener(sig, signalHandlers[sig]);
      }
    }
    registry.hooksRegistered = true;
  };

  const unregisterAllHooks = () => {
    if (!registry.hooksRegistered) {
      return;
    }
    process.removeListener("exit", onProcessExit);
    process.removeListener("newListener", onNewListener);
    for (const sig of MANAGED_SIGNALS) {
      process.removeListener(sig, signalHandlers[sig]);
    }
    registry.hooksRegistered = false;
  };

  const onProcessSignal = async (sig) => {
    const otherListeners = process.rawListeners(sig).filter((fn) => fn !== signalHandlers[sig]);
    if (otherListeners.length > 0) {
      return;
    }

    if (registry.drainingSignal !== null) {
      for (const m of registry.drainingEntries) {
        m.forceKillSync();
      }
      for (const m of Array.from(registry.activeChildren)) {
        m.forceKillSync();
      }
      registry.activeChildren.clear();
      registry.drainingEntries = [];
      registry.drainingSignal = null;
      unregisterAllHooks();
      process.kill(process.pid, sig);
      return;
    }

    registry.drainingSignal = sig;
    const entries = Array.from(registry.activeChildren);
    registry.drainingEntries = entries;

    for (const m of entries) {
      m.sendSignal("SIGTERM");
    }

    let graceTimer;
    await Promise.race([
      Promise.all(entries.map((m) => m.exitPromise)),
      new Promise((resolve) => {
        graceTimer = setTimeout(resolve, SIGNAL_GRACE_MS);
      }),
    ]);
    clearTimeout(graceTimer);

    const remaining = entries.filter((m) => !m.exited);
    if (remaining.length > 0) {
      for (const m of remaining) {
        m.sendSignal("SIGKILL");
      }
      let killTimer;
      await Promise.race([
        Promise.all(remaining.map((m) => m.exitPromise)),
        new Promise((resolve) => {
          killTimer = setTimeout(resolve, SIGNAL_KILL_CAP_MS);
        }),
      ]);
      clearTimeout(killTimer);
    }

    for (const m of entries) {
      m.destroyStreams();
      m.cleanupTempDir();
    }
    for (const m of Array.from(registry.activeChildren)) {
      if (!entries.includes(m)) {
        m.forceKillSync();
      }
    }
    registry.activeChildren.clear();
    registry.drainingEntries = [];
    unregisterAllHooks();
    registry.drainingSignal = null;
    process.kill(process.pid, sig);
  };

  for (const sig of MANAGED_SIGNALS) {
    signalHandlers[sig] = () => {
      void onProcessSignal(sig);
    };
  }

  const maybeUnregisterHooks = () => {
    if (
      registry.activeChildren.size === 0 &&
      registry.pendingStarts === 0 &&
      registry.drainingSignal === null
    ) {
      unregisterAllHooks();
    }
  };

  registry = {
    activeChildren: new Set(),
    hooksRegistered: false,
    pendingStarts: 0,
    drainingSignal: null,
    drainingEntries: [],
    reprepending: false,
    signalHandlers,
    onProcessExit,
    onNewListener,
    registerHooks,
    unregisterAllHooks,
    beginStartup() {
      registry.pendingStarts += 1;
      registerHooks();
    },
    endStartup() {
      if (registry.pendingStarts > 0) {
        registry.pendingStarts -= 1;
      }
      maybeUnregisterHooks();
    },
    registerManagedChild(managed) {
      registry.activeChildren.add(managed);
      registerHooks();
    },
    unregisterManagedChild(managed) {
      registry.activeChildren.delete(managed);
      maybeUnregisterHooks();
    },
  };

  globalThis[PROCESS_REGISTRY_KEY] = registry;
  return registry;
}

function createManagedChild(child, autoTempDir, registry) {
  let exitResolved = false;
  let resolveExit;
  const exitPromise = new Promise((resolve) => {
    resolveExit = resolve;
  });

  const managed = {
    child,
    autoTempDir,
    exited: false,
    exitPromise,
    cleanupTempDir() {
      if (managed.autoTempDir) {
        const dir = managed.autoTempDir;
        managed.autoTempDir = null;
        cleanupTempDirPath(dir);
      }
    },
    destroyStreams() {
      for (const stream of [child.stdout, child.stderr]) {
        if (stream && !stream.destroyed) {
          try {
            stream.destroy();
          } catch {
            // ignore
          }
        }
      }
    },
    sendSignal(sig) {
      if (!managed.exited && child.exitCode === null && child.signalCode === null) {
        try {
          child.kill(sig);
        } catch {
          // ignore if already exited
        }
      }
    },
    forceKillSync() {
      managed.sendSignal("SIGKILL");
      managed.destroyStreams();
      managed.cleanupTempDir();
    },
  };

  const finishExit = () => {
    managed.exited = true;
    registry.unregisterManagedChild(managed);
    managed.cleanupTempDir();
    if (!exitResolved) {
      exitResolved = true;
      resolveExit();
    }
  };

  child.once("exit", finishExit);
  child.once("close", finishExit);
  child.once("error", finishExit);

  return managed;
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
    this._managed = state.managed;
    this._registry = state.registry;
    this._ready = state.ready;
    this._defaultDbName = state.defaultDbName;
    this._stopped = false;
    this._stopPromise = null;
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
    return this._managed.child.pid;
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

    const managed = this._managed;
    const child = managed.child;
    const registry = this._registry;
    this._stopPromise = (async () => {
      try {
        const waitWithCap = async (ms) => {
          let timer;
          const timedOut = await Promise.race([
            managed.exitPromise.then(() => false),
            new Promise((resolve) => {
              timer = setTimeout(() => resolve(true), ms);
              timer.unref();
            }),
          ]);
          clearTimeout(timer);
          return timedOut;
        };

        if (!managed.exited && child.exitCode === null && child.signalCode === null) {
          managed.sendSignal("SIGTERM");
          const timedOut = await waitWithCap(timeoutMs);
          if (timedOut && !managed.exited) {
            managed.sendSignal("SIGKILL");
            await waitWithCap(SIGNAL_KILL_CAP_MS);
          }
        } else if (!managed.exited) {
          await waitWithCap(SIGNAL_KILL_CAP_MS);
        }
      } finally {
        managed.destroyStreams();
        registry.unregisterManagedChild(managed);
        managed.cleanupTempDir();
        this._stopped = true;
      }
    })();

    return this._stopPromise;
  }
}

async function start(rawOptions) {
  const opts = validateOptions(rawOptions);
  const registry = getProcessRegistry();
  if (registry.drainingSignal !== null) {
    return new Promise(() => {});
  }

  let binPath;
  try {
    binPath = await ensureBinary(opts.binaryPath);
  } catch (err) {
    if (registry.drainingSignal !== null) {
      return new Promise(() => {});
    }
    throw err;
  }

  if (registry.drainingSignal !== null) {
    return new Promise(() => {});
  }

  let autoTempDir = null;
  let child = null;
  let managed = null;

  registry.beginStartup();
  try {
    if (registry.drainingSignal !== null) {
      return new Promise(() => {});
    }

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

    child = spawn(binPath, args, {
      stdio: ["ignore", "pipe", "pipe"],
    });
    managed = createManagedChild(child, autoTempDir, registry);
    autoTempDir = null;
    registry.registerManagedChild(managed);
  } catch (err) {
    cleanupTempDirPath(autoTempDir);
    throw err;
  } finally {
    registry.endStartup();
  }

  let stderrBuf = "";
  const onStderrData = (chunk) => {
    if (stderrBuf.length < MAX_STDERR_CAPTURE) {
      stderrBuf += chunk.toString("utf8").slice(0, MAX_STDERR_CAPTURE - stderrBuf.length);
    }
  };
  child.stderr.on("data", onStderrData);

  let ready;
  try {
    ready = await new Promise((resolve, reject) => {
      let settled = false;
      let stdoutBuf = "";
      let timer;
      let exitInfo = null;
      let exitFlushTimer = null;

      const cleanupStartup = () => {
        clearTimeout(timer);
        clearTimeout(exitFlushTimer);
        child.removeListener("error", onStartError);
        child.removeListener("exit", onStartExit);
        child.removeListener("close", onStartClose);
        child.stdout.removeListener("data", onStdoutData);
      };

      const finishErr = (err) => {
        if (!settled) {
          settled = true;
          cleanupStartup();
          reject(err);
        }
      };

      const emitExitError = () => {
        if (!exitInfo) {
          return;
        }
        const detail = exitInfo.signal ? `signal ${exitInfo.signal}` : `exit code ${exitInfo.code}`;
        finishErr(
          new Error(
            `bloodb exited before becoming ready (${detail})` +
              (stderrBuf.trim() ? `\nstderr: ${stderrBuf.trim()}` : "")
          )
        );
      };

      const onStartError = (err) => {
        if (registry.drainingSignal !== null) {
          if (!settled) {
            settled = true;
            cleanupStartup();
          }
          return;
        }
        finishErr(new Error(`Failed to start bloodb (${binPath}): ${err.message}`));
      };

      const onStartExit = (code, signal) => {
        if (registry.drainingSignal !== null) {
          if (!settled) {
            settled = true;
            cleanupStartup();
          }
          return;
        }
        if (settled) {
          return;
        }
        exitInfo = { code, signal };
        exitFlushTimer = setTimeout(() => {
          if (registry.drainingSignal !== null) {
            if (!settled) {
              settled = true;
              cleanupStartup();
            }
            return;
          }
          emitExitError();
        }, 100);
        exitFlushTimer.unref();
      };

      const onStartClose = () => {
        if (registry.drainingSignal !== null) {
          if (!settled) {
            settled = true;
            cleanupStartup();
          }
          return;
        }
        if (exitInfo !== null) {
          emitExitError();
        }
      };

      const onStdoutData = (chunk) => {
        if (registry.drainingSignal !== null) {
          if (!settled) {
            settled = true;
            cleanupStartup();
          }
          return;
        }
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
            cleanupStartup();
            resolve(parsed);
            return;
          }
        }
      };

      timer = setTimeout(() => {
        if (registry.drainingSignal !== null) {
          if (!settled) {
            settled = true;
            cleanupStartup();
          }
          return;
        }
        finishErr(
          new Error(
            `Timed out after ${opts.startupTimeoutMs}ms waiting for bloodb --ready-json` +
              (stderrBuf.trim() ? `\nstderr: ${stderrBuf.trim()}` : "")
          )
        );
      }, opts.startupTimeoutMs);
      timer.unref();

      child.on("error", onStartError);
      child.on("exit", onStartExit);
      child.on("close", onStartClose);
      child.stdout.on("data", onStdoutData);
    });
  } catch (err) {
    if (registry.drainingSignal !== null) {
      return new Promise(() => {});
    }
    managed.sendSignal("SIGKILL");
    managed.destroyStreams();
    if (!managed.exited) {
      let killTimer;
      await Promise.race([
        managed.exitPromise,
        new Promise((resolve) => {
          killTimer = setTimeout(resolve, SIGNAL_KILL_CAP_MS);
          killTimer.unref();
        }),
      ]);
      clearTimeout(killTimer);
    }
    registry.unregisterManagedChild(managed);
    managed.cleanupTempDir();
    throw err;
  }

  // Drain stdout and stderr after startup so pipes never fill
  child.stdout.resume();
  child.stderr.removeListener("data", onStderrData);
  child.stderr.resume();

  return new BloodbMemoryServer({
    managed,
    registry,
    ready,
    defaultDbName: opts.dbName,
  });
}

module.exports = {
  start,
  BloodbMemoryServer,
};
