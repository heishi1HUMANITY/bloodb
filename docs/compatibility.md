# BlooDB MongoDB Compatibility Scorecard

Generated automatically from [`benchmarks/results/compat_coverage.json`](../benchmarks/results/compat_coverage.json) and [`scripts/mongo_compat/compat_catalog.json`](../scripts/mongo_compat/compat_catalog.json) via [`scripts/mongo_compat/compat_coverage.py`](../scripts/mongo_compat/compat_coverage.py).

## Metadata

| Field | Value |
| :--- | :--- |
| **Catalog** | MongoDB Compatibility Catalog `v1.0.0` |
| **Target MongoDB Version** | `mongod 8.3.16` |
| **BlooDB Version** | `0.3.1` |
| **BlooDB Commit** | `3b743fb4f0660749a5ce0930af16381b08d94715` |
| **Last Verified Date** | `2026-12-30` |
| **Total Catalog Features** | `127` |
| **Reproduction Command** | `.cache/mongo_compat/venv/bin/python scripts/mongo_compat/run_compat.py --target both --strict --update-scorecard` |

## Visual Overview

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/svg/compat-scorecard-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="../assets/svg/compat-scorecard-light.svg">
    <img alt="BlooDB v0.3.1 MongoDB Wire Compatibility Scorecard vs mongod 8.3.16: 97/97 (100.00%) live driver cases matched, 0 silent ignores, 15/17 (88.24%) Core CRUD verified, 46/127 (36.22%) catalog features verified (55/127 = 43.31% incl. partial), 10/40 explicit rejections verified" src="../assets/svg/compat-scorecard-light.svg" width="840">
  </picture>
</p>

## 5 Independent Public Metrics

| Metric | Value | Ratio / Breakdown | Formula |
| :--- | ---: | :--- | :--- |
| **MongoDB Compatibility Catalog Coverage (Verified)** | **36.22%** | `46/127` strict (`55/127` = `43.31%` incl. partial) | `supported_verified / total_catalog_features * 100` |
| **Core CRUD Coverage (Verified)** | **88.24%** | `15/17` strict (`16/17` = `94.12%` incl. partial) | `core_crud_supported_verified / total_core_crud_features * 100` |
| **Driver Compatibility (Live vs `mongod`)** | **100.00%** | `97/97` cases (`0` diffs) | `matched_cases / total_live_driver_cases * 100` |
| **Explicit Rejection Coverage** | **25.00%** | `10/40` Wire-unsupported features verified | `wire_rejection_verified / (fail_closed_unsupported + supported_http_only + not_implemented) * 100` |
| **Silent-Ignore Violations** | **0** | Required `0` (`ok=true`) | `count(silent_ignore_violation)` |

## 6-State Status Breakdown

| Status | Count | Share of Catalog | Meaning |
| :--- | ---: | ---: | :--- |
| `supported_verified` | 46 | 36.22% | Wire behavior matches live mongod in symmetric driver compatibility tests (non-empty evidence_cases, all match). |
| `supported_partial` | 9 | 7.09% | Core subset matches live mongod with documented caveats/unsupported sub-behaviors (non-empty evidence_cases, all match, mandatory caveats). |
| `supported_http_only` | 6 | 4.72% | Implemented and supported over BlooDB HTTP /api, CLI, or Shell rather than MongoDB Wire (mandatory http_alternative; optional live Wire fail-closed rejection evidence). |
| `fail_closed_unsupported` | 9 | 7.09% | Explicitly rejected over MongoDB Wire with a positive MongoDB error code and zero silent ignores, verified live against real mongod (mandatory wire_rejection_error and unsupported_must_error/error_parity evidence). |
| `not_implemented` | 25 | 19.69% | Standard MongoDB catalog feature not implemented in BlooDB (empty evidence_cases). |
| `unverified` | 32 | 25.20% | Implemented in BlooDB source code (engine/command/wire), but not yet parity-tested against live mongod in the compat harness (empty evidence_cases). |

