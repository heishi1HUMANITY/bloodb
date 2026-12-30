"""Runnable PyMongo example against an ephemeral in-memory BlooDB server."""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import threading
import unittest

import pymongo
from pymongo import MongoClient, ReturnDocument
from pymongo.collation import Collation
from pymongo.errors import DuplicateKeyError, OperationFailure


def resolve_bloodb_command() -> list[str]:
    env_bin = os.environ.get("BLOODB_BIN", "").strip()
    if env_bin:
        p = Path(env_bin)
        if not p.is_file() or not os.access(p, os.X_OK):
            raise RuntimeError(f"BLOODB_BIN is not an executable file: {env_bin}")
        return [str(p)]

    which_bin = shutil.which("bloodb")
    if which_bin:
        return [which_bin]

    npx_bin = shutil.which("npx")
    if npx_bin:
        probe = subprocess.run(
            [npx_bin, "--no-install", "bloodb", "--version"],
            text=True,
            capture_output=True,
            check=False,
        )
        if probe.returncode == 0:
            node_bin = shutil.which("node")
            if node_bin:
                resolved = subprocess.run(
                    [
                        node_bin,
                        "-e",
                        "const { resolveBinary } = require('@bloodb/bloodb'); process.stdout.write(resolveBinary());",
                    ],
                    text=True,
                    capture_output=True,
                    check=False,
                )
                bin_path = resolved.stdout.strip()
                if resolved.returncode == 0 and bin_path and Path(bin_path).is_file():
                    return [bin_path]
            return [npx_bin, "--no-install", "bloodb"]

    raise RuntimeError(
        "Could not locate bloodb binary. Set BLOODB_BIN=/path/to/bloodb, put bloodb on PATH, "
        "or install @bloodb/bloodb locally."
    )


def _read_ready_json(proc: subprocess.Popen[str], timeout_sec: float = 10.0) -> dict[str, object]:
    if proc.stdout is None:
        raise RuntimeError("bloodb stdout pipe is not available")
    out_q: queue.Queue[str | None] = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                stripped = line.strip()
                if stripped:
                    out_q.put(stripped)
                    return
        finally:
            out_q.put(None)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        line = out_q.get(timeout=timeout_sec)
    except queue.Empty as exc:
        stderr_tail = proc.stderr.read() if proc.stderr else ""
        raise RuntimeError(
            f"Timed out after {timeout_sec}s waiting for bloodb --ready-json\nstderr: {stderr_tail}"
        ) from exc

    if line is None:
        rc = proc.poll()
        stderr_tail = proc.stderr.read() if proc.stderr else ""
        raise RuntimeError(
            f"bloodb exited before emitting --ready-json (returncode={rc})\nstderr: {stderr_tail}"
        )

    payload = json.loads(line)
    if not isinstance(payload, dict) or payload.get("ready") is not True:
        raise RuntimeError(f"Unexpected --ready-json payload: {payload!r}")
    return payload


