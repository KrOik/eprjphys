"""Declarative multi-step DAG planner with safe reference resolution and JSONL run journal.

Provides:
- Compile-time validation, `${steps.<id>.path}` dependency extraction, forbidden-segment
  guarding (dunder / `__proto__` / `prototype` / `constructor`), Kahn topological wave
  grouping (cycle rejection), and canonical SHA-256 `plan_hash`.
- Write-ahead persistent JSONL run log (caller-supplied path or default under
  `.local/plan_runs/`).
- Safe resume (`resume_run`) that preserves succeeded steps, ONLY resumes `retry_safe=True`
  steps, and refuses to auto-replay uncertain or non-retryable writes.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import uuid
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

STEP_LIMIT: int = 50
RESULT_CHAR_LIMIT: int = 1_000_000
RUN_RESULT_CHAR_LIMIT: int = 8_000_000
LOG_BYTE_LIMIT: int = 10 * 1024 * 1024
DEFAULT_RUN_DIR: Path = Path(".local") / "plan_runs"

DENIED_TOOLS: frozenset[str] = frozenset(
    {
        "eprjphys_plan_run",
        "eprjphys_plan_resume",
        "eprjphys_unsafe_run_solver",
        "eprjphys_unsafe_check_eda_api",
    }
)

FORBIDDEN_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "__proto__",
        "prototype",
        "constructor",
    }
)

RETRY_SAFE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "BRIDGE_BUSY",
        "BRIDGE_OFFLINE",
        "TARGET_REQUIRED",
        "TARGET_OFFLINE",
        "TARGET_NOT_READY",
        "CONTEXT_NOT_READY",
        "PAGE_CHANGE_DECLARATION_REQUIRED",
        "QUEUE_FULL",
        "QUEUE_TIMEOUT",
        "RATE_LIMITED",
    }
)

_PLAN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_STEP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_STEP_REF_PREFIX_RE = re.compile(r"\$\{steps\.")
_STEP_REF_RE = re.compile(r"\$\{steps\.([A-Za-z0-9_-]+)((?:\.[A-Za-z0-9_]+|\[\d+\])*)\}")
_PATH_TOKEN_RE = re.compile(r"\.([A-Za-z0-9_]+)|\[(\d+)\]")

OnFailurePolicy = Literal["abort", "continue"]
StepStatus = Literal["pending", "running", "succeeded", "failed", "blocked", "uncertain"]
RunStatus = Literal["pending", "running", "completed", "failed", "uncertain"]


class DesignPlanError(ValueError):
    """Structured error raised during DAG compilation, reference resolution, or resume."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True, slots=True)
class PlanStepSpec:
    """Declarative input specification for a single DAG plan step."""

    id: str
    tool: str
    arguments: dict[str, Any]
    depends_on: tuple[str, ...] = ()
    on_failure: OnFailurePolicy = "abort"
    read_only: bool = False
    retry_safe: bool | None = None


@dataclass(frozen=True, slots=True)
class CompiledStep:
    """Validated, normalized step inside a compiled DAG plan."""

    id: str
    tool: str
    arguments: dict[str, Any]
    depends_on: tuple[str, ...]
    referenced_steps: tuple[str, ...]
    on_failure: OnFailurePolicy
    read_only: bool
    retry_safe: bool
    index: int


@dataclass(frozen=True, slots=True)
class CompiledPlan:
    """Compiled DAG plan with deterministic topological waves and canonical SHA-256 hash."""

    plan_id: str
    plan_hash: str
    target_document_uuid: str | None
    steps: tuple[CompiledStep, ...]
    waves: tuple[tuple[str, ...], ...]
    order: tuple[str, ...]

    def step_map(self) -> dict[str, CompiledStep]:
        return {step.id: step for step in self.steps}

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "plan_hash": self.plan_hash,
            "target_document_uuid": self.target_document_uuid,
            "steps": [
                {
                    "id": s.id,
                    "tool": s.tool,
                    "arguments": copy.deepcopy(s.arguments),
                    "depends_on": list(s.depends_on),
                    "on_failure": s.on_failure,
                    "read_only": s.read_only,
                    "retry_safe": s.retry_safe,
                }
                for s in self.steps
            ],
            "waves": [list(w) for w in self.waves],
            "order": list(self.order),
        }


@dataclass(slots=True)
class StepRunRecord:
    """Mutable runtime state for one step in a plan execution."""

    step_id: str
    tool: str
    status: StepStatus = "pending"
    read_only: bool = False
    retry_safe: bool = False
    error: str | None = None
    error_code: str | None = None
    result: Any = None
    started_at: str | None = None
    finished_at: str | None = None


@dataclass(slots=True)
class PlanRunState:
    """Runtime execution snapshot of a compiled DAG plan."""

    run_id: str
    plan_id: str
    plan_hash: str
    status: RunStatus
    target_document_uuid: str | None
    waves: list[list[str]]
    order: list[str]
    steps: dict[str, StepRunRecord]
    log_path: str | None
    created_at: str
    updated_at: str
    version: int = 1


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _is_forbidden_segment(segment: str) -> bool:
    return segment in FORBIDDEN_PATH_SEGMENTS or segment.startswith("__")


