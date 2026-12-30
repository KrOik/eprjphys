"""Stdlib-only schema-driven client path anchoring primitives.

Shared by `eprjphys.mcp.schemas`, `eprjphys.mcp.path_anchoring`, and
`eprjphys.cli.live_commands` without pulling in MCP routers or solver runtimes.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PATH_METADATA_KEY: str = "x-eprjphys-path"

PATH_KIND_PATH: str = "path"
PATH_KIND_PATH_LIST: str = "path_list"
PATH_KIND_ARTIFACT_OR_PATH: str = "artifact_or_path"
PATH_KIND_ARTIFACT_OR_PATH_LIST: str = "artifact_or_path_list"
PATH_KIND_VCS_REF_OR_PATH: str = "vcs_ref_or_path"
PATH_KIND_PLAN_STEPS: str = "plan_steps"

VALID_PATH_KINDS: frozenset[str] = frozenset(
    {
        PATH_KIND_PATH,
        PATH_KIND_PATH_LIST,
        PATH_KIND_ARTIFACT_OR_PATH,
        PATH_KIND_ARTIFACT_OR_PATH_LIST,
        PATH_KIND_VCS_REF_OR_PATH,
        PATH_KIND_PLAN_STEPS,
    }
)

_ARTIFACT_URI_PREFIX: str = "artifact://"
_ARTIFACT_ID_RE = re.compile(r"^a_[A-Za-z0-9_-]{1,62}$")
_STEP_REF_PREFIX_RE = re.compile(r"\$\{steps\.")
_VCS_BOARD_SUFFIXES: frozenset[str] = frozenset({".epro2", ".eprj", ".eprj3"})
_MAX_PLAN_RECURSION_DEPTH: int = 8

PlanStepAnchor = Callable[[str, Mapping[str, Any], Path, bool, bool, int], dict[str, Any]]


def path_extra(kind: str = PATH_KIND_PATH) -> dict[str, str]:
    """Build a `Field(json_schema_extra=...)` dict declaring client path semantics."""
    if kind not in VALID_PATH_KINDS:
        raise ValueError(f"Unknown path metadata kind: {kind!r}")
    return {PATH_METADATA_KEY: kind}


@dataclass(frozen=True, slots=True)
class ToolPathSpec:
    """Compact descriptor of path-bearing fields for a single tool or nested config."""

    fields: Mapping[str, str]
    nested: Mapping[str, ToolPathSpec]

    @property
    def is_empty(self) -> bool:
        return not self.fields and not self.nested


EMPTY_PATH_SPEC = ToolPathSpec(fields={}, nested={})


def merge_specs(specs: list[ToolPathSpec]) -> ToolPathSpec:
    fields: dict[str, str] = {}
    nested_lists: dict[str, list[ToolPathSpec]] = {}
    for spec in specs:
        for key, kind in spec.fields.items():
            fields.setdefault(key, kind)
        for key, child in spec.nested.items():
            nested_lists.setdefault(key, []).append(child)
    nested = {key: merge_specs(children) for key, children in nested_lists.items()}
    return ToolPathSpec(fields=fields, nested=nested)


def _extract_json_schema_node(
    node: Mapping[str, Any],
    defs: Mapping[str, Any],
    seen_refs: frozenset[str],
) -> ToolPathSpec:
    props = node.get("properties")
    if not isinstance(props, Mapping):
        return EMPTY_PATH_SPEC

    fields: dict[str, str] = {}
    nested: dict[str, ToolPathSpec] = {}
    for field_name, raw_prop in props.items():
        if not isinstance(field_name, str) or not isinstance(raw_prop, Mapping):
            continue
        direct_kind = raw_prop.get(PATH_METADATA_KEY)
        if isinstance(direct_kind, str) and direct_kind in VALID_PATH_KINDS:
            fields[field_name] = direct_kind
            continue

        child_specs: list[ToolPathSpec] = []
        ref = raw_prop.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            def_name = ref.removeprefix("#/$defs/")
            if def_name not in seen_refs and isinstance(defs.get(def_name), Mapping):
                child = _extract_json_schema_node(defs[def_name], defs, seen_refs | {def_name})
                if not child.is_empty:
                    child_specs.append(child)

        if isinstance(raw_prop.get("properties"), Mapping):
            child = _extract_json_schema_node(raw_prop, defs, seen_refs)
            if not child.is_empty:
                child_specs.append(child)

        for branch_key in ("anyOf", "oneOf", "allOf"):
            branches = raw_prop.get(branch_key)
            if not isinstance(branches, list):
                continue
            for branch in branches:
                if not isinstance(branch, Mapping):
                    continue
                b_kind = branch.get(PATH_METADATA_KEY)
                if isinstance(b_kind, str) and b_kind in VALID_PATH_KINDS:
                    fields[field_name] = b_kind
                    child_specs.clear()
                    break
                b_ref = branch.get("$ref")
                if isinstance(b_ref, str) and b_ref.startswith("#/$defs/"):
                    def_name = b_ref.removeprefix("#/$defs/")
                    if def_name not in seen_refs and isinstance(defs.get(def_name), Mapping):
                        child = _extract_json_schema_node(
                            defs[def_name], defs, seen_refs | {def_name}
                        )
                        if not child.is_empty:
                            child_specs.append(child)
                elif isinstance(branch.get("properties"), Mapping):
                    child = _extract_json_schema_node(branch, defs, seen_refs)
                    if not child.is_empty:
                        child_specs.append(child)

        if field_name not in fields and child_specs:
            nested[field_name] = merge_specs(child_specs)

    return ToolPathSpec(fields=fields, nested=nested)


def extract_path_spec_from_json_schema(schema: Mapping[str, Any] | None) -> ToolPathSpec:
    """Extract a `ToolPathSpec` from a tool's generated JSON Schema (`reg.input_schema`)."""
    if not isinstance(schema, Mapping):
        return EMPTY_PATH_SPEC
    defs = schema.get("$defs")
    return _extract_json_schema_node(
        schema,
        defs if isinstance(defs, Mapping) else {},
        frozenset(),
    )


