const { start } = require("@bloodb/bloodb");
const mongoose = require("mongoose");

const OrderSchema = new mongoose.Schema(
  {
    orderNumber: { type: String, required: true, unique: true },
    status: { type: String, enum: ["open", "shipped"], default: "open" },
    totalCents: { type: Number, required: true, min: 1 },
  },
  { versionKey: false, autoIndex: false }
);

describe("Jest worker: orders", () => {
  let db;
  let conn;
  let Order;

  beforeAll(async () => {
    db = await start();
    conn = mongoose.createConnection();
    await conn.openUri(db.getUri("jest_orders"), {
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

  test("supports CRUD and aggregation across parallel Jest workers", async () => {
    await Order.create([
      { orderNumber: "J-100", status: "shipped", totalCents: 1800 },
      { orderNumber: "J-101", status: "shipped", totalCents: 2200 },
      { orderNumber: "J-102", status: "open", totalCents: 700 },
    ]);

    const agg = await Order.aggregate([
      { $match: { status: "shipped" } },
      { $group: { _id: "$status", count: { $sum: 1 }, sumCents: { $sum: "$totalCents" } } },
    ]);
    expect(agg).toEqual([{ _id: "shipped", count: 2, sumCents: 4000 }]);

    const updated = await Order.findOneAndUpdate(
      { orderNumber: "J-102" },
      { $set: { status: "shipped" } },
      { returnDocument: "after", lean: true }
    );
    expect(updated.status).toBe("shipped");
  });

  test("rejects duplicate orderNumber with code 11000", async () => {
    let dupErr = null;
    try {
      await Order.create({ orderNumber: "J-100", status: "open", totalCents: 100 });
    } catch (err) {
      dupErr = err;
    }
    expect(dupErr).not.toBeNull();
    expect(dupErr.code ?? dupErr.cause?.code).toBe(11000);
  });
});
