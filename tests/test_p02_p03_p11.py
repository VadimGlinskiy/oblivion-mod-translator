from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "eet_tool.py"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def make_xml(records: list[dict[str, str]]) -> str:
    lines = ['<?xml version="1.0" standalone="yes"?>', "<DocumentElement>"]
    for i, rec in enumerate(records):
        lines.append("  <ESP>")
        lines.append(f"    <ID>{rec.get('id', f'010000{i:02X}')}</ID>")
        lines.append(f"    <GRUP>{rec['grup']}</GRUP>")
        lines.append(f"    <CHAMP>{rec['champ']}</CHAMP>")
        lines.append(f"    <EDID>{rec.get('edid', f'EDID{i}')}</EDID>")
        lines.append(f"    <ORIGINAL>{rec['orig']}</ORIGINAL>")
        lines.append(f"    <TRADUIT>{rec.get('trad', '')}</TRADUIT>")
        lines.append(f"    <STATUS>{rec.get('status', '0')}</STATUS>")
        lines.append("  </ESP>")
    lines.extend(["</DocumentElement>", ""])
    return "\n".join(lines)


class P02ConflictSafeRecoveryTests(unittest.TestCase):
    def test_missing_out_recovered_and_manual_edit_preserved_with_conflict_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = root / "p02.xml"
            work = root / "work"
            out_xml = root / "p02_ru.xml"
            mod.write_text(
                make_xml([
                    {"grup": "WEAP", "champ": "FULL", "edid": "W1", "orig": "Frostblade of Zylor"},
                ]),
                encoding="utf-8-sig",
            )
            self.assertEqual(run_cli("prepare", str(mod), "--work", str(work)).returncode, 0)
            nt = json.loads(run_cli("next-task", "--work", str(work)).stdout)
            ans = root / "ans.json"
            ans.write_text(
                json.dumps({"task_id": nt["task_id"], "translations": {"1": "Клинок Зилора"}}, ensure_ascii=False),
                encoding="utf-8",
            )
            sub = json.loads(run_cli("submit-task", "--work", str(work), "--task-id", nt["task_id"], "--response", str(ans)).stdout)
            self.assertEqual(sub["status"], "closed")
            ent_out = work / "out" / "ent_01.json"
            self.assertTrue(ent_out.is_file())

            # 1) Simulate crash between DB commit and out/ publish: delete out/ent_01.json -> next-task recovers it!
            ent_out.unlink()
            nt_resume = json.loads(run_cli("next-task", "--work", str(work)).stdout)
            self.assertEqual(nt_resume["state"], "complete")
            self.assertTrue(ent_out.is_file())
            self.assertEqual(json.loads(ent_out.read_text(encoding="utf-8")), {"0": "Клинок Зилора"})

            # 2) Simulate manual edit to out/ent_01.json -> resubmit & apply must keep manual edit, save DB copy outside out/, and block!
            ent_out.write_text(json.dumps({"0": "Морозный клинок Зилора (ручная правка)"}, ensure_ascii=False), encoding="utf-8")
            sub_again = json.loads(run_cli("submit-task", "--work", str(work), "--task-id", nt["task_id"], "--response", str(ans)).stdout)
            self.assertEqual(sub_again["status"], "already_closed")
            self.assertIn("conflict", sub_again)
            # Manual edit in out/ MUST remain untouched!
            self.assertEqual(
                json.loads(ent_out.read_text(encoding="utf-8")),
                {"0": "Морозный клинок Зилора (ручная правка)"},
            )
            db_copy = Path(sub_again["conflict"]["db_copy"])
            self.assertTrue(db_copy.is_file())
            self.assertNotIn((work / "out").resolve(), db_copy.resolve().parents)
            self.assertEqual(json.loads(db_copy.read_text(encoding="utf-8")), {"0": "Клинок Зилора"})

            # Assembly must be stopped while conflict exists!
            ap = run_cli("apply", str(mod), "--work", str(work), "--output", str(out_xml))
            self.assertNotEqual(ap.returncode, 0)
            self.assertIn("output conflict", ap.stderr.lower() + ap.stdout.lower())
            self.assertFalse(out_xml.exists())


if __name__ == "__main__":
    unittest.main()
