"""Tag/placeholder marker protection and strict JSON response parsing (FR-06)."""
from __future__ import annotations

import json
import re
from typing import Any

# Ordered patterns for protected constructs in Oblivion XML strings:
# - HTML tags (<FONT ...>, <BR>, <IMG ...>, <DIV ...>, </...>)
# - Percent escape (%%) before printf-style format specifiers (%s, %d, %.0f, %+2.1f, etc.)
# - Named Oblivion/EET4 placeholders (%PCName, %PCRank, etc.)
_PROTECTED_PATTERNS = re.compile(
    r'(?P<tag><[^>]+>)'
    r'|(?P<pct>%%)'
    r'|(?P<fmt>%[-+0 #]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diuoxXfFeEgGcsp])'
    r'|(?P<named>%[A-Za-z_][A-Za-z0-9_]*)'
)


def _choose_delimiter(text: str) -> tuple[str, str]:
    """Choose marker delimiters that do not collide with any substring in `text`."""
    candidates = (
        ('[[', ']]'),
        ('{{', '}}'),
        ('<<', '>>'),
        ('[@', '@]'),
        ('[#', '#]'),
    )
    for left, right in candidates:
        if left not in text and right not in text:
            return left, right
    idx = 0
    while True:
        left, right = f'[[M{idx}:', f':M{idx}]]'
        if left not in text and right not in text:
            return left, right
        idx += 1


def protect_text(text: str) -> tuple[str, list[dict[str, str]]]:
    """Replace HTML tags and format specifiers with non-colliding markers.

    Returns `(masked_text, markers)` where each marker entry is
    `{"token": "[[T0]]", "kind": "T"|"P", "original": "..."}`.
    """
    if not text:
        return text, []
    left, right = _choose_delimiter(text)
    markers: list[dict[str, str]] = []

    def _replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        kind = 'T' if match.group('tag') is not None else 'P'
        token = f'{left}{kind}{len(markers)}{right}'
        markers.append({'token': token, 'kind': kind, 'original': raw})
        return token

    masked = _PROTECTED_PATTERNS.sub(_replace, text)
    return masked, markers


def restore_text(translated: str, markers: list[dict[str, str]]) -> tuple[str | None, list[str]]:
    """Validate marker presence, count, and order, then restore original constructs.

    Returns `(restored_text, errors)`. When `errors` is non-empty, `restored_text` is None.
    """
    if not markers:
        return translated, []

    errors: list[str] = []
    positions: list[tuple[int, str]] = []
    for item in markers:
        token = item['token']
        count = translated.count(token)
        if count == 0:
            errors.append(f'missing_marker:{token}')
        elif count > 1:
            errors.append(f'duplicate_marker:{token}')
        else:
            positions.append((translated.index(token), token))

    if errors:
        return None, errors

    # Verify order matches the original marker order for tags and positional format specifiers.
    expected_order = [item['token'] for item in markers]
    actual_order = [tok for _, tok in sorted(positions, key=lambda pair: pair[0])]
    if actual_order != expected_order:
        return None, ['marker_order_changed']

    restored = translated
    for item in markers:
        restored = restored.replace(item['token'], item['original'], 1)
    return restored, []


def loads_strict_json(raw_text: str, label: str = 'response') -> Any:
    """Parse JSON while rejecting duplicate keys before dict construction."""
    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f'duplicate JSON key {key!r} in {label}')
            obj[key] = value
        return obj

    return json.loads(raw_text, object_pairs_hook=_no_dups)
