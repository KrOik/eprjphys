"""Quality gates over layout, rail, impedance and base-versus-head physics results."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from eprjphys.vcs.ci.findings import _make_finding, _q
from eprjphys.vcs.manifest import GatesConfig


def _layout_checks(
    board,
    intent,
    stage_id,
    *,
    layout_limit_overrides: Mapping[str, Any] | None = None,
):
    """Surface the same measured rows as readiness; do not truncate at the CI boundary."""
    from eprjphys.solvers.board_studies import study_board

    studied = study_board(board, intent, {})
    if layout_limit_overrides:
        from eprjphys.core.layout_limits import resolve_layout_limits
        from eprjphys.report.summary import layout_summary
        from eprjphys.solvers.layout_pitfalls import audit_layout

        resolved_limits = resolve_layout_limits(layout_limit_overrides)
        layout = layout_summary(
            audit_layout(studied, intent, layout_limits=resolved_limits),
            layout_limits=resolved_limits,
        )
    else:
        from eprjphys.pipeline import run_layout_audit

        layout = run_layout_audit(studied, intent)
    rows = []
    for row in layout["findings"]:
        finding = _make_finding(
            rule_id=row["rule_code"],
            severity="warning",
            message=(
                f"{row['headline']} {row['measured_text']}。{row['why']} {row['fix_suggestion']}"
            ),
            stage=stage_id,
            net=row["net"],
            refdes=row["refdes"] or None,
        )
        finding.update(row, fix_hint=row["fix_suggestion"])
        rows.append(finding)
    return rows, {
        "layout_findings_count": layout["finding_count"],
        "layout_skipped_count": sum(layout["skipped"].values()),
        "layout_checks_count": sum(layout["checked"].values()),
    }


def _evaluate_rail_gates(
    rail_scan: Any, gates: GatesConfig, stage_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    rails = list(getattr(rail_scan, "rails", []))
    skipped_rails = list(getattr(rail_scan, "skipped_rails", []) or [])
    skipped_envelopes = list(getattr(rail_scan, "skipped_envelopes", []) or [])

    worst_ir_drop_mv: float | None = None
    worst_temp_rise_c: float | None = None

    for rail in rails:
        drop_mv = float(rail.max_drop_mv)
        if worst_ir_drop_mv is None or drop_mv > worst_ir_drop_mv:
            worst_ir_drop_mv = drop_mv
        if gates.max_ir_drop_mv is not None and drop_mv > float(gates.max_ir_drop_mv):
            findings.append(
                _make_finding(
                    rule_id="GATE_MAX_IR_DROP_MV",
                    severity="error",
                    stage=stage_id,
                    net=rail.net,
                    message=(
                        f"Rail '{rail.net}' max IR-drop {drop_mv:.2f} mV exceeds budget "
                        f"{gates.max_ir_drop_mv:.2f} mV."
                    ),
                    measured=drop_mv,
                    limit=float(gates.max_ir_drop_mv),
                )
            )
        if rail.peak_temp_rise_c is not None:
            tr = float(rail.peak_temp_rise_c)
            if worst_temp_rise_c is None or tr > worst_temp_rise_c:
                worst_temp_rise_c = tr
            if gates.max_temp_rise_c is not None and tr > float(gates.max_temp_rise_c):
                findings.append(
                    _make_finding(
                        rule_id="GATE_MAX_TEMP_RISE_C",
                        severity="error",
                        stage=stage_id,
                        net=rail.net,
                        message=(
                            f"Rail '{rail.net}' peak temperature rise {tr:.2f} K exceeds "
                            f"budget {gates.max_temp_rise_c:.2f} K."
                        ),
                        measured=tr,
                        limit=float(gates.max_temp_rise_c),
                    )
                )

    has_rail_budget = gates.max_ir_drop_mv is not None or gates.max_temp_rise_c is not None
    env_by_net: dict[str, Mapping[str, Any]] = {}
    for env in skipped_envelopes:
        if isinstance(env, Mapping) and env.get("net"):
            env_by_net[str(env["net"])] = env

    emitted_skipped: set[str] = set()
    for env in skipped_envelopes:
        if not isinstance(env, Mapping):
            continue
        net_name = str(env.get("net") or "").strip()
        if not net_name or net_name in emitted_skipped:
            continue
        reason = str(env.get("reason") or "").strip()
        if reason in {"max_rails", "missing_roles"} and not env.get("declared_rail"):
            continue
        solve_err = str(env.get("solve_error") or "").strip()
        is_declared_or_failed = bool(
            env.get("declared_rail")
            or solve_err
            or reason in {"missing_copper", "missing_terminals", "solve_failed"}
        )
        if not (is_declared_or_failed or (has_rail_budget and net_name in skipped_rails)):
            continue
        emitted_skipped.add(net_name)
        detail = solve_err or reason or str(env.get("status") or "unsolvable")
        findings.append(
            _make_finding(
                rule_id="GATE_RAIL_UNSOLVABLE",
                severity="error",
                stage=stage_id,
                net=net_name,
                message=(
                    f"Rail '{net_name}' could not be solved for DC IR / thermal verification "
                    f"(open circuit or invalid terminals: {detail})."
                ),
                measured="OPEN_OR_UNSOLVABLE",
                limit=(
                    float(gates.max_ir_drop_mv)
                    if gates.max_ir_drop_mv is not None
                    else "connected"
                ),
            )
        )

    if has_rail_budget:
        for net_name in skipped_rails:
            clean_net = str(net_name or "").strip()
            if not clean_net or clean_net in emitted_skipped:
                continue
            env = env_by_net.get(clean_net) or {}
            reason = str(env.get("reason") or "").strip()
            if reason == "missing_roles" and not env.get("declared_rail"):
                continue
            emitted_skipped.add(clean_net)
            detail = str(env.get("solve_error") or reason or "skipped")
            findings.append(
                _make_finding(
                    rule_id="GATE_RAIL_UNSOLVABLE",
                    severity="error",
                    stage=stage_id,
                    net=clean_net,
                    message=(
                        f"Rail '{clean_net}' failed DC IR / thermal gate solve ({detail})."
                    ),
                    measured="OPEN_OR_UNSOLVABLE",
                    limit=(
                        float(gates.max_ir_drop_mv)
                        if gates.max_ir_drop_mv is not None
                        else float(gates.max_temp_rise_c or 0.0)
                    ),
                )
            )

    return findings, {
        "rails_scanned": len(rails),
        "rails_skipped": len(skipped_rails),
        "worst_ir_drop_mv": _q(worst_ir_drop_mv, 3),
        "worst_temp_rise_c": _q(worst_temp_rise_c, 2),
    }


def _evaluate_impedance_gates(
    impedance_summary: Mapping[str, Any] | None, gates: GatesConfig, stage_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    imp_violations: int | None = None
    if impedance_summary is not None:
        raw_v = impedance_summary.get("violations_count")
        if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
            imp_violations = int(raw_v)
            if gates.max_impedance_violations is not None and imp_violations > int(
                gates.max_impedance_violations
            ):
                findings.append(
                    _make_finding(
                        rule_id="GATE_MAX_IMPEDANCE_VIOLATIONS",
                        severity="error",
                        stage=stage_id,
                        message=(
                            f"Impedance scan reported {imp_violations} violation(s), exceeding "
                            f"budget {gates.max_impedance_violations}."
                        ),
                        measured=imp_violations,
                        limit=int(gates.max_impedance_violations),
                    )
                )

            elif imp_violations > 0 and gates.max_impedance_violations is None:
                findings.append(
                    _make_finding(
                        rule_id="IMPEDANCE_REVIEW_REQUIRED",
                        severity="warning",
                        stage=stage_id,
                        message=(
                            f"Impedance scan reported {imp_violations} violation(s). "
                            "No blocking budget is configured. Review before release."
                        ),
                        measured=imp_violations,
                    )
                )

    return findings, {"impedance_violations": imp_violations}


def _evaluate_diff_gates(
    physics_diff: Mapping[str, Any] | None, gates: GatesConfig, stage_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    return_path_delta: int | None = None
    physics_verdict: str | None = None
    if physics_diff is not None:
        physics_verdict = str(physics_diff.get("verdict") or "") or None
        for rdiff in physics_diff.get("rail_diffs") or []:
            if not isinstance(rdiff, Mapping):
                continue
            net_name = str(rdiff.get("net") or "")
            delta_mv = rdiff.get("delta_drop_mv")
            before_mv = rdiff.get("before_drop_mv")
            if isinstance(delta_mv, (int, float)) and not isinstance(delta_mv, bool):
                if gates.max_ir_drop_regression_mv is not None and float(delta_mv) > float(
                    gates.max_ir_drop_regression_mv
                ):
                    findings.append(
                        _make_finding(
                            rule_id="GATE_IR_DROP_REGRESSION_MV",
                            severity="error",
                            stage=stage_id,
                            net=net_name or None,
                            message=(
                                f"Rail '{net_name}' IR-drop regressed by +{float(delta_mv):.2f} mV "
                                f"(limit +{gates.max_ir_drop_regression_mv:.2f} mV)."
                            ),
                            measured=float(delta_mv),
                            limit=float(gates.max_ir_drop_regression_mv),
                        )
                    )
                if (
                    gates.max_ir_drop_regression_pct is not None
                    and isinstance(before_mv, (int, float))
                    and not isinstance(before_mv, bool)
                    and float(before_mv) > 0.0
                    and float(delta_mv) > 0.0
                ):
                    pct = (float(delta_mv) / float(before_mv)) * 100.0
                    if pct > float(gates.max_ir_drop_regression_pct):
                        findings.append(
                            _make_finding(
                                rule_id="GATE_IR_DROP_REGRESSION_PCT",
                                severity="error",
                                stage=stage_id,
                                net=net_name or None,
                                message=(
                                    f"Rail '{net_name}' IR-drop regressed by +{pct:.2f}% "
                                    f"(limit +{gates.max_ir_drop_regression_pct:.2f}%)."
                                ),
                                measured=pct,
                                limit=float(gates.max_ir_drop_regression_pct),
                            )
                        )

        for mdelta in physics_diff.get("summary_deltas") or []:
            if not isinstance(mdelta, Mapping):
                continue
            if str(mdelta.get("name") or "") == "return_path_crossings":
                d_val = mdelta.get("delta")
                if isinstance(d_val, (int, float)) and not isinstance(d_val, bool):
                    return_path_delta = int(d_val)
                    if gates.max_return_split_increase is not None and return_path_delta > int(
                        gates.max_return_split_increase
                    ):
                        findings.append(
                            _make_finding(
                                rule_id="GATE_RETURN_SPLIT_INCREASE",
                                severity="error",
                                stage=stage_id,
                                message=(
                                    f"Return-path split crossings increased by "
                                    f"+{return_path_delta} "
                                    f"(limit +{gates.max_return_split_increase})."
                                ),
                                measured=return_path_delta,
                                limit=int(gates.max_return_split_increase),
                            )
                        )

    return findings, {
        "return_path_delta": return_path_delta,
        "physics_verdict": physics_verdict,
    }
