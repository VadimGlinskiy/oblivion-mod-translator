from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translator.reuse import (  # noqa: E402
    apply_approved_templates,
    propose_item_templates,
    russian_plural_form,
    validate_template_rule,
)


class P3TemplatesTests(unittest.TestCase):
    # T15: Russian pluralization (1, 2, 5, 11, 21), unapproved rules disabled, conflicts sent to review,
    # negation / non-item fields blocked.
    def test_t15_pluralization_approved_item_templates_and_guards(self) -> None:
        # 1, 2, 5, 11, 21 days
        forms = ("день", "дня", "дней")
        self.assertEqual(russian_plural_form(1, forms), "день")
        self.assertEqual(russian_plural_form(2, forms), "дня")
        self.assertEqual(russian_plural_form(5, forms), "дней")
        self.assertEqual(russian_plural_form(11, forms), "дней")
        self.assertEqual(russian_plural_form(21, forms), "день")

        # Proposal generator is separate and emits approved=False
        proposals = propose_item_templates([
            {"idx": 0, "grup": "WEAP", "champ": "FULL", "orig": "Iron Sword of Fire"},
            {"idx": 1, "grup": "WEAP", "champ": "FULL", "orig": "Steel Sword of Fire"},
        ])
        self.assertEqual(len(proposals), 1)
        self.assertFalse(proposals[0]["approved"])

        approved_sword_rule = {
            "id": "weap_of_fire_v1",
            "version": 1,
            "approved": True,
            "allowed_fields": ["WEAP.FULL"],
            "pattern": r"(?P<base>Iron Sword|Steel Sword) of Fire",
            "slots": {
                "base": {
                    "type": "choice",
                    "ru_forms": {
                        "Iron Sword": "Железный меч",
                        "Steel Sword": "Стальной меч",
                    },
                }
            },
            "ru_template": "{base} огня",
            "positive_tests": [
                {"input": "Iron Sword of Fire", "expected": "Железный меч огня"},
                {"input": "Steel Sword of Fire", "expected": "Стальной меч огня"},
            ],
            "negative_tests": ["Daedric Sword of Fire", "Iron Sword of Frost"],
        }
        approved_days_rule = {
            "id": "misc_days_v1",
            "version": 1,
            "approved": True,
            "allowed_fields": ["MISC.FULL"],
            "pattern": r"Rations \((?P<days>\d+) days?\)",
            "slots": {"days": {"type": "plural_ru", "ru_forms": ["день", "дня", "дней"]}},
            "ru_template": "Припасы ({days})",
            "positive_tests": [
                {"input": "Rations (1 day)", "expected": "Припасы (1 день)"},
                {"input": "Rations (2 days)", "expected": "Припасы (2 дня)"},
                {"input": "Rations (5 days)", "expected": "Припасы (5 дней)"},
                {"input": "Rations (11 days)", "expected": "Припасы (11 дней)"},
                {"input": "Rations (21 days)", "expected": "Припасы (21 день)"},
            ],
            "negative_tests": ["Rations (many days)"],
        }
        unapproved_rule = {**approved_sword_rule, "id": "unapproved_v1", "approved": False}
        forbidden_book_rule = {**approved_sword_rule, "id": "bad_book_v1", "allowed_fields": ["BOOK.DESC"]}

        self.assertTrue(validate_template_rule(approved_sword_rule)[0])
        self.assertFalse(validate_template_rule(unapproved_rule)[0])
        self.assertFalse(validate_template_rule(forbidden_book_rule)[0])

        res = apply_approved_templates(
            [
                {"idx": 0, "grup": "WEAP", "champ": "FULL", "orig": "Iron Sword of Fire"},
                {"idx": 1, "grup": "WEAP", "champ": "FULL", "orig": "Steel Sword of Fire"},
                {"idx": 2, "grup": "MISC", "champ": "FULL", "orig": "Rations (21 days)"},
                {"idx": 3, "grup": "INFO", "champ": "NAM1", "orig": "You cannot enter"},
            ],
            [approved_sword_rule, approved_days_rule, unapproved_rule, forbidden_book_rule],
        )
        self.assertEqual(res["translations"], {
            0: "Железный меч огня",
            1: "Стальной меч огня",
            2: "Припасы (21 день)",
        })
        self.assertEqual(len(res["hits"]), 3)
        self.assertEqual(len(res["rejected_rules"]), 2)

        # Two conflicting approved rules matching the same item -> sent to conflicts, NOT applied!
        alt_rule = {
            **approved_sword_rule,
            "id": "weap_of_fire_alt",
            "ru_template": "{base} пламени",
            "positive_tests": [{"input": "Iron Sword of Fire", "expected": "Железный меч пламени"}],
        }
        conf_res = apply_approved_templates(
            [{"idx": 0, "grup": "WEAP", "champ": "FULL", "orig": "Iron Sword of Fire"}],
            [approved_sword_rule, alt_rule],
        )
        self.assertEqual(conf_res["translations"], {})
        self.assertEqual(len(conf_res["conflicts"]), 1)
        self.assertEqual(set(conf_res["conflicts"][0]["matched_rules"]), {"weap_of_fire_v1", "weap_of_fire_alt"})


if __name__ == "__main__":
    unittest.main()
