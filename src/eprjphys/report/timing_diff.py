"""Offline JSONL timing aggregator and cross-version `--compare` diff helper.

Pure Python stdlib module within `eprjphys.report` (never imports `server`,
`mcp`, or `cli`). Consumes `schema_version=1` JSONL records produced by
`eprjphys.core.observability.TimingCollector` (or compatible JS extension logs),
computes nearest-rank p50/p95/max/count per operation bucket, and emits
structured cross-version delta tables and warnings.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA_VERSION: int = 1
MAX_LINE_CHARS: int = 1_000_000
MAX_RECORDS: int = 100_000


def nearest_rank_percentile(sorted_values: Sequence[float], pct: float) -> float:
    """Compute nearest-rank percentile on a non-empty ascending float sequence."""
    if not sorted_values:
        raise ValueError("Cannot compute percentile of an empty sequence.")
    if not (0.0 < pct <= 1.0):
        raise ValueError("pct must be in (0.0, 1.0].")
    idx = max(0, math.ceil(len(sorted_values) * pct) - 1)
    return float(sorted_values[min(idx, len(sorted_values) - 1)])


def summarize_samples(values: Sequence[float]) -> dict[str, Any]:
    """Return `{count, min_ms, p50_ms, p95_ms, max_ms}` for finite non-negative samples."""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return {"count": 0, "min_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(nearest_rank_percentile(ordered, 0.50), 3),
        "p95_ms": round(nearest_rank_percentile(ordered, 0.95), 3),
        "max_ms": round(ordered[-1], 3),
    }


def _is_finite_non_neg(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) >= 0.0
    )


def _is_non_neg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _extract_schema_version(record: Mapping[str, Any]) -> int | None:
    raw = record.get("schema_version")
    if raw is None:
        raw = record.get("schemaVersion")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def _normalize_operation_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    calls = raw.get("calls")
    completed = raw.get("completed")
    failed = raw.get("failed")
    pending = raw.get("pending")
    elapsed_ms = raw.get("elapsed_ms", raw.get("elapsedMs"))
    max_elapsed_ms = raw.get("max_elapsed_ms", raw.get("maxElapsedMs"))

    if not (_is_non_neg_int(calls) and _is_non_neg_int(completed) and _is_non_neg_int(failed)):
        return None
    if pending is None:
        pending = calls - completed
    if not _is_non_neg_int(pending):
        return None
    if completed > calls or failed > completed or pending != (calls - completed):
        return None
    if not (_is_finite_non_neg(elapsed_ms) and _is_finite_non_neg(max_elapsed_ms)):
        return None
    elapsed_f = round(float(elapsed_ms), 3)
    max_f = round(float(max_elapsed_ms), 3)
    if max_f > elapsed_f + 1e-6:
        return None
    return {
        "calls": calls,
        "completed": completed,
        "failed": failed,
        "pending": pending,
        "elapsed_ms": elapsed_f,
        "max_elapsed_ms": max_f,
    }


def _normalize_record(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    if _extract_schema_version(raw) != SCHEMA_VERSION:
        return None
    req_id = raw.get("request_id", raw.get("requestId"))
    path = raw.get("path")
    if not isinstance(req_id, str) or not req_id.strip() or len(req_id) > 256:
        return None
    if not isinstance(path, str) or not path.strip():
        return None

    total_ms = raw.get("total_elapsed_ms", raw.get("totalElapsedMs"))
    if not _is_finite_non_neg(total_ms):
        return None

    clock_source = str(raw.get("clock_source", raw.get("clockSource", "monotonic")))
    status = str(raw.get("status", "completed"))

    ops_raw = raw.get("operations")
    operations: dict[str, dict[str, Any]] = {}
    if isinstance(ops_raw, Mapping):
        for name, entry in ops_raw.items():
            if not isinstance(name, str) or not name.strip():
                continue
            normalized = _normalize_operation_entry(entry)
            if normalized is None:
                return None
            operations[name] = normalized

    return {
        "request_id": req_id.strip(),
        "path": path.strip(),
        "status": status,
        "clock_source": clock_source,
        "total_elapsed_ms": round(float(total_ms), 3),
        "operations": operations,
    }


def aggregate_timing_records(
    records: Iterable[Mapping[str, Any]],
    *,
    invalid_lines: int = 0,
) -> dict[str, Any]:
    """Aggregate `schema_version=1` timing records into per-bucket and per-path stats."""
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    conflicted_keys: set[tuple[str, str]] = set()
    invalid_count = int(invalid_lines)
    processed = 0

    for raw in records:
        if processed >= MAX_RECORDS:
            break
        if not isinstance(raw, Mapping):
            invalid_count += 1
            continue
        norm = _normalize_record(raw)
        if norm is None:
            invalid_count += 1
            continue
        processed += 1
        key = (norm["request_id"], norm["path"])
        if key in conflicted_keys:
            continue
        existing = seen.get(key)
        if existing is None:
            seen[key] = norm
        elif existing != norm:
            del seen[key]
            conflicted_keys.add(key)

    valid_records = list(seen.values())
    failed_requests = sum(1 for r in valid_records if r["status"] == "failed")
    timed_out_requests = sum(1 for r in valid_records if r["status"] == "timed_out")
    clock_fallback_requests = sum(
        1 for r in valid_records if r["clock_source"] in {"wall_fallback", "date-fallback"}
    )

    bucket_samples: dict[str, list[float]] = {}
    bucket_calls: dict[str, int] = {}
    bucket_failed: dict[str, int] = {}

    groups_raw: dict[str, list[dict[str, Any]]] = {}
    for rec in valid_records:
        groups_raw.setdefault(rec["path"], []).append(rec)
        for op_name, op_stats in rec["operations"].items():
            bucket_samples.setdefault(op_name, []).append(op_stats["elapsed_ms"])
            bucket_calls[op_name] = bucket_calls.get(op_name, 0) + op_stats["calls"]
            bucket_failed[op_name] = bucket_failed.get(op_name, 0) + op_stats["failed"]

    buckets_summary: dict[str, dict[str, Any]] = {}
    for op_name in sorted(bucket_samples):
        summary = summarize_samples(bucket_samples[op_name])
        summary["calls"] = bucket_calls[op_name]
        summary["failed_calls"] = bucket_failed[op_name]
        buckets_summary[op_name] = summary

    groups_summary: dict[str, dict[str, Any]] = {}
    for path_name in sorted(groups_raw):
        recs = groups_raw[path_name]
        g_bucket_samples: dict[str, list[float]] = {}
        g_bucket_calls: dict[str, int] = {}
        g_bucket_failed: dict[str, int] = {}
        for rec in recs:
            for op_name, op_stats in rec["operations"].items():
                g_bucket_samples.setdefault(op_name, []).append(op_stats["elapsed_ms"])
                g_bucket_calls[op_name] = g_bucket_calls.get(op_name, 0) + op_stats["calls"]
                g_bucket_failed[op_name] = g_bucket_failed.get(op_name, 0) + op_stats["failed"]
        g_buckets: dict[str, dict[str, Any]] = {}
        for op_name in sorted(g_bucket_samples):
            s = summarize_samples(g_bucket_samples[op_name])
            s["calls"] = g_bucket_calls[op_name]
            s["failed_calls"] = g_bucket_failed[op_name]
            g_buckets[op_name] = s
        groups_summary[path_name] = {
            "requests": len(recs),
            "failed": sum(1 for r in recs if r["status"] == "failed"),
            "timed_out": sum(1 for r in recs if r["status"] == "timed_out"),
            "clock_fallback": sum(
                1 for r in recs if r["clock_source"] in {"wall_fallback", "date-fallback"}
            ),
            "total_elapsed_ms": summarize_samples([r["total_elapsed_ms"] for r in recs]),
            "buckets": g_buckets,
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "timing_aggregate",
        "total_requests": len(valid_records),
        "failed_requests": failed_requests,
        "timed_out_requests": timed_out_requests,
        "conflicted_requests": len(conflicted_keys),
        "clock_fallback_requests": clock_fallback_requests,
        "invalid_lines": invalid_count,
        "buckets": buckets_summary,
        "groups": groups_summary,
    }


def aggregate_jsonl_files(paths: Sequence[Path]) -> dict[str, Any]:
    """Stream one or more JSONL timing files and return a `schema_version=1` aggregate."""
    records: list[dict[str, Any]] = []
    invalid_lines = 0

    for path in paths:
        with path.open("r", encoding="utf-8-sig") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                if len(stripped) > MAX_LINE_CHARS:
                    invalid_lines += 1
                    continue
                try:
                    parsed = json.loads(stripped)
                except json.JSONDecodeError:
                    invalid_lines += 1
                    continue
                if isinstance(parsed, dict):
                    records.append(parsed)
                else:
                    invalid_lines += 1
                if len(records) >= MAX_RECORDS:
                    break
        if len(records) >= MAX_RECORDS:
            break

    return aggregate_timing_records(records, invalid_lines=invalid_lines)


def _validate_bucket_summary(name: str, summary: Mapping[str, Any]) -> None:
    for field_name in ("min_ms", "p50_ms", "p95_ms", "max_ms"):
        if not _is_finite_non_neg(summary.get(field_name)):
            raise ValueError(f"Bucket '{name}' missing finite non-negative '{field_name}'.")
    if not _is_non_neg_int(summary.get("count")):
        raise ValueError(f"Bucket '{name}' missing non-negative integer 'count'.")
    mn = float(summary["min_ms"])
    p50 = float(summary["p50_ms"])
    p95 = float(summary["p95_ms"])
    mx = float(summary["max_ms"])
    if not (mn <= p50 <= p95 <= mx):
        raise ValueError(
            f"Bucket '{name}' violates monotonic quantiles: "
            f"min={mn}, p50={p50}, p95={p95}, max={mx}."
        )


def _validate_aggregate_schema(agg: Mapping[str, Any], label: str) -> None:
    if _extract_schema_version(agg) != SCHEMA_VERSION:
        raise ValueError(f"{label} aggregate must have schema_version={SCHEMA_VERSION}.")
    buckets = agg.get("buckets")
    if not isinstance(buckets, Mapping):
        raise ValueError(f"{label} aggregate missing 'buckets' mapping.")
    for name, summary in buckets.items():
        if not isinstance(summary, Mapping):
            raise ValueError(f"{label} bucket '{name}' must be a mapping.")
        _validate_bucket_summary(f"{label}.{name}", summary)


def _metric_delta(base_val: float, curr_val: float) -> dict[str, Any]:
    delta = round(curr_val - base_val, 3)
    pct = round((delta / base_val) * 100.0, 2) if base_val > 0.0 else None
    return {
        "baseline": round(base_val, 3),
        "current": round(curr_val, 3),
        "delta_ms": delta,
        "percent_change": pct,
    }


def compare_timing_aggregates(
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare two `schema_version=1` timing aggregates and produce a delta table."""
    _validate_aggregate_schema(baseline, "baseline")
    _validate_aggregate_schema(current, "current")

    warnings: list[str] = []
    base_total = int(baseline.get("total_requests", 0))
    curr_total = int(current.get("total_requests", 0))
    if base_total != curr_total:
        warnings.append(f"UNEQUAL_REQUEST_COUNTS:baseline={base_total},current={curr_total}")

    for prefix, agg in (("baseline", baseline), ("current", current)):
        for field_name in (
            "failed_requests",
            "timed_out_requests",
            "conflicted_requests",
            "clock_fallback_requests",
        ):
            val = int(agg.get(field_name, 0))
            if val > 0:
                warnings.append(f"{prefix}.{field_name}={val}")

    base_buckets: Mapping[str, Mapping[str, Any]] = baseline["buckets"]
    curr_buckets: Mapping[str, Mapping[str, Any]] = current["buckets"]
    all_buckets = sorted(set(base_buckets.keys()) | set(curr_buckets.keys()))

    bucket_deltas: dict[str, dict[str, Any]] = {}
    delta_table: list[dict[str, Any]] = []

    for name in all_buckets:
        b = base_buckets.get(name)
        c = curr_buckets.get(name)
        if b is None:
            warnings.append(f"NEW_BUCKET_IN_CURRENT:{name}")
            continue
        if c is None:
            warnings.append(f"MISSING_BUCKET_IN_CURRENT:{name}")
            continue

        p50_d = _metric_delta(float(b["p50_ms"]), float(c["p50_ms"]))
        p95_d = _metric_delta(float(b["p95_ms"]), float(c["p95_ms"]))
        max_d = _metric_delta(float(b["max_ms"]), float(c["max_ms"]))
        count_b = int(b["count"])
        count_c = int(c["count"])

        entry = {
            "bucket": name,
            "count": {"baseline": count_b, "current": count_c, "delta": count_c - count_b},
            "p50_ms": p50_d,
            "p95_ms": p95_d,
            "max_ms": max_d,
        }
        bucket_deltas[name] = entry
        delta_table.append(entry)

    delta_table.sort(key=lambda row: abs(float(row["p95_ms"]["delta_ms"])), reverse=True)

    group_deltas: dict[str, dict[str, Any]] = {}
    base_groups = baseline.get("groups", {})
    curr_groups = current.get("groups", {})
    if isinstance(base_groups, Mapping) and isinstance(curr_groups, Mapping):
        for path_name in sorted(set(base_groups.keys()) | set(curr_groups.keys())):
            bg = base_groups.get(path_name)
            cg = curr_groups.get(path_name)
            if not isinstance(bg, Mapping) or not isinstance(cg, Mapping):
                warnings.append(f"MISSING_COMPARISON_GROUP:{path_name}")
                continue
            bt = bg.get("total_elapsed_ms")
            ct = cg.get("total_elapsed_ms")
            if isinstance(bt, Mapping) and isinstance(ct, Mapping):
                group_deltas[path_name] = {
                    "requests": {
                        "baseline": int(bg.get("requests", 0)),
                        "current": int(cg.get("requests", 0)),
                    },
                    "p50_ms": _metric_delta(float(bt["p50_ms"]), float(ct["p50_ms"])),
                    "p95_ms": _metric_delta(float(bt["p95_ms"]), float(ct["p95_ms"])),
                    "max_ms": _metric_delta(float(bt["max_ms"]), float(ct["max_ms"])),
                }

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "timing_comparison",
        "warnings": warnings,
        "bucket_deltas": bucket_deltas,
        "group_deltas": group_deltas,
        "delta_table": delta_table,
    }


