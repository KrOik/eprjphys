"""Lightweight wire constants shared by the tunnel and the host."""

from collections.abc import Mapping
from typing import Any

STANDARD_PROFILE = "standard"
PCB_PROBES_PROFILE = "pcb-probes"
KIT_READ_NAME = "eprjphys_kit_read"
KIT_WRITE_NAME = "eprjphys_kit_write"
DISPATCH_NAMES = frozenset({KIT_READ_NAME, KIT_WRITE_NAME})
DEFAULT_MCP_PATH: str = "/mcp"
DEFAULT_DYNAMIC_MCP_PATH: str = "/mcp/dynamic"
DEFAULT_STATIC_MCP_PATH: str = "/mcp/static"
DEFAULT_PCB_PROBES_PATH: str = "/mcp/pcb-probes"
CLIENT_BINDING_EXPLICIT_ID_CLAIM: str = "eprjphys_explicit_client_id"


def validate_client_info(method: str, params: Any) -> tuple[str, str] | None:
    """Check initialize identity and optional per-request MCP client metadata."""
    from mcp_types import CLIENT_INFO_META_KEY

    params = params if isinstance(params, Mapping) else {}
    meta = params.get("_meta")
    if method == "initialize":
        info = params.get("clientInfo")
    elif isinstance(meta, Mapping) and CLIENT_INFO_META_KEY in meta:
        info = meta[CLIENT_INFO_META_KEY]
    else:
        return None
    if isinstance(info, Mapping):
        name, version = info.get("name"), info.get("version")
        if all(
            isinstance(v, str) and v.strip() and v.isprintable() and len(v) <= 256
            for v in (name, version)
        ):
            return name, version
    raise ValueError(
        "MCP clientInfo requires a nonempty printable name and version (max 256 characters)."
    )
