"""Path validation, manifest/intent discovery, and semantic/visual diff helpers."""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eprjphys.adapters import load_board
from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import sanitize_error_text
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.pipeline import compute_geometry_hash, run_board_diff, save_intent
from eprjphys.services.output_paths import reject_protected_metadata_dirs
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.vcs.archive import (
    compute_file_sha256,
    extract_board_snapshot,
    materialized_board_path,
)
from eprjphys.vcs.manifest import load_manifest
from eprjphys.vcs.semantic_diff import attach_physics_diff, compute_semantic_diff
from eprjphys.vcs.store import HardwareRepo

from .analysis import _build_provenance, _working_revision
from .common import (
    ALLOWED_REPO_ROOTS_ENV,
    MAX_DX_MM,
    MIN_DX_MM,
    BridgeValidationError,
    _parse_finite_float,
    _vcs_opt_str,
    _vcs_resolve_path,
)
from .workspace import _ensure_managed_baseline, _managed_workspaces_root

if TYPE_CHECKING:
    from .cache import BoardCache

_VCS_SNAPSHOT_CACHE_MAX: int = 32
_VCS_PARSED_BOARD_CACHE_MAX: int = 16
_VCS_CACHE_LOCK = threading.Lock()
_VCS_SNAPSHOT_CACHE: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
_VCS_PARSED_BOARD_CACHE: OrderedDict[tuple[str, str], tuple[str, BoardGeometry]] = OrderedDict()

_SUPPORTED_CHECKOUT_PCB_SUFFIXES: frozenset[str] = frozenset(
    {
        ".epcb",
        ".epcb2",
        ".epro",
        ".epro2",
        ".epru",
        ".kicad_pcb",
        ".json",
        ".eprj3",
    }
)


def _vcs_allowed_repo_roots(
    extra_roots: Sequence[Path | str] | None = None,
) -> tuple[Path, ...]:
    """Return resolved allowed workspace roots for HTTP bridge VCS/CI operations.

    Always includes ``_managed_workspaces_root()`` plus any explicitly configured
    ``EPRJPHYS_ALLOWED_REPO_ROOTS`` environment entries and server-configured roots.
    Never implicitly falls back to ``Path.cwd()`` or ``/``.
    """
    roots: list[Path] = [_managed_workspaces_root()]
    env_raw = os.environ.get(ALLOWED_REPO_ROOTS_ENV, "")
    if env_raw:
        for item in env_raw.split(os.pathsep):
            cleaned = item.strip()
            if not cleaned:
                continue
            resolved = Path(cleaned).expanduser().resolve()
            if resolved not in roots:
                roots.append(resolved)
    if extra_roots:
        items = (extra_roots,) if isinstance(extra_roots, (str, Path)) else extra_roots
        for item in items:
            cleaned = str(item).strip()
            if not cleaned:
                continue
            resolved = Path(cleaned).expanduser().resolve()
            if resolved not in roots:
                roots.append(resolved)
    return tuple(roots)


def _vcs_validate_repo_root(
    repo_root: str | Path | None,
    *,
    field_name: str = "repo_root",
    context: str = "VCS",
    allowed_roots: Sequence[Path | str] | None = None,
) -> Path:
    """Validate a caller-supplied ``repo_root`` against configured allowed workspace roots."""
    if repo_root is None:
        raise BridgeValidationError(f"{context} '{field_name}' is required.")
    if not isinstance(repo_root, (str, Path)):
        raise BridgeValidationError(f"{context} '{field_name}' must be a non-empty string.")
    cleaned = str(repo_root).strip()
    if not cleaned:
        raise BridgeValidationError(f"{context} '{field_name}' must be a non-empty string.")
    if "\x00" in cleaned:
        raise BridgeValidationError(f"Invalid null byte in {context} '{field_name}'.")

    candidate = Path(cleaned)
    if ".." in candidate.parts or ".." in Path(cleaned.replace("\\", "/")).parts:
        raise BridgeValidationError(
            f"Path traversal ('..') is forbidden in {context} '{field_name}'."
        )

    try:
        resolved = candidate.expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise BridgeValidationError(f"Invalid {context} '{field_name}' path.") from exc

    roots = _vcs_allowed_repo_roots(extra_roots=allowed_roots)
    matched_root = next((root for root in roots if resolved.is_relative_to(root)), None)
    if matched_root is None:
        raise BridgeValidationError(
            f"{context} '{field_name}' is outside allowed workspace roots."
        )

    rel_to_root = resolved.relative_to(matched_root)
    try:
        reject_protected_metadata_dirs(rel_to_root, field_name)
    except ValueError as exc:
        raise BridgeValidationError(
            f"{context} '{field_name}' cannot target .git or .eprjphys metadata directories."
        ) from exc

    return resolved


