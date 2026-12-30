import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import { fileURLToPath } from 'node:url';
import mongoose from 'mongoose';
import { encodeBson } from './node_driver_suite.mjs';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

function getPkgVersion(pkgName) {
  try {
    const p = path.join(__dirname, 'node_modules', pkgName, 'package.json');
    return JSON.parse(fs.readFileSync(p, 'utf8')).version || 'unknown';
  } catch {
    return 'unknown';
  }
}

function extractError(err) {
  let code = typeof err?.code === 'number' ? err.code : null;
  const codeName = typeof err?.codeName === 'string' ? err.codeName : null;
  if (code === null && typeof err?.cause?.code === 'number') {
    code = err.cause.code;
  }
  return {
    code,
    codeName,
    message: err?.message ? String(err.message) : String(err),
  };
}

async function makeCase(id, category, fn, { kind = 'parity', dynamicFields = [] } = {}) {
  try {
    const raw = await fn();
    return {
      id,
      category,
      kind,
      dynamic_fields: dynamicFields,
      ok: true,
      result: encodeBson(raw),
      error: null,
    };
  } catch (err) {
    return {
      id,
      category,
      kind,
      dynamic_fields: dynamicFields,
      ok: false,
      result: null,
      error: extractError(err),
    };
  }
}

function parseArgs(argv) {
  let uri = process.env.MONGODB_URI || '';
  let timeoutMs = 2000;
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === '--uri' && i + 1 < argv.length) {
      uri = argv[++i];
    } else if (argv[i] === '--timeout-ms' && i + 1 < argv.length) {
      timeoutMs = Number(argv[++i]) || 2000;
    }
  }
  return { uri, timeoutMs };
}

