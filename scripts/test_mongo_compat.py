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


if __name__ == "__main__":
    unittest.main()
