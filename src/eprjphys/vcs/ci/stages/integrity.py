"""S0: parse the board and audit the project container."""

from __future__ import annotations

from eprjphys.adapters.format_errors import describe_error
from eprjphys.vcs.ci.context import CiRunContext, StageRun
from eprjphys.vcs.ci.findings import _make_finding


def run(ctx: CiRunContext, stage: StageRun) -> None:
    try:
        _inspect_board(ctx, stage)
        if ctx.is_jlc_container:
            with stage.optional_check("工程格式检查"):
                _audit_container_format(ctx, stage)
    except Exception as exc:
        ctx.parse_failed = True
        stage.status = "fail"
        stage.findings.append(
            _make_finding(
                rule_id="INTEGRITY_PARSE_ERROR",
                severity="error",
                stage=stage.id,
                message=(
                    f"Failed to parse board '{ctx.board_path.name}': "
                    f"{describe_error(exc, max_chars=1000)}"
                ),
            )
        )


def _inspect_board(ctx: CiRunContext, stage: StageRun) -> None:
    loaded = ctx.ensure_board_loaded()
    stage.metrics = {
        "source_sha256": ctx.source_sha256,
        "copper_layers": len(loaded.copper_layers()),
        "nets": len(loaded.nets),
        "components": len(loaded.components),
        "traces": len(loaded.traces),
        "vias": len(loaded.vias),
        "pads": len(loaded.pads),
        "parse_warnings_count": len(loaded.parse_warnings),
    }
    ctx.metrics["copper_layers"] = stage.metrics["copper_layers"]
    ctx.metrics["nets"] = stage.metrics["nets"]
    ctx.metrics["components"] = stage.metrics["components"]
    ctx.metrics["parse_warnings_count"] = stage.metrics["parse_warnings_count"]
    for warn in loaded.parse_warnings:
        stage.findings.append(
            _make_finding(
                rule_id="INTEGRITY_PARSE_WARNING",
                severity="error" if ctx.gates.fail_on_parse_warnings else "warning",
                stage=stage.id,
                message=str(warn),
            )
        )


def _audit_container_format(ctx: CiRunContext, stage: StageRun) -> None:
    from eprjphys.adapters.jlc_format_audit import (
        audit_jlc_project_format,
    )

    fmt_audit = audit_jlc_project_format(ctx.board_path)
    stage.metrics["format_audit_ok"] = bool(fmt_audit.ok)
    stage.metrics["format_audit_errors"] = int(fmt_audit.error_count)
    stage.metrics["format_audit_warnings"] = int(fmt_audit.warning_count)
    ctx.metrics["format_audit_errors"] = int(fmt_audit.error_count)
    for f_item in fmt_audit.findings:
        f_sev = str(f_item.severity or "warning").lower()
        if f_sev != "error":
            continue
        loc = f" ({f_item.file_rel}:{f_item.line_no})" if f_item.file_rel else ""
        stage.findings.append(
            _make_finding(
                rule_id=f"FORMAT_{f_item.code}",
                severity="error",
                stage=stage.id,
                message=f"{f_item.message}{loc}",
            )
        )