function normalizeMongooseUri(rawUri) {
  try {
    const u = new URL(rawUri);
    const pathname = u.pathname.replace(/^\//, '');
    if (!pathname) {
      u.pathname = '/compat_mongoose_app';
    }
    return u.toString();
  } catch {
    return rawUri;
  }
}

const UserSchema = new mongoose.Schema(
  {
    name: { type: String, required: true },
    email: { type: String, required: true, unique: true },
    role: { type: String, enum: ['admin', 'member'], default: 'member' },
  },
  { timestamps: true, versionKey: false }
);

const TaskSchema = new mongoose.Schema(
  {
    title: { type: String, required: true },
    status: { type: String, enum: ['todo', 'doing', 'done'], default: 'todo' },
    priority: { type: Number, default: 1 },
    owner: { type: mongoose.Schema.Types.ObjectId, ref: 'User', required: true },
  },
  { timestamps: true, versionKey: false }
);

async function runSuite(rawUri, timeoutMs) {
  const t0 = performance.now();
  const uri = normalizeMongooseUri(rawUri);
  const conn = mongoose.createConnection();
  const User = conn.model('User', UserSchema);
  const Task = conn.model('Task', TaskSchema);
  const cases = [];

  let connected = false;
  let connectErr = null;
  try {
    await conn.openUri(uri, {
      serverSelectionTimeoutMS: timeoutMs,
      connectTimeoutMS: timeoutMs,
      socketTimeoutMS: timeoutMs,
    });
    connected = true;
  } catch (err) {
    connectErr = err;
  }

  const ensureConnected = () => {
    if (!connected) {
      throw connectErr || new Error('Mongoose failed to connect');
    }
  };

  let aliceId = null;
  let bobId = null;

  try {
    cases.push(
      await makeCase(
        'sync_indexes_and_create_users',
        'mongoose_app',
        async () => {
          ensureConnected();
          await conn.dropDatabase().catch(() => {});
          await User.syncIndexes();
          await Task.syncIndexes();
          const alice = await User.create({ name: 'Alice', email: 'alice@example.com', role: 'admin' });
          const bob = await User.create({ name: 'Bob', email: 'bob@example.com' });
          aliceId = alice._id;
          bobId = bob._id;
          const users = await User.find({}).sort({ email: 1 }).lean();
          return { users };
        },
        { dynamicFields: ['users._id', 'users.createdAt', 'users.updatedAt'] }
      )
    );

    cases.push(
      await makeCase(
        'unique_email_duplicate_rejected',
        'mongoose_app',
        async () => {
          ensureConnected();
          return User.create({ name: 'Alice2', email: 'alice@example.com' });
        },
        { kind: 'error_parity' }
      )
    );

    cases.push(
      await makeCase('schema_validation_rejects_invalid_enum', 'mongoose_app', async () => {
        ensureConnected();
        let validationFailed = false;
        try {
          await User.create({ name: 'Bad', email: 'bad@example.com', role: 'superuser' });
        } catch (err) {
          validationFailed = err?.name === 'ValidationError';
        }
        const count = await User.countDocuments({});
        return { validationFailed, userCountAfter: count };
      })
    );

    cases.push(
      await makeCase(
        'create_tasks_with_owner_ref',
        'mongoose_app',
        async () => {
          ensureConnected();
          if (!aliceId || !bobId) throw new Error('Users not initialized');
          await Task.create([
            { title: 'Write spec', status: 'done', priority: 1, owner: aliceId },
            { title: 'Build wire', status: 'doing', priority: 2, owner: aliceId },
            { title: 'Run tests', status: 'todo', priority: 3, owner: bobId },
            { title: 'Ship release', status: 'done', priority: 4, owner: bobId },
          ]);
          const tasks = await Task.find({}).sort({ priority: 1 }).lean();
          return { tasks };
        },
        { dynamicFields: ['tasks._id', 'tasks.owner', 'tasks.createdAt', 'tasks.updatedAt'] }
      )
    );

    cases.push(
      await makeCase(
        'find_and_populate_owner',
        'mongoose_app',
        async () => {
          ensureConnected();
          const tasks = await Task.find({}).populate('owner').sort({ priority: 1 }).lean();
          return { tasks };
        },
        {
          dynamicFields: [
            'tasks._id',
            'tasks.createdAt',
            'tasks.updatedAt',
            'tasks.owner._id',
            'tasks.owner.createdAt',
            'tasks.owner.updatedAt',
          ],
        }
      )
    );

    cases.push(
      await makeCase('filter_sort_paginate_tasks', 'mongoose_app', async () => {
        ensureConnected();
        const rows = await Task.find({ status: { $in: ['todo', 'doing', 'done'] } }, { title: 1, status: 1, priority: 1, _id: 0 })
          .sort({ priority: -1 })
          .skip(1)
          .limit(2)
          .lean();
        return { rows };
      })
    );

    cases.push(
      await makeCase(
        'find_by_id_and_update_new',
        'mongoose_app',
        async () => {
          ensureConnected();
          const target = await Task.findOne({ title: 'Build wire' }).lean();
          if (!target) throw new Error('Target task not found');
          const updated = await Task.findByIdAndUpdate(
            target._id,
            { $set: { status: 'done' }, $inc: { priority: 10 } },
            { returnDocument: 'after', lean: true }
          );
          return { updated };
        },
        { dynamicFields: ['updated._id', 'updated.owner', 'updated.createdAt', 'updated.updatedAt'] }
      )
    );

    cases.push(
      await makeCase(
        'find_one_and_update_upsert',
        'mongoose_app',
        async () => {
          ensureConnected();
          if (!bobId) throw new Error('Bob not initialized');
          const up = await Task.findOneAndUpdate(
            { title: 'Upserted task' },
            { $set: { status: 'todo', priority: 5, owner: bobId } },
            { upsert: true, returnDocument: 'after', lean: true }
          );
          return { upserted: up };
        },
        { dynamicFields: ['upserted._id', 'upserted.owner', 'upserted.createdAt', 'upserted.updatedAt'] }
      )
    );

    cases.push(
      await makeCase(
        'find_one_and_delete',
        'mongoose_app',
        async () => {
          ensureConnected();
          const deleted = await Task.findOneAndDelete({ title: 'Upserted task' }).lean();
          return { deleted, totalAfter: await Task.countDocuments({}) };
        },
        { dynamicFields: ['deleted._id', 'deleted.owner', 'deleted.createdAt', 'deleted.updatedAt'] }
      )
    );

    cases.push(
      await makeCase('count_documents_by_status', 'mongoose_app', async () => {
        ensureConnected();
        return {
          todo: await Task.countDocuments({ status: 'todo' }),
          done: await Task.countDocuments({ status: 'done' }),
          total: await Task.countDocuments({}),
        };
      })
    );

    cases.push(
      await makeCase('aggregate_tasks_per_user', 'mongoose_app', async () => {
        ensureConnected();
        const agg = await Task.aggregate([
          { $lookup: { from: 'users', localField: 'owner', foreignField: '_id', as: 'ownerDoc' } },
          { $unwind: '$ownerDoc' },
          { $group: { _id: '$ownerDoc.email', count: { $sum: 1 }, totalPriority: { $sum: '$priority' } } },
          { $sort: { _id: 1 } },
        ]);
        return { agg };
      })
    );

    cases.push(
      await makeCase('delete_many_completed', 'mongoose_app', async () => {
        ensureConnected();
        const res = await Task.deleteMany({ status: 'done' });
        const remaining = await Task.find({}, { title: 1, status: 1, _id: 0 }).sort({ priority: 1 }).lean();
        return { deletedCount: res.deletedCount, remaining };
      })
    );

    cases.push(
      await makeCase('drop_database_cleanup', 'mongoose_app', async () => {
        ensureConnected();
        await conn.dropDatabase();
        const cols = (await conn.db.listCollections().toArray()).map((c) => c.name);
        return { collectionsAfterDrop: cols };
      })
    );
  } finally {
    await conn.close().catch(() => {});
  }

  const elapsed_ms = Number((performance.now() - t0).toFixed(3));
  return {
    suite: 'mongoose_app',
    driver_version: getPkgVersion('mongoose'),
    elapsed_ms,
    cases,
  };
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === __filename;
if (isMain) {
  const { uri, timeoutMs } = parseArgs(process.argv);
  if (!uri) {
    console.error('Error: --uri or MONGODB_URI is required');
    process.exit(2);
  }
  const report = await runSuite(uri, timeoutMs);
  process.stdout.write(JSON.stringify(report) + '\n');
}
