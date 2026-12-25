from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402
from translator.reuse import (  # noqa: E402
    find_fuzzy_tm_hint,
    lookup_trusted_tm_exact,
    migrate_tm_provenance,
    record_tm_entry,
)


class P3TmProvenanceAndFuzzyTests(unittest.TestCase):
    # P3.1 + T32: Repeatable migration, draft STATUS=50 never auto-trusted, conflicts diagnosed, _tm_unsafe preserved
    def test_p31_t32_tm_provenance_migration_trust_and_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "tm.sqlite"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE tm (grup TEXT, champ TEXT, orig_norm TEXT, trad TEXT, PRIMARY KEY (grup, champ, orig_norm))")
            conn.execute("INSERT INTO tm VALUES ('ARMO', 'FULL', 'Legacy Helm', 'Шлем старый')")
            conn.commit()
            conn.close()

            # Repeatable migration on existing DB
            m1 = migrate_tm_provenance(db, mark_legacy_trusted=False)
            m2 = migrate_tm_provenance(db, mark_legacy_trusted=False)
            self.assertEqual(m1["migrated"], 1)
            self.assertEqual(m2["migrated"], 0)
            # Legacy unverified row is NOT returned as trusted auto-match
            self.assertEqual(
                lookup_trusted_tm_exact(db, grup="ARMO", champ="FULL", orig_norm="Legacy Helm")["status"],
                "miss",
            )

            # Draft STATUS=50 is NEVER auto-trusted even if verified=True
            record_tm_entry(db, grup="ARMO", champ="FULL", orig_norm="Draft Shield", trad="Черновой щит", source="run1", status=50, verified=True)
            self.assertEqual(
                lookup_trusted_tm_exact(db, grup="ARMO", champ="FULL", orig_norm="Draft Shield")["status"],
                "miss",
            )

            # Verified STATUS=99 unique hit -> applied
            record_tm_entry(db, grup="ARMO", champ="FULL", orig_norm="Trusted Shield", trad="Проверенный щит", source="modA", status=99, verified=True)
            hit = lookup_trusted_tm_exact(db, grup="ARMO", champ="FULL", orig_norm="Trusted Shield")
            self.assertEqual(hit["status"], "hit")
            self.assertEqual(hit["translation"], "Проверенный щит")

            # Conflicting trusted translations from two sources -> conflict (never picks SQLite first row!)
            record_tm_entry(db, grup="ARMO", champ="FULL", orig_norm="Trusted Shield", trad="Надежный щит", source="modB", status=99, verified=True)
            conf = lookup_trusted_tm_exact(db, grup="ARMO", champ="FULL", orig_norm="Trusted Shield")
            self.assertEqual(conf["status"], "conflict")
            self.assertIsNone(conf["translation"])
            self.assertEqual({c["trad"] for c in conf["candidates"]}, {"Проверенный щит", "Надежный щит"})

            # Gendered INFO.NAM1 blocked by _tm_unsafe
            record_tm_entry(db, grup="INFO", champ="NAM1", orig_norm="Welcome back.", trad="Ты пришел вовремя.", source="modA", status=99, verified=True)
            unsafe = lookup_trusted_tm_exact(db, grup="INFO", champ="NAM1", orig_norm="Welcome back.", tm_unsafe_fn=eet_tool._tm_unsafe)
            self.assertEqual(unsafe["status"], "unsafe")
            self.assertIsNone(unsafe["translation"])

    # P3.2 + T32: Fuzzy TM hints respect 0.90 threshold, block negation/number flips, never auto-apply
    def test_p32_t32_fuzzy_tm_hints_and_negation_number_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "tm.sqlite"
            record_tm_entry(db, grup="QUST", champ="CNAM", orig_norm="Find the ancient silver key in the ruin.", trad="Найдите древний серебряный ключ в руинах.", source="modA", status=99, verified=True)
            record_tm_entry(db, grup="INFO", champ="NAM1", orig_norm="You can enter the inner sanctum now.", trad="Теперь можешь войти во внутреннее святилище.", source="modA", status=99, verified=True)
            record_tm_entry(db, grup="MISC", champ="FULL", orig_norm="Gold received: 100", trad="Получено золота: 100", source="modA", status=99, verified=True)

            # High similarity (>=0.90) with same polarity -> returns hint with auto_apply_allowed=False
            hint = find_fuzzy_tm_hint(db, grup="QUST", champ="CNAM", original="Find the ancient silver key in the ruins.")
            self.assertIsNotNone(hint)
            self.assertGreaterEqual(hint["similarity"], 0.90)
            self.assertFalse(hint["auto_apply_allowed"])

            # Negation flip ("can" -> "cannot") -> BLOCKED even with high string similarity!
            neg_hint = find_fuzzy_tm_hint(db, grup="INFO", champ="NAM1", original="You cannot enter the inner sanctum now.")
            self.assertIsNone(neg_hint)

            # Number change (100 -> 250) -> BLOCKED!
            num_hint = find_fuzzy_tm_hint(db, grup="MISC", champ="FULL", original="Gold received: 250")
            self.assertIsNone(num_hint)


if __name__ == "__main__":
    unittest.main()
