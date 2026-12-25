from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translator.reuse import ResponseCache, compute_response_cache_key  # noqa: E402


class P3ResponseCacheTests(unittest.TestCase):
    def test_p35_t18_full_key_invalidation_and_revalidation_on_hit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            cache = ResponseCache(work)
            base_args = dict(
                targets={"1": "Find the Iron Sword."},
                context=[{"role": "scene_header", "orig": "Weapons"}],
                terms={"Iron Sword": "Железный меч"},
                model="local-8b",
                model_version="v1",
                generation_params={"temperature": 0.2},
                transport_format="json",
                target_language="ru",
                rules_version="1.0",
                project_id="proj-a",
            )
            k1 = compute_response_cache_key(**base_args)
            # Changing a term invalidates the key for dependent rows
            k_term = compute_response_cache_key(**{**base_args, "terms": {"Iron Sword": "Меч из железа"}})
            self.assertNotEqual(k1, k_term)
            # Changing project_id isolates cache between projects
            k_proj = compute_response_cache_key(**{**base_args, "project_id": "proj-b"})
            self.assertNotEqual(k1, k_proj)

            cache.put(k1, {"1": "Найди Железный меч."})
            # Validated hit succeeds
            hit = cache.get_validated(k1, validator_fn=lambda m: "ё" not in m["1"])
            self.assertEqual(hit, {"1": "Найди Железный меч."})

            # If a cached entry fails re-validation (e.g. forbidden glyph), it MUST be rejected
            cache.put(k_term, {"1": "Найди меч — плохой глиф"})
            rejected = cache.get_validated(k_term, validator_fn=lambda m: "—" not in m["1"])
            self.assertIsNone(rejected)


if __name__ == "__main__":
    unittest.main()
