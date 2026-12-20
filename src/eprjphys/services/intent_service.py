"""Transport-agnostic `intent` domain service (`draft`, `hydrate`, `glance`, `amend`) and shared
runtime handle/path utilities for `gate`, `remedy`, and `intent` services.

Zero module-level mutable singletons: all handle and artifact operations bind to the explicit
`McpRuntimeContext` (falling back to an isolated per-invocation `HandleStore` only when invoked
directly from Python/CLI without an `McpRuntimeContext`).
"""

import contextlib
import copy
import dataclasses
import json
import os
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys import pipeline
from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    draft_power_intent_from_board,
    draft_power_intent_from_netlist,
    dump_power_intent,
    load_power_intent,
)
from eprjphys.core.payload import compact_value, normalize_path_str, sanitize_error_text
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.handle_store import HandleRecord, HandleStore, HandleStoreError
from eprjphys.mcp.middleware import McpToolError
from eprjphys.mcp.resources import cache_board_geometry_resources
from eprjphys.server.panel import current_bridge

_FALLBACK_HANDLES_LOCK = threading.RLock()
_FALLBACK_HANDLES_BY_RUNTIME: OrderedDict[int, tuple[McpRuntimeContext, HandleStore]] = (
    OrderedDict()
)


def get_runtime_handle_store(runtime: McpRuntimeContext | None) -> HandleStore:
    """Return the instance-scoped `HandleStore` attached to `runtime`."""
    if runtime is None:
        return HandleStore()
    attached = getattr(runtime, "handles", None)
    if isinstance(attached, HandleStore):
        return attached
    with _FALLBACK_HANDLES_LOCK:
        rt_id = id(runtime)
        existing = _FALLBACK_HANDLES_BY_RUNTIME.get(rt_id)
        if existing is not None and existing[0] is runtime:
            _FALLBACK_HANDLES_BY_RUNTIME.move_to_end(rt_id)
            return existing[1]
        while len(_FALLBACK_HANDLES_BY_RUNTIME) >= 32:
            _FALLBACK_HANDLES_BY_RUNTIME.popitem(last=False)
        created = HandleStore()
        _FALLBACK_HANDLES_BY_RUNTIME[rt_id] = (runtime, created)
        return created


def raise_handle_tool_error(exc: HandleStoreError) -> McpToolError:
    """Convert `HandleStoreError` into `McpToolError` preserving its exact `error_code`."""
    details: dict[str, Any] = dict(exc.details)
    if exc.handle is not None:
        details["handle"] = exc.handle
    return McpToolError(
        exc.message,
        error_code=exc.code,
        recovery_hints=[
            "Pass `board_path` to re-load the board and obtain fresh `c_*` / `p_*` handles.",
        ],
        retry_safe=False,
        details=details or None,
    )


def mint_runtime_board_ref(
    runtime: McpRuntimeContext | None,
    board_path: Path | str,
    *,
    pcb_index: int | None = None,
    board_name: str = "",
    fingerprint: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    board: Any = None,
) -> str:
    """Mint or reuse an instance-scoped `c_*` board reference handle on `runtime`."""
    resolved = Path(board_path).resolve()
    eff_name = board_name or resolved.name
    try:
        if runtime is not None and hasattr(runtime, "mint_board_ref"):
            board_ref = str(
                runtime.mint_board_ref(
                    resolved,
                    pcb_index=pcb_index,
                    board_name=eff_name,
                    fingerprint=fingerprint,
                    metadata=metadata,
                )
            )
        else:
            store = get_runtime_handle_store(runtime)
            board_ref = store.register(
                {"board_path": str(resolved), "pcb_index": pcb_index},
                prefix="c",
                payload={
                    "board_path": str(resolved),
                    "pcb_index": pcb_index,
                    "board_name": eff_name,
                },
                fingerprint=fingerprint,
                metadata=metadata,
            )
    except HandleStoreError as exc:
        raise raise_handle_tool_error(exc) from exc

    if runtime is not None and board is not None:
        with contextlib.suppress(Exception):
            cache_board_geometry_resources(runtime.artifacts, board_ref, board)
    return board_ref


def resolve_runtime_board_ref(
    runtime: McpRuntimeContext | None,
    board_ref: str,
) -> HandleRecord:
    """Resolve a `c_*` board handle from `runtime.handles`."""
    try:
        if runtime is not None and hasattr(runtime, "resolve_board_ref"):
            return runtime.resolve_board_ref(board_ref)
        store = get_runtime_handle_store(runtime)
        return store.resolve(board_ref, expected_prefix="c")
    except HandleStoreError as exc:
        raise raise_handle_tool_error(exc) from exc


