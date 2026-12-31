"""Offline stdlib-only unit tests for scripts/mongo_compat modules."""

from __future__ import annotations

from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

MONGO_COMPAT_DIR = Path(__file__).resolve().parent / "mongo_compat"
if str(MONGO_COMPAT_DIR) not in sys.path:
    sys.path.insert(0, str(MONGO_COMPAT_DIR))

import bench_compare as bc  # noqa: E402
import compat_coverage as cc  # noqa: E402
import normalizer as norm  # noqa: E402
import run_compat as rc_mod  # noqa: E402
import wire_bench_client as wbc  # noqa: E402


class NormalizerTests(unittest.TestCase):
    def test_anchored_dynamic_paths_and_referential_oid_mapping(self):
        doc = {
            "insertedId": {"$bsonType": "objectId", "oid": "656565656565656565656565"},
            "doc": {
                "_id": {"$bsonType": "objectId", "oid": "656565656565656565656565"},
                "ref": {"$bsonType": "objectId", "oid": "aaaaaaaaaaaaaaaaaaaaaaaa"},
            },
            "users": [
                {
                    "_id": {"$bsonType": "objectId", "oid": "bbbbbbbbbbbbbbbbbbbbbbbb"},
                    "createdAt": {"$bsonType": "date", "ms": 1700000000000},
                },
                {
                    "_id": {"$bsonType": "objectId", "oid": "cccccccccccccccccccccccc"},
                    "createdAt": {"$bsonType": "date", "ms": 1700000000500},
                },
            ],
            "fixedDate": {"$bsonType": "date", "ms": 1700000000123},
        }
        out = norm.normalize_value(
            doc,
            dynamic_fields=("insertedId", "doc._id", "users._id", "users.*.createdAt", "users.createdAt"),
        )
        self.assertEqual(out["doc"]["_id"], {"$bsonType": "objectId", "oid": "<DYNAMIC_OID_0>"})
        self.assertEqual(out["insertedId"], {"$bsonType": "objectId", "oid": "<DYNAMIC_OID_0>"})
        self.assertEqual(out["doc"]["ref"], {"$bsonType": "objectId", "oid": "aaaaaaaaaaaaaaaaaaaaaaaa"})
        self.assertEqual(out["users"][0]["_id"], {"$bsonType": "objectId", "oid": "<DYNAMIC_OID_1>"})
        self.assertEqual(out["users"][1]["_id"], {"$bsonType": "objectId", "oid": "<DYNAMIC_OID_2>"})
        self.assertEqual(out["users"][0]["createdAt"], {"$bsonType": "date", "ms": "<DYNAMIC_DATE>"})
        self.assertEqual(out["fixedDate"], {"$bsonType": "date", "ms": 1700000000123})

        # Unanchored single-segment 'createdAt' must NOT match nested 'doc.createdAt'
        nested = {"doc": {"createdAt": {"$bsonType": "date", "ms": 1700000000000}}}
        self.assertEqual(
            norm.normalize_value(nested, dynamic_fields=("createdAt",))["doc"]["createdAt"]["ms"],
            1700000000000,
        )

    def test_referential_oid_equality_catches_broken_ref(self):
        real_case = {
            "id": "ref_oid",
            "category": "crud",
            "kind": "parity",
            "dynamic_fields": ["insertedId", "doc._id"],
            "ok": True,
            "result": {
                "insertedId": {"$bsonType": "objectId", "oid": "111111111111111111111111"},
                "doc": {"_id": {"$bsonType": "objectId", "oid": "111111111111111111111111"}},
            },
        }
        bloodb_same_ref = {
            **real_case,
            "result": {
                "insertedId": {"$bsonType": "objectId", "oid": "222222222222222222222222"},
                "doc": {"_id": {"$bsonType": "objectId", "oid": "222222222222222222222222"}},
            },
        }
        bloodb_mismatched_ref = {
            **real_case,
            "result": {
                "insertedId": {"$bsonType": "objectId", "oid": "222222222222222222222222"},
                "doc": {"_id": {"$bsonType": "objectId", "oid": "333333333333333333333333"}},
            },
        }
        self.assertEqual(norm.compare_case(real_case, bloodb_same_ref)["status"], "match")
        self.assertEqual(norm.compare_case(real_case, bloodb_mismatched_ref)["status"], "value_mismatch")

    def test_strict_bson_tag_shapes_and_negative_zero_nan(self):
        # Extra keys or invalid ms in dynamic fields stay un-normalized
        bad_dyn = {
            "id": {"$bsonType": "objectId", "oid": "111111111111111111111111", "extra": 1},
            "dt": {"$bsonType": "date", "ms": 0},
        }
        out = norm.normalize_value(bad_dyn, dynamic_fields=("id", "dt"))
        self.assertEqual(out["id"]["oid"], "111111111111111111111111")
        self.assertEqual(out["dt"]["ms"], 0)

        # Malformed binData (bool subType or extra key) causes mismatch
        b_real = {"id": "b", "kind": "parity", "ok": True, "result": {"$bsonType": "binData", "subType": 0, "base64": "AQ=="}}
        b_bool = {"id": "b", "kind": "parity", "ok": True, "result": {"$bsonType": "binData", "subType": False, "base64": "AQ=="}}
        b_extra = {"id": "b", "kind": "parity", "ok": True, "result": {"$bsonType": "binData", "subType": 0, "base64": "AQ==", "x": 1}}
        self.assertEqual(norm.compare_case(b_real, b_bool)["status"], "type_mismatch")
        self.assertEqual(norm.compare_case(b_real, b_extra)["status"], "value_mismatch")

        # -0.0 vs +0.0 and NaN == NaN
        neg_zero = {"id": "nz", "kind": "parity", "ok": True, "result": -0.0}
        pos_zero = {"id": "nz", "kind": "parity", "ok": True, "result": 0.0}
        self.assertEqual(norm.compare_case(neg_zero, pos_zero)["status"], "value_mismatch")
        nan_case = {"id": "nan", "kind": "parity", "ok": True, "result": float("nan")}
        self.assertEqual(norm.compare_case(nan_case, nan_case)["status"], "match")

    def test_compare_case_match_and_type_mismatch(self):
        rc = {
            "id": "c1",
            "category": "bson_types",
            "kind": "parity",
            "dynamic_fields": ["doc._id"],
            "ok": True,
            "result": {
                "doc": {
                    "_id": {"$bsonType": "objectId", "oid": "656565656565656565656565"},
                    "n": {"$bsonType": "int", "value": 42},
                    "b": {"$bsonType": "binData", "subType": 4, "base64": "AQID"},
                }
            },
            "error": None,
        }
        bc_match = {
            **rc,
            "result": {
                "doc": {
                    "_id": {"$bsonType": "objectId", "oid": "abcdef0123456789abcdef01"},
                    "n": {"$bsonType": "int", "value": 42},
                    "b": {"$bsonType": "binData", "subType": 4, "base64": "AQID"},
                }
            },
        }
        self.assertEqual(norm.compare_case(rc, bc_match)["status"], "match")

        bc_oid_str = {
            **bc_match,
            "result": {
                "doc": {
                    "_id": "abcdef0123456789abcdef01",
                    "n": {"$bsonType": "int", "value": 42},
                    "b": {"$bsonType": "binData", "subType": 4, "base64": "AQID"},
                }
            },
        }
        self.assertEqual(norm.compare_case(rc, bc_oid_str)["status"], "type_mismatch")

        bc_subtype = {
            **bc_match,
            "result": {
                "doc": {
                    "_id": {"$bsonType": "objectId", "oid": "abcdef0123456789abcdef01"},
                    "n": {"$bsonType": "int", "value": 42},
                    "b": {"$bsonType": "binData", "subType": 0, "base64": "AQID"},
                }
            },
        }
        self.assertEqual(norm.compare_case(rc, bc_subtype)["status"], "type_mismatch")

        bc_num_tag = {
            **bc_match,
            "result": {
                "doc": {
                    "_id": {"$bsonType": "objectId", "oid": "abcdef0123456789abcdef01"},
                    "n": {"$bsonType": "double", "value": 42.0},
                    "b": {"$bsonType": "binData", "subType": 4, "base64": "AQID"},
                }
            },
        }
        self.assertEqual(norm.compare_case(rc, bc_num_tag)["status"], "type_mismatch")

    def test_compare_case_errors_and_unsupported_hardening(self):
        # error_parity requires positive int real code
        ep_real = {"id": "ep", "category": "error_parity", "kind": "error_parity", "ok": False, "error": {"code": 59, "message": "no cmd"}}
        ep_real_zero = {"id": "ep", "category": "error_parity", "kind": "error_parity", "ok": False, "error": {"code": 0, "message": "bad"}}
        ep_real_bool = {"id": "ep", "category": "error_parity", "kind": "error_parity", "ok": False, "error": {"code": True, "message": "bad"}}
        ep_match = {"id": "ep", "category": "error_parity", "kind": "error_parity", "ok": False, "error": {"code": 59, "message": "unknown"}}
        ep_mismatch = {"id": "ep", "category": "error_parity", "kind": "error_parity", "ok": False, "error": {"code": 2, "message": "bad"}}
        ep_silent = {"id": "ep", "category": "error_parity", "kind": "error_parity", "ok": True, "result": {}}

        self.assertEqual(norm.compare_case(ep_real, ep_match)["status"], "match")
        self.assertEqual(norm.compare_case(ep_real_zero, ep_match)["status"], "real_error")
        self.assertEqual(norm.compare_case(ep_real_bool, ep_match)["status"], "real_error")
        self.assertEqual(norm.compare_case(ep_real, ep_mismatch)["status"], "error_code_mismatch")
        self.assertEqual(norm.compare_case(ep_real, ep_silent)["status"], "silent_ignore_violation")

        # unsupported_must_error hardening
        u_real_ok = {"id": "u1", "category": "unsupported_errors", "kind": "unsupported_must_error", "ok": True, "result": []}
        u_real_tx_err = {"id": "u1", "category": "unsupported_errors", "kind": "unsupported_must_error", "ok": False, "error": {"code": 263, "message": "replica"}}
        u_real_setup_fail = {"id": "u1", "category": "unsupported_errors", "kind": "unsupported_must_error", "ok": False, "error": {"code": None, "setup_failed": True, "message": "setup failed"}}
        u_real_timeout = {"id": "u1", "category": "unsupported_errors", "kind": "unsupported_must_error", "ok": False, "error": {"code": None, "message": "timed out"}}
        u_bloodb_err = {"id": "u1", "category": "unsupported_errors", "kind": "unsupported_must_error", "ok": False, "error": {"code": 2, "message": "unsupported"}}
        u_bloodb_setup_fail = {"id": "u1", "category": "unsupported_errors", "kind": "unsupported_must_error", "ok": False, "error": {"code": 2, "setup_failed": True, "message": "setup failed"}}
        u_bloodb_zero = {"id": "u1", "category": "unsupported_errors", "kind": "unsupported_must_error", "ok": False, "error": {"code": 0, "message": "err"}}
        u_bloodb_ok = {"id": "u1", "category": "unsupported_errors", "kind": "unsupported_must_error", "ok": True, "result": []}

        self.assertEqual(norm.compare_case(u_real_ok, u_bloodb_err)["status"], "match")
        self.assertEqual(norm.compare_case(u_real_tx_err, u_bloodb_err)["status"], "match")
        self.assertEqual(norm.compare_case(u_real_setup_fail, u_bloodb_err)["status"], "real_error")
        self.assertEqual(norm.compare_case(u_real_timeout, u_bloodb_err)["status"], "real_error")
        self.assertEqual(norm.compare_case(u_real_ok, u_bloodb_setup_fail)["status"], "bloodb_error")
        self.assertEqual(norm.compare_case(u_real_ok, u_bloodb_zero)["status"], "bloodb_error")
        self.assertEqual(norm.compare_case(u_real_ok, u_bloodb_ok)["status"], "silent_ignore_violation")

    def test_duplicate_case_ids_rejected_and_markdown_rendering(self):
        dup_runs = {"pymongo": {"cases": [{"id": "a", "ok": True, "result": 1}, {"id": "a", "ok": True, "result": 1}]}}
        with self.assertRaises(ValueError):
            norm.build_diff_report(dup_runs, {"pymongo": {"cases": []}})

        real_runs = {
            "pymongo": {
                "cases": [
                    {"id": "ok_case", "category": "crud", "kind": "parity", "ok": True, "result": {"a": 1}},
                    {"id": "bad_case", "category": "crud", "kind": "parity", "ok": True, "result": {"a": 1}},
                ]
            }
        }
        bloodb_runs = {
            "pymongo": {
                "cases": [
                    {"id": "ok_case", "category": "crud", "kind": "parity", "ok": True, "result": {"a": 1}},
                    {"id": "bad_case", "category": "crud", "kind": "parity", "ok": False, "error": {"code": 2, "message": "fail"}},
                ]
            }
        }
        report = norm.build_diff_report(real_runs, bloodb_runs, meta={"target": "both"})
        md = norm.render_markdown_report(report)
        self.assertIn("| pymongo | 2 | 1 | 1 |", md)
        self.assertIn("`bad_case`", md)


