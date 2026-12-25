from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translator.transport import (  # noqa: E402
    compact_allowed_for_kind,
    decode_compact_response,
    encode_compact_targets,
    loads_strict_json,
    protect_text,
    restore_text,
)


class P3CompactTransportTests(unittest.TestCase):
    # T09: Quotes, pipe, backslash, newlines, literal marker in original;
    # both JSON and compact pass reversible roundtrip; duplicate key and foreign marker rejected.
    def test_t09_json_and_compact_roundtrip_and_rejections(self) -> None:
        tricky = {
            "1": 'Say "hello" | path C:\\Games\\Oblivion\r\nLine 2 [[T0]] %d',
            "2": "Simple line with | pipe and \\ slash\nsecond line",
        }

        # 1) Protect markers -> JSON roundtrip -> restore
        masked_map = {}
        markers_map = {}
        for k, orig in tricky.items():
            m, mk = protect_text(orig)
            masked_map[k] = m
            markers_map[k] = mk
            self.assertIn("[[T0]]", m) if "[[T0]]" in orig else None

        json_wire = json.dumps(masked_map, ensure_ascii=False)
        json_back = loads_strict_json(json_wire)
        for k, orig in tricky.items():
            restored, errs = restore_text(json_back[k], markers_map[k])
            self.assertEqual(errs, [])
            self.assertEqual(restored, orig)

        # 2) Compact roundtrip -> restore
        compact_wire = encode_compact_targets(masked_map)
        compact_back = decode_compact_response(compact_wire, expected_keys={"1", "2"})
        self.assertEqual(compact_back, masked_map)
        for k, orig in tricky.items():
            restored, errs = restore_text(compact_back[k], markers_map[k])
            self.assertEqual(errs, [])
            self.assertEqual(restored, orig)

        # 3) Duplicate key rejected in BOTH JSON and compact
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            loads_strict_json('{"1": "A", "1": "B"}')
        with self.assertRaisesRegex(ValueError, "duplicate compact key"):
            decode_compact_response("1|A\n1|B", expected_keys={"1"})

        # 4) Foreign/missing marker rejected
        bad_text = masked_map["1"].replace(markers_map["1"][0]["token"], "{{P99}}")
        restored_bad, errs_bad = restore_text(bad_text, markers_map["1"])
        self.assertIsNone(restored_bad)
        self.assertTrue(errs_bad)

        # 5) Compact is disabled for books and HTML markup
        self.assertFalse(compact_allowed_for_kind("book"))
        self.assertFalse(compact_allowed_for_kind("entity", {"1": "<FONT>Hi</FONT>"}))
        self.assertTrue(compact_allowed_for_kind("entity", {"1": "Iron Sword"}))


if __name__ == "__main__":
    unittest.main()
