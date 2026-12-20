"""Pydantic v2 request/response schema package for EprjPhys MCP v2.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) in `schemas/*.py`.
"""

from eprjphys.mcp.schemas.common import (
    ArtifactSpillEnvelope,
    BoardSourceMixin,
    CursorPageRequest,
    EmptyToolRequest,
    McpOutputModel,
    McpRequestModel,
    ResponseDetail,
    TargetRoutingMixin,
    ToolErrorEnvelope,
    build_tool_input_schema,
    build_tool_output_schema,
    decode_offset_cursor,
    encode_offset_cursor,
    paginate_sequence,
)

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
