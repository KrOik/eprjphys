"""Tests for declarative hardware manifest, Constraint-as-Code, CI runner, and DevOps emitters."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
import yaml

from eprjphys.adapters.jlc_eprj3 import LcedaCliStatus
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.vcs import ci_runner
from eprjphys.vcs.ci_runner import (
    CI_REPORT_SCHEMA_VERSION,
    PR_COMMENT_MARKER,
    emit_ci_json,
    emit_junit_xml,
    emit_pr_comment_markdown,
    emit_sarif_210,
    evaluate_constraints,
    run_ci_pipeline,
)
from eprjphys.vcs.manifest import (
    MANIFEST_SCHEMA_VERSION,
    BoardSizeMaxConfig,
    ConstraintsConfig,
    GatesConfig,
    MinTraceWidthConfig,
    WaiverEntry,
    default_manifest,
    generate_ci_workflow_templates,
    generate_starter_manifest,
    load_manifest,
    validate_manifest,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MINI_2LAYER = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"
MINI_4LAYER = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_4layer.eprj3"


def _make_synthetic_board() -> BoardGeometry:
    """Build a deterministic synthetic 50x40 mm board for Constraint-as-Code tests."""
    return BoardGeometry(
        name="synth_board",
        source_eda="jlc-eprj3",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(
                name="Dielectric1",
                index=1,
                kind="dielectric",
                thickness_m=1.5e-3,
                material="FR4",
                permittivity=4.2,
            ),
            StackupLayer(name="BottomLayer", index=2, kind="copper", thickness_m=35e-6),
        ],
        outline=BoardOutline(
            exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 40.0), (0.0, 40.0), (0.0, 0.0))
        ),
        nets={
            "VDD_3V3": NetInfo(name="VDD_3V3", is_power=True),
            "GND": NetInfo(name="GND", is_ground=True),
            "SIG_CLK": NetInfo(name="SIG_CLK", is_high_speed=True),
        },
        traces=[
            # Too close to bottom edge (y=0.15, width=0.2 -> clearance 0.05 mm)
            TraceSegment(
                net="SIG_CLK",
                layer="TopLayer",
                start_mm=(10.0, 0.15),
                end_mm=(20.0, 0.15),
                width_mm=0.20,
            ),
            # Narrow VDD trace (0.25 mm < 0.50 mm by_net rule) inside keepout at (25, 20)
            TraceSegment(
                net="VDD_3V3",
                layer="TopLayer",
                start_mm=(20.0, 20.0),
                end_mm=(30.0, 20.0),
                width_mm=0.25,
            ),
        ],
        vias=[
            # Via close to left edge (x=0.4, pad=0.6 -> clearance 0.1 mm)
            Via(
                net="VDD_3V3",
                x_mm=0.4,
                y_mm=15.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
            # Via overlapping keepout at (25, 20)
            Via(
                net="GND",
                x_mm=25.0,
                y_mm=20.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
        ],
        pads=[
            # Pad near right edge (x=49.8, w=0.4 -> clearance 0.0 mm)
            Pad(
                refdes="U1",
                pin="1",
                net="VDD_3V3",
                layer="TopLayer",
                x_mm=49.8,
                y_mm=10.0,
                width_mm=0.4,
                height_mm=0.4,
            ),
            # Pad overlapping keepout at (26, 20)
            Pad(
                refdes="R1",
                pin="1",
                net="VDD_3V3",
                layer="TopLayer",
                x_mm=26.0,
                y_mm=20.0,
                width_mm=1.0,
                height_mm=1.0,
            ),
        ],
        keepouts=[
            KeepoutRegion(
                layer="TopLayer",
                exterior_mm=(
                    (23.0, 18.0),
                    (28.0, 18.0),
                    (28.0, 22.0),
                    (23.0, 22.0),
                    (23.0, 18.0),
                ),
                reason="antenna_keepout",
            )
        ],
        components=[
            Component(
                refdes="U1",
                component_id="cmp_u1",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                footprint="QFN-32",
                value="MCU",
            ),
            # Component close to top edge (y=39.85 -> 0.15 mm) and missing value
            Component(
                refdes="R1",
                component_id="cmp_r1",
                layer="TopLayer",
                x_mm=25.0,
                y_mm=39.85,
                footprint="R_0603",
                value="",
            ),
        ],
    )


# ---------------------------------------------------------------------------
# 1. Manifest & CI Template Tests
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_default_and_starter_manifest_roundtrip(tmp_path: Path) -> None:
    dm = default_manifest(board_path="boards/main.epro2", project_name="demo-pcb")
    assert dm.schema_version == MANIFEST_SCHEMA_VERSION
    assert set(dm.targets) >= {"pr-fast", "physics-full", "tapeout-signoff"}
    assert validate_manifest(dm) == []

    starter_yaml = generate_starter_manifest(
        board_path="boards/main.epro2", project_name="demo-pcb"
    )
    manifest_file = tmp_path / "eprjphys.yaml"
    manifest_file.write_text(starter_yaml, encoding="utf-8")

    loaded = load_manifest(manifest_file)
    assert loaded.project.name == "demo-pcb"
    assert loaded.project.board == "boards/main.epro2"
    assert loaded.project.backend == "auto"
    assert loaded.targets["pr-fast"].stages == ["native_drc", "netcheck"]
    assert loaded.targets["physics-full"].stages == ["semantic_diff", "physics", "constraints"]
    assert loaded.targets["tapeout-signoff"].coupled
    assert loaded.targets == dm.targets
    assert loaded.targets["tapeout-signoff"].stages[-1] == "native_drc"
    assert validate_manifest(loaded) == []


@pytest.mark.unit
def test_validate_manifest_reports_invalid_fields() -> None:
    bad = default_manifest()
    bad.schema_version = "eprjphys/manifest/v99"
    bad.project.backend = "unsupported_backend"
    bad.targets["custom"] = bad.targets["pr-fast"]
    bad.targets["pr-fast"].stages = ["integrity", "bogus_stage"]
    bad.gates.max_ir_drop_mv = -5.0
    bad.constraints.edge_clearance_mm = -0.2
    bad.constraints.min_trace_width_mm.default = 0.0
    bad.constraints.min_via_count_per_net = {"VDD": -1}
    bad.waivers.append(
        WaiverEntry(
            rule_id="",
            scope="*",
            reason="",
            approved_by="lead",
            expires_on="not-a-date",
        )
    )
    errors = validate_manifest(bad)
    assert len(errors) >= 8
    joined = "\n".join(errors)
    assert "schema_version" in joined
    assert "project.backend" in joined
    assert "bogus_stage" in joined
    assert "max_ir_drop_mv" in joined
    assert "edge_clearance_mm" in joined
    assert "expires_on" in joined


@pytest.mark.unit
def test_generate_ci_workflow_templates_valid_yaml() -> None:
    all_templates = generate_ci_workflow_templates(
        "all", manifest_path="eprjphys.yaml", target="physics-full"
    )
    assert set(all_templates) == {
        ".github/workflows/eprjphys-ci.yml",
        ".woodpecker.yml",
        ".gitea/workflows/eprjphys-ci.yml",
    }
    for rel_path, content in all_templates.items():
        parsed = yaml.safe_load(content)
        assert isinstance(parsed, dict), f"{rel_path} did not parse as YAML mapping"
        assert "eprjphys.yaml" in content
        assert "physics-full" in content

    gh_only = generate_ci_workflow_templates("github", target="pr-fast")
    assert list(gh_only) == [".github/workflows/eprjphys-ci.yml"]
    gh_content = gh_only[".github/workflows/eprjphys-ci.yml"]
    assert PR_COMMENT_MARKER in gh_content
    assert "upload-sarif" in gh_content
    gh_parsed = yaml.safe_load(gh_content)
    assert gh_parsed["permissions"] == {"contents": "read"}
    assert gh_parsed["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.ref }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }
    gh_job = gh_parsed["jobs"]["hardware-signoff"]
    assert gh_job["permissions"] == {
        "contents": "read",
        "security-events": "write",
        "pull-requests": "write",
    }
    gh_setup_python = next(
        s for s in gh_job["steps"] if s.get("uses") == "actions/setup-python@v5"
    )
    assert gh_setup_python["with"]["cache"] == "pip"
    gh_enforce = next(
        s for s in gh_job["steps"] if s.get("name") == "Enforce Hardware CI Gate Exit Code"
    )
    assert gh_enforce["env"] == {"CI_EXIT_CODE": "${{ steps.eprjphys_ci.outputs.exit_code }}"}
    assert "${{" not in gh_enforce["run"]
    assert 'exit "${CI_EXIT_CODE:-1}"' in gh_enforce["run"]

    wp_only = generate_ci_workflow_templates("woodpecker")
    assert list(wp_only) == [".woodpecker.yml"]

    gt_only = generate_ci_workflow_templates("gitea")
    assert list(gt_only) == [".gitea/workflows/eprjphys-ci.yml"]
    gt_content = gt_only[".gitea/workflows/eprjphys-ci.yml"]
    assert "actions/upload-artifact@v4" in gt_content
    assert "actions/upload-artifact@v3" not in gt_content
    gt_parsed = yaml.safe_load(gt_content)
    gt_steps = gt_parsed["jobs"]["hardware-signoff"]["steps"]
    gt_setup_python = next(
        s for s in gt_steps if s.get("uses") == "actions/setup-python@v5"
    )
    assert gt_setup_python["with"]["cache"] == "pip"

    with pytest.raises(ValueError, match="Unsupported CI provider"):
        generate_ci_workflow_templates("jenkins")


# ---------------------------------------------------------------------------
# 2. Constraint-as-Code Tests
# ---------------------------------------------------------------------------
@pytest.mark.unit
def test_evaluate_constraints_detects_all_violation_classes() -> None:
    board = _make_synthetic_board()
    cfg = ConstraintsConfig(
        board_size_max_mm=BoardSizeMaxConfig(width=45.0, height=35.0),
        edge_clearance_mm=0.5,
        min_trace_width_mm=MinTraceWidthConfig(default=0.15, by_net={"VDD_3V3": 0.5}),
        min_via_count_per_net={"VDD_3V3": 3, "GND": 1},
        forbidden_keepout_overlap=True,
        required_bom_fields=["value", "footprint"],
        disallowed_dnp_nets=["VDD_3V3"],
    )
    bom = [
        {"refdes": "U1", "value": "MCU", "footprint": "QFN-32", "dnp": True, "layer": "TopLayer"},
        {"refdes": "R1", "value": "", "footprint": "R_0603", "dnp": False, "layer": "TopLayer"},
    ]

    violations = evaluate_constraints(board, cfg, bom=bom)
    by_rule: dict[str, list[dict[str, Any]]] = {}
    for v in violations:
        by_rule.setdefault(v["rule_id"], []).append(v)

    assert "CONSTRAINT_BOARD_SIZE_WIDTH" in by_rule
    assert "CONSTRAINT_BOARD_SIZE_HEIGHT" in by_rule
    # Edge clearance hits trace, via, and non-connector pad (component centers are not copper)
    assert len(by_rule.get("CONSTRAINT_EDGE_CLEARANCE", [])) == 3
    assert len(by_rule.get("CONSTRAINT_MIN_TRACE_WIDTH", [])) == 1
    assert by_rule["CONSTRAINT_MIN_TRACE_WIDTH"][0]["net"] == "VDD_3V3"
    assert len(by_rule.get("CONSTRAINT_MIN_VIA_COUNT", [])) == 1
    assert by_rule["CONSTRAINT_MIN_VIA_COUNT"][0]["measured"] == 1
    assert by_rule["CONSTRAINT_MIN_VIA_COUNT"][0]["limit"] == 3
    # Keepout overlaps trace, via, and pad
    assert len(by_rule.get("CONSTRAINT_KEEPOUT_OVERLAP", [])) == 3
    assert len(by_rule.get("CONSTRAINT_REQUIRED_BOM_FIELD", [])) == 1
    assert by_rule["CONSTRAINT_REQUIRED_BOM_FIELD"][0]["refdes"] == "R1"
    assert len(by_rule.get("CONSTRAINT_DISALLOWED_DNP_NET", [])) == 1
    assert by_rule["CONSTRAINT_DISALLOWED_DNP_NET"][0]["refdes"] == "U1"

    for v in violations:
        for key in (
            "rule_id",
            "severity",
            "message",
            "net",
            "refdes",
            "layer",
            "x_mm",
            "y_mm",
            "measured",
            "limit",
        ):
            assert key in v


@pytest.mark.unit
def test_evaluate_constraints_clean_board_passes() -> None:
    board = BoardGeometry(
        name="clean_board",
        outline=BoardOutline(
            exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 50.0), (0.0, 50.0), (0.0, 0.0))
        ),
        traces=[
            TraceSegment(
                net="VDD",
                layer="TopLayer",
                start_mm=(10.0, 10.0),
                end_mm=(20.0, 10.0),
                width_mm=0.6,
            )
        ],
        vias=[
            Via(
                net="VDD",
                x_mm=15.0,
                y_mm=15.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
            Via(
                net="VDD",
                x_mm=18.0,
                y_mm=15.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
        ],
        components=[
            Component(
                refdes="C1",
                component_id="c1",
                layer="TopLayer",
                x_mm=25.0,
                y_mm=25.0,
                footprint="C_0603",
                value="100nF",
            )
        ],
    )
    cfg = ConstraintsConfig(
        board_size_max_mm=BoardSizeMaxConfig(width=60.0, height=60.0),
        edge_clearance_mm=1.0,
        min_trace_width_mm=MinTraceWidthConfig(default=0.2, by_net={"VDD": 0.5}),
        min_via_count_per_net={"VDD": 2},
        forbidden_keepout_overlap=True,
        required_bom_fields=["value", "footprint"],
    )
    assert evaluate_constraints(board, cfg) == []


# ---------------------------------------------------------------------------
# 3. CI Runner + DevOps Emitters Tests on Real Public Fixtures
# ---------------------------------------------------------------------------
@pytest.mark.e2e
def test_ci_pipeline_pr_fast_on_mini_2layer_and_emitters(tmp_path: Path) -> None:
    before_sha = hashlib.sha256(MINI_2LAYER.read_bytes()).hexdigest()
    out_dir = tmp_path / "ci_artifacts"

    result = run_ci_pipeline(
        MINI_2LAYER,
        target="pr-fast",
        out_dir=out_dir,
    )

    assert result["schema_version"] == CI_REPORT_SCHEMA_VERSION
    assert result["status"] in ("pass", "warn")
    assert result["exit_code"] == 0
    assert result["source_sha256"] == before_sha
    assert result["source_integrity_verified"] is True
    assert hashlib.sha256(MINI_2LAYER.read_bytes()).hexdigest() == before_sha

    stages_by_name = {s["name"]: s for s in result["stages"]}
    assert list(stages_by_name) == ["native_drc", "netcheck"]
    assert stages_by_name["netcheck"]["status"] == "skipped"
    assert result["signoff"]["required_skipped"] == ["S6:netcheck"]
    assert result["physics_diff"] is None

    # Verify all 4 emitted artifact files exist and parse validly
    assert (out_dir / "ci-report.json").is_file()
    assert (out_dir / "ci-report.sarif.json").is_file()
    assert (out_dir / "ci-report.junit.xml").is_file()
    assert (out_dir / "pr-comment.md").is_file()

    # Validate JSON emitter
    ci_json_text = emit_ci_json(result)
    parsed_json = json.loads(ci_json_text)
    assert parsed_json["schema_version"] == CI_REPORT_SCHEMA_VERSION

    # Validate SARIF 2.1.0 emitter
    sarif_text = emit_sarif_210(result)
    sarif = json.loads(sarif_text)
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"]) == 1
    assert sarif["runs"][0]["tool"]["driver"]["name"] == "EprjPhys"
    assert isinstance(sarif["runs"][0]["tool"]["driver"]["rules"], list)
    assert isinstance(sarif["runs"][0]["results"], list)

    # Validate JUnit XML emitter
    junit_text = emit_junit_xml(result)
    root = ET.fromstring(junit_text)
    assert root.tag == "testsuites"
    testsuite = root.find("testsuite")
    assert testsuite is not None
    testcases = testsuite.findall("testcase")
    assert len(testcases) == 2
    skipped_nodes = testsuite.findall(".//skipped")
    assert len(skipped_nodes) == 2

    # Validate Sticky PR Comment Markdown
    pr_md = emit_pr_comment_markdown(result)
    assert pr_md.startswith(PR_COMMENT_MARKER)
    assert "EprjPhys Hardware CI Pre-check" in pr_md
    assert "S6:netcheck" in pr_md
    assert "ci-report.sarif.json" in pr_md


def _make_kicad_pcb_text(trace_width_mm: float = 2.0, *, remove_u2: bool = False) -> str:
    """Create a valid minimal 2-layer KiCad PCB with a connected +3V3 power rail."""
    u2_block = (
        ""
        if remove_u2
        else """
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 25 10)
    (property "Reference" "U2")
    (property "Value" "MCU")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "+3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )"""
    )
    return f"""(kicad_pcb (version 20240108) (generator "eprjphys-test")
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.5) (material "FR4") (epsilon_r 4.2))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "+3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 30 20) (stroke (width 0.1)) (layer "Edge.Cuts"))
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 5 10)
    (property "Reference" "U1")
    (property "Value" "LDO_3V3")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "+3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  ){u2_block}
  (segment (start 5 12) (end 25 12) (width 1.0) (layer "F.Cu") (net 2))
  (segment (start 5 10) (end 25 10) (width {trace_width_mm}) (layer "F.Cu") (net 1))
  (zone (net 2) (net_name "GND") (layer "B.Cu") (uuid "z_gnd")
    (filled_polygon (layer "B.Cu")
      (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19))
    )
  )
)
"""


