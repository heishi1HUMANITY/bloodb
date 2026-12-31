"""Runnable PyMongo example against an ephemeral in-memory BlooDB server."""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import select
import shutil
import signal
import subprocess
import threading
import time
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


def _is_own_pgroup(pid: int) -> bool:
    if os.name == "nt":
        return False
    try:
        return os.getpgid(pid) == pid and pid != os.getpgrp()
    except OSError:
        return False


def _signal_process_or_group(proc: subprocess.Popen[str], pgid: int | None, sig: int) -> None:
    if pgid is not None and os.name != "nt":
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            pass
    elif proc.poll() is None:
        try:
            if sig == signal.SIGTERM:
                proc.terminate()
            elif sig == signal.SIGKILL:
                proc.kill()
            else:
                os.kill(proc.pid, sig)
        except ProcessLookupError:
            pass


def _drain_stderr_bounded(proc: subprocess.Popen[str], timeout_sec: float = 0.5) -> str:
    if proc.stderr is None:
        return ""
    try:
        fd = proc.stderr.fileno()
    except Exception:
        return ""
    buf = bytearray()
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            readable, _, _ = select.select([fd], [], [], min(remaining, 0.05))
        except (OSError, ValueError):
            break
        if not readable:
            continue
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) >= 65536:
            break
    return bytes(buf).decode("utf-8", errors="replace").strip()


def _terminate_before_ready(proc: subprocess.Popen[str], pgid: int | None) -> str:
    _signal_process_or_group(proc, pgid, signal.SIGTERM)
    try:
        proc.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        _signal_process_or_group(proc, pgid, signal.SIGKILL)
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass
    if pgid is not None and os.name != "nt":
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    return _drain_stderr_bounded(proc, timeout_sec=0.5)


def _read_ready_json(proc: subprocess.Popen[str], timeout_sec: float = 10.0) -> dict[str, object]:
    if proc.stdout is None:
        raise RuntimeError("bloodb stdout pipe is not available")
    pgid = proc.pid if _is_own_pgroup(proc.pid) else None
    out_q: queue.Queue[str | None] = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                stripped = line.strip()
                if stripped:
                    out_q.put(stripped)
                    return
        except Exception:
            pass
        finally:
            out_q.put(None)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        line = out_q.get(timeout=timeout_sec)
    except queue.Empty as exc:
        stderr_tail = _terminate_before_ready(proc, pgid)
        raise RuntimeError(
            f"Timed out after {timeout_sec}s waiting for bloodb --ready-json\nstderr: {stderr_tail}"
        ) from exc

    if line is None:
        rc = proc.poll()
        stderr_tail = _drain_stderr_bounded(proc, timeout_sec=0.5)
        raise RuntimeError(
            f"bloodb exited before emitting --ready-json (returncode={rc})\nstderr: {stderr_tail}"
        )

    payload = json.loads(line)
    if not isinstance(payload, dict) or payload.get("ready") is not True:
        raise RuntimeError(f"Unexpected --ready-json payload: {payload!r}")
    return payload


class BloodbPyMongoTests(unittest.TestCase):
    proc: subprocess.Popen[str] | None = None
    _pgid: int | None = None
    client: MongoClient | None = None
    ready_info: dict[str, object] = {}

    @classmethod
    def setUpClass(cls) -> None:
        cmd = resolve_bloodb_command()
        popen_kwargs: dict[str, object] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        cls.proc = subprocess.Popen(
            [*cmd, "serve", "--in-memory", "--port", "0", "--mongo-port", "0", "--ready-json"],
            **popen_kwargs,
        )
        cls._pgid = cls.proc.pid if os.name != "nt" else None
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
        pgid = cls._pgid
        cls.proc = None
        cls._pgid = None
        if proc is None:
            return
        pid = proc.pid
        rc: int | None
        try:
            if proc.poll() is None:
                _signal_process_or_group(proc, pgid, signal.SIGTERM)
                try:
                    rc = proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    _signal_process_or_group(proc, pgid, signal.SIGKILL)
                    proc.wait(timeout=2.0)
                    if assert_clean:
                        raise AssertionError(f"bloodb (pid={pid}) did not exit cleanly after SIGTERM")
                    return
            else:
                rc = proc.returncode
                if pgid is not None and os.name != "nt":
                    _signal_process_or_group(proc, pgid, signal.SIGTERM)

            # Verify any descendants in the process group also exit cleanly.
            if pgid is not None and os.name != "nt":
                pg_deadline = time.monotonic() + 2.0
                while time.monotonic() < pg_deadline:
                    try:
                        os.killpg(pgid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.02)
                else:
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    kill_deadline = time.monotonic() + 1.0
                    while time.monotonic() < kill_deadline:
                        try:
                            os.killpg(pgid, 0)
                        except ProcessLookupError:
                            break
                        time.sleep(0.02)
                    if assert_clean:
                        raise AssertionError(
                            f"bloodb process group pgid={pgid} had surviving child processes after SIGTERM"
                        )
        finally:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass

        if assert_clean:
            if rc not in (0, -signal.SIGTERM, 128 + signal.SIGTERM):
                raise AssertionError(f"Expected clean SIGTERM exit (0, -SIGTERM, or 143), got {rc}")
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
            if pgid is not None and os.name != "nt":
                try:
                    os.killpg(pgid, 0)
                except ProcessLookupError:
                    pass
                else:
                    raise AssertionError(f"bloodb process group pgid={pgid} still has live processes")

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
        col = self.client["pymongo_example"]["ledger_agg"]
        col.delete_many({})
        # Seed independent fixture in reverse alphabetical order with excluded docs
        # so deleting either $match or $sort causes assertions to fail.
        col.insert_many(
            [
                {"dept": "ops", "amount": 90, "active": True},
                {"dept": "ops", "amount": 500, "active": False},
                {"dept": "fin", "amount": 400, "active": True},
                {"dept": "eng", "amount": 100, "active": True},
                {"dept": "eng", "amount": 250, "active": True},
                {"dept": "arch", "amount": 999, "active": False},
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
                {"_id": "fin", "total": 400, "count": 1},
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
