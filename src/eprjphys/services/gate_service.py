"""Transport-agnostic `gate` domain service for Hardware CI signoff, padcheck, DFM, 3D collision,
assertions, electrical audit, scorecard, findings, and regression comparison.
"""

import base64
import contextlib
import copy
import json
import math
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

import eprjphys.orchestration.project_cache as project_cache
from eprjphys.adapters.jlc_schematic import extract_schematic_layout_snapshot
from eprjphys.adapters.lceda_cli import LcedaCliClient
from eprjphys.adapters.obj_mesh_loader import resolve_obj_mesh_snapshot
from eprjphys.core.pagination import decode_offset_cursor, encode_offset_cursor
from eprjphys.core.payload import normalize_path_str
from eprjphys.core.vault_crypto import MAGIC_EPV1, vault_key_fingerprint
from eprjphys.core.watermark import build_payload as build_watermark_payload
from eprjphys.core.watermark import seal_structured_dict
from eprjphys.orchestration.board_cache import load_board_cached as load_board
from eprjphys.services.intent_service import (
    mint_runtime_board_ref,
    resolve_board_selector,
    validate_output_dir_path,
)
from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)
from eprjphys.services.runtime_contracts import (
    ServiceError as McpToolError,
)
from eprjphys.services.runtime_contracts import (
    ToolCallContextProtocol as ToolCallContext,
)
from eprjphys.services.runtime_contracts import (
    current_bridge,
)
from eprjphys.vcs import (
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
    load_manifest,
    run_ci_pipeline,
)
from eprjphys.vcs.ci.signoff import apply_gate_waivers, load_gate_manifest_waivers
from eprjphys.vcs.report_queries import finding_page, read_gate

_REPORT_SELECTOR_KEYS = ("repo_root", "commit_id", "report_id", "target")


