#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"

TMP_ROOT="$(mktemp -d -t bloodb_verify_XXXXXX)"
cleanup() {
    for pid_var in SERVER_PID TLS_PID PRIM_PID REPL_PID; do
        local pid="${!pid_var:-}"
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
            wait "$pid" 2>/dev/null || true
        fi
    done
    rm -rf "$TMP_ROOT"
}
trap cleanup EXIT

free_port() {
    python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()'
}

wait_health() {
    local url="$1"
    local log_file="$2"
    for _ in $(seq 1 60); do
        if python3 - "$url" << 'PY' >/dev/null 2>&1
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], timeout=1)
PY
        then
            return 0
        fi
        sleep 0.1
    done
    cat "$log_file" >&2 || true
    return 1
}

echo "=== Gate 1/6: blood check --all-errors & blood test (incl. 5-seed DST) ==="
(cd "$REPO_ROOT" && blood check --all-errors && blood test)

echo "=== Gate 2/6: Build dist/bloodb & dist/bloodb.cgi (v0.1.2) ==="
"$REPO_ROOT/scripts/build.sh"
V1="$("$REPO_ROOT/dist/bloodb" --version)"
V2="$("$REPO_ROOT/dist/bloodb.cgi" --version)"
echo "$V1"
echo "$V2"
[[ "$V1" == "bloodb 0.1.2" ]]
[[ "$V2" == "bloodb 0.1.2" ]]

echo "=== Gate 3/6: CLI + Paged Zstd BSON + BW2L torn-tail recovery + Hot Backup + PITR ==="
CLI_DB="$TMP_ROOT/cli_db"
BK_DIR="$TMP_ROOT/bk"
PITR_DB="$TMP_ROOT/pitr_db"
cat > "$TMP_ROOT/users.ndjson" << 'EOF'
{"_id":"u1","name":"Ada","city":"Tokyo","age":36}
{"_id":"u2","name":"Lin","city":"Tokyo","age":28}
{"_id":"u3","name":"Ken","city":"Osaka","age":41}
EOF
"$REPO_ROOT/dist/bloodb" import --data "$CLI_DB" --collection users "$TMP_ROOT/users.ndjson" >/dev/null
"$REPO_ROOT/dist/bloodb" query --data "$CLI_DB" '{"action":"createIndex","collection":"users","key":{"city":1,"age":-1}}' >/dev/null

PRE_DROP_LSN="$(python3 - "$REPO_ROOT/dist/bloodb" "$CLI_DB" "$BK_DIR" << 'PY'
import hashlib, json, os, subprocess, sys

bin_path, db_dir, bk_dir = sys.argv[1], sys.argv[2], sys.argv[3]

def q(payload):
    out = subprocess.check_output([bin_path, "query", "--data", db_dir, json.dumps(payload)], text=True)
    return json.loads(out)

exp = q({"action": "explain", "collection": "users", "filter": {"city": "Tokyo", "age": {"$gte": 30}}})
assert exp["ok"] and exp["result"]["plan"] == "IXSCAN(city_1_age_-1)", exp

# Inject 17 corrupt bytes simulating a torn BW2L tail at EOF of wal.log
wal_path = os.path.join(db_dir, "wal.log")
with open(wal_path, "ab") as f:
    f.write(b"BW2L\xde\xad\xbe\xef" + b"\x11" * 9)

# Recover via checkpoint -> writes BLOODB03 snapshot (header+payload SHA-256) + slotted Zstd BSON pages
cp = q({"action": "checkpoint"})
assert cp["ok"] and cp["result"]["checkpointGen"] == 1, cp
snap_path = os.path.join(db_dir, "snapshot.bdb")
assert os.path.isfile(snap_path)
with open(snap_path, "rb") as sf:
    assert sf.read(8) == b"BLOODB03"
assert os.path.isfile(os.path.join(db_dir, "pages", "users.000000000001.pages"))
assert not os.path.exists(os.path.join(db_dir, "pages", "users.pdir"))
assert os.path.getsize(wal_path) == 0

