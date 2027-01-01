// Non-blocking Web Worker hosting the BlooDB wasm32-unknown-unknown cdylib.
import { BlooDBWasmClient } from "./bloodb_wasm_client.mjs";

let client = null;
let wasmUrl = "../../dist/bloodb.wasm";
let deterministic = false;

self.onmessage = async (event) => {
  const msg = event.data || {};
  const { id, type } = msg;

  try {
    if (type === "init") {
      wasmUrl = msg.wasmUrl || wasmUrl;
      deterministic = Boolean(msg.deterministic);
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
        const initMs = await (client ? client.recover() : (client = await BlooDBWasmClient.fromUrl(wasmUrl, { deterministic })).initMs);
        self.postMessage({ id, ok: true, type: "reset", resetMs: initMs, recovered: true });
        return;
      }
      const resetMs = client.reset();
      self.postMessage({ id, ok: true, type: "reset", resetMs, recovered: false });
      return;
    }

    if (type === "trap_test") {
      if (!client || client.isPoisoned) {
        throw new Error("Worker not initialized");
      }
      const trapped = client.triggerTrapForTest();
      const recoverMs = await client.recover();
      self.postMessage({ id, ok: true, type: "trap_test", trapped, recoverMs });
      return;
    }

    if (type === "drop") {
      const dropped = client ? client.drop() : false;
      self.postMessage({ id, ok: true, type: "drop", dropped });
      return;
    }

    throw new Error(`Unknown worker message type: ${type}`);
  } catch (err) {
    self.postMessage({
      id,
      ok: false,
      type,
      error: err instanceof Error ? err.message : String(err),
      poisoned: client ? client.isPoisoned : false,
    });
  }
};