## Driver Compatibility (Live vs Real `mongod`)

> Driver test pass rates measure executed symmetric wire cases per driver and are kept strictly separate from MongoDB Compatibility Catalog Coverage.

| Suite | Driver | Version | Total | Match | Diffs | Pass Rate | `parity` | `error_parity` | `unsupported_must_error` | Silent Ignores |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `pymongo` | Python `pymongo` | `4.20.3` | 42 | **42** | 0 | **100.00%** | 31/31 | 1/1 | 10/10 | 0 |
| `node_driver` | Node.js `mongodb` | `7.10.1` | 42 | **42** | 0 | **100.00%** | 31/31 | 1/1 | 10/10 | 0 |
| `mongoose_app` | Node.js `mongoose` | `9.13.7` | 13 | **13** | 0 | **100.00%** | 12/12 | 1/1 | 0/0 | 0 |
| **Overall** | | | **97** | **97** | **0** | **100.00%** | **74/74** | **3/3** | **20/20** | **0** |

## Category Breakdown

| Category | `supported_verified` | `supported_partial` | `supported_http_only` | `fail_closed_unsupported` | `unverified` | `not_implemented` | Total |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Core CRUD Operations (`core_crud`) | 15 | 1 | 0 | 0 | 0 | 1 | **17** |
| Query & Projection Operators (`query_operators`) | 6 | 0 | 0 | 0 | 9 | 3 | **18** |
| Update Operators & Modifiers (`update_operators`) | 4 | 1 | 0 | 0 | 9 | 2 | **16** |
| Aggregation Pipeline Stages & Accumulators (`aggregation`) | 6 | 1 | 0 | 0 | 6 | 8 | **21** |
| Secondary Indexes & Query Planning (`indexes`) | 1 | 1 | 2 | 0 | 5 | 3 | **12** |
| BSON Data Types & Cross-Type Ordering (`bson_types`) | 5 | 2 | 0 | 0 | 0 | 2 | **9** |
| Database, Collection & Admin Commands (`commands_ddl`) | 6 | 2 | 1 | 0 | 2 | 6 | **17** |
| Wire Protocol, Sessions, Multi-DB & Concurrency (`wire_protocol`) | 3 | 1 | 3 | 0 | 1 | 0 | **8** |
| Unsupported Wire Options & Fail-Closed Rejections (`wire_fail_closed`) | 0 | 0 | 0 | 9 | 0 | 0 | **9** |

## Detailed Feature Catalog

### Core CRUD Operations (`core_crud`)

