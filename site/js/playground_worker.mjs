// Dedicated Web Worker hosting BlooDB's wasm32-unknown-unknown cdylib off the main thread.
import { BlooDBWasmClient } from "./bloodb_wasm_client.mjs";

const DEFAULT_WASM_URL = "../wasm/bloodb.wasm";

let client = null;
let wasmUrl = DEFAULT_WASM_URL;
let deterministic = false;
let queue = Promise.resolve();

async function handleMessage(msg) {
  const { id, type } = msg || {};

  try {
    if (type === "init") {
      wasmUrl = msg.wasmUrl || wasmUrl;
      deterministic = Boolean(msg.deterministic);
      if (client) {
        try {
          client.drop();
        } catch {
          /* ignore drop error on re-init */
        }
        client = null;
      }
      client = await BlooDBWasmClient.fromUrl(wasmUrl, { deterministic });
      self.postMessage({
        id,
        ok: true,
        type: "init",
        initMs: client.initMs,
        deterministic,
      });
      return;
    }

    if (type === "exec") {
      if (!client || client.isPoisoned) {
        client = await BlooDBWasmClient.fromUrl(wasmUrl, { deterministic });
      }
      const res = client.execJson(msg.request);
      self.postMessage({
        id,
        ok: true,
        type: "exec",
        status: res.status,
        bodyText: res.bodyText,
        body: res.body,
        elapsedMs: res.elapsedMs,
      });
      return;
    }

    if (type === "reset") {
      if (!client || client.isPoisoned) {
        let resetMs;
        if (client) {
          resetMs = await client.recover();
        } else {
          client = await BlooDBWasmClient.fromUrl(wasmUrl, { deterministic });
          resetMs = client.initMs;
        }
        self.postMessage({ id, ok: true, type: "reset", resetMs, recovered: true });
        return;
      }
      const resetMs = client.reset();
      self.postMessage({ id, ok: true, type: "reset", resetMs, recovered: false });
      return;
    }

    if (type === "drop") {
      const dropped = client ? client.drop() : false;
      client = null;
      self.postMessage({ id, ok: true, type: "drop", dropped });
      return;
    }

    throw new Error(`Unknown worker message type: ${String(type)}`);
  } catch (err) {
    self.postMessage({
      id,
      ok: false,
      type,
      error: err instanceof Error ? err.message : String(err),
      poisoned: client ? client.isPoisoned : false,
    });
  }
}

self.onmessage = (event) => {
  const run = queue.then(() => handleMessage(event.data));
  queue = run.catch(() => {});
  return run;
};
