"""Tests for ProjectManifest round-trip, atomic save, protected branches, and bridge APIs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

from bridge_helpers import post_json as _post_json
from bridge_helpers import running_bridge as _running_bridge
from eprjphys.core.layout_limits import DEFAULT_LAYOUT_LIMITS
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.core.watermark import (
    WatermarkPayload,
    encode_zero_width_token,
    extract_text_watermark,
)
from eprjphys.vcs.manifest import (
    BoardSizeMaxConfig,
    ConstraintsConfig,
    GatesConfig,
    MinTraceWidthConfig,
    ProjectConfig,
    ProjectManifest,
    TargetConfig,
    WaiverEntry,
    dump_manifest_yaml,
    load_manifest,
    parse_manifest_dict,
    save_manifest,
    validate_manifest,
)
from eprjphys.vcs.store import HardwareRepo, ProtectedBranchError

if TYPE_CHECKING:
    pass

KICAD_SAMPLE = """(kicad_pcb (version 20240108) (generator "eprjphys_manifest_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.5))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 24 12) (layer "Edge.Cuts"))
  (segment (start 2 6) (end 18 6) (width 0.8) (layer "F.Cu") (net 1))
  (footprint "Test:Reg_SOT23" (layer "F.Cu") (at 2 6 0)
    (property "Reference" "U1")
    (property "Value" "REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Test:Load_0603" (layer "F.Cu") (at 18 6 0)
    (property "Reference" "U2")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()




def _build_full_manifest() -> ProjectManifest:
    return ProjectManifest(
        schema_version="eprjphys/manifest/v1",
        project=ProjectConfig(
            name="full-roundtrip-board",
            board="board.kicad_pcb",
            backend="kicad",
            intent="power-intent.yaml",
            default_branch="main",
            protected_branches=["main", "release/*"],
        ),
        targets={
            "pr-fast": TargetConfig(
                name="pr-fast",
                stages=["integrity", "bom_netlist", "semantic_diff", "constraints"],
                dx_mm=0.5,
                coupled=False,
                include_return_path=True,
                include_impedance=False,
                write_visual_diff=True,
                description="Fast PR check",
            ),
            "custom-lab": TargetConfig(
                name="custom-lab",
                stages=[
                    "integrity",
                    "bom_netlist",
                    "semantic_diff",
                    "physics",
                    "constraints",
                    "native_drc",
                ],
                dx_mm=0.35,
                coupled=True,
                include_return_path=True,
                include_impedance=True,
                write_visual_diff=True,
                description="Custom full lab target",
            ),
        },
        gates=GatesConfig(
            max_critical_ecn=0,
            max_high_ecn=2,
            min_pdn_worst_z_margin_db=3.0,
            max_pdn_transient_undershoot_mv=45.0,
            min_switcher_victim_margin_pct=15.0,
            min_tolerance_stack_worst_margin_mv=20.0,
            max_ir_drop_mv=80.0,
            max_ir_drop_regression_pct=4.0,
            max_ir_drop_regression_mv=10.0,
            max_return_split_increase=0,
            worst_lane_insertion_loss_db=-8.0,
            min_lane_eye_height_mv=120.0,
            max_next_pct=5.0,
            max_fext_pct=5.0,
            fab_band_violations_count=0.0,
            worst_ic_pdn_ratio=0.85,
            max_impedance_violations=0,
            max_temp_rise_c=35.0,
            fail_on_parse_warnings=True,
            fail_on_expired_waivers=True,
            required_stages=["S0", "S1", "S2", "S3", "S4"],
            max_lane_scd21_db=-20.0,
            max_lane_sdc21_db=-20.0,
            min_lane_sdd21_db=-6.0,
            max_lane_sdd11_db=-12.0,
            min_lane_pda_height_mv=100.0,
            min_lane_pda_width_ui=0.35,
            max_layout_findings=3,
            enable_padcheck=True,
            max_padcheck_errors=1,
            enable_dfm_precheck=True,
            min_dfm_score=85,
            enable_3d_collision=True,
            strict_3d_models=True,
        ),
        constraints=ConstraintsConfig(
            board_size_max_mm=BoardSizeMaxConfig(width=120.0, height=80.0),
            edge_clearance_mm=0.35,
            min_trace_width_mm=MinTraceWidthConfig(
                default=0.15,
                by_net={"VDD_3V3": 0.4, "GND": 0.3},
            ),
            min_via_count_per_net={"VDD_3V3": 2, "GND": 4},
            forbidden_keepout_overlap=True,
            required_bom_fields=["Value", "Footprint"],
            disallowed_dnp_nets=["VDD_3V3"],
            design_json="design.json",
            placement_review={"rows": [{"parts": ["R1", "R2"], "toleranceMil": 5}]},
            design_intent={"powers": ["VDD_3V3"], "expect": {"decoupling": ["VDD_3V3"]}},
            dfm_rules={"clearance": 6, "minAngle": 45},
        ),
        waivers=[
            WaiverEntry(
                rule_id="S4_EDGE_CLEARANCE",
                scope="U1",
                reason="Mechanical connector overhang",
                approved_by="lead-hw",
                expires_on="2030-12-31",
            )
        ],
        rules={
            "drop_warn_pct": 2.5,
            "drop_error_pct": 4.5,
            "j_warn_a_mm2": 50.0,
            "j_error_a_mm2": 100.0,
        },
        layout_limits={
            "LAY_POUR_NECK": {"value": 0.6, "enabled": True},
            "LAY_PAD_SPOKES": {"value": 2.0, "enabled": False},
        },
    )


def test_manifest_full_round_trip_and_atomic_save(tmp_path: Path) -> None:
    manifest = _build_full_manifest()
    assert validate_manifest(manifest) == []

    # Verify all 34 GatesConfig fields are serialized by to_dict()
    gates_dict = manifest.gates.to_dict()
    assert len(gates_dict) == 34
    assert gates_dict["max_ir_drop_mv"] == 80.0
    assert gates_dict["fail_on_parse_warnings"] is True
    assert gates_dict["enable_padcheck"] is True
    assert gates_dict["max_padcheck_errors"] == 1
    assert gates_dict["enable_dfm_precheck"] is True
    assert gates_dict["min_dfm_score"] == 85
    assert gates_dict["enable_3d_collision"] is True
    assert gates_dict["strict_3d_models"] is True
    constraints_dict = manifest.constraints.to_dict()
    assert constraints_dict["design_json"] == "design.json"
    assert constraints_dict["dfm_rules"] == {"clearance": 6, "minAngle": 45}

    dumped = dump_manifest_yaml(manifest)
    parsed = parse_manifest_dict(yaml.safe_load(dumped))
    assert validate_manifest(parsed) == []
    # parse_manifest_dict preserves all custom & built-in targets (plus fills any omitted defaults)
    for key in (
        "schema_version",
        "project",
        "gates",
        "constraints",
        "waivers",
        "rules",
        "layout_limits",
    ):
        assert parsed.to_dict()[key] == manifest.to_dict()[key]
    assert parsed.targets["pr-fast"].to_dict() == manifest.targets["pr-fast"].to_dict()
    assert parsed.targets["custom-lab"].to_dict() == manifest.targets["custom-lab"].to_dict()

    # Atomic save in structured mode
    manifest_path = tmp_path / "eprjphys.yaml"
    written = save_manifest(manifest_path, parsed)
    assert manifest_path.is_file()
    reloaded = load_manifest(manifest_path)
    assert reloaded.to_dict() == parsed.to_dict()
    assert "custom-lab" in written

    # Raw YAML comment preservation
    commented_yaml = "# Team signoff header comment\n" + dumped
    written_raw = save_manifest(manifest_path, parsed, raw_yaml=commented_yaml)
    assert "# Team signoff header comment" in written_raw
    assert "# Team signoff header comment" in manifest_path.read_text(encoding="utf-8")

    # YAML watermark placed inside '#' comment parses cleanly under yaml.safe_load
    wm_payload = WatermarkPayload(
        surface="cli",
        carrier="unicode_zw",
    )
    wm_token = encode_zero_width_token(wm_payload)
    wm_yaml = f"# eprjphys.yaml{wm_token}\n" + dumped
    assert parse_manifest_dict(yaml.safe_load(wm_yaml)).to_dict() == parsed.to_dict()
    extracted = extract_text_watermark(wm_yaml)
    assert extracted is not None
    assert extracted.mac_valid is True
    assert extracted.surface == "cli"


@pytest.mark.integration
def test_manifest_bridge_read_save_validation_and_traversal_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path / "ep_home"))
    workspaces_dir = tmp_path / "workspaces"
    workspaces_dir.mkdir()
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(workspaces_dir))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()

    repo_dir = workspaces_dir / "hw_repo"
    repo_dir.mkdir()
    board_path = repo_dir / "board.kicad_pcb"
    board_path.write_text(KICAD_SAMPLE, encoding="utf-8")

    with _running_bridge(tmp_path) as base_url:
        # 1. Read before eprjphys.yaml exists -> starter and the complete layout catalog
        st, data = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {"repo_root": str(repo_dir), "board_path": str(board_path)},
        )
        assert st == 200
        assert data["ok"] is True
        assert data["exists"] is False
        assert len(data["layout_limits_catalog"]) == len(DEFAULT_LAYOUT_LIMITS)
        assert data["manifest"]["project"]["name"] == board_path.stem
        assert data["manifest"]["targets"]["pr-fast"]["stages"] == ["netcheck", "native_drc"]
        _, named = _post_json(
            base_url, "/api/v1/ci/manifest/read",
            {"board_path": str(board_path), "project_name": "DV: Board #3"},
        )
        assert yaml.safe_load(named["yaml_text"])["project"]["name"] == "DV: Board #3"
        assert data["validation_errors"] == []

        # 2. Save structured manifest with all sections
        full_mf = _build_full_manifest()
        st, saved = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(repo_dir),
                "mode": "structured",
                "manifest": full_mf.to_dict(),
            },
        )
        assert st == 200
        assert saved["ok"] is True
        assert saved["created"] is True
        assert saved["exists"] is True
        manifest_file = repo_dir / "eprjphys.yaml"
        assert manifest_file.is_file()

        # 3. Read back -> exists=True and matches all sections
        st, reread = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {"repo_root": str(repo_dir)},
        )
        assert st == 200
        assert reread["exists"] is True
        assert reread["manifest"]["targets"]["custom-lab"]["dx_mm"] == 0.35
        assert reread["manifest"]["rules"]["j_warn_a_mm2"] == 50.0
        assert reread["manifest"]["layout_limits"]["LAY_PAD_SPOKES"]["enabled"] is False
        assert len(reread["manifest"]["gates"]) == 34
        assert reread["manifest"]["gates"]["min_dfm_score"] == 85
        assert reread["manifest"]["gates"]["enable_3d_collision"] is True
        assert reread["manifest"]["constraints"]["design_json"] == "design.json"
        assert reread["manifest"]["constraints"]["dfm_rules"]["minAngle"] == 45

        # 4. Save raw YAML with comments -> comments preserved on disk
        raw_with_comment = "# Preserve this engineering note\n" + saved["yaml_text"]
        st, saved_yaml = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(repo_dir),
                "mode": "yaml",
                "yaml_text": raw_with_comment,
            },
        )
        assert st == 200
        assert saved_yaml["created"] is False
        disk_before_invalid = manifest_file.read_text(encoding="utf-8")
        assert "# Preserve this engineering note" in disk_before_invalid

        # 5. Invalid YAML -> 400 MANIFEST_INVALID without corrupting existing disk file
        st, err = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(repo_dir),
                "mode": "yaml",
                "yaml_text": "schema: [unclosed\n  bad: :::yaml",
            },
        )
        assert st == 400
        assert err["error_code"] == "MANIFEST_INVALID"
        assert manifest_file.read_text(encoding="utf-8") == disk_before_invalid

        # 6. Path traversal outside repo_root -> 400 MANIFEST_INVALID
        st, trav_err = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(repo_dir),
                "manifest_path": str(tmp_path / "escaped.yaml"),
                "mode": "structured",
                "manifest": full_mf.to_dict(),
            },
        )
        assert st == 400
        assert trav_err["error_code"] == "MANIFEST_INVALID"
        assert not (tmp_path / "escaped.yaml").exists()

        # 7. Non-yaml extension -> 400 MANIFEST_INVALID
        st, ext_err = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(repo_dir),
                "manifest_path": str(repo_dir / "eprjphys.txt"),
                "mode": "structured",
                "manifest": full_mf.to_dict(),
            },
        )
        assert st == 400
        assert ext_err["error_code"] == "MANIFEST_INVALID"
        assert not (repo_dir / "eprjphys.txt").exists()

        # 8. Out-of-root read (relative traversal & absolute) -> 400 MANIFEST_INVALID
        outside_txt = tmp_path / "canary_outside.txt"
        outside_txt.write_text("SECRET_OUTSIDE_CANARY", encoding="utf-8")
        outside_yaml = tmp_path / "canary_outside.yaml"
        outside_yaml.write_text("schema_version: eprjphys/manifest/v1\n", encoding="utf-8")

        st, read_trav_err = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {
                "repo_root": str(repo_dir),
                "manifest_path": "../canary_outside.txt",
            },
        )
        assert st == 400
        assert read_trav_err["error_code"] == "MANIFEST_INVALID"
        assert "SECRET_OUTSIDE_CANARY" not in json.dumps(read_trav_err)

        st, read_abs_err = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {
                "repo_root": str(repo_dir),
                "manifest_path": str(outside_yaml),
            },
        )
        assert st == 400
        assert read_abs_err["error_code"] == "MANIFEST_INVALID"

        # 9. Non-YAML manifest_path read inside repo_root -> 400 MANIFEST_INVALID
        inside_txt = repo_dir / "notes.txt"
        inside_txt.write_text("PRIVATE_NOTES", encoding="utf-8")
        st, read_ext_err = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {
                "repo_root": str(repo_dir),
                "manifest_path": "notes.txt",
            },
        )
        assert st == 400
        assert read_ext_err["error_code"] == "MANIFEST_INVALID"
        assert "PRIVATE_NOTES" not in json.dumps(read_ext_err)

        # 10. .git and .eprjphys metadata directory targets -> 400 MANIFEST_INVALID
        for meta_dir_name in (".git", ".eprjphys"):
            meta_dir = repo_dir / meta_dir_name
            meta_dir.mkdir(exist_ok=True)
            meta_yaml = meta_dir / "config.yaml"
            meta_yaml.write_text("secret: true\n", encoding="utf-8")

            st, meta_read_err = _post_json(
                base_url,
                "/api/v1/ci/manifest/read",
                {
                    "repo_root": str(repo_dir),
                    "manifest_path": f"{meta_dir_name}/config.yaml",
                },
            )
            assert st == 400
            assert meta_read_err["error_code"] == "MANIFEST_INVALID"

            meta_write_target = meta_dir / "injected.yaml"
            st, meta_save_err = _post_json(
                base_url,
                "/api/v1/ci/manifest/save",
                {
                    "repo_root": str(repo_dir),
                    "manifest_path": f"{meta_dir_name}/injected.yaml",
                    "mode": "structured",
                    "manifest": full_mf.to_dict(),
                },
            )
            assert st == 400
            assert meta_save_err["error_code"] == "MANIFEST_INVALID"
            assert not meta_write_target.exists()

        # 11. Symlink escape inside repo_root -> 400 MANIFEST_INVALID on read and save
        symlink_escape = repo_dir / "escape_link.yaml"
        can_symlink = True
        try:
            symlink_escape.symlink_to(outside_yaml)
        except OSError:
            can_symlink = False
        if can_symlink:
            st, sym_read_err = _post_json(
                base_url,
                "/api/v1/ci/manifest/read",
                {
                    "repo_root": str(repo_dir),
                    "manifest_path": "escape_link.yaml",
                },
            )
            assert st == 400
            assert sym_read_err["error_code"] == "MANIFEST_INVALID"

            symlink_write_target = tmp_path / "symlink_write_target.yaml"
            symlink_write = repo_dir / "escape_write.yaml"
            symlink_write.symlink_to(symlink_write_target)
            st, sym_save_err = _post_json(
                base_url,
                "/api/v1/ci/manifest/save",
                {
                    "repo_root": str(repo_dir),
                    "manifest_path": "escape_write.yaml",
                    "mode": "structured",
                    "manifest": full_mf.to_dict(),
                },
            )
            assert st == 400
            assert sym_save_err["error_code"] == "MANIFEST_INVALID"
            assert not symlink_write_target.exists()

        # 12. manifest_path without repo_root, board_token, or board_path -> 400 MANIFEST_INVALID
        canary_write = tmp_path / "uncontained_write.yaml"
        st, nobase_read_err = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {"manifest_path": str(outside_yaml)},
        )
        assert st == 400
        assert nobase_read_err["error_code"] == "MANIFEST_INVALID"

        st, nobase_save_err = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "manifest_path": str(canary_write),
                "mode": "yaml",
                "yaml_text": (
                    "schema_version: eprjphys/manifest/v1\n"
                    "project:\n"
                    "  name: canary\n"
                    "  board: board.epro2\n"
                ),
            },
        )
        assert st == 400
        assert nobase_save_err["error_code"] == "MANIFEST_INVALID"
        assert not canary_write.exists()

    # 8. Telemetry zero-PII & DO_NOT_TRACK check
    tracker = get_telemetry_tracker()
    assert not tracker.is_enabled
    ep_home = tmp_path / "ep_home"
    if ep_home.exists():
        for file_path in ep_home.rglob("*"):
            if file_path.is_file():
                content = file_path.read_text(encoding="utf-8", errors="ignore")
                assert "full-roundtrip-board" not in content
                assert str(repo_dir) not in content
    reset_default_tracker()


