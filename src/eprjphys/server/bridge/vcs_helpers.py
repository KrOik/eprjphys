"""Path validation, manifest/intent discovery, and semantic/visual diff helpers."""

from __future__ import annotations

import contextlib
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys.core.intent import PowerIntent
from eprjphys.pipeline import run_board_diff, save_intent
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.vcs.archive import extract_board_snapshot, materialized_board_path
from eprjphys.vcs.manifest import load_manifest
from eprjphys.vcs.semantic_diff import attach_physics_diff, compute_semantic_diff
from eprjphys.vcs.store import HardwareRepo

from .analysis import _build_provenance, _working_revision
from .common import (
    MAX_DX_MM,
    MIN_DX_MM,
    BridgeValidationError,
    _parse_finite_float,
    _vcs_opt_str,
    _vcs_resolve_path,
)


def _vcs_discover_manifest_path(
    manifest_path_raw: str | None,
    repo_root: Path | None,
) -> Path | None:
    if manifest_path_raw is not None:
        return _vcs_resolve_path(manifest_path_raw, repo_root)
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
        return _vcs_resolve_path(intent_raw, repo_root)
    if manifest_intent:
        raw = Path(manifest_intent)
        if raw.is_absolute():
            if raw.is_file():
                return raw
        else:
            if manifest_path is not None:
                cand = manifest_path.parent / raw
                if cand.is_file():
                    return cand
            if repo_root is not None:
                cand = repo_root / raw
                if cand.is_file():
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

    repo = HardwareRepo(repo_root) if repo_root is not None else None
    repo_base = repo.root_dir if repo is not None else None

    check_solver_cancelled()
    if base_ref is not None:
        assert repo is not None
        base_snapshot = repo.load_snapshot(base_ref)
    else:
        assert base_path_raw is not None
        base_p = _vcs_resolve_path(base_path_raw, repo_base)
        if not base_p.exists():
            raise FileNotFoundError(f"Base board path does not exist: {base_path_raw}")
        base_snapshot = extract_board_snapshot(base_p)

    check_solver_cancelled()
    if head_ref is not None:
        assert repo is not None
        head_snapshot = repo.load_snapshot(head_ref)
    else:
        assert head_path_raw is not None
        head_p = _vcs_resolve_path(head_path_raw, repo_base)
        if not head_p.exists():
            raise FileNotFoundError(f"Head board path does not exist: {head_path_raw}")
        head_snapshot = extract_board_snapshot(head_p)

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
        manifest_p = _vcs_discover_manifest_path(manifest_path_raw, repo_base)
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
            repo_root=repo_base,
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
                repo.checkout(base_ref, phys_base)
            elif base_path_raw is not None:
                phys_base = _vcs_resolve_path(base_path_raw, repo_base)

            if head_ref is not None and repo is not None:
                head_commit = repo.get_commit(head_ref)
                head_fname = _vcs_safe_checkout_name(
                    head_commit.get("board_relpath"),
                    fallback="head.epro2",
                )
                phys_head = tmp_root / "head" / head_fname
                repo.checkout(head_ref, phys_head)
            elif head_path_raw is not None:
                phys_head = _vcs_resolve_path(head_path_raw, repo_base)

            if (
                phys_base is not None
                and phys_head is not None
                and phys_base.exists()
                and phys_head.exists()
            ):
                phys_base = stack.enter_context(materialized_board_path(phys_base))
                phys_head = stack.enter_context(materialized_board_path(phys_head))
                if solve_semaphore is not None:
                    with solve_semaphore:
                        physics_diff = run_board_diff(
                            phys_base,
                            phys_head,
                            intent_path=effective_intent_p,
                            dx_mm=dx_mm,
                            coupled=coupled,
                            include_return_path=include_return_path,
                            include_impedance=include_impedance,
                        )
                else:
                    physics_diff = run_board_diff(
                        phys_base,
                        phys_head,
                        intent_path=effective_intent_p,
                        dx_mm=dx_mm,
                        coupled=coupled,
                        include_return_path=include_return_path,
                        include_impedance=include_impedance,
                    )
                diff_result = attach_physics_diff(diff_result, physics_diff)

    history_ledger: list[dict[str, Any]] | None = None
    if repo is not None and repo.is_initialized():
        with contextlib.suppress(Exception):
            history_ledger = repo.read_ledger(limit=50)

    return diff_result, history_ledger


def _vcs_ref_revision(repo_root: str | None, ref: str) -> dict[str, Any]:
    sha: str | None = None
    if repo_root:
        with contextlib.suppress(Exception):
            sha = HardwareRepo(repo_root).resolve_ref(ref)
    return {"kind": "commit", "sha": sha or ref, "dirty": False, "ref": ref}


def _vcs_diff_provenance(
    data: Mapping[str, Any],
    diff_result: Mapping[str, Any],
    conditions: Mapping[str, Any],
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
        revision = _vcs_ref_revision(repo_root, head_ref)
    else:
        revision = _working_revision(
            repo_root,
            _vcs_opt_str(data, "head_path"),
            canonical_sha256=head_canon,
        )
    if base_ref is not None:
        base_revision = _vcs_ref_revision(repo_root, base_ref)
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
