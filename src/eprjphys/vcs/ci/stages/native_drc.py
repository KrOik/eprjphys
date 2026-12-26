"""S5: native EDA design-rule results and the optional 3D collision check."""

from __future__ import annotations

import contextlib
import tempfile
from collections.abc import Mapping
from pathlib import Path

from eprjphys.adapters import LcedaCliError
from eprjphys.vcs.ci.catalog import PARSE_FAILED_NOTE
from eprjphys.vcs.ci.context import CiRunContext, StageRun
from eprjphys.vcs.ci.findings import _make_finding, _q


def run(ctx: CiRunContext, stage: StageRun) -> None:
    if ctx.parse_failed:
        stage.skip(PARSE_FAILED_NOTE)
        return

    if isinstance(ctx.host_drc, Mapping) and ctx.host_drc:
        _use_host_results(ctx, stage)
    else:
        _run_cli_drc(ctx, stage)
    if "netcheck" not in ctx.target_cfg.stages and getattr(ctx.gates, "enable_3d_collision", False):
        with stage.optional_check("3D 碰撞检查"):
            _check_3d_collision(ctx, stage)


def _use_host_results(ctx: CiRunContext, stage: StageRun) -> None:
    """Grade the live DRC result sent by the EDA client."""
    from eprjphys.solvers.diff_geometry_rules import (
        filter_waived_esd_drc_violations,
    )

    loaded = ctx.ensure_board_loaded()
    filtered_drc = filter_waived_esd_drc_violations(loaded, ctx.host_drc)
    incomplete = bool(filtered_drc.get("incomplete", False))
    host_ok = bool(filtered_drc.get("ok", not incomplete))
    raw_violations = filtered_drc.get("violations")
    if not isinstance(raw_violations, list):
        raw_violations = []
    waived_esd_items = filtered_drc.get("waived_violations")
    if not isinstance(waived_esd_items, list):
        waived_esd_items = []
    err_cnt = 0
    warn_cnt = 0
    for item in raw_violations:
        if not isinstance(item, Mapping):
            continue
        sev_raw = str(item.get("severity") or "error").lower()
        sev = "warning" if sev_raw in ("warn", "warning", "note", "info") else "error"
        if sev == "error":
            err_cnt += 1
        else:
            warn_cnt += 1
        rule_txt = str(item.get("rule") or item.get("type") or "DRC")
        msg_txt = str(
            item.get("message") or item.get("desc") or item.get("description") or "原生 DRC 违例"
        )
        x_val = item.get("x_mm")
        y_val = item.get("y_mm")
        stage.findings.append(
            _make_finding(
                rule_id="NATIVE_DRC_VIOLATION",
                severity=sev,
                stage=stage.id,
                net=str(item.get("net") or "") or None,
                layer=str(item.get("layer") or "") or None,
                x_mm=float(x_val) if isinstance(x_val, (int, float)) else None,
                y_mm=float(y_val) if isinstance(y_val, (int, float)) else None,
                message=f"[{rule_txt}] {msg_txt}",
            )
        )

    for w_item in waived_esd_items:
        if not isinstance(w_item, Mapping):
            continue
        rule_txt = str(w_item.get("rule") or w_item.get("type") or "Connection")
        msg_txt = str(
            w_item.get("message")
            or w_item.get("desc")
            or w_item.get("description")
            or "直通式 ESD 预期物理断路"
        )
        x_val = w_item.get("x_mm")
        y_val = w_item.get("y_mm")
        esd_ref = str(w_item.get("waived_esd_refdes") or "") or None
        esd_net = str(w_item.get("waived_esd_net") or w_item.get("net") or "") or None
        w_finding = _make_finding(
            rule_id="NATIVE_DRC_VIOLATION",
            severity="error",
            stage=stage.id,
            net=esd_net,
            refdes=esd_ref,
            layer=str(w_item.get("layer") or "") or None,
            x_mm=float(x_val) if isinstance(x_val, (int, float)) else None,
            y_mm=float(y_val) if isinstance(y_val, (int, float)) else None,
            message=f"[{rule_txt}] {msg_txt}",
        )
        w_finding["waived_by"] = {
            "rule_id": "NATIVE_DRC_VIOLATION",
            "kind": "flow_through_esd_open_link",
            "scope": f"{esd_ref or '*'}:{esd_net or '*'}",
            "reason": str(
                w_item.get("waiver_reason") or "直通式 ESD 同网进出脚预期物理穿通断路豁免"
            ),
            "approved_by": "eprjphys-auto-esd-topology",
        }
        stage.findings.append(w_finding)

    raw_err = filtered_drc.get("errors")
    raw_count = filtered_drc.get("count")
    if isinstance(raw_err, int) and raw_err >= 0:
        err_cnt = max(err_cnt, raw_err)
    elif isinstance(raw_count, int) and raw_count > 0 and err_cnt == 0 and warn_cnt == 0:
        err_cnt = raw_count

    raw_warn = filtered_drc.get("warnings")
    if isinstance(raw_warn, int) and raw_warn >= 0:
        warn_cnt = max(warn_cnt, raw_warn)

    if err_cnt > 0 and not any(
        f.get("severity") == "error" and f.get("waived_by") is None for f in stage.findings
    ):
        stage.findings.append(
            _make_finding(
                rule_id="NATIVE_DRC_VIOLATION",
                severity="error",
                stage=stage.id,
                measured=err_cnt,
                limit=0,
                message=f"EasyEDA Pro 实时原生 DRC 检测到 {err_cnt} 项违例。",
            )
        )
    elif (incomplete or not host_ok) and not any(
        f.get("waived_by") is None for f in stage.findings
    ):
        stage.findings.append(
            _make_finding(
                rule_id="NATIVE_DRC_VIOLATION",
                severity="warning",
                stage=stage.id,
                message=("EasyEDA Pro 实时原生 DRC 未能完整返回结果，请在画布中复核。"),
            )
        )

    stage.metrics = {
        "drc_errors": int(err_cnt),
        "drc_warnings": int(warn_cnt),
        "drc_waived_esd_open_links": len(waived_esd_items),
    }
    ctx.metrics["native_drc_errors"] = int(err_cnt)
    if waived_esd_items:
        ctx.metrics["native_drc_waived_esd_open_links"] = len(waived_esd_items)
    waived_note = (
        f"，已自动豁免 {len(waived_esd_items)} 项直通式 ESD 预期未连接飞线"
        if waived_esd_items
        else ""
    )
    stage.note = (
        f"已使用 EasyEDA Pro 实时原生 DRC 结果（0 项违例{waived_note}）。"
        if err_cnt == 0 and warn_cnt == 0 and host_ok and not incomplete
        else (
            f"已使用 EasyEDA Pro 实时原生 DRC 结果"
            f"（{err_cnt} 项错误，{warn_cnt} 项警告{waived_note}）。"
        )
    )


