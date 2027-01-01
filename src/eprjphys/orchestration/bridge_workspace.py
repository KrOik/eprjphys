"""Managed local project workspaces, canonical digests, and Git revision cache."""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import uuid
import weakref
import zipfile
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from eprjphys.adapters.topology import complete_rail_roles
from eprjphys.core.atomic_io import (
    atomic_write_bytes as _atomic_write_bytes,
)
from eprjphys.core.atomic_io import (
    atomic_write_json as _atomic_write_json,
)
from eprjphys.core.build_info import detect_git_revision
from eprjphys.core.intent import PowerIntent
from eprjphys.core.vault_crypto import (
    VaultDecryptionError,
    current_vault_key,
    open_bytes,
    seal_bytes,
    vault_key_fingerprint,
)
from eprjphys.core.zip_guard import (
    ZipBombError,
    ZipByteBudget,
    check_zip_member_metadata,
    iter_guarded_zip_chunks,
    read_guarded_zip_member,
)
from eprjphys.demo import DEMO_BOARD_FILENAME
from eprjphys.patching.models import PatchKind
from eprjphys.pipeline import safe_load_power_intent as _safe_load_power_intent
from eprjphys.vcs.archive import read_board_bytes
from eprjphys.vcs.lifecycle import (
    acknowledge_restore,
    capture_source,
    guard_upload,
    read_fence,
    same_pcb_source,
    stable_pcb_headers,
    verified_reexport,
    workspace_lock,
    workspace_lock_for,
)
from eprjphys.vcs.store import HardwareRepo, VcsError

from .bridge_cache import CachedBoardEntry
from .bridge_common import WORKSPACES_DIR_ENV, _KeyLock, _sanitize_upload_filename


def _default_owner_identity() -> str:
    """Derive a clean default collaborator handle from the local OS user."""
    raw_user = ""
    with contextlib.suppress(Exception):
        raw_user = (getpass.getuser() or "").strip()
    safe = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in raw_user).strip("._-")
    return f"human:{safe or 'engineer'}"


