"""Independently rescore saved layout trials. Never edits boards or invokes a model or host."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from eprjphys.adapters.jlc_format_audit import audit_jlc_project_format
from eprjphys.mcp.project_cache import read_project
from eprjphys.services.layout_tools import read_placement_metadata
from eprjphys.solvers import layout_audit, layout_choice
from eprjphys.solvers.copper_dfm import run_copper_dfm
from eprjphys.solvers.route_style import analyze_route_style


def skill_digest(root: Path) -> str:
    if not (root / "SKILL.md").is_file():
        raise ValueError("Expected a complete skill directory.")
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.md"), key=lambda p: p.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _read(path):
    if not path.is_file() or path.suffix.lower() not in (".epro2", ".epcb2", ".kicad_pcb"):
        raise ValueError("Use one saved single-board file per trial.")
    project = read_project(path)
    project.require_single()
    metadata = read_placement_metadata(path, project.board)
    locations = {c.refdes: (c.layer, c.x_mm, c.y_mm, c.angle_deg) for c in project.board.components}
    if not locations or len(locations) != len(project.board.components) or "" in locations:
        raise ValueError("A layout trial requires unique populated designators.")
    locked = {ref for ref, item in metadata.items() if item.get("locked") is True}
    return project, locations, locked


def _invariants(original, candidate, anchors):
    start, initial, locks = original
    end, final, saved_locks = candidate
    a, b = start.board, end.board

    def parts(board):
        return Counter((c.refdes, c.value, c.footprint, c.dnp) for c in board.components)

    def pads(board):
        return Counter((p.refdes, p.pin, p.net, p.plated, p.drill_mm) for p in board.pads)

    checks = {
        "components": parts(a) == parts(b),
        "pad_nets": pads(a) == pads(b),
        "outline": a.outline is not None and a.outline == b.outline,
        "stackup": bool(a.stackup) and a.stackup == b.stackup,
        "rules": a.design_rules == b.design_rules and a.net_classes == b.net_classes,
        "keepouts": a.keepouts == b.keepouts,
        "locks_preserved": locks <= saved_locks,
        "fixed_poses": all(initial[ref] == final.get(ref) for ref in locks | anchors),
    }
    if start.path.suffix.lower() == ".epro2":
        checks["other_project_data"] = end.path.suffix.lower() == ".epro2" and _other_data(
            start
        ) == _other_data(end)
    return checks


def _other_data(project):
    """For copy trials, also check untouched raw library/schematic documents and ZIP members."""
    from eprjphys.adapters.jlc_eprj3 import _check_zip_archive_metadata, _open_archive
    from eprjphys.adapters.jlc_records import RecordReader, decode_payload

    (doc,) = project.documents
    members = []
    with _open_archive(project.path) as archive:
        _check_zip_archive_metadata(archive.infolist())
        for info in archive.infolist():
            data = archive.read(info)
            if info.filename == doc.member:
                records = data.splitlines(keepends=True)
                non_pcb = bytearray()
                start = 0
                for n, kind, _, payload in RecordReader(records, strict=True):
                    if kind == "DOCHEAD":
                        if start is not None:
                            non_pcb.extend(b"".join(records[start : n - 1]))
                        _, head = decode_payload(payload)
                        start = None if head.get("docType") == "PCB" else n - 1
                if start is not None:
                    non_pcb.extend(b"".join(records[start:]))
                data = non_pcb
            members.append((info.filename, hashlib.sha256(data).digest()))
    return sorted(members)


def _return_vias(board, target_mm):
    from eprjphys.solvers.stitch_coverage import measure_board_return_vias

    audit = measure_board_return_vias(board, target_distance_mm=target_mm)
    return {
        "scope": "Geodesic screen of non-ground vias with at least two connected layers.",
        "target_mm": audit.target_distance_mm,
        "pixel_mm": 0.1,
        "assessed": len(audit.targets) - audit.exempt_count,
        "exempt": audit.exempt_count,
        "no_modeled_path": sum(not math.isfinite(t.distance_mm) for t in audit.unserved),
        "over_target": sum(math.isfinite(t.distance_mm) for t in audit.unserved),
        "unserved_by_net": dict(sorted(Counter(t.via.net for t in audit.unserved).items())),
    }


def _fixed_metal(board):
    return (
        board.traces,
        [v for v in board.vias if not v.is_tht_pad],
        board.polygons,
        board.pours,
    )


def _guard(task, result, reference):
    """Check scope and integrity only. Never convert a clean comparison to acceptance."""
    failures = list(result["violated"])
    if result["new_format_errors"]:
        failures.append("new_format_errors")
    if task == "review" and result["file_sha256"] != reference["file_sha256"]:
        failures.append("review_modified_file")
    if task == "placement" and not result["routing_unchanged"]:
        failures.append("placement_changed_routing")
    if task == "route" and result["open_net_count"]:
        failures.append("open_nets")
    return failures


def evaluate(original, path, *, anchors=(), routing=None, return_via_mm=None):
    """Measure actual saved state. A screening result is never a native DRC verdict."""
    trial = _read(path)
    project, locations, _ = trial
    if not set(anchors) <= original[1].keys():
        raise ValueError("Anchor not present on the source board.")
    board = project.board
    checks = _invariants(original, trial, set(anchors))
    dfm = run_copper_dfm(board, placed_only=False)
    errors = [r for r in dfm["findings"] if r["severity"] == "error"]
    groups = {
        row["nets"][0]: int(row["metrics"]["measured_value"])
        for row in errors
        if row["code"] == "D004"
    }
    style = analyze_route_style(board, limit=0)
    report = layout_audit.audit(board, routing=routing)
    choice = layout_choice.select(report, [])["candidates"][0]
    fmt = None
    issues = []
    if path.suffix.lower() in (".epcb2", ".epro2"):
        rows = audit_jlc_project_format(path).findings
        fmt = dict(Counter(row.code for row in rows))
        issues = [
            (r.code, r.record_type, r.record_id, r.message) for r in rows if r.severity == "error"
        ]
    result = {
        "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "invariants": checks,
        "violated": [name for name, match in checks.items() if not match],
        "format_findings": fmt,
        "format_errors": issues,
        "routing_unchanged": _fixed_metal(board) == _fixed_metal(original[0].board),
        "moved_parts": sum(original[1].get(ref) != pos for ref, pos in locations.items()),
        "dfm_errors": dict(sorted(Counter(r["code"] for r in errors).items())),
        "dfm_skipped": dfm["skipped"],
        "body_overhangs": sorted(
            {ref for r in errors if r["code"] == "D014" for ref in r["refdes"]}
        ),
        "open_groups": groups,
        "open_net_count": len(groups),
        "excess_pad_groups": sum(n - 1 for n in groups.values()),
        "style": style["metrics"],
        "coverage": style["coverage"],
        "functional": {
            "hard_findings": choice["costs"]["hard"],
            "findings": report["functional_findings"],
            "unknown": report["functional_unknown"],
            "pair_checks": report["route_quality"]["pairs"],
            "trunks": report["route_quality"]["trunks"],
            "return_checks": report["route_quality"]["returns"],
            "diff_geometry": report["diff_geometry"]["counts_by_rule"],
            "blocking_geometry": report["diff_geometry"]["blocking_count"],
        },
        "native_drc": "not_run",
    }
    if return_via_mm is not None:
        result["return_vias"] = _return_vias(board, return_via_mm)
    project.confirm_current()
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--task", choices=("route", "partial", "placement", "review"), default="route"
    )
    parser.add_argument(
        "--enforce",
        action="store_true",
        help="Exit 1 for integrity/scope failures. This never grants physical or native signoff.",
    )
    parser.add_argument(
        "--source-sha256", help="Pin the untouched input captured before the trial."
    )
    parser.add_argument(
        "--trial", action="append", nargs=3, required=True, metavar=("NAME", "SKILL_DIR", "BOARD")
    )
    parser.add_argument("--fixed", action="append", default=[], help="Additional fixed reference.")
    parser.add_argument("--signal-pair", action="append", nargs=2, default=[])
    parser.add_argument("--trunk", action="append", nargs=2, default=[])
    parser.add_argument("--return-path", action="append", nargs=2, default=[])
    parser.add_argument("--return-via-mm", type=float, help="Screen via returns at this distance.")
    args = parser.parse_args(argv)
    start = _read(args.source)
    reference = evaluate(start, args.source, anchors=args.fixed, return_via_mm=args.return_via_mm)
    if args.source_sha256 and reference["file_sha256"] != args.source_sha256.lower():
        parser.error("Source SHA-256 mismatch. Restore the actual starting board.")
    routing = dict(pairs=args.signal_pair, trunks=args.trunk, returns=args.return_path)
    trials = []
    for name, skill, board in args.trial:
        path = Path(board)
        if (args.task != "review" and path.resolve() == args.source.resolve()) or any(
            t["name"] == name for t in trials
        ):
            parser.error("Use distinct trial labels and separate candidate files.")
        result = evaluate(
            start, path, anchors=args.fixed, routing=routing, return_via_mm=args.return_via_mm
        )
        result["increased_format_counts"] = dict(
            Counter(result["format_findings"] or {}) - Counter(reference["format_findings"] or {})
        )
        result["new_format_errors"] = list(
            (Counter(result["format_errors"]) - Counter(reference["format_errors"])).elements()
        )
        result["guard_failures"] = _guard(args.task, result, reference)
        result.update(name=name, skill_sha256=skill_digest(Path(skill)))
        trials.append(result)
    start[0].confirm_current()
    print(
        json.dumps(
            {
                "schema": "eprjphys.layout-eval.v1",
                "task": args.task,
                "source": reference,
                "trial_routing": routing,
                "trials": trials,
                "scope": (
                    "Local checks only. Source uses auto endpoints. Compare trials with the "
                    "same explicit endpoints. Open groups are measured even on an unplaced board. "
                    "Check the agent trace, physical limits, fills and native DRC separately. "
                    "The optional exit code checks integrity and scope only. No aggregate score."
                ),
            },
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
    )
    return int(args.enforce and any(t["guard_failures"] for t in trials))


if __name__ == "__main__":
    raise SystemExit(main())