class BloodbPyMongoTests(unittest.TestCase):
    proc: subprocess.Popen[str] | None = None
    client: MongoClient | None = None
    ready_info: dict[str, object] = {}

    @classmethod
    def setUpClass(cls) -> None:
        cmd = resolve_bloodb_command()
        cls.proc = subprocess.Popen(
            [*cmd, "serve", "--in-memory", "--port", "0", "--mongo-port", "0", "--ready-json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            cls.ready_info = _read_ready_json(cls.proc, timeout_sec=10.0)
            mongo_uri = str(cls.ready_info["mongoUri"])
            cls.client = MongoClient(
                mongo_uri,
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000,
                socketTimeoutMS=5000,
            )
            cls.client.admin.command("ping")
        except Exception:
            cls._stop_server(assert_clean=False)
            raise

    @classmethod
    def _stop_server(cls, assert_clean: bool = True) -> None:
        if cls.client is not None:
            cls.client.close()
            cls.client = None
        proc = cls.proc
        cls.proc = None
        if proc is None:
            return
        pid = proc.pid
        if proc.poll() is None:
            proc.terminate()
            try:
                rc = proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
                if assert_clean:
                    raise AssertionError(f"bloodb (pid={pid}) did not exit cleanly after SIGTERM")
                return
        else:
            rc = proc.returncode

        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

        if assert_clean:
            if rc not in (0, -signal.SIGTERM):
                raise AssertionError(f"Expected clean SIGTERM exit (0 or -SIGTERM), got {rc}")
            if proc.poll() is None:
                raise AssertionError(f"bloodb process pid={pid} is still running")
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                pass
            except OSError:
                pass
            else:
                raise AssertionError(f"bloodb process pid={pid} still exists as a zombie or live process")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._stop_server(assert_clean=True)

    def test_crud_lifecycle(self) -> None:
        assert self.client is not None
        col = self.client["pymongo_example"]["widgets"]
        col.delete_many({})

        res1 = col.insert_one({"sku": "W-1", "category": "alpha", "qty": 5})
        self.assertIsNotNone(res1.inserted_id)

        col.insert_many(
            [
                {"sku": "W-2", "category": "alpha", "qty": 7},
                {"sku": "W-3", "category": "beta", "qty": 3},
            ]
        )

        found = col.find_one({"sku": "W-2"}, {"_id": 0})
        self.assertEqual(found, {"sku": "W-2", "category": "alpha", "qty": 7})

        updated = col.find_one_and_update(
            {"sku": "W-1"},
            {"$inc": {"qty": 4}},
            return_document=ReturnDocument.AFTER,
            projection={"_id": 0},
        )
        self.assertEqual(updated, {"sku": "W-1", "category": "alpha", "qty": 9})

        del_res = col.delete_one({"sku": "W-3"})
        self.assertEqual(del_res.deleted_count, 1)
        self.assertEqual(col.count_documents({}), 2)

    def test_unique_index_duplicate_key(self) -> None:
        assert self.client is not None
        col = self.client["pymongo_example"]["accounts"]
        col.delete_many({})
        col.create_index([("email", pymongo.ASCENDING)], unique=True)

        col.insert_one({"email": "one@example.com", "name": "One"})
        with self.assertRaises(DuplicateKeyError) as ctx:
            col.insert_one({"email": "one@example.com", "name": "Duplicate"})
        self.assertEqual(ctx.exception.code, 11000)

    def test_aggregation_pipeline(self) -> None:
        assert self.client is not None
        col = self.client["pymongo_example"]["ledger"]
        col.delete_many({})
        col.insert_many(
            [
                {"dept": "eng", "amount": 100, "active": True},
                {"dept": "eng", "amount": 250, "active": True},
                {"dept": "ops", "amount": 90, "active": True},
                {"dept": "ops", "amount": 500, "active": False},
            ]
        )

        rows = list(
            col.aggregate(
                [
                    {"$match": {"active": True}},
                    {"$group": {"_id": "$dept", "total": {"$sum": "$amount"}, "count": {"$sum": 1}}},
                    {"$sort": {"_id": 1}},
                ]
            )
        )
        self.assertEqual(
            rows,
            [
                {"_id": "eng", "total": 350, "count": 2},
                {"_id": "ops", "total": 90, "count": 1},
            ],
        )

    def test_multi_db_namespace_isolation(self) -> None:
        assert self.client is not None
        col_alpha = self.client["pymongo_db_alpha"]["items"]
        col_beta = self.client["pymongo_db_beta"]["items"]
        col_alpha.delete_many({})
        col_beta.delete_many({})

        col_alpha.insert_one({"_id": "shared-id", "tenant": "alpha"})
        col_beta.insert_one({"_id": "shared-id", "tenant": "beta"})

        self.assertEqual(col_alpha.find_one({"_id": "shared-id"}), {"_id": "shared-id", "tenant": "alpha"})
        self.assertEqual(col_beta.find_one({"_id": "shared-id"}), {"_id": "shared-id", "tenant": "beta"})
        self.assertEqual(col_alpha.count_documents({}), 1)
        self.assertEqual(col_beta.count_documents({}), 1)

    def test_collation_rejected_fail_closed(self) -> None:
        assert self.client is not None
        col = self.client["pymongo_example"]["collation_check"]
        col.delete_many({})
        col.insert_one({"_id": 1, "name": "alpha"})

        with self.assertRaises(OperationFailure) as ctx:
            list(col.find({"name": "alpha"}, collation=Collation(locale="en")))
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
