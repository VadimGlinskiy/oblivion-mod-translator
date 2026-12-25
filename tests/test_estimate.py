from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sqlite3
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


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class EstimateTests(unittest.TestCase):
    def test_cost_range_uses_decimal_rates_and_cached_input_lower_bound(self) -> None:
        cost = eet_tool._estimate_cost(
            1_000_000,
            2_000_000,
            1_000_000,
            2_000_000,
            {"pricing": {"input": "2", "cached_input": "1", "output": "5"}},
        )
        self.assertEqual(cost["min_usd"], "6")
        self.assertEqual(cost["max_usd"], "14")

    def test_cli_writes_report_only_to_explicit_path_and_rejects_input_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            source = temp / "mod.xml"
            source.write_bytes(
                b'<DocumentElement><ESP><GRUP>ARMO</GRUP><ID>1</ID><EDID>Item</EDID>'
                b'<CHAMP>FULL</CHAMP><ORIGINAL>Iron helmet</ORIGINAL><TRADUIT />'
                b'<STATUS>0</STATUS></ESP></DocumentElement>'
            )
            db_path = temp / "bdd.sqlite"
            connection = sqlite3.connect(db_path)
            connection.execute("CREATE TABLE bdd (grup TEXT, champ TEXT, edid TEXT, orig_norm TEXT, trad TEXT)")
            connection.close()
            report_path = temp / "estimate.json"
            completed = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "eet_tool.py"),
                    "estimate",
                    str(source),
                    "--db",
                    str(db_path),
                    "--tm",
                    str(temp / "missing-tm.sqlite"),
                    "--report",
                    str(report_path),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["categories"]["model"]["records"], 1)
            self.assertEqual(report["execution"]["model_requests"], 0)
            self.assertGreater(report["tokens"]["input_capacity_per_request"], 0)

            before = source.read_bytes()
            rejected = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "eet_tool.py"),
                    "estimate",
                    str(source),
                    "--db",
                    str(db_path),
                    "--report",
                    str(source),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(rejected.returncode, 0)
            self.assertEqual(source.read_bytes(), before)

    def test_invalid_capacity_is_rejected_before_report_write(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            source = temp / "mod.xml"
            source.write_text("<DocumentElement />", encoding="utf-8")
            config = temp / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "profiles": {"local": {"context_tokens": 1000, "max_output_tokens": 900}},
                        "batch": {"reserve_tokens": 200, "max_rows": 32},
                    }
                ),
                encoding="utf-8",
            )
            report_path = temp / "report.json"
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    eet_tool.cmd_estimate(
                        argparse.Namespace(
                            mod_xml=str(source), config=str(config), report=report_path,
                            db=str(temp / "missing-bdd.sqlite"), tm=str(temp / "missing-tm.sqlite"),
                            chunk_words=8000,
                        )
                    )
            self.assertFalse(report_path.exists())


if __name__ == "__main__":
    unittest.main()
