import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { start } from "@bloodb/bloodb";
import mongoose from "mongoose";

const UserSchema = new mongoose.Schema(
  {
    email: { type: String, required: true, unique: true },
    name: { type: String, required: true },
    role: { type: String, enum: ["admin", "member"], default: "member" },
  },
  { versionKey: false, autoIndex: false }
);

describe("Vitest worker: users", () => {
  let db;
  let conn;
  let User;

  beforeAll(async () => {
    db = await start();
    conn = mongoose.createConnection();
    await conn.openUri(db.getUri("vitest_users"), {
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

  it("creates, queries, updates, and deletes users", async () => {
    const alice = await User.create({ email: "alice@example.com", name: "Alice", role: "admin" });
    expect(alice.email).toBe("alice@example.com");

    const updated = await User.findOneAndUpdate(
      { email: "alice@example.com" },
      { $set: { name: "Alice Updated" } },
      { returnDocument: "after", lean: true }
    );
    expect(updated.name).toBe("Alice Updated");

    const del = await User.deleteOne({ email: "alice@example.com" });
    expect(del.deletedCount).toBe(1);
    expect(await User.countDocuments({})).toBe(0);
  });

  it("enforces unique email index and isolates databases", async () => {
    await User.create({ email: "bob@example.com", name: "Bob" });

    let duplicateErr = null;
    try {
      await User.create({ email: "bob@example.com", name: "Bob Clone" });
    } catch (err) {
      duplicateErr = err;
    }
    expect(duplicateErr).not.toBeNull();
    expect(duplicateErr.code ?? duplicateErr.cause?.code).toBe(11000);

    const otherConn = mongoose.createConnection();
    try {
      await otherConn.openUri(db.getUri("vitest_users_isolated"), {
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
