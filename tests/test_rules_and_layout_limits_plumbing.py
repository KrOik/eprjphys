"""Tests for RuleThresholds and LAYOUT_LIMITS plumbing across solvers and HTTP bridge routes."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.layout_limits import (
    LAYOUT_LIMITS,
    LayoutLimitOverride,
    resolve_layout_limits,
    serialize_layout_limits_catalog,
)
from eprjphys.report.rule_catalog import RuleThresholds
from eprjphys.report.summary import grade_current_density, grade_ir_drop, grade_temperature
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.impedance import scan_board_impedance
from eprjphys.solvers.layout_pitfalls import audit_layout
from eprjphys.solvers.via_check import ViaLoadSpec, check_via_currents
from eprjphys.vcs.manifest import default_manifest, save_manifest
from eprjphys.vcs.store import HardwareRepo

if TYPE_CHECKING:
    from collections.abc import Iterator

KICAD_RULES_BOARD = """(kicad_pcb (version 20240108) (generator "eprjphys_rules_plumbing_test")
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
  (net 3 "USB_D+")
  (net 4 "USB_D-")
  (net 5 "CLK_50M")
  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
  (zone (net 2) (net_name "GND") (layer "B.Cu")
    (polygon (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20)))
    (filled_polygon (layer "B.Cu") (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20)))
  )
  (segment (start 2 6) (end 22 6) (width 0.35) (layer "F.Cu") (net 1))
  (segment (start 2 12) (end 22 12) (width 0.20) (layer "F.Cu") (net 3))
  (segment (start 2 12.4) (end 22 12.4) (width 0.20) (layer "F.Cu") (net 4))
  (segment (start 2 15) (end 22 15) (width 0.25) (layer "F.Cu") (net 5))
  (via (at 22 6) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
  (footprint "Test:Reg_SOT23" (layer "F.Cu") (at 2 6 0)
    (property "Reference" "U1")
    (property "Value" "REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Test:Load_0603" (layer "F.Cu") (at 22 6 0)
    (property "Reference" "U2")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 10 15 0)
    (property "Reference" "R1")
    (property "Value" "33R")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 5 "CLK_50M"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()

KICAD_RULES_BOARD_MOVED_R1 = KICAD_RULES_BOARD.replace(
    '(footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 10 15 0)',
    '(footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 11.5 15 0)',
)


@contextmanager
def _running_bridge(tmp_path: Path) -> Iterator[str]:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=tmp_path / "_bridge_cache",
    )
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        finally:
            server.server_close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5.0)