Document insert, query, projection, cursor batching, update, replace, upsert, delete, atomic findAndModify, count, and distinct operations.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| insertOne (auto ObjectId and custom _id) | `supported_verified` | Yes | — | `pymongo/insert_one_auto_id`, `pymongo/insert_one_custom_id`, `node_driver/insert_one_auto_id`, `node_driver/insert_one_custom_id` |
| insertMany (ordered, unordered, partial writeErrors 11000) | `supported_verified` | Yes | — | `pymongo/insert_many_ordered_ok`, `pymongo/insert_many_ordered_dup_key`, `pymongo/insert_many_unordered_dup_key`, `node_driver/insert_many_ordered_ok`, `node_driver/insert_many_ordered_dup_key`, `node_driver/insert_many_unordered_dup_key` |
| find / findOne with filter, sort, skip, limit | `supported_verified` | Yes | — | `pymongo/find_one_and_filter_ops`, `pymongo/find_sort_skip_limit_projection`, `node_driver/find_one_and_filter_ops`, `node_driver/find_sort_skip_limit_projection`, `mongoose_app/filter_sort_paginate_tasks` |
| find projection (inclusion and exclusion) | `supported_partial` | Yes | Inclusion projections (including _id: 0) and $slice are supported, and $meta: 'textScore' is supported on $text queries; general exclusion projections ({field: 0}) are implemented in packages/engine/query/query_update.blood but not yet parity-tested against mongod; positional $, $elemMatch, and non-textScore $meta projection operators are unsupported and fail closed. | `pymongo/find_sort_skip_limit_projection`, `node_driver/find_sort_skip_limit_projection`, `mongoose_app/filter_sort_paginate_tasks` |
| Cursor batchSize and getMore pagination | `supported_verified` | Yes | — | `pymongo/find_cursor_get_more`, `node_driver/find_cursor_get_more` |
| updateOne | `supported_verified` | Yes | — | `pymongo/update_one_operators`, `node_driver/update_one_operators` |
| updateMany | `supported_verified` | Yes | — | `pymongo/update_many`, `node_driver/update_many` |
| replaceOne | `supported_verified` | Yes | — | `pymongo/replace_one`, `node_driver/replace_one` |
| upsert (update and findAndModify upsert: true) | `supported_verified` | Yes | — | `pymongo/update_upsert_new_doc`, `node_driver/update_upsert_new_doc`, `mongoose_app/find_one_and_update_upsert` |
| deleteOne | `supported_verified` | Yes | — | `pymongo/delete_one`, `node_driver/delete_one` |
| deleteMany | `supported_verified` | Yes | — | `pymongo/delete_many`, `node_driver/delete_many`, `mongoose_app/delete_many_completed` |
| findOneAndUpdate (findAndModify update) | `supported_verified` | Yes | — | `pymongo/find_one_and_update_after`, `node_driver/find_one_and_update_after`, `mongoose_app/find_by_id_and_update_new` |
| findOneAndReplace (findAndModify replace) | `supported_verified` | Yes | — | `pymongo/find_one_and_replace`, `node_driver/find_one_and_replace` |
| findOneAndDelete (findAndModify remove) | `supported_verified` | Yes | — | `pymongo/find_one_and_delete`, `node_driver/find_one_and_delete`, `mongoose_app/find_one_and_delete` |
| countDocuments (aggregation-backed driver count) | `supported_verified` | Yes | — | `pymongo/count_documents`, `node_driver/count_documents`, `mongoose_app/count_documents_by_status`, `mongoose_app/schema_validation_rejects_invalid_enum` |
| distinct | `supported_verified` | Yes | — | `pymongo/distinct`, `node_driver/distinct` |
| bulkWrite database command | `not_implemented` | Yes | — | — |

### Query & Projection Operators (`query_operators`)

MQL filter comparison, logical, element, array, regex, and expression operators.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| $gt, $gte, $lt, $lte comparison operators | `supported_verified` | No | — | `pymongo/find_one_and_filter_ops`, `node_driver/find_one_and_filter_ops` |
| $ne not-equal operator | `supported_verified` | No | — | `pymongo/find_one_and_filter_ops`, `node_driver/find_one_and_filter_ops` |
| $in and $nin set membership operators | `supported_verified` | No | — | `pymongo/find_one_and_filter_ops`, `node_driver/find_one_and_filter_ops`, `mongoose_app/filter_sort_paginate_tasks` |
| $and and $or logical operators | `supported_verified` | No | — | `pymongo/find_one_and_filter_ops`, `node_driver/find_one_and_filter_ops` |
| $exists field presence operator | `supported_verified` | No | — | `pymongo/find_one_and_filter_ops`, `node_driver/find_one_and_filter_ops` |
| $regex basic pattern matching | `supported_verified` | No | — | `pymongo/find_one_and_filter_ops`, `node_driver/find_one_and_filter_ops` |
| $eq explicit equality operator | `unverified` | No | Implemented in packages/engine/query/query.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $nor logical operator | `unverified` | No | Implemented in packages/engine/query/query.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $not field negation operator | `unverified` | No | Implemented in packages/engine/query/query.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $type BSON type operator | `unverified` | No | Implemented in packages/engine/query/query.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $size array length operator | `unverified` | No | Implemented in packages/engine/query/query.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $all array containment operator | `unverified` | No | Implemented in packages/engine/query/query.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $elemMatch array element predicate | `unverified` | No | Implemented in packages/engine/query/query.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $expr aggregation expression filter | `unverified` | No | Implemented in packages/engine/query/query_eval.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $regex with $options flags (i, m, s) | `unverified` | No | Implemented for flags i, m, s in packages/engine/query/query.blood (flag x fails closed with code 2); not yet parity-tested against live mongod in the compat harness. | — |
| $mod modulo query operator | `not_implemented` | No | — | — |
| Geospatial query operators ($geoWithin, $near, $geoIntersects) | `not_implemented` | No | — | — |
| Bitwise query operators ($bitsAllSet, $bitsAnySet) | `not_implemented` | No | — | — |

