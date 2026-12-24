---
name: oblivion-mod-translate
description: "Translate TES IV: Oblivion mod XML files (ESP-ESM Translator) from English to literary 1C-canon Russian using the token-efficient `eet_tool.py` toolkit (SQLite 1C BDD index, compact chunking, per-chunk micro-glossaries, full cp1251/gender/HTML QA audit, byte-preserving XML write). Use whenever the user asks to translate an Oblivion mod `.xml` file."
---

# Oblivion Mod Translation Workflow (1C Canon + `eet_tool.py`)

Use `$REPO\eet_tool.py` (run via `code-slicer` `run_sandbox` or shell) for translator-specific mechanical steps: XML validation, 1C BDD matching, deduplication, compact chunking, per-chunk micro-glossary slicing, Oblivion audit rules, and byte-preserving XML writing. The independent `mod-translation-qa` project owns general technical, spelling, grammar, morphology and terminology analysis; do not copy those analyzers into this translator. Spend LLM tokens ONLY on literary translation.

## 1. Non-Negotiable Style & Technical Rules (1C Oblivion)
1. **1C Lore Canon:** Always verify vanilla names, locations, factions, ranks, spells, books, and items against `$REPO\data\bdd.sqlite` via `eet_tool.py lookup <term>` (e.g., *Защитник Сиродила*, *Университет волшебства*, *Земное кольцо*, *Наручи Кванг Ляо*, *компания "Черный лес"*, *дэйдра/дэйдрический*, *айлейдский*).
2. **1C Font Glyph Safety (`cp1251`):**
   - **FORBIDDEN:** `ё`, `Ё`, `«`, `»`, `—`, `–`, `…`, curly quotes `“”‘’`.
   - **ALLOWED ONLY:** `е`, `Е`, `"`, `-` (` - ` for dash), `...`. Zero spaces before `!` or `?`.
3. **Addressing the Player:** Always **«ты»** in dialogues (`INFO.NAM1`, `DIAL.FULL`; use «вы» ONLY for genuine plural). In system `MessageBox`/`Message` (`SCPT.SCDA`), standard 1C «вы» or impersonal phrasing is fine.
4. **Strictly Gender-Neutral Player:** Never assume male or female player! Zero masculine/feminine past-tense verbs or gendered adjectives referring to the player in `QUST.CNAM`, `DIAL.FULL`, or `INFO.NAM1`. For shared multi-gender NPC lines, keep speaker forms gender-neutral too.
5. **Literary Quality:** Natural Russian matching each NPC's race, role, personality, and `EmotionType`. Translate poems/ballads in meter and rhyme; localize wordplay/puzzles; preserve all book HTML tags (`<br>`, `<font>`, `<DIV>`, `<IMG>`) 1-to-1 and format specifiers (`%s`, `%d`). The sole automated owner of format-specifier parity (`%s`, `%d`, positional formats and game placeholders) is `modqa`'s `technical` analyzer. `eet_tool audit` intentionally does not repeat that check; run the independent QA workflow after translation.

## 2. Standard Pipeline
```powershell
# Use the folder next to this SKILL.md if cloned into the skills dir, otherwise your clone path:
$REPO = "D:\Projects\oblivion-mod-translator"
$TOOL = "$REPO\eet_tool.py"
```

### Step A — Prepare & Validate
```powershell
python $TOOL prepare "<path_to_mod.xml>" --work "$REPO\work\<ModName>"
```
- `prepare` automatically reuses `data/tm.sqlite` (if present; or pass `--tm <path>`), skipping `INFO.NAM1` lines with gendered forms. After reviewing a finished mod XML, you can grow it with `python $TOOL tm-import "<mod.xml>"`.
- If `prepare` reports a truncated/malformed XML, stop and ask the user to re-export from ESP-ESM Translator.
- **Resuming:** progress persists in `work/<ModName>/out/*.json`. If `prepare` marks chunks `[DONE]`, skip them and translate only `[TODO]` chunks (reuse existing `glossary.json` / `*_glossary.md` once all `ent_*` are `[DONE]`).
- Check `work/<ModName>/status_issues.json` (contains ALL `STATUS=80` fuzzy matches plus any broken `STATUS=98/99` lines like French ` !`/` ?`, empty `TRADUIT`, `BegrьЯung`) and save reviewed/fixed entries to `work/<ModName>/out/status_fixes.json`. Do NOT auto-promote `STATUS=98` to green (`99`).
- `manifest.json` pins `orig_backup.xml` with `source_xml_sha256`; old manifests remain usable and are upgraded on apply.

