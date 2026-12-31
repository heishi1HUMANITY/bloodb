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
import zlib from "node:zlib";

const execFileAsync = promisify(execFile);

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const NPM_DIR = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(NPM_DIR, "..");
const PKG_META = JSON.parse(fs.readFileSync(path.join(NPM_DIR, "package.json"), "utf8"));
const PKG_NAME = PKG_META.name;
const PKG_VERSION = PKG_META.version;
const RELEASE_SCRIPT = path.join(REPO_ROOT, "scripts", "package_release.py");
const CGI_BINARY = path.join(REPO_ROOT, "dist", "bloodb.cgi");
const MONGOOSE_ENTRY = path.join(REPO_ROOT, "scripts", "mongo_compat", "node_modules", "mongoose", "index.js");

const require = createRequire(import.meta.url);
const { start, BloodbMemoryServer, downloadBinary } = require("../lib/index.cjs");
const {
  SUPPORTED_PLATFORMS,
  MIN_LINUX_GLIBC,
  parseGlibcVersion,
  isGlibcAtLeast,
  detectLinuxLibc,
  extractBloodbFromTarGz,
  getPlatform,
  getVendorPath,
  getCachePath,
  resolveBinary,
  ensureBinary,
  parseSha256Sums,
} = require("../lib/binary.cjs");

const HOST_PLATFORM = getPlatform();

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

