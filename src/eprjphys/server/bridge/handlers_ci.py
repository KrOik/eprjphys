"""Domain controller for CI signoff, progress polling, templates, and manifest I/O."""

from __future__ import annotations

import contextlib
import contextvars
import copy
import threading
import uuid
from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import sanitize_error_text
from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.server.jobs import JobRejectedError
from eprjphys.services.output_paths import reject_protected_metadata_dirs
from eprjphys.solvers.worker_runner import SolverWorkerError
from eprjphys.vcs.ci_runner import (
    compute_path_sha256 as _compute_path_sha256,
)
from eprjphys.vcs.ci_runner import (
    compute_run_conditions,
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
    resolve_intent_override,
    resolve_partial_plan_with_reason,
    resolve_settings,
    run_ci_pipeline,
    validate_partial_base_report,
)
from eprjphys.vcs.ci_runner import (
    resolve_design_json as _resolve_design_json,
)
from eprjphys.vcs.manifest import (
    default_manifest,
    dump_manifest_yaml,
    generate_ci_workflow_templates,
    generate_starter_manifest,
    load_manifest,
    normalize_stage_ref,
    parse_manifest_dict,
    save_manifest,
    validate_manifest,
)
from eprjphys.vcs.metric_catalog import conditions_hash as _conditions_hash

from .analysis import _build_provenance, _working_revision
from .common import (
    MAX_DX_MM,
    MIN_DX_MM,
    BridgeValidationError,
    _parse_finite_float,
    _stamp_performance_metadata,
    _vcs_opt_dict,
    _vcs_opt_str,
    _vcs_require_str,
    _vcs_resolve_path,
)
from .context import DomainController
from .findings import _get_layout_limits_catalog
from .vcs_helpers import (
    _vcs_discover_manifest_path,
    _vcs_validate_output_path,
    _vcs_validate_repo_root,
)
from .workspace import _managed_workspaces_root

if TYPE_CHECKING:
    from .server import BridgeServer