### Step B — Translate Entities First & Lock Glossary
- Translate `chunks/ent_*.txt` -> save `{ "<idx>": "<Russian>" }` to `out/ent_*.json` (batch any `lookup` queries into a single call: `lookup "t1" "t2" ...`).
- Run:
```powershell
python $TOOL build-glossary --work "$REPO\work\<ModName>"
```

### Step C — Translate Scripts, Quests (with Plot Summary), Books, and Dialogues
- Generate tiny **per-chunk micro-glossaries** for all non-entity chunks in one call (saves 80-90% glossary tokens!):
```powershell
python $TOOL slice-all --work "$REPO\work\<ModName>"
```
- Translate `quests.txt` -> `out/quests.json` AND write a short `work/<ModName>/PLOT_SUMMARY.md` (~50-80 lines) so dialogue translators have full story context.
- Small/medium mods (`<= ~1,000` entries): translate each chunk directly in one session (`scripts`, `books_*`, `dial_*`). Large mods (`> ~1,000` entries): translate chunks in isolated contexts/subagents (verify `out/<chunk>.json` exists on disk after each!) so context never balloons `Cache read`. For each chunk, use ONLY:
  1. `chunks/<name>_glossary.md` (micro-glossary, NOT the full glossary!)
  2. `PLOT_SUMMARY.md` (for dialogues)
  3. `chunks/<name>.txt` (or `.json` for books; if a book has `1c_ref`, also read `chunks/<name>_1c_refs.json` and reuse the 1C translation, adapting only tags/edits)
  4. Strict rules from Section 1 (keep player gender neutral on the **first pass** to avoid `audit` rework!); output JSON `{ "<idx>": "<Russian>" }` to `out/<name>.json` (for dialogues, translate ONLY non-`[CTX]` lines matching `chunks/<name>.keys.json`). Keep each chunk lean: **1 read -> 1 JSON write -> 1 check** (no per-paragraph edit/check loops).

### Step D — Audit & Write Final XML
```powershell
python $TOOL audit "<path_to_mod.xml>" --work "$REPO\work\<ModName>" --report "$REPO\work\<ModName>\audit_report.json"
python $TOOL apply "<path_to_mod.xml>" --work "$REPO\work\<ModName>"
```
- `audit --report` writes a complete `audit_report.json`; it exits `2` when blocking findings remain. Its schema is [`audit_report.schema.json`](audit_report.schema.json).
- `apply` runs `audit` automatically, backs up the original, writes translations byte-preservingly (keeping BOM, CRLF, untouched tags), and sets `<STATUS>50</STATUS>` (**under review / «На проверке» — NEVER green `<STATUS>99</STATUS>`!**). `apply --status 99` is rejected even with `--force`. It then verifies post-write XML integrity and records `applied_xml_sha256` in the manifest.
- Fix every real issue reported by `audit` (0 missing, 0 forbidden glyphs, 0 `cp1251` errors, 0 space-before-punctuation, exact book HTML tags, zero singular «вы» or gendered player lines) and re-run `apply`. Do NOT spawn separate fix-workers for heuristic `vy`/`gender` warnings — spot-fix only real issues in one pass.

## 3. Independent post-translation QA

After the translator-specific audit, the separate `mod-translation-qa` project can inspect the whole translator work folder. It uses a final XML only when its hash matches `manifest.json`; otherwise it checks `orig_backup.xml` overlaid with the current `out/*.json` and `dups.json`.

```powershell
modqa check "$REPO\work\<ModName>" --profile oblivion --report json --output "$REPO\work\<ModName>\qa_report.json"
modqa check "$REPO\work\<ModName>" --profile oblivion --report html --output "$REPO\work\<ModName>\qa_report.html"
```

`modqa` imports a current `audit_report.json` and skips findings already covered by its own analyzers. If its `source_xml_sha256` or `outputs_sha256` is stale, it ignores that report and uses the current XML/JSON inputs. Format-specifier parity (`%s`, `%d`, positional formats and game placeholders) is checked only by `modqa`'s `technical` analyzer. QA does not modify translator files or promote statuses.

## 4. Session Discipline (save cache read)
- Chain `build-glossary; slice-all` in one command, do NOT re-read finished `out/*.json` files, and call `apply` directly instead of running a separate `audit` first.

## 5. Re-indexing 1C BDD (only if BDD XML changes)
The 1C database is bundled at `$REPO\data\BDD_Oblivion_Eng-Rus.xml.gz` and auto-indexes into `data\bdd.sqlite` on first run. To use a different BDD XML/GZ:
```powershell
python $TOOL index-bdd --bdd "<path_to_BDD.xml_or_xml.gz>"
```
