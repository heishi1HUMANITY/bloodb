import { after, before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { start } from "@bloodb/bloodb";
import mongoose from "mongoose";

const ProductSchema = new mongoose.Schema(
  {
    sku: { type: String, required: true, unique: true },
    name: { type: String, required: true },
    category: { type: String, enum: ["books", "electronics"], required: true },
    priceCents: { type: Number, required: true, min: 1 },
  },
  { versionKey: false, autoIndex: false }
);

const Product = mongoose.model("Product", ProductSchema);

describe("Mongoose + BlooDB", () => {
  let db;

  before(async () => {
    db = await start();
    await mongoose.connect(db.getUri("example_mongoose"), {
      serverSelectionTimeoutMS: 5000,
      connectTimeoutMS: 5000,
      socketTimeoutMS: 5000,
    });
    await Product.syncIndexes();
  });

  after(async () => {
    await mongoose.disconnect();
    if (db) {
      await db.stop();
    }
  });

  it("supports create, find, findOneAndUpdate, and deleteOne", async () => {
    await Product.create([
      { sku: "BK-001", name: "Pure Safe Systems", category: "books", priceCents: 2400 },
      { sku: "EL-001", name: "USB-C Dock", category: "electronics", priceCents: 4900 },
    ]);

    const books = await Product.find({ category: "books" }).lean();
    assert.equal(books.length, 1);
    assert.equal(books[0].sku, "BK-001");

    const updated = await Product.findOneAndUpdate(
      { sku: "BK-001" },
      { $set: { priceCents: 2600 } },
      { returnDocument: "after", lean: true }
    );
    assert.equal(updated.priceCents, 2600);

    const del = await Product.deleteOne({ sku: "EL-001" });
    assert.equal(del.deletedCount, 1);
    assert.equal(await Product.countDocuments({}), 1);
  });

  it("rejects invalid documents via Mongoose schema validation", async () => {
    await assert.rejects(
      () =>
        Product.create({
          sku: "BAD-001",
          name: "Invalid Category",
          category: "furniture",
          priceCents: 1000,
        }),
      (err) => err?.name === "ValidationError"
    );

    await assert.rejects(
      () =>
        Product.create({
          sku: "BAD-002",
          name: "Negative Price",
          category: "books",
          priceCents: 0,
        }),
      (err) => err?.name === "ValidationError"
    );
  });

  it("enforces unique index duplicate-key error (11000)", async () => {
    await Product.create({
      sku: "UNIQ-100",
      name: "Original Item",
      category: "books",
      priceCents: 1500,
    });

    await assert.rejects(
      () =>
        Product.create({
          sku: "UNIQ-100",
          name: "Duplicate Item",
          category: "books",
          priceCents: 1800,
        }),
      (err) => (err?.code ?? err?.cause?.code) === 11000
    );
  });

  it("executes $match, $group, and $sort aggregation pipelines", async () => {
    const AggEntrySchema = new mongoose.Schema(
      {
        sku: { type: String, required: true, unique: true },
        category: { type: String, enum: ["compute", "network", "storage"], required: true },
        priceCents: { type: Number, required: true, min: 1 },
      },
      { versionKey: false, autoIndex: false }
    );
    const AggEntry = mongoose.model("AggEntry", AggEntrySchema);

    await AggEntry.create([
      { sku: "AGG-S1", category: "storage", priceCents: 4500 },
      { sku: "AGG-S2", category: "storage", priceCents: 500 },
      { sku: "AGG-N1", category: "network", priceCents: 1200 },
      { sku: "AGG-C1", category: "compute", priceCents: 3000 },
      { sku: "AGG-C2", category: "compute", priceCents: 2000 },
    ]);

    const summary = await AggEntry.aggregate([
      { $match: { priceCents: { $gte: 1200 } } },
      {
        $group: {
          _id: "$category",
          count: { $sum: 1 },
          totalCents: { $sum: "$priceCents" },
        },
      },
      { $sort: { _id: 1 } },
    ]);

    assert.equal(summary.length, 3);
    assert.deepEqual(summary[0], { _id: "compute", count: 2, totalCents: 5000 });
    assert.deepEqual(summary[1], { _id: "network", count: 1, totalCents: 1200 });
    assert.deepEqual(summary[2], { _id: "storage", count: 1, totalCents: 4500 });
  });

  it("isolates databases when using db.getUri(dbName)", async () => {
    const isolatedConn = mongoose.createConnection();
    try {
      await isolatedConn.openUri(db.getUri("example_mongoose_isolated"), {
        serverSelectionTimeoutMS: 5000,
        connectTimeoutMS: 5000,
        socketTimeoutMS: 5000,
      });
      const IsolatedProduct = isolatedConn.model("Product", ProductSchema);
      assert.equal(await IsolatedProduct.countDocuments({}), 0);

      await IsolatedProduct.create({
        sku: "ISO-1",
        name: "Isolated Only",
        category: "books",
        priceCents: 900,
      });
      assert.equal(await IsolatedProduct.countDocuments({}), 1);
      assert.equal(await Product.countDocuments({ sku: "ISO-1" }), 0);
    } finally {
      await isolatedConn.close();
    }
  });
});
