"""Shared schema-driven client-side path anchoring backed by MCP routers.

Core stdlib-only metadata and JSON Schema anchoring live in
`eprjphys.core.path_anchoring` so schemas and CLI commands never depend on
`eprjphys.mcp`.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from types import UnionType
from typing import Annotated, Any, Union, get_args, get_origin

from eprjphys.core.path_anchoring import (
    EMPTY_PATH_SPEC,
    PATH_KIND_ARTIFACT_OR_PATH,
    PATH_KIND_ARTIFACT_OR_PATH_LIST,
    PATH_KIND_PATH,
    PATH_KIND_PATH_LIST,
    PATH_KIND_PLAN_STEPS,
    PATH_KIND_VCS_REF_OR_PATH,
    PATH_METADATA_KEY,
    VALID_PATH_KINDS,
    ToolPathSpec,
    anchor_arguments_from_schema,
    anchor_arguments_with_spec,
    extract_path_spec_from_json_schema,
    path_extra,
)
from eprjphys.core.path_anchoring import (
    merge_specs as _merge_specs,
)


def _iter_nested_model_classes(annotation: Any) -> list[type[Any]]:
    """Unwrap Optional/Union/Annotated type hints to find nested Pydantic model classes."""
    if annotation is None:
        return []
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        return _iter_nested_model_classes(args[0]) if args else []
    if origin is Union or origin is UnionType:
        models: list[type[Any]] = []
        for arg in get_args(annotation):
            models.extend(_iter_nested_model_classes(arg))
        return models
    if isinstance(annotation, type) and hasattr(annotation, "model_fields"):
        return [annotation]
    return []


def extract_path_spec_from_model(
    model_cls: type[Any] | None,
    _seen: frozenset[type[Any]] = frozenset(),
) -> ToolPathSpec:
    """Extract a `ToolPathSpec` directly from a Pydantic request model class."""
    if model_cls is None or model_cls in _seen or not hasattr(model_cls, "model_fields"):
        return EMPTY_PATH_SPEC

    fields: dict[str, str] = {}
    nested: dict[str, ToolPathSpec] = {}
    next_seen = _seen | {model_cls}

    for field_name, field_info in model_cls.model_fields.items():
        extra = field_info.json_schema_extra
        if isinstance(extra, Mapping):
            direct_kind = extra.get(PATH_METADATA_KEY)
            if isinstance(direct_kind, str) and direct_kind in VALID_PATH_KINDS:
                fields[field_name] = direct_kind
                continue

        child_specs: list[ToolPathSpec] = []
        for nested_cls in _iter_nested_model_classes(field_info.annotation):
            child = extract_path_spec_from_model(nested_cls, next_seen)
            if not child.is_empty:
                child_specs.append(child)
        if child_specs:
            nested[field_name] = _merge_specs(child_specs)

    return ToolPathSpec(fields=fields, nested=nested)


@lru_cache(maxsize=1)
def get_tool_path_index() -> Mapping[str, ToolPathSpec]:
    """Lazily build and cache the tool-name -> `ToolPathSpec` index from MCP routers."""
    from eprjphys.mcp.routers import ALL_DOMAIN_ROUTERS

    index: dict[str, ToolPathSpec] = {}
    for router in ALL_DOMAIN_ROUTERS:
        for tool in router.tools:
            spec = extract_path_spec_from_model(tool.request_model)
            index[tool.name] = spec
    return index


@lru_cache(maxsize=1)
def get_fallback_path_spec() -> ToolPathSpec:
    """Build a merged schema-derived descriptor for unregistered/synthetic tool names."""
    index = get_tool_path_index()
    return _merge_specs(list(index.values()))


def _anchor_plan_step_tool(
    step_tool: str,
    step_args: Mapping[str, Any],
    client_cwd: Path,
    resolve: bool,
    reject_empty: bool,
    depth: int,
) -> dict[str, Any]:
    return anchor_tool_arguments(
        step_tool,
        step_args,
        client_cwd,
        resolve=resolve,
        reject_empty=reject_empty,
        preserve_macro_refs=True,
        _depth=depth,
    )


def anchor_tool_arguments(
    tool_name: str | None,
    raw_args: Mapping[str, Any],
    client_cwd: Path,
    *,
    resolve: bool = False,
    reject_empty: bool = False,
    preserve_macro_refs: bool = False,
    _depth: int = 0,
) -> dict[str, Any]:
    """Anchor relative paths in `raw_args` for an MCP tool name using schema metadata."""
    index = get_tool_path_index()
    if tool_name and tool_name in index:
        spec = index[tool_name]
        fallback_mode = False
    else:
        spec = get_fallback_path_spec()
        fallback_mode = True
    return anchor_arguments_with_spec(
        spec,
        raw_args,
        client_cwd,
        resolve=resolve,
        reject_empty=reject_empty,
        preserve_macro_refs=preserve_macro_refs,
        fallback_mode=fallback_mode,
        _depth=_depth,
        plan_step_anchor=_anchor_plan_step_tool,
    )


__all__ = [
    "EMPTY_PATH_SPEC",
    "PATH_KIND_ARTIFACT_OR_PATH",
    "PATH_KIND_ARTIFACT_OR_PATH_LIST",
    "PATH_KIND_PATH",
    "PATH_KIND_PATH_LIST",
    "PATH_KIND_PLAN_STEPS",
    "PATH_KIND_VCS_REF_OR_PATH",
    "PATH_METADATA_KEY",
    "ToolPathSpec",
    "VALID_PATH_KINDS",
    "anchor_arguments_from_schema",
    "anchor_arguments_with_spec",
    "anchor_tool_arguments",
    "extract_path_spec_from_json_schema",
    "extract_path_spec_from_model",
    "get_fallback_path_spec",
    "get_tool_path_index",
    "path_extra",
]
