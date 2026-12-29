"""State shared by the CI stages during one run."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eprjphys.adapters.format_errors import describe_error
from eprjphys.core.ir import BoardGeometry
from eprjphys.vcs.ci.board_inputs import (
    _extract_bom,
    _is_jlc_container_path,
    _resolve_intent_path,
)
from eprjphys.vcs.manifest import GatesConfig, ProjectManifest, TargetConfig


@dataclass(slots=True, frozen=True)
class CiDependencies:
    """Entry points the runner resolves at call time, so callers can substitute them."""

    load_board: Callable[..., BoardGeometry]
    scan_all_rails: Callable[..., Any]
    run_impedance_scan: Callable[..., Any]
    run_board_diff: Callable[..., Any]
    inspect_lceda_cli: Callable[[], Any]
    lceda_cli_adapter: Callable[..., Any]


@dataclass(slots=True)
class StageRun:
    """What one stage reports. `progress(fraction, detail)` publishes a live preview."""

    id: str
    name: str
    progress: Callable[..., None]
    findings: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    status: str = "pass"
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def skip(self, note: str) -> None:
        self.status = "skipped"
        self.note = note

    @contextlib.contextmanager
    def optional_check(self, label_zh: str) -> Iterator[None]:
        """Keep the stage alive when an auxiliary check breaks, and say which one did."""
        try:
            yield
        except Exception as exc:
            reason = describe_error(exc).replace("|", "/")
            self.extra.setdefault("degraded_checks", []).append(
                {"check": label_zh, "reason": reason}
            )
            self.note = f"{self.note} {label_zh}未能完成，结果不含此项（{reason}）。".strip()


@dataclass(slots=True)
class CiRunContext:
    """Inputs, lazily loaded board and accumulated results of one pipeline run."""

    deps: CiDependencies
    board_path: Path
    manifest: ProjectManifest
    manifest_path: Path | None
    target_cfg: TargetConfig
    source_sha256: str
    rules: dict[str, Any]
    layout_limits: dict[str, Any]
    layout_stage: str
    design: dict[str, Any] | None = None
    host_drc: Mapping[str, Any] | None = None
    host_schematic: Mapping[str, Any] | None = None
    host_schematic_diag: Mapping[str, Any] | None = None
    report_schematic_diag: dict[str, Any] | None = None
    base_path: Path | None = None
    base_snapshot: dict[str, Any] | None = None
    base_note: str = ""
    intent_override: Any | None = None
    intent_override_path: Path | None = None
    inspected_board: tuple[str, BoardGeometry] | None = None
    pcb_index: int | None = None

    board: BoardGeometry | None = None
    bom_rows: list[dict[str, Any]] | None = None
    parse_failed: bool = False
    bom_stage_ran: bool = False
    metrics: dict[str, Any] = field(default_factory=dict)
    semantic_diff_result: dict[str, Any] | None = None
    semantic_diff_summary: dict[str, Any] | None = None
    physics_diff: dict[str, Any] | None = None
    conditional_reasons: list[str] = field(default_factory=list)
    collision_3d_conditional_stage: str | None = None
    _schematic: tuple[Any, dict[str, Any]] | None = None
    netcheck_result: Any = None
    head_rails: Any = None
    head_impedance: int | None = None

    @property
    def gates(self) -> GatesConfig:
        return self.manifest.gates

    @property
    def is_jlc_container(self) -> bool:
        return _is_jlc_container_path(self.board_path)

    def ensure_board_loaded(self) -> BoardGeometry:
        if self.board is None:
            # A managed worktree can change independently of the open tab.
            # Reuse only the exact archive verified by the source integrity check.
            inspected = self.inspected_board
            board = (
                inspected[1]
                if inspected and inspected[0] == self.source_sha256
                else (
                    self.deps.load_board(self.board_path, pcb_index=self.pcb_index)
                    if self.pcb_index is not None
                    else self.deps.load_board(self.board_path)
                )
            )
            self.board = board
            self.bom_rows = _extract_bom(self.board_path, board)
        return self.board

    def intent_path(self) -> Path | None:
        """Power intent supplied for this run, else the file named by the manifest."""
        if self.intent_override_path is not None:
            return self.intent_override_path
        return _resolve_intent_path(
            self.manifest, manifest_path=self.manifest_path, board_path=self.board_path
        )

    def load_intent(self, board: BoardGeometry) -> Any:
        if self.intent_override is not None:
            return self.intent_override
        from eprjphys.pipeline import load_or_draft_intent

        return load_or_draft_intent(board, intent_path=self.intent_path())[0]

    def load_schematic(self) -> tuple[Any, dict[str, Any]]:
        """Schematic of this project and host diagnostics; parsed once for all stages."""
        if self._schematic is None:
            from eprjphys.adapters.jlc_eprj3 import lookup_loaded_board_id
            from eprjphys.adapters.jlc_schematic import (
                extract_schematic_layout_snapshot,
                extract_schematic_snapshot_from_host_payload,
            )

            # A project can contain multiple populated PCB revisions with
            # identical sheet names and refdes. pr-fast can run S6 before S0.
            selected = self.board
            inspected = self.inspected_board
            if selected is None and inspected and inspected[0] == self.source_sha256:
                selected = inspected[1]
            owner = (
                lookup_loaded_board_id(self.board_path, selected)
                if selected is not None and self.is_jlc_container
                else None
            )
            if self.host_schematic is not None:
                self._schematic = extract_schematic_snapshot_from_host_payload(
                    self.host_schematic,
                    fallback_path=self.board_path if self.is_jlc_container else None,
                    project_name=self.manifest.project.name,
                    host_diag=self.host_schematic_diag,
                    schematic_board=owner,
                )
            else:
                snapshot = (
                    extract_schematic_layout_snapshot(self.board_path, schematic_board=owner)
                    if self.is_jlc_container
                    else None
                )
                self._schematic = (snapshot, {})
        return self._schematic


__all__ = ["CiDependencies", "CiRunContext", "StageRun"]