def _vcs_validate_output_path(
    raw_path: str,
    *,
    repo_root: str | Path | None,
    field_name: str = "output_path",
    context: str = "VCS",
    allowed_suffixes: tuple[str, ...] | frozenset[str] | None = None,
    reject_symlink: bool = False,
    allowed_roots: Sequence[Path | str] | None = None,
) -> Path:
    """Validate a caller-supplied bridge output path for repository containment and safety."""
    cleaned = raw_path.strip()
    if not cleaned:
        raise BridgeValidationError(f"{context} '{field_name}' must be a non-empty string.")
    if "\x00" in cleaned:
        raise BridgeValidationError(f"Invalid null byte in {context} '{field_name}'.")

    candidate = Path(cleaned)
    safe_raw = sanitize_error_text(cleaned)
    if ".." in candidate.parts or ".." in Path(cleaned.replace("\\", "/")).parts:
        raise BridgeValidationError(
            f"Path traversal ('..') is forbidden in {context} '{field_name}': {safe_raw!r}"
        )

    if repo_root is None:
        raise BridgeValidationError(
            f"{context} '{field_name}' requires 'repo_root' to write to disk."
        )

    base_root = _vcs_validate_repo_root(
        repo_root,
        field_name="repo_root",
        context=context,
        allowed_roots=allowed_roots,
    )
    raw_target = candidate if candidate.is_absolute() else (base_root / candidate)
    if reject_symlink and raw_target.is_symlink():
        raise BridgeValidationError(
            f"{context} '{field_name}' cannot target a symbolic link."
        )

    resolved = raw_target.resolve()
    if not resolved.is_relative_to(base_root):
        raise BridgeValidationError(
            f"{context} '{field_name}' must stay inside 'repo_root'."
        )

    try:
        reject_protected_metadata_dirs(resolved.relative_to(base_root), safe_raw)
    except ValueError as exc:
        raise BridgeValidationError(str(exc)) from exc

    if allowed_suffixes is not None:
        normalized_suffixes = tuple(s.lower() for s in allowed_suffixes)
        if resolved.suffix.lower() not in normalized_suffixes:
            expected = ", ".join(repr(s) for s in normalized_suffixes)
            raise BridgeValidationError(
                f"{context} '{field_name}' must use an allowed extension ({expected})."
            )

    return resolved


def _clear_vcs_diff_caches() -> None:
    """Clear bounded in-memory VCS snapshot and parsed-board caches."""
    with _VCS_CACHE_LOCK:
        _VCS_SNAPSHOT_CACHE.clear()
        _VCS_PARSED_BOARD_CACHE.clear()


def _lookup_cached_board(
    source_sha256: str,
    *,
    board_cache: BoardCache | None = None,
) -> tuple[str, BoardGeometry] | None:
    """Look up an already-parsed `(geometry_hash, BoardGeometry)` by exact `source_sha256`."""
    if not source_sha256:
        return None
    if board_cache is not None:
        entry = board_cache.get_by_source_sha256(source_sha256)
        if entry is not None:
            geom_hash = entry.geometry_hash or compute_geometry_hash(entry.board)
            return geom_hash, entry.board
    vault_fp = vault_key_fingerprint()
    key = (vault_fp, source_sha256)
    with _VCS_CACHE_LOCK:
        cached = _VCS_PARSED_BOARD_CACHE.get(key)
        if cached is not None:
            _VCS_PARSED_BOARD_CACHE.move_to_end(key)
            return cached
    return None


def _store_cached_board(
    source_sha256: str,
    geometry_hash: str,
    board: BoardGeometry,
) -> None:
    if not source_sha256 or not geometry_hash:
        return
    key = (vault_key_fingerprint(), source_sha256)
    with _VCS_CACHE_LOCK:
        _VCS_PARSED_BOARD_CACHE[key] = (geometry_hash, board)
        _VCS_PARSED_BOARD_CACHE.move_to_end(key)
        while len(_VCS_PARSED_BOARD_CACHE) > _VCS_PARSED_BOARD_CACHE_MAX:
            _VCS_PARSED_BOARD_CACHE.popitem(last=False)