def _post_json(
    base_url: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=payload,
        method="POST",
        headers=req_headers,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=45.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _post_bytes(
    base_url: str,
    path: str,
    raw: bytes,
    *,
    filename: str,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": filename,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=45.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_rule_thresholds_and_layout_limits_catalog_unit() -> None:
    # 1. RuleThresholds accepts both snake_case and camelCase overrides
    t_snake = RuleThresholds.from_overrides(
        {
            "drop_warn_pct": 1.0,
            "drop_error_pct": 2.0,
            "j_warn_a_mm2": 20.0,
            "j_error_a_mm2": 40.0,
            "via_warn_util_pct": 50.0,
            "via_error_util_pct": 75.0,
            "via_target_temp_rise_c": 5.0,
            "temp_warn_c": 45.0,
            "temp_error_c": 65.0,
        }
    )
    assert t_snake.drop_warn_pct == 1.0
    assert t_snake.drop_error_pct == 2.0
    assert t_snake.via_warn_util_ratio == pytest.approx(0.50)
    assert t_snake.via_error_util_ratio == pytest.approx(0.75)

    t_camel = RuleThresholds.from_overrides(
        {"dropWarnPct": 1.5, "jWarnAMm2": 30.0, "tempWarnC": 50.0}
    )
    assert t_camel.drop_warn_pct == 1.5
    assert t_camel.j_warn_a_mm2 == 30.0
    assert t_camel.temp_warn_c == 50.0

    # Grading helpers honor custom thresholds
    assert grade_ir_drop(50.0, 3.3, thresholds=t_snake)[0] == "warn"  # ~1.52%
    assert grade_ir_drop(100.0, 3.3, thresholds=t_snake)[0] == "error"  # ~3.03%
    assert grade_current_density(25.0, thresholds=t_snake) == "warn"
    assert grade_current_density(45.0, thresholds=t_snake) == "error"
    assert grade_temperature(50.0, 10.0, thresholds=t_snake) == "warn"

    # 2. All 32 LAYOUT_LIMITS present in catalog and resolvable with overrides/disable
    catalog = serialize_layout_limits_catalog()
    assert len(catalog) == 32
    assert {item["id"] for item in catalog} == set(LAYOUT_LIMITS.keys())
    default_on = [item for item in catalog if item["default_enabled"] is True]
    default_off = [item for item in catalog if item["default_enabled"] is False]
    assert len(default_on) == 25
    assert len(default_off) == 7
    for item in catalog:
        assert item["title_zh"]
        assert item["category_zh"]
        assert item["enabled"] is item["default_enabled"]

    # Default-OFF rules can be enabled via override catalog plumbing
    catalog_optin = serialize_layout_limits_catalog(
        {"LAY_3W_CROSSTALK_SPACING": {"enabled": True, "value": 2.5}}
    )
    row_3w = next(item for item in catalog_optin if item["id"] == "LAY_3W_CROSSTALK_SPACING")
    assert row_3w["default_enabled"] is False
    assert row_3w["enabled"] is True
    assert row_3w["value"] == pytest.approx(2.5)

    resolved = resolve_layout_limits(
        {
            "LAY_POUR_NECK": LayoutLimitOverride(value=0.8, enabled=True),
            "LAY_PAD_SPOKES": {"value": 3.0, "enabled": False},
        }
    )
    assert resolved["LAY_POUR_NECK"].value == pytest.approx(0.8)
    assert resolved["LAY_POUR_NECK"].enabled is True
    assert resolved["LAY_PAD_SPOKES"].enabled is False
    assert resolved["LAY_PAD_SPOKES"].tripped(1.0) is False


def test_via_check_impedance_and_layout_pitfalls_honor_overrides() -> None:
    rect = ((0.0, 0.0), (20.0, 0.0), (20.0, 15.0), (0.0, 15.0))
    board = BoardGeometry(
        name="override_unit_board",
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6, layer_id=1),
            StackupLayer("Core", 1, "dielectric", 1.5e-3, permittivity=4.5),
            StackupLayer("Bottom Layer", 2, "copper", 35e-6, layer_id=2),
        ],
        nets={
            "VDD_3V3": NetInfo("VDD_3V3", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
            "USB_D+": NetInfo("USB_D+"),
            "USB_D-": NetInfo("USB_D-"),
            "VBUS_EXT": NetInfo("VBUS_EXT", is_power=True),
        },
        polygons=[CopperPolygon("GND", "Bottom Layer", rect)],
        traces=[
            TraceSegment("VDD_3V3", "Top Layer", (1.0, 4.0), (15.0, 4.0), 0.5),
            TraceSegment("USB_D+", "Top Layer", (1.0, 10.0), (18.0, 10.0), 0.2),
            TraceSegment("USB_D-", "Top Layer", (1.0, 10.4), (18.0, 10.4), 0.2),
        ],
        vias=[Via("VDD_3V3", 10.0, 4.0, 0.30, 0.60, "Top Layer", "Bottom Layer")],
        pads=[
            Pad("J1", "1", "VBUS_EXT", "Top Layer", 1.0, 2.0, 1.0, 1.0),
            Pad("J1", "2", "GND", "Top Layer", 1.0, 4.0, 1.0, 1.0),
        ],
        outline=BoardOutline(rect),
    )

    # 1. via_check honors target_temp_rise_c & warn/error utilization ratios
    via_loads = [ViaLoadSpec(via_id="v0", current_a=0.9, drill_mm=0.30)]
    via_report_relaxed = check_via_currents(
        via_loads,
        target_temp_rise_c=20.0,
        warn_utilization_ratio=0.95,
        error_utilization_ratio=1.5,
    )
    via_report_strict = check_via_currents(
        via_loads,
        target_temp_rise_c=2.0,
        warn_utilization_ratio=0.3,
        error_utilization_ratio=0.5,
    )
    assert (
        via_report_strict.assessments[0].utilization
        > via_report_relaxed.assessments[0].utilization
    )
    assert via_report_strict.assessments[0].status.upper() in {"WARNING", "OVERLOAD"}

    # 2. impedance honors dp_target_ohm + dp_override_protocol
    imp_90 = scan_board_impedance(board, dp_target_ohm=90.0, dp_override_protocol=True)
    imp_120 = scan_board_impedance(board, dp_target_ohm=120.0, dp_override_protocol=True)
    if imp_90.diff_pair_checks and imp_120.diff_pair_checks:
        assert imp_90.diff_pair_checks[0].target_z_diff_ohm == pytest.approx(90.0)
        assert imp_120.diff_pair_checks[0].target_z_diff_ohm == pytest.approx(120.0)

    # 3. layout_pitfalls skips disabled triggers
    audit_default = audit_layout(board)
    codes_default = {issue.rule_code for issue in audit_default.findings}
    if codes_default:
        disabled = {code: {"enabled": False} for code in codes_default}
        audit_disabled = audit_layout(board, layout_limit_overrides=disabled)
        assert not (codes_default & {issue.rule_code for issue in audit_disabled.findings})


@pytest.mark.integration
def test_bridge_analyze_demo_board_impedance_and_stitch_honor_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))

    with _running_bridge(tmp_path) as base_url:
        # 1. Demo board with tight rule_overrides must NOT bypass rule_overrides
        st, demo_insp = _post_json(base_url, "/api/v1/inspect", {"sample": "builtin"})
        assert st == 200, demo_insp
        demo_token = demo_insp["board_token"]

        st_base, res_base = _post_json(
            base_url,
            "/api/v1/analyze",
            {"board_token": demo_token, "coupled": True},
        )
        assert st_base == 200, res_base

        st_strict, res_strict = _post_json(
            base_url,
            "/api/v1/analyze",
            {
                "board_token": demo_token,
                "coupled": True,
                "rule_overrides": {
                    "drop_warn_pct": 0.05,
                    "drop_error_pct": 0.1,
                    "j_warn_a_mm2": 1.0,
                    "j_error_a_mm2": 2.0,
                    "via_warn_util_pct": 5.0,
                    "via_error_util_pct": 10.0,
                    "via_target_temp_rise_c": 1.0,
                    "temp_warn_c": 26.0,
                    "temp_error_c": 28.0,
                },
            },
        )
        assert st_strict == 200, res_strict
        # Tight thresholds must produce at least as many error/warning findings or worse severity
        base_summary = res_base.get("summary") or {}
        strict_summary = res_strict.get("summary") or {}
        assert strict_summary != base_summary or (
            res_strict.get("via_check") != res_base.get("via_check")
        )

        # 2. Inspect KiCad board and test /api/v1/impedance overrides
        st, insp = _post_bytes(
            base_url,
            "/api/v1/inspect",
            KICAD_RULES_BOARD.encode("utf-8"),
            filename="rules_board.kicad_pcb",
        )
        assert st == 200, insp
        token = insp["board_token"]

        st_imp1, imp1 = _post_json(
            base_url,
            "/api/v1/impedance",
            {
                "board_token": token,
                "se_target_ohm": 50.0,
                "dp_target_ohm": 90.0,
                "dp_override_protocol": True,
                "tolerance_pct": 10.0,
                "max_skew_ps": 10.0,
            },
        )
        assert st_imp1 == 200, imp1
        st_imp2, imp2 = _post_json(
            base_url,
            "/api/v1/impedance",
            {
                "board_token": token,
                "se_target_ohm": 75.0,
                "dp_target_ohm": 120.0,
                "dp_override_protocol": True,
                "tolerance_pct": 5.0,
                "max_skew_ps": 2.0,
            },
        )
        assert st_imp2 == 200, imp2
        if imp1.get("diff_pairs") and imp2.get("diff_pairs"):
            assert imp1["diff_pairs"][0]["target_zdiff_ohm"] == pytest.approx(90.0)
            assert imp2["diff_pairs"][0]["target_zdiff_ohm"] == pytest.approx(120.0)
        if imp1.get("single_ended") and imp2.get("single_ended"):
            assert imp1["single_ended"][0]["target_z0_ohm"] == pytest.approx(50.0)
            assert imp2["single_ended"][0]["target_z0_ohm"] == pytest.approx(75.0)

        # 3. /api/v1/stitch/plan honors rule_overrides (drill, pad, clearance, hole_clearance)
        st_stitch, stitch = _post_json(
            base_url,
            "/api/v1/stitch/plan",
            {
                "board_token": token,
                "steps": ["ground"],
                "ground_mm": 5.0,
                "rule_overrides": {
                    "min_via_drill_mm": 0.35,
                    "min_via_pad_mm": 0.70,
                    "clearance_mm": 0.20,
                    "hole_clearance_mm": 0.40,
                },
            },
        )
        assert st_stitch == 200, stitch
        eff = stitch.get("effective_rules") or {}
        if eff:
            assert eff.get("hole_clearance_mm", 0.0) >= 0.40 - 1e-6
        for patch in stitch.get("patches", []):
            params = patch.get("params") or {}
            if "drill_mm" in params:
                assert params["drill_mm"] >= 0.35 - 1e-6
            if "pad_mm" in params:
                assert params["pad_mm"] >= 0.70 - 1e-6


