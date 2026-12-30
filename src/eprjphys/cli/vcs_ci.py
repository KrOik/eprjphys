"""CLI domain handlers for `vcs` and `ci` (including local structural gates)."""

from __future__ import annotations

import argparse
import contextlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eprjphys.cli.common import (
    add_json_arg,
    add_pretty_arg,
    add_repo_arg,
    load_json_mapping,
    refuse_overwrite,
    report_limit,
)

Resolver = Callable[[str], Any]

LOCAL_GATE_ACTIONS: frozenset[str] = frozenset(
    {"pads", "dfm", "collision", "assertions", "electrical"}
)


# ---------------------------------------------------------------------------
# Human output formatters
# ---------------------------------------------------------------------------


def format_vcs_human(action: str, payload: dict[str, Any], *, resolve: Resolver) -> str:
    if action == "init":
        state = "Initialized" if payload.get("created") else "Already initialized"
        return (
            f"{state} Hardware VCS repository on branch '{payload.get('branch')}' "
            f"(head={payload.get('head') or 'none'})"
        )
    if action == "status":
        lines = [
            f"Branch: {payload.get('branch') or 'detached'}",
            f"HEAD:   {payload.get('head_commit_id') or '(none)'}",
            f"State:  {payload.get('state', 'unknown')}",
        ]
        if payload.get("board_relpath"):
            lines.append(f"Board:  {payload['board_relpath']}")
        locks = payload.get("active_locks") or []
        lines.append(f"Locks:  {len(locks)} active")
        for lk in locks:
            lines.append(
                f"  - {lk.get('target')} owner={lk.get('owner')} "
                f"id={lk.get('lock_id')} expires={lk.get('expires_at_utc')}"
            )
        return "\n".join(lines)
    if action == "commit":
        return (
            f"[{payload.get('branch') or 'detached'} {payload.get('commit_id')}] "
            f"{payload.get('message')} ({payload.get('board_relpath')})"
        )
    if action == "log":
        commits = payload.get("commits") or []
        if not commits:
            return "No commits yet."
        lines = []
        for c in commits:
            tags = c.get("tags") or []
            tag_str = f" [tags: {', '.join(tags)}]" if tags else ""
            checks = c.get("checks") or {}
            chk_str = (
                " [checks: " + ", ".join(f"{k}={v}" for k, v in sorted(checks.items())) + "]"
                if checks
                else ""
            )
            lines.append(
                f"{c.get('commit_id')}  {c.get('timestamp_utc')}  "
                f"<{c.get('author')}>  {c.get('message')}{tag_str}{chk_str}"
            )
        return "\n".join(lines)
    if action == "branch":
        if payload.get("deleted"):
            return f"Deleted branch {payload['name']}"
        if "branches" in payload:
            lines = []
            for br in payload["branches"]:
                mark = "*" if br.get("is_current") else " "
                lines.append(f"{mark} {br.get('name')} ({br.get('commit_id') or 'unborn'})")
            return "\n".join(lines) or "No branches."
        return (
            f"Branch '{payload.get('branch') or payload.get('name')}' "
            f"({payload.get('commit_id') or 'unborn'})"
        )
    if action == "tag":
        if "tags" in payload:
            lines = [
                f"{t.get('name')} -> {t.get('commit_id')} "
                f"(verified={'yes' if t.get('checks_verified') else 'no'})"
                for t in payload["tags"]
            ]
            return "\n".join(lines) or "No tags."
        return (
            f"Created tag '{payload.get('name')}' -> {payload.get('commit_id')} "
            f"(verified={'yes' if payload.get('checks_verified') else 'no'})"
        )
    if action == "checkout":
        return (
            f"Checked out {payload.get('commit_id')} -> {payload.get('output_path')} "
            f"({payload.get('bytes_written')} bytes, sha256 verified)"
        )
    if action == "lock":
        return (
            f"Locked {payload.get('target')} by {payload.get('owner')} "
            f"(id={payload.get('lock_id')}, expires={payload.get('expires_at_utc')})"
        )
    if action == "unlock":
        if not payload.get("released"):
            return f"No matching lock found for {payload.get('target')}."
        lk = payload.get("lock") or {}
        return f"Released lock {lk.get('lock_id')} on {lk.get('target')}."
    if action == "locks":
        locks = payload.get("locks") or []
        if not locks:
            return "No locks."
        return "\n".join(
            f"{lk.get('lock_id')}  {lk.get('target')}  owner={lk.get('owner')}  "
            f"expired={lk.get('expired')}  expires={lk.get('expires_at_utc')}"
            for lk in locks
        )
    if action == "diff":
        summary = payload.get("summary") or {}
        rc = summary.get("risk_counts") or {}
        lines = [
            f"Semantic Diff: {payload.get('base')} -> {payload.get('head')}",
            (
                f"Changes: {summary.get('total_changes', 0)} "
                f"(critical={rc.get('critical', 0)}, high={rc.get('high', 0)}, "
                f"medium={rc.get('medium', 0)}, low={rc.get('low', 0)})"
            ),
        ]
        for key, path_val in sorted((payload.get("artifacts") or {}).items()):
            lines.append(f"Artifact [{key}]: {path_val}")
        return "\n".join(lines)
    if action == "ledger":
        entries = payload.get("entries") or []
        if not entries:
            return "Ledger is empty."
        return "\n".join(
            f"{e.get('timestamp_utc')}  branch={e.get('branch')}  "
            f"commit={e.get('commit_id')}  target={e.get('target', '-')}  "
            f"status={e.get('status', '-')}"
            for e in entries
        )
    return resolve("dumps_canonical")(payload)


