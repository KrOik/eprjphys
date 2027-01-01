"""Tests for standardized provenance copy, non-certification disclaimers, and terminology lint."""

from __future__ import annotations

import json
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
from script_loader import load_script_module

REPO_ROOT = Path(__file__).resolve().parents[1]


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


def test_extension_ui_and_top_level_guide_navigation_use_precheck_copy() -> None:
    shell_html = (
        REPO_ROOT / "jlc-extension" / "iframe" / "src" / "html" / "shell_body.html"
    ).read_text(encoding="utf-8")
    assert 'data-ws="signoff"' in shell_html
    assert 'title="投板预检（Alt+3）"' in shell_html
    assert 'aria-label="投板预检"' in shell_html
    assert '<span class="eds-rail-label">预检</span>' in shell_html
    assert '<span class="eds-rail-label">签核</span>' not in shell_html

    ws_signoff = (
        REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "ws_signoff.js"
    ).read_text(encoding="utf-8")
    for expected in (
        "EDS_PROVENANCE_COPY",
        "待运行预检",
        "预检中",
        "运行预检",
        "同步并重新预检",
        "重新运行预检",
        "导出预检报告",
    ):
        assert expected in ws_signoff
    for forbidden in ("待运行签核", "运行签核", "同步并重新签核", "重新运行签核", "导出签核报告"):
        assert forbidden not in ws_signoff

    # Human peer-review approval copy in ws_review.js remains preserved
    ws_review = (
        REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "ws_review.js"
    ).read_text(encoding="utf-8")
    for preserved in ("版本签核", "签核人姓名", "签核意见"):
        assert preserved in ws_review

    ext_readme = (REPO_ROOT / "jlc-extension" / "README.md").read_text(encoding="utf-8")
    assert "在 **预检** 里汇总 S0–S5 各阶段检查结果" in ext_readme
    assert "在 **签核** 里汇总" not in ext_readme

    guide_cfg = (REPO_ROOT / "docs" / "guide" / ".vitepress" / "config.mts").read_text(
        encoding="utf-8"
    )
    assert "text: '审查与预检'" in guide_cfg
    assert "text: '硬件预检'" in guide_cfg
    assert "link: '/signoff/pipeline-and-stages'" in guide_cfg
    assert "审查与签核" not in guide_cfg
    assert "硬件签核" not in guide_cfg

    guide_index = (REPO_ROOT / "docs" / "guide" / "index.md").read_text(encoding="utf-8")
    assert "审查、预检、版本与趋势" in guide_index
    assert "多阶段硬件预检" in guide_index
    assert "硬件签核" not in guide_index

    guide_readme = (REPO_ROOT / "docs" / "guide" / "README.md").read_text(encoding="utf-8")
    assert '<span id="十二、硬件签核"></span>' in guide_readme
    assert "### 三十、硬件预检" in guide_readme
    assert "[30.1 预检流水线](/signoff/pipeline-and-stages)" in guide_readme
    assert "[30.4 导出预检报告](/signoff/reports-and-ci-templates)" in guide_readme


