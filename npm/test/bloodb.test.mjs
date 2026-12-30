import test from "node:test";
import assert from "node:assert/strict";
import { execFile, spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const NPM_DIR = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(NPM_DIR, "..");
const PKG_VERSION = JSON.parse(fs.readFileSync(path.join(NPM_DIR, "package.json"), "utf8")).version;
const RELEASE_SCRIPT = path.join(REPO_ROOT, "scripts", "package_release.py");
const CGI_BINARY = path.join(REPO_ROOT, "dist", "bloodb.cgi");
const MONGOOSE_ENTRY = path.join(REPO_ROOT, "scripts", "mongo_compat", "node_modules", "mongoose", "index.js");

const require = createRequire(import.meta.url);
const { start, BloodbMemoryServer, downloadBinary } = require("../lib/index.cjs");
const { getVendorPath, getCachePath, resolveBinary, ensureBinary } = require("../lib/binary.cjs");

function buildStrippedEnv(extra = {}) {
  const rawPath = process.env.PATH || "";
  const filteredPath = rawPath
    .split(path.delimiter)
    .filter((seg) => seg && !seg.includes(".blood") && !fs.existsSync(path.join(seg, "blood")))
    .join(path.delimiter);
  const env = { ...process.env, PATH: filteredPath };
  delete env.BLOODB_BIN;
  delete env.BLOODB_SKIP_DOWNLOAD;
  delete env.BLOODB_DOWNLOAD_BASE_URL;
  delete env.BLOODB_ALLOW_INSECURE_DOWNLOAD;
  delete env.GATEWAY_INTERFACE;
  delete env.BLOODB_DATA_DIR;
  delete env.BLOODB_API_KEY;
  return { ...env, ...extra };
}

function startReleaseHttpServer(releaseDir) {
  const tarballName = `bloodb-v${PKG_VERSION}-linux-x64.tar.gz`;
  const tarballBytes = fs.readFileSync(path.join(releaseDir, tarballName));
  const sumsText = fs.readFileSync(path.join(releaseDir, "SHA256SUMS.txt"), "utf8");

  const server = http.createServer((req, res) => {
    const urlPath = (req.url || "").split("?")[0];
    if (urlPath === `/redirect/${tarballName}`) {
      res.writeHead(302, { Location: `/files/${tarballName}` });
      res.end();
      return;
    }
    if (urlPath === `/redirect/SHA256SUMS.txt`) {
      res.writeHead(302, { Location: `/files/SHA256SUMS.txt` });
      res.end();
      return;
    }
    if (urlPath === `/files/${tarballName}` || urlPath === `/tampered/${tarballName}`) {
      res.writeHead(200, {
        "Content-Type": "application/gzip",
        "Content-Length": String(tarballBytes.length),
      });
      res.end(tarballBytes);
      return;
    }
    if (urlPath === `/files/SHA256SUMS.txt`) {
      res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
      res.end(sumsText);
      return;
    }
    if (urlPath === `/tampered/SHA256SUMS.txt`) {
      const badHex = "0".repeat(64);
      res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
      res.end(`${badHex}  ${tarballName}\n`);
      return;
    }
    res.writeHead(404);
    res.end("Not found");
  });

  return new Promise((resolve, reject) => {
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, port: addr.port });
    });
  });
}