def _parse_path_tokens(path_expr: str) -> list[str | int]:
    """Parse `.foo[0].bar` into validated keys/indices, rejecting forbidden segments."""
    tokens: list[str | int] = []
    pos = 0
    for match in _PATH_TOKEN_RE.finditer(path_expr):
        if match.start() != pos:
            raise DesignPlanError(
                f"Malformed step reference path segment near {path_expr[pos:]!r}.",
                error_code="STEP_REFERENCE_INVALID",
            )
        pos = match.end()
        key, idx = match.groups()
        if key is not None:
            if _is_forbidden_segment(key):
                raise DesignPlanError(
                    f"Forbidden path segment {key!r} in step reference.",
                    error_code="STEP_REFERENCE_FORBIDDEN",
                )
            tokens.append(key)
        else:
            tokens.append(int(idx))
    if pos != len(path_expr):
        raise DesignPlanError(
            f"Malformed trailing path in step reference: {path_expr[pos:]!r}.",
            error_code="STEP_REFERENCE_INVALID",
        )
    return tokens


def _scan_string_references(text: str) -> list[tuple[str, list[str | int]]]:
    """Extract and validate all `${steps.<id>.path}` references inside a string."""
    prefix_starts = [m.start() for m in _STEP_REF_PREFIX_RE.finditer(text)]
    if not prefix_starts:
        return []

    matches = list(_STEP_REF_RE.finditer(text))
    matched_starts = {m.start() for m in matches}
    for start in prefix_starts:
        if start not in matched_starts:
            snippet = text[start : start + 48]
            raise DesignPlanError(
                f"Malformed step reference syntax near {snippet!r}.",
                error_code="STEP_REFERENCE_INVALID",
            )

    refs: list[tuple[str, list[str | int]]] = []
    for match in matches:
        step_id, path_expr = match.groups()
        tokens = _parse_path_tokens(path_expr)
        refs.append((step_id, tokens))
    return refs


def _collect_references(value: Any) -> list[tuple[str, list[str | int]]]:
    """Recursively scan step arguments for `${steps.<id>.path}` references."""
    refs: list[tuple[str, list[str | int]]] = []
    if isinstance(value, str):
        refs.extend(_scan_string_references(value))
    elif isinstance(value, Mapping):
        for k, v in value.items():
            if isinstance(k, str) and _STEP_REF_PREFIX_RE.search(k):
                raise DesignPlanError(
                    f"Step references are not allowed in argument keys: {k!r}.",
                    error_code="STEP_REFERENCE_INVALID",
                )
            refs.extend(_collect_references(v))
    elif isinstance(value, (list, tuple)):
        for item in value:
            refs.extend(_collect_references(item))
    return refs


def _traverse_safe(root: Any, tokens: Sequence[str | int], *, ref_label: str) -> Any:
    """Safely traverse dicts and lists/tuples ONLY (never getattr on Python objects)."""
    current = root
    for tok in tokens:
        if isinstance(tok, str):
            if _is_forbidden_segment(tok):
                raise DesignPlanError(
                    f"Forbidden path segment {tok!r} in reference {ref_label!r}.",
                    error_code="STEP_REFERENCE_FORBIDDEN",
                )
            if not isinstance(current, Mapping) or tok not in current:
                raise DesignPlanError(
                    f"Reference {ref_label!r} could not resolve key {tok!r}.",
                    error_code="STEP_REFERENCE_MISSING",
                )
            current = current[tok]
        else:
            if not isinstance(current, (list, tuple)) or tok < 0 or tok >= len(current):
                raise DesignPlanError(
                    f"Reference {ref_label!r} index [{tok}] out of bounds.",
                    error_code="STEP_REFERENCE_MISSING",
                )
            current = current[tok]
    return copy.deepcopy(current)


def resolve_step_references(
    value: Any,
    step_results: Mapping[str, Any],
) -> Any:
    """Resolve all `${steps.<id>.path}` placeholders against completed step results."""
    if isinstance(value, str):
        if not _STEP_REF_PREFIX_RE.search(value):
            return value
        _scan_string_references(value)
        full_match = _STEP_REF_RE.fullmatch(value)
        if full_match is not None:
            step_id, path_expr = full_match.groups()
            if step_id not in step_results:
                raise DesignPlanError(
                    f"Referenced step {step_id!r} has no available result.",
                    error_code="STEP_REFERENCE_MISSING",
                )
            tokens = _parse_path_tokens(path_expr)
            return _traverse_safe(step_results[step_id], tokens, ref_label=value)

        def _replace(match: re.Match[str]) -> str:
            step_id, path_expr = match.groups()
            full_ref = match.group(0)
            if step_id not in step_results:
                raise DesignPlanError(
                    f"Referenced step {step_id!r} has no available result.",
                    error_code="STEP_REFERENCE_MISSING",
                )
            tokens = _parse_path_tokens(path_expr)
            resolved = _traverse_safe(step_results[step_id], tokens, ref_label=full_ref)
            if isinstance(resolved, bool):
                return "true" if resolved else "false"
            if isinstance(resolved, (str, int, float)):
                return str(resolved)
            raise DesignPlanError(
                (
                    f"Embedded reference {full_ref!r} resolved to non-scalar type "
                    f"{type(resolved).__name__}."
                ),
                error_code="STEP_REFERENCE_TYPE",
            )

        return _STEP_REF_RE.sub(_replace, value)

    if isinstance(value, Mapping):
        return {k: resolve_step_references(v, step_results) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_step_references(item, step_results) for item in value]
    if isinstance(value, tuple):
        return [resolve_step_references(item, step_results) for item in value]
    return copy.deepcopy(value)


def compute_plan_hash(
    steps: Sequence[CompiledStep],
    *,
    target_document_uuid: str | None = None,
) -> str:
    """Compute canonical SHA-256 hex digest of a normalized plan specification."""
    canonical = {
        "target_document_uuid": target_document_uuid,
        "steps": [
            {
                "id": s.id,
                "tool": s.tool,
                "arguments": s.arguments,
                "depends_on": list(s.depends_on),
                "on_failure": s.on_failure,
                "read_only": s.read_only,
                "retry_safe": s.retry_safe,
            }
            for s in steps
        ],
    }
    return hashlib.sha256(_canonical_json(canonical).encode("utf-8")).hexdigest()


