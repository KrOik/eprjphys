"""Transport-agnostic `remedy` domain service (`propose`, `stitch`, `whatif`, `outcome`,
`meander`, `anchors`).

All `board_ref` (`c_*`) and `patch_ref` (`p_*`) handles live in `runtime.handles`, and `whatif`
predictions persist in `runtime.artifacts` so `remedy_outcome` resolves `expected_whatif_ref`
without any module-level global stores.
"""

import contextlib
import copy
import inspect
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys import pipeline
from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.payload import normalize_path_str
from eprjphys.core.units import MM_TO_MIL
from eprjphys.core.watermark import maybe_seal_structured_dict
from eprjphys.orchestration.handle_store import HandleStoreError
from eprjphys.orchestration.what_if import coerce_additive_patch
from eprjphys.patching.models import AdditivePatch, widening_disabled
from eprjphys.report.html_report import PatchStatusEntry
from eprjphys.services.board_selector import (
    paths_match_board_handle,
    resolve_board_handle_record,
    resolve_board_token_path,
)
from eprjphys.services.board_service import compute_board_snapshot_fingerprint
from eprjphys.services.intent_service import (
    get_runtime_handle_store,
    mint_runtime_board_ref,
    mint_runtime_patch_refs,
    raise_handle_tool_error,
    resolve_board_selector,
    resolve_runtime_board_ref,
    validate_output_file_path,
)
from eprjphys.services.output_paths import require_new_output
from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)
from eprjphys.services.runtime_contracts import (
    ServiceError as McpToolError,
)
from eprjphys.services.runtime_contracts import (
    ToolCallContextProtocol as ToolCallContext,
)

_MULTI_NET_SI_PATCH_KINDS: frozenset[str] = frozenset(
    {
        "meander_trace",
        "move_stitching_via",
        "add_keepout_region",
        "split_esd_bypass",
        "add_teardrop_pour",
        "route_anchor_span",
    }
)


def resolve_selected_patch_ref(
    runtime: McpRuntimeContext | None,
    patch_ref: str,
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    net: str | None = None,
) -> tuple[AdditivePatch, str | Path | None, str | None, int | None, str | None]:
    """Resolve, authenticate, and deserialize a single `p_*` handle with conflict checks."""
    clean_ref = patch_ref.strip()
    store = get_runtime_handle_store(runtime)
    try:
        p_rec = store.resolve(clean_ref, expected_prefix="p")
    except HandleStoreError as exc:
        raise raise_handle_tool_error(exc) from exc

    raw_patch = p_rec.payload.get("patch")
    if not isinstance(raw_patch, Mapping):
        raise McpToolError(
            f"Patch handle {clean_ref!r} has malformed payload.",
            error_code="HANDLE_CONFLICT",
            retry_safe=False,
            details={"handle": clean_ref, "reason": "malformed_patch_payload"},
        )

    patch_dict = copy.deepcopy(dict(raw_patch))
    if p_rec.fingerprint is not None:
        actual_fp = canonical_json_fingerprint(patch_dict)
        if actual_fp != p_rec.fingerprint:
            raise McpToolError(
                f"Patch handle {clean_ref!r} payload digest does not match its recorded fingerprint.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=[
                    "Re-run read-only preview (`eprjphys_patch_propose`) to obtain a fresh `patch_ref`."
                ],
                retry_safe=False,
                details={
                    "handle": clean_ref,
                    "reason": "patch_fingerprint_mismatch",
                    "expected_fingerprint": p_rec.fingerprint,
                    "actual_fingerprint": actual_fp,
                },
            )

    handle_board_ref_raw = p_rec.payload.get("board_ref")
    handle_board_ref = (
        str(handle_board_ref_raw).strip()
        if isinstance(handle_board_ref_raw, str) and handle_board_ref_raw.strip()
        else None
    )
    clean_explicit_board_ref = (
        board_ref.strip() if isinstance(board_ref, str) and board_ref.strip() else None
    )
    if (
        clean_explicit_board_ref is not None
        and handle_board_ref is not None
        and clean_explicit_board_ref != handle_board_ref
    ):
        raise McpToolError(
            f"Explicit `board_ref` {clean_explicit_board_ref!r} conflicts with `patch_ref` "
            f"{clean_ref!r} (bound to {handle_board_ref!r}).",
            error_code="HANDLE_CONFLICT",
            retry_safe=False,
            details={
                "handle": clean_ref,
                "reason": "board_ref_conflict",
                "handle_board_ref": handle_board_ref,
                "provided_board_ref": clean_explicit_board_ref,
            },
        )
    inferred_board_ref = clean_explicit_board_ref or handle_board_ref

    handle_board_path_raw = p_rec.payload.get("board_path")
    handle_board_path = (
        Path(handle_board_path_raw).resolve()
        if isinstance(handle_board_path_raw, (str, Path)) and str(handle_board_path_raw).strip()
        else None
    )
    explicit_board_path = (
        Path(board_path).resolve()
        if isinstance(board_path, (str, Path)) and str(board_path).strip()
        else None
    )
    if (
        explicit_board_path is not None
        and handle_board_path is not None
        and not paths_match_board_handle(explicit_board_path, handle_board_path)
    ):
        raise McpToolError(
            f"Explicit `board_path` disagrees with `patch_ref` {clean_ref!r}.",
            error_code="HANDLE_CONFLICT",
            retry_safe=False,
            details={
                "handle": clean_ref,
                "reason": "cross_board_reference",
                "handle_board_path": str(handle_board_path),
                "provided_board_path": str(explicit_board_path),
            },
        )
    inferred_board_path: str | Path | None = (
        board_path if explicit_board_path is not None else handle_board_path
    )

    clean_board_token = (
        board_token.strip() if isinstance(board_token, str) and board_token.strip() else None
    )
    if clean_board_token is not None:
        p_meta = p_rec.metadata if isinstance(p_rec.metadata, Mapping) else {}
        raw_ws_tok = p_meta.get("workspace_token")
        handle_ws_tok = (
            raw_ws_tok.strip() if isinstance(raw_ws_tok, str) and raw_ws_tok.strip() else None
        )
        bound_board_path = handle_board_path
        if handle_board_ref is not None and (handle_ws_tok is None or bound_board_path is None):
            board_rec = resolve_board_handle_record(
                runtime,
                handle_board_ref,
                verify_snapshot=False,
            )
            if handle_ws_tok is None:
                b_meta = board_rec.metadata if isinstance(board_rec.metadata, Mapping) else {}
                raw_b_ws_tok = b_meta.get("workspace_token")
                if isinstance(raw_b_ws_tok, str) and raw_b_ws_tok.strip():
                    handle_ws_tok = raw_b_ws_tok.strip()
            if bound_board_path is None:
                raw_b_path = board_rec.payload.get("board_path")
                if isinstance(raw_b_path, (str, Path)) and str(raw_b_path).strip():
                    bound_board_path = Path(raw_b_path).resolve()

        if handle_ws_tok is not None and clean_board_token != handle_ws_tok:
            raise McpToolError(
                f"Explicit `board_token` {clean_board_token!r} disagrees with `patch_ref` "
                f"{clean_ref!r}.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=[
                    "Pass `patch_ref` alone or supply the matching `board_token`.",
                ],
                retry_safe=False,
                details={
                    "handle": clean_ref,
                    "reason": "board_token_conflict",
                    "handle_workspace_token": handle_ws_tok,
                    "provided_board_token": clean_board_token,
                },
            )

        tok_path = resolve_board_token_path(runtime, clean_board_token)
        target_board_path = bound_board_path or explicit_board_path
        if target_board_path is not None and not (
            paths_match_board_handle(tok_path, target_board_path)
            or paths_match_board_handle(target_board_path, tok_path)
        ):
            raise McpToolError(
                f"Explicit `board_token` {clean_board_token!r} disagrees with `patch_ref` "
                f"{clean_ref!r}.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=[
                    "Pass `patch_ref` alone or supply the matching `board_token`.",
                ],
                retry_safe=False,
                details={
                    "handle": clean_ref,
                    "reason": "board_token_conflict",
                    "handle_board_path": str(target_board_path),
                    "token_board_path": str(tok_path),
                    "provided_board_token": clean_board_token,
                },
            )

    handle_pcb_index_raw = (
        p_rec.payload.get("pcb_index")
        if p_rec.payload.get("pcb_index") is not None
        else p_rec.metadata.get("pcb_index")
    )
    handle_pcb_index = int(handle_pcb_index_raw) if isinstance(handle_pcb_index_raw, int) else None
    if pcb_index is not None and handle_pcb_index is not None and int(pcb_index) != handle_pcb_index:
        raise McpToolError(
            f"Explicit `pcb_index={pcb_index}` conflicts with `patch_ref` {clean_ref!r} "
            f"(bound to pcb_index={handle_pcb_index}).",
            error_code="HANDLE_CONFLICT",
            retry_safe=False,
            details={
                "handle": clean_ref,
                "reason": "pcb_index_conflict",
                "handle_pcb_index": handle_pcb_index,
                "provided_pcb_index": int(pcb_index),
            },
        )
    inferred_pcb_index = pcb_index if pcb_index is not None else handle_pcb_index

    allowed_nets = {
        str(candidate).strip()
        for candidate in (
            p_rec.metadata.get("analysis_net"),
            p_rec.metadata.get("net"),
            patch_dict.get("net"),
        )
        if isinstance(candidate, str) and candidate.strip()
    }
    clean_explicit_net = net.strip() if isinstance(net, str) and net.strip() else None
    if clean_explicit_net is not None and allowed_nets and clean_explicit_net not in allowed_nets:
        raise McpToolError(
            f"Explicit `net` {clean_explicit_net!r} conflicts with `patch_ref` {clean_ref!r}.",
            error_code="HANDLE_CONFLICT",
            retry_safe=False,
            details={
                "handle": clean_ref,
                "reason": "cross_net_reference",
                "handle_nets": sorted(allowed_nets),
                "provided_net": clean_explicit_net,
            },
        )
    inferred_net: str | None = clean_explicit_net
    if inferred_net is None:
        for candidate in (
            p_rec.metadata.get("analysis_net"),
            p_rec.metadata.get("net"),
            patch_dict.get("net"),
        ):
            if isinstance(candidate, str) and candidate.strip():
                inferred_net = candidate.strip()
                break

    default_net = str(patch_dict.get("net") or inferred_net or "").strip()
    default_layer = str(patch_dict.get("layer") or "").strip()
    try:
        selected_patch = coerce_additive_patch(
            patch_dict,
            default_net=default_net,
            default_layer=default_layer,
            index=0,
        )
    except (TypeError, ValueError) as exc:
        raise McpToolError(
            f"Patch handle {clean_ref!r} contains an invalid patch specification: {exc}",
            error_code="HANDLE_CONFLICT",
            retry_safe=False,
            details={"handle": clean_ref, "reason": "invalid_patch_payload"},
        ) from exc

    if widening_disabled(selected_patch.kind):
        raise McpToolError(
            f"Patch handle {clean_ref!r} specifies disabled patch kind {selected_patch.kind.value!r}.",
            error_code="INVALID_ARGUMENT",
            retry_safe=False,
            details={
                "handle": clean_ref,
                "reason": "disabled_patch_kind",
                "kind": selected_patch.kind.value,
            },
        )

    return (
        selected_patch,
        inferred_board_path,
        inferred_board_ref,
        inferred_pcb_index,
        inferred_net,
    )


