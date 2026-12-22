#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eet_tool.py — Token-efficient localization toolkit for TES4: Oblivion mods (ESP-ESM Translator XML).

Commands:
  index-bdd [--bdd PATH] [--db PATH]        Index 1C BDD XML into fast SQLite DB.
  lookup <query> [...] [--db PATH]          Instant 1C canon lookup in bdd.sqlite.
  prepare <mod.xml> --work <dir>            Validate XML, auto-match 1C BDD, deduplicate, emit compact chunks.
  build-glossary --work <dir>               Compile locked glossary.json & GLOSSARY.md from entity outputs.
  slice-glossary --work <dir> --chunk NAME  Emit micro-glossary with ONLY terms appearing in the given chunk.
  audit <mod.xml> --work <dir>              Run full QA audit (coverage, cp1251, 1C glyphs, HTML tags, gender).
  apply <mod.xml> --work <dir>              Safely write translations into XML (preserving BOM/CRLF/tags).
"""

import argparse
import gzip
import json
import re
import shutil
import sqlite3
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

REPO_DIR = Path(__file__).resolve().parent
BUNDLED_BDD_GZ = REPO_DIR / 'data' / 'BDD_Oblivion_Eng-Rus.xml.gz'
DEFAULT_BDD = BUNDLED_BDD_GZ if BUNDLED_BDD_GZ.exists() else Path(r'D:\Projects\ESP\BDD\BDD_Oblivion_Eng-Rus.xml')
DEFAULT_DB = REPO_DIR / 'data' / 'bdd.sqlite'

FORBIDDEN_GLYPHS = set('ёЁ«»—–…“”‘’')
ENTITY_GROUPS = {
    'NPC_', 'CELL', 'WRLD', 'REGN', 'CREA', 'FACT', 'CLAS', 'RACE',
    'ACTI', 'CONT', 'DOOR', 'FURN', 'REFR', 'KEYM', 'ARMO', 'CLOT',
    'WEAP', 'AMMO', 'SPEL', 'MISC', 'ALCH', 'FLOR', 'INGR', 'EYES',
    'LIGH', 'GMST', 'LSCR',
}
INTERNAL_EMPTY_DIALS = {
    'HELLO', 'GOODBYE', 'GREETING', 'ServiceRefusal', 'Question',
    'Assault', 'BarterBuyItem', 'BarterFail', 'BarterSellItem',
    'ChorrolNQDQuestionResponses', 'ChorrolNQDResponses',
}
TAG_PAT = re.compile(r'<[^>]+>')


def norm_text(s: str) -> str:
    return re.sub(r'\s+', ' ', (s or '').strip())


def has_forbidden(s: str) -> list:
    return [ch for ch in s if ch in FORBIDDEN_GLYPHS]


def strip_noisy_comm(comm: str) -> str:
    """Drop noisy Audio/Meshes lines from COMMENTAIRE to save tokens while preserving Sex/Race/Quest/Emotion/NPC."""
    if not comm:
        return ''
    kept = []
    for line in comm.splitlines():
        l = line.strip()
        if not l:
            continue
        if l.startswith(('Audio :', 'Meshes :')):
            continue
        kept.append(l)
    return ' | '.join(kept)


_FORMID_BRACKET = re.compile(r'\s*\[[0-9A-Fa-f]{8}\]')
_FORMID_PAREN = re.compile(r'\(\[[0-9A-Fa-f]{8}\]')
_COMM_SUFFIX = re.compile(r'\s*\((?:mod|file)\)\s*', re.I)
_SCTX_KEEP = re.compile(r'(?i)(setstage|addtopic|additem|removeitem|moddisposition|setav|forcegreet|messagebox|\bsay\b|disposition|reward|gold)')


def _clean_comm_value(v: str) -> str:
    v = _FORMID_BRACKET.sub('', v or '')
    v = _FORMID_PAREN.sub('(', v)
    v = _COMM_SUFFIX.sub('', v)
    return re.sub(r'\s+', ' ', v).strip(' ()')


def _parse_comm(comm: str) -> dict:
    d = {}
    for part in (comm or '').split(' | '):
        if ' : ' in part:
            k, v = part.split(' : ', 1)
        elif ':' in part:
            k, v = part.split(':', 1)
        else:
            continue
        d.setdefault(k.strip(), []).append(v.strip())
    return d


def _short_quest(q: str) -> str:
    q = q or ''
    q = re.sub(r'\(\[[0-9A-Fa-f]{8}\]\s*([^)]*)\)', r'\1', q)
    q = _FORMID_BRACKET.sub('', q)
    return re.sub(r'\s+', ' ', q).strip(' ()')


def _compact_meta(comm: str, header_quest: str = '') -> str:
    """Compress COMMENTAIRE to `Name | F | Race | Anger` (FormID and Quest dropped)."""
    d = _parse_comm(comm)
    bits = []
    npcs = [_clean_comm_value(x) for x in d.get('NPC', [])]
    npcs = [x for x in npcs if x]
    if len(npcs) == 1:
        bits.append(npcs[0])
    elif len(npcs) > 1:
        bits.append('MULTI (%d NPC)' % len(npcs))
    sex = (d.get('Sex') or [''])[0]
    sx = {'Мужчина': 'M', 'Женщина': 'F', 'Male': 'M', 'Female': 'F'}.get(sex)
    if sx:
        bits.append(sx)
    race = (d.get('Race') or [''])[0]
    if race:
        bits.append(race)
    emo = (d.get('EmotionType') or [''])[0]
    if emo:
        bits.append(emo)
    q = _short_quest((d.get('Quest') or [''])[0])
    if q and q != _short_quest(header_quest):
        bits.append('Q:' + q)
    return ' | '.join(bits)


def _meaningful_sctx(sctx: str) -> str:
    if not sctx:
        return ''
    lines = [l.strip() for l in re.split(r'\s*;\s*', sctx) if l.strip()]
    keep = [l for l in lines if _SCTX_KEEP.search(l)]
    return ' ; '.join(keep)[:120]


# ============================================================================
# 1. index-bdd
# ============================================================================
def _index_bdd_file(bdd_path: Path, db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE bdd (
            grup TEXT,
            champ TEXT,
            edid TEXT,
            orig TEXT,
            orig_norm TEXT,
            orig_lower TEXT,
            trad TEXT
        )
    ''')

    batch = []
    total = 0
    opener = gzip.open if bdd_path.suffix.lower() == '.gz' else open
    with opener(str(bdd_path), 'rb') as fh:
        for _, elem in ET.iterparse(fh, events=('end',)):
            if elem.tag == 'BDD':
                g = elem.findtext('GRUP') or ''
                c = elem.findtext('CHAMP') or ''
                ed = elem.findtext('EDID') or ''
                o = elem.findtext('ORIGINAL') or ''
                t = elem.findtext('TRADUIT') or ''
                on = norm_text(o)
                if on and t.strip() and o.strip() != t.strip():
                    batch.append((g, c, ed, o, on, on.lower(), t))
                    total += 1
                    if len(batch) >= 5000:
                        cur.executemany('INSERT INTO bdd VALUES (?,?,?,?,?,?,?)', batch)
                        batch.clear()
                elem.clear()
    if batch:
        cur.executemany('INSERT INTO bdd VALUES (?,?,?,?,?,?,?)', batch)

    cur.execute('CREATE INDEX idx_exact ON bdd(grup, champ, edid, orig_norm)')
    cur.execute('CREATE INDEX idx_gcn ON bdd(grup, champ, orig_norm)')
    cur.execute('CREATE INDEX idx_lower ON bdd(orig_lower)')
    conn.commit()
    conn.close()
    print(f'Indexed {total:,} 1C BDD entries -> {db_path} ({db_path.stat().st_size:,} bytes)')


def _ensure_db(db_path: Path):
    if db_path.exists():
        return
    if db_path.resolve() == DEFAULT_DB.resolve() and BUNDLED_BDD_GZ.exists():
        print(f'First run: building {db_path} from bundled {BUNDLED_BDD_GZ.name}...')
        _index_bdd_file(BUNDLED_BDD_GZ, db_path)


def cmd_index_bdd(args):
    _index_bdd_file(Path(args.bdd), Path(args.db))


# ============================================================================
# 2. lookup
# ============================================================================
def cmd_lookup(args):
    db_path = Path(args.db)
    _ensure_db(db_path)
    if not db_path.exists():
        sys.exit(f'BDD SQLite not found: {db_path}. Run `index-bdd` first.')
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    for q in args.queries:
        ql = norm_text(q).lower()
        rows = cur.execute(
            'SELECT DISTINCT grup, champ, orig_norm, trad FROM bdd WHERE orig_lower = ? LIMIT 8',
            (ql,)
        ).fetchall()
        if not rows:
            rows = cur.execute(
                'SELECT DISTINCT grup, champ, orig_norm, trad FROM bdd WHERE orig_lower LIKE ? AND length(orig_norm) < 70 LIMIT 8',
                (f'%{ql}%',)
            ).fetchall()
        print(f'=== {q} ===')
        if not rows:
            print('  (no match)')
        for g, c, o, t in rows:
            print(f'  [{g}.{c}] {o} -> {t[:120]}')
    conn.close()


# ============================================================================
# 3. prepare
# ============================================================================
_BDD_CACHE = {}


def _load_bdd_dicts(db_path: Path, need=('exact', 'gcn', 'terms')):
    """Load (and memoize) the 1C lookup maps from bdd.sqlite.

    `need` limits which maps are built: prepare only needs exact/gcn,
    slice-glossary only needs terms.
    """
    _ensure_db(db_path)
    if not db_path.exists():
        return {}, {}, {}
    mtime = db_path.stat().st_mtime
    cache_key = (str(db_path.resolve()), mtime, tuple(sorted(need)))
    if cache_key in _BDD_CACHE:
        return _BDD_CACHE[cache_key]

    exact, gcn, term_map = {}, {}, {}
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    for g, c, ed, on, trad in cur.execute('SELECT grup, champ, edid, orig_norm, trad FROM bdd'):
        if has_forbidden(trad):
            continue
        if 'exact' in need:
            exact.setdefault((g, c, ed, on), trad)
        if 'gcn' in need:
            gcn.setdefault((g, c, on), trad)
        if 'terms' in need and g in ('NPC_', 'CELL', 'WRLD', 'REGN', 'FACT', 'BOOK', 'WEAP', 'ARMO', 'CLOT', 'SPEL', 'ALCH', 'CREA', 'QUST') and c in ('FULL', 'RDMP'):
            if 3 <= len(on) <= 55:
                term_map.setdefault(on.lower(), (on, trad.replace('~', ''), g))
    conn.close()
    result = (exact, gcn, term_map)
    _BDD_CACHE[cache_key] = result
    return result


def cmd_prepare(args):
    mod_path = Path(args.mod_xml)
    work_dir = Path(args.work)
    chunks_dir = work_dir / 'chunks'
    out_dir = work_dir / 'out'
    chunks_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Backup original
    backup = work_dir / 'orig_backup.xml'
    if not backup.exists():
        shutil.copy2(mod_path, backup)

    raw = backup.read_bytes()
    has_bom = raw.startswith(b'\xef\xbb\xbf')
    has_crlf = b'\r\n' in raw
    try:
        esps = ET.parse(backup).getroot().findall('ESP')
    except ET.ParseError as ex:
        sys.exit(f'ERROR: XML is truncated or malformed! ({ex}) Re-export from ESP-ESM Translator.')

    bdd_exact, bdd_gcn, _ = _load_bdd_dicts(Path(args.db), need=('exact', 'gcn'))
    tm_path = Path(args.tm) if getattr(args, 'tm', None) else REPO_DIR / 'data' / 'tm.sqlite'
    tm = _load_tm(tm_path)
    tm_auto, tm_skipped = {}, 0

    # Build title lookup maps for QUST and BOOK
    q_titles = {e.findtext('ID'): (e.findtext('ORIGINAL') or '') for e in esps if e.findtext('GRUP') == 'QUST' and e.findtext('CHAMP') == 'FULL'}
    b_titles = {e.findtext('ID'): (e.findtext('ORIGINAL') or '') for e in esps if e.findtext('GRUP') == 'BOOK' and e.findtext('CHAMP') == 'FULL'}

    bdd_auto = {}
    status_issues = []
    ent_items, scpt_items, qcnam_items, book_items = [], [], [], []
    seen_books = {}
    seen_info = {}
    dups_map = {}  # dup_idx -> primary_idx

    # First pass: entities, scripts, quests, books, and STATUS=80/98/99 issues
    for i, e in enumerate(esps):
        g, c, s = e.findtext('GRUP') or '', e.findtext('CHAMP') or '', e.findtext('STATUS') or ''
        ed = e.findtext('EDID') or ''
        o = e.findtext('ORIGINAL') or ''
        t = e.findtext('TRADUIT') or ''
        on = norm_text(o)

        if s in ('80', '98', '99'):
            bad = (
                s == '80'
                or (not t.strip() and not (g == 'DIAL' and c == 'FULL' and ed in INTERNAL_EMPTY_DIALS))
                or (' !' in t or ' ?' in t or 'Begr' in t)
                or bool(has_forbidden(t))
            )
            if bad:
                status_issues.append({
                    'idx': i, 'status': s, 'grup': g, 'champ': c, 'edid': ed,
                    'orig': o, 'trad': t, 'comm': strip_noisy_comm(e.findtext('COMMENTAIRE') or '')
                })
            continue

        if s != '0' or g == 'TES4' or (g in ('SCPT', 'QUST', 'INFO') and c == 'SCTX'):
            continue

        # Try exact 1C BDD auto-match for vanilla entities & books
        hit = bdd_exact.get((g, c, ed, on))
        if not hit and (g in ('CELL', 'WRLD', 'FACT', 'NPC_', 'CREA', 'BOOK') and c in ('FULL', 'DESC')):
            hit = bdd_gcn.get((g, c, on))
        if hit:
            bdd_auto[str(i)] = hit
            continue

        # Then the local cross-mod translation memory (exact grup/champ/normalized text).
        tm_hit = tm.get((g, c, on)) if tm else None
        if tm_hit:
            # An INFO line is reusable only if it has no PC/speaker gender forms.
            if g == 'INFO' and c == 'NAM1' and _tm_unsafe(tm_hit):
                tm_skipped += 1
            else:
                tm_auto[str(i)] = tm_hit
                continue

        comm_clean = strip_noisy_comm(e.findtext('COMMENTAIRE') or '')
        if g in ENTITY_GROUPS or (g in ('BOOK', 'QUST') and c == 'FULL'):
            ent_items.append({'idx': i, 'grup': g, 'champ': c, 'edid': ed, 'orig': o, 'comm': comm_clean})
        elif g in ('SCPT', 'QUST') and c == 'SCDA':
            scpt_items.append({'idx': i, 'grup': g, 'champ': c, 'edid': ed, 'orig': o, 'comm': comm_clean})
        elif g == 'QUST' and c == 'CNAM':
            qcnam_items.append({'idx': i, 'edid': ed, 'quest_title': q_titles.get(e.findtext('ID'), ''), 'orig': o, 'comm': comm_clean})
        elif g == 'BOOK' and c == 'DESC':
            if on in seen_books:
                dups_map[str(i)] = str(seen_books[on])
            else:
                seen_books[on] = i
                book_items.append({'idx': i, 'edid': ed, 'title': b_titles.get(e.findtext('ID'), ''), 'words': len(o.split()), 'orig': o})

    # Second pass: dialogues grouped by Quest, with exact INFO deduplication (same text + same speaker gender/type)
    dial_units, cur_entries = [], []
    for i, e in enumerate(esps):
        g, c, s = e.findtext('GRUP') or '', e.findtext('CHAMP') or '', e.findtext('STATUS') or ''
        ed = e.findtext('EDID') or ''
        o = e.findtext('ORIGINAL') or ''
        if g == 'DIAL' and c == 'FULL':
            if cur_entries and any(x['translate'] for x in cur_entries):
                qs = [x['quest'] for x in cur_entries if x.get('quest')]
                dom_q = max(set(qs), key=qs.count) if qs else '(General)'
                w = sum(len(x['orig'].split()) for x in cur_entries if x['translate'])
                dial_units.append({'quest': dom_q, 'entries': cur_entries, 'words': w})
            cur_entries = [{
                'idx': i, 'grup': 'DIAL', 'edid': ed, 'orig': o,
                'trad': e.findtext('TRADUIT') or '', 'translate': (s == '0' and str(i) not in bdd_auto), 'quest': ''
            }]
        elif g == 'INFO' and c == 'NAM1':
            comm_clean = strip_noisy_comm(e.findtext('COMMENTAIRE') or '')
            mq = re.search(r'Quest : ([^|]+)', comm_clean)
            q = mq.group(1).strip() if mq else ''
            need_tr = (s == '0' and str(i) not in bdd_auto)
            if need_tr:
                # Deduplicate identical INFO lines spoken by the exact same NPC
                mnpc = re.search(r'NPC : ([^|]+)', comm_clean)
                spk = mnpc.group(1).strip() if mnpc else ''
                dedup_key = (spk, norm_text(o))
                if spk and len(o) > 25 and dedup_key in seen_info:
                    dups_map[str(i)] = str(seen_info[dedup_key])
                    need_tr = False
                elif spk and len(o) > 25:
                    seen_info[dedup_key] = i
            cur_entries.append({
                'idx': i, 'grup': 'INFO', 'id': e.findtext('ID'), 'edid': ed,
                'index': e.findtext('INDEX'), 'orig': o, 'trad': e.findtext('TRADUIT') or '',
                'translate': need_tr, 'comm': comm_clean, 'quest': q
            })
        elif g == 'INFO' and c == 'SCTX' and cur_entries:
            txt = (e.findtext('ORIGINAL') or '').strip()
            if txt:
                cur_entries[-1]['sctx'] = ' ; '.join(l.strip() for l in txt.splitlines() if l.strip() and not l.strip().startswith(';'))[:120]

    if cur_entries and any(x['translate'] for x in cur_entries):
        qs = [x['quest'] for x in cur_entries if x.get('quest')]
        dom_q = max(set(qs), key=qs.count) if qs else '(General)'
        w = sum(len(x['orig'].split()) for x in cur_entries if x['translate'])
        dial_units.append({'quest': dom_q, 'entries': cur_entries, 'words': w})

    # Split huge DIALs (GREETING/HELLO) by quest
    expanded = []
    for u in dial_units:
        if u['words'] > args.chunk_words:
            hdr = u['entries'][0]
            by_q = defaultdict(list)
            for x in u['entries'][1:]:
                by_q[x.get('quest') or '(General)'].append(x)
            first = True
            for qk, elist in sorted(by_q.items()):
                h = dict(hdr)
                if not first:
                    h['translate'] = False
                first = False
                sub = [h] + elist
                w = sum(len(x['orig'].split()) for x in sub if x['translate'])
                if any(x['translate'] for x in sub):
                    expanded.append({'quest': qk, 'entries': sub, 'words': w})
        else:
            expanded.append(u)
    expanded.sort(key=lambda x: x['quest'])

    # Save metadata & auto-matched files
    (out_dir / '_bdd_auto.json').write_text(json.dumps(bdd_auto, ensure_ascii=False, indent=2), encoding='utf-8')
    (out_dir / '_tm_auto.json').write_text(json.dumps(tm_auto, ensure_ascii=False, indent=2), encoding='utf-8')
    (work_dir / 'dups.json').write_text(json.dumps(dups_map, ensure_ascii=False, indent=2), encoding='utf-8')
    (work_dir / 'status_issues.json').write_text(json.dumps(status_issues, ensure_ascii=False, indent=2), encoding='utf-8')

    # Emit compact chunks + manifest
    manifest = {
        'mod_xml': str(mod_path),
        'total_esps': len(esps),
        'bom': has_bom,
        'crlf': has_crlf,
        'bdd_auto': len(bdd_auto),
        'tm_auto': len(tm_auto),
        'tm_skipped': tm_skipped,
        'deduplicated': len(dups_map),
        'status_issues': len(status_issues),
        'chunks': {},
    }

    # Helper to write compact text + metadata json
    def write_ent_chunk(name, items):
        if not items:
            return
        lines = []
        for x in items:
            meta = f" ({x['comm']})" if x['comm'] else ''
            lines.append(f"[{x['idx']}] {x['grup']}.{x['champ']} {x['edid']}{meta}: {x['orig']}")
        (chunks_dir / f'{name}.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        (chunks_dir / f'{name}.meta.json').write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
        manifest['chunks'][name] = {'type': 'entity', 'count': len(items), 'words': sum(len(x['orig'].split()) for x in items)}

    # Split entities into chunks of <= 450 entries
    for ci in range(0, len(ent_items), 450):
        sub = ent_items[ci:ci + 450]
        write_ent_chunk(f'ent_{ci // 450 + 1:02d}', sub)

    if scpt_items:
        lines = [f"[{x['idx']}] {x['grup']}.{x['champ']} {x['edid']} | {x['comm']}\n  {x['orig']}" for x in scpt_items]
        (chunks_dir / 'scripts.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        (chunks_dir / 'scripts.meta.json').write_text(json.dumps(scpt_items, ensure_ascii=False, indent=2), encoding='utf-8')
        manifest['chunks']['scripts'] = {'type': 'script', 'count': len(scpt_items), 'words': sum(len(x['orig'].split()) for x in scpt_items)}

    if qcnam_items:
        lines = []
        cur_q = None
        for x in qcnam_items:
            if x['edid'] != cur_q:
                cur_q = x['edid']
                lines.append(f"\n=== QUEST {cur_q}: {x['quest_title']} ===")
            lines.append(f"[{x['idx']}] ({x['comm']}) {x['orig']}")
        (chunks_dir / 'quests.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        (chunks_dir / 'quests.meta.json').write_text(json.dumps(qcnam_items, ensure_ascii=False, indent=2), encoding='utf-8')
        manifest['chunks']['quests'] = {'type': 'quest', 'count': len(qcnam_items), 'words': sum(len(x['orig'].split()) for x in qcnam_items)}

    # Pack books into chunks of ~chunk_words
    b_batches, cur_b, cur_w = [], [], 0
    for b in book_items:
        if cur_b and cur_w + b['words'] > args.chunk_words:
            b_batches.append((cur_w, cur_b)); cur_b, cur_w = [], 0
        cur_b.append(b); cur_w += b['words']
    if cur_b:
        b_batches.append((cur_w, cur_b))
    for bi, (bw, batch) in enumerate(b_batches, 1):
        name = f'books_{bi:02d}'
        (chunks_dir / f'{name}.json').write_text(json.dumps(batch, ensure_ascii=False, indent=2), encoding='utf-8')
        manifest['chunks'][name] = {'type': 'book', 'count': len(batch), 'words': bw}

    # Pack dialogues into ultra-compact text chunks of ~chunk_words
    d_batches, cur_d, cur_dw = [], [], 0
    for u in expanded:
        if cur_d and cur_dw + u['words'] > args.chunk_words:
            d_batches.append((cur_dw, cur_d)); cur_d, cur_dw = [], 0
        cur_d.append(u); cur_dw += u['words']
    if cur_d:
        d_batches.append((cur_dw, cur_d))

    for di, (dw, batch) in enumerate(d_batches, 1):
        name = f'dial_{di:02d}'
        lines = []
        tr_idxs = []
        for u in batch:
            lines.append(f"\n## QUEST: {_short_quest(u['quest']) or '(General)'}")
            for x in u['entries']:
                tag = '' if x['translate'] else '[CTX] '
                if x['translate']:
                    tr_idxs.append(x['idx'])
                if x['grup'] == 'DIAL':
                    lines.append(f"{tag}[{x['idx']}] DIAL ({x['edid']}): {x['orig']}")
                else:
                    meta = _compact_meta(x.get('comm', ''), u['quest'])
                    sctx = _meaningful_sctx(x.get('sctx', ''))
                    head = ' | '.join(p for p in (meta, ('SCTX: ' + sctx) if sctx else '') if p)
                    lines.append(f"{tag}[{x['idx']}] {head}: {x['orig']}" if head else f"{tag}[{x['idx']}]: {x['orig']}")
        (chunks_dir / f'{name}.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        (chunks_dir / f'{name}.keys.json').write_text(json.dumps(tr_idxs), encoding='utf-8')
        manifest['chunks'][name] = {'type': 'dialogue', 'count': len(tr_idxs), 'words': dw}

    (work_dir / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"Prepared {mod_path.name} -> {work_dir}")
    print(f"  Total ESP: {len(esps)} | Auto-1C: {len(bdd_auto)} | Auto-TM: {len(tm_auto)} | Deduped: {len(dups_map)} | Status80/98 issues: {len(status_issues)}")
    if tm_skipped:
        print(f"  TM skipped for INFO.NAM1 (unsafe gender/context): {tm_skipped}")
    for k, v in manifest['chunks'].items():
        print(f"  chunk {k:12}: {v['count']:4} entries ({v['words']:,} words)")


# ============================================================================
# 4. build-glossary
# ============================================================================
def cmd_build_glossary(args):
    work_dir = Path(args.work)
    chunks_dir = work_dir / 'chunks'
    out_dir = work_dir / 'out'
    esps = ET.parse(work_dir / 'orig_backup.xml').getroot().findall('ESP')

    # Merge _bdd_auto.json + all ent_*.json outputs
    tr_map = {}
    for p in [out_dir / '_bdd_auto.json'] + sorted(out_dir.glob('ent_*.json')):
        if p.exists():
            tr_map.update(json.loads(p.read_text(encoding='utf-8')))

    glossary = {}  # orig_lower -> {orig, ru, grup, sex}
    for i, e in enumerate(esps):
        k = str(i)
        g, c = e.findtext('GRUP') or '', e.findtext('CHAMP') or ''
        if g in ENTITY_GROUPS or (g in ('BOOK', 'QUST') and c == 'FULL'):
            ru = tr_map.get(k) or e.findtext('TRADUIT') or ''
            orig = (e.findtext('ORIGINAL') or '').strip()
            if orig and ru.strip() and 2 <= len(orig) <= 70:
                comm = e.findtext('COMMENTAIRE') or ''
                sex = 'М' if 'Sex : Мужчина' in comm else ('Ж' if 'Sex : Женщина' in comm else '')
                glossary[orig.lower()] = {'orig': orig, 'ru': ru.strip(), 'grup': g, 'sex': sex}

    (work_dir / 'glossary.json').write_text(json.dumps(glossary, ensure_ascii=False, indent=2), encoding='utf-8')
    md = ['# Mod Master Glossary\n']
    for item in sorted(glossary.values(), key=lambda x: (x['grup'], x['orig'])):
        sx = f" [{item['sex']}]" if item['sex'] else ''
        md.append(f"- [{item['grup']}] {item['orig']}{sx} -> {item['ru']}")
    (work_dir / 'GLOSSARY.md').write_text('\n'.join(md) + '\n', encoding='utf-8')
    print(f'Built glossary.json & GLOSSARY.md with {len(glossary)} locked terms.')


# ============================================================================
# 5. slice-glossary (THE BIG TOKEN SAVER!)
# ============================================================================
def _slice_one(work_dir: Path, chunk_name: str, db_path: Path):
    chunks_dir = work_dir / 'chunks'
    txt_file = chunks_dir / f'{chunk_name}.txt'
    json_file = chunks_dir / f'{chunk_name}.json'
    if txt_file.exists():
        chunk_text = txt_file.read_text(encoding='utf-8')
    elif json_file.exists():
        chunk_text = json_file.read_text(encoding='utf-8')
    else:
        return None

    chunk_lower = chunk_text.lower()
    hits = {}

    # 1. Match against mod's locked glossary.json
    gpath = work_dir / 'glossary.json'
    if gpath.exists():
        mod_gloss = json.loads(gpath.read_text(encoding='utf-8'))
        for ol, info in mod_gloss.items():
            if len(ol) >= 3 and re.search(r'(?<!\w)' + re.escape(ol) + r'(?!\w)', chunk_lower):
                hits[ol] = info

    # 2. Match against 1C BDD lore terms (only terms actually present in this chunk!)
    _, _, bdd_terms = _load_bdd_dicts(db_path, need=('terms',))
    for ol, (orig, trad, g) in bdd_terms.items():
        if ol not in hits and len(ol) >= 4 and ol in chunk_lower:
            if re.search(r'(?<!\w)' + re.escape(ol) + r'(?!\w)', chunk_lower):
                hits[ol] = {'orig': orig, 'ru': trad, 'grup': f'1C:{g}', 'sex': ''}

    out_md = [f'# Micro-Glossary for {chunk_name} ({len(hits)} relevant terms)\n']
    for item in sorted(hits.values(), key=lambda x: (x['grup'], x['orig'])):
        sx = f" [{item['sex']}]" if item.get('sex') else ''
        out_md.append(f"- {item['orig']}{sx} -> {item['ru']} ({item['grup']})")

    out_path = chunks_dir / f'{chunk_name}_glossary.md'
    out_path.write_text('\n'.join(out_md) + '\n', encoding='utf-8')
    return len(hits), out_path.stat().st_size


def cmd_slice_glossary(args):
    res = _slice_one(Path(args.work), args.chunk, Path(args.db))
    if res is None:
        sys.exit(f'Chunk not found: {args.chunk}')
    cnt, size = res
    out_path = Path(args.work) / 'chunks' / f'{args.chunk}_glossary.md'
    print(f'Sliced micro-glossary for {args.chunk}: {cnt} terms -> {out_path} ({size:,} bytes)')


def cmd_slice_all(args):
    work_dir = Path(args.work)
    manifest = json.loads((work_dir / 'manifest.json').read_text(encoding='utf-8'))
    names = [n for n in manifest['chunks'] if not n.startswith('ent_')]
    total_terms = 0
    done = 0
    for name in names:
        res = _slice_one(work_dir, name, Path(args.db))
        if res is None:
            continue
        cnt, size = res
        total_terms += cnt
        done += 1
        print(f'{name:12} {cnt:4} terms {size:7,} bytes')
    print(f'slice-all: {done} chunks, {total_terms} terms total')


# ============================================================================
# 6. ingest (compact line format -> out/<chunk>.json)
# ============================================================================
def _expected_keys(work_dir: Path, chunk_name: str):
    chunks = work_dir / 'chunks'
    kp = chunks / f'{chunk_name}.keys.json'
    if kp.exists():
        return {str(x) for x in json.loads(kp.read_text(encoding='utf-8'))}
    mp = chunks / f'{chunk_name}.meta.json'
    if mp.exists():
        return {str(x['idx']) for x in json.loads(mp.read_text(encoding='utf-8'))}
    jp = chunks / f'{chunk_name}.json'
    if jp.exists():
        data = json.loads(jp.read_text(encoding='utf-8'))
        if isinstance(data, list) and data and isinstance(data[0], dict) and 'idx' in data[0]:
            return {str(x['idx']) for x in data}
    return None


def _ingest_one(work_dir: Path, chunk: str, src: Path, dst=None) -> dict:
    src = Path(src)
    if not src.exists():
        raise FileNotFoundError(src)
    text = src.read_text(encoding='utf-8')
    anchor = re.compile(r'^\s*\[(\d+)\]\s?(.*)$')
    out, cur, dup = {}, None, 0
    for line in text.splitlines():
        m = anchor.match(line)
        if m:
            cur = m.group(1)
            if cur in out:
                dup += 1
            out[cur] = m.group(2)
        elif cur is not None:
            out[cur] += '\n' + line
    if not out:
        return {'chunk': chunk, 'error': 'empty', 'parsed': 0, 'missing': [], 'extra': [], 'duplicates': 0, 'dst': None}

    expected = _expected_keys(work_dir, chunk)
    missing, extra = [], []
    if expected is not None:
        missing = sorted(expected - set(out), key=lambda x: int(x) if x.isdigit() else x)
        extra = sorted(set(out) - expected, key=lambda x: int(x) if x.isdigit() else x)

    dst = Path(dst) if dst else work_dir / 'out' / f'{chunk}.json'
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'chunk': chunk, 'error': None, 'parsed': len(out), 'missing': missing,
            'extra': extra, 'duplicates': dup, 'dst': dst}


def cmd_ingest(args):
    res = _ingest_one(Path(args.work), args.chunk, Path(getattr(args, 'inp')), args.out)
    if res['error']:
        sys.exit('No [idx] entries parsed from the input.')
    if res['duplicates']:
        print(f"WARN: {res['duplicates']} duplicate [idx], keeping the last entry")
    expected = _expected_keys(Path(args.work), args.chunk)
    if expected is not None:
        print(f"Keys: {res['parsed']} parsed | missing {len(res['missing'])} | extra {len(res['extra'])}")
        if res['missing']:
            print('  MISSING:', ', '.join(res['missing'][:15]) + (' ...' if len(res['missing']) > 15 else ''))
        if res['extra']:
            print('  EXTRA  :', ', '.join(res['extra'][:15]) + (' ...' if len(res['extra']) > 15 else ''))
    print(f"Ingested {res['parsed']} entries -> {res['dst']}")


def cmd_ingest_all(args):
    work_dir = Path(args.work)
    in_dir = Path(args.in_dir)
    files = sorted(in_dir.glob('*.txt'))
    if not files:
        sys.exit(f'No *.txt answer files in {in_dir}')
    total = 0
    for p in files:
        res = _ingest_one(work_dir, p.stem, p)
        if res['error']:
            print(f"{p.stem:12} ERROR: no [idx] entries")
            continue
        total += res['parsed']
        flag = ''
        if res['missing'] or res['extra']:
            flag = f" (missing {len(res['missing'])}, extra {len(res['extra'])})"
        print(f"{p.stem:12} {res['parsed']:4} entries{flag}")
    print(f'ingest-all: {len(files)} files, {total} entries')


# ============================================================================
# 7. tm-import (cross-mod translation memory)
# ============================================================================
def _load_tm(db_path: Path) -> dict:
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute('SELECT grup, champ, orig_norm, trad FROM tm').fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()
    return {(g, c, o): t for g, c, o, t in rows}


def cmd_tm_import(args):
    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    esps = ET.parse(args.mod_xml).getroot().findall('ESP')
    min_status = int(args.min_status)
    conn = sqlite3.connect(str(db_path))
    conn.execute('CREATE TABLE IF NOT EXISTS tm (grup TEXT, champ TEXT, orig_norm TEXT, trad TEXT, PRIMARY KEY (grup, champ, orig_norm))')
    added = skipped = 0
    for e in esps:
        s = e.findtext('STATUS') or ''
        try:
            if int(s) < min_status:
                continue
        except ValueError:
            continue
        orig = e.findtext('ORIGINAL') or ''
        trad = e.findtext('TRADUIT') or ''
        if not trad.strip() or norm_text(trad) == norm_text(orig):
            skipped += 1
            continue
        if has_forbidden(trad):
            skipped += 1
            continue
        try:
            trad.encode('cp1251')
        except UnicodeEncodeError:
            skipped += 1
            continue
        conn.execute('INSERT OR REPLACE INTO tm VALUES (?,?,?,?)',
                     (e.findtext('GRUP') or '', e.findtext('CHAMP') or '', norm_text(orig), trad))
        added += 1
    conn.commit()
    total = conn.execute('SELECT count(*) FROM tm').fetchone()[0]
    conn.close()
    print(f'tm-import: +{added} pairs ({skipped} skipped), {total} total -> {db_path}')


# ============================================================================
# 8. fix (deterministic glyph/punctuation cleanup)
# ============================================================================
_FIX_MAP = {'ё': 'е', 'Ё': 'Е', '«': '"', '»': '"', '“': '"', '”': '"', '‘': "'", '’': "'", '…': '...'}


def _fix_text(s: str):
    stats = Counter()
    parts = re.split(r'(<[^>]+>)', s)
    for i, part in enumerate(parts):
        if not part or (part.startswith('<') and part.endswith('>')):
            continue
        for ch in ('ё', 'Ё', '«', '»', '“', '”', '‘', '’', '…'):
            n = part.count(ch)
            if n:
                stats[ch] += n
                part = part.replace(ch, _FIX_MAP[ch])
        n = len(re.findall(r'[—–]', part))
        if n:
            stats['dash'] += n
            part = re.sub(r'[ \t]*[—–][ \t]*', ' - ', part)
        n = len(re.findall(r'[ \t]+[!?,:;]', part))
        if n:
            stats['space-punct'] += n
            part = re.sub(r'[ \t]+([!?,:;])', r'\1', part)
        n = len(re.findall(r'[ \t]+\.(?!\.)', part))
        if n:
            stats['space-punct'] += n
            part = re.sub(r'[ \t]+\.(?!\.)', '.', part)
        n = len(re.findall(r'(?<=\S)[ \t]{2,}(?=\S)', part))
        if n:
            stats['double-space'] += n
            part = re.sub(r'(?<=\S)[ \t]{2,}(?=\S)', ' ', part)
        parts[i] = part
    return ''.join(parts), stats


def _fix_all(work_dir: Path, dry_run: bool):
    out_dir = work_dir / 'out'
    total_stats = Counter()
    files = entries = 0
    for p in sorted(out_dir.glob('*.json')):
        data = json.loads(p.read_text(encoding='utf-8'))
        changed = 0
        for k, v in list(data.items()):
            if not isinstance(v, str):
                continue
            nv, st = _fix_text(v)
            if nv != v:
                data[k] = nv
                changed += 1
                total_stats.update(st)
        if changed:
            files += 1
            entries += changed
            if not dry_run:
                p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    return files, entries, total_stats


def _fix_line(files, entries, stats, prefix=''):
    detail = ', '.join(f'{k}={v}' for k, v in sorted(stats.items())) or 'nothing to fix'
    return f'{prefix}fix: {files} files, {entries} entries | {detail}'


def cmd_fix(args):
    files, entries, stats = _fix_all(Path(args.work), args.dry_run)
    print(_fix_line(files, entries, stats, 'DRY-RUN ' if args.dry_run else ''))


# ============================================================================
# 9. audit & 10. apply
# ============================================================================
def _load_all_outputs(work_dir: Path):
    out_dir = work_dir / 'out'
    merged = {}
    for p in sorted(out_dir.glob('*.json')):
        data = json.loads(p.read_text(encoding='utf-8'))
        for k, v in data.items():
            merged[int(k)] = v
    dups_file = work_dir / 'dups.json'
    if dups_file.exists():
        for dup_k, prim_k in json.loads(dups_file.read_text(encoding='utf-8')).items():
            if int(prim_k) in merged:
                merged[int(dup_k)] = merged[int(prim_k)]
    return merged


_SECOND_SUBJECT = re.compile(r'\bты\b', re.I)
_FIRST = re.compile(r'\bя\b', re.I)
_THIRD = re.compile(r'\b(?:он|она|они|его|ее|ей|ему|их|им)\b', re.I)
_GENDERED_PAST = re.compile(r'\b[а-яА-Я]+(?:л|ла|лся|лась|ел|ела|ил|ила|ал|ала|ул|ула|ыл|ыла|нул|нула)\b')
_MASC_SHORT = re.compile(r'\b(?:готов|должен|рад|уверен|обязан|способен|вынужден|виноват|прав|доволен|нужен)\b', re.I)
_FEM_SHORT = re.compile(r'\b(?:готова|должна|рада|уверена|обязана|способна|вынуждена|виновата|права|довольна|нужна)\b', re.I)
_GENDERED_SHORT = re.compile(r'\b(?:готов|готова|должен|должна|рад|рада|уверен|уверена|обязан|обязана|способен|способна|вынужден|вынуждена|виноват|виновата|прав|права|доволен|довольна|нужен|нужна)\b', re.I)


def _form_gender(word: str) -> str:
    w = (word or '').lower()
    if _FEM_SHORT.fullmatch(w) or w.endswith(('лась', 'ла')):
        return 'F'
    if _MASC_SHORT.fullmatch(w) or w.endswith(('лся', 'л')):
        return 'M'
    return ''


def _speaker_sex(comm: str) -> str:
    d = _parse_comm(comm)
    npcs = [x for x in d.get('NPC', []) if x]
    sexes = [x for x in d.get('Sex', []) if x]
    if len(npcs) > 1 or len(sexes) > 1:
        return 'MULTI'
    s = ' '.join(sexes).lower()
    if 'женщина' in s or 'female' in s:
        return 'F'
    if 'мужчина' in s or 'male' in s:
        return 'M'
    return 'U'


def _gender_issues(text: str, grup: str, comm: str = '') -> list:
    """Heuristically flag gendered forms that may refer to the player character.

    Returns a list of (kind, context).  INFO.NAM1 is spoken by an NPC: only
    nominative "ты" can point at the PC, while 1st person is the speaker (and is
    flagged only for multi-speaker lines or when it contradicts a known sex).
    QUST.CNAM (journal) and DIAL.FULL (player lines) use 1st person for the PC.
    """
    hits = []

    def scan(rx, kind, sex=None):
        for m in rx.finditer(text):
            window = text[m.end():m.end() + 70]
            cut = re.split(r'[.!?;]', window, maxsplit=1)[0]
            cand = _GENDERED_PAST.search(cut) or _GENDERED_SHORT.search(cut)
            if not cand:
                continue
            before = cut[:cand.start()]
            if _THIRD.search(before):
                continue
            # the grammatical subject switched to the other participant
            if rx is _SECOND_SUBJECT and _FIRST.search(before):
                continue
            if rx is _FIRST and _SECOND_SUBJECT.search(before):
                continue
            if sex in ('M', 'F') and _form_gender(cand.group(0)) == sex:
                continue
            hits.append((kind, text[max(0, m.start() - 20):m.end() + cand.end() + 10].replace('\n', ' ')))

    if grup == 'INFO':
        scan(_SECOND_SUBJECT, '2nd-PC')
        sx = _speaker_sex(comm)
        if sx == 'MULTI':
            scan(_FIRST, '1st-MULTI')
        elif sx in ('M', 'F'):
            scan(_FIRST, '1st-SPK', sex=sx)
    elif grup in ('QUST', 'DIAL'):
        scan(_FIRST, '1st-PC')
    return hits


def _tm_unsafe(text: str) -> bool:
    """True when a TM line contains gendered 1st/2nd-person forms (unsafe for INFO reuse)."""
    return bool(_gender_issues(text, 'INFO', '') or _gender_issues(text, 'QUST', ''))


_GLOSS_STOP = {'и', 'в', 'во', 'на', 'из', 'у', 'с', 'со', 'к', 'ко', 'о', 'об', 'по', 'за', 'не', 'от', 'до', 'для', 'при', 'а', 'но', 'или', 'же', 'ли', 'бы', 'the', 'of'}


def _stems(ru: str) -> list:
    out = []
    for w in re.findall(r'[А-Яа-яA-Za-z0-9-]+', ru or ''):
        lw = w.lower().strip('ьъй')
        if len(lw) < 3 or lw in _GLOSS_STOP:
            continue
        # short adaptive stem: tolerant to Russian case endings
        out.append(lw[:max(3, min(5, len(lw) - 1))] if len(lw) > 3 else lw)
    return out


def _check_glossary_drift(esps, merged, glossary: dict) -> list:
    warns = []
    terms = [(ol, info) for ol, info in glossary.items()
             if len(info.get('orig', '')) >= 4 and info.get('ru')]
    relevant = {('QUST', 'CNAM'), ('DIAL', 'FULL'), ('INFO', 'NAM1'), ('BOOK', 'DESC'), ('SCPT', 'SCDA')}
    for i, e in enumerate(esps):
        g, c = e.findtext('GRUP') or '', e.findtext('CHAMP') or ''
        if (g, c) not in relevant:
            continue
        o = (e.findtext('ORIGINAL') or '').lower()
        t = merged.get(i) or e.findtext('TRADUIT') or ''
        if not o or not t:
            continue
        tl = t.lower()
        for term, info in terms:
            if term not in o:
                continue
            stems = _stems(info['ru'])
            if stems and not all(s in tl for s in stems):
                warns.append((i, info['orig'], info['ru'], t[:100]))
    return warns


def _check_title_consistency(esps, merged) -> list:
    titles = []
    for i, e in enumerate(esps):
        if e.findtext('GRUP') in ('QUST', 'BOOK') and e.findtext('CHAMP') == 'FULL':
            o = e.findtext('ORIGINAL') or ''
            t = merged.get(i) or e.findtext('TRADUIT') or ''
            if o and t:
                titles.append((i, o, t))
    warns = []
    for i, e in enumerate(esps):
        o = e.findtext('ORIGINAL') or ''
        t = merged.get(i) or e.findtext('TRADUIT') or ''
        if not o or not t:
            continue
        for ti, to, tt in titles:
            if i == ti or len(to) < 5 or to.lower() not in o.lower():
                continue
            stems = _stems(tt)
            if stems and not all(s in t.lower() for s in stems):
                warns.append((i, to, tt, t[:80]))
    return warns


def _check_info_length(esps, merged) -> list:
    warns = []
    for i, e in enumerate(esps):
        if e.findtext('GRUP') != 'INFO' or e.findtext('CHAMP') != 'NAM1':
            continue
        o = e.findtext('ORIGINAL') or ''
        t = merged.get(i) or e.findtext('TRADUIT') or ''
        if len(o) >= 20 and t and len(t) / len(o) > 1.75:
            warns.append((i, len(o), len(t), t[:100]))
    return warns


def run_audit(work_dir: Path):
    backup = work_dir / 'orig_backup.xml'
    esps = ET.parse(backup).getroot().findall('ESP')
    merged = _load_all_outputs(work_dir)

    missing, glyph_err, cp_err, space_err, tag_err, vy_err, ya_err, unreviewed_80 = [], [], [], [], [], [], [], []
    vy_pat = re.compile(r'\b(вы|вас|вам|вами|ваш\w*)\b', re.I)
    allow_dials = set(INTERNAL_EMPTY_DIALS)
    allow_path = work_dir / 'dial_allow.json'
    if allow_path.exists():
        allow_dials |= set(json.loads(allow_path.read_text(encoding='utf-8')))

    for i, e in enumerate(esps):
        g, c, s = e.findtext('GRUP') or '', e.findtext('CHAMP') or '', e.findtext('STATUS') or ''
        ed = e.findtext('EDID') or ''
        o = e.findtext('ORIGINAL') or ''
        t = merged.get(i, e.findtext('TRADUIT') or '')

        if s == '-1' or g == 'TES4' or (g in ('SCPT', 'QUST', 'INFO') and c == 'SCTX'):
            continue

        if s == '80' and i not in merged:
            unreviewed_80.append((i, g, c, ed, t[:70]))

        if not t.strip():
            if g == 'DIAL' and c == 'FULL' and ed in allow_dials:
                continue
            missing.append((i, g, c, ed, o[:60]))
            continue

        if has_forbidden(t):
            glyph_err.append((i, g, c, has_forbidden(t), t[:80]))
        try:
            t.encode('cp1251')
        except UnicodeEncodeError as ex:
            cp_err.append((i, g, c, str(ex)))
        if g != 'BOOK' and (' !' in t or ' ?' in t):
            space_err.append((i, g, c, t[:80]))
        if g == 'BOOK' and c == 'DESC' and i in merged:
            if TAG_PAT.findall(o) != TAG_PAT.findall(t):
                tag_err.append((i, ed, len(TAG_PAT.findall(o)), len(TAG_PAT.findall(t))))
        if i in merged and g in ('DIAL', 'INFO') and vy_pat.search(t):
            vy_err.append((i, g, t[:100]))
        if i in merged and g in ('INFO', 'QUST', 'DIAL'):
            for kind, hit in _gender_issues(t, g, e.findtext('COMMENTAIRE') or ''):
                ya_err.append((i, g, c, kind, hit))

    print(f'=== AUDIT REPORT ({len(merged)} merged / {len(esps)} total ESP) ===')
    print(f'  Missing translations : {len(missing)}')
    for x in missing[:10]: print('    MISS:', x)
    print(f'  Forbidden 1C glyphs  : {len(glyph_err)}')
    for x in glyph_err[:10]: print('    GLYPH:', x)
    print(f'  cp1251 errors        : {len(cp_err)}')
    for x in cp_err[:10]: print('    CP1251:', x)
    print(f'  Space before !/?     : {len(space_err)}')
    for x in space_err[:10]: print('    SPACE:', x)
    print(f'  BOOK HTML mismatches : {len(tag_err)}')
    for x in tag_err[:10]: print('    TAGS:', x)
    print(f'  Unreviewed STATUS=80 : {len(unreviewed_80)}')
    for x in unreviewed_80[:10]: print('    S80:', x)
    print(f'  Dialogue "вы/вас"    : {len(vy_err)} (verify plural!)')
    for x in vy_err[:10]: print('    VY:', x)
    print(f'  Player-gender suspects: {len(ya_err)} (verify manually!)')
    for x in ya_err[:10]: print('    YA:', x)
    glossary = {}
    gp = work_dir / 'glossary.json'
    if gp.exists():
        glossary = json.loads(gp.read_text(encoding='utf-8'))
    drift = _check_glossary_drift(esps, merged, glossary)
    title_warn = _check_title_consistency(esps, merged)
    len_warn = _check_info_length(esps, merged)
    print(f'  Glossary drift WARN : {len(drift)}')
    for x in drift[:10]: print('    DRIFT:', x)
    print(f'  Title mismatch WARN : {len(title_warn)}')
    for x in title_warn[:10]: print('    TITLE:', x)
    print(f'  Long INFO lines WARN: {len(len_warn)} (ratio > 1.75)')
    for x in len_warn[:10]: print('    LONG:', x)
    return esps, merged, (missing, glyph_err, cp_err, space_err, unreviewed_80)


def cmd_audit(args):
    run_audit(Path(args.work))


def cmd_apply(args):
    work_dir = Path(args.work)
    mod_path = Path(args.mod_xml)
    if getattr(args, 'fix', False):
        files, entries, stats = _fix_all(work_dir, False)
        print(_fix_line(files, entries, stats))
    esps, merged, (missing, glyph_err, cp_err, space_err, unreviewed_80) = run_audit(work_dir)
    if (missing or glyph_err or cp_err or space_err or unreviewed_80) and not args.force:
        sys.exit('ABORTED: Fix audit errors first (or pass --force).')

    backup = work_dir / 'orig_backup.xml'
    raw_bytes = backup.read_bytes()
    has_bom = raw_bytes.startswith(b'\xef\xbb\xbf')
    raw = raw_bytes.decode('utf-8-sig')
    matches = list(re.finditer(r'  <ESP>.*?</ESP>', raw, flags=re.S))
    assert len(matches) == len(esps)

    trad_pat = re.compile(r'(<TRADUIT\s*/>|<TRADUIT>.*?</TRADUIT>)', flags=re.S)
    stat_pat = re.compile(r'<STATUS>(-?\d+)</STATUS>')

    out_parts, last_pos, updated = [], 0, 0
    target_status = str(args.status)
    for idx, m in enumerate(matches):
        out_parts.append(raw[last_pos:m.start()])
        block = m.group(0)
        if idx in merged:
            txt = merged[idx].replace('\r\n', '\n').replace('\n', '\r\n')
            esc = escape(txt)
            nb, nt = trad_pat.subn(lambda _: f'<TRADUIT>{esc}</TRADUIT>', block, count=1)
            assert nt == 1
            nb, ns = stat_pat.subn(f'<STATUS>{target_status}</STATUS>', nb, count=1)
            assert ns == 1
            out_parts.append(nb)
            updated += 1
        else:
            out_parts.append(block)
        last_pos = m.end()
    out_parts.append(raw[last_pos:])

    out_bytes = (b'\xef\xbb\xbf' if has_bom else b'') + ''.join(out_parts).encode('utf-8')
    mod_path.write_bytes(out_bytes)

    # Post-write integrity verification
    new_esps = ET.parse(mod_path).getroot().findall('ESP')
    assert len(new_esps) == len(esps)
    preserved = ['GRUP', 'ID', 'EDID', 'CHAMP', 'ORIGINAL', 'PERSO', 'INDEX', 'IDSTEXTE', 'COMMENTAIRE', 'ICON']
    for i, (oe, ne) in enumerate(zip(esps, new_esps)):
        for tag in preserved:
            assert oe.findtext(tag) == ne.findtext(tag), f'Tag {tag} mutated at {i}!'
    print(f'SUCCESS: Wrote {mod_path} ({len(out_bytes):,} bytes, updated {updated} entries -> STATUS={target_status}, BOM={has_bom})')


def main():
    p = argparse.ArgumentParser(description='Token-efficient Oblivion 1C mod translation toolkit (EET4 XML)')
    sub = p.add_subparsers(dest='cmd', required=True)

    p1 = sub.add_parser('index-bdd')
    p1.add_argument('--bdd', default=str(DEFAULT_BDD))
    p1.add_argument('--db', default=str(DEFAULT_DB))

    p2 = sub.add_parser('lookup')
    p2.add_argument('queries', nargs='+')
    p2.add_argument('--db', default=str(DEFAULT_DB))

    p3 = sub.add_parser('prepare')
    p3.add_argument('mod_xml')
    p3.add_argument('--work', required=True)
    p3.add_argument('--db', default=str(DEFAULT_DB))
    p3.add_argument('--tm', default=None, help='translation memory sqlite (default: data/tm.sqlite if it exists)')
    p3.add_argument('--chunk-words', type=int, default=4200)

    p4 = sub.add_parser('build-glossary')
    p4.add_argument('--work', required=True)

    p5 = sub.add_parser('slice-glossary')
    p5.add_argument('--work', required=True)
    p5.add_argument('--chunk', required=True)
    p5.add_argument('--db', default=str(DEFAULT_DB))

    p5b = sub.add_parser('slice-all')
    p5b.add_argument('--work', required=True)
    p5b.add_argument('--db', default=str(DEFAULT_DB))

    p5c = sub.add_parser('ingest')
    p5c.add_argument('--work', required=True)
    p5c.add_argument('--chunk', required=True)
    p5c.add_argument('--in', dest='inp', required=True)
    p5c.add_argument('--out')

    p5d = sub.add_parser('ingest-all')
    p5d.add_argument('--work', required=True)
    p5d.add_argument('--in-dir', required=True)

    p8 = sub.add_parser('tm-import')
    p8.add_argument('mod_xml')
    p8.add_argument('--db', default=str(REPO_DIR / 'data' / 'tm.sqlite'))
    p8.add_argument('--min-status', type=int, default=50)

    p9 = sub.add_parser('fix')
    p9.add_argument('--work', required=True)
    p9.add_argument('--dry-run', action='store_true')

    p6 = sub.add_parser('audit')
    p6.add_argument('mod_xml')
    p6.add_argument('--work', required=True)

    p7 = sub.add_parser('apply')
    p7.add_argument('mod_xml')
    p7.add_argument('--work', required=True)
    p7.add_argument('--status', type=int, default=50, help='EET4 STATUS for translated lines (default 50 = under review, NOT 99 validated/green)')
    p7.add_argument('--force', action='store_true')
    p7.add_argument('--fix', action='store_true', help='run the deterministic fix pass before auditing')

    args = p.parse_args()
    {
        'index-bdd': cmd_index_bdd,
        'lookup': cmd_lookup,
        'prepare': cmd_prepare,
        'build-glossary': cmd_build_glossary,
        'slice-glossary': cmd_slice_glossary,
        'slice-all': cmd_slice_all,
        'ingest': cmd_ingest,
        'ingest-all': cmd_ingest_all,
        'tm-import': cmd_tm_import,
        'fix': cmd_fix,
        'audit': cmd_audit,
        'apply': cmd_apply,
    }[args.cmd](args)


if __name__ == '__main__':
    main()
