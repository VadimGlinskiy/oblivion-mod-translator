---
name: oblivion-mod-translate
description: Translate TES IV: Oblivion mod XML files (ESP-ESM Translator) from English to literary 1C-canon Russian using the token-efficient `eet_tool.py` toolkit (SQLite 1C BDD index, compact chunking, per-chunk micro-glossaries, translation memory, full cp1251/gender/HTML QA audit, byte-preserving XML write). Use whenever the user asks to translate an Oblivion mod `.xml` file.
---

# Oblivion Mod Translation Workflow (1C Canon + `eet_tool.py`)

Use `D:\Projects\oblivion-mod-translator\eet_tool.py` (run via `code-slicer` `run_sandbox` or shell) for ALL mechanical steps: XML validation, 1C BDD matching, deduplication, compact chunking, per-chunk micro-glossary slicing, translation memory, QA auditing, and byte-preserving XML writing. Spend LLM tokens ONLY on literary translation.

## 1. Non-Negotiable Style & Technical Rules (1C Oblivion)
1. **1C Lore Canon:** Always verify vanilla names, locations, factions, ranks, spells, books, and items against `D:\Projects\oblivion-mod-translator\data\bdd.sqlite` via `eet_tool.py lookup <term>` (e.g., *Защитник Сиродила*, *Университет волшебства*, *Земное кольцо*, *Наручи Кванг Ляо*, *компания "Черный лес"*, *дэйдра/дэйдрический*, *айлейдский*).
2. **1C Font Glyph Safety (`cp1251`):**
   - **FORBIDDEN:** `ё`, `Ё`, `«`, `»`, `—`, `–`, `…`, curly quotes `“”‘’`.
   - **ALLOWED ONLY:** `е`, `Е`, `"`, `-` (` - ` for dash), `...`. Zero spaces before `!` or `?`.
3. **Addressing the Player:** Always **«ты»** in dialogues (`INFO.NAM1`, `DIAL.FULL`; use «вы» ONLY for genuine plural). In system `MessageBox`/`Message` (`SCPT.SCDA`), standard 1C «вы» or impersonal phrasing is fine.
4. **Strictly Gender-Neutral Player:** Never assume male or female player! Zero masculine/feminine past-tense verbs or gendered adjectives referring to the player in `QUST.CNAM`, `DIAL.FULL`, or `INFO.NAM1`. For shared multi-gender NPC lines, keep speaker forms gender-neutral too.
5. **Literary Quality:** Natural Russian matching each NPC's race, role, personality, and `EmotionType`. Translate poems/ballads in meter and rhyme; localize wordplay/puzzles; preserve all book HTML tags (`<br>`, `<font>`, `<DIV>`, `<IMG>`) 1-to-1 and format specifiers (`%s`, `%d`).

## 2. Standard Pipeline
Run commands with `TOOL="D:\Projects\oblivion-mod-translator\eet_tool.py"`.

### Step A — Prepare & Validate
```powershell
python $TOOL prepare "<path_to_mod.xml>" --work "D:\Projects\oblivion-mod-translator\work\<ModName>"
```
- If `prepare` reports a truncated/malformed XML, stop and ask the user to re-export from ESP-ESM Translator.
- Check `work/<ModName>/status_issues.json` (contains ALL `STATUS=80` fuzzy matches plus any broken `STATUS=98/99` lines like French ` !`/` ?`, empty `TRADUIT`, `BegrьЯung`) and save reviewed/fixed entries to `work/<ModName>/out/status_fixes.json`. Do NOT auto-promote `STATUS=98` to green (`99`).
- Optional translation memory: `--tm <path>` (defaults to `data/tm.sqlite` when that file exists). Matches are written to `out/_tm_auto.json`, never mixed with `_bdd_auto.json`. Import previous translations with `tm-import <mod.xml> [--db data/tm.sqlite] [--min-status 50]`.

### Step B — Translate Entities First & Lock Glossary
- Translate `chunks/ent_*.txt` -> save `{ "<idx>": "<Russian>" }` to `out/ent_*.json`.
- Run:
```powershell
python $TOOL build-glossary --work "D:\Projects\oblivion-mod-translator\work\<ModName>"
```

### Step C — Translate Scripts, Quests (with Plot Summary), Books, and Dialogues
- Generate every per-chunk micro-glossary in one go (one BDD load for all chunks):
```powershell
python $TOOL slice-all --work "D:\Projects\oblivion-mod-translator\work\<ModName>"
```
- Translate `scripts.txt`, `quests.txt`, `books_XX.json` and `dial_XX.txt`.
- `dial_*.txt` is compact: `## QUEST:` appears once, FormIDs/`(mod)` suffixes are stripped, metadata is `Name | F | Race | Anger`, multi-speaker lines are `MULTI (N NPC)`, and `SCTX:` is kept only when it carries real logic. Speaker identity is bound by `[idx]` to `orig_backup.xml`.
- Preferred output: write `out/<chunk>.json` directly (no extra tool call).
- If the answer is plain text (`[idx] Translation`; continuation lines without `[idx]` belong to the previous entry), ingest one file:
```powershell
python $TOOL ingest --work "<work>" --chunk dial_01 --in "answer_01.txt"
```
  or a whole answers folder in one call:
```powershell
python $TOOL ingest-all --work "<work>" --in-dir "answers"
```
- For a large mod (>15k words), translate chunks in parallel using subagents (max 4-6 concurrent), giving each worker ONLY its chunk, its micro-glossary, the PLOT_SUMMARY and these rules.
- Write `work/<ModName>/PLOT_SUMMARY.md` (~50-80 lines) from the quest chunk so dialogue translators have full story context.

### Step D — Audit & Write Final XML
```powershell
python $TOOL audit "<path_to_mod.xml>" --work "D:\Projects\oblivion-mod-translator\work\<ModName>"
python $TOOL apply "<path_to_mod.xml>" --work "D:\Projects\oblivion-mod-translator\work\<ModName>" --fix
```
- `apply --fix` runs the deterministic cleanup, the audit and the byte-preserving write in one call. `fix` can also be run separately.
- Fix every real issue reported by `audit` (0 missing, 0 forbidden glyphs, 0 `cp1251` errors, 0 space-before-punctuation, exact book HTML tags, zero singular «вы» or gendered player lines).
- Review the WARN blocks: glossary drift, book/quest title mismatches, long INFO lines, and player-gender suspects. WARNs do not block `apply`, but each one must be judged.
- `apply` backs up the original, writes translations byte-preservingly (keeping BOM, CRLF, untouched tags), and sets `<STATUS>50</STATUS>` (**under review / «На проверке» — NEVER green `<STATUS>99</STATUS>`!**) so the user can review lines in ESP-ESM Translator before confirming. It then verifies post-write XML integrity.
- `dial_allow.json` in the work folder lists internal empty dialogue topics that should not count as missing.

## 3. Re-indexing 1C BDD (only if BDD XML changes)
The 1C database is bundled at `D:\Projects\oblivion-mod-translator\data\BDD_Oblivion_Eng-Rus.xml.gz` and auto-indexes into `data\bdd.sqlite` on first run. To use a different BDD XML/GZ:
```powershell
python $TOOL index-bdd --bdd "<path_to_BDD.xml_or_xml.gz>"
```

## 4. Tests
```powershell
python -m unittest discover -s tests -v
```
