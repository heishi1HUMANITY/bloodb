# HTTP / TLS 1.3 Server, RBAC, Hybrid Search, Streaming & Studio

## Sub-features

- HTTP MQL RPC (`POST /api`), REST (`POST /db/{col}/{insert|find|update|delete|count}`), health (`GET /health`), Prometheus (`GET /metrics`), and embedded Studio UI (`GET /`).
- Argon2id multi-user RBAC (`setupAuth`, `login`, `createUser`, session tokens, API keys, collection-scoped `read`/`readWrite`, pre-auth DoS & login rate limits).
- Query & 12-stage aggregation (`$lookup`, `$facet`, `$group`, etc.), pinned cursors (`batchSize`, `getMore`, `killCursors`), NDJSON streaming (`POST /api/stream`), and resumable SSE Change Streams (`GET /changes?since=0`, `Last-Event-ID`, `<lsn>:<opIndex>` tokens).
- Hybrid search: ASCII + NFKC/CJK BM25 (`$text`, `$meta: "textScore"`) and NSW vector search (`createVectorIndex`, `vectorSearch` with `cosine`/`l2`/`dot`).
- Native TLS 1.3 listener (`--tls-cert` + `--tls-key`).

## How to get to it (user POV)

Users run `./dist/bloodb serve --host 127.0.0.1 --port <PORT> --data <DIR> [--api-key KEY]` and connect via HTTP clients, browsers (`/`), SSE consumers, or TLS 1.3 clients.

## Driving it with the harness

```bash
TMP="$(mktemp -d -t bloodb_http_XXXXXX)"
PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
SERVER_PID=""
cleanup() {
    if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
        kill -TERM "$SERVER_PID" 2>/dev/null || true
        wait "$SERVER_PID" 2>/dev/null || true
    fi
    rm -rf "$TMP"
}
trap cleanup EXIT

env -u GATEWAY_INTERFACE -u BLOODB_DATA_DIR ./dist/bloodb serve \
    --host 127.0.0.1 --port "$PORT" --data "$TMP/db" --api-key rootkey >"$TMP/server.log" 2>&1 &
SERVER_PID=$!

# Poll /health until ready
for _ in $(seq 1 50); do
    curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1 && break
    sleep 0.1
done

# Verify Studio HTML, auth refusal (401), authenticated write (200), and Prometheus metrics
curl -fsS "http://127.0.0.1:${PORT}/" | grep -q "BlooDB Studio"
test "$(curl -s -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:${PORT}/api" -d '{"action":"stats"}')" = "401"
curl -fsS -X POST "http://127.0.0.1:${PORT}/api" \
    -H "Content-Type: application/json" -H "X-API-Key: rootkey" \
    -d '{"action":"insertOne","collection":"docs","document":{"_id":"d1","body":"高速なデータベース"}}'
curl -fsS "http://127.0.0.1:${PORT}/metrics" -H "X-API-Key: rootkey" | grep -q "bloodb_"
```

Targeted suite run:
```bash
python3 scripts/e2e_review_suite.py dist/bloodb --filter rbac --fail-fast
python3 scripts/e2e_review_suite.py dist/bloodb --filter text_vector --fail-fast
```

## Gotchas

- Always verify `SIGTERM` restart durability (`kill -TERM "$SERVER_PID" && wait "$SERVER_PID"`, restart on same `--data`, re-query) when changing WAL, checkpoint, or index persistence.
- Test collection-scoped users against indirect data paths (`$lookup` `from`, `getMore` on another user's cursor, `/changes`, `/api/stream`), not only `find`.
