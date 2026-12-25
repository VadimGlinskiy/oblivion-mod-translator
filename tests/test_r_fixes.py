from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "eet_tool.py"


def make_xml(records: list[dict]) -> bytes:
    root = ET.Element("DocumentElement")
    for idx, rec in enumerate(records):
        esp = ET.SubElement(root, "ESP")
        fields = {
            "GRUP": rec["grup"],
            "ID": rec.get("id", f"R{idx:04d}"),
            "EDID": rec.get("edid", f"E{idx:04d}"),
            "CHAMP": rec["champ"],
            "ORIGINAL": rec.get("orig", ""),
            "TRADUIT": rec.get("trad", ""),
            "PERSO": "",
            "INDEX": "-1",
            "STATUS": rec.get("status", "0"),
            "IDSTEXTE": "-1",
            "COMMENTAIRE": rec.get("comm", ""),
            "ICON": "-1",
        }
        for k, v in fields.items():
            ET.SubElement(esp, k).text = v
    ET.indent(root, space="  ")
    return b"\xef\xbb\xbf" + ET.tostring(root, encoding="utf-8", xml_declaration=True).replace(b"\n", b"\r\n")


def run_cli(*args: str, optimize: bool = False) -> subprocess.CompletedProcess:
    cmd = [sys.executable]
    if optimize:
        cmd.append("-O")
    cmd.extend([str(TOOL), *args])
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)