def _coerce_step_spec(
    raw: PlanStepSpec | Mapping[str, Any],
    *,
    read_only_tools: AbstractSet[str] | None,
    target_document_uuid: str | None,
    target_document_tools: AbstractSet[str] | None,
) -> PlanStepSpec:
    if isinstance(raw, PlanStepSpec):
        step_id = raw.id
        tool = raw.tool
        arguments = copy.deepcopy(dict(raw.arguments))
        depends_on = tuple(raw.depends_on)
        on_failure = raw.on_failure
        read_only = raw.read_only
        retry_safe = raw.retry_safe
    elif isinstance(raw, Mapping):
        step_id = str(raw.get("id", ""))
        tool = str(raw.get("tool", ""))
        raw_args = raw.get("arguments", {})
        if raw_args is None:
            raw_args = {}
        if not isinstance(raw_args, Mapping):
            raise DesignPlanError(
                f"Step {step_id!r} arguments must be a JSON object.",
                error_code="STEP_INVALID_ARGUMENTS",
            )
        arguments = copy.deepcopy(dict(raw_args))
        raw_deps = raw.get("depends_on", raw.get("dependsOn", ()))
        if raw_deps is None:
            raw_deps = ()
        if isinstance(raw_deps, str) or not isinstance(raw_deps, Sequence):
            raise DesignPlanError(
                f"Step {step_id!r} depends_on must be a sequence of step IDs.",
                error_code="STEP_INVALID_DEPENDS_ON",
            )
        depends_on = tuple(str(dep) for dep in raw_deps)
        raw_on_failure = str(raw.get("on_failure", raw.get("onFailure", "abort")))
        if raw_on_failure not in ("abort", "continue"):
            raise DesignPlanError(
                f"Step {step_id!r} has invalid on_failure policy {raw_on_failure!r}.",
                error_code="STEP_INVALID_POLICY",
            )
        on_failure = raw_on_failure  # type: ignore[assignment]
        raw_ro = raw.get("read_only", raw.get("readOnly", False))
        read_only = bool(raw_ro)
        raw_rs = raw.get("retry_safe", raw.get("retrySafe"))
        retry_safe = None if raw_rs is None else bool(raw_rs)
    else:
        raise DesignPlanError(
            f"Unsupported step spec type: {type(raw).__name__}.",
            error_code="STEP_INVALID",
        )

    if not _STEP_ID_RE.match(step_id):
        raise DesignPlanError(
            f"Invalid step ID {step_id!r}; must match {_STEP_ID_RE.pattern}.",
            error_code="STEP_INVALID_ID",
        )
    if not tool.strip():
        raise DesignPlanError(
            f"Step {step_id!r} requires a non-empty tool name.",
            error_code="STEP_INVALID_TOOL",
        )
    tool = tool.strip()
    if tool in DENIED_TOOLS:
        raise DesignPlanError(
            f"Tool {tool!r} is forbidden inside declarative design plans.",
            error_code="STEP_TOOL_DENIED",
        )
    # None denotes the independent DAG engine. Even an empty registry is authoritative.
    if read_only_tools is not None:
        if tool not in read_only_tools and (read_only or retry_safe):
            raise DesignPlanError(
                f"Step {step_id!r} cannot mark {tool!r} read_only or retry_safe. "
                "Only tools registered as read-only can claim these flags.",
                error_code="STEP_UNSAFE_POLICY",
            )
        read_only = tool in read_only_tools
    if on_failure == "continue" and not read_only:
        raise DesignPlanError(
            f"Step {step_id!r} cannot use on_failure='continue' on a non-read-only tool.",
            error_code="STEP_CONTINUE_NOT_SAFE",
        )

    if target_document_uuid is not None:
        for key in ("target_document_uuid", "targetDocumentUuid"):
            existing_doc = arguments.get(key)
            if existing_doc is not None and str(existing_doc) != target_document_uuid:
                raise DesignPlanError(
                    f"Step {step_id!r} target_document_uuid {existing_doc!r} conflicts with "
                    f"plan target_document_uuid {target_document_uuid!r}.",
                    error_code="PLAN_DOCUMENT_CONFLICT",
                )
        if target_document_tools is None or tool in target_document_tools:
            arguments.pop("targetDocumentUuid", None)
            arguments["target_document_uuid"] = target_document_uuid

    return PlanStepSpec(
        id=step_id,
        tool=tool,
        arguments=arguments,
        depends_on=depends_on,
        on_failure=on_failure,
        read_only=read_only,
        retry_safe=retry_safe,
    )