def _managed_workspaces_root() -> Path:
    env_override = (os.environ.get(WORKSPACES_DIR_ENV) or "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()
    return (Path.home() / ".eprjphys" / "workspaces").resolve()


def _write_managed_file(target: Path, data: bytes) -> None:
    _atomic_write_bytes(target, seal_bytes(
        current_vault_key(), data, aad=target.name.encode(), context=b"managed-board"
    ))


def _export_demo_board_copy(raw_bytes: bytes) -> str | None:
    """Copy the built-in demo board next to the managed workspaces for EDA import."""
    target = _managed_workspaces_root().parent / "demo" / DEMO_BOARD_FILENAME
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not (target.is_file() and target.read_bytes() == raw_bytes):
            tmp_file = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                tmp_file.write_bytes(raw_bytes)
                os.replace(tmp_file, target)
            finally:
                with contextlib.suppress(OSError):
                    if tmp_file.exists():
                        tmp_file.unlink()
    except OSError:
        return None
    return str(target)


_MANAGED_WORKSPACE_LOCK = workspace_lock


_WORKSPACE_NAME = re.compile(r"[\w-]+-[0-9a-f]{10}-[0-9a-f]{12}")


def _managed_dirs():
    root = _managed_workspaces_root()
    if not root.is_dir():
        return
    for path in root.glob("*"):
        if not _WORKSPACE_NAME.fullmatch(path.name) or not path.is_dir() or path.is_symlink():
            continue
        try:
            if path.resolve() != path:
                continue
            cfg = json.loads((path / ".eprjphys/config.json").read_text(encoding="utf8"))
            owner = cfg.get("key_fingerprint")
            if (
                cfg.get("encryption") == "epv1"
                and isinstance(owner, str)
                and path.name.endswith("-" + owner[:12])
            ):
                yield path, owner
        except (OSError, ValueError, AttributeError):
            continue


def _has_managed_history(path: Path) -> bool:
    """Only an empty, disposable workspace can be reclaimed as cache."""
    vcs = path / ".eprjphys"
    try:
        return (
            any((vcs / name).exists() for name in (
                "editor-restore.json", "transactions", "editor-sources", _DEFERRED_BASELINE_MARKER
            ))
            or any((vcs / "commits").iterdir())
            or any((vcs / "objects" / "sha256").iterdir())
            or any((vcs / "refs" / kind).is_dir() and any((vcs / "refs" / kind).iterdir())
                   for kind in ("heads", "tags"))
            or (vcs / "ledger.jsonl").stat().st_size > 0
            or any(item != vcs for item in path.iterdir())
        )
    except OSError:
        return True


def _remove_managed_workspace(path: Path) -> None:
    # A short-lived Git probe can hold the directory open on Windows.
    for delay in (0.03, 0.1, 0.3, 0.8):
        try:
            shutil.rmtree(path)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in {5, 32, 145}:
                raise
            time.sleep(delay)
    shutil.rmtree(path)


def _prune_expired_managed_workspaces(ttl_seconds: float, active: set[str] | None = None) -> int:
    removed = 0
    for path, _ in _managed_dirs():
        with workspace_lock_for(path), contextlib.suppress(OSError):
            if (
                path.is_dir()
                and str(path) not in (active or ())
                and time.time() - path.stat().st_mtime >= ttl_seconds
                and not _has_managed_history(path)
            ):
                _remove_managed_workspace(path)
                removed += 1
    return removed


def _workspace_seed(
    safe_name: str,
    project_uuid: str | None,
    document_uuid: str | None,
    project_name: str | None,
) -> str:
    if document_uuid:
        return json.dumps([project_uuid, document_uuid])
    if project_uuid:
        return project_uuid
    return json.dumps([project_name, safe_name])


def _managed_project_key(seed: str, display_name: str, document_uuid: str | None) -> str:
    key_hash = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:10]
    slug = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "-_")) else "-"
        for ch in display_name.lower()
    )
    slug = "-".join(part for part in slug.split("-") if part)[:32] or "project"
    prefix = "project" if document_uuid else slug
    return f"{prefix}-{key_hash}-{vault_key_fingerprint()[:12]}"


_DEFERRED_BASELINE_MARKER: str = "deferred_baseline.json"