class RFixesTests(unittest.TestCase):
    # T21 (R1): Two independent dialogue scenes, one split into 3 requests.
    def test_t21_scene_isolation_and_window_budget_packing(self) -> None:
        records = [
            # Scene 1: non-target header + 6 target lines that will split across 3 requests (max_rows=2)
            {"grup": "DIAL", "champ": "FULL", "edid": "SceneOne", "orig": "First scene topic header", "status": "50", "trad": "Первая тема"},
            {"grup": "INFO", "champ": "NAM1", "edid": "S1L1", "orig": "Line one of the first dialogue scene with enough words."},
            {"grup": "INFO", "champ": "NAM1", "edid": "S1L2", "orig": "Line two of the first dialogue scene with enough words."},
            {"grup": "INFO", "champ": "NAM1", "edid": "S1L3", "orig": "Line three of the first dialogue scene with enough words."},
            {"grup": "INFO", "champ": "NAM1", "edid": "S1L4", "orig": "Line four of the first dialogue scene with enough words."},
            {"grup": "INFO", "champ": "NAM1", "edid": "S1L5", "orig": "Line five of the first dialogue scene with enough words."},
            {"grup": "INFO", "champ": "NAM1", "edid": "S1L6", "orig": "Line six of the first dialogue scene with enough words."},
            # Scene 2: completely separate scene with its own non-target header and 1 target line
            {"grup": "DIAL", "champ": "FULL", "edid": "SceneTwo", "orig": "Second scene topic header that must never leak into scene one", "status": "50", "trad": "Вторая тема"},
            {"grup": "INFO", "champ": "NAM1", "edid": "S2L1", "orig": "Single line in the second scene."},
        ]
        esps = ET.fromstring(make_xml(records)).findall("ESP")
        plan = eet_tool.build_translation_plan(esps, {}, {}, {})
        scenes = eet_tool._extract_dialogue_scenes(esps, plan)
        self.assertEqual(len(scenes), 2)

        batches = eet_tool._pack_dialogue_scenes(
            scenes,
            capacity=1200,
            output_reserve=1600,
            max_rows=2,
            prompt_tokens=900,
            upper=False,
        )
        scene1_batches = [b for b in batches if b["scene_idx"] == 0]
        scene2_batches = [b for b in batches if b["scene_idx"] == 7]
        self.assertEqual(len(scene1_batches), 3)
        self.assertEqual(len(scene2_batches), 1)
        # Scene 2 indices must never appear in Scene 1 batches (neither target nor context)
        for b in scene1_batches:
            self.assertNotIn(7, b["context_indices"])
            self.assertNotIn(8, b["context_indices"])
            self.assertNotIn(8, b["target_indices"])
            self.assertLessEqual(b["input_tokens"] + b["output_reserve"] + 384, 4096)
            self.assertLessEqual(b["output_tokens"], b["output_reserve"])
        # Continuation batches of Scene 1 repeat only actual neighbors (<= 2) + header
        self.assertEqual(scene1_batches[0]["repeated_context_tokens"], 0)
        self.assertGreater(scene1_batches[1]["repeated_context_tokens"], 0)
        self.assertGreater(scene1_batches[2]["repeated_context_tokens"], 0)
        self.assertEqual(scene2_batches[0]["repeated_context_tokens"], 0)

        # Full estimate report sums match packed batches and respect context window
        cfg = eet_tool._estimate_config(None)
        cfg["max_rows"] = 2
        report = eet_tool._build_estimate_report(
            esps, {}, {}, {},
            source_path=Path("synthetic.xml"),
            source_sha256="0" * 64,
            config=cfg,
            bdd_source={"mode": "empty"},
            tm_source={"mode": "empty"},
        )
        self.assertEqual(report["algorithm_version"], eet_tool.ESTIMATE_ALGORITHM_VERSION)
        self.assertEqual(report["requests"]["by_type"]["dialogue"]["min"], 4)
        self.assertLessEqual(report["tokens"]["max_request_window_tokens"], report["tokens"]["context_tokens"])

    # T24 (R2): Missing bound registry does not fall back to legacy; duplicate JSON keys rejected;
    # partial map with an invalid record keeps valid records and excludes invalid ones.
    def test_t24_registry_loss_duplicate_keys_and_partial_invalid_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "mod.xml"
            mod_path.write_bytes(make_xml([
                {"grup": "ARMO", "champ": "FULL", "edid": "A1", "orig": "Iron Helm"},
                {"grup": "ARMO", "champ": "FULL", "edid": "A2", "orig": "Steel Helm"},
                {"grup": "ARMO", "champ": "FULL", "edid": "A3", "orig": "Silver Helm"},
            ]))
            work = root / "work"
            res = run_cli("prepare", str(mod_path), "--work", str(work), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
            self.assertEqual(res.returncode, 0, res.stderr)

            # 1) Duplicate key in JSON must be rejected before dict creation
            ent_out = work / "out" / "ent_01.json"
            ent_out.write_text('{"0": "Железный шлем", "0": "Стальной шлем"}', encoding="utf-8")
            status = eet_tool._chunk_completion(work, "ent_01")
            self.assertEqual(status["status"], "INVALID")
            self.assertIn("duplicate JSON key", status["reason"])

            # 2) Partial map with 1 valid + 1 invalid (forbidden glyph) -> PARTIAL, valid_count=1, invalid excluded
            ent_out.write_text(json.dumps({"0": "Железный шлем", "1": "Стальной шлем — плохо"}, ensure_ascii=False), encoding="utf-8")
            status = eet_tool._chunk_completion(work, "ent_01")
            self.assertEqual(status["status"], "PARTIAL")
            self.assertEqual(status["valid_count"], 1)
            self.assertEqual(status["invalid_indices"], [1])
            self.assertEqual(status["remaining_indices"], [1, 2])

            # 3) Missing bound output_registry.json must NOT fall back to legacy mode
            (work / "output_registry.json").unlink()
            with self.assertRaises(SystemExit) as raised:
                eet_tool._load_all_outputs(work)
            self.assertIn("bound output registry is missing", str(raised.exception))

    # T25 (R3): --output preflight before work creation, --force blocked with --output,
    # unique temp file preserves existing .tmp, python -O still enforces integrity, split hashes.
    def test_t25_safe_apply_output_no_force_unique_tmp_and_python_o(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "mod.xml"
            orig_bytes = make_xml([
                {"grup": "DIAL", "champ": "FULL", "edid": "Greet", "orig": "Hello."},
            ])
            mod_path.write_bytes(orig_bytes)
            existing_out = root / "existing.xml"
            existing_out.write_text("do not touch", encoding="utf-8")

            # 1) translate rejects existing --output BEFORE creating work dir
            work_new = root / "work_never_created"
            res = run_cli(
                "translate", str(mod_path), "--work", str(work_new),
                "--output", str(existing_out),
                "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
            )
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertFalse(work_new.exists())
            self.assertEqual(existing_out.read_text(encoding="utf-8"), "do not touch")

            # 2) Prepare and translate cleanly, then verify --force + --output is rejected (code 2)
            work = root / "work"
            self.assertEqual(
                run_cli("prepare", str(mod_path), "--work", str(work), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite")).returncode,
                0,
            )
            (work / "out" / "dial_01.json").write_text(json.dumps({"0": "Привет."}, ensure_ascii=False), encoding="utf-8")
            out_xml = root / "mod.ru.xml"
            # Place a bystander .tmp file that must NOT be overwritten or deleted
            bystander_tmp = root / "mod.ru.xml.tmp"
            bystander_tmp.write_text("keep bystander", encoding="utf-8")

            forced = run_cli("apply", str(mod_path), "--work", str(work), "--output", str(out_xml), "--force")
            self.assertEqual(forced.returncode, 2, forced.stderr)
            self.assertFalse(out_xml.exists())
            self.assertEqual(bystander_tmp.read_text(encoding="utf-8"), "keep bystander")

            # 3) Run safe apply under python -O (assertions stripped)
            ok = run_cli("apply", str(mod_path), "--work", str(work), "--output", str(out_xml), optimize=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertTrue(out_xml.is_file())
            self.assertEqual(bystander_tmp.read_text(encoding="utf-8"), "keep bystander")
            self.assertEqual(mod_path.read_bytes(), orig_bytes)
            manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
            self.assertNotIn("applied_xml_sha256", manifest)
            self.assertEqual(manifest["output_xml"], str(out_xml.resolve()))
            self.assertEqual(manifest["output_xml_sha256"], hashlib.sha256(out_xml.read_bytes()).hexdigest())

    # T26 + R4: WARN allows code 0 for translate with & without --output; REVIEW blocks with code 3;
    # manually closed uncovered field counts as ready; corrupt usage log reported as unknown;
    # codes 4 (server down) and 5 (budget exhausted) verified.
    def test_t26_and_r4_cli_readiness_warn_review_and_exit_codes_4_5(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "mod.xml"
            mod_path.write_bytes(make_xml([
                {"grup": "DIAL", "champ": "FULL", "edid": "Greet", "orig": "Hello."},
                {"grup": "ZZZZ", "champ": "UNKN", "edid": "Weird", "orig": "Manual field"},
            ]))
            work = root / "work"

            # Prepare via translate (no server configured -> code 3 incomplete)
            r1 = run_cli("translate", str(mod_path), "--work", str(work), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
            self.assertEqual(r1.returncode, 3, r1.stderr)
            self.assertIn("Continue:", r1.stderr)

            # Test exit code 4 on unreachable loopback server
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            dead_port = sock.getsockname()[1]
            sock.close()
            cfg_path = root / "cfg.json"
            cfg_path.write_text(json.dumps({
                "schema_version": 1,
                "profiles": {"local": {"base_url": f"http://127.0.0.1:{dead_port}/v1", "context_tokens": 8192, "max_output_tokens": 3072}},
                "batch": {"reserve_tokens": 512, "max_rows": 32},
            }), encoding="utf-8")
            work_srv = root / "work_srv"
            r_srv = run_cli(
                "translate", str(mod_path), "--work", str(work_srv),
                "--mode", "local",
                "--config", str(cfg_path),
                "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
            )
            self.assertEqual(r_srv.returncode, 4, r_srv.stderr)
            self.assertIn("SERVER UNAVAILABLE", r_srv.stderr)

            # Test exit code 5 on exhausted budget
            reports_dir = work / "reports"
            reports_dir.mkdir(parents=True, exist_ok=True)
            (reports_dir / "usage.jsonl").write_text(
                json.dumps({"input_tokens": 1000, "output_tokens": 200, "cost_usd": "1.05"}) + "\n",
                encoding="utf-8",
            )
            r_budget = run_cli(
                "translate", str(mod_path), "--work", str(work), "--resume",
                "--max-cost-usd", "1.00",
                "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
            )
            self.assertEqual(r_budget.returncode, 5, r_budget.stderr)
            self.assertIn("BUDGET STOP", r_budget.stderr)

            # Corrupt usage.jsonl -> progress distinguishes unknown from zero
            (reports_dir / "usage.jsonl").write_text("{broken json\n", encoding="utf-8")
            prog = run_cli("progress", "--work", str(work))
            self.assertEqual(prog.returncode, 0, prog.stderr)
            self.assertIn("Spend: unknown", prog.stdout)
            (reports_dir / "usage.jsonl").unlink()

            # Fill dial_01 with a WARN ("Вы" in dialogue) AND close uncovered field via out/manual.json
            (work / "out" / "dial_01.json").write_text(json.dumps({"0": "Вы пришли."}, ensure_ascii=False), encoding="utf-8")
            (work / "out" / "manual.json").write_text(json.dumps({"1": "Ручное поле"}, ensure_ascii=False), encoding="utf-8")

            # progress should no longer list unsupported field as blocking
            prog2 = run_cli("progress", "--work", str(work))
            self.assertEqual(prog2.returncode, 0, prog2.stderr)
            self.assertNotIn("Unsupported fields blocking assembly", prog2.stdout)

            # Mandatory REVIEW in review.jsonl must block BOTH translate and translate --output (code 3)
            (reports_dir / "review.jsonl").write_text(
                json.dumps({"idx": 0, "status": "review", "reason": "check meaning"}) + "\n",
                encoding="utf-8",
            )
            out_xml = root / "out_after_warn.xml"
            r_rev1 = run_cli("translate", str(mod_path), "--work", str(work), "--resume", "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
            r_rev2 = run_cli("translate", str(mod_path), "--work", str(work), "--resume", "--output", str(out_xml), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
            self.assertEqual(r_rev1.returncode, 3, r_rev1.stderr)
            self.assertEqual(r_rev2.returncode, 3, r_rev2.stderr)
            self.assertFalse(out_xml.exists())

            # Resolve review -> WARN alone allows code 0 for BOTH translate and translate --output
            (reports_dir / "review.jsonl").write_text(
                json.dumps({"idx": 0, "status": "review", "decision": "resolved"}) + "\n",
                encoding="utf-8",
            )
            r_ok1 = run_cli("translate", str(mod_path), "--work", str(work), "--resume", "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
            r_ok2 = run_cli("translate", str(mod_path), "--work", str(work), "--resume", "--output", str(out_xml), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
            self.assertEqual(r_ok1.returncode, 0, r_ok1.stderr)
            self.assertEqual(r_ok2.returncode, 0, r_ok2.stderr)
            self.assertTrue(out_xml.is_file())

    # T27 (R5): Changing dups.json or an output map invalidates audit_report; schemas are valid and consistent.
    def test_t27_dups_invalidates_audit_and_schemas_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "mod.xml"
            book = "A long enough book text repeated twice for duplicate map coverage."
            mod_path.write_bytes(make_xml([
                {"grup": "BOOK", "champ": "DESC", "edid": "B1", "orig": book},
                {"grup": "BOOK", "champ": "DESC", "edid": "B2", "orig": book},
            ]))
            work = root / "work"
            self.assertEqual(
                run_cli("prepare", str(mod_path), "--work", str(work), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite")).returncode,
                0,
            )
            (work / "out" / "books_01.json").write_text(json.dumps({"0": "Достаточно длинный текст книги."}, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                _, _, report = eet_tool.run_audit(work)
            self.assertTrue(eet_tool.is_audit_report_current(work, report))
            self.assertIsNotNone(report["dups_sha256"])

            # Mutate dups.json after audit -> report must become stale
            (work / "dups.json").write_text("{}", encoding="utf-8")
            self.assertFalse(eet_tool.is_audit_report_current(work, report))

            # Schema files exist and declare expected schema versions
            manifest_schema = json.loads((ROOT / "manifest.schema.json").read_text(encoding="utf-8"))
            audit_schema = json.loads((ROOT / "audit_report.schema.json").read_text(encoding="utf-8"))
            registry_schema = json.loads((ROOT / "output_registry.schema.json").read_text(encoding="utf-8"))
            self.assertEqual(audit_schema["properties"]["schema_version"]["const"], "1.0")
            self.assertEqual(registry_schema["properties"]["schema_version"]["const"], 1)
            self.assertIn("output_xml_sha256", manifest_schema["oneOf"][1]["properties"])


if __name__ == "__main__":
    unittest.main()
