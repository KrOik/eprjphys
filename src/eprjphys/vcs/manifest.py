"""Declarative hardware project manifest (`eprjphys.yaml`) and CI workflow templates.

Inspired by FuseSoC, CadQuery/build123d constraints-as-code, and Woodpecker/GitHub CI:
- Defines `ProjectManifest` with signoff targets (`pr-fast`, `physics-full`, `tapeout-signoff`),
  OpenROAD-style quality/regression gates, declarative geometric/BOM constraints, and
  time-bounded rule waivers.
- Pure Python stdlib + `pyyaml` only; never imports `server`, `mcp`, or `cli`.
"""

from __future__ import annotations

import json
import os
import shlex
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from math import isfinite
from pathlib import Path
from typing import Any

import yaml

MANIFEST_SCHEMA_VERSION: str = "eprjphys/manifest/v1"

VALID_BACKENDS: tuple[str, ...] = ("auto", "jlc", "kicad")
VALID_STAGES: tuple[str, ...] = (
    "integrity",
    "bom_netlist",
    "semantic_diff",
    "physics",
    "constraints",
    "native_drc",
    "netcheck",
)

DEFAULT_TARGET_STAGES: dict[str, list[str]] = {
    "pr-fast": ["netcheck", "native_drc"],
    "physics-full": ["semantic_diff", "physics", "constraints"],
    "tapeout-signoff": [
        "integrity",
        "bom_netlist",
        "semantic_diff",
        "physics",
        "constraints",
        "native_drc",
    ],
}

DEFAULT_TARGET_DESCRIPTIONS: dict[str, str] = {
    "pr-fast": "日常检查 PCB 网络连接是否符合原理图，运行原生 DRC。",
    "physics-full": "对比基线版本的设计变更，执行电源压降、温升与项目规则检查。",
    "tapeout-signoff": "投板前运行全套检查，包含电热耦合、回流扫描、阻抗扫描、原生 DRC。",
}


@dataclass(slots=True)
class ProjectConfig:
    """Top-level hardware project metadata."""

    name: str = "hardware-project"
    board: str = "board.epro2"
    backend: str = "auto"
    intent: str | None = None
    default_branch: str = "main"
    protected_branches: list[str] = field(default_factory=lambda: ["main", "release/*"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "board": self.board,
            "backend": self.backend,
            "intent": self.intent,
            "default_branch": self.default_branch,
            "protected_branches": list(self.protected_branches),
        }


@dataclass(slots=True)
class TargetConfig:
    """Named multi-stage signoff profile."""

    name: str
    stages: list[str]
    description: str = ""
    dx_mm: float = 0.5
    coupled: bool = False
    include_loop_gnd: bool = False
    include_return_path: bool = True
    include_impedance: bool = True
    write_visual_diff: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "stages": list(self.stages),
            "description": self.description,
            "dx_mm": float(self.dx_mm),
            "coupled": bool(self.coupled),
            "include_return_path": bool(self.include_return_path),
            "include_impedance": bool(self.include_impedance),
            "write_visual_diff": bool(self.write_visual_diff),
        }
        if self.include_loop_gnd:
            out["include_loop_gnd"] = True
        return out


@dataclass(slots=True)
class GatesConfig:
    """Deterministic CI quality and QoR regression gates."""

    max_critical_ecn: int | None = 0
    max_high_ecn: int | None = None
    min_pdn_worst_z_margin_db: float | None = None
    max_pdn_transient_undershoot_mv: float | None = None
    min_switcher_victim_margin_pct: float | None = None
    min_tolerance_stack_worst_margin_mv: float | None = None
    max_ir_drop_mv: float | None = None
    max_ir_drop_regression_pct: float | None = 5.0
    max_ir_drop_regression_mv: float | None = 10.0
    max_return_split_increase: int | None = 0
    worst_lane_insertion_loss_db: float | None = None
    min_lane_eye_height_mv: float | None = None
    max_next_pct: float | None = None
    max_fext_pct: float | None = None
    fab_band_violations_count: float | None = None
    worst_ic_pdn_ratio: float | None = None
    max_impedance_violations: int | None = None
    max_temp_rise_c: float | None = None
    fail_on_parse_warnings: bool = False
    fail_on_expired_waivers: bool = True
    # Stage names (or ids such as ``S5:native_drc``) whose skipping fails sign-off.
    # ``None`` keeps the default policy (S0-S4 required, S5 native DRC optional).
    required_stages: list[str] | None = None
    max_lane_scd21_db: float | None = None
    max_lane_sdc21_db: float | None = None
    min_lane_sdd21_db: float | None = None
    max_lane_sdd11_db: float | None = None
    min_lane_pda_height_mv: float | None = None
    min_lane_pda_width_ui: float | None = None
    # Advisory by default; when set, apply the budget to non-waived rows.
    max_layout_findings: int | None = None
    enable_padcheck: bool = True
    max_padcheck_errors: int | None = 0
    enable_dfm_precheck: bool = False
    min_dfm_score: int | None = None
    enable_3d_collision: bool = False
    strict_3d_models: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "max_critical_ecn": self.max_critical_ecn,
            "max_high_ecn": self.max_high_ecn,
            "min_pdn_worst_z_margin_db": self.min_pdn_worst_z_margin_db,
            "max_pdn_transient_undershoot_mv": self.max_pdn_transient_undershoot_mv,
            "min_switcher_victim_margin_pct": self.min_switcher_victim_margin_pct,
            "min_tolerance_stack_worst_margin_mv": self.min_tolerance_stack_worst_margin_mv,
            "max_ir_drop_mv": self.max_ir_drop_mv,
            "max_ir_drop_regression_pct": self.max_ir_drop_regression_pct,
            "max_ir_drop_regression_mv": self.max_ir_drop_regression_mv,
            "max_return_split_increase": self.max_return_split_increase,
            "worst_lane_insertion_loss_db": self.worst_lane_insertion_loss_db,
            "min_lane_eye_height_mv": self.min_lane_eye_height_mv,
            "max_lane_scd21_db": self.max_lane_scd21_db,
            "max_lane_sdc21_db": self.max_lane_sdc21_db,
            "min_lane_sdd21_db": self.min_lane_sdd21_db,
            "max_lane_sdd11_db": self.max_lane_sdd11_db,
            "min_lane_pda_height_mv": self.min_lane_pda_height_mv,
            "min_lane_pda_width_ui": self.min_lane_pda_width_ui,
            "max_next_pct": self.max_next_pct,
            "max_fext_pct": self.max_fext_pct,
            "fab_band_violations_count": self.fab_band_violations_count,
            "worst_ic_pdn_ratio": self.worst_ic_pdn_ratio,
            "max_impedance_violations": self.max_impedance_violations,
            "max_temp_rise_c": self.max_temp_rise_c,
            "fail_on_parse_warnings": bool(self.fail_on_parse_warnings),
            "fail_on_expired_waivers": bool(self.fail_on_expired_waivers),
            "required_stages": (
                list(self.required_stages) if self.required_stages is not None else None
            ),
            "max_layout_findings": self.max_layout_findings,
            "enable_padcheck": bool(self.enable_padcheck),
            "max_padcheck_errors": self.max_padcheck_errors,
            "enable_dfm_precheck": bool(self.enable_dfm_precheck),
            "min_dfm_score": self.min_dfm_score,
            "enable_3d_collision": bool(self.enable_3d_collision),
            "strict_3d_models": bool(self.strict_3d_models),
        }
        return out