def _sync_managed_workspace(
    raw_bytes: bytes,
    safe_name: str,
    *,
    parsed_board=None,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
    project_name: str | None = None,
    intent_text: str | None = None,
    defer_baseline_commit: bool = False,
    restore_transaction_id: str | None = None,
    accepted_copper: str | None = None,
    editor_text: str | None = None,
) -> dict[str, Any]:
    """Materialize an uploaded EDA board into a deterministic local project workspace.

    ``intent_text`` seeds ``power-intent.yaml`` when the workspace has none yet (used by the
    built-in demo board); an existing sidecar is never overwritten so user edits survive.
    """
    seed = _workspace_seed(safe_name, project_uuid, document_uuid, project_name)
    display_name = (project_name or "").strip() or Path(safe_name).stem or "project"
    project_key = _managed_project_key(seed, display_name, document_uuid)
    ws_dir = _managed_workspaces_root() / project_key
    with workspace_lock_for(ws_dir):
        history = []
        try:
            ws_dir.mkdir(parents=True, exist_ok=True)
            if ws_dir.resolve() != ws_dir:
                raise ValueError("Invalid workspace directory")
            repo = HardwareRepo(ws_dir, vault_key=current_vault_key())
            if repo.vcs_dir.is_symlink() or repo.vcs_dir.resolve() != repo.vcs_dir:
                raise ValueError("Invalid managed history directory")
            if repo.vcs_dir.exists() and not repo.is_initialized() and _has_managed_history(ws_dir):
                raise ValueError("Managed history is incomplete. Preserve it before recovery.")
            repo.init(encrypted=True)
            marker_file = repo.vcs_dir / _DEFERRED_BASELINE_MARKER
            history = repo.log(limit=1)
            deferred = {}
            if not history and marker_file.is_file():
                deferred = json.loads(marker_file.read_bytes())
                if not isinstance(deferred, dict):
                    raise ValueError("Invalid deferred baseline")
            tracked = history[0]["board_relpath"] if history else deferred.get("board_filename")
            if document_uuid and tracked:
                # A document can be renamed in EDA. Its original relative path is also EPV1 AAD.
                if (_sanitize_upload_filename(tracked) != tracked
                        or Path(tracked).suffix.lower() != Path(safe_name).suffix.lower()):
                    raise ValueError("Managed document format changed")
                safe_name = tracked
            board_file = ws_dir / safe_name
            if board_file.is_symlink():
                raise ValueError("Invalid managed board path")
            clean_txid = (
                restore_transaction_id.strip()
                if isinstance(restore_transaction_id, str) and restore_transaction_id.strip()
                else None
            )
            restored = guard_upload(
                repo,
                board_file,
                raw_bytes,
                _canonical_upload_digest,
                transaction_id=clean_txid,
                accepted_copper=accepted_copper,
                document_uuid=document_uuid,
                source=editor_text,
            )
            existing = None
            if board_file.is_file():
                existing = open_bytes(
                    current_vault_key(), board_file.read_bytes(), aad=board_file.name.encode(),
                    context=b"managed-board",
                )
            if deferred:
                first_blob = deferred.get("editor_source_blob")
                changed_source = (
                    first_blob and editor_text
                    and first_blob != hashlib.sha256(editor_text.encode()).hexdigest()
                )
                if existing != raw_bytes or changed_source:
                    # Preserve the first export before accepting a replacement.
                    _ensure_managed_baseline(ws_dir, board_path=board_file)
                    history = repo.log(limit=1)
                    if not history:
                        raise ValueError("Cannot preserve deferred baseline")
            # getDocumentFile repacks the ZIP on each read. Keep a clean HEAD's
            # authenticated bytes when only timestamps/preview and session fields
            # changed, so a read cannot manufacture a dirty workspace or backup.
            keep_existing = restored
            if (not restored and document_uuid and history and existing and existing != raw_bytes
                    and hashlib.sha256(existing).hexdigest() == history[0]["source_sha256"]):
                exported = _canonical_upload_digest(raw_bytes, vcs_document_uuid=document_uuid)
                if (verified_reexport(repo, history[0], exported)
                        or exported == _canonical_upload_digest(
                            existing, vcs_document_uuid=document_uuid
                        )):
                    prior = repo.editor_blob(history[0]["source_sha256"], working=True)
                    keep_existing = not prior or not editor_text or same_pcb_source(
                        repo.get_blob(prior).decode(), editor_text
                    )
            stored_bytes = existing if keep_existing else raw_bytes
            if existing != stored_bytes:
                _write_managed_file(board_file, stored_bytes)
            source_blob = None
            if editor_text:
                source_blob = capture_source(
                    repo, board_file, editor_text,
                    canonical_digest=_canonical_upload_digest(raw_bytes),
                )
            os.utime(ws_dir, None)

            intent_file = ws_dir / "power-intent.yaml"
            if intent_text is not None and not intent_file.is_file():
                _write_managed_file(intent_file, intent_text.encode())
            intent_path = str(intent_file) if intent_file.is_file() else None
            if not history:
                if defer_baseline_commit:
                    _atomic_write_json(marker_file, {
                        "board_filename": safe_name,
                        "editor_source_blob": source_blob or deferred.get("editor_source_blob"),
                    })
                else:
                    with contextlib.suppress(OSError):
                        marker_file.unlink(missing_ok=True)
                    owner = _default_owner_identity()
                    repo.commit(
                        board_file,
                        f"自动基线：首次读取 {Path(safe_name).stem}",
                        author=owner,
                        board=parsed_board,
                    )
            else:
                with contextlib.suppress(OSError):
                    marker_file.unlink(missing_ok=True)
            if restored:
                acknowledge_restore(
                    repo,
                    editor_blob=source_blob if accepted_copper else None,
                    export_digest=_canonical_upload_digest(
                        raw_bytes, vcs_document_uuid=document_uuid
                    ).hex(),
                )
            ws_out: dict[str, Any] = {
                "repo_root": str(ws_dir),
                "board_path": str(board_file),
                "project_key": project_key,
                "project_name": display_name,
                "intent_path": intent_path,
                "vcs_initialized": True,
                "managed": True,
                "source_sha256": hashlib.sha256(stored_bytes).hexdigest(),
                "editor_source_saved": bool(source_blob),
            }
            if restored:
                ws_out["fence_cleared"] = True
            return ws_out
        except (OSError, VcsError, ValueError, KeyError) as exc:
            recovery = {}
            if isinstance(exc, VaultDecryptionError) and history:
                # A damaged working copy must not hide independently authenticated commits.
                recovery["history_workspace"] = {
                    "repo_root": str(ws_dir), "board_path": str(board_file),
                    "project_key": project_key, "project_name": display_name,
                    "managed": True, "history_only": True,
                }
            return {
                **recovery,
                "workspace_error": (
                    "历史版本已恢复，编辑器仍是其他版本。请重新同步目标版本。"
                    if "EDITOR_SYNC_PENDING" in str(exc)
                    else "托管文件认证失败，已保留原文件。请核对本机密钥或从历史版本另存副本。"
                    if isinstance(exc, VaultDecryptionError)
                    else "自动准备版本库失败，请检查托管目录的写入权限。"
                ),
                "workspace_error_detail": str(exc),
                **({"pending_workspace": {
                    "repo_root": str(ws_dir), "board_path": str(board_file),
                    "project_key": project_key, "project_name": display_name, "managed": True,
                }} if "EDITOR_SYNC_PENDING" in str(exc)
                    and (read_fence(repo) or {}).get("board") == safe_name else {}),
            }


