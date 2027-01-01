// Shared ESM client for the BlooDB wasm32-unknown-unknown cdylib bridge.
// Works in both browser Web Workers and Node.js (>= 20).

const TEXT_ENCODER = new TextEncoder();
const TEXT_DECODER = new TextDecoder("utf-8");

function getCrypto() {
  if (typeof globalThis.crypto !== "undefined" && typeof globalThis.crypto.getRandomValues === "function") {
    return globalThis.crypto;
  }
  throw new Error("Web Crypto API (crypto.getRandomValues) is unavailable in this environment");
}

function getNowNs() {
  if (typeof globalThis.performance !== "undefined" && typeof globalThis.performance.now === "function") {
    return BigInt(Math.round(globalThis.performance.now() * 1e6));
  }
  return BigInt(Date.now()) * 1000000n;
}

export class BlooDBWasmClient {
  constructor(moduleBytes, { deterministic = false } = {}) {
    this._moduleBytes = moduleBytes;
    this._deterministic = deterministic;
    this._instance = null;
    this._exports = null;
    this._handle = 0n;
    this._poisoned = false;
    this.initMs = 0;
  }

  static async fromUrl(url, options = {}) {
    const resp = await fetch(url);
    if (!resp.ok) {
      throw new Error(`Failed to fetch WASM module from ${url}: HTTP ${resp.status}`);
    }
    const bytes = new Uint8Array(await resp.arrayBuffer());
    const client = new BlooDBWasmClient(bytes, options);
    await client.init();
    return client;
  }

  static async fromBytes(bytes, options = {}) {
    const client = new BlooDBWasmClient(bytes, options);
    await client.init();
    return client;
  }

  _buildImports() {
    const self = this;
    return {
      env: {
        bloodb_host_now_ns() {
          return getNowNs();
        },
        bloodb_host_wall_ms() {
          return BigInt(Date.now());
        },
        bloodb_host_tz_offset_secs() {
          // JS getTimezoneOffset() is minutes WEST of UTC; Blood expects seconds EAST of UTC.
          return BigInt(-new Date().getTimezoneOffset() * 60);
        },
        bloodb_host_random_fill(ptr, len) {
          const n = len >>> 0;
          if (n === 0) return 0;
          const p = ptr >>> 0;
          const view = new Uint8Array(self._exports.memory.buffer, p, n);
          // crypto.getRandomValues caps each call at 65536 bytes.
          const cryptoApi = getCrypto();
          const chunk = 65536;
          for (let off = 0; off < n; off += chunk) {
            const end = Math.min(off + chunk, n);
            cryptoApi.getRandomValues(view.subarray(off, end));
          }
          return 0;
        },
      },
    };
  }

  async init() {
    const t0 = performance.now();
    const { instance } = await WebAssembly.instantiate(this._moduleBytes, this._buildImports());
    this._instance = instance;
    this._exports = instance.exports;
    this._poisoned = false;
    if (typeof this._exports.__wasm_call_ctors === "function") {
      this._exports.__wasm_call_ctors();
    }
    const handle = this._exports.bloodb_session_create(this._deterministic ? 1 : 0);
    if (handle === 0n) {
      throw new Error("bloodb_session_create returned null handle (0)");
    }
    this._handle = handle;
    this.initMs = performance.now() - t0;
    return this.initMs;
  }

  get isPoisoned() {
    return this._poisoned;
  }

  get handle() {
    return this._handle;
  }

  _ensureReady() {
    if (this._poisoned || !this._exports || this._handle === 0n) {
      throw new Error("WASM instance is not initialized or was poisoned by a trap; call recover() or init()");
    }
  }

  _alloc(byteLen) {
    if (byteLen === 0) return 0;
    const ptr = this._exports.blood_alloc(byteLen, 16) >>> 0;
    if (ptr === 0) {
      throw new Error(`blood_alloc(${byteLen}, 16) failed (out of WASM linear memory)`);
    }
    return ptr;
  }