class OrchestrationAndBenchmarkHelpersTests(unittest.TestCase):
    def test_suite_uri_preserves_query_and_fragment(self):
        base = "mongodb://user:pass@127.0.0.1:27017/?replicaSet=rs0&authSource=admin#frag"
        self.assertEqual(
            rc_mod.suite_uri(base, "pymongo"),
            "mongodb://user:pass@127.0.0.1:27017/bloodb?replicaSet=rs0&authSource=admin#frag",
        )
        self.assertEqual(
            rc_mod.suite_uri(base, "mongoose_app"),
            "mongodb://user:pass@127.0.0.1:27017/compat_mongoose_app?replicaSet=rs0&authSource=admin#frag",
        )

    def test_validate_real_only_catches_invalid_error_codes_and_setup_failures(self):
        runs = {
            "pymongo": {
                "cases": [
                    {"id": "ep_bad", "kind": "error_parity", "ok": False, "error": {"code": None, "message": "timeout"}},
                    {"id": "unsup_bad", "kind": "unsupported_must_error", "ok": False, "error": {"code": 2, "setup_failed": True, "message": "boom"}},
                    {"id": "unsup_tx_ok", "kind": "unsupported_must_error", "ok": False, "error": {"code": 263, "message": "standalone"}},
                ]
            }
        }
        total, errs = rc_mod._validate_real_only(runs)
        self.assertEqual(total, 3)
        self.assertEqual([e[1] for e in errs], ["ep_bad", "unsup_bad"])

    def test_compute_range_verdict_and_parse_strace_c(self):
        self.assertEqual(
            bc.compute_range_verdict({"min": 40.0, "max": 45.0}, {"min": 50.0, "max": 60.0}, all_ok=True),
            "faster",
        )
        self.assertEqual(
            bc.compute_range_verdict({"min": 65.0, "max": 70.0}, {"min": 50.0, "max": 60.0}, all_ok=True),
            "slower",
        )
        self.assertEqual(
            bc.compute_range_verdict({"min": 45.0, "max": 55.0}, {"min": 50.0, "max": 60.0}, all_ok=True),
            "no measurable difference",
        )
        self.assertEqual(
            bc.compute_range_verdict({"min": 10.0, "max": 20.0}, {"min": 50.0, "max": 60.0}, all_ok=False),
            "inconclusive",
        )

        sample_strace = """
% time     seconds  usecs/call     calls    errors syscall
------ ----------- ----------- --------- --------- ------------------
 45.00    0.180000        2142        84           fsync
  5.00    0.020000       20000         1           fdatasync
------ ----------- ----------- --------- --------- ------------------
100.00    0.400000        4705        85           total
"""
        parsed = bc.parse_strace_c(sample_strace)
        self.assertEqual(parsed["fsync_calls"], 84)
        self.assertEqual(parsed["fsync_wall_ms"], 180.0)
        self.assertEqual(parsed["fdatasync_calls"], 1)
        self.assertEqual(parsed["fdatasync_wall_ms"], 20.0)
        self.assertEqual(parsed["sync_wall_ms"], 200.0)

    def test_start_and_stop_bloodb_in_memory_options(self):
        import tempfile

        captured: dict[str, object] = {}

        class FakeProc:
            def __init__(self) -> None:
                self.pid = 99999

            def poll(self):
                return None

            def terminate(self) -> None:
                pass

            def communicate(self, timeout=None):
                return ("", "")

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["cwd"] = kwargs.get("cwd")
            return FakeProc()

        with patch.object(rc_mod.subprocess, "Popen", side_effect=fake_popen), patch.object(
            rc_mod, "wait_http_health", return_value=None
        ):
            proc, data_dir, _, _, _ = rc_mod.start_bloodb(Path("dist/bloodb"), in_memory=True)
            self.assertIn("--in-memory", captured["cmd"])
            self.assertNotIn("--data", captured["cmd"])
            self.assertEqual(captured["cwd"], str(data_dir))
            rc_mod.stop_bloodb(proc, data_dir, verify_empty=True)
            self.assertFalse(data_dir.exists())

        with tempfile.TemporaryDirectory() as td:
            dirty_dir = Path(td)
            (dirty_dir / "leak.txt").write_text("oops", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                rc_mod.stop_bloodb(None, dirty_dir, verify_empty=True)

    def test_verify_mongoose_suite_cases_and_measure_npm_dep_tree(self):
        import json
        import tempfile

        good_cases = [{"kind": "parity", "ok": True} for _ in range(12)] + [
            {"kind": "error_parity", "ok": False}
        ]
        self.assertEqual(bc.verify_mongoose_suite_cases({"cases": good_cases}, "bloodb", 0), (13, 12, 1))

        bad_parity = [{"kind": "parity", "ok": False}] + good_cases[1:]
        with self.assertRaises(RuntimeError):
            bc.verify_mongoose_suite_cases({"cases": bad_parity}, "bloodb", 0)

        with self.assertRaises(RuntimeError):
            bc.verify_mongoose_suite_cases({"cases": good_cases[:12]}, "bloodb", 0)

        with tempfile.TemporaryDirectory() as td:
            nm = Path(td) / "node_modules"
            (nm / "root-pkg").mkdir(parents=True)
            (nm / "dep-a").mkdir(parents=True)
            (nm / "unrelated-pkg").mkdir(parents=True)
            (nm / "root-pkg" / "package.json").write_text(
                json.dumps({"name": "root-pkg", "dependencies": {"dep-a": "1.0.0"}}),
                encoding="utf-8",
            )
            (nm / "dep-a" / "package.json").write_text(
                json.dumps({"name": "dep-a"}),
                encoding="utf-8",
            )
            (nm / "unrelated-pkg" / "package.json").write_text(
                json.dumps({"name": "unrelated-pkg"}),
                encoding="utf-8",
            )
            (nm / "unrelated-pkg" / "big.bin").write_bytes(b"x" * 1000)
            info = bc.measure_npm_dep_tree_bytes(nm, "root-pkg")
            self.assertEqual(info["packages"], 2)
            self.assertLess(info["bytes"], 1000)


class WireFramingTests(unittest.TestCase):
    def test_header_and_op_msg_roundtrip_and_checksum_bounds(self):
        empty_bson = struct.pack("<iB", 5, 0)
        frame = wbc.build_op_msg_frame(empty_bson, request_id=42, flag_bits=0)
        msg_len, req_id, resp_to, op_code = wbc.unpack_msg_header(frame)
        self.assertEqual(msg_len, len(frame))
        self.assertEqual(req_id, 42)
        self.assertEqual(resp_to, 0)
        self.assertEqual(op_code, wbc.OP_MSG)

        parsed_req, parsed_resp_to, flags, body = wbc.parse_op_msg_frame(frame)
        self.assertEqual(parsed_req, 42)
        self.assertEqual(parsed_resp_to, 0)
        self.assertEqual(flags, 0)
        self.assertEqual(body, empty_bson)

        # Frame with checksumPresent (flag_bits=1) + 4-byte trailing CRC
        csum_body = empty_bson
        csum_len = 16 + 4 + 1 + len(csum_body) + 4
        csum_frame = wbc.pack_msg_header(csum_len, 7, 42, wbc.OP_MSG) + struct.pack("<I", 1) + b"\x00" + csum_body + b"\xde\xad\xbe\xef"
        _, r_to, r_flags, r_body = wbc.parse_op_msg_frame(csum_frame)
        self.assertEqual(r_to, 42)
        self.assertEqual(r_flags, 1)
        self.assertEqual(r_body, empty_bson)

        # Checksum frame with section overflowing into the 4-byte checksum tail must fail
        bad_csum_frame = wbc.pack_msg_header(25, 7, 42, wbc.OP_MSG) + struct.pack("<I", 1) + b"\x00" + b"\x05\x00\x00\x00"
        with self.assertRaises(ValueError):
            wbc.parse_op_msg_frame(bad_csum_frame)

    def test_command_rejects_response_to_mismatch(self):
        empty_bson = struct.pack("<iB", 5, 0)
        mismatched_reply = wbc.pack_msg_header(26, 99, 999, wbc.OP_MSG) + struct.pack("<I", 0) + b"\x00" + empty_bson

        class FakeSock:
            def __init__(self, payload: bytes) -> None:
                self._mv = memoryview(payload)
                self._pos = 0

            def setsockopt(self, *args) -> None:
                pass

            def sendall(self, data: bytes) -> None:
                pass

            def recv(self, n: int) -> bytes:
                chunk = bytes(self._mv[self._pos : self._pos + n])
                self._pos += len(chunk)
                return chunk

            def close(self) -> None:
                pass

        class FakeBson:
            @staticmethod
            def encode(doc):
                return empty_bson

            @staticmethod
            def decode(data):
                return {"ok": 1.0}

        with patch.object(wbc.socket, "create_connection", return_value=FakeSock(mismatched_reply)), patch.dict(
            sys.modules, {"bson": FakeBson}
        ):
            conn = wbc.WireOpMsgConnection("127.0.0.1", 27017)
            with self.assertRaises(ValueError):
                conn.command({"ping": 1})

    def test_invalid_frame_raises(self):
        with self.assertRaises(ValueError):
            wbc.unpack_msg_header(b"short")
        bad_op = wbc.pack_msg_header(21, 1, 0, 2004) + b"\x00" * 5
        with self.assertRaises(ValueError):
            wbc.parse_op_msg_frame(bad_op)


class CompatCoverageTests(unittest.TestCase):
    def _sample_catalog_and_report(self):
        catalog = {
            "catalog_version": "1.0.0",
            "catalog_name": "MongoDB Compatibility Catalog",
            "target_mongodb_version": "8.3.16",
            "categories": [
                {"id": "core_crud", "title": "Core CRUD", "description": "CRUD ops"},
                {"id": "wire_fail_closed", "title": "Fail Closed", "description": "Rejections"},
            ],
            "aggregation_rules": {
                "statuses": {st: f"Desc for {st}" for st in cc.VALID_STATUSES},
                "metrics": {
                    "verified_feature_coverage": "desc",
                    "core_crud_coverage": "desc",
                    "driver_compatibility": "desc",
                    "explicit_rejection_coverage": "desc",
                    "silent_ignore_violations": "desc",
                },
            },
            "out_of_scope": [
                {"id": "oos_1", "name": "Sharding", "reason": "Single node"},
            ],
            "features": [
                {
                    "id": "f_crud_ok",
                    "name": "insertOne",
                    "category": "core_crud",
                    "core_crud": True,
                    "status": "supported_verified",
                    "evidence_cases": ["pymongo/c_insert"],
                    "caveats": [],
                },
                {
                    "id": "f_crud_partial",
                    "name": "find projection",
                    "category": "core_crud",
                    "core_crud": True,
                    "status": "supported_partial",
                    "evidence_cases": ["node_driver/c_proj"],
                    "caveats": ["Positional $ unsupported"],
                },
                {
                    "id": "f_crud_not_impl",
                    "name": "bulkWrite",
                    "category": "core_crud",
                    "core_crud": True,
                    "status": "not_implemented",
                    "evidence_cases": [],
                    "caveats": [],
                },
                {
                    "id": "f_crud_unverified",
                    "name": "killCursors",
                    "category": "core_crud",
                    "core_crud": True,
                    "status": "unverified",
                    "evidence_cases": [],
                    "caveats": ["Implemented in engine"],
                },
                {
                    "id": "f_http_only",
                    "name": "ACID transactions",
                    "category": "wire_fail_closed",
                    "core_crud": False,
                    "status": "supported_http_only",
                    "evidence_cases": ["pymongo/c_tx"],
                    "caveats": [],
                    "http_alternative": "HTTP /api",
                    "wire_rejection_error": {"code": 20, "codeName": "IllegalOperation"},
                },
                {
                    "id": "f_fail_closed",
                    "name": "collation",
                    "category": "wire_fail_closed",
                    "core_crud": False,
                    "status": "fail_closed_unsupported",
                    "evidence_cases": ["mongoose_app/c_col"],
                    "caveats": [],
                    "wire_rejection_error": {"code": 2, "codeName": "INVALID_QUERY"},
                },
            ],
        }
        report = {
            "meta": {
                "real_mongo_version": "8.3.16",
                "driver_versions": {"pymongo": "4.20.3", "node_driver": "7.10.1", "mongoose_app": "9.13.7"},
            },
            "suites": {
                "pymongo": {"total": 2, "match": 2},
                "node_driver": {"total": 1, "match": 1},
                "mongoose_app": {"total": 1, "match": 1},
            },
            "overall": {"total": 4, "match": 4, "silent_ignore_violation": 0},
            "diffs": [],
            "cases": [
                {"suite": "pymongo", "id": "c_insert", "category": "crud", "kind": "parity", "status": "match"},
                {"suite": "node_driver", "id": "c_proj", "category": "crud", "kind": "parity", "status": "match"},
                {"suite": "pymongo", "id": "c_tx", "category": "unsupported_errors", "kind": "unsupported_must_error", "status": "match"},
                {"suite": "mongoose_app", "id": "c_col", "category": "unsupported_errors", "kind": "unsupported_must_error", "status": "match"},
            ],
            "raw": {
                "real": {
                    "pymongo": {
                        "driver_version": "4.20.3",
                        "cases": [
                            {"id": "c_insert", "kind": "parity", "ok": True, "result": {"insertedId": "1"}, "error": None},
                            {"id": "c_tx", "kind": "unsupported_must_error", "ok": True, "result": {"ok": 1}, "error": None},
                        ],
                    },
                    "node_driver": {
                        "driver_version": "7.10.1",
                        "cases": [{"id": "c_proj", "kind": "parity", "ok": True, "result": {"docs": [{"_id": 1}]}, "error": None}],
                    },
                    "mongoose_app": {
                        "driver_version": "9.13.7",
                        "cases": [
                            {"id": "c_col", "kind": "unsupported_must_error", "ok": True, "result": {"docs": []}, "error": None},
                        ],
                    },
                },
                "bloodb": {
                    "pymongo": {
                        "driver_version": "4.20.3",
                        "cases": [
                            {"id": "c_insert", "kind": "parity", "ok": True, "result": {"insertedId": "1"}, "error": None},
                            {"id": "c_tx", "kind": "unsupported_must_error", "ok": False, "error": {"code": 20, "codeName": "IllegalOperation", "message": "Transactions unsupported over Wire"}},
                        ],
                    },
                    "node_driver": {
                        "driver_version": "7.10.1",
                        "cases": [{"id": "c_proj", "kind": "parity", "ok": True, "result": {"docs": [{"_id": 1}]}, "error": None}],
                    },
                    "mongoose_app": {
                        "driver_version": "9.13.7",
                        "cases": [
                            {"id": "c_col", "kind": "unsupported_must_error", "ok": False, "error": {"code": 2, "codeName": "INVALID_QUERY", "message": "Collation unsupported"}},
                        ],
                    },
                },
            },
        }
        return catalog, report

    def test_exact_five_metrics_and_anti_inflation_separation(self):
        catalog, report = self._sample_catalog_and_report()
        cov = cc.evaluate_catalog(
            catalog,
            report,
            bloodb_version="0.3.0",
            bloodb_commit="abcdef1234567",
            last_verified_date="2026-12-30",
            strict=True,
        )
        self.assertEqual(cov["total_catalog_features"], 6)
        self.assertEqual(
            cov["status_counts"],
            {
                "supported_verified": 1,
                "supported_partial": 1,
                "supported_http_only": 1,
                "fail_closed_unsupported": 1,
                "not_implemented": 1,
                "unverified": 1,
            },
        )
        m = cov["metrics"]
        # fail_closed_unsupported and supported_partial must NOT inflate strict verified_feature_coverage
        vfc = m["verified_feature_coverage"]
        self.assertEqual(vfc["numerator"], 1)
        self.assertEqual(vfc["denominator"], 6)
        self.assertEqual(vfc["percent"], 16.67)
        self.assertEqual(vfc["including_partial_numerator"], 2)
        self.assertEqual(vfc["including_partial_percent"], 33.33)

        # core_crud_coverage: 1/4 strict, 2/4 incl. partial
        ccc = m["core_crud_coverage"]
        self.assertEqual(ccc["numerator"], 1)
        self.assertEqual(ccc["denominator"], 4)
        self.assertEqual(ccc["percent"], 25.0)
        self.assertEqual(ccc["including_partial_numerator"], 2)

        # driver_compatibility: 4/4 (100%)
        drv = m["driver_compatibility"]
        self.assertEqual(drv["overall"]["match"], 4)
        self.assertEqual(drv["overall"]["total"], 4)
        self.assertEqual(drv["overall"]["pass_rate_percent"], 100.0)
        self.assertEqual(drv["overall"]["by_kind"]["parity"], {"matched": 2, "total": 2})
        self.assertEqual(drv["overall"]["by_kind"]["unsupported_must_error"], {"matched": 2, "total": 2})

        # explicit_rejection_coverage: 2/3 (fail_closed_unsupported + supported_http_only verified, not_implemented unverified)
        erc = m["explicit_rejection_coverage"]
        self.assertEqual(erc["numerator"], 2)
        self.assertEqual(erc["denominator"], 3)
        self.assertEqual(erc["percent"], 66.67)
        self.assertEqual(erc["by_status"]["fail_closed_unsupported"], {"verified": 1, "total": 1})
        self.assertEqual(erc["by_status"]["supported_http_only"], {"verified": 1, "total": 1})
        self.assertEqual(erc["by_status"]["not_implemented"], {"verified": 0, "total": 1})

        self.assertEqual(m["silent_ignore_violations"], {"value": 0, "required": 0, "ok": True})

    def test_anti_inflation_validation_rejections(self):
        import copy

        def check_bad(mutator):
            cat, rep = self._sample_catalog_and_report()
            mutator(cat, rep)
            with self.assertRaises(cc.CoverageValidationError):
                cc.evaluate_catalog(
                    cat,
                    rep,
                    bloodb_version="0.3.0",
                    bloodb_commit="abcdef1234567",
                    last_verified_date="2026-12-30",
                    strict=True,
                )

        # supported_verified without evidence
        check_bad(lambda c, r: (
            c["features"][0].update({"evidence_cases": []}),
            c["features"].append({"id": "extra", "name": "e", "category": "core_crud", "core_crud": False, "status": "supported_verified", "evidence_cases": ["pymongo/c_insert"], "caveats": []}),
        ))
        # supported_verified with non-match evidence
        check_bad(lambda c, r: r["cases"][0].update({"status": "value_mismatch"}))
        # supported_partial without caveats
        check_bad(lambda c, r: c["features"][1].update({"caveats": []}))
        # fail_closed_unsupported without wire_rejection_error
        check_bad(lambda c, r: c["features"][5].pop("wire_rejection_error"))
        # fail_closed_unsupported with silent ignore
        check_bad(lambda c, r: r["cases"][3].update({"status": "silent_ignore_violation"}))
        # fail_closed_unsupported with mismatched error code
        check_bad(lambda c, r: r["raw"]["bloodb"]["mongoose_app"]["cases"][0]["error"].update({"code": 99}))
        # fail_closed_unsupported with None error code (no raw error code bypass!)
        check_bad(lambda c, r: r["raw"]["bloodb"]["mongoose_app"]["cases"][0]["error"].pop("code"))
        # fail_closed_unsupported with mismatched codeName
        check_bad(lambda c, r: r["raw"]["bloodb"]["mongoose_app"]["cases"][0]["error"].update({"codeName": "WrongCodeName"}))
        # supported_http_only without http_alternative
        check_bad(lambda c, r: c["features"][4].pop("http_alternative"))
        # not_implemented with evidence_cases
        check_bad(lambda c, r: c["features"][2].update({"evidence_cases": ["pymongo/c_insert"]}))
        # unverified with evidence_cases
        check_bad(lambda c, r: c["features"][3].update({"evidence_cases": ["pymongo/c_insert"]}))
        # orphan test case not referenced by any feature
        check_bad(lambda c, r: r["cases"].append({"suite": "pymongo", "id": "orphan_case", "category": "crud", "kind": "parity", "status": "match"}))
        # duplicate feature IDs
        check_bad(lambda c, r: c["features"].append(copy.deepcopy(c["features"][0])))
        # missing / unknown / mismatched real_mongo_version
        check_bad(lambda c, r: r["meta"].pop("real_mongo_version"))
        check_bad(lambda c, r: r["meta"].update({"real_mongo_version": "unknown"}))
        check_bad(lambda c, r: r["meta"].update({"real_mongo_version": "7.0.0"}))
        # invalid kind and raw.bloodb contradictions
        check_bad(lambda c, r: r["cases"][0].update({"kind": "bogus_kind"}))
        check_bad(lambda c, r: r["raw"]["bloodb"]["pymongo"]["cases"][0].update({"ok": False}))
        check_bad(lambda c, r: r["raw"]["bloodb"]["mongoose_app"]["cases"][0].update({"kind": "parity"}))

        # wire_rejection_verified MUST stay False on supported_verified feature with error_parity case
        cat_ep, rep_ep = self._sample_catalog_and_report()
        cat_ep["features"][0]["evidence_cases"] = ["pymongo/c_insert", "pymongo/c_ep"]
        rep_ep["cases"].append({"suite": "pymongo", "id": "c_ep", "category": "error_parity", "kind": "error_parity", "status": "match"})
        rep_ep["raw"]["real"]["pymongo"]["cases"].append(
            {"id": "c_ep", "kind": "error_parity", "ok": False, "error": {"code": 59, "codeName": "CommandNotFound", "message": "no such cmd"}}
        )
        rep_ep["raw"]["bloodb"]["pymongo"]["cases"].append(
            {"id": "c_ep", "kind": "error_parity", "ok": False, "error": {"code": 59, "codeName": "CommandNotFound", "message": "unknown cmd"}}
        )
        cov_ep = cc.evaluate_catalog(
            cat_ep,
            rep_ep,
            bloodb_version="0.3.0",
            bloodb_commit="abcdef1234567",
            last_verified_date="2026-12-30",
            strict=True,
        )
        self.assertFalse(cov_ep["features"][0]["wire_rejection_verified"])

    def test_build_render_check_roundtrip_and_tamper_detection(self):
        import copy
        import json
        import tempfile

        catalog, report = self._sample_catalog_and_report()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text('Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8")

            mc_dir = root / "scripts" / "mongo_compat"
            mc_dir.mkdir(parents=True)
            (mc_dir / "pymongo_suite.py").write_text(
                'def run():\n    cases = []\n    cases.append(make_case("c_insert", "crud", lambda: 1))\n    cases.append(make_case("c_tx", "unsupported_errors", lambda: 1, kind="unsupported_must_error"))\n',
                encoding="utf-8",
            )
            (mc_dir / "node_driver_suite.mjs").write_text(
                "cases.push(await makeCase('c_proj', 'crud', async () => 1));\n",
                encoding="utf-8",
            )
            (mc_dir / "mongoose_app_suite.mjs").write_text(
                "cases.push(await makeCase('c_col', 'unsupported_errors', async () => 1, { kind: 'unsupported_must_error' }));\n",
                encoding="utf-8",
            )
            cat_path = mc_dir / "compat_catalog.json"
            cat_path.write_text(json.dumps(catalog, indent=2), encoding="utf-8")

            rep_path = root / "report.json"
            rep_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

            (root / "README.md").write_text(
                f"# BlooDB\n\n{cc.README_BEGIN}\nold\n{cc.README_END}\n\n## Tail\n",
                encoding="utf-8",
            )

            cov_path = root / "benchmarks" / "results" / "compat_coverage.json"
            docs_path = root / "docs" / "compatibility.md"
            rdm_path = root / "README.md"

            rc_build = cc.main([
                "--repo-root", str(root),
                "build",
                "--report", str(rep_path),
                "--catalog", str(cat_path),
                "--out", str(cov_path),
                "--bloodb-commit", "deadbeef1234",
                "--date", "2026-12-30",
            ])
            self.assertEqual(rc_build, 0)
            rc_render = cc.main([
                "--repo-root", str(root),
                "render",
                "--coverage", str(cov_path),
                "--docs", str(docs_path),
                "--readme", str(rdm_path),
                "--write",
            ])
            self.assertEqual(rc_render, 0)
            rc_check = cc.main(["--repo-root", str(root), "check"])
            self.assertEqual(rc_check, 0)

            orig_cov_txt = cov_path.read_text(encoding="utf-8")
            orig_doc = docs_path.read_text(encoding="utf-8")
            orig_rdm = rdm_path.read_text(encoding="utf-8")
            orig_cov = json.loads(orig_cov_txt)

            def check_tampered_cov(mutator):
                bad = copy.deepcopy(orig_cov)
                mutator(bad)
                cov_path.write_text(json.dumps(bad, indent=2), encoding="utf-8")
                with self.assertRaises(cc.CoverageValidationError):
                    cc.verify_freshness(root)
                cov_path.write_text(orig_cov_txt, encoding="utf-8")

            # Tamper 1: docs/compatibility.md & README.md drift
            docs_path.write_text(orig_doc + "\ntampered\n", encoding="utf-8")
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(root)
            docs_path.write_text(orig_doc, encoding="utf-8")

            rdm_path.write_text(orig_rdm.replace("100.00%", "99.00%"), encoding="utf-8")
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(root)
            rdm_path.write_text(orig_rdm, encoding="utf-8")

            # Tamper 2: compat_catalog.json drift & duplicate feature IDs
            bad_cat = copy.deepcopy(catalog)
            bad_cat["features"][0]["name"] = "tampered"
            cat_path.write_text(json.dumps(bad_cat, indent=2), encoding="utf-8")
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(root)
            bad_cat_dup = copy.deepcopy(catalog)
            bad_cat_dup["features"].append(copy.deepcopy(catalog["features"][0]))
            cat_path.write_text(json.dumps(bad_cat_dup, indent=2), encoding="utf-8")
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(root)
            cat_path.write_text(json.dumps(catalog, indent=2), encoding="utf-8")

            # Tamper 3: bloodb_version, stored metrics, pass_rate_percent, by_kind, fabricated driver, driver_versions
            check_tampered_cov(lambda b: b.update({"bloodb_version": "9.9.9"}))
            check_tampered_cov(lambda b: b["metrics"]["verified_feature_coverage"].update({"percent": 99.99}))
            check_tampered_cov(lambda b: b["metrics"]["driver_compatibility"]["drivers"]["pymongo"].update({"pass_rate_percent": 12.34}))
            check_tampered_cov(lambda b: b["metrics"]["driver_compatibility"]["drivers"]["pymongo"]["by_kind"]["parity"].update({"matched": 0}))
            check_tampered_cov(lambda b: b["metrics"]["driver_compatibility"]["overall"]["by_kind"]["parity"].update({"matched": 0}))
            check_tampered_cov(lambda b: b["metrics"]["driver_compatibility"]["drivers"].update({"fake": copy.deepcopy(b["metrics"]["driver_compatibility"]["drivers"]["pymongo"])}))
            check_tampered_cov(lambda b: b["driver_versions"].update({"pymongo": "0.0.0"}))
            check_tampered_cov(lambda b: b["driver_versions"].pop("pymongo"))

            # Tamper 4: bool-as-int tampering (False == 0, True == 1)
            check_tampered_cov(lambda b: b["metrics"]["silent_ignore_violations"].update({"value": False}))
            check_tampered_cov(lambda b: b["metrics"]["driver_compatibility"]["overall"].update({"diffs": False}))
            check_tampered_cov(lambda b: b["status_counts"].update({"supported_verified": True}))

            # Tamper 5: forged evidence kind & None bloodb_error_code
            check_tampered_cov(lambda b: b["features"][0]["evidence"][0].update({"kind": "unsupported_must_error"}))
            check_tampered_cov(lambda b: b["features"][5]["evidence"][0].update({"bloodb_error_code": None}))
            check_tampered_cov(lambda b: b["features"][5]["evidence"][0].update({"bloodb_error_code_name": "WrongName"}))

            # Tamper 6: suite parser edge cases (unmapped kwarg, template literal, commented-out case)
            orig_py = (mc_dir / "pymongo_suite.py").read_text(encoding="utf-8")
            (mc_dir / "pymongo_suite.py").write_text(
                orig_py + '    cases.append(make_case(case_id="extra_kwarg", category="crud", fn=lambda: 1))\n',
                encoding="utf-8",
            )
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(root)
            (mc_dir / "pymongo_suite.py").write_text(orig_py, encoding="utf-8")

            orig_nd = (mc_dir / "node_driver_suite.mjs").read_text(encoding="utf-8")
            (mc_dir / "node_driver_suite.mjs").write_text(
                "// makeCase('commented_out', 'crud', async () => 1);\nconst s = \"makeCase('in_string', 'crud')\";\nfunction helper_makeCase() {}\nobj.makeCase('in_member', 'crud');\n"
                + orig_nd,
                encoding="utf-8",
            )
            extracted_nd = cc.extract_suite_cases(root)["node_driver"]
            self.assertEqual(extracted_nd, {"c_proj": "parity"})

            (mc_dir / "node_driver_suite.mjs").write_text(
                orig_nd + "cases.push(await makeCase(`tpl_case`, 'crud', async () => 1));\n",
                encoding="utf-8",
            )
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(root)

    def test_markdown_escaping_and_dirty_tree_guard(self):
        cat, rep = self._sample_catalog_and_report()
        cat["catalog_name"] = "MongoDB Compatibility Catalog"
        cat["categories"][0]["title"] = "Core\r\nCRUD"
        cat["categories"][0]["description"] = "Line1\nLine2"
        cat["aggregation_rules"]["statuses"]["supported_verified"] = "Status\r\nline2"
        cat["features"][0]["name"] = r"insert\|One"
        cat["features"][5]["wire_rejection_error"]["codeName"] = "BAD|NAME\r\nLINE2"
        rep["raw"]["bloodb"]["mongoose_app"]["cases"][0]["error"]["codeName"] = "BAD|NAME\r\nLINE2"
        rep["meta"]["driver_versions"]["pymongo"] = "4.20|evil\n"
        cov = cc.evaluate_catalog(
            cat,
            rep,
            bloodb_version="0.3|rc`1",
            bloodb_commit="abcdef1234567",
            last_verified_date="2026-12-30",
            strict=True,
        )
        doc_md = cc.render_compatibility_md(cov)
        rdm_md = cc.render_readme_section(cov)
        self.assertIn("4.20&#124;evil", doc_md)
        self.assertIn("4.20&#124;evil", rdm_md)
        self.assertIn("BAD&#124;NAME  LINE2", doc_md)
        self.assertIn("BAD&#124;NAME  LINE2", rdm_md)
        self.assertIn("``0.3&#124;rc`1``", doc_md)
        self.assertIn(r"insert\&#124;One", doc_md)
        self.assertIn("### Core  CRUD (`core_crud`)", doc_md)
        self.assertIn("\nLine1 Line2\n", doc_md)
        self.assertIn("- **`supported_verified`**: Status  line2", doc_md)
        self.assertEqual(cc._md_esc(r"a\|b"), r"a\&#124;b")
        self.assertEqual(cc._md_code("a`b"), "``a`b``")
        self.assertEqual(cc._md_code("`foo`"), "`` `foo` ``")
        self.assertEqual(cc._md_code("plain"), "`plain`")

        # Dirty-tree provenance guard refuses --update-scorecard when Blood or mongo_compat sources are dirty
        with patch.object(rc_mod, "_check_bloodb_sources_clean", return_value=[" M packages/wire/wire_mongo.blood"]):
            with patch.object(sys, "argv", ["run_compat.py", "--target", "both", "--strict", "--update-scorecard"]):
                self.assertEqual(rc_mod.main(), 2)
        with patch.object(
            rc_mod, "_check_bloodb_sources_clean", return_value=[" M scripts/mongo_compat/compat_catalog.json"]
        ):
            with patch.object(sys, "argv", ["run_compat.py", "--target", "both", "--strict", "--update-scorecard"]):
                self.assertEqual(rc_mod.main(), 2)

    def test_hardened_tamper_and_malformed_input_rejections(self):
        import copy
        import io
        import json
        import tempfile

        cat, rep = self._sample_catalog_and_report()

        def expect_eval_err(mutator):
            c, r = copy.deepcopy(cat), copy.deepcopy(rep)
            mutator(c, r)
            with self.assertRaises(cc.CoverageValidationError):
                cc.evaluate_catalog(
                    c,
                    r,
                    bloodb_version="0.3.0",
                    bloodb_commit="abcdef1234567",
                    last_verified_date="2026-12-30",
                    strict=True,
                )

        # parity case with error code or codeName
        expect_eval_err(lambda c, r: r["raw"]["bloodb"]["pymongo"]["cases"][0].update({"error": {"code": 2}}))
        expect_eval_err(
            lambda c, r: r["raw"]["bloodb"]["pymongo"]["cases"][0].update({"error": {"codeName": "BadValue"}})
        )
        # error_parity on supported_verified without positive int code or without codeName
        def add_sv_ep(c, r, err_obj):
            c["features"][0]["evidence_cases"].append("pymongo/c_ep")
            r["cases"].append({"suite": "pymongo", "id": "c_ep", "category": "error_parity", "kind": "error_parity", "status": "match"})
            r["raw"]["real"]["pymongo"]["cases"].append({"id": "c_ep", "kind": "error_parity", "ok": False, "error": {"code": 59, "codeName": "CommandNotFound", "message": "no cmd"}})
            r["raw"]["bloodb"]["pymongo"]["cases"].append({"id": "c_ep", "kind": "error_parity", "ok": False, "error": err_obj})

        expect_eval_err(lambda c, r: add_sv_ep(c, r, {"code": 0, "codeName": "Zero"}))
        expect_eval_err(lambda c, r: add_sv_ep(c, r, {"code": 59}))
        expect_eval_err(lambda c, r: add_sv_ep(c, r, {"code": 59, "codeName": ""}))
        # wire_rejection_error disallowed on not_implemented / supported_verified / unverified / supported_partial
        expect_eval_err(lambda c, r: c["features"][2].update({"wire_rejection_error": {"code": 2, "codeName": "X"}}))
        expect_eval_err(lambda c, r: c["features"][0].update({"wire_rejection_error": {"code": 2, "codeName": "X"}}))
        # extra keys inside wire_rejection_error
        expect_eval_err(lambda c, r: c["features"][5]["wire_rejection_error"].update({"extra": 1}))
        # unknown driver version in strict mode
        expect_eval_err(lambda c, r: r["meta"]["driver_versions"].update({"pymongo": "unknown"}))
        expect_eval_err(lambda c, r: r["meta"]["driver_versions"].update({"pymongo": "Unknown"}))
        # empty / non-string notes & http_alternative
        expect_eval_err(lambda c, r: c["features"][0].update({"notes": ""}))
        expect_eval_err(lambda c, r: c["features"][0].update({"notes": 123}))
        expect_eval_err(lambda c, r: c["features"][0].update({"http_alternative": 123}))
        expect_eval_err(lambda c, r: c["features"][4].update({"http_alternative": ""}))
        # malformed aggregation_rules
        expect_eval_err(lambda c, r: c.update({"aggregation_rules": {}}))
        expect_eval_err(lambda c, r: c["aggregation_rules"]["statuses"].pop("unverified"))
        expect_eval_err(lambda c, r: c["aggregation_rules"]["statuses"].update({"supported_verified": " "}))
        expect_eval_err(lambda c, r: c["aggregation_rules"]["metrics"].pop("silent_ignore_violations"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8"
            )
            mc_dir = root / "scripts" / "mongo_compat"
            mc_dir.mkdir(parents=True)
            (mc_dir / "pymongo_suite.py").write_text(
                'def run():\n    return [make_case("c_insert", "crud", lambda: 1), make_case("c_tx", "unsupported_errors", lambda: 1, kind="unsupported_must_error")]\n',
                encoding="utf-8",
            )
            (mc_dir / "node_driver_suite.mjs").write_text(
                "makeCase('c_proj', 'crud', async () => 1);\n", encoding="utf-8"
            )
            (mc_dir / "mongoose_app_suite.mjs").write_text(
                "makeCase('c_col', 'unsupported_errors', async () => 1, { kind: 'unsupported_must_error' });\n",
                encoding="utf-8",
            )
            cat_path = mc_dir / "compat_catalog.json"
            cat_path.write_text(json.dumps(cat, indent=2), encoding="utf-8")
            rep_path = root / "report.json"
            rep_path.write_text(json.dumps(rep, indent=2), encoding="utf-8")
            (root / "README.md").write_text(f"# T\n{cc.README_BEGIN}\nold\n{cc.README_END}\n", encoding="utf-8")
            cov_path = root / "benchmarks" / "results" / "compat_coverage.json"
            docs_path = root / "docs" / "compatibility.md"
            rdm_path = root / "README.md"

            self.assertEqual(
                cc.main([
                    "--repo-root", str(root), "build",
                    "--report", str(rep_path), "--catalog", str(cat_path), "--out", str(cov_path),
                    "--bloodb-commit", "ABCDEF1234", "--date", "2026-12-30", "--write-docs",
                ]),
                0,
            )
            self.assertEqual(cc.main(["--repo-root", str(root), "check"]), 0)
            orig_cov_txt = cov_path.read_text(encoding="utf-8")
            orig_cov = json.loads(orig_cov_txt)
            self.assertEqual(orig_cov["bloodb_commit"], "abcdef1234")
            orig_docs = docs_path.read_text(encoding="utf-8")
            orig_rdm = rdm_path.read_text(encoding="utf-8")

            def check_bad_cov(mutator):
                bad = copy.deepcopy(orig_cov)
                mutator(bad)
                cov_path.write_text(json.dumps(bad, indent=2), encoding="utf-8")
                with self.assertRaises(cc.CoverageValidationError):
                    cc.verify_freshness(root)
                cov_path.write_text(orig_cov_txt, encoding="utf-8")

            # Extra injected keys, uppercase commit, unknown driver version, missing suite, non-dict evidence, forged metrics
            check_bad_cov(lambda b: b.update({"extra_root": 1}))
            check_bad_cov(lambda b: b["features"][0].update({"extra_feat": 1}))
            check_bad_cov(lambda b: b["categories"][0].update({"extra_cat": 1}))
            check_bad_cov(lambda b: b["metrics"]["driver_compatibility"].update({"extra": 1}))
            check_bad_cov(lambda b: b["metrics"]["driver_compatibility"]["overall"].update({"extra": 1}))
            check_bad_cov(lambda b: b["metrics"]["driver_compatibility"]["drivers"]["pymongo"].update({"extra": 1}))
            check_bad_cov(lambda b: b["metrics"]["driver_compatibility"]["drivers"]["pymongo"]["by_kind"]["parity"].update({"extra": 1}))
            check_bad_cov(lambda b: b["features"][0]["evidence"][0].update({"extra_ev": 1}))
            check_bad_cov(lambda b: b.update({"bloodb_commit": "ABCDEF1234"}))
            check_bad_cov(lambda b: (b["driver_versions"].update({"pymongo": "unknown"}), b["metrics"]["driver_compatibility"]["drivers"]["pymongo"].update({"driver_version": "unknown"})))
            check_bad_cov(lambda b: b["metrics"]["driver_compatibility"]["drivers"]["pymongo"].pop("suite"))
            check_bad_cov(lambda b: b["features"][0].update({"evidence": ["not_a_dict"]}))
            check_bad_cov(lambda b: b["features"][0].update({"notes": ""}))

            # Non-dict root JSON in verify_freshness & render
            cov_path.write_text("[]", encoding="utf-8")
            with self.assertRaises(cc.CoverageValidationError):
                cc.verify_freshness(root)
            with patch.object(sys, "stderr", new_callable=io.StringIO):
                self.assertEqual(
                    cc.main([
                        "--repo-root", str(root), "render",
                        "--coverage", str(cov_path), "--docs", str(docs_path), "--readme", str(rdm_path), "--write",
                    ]),
                    1,
                )

            # render --write rejects forged metrics JSON without touching docs
            forged = copy.deepcopy(orig_cov)
            forged["metrics"]["verified_feature_coverage"]["percent"] = 99.99
            cov_path.write_text(json.dumps(forged, indent=2), encoding="utf-8")
            with patch.object(sys, "stderr", new_callable=io.StringIO):
                self.assertEqual(
                    cc.main([
                        "--repo-root", str(root), "render",
                        "--coverage", str(cov_path), "--docs", str(docs_path), "--readme", str(rdm_path), "--write",
                    ]),
                    1,
                )
            self.assertEqual(docs_path.read_text(encoding="utf-8"), orig_docs)
            self.assertEqual(rdm_path.read_text(encoding="utf-8"), orig_rdm)

    def test_suite_extractor_edge_cases(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mc = root / "scripts" / "mongo_compat"
            mc.mkdir(parents=True)

            # Valid tricky JS constructs: regex after if (...), regex containing ', regex /}/ inside ${...}, ternary with `kind :`, nested spread,
            # destructured object params with nested function-arg defaults in makeCase / makeUnsupportedCase definitions, and rest param inside callback
            valid_js = """
            async function makeCase(id, cat, fn = () => ({}), { kind = 'parity', dynamicFields = [] } = {}) {
                return makeCase(id, cat, fn);
            }
            async function makeUnsupportedCase(id, cat, fn = async () => {}, { extra = 1 } = {}) {
                return await makeCase(id, cat, fn, { kind: 'unsupported_must_error' });
            }
            if (ok) /makeCase('phantom_after_if', 'crud')/.test(x);
            while (ok) /'/.test(x);
            for (let i = 0; i < 1; i++) /makeCase('phantom_after_for', 'crud')/;
            const tpl = `${/}/.test(s)} ok`;
            cases.push(await makeCase('c1', 'crud', async (...cbArgs) => cbArgs.length, { meta: cond ? kind : 'error_parity', nested: { ...base } }));
            cases.push(await makeCase('c2', 'crud', async () => 1, { nested: { ...base }, kind: 'error_parity' }));
            """
            js_path = mc / "node_driver_suite.mjs"
            js_path.write_text(valid_js, encoding="utf-8")
            self.assertEqual(cc._extract_js_cases(js_path), {"c1": "parity", "c2": "error_parity"})

            # Invalid JS options constructs and top-level spread call arguments
            bad_js_snippets = [
                "makeCase('c1', 'crud', fn, { kind: 'parity', kind: 'error_parity' });",
                "makeCase('c1', 'crud', fn, { kind });",
                "makeCase('c1', 'crud', fn, { kind, other: 1 });",
                "makeCase('c1', 'crud', fn, { ...opts });",
                "makeCase('c1', 'crud', fn, { a: 1, ...opts });",
                "makeCase('c1', 'crud', fn, { ['kind']: 'error_parity' });",
                "makeCase('c1', 'crud', fn, { get kind() { return 'error_parity'; } });",
                "makeCase('c1', 'crud', fn, { get 'kind'() { return 'error_parity'; } });",
                "makeCase('c1', 'crud', fn, { set \"kind\"(v) {} });",
                "makeCase('c1', 'crud', fn, { async 'kind'() {} });",
                "makeCase('c1', 'crud', fn, { *kind() {} });",
                "makeCase('c1', 'crud', fn, { *'kind'() {} });",
                "makeCase('c1', 'crud', fn, { async *kind() {} });",
                "makeCase('c1', 'crud', fn, { async *\"kind\"() {} });",
                "makeCase('c1', 'crud', fn, ...opts);",
                "makeCase('c1', ...rest);",
                "makeCase(...args);",
                "makeUnsupportedCase('u1', 'unsupported_errors', setup, ...rest);",
            ]
            for snippet in bad_js_snippets:
                js_path.write_text(snippet, encoding="utf-8")
                with self.assertRaises(cc.CoverageValidationError, msg=snippet):
                    cc._extract_js_cases(js_path)

            # Python *args rejected
            py_path = mc / "pymongo_suite.py"
            py_path.write_text("make_case('c1', *rest)\n", encoding="utf-8")
            with self.assertRaises(cc.CoverageValidationError):
                cc._extract_pymongo_cases(py_path)

    def test_render_anti_bypass_and_null_extra_key_rejections(self):
        import copy
        import io
        import json
        import tempfile

        cat, rep = self._sample_catalog_and_report()
        base_cov = cc.evaluate_catalog(
            cat,
            rep,
            bloodb_version="0.3.0",
            bloodb_commit="abcdef1234567",
            last_verified_date="2026-12-30",
            strict=True,
        )
        # Valid coverage passes _validate_coverage_for_render
        cc._validate_coverage_for_render(copy.deepcopy(base_cov))

        def recompute_cov(cov_obj):
            re_drv = cov_obj["metrics"]["driver_compatibility"]
            cat_defs = [{"id": c["id"], "title": c["title"], "description": c["description"]} for c in cov_obj["categories"]]
            sc, cats_out, metrics_out = cc._compute_aggregates(cat_defs, cov_obj["features"], re_drv)
            cov_obj["status_counts"] = sc
            cov_obj["categories"] = cats_out
            cov_obj["metrics"] = metrics_out
            return cov_obj

        # 1a. render rejects 0-test overall["total"] == 0 even when aggregates are self-consistent
        zero_cov = copy.deepcopy(base_cov)
        for s, sd in zero_cov["metrics"]["driver_compatibility"]["drivers"].items():
            sd["total"] = 0
            sd["match"] = 0
            sd["diffs"] = 0
            sd["pass_rate_percent"] = 0.0
            sd["silent_ignore_violations"] = 0
            sd["by_kind"] = {k: {"matched": 0, "total": 0} for k in cc.CASE_KINDS}
        ov = zero_cov["metrics"]["driver_compatibility"]["overall"]
        ov["total"] = 0
        ov["match"] = 0
        ov["diffs"] = 0
        ov["pass_rate_percent"] = 0.0
        ov["silent_ignore_violations"] = 0
        ov["by_kind"] = {k: {"matched": 0, "total": 0} for k in cc.CASE_KINDS}
        for f in zero_cov["features"]:
            f["status"] = "unverified"
            f["evidence_cases"] = []
            f["evidence"] = []
            f["wire_rejection_verified"] = False
            f.pop("http_alternative", None)
            f.pop("wire_rejection_error", None)
        recompute_cov(zero_cov)
        with self.assertRaises(cc.CoverageValidationError):
            cc._validate_coverage_for_render(zero_cov)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cov_p = root / "cov.json"
            doc_p = root / "compatibility.md"
            rdm_p = root / "README.md"
            doc_p.write_text("KEEP_DOC", encoding="utf-8")
            rdm_p.write_text(f"{cc.README_BEGIN}\nKEEP_RDM\n{cc.README_END}\n", encoding="utf-8")
            cov_p.write_text(json.dumps(zero_cov), encoding="utf-8")
            with patch.object(sys, "stderr", new_callable=io.StringIO):
                self.assertEqual(
                    cc.main(["--repo-root", str(root), "render", "--coverage", str(cov_p), "--docs", str(doc_p), "--readme", str(rdm_p), "--write"]),
                    1,
                )
            self.assertEqual(doc_p.read_text(encoding="utf-8"), "KEEP_DOC")

        # 1b. render rejects ghost suite in feat["evidence"]
        ghost_cov = copy.deepcopy(base_cov)
        ghost_cov["features"][0]["evidence_cases"] = ["ghost_suite/c_ghost"]
        ghost_cov["features"][0]["evidence"] = [
            {"suite": "ghost_suite", "case_id": "c_ghost", "kind": "parity", "status": "match", "bloodb_error_code": None}
        ]
        recompute_cov(ghost_cov)
        with self.assertRaises(cc.CoverageValidationError):
            cc._validate_coverage_for_render(ghost_cov)

        # 1c. render rejects per-suite unique referenced cases exceeding drivers[s]["total"]
        over_ref_cov = copy.deepcopy(base_cov)
        over_ref_cov["features"][0]["evidence_cases"].append("pymongo/c_extra")
        over_ref_cov["features"][0]["evidence"].append(
            {"suite": "pymongo", "case_id": "c_extra", "kind": "parity", "status": "match", "bloodb_error_code": None}
        )
        recompute_cov(over_ref_cov)
        with self.assertRaises(cc.CoverageValidationError):
            cc._validate_coverage_for_render(over_ref_cov)

        # 1d. render rejects per-(suite, kind) unique matched count exceeding drivers[s]["by_kind"][kind]["matched"]
        bad_kind_cov = copy.deepcopy(base_cov)
        # node_driver has total=1, parity matched=1, unsupported_must_error matched=0
        bad_kind_cov["features"][5]["evidence_cases"] = ["node_driver/c_proj"]
        bad_kind_cov["features"][5]["evidence"] = [
            {
                "suite": "node_driver",
                "case_id": "c_proj",
                "kind": "unsupported_must_error",
                "status": "match",
                "bloodb_error_code": 2,
                "bloodb_error_code_name": "INVALID_QUERY",
            }
        ]
        recompute_cov(bad_kind_cov)
        with self.assertRaises(cc.CoverageValidationError):
            cc._validate_coverage_for_render(bad_kind_cov)

        # 1e. shared legitimate case across two features stays valid in _validate_coverage_for_render
        shared_cov = copy.deepcopy(base_cov)
        shared_cov["features"][1]["evidence_cases"].append("pymongo/c_insert")
        shared_cov["features"][1]["evidence"].append(copy.deepcopy(shared_cov["features"][0]["evidence"][0]))
        recompute_cov(shared_cov)
        cc._validate_coverage_for_render(shared_cov)

        # 2a. extra keys & non-strings in aggregation_rules / out_of_scope rejected by evaluate_catalog and render
        def expect_eval_and_render_err(cat_mut, cov_mut):
            c_bad = copy.deepcopy(cat)
            cat_mut(c_bad)
            with self.assertRaises(cc.CoverageValidationError):
                cc.evaluate_catalog(
                    c_bad,
                    rep,
                    bloodb_version="0.3.0",
                    bloodb_commit="abcdef1234567",
                    last_verified_date="2026-12-30",
                    strict=True,
                )
            v_bad = copy.deepcopy(base_cov)
            cov_mut(v_bad)
            with self.assertRaises(cc.CoverageValidationError):
                cc._validate_coverage_for_render(v_bad)

        expect_eval_and_render_err(
            lambda c: c["aggregation_rules"].update({"extra": 1}),
            lambda v: v["aggregation_rules"].update({"extra": 1}),
        )
        expect_eval_and_render_err(
            lambda c: c["aggregation_rules"]["metrics"].update({"extra_metric": "desc"}),
            lambda v: v["aggregation_rules"]["metrics"].update({"extra_metric": "desc"}),
        )
        expect_eval_and_render_err(
            lambda c: c["aggregation_rules"]["metrics"].update({"driver_compatibility": 123}),
            lambda v: v["aggregation_rules"]["metrics"].update({"driver_compatibility": 123}),
        )
        expect_eval_and_render_err(
            lambda c: c["out_of_scope"][0].update({"extra": "x"}),
            lambda v: v["out_of_scope"][0].update({"extra": "x"}),
        )

        # 2b. explicit None (null) for optional feature keys and parity bloodb_error_code_name rejected
        expect_eval_and_render_err(
            lambda c: c["features"][0].update({"notes": None}),
            lambda v: v["features"][0].update({"notes": None}),
        )
        expect_eval_and_render_err(
            lambda c: c["features"][0].update({"http_alternative": None}),
            lambda v: v["features"][0].update({"http_alternative": None}),
        )
        expect_eval_and_render_err(
            lambda c: c["features"][0].update({"wire_rejection_error": None}),
            lambda v: v["features"][0].update({"wire_rejection_error": None}),
        )
        expect_eval_and_render_err(
            lambda c: c["features"][4].update({"wire_rejection_error": None}),
            lambda v: v["features"][4].update({"wire_rejection_error": None}),
        )
        # Explicit bloodb_error_code_name: None on parity evidence
        parity_null_bname = copy.deepcopy(base_cov)
        parity_null_bname["features"][0]["evidence"][0]["bloodb_error_code_name"] = None
        with self.assertRaises(cc.CoverageValidationError):
            cc._validate_coverage_for_render(parity_null_bname)

        # 2c. verify_freshness rejects explicit null injection in compat_coverage.json alone
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8"
            )
            mc_dir = root / "scripts" / "mongo_compat"
            mc_dir.mkdir(parents=True)
            (mc_dir / "pymongo_suite.py").write_text(
                'def run():\n    return [make_case("c_insert", "crud", lambda: 1), make_case("c_tx", "unsupported_errors", lambda: 1, kind="unsupported_must_error")]\n',
                encoding="utf-8",
            )
            (mc_dir / "node_driver_suite.mjs").write_text(
                "makeCase('c_proj', 'crud', async () => 1);\n", encoding="utf-8"
            )
            (mc_dir / "mongoose_app_suite.mjs").write_text(
                "makeCase('c_col', 'unsupported_errors', async () => 1, { kind: 'unsupported_must_error' });\n",
                encoding="utf-8",
            )
            cat_path = mc_dir / "compat_catalog.json"
            cat_path.write_text(json.dumps(cat, indent=2), encoding="utf-8")
            rep_path = root / "report.json"
            rep_path.write_text(json.dumps(rep, indent=2), encoding="utf-8")
            (root / "README.md").write_text(f"# T\n{cc.README_BEGIN}\nold\n{cc.README_END}\n", encoding="utf-8")
            cov_path = root / "benchmarks" / "results" / "compat_coverage.json"
            docs_path = root / "docs" / "compatibility.md"
            self.assertEqual(
                cc.main([
                    "--repo-root", str(root), "build",
                    "--report", str(rep_path), "--catalog", str(cat_path), "--out", str(cov_path),
                    "--bloodb-commit", "abcdef1234567", "--date", "2026-12-30", "--write-docs",
                ]),
                0,
            )
            orig_cov_txt = cov_path.read_text(encoding="utf-8")
            orig_cov = json.loads(orig_cov_txt)
            for null_mut in (
                lambda b: b["features"][0].update({"notes": None}),
                lambda b: b["features"][0].update({"http_alternative": None}),
                lambda b: b["features"][0].update({"wire_rejection_error": None}),
                lambda b: b["features"][0]["evidence"][0].update({"bloodb_error_code_name": None}),
                lambda b: b["aggregation_rules"].update({"extra": 1}),
                lambda b: b["out_of_scope"][0].update({"extra": 1}),
            ):
                bad = copy.deepcopy(orig_cov)
                null_mut(bad)
                cov_path.write_text(json.dumps(bad, indent=2), encoding="utf-8")
                with self.assertRaises(cc.CoverageValidationError):
                    cc.verify_freshness(root)
                cov_path.write_text(orig_cov_txt, encoding="utf-8")
            self.assertTrue(docs_path.is_file())

    def test_run_compat_provenance_and_doc_write_guards(self):
        import copy
        import io
        import json
        import tempfile

        # _check_bloodb_sources_clean includes scripts/mongo_compat/
        with patch.object(rc_mod.subprocess, "run") as mock_run:
            mock_run.return_value.stdout = " M scripts/mongo_compat/compat_coverage.py\n"
            dirty = rc_mod._check_bloodb_sources_clean(Path("/tmp"))
            self.assertEqual(dirty, [" M scripts/mongo_compat/compat_coverage.py"])
            cmd = mock_run.call_args[0][0]
            self.assertIn("scripts/mongo_compat/", cmd)

        # --real-uri and partial --suites rejected for --update-scorecard
        for bad_argv in (
            ["run_compat.py", "--target", "both", "--update-scorecard", "--real-uri", "mongodb://127.0.0.1:27017"],
            ["run_compat.py", "--target", "both", "--update-scorecard", "--suites", "pymongo"],
        ):
            with patch.object(sys, "argv", bad_argv), patch.object(sys, "stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as cm:
                    rc_mod.main()
                self.assertEqual(cm.exception.code, 2)

        # Binary version mismatch fails fast with rc 2
        with patch.object(rc_mod, "_check_bloodb_sources_clean", return_value=[]), patch.object(
            rc_mod, "_rebuild_bloodb_from_head", return_value=None
        ), patch.object(
            rc_mod.Path, "is_file", return_value=True
        ), patch.object(rc_mod, "_detect_bloodb_binary_version", return_value="0.2.0"), patch.object(
            rc_mod, "read_bloodb_package_version", return_value="0.3.0"
        ), patch.object(
            sys, "argv", ["run_compat.py", "--target", "both", "--update-scorecard"]
        ), patch.object(
            sys, "stderr", new_callable=io.StringIO
        ):
            self.assertEqual(rc_mod.main(), 2)

        # Custom --coverage-out (and --no-write-docs) leaves repo docs untouched; CoverageValidationError exits 1
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8"
            )
            mc = root / "scripts" / "mongo_compat"
            mc.mkdir(parents=True)
            cat, rep = self._sample_catalog_and_report()
            for s_entry in rep["suites"].values():
                s_entry.update({
                    "bloodb_error": 0,
                    "type_mismatch": 0,
                    "value_mismatch": 0,
                    "error_code_mismatch": 0,
                    "silent_ignore_violation": 0,
                    "real_error": 0,
                })
            rep["overall"].update({
                "bloodb_error": 0,
                "type_mismatch": 0,
                "value_mismatch": 0,
                "error_code_mismatch": 0,
                "real_error": 0,
            })
            (mc / "compat_catalog.json").write_text(json.dumps(cat, indent=2), encoding="utf-8")
            (root / "docs").mkdir(parents=True)
            (root / "docs" / "compatibility.md").write_text("KEEP_DOCS", encoding="utf-8")
            (root / "README.md").write_text(f"# R\n{cc.README_BEGIN}\nKEEP_README\n{cc.README_END}\n", encoding="utf-8")
            fake_bin = root / "dist" / "bloodb"
            fake_bin.parent.mkdir(parents=True)
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            real_runs = copy.deepcopy(rep["raw"]["real"])
            bloodb_runs = copy.deepcopy(rep["raw"]["bloodb"])
            custom_cov = root / "tmp_cov.json"

            with patch.object(rc_mod, "REPO_ROOT", root), patch.object(
                rc_mod, "start_mongoms", return_value=(None, {"uri": "mongodb://127.0.0.1:27017", "mongoVersion": "8.3.16"})
            ), patch.object(rc_mod, "stop_mongoms", return_value=1.0), patch.object(
                rc_mod, "start_bloodb", return_value=(None, None, 7654, 27018, 1.0)
            ), patch.object(rc_mod, "stop_bloodb", return_value=(1.0, "")), patch.object(
                rc_mod, "_detect_git_commit", return_value="abcdef1234567"
            ), patch.object(
                rc_mod, "run_target_suites", side_effect=[real_runs, bloodb_runs]
            ), patch.object(
                rc_mod, "build_diff_report", return_value=copy.deepcopy(rep)
            ), patch.object(
                rc_mod, "render_markdown_report", return_value="# diff"
            ), patch.object(
                sys,
                "argv",
                [
                    "run_compat.py",
                    "--target", "both",
                    "--strict",
                    "--update-scorecard",
                    "--allow-dirty",
                    "--coverage-out", str(custom_cov),
                    "--out-dir", str(root / "out"),
                ],
            ):
                self.assertEqual(rc_mod.main(), 0)
            self.assertTrue(custom_cov.is_file())
            self.assertEqual((root / "docs" / "compatibility.md").read_text(encoding="utf-8"), "KEEP_DOCS")
            self.assertIn("KEEP_README", (root / "README.md").read_text(encoding="utf-8"))

            # --no-write-docs with default --coverage-out writes default coverage JSON while keeping docs untouched
            with patch.object(rc_mod, "REPO_ROOT", root), patch.object(
                rc_mod, "start_mongoms", return_value=(None, {"uri": "mongodb://127.0.0.1:27017", "mongoVersion": "8.3.16"})
            ), patch.object(rc_mod, "stop_mongoms", return_value=1.0), patch.object(
                rc_mod, "start_bloodb", return_value=(None, None, 7654, 27018, 1.0)
            ), patch.object(rc_mod, "stop_bloodb", return_value=(1.0, "")), patch.object(
                rc_mod, "_detect_git_commit", return_value="abcdef1234567"
            ), patch.object(
                rc_mod, "run_target_suites", side_effect=[real_runs, bloodb_runs]
            ), patch.object(
                rc_mod, "build_diff_report", return_value=copy.deepcopy(rep)
            ), patch.object(
                rc_mod, "render_markdown_report", return_value="# diff"
            ), patch.object(
                sys,
                "argv",
                [
                    "run_compat.py",
                    "--target", "both",
                    "--strict",
                    "--update-scorecard",
                    "--allow-dirty",
                    "--no-write-docs",
                    "--out-dir", str(root / "out"),
                ],
            ):
                self.assertEqual(rc_mod.main(), 0)
            self.assertTrue((root / cc.DEFAULT_COVERAGE_REL).is_file())
            self.assertEqual((root / "docs" / "compatibility.md").read_text(encoding="utf-8"), "KEEP_DOCS")
            self.assertIn("KEEP_README", (root / "README.md").read_text(encoding="utf-8"))

            # CoverageValidationError during evaluate_catalog returns exit code 1 with clean ERROR: message
            bad_rep = copy.deepcopy(rep)
            bad_rep["meta"]["real_mongo_version"] = "7.0.0"
            with patch.object(rc_mod, "REPO_ROOT", root), patch.object(
                rc_mod, "start_mongoms", return_value=(None, {"uri": "mongodb://127.0.0.1:27017", "mongoVersion": "7.0.0"})
            ), patch.object(rc_mod, "stop_mongoms", return_value=1.0), patch.object(
                rc_mod, "start_bloodb", return_value=(None, None, 7654, 27018, 1.0)
            ), patch.object(rc_mod, "stop_bloodb", return_value=(1.0, "")), patch.object(
                rc_mod, "_detect_git_commit", return_value="abcdef1234567"
            ), patch.object(
                rc_mod, "run_target_suites", side_effect=[real_runs, bloodb_runs]
            ), patch.object(
                rc_mod, "build_diff_report", return_value=bad_rep
            ), patch.object(
                rc_mod, "render_markdown_report", return_value="# diff"
            ), patch.object(
                sys,
                "argv",
                [
                    "run_compat.py",
                    "--target", "both",
                    "--strict",
                    "--update-scorecard",
                    "--allow-dirty",
                    "--no-write-docs",
                    "--out-dir", str(root / "out"),
                ],
            ), patch.object(
                sys, "stderr", new_callable=io.StringIO
            ) as err_buf:
                self.assertEqual(rc_mod.main(), 1)
                self.assertIn("ERROR:", err_buf.getvalue())

    def test_raw_real_missing_and_forged_status_rejected(self):
        import copy

        cat, rep = self._sample_catalog_and_report()

        def expect_err(mutator):
            c, r = copy.deepcopy(cat), copy.deepcopy(rep)
            mutator(c, r)
            with self.assertRaises(cc.CoverageValidationError):
                cc.evaluate_catalog(
                    c,
                    r,
                    bloodb_version="0.3.0",
                    bloodb_commit="abcdef1234567",
                    last_verified_date="2026-12-30",
                    strict=True,
                )

        # Missing raw.real entirely
        expect_err(lambda c, r: r["raw"].pop("real"))
        expect_err(lambda c, r: r.pop("raw"))
        # Missing single case in raw.real
        expect_err(lambda c, r: r["raw"]["real"]["pymongo"]["cases"].pop(0))
        # Forged status='match' when raw.real vs raw.bloodb disagree on parity value
        expect_err(lambda c, r: r["raw"]["bloodb"]["pymongo"]["cases"][0].update({"result": {"insertedId": "999"}}))
        # Forged status='match' when raw.bloodb silently ignores an unsupported_must_error case
        expect_err(lambda c, r: r["raw"]["bloodb"]["mongoose_app"]["cases"][0].update({"ok": True, "result": {"docs": []}, "error": None}))

    def test_update_scorecard_rejects_custom_bin_and_rebuilds_from_head(self):
        import copy
        import io
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8"
            )
            mc = root / "scripts" / "mongo_compat"
            mc.mkdir(parents=True)
            cat, rep = self._sample_catalog_and_report()
            (mc / "compat_catalog.json").write_text(json.dumps(cat, indent=2), encoding="utf-8")
            fake_bin = root / "dist" / "bloodb"
            fake_bin.parent.mkdir(parents=True)
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            custom_bin = root / "custom_bloodb"
            custom_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            # 1. Custom --bloodb-bin rejected without --allow-dirty (rc=2)
            with patch.object(rc_mod, "REPO_ROOT", root), patch.object(
                rc_mod, "_rebuild_bloodb_from_head"
            ) as mock_rebuild, patch.object(
                sys,
                "argv",
                ["run_compat.py", "--target", "both", "--update-scorecard", "--bloodb-bin", str(custom_bin)],
            ), patch.object(
                sys, "stderr", new_callable=io.StringIO
            ) as err_buf:
                self.assertEqual(rc_mod.main(), 2)
                self.assertIn("ERROR:", err_buf.getvalue())
                self.assertIn("--bloodb-bin", err_buf.getvalue())
                mock_rebuild.assert_not_called()

            # 2. Post-rebuild dirty tracked files fail closed with rc=2
            with patch.object(rc_mod, "REPO_ROOT", root), patch.object(
                rc_mod, "_check_bloodb_sources_clean", side_effect=[[], [" M package.lock"]]
            ), patch.object(
                rc_mod, "_rebuild_bloodb_from_head", return_value=None
            ) as mock_rebuild, patch.object(
                sys,
                "argv",
                ["run_compat.py", "--target", "both", "--update-scorecard"],
            ), patch.object(
                sys, "stderr", new_callable=io.StringIO
            ) as err_buf:
                self.assertEqual(rc_mod.main(), 2)
                self.assertIn("package.lock", err_buf.getvalue())
                mock_rebuild.assert_called_once_with(root)

            # 3. Clean rebuild runs _rebuild_bloodb_from_head BEFORE running suites
            call_order: list[str] = []
            real_runs = copy.deepcopy(rep["raw"]["real"])
            bloodb_runs = copy.deepcopy(rep["raw"]["bloodb"])

            def rec_rebuild(r_arg):
                call_order.append("rebuild")

            def rec_suites(target_name, *args, **kwargs):
                call_order.append(f"suites:{target_name}")
                return real_runs if target_name == "real" else bloodb_runs

            with patch.object(rc_mod, "REPO_ROOT", root), patch.object(
                rc_mod, "_check_bloodb_sources_clean", side_effect=[[], []]
            ), patch.object(
                rc_mod, "_rebuild_bloodb_from_head", side_effect=rec_rebuild
            ), patch.object(
                rc_mod, "_detect_bloodb_binary_version", return_value="0.3.0"
            ), patch.object(
                rc_mod, "start_mongoms", return_value=(None, {"uri": "mongodb://127.0.0.1:27017", "mongoVersion": "8.3.16"})
            ), patch.object(rc_mod, "stop_mongoms", return_value=1.0), patch.object(
                rc_mod, "start_bloodb", return_value=(None, None, 7654, 27018, 1.0)
            ), patch.object(rc_mod, "stop_bloodb", return_value=(1.0, "")), patch.object(
                rc_mod, "_detect_git_commit", return_value="abcdef1234567"
            ), patch.object(
                rc_mod, "run_target_suites", side_effect=rec_suites
            ), patch.object(
                sys,
                "argv",
                [
                    "run_compat.py",
                    "--target", "both",
                    "--strict",
                    "--update-scorecard",
                    "--no-write-docs",
                    "--coverage-out", str(root / "cov.json"),
                    "--out-dir", str(root / "out"),
                ],
            ):
                self.assertEqual(rc_mod.main(), 0)
            self.assertEqual(call_order, ["rebuild", "suites:real", "suites:bloodb"])

            # 4. _rebuild_bloodb_from_head adds ~/.blood/bin when blood not on PATH and raises RuntimeError on failure
            with patch.object(rc_mod.shutil, "which", return_value=None), patch.dict(
                rc_mod.os.environ, {"PATH": "/usr/bin"}, clear=True
            ), patch.object(rc_mod.subprocess, "run") as mock_run:
                mock_run.return_value.returncode = 0
                rc_mod._rebuild_bloodb_from_head(root)
                call_cmd = mock_run.call_args[0][0]
                call_env = mock_run.call_args[1]["env"]
                self.assertEqual(call_cmd, ["blood", "run", "scripts/build.blood"])
                self.assertEqual(mock_run.call_args[1]["cwd"], str(root))
                self.assertIn(str(Path.home() / ".blood" / "bin"), call_env["PATH"].split(rc_mod.os.pathsep))

                mock_run.return_value.returncode = 1
                mock_run.return_value.stderr = "build failed"
                mock_run.return_value.stdout = ""
                with self.assertRaises(RuntimeError):
                    rc_mod._rebuild_bloodb_from_head(root)

    def test_aggregate_pipeline_stage_ablation_all_five_stages_observable(self):
        repo_root = Path(__file__).resolve().parent.parent
        py_src = (repo_root / "scripts" / "mongo_compat" / "pymongo_suite.py").read_text(encoding="utf-8")
        nd_src = (repo_root / "scripts" / "mongo_compat" / "node_driver_suite.mjs").read_text(encoding="utf-8")
        for marker in ('"hr"', '"sales"', '"eng"', '"ops"', '"$match"', '"$group"', '"$sort"', '"$project"', '"$limit"'):
            self.assertIn(marker, py_src)
        for marker in ("'hr'", "'sales'", "'eng'", "'ops'", "$match", "$group", "$sort", "$project", "$limit"):
            self.assertIn(marker, nd_src)
        self.assertNotIn('{"$project": {"_id": 1, "total": 1, "cnt": 1}}', py_src)
        self.assertNotIn("{ $project: { _id: 1, total: 1, cnt: 1 } }", nd_src)

        docs = [
            {"_id": 1, "dept": "hr", "sal": 120},
            {"_id": 2, "dept": "sales", "sal": 150},
            {"_id": 3, "dept": "eng", "sal": 100},
            {"_id": 4, "dept": "eng", "sal": 200},
            {"_id": 5, "dept": "eng", "sal": 50},
            {"_id": 6, "dept": "ops", "sal": 50},
        ]

        def eval_pipeline(omit_stage: str | None = None) -> list[dict[str, object]]:
            rows = [dict(d) for d in docs]
            if omit_stage != "$match":
                rows = [d for d in rows if d["sal"] >= 100]
            if omit_stage != "$group":
                grouped: dict[object, dict[str, object]] = {}
                for d in rows:
                    k = d["dept"]
                    if k not in grouped:
                        grouped[k] = {"_id": k, "total": 0, "cnt": 0}
                    grouped[k]["total"] += d["sal"]
                    grouped[k]["cnt"] += 1
                rows = list(grouped.values())
            if omit_stage != "$sort":
                # Sort by (total desc, _id asc); missing total sorts before numbers as None/0
                rows = sorted(rows, key=lambda d: (-(d["total"]) if "total" in d else 1, str(d["_id"])))
            if omit_stage != "$project":
                rows = [{k: d[k] for k in ("_id", "total") if k in d} for d in rows]
            if omit_stage != "$limit":
                rows = rows[:2]
            return rows

        full = eval_pipeline()
        self.assertEqual(full, [{"_id": "eng", "total": 300}, {"_id": "sales", "total": 150}])
        for stage in ("$match", "$group", "$sort", "$project", "$limit"):
            ablated = eval_pipeline(omit_stage=stage)
            self.assertNotEqual(ablated, full, msg=f"Omitting {stage} did not change aggregate_pipeline output")

    def test_live_repo_compat_catalog_structure_and_classifications(self):
        import json

        repo_root = Path(__file__).resolve().parent.parent
        catalog = json.loads((repo_root / cc.DEFAULT_CATALOG_REL).read_text(encoding="utf-8"))
        _, cat_map = cc._validate_catalog_structure(catalog)
        by_id = {f["id"]: f for f in catalog["features"]}
        self.assertEqual(by_id["cmd_drop_indexes"]["status"], "supported_partial")
        self.assertTrue(by_id["cmd_drop_indexes"]["caveats"])
        self.assertIn("pymongo/index_vs_collscan_equivalence", by_id["idx_create_indexes"]["evidence_cases"])
        self.assertIn("node_driver/index_vs_collscan_equivalence", by_id["idx_create_indexes"]["evidence_cases"])
        self.assertIn("isMaster live-verified", by_id["wire_handshake_meta"]["name"])
        self.assertIn("query_update.blood", by_id["crud_find_projection"]["caveats"][0])
        for fid, feat in by_id.items():
            self.assertIn(feat["category"], cat_map, msg=fid)
            if feat["status"] in ("fail_closed_unsupported", "supported_http_only") and feat.get("wire_rejection_error") is not None:
                cc._validate_wire_rejection_error(feat["wire_rejection_error"], fid)
            elif feat["status"] not in ("fail_closed_unsupported", "supported_http_only"):
                self.assertIsNone(feat.get("wire_rejection_error"), msg=fid)

    def test_live_repo_suite_case_extraction_matches_97_cases(self):
        repo_root = Path(__file__).resolve().parent.parent
        extracted = cc.extract_suite_cases(repo_root)
        self.assertEqual(len(extracted["pymongo"]), 42)
        self.assertEqual(len(extracted["node_driver"]), 42)
        self.assertEqual(len(extracted["mongoose_app"]), 13)
        self.assertEqual(sum(len(v) for v in extracted.values()), 97)
        self.assertEqual(list(extracted["pymongo"].keys()), list(extracted["node_driver"].keys()))
        self.assertEqual(extracted["pymongo"], extracted["node_driver"])

    def test_compat_svg_deterministic_dynamic_and_xml_escaping(self):
        import copy
        import xml.etree.ElementTree as ET

        repo_root = Path(__file__).resolve().parent.parent
        live_cov = cc.verify_freshness(repo_root)

        for theme in ("dark", "light"):
            svg_p = repo_root / cc.SVG_COMPAT_FILES[theme]
            self.assertTrue(svg_p.is_file())
            rendered_a = cc.render_compat_svg(live_cov, theme)
            rendered_b = cc.render_compat_svg(live_cov, theme)
            self.assertEqual(rendered_a, rendered_b)
            self.assertEqual(svg_p.read_text(encoding="utf-8"), rendered_a)
            root = ET.fromstring(rendered_a)
            self.assertEqual(root.tag.split("}")[-1], "svg")
            self.assertIn(cc.COMPAT_THEMES[theme]["bg"], rendered_a)
            self.assertIn(cc.COMPAT_THEMES[theme]["panel"], rendered_a)

        # Mutated fixture: non-100% pass rate with diffs, custom category, XML special characters
        cat, rep = self._sample_catalog_and_report()
        cov = cc.evaluate_catalog(
            cat,
            rep,
            bloodb_version='0.3.2-rc1&"beta"<1>',
            bloodb_commit="abcdef1234567",
            last_verified_date="2026-12-31",
            strict=True,
        )
        mut = copy.deepcopy(cov)
        mut["target_mongodb_version"] = '9.0&"special"<x>'
        drv_py = mut["metrics"]["driver_compatibility"]["drivers"]["pymongo"]
        drv_py["driver_name"] = 'Python <pymongo> & "bson"'
        drv_py["match"] = 1
        drv_py["diffs"] = 1
        drv_py["pass_rate_percent"] = 50.0
        drv_py["by_kind"]["parity"]["matched"] = 0
        ov = mut["metrics"]["driver_compatibility"]["overall"]
        ov["match"] = 3
        ov["diffs"] = 1
        ov["pass_rate_percent"] = 75.0
        ov["by_kind"]["parity"]["matched"] = 1
        mut["categories"].append(
            {
                "id": "custom_cat",
                "title": 'Custom & <Special> "Category" Name Exceeding Twenty Eight Chars',
                "description": "Custom",
                "counts": {
                    "supported_verified": 2,
                    "supported_partial": 0,
                    "supported_http_only": 0,
                    "fail_closed_unsupported": 0,
                    "not_implemented": 1,
                    "unverified": 0,
                    "total": 3,
                },
            }
        )

        for theme in ("dark", "light"):
            svg_txt = cc.render_compat_svg(mut, theme)
            cc._validate_svg_xml(svg_txt, f"mut_{theme}")
            root = ET.fromstring(svg_txt)
            self.assertEqual(root.tag.split("}")[-1], "svg")
            self.assertIn("0.3.2-rc1&amp;&quot;beta&quot;&lt;1&gt;", svg_txt)
            self.assertIn("9.0&amp;&quot;special&quot;&lt;x&gt;", svg_txt)
            self.assertIn("Python &lt;pymongo&gt; &amp; &quot;bson&quot;...", svg_txt)
            self.assertIn("1/2", svg_txt)
            self.assertIn("1 diffs", svg_txt)
            self.assertIn("3/4 (75.0%)", svg_txt)
            self.assertIn(cc.COMPAT_THEMES[theme]["diff_red"], svg_txt)
            self.assertIn("Custom &amp; &lt;Special&gt; &quot;Category&quot; N...", svg_txt)

    def test_compat_svg_missing_tamper_and_atomic_write_guards(self):
        import io
        import json
        import tempfile

        cat, rep = self._sample_catalog_and_report()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8"
            )
            mc_dir = root / "scripts" / "mongo_compat"
            mc_dir.mkdir(parents=True)
            (mc_dir / "pymongo_suite.py").write_text(
                'def run():\n    return [make_case("c_insert", "crud", lambda: 1), make_case("c_tx", "unsupported_errors", lambda: 1, kind="unsupported_must_error")]\n',
                encoding="utf-8",
            )
            (mc_dir / "node_driver_suite.mjs").write_text(
                "makeCase('c_proj', 'crud', async () => 1);\n", encoding="utf-8"
            )
            (mc_dir / "mongoose_app_suite.mjs").write_text(
                "makeCase('c_col', 'unsupported_errors', async () => 1, { kind: 'unsupported_must_error' });\n",
                encoding="utf-8",
            )
            cat_path = mc_dir / "compat_catalog.json"
            cat_path.write_text(json.dumps(cat, indent=2), encoding="utf-8")
            rep_path = root / "report.json"
            rep_path.write_text(json.dumps(rep, indent=2), encoding="utf-8")
            rdm_path = root / "README.md"
            rdm_path.write_text(f"# T\n{cc.README_BEGIN}\nold\n{cc.README_END}\n", encoding="utf-8")

            cov_path = root / cc.DEFAULT_COVERAGE_REL
            docs_path = root / cc.DEFAULT_DOCS_REL
            svg_dir = root / cc.DEFAULT_SVG_DIR_REL

            self.assertEqual(
                cc.main([
                    "--repo-root", str(root), "build",
                    "--report", str(rep_path), "--catalog", str(cat_path), "--out", str(cov_path),
                    "--bloodb-commit", "abcdef1234567", "--date", "2026-12-30", "--write-docs",
                ]),
                0,
            )
            self.assertEqual(cc.main(["--repo-root", str(root), "check"]), 0)
            self.assertEqual(cc.main(["--repo-root", str(root), "render", "--check"]), 0)

            for theme in ("dark", "light"):
                svg_p = svg_dir / cc.SVG_COMPAT_FILENAMES[theme]
                orig_svg = svg_p.read_text(encoding="utf-8")

                # Tampered SVG content rejected by both `check` and `render --check`
                svg_p.write_text(orig_svg.replace("127", "999") + "<!-- tampered -->", encoding="utf-8")
                with patch.object(sys, "stderr", new_callable=io.StringIO):
                    self.assertEqual(cc.main(["--repo-root", str(root), "check"]), 1)
                    self.assertEqual(cc.main(["--repo-root", str(root), "render", "--check"]), 1)

                # Invalid XML rejected
                svg_p.write_text("<svg><broken", encoding="utf-8")
                with patch.object(sys, "stderr", new_callable=io.StringIO):
                    self.assertEqual(cc.main(["--repo-root", str(root), "check"]), 1)
                    self.assertEqual(cc.main(["--repo-root", str(root), "render", "--check"]), 1)

                # Missing SVG rejected
                svg_p.unlink()
                with patch.object(sys, "stderr", new_callable=io.StringIO):
                    self.assertEqual(cc.main(["--repo-root", str(root), "check"]), 1)
                    self.assertEqual(cc.main(["--repo-root", str(root), "render", "--check"]), 1)

                svg_p.write_text(orig_svg, encoding="utf-8")

            # Broken README markers in `render --write` must NOT partially write SVGs or docs/compatibility.md
            docs_path.write_text("KEEP_DOC_SENTINEL", encoding="utf-8")
            for theme in ("dark", "light"):
                (svg_dir / cc.SVG_COMPAT_FILENAMES[theme]).write_text("<svg>KEEP_SVG_SENTINEL</svg>", encoding="utf-8")
            rdm_path.write_text("# Broken README without markers\n", encoding="utf-8")

            with patch.object(sys, "stderr", new_callable=io.StringIO):
                self.assertEqual(cc.main(["--repo-root", str(root), "render", "--write"]), 1)
            self.assertEqual(docs_path.read_text(encoding="utf-8"), "KEEP_DOC_SENTINEL")
            for theme in ("dark", "light"):
                self.assertEqual(
                    (svg_dir / cc.SVG_COMPAT_FILENAMES[theme]).read_text(encoding="utf-8"),
                    "<svg>KEEP_SVG_SENTINEL</svg>",
                )

    def test_run_compat_update_scorecard_svg_sync_and_no_write_guards(self):
        import copy
        import json
        import tempfile

        cat, rep = self._sample_catalog_and_report()
        for s_entry in rep["suites"].values():
            s_entry.update({
                "bloodb_error": 0,
                "type_mismatch": 0,
                "value_mismatch": 0,
                "error_code_mismatch": 0,
                "silent_ignore_violation": 0,
                "real_error": 0,
            })
        rep["overall"].update({
            "bloodb_error": 0,
            "type_mismatch": 0,
            "value_mismatch": 0,
            "error_code_mismatch": 0,
            "real_error": 0,
        })

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8"
            )
            mc = root / "scripts" / "mongo_compat"
            mc.mkdir(parents=True)
            (mc / "compat_catalog.json").write_text(json.dumps(cat, indent=2), encoding="utf-8")
            (root / "docs").mkdir(parents=True)
            (root / "docs" / "compatibility.md").write_text("KEEP_DOCS", encoding="utf-8")
            (root / "README.md").write_text(f"# R\n{cc.README_BEGIN}\nKEEP_README\n{cc.README_END}\n", encoding="utf-8")
            svg_dir = root / cc.DEFAULT_SVG_DIR_REL
            svg_dir.mkdir(parents=True)
            for theme, fname in cc.SVG_COMPAT_FILENAMES.items():
                (svg_dir / fname).write_text(f"KEEP_{theme}", encoding="utf-8")
            fake_bin = root / "dist" / "bloodb"
            fake_bin.parent.mkdir(parents=True)
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            real_runs = copy.deepcopy(rep["raw"]["real"])
            bloodb_runs = copy.deepcopy(rep["raw"]["bloodb"])

            def run_with_argv(argv):
                with patch.object(rc_mod, "REPO_ROOT", root), patch.object(
                    rc_mod, "start_mongoms", return_value=(None, {"uri": "mongodb://127.0.0.1:27017", "mongoVersion": "8.3.16"})
                ), patch.object(rc_mod, "stop_mongoms", return_value=1.0), patch.object(
                    rc_mod, "start_bloodb", return_value=(None, None, 7654, 27018, 1.0)
                ), patch.object(rc_mod, "stop_bloodb", return_value=(1.0, "")), patch.object(
                    rc_mod, "_detect_git_commit", return_value="abcdef1234567"
                ), patch.object(
                    rc_mod, "run_target_suites", side_effect=[real_runs, bloodb_runs]
                ), patch.object(
                    rc_mod, "build_diff_report", return_value=copy.deepcopy(rep)
                ), patch.object(
                    rc_mod, "render_markdown_report", return_value="# diff"
                ), patch.object(sys, "argv", argv):
                    return rc_mod.main()

            # 1. Custom --coverage-out leaves SVGs and docs untouched
            custom_cov = root / "custom_cov.json"
            self.assertEqual(
                run_with_argv([
                    "run_compat.py", "--target", "both", "--strict", "--update-scorecard",
                    "--allow-dirty", "--coverage-out", str(custom_cov), "--out-dir", str(root / "out1"),
                ]),
                0,
            )
            self.assertTrue(custom_cov.is_file())
            self.assertEqual((root / "docs" / "compatibility.md").read_text(encoding="utf-8"), "KEEP_DOCS")
            for theme, fname in cc.SVG_COMPAT_FILENAMES.items():
                self.assertEqual((svg_dir / fname).read_text(encoding="utf-8"), f"KEEP_{theme}")

            # 2. --no-write-docs with default --coverage-out leaves SVGs and docs untouched
            self.assertEqual(
                run_with_argv([
                    "run_compat.py", "--target", "both", "--strict", "--update-scorecard",
                    "--allow-dirty", "--no-write-docs", "--out-dir", str(root / "out2"),
                ]),
                0,
            )
            self.assertEqual((root / "docs" / "compatibility.md").read_text(encoding="utf-8"), "KEEP_DOCS")
            for theme, fname in cc.SVG_COMPAT_FILENAMES.items():
                self.assertEqual((svg_dir / fname).read_text(encoding="utf-8"), f"KEEP_{theme}")

            # 3. Default path without --no-write-docs updates docs, README, and BOTH compat SVGs
            self.assertEqual(
                run_with_argv([
                    "run_compat.py", "--target", "both", "--strict", "--update-scorecard",
                    "--allow-dirty", "--out-dir", str(root / "out3"),
                ]),
                0,
            )
            cov_data = json.loads((root / cc.DEFAULT_COVERAGE_REL).read_text(encoding="utf-8"))
            self.assertEqual(
                (root / cc.DEFAULT_DOCS_REL).read_text(encoding="utf-8"),
                cc.render_compatibility_md(cov_data),
            )
            self.assertIn("assets/svg/compat-scorecard-dark.svg", (root / cc.DEFAULT_README_REL).read_text(encoding="utf-8"))
            for theme, fname in cc.SVG_COMPAT_FILENAMES.items():
                svg_txt = (svg_dir / fname).read_text(encoding="utf-8")
                cc._validate_svg_xml(svg_txt, fname)
                self.assertEqual(svg_txt, cc.render_compat_svg(cov_data, theme))

    def _build_validated_render_coverage(
        self,
        *,
        cat_defs: list[dict[str, object]],
        features: list[dict[str, object]],
        drivers: dict[str, dict[str, object]],
    ) -> dict[str, object]:
        ov_total = sum(int(d["total"]) for d in drivers.values())
        ov_match = sum(int(d["match"]) for d in drivers.values())
        ov_diffs = sum(int(d["diffs"]) for d in drivers.values())
        ov_silent = sum(int(d["silent_ignore_violations"]) for d in drivers.values())
        ov_bk = {k: {"matched": 0, "total": 0} for k in cc.CASE_KINDS}
        for d in drivers.values():
            for k in cc.CASE_KINDS:
                ov_bk[k]["matched"] += int(d["by_kind"][k]["matched"])
                ov_bk[k]["total"] += int(d["by_kind"][k]["total"])
        drv = {
            "overall": {
                "total": ov_total,
                "match": ov_match,
                "diffs": ov_diffs,
                "pass_rate_percent": cc._pct(ov_match, ov_total),
                "silent_ignore_violations": ov_silent,
                "by_kind": ov_bk,
            },
            "drivers": drivers,
        }
        status_counts, categories_out, metrics = cc._compute_aggregates(cat_defs, features, drv)
        cov = {
            "schema_version": cc.SCHEMA_VERSION,
            "catalog_name": cc.CATALOG_NAME,
            "catalog_version": "1.0.0",
            "target_mongodb_version": "8.3.16",
            "bloodb_version": "0.3.1",
            "bloodb_commit": "abcdef1234567",
            "total_catalog_features": len(features),
            "last_verified_date": "2026-12-30",
            "driver_versions": {s: str(d["driver_version"]) for s, d in drivers.items()},
            "aggregation_rules": {
                "statuses": {st: f"Desc for {st}" for st in cc.VALID_STATUSES},
                "metrics": {mk: f"Formula for {mk}" for mk in cc.METRIC_KEYS},
            },
            "out_of_scope": [{"id": "oos_1", "name": "Sharding", "reason": "Single node"}],
            "status_counts": status_counts,
            "metrics": metrics,
            "categories": categories_out,
            "features": features,
        }
        cc._validate_coverage_for_render(cov)
        return cov

    def test_svg_direct_1decimal_rounding_97_of_135(self):
        cat_defs = [{"id": "core_crud", "title": "Core CRUD", "description": "CRUD"}]
        ev_one = {
            "suite": "pymongo",
            "case_id": "c_ok",
            "kind": "parity",
            "status": "match",
            "bloodb_error_code": None,
        }
        features = []
        for i in range(97):
            features.append(
                {
                    "id": f"f_ok_{i}",
                    "name": f"Op {i}",
                    "category": "core_crud",
                    "core_crud": True,
                    "status": "supported_verified",
                    "evidence_cases": ["pymongo/c_ok"],
                    "caveats": [],
                    "wire_rejection_verified": False,
                    "evidence": [dict(ev_one)],
                }
            )
        for i in range(38):
            features.append(
                {
                    "id": f"f_ni_{i}",
                    "name": f"NI {i}",
                    "category": "core_crud",
                    "core_crud": True,
                    "status": "not_implemented",
                    "evidence_cases": [],
                    "caveats": [],
                    "wire_rejection_verified": False,
                    "evidence": [],
                }
            )
        drivers = {
            "pymongo": {
                "suite": "pymongo",
                "driver_name": "Python `pymongo`",
                "driver_version": "4.20.3",
                "total": 135,
                "match": 97,
                "diffs": 38,
                "pass_rate_percent": cc._pct(97, 135),
                "silent_ignore_violations": 0,
                "by_kind": {
                    "parity": {"matched": 97, "total": 135},
                    "error_parity": {"matched": 0, "total": 0},
                    "unsupported_must_error": {"matched": 0, "total": 0},
                },
            }
        }
        cov = self._build_validated_render_coverage(cat_defs=cat_defs, features=features, drivers=drivers)
        self.assertEqual(cov["metrics"]["verified_feature_coverage"]["percent"], 71.85)
        for theme in ("dark", "light"):
            svg_txt = cc.render_compat_svg(cov, theme)
            cc._validate_svg_xml(svg_txt, f"97_135_{theme}")
            self.assertIn("Overall: 97/135 (71.9%)", svg_txt)
            self.assertIn("Core CRUD 71.9% (97/135)", svg_txt)
            self.assertIn("Verified 97/135 (71.9%)", svg_txt)
            self.assertIn("Incl. partial 97/135 (71.9%)", svg_txt)
            self.assertNotIn("71.8%", svg_txt)

    def test_svg_multirow_drivers_zero_muted_and_progress_bars(self):
        import xml.etree.ElementTree as ET

        cat_defs = [{"id": "core_crud", "title": "Core CRUD", "description": "CRUD"}]
        features = [
            {
                "id": "f1",
                "name": "insertOne",
                "category": "core_crud",
                "core_crud": True,
                "status": "supported_verified",
                "evidence_cases": ["pymongo/c_ok"],
                "caveats": [],
                "wire_rejection_verified": False,
                "evidence": [
                    {
                        "suite": "pymongo",
                        "case_id": "c_ok",
                        "kind": "parity",
                        "status": "match",
                        "bloodb_error_code": None,
                    }
                ],
            }
        ]
        drivers = {
            "pymongo": {
                "suite": "pymongo",
                "driver_name": "Python `pymongo`",
                "driver_version": "4.20.3",
                "total": 42,
                "match": 40,
                "diffs": 2,
                "pass_rate_percent": cc._pct(40, 42),
                "silent_ignore_violations": 0,
                "by_kind": {
                    "parity": {"matched": 30, "total": 32},
                    "error_parity": {"matched": 10, "total": 10},
                    "unsupported_must_error": {"matched": 0, "total": 0},
                },
            },
            "node_driver": {
                "suite": "node_driver",
                "driver_name": "Node.js `mongodb`",
                "driver_version": "7.10.1",
                "total": 42,
                "match": 42,
                "diffs": 0,
                "pass_rate_percent": cc._pct(42, 42),
                "silent_ignore_violations": 0,
                "by_kind": {
                    "parity": {"matched": 42, "total": 42},
                    "error_parity": {"matched": 0, "total": 0},
                    "unsupported_must_error": {"matched": 0, "total": 0},
                },
            },
            "mongoose_app": {
                "suite": "mongoose_app",
                "driver_name": "Node.js `mongoose`",
                "driver_version": "9.13.7",
                "total": 0,
                "match": 0,
                "diffs": 0,
                "pass_rate_percent": 0.0,
                "silent_ignore_violations": 0,
                "by_kind": {
                    "parity": {"matched": 0, "total": 0},
                    "error_parity": {"matched": 0, "total": 0},
                    "unsupported_must_error": {"matched": 0, "total": 0},
                },
            },
            "go_driver": {
                "suite": "go_driver",
                "driver_name": "Go `mongo-driver`",
                "driver_version": "2.1.0",
                "total": 40,
                "match": 10,
                "diffs": 30,
                "pass_rate_percent": cc._pct(10, 40),
                "silent_ignore_violations": 0,
                "by_kind": {
                    "parity": {"matched": 10, "total": 40},
                    "error_parity": {"matched": 0, "total": 0},
                    "unsupported_must_error": {"matched": 0, "total": 0},
                },
            },
        }
        cov = self._build_validated_render_coverage(cat_defs=cat_defs, features=features, drivers=drivers)

        for theme in ("dark", "light"):
            pal = cc.COMPAT_THEMES[theme]
            svg_txt = cc.render_compat_svg(cov, theme)
            cc._validate_svg_xml(svg_txt, f"4drv_{theme}")
            root = ET.fromstring(svg_txt)

            rects = [el for el in root.iter() if el.tag.split("}")[-1] == "rect"]
            for r in rects:
                self.assertGreaterEqual(float(r.get("width")), 0.0)
                self.assertGreaterEqual(float(r.get("height")), 0.0)

            panels = [r for r in rects if r.get("x") == "20" and r.get("width") == "800"]
            self.assertEqual(len(panels), 2)
            self.assertEqual(float(panels[0].get("y")), 60.0)
            self.assertEqual(float(panels[0].get("height")), 164.0)
            self.assertEqual(float(panels[1].get("y")), 234.0)

            cards = [r for r in rects if r.get("height") == "58" and r.get("fill") == pal["card"]]
            self.assertEqual(len(cards), 4)
            self.assertEqual([float(c.get("y")) for c in cards], [86.0, 86.0, 86.0, 154.0])
            for c in cards:
                self.assertGreater(float(c.get("width")), 250.0)

            zero_texts = [
                el
                for el in root.iter()
                if el.tag.split("}")[-1] == "text" and el.text == "0/0" and el.get("text-anchor") == "end"
            ]
            self.assertEqual(len(zero_texts), 1)
            self.assertEqual(zero_texts[0].get("fill"), pal["muted"])

            # Verify progress bar tracks & foreground fills for 40/42 (pymongo) and 10/40 (go_driver)
            py_track = [r for r in rects if float(r.get("y")) == 112.0 and r.get("fill") == pal["track"]][0]
            py_fg = [r for r in rects if float(r.get("y")) == 112.0 and r.get("x") == py_track.get("x") and r.get("fill") != pal["track"]][0]
            py_tw = float(py_track.get("width"))
            py_fw = float(py_fg.get("width"))
            self.assertGreater(py_fw, 0.0)
            self.assertLess(py_fw, py_tw)
            self.assertEqual(py_fw, round(py_tw * (40.0 / 42.0), 1))

            go_track = [r for r in rects if float(r.get("y")) == 180.0 and r.get("fill") == pal["track"]][0]
            go_fg = [r for r in rects if float(r.get("y")) == 180.0 and r.get("x") == go_track.get("x") and r.get("fill") != pal["track"]][0]
            go_tw = float(go_track.get("width"))
            go_fw = float(go_fg.get("width"))
            self.assertGreater(go_fw, 0.0)
            self.assertLess(go_fw, go_tw)
            self.assertEqual(go_fw, round(go_tw * (10.0 / 40.0), 1))

    def test_svg_zero_category_and_tiny_1_of_100000_segment(self):
        import xml.etree.ElementTree as ET

        cat_defs = [
            {"id": "zero_cat", "title": "Empty Category", "description": ""},
            {"id": "tiny_cat", "title": "Tiny Ratio Category", "description": ""},
        ]
        ev_one = {
            "suite": "pymongo",
            "case_id": "c_ok",
            "kind": "parity",
            "status": "match",
            "bloodb_error_code": None,
        }
        features = [
            {
                "id": "f_tiny_ok",
                "name": "Tiny Verified",
                "category": "tiny_cat",
                "core_crud": False,
                "status": "supported_verified",
                "evidence_cases": ["pymongo/c_ok"],
                "caveats": [],
                "wire_rejection_verified": False,
                "evidence": [ev_one],
            }
        ] + [
            {
                "id": f"f_tiny_ni_{i}",
                "name": f"NI {i}",
                "category": "tiny_cat",
                "core_crud": False,
                "status": "not_implemented",
                "evidence_cases": [],
                "caveats": [],
                "wire_rejection_verified": False,
                "evidence": [],
            }
            for i in range(99999)
        ]
        drivers = {
            "pymongo": {
                "suite": "pymongo",
                "driver_name": "Python `pymongo`",
                "driver_version": "4.20.3",
                "total": 1,
                "match": 1,
                "diffs": 0,
                "pass_rate_percent": 100.0,
                "silent_ignore_violations": 0,
                "by_kind": {
                    "parity": {"matched": 1, "total": 1},
                    "error_parity": {"matched": 0, "total": 0},
                    "unsupported_must_error": {"matched": 0, "total": 0},
                },
            }
        }
        cov = self._build_validated_render_coverage(cat_defs=cat_defs, features=features, drivers=drivers)
        svg_txt = cc.render_compat_svg(cov, "dark")
        cc._validate_svg_xml(svg_txt, "tiny_1_100000")
        root = ET.fromstring(svg_txt)

        texts = [el.text for el in root.iter() if el.tag.split("}")[-1] == "text" and el.text]
        self.assertIn("0/0", texts)

        clip_groups = {
            el.get("clip-path"): list(el)
            for el in root.iter()
            if el.tag.split("}")[-1] == "g" and el.get("clip-path")
        }
        self.assertNotIn("url(#compat-bar-0)", clip_groups)
        self.assertIn("url(#compat-bar-1)", clip_groups)
        segs = clip_groups["url(#compat-bar-1)"]
        self.assertEqual(len(segs), 2)
        s0_x, s0_w = float(segs[0].get("x")), float(segs[0].get("width"))
        s1_x, s1_w = float(segs[1].get("x")), float(segs[1].get("width"))
        self.assertGreaterEqual(s0_w, 1.0)
        self.assertGreaterEqual(s1_w, 1.0)
        self.assertAlmostEqual(s0_x, 252.0, places=2)
        self.assertAlmostEqual(s1_x, s0_x + s0_w, places=2)
        self.assertAlmostEqual(s1_x + s1_w, 252.0 + 370.0, places=2)

    def test_validate_svg_xml_rejects_nan_inf_and_negative_rect(self):
        bad_svgs = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 nan 100" width="100" height="100"/>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="inf" height="100"/>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100"><rect x="0" y="0" width="-1" height="10"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100"><rect x="0" y="0" width="10" height="-0.1"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100"><rect x="0" y="0" width="nan" height="10"/></svg>',
        )
        for bad in bad_svgs:
            with self.assertRaises(cc.CoverageValidationError):
                cc._validate_svg_xml(bad, "bad_test")

    def test_custom_svg_dir_markdown_references_and_checks(self):
        import io
        import json
        import tempfile

        cat, rep = self._sample_catalog_and_report()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8"
            )
            mc_dir = root / "scripts" / "mongo_compat"
            mc_dir.mkdir(parents=True)
            (mc_dir / "pymongo_suite.py").write_text(
                'def run():\n    return [make_case("c_insert", "crud", lambda: 1), make_case("c_tx", "unsupported_errors", lambda: 1, kind="unsupported_must_error")]\n',
                encoding="utf-8",
            )
            (mc_dir / "node_driver_suite.mjs").write_text(
                "makeCase('c_proj', 'crud', async () => 1);\n", encoding="utf-8"
            )
            (mc_dir / "mongoose_app_suite.mjs").write_text(
                "makeCase('c_col', 'unsupported_errors', async () => 1, { kind: 'unsupported_must_error' });\n",
                encoding="utf-8",
            )
            cat_path = mc_dir / "compat_catalog.json"
            cat_path.write_text(json.dumps(cat, indent=2), encoding="utf-8")
            rep_path = root / "report.json"
            rep_path.write_text(json.dumps(rep, indent=2), encoding="utf-8")
            rdm_path = root / "README.md"
            rdm_path.write_text(f"# T\n{cc.README_BEGIN}\nold\n{cc.README_END}\n", encoding="utf-8")
            cov_path = root / cc.DEFAULT_COVERAGE_REL
            docs_path = root / cc.DEFAULT_DOCS_REL

            self.assertEqual(
                cc.main([
                    "--repo-root", str(root), "build",
                    "--report", str(rep_path), "--catalog", str(cat_path), "--out", str(cov_path),
                    "--bloodb-commit", "abcdef1234567", "--date", "2026-12-30",
                ]),
                0,
            )

            custom_svg = "custom/charts"
            self.assertEqual(
                cc.main(["--repo-root", str(root), "render", "--write", "--svg-dir", custom_svg]),
                0,
            )
            self.assertTrue((root / custom_svg / "compat-scorecard-dark.svg").is_file())
            self.assertTrue((root / custom_svg / "compat-scorecard-light.svg").is_file())

            doc_txt = docs_path.read_text(encoding="utf-8")
            rdm_txt = rdm_path.read_text(encoding="utf-8")
            self.assertIn("../custom/charts/compat-scorecard-dark.svg", doc_txt)
            self.assertIn("../custom/charts/compat-scorecard-light.svg", doc_txt)
            self.assertIn("custom/charts/compat-scorecard-dark.svg", rdm_txt)
            self.assertIn("custom/charts/compat-scorecard-light.svg", rdm_txt)

            self.assertEqual(
                cc.main(["--repo-root", str(root), "render", "--check", "--svg-dir", custom_svg]),
                0,
            )
            self.assertEqual(
                cc.main(["--repo-root", str(root), "check", "--svg-dir", custom_svg]),
                0,
            )
            # Default svg-dir check must fail since docs/README reference custom/charts
            with patch.object(sys, "stderr", new_callable=io.StringIO):
                self.assertEqual(cc.main(["--repo-root", str(root), "render", "--check"]), 1)

            # Same-directory docs + svg-dir emits bare filenames with no leading slash
            same_dir = root / "bundle"
            self.assertEqual(
                cc.main([
                    "--repo-root", str(root), "render", "--write",
                    "--docs", "bundle/compat.md",
                    "--svg-dir", "bundle",
                ]),
                0,
            )
            bundle_doc = (same_dir / "compat.md").read_text(encoding="utf-8")
            self.assertIn('srcset="compat-scorecard-dark.svg"', bundle_doc)
            self.assertIn('src="compat-scorecard-light.svg"', bundle_doc)
            self.assertNotIn('srcset="/compat-scorecard', bundle_doc)
            self.assertEqual(
                cc.main([
                    "--repo-root", str(root), "render", "--check",
                    "--docs", "bundle/compat.md",
                    "--svg-dir", "bundle",
                ]),
                0,
            )

    def test_atomic_publication_file_blocker_and_mid_publish_rollback(self):
        import io
        import json
        import os
        import tempfile

        cat, rep = self._sample_catalog_and_report()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app" / "bloodb").mkdir(parents=True)
            (root / "app" / "bloodb" / "package.blood").write_text(
                'Package {\n    name: "bloodb"\n    version: "0.3.0"\n}\n', encoding="utf-8"
            )
            mc_dir = root / "scripts" / "mongo_compat"
            mc_dir.mkdir(parents=True)
            (mc_dir / "pymongo_suite.py").write_text(
                'def run():\n    return [make_case("c_insert", "crud", lambda: 1), make_case("c_tx", "unsupported_errors", lambda: 1, kind="unsupported_must_error")]\n',
                encoding="utf-8",
            )
            (mc_dir / "node_driver_suite.mjs").write_text(
                "makeCase('c_proj', 'crud', async () => 1);\n", encoding="utf-8"
            )
            (mc_dir / "mongoose_app_suite.mjs").write_text(
                "makeCase('c_col', 'unsupported_errors', async () => 1, { kind: 'unsupported_must_error' });\n",
                encoding="utf-8",
            )
            cat_path = mc_dir / "compat_catalog.json"
            cat_path.write_text(json.dumps(cat, indent=2), encoding="utf-8")
            rep_path = root / "report.json"
            rep_path.write_text(json.dumps(rep, indent=2), encoding="utf-8")

            cov_path = root / cc.DEFAULT_COVERAGE_REL
            docs_path = root / cc.DEFAULT_DOCS_REL
            rdm_path = root / cc.DEFAULT_README_REL
            svg_dir = root / cc.DEFAULT_SVG_DIR_REL
            cov_path.parent.mkdir(parents=True, exist_ok=True)
            docs_path.parent.mkdir(parents=True, exist_ok=True)
            svg_dir.mkdir(parents=True, exist_ok=True)

            sentinel_cov = '{"sentinel": true}\n'
            sentinel_doc = "SENTINEL_DOCS"
            sentinel_rdm = f"# T\n{cc.README_BEGIN}\nSENTINEL_README\n{cc.README_END}\n"
            sentinel_dark = "<svg>SENTINEL_DARK</svg>"
            cov_path.write_text(sentinel_cov, encoding="utf-8")
            docs_path.write_text(sentinel_doc, encoding="utf-8")
            rdm_path.write_text(sentinel_rdm, encoding="utf-8")
            (svg_dir / "compat-scorecard-dark.svg").write_text(sentinel_dark, encoding="utf-8")

            # 1. --svg-dir pointing to an existing regular file fails before touching any file
            blocker_file = root / "blocker_file"
            blocker_file.write_text("I_AM_A_FILE", encoding="utf-8")
            sample_cov = cc.evaluate_catalog(
                cat, rep, bloodb_version="0.3.0", bloodb_commit="abcdef1234567", last_verified_date="2026-12-30", strict=True
            )
            valid_cov_path = root / "valid_cov.json"
            valid_cov_path.write_text(json.dumps(sample_cov, indent=2), encoding="utf-8")

            with patch.object(sys, "stderr", new_callable=io.StringIO) as err_buf:
                rc = cc.main([
                    "--repo-root", str(root), "render", "--write",
                    "--coverage", str(valid_cov_path),
                    "--svg-dir", str(blocker_file),
                ])
            self.assertEqual(rc, 1)
            self.assertIn("ERROR:", err_buf.getvalue())
            self.assertEqual(docs_path.read_text(encoding="utf-8"), sentinel_doc)
            self.assertEqual(rdm_path.read_text(encoding="utf-8"), sentinel_rdm)
            self.assertEqual(blocker_file.read_text(encoding="utf-8"), "I_AM_A_FILE")

            # 2. Simulated OSError mid-publication rolls back compat_coverage.json, docs, README, and dark SVG
            real_replace = os.replace

            def failing_replace(src, dst):
                if str(dst).endswith("compat-scorecard-light.svg"):
                    raise OSError("simulated disk full")
                return real_replace(src, dst)

            with patch.object(cc.os, "replace", side_effect=failing_replace), patch.object(
                sys, "stderr", new_callable=io.StringIO
            ) as err_buf:
                rc = cc.main([
                    "--repo-root", str(root), "build",
                    "--report", str(rep_path), "--catalog", str(cat_path), "--out", str(cov_path),
                    "--bloodb-commit", "abcdef1234567", "--date", "2026-12-30", "--write-docs",
                ])
            self.assertEqual(rc, 1)
            self.assertIn("ERROR:", err_buf.getvalue())
            self.assertEqual(cov_path.read_text(encoding="utf-8"), sentinel_cov)
            self.assertEqual(docs_path.read_text(encoding="utf-8"), sentinel_doc)
            self.assertEqual(rdm_path.read_text(encoding="utf-8"), sentinel_rdm)
            self.assertEqual((svg_dir / "compat-scorecard-dark.svg").read_text(encoding="utf-8"), sentinel_dark)
            self.assertFalse((svg_dir / "compat-scorecard-light.svg").exists())
            leftover_tmps = [p for p in root.rglob("*.tmp")]
            self.assertEqual(leftover_tmps, [])


if __name__ == "__main__":
    unittest.main()