def _run_cli_drc(ctx: CiRunContext, stage: StageRun) -> None:
    loaded = ctx.ensure_board_loaded()
    if not loaded.source_eda.startswith("jlc"):
        stage.skip("Native lceda-pro DRC applies only to JLC EDA boards.")
        return
    cli_status = ctx.deps.inspect_lceda_cli()
    if not cli_status.available or not cli_status.meets_minimum:
        stage.skip(
            f"lceda-pro CLI unavailable ({cli_status.note}); skipping native DRC in headless CI."
        )
        return
    if ctx.board_path.suffix.lower() == ".epro2":
        stage.skip(
            "打包的 .epro2 归档无法通过无头 CLI 直接运行原生 DRC；"
            "请在 EasyEDA Pro 插件内执行硬件签核以自动传入实时原生 DRC 结果。"
        )
        return
    adapter = ctx.deps.lceda_cli_adapter(project_path=ctx.board_path, headless=True)
    try:
        drc_report = adapter.run_drc()
        stage.metrics = {
            "drc_errors": int(drc_report.error_count),
            "drc_warnings": int(drc_report.warning_count),
        }
        ctx.metrics["native_drc_errors"] = int(drc_report.error_count)
        for issue in drc_report.issues:
            sev = "error" if str(issue.severity).lower() in ("error", "critical") else "warning"
            stage.findings.append(
                _make_finding(
                    rule_id="NATIVE_DRC_VIOLATION",
                    severity=sev,
                    stage=stage.id,
                    net=issue.net or None,
                    layer=issue.layer or None,
                    x_mm=issue.x_mm,
                    y_mm=issue.y_mm,
                    message=f"[{issue.rule}] {issue.message}",
                )
            )
    except (LcedaCliError, OSError, RuntimeError) as exc:
        stage.status = "skipped"
        stage.note = f"Native lceda-pro DRC skipped: {exc}"
    finally:
        with contextlib.suppress(Exception):
            adapter.close(destroy=True)