def test_extended_lint_rejects_unqualified_terms_and_allows_escaped_disclaimers(
    tmp_path: Path,
) -> None:
    _minimal_clean_repo(tmp_path)

    with load_script_module(
        REPO_ROOT / "scripts" / "check_ui_spec.py", module_name="check_ui_spec_prov"
    ) as lint:
        # Clean fixture exits 0
        assert lint.main(["--root", str(tmp_path)]) == 0

        # Unqualified 实测, 投板签核, 运行签核, and 硬件签核 in UI JS, Python, Markdown,
        # and VitePress config must fail with exit code 1.
        _write(
            tmp_path,
            "jlc-extension/iframe/src/js/bad_copy.js",
            "const label = '实测线宽 0.2 mm';\n"
            "const action = '运行签核';\n"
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
        _write(
            tmp_path,
            "docs/guide/.vitepress/config.mts",
            "export default { nav: [{ text: '审查与签核', "
            "items: [{ text: '硬件签核', link: '/signoff/pipeline-and-stages' }] }] }\n",
        )
        _write(
            tmp_path,
            "docs/guide/index.md",
            "features:\n  - title: 多阶段硬件签核\n",
        )
        _write(
            tmp_path,
            "docs/guide/README.md",
            "<span id=\"十二、硬件签核\"></span> <!-- eds-allow: copy -->\n"
            "### 三十、硬件预检\n"
            "[30.4 导出签核报告](/signoff/reports-and-ci-templates)\n",
        )

        report = lint.check_ui_spec(tmp_path)
    assert not report["ok"]
    violations = report["violations"]
    assert len(violations) == 8
    assert all(v["rule"] == "FORBIDDEN_COPY" for v in violations)
    violating_paths = {v["path"] for v in violations}
    assert {
        "jlc-extension/iframe/src/js/bad_copy.js",
        "src/eprjphys/report/bad_report.py",
        "README.md",
        "docs/guide/.vitepress/config.mts",
        "docs/guide/index.md",
        "docs/guide/README.md",
    } <= violating_paths
    assert lint.main(["--root", str(tmp_path)]) == 1


def test_expanded_copy_lint_covers_guides_skills_templates_and_ansys_badge(
    tmp_path: Path,
) -> None:
    _minimal_clean_repo(tmp_path)

    _write(
        tmp_path,
        "jlc-extension/iframe/src/js/physics_thermal.js",
        "const STATUS_LABELS = { ansys_independent_verified: 'Ansys独立已验' };\n",
    )
    _write(
        tmp_path,
        "src/eprjphys/naming.py",
        'SUMMARY = "Run configured hardware signoff checks."\n',
    )
    _write(
        tmp_path,
        "src/eprjphys/vcs/manifest.py",
        'STEP = "      - name: Run EprjPhys Hardware Signoff\\n"\n',
    )
    _write(
        tmp_path,
        "docs/ci-templates/gitea-eprjphys-ci.yml",
        "steps:\n  - name: Run EprjPhys Hardware Signoff\n",
    )
    _write(
        tmp_path,
        "docs/guide/power-integrity/tab-impedance-step.md",
        "目标阻抗掩模与实测 `|Z|` 之间的最小对数裕量。\n"
        "示波器探头实测电源轨负载阶跃波形。 <!-- eds-allow: copy -->\n",
    )
    _write(
        tmp_path,
        "skills/eprjphys/SKILL.md",
        "description: 涵盖布局布线与硬件签核。\n",
    )

    with load_script_module(
        REPO_ROOT / "scripts" / "check_ui_spec.py", module_name="check_ui_spec_expanded"
    ) as lint:
        report = lint.check_ui_spec(tmp_path)
        assert not report["ok"]
        violations = report["violations"]
        assert all(v["rule"] == "FORBIDDEN_COPY" for v in violations)
        violating_paths = {v["path"] for v in violations}
        assert {
            "jlc-extension/iframe/src/js/physics_thermal.js",
            "src/eprjphys/naming.py",
            "src/eprjphys/vcs/manifest.py",
            "docs/ci-templates/gitea-eprjphys-ci.yml",
            "docs/guide/power-integrity/tab-impedance-step.md",
            "skills/eprjphys/SKILL.md",
        } <= violating_paths
        # Only line 1 (unescaped 实测) in tab-impedance-step.md should fail; line 2 is escaped.
        guide_lines = [
            v["line"]
            for v in violations
            if v["path"] == "docs/guide/power-integrity/tab-impedance-step.md"
        ]
        assert guide_lines == [1]
        assert lint.main(["--root", str(tmp_path)]) == 1


def test_repo_passes_check_ui_spec_copy_guards() -> None:
    with load_script_module(
        REPO_ROOT / "scripts" / "check_ui_spec.py", module_name="check_ui_spec_repo_guards"
    ) as lint:
        guarded_docs = (
            "docs/guide/.vitepress/config.mts",
            "docs/guide/index.md",
            "docs/guide/README.md",
            "docs/guide/signoff/pipeline-and-stages.md",
            "docs/guide/power-integrity/tab-impedance-step.md",
            "docs/ci-templates/gitea-eprjphys-ci.yml",
            "skills/eprjphys/SKILL.md",
            "skills/eprjphys/tool-contract.md",
            "skills/eprjphys/workflows/workbench.md",
            "skills/eprjphys/workflows/post-edit-review.md",
            "src/eprjphys/naming.py",
            "src/eprjphys/vcs/manifest.py",
            "jlc-extension/README.md",
        )
        for rel in guarded_docs:
            path = REPO_ROOT / rel
            violations = lint.lint_repo_copy(
                rel, path.read_text(encoding="utf-8"), path.suffix.lower()
            )
            assert violations == [], f"Unexpected copy lint violations in {rel}: {violations}"

        expected_tokens = lint._load_tokens_css(REPO_ROOT)
        for rel, kind in (
            ("jlc-extension/iframe/src/html/shell_body.html", "html"),
            ("jlc-extension/iframe/src/js/ws_signoff.js", "js"),
            ("jlc-extension/iframe/src/js/physics_thermal.js", "js"),
        ):
            path = REPO_ROOT / rel
            violations = lint.lint_ui_text(
                rel, path.read_text(encoding="utf-8"), kind, expected_tokens
            )
            assert violations == [], f"Unexpected UI spec lint violations in {rel}: {violations}"

    thermal_js = (
        REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "physics_thermal.js"
    ).read_text(encoding="utf-8")
    assert "ansys_independent_verified" not in thermal_js
    assert "Ansys独立已验" not in thermal_js
    iframe_index = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"
    if iframe_index.is_file():
        index_text = iframe_index.read_text(encoding="utf-8")
        assert "ansys_independent_verified" not in index_text
        assert "Ansys独立已验" not in index_text


def test_guide_legacy_ui_copy_lint_flags_banned_terms_and_stale_drawer_paths(
    tmp_path: Path,
) -> None:
    _minimal_clean_repo(tmp_path)

    _write(
        tmp_path,
        "docs/guide/getting-started/stale-sample.md",
        "\n".join(
            [
                "切换到标准版可隐藏高级工具。",
                "切换到高级版可查看全部字段。",
                "在设置中修改工作台布局。",
                "点击全板体检开始分析。",
                "在设置 → 检测服务中测试连通性。",
                "在设置 → 求解器引擎端口中修改端口。",
                "打开工作台设置抽屉 → 保存并连接。",
                '<span id="第一步-选择标准版或高级版工作台布局"></span> <!-- eds-allow: copy -->',
            ]
        )
        + "\n",
    )

    with load_script_module(
        REPO_ROOT / "scripts" / "check_ui_spec.py", module_name="check_ui_spec_guide_legacy"
    ) as lint:
        report = lint.check_ui_spec(tmp_path)
        assert not report["ok"]
        violations = report["violations"]
        assert all(v["rule"] == "FORBIDDEN_COPY" for v in violations)
        sample_lines = sorted(
            {
                v["line"]
                for v in violations
                if v["path"] == "docs/guide/getting-started/stale-sample.md"
            }
        )
        # Lines 1..7 contain unescaped banned terms or stale drawer paths; line 8 is escaped.
        assert sample_lines == [1, 2, 3, 4, 5, 6, 7]
        assert lint.main(["--root", str(tmp_path)]) == 1


def test_repo_guides_pass_legacy_ui_copy_lint() -> None:
    with load_script_module(
        REPO_ROOT / "scripts" / "check_ui_spec.py", module_name="check_ui_spec_repo_guides"
    ) as lint:
        guide_targets = [
            p
            for p in lint.collect_repo_copy_targets(REPO_ROOT)
            if p.suffix.lower() == ".md"
            and p.relative_to(REPO_ROOT).as_posix().startswith("docs/guide/")
        ]
        assert guide_targets, "Expected docs/guide markdown targets"

        legacy_violations: list[tuple[str, int, str]] = []
        for path in guide_targets:
            rel = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
            for lineno, line in enumerate(text.split("\n"), start=1):
                if lint.ALLOW_COPY_MARKER in line:
                    continue
                for phrase in lint._guide_legacy_ui_hits(line):
                    legacy_violations.append((rel, lineno, phrase))
        assert legacy_violations == [], f"Legacy UI copy found in docs/guide: {legacy_violations}"

        key_rewritten_pages = (
            "docs/guide/getting-started/quickstart.md",
            "docs/guide/getting-started/shortcuts.md",
            "docs/guide/interface/layout-and-inspector.md",
            "docs/guide/interface/panel-preferences.md",
            "docs/guide/interface/engine-modal.md",
            "docs/guide/interface/connect-and-sync.md",
            "docs/guide/rules/telemetry-and-watermark.md",
            "docs/guide/automation/troubleshooting-faq.md",
            "docs/guide/physics/whatif-preview.md",
        )
        for rel in key_rewritten_pages:
            path = REPO_ROOT / rel
            violations = lint.lint_repo_copy(
                rel, path.read_text(encoding="utf-8"), path.suffix.lower()
            )
            assert violations == [], f"Unexpected copy lint violations in {rel}: {violations}"

