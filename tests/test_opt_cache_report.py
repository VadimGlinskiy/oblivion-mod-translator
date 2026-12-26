from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "measure_opt_cache.py"
_SPEC = importlib.util.spec_from_file_location("measure_opt_cache", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)


class TestOptCacheReport(unittest.TestCase):
    def test_book_fragments_count_as_one_source_record_and_missing_fields_unknown(self) -> None:
        events = [
            {
                "stage": "translate",
                "accepted_source_ids": ["BOOK:1", "INFO:1"],
                "cache_read": 1000,
                "uncached_input": 200,
                "output": 100,
                "reasoning": None,
                "turns": 1,
                "tool_calls": 1,
                "retries": 0,
            },
            {
                "stage": "translate",
                # Same BOOK:1 (part 2) must NOT double-count as a second source record
                "accepted_source_ids": ["BOOK:1"],
                "cache_read": 2000,
                "uncached_input": 200,
                "output": 100,
                "reasoning": None,
                "turns": 1,
                "tool_calls": 1,
                "retries": 0,
            },
        ]
        summary = _MOD.summarize_telemetry(events, label="test_run")
        self.assertEqual(summary["accepted_source_records"], 2)
        self.assertEqual(summary["totals"]["cache_read"], 3000)
        self.assertEqual(summary["per_1000_records"]["cache_read"], 1_500_000.0)
        self.assertEqual(summary["totals"]["reasoning"], "unknown")
        self.assertEqual(summary["wall_seconds"], "unknown")

    def test_analytical_worker_reset_reduces_cache_read(self) -> None:
        proj = _MOD.analytical_worker_comparison(
            total_batches=50,
            base_context_tokens=20_000,
            batch_delta_tokens=3_000,
            worker_batch_limit=8,
        )
        self.assertLess(proj["workers_cache_read"], proj["single_session_cache_read"])
        self.assertGreater(proj["reduction_percent"], 50.0)


if __name__ == "__main__":
    unittest.main()
