"""Patch generation and transactional application."""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eprjphys.adapters.base import BoardAdapter
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli
from eprjphys.adapters.lceda_cli import LcedaCliAdapter, LcedaCliClient, TransactionalPatchResult
from eprjphys.adapters.pcb_documents import pcb_documents
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.units import MIL_TO_MM
from eprjphys.orchestration.analysis import BoardAnalysisBundle
from eprjphys.orchestration.board_cache import invalidate_board_cache, resolve_epcb2_file
from eprjphys.patching.gate import GateOutcome, PatchGate
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    PatchConstraints,
    PatchGenerationResult,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.patching.line_edits import LINE_KINDS, is_line_plan
from eprjphys.patching.models import AdditivePatch, widening_disabled


def generate_patches_for_bundle(
    bundle: BoardAnalysisBundle, *, constraints: PatchConstraints | None = None
) -> PatchGenerationResult:
    _perf_b = current_performance_budget()
    max_per_kind = int(getattr(constraints, "max_patches_per_kind", 5) or 5)
    candidate_cap = (
        max(5, max_per_kind)
        if (_perf_b is not None and len(bundle.board.copper_layers()) >= 6)
        else max(12, max_per_kind * 2)
    )
    ir_hs = [
        IrDropHotspot(
            net=bundle.target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            current_density_a_per_mm2=h.current_density_a_per_mm2,
            ir_drop_mv=h.ir_drop_mv,
        )
        for h in bundle.ir_result.hotspots[:candidate_cap]
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=h.layer,
                x_mm=h.x_mm,
                y_mm=h.y_mm,
                temp_c=h.temperature_c,
                temp_rise_c=h.temp_rise_c,
                net=bundle.target_net,
            )
            for h in bundle.coupled_result.thermal_result.hotspots
            if float(h.temp_rise_c) >= 5.0
        ][:candidate_cap]
        if bundle.coupled_result is not None
        else []
    )
    via_pad_lookup = {
        (round(v.x_mm, 3), round(v.y_mm, 3)): v.pad_mm for v in bundle.ir_result.via_currents
    }
    ov_vias = [
        OverloadedViaSpec(
            net=v.net or bundle.target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            drill_mm=v.drill_mm,
            pad_mm=max(
                via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0),
                v.drill_mm + 0.25,
            ),
        )
        for v in bundle.via_report.top_overloaded
        if v.status in {"WARNING", "OVERLOAD"}
    ][:candidate_cap]
    rp_crossings = (
        bundle.return_path_report.crossings if bundle.return_path_report is not None else ()
    )
    patch_kwargs: dict[str, Any] = {
        "ir_hotspots": ir_hs,
        "thermal_hotspots": th_hs,
        "overloaded_vias": ov_vias,
        "return_path_crossings": rp_crossings,
        "constraints": constraints,
    }
    if "via_audit" in inspect.signature(generate_additive_patches).parameters:
        patch_kwargs["via_audit"] = getattr(bundle.return_path_report, "via_audit", None)
    return generate_additive_patches(
        bundle.board,
        **patch_kwargs,
    )


def _check_multi_pcb_write_guard(
    board_path: Path,
    *,
    pcb_index: int | None,
) -> dict[str, Any] | None:
    """Fail closed when applying native writes to a multi-PCB project without a standalone file."""
    if not board_path.exists():
        return None
    try:
        docs = pcb_documents(board_path)
    except Exception:
        docs = ()
    if len(docs) > 1:
        return {
            "dry_run": False,
            "applied": False,
            "apply_status": "blocked_multi_pcb_write",
            "applied_count": 0,
            "rolled_back_count": 0,
            "failed_count": 0,
            "pcb_count": len(docs),
            "pcb_index": pcb_index,
            "apply_note": (
                "Native writers cannot select a PCB by index in a multi-PCB project. "
                "Export the selected PCB as a standalone .epcb2 file before applying patches."
            ),
        }
    if pcb_index is not None and docs and (pcb_index < 1 or pcb_index > len(docs)):
        return {
            "dry_run": False,
            "applied": False,
            "apply_status": "blocked_invalid_pcb_index",
            "applied_count": 0,
            "rolled_back_count": 0,
            "failed_count": 0,
            "pcb_count": len(docs),
            "pcb_index": pcb_index,
            "apply_note": (
                f"Requested pcb_index={pcb_index} is out of range for project with "
                f"{len(docs)} PCB document(s)."
            ),
        }
    return None


