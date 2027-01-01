"""S6: compare schematic pins with PCB pads."""

from __future__ import annotations

from typing import Any

from eprjphys.adapters.format_errors import describe_error
from eprjphys.vcs.ci.context import CiRunContext, StageRun
from eprjphys.vcs.ci.findings import _make_finding


def run(ctx: CiRunContext, stage: StageRun) -> None:
    try:
        schematic, sch_diag = ctx.load_schematic()
        if ctx.host_schematic is None:
            sch_diag = _archive_diagnosis(ctx, schematic)
        ctx.report_schematic_diag = sch_diag
        if schematic is None or not schematic.pins:
            _skip_without_pins(stage, sch_diag)
        else:
            _compare_nets(ctx, stage, schematic, sch_diag)
    except Exception as exc:
        stage.status = "fail"
        stage.findings.append(
            _make_finding(
                rule_id="NETCHECK_FAILED",
                severity="error",
                stage=stage.id,
                message=f"原理图网络核对失败，{describe_error(exc)}",
            )
        )


def _archive_diagnosis(ctx: CiRunContext, schematic: Any) -> dict[str, Any]:
    """Explain where the schematic came from, or why the archive has none."""
    if schematic is not None and getattr(schematic, "pins", None):
        sch_pages = list(getattr(schematic, "pages", ()) or ())
        return {
            **(dict(ctx.host_schematic_diag) if ctx.host_schematic_diag else {}),
            "ok": True,
            "source": "board_archive",
            "sheet_count": len(sch_pages) or 1,
            "sheet_names": sch_pages,
            "pin_count": len(schematic.pins),
            "reason_code": "ok",
        }
    from eprjphys.adapters.jlc_schematic import diagnose_archive_schematic_absence

    is_kicad_path = (
        ctx.board_path is not None
        and ctx.board_path.suffix.lower() in {".kicad_pcb", ".kicad_pro"}
    )
    arc_diag = diagnose_archive_schematic_absence(
        ctx.board_path if (ctx.is_jlc_container or is_kicad_path) else None
    )
    sch_diag = {
        **arc_diag,
        **(dict(ctx.host_schematic_diag) if ctx.host_schematic_diag else {}),
        "ok": False,
        "pin_count": 0,
    }
    if not sch_diag.get("reason_code"):
        sch_diag["reason_code"] = arc_diag.get("reason_code", "no_schematic_pins")
    if not sch_diag.get("reason_zh"):
        sch_diag["reason_zh"] = arc_diag.get("reason_zh", "未读取到原理图引脚。")
    return sch_diag


def _skip_without_pins(stage: StageRun, sch_diag: dict[str, Any]) -> None:
    stage.status = "skipped"
    diag_reason_zh = str(sch_diag.get("reason_zh") or "").strip()
    base_skip_note = "未读取到原理图引脚，请连接包含原理图的嘉立创工程。"
    stage.note = (
        f"{base_skip_note}（诊断：{diag_reason_zh}）"
        if diag_reason_zh
        and diag_reason_zh != "未读取到原理图引脚。"
        and diag_reason_zh not in base_skip_note
        else base_skip_note
    )
    stage.metrics["schematic_fetch_diag"] = sch_diag
    stage.extra["schematic_fetch_diag"] = sch_diag
    stage.extra["reason"] = str(sch_diag.get("reason_code") or "no_schematic_pins")
    if diag_reason_zh:
        stage.extra["diagnostic_detail"] = diag_reason_zh


def _compare_nets(
    ctx: CiRunContext, stage: StageRun, schematic: Any, sch_diag: dict[str, Any]
) -> None:
    from eprjphys.solvers.electrical_audit import run_netcheck

    result = ctx.netcheck_result
    if result is None:
        result = run_netcheck(schematic, ctx.ensure_board_loaded())
    if result.stats.get("runnable") is False:
        raise ValueError("未读取到可比较的 PCB 网络")
    errors = result.error_count
    sch_pages = list(getattr(schematic, "pages", ()) or ())
    stage.metrics["electrical_netcheck_errors"] = errors
    for key in (
        "auto_rename_net_count", "auto_rename_pin_count",
        "explicit_alias_count", "pcb_alias_count",
        "superseded_pad_net_count", "non_pin_count",
    ):
        if result.stats.get(key):
            stage.metrics[key] = result.stats[key]
    stage.metrics["schematic_sheets_count"] = len(sch_pages) or int(
        sch_diag.get("sheet_count") or 1
    )
    if sch_pages:
        stage.metrics["schematic_sheet_names"] = sch_pages
    stage.metrics["schematic_pins_count"] = len(schematic.pins)
    if sch_diag.get("source"):
        stage.metrics["schematic_source"] = sch_diag["source"]
    stage.metrics["schematic_fetch_diag"] = sch_diag
    stage.extra["schematic_fetch_diag"] = sch_diag
    if sch_pages:
        stage.note = (
            f"已核对 {len(sch_pages)} 张原理图图页"
            f"（{', '.join(sch_pages[:6])}），共 {len(schematic.pins)} 个引脚。"
        )
    if auto_pins := result.stats.get("auto_rename_pin_count"):
        stage.note += (
            f"已验证 {result.stats['auto_rename_net_count']} 个自动命名网络"
            f"（{auto_pins} 个引脚）的完整端点集合一致。"
        )
    ctx.metrics["electrical_errors"] = errors
    for item in result.findings:
        if item.severity in ("error", "warning", "warn"):
            stage.findings.append(
                _make_finding(
                    rule_id=item.code,
                    severity="error" if item.severity == "error" else "warning",
                    stage=stage.id,
                    refdes=next(iter(item.refdes), None),
                    net=next(iter(item.nets), None),
                    message=item.message,
                )
            )