@pytest.mark.integration
def test_protected_branches_enforcement_and_vcs_status_manifest_summary(tmp_path: Path) -> None:
    repo_dir = tmp_path / "vcs_repo"
    repo_dir.mkdir()
    board_path = repo_dir / "board.kicad_pcb"
    board_path.write_text(KICAD_SAMPLE, encoding="utf-8")

    repo = HardwareRepo(repo_dir)
    repo.init()
    repo.commit(board_path, "Initial board", author="tester")
    repo.create_branch("release/v1")
    repo.create_branch("feature/work")
    repo.switch_branch("feature/work")

    # Save manifest protecting main and release/*
    manifest = _build_full_manifest()
    save_manifest(repo_dir / "eprjphys.yaml", manifest)

    branches = {b["name"]: b for b in repo.list_branches()}
    assert branches["main"]["is_protected"] is True
    assert branches["release/v1"]["is_protected"] is True
    assert branches["feature/work"]["is_protected"] is False

    # Deleting protected branch raises ProtectedBranchError
    with pytest.raises(ProtectedBranchError):
        repo.delete_branch("main")
    with pytest.raises(ProtectedBranchError):
        repo.delete_branch("release/v1")

    # Force-overwriting protected branch raises ProtectedBranchError
    with pytest.raises(ProtectedBranchError):
        repo.create_branch("release/v1", force=True)

    # Deleting non-protected branch succeeds
    repo.switch_branch("main")
    repo.delete_branch("feature/work")
    assert "feature/work" not in {b["name"] for b in repo.list_branches()}

    # Bridge /api/v1/vcs/status includes manifest_summary and /api/v1/vcs/branches returns 403
    with _running_bridge(tmp_path) as base_url:
        st, status = _post_json(
            base_url,
            "/api/v1/vcs/status",
            {"repo_root": str(repo_dir)},
        )
        assert st == 200
        summary = status["manifest_summary"]
        assert summary["exists"] is True
        assert "custom-lab" in summary["targets"]
        assert summary["protected_branches"] == ["main", "release/*"]
        assert summary["gates"]["max_ir_drop_mv"] == 80.0

        st, del_err = _post_json(
            base_url,
            "/api/v1/vcs/branches",
            {
                "repo_root": str(repo_dir),
                "action": "delete",
                "name": "release/v1",
            },
        )
        assert st == 403
        assert del_err["error_code"] == "VCS_PROTECTED_BRANCH"


