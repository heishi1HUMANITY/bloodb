import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    // Node.js worker_threads pool: worker termination does NOT deliver
    // process-level POSIX signals (SIGINT/SIGTERM/SIGHUP) to worker scripts,
    // so every test suite MUST explicitly call `await db.stop()` in `afterAll`.
    pool: "threads",
    include: ["tests/**/*.test.mjs"],
  },
});