def _ensure_managed_baseline(
    repo_root: str | Path | None,
    *,
    board_path: str | Path | None = None,
) -> None:
    """Lazily materialize a deferred initial baseline commit when VCS/CI accesses the repo."""
    if not repo_root:
        return
    try:
        ws_dir = Path(repo_root).resolve()
        marker_file = ws_dir / ".eprjphys" / _DEFERRED_BASELINE_MARKER
        if not marker_file.is_file():
            return
    except (OSError, ValueError):
        return
    with workspace_lock_for(ws_dir):
        if not marker_file.is_file():
            return
        board_filename: str | None = None
        with contextlib.suppress(OSError, ValueError, TypeError):
            meta = json.loads(marker_file.read_text(encoding="utf-8"))
            if isinstance(meta, Mapping) and isinstance(meta.get("board_filename"), str):
                board_filename = meta["board_filename"]
        with contextlib.suppress(OSError, VcsError, ValueError, KeyError):
            repo = HardwareRepo(ws_dir, vault_key=current_vault_key())
            if not repo.is_initialized():
                return
            if repo.log(limit=1):
                with contextlib.suppress(OSError):
                    marker_file.unlink(missing_ok=True)
                return
            if board_filename and _sanitize_upload_filename(board_filename) != board_filename:
                return
            candidate = (ws_dir / board_filename) if board_filename else None
            if candidate is None or not candidate.is_file():
                candidate = Path(board_path) if board_path else None
            if (not candidate or candidate.is_symlink() or not candidate.is_file()
                    or candidate.resolve().parent != ws_dir):
                return
            owner = _default_owner_identity()
            repo.commit(
                candidate,
                f"自动基线：首次读取 {Path(candidate.name).stem}",
                author=owner,
            )
            with contextlib.suppress(OSError):
                marker_file.unlink(missing_ok=True)