def compile_plan(
    plan: Mapping[str, Any] | Sequence[PlanStepSpec | Mapping[str, Any]],
    *,
    plan_id: str | None = None,
    target_document_uuid: str | None = None,
    read_only_tools: AbstractSet[str] | None = None,
    target_document_tools: AbstractSet[str] | None = None,
) -> CompiledPlan:
    """Compile and validate a declarative multi-step DAG plan into topological waves."""
    if isinstance(plan, Mapping):
        raw_steps = plan.get("steps")
        if plan_id is None:
            raw_pid = plan.get("plan_id", plan.get("planId"))
            if raw_pid is not None:
                plan_id = str(raw_pid)
        for key in ("target_document_uuid", "targetDocumentUuid"):
            raw_doc = plan.get(key)
            if raw_doc is not None:
                if target_document_uuid is not None and str(raw_doc) != target_document_uuid:
                    raise DesignPlanError(
                        "Plan target_document_uuid conflicts with the requested target.",
                        error_code="PLAN_DOCUMENT_CONFLICT",
                    )
                target_document_uuid = str(raw_doc)
    else:
        raw_steps = plan

    if not isinstance(raw_steps, Sequence) or isinstance(raw_steps, (str, bytes)):
        raise DesignPlanError("Plan requires a sequence of steps.", error_code="PLAN_INVALID")
    if len(raw_steps) == 0:
        raise DesignPlanError("Plan must contain at least one step.", error_code="PLAN_EMPTY")
    if len(raw_steps) > STEP_LIMIT:
        raise DesignPlanError(
            f"Plan exceeds maximum step limit ({STEP_LIMIT}).",
            error_code="PLAN_STEP_LIMIT",
        )

    if plan_id is not None and not _PLAN_ID_RE.match(plan_id):
        raise DesignPlanError(
            f"Invalid plan_id {plan_id!r}; must match {_PLAN_ID_RE.pattern}.",
            error_code="PLAN_INVALID_ID",
        )

    specs: list[PlanStepSpec] = []
    seen_ids: set[str] = set()
    index_by_id: dict[str, int] = {}
    for idx, raw_step in enumerate(raw_steps):
        spec = _coerce_step_spec(
            raw_step,
            read_only_tools=read_only_tools,
            target_document_uuid=target_document_uuid,
            target_document_tools=target_document_tools,
        )
        if spec.id in seen_ids:
            raise DesignPlanError(
                f"Duplicate step ID {spec.id!r} in plan.",
                error_code="STEP_DUPLICATE_ID",
            )
        seen_ids.add(spec.id)
        index_by_id[spec.id] = idx
        specs.append(spec)

    # Extract dependencies (explicit + implicit via ${steps.<id>.path}) and validate references.
    compiled_steps: list[CompiledStep] = []
    dependents: dict[str, list[str]] = {s.id: [] for s in specs}
    in_degree: dict[str, int] = {s.id: 0 for s in specs}

    for idx, spec in enumerate(specs):
        refs = _collect_references(spec.arguments)
        ref_ids_ordered: list[str] = []
        ref_id_set: set[str] = set()
        for ref_step_id, _tokens in refs:
            if ref_step_id == spec.id:
                raise DesignPlanError(
                    f"Step {spec.id!r} cannot reference its own output.",
                    error_code="STEP_SELF_REFERENCE",
                )
            if ref_step_id not in seen_ids:
                raise DesignPlanError(
                    f"Step {spec.id!r} references unknown step {ref_step_id!r}.",
                    error_code="STEP_REFERENCE_UNKNOWN",
                )
            if ref_step_id not in ref_id_set:
                ref_id_set.add(ref_step_id)
                ref_ids_ordered.append(ref_step_id)

        merged_deps_set: set[str] = set(ref_id_set)
        for dep_id in spec.depends_on:
            if dep_id == spec.id:
                raise DesignPlanError(
                    f"Step {spec.id!r} cannot depend on itself.",
                    error_code="STEP_SELF_REFERENCE",
                )
            if dep_id not in seen_ids:
                raise DesignPlanError(
                    f"Step {spec.id!r} depends on unknown step {dep_id!r}.",
                    error_code="STEP_DEPENDENCY_UNKNOWN",
                )
            merged_deps_set.add(dep_id)

        merged_deps = tuple(sorted(merged_deps_set, key=lambda sid: index_by_id[sid]))
        for dep_id in merged_deps:
            dependents[dep_id].append(spec.id)
        in_degree[spec.id] = len(merged_deps)

        effective_retry_safe = spec.read_only if spec.retry_safe is None else bool(spec.retry_safe)
        compiled_steps.append(
            CompiledStep(
                id=spec.id,
                tool=spec.tool,
                arguments=spec.arguments,
                depends_on=merged_deps,
                referenced_steps=tuple(sorted(ref_ids_ordered, key=lambda sid: index_by_id[sid])),
                on_failure=spec.on_failure,
                read_only=spec.read_only,
                retry_safe=effective_retry_safe,
                index=idx,
            )
        )

    # Kahn's topological sort grouped into deterministic waves.
    waves: list[tuple[str, ...]] = []
    order: list[str] = []
    ready: deque[str] = deque(
        sorted(
            (sid for sid, deg in in_degree.items() if deg == 0),
            key=lambda sid: index_by_id[sid],
        )
    )

    while ready:
        wave_ids = tuple(sorted(ready, key=lambda sid: index_by_id[sid]))
        ready.clear()
        waves.append(wave_ids)
        order.extend(wave_ids)
        next_ready: list[str] = []
        for sid in wave_ids:
            for child in dependents[sid]:
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    next_ready.append(child)
        for sid in sorted(next_ready, key=lambda item: index_by_id[item]):
            ready.append(sid)

    if len(order) != len(compiled_steps):
        cycle_members = [sid for sid, deg in in_degree.items() if deg > 0]
        raise DesignPlanError(
            f"Dependency cycle detected involving steps: {', '.join(cycle_members)}.",
            error_code="STEP_DEPENDENCY_CYCLE",
        )

    plan_hash = compute_plan_hash(compiled_steps, target_document_uuid=target_document_uuid)
    resolved_plan_id = plan_id if plan_id is not None else f"plan-{plan_hash[:12]}"

    return CompiledPlan(
        plan_id=resolved_plan_id,
        plan_hash=plan_hash,
        target_document_uuid=target_document_uuid,
        steps=tuple(compiled_steps),
        waves=tuple(waves),
        order=tuple(order),
    )


