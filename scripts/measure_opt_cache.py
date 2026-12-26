"""OPT-01..OPT-04: Measure and compare cache_read growth across stages and worker modes.

Supports importing real client telemetry JSONL logs or computing an analytical baseline
from the README reference (9,757,440 cache_read tokens on 503 records).
Unavailable telemetry fields are always emitted as 'unknown', never fabricated.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

STAGES = ("prepare", "translate", "retry", "apply", "report")
README_BASELINE_RECORDS = 503
README_BASELINE_CACHE_READ = 9_757_440


def summarize_telemetry(events: list[dict[str, Any]], *, label: str) -> dict[str, Any]:
    """Aggregate real client telemetry events normalized per 1,000 accepted source records.

    Book fragments sharing the same `source_record_id` count as ONE source record.
    """
    by_stage: dict[str, dict[str, int | None]] = {
        s: {
            "events": 0,
            "cache_read": 0,
            "uncached_input": 0,
            "output": 0,
            "reasoning": 0,
            "turns": 0,
            "tool_calls": 0,
            "retries": 0,
        }
        for s in STAGES
    }
    accepted_source_ids: set[str] = set()
    cache_growth: list[dict[str, int]] = []
    missing_fields: set[str] = set()
    total_wall_seconds = 0.0
    has_wall_seconds = False

    for batch_idx, ev in enumerate(events, 1):
        stage = str(ev.get("stage") or "translate")
        if stage not in by_stage:
            stage = "translate"
        bucket = by_stage[stage]
        bucket["events"] = (bucket["events"] or 0) + 1

        for rec_id in ev.get("accepted_source_ids") or []:
            accepted_source_ids.add(str(rec_id))

        for field in ("cache_read", "uncached_input", "output", "reasoning", "turns", "tool_calls", "retries"):
            val = ev.get(field)
            if val is None:
                missing_fields.add(field)
                bucket[field] = None if bucket[field] == 0 else bucket[field]
            elif bucket[field] is not None:
                bucket[field] += int(val)

        if ev.get("wall_seconds") is not None:
            has_wall_seconds = True
            total_wall_seconds += float(ev["wall_seconds"])
        else:
            missing_fields.add("wall_seconds")

        if stage == "translate":
            cr = ev.get("cache_read")
            if cr is not None:
                cache_growth.append({"batch": batch_idx, "cache_read": int(cr)})

    source_count = len(accepted_source_ids)
    scale = (1000.0 / source_count) if source_count > 0 else None

    def _per_1k(total: int | None) -> float | str:
        if total is None or scale is None:
            return "unknown"
        return round(total * scale, 1)

    totals: dict[str, int | str] = {}
    per_1k: dict[str, float | str] = {}
    for field in ("cache_read", "uncached_input", "output", "reasoning", "turns", "tool_calls", "retries"):
        vals = [
            by_stage[s][field]
            for s in STAGES
            if (by_stage[s]["events"] or 0) > 0 and by_stage[s][field] is not None
        ]
        if field in missing_fields and not vals:
            totals[field] = "unknown"
            per_1k[field] = "unknown"
        else:
            tot = sum(int(v) for v in vals if v is not None)
            totals[field] = tot
            per_1k[field] = _per_1k(tot)

    return {
        "label": label,
        "accepted_source_records": source_count,
        "wall_seconds": round(total_wall_seconds, 3) if has_wall_seconds else "unknown",
        "totals": totals,
        "per_1000_records": per_1k,
        "by_stage": by_stage,
        "cache_read_growth": cache_growth,
        "missing_telemetry_fields": sorted(missing_fields),
    }


def analytical_worker_comparison(
    *,
    total_batches: int = 50,
    base_context_tokens: int = 20_000,
    batch_delta_tokens: int = 3_000,
    worker_batch_limit: int = 8,
) -> dict[str, Any]:
    """Analytical comparison of single long session vs fresh-context workers (not live telemetry)."""
    long_total = sum(base_context_tokens + k * batch_delta_tokens for k in range(total_batches))
    worker_total = sum(
        base_context_tokens + (k % worker_batch_limit) * batch_delta_tokens
        for k in range(total_batches)
    )
    return {
        "kind": "analytical_model_not_live_telemetry",
        "total_batches": total_batches,
        "base_context_tokens": base_context_tokens,
        "batch_delta_tokens": batch_delta_tokens,
        "worker_batch_limit": worker_batch_limit,
        "single_session_cache_read": long_total,
        "workers_cache_read": worker_total,
        "reduction_percent": round((1.0 - worker_total / long_total) * 100.0, 1) if long_total else 0.0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="OPT-01..OPT-04 cache read & worker comparison report.")
    parser.add_argument("--long-log", type=Path, help="JSONL telemetry log for single long session")
    parser.add_argument("--workers-log", type=Path, help="JSONL telemetry log for fresh-context workers")
    parser.add_argument("--output", type=Path, help="Optional JSON output path")
    args = parser.parse_args()

    report: dict[str, Any] = {
        "readme_baseline": {
            "records": README_BASELINE_RECORDS,
            "cache_read_tokens": README_BASELINE_CACHE_READ,
            "cache_read_per_record": round(README_BASELINE_CACHE_READ / README_BASELINE_RECORDS, 1),
        },
        "analytical_projection": analytical_worker_comparison(),
        "live_runs": {},
    }
    for key, log_path in (("single_long_session", args.long_log), ("fresh_context_workers", args.workers_log)):
        if log_path is not None and log_path.is_file():
            events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            report["live_runs"][key] = summarize_telemetry(events, label=key)
        else:
            report["live_runs"][key] = {"status": "awaiting_live_telemetry"}

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
