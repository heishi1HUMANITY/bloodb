# Interactive REPL Shell (`bloodb shell`)

## Sub-features

- Line-oriented console (`./dist/bloodb shell --data <DIR> [--api-key KEY]`).
- Built-in shorthands (`help`, `stats`, `metrics`, `collections`, `checkpoint`, `begin`, `commit`, `abort`, `exit` / `quit`) alongside raw MQL JSON commands.
- Stateful prompt transitions from `bloodb> ` to `bloodb [<txId>]> ` while an interactive transaction is active, automatically injecting `txId` into commands until `commit` or `abort`.

## How to get to it (user POV)

Users run `./dist/bloodb shell --data <DIR>` in a terminal to inspect collections and test multi-step transactions interactively.

## Driving it with the harness

Pipe newline-delimited commands over `stdin` with stripped CGI env vars and parse replies delimited by `bloodb(?: \[[^\]]*\])?> `:

```bash
TMP="$(mktemp -d -t bloodb_shell_XXXXXX)"
trap 'rm -rf "$TMP"' EXIT

OUT="$(env -u GATEWAY_INTERFACE -u BLOODB_DATA_DIR ./dist/bloodb shell --data "$TMP/db" << 'EOF'
begin
{"action":"insertOne","collection":"notes","document":{"_id":"n1","msg":"hello"}}
commit
stats
exit
EOF
)"

printf '%s\n' "$OUT" | grep -q 'bloodb \[tx_'
printf '%s\n' "$OUT" | grep -q '"totalDocuments":1'
```

## Gotchas

- `bloodb shell` acquires engine locks per command on `--data`; never drive it against a `--data` directory actively served by `bloodb serve` unless specifically testing cross-process lock contention.