def mint_runtime_patch_refs(
    runtime: McpRuntimeContext | None,
    board_ref: str,
    patches: list[dict[str, Any]],
    *,
    board_path: Path | str | None = None,
    analysis_net: str | None = None,
) -> list[str]:
    """Mint `p_*` handles for proposed patches and annotate each patch dict with `patch_ref`."""
    if not patches:
        return []
    clean_copies = [copy.deepcopy(dict(p)) for p in patches]
    extra_meta: dict[str, Any] = {}
    if isinstance(analysis_net, str) and analysis_net.strip():
        extra_meta["analysis_net"] = analysis_net.strip()
    try:
        if runtime is not None and hasattr(runtime, "mint_patch_refs"):
            refs = list(
                runtime.mint_patch_refs(
                    board_ref,
                    clean_copies,
                    board_path=board_path,
                    metadata=extra_meta or None,
                )
            )
        else:
            store = get_runtime_handle_store(runtime)
            resolved_path_str = str(Path(board_path).resolve()) if board_path is not None else None
            refs = []
            for idx, item in enumerate(clean_copies):
                fp = canonical_json_fingerprint(item)
                payload: dict[str, Any] = {
                    "board_ref": board_ref,
                    "patch": copy.deepcopy(item),
                }
                if resolved_path_str is not None:
                    payload["board_path"] = resolved_path_str
                p_ref = store.register(
                    {
                        "board_ref": board_ref,
                        "idx": idx,
                        "patch_id": str(item.get("patch_id") or idx),
                        "digest": fp,
                    },
                    prefix="p",
                    payload=payload,
                    fingerprint=fp,
                    metadata={
                        "net": item.get("net"),
                        "kind": item.get("kind"),
                        "patch_id": item.get("patch_id"),
                        **extra_meta,
                    },
                )
                refs.append(p_ref)
    except HandleStoreError as exc:
        raise raise_handle_tool_error(exc) from exc

    for patch_dict, p_ref in zip(patches, refs, strict=False):
        patch_dict["patch_ref"] = p_ref
    return refs