def _load_design_spec_dict(
    design_path: str | None,
    design: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Load an optional `design.json` or YAML spec dict and merge inline overrides."""
    merged: dict[str, Any] = {}
    if design_path:
        path = Path(design_path)
        if not path.is_file():
            raise FileNotFoundError(f"Design spec file not found: {path}")
        raw_text = path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw_text) if path.suffix.lower() in {".yaml", ".yml"} else json.loads(raw_text)
        if not isinstance(parsed, dict):
            raise ValueError(f"Design spec must be a JSON/YAML object: {path}")
        merged.update(parsed)
    if isinstance(design, Mapping):
        merged.update(dict(design))
    return merged or None


def _resolve_managed_repo_root(board_path: Path, repo_root: str | Path | None) -> str | None:
    """Auto-bind encrypted managed workspace boards to their parent HardwareRepo."""
    managed = board_path.resolve()
    if (managed.parent / ".eprjphys" / "config.json").is_file() and managed.is_file():
        with managed.open("rb") as stream:
            if stream.read(4) == MAGIC_EPV1:
                if repo_root is not None and Path(repo_root).resolve() != managed.parent:
                    raise McpToolError(
                        "Managed PCB and repository disagree.",
                        error_code="WORKSPACE_MISMATCH",
                    )
                return str(managed.parent)
    return str(repo_root) if repo_root is not None else None


def apply_standalone_gate_waivers(
    gate: str,
    report: Mapping[str, Any],
    *,
    manifest_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    board_path: str | Path | None = None,
    min_score: float | None = None,
) -> dict[str, Any]:
    """Load manifest waivers for a standalone gate and apply them to `report`."""
    waivers, fail_on_expired = load_gate_manifest_waivers(
        manifest_path=manifest_path,
        repo_root=repo_root,
        board_path=board_path,
    )
    return apply_gate_waivers(
        gate,
        report,
        waivers,
        fail_on_expired_waivers=fail_on_expired,
        min_score=min_score,
    )


def run_collision_gate(
    mesh: Any,
    *,
    board: Any = None,
    anchors: Any = None,
    strict: bool = False,
    manifest_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    board_path: str | Path | None = None,
    extra_fields: Mapping[str, Any] | None = None,
    solver: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Execute 3D collision audit and apply project manifest waivers consistently."""
    if solver is None:
        from eprjphys.solvers.collision_3d import audit_collision_3d as solver

    result = solver(mesh, anchors=anchors, board=board, strict=strict)
    raw_payload: dict[str, Any] = {**(extra_fields or {}), **result.to_dict()}
    return apply_standalone_gate_waivers(
        "collision",
        raw_payload,
        manifest_path=manifest_path,
        repo_root=repo_root,
        board_path=board_path,
    )


def run_pcb_gate(
    action: str,
    path: Path,
    *,
    pcb_index: int | None = None,
    project: project_cache.Project | None = None,
    strict: bool = False,
    rules: dict[str, Any] | None = None,
    design: dict[str, Any] | None = None,
    min_score: float | None = None,
    manifest_path: str | Path | None = None,
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Execute `padcheck` or `dfm` against a single selected PCB in `path`."""
    selected = project.select(pcb_index) if project else project_cache.read_project(path, pcb_index)
    selected.require_single()
    board = selected.board
    if action == "padcheck":
        from eprjphys.solvers.padcheck_2d import run_padcheck

        report = run_padcheck(board, strict=strict, rules=rules)
    elif action == "dfm":
        from eprjphys.solvers.copper_dfm import run_copper_dfm

        if min_score is not None and (not math.isfinite(min_score) or not 0 <= min_score <= 100):
            raise ValueError("min_score must be between 0 and 100.")
        report = run_copper_dfm(board, rules=rules, design=design, strict=strict)
        if min_score is not None:
            report["min_score"] = min_score
            report["min_score_passed"] = report["summary"]["score"] >= min_score
            if not report["min_score_passed"]:
                report.update(ok=False, verdict="fail")
    else:
        raise ValueError("Expected padcheck or dfm.")
    report = apply_standalone_gate_waivers(
        action,
        report,
        manifest_path=manifest_path,
        repo_root=repo_root,
        board_path=path,
        min_score=min_score if action == "dfm" else None,
    )
    return {**report, **selected.scope, "board_name": board.name, "board_modified_on_disk": False}


def run_ci_signoff(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    manifest_path: str | Path | None = None,
    target: str = "pr-fast",
    base_board: str | Path | None = None,
    repo_root: str | Path | None = None,
    base_ref: str | None = None,
    commit_id: str | None = None,
    out_dir: str | Path | None = None,
    write_visual_diff: bool = False,
    write_sarif: bool = False,
    write_junit: bool = False,
    write_pr_comment: bool = False,
    host_drc: dict[str, Any] | None = None,
    intent: dict[str, Any] | None = None,
    rule_overrides: dict[str, Any] | None = None,
    layout_limits: dict[str, Any] | None = None,
    require_full_signoff: bool = False,
    top_n: int = 20,
    runtime: McpRuntimeContext | None = None,
    call_ctx: ToolCallContext | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Run declarative multi-stage Hardware CI/CD signoff and return compact MCP summary."""
    resolved_board, pcb_idx = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        required=False,
    )
    m_path = (
        Path(str(manifest_path).strip())
        if (manifest_path is not None and str(manifest_path).strip())
        else None
    )

    if resolved_board is None:
        if m_path is not None:
            try:
                loaded_manifest = load_manifest(m_path)
                cand = Path(loaded_manifest.project.board)
                resolved_board = (cand if cand.is_absolute() else (m_path.parent / cand)).resolve()
            except Exception:
                resolved_board = Path("board.epro2")
        else:
            raise McpToolError(
                "Either `board_path` (or `board_ref`) or `manifest_path` must be provided.",
                error_code="INVALID_ARGUMENT",
            )

    validated_dir: Path | None = None
    if out_dir is not None:
        validated_dir = (
            out_dir.resolve()
            if isinstance(out_dir, Path)
            else validate_output_dir_path(str(out_dir), allowed_roots=allowed_output_roots)
        )

    eff_repo_root = _resolve_managed_repo_root(resolved_board, repo_root)

    selected_board = (
        load_board(resolved_board, pcb_index=pcb_idx)
        if pcb_idx is not None and resolved_board.exists()
        else None
    )

    minted_ref: str | None = None
    if runtime is not None and resolved_board.exists():
        eff_board_name = (
            selected_board.name if selected_board is not None else resolved_board.name
        )
        minted_ref = mint_runtime_board_ref(
            runtime,
            resolved_board,
            pcb_index=pcb_idx,
            board_name=eff_board_name,
            board=selected_board,
        )

    if call_ctx is not None:
        call_ctx.report_progress_sync(0.1, 1.0, f"Running CI signoff ({target})")

    pipeline_kwargs: dict[str, Any] = {
        "manifest_path": m_path,
        "target": target,
        "base_board": base_board,
        "repo_root": eff_repo_root,
        "base_ref": base_ref,
        "out_dir": validated_dir,
        "write_visual_diff": write_visual_diff,
        "commit_id": commit_id,
        "require_full_signoff": require_full_signoff,
        "host_drc": host_drc,
        "intent_override": intent,
        "rule_overrides": rule_overrides,
        "layout_limit_overrides": layout_limits,
    }
    if pcb_idx is not None:
        pipeline_kwargs["pcb_index"] = pcb_idx

    raw_report = run_ci_pipeline(resolved_board, **pipeline_kwargs)

    if call_ctx is not None:
        call_ctx.report_progress_sync(1.0, 1.0, "CI signoff complete")

    findings = list(raw_report.get("findings") or [])
    waived = list(raw_report.get("waived_findings") or [])
    artifacts_out: dict[str, str] = {}
    if validated_dir is not None:
        for key, rel_name in (raw_report.get("artifacts") or {}).items():
            artifacts_out[str(key)] = normalize_path_str(validated_dir / str(rel_name))

    compact: dict[str, Any] = {
        "ok": True,
        "schema_version": raw_report.get("schema_version"),
        "status": raw_report.get("status"),
        "passed": int(raw_report.get("exit_code", 1)) == 0
        and (raw_report.get("signoff") or {}).get("level") != "fail",
        "exit_code": int(raw_report.get("exit_code", 1)),
        "target": raw_report.get("target"),
        "project": raw_report.get("project"),
        "board": raw_report.get("board"),
        "source_sha256": raw_report.get("source_sha256"),
        "source_integrity_verified": bool(raw_report.get("source_integrity_verified")),
        "stages": list(raw_report.get("stages") or []),
        "report_id": raw_report.get("report_id"),
        "recording_error": raw_report.get("recording_error"),
        "finding_count": len(findings),
        "waived_count": len(waived),
        "top_findings": findings[: max(1, int(top_n))],
        "metrics": dict(raw_report.get("metrics") or {}),
        "semantic_diff_summary": raw_report.get("semantic_diff_summary"),
        "signoff": raw_report.get("signoff"),
        "release_review": raw_report.get("release_review"),
        "artifacts": artifacts_out,
        "duration_ms": raw_report.get("duration_ms"),
    }
    if validated_dir is not None:
        compact["out_dir"] = normalize_path_str(validated_dir)
    else:
        if write_pr_comment:
            compact["pr_comment_md"] = emit_pr_comment_markdown(raw_report)
        if write_sarif:
            compact["sarif_json"] = emit_sarif_210(raw_report)
        if write_junit:
            compact["junit_xml"] = emit_junit_xml(raw_report)

    if minted_ref:
        compact["board_ref"] = minted_ref
    return compact


run_gate_verdict = run_ci_signoff


def run_gate_padcheck(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    project: project_cache.Project | None = None,
    strict: bool = False,
    rules: dict[str, Any] | None = None,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Run true-polygon 2D pad/mask/cutout/body clearance checks."""
    resolved_board, eff_pcb_index = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        required=True,
    )
    assert resolved_board is not None
    out = run_pcb_gate(
        "padcheck",
        resolved_board,
        pcb_index=eff_pcb_index,
        project=project,
        strict=strict,
        rules=rules,
    )
    if runtime is not None:
        out["board_ref"] = mint_runtime_board_ref(
            runtime,
            resolved_board,
            pcb_index=eff_pcb_index,
            board_name=str(out.get("board_name") or resolved_board.name),
        )
    return seal_structured_dict(out, build_watermark_payload(surface="mcp"))


def run_gate_dfm(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    project: project_cache.Project | None = None,
    design_path: str | None = None,
    design: Mapping[str, Any] | None = None,
    rules: dict[str, Any] | None = None,
    strict: bool = False,
    min_score: float | None = None,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Run local copper DRC and JLCPCB DFM prechecks (`D001`-`D014`)."""
    resolved_board, eff_pcb_index = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        required=True,
    )
    assert resolved_board is not None
    out = run_pcb_gate(
        "dfm",
        resolved_board,
        pcb_index=eff_pcb_index,
        project=project,
        rules=rules,
        design=_load_design_spec_dict(design_path, design),
        strict=strict,
        min_score=min_score,
    )
    if runtime is not None:
        out["board_ref"] = mint_runtime_board_ref(
            runtime,
            resolved_board,
            pcb_index=eff_pcb_index,
            board_name=str(out.get("board_name") or resolved_board.name),
        )
    return seal_structured_dict(out, build_watermark_payload(surface="mcp"))


def run_gate_collision(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    obj_path: str | None = None,
    obj_zip_base64: str | None = None,
    strict: bool = False,
    refresh_3d: bool = False,
    manifest_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Run local 3D component-body OBJ mesh collision and float/sink height checks."""
    resolved_board, pcb_idx = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        required=False,
    )
    if resolved_board is None and not obj_path and not obj_zip_base64:
        raise McpToolError(
            "Provide `board_path` (or `board_ref`), `obj_path`, or `obj_zip_base64`.",
            error_code="INVALID_ARGUMENT",
        )

    board = (
        load_board(resolved_board, pcb_index=pcb_idx)
        if resolved_board is not None
        else None
    )
    obj_bytes = base64.b64decode(obj_zip_base64) if obj_zip_base64 else None

    def _export_with_cli(project_path: Path) -> Path:
        out_dir = (
            project_path.parent if project_path.is_file() else project_path
        ) / ".tmp" / "audit3d"
        out_file = out_dir / "board.obj"
        client = LcedaCliClient()
        res = client.export_3d_component_obj(
            project_path, board.name if board is not None and board.name else None, out_file
        )
        return Path(res.get("out_path") or res.get("obj_path") or out_file)

    mesh = resolve_obj_mesh_snapshot(
        obj_bytes=obj_bytes,
        obj_path=obj_path,
        project_path=str(resolved_board) if resolved_board is not None else None,
        refresh_3d=refresh_3d,
        exporter=_export_with_cli if resolved_board is not None else None,
    )
    payload = run_collision_gate(
        mesh,
        board=board,
        strict=strict,
        manifest_path=manifest_path,
        repo_root=repo_root,
        board_path=resolved_board or obj_path,
        extra_fields={"ok": True},
    )
    if resolved_board is not None and runtime is not None:
        payload["board_ref"] = mint_runtime_board_ref(
            runtime,
            resolved_board,
            pcb_index=pcb_idx,
            board_name=board.name if board is not None else resolved_board.name,
            board=board,
        )
    return seal_structured_dict(payload, build_watermark_payload(surface="mcp"))


def run_gate_assertions(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    design_path: str | None = None,
    design: Mapping[str, Any] | None = None,
    placement_review: dict[str, Any] | None = None,
    design_intent: dict[str, Any] | None = None,
    strict: bool = False,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Verify declarative placement/routing assertions and electrical design intents."""
    from eprjphys.solvers.declarative_assertions import run_declarative_assertions

    resolved_board, pcb_idx = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        required=False,
    )
    board = (
        load_board(resolved_board, pcb_index=pcb_idx)
        if resolved_board is not None
        else None
    )
    schematic = None
    if resolved_board is not None:
        with contextlib.suppress(Exception):
            schematic = extract_schematic_layout_snapshot(resolved_board)
    design_dict = _load_design_spec_dict(design_path, design)
    res = run_declarative_assertions(
        board,
        design=design_dict,
        placement_review=placement_review,
        design_intent=design_intent,
        schematic=schematic,
    )
    out = res.to_dict()
    if strict and res.warning_count > 0:
        out["passed"] = False
    out["strict"] = bool(strict)
    if resolved_board is not None and runtime is not None:
        out["board_ref"] = mint_runtime_board_ref(
            runtime,
            resolved_board,
            pcb_index=pcb_idx,
            board_name=board.name if board is not None else resolved_board.name,
            board=board,
        )
    return seal_structured_dict({"ok": True, **out}, build_watermark_payload(surface="mcp"))


def run_gate_electrical(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    design_path: str | None = None,
    design: Mapping[str, Any] | None = None,
    strict: bool = False,
    min_score: int = 0,
    include_audit_bundle: bool = True,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Run schematic ERC, schematic-to-PCB pin parity netcheck, layout lint, and netlist audit."""
    resolved_board, pcb_idx = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        required=True,
    )
    assert resolved_board is not None
    from eprjphys.solvers.electrical_audit import run_electrical_audit

    board = None
    if pcb_idx is not None:
        board = load_board(resolved_board, pcb_index=pcb_idx)
    else:
        with contextlib.suppress(Exception):
            board = load_board(resolved_board)
    schematic = None
    with contextlib.suppress(Exception):
        schematic = extract_schematic_layout_snapshot(resolved_board)
    if board is None and schematic is None:
        raise ValueError(f"Could not load schematic or PCB geometry from '{resolved_board}'.")
    design_dict = _load_design_spec_dict(design_path, design)
    res = run_electrical_audit(
        schematic,
        board,
        design=design_dict,
        min_layout_score=int(min_score),
        include_audit_bundle=bool(include_audit_bundle),
    )
    out = res.to_dict()
    out["passed"] = bool(out.get("runnable") and res.passed)
    if strict and res.warning_count > 0:
        out["passed"] = False
    out["strict"] = bool(strict)
    if runtime is not None:
        out["board_ref"] = mint_runtime_board_ref(
            runtime,
            resolved_board,
            pcb_index=pcb_idx,
            board_name=board.name if board is not None else resolved_board.name,
            board=board,
        )
    return seal_structured_dict({"ok": True, **out}, build_watermark_payload(surface="mcp"))


def _read_active_ci_job(
    runtime: McpRuntimeContext | None,
    *,
    action: str,
    job_id: str,
    query_args: dict[str, Any],
) -> dict[str, Any]:
    if any(query_args.get(k) is not None for k in _REPORT_SELECTOR_KEYS):
        raise McpToolError(
            "Use either `job_id` or an archived report selector (`repo_root`, `commit_id`, ...).",
            error_code="INVALID_ARGUMENT",
        )
    bridge = (runtime.bridge_server if runtime is not None else None) or current_bridge()
    if bridge is None:
        raise McpToolError(
            "Reading an in-memory CI `job_id` requires an attached bridge server.",
            error_code="BRIDGE_OFFLINE",
            recovery_hints=[
                "Pass `repo_root` (and optional `commit_id` / `report_id`) to query archived CI "
                "reports directly.",
            ],
        )
    with bridge._ci_jobs_lock:
        job = bridge.ci_jobs.get(job_id)
        if not job or job.get("vault") != vault_key_fingerprint():
            raise McpToolError(
                f"Unknown or expired CI job {job_id!r}.",
                error_code="JOB_NOT_FOUND",
            )
        data = copy.deepcopy(job.get("report") or job["progress"])
        result: dict[str, Any] = {
            "ok": True,
            "job_id": job_id,
            "job_status": job["status"],
            "complete": job.get("report") is not None,
            "job_error": job.get("error"),
        }
    if action == "findings":
        paged = finding_page(data, query_args)
        next_off = paged.get("next_offset")
        next_cursor = (
            encode_offset_cursor(int(next_off), scope="gate_findings")
            if isinstance(next_off, int)
            else None
        )
        return {**result, **paged, "nextCursor": next_cursor}
    return {**result, **{k: v for k, v in data.items() if k not in ("findings", "waived_findings")}}


def run_gate_scorecard(
    *,
    repo_root: str | Path | None = None,
    commit_id: str | None = None,
    report_id: str | None = None,
    target: str | None = None,
    job_id: str | None = None,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Read archived or in-flight CI signoff status by commit, target, report_id, or job_id."""
    query_args: dict[str, Any] = {}
    if repo_root is not None and str(repo_root).strip():
        query_args["repo_root"] = str(repo_root).strip()
    if commit_id is not None and commit_id.strip():
        query_args["commit_id"] = commit_id.strip()
    if report_id is not None and report_id.strip():
        query_args["report_id"] = report_id.strip()
    if target is not None and target.strip():
        query_args["target"] = target.strip()

    if job_id is not None and job_id.strip():
        return _read_active_ci_job(
            runtime,
            action="scorecard",
            job_id=job_id.strip(),
            query_args=query_args,
        )
    if "repo_root" not in query_args:
        raise McpToolError(
            "Specify `repo_root` or `job_id`.",
            error_code="INVALID_ARGUMENT",
        )
    return {"ok": True, **read_gate("scorecard", query_args)}


def run_gate_findings(
    *,
    repo_root: str | Path | None = None,
    commit_id: str | None = None,
    report_id: str | None = None,
    target: str | None = None,
    job_id: str | None = None,
    cursor: str | None = None,
    offset: int = 0,
    limit: int = 25,
    stage: str | None = None,
    severity: str | None = None,
    blocking: bool | None = None,
    waived: bool | None = None,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Page through archived or active CI findings with stage, severity, and blocking filters."""
    eff_offset = (
        decode_offset_cursor(cursor, expected_scope="gate_findings")
        if (cursor is not None and cursor.strip())
        else int(offset)
    )
    query_args: dict[str, Any] = {"offset": eff_offset, "limit": int(limit)}
    if repo_root is not None and str(repo_root).strip():
        query_args["repo_root"] = str(repo_root).strip()
    if commit_id is not None and commit_id.strip():
        query_args["commit_id"] = commit_id.strip()
    if report_id is not None and report_id.strip():
        query_args["report_id"] = report_id.strip()
    if target is not None and target.strip():
        query_args["target"] = target.strip()
    if stage is not None and stage.strip():
        query_args["stage"] = stage.strip()
    if severity is not None and severity.strip():
        query_args["severity"] = severity.strip()
    if blocking is not None:
        query_args["blocking"] = bool(blocking)
    if waived is not None:
        query_args["waived"] = bool(waived)

    if job_id is not None and job_id.strip():
        return _read_active_ci_job(
            runtime,
            action="findings",
            job_id=job_id.strip(),
            query_args=query_args,
        )
    if "repo_root" not in query_args:
        raise McpToolError(
            "Specify `repo_root` or `job_id`.",
            error_code="INVALID_ARGUMENT",
        )
    res = read_gate("findings", query_args)
    if res.get("ok") is False:
        raise McpToolError(
            str(res.get("error") or "Archived findings unavailable."),
            error_code=str(res.get("error_code") or "REPORT_NOT_ARCHIVED"),
            details={"record": res.get("record")} if "record" in res else None,
        )
    next_off = res.get("next_offset")
    next_cursor = (
        encode_offset_cursor(int(next_off), scope="gate_findings")
        if isinstance(next_off, int)
        else None
    )
    return {"ok": True, **res, "nextCursor": next_cursor}


def run_gate_regression(
    *,
    repo_root: str | Path,
    commit_id: str | None = None,
    report_id: str | None = None,
    target: str | None = None,
    base_ref: str | None = None,
    base_report_id: str | None = None,
    base_repo_root: str | Path | None = None,
    cursor: str | None = None,
    offset: int = 0,
    limit: int = 25,
) -> dict[str, Any]:
    """Compare two archived CI reports, finding deltas, and quality metric changes."""
    eff_offset = (
        decode_offset_cursor(cursor, expected_scope="gate_regression")
        if (cursor is not None and cursor.strip())
        else int(offset)
    )
    query_args: dict[str, Any] = {
        "repo_root": str(repo_root).strip(),
        "offset": eff_offset,
        "limit": int(limit),
    }
    if commit_id is not None and commit_id.strip():
        query_args["commit_id"] = commit_id.strip()
    if report_id is not None and report_id.strip():
        query_args["report_id"] = report_id.strip()
    if target is not None and target.strip():
        query_args["target"] = target.strip()
    if base_ref is not None and base_ref.strip():
        query_args["base_ref"] = base_ref.strip()
    if base_report_id is not None and base_report_id.strip():
        query_args["base_report_id"] = base_report_id.strip()
    if base_repo_root is not None and str(base_repo_root).strip():
        query_args["base_repo_root"] = str(base_repo_root).strip()

    res = read_gate("regression", query_args)
    next_off = res.get("next_offset")
    next_cursor = (
        encode_offset_cursor(int(next_off), scope="gate_regression")
        if isinstance(next_off, int)
        else None
    )
    return {"ok": True, **res, "nextCursor": next_cursor}


__all__ = [
    "apply_standalone_gate_waivers",
    "run_ci_signoff",
    "run_collision_gate",
    "run_gate_assertions",
    "run_gate_collision",
    "run_gate_dfm",
    "run_gate_electrical",
    "run_gate_findings",
    "run_gate_padcheck",
    "run_gate_regression",
    "run_gate_scorecard",
    "run_gate_verdict",
    "run_pcb_gate",
]