def _snapshot_managed_repair(
    entry: CachedBoardEntry,
    before_entry: CachedBoardEntry,
    applied_patches: list[Mapping[str, Any]],
    comparison: Mapping[str, Any],
    provenance: Mapping[str, Any],
    *,
    owner: str | None = None,
    lock_token: str | None = None,
) -> dict[str, Any] | None:
    if not entry.managed_workspace_root or not entry.managed_board_path:
        return None
    board_file = Path(entry.managed_board_path)
    repo = HardwareRepo(entry.managed_workspace_root)
    via_count = sum(
        p.get("kind")
        in {PatchKind.ADD_CURRENT_VIA, PatchKind.ADD_STITCHING_VIA, PatchKind.ADD_THERMAL_VIA}
        for p in applied_patches
    )
    message = f"一键修复：+{via_count} 过孔" if via_count else "一键修复：加宽走线"
    with workspace_lock_for(repo.root_dir):
        if read_board_bytes(board_file) != entry.raw_bytes:
            raise ValueError("托管板文件已更新，请重新读取 PCB。")
        history = repo.log(limit=2)
        if not history:
            marker_file = (
                Path(entry.managed_workspace_root) / ".eprjphys" / _DEFERRED_BASELINE_MARKER
            )
            with contextlib.suppress(OSError):
                marker_file.unlink(missing_ok=True)
            base_owner = _default_owner_identity()
            before_raw = before_entry.raw_bytes if before_entry._sealed_raw else None
            if before_raw and entry.raw_bytes and before_raw != entry.raw_bytes:
                _write_managed_file(board_file, before_raw)
                repo.commit(
                    board_file,
                    f"自动基线：首次读取 {Path(before_entry.filename).stem}",
                    author=base_owner,
                )
                _write_managed_file(board_file, entry.raw_bytes)
            else:
                repo.commit(
                    board_file,
                    f"自动基线：首次读取 {Path(entry.filename).stem}",
                    author=base_owner,
                )
            history = repo.log(limit=2)
        head = history[0]
        before_sha = hashlib.sha256(before_entry.raw_bytes or b"").hexdigest()
        board_status = repo.status(board_file)
        if board_status["state"] == "clean":
            if head.get("metadata", {}).get("repair_before_sha256") != before_sha:
                return None
            repair = head
            baseline = history[1] if len(history) > 1 else None
        else:
            baseline = head
            active_locks = board_status.get("active_locks") or []
            commit_owner = (owner or "").strip() or None
            commit_token = (lock_token or "").strip() or None
            if commit_owner is None and active_locks:
                commit_owner = str(active_locks[0].get("owner") or "").strip() or None
                if commit_token is None:
                    commit_token = str(active_locks[0].get("lock_id") or "").strip() or None
            commit_author = commit_owner or _default_owner_identity()
            repair = repo.commit(
                board_file,
                message,
                author=commit_author,
                owner=commit_owner,
                lock_token=commit_token,
                metadata={"repair_before_sha256": before_sha},
            )
        revisions = [(repair, comparison["after"])]
        if baseline and baseline.get("source_sha256") == before_sha:
            revisions.insert(0, (baseline, comparison["before"]))
        _record_repair_trends(repo, revisions, provenance)
        return repair


def _record_repair_trends(
    repo: HardwareRepo,
    revisions: list[tuple[dict[str, Any], Mapping[str, Any]]],
    provenance: Mapping[str, Any],
) -> None:
    cond_hash = provenance.get("conditions_hash")
    keys = {
        "max_drop_mv": "worst_ir_drop_mv",
        "peak_temp_rise_c": "worst_temp_rise_c",
        "peak_temp_c": "worst_peak_temp_c",
        "peak_j_a_per_mm2": "peak_j_a_per_mm2",
        "overloaded_vias_count": "overloaded_vias_count",
        "split_crossings_count": "split_crossings_count",
    }
    for revision, summary in revisions:
        commit_id = revision["commit_id"]
        if any(
            row.get("conditions_hash") == cond_hash and row.get("target") == "物理预检"
            for row in repo.read_ledger(commit_id=commit_id)
        ):
            continue
        repo.append_ledger(
            {
                "commit_id": commit_id,
                "branch": revision.get("branch"),
                "target": "物理预检",
                "scope": "net",
                "net": provenance.get("net"),
                "conditions_hash": cond_hash,
                "metrics": {
                    key: summary[src] for src, key in keys.items() if summary.get(src) is not None
                },
            }
        )


