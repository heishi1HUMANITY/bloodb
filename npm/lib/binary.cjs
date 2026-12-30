"use strict";

const crypto = require("node:crypto");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");
const os = require("node:os");
const path = require("node:path");
const { Readable } = require("node:stream");
const zlib = require("node:zlib");

const PKG_JSON_PATH = path.join(__dirname, "..", "package.json");
const PKG_VERSION = JSON.parse(fs.readFileSync(PKG_JSON_PATH, "utf8")).version;
const VENDOR_DIR = path.join(__dirname, "..", "vendor");

const SUPPORTED_PLATFORMS = Object.freeze(["linux-x64", "linux-arm64", "darwin-arm64"]);
const MIN_LINUX_GLIBC = Object.freeze([2, 36]);

const MAX_SUMS_BYTES = 1 * 1024 * 1024;
const MAX_TARBALL_BYTES = 64 * 1024 * 1024;
const MAX_EXTRACTED_BINARY_BYTES = 64 * 1024 * 1024;
const MAX_DECOMPRESSED_TAR_BYTES = MAX_EXTRACTED_BINARY_BYTES + 2 * 1024 * 1024;
const MAX_TAR_METADATA_BYTES = 1 * 1024 * 1024;
const MAX_GNU_LONGNAME_BYTES = 65536;
const MAX_REDIRECTS = 5;
const DEFAULT_TIMEOUT_MS = 30000;

const VERSION_RE = /^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?$/;
const PLATFORM_RE = /^[a-z0-9]+-[a-z0-9_]+$/;
const PAX_DELETED = Symbol("PAX_DELETED");
const NON_PAYLOAD_TYPEFLAGS = new Set([0x31, 0x32, 0x33, 0x34, 0x35, 0x36]);

