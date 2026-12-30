#!/usr/bin/env python3
"""Minimal single-connection OP_MSG (opcode 2013) client for wire benchmarking."""

from __future__ import annotations

import socket
import struct
import time
from typing import Any

OP_MSG = 2013
OP_MSG_FLAG_CHECKSUM = 1
MSG_HEADER_STRUCT = struct.Struct("<iiii")
OP_MSG_FLAGS_STRUCT = struct.Struct("<I")


def pack_msg_header(message_length: int, request_id: int, response_to: int, op_code: int) -> bytes:
    """Pack a 16-byte MongoDB wire message header (little-endian int32 x 4)."""
    return MSG_HEADER_STRUCT.pack(message_length, request_id, response_to, op_code)


def unpack_msg_header(data: bytes) -> tuple[int, int, int, int]:
    """Unpack a 16-byte MongoDB wire message header."""
    if len(data) < 16:
        raise ValueError(f"Header too short: {len(data)} < 16")
    return MSG_HEADER_STRUCT.unpack_from(data, 0)


def build_op_msg_frame(body_bson: bytes, request_id: int, flag_bits: int = 0) -> bytes:
    """Build a complete OP_MSG wire frame containing one Section Kind 0 body."""
    total_len = 16 + 4 + 1 + len(body_bson)
    header = pack_msg_header(total_len, request_id, 0, OP_MSG)
    return header + OP_MSG_FLAGS_STRUCT.pack(flag_bits) + b"\x00" + body_bson


def parse_op_msg_frame(frame: bytes) -> tuple[int, int, int, bytes]:
    """Parse an OP_MSG reply frame, returning (request_id, response_to, flag_bits, body_bson)."""
    msg_len, req_id, resp_to, op_code = unpack_msg_header(frame)
    if op_code != OP_MSG:
        raise ValueError(f"Unexpected opcode {op_code}, expected {OP_MSG}")
    if msg_len < 21 or len(frame) < msg_len:
        raise ValueError(f"Truncated OP_MSG frame: len={len(frame)}, msg_len={msg_len}")
    (flag_bits,) = OP_MSG_FLAGS_STRUCT.unpack_from(frame, 16)
    has_checksum = bool(flag_bits & OP_MSG_FLAG_CHECKSUM)
    if has_checksum and msg_len < 25:
        raise ValueError(f"Truncated OP_MSG frame with checksum: msg_len={msg_len} < 25")
    end_off = msg_len - 4 if has_checksum else msg_len
    pos = 20
    while pos < end_off:
        kind = frame[pos]
        pos += 1
        if kind == 0:
            if pos + 4 > end_off:
                raise ValueError("Truncated BSON length in Section Kind 0")
            (doc_len,) = struct.unpack_from("<i", frame, pos)
            if doc_len < 5 or pos + doc_len > end_off:
                raise ValueError(f"Invalid BSON doc length {doc_len}")
            return req_id, resp_to, flag_bits, frame[pos : pos + doc_len]
        if kind == 1:
            if pos + 4 > end_off:
                raise ValueError("Truncated Section Kind 1 size")
            (sec_size,) = struct.unpack_from("<i", frame, pos)
            if sec_size < 4 or pos + sec_size > end_off:
                raise ValueError(f"Invalid Section Kind 1 size {sec_size}")
            pos += sec_size
        else:
            raise ValueError(f"Unknown OP_MSG section kind {kind}")
    raise ValueError("No Section Kind 0 body found in OP_MSG frame")


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Socket closed while reading wire frame")
        buf.extend(chunk)
    return bytes(buf)


class WireOpMsgConnection:
    """Single-socket synchronous OP_MSG wire client with TCP_NODELAY."""

    def __init__(self, host: str, port: int, timeout_s: float = 10.0) -> None:
        import bson  # lazy import so stdlib unit tests work offline

        self._bson = bson
        self._req_id = 1
        self._sock = socket.create_connection((host, port), timeout=timeout_s)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self) -> "WireOpMsgConnection":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def command(self, doc: dict[str, Any]) -> dict[str, Any]:
        req_id = self._req_id
        self._req_id += 1
        body = self._bson.encode(doc)
        frame = build_op_msg_frame(body, req_id)
        self._sock.sendall(frame)
        hdr = _recv_exact(self._sock, 16)
        msg_len, _, _, _ = unpack_msg_header(hdr)
        if msg_len < 21:
            raise ValueError(f"Invalid OP_MSG reply length {msg_len} < 21")
        rest = _recv_exact(self._sock, msg_len - 16)
        _, resp_to, _, reply_bson = parse_op_msg_frame(hdr + rest)
        if resp_to != req_id:
            raise ValueError(f"OP_MSG responseTo mismatch: expected {req_id}, got {resp_to}")
        return self._bson.decode(reply_bson)


def run_ping(host: str, port: int, timeout_s: float = 5.0) -> dict[str, Any]:
    t0 = time.perf_counter()
    with WireOpMsgConnection(host, port, timeout_s=timeout_s) as conn:
        resp = conn.command({"ping": 1, "$db": "admin"})
        ok = resp.get("ok") == 1 or resp.get("ok") == 1.0
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {"ok": bool(ok), "elapsed_ms": elapsed_ms, "response": resp}