def _scope_intent_review(
    previous: PowerIntent,
    updated: PowerIntent,
    net: str | None,
    device: str | None,
) -> None:
    # Bulk saves from older clients stamp every row confirmed. Only a named
    # target can acquire that state. Keep other approvals for identical inputs.
    def unchanged(old: Any, new: Any) -> bool:
        if old is None or not old.confirmed:
            return False
        a, b = asdict(old), asdict(new)
        for key in ("note", "confirmed", "budget_explicit"):
            a.pop(key, None)
            b.pop(key, None)
        return a == b

    for rail in updated.rails:
        old = previous.get_rail(rail.net)
        if rail.net != net:
            rail.confirmed = rail.confirmed and unchanged(old, rail)
        if old and old.nominal_voltage_v != rail.nominal_voltage_v:
            rail.voltage_inferred = False
        if old and (
            set(rail.source_refs) != set(old.source_refs)
            or set(rail.load_refs) != set(old.load_refs)
        ):
            rail.role_source = "intent"
            assigned = set(rail.source_refs + rail.load_refs)
            rail.optional_load_refs = [r for r in rail.optional_load_refs if r not in assigned]
    old_devices = {d.refdes: d for d in previous.devices}
    for item in updated.devices:
        if item.refdes != device:
            item.confirmed = item.confirmed and unchanged(old_devices.get(item.refdes), item)


def _load_intent_into_entry(entry: CachedBoardEntry, intent_path: Path) -> None:
    intent_obj, extra_fields = _safe_load_power_intent(intent_path)
    entry.intent_source = "intent_file"
    entry.intent = (
        complete_rail_roles(intent_obj, entry.draft_intent) if entry.draft_intent else intent_obj
    )
    entry.extra_rail_fields = extra_fields
    entry.intent_path = str(intent_path)


_GIT_REV_CACHE_LOCK = threading.Lock()


_GIT_REV_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}


_GIT_REV_LOCKS: weakref.WeakValueDictionary[str, _KeyLock] = weakref.WeakValueDictionary()


def _git_ancestor(path: str | Path) -> Path | None:
    try:
        p = Path(path).resolve()
        cur = p if p.is_dir() else p.parent
        root = next((d for d in (cur, *cur.parents) if (d / ".git").exists()), None)
    except (OSError, ValueError):
        return None
    return root


def _has_git_ancestor(path: str | Path) -> bool:
    return _git_ancestor(path) is not None


def _fast_detect_git_revision(path: str | Path | None) -> dict[str, Any] | None:
    """One revision probe per working tree, including nested repositories and worktrees."""
    root = _git_ancestor(path) if path else None
    if root is None:
        return None
    key = os.path.normcase(str(root))
    with _GIT_REV_CACHE_LOCK:
        probe = _GIT_REV_LOCKS.setdefault(key, _KeyLock())
    with probe:
        with _GIT_REV_CACHE_LOCK:
            hit = _GIT_REV_CACHE.get(key)
            if hit is not None and time.monotonic() - hit[0] < 60.0:
                return dict(hit[1]) if hit[1] is not None else None
        rev = detect_git_revision(root)
        with _GIT_REV_CACHE_LOCK:
            if len(_GIT_REV_CACHE) > 32:
                _GIT_REV_CACHE.clear()
            snapshot = dict(rev) if isinstance(rev, Mapping) else None
            _GIT_REV_CACHE[key] = (time.monotonic(), snapshot)
        return rev


_VOLATILE_PROJECT_JSON_KEYS: frozenset[str] = frozenset(
    {
        "updateTime",
        "modifyTime",
        "update_time",
        "modify_time",
        "lastModified",
        "exportTime",
        "timestamp",
    }
)


