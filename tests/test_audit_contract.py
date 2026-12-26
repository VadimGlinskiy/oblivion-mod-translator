from __future__ import annotations

import contextlib
import hashlib
import io
import json
import argparse
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402


class AuditReportContractTests(unittest.TestCase):
    def test_isolated_lookup_prepare_audit_apply_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tool = Path(__file__).resolve().parents[1] / "eet_tool.py"
            bdd_xml = root / "bdd.xml"
            bdd_xml.write_text(
                '''<DocumentElement><BDD><GRUP>NPC_</GRUP><CHAMP>FULL</CHAMP><EDID>TestNPC</EDID>
<ORIGINAL>Test Item</ORIGINAL><TRADUIT>Проверка</TRADUIT></BDD></DocumentElement>''',
                encoding="utf-8",
            )
            db = root / "bdd.sqlite"

            def invoke(*args):
                return subprocess.run(
                    [sys.executable, str(tool), *map(str, args)],
                    cwd=root,
                    capture_output=True,
                    check=False,
                )

            indexed = invoke("index-bdd", "--bdd", bdd_xml, "--db", db)
            self.assertEqual(indexed.returncode, 0, indexed.stderr.decode(errors="replace"))
            lookup = invoke("lookup", "Test Item", "--db", db)
            self.assertEqual(lookup.returncode, 0, lookup.stderr.decode(errors="replace"))
            self.assertIn(b"Test Item", lookup.stdout)

            mod_path = root / "mod.xml"
            original = b'''<?xml version="1.0" encoding="utf-8"?>\r\n<DocumentElement>\r\n  <ESP>\r\n    <GRUP>DIAL</GRUP>\r\n    <ID>0001</ID>\r\n    <EDID>Greeting</EDID>\r\n    <CHAMP>FULL</CHAMP>\r\n    <ORIGINAL>Hello.</ORIGINAL>\r\n    <TRADUIT></TRADUIT>\r\n    <INDEX>-1</INDEX>\r\n    <STATUS>0</STATUS>\r\n  </ESP>\r\n</DocumentElement>\r\n'''
            mod_path.write_bytes(original)
            work = root / "work"
            prepared = invoke("prepare", mod_path, "--work", work, "--db", db, "--tm", root / "missing-tm.sqlite")
            self.assertEqual(prepared.returncode, 0, prepared.stderr.decode(errors="replace"))
            (work / "out" / "dial_01.json").write_text(json.dumps({"0": "Привет."}, ensure_ascii=False), encoding="utf-8")
            report_path = work / "audit_report.json"

            audited = invoke("audit", mod_path, "--work", work, "--report", report_path)
            self.assertEqual(audited.returncode, 0, audited.stderr.decode(errors="replace"))
            self.assertEqual(json.loads(report_path.read_text(encoding="utf-8"))["summary"]["blocking_count"], 0)
            applied = invoke("apply", mod_path, "--work", work, "--in-place")
            self.assertEqual(applied.returncode, 0, applied.stderr.decode(errors="replace"))

            final_text = mod_path.read_text(encoding="utf-8-sig")
            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("<TRADUIT>Привет.</TRADUIT>", final_text)
            self.assertIn("<STATUS>50</STATUS>", final_text)
            self.assertEqual(manifest["applied_xml_sha256"], hashlib.sha256(mod_path.read_bytes()).hexdigest())

    def test_prepare_writes_versioned_source_hash_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mod_path = root / "mod.xml"
            xml_bytes = b'''<?xml version="1.0" encoding="utf-8"?>
<DocumentElement><ESP><GRUP>INFO</GRUP><ID>0001</ID><EDID>hello</EDID>
<CHAMP>NAM1</CHAMP><ORIGINAL>Hello.</ORIGINAL><TRADUIT></TRADUIT>
<INDEX>-1</INDEX><STATUS>50</STATUS></ESP></DocumentElement>
'''
            mod_path.write_bytes(xml_bytes)
            work = root / "work"
            args = argparse.Namespace(
                mod_xml=str(mod_path),
                work=str(work),
                db=str(root / "missing-bdd.sqlite"),
                tm=str(root / "missing-tm.sqlite"),
                chunk_words=8000,
            )

            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_prepare(args)

            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema_version"], 1)
            self.assertEqual(manifest["source_xml_sha256"], hashlib.sha256(xml_bytes).hexdigest())

    def test_apply_upgrades_legacy_manifest_and_records_applied_hash(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work = root / "work"
            (work / "out").mkdir(parents=True)
            backup = work / "orig_backup.xml"
            backup_bytes = b'''<?xml version="1.0" encoding="utf-8"?>
<DocumentElement>
  <ESP><GRUP>DIAL</GRUP><ID>0001</ID><EDID>Greeting</EDID><CHAMP>FULL</CHAMP>
    <ORIGINAL>Hello.</ORIGINAL><TRADUIT></TRADUIT><INDEX>-1</INDEX><STATUS>0</STATUS>
  </ESP>
</DocumentElement>
'''
            backup.write_bytes(backup_bytes)
            mod_path = root / "mod.xml"
            mod_path.write_bytes(backup_bytes.replace(b"<STATUS>0</STATUS>", b"<STATUS>52</STATUS>"))
            (work / "manifest.json").write_text(json.dumps({"mod_xml": str(mod_path)}), encoding="utf-8")
            (work / "out" / "dial.json").write_text(json.dumps({"0": "Привет."}, ensure_ascii=False), encoding="utf-8")

            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_apply(
                    argparse.Namespace(mod_xml=str(mod_path), work=str(work), status=50, force=False, in_place=True)
                )

            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema_version"], 1)
            self.assertEqual(manifest["source_xml_sha256"], hashlib.sha256(backup_bytes).hexdigest())
            self.assertEqual(manifest["applied_xml_sha256"], hashlib.sha256(mod_path.read_bytes()).hexdigest())

    def test_prepare_and_apply_keep_legacy_work_compatible(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work = root / "work"
            (work / "out").mkdir(parents=True)
            mod_path = root / "mod.xml"
            backup_bytes = b'''<?xml version="1.0" encoding="utf-8"?>
<DocumentElement>
  <ESP><GRUP>DIAL</GRUP><ID>0001</ID><EDID>Greeting</EDID><CHAMP>FULL</CHAMP>
    <ORIGINAL>Hello.</ORIGINAL><TRADUIT></TRADUIT><INDEX>-1</INDEX><STATUS>0</STATUS>
  </ESP>
</DocumentElement>
'''
            backup = work / "orig_backup.xml"
            backup.write_bytes(backup_bytes)
            mod_path.write_bytes(backup_bytes.replace(b"<STATUS>0</STATUS>", b"<STATUS>52</STATUS>"))
            (work / "manifest.json").write_text(json.dumps({"mod_xml": str(mod_path)}), encoding="utf-8")
            prepare_args = argparse.Namespace(
                mod_xml=str(mod_path),
                work=str(work),
                db=str(root / "missing-bdd.sqlite"),
                tm=str(root / "missing-tm.sqlite"),
                chunk_words=8000,
            )

            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_prepare(prepare_args)
            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(manifest["legacy_target_unverified"])
            (work / "out" / "dial_01.json").write_text(json.dumps({"0": "Привет."}, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_apply(
                    argparse.Namespace(mod_xml=str(mod_path), work=str(work), status=50, force=False, in_place=True)
                )

            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertNotIn("legacy_target_unverified", manifest)
            self.assertEqual(manifest["applied_xml_sha256"], hashlib.sha256(mod_path.read_bytes()).hexdigest())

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