# Run online hot backup and verify every file's SHA-256 digest in backup_manifest.json
subprocess.check_call([bin_path, "backup", "--data", db_dir, "--dest", bk_dir], stdout=subprocess.DEVNULL)
manifest_path = os.path.join(bk_dir, "backup_manifest.json")
assert os.path.isfile(manifest_path)
with open(manifest_path) as f:
    manifest = json.load(f)
assert manifest["version"] == "BlooDB-Backup-1", manifest
assert len(manifest["files"]) > 0, manifest
for entry in manifest["files"]:
    p = os.path.join(bk_dir, entry["path"])
    assert os.path.isfile(p), p
    with open(p, "rb") as bf:
        data = bf.read()
    assert len(data) == entry["bytes"], entry
    assert hashlib.sha256(data).hexdigest() == entry["sha256"], entry

# Post-checkpoint insert (must be replayed from WAL on PITR)
ins = q({"action": "insertOne", "collection": "users", "document": {"_id": "u4", "name": "Mina", "city": "Kyoto", "age": 31}})
assert ins["ok"], ins
st = q({"action": "stats"})
assert st["ok"] and st["result"]["totalDocuments"] == 4, st
pre_drop_lsn = st["result"]["lastLsn"]

# Accidental dropCollection
dr = q({"action": "dropCollection", "collection": "users"})
assert dr["ok"], dr
st2 = q({"action": "stats"})
assert st2["result"]["totalDocuments"] == 0, st2

exported_after_drop = subprocess.check_output([bin_path, "export", "--data", db_dir, "--collection", "users"], text=True).strip()
assert exported_after_drop == "", exported_after_drop

print(pre_drop_lsn)
PY
)"

"$REPO_ROOT/dist/bloodb" pitr --data "$CLI_DB" --dest "$PITR_DB" --lsn "$PRE_DROP_LSN" >/dev/null
python3 - "$REPO_ROOT/dist/bloodb" "$PITR_DB" "$PRE_DROP_LSN" << 'PY'
import json, subprocess, sys
bin_path, pitr_dir, pre_lsn = sys.argv[1], sys.argv[2], int(sys.argv[3])
out = subprocess.check_output([bin_path, "query", "--data", pitr_dir, json.dumps({"action": "stats"})], text=True)
st = json.loads(out)
assert st["ok"] and st["result"]["totalDocuments"] == 4, st
exported = subprocess.check_output([bin_path, "export", "--data", pitr_dir, "--collection", "users"], text=True).strip().splitlines()
assert len(exported) == 4, exported
print(f"[OK] Gate 3 passed: IXSCAN + BW2L 17-byte torn-tail + pages/ + SHA-256 backup + PITR (lsn={pre_lsn}) verified.")
PY

echo "=== Gate 4/6: 8-Process Concurrent CGI ACID Bank Transfer Torture Test ==="
CGI_DB="$TMP_ROOT/cgi_db"
python3 - "$REPO_ROOT/dist/bloodb" "$REPO_ROOT/dist/bloodb.cgi" "$CGI_DB" << 'PY'
import concurrent.futures, json, os, random, subprocess, sys, time

cli_bin, cgi_bin, db_dir = sys.argv[1], sys.argv[2], sys.argv[3]

def cgi_get(accept, data_dir=db_dir):
    env = {
        **os.environ,
        "GATEWAY_INTERFACE": "CGI/1.1",
        "REQUEST_METHOD": "GET",
        "HTTP_ACCEPT": accept,
    }
    if data_dir is None:
        env.pop("BLOODB_DATA_DIR", None)
    else:
        env["BLOODB_DATA_DIR"] = data_dir
    p = subprocess.run([cgi_bin], stdout=subprocess.PIPE, env=env, check=True)
    hdrs, body = p.stdout.split(b"\r\n\r\n", 1)
    status = int([l for l in hdrs.decode().split("\r\n") if l.startswith("Status:")][0].split()[1])
    return status, body.decode()