function hasOwn(obj, key) {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

function validateVersion(version) {
  if (typeof version !== "string" || !VERSION_RE.test(version)) {
    throw new Error(`Invalid bloodb version: ${String(version)}`);
  }
  return version;
}

function validatePlatform(platform) {
  if (typeof platform !== "string" || !PLATFORM_RE.test(platform)) {
    throw new Error(`Invalid bloodb platform: ${String(platform)}`);
  }
  return platform;
}

function parseGlibcVersion(verStr) {
  if (typeof verStr !== "string") {
    return null;
  }
  const match = verStr.trim().match(/^(\d+)\.(\d+)(?:\.\d+)?$/);
  if (!match) {
    return null;
  }
  return [Number(match[1]), Number(match[2])];
}

function isGlibcAtLeast(verStr, minTuple = MIN_LINUX_GLIBC) {
  const parsed = parseGlibcVersion(verStr);
  if (!parsed) {
    return false;
  }
  const [major, minor] = parsed;
  const [minMajor, minMinor] = minTuple;
  return major > minMajor || (major === minMajor && minor >= minMinor);
}

function defaultHasMuslFiles() {
  try {
    if (fs.existsSync("/etc/alpine-release")) {
      return true;
    }
  } catch {
    // ignore
  }
  try {
    const entries = fs.readdirSync("/lib");
    return entries.some((name) => typeof name === "string" && name.startsWith("ld-musl-"));
  } catch {
    return false;
  }
}

function defaultLddOutput() {
  try {
    const res = spawnSync("ldd", ["--version"], { encoding: "utf8", timeout: 2000 });
    return `${res && res.stdout ? res.stdout : ""}${res && res.stderr ? res.stderr : ""}`;
  } catch {
    return "";
  }
}

function detectLinuxLibc(probe = {}) {
  let report = null;
  try {
    if (probe && typeof probe.getReport === "function") {
      report = probe.getReport();
    } else if (probe && hasOwn(probe, "report")) {
      report = probe.report;
    } else if (process.report && typeof process.report.getReport === "function") {
      report = process.report.getReport();
    }
  } catch {
    report = null;
  }

  if (
    report &&
    report.header &&
    typeof report.header.glibcVersionRuntime === "string" &&
    report.header.glibcVersionRuntime.length > 0
  ) {
    return { family: "glibc", version: report.header.glibcVersionRuntime };
  }

  if (report && Array.isArray(report.sharedObjects)) {
    for (const obj of report.sharedObjects) {
      if (typeof obj === "string" && /(?:^|\/)(?:ld-musl-|libc\.musl-)/.test(obj)) {
        return { family: "musl", version: null };
      }
    }
  }

  const hasCustomHasMusl = Boolean(probe && typeof probe.hasMuslFiles === "function");
  const hasCustomLdd = Boolean(probe && typeof probe.lddOutput === "function");
  const isNonLinuxReport = Boolean(
    report &&
      report.header &&
      ((report.header.platform && report.header.platform !== "linux") ||
        (report.header.osName && report.header.osName !== "Linux"))
  );

  if (isNonLinuxReport && !hasCustomHasMusl && !hasCustomLdd) {
    return { family: "unknown", version: null };
  }

  if (!isNonLinuxReport || hasCustomHasMusl) {
    const hasMuslFilesFn = hasCustomHasMusl ? probe.hasMuslFiles : defaultHasMuslFiles;
    try {
      if (hasMuslFilesFn()) {
        return { family: "musl", version: null };
      }
    } catch {
      // ignore
    }
  }

  if (!isNonLinuxReport || hasCustomLdd) {
    const lddOutputFn = hasCustomLdd ? probe.lddOutput : defaultLddOutput;
    let lddOut = "";
    try {
      lddOut = String(lddOutputFn() || "");
    } catch {
      lddOut = "";
    }
    if (/musl/i.test(lddOut)) {
      return { family: "musl", version: null };
    }
    const glibcMatch = lddOut.match(/(?:glibc|GNU libc)[^\d]*(\d+\.\d+)/i);
    if (glibcMatch) {
      return { family: "glibc", version: glibcMatch[1] };
    }
  }

  const isLinuxReport = Boolean(
    report &&
      report.header &&
      !isNonLinuxReport &&
      (report.header.platform === "linux" || report.header.osName === "Linux")
  );
  if (isLinuxReport && !report.header.glibcVersionRuntime) {
    return { family: "musl", version: null };
  }

  return { family: "unknown", version: null };
}

function getPlatform(env) {
  const platform = env && env.platform !== undefined ? env.platform : process.platform;
  const arch = env && env.arch !== undefined ? env.arch : process.arch;

  if (platform === "linux" && (arch === "x64" || arch === "arm64")) {
    const hasExplicitLibc = Boolean(env && hasOwn(env, "libc"));
    if (!hasExplicitLibc && process.platform !== "linux") {
      return `linux-${arch}`;
    }
    const libc = hasExplicitLibc ? env.libc : detectLinuxLibc();
    if (libc && libc.family === "musl") {
      throw new Error(
        `Unsupported Linux C library (musl) on linux/${arch}. ` +
          `Prebuilt BlooDB binaries for linux-x64 and linux-arm64 require glibc (built on Ubuntu 24.04; glibc >= 2.36) and do not run on musl/Alpine Linux. ` +
          `Use a glibc-based Linux image (for example, Debian 12+ or Ubuntu 24.04+), or build bloodb from source (https://github.com/heishi1HUMANITY/bloodb) and set BLOODB_BIN=/path/to/bloodb (or BLOODB_SKIP_DOWNLOAD=1 during npm install).`
      );
    }
    if (libc && libc.family === "glibc") {
      const parsedGlibc = parseGlibcVersion(libc.version);
      if (parsedGlibc) {
        if (!isGlibcAtLeast(libc.version, MIN_LINUX_GLIBC)) {
          throw new Error(
            `Unsupported Linux glibc version ${libc.version} on linux/${arch}. ` +
              `Prebuilt BlooDB binaries for linux-x64 and linux-arm64 require glibc >= 2.36 (built on Ubuntu 24.04). ` +
              `Upgrade to a glibc >= 2.36 distribution (for example, Debian 12+ or Ubuntu 24.04+), or build bloodb from source (https://github.com/heishi1HUMANITY/bloodb) and set BLOODB_BIN=/path/to/bloodb (or BLOODB_SKIP_DOWNLOAD=1 during npm install).`
          );
        }
        return `linux-${arch}`;
      }
    }
    throw new Error(
      `Could not verify Linux C library (glibc >= 2.36 required) on linux/${arch}. ` +
        `Prebuilt BlooDB binaries require glibc >= 2.36 and do not run on musl/Alpine Linux. ` +
        `Build bloodb from source (https://github.com/heishi1HUMANITY/bloodb) and set BLOODB_BIN=/path/to/bloodb (or BLOODB_SKIP_DOWNLOAD=1 during npm install).`
    );
  }

  if (platform === "darwin" && arch === "arm64") {
    return "darwin-arm64";
  }

  if (platform === "darwin" && arch === "x64") {
    throw new Error(
      `Unsupported platform darwin/x64 (Intel macOS). ` +
        `Prebuilt macOS binaries target Apple Silicon (darwin-arm64). ` +
        `On Apple Silicon, run an arm64 Node.js runtime; on Intel macOS, build bloodb from source (https://github.com/heishi1HUMANITY/bloodb) and set BLOODB_BIN=/path/to/bloodb (or BLOODB_SKIP_DOWNLOAD=1 during npm install).`
    );
  }

  throw new Error(
    `Unsupported platform ${platform}/${arch}. ` +
      `Prebuilt binaries are available for: linux-x64 (glibc), linux-arm64 (glibc), darwin-arm64 (Apple Silicon). ` +
      `Linux prebuilt binaries require glibc >= 2.36 (not musl). ` +
      `Build bloodb from source (https://github.com/heishi1HUMANITY/bloodb) and set BLOODB_BIN=/path/to/bloodb (or BLOODB_SKIP_DOWNLOAD=1 during npm install).`
  );
}

function getCacheDir(version = PKG_VERSION) {
  const validVersion = validateVersion(version);
  return path.join(os.homedir(), ".cache", "bloodb", `v${validVersion}`);
}

function getVendorPath(platform = getPlatform()) {
  const validPlatform = validatePlatform(platform);
  return path.join(VENDOR_DIR, `bloodb-${validPlatform}`);
}

function getCachePath(platform = getPlatform(), version = PKG_VERSION) {
  const validPlatform = validatePlatform(platform);
  const validVersion = validateVersion(version);
  return path.join(getCacheDir(validVersion), `bloodb-${validPlatform}`);
}

function isExecutableRegularFile(filePath) {
  try {
    const st = fs.statSync(filePath);
    if (!st.isFile()) {
      return false;
    }
    fs.accessSync(filePath, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

function resolveBinary(explicitPath) {
  if (explicitPath !== undefined) {
    if (typeof explicitPath !== "string" || explicitPath.trim().length === 0 || explicitPath.includes("\0")) {
      throw new Error("binaryPath must be a non-empty string");
    }
    if (!isExecutableRegularFile(explicitPath)) {
      throw new Error(`Configured binaryPath is not an executable regular file: ${explicitPath}`);
    }
    return explicitPath;
  }

  const envBin = process.env.BLOODB_BIN;
  if (envBin !== undefined && envBin !== "") {
    if (!isExecutableRegularFile(envBin)) {
      throw new Error(`BLOODB_BIN is not an executable regular file: ${envBin}`);
    }
    return envBin;
  }

  const version = validateVersion(PKG_VERSION);
  const platform = validatePlatform(getPlatform());
  const candidates = [getVendorPath(platform), getCachePath(platform, version)];
  for (const cand of candidates) {
    if (isExecutableRegularFile(cand)) {
      return cand;
    }
  }

  const err = new Error(
    `Could not find bloodb binary for ${platform} (checked ${candidates.join(", ")}). ` +
      `Run postinstall or set BLOODB_BIN=/path/to/bloodb.`
  );
  err.code = "BLOODB_BINARY_NOT_FOUND";
  throw err;
}

function isLoopbackHost(hostname) {
  return hostname === "127.0.0.1" || hostname === "localhost" || hostname === "::1" || hostname === "[::1]";
}

function validateDownloadUrl(rawUrl, requireHttpsDowngradeCheck, allowInsecure) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch (err) {
    throw new Error(`Invalid download URL '${rawUrl}': ${err.message}`);
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    throw new Error(`Unsupported download URL scheme '${parsed.protocol}' in '${rawUrl}'`);
  }
  if (requireHttpsDowngradeCheck && parsed.protocol !== "https:") {
    throw new Error(`Refusing HTTPS to HTTP downgrade redirect: '${rawUrl}'`);
  }
  if (parsed.protocol === "http:" && !isLoopbackHost(parsed.hostname) && !allowInsecure) {
    throw new Error(
      `Refusing insecure HTTP download from '${parsed.hostname}'. ` +
        `Use HTTPS or set BLOODB_ALLOW_INSECURE_DOWNLOAD=1.`
    );
  }
  return parsed;
}

function fetchBytes(urlStr, options = {}) {
  const {
    maxBytes = MAX_TARBALL_BYTES,
    timeoutMs = DEFAULT_TIMEOUT_MS,
    allowInsecure = false,
    redirectsLeft = MAX_REDIRECTS,
    sawHttps = false,
  } = options;

  return new Promise((resolve, reject) => {
    let settled = false;
    const finishErr = (err) => {
      if (!settled) {
        settled = true;
        reject(err);
      }
    };

    let parsed;
    try {
      parsed = validateDownloadUrl(urlStr, sawHttps, allowInsecure);
    } catch (err) {
      finishErr(err);
      return;
    }

    const nextSawHttps = sawHttps || parsed.protocol === "https:";
    const client = parsed.protocol === "https:" ? https : http;

    const req = client.get(
      parsed,
      {
        headers: {
          "User-Agent": `bloodb-npm/${PKG_VERSION}`,
          Accept: "application/octet-stream, text/plain, */*",
        },
      },
      (res) => {
        const status = res.statusCode || 0;
        if ([301, 302, 303, 307, 308].includes(status)) {
          const loc = res.headers.location;
          res.resume();
          if (!loc) {
            finishErr(new Error(`HTTP ${status} redirect missing Location header from ${urlStr}`));
            return;
          }
          if (redirectsLeft <= 0) {
            finishErr(new Error(`Too many redirects (>${MAX_REDIRECTS}) downloading ${urlStr}`));
            return;
          }
          let nextUrl;
          try {
            nextUrl = new URL(loc, parsed).toString();
          } catch (err) {
            finishErr(new Error(`Invalid redirect Location '${loc}' from ${urlStr}: ${err.message}`));
            return;
          }
          try {
            fetchBytes(nextUrl, {
              maxBytes,
              timeoutMs,
              allowInsecure,
              redirectsLeft: redirectsLeft - 1,
              sawHttps: nextSawHttps,
            }).then(
              (buf) => {
                if (!settled) {
                  settled = true;
                  resolve(buf);
                }
              },
              finishErr
            );
          } catch (err) {
            finishErr(err);
          }
          return;
        }

        if (status !== 200) {
          res.resume();
          finishErr(new Error(`HTTP ${status} downloading ${urlStr}`));
          return;
        }

        const contentLenHeader = res.headers["content-length"];
        if (contentLenHeader !== undefined) {
          const contentLen = Number(contentLenHeader);
          if (Number.isFinite(contentLen) && contentLen > maxBytes) {
            req.destroy();
            finishErr(
              new Error(`Download from ${urlStr} exceeds max size (${contentLen} > ${maxBytes} bytes)`)
            );
            return;
          }
        }

        const chunks = [];
        let total = 0;
        res.on("data", (chunk) => {
          total += chunk.length;
          if (total > maxBytes) {
            req.destroy();
            finishErr(new Error(`Download from ${urlStr} exceeded max size (${maxBytes} bytes)`));
            return;
          }
          chunks.push(chunk);
        });
        res.on("end", () => {
          if (!settled) {
            settled = true;
            resolve(Buffer.concat(chunks, total));
          }
        });
        res.on("error", finishErr);
      }
    );

    req.setTimeout(timeoutMs, () => {
      req.destroy(new Error(`Timed out after ${timeoutMs}ms downloading ${urlStr}`));
    });
    req.on("error", finishErr);
  });
}

function parseSha256Sums(text, filename) {
  const seen = new Map();
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const match = line.match(/^([a-fA-F0-9]{64})(?:\s+\*?(.*))?$/);
    if (!match) {
      continue;
    }
    const digest = match[1].toLowerCase();
    const entryName = (match[2] || "").trim();
    if (!entryName) {
      throw new Error("SHA256SUMS.txt contains checksum entry with empty filename");
    }
    if (seen.has(entryName)) {
      throw new Error(`SHA256SUMS.txt contains duplicate checksum entry for '${entryName}'`);
    }
    seen.set(entryName, digest);
  }
  if (!seen.has(filename)) {
    throw new Error(`SHA256SUMS.txt does not contain checksum entry for '${filename}'`);
  }
  return seen.get(filename);
}

class TarByteQueue {
  constructor() {
    this.chunks = [];
    this.headOffset = 0;
    this.length = 0;
  }

  push(buf) {
    if (!buf || buf.length === 0) return;
    this.chunks.push(buf);
    this.length += buf.length;
  }

  consume(n) {
    if (n === 0) return Buffer.alloc(0);
    if (this.length < n) {
      throw new Error(`Internal tar queue underflow (${this.length} < ${n})`);
    }
    const first = this.chunks[0];
    const firstAvail = first.length - this.headOffset;
    if (firstAvail >= n) {
      const out = first.subarray(this.headOffset, this.headOffset + n);
      this.headOffset += n;
      this.length -= n;
      if (this.headOffset === first.length) {
        this.chunks.shift();
        this.headOffset = 0;
      }
      return out;
    }
    const out = Buffer.allocUnsafe(n);
    let written = 0;
    while (written < n) {
      const cur = this.chunks[0];
      const avail = cur.length - this.headOffset;
      const take = Math.min(n - written, avail);
      cur.copy(out, written, this.headOffset, this.headOffset + take);
      written += take;
      this.headOffset += take;
      this.length -= take;
      if (this.headOffset === cur.length) {
        this.chunks.shift();
        this.headOffset = 0;
      }
    }
    return out;
  }

  consumeInto(n, targetChunks) {
    let remaining = Math.min(n, this.length);
    const consumed = remaining;
    while (remaining > 0) {
      const cur = this.chunks[0];
      const avail = cur.length - this.headOffset;
      const take = Math.min(remaining, avail);
      targetChunks.push(cur.subarray(this.headOffset, this.headOffset + take));
      remaining -= take;
      this.headOffset += take;
      this.length -= take;
      if (this.headOffset === cur.length) {
        this.chunks.shift();
        this.headOffset = 0;
      }
    }
    return consumed;
  }

  discard(n) {
    let remaining = Math.min(n, this.length);
    const discarded = remaining;
    while (remaining > 0) {
      const cur = this.chunks[0];
      const avail = cur.length - this.headOffset;
      if (avail <= remaining) {
        remaining -= avail;
        this.length -= avail;
        this.chunks.shift();
        this.headOffset = 0;
      } else {
        this.headOffset += remaining;
        this.length -= remaining;
        remaining = 0;
      }
    }
    return discarded;
  }
}

function isAllZeroBlock(hdr) {
  for (let i = 0; i < 512; i++) {
    if (hdr[i] !== 0) return false;
  }
  return true;
}

function verifyTarChecksum(hdr) {
  const rawChecksum = hdr.subarray(148, 156).toString("latin1").replace(/[\0 ]+$/, "").replace(/^ +/, "");
  if (!/^[0-7]+$/.test(rawChecksum)) {
    throw new Error("Invalid tar header checksum");
  }
  const storedSum = parseInt(rawChecksum, 8);

  let unsignedSum = 0;
  let signedSum = 0;
  for (let i = 0; i < 512; i++) {
    const b = i >= 148 && i < 156 ? 0x20 : hdr[i];
    unsignedSum += b;
    signedSum += b >= 128 ? b - 256 : b;
  }
  if (storedSum !== unsignedSum && storedSum !== signedSum) {
    throw new Error("Invalid tar header checksum");
  }
}

function parseTarSize(hdr) {
  if ((hdr[124] & 0x80) !== 0) {
    if ((hdr[124] & 0x40) !== 0) {
      throw new Error("Malformed tar entry size (negative base-256)");
    }
    let val = BigInt(hdr[124] & 0x3f);
    for (let i = 125; i < 136; i++) {
      val = (val << 8n) | BigInt(hdr[i]);
    }
    if (val > BigInt(Number.MAX_SAFE_INTEGER)) {
      throw new Error("Malformed tar entry size (exceeds MAX_SAFE_INTEGER)");
    }
    return Number(val);
  }

  const raw = hdr.subarray(124, 136).toString("latin1").replace(/[\0 ]+$/, "").replace(/^ +/, "");
  if (!/^[0-7]+$/.test(raw)) {
    throw new Error("Malformed tar entry size");
  }
  const val = parseInt(raw, 8);
  if (!Number.isSafeInteger(val) || val < 0) {
    throw new Error("Malformed tar entry size");
  }
  return val;
}

function readNullTerminatedUtf8(buf, start, end) {
  let nul = buf.indexOf(0x00, start);
  if (nul === -1 || nul > end) {
    nul = end;
  }
  return buf.subarray(start, nul).toString("utf8");
}

function parsePaxRecords(buf) {
  const records = Object.create(null);
  let pos = 0;
  while (pos < buf.length) {
    const spaceIdx = buf.indexOf(0x20, pos);
    if (spaceIdx <= pos) {
      throw new Error("Invalid PAX extended header record: missing length");
    }
    const lenStr = buf.subarray(pos, spaceIdx).toString("ascii");
    if (!/^[0-9]+$/.test(lenStr)) {
      throw new Error(`Invalid PAX extended header record length: ${lenStr}`);
    }
    const recLen = Number(lenStr);
    if (!Number.isSafeInteger(recLen) || recLen <= spaceIdx - pos + 1 || pos + recLen > buf.length) {
      throw new Error(`Invalid PAX extended header record length: ${recLen}`);
    }
    const recEnd = pos + recLen;
    if (buf[recEnd - 1] !== 0x0a) {
      throw new Error("Invalid PAX extended header record: missing trailing newline");
    }
    const body = buf.subarray(spaceIdx + 1, recEnd - 1);
    const eqIdx = body.indexOf(0x3d);
    if (eqIdx <= 0) {
      throw new Error("Invalid PAX extended header record: missing key=value");
    }
    const key = body.subarray(0, eqIdx).toString("utf8");
    const val = body.subarray(eqIdx + 1).toString("utf8");
    if (key.startsWith("GNU.sparse.")) {
      throw new Error("Unsupported PAX sparse entry in tar archive (GNU.sparse.*)");
    }
    records[key] = val;
    pos = recEnd;
  }
  return records;
}

function parsePaxSize(rawSize) {
  if (typeof rawSize !== "string" || !/^[0-9]+$/.test(rawSize)) {
    throw new Error(`Invalid PAX size record: '${String(rawSize)}'`);
  }
  const parsed = Number(rawSize);
  if (Number.isNaN(parsed) || parsed < 0) {
    throw new Error(`Invalid PAX size record: '${rawSize}'`);
  }
  return parsed;
}

function extractBloodbFromTarGz(tarballBuf, opts = {}) {
  if (!Buffer.isBuffer(tarballBuf)) {
    return Promise.reject(new TypeError("tarballBuf must be a Buffer"));
  }
  const maxExtractedBytes =
    opts.maxExtractedBytes !== undefined ? opts.maxExtractedBytes : MAX_EXTRACTED_BINARY_BYTES;
  const maxDecompressedBytes =
    opts.maxDecompressedBytes !== undefined ? opts.maxDecompressedBytes : MAX_DECOMPRESSED_TAR_BYTES;

  return new Promise((resolve, reject) => {
    let settled = false;
    const CHUNK_SIZE = 64 * 1024;
    let srcOffset = 0;

    const inputStream = new Readable({
      read() {
        if (settled) {
          this.push(null);
          return;
        }
        if (srcOffset >= tarballBuf.length) {
          this.push(null);
          return;
        }
        const end = Math.min(srcOffset + CHUNK_SIZE, tarballBuf.length);
        const slice = tarballBuf.subarray(srcOffset, end);
        srcOffset = end;
        this.push(slice);
      },
    });

    const gunzip = zlib.createGunzip({ chunkSize: CHUNK_SIZE });
    const queue = new TarByteQueue();

    let totalDecompressed = 0;
    let state = "header";
    let sawEofZero = false;

    let globalPaxDefaults = Object.create(null);
    let nextPaxOverrides = null;
    let nextGnuLongName = null;

    let metaType = 0;
    let metaRemaining = 0;
    let metaPad = 0;
    let metaChunks = null;

    let bloodbFound = false;
    let bloodbExpectedSize = 0;
    let bloodbRemaining = 0;
    const bloodbChunks = [];

    let skipRemaining = 0;

    const abort = (err) => {
      if (settled) return;
      settled = true;
      inputStream.unpipe(gunzip);
      inputStream.destroy();
      gunzip.destroy();
      reject(err);
    };

    const processQueue = () => {
      while (!settled) {
        if (state === "header") {
          if (queue.length < 512) break;
          const hdr = queue.consume(512);

          if (isAllZeroBlock(hdr)) {
            if (nextPaxOverrides !== null || nextGnuLongName !== null) {
              throw new Error("Truncated tar archive (dangling extended header metadata)");
            }
            sawEofZero = true;
            continue;
          }

          if (sawEofZero) {
            throw new Error("Invalid tar archive: non-zero block after end-of-archive");
          }

          verifyTarChecksum(hdr);
          const headerSize = parseTarSize(hdr);
          const typeflag = hdr[156];
          const name = readNullTerminatedUtf8(hdr, 0, 100);
          const isUstar = hdr.subarray(257, 262).toString("latin1") === "ustar" && hdr[262] === 0x00;
          const prefix = isUstar ? readNullTerminatedUtf8(hdr, 345, 500) : "";
          const headerName = prefix ? `${prefix}/${name}` : name;

          if (typeflag === 0x78 || typeflag === 0x67) {
            if (headerSize > MAX_TAR_METADATA_BYTES) {
              throw new Error(
                `Tar PAX extended header exceeds maximum metadata size (${headerSize} > ${MAX_TAR_METADATA_BYTES} bytes)`
              );
            }
            metaType = typeflag;
            metaRemaining = headerSize;
            metaPad = (512 - (headerSize % 512)) % 512;
            metaChunks = [];
            state = "meta";
            continue;
          }

          if (typeflag === 0x4c) {
            if (headerSize > MAX_GNU_LONGNAME_BYTES) {
              throw new Error(
                `Tar GNU longname header exceeds maximum metadata size (${headerSize} > ${MAX_GNU_LONGNAME_BYTES} bytes)`
              );
            }
            metaType = typeflag;
            metaRemaining = headerSize;
            metaPad = (512 - (headerSize % 512)) % 512;
            metaChunks = [];
            state = "meta";
            continue;
          }

          const entryName =
            nextPaxOverrides && nextPaxOverrides.path !== undefined
              ? nextPaxOverrides.path === PAX_DELETED
                ? nextGnuLongName !== null
                  ? nextGnuLongName
                  : headerName
                : nextPaxOverrides.path
              : nextGnuLongName !== null
                ? nextGnuLongName
                : globalPaxDefaults.path !== undefined
                  ? globalPaxDefaults.path
                  : headerName;
          const entrySize =
            nextPaxOverrides && nextPaxOverrides.size !== undefined
              ? nextPaxOverrides.size === PAX_DELETED
                ? headerSize
                : nextPaxOverrides.size
              : globalPaxDefaults.size !== undefined
                ? globalPaxDefaults.size
                : headerSize;
          nextPaxOverrides = null;
          nextGnuLongName = null;

          if (typeof entrySize !== "number" || Number.isNaN(entrySize) || entrySize < 0) {
            throw new Error(`Malformed tar entry size: ${String(entrySize)}`);
          }

          const stripped = entryName.replace(/^(?:\.\/)+/, "");
          const trimmed = stripped.replace(/\/+$/, "");

          if (trimmed === "bloodb") {
            if (stripped.endsWith("/") || (typeflag !== 0x30 && typeflag !== 0x00)) {
              const typeLabel = typeflag === 0 ? "0" : String.fromCharCode(typeflag);
              throw new Error(`Archive 'bloodb' entry is not a regular file (type '${typeLabel}')`);
            }
            if (bloodbFound) {
              throw new Error("Expected exactly 1 'bloodb' entry in archive, found multiple");
            }
            if (entrySize === 0) {
              throw new Error("Archive 'bloodb' entry is empty (0 bytes)");
            }
            if (entrySize > maxExtractedBytes) {
              throw new Error(
                `Archive 'bloodb' entry exceeds maximum uncompressed size (${entrySize} > ${maxExtractedBytes} bytes)`
              );
            }
            if (!Number.isSafeInteger(entrySize)) {
              throw new Error(`Malformed tar entry size: ${String(entrySize)}`);
            }
            bloodbFound = true;
            bloodbExpectedSize = entrySize;
            const padLen = (512 - (entrySize % 512)) % 512;
            bloodbRemaining = entrySize;
            skipRemaining = padLen;
            state = "bloodb";
          } else {
            if (!Number.isSafeInteger(entrySize)) {
              throw new Error(`Malformed tar entry size: ${String(entrySize)}`);
            }
            if (NON_PAYLOAD_TYPEFLAGS.has(typeflag)) {
              skipRemaining = 0;
              state = "header";
            } else {
              const padLen = (512 - (entrySize % 512)) % 512;
              skipRemaining = entrySize + padLen;
              state = skipRemaining > 0 ? "skip" : "header";
            }
          }
        } else if (state === "meta") {
          if (metaRemaining > 0) {
            if (queue.length === 0) break;
            const take = queue.consumeInto(metaRemaining, metaChunks);
            metaRemaining -= take;
          }
          if (metaRemaining === 0) {
            const metaBuf = Buffer.concat(metaChunks);
            metaChunks = null;
            if (metaType === 0x78) {
              const rec = parsePaxRecords(metaBuf);
              if (!nextPaxOverrides) nextPaxOverrides = Object.create(null);
              if (hasOwn(rec, "path")) {
                nextPaxOverrides.path = rec.path === "" ? PAX_DELETED : rec.path;
              }
              if (hasOwn(rec, "size")) {
                nextPaxOverrides.size = rec.size === "" ? PAX_DELETED : parsePaxSize(rec.size);
              }
            } else if (metaType === 0x67) {
              const rec = parsePaxRecords(metaBuf);
              if (hasOwn(rec, "path")) {
                if (rec.path === "") {
                  delete globalPaxDefaults.path;
                } else {
                  globalPaxDefaults.path = rec.path;
                }
              }
              if (hasOwn(rec, "size")) {
                if (rec.size === "") {
                  delete globalPaxDefaults.size;
                } else {
                  globalPaxDefaults.size = parsePaxSize(rec.size);
                }
              }
            } else if (metaType === 0x4c) {
              nextGnuLongName = metaBuf.toString("utf8").replace(/\0+$/, "");
            }
            skipRemaining = metaPad;
            state = skipRemaining > 0 ? "skip" : "header";
          }
        } else if (state === "bloodb") {
          if (bloodbRemaining > 0) {
            if (queue.length === 0) break;
            const take = queue.consumeInto(bloodbRemaining, bloodbChunks);
            bloodbRemaining -= take;
          }
          if (bloodbRemaining === 0) {
            state = skipRemaining > 0 ? "skip" : "header";
          }
        } else if (state === "skip") {
          if (skipRemaining > 0) {
            if (queue.length === 0) break;
            const dropped = queue.discard(skipRemaining);
            skipRemaining -= dropped;
          }
          if (skipRemaining === 0) {
            state = "header";
          }
        }
      }
    };

    gunzip.on("data", (chunk) => {
      if (settled) return;
      totalDecompressed += chunk.length;
      if (totalDecompressed > maxDecompressedBytes) {
        abort(
          new Error(
            `Archive exceeds maximum uncompressed size (${totalDecompressed} > ${maxDecompressedBytes} bytes)`
          )
        );
        return;
      }
      queue.push(chunk);
      try {
        processQueue();
      } catch (err) {
        abort(err);
      }
    });

    gunzip.on("end", () => {
      if (settled) return;
      try {
        processQueue();
        if (state === "bloodb" || state === "meta" || state === "skip" || skipRemaining > 0 || bloodbRemaining > 0) {
          throw new Error("Truncated tar archive (unexpected EOF in entry payload)");
        }
        if (queue.length > 0) {
          throw new Error("Truncated tar archive (incomplete 512-byte header block)");
        }
        if (nextPaxOverrides !== null || nextGnuLongName !== null) {
          throw new Error("Truncated tar archive (dangling extended header metadata)");
        }
        if (!bloodbFound) {
          throw new Error("Expected exactly 1 'bloodb' entry in archive, found 0");
        }
        settled = true;
        resolve(Buffer.concat(bloodbChunks, bloodbExpectedSize));
      } catch (err) {
        abort(err);
      }
    });

    gunzip.on("error", abort);
    inputStream.on("error", abort);
    inputStream.pipe(gunzip);
  });
}

function installExtractedBufferAtomic(binBuf, destPath) {
  const destDir = path.dirname(destPath);
  fs.mkdirSync(destDir, { recursive: true });
  const tmpDest = path.join(
    destDir,
    `.bloodb.tmp.${process.pid}.${Date.now()}.${crypto.randomBytes(4).toString("hex")}`
  );
  try {
    fs.writeFileSync(tmpDest, binBuf, { mode: 0o755 });
    fs.chmodSync(tmpDest, 0o755);
    fs.renameSync(tmpDest, destPath);
  } catch (err) {
    try {
      fs.rmSync(tmpDest, { force: true });
    } catch {
      // ignore cleanup failure
    }
    throw err;
  }
}

async function downloadBinary(opts = {}) {
  const version = validateVersion(opts.version !== undefined ? opts.version : PKG_VERSION);
  const platform = validatePlatform(opts.platform !== undefined ? opts.platform : getPlatform());
  const allowInsecure = Boolean(
    opts.allowInsecure !== undefined
      ? opts.allowInsecure
      : process.env.BLOODB_ALLOW_INSECURE_DOWNLOAD === "1"
  );
  const rawBaseUrl =
    opts.baseUrl ||
    process.env.BLOODB_DOWNLOAD_BASE_URL ||
    `https://github.com/heishi1HUMANITY/bloodb/releases/download/v${version}`;
  const baseUrl = rawBaseUrl.replace(/\/+$/, "");
  const timeoutMs = opts.timeoutMs || DEFAULT_TIMEOUT_MS;

  const tarballName = `bloodb-v${version}-${platform}.tar.gz`;
  const sumsUrl = `${baseUrl}/SHA256SUMS.txt`;
  const tarballUrl = `${baseUrl}/${tarballName}`;

  const sumsBuf = await fetchBytes(sumsUrl, {
    maxBytes: MAX_SUMS_BYTES,
    timeoutMs,
    allowInsecure,
  });
  const expectedSha = parseSha256Sums(sumsBuf.toString("utf8"), tarballName);

  const tarballBuf = await fetchBytes(tarballUrl, {
    maxBytes: MAX_TARBALL_BYTES,
    timeoutMs,
    allowInsecure,
  });
  const actualSha = crypto.createHash("sha256").update(tarballBuf).digest("hex");
  if (actualSha !== expectedSha) {
    throw new Error(
      `SHA-256 verification failed for ${tarballName}: expected ${expectedSha}, got ${actualSha}`
    );
  }

  const binBuf = await extractBloodbFromTarGz(tarballBuf);

  const vendorTarget = opts.destPath || getVendorPath(platform);
  try {
    installExtractedBufferAtomic(binBuf, vendorTarget);
    return vendorTarget;
  } catch (err) {
    if (opts.destPath || !["EACCES", "EROFS", "EPERM"].includes(err.code)) {
      throw err;
    }
    const cacheTarget = getCachePath(platform, version);
    installExtractedBufferAtomic(binBuf, cacheTarget);
    return cacheTarget;
  }
}

let inflightEnsure = null;

async function ensureBinary(explicitPath) {
  try {
    return resolveBinary(explicitPath);
  } catch (err) {
    const canAutoDownload =
      err &&
      err.code === "BLOODB_BINARY_NOT_FOUND" &&
      explicitPath === undefined &&
      !process.env.BLOODB_BIN &&
      process.env.BLOODB_SKIP_DOWNLOAD !== "1";
    if (!canAutoDownload) {
      throw err;
    }
  }

  if (!inflightEnsure) {
    inflightEnsure = downloadBinary().finally(() => {
      inflightEnsure = null;
    });
  }
  return inflightEnsure;
}

module.exports = {
  PKG_VERSION,
  SUPPORTED_PLATFORMS,
  MIN_LINUX_GLIBC,
  MAX_EXTRACTED_BINARY_BYTES,
  MAX_DECOMPRESSED_TAR_BYTES,
  validateVersion,
  validatePlatform,
  parseGlibcVersion,
  isGlibcAtLeast,
  detectLinuxLibc,
  getPlatform,
  getVendorPath,
  getCachePath,
  isExecutableRegularFile,
  resolveBinary,
  extractBloodbFromTarGz,
  downloadBinary,
  ensureBinary,
  parseSha256Sums,
};
