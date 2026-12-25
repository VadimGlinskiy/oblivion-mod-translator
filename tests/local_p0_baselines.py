from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "benchmarks" / "p0"


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical_sha256(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class LocalP0BaselineTests(unittest.TestCase):
    """Heavy local tests against frozen multi-megabyte P0 XML fixtures.

    Run explicitly with:
        python -m unittest tests/local_p0_baselines.py -v
    """

    def test_estimate_matches_frozen_plan_without_mutating_inputs_or_work(self) -> None:
        source_manifest = json.loads((BASELINE / "manifest.json").read_text(encoding="utf-8"))
        expected = json.loads((BASELINE / "baseline-expected.json").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            with zipfile.ZipFile(BASELINE / "shared" / "bdd-snapshot.zip") as archive:
                archive.extract("bdd.sqlite", temp)
            db_path = temp / "bdd.sqlite"
            tm_path = temp / "tm.sqlite"
            connection = sqlite3.connect(tm_path)
            connection.execute("CREATE TABLE tm (grup TEXT, champ TEXT, orig_norm TEXT, trad TEXT)")
            connection.close()
            db_before, tm_before = file_sha256(db_path), file_sha256(tm_path)
            config_path = BASELINE / "config-baseline.json"

            for dataset in source_manifest["datasets"]:
                with self.subTest(dataset=dataset["id"]):
                    source_path = BASELINE / dataset["fixture"]
                    source_before = file_sha256(source_path)
                    report_path = temp / f"{dataset['id']}-estimate.json"
                    work_dir = temp / "work-sentinel"
                    work_dir.mkdir(exist_ok=True)
                    sentinel = work_dir / "keep.txt"
                    sentinel.write_text("untouched", encoding="utf-8")
                    with contextlib.redirect_stdout(io.StringIO()):
                        eet_tool.cmd_estimate(
                            argparse.Namespace(
                                mod_xml=str(source_path),
                                config=str(config_path),
                                report=report_path,
                                db=str(db_path),
                                tm=str(tm_path),
                                chunk_words=8000,
                            )
                        )
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    frozen = expected["datasets"][dataset["id"]]
                    self.assertEqual(report["algorithm_version"], eet_tool.ESTIMATE_ALGORITHM_VERSION)
                    self.assertEqual(report["plan"]["category_counts"], frozen["plan_category_counts"])
                    self.assertEqual(report["plan"]["category_idx_sha256"], frozen["plan_category_idx_sha256"])
                    self.assertEqual(report["plan"]["context_count"], frozen["context_count"])
                    self.assertEqual(report["plan"]["context_idx_sha256"], frozen["context_idx_sha256"])
                    self.assertEqual(report["source"]["sha256"], source_before)
                    self.assertEqual(report["execution"], {"model_requests": 0, "server_contacted": False})
                    self.assertLessEqual(
                        report["tokens"]["max_request_window_tokens"],
                        report["tokens"]["context_tokens"],
                    )
                    self.assertEqual(report["cost"]["status"], "unknown")
                    self.assertEqual(report["cost"]["display"], "цена неизвестна")
                    self.assertEqual(file_sha256(source_path), source_before)
                    self.assertEqual(sentinel.read_text(encoding="utf-8"), "untouched")
                    self.assertEqual(file_sha256(db_path), db_before)
                    self.assertEqual(file_sha256(tm_path), tm_before)

    def test_prepare_matches_frozen_p0_baselines(self) -> None:
        source_manifest = json.loads((BASELINE / "manifest.json").read_text(encoding="utf-8"))
        expected = json.loads((BASELINE / "baseline-expected.json").read_text(encoding="utf-8"))
        self.assertEqual(
            expected["generated_from_eet_tool_sha256"],
            source_manifest["baseline"]["eet_tool"]["sha256"],
        )

        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            with zipfile.ZipFile(BASELINE / "shared" / "bdd-snapshot.zip") as archive:
                archive.extract("bdd.sqlite", temp)
            db_path = temp / "bdd.sqlite"

            for dataset in source_manifest["datasets"]:
                with self.subTest(dataset=dataset["id"]):
                    fixture_path = BASELINE / dataset["fixture"]
                    self.assertEqual(
                        hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
                        dataset["sha256"],
                    )
                    work = temp / dataset["id"]
                    work.mkdir()
                    with contextlib.redirect_stdout(io.StringIO()):
                        eet_tool.cmd_prepare(
                            argparse.Namespace(
                                mod_xml=str(fixture_path),
                                work=str(work),
                                db=str(db_path),
                                tm=str(temp / "missing-tm.sqlite"),
                                chunk_words=expected["settings"]["chunk_words"],
                            )
                        )

                    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
                    bdd = json.loads((work / "out" / "_bdd_auto.json").read_text(encoding="utf-8"))
                    tm = json.loads((work / "out" / "_tm_auto.json").read_text(encoding="utf-8"))
                    duplicates = json.loads((work / "dups.json").read_text(encoding="utf-8"))
                    status_issues = json.loads((work / "status_issues.json").read_text(encoding="utf-8"))

                    target_indices: set[int] = set()
                    for metadata_path in (work / "chunks").glob("*.meta.json"):
                        rows = json.loads(metadata_path.read_text(encoding="utf-8"))
                        target_indices.update(int(row["idx"]) for row in rows)
                    for books_path in (work / "chunks").glob("books_*.json"):
                        if not books_path.name.endswith("_1c_refs.json"):
                            rows = json.loads(books_path.read_text(encoding="utf-8"))
                            target_indices.update(int(row["idx"]) for row in rows)
                    for keys_path in (work / "chunks").glob("dial_*.keys.json"):
                        target_indices.update(
                            int(index)
                            for index in json.loads(keys_path.read_text(encoding="utf-8"))
                        )

                    actual = {
                        "source_xml_sha256": manifest["source_xml_sha256"],
                        "total_esps": manifest["total_esps"],
                        "bdd_auto": manifest["bdd_auto"],
                        "bdd_idx_sha256": canonical_sha256(sorted(int(index) for index in bdd)),
                        "bdd_map_sha256": canonical_sha256(bdd),
                        "tm_auto": manifest["tm_auto"],
                        "tm_map_sha256": canonical_sha256(tm),
                        "tm_skipped": manifest["tm_skipped"],
                        "deduplicated": manifest["deduplicated"],
                        "dups_map_sha256": canonical_sha256(duplicates),
                        "status_issues": manifest["status_issues"],
                        "status_issues_sha256": canonical_sha256(status_issues),
                        "chunk_plan": manifest["chunks"],
                        "chunk_plan_sha256": canonical_sha256(manifest["chunks"]),
                        "target_count": len(target_indices),
                        "target_idx_sha256": canonical_sha256(sorted(target_indices)),
                    }
                    plan = manifest["translation_plan"]
                    self.assertEqual(sum(plan["category_counts"].values()), manifest["total_esps"])
                    self.assertEqual(
                        canonical_sha256(sorted(target_indices)),
                        plan["category_idx_sha256"]["model"],
                    )
                    actual.update(
                        {
                            "plan_category_counts": plan["category_counts"],
                            "plan_category_idx_sha256": plan["category_idx_sha256"],
                            "context_count": plan["context_count"],
                            "context_idx_sha256": plan["context_idx_sha256"],
                            "required_count": len(plan["required_indices"]),
                            "required_idx_sha256": canonical_sha256(plan["required_indices"]),
                            "uncovered_count": len(plan["uncovered_fields"]),
                            "uncovered_fields_sha256": canonical_sha256(plan["uncovered_fields"]),
                        }
                    )
                    self.assertEqual(actual, expected["datasets"][dataset["id"]])


if __name__ == "__main__":
    unittest.main()