def _append_jsonl_event(log_path: Path, event: Mapping[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())


def _classify_result_outcome(
    step: CompiledStep,
    raw_result: Any,
) -> tuple[StepStatus, bool, str | None, str | None]:
    """Classify a returned step payload into (status, retry_safe, error, error_code)."""
    if not isinstance(raw_result, Mapping) or raw_result.get("ok") is not False:
        return "succeeded", step.retry_safe, None, None

    err_code_raw = raw_result.get("error_code") or raw_result.get("errorCode")
    error_code = str(err_code_raw) if err_code_raw is not None else "STEP_FAILED"
    error_msg = str(raw_result.get("error") or raw_result.get("message") or error_code)

    exec_state = raw_result.get("execution_state") or raw_result.get("executionState")
    state_val = raw_result.get("state")
    timed_out = raw_result.get("timeout") is True
    native_pending = (
        raw_result.get("native_pending") is True or raw_result.get("nativePending") is True
    )

    if not step.read_only and (
        exec_state == "uncertain"
        or state_val == "uncertain"
        or timed_out
        or native_pending
        or error_code
        in {
            "EXECUTION_UNCERTAIN",
            "TOOL_TIMEOUT",
            "JOB_CANCELLED",
            "INTERNAL_TOOL_ERROR",
        }
    ):
        return "uncertain", False, error_msg, error_code

    explicit_rs = raw_result.get("retry_safe")
    if explicit_rs is None:
        explicit_rs = raw_result.get("retrySafe")

    if explicit_rs is False:
        retry_safe = False
    elif explicit_rs is True:
        retry_safe = True
    else:
        executed_flag = raw_result.get("executed")
        retry_safe = bool(
            step.read_only
            or step.retry_safe
            or exec_state == "not_applied"
            or (error_code == "INVALID_ARGUMENT" and executed_flag is False)
            or error_code in RETRY_SAFE_ERROR_CODES
        )

    return "failed", retry_safe, error_msg, error_code


def _classify_exception_outcome(
    step: CompiledStep,
    exc: BaseException,
) -> tuple[StepStatus, bool, str, str]:
    """Classify an exception raised by step execution into (status, retry_safe, error, code)."""
    exc_code = getattr(exc, "error_code", None)
    error_code = str(exc_code) if isinstance(exc_code, str) and exc_code else type(exc).__name__
    error_msg = str(exc) or type(exc).__name__

    if step.read_only:
        return "failed", True, error_msg, error_code

    invoked_attr = getattr(exc, "invoked", None)
    retry_safe_attr = getattr(exc, "retry_safe", None)
    if invoked_attr is False and retry_safe_attr is True:
        return "failed", True, error_msg, error_code

    if error_code == "EXECUTION_UNCERTAIN":
        return "uncertain", False, error_msg, error_code

    if step.retry_safe and retry_safe_attr is not False:
        return "failed", True, error_msg, error_code

    return "uncertain", False, error_msg, error_code


def _check_result_budget(step_id: str, result: Any, total_chars: int) -> int:
    try:
        serialized = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise DesignPlanError(
            f"Step {step_id!r} result is not JSON-serializable: {exc}",
            error_code="STEP_RESULT_NOT_JSON",
        ) from exc
    size = len(serialized)
    if size > RESULT_CHAR_LIMIT:
        raise DesignPlanError(
            f"Step {step_id!r} result exceeded {RESULT_CHAR_LIMIT} characters ({size}).",
            error_code="STEP_RESULT_TOO_LARGE",
        )
    new_total = total_chars + size
    if new_total > RUN_RESULT_CHAR_LIMIT:
        raise DesignPlanError(
            f"Plan run results exceeded {RUN_RESULT_CHAR_LIMIT} total characters.",
            error_code="PLAN_RESULT_LIMIT",
        )
    return new_total


class DesignPlanRunner:
    """Executes compiled DAG plans with write-ahead JSONL journaling and safe resume."""

    def __init__(
        self,
        *,
        run_dir: str | Path = DEFAULT_RUN_DIR,
        read_only_tools: AbstractSet[str] | None = None,
    ) -> None:
        self.run_dir = Path(run_dir)
        self.read_only_tools: frozenset[str] | None = (
            frozenset(read_only_tools) if read_only_tools is not None else None
        )

    def default_log_path(self, plan_id: str) -> Path:
        return self.run_dir / f"{plan_id}.jsonl"

    def run(
        self,
        plan: CompiledPlan | Mapping[str, Any] | Sequence[PlanStepSpec | Mapping[str, Any]],
        executor: Callable[[str, dict[str, Any]], Any],
        *,
        log_path: str | Path | None = None,
        read_only_tools: AbstractSet[str] | None = None,
        target_document_tools: AbstractSet[str] | None = None,
        target_document_uuid: str | None = None,
        run_id: str | None = None,
    ) -> PlanRunState:
        """Execute a plan from scratch, persisting every transition to a JSONL run log."""
        eff_ro = self.read_only_tools if read_only_tools is None else frozenset(read_only_tools)
        if isinstance(plan, CompiledPlan) and eff_ro is None and target_document_uuid is None:
            compiled = plan
        else:
            compiled = compile_plan(
                plan.to_dict() if isinstance(plan, CompiledPlan) else plan,
                read_only_tools=eff_ro,
                target_document_tools=target_document_tools,
                target_document_uuid=target_document_uuid,
            )

        target_log = (
            Path(log_path) if log_path is not None else self.default_log_path(compiled.plan_id)
        )
        now = _utc_now_iso()
        resolved_run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"

        state = PlanRunState(
            run_id=resolved_run_id,
            plan_id=compiled.plan_id,
            plan_hash=compiled.plan_hash,
            status="running",
            target_document_uuid=compiled.target_document_uuid,
            waves=[list(w) for w in compiled.waves],
            order=list(compiled.order),
            steps={
                step.id: StepRunRecord(
                    step_id=step.id,
                    tool=step.tool,
                    status="pending",
                    read_only=step.read_only,
                    retry_safe=step.retry_safe,
                )
                for step in compiled.steps
            },
            log_path=str(target_log),
            created_at=now,
            updated_at=now,
        )

        # Start fresh journal for a new run_id (write-ahead header).
        target_log.parent.mkdir(parents=True, exist_ok=True)
        try:
            fh = target_log.open("x", encoding="utf-8")
        except FileExistsError as exc:
            raise DesignPlanError(
                f"Plan run log {target_log.name!r} already exists. Choose a new filename.",
                error_code="PLAN_LOG_EXISTS",
            ) from exc
        with fh:
            header = {
                "event": "plan_started",
                "version": 1,
                "run_id": state.run_id,
                "plan_id": compiled.plan_id,
                "plan_hash": compiled.plan_hash,
                "plan": compiled.to_dict(),
                "timestamp": now,
            }
            fh.write(json.dumps(header, ensure_ascii=False, separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

        return self._execute_waves(
            compiled, state, executor, target_log, catalog=eff_ro is not None
        )

    def load_run(
        self,
        log_path: str | Path,
        *,
        read_only_tools: AbstractSet[str] | None = None,
        target_document_tools: AbstractSet[str] | None = None,
        target_document_uuid: str | None = None,
    ) -> tuple[CompiledPlan, PlanRunState]:
        """Reconstruct a CompiledPlan and PlanRunState from a persistent JSONL run log."""
        path = Path(log_path)
        if not path.is_file():
            raise DesignPlanError(
                f"Plan run log not found: {path}",
                error_code="PLAN_LOG_NOT_FOUND",
            )

        if path.stat().st_size > LOG_BYTE_LIMIT:
            raise DesignPlanError(
                f"Plan run log exceeds maximum size of {LOG_BYTE_LIMIT} bytes: {path}",
                error_code="PLAN_LOG_TOO_LARGE",
            )

        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            raise DesignPlanError(
                f"Plan run log is empty: {path}",
                error_code="PLAN_LOG_CORRUPT",
            )

        events: list[dict[str, Any]] = []
        for idx, line in enumerate(lines, start=1):
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DesignPlanError(
                    f"Corrupt JSONL line {idx} in {path}: {exc}",
                    error_code="PLAN_LOG_CORRUPT",
                ) from exc
            if not isinstance(parsed, dict) or "event" not in parsed:
                raise DesignPlanError(
                    f"Malformed event on line {idx} in {path}.",
                    error_code="PLAN_LOG_CORRUPT",
                )
            events.append(parsed)

        first = events[0]
        if first.get("event") != "plan_started" or first.get("version") != 1:
            raise DesignPlanError(
                "Plan run log missing valid version-1 'plan_started' header.",
                error_code="PLAN_LOG_CORRUPT",
            )

        plan_dict = first.get("plan")
        if not isinstance(plan_dict, Mapping):
            raise DesignPlanError(
                "Plan run log missing plan specification.",
                error_code="PLAN_LOG_CORRUPT",
            )

        eff_ro = self.read_only_tools if read_only_tools is None else frozenset(read_only_tools)
        compiled = compile_plan(
            plan_dict, read_only_tools=eff_ro, target_document_tools=target_document_tools
        )
        if (
            target_document_uuid is not None
            and target_document_uuid != compiled.target_document_uuid
        ):
            raise DesignPlanError(
                "Resume target_document_uuid does not match the original plan.",
                error_code="PLAN_DOCUMENT_CONFLICT",
            )
        stored_hash = str(first.get("plan_hash", ""))
        if stored_hash != compiled.plan_hash:
            raise DesignPlanError(
                (
                    f"Stored plan_hash {stored_hash!r} does not match recomputed hash "
                    f"{compiled.plan_hash!r}."
                ),
                error_code="PLAN_STORE_HASH_MISMATCH",
            )

        created_at = str(first.get("timestamp") or _utc_now_iso())
        state = PlanRunState(
            run_id=str(first.get("run_id", "")),
            plan_id=compiled.plan_id,
            plan_hash=compiled.plan_hash,
            status="running",
            target_document_uuid=compiled.target_document_uuid,
            waves=[list(w) for w in compiled.waves],
            order=list(compiled.order),
            steps={
                step.id: StepRunRecord(
                    step_id=step.id,
                    tool=step.tool,
                    status="pending",
                    read_only=step.read_only,
                    retry_safe=step.retry_safe,
                )
                for step in compiled.steps
            },
            log_path=str(path),
            created_at=created_at,
            updated_at=created_at,
        )

        step_map = compiled.step_map()
        # The header hash does not authenticate subsequent journal events. A started write
        # must never be reset by an edited retry flag, status or plan_resumed event.
        started_writes: set[str] = set()
        for ev in events[1:]:
            ev_type = ev.get("event")
            ts = str(ev.get("timestamp") or state.updated_at)
            state.updated_at = ts

            if ev_type == "plan_resumed":
                state.status = "running"
                for sid in ev.get("reset_steps", ()):
                    if str(sid) in started_writes:
                        raise DesignPlanError(
                            f"Journal resets already invoked write {sid!r}.",
                            error_code="PLAN_RECONCILE_REQUIRED",
                        )
                    rec = state.steps.get(str(sid))
                    if rec is not None:
                        rec.status = "pending"
                        rec.error = None
                        rec.error_code = None
                        rec.started_at = None
                        rec.finished_at = None
            elif ev_type == "step_started":
                sid = str(ev.get("step_id", ""))
                rec = state.steps.get(sid)
                if rec is not None:
                    if eff_ro is not None and not rec.read_only:
                        if rec.status != "pending":
                            raise DesignPlanError(
                                f"Journal repeats write {sid!r}.",
                                error_code="PLAN_RECONCILE_REQUIRED",
                            )
                        started_writes.add(sid)
                    rec.status = "running"
                    rec.started_at = ts
                    rec.finished_at = None
            elif ev_type == "step_finished":
                sid = str(ev.get("step_id", ""))
                rec = state.steps.get(sid)
                if rec is not None:
                    if eff_ro is not None and not rec.read_only:
                        # Resolution fails before step_started, so no write was attempted.
                        reference_failed = (
                            rec.status == "pending"
                            and ev.get("status") == "failed"
                            and ev.get("error_code") == "STEP_REFERENCE_FAILED"
                        )
                        if not reference_failed and (
                            rec.status != "running"
                            or ev.get("status") not in ("succeeded", "failed", "uncertain")
                        ):
                            raise DesignPlanError(
                                f"Invalid journal outcome for write {sid!r}.",
                                error_code="PLAN_RECONCILE_REQUIRED",
                            )
                        rec.retry_safe = reference_failed
                    else:
                        rec.retry_safe = bool(ev.get("retry_safe", rec.retry_safe))
                    rec.status = ev["status"]
                    rec.error = ev.get("error")
                    rec.error_code = ev.get("error_code")
                    rec.result = ev.get("result")
                    rec.finished_at = ts
            elif ev_type == "step_blocked":
                sid = str(ev.get("step_id", ""))
                if sid in started_writes:
                    raise DesignPlanError(
                        f"Journal marks already invoked write {sid!r} as blocked.",
                        error_code="PLAN_RECONCILE_REQUIRED",
                    )
                rec = state.steps.get(sid)
                if rec is not None:
                    rec.status = "blocked"
                    rec.error = ev.get("error")
                    rec.error_code = ev.get("error_code", "STEP_BLOCKED")
                    rec.finished_at = ts
            elif ev_type == "plan_finished":
                state.status = ev["status"]

        # Crash recovery: any step left in 'running' was interrupted mid-flight.
        had_interrupted_write = False
        had_interrupted_read = False
        for sid, rec in state.steps.items():
            if rec.status == "running":
                spec = step_map[sid]
                if spec.read_only:
                    rec.status = "failed"
                    rec.retry_safe = True
                    rec.error = "Read-only step was interrupted before completion."
                    rec.error_code = "PLAN_PROCESS_INTERRUPTED"
                    had_interrupted_read = True
                else:
                    rec.status = "uncertain"
                    rec.retry_safe = False
                    rec.error = "Write step was interrupted mid-execution; reconcile required."
                    rec.error_code = "PLAN_PROCESS_INTERRUPTED"
                    had_interrupted_write = True

        if had_interrupted_write:
            state.status = "uncertain"
        elif had_interrupted_read and state.status == "running":
            state.status = "failed"

        return compiled, state

    def resume_run(
        self,
        log_path: str | Path,
        executor: Callable[[str, dict[str, Any]], Any],
        *,
        read_only_tools: AbstractSet[str] | None = None,
        target_document_tools: AbstractSet[str] | None = None,
        target_document_uuid: str | None = None,
    ) -> PlanRunState:
        """Safely resume an incomplete plan run from its JSONL journal.

        ONLY resets and re-executes `failed` steps with `retry_safe=True` (and `blocked`
        downstream steps). Refuses to auto-replay uncertain runs or non-retryable writes.
        """
        path = Path(log_path)
        compiled, state = self.load_run(
            path,
            read_only_tools=read_only_tools,
            target_document_tools=target_document_tools,
            target_document_uuid=target_document_uuid,
        )

        if state.status == "completed":
            raise DesignPlanError(
                f"Plan run {state.run_id!r} is already completed and will not be replayed.",
                error_code="PLAN_ALREADY_COMPLETED",
            )

        if state.status == "uncertain":
            raise DesignPlanError(
                f"Plan run {state.run_id!r} is uncertain; manual reconciliation required.",
                error_code="PLAN_RECONCILE_REQUIRED",
            )

        for sid in compiled.order:
            rec = state.steps[sid]
            if rec.status == "uncertain":
                raise DesignPlanError(
                    f"Step {sid!r} is in uncertain state; manual reconciliation required.",
                    error_code="PLAN_RECONCILE_REQUIRED",
                )
            if rec.status == "failed" and not rec.retry_safe:
                raise DesignPlanError(
                    (
                        f"Failed step {sid!r} is not retry_safe "
                        f"(error_code={rec.error_code!r}); refusing auto-replay."
                    ),
                    error_code="PLAN_RECONCILE_REQUIRED",
                )

        reset_steps: list[str] = []
        for sid in compiled.order:
            rec = state.steps[sid]
            if rec.status in ("failed", "blocked"):
                rec.status = "pending"
                rec.error = None
                rec.error_code = None
                rec.started_at = None
                rec.finished_at = None
                reset_steps.append(sid)

        now = _utc_now_iso()
        state.status = "running"
        state.updated_at = now
        _append_jsonl_event(
            path,
            {
                "event": "plan_resumed",
                "run_id": state.run_id,
                "plan_id": compiled.plan_id,
                "reset_steps": reset_steps,
                "timestamp": now,
            },
        )
        return self._execute_waves(
            compiled,
            state,
            executor,
            path,
            catalog=read_only_tools is not None or self.read_only_tools is not None,
        )

    def _execute_waves(
        self,
        compiled: CompiledPlan,
        state: PlanRunState,
        executor: Callable[[str, dict[str, Any]], Any],
        log_path: Path,
        *,
        catalog: bool,
    ) -> PlanRunState:
        step_map = compiled.step_map()
        completed_results: dict[str, Any] = {
            sid: rec.result for sid, rec in state.steps.items() if rec.status == "succeeded"
        }
        total_result_chars = sum(
            len(json.dumps(val, ensure_ascii=False, separators=(",", ":")))
            for val in completed_results.values()
        )
        aborted = False

        for wave in compiled.waves:
            for sid in wave:
                rec = state.steps[sid]
                spec = step_map[sid]

                if rec.status == "succeeded":
                    continue

                if aborted:
                    ts = _utc_now_iso()
                    rec.status = "blocked"
                    rec.error = "Blocked by earlier aborting step failure."
                    rec.error_code = "STEP_BLOCKED"
                    rec.finished_at = ts
                    state.updated_at = ts
                    _append_jsonl_event(
                        log_path,
                        {
                            "event": "step_blocked",
                            "run_id": state.run_id,
                            "step_id": sid,
                            "error": rec.error,
                            "error_code": rec.error_code,
                            "timestamp": ts,
                        },
                    )
                    continue

                failed_deps = [
                    dep for dep in spec.depends_on if state.steps[dep].status != "succeeded"
                ]
                if failed_deps:
                    ts = _utc_now_iso()
                    rec.status = "blocked"
                    rec.error = f"Blocked by unfinished dependencies: {', '.join(failed_deps)}."
                    rec.error_code = "STEP_DEPENDENCY_FAILED"
                    rec.finished_at = ts
                    state.updated_at = ts
                    _append_jsonl_event(
                        log_path,
                        {
                            "event": "step_blocked",
                            "run_id": state.run_id,
                            "step_id": sid,
                            "error": rec.error,
                            "error_code": rec.error_code,
                            "timestamp": ts,
                        },
                    )
                    continue

                # Resolve ${steps.<id>.path} references before executing step.
                try:
                    resolved_args = resolve_step_references(spec.arguments, completed_results)
                except DesignPlanError as exc:
                    ts = _utc_now_iso()
                    rec.status = "failed"
                    rec.retry_safe = True
                    rec.error = str(exc)
                    rec.error_code = "STEP_REFERENCE_FAILED"
                    rec.finished_at = ts
                    state.updated_at = ts
                    _append_jsonl_event(
                        log_path,
                        {
                            "event": "step_finished",
                            "run_id": state.run_id,
                            "step_id": sid,
                            "status": rec.status,
                            "retry_safe": rec.retry_safe,
                            "error": rec.error,
                            "error_code": rec.error_code,
                            "result": None,
                            "timestamp": ts,
                        },
                    )
                    if spec.on_failure == "abort":
                        aborted = True
                    continue

                # Write-ahead journal entry BEFORE invoking step executor.
                start_ts = _utc_now_iso()
                rec.status = "running"
                rec.started_at = start_ts
                rec.finished_at = None
                state.updated_at = start_ts
                _append_jsonl_event(
                    log_path,
                    {
                        "event": "step_started",
                        "run_id": state.run_id,
                        "step_id": sid,
                        "tool": spec.tool,
                        "read_only": spec.read_only,
                        "timestamp": start_ts,
                    },
                )

                raw_result: Any = None
                try:
                    raw_result = executor(spec.tool, resolved_args)
                    status, retry_safe, err_msg, err_code = _classify_result_outcome(
                        spec, raw_result
                    )
                    if status == "succeeded":
                        total_result_chars = _check_result_budget(
                            sid, raw_result, total_result_chars
                        )
                except Exception as exc:
                    status, retry_safe, err_msg, err_code = _classify_exception_outcome(spec, exc)
                    raw_result = None

                finish_ts = _utc_now_iso()
                rec.status = status
                rec.retry_safe = retry_safe and (spec.read_only or not catalog)
                rec.error = err_msg
                rec.error_code = err_code
                rec.result = copy.deepcopy(raw_result) if status == "succeeded" else None
                rec.finished_at = finish_ts
                state.updated_at = finish_ts

                _append_jsonl_event(
                    log_path,
                    {
                        "event": "step_finished",
                        "run_id": state.run_id,
                        "step_id": sid,
                        "status": rec.status,
                        "retry_safe": rec.retry_safe,
                        "error": rec.error,
                        "error_code": rec.error_code,
                        "result": rec.result,
                        "timestamp": finish_ts,
                    },
                )

                if status == "succeeded":
                    completed_results[sid] = rec.result
                elif status == "uncertain" or spec.on_failure == "abort":
                    aborted = True

        # Compute final run status.
        statuses = {rec.status for rec in state.steps.values()}
        if "uncertain" in statuses:
            state.status = "uncertain"
        elif statuses == {"succeeded"}:
            state.status = "completed"
        else:
            state.status = "failed"

        done_ts = _utc_now_iso()
        state.updated_at = done_ts
        _append_jsonl_event(
            log_path,
            {
                "event": "plan_finished",
                "run_id": state.run_id,
                "plan_id": compiled.plan_id,
                "status": state.status,
                "timestamp": done_ts,
            },
        )
        return state


__all__ = [
    "DEFAULT_RUN_DIR",
    "DENIED_TOOLS",
    "FORBIDDEN_PATH_SEGMENTS",
    "LOG_BYTE_LIMIT",
    "RESULT_CHAR_LIMIT",
    "RETRY_SAFE_ERROR_CODES",
    "RUN_RESULT_CHAR_LIMIT",
    "STEP_LIMIT",
    "CompiledPlan",
    "CompiledStep",
    "DesignPlanError",
    "DesignPlanRunner",
    "OnFailurePolicy",
    "PlanRunState",
    "PlanStepSpec",
    "RunStatus",
    "StepRunRecord",
    "StepStatus",
    "compile_plan",
    "compute_plan_hash",
    "resolve_step_references",
]