def apply_patches_transactionally(
    board_path: Path,
    patches: Sequence[AdditivePatch],
    *,
    apply: bool = False,
    top_n: int = 10,
    adapter: BoardAdapter | LcedaCliAdapter | None = None,
    client: LcedaCliClient | None = None,
    patch_writer: Any | None = None,
    target_id: str | None = None,
    pcb_index: int | None = None,
) -> dict[str, Any]:
    """Execute additive patches through `LcedaCliAdapter` / `PatchGate` with verified rollback."""
    if any(widening_disabled(p.kind) for p in patches):
        raise ValueError("Unsupported patch kind")
    if not apply:
        return {
            "dry_run": True,
            "applied": False,
            "apply_status": "dry_run_only",
            "applied_count": 0,
            "rolled_back_count": 0,
            "failed_count": 0,
        }

    if not patches:
        return {
            "dry_run": False,
            "applied": False,
            "apply_status": "no_patches",
            "applied_count": 0,
            "rolled_back_count": 0,
            "failed_count": 0,
            "apply_note": "No candidate patches generated for this rail.",
        }

    if adapter is None or isinstance(adapter, LcedaCliAdapter) or pcb_index is not None:
        multi_pcb_block = _check_multi_pcb_write_guard(board_path, pcb_index=pcb_index)
        if multi_pcb_block is not None:
            return multi_pcb_block

    # Case 1: Caller injected an explicit BoardAdapter (e.g. LcedaCliAdapter or test adapter).
    if adapter is not None:
        outcomes_dicts: list[dict[str, Any]] = []
        applied_n = 0
        rolled_n = 0
        failed_n = 0

        if isinstance(adapter, LcedaCliAdapter):
            try:
                for patch in patches:
                    tx_res: TransactionalPatchResult = adapter.apply_patch_transactionally(
                        patch,
                        dry_run=False,
                        patch_writer=patch_writer,
                    )
                    outcomes_dicts.append(tx_res.to_compact_dict(top_n=top_n))
                    if tx_res.status == "applied":
                        applied_n += 1
                    elif tx_res.status == "rolled_back" and tx_res.rollback_verified:
                        rolled_n += 1
                    else:
                        failed_n += 1
                        if (
                            tx_res.status == "uncertain"
                            or (tx_res.status == "rolled_back" and not tx_res.rollback_verified)
                            or is_line_plan(patch)
                        ):
                            # Missing receipts or failed restoration are not safe to retry.
                            failed_n += len(patches) - len(outcomes_dicts)
                            break
            finally:
                with contextlib.suppress(Exception):
                    adapter.close()
        else:
            gate = PatchGate(adapter, target_id=target_id or board_path.name)
            for patch in patches:
                g_out: GateOutcome = gate.execute(
                    patch,
                    dry_run=False,
                    drc_scope="full",
                    geometric_passed=True,
                )
                entry = g_out.to_compact_dict(top_n=top_n)
                entry["evidence"] = g_out.evidence.to_dict()
                outcomes_dicts.append(entry)
                if g_out.status == "applied":
                    applied_n += 1
                elif g_out.status == "rolled_back":
                    rolled_n += 1
                else:
                    failed_n += 1
                    if g_out.status == "uncertain":
                        failed_n += len(patches) - len(outcomes_dicts)
                        break

        if applied_n > 0:
            invalidate_board_cache(board_path)
        if applied_n == len(patches):
            status = "applied"
        elif applied_n > 0:
            status = "partial_applied"
        elif rolled_n > 0 and failed_n == 0:
            status = "rolled_back"
        else:
            status = "apply_failed"

        return {
            "dry_run": False,
            "applied": applied_n > 0,
            "apply_status": status,
            "applied_count": applied_n,
            "rolled_back_count": rolled_n,
            "failed_count": failed_n,
            "patch_results": outcomes_dicts[:top_n],
        }

    # Case 2: Standard real CLI transactional apply path via lceda-pro.
    epcb2 = resolve_epcb2_file(board_path)
    if epcb2 is None:
        return {
            "dry_run": False,
            "applied": False,
            "apply_status": "blocked_non_epcb2_input",
            "applied_count": 0,
            "rolled_back_count": 0,
            "failed_count": 0,
            "apply_note": "requires_epcb2_input",
        }

    if client is None:
        cli_status = inspect_lceda_cli()
        if not cli_status.available or not cli_status.meets_minimum:
            return {
                "dry_run": False,
                "applied": False,
                "apply_status": "blocked_cli_unavailable",
                "applied_count": 0,
                "rolled_back_count": 0,
                "failed_count": 0,
                "apply_note": cli_status.note,
            }
        client = LcedaCliClient()

    lceda_adapter = LcedaCliAdapter(
        client=client,
        project_path=board_path,
        epcb2_path=epcb2,
        headless=True,
        auto_repour=True,
    )
    return apply_patches_transactionally(
        board_path,
        patches,
        apply=True,
        top_n=top_n,
        adapter=lceda_adapter,
        patch_writer=patch_writer,
        target_id=target_id,
        pcb_index=pcb_index,
    )