@pytest.mark.integration
def test_manifest_save_dry_run_validates_yaml_without_writing_disk(tmp_path: Path) -> None:
    repo_dir = tmp_path / "dry_run_repo"
    repo_dir.mkdir()
    manifest_file = repo_dir / "eprjphys.yaml"

    with _running_bridge(tmp_path) as base_url:
        yaml_text = (
            "schema_version: eprjphys/manifest/v1\n"
            "project:\n"
            "  name: dry-run-board\n"
            "  board: board.epro2\n"
            "gates:\n"
            "  enable_3d_collision: true\n"
            "  strict_3d_models: true\n"
        )
        st, resp = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(repo_dir),
                "mode": "yaml",
                "yaml_text": yaml_text,
                "dry_run": True,
            },
        )
        assert st == 200
        assert resp["ok"] is True
        assert resp["dry_run"] is True
        assert resp["validation_errors"] == []
        assert resp["manifest"]["gates"]["enable_3d_collision"] is True
        assert resp["manifest"]["gates"]["strict_3d_models"] is True
        assert not manifest_file.exists()

        # Invalid YAML returns 400 MANIFEST_INVALID without writing disk
        st_bad, bad_resp = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(repo_dir),
                "mode": "yaml",
                "yaml_text": "not: [valid: yaml",
                "dry_run": True,
            },
        )
        assert st_bad == 400
        assert bad_resp["error_code"] == "MANIFEST_INVALID"
        assert not manifest_file.exists()