def _lookup_cached_snapshot(
    source_sha256: str,
    geometry_hash: str,
) -> dict[str, Any] | None:
    if not source_sha256 or not geometry_hash:
        return None
    key = (vault_key_fingerprint(), source_sha256, geometry_hash)
    with _VCS_CACHE_LOCK:
        snap = _VCS_SNAPSHOT_CACHE.get(key)
        if snap is not None:
            _VCS_SNAPSHOT_CACHE.move_to_end(key)
            return snap
    return None


def _store_cached_snapshot(
    source_sha256: str,
    geometry_hash: str,
    snapshot: dict[str, Any],
) -> None:
    if not source_sha256 or not geometry_hash:
        return
    key = (vault_key_fingerprint(), source_sha256, geometry_hash)
    with _VCS_CACHE_LOCK:
        _VCS_SNAPSHOT_CACHE[key] = snapshot
        _VCS_SNAPSHOT_CACHE.move_to_end(key)
        while len(_VCS_SNAPSHOT_CACHE) > _VCS_SNAPSHOT_CACHE_MAX:
            _VCS_SNAPSHOT_CACHE.popitem(last=False)


def _load_or_cache_snapshot_and_board(
    board_path: Path,
    *,
    board_cache: BoardCache | None = None,
) -> tuple[dict[str, Any], BoardGeometry]:
    """Resolve a VCS snapshot and parsed `BoardGeometry` for *board_path*, caching by hashes."""
    source_sha256 = compute_file_sha256(board_path)
    cached_board = _lookup_cached_board(source_sha256, board_cache=board_cache)
    if cached_board is not None:
        geom_hash, board = cached_board
        cached_snap = _lookup_cached_snapshot(source_sha256, geom_hash)
        if cached_snap is not None:
            return cached_snap, board
        snapshot = extract_board_snapshot(board_path, board=board, source_digest=source_sha256)
        _store_cached_snapshot(source_sha256, geom_hash, snapshot)
        return snapshot, board

    with materialized_board_path(board_path) as mat_path:
        board = load_board(mat_path)
        geom_hash = compute_geometry_hash(board)
        _store_cached_board(source_sha256, geom_hash, board)
        cached_snap = _lookup_cached_snapshot(source_sha256, geom_hash)
        if cached_snap is not None:
            return cached_snap, board
        snapshot = extract_board_snapshot(mat_path, board=board, source_digest=source_sha256)
        _store_cached_snapshot(source_sha256, geom_hash, snapshot)
        return snapshot, board


def _vcs_discover_manifest_path(
    manifest_path_raw: str | None,
    repo_root: Path | None,
) -> Path | None:
    if manifest_path_raw is not None:
        return _vcs_resolve_path(
            manifest_path_raw,
            repo_root,
            field_name="manifest_path",
            require_root=True,
            reject_protected_metadata=True,
        )
    if repo_root is not None:
        for fname in ("eprjphys.yaml", "eprjphys.yml"):
            candidate = repo_root / fname
            if candidate.is_file():
                return candidate
    return None


def _vcs_discover_intent_path(
    intent_raw: str | None,
    *,
    manifest_path: Path | None,
    manifest_intent: str | None,
    repo_root: Path | None,
) -> Path | None:
    if intent_raw is not None:
        return _vcs_resolve_path(
            intent_raw,
            repo_root,
            field_name="intent",
            require_root=True,
            reject_protected_metadata=True,
        )
    if manifest_intent:
        raw = Path(manifest_intent)
        if repo_root is not None:
            base = repo_root.resolve()
            if not raw.is_absolute() and manifest_path is not None:
                cand = (manifest_path.parent / raw).resolve()
                if cand.is_relative_to(base) and cand.is_file():
                    return cand
            with contextlib.suppress(BridgeValidationError):
                cand = _vcs_resolve_path(
                    manifest_intent,
                    repo_root,
                    field_name="intent",
                    reject_protected_metadata=True,
                )
                if cand.is_file():
                    return cand
        else:
            if raw.is_absolute():
                if raw.is_file():
                    return raw
            elif manifest_path is not None:
                cand = (manifest_path.parent / raw).resolve()
                if cand.is_relative_to(manifest_path.parent.resolve()) and cand.is_file():
                    return cand
    if repo_root is not None:
        cand = repo_root / "power-intent.yaml"
        if cand.is_file():
            return cand
    return None


