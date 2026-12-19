"""Progressive MCP tool registry, schema validator, and raw API invoke guardrail policy.

Provides:
- ``ToolDefinitionRegistry``: immutable tool definitions with progressive
  exposure (high-level semantic tools by default; raw escape-hatch tools hidden
  unless ``expose_raw=True``), automatic common parameter injection
  (``response_detail``, ``target_client_id``, ``target_document_uuid``), and
  pre-dispatch JSON-schema argument validation.
- ``ApiInvokePolicy``: even when raw API invocation is enabled, blocks
  invariant-breaking calls (such as mutating geometry/placement/copper
  coordinates directly via raw ``modify``) while allowing safe metadata-only
  updates, returning actionable errors pointing to the proper semantic tool.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

RESPONSE_DETAIL_PARAM_SCHEMA: dict[str, Any] = {
    "type": "string",
    "enum": ["compact", "full"],
    "default": "compact",
    "description": (
        "Response verbosity: 'compact' (default) omits bulky fields; 'full' includes full payload."
    ),
}

TARGET_CLIENT_ID_PARAM_SCHEMA: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "pattern": r"\S",
    "description": (
        "Explicit target EDA window client_id (required when multiple pages are online)."
    ),
}

TARGET_DOCUMENT_UUID_PARAM_SCHEMA: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "pattern": r"\S",
    "description": "Explicit target EDA document UUID (required when multiple pages are online).",
}

_RESULT_READ_TOOL_NAMES: frozenset[str] = frozenset(
    {"result_read", "eprjphys_result_read", "eprjphys_xref_slice"}
)

GEOMETRY_MUTATION_KEYS: frozenset[str] = frozenset(
    {
        "x",
        "y",
        "rotation",
        "mirror",
        "width",
        "pts",
        "points",
        "startx",
        "starty",
        "endx",
        "endy",
        "hole",
        "holediameter",
        "diameter",
        "drill",
        "drilldiameter",
        "layer",
        "layerid",
        "polygon",
        "contour",
    }
)

DEFAULT_PROTECTED_API_MAP: dict[str, tuple[str, str]] = {
    "eda.pcb_primitivevia.create": ("PROTECTED_COPPER_API", "eprjphys_remedy_propose"),
    "eda.pcb_primitivevia.delete": ("PROTECTED_COPPER_API", "eprjphys_remedy_propose"),
    "eda.pcb_primitiveline.create": ("PROTECTED_COPPER_API", "eprjphys_remedy_propose"),
    "eda.pcb_primitiveline.delete": ("PROTECTED_COPPER_API", "eprjphys_remedy_propose"),
    "eda.pcb_primitivepolygon.create": ("PROTECTED_COPPER_API", "eprjphys_remedy_propose"),
    "eda.pcb_primitivepolygon.delete": ("PROTECTED_COPPER_API", "eprjphys_remedy_propose"),
    "eda.pcb_primitivecomponent.create": ("PROTECTED_PLACEMENT_API", "eprjphys_remedy_propose"),
    "eda.pcb_primitivecomponent.delete": ("PROTECTED_PLACEMENT_API", "eprjphys_remedy_propose"),
    "eda.sch_primitivecomponent.create": ("PROTECTED_PLACEMENT_API", "eprjphys_remedy_propose"),
    "eda.pcb_drc.setrules": ("PROTECTED_PCB_RULE_API", "eprjphys_board_sanity"),
    "eda.pcb_layer.modify": ("PROTECTED_PCB_LAYER_API", "eprjphys_board_sanity"),
    "eda.pcb_layer.delete": ("PROTECTED_PCB_LAYER_API", "eprjphys_board_sanity"),
}


class ToolArgumentError(ValueError):
    """Pre-dispatch validation error guaranteeing ``executed=False``."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "INVALID_ARGUMENT",
        field_name: str | None = None,
        details: dict[str, Any] | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field_name
        self.executed = False
        self.details = dict(details) if details is not None else {}
        self.hint = hint

    def to_error_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "error_code": self.code,
            "error": self.message,
            "executed": False,
        }
        if self.field is not None:
            out["field"] = self.field
        if self.hint is not None:
            out["hint"] = self.hint
        if self.details:
            out["details"] = dict(self.details)
        return out