### Update Operators & Modifiers (`update_operators`)

MQL field and array update operators and array update modifiers.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| $set field assignment operator | `supported_verified` | No | — | `pymongo/update_one_operators`, `pymongo/update_many`, `node_driver/update_one_operators`, `node_driver/update_many` |
| $inc numeric increment operator | `supported_verified` | No | — | `pymongo/update_one_operators`, `pymongo/update_many`, `node_driver/update_one_operators`, `node_driver/update_many` |
| $unset field removal operator | `supported_verified` | No | — | `pymongo/update_one_operators`, `node_driver/update_one_operators` |
| $pull array element removal operator | `supported_verified` | No | — | `pymongo/update_one_operators`, `node_driver/update_one_operators` |
| $push array append operator | `supported_partial` | No | Basic $push is verified against mongod; $each/$sort/$slice modifiers are implemented in packages/engine/query/query_update.blood but unverified against mongod; $position is unsupported. | `pymongo/update_one_operators`, `node_driver/update_one_operators` |
| $setOnInsert upsert-only field assignment | `unverified` | No | Implemented in packages/engine/query/query_update.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $mul numeric multiplication operator | `unverified` | No | Implemented in packages/engine/query/query_update.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $min and $max conditional update operators | `unverified` | No | Implemented in packages/engine/query/query_update.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $rename field rename operator | `unverified` | No | Implemented in packages/engine/query/query_update.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $currentDate timestamp update operator | `unverified` | No | Implemented in packages/engine/query/query_update.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $addToSet unique array append operator | `unverified` | No | Implemented in packages/engine/query/query_update.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $pop array head/tail removal operator | `unverified` | No | Implemented in packages/engine/query/query_update.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $pullAll multi-value array removal operator | `unverified` | No | Implemented in packages/engine/query/query_update.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $push modifiers ($each, $sort, $slice) | `unverified` | No | Implemented in packages/engine/query/query_update.blood and covered by Blood unit tests; not yet parity-tested against live mongod in the compat harness. | — |
| $bit bitwise update operator | `not_implemented` | No | — | — |
| Positional $ and $[] array update operators | `not_implemented` | No | — | — |

### Aggregation Pipeline Stages & Accumulators (`aggregation`)