def _vcs_safe_checkout_name(relpath: Any, *, fallback: str) -> str:
    raw = str(relpath or "").strip().replace("\\", "/")
    name = Path(raw).name if raw else ""
    if name in {"", ".", ".."}:
        return fallback
    return name


def _vcs_compute_diff_bundle(
    data: Mapping[str, Any],
    *,
    solve_semaphore: threading.Semaphore | None = None,
    conditions_out: dict[str, Any] | None = None,
    intent_override: PowerIntent | None = None,
    board_cache: BoardCache | None = None,
    allowed_roots: Sequence[Path | str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
    repo_root = _vcs_opt_str(data, "repo_root")
    base_ref = _vcs_opt_str(data, "base_ref")
    head_ref = _vcs_opt_str(data, "head_ref")
    base_path_raw = _vcs_opt_str(data, "base_path")
    head_path_raw = _vcs_opt_str(data, "head_path")
    include_physics = bool(data.get("include_physics", False))
    move_tolerance_mm = 0.05
    if data.get("move_tolerance_mm") is not None:
        move_tolerance_mm = _parse_finite_float(
            data["move_tolerance_mm"], "move_tolerance_mm", min_val=0.0, max_val=1000.0
        )
    if conditions_out is not None:
        conditions_out["move_tolerance_mm"] = float(move_tolerance_mm)

    if base_ref is None and base_path_raw is None:
        raise BridgeValidationError("Provide either 'base_ref' or 'base_path'.")
    if head_ref is None and head_path_raw is None:
        raise BridgeValidationError("Provide either 'head_ref' or 'head_path'.")
    if (base_ref is not None or head_ref is not None) and repo_root is None:
        raise BridgeValidationError(
            "Parameter 'repo_root' is required when comparing repository refs."
        )

    validated_root = (
        _vcs_validate_repo_root(repo_root, allowed_roots=allowed_roots)
        if repo_root is not None
        else None
    )
    if validated_root is not None:
        _ensure_managed_baseline(validated_root)

    repo = HardwareRepo(validated_root) if validated_root is not None else None
    repo_base = repo.root_dir if repo is not None else None

    check_solver_cancelled()
    base_board: BoardGeometry | None = None
    head_board: BoardGeometry | None = None
    resolved_base_p: Path | None = None
    resolved_head_p: Path | None = None

    if base_ref is not None:
        assert repo is not None
        base_snapshot = repo.load_snapshot(base_ref)
    else:
        assert base_path_raw is not None
        base_p = _vcs_resolve_path(
            base_path_raw,
            repo_base,
            field_name="base_path",
            reject_protected_metadata=True,
        )
        if not base_p.exists():
            raise FileNotFoundError(
                f"Base board path does not exist: {sanitize_error_text(base_path_raw)}"
            )
        resolved_base_p = base_p
        base_snapshot, base_board = _load_or_cache_snapshot_and_board(
            base_p, board_cache=board_cache
        )

    check_solver_cancelled()
    if head_ref is not None:
        assert repo is not None
        head_snapshot = repo.load_snapshot(head_ref)
    else:
        assert head_path_raw is not None
        head_p = _vcs_resolve_path(
            head_path_raw,
            repo_base,
            field_name="head_path",
            reject_protected_metadata=True,
        )
        if not head_p.exists():
            raise FileNotFoundError(
                f"Head board path does not exist: {sanitize_error_text(head_path_raw)}"
            )
        resolved_head_p = head_p
        head_snapshot, head_board = _load_or_cache_snapshot_and_board(
            head_p, board_cache=board_cache
        )

    check_solver_cancelled()
    diff_result = compute_semantic_diff(
        base_snapshot, head_snapshot, move_tolerance_mm=move_tolerance_mm
    )

    check_solver_cancelled()
    if include_physics:
        manifest_path_raw = _vcs_opt_str(data, "manifest_path")
        raw_intent_field = data.get("intent")
        intent_raw = (
            (_vcs_opt_str(data, "power_intent") or _vcs_opt_str(data, "intent_path"))
            if isinstance(raw_intent_field, Mapping)
            else (
                _vcs_opt_str(data, "intent")
                or _vcs_opt_str(data, "power_intent")
                or _vcs_opt_str(data, "intent_path")
            )
        )
        effective_root = (
            repo_base
            or (resolved_head_p.parent if resolved_head_p is not None else None)
            or (resolved_base_p.parent if resolved_base_p is not None else None)
        )
        manifest_p = _vcs_discover_manifest_path(manifest_path_raw, effective_root)
        discovered_manifest = None
        if manifest_p is not None:
            if manifest_path_raw is not None:
                discovered_manifest = load_manifest(manifest_p)
            else:
                with contextlib.suppress(Exception):
                    discovered_manifest = load_manifest(manifest_p)

        target_cfg = None
        if discovered_manifest is not None:
            requested_target = _vcs_opt_str(data, "target")
            if requested_target and requested_target in discovered_manifest.targets:
                target_cfg = discovered_manifest.targets[requested_target]
            elif "physics-full" in discovered_manifest.targets and (
                "physics" in discovered_manifest.targets["physics-full"].stages
            ):
                target_cfg = discovered_manifest.targets["physics-full"]
            elif "tapeout-signoff" in discovered_manifest.targets:
                target_cfg = discovered_manifest.targets["tapeout-signoff"]
            else:
                for cfg in discovered_manifest.targets.values():
                    if "physics" in cfg.stages:
                        target_cfg = cfg
                        break

        if data.get("dx_mm") is not None:
            dx_mm = _parse_finite_float(
                data["dx_mm"], "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
            )
        elif target_cfg is not None:
            dx_mm = float(target_cfg.dx_mm)
        else:
            dx_mm = 0.5

        if data.get("coupled") is not None:
            coupled = bool(data["coupled"])
        elif target_cfg is not None:
            coupled = bool(target_cfg.coupled)
        else:
            coupled = False

        if data.get("include_return_path") is not None:
            include_return_path = bool(data["include_return_path"])
        elif target_cfg is not None:
            include_return_path = bool(target_cfg.include_return_path)
        else:
            include_return_path = True

        if data.get("include_impedance") is not None:
            include_impedance = bool(data["include_impedance"])
        elif target_cfg is not None:
            include_impedance = bool(target_cfg.include_impedance)
        else:
            include_impedance = True

        if conditions_out is not None:
            conditions_out.update(
                {
                    "include_physics": True,
                    "dx_mm": float(dx_mm),
                    "coupled": bool(coupled),
                    "include_return_path": bool(include_return_path),
                    "include_impedance": bool(include_impedance),
                }
            )

        intent_p = _vcs_discover_intent_path(
            intent_raw,
            manifest_path=manifest_p,
            manifest_intent=(
                discovered_manifest.project.intent if discovered_manifest is not None else None
            ),
            repo_root=effective_root,
        )

        with (
            contextlib.ExitStack() as stack,
            tempfile.TemporaryDirectory(prefix="eprjphys_bridge_diff_") as tmpdir,
        ):
            tmp_root = Path(tmpdir)
            effective_intent_p = intent_p
            if intent_raw is None and intent_override is not None:
                tmp_intent_file = tmp_root / "power-intent.yaml"
                save_intent(intent_override, tmp_intent_file)
                effective_intent_p = tmp_intent_file
            phys_base: Path | None = None
            phys_head: Path | None = None

            if base_ref is not None and repo is not None:
                base_commit = repo.get_commit(base_ref)
                base_fname = _vcs_safe_checkout_name(
                    base_commit.get("board_relpath"),
                    fallback="base.epro2",
                )
                phys_base = tmp_root / "base" / base_fname
                base_sha = str(
                    base_commit.get("source_sha256") or base_snapshot.get("source_sha256") or ""
                )
                cached = _lookup_cached_board(base_sha, board_cache=board_cache)
                if cached is not None:
                    _, base_board = cached
                else:
                    repo.checkout(base_ref, phys_base)
                    mat_base = stack.enter_context(materialized_board_path(phys_base))
                    base_board = load_board(mat_base)
                    if base_sha:
                        _store_cached_board(
                            base_sha, compute_geometry_hash(base_board), base_board
                        )
                    phys_base = mat_base
            elif base_path_raw is not None:
                phys_base = resolved_base_p or _vcs_resolve_path(
                    base_path_raw,
                    repo_base,
                    field_name="base_path",
                    reject_protected_metadata=True,
                )

            if head_ref is not None and repo is not None:
                head_commit = repo.get_commit(head_ref)
                head_fname = _vcs_safe_checkout_name(
                    head_commit.get("board_relpath"),
                    fallback="head.epro2",
                )
                phys_head = tmp_root / "head" / head_fname
                head_sha = str(
                    head_commit.get("source_sha256") or head_snapshot.get("source_sha256") or ""
                )
                cached = _lookup_cached_board(head_sha, board_cache=board_cache)
                if cached is not None:
                    _, head_board = cached
                else:
                    repo.checkout(head_ref, phys_head)
                    mat_head = stack.enter_context(materialized_board_path(phys_head))
                    head_board = load_board(mat_head)
                    if head_sha:
                        _store_cached_board(
                            head_sha, compute_geometry_hash(head_board), head_board
                        )
                    phys_head = mat_head
            elif head_path_raw is not None:
                phys_head = resolved_head_p or _vcs_resolve_path(
                    head_path_raw,
                    repo_base,
                    field_name="head_path",
                    reject_protected_metadata=True,
                )

            base_ready = base_board is not None or (phys_base is not None and phys_base.exists())
            head_ready = head_board is not None or (phys_head is not None and phys_head.exists())
            if phys_base is not None and phys_head is not None and base_ready and head_ready:
                if base_board is None:
                    phys_base = stack.enter_context(materialized_board_path(phys_base))
                if head_board is None:
                    phys_head = stack.enter_context(materialized_board_path(phys_head))
                diff_kwargs: dict[str, Any] = {
                    "intent_path": effective_intent_p,
                    "dx_mm": dx_mm,
                    "coupled": coupled,
                    "include_return_path": include_return_path,
                    "include_impedance": include_impedance,
                }
                if base_board is not None:
                    diff_kwargs["base_board"] = base_board
                if head_board is not None:
                    diff_kwargs["head_board"] = head_board
                if solve_semaphore is not None:
                    with solve_semaphore:
                        physics_diff = run_board_diff(phys_base, phys_head, **diff_kwargs)
                else:
                    physics_diff = run_board_diff(phys_base, phys_head, **diff_kwargs)
                diff_result = attach_physics_diff(diff_result, physics_diff)

    history_ledger: list[dict[str, Any]] | None = None
    if repo is not None and repo.is_initialized():
        with contextlib.suppress(Exception):
            history_ledger = repo.read_ledger(limit=50)

    return diff_result, history_ledger


def _vcs_ref_revision(
    repo_root: str | Path | None,
    ref: str,
    *,
    allowed_roots: Sequence[Path | str] | None = None,
) -> dict[str, Any]:
    sha: str | None = None
    if repo_root:
        with contextlib.suppress(Exception):
            validated_root = _vcs_validate_repo_root(repo_root, allowed_roots=allowed_roots)
            sha = HardwareRepo(validated_root).resolve_ref(ref)
    return {"kind": "commit", "sha": sha or ref, "dirty": False, "ref": ref}


def _vcs_diff_provenance(
    data: Mapping[str, Any],
    diff_result: Mapping[str, Any],
    conditions: Mapping[str, Any],
    *,
    allowed_roots: Sequence[Path | str] | None = None,
) -> dict[str, Any]:
    """Provenance for board-scope semantic / visual diffs (always freshly solved)."""
    repo_root = _vcs_opt_str(data, "repo_root")
    head_ref = _vcs_opt_str(data, "head_ref")
    base_ref = _vcs_opt_str(data, "base_ref")
    head_meta = diff_result.get("head_meta") or {}
    base_meta = diff_result.get("base_meta") or {}
    head_canon = head_meta.get("canonical_sha256") if isinstance(head_meta, Mapping) else None
    base_canon = base_meta.get("canonical_sha256") if isinstance(base_meta, Mapping) else None
    if head_ref is not None:
        revision = _vcs_ref_revision(repo_root, head_ref, allowed_roots=allowed_roots)
    else:
        revision = _working_revision(
            repo_root,
            _vcs_opt_str(data, "head_path"),
            canonical_sha256=head_canon,
            allowed_roots=allowed_roots,
        )
    if base_ref is not None:
        base_revision = _vcs_ref_revision(repo_root, base_ref, allowed_roots=allowed_roots)
    else:
        base_revision = {"kind": "working", "sha": None, "dirty": None}
    cond = dict(conditions) if conditions else {"include_physics": False}
    return _build_provenance(
        scope="board",
        net=None,
        revision=revision,
        conditions=cond,
        geometry_hash=head_canon or None,
        computed_at=None,
        source="solved",
        geometry_hash_kind="canonical_sha256",
        base_revision=base_revision,
        base_geometry_hash=base_canon or None,
    )