function sendOpMsgPing(host, port) {
  // Minimal OP_MSG { ping: 1, $db: "admin" }
  const docBuf = Buffer.concat([
    Buffer.from([0x00, 0x00, 0x00, 0x00]), // placeholder size
    Buffer.from([0x10]), // int32
    Buffer.from("ping\0", "utf8"),
    Buffer.from([0x01, 0x00, 0x00, 0x00]),
    Buffer.from([0x02]), // string
    Buffer.from("$db\0", "utf8"),
    Buffer.from([0x06, 0x00, 0x00, 0x00]),
    Buffer.from("admin\0", "utf8"),
    Buffer.from([0x00]), // doc terminator
  ]);
  docBuf.writeInt32LE(docBuf.length, 0);

  const totalLen = 16 + 4 + 1 + docBuf.length;
  const pkt = Buffer.alloc(totalLen);
  pkt.writeInt32LE(totalLen, 0);
  pkt.writeInt32LE(1, 4); // requestID
  pkt.writeInt32LE(0, 8); // responseTo
  pkt.writeInt32LE(2013, 12); // OP_MSG
  pkt.writeUInt32LE(0, 16); // flagBits
  pkt.writeUInt8(0, 20); // section kind 0
  docBuf.copy(pkt, 21);

  return new Promise((resolve, reject) => {
    const sock = net.createConnection({ host, port });
    const chunks = [];
    let expectedLen = null;

    sock.setTimeout(5000);
    sock.on("timeout", () => {
      sock.destroy();
      reject(new Error("OP_MSG ping timed out"));
    });
    sock.on("error", reject);
    sock.on("connect", () => {
      sock.write(pkt);
    });
    sock.on("data", (chunk) => {
      chunks.push(chunk);
      const buf = Buffer.concat(chunks);
      if (expectedLen === null && buf.length >= 4) {
        expectedLen = buf.readInt32LE(0);
      }
      if (expectedLen !== null && buf.length >= expectedLen) {
        sock.end();
        const opCode = buf.readInt32LE(12);
        const respTo = buf.readInt32LE(8);
        assert.equal(opCode, 2013);
        assert.equal(respTo, 1);
        resolve(buf);
      }
    });
  });
}

