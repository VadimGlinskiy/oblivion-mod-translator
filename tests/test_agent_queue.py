from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translator.transport import protect_text, restore_text  # noqa: E402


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


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOL), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


class AgentQueueTests(unittest.TestCase):
    def test_marker_protection_roundtrip_and_order_validation(self) -> None:
        raw = '<FONT face="3">Welcome, %s! Wait %d hours (100%%) [[literal]].</FONT>'
        masked, markers = protect_text(raw)
        self.assertNotIn("<FONT", masked)
        self.assertNotIn("%s", masked)
        self.assertNotIn("%d", masked)
        self.assertIn("[[literal]]", masked)
        # Delimiters must not collide with [[literal]] in original
        self.assertTrue(all(not m["token"].startswith("[[") for m in markers))

        # Roundtrip with translated prose
        translated = masked.replace("Welcome", "Добро пожаловать").replace("Wait", "Жди").replace("hours", "ч.")
        restored, errs = restore_text(translated, markers)
        self.assertEqual(errs, [])
        self.assertEqual(
            restored,
            '<FONT face="3">Добро пожаловать, %s! Жди %d ч. (100%%) [[literal]].</FONT>',
        )

        # Missing marker rejected
        broken = translated.replace(markers[1]["token"], "")
        restored_bad, errs_bad = restore_text(broken, markers)
        self.assertIsNone(restored_bad)
        self.assertTrue(any("missing_marker" in e for e in errs_bad))

        # Swapped marker order rejected
        swapped = translated.replace(markers[1]["token"], "__TMP__").replace(
            markers[2]["token"], markers[1]["token"]
        ).replace("__TMP__", markers[2]["token"])
        restored_swap, errs_swap = restore_text(swapped, markers)
        self.assertIsNone(restored_swap)
        self.assertIn("marker_order_changed", errs_swap)

    # A1, A2, A3, T22, T23: Full micro-run through prepare -> next-task -> submit-task (partial + retry + idempotent) -> progress --json/--chunk -> apply --output -> done.
    def test_agent_queue_full_micro_cycle_and_resilience(self) -> None:
        records = [
            {"grup": "ARMO", "champ": "FULL", "edid": "IronHelm", "orig": "Iron Helmet"},
            {"grup": "BOOK", "champ": "DESC", "edid": "Note1", "orig": '<FONT face="3">Hello, %s!</FONT>'},
            {"grup": "DIAL", "champ": "FULL", "edid": "SceneA", "orig": "Scene A header", "status": "50", "trad": "Тема А"},
            {"grup": "INFO", "champ": "NAM1", "edid": "LineA1", "orig": "Find the Iron Helmet.", "comm": "NPC : Guard | Sex : Male"},
            {"grup": "DIAL", "champ": "FULL", "edid": "SceneB", "orig": "Scene B secret header", "status": "50", "trad": "Тема Б"},
            {"grup": "INFO", "champ": "NAM1", "edid": "LineB1", "orig": "Unrelated scene line.", "comm": "NPC : Mage | Sex : Female"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "mini.xml"
            orig_bytes = make_xml(records)
            mod_path.write_bytes(orig_bytes)
            work = root / "work"

            prep = run_cli("prepare", str(mod_path), "--work", str(work), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
            self.assertEqual(prep.returncode, 0, prep.stderr)

            # 1) progress --json reports compact status without dumping all indices
            prog0 = run_cli("progress", "--work", str(work), "--json")
            self.assertEqual(prog0.returncode, 0, prog0.stderr)
            snap0 = json.loads(prog0.stdout)
            self.assertEqual(snap0["schema_version"], 1)
            self.assertEqual(snap0["next_action"]["action"], "next-task")
            self.assertEqual(snap0["pending_count"], 4)
            self.assertNotIn("required_indices", snap0)

            # 2) next-task issues entity first; repeated call returns SAME task_id (idempotent)
            nt1 = json.loads(run_cli("next-task", "--work", str(work)).stdout)
            nt1_repeat = json.loads(run_cli("next-task", "--work", str(work)).stdout)
            self.assertEqual(nt1["state"], "ready")
            self.assertEqual(nt1["kind"], "entity")
            self.assertEqual(nt1["task_id"], nt1_repeat["task_id"])
            task1 = json.loads(Path(nt1["task_file"]).read_text(encoding="utf-8"))
            self.assertEqual(task1["targets"], {"1": "Iron Helmet"})

            # 3) submit-task rejects response inside work/out/ (code 2)
            bad_path = work / "out" / "bad_ans.json"
            bad_path.write_text(json.dumps({"1": "Железный шлем"}), encoding="utf-8")
            rej_out = run_cli("submit-task", "--work", str(work), "--task-id", nt1["task_id"], "--response", str(bad_path))
            self.assertEqual(rej_out.returncode, 2, rej_out.stderr)
            bad_path.unlink()

            # 4) submit-task rejects duplicate JSON keys & extra keys without modifying maps
            ans1 = root / "ans1.json"
            ans1.write_text('{"1": "Железный шлем", "1": "Другой шлем"}', encoding="utf-8")
            self.assertEqual(run_cli("submit-task", "--work", str(work), "--task-id", nt1["task_id"], "--response", str(ans1)).returncode, 3)

            ans1.write_text(json.dumps({"1": "Железный шлем", "99": "Лишнее"}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(run_cli("submit-task", "--work", str(work), "--task-id", nt1["task_id"], "--response", str(ans1)).returncode, 3)

            # 5) Valid submit for entity -> closes task, publishes out/ent_01.json, auto-builds glossary.json
            ans1.write_text(json.dumps({"task_id": nt1["task_id"], "dispatch_id": nt1["dispatch_id"], "project_id": nt1["project_id"], "translations": {"1": "Железный шлем"}}, ensure_ascii=False), encoding="utf-8")
            sub1 = json.loads(run_cli("submit-task", "--work", str(work), "--task-id", nt1["task_id"], "--response", str(ans1)).stdout)
            self.assertEqual(sub1["status"], "closed")
            self.assertEqual(sub1["accepted"], 1)
            self.assertTrue(sub1["output_published"])
            self.assertTrue((work / "glossary.json").is_file())

            # 6) Idempotent repeat of identical response returns code 0; different response rejected (code 3)
            sub1_rep = run_cli("submit-task", "--work", str(work), "--task-id", nt1["task_id"], "--response", str(ans1))
            self.assertEqual(sub1_rep.returncode, 0, sub1_rep.stderr)
            self.assertEqual(json.loads(sub1_rep.stdout)["status"], "already_closed")

            ans1_diff = root / "ans1_diff.json"
            ans1_diff.write_text(json.dumps({"task_id": nt1["task_id"], "dispatch_id": nt1["dispatch_id"], "project_id": nt1["project_id"], "translations": {"1": "Другой шлем"}}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(run_cli("submit-task", "--work", str(work), "--task-id", nt1["task_id"], "--response", str(ans1_diff)).returncode, 3)

            # 7) Next task is book with protected markers -> submit broken marker first -> rejected & retried!
            nt2 = json.loads(run_cli("next-task", "--work", str(work)).stdout)
            self.assertEqual(nt2["kind"], "book")
            task2 = json.loads(Path(nt2["task_file"]).read_text(encoding="utf-8"))
            self.assertIn("[[T0]]", task2["targets"]["1"])
            self.assertIn("[[P1]]", task2["targets"]["1"])
            ans2_bad = root / "ans2_bad.json"
            ans2_bad.write_text(json.dumps({"task_id": nt2["task_id"], "dispatch_id": nt2["dispatch_id"], "project_id": nt2["project_id"], "translations": {"1": "[[T0]]Привет![[T2]]"}}, ensure_ascii=False), encoding="utf-8")
            sub2_bad = json.loads(run_cli("submit-task", "--work", str(work), "--task-id", nt2["task_id"], "--response", str(ans2_bad)).stdout)
            self.assertEqual(sub2_bad["status"], "partial")
            self.assertEqual(sub2_bad["rejected"], 1)

            # Next call re-issues ONLY the rejected key with repair_feedback
            nt2_retry = json.loads(run_cli("next-task", "--work", str(work)).stdout)
            self.assertNotEqual(nt2_retry["task_id"], nt2["task_id"])
            task2_retry = json.loads(Path(nt2_retry["task_file"]).read_text(encoding="utf-8"))
            self.assertIn("repair_feedback", task2_retry)
            ans2_ok = root / "ans2_ok.json"
            ans2_ok.write_text(json.dumps({"task_id": nt2_retry["task_id"], "dispatch_id": nt2_retry["dispatch_id"], "project_id": nt2_retry["project_id"], "translations": {"1": "[[T0]]Привет, [[P1]]![[T2]]"}}, ensure_ascii=False), encoding="utf-8")
            sub2_ok = json.loads(run_cli("submit-task", "--work", str(work), "--task-id", nt2_retry["task_id"], "--response", str(ans2_ok)).stdout)
            self.assertEqual(sub2_ok["status"], "closed")
            self.assertTrue(sub2_ok["output_published"])

            # 8) Dialogue Scene A: must include glossary term "Iron Helmet", Scene A header, and ZERO Scene B text!
            nt3 = json.loads(run_cli("next-task", "--work", str(work)).stdout)
            self.assertEqual(nt3["kind"], "dialogue")
            task3 = json.loads(Path(nt3["task_file"]).read_text(encoding="utf-8"))
            self.assertEqual(task3["terms"].get("Iron Helmet"), "Железный шлем")
            task3_raw = json.dumps(task3, ensure_ascii=False)
            self.assertIn("Scene A header", task3_raw)
            self.assertNotIn("Scene B secret header", task3_raw)
            ans3 = root / "ans3.json"
            ans3.write_text(json.dumps({"task_id": nt3["task_id"], "dispatch_id": nt3["dispatch_id"], "project_id": nt3["project_id"], "translations": {"1": "Найди Железный шлем."}}, ensure_ascii=False), encoding="utf-8")
            sub3 = json.loads(run_cli("submit-task", "--work", str(work), "--task-id", nt3["task_id"], "--response", str(ans3)).stdout)
            self.assertEqual(sub3["status"], "closed")

            # 9) Dialogue Scene B
            nt4 = json.loads(run_cli("next-task", "--work", str(work)).stdout)
            self.assertEqual(nt4["kind"], "dialogue")
            ans4 = root / "ans4.json"
            ans4.write_text(json.dumps({"task_id": nt4["task_id"], "dispatch_id": nt4["dispatch_id"], "project_id": nt4["project_id"], "translations": {"1": "Реплика из другой сцены."}}, ensure_ascii=False), encoding="utf-8")
            sub4 = json.loads(run_cli("submit-task", "--work", str(work), "--task-id", nt4["task_id"], "--response", str(ans4)).stdout)
            self.assertEqual(sub4["status"], "closed")
            self.assertTrue(sub4["output_published"])
            self.assertEqual(sub4["next_action"]["action"], "apply-output")

            # 10) progress --chunk shows single-chunk details
            prog_chunk = json.loads(run_cli("progress", "--work", str(work), "--json", "--chunk", "dial_01").stdout)
            self.assertEqual(prog_chunk["chunk"]["status"], "DONE")

            # 11) Safe apply --output produces verified copy; subsequent progress --json returns next_action="done"
            out_xml = root / "mini.ru.xml"
            app = run_cli("apply", str(mod_path), "--work", str(work), "--output", str(out_xml))
            self.assertEqual(app.returncode, 0, app.stderr)
            self.assertEqual(mod_path.read_bytes(), orig_bytes)
            out_text = out_xml.read_text(encoding="utf-8-sig")
            self.assertIn('<TRADUIT>&lt;FONT face="3"&gt;Привет, %s!&lt;/FONT&gt;</TRADUIT>', out_text)
            self.assertIn("<TRADUIT>Найди Железный шлем.</TRADUIT>", out_text)

            prog_done = json.loads(run_cli("progress", "--work", str(work), "--json").stdout)
            self.assertEqual(prog_done["stage"], "complete")
            self.assertEqual(prog_done["next_action"]["action"], "done")

            # 12) Foreign task_id rejected cleanly
            foreign = run_cli("submit-task", "--work", str(work), "--task-id", "other_project_t0001", "--response", str(ans4))
            self.assertEqual(foreign.returncode, 3, foreign.stderr)

    def test_next_task_supplements_terms_from_bdd_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdd_xml = root / "bdd.xml"
            bdd_xml.write_text(
                "<DocumentElement>"
                "<BDD><GRUP>CELL</GRUP><CHAMP>FULL</CHAMP><EDID>IC</EDID>"
                "<ORIGINAL>Imperial City</ORIGINAL><TRADUIT>Имперский город</TRADUIT></BDD>"
                "<BDD><GRUP>CELL</GRUP><CHAMP>FULL</CHAMP><EDID>Anvil</EDID>"
                "<ORIGINAL>Anvil Harbor</ORIGINAL><TRADUIT>Гавань Анвила</TRADUIT></BDD>"
                "</DocumentElement>",
                encoding="utf-8",
            )
            db_path = root / "bdd.sqlite"
            self.assertEqual(run_cli("index-bdd", "--bdd", str(bdd_xml), "--db", str(db_path)).returncode, 0)

            mod_path = root / "mod.xml"
            mod_path.write_bytes(make_xml([
                {"grup": "DIAL", "champ": "FULL", "edid": "Topic1", "orig": "Road to the Imperial City"},
            ]))
            work = root / "work"
            self.assertEqual(
                run_cli("prepare", str(mod_path), "--work", str(work), "--db", str(db_path), "--tm", str(root / "no-tm.sqlite")).returncode,
                0,
            )
            nt = json.loads(run_cli("next-task", "--work", str(work), "--db", str(db_path)).stdout)
            task = json.loads(Path(nt["task_file"]).read_text(encoding="utf-8"))
            self.assertEqual(task["terms"].get("Imperial City"), "Имперский город")
            self.assertNotIn("Anvil Harbor", task["terms"])

    def test_next_task_enriches_quest_book_and_dialogue_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdd_xml = root / "bdd.xml"
            bdd_xml.write_text(
                "<DocumentElement>"
                "<BDD><GRUP>BOOK</GRUP><CHAMP>DESC</CHAMP><EDID>VanillaTome</EDID>"
                "<ORIGINAL>A long enough vanilla book text used as 1C reference in tests.</ORIGINAL>"
                "<TRADUIT>Достаточно длинный ванильный текст книги 1С.</TRADUIT></BDD>"
                "</DocumentElement>",
                encoding="utf-8",
            )
            db_path = root / "bdd.sqlite"
            self.assertEqual(run_cli("index-bdd", "--bdd", str(bdd_xml), "--db", str(db_path)).returncode, 0)

            mod_path = root / "rich.xml"
            mod_path.write_bytes(make_xml([
                {"grup": "QUST", "id": "Q1", "champ": "FULL", "edid": "MyQuest", "orig": "The Lost Key"},
                {"grup": "QUST", "id": "Q1", "champ": "CNAM", "edid": "MyQuest", "orig": "Stage one: spoke to the guard.", "status": "50", "trad": "Этап 1: состоялся разговор со стражником."},
                {"grup": "QUST", "id": "Q1", "champ": "CNAM", "edid": "MyQuest", "orig": "Stage two: search the cellar."},
                {"grup": "BOOK", "id": "B1", "champ": "DESC", "edid": "VanillaTome", "orig": "A long enough vanilla book text used as 1C reference in tests, edited."},
                {"grup": "DIAL", "id": "D1", "champ": "FULL", "edid": "TopicKey", "orig": "About the key", "status": "50", "trad": "О ключе"},
                {"grup": "INFO", "id": "I1", "champ": "NAM1", "edid": "LineKey", "orig": "Here is the key.", "comm": "NPC : Guard | Sex : Male | Quest : MyQuest"},
                {"grup": "INFO", "id": "I1", "champ": "SCTX", "edid": "LineKey", "orig": "SetStage MyQuest 30"},
            ]))
            work = root / "work"
            self.assertEqual(
                run_cli("prepare", str(mod_path), "--work", str(work), "--db", str(db_path), "--tm", str(root / "no-tm.sqlite")).returncode,
                0,
            )

            # 1) Entity (quest title)
            nt_ent = json.loads(run_cli("next-task", "--work", str(work), "--db", str(db_path)).stdout)
            ans = root / "ans.json"
            ans.write_text(json.dumps({"task_id": nt_ent["task_id"], "dispatch_id": nt_ent["dispatch_id"], "project_id": nt_ent["project_id"], "translations": {"1": "Утраченный ключ"}}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(run_cli("submit-task", "--work", str(work), "--task-id", nt_ent["task_id"], "--response", str(ans)).returncode, 0)

            # 2) Quest stage 2 -> context must include quest_title and previous_stages (stage 1)
            nt_q = json.loads(run_cli("next-task", "--work", str(work), "--db", str(db_path)).stdout)
            task_q = json.loads(Path(nt_q["task_file"]).read_text(encoding="utf-8"))
            q_ctx = next(c for c in task_q["context"] if c["role"] == "quest_context")
            self.assertEqual(q_ctx["quest_title"], "Утраченный ключ")
            self.assertEqual(q_ctx["previous_stages"], ["Этап 1: состоялся разговор со стражником."])
            ans.write_text(json.dumps({"task_id": nt_q["task_id"], "dispatch_id": nt_q["dispatch_id"], "project_id": nt_q["project_id"], "translations": {"1": "Этап 2: осмотреть погреб."}}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(run_cli("submit-task", "--work", str(work), "--task-id", nt_q["task_id"], "--response", str(ans)).returncode, 0)

            # 3) Book -> context must include 1c_book_ref
            nt_b = json.loads(run_cli("next-task", "--work", str(work), "--db", str(db_path)).stdout)
            task_b = json.loads(Path(nt_b["task_file"]).read_text(encoding="utf-8"))
            b_ctx = next(c for c in task_b["context"] if c["role"] == "1c_book_ref")
            self.assertIn("ванильный текст книги 1С", b_ctx["ru_1c"])
            ans.write_text(json.dumps({"task_id": nt_b["task_id"], "dispatch_id": nt_b["dispatch_id"], "project_id": nt_b["project_id"], "translations": {"1": "Достаточно длинный ванильный текст книги 1С с правкой."}}, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(run_cli("submit-task", "--work", str(work), "--task-id", nt_b["task_id"], "--response", str(ans)).returncode, 0)

            # 4) Dialogue -> context must include quest_plot_summary AND target_meta must include sctx
            nt_d = json.loads(run_cli("next-task", "--work", str(work), "--db", str(db_path)).stdout)
            task_d = json.loads(Path(nt_d["task_file"]).read_text(encoding="utf-8"))
            plot_ctx = next(c for c in task_d["context"] if c["role"] == "quest_plot_summary")
            self.assertEqual(plot_ctx["quest_edid"], "MyQuest")
            self.assertIn("Этап 2: осмотреть погреб.", plot_ctx["stages"])
            self.assertIn("SetStage MyQuest 30", task_d["target_meta"]["1"].get("sctx", ""))


if __name__ == "__main__":
    unittest.main()
