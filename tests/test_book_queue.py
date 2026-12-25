from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from translator.book_split import detect_unsplitable_literary_form, split_book_prose
from translator.state import ProjectState
from translator.transport import protect_text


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


class P01BookQueueTests(unittest.TestCase):
    def test_short_note_never_split_even_with_small_stdout_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = root / "note.xml"
            work = root / "work"
            note_text = "Short note to the adventurer. Meet me by the chapel gates at dusk."
            mod.write_text(
                make_xml([
                    {"id": "01000100", "grup": "BOOK", "champ": "FULL", "edid": "Note1", "orig": "Short Note", "status": "50", "trad": "Короткая записка"},
                    {"id": "01000100", "grup": "BOOK", "champ": "DESC", "edid": "Note1", "orig": note_text},
                ]),
                encoding="utf-8-sig",
            )
            self.assertEqual(run_cli("prepare", str(mod), "--work", str(work)).returncode, 0)
            nt = json.loads(run_cli(
                "next-task", "--work", str(work), "--context-tokens", "4096", "--inline", "auto", "--inline-max-bytes", "1024",
            ).stdout)
            self.assertEqual(nt["state"], "ready")
            self.assertTrue(nt.get("inline_omitted", False) or "task_payload" in nt)
            task_payload = json.loads(Path(nt["task_file"]).read_text(encoding="utf-8"))
            self.assertNotIn("book_part", task_payload)
            self.assertEqual(task_payload["targets"]["1"], note_text)

    def test_long_html_book_with_dropcap_splits_resumes_and_reassembles_losslessly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = root / "long_book.xml"
            work = root / "work"
            out_xml = root / "long_book_ru.xml"

            para = (
                "The ancient chronicle of Anvil records how the sailors weathered the storm off the Gold Coast. "
                "Every lantern along the harbor wall stayed lit until dawn broke over the Abecean Sea. "
                "Captain Maro kept his ledger dry inside an oiled chest beneath the forecastle stairs."
            )
            book_html = (
                '&lt;FONT face=1&gt;&lt;DIV align="center"&gt;Chronicle of Anvil&lt;BR&gt;by Maro&lt;/DIV&gt;'
                '&lt;DIV align="left"&gt;\n\n'
                '&lt;IMG src="Book/fancy_font/t_60x60.dds" width=60 height=60&gt;he first chapter opens in winter. '
                + "\n\n".join(f"Chapter {n}.\n{para} {para}" for n in range(1, 14))
                + "&lt;/DIV&gt;&lt;/FONT&gt;"
            )
            mod.write_text(
                make_xml([
                    {"id": "01000200", "grup": "BOOK", "champ": "FULL", "edid": "Chronicle1", "orig": "Chronicle of Anvil", "status": "50", "trad": "Хроника Анвила"},
                    {"id": "01000200", "grup": "BOOK", "champ": "DESC", "edid": "Chronicle1", "orig": book_html},
                ]),
                encoding="utf-8-sig",
            )
            self.assertEqual(run_cli("prepare", str(mod), "--work", str(work)).returncode, 0)

            parts_seen = []
            # Translate part 1, then simulate interruption and resume in fresh CLI calls
            for step in range(25):
                res_nt = run_cli("next-task", "--work", str(work), "--context-tokens", "4096")
                self.assertEqual(res_nt.returncode, 0, f"step={step} stderr={res_nt.stderr}")
                nt = json.loads(res_nt.stdout)
                if nt["state"] == "complete":
                    break
                self.assertEqual(nt["state"], "ready")
                pl = json.loads(Path(nt["task_file"]).read_text(encoding="utf-8"))
                self.assertIn("book_part", pl)
                bp = pl["book_part"]
                parts_seen.append(bp["part_index"])
                self.assertEqual(bp.get("title"), "Chronicle of Anvil")
                self.assertEqual(bp.get("author"), "Maro")
                if bp["part_index"] > 0:
                    # Continuation must carry read-only previous_part_tail and open_tags
                    roles = [c.get("role") for c in pl.get("context", [])]
                    self.assertIn("previous_part_tail", roles)
                    self.assertTrue(bp.get("open_tags"))
                if bp["part_index"] + 1 < bp["total_parts"]:
                    roles = [c.get("role") for c in pl.get("context", [])]
                    self.assertIn("next_part_head", roles)

                # Translate keeping all markers intact (replace English text with Russian equivalent preserving markers)
                src_seg = pl["targets"]["1"]
                ru_seg = src_seg.replace("Chapter", "Глава").replace("Chronicle of Anvil", "Хроника Анвила").replace("by Maro", "Маро").replace("he first chapter opens in winter.", "Первая глава начинается зимой.")
                ru_seg = ru_seg.replace(para, "Древняя хроника Анвила описывает шторм у Золотого берега. Фонари гавани горели до рассвета. Капитан Маро берег судовой журнал.")
                ans = root / f"ans_{step}.json"
                ans.write_text(
                    json.dumps(
                        {
                            "task_id": nt["task_id"],
                            "dispatch_id": nt["dispatch_id"],
                            "project_id": nt["project_id"],
                            "part_index": bp["part_index"],
                            "translations": {"1": ru_seg},
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                sub = json.loads(run_cli("submit-task", "--work", str(work), "--task-id", nt["task_id"], "--response", str(ans)).stdout)
                self.assertEqual(sub["status"], "closed")

            self.assertGreaterEqual(len(parts_seen), 2)
            self.assertEqual(parts_seen, list(range(len(parts_seen))))

            ap = run_cli("apply", str(mod), "--work", str(work), "--output", str(out_xml))
            self.assertEqual(ap.returncode, 0, ap.stderr)
            out_text = out_xml.read_text(encoding="utf-8-sig")
            self.assertIn("Хроника Анвила", out_text)
            self.assertIn("Глава 13.", out_text)
            self.assertIn("Book_rus/fancy_font/", out_text)

    def test_diary_boundary_notes_and_verse_goes_to_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = root / "verse.xml"
            work = root / "work"
            # Long poem that exceeds 4096 window -> must go to review without looping
            stanza = "Beneath the moon of silver pale,\nWhere shadows dance along the vale,\nThe ancient blades forever gleam,\nLike whispers in a winter dream.\n"
            long_poem = "\n".join(stanza for _ in range(38))
            mod.write_text(
                make_xml([
                    {"id": "01000300", "grup": "BOOK", "champ": "FULL", "edid": "Poem1", "orig": "Ballad of Blades", "status": "50", "trad": "Баллада о клинках"},
                    {"id": "01000300", "grup": "BOOK", "champ": "DESC", "edid": "Poem1", "orig": long_poem},
                ]),
                encoding="utf-8-sig",
            )
            self.assertEqual(run_cli("prepare", str(mod), "--work", str(work)).returncode, 0)
            nt = json.loads(run_cli("next-task", "--work", str(work), "--context-tokens", "4096").stdout)
            self.assertEqual(nt["state"], "review")
            review_lines = (work / "reports" / "review.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertTrue(any("book_unsplitable_verse" in ln for ln in review_lines))

    def test_diary_voice_shift_and_stale_continuation_on_earlier_part_edit(self) -> None:
        diary = (
            "Morndas, 12th of Frostfall\n"
            + ("I arrived in Bruma before the snow closed the pass. " * 12)
            + "\n\nTurdas, 15th of Frostfall\n"
            + ("Another hand writes here now: the traveler left this ledger behind. " * 12)
        )
        masked, markers = protect_text(diary)
        parts = split_book_prose(masked, markers, max_chars=700)
        self.assertIsNotNone(parts)
        assert parts is not None
        self.assertGreaterEqual(len(parts), 2)
        self.assertTrue(any((p.get("boundary_note") or "").startswith("boundary:Turdas") for p in parts))

        with tempfile.TemporaryDirectory() as tmp:
            st = ProjectState(Path(tmp))
            st.init_schema(source_xml_sha256="a" * 64, mod_xml="m.xml", total_esps=1)
            st.save_book_parts(idx=0, orig_sha256="b" * 64, all_markers=markers, book_meta={"title": "Diary"}, parts=parts)
            st.accept_book_part(idx=0, part_idx=0, translation="Часть 1")
            st.accept_book_part(idx=0, part_idx=1, translation="Часть 2")
            # Editing part 0 must mark part 1 stale!
            prog = st.accept_book_part(idx=0, part_idx=0, translation="Часть 1 исправлена")
            self.assertEqual(prog["stale_marked"], 1)
            self.assertFalse(prog["all_accepted"])
            reloaded = st.get_book_parts(0, "b" * 64)
            self.assertEqual(reloaded[1]["status"], "stale")


if __name__ == "__main__":
    unittest.main()
