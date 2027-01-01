// Non-blocking Web Worker hosting the BlooDB wasm32-unknown-unknown cdylib.
import { BlooDBWasmClient } from "./bloodb_wasm_client.mjs";

const DEFAULT_WASM_URL = "../../dist/bloodb.wasm";

export function createWorkerMessageHandler({
  loadClient = (url, opts) => BlooDBWasmClient.fromUrl(url, opts),
  postMessage = (msg) => self.postMessage(msg),
} = {}) {
  let client = null;
  let wasmUrl = DEFAULT_WASM_URL;
  let deterministic = false;
  let queue = Promise.resolve();

  async function handleMessage(msg) {
    const { id, type } = msg;

    try {
      if (type === "init") {
        wasmUrl = msg.wasmUrl || wasmUrl;
        deterministic = Boolean(msg.deterministic);
        if (client) {
          try {
            client.drop();
          } catch {
            /* ignore drop error during re-init */
          }
          client = null;
        }
        client = await loadClient(wasmUrl, { deterministic });
        postMessage({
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
          client = await loadClient(wasmUrl, { deterministic });
        }
        const res = client.execJson(msg.request);
        postMessage({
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
            client = await loadClient(wasmUrl, { deterministic });
            resetMs = client.initMs;
          }
          postMessage({ id, ok: true, type: "reset", resetMs, recovered: true });
          return;
        }
        const resetMs = client.reset();
        postMessage({ id, ok: true, type: "reset", resetMs, recovered: false });
        return;
      }

      if (type === "trap_test") {
        if (!client || client.isPoisoned) {
          throw new Error("Worker not initialized");
        }
        const trapped = client.triggerTrapForTest();
        const recoverMs = await client.recover();
        postMessage({ id, ok: true, type: "trap_test", trapped, recoverMs });
        return;
      }

      if (type === "drop") {
        const dropped = client ? client.drop() : false;
        client = null;
        postMessage({ id, ok: true, type: "drop", dropped });
        return;
      }

      throw new Error(`Unknown worker message type: ${type}`);
    } catch (err) {
      postMessage({
        id,
        ok: false,
        type,
        error: err instanceof Error ? err.message : String(err),
        poisoned: client ? client.isPoisoned : false,
      });
    }
  }

  return (event) => {
    const msg = (event && event.data) || {};
    const run = queue.then(() => handleMessage(msg));
    queue = run.catch(() => {});
    return run;
  };
}

if (typeof self !== "undefined" && typeof self.postMessage === "function") {
  self.onmessage = createWorkerMessageHandler();
}