def run_remedy_propose(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    patch_ref: str | None = None,
    dry_run: bool = True,
    stackup_preset: str | None = None,
    net: str | None = None,
    intent_path: str | Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    top_n: int = 10,
    out_json: Path | None = None,
    pretty: bool = False,
    runtime: McpRuntimeContext | None = None,
    call_ctx: ToolCallContext | None = None,
) -> dict[str, Any]:
    """Propose (and optionally apply when `dry_run=False`) DRC-gated additive copper/via patches."""
    inferred_board_ref = board_ref
    inferred_board_path = board_path
    inferred_pcb_index = pcb_index
    inferred_net = net
    selected_patch: AdditivePatch | None = None
    clean_patch_ref = patch_ref.strip() if isinstance(patch_ref, str) and patch_ref.strip() else None

    if clean_patch_ref is not None:
        (
            selected_patch,
            inferred_board_path,
            inferred_board_ref,
            inferred_pcb_index,
            inferred_net,
        ) = resolve_selected_patch_ref(
            runtime,
            clean_patch_ref,
            board_path=board_path,
            board_ref=board_ref,
            board_token=board_token,
            pcb_index=pcb_index,
            net=net,
        )

    resolved_board, eff_pcb_index = resolve_board_selector(
        runtime,
        board_path=inferred_board_path,
        board_ref=inferred_board_ref,
        board_token=board_token,
        pcb_index=inferred_pcb_index,
        required=True,
    )
    assert resolved_board is not None

    if (
        board_path is not None
        and not inferred_board_ref
        and resolved_board.exists()
        and hasattr(pipeline, "invalidate_board_cache")
    ):
        pipeline.invalidate_board_cache(resolved_board)

    if call_ctx is not None:
        call_ctx.report_progress_sync(0.1, 1.0, "Solving baseline physics & generating patches")

    selected_patches = [selected_patch] if (selected_patch is not None and not dry_run) else None
    out = pipeline.run_patch(
        resolved_board,
        surface="mcp",
        stackup_preset=stackup_preset,
        net=inferred_net,
        intent_path=Path(intent_path) if intent_path else None,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=dict(sink_currents) if sink_currents is not None else None,
        sink_weights=dict(sink_weights) if sink_weights is not None else None,
        device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
        dx_mm=float(dx_mm),
        coupled=bool(coupled),
        ambient_temp_c=ambient_temp_c,
        skip_return_path=bool(skip_return_path),
        include_loop_gnd=bool(include_loop_gnd),
        gnd_net=gnd_net,
        roi_zoom=bool(roi_zoom),
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=bool(calibrate_vias),
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=int(top_n),
        apply=not bool(dry_run),
        out_json=out_json,
        pretty=pretty,
        selected_patches=selected_patches,
        pcb_index=eff_pcb_index,
    )

    if call_ctx is not None:
        call_ctx.report_progress_sync(1.0, 1.0, "Patch proposal complete")

    if not dry_run:
        # Candidate handles belong to a preview snapshot, never to the post-write board.
        apply_res: dict[str, Any] = {
            **out,
            "ok": out.get("apply_status") in {"applied", "no_patches"},
            "retry_safe": False,
        }
        if clean_patch_ref is not None:
            apply_res["selected_patch_ref"] = clean_patch_ref
            apply_res["patch_source"] = "patch_ref"
        return apply_res

    patches_list: list[dict[str, Any]] = [
        dict(p) for p in (out.get("patches") or []) if isinstance(p, Mapping)
    ]
    out["patches"] = patches_list

    board_fp: str | None = None
    with contextlib.suppress(Exception):
        if resolved_board.exists():
            board_fp = compute_board_snapshot_fingerprint(resolved_board, pcb_index=eff_pcb_index)

    minted_board_ref = mint_runtime_board_ref(
        runtime,
        resolved_board,
        pcb_index=eff_pcb_index,
        board_name=str(out.get("board_name") or resolved_board.name),
        fingerprint=board_fp,
        metadata={"target_net": out.get("target_net")},
    )
    target_net_str = str(out["target_net"]) if out.get("target_net") else None
    patch_refs = mint_runtime_patch_refs(
        runtime,
        minted_board_ref,
        patches_list,
        board_path=resolved_board,
        analysis_net=target_net_str,
    )
    res: dict[str, Any] = {
        "ok": True,
        **out,
        "board_ref": minted_board_ref,
        "patch_refs": patch_refs,
    }
    if patch_refs:
        res["patch_ref"] = patch_refs[0]
    return res


run_patch = run_remedy_propose