test("npm release packaging, fail-closed SHA-256, zero-Blood install, ESM/CJS/CLI, and Mongoose v9", async () => {
  assert.ok(fs.existsSync(CGI_BINARY), `Missing portable binary ${CGI_BINARY}; run blood run scripts/build.blood first`);

  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-npm-e2e-"));
  const envReleaseDir = process.env.BLOODB_TEST_RELEASE_DIR
    ? path.resolve(REPO_ROOT, process.env.BLOODB_TEST_RELEASE_DIR)
    : null;
  const releaseDir = envReleaseDir || path.join(workRoot, "release");
  const packDir = path.join(workRoot, "pack");
  const projDir = path.join(workRoot, "consumer-proj");
  const fakeHome = path.join(workRoot, "home");
  fs.mkdirSync(packDir, { recursive: true });
  fs.mkdirSync(projDir, { recursive: true });
  fs.mkdirSync(fakeHome, { recursive: true });

  let httpCtx = null;
  try {
    const expectedTarball = path.join(releaseDir, `bloodb-v${PKG_VERSION}-linux-x64.tar.gz`);
    const expectedSums = path.join(releaseDir, "SHA256SUMS.txt");
    if (envReleaseDir) {
      assert.ok(fs.existsSync(expectedTarball), `BLOODB_TEST_RELEASE_DIR missing ${expectedTarball}`);
      assert.ok(fs.existsSync(expectedSums), `BLOODB_TEST_RELEASE_DIR missing ${expectedSums}`);
    } else {
      // 1. Package dist/bloodb.cgi into temp release dir
      const { stdout: pkgSummaryRaw } = await execFileAsync(
        "python3",
        [
          RELEASE_SCRIPT,
          "--binary",
          CGI_BINARY,
          "--version",
          PKG_VERSION,
          "--platform",
          "linux-x64",
          "--out-dir",
          releaseDir,
        ],
        { encoding: "utf8" }
      );
      const pkgSummary = JSON.parse(pkgSummaryRaw);
      assert.equal(pkgSummary.version, PKG_VERSION);
    }
    assert.ok(fs.existsSync(expectedTarball));
    assert.ok(fs.existsSync(expectedSums));

    // 2. Start local HTTP server with redirect + tampered-checksum endpoints
    httpCtx = await startReleaseHttpServer(releaseDir);
    const baseUrl = `http://127.0.0.1:${httpCtx.port}`;

    // 3. Tampered SHA-256 download must fail closed and leave no binary behind
    const tamperedDest = path.join(workRoot, "tampered-dest", "bloodb-linux-x64");
    await assert.rejects(
      () =>
        downloadBinary({
          baseUrl: `${baseUrl}/tampered`,
          destPath: tamperedDest,
        }),
      /SHA-256 verification failed/
    );
    assert.equal(fs.existsSync(tamperedDest), false);

    // 4. Pack npm/ and install into clean project with NO Blood toolchain on PATH
    const { stdout: packStdout } = await execFileAsync("npm", ["pack", "--pack-destination", packDir], {
      cwd: NPM_DIR,
      encoding: "utf8",
    });
    const packedName = packStdout
      .trim()
      .split(/\r?\n/)
      .pop();
    const packedTgz = path.join(packDir, packedName);
    assert.ok(fs.existsSync(packedTgz), `Missing packed tarball ${packedTgz}`);

    fs.writeFileSync(
      path.join(projDir, "package.json"),
      JSON.stringify({ name: "bloodb-consumer-test", version: "1.0.0", private: true }, null, 2)
    );

    const noBloodEnv = buildStrippedEnv({
      HOME: fakeHome,
      BLOODB_DOWNLOAD_BASE_URL: `${baseUrl}/redirect`,
      npm_config_cache: path.join(workRoot, "npm-cache"),
      npm_config_dangerously_allow_all_scripts: "true",
    });

    // Confirm 'blood' is NOT on PATH
    const whichBlood = spawnSync("sh", ["-c", "command -v blood"], { env: noBloodEnv, encoding: "utf8" });
    assert.notEqual(whichBlood.status, 0, "Expected 'blood' to be absent from stripped PATH");

    await execFileAsync("npm", ["install", "--no-audit", "--no-fund", packedTgz], {
      cwd: projDir,
      env: noBloodEnv,
      encoding: "utf8",
    });
    const installedVendorBin = path.join(projDir, "node_modules", "bloodb", "vendor", "bloodb-linux-x64");
    assert.ok(fs.existsSync(installedVendorBin), "Expected postinstall to download vendor/bloodb-linux-x64");

    // 5. Verify npx bloodb --version outputs bloodb 0.3.0
    const { stdout: verStdout } = await execFileAsync("npx", ["--no-install", "bloodb", "--version"], {
      cwd: projDir,
      env: noBloodEnv,
      encoding: "utf8",
    });
    assert.equal(verStdout.trim(), `bloodb ${PKG_VERSION}`);

    // 6a. Verify ESM + CJS imports + parallel ephemeral instances + raw HTTP & Wire OP_MSG
    const installedEsmCheck = `
      import assert from "node:assert/strict";
      import { start, BloodbMemoryServer } from "bloodb";
      const [db1, db2] = await Promise.all([
        start(),
        BloodbMemoryServer.create({ dbName: "app_test" }),
      ]);
      try {
        assert.notEqual(db1.httpPort, db2.httpPort);
        assert.notEqual(db1.mongoPort, db2.mongoPort);
        assert.equal(db1.storageMode, "memory");
        assert.equal(db1.dataDir, undefined);
        assert.equal(db2.getUri(), db2.mongoUri + "/app_test");
        assert.equal(db2.uri, db2.mongoUri + "/app_test");
        assert.ok(db1.pid > 0 && db2.pid > 0);
        const h1 = await fetch(db1.httpUrl + "/health").then((r) => r.json());
        assert.equal(h1.ok, true);
        assert.equal(h1.result.engine, "BlooDB ${PKG_VERSION}");
        assert.equal(h1.result.storageMode, "memory");
      } finally {
        await db1.stop();
        await db1.stop(); // idempotent
        await db2.stop();
      }
    `;
    await execFileAsync("node", ["--input-type=module", "-e", installedEsmCheck], {
      cwd: projDir,
      env: noBloodEnv,
      encoding: "utf8",
    });

    const installedCjsCheck = `
      const assert = require("node:assert/strict");
      const { start, BloodbMemoryServer } = require("bloodb");
      (async () => {
        const db = await start({ dbName: "cjs_db" });
        try {
          assert.equal(db.getUri(), db.mongoUri + "/cjs_db");
          assert.equal(db.getUri("other_db"), db.mongoUri + "/other_db");
          assert.throws(() => db.getUri("bad db!"));
        } finally {
          await db.stop();
        }
      })().catch((e) => { console.error(e); process.exit(1); });
    `;
    await execFileAsync("node", ["-e", installedCjsCheck], {
      cwd: projDir,
      env: noBloodEnv,
      encoding: "utf8",
    });

    // Wire OP_MSG ping using installed vendor binary directly from consumer-proj
    const wireDb = await start({ binaryPath: installedVendorBin });
    try {
      await sendOpMsgPing(wireDb.host, wireDb.mongoPort);
    } finally {
      await wireDb.stop();
    }

    // 6b. Disk mode auto-temp cleanup vs user dataDir persistence
    const autoDiskDb = await start({ binaryPath: installedVendorBin, inMemory: false });
    const autoDir = autoDiskDb.dataDir;
    assert.equal(autoDiskDb.storageMode, "disk");
    assert.ok(autoDir && fs.existsSync(autoDir));
    await autoDiskDb.stop();
    assert.equal(fs.existsSync(autoDir), false, "Auto-created temp dataDir must be cleaned up on stop()");

    const userDataDir = path.join(workRoot, "user-persistent-data");
    fs.mkdirSync(userDataDir, { recursive: true });
    const persistDb1 = await start({ binaryPath: installedVendorBin, dataDir: userDataDir });
    assert.equal(persistDb1.storageMode, "disk");
    assert.equal(persistDb1.dataDir, userDataDir);
    const insRes = await fetch(`${persistDb1.httpUrl}/api`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: "insertOne",
        collection: "items",
        document: { _id: "k1", label: "persisted" },
      }),
    }).then((r) => r.json());
    assert.equal(insRes.ok, true);
    await persistDb1.stop();
    assert.ok(fs.existsSync(userDataDir), "User-provided dataDir must NOT be deleted on stop()");

    const persistDb2 = await start({ binaryPath: installedVendorBin, dataDir: userDataDir });
    try {
      const findRes = await fetch(`${persistDb2.httpUrl}/api`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "find",
          collection: "items",
          filter: { _id: "k1" },
        }),
      }).then((r) => r.json());
      assert.equal(findRes.ok, true);
      assert.equal(findRes.result.documents.length, 1);
      assert.equal(findRes.result.documents[0].label, "persisted");
    } finally {
      await persistDb2.stop();
    }

    // 6c. Option validation
    await assert.rejects(() => start({ binaryPath: installedVendorBin, unknownKey: 1 }), /Unknown option/);
    await assert.rejects(
      () => start({ binaryPath: installedVendorBin, inMemory: true, dataDir: userDataDir }),
      /Cannot combine inMemory/
    );
    await assert.rejects(() => start({ binaryPath: installedVendorBin, dbName: "bad.db" }), /Invalid dbName/);
    await assert.rejects(() => start({ binaryPath: installedVendorBin, httpPort: -1 }), /Invalid httpPort/);
    await assert.rejects(() => start({ binaryPath: installedVendorBin, mongoPort: 70000 }), /Invalid mongoPort/);
    await assert.rejects(() => start({ binaryPath: installedVendorBin, mongoMaxConns: 0 }), /Invalid mongoMaxConns/);
    await assert.rejects(() => start({ binaryPath: installedVendorBin, extraArgs: [123] }), /extraArgs/);

    // 7. Real Mongoose v9 CRUD + unique index + aggregate + schema validation (when installed)
    if (fs.existsSync(MONGOOSE_ENTRY)) {
      const mongooseScript = `
        import assert from "node:assert/strict";
        import { createRequire } from "node:module";
        import { start } from "bloodb";
        const req = createRequire(import.meta.url);
        const mongoose = req(${JSON.stringify(MONGOOSE_ENTRY)});
        const db = await start();
        const conn = mongoose.createConnection();
        try {
          await conn.openUri(db.getUri("mongoose_npm_test"), {
            serverSelectionTimeoutMS: 5000,
            connectTimeoutMS: 5000,
            socketTimeoutMS: 5000,
          });
          const ItemSchema = new mongoose.Schema({
            sku: { type: String, required: true, unique: true },
            category: { type: String, enum: ["book", "gear"], required: true },
            price: { type: Number, min: 1 },
          }, { versionKey: false, autoIndex: false });
          const Item = conn.model("Item", ItemSchema);
          await Item.syncIndexes();
          await Item.create([
            { sku: "B1", category: "book", price: 20 },
            { sku: "B2", category: "book", price: 30 },
            { sku: "G1", category: "gear", price: 50 },
          ]);
          await assert.rejects(() => Item.create({ sku: "B1", category: "book", price: 10 }));
          await assert.rejects(() => Item.create({ sku: "BAD", category: "food", price: 10 }), { name: "ValidationError" });
          const agg = await Item.aggregate([
            { $match: { category: "book" } },
            { $group: { _id: "$category", total: { $sum: "$price" }, count: { $sum: 1 } } },
          ]);
          assert.equal(agg.length, 1);
          assert.equal(agg[0].total, 50);
          assert.equal(agg[0].count, 2);
          await Item.updateOne({ sku: "G1" }, { $inc: { price: 25 } });
          const g1 = await Item.findOne({ sku: "G1" }).lean();
          assert.equal(g1.price, 75);
          await Item.deleteOne({ sku: "B2" });
          assert.equal(await Item.countDocuments({}), 2);
        } finally {
          await conn.close();
          await db.stop();
        }
      `;
      await execFileAsync("node", ["--input-type=module", "-e", mongooseScript], {
        cwd: projDir,
        env: noBloodEnv,
        encoding: "utf8",
      });
    }
  } finally {
    if (httpCtx && httpCtx.server) {
      await new Promise((resolve) => httpCtx.server.close(resolve));
    }
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("downloadBinary rejects disallowed redirects cleanly as Promise rejections (no uncaughtException)", async () => {
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-redir-test-"));
  const destPath = path.join(workRoot, "bloodb-linux-x64");
  const server = http.createServer((req, res) => {
    if (req.url && req.url.startsWith("/evil-http/")) {
      res.writeHead(302, { Location: "http://example.com/SHA256SUMS.txt" });
      res.end();
      return;
    }
    if (req.url && req.url.startsWith("/evil-scheme/")) {
      res.writeHead(302, { Location: "file:///etc/passwd" });
      res.end();
      return;
    }
    if (req.url && req.url.startsWith("/bad-location/")) {
      res.writeHead(302, { Location: "http://[invalid-host/" });
      res.end();
      return;
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  try {
    await assert.rejects(
      () => downloadBinary({ baseUrl: `http://127.0.0.1:${port}/evil-http`, destPath }),
      /Refusing insecure HTTP download/
    );
    await assert.rejects(
      () => downloadBinary({ baseUrl: `http://127.0.0.1:${port}/evil-scheme`, destPath }),
      /Unsupported download URL scheme/
    );
    await assert.rejects(
      () => downloadBinary({ baseUrl: `http://127.0.0.1:${port}/bad-location`, destPath }),
      /Invalid/
    );
    await assert.rejects(
      () => downloadBinary({ baseUrl: "http://127.0.0.1.attacker.test/rel", destPath }),
      /Refusing insecure HTTP download/
    );
  } finally {
    await new Promise((resolve) => server.close(resolve));
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("bin/bloodb.cjs forwards SIGTERM termination status instead of exiting 0", async () => {
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-bin-sig-"));
  try {
    const fakeBin = path.join(workRoot, "fake-bloodb");
    fs.writeFileSync(
      fakeBin,
      `#!/usr/bin/env node\nprocess.stdout.write("READY\\n");\nsetInterval(() => {}, 1000);\n`,
      { mode: 0o755 }
    );
    const child = spawn(process.execPath, [path.join(NPM_DIR, "bin", "bloodb.cjs"), "--version"], {
      env: { ...process.env, BLOODB_BIN: fakeBin },
      stdio: ["ignore", "pipe", "pipe"],
    });
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("Timed out waiting for fake bin READY")), 5000);
      child.stdout.on("data", (chunk) => {
        if (chunk.toString("utf8").includes("READY")) {
          clearTimeout(timer);
          resolve();
        }
      });
      child.on("error", reject);
    });
    child.kill("SIGTERM");
    const result = await new Promise((resolve) => {
      child.on("exit", (code, signal) => resolve({ code, signal }));
    });
    assert.equal(result.signal, "SIGTERM");
    assert.equal(result.code, null);
  } finally {
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("binary.cjs rejects path traversal in version and platform", async () => {
  assert.throws(() => getVendorPath("../evil"), /Invalid bloodb platform/i);
  assert.throws(() => getVendorPath("linux/x64"), /Invalid bloodb platform/i);
  assert.throws(() => getCachePath("linux-x64", "../0.3.0"), /Invalid bloodb version/i);
  assert.throws(() => getCachePath("../x", "0.3.0"), /Invalid bloodb platform/i);
  await assert.rejects(
    () => downloadBinary({ version: "0.3.0/../../tmp", platform: "linux-x64" }),
    /Invalid bloodb version/i
  );
  await assert.rejects(
    () => downloadBinary({ version: "0.3.0", platform: "../../tmp" }),
    /Invalid bloodb platform/i
  );
});

test("downloadBinary rejects >64 MiB gzip bombs & non-regular tarball entries without leaking temp dirs", async () => {
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-bomb-test-"));
  const beforeDlDirs = new Set(
    fs.readdirSync(os.tmpdir()).filter((name) => name.startsWith("bloodb-dl-"))
  );
  const tarBombName = `bloodb-v${PKG_VERSION}-linux-x64.tar.gz`;
  const payloadDir = path.join(workRoot, "payload");
  fs.mkdirSync(payloadDir, { recursive: true });
  const bigBin = path.join(payloadDir, "bloodb");
  const fd = fs.openSync(bigBin, "w");
  fs.ftruncateSync(fd, 65 * 1024 * 1024);
  fs.closeSync(fd);
  fs.chmodSync(bigBin, 0o755);
  const bombTgz = path.join(workRoot, tarBombName);
  spawnSync("tar", ["-czf", bombTgz, "-C", payloadDir, "bloodb"], { stdio: "pipe" });
  const bombSha = crypto.createHash("sha256").update(fs.readFileSync(bombTgz)).digest("hex");

  const dirPayload = path.join(workRoot, "dir-payload");
  fs.mkdirSync(path.join(dirPayload, "bloodb"), { recursive: true });
  fs.chmodSync(path.join(dirPayload, "bloodb"), 0o500);
  const dirTgz = path.join(workRoot, "dir-" + tarBombName);
  spawnSync("tar", ["-czf", dirTgz, "-C", dirPayload, "bloodb"], { stdio: "pipe" });
  const dirSha = crypto.createHash("sha256").update(fs.readFileSync(dirTgz)).digest("hex");
  fs.chmodSync(path.join(dirPayload, "bloodb"), 0o700);

  const server = http.createServer((req, res) => {
    if (req.url === `/bomb/SHA256SUMS.txt`) {
      res.writeHead(200);
      res.end(`${bombSha}  ${tarBombName}\n`);
      return;
    }
    if (req.url === `/bomb/${tarBombName}`) {
      res.writeHead(200);
      res.end(fs.readFileSync(bombTgz));
      return;
    }
    if (req.url === `/dir/SHA256SUMS.txt`) {
      res.writeHead(200);
      res.end(`${dirSha}  ${tarBombName}\n`);
      return;
    }
    if (req.url === `/dir/${tarBombName}`) {
      res.writeHead(200);
      res.end(fs.readFileSync(dirTgz));
      return;
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  try {
    await assert.rejects(
      () =>
        downloadBinary({
          baseUrl: `http://127.0.0.1:${port}/bomb`,
          destPath: path.join(workRoot, "out1", "bloodb"),
        }),
      /exceeds maximum uncompressed size/i
    );
    await assert.rejects(
      () =>
        downloadBinary({
          baseUrl: `http://127.0.0.1:${port}/dir`,
          destPath: path.join(workRoot, "out2", "bloodb"),
        }),
      /not a regular file/i
    );
    const afterDlDirs = fs.readdirSync(os.tmpdir()).filter((name) => name.startsWith("bloodb-dl-"));
    const leaked = afterDlDirs.filter((d) => !beforeDlDirs.has(d));
    assert.deepEqual(leaked, [], `Leaked temp dirs in os.tmpdir(): ${leaked.join(", ")}`);
  } finally {
    await new Promise((resolve) => server.close(resolve));
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("null/empty binaryPath is rejected and index.d.ts declares private constructor + default export", async () => {
  assert.throws(() => resolveBinary(null), /binaryPath must be a non-empty string/);
  assert.throws(() => resolveBinary(""), /binaryPath must be a non-empty string/);
  await assert.rejects(() => ensureBinary(null), /binaryPath must be a non-empty string/);
  await assert.rejects(() => ensureBinary(""), /binaryPath must be a non-empty string/);
  await assert.rejects(() => start({ binaryPath: null }), /binaryPath must be a non-empty string/);
  await assert.rejects(() => BloodbMemoryServer.create({ binaryPath: null }), /binaryPath must be a non-empty string/);
  await assert.rejects(() => start({ binaryPath: "   " }), /binaryPath must be a non-empty string/);

  const dts = fs.readFileSync(path.join(NPM_DIR, "lib", "index.d.ts"), "utf8");
  assert.match(dts, /private constructor\(\);/);
  assert.match(dts, /export default _default;/);
});

