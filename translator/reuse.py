"""Safe TM provenance, fuzzy TM hints, approved templates, and local response cache (P3.1-P3.5)."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

_NEGATION_PAT = re.compile(
    r"\b(?:no|not|never|none|nothing|nobody|neither|nor|cannot|can't|won't|don't|doesn't|didn't|isn't|aren't|wasn't|weren't|shouldn't|wouldn't|couldn't|mustn't|haven't|hasn't|hadn't)\b",
    re.I,
)
_NUM_PAT = re.compile(r'\d+(?:[.,]\d+)?')
_SPEC_PAT = re.compile(r'%%|%[-+0 #]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diuoxXfFeEgGcsp]|%[A-Za-z_][A-Za-z0-9_]*')
_WORD_PAT = re.compile(r'[A-Za-z0-9_]+')


def _now_utc() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _norm(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').strip())


# ============================================================================
# P3.1: TM provenance & repeatable migration (FR-07, T32)
# ============================================================================
def migrate_tm_provenance(db_path: Path, *, mark_legacy_trusted: bool = False) -> dict[str, int]:
    """Idempotently migrate `tm.sqlite` to include `tm_provenance` (P3.1, FR-07).

    Existing rows without provenance are recorded as `source='legacy_unverified'`
    with `verified=0` (treated as hints only in strict auto mode) unless
    `mark_legacy_trusted=True` is explicitly passed.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    migrated = 0
    try:
        with conn:
            conn.execute(
                '''
                CREATE TABLE IF NOT EXISTS tm (
                    grup TEXT,
                    champ TEXT,
                    orig_norm TEXT,
                    trad TEXT,
                    PRIMARY KEY (grup, champ, orig_norm)
                )
                '''
            )
            conn.execute(
                '''
                CREATE TABLE IF NOT EXISTS tm_provenance (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    grup TEXT NOT NULL,
                    champ TEXT NOT NULL,
                    orig_norm TEXT NOT NULL,
                    trad TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status INTEGER NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 0,
                    imported_at TEXT NOT NULL,
                    UNIQUE (grup, champ, orig_norm, trad, source)
                )
                '''
            )
            conn.execute('CREATE INDEX IF NOT EXISTS idx_tm_prov_gc ON tm_provenance(grup, champ)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_tm_prov_lookup ON tm_provenance(grup, champ, orig_norm)')

            now = _now_utc()
            legacy_verified = 1 if mark_legacy_trusted else 0
            legacy_source = 'legacy_trusted' if mark_legacy_trusted else 'legacy_unverified'
            rows = conn.execute('SELECT grup, champ, orig_norm, trad FROM tm').fetchall()
            for g, c, orig_norm, trad in rows:
                exists = conn.execute(
                    'SELECT 1 FROM tm_provenance WHERE grup=? AND champ=? AND orig_norm=? AND trad=? LIMIT 1',
                    (g, c, orig_norm, trad),
                ).fetchone()
                if exists is None:
                    conn.execute(
                        '''
                        INSERT OR IGNORE INTO tm_provenance
                            (grup, champ, orig_norm, trad, source, status, verified, imported_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ''',
                        (g, c, orig_norm, trad, legacy_source, 99 if mark_legacy_trusted else 50, legacy_verified, now),
                    )
                    migrated += 1
        total = conn.execute('SELECT COUNT(*) FROM tm_provenance').fetchone()[0]
    finally:
        conn.close()
    return {'migrated': migrated, 'total_provenance': int(total)}


