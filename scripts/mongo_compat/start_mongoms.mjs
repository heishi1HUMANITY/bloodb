import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { performance } from 'node:perf_hooks';
import { MongoBinary, MongoMemoryServer } from 'mongodb-memory-server';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '../..');
const DEFAULT_DOWNLOAD_DIR = path.join(REPO_ROOT, '.cache', 'mongo_compat', 'mongoms');

function dirSizeBytes(dir) {
  let total = 0;
  if (!fs.existsSync(dir)) return 0;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      total += dirSizeBytes(full);
    } else if (entry.isFile()) {
      total += fs.statSync(full).size;
    }
  }
  return total;
}

const downloadDir = process.env.MONGOMS_DOWNLOAD_DIR || DEFAULT_DOWNLOAD_DIR;
fs.mkdirSync(downloadDir, { recursive: true });
process.env.MONGOMS_DOWNLOAD_DIR = downloadDir;

const tStart = performance.now();
const mongod = await MongoMemoryServer.create({
  binary: { downloadDir },
});
const startupMs = Number((performance.now() - tStart).toFixed(3));

const uri = mongod.getUri();
const parsedUrl = new URL(uri);
const port = Number(mongod.instanceInfo?.port || parsedUrl.port);
const binaryPath =
  mongod.instanceInfo?.instance?.mongodProcess?.spawnfile ||
  mongod.instanceInfo?.instance?.binaryOpts?.systemBinary ||
  (await MongoBinary.getPath({ downloadDir }));
const binarySizeBytes = binaryPath && fs.existsSync(binaryPath) ? fs.statSync(binaryPath).size : 0;
const downloadCacheSizeBytes = dirSizeBytes(downloadDir);
const versionMatch = path.basename(binaryPath || '').match(/(\d+\.\d+\.\d+)/);
const mongoVersion =
  mongod.instanceInfo?.instance?.binaryOpts?.version ||
  (versionMatch ? versionMatch[1] : 'unknown');

const mongodPid = mongod.instanceInfo?.instance?.mongodProcess?.pid ?? null;

process.stdout.write(
  JSON.stringify({
    uri,
    port,
    mongodPid,
    binaryPath,
    binarySizeBytes,
    downloadCacheSizeBytes,
    startupMs,
    mongoVersion,
  }) + '\n'
);

let stopping = false;
async function shutdown() {
  if (stopping) return;
  stopping = true;
  const tStop = performance.now();
  try {
    await mongod.stop();
  } catch (err) {
    process.stderr.write(JSON.stringify({ stopError: String(err) }) + '\n');
  }
  const teardownMs = Number((performance.now() - tStop).toFixed(3));
  process.stderr.write(JSON.stringify({ teardownMs }) + '\n');
  process.exit(0);
}

process.stdin.resume();
process.stdin.on('end', shutdown);
process.stdin.on('close', shutdown);
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
