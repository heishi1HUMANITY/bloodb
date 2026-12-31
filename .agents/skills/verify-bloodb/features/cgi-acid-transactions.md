# RFC 3875 CGI Mode & Multi-Process ACID Transactions

## Sub-features

- Zero-daemon CGI auto-detection via `GATEWAY_INTERFACE=CGI/1.1` or `*.cgi` `argv[0]` (`dist/bloodb.cgi`, built with `BLOOD_CPU=generic`).
- Hardened CGI boundaries: refuses missing `BLOODB_DATA_DIR`, root `/`, any `BLOODB_DATA_DIR` whose resolved target or unfollowed path prefix (including symlinks residing inside webroot or script directories) overlaps forbidden webroots (while permitting OS ancestor symlinks outside forbidden webroots such as `/tmp` -> `/private/tmp`), unauthenticated writes (`403`), and `setupAuth` over CGI (`403`).
- `GET` with `HTTP_ACCEPT: text/html` serves BlooDB Studio; `POST` with `HTTP_X_API_KEY` executes MQL JSON from `stdin` and emits RFC 3875 `Status:` + headers + JSON body on `stdout`.
- Stateless multi-process ACID transactions (`beginTransaction`, transactional reads/writes, `commitTransaction` / `abortTransaction`) coordinated via POSIX `flock` and WAL undo history, returning `409 TX_CONFLICT` on Snapshot Isolation conflicts.

## How to get to it (user POV)

Users place `bloodb.cgi` on a CGI web host with `BLOODB_DATA_DIR` pointing outside the webroot, bootstrap RBAC once via CLI (`bloodb query --data DIR '{"action":"setupAuth",...}'`), and send HTTP requests that spawn short-lived CGI worker processes.

## Driving it with the harness

```bash
TMP="$(mktemp -d -t bloodb_cgi_XXXXXX)"
trap 'rm -rf "$TMP"' EXIT

# 1. Bootstrap RBAC via CLI (setupAuth over CGI must fail with Status: 403)
TOK="$(./dist/bloodb query --data "$TMP/db" \
    '{"action":"setupAuth","username":"admin","password":"strongpassword"}' \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["token"])')"

# 2. Drive dist/bloodb.cgi via CGI/1.1 env + stdin
BODY='{"action":"insertOne","collection":"accounts","document":{"_id":"a1","balance":1000}}'
RAW="$(printf '%s' "$BODY" | env \
    GATEWAY_INTERFACE="CGI/1.1" \
    REQUEST_METHOD="POST" \
    CONTENT_TYPE="application/json" \
    CONTENT_LENGTH="${#BODY}" \
    BLOODB_DATA_DIR="$TMP/db" \
    HTTP_X_API_KEY="$TOK" \
    ./dist/bloodb.cgi)"
printf '%s\n' "$RAW" | grep -q "Status: 200"
```

Targeted suite run:
```bash
python3 scripts/e2e_review_suite.py dist/bloodb --filter cgi --fail-fast
```

## Gotchas

- If a checkpoint truncates WAL undo history required by an in-flight cross-process CLI/CGI transaction, commit fails fast with `409 TX_CONFLICT` by design.
- CGI responses split headers and JSON body on `\r\n\r\n` and carry HTTP status in the `Status: <code ...>` CGI header rather than an `HTTP/1.1` status line.
