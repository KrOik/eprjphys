"""Resolve the manifest, target, overrides and base revision before any stage runs."""

from __future__ import annotations

import contextlib
import copy
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from eprjphys.adapters.format_errors import describe_error
from eprjphys.vcs.manifest import (
    ProjectManifest,
    TargetConfig,
    default_manifest,
    load_manifest,
    validate_manifest,
)


class CiConfigError(ValueError):
    """The run cannot start; `messages` tell the user what to correct."""

    def __init__(self, messages: list[str], *, project_name: str = "unknown") -> None:
        super().__init__("; ".join(messages))
        self.messages = messages
        self.project_name = project_name


@dataclass(slots=True, frozen=True)
class RunSettings:
    """Validated settings of one run, with manifest values and overrides merged."""

    manifest: ProjectManifest
    manifest_path: Path | None
    target_cfg: TargetConfig
    today: date
    rules: dict[str, Any]
    layout_limits: dict[str, Any]
    layout_stage: str
    host_schematic: Mapping[str, Any] | None
    host_schematic_diag: Mapping[str, Any] | None


@dataclass(slots=True, frozen=True)
class BaseRevision:
    """Base board to compare with; `note` explains why a requested one is missing."""

    path: Path | None = None
    snapshot: dict[str, Any] | None = None
    note: str = ""


def _first_mapping(*candidates: Any) -> Mapping[str, Any] | None:
    return next((c for c in candidates if isinstance(c, Mapping)), None)


def _load_active_manifest(
    board_path: Path,
    manifest: ProjectManifest | None,
    manifest_path: Path | None,
    repo_root: str | Path | None,
) -> ProjectManifest:
    if manifest is not None:
        active = manifest
    elif manifest_path is not None:
        try:
            active = load_manifest(manifest_path)
        except Exception as exc:
            raise CiConfigError([str(exc) or describe_error(exc)]) from exc
    else:
        active = default_manifest(board_path=board_path.name)

    if repo_root is not None and not active.project.intent:
        sidecar = Path(repo_root) / "power-intent.yaml"
        if sidecar.is_file():
            active = copy.deepcopy(active)
            active.project.intent = str(sidecar.resolve())
    return active


def resolve_settings(
    board_path: Path,
    *,
    manifest: ProjectManifest | None,
    manifest_path: Path | None,
    target: str,
    repo_root: str | Path | None,
    now_date: str | None,
    host_schematic: Mapping[str, Any] | None,
    schematic_fetch_diag: Mapping[str, Any] | None,
    rule_overrides: Mapping[str, Any] | None,
    layout_limit_overrides: Mapping[str, Any] | None,
) -> RunSettings:
    """Merge and validate all settings; raise `CiConfigError` with every known problem."""
    active = _load_active_manifest(board_path, manifest, manifest_path, repo_root)

    def fail(*messages: str) -> CiConfigError:
        return CiConfigError(list(messages), project_name=active.project.name)

    if errors := validate_manifest(active):
        raise fail(*errors)
    if target not in active.targets:
        raise fail(f"Unknown CI target '{target}'. Available targets: {sorted(active.targets)}.")
    if not board_path.exists():
        raise fail(f"Board path does not exist: {board_path.name}")
    try:
        today = date.fromisoformat(now_date) if now_date else date.today()
    except ValueError as exc:
        raise fail(f"Invalid now_date '{now_date}'; expected ISO YYYY-MM-DD.") from exc

    target_cfg = active.targets[target]
    rules = dict(active.rules or {})
    if isinstance(rule_overrides, Mapping):
        rules.update(rule_overrides)
    inband_schematic = rules.pop("_host_schematic", None)
    inband_diag = rules.pop("_schematic_fetch_diag", None)
    layout_limits = dict(active.layout_limits or {})
    if isinstance(layout_limit_overrides, Mapping):
        layout_limits.update(layout_limit_overrides)
    # Keep the default fast PR profile cheap. An explicit layout budget is
    # binding there too, without starting the DC and impedance solvers.
    layout_stage = "physics" if "physics" in target_cfg.stages else "constraints"
    if active.gates.max_layout_findings is not None and layout_stage not in target_cfg.stages:
        raise fail("已设置布线风险数量上限，请在此方案中启用物理或约束检查。")
    return RunSettings(
        manifest=active,
        manifest_path=manifest_path,
        target_cfg=target_cfg,
        today=today,
        rules=rules,
        layout_limits=layout_limits,
        layout_stage=layout_stage,
        host_schematic=_first_mapping(host_schematic, inband_schematic),
        host_schematic_diag=_first_mapping(schematic_fetch_diag, inband_diag),
    )


def resolve_intent_override(
    override: Any | None, stack: contextlib.ExitStack
) -> tuple[Any | None, Path | None]:
    """Return the supplied power intent and a temporary file holding it for the solvers."""
    if override is None:
        return None, None
    from eprjphys.core.intent import PowerIntent
    from eprjphys.pipeline import intent_from_dict, save_intent

    intent: Any | None = None
    if isinstance(override, PowerIntent):
        intent = override
    elif isinstance(override, Mapping):
        intent, _ = intent_from_dict(override)
    if intent is None:
        return None, None
    folder = stack.enter_context(tempfile.TemporaryDirectory(prefix="eprjphys_ci_intent_"))
    path = Path(folder) / "power-intent.yaml"
    save_intent(intent, path)
    return intent, path


def resolve_base(
    base_board: str | Path | None,
    base_ref: str | None,
    repo: Any | None,
    head_name: str,
    stack: contextlib.ExitStack,
) -> BaseRevision:
    """Locate the base board: an explicit file, else a checkout or snapshot of `base_ref`."""
    if base_board is not None:
        return BaseRevision(path=Path(base_board))
    if base_ref is None:
        return BaseRevision()
    if repo is None:
        return BaseRevision(note=f"Base revision '{base_ref}' needs a hardware repository.")

    folder = stack.enter_context(tempfile.TemporaryDirectory(prefix="eprjphys_ci_base_"))
    checkout_name = head_name
    with contextlib.suppress(Exception):
        relpath = str(repo.get_commit(base_ref).get("board_relpath") or "")
        checkout_name = Path(relpath).name or head_name
    dest = Path(folder) / checkout_name
    try:
        repo.checkout(base_ref, dest)
        if dest.exists():
            return BaseRevision(path=dest)
        reason = "checkout produced no board file"
    except Exception as exc:
        reason = describe_error(exc)
    try:
        return BaseRevision(snapshot=repo.load_snapshot(base_ref))
    except Exception:
        return BaseRevision(note=f"Base revision '{base_ref}' could not be read: {reason}")


__all__ = [
    "BaseRevision",
    "CiConfigError",
    "RunSettings",
    "resolve_base",
    "resolve_intent_override",
    "resolve_settings",
]
