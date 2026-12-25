from __future__ import annotations

import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translator.cost import calculate_call_cost, normalize_provider_usage  # noqa: E402


class P2CostDecimalTests(unittest.TestCase):
    # T14 exact Decimal arithmetic: 10,000 input (4,000 cached), 2,000 output; rates 2 / 0.5 / 8 -> exactly 0.030 USD
    def test_t14_exact_decimal_cost_with_cached_input(self) -> None:
        raw_usage = {
            "prompt_tokens": 10_000,
            "prompt_tokens_details": {"cached_tokens": 4_000},
            "completion_tokens": 2_000,
        }
        pricing = {"input": "2", "cached_input": "0.5", "output": "8"}
        result = calculate_call_cost(raw_usage, pricing)
        self.assertFalse(result["estimated"])
        self.assertEqual(result["cost_usd"], Decimal("0.030"))
        self.assertEqual(result["input_cost_usd"], Decimal("0.012"))
        self.assertEqual(result["cached_cost_usd"], Decimal("0.002"))
        self.assertEqual(result["output_cost_usd"], Decimal("0.016"))
        self.assertEqual(result["fee_usd"], Decimal("0"))

    def test_extra_fees_and_separate_reasoning_tokens(self) -> None:
        # Provider reports thoughts_token_count separately from output_tokens + per-request fee
        raw_usage = {
            "prompt_tokens": 1_000,
            "completion_tokens": 500,
            "thoughts_token_count": 1_000,
        }
        pricing = {
            "input": "1.0",
            "output": "4.0",
            "reasoning": "6.0",
            "fee_per_request_usd": "0.0025",
        }
        result = calculate_call_cost(raw_usage, pricing)
        # 0.001 + 0.002 + 0.006 + 0.0025 = 0.0115
        self.assertEqual(result["cost_usd"], Decimal("0.0115"))
        self.assertEqual(result["reasoning_cost_usd"], Decimal("0.006"))
        self.assertEqual(result["fee_usd"], Decimal("0.0025"))

    def test_anthropic_style_usage_normalization(self) -> None:
        # Anthropic: input_tokens (6,000) excludes cache_read_input_tokens (4,000) -> total 10,000
        norm = normalize_provider_usage({
            "input_tokens": 6_000,
            "cache_read_input_tokens": 4_000,
            "output_tokens": 2_000,
        })
        self.assertTrue(norm["reliable"])
        self.assertEqual(norm["input_tokens"], 10_000)
        self.assertEqual(norm["cached_input_tokens"], 4_000)
        self.assertEqual(norm["output_tokens"], 2_000)

        res = calculate_call_cost(norm, {"input": "2", "cached_input": "0.5", "output": "8"})
        self.assertEqual(res["cost_usd"], Decimal("0.030"))

    def test_missing_provider_usage_marks_cost_as_estimated(self) -> None:
        res = calculate_call_cost(
            None,
            {"input": "2", "output": "8"},
            fallback_input_tokens=5_000,
            fallback_output_tokens=1_000,
        )
        self.assertTrue(res["estimated"])
        # (5000*2 + 1000*8) / 1_000_000 = 0.018
        self.assertEqual(res["cost_usd"], Decimal("0.018"))


if __name__ == "__main__":
    unittest.main()
