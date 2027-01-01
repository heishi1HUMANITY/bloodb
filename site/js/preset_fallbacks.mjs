// Pre-executed Plan C static fallback snapshots for all 6 curated Playground presets.
// Generated directly by running site/js/presets.mjs against bloodb.wasm (deterministic mode).
// Used automatically when WebAssembly/Web Workers are unavailable or bloodb.wasm fails to load.

export const PRESET_FALLBACK_STEPS = {
  "crud": [
    {
      "action": "insertMany",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"insertedCount\":4,\"insertedIds\":[\"t1\",\"t2\",\"t3\",\"t4\"],\"lsn\":1}}"
    },
    {
      "action": "updateOne",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"matchedCount\":1,\"modifiedCount\":1,\"lsn\":2}}"
    },
    {
      "action": "deleteOne",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"deletedCount\":1,\"lsn\":3}}"
    },
    {
      "action": "find",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"documents\":[{\"_id\":\"t2\",\"title\":\"Verify B-tree parity\",\"area\":\"engine\",\"points\":8,\"done\":true},{\"_id\":\"t1\",\"title\":\"Ship WASM Playground\",\"area\":\"web\",\"points\":7,\"done\":true},{\"_id\":\"t3\",\"title\":\"Audit WCAG 2.2 AA contrast\",\"area\":\"web\",\"points\":3,\"done\":false}],\"hasMore\":false,\"plan\":\"COLLSCAN\",\"stats\":{\"plan\":\"COLLSCAN\",\"keysExamined\":0,\"docsExamined\":3,\"nReturned\":3,\"elapsedUs\":0}}}"
    },
    {
      "action": "countDocuments",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"count\":2,\"plan\":\"COLLSCAN\"}}"
    }
  ],
  "aggregation": [
    {
      "action": "insertMany",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"insertedCount\":2,\"insertedIds\":[\"db\",\"search\"],\"lsn\":1}}"
    },
    {
      "action": "insertMany",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"insertedCount\":3,\"insertedIds\":[\"o1\",\"o2\",\"o3\"],\"lsn\":2}}"
    },
    {
      "action": "aggregate",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"documents\":[{\"topCategories\":[{\"revenue\":300,\"avgPrice\":150.0,\"lineItems\":2,\"skus\":[\"BPAG\",\"BW4L\"],\"category\":\"db\"},{\"revenue\":240,\"avgPrice\":120.0,\"lineItems\":2,\"skus\":[\"BM25\",\"NSW64\"],\"category\":\"search\"}],\"totals\":[{\"categoryCount\":2}]}],\"plan\":\"COLLSCAN\",\"hasMore\":false}}"
    }
  ],
  "indexes": [
    {
      "action": "insertMany",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"insertedCount\":4,\"insertedIds\":[\"e1\",\"e2\",\"e3\",\"e4\"],\"lsn\":1}}"
    },
    {
      "action": "createIndex",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"created\":\"idx_service_latency\",\"lsn\":2}}"
    },
    {
      "action": "createIndex",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"created\":\"idx_trace_unique\",\"lsn\":3}}"
    },
    {
      "action": "listIndexes",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"indexes\":[{\"name\":\"_id_\",\"key\":{\"_id\":1},\"unique\":true,\"sparse\":false,\"type\":\"btree\"},{\"name\":\"idx_service_latency\",\"key\":{\"service\":1,\"latencyMs\":-1},\"unique\":false,\"sparse\":false,\"type\":\"btree\"},{\"name\":\"idx_trace_unique\",\"key\":{\"traceId\":1},\"unique\":true,\"sparse\":false,\"type\":\"btree\"}],\"collectionExists\":true}}"
    },
    {
      "action": "explain",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"plan\":\"IXSCAN(idx_service_latency)\",\"keysExamined\":2,\"docsExamined\":2,\"nReturned\":2,\"elapsedUs\":0}}"
    },
    {
      "action": "find",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"documents\":[{\"_id\":\"e2\",\"traceId\":\"tr-102\",\"service\":\"api\",\"latencyMs\":82,\"status\":200},{\"_id\":\"e3\",\"traceId\":\"tr-103\",\"service\":\"api\",\"latencyMs\":41,\"status\":500}],\"hasMore\":false,\"plan\":\"IXSCAN(idx_service_latency)\",\"stats\":{\"plan\":\"IXSCAN(idx_service_latency)\",\"keysExamined\":2,\"docsExamined\":2,\"nReturned\":2,\"elapsedUs\":0}}}"
    }
  ],
  "text_search": [
    {
      "action": "insertMany",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"insertedCount\":4,\"insertedIds\":[\"a1\",\"a2\",\"a3\",\"a4\"],\"lsn\":1}}"
    },
    {
      "action": "createTextIndex",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"created\":\"txt_articles\",\"type\":\"text\",\"lsn\":2}}"
    },
    {
      "action": "find",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"documents\":[{\"_id\":\"a1\",\"title\":\"BlooDB WebAssembly 全文検索エンジン\",\"lang\":\"ja+en\",\"score\":4.301252168245151},{\"_id\":\"a4\",\"title\":\"日本語の全文検索ベンチマーク\",\"lang\":\"ja+en\",\"score\":2.672577680308372},{\"_id\":\"a2\",\"title\":\"Zero-Dependency MongoDB Wire Testing\",\"lang\":\"en\",\"score\":0.973911897932062}],\"hasMore\":false,\"plan\":\"TEXT_BM25(txt_articles)\",\"stats\":{\"plan\":\"TEXT_BM25(txt_articles)\",\"keysExamined\":3,\"docsExamined\":3,\"nReturned\":3,\"elapsedUs\":0}}}"
    }
  ],
  "vector_search": [
    {
      "action": "insertMany",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"insertedCount\":4,\"insertedIds\":[\"v_db\",\"v_wasm\",\"v_bm25\",\"v_tls\"],\"lsn\":1}}"
    },
    {
      "action": "createVectorIndex",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"created\":\"vec_embedding_64d\",\"type\":\"vector\",\"lsn\":2}}"
    },
    {
      "action": "vectorSearch",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"documents\":[{\"_id\":\"v_db\",\"topic\":\"Slotted Pages & WAL\",\"category\":\"storage\",\"embedding\":[0.9022,0.944,0.9671,0.9669,0.9434,0.9013,0.849,0.7969,0.7554,0.7327,0.7334,0.7573,0.7996,0.852,0.904,0.9452,0.1975,0.1964,0.1721,0.1295,0.077,0.0251,-0.0159,-0.0377,-0.0361,-0.0114,0.0315,0.084,0.1358,0.1765,0.1979,0.1959,0.1708,0.1276,0.075,0.0233,-0.0171,-0.0381,-0.0356,-0.0101,0.0333,0.0861,0.1376,0.1776,0.1983,0.1953,0.1694,0.1258,0.0729,0.0215,-0.0182,-0.0384,-0.0351,-0.0088,0.0352,0.0881,0.1393,0.1788,0.1986,0.1948,0.1681,0.1239,0.0709,0.0198],\"similarity\":0.9997679641572645},{\"_id\":\"v_wasm\",\"topic\":\"WebAssembly MemFs Runtime\",\"category\":\"storage\",\"embedding\":[0.944,0.9671,0.9669,0.9434,0.9013,0.849,0.7969,0.7554,0.7327,0.7334,0.7573,0.7996,0.852,0.904,0.9452,0.9675,0.1964,0.1721,0.1295,0.077,0.0251,-0.0159,-0.0377,-0.0361,-0.0114,0.0315,0.084,0.1358,0.1765,0.1979,0.1959,0.1708,0.1276,0.075,0.0233,-0.0171,-0.0381,-0.0356,-0.0101,0.0333,0.0861,0.1376,0.1776,0.1983,0.1953,0.1694,0.1258,0.0729,0.0215,-0.0182,-0.0384,-0.0351,-0.0088,0.0352,0.0881,0.1393,0.1788,0.1986,0.1948,0.1681,0.1239,0.0709,0.0198,-0.0194],\"similarity\":0.9979523263979233},{\"_id\":\"v_bm25\",\"topic\":\"EN/JA BM25 Tokenizer\",\"category\":\"search\",\"embedding\":[0.1322,0.174,0.1971,0.1969,0.1734,0.1313,0.079,0.0269,-0.0146,-0.0373,-0.0366,-0.0127,0.0296,0.082,0.134,0.1752,0.9675,0.9664,0.9421,0.8995,0.847,0.7951,0.7541,0.7323,0.7339,0.7586,0.8015,0.854,0.9058,0.9465,0.9679,0.9659,0.1708,0.1276,0.075,0.0233,-0.0171,-0.0381,-0.0356,-0.0101,0.0333,0.0861,0.1376,0.1776,0.1983,0.1953,0.1694,0.1258,0.0729,0.0215,-0.0182,-0.0384,-0.0351,-0.0088,0.0352,0.0881,0.1393,0.1788,0.1986,0.1948,0.1681,0.1239,0.0709,0.0198],\"similarity\":0.2520434139056404}],\"plan\":\"VECTOR_SEARCH\"}}"
    }
  ],
  "bson_ejson": [
    {
      "action": "insertMany",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"insertedCount\":3,\"insertedIds\":[{\"$oid\":\"507f1f77bcf86cd799439011\"},{\"$oid\":\"507f1f77bcf86cd799439012\"},{\"$oid\":\"507f1f77bcf86cd799439013\"}],\"lsn\":1}}"
    },
    {
      "action": "find",
      "status": 200,
      "ok": true,
      "preExecuted": true,
      "bodyText": "{\"ok\":true,\"result\":{\"documents\":[{\"_id\":{\"$oid\":\"507f1f77bcf86cd799439012\"},\"account\":\"settlement-jpy\",\"amount\":{\"$numberDecimal\":\"48500\"},\"recordedAt\":{\"$date\":1767142800000},\"correlationId\":{\"$binary\":{\"base64\":\"EBESExQVFhcYGRobHB0eHw==\",\"subType\":\"04\"}}},{\"_id\":{\"$oid\":\"507f1f77bcf86cd799439011\"},\"account\":\"treasury-usd\",\"amount\":{\"$numberDecimal\":\"1249.95\"},\"recordedAt\":{\"$date\":1767139200000},\"correlationId\":{\"$binary\":{\"base64\":\"AQIDBAUGBwgJCgsMDQ4PEA==\",\"subType\":\"04\"}}}],\"hasMore\":false,\"plan\":\"COLLSCAN\",\"stats\":{\"plan\":\"COLLSCAN\",\"keysExamined\":0,\"docsExamined\":3,\"nReturned\":2,\"elapsedUs\":0}}}"
    }
  ]
};
