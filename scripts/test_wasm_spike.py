import socketserver
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from functools import partial
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wasm_parity as wp


class WasmParityHelpersTest(unittest.TestCase):
    def test_normalize_for_parity_replaces_command_timing_elapsed_us(self):
        find_doc = {
            "ok": True,
            "result": {
                "documents": [{"_id": "p1", "price": 100, "elapsedUs": 7}],
                "stats": {"docsExamined": 1, "elapsedUs": 42, "plan": "ID_LOOKUP"},
            },
        }
        norm_find = wp.normalize_for_parity(find_doc)
        self.assertEqual(norm_find["result"]["stats"]["elapsedUs"], "<elapsedUs>")
        self.assertEqual(
            norm_find["result"]["documents"],
            [{"_id": "p1", "price": 100, "elapsedUs": 7}],
        )

        explain_doc = {
            "ok": True,
            "result": {"plan": "IXSCAN", "docsExamined": 2, "elapsedUs": 15},
        }
        norm_explain = wp.normalize_for_parity(explain_doc)
        self.assertEqual(norm_explain["result"]["elapsedUs"], "<elapsedUs>")

    def test_normalize_rejects_negative_elapsed_us(self):
        with self.assertRaises(AssertionError):
            wp.normalize_for_parity({"ok": True, "result": {"elapsedUs": -1}})
        with self.assertRaises(AssertionError):
            wp.normalize_for_parity({"ok": True, "result": {"stats": {"elapsedUs": -1}}})

    def test_compare_results_preserves_user_document_elapsed_us(self):
        nat = [
            {
                "name": "find_user_elapsed_us",
                "status": 200,
                "body": {
                    "ok": True,
                    "result": {
                        "documents": [{"_id": "p1", "elapsedUs": 1}],
                        "stats": {"elapsedUs": 50},
                    },
                },
            }
        ]
        wasm = [
            {
                "name": "find_user_elapsed_us",
                "status": 200,
                "body": {
                    "ok": True,
                    "result": {
                        "documents": [{"_id": "p1", "elapsedUs": 2}],
                        "stats": {"elapsedUs": 0},
                    },
                },
            }
        ]
        mismatches = wp.compare_results(nat, wasm)
        self.assertEqual(len(mismatches), 1)
        self.assertIn("find_user_elapsed_us", mismatches[0])

    def test_compare_results_detects_body_and_status_mismatch(self):
        nat = [{"name": "ping", "status": 200, "body": {"ok": True, "result": {"elapsedUs": 5}}}]
        same = [{"name": "ping", "status": 200, "body": {"ok": True, "result": {"elapsedUs": 0}}}]
        diff_body = [{"name": "ping", "status": 200, "body": {"ok": False}}]
        diff_status = [{"name": "ping", "status": 400, "body": {"ok": True}}]
        self.assertEqual(wp.compare_results(nat, same), [])
        self.assertEqual(len(wp.compare_results(nat, diff_body)), 1)
        self.assertEqual(len(wp.compare_results(nat, diff_status)), 1)

    def test_build_browser_harness_url_uses_selected_wasm_path(self):
        repo_root = wp.REPO_ROOT
        in_repo = repo_root / "dist" / "size.wasm"
        url_in, override_in = wp.build_browser_harness_url(8123, in_repo, repo_root)
        self.assertEqual(
            url_in,
            "http://127.0.0.1:8123/wasm/harness/index.html?deterministic=1&wasm=%2Fdist%2Fsize.wasm",
        )
        self.assertIsNone(override_in)

        with tempfile.TemporaryDirectory() as tmpdir:
            for filename, payload in (
                ("custom.wasm", b"\x00asm\x01\x00\x00\x00"),
                ("size test.wasm", b"\x00asm\x01\x00\x00\x01"),
                ("最小.wasm", b"\x00asm\x01\x00\x00\x02"),
            ):
                with self.subTest(filename=filename):
                    ext_wasm = Path(tmpdir) / filename
                    ext_wasm.write_bytes(payload)
                    port = wp.find_free_port()
                    url_ext, override_ext = wp.build_browser_harness_url(port, ext_wasm, repo_root)
                    self.assertEqual(override_ext, wp.SELECTED_WASM_ROUTE)
                    params = urllib.parse.parse_qs(urllib.parse.urlsplit(url_ext).query)
                    wasm_param = params["wasm"][0]
                    self.assertEqual(wasm_param, wp.SELECTED_WASM_ROUTE)
                    encoded_request_path = urllib.parse.quote(wasm_param, safe="/%")

                    handler = partial(
                        wp.QuietHandler,
                        directory=str(repo_root),
                        selected_wasm_route=override_ext,
                        selected_wasm_path=ext_wasm.resolve(),
                    )
                    httpd = socketserver.TCPServer(("127.0.0.1", port), handler)
                    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                    thread.start()
                    try:
                        with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}{encoded_request_path}", timeout=5
                        ) as resp:
                            self.assertEqual(resp.status, 200)
                            self.assertEqual(resp.headers.get("Content-Type"), "application/wasm")
                            self.assertEqual(resp.read(), payload)
                    finally:
                        httpd.shutdown()
                        httpd.server_close()

    def test_quiet_handler_decodes_percent_encoded_selected_wasm_route(self):
        repo_root = wp.REPO_ROOT
        with tempfile.TemporaryDirectory() as tmpdir:
            for filename, payload in (
                ("size test.wasm", b"\x00asm\x01\x00\x00\x10"),
                ("最小.wasm", b"\x00asm\x01\x00\x00\x20"),
            ):
                with self.subTest(filename=filename):
                    ext_wasm = Path(tmpdir) / filename
                    ext_wasm.write_bytes(payload)
                    port = wp.find_free_port()
                    raw_route = f"/__selected_wasm__/{filename}"
                    encoded_path = f"/__selected_wasm__/{urllib.parse.quote(filename, safe='')}"

                    handler = partial(
                        wp.QuietHandler,
                        directory=str(repo_root),
                        selected_wasm_route=raw_route,
                        selected_wasm_path=ext_wasm.resolve(),
                    )
                    httpd = socketserver.TCPServer(("127.0.0.1", port), handler)
                    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                    thread.start()
                    try:
                        with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}{encoded_path}", timeout=5
                        ) as resp:
                            self.assertEqual(resp.status, 200)
                            self.assertEqual(resp.headers.get("Content-Type"), "application/wasm")
                            self.assertEqual(resp.read(), payload)
                    finally:
                        httpd.shutdown()
                        httpd.server_close()

    def test_worker_serialization_node_suite(self):
        test_file = wp.REPO_ROOT / "wasm" / "harness" / "worker.test.mjs"
        proc = subprocess.run(
            ["node", "--test", str(test_file)],
            cwd=wp.REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"worker.test.mjs failed:\n{proc.stdout}\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
