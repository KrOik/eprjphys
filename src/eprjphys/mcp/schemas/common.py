"""Common Pydantic v2 request/response schemas and JSON Schema builders for MCP v2.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
or any sibling `schemas/*.py` module so runtime type annotations stay concrete classes
after Cython `.pyd` compilation.
"""

import base64
import binascii
import copy
import json
from collections.abc import Sequence
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

ResponseDetail = Literal["compact", "standard", "full"]


class McpRequestModel(BaseModel):
    """Strict base model for MCP tool input arguments."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=False,
    )


class McpOutputModel(BaseModel):
    """Extensible base model for MCP tool structured outputs."""

    model_config = ConfigDict(
        extra="allow",
        populate_by_name=True,
    )


class EmptyToolRequest(McpRequestModel):
    """Input model for parameterless MCP tools."""


class TargetRoutingMixin(McpRequestModel):
    """Standard session routing and detail-level fields shared by domain request models."""

    target_client_id: str | None = Field(
        default=None,
        description=(
            "Explicit JLC EDA client_id to route live commands to when multiple editor tabs "
            "are connected."
        ),
    )
    target_document_uuid: str | None = Field(
        default=None,
        description=(
            "Explicit PCB document_uuid expected on the selected JLC EDA panel to prevent "
            "cross-tab routing mistakes."
        ),
    )
    response_detail: ResponseDetail = Field(
        default="compact",
        description="Detail tier for structured tool output ('compact', 'standard', or 'full').",
    )


class BoardSourceMixin(TargetRoutingMixin):
    """Common board input selector fields (`board_path`, `board_ref`, `board_token`)."""

    board_path: str | None = Field(
        default=None,
        description="Filesystem path to a saved .eprj3, .epro2, directory, or .kicad_pcb project.",
    )
    board_ref: str | None = Field(
        default=None,
        description="Cached read-only board snapshot handle (c_*) from a prior query.",
    )
    board_token: str | None = Field(
        default=None,
        description="Vault board token synchronized from a connected JLC EDA workspace.",
    )
    pcb_index: int | None = Field(
        default=None,
        ge=1,
        description="1-based PCB document index when a project contains multiple PCBs.",
    )


class CursorPageRequest(McpRequestModel):
    """Standard MCP cursor-based pagination parameters."""

    cursor: str | None = Field(
        default=None,
        description="Opaque continuation cursor from a previous response's nextCursor.",
    )
    limit: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Maximum number of items to return in this page (1..200).",
    )


class ArtifactSpillEnvelope(McpOutputModel):
    """Compact summary returned when a tool output exceeds `MAX_INLINE_CHARS` (24,000 chars)."""

    ok: bool = True
    truncated: Literal[True] = True
    tool: str
    artifact_id: str
    resource_uri: str
    artifact_uri: str
    full_char_count: int
    budget_char_limit: int
    top_level_keys: list[str] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    read_instructions: str


class ToolErrorEnvelope(McpOutputModel):
    """Structured error payload returned inside `CallToolResult(isError=True)`."""

    ok: Literal[False] = False
    error_code: str
    message: str
    recovery_hints: list[str] = Field(default_factory=list)
    correlation_id: str | None = None
    retry_safe: bool = True
    details: dict[str, Any] | None = None


def encode_offset_cursor(offset: int, *, scope: str = "") -> str:
    """Encode a non-negative integer page offset into an opaque URL-safe cursor token."""
    if offset < 0:
        raise ValueError("Pagination offset must be >= 0")
    payload = {"o": int(offset)}
    if scope:
        payload["s"] = scope
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_offset_cursor(cursor: str | None, *, expected_scope: str = "") -> int:
    """Decode an opaque cursor token back into a non-negative integer offset."""
    if cursor is None or not cursor.strip():
        return 0
    token = cursor.strip()
    pad = "=" * ((4 - (len(token) % 4)) % 4)
    try:
        decoded_bytes = base64.urlsafe_b64decode((token + pad).encode("ascii"))
        obj = json.loads(decoded_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise ValueError(f"Invalid pagination cursor {cursor!r}.") from exc

    if (
        not isinstance(obj, dict)
        or not isinstance(obj.get("o"), int)
        or isinstance(obj.get("o"), bool)
    ):
        raise ValueError(f"Malformed pagination cursor {cursor!r}.")
    offset = int(obj["o"])
    if offset < 0:
        raise ValueError(f"Negative offset in pagination cursor {cursor!r}.")
    if expected_scope and obj.get("s", "") != expected_scope:
        raise ValueError(f"Pagination cursor {cursor!r} belongs to a different query scope.")
    return offset


def paginate_sequence(
    items: Sequence[T],
    *,
    cursor: str | None = None,
    limit: int = 50,
    scope: str = "",
) -> tuple[list[T], str | None]:
    """Slice `items` using opaque cursor pagination, returning `(page_items, next_cursor)`."""
    if limit < 1:
        raise ValueError("limit must be >= 1")
    offset = decode_offset_cursor(cursor, expected_scope=scope)
    total = len(items)
    if offset >= total:
        return [], None
    end = offset + limit
    page_items = list(items[offset:end])
    next_cursor = encode_offset_cursor(end, scope=scope) if end < total else None
    return page_items, next_cursor


def build_tool_input_schema(model_cls: type[BaseModel] | None) -> dict[str, Any]:
    """Generate an MCP-compliant JSON Schema (`type: 'object'`) for a request `BaseModel`."""
    if model_cls is None:
        return {"type": "object", "properties": {}, "additionalProperties": True}
    schema = copy.deepcopy(model_cls.model_json_schema(by_alias=True))
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return schema


def build_tool_output_schema(
    model_cls: type[BaseModel] | None,
    *,
    allow_artifact_spill: bool = True,
) -> dict[str, Any] | None:
    """Generate an MCP-compliant `outputSchema` (`type: 'object'`) for a response `BaseModel`.

    When `allow_artifact_spill` is True, wraps the concrete response schema in an
    `anyOf` union with `ArtifactSpillEnvelope` (hoisting `$defs` to root) so
    `mcp.ClientSession(validate_tool_results=True)` validates both inline results
    and `>24 KB` artifact-spilled summaries seamlessly.
    """
    if model_cls is None:
        return None

    primary = copy.deepcopy(model_cls.model_json_schema(by_alias=True))
    primary.setdefault("type", "object")
    if not allow_artifact_spill:
        return primary

    spill = copy.deepcopy(ArtifactSpillEnvelope.model_json_schema(by_alias=True))
    spill.setdefault("type", "object")

    merged_defs: dict[str, Any] = {}
    for branch in (primary, spill):
        defs = branch.pop("$defs", None)
        if isinstance(defs, dict):
            merged_defs.update(defs)

    union_schema: dict[str, Any] = {
        "type": "object",
        "anyOf": [primary, spill],
    }
    if merged_defs:
        union_schema["$defs"] = merged_defs
    return union_schema


__all__ = [
    "ArtifactSpillEnvelope",
    "BoardSourceMixin",
    "CursorPageRequest",
    "EmptyToolRequest",
    "McpOutputModel",
    "McpRequestModel",
    "ResponseDetail",
    "TargetRoutingMixin",
    "ToolErrorEnvelope",
    "build_tool_input_schema",
    "build_tool_output_schema",
    "decode_offset_cursor",
    "encode_offset_cursor",
    "paginate_sequence",
]