function startReleaseHttpServer(releaseDir, platform = HOST_PLATFORM) {
  const defaultTarballName = `bloodb-v${PKG_VERSION}-${platform}.tar.gz`;
  const sumsText = fs.readFileSync(path.join(releaseDir, "SHA256SUMS.txt"), "utf8");
  const tarballs = new Map();
  for (const name of fs.readdirSync(releaseDir)) {
    if (name.startsWith(`bloodb-v${PKG_VERSION}-`) && name.endsWith(".tar.gz")) {
      tarballs.set(name, fs.readFileSync(path.join(releaseDir, name)));
    }
  }
  assert.ok(tarballs.has(defaultTarballName), `Missing ${defaultTarballName} in ${releaseDir}`);

  const server = http.createServer((req, res) => {
    const urlPath = (req.url || "").split("?")[0];
    if (urlPath === `/redirect/SHA256SUMS.txt`) {
      res.writeHead(302, { Location: `/files/SHA256SUMS.txt` });
      res.end();
      return;
    }
    if (urlPath.startsWith("/redirect/")) {
      const name = urlPath.slice("/redirect/".length);
      if (tarballs.has(name)) {
        res.writeHead(302, { Location: `/files/${name}` });
        res.end();
        return;
      }
    }
    if (urlPath.startsWith("/files/")) {
      const name = urlPath.slice("/files/".length);
      if (name === "SHA256SUMS.txt") {
        res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
        res.end(sumsText);
        return;
      }
      const bytes = tarballs.get(name);
      if (bytes) {
        res.writeHead(200, {
          "Content-Type": "application/gzip",
          "Content-Length": String(bytes.length),
        });
        res.end(bytes);
        return;
      }
    }
    if (urlPath.startsWith("/tampered/")) {
      const name = urlPath.slice("/tampered/".length);
      if (name === "SHA256SUMS.txt") {
        const badHex = "0".repeat(64);
        const body = Array.from(tarballs.keys())
          .map((tbName) => `${badHex}  ${tbName}\n`)
          .join("");
        res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
        res.end(body);
        return;
      }
      const bytes = tarballs.get(name);
      if (bytes) {
        res.writeHead(200, {
          "Content-Type": "application/gzip",
          "Content-Length": String(bytes.length),
        });
        res.end(bytes);
        return;
      }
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
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-npm-e2e-"));
  const envReleaseDir = process.env.BLOODB_TEST_RELEASE_DIR
    ? path.resolve(REPO_ROOT, process.env.BLOODB_TEST_RELEASE_DIR)
    : null;
  if (!envReleaseDir) {
    assert.ok(fs.existsSync(CGI_BINARY), `Missing portable binary ${CGI_BINARY}; run blood run scripts/build.blood first`);
  }
  const releaseDir = envReleaseDir || path.join(workRoot, "release");
  const packDir = path.join(workRoot, "pack");
  const projDir = path.join(workRoot, "consumer-proj");
  const fakeHome = path.join(workRoot, "home");
  fs.mkdirSync(packDir, { recursive: true });
  fs.mkdirSync(projDir, { recursive: true });
  fs.mkdirSync(fakeHome, { recursive: true });

  let httpCtx = null;
  try {
    const expectedTarball = path.join(releaseDir, `bloodb-v${PKG_VERSION}-${HOST_PLATFORM}.tar.gz`);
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
          HOST_PLATFORM,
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
    httpCtx = await startReleaseHttpServer(releaseDir, HOST_PLATFORM);
    const baseUrl = `http://127.0.0.1:${httpCtx.port}`;

    // 3. Tampered SHA-256 download must fail closed and leave no binary behind
    const tamperedDest = path.join(workRoot, "tampered-dest", `bloodb-${HOST_PLATFORM}`);
    await assert.rejects(
      () =>
        downloadBinary({
          baseUrl: `${baseUrl}/tampered`,
          destPath: tamperedDest,
        }),
      /SHA-256 verification failed/
    );
    assert.equal(fs.existsSync(tamperedDest), false);

    // 4. Verify npm publish --dry-run has no pkg fix warnings, then pack npm/ and install into clean project with NO Blood toolchain on PATH
    const npmCmdEnv = {};
    for (const [k, v] of Object.entries(process.env)) {
      if (!/^npm_config_/i.test(k) && k !== "NODE_AUTH_TOKEN") {
        npmCmdEnv[k] = v;
      }
    }
    Object.assign(npmCmdEnv, {
      HOME: fakeHome,
      npm_config_cache: path.join(workRoot, "npm-cache"),
      npm_config_userconfig: "/dev/null",
      npm_config_offline: "true",
      npm_config_loglevel: "notice",
      npm_config_json: "false",
      npm_config_update_notifier: "false",
    });

    const { stdout: dryRunStdout, stderr: dryRunStderr } = await execFileAsync(
      "npm",
      ["publish", "--dry-run", "--offline", "--loglevel=notice", "--no-json"],
      {
        cwd: NPM_DIR,
        env: npmCmdEnv,
        encoding: "utf8",
      }
    );
    const dryRunCombined = `${dryRunStdout}\n${dryRunStderr}`;
    assert.ok(dryRunCombined.includes('"mode": "dry-run"'), `Expected prepublishOnly dry-run gate output:\n${dryRunCombined}`);
    assert.ok(dryRunCombined.includes(`${PKG_NAME}@${PKG_VERSION}`), `Missing ${PKG_NAME}@${PKG_VERSION} in dry-run output`);
    assert.ok(dryRunCombined.includes("bin/bloodb.cjs"), "Missing bin/bloodb.cjs in dry-run tarball contents");
    assert.equal(/auto-corrected|npm pkg fix/i.test(dryRunCombined), false, `Unexpected npm pkg fix warning:\n${dryRunCombined}`);

    const { stdout: packStdout } = await execFileAsync(
      "npm",
      ["pack", "--pack-destination", packDir, "--no-json"],
      {
        cwd: NPM_DIR,
        env: npmCmdEnv,
        encoding: "utf8",
      }
    );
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
    const installedVendorBin = path.join(projDir, "node_modules", ...PKG_NAME.split("/"), "vendor", `bloodb-${HOST_PLATFORM}`);
    assert.ok(fs.existsSync(installedVendorBin), `Expected postinstall to download vendor/bloodb-${HOST_PLATFORM}`);

    // 5. Verify npx bloodb --version outputs bloodb <PKG_VERSION>
    const { stdout: verStdout } = await execFileAsync("npx", ["--no-install", "bloodb", "--version"], {
      cwd: projDir,
      env: noBloodEnv,
      encoding: "utf8",
    });
    assert.equal(verStdout.trim(), `bloodb ${PKG_VERSION}`);

    // 6a. Verify ESM + CJS imports + parallel ephemeral instances + raw HTTP & Wire OP_MSG
    const installedEsmCheck = `
      import assert from "node:assert/strict";
      import { start, BloodbMemoryServer } from "${PKG_NAME}";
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
      const { start, BloodbMemoryServer } = require("${PKG_NAME}");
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
        import { start } from "${PKG_NAME}";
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
    } else if (process.env.CI === "true" || process.env.BLOODB_REQUIRE_MONGOOSE === "1") {
      throw new Error(
        `Mongoose integration test cannot be silently skipped in CI (missing ${MONGOOSE_ENTRY}). Install locked compat deps via: MONGOMS_DISABLE_POSTINSTALL=1 npm --prefix scripts/mongo_compat ci --no-audit --no-fund --ignore-scripts`
      );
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
  const destPath = path.join(workRoot, `bloodb-${HOST_PLATFORM}`);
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
  const tarBombName = `bloodb-v${PKG_VERSION}-${HOST_PLATFORM}.tar.gz`;
  const payloadDir = path.join(workRoot, "payload");
  fs.mkdirSync(payloadDir, { recursive: true });
  const bigBin = path.join(payloadDir, "bloodb");
  const fd = fs.openSync(bigBin, "w");
  try {
    // Write real non-zero bytes so macOS APFS / bsdtar does not convert a sparse hole into a PAX GNU.sparse.* entry.
    const oneMiB = Buffer.alloc(1024 * 1024, 0x41);
    for (let i = 0; i < 65; i++) {
      fs.writeSync(fd, oneMiB);
    }
  } finally {
    fs.closeSync(fd);
  }
  fs.chmodSync(bigBin, 0o755);
  const bombTgz = path.join(workRoot, tarBombName);
  const bombTarRes = spawnSync("tar", ["-czf", bombTgz, "-C", payloadDir, "bloodb"], { encoding: "utf8" });
  assert.equal(bombTarRes.status, 0, `tar bomb build failed: ${bombTarRes.stderr || ""}`);
  const bombSha = crypto.createHash("sha256").update(fs.readFileSync(bombTgz)).digest("hex");

  const dirPayload = path.join(workRoot, "dir-payload");
  fs.mkdirSync(path.join(dirPayload, "bloodb"), { recursive: true });
  fs.chmodSync(path.join(dirPayload, "bloodb"), 0o500);
  const dirTgz = path.join(workRoot, "dir-" + tarBombName);
  const dirTarRes = spawnSync("tar", ["-czf", dirTgz, "-C", dirPayload, "bloodb"], { encoding: "utf8" });
  assert.equal(dirTarRes.status, 0, `tar dir build failed: ${dirTarRes.stderr || ""}`);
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

const INDEX_CJS_PATH = path.join(NPM_DIR, "lib", "index.cjs");
const NATIVE_BINARY = process.env.BLOODB_TEST_BIN
  ? path.resolve(process.env.BLOODB_TEST_BIN)
  : path.join(REPO_ROOT, "dist", "bloodb");

function spawnIsolatedParent(scriptCode, envExtra = {}) {
  const child = spawn(process.execPath, ["--input-type=module", "-e", scriptCode], {
    cwd: REPO_ROOT,
    detached: true,
    stdio: ["ignore", "pipe", "pipe"],
    env: { ...process.env, ...envExtra },
  });
  let stderr = "";
  child.stderr.on("data", (chunk) => {
    stderr += chunk.toString("utf8");
  });
  return {
    child,
    getStderr: () => stderr,
  };
}

function waitForJsonLine(child, getStderr, timeoutMs = 10000) {
  return new Promise((resolve, reject) => {
    let buf = "";
    let settled = false;
    const cleanup = () => {
      clearTimeout(timer);
      child.stdout.off("data", onData);
      child.off("exit", onExit);
      child.off("error", onError);
    };
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        cleanup();
        reject(new Error(`Timed out waiting for JSON line from parent\nstderr: ${getStderr()}`));
      }
    }, timeoutMs);
    const onData = (chunk) => {
      if (settled) return;
      buf += chunk.toString("utf8");
      const nl = buf.indexOf("\n");
      if (nl !== -1) {
        const line = buf.slice(0, nl).trim();
        settled = true;
        cleanup();
        try {
          resolve(JSON.parse(line));
        } catch (err) {
          reject(new Error(`Invalid JSON line '${line}': ${err.message}\nstderr: ${getStderr()}`));
        }
      }
    };
    const onExit = (code, signal) => {
      if (!settled) {
        settled = true;
        cleanup();
        reject(new Error(`Parent exited early (code=${code}, signal=${signal})\nstderr: ${getStderr()}`));
      }
    };
    const onError = (err) => {
      if (!settled) {
        settled = true;
        cleanup();
        reject(err);
      }
    };
    child.stdout.on("data", onData);
    child.on("exit", onExit);
    child.on("error", onError);
  });
}

function waitForChildExit(child, timeoutMs = 5000) {
  const startedAt = Date.now();
  return new Promise((resolve, reject) => {
    if (child.exitCode !== null || child.signalCode !== null) {
      resolve({
        code: child.exitCode,
        signal: child.signalCode,
        elapsedMs: Date.now() - startedAt,
      });
      return;
    }
    const timer = setTimeout(() => {
      reject(new Error(`Timed out waiting for parent exit after ${timeoutMs}ms`));
    }, timeoutMs);
    child.once("exit", (code, signal) => {
      clearTimeout(timer);
      resolve({ code, signal, elapsedMs: Date.now() - startedAt });
    });
  });
}

function assertPidDead(pid) {
  assert.throws(
    () => process.kill(pid, 0),
    (err) => err && err.code === "ESRCH",
    `Expected PID ${pid} to be dead (ESRCH)`
  );
}

async function waitForPidDead(pid, timeoutMs = 1500) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      process.kill(pid, 0);
    } catch (err) {
      if (err && err.code === "ESRCH") {
        return;
      }
      throw err;
    }
    await new Promise((r) => setTimeout(r, 15));
  }
  assertPidDead(pid);
}

function assertPortUnreachable(host, port) {
  return new Promise((resolve, reject) => {
    const sock = net.createConnection({ host, port });
    sock.setTimeout(1000);
    sock.on("connect", () => {
      sock.destroy();
      reject(new Error(`Expected ${host}:${port} to be unreachable, but connection succeeded`));
    });
    sock.on("timeout", () => {
      sock.destroy();
      reject(new Error(`Timed out connecting to ${host}:${port}`));
    });
    sock.on("error", () => {
      sock.destroy();
      resolve();
    });
  });
}

async function waitForCondition(fn, timeoutMs = 5000, desc = "condition") {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const val = fn();
    if (val) return val;
    await new Promise((r) => setTimeout(r, 15));
  }
  throw new Error(`Timed out waiting for ${desc}`);
}

function cleanupChildForce(child, bloodbPid) {
  if (child && child.exitCode === null && child.signalCode === null) {
    try {
      process.kill(child.pid, "SIGKILL");
    } catch {
      // ignore
    }
  }
  if (bloodbPid) {
    try {
      process.kill(bloodbPid, "SIGKILL");
    } catch {
      // ignore
    }
  }
}

test("Test A: SIGTERM on parent PID in disk mode kills bloodb, closes ports, deletes auto dataDir, and exits with SIGTERM", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-sig-a-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });
  let parent;
  let bloodbPid;
  try {
    const script = `
      import { createRequire } from "node:module";
      const req = createRequire(import.meta.url);
      const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
      const db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
      console.log(JSON.stringify({
        bloodbPid: db.pid,
        host: db.host,
        httpPort: db.httpPort,
        mongoPort: db.mongoPort,
        dataDir: db.dataDir,
      }));
      setInterval(() => {}, 1000);
    `;
    const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
    parent = proc.child;
    const info = await waitForJsonLine(parent, proc.getStderr);
    bloodbPid = info.bloodbPid;
    assert.ok(fs.existsSync(info.dataDir), "Expected auto dataDir to exist before SIGTERM");

    process.kill(parent.pid, "SIGTERM");
    const res = await waitForChildExit(parent, 2000);
    assert.equal(res.code, null);
    assert.equal(res.signal, "SIGTERM");
    assert.ok(res.elapsedMs < 2000, `Expected exit <2s, took ${res.elapsedMs}ms`);
    assert.equal(proc.getStderr().trim(), "");

    assertPidDead(bloodbPid);
    await assertPortUnreachable(info.host, info.httpPort);
    await assertPortUnreachable(info.host, info.mongoPort);
    assert.equal(fs.existsSync(info.dataDir), false, "Auto-created dataDir must be deleted");
  } finally {
    cleanupChildForce(parent, bloodbPid);
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("Test B: SIGINT on parent PID in in-memory mode kills bloodb, closes ports, and exits with SIGINT", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  let parent;
  let bloodbPid;
  try {
    const script = `
      import { createRequire } from "node:module";
      const req = createRequire(import.meta.url);
      const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
      const db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: true });
      console.log(JSON.stringify({
        bloodbPid: db.pid,
        host: db.host,
        httpPort: db.httpPort,
        mongoPort: db.mongoPort,
      }));
      setInterval(() => {}, 1000);
    `;
    const proc = spawnIsolatedParent(script);
    parent = proc.child;
    const info = await waitForJsonLine(parent, proc.getStderr);
    bloodbPid = info.bloodbPid;

    process.kill(parent.pid, "SIGINT");
    const res = await waitForChildExit(parent, 2000);
    assert.equal(res.code, null);
    assert.equal(res.signal, "SIGINT");
    assert.equal(proc.getStderr().trim(), "");

    assertPidDead(bloodbPid);
    await assertPortUnreachable(info.host, info.httpPort);
    await assertPortUnreachable(info.host, info.mongoPort);
  } finally {
    cleanupChildForce(parent, bloodbPid);
  }
});

test("Test C: Pre-ready child is killed and auto temp dir is deleted when parent receives SIGTERM during startup", async () => {
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-sig-c-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });

  try {
    for (const ignoreSigterm of [false, true]) {
      const pidFile = path.join(workRoot, `fake-${ignoreSigterm ? "stubborn" : "normal"}.pid`);
      const fakeBin = path.join(workRoot, `fake-slow-${ignoreSigterm ? "stubborn" : "normal"}`);
      fs.writeFileSync(
        fakeBin,
        [
          "#!/usr/bin/env node",
          `const fs = require("node:fs");`,
          ignoreSigterm ? `process.on("SIGTERM", () => {});` : "",
          `fs.writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));`,
          `setInterval(() => {}, 30000);`,
        ].join("\n"),
        { mode: 0o755 }
      );

      let parent;
      let fakePid;
      try {
        const script = `
          import { createRequire } from "node:module";
          const req = createRequire(import.meta.url);
          const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
          await start({ binaryPath: ${JSON.stringify(fakeBin)}, inMemory: false, startupTimeoutMs: 30000 });
        `;
        const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
        parent = proc.child;

        fakePid = await waitForCondition(() => {
          if (!fs.existsSync(pidFile)) return null;
          const txt = fs.readFileSync(pidFile, "utf8").trim();
          return txt ? Number(txt) : null;
        }, 5000, "fake child PID file");

        const createdDirs = await waitForCondition(() => {
          const dirs = fs.readdirSync(parentTmp).filter((n) => n.startsWith("bloodb-"));
          return dirs.length > 0 ? dirs : null;
        }, 2000, "auto temp dir creation");
        assert.equal(createdDirs.length, 1);

        process.kill(parent.pid, "SIGTERM");
        const res = await waitForChildExit(parent, 3000);
        assert.equal(res.code, null);
        assert.equal(res.signal, "SIGTERM");
        assert.equal(proc.getStderr().trim(), "", `Unexpected stderr (e.g. UnhandledPromiseRejection): ${proc.getStderr()}`);

        assertPidDead(fakePid);
        const leftover = fs.readdirSync(parentTmp).filter((n) => n.startsWith("bloodb-"));
        assert.deepEqual(leftover, [], `Expected auto bloodb-* temp dir to be deleted, found ${leftover.join(", ")}`);
      } finally {
        cleanupChildForce(parent, fakePid);
      }
    }
  } finally {
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("Test D: Preserves existing app SIGTERM handlers (on, once, no-stop exit) and leaks zero listeners after stop()", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-sig-d-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });

  try {
    // Subcase D1: process.on("SIGTERM", async () => { await db.stop(); process.exit(42); })
    {
      let parent;
      let bloodbPid;
      try {
        const script = `
          import { createRequire } from "node:module";
          const req = createRequire(import.meta.url);
          const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
          let db;
          process.on("SIGTERM", async () => {
            await db.stop();
            process.exit(42);
          });
          db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
          console.log(JSON.stringify({ bloodbPid: db.pid, dataDir: db.dataDir }));
          setInterval(() => {}, 1000);
        `;
        const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
        parent = proc.child;
        const info = await waitForJsonLine(parent, proc.getStderr);
        bloodbPid = info.bloodbPid;

        process.kill(parent.pid, "SIGTERM");
        const res = await waitForChildExit(parent, 3000);
        assert.equal(res.code, 42);
        assert.equal(res.signal, null);
        assertPidDead(bloodbPid);
        assert.equal(fs.existsSync(info.dataDir), false);
      } finally {
        cleanupChildForce(parent, bloodbPid);
      }
    }

    // Subcase D2: process.once("SIGTERM", async () => { await delay(50); await db.stop(); process.exit(43); })
    {
      let parent;
      let bloodbPid;
      try {
        const script = `
          import { createRequire } from "node:module";
          const req = createRequire(import.meta.url);
          const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
          let db;
          process.once("SIGTERM", async () => {
            await new Promise((r) => setTimeout(r, 50));
            await db.stop();
            process.exit(43);
          });
          db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
          console.log(JSON.stringify({ bloodbPid: db.pid, dataDir: db.dataDir }));
          setInterval(() => {}, 1000);
        `;
        const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
        parent = proc.child;
        const info = await waitForJsonLine(parent, proc.getStderr);
        bloodbPid = info.bloodbPid;

        process.kill(parent.pid, "SIGTERM");
        const res = await waitForChildExit(parent, 3000);
        assert.equal(res.code, 43);
        assert.equal(res.signal, null);
        assertPidDead(bloodbPid);
        assert.equal(fs.existsSync(info.dataDir), false);
      } finally {
        cleanupChildForce(parent, bloodbPid);
      }
    }

    // Subcase D3: process.on("SIGTERM", () => { process.exit(44); }) without calling db.stop()
    {
      let parent;
      let bloodbPid;
      try {
        const script = `
          import { createRequire } from "node:module";
          const req = createRequire(import.meta.url);
          const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
          process.on("SIGTERM", () => {
            process.exit(44);
          });
          const db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
          console.log(JSON.stringify({ bloodbPid: db.pid, dataDir: db.dataDir }));
          setInterval(() => {}, 1000);
        `;
        const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
        parent = proc.child;
        const info = await waitForJsonLine(parent, proc.getStderr);
        bloodbPid = info.bloodbPid;

        process.kill(parent.pid, "SIGTERM");
        const res = await waitForChildExit(parent, 3000);
        assert.equal(res.code, 44);
        assert.equal(res.signal, null);
        await waitForPidDead(bloodbPid);
        assert.equal(fs.existsSync(info.dataDir), false, "onProcessExit must clean auto dataDir");
      } finally {
        cleanupChildForce(parent, bloodbPid);
      }
    }

    // Subcase D4: Zero leaked SIGINT / SIGTERM / SIGHUP / exit / newListener listeners after db.stop()
    {
      const { stdout } = await execFileAsync(
        process.execPath,
        [
          "--input-type=module",
          "-e",
          `
            import assert from "node:assert/strict";
            import { createRequire } from "node:module";
            const req = createRequire(import.meta.url);
            const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
            const baseNewListenerCount = process.listenerCount("newListener");
            const db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: true });
            const reg = globalThis[Symbol.for("bloodb.processRegistry.v1")];
            assert.equal(process.listenerCount("SIGINT"), 1);
            assert.equal(process.listenerCount("SIGTERM"), 1);
            assert.equal(process.listenerCount("newListener"), baseNewListenerCount + 1);
            assert.equal(process.listeners("newListener").includes(reg.onNewListener), true);
            await db.stop();
            assert.equal(process.listenerCount("SIGINT"), 0);
            assert.equal(process.listenerCount("SIGTERM"), 0);
            assert.equal(process.listenerCount("SIGHUP"), 0);
            assert.equal(process.listenerCount("exit"), 0);
            assert.equal(process.listenerCount("newListener"), baseNewListenerCount);
            assert.equal(process.listeners("newListener").includes(reg.onNewListener), false);
            console.log("OK");
          `,
        ],
        { cwd: REPO_ROOT, encoding: "utf8" }
      );
      assert.equal(stdout.trim(), "OK");
    }
  } finally {
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("Test E: User-provided dataDir and its persisted data survive parent SIGTERM", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-sig-e-"));
  const userDir = path.join(workRoot, "user-data");
  fs.mkdirSync(userDir, { recursive: true });
  let parent;
  let bloodbPid;
  try {
    const script = `
      import { createRequire } from "node:module";
      const req = createRequire(import.meta.url);
      const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
      const db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, dataDir: ${JSON.stringify(userDir)} });
      const res = await fetch(db.httpUrl + "/api", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "insertOne",
          collection: "items",
          document: { _id: "keep1", v: "intact" },
        }),
      }).then((r) => r.json());
      if (!res.ok) {
        throw new Error("insertOne failed: " + JSON.stringify(res));
      }
      console.log(JSON.stringify({ bloodbPid: db.pid, dataDir: db.dataDir }));
      setInterval(() => {}, 1000);
    `;
    const proc = spawnIsolatedParent(script);
    parent = proc.child;
    const info = await waitForJsonLine(parent, proc.getStderr);
    bloodbPid = info.bloodbPid;
    assert.equal(info.dataDir, userDir);

    process.kill(parent.pid, "SIGTERM");
    const res = await waitForChildExit(parent, 2000);
    assert.equal(res.code, null);
    assert.equal(res.signal, "SIGTERM");
    assert.equal(proc.getStderr().trim(), "");

    assertPidDead(bloodbPid);
    assert.equal(fs.existsSync(userDir), true, "User-provided dataDir must survive parent SIGTERM");

    // Verify persisted data inside userDir is intact
    const verifyDb = await start({ binaryPath: NATIVE_BINARY, dataDir: userDir });
    try {
      const findRes = await fetch(`${verifyDb.httpUrl}/api`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "find",
          collection: "items",
          filter: { _id: "keep1" },
        }),
      }).then((r) => r.json());
      assert.equal(findRes.ok, true);
      assert.equal(findRes.result.documents.length, 1);
      assert.equal(findRes.result.documents[0].v, "intact");
    } finally {
      await verifyDb.stop();
    }
  } finally {
    cleanupChildForce(parent, bloodbPid);
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

function listProcesses() {
  const res = spawnSync("ps", ["-e", "-ww", "-o", "pid=,ppid=,args="], { encoding: "utf8" });
  assert.equal(res.status, 0, `ps command failed (status=${res.status}): ${res.stderr || ""}`);
  const procs = [];
  for (const rawLine of res.stdout.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const m = line.match(/^(\d+)\s+(\d+)\s+(.*)$/);
    if (!m) continue;
    const pid = Number(m[1]);
    if (pid === process.pid) continue;
    procs.push({ pid, ppid: Number(m[2]), args: m[3] });
  }
  return procs;
}

function findPidsByCmdlineSubstring(substr) {
  return listProcesses()
    .filter((p) => p.args.includes(substr))
    .map((p) => p.pid);
}

function findDirectChildPid(parentPid) {
  const match = listProcesses().find((p) => p.ppid === parentPid);
  return match ? match.pid : null;
}

test("Finding 1: process.prependOnceListener('SIGTERM') registered AFTER start() preserves custom exit code", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-f1-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });
  let parent;
  let bloodbPid;
  try {
    const script = `
      import { createRequire } from "node:module";
      const req = createRequire(import.meta.url);
      const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
      const db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
      process.prependOnceListener("SIGTERM", async () => {
        await new Promise((r) => setTimeout(r, 60));
        await db.stop();
        process.exit(43);
      });
      // Yield once so queueMicrotask re-prepends bloodb's handler
      await new Promise((r) => setTimeout(r, 10));
      console.log(JSON.stringify({ bloodbPid: db.pid, dataDir: db.dataDir }));
      setInterval(() => {}, 1000);
    `;
    const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
    parent = proc.child;
    const info = await waitForJsonLine(parent, proc.getStderr);
    bloodbPid = info.bloodbPid;

    process.kill(parent.pid, "SIGTERM");
    const res = await waitForChildExit(parent, 3000);
    assert.equal(res.code, 43);
    assert.equal(res.signal, null);
    assert.equal(proc.getStderr().trim(), "");
    assertPidDead(bloodbPid);
    assert.equal(fs.existsSync(info.dataDir), false);
  } finally {
    cleanupChildForce(parent, bloodbPid);
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("Finding 2: Dual-loaded core.cjs shares one process registry and cleans both instances on SIGTERM", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-f2-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });
  const corePath = path.join(NPM_DIR, "lib", "core.cjs");
  let parent;
  let pid1;
  let pid2;
  try {
    const script = `
      import { createRequire } from "node:module";
      const req = createRequire(import.meta.url);
      const corePath = ${JSON.stringify(corePath)};
      const c1 = req(corePath);
      delete req.cache[corePath];
      const c2 = req(corePath);
      const [db1, db2] = await Promise.all([
        c1.start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false }),
        c2.start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false }),
      ]);
      console.log(JSON.stringify({
        pid1: db1.pid,
        dir1: db1.dataDir,
        pid2: db2.pid,
        dir2: db2.dataDir,
      }));
      setInterval(() => {}, 1000);
    `;
    const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
    parent = proc.child;
    const info = await waitForJsonLine(parent, proc.getStderr);
    pid1 = info.pid1;
    pid2 = info.pid2;
    assert.ok(fs.existsSync(info.dir1) && fs.existsSync(info.dir2));

    process.kill(parent.pid, "SIGTERM");
    const res = await waitForChildExit(parent, 2500);
    assert.equal(res.code, null);
    assert.equal(res.signal, "SIGTERM");
    assert.equal(proc.getStderr().trim(), "");

    assertPidDead(pid1);
    assertPidDead(pid2);
    assert.equal(fs.existsSync(info.dir1), false);
    assert.equal(fs.existsSync(info.dir2), false);
  } finally {
    cleanupChildForce(parent, pid1);
    cleanupChildForce(null, pid2);
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("Finding 3: 20 rapid-fire SIGTERM iterations across start() launch window leak 0 temp dirs and 0 orphan processes", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-f3-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });
  try {
    for (let i = 0; i < 20; i++) {
      let parent;
      try {
        const script = `
          import { createRequire } from "node:module";
          const req = createRequire(import.meta.url);
          const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
          process.stdout.write("LAUNCHING\\n");
          const db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
          setInterval(() => {}, 1000);
        `;
        const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
        parent = proc.child;
        await new Promise((resolve, reject) => {
          let buf = "";
          const timer = setTimeout(() => reject(new Error(`Iter ${i} timed out waiting for LAUNCHING`)), 3000);
          parent.stdout.on("data", (chunk) => {
            buf += chunk.toString("utf8");
            if (buf.includes("LAUNCHING")) {
              clearTimeout(timer);
              resolve();
            }
          });
          parent.once("exit", (code, signal) => {
            clearTimeout(timer);
            reject(new Error(`Iter ${i} exited early (${code}, ${signal}): ${proc.getStderr()}`));
          });
        });

        const delayMs = (i % 5) * 6;
        if (delayMs > 0) {
          await new Promise((r) => setTimeout(r, delayMs));
        }
        process.kill(parent.pid, "SIGTERM");
        const res = await waitForChildExit(parent, 3000);
        assert.equal(res.code, null, `Iter ${i} stderr: ${proc.getStderr()}`);
        assert.equal(res.signal, "SIGTERM");
        assert.equal(proc.getStderr().trim(), "", `Iter ${i} unexpected stderr: ${proc.getStderr()}`);
      } finally {
        cleanupChildForce(parent, null);
      }
    }

    const leakedDirs = fs.readdirSync(parentTmp).filter((n) => n.startsWith("bloodb-"));
    assert.deepEqual(leakedDirs, [], `Leaked temp dirs: ${leakedDirs.join(", ")}`);
    const leakedPids = findPidsByCmdlineSubstring(parentTmp);
    assert.deepEqual(leakedPids, [], `Leaked orphan bloodb PIDs: ${leakedPids.join(", ")}`);
  } finally {
    for (const pid of findPidsByCmdlineSubstring(parentTmp)) {
      cleanupChildForce(null, pid);
    }
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("Finding 4: startupTimeoutMs during active SIGTERM drain and second start() mid-drain leak 0 errors or temp dirs", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-f4-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });

  try {
    // Part 4a: short startupTimeoutMs (250ms) < SIGNAL_GRACE_MS (1000ms) on SIGTERM-ignoring fake child
    {
      const pidFile = path.join(workRoot, "f4a.pid");
      const fakeBin = path.join(workRoot, "f4a-fake");
      fs.writeFileSync(
        fakeBin,
        [
          "#!/usr/bin/env node",
          `const fs = require("node:fs");`,
          `process.on("SIGTERM", () => {});`,
          `fs.writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));`,
          `setInterval(() => {}, 30000);`,
        ].join("\n"),
        { mode: 0o755 }
      );
      let parent;
      let fakePid;
      try {
        const script = `
          import { createRequire } from "node:module";
          const req = createRequire(import.meta.url);
          const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
          await start({ binaryPath: ${JSON.stringify(fakeBin)}, inMemory: false, startupTimeoutMs: 250 });
        `;
        const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
        parent = proc.child;
        fakePid = await waitForCondition(() => {
          if (!fs.existsSync(pidFile)) return null;
          const t = fs.readFileSync(pidFile, "utf8").trim();
          return t ? Number(t) : null;
        }, 5000, "f4a fake PID");

        process.kill(parent.pid, "SIGTERM");
        const res = await waitForChildExit(parent, 3000);
        assert.equal(res.code, null);
        assert.equal(res.signal, "SIGTERM");
        assert.equal(proc.getStderr().trim(), "");
        assertPidDead(fakePid);
        assert.deepEqual(fs.readdirSync(parentTmp).filter((n) => n.startsWith("bloodb-")), []);
      } finally {
        cleanupChildForce(parent, fakePid);
      }
    }

    // Part 4b: second start() invoked during active SIGTERM drain leaks 0 temp dirs
    {
      const pidFile = path.join(workRoot, "f4b.pid");
      const fakeBin = path.join(workRoot, "f4b-fake");
      fs.writeFileSync(
        fakeBin,
        [
          "#!/usr/bin/env node",
          `const fs = require("node:fs");`,
          `process.on("SIGTERM", () => {});`,
          `fs.writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));`,
          `console.log(JSON.stringify({ ready: true, host: "127.0.0.1", httpPort: 0, mongoPort: 0, httpUrl: "http://127.0.0.1:0", mongoUri: "mongodb://127.0.0.1:0", storageMode: "disk" }));`,
          `setInterval(() => {}, 30000);`,
        ].join("\n"),
        { mode: 0o755 }
      );
      let parent;
      let fakePid;
      try {
        const script = `
          import { createRequire } from "node:module";
          const req = createRequire(import.meta.url);
          const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
          const db1 = await start({ binaryPath: ${JSON.stringify(fakeBin)}, inMemory: false });
          setTimeout(() => {
            void start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
          }, 150);
          console.log(JSON.stringify({ fakePid: db1.pid }));
          setInterval(() => {}, 1000);
        `;
        const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
        parent = proc.child;
        const info = await waitForJsonLine(parent, proc.getStderr);
        fakePid = info.fakePid;

        process.kill(parent.pid, "SIGTERM");
        const res = await waitForChildExit(parent, 3000);
        assert.equal(res.code, null);
        assert.equal(res.signal, "SIGTERM");
        assert.equal(proc.getStderr().trim(), "");
        assertPidDead(fakePid);
        assert.deepEqual(fs.readdirSync(parentTmp).filter((n) => n.startsWith("bloodb-")), []);
        assert.deepEqual(findPidsByCmdlineSubstring(parentTmp), []);
      } finally {
        cleanupChildForce(parent, fakePid);
      }
    }
  } finally {
    for (const pid of findPidsByCmdlineSubstring(parentTmp)) {
      cleanupChildForce(null, pid);
    }
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("Finding 5: External SIGKILL of bloodb child followed by parent process.exit(0) cleans autoTempDir", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-f5-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });
  let parent;
  let bloodbPid;
  try {
    const script = `
      import { createRequire } from "node:module";
      const req = createRequire(import.meta.url);
      const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
      const db = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
      console.log(JSON.stringify({ bloodbPid: db.pid, dataDir: db.dataDir }));
      const timer = setInterval(() => {
        try {
          process.kill(db.pid, 0);
        } catch {
          clearInterval(timer);
          setTimeout(() => process.exit(0), 50);
        }
      }, 20);
    `;
    const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
    parent = proc.child;
    const info = await waitForJsonLine(parent, proc.getStderr);
    bloodbPid = info.bloodbPid;
    assert.ok(fs.existsSync(info.dataDir));

    process.kill(bloodbPid, "SIGKILL");
    const res = await waitForChildExit(parent, 3000);
    assert.equal(res.code, 0);
    assert.equal(res.signal, null);
    assert.equal(proc.getStderr().trim(), "");
    assertPidDead(bloodbPid);
    assert.equal(fs.existsSync(info.dataDir), false, "autoTempDir must be deleted after external child SIGKILL");
  } finally {
    cleanupChildForce(parent, bloodbPid);
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("Finding 6: bin/bloodb.cjs forwards SIGHUP to real dist/bloodb and preserves SIGHUP exit status", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  let cliChild;
  let bloodbPid;
  try {
    cliChild = spawn(
      process.execPath,
      [path.join(NPM_DIR, "bin", "bloodb.cjs"), "serve", "--in-memory", "--port", "0", "--mongo-port", "0", "--ready-json"],
      {
        cwd: REPO_ROOT,
        detached: true,
        stdio: ["ignore", "pipe", "pipe"],
        env: { ...process.env, BLOODB_BIN: NATIVE_BINARY },
      }
    );
    let stderr = "";
    cliChild.stderr.on("data", (c) => {
      stderr += c.toString("utf8");
    });

    const ready = await waitForJsonLine(cliChild, () => stderr);
    assert.equal(ready.ready, true);
    bloodbPid = await waitForCondition(() => findDirectChildPid(cliChild.pid), 2000, "child bloodb PID");

    process.kill(cliChild.pid, "SIGHUP");
    const res = await waitForChildExit(cliChild, 3000);
    assert.equal(res.code, null);
    assert.equal(res.signal, "SIGHUP");
    await waitForPidDead(bloodbPid);
  } finally {
    cleanupChildForce(cliChild, bloodbPid);
  }
});

test("Finding 7: db.stop(200) does not hang when a grandchild inherits stdio and still cleans autoTempDir", async () => {
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-f7-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });
  const grandchildPidFile = path.join(workRoot, "grandchild.pid");
  const wrapperBin = path.join(workRoot, "wrapper-bin");
  fs.writeFileSync(
    wrapperBin,
    [
      "#!/usr/bin/env node",
      `const { spawn } = require("node:child_process");`,
      `const fs = require("node:fs");`,
      `process.on("SIGTERM", () => {});`,
      `const gc = spawn(process.execPath, ["-e", ${JSON.stringify(
        `require("node:fs").writeFileSync(${JSON.stringify(grandchildPidFile)}, String(process.pid)); setTimeout(() => process.exit(0), 10000);`
      )}], { detached: true, stdio: "inherit" });`,
      `gc.unref();`,
      `console.log(JSON.stringify({ ready: true, host: "127.0.0.1", httpPort: 0, mongoPort: 0, httpUrl: "http://127.0.0.1:0", mongoUri: "mongodb://127.0.0.1:0", storageMode: "disk" }));`,
      `setInterval(() => {}, 30000);`,
    ].join("\n"),
    { mode: 0o755 }
  );

  let grandchildPid;
  let parent;
  try {
    const script = `
      import assert from "node:assert/strict";
      import { createRequire } from "node:module";
      const req = createRequire(import.meta.url);
      const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
      const db = await start({ binaryPath: ${JSON.stringify(wrapperBin)}, inMemory: false });
      console.log(JSON.stringify({ wrapperPid: db.pid }));
      const t0 = Date.now();
      await db.stop(200);
      const elapsedMs = Date.now() - t0;
      console.log(JSON.stringify({ stopped: true, elapsedMs }));
    `;
    const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
    parent = proc.child;

    const lines = [];
    await new Promise((resolve, reject) => {
      let buf = "";
      const timer = setTimeout(() => reject(new Error(`Timed out waiting for stop()\nstderr: ${proc.getStderr()}`)), 3000);
      parent.stdout.on("data", (c) => {
        buf += c.toString("utf8");
        let nl;
        while ((nl = buf.indexOf("\n")) !== -1) {
          const line = buf.slice(0, nl).trim();
          buf = buf.slice(nl + 1);
          if (line) lines.push(JSON.parse(line));
        }
        if (lines.length >= 2) {
          clearTimeout(timer);
          resolve();
        }
      });
      parent.once("exit", (code, signal) => {
        if (lines.length < 2) {
          clearTimeout(timer);
          reject(new Error(`Parent exited early (${code}, ${signal})\nstderr: ${proc.getStderr()}`));
        }
      });
    });

    grandchildPid = await waitForCondition(() => {
      if (!fs.existsSync(grandchildPidFile)) return null;
      const t = fs.readFileSync(grandchildPidFile, "utf8").trim();
      return t ? Number(t) : null;
    }, 2000, "grandchild PID");

    const stopInfo = lines[1];
    assert.equal(stopInfo.stopped, true);
    assert.ok(stopInfo.elapsedMs < 1000, `Expected db.stop(200) < 1000ms, took ${stopInfo.elapsedMs}ms`);
    const res = await waitForChildExit(parent, 2000);
    assert.equal(res.code, 0);
    assert.equal(proc.getStderr().trim(), "");
    assertPidDead(lines[0].wrapperPid);
    assert.deepEqual(fs.readdirSync(parentTmp).filter((n) => n.startsWith("bloodb-")), []);
  } finally {
    if (!grandchildPid && fs.existsSync(grandchildPidFile)) {
      const txt = fs.readFileSync(grandchildPidFile, "utf8").trim();
      if (txt) grandchildPid = Number(txt);
    }
    cleanupChildForce(parent, grandchildPid);
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

test("R2-1: 20 concurrent fast-failing start() calls all preserve stderr diagnostics", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const results = await Promise.allSettled(
    Array.from({ length: 20 }, () =>
      start({
        binaryPath: NATIVE_BINARY,
        inMemory: true,
        extraArgs: ["--bogus-flag-999"],
      })
    )
  );
  assert.equal(results.length, 20);
  for (let i = 0; i < results.length; i++) {
    assert.equal(results[i].status, "rejected", `Expected call ${i} to reject`);
    assert.match(results[i].reason.message, /unknown option/, `Call ${i} lost stderr: ${results[i].reason.message}`);
  }
});

test("R2-2: Starting db2 heals SIGTERM listener removed via process.removeAllListeners('SIGTERM') while db1 is running", async () => {
  assert.ok(fs.existsSync(NATIVE_BINARY), `Missing ${NATIVE_BINARY}`);
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-r2-2-"));
  const parentTmp = path.join(workRoot, "tmp");
  fs.mkdirSync(parentTmp, { recursive: true });
  let parent;
  let pid1;
  let pid2;
  try {
    const script = `
      import assert from "node:assert/strict";
      import { createRequire } from "node:module";
      const req = createRequire(import.meta.url);
      const { start } = req(${JSON.stringify(INDEX_CJS_PATH)});
      const db1 = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
      process.removeAllListeners("SIGTERM");
      assert.equal(process.listenerCount("SIGTERM"), 0);
      const db2 = await start({ binaryPath: ${JSON.stringify(NATIVE_BINARY)}, inMemory: false });
      assert.equal(process.listenerCount("SIGTERM"), 1);
      console.log(JSON.stringify({
        pid1: db1.pid,
        dir1: db1.dataDir,
        pid2: db2.pid,
        dir2: db2.dataDir,
      }));
      setInterval(() => {}, 1000);
    `;
    const proc = spawnIsolatedParent(script, { TMPDIR: parentTmp });
    parent = proc.child;
    const info = await waitForJsonLine(parent, proc.getStderr);
    pid1 = info.pid1;
    pid2 = info.pid2;
    assert.ok(fs.existsSync(info.dir1) && fs.existsSync(info.dir2));

    process.kill(parent.pid, "SIGTERM");
    const res = await waitForChildExit(parent, 2500);
    assert.equal(res.code, null);
    assert.equal(res.signal, "SIGTERM");
    assert.equal(proc.getStderr().trim(), "");

    assertPidDead(pid1);
    assertPidDead(pid2);
    assert.equal(fs.existsSync(info.dir1), false);
    assert.equal(fs.existsSync(info.dir2), false);
  } finally {
    cleanupChildForce(parent, pid1);
    cleanupChildForce(null, pid2);
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

function buildTarHeader({
  name,
  size = 0,
  typeflag = "0",
  mode = 0o755,
  prefix = "",
  linkname = "",
  corruptChecksum = false,
}) {
  const hdr = Buffer.alloc(512, 0);
  hdr.write(name, 0, Math.min(Buffer.byteLength(name), 100), "utf8");
  hdr.write(mode.toString(8).padStart(7, "0") + "\0", 100, 8, "ascii");
  hdr.write("0000000\0", 108, 8, "ascii");
  hdr.write("0000000\0", 116, 8, "ascii");
  hdr.write(size.toString(8).padStart(11, "0") + "\0", 124, 12, "ascii");
  hdr.write("00000000000\0", 136, 12, "ascii");
  hdr.fill(0x20, 148, 156);
  const tfByte = typeof typeflag === "number" ? typeflag : typeflag.charCodeAt(0);
  hdr[156] = tfByte;
  if (linkname) {
    hdr.write(linkname, 157, Math.min(Buffer.byteLength(linkname), 100), "utf8");
  }
  hdr.write("ustar\0", 257, 6, "ascii");
  hdr.write("00", 263, 2, "ascii");
  if (prefix) {
    hdr.write(prefix, 345, Math.min(Buffer.byteLength(prefix), 155), "utf8");
  }
  let sum = 0;
  for (let i = 0; i < 512; i++) {
    sum += hdr[i];
  }
  if (corruptChecksum) {
    sum = (sum + 1) & 0o777777;
  }
  hdr.write(sum.toString(8).padStart(6, "0") + "\0 ", 148, 8, "ascii");
  return hdr;
}

function buildTarRecord(opts, payload = Buffer.alloc(0)) {
  const size = opts.size !== undefined ? opts.size : payload.length;
  const hdr = buildTarHeader({ ...opts, size });
  if (payload.length === 0) {
    return hdr;
  }
  const padLen = (512 - (payload.length % 512)) % 512;
  return padLen > 0 ? Buffer.concat([hdr, payload, Buffer.alloc(padLen, 0)]) : Buffer.concat([hdr, payload]);
}

function buildPaxPayload(entries) {
  const chunks = [];
  for (const [k, v] of entries) {
    const body = Buffer.from(` ${k}=${v}\n`, "utf8");
    let lenDigits = 1;
    while (true) {
      const total = lenDigits + body.length;
      const actualDigits = String(total).length;
      if (actualDigits === lenDigits) {
        chunks.push(Buffer.from(String(total), "ascii"), body);
        break;
      }
      lenDigits = actualDigits;
    }
  }
  return Buffer.concat(chunks);
}

function finalizeTarGz(records) {
  return zlib.gzipSync(Buffer.concat([...records, Buffer.alloc(1024, 0)]));
}

test("getPlatform() & detectLinuxLibc() enforce glibc >= 2.36, musl, unknown libc, darwin-arm64, and unsupported-platform boundaries", () => {
  assert.deepEqual(SUPPORTED_PLATFORMS, ["linux-x64", "linux-arm64", "darwin-arm64"]);
  assert.equal(Object.isFrozen(SUPPORTED_PLATFORMS), true);
  assert.deepEqual(MIN_LINUX_GLIBC, [2, 36]);
  assert.equal(Object.isFrozen(MIN_LINUX_GLIBC), true);

  assert.deepEqual(parseGlibcVersion("2.35"), [2, 35]);
  assert.deepEqual(parseGlibcVersion("2.36"), [2, 36]);
  assert.deepEqual(parseGlibcVersion("2.39.1"), [2, 39]);
  assert.equal(parseGlibcVersion(""), null);
  assert.equal(parseGlibcVersion("unknown"), null);
  assert.equal(parseGlibcVersion(null), null);

  assert.equal(isGlibcAtLeast("2.35"), false);
  assert.equal(isGlibcAtLeast("2.36"), true);
  assert.equal(isGlibcAtLeast("2.39.1"), true);
  assert.equal(isGlibcAtLeast("3.0"), true);
  assert.equal(isGlibcAtLeast("bad"), false);

  assert.equal(getPlatform({ platform: "linux", arch: "x64", libc: { family: "glibc", version: "2.36" } }), "linux-x64");
  assert.equal(getPlatform({ platform: "linux", arch: "arm64", libc: { family: "glibc", version: "2.36" } }), "linux-arm64");
  assert.equal(getPlatform({ platform: "linux", arch: "x64", libc: { family: "glibc", version: "2.39" } }), "linux-x64");
  assert.equal(getPlatform({ platform: "linux", arch: "arm64", libc: { family: "glibc", version: "2.39" } }), "linux-arm64");
  assert.equal(getPlatform({ platform: "darwin", arch: "arm64" }), "darwin-arm64");

  for (const arch of ["x64", "arm64"]) {
    assert.throws(
      () => getPlatform({ platform: "linux", arch, libc: { family: "glibc", version: "2.35" } }),
      (err) => err.message.includes("2.35") && err.message.includes("2.36") && /BLOODB_BIN/.test(err.message)
    );
    assert.throws(
      () => getPlatform({ platform: "linux", arch, libc: { family: "musl", version: null } }),
      (err) => /musl/i.test(err.message) && /glibc/i.test(err.message) && /BLOODB_BIN/.test(err.message)
    );
    for (const badLibc of [
      { family: "unknown", version: null },
      null,
      undefined,
      { family: "glibc", version: null },
      { family: "glibc", version: "not-a-version" },
    ]) {
      assert.throws(
        () => getPlatform({ platform: "linux", arch, libc: badLibc }),
        (err) =>
          err.message.includes("glibc >= 2.36") &&
          err.message.includes(`linux/${arch}`) &&
          /BLOODB_BIN/.test(err.message)
      );
    }
  }

  assert.throws(
    () => getPlatform({ platform: "darwin", arch: "x64" }),
    (err) => /darwin-arm64/i.test(err.message) && /Apple Silicon/i.test(err.message) && /BLOODB_BIN/.test(err.message)
  );

  for (const [platform, arch] of [
    ["win32", "x64"],
    ["linux", "riscv64"],
  ]) {
    assert.throws(
      () => getPlatform({ platform, arch, libc: { family: "glibc", version: "2.39" } }),
      (err) =>
        err.message.includes("linux-x64") &&
        err.message.includes("linux-arm64") &&
        err.message.includes("darwin-arm64") &&
        err.message.includes("BLOODB_BIN")
    );
  }

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => ({ header: { glibcVersionRuntime: "2.39" }, sharedObjects: ["/lib/ld-musl-x86_64.so.1"] }),
      hasMuslFiles: () => true,
      lddOutput: () => "musl libc (x86_64)",
    }),
    { family: "glibc", version: "2.39" }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => ({ header: {}, sharedObjects: ["/lib/ld-musl-aarch64.so.1"] }),
      hasMuslFiles: () => false,
      lddOutput: () => "",
    }),
    { family: "musl", version: null }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => null,
      hasMuslFiles: () => true,
      lddOutput: () => "",
    }),
    { family: "musl", version: null }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => null,
      hasMuslFiles: () => false,
      lddOutput: () => "musl libc (x86_64)\nVersion 1.2.5\n",
    }),
    { family: "musl", version: null }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => null,
      hasMuslFiles: () => false,
      lddOutput: () => "ldd (Ubuntu GLIBC 2.39-0ubuntu8.3) 2.39\n",
    }),
    { family: "glibc", version: "2.39" }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => ({ header: { osName: "Linux" }, sharedObjects: [] }),
      hasMuslFiles: () => false,
      lddOutput: () => "",
    }),
    { family: "musl", version: null }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => ({ header: { platform: "darwin", osName: "Darwin" }, sharedObjects: [] }),
    }),
    { family: "unknown", version: null }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => ({ header: { platform: "darwin", osName: "Darwin" }, sharedObjects: [] }),
      hasMuslFiles: () => false,
      lddOutput: () => "",
    }),
    { family: "unknown", version: null }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => ({ header: { platform: "win32", osName: "Windows_NT" }, sharedObjects: [] }),
    }),
    { family: "unknown", version: null }
  );

  assert.deepEqual(
    detectLinuxLibc({
      getReport: () => null,
      hasMuslFiles: () => false,
      lddOutput: () => "",
    }),
    { family: "unknown", version: null }
  );
});

test("parseSha256Sums() rejects duplicate (identical or conflicting) and empty-filename entries", () => {
  const shaA = "a".repeat(64);
  const shaB = "b".repeat(64);
  const target = `bloodb-v${PKG_VERSION}-linux-x64.tar.gz`;
  const other = `bloodb-v${PKG_VERSION}-darwin-arm64.tar.gz`;

  assert.equal(parseSha256Sums(`${shaA}  ${target}\n${shaB}  *${other}\n`, target), shaA);

  assert.throws(
    () => parseSha256Sums(`${shaA}  ${target}\n${shaA}  ${target}\n`, target),
    new RegExp(`duplicate checksum entry for '${target}'`)
  );
  assert.throws(
    () => parseSha256Sums(`${shaA}  ${target}\n${shaB}  ${target}\n`, target),
    new RegExp(`duplicate checksum entry for '${target}'`)
  );
  assert.throws(
    () => parseSha256Sums(`${shaA}  ${target}\n${shaB}  ${other}\n${shaB}  ${other}\n`, target),
    new RegExp(`duplicate checksum entry for '${other}'`)
  );
  assert.throws(
    () => parseSha256Sums(`${shaA}  ${target}\n${shaB}  ${other}\n${shaA}  ${other}\n`, target),
    new RegExp(`duplicate checksum entry for '${other}'`)
  );

  for (const badManifest of [`${shaA}   \n`, `${shaA}  *\n`, `${shaA}  *   \n`]) {
    assert.throws(() => parseSha256Sums(badManifest, target), /empty filename/i);
  }
});

test("extractBloodbFromTarGz() handles USTAR, macOS PAX + AppleDouble, GNU longname, PAX deletion, non-payload typeflags, and rejects invalid/malicious archives", async () => {
  const binBytes = Buffer.from("#!/bin/sh\necho bloodb-test\n", "utf8");

  // 1. Standard USTAR with LICENSE, README.md, bloodb
  {
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "LICENSE", mode: 0o644 }, Buffer.from("MIT\n")),
      buildTarRecord({ name: "README.md", mode: 0o644 }, Buffer.from("# BlooDB\n")),
      buildTarRecord({ name: "bloodb", mode: 0o755 }, binBytes),
    ]);
    const extracted = await extractBloodbFromTarGz(tgz);
    assert.deepEqual(extracted, binBytes);
  }

  // 2. macOS BSD-style PAX (typeflag 'x' with path, size, LIBARCHIVE.xattr) + sibling ._bloodb AppleDouble
  {
    const appleDouble = Buffer.from([0x00, 0x05, 0x16, 0x07, 0x00, 0x02, 0x00, 0x00]);
    const paxPayload = buildPaxPayload([
      ["path", "./bloodb"],
      ["size", String(binBytes.length)],
      ["LIBARCHIVE.xattr.com.apple.quarantine", "0081;65b00000;Safari;"],
    ]);
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "._bloodb", mode: 0o644 }, appleDouble),
      buildTarRecord({ name: "PaxHeader/bloodb", typeflag: "x", mode: 0o644 }, paxPayload),
      buildTarRecord({ name: "placeholder", size: 0, mode: 0o755 }, Buffer.alloc(0)),
      ...(() => {
        const pad = (512 - (binBytes.length % 512)) % 512;
        return [pad > 0 ? Buffer.concat([binBytes, Buffer.alloc(pad, 0)]) : binBytes];
      })(),
    ]);
    const extracted = await extractBloodbFromTarGz(tgz);
    assert.deepEqual(extracted, binBytes);

    // Also verify end-to-end via downloadBinary()
    const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-pax-dl-"));
    const tbName = `bloodb-v${PKG_VERSION}-${HOST_PLATFORM}.tar.gz`;
    const sha = crypto.createHash("sha256").update(tgz).digest("hex");
    const server = http.createServer((req, res) => {
      if (req.url === "/SHA256SUMS.txt") {
        res.writeHead(200);
        res.end(`${sha}  ${tbName}\n`);
        return;
      }
      if (req.url === `/${tbName}`) {
        res.writeHead(200);
        res.end(tgz);
        return;
      }
      res.writeHead(404);
      res.end();
    });
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    try {
      const destPath = path.join(workRoot, "bloodb");
      await downloadBinary({
        baseUrl: `http://127.0.0.1:${server.address().port}`,
        destPath,
      });
      assert.deepEqual(fs.readFileSync(destPath), binBytes);
    } finally {
      await new Promise((resolve) => server.close(resolve));
      fs.rmSync(workRoot, { recursive: true, force: true });
    }
  }

  // 3. GNU longname ('L')
  {
    const longPath = "docs/" + "a".repeat(120) + "/README.md\0";
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "././@LongLink", typeflag: "L", mode: 0o644 }, Buffer.from(longPath, "utf8")),
      buildTarRecord({ name: "docs/" + "a".repeat(95), mode: 0o644 }, Buffer.from("readme\n")),
      buildTarRecord({ name: "././@LongLink", typeflag: "L", mode: 0o644 }, Buffer.from("bloodb\0", "utf8")),
      buildTarRecord({ name: "ignored-short-name", mode: 0o755 }, binBytes),
    ]);
    const extracted = await extractBloodbFromTarGz(tgz);
    assert.deepEqual(extracted, binBytes);
  }

  // 4. Reject symlink ('2'), hardlink ('1'), directory ('5'), and FIFO ('6')
  for (const [label, opts] of [
    ["symlink", { name: "bloodb", typeflag: "2", linkname: "/etc/passwd" }],
    ["hardlink", { name: "bloodb", typeflag: "1", linkname: "LICENSE" }],
    ["directory", { name: "bloodb/", typeflag: "5" }],
    ["fifo", { name: "bloodb", typeflag: "6" }],
  ]) {
    const tgz = finalizeTarGz([buildTarRecord(opts)]);
    await assert.rejects(
      () => extractBloodbFromTarGz(tgz),
      /not a regular file/i,
      `Expected rejection for ${label}`
    );
  }

  // 5. Reject duplicate bloodb entries
  {
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "bloodb", mode: 0o755 }, binBytes),
      buildTarRecord({ name: "./bloodb", mode: 0o755 }, binBytes),
    ]);
    await assert.rejects(() => extractBloodbFromTarGz(tgz), /found multiple/i);
  }

  // 6. Reject corrupted tar header checksum
  {
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "bloodb", mode: 0o755, corruptChecksum: true }, binBytes),
    ]);
    await assert.rejects(() => extractBloodbFromTarGz(tgz), /Invalid tar header checksum/i);
  }

  // 7. Reject truncated tar payload
  {
    const hdr = buildTarHeader({ name: "bloodb", size: 2048, typeflag: "0" });
    const tgz = zlib.gzipSync(Buffer.concat([hdr, Buffer.from("short")]));
    await assert.rejects(() => extractBloodbFromTarGz(tgz), /Truncated tar archive/i);
  }

  // 8a. Reject PAX-declared size > 64 MiB gzip bomb immediately
  {
    const paxPayload = buildPaxPayload([
      ["path", "bloodb"],
      ["size", String(65 * 1024 * 1024)],
    ]);
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "PaxHeader/bloodb", typeflag: "x", mode: 0o644 }, paxPayload),
      buildTarRecord({ name: "bloodb", size: 0, mode: 0o755 }, Buffer.alloc(0)),
    ]);
    await assert.rejects(() => extractBloodbFromTarGz(tgz), /exceeds maximum uncompressed size/i);
  }

  // 8b. Reject > 66 MiB uncompressed padding bomb via streaming gzip without buffering >66 MiB
  {
    const totalZeros = 68 * 1024 * 1024;
    const hdr = buildTarHeader({ name: "padding.bin", size: totalZeros, typeflag: "0", mode: 0o644 });
    const gzipStream = zlib.createGzip({ level: 9 });
    const gzChunks = [];
    const paddingBombBuf = await new Promise((resolve, reject) => {
      gzipStream.on("data", (c) => gzChunks.push(c));
      gzipStream.on("error", reject);
      gzipStream.on("end", () => resolve(Buffer.concat(gzChunks)));
      gzipStream.write(hdr);
      const zero1MiB = Buffer.alloc(1024 * 1024, 0);
      for (let i = 0; i < 68; i++) {
        gzipStream.write(zero1MiB);
      }
      gzipStream.end(Buffer.alloc(1024, 0));
    });
    await assert.rejects(() => extractBloodbFromTarGz(paddingBombBuf), /exceeds maximum uncompressed size/i);
  }

  // 9. Reject PAX GNU.sparse.* entries fail-closed (in both 'x' and 'g' headers)
  for (const [metaType, sparsePairs] of [
    ["x", [["GNU.sparse.major", "1"], ["GNU.sparse.minor", "0"], ["GNU.sparse.name", "bloodb"], ["GNU.sparse.realsize", String(binBytes.length)]]],
    ["g", [["GNU.sparse.map", "0,512"]]],
  ]) {
    const paxPayload = buildPaxPayload(sparsePairs);
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "PaxHeader/bloodb", typeflag: metaType, mode: 0o644 }, paxPayload),
      buildTarRecord({ name: "bloodb", mode: 0o755 }, binBytes),
    ]);
    await assert.rejects(() => extractBloodbFromTarGz(tgz), /Unsupported PAX sparse entry/i);
  }

  // 10. Handle non-payload typeflags ('1'-'6') without skipping entrySize blocks
  {
    // 10a. Hardlink ('1') with non-zero header size=4 before 'bloodb' extracts cleanly
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "LICENSE.link", typeflag: "1", linkname: "LICENSE", size: 4, mode: 0o644 }),
      buildTarRecord({ name: "bloodb", mode: 0o755 }, binBytes),
    ]);
    const extracted = await extractBloodbFromTarGz(tgz);
    assert.deepEqual(extracted, binBytes);
  }
  {
    // 10b. Directory ('5') with size=1024 followed by two 'bloodb' entries catches the duplicate instead of smuggling the second
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "docs", typeflag: "5", size: 1024, mode: 0o755 }),
      buildTarRecord({ name: "bloodb", mode: 0o755 }, binBytes),
      buildTarRecord({ name: "bloodb", mode: 0o755 }, Buffer.from("second-bloodb")),
    ]);
    await assert.rejects(() => extractBloodbFromTarGz(tgz), /found multiple/i);
  }

  // 11. Handle POSIX PAX empty keyword deletion (path= and size= in 'g' and 'x' headers)
  {
    const gSet = buildPaxPayload([
      ["path", "wrong-global-path"],
      ["size", "9999"],
    ]);
    const gDelete = buildPaxPayload([
      ["path", ""],
      ["size", ""],
    ]);
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "pax_global_header", typeflag: "g", mode: 0o644 }, gSet),
      buildTarRecord({ name: "pax_global_header", typeflag: "g", mode: 0o644 }, gDelete),
      buildTarRecord({ name: "bloodb", mode: 0o755 }, binBytes),
    ]);
    const extracted = await extractBloodbFromTarGz(tgz);
    assert.deepEqual(extracted, binBytes);
  }
  {
    const gSet = buildPaxPayload([
      ["path", "wrong-global-path"],
      ["size", "9999"],
    ]);
    const xDelete = buildPaxPayload([
      ["path", ""],
      ["size", ""],
    ]);
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "pax_global_header", typeflag: "g", mode: 0o644 }, gSet),
      buildTarRecord({ name: "PaxHeader/bloodb", typeflag: "x", mode: 0o644 }, xDelete),
      buildTarRecord({ name: "bloodb", mode: 0o755 }, binBytes),
    ]);
    const extracted = await extractBloodbFromTarGz(tgz);
    assert.deepEqual(extracted, binBytes);
  }

  // 12. Reject 0-byte 'bloodb' entry fail-closed
  {
    const tgz = finalizeTarGz([
      buildTarRecord({ name: "bloodb", size: 0, mode: 0o755 }, Buffer.alloc(0)),
    ]);
    await assert.rejects(() => extractBloodbFromTarGz(tgz), /empty \(0 bytes\)/i);
  }
});