def run_remedy_stitch(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    scope: str | None = None,
    nets: list[str] | None = None,
    ground_nets: list[str] | None = None,
    pixel_mm: float | None = None,
    target_distance_mm: float | None = None,
    ground_mm: float | None = None,
    power_mm: float | None = None,
    f_max_mhz: float | None = None,
    rise_time_ns: float | None = None,
    steps: list[str] | None = None,
    with_physics: bool | None = None,
    apply: bool = False,
    intent_path: str | Path | None = None,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Plan four-step fanout and DRC-gated return/ground/power stitching vias."""
    resolved_board, eff_pcb_index = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        required=True,
    )
    assert resolved_board is not None

    options: dict[str, Any] = {"apply": bool(apply)}
    for key, val in (
        ("pcb_index", eff_pcb_index),
        ("scope", scope),
        ("nets", nets),
        ("ground_nets", ground_nets),
        ("pixel_mm", pixel_mm),
        ("target_distance_mm", target_distance_mm),
        ("ground_mm", ground_mm),
        ("power_mm", power_mm),
        ("f_max_mhz", f_max_mhz),
        ("rise_time_ns", rise_time_ns),
        ("steps", steps),
        ("with_physics", with_physics),
        ("intent_path", str(intent_path) if intent_path else None),
    ):
        if val is not None:
            options[key] = val

    out = pipeline.run_remedy_stitch(resolved_board, surface="mcp", **options)
    if apply:
        return {**out, "retry_safe": False}
    minted_board_ref = mint_runtime_board_ref(
        runtime,
        resolved_board,
        pcb_index=eff_pcb_index,
        board_name=str(out.get("board") or out.get("board_name") or resolved_board.name),
    )
    return {"ok": True, **out, "board_ref": minted_board_ref}


def _resolve_patch_refs_for_whatif(
    runtime: McpRuntimeContext | None,
    patch_refs: Sequence[str],
    *,
    explicit_board: Path | None,
    explicit_net: str | None,
    explicit_pcb_index: int | None = None,
) -> tuple[list[dict[str, Any]], Path | None, str | None, int | None]:
    store = get_runtime_handle_store(runtime)
    records = []
    for raw_ref in patch_refs:
        ref = str(raw_ref).strip()
        try:
            rec = store.resolve(ref, expected_prefix="p")
        except HandleStoreError as exc:
            raise raise_handle_tool_error(exc) from exc
        records.append((ref, rec))

    has_multi_net_si = any(
        str((rec.payload.get("patch") or {}).get("kind") or rec.metadata.get("kind") or "")
        in _MULTI_NET_SI_PATCH_KINDS
        for _, rec in records
    )

    resolved_patches: list[dict[str, Any]] = []
    eff_board = explicit_board
    eff_net = explicit_net
    eff_pcb_index = explicit_pcb_index

    for ref, rec in records:
        raw_patch = rec.payload.get("patch")
        if not isinstance(raw_patch, Mapping):
            raise McpToolError(
                f"Patch handle {ref!r} has malformed payload.",
                error_code="HANDLE_CONFLICT",
                retry_safe=False,
                details={"handle": ref},
            )
        patch_copy = copy.deepcopy(dict(raw_patch))
        resolved_patches.append(patch_copy)

        p_board_path = rec.payload.get("board_path")
        p_pcb_index_raw = (
            rec.payload.get("pcb_index")
            if rec.payload.get("pcb_index") is not None
            else rec.metadata.get("pcb_index")
        )
        if not p_board_path and rec.payload.get("board_ref"):
            b_rec = resolve_runtime_board_ref(runtime, str(rec.payload["board_ref"]))
            p_board_path = b_rec.payload.get("board_path")
            if p_pcb_index_raw is None:
                p_pcb_index_raw = b_rec.payload.get("pcb_index")
        elif p_pcb_index_raw is None and rec.payload.get("board_ref"):
            with contextlib.suppress(HandleStoreError, McpToolError):
                b_rec = store.resolve(str(rec.payload["board_ref"]), expected_prefix="c")
                p_pcb_index_raw = b_rec.payload.get("pcb_index")

        if isinstance(p_board_path, str) and p_board_path.strip():
            p_path = Path(p_board_path).resolve()
            if eff_board is not None and eff_board != p_path:
                raise McpToolError(
                    "Patch belongs to another board.",
                    error_code="HANDLE_CONFLICT",
                    retry_safe=False,
                    details={"handle": ref, "reason": "cross_board_reference"},
                )
            eff_board = p_path

        p_pcb_index = (
            int(p_pcb_index_raw)
            if isinstance(p_pcb_index_raw, int) and not isinstance(p_pcb_index_raw, bool)
            else None
        )
        if p_pcb_index is not None:
            if eff_pcb_index is not None and int(eff_pcb_index) != p_pcb_index:
                raise McpToolError(
                    f"Explicit `pcb_index={eff_pcb_index}` conflicts with `patch_ref` {ref!r} "
                    f"(bound to pcb_index={p_pcb_index}).",
                    error_code="HANDLE_CONFLICT",
                    retry_safe=False,
                    details={
                        "handle": ref,
                        "reason": "pcb_index_conflict",
                        "handle_pcb_index": p_pcb_index,
                        "provided_pcb_index": int(eff_pcb_index),
                    },
                )
            eff_pcb_index = p_pcb_index

        p_net = rec.metadata.get("analysis_net") or rec.metadata.get("net") or patch_copy.get("net")
        p_kind = str(patch_copy.get("kind") or rec.metadata.get("kind") or "")
        if not has_multi_net_si and isinstance(p_net, str) and p_net.strip():
            if eff_net is not None and eff_net != p_net:
                raise McpToolError(
                    "Patch belongs to another rail.",
                    error_code="HANDLE_CONFLICT",
                    retry_safe=False,
                    details={"handle": ref, "reason": "cross_net_reference"},
                )
            eff_net = p_net
        elif (
            eff_net is None
            and isinstance(p_net, str)
            and p_net.strip()
            and p_kind not in {"move_stitching_via", "add_keepout_region"}
        ):
            eff_net = p_net

    return resolved_patches, eff_board, eff_net, eff_pcb_index


def run_remedy_whatif(
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    patch_refs: Sequence[str] | None = None,
    patches: Sequence[Mapping[str, Any]] | None = None,
    candidate_patches: Sequence[Mapping[str, Any]] | None = None,
    candidate_vias: Sequence[Mapping[str, Any]] | None = None,
    catalog: Mapping[str, Any] | None = None,
    include_pdn_preview: bool = False,
    pdn: Mapping[str, Any] | None = None,
    stackup_preset: str | None = None,
    net: str | None = None,
    intent_path: str | Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = True,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    top_n: int = 10,
    runtime: McpRuntimeContext | None = None,
    call_ctx: ToolCallContext | None = None,
) -> dict[str, Any]:
    """Run virtual patch preview on an in-memory board copy and persist artifact reference."""
    explicit_board, eff_pcb_index = resolve_board_selector(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        required=False,
    )

    precompiled_patches: list[dict[str, Any]] = []
    eff_net = net
    if patch_refs:
        from_handles, explicit_board, eff_net, eff_pcb_index = _resolve_patch_refs_for_whatif(
            runtime,
            patch_refs,
            explicit_board=explicit_board,
            explicit_net=eff_net,
            explicit_pcb_index=eff_pcb_index,
        )
        precompiled_patches.extend(from_handles)

    if explicit_board is None:
        raise McpToolError(
            "Provide `board_path`, `board_ref`, `board_token`, or `patch_refs`.",
            error_code="INVALID_ARGUMENT",
        )

    geometry_requests: list[dict[str, Any]] = [
        copy.deepcopy(dict(inline_item))
        for inline_item in (*(patches or ()), *(candidate_patches or ()))
        if isinstance(inline_item, Mapping)
    ]

    vias_list = [dict(v) for v in (candidate_vias or ()) if isinstance(v, Mapping)]
    if not (vias_list or precompiled_patches or geometry_requests):
        raise ValueError(
            "Provide patch_refs, patches, candidate_patches, or candidate_vias to preview."
        )
    if any(v.get("kind") == "fit_mlcc" for v in vias_list):
        raise ValueError("Use patches, candidate_patches, or patch_refs for MLCCs.")

    if (
        board_path is not None
        and not board_ref
        and not patch_refs
        and explicit_board.exists()
        and hasattr(pipeline, "invalidate_board_cache")
    ):
        pipeline.invalidate_board_cache(explicit_board)

    if call_ctx is not None:
        call_ctx.report_progress_sync(0.1, 1.0, "Running virtual patch preview")

    res = pipeline.run_what_if(
        explicit_board,
        vias_list,
        pcb_index=eff_pcb_index,
        candidate_patches=precompiled_patches,
        geometry_requests=geometry_requests,
        catalog=catalog,
        include_pdn_preview=bool(include_pdn_preview or pdn is not None),
        pdn=pdn,
        stackup_preset=stackup_preset,
        net=eff_net,
        intent_path=Path(intent_path) if intent_path else None,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=dict(sink_currents) if sink_currents is not None else None,
        sink_weights=dict(sink_weights) if sink_weights is not None else None,
        device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
        dx_mm=float(dx_mm),
        coupled=bool(coupled),
        ambient_temp_c=ambient_temp_c,
        skip_return_path=bool(skip_return_path),
        include_loop_gnd=bool(include_loop_gnd),
        gnd_net=gnd_net,
        roi_zoom=bool(roi_zoom),
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=bool(calibrate_vias),
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=int(top_n),
    )

    if call_ctx is not None:
        call_ctx.report_progress_sync(1.0, 1.0, "Virtual preview complete")

    out = res.to_dict() if hasattr(res, "to_dict") else dict(res)
    if "board_fingerprint" not in out and hasattr(pipeline, "compute_board_revision_fingerprint"):
        before_bundle = getattr(res, "before_bundle", None)
        before_board = getattr(before_bundle, "source_board", None) or getattr(
            before_bundle, "board", None
        )
        if before_board is not None:
            out["board_fingerprint"] = pipeline.compute_board_revision_fingerprint(before_board)
    minted_board_ref = mint_runtime_board_ref(
        runtime,
        explicit_board,
        pcb_index=eff_pcb_index,
        board_name=str(out.get("board_name") or explicit_board.name),
        metadata={"target_net": out.get("target_net") or out.get("net")},
    )
    sealed = maybe_seal_structured_dict(
        {"ok": True, **out, "board_ref": minted_board_ref, "mode": "virtual_preview"},
        surface="mcp",
    )

    if runtime is not None:
        record = runtime.artifacts.put(
            sealed,
            tool_name="eprjphys_patch_preview",
            board_ref=minted_board_ref,
            summary={
                "mode": "virtual_preview",
                "board_ref": minted_board_ref,
                "net": out.get("target_net") or out.get("net"),
            },
        )
        sealed["whatif_artifact_id"] = record.artifact_id
        sealed["resource_uri"] = record.resource_uri

    return sealed


run_what_if = run_remedy_whatif


def _extract_artifact_id(ref_or_uri: str) -> str:
    clean = ref_or_uri.strip()
    prefix = "eprjphys://artifacts/"
    if clean.startswith(prefix):
        tail = clean[len(prefix) :].strip("/")
        return tail.split("/", 1)[0]
    return clean


def resolve_expected_prediction(
    runtime: McpRuntimeContext | None,
    *,
    expected_whatif_ref: str | None = None,
    expected_delta: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve `expected_whatif_ref` from `runtime.artifacts` or return `expected_delta`."""
    if expected_whatif_ref is not None and expected_whatif_ref.strip():
        if expected_delta is not None:
            raise ValueError("Use expected_whatif_ref or expected_delta, not both.")
        if runtime is None:
            raise McpToolError(
                "Resolving `expected_whatif_ref` requires an active `McpRuntimeContext`.",
                error_code="ARTIFACT_NOT_FOUND",
            )
        artifact_id = _extract_artifact_id(expected_whatif_ref)
        stored = runtime.artifacts.get_payload(artifact_id)
        if not isinstance(stored, Mapping) or stored.get("mode") not in {
            "virtual_preview",
            "joint_synthesis",
            "dc_via_study",
        }:
            raise ValueError("Use a remedy_whatif or field study result with DC drop metrics.")
        return dict(stored)
    if expected_delta is not None:
        return dict(expected_delta)
    return None


def run_remedy_outcome(
    *,
    before_board_path: str | Path | None = None,
    before_board_ref: str | None = None,
    board_ref: str | None = None,
    after_board_path: str | Path | None = None,
    after_board_ref: str | None = None,
    pcb_index: int | None = None,
    before_pcb_index: int | None = None,
    after_pcb_index: int | None = None,
    expected_whatif_ref: str | None = None,
    expected_delta: Mapping[str, Any] | None = None,
    output_html: str | Path | None = None,
    applied_patches: Sequence[Mapping[str, Any]] | None = None,
    stackup_preset: str | None = None,
    net: str | None = None,
    intent_path: str | Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    top_n: int = 10,
    runtime: McpRuntimeContext | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Compare before/after PCB revisions against an `expected_whatif_ref` or `expected_delta`."""
    eff_before_ref = before_board_ref or board_ref
    eff_before_pcb_arg = before_pcb_index if before_pcb_index is not None else pcb_index
    eff_after_pcb_arg = after_pcb_index if after_pcb_index is not None else pcb_index
    resolved_before, before_pcb_idx = resolve_board_selector(
        runtime,
        board_path=before_board_path,
        board_ref=eff_before_ref,
        pcb_index=eff_before_pcb_arg,
        required=False,
    )
    if resolved_before is None:
        raise McpToolError(
            "Provide `before_board_path` (or `board_ref` / `before_board_ref`).",
            error_code="INVALID_ARGUMENT",
        )

    resolved_after, after_pcb_idx = resolve_board_selector(
        runtime,
        board_path=after_board_path,
        board_ref=after_board_ref,
        pcb_index=eff_after_pcb_arg,
        required=False,
    )
    if resolved_after is None:
        raise McpToolError(
            "Provide `after_board_path` (or `after_board_ref`).",
            error_code="INVALID_ARGUMENT",
        )

    validated_html: Path | None = None
    if output_html is not None and str(output_html).strip():
        validated_html = (
            output_html.resolve()
            if isinstance(output_html, Path)
            else validate_output_file_path(
                str(output_html),
                allowed_suffixes=(".html", ".htm"),
                allowed_roots=allowed_output_roots,
            )
        )

    require_new_output(validated_html)
    prediction = resolve_expected_prediction(
        runtime,
        expected_whatif_ref=expected_whatif_ref,
        expected_delta=expected_delta,
    )
    eff_net = net or (
        str(prediction.get("net") or prediction.get("target_net"))
        if isinstance(prediction, Mapping)
        and (prediction.get("net") or prediction.get("target_net"))
        else None
    )

    before_bundle = pipeline.run_board_analysis(
        resolved_before,
        pcb_index=before_pcb_idx,
        force_refresh=True,
        stackup_preset=stackup_preset,
        net=eff_net,
        intent_path=Path(intent_path) if intent_path else None,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
        sink_currents=dict(sink_currents) if sink_currents is not None else None,
        sink_weights=dict(sink_weights) if sink_weights is not None else None,
        device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
        dx_mm=float(dx_mm),
        coupled=bool(coupled),
        ambient_temp_c=ambient_temp_c,
        skip_return_path=bool(skip_return_path),
        include_loop_gnd=bool(include_loop_gnd),
        gnd_net=gnd_net,
        roi_zoom=bool(roi_zoom),
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=bool(calibrate_vias),
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=int(top_n),
    )

    patch_entries = [
        PatchStatusEntry(
            patch_id=str(p.get("patch_id") or f"patch-{idx + 1}"),
            kind=str(p.get("kind") or "stitch_via"),
            net=str(p.get("net") or before_bundle.target_net),
            layer=str(p.get("layer") or "ALL"),
            status=str(p.get("status") or "applied"),
            new_drc_errors=int(p.get("new_drc_errors", 0)),
            summary=str(p.get("summary") or ""),
        )
        for idx, p in enumerate(applied_patches or ())
        if isinstance(p, Mapping)
    ]

    recheck = pipeline.run_recheck(
        before_bundle,
        resolved_after,
        pcb_index=after_pcb_idx,
        expected_prediction=prediction,
        patch_entries=patch_entries,
        stackup_preset=stackup_preset,
        net=before_bundle.target_net,
        intent_path=Path(intent_path) if intent_path else None,
        source_refs=before_bundle.source_refs,
        sink_refs=before_bundle.sink_refs,
        voltage_v=before_bundle.voltage_v,
        current_a=before_bundle.current_a,
        sink_currents=dict(sink_currents) if sink_currents is not None else None,
        sink_weights=dict(sink_weights) if sink_weights is not None else None,
        device_powers_w=dict(device_powers_w) if device_powers_w is not None else None,
        dx_mm=float(dx_mm),
        coupled=bool(coupled),
        ambient_temp_c=ambient_temp_c,
        skip_return_path=bool(skip_return_path),
        include_loop_gnd=bool(include_loop_gnd),
        gnd_net=gnd_net,
        roi_zoom=bool(roi_zoom),
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=bool(calibrate_vias),
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        top_n=int(top_n),
    )

    out = recheck.to_dict() if hasattr(recheck, "to_dict") else dict(recheck)
    out.setdefault("board_name", before_bundle.board.name)
    out.setdefault("target_net", before_bundle.target_net)

    if validated_html is not None and hasattr(pipeline, "render_comparison_html"):
        after_bundle = getattr(recheck, "after_bundle", None)
        if after_bundle is None:
            after_bundle = pipeline.run_board_analysis(
                resolved_after,
                pcb_index=after_pcb_idx,
                net=before_bundle.target_net,
                intent_path=Path(intent_path) if intent_path else None,
                source_refs=before_bundle.source_refs,
                sink_refs=before_bundle.sink_refs,
                voltage_v=before_bundle.voltage_v,
                current_a=before_bundle.current_a,
                dx_mm=float(dx_mm),
                coupled=bool(coupled),
                ambient_temp_c=ambient_temp_c,
                skip_return_path=bool(skip_return_path),
                top_n=int(top_n),
            )
        copper_temp = (
            before_bundle.precheck.get("copper_temp_c", 25.0)
            if hasattr(before_bundle, "precheck") and isinstance(before_bundle.precheck, Mapping)
            else (ambient_temp_c if ambient_temp_c is not None else 25.0)
        )
        html = pipeline.render_comparison_html(
            before_bundle,
            after_bundle,
            patch_entries=patch_entries,
            ambient_temp_c=float(copper_temp),
        )
        validated_html.parent.mkdir(parents=True, exist_ok=True)
        with validated_html.open("x", encoding="utf-8", newline="\n") as target:
            target.write(html)
        out["output_html"] = normalize_path_str(validated_html)

    return {"ok": True, **out, "mode": "board_comparison"}


run_compare = run_remedy_outcome


def _extract_esd_pin_pairs_payload(board: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pairs: list[Any] = []
    try:
        from eprjphys.solvers import diff_geometry_rules as dgr

        if hasattr(dgr, "detect_flow_through_esd_pairs"):
            pairs = list(dgr.detect_flow_through_esd_pairs(board) or ())
    except Exception:
        pairs = []
    if not pairs:
        try:
            from eprjphys.patching import meander_planner as mp

            if hasattr(mp, "_detect_esd_pin_pairs"):
                pairs = list(mp._detect_esd_pin_pairs(board) or ())
        except Exception:
            pairs = []

    mm_to_mil = MM_TO_MIL
    mm_items: list[dict[str, Any]] = []
    mil_items: list[dict[str, Any]] = []
    for ep in pairs:
        refdes = str(getattr(ep, "refdes", "") or "")
        net = str(getattr(ep, "net", "") or "")
        pin_a = str(getattr(ep, "pin_a", "") or "")
        pin_b = str(getattr(ep, "pin_b", "") or "")
        pad_a = tuple(float(v) for v in getattr(ep, "pad_a_mm", (0.0, 0.0)))
        pad_b = tuple(float(v) for v in getattr(ep, "pad_b_mm", (0.0, 0.0)))
        bbox = tuple(
            float(v)
            for v in (
                getattr(ep, "bbox_mm", None)
                or (
                    min(pad_a[0], pad_b[0]),
                    min(pad_a[1], pad_b[1]),
                    max(pad_a[0], pad_b[0]),
                    max(pad_a[1], pad_b[1]),
                )
            )
        )
        mm_items.append(
            {
                "refdes": refdes,
                "net": net,
                "pin_a": pin_a,
                "pin_b": pin_b,
                "pad_a_mm": [round(pad_a[0], 4), round(pad_a[1], 4)],
                "pad_b_mm": [round(pad_b[0], 4), round(pad_b[1], 4)],
                "bbox_mm": [round(v, 4) for v in bbox],
            }
        )
        mil_items.append(
            {
                "refdes": refdes,
                "net": net,
                "pin_a": pin_a,
                "pin_b": pin_b,
                "pad_a_mil": [round(pad_a[0] * mm_to_mil, 4), round(pad_a[1] * mm_to_mil, 4)],
                "pad_b_mil": [round(pad_b[0] * mm_to_mil, 4), round(pad_b[1] * mm_to_mil, 4)],
                "bbox_mil": [round(v * mm_to_mil, 4) for v in bbox],
            }
        )
    return mm_items, mil_items


def build_meander_config_from_args(
    args: Mapping[str, Any],
    *,
    extra_keepouts_mm: Sequence[tuple[float, float, float]] = (),
) -> Any:
    """Build a `MeanderConfig` from MCP/workbench request arguments (single source of truth)."""
    from eprjphys.patching.meander_planner import MeanderConfig

    region_raw = args.get("preferred_region_mm")
    region = tuple(float(v) for v in region_raw) if region_raw is not None else None
    nets_raw = args.get("nets")
    nets = tuple(str(n) for n in nets_raw) if nets_raw else ()
    avoid_raw = args.get("avoid_nodes_mm") or ()
    avoid_nodes = tuple((float(n[0]), float(n[1]), float(n[2])) for n in avoid_raw)
    cfg_kwargs: dict[str, Any] = {
        "nets": nets,
        "pair": args.get("pair"),
        "mode": args.get("mode") or "intra_pair_bump",
        "style": args.get("style") or "arc",
        "coupled_topology": args.get("coupled_topology") or "auto",
        "preferred_side": (
            int(args["preferred_side"])
            if args.get("preferred_side") is not None
            and not isinstance(args["preferred_side"], bool)
            else None
        ),
        "spacing_ratio": (
            float(args["spacing_ratio"]) if args.get("spacing_ratio") is not None else 3.5
        ),
        "spacing_mm": float(args["spacing_mm"]) if args.get("spacing_mm") is not None else None,
        "min_amplitude_mm": (
            float(args["min_amplitude_mm"]) if args.get("min_amplitude_mm") is not None else 0.127
        ),
        "max_amplitude_mm": (
            float(args["max_amplitude_mm"]) if args.get("max_amplitude_mm") is not None else None
        ),
        "preferred_amplitude_mm": (
            float(args["preferred_amplitude_mm"])
            if args.get("preferred_amplitude_mm") is not None
            else None
        ),
        "arc_angle_deg": (
            float(args["arc_angle_deg"]) if args.get("arc_angle_deg") is not None else 90.0
        ),
        "arc_segments": int(args["arc_segments"]) if args.get("arc_segments") is not None else 8,
        "target_skew_ps": (
            float(args["target_skew_ps"]) if args.get("target_skew_ps") is not None else None
        ),
        "target_delta_mm": (
            float(args["target_delta_mm"]) if args.get("target_delta_mm") is not None else None
        ),
        "acceptable_tolerance_mm": (
            float(args["acceptable_tolerance_mm"])
            if args.get("acceptable_tolerance_mm") is not None
            else 0.254
        ),
        "preferred_region_mm": region,
        "extra_keepouts_mm": tuple(extra_keepouts_mm),
        "max_edits_per_net": (
            int(args["max_edits_per_net"]) if args.get("max_edits_per_net") is not None else 1
        ),
        "relocate_gnd_vias": (
            bool(args["relocate_gnd_vias"]) if args.get("relocate_gnd_vias") is not None else True
        ),
        "allow_via_between_pads": (
            bool(args["allow_via_between_pads"])
            if args.get("allow_via_between_pads") is not None
            else True
        ),
        "avoid_nodes_mm": avoid_nodes,
    }
    accepted = set(inspect.signature(MeanderConfig).parameters)
    return MeanderConfig(**{k: v for k, v in cfg_kwargs.items() if k in accepted})


_build_meander_config = build_meander_config_from_args


def _plan_meander_with_optional_esd_xtal_fixes(
    board: Any,
    args: Mapping[str, Any],
    *,
    extra_keepouts_mm: Sequence[tuple[float, float, float]] = (),
) -> tuple[Any, dict[str, Any], list[Any]]:
    from eprjphys.patching import meander_planner as mp
    from eprjphys.patching.virtual_apply import apply_patches_to_geometry

    include_fixes = bool(args.get("include_esd_crystal_fixes", False))
    fix_patches: list[Any] = []
    planning_board = board
    if include_fixes and hasattr(mp, "plan_esd_and_crystal_fixes"):
        fix_patches = list(mp.plan_esd_and_crystal_fixes(board) or ())
        if fix_patches:
            planning_board, summary = apply_patches_to_geometry(board, fix_patches)
            if summary.skipped_patches:
                return (
                    None,
                    {
                        "status": "blocked",
                        "rule_check_passed": False,
                        "blocked_reason": "Auxiliary fixes could not be applied to the preview.",
                        "skipped_patches": list(summary.skipped_patches),
                    },
                    [],
                )
    plan = mp.plan_meander(
        planning_board,
        _build_meander_config(args, extra_keepouts_mm=extra_keepouts_mm),
    )
    out = plan.to_compact_dict()
    if fix_patches:
        fix_dicts = [p.to_compact_dict() for p in fix_patches]
        existing_ids = {p.get("patch_id") for p in fix_dicts if p.get("patch_id")}
        merged = fix_dicts + [
            p for p in out.get("patches", []) if p.get("patch_id") not in existing_ids
        ]
        out["patches"] = merged
        out["esd_crystal_fix_count"] = len(fix_dicts)
    return plan, out, fix_patches


def checked_length_plan(board: Any, args: Mapping[str, Any], **kwargs: Any) -> dict[str, Any]:
    """Use the same executable-plan gate for preview, live planning and rollback."""
    _, out, _ = _plan_meander_with_optional_esd_xtal_fixes(board, args, **kwargs)
    patches = out.get("patches") or []
    passed = out.get("rule_check_passed") is True
    if passed and out.get("status") == "already_matched":
        # Auxiliary fixes are part of a length edit, never a standalone transaction.
        out.pop("esd_crystal_fix_count", None)
        out["patches"] = []
    elif (
        not passed
        or out.get("status") != "planned"
        or not any(p.get("kind") == "meander_trace" for p in patches)
        or any(
            p.get("kind") not in _MULTI_NET_SI_PATCH_KINDS - {"route_anchor_span"} for p in patches
        )
    ):
        if not out.get("blocked_reason"):
            out["blocked_reason"] = "length_matching_self_check_failed"
        out.update(status="blocked", rule_check_passed=False, patches=[])
        out.pop("esd_crystal_fix_count", None)
    if out["status"] != "planned":
        out.pop("patch_refs", None)
        out.pop("edits", None)
    return out


def _live_preview_binding(
    runtime: McpRuntimeContext | None,
    args: Mapping[str, Any],
) -> tuple[dict[str, Any], str | None]:
    """Propagate live workspace_token and matching panel identity for live-bound previews."""
    updated = dict(args)
    raw_token = updated.get("board_token")
    workspace_token = (
        raw_token.strip() if isinstance(raw_token, str) and raw_token.strip() else None
    )
    if workspace_token is None and runtime is not None and updated.get("board_ref"):
        with contextlib.suppress(Exception):
            rec_tok = resolve_runtime_board_ref(runtime, str(updated["board_ref"])).metadata.get(
                "workspace_token"
            )
            if isinstance(rec_tok, str) and rec_tok.strip():
                workspace_token = rec_tok.strip()
                updated["board_token"] = workspace_token
    if workspace_token and not updated.get("target_client_id"):
        from eprjphys.services.board_snapshot import _resolve_active_bridge

        bridge = _resolve_active_bridge(runtime)
        if bridge is not None:
            mailbox = getattr(bridge, "panel_mailbox", None)
            lease_mgr = getattr(bridge, "lease_manager", None)
            if mailbox is not None and hasattr(mailbox, "peers"):
                with contextlib.suppress(Exception):
                    panels = mailbox.peers(lease_mgr)
                    target_doc = updated.get("target_document_uuid")
                    matches = [
                        panel
                        for panel in panels
                        if isinstance(panel, Mapping)
                        and panel.get("board_token") == workspace_token
                        and (not target_doc or panel.get("document_uuid") == target_doc)
                    ]
                    if len(matches) == 1:
                        client_id = matches[0].get("client_id")
                        if isinstance(client_id, str) and client_id.strip():
                            updated["target_client_id"] = client_id.strip()
                        doc_uuid = matches[0].get("document_uuid")
                        if not target_doc and isinstance(doc_uuid, str) and doc_uuid.strip():
                            updated["target_document_uuid"] = doc_uuid.strip()
    return updated, workspace_token


def run_remedy_meander(
    args: Mapping[str, Any],
    *,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Plan uniform-width differential or single-net length-matching meanders."""
    from eprjphys.services.route_dispatch import (
        execution_receipt,
        prepare_execution,
        route_source,
        snapshot_digest,
    )

    if not any(args.get(k) for k in ("board_path", "board_ref", "board_token")) and (
        args.get("target_client_id") or args.get("target_document_uuid")
    ):
        from eprjphys.services.board_snapshot import bound_live_snapshot

        client, entry = bound_live_snapshot(
            runtime,
            target_client_id=args.get("target_client_id"),
            target_document_uuid=args.get("target_document_uuid"),
        )
        args = dict(
            args,
            target_client_id=client,
            board_token=entry.board_token,
            target_document_uuid=entry.document_uuid,
        )
    args, workspace_token = _live_preview_binding(runtime, args)
    resolved_board, eff_pcb_index = resolve_board_selector(
        runtime,
        board_path=args.get("board_path"),
        board_ref=args.get("board_ref"),
        board_token=args.get("board_token"),
        pcb_index=args.get("pcb_index"),
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
        allow_live_panel=True,
        required=True,
    )
    assert resolved_board is not None
    digest = snapshot_digest(resolved_board)
    if digest:
        board, document = route_source(resolved_board, eff_pcb_index)
    else:
        board, document = pipeline.load_board_cached(resolved_board, pcb_index=eff_pcb_index), None
    request = dict(args, pcb_index=eff_pcb_index)
    target = args.get("target_document_uuid")
    if document:
        request["target_document_uuid"] = document
    if args.get("writer", "panel") != "panel" or (document and target and document != target):
        out = dict(
            status="blocked", rule_check_passed=False, blocked_reason="Wrong target PCB or writer."
        )
    else:
        out = checked_length_plan(board, request)
        if digest and snapshot_digest(resolved_board) != digest:
            out.update(
                status="blocked",
                rule_check_passed=False,
                blocked_reason="Board changed during planning.",
            )
            out.pop("esd_crystal_fix_count", None)
    waive_esd = bool(args.get("waive_esd_unrouted", True))
    esd_mm, _ = _extract_esd_pin_pairs_payload(board)

    minted_board_ref = mint_runtime_board_ref(
        runtime,
        resolved_board,
        pcb_index=eff_pcb_index,
        board_name=board.name or resolved_board.name,
        metadata={"workspace_token": workspace_token} if workspace_token else None,
        board=board,
    )
    target_net_str = str(out["target_net"]) if out.get("target_net") else None
    patch_refs = []
    if out["status"] == "planned" and digest:
        # Share the ordered batch envelope, but keep the two panel actions disjoint.
        patches_list = prepare_execution(out, request, minted_board_ref, digest)
        out["execution"]["tool"] = "eprjphys_workbench_apply_length_match"
        for patch in patches_list:
            patch["_length_batch"] = patch.pop("_route_batch")
        patches_list[0]["_length_batch"]["diff_pairs"] = out.get("diff_pairs") or []
        patch_refs = mint_runtime_patch_refs(
            runtime,
            minted_board_ref,
            patches_list,
            board_path=resolved_board,
            analysis_net=target_net_str,
        )
        for patch in patches_list:
            patch.pop("_length_batch")
        out["patches"] = patches_list
    else:
        out["patches"] = []
        out.pop("edits", None)
        if out["status"] == "planned":
            out.update(
                status="blocked", rule_check_passed=False, blocked_reason="Missing PCB snapshot."
            )
            out.pop("esd_crystal_fix_count", None)
        receipt = execution_receipt(out, request, minted_board_ref, digest)
        if out["status"] == "already_matched":
            receipt["state"] = "no_changes"
        elif out.get("blocked_reason"):
            receipt["reason"] = out["blocked_reason"]
        out["execution"] = receipt
    res: dict[str, Any] = {
        "ok": True,
        "board_ref": minted_board_ref,
        "patch_refs": patch_refs,
        "waive_esd_unrouted": waive_esd,
        **out,
    }
    if esd_mm:
        res["esd_pin_pairs_mm"] = esd_mm
    return res


def _build_anchor_route_config(
    args: Mapping[str, Any],
    *,
    extra_keepouts_mm: Sequence[tuple[float, float, float]] = (),
) -> Any:
    from eprjphys.patching import anchor_router as ar

    payload = dict(args)
    if extra_keepouts_mm:
        existing = list(payload.get("extra_keepouts_mm") or ())
        payload["extra_keepouts_mm"] = existing + [list(k) for k in extra_keepouts_mm]
    if hasattr(ar, "anchor_route_config_from_dict"):
        return ar.anchor_route_config_from_dict(payload)

    anchor_fields = set(inspect.signature(ar.AnchorNode).parameters)
    constraint_fields = set(inspect.signature(ar.SpanConstraint).parameters)
    span_fields = set(inspect.signature(ar.SpanSpec).parameters)
    cfg_fields = set(inspect.signature(ar.AnchorRouteConfig).parameters)

    anchors = tuple(
        ar.AnchorNode(**{k: v for k, v in a.items() if k in anchor_fields})
        for a in (payload.get("anchors") or ())
        if isinstance(a, Mapping)
    )
    spans = []
    for sp in payload.get("spans") or ():
        if not isinstance(sp, Mapping):
            continue
        sp_copy = dict(sp)
        raw_c = sp_copy.get("constraints")
        if isinstance(raw_c, Mapping):
            sp_copy["constraints"] = ar.SpanConstraint(
                **{k: v for k, v in raw_c.items() if k in constraint_fields}
            )
        if "via_anchors" in sp_copy and isinstance(sp_copy["via_anchors"], list):
            sp_copy["via_anchors"] = tuple(str(v) for v in sp_copy["via_anchors"])
        if "nets" in sp_copy and isinstance(sp_copy["nets"], list):
            sp_copy["nets"] = tuple(str(v) for v in sp_copy["nets"])
        spans.append(ar.SpanSpec(**{k: v for k, v in sp_copy.items() if k in span_fields}))

    cfg_kwargs: dict[str, Any] = {
        "anchors": anchors,
        "spans": tuple(spans),
        "pair": payload.get("pair"),
        "nets": tuple(str(n) for n in (payload.get("nets") or ())),
        "match_scope": payload.get("match_scope") or "path_cumulative",
        "style": payload.get("style") or "arc",
        "spacing_ratio": (
            float(payload["spacing_ratio"]) if payload.get("spacing_ratio") is not None else 3.5
        ),
        "min_amplitude_mm": (
            float(payload["min_amplitude_mm"])
            if payload.get("min_amplitude_mm") is not None
            else 0.127
        ),
        "acceptable_tolerance_mm": (
            float(payload["acceptable_tolerance_mm"])
            if payload.get("acceptable_tolerance_mm") is not None
            else 0.254
        ),
        "relocate_gnd_vias": (
            bool(payload["relocate_gnd_vias"])
            if payload.get("relocate_gnd_vias") is not None
            else True
        ),
        "allow_via_between_pads": (
            bool(payload["allow_via_between_pads"])
            if payload.get("allow_via_between_pads") is not None
            else True
        ),
        "avoid_nodes_mm": tuple(
            (float(n[0]), float(n[1]), float(n[2])) for n in (payload.get("avoid_nodes_mm") or ())
        ),
        "include_esd_crystal_fixes": bool(payload.get("include_esd_crystal_fixes", False)),
        "extra_keepouts_mm": tuple(
            (float(k[0]), float(k[1]), float(k[2]))
            for k in (payload.get("extra_keepouts_mm") or ())
        ),
    }
    return ar.AnchorRouteConfig(**{k: v for k, v in cfg_kwargs.items() if k in cfg_fields})


def _collect_locked_copper_from_patches(
    patch_dicts: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    locked_tracks: list[dict[str, Any]] = []
    locked_vias: list[dict[str, Any]] = []
    routed_nets: set[str] = set()
    for p in patch_dicts or ():
        if not isinstance(p, Mapping):
            continue
        if str(p.get("kind") or "").strip().lower() != "route_anchor_span":
            continue
        params = p.get("params") if isinstance(p.get("params"), Mapping) else {}
        raw_lock = p.get("lock") if "lock" in p else params.get("lock")
        if raw_lock is False:
            continue
        for tr in p.get("tracks_mm") or params.get("tracks_mm") or ():
            if isinstance(tr, Mapping):
                locked_tracks.append(dict(tr))
                if tr.get("net"):
                    routed_nets.add(str(tr["net"]))
        for via in p.get("vias_mm") or params.get("vias_mm") or ():
            if isinstance(via, Mapping):
                locked_vias.append(dict(via))
                if via.get("net"):
                    routed_nets.add(str(via["net"]))
    return locked_tracks, locked_vias, sorted(routed_nets)


def _routing_output_paths(
    dsn_in: str | None,
    dsn_out: str | None,
    ses_path: str | None,
    run_freerouting: bool,
) -> tuple[Path | None, Path | None]:
    """Check both destinations before writing the DSN or starting Freerouting."""
    if (dsn_out or run_freerouting) and not dsn_in:
        raise ValueError("Provide dsn_input_path to compile or run Freerouting.")
    if not dsn_in:
        return None, None

    source = Path(dsn_in)
    compiled = (
        validate_output_file_path(str(dsn_out), allowed_suffixes=(".dsn",)) if dsn_out else None
    )
    session = None
    if run_freerouting:
        destination = ses_path or (compiled or source).with_suffix(".ses")
        session = validate_output_file_path(str(destination), allowed_suffixes=(".ses",))
    for path in (compiled, session):
        if path is None:
            continue
        if path == source.resolve() or (
            path.exists() and source.exists() and path.samefile(source)
        ):
            raise ValueError("Routing output would overwrite the DSN source.")
        if path.exists() and (not path.is_file() or path.stat().st_nlink > 1):
            raise ValueError("Routing output must be a regular file without hard links.")
    return compiled, session


def _plan_anchor_routes_with_optional_dsn(
    board: Any,
    args: Mapping[str, Any],
    *,
    extra_keepouts_mm: Sequence[tuple[float, float, float]] = (),
    new_outputs_only: bool = False,
) -> tuple[Any, dict[str, Any]]:
    from eprjphys.patching import anchor_router as ar

    cfg = _build_anchor_route_config(args, extra_keepouts_mm=extra_keepouts_mm)
    plan = ar.plan_anchor_routes(board, cfg)
    out = plan.to_compact_dict() if hasattr(plan, "to_compact_dict") else dict(plan)
    out.pop("gateway_ops", None)
    if out.get("status") != "planned" or not out.get("rule_check_passed"):
        # Never pass rejected candidates into DSN/SES import or a live transaction.
        out["patches"] = []
        return plan, out

    patches = [dict(p) for p in (out.get("patches") or []) if isinstance(p, Mapping)]
    dsn_in = args.get("dsn_input_path")
    dsn_out = args.get("dsn_output_path")
    ses_in = args.get("ses_input_path")
    run_fr = bool(args.get("run_freerouting", False))

    out_path, target_ses = _routing_output_paths(dsn_in, dsn_out, ses_in, run_fr)
    if new_outputs_only:
        require_new_output(out_path)
        require_new_output(target_ses)
    if dsn_in or ses_in or run_fr:
        from eprjphys.patching import dsn_orchestrator as dsn_mod

        dsn_summary: dict[str, Any] = {}
        split_net_map = None
        virtual_pad_ids: tuple[Any, ...] = ()
        compiled_dsn_path: Path | None = None

        if dsn_in:
            dsn_path = Path(str(dsn_in))
            if not dsn_path.is_file():
                raise FileNotFoundError(f"DSN input file not found: {dsn_path}")
            dsn_text = dsn_path.read_text(encoding="utf-8", errors="replace")
            locked_tracks, locked_vias, routed_nets = _collect_locked_copper_from_patches(patches)
            esd_mm, _ = _extract_esd_pin_pairs_payload(board)
            exclude_nets = sorted(
                set(routed_nets) | {item["net"] for item in esd_mm if item.get("net")}
            )
            virtual_anchors = [
                dict(a)
                for a in (args.get("anchors") or ())
                if isinstance(a, Mapping) and a.get("kind") in {"junction", "portal"}
            ]
            split_spans = [
                dict(s)
                for s in (args.get("spans") or ())
                if isinstance(s, Mapping) and not s.get("pair")
            ]
            compile_sig = set(inspect.signature(dsn_mod.compile_controlled_dsn).parameters)
            compile_kwargs = {
                "locked_tracks": locked_tracks,
                "locked_vias": locked_vias,
                "exclude_nets": exclude_nets,
                "virtual_anchors": virtual_anchors,
                "split_spans": split_spans,
                "exclude_gnd": True,
            }
            compiled = dsn_mod.compile_controlled_dsn(
                dsn_text,
                **{k: v for k, v in compile_kwargs.items() if k in compile_sig},
            )
            split_net_map = getattr(compiled, "split_net_map", None)
            virtual_pad_ids = tuple(getattr(compiled, "virtual_pad_ids", ()) or ())
            compiled_text = getattr(compiled, "dsn_text", None) or getattr(compiled, "text", "")
            if out_path is not None:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with out_path.open("x" if new_outputs_only else "w", encoding="utf-8") as target:
                    target.write(compiled_text)
                compiled_dsn_path = out_path
            dsn_summary["compiled"] = True
            dsn_summary["excluded_nets"] = exclude_nets
            dsn_summary["locked_track_count"] = len(locked_tracks)
            dsn_summary["locked_via_count"] = len(locked_vias)
            if compiled_dsn_path is not None:
                dsn_summary["dsn_output_path"] = str(compiled_dsn_path)

        effective_ses_path = Path(str(ses_in)) if ses_in and not run_fr else None
        if run_fr:
            target_dsn = compiled_dsn_path or (Path(str(dsn_in)) if dsn_in else None)
            if target_dsn is None or not target_dsn.is_file():
                raise McpToolError(
                    "`run_freerouting` requires a readable DSN.",
                    error_code="INVALID_ARGUMENT",
                )
            assert target_ses is not None
            if new_outputs_only:
                # External programs cannot guarantee exclusive creation at the requested path.
                with tempfile.TemporaryDirectory(prefix="eprjphys_route_") as temp:
                    staged = Path(temp) / target_ses.name
                    fr_res = dsn_mod.run_freerouting_cli(target_dsn, staged)
                    if fr_res.ok:
                        data = staged.read_bytes()
                        target_ses.parent.mkdir(parents=True, exist_ok=True)
                        with target_ses.open("xb") as target:
                            target.write(data)
            else:
                fr_res = dsn_mod.run_freerouting_cli(target_dsn, target_ses)
            dsn_summary["freerouting"] = (
                fr_res.to_compact_dict()
                if hasattr(fr_res, "to_compact_dict")
                else {
                    "ok": bool(getattr(fr_res, "ok", False)),
                    "ses_path": str(getattr(fr_res, "ses_path", target_ses)),
                    "error": getattr(fr_res, "error", None),
                }
            )
            if new_outputs_only:
                dsn_summary["freerouting"]["ses_path"] = str(target_ses)
                dsn_summary["freerouting"].pop("command", None)
            if getattr(fr_res, "ok", False) and Path(target_ses).is_file():
                effective_ses_path = Path(target_ses)

        if effective_ses_path is not None and effective_ses_path.is_file():
            ses_text = effective_ses_path.read_text(encoding="utf-8", errors="replace")
            parse_sig = set(inspect.signature(dsn_mod.parse_ses_to_patches).parameters)
            parse_kwargs = {
                "split_net_map": split_net_map,
                "virtual_pad_ids": virtual_pad_ids,
                "lock": False,
            }
            ses_res = dsn_mod.parse_ses_to_patches(
                ses_text,
                **{k: v for k, v in parse_kwargs.items() if k in parse_sig},
            )
            ses_patches = [
                p.to_compact_dict() if hasattr(p, "to_compact_dict") else dict(p)
                for p in (getattr(ses_res, "patches", ()) or ())
            ]
            patches.extend(ses_patches)
            dsn_summary["ses_imported"] = True
            dsn_summary["ses_patch_count"] = len(ses_patches)

        out["patches"] = patches
        out["dsn_orchestration"] = dsn_summary
    else:
        out["patches"] = patches

    return plan, out


def run_remedy_anchors(
    args: Mapping[str, Any],
    *,
    runtime: McpRuntimeContext | None = None,
) -> dict[str, Any]:
    """Plan constrained anchor-to-anchor trunk/branch routes, interval meanders, & optional DSN."""
    if not any(args.get(k) for k in ("board_path", "board_ref", "board_token")) and (
        args.get("target_client_id") or args.get("target_document_uuid")
    ):
        from eprjphys.services.board_snapshot import bound_live_snapshot

        client, entry = bound_live_snapshot(
            runtime,
            target_client_id=args.get("target_client_id"),
            target_document_uuid=args.get("target_document_uuid"),
        )
        args = dict(
            args,
            target_client_id=client,
            board_token=entry.board_token,
            target_document_uuid=entry.document_uuid,
        )
    args, workspace_token = _live_preview_binding(runtime, args)
    resolved_board, eff_pcb_index = resolve_board_selector(
        runtime,
        board_path=args.get("board_path"),
        board_ref=args.get("board_ref"),
        board_token=args.get("board_token"),
        pcb_index=args.get("pcb_index"),
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
        allow_live_panel=True,
        required=True,
    )
    assert resolved_board is not None

    from eprjphys.services.route_dispatch import (
        prepare_execution,
        route_source,
        routing_args,
        snapshot_digest,
    )

    digest = snapshot_digest(resolved_board)
    board, document = route_source(resolved_board, eff_pcb_index)
    args = dict(args, pcb_index=eff_pcb_index)
    if document and not args.get("target_document_uuid"):
        args["target_document_uuid"] = document
    try:
        if document and args.get("target_document_uuid") != document:
            raise ValueError("The target document differs from the selected PCB.")
        config_args = routing_args(args)
    except ValueError as exc:
        out = {"status": "blocked", "blocked_reason": str(exc), "rule_check_passed": False}
    else:
        _, out = _plan_anchor_routes_with_optional_dsn(board, config_args, new_outputs_only=True)
        if digest and snapshot_digest(resolved_board) != digest:
            out.update(status="blocked", blocked_reason="Board changed during planning.")
    waive_esd = bool(args.get("waive_esd_unrouted", True))
    esd_mm, _ = _extract_esd_pin_pairs_payload(board)

    minted_board_ref = mint_runtime_board_ref(
        runtime,
        resolved_board,
        pcb_index=eff_pcb_index,
        board_name=board.name or resolved_board.name,
        metadata={"workspace_token": workspace_token} if workspace_token else None,
        board=board,
    )
    patches_list = prepare_execution(out, args, minted_board_ref, digest)
    target_net_str = str(out["target_net"]) if out.get("target_net") else None
    patch_refs = mint_runtime_patch_refs(
        runtime,
        minted_board_ref,
        patches_list,
        board_path=resolved_board,
        analysis_net=target_net_str,
    )
    for patch in patches_list:
        patch.pop("_route_batch", None)
    if args.get("writer", "panel") == "panel":
        out["patches"] = patches_list
    res: dict[str, Any] = {
        "ok": True,
        "board_ref": minted_board_ref,
        "patch_refs": patch_refs,
        "waive_esd_unrouted": waive_esd,
        **out,
    }
    res.pop("gateway_ops", None)
    if esd_mm:
        res["esd_pin_pairs_mm"] = esd_mm
    return res


__all__ = [
    "resolve_expected_prediction",
    "run_compare",
    "run_patch",
    "run_remedy_anchors",
    "run_remedy_meander",
    "run_remedy_outcome",
    "run_remedy_propose",
    "run_remedy_stitch",
    "run_remedy_whatif",
    "run_what_if",
]
