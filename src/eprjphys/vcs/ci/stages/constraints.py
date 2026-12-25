"""S4: project constraints, pad, assertion, DFM and layout-budget checks."""

from __future__ import annotations

from typing import Any

from eprjphys.core.ir import BoardGeometry
from eprjphys.vcs.ci.board_inputs import _bom_rows_from_board
from eprjphys.vcs.ci.catalog import PARSE_FAILED_NOTE
from eprjphys.vcs.ci.constraints import evaluate_constraints
from eprjphys.vcs.ci.context import CiRunContext, StageRun
from eprjphys.vcs.ci.findings import _gate_location_fields, _make_finding
from eprjphys.vcs.ci.gates import _layout_checks


def run(ctx: CiRunContext, stage: StageRun) -> None:
    if ctx.parse_failed:
        stage.skip(PARSE_FAILED_NOTE)
        return

    loaded = ctx.ensure_board_loaded()
    _check_project_rules(ctx, stage, loaded)

    # True-polygon padcheck_2d (SAME_NET_OVERLAP/SHORT/CUTOUT/BODY/MASK_MERGE).
    # Legacy readers only emitted a board-wide warning. Current
    # imports identify the affected pads, so check the rest.
    unmarked_fallback = any(
        "Footprint library missing" in str(w) for w in loaded.parse_warnings
    ) and not any(p.is_placeholder for p in loaded.pads)
    if getattr(ctx.gates, "enable_padcheck", False) and unmarked_fallback:
        stage.metrics["padcheck_skipped"] = "footprint_library_missing"
    elif getattr(ctx.gates, "enable_padcheck", False):
        with stage.optional_check("焊盘与阻焊检查"):
            _run_padcheck(ctx, stage, loaded)

    c_cfg = ctx.manifest.constraints
    if (
        getattr(c_cfg, "placement_review", None)
        or getattr(c_cfg, "design_intent", None)
        or ctx.design is not None
    ):
        with stage.optional_check("设计意图断言"):
            _run_assertions(ctx, stage, loaded, c_cfg)
    if getattr(ctx.gates, "enable_dfm_precheck", False):
        with stage.optional_check("铜层可制造性预检"):
            _run_dfm_precheck(ctx, stage, loaded, c_cfg)
    if ctx.layout_stage == "constraints" and ctx.gates.max_layout_findings is not None:
        rows, counts = _layout_checks(
            loaded,
            ctx.load_intent(loaded),
            stage.id,
            layout_limit_overrides=ctx.layout_limits or None,
        )
        stage.findings.extend(rows)
        stage.metrics.update(counts)
        ctx.metrics.update(counts)


def _check_project_rules(ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry) -> None:
    rows = ctx.bom_rows if ctx.bom_rows is not None else _bom_rows_from_board(loaded)
    c_violations = evaluate_constraints(loaded, ctx.manifest.constraints, bom=rows)
    if ctx.bom_stage_ran:
        # Avoid duplicating BOM checks already reported in S1:bom_netlist.
        bom_rule_ids = (
            "CONSTRAINT_REQUIRED_BOM_FIELD",
            "CONSTRAINT_DISALLOWED_DNP_NET",
        )
        c_violations = [v for v in c_violations if v.get("rule_id") not in bom_rule_ids]
    for v in c_violations:
        entry = dict(v)
        entry["stage"] = stage.id
        stage.findings.append(entry)
    stage.metrics = {"constraint_violations": len(stage.findings)}
    if bool(ctx.manifest.constraints.forbidden_keepout_overlap) or bool(
        getattr(ctx.gates, "enable_padcheck", False)
    ):
        stage.metrics["default_base_rules_active"] = True
    else:
        stage.metrics["default_base_rules_active"] = False
    ctx.metrics["constraint_violations"] = len(stage.findings)