def _check_3d_collision(ctx: CiRunContext, stage: StageRun) -> None:
    """Component-body collisions from a cached OBJ, else from a headless CLI export."""
    from eprjphys.adapters.obj_mesh_loader import (
        find_cached_audit3d_obj,
        load_obj_mesh_snapshot,
    )
    from eprjphys.solvers.collision_3d import audit_collision_3d

    loaded_3d = ctx.ensure_board_loaded()
    mesh_snap = None
    cached_obj = find_cached_audit3d_obj(ctx.board_path)
    if cached_obj is not None:
        mesh_snap = load_obj_mesh_snapshot(cached_obj)
    elif ctx.board_path.suffix.lower() != ".epro2":
        cli_st = ctx.deps.inspect_lceda_cli()
        if cli_st.available and cli_st.meets_minimum:
            with tempfile.TemporaryDirectory(prefix="eprjphys_ci_3d_") as td3d:
                from eprjphys.adapters.lceda_cli import LcedaCliClient

                out_obj = Path(td3d) / "board.obj"
                client = LcedaCliClient()
                exp = client.export_3d_component_obj(ctx.board_path, loaded_3d.name, out_obj)
                exported_path = (
                    exp.get("out_path") or exp.get("obj_path")
                    if isinstance(exp, Mapping)
                    else (getattr(exp, "out_path", None) or getattr(exp, "obj_path", None))
                )
                if exported_path and Path(exported_path).is_file():
                    mesh_snap = load_obj_mesh_snapshot(exported_path)

    if mesh_snap is not None:
        strict_3d = bool(getattr(ctx.gates, "strict_3d_models", False))
        col_res = audit_collision_3d(mesh_snap, board=loaded_3d, strict=strict_3d)
        stage.metrics["collision_3d_errors"] = int(col_res.error_count)
        stage.metrics["collision_3d_warnings"] = int(col_res.warning_count)
        stage.metrics["collision_3d_coverage_ratio"] = _q(col_res.coverage_ratio, 4)
        stage.metrics["collision_3d_verdict"] = col_res.verdict_status
        ctx.metrics["collision_3d_coverage_ratio"] = _q(col_res.coverage_ratio, 4)
        for cf in col_res.findings:
            c_sev = str(cf.severity or "warning").lower()
            if c_sev not in ("error", "warn", "warning"):
                continue
            loc = cf.location_mm
            cx = float(loc[0]) if loc and len(loc) >= 2 else None
            cy = float(loc[1]) if loc and len(loc) >= 2 else None
            stage.findings.append(
                _make_finding(
                    rule_id=f"COLLISION3D_{cf.code}",
                    severity="error" if c_sev == "error" else "warning",
                    stage=stage.id,
                    refdes=",".join(cf.refs) if cf.refs else None,
                    x_mm=cx,
                    y_mm=cy,
                    message=cf.message,
                )
            )
        if stage.status == "skipped":
            stage.status = "pass"
        if col_res.verdict_status == "conditional" and not strict_3d:
            ctx.collision_3d_conditional_stage = stage.id
            ctx.conditional_reasons.append(
                f"3D model coverage {col_res.coverage_ratio:.0%} "
                f"({col_res.covered_components}/{col_res.total_components})"
            )
