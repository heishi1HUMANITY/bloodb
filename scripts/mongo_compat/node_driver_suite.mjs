import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import { fileURLToPath } from 'node:url';
import {
  Binary,
  BSONRegExp,
  Decimal128,
  Double,
  Int32,
  Long,
  MaxKey,
  MinKey,
  MongoClient,
  ObjectId,
  Timestamp,
  UUID,
} from 'mongodb';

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

function toJsVal(val) {
  if (val && typeof val === 'object') {
    const bt = val._bsontype;
    if (bt === 'Int32' || bt === 'Double' || val instanceof Int32 || val instanceof Double) {
      return val.valueOf();
    }
    if (bt === 'Long' || val instanceof Long) {
      return val.toNumber();
    }
  }
  return val;
}

export function encodeBson(val) {
  if (val === null || val === undefined) return null;
  if (typeof val === 'boolean' || typeof val === 'string') return val;

  if (typeof val === 'number') {
    if (Number.isNaN(val)) return { $bsonType: 'double', value: 'NaN' };
    if (!Number.isFinite(val)) return { $bsonType: 'double', value: val > 0 ? 'Infinity' : '-Infinity' };
    if (Object.is(val, -0)) return { $bsonType: 'double', value: '-0.0' };
    if (Number.isInteger(val) && val >= -2147483648 && val <= 2147483647) {
      return { $bsonType: 'int', value: val };
    }
    return { $bsonType: 'double', value: val };
  }

  if (typeof val === 'bigint') {
    return { $bsonType: 'long', value: val.toString() };
  }

  if (val instanceof Date) {
    return { $bsonType: 'date', ms: val.getTime() };
  }

  if (Buffer.isBuffer(val) || val instanceof Uint8Array) {
    return {
      $bsonType: 'binData',
      subType: 0,
      base64: Buffer.from(val).toString('base64'),
    };
  }

  if (val && typeof val === 'object') {
    const bt = val._bsontype;
    if (bt === 'ObjectId' || val instanceof ObjectId) {
      return { $bsonType: 'objectId', oid: val.toHexString().toLowerCase() };
    }
    if (bt === 'UUID' || val instanceof UUID) {
      const bin = val.toBinary ? val.toBinary() : val;
      const buf = Buffer.from(bin.buffer || val.id);
      return { $bsonType: 'binData', subType: 4, base64: buf.toString('base64') };
    }
    if (bt === 'Binary' || val instanceof Binary) {
      const buf = Buffer.isBuffer(val.buffer) ? val.buffer : Buffer.from(val.buffer);
      return { $bsonType: 'binData', subType: Number(val.sub_type), base64: buf.toString('base64') };
    }
    if (bt === 'Decimal128' || val instanceof Decimal128) {
      return { $bsonType: 'decimal', value: val.toString() };
    }
    if (bt === 'Timestamp' || val instanceof Timestamp) {
      return { $bsonType: 'timestamp', t: Number(val.t ?? val.high ?? 0), i: Number(val.i ?? val.low ?? 0) };
    }
    if (bt === 'Long' || val instanceof Long) {
      return { $bsonType: 'long', value: val.toString() };
    }
    if (bt === 'Int32' || val instanceof Int32) {
      return { $bsonType: 'int', value: Number(val.valueOf()) };
    }
    if (bt === 'Double' || val instanceof Double) {
      const num = Number(val.valueOf());
      if (Number.isNaN(num)) return { $bsonType: 'double', value: 'NaN' };
      if (!Number.isFinite(num)) return { $bsonType: 'double', value: num > 0 ? 'Infinity' : '-Infinity' };
      if (Object.is(num, -0)) return { $bsonType: 'double', value: '-0.0' };
      return { $bsonType: 'double', value: num };
    }
    if (bt === 'BSONRegExp' || val instanceof BSONRegExp) {
      return {
        $bsonType: 'regex',
        pattern: val.pattern,
        options: (val.options || '').split('').sort().join(''),
      };
    }
    if (bt === 'MinKey' || val instanceof MinKey) {
      return { $bsonType: 'minKey' };
    }
    if (bt === 'MaxKey' || val instanceof MaxKey) {
      return { $bsonType: 'maxKey' };
    }
    if (Array.isArray(val)) {
      return val.map((item) => encodeBson(item));
    }
    const out = {};
    for (const [k, v] of Object.entries(val)) {
      if (v !== undefined) {
        out[k] = encodeBson(v);
      }
    }
    return out;
  }

  return String(val);
}