Aggregation pipeline transformation stages and $group accumulators.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| $match stage | `supported_verified` | No | — | `pymongo/aggregate_pipeline`, `node_driver/aggregate_pipeline` |
| $group stage with $sum accumulator | `supported_verified` | No | — | `pymongo/aggregate_pipeline`, `node_driver/aggregate_pipeline`, `mongoose_app/aggregate_tasks_per_user` |
| $sort stage | `supported_verified` | No | — | `pymongo/aggregate_pipeline`, `node_driver/aggregate_pipeline`, `mongoose_app/aggregate_tasks_per_user` |
| $project stage | `supported_verified` | No | — | `pymongo/aggregate_pipeline`, `node_driver/aggregate_pipeline` |
| $limit stage | `supported_verified` | No | — | `pymongo/aggregate_pipeline`, `node_driver/aggregate_pipeline` |
| $unwind stage | `supported_verified` | No | — | `mongoose_app/aggregate_tasks_per_user` |
| $lookup foreign collection join stage | `supported_partial` | No | Equality join (from/localField/foreignField/as) is verified against mongod; pipeline/let subpipeline $lookup form is unsupported. | `pymongo/aggregate_lookup`, `node_driver/aggregate_lookup`, `mongoose_app/aggregate_tasks_per_user` |
| $addFields / $set stages | `unverified` | No | Implemented in packages/engine/query/agg.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $unset stage | `unverified` | No | Implemented in packages/engine/query/agg.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $skip stage | `unverified` | No | Implemented in packages/engine/query/agg.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $count stage | `unverified` | No | Implemented in packages/engine/query/agg.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $facet multi-pipeline stage | `unverified` | No | Implemented in packages/engine/query/agg.blood; not yet parity-tested against live mongod in the compat harness. | — |
| $group extra accumulators ($avg, $min, $max, $first, $last, $push, $addToSet) | `unverified` | No | Implemented in packages/engine/query/agg.blood; only $sum is currently parity-tested against live mongod. | — |
| $graphLookup stage | `not_implemented` | No | — | — |
| $unionWith stage | `not_implemented` | No | — | — |
| $bucket / $bucketAuto stages | `not_implemented` | No | — | — |
| $replaceRoot / $replaceWith stages | `not_implemented` | No | — | — |
| $sortByCount stage | `not_implemented` | No | — | — |
| $sample stage | `not_implemented` | No | — | — |
| $redact stage | `not_implemented` | No | — | — |
| $geoNear stage | `not_implemented` | No | — | — |

### Secondary Indexes & Query Planning (`indexes`)

B-tree, unique, compound, sparse, partial, TTL, text, and vector indexes plus planner equivalence.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| createIndexes (single-field unique and non-unique B-tree) | `supported_partial` | No | Single-field unique and non-unique B-tree indexes are verified against mongod; compound/sparse/partial/TTL/text indexes are implemented but unverified against mongod; collation, 2dsphere, hashed, and wildcard indexes are unsupported. | `pymongo/create_list_drop_indexes`, `node_driver/create_list_drop_indexes`, `pymongo/index_vs_collscan_equivalence`, `node_driver/index_vs_collscan_equivalence`, `mongoose_app/sync_indexes_and_create_users`, `mongoose_app/unique_email_duplicate_rejected` |
| IXSCAN vs COLLSCAN result and sort equivalence | `supported_verified` | No | — | `pymongo/index_vs_collscan_equivalence`, `node_driver/index_vs_collscan_equivalence` |
| Compound B-tree indexes | `unverified` | No | Implemented in packages/engine/index/index.blood and index_plan.blood; not yet parity-tested against live mongod in the compat harness. | — |
| Sparse indexes (sparse: true) | `unverified` | No | Implemented in packages/engine/index/index.blood and index_plan.blood; not yet parity-tested against live mongod in the compat harness. | — |
| Partial indexes (partialFilterExpression) | `unverified` | No | Implemented in packages/engine/index/index.blood and index_plan.blood; not yet parity-tested against live mongod in the compat harness. | — |
| TTL indexes (expireAfterSeconds) | `unverified` | No | Implemented in packages/engine/index/index.blood; not yet parity-tested against live mongod in the compat harness. | — |
| Text indexes ($text / EN+JA BM25 full-text search) | `unverified` | No | Implemented in packages/engine/search/search.blood and index_plan.blood; not yet parity-tested against live mongod in the compat harness. | — |
| Query plan inspection (explain) | `supported_http_only` | No | HTTP/CLI alt: HTTP /api (explain), CLI, Shell | — |
| Vector similarity search (NSW) | `supported_http_only` | No | HTTP/CLI alt: HTTP /api (createVectorIndex, vectorSearch), CLI, Shell | — |
| Geospatial indexes (2dsphere, 2d) | `not_implemented` | No | — | — |
| Hashed indexes | `not_implemented` | No | — | — |
| Wildcard indexes ($**) | `not_implemented` | No | — | — |

### BSON Data Types & Cross-Type Ordering (`bson_types`)

