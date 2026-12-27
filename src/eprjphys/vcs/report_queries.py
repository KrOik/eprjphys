"""Read CI evidence through the hardware repository, including pre-archive ledger rows."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from eprjphys.vcs.store import HardwareRepo


def page(rows: list, args: dict) -> dict:
    start = max(0, int(args.get("offset", 0)))
    limit = max(0, int(args.get("limit", 25)))
    stop = start + limit
    return {
        "total": len(rows),
        "offset": start,
        "next_offset": stop if stop < len(rows) else None,
        "items": rows[start:stop],
    }


def _select(repo: HardwareRepo, args: dict, *, base=False) -> dict:
    ref = args.get("base_ref" if base else "commit_id")
    digest = args.get("base_report_id" if base else "report_id")
    if base and not (ref or digest):
        raise ValueError("Specify base_ref or base_report_id.")
    rows = repo.read_ledger(commit_id=ref, limit=0)
    for row in reversed(rows):
        if args.get("target") and row.get("target") != args["target"]:
            continue
        if digest and row.get("report_id") != digest:
            continue
        if row.get("target") and "exit_code" in row:
            return row
    raise ValueError("No matching CI record in this hardware repository.")


def _load(repo: HardwareRepo, row: dict) -> dict:
    if not row.get("report_id"):
        raise ValueError("Historical ledger only. No archived findings for this run.")
    data = json.loads(repo.get_blob(row["report_id"]))
    for key in ("source_sha256", "target", "conditions_hash"):
        if data.get(key) != row.get(key):
            raise ValueError("Report does not match ledger: " + key)
    return data


def _key(item):
    # Group duplicates as a multiset. A changed severity or blocking state is visible.
    fields = (
        "stage",
        "rule_id",
        "code",
        "severity",
        "blocks_signoff",
        "net",
        "layer",
        "refdes",
        "record_id",
        "x_mm",
        "y_mm",
        "message",
    )
    return json.dumps([item.get(k) for k in fields], sort_keys=True, ensure_ascii=False)


def _metrics(values: dict, path=()):
    for key, value in values.items():
        parts = (*path, key)
        if isinstance(value, dict):
            yield from _metrics(value, parts)
        elif type(value) in (int, float):
            yield ".".join(parts), value


def finding_page(report, args):
    group = "waived_findings" if args.get("waived") else "findings"
    rows = [
        item
        for item in report.get(group, [])
        if all(k not in args or item.get(k) == args[k] for k in ("severity", "stage"))
        and ("blocking" not in args or item.get("blocks_signoff") == args["blocking"])
    ]
    return {"group": group, **page(rows, args)}


def read_gate(action: str, args: dict[str, Any]) -> dict:
    repo = HardwareRepo(args["repo_root"])
    row = _select(repo, args)
    info = {**row, "details_available": bool(row.get("report_id"))}
    if action == "scorecard":
        if info["details_available"]:
            report = _load(repo, row)
            info.update(
                {k: report.get(k) for k in ("stages", "signoff", "source_integrity_verified")}
            )
            if "release_review" in report:
                info["release_review"] = report["release_review"]
            if "design_review" in report:
                info["design_review"] = report["design_review"]
        return info
    if action == "findings":
        if not info["details_available"]:
            return {
                "ok": False,
                "error_code": "REPORT_NOT_ARCHIVED",
                "record": info,
                "error": "Only summary metrics were recorded. No archived finding list.",
            }
        report = _load(repo, row)
        return {"report_id": row["report_id"], **finding_page(report, args)}

    base_repo = HardwareRepo(args["base_repo_root"]) if args.get("base_repo_root") else repo
    base = _select(base_repo, args, base=True)
    before = dict(_metrics(base.get("metrics") or {}))
    after = dict(_metrics(row.get("metrics") or {}))
    result = {
        "base": base.get("report_id"),
        "report_id": row.get("report_id"),
        "base_commit": base["commit_id"],
        "commit_id": row["commit_id"],
        "same_target": base["target"] == row["target"],
        "same_conditions": bool(base.get("conditions_hash"))
        and (base.get("conditions_hash") == row.get("conditions_hash")),
        "metric_changes": {
            k: {"before": before[k], "after": after[k], "delta": after[k] - before[k]}
            for k in sorted(before.keys() & after.keys())
            if before[k] != after[k]
        },
        "details_available": bool(base.get("report_id") and row.get("report_id")),
    }
    result["comparable"] = result["same_target"] and result["same_conditions"]
    if result["comparable"]:
        from eprjphys.vcs.metric_catalog import quality_direction

        directions = {"improved": [], "degraded": []}
        for k, v in result["metric_changes"].items():
            direction = quality_direction(k, v["delta"])
            if direction == "neutral" and k.startswith("review."):
                sub = k.removeprefix("review.")
                if sub.endswith(("_errors", "_warnings", "_findings", "_blocking", "_conflicts")):
                    direction = "improved" if v["delta"] < 0 else "degraded"
            if direction in directions:
                directions[direction].append(k)
        result.update(directions)
    if not result["comparable"]:
        result["comparison_note"] = "Changed target or conditions. Deltas are descriptive only."
    if not result["details_available"]:
        return result
    pending = defaultdict(list)
    for item in _load(base_repo, base)["findings"]:
        pending[_key(item)].append(item)
    added = []
    for item in _load(repo, row)["findings"]:
        matches = pending[_key(item)]
        if matches:
            matches.pop()
        else:
            added.append({"change": "added", "finding": item})
    removed = [
        {"change": "removed", "finding": item} for group in pending.values() for item in group
    ]
    return {**result, "added": len(added), "removed": len(removed), **page(added + removed, args)}