def test_waiver_optional_audit_timestamps_round_trip() -> None:
    legacy = WaiverEntry(
        rule_id="PHY_VIA_LOAD",
        scope="VCC_3V3",
        reason="Legacy waiver without timestamps",
        approved_by="human:engineer",
        expires_on="2028-01-30",
    )
    legacy_dict = legacy.to_dict()
    assert "created_at" not in legacy_dict
    assert "updated_at" not in legacy_dict

    audited = WaiverEntry(
        rule_id="COLLISION3D_INTERSECTION",
        scope="U1,C4",
        reason="Housing clearance verified",
        approved_by="human:lead",
        expires_on="2028-02-15",
        created_at="2026-12-01T10:00:00Z",
        updated_at="2026-12-30T14:22:00Z",
    )
    audited_dict = audited.to_dict()
    assert audited_dict["created_at"] == "2026-12-01T10:00:00Z"
    assert audited_dict["updated_at"] == "2026-12-30T14:22:00Z"

    manifest = _build_full_manifest()
    manifest.waivers = [legacy, audited]
    assert validate_manifest(manifest) == []

    dumped = dump_manifest_yaml(manifest)
    parsed = parse_manifest_dict(yaml.safe_load(dumped))
    assert validate_manifest(parsed) == []
    assert len(parsed.waivers) == 2
    assert parsed.waivers[0].created_at is None
    assert parsed.waivers[0].updated_at is None
    assert parsed.waivers[1].created_at == "2026-12-01T10:00:00Z"
    assert parsed.waivers[1].updated_at == "2026-12-30T14:22:00Z"


