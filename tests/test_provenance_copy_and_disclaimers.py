"""Tests for standardized provenance copy, non-certification disclaimers, and terminology lint."""

from __future__ import annotations

import importlib.util
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from eprjphys.core.topology import BoardTopology
from eprjphys.mcp.toolsets import DEFAULT_MCP_INSTRUCTIONS, McpAppBuilder
from eprjphys.report.board_diff import BoardDiffReport, render_board_diff_markdown
from eprjphys.report.design_tokens import EDS_TOKENS_CSS
from eprjphys.report.integrity import render_html
from eprjphys.report.provenance_copy import (
    NON_CERTIFICATION_DISCLAIMER_EN,
    NON_CERTIFICATION_DISCLAIMER_ZH,
    PROVENANCE_LABELS,
    as_dict,
)
from eprjphys.report.topology_report import render_topology_markdown
from eprjphys.vcs.ci.emitters import emit_junit_xml, emit_pr_comment_markdown, emit_sarif_210

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_lint_module():
    path = REPO_ROOT / "scripts" / "check_ui_spec.py"
    spec = importlib.util.spec_from_file_location("check_ui_spec_prov", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write(root: Path, rel: str, content: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def _minimal_clean_repo(root: Path) -> None:
    _write(
        root,
        "jlc-extension/iframe/src/css/shell.css",
        '[data-theme="dark"] { color-scheme: dark; }\n'
        "select option { background: var(--bg-dialog); color: var(--text-primary); }\n"
        "select optgroup { background: var(--bg-dialog); color: var(--text-muted); }\n",
    )
    _write(
        root,
        "jlc-extension/iframe/index.html",
        "<!DOCTYPE html><html><head><style>\n"
        + EDS_TOKENS_CSS
        + "body { font-size: 12px; }\n</style></head><body><p>投板预检</p></body></html>\n",
    )
    _write(
        root,
        "src/eprjphys/vcs/visual_diff.py",
        "from eprjphys.report.design_tokens import EDS_TOKENS_CSS\n"
        "CSS = EDS_TOKENS_CSS + '.t { font-size: 12px; }'\n",
    )


def test_shared_provenance_copy_registry_contract() -> None:
    assert "不代替实测或投板签核" in NON_CERTIFICATION_DISCLAIMER_ZH
    assert "pre-check estimates" in NON_CERTIFICATION_DISCLAIMER_EN
    payload = as_dict()
    assert payload["disclaimer_zh"] == NON_CERTIFICATION_DISCLAIMER_ZH
    assert payload["disclaimer_en"] == NON_CERTIFICATION_DISCLAIMER_EN
    assert payload["labels"] == PROVENANCE_LABELS


def test_ci_emitters_include_precheck_header_and_shared_disclaimer() -> None:
    result = {
        "status": "pass",
        "target": "pr-fast",
        "project": "demo",
        "board": "demo.epro2",
        "source_sha256": "abcdef1234567890",
        "source_integrity_verified": True,
        "duration_ms": 42.0,
        "exit_code": 0,
        "stages": [{"id": "S1:drc", "status": "pass", "finding_count": 0, "duration_ms": 12.0}],
        "findings": [],
        "waived_findings": [],
    }

    pr_md = emit_pr_comment_markdown(result)
    assert "EprjPhys Hardware CI Pre-check" in pr_md
    assert "EprjPhys Hardware CI Signoff" not in pr_md
    assert NON_CERTIFICATION_DISCLAIMER_EN in pr_md

    sarif = json.loads(emit_sarif_210(result))
    run0 = sarif["runs"][0]
    assert run0["tool"]["driver"]["properties"]["disclaimer"] == NON_CERTIFICATION_DISCLAIMER_EN
    assert run0["properties"]["disclaimer"] == NON_CERTIFICATION_DISCLAIMER_EN

    junit_xml = emit_junit_xml(result)
    root = ET.fromstring(junit_xml)
    props = root.findall("./testsuite/properties/property")
    assert any(
        p.attrib.get("name") == "disclaimer"
        and p.attrib.get("value") == NON_CERTIFICATION_DISCLAIMER_EN
        for p in props
    )


def test_standalone_reports_and_mcp_builder_include_shared_disclaimer() -> None:
    # 1. integrity.py render_html
    html = render_html({"action": "margins", "rails": []})
    assert NON_CERTIFICATION_DISCLAIMER_ZH in html

    # 2. topology_report.py render_topology_markdown
    topo = BoardTopology(
        project_name="demo",
        source_kind="pcb",
        summary={},
        nodes=[],
        edges=[],
        power_tree=[],
        clock_tree=[],
        data_paths=[],
        net_directory={},
        parse_warnings=[],
    )
    topo_md = render_topology_markdown(topo, watermark=False)
    assert NON_CERTIFICATION_DISCLAIMER_ZH in topo_md

    # 3. board_diff.py render_board_diff_markdown
    diff = BoardDiffReport(
        before_board="rev1.epro2",
        after_board="rev2.epro2",
        verdict="unchanged",
        regressed=False,
        regression_reasons=[],
        improvement_highlights=[],
        rail_diffs=[],
        summary_deltas=[],
        matched_rails=0,
        added_rails=0,
        removed_rails=0,
        improved_rails=0,
        regressed_rails=0,
        unchanged_rails=0,
    )
    diff_md = render_board_diff_markdown(diff)
    assert NON_CERTIFICATION_DISCLAIMER_EN in diff_md

    # 4. McpAppBuilder description and instructions
    builder = McpAppBuilder()
    assert "layout pre-check MCP server" in builder.description
    assert "layout signoff" not in builder.description
    assert NON_CERTIFICATION_DISCLAIMER_EN in builder.description
    assert NON_CERTIFICATION_DISCLAIMER_EN in builder.instructions
    assert NON_CERTIFICATION_DISCLAIMER_EN in DEFAULT_MCP_INSTRUCTIONS


def test_static_surfaces_include_standardized_disclaimer() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert NON_CERTIFICATION_DISCLAIMER_ZH in readme

    scene_html = (REPO_ROOT / "scene" / "index.html").read_text(encoding="utf-8")
    assert NON_CERTIFICATION_DISCLAIMER_ZH in scene_html
    assert "硬件签核" not in scene_html

    ext_json = json.loads((REPO_ROOT / "jlc-extension" / "extension.json").read_text("utf-8"))
    assert "投板预检" in ext_json["description"]
    assert NON_CERTIFICATION_DISCLAIMER_ZH in ext_json["description"]


def test_extended_lint_rejects_unqualified_terms_and_allows_escaped_disclaimers(
    tmp_path: Path,
) -> None:
    lint = _load_lint_module()
    _minimal_clean_repo(tmp_path)

    # Clean fixture exits 0
    assert lint.main(["--root", str(tmp_path)]) == 0

    # Unqualified 实测 and 投板签核 in UI JS, Python, and Markdown fail with exit code 1
    _write(
        tmp_path,
        "jlc-extension/iframe/src/js/bad_copy.js",
        "const label = '实测线宽 0.2 mm';\n"
        "const ok = '不代替实测或投板签核。'; // eds-allow: copy\n",
    )
    _write(
        tmp_path,
        "src/eprjphys/report/bad_report.py",
        "TITLE = '投板签核报告'\n"
        "SAFE = '注：分析结果为确定性模型预检估算，不代替实测或投板签核。'\n",
    )
    _write(
        tmp_path,
        "README.md",
        "# Demo\n\n完成硬件签核。\n\n> 注：分析结果为确定性模型预检估算，不代替实测或投板签核。\n",
    )

    report = lint.check_ui_spec(tmp_path)
    assert not report["ok"]
    violations = report["violations"]
    assert len(violations) == 3
    assert all(v["rule"] == "FORBIDDEN_COPY" for v in violations)
    assert lint.main(["--root", str(tmp_path)]) == 1
