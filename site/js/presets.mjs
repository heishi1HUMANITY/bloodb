// Curated BlooDB Browser Playground presets (all 6 required by Issue #25).
// Each preset is a sequence of JSON RPC commands executed live in bloodb.wasm.

function make64dVec(clusterIndex, phaseOffset = 0) {
  const out = [];
  for (let i = 0; i < 64; i += 1) {
    const band = Math.floor(i / 16);
    const base = band === clusterIndex ? 0.85 : 0.08;
    const wave = Math.sin((i + 1 + phaseOffset) * 0.45) * 0.12;
    out.push(Number((base + wave).toFixed(4)));
  }
  return out;
}

export const PLAYGROUND_PRESETS = [
  {
    id: "crud",
    label: "CRUD",
    shortDesc: "Insert, filter, sort, update ($inc/$set), delete, and count documents.",
    commands: [
      {
        action: "insertMany",
        collection: "tasks",
        documents: [
          { _id: "t1", title: "Ship WASM Playground", area: "web", points: 5, done: false },
          { _id: "t2", title: "Verify B-tree parity", area: "engine", points: 8, done: true },
          { _id: "t3", title: "Audit WCAG 2.2 AA contrast", area: "web", points: 3, done: false },
          { _id: "t4", title: "Bench OP_MSG throughput", area: "wire", points: 5, done: true },
        ],
      },
      {
        action: "updateOne",
        collection: "tasks",
        filter: { _id: "t1" },
        update: { $set: { done: true }, $inc: { points: 2 } },
      },
      {
        action: "deleteOne",
        collection: "tasks",
        filter: { _id: "t4" },
      },
      {
        action: "find",
        collection: "tasks",
        filter: { points: { $gte: 3 } },
        sort: { points: -1, _id: 1 },
      },
      {
        action: "countDocuments",
        collection: "tasks",
        filter: { done: true },
      },
    ],
  },
  {
    id: "aggregation",
    label: "12-Stage Aggregation",
    shortDesc: "Runs all 12 stages ($match, $addFields, $unwind, $lookup, $group, $project, $unset, $sort, $facet, $skip, $limit, $count).",
    commands: [
      {
        action: "insertMany",
        collection: "categories",
        documents: [
          { _id: "db", label: "Database Core" },
          { _id: "search", label: "Hybrid Search" },
        ],
      },
      {
        action: "insertMany",
        collection: "orders",
        documents: [
          {
            _id: "o1",
            status: "paid",
            items: [
              { catId: "db", sku: "BPAG", price: 120 },
              { catId: "search", sku: "BM25", price: 90 },
            ],
          },
          {
            _id: "o2",
            status: "paid",
            items: [
              { catId: "db", sku: "BW4L", price: 180 },
              { catId: "search", sku: "NSW64", price: 150 },
            ],
          },
          {
            _id: "o3",
            status: "cancelled",
            items: [{ catId: "db", sku: "VOID", price: 999 }],
          },
        ],
      },
      {
        action: "aggregate",
        collection: "orders",
        pipeline: [
          { $match: { status: "paid" } },
          { $addFields: { channel: "direct" } },
          { $unwind: "$items" },
          {
            $lookup: {
              from: "categories",
              localField: "items.catId",
              foreignField: "_id",
              as: "catInfo",
            },
          },
          {
            $group: {
              _id: "$items.catId",
              revenue: { $sum: "$items.price" },
              avgPrice: { $avg: "$items.price" },
              lineItems: { $sum: 1 },
              skus: { $push: "$items.sku" },
            },
          },
          {
            $project: {
              category: "$_id",
              revenue: 1,
              avgPrice: 1,
              lineItems: 1,
              skus: 1,
              tempFlag: "$lineItems",
              _id: 0,
            },
          },
          { $unset: "tempFlag" },
          { $sort: { revenue: -1, category: 1 } },
          {
            $facet: {
              topCategories: [{ $skip: 0 }, { $limit: 3 }],
              totals: [{ $count: "categoryCount" }],
            },
          },
        ],
      },
    ],
  },
  {
    id: "indexes",
    label: "Indexes + explain",
    shortDesc: "Creates compound & unique B-tree indexes, inspects listIndexes, and verifies IXSCAN with explain.",
    commands: [
      {
        action: "insertMany",
        collection: "events",
        documents: [
          { _id: "e1", traceId: "tr-101", service: "api", latencyMs: 14, status: 200 },
          { _id: "e2", traceId: "tr-102", service: "api", latencyMs: 82, status: 200 },
          { _id: "e3", traceId: "tr-103", service: "api", latencyMs: 41, status: 500 },
          { _id: "e4", traceId: "tr-104", service: "worker", latencyMs: 120, status: 200 },
        ],
      },
      {
        action: "createIndex",
        collection: "events",
        key: { service: 1, latencyMs: -1 },
        name: "idx_service_latency",
      },
      {
        action: "createIndex",
        collection: "events",
        key: { traceId: 1 },
        name: "idx_trace_unique",
        unique: true,
      },
      {
        action: "listIndexes",
        collection: "events",
      },
      {
        action: "explain",
        collection: "events",
        filter: { service: "api", latencyMs: { $gte: 20 } },
        sort: { latencyMs: -1 },
      },
      {
        action: "find",
        collection: "events",
        filter: { service: "api", latencyMs: { $gte: 20 } },
        sort: { latencyMs: -1 },
      },
    ],
  },
  {
    id: "text_search",
    label: "EN/JA BM25 Full-Text",
    shortDesc: "Okapi BM25 ranking with NFKC normalization and CJK unigram + bigram tokenization.",
    commands: [
      {
        action: "insertMany",
        collection: "articles",
        documents: [
          {
            _id: "a1",
            lang: "ja+en",
            title: "BlooDB WebAssembly 全文検索エンジン",
            body: "純粋な安全なBloodで書かれた日本語BM25全文検索とWebAssembly実行環境。",
          },
          {
            _id: "a2",
            lang: "en",
            title: "Zero-Dependency MongoDB Wire Testing",
            body: "Run fast in-memory integration tests with WebAssembly or a standalone binary.",
          },
          {
            _id: "a3",
            lang: "ja",
            title: "クラッシュ安全なストレージ設計",
            body: "BPAGスロットページとBW4Lライトアヘッドログによる耐久性。",
          },
          {
            _id: "a4",
            lang: "ja+en",
            title: "日本語の全文検索ベンチマーク",
            body: "NFKC正規化とCJKバイグラムを用いたOkapi BM25スコアリング。",
          },
        ],
      },
      {
        action: "createTextIndex",
        collection: "articles",
        key: { title: "text", body: "text" },
        weights: { title: 2.0, body: 1.0 },
        name: "txt_articles",
      },
      {
        action: "find",
        collection: "articles",
        filter: { $text: { $search: "全文検索 WebAssembly" } },
        projection: { title: 1, lang: 1, score: { $meta: "textScore" } },
        sort: { score: { $meta: "textScore" } },
      },
    ],
  },
  {
    id: "vector_search",
    label: "64d Vector Search",
    shortDesc: "Creates a 64-dimensional cosine vector index and ranks nearest neighbors with vectorSearch.",
    commands: [
      {
        action: "insertMany",
        collection: "embeddings",
        documents: [
          { _id: "v_db", topic: "Slotted Pages & WAL", category: "storage", embedding: make64dVec(0, 0) },
          { _id: "v_wasm", topic: "WebAssembly MemFs Runtime", category: "storage", embedding: make64dVec(0, 1) },
          { _id: "v_bm25", topic: "EN/JA BM25 Tokenizer", category: "search", embedding: make64dVec(1, 0) },
          { _id: "v_tls", topic: "TLS 1.3 & RBAC Auth", category: "security", embedding: make64dVec(2, 0) },
        ],
      },
      {
        action: "createVectorIndex",
        collection: "embeddings",
        path: "embedding",
        dimensions: 64,
        metric: "cosine",
        name: "vec_embedding_64d",
      },
      {
        action: "vectorSearch",
        collection: "embeddings",
        index: "vec_embedding_64d",
        queryVector: make64dVec(0, 0.25),
        limit: 3,
        scoreField: "similarity",
      },
    ],
  },
  {
    id: "bson_ejson",
    label: "BSON / Extended JSON",
    shortDesc: "Stores & queries ObjectId, DateTime, IEEE 754-2008 BID Decimal128, and Binary UUID (subtype 04).",
    commands: [
      {
        action: "insertMany",
        collection: "ledger",
        documents: [
          {
            _id: { $oid: "507f1f77bcf86cd799439011" },
            account: "treasury-usd",
            amount: { $numberDecimal: "1249.95" },
            recordedAt: { $date: 1767139200000 },
            correlationId: { $binary: { base64: "AQIDBAUGBwgJCgsMDQ4PEA==", subType: "04" } },
          },
          {
            _id: { $oid: "507f1f77bcf86cd799439012" },
            account: "settlement-jpy",
            amount: { $numberDecimal: "48500.00" },
            recordedAt: { $date: 1767142800000 },
            correlationId: { $binary: { base64: "EBESExQVFhcYGRobHB0eHw==", subType: "04" } },
          },
          {
            _id: { $oid: "507f1f77bcf86cd799439013" },
            account: "fee-reserve",
            amount: { $numberDecimal: "19.50" },
            recordedAt: { $date: 1767146400000 },
            correlationId: { $binary: { base64: "ICEiIyQlJicoKSorLC0uLw==", subType: "04" } },
          },
        ],
      },
      {
        action: "find",
        collection: "ledger",
        filter: { amount: { $gte: { $numberDecimal: "100.00" } } },
        sort: { amount: -1 },
      },
    ],
  },
];