@pytest.mark.integration
def test_manifest_bridge_rejects_unanchored_roots_and_direct_metadata_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspaces_dir = tmp_path / ".eprjphys" / "workspaces"
    workspaces_dir.mkdir(parents=True)
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(workspaces_dir))

    inside_repo = workspaces_dir / "authorized_repo"
    inside_repo.mkdir()
    inside_git = inside_repo / ".git"
    inside_git.mkdir()
    inside_meta = inside_repo / ".eprjphys"
    inside_meta.mkdir()

    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    canary_marker = "CANARY_OUTSIDE_SECRET_99182"
    (outside_dir / "canary.yml").write_text(f"secret: {canary_marker}\n", encoding="utf-8")
    outside_board = outside_dir / "board.epro2"
    outside_board.write_text("dummy", encoding="utf-8")

    outside_git_dir = tmp_path / "outside_repo" / ".git"
    outside_git_dir.mkdir(parents=True)
    (outside_git_dir / "existing.yaml").write_text(f"secret: {canary_marker}\n", encoding="utf-8")

    manifest_payload = {
        "schema_version": "eprjphys/manifest/v1",
        "project": {"name": "canary-write", "board": "board.epro2"},
    }

    with _running_bridge(tmp_path) as base_url:
        # 1. Starter-manifest read with no paths still succeeds
        st_empty, empty_resp = _post_json(base_url, "/api/v1/ci/manifest/read", {})
        assert st_empty == 200
        assert empty_resp["ok"] is True
        assert empty_resp["exists"] is False
        assert empty_resp["path"] is None
        assert "schema_version" in empty_resp["yaml_text"]

        # 2. Authorized repo under ~/.eprjphys/workspaces-style root works
        st_ok, ok_save = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(inside_repo),
                "mode": "structured",
                "manifest": manifest_payload,
            },
        )
        assert st_ok == 200
        assert ok_save["ok"] is True
        assert (inside_repo / "eprjphys.yaml").is_file()

        # 3. Unanchored repo_root read & save -> 400 MANIFEST_INVALID, no leak, no write
        st_read, read_body = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {"repo_root": str(outside_dir), "manifest_path": "canary.yml"},
        )
        assert st_read == 400
        assert read_body["error_code"] == "MANIFEST_INVALID"
        assert canary_marker not in json.dumps(read_body)
        assert str(outside_dir) not in json.dumps(read_body)

        st_write, write_body = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(outside_dir),
                "manifest_path": "created-canary.yaml",
                "mode": "structured",
                "manifest": manifest_payload,
            },
        )
        assert st_write == 400
        assert write_body["error_code"] == "MANIFEST_INVALID"
        assert not (outside_dir / "created-canary.yaml").exists()

        # 4. Unanchored board_path read & save -> 400 MANIFEST_INVALID
        st_board_read, board_read_body = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {"board_path": str(outside_board), "manifest_path": "canary.yml"},
        )
        assert st_board_read == 400
        assert board_read_body["error_code"] == "MANIFEST_INVALID"
        assert canary_marker not in json.dumps(board_read_body)

        st_board_save, board_save_body = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "board_path": str(outside_board),
                "mode": "structured",
                "manifest": manifest_payload,
            },
        )
        assert st_board_save == 400
        assert board_save_body["error_code"] == "MANIFEST_INVALID"
        assert not (outside_dir / "eprjphys.yaml").exists()

        # 5. repo_root pointing directly at .git or .eprjphys (outside & inside workspace) -> 400
        for forbidden_root in (outside_git_dir, inside_git, inside_meta):
            st_meta_read, meta_read_body = _post_json(
                base_url,
                "/api/v1/ci/manifest/read",
                {"repo_root": str(forbidden_root), "manifest_path": "existing.yaml"},
            )
            assert st_meta_read == 400
            assert meta_read_body["error_code"] == "MANIFEST_INVALID"
            assert canary_marker not in json.dumps(meta_read_body)

            st_meta_save, meta_save_body = _post_json(
                base_url,
                "/api/v1/ci/manifest/save",
                {
                    "repo_root": str(forbidden_root),
                    "manifest_path": "injected.yaml",
                    "mode": "structured",
                    "manifest": manifest_payload,
                },
            )
            assert st_meta_save == 400
            assert meta_save_body["error_code"] == "MANIFEST_INVALID"
            assert not (forbidden_root / "injected.yaml").exists()

        # 6. Symlink at repo_root inside workspace resolving outside workspace -> 400
        symlink_repo = workspaces_dir / "symlink_outside_repo"
        can_symlink = True
        try:
            symlink_repo.symlink_to(outside_dir, target_is_directory=True)
        except OSError:
            can_symlink = False
        if can_symlink:
            st_sym_read, sym_read_body = _post_json(
                base_url,
                "/api/v1/ci/manifest/read",
                {"repo_root": str(symlink_repo), "manifest_path": "canary.yml"},
            )
            assert st_sym_read == 400
            assert sym_read_body["error_code"] == "MANIFEST_INVALID"
            assert canary_marker not in json.dumps(sym_read_body)

            st_sym_save, sym_save_body = _post_json(
                base_url,
                "/api/v1/ci/manifest/save",
                {
                    "repo_root": str(symlink_repo),
                    "manifest_path": "symlink-created.yaml",
                    "mode": "structured",
                    "manifest": manifest_payload,
                },
            )
            assert st_sym_save == 400
            assert sym_save_body["error_code"] == "MANIFEST_INVALID"
            assert not (outside_dir / "symlink-created.yaml").exists()


