"""S1: BOM fields, designators, net hygiene and schematic ERC."""

from __future__ import annotations

from typing import Any

from eprjphys.core.ir import BoardGeometry
from eprjphys.vcs.ci.board_inputs import _bom_rows_from_board
from eprjphys.vcs.ci.catalog import PARSE_FAILED_NOTE
from eprjphys.vcs.ci.context import CiRunContext, StageRun
from eprjphys.vcs.ci.findings import _make_finding


def run(ctx: CiRunContext, stage: StageRun) -> None:
    if ctx.parse_failed:
        stage.skip(PARSE_FAILED_NOTE)
        return

    loaded = ctx.ensure_board_loaded()
    rows = ctx.bom_rows if ctx.bom_rows is not None else _bom_rows_from_board(loaded)
    ctx.bom_stage_ran = True
    ref_counts, dup_refs = _check_duplicate_refdes(stage, loaded)
    _check_required_fields(ctx, stage, rows)
    dnp_refs = _check_dnp_nets(ctx, stage, loaded, rows)

    net_pad_counts: dict[str, int] = {net: 0 for net in loaded.nets}
    for pad in loaded.pads:
        if pad.net:
            net_pad_counts[pad.net] = net_pad_counts.get(pad.net, 0) + 1
    single_pin_nets = sorted(n for n, cnt in net_pad_counts.items() if cnt == 1)
    floating_nets = sorted(n for n, cnt in net_pad_counts.items() if cnt == 0)

    stage.metrics = {
        "component_count": len(loaded.components),
        "unique_refdes_count": len(ref_counts),
        "duplicate_refdes_count": len(dup_refs),
        "net_count": len(net_pad_counts),
        "single_pin_nets_count": len(single_pin_nets),
        "floating_nets_count": len(floating_nets),
        "dnp_count": len(dnp_refs),
    }
    ctx.metrics["duplicate_refdes_count"] = len(dup_refs)
    ctx.metrics["single_pin_nets_count"] = len(single_pin_nets)
    ctx.metrics["floating_nets_count"] = len(floating_nets)

    if ctx.is_jlc_container or ctx.design is not None or ctx.host_schematic is not None:
        with stage.optional_check("原理图电气检查"):
            _check_schematic(ctx, stage, loaded)


def _check_duplicate_refdes(
    stage: StageRun, loaded: BoardGeometry
) -> tuple[dict[str, int], list[str]]:
    ref_counts: dict[str, int] = {}
    for comp in loaded.components:
        if comp.refdes:
            ref_counts[comp.refdes] = ref_counts.get(comp.refdes, 0) + 1
    dup_refs = sorted(r for r, cnt in ref_counts.items() if cnt > 1)
    for ref in dup_refs:
        comp_hit = next(c for c in loaded.components if c.refdes == ref)
        stage.findings.append(
            _make_finding(
                rule_id="BOM_DUPLICATE_REFDES",
                severity="error",
                stage=stage.id,
                refdes=ref,
                layer=comp_hit.layer or None,
                x_mm=float(comp_hit.x_mm),
                y_mm=float(comp_hit.y_mm),
                message=(f"Duplicate reference designator '{ref}' ({ref_counts[ref]}x)."),
                measured=ref_counts[ref],
                limit=1,
            )
        )
    return ref_counts, dup_refs


def _check_required_fields(ctx: CiRunContext, stage: StageRun, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        if bool(row.get("dnp")):
            continue
        refdes = str(row.get("refdes") or "")
        for req_field in ctx.manifest.constraints.required_bom_fields:
            val = row.get(req_field)
            if val is None or (isinstance(val, str) and not val.strip()):
                stage.findings.append(
                    _make_finding(
                        rule_id="BOM_REQUIRED_FIELD",
                        severity="error",
                        stage=stage.id,
                        refdes=refdes or None,
                        layer=str(row.get("layer") or "") or None,
                        x_mm=(
                            float(row["x_mm"])
                            if isinstance(row.get("x_mm"), (int, float))
                            else None
                        ),
                        y_mm=(
                            float(row["y_mm"])
                            if isinstance(row.get("y_mm"), (int, float))
                            else None
                        ),
                        message=(
                            f"Component '{refdes}' is missing required BOM field '{req_field}'."
                        ),
                        measured="",
                        limit=req_field,
                    )
                )


def _check_dnp_nets(
    ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry, rows: list[dict[str, Any]]
) -> set[str]:
    disallowed_nets = set(ctx.manifest.constraints.disallowed_dnp_nets)
    dnp_refs = {str(r.get("refdes")) for r in rows if bool(r.get("dnp")) and r.get("refdes")}
    if disallowed_nets and dnp_refs:
        seen_dnp: set[tuple[str, str]] = set()
        for pad in loaded.pads:
            if pad.refdes in dnp_refs and pad.net in disallowed_nets:
                pair = (pad.refdes, pad.net)
                if pair in seen_dnp:
                    continue
                seen_dnp.add(pair)
                stage.findings.append(
                    _make_finding(
                        rule_id="BOM_DISALLOWED_DNP_NET",
                        severity="error",
                        stage=stage.id,
                        net=pad.net,
                        refdes=pad.refdes,
                        layer=pad.layer or None,
                        x_mm=float(pad.x_mm),
                        y_mm=float(pad.y_mm),
                        message=(
                            f"DNP component '{pad.refdes}' is connected to "
                            f"disallowed net '{pad.net}'."
                        ),
                        measured="DNP",
                        limit="populated",
                    )
                )
    return dnp_refs


def _check_schematic(ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry) -> None:
    """Schematic ERC and schematic-to-PCB comparison, when the project has a schematic."""
    from eprjphys.solvers.electrical_audit import run_netcheck, run_schematic_erc

    sch_snap, diag = ctx.load_schematic()
    if ctx.host_schematic is not None and ctx.report_schematic_diag is None:
        ctx.report_schematic_diag = diag
    if sch_snap is None or not sch_snap.pins:
        return
    erc_res = run_schematic_erc(sch_snap, design=ctx.design)
    nc_res = run_netcheck(sch_snap, loaded)
    ctx.netcheck_result = nc_res
    erc_errs = sum(1 for f in erc_res.findings if f.severity == "error")
    nc_errs = sum(1 for f in nc_res.findings if f.severity == "error")
    stage.metrics["electrical_erc_errors"] = erc_errs
    stage.metrics["electrical_netcheck_errors"] = nc_errs
    ctx.metrics["electrical_errors"] = erc_errs + nc_errs
    for e_item in (*erc_res.findings, *nc_res.findings):
        e_sev = str(e_item.severity or "warning").lower()
        if e_sev not in ("error", "warning", "warn"):
            continue
        stage.findings.append(
            _make_finding(
                rule_id=e_item.code,
                severity="error" if e_sev == "error" else "warning",
                stage=stage.id,
                refdes=next(iter(e_item.refdes), None),
                net=next(iter(e_item.nets), None),
                message=e_item.message,
            )
        )
