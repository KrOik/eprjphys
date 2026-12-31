"""Unified multi-physics engineering signoff dossier generator and Markdown renderer.

Aggregates heterogeneous solver study outputs (SI/PI/thermal/EM/thermo-mechanical) into a
single integrity-sealed dossier with strict confidence-level separation:
- ``verified`` studies passing their check enter ``verified_checks``.
- ``verified`` studies failing hard limits enter ``blocking_issues``.
- ``screen_only`` or ``unverified`` studies are never silently promoted to ``signoff_ready``;
  they enter ``screen_only_checks`` and generate explicit promotion blockers/warnings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from eprjphys.core.watermark import build_payload, seal_structured_dict


def _extract_provenance_field(study: Mapping[str, Any], key: str, default: str) -> str:
    val = study.get(key)
    if isinstance(val, str) and val.strip():
        return val.strip()
    prov = study.get("provenance")
    if isinstance(prov, Mapping):
        pval = prov.get(key)
        if isinstance(pval, str) and pval.strip():
            return pval.strip()
    return default


def _extract_pass_state(study: Mapping[str, Any]) -> bool | None:
    for key in (
        "passed",
        "within_ipc_limit",
        "within_target_cycles",
        "within_limit",
        "target_met",
        "all_within_limit",
        "ok",
    ):
        val = study.get(key)
        if isinstance(val, bool):
            return val
    # Fall back to nested conservation / passivity flags if present.
    prov = study.get("provenance")
    if isinstance(prov, Mapping):
        cons = prov.get("conservation")
        if isinstance(cons, Mapping) and isinstance(cons.get("passed"), bool):
            return bool(cons["passed"])
    return None


def _extract_key_metric(study: Mapping[str, Any]) -> str:
    """Summarize the single most informative engineering metric for a table row."""
    candidates: list[tuple[str, str]] = [
        ("max_bow_pct", "bow={:.3f}%"),
        ("worst_s_cd21_db", "S_cd21={:.2f} dB"),
        ("max_s_cd21_db", "S_cd21={:.2f} dB"),
        ("r_th_k_per_w", "R_th={:.3f} K/W"),
        ("effective_r_th_k_per_w", "R_th={:.3f} K/W"),
        ("r_th_eff_k_w", "R_th={:.3f} K/W"),
        ("peak_temp_c", "T_peak={:.2f} C"),
        ("n50_cycles", "N50={:.0f} cyc"),
        ("worst_z_after_ohm", "Z_max={:.4f} ohm"),
        ("max_z_after_ohm", "Z_max={:.4f} ohm"),
        ("final_max_z_ohm", "Z_max={:.4f} ohm"),
        ("eye_height_v", "EH={:.3f} V"),
        ("crowding_ratio", "crowd={:.2f}x"),
        ("yield_pct", "yield={:.2f}%"),
        ("middlebrook_margin_db", "margin={:.2f} dB"),
        ("worst_margin_db", "margin={:.2f} dB"),
        ("l_loop_nh", "L_loop={:.2f} nH"),
        ("efficiency_pct", "eff={:.2f}%"),
        ("max_droop_pct", "droop={:.2f}%"),
        ("peak_v_ic_v", "V_ic={:.2f} V"),
        ("min_life_hours", "life={:.0f} h"),
        ("flagged_count", "flagged={:.0f}"),
        ("violation_count", "violations={:.0f}"),
        ("fail_count", "fail={:.0f}"),
    ]
    for key, fmt in candidates:
        val = study.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return fmt.format(float(val))
    if isinstance(study.get("n50_cycles"), type(None)) and "shear_strain_range" in study:
        return "N50=inf (zero strain)"
    if "error" in study and study["error"]:
        return f"error={str(study['error'])[:48]}"
    return "n/a"


def _normalize_study_entries(
    studies: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
) -> list[tuple[str, Mapping[str, Any]]]:
    if isinstance(studies, Mapping):
        return [(str(k), v) for k, v in studies.items()]
    out: list[tuple[str, Mapping[str, Any]]] = []
    for idx, item in enumerate(studies):
        name = str(item.get("study_name") or item.get("name") or f"study_{idx + 1}")
        out.append((name, item))
    return out


def build_multiphysics_signoff_dossier(
    board_name: str,
    studies: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
    *,
    surface: str = "cli",
    include_seal: bool = True,
    seal_key: str | bytes | None = None,
    generated_at_utc: str | None = None,
) -> dict[str, Any]:
    """Build an R3-compliant multi-physics signoff dossier with optional EPWM v1 seal."""
    entries = _normalize_study_entries(studies)
    if not entries:
        raise ValueError("studies must contain at least one study result")

    rows: list[dict[str, Any]] = []
    blocking_issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    verified_checks: list[str] = []
    screen_only_checks: list[str] = []
    signoff_blockers: list[str] = []

    for name, study in entries:
        basis = _extract_provenance_field(study, "model_basis", "unknown")
        confidence = _extract_provenance_field(study, "confidence_level", "unverified")
        passed = _extract_pass_state(study)
        metric = _extract_key_metric(study)
        has_error = bool(study.get("error"))
        passivity_failed = study.get("passivity_ok") is False

        if has_error:
            status = "error"
            blocking_issues.append(
                {
                    "study": name,
                    "reason": f"solver_error: {study.get('error')}",
                    "confidence_level": confidence,
                }
            )
            signoff_blockers.append(f"{name}: solver error")
        elif passivity_failed:
            status = "fail"
            blocking_issues.append(
                {
                    "study": name,
                    "reason": "passivity check failed",
                    "confidence_level": confidence,
                }
            )
            signoff_blockers.append(f"{name}: passivity check failed")
        elif confidence == "verified":
            if passed is False:
                status = "fail"
                blocking_issues.append(
                    {
                        "study": name,
                        "reason": f"verified study exceeded limit ({metric})",
                        "confidence_level": confidence,
                    }
                )
                signoff_blockers.append(f"{name}: failed verified check")
            elif passed is True:
                status = "pass"
                verified_checks.append(name)
            else:
                status = "incomplete"
                warnings.append(
                    {
                        "study": name,
                        "reason": "verified study missing explicit pass/fail predicate",
                        "confidence_level": confidence,
                    }
                )
                signoff_blockers.append(f"{name}: missing pass/fail predicate")
        else:
            # screen_only or unverified: NEVER promoted to verified signoff.
            screen_only_checks.append(name)
            if passed is False:
                status = "screen_fail"
                warnings.append(
                    {
                        "study": name,
                        "reason": f"{confidence} check below target ({metric})",
                        "confidence_level": confidence,
                    }
                )
            elif passed is True:
                status = "screen_pass"
            else:
                status = "screen_info"
            signoff_blockers.append(
                f"{name}: confidence_level={confidence} (not eligible for final signoff)"
            )

        rows.append(
            {
                "study": name,
                "model_basis": basis,
                "confidence_level": confidence,
                "status": status,
                "passed": passed,
                "key_metric": metric,
            }
        )

    if blocking_issues:
        overall_status = "blocked"
    elif screen_only_checks or not verified_checks or warnings:
        overall_status = "screening_only"
    else:
        overall_status = "signoff_ready"

    timestamp = (
        generated_at_utc
        if generated_at_utc is not None
        else datetime.now(UTC).isoformat(timespec="seconds")
    )

    dossier: dict[str, Any] = {
        "schema_version": "1.0",
        "board_name": str(board_name),
        "generated_at_utc": timestamp,
        "overall_status": overall_status,
        "signoff_eligible": overall_status == "signoff_ready",
        "summary": {
            "total_studies": len(rows),
            "verified_count": len(verified_checks),
            "screen_only_count": len(screen_only_checks),
            "blocking_count": len(blocking_issues),
            "warning_count": len(warnings),
        },
        "verified_checks": verified_checks,
        "screen_only_checks": screen_only_checks,
        "blocking_issues": blocking_issues,
        "warnings": warnings,
        "signoff_blockers": signoff_blockers,
        "studies": rows,
        "policy_note": (
            "Checks marked screen_only or unverified are excluded from final signoff approval "
            "until backed by verified models and confirmed material/boundary inputs."
        ),
    }

    if include_seal:
        payload = build_payload(surface=surface, carrier="struct_seal")
        dossier = seal_structured_dict(dossier, payload, key=seal_key)

    return dossier


def render_signoff_markdown(dossier: Mapping[str, Any]) -> str:
    """Render a multi-physics signoff dossier as a concise Markdown report."""
    board = str(dossier.get("board_name", "board"))
    status = str(dossier.get("overall_status", "screening_only"))
    eligible = "YES" if dossier.get("signoff_eligible") else "NO"
    summary = dossier.get("summary") or {}
    lines: list[str] = [
        f"# Multi-Physics Signoff Dossier — {board}",
        "",
        f"- **Overall Status**: `{status}` (Signoff Eligible: **{eligible}**)",
        f"- **Generated (UTC)**: `{dossier.get('generated_at_utc', '')}`",
        (
            f"- **Counts**: {summary.get('total_studies', 0)} studies | "
            f"{summary.get('verified_count', 0)} verified | "
            f"{summary.get('screen_only_count', 0)} screen_only/unverified | "
            f"{summary.get('blocking_count', 0)} blocking | "
            f"{summary.get('warning_count', 0)} warnings"
        ),
        "",
        "## Study Matrix",
        "",
        "| Study | Model Basis | Confidence | Status | Key Metric |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in dossier.get("studies") or ():
        lines.append(
            f"| `{row.get('study', '')}` | `{row.get('model_basis', '')}` | "
            f"`{row.get('confidence_level', '')}` | `{row.get('status', '')}` | "
            f"`{row.get('key_metric', '')}` |"
        )

    blocking = list(dossier.get("blocking_issues") or ())
    if blocking:
        lines.extend(["", "## Blocking Issues", ""])
        for item in blocking:
            lines.append(
                f"- **{item.get('study', '')}** (`{item.get('confidence_level', '')}`): "
                f"{item.get('reason', '')}"
            )

    warnings = list(dossier.get("warnings") or ())
    if warnings:
        lines.extend(["", "## Warnings", ""])
        for item in warnings:
            lines.append(
                f"- **{item.get('study', '')}** (`{item.get('confidence_level', '')}`): "
                f"{item.get('reason', '')}"
            )

    blockers = list(dossier.get("signoff_blockers") or ())
    if blockers:
        lines.extend(["", "## Signoff Gate Blockers", ""])
        for msg in blockers:
            lines.append(f"- {msg}")

    lines.extend(["", f"> {dossier.get('policy_note', '')}"])
    seal = dossier.get("integrity_seal")
    if isinstance(seal, str) and seal:
        lines.extend(["", f"Integrity seal: `{seal}`"])
    return "\n".join(lines) + "\n"


__all__ = [
    "build_multiphysics_signoff_dossier",
    "render_signoff_markdown",
]
