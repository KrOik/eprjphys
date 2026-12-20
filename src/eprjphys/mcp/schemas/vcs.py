"""Pydantic v2 request and response schemas for `chronicle` (7 tools) and `hallmark` (2 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field

from eprjphys.mcp.schemas.common import McpOutputModel, McpRequestModel, ResponseDetail

HallmarkSurface = Literal[
    "ci",
    "cli",
    "ext_ui",
    "html_report",
    "mcp",
    "release_dist",
    "unknown",
    "visual_diff",
]

HallmarkMode = Literal[
    "auto",
    "screen_tile",
    "dwt_dct_svd",
    "unicode_zw",
    "struct_seal",
    "dist_archive",
    "html",
    "xml",
    "csv",
    "zip",
]


class ChronicleOverviewRequest(McpRequestModel):
    """Input schema for `eprjphys_chronicle_overview`."""

    repo_root: str | None = Field(
        default=None,
        description=(
            "Hardware VCS repository root directory (defaults to '.' or managed board root)."
        ),
    )
    board_path: str | None = Field(
        default=None,
        description="Optional working PCB path to check dirty state against HEAD.",
    )
    board_ref: str | None = Field(
        default=None,
        description="Optional cached board handle (`c_*`) from a prior query.",
    )
    include_expired_locks: bool = Field(
        default=False,
        description="Include expired SVN-style lock records in lock listings.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class ChronicleOverviewResponse(McpOutputModel):
    """Structured output for `eprjphys_chronicle_overview`."""

    ok: bool = True
    initialized: bool | None = None
    repo_root: str | None = None
    branch: str | None = None
    head_commit_id: str | None = None
    state: str | None = None
    board_ref: str | None = None


class ChronicleSnapshotRequest(McpRequestModel):
    """Input schema for `eprjphys_chronicle_snapshot`."""

    board_path: str | None = Field(
        default=None,
        description="Filesystem path to the PCB project to snapshot.",
    )
    board_ref: str | None = Field(
        default=None,
        description="Cached board handle (`c_*`) identifying the PCB project to snapshot.",
    )
    message: str = Field(
        min_length=1,
        description="Revision commit message.",
    )
    repo_root: str | None = Field(
        default=None,
        description=(
            "Hardware VCS repository root directory (defaults to '.' or managed board root)."
        ),
    )
    author: str = Field(
        default="agent",
        description="Commit author name.",
    )
    owner: str | None = Field(
        default=None,
        description="Lock owner identifier when committing under an active lock.",
    )
    lock_token: str | None = Field(
        default=None,
        description="Lock lease ID (`lock_id`) verifying exclusive write ownership.",
    )
    require_lock: bool = Field(
        default=False,
        description="Fail if no matching active lock lease is held for the target board.",
    )
    auto_init: bool = Field(
        default=False,
        description="Initialize `.eprjphys` automatically if the repository does not exist yet.",
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="Optional structured metadata dictionary attached to the commit.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class ChronicleSnapshotResponse(McpOutputModel):
    """Structured output for `eprjphys_chronicle_snapshot`."""

    ok: bool = True
    commit_id: str | None = None
    parent_ids: list[str] = Field(default_factory=list)
    branch: str | None = None
    timestamp_utc: str | None = None
    author: str | None = None
    message: str | None = None
    board_relpath: str | None = None
    source_sha256: str | None = None
    canonical_sha256: str | None = None
    board_ref: str | None = None


class ChronicleTimelineRequest(McpRequestModel):
    """Input schema for `eprjphys_chronicle_timeline`."""

    repo_root: str = Field(
        default=".",
        description="Hardware VCS repository root directory.",
    )
    ref: str | None = Field(
        default=None,
        description="Optional starting branch, tag, or commit reference (defaults to HEAD).",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Maximum number of commit records to return (1..200).",
    )
    cursor: str | None = Field(
        default=None,
        description="Opaque continuation cursor from a previous `nextCursor`.",
    )
    include_ledger: bool = Field(
        default=False,
        description="Include append-only QoR & CI metric ledger rows.",
    )
    ledger_limit: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Maximum number of ledger rows to include when `include_ledger=True`.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class ChronicleTimelineResponse(McpOutputModel):
    """Structured output for `eprjphys_chronicle_timeline`."""

    ok: bool = True
    repo_root: str | None = None
    branch: str | None = None
    head_commit_id: str | None = None
    total_returned: int = 0
    commits: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[dict[str, Any]] = Field(default_factory=list)
    next_cursor: str | None = Field(default=None, alias="nextCursor")


class ChronicleDivergenceRequest(McpRequestModel):
    """Input schema for `eprjphys_chronicle_divergence`."""

    base: str = Field(
        min_length=1,
        description="Baseline VCS commit/branch/tag ref or filesystem PCB path.",
    )
    head: str = Field(
        min_length=1,
        description="Target VCS commit/branch/tag ref or filesystem PCB path.",
    )
    repo_root: str | None = Field(
        default=None,
        description="Hardware VCS repository root directory when resolving VCS refs.",
    )
    top_k: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Maximum top ECN change items per category (1..200).",
    )
    move_tolerance_mm: float = Field(
        default=0.05,
        ge=0.0,
        description="Minimum component displacement in millimeters treated as a placement move.",
    )
    include_physics: bool = Field(
        default=False,
        description="Run comparative physics diff (DC IR, return paths, impedance) across refs.",
    )
    dx_mm: float = Field(
        default=0.5,
        gt=0.0,
        description="FVM grid pitch in millimeters when `include_physics=True`.",
    )
    coupled: bool = Field(
        default=False,
        description="Enable coupled electro-thermal solve when `include_physics=True`.",
    )
    intent_path: str | None = Field(
        default=None,
        description="Optional `power-intent.yaml` path for physics attribution.",
    )
    out_html: str | None = Field(
        default=None,
        description="Optional output path for offline 2D interactive visual diff HTML.",
    )
    out_md: str | None = Field(
        default=None,
        description="Optional output path for ECN Markdown summary.",
    )
    out_csv: str | None = Field(
        default=None,
        description="Optional output path for ECN CSV change table.",
    )
    title: str | None = Field(
        default=None,
        description="Optional custom report title for visual diff HTML.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class ChronicleDivergenceResponse(McpOutputModel):
    """Structured output for `eprjphys_chronicle_divergence`."""

    ok: bool = True
    base: str | None = None
    head: str | None = None
    include_physics: bool = False


class ChronicleClaimRequest(McpRequestModel):
    """Input schema for `eprjphys_chronicle_claim`."""

    repo_root: str = Field(
        default=".",
        description="Hardware VCS repository root directory.",
    )
    target: str = Field(
        min_length=1,
        description="Board relative path or lock target name (e.g. 'board.epro2').",
    )
    owner: str = Field(
        min_length=1,
        description="Agent or engineer identifier acquiring the exclusive lock lease.",
    )
    reason: str = Field(
        default="",
        description="Human-readable rationale for acquiring the board lock.",
    )
    scope: str = Field(
        default="board",
        description="Lock granularity scope (default: 'board').",
    )
    ttl_seconds: int = Field(
        default=3600,
        ge=1,
        le=604800,
        description="Lease time-to-live in seconds (1..604800).",
    )
    base_sha256: str | None = Field(
        default=None,
        description="Optional expected SHA-256 of the target board to detect stale writes.",
    )
    force: bool = Field(
        default=False,
        description="Steal an existing active lock held by another owner.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class ChronicleClaimResponse(McpOutputModel):
    """Structured output for `eprjphys_chronicle_claim`."""

    ok: bool = True
    action: str = "acquire"
    lock: dict[str, Any] = Field(default_factory=dict)


class ChronicleVacateRequest(McpRequestModel):
    """Input schema for `eprjphys_chronicle_vacate`."""

    repo_root: str = Field(
        default=".",
        description="Hardware VCS repository root directory.",
    )
    target: str | None = Field(
        default=None,
        description="Board relative path or lock target name to release.",
    )
    owner: str | None = Field(
        default=None,
        description="Lock owner identifier verifying release authorization.",
    )
    lock_id: str | None = Field(
        default=None,
        description="Specific lock lease ID (`lock_id`) to release.",
    )
    force: bool = Field(
        default=False,
        description="Force release even if held by a different owner.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class ChronicleVacateResponse(McpOutputModel):
    """Structured output for `eprjphys_chronicle_vacate`."""

    ok: bool = True
    action: str = "release"
    released: bool = False
    lock: dict[str, Any] | None = None


class ChronicleHoldersRequest(McpRequestModel):
    """Input schema for `eprjphys_chronicle_holders`."""

    repo_root: str = Field(
        default=".",
        description="Hardware VCS repository root directory.",
    )
    include_expired: bool = Field(
        default=False,
        description="Include expired lock leases in the returned list.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class ChronicleHoldersResponse(McpOutputModel):
    """Structured output for `eprjphys_chronicle_holders`."""

    ok: bool = True
    action: str = "list"
    repo_root: str | None = None
    count: int = 0
    locks: list[dict[str, Any]] = Field(default_factory=list)


class HallmarkWeaveRequest(McpRequestModel):
    """Input schema for `eprjphys_hallmark_weave`."""

    src_path: str | None = Field(
        default=None,
        description="Source file path to watermark (mutually exclusive with `text`).",
    )
    dst_path: str | None = Field(
        default=None,
        description="Destination file path for watermarked file (defaults to in-place `src_path`).",
    )
    text: str | None = Field(
        default=None,
        description="Inline text, HTML, XML, CSV, or JSON string to watermark.",
    )
    surface: HallmarkSurface = Field(
        default="mcp",
        description="Provenance surface code recorded in the EPWM v1 seal.",
    )
    mode: HallmarkMode = Field(
        default="auto",
        description="Watermark carrier mode ('auto', 'unicode_zw', 'struct_seal', 'html', etc.).",
    )
    channel: str | None = Field(
        default=None,
        description="Optional release/distribution channel tag.",
    )
    install_fp: str | None = Field(
        default=None,
        description="Optional explicit installation fingerprint override.",
    )
    key: str | None = Field(
        default=None,
        description="Optional HMAC verification key.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class HallmarkWeaveResponse(McpOutputModel):
    """Structured output for `eprjphys_hallmark_weave`."""

    ok: bool = True
    mode: str | None = None
    carrier: str | None = None
    seal: str | None = None
    payload: dict[str, Any] | None = None
    watermarked_text: str | None = None


class HallmarkExtractRequest(McpRequestModel):
    """Input schema for `eprjphys_hallmark_extract`."""

    path: str | None = Field(
        default=None,
        description="Filesystem path of the file/archive to inspect (exclusive with `text`).",
    )
    text: str | None = Field(
        default=None,
        description="Inline watermarked string to decode and verify (exclusive with `path`).",
    )
    require_valid_mac: bool = Field(
        default=True,
        description="Require cryptographic HMAC verification to treat watermark as found.",
    )
    key: str | None = Field(
        default=None,
        description="Optional HMAC verification key.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class HallmarkExtractResponse(McpOutputModel):
    """Structured output for `eprjphys_hallmark_extract`."""

    ok: bool = True
    found: bool = False
    verified: bool = False
    payload: dict[str, Any] | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


__all__ = [
    "ChronicleClaimRequest",
    "ChronicleClaimResponse",
    "ChronicleDivergenceRequest",
    "ChronicleDivergenceResponse",
    "ChronicleHoldersRequest",
    "ChronicleHoldersResponse",
    "ChronicleOverviewRequest",
    "ChronicleOverviewResponse",
    "ChronicleSnapshotRequest",
    "ChronicleSnapshotResponse",
    "ChronicleTimelineRequest",
    "ChronicleTimelineResponse",
    "ChronicleVacateRequest",
    "ChronicleVacateResponse",
    "HallmarkExtractRequest",
    "HallmarkExtractResponse",
    "HallmarkMode",
    "HallmarkSurface",
    "HallmarkWeaveRequest",
    "HallmarkWeaveResponse",
]