def record_tm_entry(
    db_path: Path,
    *,
    grup: str,
    champ: str,
    orig_norm: str,
    trad: str,
    source: str,
    status: int,
    verified: bool,
) -> None:
    """Insert a TM record with provenance. STATUS=50 drafts are never auto-trusted."""
    migrate_tm_provenance(db_path)
    is_trusted = 1 if (verified and status != 50) else 0
    conn = sqlite3.connect(str(db_path))
    try:
        with conn:
            conn.execute(
                'INSERT OR REPLACE INTO tm (grup, champ, orig_norm, trad) VALUES (?, ?, ?, ?)',
                (grup, champ, orig_norm, trad),
            )
            conn.execute(
                '''
                INSERT OR REPLACE INTO tm_provenance
                    (grup, champ, orig_norm, trad, source, status, verified, imported_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (grup, champ, orig_norm, trad, source, int(status), is_trusted, _now_utc()),
            )
    finally:
        conn.close()


def lookup_trusted_tm_exact(
    db_path: Path,
    *,
    grup: str,
    champ: str,
    orig_norm: str,
    tm_unsafe_fn=None,
) -> dict[str, Any]:
    """Return trusted exact TM decision: `hit`, `conflict`, `unsafe`, or `miss` (FR-07, T32)."""
    if not db_path.is_file():
        return {'status': 'miss', 'translation': None, 'candidates': []}
    conn = sqlite3.connect(f'{db_path.resolve().as_uri()}?mode=ro', uri=True)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if 'tm_provenance' not in tables:
            return {'status': 'miss', 'translation': None, 'candidates': []}
        rows = conn.execute(
            '''
            SELECT trad, source, status, verified
            FROM tm_provenance
            WHERE grup=? AND champ=? AND orig_norm=? AND verified=1 AND status != 50
            ''',
            (grup, champ, orig_norm),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return {'status': 'miss', 'translation': None, 'candidates': []}

    distinct_trads = sorted({r[0] for r in rows})
    candidates = [{'trad': r[0], 'source': r[1], 'status': r[2]} for r in rows]
    if len(distinct_trads) > 1:
        return {'status': 'conflict', 'translation': None, 'candidates': candidates}

    chosen = distinct_trads[0]
    if grup == 'INFO' and champ == 'NAM1' and tm_unsafe_fn is not None and tm_unsafe_fn(chosen):
        return {'status': 'unsafe', 'translation': None, 'candidates': candidates}
    return {'status': 'hit', 'translation': chosen, 'candidates': candidates}


# ============================================================================
# P3.2: Context-aware fuzzy TM hints (FR-07, T32)
# ============================================================================
def _polarity_signature(text: str) -> tuple[int, list[str], list[str]]:
    neg_count = len(_NEGATION_PAT.findall(text))
    nums = _NUM_PAT.findall(text)
    specs = _SPEC_PAT.findall(text)
    return neg_count, nums, specs


def find_fuzzy_tm_hint(
    db_path: Path,
    *,
    grup: str,
    champ: str,
    original: str,
    threshold: float = 0.90,
    max_prefilter: int = 20,
) -> dict[str, Any] | None:
    """Return at most ONE fuzzy TM hint (never auto-applied!) when safe and >= threshold (P3.2, FR-07).

    Pre-filters up to `max_prefilter` candidates by GRUP, CHAMP, length band, and shared tokens,
    then ranks with `difflib.SequenceMatcher(autojunk=False)`. Blocks candidates whose negation
    count, numbers, or format specifiers differ.
    """
    norm_orig = _norm(original)
    if not norm_orig or not db_path.is_file():
        return None
    orig_words = {w.lower() for w in _WORD_PAT.findall(norm_orig) if len(w) >= 3}
    if not orig_words:
        return None

    conn = sqlite3.connect(f'{db_path.resolve().as_uri()}?mode=ro', uri=True)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if 'tm_provenance' in tables:
            raw_rows = conn.execute(
                'SELECT orig_norm, trad, source, verified FROM tm_provenance WHERE grup=? AND champ=?',
                (grup, champ),
            ).fetchall()
        elif 'tm' in tables:
            raw_rows = [
                (r[0], r[1], 'legacy_tm', 0)
                for r in conn.execute('SELECT orig_norm, trad FROM tm WHERE grup=? AND champ=?', (grup, champ)).fetchall()
            ]
        else:
            raw_rows = []
    finally:
        conn.close()

    orig_len = len(norm_orig)
    orig_sig = _polarity_signature(norm_orig)
    prefiltered: list[tuple[int, str, str, str, int]] = []
    for cand_orig, cand_trad, source, verified in raw_rows:
        if cand_orig == norm_orig:
            continue
        clen = len(cand_orig)
        if clen == 0 or not (0.75 <= clen / orig_len <= 1.33):
            continue
        cand_words = {w.lower() for w in _WORD_PAT.findall(cand_orig) if len(w) >= 3}
        overlap = len(orig_words & cand_words)
        if overlap == 0:
            continue
        prefiltered.append((overlap, cand_orig, cand_trad, source, int(verified)))

    prefiltered.sort(key=lambda item: (-item[0], abs(len(item[1]) - orig_len), item[1]))
    top_candidates = prefiltered[:max_prefilter]

    best: dict[str, Any] | None = None
    best_ratio = 0.0
    for _, cand_orig, cand_trad, source, verified in top_candidates:
        if _polarity_signature(cand_orig) != orig_sig:
            # Negation, number, or format specifier changed -> unsafe even as a hint
            continue
        ratio = difflib.SequenceMatcher(None, norm_orig.lower(), cand_orig.lower(), autojunk=False).ratio()
        if ratio >= threshold and ratio > best_ratio:
            best_ratio = ratio
            best = {
                'orig': cand_orig,
                'trad': cand_trad,
                'similarity': round(ratio, 4),
                'source': source,
                'verified': bool(verified),
                'auto_apply_allowed': False,
            }
    return best
