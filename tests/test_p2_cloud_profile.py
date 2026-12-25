from __future__ import annotations

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translator.cost import validate_cloud_profile, validate_config_schema  # noqa: E402
from translator.providers import OpenAICompatClient, ProviderConfigError  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]


def _valid_cloud_profile() -> dict:
    return {
        "base_url": "https://api.example.com/v1",
        "model": "gpt-4.1-mini",
        "api_key_env": "MY_CLOUD_KEY",
        "context_tokens": 32768,
        "max_output_tokens": 4096,
        "pricing": {
            "input": "2.00",
            "output": "8.00",
            "date": "2026-12-25",
        },
    }


class P2CloudProfileTests(unittest.TestCase):
    def test_config_example_json_passes_strict_schema_validation(self) -> None:
        cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        res = validate_config_schema(cfg, require_cloud=True, require_cloud_api_key=False)
        self.assertIsNotNone(res["cloud"])
        self.assertEqual(res["cloud"]["pricing"]["input"], Decimal("0.40"))
        self.assertEqual(res["cloud"]["pricing"]["cached_input"], Decimal("0.10"))
        self.assertEqual(res["cloud"]["pricing"]["output"], Decimal("1.60"))
        self.assertEqual(res["cloud"]["pricing"]["date"], "2026-12-25")

    def test_valid_cloud_profile_reads_key_from_env_and_defaults_cached_rate(self) -> None:
        validated = validate_cloud_profile(
            _valid_cloud_profile(),
            require_api_key=True,
            env={"MY_CLOUD_KEY": "sk-test-secret-123"},
        )
        self.assertEqual(validated["api_key"], "sk-test-secret-123")
        # When cached_input is omitted, it falls back to regular input rate (section 3.1)
        self.assertEqual(validated["pricing"]["cached_input"], Decimal("2.00"))
        self.assertEqual(validated["pricing"]["reasoning"], Decimal("8.00"))
        self.assertEqual(validated["pricing"]["fee_per_request_usd"], Decimal("0"))

    def test_rejects_non_https_literal_key_missing_env_and_missing_rates(self) -> None:
        # Non-HTTPS URL rejected
        bad_http = _valid_cloud_profile()
        bad_http["base_url"] = "http://api.example.com/v1"
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            validate_cloud_profile(bad_http)

        # Literal api_key in config rejected
        bad_lit = _valid_cloud_profile()
        bad_lit["api_key"] = "sk-never-commit-me"
        with self.assertRaisesRegex(ValueError, "api_key_env"):
            validate_cloud_profile(bad_lit)

        # Missing env var when require_api_key=True rejected
        with self.assertRaisesRegex(ValueError, "MY_CLOUD_KEY"):
            validate_cloud_profile(_valid_cloud_profile(), require_api_key=True, env={})

        # Missing pricing / input / output / date all prohibit paid calls
        for mutator in (
            lambda p: p.pop("pricing"),
            lambda p: p["pricing"].pop("input"),
            lambda p: p["pricing"].pop("output"),
            lambda p: p["pricing"].pop("date"),
            lambda p: p["pricing"].__setitem__("date", "25-12-2026"),
            lambda p: p["pricing"].__setitem__("input", "-1"),
            lambda p: p.__setitem__("model", "auto"),
        ):
            prof = _valid_cloud_profile()
            mutator(prof)
            with self.assertRaises(ValueError):
                validate_cloud_profile(prof)

    def test_unknown_config_keys_are_rejected(self) -> None:
        cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        cfg["unexpected_root_key"] = True
        with self.assertRaisesRegex(ValueError, "Unknown configuration parameter"):
            validate_config_schema(cfg)

        cfg2 = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        cfg2["profiles"]["cloud"]["pricing"]["bogus_rate"] = "1.0"
        with self.assertRaisesRegex(ValueError, "Unknown configuration parameter"):
            validate_config_schema(cfg2)

    def test_client_enforces_https_in_cloud_mode(self) -> None:
        with self.assertRaises(ProviderConfigError):
            OpenAICompatClient(base_url="http://api.example.com/v1", local_only=False, api_key="sk-1")
        client = OpenAICompatClient(base_url="https://api.example.com/v1", local_only=False, api_key="sk-1")
        self.assertEqual(client.base_url, "https://api.example.com/v1")


if __name__ == "__main__":
    unittest.main()