@pytest.mark.e2e
def test_tapeout_on_mini_4layer_dir_and_real_kicad_gates(tmp_path: Path) -> None:
    # 1) The four-layer project has open rails and pad shorts. Verify the hash and both gates.
    manifest_dir = default_manifest(board_path="mini_4layer.eprj3", project_name="mini4")
    res_dir = run_ci_pipeline(
        MINI_4LAYER,
        manifest=manifest_dir,
        target="tapeout-signoff",
        base_board=MINI_4LAYER,
    )
    assert res_dir["exit_code"] == 1
    assert {"GATE_RAIL_UNSOLVABLE", "PADCHECK_SHORT"} <= {
        f["rule_id"] for f in res_dir["findings"] if f["blocks_signoff"]
    }
    assert res_dir["source_integrity_verified"] is True
    assert res_dir["physics_diff"] is not None
    assert res_dir["semantic_diff_summary"] is not None

    # 2) Connected KiCad PCB runs real solver IR-drop & regression gates end-to-end
    base_pcb = tmp_path / "base.kicad_pcb"
    head_pcb = tmp_path / "head.kicad_pcb"
    base_pcb.write_text(_make_kicad_pcb_text(trace_width_mm=2.0), encoding="utf-8")
    head_pcb.write_text(_make_kicad_pcb_text(trace_width_mm=0.25), encoding="utf-8")

    manifest_ok = default_manifest(board_path="base.kicad_pcb", project_name="kicad-demo")
    res_ok = run_ci_pipeline(
        base_pcb,
        manifest=manifest_ok,
        target="tapeout-signoff",
        base_board=base_pcb,
    )
    assert res_ok["exit_code"] == 0
    assert res_ok["metrics"]["rails_scanned"] >= 1
    assert res_ok["metrics"]["worst_ir_drop_mv"] > 0.0

    # Tight IR-drop budget triggers GATE_MAX_IR_DROP_MV -> exit_code == 1
    manifest_tight = default_manifest(board_path="base.kicad_pcb", project_name="kicad-demo")
    manifest_tight.gates.max_ir_drop_mv = 0.0001
    res_fail = run_ci_pipeline(
        base_pcb,
        manifest=manifest_tight,
        target="tapeout-signoff",
    )
    assert res_fail["status"] == "fail"
    assert res_fail["exit_code"] == 1
    rule_ids = {f["rule_id"] for f in res_fail["findings"]}
    assert "GATE_MAX_IR_DROP_MV" in rule_ids

    # Narrowing trace from 2.0 mm -> 0.25 mm triggers real IR-drop percentage regression gate
    manifest_reg = default_manifest(board_path="head.kicad_pcb", project_name="kicad-demo")
    res_reg = run_ci_pipeline(
        head_pcb,
        manifest=manifest_reg,
        target="tapeout-signoff",
        base_board=base_pcb,
    )
    assert res_reg["exit_code"] == 1
    assert "GATE_IR_DROP_REGRESSION_PCT" in {f["rule_id"] for f in res_reg["findings"]}

    # Check SARIF & JUnit & PR comment reflect failures cleanly
    sarif = json.loads(emit_sarif_210(res_fail))
    assert any(r["ruleId"] == "GATE_MAX_IR_DROP_MV" for r in sarif["runs"][0]["results"])
    rules = sarif["runs"][0]["tool"]["driver"]["rules"]
    assert any(r["id"] == "GATE_MAX_IR_DROP_MV" for r in rules)

    junit_root = ET.fromstring(emit_junit_xml(res_fail))
    assert int(junit_root.attrib["failures"]) >= 1
    assert junit_root.find(".//failure") is not None

    pr_md = emit_pr_comment_markdown(res_fail)
    assert "FAIL" in pr_md
    assert "GATE_MAX_IR_DROP_MV" in pr_md