function extractError(err, { setupFailed = false } = {}) {
  const numOrNull = (v) => {
    const n = toJsVal(v);
    return typeof n === 'number' ? n : null;
  };
  let code = numOrNull(err?.code);
  const codeName = typeof err?.codeName === 'string' ? err.codeName : null;
  if (code === null && Array.isArray(err?.writeErrors) && err.writeErrors.length > 0) {
    const we = err.writeErrors[0];
    code = numOrNull(we?.code) ?? numOrNull(we?.err?.code);
  }
  const out = {
    code: setupFailed ? null : code,
    codeName,
    message: err?.message ? String(err.message) : String(err),
  };
  if (setupFailed) {
    out.setup_failed = true;
  }
  return out;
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

function isTransportOrTopologyError(err) {
  const name = String(err?.name || '');
  if (
    name === 'MongoNetworkTimeoutError' ||
    name === 'MongoServerSelectionError' ||
    name === 'MongoNetworkError' ||
    name === 'MongoTopologyClosedError'
  ) {
    return true;
  }
  const msg = String(err?.message || '');
  return err?.code == null && /timed out|Topology is closed|ECONNREFUSED|selection timed out/i.test(msg);
}

async function runSuite(uri, timeoutMs) {
  const t0 = performance.now();
  const makeClient = () =>
    new MongoClient(uri, {
      serverSelectionTimeoutMS: timeoutMs,
      connectTimeoutMS: timeoutMs,
      socketTimeoutMS: timeoutMs,
      promoteValues: false,
      promoteLongs: false,
      promoteBuffers: false,
    });

  let client = makeClient();
  const getClient = () => {
    if (!client) {
      client = makeClient();
    }
    return client;
  };

  async function resetClientIfTransportError(err) {
    if (isTransportOrTopologyError(err) && client) {
      const old = client;
      client = null;
      await old.close().catch(() => {});
    }
  }

  const dbNameFromUri = (() => {
    try {
      const u = new URL(uri);
      const p = u.pathname.replace(/^\//, '');
      return p || 'bloodb';
    } catch {
      return 'bloodb';
    }
  })();
  const getDb = () => getClient().db(dbNameFromUri);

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
      await resetClientIfTransportError(err);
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

  async function makeUnsupportedCase(id, category, setupFn, targetFn) {
    let ctx;
    try {
      ctx = await setupFn();
    } catch (setupErr) {
      await resetClientIfTransportError(setupErr);
      return {
        id,
        category,
        kind: 'unsupported_must_error',
        dynamic_fields: [],
        ok: false,
        result: null,
        error: extractError(setupErr, { setupFailed: true }),
      };
    }
    return makeCase(id, category, () => targetFn(ctx), { kind: 'unsupported_must_error' });
  }

  try {
    const cases = [];

    async function freshCol(name) {
      return getDb().collection(name);
    }

    // ---------------- CRUD ----------------
    cases.push(
      await makeCase(
        'insert_one_auto_id',
        'crud',
        async () => {
          const col = await freshCol('node_insert_auto');
          const res = await col.insertOne({ name: 'alice', n: 1 });
          const doc = await col.findOne({ _id: res.insertedId });
          return { insertedId: res.insertedId, doc };
        },
        { dynamicFields: ['insertedId', 'doc._id'] }
      )
    );

    cases.push(
      await makeCase('insert_one_custom_id', 'crud', async () => {
        const col = await freshCol('node_insert_custom');
        const res = await col.insertOne({ _id: 'custom-1', v: 42 });
        return { insertedId: res.insertedId, doc: await col.findOne({ _id: 'custom-1' }) };
      })
    );

    cases.push(
      await makeCase('insert_many_ordered_ok', 'crud', async () => {
        const col = await freshCol('node_insert_many_ok');
        const res = await col.insertMany(
          [
            { _id: 'm1', x: 1 },
            { _id: 'm2', x: 2 },
            { _id: 'm3', x: 3 },
          ],
          { ordered: true }
        );
        const docs = await col.find({}).sort({ _id: 1 }).toArray();
        return { insertedCount: res.insertedCount, docs };
      })
    );

    cases.push(
      await makeCase('insert_many_ordered_dup_key', 'crud', async () => {
        const col = await freshCol('node_insert_many_ord_dup');
        await col.insertOne({ _id: 'dup', x: 0 });
        let errorCode = null;
        let insertedCount = null;
        try {
          await col.insertMany(
            [
              { _id: 'o1', x: 1 },
              { _id: 'dup', x: 99 },
              { _id: 'o2', x: 2 },
            ],
            { ordered: true }
          );
        } catch (err) {
          if (isTransportOrTopologyError(err)) throw err;
          errorCode = extractError(err).code;
          insertedCount = err?.result?.insertedCount ?? null;
        }
        const docs = await col.find({}).sort({ _id: 1 }).toArray();
        return { errorCode, insertedCount, docs };
      })
    );

    cases.push(
      await makeCase('insert_many_unordered_dup_key', 'crud', async () => {
        const col = await freshCol('node_insert_many_unord_dup');
        await col.insertOne({ _id: 'dup', x: 0 });
        let errorCode = null;
        let insertedCount = null;
        try {
          await col.insertMany(
            [
              { _id: 'u1', x: 1 },
              { _id: 'dup', x: 99 },
              { _id: 'u2', x: 2 },
            ],
            { ordered: false }
          );
        } catch (err) {
          if (isTransportOrTopologyError(err)) throw err;
          errorCode = extractError(err).code;
          insertedCount = err?.result?.insertedCount ?? null;
        }
        const docs = await col.find({}).sort({ _id: 1 }).toArray();
        return { errorCode, insertedCount, docs };
      })
    );

    cases.push(
      await makeCase('find_one_and_filter_ops', 'crud', async () => {
        const col = await freshCol('node_filters');
        await col.insertMany([
          { _id: 'a', n: 10, tag: 'alpha', opt: true },
          { _id: 'b', n: 20, tag: 'beta' },
          { _id: 'c', n: 30, tag: 'alp-2', opt: false },
          { _id: 'd', n: 40, tag: 'gamma', opt: true },
        ]);
        return {
          one: await col.findOne({ _id: 'b' }),
          gt_lt: await col.find({ n: { $gt: 10, $lt: 40 } }).sort({ _id: 1 }).toArray(),
          gte_lte: await col.find({ n: { $gte: 20, $lte: 30 } }).sort({ _id: 1 }).toArray(),
          in_nin: await col.find({ tag: { $in: ['alpha', 'gamma', 'beta'], $nin: ['beta'] } }).sort({ _id: 1 }).toArray(),
          ne: await col.find({ tag: { $ne: 'beta' } }).sort({ _id: 1 }).toArray(),
          and_or: await col.find({ $and: [{ n: { $gte: 20 } }, { $or: [{ tag: 'beta' }, { opt: true }] }] }).sort({ _id: 1 }).toArray(),
          exists: await col.find({ opt: { $exists: true } }).sort({ _id: 1 }).toArray(),
          regex: await col.find({ tag: { $regex: '^alp' } }).sort({ _id: 1 }).toArray(),
        };
      })
    );

    cases.push(
      await makeCase('find_sort_skip_limit_projection', 'crud', async () => {
        const col = await freshCol('node_sort_proj');
        await col.insertMany([
          { _id: 1, name: 'n1', score: 10, secret: 'x' },
          { _id: 2, name: 'n2', score: 30, secret: 'x' },
          { _id: 3, name: 'n3', score: 20, secret: 'x' },
          { _id: 4, name: 'n4', score: 30, secret: 'x' },
          { _id: 5, name: 'n5', score: 5, secret: 'x' },
          { _id: 6, name: 'n6', score: 25, secret: 'x' },
        ]);
        const docs = await col
          .find({}, { projection: { name: 1, score: 1 } })
          .sort({ score: -1, _id: 1 })
          .skip(1)
          .limit(3)
          .toArray();
        return { docs };
      })
    );

    cases.push(
      await makeCase('find_cursor_get_more', 'crud', async () => {
        const col = await freshCol('node_get_more');
        await col.insertMany([1, 2, 3, 4, 5, 6, 7].map((i) => ({ _id: i, v: i * 10 })));
        const docs = await col.find({}).sort({ _id: 1 }).batchSize(2).toArray();
        return { count: docs.length, docs };
      })
    );

    cases.push(
      await makeCase('update_one_operators', 'crud', async () => {
        const col = await freshCol('node_upd_one');
        await col.insertOne({ _id: 'u1', cnt: 5, dropMe: 'bye', tags: ['a', 'b'] });
        const r1 = await col.updateOne(
          { _id: 'u1' },
          { $set: { status: 'ok' }, $inc: { cnt: 3 }, $unset: { dropMe: '' }, $push: { tags: 'c' } }
        );
        const r2 = await col.updateOne({ _id: 'u1' }, { $pull: { tags: 'b' } });
        return {
          matched: r1.matchedCount + r2.matchedCount,
          modified: r1.modifiedCount + r2.modifiedCount,
          doc: await col.findOne({ _id: 'u1' }),
        };
      })
    );

    cases.push(
      await makeCase('update_many', 'crud', async () => {
        const col = await freshCol('node_upd_many');
        await col.insertMany([
          { _id: 1, tag: 'a', v: 1 },
          { _id: 2, tag: 'a', v: 2 },
          { _id: 3, tag: 'b', v: 3 },
        ]);
        const r = await col.updateMany({ tag: 'a' }, { $inc: { v: 10 }, $set: { updated: true } });
        return {
          matched: r.matchedCount,
          modified: r.modifiedCount,
          docs: await col.find({}).sort({ _id: 1 }).toArray(),
        };
      })
    );

    cases.push(
      await makeCase('replace_one', 'crud', async () => {
        const col = await freshCol('node_replace_one');
        await col.insertOne({ _id: 'r1', old: 1, keep: 'no' });
        const r = await col.replaceOne({ _id: 'r1' }, { _id: 'r1', replaced: true });
        return {
          matched: r.matchedCount,
          modified: r.modifiedCount,
          doc: await col.findOne({ _id: 'r1' }),
        };
      })
    );

    cases.push(
      await makeCase('update_upsert_new_doc', 'crud', async () => {
        const col = await freshCol('node_upsert');
        const r = await col.updateOne({ _id: 'up1' }, { $set: { v: 7 } }, { upsert: true });
        return {
          matched: r.matchedCount,
          upsertedId: r.upsertedId,
          doc: await col.findOne({ _id: 'up1' }),
        };
      })
    );

    cases.push(
      await makeCase('delete_one', 'crud', async () => {
        const col = await freshCol('node_del_one');
        await col.insertMany([
          { _id: 1, k: 'd' },
          { _id: 2, k: 'd' },
        ]);
        const r = await col.deleteOne({ k: 'd' });
        return { deleted: r.deletedCount, remaining: await col.countDocuments({}) };
      })
    );

    cases.push(
      await makeCase('delete_many', 'crud', async () => {
        const col = await freshCol('node_del_many');
        await col.insertMany([
          { _id: 1, k: 'dm' },
          { _id: 2, k: 'dm' },
          { _id: 3, k: 'keep' },
        ]);
        const r = await col.deleteMany({ k: 'dm' });
        return { deleted: r.deletedCount, docs: await col.find({}).sort({ _id: 1 }).toArray() };
      })
    );

    cases.push(
      await makeCase('count_documents', 'crud', async () => {
        const col = await freshCol('node_count');
        await col.insertMany([
          { _id: 1, active: true },
          { _id: 2, active: false },
          { _id: 3, active: true },
        ]);
        return {
          all: await col.countDocuments({}),
          active: await col.countDocuments({ active: true }),
        };
      })
    );

    cases.push(
      await makeCase('distinct', 'crud', async () => {
        const col = await freshCol('node_distinct');
        await col.insertMany([
          { _id: 1, dept: 'eng', active: true },
          { _id: 2, dept: 'eng', active: false },
          { _id: 3, dept: 'sales', active: true },
          { _id: 4, dept: 'ops', active: false },
        ]);
        const all = (await col.distinct('dept')).map(toJsVal).sort();
        const active = (await col.distinct('dept', { active: true })).map(toJsVal).sort();
        return { all, active };
      })
    );

    cases.push(
      await makeCase('aggregate_pipeline', 'crud', async () => {
        const col = await freshCol('node_agg');
        await col.insertMany([
          { _id: 1, dept: 'hr', sal: 120 },
          { _id: 2, dept: 'sales', sal: 150 },
          { _id: 3, dept: 'eng', sal: 100 },
          { _id: 4, dept: 'eng', sal: 200 },
          { _id: 5, dept: 'eng', sal: 50 },
          { _id: 6, dept: 'ops', sal: 50 },
        ]);
        const rows = await col
          .aggregate([
            { $match: { sal: { $gte: 100 } } },
            { $group: { _id: '$dept', total: { $sum: '$sal' }, cnt: { $sum: 1 } } },
            { $sort: { total: -1, _id: 1 } },
            { $project: { _id: 1, total: 1 } },
            { $limit: 2 },
          ])
          .toArray();
        return { rows };
      })
    );

    cases.push(
      await makeCase('aggregate_lookup', 'crud', async () => {
        const users = await freshCol('node_lookup_users');
        const orders = await freshCol('node_lookup_orders');
        await users.insertMany([
          { _id: 'u1', name: 'Alice' },
          { _id: 'u2', name: 'Bob' },
        ]);
        await orders.insertMany([
          { _id: 'o1', uid: 'u1', amt: 10 },
          { _id: 'o2', uid: 'u2', amt: 20 },
        ]);
        const rows = await orders
          .aggregate([
            { $lookup: { from: 'node_lookup_users', localField: 'uid', foreignField: '_id', as: 'user' } },
            { $sort: { _id: 1 } },
          ])
          .toArray();
        return { rows };
      })
    );

    // ---------------- COMMANDS ----------------
    cases.push(
      await makeCase('find_one_and_update_after', 'commands', async () => {
        const col = await freshCol('node_fau');
        await col.insertOne({ _id: 'fau1', n: 10 });
        const doc = await col.findOneAndUpdate(
          { _id: 'fau1' },
          { $inc: { n: 5 } },
          { returnDocument: 'after' }
        );
        return { doc };
      })
    );

    cases.push(
      await makeCase('find_one_and_replace', 'commands', async () => {
        const col = await freshCol('node_far');
        await col.insertOne({ _id: 'far1', old: 1 });
        const doc = await col.findOneAndReplace(
          { _id: 'far1' },
          { _id: 'far1', fresh: true },
          { returnDocument: 'after' }
        );
        return { doc };
      })
    );

    cases.push(
      await makeCase('find_one_and_delete', 'commands', async () => {
        const col = await freshCol('node_fad');
        await col.insertOne({ _id: 'fad1', v: 123 });
        const doc = await col.findOneAndDelete({ _id: 'fad1' });
        return { doc, remaining: await col.countDocuments({}) };
      })
    );

    cases.push(
      await makeCase('create_list_drop_collection', 'commands', async () => {
        const db = getDb();
        const cname = 'node_ddl_col';
        try {
          await db.dropCollection(cname);
        } catch (err) {
          if (isTransportOrTopologyError(err)) throw err;
        }
        await db.createCollection(cname);
        const list1 = (await db.listCollections().toArray()).map((c) => c.name);
        await db.dropCollection(cname);
        const list2 = (await db.listCollections().toArray()).map((c) => c.name);
        return { afterCreate: list1.includes(cname), afterDrop: list2.includes(cname) };
      })
    );

    cases.push(
      await makeCase('create_list_drop_indexes', 'commands', async () => {
        const col = await freshCol('node_idx_col');
        await col.insertOne({ _id: 1, email: 'a@example.com' });
        await col.createIndex({ email: 1 }, { unique: true, name: 'idx_email' });
        const afterCreate = (await col.listIndexes().toArray()).map((i) => i.name).sort();
        await col.dropIndex('idx_email');
        const afterDrop = (await col.listIndexes().toArray()).map((i) => i.name).sort();
        return { afterCreate, afterDrop };
      })
    );

    cases.push(
      await makeCase('drop_database', 'commands', async () => {
        const db = getDb();
        await db.collection('node_dropdb_marker').insertOne({ _id: 1 });
        await db.dropDatabase();
        const cols = (await db.listCollections().toArray()).map((c) => c.name);
        return { collectionsAfterDrop: cols };
      })
    );

    // ---------------- BSON TYPES ----------------
    cases.push(
      await makeCase('objectid_roundtrip', 'bson_types', async () => {
        const col = await freshCol('node_oid');
        const oid = new ObjectId('656565656565656565656565');
        const ref = new ObjectId('aaaaaaaaaaaaaaaaaaaaaaaa');
        await col.insertOne({ _id: oid, ref });
        const doc = await col.findOne({ _id: oid });
        return { doc };
      })
    );

    cases.push(
      await makeCase('binary_subtypes_and_uuid', 'bson_types', async () => {
        const col = await freshCol('node_binary');
        const uuid = new UUID('12345678-1234-5678-1234-567812345678');
        await col.insertOne({
          _id: 'bin1',
          b0: new Binary(Buffer.from([1, 2, 3]), 0),
          buuid: uuid.toBinary(),
          buser: new Binary(Buffer.from('user'), 0x80),
        });
        const doc = await col.findOne({ _id: 'bin1' });
        return { doc };
      })
    );

    cases.push(
      await makeCase('date_decimal128_int64_roundtrip', 'bson_types', async () => {
        const col = await freshCol('node_types');
        await col.insertOne({
          _id: 't1',
          dt: new Date('2025-06-15T12:30:45.123Z'),
          dec: Decimal128.fromString('12345.6789012345'),
          i64: Long.fromString('9007199254740993'),
          i32: new Int32(42),
          dbl: new Double(3.5),
        });
        const doc = await col.findOne({ _id: 't1' });
        return { doc };
      })
    );

    cases.push(
      await makeCase('mixed_bson_sort_order', 'bson_types', async () => {
        const col = await freshCol('node_mixed_sort');
        await col.insertMany([
          { _id: 'date', v: new Date('2025-01-01T00:00:00Z') },
          { _id: 'bool', v: true },
          { _id: 'oid', v: new ObjectId('000000000000000000000001') },
          { _id: 'bin', v: new Binary(Buffer.from([1]), 0) },
          { _id: 'arr', v: [[1]] },
          { _id: 'obj', v: { a: 1 } },
          { _id: 'str', v: 'abc' },
          { _id: 'dbl', v: new Double(2.5) },
          { _id: 'int', v: new Int32(1) },
          { _id: 'null', v: null },
        ]);
        const docs = await col.find({}, { projection: { _id: 1 } }).sort({ v: 1, _id: 1 }).toArray();
        return { order: docs.map((d) => d._id) };
      })
    );

    cases.push(
      await makeCase('index_vs_collscan_equivalence', 'bson_types', async () => {
        const col = await freshCol('node_idx_equiv');
        await col.insertMany([
          { _id: 1, k: null },
          { _id: 2 },
          { _id: 3, k: new Int32(5) },
          { _id: 4, k: new Double(5.0) },
          { _id: 5, k: 'abc' },
          { _id: 6, k: [1, 10] },
          { _id: 7, k: 20 },
        ]);
        const runQueries = async () => ({
          eq_5: (await col.find({ k: 5 }).sort({ _id: 1 }).toArray()).map((d) => d._id),
          eq_null: (await col.find({ k: null }).sort({ _id: 1 }).toArray()).map((d) => d._id),
          gt_3: (await col.find({ k: { $gt: 3 } }).sort({ _id: 1 }).toArray()).map((d) => d._id),
          sort_asc: (await col.find({}).sort({ k: 1, _id: 1 }).toArray()).map((d) => d._id),
        });
        const collscan = await runQueries();
        await col.createIndex({ k: 1 });
        const ixscan = await runQueries();
        return {
          collscan,
          ixscan,
          equal: JSON.stringify(encodeBson(collscan)) === JSON.stringify(encodeBson(ixscan)),
        };
      })
    );

    // ---------------- MULTI_DB ----------------
    cases.push(
      await makeCase('arbitrary_db_isolation', 'multi_db', async () => {
        const cli = getClient();
        const db1 = cli.db('compat_node_db1');
        const db2 = cli.db('compat_node_db2');
        let db1Wrote = false;
        let db2Wrote = false;
        try {
          await db1.collection('items').insertOne({ _id: 'x', src: 'db1' });
          db1Wrote = true;
          await db2.collection('items').insertOne({ _id: 'x', src: 'db2' });
          db2Wrote = true;
          return {
            db1: await db1.collection('items').find({}).toArray(),
            db2: await db2.collection('items').find({}).toArray(),
          };
        } finally {
          if (db1Wrote) {
            await db1.dropDatabase().catch(() => {});
          }
          if (db2Wrote) {
            await db2.dropDatabase().catch(() => {});
          }
        }
      })
    );

    // ---------------- CONCURRENCY ----------------
    cases.push(
      await makeCase('concurrent_4_workers', 'concurrency', async () => {
        const col = await freshCol('node_concurrent');
        const workerCounts = await Promise.all(
          [0, 1, 2, 3].map(async (wid) => {
            for (let i = 0; i < 5; i++) {
              await col.insertOne({ _id: `w${wid}_${i}`, w: wid, i });
            }
            return col.countDocuments({ w: wid });
          })
        );
        const total = await col.countDocuments({});
        return { workerCounts, total };
      })
    );

    // ---------------- ERROR PARITY ----------------
    cases.push(
      await makeCase(
        'unknown_command_error',
        'error_parity',
        async () => getDb().command({ noSuchCommandXYZ: 1 }),
        { kind: 'error_parity' }
      )
    );

    // ---------------- UNSUPPORTED MUST ERROR ----------------
    cases.push(
      await makeUnsupportedCase(
        'unsupported_collation',
        'unsupported_errors',
        async () => {
          const col = await freshCol('node_unsup_collation');
          await col.insertOne({ _id: 1, a: 'x' });
          return col;
        },
        async (col) => col.find({ a: 'x' }, { collation: { locale: 'en' } }).toArray()
      )
    );

    cases.push(
      await makeUnsupportedCase(
        'unsupported_hint',
        'unsupported_errors',
        async () => {
          const col = await freshCol('node_unsup_hint');
          await col.insertOne({ _id: 1, a: 1 });
          return col;
        },
        async (col) => col.find({ a: 1 }).hint({ _id: 1 }).toArray()
      )
    );

    cases.push(
      await makeUnsupportedCase(
        'unsupported_array_filters',
        'unsupported_errors',
        async () => {
          const col = await freshCol('node_unsup_af');
          await col.insertOne({ _id: 'af1', arr: [1, 10] });
          return col;
        },
        async (col) => {
          const r = await col.updateOne(
            { _id: 'af1' },
            { $set: { 'arr.$[el]': 99 } },
            { arrayFilters: [{ el: { $gt: 5 } }] }
          );
          return r.modifiedCount;
        }
      )
    );

    cases.push(
      await makeCase(
        'unsupported_transaction_cmd',
        'unsupported_errors',
        async () => {
          const uuid = new UUID('12345678-1234-5678-1234-567812345678');
          return getDb().command({
            ping: 1,
            lsid: { id: uuid.toBinary() },
            txnNumber: Long.fromNumber(1),
            startTransaction: true,
            autocommit: false,
          });
        },
        { kind: 'unsupported_must_error' }
      )
    );

    cases.push(
      await makeUnsupportedCase(
        'unsupported_let',
        'unsupported_errors',
        async () => {
          const col = await freshCol('node_unsup_let');
          await col.insertOne({ _id: 1, v: 'x' });
          return col;
        },
        async (col) => col.find({ v: 'x' }, { let: { target: 'x' } }).toArray()
      )
    );

    cases.push(
      await makeUnsupportedCase(
        'unsupported_pipeline_update',
        'unsupported_errors',
        async () => {
          const col = await freshCol('node_unsup_pipe_upd');
          await col.insertOne({ _id: 'pu1', v: 1 });
          return col;
        },
        async (col) => {
          const r = await col.updateOne({ _id: 'pu1' }, [{ $set: { v: 2 } }]);
          return r.modifiedCount;
        }
      )
    );

    cases.push(
      await makeUnsupportedCase(
        'unsupported_capped_collection',
        'unsupported_errors',
        async () => {
          const db = getDb();
          try {
            await db.dropCollection('node_unsup_capped');
          } catch (err) {
            if (isTransportOrTopologyError(err)) throw err;
          }
          return db;
        },
        async (db) => {
          await db.createCollection('node_unsup_capped', { capped: true, size: 4096 });
          await db.dropCollection('node_unsup_capped');
          return { created: true };
        }
      )
    );

    cases.push(
      await makeUnsupportedCase(
        'unsupported_bypass_doc_validation',
        'unsupported_errors',
        async () => freshCol('node_unsup_bdv'),
        async (col) => {
          const r = await col.insertOne({ _id: 'bdv1', v: 1 }, { bypassDocumentValidation: true });
          return r.insertedId;
        }
      )
    );

    cases.push(
      await makeUnsupportedCase(
        'unsupported_agg_out',
        'unsupported_errors',
        async () => {
          const col = await freshCol('node_unsup_out');
          await col.insertOne({ _id: 1, v: 10 });
          return col;
        },
        async (col) => {
          const out = await col.aggregate([{ $out: 'node_unsup_out_dst' }]).toArray();
          try {
            await getDb().dropCollection('node_unsup_out_dst');
          } catch (err) {
            if (isTransportOrTopologyError(err)) throw err;
          }
          return { count: out.length };
        }
      )
    );

    cases.push(
      await makeUnsupportedCase(
        'unsupported_agg_merge',
        'unsupported_errors',
        async () => {
          const col = await freshCol('node_unsup_merge');
          await col.insertOne({ _id: 1, v: 10 });
          return col;
        },
        async (col) => {
          const out = await col.aggregate([{ $merge: { into: 'node_unsup_merge_dst' } }]).toArray();
          try {
            await getDb().dropCollection('node_unsup_merge_dst');
          } catch (err) {
            if (isTransportOrTopologyError(err)) throw err;
          }
          return { count: out.length };
        }
      )
    );

    const elapsed_ms = Number((performance.now() - t0).toFixed(3));
    return {
      suite: 'node_driver',
      driver_version: getPkgVersion('mongodb'),
      elapsed_ms,
      cases,
    };
  } finally {
    if (client) {
      await client.close().catch(() => {});
    }
  }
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
