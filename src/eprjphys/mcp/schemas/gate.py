"""Pydantic v2 request and response schemas for the `gate` MCP domain (9 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from pydantic import Field

from eprjphys.mcp.schemas.common import (
    IndexedBoardSourceMixin,
    McpOutputModel,
    ResultDetailMixin,
    path_extra,
)

from .design_inputs import (
    DesignIntent,
    DfmRules,
    ElectricalDesign,
    PadRules,
    PlacementReview,
)
from .gate_inputs import GateIntent, HostDrc, LayoutLimits, RuleOverrides


class GateVerdictRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_ci_run`."""

    board_source_alternatives = ("manifest_path",)

    manifest_path: str | None = Field(
        default=None,
        description="Manifest YAML.",
        json_schema_extra=path_extra(),
    )
    target: str = Field(
        default="pr-fast",
        min_length=1,
        description="CI signoff target profile.",
    )
    base_board: str | None = Field(
        default=None,
        description="Base PCB.",
        json_schema_extra=path_extra(),
    )
    repo_root: str | None = Field(
        default=None,
        description="Repo root.",
        json_schema_extra=path_extra(),
    )
    base_ref: str | None = Field(
        default=None,
        description="Base ref.",
    )
    commit_id: str | None = Field(
        default=None,
        description="Commit ID.",
    )
    out_dir: str | None = Field(
        default=None,
        description="Out dir.",
        json_schema_extra=path_extra(),
    )
    write_visual_diff: bool = Field(
        default=False,
        description="Write 2D visual diff HTML.",
    )
    write_sarif: bool = Field(
        default=False,
        description="Write SARIF 2.1.0 report.",
    )
    write_junit: bool = Field(
        default=False,
        description="Write JUnit XML report.",
    )
    write_pr_comment: bool = Field(
        default=False,
        description="Write Markdown PR summary.",
    )
    host_drc: HostDrc | None = Field(
        default=None,
        description="Native host DRC payload.",
    )
    intent_path: str | None = Field(
        None,
        description="Intent YAML.",
        json_schema_extra=path_extra(),
    )
    intent: GateIntent | None = Field(
        default=None,
        description="Inline intent.",
    )
    rule_overrides: RuleOverrides | None = Field(
        default=None,
        description="Rule threshold overrides.",
    )
    layout_limits: LayoutLimits | None = Field(
        default=None,
        description="Layout limit overrides.",
    )
    require_full_signoff: bool = Field(
        default=False,
        description="Require full.",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Max inline findings.",
    )


class GateVerdictResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_run`."""

    release_review: dict[str, Any] | None = Field(
        default=None, description="Check evidence."
    )
    ok: bool = True
    passed: bool = True
    exit_code: int = 0
    status: str | None = None
    target: str | None = None
    board_ref: str | None = None
    report_id: str | None = None
    finding_count: int = 0
    waived_count: int = 0


class GatePadcheckRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_ci_pads`."""

    strict: bool = Field(
        default=False,
        description="Strict warnings.",
    )
    rules: PadRules | None = Field(
        default=None,
        description="Rule overrides.",
    )


class GatePadcheckResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_pads`."""

    ok: bool = True
    board_name: str | None = None
    board_ref: str | None = None
    verdict: str | None = None


class GateDfmRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_ci_dfm`."""

    design_path: str | None = Field(
        default=None,
        description="Design spec.",
        json_schema_extra=path_extra(),
    )
    rules: DfmRules | None = Field(
        default=None,
        description="DFM overrides.",
    )
    strict: bool = Field(
        default=False,
        description="Strict warnings.",
    )
    min_score: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="Min score.",
    )


class GateDfmResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_dfm`."""

    ok: bool = True
    board_name: str | None = None
    board_ref: str | None = None
    verdict: str | None = None


class GateCollisionRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_ci_collision`."""

    board_source_alternatives = ("obj_path", "obj_zip_base64")

    obj_path: str | None = Field(
        default=None,
        description="OBJ/ZIP path.",
        json_schema_extra=path_extra(),
    )
    obj_zip_base64: str | None = Field(
        default=None,
        description="OBJ/ZIP b64.",
    )
    strict: bool = Field(
        default=False,
        description="Strict mode.",
    )
    refresh_3d: bool = Field(
        default=False,
        description="Force export.",
    )
    manifest_path: str | None = Field(
        default=None,
        description="Manifest YAML.",
        json_schema_extra=path_extra(),
    )
    repo_root: str | None = Field(
        default=None,
        description="Repo root.",
        json_schema_extra=path_extra(),
    )


class GateCollisionResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_collision`."""

    ok: bool = True
    board_ref: str | None = None


class GateAssertionsRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_ci_assertions`."""

    board_source_alternatives = None

    design_path: str | None = Field(
        default=None,
        description="Design spec.",
        json_schema_extra=path_extra(),
    )
    placement_review: PlacementReview | None = Field(
        default=None,
        description="Review rules.",
    )
    design_intent: DesignIntent | None = Field(
        default=None,
        description="Intent rules.",
    )
    strict: bool = Field(
        default=False,
        description="Strict warnings.",
    )


class GateAssertionsResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_assertions`."""

    ok: bool = True
    passed: bool | None = None
    strict: bool = False
    board_ref: str | None = None