@pytest.mark.e2e
def test_ci_pipeline_semantic_diff_critical_ecn_gate(tmp_path: Path) -> None:
    base_pcb = tmp_path / "base.kicad_pcb"
    head_pcb = tmp_path / "head.kicad_pcb"
    base_pcb.write_text(_make_kicad_pcb_text(trace_width_mm=1.0), encoding="utf-8")
    head_pcb.write_text(
        _make_kicad_pcb_text(trace_width_mm=1.0, remove_u2=True), encoding="utf-8"
    )

    manifest = default_manifest(board_path="head.kicad_pcb")
    manifest.gates.max_critical_ecn = 0
    res = run_ci_pipeline(
        head_pcb,
        manifest=manifest,
        target="physics-full",
        base_board=base_pcb,
    )
    assert res["exit_code"] == 1
    assert res["status"] == "fail"
    assert any(f["rule_id"] == "GATE_MAX_CRITICAL_ECN" for f in res["findings"])
    pr_md = emit_pr_comment_markdown(res)
    assert "Semantic ECN Risk Summary" in pr_md


@pytest.mark.e2e
def test_ci_pipeline_tapeout_signoff_skips_native_drc_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ci_runner,
        "inspect_lceda_cli",
        lambda: LcedaCliStatus(
            available=False,
            executable="lceda-pro",
            version_text=None,
            meets_minimum=False,
            note="not_found_on_path",
        ),
    )
    # Packed .epro2 boards skip DRC before CLI discovery. Use a project to test missing CLI.
    res = run_ci_pipeline(MINI_4LAYER, target="tapeout-signoff")
    assert res["exit_code"] == 1
    stages = {s["name"]: s for s in res["stages"]}
    assert stages["physics"]["status"] == "fail"
    assert stages["native_drc"]["status"] == "skipped"
    assert "unavailable" in stages["native_drc"]["note"].lower()