class CiController(DomainController):
    """Domain controller for CI signoff, progress polling, workflow templates, and manifest I/O."""

    if TYPE_CHECKING:
        server: BridgeServer

    def _allowed_repo_roots(self) -> tuple[Path, ...]:
        return tuple(getattr(self.server, "allowed_repo_roots", ()))

    def _validate_repo_root(
        self,
        repo_root: str | Path | None,
        *,
        field_name: str = "repo_root",
        context: str = "CI",
    ) -> Path:
        return _vcs_validate_repo_root(
            repo_root,
            field_name=field_name,
            context=context,
            allowed_roots=self._allowed_repo_roots(),
        )

    def _handle_ci_progress_get(self, query: dict[str, list[str]]) -> dict[str, Any]:
        if not self.ctx.vcs._check_vcs_loopback():
            return {"ok": False}
        job_id = (query.get("job_id", [None])[0] or "").strip()
        if not job_id:
            raise BridgeValidationError("Missing required query parameter 'job_id'.")
        with self.server._ci_jobs_lock:
            job = self.server.ci_jobs.get(job_id)
            if job is None or job.get("vault") != vault_key_fingerprint():
                found = False
                progress_ref = None
                snapshot = {}
            else:
                found = True
                progress_ref = job["progress"]
                snapshot = {
                    "ok": True,
                    "job_id": job["job_id"],
                    "status": job["status"],
                    "report": job["report"],
                    "provenance": job["provenance"],
                    "error": job["error"],
                }
                if job.get("emitters") is not None:
                    snapshot["emitters"] = job["emitters"]
        if not found:
            self._send_error_json(
                HTTPStatus.NOT_FOUND,
                f"Unknown or expired CI job_id: {job_id}",
                "NotFound",
            )
            return {"ok": False, "job_id": job_id}
        # Deep-copy progress tree outside _ci_jobs_lock so progress callbacks never stall.
        snapshot["progress"] = copy.deepcopy(progress_ref)
        self._send_json(HTTPStatus.OK, snapshot)
        return {"ok": True, "job_id": job_id, "status": snapshot["status"]}

    def _handle_ci_run(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, fb_board = self.ctx.vcs._resolve_board_token_fallback(data)
        board_path_raw = _vcs_opt_str(data, "board_path") or fb_board
        if not board_path_raw:
            board_path_raw = _vcs_require_str(data, "board_path")
        repo_root = _vcs_opt_str(data, "repo_root") or fb_root
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        intent_override: Any | None = None
        raw_intent_field = data.get("intent")
        if isinstance(raw_intent_field, Mapping):
            intent_override = raw_intent_field
            intent_raw = _vcs_opt_str(data, "power_intent") or _vcs_opt_str(data, "intent_path")
        else:
            intent_raw = (
                _vcs_opt_str(data, "intent")
                or _vcs_opt_str(data, "power_intent")
                or _vcs_opt_str(data, "intent_path")
            )
            if intent_raw is None:
                tok = _vcs_opt_str(data, "board_token")
                if tok:
                    cached_entry = self.server.board_cache.get(tok)
                    if cached_entry is not None:
                        intent_override = cached_entry.intent
        rule_overrides = _vcs_opt_dict(data, "rule_overrides")
        layout_limit_overrides = _vcs_opt_dict(data, "layout_limits")
        if layout_limit_overrides is None and isinstance(rule_overrides, Mapping):
            nested_ll = rule_overrides.get("layout_limits")
            if isinstance(nested_ll, Mapping):
                layout_limit_overrides = dict(nested_ll)
        target = _vcs_opt_str(data, "target", "pr-fast") or "pr-fast"
        base_board_raw = _vcs_opt_str(data, "base_board")
        base_ref = _vcs_opt_str(data, "base_ref")
        commit_id = _vcs_opt_str(data, "commit_id")
        out_dir_raw = _vcs_opt_str(data, "out_dir")
        write_visual_diff = bool(data.get("write_visual_diff", False))
        include_emitters = bool(data.get("include_emitters", False))
        require_full_signoff = bool(data.get("require_full_signoff", False))
        async_job = bool(data.get("async_job", False))
        host_drc = _vcs_opt_dict(data, "host_drc")
        raw_pcb_index = data.get("pcb_index")
        pcb_index: int | None = None
        if raw_pcb_index is not None:
            if (
                isinstance(raw_pcb_index, bool)
                or not isinstance(raw_pcb_index, int)
                or raw_pcb_index < 0
            ):
                raise BridgeValidationError("'pcb_index' must be a non-negative integer.")
            pcb_index = int(raw_pcb_index)
        raw_stages = data.get("stages")
        requested_stages: list[str] | None = None
        if raw_stages is not None:
            if not isinstance(raw_stages, list) or not all(isinstance(s, str) for s in raw_stages):
                raise BridgeValidationError("'stages' must be a list of stage names.")
            normalized_stages: list[str] = []
            for s in raw_stages:
                norm = normalize_stage_ref(s)
                if norm is None:
                    raise BridgeValidationError(f"Unknown stage reference '{s}'.")
                if norm not in normalized_stages:
                    normalized_stages.append(norm)
            if normalized_stages:
                requested_stages = normalized_stages
        base_job_id = _vcs_opt_str(data, "base_job_id")

        base_root = (
            self._validate_repo_root(repo_root, context="CI")
            if repo_root is not None
            else None
        )
        validated_repo_root_str = str(base_root) if base_root is not None else None
        allowed_roots = self._allowed_repo_roots()
        board_p = _vcs_resolve_path(
            board_path_raw,
            base_root,
            field_name="board_path",
            reject_protected_metadata=True,
        )
        if not board_p.exists() and fb_board and Path(fb_board).is_file():
            board_p = Path(fb_board)
        effective_root = base_root or board_p.parent
        manifest_p = _vcs_discover_manifest_path(manifest_path_raw, effective_root)
        manifest_obj = None
        if intent_raw is not None:
            resolved_intent = _vcs_resolve_path(
                intent_raw,
                effective_root,
                field_name="intent",
                require_root=True,
                reject_protected_metadata=True,
            )
            if manifest_p is not None and manifest_p.is_file():
                with contextlib.suppress(Exception):
                    manifest_obj = load_manifest(manifest_p)
                    manifest_obj.project.intent = str(resolved_intent)
            elif manifest_p is None:
                manifest_obj = default_manifest(board_path=board_p.name)
                manifest_obj.project.intent = str(resolved_intent)
        elif base_root is not None:
            fallback_intent = base_root / "power-intent.yaml"
            if fallback_intent.is_file():
                if manifest_p is None:
                    manifest_obj = default_manifest(board_path=board_p.name)
                    manifest_obj.project.intent = str(fallback_intent)
                elif manifest_p.is_file():
                    with contextlib.suppress(Exception):
                        loaded_m = load_manifest(manifest_p)
                        if not loaded_m.project.intent:
                            loaded_m.project.intent = str(fallback_intent)
                            manifest_obj = loaded_m

        # The panel sends the same pitch and thermal choice as the rail solve.
        # Overlay a request-local manifest only. Never disable required tapeout thermal checks.
        if data.get("dx_mm") is not None or data.get("coupled") is not None:
            if manifest_obj is None:
                manifest_obj = (
                    load_manifest(manifest_p)
                    if manifest_p is not None
                    else default_manifest(board_path=board_p.name)
                )
            profile = manifest_obj.targets.get(target)
            if profile and "physics" in profile.stages:
                if data.get("dx_mm") is not None:
                    profile.dx_mm = _parse_finite_float(
                        data["dx_mm"], "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
                    )
                if data.get("coupled") is not None:
                    profile.coupled = bool(data["coupled"]) or (
                        target == "tapeout-signoff" and profile.coupled
                    )

        base_p = (
            _vcs_resolve_path(
                base_board_raw,
                effective_root,
                field_name="base_board",
                require_root=True,
                reject_protected_metadata=True,
            )
            if base_board_raw is not None
            else None
        )
        out_p: Path | None = (
            _vcs_validate_output_path(
                out_dir_raw,
                repo_root=base_root,
                field_name="out_dir",
                context="CI",
                reject_symlink=True,
                allowed_roots=allowed_roots,
            )
            if out_dir_raw is not None
            else None
        )

        ci_board_for_gate: BoardGeometry | None = None
        inspected_board = None
        ci_tok = _vcs_opt_str(data, "board_token")
        if ci_tok:
            ci_cached = self.server.board_cache.get(ci_tok)
            if ci_cached is not None:
                ci_board_for_gate = ci_cached.board
                if (
                    ci_cached.source_sha256
                    and board_p.suffix.lower() in {".epro2", ".eprj3"}
                    and board_p.suffix.lower() == Path(ci_cached.filename).suffix.lower()
                ):
                    inspected_board = ci_cached.source_sha256, ci_cached.board
        perf_enabled, perf_ratio = self.ctx.board._resolve_performance_mode(
            data, ci_board_for_gate
        )

        base_report: dict[str, Any] | None = None
        if requested_stages is not None:
            if base_job_id:
                with self.server._ci_jobs_lock:
                    base_entry = self.server.ci_jobs.get(base_job_id)
                    if (
                        isinstance(base_entry, dict)
                        and base_entry.get("vault") == vault_key_fingerprint()
                    ):
                        if base_entry.get("status") == "done" and isinstance(
                            base_entry.get("report"), Mapping
                        ):
                            base_report = copy.deepcopy(dict(base_entry["report"]))
                        elif base_entry.get("status") == "cancelled":
                            raw_rep = base_entry.get("report")
                            base_report = (
                                {
                                    **copy.deepcopy(dict(raw_rep)),
                                    "status": "cancelled",
                                    "cancelled": True,
                                }
                                if isinstance(raw_rep, Mapping)
                                else {"status": "cancelled", "cancelled": True}
                            )
            current_sha = ""
            if board_p.exists():
                with contextlib.suppress(Exception):
                    current_sha = _compute_path_sha256(board_p)
            downgraded = True
            reject_reason: str | None = None
            try:
                precheck_settings = resolve_settings(
                    board_p,
                    manifest=manifest_obj,
                    manifest_path=manifest_p,
                    target=target,
                    repo_root=validated_repo_root_str,
                    now_date=None,
                    host_schematic=None,
                    schematic_fetch_diag=None,
                    rule_overrides=rule_overrides,
                    layout_limit_overrides=layout_limit_overrides,
                )
                precheck_design = _resolve_design_json(
                    precheck_settings.manifest.constraints,
                    manifest_path=precheck_settings.manifest_path,
                    board_path=board_p,
                )
                with contextlib.ExitStack() as precheck_stack:
                    _, precheck_intent_path = resolve_intent_override(
                        intent_override, precheck_stack
                    )
                    precheck_conditions = compute_run_conditions(
                        manifest=precheck_settings.manifest,
                        manifest_path=precheck_settings.manifest_path,
                        board_path=board_p,
                        target_cfg=precheck_settings.target_cfg,
                        rules=precheck_settings.rules,
                        layout_limits=precheck_settings.layout_limits,
                        layout_stage=precheck_settings.layout_stage,
                        design=precheck_design,
                        intent_override_path=precheck_intent_path,
                        host_drc=host_drc,
                        host_schematic=precheck_settings.host_schematic,
                        review=None,
                        settings_blob=None,
                    )
                _, _, _, downgraded, reject_reason = resolve_partial_plan_with_reason(
                    requested_stages=requested_stages,
                    target_stages=precheck_settings.target_cfg.stages,
                    base_report=base_report,
                    source_sha256=current_sha,
                    target=target,
                    pcb_index=pcb_index,
                    current_conditions=precheck_conditions,
                    current_conditions_hash=_conditions_hash(precheck_conditions),
                )
            except Exception:
                base_ok, reject_reason = validate_partial_base_report(
                    base_report,
                    source_sha256=current_sha,
                    target=target,
                    pcb_index=pcb_index,
                )
                downgraded = not base_ok
            if downgraded:
                if require_full_signoff:
                    detail = f" ({reject_reason})" if reject_reason else ""
                    raise BridgeValidationError(
                        "Partial stage rerun with require_full_signoff=True requires a completed "
                        "base_job_id matching the current board, pcb_index, target, and "
                        f"conditions{detail}.",
                        error_code="PARTIAL_RERUN_BASE_REQUIRED",
                    )
                requested_stages = None
                base_report = None
                base_job_id = None

        if async_job:
            job_id = f"ci_{uuid.uuid4().hex[:12]}"
            cancel_event = threading.Event()
            initial_progress: dict[str, Any] = {
                "state": "queued",
                "current_stage_index": 0,
                "total_stages": len(requested_stages) if requested_stages else 0,
                "current_stage": "",
                "current_stage_id": "",
                "completed_stages": 0,
                "percent": 0,
                "stages": [],
            }
            job_entry: dict[str, Any] = {
                "vault": vault_key_fingerprint(),
                "job_id": job_id,
                "status": "running",
                "cancel_event": cancel_event,
                "progress": dict(initial_progress),
                "report": None,
                "provenance": None,
                "emitters": None,
                "error": None,
            }
            server_ref = self.server
            with server_ref._ci_jobs_lock:
                server_ref.ci_jobs[job_id] = job_entry
                server_ref.ci_jobs.move_to_end(job_id)
                while len(server_ref.ci_jobs) > 64:
                    server_ref.ci_jobs.popitem(last=False)

            def _mark_cancelled() -> None:
                with server_ref._ci_jobs_lock:
                    job_entry["status"] = "cancelled"
                    job_entry["error"] = None
                    if isinstance(job_entry["progress"], dict):
                        job_entry["progress"] = {
                            **job_entry["progress"],
                            "state": "cancelled",
                        }

            def _on_progress(prog: dict[str, Any]) -> None:
                if cancel_event.is_set():
                    return
                cloned_prog = copy.deepcopy(prog)
                with server_ref._ci_jobs_lock:
                    if job_entry.get("status") != "running":
                        return
                    job_entry["progress"] = cloned_prog

            def _run_async_ci() -> None:
                if cancel_event.is_set():
                    _mark_cancelled()
                    return
                try:
                    if cancel_event.is_set():
                        _mark_cancelled()
                        return
                    with server_ref.solve_semaphore:
                        if cancel_event.is_set():
                            _mark_cancelled()
                            return
                        report_async = run_ci_pipeline(
                            board_p,
                            pcb_index=pcb_index,
                            _inspected_board=inspected_board,
                            manifest_path=manifest_p,
                            manifest=manifest_obj,
                            target=target,
                            base_board=base_p,
                            repo_root=validated_repo_root_str,
                            base_ref=base_ref,
                            out_dir=out_p,
                            write_visual_diff=write_visual_diff,
                            commit_id=commit_id,
                            require_full_signoff=require_full_signoff,
                            on_progress=_on_progress,
                            host_drc=host_drc,
                            intent_override=intent_override,
                            rule_overrides=rule_overrides,
                            layout_limit_overrides=layout_limit_overrides,
                            stages=requested_stages,
                            base_report=base_report,
                            base_job_id=base_job_id,
                            cancel_event=cancel_event,
                        )
                    if cancel_event.is_set() or report_async.get("status") == "cancelled":
                        _mark_cancelled()
                        return
                    if commit_id is not None:
                        ci_rev_async: dict[str, Any] = {
                            "kind": "commit",
                            "sha": commit_id,
                            "dirty": None,
                        }
                    else:
                        ci_rev_async = _working_revision(
                            validated_repo_root_str,
                            str(board_p),
                            allowed_roots=allowed_roots,
                        )
                    prov_async = _build_provenance(
                        scope="board",
                        net=None,
                        revision=ci_rev_async,
                        conditions=dict(report_async.get("conditions") or {}),
                        geometry_hash=str(report_async.get("source_sha256") or "") or None,
                        computed_at=None,
                        source="solved",
                        geometry_hash_kind="source_sha256",
                    )
                    emitters_async = (
                        {
                            "sarif_json": emit_sarif_210(report_async),
                            "junit_xml": emit_junit_xml(report_async),
                            "pr_comment_md": emit_pr_comment_markdown(report_async),
                        }
                        if include_emitters
                        else None
                    )
                    with server_ref._ci_jobs_lock:
                        if cancel_event.is_set() or job_entry.get("status") == "cancelled":
                            job_entry["status"] = "cancelled"
                            job_entry["report"] = None
                            job_entry["error"] = None
                            if isinstance(job_entry["progress"], dict):
                                job_entry["progress"] = {
                                    **job_entry["progress"],
                                    "state": "cancelled",
                                }
                            return
                        job_entry["status"] = "done"
                        job_entry["report"] = report_async
                        job_entry["provenance"] = prov_async
                        job_entry["emitters"] = emitters_async
                        if isinstance(job_entry["progress"], dict):
                            job_entry["progress"] = {
                                **job_entry["progress"],
                                "state": "done",
                                "percent": 100,
                            }
                except SolverWorkerError as exc:
                    if exc.error_code == "CANCELLED" or cancel_event.is_set():
                        _mark_cancelled()
                        return
                    with server_ref._ci_jobs_lock:
                        job_entry["status"] = "error"
                        job_entry["error"] = sanitize_error_text(str(exc))
                        if isinstance(job_entry["progress"], dict):
                            job_entry["progress"] = {
                                **job_entry["progress"],
                                "state": "error",
                            }
                except Exception as exc:
                    if cancel_event.is_set():
                        _mark_cancelled()
                        return
                    with server_ref._ci_jobs_lock:
                        if job_entry.get("status") == "cancelled":
                            return
                        job_entry["status"] = "error"
                        job_entry["error"] = sanitize_error_text(str(exc))
                        if isinstance(job_entry["progress"], dict):
                            job_entry["progress"] = {
                                **job_entry["progress"],
                                "state": "error",
                            }

            async_owner = self._request_session_id()

            def _queued_ci() -> None:
                try:
                    lane = "write" if out_p or write_visual_diff else "background"
                    server_ref.scheduler.run(
                        async_owner,
                        "签核",
                        _run_async_ci,
                        lane,
                        job_id=job_id,
                        cancel_event=cancel_event,
                    )
                except JobRejectedError as exc:
                    if str(exc) == "CANCELLED" or cancel_event.is_set():
                        _mark_cancelled()
                        return
                    with server_ref._ci_jobs_lock:
                        if job_entry.get("status") == "cancelled":
                            return
                        job_entry.update(status="error", error=str(exc))
                        if isinstance(job_entry["progress"], dict):
                            job_entry["progress"] = {
                                **job_entry["progress"],
                                "state": "error",
                            }

            with performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget:
                worker = threading.Thread(
                    target=contextvars.copy_context().run,
                    args=(_queued_ci,),
                    name=f"eprjphys-{job_id}",
                    daemon=True,
                )
                worker.start()
            async_payload: dict[str, Any] = {
                "ok": True,
                "job_id": job_id,
                "status": "running",
                "progress": initial_progress,
            }
            _stamp_performance_metadata(async_payload, perf_budget)
            self._send_json(HTTPStatus.OK, async_payload)
            return {
                "ok": True,
                "target": target,
                "job_id": job_id,
                "status": "running",
            }

        with (
            self.server.solve_semaphore,
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            report = run_ci_pipeline(
                board_p,
                pcb_index=pcb_index,
                _inspected_board=inspected_board,
                manifest_path=manifest_p,
                manifest=manifest_obj,
                target=target,
                base_board=base_p,
                repo_root=validated_repo_root_str,
                base_ref=base_ref,
                out_dir=out_p,
                write_visual_diff=write_visual_diff,
                commit_id=commit_id,
                require_full_signoff=require_full_signoff,
                host_drc=host_drc,
                intent_override=intent_override,
                rule_overrides=rule_overrides,
                layout_limit_overrides=layout_limit_overrides,
                stages=requested_stages,
                base_report=base_report,
                base_job_id=base_job_id,
            )

        if commit_id is not None:
            ci_revision: dict[str, Any] = {"kind": "commit", "sha": commit_id, "dirty": None}
        else:
            ci_revision = _working_revision(
                validated_repo_root_str,
                str(board_p),
                allowed_roots=allowed_roots,
            )
        payload: dict[str, Any] = {
            "ok": True,
            "report": report,
            "provenance": _build_provenance(
                scope="board",
                net=None,
                revision=ci_revision,
                conditions=dict(report.get("conditions") or {}),
                geometry_hash=str(report.get("source_sha256") or "") or None,
                computed_at=None,
                source="solved",
                geometry_hash_kind="source_sha256",
            ),
        }
        _stamp_performance_metadata(payload, perf_budget)
        if include_emitters:
            payload["emitters"] = {
                "sarif_json": emit_sarif_210(report),
                "junit_xml": emit_junit_xml(report),
                "pr_comment_md": emit_pr_comment_markdown(report),
            }
        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "target": target,
            "status": report.get("status"),
            "exit_code": report.get("exit_code"),
        }

    def _manifest_allowed_roots(self) -> tuple[Path, ...]:
        """Return resolved workspace roots authorized for CI manifest I/O."""
        roots: list[Path] = [_managed_workspaces_root()]
        configured = getattr(self.server, "allowed_workspace_roots", ()) or ()
        for root in configured:
            resolved_root = Path(root).expanduser().resolve()
            if resolved_root not in roots:
                roots.append(resolved_root)
        return tuple(roots)

    @staticmethod
    def _reject_manifest_metadata_dirs(
        path: Path,
        *,
        allowed_root: Path | None = None,
    ) -> None:
        """Reject any `.git` or `.eprjphys` segment in manifest paths.

        When `allowed_root` is the managed workspaces root (which defaults to
        `~/.eprjphys/workspaces`), only segments beneath `allowed_root` are
        checked so the parent `.eprjphys` directory itself is not rejected.
        """
        managed_root = _managed_workspaces_root()
        candidates: list[Path] = []
        if allowed_root is not None:
            if path.is_relative_to(allowed_root):
                candidates.append(path.relative_to(allowed_root))
            else:
                candidates.append(path)
            if allowed_root.is_relative_to(managed_root):
                candidates.append(allowed_root.relative_to(managed_root))
            else:
                candidates.append(allowed_root)
        elif path.is_relative_to(managed_root):
            candidates.append(path.relative_to(managed_root))
        else:
            candidates.append(path)

        for candidate in candidates:
            try:
                reject_protected_metadata_dirs(candidate, candidate.name or ".")
            except ValueError as exc:
                raise BridgeValidationError(
                    "Manifest path cannot target .git or .eprjphys metadata directories.",
                    error_code="MANIFEST_INVALID",
                ) from exc

    def _anchor_manifest_base_root(self, base_root: Path) -> Path:
        """Ensure `base_root` resides inside an authorized workspace root."""
        for allowed_root in self._manifest_allowed_roots():
            if base_root.is_relative_to(allowed_root):
                self._reject_manifest_metadata_dirs(base_root, allowed_root=allowed_root)
                return allowed_root
        raise BridgeValidationError(
            "Manifest root must be inside an allowed workspace directory.",
            error_code="MANIFEST_INVALID",
        )

    @classmethod
    def _validate_manifest_target(
        cls,
        resolved: Path,
        base_root: Path,
        *,
        raw_path: Path | None = None,
        allowed_root: Path | None = None,
    ) -> None:
        if resolved.suffix.lower() not in {".yaml", ".yml"} or (
            raw_path is not None and raw_path.suffix.lower() not in {".yaml", ".yml"}
        ):
            raise BridgeValidationError(
                "Manifest path must end with .yaml or .yml.",
                error_code="MANIFEST_INVALID",
            )
        if resolved == base_root or not resolved.is_relative_to(base_root):
            raise BridgeValidationError(
                "Manifest path must not escape repo_root.",
                error_code="MANIFEST_INVALID",
            )
        if allowed_root is not None and (
            not base_root.is_relative_to(allowed_root)
            or not resolved.is_relative_to(allowed_root)
        ):
            raise BridgeValidationError(
                "Manifest path must stay within an allowed workspace directory.",
                error_code="MANIFEST_INVALID",
            )
        cls._reject_manifest_metadata_dirs(base_root, allowed_root=allowed_root)
        cls._reject_manifest_metadata_dirs(resolved, allowed_root=allowed_root)
        if raw_path is not None and not raw_path.is_absolute():
            cls._reject_manifest_metadata_dirs(raw_path)

    def _send_manifest_invalid(self, errors: list[str] | str) -> dict[str, Any]:
        err_list = [errors] if isinstance(errors, str) else list(errors)
        safe_errors = [sanitize_error_text(e) for e in err_list if e]
        err_msg = "; ".join(safe_errors) or "Invalid manifest."
        if not safe_errors:
            safe_errors = [err_msg]
        self._send_json(
            HTTPStatus.BAD_REQUEST,
            {
                "ok": False,
                "error": {
                    "code": "MANIFEST_INVALID",
                    "message": err_msg,
                    "details": {"validation_errors": safe_errors},
                },
                "error_code": "MANIFEST_INVALID",
                "message": err_msg,
                "validation_errors": safe_errors,
            },
        )
        return {"ok": False, "error_code": "MANIFEST_INVALID"}

    def _resolve_manifest_io_path(
        self,
        data: Mapping[str, Any],
        *,
        for_save: bool,
    ) -> tuple[Path | None, Path | None, str]:
        _ = for_save
        fb_root, fb_board = self.ctx.vcs._resolve_board_token_fallback(data)
        repo_root_raw = _vcs_opt_str(data, "repo_root") or fb_root
        board_path_raw = _vcs_opt_str(data, "board_path") or fb_board
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        if repo_root_raw:
            raw_base = Path(repo_root_raw)
            if raw_base.name.casefold() in {".git", ".eprjphys"}:
                raise BridgeValidationError(
                    "Manifest path cannot target .git or .eprjphys metadata directories.",
                    error_code="MANIFEST_INVALID",
                )
            try:
                base_root: Path | None = raw_base.resolve()
            except (OSError, ValueError) as exc:
                raise BridgeValidationError(
                    "Invalid manifest workspace path.",
                    error_code="MANIFEST_INVALID",
                ) from exc
        elif board_path_raw:
            try:
                base_root = Path(board_path_raw).resolve().parent
            except (OSError, ValueError) as exc:
                raise BridgeValidationError(
                    "Invalid manifest board path.",
                    error_code="MANIFEST_INVALID",
                ) from exc
        else:
            base_root = None
        board_name = Path(board_path_raw).name if board_path_raw else "board.epro2"

        allowed_root: Path | None = None
        if base_root is not None:
            allowed_root = self._anchor_manifest_base_root(base_root)

        if manifest_path_raw is not None:
            if base_root is None:
                raise BridgeValidationError(
                    "Manifest path requires 'repo_root', 'board_token', or 'board_path'.",
                    error_code="MANIFEST_INVALID",
                )
            raw_p = Path(manifest_path_raw)
            try:
                resolved = (
                    (base_root / raw_p).resolve() if not raw_p.is_absolute() else raw_p.resolve()
                )
            except (OSError, ValueError) as exc:
                raise BridgeValidationError(
                    "Invalid manifest path.",
                    error_code="MANIFEST_INVALID",
                ) from exc
            self._validate_manifest_target(
                resolved, base_root, raw_path=raw_p, allowed_root=allowed_root
            )
            return resolved, base_root, board_name

        if base_root is not None:
            for fname in ("eprjphys.yaml", "eprjphys.yml"):
                cand = base_root / fname
                if cand.is_file() or cand.is_symlink():
                    resolved_cand = cand.resolve()
                    self._validate_manifest_target(
                        resolved_cand, base_root, raw_path=cand, allowed_root=allowed_root
                    )
                    if resolved_cand.is_file():
                        return resolved_cand, base_root, board_name
            default_cand = (base_root / "eprjphys.yaml").resolve()
            self._validate_manifest_target(default_cand, base_root, allowed_root=allowed_root)
            return default_cand, base_root, board_name

        return None, base_root, board_name

    def _handle_ci_manifest_read(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        try:
            target_path, _, board_name = self._resolve_manifest_io_path(data, for_save=False)
        except BridgeValidationError as exc:
            return self._send_manifest_invalid(str(exc))
        catalog = _get_layout_limits_catalog()

        if target_path is not None and target_path.is_file():
            raw_text = target_path.read_text(encoding="utf-8")
            manifest_dict: dict[str, Any] | None = None
            val_errors: list[str] = []
            try:
                loaded = yaml.safe_load(raw_text)
                if not isinstance(loaded, Mapping):
                    val_errors = ["Manifest root document must be a YAML mapping."]
                else:
                    parsed = parse_manifest_dict(loaded)
                    val_errors = validate_manifest(parsed)
                    manifest_dict = parsed.to_dict()
            except Exception as exc:
                val_errors = [str(exc)]
            payload: dict[str, Any] = {
                "ok": True,
                "exists": True,
                "path": str(target_path),
                "manifest": manifest_dict,
                "yaml_text": raw_text,
                "validation_errors": val_errors,
                "layout_limits_catalog": catalog,
            }
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "exists": True, "valid": not val_errors}

        project_name = _vcs_opt_str(data, "project_name") or Path(board_name).stem
        dm = default_manifest(board_path=board_name, project_name=project_name)
        starter_yaml = generate_starter_manifest(
            board_path=board_name, project_name=dm.project.name
        )
        payload = {
            "ok": True,
            "exists": False,
            "path": str(target_path) if target_path is not None else None,
            "manifest": dm.to_dict(),
            "yaml_text": starter_yaml,
            "validation_errors": [],
            "layout_limits_catalog": catalog,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "exists": False, "valid": True}

    def _handle_ci_manifest_save(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        dry_run = bool(data.get("dry_run"))
        target_path: Path | None = None
        if not dry_run:
            try:
                target_path, _, _ = self._resolve_manifest_io_path(data, for_save=True)
            except BridgeValidationError as exc:
                return self._send_manifest_invalid(str(exc))

            if target_path is None:
                return self._send_manifest_invalid(
                    "Unable to resolve target path for eprjphys.yaml."
                )

        mode = (
            str(data.get("mode") or ("yaml" if data.get("yaml_text") is not None else "structured"))
            .strip()
            .lower()
        )
        val_errors: list[str] = []
        parsed_manifest = None
        raw_yaml_to_save: str | None = None

        if mode == "yaml":
            yaml_text = data.get("yaml_text")
            if not isinstance(yaml_text, str) or not yaml_text.strip():
                val_errors = ["Missing required string field 'yaml_text' for yaml mode."]
            else:
                try:
                    loaded = yaml.safe_load(yaml_text)
                    if not isinstance(loaded, Mapping):
                        val_errors = ["Manifest root document must be a YAML mapping."]
                    else:
                        parsed_manifest = parse_manifest_dict(loaded)
                        val_errors = validate_manifest(parsed_manifest)
                        raw_yaml_to_save = yaml_text
                except Exception as exc:
                    val_errors = [str(exc)]
        elif mode == "structured":
            manifest_raw = data.get("manifest")
            if not isinstance(manifest_raw, Mapping):
                val_errors = ["Missing required mapping field 'manifest' for structured mode."]
            else:
                try:
                    parsed_manifest = parse_manifest_dict(manifest_raw)
                    val_errors = validate_manifest(parsed_manifest)
                except Exception as exc:
                    val_errors = [str(exc)]
        else:
            val_errors = [f"Invalid mode '{mode}'; expected 'structured' or 'yaml'."]

        if val_errors or parsed_manifest is None:
            safe_errors = [sanitize_error_text(e) for e in val_errors]
            err_msg = "; ".join(safe_errors) or "Invalid manifest."
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "ok": False,
                    "error": {
                        "code": "MANIFEST_INVALID",
                        "message": err_msg,
                        "details": {"validation_errors": safe_errors},
                    },
                    "error_code": "MANIFEST_INVALID",
                    "message": err_msg,
                    "validation_errors": safe_errors,
                },
            )
            return {"ok": False, "error_code": "MANIFEST_INVALID"}

        if dry_run:
            rendered_yaml = (
                raw_yaml_to_save
                if raw_yaml_to_save is not None
                else dump_manifest_yaml(parsed_manifest)
            )
            payload: dict[str, Any] = {
                "ok": True,
                "dry_run": True,
                "manifest": parsed_manifest.to_dict(),
                "yaml_text": rendered_yaml,
                "validation_errors": [],
            }
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "dry_run": True, "mode": mode}

        assert target_path is not None
        created = not target_path.exists()
        written_yaml = save_manifest(target_path, parsed_manifest, raw_yaml=raw_yaml_to_save)
        payload = {
            "ok": True,
            "exists": True,
            "created": created,
            "path": str(target_path),
            "manifest": parsed_manifest.to_dict(),
            "yaml_text": written_yaml,
            "validation_errors": [],
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "created": created, "mode": mode}

    def _handle_ci_templates(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        board_path = _vcs_opt_str(data, "board_path", "board.epro2") or "board.epro2"
        project_name = _vcs_opt_str(data, "project_name") or Path(board_path).stem
        provider = _vcs_opt_str(data, "provider", "all") or "all"
        target = _vcs_opt_str(data, "target", "physics-full") or "physics-full"
        manifest_path = _vcs_opt_str(data, "manifest_path", "eprjphys.yaml") or "eprjphys.yaml"

        manifest_yaml = generate_starter_manifest(
            board_path=board_path,
            project_name=project_name,
        )
        workflows = generate_ci_workflow_templates(
            provider=provider,
            manifest_path=manifest_path,
            target=target,
        )
        payload = {
            "ok": True,
            "manifest_yaml": manifest_yaml,
            "workflows": workflows,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "provider": provider, "workflow_count": len(workflows)}
