from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402


class AuditReportContractTests(unittest.TestCase):
    def test_output_loader_accepts_existing_index_to_text_work_files_and_dups(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            out = work / "out"
            out.mkdir()
            (out / "_bdd_auto.json").write_text(json.dumps({"0": "Имя"}), encoding="utf-8")
            (out / "status_fixes.json").write_text(json.dumps({"1": "Статус исправлен"}), encoding="utf-8")
            (work / "dups.json").write_text(json.dumps({"2": "1"}), encoding="utf-8")

            self.assertEqual(
                eet_tool._load_all_outputs(work),
                {0: "Имя", 1: "Статус исправлен", 2: "Статус исправлен"},
            )

    def test_output_loader_rejects_non_index_or_non_text_values(self) -> None:
        for invalid in ({"bad-index": "text"}, {"0": 3}, ["text"]):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                out = work / "out"
                out.mkdir()
                (out / "bad.json").write_text(json.dumps(invalid), encoding="utf-8")

                with self.assertRaises(SystemExit) as raised:
                    eet_tool._load_all_outputs(work)
                self.assertIn("translator output", str(raised.exception))

    def test_apply_rejects_status_99_before_touching_xml(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work = root / "work"
            work.mkdir()
            xml_path = root / "mod.xml"
            xml_bytes = b"<DocumentElement/>"
            xml_path.write_bytes(xml_bytes)

            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve().parents[1] / "eet_tool.py"),
                    "apply",
                    str(xml_path),
                    "--work",
                    str(work),
                    "--status",
                    "99",
                    "--force",
                ],
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"STATUS=99 is reserved", result.stderr)
            self.assertEqual(xml_path.read_bytes(), xml_bytes)

    def test_audit_cli_writes_report_and_returns_two_for_blocking_findings(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            (work / "out").mkdir()
            xml_path = work / "mod.xml"
            xml_path.write_text(
                '''<?xml version="1.0" encoding="utf-8"?>
<DocumentElement><ESP><GRUP>DIAL</GRUP><ID>0001</ID><EDID>Greeting</EDID>
<CHAMP>FULL</CHAMP><ORIGINAL>Hello.</ORIGINAL><TRADUIT></TRADUIT>
<INDEX>-1</INDEX><STATUS>0</STATUS></ESP></DocumentElement>
''',
                encoding="utf-8",
            )
            (work / "orig_backup.xml").write_bytes(xml_path.read_bytes())
            (work / "out" / "dial.json").write_text(json.dumps({"0": "Вы пришли !"}, ensure_ascii=False), encoding="utf-8")
            report_path = work / "audit_report.json"

            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve().parents[1] / "eet_tool.py"),
                    "audit",
                    str(xml_path),
                    "--work",
                    str(work),
                    "--report",
                    str(report_path),
                ],
                capture_output=True,
                check=False,
            )

            output = result.stdout.decode("utf-8", errors="replace") + result.stderr.decode("utf-8", errors="replace")
            self.assertEqual(result.returncode, 2, output)
            payload = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["summary"]["blocking_count"], 1)
            self.assertEqual(payload["summary"]["warning_count"], 1)

    def test_report_contains_full_blocking_and_warning_issues(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            (work / "out").mkdir()
            xml = '''<?xml version="1.0" encoding="utf-8"?>
<DocumentElement><ESP><GRUP>DIAL</GRUP><ID>0001</ID><EDID>Greeting</EDID>
<CHAMP>FULL</CHAMP><ORIGINAL>Hello.</ORIGINAL><TRADUIT></TRADUIT>
<INDEX>-1</INDEX><STATUS>0</STATUS></ESP></DocumentElement>
'''
            (work / "orig_backup.xml").write_text(xml, encoding="utf-8")
            (work / "out" / "dial.json").write_text(
                json.dumps({"0": "Вы пришли !"}, ensure_ascii=False), encoding="utf-8"
            )
            with contextlib.redirect_stdout(io.StringIO()):
                _, _, report = eet_tool.run_audit(work)

        schema = json.loads(
            (Path(__file__).resolve().parents[1] / "audit_report.schema.json").read_text(encoding="utf-8")
        )
        self.assertEqual(report["schema_version"], "1.0")
        self.assertEqual(report["producer"], "oblivion-mod-translator")
        self.assertEqual(report["summary"]["blocking_count"], 1)
        self.assertEqual(report["summary"]["warning_count"], 1)
        self.assertEqual(
            {issue["rule_id"] for issue in report["issues"]},
            {"space_before_punctuation", "dialogue_vy"},
        )
        self.assertTrue(
            all(
                set(schema["properties"]["issues"]["items"]["required"]) <= set(issue)
                for issue in report["issues"]
            )
        )
        self.assertEqual(len(report["source_xml_sha256"]), 64)
        self.assertEqual(len(report["outputs_sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
