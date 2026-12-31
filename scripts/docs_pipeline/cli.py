"""Unified cross-platform CLI for the EprjPhys Tutorial Automation Pipeline."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import PipelinePaths, doctor, inventory, privacy


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="docs_media.py",
        description="EprjPhys Tutorial Automation Production & Maintenance Pipeline CLI.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Override repository root path.",
    )
    parser.add_argument(
        "--local-dir",
        type=Path,
        default=None,
        help="Override ephemeral local pipeline directory.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # doctor
    p_doc = sub.add_parser(
        "doctor",
        help="Check Python, Playwright/Chrome, FFmpeg, VitePress, and iframe build.",
    )
    p_doc.add_argument(
        "--no-probe-browser",
        action="store_true",
        help="Skip launching headless Chrome.",
    )
    p_doc.add_argument("--json", action="store_true", help="Emit JSON output.")

    # init
    p_init = sub.add_parser(
        "init",
        help="Create ephemeral workspace dirs and build iframe/index.html if stale.",
    )
    p_init.add_argument("--json", action="store_true", help="Emit JSON output.")

    # run
    p_run = sub.add_parser("run", help="Plan or execute declarative tutorial scenes.")
    p_run.add_argument(
        "--changed",
        action="store_true",
        help="Select scenes impacted by git diff or input hash changes.",
    )
    p_run.add_argument(
        "--base",
        type=str,
        default=None,
        help="Git base ref for --changed comparison.",
    )
    p_run.add_argument(
        "--module",
        action="append",
        default=[],
        help="Filter by module key (repeatable).",
    )
    p_run.add_argument(
        "--doc",
        action="append",
        default=[],
        help="Filter by tutorial page or chapter (repeatable).",
    )
    p_run.add_argument(
        "--scene",
        action="append",
        default=[],
        help="Filter by scene_id (repeatable).",
    )
    p_run.add_argument("--all", action="store_true", help="Select all declarative scenes.")
    p_run.add_argument(
        "--tier",
        choices=("tier1-fixture", "tier2-backend", "tier3-host"),
        default=None,
        help="Filter scenes by execution tier.",
    )
    p_run.add_argument(
        "--retry-failed",
        action="store_true",
        help="Re-run scenes that failed in the last run.",
    )
    p_run.add_argument(
        "--plan",
        "--dry-run",
        dest="plan",
        action="store_true",
        help="Show execution plan without launching browser.",
    )
    p_run.add_argument(
        "--check",
        action="store_true",
        help="Run in staging + quality gates without modifying docs/guide/ or manifest.json.",
    )
    p_run.add_argument(
        "--cdp-url",
        type=str,
        default=None,
        help="CDP endpoint URL for Tier 3 JLC EDA Pro host automation.",
    )
    p_run.add_argument(
        "--remote-debugging-port",
        type=int,
        default=None,
        help="Localhost CDP debugging port for Tier 3 JLC EDA Pro host automation.",
    )
    p_run.add_argument("--json", action="store_true", help="Emit JSON output.")

    # sync
    p_sync = sub.add_parser(
        "sync",
        help="Update managed Markdown media regions and emit pending_review_diff.md.",
    )
    p_sync.add_argument(
        "--doc",
        action="append",
        default=[],
        help="Limit sync to specific tutorial page or chapter.",
    )
    p_sync.add_argument(
        "--check",
        action="store_true",
        help="Check if managed regions are in sync without writing.",
    )
    p_sync.add_argument("--json", action="store_true", help="Emit JSON output.")

    # verify
    p_ver = sub.add_parser(
        "verify",
        help="Verify docs links, UI ground-truth parity, privacy, and VitePress build.",
    )
    p_ver.add_argument(
        "--strict-build",
        action="store_true",
        help="Fail if VitePress build cannot run or fails.",
    )
    p_ver.add_argument("--json", action="store_true", help="Emit JSON output.")

    # report
    p_rep = sub.add_parser(
        "report",
        help="Generate or display tutorial inventory, coverage, and privacy report.",
    )
    p_rep.add_argument("--json", action="store_true", help="Emit JSON output.")

    return parser


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _lazy_import(module_name: str, feature_hint: str) -> Any:
    try:
        return importlib.import_module(f".{module_name}", package=__package__)
    except ModuleNotFoundError as exc:
        if exc.name in {f"{__package__}.{module_name}", module_name}:
            raise NotImplementedError(
                f"Pipeline module '{module_name}' ({feature_hint}) is not installed yet."
            ) from exc
        raise


def _select_scenes_for_plan(args: argparse.Namespace, paths: PipelinePaths) -> dict[str, Any]:
    rep = inventory.build_inventory(paths)
    scenes = rep.all_scenes

    if args.changed:
        try:
            inc = _lazy_import("incremental", "M4 incremental diff resolver")
            selected_ids = set(
                inc.resolve_changed_scenes(paths, base_ref=args.base)
            )
            scenes = [s for s in scenes if s.id in selected_ids]
        except NotImplementedError:
            # Fallback before M4: select all declared scenes when --changed is passed in plan mode
            pass

    if args.retry_failed:
        if paths.last_failed_path.is_file():
            failed_data = json.loads(paths.last_failed_path.read_text(encoding="utf-8"))
            failed_ids = set(failed_data.get("failed_scene_ids") or [])
            scenes = [s for s in scenes if s.id in failed_ids]
        else:
            scenes = []

    scene_to_module: dict[str, str] = {}
    for sf in rep.scene_files:
        for s in sf.scenes:
            scene_to_module[s.id] = sf.module

    if args.module:
        mods = set(args.module)
        scenes = [s for s in scenes if scene_to_module.get(s.id) in mods]

    if args.doc:
        doc_filters = set(args.doc)
        scenes = [
            s
            for s in scenes
            if (s.chapter and s.chapter in doc_filters)
            or any(any(f in dp for f in doc_filters) for dp in s.doc_pages)
        ]

    if args.scene:
        wanted = set(args.scene)
        scenes = [s for s in scenes if s.id in wanted]

    if args.tier:
        scenes = [s for s in scenes if s.tier == args.tier]

    return {
        "ok": True,
        "mode": "plan",
        "inventory": rep.summary_dict(),
        "selected_scenes": [
            {
                "id": s.id,
                "module": scene_to_module.get(s.id),
                "tier": s.tier,
                "chapter": s.chapter,
                "doc_pages": s.doc_pages,
                "outputs": s.declared_assets(),
            }
            for s in scenes
        ],
        "non_automatable_summary": {
            cat: sum(1 for e in rep.non_automatable.entries if e.category == cat)
            for cat in ("tier3-host", "reference-static", "text-only", "planned-automation")
        },
    }


def _cmd_doctor(args: argparse.Namespace, paths: PipelinePaths) -> int:
    result = doctor.run_doctor(paths, probe_browser=not args.no_probe_browser)
    if args.json:
        _print_json(result)
    else:
        print(f"EprjPhys Pipeline Doctor ({'OK' if result['ok'] else 'FAILED'})")
        print(f"  repo_root: {result['repo_root']}")
        print(f"  local_dir: {result['local_dir']}")
        for item in result["checks"]:
            print(f"  [{item['status'].upper():5s}] {item['name']}: {item['detail']}")
    return 0 if result["ok"] else 1


def _cmd_init(args: argparse.Namespace, paths: PipelinePaths) -> int:
    result = doctor.run_init(paths)
    if args.json:
        _print_json(result)
    else:
        print("EprjPhys Pipeline Init OK")
        print(f"  local_dir: {result['local_dir']}")
        print(f"  iframe:    {result['iframe_detail']}")
    return 0


def _cmd_run(args: argparse.Namespace, paths: PipelinePaths) -> int:
    if args.plan:
        plan = _select_scenes_for_plan(args, paths)
        if args.json:
            _print_json(plan)
        else:
            inv = plan["inventory"]
            print(
                f"Pipeline Plan: {len(plan['selected_scenes'])} selected scenes | "
                f"pages={inv['tracked_pages_count']} assets={inv['referenced_assets_count']} "
                f"uncovered=({len(inv['uncovered_pages'])}p, {len(inv['uncovered_assets'])}a)"
            )
            for sc in plan["selected_scenes"]:
                print(
                    f"  - [{sc['tier']}] {sc['id']} ({sc['module']}) "
                    f"-> {len(sc['outputs'])} outputs"
                )
        return 0

    runner = _lazy_import("runner", "M2 browser/backend execution engine")
    return int(runner.execute_cli_run(args, paths))


def _cmd_sync(args: argparse.Namespace, paths: PipelinePaths) -> int:
    doc_sync = _lazy_import("doc_sync", "M4 Markdown sync engine")
    return int(doc_sync.execute_cli_sync(args, paths))


def _cmd_verify(args: argparse.Namespace, paths: PipelinePaths) -> int:
    try:
        verifier = _lazy_import("verifier", "M4 documentation verifier")
        return int(verifier.execute_cli_verify(args, paths))
    except NotImplementedError as exc:
        if args.strict_build:
            raise
        # Basic M1 verification fallback: inventory coverage + privacy scan on docs/pipeline
        rep = inventory.build_inventory(paths)
        inventory.assert_full_coverage(rep, require_zero_pending=False)
        findings = privacy.scan_directory(paths.pipeline_dir, check_forbidden_docs=True)
        payload = {
            "ok": len(findings) == 0,
            "mode": "m1-baseline",
            "note": str(exc),
            "inventory": rep.summary_dict(),
            "privacy_findings": [f.to_dict() for f in findings],
        }
        if args.json:
            _print_json(payload)
        else:
            print(f"Baseline Verify ({'OK' if payload['ok'] else 'FAILED'}): {exc}")
        return 0 if payload["ok"] else 1


def _cmd_report(args: argparse.Namespace, paths: PipelinePaths) -> int:
    rep = inventory.build_inventory(paths)
    findings = privacy.scan_directory(paths.pipeline_dir, check_forbidden_docs=True)
    payload = {
        "ok": (
            not rep.uncovered_pages
            and not rep.uncovered_assets
            and not rep.asset_conflicts
            and not findings
        ),
        "inventory": rep.summary_dict(),
        "privacy_findings": [f.to_dict() for f in findings],
    }
    if args.json:
        _print_json(payload)
    else:
        inv = payload["inventory"]
        print("EprjPhys Tutorial Pipeline Inventory Report")
        print(f"  Chapter pages:     {inv['chapter_pages_count']}")
        print(f"  Tracked pages:     {inv['tracked_pages_count']}")
        print(f"  Markdown files:    {inv['all_markdown_files_count']}")
        print(f"  Referenced assets: {inv['referenced_assets_count']}")
        print(
            f"  Disk assets:       {inv['all_disk_assets_count']} "
            f"(orphans={inv['orphan_assets_count']})"
        )
        print(f"  Uncovered pages:   {len(inv['uncovered_pages'])}")
        print(f"  Uncovered assets:  {len(inv['uncovered_assets'])}")
        print(
            f"  Pending autom.:    {inv['pending_pages_count']} pages, "
            f"{inv['pending_assets_count']} assets"
        )
        print(f"  Privacy findings:  {len(findings)}")
    return 0 if payload["ok"] else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    paths = PipelinePaths.from_repo_root(args.repo_root, local_dir=args.local_dir)

    try:
        if args.command == "doctor":
            return _cmd_doctor(args, paths)
        if args.command == "init":
            return _cmd_init(args, paths)
        if args.command == "run":
            return _cmd_run(args, paths)
        if args.command == "sync":
            return _cmd_sync(args, paths)
        if args.command == "verify":
            return _cmd_verify(args, paths)
        if args.command == "report":
            return _cmd_report(args, paths)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except NotImplementedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
