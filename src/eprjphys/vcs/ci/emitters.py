"""CI report emitters: canonical JSON, SARIF 2.1.0, JUnit XML and the sticky PR comment."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from typing import Any

from eprjphys.core.envelope import canonical_json
from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.watermark import (
    WatermarkPayload,
    build_payload,
    maybe_embed_xml_watermark,
    maybe_seal_structured_dict,
    maybe_weave_text_watermark,
)
from eprjphys.report.provenance_copy import NON_CERTIFICATION_DISCLAIMER_EN
from eprjphys.report.rule_catalog import get_rule
from eprjphys.vcs.ci.catalog import _RULE_DESCRIPTIONS, PR_COMMENT_MARKER, SARIF_SCHEMA_URL
from eprjphys.version import __version__


def _build_ci_watermark_payload(*, carrier: str) -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface="ci",
        carrier=carrier,
        install_fp=install_fp,
        build_stamp=__version__,
    )


def emit_ci_json(result: Mapping[str, Any]) -> str:
    """Emit deterministic canonical JSON for a CI pipeline result (EPWM v1 sealed on opt-in)."""
    sealed = maybe_seal_structured_dict(
        result,
        surface="ci",
        carrier="struct_seal",
        build_stamp=__version__,
    )
    return canonical_json(sealed)


def _sarif_level(severity: str) -> str:
    norm = severity.strip().lower()
    if norm in ("error", "critical", "fail"):
        return "error"
    if norm in ("warning", "warn", "high"):
        return "warning"
    return "note"


def emit_sarif_210(result: Mapping[str, Any]) -> str:
    """Emit a valid SARIF 2.1.0 JSON report with rules and board-coordinate properties."""
    findings = list(result.get("findings") or [])
    board_uri = str(result.get("board") or "board.epro2")

    rules_by_id: dict[str, dict[str, Any]] = {}
    sarif_results: list[dict[str, Any]] = []

    for finding in findings:
        rule_id = str(finding.get("rule_id") or "EPRJPHYS_RULE")
        level = _sarif_level(str(finding.get("severity") or "warning"))
        if rule_id not in rules_by_id:
            layout_rule = get_rule(rule_id) if rule_id.startswith("LAY_") else None
            rules_by_id[rule_id] = {
                "id": rule_id,
                "name": rule_id,
                "shortDescription": {
                    "text": layout_rule.name
                    if layout_rule
                    else _RULE_DESCRIPTIONS.get(
                        rule_id, f"EprjPhys hardware pre-check rule {rule_id}."
                    )
                },
                "defaultConfiguration": {"level": level},
            }

        logical_locations: list[dict[str, str]] = []
        if finding.get("net"):
            logical_locations.append({"name": f"net:{finding['net']}", "kind": "net"})
        if finding.get("refdes"):
            logical_locations.append(
                {"name": f"component:{finding['refdes']}", "kind": "component"}
            )
        if finding.get("layer"):
            logical_locations.append({"name": f"layer:{finding['layer']}", "kind": "layer"})

        location_obj: dict[str, Any] = {
            "physicalLocation": {
                "artifactLocation": {"uri": board_uri},
            }
        }
        if logical_locations:
            location_obj["logicalLocations"] = logical_locations

        props: dict[str, Any] = {}
        for key in ("stage", "net", "refdes", "layer", "x_mm", "y_mm", "measured", "limit"):
            if finding.get(key) is not None:
                props[key] = finding[key]

        if finding.get("category") == "layout":
            for key in ("id", "pin", "unit", "comparison", "limit_text", "fix_hint"):
                props[key] = finding[key]

        sarif_results.append(
            {
                "ruleId": rule_id,
                "level": level,
                "message": {"text": str(finding.get("message") or rule_id)},
                "locations": [location_obj],
                "properties": props,
            }
        )

    sarif_doc: dict[str, Any] = {
        "$schema": SARIF_SCHEMA_URL,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "EprjPhys",
                        "version": __version__,
                        "informationUri": "https://github.com/KrOik/eprjphys",
                        "properties": {
                            "disclaimer": NON_CERTIFICATION_DISCLAIMER_EN,
                        },
                        "rules": [rules_by_id[k] for k in sorted(rules_by_id)],
                    }
                },
                "results": sarif_results,
                "invocations": [
                    {
                        "executionSuccessful": result.get("status") != "error",
                        "exitCode": int(result.get("exit_code", 0)),
                    }
                ],
                "properties": {
                    "target": result.get("target"),
                    "status": result.get("status"),
                    "source_sha256": result.get("source_sha256"),
                    "waived_count": len(result.get("waived_findings") or []),
                    "disclaimer": NON_CERTIFICATION_DISCLAIMER_EN,
                },
            }
        ],
    }
    sealed_sarif = maybe_seal_structured_dict(
        sarif_doc,
        surface="ci",
        carrier="struct_seal",
        build_stamp=__version__,
    )
    return json.dumps(sealed_sarif, indent=2, ensure_ascii=False, allow_nan=False)


def emit_junit_xml(result: Mapping[str, Any]) -> str:
    """Emit a valid JUnit XML report with `<testcase>` per stage/check."""
    target = str(result.get("target") or "default")
    stages = list(result.get("stages") or [])
    findings = list(result.get("findings") or [])
    total_sec = float(result.get("duration_ms") or 0.0) / 1000.0

    findings_by_stage: dict[str, list[dict[str, Any]]] = {}
    stage_id_set = {str(st.get("id") or st.get("name") or "") for st in stages}
    extra_findings: list[dict[str, Any]] = []

    for f in findings:
        st_key = str(f.get("stage") or "")
        if st_key in stage_id_set:
            findings_by_stage.setdefault(st_key, []).append(f)
        else:
            extra_findings.append(f)

    suite_tests = 0
    suite_failures = 0
    suite_errors = 0
    suite_skipped = 0

    testsuites = ET.Element("testsuites", name="eprjphys-ci")
    testsuite = ET.SubElement(testsuites, "testsuite", name=f"eprjphys.{target}")
    properties_el = ET.SubElement(testsuite, "properties")
    ET.SubElement(
        properties_el,
        "property",
        name="disclaimer",
        value=NON_CERTIFICATION_DISCLAIMER_EN,
    )

    for stage in stages:
        st_id = str(stage.get("id") or stage.get("name") or "stage")
        st_status = str(stage.get("status") or "pass")
        st_time = float(stage.get("duration_ms") or 0.0) / 1000.0
        suite_tests += 1

        tc = ET.SubElement(
            testsuite,
            "testcase",
            classname=f"eprjphys.{target}",
            name=st_id,
            time=f"{st_time:.4f}",
        )
        if st_status == "skipped":
            suite_skipped += 1
            ET.SubElement(
                tc,
                "skipped",
                message=str(stage.get("note") or "Stage skipped."),
            )
        elif st_status == "fail":
            suite_failures += 1
            st_errs = [f for f in findings_by_stage.get(st_id, []) if f.get("severity") == "error"]
            summary_msg = (
                st_errs[0]["message"]
                if st_errs
                else f"Stage {st_id} failed with status '{st_status}'."
            )
            detail_lines = [f"[{f.get('rule_id')}] {f.get('message')}" for f in st_errs]
            fail_el = ET.SubElement(
                tc,
                "failure",
                message=str(summary_msg),
                type=str(st_errs[0].get("rule_id") if st_errs else "GateFailure"),
            )
            fail_el.text = "\n".join(detail_lines)

    for idx, f in enumerate(extra_findings, start=1):
        suite_tests += 1
        rule_id = str(f.get("rule_id") or f"check_{idx}")
        tc = ET.SubElement(
            testsuite,
            "testcase",
            classname=f"eprjphys.{target}",
            name=f"{f.get('stage') or 'global'}:{rule_id}",
            time="0.0000",
        )
        if f.get("severity") == "error":
            if rule_id == "CI_CONFIG_ERROR":
                suite_errors += 1
                err_el = ET.SubElement(tc, "error", message=str(f.get("message")), type=rule_id)
                err_el.text = str(f.get("message"))
            else:
                suite_failures += 1
                fail_el = ET.SubElement(tc, "failure", message=str(f.get("message")), type=rule_id)
                fail_el.text = str(f.get("message"))

    for elem in (testsuites, testsuite):
        elem.set("tests", str(suite_tests))
        elem.set("failures", str(suite_failures))
        elem.set("errors", str(suite_errors))
        elem.set("skipped", str(suite_skipped))
        elem.set("time", f"{total_sec:.4f}")

    ET.indent(testsuites, space="  ")
    raw_xml = '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(
        testsuites, encoding="unicode"
    )
    return maybe_embed_xml_watermark(
        raw_xml,
        surface="ci",
        build_stamp=__version__,
    )


def _status_badge(status: str) -> str:
    mapping = {
        "pass": "PASS",
        "warn": "WARN",
        "fail": "FAIL",
        "error": "ERROR",
        "skipped": "SKIPPED",
    }
    return mapping.get(status.lower(), status.upper())


def emit_pr_comment_markdown(result: Mapping[str, Any]) -> str:
    """Emit an idempotent sticky GitHub-Flavored Markdown PR signoff comment."""
    status = str(result.get("status") or "unknown")
    target = str(result.get("target") or "")
    project = str(result.get("project") or "")
    board = str(result.get("board") or "")
    sha = str(result.get("source_sha256") or "")
    sha_short = sha[:12] if sha else "n/a"
    verified = bool(result.get("source_integrity_verified"))
    duration_ms = float(result.get("duration_ms") or 0.0)

    lines: list[str] = [
        PR_COMMENT_MARKER,
        f"## EprjPhys Hardware CI Pre-check — **{_status_badge(status)}**",
        "",
        (f"- **Project:** `{project}` | **Board:** `{board}` | **Target:** `{target}`"),
        (
            f"- **Source SHA-256:** `{sha_short}` | "
            f"**Read-Only Verified:** `{'yes' if verified else 'NO'}` | "
            f"**Duration:** `{duration_ms:.1f} ms` | "
            f"**Exit Code:** `{result.get('exit_code', 0)}`"
        ),
        "",
    ]

    # Stage table
    stages = list(result.get("stages") or [])
    if stages:
        lines.extend(
            [
                "### Pipeline Stages",
                "",
                "| Stage | Status | Findings | Duration (ms) | Notes |",
                "| :--- | :---: | :---: | :---: | :--- |",
            ]
        )
        for st in stages:
            lines.append(
                f"| `{st.get('id')}` | **{_status_badge(str(st.get('status') or ''))}** | "
                f"{st.get('finding_count', 0)} | {float(st.get('duration_ms') or 0.0):.1f} | "
                f"{st.get('note') or '—'} |"
            )
        lines.append("")

    # Semantic ECN Risk summary
    sem = result.get("semantic_diff_summary")
    if isinstance(sem, Mapping):
        s_inner = sem.get("summary") if isinstance(sem.get("summary"), Mapping) else sem
        rc = s_inner.get("risk_counts") if isinstance(s_inner, Mapping) else {}
        if isinstance(rc, Mapping):
            lines.extend(
                [
                    "### Semantic ECN Risk Summary",
                    "",
                    "| Critical | High | Medium | Low | Total Changes |",
                    "| :---: | :---: | :---: | :---: | :---: |",
                    (
                        f"| {rc.get('critical', 0)} | {rc.get('high', 0)} | "
                        f"{rc.get('medium', 0)} | {rc.get('low', 0)} | "
                        f"{s_inner.get('total_changes', 0)} |"
                    ),
                    "",
                ]
            )

    # Physics QoR summary
    metrics = result.get("metrics") or {}
    phys_diff = result.get("physics_diff")
    qor_rows: list[tuple[str, str]] = []
    if metrics.get("worst_ir_drop_mv") is not None:
        qor_rows.append(("Worst IR-Drop", f"{metrics['worst_ir_drop_mv']} mV"))
    if metrics.get("worst_temp_rise_c") is not None:
        qor_rows.append(("Worst Temp Rise", f"{metrics['worst_temp_rise_c']} K"))
    if metrics.get("impedance_violations") is not None:
        qor_rows.append(("Impedance Violations", str(metrics["impedance_violations"])))
    if metrics.get("return_path_delta") is not None:
        qor_rows.append(("Return-Path Split Delta", f"{metrics['return_path_delta']:+d}"))
    if isinstance(phys_diff, Mapping) and phys_diff.get("verdict"):
        qor_rows.append(("Physics Regression Verdict", str(phys_diff["verdict"]).upper()))

    if qor_rows:
        lines.extend(
            [
                "### Physics QoR Metrics",
                "",
                "| Metric | Value |",
                "| :--- | :---: |",
            ]
        )
        for label, val in qor_rows:
            lines.append(f"| {label} | `{val}` |")
        lines.append("")

    # Top findings with (x, y) coords
    findings = list(result.get("findings") or [])
    waived = list(result.get("waived_findings") or [])
    if findings:
        lines.extend(
            [
                f"### Top Findings ({len(findings)} active, {len(waived)} waived)",
                "",
                "| Severity | Rule | Target | Coords (mm) | Message |",
                "| :---: | :--- | :--- | :---: | :--- |",
            ]
        )
        for f in findings[:20]:
            parts = [
                p
                for p in (
                    f"net:`{f['net']}`" if f.get("net") else None,
                    f"ref:`{f['refdes']}`" if f.get("refdes") else None,
                    f"layer:`{f['layer']}`" if f.get("layer") else None,
                )
                if p
            ]
            target_str = ", ".join(parts) if parts else "—"
            coords_str = (
                f"({float(f['x_mm']):.2f}, {float(f['y_mm']):.2f})"
                if (f.get("x_mm") is not None and f.get("y_mm") is not None)
                else "—"
            )
            msg = str(f.get("message") or "").replace("|", "\\|")
            lines.append(
                f"| **{str(f.get('severity') or '').upper()}** | `{f.get('rule_id')}` | "
                f"{target_str} | `{coords_str}` | {msg} |"
            )
        if len(findings) > 20:
            lines.append(f"\n_…and {len(findings) - 20} additional findings._")
        lines.append("")
    elif waived:
        lines.extend(
            [f"_No active findings ({len(waived)} finding(s) covered by active waivers)._", ""]
        )

    # Artifact links
    artifacts = result.get("artifacts") or {}
    if isinstance(artifacts, Mapping) and artifacts:
        lines.extend(["### Generated Artifacts", ""])
        for label, rel_name in sorted(artifacts.items()):
            lines.append(f"- `{label}`: `{rel_name}`")
        lines.append("")

    lines.append(f"> {NON_CERTIFICATION_DISCLAIMER_EN}")
    lines.append("")

    rendered = "\n".join(lines).rstrip() + "\n"
    return maybe_weave_text_watermark(
        rendered,
        surface="ci",
        build_stamp=__version__,
    )
