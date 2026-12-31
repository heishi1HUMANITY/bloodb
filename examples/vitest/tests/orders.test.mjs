import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { BloodbMemoryServer } from "@bloodb/bloodb";
import mongoose from "mongoose";

const OrderSchema = new mongoose.Schema(
  {
    orderNumber: { type: String, required: true, unique: true },
    status: { type: String, enum: ["pending", "paid", "cancelled"], default: "pending" },
    amountCents: { type: Number, required: true, min: 1 },
  },
  { versionKey: false, autoIndex: false }
);

describe("Vitest worker: orders", () => {
  let db;
  let conn;
  let Order;

  beforeAll(async () => {
    db = await BloodbMemoryServer.create();
    conn = mongoose.createConnection();
    await conn.openUri(db.getUri("vitest_orders"), {
      serverSelectionTimeoutMS: 5000,
      connectTimeoutMS: 5000,
      socketTimeoutMS: 5000,
    });
    Order = conn.model("Order", OrderSchema);
    await Order.syncIndexes();
  });

  afterAll(async () => {
    if (conn) {
      await conn.close();
    }
    if (db) {
      await db.stop();
    }
  });

  it("supports concurrent order CRUD and aggregation on an isolated instance", async () => {
    await Order.create([
      { orderNumber: "ORD-101", status: "paid", amountCents: 1500 },
      { orderNumber: "ORD-102", status: "paid", amountCents: 2500 },
      { orderNumber: "ORD-103", status: "pending", amountCents: 900 },
    ]);

    const totals = await Order.aggregate([
      { $match: { status: "paid" } },
      { $group: { _id: "$status", count: { $sum: 1 }, revenue: { $sum: "$amountCents" } } },
    ]);
    expect(totals).toEqual([{ _id: "paid", count: 2, revenue: 4000 }]);

    const updated = await Order.findOneAndUpdate(
      { orderNumber: "ORD-103" },
      { $set: { status: "paid" } },
      { returnDocument: "after", lean: true }
    );
    expect(updated.status).toBe("paid");
  });

  it("rejects duplicate orderNumber (11000) and keeps other databases isolated", async () => {
    let dupErr = null;
    try {
      await Order.create({ orderNumber: "ORD-101", status: "pending", amountCents: 500 });
    } catch (err) {
      dupErr = err;
    }
    expect(dupErr).not.toBeNull();
    expect(dupErr.code ?? dupErr.cause?.code).toBe(11000);

    const archiveConn = mongoose.createConnection();
    try {
      await archiveConn.openUri(db.getUri("vitest_orders_archive"), {
        serverSelectionTimeoutMS: 5000,
        connectTimeoutMS: 5000,
        socketTimeoutMS: 5000,
      });
      const ArchiveOrder = archiveConn.model("Order", OrderSchema);
      expect(await ArchiveOrder.countDocuments({})).toBe(0);
    } finally {
      await archiveConn.close();
    }
  });
});