def format_ci_human(action: str, payload: dict[str, Any]) -> str:
    if action == "init":
        written = payload.get("written") or []
        skipped = payload.get("skipped") or []
        lines = [f"Scaffolded CI templates in {payload.get('out_dir')}:"]
        for p in written:
            lines.append(f"  + {p}")
        for p in skipped:
            lines.append(f"  ~ {p} (exists; use --force to overwrite)")
        return "\n".join(lines)
    status = str(payload.get("status") or "unknown").upper()
    lines = [
        f"EprjPhys CI [{payload.get('target')}] -> {status} "
        f"(exit_code={payload.get('exit_code')}, project={payload.get('project')}, "
        f"board={payload.get('board')})",
    ]
    for st in payload.get("stages") or []:
        lines.append(
            f"  - {st.get('id')}: {str(st.get('status') or '').upper()} "
            f"(findings={st.get('finding_count', 0)}, {st.get('duration_ms', 0)} ms)"
        )
    signoff = payload.get("signoff")
    if isinstance(signoff, dict) and signoff.get("level"):
        skipped_bits = [f"{s} (optional)" for s in signoff.get("optional_skipped") or []]
        skipped_bits += [f"{s} (REQUIRED)" for s in signoff.get("required_skipped") or []]
        lines.append(
            f"Sign-off: {str(signoff['level']).upper()} "
            f"({signoff.get('stages_executed')}/{signoff.get('stages_total')} stages executed"
            + (f"; skipped: {', '.join(skipped_bits)}" if skipped_bits else "")
            + f"; waived={signoff.get('waived_count', 0)}; "
            f"policy {signoff.get('blocking_policy')})"
        )
    findings = payload.get("findings") or []
    if findings:
        lines.append(f"Findings ({len(findings)} active):")
        for f in findings[:10]:
            coords = (
                f" ({f['x_mm']}, {f['y_mm']} mm)"
                if (f.get("x_mm") is not None and f.get("y_mm") is not None)
                else ""
            )
            lines.append(
                f"  [{str(f.get('severity') or '').upper()}] {f.get('rule_id')}{coords}: "
                f"{f.get('message')}"
            )
    for k, v in sorted((payload.get("artifacts") or {}).items()):
        lines.append(f"Artifact [{k}]: {v}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Parser registration
# ---------------------------------------------------------------------------


def register_vcs(vcs_sub: Any) -> None:
    vcs_init_p = vcs_sub.add_parser(
        "init", help="Initialize a local .eprjphys Hardware VCS repo."
    )
    add_repo_arg(vcs_init_p)
    vcs_init_p.add_argument("--branch", type=str, default="main", help="Default branch name.")
    add_json_arg(vcs_init_p)

    vcs_status_p = vcs_sub.add_parser(
        "status",
        help="Show active branch, HEAD commit, SVN locks, and optional board dirty state.",
    )
    vcs_status_p.add_argument(
        "board",
        metavar="BOARD_PATH",
        nargs="?",
        type=Path,
        default=None,
        help="Optional working board path.",
    )
    add_repo_arg(vcs_status_p)
    add_json_arg(vcs_status_p)

    vcs_commit_p = vcs_sub.add_parser(
        "commit", help="Snapshot and commit a board revision into the content-addressed store."
    )
    vcs_commit_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Board file or directory to commit."
    )
    vcs_commit_p.add_argument("-m", "--message", type=str, required=True, help="Commit message.")
    add_repo_arg(vcs_commit_p)
    vcs_commit_p.add_argument("--author", type=str, default="engineer", help="Commit author.")
    vcs_commit_p.add_argument("--owner", type=str, default=None, help="Lock owner identity.")
    vcs_commit_p.add_argument("--lock-token", type=str, default=None, help="Active lock_id token.")
    vcs_commit_p.add_argument(
        "--require-lock",
        action="store_true",
        help="Require an active exclusive lock lease held by owner before committing.",
    )
    add_json_arg(vcs_commit_p)

    vcs_log_p = vcs_sub.add_parser("log", help="Show commit timeline with tags and CI badges.")
    add_repo_arg(vcs_log_p)
    vcs_log_p.add_argument("--ref", type=str, default=None, help="Starting ref (default: HEAD).")
    vcs_log_p.add_argument(
        "--limit", type=report_limit, default=20, help="Maximum commits to display."
    )
    add_json_arg(vcs_log_p)

    vcs_branch_p = vcs_sub.add_parser("branch", help="List, create, or switch branches.")
    vcs_branch_p.add_argument(
        "name", nargs="?", type=str, default=None, help="Optional branch name to create/switch."
    )
    add_repo_arg(vcs_branch_p)
    vcs_branch_p.add_argument(
        "--switch",
        action="store_true",
        help="Switch HEAD to the named branch (creating it first if it does not exist).",
    )
    vcs_branch_p.add_argument(
        "--start-ref", type=str, default=None, help="Base ref for a newly created branch."
    )
    vcs_branch_p.add_argument(
        "--delete", action="store_true", help="Delete an inactive unprotected branch."
    )
    add_json_arg(vcs_branch_p)

    vcs_tag_p = vcs_sub.add_parser(
        "tag", help="List or create release tags with optional CI check gate and waiver."
    )
    vcs_tag_p.add_argument(
        "name", nargs="?", type=str, default=None, help="Optional tag name to create."
    )
    add_repo_arg(vcs_tag_p)
    vcs_tag_p.add_argument("--ref", type=str, default="HEAD", help="Target ref (default: HEAD).")
    vcs_tag_p.add_argument(
        "--require-checks",
        action="store_true",
        help="Require recorded CI checks on the target commit to pass.",
    )
    vcs_tag_p.add_argument(
        "--required-check",
        action="append",
        default=[],
        help="Specific required check name (repeatable).",
    )
    vcs_tag_p.add_argument(
        "--waiver-reason", type=str, default=None, help="Audited waiver reason for gate bypass."
    )
    vcs_tag_p.add_argument(
        "--approved-by", type=str, default=None, help="Approver identity for audited tag waiver."
    )
    vcs_tag_p.add_argument(
        "--waiver-expires",
        type=str,
        default=None,
        help="Optional waiver expiration date (YYYY-MM-DD).",
    )
    add_json_arg(vcs_tag_p)

    vcs_checkout_p = vcs_sub.add_parser(
        "checkout", help="Restore exact byte-verified board artifact for a VCS ref."
    )
    vcs_checkout_p.add_argument("ref", type=str, help="Commit ID, branch, tag, or HEAD~N.")
    vcs_checkout_p.add_argument("--out", type=Path, required=True, help="Destination output path.")
    vcs_checkout_p.add_argument(
        "--force", action="store_true", help="Overwrite the destination if it already exists."
    )
    add_repo_arg(vcs_checkout_p)
    add_json_arg(vcs_checkout_p)

    vcs_lock_p = vcs_sub.add_parser(
        "lock", help="Acquire an SVN-style exclusive binary lock lease on a board target."
    )
    vcs_lock_p.add_argument("target", type=str, help="Board target path to lock.")
    vcs_lock_p.add_argument("--owner", type=str, required=True, help="Lock owner identity.")
    vcs_lock_p.add_argument("--reason", type=str, default="", help="Lock reason / task note.")
    vcs_lock_p.add_argument(
        "--scope", type=str, default="board", help="Lock scope (default: board)."
    )
    vcs_lock_p.add_argument("--ttl", type=int, default=3600, help="Lock TTL in seconds.")
    vcs_lock_p.add_argument("--base-sha", type=str, default=None, help="Optional base SHA-256 pin.")
    vcs_lock_p.add_argument("--force", action="store_true", help="Force-steal existing lock.")
    add_repo_arg(vcs_lock_p)
    add_json_arg(vcs_lock_p)

    vcs_unlock_p = vcs_sub.add_parser("unlock", help="Release an SVN-style binary lock lease.")
    vcs_unlock_p.add_argument("target", type=str, help="Locked board target path.")
    vcs_unlock_p.add_argument("--owner", type=str, default=None, help="Lock owner identity.")
    vcs_unlock_p.add_argument("--lock-id", type=str, default=None, help="Specific lock_id.")
    vcs_unlock_p.add_argument(
        "--force", action="store_true", help="Force-release another owner's lock."
    )
    add_repo_arg(vcs_unlock_p)
    add_json_arg(vcs_unlock_p)

    vcs_locks_p = vcs_sub.add_parser(
        "locks", help="List active (or expired) binary board locks."
    )
    add_repo_arg(vcs_locks_p)
    vcs_locks_p.add_argument(
        "--include-expired", action="store_true", help="Include expired lock leases."
    )
    add_json_arg(vcs_locks_p)

    vcs_diff_p = vcs_sub.add_parser(
        "diff",
        help="Semantic PCB diff (BOM, placement, netlist, copper, optional physics & 2D HTML).",
    )
    vcs_diff_p.add_argument("base", type=str, help="Base VCS ref or board path.")
    vcs_diff_p.add_argument("head", type=str, help="Head VCS ref or board path.")
    add_repo_arg(vcs_diff_p)
    vcs_diff_p.add_argument(
        "--with-physics",
        action="store_true",
        help="Run physics diff and attach cause-and-effect attribution.",
    )
    vcs_diff_p.add_argument("--dx-mm", type=float, default=0.5, help="FVM grid spacing in mm.")
    vcs_diff_p.add_argument(
        "--coupled", action="store_true", help="Enable coupled electro-thermal physics diff."
    )
    vcs_diff_p.add_argument("--intent", type=Path, default=None, help="Optional power-intent.yaml.")
    vcs_diff_p.add_argument(
        "--limit", type=report_limit, default=20, help="Maximum ECN items in summary."
    )
    vcs_diff_p.add_argument(
        "--out-html", type=Path, default=None, help="Write 100%% offline 2D visual diff HTML."
    )
    vcs_diff_p.add_argument(
        "--out-md", type=Path, default=None, help="Write ECN Markdown summary report."
    )
    vcs_diff_p.add_argument("--out-csv", type=Path, default=None, help="Write ECN CSV table.")
    add_json_arg(vcs_diff_p)

    vcs_ledger_p = vcs_sub.add_parser(
        "ledger", help="Inspect append-only QoR & CI metric ledger history."
    )
    add_repo_arg(vcs_ledger_p)
    vcs_ledger_p.add_argument("--branch", type=str, default=None, help="Filter by branch name.")
    vcs_ledger_p.add_argument("--commit-id", type=str, default=None, help="Filter by commit ID.")
    vcs_ledger_p.add_argument(
        "--limit", type=report_limit, default=50, help="Maximum entries to return."
    )
    add_json_arg(vcs_ledger_p)