@dataclass(slots=True)
class BoardSizeMaxConfig:
    """Maximum board bounding-box envelope in millimeters."""

    width: float | None = None
    height: float | None = None

    def to_dict(self) -> dict[str, float | None]:
        return {"width": self.width, "height": self.height}


@dataclass(slots=True)
class MinTraceWidthConfig:
    """Minimum copper trace width assertions (global default and per-net overrides)."""

    default: float | None = None
    by_net: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "default": self.default,
            "by_net": dict(sorted(self.by_net.items())),
        }


@dataclass(slots=True)
class ConstraintsConfig:
    """Declarative Constraint-as-Code rules evaluated against `BoardGeometry`."""

    board_size_max_mm: BoardSizeMaxConfig = field(default_factory=BoardSizeMaxConfig)
    edge_clearance_mm: float | None = None
    min_trace_width_mm: MinTraceWidthConfig = field(default_factory=MinTraceWidthConfig)
    min_via_count_per_net: dict[str, int] = field(default_factory=dict)
    forbidden_keepout_overlap: bool = True
    required_bom_fields: list[str] = field(default_factory=list)
    disallowed_dnp_nets: list[str] = field(default_factory=list)
    design_json: str | None = None
    placement_review: dict[str, Any] = field(default_factory=dict)
    design_intent: dict[str, Any] = field(default_factory=dict)
    dfm_rules: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "board_size_max_mm": self.board_size_max_mm.to_dict(),
            "edge_clearance_mm": self.edge_clearance_mm,
            "min_trace_width_mm": self.min_trace_width_mm.to_dict(),
            "min_via_count_per_net": dict(sorted(self.min_via_count_per_net.items())),
            "forbidden_keepout_overlap": bool(self.forbidden_keepout_overlap),
            "required_bom_fields": list(self.required_bom_fields),
            "disallowed_dnp_nets": list(self.disallowed_dnp_nets),
            "design_json": self.design_json,
            "placement_review": dict(self.placement_review),
            "design_intent": dict(self.design_intent),
            "dfm_rules": dict(self.dfm_rules),
        }


@dataclass(slots=True)
class WaiverEntry:
    """Auditable, optionally expiring waiver for a CI rule or constraint."""

    rule_id: str
    scope: str = "*"
    reason: str = ""
    approved_by: str = ""
    expires_on: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule_id": self.rule_id,
            "scope": self.scope,
            "reason": self.reason,
            "approved_by": self.approved_by,
            "expires_on": self.expires_on,
        }
        if self.created_at:
            out["created_at"] = self.created_at
        if self.updated_at:
            out["updated_at"] = self.updated_at
        return out


def _build_default_targets() -> dict[str, TargetConfig]:
    return {
        name: TargetConfig(
            name=name,
            stages=list(stages),
            description=DEFAULT_TARGET_DESCRIPTIONS.get(name, ""),
            coupled=name in ("physics-full", "tapeout-signoff"),
            include_return_path=name == "tapeout-signoff",
            include_impedance=name == "tapeout-signoff",
            write_visual_diff=name == "tapeout-signoff",
        )
        for name, stages in DEFAULT_TARGET_STAGES.items()
    }


@dataclass(slots=True)
class ProjectManifest:
    """Root declarative hardware CI/CD manifest (`eprjphys.yaml`)."""

    schema_version: str = MANIFEST_SCHEMA_VERSION
    project: ProjectConfig = field(default_factory=ProjectConfig)
    targets: dict[str, TargetConfig] = field(default_factory=_build_default_targets)
    gates: GatesConfig = field(default_factory=GatesConfig)
    constraints: ConstraintsConfig = field(default_factory=ConstraintsConfig)
    waivers: list[WaiverEntry] = field(default_factory=list)
    rules: dict[str, Any] = field(default_factory=dict)
    layout_limits: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "project": self.project.to_dict(),
            "targets": {name: cfg.to_dict() for name, cfg in self.targets.items()},
            "gates": self.gates.to_dict(),
            "constraints": self.constraints.to_dict(),
            "waivers": [w.to_dict() for w in self.waivers],
            "rules": dict(self.rules),
            "layout_limits": dict(self.layout_limits),
        }