def _strip_volatile_project_json(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _strip_volatile_project_json(v)
            for k, v in obj.items()
            if k not in _VOLATILE_PROJECT_JSON_KEYS
        }
    if isinstance(obj, list):
        return [_strip_volatile_project_json(item) for item in obj]
    return obj


def _canonical_upload_digest(raw_bytes: bytes, *, vcs_document_uuid: str | None = None) -> bytes:
    """Return a deterministic SHA-256 digest of uploaded board bytes.

    For ZIP-based archives (``.epro2``, ``.epcb2``, ``.epru``), hashes the sorted
    ``(member_name, member_bytes)`` pairs — skipping preview thumbnails and
    volatile timestamps inside ``project.json`` — so re-exporting an unchanged
    board with new ZIP/save timestamps still produces the exact same
    ``board_token`` and hits ``BoardCache`` + ``AnalysisCache``.
    Only managed VCS comparisons omit the active PCB's generated preview and
    session fields. Cache keys and restore verification keep the original data.
    """
    pcb_id = (vcs_document_uuid or "").strip().lower()
    if raw_bytes[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                h = hashlib.sha256(b"zip-v1\0")
                budget = ZipByteBudget()
                for info in sorted(zf.infolist(), key=lambda item: item.filename):
                    if info.is_dir():
                        continue
                    norm_name = info.filename.replace("\\", "/").lstrip("/")
                    norm_lower = norm_name.lower()
                    if norm_lower.startswith("thumbnail/"):
                        continue
                    if pcb_id and norm_lower == f"image/{pcb_id}.webp":
                        continue
                    name_bytes = info.filename.encode("utf-8", errors="replace")
                    needs_pcb_norm = bool(pcb_id and norm_lower.endswith((".epru", ".epcb2")))
                    needs_project_norm = norm_lower == "project.json" or norm_lower.endswith(
                        "/project.json"
                    )
                    if needs_pcb_norm or needs_project_norm:
                        data = read_guarded_zip_member(zf, info, budget)
                        if needs_pcb_norm:
                            data = stable_pcb_headers(data, pcb_id)
                        if needs_project_norm:
                            with contextlib.suppress(UnicodeDecodeError, json.JSONDecodeError):
                                parsed = json.loads(data.decode("utf-8"))
                                if isinstance(parsed, dict):
                                    data = json.dumps(
                                        _strip_volatile_project_json(parsed),
                                        sort_keys=True,
                                        separators=(",", ":"),
                                        ensure_ascii=False,
                                    ).encode("utf-8")
                        h.update(len(name_bytes).to_bytes(4, "big"))
                        h.update(name_bytes)
                        h.update(len(data).to_bytes(8, "big"))
                        h.update(data)
                    else:
                        check_zip_member_metadata(info)
                        h.update(len(name_bytes).to_bytes(4, "big"))
                        h.update(name_bytes)
                        h.update(info.file_size.to_bytes(8, "big"))
                        actual_len = 0
                        for chunk in iter_guarded_zip_chunks(zf, info, budget):
                            actual_len += len(chunk)
                            h.update(chunk)
                        if actual_len != info.file_size:
                            raise zipfile.BadZipFile(
                                f"Archive member {info.filename!r} size mismatch."
                            )
                return h.digest()
        except ZipBombError:
            raise
        except (zipfile.BadZipFile, OSError, RuntimeError, KeyError, ValueError):
            pass
    return hashlib.sha256(raw_bytes).digest()


def _matches_managed_upload(entry: CachedBoardEntry, data: bytes) -> bool:
    """Compare the authenticated file with the binding established by the last verified sync."""
    expected = getattr(entry, "managed_source_sha256", None)
    if expected:
        return hashlib.sha256(data).hexdigest() == expected
    raw = entry.raw_bytes
    return bool(raw and _canonical_upload_digest(raw) == _canonical_upload_digest(data))


canonical_upload_digest = _canonical_upload_digest
matches_managed_upload = _matches_managed_upload