Wire BSON scalar, binary, temporal, numeric types, and MongoDB cross-type comparison semantics.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| ObjectId (12-byte BSON 0x07) | `supported_verified` | No | — | `pymongo/objectid_roundtrip`, `node_driver/objectid_roundtrip`, `mongoose_app/create_tasks_with_owner_ref`, `mongoose_app/find_and_populate_owner` |
| Binary subtypes (0x00, UUID 0x04, 0x80) | `supported_verified` | No | — | `pymongo/binary_subtypes_and_uuid`, `node_driver/binary_subtypes_and_uuid` |
| DateTime (UTC millisecond BSON 0x09) | `supported_verified` | No | — | `pymongo/date_decimal128_int64_roundtrip`, `node_driver/date_decimal128_int64_roundtrip` |
| Double (IEEE 754 float64 BSON 0x01) | `supported_verified` | No | — | `pymongo/date_decimal128_int64_roundtrip`, `node_driver/date_decimal128_int64_roundtrip` |
| Int32 / Int64 integers | `supported_partial` | No | Stored internally as i64 and emitted as Int32 when within 32-bit signed range (except top-level cursor.id forced to Int64); explicit Int64 tag on small integers is normalized to Int32. | `pymongo/date_decimal128_int64_roundtrip`, `node_driver/date_decimal128_int64_roundtrip` |
| Decimal128 (IEEE 754-2008 BID) | `supported_partial` | No | Limited to signed 64-bit significand, scale <= 38, and positive exponent <= 18; NaN and Infinity Decimal128 values fail closed. | `pymongo/date_decimal128_int64_roundtrip`, `node_driver/date_decimal128_int64_roundtrip` |
| Mixed-type BSON sort order | `supported_verified` | No | — | `pymongo/mixed_bson_sort_order`, `node_driver/mixed_bson_sort_order` |
| Timestamp lossless type (BSON 0x11) | `not_implemented` | No | Currently decoded into DateTime rather than preserving lossless (t, i) Timestamp. | — |
| MinKey / MaxKey BSON types | `not_implemented` | No | — | — |

### Database, Collection & Admin Commands (`commands_ddl`)

Database/collection lifecycle, index DDL, schema validation, error parity, and operational commands.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| create collection command | `supported_partial` | No | Basic collection creation and $jsonSchema validator/validationLevel/validationAction are implemented; capped, timeseries, viewOn, and collation options are rejected. | `pymongo/create_list_drop_collection`, `node_driver/create_list_drop_collection` |
| drop collection command | `supported_verified` | No | — | `pymongo/create_list_drop_collection`, `node_driver/create_list_drop_collection` |
| listCollections command | `supported_verified` | No | — | `pymongo/create_list_drop_collection`, `node_driver/create_list_drop_collection` |
| listIndexes command | `supported_verified` | No | — | `pymongo/create_list_drop_indexes`, `node_driver/create_list_drop_indexes` |
| dropIndexes command | `supported_partial` | No | Single index removal by exact string name is verified against mongod; wildcard '*' (drop all indexes) and key-pattern spec removal are unsupported (code 26 / code 2). | `pymongo/create_list_drop_indexes`, `node_driver/create_list_drop_indexes` |
| dropDatabase command | `supported_verified` | No | — | `pymongo/drop_database`, `node_driver/drop_database`, `mongoose_app/drop_database_cleanup` |
| Legacy count Wire command | `unverified` | No | Basic query/filter count is implemented in packages/wire/wire_mongo.blood (limit/skip fail closed with code 2); not yet parity-tested against live mongod in the compat harness. | — |
| $jsonSchema validator via Wire create | `unverified` | No | Implemented in packages/engine/schema.blood and packages/wire/wire_mongo.blood and verified by Blood unit tests; not yet parity-tested against live mongod in the compat harness. | — |
| Unknown command error parity (code 59 CommandNotFound) | `supported_verified` | No | — | `pymongo/unknown_command_error`, `node_driver/unknown_command_error` |
| Unique constraint duplicate key error parity (code 11000) | `supported_verified` | No | — | `pymongo/insert_many_ordered_dup_key`, `node_driver/insert_many_ordered_dup_key`, `mongoose_app/unique_email_duplicate_rejected` |
| Online hot backups and Point-in-Time Recovery (PITR) | `supported_http_only` | No | HTTP/CLI alt: HTTP /api & CLI (checkpoint, backup, pitr) | — |
| listDatabases command | `not_implemented` | No | — | — |
| collMod command | `not_implemented` | No | — | — |
| renameCollection command | `not_implemented` | No | — | — |
| collStats / dbStats Wire commands | `not_implemented` | No | — | — |
| Views (create with viewOn) | `not_implemented` | No | — | — |
| Time-series collections (create with timeseries) | `not_implemented` | No | — | — |