def cgi_post(payload, api_key=None, data_dir=db_dir):
    body = json.dumps(payload).encode()
    env = {
        **os.environ,
        "GATEWAY_INTERFACE": "CGI/1.1",
        "REQUEST_METHOD": "POST",
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": "application/json",
    }
    if data_dir is None:
        env.pop("BLOODB_DATA_DIR", None)
    else:
        env["BLOODB_DATA_DIR"] = data_dir
    if api_key is not None:
        env["HTTP_X_API_KEY"] = api_key
    p = subprocess.run([cgi_bin], input=body, stdout=subprocess.PIPE, env=env, check=True)
    hdrs, out = p.stdout.split(b"\r\n\r\n", 1)
    status = int([l for l in hdrs.decode().split("\r\n") if l.startswith("Status:")][0].split()[1])
    return status, json.loads(out.decode())

# Verify CGI refuses missing BLOODB_DATA_DIR, unauthenticated writes, and setupAuth over CGI (P1 #12)
st_nodir, _ = cgi_get("application/json", data_dir=None)
assert st_nodir == 403, st_nodir
st_code, html = cgi_get("text/html")
assert st_code == 200 and "BlooDB Studio" in html, st_code
st_unauth_w, _ = cgi_post({"action": "insertOne", "collection": "accounts", "document": {"_id": "bad"}})
assert st_unauth_w == 403, st_unauth_w
st_unauth_sa, _ = cgi_post({"action": "setupAuth", "username": "admin", "password": "strongpassword"})
assert st_unauth_sa == 403, st_unauth_sa

# Bootstrap RBAC via CLI (required by P1 #12) and authenticate subsequent CGI calls
sa_out = subprocess.check_output(
    [cli_bin, "query", "--data", db_dir, json.dumps({"action": "setupAuth", "username": "admin", "password": "strongpassword"})],
    text=True,
)
sa = json.loads(sa_out)
assert sa["ok"], sa
api_tok = sa["result"]["token"]

for i in range(4):
    s, r = cgi_post({"action": "insertOne", "collection": "accounts", "document": {"_id": f"a{i}", "balance": 1000}}, api_key=api_tok)
    assert s == 200 and r["ok"], (s, r)

def worker(wid):
    rng = random.Random(1000 + wid)
    committed = 0
    for step in range(5):
        src = f"a{rng.randrange(4)}"
        dst = f"a{rng.randrange(4)}"
        while dst == src:
            dst = f"a{rng.randrange(4)}"
        amt = rng.randint(1, 50)
        for attempt in range(40):
            s, b = cgi_post({"action": "beginTransaction", "ttlMs": 30000}, api_key=api_tok)
            assert s == 200 and b["ok"], b
            tx_id = b["result"]["txId"]
            cgi_post({"action": "findOne", "txId": tx_id, "collection": "accounts", "filter": {"_id": src}}, api_key=api_tok)
            cgi_post({"action": "findOne", "txId": tx_id, "collection": "accounts", "filter": {"_id": dst}}, api_key=api_tok)
            s1, _ = cgi_post({"action": "updateOne", "txId": tx_id, "collection": "accounts", "filter": {"_id": src}, "update": {"$inc": {"balance": -amt}}}, api_key=api_tok)
            s2, _ = cgi_post({"action": "updateOne", "txId": tx_id, "collection": "accounts", "filter": {"_id": dst}, "update": {"$inc": {"balance": amt}}}, api_key=api_tok)
            s3, _ = cgi_post({"action": "insertOne", "txId": tx_id, "collection": "ledger", "document": {"wid": wid, "step": step, "src": src, "dst": dst, "amt": amt}}, api_key=api_tok)
            assert s1 == 200 and s2 == 200 and s3 == 200
            sc, cr = cgi_post({"action": "commitTransaction", "txId": tx_id}, api_key=api_tok)
            if sc == 200:
                committed += 1
                break
            assert sc == 409 and cr.get("code") == "TX_CONFLICT", (sc, cr)
            time.sleep(0.01 * rng.randint(1, 4))
        else:
            raise AssertionError("Too many TX_CONFLICT retries")
    return committed

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
    total_committed = sum(ex.map(worker, range(8)))

assert total_committed == 40, total_committed
s, accs = cgi_post({"action": "find", "collection": "accounts", "filter": {}}, api_key=api_tok)
assert s == 200
total_bal = sum(d["balance"] for d in accs["result"]["documents"])
assert total_bal == 4000, f"Balance conservation violated! got {total_bal}"

