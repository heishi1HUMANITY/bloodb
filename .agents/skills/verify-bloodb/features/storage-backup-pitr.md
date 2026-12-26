# Storage, Checkpoints, WAL Repair, Hot Backup & PITR

## Sub-features

- CLI one-shot operations: `query`, `import` (NDJSON / JSON array), `export` (NDJSON), `stats`, `checkpoint`.
- Generational slotted Zstd BSON pages (`pages/<col>.<gen>.pages` with `BPAG` magic) + `snapshot.bdb` (`BLOODB03` magic, header & payload SHA-256) + `.idx` persistent secondary index sidecars.
- `BW4L` WAL (`wal.log`) + `wal_archive/*.wal` segments: automatic short torn-tail truncation, fail-closed interior/full-frame corruption rejection, `repair-wal [--dry-run] [--allow-interior]`, and `prune-wal [--keep-segments N]`.
- Online hot backup (`backup --data SRC --dest DST`) producing `backup_manifest.json` (`BlooDB-Backup-1`) with per-file byte lengths and SHA-256 digests.
- Point-in-Time Recovery (`pitr --data SRC --dest DST --lsn N | --timestamp-ms MS`) replaying snapshot + WAL archives up to exact LSN/timestamp.

## How to get to it (user POV)

Users invoke `./dist/bloodb <subcommand> --data <dir>` directly from a shell or cron script without running a server daemon.

## Driving it with the harness

```bash
TMP="$(mktemp -d -t bloodb_storage_XXXXXX)"
trap 'rm -rf "$TMP"' EXIT

# 1. Import + index + checkpoint
cat > "$TMP/items.ndjson" << 'EOF'
{"_id":"i1","cat":"db","v":10}
{"_id":"i2","cat":"db","v":20}
EOF
./dist/bloodb import --data "$TMP/db" --collection items "$TMP/items.ndjson"
./dist/bloodb query --data "$TMP/db" '{"action":"createIndex","collection":"items","key":{"cat":1,"v":-1}}'
./dist/bloodb checkpoint --data "$TMP/db"

# 2. Verify on-disk invariants (BLOODB03 magic + empty active wal.log after checkpoint)
head -c 8 "$TMP/db/snapshot.bdb" # must equal BLOODB03
test ! -s "$TMP/db/wal.log"

# 3. Hot backup + SHA-256 verification + post-checkpoint write + PITR before accidental drop
./dist/bloodb backup --data "$TMP/db" --dest "$TMP/bk"
./dist/bloodb query --data "$TMP/db" '{"action":"insertOne","collection":"items","document":{"_id":"i3","cat":"db","v":30}}'
PRE_LSN="$(./dist/bloodb stats --data "$TMP/db" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["lastLsn"])')"
./dist/bloodb query --data "$TMP/db" '{"action":"dropCollection","collection":"items"}'
./dist/bloodb pitr --data "$TMP/db" --dest "$TMP/pitr" --lsn "$PRE_LSN"
./dist/bloodb export --data "$TMP/pitr" --collection items # must output 3 NDJSON rows
```

Targeted suite run:
```bash
python3 scripts/e2e_review_suite.py dist/bloodb --filter wal_ --fail-fast
python3 scripts/e2e_review_suite.py dist/bloodb --filter pitr --fail-fast
```

## Gotchas

- Only an incomplete EOF torn tail recovers automatically. A complete WAL frame with a flipped payload or header byte **must** fail closed until `bloodb repair-wal` is run.
- `pitr` to an unreached `lsn` or with a missing middle `wal_archive/*.wal` segment must fail closed rather than silently producing partial state.