def _anchor_single_path(
    value: Any,
    client_cwd: Path,
    *,
    field_name: str,
    resolve: bool,
    reject_empty: bool,
    preserve_macro_refs: bool,
) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        if reject_empty:
            raise ValueError(f"--{field_name.replace('_', '-')} requires a non-empty path.")
        return value
    if preserve_macro_refs and _STEP_REF_PREFIX_RE.search(stripped):
        return value
    candidate = Path(stripped)
    if candidate.is_absolute():
        return str(candidate.resolve()) if resolve else value
    if resolve:
        return str((client_cwd / candidate).resolve())
    # Do not resolve or normalize '..': the server-side output policy must still see it.
    anchored = client_cwd / candidate
    if not anchored.is_absolute():
        raise ValueError("Drive-relative paths must use the client's current drive.")
    return str(anchored)


def _anchor_artifact_or_path(
    value: Any,
    client_cwd: Path,
    *,
    field_name: str,
    resolve: bool,
    reject_empty: bool,
    preserve_macro_refs: bool,
) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        if reject_empty:
            raise ValueError(f"--{field_name.replace('_', '-')} requires a non-empty path.")
        return value
    if preserve_macro_refs and _STEP_REF_PREFIX_RE.search(stripped):
        return value
    if stripped.startswith(_ARTIFACT_URI_PREFIX):
        return value
    candidate = Path(stripped)
    if candidate.is_absolute():
        return str(candidate.resolve()) if resolve else value
    anchored = client_cwd / candidate
    if _ARTIFACT_ID_RE.match(stripped) and not anchored.is_file():
        return value
    if resolve:
        return str(anchored.resolve())
    if not anchored.is_absolute():
        raise ValueError("Drive-relative paths must use the client's current drive.")
    return str(anchored)


def _anchor_plan_step(
    step: Any,
    client_cwd: Path,
    *,
    resolve: bool,
    reject_empty: bool,
    depth: int,
    plan_step_anchor: PlanStepAnchor | None,
) -> Any:
    if plan_step_anchor is None or not isinstance(step, Mapping):
        return step
    step_tool = step.get("tool")
    step_args = step.get("arguments")
    if not isinstance(step_tool, str) or not isinstance(step_args, Mapping):
        return step
    anchored_args = plan_step_anchor(
        step_tool,
        step_args,
        client_cwd,
        resolve,
        reject_empty,
        depth + 1,
    )
    if anchored_args == step_args:
        return step
    return {**step, "arguments": anchored_args}


def _anchor_plan_steps(
    value: Any,
    client_cwd: Path,
    *,
    resolve: bool,
    reject_empty: bool,
    depth: int,
    plan_step_anchor: PlanStepAnchor | None,
) -> Any:
    if plan_step_anchor is None or depth >= _MAX_PLAN_RECURSION_DEPTH:
        return value
    if isinstance(value, list):
        updated = [
            _anchor_plan_step(
                step,
                client_cwd,
                resolve=resolve,
                reject_empty=reject_empty,
                depth=depth,
                plan_step_anchor=plan_step_anchor,
            )
            for step in value
        ]
        return updated if updated != value else value
    if isinstance(value, Mapping):
        steps = value.get("steps")
        if isinstance(steps, list):
            updated_steps = [
                _anchor_plan_step(
                    step,
                    client_cwd,
                    resolve=resolve,
                    reject_empty=reject_empty,
                    depth=depth,
                    plan_step_anchor=plan_step_anchor,
                )
                for step in steps
            ]
            if updated_steps != steps:
                return {**value, "steps": updated_steps}
    return value


