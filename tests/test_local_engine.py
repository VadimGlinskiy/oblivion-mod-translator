from __future__ import annotations

import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from translator.pipeline import resolve_executor_mode  # noqa: E402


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


def run_cli(*args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.pop("EET_TRANSLATOR_MODE", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(TOOL), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class MockLocalServer:
    """In-process loopback OpenAI-compatible mock server for deterministic P1 tests."""

    def __init__(
        self,
        *,
        models: list[dict] | None = None,
        handler_fn=None,
        reject_response_format: bool = False,
        redirect_to: str | None = None,
        fail_first_429: int = 0,
        auth_error_401: bool = False,
    ):
        self.models = models if models is not None else [{"id": "mock-local-8b", "context_length": 8192}]
        self.handler_fn = handler_fn
        self.reject_response_format = reject_response_format
        self.redirect_to = redirect_to
        self.fail_first_429 = fail_first_429
        self.auth_error_401 = auth_error_401
        self.requests_log: list[dict] = []
        self._429_left = fail_first_429
        self._server = None
        self._thread = None

    def _default_translate(self, payload: dict) -> tuple[str, str]:
        user_msg = json.loads(payload["messages"][-1]["content"])
        targets = user_msg["targets"]
        out = {}
        for k, v in targets.items():
            # Preserve all markers [[T0]]/{{P1}}/etc., translate prose deterministically to valid cp1251 Russian.
            parts = re.split(r"(\[\[[^\]]+\]\]|\{\{[^}]+\}\}|<<[^>]+>>|\[@[^\]]+@\]|\[#[^\]]+#\])", v)
            ru_parts = []
            for p in parts:
                if re.fullmatch(r"(\[\[[^\]]+\]\]|\{\{[^}]+\}\}|<<[^>]+>>|\[@[^\]]+@\]|\[#[^\]]+#\])", p):
                    ru_parts.append(p)
                elif p.strip():
                    ru_parts.append("Перевод " + str(len(p)))
                else:
                    ru_parts.append(p)
            out[k] = "".join(ru_parts)
        return json.dumps(out, ensure_ascii=False), "stop"

    def __enter__(self) -> MockLocalServer:
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _send_json(self, code: int, obj: dict, extra_headers: dict | None = None):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for hk, hv in (extra_headers or {}).items():
                    self.send_header(hk, hv)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if parent.redirect_to:
                    self.send_response(302)
                    self.send_header("Location", parent.redirect_to)
                    self.end_headers()
                    return
                if parent.auth_error_401:
                    self._send_json(401, {"error": "unauthorized"})
                    return
                parent.requests_log.append({"method": "GET", "path": self.path})
                if self.path.endswith("/models"):
                    self._send_json(200, {"data": parent.models})
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                payload = json.loads(raw)
                parent.requests_log.append({"method": "POST", "path": self.path, "payload": payload})
                if parent.auth_error_401:
                    self._send_json(401, {"error": "unauthorized"})
                    return
                if parent._429_left > 0:
                    parent._429_left -= 1
                    self._send_json(429, {"error": "rate limit"}, {"Retry-After": "0.05"})
                    return
                if parent.reject_response_format and "response_format" in payload:
                    self._send_json(400, {"error": "response_format is not supported"})
                    return
                if parent.handler_fn is not None:
                    content, finish_reason = parent.handler_fn(payload, len(parent.requests_log))
                else:
                    content, finish_reason = parent._default_translate(payload)
                self._send_json(
                    200,
                    {
                        "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 40},
                    },
                )

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def base_url(self) -> str:
        assert self._server is not None
        port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}/v1"

    def __exit__(self, exc_type, exc, tb):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


def write_config(path: Path, base_url: str, *, context_tokens: int = 8192, max_output_tokens: int = 3072,
                 max_rows: int = 32, repair_attempts: int = 2, model: str = "auto") -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "profiles": {
                    "local": {
                        "base_url": base_url,
                        "model": model,
                        "context_tokens": context_tokens,
                        "max_output_tokens": max_output_tokens,
                        "temperature": 0.2,
                        "timeout_seconds": 30,
                    }
                },
                "batch": {"reserve_tokens": 512, "max_rows": max_rows},
                "quality": {"max_repair_attempts": repair_attempts, "sample_percent": 5},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return path


class LocalEngineTests(unittest.TestCase):
    # E4: Executor mode selection rules
    def test_e4_mode_selection_and_resume_consistency(self) -> None:
        self.assertEqual(resolve_executor_mode(None, env_value=""), "agent")
        self.assertEqual(resolve_executor_mode(None, env_value="agent"), "agent")
        self.assertEqual(resolve_executor_mode(None, env_value="local"), "local")
        self.assertEqual(resolve_executor_mode("local", env_value="agent"), "local")
        self.assertEqual(resolve_executor_mode("agent", env_value="typo"), "agent")
        with self.assertRaises(ValueError):
            resolve_executor_mode(None, env_value="typo")
        # Resume keeps manifest mode regardless of env; explicit switch rejected
        self.assertEqual(resolve_executor_mode(None, env_value="local", manifest_mode="agent", resume=True), "agent")
        with self.assertRaises(ValueError) as raised:
            resolve_executor_mode("local", manifest_mode="agent", resume=True)
        self.assertIn("INCOMPATIBLE WORK", str(raised.exception))

        # CLI rejects invalid EET_TRANSLATOR_MODE with exit code 2 BEFORE creating work dir
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = root / "mod.xml"
            mod.write_bytes(make_xml([{"grup": "ARMO", "champ": "FULL", "orig": "Helm"}]))
            work = root / "never_created"
            res = run_cli("translate", str(mod), "--work", str(work), env_extra={"EET_TRANSLATOR_MODE": "badmode"})
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertFalse(work.exists())

    # T06, T07, T18, T19, T22, T30: End-to-end local HTTP vs agent file-queue parity + Python plot summary + 0-call re-run
    def test_t06_t07_t18_t19_t22_t30_local_and_agent_produce_identical_xml(self) -> None:
        records = [
            {"grup": "TES4", "champ": "HEDR", "edid": "Mod", "orig": "", "status": "-1"},
            {"grup": "ARMO", "champ": "FULL", "edid": "Helm", "orig": "Iron Helmet"},
            {"grup": "QUST", "champ": "FULL", "edid": "Q1", "orig": "Lost Ring"},
            {"grup": "QUST", "champ": "CNAM", "edid": "Q1", "orig": "A ring was found near the bridge."},
            {"grup": "MISC", "champ": "FULL", "edid": "S80", "orig": "Old Key", "trad": "Старый ключ !", "status": "80"},
            {"grup": "DIAL", "champ": "FULL", "edid": "HELLO", "orig": "", "status": "0"},
            {"grup": "DIAL", "champ": "FULL", "edid": "Topic1", "orig": "About the ring", "trad": "О кольце", "status": "50"},
            {"grup": "INFO", "champ": "NAM1", "edid": "Line1", "orig": "Bring the ring here.", "comm": "NPC : Guard | Sex : Male"},
            {"grup": "INFO", "champ": "SCTX", "edid": "Line1", "orig": "SetStage Q1 20", "status": "0"},
            {"grup": "INFO", "champ": "NAM1", "edid": "Line2", "orig": "Take this reward.", "comm": "NPC : Mage | Sex : Female"},
            {"grup": "MISC", "champ": "FULL", "edid": "Keep98", "orig": "Gold Coin", "trad": "Золотая монета", "status": "98"},
        ]
        with MockLocalServer() as srv, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "mod.xml"
            orig_bytes = make_xml(records)
            mod_path.write_bytes(orig_bytes)
            cfg = write_config(root / "cfg.json", srv.base_url)

            # 1) Local HTTP run
            work_http = root / "work_http"
            out_http = root / "mod_http.xml"
            res = run_cli(
                "translate", str(mod_path), "--work", str(work_http),
                "--mode", "local", "--config", str(cfg), "--output", str(out_http),
                "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(out_http.is_file())
            self.assertEqual(mod_path.read_bytes(), orig_bytes)
            # Python generated PLOT_SUMMARY.md without extra model calls (P1.6, T19, T30)
            self.assertTrue((work_http / "PLOT_SUMMARY.md").is_file())
            self.assertTrue((work_http / "state" / "plot_notes.json").is_file())
            self.assertTrue((work_http / "reports" / "summary.json").is_file())
            self.assertTrue((work_http / "reports" / "summary.md").is_file())

            # T18: Resume after completion makes ZERO additional HTTP calls
            calls_before = len(srv.requests_log)
            res_again = run_cli(
                "translate", str(mod_path), "--work", str(work_http),
                "--mode", "local", "--config", str(cfg), "--resume",
                "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
            )
            self.assertEqual(res_again.returncode, 0, res_again.stderr)
            self.assertEqual(len(srv.requests_log), calls_before)

            # 2) T22: Agent file-queue run with identical mock translations -> byte-for-byte identical XML!
            work_agent = root / "work_agent"
            out_agent = root / "mod_agent.xml"
            self.assertEqual(
                run_cli("prepare", str(mod_path), "--work", str(work_agent), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite")).returncode,
                0,
            )
            while True:
                nt = json.loads(run_cli("next-task", "--work", str(work_agent), "--db", str(root / "no.sqlite")).stdout)
                if nt["state"] != "ready":
                    break
                task = json.loads(Path(nt["task_file"]).read_text(encoding="utf-8"))
                content, _ = srv._default_translate({"messages": [{"role": "user", "content": json.dumps({"targets": task["targets"]})}]})
                ans = root / "ans.json"
                ans_obj = {
                    "task_id": nt["task_id"],
                    "dispatch_id": nt["dispatch_id"],
                    "project_id": nt["project_id"],
                    "translations": json.loads(content),
                }
                ans.write_text(json.dumps(ans_obj, ensure_ascii=False), encoding="utf-8")
                sub = run_cli("submit-task", "--work", str(work_agent), "--task-id", nt["task_id"], "--response", str(ans))
                self.assertEqual(sub.returncode, 0, sub.stderr)
            app = run_cli("apply", str(mod_path), "--work", str(work_agent), "--output", str(out_agent))
            self.assertEqual(app.returncode, 0, app.stderr)
            self.assertEqual(out_http.read_bytes(), out_agent.read_bytes())

    # T08, T29: Long book split at 4096 window, dropcap localization, %s/%d/%%, server limit 4096, reject 4095
    def test_t08_t29_long_book_split_at_4096_and_reject_4095(self) -> None:
        long_paragraphs = "\n\n".join(
            f"Paragraph {i}: This ancient chronicle describes the dwarven ruin and %d guards at 100%% readiness."
            for i in range(1, 45)
        )
        book_text = f'<FONT face="3"><IMG src="Book/fancy_font/w_69x62.dds">{long_paragraphs}</FONT>'
        records = [
            {"grup": "BOOK", "champ": "DESC", "edid": "LongBook", "orig": book_text},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "book.xml"
            mod_path.write_bytes(make_xml(records))

            # 1) Server window 4095 -> rejected with code 2 before sending mod text
            with MockLocalServer(models=[{"id": "tiny", "context_length": 4095}]) as srv_4095:
                cfg_4095 = write_config(root / "cfg4095.json", srv_4095.base_url, context_tokens=8192, max_output_tokens=3072)
                res_4095 = run_cli(
                    "translate", str(mod_path), "--work", str(root / "w4095"),
                    "--mode", "local", "--config", str(cfg_4095),
                    "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
                )
                self.assertEqual(res_4095.returncode, 2, res_4095.stderr)
                # Only GET /models was called; zero POST /chat/completions
                self.assertEqual([r["method"] for r in srv_4095.requests_log], ["GET"])

            # 2) Config 8192/3072 with server window 4096 -> auto-scales and splits long book cleanly!
            with MockLocalServer(models=[{"id": "local-4k", "context_length": 4096}]) as srv_4096:
                cfg_4096 = write_config(root / "cfg4096.json", srv_4096.base_url, context_tokens=8192, max_output_tokens=3072)
                out_4096 = root / "book_4096.xml"
                res_4096 = run_cli(
                    "translate", str(mod_path), "--work", str(root / "w4096"),
                    "--mode", "local", "--config", str(cfg_4096), "--output", str(out_4096),
                    "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
                )
                self.assertEqual(res_4096.returncode, 0, res_4096.stderr)
                self.assertTrue(out_4096.is_file())
                # Book was split into multiple POST requests (1 probe + >1 book parts)
                post_calls = [r for r in srv_4096.requests_log if r["method"] == "POST"]
                self.assertGreater(len(post_calls), 2)
                assembled = out_4096.read_text(encoding="utf-8-sig")
                # Dropcap localized to Book_rus/fancy_font/r_15.dds (П -> r_15.dds) and %d / %% preserved!
                self.assertIn("Book_rus/fancy_font/r_15.dds", assembled)
                self.assertIn("%d", assembled)
                self.assertIn("%%", assembled)

    # T10, T11, P1.15: Partial retry of only defective items, review export/import, WorkLock
    def test_t10_t11_p115_targeted_retry_review_flow_and_lock(self) -> None:
        records = [
            {"grup": "ARMO", "champ": "FULL", "edid": f"Item{i}", "orig": f"Armor Piece {i}"}
            for i in range(6)
        ]
        seen_targets_history: list[list[str]] = []

        def flaky_handler(payload, call_no):
            user_msg = json.loads(payload["messages"][-1]["content"])
            targets = user_msg["targets"]
            # Probe call has "Imperial City"
            if "Imperial City" in json.dumps(user_msg):
                return json.dumps({"1": "Не входи.", "2": "Жди [[P0]] ч."}, ensure_ascii=False), "stop"
            seen_targets_history.append(list(targets.values()))
            out = {}
            for k, v in targets.items():
                # Item 4 ALWAYS returns forbidden glyph -> exhausts retries -> review.jsonl
                if v == "Armor Piece 4":
                    out[k] = "Броня 4 — запрещённый символ"
                # Item 5 fails once on first try, succeeds on retry
                elif v == "Armor Piece 5" and len(seen_targets_history) == 1:
                    out[k] = "Броня 5 !"
                else:
                    out[k] = f"Броня {v.split()[-1]}"
            return json.dumps(out, ensure_ascii=False), "stop"

        with MockLocalServer(handler_fn=flaky_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "items.xml"
            mod_path.write_bytes(make_xml(records))
            cfg = write_config(root / "cfg.json", srv.base_url, repair_attempts=1)
            work = root / "work"

            res = run_cli(
                "translate", str(mod_path), "--work", str(work),
                "--mode", "local", "--config", str(cfg),
                "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
            )
            # Item 4 exhausted retries -> REVIEW REQUIRED (code 3)
            self.assertEqual(res.returncode, 3, res.stderr)
            # First call had all 6; second call retried ONLY the 2 failed items (4 and 5), NOT the 4 accepted ones!
            self.assertEqual(len(seen_targets_history[0]), 6)
            self.assertEqual(set(seen_targets_history[1]), {"Armor Piece 4", "Armor Piece 5"})

            # T11: Lock file blocks concurrent translate with code 6
            lock_path = work / "state" / ".lock"
            lock_path.write_text('{"pid": 99999}\n', encoding="utf-8")
            locked = run_cli(
                "translate", str(mod_path), "--work", str(work),
                "--mode", "local", "--config", str(cfg), "--resume",
                "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
            )
            self.assertEqual(locked.returncode, 6, locked.stderr)
            lock_path.unlink()

            # P1.15: export-review -> reject bad structural fix -> accept valid fix -> apply --output succeeds!
            rev_export = root / "rev.jsonl"
            self.assertEqual(run_cli("export-review", "--work", str(work), "--output", str(rev_export)).returncode, 0)
            rows = [json.loads(line) for line in rev_export.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["idx"], 4)

            # Structural error in proposed_translation must be rejected (code 3)
            rows[0]["proposed_translation"] = "Броня 4 — все еще плохо"
            rev_export.write_text(json.dumps(rows[0], ensure_ascii=False) + "\n", encoding="utf-8")
            self.assertEqual(run_cli("import-review", "--work", str(work), "--input", str(rev_export)).returncode, 3)

            # Valid fix accepted and publishes out/ent_01.json
            rows[0]["proposed_translation"] = "Броня 4"
            rev_export.write_text(json.dumps(rows[0], ensure_ascii=False) + "\n", encoding="utf-8")
            self.assertEqual(run_cli("import-review", "--work", str(work), "--input", str(rev_export), "--author", "vadim").returncode, 0)

            out_xml = root / "items.ru.xml"
            res_ok = run_cli(
                "translate", str(mod_path), "--work", str(work),
                "--mode", "local", "--config", str(cfg), "--resume", "--output", str(out_xml),
                "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            self.assertTrue(out_xml.is_file())

    # T12, T16: Redirect blocked, 429 retry, 401 immediate stop, finish_reason=length shrink, response_format fallback
    def test_t12_t16_http_errors_length_shrink_and_schema_fallback(self) -> None:
        records = [
            {"grup": "ARMO", "champ": "FULL", "edid": f"H{i}", "orig": f"Helmet {i}"}
            for i in range(4)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / "h.xml"
            mod_path.write_bytes(make_xml(records))

            # 1) External redirect -> blocked with code 4
            with MockLocalServer(redirect_to="https://example.com/v1/models") as srv_redir:
                cfg = write_config(root / "c_redir.json", srv_redir.base_url)
                r = run_cli("translate", str(mod_path), "--work", str(root / "w_redir"), "--mode", "local", "--config", str(cfg), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
                self.assertEqual(r.returncode, 4, r.stderr)

            # 2) 401 -> immediate stop (code 2, no retry loop)
            with MockLocalServer(auth_error_401=True) as srv_401:
                cfg = write_config(root / "c_401.json", srv_401.base_url)
                r = run_cli("translate", str(mod_path), "--work", str(root / "w_401"), "--mode", "local", "--config", str(cfg), "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(len(srv_401.requests_log), 0)

            # 3) 429 once + response_format unsupported + finish_reason=length on batch of 4 -> shrinks to 2 and succeeds!
            batch_sizes: list[int] = []

            def length_then_ok(payload, call_no):
                user_msg = json.loads(payload["messages"][-1]["content"])
                if "Imperial City" in json.dumps(user_msg):
                    return json.dumps({"1": "Не входи.", "2": "Жди [[P0]] ч."}, ensure_ascii=False), "stop"
                targets = user_msg["targets"]
                batch_sizes.append(len(targets))
                if len(targets) > 2:
                    return '{"1": "Обрезан', "length"
                return json.dumps({k: f"Шлем {v.split()[-1]}" for k, v in targets.items()}, ensure_ascii=False), "stop"

            with MockLocalServer(handler_fn=length_then_ok, reject_response_format=True, fail_first_429=1) as srv_ok:
                cfg = write_config(root / "c_ok.json", srv_ok.base_url)
                out_ok = root / "h_ok.xml"
                r = run_cli(
                    "translate", str(mod_path), "--work", str(root / "w_ok"),
                    "--mode", "local", "--config", str(cfg), "--output", str(out_ok),
                    "--db", str(root / "no.sqlite"), "--tm", str(root / "no-tm.sqlite"),
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(out_ok.is_file())
                # First tried batch of 4 (length), then shrank to 2 + 2
                self.assertEqual(batch_sizes, [4, 2, 2])
                summary = json.loads((root / "w_ok" / "reports" / "summary.json").read_text(encoding="utf-8"))
                self.assertFalse(summary["structured_output_supported"])


if __name__ == "__main__":
    unittest.main()