def format_delta_table(comparison: Mapping[str, Any]) -> str:
    """Format a comparison result as a concise Markdown delta table."""
    rows = comparison.get("delta_table", [])
    lines = [
        "| Bucket | Count (B -> C) | p50 ms (delta) | p95 ms (delta) | max ms (delta) |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        bucket = row["bucket"]
        cnt = row["count"]
        p50 = row["p50_ms"]
        p95 = row["p95_ms"]
        mx = row["max_ms"]
        lines.append(
            f"| {bucket} | {cnt['baseline']} -> {cnt['current']} "
            f"| {p50['baseline']:.3f} -> {p50['current']:.3f} ({p50['delta_ms']:+.3f}) "
            f"| {p95['baseline']:.3f} -> {p95['current']:.3f} ({p95['delta_ms']:+.3f}) "
            f"| {mx['baseline']:.3f} -> {mx['current']:.3f} ({mx['delta_ms']:+.3f}) |"
        )
    warnings = comparison.get("warnings", [])
    if warnings:
        lines.append("")
        lines.append("Warnings: " + ", ".join(str(w) for w in warnings))
    return "\n".join(lines)


def _load_aggregate_or_jsonl(path: Path) -> dict[str, Any]:
    if path.suffix.lower() == ".jsonl":
        return aggregate_jsonl_files([path])
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return aggregate_timing_records([])
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return aggregate_jsonl_files([path])
    if isinstance(parsed, dict) and parsed.get("kind") == "timing_aggregate":
        return parsed
    if isinstance(parsed, dict) and parsed.get("kind") == "timing_record":
        return aggregate_timing_records([parsed])
    raise ValueError(f"Unsupported timing file format in {path.name}.")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for offline JSONL aggregation and `--compare` cross-version diff."""
    parser = argparse.ArgumentParser(
        prog="eprjphys-timing-diff",
        description="Aggregate schema_version=1 timing JSONL files or compare two runs.",
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("BASELINE", "CURRENT"),
        help="Compare baseline and current aggregate JSON (or JSONL) files.",
    )
    parser.add_argument(
        "--table",
        action="store_true",
        help="Print a Markdown delta table instead of JSON (with --compare).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Optional output path to write JSON/table report.",
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        help="Input JSONL timing files to aggregate.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.compare:
        base_path = Path(args.compare[0])
        curr_path = Path(args.compare[1])
        comparison = compare_timing_aggregates(
            _load_aggregate_or_jsonl(base_path),
            _load_aggregate_or_jsonl(curr_path),
        )
        rendered = (
            format_delta_table(comparison)
            if args.table
            else json.dumps(comparison, indent=2, ensure_ascii=False)
        )
    else:
        if not args.inputs:
            parser.error("Provide one or more JSONL input files or use --compare BASELINE CURRENT.")
        aggregate = aggregate_jsonl_files(args.inputs)
        rendered = json.dumps(aggregate, indent=2, ensure_ascii=False)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        sys.stdout.write(rendered + "\n")
    return 0


__all__ = [
    "MAX_LINE_CHARS",
    "MAX_RECORDS",
    "SCHEMA_VERSION",
    "aggregate_jsonl_files",
    "aggregate_timing_records",
    "compare_timing_aggregates",
    "format_delta_table",
    "main",
    "nearest_rank_percentile",
    "summarize_samples",
]

if __name__ == "__main__":
    raise SystemExit(main())
