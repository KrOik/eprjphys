"""HTTP mixin for hardware VCS, visual diff, ledger, and CI signoff endpoints."""

from __future__ import annotations

import base64
import contextlib
import contextvars
import copy
import hashlib
import json
import threading
import uuid
import zipfile
from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from eprjphys.core.envelope import EnvelopeError, sanitize_error_details
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.observability import TimingCollector
from eprjphys.core.payload import sanitize_error_text
from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.core.vault_crypto import VaultDecryptionError, vault_key_fingerprint
from eprjphys.pipeline import intent_from_dict
from eprjphys.server.build_info import detect_git_revision
from eprjphys.server.jobs import JobRejectedError
from eprjphys.server.ota import is_loopback_host
from eprjphys.services.output_paths import reject_protected_metadata_dirs
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.worker_runner import SolverWorkerError
from eprjphys.vcs.archive import read_board_bytes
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
from eprjphys.vcs.lifecycle import (
    editor_source,
    fence_path,
    read_fence,
    rebuilt_copper_summary,
    workspace_lock_for,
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
from eprjphys.vcs.store import (
    HardwareRepo,
    IntegrityError,
    LockConflictError,
    ProtectedBranchError,
    RefNotFoundError,
    RepoNotInitializedError,
    StaleBaseError,
    TagGateError,
    VcsError,
)
from eprjphys.vcs.store import (
    atomic_write_json as _atomic_write_json,
)
from eprjphys.vcs.visual_diff import render_visual_diff_html

from .analysis import _build_provenance, _working_revision
from .common import (
    MAX_DX_MM,
    MIN_DX_MM,
    VAULT_ACCESS_HINT,
    BridgeValidationError,
    LargeProjectConfirmRequiredError,
    VaultAccessDeniedError,
    _parse_bounded_int,
    _parse_finite_float,
    _stamp_performance_metadata,
    _vcs_opt_dict,
    _vcs_opt_str,
    _vcs_opt_str_list,
    _vcs_require_str,
    _vcs_resolve_path,
    parse_pcb_index,
)
from .context import DomainController
from .findings import _get_layout_limits_catalog
from .vcs_helpers import (
    _SUPPORTED_CHECKOUT_PCB_SUFFIXES,
    _vcs_compute_diff_bundle,
    _vcs_diff_provenance,
    _vcs_discover_manifest_path,
    _vcs_validate_output_path,
    _vcs_validate_repo_root,
)
from .workspace import (
    _canonical_upload_digest,
    _ensure_managed_baseline,
    _managed_project_key,
    _managed_workspaces_root,
    _matches_managed_upload,
    _sync_managed_workspace,
    _workspace_seed,
)

if TYPE_CHECKING:
    from .server import BridgeServer


def _accepts_text_html(accept_header: str | None) -> bool:
    """Return True when the HTTP Accept header explicitly opts in to ``text/html``."""
    if not accept_header:
        return False
    for raw_part in accept_header.split(","):
        segments = [seg.strip() for seg in raw_part.split(";") if seg.strip()]
        if not segments:
            continue
        if segments[0].lower() != "text/html":
            continue
        rejected = False
        for param in segments[1:]:
            if "=" not in param:
                continue
            k, v = param.split("=", 1)
            if k.strip().lower() == "q":
                try:
                    if float(v.strip()) <= 0.0:
                        rejected = True
                except ValueError:
                    rejected = True
        if not rejected:
            return True
    return False


def _is_checkout_working_tree_dirty(repo: HardwareRepo, cur_status: dict[str, Any]) -> bool:
    """Return True when the tracked working file has uncommitted changes.

    A working tree is clean when ``cur_status["state"] == "clean"`` against the
    current branch HEAD, or when its exact bytes already match the HEAD commit
    of another branch for the same tracked board (clean cross-branch switch
    where ``switch_branch`` updated HEAD before ``action="checkout"``).
    """
    if cur_status.get("state") == "clean":
        return False
    cur_sha = cur_status.get("source_sha256")
    board_relpath = cur_status.get("board_relpath")
    if not cur_sha or not board_relpath:
        return True
    for branch_info in repo.list_branches():
        branch_cid = branch_info.get("commit_id")
        if not branch_cid:
            continue
        try:
            branch_commit = repo.get_commit(branch_cid)
        except VcsError:
            continue
        if (
            branch_commit.get("board_relpath") == board_relpath
            and branch_commit.get("source_sha256") == cur_sha
        ):
            return False
    return True


class VcsController(DomainController):
    """Domain controller for hardware VCS, visual diff, ledger, and CI signoff endpoints."""

    if TYPE_CHECKING:
        server: BridgeServer

    def _allowed_repo_roots(self) -> tuple[Path, ...]:
        return tuple(getattr(self.server, "allowed_repo_roots", ()))

    def _validate_repo_root(
        self,
        repo_root: str | Path | None,
        *,
        field_name: str = "repo_root",
        context: str = "VCS",
    ) -> Path:
        return _vcs_validate_repo_root(
            repo_root,
            field_name=field_name,
            context=context,
            allowed_roots=self._allowed_repo_roots(),
        )

    def _handle_ci_progress_get(self, query: dict[str, list[str]]) -> dict[str, Any]:
        if not self._check_vcs_loopback():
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

    def _send_vcs_error(
        self,
        status: int,
        *,
        code: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        safe_message = sanitize_error_text(message)
        safe_details = sanitize_error_details(details) if isinstance(details, Mapping) else {}
        payload: dict[str, Any] = {
            "ok": False,
            "error": {
                "code": code,
                "message": safe_message,
                "details": safe_details,
            },
            "error_code": code,
            "message": safe_message,
        }
        self._send_json(status, payload)

    def _check_vcs_loopback(self) -> bool:
        client_host = self.client_address[0] if self.client_address else None
        host_values = self.headers.get_all("Host")
        host_invalid = bool(
            host_values and (len(host_values) != 1 or not is_loopback_host(host_values[0]))
        )
        if (client_host is not None and not is_loopback_host(client_host)) or host_invalid:
            self._send_vcs_error(
                HTTPStatus.FORBIDDEN,
                code="loopback_required",
                message="VCS and CI endpoints are restricted to loopback clients.",
            )
            return False
        return True

    def _dispatch_vcs_or_ci(
        self,
        path: str,
        body: bytes,
        collector: TimingCollector,
    ) -> tuple[str, Any, BaseException | None, str | None]:
        if not self._check_vcs_loopback():
            return "failed", {"ok": False}, None, "loopback_required"

        try:
            with self.server.track_active_request(), collector.span(path.lstrip("/")):
                if body:
                    with contextlib.suppress(Exception):
                        peek = self._decode_json_object(body, allow_empty=True)
                        peek_root = _vcs_opt_str(peek, "repo_root")
                        peek_board = _vcs_opt_str(peek, "board_path")
                        if peek_root:
                            validated_peek = self._validate_repo_root(peek_root)
                            _ensure_managed_baseline(validated_peek, board_path=peek_board)
                        else:
                            self._resolve_board_token_fallback(peek)
                if path == "/api/v1/vcs/init":
                    return "completed", self._handle_vcs_init(body), None, None
                if path == "/api/v1/vcs/status":
                    return "completed", self._handle_vcs_status(body), None, None
                if path == "/api/v1/vcs/log":
                    return "completed", self._handle_vcs_log(body), None, None
                if path == "/api/v1/vcs/commit":
                    return "completed", self._handle_vcs_commit(body), None, None
                if path == "/api/v1/vcs/branches":
                    return "completed", self._handle_vcs_branches(body), None, None
                if path == "/api/v1/vcs/tags":
                    return "completed", self._handle_vcs_tags(body), None, None
                if path == "/api/v1/vcs/revision":
                    return "completed", self._handle_vcs_revision(body), None, None
                if path == "/api/v1/vcs/checkout":
                    return "completed", self._handle_vcs_checkout(body), None, None
                if path == "/api/v1/vcs/locks":
                    return "completed", self._handle_vcs_locks(body), None, None
                if path == "/api/v1/vcs/diff":
                    return "completed", self._handle_vcs_diff(body), None, None
                if path == "/api/v1/vcs/visual-diff":
                    return "completed", self._handle_vcs_visual_diff(body), None, None
                if path == "/api/v1/vcs/ledger":
                    return "completed", self._handle_vcs_ledger(body), None, None
                if path == "/api/v1/vcs/reviews":
                    return "completed", self._handle_vcs_reviews(body), None, None
                if path == "/api/v1/ci/run":
                    return "completed", self._handle_ci_run(body), None, None
                if path == "/api/v1/ci/templates":
                    return "completed", self._handle_ci_templates(body), None, None
                if path == "/api/v1/ci/manifest/read":
                    return "completed", self._handle_ci_manifest_read(body), None, None
                if path == "/api/v1/ci/manifest/save":
                    return "completed", self._handle_ci_manifest_save(body), None, None
            self._send_vcs_error(
                HTTPStatus.NOT_FOUND,
                code="not_found",
                message=f"Unknown endpoint: {path}",
            )
            return "failed", None, None, "not_found"
        except LockConflictError as exc:
            self._send_vcs_error(
                HTTPStatus.CONFLICT,
                code="lock_conflict",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "lock_conflict"
        except LargeProjectConfirmRequiredError as exc:
            self.ctx.board._send_large_project_confirm_required(exc)
            return "failed", None, exc, "LARGE_PROJECT_CONFIRM_REQUIRED"
        except StaleBaseError as exc:
            self._send_vcs_error(
                HTTPStatus.CONFLICT,
                code="stale_base",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "stale_base"
        except TagGateError as exc:
            self._send_vcs_error(
                HTTPStatus.CONFLICT,
                code="tag_gate_failed",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "tag_gate_failed"
        except ProtectedBranchError as exc:
            self._send_vcs_error(
                HTTPStatus.FORBIDDEN,
                code="VCS_PROTECTED_BRANCH",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "VCS_PROTECTED_BRANCH"
        except RepoNotInitializedError as exc:
            self._send_vcs_error(
                HTTPStatus.BAD_REQUEST,
                code="not_initialized",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "not_initialized"
        except RefNotFoundError as exc:
            self._send_vcs_error(
                HTTPStatus.NOT_FOUND,
                code="ref_not_found",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "ref_not_found"
        except IntegrityError as exc:
            self._send_vcs_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                code="integrity_error",
                message=str(exc),
                details=exc.details,
            )
            return "failed", None, exc, "integrity_error"
        except VaultAccessDeniedError as exc:
            self._send_vcs_error(403, code="VAULT_ACCESS_DENIED", message=VAULT_ACCESS_HINT)
            return "failed", None, exc, "VAULT_ACCESS_DENIED"
        except VaultDecryptionError as exc:
            self._send_vcs_error(403, code="VCS_VAULT_LOCKED", message="Vault locked")
            return "failed", None, exc, "VCS_VAULT_LOCKED"
        except VcsError as exc:
            if exc.error_code == "VCS_VAULT_LOCKED":
                self._send_vcs_error(403, code=exc.error_code, message=str(exc))
                return "failed", None, exc, exc.error_code
            raw_code = exc.error_code.lower()
            if exc.error_code in {"VCS_BRANCH_EXISTS", "VCS_TAG_EXISTS"}:
                code = raw_code.removeprefix("vcs_")
                status = HTTPStatus.CONFLICT
            elif exc.error_code == "VCS_EXP_NOT_FOUND":
                code = "exp_not_found"
                status = HTTPStatus.NOT_FOUND
            else:
                code = raw_code
                status = HTTPStatus.BAD_REQUEST
            self._send_vcs_error(status, code=code, message=str(exc), details=exc.details)
            return "failed", None, exc, code
        except FileNotFoundError as exc:
            self._send_vcs_error(
                HTTPStatus.NOT_FOUND,
                code="file_not_found",
                message=str(exc),
            )
            return "failed", None, exc, "file_not_found"
        except EnvelopeError as exc:
            code = exc.error_code.lower()
            self._send_vcs_error(
                HTTPStatus.BAD_REQUEST,
                code=code,
                message=exc.detail_message,
            )
            return "failed", None, exc, code
        except (
            BridgeValidationError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
            zipfile.BadZipFile,
        ) as exc:
            self._send_vcs_error(
                HTTPStatus.BAD_REQUEST,
                code="bad_request",
                message=str(exc),
            )
            return "failed", None, exc, "bad_request"
        except SolverWorkerError:
            raise
        except Exception as exc:
            self._send_vcs_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                code="internal_error",
                message=str(exc),
            )
            return "failed", None, exc, "internal_error"

    def _resolve_board_token_fallback(
        self, data: Mapping[str, Any]
    ) -> tuple[str | None, str | None]:
        """Resolve (managed_workspace_root, managed_board_path) from an optional board_token."""
        token = _vcs_opt_str(data, "board_token")
        if not token:
            return None, None
        entry = self.server.board_cache.get(token)
        if entry is None:
            return None, None
        if entry.workspace_error:
            # Status, log and diff requests must not replay a rejected upload.
            return None, None
        if entry.managed_board_path and Path(entry.managed_board_path).is_file():
            _ensure_managed_baseline(
                entry.managed_workspace_root, board_path=entry.managed_board_path
            )
            return entry.managed_workspace_root, entry.managed_board_path
        if entry._sealed_raw:
            ws = _sync_managed_workspace(
                entry.raw_bytes,
                entry.filename,
                project_uuid=entry.project_uuid,
                document_uuid=entry.document_uuid,
                project_name=entry.project_name,
            )
            if "workspace_error" not in ws:
                entry.managed_workspace_root = ws["repo_root"]
                entry.managed_board_path = ws["board_path"]
                _ensure_managed_baseline(
                    entry.managed_workspace_root, board_path=entry.managed_board_path
                )
                return entry.managed_workspace_root, entry.managed_board_path
        return entry.managed_workspace_root, entry.managed_board_path

    def _apply_diff_board_token_fallback(self, data: dict[str, Any]) -> dict[str, Any]:
        """Fill missing repo_root / workdir board path from board_token when present."""
        fb_root, fb_board = self._resolve_board_token_fallback(data)
        if fb_root is None and fb_board is None:
            return data
        out = dict(data)
        if not _vcs_opt_str(out, "repo_root") and fb_root:
            out["repo_root"] = fb_root
        raw_repo_root = _vcs_opt_str(out, "repo_root")
        base_root = self._validate_repo_root(raw_repo_root) if raw_repo_root else None
        if fb_board:
            for ref_key, path_key in (("base_ref", "base_path"), ("head_ref", "head_path")):
                if _vcs_opt_str(out, ref_key):
                    continue
                raw_p = _vcs_opt_str(out, path_key)
                if raw_p is None:
                    out[path_key] = fb_board
                else:
                    resolved = _vcs_resolve_path(
                        raw_p,
                        base_root,
                        field_name=path_key,
                        reject_protected_metadata=True,
                    )
                    if not resolved.is_file():
                        out[path_key] = fb_board
        return out

    def _handle_vcs_init(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, _ = self._resolve_board_token_fallback(data)
        repo_root = _vcs_opt_str(data, "repo_root") or fb_root
        if not repo_root:
            repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        default_branch = _vcs_opt_str(data, "default_branch", "main") or "main"
        repo = HardwareRepo(validated_root)
        info = repo.init(default_branch=default_branch)
        payload = {
            "ok": True,
            "repo": {**info, "repo_root": str(repo.root_dir)},
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "created": info.get("created"), "branch": info.get("branch")}

    def _build_manifest_summary(
        self,
        repo_root: str | Path | None,
        *,
        board_path: str | Path | None = None,
        manifest_path: str | None = None,
    ) -> dict[str, Any]:
        base_root = Path(repo_root).resolve() if repo_root else None
        cand = _vcs_discover_manifest_path(manifest_path, base_root)
        if cand is None and board_path:
            bp = (
                _vcs_resolve_path(
                    str(board_path),
                    base_root,
                    field_name="board_path",
                    reject_protected_metadata=True,
                )
                if base_root is not None
                else Path(board_path).resolve()
            )
            for name in ("eprjphys.yaml", "eprjphys.yml"):
                c = bp.parent / name
                if c.is_file():
                    cand = c
                    break
        if cand is not None and cand.is_file():
            with contextlib.suppress(Exception):
                m = load_manifest(cand)
                return {
                    "exists": True,
                    "path": str(cand),
                    "targets": {name: cfg.to_dict() for name, cfg in m.targets.items()},
                    "gates": m.gates.to_dict(),
                    "protected_branches": list(m.project.protected_branches),
                }
        dm = default_manifest()
        return {
            "exists": False,
            "path": str(cand) if cand is not None else None,
            "targets": {name: cfg.to_dict() for name, cfg in dm.targets.items()},
            "gates": dm.gates.to_dict(),
            "protected_branches": list(dm.project.protected_branches),
        }

    def _handle_vcs_status(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, fb_board = self._resolve_board_token_fallback(data)
        repo_root = _vcs_opt_str(data, "repo_root") or fb_root
        if not repo_root:
            repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        board_path_raw = _vcs_opt_str(data, "board_path")
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        include_git = bool(data.get("include_git", False))
        repo = HardwareRepo(validated_root)
        resolved_board_p: Path | None = (
            _vcs_resolve_path(
                board_path_raw,
                repo.root_dir,
                field_name="board_path",
                reject_protected_metadata=True,
            )
            if board_path_raw is not None
            else None
        )
        manifest_summary = self._build_manifest_summary(
            repo.root_dir,
            board_path=resolved_board_p or fb_board,
            manifest_path=manifest_path_raw,
        )

        if not repo.is_initialized():
            payload: dict[str, Any] = {
                "ok": True,
                "initialized": False,
                "branch": None,
                "head_commit": None,
                "board_status": None,
                "locks": [],
                "branches": [],
                "tags": [],
            }
            if manifest_summary.get("exists"):
                payload["manifest_summary"] = manifest_summary
            if include_git:
                payload["git_revision"] = detect_git_revision(validated_root)
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "initialized": False}

        branch = repo.current_branch()
        head_commit: dict[str, Any] | None = None
        with contextlib.suppress(RefNotFoundError):
            head_commit = repo.get_commit("HEAD")

        board_status: dict[str, Any] | None = None
        if resolved_board_p is not None:
            board_p = resolved_board_p
            if not board_p.exists() and fb_board and Path(fb_board).is_file():
                board_p = Path(fb_board)
            if not board_p.exists():
                raise FileNotFoundError(
                    f"Board path does not exist: {sanitize_error_text(board_path_raw or '')}"
                )
            board_status = repo.status(board_p)
        elif fb_board and Path(fb_board).is_file():
            board_status = repo.status(Path(fb_board))

        locks = repo.list_locks(include_expired=False)
        branches = repo.list_branches()
        tags = repo.list_tags()

        pending_fence = read_fence(repo)
        payload = {
            "ok": True,
            "initialized": True,
            "branch": branch,
            "head_commit": head_commit,
            "board_status": board_status,
            "editor_pending": bool(pending_fence),
            "locks": locks,
            "branches": branches,
            "tags": tags,
            "manifest_summary": manifest_summary,
        }
        if pending_fence:
            payload["pending_fence"] = {
                "board": pending_fence.get("board"),
                "transaction_id": pending_fence.get("transaction_id"),
                "from_sha": pending_fence.get("from_sha"),
                "to_sha": pending_fence.get("to_sha"),
            }
        if include_git:
            payload["git_revision"] = detect_git_revision(validated_root)
        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "initialized": True,
            "branch": branch,
            "lock_count": len(locks),
        }

    def _handle_vcs_log(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        ref = _vcs_opt_str(data, "ref")
        limit = (
            _parse_bounded_int(data["limit"], "limit", min_val=1, max_val=500)
            if data.get("limit") is not None
            else 50
        )
        repo = HardwareRepo(validated_root)
        commits = repo.log(ref=ref, limit=limit)
        branch = repo.current_branch()
        payload = {
            "ok": True,
            "branch": branch,
            "commits": commits,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "branch": branch, "commit_count": len(commits)}

    def _handle_vcs_commit(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, fb_board = self._resolve_board_token_fallback(data)
        repo_root = _vcs_opt_str(data, "repo_root") or fb_root
        if not repo_root:
            repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        board_path_raw = _vcs_opt_str(data, "board_path") or fb_board
        if not board_path_raw:
            board_path_raw = _vcs_require_str(data, "board_path")
        message = _vcs_require_str(data, "message")
        author = _vcs_opt_str(data, "author", "engineer") or "engineer"
        owner = _vcs_opt_str(data, "owner")
        lock_token = _vcs_opt_str(data, "lock_token")
        require_lock = bool(data.get("require_lock", False))
        release_lock = bool(data.get("release_lock", False))
        metadata = _vcs_opt_dict(data, "metadata")

        repo = HardwareRepo(validated_root)
        board_p = _vcs_resolve_path(
            board_path_raw,
            repo.root_dir,
            field_name="board_path",
            reject_protected_metadata=True,
        )
        if not board_p.exists() and fb_board and Path(fb_board).is_file():
            board_p = Path(fb_board)
        token = _vcs_opt_str(data, "board_token")
        expected = _vcs_opt_str(data, "expected_source")
        with workspace_lock_for(repo.root_dir):
            if read_fence(repo):
                raise VcsError(
                    "工作区已恢复，请先完成画布同步再提交。",
                    error_code="EDITOR_SYNC_PENDING",
                )
            if token and repo.is_initialized() and repo._encryption_key():
                entry = self.server.board_cache.get(token)
                if (not entry or not entry.managed_board_path
                        or Path(entry.managed_board_path).resolve() != board_p.resolve()
                        or not _matches_managed_upload(entry, read_board_bytes(board_p))):
                    raise ValueError("画布或工作区已变化，请重新同步后提交。")
                expected = expected or entry.managed_source_sha256
            commit = repo.commit(
                board_p,
                message,
                author=author,
                owner=owner,
                lock_token=lock_token,
                require_lock=require_lock,
                metadata=metadata,
                expected_source=expected,
                release_lock=release_lock,
            )
        payload = {"ok": True, "commit": commit}
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "commit_id": commit.get("commit_id")}

    def _handle_vcs_branches(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        action = (_vcs_opt_str(data, "action", "list") or "list").lower()
        repo = HardwareRepo(validated_root)

        result: dict[str, Any] | None = None
        if action == "list":
            pass
        elif action == "create":
            name = _vcs_require_str(data, "name")
            start_ref = _vcs_opt_str(data, "start_ref")
            force = bool(data.get("force", False))
            result = repo.create_branch(name, start_ref=start_ref, force=force)
        elif action == "switch":
            name = _vcs_require_str(data, "name")
            result = repo.switch_branch(name)
        elif action == "delete":
            name = _vcs_require_str(data, "name")
            result = repo.delete_branch(name)
        else:
            raise BridgeValidationError(
                f"Invalid branch action '{action}'; "
                "expected 'list', 'create', 'switch', or 'delete'."
            )

        branches = repo.list_branches()
        current_branch = repo.current_branch()
        payload: dict[str, Any] = {
            "ok": True,
            "current_branch": current_branch,
            "branches": branches,
        }
        if result is not None:
            payload["result"] = result
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "action": action, "current_branch": current_branch}

    def _handle_vcs_tags(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        action = (_vcs_opt_str(data, "action", "list") or "list").lower()
        repo = HardwareRepo(validated_root)

        tag: dict[str, Any] | None = None
        if action == "list":
            pass
        elif action == "create":
            name = _vcs_require_str(data, "name")
            ref = _vcs_opt_str(data, "ref", "HEAD") or "HEAD"
            require_checks_passed = bool(data.get("require_checks_passed", False))
            required_checks = _vcs_opt_str_list(data, "required_checks")
            waiver = _vcs_opt_dict(data, "waiver")
            tag = repo.create_tag(
                name,
                ref=ref,
                require_checks_passed=require_checks_passed,
                required_checks=required_checks,
                waiver=waiver,
            )
        else:
            raise BridgeValidationError(
                f"Invalid tag action '{action}'; expected 'list' or 'create'."
            )

        tags = repo.list_tags()
        payload: dict[str, Any] = {
            "ok": True,
            "tags": tags,
        }
        if tag is not None:
            payload["tag"] = tag
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "action": action, "tag_count": len(tags)}

    def _handle_vcs_revision(self, body: bytes) -> dict[str, Any]:
        """Export a verified copy or restore the same tracked PCB via the transaction gate."""
        from eprjphys.vcs.savepoint import savepoint

        data = self._decode_json_object(body)
        validated_root = self._validate_repo_root(_vcs_require_str(data, "repo_root"))
        repo = HardwareRepo(validated_root)
        action = _vcs_require_str(data, "action")
        target = repo.get_commit(_vcs_require_str(data, "ref"))
        cid = target["commit_id"]
        name = Path(target["board_relpath"]).name
        if action == "copy":
            raw = repo.get_blob(target["raw_blob"])
            if target["summary"]["raw_kind"] == "directory_zip":
                name += ".zip"
            elif hashlib.sha256(raw).hexdigest() != target["source_sha256"]:
                raise ValueError("历史文件校验失败。")
            self._send_json(HTTPStatus.OK, {
                "ok": True, "filename": f"{Path(name).stem}-{cid[:8]}{Path(name).suffix}",
                "content_base64": base64.b64encode(raw).decode("ascii"),
            })
            return {"ok": True, "commit_id": cid}

        preview = action == "preview_copper"
        if not preview and (action not in ("restore", "overwrite", "resume", "checkout")
                            or data.get("confirmed") is not True):
            raise ValueError("请确认要恢复的版本。")
        force_editor_sync = action == "resume" and data.get("force_editor_sync") is True
        if ((action == "overwrite" or force_editor_sync)
                and data.get("overwrite_confirmed") is not True):
            raise ValueError("覆盖工作区需要再次确认。")
        board = _vcs_resolve_path(
            _vcs_require_str(data, "board_path"),
            repo.root_dir,
            field_name="board_path",
            reject_protected_metadata=True,
        )
        if (board.is_symlink() or not board.is_file()
                or not board.resolve().is_relative_to(repo.root_dir)
                or repo.config_file.parent in board.resolve().parents):
            raise ValueError("请选择仓库内的 PCB 文件。")
        board = board.resolve()
        status = repo.status(board)
        head = _vcs_require_str(data, "expected_head")
        if head != status["head_commit_id"] or status["branch"] != _vcs_require_str(data, "branch"):
            raise ValueError("分支或最新版本已变化，请刷新后重试。")
        if (target["summary"]["raw_kind"] != "file"
                or target["board_relpath"] != status["board_relpath"]
                or repo.get_commit(head)["board_relpath"] != status["board_relpath"]):
            raise ValueError("只能恢复同一 PCB 文件的历史版本。")
        managed = bool(repo._encryption_key())
        pending = read_fence(repo)
        if pending and action != "resume" and not preview:
            raise ValueError("上次恢复尚未同步至编辑器，请先继续同步。")
        if (action == "resume" or preview) and (
            not pending or cid != head or pending["board"] != name
            or pending["to_sha"] != target["source_sha256"]
            or status["source_sha256"] != pending["to_sha"]
        ):
            raise ValueError("待同步的版本已变化，请刷新。")

        response = {"ok": True, "commit_id": cid}
        if action == "checkout" and status["source_sha256"] == target["source_sha256"]:
            response["unchanged"] = True
            self._send_json(HTTPStatus.OK, response)
            return {"ok": True, "commit_id": cid}
        if preview:
            project = _vcs_require_str(data, "project_uuid")
            document = _vcs_require_str(data, "document_uuid")
            seed = _workspace_seed(name, project, document, None)
            key = _managed_project_key(seed, name, document)
            tx = _vcs_require_str(data, "restore_transaction_id")
            if (not managed or board != _managed_workspaces_root() / key / name
                    or tx != pending["transaction_id"] or not pending.get("to_editor_blob")):
                raise ValueError("覆铜核对的工程或恢复目标已变化。")
            summary = rebuilt_copper_summary(
                repo.get_blob(pending["to_editor_blob"]).decode(),
                _vcs_require_str(data, "editor_source"),
            )
            self._send_json(HTTPStatus.OK, {**response, "transaction_id": tx, "copper": summary})
            return response
        if managed:
            token = (_vcs_opt_str(data, "board_token") if force_editor_sync
                     else _vcs_require_str(data, "board_token"))
            entry = self.server.board_cache.get(token) if token else None
            if entry is None:
                if not force_editor_sync or not pending:
                    raise ValueError("请先同步当前板卡并确认工作区。")
                req_proj = _vcs_opt_str(data, "project_uuid")
                req_doc = _vcs_opt_str(data, "document_uuid")
                if not req_proj or not req_doc:
                    raise ValueError("请先同步当前板卡并确认工作区。")
                entry = self.server.board_cache.latest(
                    project_uuid=req_proj,
                    document_uuid=req_doc,
                )
                token = entry.board_token if entry else None
            if entry is None:
                # A restart drops board tokens, but not the verified pending revision.
                # Re-bind only a confirmed resume to its exact vault/project/document.
                seed = _workspace_seed(name, req_proj, req_doc, None)
                key = _managed_project_key(seed, name, req_doc)
                if board != _managed_workspaces_root() / key / name:
                    raise ValueError("当前编辑器与目标板卡不匹配。")
                project_uuid, document_uuid = req_proj, req_doc
            else:
                bound = entry.managed_board_path or (entry.pending_board_path if pending else None)
                if not bound or Path(bound).resolve() != board:
                    raise ValueError("请先同步当前板卡并确认工作区。")
                if not pending and not _matches_managed_upload(entry, read_board_bytes(board)):
                    raise ValueError("画布与工作区内容不一致，请重新同步。")
                project_uuid, document_uuid = entry.project_uuid, entry.document_uuid
            if document_uuid:
                if (not project_uuid or project_uuid != data.get("project_uuid")
                        or document_uuid != data.get("document_uuid")):
                    raise ValueError("当前编辑器与目标板卡不匹配。")
                try:
                    board_bytes = read_board_bytes(board)
                    target_raw = repo.get_blob(target["raw_blob"])
                    expected_sha = pending["from_sha"] if pending else status["source_sha256"]
                    expected_raw = (
                        repo.get_blob(expected_sha)
                        if pending and repo.has_blob(expected_sha)
                        else (None if pending else board_bytes)
                    )
                    expected_digest = (
                        _canonical_upload_digest(expected_raw) if expected_raw is not None else None
                    )
                    target_digest = _canonical_upload_digest(target_raw)
                    expected_blob = (
                        pending.get("from_editor_blob") if pending
                        else repo.editor_blob(expected_sha, working=True)
                    )
                    try:
                        resolved_expected_source = editor_source(
                            repo,
                            expected_sha,
                            canonical_digest=expected_digest,
                            raw_bytes=expected_raw,
                            document_uuid=document_uuid,
                            blob=expected_blob,
                        )
                    except (FileNotFoundError, ValueError):
                        if not force_editor_sync:
                            raise
                        resolved_expected_source = ""
                    editor_payload = dict(
                        action="restore", board_token=token, project_uuid=project_uuid,
                        document_uuid=document_uuid,
                        expected_source=resolved_expected_source,
                        restore_source=editor_source(
                            repo,
                            target["source_sha256"],
                            canonical_digest=target_digest,
                            raw_bytes=target_raw,
                            document_uuid=document_uuid,
                            blob=target.get("editor_source_blob"),
                        ),
                    )
                    if force_editor_sync:
                        editor_payload["force"] = True
                    response["editor"] = editor_payload
                except (FileNotFoundError, ValueError) as exc:
                    raise ValueError("缺少编辑器源码，请先同步当前 PCB 或另存历史副本。") from exc
            else:
                response.update(filename=name, content_base64=base64.b64encode(
                    repo.get_blob(target["raw_blob"])
                ).decode("ascii"))

        if pending and "editor" in response:
            response["editor"]["transaction_id"] = pending["transaction_id"]
        if action == "checkout":
            with workspace_lock_for(repo.root_dir):
                cur_status = repo.status(board)
                if cur_status["head_commit_id"] != head or cur_status["branch"] != status["branch"]:
                    raise ValueError("分支或最新版本已变化，请刷新后重试。")
                if cur_status["source_sha256"] != target["source_sha256"]:
                    dirty = _is_checkout_working_tree_dirty(repo, cur_status)
                    if dirty:
                        if data.get("overwrite_confirmed") is not True:
                            raise VcsError(
                                "工作区存在未提交改动，请先提交或确认覆盖工作区。",
                                error_code="VCS_DIRTY_WORKING_TREE",
                                details={
                                    "board_relpath": cur_status["board_relpath"],
                                    "state": cur_status["state"],
                                    "source_sha256": cur_status["source_sha256"],
                                    "head_commit_id": cur_status["head_commit_id"],
                                },
                            )
                        if cur_status["source_sha256"] != _vcs_require_str(data, "expected_source"):
                            raise ValueError("工作区内容已变化，请刷新后重试。")

                        def stage_checkout_editor_request(repo, board, fence):
                            if (
                                fence["from_sha"] != cur_status["source_sha256"]
                                or fence["to_sha"] != target["source_sha256"]
                            ):
                                raise ValueError("恢复内容已变化。")
                            response["editor"]["transaction_id"] = fence["transaction_id"]

                        req_owner = _vcs_opt_str(data, "owner") or "human:engineer"
                        result = savepoint(
                            dict(
                                action="revert",
                                repo_root=repo.root_dir,
                                board_path=board,
                                ref=cid,
                                expected_head=head,
                                expected_branch=status["branch"],
                                expected_source=cur_status["source_sha256"],
                                snapshot_before_restore=True,
                                document_uuid=data.get("document_uuid"),
                                author=req_owner,
                                owner=req_owner,
                                revalidate=bool(data.get("revalidate", False)),
                                editor_restore=(
                                    stage_checkout_editor_request
                                    if "editor" in response
                                    else None
                                ),
                            )
                        )
                        if not result.get("commit_id") or result.get("restored_from") != cid:
                            raise ValueError(result.get("error") or "恢复失败，请刷新版本记录。")
                        if result.get("editor_error"):
                            raise ValueError(result["editor_error"])
                        response.update(
                            commit_id=result["commit_id"],
                            backup_id=result.get("backup_id"),
                            revalidation=result.get("revalidation"),
                        )
                    else:
                        txid = uuid.uuid4().hex
                        wrote_fence = False
                        if managed and "editor" in response:
                            from_blob = repo.editor_blob(cur_status["source_sha256"], working=True)
                            to_blob = target.get("editor_source_blob") or repo.editor_blob(
                                target["source_sha256"]
                            )
                            _atomic_write_json(
                                fence_path(repo),
                                {
                                    "board": board.name,
                                    "from_sha": cur_status["source_sha256"],
                                    "to_sha": target["source_sha256"],
                                    "from_editor_blob": from_blob,
                                    "to_editor_blob": to_blob,
                                    "transaction_id": txid,
                                },
                            )
                            wrote_fence = True
                            response["editor"]["transaction_id"] = txid
                        try:
                            repo.checkout(
                                cid,
                                board,
                                force=cur_status.get("state") != "clean",
                            )
                        except Exception:
                            if wrote_fence:
                                current_fence = read_fence(repo)
                                if current_fence and current_fence.get("transaction_id") == txid:
                                    fence_path(repo).unlink(missing_ok=True)
                            raise
                else:
                    response.pop("editor", None)
                    response.pop("content_base64", None)
                    response["unchanged"] = True
            if not managed and not response.get("unchanged"):
                response.update(
                    filename=name,
                    content_base64=base64.b64encode(
                        repo.get_blob(target["raw_blob"])
                    ).decode("ascii"),
                )
        elif action != "resume":
            if status["source_sha256"] != _vcs_require_str(data, "expected_source"):
                raise ValueError("工作区内容已变化，请刷新后重试。")

            def stage_editor_request(repo, board, fence):
                # The panel writes only after this response. Keep the fence until re-export.
                if (fence["from_sha"] != status["source_sha256"]
                        or fence["to_sha"] != target["source_sha256"]):
                    raise ValueError("恢复内容已变化。")
                response["editor"]["transaction_id"] = fence["transaction_id"]

            req_owner = _vcs_opt_str(data, "owner") or "human:engineer"
            result = savepoint(dict(
                action="revert", repo_root=repo.root_dir, board_path=board, ref=cid,
                expected_head=head, expected_branch=status["branch"],
                expected_source=status["source_sha256"],
                snapshot_before_restore=action == "overwrite",
                document_uuid=data.get("document_uuid"),
                author=req_owner,
                owner=req_owner,
                revalidate=bool(data.get("revalidate", False)),
                editor_restore=stage_editor_request if "editor" in response else None,
            ))
            if not result.get("commit_id") or result.get("restored_from") != cid:
                raise ValueError(result.get("error") or "恢复失败，请刷新版本记录。")
            if result.get("editor_error"):
                raise ValueError(result["editor_error"])
            response.update(commit_id=result["commit_id"], backup_id=result.get("backup_id"),
                            revalidation=result.get("revalidation"))
        self._send_json(HTTPStatus.OK, response)
        return {"ok": True, "commit_id": response["commit_id"]}

    def _handle_vcs_checkout(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root, context="Checkout")
        ref = _vcs_require_str(data, "ref")
        output_path_raw = _vcs_require_str(data, "output_path")
        repo = HardwareRepo(validated_root)

        record = repo.get_commit(ref)
        raw_kind = (record.get("summary") or {}).get("raw_kind")
        suffix = Path(str(record.get("board_relpath") or "")).suffix.lower()
        if raw_kind != "file" or suffix not in _SUPPORTED_CHECKOUT_PCB_SUFFIXES:
            raise BridgeValidationError("Only a supported PCB file can be extracted.")

        out_p = _vcs_validate_output_path(
            output_path_raw,
            repo_root=repo.root_dir,
            field_name="output_path",
            context="Checkout",
            allowed_suffixes=(suffix,),
            reject_symlink=True,
            allowed_roots=self._allowed_repo_roots(),
        )
        board_target = (repo.root_dir / str(record.get("board_relpath") or "")).resolve()
        if out_p == board_target or out_p.exists():
            raise BridgeValidationError(
                "Use a new file for checkout. To replace the PCB use vcs revert."
            )

        out_p.parent.mkdir(parents=True, exist_ok=True)
        try:
            with out_p.open("xb"):
                pass
        except FileExistsError as exc:
            raise BridgeValidationError(
                "Use a new file for checkout. To replace the PCB use vcs revert."
            ) from exc

        try:
            checkout = repo.checkout(record["commit_id"], out_p)
        except Exception:
            out_p.unlink(missing_ok=True)
            raise
        payload = {"ok": True, "checkout": checkout}
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "commit_id": checkout.get("commit_id")}

    def _handle_vcs_locks(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        action = (_vcs_opt_str(data, "action", "list") or "list").lower()
        repo = HardwareRepo(validated_root)

        lock_result: dict[str, Any] | None = None
        include_lock = False
        if action == "list":
            include_expired = bool(data.get("include_expired", False))
            locks = repo.list_locks(include_expired=include_expired)
        elif action == "acquire":
            target = _vcs_require_str(data, "target")
            owner = _vcs_require_str(data, "owner")
            scope = _vcs_opt_str(data, "scope", "board") or "board"
            base_sha256 = _vcs_opt_str(data, "base_sha256")
            reason = _vcs_opt_str(data, "reason", "") or ""
            ttl_seconds = (
                _parse_bounded_int(
                    data["ttl_seconds"], "ttl_seconds", min_val=1, max_val=86400 * 30
                )
                if data.get("ttl_seconds") is not None
                else 3600
            )
            force = bool(data.get("force", False))
            lock_result = repo.acquire_lock(
                target,
                owner,
                scope=scope,
                base_sha256=base_sha256,
                reason=reason,
                ttl_seconds=ttl_seconds,
                force=force,
            )
            include_lock = True
            locks = repo.list_locks(include_expired=False)
        elif action == "release":
            target = _vcs_opt_str(data, "target")
            owner = _vcs_opt_str(data, "owner")
            lock_id = _vcs_opt_str(data, "lock_id")
            force = bool(data.get("force", False))
            if target is None and lock_id is not None:
                matched = next(
                    (
                        item
                        for item in repo.list_locks(include_expired=True)
                        if item.get("lock_id") == lock_id
                    ),
                    None,
                )
                if matched is not None and matched.get("target"):
                    lock_result = repo.release_lock(
                        str(matched["target"]),
                        owner=owner,
                        lock_id=lock_id,
                        force=force,
                    )
                else:
                    lock_result = None
            else:
                req_target = _vcs_require_str(data, "target")
                lock_result = repo.release_lock(
                    req_target,
                    owner=owner,
                    lock_id=lock_id,
                    force=force,
                )
            include_lock = True
            locks = repo.list_locks(include_expired=False)
        else:
            raise BridgeValidationError(
                f"Invalid lock action '{action}'; expected 'list', 'acquire', or 'release'."
            )

        payload: dict[str, Any] = {
            "ok": True,
            "locks": locks,
        }
        if include_lock:
            payload["lock"] = lock_result
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "action": action, "lock_count": len(locks)}

    def _handle_vcs_diff(self, body: bytes) -> dict[str, Any]:
        check_solver_cancelled()
        data = self._apply_diff_board_token_fallback(self._decode_json_object(body))
        include_geometry = bool(data.get("include_geometry", False))
        top_k: int | None = None
        if data.get("top_k") is not None:
            top_k = _parse_bounded_int(data["top_k"], "top_k", min_val=1, max_val=5000)

        active_intent_obj: PowerIntent | None = None
        if isinstance(data.get("intent"), Mapping):
            active_intent_obj, _ = intent_from_dict(data["intent"])
        else:
            tok = _vcs_opt_str(data, "board_token")
            if tok:
                cached_entry = self.server.board_cache.get(tok)
                if cached_entry is not None:
                    active_intent_obj = cached_entry.intent

        diff_conditions: dict[str, Any] = {}
        diff_result, _ = _vcs_compute_diff_bundle(
            data,
            solve_semaphore=self.server.solve_semaphore,
            conditions_out=diff_conditions,
            intent_override=active_intent_obj,
            board_cache=self.server.board_cache,
            allowed_roots=self._allowed_repo_roots(),
        )

        ecn_items = list(diff_result.get("ecn_items") or [])
        physics_attr = list(diff_result.get("physics_attribution") or [])
        if top_k is not None:
            ecn_items = ecn_items[:top_k]
            physics_attr = physics_attr[:top_k]

        payload: dict[str, Any] = {
            "ok": True,
            "summary": diff_result["summary"],
            "ecn_items": ecn_items,
            "bom_diff": diff_result["bom_diff"],
            "placement_diff": diff_result["placement_diff"],
            "netlist_diff": diff_result["netlist_diff"],
            "stackup_diff": diff_result["stackup_diff"],
            "layer_diff": diff_result["layer_diff"],
            "physics_attribution": physics_attr,
            "base_meta": diff_result["base_meta"],
            "head_meta": diff_result["head_meta"],
        }
        if diff_result.get("physics_verdict") is not None:
            payload["physics_verdict"] = diff_result["physics_verdict"]
        if include_geometry:
            payload["base_geometry"] = diff_result["base_geometry"]
            payload["head_geometry"] = diff_result["head_geometry"]
        check_solver_cancelled()
        payload["provenance"] = _vcs_diff_provenance(
            data,
            diff_result,
            diff_conditions,
            allowed_roots=self._allowed_repo_roots(),
        )

        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "total_changes": diff_result["summary"].get("total_changes"),
            "include_geometry": include_geometry,
        }

    def _handle_vcs_visual_diff(self, body: bytes) -> dict[str, Any]:
        data = self._apply_diff_board_token_fallback(self._decode_json_object(body))
        repo_root = _vcs_opt_str(data, "repo_root")
        validated_root: Path | None = (
            self._validate_repo_root(repo_root, context="Visual-diff")
            if repo_root is not None
            else None
        )
        base_ref = _vcs_opt_str(data, "base_ref")
        head_ref = _vcs_opt_str(data, "head_ref")
        base_path = _vcs_opt_str(data, "base_path")
        head_path = _vcs_opt_str(data, "head_path")
        out_path_raw = _vcs_opt_str(data, "out_path")
        out_p: Path | None = (
            _vcs_validate_output_path(
                out_path_raw,
                repo_root=validated_root,
                field_name="out_path",
                context="Visual-diff",
                allowed_suffixes=(".html", ".htm"),
                reject_symlink=True,
                allowed_roots=self._allowed_repo_roots(),
            )
            if out_path_raw is not None
            else None
        )

        vdiff_conditions: dict[str, Any] = {}
        diff_result, history_ledger = _vcs_compute_diff_bundle(
            data,
            solve_semaphore=self.server.solve_semaphore,
            conditions_out=vdiff_conditions,
            intent_override=(
                intent_from_dict(data["intent"])[0]
                if isinstance(data.get("intent"), Mapping)
                else None
            ),
            board_cache=self.server.board_cache,
            allowed_roots=self._allowed_repo_roots(),
        )

        base_label = (
            _vcs_opt_str(data, "base_label")
            or base_ref
            or (Path(base_path).name if base_path else "Base")
        )
        head_label = (
            _vcs_opt_str(data, "head_label")
            or head_ref
            or (Path(head_path).name if head_path else "Head")
        )
        title = (
            _vcs_opt_str(data, "title")
            or f"EprjPhys Visual PCB Diff ({base_label} -> {head_label})"
        )

        review_state: dict[str, Any] | None = None
        if validated_root is not None:
            base_sha = str(
                (diff_result.get("base_meta") or {}).get("canonical_sha256") or ""
            ).strip()
            head_sha = str(
                (diff_result.get("head_meta") or {}).get("canonical_sha256") or ""
            ).strip()
            if base_sha and head_sha:
                with contextlib.suppress(VcsError, OSError):
                    repo = HardwareRepo(validated_root)
                    if repo.is_initialized():
                        review_state = repo.get_review(base_sha, head_sha)

        html_text = render_visual_diff_html(
            diff_result,
            title=title,
            base_label=base_label,
            head_label=head_label,
            history_ledger=history_ledger,
            review_state=review_state,
        )
        html_bytes = len(html_text.encode("utf-8"))

        written_out_path: str | None = None
        if out_p is not None:
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(html_text, encoding="utf-8", newline="\n")
            written_out_path = str(out_p)

        response_format_raw = _vcs_opt_str(data, "response_format")
        if response_format_raw is not None:
            response_format = response_format_raw.lower()
            if response_format not in {"json", "html"}:
                raise BridgeValidationError(
                    "Visual-diff 'response_format' must be 'json' or 'html'."
                )
        else:
            response_format = None

        accept_header = (
            self.headers.get("Accept") if getattr(self, "headers", None) is not None else None
        )
        want_raw_html = (
            response_format == "html"
            if response_format is not None
            else _accepts_text_html(accept_header)
        )

        if want_raw_html:
            filename = (
                Path(written_out_path).name
                if written_out_path is not None
                else "eprjphys_visual_diff.html"
            )
            self._send_html(HTTPStatus.OK, html_text, filename=filename)
            return {
                "ok": True,
                "html_bytes": html_bytes,
                "wrote_file": written_out_path is not None,
                "response_format": "html",
            }

        return_html = bool(data["return_html"]) if data.get("return_html") is not None else out_path_raw is None

        payload: dict[str, Any] = {
            "ok": True,
            "summary": diff_result["summary"],
            "out_path": written_out_path,
            "html_bytes": html_bytes,
            "provenance": _vcs_diff_provenance(
                data,
                diff_result,
                vdiff_conditions,
                allowed_roots=self._allowed_repo_roots(),
            ),
        }
        if return_html:
            payload["html"] = html_text

        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "html_bytes": html_bytes,
            "wrote_file": written_out_path is not None,
        }

    def _handle_vcs_reviews(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        action = (_vcs_opt_str(data, "action", "get") or "get").lower()
        repo = HardwareRepo(validated_root)

        base_sha = _vcs_opt_str(data, "base_canonical_sha256")
        head_sha = _vcs_opt_str(data, "head_canonical_sha256")

        def _require_hashes() -> tuple[str, str]:
            if not base_sha or not head_sha:
                raise BridgeValidationError(
                    "Both 'base_canonical_sha256' and 'head_canonical_sha256' are required."
                )
            return base_sha, head_sha

        payload: dict[str, Any] = {"ok": True, "action": action}
        if action == "get":
            b_sha, h_sha = _require_hashes()
            payload["review"] = repo.get_review(b_sha, h_sha)
        elif action == "upsert_pin":
            b_sha, h_sha = _require_hashes()
            if data.get("x_mm") is None or data.get("y_mm") is None:
                raise BridgeValidationError("'x_mm' and 'y_mm' are required for 'upsert_pin'.")
            pin_body = _vcs_require_str(data, "body")
            author = _vcs_opt_str(data, "author", "reviewer") or "reviewer"
            pin, review = repo.upsert_review_pin(
                b_sha,
                h_sha,
                x_mm=data["x_mm"],
                y_mm=data["y_mm"],
                body=pin_body,
                author=author,
                pin_id=_vcs_opt_str(data, "pin_id"),
                ecn_id=_vcs_opt_str(data, "ecn_id"),
                refdes=_vcs_opt_str(data, "refdes"),
                layer=_vcs_opt_str(data, "layer"),
                status=_vcs_opt_str(data, "status", "open") or "open",
            )
            payload["pin"] = pin
            payload["review"] = review
        elif action == "reply_pin":
            b_sha, h_sha = _require_hashes()
            pin_id = _vcs_require_str(data, "pin_id")
            reply_body = _vcs_require_str(data, "body")
            author = _vcs_opt_str(data, "author", "reviewer") or "reviewer"
            reply, review = repo.reply_review_pin(
                b_sha,
                h_sha,
                pin_id,
                body=reply_body,
                author=author,
                reply_id=_vcs_opt_str(data, "reply_id"),
            )
            payload["reply"] = reply
            payload["review"] = review
        elif action == "set_pin_status":
            b_sha, h_sha = _require_hashes()
            pin_id = _vcs_require_str(data, "pin_id")
            status = _vcs_require_str(data, "status")
            pin, review = repo.set_review_pin_status(
                b_sha,
                h_sha,
                pin_id,
                status=status,
            )
            payload["pin"] = pin
            payload["review"] = review
        elif action == "delete_pin":
            b_sha, h_sha = _require_hashes()
            pin_id = _vcs_require_str(data, "pin_id")
            deleted_pin, review = repo.delete_review_pin(b_sha, h_sha, pin_id)
            payload["deleted_pin"] = deleted_pin
            payload["review"] = review
        elif action == "set_ecn_status":
            b_sha, h_sha = _require_hashes()
            ecn_id = _vcs_require_str(data, "ecn_id")
            status = _vcs_require_str(data, "status")
            author = _vcs_opt_str(data, "author", "reviewer") or "reviewer"
            note = _vcs_opt_str(data, "note", "") or ""
            ecn_status, review = repo.set_ecn_review_status(
                b_sha,
                h_sha,
                ecn_id,
                status=status,
                author=author,
                note=note,
            )
            payload["ecn_status"] = ecn_status
            payload["review"] = review
        elif action == "update_checklist":
            b_sha, h_sha = _require_hashes()
            items = data.get("items")
            if not isinstance(items, list):
                raise BridgeValidationError("'items' must be a list for 'update_checklist'.")
            author = _vcs_opt_str(data, "author", "reviewer") or "reviewer"
            payload["review"] = repo.update_review_checklist(
                b_sha,
                h_sha,
                items,
                author=author,
            )
        elif action == "delete_checklist_item":
            b_sha, h_sha = _require_hashes()
            item_id = _vcs_require_str(data, "item_id")
            deleted_item, review = repo.delete_review_checklist_item(b_sha, h_sha, item_id)
            payload["deleted_item"] = deleted_item
            payload["review"] = review
        elif action == "record_signoff":
            b_sha, h_sha = _require_hashes()
            decision = _vcs_require_str(data, "decision")
            author = _vcs_require_str(data, "author")
            note = _vcs_opt_str(data, "note", "") or ""
            signoff, review = repo.record_review_signoff(
                b_sha,
                h_sha,
                decision=decision,
                author=author,
                note=note,
                signoff_id=_vcs_opt_str(data, "signoff_id"),
            )
            payload["signoff"] = signoff
            payload["review"] = review
        elif action == "export_bundle":
            b_sha, h_sha = _require_hashes()
            base_label = _vcs_opt_str(data, "base_label", "") or ""
            head_label = _vcs_opt_str(data, "head_label", "") or ""
            payload["bundle"] = repo.export_review_bundle(
                b_sha,
                h_sha,
                base_label=base_label,
                head_label=head_label,
            )
        elif action == "import_bundle":
            bundle = data.get("bundle")
            if not isinstance(bundle, Mapping):
                raise BridgeValidationError("'bundle' must be a JSON object for 'import_bundle'.")
            review, stats = repo.import_review_bundle(
                bundle,
                base_canonical_sha256=base_sha,
                head_canonical_sha256=head_sha,
            )
            payload["review"] = review
            payload["merge_stats"] = stats
        else:
            raise BridgeValidationError(
                f"Invalid review action '{action}'; expected one of 'get', 'upsert_pin', "
                "'reply_pin', 'set_pin_status', 'delete_pin', 'set_ecn_status', "
                "'update_checklist', 'delete_checklist_item', 'record_signoff', "
                "'export_bundle', or 'import_bundle'."
            )

        self._send_json(HTTPStatus.OK, payload)
        review_obj = payload.get("review") or {}
        return {
            "ok": True,
            "action": action,
            "pin_count": len(review_obj.get("pins") or []),
            "signoff_count": len(review_obj.get("signoffs") or []),
        }

    def _handle_vcs_ledger(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        repo_root = _vcs_require_str(data, "repo_root")
        validated_root = self._validate_repo_root(repo_root)
        action = (_vcs_opt_str(data, "action", "ledger") or "ledger").lower()
        repo = HardwareRepo(validated_root)

        if action == "ledger":
            branch = _vcs_opt_str(data, "branch")
            commit_id = _vcs_opt_str(data, "commit_id")
            limit = (
                _parse_bounded_int(data["limit"], "limit", min_val=1, max_val=1000)
                if data.get("limit") is not None
                else 100
            )
            ledger = repo.read_ledger(branch=branch, commit_id=commit_id, limit=limit)
            payload: dict[str, Any] = {"ok": True, "ledger": ledger}
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "action": action, "count": len(ledger)}

        if action == "experiments":
            experiments = repo.list_experiments()
            payload = {"ok": True, "experiments": experiments}
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "action": action, "count": len(experiments)}

        if action == "record_experiment":
            name = _vcs_require_str(data, "name")
            base_ref = _vcs_opt_str(data, "base_ref", "HEAD") or "HEAD"
            params = _vcs_opt_dict(data, "params") or {}
            metrics = _vcs_opt_dict(data, "metrics") or {}
            notes = _vcs_opt_str(data, "notes", "") or ""
            experiment = repo.record_experiment(
                name,
                base_ref,
                params,
                metrics,
                notes=notes,
            )
            experiments = repo.list_experiments()
            payload = {
                "ok": True,
                "experiment": experiment,
                "experiments": experiments,
            }
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "action": action, "exp_id": experiment.get("exp_id")}

        raise BridgeValidationError(
            f"Invalid ledger action '{action}'; expected 'ledger', 'experiments', or "
            "'record_experiment'."
        )

    def _handle_ci_run(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        fb_root, fb_board = self._resolve_board_token_fallback(data)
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
        pcb_index = parse_pcb_index(data)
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
                    load_manifest(manifest_p) if manifest_p is not None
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
                                {**copy.deepcopy(dict(raw_rep)), "status": "cancelled", "cancelled": True}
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
                        f"base_job_id matching the current board, pcb_index, target, and conditions{detail}.",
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
        if (
            resolved.suffix.lower() not in {".yaml", ".yml"}
            or (raw_path is not None and raw_path.suffix.lower() not in {".yaml", ".yml"})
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
        fb_root, fb_board = self._resolve_board_token_fallback(data)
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
                resolved = (base_root / raw_p).resolve() if not raw_p.is_absolute() else raw_p.resolve()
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

        mode = str(
            data.get("mode") or ("yaml" if data.get("yaml_text") is not None else "structured")
        ).strip().lower()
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


_VcsHandlersMixin = VcsController
