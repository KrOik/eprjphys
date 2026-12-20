"""Pydantic v2 request and response schemas for the `workbench` domain (12 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field

from eprjphys.mcp.schemas.common import (
    McpOutputModel,
    McpRequestModel,
    ResponseDetail,
    TargetRoutingMixin,
)

WorkbenchWorkspaceName = Literal["physics", "review", "signoff", "versions", "analytics"]
MeanderMode = Literal["intra_pair_bump", "coupled_meander", "single_net"]
CornerStyle = Literal["arc", "45deg"]
AnchorNodeKind = Literal["portal", "junction", "via_pair"]
SpanRole = Literal["trunk", "branch", "fanout"]
AnchorMatchScope = Literal["path_cumulative", "per_span"]


class WorkbenchPeersRequest(McpRequestModel):
    """Input schema for `eprjphys_workbench_peers`."""

    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class WorkbenchPeersResponse(McpOutputModel):
    """Structured output for `eprjphys_workbench_peers`."""

    ok: bool = True
    bridge_attached: bool = True
    peers: list[dict[str, Any]] = Field(default_factory=list)
    cached_boards: list[dict[str, Any]] = Field(default_factory=list)
    connection_status: str | None = None
    next_step: str | None = None


class WorkbenchLivePanelRequest(TargetRoutingMixin):
    """Input schema for live panel inspection tools (`current`, `native`)."""

    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="Optional expected JLC EDA project UUID on the target panel.",
    )


class WorkbenchPanelActionResponse(McpOutputModel):
    """Generic structured response returned by live JLC EDA panel commands."""

    ok: bool = True


class WorkbenchMirrorRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_workbench_mirror`."""

    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="JLC EDA project UUID (required when importing `gateway_export`).",
    )
    document_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="JLC EDA PCB document UUID (required when importing `gateway_export`).",
    )
    gateway_export: str | None = Field(
        default=None,
        min_length=1,
        description="Absolute path to a local single-PCB `.epro2` export when offline.",
    )


class WorkbenchDirectoryResponse(McpOutputModel):
    """Structured output for `eprjphys_workbench_mirror` and `eprjphys_workbench_directory`."""

    ok: bool = True
    board_token: str | None = None
    document_uuid: str | None = None
    project_uuid: str | None = None
    filename: str | None = None
    geometry_hash: str | None = None
    board_path: str | None = None
    repo_root: str | None = None
    board_ref: str | None = None
    status: dict[str, Any] | None = None


class WorkbenchSavedBoardRequest(McpRequestModel):
    """Resolve the synchronized board by short handle, vault token, or project/document."""

    board_ref: str | None = Field(
        default=None, min_length=1, description="Short board handle returned by workbench_mirror."
    )

    board_token: str | None = Field(
        default=None,
        min_length=1,
        description="Synchronized vault board token.",
    )
    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="JLC EDA project UUID (pair with `document_uuid` when `board_token` omitted).",
    )
    document_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="JLC EDA PCB document UUID (pair with `project_uuid`).",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class WorkbenchActivityRequest(WorkbenchSavedBoardRequest):
    """Input schema for `eprjphys_workbench_activity`."""

    cursor: str | None = Field(
        default=None,
        description="Opaque continuation cursor from a previous `nextCursor`.",
    )
    offset: int | None = Field(
        default=None,
        ge=0,
        description="0-based item offset when `cursor` is omitted.",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Maximum number of analysis history records to return (1..100).",
    )


class WorkbenchActivityResponse(McpOutputModel):
    """Structured output for `eprjphys_workbench_activity`."""

    ok: bool = True
    board_token: str | None = None
    document_uuid: str | None = None
    project_uuid: str | None = None
    filename: str | None = None
    geometry_hash: str | None = None
    scope: str = "cached_board"
    total: int = 0
    offset: int = 0
    limit: int = 20
    has_more: bool = False
    items: list[dict[str, Any]] = Field(default_factory=list)
    next_cursor: str | None = Field(default=None, alias="nextCursor")


class WorkbenchZoomRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_workbench_zoom`."""

    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="Optional expected JLC EDA project UUID on the target panel.",
    )
    x_mm: float = Field(description="Target X coordinate in millimeters on the PCB canvas.")
    y_mm: float = Field(description="Target Y coordinate in millimeters on the PCB canvas.")


class WorkbenchFocusRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_workbench_focus`."""

    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="Optional expected JLC EDA project UUID on the target panel.",
    )
    workspace: WorkbenchWorkspaceName = Field(
        description=(
            "Panel workspace tab to focus ('physics', 'review', 'signoff', 'versions', "
            "'analytics')."
        )
    )


class WorkbenchThresholdsRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_workbench_thresholds`."""

    repo_root: str | None = Field(
        default=None,
        min_length=1,
        description="Saved Hardware VCS repository root (mutually exclusive with live selectors).",
    )
    project_uuid: str | None = Field(
        default=None,
        min_length=1,
        description="Optional expected JLC EDA project UUID on the live panel.",
    )