### Wire Protocol, Sessions, Multi-DB & Concurrency (`wire_protocol`)

OP_MSG/OP_QUERY framing, handshake metadata, multi-database isolation, concurrency, ODM workflows, and HTTP-only extensions.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| Wire handshake & metadata (isMaster live-verified; hello, ping, buildInfo, endSessions implemented) | `supported_partial` | No | OP_MSG / OP_QUERY isMaster driver discovery is live-verified across PyMongo, Node mongodb, and Mongoose; hello, standalone ping, buildInfo, and endSessions are implemented in packages/wire/wire_mongo.blood with synthetic standalone primary metadata and not yet individually parity-tested against mongod. | `pymongo/insert_one_auto_id`, `node_driver/insert_one_auto_id`, `mongoose_app/sync_indexes_and_create_users` |
| Arbitrary validated multi-DB namespace isolation | `supported_verified` | No | — | `pymongo/arbitrary_db_isolation`, `node_driver/arbitrary_db_isolation` |
| Concurrent multi-client Wire TCP connections | `supported_verified` | No | — | `pymongo/concurrent_4_workers`, `node_driver/concurrent_4_workers` |
| Mongoose v9 ODM schema, populate, CRUD, and aggregate workflow | `supported_verified` | No | — | `mongoose_app/sync_indexes_and_create_users`, `mongoose_app/unique_email_duplicate_rejected`, `mongoose_app/schema_validation_rejects_invalid_enum`, `mongoose_app/create_tasks_with_owner_ref`, `mongoose_app/find_and_populate_owner`, `mongoose_app/filter_sort_paginate_tasks`, `mongoose_app/find_by_id_and_update_new`, `mongoose_app/find_one_and_update_upsert`, `mongoose_app/find_one_and_delete`, `mongoose_app/count_documents_by_status`, `mongoose_app/aggregate_tasks_per_user`, `mongoose_app/delete_many_completed`, `mongoose_app/drop_database_cleanup` |
| Explicit killCursors command | `unverified` | No | Implemented in packages/wire/wire_mongo.blood and packages/command/command_cursor.blood; not yet parity-tested against live mongod in the compat harness. | — |
| Multi-document ACID transactions | `supported_http_only` | No | Wire error `20` (`IllegalOperation`); HTTP/CLI alt: HTTP /api (transaction, beginTransaction/commitTransaction/abortTransaction), CLI, Shell | `pymongo/unsupported_transaction_cmd`, `node_driver/unsupported_transaction_cmd` |
| Authentication & collection-scoped RBAC | `supported_http_only` | No | Wire error `13` (`UNAUTHORIZED`); HTTP/CLI alt: HTTP /api, REST, CLI, CGI (Argon2id users, sessions, API keys); Wire auth fail-closed gate (code 13 UNAUTHORIZED) is verified in scripts/e2e_review_suite.py, not yet in live mongod compat harness. | — |
| Change streams (watch / SSE with resume tokens) | `supported_http_only` | No | HTTP/CLI alt: HTTP /api (watch) & SSE /changes | — |

