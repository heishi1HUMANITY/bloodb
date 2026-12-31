import { after, before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { start } from "@bloodb/bloodb";

describe("GitHub Actions + @bloodb/bloodb", () => {
  let db;

  before(async () => {
    db = await start();
  });

  after(async () => {
    if (db) {
      await db.stop();
    }
  });

  it("serves /health and executes /api insertOne + find", async () => {
    const health = await fetch(`${db.httpUrl}/health`).then((r) => r.json());
    assert.equal(health.ok, true);
    assert.equal(health.result.storageMode, "memory");

    const ins = await fetch(`${db.httpUrl}/api`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: "insertOne",
        collection: "ci_runs",
        document: { _id: "run-1", status: "passed", runner: "ubuntu-24.04" },
      }),
    }).then((r) => r.json());
    assert.equal(ins.ok, true);

    const found = await fetch(`${db.httpUrl}/api`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: "find",
        collection: "ci_runs",
        filter: { _id: "run-1" },
      }),
    }).then((r) => r.json());
    assert.equal(found.ok, true);
    assert.equal(found.result.documents.length, 1);
    assert.equal(found.result.documents[0].status, "passed");
  });

  it("exposes validated connection URIs via getUri()", () => {
    assert.equal(db.getUri("ci_smoke"), `${db.mongoUri}/ci_smoke`);
    assert.throws(() => db.getUri("bad db!"), /Invalid dbName/);
  });
});
