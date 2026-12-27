"""Common Pydantic v2 request/response schemas and JSON Schema builders for MCP v2.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
or any sibling `schemas/*.py` module so runtime type annotations stay concrete classes
after Cython `.pyd` compilation.
"""

from copy import deepcopy
from functools import lru_cache
import base64
import binascii
import json
from collections.abc import Sequence
from typing import Any, ClassVar, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

ResponseDetail = Literal["compact", "standard", "full"]


class McpRequestModel(BaseModel):
    """Strict base model for MCP tool input arguments."""

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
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


class ResultDetailMixin(McpRequestModel):
    """Selectable projection of a structured result."""

    response_detail: ResponseDetail = Field(default="compact", description="Detail.")


class TargetRoutingMixin(ResultDetailMixin):
    """Standard session routing and detail-level fields shared by domain request models."""

    target_client_id: str | None = Field(
        default=None,
        description="EDA tab client ID.",
    )
    target_document_uuid: str | None = Field(
        default=None,
        description="Expected PCB document UUID.",
    )


class BoardSourceMixin(ResultDetailMixin):
    """Common board input selector fields (`board_path`, `board_ref`, `board_token`)."""

    # None means a board is optional. Other tools can name additional valid sources.
    board_source_alternatives: ClassVar[tuple[str, ...] | None] = ()

    @classmethod
    def source_fields(cls) -> tuple[str, ...]:
        if cls.board_source_alternatives is None:
            return ()
        return ("board_path", "board_ref", "board_token", *cls.board_source_alternatives)

    # A property stays a descriptor after Cython compilation. A plain cyfunction
    # would be interpreted by Pydantic as an unannotated model field.
    @property
    def missing_source(self) -> bool:
        """Check at the MCP boundary, after client argument normalization."""
        fields = self.source_fields()
        for key in fields:
            value = getattr(self, key)
            if isinstance(value, str):
                value = value.strip()
            if value:
                return False
        return bool(fields)

    @classmethod
    def describe_sources(cls, schema: dict[str, Any]) -> None:
        fields = cls.source_fields()
        if not fields:
            return
        # Keep a plain object root for clients that reject top-level unions. A
        # matching path plus a handle is legal and checked by the board resolver.
        props = schema["properties"]
        empty = {}
        labels = []
        for key in fields:
            kind = props[key]["type"]
            if isinstance(kind, list):
                kind = next(t for t in kind if t != "null")
            labels.append(key + "=true" if kind == "boolean" else key)
            empty[key] = {
                "string": {"pattern": r"^\s*$"},
                "boolean": {"const": False},
                "number": {"type": "null"},
                "array": {"maxItems": 0},
            }[kind]
        schema["if"] = {"properties": empty}
        schema["then"] = False
        props["board_path"]["description"] += " One of " + "/".join(labels) + "."

    board_path: str | None = Field(
        default=None,
        description="PCB/project file.",
    )
    board_ref: str | None = Field(
        default=None,
        description="PCB snapshot c_*.",
    )
    board_token: str | None = Field(
        default=None,
        description="Workspace token.",
    )


class IndexedBoardSourceMixin(BoardSourceMixin):
    """Offer a project index only when the handler selects and honors a document."""

    pcb_index: int | None = Field(
        default=None,
        ge=1,
        description="PCB, 1-based.",
    )


class CursorPageRequest(McpRequestModel):
    """Standard MCP cursor-based pagination parameters."""

    cursor: str | None = Field(
        default=None,
        description="Continuation cursor.",
    )
    limit: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Max items per page.",
    )


class ArtifactSpillEnvelope(McpOutputModel):
    """Compact summary returned when a tool output exceeds `MAX_INLINE_CHARS` (24,000 chars)."""

    ok: bool = True
    truncated: Literal[True] = True
    tool: str
    artifact_id: str
    resource_uri: str
    artifact_uri: str
    first_chunk_uri: str | None = None
    board_ref: str | None = None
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


