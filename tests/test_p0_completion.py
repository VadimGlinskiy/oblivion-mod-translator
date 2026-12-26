from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402


def add_esp(root, grup, champ, original, *, edid="", status="0", translated="", record_id=""):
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
        "COMMENTAIRE": "",
        "ICON": "-1",
    }
    esp = ET.SubElement(root, "ESP")
    for tag, text in values.items():
        ET.SubElement(esp, tag).text = text


def write_mod(path: Path, records: list[dict]) -> None:
    root = ET.Element("DocumentElement")
    for index, record in enumerate(records):
        add_esp(root, **record, record_id=f"R{index:04d}")
    ET.indent(root, space="  ")
    path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))


def prepare(work_root: Path, records: list[dict], *, tm_path: Path | None = None):
    mod_path = work_root / "mod.xml"
    write_mod(mod_path, records)
    work = work_root / "work"
    with contextlib.redirect_stdout(io.StringIO()):
        eet_tool.cmd_prepare(
            argparse.Namespace(
                mod_xml=str(mod_path),
                work=str(work),
                db=str(work_root / "missing-bdd.sqlite"),
                tm=str(tm_path or work_root / "missing-tm.sqlite"),
                chunk_words=8000,
            )
        )
    return mod_path, work


def make_registry_work(root: Path, registered: dict, duplicates: dict | None = None):
    work = root / "work"
    out = work / "out"
    out.mkdir(parents=True)
    mod_path = root / "mod.xml"
    write_mod(
        mod_path,
        [
            {"grup": "ARMO", "champ": "FULL", "original": "First item", "edid": "First"},
            {"grup": "ARMO", "champ": "FULL", "original": "Second item", "edid": "Second"},
        ],
    )
    backup = work / "orig_backup.xml"
    backup.write_bytes(mod_path.read_bytes())
    registry = {
        "schema_version": 1,
        "project": {
            "mod_xml": str(mod_path.resolve()),
            "source_xml_sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
            "total_esps": 2,
        },
        "outputs": {},
    }
    for relative, (expected, content) in registered.items():
        registry["outputs"][relative] = {
            "kind": "chunk",
            "expected_indices": expected,
            "required": True,
            "allow_partial": True,
        }
        target = work / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    registry_path = work / "output_registry.json"
    registry_path.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "mod_xml": str(mod_path.resolve()),
        "source_xml_sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
        "total_esps": 2,
        "output_registry": {
            "path": registry_path.name,
            "sha256": hashlib.sha256(registry_path.read_bytes()).hexdigest(),
        },
    }
    (work / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if duplicates is not None:
        (work / "dups.json").write_text(json.dumps(duplicates), encoding="utf-8")
    return mod_path, work


class P0CompletionTests(unittest.TestCase):
    def test_chunk_done_requires_exact_keys_and_clean_validation(self) -> None:
        records = [
            {"grup": "ARMO", "champ": "FULL", "original": f"Iron item {index}", "edid": f"Item{index}"}
            for index in range(10)
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, work = prepare(root, records)
            progress = eet_tool._chunk_completion(work, "ent_01")
            self.assertEqual((progress["status"], progress["missing"]), ("TODO", 10))

            output = work / "out" / "ent_01.json"
            output.write_text(json.dumps({"0": "Железный предмет"}, ensure_ascii=False), encoding="utf-8")
            progress = eet_tool._chunk_completion(work, "ent_01")
            self.assertEqual((progress["status"], progress["missing"]), ("PARTIAL", 9))
            self.assertEqual(progress["remaining_indices"], list(range(1, 10)))

            output.write_text("{broken", encoding="utf-8")
            self.assertEqual(eet_tool._chunk_completion(work, "ent_01")["status"], "INVALID")

            output.write_text(json.dumps({"0": "Железный предмет", "99": "Лишнее"}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(eet_tool._chunk_completion(work, "ent_01")["status"], "INVALID")

            values = {str(index): f"Предмет {index}" for index in range(10)}
            output.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(eet_tool._chunk_completion(work, "ent_01")["status"], "DONE")
            values["4"] = "Предмет !"
            output.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(eet_tool._chunk_completion(work, "ent_01")["status"], "INVALID")

            backup = work / "orig_backup.xml"
            backup.write_bytes(backup.read_bytes() + b"\n")
            progress = eet_tool._chunk_completion(work, "ent_01")
            self.assertEqual(progress["status"], "INVALID")
            self.assertIn("source fingerprint", progress["reason"])

    def test_registry_rejects_conflicting_files_before_apply(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mod_path, work = make_registry_work(
                root,
                {
                    "out/first.json": ([0], {"0": "Стальной шлем"}),
                    "out/second.json": ([0], {"0": "Железный шлем"}),
                },
            )
            original = mod_path.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    eet_tool.cmd_apply(
                        argparse.Namespace(mod_xml=str(mod_path), work=str(work), status=50, force=True, in_place=True)
                    )
            self.assertIn("conflicting translations for index 0", str(raised.exception))
            self.assertIn("first.json", str(raised.exception))
            self.assertIn("second.json", str(raised.exception))
            self.assertEqual(mod_path.read_bytes(), original)

    def test_duplicate_cycles_and_unregistered_outputs_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, work = make_registry_work(root, {}, {"0": "1", "1": "0"})
            with self.assertRaises(SystemExit) as raised:
                eet_tool._load_all_outputs(work)
            self.assertIn("duplicate cycle", str(raised.exception))

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, work = make_registry_work(root, {})
            (work / "out" / "not-registered.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(SystemExit) as raised:
                eet_tool._load_all_outputs(work)
            self.assertIn("unregistered translator output", str(raised.exception))

    def test_tm_terms_reach_selected_glossary_and_conflicts_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tm_path = root / "tm.sqlite"
            connection = sqlite3.connect(tm_path)
            connection.execute(
                "CREATE TABLE tm (grup TEXT, champ TEXT, orig_norm TEXT, trad TEXT, PRIMARY KEY (grup, champ, orig_norm))"
            )
            connection.execute(
                "INSERT INTO tm VALUES (?, ?, ?, ?)",
                ("ARMO", "FULL", eet_tool.norm_text("Iron Sword"), "Стальной меч"),
            )
            connection.commit()
            connection.close()
            _, work = prepare(
                root,
                [
                    {"grup": "ARMO", "champ": "FULL", "original": "Iron Sword", "edid": "Sword"},
                    {"grup": "ARMO", "champ": "FULL", "original": "Iron Sword Handle", "edid": "SwordHandle"},
                ],
                tm_path=tm_path,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_build_glossary(argparse.Namespace(work=str(work)))
                eet_tool.cmd_slice_glossary(
                    argparse.Namespace(work=str(work), chunk="ent_01", db=str(root / "missing-bdd.sqlite"))
                )
            glossary = json.loads((work / "glossary.json").read_text(encoding="utf-8"))
            term = glossary[eet_tool.norm_text("Iron Sword").casefold()]
            self.assertEqual(term["ru"], "Стальной меч")
            self.assertIn("tm", term["sources"])
            self.assertIn("Стальной меч", (work / "chunks" / "ent_01_glossary.md").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tm_path = root / "tm.sqlite"
            connection = sqlite3.connect(tm_path)
            connection.execute(
                "CREATE TABLE tm (grup TEXT, champ TEXT, orig_norm TEXT, trad TEXT, PRIMARY KEY (grup, champ, orig_norm))"
            )
            connection.execute(
                "INSERT INTO tm VALUES (?, ?, ?, ?)",
                ("ARMO", "FULL", eet_tool.norm_text("Iron Sword"), "Стальной меч"),
            )
            connection.commit()
            connection.close()
            _, work = prepare(
                root,
                [
                    {
                        "grup": "ARMO", "champ": "FULL", "original": "Iron Sword", "edid": "OldSword",
                        "status": "50", "translated": "Старый меч",
                    },
                    {"grup": "ARMO", "champ": "FULL", "original": "Iron Sword", "edid": "NewSword"},
                ],
                tm_path=tm_path,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_build_glossary(argparse.Namespace(work=str(work)))
            key = eet_tool.norm_text("Iron Sword").casefold()
            glossary = json.loads((work / "glossary.json").read_text(encoding="utf-8"))
            conflicts = json.loads((work / "glossary_conflicts.json").read_text(encoding="utf-8"))
            self.assertNotIn(key, glossary)
            conflict = next(row for row in conflicts if row["normalized"] == key)
            self.assertEqual(conflict["kind"], "translation_conflict")
            self.assertEqual({row["ru"] for row in conflict["variants"]}, {"Старый меч", "Стальной меч"})


if __name__ == "__main__":
    unittest.main()
