#!/usr/bin/env python3
"""Check drift or sync shared translator/*.py modules across all 6 game repositories.

Usage:
  python scripts/sync_shared_core.py --check
  python scripts/sync_shared_core.py --apply
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

SOURCE_REPO = Path(__file__).resolve().parents[1]
PROJECTS_ROOT = SOURCE_REPO.parent

# Modules that MUST remain byte-identical (normalized to LF) across all 6 repos.
SHARED_IDENTICAL_MODULES = (
    '__init__.py',
    'book_split.py',
    'cost.py',
    'pipeline.py',
    'providers.py',
    'state.py',
)

# Modules synced from oblivion-mod-translator with per-game encoding/yo defaults.
PARAMETERIZED_MODULES = (
    'mod_update.py',
)

# (repo_dir_name, forbid_yo, encoding)
TARGETS: tuple[tuple[str, bool, str], ...] = (
    ('morrowind-mod-translator', True, 'cp1251'),
    ('skyrim-mod-translator', False, 'utf-8'),
    ('follaut3-mod-translator', True, 'cp1251'),
    ('vegas-mod-translator', True, 'cp1251'),
    ('fallout4-mod-translator', False, 'utf-8'),
)


def _norm_sha(data: bytes) -> str:
    return hashlib.sha256(data.replace(b'\r\n', b'\n')).hexdigest()


def _expected_bytes(module_name: str, *, forbid_yo: bool, encoding: str) -> bytes:
    src = (SOURCE_REPO / 'translator' / module_name).read_bytes().replace(b'\r\n', b'\n')
    if module_name == 'mod_update.py':
        text = src.decode('utf-8')
        if not forbid_yo:
            text = text.replace('forbid_yo: bool = True,', 'forbid_yo: bool = False,')
        if encoding != 'cp1251':
            text = text.replace("encoding: str | None = 'cp1251',", f"encoding: str | None = '{encoding}',")
        return text.encode('utf-8')
    return src


def main() -> int:
    parser = argparse.ArgumentParser(description='Check or sync shared translator core modules across 6 game repos.')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true', help='verify zero drift (exit 1 on mismatch)')
    mode.add_argument('--apply', action='store_true', help='overwrite drifted target modules from oblivion-mod-translator')
    args = parser.parse_args()

    drift: list[str] = []
    synced = 0

    for repo_name, forbid_yo, encoding in TARGETS:
        repo_dir = PROJECTS_ROOT / repo_name
        if not repo_dir.is_dir():
            print(f'SKIP (missing): {repo_dir}')
            continue
        for mod in (*SHARED_IDENTICAL_MODULES, *PARAMETERIZED_MODULES):
            target_path = repo_dir / 'translator' / mod
            expected = _expected_bytes(mod, forbid_yo=forbid_yo, encoding=encoding)
            actual = target_path.read_bytes().replace(b'\r\n', b'\n') if target_path.is_file() else b''
            if _norm_sha(actual) != _norm_sha(expected):
                label = f'{repo_name}/translator/{mod}'
                if args.apply:
                    target_path.write_bytes(expected)
                    print(f'SYNCED: {label}')
                    synced += 1
                else:
                    print(f'DRIFT: {label}')
                    drift.append(label)

    if args.check:
        if drift:
            print(f'Shared core drift detected in {len(drift)} file(s). Run --apply to synchronize.')
            return 1
        print('OK: all shared core modules match across all 6 repositories.')
        return 0

    print(f'Done. Synchronized {synced} file(s).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
