"""Pydantic v2 request and response schemas for `vcs` (7 tools) and `watermark` (2 tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any, Literal

from pydantic import Field, JsonValue, field_validator

from eprjphys.mcp.schemas.common import (
    PATH_KIND_VCS_REF_OR_PATH,
    McpOutputModel,
    McpRequestModel,
    ResponseDetail,
    path_extra,
)

WatermarkSurface = Literal[
    "ci",
    "cli",
    "ext_ui",
    "html_report",
    "mcp",
    "release_dist",
    "unknown",
    "visual_diff",
]

WatermarkMode = Literal[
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


class VcsStatusRequest(McpRequestModel):
    """Input schema for `eprjphys_vcs_status`."""

    repo_root: str | None = Field(
        default=None,
        description=(
            "Hardware VCS repository root directory (defaults to '.' or managed board root)."
        ),
        json_schema_extra=path_extra(),
    )
    board_path: str | None = Field(
        default=None,
        description="Optional working PCB path to check dirty state against HEAD.",
        json_schema_extra=path_extra(),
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
        description="Result detail.",
    )


class VcsStatusResponse(McpOutputModel):
    """Structured output for `eprjphys_vcs_status`."""

    ok: bool = True
    initialized: bool | None = None
    repo_root: str | None = None
    branch: str | None = None
    head_commit_id: str | None = None
    state: str | None = None
    board_ref: str | None = None


class VcsCommitRequest(McpRequestModel):
    """Input schema for `eprjphys_vcs_commit`."""

    board_path: str | None = Field(
        default=None,
        description="PCB project path to commit.",
        json_schema_extra=path_extra(),
    )
    board_ref: str | None = Field(
        default=None,
        description="PCB c_* handle to commit.",
    )
    message: str = Field(
        min_length=1,
        description="Commit message.",
    )
    repo_root: str | None = Field(
        default=None,
        description="Repository root directory.",
        json_schema_extra=path_extra(),
    )
    author: str = Field(
        default="agent",
        description="Commit author.",
    )
    owner: str | None = Field(
        default=None,
        description="Active lock owner.",
    )
    lock_token: str | None = Field(
        default=None,
        description="Active lock lease ID.",
    )
    require_lock: bool = Field(
        default=False,
        description="Require an active lock lease.",
    )
    auto_init: bool = Field(
        default=False,
        description="Auto-initialize .eprjphys if missing.",
    )
    metadata: dict[str, JsonValue] | None = Field(
        default=None,
        description="Commit metadata.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier.",
    )

    @field_validator("message")
    @classmethod
    def _validate_non_blank_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Commit message must not be blank.")
        return cleaned


class VcsCommitResponse(McpOutputModel):
    """Structured output for `eprjphys_vcs_commit`."""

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


class VcsLogRequest(McpRequestModel):
    """Input schema for `eprjphys_vcs_log`."""

    repo_root: str = Field(
        default=".",
        description="Hardware VCS repository root directory.",
        json_schema_extra=path_extra(),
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
        description="Result detail.",
    )

    @field_validator("repo_root")
    @classmethod
    def _validate_repo_root(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("repo_root must not be blank.")
        return cleaned

    @field_validator("ref")
    @classmethod
    def _validate_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("ref must not be blank when provided.")
        return cleaned


class VcsLogResponse(McpOutputModel):
    """Structured output for `eprjphys_vcs_log`."""

    ok: bool = True
    repo_root: str | None = None
    branch: str | None = None
    head_commit_id: str | None = None
    total_returned: int = 0
    commits: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[dict[str, Any]] = Field(default_factory=list)
    next_cursor: str | None = Field(default=None, alias="nextCursor")


class VcsDiffRequest(McpRequestModel):
    """Input schema for `eprjphys_vcs_diff`."""

    base: str = Field(
        min_length=1,
        description="Base VCS ref or PCB path.",
        json_schema_extra=path_extra(PATH_KIND_VCS_REF_OR_PATH),
    )
    head: str = Field(
        min_length=1,
        description="Head VCS ref or PCB path.",
        json_schema_extra=path_extra(PATH_KIND_VCS_REF_OR_PATH),
    )
    repo_root: str | None = Field(
        default=None,
        description="Repository root directory.",
        json_schema_extra=path_extra(),
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Max change items per category.",
    )
    move_tolerance_mm: float = Field(
        default=0.05,
        ge=0.0,
        description="Placement move threshold (mm).",
    )
    include_physics: bool = Field(
        default=False,
        description="Include DC IR, return, and impedance diff.",
    )
    dx_mm: float = Field(
        default=0.5,
        gt=0.0,
        description="FVM grid pitch (mm).",
    )
    coupled: bool = Field(
        default=False,
        description="Enable coupled thermal solve.",
    )
    intent_path: str | None = Field(
        default=None,
        description="Path to power-intent.yaml.",
        json_schema_extra=path_extra(),
    )
    out_html: str | None = Field(
        default=None,
        description="New HTML visual diff path.",
        json_schema_extra=path_extra(),
    )
    out_md: str | None = Field(
        default=None,
        description="New Markdown summary path.",
        json_schema_extra=path_extra(),
    )
    out_csv: str | None = Field(
        default=None,
        description="New CSV change table path.",
        json_schema_extra=path_extra(),
    )
    title: str | None = Field(
        default=None,
        description="Visual diff HTML title.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier.",
    )

    @field_validator("base", "head")
    @classmethod
    def _validate_endpoints(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Diff endpoint must not be blank.")
        return cleaned


class VcsDiffResponse(McpOutputModel):
    """Structured output for `eprjphys_vcs_diff`."""

    ok: bool = True
    base: str | None = None
    head: str | None = None
    include_physics: bool = False


class VcsLockRequest(McpRequestModel):
    """Input schema for `eprjphys_vcs_lock`."""

    repo_root: str = Field(
        default=".",
        description="Repository root directory.",
        json_schema_extra=path_extra(),
    )
    target: str = Field(
        min_length=1,
        description="Board relpath or lock target.",
    )
    owner: str = Field(
        min_length=1,
        description="Lock owner ID.",
    )
    reason: str = Field(
        default="",
        description="Lock rationale.",
    )
    scope: str = Field(
        default="board",
        description="Lock scope.",
    )
    ttl_seconds: int = Field(
        default=3600,
        ge=1,
        le=604800,
        description="Lease TTL (s).",
    )
    base_sha256: str | None = Field(
        default=None,
        description="Expected board SHA-256.",
    )
    force: bool = Field(
        default=False,
        description="Steal existing lock.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier.",
    )

    @field_validator("repo_root", "target", "owner")
    @classmethod
    def _validate_non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned


class VcsLockResponse(McpOutputModel):
    """Structured output for `eprjphys_vcs_lock`."""

    ok: bool = True
    action: str = "acquire"
    lock: dict[str, Any] = Field(default_factory=dict)


class VcsUnlockRequest(McpRequestModel):
    """Input schema for `eprjphys_vcs_unlock`."""

    repo_root: str = Field(
        default=".",
        description="Hardware VCS repository root directory.",
        json_schema_extra=path_extra(),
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
        description="Result detail.",
    )


class VcsUnlockResponse(McpOutputModel):
    """Structured output for `eprjphys_vcs_unlock`."""

    ok: bool = True
    action: str = "release"
    released: bool = False
    lock: dict[str, Any] | None = None


class VcsLocksRequest(McpRequestModel):
    """Input schema for `eprjphys_vcs_locks`."""

    repo_root: str = Field(
        default=".",
        description="Hardware VCS repository root directory.",
        json_schema_extra=path_extra(),
    )
    include_expired: bool = Field(
        default=False,
        description="Include expired lock leases in the returned list.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Result detail.",
    )


class VcsLocksResponse(McpOutputModel):
    """Structured output for `eprjphys_vcs_locks`."""

    ok: bool = True
    action: str = "list"
    repo_root: str | None = None
    count: int = 0
    locks: list[dict[str, Any]] = Field(default_factory=list)


class WatermarkEmbedRequest(McpRequestModel):
    """Input schema for `eprjphys_watermark_embed`."""

    src_path: str | None = Field(
        default=None,
        description="Source file path (exclusive with text).",
        json_schema_extra=path_extra(),
    )
    dst_path: str | None = Field(
        default=None,
        description="Output file path (default in-place).",
        json_schema_extra=path_extra(),
    )
    text: str | None = Field(
        default=None,
        description="Inline text/HTML/XML/CSV/JSON to watermark.",
    )
    surface: WatermarkSurface = Field(
        default="mcp",
        description="Provenance surface code.",
    )
    mode: WatermarkMode = Field(
        default="auto",
        description="Watermark carrier mode.",
    )
    channel: str | None = Field(
        default=None,
        description="Distribution channel tag.",
    )
    install_fp: str | None = Field(
        default=None,
        description="Installation fingerprint override.",
    )
    key: str | None = Field(
        default=None,
        description="HMAC key.",
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier.",
    )


class WatermarkEmbedResponse(McpOutputModel):
    """Structured output for `eprjphys_watermark_embed`."""

    ok: bool = True
    mode: str | None = None
    carrier: str | None = None
    seal: str | None = None
    payload: dict[str, Any] | None = None
    watermarked_text: str | None = None


class WatermarkExtractRequest(McpRequestModel):
    """Input schema for `eprjphys_watermark_extract`."""

    src_path: str | None = Field(
        default=None,
        description="Filesystem path of the file/archive to inspect (exclusive with `text`).",
        json_schema_extra=path_extra(),
    )
    text: str | None = Field(
        default=None,
        description="Inline watermarked string to decode and verify (exclusive with `src_path`).",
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
        description="Result detail.",
    )


class WatermarkExtractResponse(McpOutputModel):
    """Structured output for `eprjphys_watermark_extract`."""

    ok: bool = True
    found: bool = False
    verified: bool = False
    payload: dict[str, Any] | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


__all__ = [
    "VcsCommitRequest",
    "VcsCommitResponse",
    "VcsDiffRequest",
    "VcsDiffResponse",
    "VcsLockRequest",
    "VcsLockResponse",
    "VcsLocksRequest",
    "VcsLocksResponse",
    "VcsLogRequest",
    "VcsLogResponse",
    "VcsStatusRequest",
    "VcsStatusResponse",
    "VcsUnlockRequest",
    "VcsUnlockResponse",
    "WatermarkEmbedRequest",
    "WatermarkEmbedResponse",
    "WatermarkExtractRequest",
    "WatermarkExtractResponse",
    "WatermarkMode",
    "WatermarkSurface",
]