def anchor_arguments_with_spec(
    spec: ToolPathSpec,
    raw_args: Mapping[str, Any],
    client_cwd: Path,
    *,
    resolve: bool = False,
    reject_empty: bool = False,
    preserve_macro_refs: bool = False,
    fallback_mode: bool = False,
    _depth: int = 0,
    plan_step_anchor: PlanStepAnchor | None = None,
) -> dict[str, Any]:
    """Anchor relative paths inside `raw_args` according to `spec`."""
    if spec.is_empty:
        return dict(raw_args)

    updated_args = dict(raw_args)
    vcs_keys: list[str] = []

    for key, kind in spec.fields.items():
        if key not in raw_args:
            continue
        if fallback_mode and key == "output" and not isinstance(raw_args.get("inputs"), list):
            continue

        value = raw_args[key]
        if kind == PATH_KIND_PATH:
            updated_args[key] = _anchor_single_path(
                value,
                client_cwd,
                field_name=key,
                resolve=resolve,
                reject_empty=reject_empty,
                preserve_macro_refs=preserve_macro_refs,
            )
        elif kind == PATH_KIND_PATH_LIST:
            if isinstance(value, list):
                updated_args[key] = [
                    _anchor_single_path(
                        item,
                        client_cwd,
                        field_name=key,
                        resolve=resolve,
                        reject_empty=reject_empty,
                        preserve_macro_refs=preserve_macro_refs,
                    )
                    for item in value
                ]
        elif kind == PATH_KIND_ARTIFACT_OR_PATH:
            updated_args[key] = _anchor_artifact_or_path(
                value,
                client_cwd,
                field_name=key,
                resolve=resolve,
                reject_empty=reject_empty,
                preserve_macro_refs=preserve_macro_refs,
            )
        elif kind == PATH_KIND_ARTIFACT_OR_PATH_LIST:
            if isinstance(value, list):
                updated_args[key] = [
                    _anchor_artifact_or_path(
                        item,
                        client_cwd,
                        field_name=key,
                        resolve=resolve,
                        reject_empty=reject_empty,
                        preserve_macro_refs=preserve_macro_refs,
                    )
                    for item in value
                ]
        elif kind == PATH_KIND_VCS_REF_OR_PATH:
            vcs_keys.append(key)
        elif kind == PATH_KIND_PLAN_STEPS:
            updated_args[key] = _anchor_plan_steps(
                value,
                client_cwd,
                resolve=resolve,
                reject_empty=reject_empty,
                depth=_depth,
                plan_step_anchor=plan_step_anchor,
            )

    if vcs_keys and (not fallback_mode or ("base" in raw_args and "head" in raw_args)):
        for key in vcs_keys:
            value = raw_args[key]
            if not isinstance(value, str) or not value.strip():
                continue
            if preserve_macro_refs and _STEP_REF_PREFIX_RE.search(value.strip()):
                continue
            anchored_str = _anchor_single_path(
                value,
                client_cwd,
                field_name=key,
                resolve=resolve,
                reject_empty=reject_empty,
                preserve_macro_refs=preserve_macro_refs,
            )
            candidate = Path(anchored_str)
            if candidate.is_file() or candidate.suffix.lower() in _VCS_BOARD_SUFFIXES:
                updated_args[key] = str(candidate)
            elif not raw_args.get("repo_root"):
                updated_args["repo_root"] = str(client_cwd.resolve() if resolve else client_cwd)

    for key, child_spec in spec.nested.items():
        nested_val = raw_args.get(key)
        if isinstance(nested_val, Mapping):
            updated_nested = anchor_arguments_with_spec(
                child_spec,
                nested_val,
                client_cwd,
                resolve=resolve,
                reject_empty=reject_empty,
                preserve_macro_refs=preserve_macro_refs,
                fallback_mode=fallback_mode,
                _depth=_depth,
                plan_step_anchor=plan_step_anchor,
            )
            if updated_nested != nested_val:
                updated_args[key] = updated_nested

    return updated_args


def anchor_arguments_from_schema(
    schema: Mapping[str, Any] | None,
    raw_args: Mapping[str, Any],
    client_cwd: Path,
    *,
    resolve: bool = False,
    reject_empty: bool = False,
    preserve_macro_refs: bool = False,
) -> dict[str, Any]:
    """Anchor relative paths in `raw_args` using path metadata from a JSON Schema."""
    spec = extract_path_spec_from_json_schema(schema)
    return anchor_arguments_with_spec(
        spec,
        raw_args,
        client_cwd,
        resolve=resolve,
        reject_empty=reject_empty,
        preserve_macro_refs=preserve_macro_refs,
    )


_merge_specs = merge_specs


__all__ = [
    "EMPTY_PATH_SPEC",
    "PATH_KIND_ARTIFACT_OR_PATH",
    "PATH_KIND_ARTIFACT_OR_PATH_LIST",
    "PATH_KIND_PATH",
    "PATH_KIND_PATH_LIST",
    "PATH_KIND_PLAN_STEPS",
    "PATH_KIND_VCS_REF_OR_PATH",
    "PATH_METADATA_KEY",
    "PlanStepAnchor",
    "ToolPathSpec",
    "VALID_PATH_KINDS",
    "anchor_arguments_from_schema",
    "anchor_arguments_with_spec",
    "extract_path_spec_from_json_schema",
    "merge_specs",
    "path_extra",
]