def _resolve_live_panel_board_path(
    runtime: McpRuntimeContext | None,
    *,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> Path | None:
    bridge = (runtime.bridge_server if runtime is not None else None) or current_bridge()
    if bridge is None:
        return None
    lease_mgr = getattr(bridge, "lease_manager", None)
    mailbox = getattr(bridge, "panel_mailbox", None)
    board_cache = getattr(bridge, "board_cache", None)
    if lease_mgr is None or mailbox is None or board_cache is None:
        return None
    peer, _, _ = lease_mgr.resolve_target(
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )
    for panel in mailbox.peers(lease_mgr):
        if panel.get("client_id") == peer.client_id and panel.get("board_token"):
            entry = board_cache.latest(board_token=panel["board_token"])
            managed = getattr(entry, "managed_board_path", None) if entry is not None else None
            if managed and Path(managed).exists():
                return Path(managed).resolve()
    raise McpToolError(
        "Selected JLC EDA panel has not been synchronized yet.",
        error_code="BOARD_NOT_FOUND",
        recovery_hints=[
            "Run `eprjphys_workbench_mirror` first to synchronize the live PCB.",
        ],
    )


def resolve_board_selector(
    runtime: McpRuntimeContext | None,
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
    allow_live_panel: bool = False,
    required: bool = True,
) -> tuple[Path | None, int | None]:
    """Resolve `(board_path, pcb_index)` from `board_path`, `board_ref`, `board_token`, or panel."""
    resolved_path: Path | None = None
    resolved_pcb_index: int | None = pcb_index

    explicit_path: Path | None = None
    if board_path is not None and str(board_path).strip():
        explicit_path = Path(str(board_path).strip()).resolve()

    if board_ref is not None and board_ref.strip():
        rec = resolve_runtime_board_ref(runtime, board_ref.strip())
        raw_ref_path = rec.payload.get("board_path")
        if not isinstance(raw_ref_path, str) or not raw_ref_path.strip():
            raise McpToolError(
                f"Board handle {board_ref!r} has no bound board_path.",
                error_code="HANDLE_CONFLICT",
                retry_safe=False,
            )
        ref_path = Path(raw_ref_path).resolve()
        if explicit_path is not None and explicit_path != ref_path:
            raise McpToolError(
                f"Explicit board_path conflicts with handle {board_ref!r}.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=[
                    "Pass either `board_ref` or `board_path`, or ensure they refer to the same PCB."
                ],
                retry_safe=False,
                details={"handle": board_ref},
            )
        ref_pcb = rec.payload.get("pcb_index")
        if pcb_index is not None and ref_pcb is not None and int(pcb_index) != int(ref_pcb):
            raise McpToolError(
                f"Explicit pcb_index={pcb_index} conflicts with handle {board_ref!r} "
                f"(pcb_index={ref_pcb}).",
                error_code="HANDLE_CONFLICT",
                retry_safe=False,
                details={"handle": board_ref},
            )
        resolved_path = ref_path
        if resolved_pcb_index is None and isinstance(ref_pcb, int):
            resolved_pcb_index = ref_pcb
    elif explicit_path is not None:
        resolved_path = explicit_path
    elif board_token is not None and board_token.strip():
        bridge = (runtime.bridge_server if runtime is not None else None) or current_bridge()
        board_cache = getattr(bridge, "board_cache", None) if bridge is not None else None
        entry = (
            board_cache.latest(board_token=board_token.strip()) if board_cache is not None else None
        )
        managed = getattr(entry, "managed_board_path", None) if entry is not None else None
        if not managed or not Path(managed).exists():
            raise McpToolError(
                f"No synchronized board workspace found for board_token {board_token!r}.",
                error_code="BOARD_NOT_FOUND",
                recovery_hints=[
                    "Synchronize the PCB via `eprjphys_workbench_mirror` or supply `board_path`.",
                ],
            )
        resolved_path = Path(managed).resolve()
    elif allow_live_panel and (target_client_id or target_document_uuid):
        resolved_path = _resolve_live_panel_board_path(
            runtime,
            target_client_id=target_client_id,
            target_document_uuid=target_document_uuid,
        )

    if resolved_path is None and required:
        raise McpToolError(
            "Provide `board_path`, `board_ref`, or `board_token`.",
            error_code="INVALID_ARGUMENT",
            recovery_hints=[
                "Pass `board_path` to a `.epro2`/`.eprj3`/`.kicad_pcb` project or a `c_*` "
                "`board_ref`.",
            ],
        )
    return resolved_path, resolved_pcb_index


def validate_output_file_path(
    raw_path: Any,
    *,
    allowed_suffixes: tuple[str, ...],
    allowed_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Validate an MCP output file path against path traversal, `.git`, and allowed roots."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Output path must be a non-empty string.")
    candidate = Path(raw_path)
    safe_raw = sanitize_error_text(raw_path)
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal ('..') is forbidden in MCP output path: {safe_raw!r}")

    resolved = candidate.resolve()
    if resolved.suffix.lower() not in allowed_suffixes:
        raise ValueError(
            f"MCP output path {safe_raw!r} must have one of extensions {allowed_suffixes}."
        )
    if ".git" in resolved.parts:
        raise ValueError(f"Writing inside .git directory is forbidden: {safe_raw!r}")

    if allowed_roots is None:
        env_root = os.environ.get("EPRJPHYS_MCP_OUTPUT_ROOT")
        if env_root:
            roots = (Path(env_root).resolve(),)
        else:
            roots = (Path.cwd().resolve(), Path(tempfile.gettempdir()).resolve())
    else:
        roots = tuple(r.resolve() for r in allowed_roots)

    if not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError("MCP output path is outside allowed output roots.")
    return resolved


def validate_output_dir_path(
    raw_path: Any,
    *,
    allowed_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Validate an MCP output directory path against traversal, `.git`, and allowed roots."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Output directory path must be a non-empty string.")
    candidate = Path(raw_path)
    safe_raw = sanitize_error_text(raw_path)
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal ('..') is forbidden in MCP output dir: {safe_raw!r}")

    resolved = candidate.resolve()
    if ".git" in resolved.parts:
        raise ValueError(f"Writing inside .git directory is forbidden: {safe_raw!r}")

    if allowed_roots is None:
        env_root = os.environ.get("EPRJPHYS_MCP_OUTPUT_ROOT")
        if env_root:
            roots = (Path(env_root).resolve(),)
        else:
            roots = (Path.cwd().resolve(), Path(tempfile.gettempdir()).resolve())
    else:
        roots = tuple(r.resolve() for r in allowed_roots)

    if not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError("MCP output directory is outside allowed output roots.")
    return resolved


