"""Transport-agnostic gated raw solver and EDA API policy & execution service.

Zero module-level mutable singletons: `ApiInvokePolicy` instances are bound to
`McpRuntimeContext` (or instantiated per call when None is supplied).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NoReturn

from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)
from eprjphys.services.runtime_contracts import (
    ServiceError as McpToolError,
)
from eprjphys.solvers.plugin_contract import (
    PluginError,
    get_default_solver_registry,
    serialize_solver_result,
)
from eprjphys.solvers.worker_runner import SolverWorkerError, get_default_solver_runner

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
    "eda.pcb_primitivevia.create": ("PROTECTED_COPPER_API", "eprjphys_patch_propose"),
    "eda.pcb_primitivevia.delete": ("PROTECTED_COPPER_API", "eprjphys_patch_propose"),
    "eda.pcb_primitiveline.create": ("PROTECTED_COPPER_API", "eprjphys_patch_propose"),
    "eda.pcb_primitiveline.delete": ("PROTECTED_COPPER_API", "eprjphys_patch_propose"),
    "eda.pcb_primitivepolygon.create": ("PROTECTED_COPPER_API", "eprjphys_patch_propose"),
    "eda.pcb_primitivepolygon.delete": ("PROTECTED_COPPER_API", "eprjphys_patch_propose"),
    "eda.pcb_primitivecomponent.create": ("PROTECTED_PLACEMENT_API", "eprjphys_patch_propose"),
    "eda.pcb_primitivecomponent.delete": ("PROTECTED_PLACEMENT_API", "eprjphys_patch_propose"),
    "eda.sch_primitivecomponent.create": ("PROTECTED_PLACEMENT_API", "eprjphys_patch_propose"),
    "eda.pcb_drc.setrules": ("PROTECTED_PCB_RULE_API", "eprjphys_board_validate"),
    "eda.pcb_layer.modify": ("PROTECTED_PCB_LAYER_API", "eprjphys_board_validate"),
    "eda.pcb_layer.delete": ("PROTECTED_PCB_LAYER_API", "eprjphys_board_validate"),
}


class PolicyViolationError(ValueError):
    """Raised when `ApiInvokePolicy` blocks an invariant-breaking raw API call."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PROTECTED_API_BLOCKED",
        api_path: str,
        recommended_tool: str,
        forbidden_fields: Sequence[str] = (),
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.error_code = code
        self.message = message
        self.api_path = api_path
        self.recommended_tool = recommended_tool
        self.forbidden_fields = tuple(forbidden_fields)
        self.executed = False
        self.details = dict(details) if details is not None else {}
        self.hints = [
            f"Use semantic tool '{recommended_tool}' instead of raw API mutations.",
        ]


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Result of evaluating a raw API invocation against `ApiInvokePolicy`."""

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
        default_geometry_tool: str = "eprjphys_patch_propose",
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
        """Enforce policy, raising `PolicyViolationError` if the call is blocked."""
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


def resolve_runtime_api_policy(runtime: McpRuntimeContext | None) -> ApiInvokePolicy:
    """Return the lifespan-scoped `ApiInvokePolicy` bound to `runtime` (zero globals)."""
    if runtime is None:
        return ApiInvokePolicy()
    existing = getattr(runtime, "api_policy", None)
    if existing is not None and hasattr(existing, "enforce"):
        return existing  # type: ignore[no-any-return]
    fallback = getattr(runtime.artifacts, "_instance_api_policy", None)
    if isinstance(fallback, ApiInvokePolicy):
        return fallback
    created = ApiInvokePolicy()
    if hasattr(runtime, "api_policy"):
        try:
            runtime.api_policy = created  # type: ignore[attr-defined]
            return created
        except AttributeError:
            pass
    runtime.artifacts._instance_api_policy = created  # type: ignore[attr-defined]
    return created


def _raise_policy_mcp_error(exc: PolicyViolationError) -> NoReturn:
    raise McpToolError(
        exc.message,
        error_code=exc.code,
        recovery_hints=[
            f"Use semantic tool `{exc.recommended_tool}` instead of raw API calls.",
        ],
        retry_safe=False,
        details={
            "api_path": exc.api_path,
            "recommended_tool": exc.recommended_tool,
            "forbidden_fields": list(exc.forbidden_fields),
            **exc.details,
        },
    ) from exc


def run_unsafe_kernel(
    plugin_id: str,
    action: str,
    *,
    payload: Mapping[str, Any] | None = None,
    isolated: bool = False,
    timeout_ms: int | None = None,
    include_fields: bool = False,
    policy: ApiInvokePolicy | None = None,
) -> dict[str, Any]:
    """Invoke a registered solver plugin action directly under `ApiInvokePolicy`."""
    active_policy = policy if policy is not None else ApiInvokePolicy()
    payload_dict = dict(payload) if isinstance(payload, Mapping) else {}
    try:
        active_policy.enforce(f"solver.{plugin_id}.{action}", kwargs=payload_dict)
    except PolicyViolationError as exc:
        _raise_policy_mcp_error(exc)

    try:
        if isolated:
            runner = get_default_solver_runner()
            result_data = runner.run(
                plugin_id,
                action,
                payload_dict,
                timeout_ms=timeout_ms,
                include_fields=include_fields,
            )
            return {
                "ok": True,
                "plugin_id": plugin_id,
                "action": action,
                "isolated": True,
                "result": result_data,
            }

        raw_res = get_default_solver_registry().execute(plugin_id, action, payload_dict)
        return {
            "ok": True,
            "plugin_id": plugin_id,
            "action": action,
            "isolated": False,
            "result": serialize_solver_result(raw_res, include_fields=include_fields),
        }
    except SolverWorkerError as exc:
        raise McpToolError(
            str(exc),
            error_code=exc.error_code,
            recovery_hints=[
                "Inspect solver payload/grid size or retry with a larger `timeout_ms`.",
            ],
            retry_safe=exc.error_code in {"SOLVER_WORKER_TIMEOUT", "SOLVER_WORKER_BUSY"},
            details=exc.details,
        ) from exc
    except PluginError as exc:
        raise McpToolError(
            str(exc),
            error_code="SOLVER_PLUGIN_ERROR",
            recovery_hints=[
                "Verify `plugin_id`, `action`, and `payload` against registered solver plugins.",
            ],
            retry_safe=False,
        ) from exc


def run_unsafe_edaapi(
    api_path: str,
    *,
    args: Sequence[Any] | None = None,
    kwargs: Mapping[str, Any] | None = None,
    policy: ApiInvokePolicy | None = None,
) -> dict[str, Any]:
    """Evaluate and invoke a policy-checked raw EDA API escape hatch."""
    active_policy = policy if policy is not None else ApiInvokePolicy()
    call_args = list(args) if isinstance(args, Sequence) and not isinstance(args, str) else []
    call_kwargs = dict(kwargs) if isinstance(kwargs, Mapping) else {}
    try:
        decision = active_policy.enforce(api_path, args=call_args, kwargs=call_kwargs)
    except PolicyViolationError as exc:
        _raise_policy_mcp_error(exc)

    return {
        "ok": True,
        "policy_allowed": decision.allowed,
        "api_path": api_path,
        "args": call_args,
        "kwargs": call_kwargs,
        "note": (
            "Raw API call passed ApiInvokePolicy guardrails; live EDA execution requires "
            "an active JLC EDA Pro bridge peer."
        ),
    }


__all__ = [
    "ApiInvokePolicy",
    "DEFAULT_PROTECTED_API_MAP",
    "GEOMETRY_MUTATION_KEYS",
    "PolicyDecision",
    "PolicyViolationError",
    "resolve_runtime_api_policy",
    "run_unsafe_edaapi",
    "run_unsafe_kernel",
]