test("downloadBinary() resolves host platform from unified multi-platform SHA256SUMS.txt", async () => {
  const workRoot = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-multi-sums-"));
  const hostBin = Buffer.from("#!/bin/sh\necho host-binary\n", "utf8");
  const hostTgz = finalizeTarGz([buildTarRecord({ name: "bloodb", mode: 0o755 }, hostBin)]);
  const hostSha = crypto.createHash("sha256").update(hostTgz).digest("hex");

  const sumsLines = [
    `${"1".repeat(64)}  bloodb-v${PKG_VERSION}-darwin-arm64.tar.gz`,
    `${"2".repeat(64)}  bloodb-v${PKG_VERSION}-linux-arm64.tar.gz`,
    `${"3".repeat(64)}  bloodb-v${PKG_VERSION}-linux-x64.tar.gz`,
  ].map((line) =>
    line.endsWith(`-${HOST_PLATFORM}.tar.gz`)
      ? `${hostSha}  bloodb-v${PKG_VERSION}-${HOST_PLATFORM}.tar.gz`
      : line
  );
  const unifiedSums = sumsLines.join("\n") + "\n";

  const hostTarName = `bloodb-v${PKG_VERSION}-${HOST_PLATFORM}.tar.gz`;
  const server = http.createServer((req, res) => {
    if (req.url === "/SHA256SUMS.txt") {
      res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
      res.end(unifiedSums);
      return;
    }
    if (req.url === `/${hostTarName}`) {
      res.writeHead(200, { "Content-Type": "application/gzip" });
      res.end(hostTgz);
      return;
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const destPath = path.join(workRoot, `bloodb-${HOST_PLATFORM}`);
    const outPath = await downloadBinary({
      baseUrl: `http://127.0.0.1:${server.address().port}`,
      destPath,
    });
    assert.equal(outPath, destPath);
    assert.deepEqual(fs.readFileSync(destPath), hostBin);
    assert.equal((fs.statSync(destPath).mode & 0o111) !== 0, true);
  } finally {
    await new Promise((resolve) => server.close(resolve));
    fs.rmSync(workRoot, { recursive: true, force: true });
  }
});