### Unsupported Wire Options & Fail-Closed Rejections (`wire_fail_closed`)

Unsupported MongoDB Wire options and stages verified to fail closed with explicit positive error codes and zero silent ignores.

| Feature | Status | Core CRUD | Wire Rejection / HTTP Alternative / Caveats | Live Evidence Cases |
| :--- | :--- | :---: | :--- | :--- |
| collation option | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_collation`, `node_driver/unsupported_collation` |
| hint index override option | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_hint`, `node_driver/unsupported_hint` |
| let variable bindings option | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_let`, `node_driver/unsupported_let` |
| arrayFilters positional update option | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_array_filters`, `node_driver/unsupported_array_filters` |
| Aggregation pipeline updates (update / findAndModify array update) | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_pipeline_update`, `node_driver/unsupported_pipeline_update` |
| capped: true collections | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_capped_collection`, `node_driver/unsupported_capped_collection` |
| bypassDocumentValidation: true option | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_bypass_doc_validation`, `node_driver/unsupported_bypass_doc_validation` |
| $out aggregation stage | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_agg_out`, `node_driver/unsupported_agg_out` |
| $merge aggregation stage | `fail_closed_unsupported` | No | Wire error `2` (`INVALID_QUERY`) | `pymongo/unsupported_agg_merge`, `node_driver/unsupported_agg_merge` |

## Explicitly Out-of-Scope MongoDB Features

| Feature Family | Rationale |
| :--- | :--- |
| Sharding & Distributed Cluster Routing | BlooDB is a single-node primary (with optional streaming read replicas), not a sharded mongos cluster. |
| Replica Set Elections & Oplog Tailings | BlooDB uses explicit HTTP/WAL replication rather than MongoDB Raft replica set elections or local.oplog.rs. |
| GridFS Large Binary Chunking | BlooDB targets structured documents up to the 16 MiB BSON limit rather than chunked blob storage. |
| Server-Side JavaScript ($where, $function, mapReduce) | BlooDB executes pure safe Blood query/aggregation operators with zero embedded JS runtime. |
| Atlas Search / Vector Search Cloud Extensions ($search, $vectorSearch) | Atlas-managed cloud stages are outside standalone mongod parity scope (BlooDB provides native BM25 and NSW vector search over HTTP/CLI/Shell). |
| Client-Side Field Level Encryption & Queryable Encryption | Enterprise key-vault / libmongocrypt workflows are out of scope for v0.3. |
| Wire SASL / SCRAM / X.509 / Kerberos Authentication | When auth is enabled, Wire fails closed (code 13 UNAUTHORIZED) and saslStart/saslContinue return MechanismUnavailable; authenticated access uses HTTP /api, REST, CLI, or CGI. |
| Deprecated Pre-3.6 Wire Opcodes (OP_INSERT, OP_UPDATE, OP_DELETE, OP_GET_MORE) | Only modern OP_MSG (2013) and handshake/find OP_QUERY (2004) are supported. |

## Status Taxonomy & Aggregation Rules

- **`supported_verified`**: Wire behavior matches live mongod in symmetric driver compatibility tests (non-empty evidence_cases, all match).
- **`supported_partial`**: Core subset matches live mongod with documented caveats/unsupported sub-behaviors (non-empty evidence_cases, all match, mandatory caveats).
- **`supported_http_only`**: Implemented and supported over BlooDB HTTP /api, CLI, or Shell rather than MongoDB Wire (mandatory http_alternative; optional live Wire fail-closed rejection evidence).
- **`fail_closed_unsupported`**: Explicitly rejected over MongoDB Wire with a positive MongoDB error code and zero silent ignores, verified live against real mongod (mandatory wire_rejection_error and unsupported_must_error/error_parity evidence).
- **`not_implemented`**: Standard MongoDB catalog feature not implemented in BlooDB (empty evidence_cases).
- **`unverified`**: Implemented in BlooDB source code (engine/command/wire), but not yet parity-tested against live mongod in the compat harness (empty evidence_cases).