def build_recommended_rules(
    board: BoardGeometry,
    *,
    target_net: str | None = None,
    current_a: float | None = None,
    max_drop_mv: float | None = None,
    patches: Sequence[Any] = (),
) -> dict[str, Any]:
    """Build structured pre-routing / DRC rule recommendations for external MCP/EDA tools."""
    from eprjphys.patching.stitch_planner import resolve_stitch_rules

    mm_to_mil = 1.0 / MIL_TO_MM

    sizes, eff_clearance, eff_hole_clearance, effective_rules = resolve_stitch_rules(board)
    board_defaults: dict[str, Any] = (
        board.design_rules.to_compact_dict()
        if getattr(board, "design_rules", None) is not None
        else {"source": "default"}
    )
    board_defaults.setdefault("min_clearance_mm", round(eff_clearance, 4))
    if eff_hole_clearance > 0.0:
        board_defaults.setdefault("hole_clearance_mm", round(eff_hole_clearance, 4))
    if sizes:
        board_defaults.setdefault("default_via_pad_mm", sizes[0][0])
        board_defaults.setdefault("default_via_drill_mm", sizes[0][1])

    net_rules: list[dict[str, Any]] = []
    if target_net:
        traces = board.traces_on_net(target_net)
        cur_min_w = min((t.width_mm for t in traces if t.width_mm > 0), default=None)
        widen_targets = [
            float(p.params["target_width_mm"])
            for p in patches
            if getattr(p, "kind", None) in LINE_KINDS
            and isinstance(getattr(p, "params", None), dict)
            and p.params.get("target_width_mm") is not None
        ]
        rec_w = 0.508
        if current_a is not None and current_a > 0:
            rec_w = max(rec_w, round(0.4 * float(current_a), 3))
        if widen_targets:
            rec_w = max(rec_w, max(widen_targets))
        if board.design_rules and board.design_rules.min_trace_width_mm:
            rec_w = max(rec_w, float(board.design_rules.min_trace_width_mm))
        rec_w = round(min(rec_w, 5.0), 4)
        entry: dict[str, Any] = {
            "net": target_net,
            "recommended_min_width_mm": rec_w,
            "recommended_min_width_mil": round(rec_w * mm_to_mil, 2),
        }
        if cur_min_w is not None:
            entry["current_min_width_mm"] = round(cur_min_w, 4)
            entry["current_min_width_mil"] = round(cur_min_w * mm_to_mil, 2)
        if current_a is not None:
            entry["operating_current_a"] = round(float(current_a), 4)
        if max_drop_mv is not None:
            entry["measured_max_drop_mv"] = round(float(max_drop_mv), 3)
        net_rules.append(entry)

    return {
        "board_defaults": board_defaults,
        "stitch_rules": effective_rules,
        "net_rules": net_rules,
    }