class WorkbenchThresholdsResponse(McpOutputModel):
    """Structured output for `eprjphys_workbench_thresholds`."""

    ok: bool = True
    source: str | None = None
    manifest: dict[str, Any] | None = None
    validation_errors: list[str] | None = None


class WorkbenchSavepointRequest(McpRequestModel):
    """Input schema for `eprjphys_workbench_savepoint`."""

    board_path: str | None = Field(
        default=None,
        min_length=1,
        description="Path to the synchronized PCB inside its hardware repository.",
    )
    board_ref: str | None = Field(
        default=None,
        min_length=1,
        description="Cached board handle (`c_*`) minted by `eprjphys_workbench_mirror`.",
    )
    board_token: str | None = Field(
        default=None,
        min_length=1,
        description="Optional synchronized vault board token.",
    )
    repo_root: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Hardware VCS repository root directory (auto-inferred for managed EPV1 boards)."
        ),
    )
    expected_head: str = Field(
        min_length=1,
        description="Expected current HEAD commit ID, or 'unborn' before the first commit.",
    )
    message: str = Field(
        min_length=1,
        description="Commit message summarizing the saved PCB layout change.",
    )
    target: str = Field(
        default="pr-fast",
        min_length=1,
        description="CI signoff target defined in `eprjphys.yaml` (default: 'pr-fast').",
    )
    author: str = Field(
        default="agent",
        min_length=1,
        description="Revision author identifier.",
    )
    refresh: bool = Field(
        default=False,
        description="Force re-running CI gates even if identical commit+settings evidence exists.",
    )
    intent: dict[str, Any] | None = Field(
        default=None,
        description="Optional inline power-intent mapping override.",
    )
    rule_overrides: dict[str, Any] | None = Field(
        default=None,
        description="Optional CI rule threshold overrides.",
    )
    layout_limits: dict[str, Any] | None = Field(
        default=None,
        description="Optional PCB layout limit overrides.",
    )
    host_drc: dict[str, Any] | None = Field(
        default=None,
        description="Optional native JLC EDA DRC payload from `eprjphys_workbench_native`.",
    )
    review: dict[str, Any] | None = Field(
        default=None,
        description="Optional design review assertions payload.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class WorkbenchSavepointResponse(McpOutputModel):
    """Structured output for `eprjphys_workbench_savepoint`."""

    release_review: dict[str, Any] | None = Field(
        default=None, description="Check automated release evidence gaps separately from CI passed."
    )
    ok: bool = True
    passed: bool | None = None
    created: bool | None = None
    reused: bool | None = None
    commit_id: str | None = None
    parent_id: str | None = None
    report_id: str | None = None
    target: str | None = None
    status: str | None = None
    exit_code: int | None = None
    board_ref: str | None = None


class AnchorNodeSpec(McpRequestModel):
    """Anchor waypoint node for constrained anchor-span routing."""

    node_id: str = Field(min_length=1)
    x_mm: float
    y_mm: float
    layer: str = Field(min_length=1)
    kind: AnchorNodeKind | None = None
    heading_deg: float | None = None
    via_to_layer: str | None = Field(default=None, min_length=1)


class SpanConstraintSpec(McpRequestModel):
    """Per-span impedance and geometry constraints."""

    target_impedance_ohm: float | None = Field(default=None, gt=0.0)
    width_mm: float | None = Field(
        default=None, gt=0.0, description="Fixed width. Omit for automatic search."
    )
    gap_mm: float | None = Field(
        default=None, gt=0.0, description="Fixed P/N edge spacing. Omit for automatic search."
    )
    coplanar_gap_mm: float | None = Field(
        default=None, gt=0.0, description="Assumed lateral ground spacing for CPWG estimation only."
    )
    clearance_mm: float | None = Field(default=None, gt=0.0)
    corner_style: CornerStyle | None = None
    tune_allowed: bool | None = None
    lock: bool | None = None
    profile: str | None = Field(default=None, min_length=1)


class SpanSpecModel(McpRequestModel):
    """Constrained trunk/branch/fanout span specification between endpoints/anchors."""

    span_id: str = Field(min_length=1)
    role: SpanRole | None = None
    start_endpoint: str = Field(
        min_length=1,
        description="Anchor ID, REF, or pair REF.P,REF.N (e.g. USBC1.B6,USBC1.B7).",
    )
    end_endpoint: str = Field(
        min_length=1, description="Anchor ID, component REF, or explicit pair REF.P,REF.N."
    )
    via_anchors: list[str] | None = None
    pair: str | None = Field(default=None, min_length=1)
    nets: list[str] | None = None
    constraints: SpanConstraintSpec | None = None


class WorkbenchEqualizeRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_workbench_equalize`."""

    board_path: str | None = Field(default=None, min_length=1)
    board_ref: str | None = Field(default=None, min_length=1)
    project_uuid: str | None = Field(default=None, min_length=1)
    pair: str | None = Field(default=None, min_length=1)
    nets: list[str] | None = None
    mode: MeanderMode | None = None
    style: CornerStyle | None = None
    spacing_ratio: float = Field(default=3.5, gt=0.0)
    spacing_mm: float | None = Field(default=None, gt=0.0)
    min_amplitude_mm: float = Field(default=0.127, gt=0.0)
    max_amplitude_mm: float | None = Field(default=None, gt=0.0)
    preferred_amplitude_mm: float | None = Field(default=None, gt=0.0)
    arc_angle_deg: float | None = Field(default=None, gt=0.0, lt=360.0)
    arc_segments: int | None = Field(default=None, ge=2, le=64)
    target_skew_ps: float | None = Field(default=None, ge=0.0)
    target_delta_mm: float | None = Field(default=None, ge=0.0)
    acceptable_tolerance_mm: float = Field(default=0.254, ge=0.0)
    preferred_region_mm: list[float] | None = Field(default=None, min_length=4, max_length=4)
    max_edits_per_net: int = Field(default=1, ge=1)
    relocate_gnd_vias: bool = Field(default=True)
    allow_via_between_pads: bool = Field(default=True)
    avoid_nodes_mm: list[list[float]] | None = None
    waive_esd_unrouted: bool = Field(default=True)
    include_esd_crystal_fixes: bool = Field(default=False)
    patch_refs: list[str] | None = None
    sync_rules: bool | None = None
    max_retries: int | None = Field(default=None, ge=0, le=3)


class WorkbenchOrchestrateRequest(TargetRoutingMixin):
    """Input schema for `eprjphys_workbench_orchestrate`."""

    board_path: str | None = Field(default=None, min_length=1)
    board_ref: str | None = Field(default=None, min_length=1)
    project_uuid: str | None = Field(default=None, min_length=1)
    search_budget: int = Field(
        default=8,
        ge=1,
        le=24,
        description="Maximum internal candidate previews per plan. Do not loop externally.",
    )
    impedance_tolerance_pct: float = Field(
        default=10.0,
        gt=0,
        lt=100,
        description="Maximum differential impedance deviation from target, percent.",
    )
    anchors: list[AnchorNodeSpec] | None = None
    spans: list[SpanSpecModel] | None = None
    pair: str | None = Field(default=None, min_length=1)
    nets: list[str] | None = None
    match_scope: AnchorMatchScope | None = None
    style: CornerStyle | None = None
    spacing_ratio: float = Field(default=3.5, gt=0.0)
    min_amplitude_mm: float = Field(default=0.127, gt=0.0)
    acceptable_tolerance_mm: float = Field(default=0.254, ge=0.0)
    relocate_gnd_vias: bool = Field(default=True)
    allow_via_between_pads: bool = Field(default=True)
    avoid_nodes_mm: list[list[float]] | None = None
    waive_esd_unrouted: bool = Field(default=True)
    include_esd_crystal_fixes: bool = Field(default=False)
    dsn_input_path: str | None = Field(default=None, min_length=1)
    dsn_output_path: str | None = Field(default=None, min_length=1)
    ses_input_path: str | None = Field(default=None, min_length=1)
    run_freerouting: bool = Field(default=False)
    patch_refs: list[str] | None = None
    sync_rules: bool | None = None
    max_retries: int | None = Field(default=None, ge=0, le=3)


class WorkbenchApplyPatchesResponse(McpOutputModel):
    """Structured output for `eprjphys_workbench_equalize` and `eprjphys_workbench_orchestrate`."""

    ok: bool = True
    attempts: int | None = None
    extra_keepouts_mm: list[list[float]] = Field(default_factory=list)
    plan: dict[str, Any] | None = None


__all__ = [
    "AnchorMatchScope",
    "AnchorNodeKind",
    "AnchorNodeSpec",
    "CornerStyle",
    "MeanderMode",
    "SpanConstraintSpec",
    "SpanRole",
    "SpanSpecModel",
    "WorkbenchActivityRequest",
    "WorkbenchActivityResponse",
    "WorkbenchApplyPatchesResponse",
    "WorkbenchDirectoryResponse",
    "WorkbenchEqualizeRequest",
    "WorkbenchFocusRequest",
    "WorkbenchLivePanelRequest",
    "WorkbenchMirrorRequest",
    "WorkbenchOrchestrateRequest",
    "WorkbenchPanelActionResponse",
    "WorkbenchPeersRequest",
    "WorkbenchPeersResponse",
    "WorkbenchSavedBoardRequest",
    "WorkbenchSavepointRequest",
    "WorkbenchSavepointResponse",
    "WorkbenchThresholdsRequest",
    "WorkbenchThresholdsResponse",
    "WorkbenchWorkspaceName",
    "WorkbenchZoomRequest",
]