@pytest.mark.e2e
def test_ci_pipeline_regression_gates_and_waivers(
    connected_mini: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Simulate a severe physics regression from run_board_diff
    fake_diff = {
        "verdict": "regressed",
        "regressed": True,
        "rail_diffs": [
            {
                "net": "VDD_3V3",
                "status": "regressed",
                "before_drop_mv": 20.0,
                "after_drop_mv": 45.0,
                "delta_drop_mv": 25.0,
            }
        ],
        "summary_deltas": [
            {"name": "return_path_crossings", "before": 1, "after": 3, "delta": 2}
        ],
    }
    monkeypatch.setattr(ci_runner, "run_board_diff", lambda *a, **kw: fake_diff)

    manifest = default_manifest(board_path="mini_2layer.epro2")
    manifest.gates = GatesConfig(
        max_ir_drop_regression_mv=10.0,
        max_ir_drop_regression_pct=5.0,
        max_return_split_increase=0,
    )
    res_fail = run_ci_pipeline(
        connected_mini,
        manifest=manifest,
        target="tapeout-signoff",
        base_board=connected_mini,
        now_date="2026-06-01",
    )
    assert res_fail["status"] == "fail"
    assert res_fail["exit_code"] == 1
    found_rules = {f["rule_id"] for f in res_fail["findings"]}
    assert {
        "GATE_IR_DROP_REGRESSION_MV",
        "GATE_IR_DROP_REGRESSION_PCT",
        "GATE_RETURN_SPLIT_INCREASE",
    } <= found_rules

    # Active waivers suppress the regressions -> exit_code == 0
    manifest.waivers = [
        WaiverEntry(
            rule_id="GATE_IR_DROP_REGRESSION_*",
            scope="net:VDD_3V3",
            reason="Temporary bringup routing",
            approved_by="hw-lead",
            expires_on="2026-12-31",
        ),
        WaiverEntry(
            rule_id="GATE_RETURN_SPLIT_INCREASE",
            scope="*",
            reason="Accepted for revA prototype",
            approved_by="hw-lead",
            expires_on="2026-12-31",
        ),
    ]
    res_waived = run_ci_pipeline(
        connected_mini,
        manifest=manifest,
        target="tapeout-signoff",
        base_board=connected_mini,
        now_date="2026-06-01",
    )
    assert res_waived["exit_code"] == 0
    assert res_waived["status"] in ("pass", "warn")
    assert len(res_waived["waived_findings"]) == 3

    # Past expiry date -> waiver no longer applies AND WAIVER_EXPIRED fails CI
    res_expired = run_ci_pipeline(
        connected_mini,
        manifest=manifest,
        target="tapeout-signoff",
        base_board=connected_mini,
        now_date="2027-01-15",
    )
    assert res_expired["exit_code"] == 1
    assert res_expired["status"] == "fail"
    assert len(res_expired["waived_findings"]) == 0
    assert any(f["rule_id"] == "WAIVER_EXPIRED" for f in res_expired["findings"])


@pytest.mark.e2e
def test_ci_pipeline_config_errors_and_source_mutation_return_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1) Missing board path -> exit_code 2
    res_missing = run_ci_pipeline(tmp_path / "does_not_exist.epro2")
    assert res_missing["status"] == "error"
    assert res_missing["exit_code"] == 2

    # 2) Unknown target -> exit_code 2
    res_target = run_ci_pipeline(MINI_2LAYER, target="nonexistent-target")
    assert res_target["status"] == "error"
    assert res_target["exit_code"] == 2

    # 3) Invalid manifest YAML -> exit_code 2
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("- not-a-mapping\n", encoding="utf-8")
    res_manifest = run_ci_pipeline(MINI_2LAYER, manifest_path=bad_yaml)
    assert res_manifest["status"] == "error"
    assert res_manifest["exit_code"] == 2

    # 4) Simulated source mutation mid-run -> exit_code 2 & source_integrity_verified False
    calls = {"n": 0}
    orig_hash = ci_runner._compute_path_sha256

    def _tampered_hash(path: Path) -> str:
        calls["n"] += 1
        digest = orig_hash(path)
        return digest if calls["n"] == 1 else ("0" * 64)

    monkeypatch.setattr(ci_runner, "_compute_path_sha256", _tampered_hash)
    res_mut = run_ci_pipeline(MINI_2LAYER, target="pr-fast")
    assert res_mut["source_integrity_verified"] is False
    assert res_mut["status"] == "error"
    assert res_mut["exit_code"] == 2
    assert any(f["rule_id"] == "INTEGRITY_SOURCE_MUTATED" for f in res_mut["findings"])


