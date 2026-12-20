"""Pydantic v2 request and response schemas for the `workbench` domain (12 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from eprjphys.mcp.schemas.common import (
    McpOutputModel,
    McpRequestModel,
    ResponseDetail,
    TargetRoutingMixin,
)
from eprjphys.mcp.schemas.gate_inputs import (
    GateIntent,
    HostDrc,
    LayoutLimits,
    Review,
    RuleOverrides,
)
from eprjphys.mcp.schemas.routing_inputs import AnchorKind as AnchorNodeKind
from eprjphys.mcp.schemas.routing_inputs import (
    AnchorMatchScope,
    AnchorOptions,
    CornerStyle,
    MeanderMode,
    MeanderOptions,
    SpanRole,
    SpanSpecModel,
)
from eprjphys.mcp.schemas.routing_inputs import AnchorNodeModel as AnchorNodeSpec
from eprjphys.mcp.schemas.routing_inputs import SpanConstraintModel as SpanConstraintSpec

WorkbenchWorkspaceName = Literal["physics", "review", "signoff", "versions", "analytics"]


class WorkbenchPeersRequest(McpRequestModel):
    """Input schema for `eprjphys_workbench_peers`."""

    response_detail: ResponseDetail = Field(
        default="compact",
        description="Result detail.",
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
    """Input schema for `eprjphys_workbench_sync`."""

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
        description="Absolute single-PCB .epro2 path for local bridge import.",
    )


class WorkbenchDirectoryResponse(McpOutputModel):
    """Structured output for `eprjphys_workbench_sync` and `eprjphys_workbench_workspace`."""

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
        default=None, min_length=1, description="Snapshot handle from eprjphys_workbench_sync."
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
        description="Result detail.",
    )


class WorkbenchActivityRequest(WorkbenchSavedBoardRequest):
    """Input schema for `eprjphys_workbench_history`."""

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
    """Structured output for `eprjphys_workbench_history`."""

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
    """Input schema for `eprjphys_workbench_rules`."""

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
    """Structured output for `eprjphys_workbench_rules`."""

    ok: bool = True
    source: str | None = None
    manifest: dict[str, Any] | None = None
    validation_errors: list[str] | None = None


class WorkbenchSavepointRequest(McpRequestModel):
    """Input schema for `eprjphys_workbench_transaction`."""

    action: Literal["commit", "revert", "verify", "sync"] = Field(
        "commit",
        description="Commit and gate, revert to ref, rerun HEAD gates or resume editor sync.",
    )
    ref: str | None = Field(None, min_length=1, description="Target revision for revert only.")

    @model_validator(mode="after")
    def check_transaction(self):
        if (self.action == "revert") != bool(self.ref):
            raise ValueError("Specify ref only for revert")
        if self.action == "commit" and not (self.message or "").strip():
            raise ValueError("Commit requires a message")
        if self.action != "commit" and any(
            (
                self.refresh,
                self.intent,
                self.intent_path,
                self.rule_overrides,
                self.layout_limits,
                self.host_drc,
                self.review,
            )
        ):
            raise ValueError("Only commit accepts new CI inputs")
        return self

    board_path: str | None = Field(
        default=None,
        min_length=1,
        description="Path to the synchronized PCB inside its hardware repository.",
    )
    board_ref: str | None = Field(
        default=None,
        min_length=1,
        description="Cached board handle (`c_*`) minted by `eprjphys_workbench_sync`.",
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
    message: str | None = Field(
        None,
        min_length=1,
        description="Required for commit. Message summarizing the saved PCB layout change.",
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
    intent: GateIntent | None = Field(
        default=None,
        description="Inline rail and device settings. Omit when using intent_path.",
    )
    intent_path: str | None = Field(
        None,
        min_length=1,
        description="Full power intent YAML file, including advanced models.",
    )
    rule_overrides: RuleOverrides | None = Field(
        default=None,
        description="Optional CI rule threshold overrides.",
    )
    layout_limits: LayoutLimits | None = Field(
        default=None,
        description="Optional PCB layout limit overrides.",
    )
    host_drc: HostDrc | None = Field(
        default=None,
        description="Optional native JLC EDA DRC payload from `eprjphys_workbench_drc`.",
    )
    review: Review | None = Field(
        default=None,
        description="Optional design review assertions payload.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Result detail.",
    )


class WorkbenchSavepointResponse(McpOutputModel):
    """Structured output for `eprjphys_workbench_transaction`."""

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


class LiveRouteRequest(TargetRoutingMixin):
    board_token: str | None = Field(
        None, min_length=1, description="Expected live PCB token. Reject edits after a new sync."
    )
    board_path: str | None = Field(
        None, min_length=1, description="Saved PCB used for planning the live edit."
    )
    board_ref: str | None = Field(
        None, min_length=1, description="Cached planning snapshot from eprjphys_workbench_sync."
    )
    patch_refs: list[Annotated[str, Field(min_length=1)]] | None = Field(
        None, min_length=1, description="Ordered patch handles from the matching preview."
    )
    sync_rules: bool | None = Field(
        None, strict=True, description="Sync routing rules on the first attempt (default true)."
    )
    max_retries: int | None = Field(
        None, ge=0, le=3, description="Retries after routing conflicts (default one)."
    )


class WorkbenchEqualizeRequest(LiveRouteRequest, MeanderOptions):
    """Apply meanders to the selected live PCB."""


class WorkbenchOrchestrateRequest(LiveRouteRequest, AnchorOptions):
    """Apply constrained routes to the selected live PCB."""


class WorkbenchApplyPatchesResponse(McpOutputModel):
    """Result of a live routing or length-matching transaction."""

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