s, led = cgi_post({"action": "count", "collection": "ledger"}, api_key=api_tok)
assert s == 200 and led["result"]["count"] == 40, led
print(f"[OK] Gate 4 passed: CGI security refusals + CLI auth bootstrap + 8 CGI workers, 40 ACID transfers, total balance strictly {total_bal}, ledger count 40.")
PY

echo "=== Gate 5/6: Live HTTP (RBAC, BM25, Vector, Cursors, NDJSON, SSE, Metrics, Restart) + TLS 1.3 ==="
HTTP_DB="$TMP_ROOT/http_db"
PORT="$(free_port)"

start_http_server() {
    "$REPO_ROOT/dist/bloodb" serve --host 127.0.0.1 --port "$PORT" --data "$HTTP_DB" --api-key secret123 >"$TMP_ROOT/server.log" 2>&1 &
    SERVER_PID=$!
    wait_health "http://127.0.0.1:${PORT}/health" "$TMP_ROOT/server.log"
}

start_http_server

python3 - "$PORT" << 'PY'
import json, sys, urllib.error, urllib.request

port = sys.argv[1]
base = f"http://127.0.0.1:{port}"

def get(path, headers=None):
    req = urllib.request.Request(base + path, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

def post_raw(path, payload, headers=None):
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(base + path, data=json.dumps(payload).encode(), headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

def post(path, payload, key=None):
    hdrs = {"X-API-Key": key} if key else {}
    st, txt = post_raw(path, payload, hdrs)
    return st, json.loads(txt)

st, html = get("/")
assert st == 200 and "BlooDB Studio" in html
st, health = get("/health")
assert st == 200 and json.loads(health)["ok"]

st, _ = post("/api", {"action": "stats"})
assert st == 401, st

# Argon2id multi-user RBAC
st, sa = post("/api", {"action": "setupAuth", "username": "admin", "password": "strongpassword"}, key="secret123")
assert st == 200 and sa["ok"], sa
root_tok = sa["result"]["token"]
assert root_tok.startswith("bdb_tok_"), sa

st, lg = post("/api", {"action": "login", "username": "admin", "password": "strongpassword"})
assert st == 200 and lg["ok"], lg
admin_tok = lg["result"]["token"]

st, cu = post("/api", {
    "action": "createUser",
    "username": "docs_reader",
    "password": "readerpassword",
    "roles": [{"role": "read", "collection": "docs"}],
}, key=admin_tok)
assert st == 200 and cu["ok"], cu
st, rlg = post("/api", {"action": "login", "username": "docs_reader", "password": "readerpassword"})
assert st == 200 and rlg["ok"], rlg
r_tok = rlg["result"]["token"]

# Populate docs + secret_col + vecs + users/orders
st, _ = post("/api", {"action": "createIndex", "collection": "docs", "key": {"title": "text", "body": "text"}, "weights": {"title": 2.0, "body": 1.0}}, key="secret123")
assert st == 200
st, _ = post("/api", {"action": "insertMany", "collection": "docs", "documents": [
    {"_id": "d1", "title": "Blood DB", "body": "高速なドキュメントデータベース"},
    {"_id": "d2", "title": "Tea", "body": "今日は緑茶を飲みます"},
    {"_id": "d3", "title": "Rust", "body": "システムプログラミング"},
]}, key="secret123")
assert st == 200
st, _ = post("/db/secret_col/insert", {"document": {"_id": "s1", "val": "classified"}}, key="secret123")
assert st == 200

# Verify collection-scoped RBAC enforcement
st, ok_d = post("/api", {"action": "count", "collection": "docs"}, key=r_tok)
assert st == 200 and ok_d["result"]["count"] == 3, (st, ok_d)
st, deny_s = post("/api", {"action": "count", "collection": "secret_col"}, key=r_tok)
assert st == 403, (st, deny_s)
st, deny_w = post("/api", {"action": "insertOne", "collection": "docs", "document": {"_id": "d9"}}, key=r_tok)
assert st == 403, (st, deny_w)

# BM25 EN + JP text search
st, en = post("/api", {"action": "find", "collection": "docs", "filter": {"$text": {"$search": "blood"}}, "projection": {"score": {"$meta": "textScore"}}}, key=r_tok)
assert st == 200 and len(en["result"]["documents"]) == 1 and en["result"]["documents"][0]["_id"] == "d1", en
st, jp = post("/api", {"action": "find", "collection": "docs", "filter": {"$text": {"$search": "データベース"}}}, key=r_tok)
assert st == 200 and len(jp["result"]["documents"]) == 1 and jp["result"]["documents"][0]["_id"] == "d1", jp

# Vector search
st, _ = post("/api", {"action": "createVectorIndex", "collection": "vecs", "name": "v_emb", "path": "emb", "dimensions": 3, "metric": "cosine"}, key="secret123")
assert st == 200
st, _ = post("/api", {"action": "insertMany", "collection": "vecs", "documents": [
    {"_id": "vx", "emb": [1.0, 0.0, 0.0]},
    {"_id": "vy", "emb": [0.0, 1.0, 0.0]},
    {"_id": "vz", "emb": [0.95, 0.05, 0.0]},
]}, key="secret123")
assert st == 200
st, vs = post("/api", {"action": "vectorSearch", "collection": "vecs", "index": "v_emb", "queryVector": [1.0, 0.0, 0.0], "limit": 2}, key="secret123")
assert st == 200 and [d["_id"] for d in vs["result"]["documents"]] == ["vx", "vz"], vs

# Pinned cursor (batchSize + getMore) + NDJSON stream (/api/stream)
st, p1 = post("/api", {"action": "find", "collection": "docs", "filter": {}, "sort": {"_id": 1}, "batchSize": 2}, key=r_tok)
assert st == 200 and len(p1["result"]["documents"]) == 2 and p1["result"]["hasMore"] is True, p1
cid = p1["result"]["cursorId"]
st, p2 = post("/api", {"action": "getMore", "cursorId": cid, "batchSize": 2}, key=r_tok)
assert st == 200 and len(p2["result"]["documents"]) == 1 and p2["result"]["hasMore"] is False, p2

st, ndj = post_raw("/api/stream", {"action": "find", "collection": "docs", "filter": {}, "sort": {"_id": 1}}, {"X-API-Key": r_tok})
lines = [json.loads(l) for l in ndj.strip().splitlines() if l.strip()]
assert st == 200 and [x["_id"] for x in lines] == ["d1", "d2", "d3"], (st, lines)

# Change stream SSE (GET /changes)
st, sse = get("/changes?since=0&collection=docs", {"X-API-Key": r_tok})
assert st == 200 and "event: upsert" in sse and "d1" in sse, (st, sse)

# Prometheus metrics (GET /metrics)
st, met = get("/metrics", {"X-API-Key": "secret123"})
assert st == 200 and "bloodb_" in met, (st, met[:200])

# REST endpoints + $lookup/$facet
st, r1 = post("/db/users/insert", {"document": {"_id": "u1", "name": "Ada"}}, key="secret123")
assert st == 200 and r1["ok"], r1
st, r2 = post("/db/orders/insert", {"document": {"_id": "o1", "userId": "u1", "amt": 250}}, key="secret123")
assert st == 200 and r2["ok"], r2
st, r3 = post("/db/orders/insert", {"document": {"_id": "o2", "userId": "u1", "amt": 150}}, key="secret123")
assert st == 200 and r3["ok"], r3
st, agg = post("/api", {
    "action": "aggregate",
    "collection": "users",
    "pipeline": [
        {"$lookup": {"from": "orders", "localField": "_id", "foreignField": "userId", "as": "orders"}},
        {"$facet": {
            "joined": [{"$addFields": {"cnt": {"$size": "$orders"}}}],
            "total": [{"$count": "n"}],
        }},
    ],
}, key="secret123")
assert st == 200 and agg["ok"], agg
f = agg["result"]["documents"][0]
assert f["joined"][0]["cnt"] == 2 and f["total"][0]["n"] == 1, f
print("[OK] Gate 5a passed: RBAC, BM25 EN+JP, Vector, Cursors, NDJSON, SSE, Metrics, $lookup/$facet verified.")
PY

kill -TERM "$SERVER_PID"
wait "$SERVER_PID"
unset SERVER_PID

start_http_server
python3 - "$PORT" << 'PY'
import json, sys, urllib.request
port = sys.argv[1]
req = urllib.request.Request(
    f"http://127.0.0.1:{port}/db/users/find",
    data=json.dumps({"filter": {"_id": "u1"}}).encode(),
    headers={"Content-Type": "application/json", "X-API-Key": "secret123"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=5) as r:
    data = json.loads(r.read().decode())
assert data["ok"] and data["result"]["documents"][0]["name"] == "Ada", data
print("[OK] Gate 5b passed: Data survived SIGTERM restart cleanly.")
PY
kill -TERM "$SERVER_PID"
wait "$SERVER_PID"
unset SERVER_PID

# Live TLS 1.3 verification
TLS_DB="$TMP_ROOT/tls_db"
TLS_PORT="$(free_port)"
TLS_CERT="$TMP_ROOT/server.crt"
TLS_KEY="$TMP_ROOT/server.key"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1 \
    -subj "/CN=localhost" \
    -addext "basicConstraints=critical,CA:FALSE" \
    -addext "keyUsage=critical,digitalSignature" \
    -addext "extendedKeyUsage=serverAuth" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" \
    -keyout "$TLS_KEY" -out "$TLS_CERT" >/dev/null 2>&1

"$REPO_ROOT/dist/bloodb" serve --host 127.0.0.1 --port "$TLS_PORT" --data "$TLS_DB" --tls-cert "$TLS_CERT" --tls-key "$TLS_KEY" >"$TMP_ROOT/tls_server.log" 2>&1 &
TLS_PID=$!
python3 - "$TLS_PORT" "$TLS_CERT" "$TMP_ROOT/tls_server.log" << 'PY'
import json, socket, ssl, sys, time

port, cert_path, log_path = int(sys.argv[1]), sys.argv[2], sys.argv[3]
ctx = ssl.create_default_context(cafile=cert_path)
ctx.minimum_version = ssl.TLSVersion.TLSv1_3

def tls_post(payload):
    body = json.dumps(payload).encode()
    req = (
        f"POST /api HTTP/1.1\r\n"
        f"Host: localhost:{port}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode() + body
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
        with ctx.wrap_socket(raw, server_hostname="localhost") as ssock:
            ver = ssock.version()
            assert ver == "TLSv1.3", ver
            ssock.sendall(req)
            chunks = []
            while True:
                buf = ssock.recv(4096)
                if not buf:
                    break
                chunks.append(buf)
    resp = b"".join(chunks)
    hdr, bdy = resp.split(b"\r\n\r\n", 1)
    status = int(hdr.decode().split("\r\n")[0].split()[1])
    return ver, status, json.loads(bdy.decode())

last_err = None
for _ in range(60):
    try:
        ver, st, ins = tls_post({"action": "insertOne", "collection": "tls_items", "document": {"_id": "t1", "ok": True}})
        break
    except Exception as e:
        last_err = e
        time.sleep(0.1)
else:
    with open(log_path) as f:
        sys.stderr.write(f.read())
    raise AssertionError(f"TLS 1.3 server failed to respond: {last_err}")

assert st == 200 and ins["ok"], (st, ins)
ver2, st2, fnd = tls_post({"action": "findOne", "collection": "tls_items", "filter": {"_id": "t1"}})
assert ver2 == "TLSv1.3" and st2 == 200 and fnd["result"]["document"]["ok"] is True, (ver2, st2, fnd)
print(f"[OK] Gate 5c passed: Native {ver2} HTTPS insertOne/findOne verified.")
PY
kill -TERM "$TLS_PID"
wait "$TLS_PID"
unset TLS_PID

echo "=== Gate 6/6: Live MongoDB Wire Protocol (--mongo-port) + Streaming Replication (--replica-of) ==="
PRIM_DB="$TMP_ROOT/prim_db"
REPL_DB="$TMP_ROOT/repl_db"
PRIM_PORT="$(free_port)"
REPL_PORT="$(free_port)"
MONGO_PORT="$(free_port)"

"$REPO_ROOT/dist/bloodb" serve --host 127.0.0.1 --port "$PRIM_PORT" --mongo-port "$MONGO_PORT" --data "$PRIM_DB" >"$TMP_ROOT/prim.log" 2>&1 &
PRIM_PID=$!
wait_health "http://127.0.0.1:${PRIM_PORT}/health" "$TMP_ROOT/prim.log"

"$REPO_ROOT/dist/bloodb" serve --host 127.0.0.1 --port "$REPL_PORT" --data "$REPL_DB" --replica-of "http://127.0.0.1:${PRIM_PORT}" >"$TMP_ROOT/repl.log" 2>&1 &
REPL_PID=$!
wait_health "http://127.0.0.1:${REPL_PORT}/health" "$TMP_ROOT/repl.log"

python3 - "$PRIM_PORT" "$REPL_PORT" "$MONGO_PORT" << 'PY'
import json, socket, struct, sys, time, urllib.error, urllib.request

prim_port, repl_port, mongo_port = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])

def encode_bson_val(name, val):
    k = name.encode("utf-8") + b"\x00"
    if isinstance(val, bool):
        return b"\x08" + k + (b"\x01" if val else b"\x00")
    if isinstance(val, int):
        if -2147483648 <= val <= 2147483647:
            return b"\x10" + k + struct.pack("<i", val)
        return b"\x12" + k + struct.pack("<q", val)
    if isinstance(val, float):
        return b"\x01" + k + struct.pack("<d", val)
    if isinstance(val, str):
        bs = val.encode("utf-8") + b"\x00"
        return b"\x02" + k + struct.pack("<i", len(bs)) + bs
    if val is None:
        return b"\x0a" + k
    if isinstance(val, dict):
        return b"\x03" + k + encode_bson(val)
    if isinstance(val, list):
        arr = {str(i): x for i, x in enumerate(val)}
        return b"\x04" + k + encode_bson(arr)
    raise TypeError(f"Unsupported BSON value: {type(val)}")

def encode_bson(doc):
    body = b"".join(encode_bson_val(k, v) for k, v in doc.items()) + b"\x00"
    return struct.pack("<i", len(body) + 4) + body

def decode_bson(buf, off=0):
    total = struct.unpack_from("<i", buf, off)[0]
    end = off + total
    pos = off + 4
    out = {}
    while pos < end - 1:
        t = buf[pos]
        pos += 1
        nul = buf.index(b"\x00", pos)
        key = buf[pos:nul].decode("utf-8")
        pos = nul + 1
        if t == 0x01:
            out[key] = struct.unpack_from("<d", buf, pos)[0]
            pos += 8
        elif t == 0x02:
            sln = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
            out[key] = buf[pos:pos + sln - 1].decode("utf-8")
            pos += sln
        elif t == 0x03:
            sub, nxt = decode_bson(buf, pos)
            out[key] = sub
            pos = nxt
        elif t == 0x04:
            sub, nxt = decode_bson(buf, pos)
            out[key] = [sub[str(i)] for i in range(len(sub))]
            pos = nxt
        elif t == 0x08:
            out[key] = buf[pos] != 0
            pos += 1
        elif t == 0x0a:
            out[key] = None
        elif t == 0x10:
            out[key] = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
        elif t == 0x12:
            out[key] = struct.unpack_from("<q", buf, pos)[0]
            pos += 8
        else:
            raise ValueError(f"Unsupported BSON type {t:#x}")
    return out, end

def recv_exact(sock, n):
    chunks = []
    got = 0
    while got < n:
        c = sock.recv(n - got)
        if not c:
            raise EOFError("Socket closed early")
        chunks.append(c)
        got += len(c)
    return b"".join(chunks)

def mongo_send(sock, pkt):
    sock.sendall(pkt)
    hdr = recv_exact(sock, 16)
    msg_len, req_id, resp_to, opcode = struct.unpack("<iiii", hdr)
    rest = recv_exact(sock, msg_len - 16)
    return opcode, rest

def make_op_query(req_id, ns, query_doc):
    payload = struct.pack("<i", 0) + ns.encode("utf-8") + b"\x00" + struct.pack("<ii", 0, -1) + encode_bson(query_doc)
    return struct.pack("<iiii", 16 + len(payload), req_id, 0, 2004) + payload

def make_op_msg(req_id, body_doc):
    payload = struct.pack("<I", 0) + b"\x00" + encode_bson(body_doc)
    return struct.pack("<iiii", 16 + len(payload), req_id, 0, 2013) + payload

# 1. Raw TCP MongoDB Wire Protocol (OP_QUERY + OP_MSG)
with socket.create_connection(("127.0.0.1", mongo_port), timeout=5) as sock:
    op, rest = mongo_send(sock, make_op_query(1, "admin.$cmd", {"hello": 1}))
    assert op == 1, op
    hello_doc, _ = decode_bson(rest, 20)
    assert hello_doc.get("ok") == 1.0 and hello_doc.get("ismaster") is True and hello_doc.get("maxWireVersion") == 21, hello_doc

    op, rest = mongo_send(sock, make_op_msg(2, {"insert": "items", "documents": [{"_id": "m1", "k": "wire", "v": 42}]}))
    assert op == 2013, op
    ins_doc, _ = decode_bson(rest, 5)
    assert ins_doc.get("ok") == 1.0 and ins_doc.get("n") == 1, ins_doc

    op, rest = mongo_send(sock, make_op_msg(3, {"find": "items", "filter": {"k": "wire"}}))
    assert op == 2013, op
    f_doc, _ = decode_bson(rest, 5)
    assert f_doc.get("ok") == 1.0 and f_doc["cursor"]["firstBatch"][0]["v"] == 42, f_doc

    op, rest = mongo_send(sock, make_op_msg(4, {"aggregate": "items", "pipeline": [{"$match": {"v": 42}}, {"$project": {"_id": 1, "v": 1}}]}))
    assert op == 2013, op
    a_doc, _ = decode_bson(rest, 5)
    assert a_doc.get("ok") == 1.0 and a_doc["cursor"]["firstBatch"] == [{"_id": "m1", "v": 42}], a_doc

# 2. HTTP write on Primary -> streaming WAL sync to Replica -> read-only guard -> replPromote
def http_post(port, path, payload):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())

st, _ = http_post(prim_port, "/db/items/insert", {"document": {"_id": "m2", "k": "http", "v": 99}})
assert st == 200
_, pst = http_post(prim_port, "/api", {"action": "stats"})
target_lsn = pst["result"]["lastLsn"]

for _ in range(40):
    _, rst = http_post(repl_port, "/api", {"action": "stats"})
    if rst["result"]["lastLsn"] == target_lsn and rst["result"]["totalDocuments"] == 2:
        break
    time.sleep(0.1)
else:
    raise AssertionError(f"Replica failed to sync to primary LSN {target_lsn}: {rst}")

st, rcnt = http_post(repl_port, "/api", {"action": "count", "collection": "items"})
assert st == 200 and rcnt["result"]["count"] == 2, (st, rcnt)

# Replica rejects writes with 403 REPLICA_READ_ONLY
st, rerr = http_post(repl_port, "/api", {"action": "insertOne", "collection": "items", "document": {"_id": "m3"}})
assert st == 403 and rerr.get("code") == "REPLICA_READ_ONLY", (st, rerr)

# Promote replica -> writes now succeed
st, pr = http_post(repl_port, "/api", {"action": "replPromote"})
assert st == 200 and pr["ok"], (st, pr)
st, ok_w = http_post(repl_port, "/api", {"action": "insertOne", "collection": "items", "document": {"_id": "m3", "promoted": True}})
assert st == 200 and ok_w["ok"], (st, ok_w)
print(f"[OK] Gate 6 passed: Mongo wire OP_QUERY/OP_MSG + streaming replication (LSN={target_lsn}) + 403 guard + replPromote verified.")
PY

echo "ALL 6 VERIFICATION GATES PASSED."
