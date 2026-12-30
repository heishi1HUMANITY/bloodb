"use strict";

const {
  downloadBinary,
  getCachePath,
  getPlatform,
  getVendorPath,
  isExecutableRegularFile,
} = require("../lib/binary.cjs");

async function main() {
  if (process.env.BLOODB_SKIP_DOWNLOAD === "1") {
    return;
  }

  const envBin = process.env.BLOODB_BIN;
  if (envBin !== undefined && envBin !== "") {
    if (!isExecutableRegularFile(envBin)) {
      throw new Error(`BLOODB_BIN is set but not an executable regular file: ${envBin}`);
    }
    return;
  }

  const platform = getPlatform();
  if (isExecutableRegularFile(getVendorPath(platform)) || isExecutableRegularFile(getCachePath(platform))) {
    return;
  }

  await downloadBinary({ platform });
}

main().catch((err) => {
  process.stderr.write(
    `[bloodb] postinstall failed: ${err && err.message ? err.message : String(err)}\n` +
      `[bloodb] Tips:\n` +
      `  - Supported prebuilt platforms: linux-x64 (glibc), linux-arm64 (glibc), darwin-arm64 (Apple Silicon)\n` +
      `  - Point to an existing binary with BLOODB_BIN=/path/to/bloodb\n` +
      `  - Or skip downloading during install with BLOODB_SKIP_DOWNLOAD=1\n`
  );
  process.exit(1);
});