@pytest.mark.unit
def test_ci_pipeline_bom_netlist_duplicate_refdes_and_required_fields(
    tmp_path: Path,
) -> None:
    dup_pcb = tmp_path / "dup.kicad_pcb"
    # Two footprints with identical Reference "U1" and empty Value on second
    dup_pcb.write_text(
        """(kicad_pcb (version 20240108) (generator "eprjphys-test")
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (net 0 "")
  (net 1 "+3V3")
  (gr_rect (start 0 0) (end 30 20) (stroke (width 0.1)) (layer "Edge.Cuts"))
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 5 10)
    (property "Reference" "U1")
    (property "Value" "LDO")
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "+3V3"))
  )
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 15 10)
    (property "Reference" "U1")
    (property "Value" "")
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "+3V3"))
  )
)
""",
        encoding="utf-8",
    )
    manifest = default_manifest(board_path="dup.kicad_pcb")
    manifest.constraints.required_bom_fields = ["value", "footprint"]
    res = run_ci_pipeline(dup_pcb, manifest=manifest, target="tapeout-signoff")
    assert res["exit_code"] == 1
    rules = {f["rule_id"] for f in res["findings"]}
    assert "BOM_DUPLICATE_REFDES" in rules
    assert "BOM_REQUIRED_FIELD" in rules
    assert res["metrics"]["duplicate_refdes_count"] == 1
    # Verify SARIF locations carry board coordinates for the findings
    sarif = json.loads(emit_sarif_210(res))
    dup_results = [
        r for r in sarif["runs"][0]["results"] if r["ruleId"] == "BOM_DUPLICATE_REFDES"
    ]
    assert len(dup_results) == 1
    assert dup_results[0]["properties"]["refdes"] == "U1"
    assert dup_results[0]["properties"]["x_mm"] is not None


