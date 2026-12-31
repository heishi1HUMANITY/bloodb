import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    // Child-process pool: each worker is an OS process with normal POSIX
    // signal handling, while still calling `await db.stop()` in `afterAll`.
    pool: "forks",
    include: ["tests/**/*.test.mjs"],
  },
});
