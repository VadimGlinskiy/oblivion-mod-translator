from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "benchmarks" / "p0"


def canonical_sha256(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def add_esp(
    root: ET.Element,
    *,
    grup: str,
    champ: str,
    original: str,
    edid: str,
    record_id: str,
    status: str = "0",
    comment: str = "",
    translated: str = "",
) -> None:
    values = {
        "GRUP": grup,
        "ID": record_id,
        "EDID": edid,
        "CHAMP": champ,
        "ORIGINAL": original,
        "TRADUIT": translated,
        "PERSO": "",
        "INDEX": "-1",
        "STATUS": status,
        "IDSTEXTE": "-1",
        "COMMENTAIRE": comment,
        "ICON": "-1",
    }
    esp = ET.SubElement(root, "ESP")
    for tag, text in values.items():
        ET.SubElement(esp, tag).text = text


class LegacyPrepareRegressionTests(unittest.TestCase):
    def test_translation_plan_partitions_every_index_and_marks_context(self) -> None:
        xml_root = ET.Element("DocumentElement")
        add_esp(xml_root, grup="TES4", champ="HEDR", original="", edid="", record_id="0000")
        add_esp(xml_root, grup="INFO", champ="SCTX", original="SetStage Quest 10", edid="", record_id="I000")
        add_esp(xml_root, grup="DIAL", champ="FULL", original="Greeting", edid="Issue80", record_id="D080", status="80")
        add_esp(xml_root, grup="ARMO", champ="FULL", original="Iron Helmet", edid="Existing", record_id="A001", status="50", translated="Железный шлем")
        add_esp(xml_root, grup="NPC_", champ="FULL", original="Vanilla Name", edid="BddNpc", record_id="N001")
        add_esp(xml_root, grup="WEAP", champ="FULL", original="Memory Sword", edid="TmSword", record_id="W001")
        repeated_book = "A long passage that appears in two book records and is translated once."
        add_esp(xml_root, grup="BOOK", champ="DESC", original=repeated_book, edid="BookOne", record_id="B001")
        add_esp(xml_root, grup="BOOK", champ="DESC", original=repeated_book, edid="BookTwo", record_id="B002")
        add_esp(xml_root, grup="ZZZZ", champ="UNKN", original="Unsupported text", edid="Unknown", record_id="U001")
        add_esp(xml_root, grup="ARMO", champ="FULL", original="Steel Helmet", edid="ModelItem", record_id="A002")
        add_esp(xml_root, grup="DIAL", champ="FULL", original="Greeting header", edid="ContextHeader", record_id="D002", status="50", translated="Приветствие")
        repeated_info = "I found the missing ring beside the old stone bridge."
        add_esp(xml_root, grup="INFO", champ="NAM1", original=repeated_info, edid="FirstGuard", record_id="I001", comment="NPC : First Guard | Quest : Ring")
        add_esp(xml_root, grup="INFO", champ="NAM1", original=repeated_info, edid="FirstGuardAgain", record_id="I002", comment="NPC : First Guard | Quest : Ring")
        add_esp(xml_root, grup="INFO", champ="NAM1", original=repeated_info, edid="SecondGuard", record_id="I003", comment="NPC : Second Guard | Quest : Ring")
        add_esp(xml_root, grup="INFO", champ="SCTX", original="SetStage RingQuest 20", edid="", record_id="I004")
        add_esp(xml_root, grup="DIAL", champ="FULL", original="", edid="HELLO", record_id="D003")
        add_esp(xml_root, grup="NPC_", champ="FULL", original="Already translated", edid="ExistingText", record_id="N002", translated="Уже переведено")
        add_esp(xml_root, grup="INFO", champ="NAM1", original="", edid="NeedsReview", record_id="I005", status="98")
        esps = xml_root.findall("ESP")

        plan = eet_tool.build_translation_plan(
            esps,
            {("NPC_", "FULL", "BddNpc", "Vanilla Name"): "Имя из BDD"},
            {},
            {("WEAP", "FULL", "Memory Sword"): "Меч из TM"},
        )

        expected_categories = {
            "excluded_technical": [0, 1, 14],
            "status_review": [2, 17],
            "already_translated": [3, 10, 15, 16],
            "bdd": [4],
            "tm": [5],
            "duplicate": [7, 12],
            "template": [],
            "model": [6, 9, 11, 13],
            "unsupported": [8],
        }
        self.assertEqual(plan["indices_by_category"], expected_categories)
        self.assertEqual(sum(plan["category_counts"].values()), len(esps))
        self.assertEqual(plan["bdd_auto"], {4: "Имя из BDD"})
        self.assertEqual(plan["tm_auto"], {5: "Меч из TM"})
        self.assertEqual(plan["duplicate_map"], {7: 6, 12: 11})
        self.assertEqual(plan["context_indices"], [10, 11, 12, 13, 14])
        self.assertEqual(
            [idx for idx, is_context in plan["context_by_idx"].items() if is_context],
            [10, 11, 12, 13, 14],
        )
        self.assertEqual(
            plan["uncovered_fields"],
            [{"idx": 8, "grup": "ZZZZ", "champ": "UNKN", "reason": "unsupported field ZZZZ.UNKN"}],
        )

    def test_apply_blocks_uncovered_planned_field_even_with_force(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mod_path = root / "mod.xml"
            xml_root = ET.Element("DocumentElement")
            add_esp(xml_root, grup="ZZZZ", champ="UNKN", original="Unknown field text", edid="Unknown", record_id="U001")
            ET.indent(xml_root, space="  ")
            mod_path.write_bytes(ET.tostring(xml_root, encoding="utf-8", xml_declaration=True))
            original = mod_path.read_bytes()
            work = root / "work"
            prepare_output = io.StringIO()
            with contextlib.redirect_stdout(prepare_output):
                eet_tool.cmd_prepare(
                    argparse.Namespace(
                        mod_xml=str(mod_path),
                        work=str(work),
                        db=str(root / "missing-bdd.sqlite"),
                        tm=str(root / "missing-tm.sqlite"),
                        chunk_words=8000,
                    )
                )
            self.assertIn("ZZZZ.UNKN", prepare_output.getvalue())

            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    eet_tool.cmd_apply(
                        argparse.Namespace(mod_xml=str(mod_path), work=str(work), status=50, force=True, in_place=True)
                    )
            self.assertIn("uncovered translation index", str(raised.exception))
            self.assertEqual(mod_path.read_bytes(), original)

            (work / "out" / "manual.json").write_text(
                json.dumps({"0": "Проверенный перевод"}, ensure_ascii=False),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_apply(
                    argparse.Namespace(mod_xml=str(mod_path), work=str(work), status=50, force=False, in_place=True)
                )
            self.assertIn("<TRADUIT>Проверенный перевод</TRADUIT>".encode("utf-8"), mod_path.read_bytes())

    def test_prepare_uses_stable_quest_tie_breaking_across_hash_seeds(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mod_path = root / "mod.xml"
            xml_root = ET.Element("DocumentElement")
            add_esp(xml_root, grup="DIAL", champ="FULL", original="Greeting", edid="Greeting", record_id="D001")
            add_esp(
                xml_root,
                grup="INFO",
                champ="NAM1",
                original="This line belongs to the first quest.",
                edid="FirstQuestLine",
                record_id="I001",
                comment="NPC : Guard | Quest : Quest Zeta",
            )
            add_esp(
                xml_root,
                grup="INFO",
                champ="NAM1",
                original="This line belongs to the second quest.",
                edid="SecondQuestLine",
                record_id="I002",
                comment="NPC : Guard | Quest : Quest Alpha",
            )
            mod_path.write_bytes(ET.tostring(xml_root, encoding="utf-8", xml_declaration=True))
            tool = ROOT / "eet_tool.py"
            outputs = []

            for seed in range(1, 9):
                work = root / f"work-{seed}"
                env = os.environ.copy()
                env["PYTHONHASHSEED"] = str(seed)
                result = subprocess.run(
                    [
                        sys.executable,
                        str(tool),
                        "prepare",
                        str(mod_path),
                        "--work",
                        str(work),
                        "--db",
                        str(root / "missing-bdd.sqlite"),
                        "--tm",
                        str(root / "missing-tm.sqlite"),
                    ],
                    env=env,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
                outputs.append((work / "chunks" / "dial_01.txt").read_text(encoding="utf-8"))

            self.assertEqual(len(set(outputs)), 1)
            self.assertIn("## QUEST: Quest Alpha", outputs[0])

    def test_index_bdd_lookup_and_prepare_keep_exact_match_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bdd_path = root / "bdd.xml"
            bdd_path.write_text(
                """<DocumentElement><BDD><GRUP>NPC_</GRUP><CHAMP>FULL</CHAMP><EDID>TestNPC</EDID>
<ORIGINAL>Test Item</ORIGINAL><TRADUIT>Проверка</TRADUIT></BDD></DocumentElement>""",
                encoding="utf-8",
            )
            db_path = root / "bdd.sqlite"
            tool = ROOT / "eet_tool.py"
            indexed = subprocess.run(
                [sys.executable, str(tool), "index-bdd", "--bdd", str(bdd_path), "--db", str(db_path)],
                capture_output=True,
                check=False,
            )
            self.assertEqual(indexed.returncode, 0, indexed.stderr.decode(errors="replace"))

            lookup = subprocess.run(
                [sys.executable, str(tool), "lookup", "Test Item", "--db", str(db_path)],
                capture_output=True,
                check=False,
            )
            self.assertEqual(lookup.returncode, 0, lookup.stderr.decode(errors="replace"))
            self.assertIn("Test Item -> Проверка".encode("utf-8"), lookup.stdout)

            mod_path = root / "mod.xml"
            xml_root = ET.Element("DocumentElement")
            add_esp(
                xml_root,
                grup="NPC_",
                champ="FULL",
                original="Test Item",
                edid="TestNPC",
                record_id="0001",
            )
            mod_path.write_bytes(ET.tostring(xml_root, encoding="utf-8", xml_declaration=True))
            work = root / "work"
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_prepare(
                    argparse.Namespace(
                        mod_xml=str(mod_path),
                        work=str(work),
                        db=str(db_path),
                        tm=str(root / "missing-tm.sqlite"),
                        chunk_words=8000,
                    )
                )

            self.assertEqual(
                json.loads((work / "out" / "_bdd_auto.json").read_text(encoding="utf-8")),
                {"0": "Проверка"},
            )
            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["bdd_auto"], 1)
            self.assertEqual(manifest["chunks"], {})

    def test_prepare_deduplicates_book_text_and_same_speaker_info_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mod_path = root / "mod.xml"
            xml_root = ET.Element("DocumentElement")
            add_esp(xml_root, grup="BOOK", champ="FULL", original="A Book", edid="BookTitle", record_id="B001")
            repeated_book = "A long passage that should be translated once and reused exactly."
            add_esp(xml_root, grup="BOOK", champ="DESC", original=repeated_book, edid="BookOne", record_id="B001")
            add_esp(xml_root, grup="BOOK", champ="DESC", original=repeated_book, edid="BookTwo", record_id="B002")
            add_esp(xml_root, grup="DIAL", champ="FULL", original="Greeting", edid="Greeting", record_id="D001")
            repeated_line = "I found the missing ring near the old stone bridge."
            add_esp(
                xml_root,
                grup="INFO",
                champ="NAM1",
                original=repeated_line,
                edid="GuardLineOne",
                record_id="I001",
                comment="NPC : First Guard | Sex : Male | Quest : Ring",
            )
            add_esp(
                xml_root,
                grup="INFO",
                champ="NAM1",
                original=repeated_line,
                edid="GuardLineTwo",
                record_id="I002",
                comment="NPC : First Guard | Sex : Male | Quest : Ring",
            )
            add_esp(
                xml_root,
                grup="INFO",
                champ="NAM1",
                original=repeated_line,
                edid="GuardLineThree",
                record_id="I003",
                comment="NPC : Second Guard | Sex : Male | Quest : Ring",
            )
            mod_path.write_bytes(ET.tostring(xml_root, encoding="utf-8", xml_declaration=True))
            work = root / "work"

            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_prepare(
                    argparse.Namespace(
                        mod_xml=str(mod_path),
                        work=str(work),
                        db=str(root / "missing-bdd.sqlite"),
                        tm=str(root / "missing-tm.sqlite"),
                        chunk_words=8000,
                    )
                )

            duplicates = json.loads((work / "dups.json").read_text(encoding="utf-8"))
            self.assertEqual(duplicates, {"2": "1", "5": "4"})
            dialogue_keys = json.loads((work / "chunks" / "dial_01.keys.json").read_text(encoding="utf-8"))
            self.assertEqual(dialogue_keys, [3, 4, 6])

    def test_apply_build_is_byte_exact_for_allowed_translation_and_status_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mod_path = root / "mod.xml"
            work = root / "work"
            out = work / "out"
            out.mkdir(parents=True)
            original = (
                b"\xef\xbb\xbf<?xml version=\"1.0\" encoding=\"utf-8\"?>\r\n"
                b"<DocumentElement>\r\n"
                b"  <ESP>\r\n"
                b"    <GRUP>DIAL</GRUP>\r\n"
                b"    <ID>0001</ID>\r\n"
                b"    <EDID>Greeting</EDID>\r\n"
                b"    <CHAMP>FULL</CHAMP>\r\n"
                b"    <ORIGINAL>Hello.</ORIGINAL>\r\n"
                b"    <TRADUIT></TRADUIT>\r\n"
                b"    <PERSO>guard</PERSO>\r\n"
                b"    <INDEX>-1</INDEX>\r\n"
                b"    <STATUS>0</STATUS>\r\n"
                b"    <IDSTEXTE>-1</IDSTEXTE>\r\n"
                b"    <COMMENTAIRE>Sex : Male</COMMENTAIRE>\r\n"
                b"    <ICON>-1</ICON>\r\n"
                b"  </ESP>\r\n"
                b"  <ESP>\r\n"
                b"    <GRUP>TES4</GRUP>\r\n"
                b"    <ID>0000</ID>\r\n"
                b"    <EDID>Master</EDID>\r\n"
                b"    <CHAMP>HEDR</CHAMP>\r\n"
                b"    <ORIGINAL>Untouched</ORIGINAL>\r\n"
                b"    <TRADUIT></TRADUIT>\r\n"
                b"    <INDEX>-1</INDEX>\r\n"
                b"    <STATUS>-1</STATUS>\r\n"
                b"  </ESP>\r\n"
                b"</DocumentElement>\r\n"
            )
            mod_path.write_bytes(original)
            (work / "orig_backup.xml").write_bytes(original)
            (work / "manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "mod_xml": str(mod_path),
                        "source_xml_sha256": hashlib.sha256(original).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )
            (out / "dial_01.json").write_text(
                json.dumps({"0": "Привет."}, ensure_ascii=False),
                encoding="utf-8",
            )

            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_apply(
                    argparse.Namespace(mod_xml=str(mod_path), work=str(work), status=50, force=False, in_place=True)
                )

            expected = original.replace(
                b"<TRADUIT></TRADUIT>", "<TRADUIT>Привет.</TRADUIT>".encode("utf-8"), 1
            ).replace(b"<STATUS>0</STATUS>", b"<STATUS>50</STATUS>", 1)
            result = mod_path.read_bytes()
            self.assertEqual(result, expected)
            self.assertTrue(result.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\n", result.replace(b"\r\n", b""))
            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["applied_xml_sha256"], hashlib.sha256(result).hexdigest())


if __name__ == "__main__":
    unittest.main()