def _compact_schema(node: dict[str, Any], *, output: bool = False) -> None:
    """Compact a freshly generated schema without touching data or property names.

    Traverse schema keywords only. A field named "title", a default JSON value, and a
    recursive $ref are data, not children to rewrite or inline.
    """
    node.pop("title", None)
    if output or node.get("default") is None:
        node.pop("default", None)
    if node.get("additionalProperties") is True:
        # Open objects are the JSON Schema default.
        del node["additionalProperties"]
    for keyword in ("properties", "$defs", "patternProperties", "dependentSchemas"):
        for child in node.get(keyword, {}).values():
            if isinstance(child, dict):
                _compact_schema(child, output=output)
    for keyword in ("additionalProperties", "items", "contains", "not", "if", "then", "else"):
        child = node.get(keyword)
        if isinstance(child, dict):
            _compact_schema(child, output=output)
    for keyword in ("prefixItems", "allOf", "anyOf", "oneOf"):
        for child in node.get(keyword, ()):
            if isinstance(child, dict):
                _compact_schema(child, output=output)

    # Type-specific constraints (minimum, items, pattern, ...) do not apply to null.
    # Leave references, composites and non-nullable unions intact.
    variants = node.get("anyOf")
    if not isinstance(variants, list) or len(variants) != 2 or {"type": "null"} not in variants:
        return
    value = variants[0] if variants[1] == {"type": "null"} else variants[1]
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        return
    if value.keys() & {"$ref", "anyOf", "oneOf", "allOf", "not", "if", "const"}:
        return
    if value.keys() & node.keys():
        return
    del node["anyOf"]
    node.update(value)
    node["type"] = [value["type"], "null"]
    if "enum" in value:
        node["enum"] = [*value["enum"], None]


@lru_cache(maxsize=512)
def _wire_schema(model_cls: type[BaseModel], *, output: bool) -> dict[str, Any]:
    # Pydantic generates a fresh graph. Do this once at registration, never per list call.
    schema = model_cls.model_json_schema(by_alias=True)
    schema.pop("description", None)  # The tool already describes its operation.
    for defn in schema.get("$defs", {}).values():
        if isinstance(defn, dict):
            defn.pop("description", None)
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    _compact_schema(schema, output=output)
    return schema


def build_tool_input_schema(model_cls: type[BaseModel] | None) -> dict[str, Any]:
    """Expose the validation constraints, defaults and per-argument help."""
    if model_cls is None:
        return {"type": "object", "properties": {}}
    schema = deepcopy(_wire_schema(model_cls, output=False))
    if issubclass(model_cls, BoardSourceMixin):
        model_cls.describe_sources(schema)
    return schema


def catalog_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Share the compact graph, including units and nested field documentation."""
    return schema


def build_tool_output_schema(
    model_cls: type[BaseModel] | None,
    *,
    allow_artifact_spill: bool = True,
) -> dict[str, Any] | None:
    """Keep typed inline results and avoid repeating a full spill model on every tool.

    Open response models with optional fields already accept artifact summaries. For
    strict models, switch only on the reserved spill marker. The middleware validates
    the complete envelope before sending it, including fields private to the store.
    """
    if model_cls is None:
        return None
    schema = deepcopy(_wire_schema(model_cls, output=True))
    if not allow_artifact_spill:
        return schema

    overlap = schema["properties"].keys() & ArtifactSpillEnvelope.model_fields.keys()
    if (
        not schema.get("required")
        and "additionalProperties" not in schema
        and overlap <= {"ok", "resource_uri", "board_ref"}
        and schema.keys() <= {"properties", "type", "$defs"}
    ):
        return schema

    defs = schema.pop("$defs", None)
    # Both output branches already inherit the object constraint from the root.
    if schema.get("type") == "object":
        schema.pop("type")
    result: dict[str, Any] = {
        "type": "object",
        "if": {"required": ["truncated"], "properties": {"truncated": {"const": True}}},
        "then": {
            "required": ["artifact_id", "resource_uri"],
            "properties": {"artifact_id": {"type": "string"}, "resource_uri": {"type": "string"}},
        },
        "else": schema,
    }
    if defs:
        result["$defs"] = defs
    return result


__all__ = [
    "ArtifactSpillEnvelope",
    "BoardSourceMixin",
    "IndexedBoardSourceMixin",
    "ResultDetailMixin",
    "CursorPageRequest",
    "EmptyToolRequest",
    "McpOutputModel",
    "McpRequestModel",
    "ResponseDetail",
    "TargetRoutingMixin",
    "ToolErrorEnvelope",
    "build_tool_input_schema",
    "build_tool_output_schema",
    "catalog_input_schema",
    "decode_offset_cursor",
    "encode_offset_cursor",
    "paginate_sequence",
]
