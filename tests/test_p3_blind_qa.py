from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402
from tests.test_local_engine import make_xml, run_cli  # noqa: E402
from translator.blind_qa import build_blind_qa_sample, score_blind_qa  # noqa: E402


class P3BlindQaTests(unittest.TestCase):
    def test_blind_sample_includes_stratified_templates_disputed_and_auto_and_scores_thresholds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            records_a = [
                {"grup": "ARMO", "champ": "FULL", "edid": "A1", "orig": "Iron Sword of Fire", "trad": "Меч огня A", "status": "50"},
                {"grup": "ARMO", "champ": "FULL", "edid": "A2", "orig": "Vanilla Helm", "trad": "Шлем A", "status": "50"},
                {"grup": "INFO", "champ": "NAM1", "edid": "I1", "orig": "Do not enter.", "trad": "Не входи.", "status": "50"},
                {"grup": "BOOK", "champ": "DESC", "edid": "B1", "orig": "Book text.", "trad": "Текст книги A.", "status": "50"},
            ]
            records_b = [
                {"grup": "ARMO", "champ": "FULL", "edid": "A1", "orig": "Iron Sword of Fire", "trad": "Железный меч огня", "status": "50"},
                {"grup": "ARMO", "champ": "FULL", "edid": "A2", "orig": "Vanilla Helm", "trad": "Шлем B", "status": "50"},
                {"grup": "INFO", "champ": "NAM1", "edid": "I1", "orig": "Do not enter.", "trad": "Не заходи.", "status": "50"},
                {"grup": "BOOK", "champ": "DESC", "edid": "B1", "orig": "Book text.", "trad": "Текст книги B.", "status": "50"},
            ]
            xml_a = root / "a.xml"
            xml_b = root / "b.xml"
            xml_a.write_bytes(make_xml(records_a))
            xml_b.write_bytes(make_xml(records_b))

            work_b = root / "work_b"
            (work_b / "out").mkdir(parents=True)
            (work_b / "reports").mkdir(parents=True)
            (work_b / "out" / "_template_auto.json").write_text(json.dumps({"0": "Железный меч огня"}, ensure_ascii=False), encoding="utf-8")
            (work_b / "out" / "_bdd_auto.json").write_text(json.dumps({"1": "Шлем B"}, ensure_ascii=False), encoding="utf-8")
            (work_b / "reports" / "review.jsonl").write_text(json.dumps({"idx": 2, "status": "review"}) + "\n", encoding="utf-8")

            out_dir = root / "blind"
            res = build_blind_qa_sample(
                eet_tool, xml_a=xml_a, xml_b=xml_b, work_b=work_b, out_dir=out_dir, seed=7, min_per_type=50
            )
            self.assertEqual(res["total_items"], 4)
            self.assertEqual(res["template_hits_included"], 1)
            self.assertEqual(res["disputed_included"], 1)
            self.assertEqual(res["auto_sample_included"], 1)
            self.assertTrue((out_dir / "blind_sample.md").is_file())

            # Annotate all items as clean ties -> passes section 9 thresholds
            sample_path = out_dir / "blind_sample.jsonl"
            key_path = out_dir / "blind_key.json"
            rows = [json.loads(line) for line in sample_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            for r in rows:
                r["winner"] = "tie"
            sample_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

            scored_ok = score_blind_qa(sample_jsonl=sample_path, key_json=key_path, review_time_a_min=10.0, review_time_b_min=10.5)
            self.assertTrue(scored_ok["passed_threshold"])
            self.assertEqual(scored_ok["wins"]["tie"], 4)

            # Mark 1 critical error on whichever option corresponds to B -> fails threshold (CLI exit code 3)
            key_map = json.loads(key_path.read_text(encoding="utf-8"))["mapping"]
            first_sid = rows[0]["sample_id"]
            if key_map[first_sid]["option_1"] == "B":
                rows[0]["option_1_critical"] = True
            else:
                rows[0]["option_2_critical"] = True
            sample_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

            cli_fail = run_cli("blind-score", "--sample", str(sample_path), "--key", str(key_path))
            self.assertEqual(cli_fail.returncode, 3, cli_fail.stderr)
            payload = json.loads(cli_fail.stdout)
            self.assertFalse(payload["passed_threshold"])
            self.assertEqual(payload["critical_errors"]["B"], 1)


if __name__ == "__main__":
    unittest.main()