  _free(ptr, byteLen) {
    if (ptr !== 0 && byteLen > 0) {
      this._exports.blood_free(ptr, byteLen);
    }
  }

  execJson(request) {
    this._ensureReady();
    const rawReq = typeof request === "string" ? request : JSON.stringify(request);
    const reqBytes = TEXT_ENCODER.encode(rawReq);
    const t0 = performance.now();
    let reqPtr = 0;
    let outPtr = 0;
    let outLen = 0;

    try {
      reqPtr = this._alloc(reqBytes.length);
      if (reqBytes.length > 0) {
        // Always refresh view after blood_alloc (memory.grow may detach previous ArrayBuffer).
        new Uint8Array(this._exports.memory.buffer, reqPtr, reqBytes.length).set(reqBytes);
      }

      const status = this._exports.bloodb_exec_json(this._handle, reqPtr, reqBytes.length);
      this._free(reqPtr, reqBytes.length);
      reqPtr = 0;

      if (status < 0) {
        throw new Error(`bloodb_exec_json returned bridge error code ${status}`);
      }

      outLen = this._exports.bloodb_reply_len(this._handle) >>> 0;
      let bodyText = "";
      if (outLen > 0) {
        outPtr = this._alloc(outLen);
        const copied = this._exports.bloodb_reply_copy(this._handle, outPtr, outLen) >>> 0;
        // Refresh view after blood_alloc / bloodb_reply_copy before decoding.
        const outView = new Uint8Array(this._exports.memory.buffer, outPtr, copied);
        bodyText = TEXT_DECODER.decode(outView.slice());
        this._free(outPtr, outLen);
        outPtr = 0;
      }

      const elapsedMs = performance.now() - t0;
      let body = null;
      try {
        body = bodyText ? JSON.parse(bodyText) : null;
      } catch {
        body = null;
      }
      return { status, bodyText, body, elapsedMs };
    } catch (err) {
      if (err instanceof WebAssembly.RuntimeError) {
        // Per Blood wasm32 contract: discard the instance after any escaping trap.
        this._poisoned = true;
        this._instance = null;
        this._exports = null;
        this._handle = 0n;
      } else {
        if (reqPtr !== 0) {
          try { this._free(reqPtr, reqBytes.length); } catch { /* ignore */ }
        }
        if (outPtr !== 0) {
          try { this._free(outPtr, outLen); } catch { /* ignore */ }
        }
      }
      throw err;
    }
  }

  reset() {
    this._ensureReady();
    const t0 = performance.now();
    try {
      const rc = this._exports.bloodb_session_reset(this._handle);
      if (rc !== 1) {
        throw new Error(`bloodb_session_reset failed with code ${rc}`);
      }
      return performance.now() - t0;
    } catch (err) {
      if (err instanceof WebAssembly.RuntimeError) {
        this._poisoned = true;
        this._instance = null;
        this._exports = null;
        this._handle = 0n;
      }
      throw err;
    }
  }

  drop() {
    if (!this._exports || this._handle === 0n) return false;
    const h = this._handle;
    this._handle = 0n;
    const rc = this._exports.bloodb_session_drop(h);
    return rc === 1;
  }

  async recover() {
    this._instance = null;
    this._exports = null;
    this._handle = 0n;
    this._poisoned = false;
    return this.init();
  }

  // Intentionally triggers a WASM trap (NULL pointer with non-zero slice length)
  // to verify trap latching and clean instance recovery.
  triggerTrapForTest() {
    this._ensureReady();
    try {
      this._exports.bloodb_exec_json(this._handle, 0, 1);
      return false;
    } catch (err) {
      if (err instanceof WebAssembly.RuntimeError) {
        this._poisoned = true;
        this._instance = null;
        this._exports = null;
        this._handle = 0n;
        return true;
      }
      throw err;
    }
  }
}