def run_crud_workload(
    host: str,
    port: int,
    db: str = "bloodb",
    rounds: int = 5,
    timeout_s: float = 10.0,
    write_concern: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute deterministic CRUD + payload verification OP_MSG workload inside the timed window."""
    t0 = time.perf_counter()
    ops_total = 0
    write_cmds = 0
    read_cmds = 0
    errors: list[dict[str, Any]] = []
    verified_final_counts: list[int] = []
    col = "bench_wire_crud"

    def _is_ok(resp: dict[str, Any]) -> bool:
        return resp.get("ok") == 1 or resp.get("ok") == 1.0

    def _with_wc(cmd: dict[str, Any]) -> dict[str, Any]:
        if write_concern is not None:
            cmd["writeConcern"] = dict(write_concern)
        return cmd

    with WireOpMsgConnection(host, port, timeout_s=timeout_s) as conn:
        for r in range(rounds):
            # 1. Drop collection (ignore NamespaceNotFound code 26)
            resp = conn.command({"drop": col, "$db": db})
            ops_total += 1
            write_cmds += 1
            if not _is_ok(resp) and resp.get("code") != 26:
                errors.append({"round": r, "op": "drop_pre", "resp": resp})

            # 2. Batch insert of 10 docs
            batch_docs = [{"_id": f"r{r}_b{i}", "round": r, "n": i, "kind": "batch"} for i in range(10)]
            resp = conn.command(_with_wc({"insert": col, "documents": batch_docs, "$db": db}))
            ops_total += 1
            write_cmds += 1
            if not _is_ok(resp) or resp.get("n") != 10:
                errors.append({"round": r, "op": "insert_batch", "resp": resp})

            # 3. 5 single inserts
            for i in range(5):
                resp = conn.command(
                    _with_wc(
                        {
                            "insert": col,
                            "documents": [{"_id": f"r{r}_s{i}", "round": r, "n": 10 + i, "kind": "single"}],
                            "$db": db,
                        }
                    )
                )
                ops_total += 1
                write_cmds += 1
                if not _is_ok(resp) or resp.get("n") != 1:
                    errors.append({"round": r, "op": f"insert_single_{i}", "resp": resp})

            # 4. 10 finds (filter + sort + limit) with payload verification
            for i in range(10):
                resp = conn.command(
                    {
                        "find": col,
                        "filter": {"n": {"$gte": 3}},
                        "sort": {"n": 1},
                        "limit": 5,
                        "$db": db,
                    }
                )
                ops_total += 1
                read_cmds += 1
                batch = (resp.get("cursor") or {}).get("firstBatch") or []
                n_vals = [d.get("n") for d in batch]
                if not _is_ok(resp) or n_vals != [3, 4, 5, 6, 7]:
                    errors.append({"round": r, "op": f"find_{i}", "n_vals": n_vals, "resp": resp})

            # 5. 5 updates ($set + $inc)
            for i in range(5):
                resp = conn.command(
                    _with_wc(
                        {
                            "update": col,
                            "updates": [
                                {
                                    "q": {"_id": f"r{r}_b{i}"},
                                    "u": {"$inc": {"n": 100}, "$set": {"updated": True}},
                                    "multi": False,
                                }
                            ],
                            "$db": db,
                        }
                    )
                )
                ops_total += 1
                write_cmds += 1
                if not _is_ok(resp) or resp.get("nModified", 0) != 1:
                    errors.append({"round": r, "op": f"update_{i}", "resp": resp})

            # 6. 3 deletes (limit: 1)
            for i in range(3):
                resp = conn.command(
                    _with_wc(
                        {
                            "delete": col,
                            "deletes": [{"q": {"_id": f"r{r}_s{i}"}, "limit": 1}],
                            "$db": db,
                        }
                    )
                )
                ops_total += 1
                write_cmds += 1
                if not _is_ok(resp) or resp.get("n") != 1:
                    errors.append({"round": r, "op": f"delete_{i}", "resp": resp})

            # 7. Verify exact count == 12 and post-update/delete payloads inside timed window
            resp = conn.command({"count": col, "query": {}, "$db": db})
            ops_total += 1
            read_cmds += 1
            cnt = int(resp.get("n", -1))
            verified_final_counts.append(cnt)
            if not _is_ok(resp) or cnt != 12:
                errors.append({"round": r, "op": "count_verify", "cnt": cnt, "resp": resp})

            v_resp = conn.command({"find": col, "filter": {}, "sort": {"_id": 1}, "$db": db})
            ops_total += 1
            read_cmds += 1
            v_docs = (v_resp.get("cursor") or {}).get("firstBatch") or []
            by_id = {d.get("_id"): d for d in v_docs}
            if not _is_ok(v_resp) or len(v_docs) != 12:
                errors.append({"round": r, "op": "verify_find_len", "len": len(v_docs)})
            else:
                for i in range(5):
                    ud = by_id.get(f"r{r}_b{i}") or {}
                    if ud.get("n") != 100 + i or ud.get("updated") is not True:
                        errors.append({"round": r, "op": f"verify_updated_{i}", "doc": ud})
                for i in range(3):
                    if f"r{r}_s{i}" in by_id:
                        errors.append({"round": r, "op": f"verify_deleted_{i}"})

            # 8. Drop collection
            resp = conn.command({"drop": col, "$db": db})
            ops_total += 1
            write_cmds += 1
            if not _is_ok(resp):
                errors.append({"round": r, "op": "drop_post", "resp": resp})

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return {
        "ok": len(errors) == 0 and verified_final_counts == [12] * rounds,
        "elapsed_ms": elapsed_ms,
        "ops_total": ops_total,
        "write_cmds": write_cmds,
        "read_cmds": read_cmds,
        "errors": errors,
        "verified_final_counts": verified_final_counts,
    }