def _run_padcheck(ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry) -> None:
    from eprjphys.solvers.padcheck_2d import run_padcheck

    pc_report = run_padcheck(loaded)
    pc_summary = pc_report.get("summary") or {}
    if "pads_checked" in pc_summary:
        stage.metrics["pads_checked"] = pc_summary["pads_checked"]
    if missing := pc_summary.get("unresolved_pad_records"):
        stage.metrics["padcheck_unresolved_pad_records"] = missing
        ctx.metrics["padcheck_unresolved_pad_records"] = missing
    pc_findings = pc_report.get("findings") or []
    blocking_codes = frozenset({"SAME_NET_OVERLAP", "SHORT", "CUTOUT", "BODY", "MASK_MERGE"})
    pc_err_cnt = sum(
        1
        for f in pc_findings
        if str(f.get("severity") or "").lower() == "error"
        and str(f.get("code") or "").removeprefix("PADCHECK_") in blocking_codes
    )
    pc_warn_cnt = sum(
        1
        for f in pc_findings
        if str(f.get("severity") or "").lower() in ("warn", "warning")
        or (
            str(f.get("severity") or "").lower() == "error"
            and str(f.get("code") or "").removeprefix("PADCHECK_") not in blocking_codes
        )
    )
    stage.metrics["padcheck_errors"] = pc_err_cnt
    stage.metrics["padcheck_warnings"] = pc_warn_cnt
    ctx.metrics["padcheck_errors"] = pc_err_cnt
    pc_limit = getattr(ctx.gates, "max_padcheck_errors", None)
    downgrade_pc = pc_limit is not None and pc_err_cnt <= int(pc_limit)
    for pf in pc_findings:
        p_sev = str(pf.get("severity") or "warning").lower()
        if p_sev not in ("error", "warn", "warning"):
            continue
        p_code = str(pf.get("code") or "PADCHECK")
        bare_code = p_code.removeprefix("PADCHECK_")
        is_blocking_code = bare_code in blocking_codes
        eff_sev = (
            "error"
            if (p_sev == "error" and is_blocking_code and not downgrade_pc)
            else ("warning" if is_blocking_code else "info")
        )
        p_rule = p_code if p_code.startswith("PADCHECK_") else f"PADCHECK_{p_code}"
        location = _gate_location_fields(pf)
        ref_str = location["refdes"]
        stage.findings.append(
            _make_finding(
                rule_id=p_rule,
                severity=eff_sev,
                stage=stage.id,
                **location,
                message=str(pf.get("message") or p_code),
                subject_zh=(
                    f"焊盘 {ref_str}" + (f"（{location['net']}）" if location["net"] else "")
                    if ref_str
                    else None
                ),
                rule_source_zh=("S4 默认基础规则：焊盘与阻焊真多边形检查（可在 签核判定线中开关）"),
                is_default_rule=True,
            )
        )


def _run_assertions(ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry, c_cfg: Any) -> None:
    """Declarative placement/routing and electrical intent assertions."""
    from eprjphys.solvers.declarative_assertions import (
        run_declarative_assertions,
    )

    decl_res = run_declarative_assertions(
        loaded,
        design=ctx.design,
        placement_review=getattr(c_cfg, "placement_review", None) or None,
        design_intent=getattr(c_cfg, "design_intent", None) or None,
    )
    decl_dict = decl_res.to_dict()
    decl_sum = decl_dict.get("summary") or {}
    stage.metrics["assertions_checked"] = int(decl_sum.get("checked", 0))
    stage.metrics["assertions_skipped"] = int(decl_sum.get("skipped", 0))
    stage.metrics["assertions_errors"] = int(decl_sum.get("errors", 0))
    ctx.metrics["assertions_errors"] = int(decl_sum.get("errors", 0))
    for af in decl_res.findings:
        a_sev = str(af.severity or "warning").lower()
        if a_sev not in ("error", "warn", "warning"):
            continue
        stage.findings.append(
            _make_finding(
                rule_id=af.code,
                severity="error" if a_sev == "error" else "warning",
                stage=stage.id,
                refdes=af.refdes or None,
                net=af.net or None,
                message=af.message,
            )
        )


def _run_dfm_precheck(
    ctx: CiRunContext, stage: StageRun, loaded: BoardGeometry, c_cfg: Any
) -> None:
    """Optional local copper DFM precheck (D001-D014)."""
    from eprjphys.solvers.copper_dfm import run_copper_dfm

    dfm_report = run_copper_dfm(
        loaded,
        rules=getattr(c_cfg, "dfm_rules", None) or None,
        design=ctx.design,
    )
    dfm_sum = dfm_report.get("summary") or {}
    if missing := dfm_sum.get("unresolved_pad_records"):
        stage.metrics["dfm_unresolved_pad_records"] = missing
        ctx.metrics["dfm_unresolved_pad_records"] = missing
    dfm_score = int(dfm_sum.get("score", 100))
    dfm_findings = dfm_report.get("findings") or []
    stage.metrics["dfm_score"] = dfm_score
    stage.metrics["dfm_errors"] = int(dfm_sum.get("errors", 0))
    stage.metrics["dfm_warnings"] = int(dfm_sum.get("warnings", 0))
    ctx.metrics["dfm_score"] = dfm_score
    for df in dfm_findings:
        d_sev = str(df.get("severity") or "warning").lower()
        if d_sev not in ("error", "warn", "warning"):
            continue
        stage.findings.append(
            _make_finding(
                rule_id=str(df.get("code") or "DFM"),
                severity="error" if d_sev == "error" else "warning",
                stage=stage.id,
                **_gate_location_fields(df),
                message=str(df.get("message") or ""),
            )
        )
    min_dfm = getattr(ctx.gates, "min_dfm_score", None)
    if min_dfm is not None and dfm_score < int(min_dfm):
        stage.findings.append(
            _make_finding(
                rule_id="GATE_MIN_DFM_SCORE",
                severity="error",
                stage=stage.id,
                measured=dfm_score,
                limit=int(min_dfm),
                message=(
                    f"DFM precheck score {dfm_score} is below minimum "
                    f"gate threshold {int(min_dfm)}."
                ),
            )
        )
