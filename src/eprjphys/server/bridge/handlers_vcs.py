"""Domain controller for hardware VCS, visual diff, reviews, and ledger endpoints."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import uuid
from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eprjphys.core.intent import PowerIntent
from eprjphys.core.payload import sanitize_error_text
from eprjphys.pipeline import intent_from_dict
from eprjphys.server.build_info import detect_git_revision
from eprjphys.server.ota import is_loopback_host
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.vcs.archive import read_board_bytes
from eprjphys.vcs.lifecycle import (
    fence_path,
    read_fence,
    rebuilt_copper_summary,
    workspace_lock_for,
)
from eprjphys.vcs.store import (
    HardwareRepo,
    RefNotFoundError,
    VcsError,
)
from eprjphys.vcs.store import (
    atomic_write_json as _atomic_write_json,
)
from eprjphys.vcs.visual_diff import render_visual_diff_html

from .common import (
    BridgeValidationError,
    _parse_bounded_int,
    _vcs_opt_dict,
    _vcs_opt_str,
    _vcs_opt_str_list,
    _vcs_require_str,
    _vcs_resolve_path,
)
from .context import DomainController
from .errors import send_vcs_error
from .vcs_helpers import (
    _SUPPORTED_CHECKOUT_PCB_SUFFIXES,
    _accepts_text_html,
    _build_manifest_summary,
    _dispatch_vcs_review_action,
    _populate_managed_revision_response,
    _vcs_compute_diff_bundle,
    _vcs_diff_provenance,
    _vcs_validate_output_path,
    _vcs_validate_repo_root,
)
from .workspace import (
    _ensure_managed_baseline,
    _managed_project_key,
    _managed_workspaces_root,
    _matches_managed_upload,
    _sync_managed_workspace,
    _workspace_seed,
)

if TYPE_CHECKING:
    from .server import BridgeServer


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
    """Domain controller for hardware VCS, visual diff, reviews, and ledger endpoints."""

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
    def _send_vcs_error(
        self,
        status: int,
        *,
        code: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        send_vcs_error(self.ctx.handler, status, code=code, message=message, details=details)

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

    def _prepare_vcs_request_baseline(self, body: bytes) -> None:
        """Pre-resolve managed workspace baseline or board_token fallback before VCS/CI handling."""
        with contextlib.suppress(Exception):
            peek = self._decode_json_object(body, allow_empty=True)
            peek_root = _vcs_opt_str(peek, "repo_root")
            peek_board = _vcs_opt_str(peek, "board_path")
            if peek_root:
                validated_peek = self._validate_repo_root(peek_root)
                _ensure_managed_baseline(validated_peek, board_path=peek_board)
            else:
                self._resolve_board_token_fallback(peek)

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
        return _build_manifest_summary(
            repo_root,
            board_path=board_path,
            manifest_path=manifest_path,
        )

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
            _populate_managed_revision_response(
                repo=repo,
                board=board,
                name=name,
                target=target,
                status=status,
                pending=pending,
                data=data,
                board_cache=self.server.board_cache,
                force_editor_sync=force_editor_sync,
                response=response,
            )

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
        relpath = str(record.get("board_relpath") or "")
        suffix = ".tar.gz" if relpath.lower().endswith(".tar.gz") else Path(relpath).suffix.lower()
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
        payload = _dispatch_vcs_review_action(repo, action, data)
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


_VcsHandlersMixin = VcsController