@pytest.mark.e2e
def test_ci_pipeline_lazy_vcs_store_semantic_and_visual_diff_hooks(
    connected_mini: Path,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import types

    recorded_checks: list[tuple[Any, ...]] = []
    recorded_ledger: list[dict[str, Any]] = []
    attach_called: list[bool] = []

    class _FakeRepo:
        def __init__(self, root: str | Path) -> None:
            self.root = Path(root)

        def record_check_status(
            self, ref: str, check_name: str, status: str, details: Any = None
        ) -> None:
            recorded_checks.append((ref, check_name, status, details))

        def append_ledger(self, entry: dict[str, Any]) -> None:
            recorded_ledger.append(entry)

        def read_ledger(self, *, limit: int = 100) -> list[dict[str, Any]]:
            return list(recorded_ledger)[:limit]

    fake_store_mod = types.ModuleType("eprjphys.vcs.store")
    fake_store_mod.HardwareRepo = _FakeRepo  # type: ignore[attr-defined]

    fake_sem_mod = types.ModuleType("eprjphys.vcs.semantic_diff")
    fake_sem_mod.compute_semantic_diff_from_files = lambda base, head: {  # type: ignore[attr-defined]
        "schema_version": "eprjphys/vcs-diff/v1",
        "summary": {
            "total_changes": 1,
            "risk_counts": {"critical": 0, "high": 0, "medium": 1, "low": 0},
        },
        "ecn_items": [{"id": "ECN-1", "severity": "medium", "title": "Moved C1"}],
        "physics_attribution": [],
    }

    def _fake_attach(sem: dict[str, Any], phys: dict[str, Any]) -> dict[str, Any]:
        attach_called.append(True)
        out = dict(sem)
        out["physics_attribution"] = [{"metric": "ir_drop", "status": "unchanged"}]
        return out

    fake_sem_mod.attach_physics_diff = _fake_attach  # type: ignore[attr-defined]
    fake_sem_mod.to_ai_summary = lambda d, top_k=20: {  # type: ignore[attr-defined]
        "summary": d["summary"],
        "ecn_items": d["ecn_items"][:top_k],
        "physics_attribution": d["physics_attribution"],
    }

    fake_vis_mod = types.ModuleType("eprjphys.vcs.visual_diff")
    fake_vis_mod.render_visual_diff_html = (  # type: ignore[attr-defined]
        lambda diff, **kw: "<!doctype html><html><body>visual-diff-ok</body></html>"
    )

    monkeypatch.setitem(sys.modules, "eprjphys.vcs.store", fake_store_mod)
    monkeypatch.setitem(sys.modules, "eprjphys.vcs.semantic_diff", fake_sem_mod)
    monkeypatch.setitem(sys.modules, "eprjphys.vcs.visual_diff", fake_vis_mod)

    out_dir = tmp_path / "artifacts"
    res = run_ci_pipeline(
        connected_mini,
        target="tapeout-signoff",
        base_board=connected_mini,
        repo_root=tmp_path,
        commit_id="abc1234",
        out_dir=out_dir,
        write_visual_diff=True,
    )
    assert res["exit_code"] == 0
    assert attach_called == [True]
    assert (out_dir / "visual-diff.html").is_file()
    assert res["artifacts"]["visual_diff_html"] == "visual-diff.html"
    assert len(recorded_checks) == 1
    assert recorded_checks[0][0] == "abc1234"
    assert recorded_checks[0][1] == "ci/tapeout-signoff"
    assert len(recorded_ledger) == 1
    assert recorded_ledger[0]["commit_id"] == "abc1234"


@pytest.mark.e2e
def test_ci_pipeline_host_drc_labels_and_epro2_fast_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify host_drc evaluation, epro2 fast-skip, Chinese target/stage labels, and ECN catalog."""
    from eprjphys.vcs.metric_catalog import CATALOG, METRIC_ALIASES

    # ECN catalog labels: no 高危, proper Chinese labels for medium/low, alias deduplication.
    assert "高危" not in CATALOG["critical_ecn"].label_zh
    assert CATALOG["high_ecn"].label_zh == "高风险变更"
    assert CATALOG["medium_ecn"].label_zh == "中风险变更"
    assert CATALOG["low_ecn"].label_zh == "低风险变更"
    assert METRIC_ALIASES["high_risk_changes"] == "high_ecn"

    # Never spawn LcedaCliAdapter during either host_drc or packed .epro2 fast-skip.
    def _fail_cli(*args: object, **kwargs: object) -> None:
        raise AssertionError("LcedaCliAdapter must not be invoked for host_drc or packed .epro2")

    monkeypatch.setattr(ci_runner, "LcedaCliAdapter", _fail_cli)
    monkeypatch.setattr(
        ci_runner,
        "inspect_lceda_cli",
        lambda: LcedaCliStatus(
            available=True,
            executable="lceda-pro",
            version_text="4.1.126",
            meets_minimum=True,
            note="ready",
        ),
    )

    # 1) Clean host_drc -> S5 passes directly, target_label is 投板终审, S4 label is 项目规则校验.
    res_pass = run_ci_pipeline(
        MINI_2LAYER,
        target="tapeout-signoff",
        host_drc={
            "ok": True,
            "count": 0,
            "incomplete": False,
            "violations": [],
            "source": "eda_host_drc",
        },
    )
    assert res_pass["target_label"] == "投板终审"
    stages_pass = {s["name"]: s for s in res_pass["stages"]}
    assert stages_pass["constraints"]["label"] == "项目规则校验"
    assert stages_pass["native_drc"]["status"] == "pass"
    assert stages_pass["native_drc"]["metrics"]["drc_errors"] == 0

    # 2) Failing host_drc -> S5 fails with NATIVE_DRC_VIOLATION finding.
    res_fail = run_ci_pipeline(
        MINI_2LAYER,
        target="tapeout-signoff",
        host_drc={
            "ok": True,
            "count": 1,
            "incomplete": False,
            "violations": [
                {
                    "rule": "Clearance",
                    "message": "Track clearance 0.08mm < 0.10mm",
                    "net": "VDD_3V3",
                }
            ],
            "source": "eda_host_drc",
        },
    )
    stages_fail = {s["name"]: s for s in res_fail["stages"]}
    assert stages_fail["native_drc"]["status"] == "fail"
    assert stages_fail["native_drc"]["metrics"]["drc_errors"] == 1
    assert any(f["rule_id"] == "NATIVE_DRC_VIOLATION" for f in res_fail["findings"])

    # 3) Absent host_drc on packed .epro2 -> fast-skips without spawning lceda-pro CLI.
    res_skip = run_ci_pipeline(MINI_2LAYER, target="tapeout-signoff")
    stages_skip = {s["name"]: s for s in res_skip["stages"]}
    assert stages_skip["native_drc"]["status"] == "skipped"
    assert ".epro2" in stages_skip["native_drc"]["note"]


@pytest.mark.unit
def test_quick_check_reports_pin_mismatch_without_erc(monkeypatch):
    from types import SimpleNamespace

    from eprjphys.adapters import jlc_schematic
    from eprjphys.core.gate_findings import GateFinding
    from eprjphys.solvers import electrical_audit

    monkeypatch.setattr(
        jlc_schematic,
        "extract_schematic_layout_snapshot",
        lambda _, *, schematic_board: SimpleNamespace(pins=[1]),
    )
    issue = GateFinding("PAD_NET", "error", "U1.1 mismatch", refdes=("U1",), nets=("VDD",))
    monkeypatch.setattr(
        electrical_audit, "run_netcheck",
        lambda *_: electrical_audit.ElectricalCheck("netcheck", [issue]),
    )
    monkeypatch.setattr(electrical_audit, "run_schematic_erc", lambda *_: pytest.fail("ERC ran"))
    report = run_ci_pipeline(MINI_2LAYER, host_drc={"errors": 0, "violations": []})
    assert report["target"] == "pr-fast"
    assert report["exit_code"] == 1
    assert report["metrics"]["electrical_errors"] == 1
    mismatch = next(f for f in report["findings"] if f["rule_id"] == "PAD_NET")
    assert (mismatch["refdes"], mismatch["net"]) == ("U1", "VDD")


@pytest.mark.unit
def test_manifest_workflow_template_injection_and_nan_validation() -> None:
    import math

    from eprjphys.vcs.manifest import parse_manifest_dict

    # Reject newlines, control chars, and leading-dash option injection.
    for bad_target in ("pr-fast\nrun: evil", "--evil", "target\x00"):
        with pytest.raises(ValueError, match="Invalid CI workflow"):
            generate_ci_workflow_templates("github", target=bad_target)
    with pytest.raises(ValueError, match="Invalid CI workflow"):
        generate_ci_workflow_templates("github", manifest_path="-evil.yaml")

    # Spaces / shell metacharacters are safely shell-quoted.
    wf = generate_ci_workflow_templates(
        "github", manifest_path="hw dir/eprjphys.yaml", target="pr-fast"
    )
    body = next(iter(wf.values()))
    assert "--manifest 'hw dir/eprjphys.yaml' --target pr-fast" in body

    # NaN / Inf values must fail manifest parsing and validation.
    with pytest.raises(ValueError, match="finite"):
        parse_manifest_dict({"gates": {"max_ir_drop_mv": float("nan")}})

    m = default_manifest()
    m.targets["pr-fast"].dx_mm = math.nan
    m.gates.max_ir_drop_mv = math.inf
    m.constraints.edge_clearance_mm = math.nan
    errs = validate_manifest(m)
    assert any("dx_mm" in e for e in errs)
    assert any("max_ir_drop_mv" in e for e in errs)
    assert any("edge_clearance_mm" in e for e in errs)


@pytest.mark.unit
def test_ci_runner_records_signoff_level_and_required_skipped_in_checks_and_ledger(
    tmp_path: Path,
) -> None:
    from eprjphys.vcs.store import HardwareRepo

    repo_root = tmp_path / "signoff_repo"
    repo_root.mkdir()
    repo = HardwareRepo(repo_root)
    repo.init()
    c1 = repo.commit(MINI_2LAYER, "Initial PCB-only board", author="ee")

    result = run_ci_pipeline(
        MINI_2LAYER,
        target="pr-fast",
        repo_root=repo_root,
        commit_id=c1["commit_id"],
    )
    assert result["status"] == "pass"
    assert result["exit_code"] == 0
    assert result["signoff"]["level"] == "fail"
    assert result["signoff"]["required_skipped"] == ["S6:netcheck"]

    commit = repo.get_commit(c1["commit_id"])
    check_details = commit["checks"]["ci/pr-fast"]["details"]
    assert check_details["signoff_level"] == "fail"
    assert check_details["required_skipped"] == ["S6:netcheck"]
    assert check_details["stages_executed"] == 0

    ledger = repo.read_ledger(commit_id=c1["commit_id"])
    assert len(ledger) == 1
    assert ledger[0]["signoff_level"] == "fail"
    assert ledger[0]["required_skipped"] == ["S6:netcheck"]
    assert ledger[0]["stages_executed"] == 0


@pytest.mark.unit
def test_ci_native_drc_3d_collision_reads_dict_out_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from eprjphys.adapters import lceda_cli
    from eprjphys.adapters.jlc_eprj3 import LcedaCliStatus
    from eprjphys.vcs.ci.stages import native_drc as native_drc_stage
    from eprjphys.vcs.manifest import default_manifest

    manifest = default_manifest(board_path=MINI_4LAYER.name)
    manifest.gates.enable_3d_collision = True
    manifest.targets["drc-3d"] = manifest.targets["tapeout-signoff"]
    manifest.targets["drc-3d"].stages = ["integrity", "native_drc"]

    class _FakeCliClient:
        def export_3d_component_obj(self, _proj: Path, _title: str | None, out_path: Path) -> dict:
            out_path.write_text(
                "o U1\nv 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\n",
                encoding="utf-8",
            )
            return {"ok": True, "out_path": str(out_path), "bytes_written": 42}

    class _FakeDrcAdapter:
        def __init__(self, **_kw: Any) -> None:
            pass

        def run_drc(self) -> Any:
            return SimpleNamespace(error_count=0, warning_count=0, issues=[])

        def close(self, *, destroy: bool = True) -> None:
            pass

    monkeypatch.setattr(
        ci_runner,
        "inspect_lceda_cli",
        lambda: LcedaCliStatus(
            available=True, executable="lceda-pro", version_text="4.1.126",
            meets_minimum=True, note="ready",
        ),
    )
    monkeypatch.setattr(ci_runner, "LcedaCliAdapter", _FakeDrcAdapter)
    monkeypatch.setattr(lceda_cli, "LcedaCliClient", _FakeCliClient)
    monkeypatch.setattr(
        "eprjphys.adapters.obj_mesh_loader.find_cached_audit3d_obj", lambda _p: None
    )

    result = run_ci_pipeline(MINI_4LAYER, manifest=manifest, target="drc-3d")
    s5 = next(st for st in result["stages"] if st["name"] == "native_drc")
    assert "degraded_checks" not in s5, f"3D check degraded unexpectedly: {s5}"
    assert "collision_3d_verdict" in s5["metrics"]
    assert native_drc_stage is not None



