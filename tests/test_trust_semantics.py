"""Tests for backend trust semantics (metric catalog, graded sign-off, provenance, ledger)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters.jlc_eprj3 import LcedaCliStatus
from eprjphys.cli.main import build_parser
from eprjphys.cli.main import main as cli_main
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.vcs import ci_runner
from eprjphys.vcs.ci_runner import run_ci_pipeline
from eprjphys.vcs.manifest import (
    GatesConfig,
    WaiverEntry,
    default_manifest,
    parse_manifest_dict,
    validate_manifest,
)
from eprjphys.vcs.metric_catalog import (
    CATALOG,
    CATALOG_SCHEMA_VERSION,
    catalog_as_dict,
    conditions_hash,
    get_spec,
    quality_direction,
)
from eprjphys.vcs.store import HardwareRepo

REPO_ROOT = Path(__file__).resolve().parent.parent
MINI_2LAYER = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"
MINI_4LAYER = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_4layer.eprj3"


@contextmanager
def _running_bridge(*, cache_dir: Path | None = None) -> Iterator[str]:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        cache_dir=cache_dir,
        quiet=True,
    )
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def _http_json_with_headers(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    raw_bytes: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    req_headers = dict(headers or {})
    body: bytes | None = raw_bytes
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, resp_hdrs, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        resp_hdrs = {k.lower(): v for k, v in err.headers.items()}
        return err.code, resp_hdrs, json.loads(err.read().decode("utf-8"))


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    raw_bytes: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    st, _, body = _http_json_with_headers(
        url, method=method, payload=payload, raw_bytes=raw_bytes, headers=headers
    )
    return st, body


def _make_connected_kicad_pcb_bytes() -> bytes:
    """Minimal valid 2-layer KiCad PCB with a connected +3V3 power rail."""
    text = """(kicad_pcb (version 20240108) (generator "eprjphys-test")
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
  )
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 25 10)
    (property "Reference" "U2")
    (property "Value" "MCU")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "+3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (segment (start 5 10) (end 25 10) (width 1.0) (layer "F.Cu") (net 1))
  (zone (net 2) (net_name "GND") (layer "B.Cu") (uuid "z_gnd")
    (filled_polygon (layer "B.Cu")
      (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19))
    )
  )
)
"""
    return text.encode("utf-8")


def _fake_unavailable_drc() -> LcedaCliStatus:
    return LcedaCliStatus(
        available=False,
        executable="lceda-pro",
        version_text=None,
        meets_minimum=False,
        note="not_found_on_path",
    )


# ---------------------------------------------------------------------------
# 1. Metric catalog & polarity semantics
# ---------------------------------------------------------------------------


def test_metric_catalog_neutral_counts_and_polarity() -> None:
    # Component / net / change counts are neutral: +1 must NEVER be degraded
    for count_key in (
        "component_count",
        "components",
        "net_count",
        "nets",
        "copper_layers",
        "total_changes",
        "total_ecn_changes",
        "rails_scanned",
    ):
        spec = get_spec(count_key)
        assert spec is not None, f"Missing neutral spec for {count_key}"
        assert spec.polarity == "neutral"
        assert quality_direction(count_key, +1) == "neutral"
        assert quality_direction(count_key, -1) == "neutral"

    # Lower-is-better physics metrics
    assert quality_direction("worst_ir_drop_mv", -2.5) == "improved"
    assert quality_direction("worst_ir_drop_mv", +2.5) == "degraded"
    assert quality_direction("worst_ir_drop_mv", 0.0) == "neutral"
    assert quality_direction("worst_ir_drop_mv", 0.0001) == "neutral"  # rounds to 0 at 3 digits

    # Higher-is-better metric
    assert quality_direction("min_voltage_v", +0.05) == "improved"
    assert quality_direction("min_voltage_v", -0.05) == "degraded"

    # Unknown / invalid inputs stay neutral
    assert quality_direction("unknown_future_metric", +99) == "neutral"
    assert quality_direction("worst_ir_drop_mv", None) == "neutral"
    assert quality_direction("worst_ir_drop_mv", float("nan")) == "neutral"
    assert quality_direction("worst_ir_drop_mv", True) == "neutral"


def test_metric_catalog_separates_temp_rise_delta_and_absolute_tmax() -> None:
    dt = CATALOG["worst_temp_rise_c"]
    assert dt.kind == "delta"
    assert dt.unit == "K"
    assert dt.label_zh == "最大温升 ΔT"
    assert dt.polarity == "lower_better"

    tmax = CATALOG["peak_temp_c"]
    assert tmax.kind == "absolute"
    assert tmax.unit == "°C"
    assert tmax.label_zh == "Tmax"

    worst_tmax = CATALOG["worst_peak_temp_c"]
    assert worst_tmax.kind == "absolute"
    assert worst_tmax.unit == "°C"
    assert worst_tmax.label_zh == "Tmax"


def test_metric_catalog_json_and_conditions_hash() -> None:
    payload = catalog_as_dict()
    assert payload["schema_version"] == CATALOG_SCHEMA_VERSION
    assert "worst_ir_drop_mv" in payload["metrics"]
    assert payload["metrics"]["component_count"]["polarity"] == "neutral"
    assert payload["aliases"]["component_count"] == "components"
    # Must be strictly JSON-serializable
    roundtripped = json.loads(json.dumps(payload))
    assert len(roundtripped["metrics"]) == len(CATALOG)

    h1 = conditions_hash({"current_a": 2.0, "voltage_v": 3.3, "optional": None})
    h2 = conditions_hash({"voltage_v": 3.3000001, "current_a": 2.0})
    h3 = conditions_hash({"current_a": 3.0, "voltage_v": 3.3})
    assert len(h1) == 16
    assert h1 == h2
    assert h1 != h3


def test_metric_catalog_condition_sensitive_and_diff_geometry_specs() -> None:
    payload = catalog_as_dict()
    metrics = payload["metrics"]

    # Every metric exposes condition_sensitive as a bool in to_dict() / catalog payload
    for key, spec in CATALOG.items():
        d = spec.to_dict()
        assert "condition_sensitive" in d
        assert isinstance(d["condition_sensitive"], bool)
        assert metrics[key]["condition_sensitive"] is spec.condition_sensitive

    # Physics / electrical / thermal / SI / PDN / impedance / return-path metrics -> True
    for phys_key in (
        "worst_ir_drop_mv",
        "max_drop_mv",
        "worst_temp_rise_c",
        "peak_temp_c",
        "pdn_worst_z_margin_db",
        "impedance_violations",
        "return_path_crossings",
        "return_path_delta",
        "worst_lane_insertion_loss_db",
        "error_rails",
    ):
        spec = get_spec(phys_key)
        assert spec is not None
        assert spec.condition_sensitive is True, f"{phys_key} should be condition_sensitive"

    # Structural / count / ECN / audit / diff-geometry metrics -> False
    for struct_key in (
        "components",
        "component_count",
        "copper_layers",
        "critical_ecn",
        "native_drc_errors",
        "floating_nets_count",
        "diff_geometry_blocking",
        "diff_geometry_errors",
        "diff_geometry_warnings",
    ):
        spec = get_spec(struct_key)
        assert spec is not None
        assert spec.condition_sensitive is False, f"{struct_key} should not be condition_sensitive"

    # diff_geometry_* definitions
    expected_diff_geom = {
        "diff_geometry_blocking": "差分几何阻断",
        "diff_geometry_errors": "差分几何错误",
        "diff_geometry_warnings": "差分几何警告",
    }
    for key, label_zh in expected_diff_geom.items():
        spec = get_spec(key)
        assert spec is not None
        assert spec.label_zh == label_zh
        assert spec.polarity == "lower_better"
        assert spec.condition_sensitive is False
        assert spec.digits == 0
        assert metrics[key]["label_zh"] == label_zh
        assert metrics[key]["polarity"] == "lower_better"
        assert metrics[key]["condition_sensitive"] is False

    # return_path_delta keeps clear delta + lower_better semantics
    rp_delta = get_spec("return_path_delta")
    assert rp_delta is not None
    assert rp_delta.label_zh == "回流跨分割变化"
    assert rp_delta.polarity == "lower_better"
    assert rp_delta.kind == "delta"
    assert rp_delta.condition_sensitive is True


# ---------------------------------------------------------------------------
# 2. CI runner graded sign-off, stage requiredness, finding blocking, CLI flag
# ---------------------------------------------------------------------------


def test_ci_s5_skipped_gives_conditional_and_require_full_signoff_exits_1(
    connected_mini: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ci_runner, "inspect_lceda_cli", _fake_unavailable_drc)

    # Supply base_board so S0-S4 all execute cleanly and only optional S5 is skipped
    res = run_ci_pipeline(
        connected_mini,
        target="tapeout-signoff",
        base_board=connected_mini,
    )
    assert res["exit_code"] == 0  # backward compatible default
    assert res["status"] in {"pass", "warn"}

    stages = {s["name"]: s for s in res["stages"]}
    assert stages["integrity"]["required"] is True
    assert stages["bom_netlist"]["required"] is True
    assert stages["semantic_diff"]["required"] is True
    assert stages["physics"]["required"] is True
    assert stages["constraints"]["required"] is True
    assert stages["native_drc"]["required"] is False
    assert stages["native_drc"]["status"] == "skipped"
    assert stages["native_drc"]["executed"] is False

    signoff = res["signoff"]
    assert signoff["level"] in {"conditional", "warn"}
    assert signoff["stages_executed"] == 5
    assert signoff["stages_total"] == 6
    assert signoff["optional_skipped"] == ["S5:native_drc"]
    assert signoff["required_skipped"] == []
    assert signoff["waived_count"] == 0
    assert signoff["blocking_policy"] == "severity>=error"

    # With require_full_signoff=True, conditional signoff promotes exit_code to 1
    res_strict = run_ci_pipeline(
        connected_mini,
        target="tapeout-signoff",
        base_board=connected_mini,
        require_full_signoff=True,
    )
    assert res_strict["signoff"]["level"] in {"conditional", "warn"}
    assert res_strict["exit_code"] == 1

    # CLI wiring: --require-full-signoff off by default, exits 1 when enabled
    parser = build_parser()
    parsed_default = parser.parse_args(["ci", "run", str(connected_mini)])
    assert parsed_default.require_full_signoff is False
    parsed_strict = parser.parse_args(
        ["ci", "run", str(connected_mini), "--require-full-signoff"]
    )
    assert parsed_strict.require_full_signoff is True

    rc_default = cli_main(
        [
            "ci",
            "run",
            str(connected_mini),
            "--target",
            "tapeout-signoff",
            "--base",
            str(connected_mini),
        ]
    )
    rc_strict = cli_main(
        [
            "ci",
            "run",
            str(connected_mini),
            "--target",
            "tapeout-signoff",
            "--base",
            str(connected_mini),
            "--require-full-signoff",
        ]
    )
    assert rc_default == 0
    assert rc_strict == 1


def test_ci_required_stage_skipped_gives_fail_and_manifest_override(
    connected_mini: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ci_runner, "inspect_lceda_cli", _fake_unavailable_drc)

    # Case A: default required stage S2:semantic_diff skipped (no base_board)
    res_no_base = run_ci_pipeline(connected_mini, target="physics-full")
    assert res_no_base["exit_code"] == 0  # existing exit code unchanged
    assert res_no_base["signoff"]["level"] == "fail"
    assert res_no_base["signoff"]["required_skipped"] == ["S2:semantic_diff"]
    assert res_no_base["signoff"]["optional_skipped"] == []

    # Case B: manifest gates.required_stages makes S5:native_drc required
    manifest = parse_manifest_dict(
        {
            "schema_version": "eprjphys/manifest/v1",
            "project": {"name": "strict-drc", "board": "mini_2layer.epro2"},
            "gates": {
                "required_stages": [
                    "integrity",
                    "bom_netlist",
                    "semantic_diff",
                    "physics",
                    "constraints",
                    "S5:native_drc",
                ]
            },
        }
    )
    assert validate_manifest(manifest) == []
    res_s5_req = run_ci_pipeline(
        connected_mini,
        manifest=manifest,
        target="tapeout-signoff",
        base_board=connected_mini,
    )
    stages = {s["name"]: s for s in res_s5_req["stages"]}
    assert stages["native_drc"]["required"] is True
    assert res_s5_req["signoff"]["level"] == "fail"
    assert res_s5_req["signoff"]["required_skipped"] == ["S5:native_drc"]
    assert res_s5_req["signoff"]["optional_skipped"] == []
    assert res_s5_req["exit_code"] == 0  # backward-compatible unless --require-full-signoff

    # Invalid required_stages entry is caught by validate_manifest
    bad_manifest = default_manifest()
    bad_manifest.gates.required_stages = ["integrity", "nonexistent_stage"]
    errs = validate_manifest(bad_manifest)
    assert any("gates.required_stages" in e for e in errs)


def test_ci_waiver_only_pass_gives_waived_and_finding_blocks_signoff(
    connected_mini: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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

    # Without waivers -> fail, and every error finding has blocks_signoff=True
    res_fail = run_ci_pipeline(
        connected_mini,
        manifest=manifest,
        target="tapeout-signoff",
        base_board=connected_mini,
        now_date="2026-06-01",
    )
    assert res_fail["exit_code"] == 1
    assert res_fail["signoff"]["level"] == "fail"
    assert res_fail["signoff"]["blocking_count"] >= 3
    for f in res_fail["findings"]:
        if f["severity"] == "error":
            assert f["blocks_signoff"] is True
            assert f["blocking_reason"] == "severity_error"
        else:
            assert f["blocks_signoff"] is False
            assert f["blocking_reason"] == "severity_below_error"

    # With active waivers covering all error findings -> signoff.level == "waived", exit 0
    manifest.waivers = [
        WaiverEntry(
            rule_id="GATE_IR_DROP_REGRESSION_*",
            scope="net:VDD_3V3",
            reason="Bringup waiver",
            approved_by="hw-lead",
            expires_on="2026-12-31",
        ),
        WaiverEntry(
            rule_id="GATE_RETURN_SPLIT_INCREASE",
            scope="*",
            reason="RevA prototype",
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
    assert res_waived["signoff"]["level"] == "waived"
    assert res_waived["signoff"]["waived_count"] == 3
    assert res_waived["signoff"]["blocking_count"] == 0
    assert all(f["blocks_signoff"] is False for f in res_waived["waived_findings"])
    assert all(f["blocking_reason"] == "waived" for f in res_waived["waived_findings"])

    # Waived run with skipped S5 still exits 1 when require_full_signoff=True
    monkeypatch.setattr(ci_runner, "inspect_lceda_cli", _fake_unavailable_drc)
    res_waived_s5_default = run_ci_pipeline(
        connected_mini,
        manifest=manifest,
        target="tapeout-signoff",
        base_board=connected_mini,
        now_date="2026-06-01",
    )
    assert res_waived_s5_default["signoff"]["level"] == "waived"
    assert res_waived_s5_default["signoff"]["optional_skipped"] == ["S5:native_drc"]
    assert res_waived_s5_default["exit_code"] == 0

    res_waived_s5_strict = run_ci_pipeline(
        connected_mini,
        manifest=manifest,
        target="tapeout-signoff",
        base_board=connected_mini,
        now_date="2026-06-01",
        require_full_signoff=True,
    )
    assert res_waived_s5_strict["signoff"]["level"] == "waived"
    assert res_waived_s5_strict["exit_code"] == 1
    assert res_waived_s5_strict["signoff"]["exit_promoted"] is True


def test_ci_full_signoff_when_all_stages_execute_cleanly(connected_mini: Path) -> None:
    res = run_ci_pipeline(connected_mini, target="physics-full", base_board=connected_mini)
    assert res["exit_code"] == 0
    assert res["signoff"]["level"] == "full"
    assert [s["name"] for s in res["stages"]] == ["semantic_diff", "physics", "constraints"]
    assert res["signoff"]["stages_executed"] == res["signoff"]["stages_total"] == 3
    assert res["metrics"]["rails_scanned"] == 1
    assert res["metrics"]["rails_skipped"] == 0
    assert res["signoff"]["optional_skipped"] == []
    assert res["signoff"]["required_skipped"] == []


# ---------------------------------------------------------------------------
# 3. HTTP bridge provenance (solved -> cache_memory -> cache_disk) & catalog
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_bridge_metrics_catalog_and_analyze_provenance_cache_lifecycle(tmp_path: Path) -> None:
    cache_dir = tmp_path / "solver_cache"
    pcb_bytes = _make_connected_kicad_pcb_bytes()

    with _running_bridge(cache_dir=cache_dir) as base_url:
        # GET /api/v1/metrics/catalog
        st_cat, cat = _http_json(f"{base_url}/api/v1/metrics/catalog")
        assert st_cat == 200
        assert cat["ok"] is True
        assert cat["schema_version"] == CATALOG_SCHEMA_VERSION
        assert cat["metrics"]["worst_temp_rise_c"]["unit"] == "K"
        assert cat["metrics"]["worst_temp_rise_c"]["kind"] == "delta"
        assert cat["metrics"]["worst_temp_rise_c"]["condition_sensitive"] is True
        assert cat["metrics"]["component_count"]["polarity"] == "neutral"
        assert cat["metrics"]["component_count"]["condition_sensitive"] is False
        assert cat["metrics"]["diff_geometry_errors"]["label_zh"] == "差分几何错误"

        # Inspect board
        st_i, insp = _http_json(
            f"{base_url}/api/v1/inspect",
            method="POST",
            raw_bytes=pcb_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "connected.kicad_pcb",
            },
        )
        assert st_i == 200
        token = insp["board_token"]

        req_body = {
            "board_token": token,
            "net": "+3V3",
            "source_refs": ["U1"],
            "sink_refs": ["U2"],
            "voltage_v": 3.3,
            "current_a": 2.0,
            "ambient_temp_c": 25.0,
            "dx_mm": 0.5,
            "coupled": False,
            "skip_return_path": True,
            "include_timing": True,
        }

        # First call -> freshly solved
        st_1, hdrs_1, resp_1 = _http_json_with_headers(
            f"{base_url}/api/v1/analyze", method="POST", payload=req_body
        )
        assert st_1 == 200
        assert "X-EprjPhys-Computed-At" in hdrs_1.get("access-control-expose-headers", "")
        assert hdrs_1.get("x-eprjphys-computed-at") == resp_1["provenance"]["computed_at"]
        prov_1 = resp_1["provenance"]
        assert prov_1["scope"] == "net"
        assert prov_1["net"] == "+3V3"
        assert prov_1["source"] == "solved"
        assert prov_1["revision"]["kind"] == "working"
        assert prov_1["conditions"]["current_a"] == 2.0
        assert prov_1["conditions"]["voltage_v"] == 3.3
        assert prov_1["conditions"]["ambient_c"] == 25.0
        assert prov_1["conditions"]["dx_mm"] == 0.5
        assert prov_1["conditions"]["coupled"] is False
        assert len(prov_1["conditions_hash"]) == 16
        assert prov_1["geometry_hash"] == resp_1["geometry_hash"]
        assert prov_1["computed_at"]

        # Repeat call -> cache_memory hit, same computed_at & conditions_hash
        st_2, resp_2 = _http_json(f"{base_url}/api/v1/analyze", method="POST", payload=req_body)
        assert st_2 == 200
        prov_2 = resp_2["provenance"]
        assert prov_2["source"] == "cache_memory"
        assert prov_2["computed_at"] == prov_1["computed_at"]
        assert prov_2["conditions_hash"] == prov_1["conditions_hash"]

        # Without include_timing, provenance.computed_at is omitted for R1==R2 determinism
        # while the timestamp remains readable via CORS-exposed X-EprjPhys-Computed-At
        req_det = {k: v for k, v in req_body.items() if k != "include_timing"}
        st_det, hdrs_det, resp_det = _http_json_with_headers(
            f"{base_url}/api/v1/analyze", method="POST", payload=req_det
        )
        assert st_det == 200
        assert resp_det["provenance"]["computed_at"] is None
        assert hdrs_det.get("x-eprjphys-computed-at") == prov_1["computed_at"]
        assert "X-EprjPhys-Computed-At" in hdrs_det.get("access-control-expose-headers", "")

        # Changing a condition changes conditions_hash and solves fresh
        req_changed = dict(req_body, current_a=3.5)
        st_3, resp_3 = _http_json(
            f"{base_url}/api/v1/analyze", method="POST", payload=req_changed
        )
        assert st_3 == 200
        assert resp_3["provenance"]["source"] == "solved"
        assert resp_3["provenance"]["conditions_hash"] != prov_1["conditions_hash"]

    # New bridge server sharing disk cache_dir -> cache_disk hit
    with _running_bridge(cache_dir=cache_dir) as base_url_2:
        st_i2, insp2 = _http_json(
            f"{base_url_2}/api/v1/inspect",
            method="POST",
            raw_bytes=pcb_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "connected.kicad_pcb",
            },
        )
        assert st_i2 == 200
        st_d, resp_d = _http_json(
            f"{base_url_2}/api/v1/analyze",
            method="POST",
            payload={**req_body, "board_token": insp2["board_token"]},
        )
        assert st_d == 200
        assert resp_d["provenance"]["source"] == "cache_disk"
        assert resp_d["provenance"]["computed_at"] == prov_1["computed_at"]


@pytest.mark.integration
def test_bridge_ci_diff_and_visual_diff_provenance(
    connected_mini: Path,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci_runner, "inspect_lceda_cli", _fake_unavailable_drc)

    repo_root = tmp_path / "hw_repo"
    repo_root.mkdir()
    board_copy = repo_root / "mini_2layer.epro2"
    board_copy.write_bytes(connected_mini.read_bytes())

    repo = HardwareRepo(repo_root)
    repo.init()
    commit_rec = repo.commit(board_copy, message="rev1", author="tester")
    commit_id = commit_rec["commit_id"]

    with _running_bridge() as base_url:
        # POST /api/v1/ci/run
        st_ci, ci_resp = _http_json(
            f"{base_url}/api/v1/ci/run",
            method="POST",
            payload={
                "repo_root": str(repo_root),
                "board_path": "mini_2layer.epro2",
                "target": "tapeout-signoff",
                "base_ref": commit_id,
                "commit_id": commit_id,
            },
        )
        assert st_ci == 200
        assert ci_resp["ok"] is True
        assert ci_resp["report"]["signoff"]["level"] in {"conditional", "warn"}
        ci_prov = ci_resp["provenance"]
        assert ci_prov["scope"] == "board"
        assert ci_prov["net"] is None
        assert ci_prov["source"] == "solved"
        assert ci_prov["revision"]["kind"] == "commit"
        assert ci_prov["revision"]["sha"] == commit_id
        assert len(ci_prov["conditions_hash"]) == 16
        assert ci_prov["geometry_hash"] == ci_resp["report"]["source_sha256"]

        # POST /api/v1/vcs/diff
        st_diff, diff_resp = _http_json(
            f"{base_url}/api/v1/vcs/diff",
            method="POST",
            payload={
                "repo_root": str(repo_root),
                "base_ref": commit_id,
                "head_path": "mini_2layer.epro2",
            },
        )
        assert st_diff == 200
        d_prov = diff_resp["provenance"]
        assert d_prov["scope"] == "board"
        assert d_prov["source"] == "solved"
        assert d_prov["revision"]["kind"] == "working"
        assert d_prov["revision"]["sha"] == commit_id
        assert d_prov["revision"]["dirty"] is False
        assert d_prov["geometry_hash"]

        # POST /api/v1/vcs/visual-diff
        st_vdiff, vdiff_resp = _http_json(
            f"{base_url}/api/v1/vcs/visual-diff",
            method="POST",
            payload={
                "repo_root": str(repo_root),
                "base_ref": commit_id,
                "head_ref": commit_id,
                "return_html": False,
            },
        )
        assert st_vdiff == 200
        v_prov = vdiff_resp["provenance"]
        assert v_prov["scope"] == "board"
        assert v_prov["source"] == "solved"
        assert v_prov["revision"]["kind"] == "commit"
        assert v_prov["revision"]["sha"] == commit_id
        assert v_prov["revision"]["dirty"] is False

    # Confirm CI run appended a ledger row carrying scope + conditions_hash
    ledger = repo.read_ledger()
    assert len(ledger) == 1
    assert ledger[0]["scope"] == "board"
    assert len(ledger[0]["conditions_hash"]) == 16


# ---------------------------------------------------------------------------
# 4. Ledger backward compatibility (old rows without scope / conditions_hash)
# ---------------------------------------------------------------------------


def test_store_ledger_old_rows_backward_compatible_and_new_fields(tmp_path: Path) -> None:
    repo = HardwareRepo(tmp_path / "legacy_repo")
    repo.init()

    # Write a legacy ledger row directly without scope or conditions_hash
    legacy_row = {
        "timestamp_utc": "2026-01-01T00:00:00+00:00",
        "branch": "main",
        "commit_id": "aaaa1111bbbb2222",
        "target": "physics-full",
        "status": "pass",
        "exit_code": 0,
        "metrics": {"worst_ir_drop_mv": 14.2, "components": 4},
    }
    repo.ledger_file.write_text(json.dumps(legacy_row) + "\n", encoding="utf-8")

    # Append a new row with explicit scope & conditions_hash
    h = conditions_hash({"dx_mm": 0.5, "coupled": True})
    written = repo.append_ledger(
        {
            "commit_id": "cccc3333dddd4444",
            "target": "physics-full",
            "status": "pass",
            "exit_code": 0,
            "scope": "net",
            "conditions_hash": h,
            "metrics": {"worst_ir_drop_mv": 12.1, "components": 5},
        }
    )
    assert written["scope"] == "net"
    assert written["conditions_hash"] == h

    # Append a new row omitting scope & conditions_hash -> defaults populated
    written_default = repo.append_ledger({"metrics": {"worst_ir_drop_mv": 11.8}})
    assert written_default["scope"] == "board"
    assert written_default["conditions_hash"] is None

    rows = repo.read_ledger()
    assert len(rows) == 3
    # Old row still loads with safe defaults
    assert rows[0]["commit_id"] == "aaaa1111bbbb2222"
    assert rows[0]["metrics"]["worst_ir_drop_mv"] == 14.2
    assert rows[0]["scope"] == "board"
    assert rows[0]["conditions_hash"] is None
    # Explicit row preserved
    assert rows[1]["scope"] == "net"
    assert rows[1]["conditions_hash"] == h
    # Defaulted row preserved
    assert rows[2]["scope"] == "board"
    assert rows[2]["conditions_hash"] is None