def register_ci(ci_sub: Any) -> None:
    ci_init_p = ci_sub.add_parser(
        "init", help="Scaffold eprjphys.yaml and CI provider workflow YAML files."
    )
    ci_init_p.add_argument(
        "--board-path",
        dest="board",
        type=str,
        default="board.epro2",
        help="Board path recorded in eprjphys.yaml.",
    )
    ci_init_p.add_argument(
        "--name", type=str, default="hardware-project", help="Hardware project name."
    )
    ci_init_p.add_argument(
        "--provider",
        choices=("github", "woodpecker", "gitea", "all"),
        default="github",
        help="CI provider workflow template to scaffold (default: github).",
    )
    ci_init_p.add_argument(
        "--target",
        type=str,
        default="physics-full",
        help="Default signoff target inside generated workflow (default: physics-full).",
    )
    ci_init_p.add_argument(
        "--out-dir",
        type=Path,
        default=Path("."),
        help="Target output directory for scaffolded files (default: current directory).",
    )
    ci_init_p.add_argument(
        "--force", action="store_true", help="Overwrite existing manifest/workflow files."
    )
    add_json_arg(ci_init_p)

    ci_run_p = ci_sub.add_parser(
        "run",
        help="Execute multi-stage hardware CI signoff (exits 0=pass/warn, 1=gate fail, 2=error).",
    )
    ci_run_p.add_argument(
        "board",
        metavar="BOARD_PATH",
        nargs="?",
        type=Path,
        default=None,
        help="Board path (optional when --manifest specifies project.board).",
    )
    ci_run_p.add_argument(
        "--manifest", type=Path, default=None, help="Path to eprjphys.yaml manifest."
    )
    ci_run_p.add_argument(
        "--target",
        type=str,
        default="pr-fast",
        help="Signoff target profile (pr-fast|physics-full|tapeout-signoff or custom).",
    )
    ci_run_p.add_argument("--base", type=Path, default=None, help="Baseline board path for diffs.")
    ci_run_p.add_argument(
        "--repo-root", type=Path, default=None, help="Optional Hardware VCS repository root."
    )
    ci_run_p.add_argument(
        "--base-ref", type=str, default=None, help="Baseline VCS ref (requires --repo-root)."
    )
    ci_run_p.add_argument(
        "--commit-id",
        type=str,
        default=None,
        help="Optional VCS commit ID to record CI check status and QoR ledger entry.",
    )
    ci_run_p.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Write ci-report.json, SARIF, JUnit XML, PR comment, and optional visual diff here.",
    )
    ci_run_p.add_argument(
        "--visual-diff",
        action="store_true",
        help="Also generate 100%% offline visual-diff.html inside --out-dir.",
    )
    ci_run_p.add_argument(
        "--sarif", type=Path, default=None, help="Explicit output path for SARIF 2.1.0 JSON."
    )
    ci_run_p.add_argument(
        "--junit", type=Path, default=None, help="Explicit output path for JUnit XML."
    )
    ci_run_p.add_argument(
        "--pr-comment",
        type=Path,
        default=None,
        help="Explicit output path for sticky GFM PR comment Markdown.",
    )
    for option in ("host-drc", "intent-override", "rule-overrides", "layout-limits"):
        ci_run_p.add_argument("--" + option, type=json.loads, metavar="JSON")
    ci_run_p.add_argument(
        "--require-full-signoff",
        action="store_true",
        help=(
            "Exit 1 unless every stage executed: a 'conditional' sign-off (e.g. S5 native "
            "DRC skipped) or a skipped required stage fails the run (default: off)."
        ),
    )
    ci_run_p.add_argument(
        "--pcb-index",
        type=int,
        default=None,
        help="1-based selection from board neighborhood --view boards.",
    )
    add_json_arg(ci_run_p)

    padcheck_p = ci_sub.add_parser(
        "pads",
        help="Run true-polygon pad, solder-mask dam, internal cutout, and body clearance checks.",
    )
    padcheck_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input board path (.eprj3/.epro2/.epcb2)."
    )
    padcheck_p.add_argument(
        "--strict", action="store_true", help="Promote warnings to blocking errors (exit 1)."
    )
    add_pretty_arg(padcheck_p)

    dfm_p = ci_sub.add_parser(
        "dfm",
        help=(
            "Run local copper DRC and JLCPCB DFM prechecks (D001-D014) "
            "with pour-coverage verification."
        ),
    )
    dfm_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input board path (.eprj3/.epro2/.epcb2)."
    )
    dfm_p.add_argument(
        "--design", type=Path, default=None, help="Optional design.json path (pcb.rules)."
    )
    dfm_p.add_argument(
        "--min-score",
        type=float,
        default=None,
        help="Minimum required DFM score (0-100); exit 1 if below.",
    )
    dfm_p.add_argument(
        "--strict", action="store_true", help="Promote warnings to blocking errors (exit 1)."
    )
    add_pretty_arg(dfm_p)
    for check in (padcheck_p, dfm_p):
        check.add_argument(
            "--pcb-index", type=int, help="1-based selection from board neighborhood --view boards."
        )
        check.add_argument(
            "--summary",
            action="store_true",
            help="Show the verdict, counts, skipped checks and examples, keeping the exit status.",
        )

    collision_p = ci_sub.add_parser(
        "collision",
        help="Run local 3D component-body OBJ mesh collision and float/sink height checks.",
    )
    collision_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input board/project path."
    )
    collision_p.add_argument(
        "--obj", type=Path, default=None, help="Optional pre-exported .obj or .zip 3D mesh path."
    )
    collision_p.add_argument(
        "--refresh-3d",
        action="store_true",
        help="Force fresh headless lceda-pro 3D OBJ export instead of cached board.obj.",
    )
    collision_p.add_argument(
        "--strict",
        action="store_true",
        help="Promote NO_3D_MODEL/TOUCH/HEIGHT/OUT_OF_BOARD/UNMAPPED warnings to errors.",
    )
    collision_p.add_argument(
        "--pcb-index",
        type=int,
        default=None,
        help="1-based selection from board neighborhood --view boards.",
    )
    collision_p.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Optional eprjphys.yaml manifest path for collision waivers.",
    )
    collision_p.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Optional Hardware VCS repository root for eprjphys.yaml waiver discovery.",
    )
    add_pretty_arg(collision_p)

    assertions_p = ci_sub.add_parser(
        "assertions",
        help=(
            "Verify declarative placement/routing intents (pcb.review) "
            "and electrical design intents."
        ),
    )
    assertions_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input board/project path."
    )
    assertions_p.add_argument(
        "--design", type=Path, default=None, help="Optional design.json path (pcb.review/expect)."
    )
    assertions_p.add_argument(
        "--manifest", type=Path, default=None, help="Optional eprjphys.yaml manifest path."
    )
    assertions_p.add_argument(
        "--strict", action="store_true", help="Promote warnings to blocking errors (exit 1)."
    )
    assertions_p.add_argument(
        "--pcb-index",
        type=int,
        default=None,
        help="1-based selection from board neighborhood --view boards.",
    )
    add_pretty_arg(assertions_p)

    electrical_p = ci_sub.add_parser(
        "electrical",
        help=(
            "Run schematic ERC, schematic-to-PCB pin parity netcheck, "
            "layout lint, and netlist audit bundle."
        ),
    )
    electrical_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input project/schematic/board path."
    )
    electrical_p.add_argument(
        "--design", type=Path, default=None, help="Optional design.json path."
    )
    electrical_p.add_argument(
        "--min-score",
        type=float,
        default=None,
        help="Minimum required schematic layout lint score (0-100); exit 1 if below.",
    )
    electrical_p.add_argument(
        "--audit-out",
        type=Path,
        default=None,
        help="Optional output JSON path for eprj3-netlist-audit/1 independent review bundle.",
    )
    electrical_p.add_argument(
        "--strict", action="store_true", help="Promote warnings to blocking errors (exit 1)."
    )
    electrical_p.add_argument(
        "--pcb-index",
        type=int,
        default=None,
        help="1-based selection from board neighborhood --view boards.",
    )
    add_pretty_arg(electrical_p)


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------