class GateElectricalRequest(IndexedBoardSourceMixin):
    """Input schema for `eprjphys_ci_electrical`."""

    design_path: str | None = Field(
        default=None,
        description="Design spec.",
        json_schema_extra=path_extra(),
    )
    design: ElectricalDesign | None = Field(
        default=None,
        description="Inline design.",
    )
    strict: bool = Field(
        default=False,
        description="Strict warnings.",
    )
    min_score: int = Field(
        default=0,
        ge=0,
        le=100,
        description="Min score.",
    )
    include_audit_bundle: bool = Field(
        default=True,
        description="Parity bundle.",
    )


class GateElectricalResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_electrical`."""

    ok: bool = True
    passed: bool | None = None
    strict: bool = False
    board_ref: str | None = None


class GateScorecardRequest(ResultDetailMixin):
    """Input schema for `eprjphys_ci_status`."""

    repo_root: str | None = Field(
        default=None,
        min_length=1,
        description="Repo root.",
        json_schema_extra=path_extra(),
    )
    commit_id: str | None = Field(
        default=None,
        min_length=1,
        description="Commit/ref.",
    )
    report_id: str | None = Field(
        default=None,
        min_length=1,
        description="Report ID.",
    )
    target: str | None = Field(
        default=None,
        min_length=1,
        description="CI target.",
    )
    job_id: str | None = Field(
        default=None,
        min_length=1,
        description="CI job ID.",
    )


class GateScorecardResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_status`."""

    release_review: dict[str, Any] | None = Field(
        default=None, description="Check evidence."
    )
    ok: bool = True
    report_id: str | None = None
    commit_id: str | None = None
    target: str | None = None


class GateFindingsRequest(ResultDetailMixin):
    """Input schema for `eprjphys_ci_findings`."""

    repo_root: str | None = Field(
        default=None,
        min_length=1,
        description="Repo root.",
        json_schema_extra=path_extra(),
    )
    commit_id: str | None = Field(
        default=None,
        min_length=1,
        description="Commit ID or ref.",
    )
    report_id: str | None = Field(
        default=None,
        min_length=1,
        description="CI report blob ID.",
    )
    target: str | None = Field(
        default=None,
        min_length=1,
        description="CI target filter.",
    )
    job_id: str | None = Field(
        default=None,
        min_length=1,
        description="Active CI job ID.",
    )
    cursor: str | None = Field(
        default=None,
        description="Continuation cursor.",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="0-based item offset.",
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=200,
        description="Max findings per page.",
    )
    stage: str | None = Field(
        default=None,
        min_length=1,
        description="CI stage filter.",
    )
    severity: str | None = Field(
        default=None,
        min_length=1,
        description="Severity filter.",
    )
    blocking: bool | None = Field(
        default=None,
        description="Filter by blocks_signoff.",
    )
    waived: bool | None = Field(
        default=None,
        description="Waived items.",
    )


class GateFindingsResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_findings`."""

    ok: bool = True
    report_id: str | None = None
    total: int = 0
    offset: int = 0
    next_offset: int | None = None
    next_cursor: str | None = Field(default=None, alias="nextCursor")
    items: list[dict[str, Any]] = Field(default_factory=list)


class GateRegressionRequest(ResultDetailMixin):
    """Input schema for `eprjphys_ci_diff`."""

    repo_root: str = Field(
        ...,
        min_length=1,
        description="Head HardwareRepo root.",
        json_schema_extra=path_extra(),
    )
    commit_id: str | None = Field(
        default=None,
        min_length=1,
        description="Head commit ID or ref.",
    )
    report_id: str | None = Field(
        default=None,
        min_length=1,
        description="Head CI report ID.",
    )
    target: str | None = Field(
        default=None,
        min_length=1,
        description="CI target filter.",
    )
    base_ref: str | None = Field(
        default=None,
        min_length=1,
        description="Baseline commit ID or ref.",
    )
    base_report_id: str | None = Field(
        default=None,
        min_length=1,
        description="Baseline CI report ID.",
    )
    base_repo_root: str | None = Field(
        default=None,
        min_length=1,
        description="Base repo.",
        json_schema_extra=path_extra(),
    )
    cursor: str | None = Field(
        default=None,
        description="Continuation cursor.",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="0-based delta offset.",
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=200,
        description="Max deltas.",
    )


class GateRegressionResponse(McpOutputModel):
    """Structured output for `eprjphys_ci_diff`."""

    ok: bool = True
    comparable: bool | None = None
    next_cursor: str | None = Field(default=None, alias="nextCursor")


__all__ = [
    "GateAssertionsRequest",
    "GateAssertionsResponse",
    "GateCollisionRequest",
    "GateCollisionResponse",
    "GateDfmRequest",
    "GateDfmResponse",
    "GateElectricalRequest",
    "GateElectricalResponse",
    "GateFindingsRequest",
    "GateFindingsResponse",
    "GatePadcheckRequest",
    "GatePadcheckResponse",
    "GateRegressionRequest",
    "GateRegressionResponse",
    "GateScorecardRequest",
    "GateScorecardResponse",
    "GateVerdictRequest",
    "GateVerdictResponse",
]
