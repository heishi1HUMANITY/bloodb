import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wasm_parity as wp


class WasmParityHelpersTest(unittest.TestCase):
    def test_normalize_for_parity_replaces_elapsed_us(self):
        doc = {
            "ok": True,
            "result": {
                "documents": [{"_id": "p1", "price": 100}],
                "stats": {"docsExamined": 1, "elapsedUs": 42, "plan": "ID_LOOKUP"},
            },
        }
        norm = wp.normalize_for_parity(doc)
        self.assertEqual(norm["result"]["stats"]["elapsedUs"], "<elapsedUs>")
        self.assertEqual(norm["result"]["documents"], [{"_id": "p1", "price": 100}])

    def test_normalize_rejects_negative_elapsed_us(self):
        with self.assertRaises(AssertionError):
            wp.normalize_for_parity({"elapsedUs": -1})

    def test_compare_results_detects_body_and_status_mismatch(self):
        nat = [{"name": "ping", "status": 200, "body": {"ok": True, "result": {"elapsedUs": 5}}}]
        same = [{"name": "ping", "status": 200, "body": {"ok": True, "result": {"elapsedUs": 0}}}]
        diff_body = [{"name": "ping", "status": 200, "body": {"ok": False}}]
        diff_status = [{"name": "ping", "status": 400, "body": {"ok": True}}]
        self.assertEqual(wp.compare_results(nat, same), [])
        self.assertEqual(len(wp.compare_results(nat, diff_body)), 1)
        self.assertEqual(len(wp.compare_results(nat, diff_status)), 1)


if __name__ == "__main__":
    unittest.main()
