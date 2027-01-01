import assert from "node:assert/strict";
import test from "node:test";
import { createWorkerMessageHandler } from "./worker.mjs";

function makeStubClient(instanceId, { recoverDelayMs = 20 } = {}) {
  const docs = [];
  let poisoned = false;
  return {
    instanceId,
    initMs: 12.5,
    get isPoisoned() {
      return poisoned;
    },
    execJson(req) {
      if (poisoned) {
        throw new Error("poisoned");
      }
      if (req.action === "insertOne") {
        docs.push(req.document);
        return {
          status: 200,
          bodyText: JSON.stringify({ ok: true, result: { insertedId: req.document._id } }),
          body: { ok: true, result: { insertedId: req.document._id } },
          elapsedMs: 1.0,
        };
      }
      if (req.action === "find") {
        const snapshot = [...docs];
        return {
          status: 200,
          bodyText: JSON.stringify({ ok: true, result: { documents: snapshot } }),
          body: { ok: true, result: { documents: snapshot } },
          elapsedMs: 1.0,
        };
      }
      throw new Error(`Unsupported stub action: ${req.action}`);
    },
    reset() {
      docs.length = 0;
      return 0.5;
    },
    drop() {
      docs.length = 0;
      return true;
    },
    triggerTrapForTest() {
      poisoned = true;
      return true;
    },
    async recover() {
      await new Promise((r) => setTimeout(r, recoverDelayMs));
      docs.length = 0;
      poisoned = false;
      return recoverDelayMs;
    },
  };
}

test("serializes init and back-to-back insert/find with delayed loader", async () => {
  const replies = [];
  let loadCalls = 0;

  const handler = createWorkerMessageHandler({
    loadClient: async (url, opts) => {
      loadCalls += 1;
      const callNum = loadCalls;
      // If a concurrent second load were triggered, it would resolve faster than the first
      // and reproduce the lost-write overwrite bug.
      const delayMs = callNum === 1 ? 40 : 5;
      await new Promise((r) => setTimeout(r, delayMs));
      return makeStubClient(callNum);
    },
    postMessage: (msg) => replies.push(msg),
  });

  // Send init and insert back-to-back without awaiting init first.
  const pInit = handler({
    data: { id: 1, type: "init", wasmUrl: "/dist/custom.wasm", deterministic: true },
  });
  const pInsert = handler({
    data: {
      id: 2,
      type: "exec",
      request: { action: "insertOne", collection: "items", document: { _id: "k1", v: 1 } },
    },
  });
  const pFind = handler({
    data: {
      id: 3,
      type: "exec",
      request: { action: "find", collection: "items", filter: {} },
    },
  });

  await Promise.all([pInit, pInsert, pFind]);

  assert.equal(loadCalls, 1, "should only initialize one WASM client instance");
  assert.deepEqual(
    replies.map((r) => [r.id, r.type, r.ok]),
    [
      [1, "init", true],
      [2, "exec", true],
      [3, "exec", true],
    ],
  );
  assert.deepEqual(replies[2].body.result.documents, [{ _id: "k1", v: 1 }]);
});

test("serializes exec behind trap recovery and reset recovery", async () => {
  const replies = [];
  let loadCalls = 0;

  const handler = createWorkerMessageHandler({
    loadClient: async () => {
      loadCalls += 1;
      await new Promise((r) => setTimeout(r, 15));
      return makeStubClient(loadCalls, { recoverDelayMs: 30 });
    },
    postMessage: (msg) => replies.push(msg),
  });

  await handler({ data: { id: 1, type: "init" } });

  // Send trap_test (which triggers async recovery) and an insert + find back-to-back.
  const pTrap = handler({ data: { id: 2, type: "trap_test" } });
  const pInsert = handler({
    data: {
      id: 3,
      type: "exec",
      request: { action: "insertOne", collection: "items", document: { _id: "after_trap" } },
    },
  });
  const pFind = handler({
    data: {
      id: 4,
      type: "exec",
      request: { action: "find", collection: "items", filter: {} },
    },
  });

  await Promise.all([pTrap, pInsert, pFind]);

  assert.equal(loadCalls, 1, "recovery should reuse serialized client without spawning a second loader");
  assert.equal(replies[1].type, "trap_test");
  assert.equal(replies[1].ok, true);
  assert.equal(replies[2].ok, true);
  assert.deepEqual(replies[3].body.result.documents, [{ _id: "after_trap" }]);
});