@pytest.mark.integration
def test_bridge_ci_run_and_vcs_diff_honor_rule_overrides_and_move_tolerance(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "plumbing_repo"
    repo_dir.mkdir()
    board_path = repo_dir / "board.kicad_pcb"
    board_path.write_text(KICAD_RULES_BOARD, encoding="utf-8")

    repo = HardwareRepo(repo_dir)
    repo.init()
    base_commit = repo.commit(board_path, "Rev 1", author="tester")

    # Move R1 by 1.5 mm in Rev 2
    board_path.write_text(KICAD_RULES_BOARD_MOVED_R1, encoding="utf-8")
    head_commit = repo.commit(board_path, "Rev 2 move R1 by 1.5mm", author="tester")

    mf = default_manifest(board_path="board.kicad_pcb", project_name="plumbing-test")
    mf.rules = {"drop_warn_pct": 1.0, "drop_error_pct": 2.0}
    mf.layout_limits = {"LAY_POUR_NECK": {"value": 0.5, "enabled": True}}
    save_manifest(repo_dir / "eprjphys.yaml", mf)

    with _running_bridge(tmp_path) as base_url:
        # 1. /api/v1/vcs/diff with tight vs relaxed move_tolerance_mm
        st_tight, diff_tight = _post_json(
            base_url,
            "/api/v1/vcs/diff",
            {
                "repo_root": str(repo_dir),
                "base_ref": base_commit["commit_id"],
                "head_ref": head_commit["commit_id"],
                "move_tolerance_mm": 0.05,
                "include_physics": False,
            },
        )
        assert st_tight == 200, diff_tight
        moved_tight = (diff_tight.get("diff") or diff_tight).get("placement_diff", [])

        st_wide, diff_wide = _post_json(
            base_url,
            "/api/v1/vcs/diff",
            {
                "repo_root": str(repo_dir),
                "base_ref": base_commit["commit_id"],
                "head_ref": head_commit["commit_id"],
                "move_tolerance_mm": 5.0,
                "include_physics": False,
            },
        )
        assert st_wide == 200, diff_wide
        moved_wide = (diff_wide.get("diff") or diff_wide).get("placement_diff", [])
        assert len(moved_tight) >= 1
        assert len(moved_wide) == 0

        # 2. /api/v1/ci/run accepts rule_overrides and layout_limits cleanly
        st_ci, ci_res = _post_json(
            base_url,
            "/api/v1/ci/run",
            {
                "repo_root": str(repo_dir),
                "board_path": str(board_path),
                "target": "pr-fast",
                "rule_overrides": {"drop_warn_pct": 0.5, "j_warn_a_mm2": 20.0},
                "layout_limits": {"LAY_PAD_SPOKES": {"value": 2.0, "enabled": False}},
            },
        )
        assert st_ci == 200, ci_res
        assert ci_res.get("ok") is True
