#!/usr/bin/env python3
"""Symmetric PyMongo compatibility test suite."""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import os
import re
import sys
import time
import uuid
from typing import Any, Callable

import pymongo
from bson import Binary, Decimal128, Int64, MaxKey, MinKey, ObjectId, Regex, Timestamp
from bson.binary import UuidRepresentation
from pymongo import MongoClient, ReturnDocument
from pymongo.collation import Collation
from pymongo.errors import BulkWriteError, OperationFailure

EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)

_REGEX_FLAG_BITS = (
    (re.IGNORECASE, "i"),
    (re.LOCALE, "l"),
    (re.MULTILINE, "m"),
    (re.DOTALL, "s"),
    (re.UNICODE, "u"),
    (re.VERBOSE, "x"),
)


def _decode_regex_flags(flags: int) -> str:
    return "".join(ch for bit, ch in _REGEX_FLAG_BITS if flags & bit)


def encode_bson(val: Any) -> Any:
    """Losslessly convert PyMongo/BSON values into canonical $bsonType JSON."""
    if val is None or isinstance(val, (bool, str)):
        return val
    if isinstance(val, ObjectId):
        return {"$bsonType": "objectId", "oid": str(val).lower()}
    if isinstance(val, uuid.UUID):
        return {
            "$bsonType": "binData",
            "subType": 4,
            "base64": base64.b64encode(val.bytes).decode("ascii"),
        }
    if isinstance(val, Binary):
        return {
            "$bsonType": "binData",
            "subType": int(val.subtype),
            "base64": base64.b64encode(bytes(val)).decode("ascii"),
        }
    if isinstance(val, (bytes, bytearray)):
        return {
            "$bsonType": "binData",
            "subType": 0,
            "base64": base64.b64encode(bytes(val)).decode("ascii"),
        }
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        ms = (dt.astimezone(timezone.utc) - EPOCH_UTC) // timedelta(milliseconds=1)
        return {"$bsonType": "date", "ms": int(ms)}
    if isinstance(val, Decimal128):
        return {"$bsonType": "decimal", "value": str(val)}
    if isinstance(val, Int64):
        return {"$bsonType": "long", "value": str(int(val))}
    if isinstance(val, int):
        if -2147483648 <= val <= 2147483647:
            return {"$bsonType": "int", "value": val}
        return {"$bsonType": "long", "value": str(val)}
    if isinstance(val, float):
        if math.isnan(val):
            return {"$bsonType": "double", "value": "NaN"}
        if math.isinf(val):
            return {"$bsonType": "double", "value": "Infinity" if val > 0 else "-Infinity"}
        if val == 0.0 and math.copysign(1.0, val) < 0:
            return {"$bsonType": "double", "value": "-0.0"}
        return {"$bsonType": "double", "value": val}
    if isinstance(val, Regex):
        return {
            "$bsonType": "regex",
            "pattern": val.pattern,
            "options": _decode_regex_flags(int(val.flags)),
        }
    if isinstance(val, Timestamp):
        return {"$bsonType": "timestamp", "t": int(val.time), "i": int(val.inc)}
    if isinstance(val, MinKey):
        return {"$bsonType": "minKey"}
    if isinstance(val, MaxKey):
        return {"$bsonType": "maxKey"}
    if isinstance(val, dict):
        return {str(k): encode_bson(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [encode_bson(x) for x in val]
    return str(val)


def extract_error(exc: Exception, *, setup_failed: bool = False) -> dict[str, Any]:
    code = getattr(exc, "code", None)
    details = getattr(exc, "details", None)
    code_name = None
    if isinstance(exc, BulkWriteError) and isinstance(exc.details, dict):
        w_errs = exc.details.get("writeErrors") or []
        if w_errs:
            code = w_errs[0].get("code", code)
            code_name = w_errs[0].get("codeName")
    if isinstance(details, dict):
        if code is None:
            code = details.get("code")
        code_name = code_name or details.get("codeName")
        write_errs = details.get("writeErrors")
        if code is None and isinstance(write_errs, list) and write_errs:
            code = write_errs[0].get("code")
            code_name = code_name or write_errs[0].get("codeName")
    err_obj: dict[str, Any] = {
        "code": None if setup_failed else (int(code) if isinstance(code, int) and not isinstance(code, bool) else None),
        "codeName": code_name,
        "message": str(exc) or exc.__class__.__name__,
    }
    if setup_failed:
        err_obj["setup_failed"] = True
    return err_obj


def run_suite(uri: str, timeout_ms: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    client = MongoClient(
        uri,
        serverSelectionTimeoutMS=timeout_ms,
        connectTimeoutMS=timeout_ms,
        socketTimeoutMS=timeout_ms,
        uuidRepresentation="standard",
    )

    def get_db():
        return client.get_default_database(default="bloodb")

    def make_case(
        case_id: str,
        category: str,
        fn: Callable[[], Any],
        kind: str = "parity",
        dynamic_fields: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        try:
            raw = fn()
            return {
                "id": case_id,
                "category": category,
                "kind": kind,
                "dynamic_fields": list(dynamic_fields),
                "ok": True,
                "result": encode_bson(raw),
                "error": None,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "id": case_id,
                "category": category,
                "kind": kind,
                "dynamic_fields": list(dynamic_fields),
                "ok": False,
                "result": None,
                "error": extract_error(exc),
            }

    def make_unsupported_case(
        case_id: str,
        category: str,
        setup_fn: Callable[[], Any],
        target_fn: Callable[[Any], Any],
    ) -> dict[str, Any]:
        try:
            ctx = setup_fn()
        except Exception as setup_exc:  # noqa: BLE001
            return {
                "id": case_id,
                "category": category,
                "kind": "unsupported_must_error",
                "dynamic_fields": [],
                "ok": False,
                "result": None,
                "error": extract_error(setup_exc, setup_failed=True),
            }
        return make_case(case_id, category, lambda: target_fn(ctx), kind="unsupported_must_error")

    try:
        cases: list[dict[str, Any]] = []

        def fresh_col(name: str):
            return get_db()[name]

        # ---------------- CRUD ----------------
        def c_insert_one_auto_id():
            col = fresh_col("py_insert_auto")
            res = col.insert_one({"name": "alice", "n": 1})
            doc = col.find_one({"_id": res.inserted_id})
            return {"insertedId": res.inserted_id, "doc": doc}

        cases.append(make_case("insert_one_auto_id", "crud", c_insert_one_auto_id, dynamic_fields=("insertedId", "doc._id")))

        def c_insert_one_custom_id():
            col = fresh_col("py_insert_custom")
            res = col.insert_one({"_id": "custom-1", "v": 42})
            return {"insertedId": res.inserted_id, "doc": col.find_one({"_id": "custom-1"})}

        cases.append(make_case("insert_one_custom_id", "crud", c_insert_one_custom_id))

        def c_insert_many_ordered_ok():
            col = fresh_col("py_insert_many_ok")
            res = col.insert_many(
                [{"_id": "m1", "x": 1}, {"_id": "m2", "x": 2}, {"_id": "m3", "x": 3}],
                ordered=True,
            )
            docs = list(col.find({}).sort("_id", 1))
            return {"insertedIds": res.inserted_ids, "docs": docs}

        cases.append(make_case("insert_many_ordered_ok", "crud", c_insert_many_ordered_ok))

        def c_insert_many_ordered_dup_key():
            col = fresh_col("py_insert_many_ord_dup")
            col.insert_one({"_id": "dup", "x": 0})
            err_code = None
            inserted_count = None
            try:
                col.insert_many(
                    [{"_id": "o1", "x": 1}, {"_id": "dup", "x": 99}, {"_id": "o2", "x": 2}],
                    ordered=True,
                )
            except BulkWriteError as bwe:
                err_code = extract_error(bwe)["code"]
                inserted_count = bwe.details.get("nInserted")
            docs = list(col.find({}).sort("_id", 1))
            return {"errorCode": err_code, "insertedCount": inserted_count, "docs": docs}

        cases.append(make_case("insert_many_ordered_dup_key", "crud", c_insert_many_ordered_dup_key))

        def c_insert_many_unordered_dup_key():
            col = fresh_col("py_insert_many_unord_dup")
            col.insert_one({"_id": "dup", "x": 0})
            err_code = None
            inserted_count = None
            try:
                col.insert_many(
                    [{"_id": "u1", "x": 1}, {"_id": "dup", "x": 99}, {"_id": "u2", "x": 2}],
                    ordered=False,
                )
            except BulkWriteError as bwe:
                err_code = extract_error(bwe)["code"]
                inserted_count = bwe.details.get("nInserted")
            docs = list(col.find({}).sort("_id", 1))
            return {"errorCode": err_code, "insertedCount": inserted_count, "docs": docs}

        cases.append(make_case("insert_many_unordered_dup_key", "crud", c_insert_many_unordered_dup_key))

        def c_find_one_and_filter_ops():
            col = fresh_col("py_filters")
            col.insert_many([
                {"_id": "a", "n": 10, "tag": "alpha", "opt": True},
                {"_id": "b", "n": 20, "tag": "beta"},
                {"_id": "c", "n": 30, "tag": "alp-2", "opt": False},
                {"_id": "d", "n": 40, "tag": "gamma", "opt": True},
            ])
            return {
                "one": col.find_one({"_id": "b"}),
                "gt_lt": list(col.find({"n": {"$gt": 10, "$lt": 40}}).sort("_id", 1)),
                "gte_lte": list(col.find({"n": {"$gte": 20, "$lte": 30}}).sort("_id", 1)),
                "in_nin": list(col.find({"tag": {"$in": ["alpha", "gamma", "beta"], "$nin": ["beta"]}}).sort("_id", 1)),
                "ne": list(col.find({"tag": {"$ne": "beta"}}).sort("_id", 1)),
                "and_or": list(col.find({"$and": [{"n": {"$gte": 20}}, {"$or": [{"tag": "beta"}, {"opt": True}]}]}).sort("_id", 1)),
                "exists": list(col.find({"opt": {"$exists": True}}).sort("_id", 1)),
                "regex": list(col.find({"tag": {"$regex": "^alp"}}).sort("_id", 1)),
            }

        cases.append(make_case("find_one_and_filter_ops", "crud", c_find_one_and_filter_ops))

        def c_find_sort_skip_limit_projection():
            col = fresh_col("py_sort_proj")
            col.insert_many([
                {"_id": 1, "name": "n1", "score": 10, "secret": "x"},
                {"_id": 2, "name": "n2", "score": 30, "secret": "x"},
                {"_id": 3, "name": "n3", "score": 20, "secret": "x"},
                {"_id": 4, "name": "n4", "score": 30, "secret": "x"},
                {"_id": 5, "name": "n5", "score": 5, "secret": "x"},
                {"_id": 6, "name": "n6", "score": 25, "secret": "x"},
            ])
            docs = list(
                col.find({}, {"name": 1, "score": 1})
                .sort([("score", -1), ("_id", 1)])
                .skip(1)
                .limit(3)
            )
            return {"docs": docs}

        cases.append(make_case("find_sort_skip_limit_projection", "crud", c_find_sort_skip_limit_projection))

        def c_find_cursor_get_more():
            col = fresh_col("py_get_more")
            col.insert_many([{"_id": i, "v": i * 10} for i in range(1, 8)])
            docs = list(col.find({}).sort("_id", 1).batch_size(2))
            return {"count": len(docs), "docs": docs}

        cases.append(make_case("find_cursor_get_more", "crud", c_find_cursor_get_more))

        def c_update_one_operators():
            col = fresh_col("py_upd_one")
            col.insert_one({"_id": "u1", "cnt": 5, "dropMe": "bye", "tags": ["a", "b"]})
            r1 = col.update_one(
                {"_id": "u1"},
                {"$set": {"status": "ok"}, "$inc": {"cnt": 3}, "$unset": {"dropMe": ""}, "$push": {"tags": "c"}},
            )
            r2 = col.update_one({"_id": "u1"}, {"$pull": {"tags": "b"}})
            return {
                "matched": r1.matched_count + r2.matched_count,
                "modified": r1.modified_count + r2.modified_count,
                "doc": col.find_one({"_id": "u1"}),
            }

        cases.append(make_case("update_one_operators", "crud", c_update_one_operators))

        def c_update_many():
            col = fresh_col("py_upd_many")
            col.insert_many([
                {"_id": 1, "tag": "a", "v": 1},
                {"_id": 2, "tag": "a", "v": 2},
                {"_id": 3, "tag": "b", "v": 3},
            ])
            r = col.update_many({"tag": "a"}, {"$inc": {"v": 10}, "$set": {"updated": True}})
            return {
                "matched": r.matched_count,
                "modified": r.modified_count,
                "docs": list(col.find({}).sort("_id", 1)),
            }

        cases.append(make_case("update_many", "crud", c_update_many))

        def c_replace_one():
            col = fresh_col("py_replace_one")
            col.insert_one({"_id": "r1", "old": 1, "keep": "no"})
            r = col.replace_one({"_id": "r1"}, {"_id": "r1", "replaced": True})
            return {"matched": r.matched_count, "modified": r.modified_count, "doc": col.find_one({"_id": "r1"})}

        cases.append(make_case("replace_one", "crud", c_replace_one))

        def c_update_upsert_new_doc():
            col = fresh_col("py_upsert")
            r = col.update_one({"_id": "up1"}, {"$set": {"v": 7}}, upsert=True)
            return {
                "matched": r.matched_count,
                "upsertedId": r.upserted_id,
                "doc": col.find_one({"_id": "up1"}),
            }

        cases.append(make_case("update_upsert_new_doc", "crud", c_update_upsert_new_doc))

        def c_delete_one():
            col = fresh_col("py_del_one")
            col.insert_many([{"_id": 1, "k": "d"}, {"_id": 2, "k": "d"}])
            r = col.delete_one({"k": "d"})
            return {"deleted": r.deleted_count, "remaining": col.count_documents({})}

        cases.append(make_case("delete_one", "crud", c_delete_one))

        def c_delete_many():
            col = fresh_col("py_del_many")
            col.insert_many([{"_id": 1, "k": "dm"}, {"_id": 2, "k": "dm"}, {"_id": 3, "k": "keep"}])
            r = col.delete_many({"k": "dm"})
            return {"deleted": r.deleted_count, "docs": list(col.find({}).sort("_id", 1))}

        cases.append(make_case("delete_many", "crud", c_delete_many))

        def c_count_documents():
            col = fresh_col("py_count")
            col.insert_many([
                {"_id": 1, "active": True},
                {"_id": 2, "active": False},
                {"_id": 3, "active": True},
            ])
            return {"all": col.count_documents({}), "active": col.count_documents({"active": True})}

        cases.append(make_case("count_documents", "crud", c_count_documents))

        def c_distinct():
            col = fresh_col("py_distinct")
            col.insert_many([
                {"_id": 1, "dept": "eng", "active": True},
                {"_id": 2, "dept": "eng", "active": False},
                {"_id": 3, "dept": "sales", "active": True},
                {"_id": 4, "dept": "ops", "active": False},
            ])
            return {
                "all": sorted(col.distinct("dept")),
                "active": sorted(col.distinct("dept", {"active": True})),
            }

        cases.append(make_case("distinct", "crud", c_distinct))

        def c_aggregate_pipeline():
            col = fresh_col("py_agg")
            col.insert_many([
                {"_id": 1, "dept": "hr", "sal": 120},
                {"_id": 2, "dept": "sales", "sal": 150},
                {"_id": 3, "dept": "eng", "sal": 100},
                {"_id": 4, "dept": "eng", "sal": 200},
                {"_id": 5, "dept": "eng", "sal": 50},
                {"_id": 6, "dept": "ops", "sal": 50},
            ])
            out = list(
                col.aggregate([
                    {"$match": {"sal": {"$gte": 100}}},
                    {"$group": {"_id": "$dept", "total": {"$sum": "$sal"}, "cnt": {"$sum": 1}}},
                    {"$sort": {"total": -1, "_id": 1}},
                    {"$project": {"_id": 1, "total": 1}},
                    {"$limit": 2},
                ])
            )
            return {"rows": out}

        cases.append(make_case("aggregate_pipeline", "crud", c_aggregate_pipeline))

        def c_aggregate_lookup():
            users = fresh_col("py_lookup_users")
            orders = fresh_col("py_lookup_orders")
            users.insert_many([{"_id": "u1", "name": "Alice"}, {"_id": "u2", "name": "Bob"}])
            orders.insert_many([{"_id": "o1", "uid": "u1", "amt": 10}, {"_id": "o2", "uid": "u2", "amt": 20}])
            rows = list(
                orders.aggregate([
                    {"$lookup": {"from": "py_lookup_users", "localField": "uid", "foreignField": "_id", "as": "user"}},
                    {"$sort": {"_id": 1}},
                ])
            )
            return {"rows": rows}

        cases.append(make_case("aggregate_lookup", "crud", c_aggregate_lookup))

        # ---------------- COMMANDS ----------------
        def c_find_one_and_update_after():
            col = fresh_col("py_fau")
            col.insert_one({"_id": "fau1", "n": 10})
            doc = col.find_one_and_update(
                {"_id": "fau1"},
                {"$inc": {"n": 5}},
                return_document=ReturnDocument.AFTER,
            )
            return {"doc": doc}

        cases.append(make_case("find_one_and_update_after", "commands", c_find_one_and_update_after))

        def c_find_one_and_replace():
            col = fresh_col("py_far")
            col.insert_one({"_id": "far1", "old": 1})
            doc = col.find_one_and_replace(
                {"_id": "far1"},
                {"_id": "far1", "fresh": True},
                return_document=ReturnDocument.AFTER,
            )
            return {"doc": doc}

        cases.append(make_case("find_one_and_replace", "commands", c_find_one_and_replace))

        def c_find_one_and_delete():
            col = fresh_col("py_fad")
            col.insert_one({"_id": "fad1", "v": 123})
            doc = col.find_one_and_delete({"_id": "fad1"})
            return {"doc": doc, "remaining": col.count_documents({})}

        cases.append(make_case("find_one_and_delete", "commands", c_find_one_and_delete))

        def c_create_list_drop_collection():
            db = get_db()
            cname = "py_ddl_col"
            try:
                db.drop_collection(cname)
            except OperationFailure:
                pass
            db.create_collection(cname)
            after_create = cname in db.list_collection_names()
            db.drop_collection(cname)
            after_drop = cname in db.list_collection_names()
            return {"afterCreate": after_create, "afterDrop": after_drop}

        cases.append(make_case("create_list_drop_collection", "commands", c_create_list_drop_collection))

        def c_create_list_drop_indexes():
            col = fresh_col("py_idx_col")
            col.insert_one({"_id": 1, "email": "a@example.com"})
            col.create_index([("email", 1)], unique=True, name="idx_email")
            after_create = sorted(idx["name"] for idx in col.list_indexes())
            col.drop_index("idx_email")
            after_drop = sorted(idx["name"] for idx in col.list_indexes())
            return {"afterCreate": after_create, "afterDrop": after_drop}

        cases.append(make_case("create_list_drop_indexes", "commands", c_create_list_drop_indexes))

        def c_drop_database():
            db = get_db()
            db["py_dropdb_marker"].insert_one({"_id": 1})
            client.drop_database(db.name)
            return {"collectionsAfterDrop": db.list_collection_names()}

        cases.append(make_case("drop_database", "commands", c_drop_database))

        # ---------------- BSON TYPES ----------------
        def c_objectid_roundtrip():
            col = fresh_col("py_oid")
            oid = ObjectId("656565656565656565656565")
            ref = ObjectId("aaaaaaaaaaaaaaaaaaaaaaaa")
            col.insert_one({"_id": oid, "ref": ref})
            doc = col.find_one({"_id": oid})
            return {"doc": doc}

        cases.append(make_case("objectid_roundtrip", "bson_types", c_objectid_roundtrip))

        def c_binary_subtypes_and_uuid():
            col = fresh_col("py_binary")
            u = uuid.UUID("12345678-1234-5678-1234-567812345678")
            col.insert_one({
                "_id": "bin1",
                "b0": Binary(b"\x01\x02\x03", 0),
                "buuid": Binary.from_uuid(u, UuidRepresentation.STANDARD),
                "buser": Binary(b"user", 0x80),
            })
            doc = col.find_one({"_id": "bin1"})
            return {"doc": doc}

        cases.append(make_case("binary_subtypes_and_uuid", "bson_types", c_binary_subtypes_and_uuid))

        def c_date_decimal128_int64_roundtrip():
            col = fresh_col("py_types")
            col.insert_one({
                "_id": "t1",
                "dt": datetime(2025, 6, 15, 12, 30, 45, 123000, tzinfo=timezone.utc),
                "dec": Decimal128("12345.6789012345"),
                "i64": Int64(9007199254740993),
                "i32": 42,
                "dbl": 3.5,
            })
            return {"doc": col.find_one({"_id": "t1"})}

        cases.append(make_case("date_decimal128_int64_roundtrip", "bson_types", c_date_decimal128_int64_roundtrip))

        def c_mixed_bson_sort_order():
            col = fresh_col("py_mixed_sort")
            col.insert_many([
                {"_id": "date", "v": datetime(2025, 1, 1, tzinfo=timezone.utc)},
                {"_id": "bool", "v": True},
                {"_id": "oid", "v": ObjectId("000000000000000000000001")},
                {"_id": "bin", "v": Binary(b"\x01", 0)},
                {"_id": "arr", "v": [[1]]},
                {"_id": "obj", "v": {"a": 1}},
                {"_id": "str", "v": "abc"},
                {"_id": "dbl", "v": 2.5},
                {"_id": "int", "v": 1},
                {"_id": "null", "v": None},
            ])
            order = [d["_id"] for d in col.find({}, {"_id": 1}).sort([("v", 1), ("_id", 1)])]
            return {"order": order}

        cases.append(make_case("mixed_bson_sort_order", "bson_types", c_mixed_bson_sort_order))

        def c_index_vs_collscan_equivalence():
            col = fresh_col("py_idx_equiv")
            col.insert_many([
                {"_id": 1, "k": None},
                {"_id": 2},
                {"_id": 3, "k": 5},
                {"_id": 4, "k": 5.0},
                {"_id": 5, "k": "abc"},
                {"_id": 6, "k": [1, 10]},
                {"_id": 7, "k": 20},
            ])

            def run_queries():
                return {
                    "eq_5": [d["_id"] for d in col.find({"k": 5}).sort("_id", 1)],
                    "eq_null": [d["_id"] for d in col.find({"k": None}).sort("_id", 1)],
                    "gt_3": [d["_id"] for d in col.find({"k": {"$gt": 3}}).sort("_id", 1)],
                    "sort_asc": [d["_id"] for d in col.find({}).sort([("k", 1), ("_id", 1)])],
                }

            collscan = run_queries()
            col.create_index([("k", 1)])
            ixscan = run_queries()
            return {"collscan": collscan, "ixscan": ixscan, "equal": collscan == ixscan}

        cases.append(make_case("index_vs_collscan_equivalence", "bson_types", c_index_vs_collscan_equivalence))

        # ---------------- MULTI_DB ----------------
        def c_arbitrary_db_isolation():
            db1 = client["compat_py_db1"]
            db2 = client["compat_py_db2"]
            db1_wrote = False
            db2_wrote = False
            try:
                db1["items"].insert_one({"_id": "x", "src": "db1"})
                db1_wrote = True
                db2["items"].insert_one({"_id": "x", "src": "db2"})
                db2_wrote = True
                r1 = list(db1["items"].find({}))
                r2 = list(db2["items"].find({}))
                return {"db1": r1, "db2": r2}
            finally:
                if db1_wrote:
                    try:
                        client.drop_database("compat_py_db1")
                    except OperationFailure:
                        pass
                if db2_wrote:
                    try:
                        client.drop_database("compat_py_db2")
                    except OperationFailure:
                        pass

        cases.append(make_case("arbitrary_db_isolation", "multi_db", c_arbitrary_db_isolation))

        # ---------------- CONCURRENCY ----------------
        def c_concurrent_4_workers():
            col = fresh_col("py_concurrent")

            def worker(wid: int):
                for i in range(5):
                    col.insert_one({"_id": f"w{wid}_{i}", "w": wid, "i": i})
                return col.count_documents({"w": wid})

            with ThreadPoolExecutor(max_workers=4) as pool:
                counts = list(pool.map(worker, range(4)))
            total = col.count_documents({})
            return {"workerCounts": counts, "total": total}

        cases.append(make_case("concurrent_4_workers", "concurrency", c_concurrent_4_workers))

        # ---------------- ERROR PARITY ----------------
        def c_unknown_command_error():
            return get_db().command({"noSuchCommandXYZ": 1})

        cases.append(make_case("unknown_command_error", "error_parity", c_unknown_command_error, kind="error_parity"))

        # ---------------- UNSUPPORTED MUST ERROR ----------------
        cases.append(
            make_unsupported_case(
                "unsupported_collation",
                "unsupported_errors",
                lambda: fresh_col("py_unsup_collation").insert_one({"_id": 1, "a": "x"}),
                lambda _: list(fresh_col("py_unsup_collation").find({"a": "x"}, collation=Collation(locale="en"))),
            )
        )

        cases.append(
            make_unsupported_case(
                "unsupported_hint",
                "unsupported_errors",
                lambda: fresh_col("py_unsup_hint").insert_one({"_id": 1, "a": 1}),
                lambda _: list(fresh_col("py_unsup_hint").find({"a": 1}).hint([("_id", 1)])),
            )
        )

        cases.append(
            make_unsupported_case(
                "unsupported_array_filters",
                "unsupported_errors",
                lambda: fresh_col("py_unsup_af").insert_one({"_id": "af1", "arr": [1, 10]}),
                lambda _: fresh_col("py_unsup_af").update_one(
                    {"_id": "af1"},
                    {"$set": {"arr.$[el]": 99}},
                    array_filters=[{"el": {"$gt": 5}}],
                ).modified_count,
            )
        )

        def c_unsupported_transaction_cmd():
            return get_db().command({
                "ping": 1,
                "lsid": {"id": Binary(uuid.uuid4().bytes, 4)},
                "txnNumber": Int64(1),
                "startTransaction": True,
                "autocommit": False,
            })

        cases.append(make_case("unsupported_transaction_cmd", "unsupported_errors", c_unsupported_transaction_cmd, kind="unsupported_must_error"))

        cases.append(
            make_unsupported_case(
                "unsupported_let",
                "unsupported_errors",
                lambda: fresh_col("py_unsup_let").insert_one({"_id": 1, "v": "x"}),
                lambda _: list(fresh_col("py_unsup_let").find({"v": "x"}, let={"target": "x"})),
            )
        )

        cases.append(
            make_unsupported_case(
                "unsupported_pipeline_update",
                "unsupported_errors",
                lambda: fresh_col("py_unsup_pipe_upd").insert_one({"_id": "pu1", "v": 1}),
                lambda _: fresh_col("py_unsup_pipe_upd").update_one(
                    {"_id": "pu1"},
                    [{"$set": {"v": 2}}],
                ).modified_count,
            )
        )

        def c_setup_capped():
            db = get_db()
            try:
                db.drop_collection("py_unsup_capped")
            except OperationFailure:
                pass
            return db

        def c_target_capped(db):
            db.create_collection("py_unsup_capped", capped=True, size=4096)
            db.drop_collection("py_unsup_capped")
            return {"created": True}

        cases.append(
            make_unsupported_case(
                "unsupported_capped_collection",
                "unsupported_errors",
                c_setup_capped,
                c_target_capped,
            )
        )

        cases.append(
            make_unsupported_case(
                "unsupported_bypass_doc_validation",
                "unsupported_errors",
                lambda: fresh_col("py_unsup_bdv"),
                lambda col: col.insert_one({"_id": "bdv1", "v": 1}, bypass_document_validation=True).inserted_id,
            )
        )

        def c_target_agg_out(col):
            out = list(col.aggregate([{"$out": "py_unsup_out_dst"}]))
            try:
                get_db().drop_collection("py_unsup_out_dst")
            except OperationFailure:
                pass
            return {"count": len(out)}

        cases.append(
            make_unsupported_case(
                "unsupported_agg_out",
                "unsupported_errors",
                lambda: fresh_col("py_unsup_out").insert_one({"_id": 1, "v": 10}),
                lambda _: c_target_agg_out(fresh_col("py_unsup_out")),
            )
        )

        def c_target_agg_merge(col):
            out = list(col.aggregate([{"$merge": {"into": "py_unsup_merge_dst"}}]))
            try:
                get_db().drop_collection("py_unsup_merge_dst")
            except OperationFailure:
                pass
            return {"count": len(out)}

        cases.append(
            make_unsupported_case(
                "unsupported_agg_merge",
                "unsupported_errors",
                lambda: fresh_col("py_unsup_merge").insert_one({"_id": 1, "v": 10}),
                lambda _: c_target_agg_merge(fresh_col("py_unsup_merge")),
            )
        )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "suite": "pymongo",
            "driver_version": pymongo.__version__,
            "elapsed_ms": elapsed_ms,
            "cases": cases,
        }
    finally:
        client.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run symmetric PyMongo compat suite")
    parser.add_argument("--uri", default=os.environ.get("MONGODB_URI", ""), help="MongoDB connection URI")
    parser.add_argument("--timeout-ms", type=int, default=2000, help="Socket/connect/selection timeout in ms")
    args = parser.parse_args()
    if not args.uri:
        print("Error: --uri or MONGODB_URI is required", file=sys.stderr)
        return 2
    out = run_suite(args.uri, args.timeout_ms)
    print(json.dumps(out, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