@pytest.mark.integration
def test_manifest_bridge_respects_explicit_allowed_workspace_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspaces_dir = tmp_path / "managed_ws"
    workspaces_dir.mkdir()
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(workspaces_dir))

    custom_allowed = tmp_path / "custom_allowed_repo"
    custom_allowed.mkdir()
    custom_git = custom_allowed / ".git"
    custom_git.mkdir()
    sibling_denied = tmp_path / "sibling_denied_repo"
    sibling_denied.mkdir()

    manifest_payload = {
        "schema_version": "eprjphys/manifest/v1",
        "project": {"name": "custom-allowed", "board": "board.epro2"},
    }

    with _running_bridge(tmp_path, allowed_workspace_roots=[custom_allowed]) as base_url:
        st_ok, saved = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(custom_allowed),
                "mode": "structured",
                "manifest": manifest_payload,
            },
        )
        assert st_ok == 200
        assert saved["ok"] is True
        assert (custom_allowed / "eprjphys.yaml").is_file()

        st_read, read_resp = _post_json(
            base_url,
            "/api/v1/ci/manifest/read",
            {"repo_root": str(custom_allowed)},
        )
        assert st_read == 200
        assert read_resp["exists"] is True

        st_denied, denied_resp = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(sibling_denied),
                "mode": "structured",
                "manifest": manifest_payload,
            },
        )
        assert st_denied == 400
        assert denied_resp["error_code"] == "MANIFEST_INVALID"
        assert not (sibling_denied / "eprjphys.yaml").exists()

        st_git, git_resp = _post_json(
            base_url,
            "/api/v1/ci/manifest/save",
            {
                "repo_root": str(custom_git),
                "manifest_path": "injected.yaml",
                "mode": "structured",
                "manifest": manifest_payload,
            },
        )
        assert st_git == 400
        assert git_resp["error_code"] == "MANIFEST_INVALID"
        assert not (custom_git / "injected.yaml").exists()


