# P0 baseline input snapshots

This folder freezes the input side of P0.1 for repeatable comparisons. The three XML fixtures are byte-for-byte copies of `orig_backup.xml` files already present in local work folders. Existing translations and output maps were not copied into the fixtures.

| Fixture | Focus | Coverage |
|---|---|---|
| `fixtures/items-repeats.xml` | Repeated item strings | 590 item records; exact repeated-original groups are counted in `manifest.json` |
| `fixtures/quest-dialogue.xml` | Quests and dialogue | 601 QUST, 111 DIAL, 835 INFO records |
| `fixtures/books-formatting.xml` | Books and markup | 75 BOOK records, 19 with markup in the original text |

`manifest.json` records SHA-256 fingerprints, source paths, record counts, the current code/spec fingerprints, and the 1C database fingerprints. A frozen SQLite copy is stored in `shared/bdd-snapshot.zip`; the manifest pins the archive and verified inner database hashes. Its compressed source is also pinned. `shared/tm_snapshot.json` is the frozen empty TM snapshot because no project-level TM database was found and the existing per-work `_tm_auto.json` maps were empty.

`config-baseline.json` copies the provisional local defaults from TASK.md section 3.1. No local server or model has been selected, so this is a settings snapshot, not a measured model configuration. No translation run or model request has been made yet.

Before each comparison, verify fixture, BDD, code, and config hashes against `manifest.json`. Keep each run's outputs in a separate work directory and do not import one run's translations into another.

The XML inputs came from the user's existing local workspace. They are kept here for local testing and are not intended for redistribution.

`baseline-expected.json` freezes the current `prepare` outputs: eligible target indices, BDD/TM maps, duplicate map, status issues, and chunk plan. One documented P0 correction makes equal-frequency quest selection deterministic (lexical tie-break); this removes hash-seed-dependent dialogue chunking. The regression test checks this across multiple `PYTHONHASHSEED` values.

P0.3 shared plan: `prepare` records one primary category for every ESP, category counts/index hashes, dialogue context hashes, required indices, and unsupported-field diagnostics. `apply` refuses to publish until required and unsupported indices are present in registered outputs, even with `--force`.

Newly prepared work also gets `output_registry.json`. It binds registered result paths and their allowed indices to the manifest and original XML fingerprint. Progress reports `TODO`, `PARTIAL`, `INVALID`, `REVIEW`, or `DONE`; `DONE` requires the full key set and a clean record validation. Unregistered JSON files, conflicting translations, and cyclic duplicate links stop audit and apply. Legacy work without a registry keeps the prior file-discovery behavior.

`build-glossary` now includes `_tm_auto.json` hits. It leaves disputed source terms out of the locked glossary and writes homonym or translation diagnostics to `glossary_conflicts.json`.

P0.4 estimation can be checked against each frozen plan without creating a work folder:

```powershell
python eet_tool.py estimate .\benchmarks\p0\fixtures\books-formatting.xml --config .\benchmarks\p0\config-baseline.json --report .\estimate.json
```

`estimate` reads existing BDD and TM SQLite databases in read-only mode. If the default BDD index is absent, it creates a temporary index from the bundled gzip outside the project. It never contacts a model server. The report repeats P0.3 category and context hashes and labels tokenizer-based token, request, and price results as estimates; without configured rates it prints `цена неизвестна`.

[`baseline-a.md`](baseline-a.md) and [`baseline-a.json`](baseline-a.json) aggregate the three fixtures by category and deterministic reuse source. They report the BDD/TM/duplicate work avoided before model calls. Actual API usage and cost remain unknown because no model or tariff was selected; no savings percentage is claimed.

## R1 recalculated estimates and R5 schemas / test separation

- [`estimate-r1.md`](estimate-r1.md) and [`estimate-r1.json`](estimate-r1.json) recalculate all three fixtures with `algorithm_version = 2.0` (isolated dialogue scenes, per-request window/output reserve budgets) without modifying the frozen P0 baseline or `manifest.json`.
- Schema versions are fixed in `manifest.schema.json` (`schema_version: 1`), `output_registry.schema.json` (`schema_version: 1`), and `audit_report.schema.json` (`schema_version: "1.0"`).
- `outputs_sha256` in `audit_report.json` hashes all sorted `out/*.json` files (`<name>\0<raw_bytes>\0`) followed by `dups.json` (`dups.json\0<raw_bytes>\0`) when present; `dups_sha256` is also recorded explicitly so any edit to `dups.json` or an output map invalidates a prior audit report via `is_audit_report_current`.
- Fast synthetic unit tests run via `python -m unittest discover -s tests`. Heavy local baseline checks against the frozen P0 XML fixtures live separately in `tests/local_p0_baselines.py` (`python -m unittest tests/local_p0_baselines.py -v`). Do not update `benchmarks/p0/manifest.json` code/spec hashes on routine code or spec changes.