def _construct_power_intent_from_mapping(raw: Mapping[str, Any]) -> PowerIntent:
    rail_fields = {f.name for f in dataclasses.fields(PowerRailIntent)}
    dev_fields = {f.name for f in dataclasses.fields(DevicePowerIntent)}
    rails: list[PowerRailIntent] = []
    for item in raw.get("rails") or []:
        if not isinstance(item, Mapping):
            continue
        item_copy = dict(item)
        if "sink_refs" in item_copy and "load_refs" not in item_copy:
            item_copy["load_refs"] = list(item_copy.pop("sink_refs") or [])
        if "load_currents" in item_copy and "sink_currents" not in item_copy:
            item_copy["sink_currents"] = dict(item_copy.pop("load_currents") or {})
        if "load_weights" in item_copy and "sink_weights" not in item_copy:
            item_copy["sink_weights"] = dict(item_copy.pop("load_weights") or {})
        filtered = {k: v for k, v in item_copy.items() if k in rail_fields}
        rails.append(PowerRailIntent(**filtered))
    devices: list[DevicePowerIntent] = []
    for item in raw.get("devices") or []:
        if not isinstance(item, Mapping):
            continue
        filtered = {k: v for k, v in item.items() if k in dev_fields}
        devices.append(DevicePowerIntent(**filtered))
    return PowerIntent(
        schema_version=str(raw.get("schema_version", "0.1")),
        ambient_temp_c=float(raw.get("ambient_temp_c", 25.0)),
        ground_nets=list(raw.get("ground_nets") or []),
        rails=rails,
        devices=devices,
    )