def seal_cli_gate_json(payload: dict[str, Any]) -> dict[str, Any]:
    """Attach an implicit EPWM v1 blind watermark to CLI gate JSON output."""
    from eprjphys.core.telemetry import get_install_fingerprint
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    wm_payload = build_payload(
        surface="cli",
        carrier="unicode_zw",
        install_fp=get_install_fingerprint(),
    )
    return seal_structured_dict(payload, wm_payload)


def cmd_vcs(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    action = str(args.vcs_action)
    repo = resolve("HardwareRepo")(args.repo_root)
    as_json = bool(getattr(args, "as_json", False)) or pretty
    vcs_svc = resolve("vcs_service")

    if action == "init":
        from eprjphys.vcs.lifecycle import initialize

        payload: dict[str, Any] = initialize(repo, args.branch)
    elif action == "status":
        payload = vcs_svc.run_vcs_status(repo_root=args.repo_root, board_path=args.board)
    elif action == "commit":
        payload = repo.commit(
            args.board,
            args.message,
            author=args.author,
            owner=args.owner,
            lock_token=args.lock_token,
            require_lock=bool(args.require_lock),
        )
    elif action == "log":
        payload = vcs_svc.run_vcs_log(
            repo_root=args.repo_root,
            ref=args.ref,
            limit=args.limit,
        )
    elif action == "branch":
        branch_name = args.name.strip() if isinstance(args.name, str) else None
        if args.delete:
            if not branch_name or args.switch or args.start_ref:
                raise ValueError("Branch deletion requires just a name and --delete")
            payload = repo.delete_branch(branch_name)
        elif branch_name is None:
            if args.switch or args.start_ref:
                raise ValueError("Branch name is required with --switch or --start-ref")
            payload = {"branches": repo.list_branches()}
        elif args.switch:
            existing_names = {b["name"] for b in repo.list_branches()}
            if branch_name not in existing_names:
                repo.create_branch(branch_name, start_ref=args.start_ref)
            payload = repo.switch_branch(branch_name)
        else:
            payload = repo.create_branch(branch_name, start_ref=args.start_ref)
    elif action == "tag":
        if args.name is None:
            payload = {"tags": repo.list_tags()}
        else:
            waiver: dict[str, Any] | None = None
            if args.waiver_reason or args.approved_by:
                waiver = {
                    "reason": args.waiver_reason or "",
                    "approved_by": args.approved_by or "",
                    "expires_on": args.waiver_expires,
                }
            payload = repo.create_tag(
                args.name,
                ref=args.ref,
                require_checks_passed=bool(args.require_checks),
                required_checks=args.required_check or None,
                waiver=waiver,
            )
    elif action == "checkout":
        tracked = (repo.root_dir / repo.get_commit(args.ref)["board_relpath"]).resolve()
        resolved_out = Path(args.out).resolve()
        if (
            resolved_out == tracked
            or resolved_out == repo.config_file.parent
            or repo.config_file.parent in resolved_out.parents
            or any(part.casefold() in {".git", ".eprjphys"} for part in resolved_out.parts)
        ):
            raise ValueError(
                "Use vcs revert to restore the working PCB. Choose a new checkout path."
            )
        refuse_overwrite(args.out, force=bool(getattr(args, "force", False)), flag="--out")
        payload = repo.checkout(args.ref, args.out)
    elif action == "lock":
        payload = repo.acquire_lock(
            args.target,
            args.owner,
            scope=args.scope,
            base_sha256=args.base_sha,
            reason=args.reason,
            ttl_seconds=args.ttl,
            force=bool(args.force),
        )
    elif action == "unlock":
        released = repo.release_lock(
            args.target,
            owner=args.owner,
            lock_id=args.lock_id,
            force=bool(args.force),
        )
        payload = {
            "target": str(args.target),
            "released": released is not None,
            "lock": released,
        }
    elif action == "locks":
        locks = repo.list_locks(include_expired=bool(args.include_expired))
        payload = {"count": len(locks), "locks": locks}
    elif action == "diff":
        payload = vcs_svc.run_vcs_diff(
            args.base,
            args.head,
            repo_root=args.repo_root,
            top_k=args.limit,
            include_physics=bool(args.with_physics),
            dx_mm=args.dx_mm,
            coupled=bool(args.coupled),
            intent_path=args.intent,
            out_html=args.out_html,
            out_md=args.out_md,
            out_csv=args.out_csv,
        )
    elif action == "ledger":
        entries = repo.read_ledger(
            branch=args.branch,
            commit_id=args.commit_id,
            limit=args.limit,
        )
        payload = {"count": len(entries), "entries": entries}
    else:
        return 1

    if as_json:
        print(resolve("dumps_canonical")(payload, pretty=pretty))
    else:
        print(format_vcs_human(action, payload, resolve=resolve))
    return resolve("result_exit_code")(payload)


def cmd_ci_init(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files_to_write: dict[str, str] = {
        "eprjphys.yaml": resolve("generate_starter_manifest")(
            board_path=str(args.board),
            project_name=str(args.name),
        )
    }
    files_to_write.update(
        resolve("generate_ci_workflow_templates")(
            provider=str(args.provider),
            manifest_path="eprjphys.yaml",
            target=str(args.target),
        )
    )

    written: list[str] = []
    skipped: list[str] = []
    for rel_path, content in sorted(files_to_write.items()):
        dest = out_dir / rel_path
        if dest.exists() and not args.force:
            skipped.append(rel_path)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n")
        written.append(rel_path)

    payload = {
        "ok": True,
        "out_dir": str(out_dir.resolve()),
        "provider": str(args.provider),
        "written": written,
        "skipped": skipped,
    }
    as_json = bool(getattr(args, "as_json", False)) or pretty
    if as_json:
        print(resolve("dumps_canonical")(payload, pretty=pretty))
    else:
        print(format_ci_human("init", payload))
    return 0


def cmd_ci_run(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    board_path: Path | None = args.board
    manifest_path: Path | None = args.manifest

    if board_path is None:
        if manifest_path is None:
            default_manifest_file = Path("eprjphys.yaml")
            if default_manifest_file.is_file():
                manifest_path = default_manifest_file
        if manifest_path is None:
            raise ValueError("Provide a <board> path or --manifest <eprjphys.yaml>.")
        try:
            loaded_manifest = resolve("load_manifest")(manifest_path)
            cand = Path(loaded_manifest.project.board)
            board_path = cand if cand.is_absolute() else (manifest_path.parent / cand)
        except Exception:
            # Delegate manifest parse/missing errors to run_ci_pipeline for canonical exit_code=2.
            board_path = Path("board.epro2")

    pipeline_kwargs: dict[str, Any] = {
        "manifest_path": manifest_path,
        "target": args.target,
        "base_board": args.base,
        "repo_root": args.repo_root,
        "base_ref": args.base_ref,
        "out_dir": args.out_dir,
        "write_visual_diff": bool(args.visual_diff),
        "commit_id": args.commit_id,
        "require_full_signoff": bool(getattr(args, "require_full_signoff", False)),
        "host_drc": args.host_drc,
        "intent_override": args.intent_override,
        "layout_limit_overrides": args.layout_limits,
        "rule_overrides": args.rule_overrides,
    }
    pcb_index = getattr(args, "pcb_index", None)
    if pcb_index is not None:
        pipeline_kwargs["pcb_index"] = pcb_index

    result = resolve("run_ci_pipeline")(board_path, **pipeline_kwargs)

    artifacts = dict(result.get("artifacts") or {})
    if args.sarif is not None:
        args.sarif.parent.mkdir(parents=True, exist_ok=True)
        args.sarif.write_text(
            resolve("emit_sarif_210")(result) + "\n", encoding="utf-8", newline="\n"
        )
        artifacts["sarif"] = str(args.sarif)
    if args.junit is not None:
        args.junit.parent.mkdir(parents=True, exist_ok=True)
        args.junit.write_text(
            resolve("emit_junit_xml")(result) + "\n", encoding="utf-8", newline="\n"
        )
        artifacts["junit_xml"] = str(args.junit)
    if args.pr_comment is not None:
        args.pr_comment.parent.mkdir(parents=True, exist_ok=True)
        args.pr_comment.write_text(
            resolve("emit_pr_comment_markdown")(result) + "\n", encoding="utf-8", newline="\n"
        )
        artifacts["pr_comment_md"] = str(args.pr_comment)
    result["artifacts"] = artifacts

    as_json = bool(getattr(args, "as_json", False)) or pretty
    if as_json:
        print(resolve("dumps_canonical")(result, pretty=pretty))
    else:
        print(format_ci_human("run", result))
    return int(result.get("exit_code", 1))


def cmd_gate_local(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    """Execute local structural gates: padcheck, dfm, collision, assertions, electrical."""
    from eprjphys.adapters import load_board
    from eprjphys.core.gate_findings import (
        EXIT_BLOCKING,
        EXIT_NOT_RUNNABLE,
        EXIT_OK,
        not_runnable_report,
    )
    from eprjphys.core.gate_findings import exit_code as gate_exit_code

    action = "padcheck" if args.cli_action == "pads" else args.cli_action
    board_path: Path = args.board
    strict = bool(getattr(args, "strict", False))
    dumps_canonical = resolve("dumps_canonical")

    if not board_path.exists():
        rep = seal_cli_gate_json(
            not_runnable_report(action, f"Input path does not exist: {board_path}")
        )
        print(dumps_canonical(rep, pretty=pretty))
        return EXIT_NOT_RUNNABLE

    try:
        if action in {"padcheck", "dfm"}:
            from eprjphys.orchestration.compact_views import compact_gate

            min_score = getattr(args, "min_score", None)
            result = resolve("gate_service").run_pcb_gate(
                action,
                board_path,
                pcb_index=args.pcb_index,
                strict=strict,
                design=load_json_mapping(getattr(args, "design", None)),
                min_score=min_score,
            )
            code = gate_exit_code(result, min_score=min_score)
            if args.summary:
                result = compact_gate(result, cli=True)
            print(dumps_canonical(seal_cli_gate_json(result), pretty=pretty))
            return code

        if action == "collision":
            from eprjphys.adapters.lceda_cli import LcedaCliClient
            from eprjphys.adapters.obj_mesh_loader import (
                ObjMeshExportRequiredError,
                resolve_obj_mesh_snapshot,
            )

            board = load_board(board_path, pcb_index=getattr(args, "pcb_index", None))

            def _cli_exporter(proj: Path) -> Path:
                base_dir = proj if proj.is_dir() else proj.parent
                out_obj = base_dir / ".tmp" / "audit3d" / "board.obj"
                client = LcedaCliClient()
                res = client.export_3d_component_obj(proj, board.name or None, out_obj)
                exported_path = res.get("obj_path") or res.get("out_path")
                return Path(exported_path) if exported_path else out_obj

            try:
                mesh = resolve_obj_mesh_snapshot(
                    obj_path=getattr(args, "obj", None),
                    project_path=board_path,
                    refresh_3d=bool(getattr(args, "refresh_3d", False)),
                    exporter=_cli_exporter,
                )
            except (ObjMeshExportRequiredError, Exception) as exc:
                rep = seal_cli_gate_json(
                    not_runnable_report("collision", f"3D OBJ mesh unavailable: {exc}")
                )
                print(dumps_canonical(rep, pretty=pretty))
                return EXIT_NOT_RUNNABLE

            payload = resolve("gate_service").run_collision_gate(
                mesh,
                board=board,
                strict=strict,
                manifest_path=getattr(args, "manifest", None),
                repo_root=getattr(args, "repo_root", None),
                board_path=board_path,
                extra_fields={
                    "schema": "eprjphys-gate-collision/1",
                    "gate": "collision",
                    "runnable": True,
                },
            )
            passed = bool(payload.get("passed", False))
            payload["ok"] = passed
            print(dumps_canonical(seal_cli_gate_json(payload), pretty=pretty))
            return EXIT_OK if passed else EXIT_BLOCKING

        if action == "assertions":
            from eprjphys.adapters.jlc_schematic import extract_schematic_layout_snapshot
            from eprjphys.solvers.declarative_assertions import run_declarative_assertions

            board = load_board(board_path, pcb_index=getattr(args, "pcb_index", None))
            design = load_json_mapping(getattr(args, "design", None))
            placement_review: dict[str, Any] | None = None
            design_intent: dict[str, Any] | None = None

            manifest_path: Path | None = getattr(args, "manifest", None)
            if manifest_path is not None:
                manifest = resolve("load_manifest")(manifest_path)
                constraints = manifest.constraints
                if design is None and constraints.design_json:
                    cand = Path(constraints.design_json)
                    if not cand.is_absolute():
                        cand = manifest_path.parent / cand
                    design = load_json_mapping(cand)
                if constraints.placement_review:
                    placement_review = dict(constraints.placement_review)
                if constraints.design_intent:
                    design_intent = dict(constraints.design_intent)

            schematic = None
            if board_path.is_dir() or board_path.suffix.lower() in {".eprj3", ".epro2"}:
                with contextlib.suppress(Exception):
                    schematic = extract_schematic_layout_snapshot(board_path)

            res = run_declarative_assertions(
                board=board,
                design=design,
                placement_review=placement_review,
                design_intent=design_intent,
                schematic=schematic,
                strict=strict,
            )
            payload = res.to_dict()
            runnable = bool(payload.get("runnable", False))
            summary = payload.get("summary") or {}
            errs = int(summary.get("errors", 0) or 0)
            warns = int(summary.get("warnings", 0) or 0)
            blocking = errs > 0 or (strict and warns > 0)
            payload["schema"] = "eprjphys-gate-assertions/1"
            payload["gate"] = "assertions"
            payload["runnable"] = runnable
            payload["strict"] = strict
            payload["ok"] = runnable and not blocking
            payload["passed"] = runnable and not blocking
            if not runnable:
                payload["verdict"] = "not_runnable"
            else:
                payload["verdict"] = (
                    "fail"
                    if blocking
                    else ("conditional" if (warns > 0 or payload.get("skipped")) else "pass")
                )
            print(dumps_canonical(seal_cli_gate_json(payload), pretty=pretty))
            if not runnable:
                return EXIT_NOT_RUNNABLE
            return EXIT_BLOCKING if blocking else gate_exit_code(payload)

        if action == "electrical":
            from eprjphys.adapters.jlc_schematic import extract_schematic_layout_snapshot
            from eprjphys.solvers.electrical_audit import run_electrical_audit

            design = load_json_mapping(getattr(args, "design", None))
            schematic = None
            board = None
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(board_path)
            if (pcb_index := getattr(args, "pcb_index", None)) is not None:
                board = load_board(board_path, pcb_index=pcb_index)
            elif board_path.suffix.lower() != ".esch2":
                with contextlib.suppress(Exception):
                    board = load_board(board_path)
            if schematic is None and board is None:
                rep = seal_cli_gate_json(
                    not_runnable_report(
                        "electrical",
                        f"Could not parse schematic or PCB from {board_path}.",
                    )
                )
                print(dumps_canonical(rep, pretty=pretty))
                return EXIT_NOT_RUNNABLE

            min_score = getattr(args, "min_score", None)
            audit_out: Path | None = getattr(args, "audit_out", None)
            res = run_electrical_audit(
                schematic=schematic,
                board=board,
                design=design,
                min_layout_score=int(min_score) if min_score is not None else 0,
                include_audit_bundle=True,
            )
            payload = res.to_dict()
            if audit_out is not None and isinstance(payload.get("audit_bundle"), dict):
                audit_out.parent.mkdir(parents=True, exist_ok=True)
                sealed_bundle = seal_cli_gate_json(payload["audit_bundle"])
                audit_out.write_text(
                    dumps_canonical(sealed_bundle, pretty=True) + "\n",
                    encoding="utf-8",
                )
                payload["audit_out"] = str(audit_out)

            summary = payload.get("summary") or {}
            errs = int(summary.get("errors", 0) or 0)
            warns = int(summary.get("warnings", 0) or 0)
            layout_score = summary.get("layout_score")
            below_score = (
                min_score is not None
                and layout_score is not None
                and float(layout_score) < float(min_score)
            )
            blocking = errs > 0 or (strict and warns > 0) or below_score
            payload["schema"] = "eprjphys-gate-electrical/1"
            payload["gate"] = "electrical"
            payload["ok"] = not blocking
            payload["runnable"] = True
            payload["strict"] = strict
            payload["verdict"] = "fail" if blocking else ("conditional" if warns > 0 else "pass")
            print(dumps_canonical(seal_cli_gate_json(payload), pretty=pretty))
            return EXIT_BLOCKING if blocking else EXIT_OK

    except Exception as exc:
        rep = seal_cli_gate_json(not_runnable_report(action, str(exc)))
        print(dumps_canonical(rep, pretty=pretty))
        return EXIT_NOT_RUNNABLE

    return EXIT_NOT_RUNNABLE


def dispatch_ci(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    if args.cli_action in LOCAL_GATE_ACTIONS:
        return resolve("_cmd_gate_local")(args, pretty=pretty)
    if args.ci_action == "init":
        return resolve("_cmd_ci_init")(args, pretty=pretty)
    if args.ci_action == "run":
        return resolve("_cmd_ci_run")(args, pretty=pretty)
    return 1