def _opt_float(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Manifest field '{field_name}' must be a number or null.")
    fval = float(value)
    if not isfinite(fval):
        raise ValueError(f"Manifest field '{field_name}' must be a finite number or null.")
    return fval


def _opt_int(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Manifest field '{field_name}' must be an integer or null.")
    return int(value)


def _as_bool(value: Any, default: bool, field_name: str) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"Manifest field '{field_name}' must be a boolean.")
    return value


def _as_str_list(value: Any, default: list[str], field_name: str) -> list[str]:
    if value is None:
        return list(default)
    if not isinstance(value, list):
        raise ValueError(f"Manifest field '{field_name}' must be a list of strings.")
    return [str(item) for item in value]


def normalize_stage_ref(ref: str) -> str | None:
    """Map a stage reference (``native_drc``, ``S5:native_drc`` or ``S5``) to its name.

    Stage ordinals follow `VALID_STAGES` order (S0 integrity ... S6 netcheck).
    Returns ``None`` for unknown references.
    """
    text = str(ref).strip()
    if text in VALID_STAGES:
        return text
    head, _, tail = text.partition(":")
    if tail:
        return tail if tail in VALID_STAGES else None
    if len(head) >= 2 and head[0] in "sS" and head[1:].isdigit():
        idx = int(head[1:])
        if 0 <= idx < len(VALID_STAGES):
            return VALID_STAGES[idx]
    return None


def default_manifest(
    board_path: str | Path = "board.epro2",
    project_name: str = "",
) -> ProjectManifest:
    """Create a sane default `ProjectManifest` with built-in signoff targets."""
    board_str = str(board_path).replace("\\", "/")
    return ProjectManifest(
        schema_version=MANIFEST_SCHEMA_VERSION,
        project=ProjectConfig(
            name=project_name.strip() or Path(board_str).stem,
            board=board_str,
            backend="auto",
            intent=None,
            default_branch="main",
            protected_branches=["main", "release/*"],
        ),
        targets=_build_default_targets(),
        gates=GatesConfig(),
        constraints=ConstraintsConfig(
            forbidden_keepout_overlap=True,
            required_bom_fields=[],
        ),
        waivers=[],
    )


def parse_manifest_dict(raw: Mapping[str, Any]) -> ProjectManifest:
    """Parse a raw YAML/JSON mapping into a typed `ProjectManifest`."""
    if not isinstance(raw, Mapping):
        raise ValueError("Manifest root document must be a YAML mapping.")

    schema_version = str(raw.get("schema_version") or MANIFEST_SCHEMA_VERSION)

    proj_raw = raw.get("project")
    if proj_raw is None:
        proj_map: Mapping[str, Any] = {}
    elif isinstance(proj_raw, Mapping):
        proj_map = proj_raw
    else:
        raise ValueError("Manifest section 'project' must be a mapping.")

    project = ProjectConfig(
        name=str(proj_map.get("name", "hardware-project")),
        board=str(proj_map.get("board", "board.epro2")),
        backend=str(proj_map.get("backend", "auto")).strip().lower(),
        intent=(str(proj_map["intent"]) if proj_map.get("intent") is not None else None),
        default_branch=str(proj_map.get("default_branch", "main")),
        protected_branches=_as_str_list(
            proj_map.get("protected_branches"),
            ["main", "release/*"],
            "project.protected_branches",
        ),
    )

    targets = _build_default_targets()
    targets_raw = raw.get("targets")
    if targets_raw is not None:
        if not isinstance(targets_raw, Mapping):
            raise ValueError("Manifest section 'targets' must be a mapping.")
        for t_name, t_val in targets_raw.items():
            key = str(t_name)
            if isinstance(t_val, list):
                targets[key] = TargetConfig(
                    name=key,
                    stages=[str(s) for s in t_val],
                    coupled=key == "physics-full",
                    description=DEFAULT_TARGET_DESCRIPTIONS.get(key, ""),
                )
            elif isinstance(t_val, Mapping):
                stages_raw = t_val.get("stages")
                if stages_raw is None:
                    stages = list(DEFAULT_TARGET_STAGES.get(key, []))
                elif isinstance(stages_raw, list):
                    stages = [str(s) for s in stages_raw]
                else:
                    raise ValueError(f"targets.{key}.stages must be a list of stage names.")
                dx_val = _opt_float(t_val.get("dx_mm"), f"targets.{key}.dx_mm")
                targets[key] = TargetConfig(
                    name=key,
                    stages=stages,
                    description=str(
                        t_val.get("description", DEFAULT_TARGET_DESCRIPTIONS.get(key, ""))
                    ),
                    dx_mm=0.5 if dx_val is None else dx_val,
                    coupled=_as_bool(
                        t_val.get("coupled"),
                        key == "physics-full" or (stages_raw is None and key == "tapeout-signoff"),
                        f"targets.{key}.coupled",
                    ),
                    include_loop_gnd=_as_bool(
                        t_val.get("include_loop_gnd"),
                        False,
                        f"targets.{key}.include_loop_gnd",
                    ),
                    include_return_path=_as_bool(
                        t_val.get("include_return_path"),
                        stages_raw is not None or "physics" in stages,
                        f"targets.{key}.include_return_path",
                    ),
                    include_impedance=_as_bool(
                        t_val.get("include_impedance"),
                        stages_raw is not None or "physics" in stages,
                        f"targets.{key}.include_impedance",
                    ),
                    write_visual_diff=_as_bool(
                        t_val.get("write_visual_diff"),
                        key != "pr-fast" and (stages_raw is not None or "physics" in stages),
                        f"targets.{key}.write_visual_diff",
                    ),
                )
            else:
                raise ValueError(f"targets.{key} must be a mapping or stage list.")

    # Upgrade older generated profiles without changing custom target names.
    physical = targets["physics-full"]
    if "physics" not in physical.stages:
        stages = physical.stages
        if stages == ["semantic_diff", "constraints"]:
            physical.coupled = True
            if "无需物理求解" in physical.description:
                physical.description = DEFAULT_TARGET_DESCRIPTIONS["physics-full"]
        index = stages.index("constraints") if "constraints" in stages else len(stages)
        stages.insert(index, "physics")

    gates_raw = raw.get("gates")
    if gates_raw is None:
        g_map: Mapping[str, Any] = {}
    elif isinstance(gates_raw, Mapping):
        g_map = gates_raw
    else:
        raise ValueError("Manifest section 'gates' must be a mapping.")

    default_gates = GatesConfig()
    gates = GatesConfig(
        max_critical_ecn=(
            _opt_int(g_map["max_critical_ecn"], "gates.max_critical_ecn")
            if "max_critical_ecn" in g_map
            else default_gates.max_critical_ecn
        ),
        max_high_ecn=(
            _opt_int(g_map["max_high_ecn"], "gates.max_high_ecn")
            if "max_high_ecn" in g_map
            else default_gates.max_high_ecn
        ),
        min_pdn_worst_z_margin_db=_opt_float(
            g_map.get("min_pdn_worst_z_margin_db"), "gates.min_pdn_worst_z_margin_db"
        ),
        max_pdn_transient_undershoot_mv=_opt_float(
            g_map.get("max_pdn_transient_undershoot_mv"), "gates.max_pdn_transient_undershoot_mv"
        ),
        min_switcher_victim_margin_pct=_opt_float(
            g_map.get("min_switcher_victim_margin_pct"), "gates.min_switcher_victim_margin_pct"
        ),
        min_tolerance_stack_worst_margin_mv=_opt_float(
            g_map.get("min_tolerance_stack_worst_margin_mv"),
            "gates.min_tolerance_stack_worst_margin_mv",
        ),
        max_ir_drop_mv=(
            _opt_float(g_map["max_ir_drop_mv"], "gates.max_ir_drop_mv")
            if "max_ir_drop_mv" in g_map
            else default_gates.max_ir_drop_mv
        ),
        max_ir_drop_regression_pct=(
            _opt_float(g_map["max_ir_drop_regression_pct"], "gates.max_ir_drop_regression_pct")
            if "max_ir_drop_regression_pct" in g_map
            else default_gates.max_ir_drop_regression_pct
        ),
        max_ir_drop_regression_mv=(
            _opt_float(g_map["max_ir_drop_regression_mv"], "gates.max_ir_drop_regression_mv")
            if "max_ir_drop_regression_mv" in g_map
            else default_gates.max_ir_drop_regression_mv
        ),
        max_return_split_increase=(
            _opt_int(g_map["max_return_split_increase"], "gates.max_return_split_increase")
            if "max_return_split_increase" in g_map
            else default_gates.max_return_split_increase
        ),
        worst_lane_insertion_loss_db=_opt_float(
            g_map.get("worst_lane_insertion_loss_db"), "gates.worst_lane_insertion_loss_db"
        ),
        min_lane_eye_height_mv=_opt_float(
            g_map.get("min_lane_eye_height_mv"), "gates.min_lane_eye_height_mv"
        ),
        max_lane_scd21_db=_opt_float(g_map.get("max_lane_scd21_db"), "gates.max_lane_scd21_db"),
        max_lane_sdc21_db=_opt_float(g_map.get("max_lane_sdc21_db"), "gates.max_lane_sdc21_db"),
        min_lane_sdd21_db=_opt_float(g_map.get("min_lane_sdd21_db"), "gates.min_lane_sdd21_db"),
        max_lane_sdd11_db=_opt_float(g_map.get("max_lane_sdd11_db"), "gates.max_lane_sdd11_db"),
        min_lane_pda_height_mv=_opt_float(
            g_map.get("min_lane_pda_height_mv"), "gates.min_lane_pda_height_mv"
        ),
        max_layout_findings=_opt_int(g_map.get("max_layout_findings"), "gates.max_layout_findings"),
        min_lane_pda_width_ui=_opt_float(
            g_map.get("min_lane_pda_width_ui"), "gates.min_lane_pda_width_ui"
        ),
        max_next_pct=_opt_float(g_map.get("max_next_pct"), "gates.max_next_pct"),
        max_fext_pct=_opt_float(g_map.get("max_fext_pct"), "gates.max_fext_pct"),
        fab_band_violations_count=_opt_float(
            g_map.get("fab_band_violations_count"), "gates.fab_band_violations_count"
        ),
        worst_ic_pdn_ratio=_opt_float(g_map.get("worst_ic_pdn_ratio"), "gates.worst_ic_pdn_ratio"),
        max_impedance_violations=(
            _opt_int(g_map["max_impedance_violations"], "gates.max_impedance_violations")
            if "max_impedance_violations" in g_map
            else default_gates.max_impedance_violations
        ),
        max_temp_rise_c=(
            _opt_float(g_map["max_temp_rise_c"], "gates.max_temp_rise_c")
            if "max_temp_rise_c" in g_map
            else default_gates.max_temp_rise_c
        ),
        fail_on_parse_warnings=_as_bool(
            g_map.get("fail_on_parse_warnings"),
            default_gates.fail_on_parse_warnings,
            "gates.fail_on_parse_warnings",
        ),
        fail_on_expired_waivers=_as_bool(
            g_map.get("fail_on_expired_waivers"),
            default_gates.fail_on_expired_waivers,
            "gates.fail_on_expired_waivers",
        ),
        required_stages=(
            _as_str_list(g_map.get("required_stages"), [], "gates.required_stages")
            if g_map.get("required_stages") is not None
            else None
        ),
        enable_padcheck=_as_bool(
            g_map.get("enable_padcheck"),
            default_gates.enable_padcheck,
            "gates.enable_padcheck",
        ),
        max_padcheck_errors=(
            _opt_int(g_map["max_padcheck_errors"], "gates.max_padcheck_errors")
            if "max_padcheck_errors" in g_map
            else default_gates.max_padcheck_errors
        ),
        enable_dfm_precheck=_as_bool(
            g_map.get("enable_dfm_precheck"),
            default_gates.enable_dfm_precheck,
            "gates.enable_dfm_precheck",
        ),
        min_dfm_score=(
            _opt_int(g_map["min_dfm_score"], "gates.min_dfm_score")
            if "min_dfm_score" in g_map
            else default_gates.min_dfm_score
        ),
        enable_3d_collision=_as_bool(
            g_map.get("enable_3d_collision"),
            default_gates.enable_3d_collision,
            "gates.enable_3d_collision",
        ),
        strict_3d_models=_as_bool(
            g_map.get("strict_3d_models"),
            default_gates.strict_3d_models,
            "gates.strict_3d_models",
        ),
    )

    c_raw = raw.get("constraints")
    if c_raw is None:
        c_map: Mapping[str, Any] = {}
    elif isinstance(c_raw, Mapping):
        c_map = c_raw
    else:
        raise ValueError("Manifest section 'constraints' must be a mapping.")

    size_raw = c_map.get("board_size_max_mm")
    if size_raw is None:
        board_size = BoardSizeMaxConfig()
    elif isinstance(size_raw, Mapping):
        board_size = BoardSizeMaxConfig(
            width=_opt_float(size_raw.get("width"), "constraints.board_size_max_mm.width"),
            height=_opt_float(size_raw.get("height"), "constraints.board_size_max_mm.height"),
        )
    else:
        raise ValueError("constraints.board_size_max_mm must be a mapping.")

    tw_raw = c_map.get("min_trace_width_mm")
    if tw_raw is None:
        min_tw = MinTraceWidthConfig()
    elif isinstance(tw_raw, (int, float)) and not isinstance(tw_raw, bool):
        min_tw = MinTraceWidthConfig(default=float(tw_raw), by_net={})
    elif isinstance(tw_raw, Mapping):
        by_net_raw = tw_raw.get("by_net") or {}
        if not isinstance(by_net_raw, Mapping):
            raise ValueError("constraints.min_trace_width_mm.by_net must be a mapping.")
        by_net: dict[str, float] = {}
        for net_k, net_v in by_net_raw.items():
            val = _opt_float(net_v, f"constraints.min_trace_width_mm.by_net.{net_k}")
            if val is not None:
                by_net[str(net_k)] = val
        min_tw = MinTraceWidthConfig(
            default=_opt_float(tw_raw.get("default"), "constraints.min_trace_width_mm.default"),
            by_net=by_net,
        )
    else:
        raise ValueError("constraints.min_trace_width_mm must be a mapping or number.")

    vias_raw = c_map.get("min_via_count_per_net") or {}
    if not isinstance(vias_raw, Mapping):
        raise ValueError("constraints.min_via_count_per_net must be a mapping.")
    min_vias: dict[str, int] = {}
    for net_k, count_v in vias_raw.items():
        iv = _opt_int(count_v, f"constraints.min_via_count_per_net.{net_k}")
        if iv is not None:
            min_vias[str(net_k)] = iv

    design_json_raw = c_map.get("design_json")
    if design_json_raw is None:
        design_json: str | None = None
    elif isinstance(design_json_raw, str):
        design_json = design_json_raw.strip() or None
    else:
        raise ValueError("constraints.design_json must be a string or null.")

    def _opt_mapping(key: str) -> dict[str, Any]:
        val = c_map.get(key)
        if val is None:
            return {}
        if not isinstance(val, Mapping):
            raise ValueError(f"constraints.{key} must be a mapping.")
        return {str(k): v for k, v in val.items()}

    constraints = ConstraintsConfig(
        board_size_max_mm=board_size,
        edge_clearance_mm=_opt_float(
            c_map.get("edge_clearance_mm"), "constraints.edge_clearance_mm"
        ),
        min_trace_width_mm=min_tw,
        min_via_count_per_net=min_vias,
        forbidden_keepout_overlap=_as_bool(
            c_map.get("forbidden_keepout_overlap"),
            True,
            "constraints.forbidden_keepout_overlap",
        ),
        required_bom_fields=_as_str_list(
            c_map.get("required_bom_fields"), [], "constraints.required_bom_fields"
        ),
        disallowed_dnp_nets=_as_str_list(
            c_map.get("disallowed_dnp_nets"), [], "constraints.disallowed_dnp_nets"
        ),
        design_json=design_json,
        placement_review=_opt_mapping("placement_review"),
        design_intent=_opt_mapping("design_intent"),
        dfm_rules=_opt_mapping("dfm_rules"),
    )

    waivers_raw = raw.get("waivers") or []
    if not isinstance(waivers_raw, list):
        raise ValueError("Manifest section 'waivers' must be a list.")
    def _opt_iso_str(val: Any) -> str | None:
        if val is None:
            return None
        if isinstance(val, (datetime, date)):
            return val.isoformat()
        text = str(val).strip()
        return text or None

    waivers: list[WaiverEntry] = []
    for idx, item in enumerate(waivers_raw):
        if not isinstance(item, Mapping):
            raise ValueError(f"waivers[{idx}] must be a mapping.")
        expires_str = _opt_iso_str(item.get("expires_on"))
        waivers.append(
            WaiverEntry(
                rule_id=str(item.get("rule_id", "")).strip(),
                scope=str(item.get("scope", "*")).strip() or "*",
                reason=str(item.get("reason", "")).strip(),
                approved_by=str(item.get("approved_by", "")).strip(),
                expires_on=expires_str,
                created_at=_opt_iso_str(item.get("created_at")),
                updated_at=_opt_iso_str(item.get("updated_at")),
            )
        )

    rules_raw = raw.get("rules")
    if rules_raw is None:
        rules: dict[str, Any] = {}
    elif isinstance(rules_raw, Mapping):
        rules = {str(k): v for k, v in rules_raw.items()}
    else:
        raise ValueError("Manifest section 'rules' must be a mapping.")

    layout_limits_raw = raw.get("layout_limits")
    if layout_limits_raw is None:
        layout_limits: dict[str, Any] = {}
    elif isinstance(layout_limits_raw, Mapping):
        layout_limits = {str(k): v for k, v in layout_limits_raw.items()}
    else:
        raise ValueError("Manifest section 'layout_limits' must be a mapping.")

    return ProjectManifest(
        schema_version=schema_version,
        project=project,
        targets=targets,
        gates=gates,
        constraints=constraints,
        waivers=waivers,
        rules=rules,
        layout_limits=layout_limits,
    )


def load_manifest(path: str | Path) -> ProjectManifest:
    """Load and parse an `eprjphys.yaml` manifest file from disk."""
    manifest_file = Path(path)
    if not manifest_file.is_file():
        raise FileNotFoundError(f"Manifest file not found: {manifest_file}")
    text = manifest_file.read_text(encoding="utf-8")
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in manifest '{manifest_file.name}': {exc}") from exc
    if loaded is None:
        raise ValueError(f"Manifest '{manifest_file.name}' is empty.")
    if not isinstance(loaded, Mapping):
        raise ValueError(f"Manifest '{manifest_file.name}' root must be a YAML mapping.")
    return parse_manifest_dict(loaded)


def validate_manifest(manifest: ProjectManifest) -> list[str]:
    """Validate a `ProjectManifest` and return a deterministic list of error strings."""
    errors: list[str] = []

    if manifest.schema_version != MANIFEST_SCHEMA_VERSION:
        errors.append(
            f"Unsupported schema_version '{manifest.schema_version}'; "
            f"expected '{MANIFEST_SCHEMA_VERSION}'."
        )

    if not manifest.project.name.strip():
        errors.append("project.name must be a non-empty string.")
    if not manifest.project.board.strip():
        errors.append("project.board must be a non-empty string.")
    if manifest.project.backend not in VALID_BACKENDS:
        errors.append(
            "project.backend must be auto or jlc."
        )
    if not manifest.project.default_branch.strip():
        errors.append("project.default_branch must be a non-empty string.")

    if not manifest.targets:
        errors.append("targets must define at least one signoff profile.")
    else:
        for t_name, t_cfg in sorted(manifest.targets.items()):
            if not t_cfg.stages:
                errors.append(f"targets.{t_name}.stages must be non-empty.")
            for stage in t_cfg.stages:
                if stage not in VALID_STAGES:
                    errors.append(
                        f"targets.{t_name} references unknown stage '{stage}' "
                        f"(valid: {VALID_STAGES})."
                    )
            if not isfinite(t_cfg.dx_mm) or t_cfg.dx_mm <= 0.0:
                errors.append(f"targets.{t_name}.dx_mm must be finite and > 0 (got {t_cfg.dx_mm}).")

    non_neg_gates: tuple[tuple[str, int | float | None], ...] = (
        ("gates.max_critical_ecn", manifest.gates.max_critical_ecn),
        ("gates.max_high_ecn", manifest.gates.max_high_ecn),
        ("gates.max_ir_drop_mv", manifest.gates.max_ir_drop_mv),
        ("gates.max_ir_drop_regression_pct", manifest.gates.max_ir_drop_regression_pct),
        ("gates.max_ir_drop_regression_mv", manifest.gates.max_ir_drop_regression_mv),
        ("gates.max_return_split_increase", manifest.gates.max_return_split_increase),
        ("gates.max_impedance_violations", manifest.gates.max_impedance_violations),
        ("gates.max_layout_findings", manifest.gates.max_layout_findings),
        ("gates.max_padcheck_errors", manifest.gates.max_padcheck_errors),
        ("gates.max_temp_rise_c", manifest.gates.max_temp_rise_c),
        ("gates.min_lane_pda_height_mv", manifest.gates.min_lane_pda_height_mv),
    )
    for field_name, val in non_neg_gates:
        if val is not None and (not isfinite(val) or val < 0):
            errors.append(f"{field_name} must be finite and >= 0 (got {val}).")

    if manifest.gates.min_dfm_score is not None and not (0 <= manifest.gates.min_dfm_score <= 100):
        errors.append(
            f"gates.min_dfm_score must be between 0 and 100 (got {manifest.gates.min_dfm_score})."
        )

    for name, value in manifest.gates.to_dict().items():
        if "_lane_" in name and value is not None and not isfinite(value):
            errors.append(f"gates.{name} must be finite.")
    width = manifest.gates.min_lane_pda_width_ui
    if width is not None and not 0 <= width <= 1:
        errors.append("gates.min_lane_pda_width_ui must be between 0 and 1.")

    for ref in manifest.gates.required_stages or []:
        if normalize_stage_ref(ref) is None:
            errors.append(
                f"gates.required_stages references unknown stage '{ref}' "
                f"(valid: {VALID_STAGES} or ids S0..S{len(VALID_STAGES) - 1})."
            )

    size = manifest.constraints.board_size_max_mm
    if size.width is not None and (not isfinite(size.width) or size.width <= 0.0):
        errors.append(f"constraints.board_size_max_mm.width must be > 0 (got {size.width}).")
    if size.height is not None and (not isfinite(size.height) or size.height <= 0.0):
        errors.append(f"constraints.board_size_max_mm.height must be > 0 (got {size.height}).")

    if manifest.constraints.edge_clearance_mm is not None and (
        not isfinite(manifest.constraints.edge_clearance_mm)
        or manifest.constraints.edge_clearance_mm < 0.0
    ):
        errors.append(
            "constraints.edge_clearance_mm must be >= 0 "
            f"(got {manifest.constraints.edge_clearance_mm})."
        )

    tw = manifest.constraints.min_trace_width_mm
    if tw.default is not None and (not isfinite(tw.default) or tw.default <= 0.0):
        errors.append(f"constraints.min_trace_width_mm.default must be > 0 (got {tw.default}).")
    for net_name, width_val in sorted(tw.by_net.items()):
        if not isfinite(width_val) or width_val <= 0.0:
            errors.append(
                f"constraints.min_trace_width_mm.by_net.{net_name} must be > 0 (got {width_val})."
            )

    for net_name, via_min in sorted(manifest.constraints.min_via_count_per_net.items()):
        if via_min < 0:
            errors.append(
                f"constraints.min_via_count_per_net.{net_name} must be >= 0 (got {via_min})."
            )

    for idx, field_item in enumerate(manifest.constraints.required_bom_fields):
        if not field_item.strip():
            errors.append(f"constraints.required_bom_fields[{idx}] must be non-empty.")

    if (
        manifest.constraints.design_json is not None
        and not str(manifest.constraints.design_json).strip()
    ):
        errors.append("constraints.design_json must be a non-empty string or null.")
    for map_field in ("placement_review", "design_intent", "dfm_rules"):
        if not isinstance(getattr(manifest.constraints, map_field), Mapping):
            errors.append(f"constraints.{map_field} must be a mapping.")

    for idx, waiver in enumerate(manifest.waivers):
        if not waiver.rule_id.strip():
            errors.append(f"waivers[{idx}].rule_id must be non-empty.")
        if not waiver.scope.strip():
            errors.append(f"waivers[{idx}].scope must be non-empty.")
        if not waiver.reason.strip():
            errors.append(f"waivers[{idx}].reason must be non-empty.")
        if waiver.expires_on is not None:
            try:
                date.fromisoformat(waiver.expires_on)
            except ValueError:
                errors.append(
                    f"waivers[{idx}].expires_on '{waiver.expires_on}' must be YYYY-MM-DD."
                )

    if not isinstance(manifest.rules, Mapping):
        errors.append("rules must be a mapping.")
    else:
        for r_key, r_val in sorted(manifest.rules.items()):
            if not str(r_key).strip():
                errors.append("rules keys must be non-empty strings.")
            elif isinstance(r_val, float) and not isfinite(r_val):
                errors.append(f"rules.{r_key} must be finite.")

    if not isinstance(manifest.layout_limits, Mapping):
        errors.append("layout_limits must be a mapping.")
    else:
        for l_key, l_val in sorted(manifest.layout_limits.items()):
            if not str(l_key).strip():
                errors.append("layout_limits keys must be non-empty strings.")
                continue
            if l_val is None or isinstance(l_val, bool):
                continue
            if isinstance(l_val, (int, float)):
                if not isfinite(float(l_val)) or float(l_val) < 0.0:
                    errors.append(f"layout_limits.{l_key} must be a finite number >= 0.")
            elif isinstance(l_val, Mapping):
                if "enabled" in l_val and not isinstance(l_val["enabled"], bool):
                    errors.append(f"layout_limits.{l_key}.enabled must be a boolean.")
                if "value" in l_val and l_val["value"] is not None:
                    v = l_val["value"]
                    if (
                        isinstance(v, bool)
                        or not isinstance(v, (int, float))
                        or not isfinite(float(v))
                        or float(v) < 0.0
                    ):
                        errors.append(
                            f"layout_limits.{l_key}.value must be a finite number >= 0 or null."
                        )
            else:
                errors.append(
                    f"layout_limits.{l_key} must be a number, boolean, or mapping."
                )

    return errors


def dump_manifest_yaml(manifest: ProjectManifest) -> str:
    """Serialize a `ProjectManifest` to clean, round-trip-safe YAML."""
    targets_doc: dict[str, dict[str, Any]] = {}
    for t_name, t_cfg in manifest.targets.items():
        targets_doc[str(t_name)] = {
            "description": t_cfg.description,
            "stages": list(t_cfg.stages),
            "dx_mm": float(t_cfg.dx_mm),
            "coupled": bool(t_cfg.coupled),
            "include_return_path": bool(t_cfg.include_return_path),
            "include_impedance": bool(t_cfg.include_impedance),
            "write_visual_diff": bool(t_cfg.write_visual_diff),
        }

    doc: dict[str, Any] = {
        "schema_version": manifest.schema_version,
        "project": manifest.project.to_dict(),
        "targets": targets_doc,
        "gates": manifest.gates.to_dict(),
        "constraints": manifest.constraints.to_dict(),
        "waivers": [w.to_dict() for w in manifest.waivers],
    }
    if manifest.rules:
        doc["rules"] = dict(manifest.rules)
    if manifest.layout_limits:
        doc["layout_limits"] = dict(manifest.layout_limits)

    return yaml.safe_dump(
        doc,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


def save_manifest(
    path: str | Path,
    manifest: ProjectManifest,
    *,
    raw_yaml: str | None = None,
) -> str:
    """Validate and atomically save `eprjphys.yaml` to *path*.

    When *raw_yaml* is supplied, it is parsed and validated strictly before being
    written verbatim so user comments and formatting are preserved.
    """
    if raw_yaml is not None:
        try:
            loaded = yaml.safe_load(raw_yaml)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML: {exc}") from exc
        if loaded is None or not isinstance(loaded, Mapping):
            raise ValueError("Manifest root document must be a non-empty YAML mapping.")
        parsed = parse_manifest_dict(loaded)
        errors = validate_manifest(parsed)
        if errors:
            raise ValueError("; ".join(errors))
        text = raw_yaml if raw_yaml.endswith("\n") else raw_yaml + "\n"
    else:
        errors = validate_manifest(manifest)
        if errors:
            raise ValueError("; ".join(errors))
        text = dump_manifest_yaml(manifest)

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        for delay in (0.02, 0.05, 0.1, 0.2):
            try:
                os.replace(tmp_path, target)
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in {5, 32}:
                    raise
                time.sleep(delay)
        else:
            os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return text


def generate_starter_manifest(
    board_path: str = "board.epro2",
    project_name: str = "",
) -> str:
    """Render a clean, commented starter `eprjphys.yaml` document."""
    safe_board = board_path.replace("\\", "/")
    target_yaml = ""
    for name, cfg in _build_default_targets().items():
        target_yaml += f"  {name}:\n    description: {cfg.description}\n    stages:\n"
        target_yaml += "".join(f"      - {stage}\n" for stage in cfg.stages)
        target_yaml += f"    dx_mm: {cfg.dx_mm}\n"
        for key in ("coupled", "include_return_path", "include_impedance", "write_visual_diff"):
            target_yaml += f"    {key}: {str(getattr(cfg, key)).lower()}\n"
    safe_name = project_name.strip() or Path(safe_board).stem
    return (
        f"# EprjPhys Declarative Hardware CI/CD Manifest\n"
        f"schema_version: {MANIFEST_SCHEMA_VERSION}\n\n"
        f"project:\n"
        f"  name: {json.dumps(safe_name, ensure_ascii=False)}\n"
        f"  board: {json.dumps(safe_board, ensure_ascii=False)}\n"
        f"  backend: auto  # auto | jlc\n"
        f"  intent: null   # optional path to power_intent.yaml\n"
        f"  default_branch: main\n"
        f"  protected_branches:\n"
        f"    - main\n"
        f"    - \"release/*\"\n\n"
        f"targets:\n"
        f"{target_yaml}\n"
        f"gates:\n"
        f"  max_critical_ecn: 0\n"
        f"  max_high_ecn: null\n"
        f"  max_ir_drop_mv: null\n"
        f"  max_ir_drop_regression_pct: 5.0\n"
        f"  max_ir_drop_regression_mv: 10.0\n"
        f"  max_return_split_increase: 0\n"
        f"  max_impedance_violations: null\n"
        f"  max_temp_rise_c: null\n"
        f"  fail_on_parse_warnings: false\n"
        f"  fail_on_expired_waivers: true\n\n"
        f"constraints:\n"
        f"  board_size_max_mm:\n"
        f"    width: null\n"
        f"    height: null\n"
        f"  edge_clearance_mm: 0.3\n"
        f"  min_trace_width_mm:\n"
        f"    default: 0.127\n"
        f"    by_net: {{}}\n"
        f"  min_via_count_per_net: {{}}\n"
        f"  forbidden_keepout_overlap: true\n"
        f"  required_bom_fields:\n"
        f"    - value\n"
        f"    - footprint\n"
        f"  disallowed_dnp_nets: []\n\n"
        f"waivers: []\n"
    )


def _github_workflow_template(manifest_path: str, target: str) -> str:
    return (
        "name: EprjPhys Hardware CI\n\n"
        "on:\n"
        "  pull_request:\n"
        "  push:\n"
        "    branches:\n"
        "      - main\n\n"
        "permissions:\n"
        "  contents: read\n\n"
        "concurrency:\n"
        "  group: ${{ github.workflow }}-${{ github.ref }}\n"
        "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n\n"
        "jobs:\n"
        "  hardware-signoff:\n"
        "    runs-on: ubuntu-latest\n"
        "    permissions:\n"
        "      contents: read\n"
        "      security-events: write\n"
        "      pull-requests: write\n"
        "    steps:\n"
        "      - name: Checkout repository\n"
        "        uses: actions/checkout@v4\n"
        "        with:\n"
        "          fetch-depth: 0\n\n"
        "      - name: Set up Python\n"
        "        uses: actions/setup-python@v5\n"
        "        with:\n"
        '          python-version: "3.11"\n'
        "          cache: pip\n\n"
        "      - name: Install EprjPhys\n"
        "        run: pip install -e .\n\n"
        "      - name: Run EprjPhys Hardware CI\n"
        "        id: eprjphys_ci\n"
        "        continue-on-error: true\n"
        "        run: |\n"
        "          set +e\n"
        f"          eprjphys ci run --manifest {manifest_path} --target {target} \\\n"
        "            --out-dir ci-artifacts --visual-diff\n"
        "          code=$?\n"
        '          echo "exit_code=$code" >> "$GITHUB_OUTPUT"\n'
        "          exit 0\n\n"
        "      - name: Upload SARIF 2.1.0 to GitHub Code Scanning\n"
        "        if: always() && hashFiles('ci-artifacts/ci-report.sarif.json') != ''\n"
        "        uses: github/codeql-action/upload-sarif@v3\n"
        "        with:\n"
        "          sarif_file: ci-artifacts/ci-report.sarif.json\n\n"
        "      - name: Upload Hardware CI Artifacts\n"
        "        if: always()\n"
        "        uses: actions/upload-artifact@v4\n"
        "        with:\n"
        "          name: eprjphys-ci-artifacts\n"
        "          path: ci-artifacts/\n\n"
        "      - name: Publish Sticky PR Comment\n"
        "        if: github.event_name == 'pull_request' && "
        "hashFiles('ci-artifacts/pr-comment.md') != ''\n"
        "        uses: actions/github-script@v7\n"
        "        with:\n"
        "          script: |\n"
        "            const fs = require('fs');\n"
        "            const body = fs.readFileSync('ci-artifacts/pr-comment.md', 'utf8');\n"
        "            const marker = '<!-- eprjphys-ci-report -->';\n"
        "            const { data: comments } = await github.rest.issues.listComments({\n"
        "              owner: context.repo.owner,\n"
        "              repo: context.repo.repo,\n"
        "              issue_number: context.issue.number,\n"
        "            });\n"
        "            const existing = comments.find((c) => c.body && c.body.includes(marker));\n"
        "            if (existing) {\n"
        "              await github.rest.issues.updateComment({\n"
        "                owner: context.repo.owner,\n"
        "                repo: context.repo.repo,\n"
        "                comment_id: existing.id,\n"
        "                body,\n"
        "              });\n"
        "            } else {\n"
        "              await github.rest.issues.createComment({\n"
        "                owner: context.repo.owner,\n"
        "                repo: context.repo.repo,\n"
        "                issue_number: context.issue.number,\n"
        "                body,\n"
        "              });\n"
        "            }\n\n"
        "      - name: Enforce Hardware CI Gate Exit Code\n"
        "        if: steps.eprjphys_ci.outputs.exit_code != '0'\n"
        "        env:\n"
        "          CI_EXIT_CODE: ${{ steps.eprjphys_ci.outputs.exit_code }}\n"
        '        run: exit "${CI_EXIT_CODE:-1}"\n'
    )


def _woodpecker_workflow_template(manifest_path: str, target: str) -> str:
    return (
        "when:\n"
        "  - event: pull_request\n"
        "  - event: push\n"
        "    branch: main\n\n"
        "steps:\n"
        "  - name: hardware-signoff\n"
        "    image: python:3.11-slim\n"
        "    commands:\n"
        "      - pip install -e .\n"
        f"      - eprjphys ci run --manifest {manifest_path} --target {target} "
        "--out-dir ci-artifacts --visual-diff\n"
    )


def _gitea_workflow_template(manifest_path: str, target: str) -> str:
    return (
        "name: EprjPhys Hardware CI\n\n"
        "on:\n"
        "  pull_request:\n"
        "  push:\n"
        "    branches:\n"
        "      - main\n\n"
        "jobs:\n"
        "  hardware-signoff:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - name: Checkout repository\n"
        "        uses: actions/checkout@v4\n\n"
        "      - name: Set up Python\n"
        "        uses: actions/setup-python@v5\n"
        "        with:\n"
        '          python-version: "3.11"\n'
        "          cache: pip\n\n"
        "      - name: Install EprjPhys\n"
        "        run: pip install -e .\n\n"
        "      - name: Run EprjPhys Hardware Pre-check\n"
        "        run: |\n"
        f"          eprjphys ci run --manifest {manifest_path} --target {target} \\\n"
        "            --out-dir ci-artifacts --visual-diff\n\n"
        "      - name: Upload Hardware CI Artifacts\n"
        "        if: always()\n"
        "        uses: actions/upload-artifact@v4\n"
        "        with:\n"
        "          name: eprjphys-ci-artifacts\n"
        "          path: ci-artifacts/\n"
    )


def generate_ci_workflow_templates(
    provider: str = "github",
    *,
    manifest_path: str = "eprjphys.yaml",
    target: str = "physics-full",
) -> dict[str, str]:
    """Generate CI workflow YAML templates for `github`, `woodpecker`, `gitea`, or `all`."""
    norm = provider.strip().lower()
    raw_manifest = manifest_path.replace("\\", "/").strip()
    raw_target = target.strip() or "physics-full"
    for label, val in (("manifest_path", raw_manifest), ("target", raw_target)):
        if not val or any(ch in val for ch in ("\r", "\n", "\x00")) or val.startswith("-"):
            raise ValueError(f"Invalid CI workflow {label}: {val!r}")
    clean_manifest = shlex.quote(raw_manifest)
    clean_target = shlex.quote(raw_target)

    mapping: dict[str, tuple[str, str]] = {
        "github": (
            ".github/workflows/eprjphys-ci.yml",
            _github_workflow_template(clean_manifest, clean_target),
        ),
        "woodpecker": (
            ".woodpecker.yml",
            _woodpecker_workflow_template(clean_manifest, clean_target),
        ),
        "gitea": (
            ".gitea/workflows/eprjphys-ci.yml",
            _gitea_workflow_template(clean_manifest, clean_target),
        ),
    }

    if norm == "all":
        return {rel_path: content for rel_path, content in mapping.values()}
    if norm not in mapping:
        raise ValueError(
            f"Unsupported CI provider '{provider}'. Expected one of: "
            "'github', 'woodpecker', 'gitea', 'all'."
        )
    rel_path, content = mapping[norm]
    return {rel_path: content}


__all__ = [
    "BoardSizeMaxConfig",
    "ConstraintsConfig",
    "DEFAULT_TARGET_DESCRIPTIONS",
    "DEFAULT_TARGET_STAGES",
    "GatesConfig",
    "MANIFEST_SCHEMA_VERSION",
    "MinTraceWidthConfig",
    "ProjectConfig",
    "ProjectManifest",
    "TargetConfig",
    "VALID_BACKENDS",
    "VALID_STAGES",
    "WaiverEntry",
    "default_manifest",
    "dump_manifest_yaml",
    "generate_ci_workflow_templates",
    "generate_starter_manifest",
    "load_manifest",
    "normalize_stage_ref",
    "parse_manifest_dict",
    "save_manifest",
    "validate_manifest",
]