def run_intent_draft(
    *,
    input_path: str | Path | None = None,
    output_yaml: str | Path | None = None,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    runtime: McpRuntimeContext | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Draft an unconfirmed `power-intent.yaml` from a board project or netlist JSON."""
    resolved_input: Path
    if input_path is not None and str(input_path).strip():
        resolved_input = Path(str(input_path).strip())
    else:
        b_path, _ = resolve_board_selector(
            runtime,
            board_path=board_path,
            board_ref=board_ref,
            board_token=board_token,
            required=False,
        )
        if b_path is None:
            raise McpToolError(
                "Provide `input_path` (or `board_path` / `board_ref`) and `output_yaml`.",
                error_code="INVALID_ARGUMENT",
            )
        resolved_input = b_path

    if output_yaml is None or not str(output_yaml).strip():
        if resolved_input.is_file() and resolved_input.suffix.lower() == ".json":
            net_map = json.loads(resolved_input.read_text(encoding="utf-8"))
            if not isinstance(net_map, dict):
                raise ValueError(
                    "Netlist JSON must map net names to lists of component designators."
                )
            intent = draft_power_intent_from_netlist(net_map)
            source_kind = "netlist_json"
        else:
            board = load_board(resolved_input)
            intent = draft_power_intent_from_board(board)
            source_kind = "kicad_board" if board.source_eda.startswith("kicad") else "jlc_board"
        return {
            "ok": True,
            "source_kind": source_kind,
            "output": None,
            "rails_drafted": len(intent.rails),
            "ground_nets": sorted(intent.ground_nets),
            "unconfirmed_count": intent.unconfirmed_count(),
            "intent": intent.to_compact_dict(include_notes=False),
        }

    validated_yaml = validate_output_file_path(
        str(output_yaml),
        allowed_suffixes=(".yaml", ".yml"),
        allowed_roots=allowed_output_roots,
    )
    if hasattr(pipeline, "run_draft_intent"):
        out = pipeline.run_draft_intent(resolved_input, validated_yaml)
    else:
        board = load_board(resolved_input)
        intent = draft_power_intent_from_board(board)
        dump_power_intent(intent, validated_yaml)
        out = compact_value(
            {
                "source_kind": "jlc_board",
                "output": normalize_path_str(validated_yaml),
                "rails_drafted": len(intent.rails),
                "ground_nets": sorted(intent.ground_nets),
                "unconfirmed_count": intent.unconfirmed_count(),
            },
            keep_keys=frozenset({"source_kind", "output", "rails_drafted", "unconfirmed_count"}),
        )
    return {"ok": True, **out}


def run_intent_hydrate(
    inputs: Sequence[str],
    *,
    output: str | Path | None = None,
    intent_path: str | Path | None = None,
    trust_imported: bool = False,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Import power trees and passive part models into a power intent specification."""
    if not inputs:
        raise McpToolError(
            "Provide at least one model or power-tree file in `inputs`.",
            error_code="INVALID_ARGUMENT",
        )
    validated_out: Path | None = None
    if output is not None and str(output).strip():
        validated_out = validate_output_file_path(
            str(output),
            allowed_suffixes=(".yaml", ".yml"),
            allowed_roots=allowed_output_roots,
        )
    out = pipeline.run_hydrate(
        list(inputs),
        validated_out,
        intent_path=str(intent_path) if intent_path else None,
        trust_imported=bool(trust_imported),
    )
    return {"ok": True, **out}


def run_intent_glance(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    intent_path: str | Path | None = None,
    net: str | None = None,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Read `power-intent.yaml` or auto-drafted rail source/sink roles and load budgets."""
    resolved_board, pcb_idx = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        required=False,
    )
    resolved_intent = (
        Path(str(intent_path).strip())
        if (intent_path is not None and str(intent_path).strip())
        else None
    )

    if resolved_board is None and resolved_intent is None:
        raise McpToolError(
            "Provide at least one of `board_path` (or `board_ref`) or `intent_path`.",
            error_code="INVALID_ARGUMENT",
        )

    board = load_jlc_board(resolved_board) if resolved_board is not None else None
    if hasattr(pipeline, "load_or_draft_intent"):
        intent, source = pipeline.load_or_draft_intent(
            board=board,
            board_path=resolved_board,
            intent_path=resolved_intent,
        )
        roles = (
            pipeline.inspect_rail_roles(board, net=net, intent=intent)
            if (board is not None and hasattr(pipeline, "inspect_rail_roles"))
            else None
        )
    else:
        if resolved_intent is not None and resolved_intent.is_file():
            intent = load_power_intent(resolved_intent)
            source = "file"
        elif board is not None:
            intent = draft_power_intent_from_board(board)
            source = "draft"
        else:
            raise FileNotFoundError(f"Power intent file not found: {resolved_intent}")
        roles = None

    result: dict[str, Any] = {
        "ok": True,
        "source": source,
        "intent_path": normalize_path_str(resolved_intent) if resolved_intent is not None else None,
        "intent": intent.to_compact_dict(include_notes=False),
        "unconfirmed_count": intent.unconfirmed_count(),
        "active_rail_roles": roles,
    }
    if resolved_board is not None and runtime is not None:
        result["board_ref"] = mint_runtime_board_ref(
            runtime,
            resolved_board,
            pcb_index=pcb_idx,
            board_name=board.name if board is not None else resolved_board.name,
            board=board,
        )
    return result


def run_intent_amend(
    intent_data: Mapping[str, Any],
    output_yaml: str | Path,
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    include_notes: bool = False,
    runtime: McpRuntimeContext | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Validate and write `power-intent.yaml`."""
    validated_yaml = validate_output_file_path(
        str(output_yaml),
        allowed_suffixes=(".yaml", ".yml"),
        allowed_roots=allowed_output_roots,
    )
    resolved_board, pcb_idx = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        required=False,
    )
    board = load_jlc_board(resolved_board) if resolved_board is not None else None
    if hasattr(pipeline, "save_intent"):
        saved = pipeline.save_intent(
            dict(intent_data),
            validated_yaml,
            board=board,
            include_notes=include_notes,
        )
    else:
        saved = _construct_power_intent_from_mapping(intent_data)
        dump_power_intent(saved, validated_yaml, include_notes=include_notes)

    result: dict[str, Any] = {
        "ok": True,
        "saved_path": normalize_path_str(validated_yaml),
        "intent": saved.to_compact_dict(include_notes=include_notes),
        "rails_count": len(saved.rails),
        "devices_count": len(saved.devices),
        "unconfirmed_count": saved.unconfirmed_count(),
    }
    if resolved_board is not None and runtime is not None:
        result["board_ref"] = mint_runtime_board_ref(
            runtime,
            resolved_board,
            pcb_index=pcb_idx,
            board_name=board.name if board is not None else resolved_board.name,
            board=board,
        )
    return result


__all__ = [
    "get_runtime_handle_store",
    "mint_runtime_board_ref",
    "mint_runtime_patch_refs",
    "raise_handle_tool_error",
    "resolve_board_selector",
    "resolve_runtime_board_ref",
    "run_intent_amend",
    "run_intent_draft",
    "run_intent_glance",
    "run_intent_hydrate",
    "validate_output_dir_path",
    "validate_output_file_path",
]
