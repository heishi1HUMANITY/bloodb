const { BloodbMemoryServer } = require("@bloodb/bloodb");
const mongoose = require("mongoose");

const UserSchema = new mongoose.Schema(
  {
    email: { type: String, required: true, unique: true },
    name: { type: String, required: true },
  },
  { versionKey: false, autoIndex: false }
);

describe("Jest worker: users", () => {
  let db;
  let conn;
  let User;

  beforeAll(async () => {
    db = await BloodbMemoryServer.create();
    conn = mongoose.createConnection();
    await conn.openUri(db.getUri("jest_users"), {
      serverSelectionTimeoutMS: 5000,
      connectTimeoutMS: 5000,
      socketTimeoutMS: 5000,
    });
    User = conn.model("User", UserSchema);
    await User.syncIndexes();
  });

  afterAll(async () => {
    if (conn) {
      await conn.close();
    }
    if (db) {
      await db.stop();
    }
  });

  test("creates, updates, queries, and deletes users", async () => {
    const created = await User.create({ email: "ada@example.com", name: "Ada" });
    expect(created.email).toBe("ada@example.com");

    const updated = await User.findOneAndUpdate(
      { email: "ada@example.com" },
      { $set: { name: "Ada Lovelace" } },
      { returnDocument: "after", lean: true }
    );
    expect(updated.name).toBe("Ada Lovelace");

    const found = await User.find({ email: "ada@example.com" }).lean();
    expect(found).toHaveLength(1);

    const deleted = await User.deleteOne({ email: "ada@example.com" });
    expect(deleted.deletedCount).toBe(1);
    expect(await User.countDocuments({})).toBe(0);
  });

  test("enforces unique email index (11000) and DB isolation", async () => {
    await User.create({ email: "grace@example.com", name: "Grace" });

    let dupErr = null;
    try {
      await User.create({ email: "grace@example.com", name: "Grace Duplicate" });
    } catch (err) {
      dupErr = err;
    }
    expect(dupErr).not.toBeNull();
    expect(dupErr.code ?? dupErr.cause?.code).toBe(11000);

    const otherConn = mongoose.createConnection();
    try {
      await otherConn.openUri(db.getUri("jest_users_isolated"), {
        serverSelectionTimeoutMS: 5000,
        connectTimeoutMS: 5000,
        socketTimeoutMS: 5000,
      });
      const OtherUser = otherConn.model("User", UserSchema);
      expect(await OtherUser.countDocuments({})).toBe(0);
    } finally {
      await otherConn.close();
    }
  });
});
