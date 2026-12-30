"use strict";

const crypto = require("node:crypto");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");
const os = require("node:os");
const path = require("node:path");

const PKG_JSON_PATH = path.join(__dirname, "..", "package.json");
const PKG_VERSION = JSON.parse(fs.readFileSync(PKG_JSON_PATH, "utf8")).version;
const VENDOR_DIR = path.join(__dirname, "..", "vendor");

const MAX_SUMS_BYTES = 1 * 1024 * 1024;
const MAX_TARBALL_BYTES = 64 * 1024 * 1024;
const MAX_EXTRACTED_BINARY_BYTES = 64 * 1024 * 1024;
const MAX_REDIRECTS = 5;
const DEFAULT_TIMEOUT_MS = 30000;

const VERSION_RE = /^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?$/;
const PLATFORM_RE = /^[a-z0-9]+-[a-z0-9_]+$/;
const TAR_ENTRY_RE = /^-[^\s]+\s+\S+\s+(\d+)\s+\S+\s+\S+\s+(?:\.\/)?bloodb$/;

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

function getPlatform() {
  if (process.platform === "linux" && process.arch === "x64") {
    return "linux-x64";
  }
  throw new Error(
    `Unsupported platform ${process.platform}/${process.arch}. ` +
      `Prebuilt binaries are currently available for linux-x64. ` +
      `Build bloodb from source (https://github.com/heishi1HUMANITY/bloodb) and set BLOODB_BIN=/path/to/bloodb.`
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
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const match = line.match(/^([a-fA-F0-9]{64})\s+\*?(.+)$/);
    if (match && match[2].trim() === filename) {
      return match[1].toLowerCase();
    }
  }
  throw new Error(`SHA256SUMS.txt does not contain checksum entry for '${filename}'`);
}

function makeTreeWritable(target) {
  let st;
  try {
    st = fs.lstatSync(target);
  } catch {
    return;
  }
  if (st.isSymbolicLink()) return;
  if (st.isDirectory()) {
    try {
      fs.chmodSync(target, 0o700);
    } catch {
      // ignore chmod errors during cleanup
    }
    let entries = [];
    try {
      entries = fs.readdirSync(target);
    } catch {
      return;
    }
    for (const name of entries) {
      makeTreeWritable(path.join(target, name));
    }
  }
}

function safeRmForce(dir) {
  try {
    makeTreeWritable(dir);
    fs.rmSync(dir, { recursive: true, force: true });
  } catch {
    // best-effort cleanup so original extraction/security errors are never masked
  }
}

function inspectTarballEntry(tgzPath) {
  const listOut = execFileSync("tar", ["-tvzf", tgzPath, "bloodb"], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
  });
  const lines = listOut
    .trim()
    .split(/\r?\n/)
    .filter((l) => l.length > 0);
  if (lines.length !== 1) {
    throw new Error(`Expected exactly 1 'bloodb' entry in archive, found ${lines.length}`);
  }
  const entryLine = lines[0].trim();
  const m = entryLine.match(TAR_ENTRY_RE);
  if (!m) {
    throw new Error(`Archive 'bloodb' entry is not a regular file: ${entryLine}`);
  }
  const uncompressedSize = Number(m[1]);
  if (!Number.isFinite(uncompressedSize) || uncompressedSize < 0 || uncompressedSize > MAX_EXTRACTED_BINARY_BYTES) {
    throw new Error(
      `Archive 'bloodb' entry exceeds maximum uncompressed size (${m[1]} > ${MAX_EXTRACTED_BINARY_BYTES} bytes)`
    );
  }
}

function installExtractedAtomic(srcFile, destPath) {
  const destDir = path.dirname(destPath);
  fs.mkdirSync(destDir, { recursive: true });
  const tmpDest = path.join(destDir, `.bloodb.tmp.${process.pid}.${Date.now()}`);
  try {
    fs.copyFileSync(srcFile, tmpDest);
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

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "bloodb-dl-"));
  try {
    const tgzPath = path.join(tmpDir, tarballName);
    const extractDir = path.join(tmpDir, "extract");
    fs.mkdirSync(extractDir, { recursive: true });
    fs.writeFileSync(tgzPath, tarballBuf);

    inspectTarballEntry(tgzPath);

    execFileSync("tar", ["-xzf", tgzPath, "-C", extractDir, "--no-same-owner", "bloodb"], {
      stdio: "pipe",
    });

    const extractedBin = path.join(extractDir, "bloodb");
    const st = fs.lstatSync(extractedBin);
    if (st.isSymbolicLink() || !st.isFile()) {
      throw new Error(`Extracted 'bloodb' entry is not a regular file`);
    }
    if (st.size > MAX_EXTRACTED_BINARY_BYTES) {
      throw new Error(
        `Extracted 'bloodb' exceeds maximum uncompressed size (${st.size} > ${MAX_EXTRACTED_BINARY_BYTES} bytes)`
      );
    }
    fs.chmodSync(extractedBin, 0o755);

    const vendorTarget = opts.destPath || getVendorPath(platform);
    try {
      installExtractedAtomic(extractedBin, vendorTarget);
      return vendorTarget;
    } catch (err) {
      if (opts.destPath || !["EACCES", "EROFS", "EPERM"].includes(err.code)) {
        throw err;
      }
      const cacheTarget = getCachePath(platform, version);
      installExtractedAtomic(extractedBin, cacheTarget);
      return cacheTarget;
    }
  } finally {
    safeRmForce(tmpDir);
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
  MAX_EXTRACTED_BINARY_BYTES,
  validateVersion,
  validatePlatform,
  getPlatform,
  getVendorPath,
  getCachePath,
  isExecutableRegularFile,
  resolveBinary,
  downloadBinary,
  ensureBinary,
  parseSha256Sums,
};