class PolicyViolationError(ValueError):
    """Raised when ``ApiInvokePolicy`` blocks an invariant-breaking raw API call."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PROTECTED_API_BLOCKED",
        api_path: str,
        recommended_tool: str,
        forbidden_fields: Sequence[str] = (),
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.api_path = api_path
        self.recommended_tool = recommended_tool
        self.forbidden_fields = tuple(forbidden_fields)
        self.executed = False
        self.details = dict(details) if details is not None else {}

    def to_error_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "error_code": self.code,
            "error": self.message,
            "executed": False,
            "api_path": self.api_path,
            "recommended_tool": self.recommended_tool,
        }
        if self.forbidden_fields:
            out["forbidden_fields"] = list(self.forbidden_fields)
        if self.details:
            out["details"] = dict(self.details)
        return out


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """Immutable normalized definition for a single MCP tool."""

    name: str
    description: str
    input_schema: dict[str, Any]
    raw: bool = False
    inject_response_detail: bool = True
    inject_target_params: bool = True
    read_only: bool = False

    def to_mcp_dict(self, *, schema_key: str = "inputSchema") -> dict[str, Any]:
        schema = copy.deepcopy(self.input_schema)
        # Internally handles are expanded before validation. Clients validate the original call.
        props = schema["properties"]
        for key in ("board_path", "before_board_path"):
            if key in schema.get("required", ()) and "board_ref" in props:
                schema["required"].remove(key)
                choices = [{"required": [key]}, {"required": ["board_ref"]}]
                if "page_ref" in props:
                    choices.append({"required": ["page_ref", "offset"]})
                if "patch_refs" in props:
                    choices.append({"required": ["patch_refs"], "properties": {
                        "patch_refs": {"minItems": 1}
                    }})
                if "patch_ref" in props:
                    choices.append({"required": ["patch_ref"]})
                schema["anyOf"] = choices
        return {
            "name": self.name,
            "description": self.description,
            schema_key: schema,
        }


def _normalize_schema(
    name: str,
    raw_schema: Mapping[str, Any],
    *,
    inject_response_detail: bool,
    inject_target_params: bool,
) -> dict[str, Any]:
    if not isinstance(raw_schema, Mapping) or raw_schema.get("type") != "object":
        raise ValueError(f"Tool '{name}' input_schema must be an object schema.")

    schema = copy.deepcopy(dict(raw_schema))
    props = dict(schema.get("properties") or {})

    if inject_response_detail and name not in _RESULT_READ_TOOL_NAMES:
        props.setdefault("response_detail", copy.deepcopy(RESPONSE_DETAIL_PARAM_SCHEMA))

    if inject_target_params:
        props["target_client_id"] = copy.deepcopy(TARGET_CLIENT_ID_PARAM_SCHEMA)
        props["target_document_uuid"] = copy.deepcopy(TARGET_DOCUMENT_UUID_PARAM_SCHEMA)

    schema["type"] = "object"
    schema["properties"] = props
    if "required" in schema:
        schema["required"] = list(schema["required"])
    return schema


def _validate_value_against_schema(
    field_name: str,
    value: Any,
    prop_schema: Mapping[str, Any],
) -> None:
    expected_type = prop_schema.get("type")
    if expected_type is not None:
        if expected_type == "string":
            if not isinstance(value, str):
                raise ToolArgumentError(
                    f"Field '{field_name}' must be a string.",
                    field_name=field_name,
                )
        elif expected_type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ToolArgumentError(
                    f"Field '{field_name}' must be an integer.",
                    field_name=field_name,
                )
        elif expected_type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ToolArgumentError(
                    f"Field '{field_name}' must be a number.",
                    field_name=field_name,
                )
        elif expected_type == "boolean":
            if not isinstance(value, bool):
                raise ToolArgumentError(
                    f"Field '{field_name}' must be a boolean.",
                    field_name=field_name,
                )
        elif expected_type == "array":
            if not isinstance(value, list):
                raise ToolArgumentError(
                    f"Field '{field_name}' must be an array.",
                    field_name=field_name,
                )
            item_schema = prop_schema.get("items")
            if isinstance(item_schema, Mapping):
                for idx, elem in enumerate(value):
                    _validate_value_against_schema(f"{field_name}[{idx}]", elem, item_schema)
        elif expected_type == "object" and not isinstance(value, dict):
            raise ToolArgumentError(
                f"Field '{field_name}' must be an object.",
                field_name=field_name,
            )

    if "enum" in prop_schema and value not in prop_schema["enum"]:
        raise ToolArgumentError(
            f"Field '{field_name}' must be one of {prop_schema['enum']!r}, got {value!r}.",
            field_name=field_name,
            details={"allowed": list(prop_schema["enum"])},
        )

    if isinstance(value, str):
        min_len = prop_schema.get("minLength")
        if isinstance(min_len, int) and len(value) < min_len:
            raise ToolArgumentError(
                f"Field '{field_name}' must have length >= {min_len}.",
                field_name=field_name,
            )
        pattern = prop_schema.get("pattern")
        if isinstance(pattern, str) and re.search(pattern, value) is None:
            raise ToolArgumentError(
                f"Field '{field_name}' does not match required pattern {pattern!r}.",
                field_name=field_name,
            )

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = prop_schema.get("minimum")
        if minimum is not None and value < minimum:
            raise ToolArgumentError(
                f"Field '{field_name}' must be >= {minimum}, got {value}.",
                field_name=field_name,
            )
        maximum = prop_schema.get("maximum")
        if maximum is not None and value > maximum:
            raise ToolArgumentError(
                f"Field '{field_name}' must be <= {maximum}, got {value}.",
                field_name=field_name,
            )


class ToolDefinitionRegistry:
    """Central registry managing progressive tool exposure and schema validation."""

    def __init__(self, tools: Sequence[ToolDefinition] = ()) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._order: list[str] = []
        for tool in tools:
            self.register(tool)

    def register(self, tool: ToolDefinition) -> ToolDefinition:
        """Register and normalize a tool definition (fail-fast on duplicates)."""
        name = tool.name.strip()
        if not name:
            raise ValueError("Tool name must be non-empty.")
        if name in self._tools:
            raise ValueError(f"Duplicate tool registration: '{name}'.")

        normalized_schema = _normalize_schema(
            name,
            tool.input_schema,
            inject_response_detail=tool.inject_response_detail,
            inject_target_params=tool.inject_target_params,
        )
        normalized = ToolDefinition(
            name=name,
            description=tool.description,
            input_schema=normalized_schema,
            raw=tool.raw,
            inject_response_detail=tool.inject_response_detail,
            inject_target_params=tool.inject_target_params,
            read_only=tool.read_only,
        )
        self._tools[name] = normalized
        self._order.append(name)
        return normalized

    def register_many(self, tools: Sequence[ToolDefinition]) -> None:
        for tool in tools:
            self.register(tool)

    def register_from_manifest(
        self,
        manifest: Sequence[Mapping[str, Any]],
        *,
        raw_names: frozenset[str] = frozenset(),
        read_only_names: frozenset[str] = frozenset(),
    ) -> None:
        """Import legacy manifest dicts (`name`, `description`, `input_schema`/`inputSchema`)."""
        for entry in manifest:
            name = str(entry["name"])
            schema = entry.get("input_schema") or entry.get("inputSchema")
            if not isinstance(schema, Mapping):
                raise ValueError(f"Manifest entry '{name}' missing object schema.")
            self.register(
                ToolDefinition(
                    name=name,
                    description=str(entry.get("description", "")),
                    input_schema=dict(schema),
                    raw=bool(entry.get("raw", name in raw_names)),
                    read_only=bool(entry.get("read_only", name in read_only_names)),
                )
            )

    def get(self, name: str, *, expose_raw: bool = False) -> ToolDefinition | None:
        tool = self._tools.get(name)
        if tool is None:
            return None
        if tool.raw and not expose_raw:
            return None
        return tool

    def is_tool_allowed(self, name: str, *, expose_raw: bool = False) -> bool:
        return self.get(name, expose_raw=expose_raw) is not None

    def raw_tool_names(self) -> frozenset[str]:
        return frozenset(name for name, tool in self._tools.items() if tool.raw)

    def exposed_tool_names(self, *, expose_raw: bool = False) -> tuple[str, ...]:
        return tuple(
            name
            for name in self._order
            if expose_raw or not self._tools[name].raw
        )

    def list_tools(
        self,
        *,
        expose_raw: bool = False,
        schema_key: str = "inputSchema",
        include: frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return normalized tool descriptors respecting progressive exposure."""
        return [
            self._tools[name].to_mcp_dict(schema_key=schema_key)
            for name in self._order
            if include is None or name in include
            if expose_raw or not self._tools[name].raw
        ]

    def validate_arguments(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        expose_raw: bool = False,
    ) -> dict[str, Any]:
        """Validate and normalize tool arguments against the registered schema."""
        tool = self._tools.get(name)
        if tool is None:
            raise ToolArgumentError(
                f"Unknown tool '{name}'.",
                code="UNKNOWN_TOOL",
                field_name="name",
            )
        if tool.raw and not expose_raw:
            raise ToolArgumentError(
                f"Raw tool '{name}' is hidden unless expose_raw=True.",
                code="RAW_TOOL_DISABLED",
                field_name="name",
                hint="Use high-level semantic tools instead, or enable expose_raw explicitly.",
            )

        if arguments is None:
            args_dict: dict[str, Any] = {}
        elif isinstance(arguments, Mapping):
            args_dict = copy.deepcopy(dict(arguments))
        else:
            raise ToolArgumentError(
                f"Arguments for tool '{name}' must be a JSON object.",
                code="INVALID_ARGUMENT",
            )

        schema = tool.input_schema
        props: Mapping[str, Any] = schema.get("properties", {})
        required: Sequence[str] = schema.get("required", ())
        additional_allowed = schema.get("additionalProperties", True)

        for req_key in required:
            if req_key not in args_dict or args_dict[req_key] is None:
                raise ToolArgumentError(
                    f"Missing required argument '{req_key}' for tool '{name}'.",
                    field_name=req_key,
                )

        if additional_allowed is False:
            unknown = sorted(k for k in args_dict if k not in props)
            if unknown:
                raise ToolArgumentError(
                    f"Unexpected argument(s) {unknown} for tool '{name}'.",
                    field_name=unknown[0],
                    details={"unexpected_fields": unknown, "allowed_fields": sorted(props.keys())},
                )

        validated: dict[str, Any] = {}
        for key, prop_schema in props.items():
            if key in args_dict and args_dict[key] is not None:
                _validate_value_against_schema(key, args_dict[key], prop_schema)
                validated[key] = args_dict[key]
            elif "default" in prop_schema:
                validated[key] = copy.deepcopy(prop_schema["default"])

        if additional_allowed is not False:
            for key, val in args_dict.items():
                if key not in validated and val is not None:
                    validated[key] = val

        return validated


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Result of evaluating a raw API invocation against ``ApiInvokePolicy``."""

    allowed: bool
    api_path: str
    code: str | None = None
    message: str | None = None
    recommended_tool: str | None = None
    forbidden_fields: tuple[str, ...] = field(default_factory=tuple)


class ApiInvokePolicy:
    """Guardrail policy blocking invariant-breaking raw EDA API mutations."""

    def __init__(
        self,
        *,
        protected_apis: Mapping[str, tuple[str, str]] | None = None,
        geometry_keys: frozenset[str] = GEOMETRY_MUTATION_KEYS,
        default_geometry_tool: str = "eprjphys_remedy_propose",
    ) -> None:
        base = dict(DEFAULT_PROTECTED_API_MAP)
        if protected_apis:
            for path, pair in protected_apis.items():
                base[path.strip().lower()] = pair
        self._protected_apis: dict[str, tuple[str, str]] = {
            k.strip().lower(): v for k, v in base.items()
        }
        self._geometry_keys: frozenset[str] = frozenset(k.lower() for k in geometry_keys)
        self._default_geometry_tool = default_geometry_tool

    def check(
        self,
        api_path: str,
        args: Sequence[Any] | None = None,
        kwargs: Mapping[str, Any] | None = None,
    ) -> PolicyDecision:
        """Inspect a raw API invocation and return whether it is allowed."""
        norm_path = str(api_path or "").strip().lower()
        if not norm_path:
            return PolicyDecision(
                allowed=False,
                api_path=str(api_path),
                code="INVALID_API_PATH",
                message="api_path must be a non-empty string.",
                recommended_tool=self._default_geometry_tool,
            )

        if norm_path in self._protected_apis:
            code, recommended = self._protected_apis[norm_path]
            return PolicyDecision(
                allowed=False,
                api_path=api_path,
                code=code,
                message=(
                    f"Direct raw call to '{api_path}' is blocked because it bypasses geometry "
                    f"and physics safety invariants. Use '{recommended}' instead."
                ),
                recommended_tool=recommended,
            )

        if self._is_modify_call(norm_path):
            bad_fields = self._find_geometry_mutation_keys(args=args, kwargs=kwargs)
            if bad_fields:
                return PolicyDecision(
                    allowed=False,
                    api_path=api_path,
                    code="PROTECTED_GEOMETRY_MUTATION",
                    message=(
                        f"Raw modify call '{api_path}' attempted to mutate geometry/placement/"
                        f"copper field(s) {list(bad_fields)}. Metadata-only updates are allowed; "
                        f"for geometry/copper edits use '{self._default_geometry_tool}'."
                    ),
                    recommended_tool=self._default_geometry_tool,
                    forbidden_fields=tuple(bad_fields),
                )

        return PolicyDecision(allowed=True, api_path=api_path)

    def enforce(
        self,
        api_path: str,
        args: Sequence[Any] | None = None,
        kwargs: Mapping[str, Any] | None = None,
    ) -> PolicyDecision:
        """Enforce policy, raising ``PolicyViolationError`` if the call is blocked."""
        decision = self.check(api_path, args=args, kwargs=kwargs)
        if not decision.allowed:
            raise PolicyViolationError(
                decision.message or f"Raw API call '{api_path}' blocked by policy.",
                code=decision.code or "PROTECTED_API_BLOCKED",
                api_path=api_path,
                recommended_tool=decision.recommended_tool or self._default_geometry_tool,
                forbidden_fields=decision.forbidden_fields,
            )
        return decision

    @staticmethod
    def _is_modify_call(norm_path: str) -> bool:
        tail = norm_path.rsplit(".", 1)[-1]
        return tail in {"modify", "update", "move", "setgeometry", "setposition", "patch"}

    def _find_geometry_mutation_keys(
        self,
        *,
        args: Sequence[Any] | None,
        kwargs: Mapping[str, Any] | None,
    ) -> list[str]:
        found: set[str] = set()

        def _scan_mapping(mapping: Mapping[str, Any]) -> None:
            for key, val in mapping.items():
                key_str = str(key)
                if key_str.lower() in self._geometry_keys:
                    found.add(key_str)
                if isinstance(val, Mapping):
                    _scan_mapping(val)
                elif isinstance(val, list):
                    for item in val:
                        if isinstance(item, Mapping):
                            _scan_mapping(item)

        if args:
            for item in args:
                if isinstance(item, Mapping):
                    _scan_mapping(item)
        if kwargs:
            _scan_mapping(kwargs)

        return sorted(found)


__all__ = [
    "ApiInvokePolicy",
    "DEFAULT_PROTECTED_API_MAP",
    "GEOMETRY_MUTATION_KEYS",
    "PolicyDecision",
    "PolicyViolationError",
    "RESPONSE_DETAIL_PARAM_SCHEMA",
    "TARGET_CLIENT_ID_PARAM_SCHEMA",
    "TARGET_DOCUMENT_UUID_PARAM_SCHEMA",
    "ToolArgumentError",
    "ToolDefinition",
    "ToolDefinitionRegistry",
]
