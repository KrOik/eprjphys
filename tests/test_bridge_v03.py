"""V0.3 HTTP bridge tests: /api/v1/impedance, KiCad + parse_warnings, widen_trace & what-if."""

from __future__ import annotations

import base64
import copy
import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import pytest

from eprjphys.server.http_bridge import CACHE_SCHEMA_VERSION, BridgeServer

pytestmark = pytest.mark.integration

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def _serve(server: BridgeServer) -> Iterator[tuple[BridgeServer, str]]:
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        finally:
            server.server_close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        yield server, f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5.0)


def _http(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=20.0) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        return err.code, hdrs, err.read()


def _post_json(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    status, _, raw = _http(
        url,
        method="POST",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    return status, json.loads(raw.decode("utf-8"))


# 4-layer KiCad PCB containing:
# - VCC_3V3 narrow bottleneck trace on F.Cu (0.3 mm x 16 mm) between U1 and U2 -> widen_trace
# - CLK_100M single-ended high-speed net on F.Cu (microstrip)
# - USB_DP / USB_DM differential pair on F.Cu (edge-coupled with deliberate skew on USB_DM)
# - Unfilled GND zone on B.Cu -> triggers real parse_warnings entry
KICAD_V03_BOARD = """(kicad_pcb (version 20240108) (generator "eprjphys_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (1 "In1.Cu" power)
    (2 "In2.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "prepreg") (thickness 0.2) (epsilon_r 4.2))
      (layer "In1.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 2" (type "core") (thickness 1.06) (epsilon_r 4.5))
      (layer "In2.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 3" (type "prepreg") (thickness 0.2) (epsilon_r 4.2))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VCC_3V3")
  (net 2 "GND")
  (net 3 "CLK_100M")
  (net 4 "USB_DP")
  (net 5 "USB_DM")

  (footprint "Test:Pad_1x1" (layer "F.Cu") (at 2 5)
    (property "Reference" "U1")
    (property "Value" "REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VCC_3V3"))
  )
  (footprint "Test:Pad_1x1" (layer "F.Cu") (at 18 5)
    (property "Reference" "U2")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VCC_3V3"))
  )

  (segment (start 2 5) (end 18 5) (width 0.3) (layer "F.Cu") (net 1))
  (segment (start 2 10) (end 24 10) (width 0.35) (layer "F.Cu") (net 3))
  (segment (start 2 14) (end 20 14) (width 0.2) (layer "F.Cu") (net 4))
  (segment (start 2 14.35) (end 24 14.35) (width 0.2) (layer "F.Cu") (net 5))

  (zone (net 2) (net_name "GND") (layer "In1.Cu") (uuid "zone-gnd-in1")
    (polygon (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5) (xy 0.5 19.5)))
    (filled_polygon (layer "In1.Cu")
      (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5) (xy 0.5 19.5)))
  )
  (zone (net 2) (net_name "GND") (layer "B.Cu") (uuid "zone-gnd-unfilled")
    (polygon (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5) (xy 0.5 19.5)))
  )

  (gr_line (start 0 0) (end 30 0) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 30 0) (end 30 20) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 30 20) (end 0 20) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 0 20) (end 0 0) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
)
"""

SE_EXPECTED_KEYS = {
    "net",
    "layer",
    "topology",
    "width_mm",
    "dielectric_h_mm",
    "copper_thickness_um",
    "er",
    "z0_ohm",
    "target_z0_ohm",
    "deviation_pct",
    "eps_eff",
    "length_mm",
    "delay_ps",
    "passed",
    "max_step_ohm",
    "worst_point_mm",
    "worst_point_mil",
    "note",
}

DP_EXPECTED_KEYS = {
    "pair_name",
    "pos_net",
    "neg_net",
    "layer",
    "topology",
    "width_mm",
    "gap_mm",
    "z_even_ohm",
    "z_odd_ohm",
    "z_diff_ohm",
    "target_z_diff_ohm",
    "deviation_pct",
    "pos_length_mm",
    "neg_length_mm",
    "length_skew_mm",
    "delay_skew_ps",
    "max_skew_ps",
    "coupled_ratio",
    "passed",
    "worst_point_mm",
    "worst_point_mil",
    "note",
}


def test_kicad_inspect_and_parse_warnings() -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        raw_bytes = KICAD_V03_BOARD.encode("utf-8")

        # 1. Binary upload (.kicad_pcb)
        st, _, body = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=raw_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "demo_v03.kicad_pcb",
            },
        )
        assert st == 200, body.decode("utf-8", errors="replace")
        insp = json.loads(body.decode("utf-8"))
        assert insp["ok"] is True
        assert insp["filename"] == "demo_v03.kicad_pcb"
        assert insp["board_summary"]["layers"] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
        assert isinstance(insp["parse_warnings"], list)
        assert len(insp["parse_warnings"]) >= 1
        assert any("unfilled" in w.lower() for w in insp["parse_warnings"])

        # 2. JSON base64 upload hits the board cache and preserves parse_warnings
        st_b64, insp_b64 = _post_json(
            f"{base_url}/api/v1/inspect",
            {
                "filename": "demo_v03.kicad_pcb",
                "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
            },
        )
        assert st_b64 == 200
        assert insp_b64["cache_hit"] is True
        assert insp_b64["board_token"] == insp["board_token"]
        assert insp_b64["parse_warnings"] == insp["parse_warnings"]

        # 3. Invalid KiCad payload -> 400 INVALID_FILE
        st_bad, bad = _post_json(
            f"{base_url}/api/v1/inspect",
            {
                "filename": "broken.kicad_pcb",
                "content_base64": base64.b64encode(b"(kicad_sch (version 1))").decode("ascii"),
            },
        )
        assert st_bad == 400
        assert bad["ok"] is False
        assert bad["error_code"] == "INVALID_FILE"


def test_impedance_endpoint_alias_caching_and_validation() -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st, _, body = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=KICAD_V03_BOARD.encode("utf-8"),
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "si_board.kicad_pcb",
            },
        )
        assert st == 200
        token = json.loads(body.decode("utf-8"))["board_token"]

        # First call -> computed (cache miss)
        st1, res1 = _post_json(f"{base_url}/api/v1/impedance", {"board_token": token})
        assert st1 == 200, res1
        assert res1["ok"] is True
        assert res1["board_name"] == "si_board"
        assert res1["cache_hit"] is False
        assert res1["scanned_nets_count"] == 3  # CLK_100M, USB_DP, USB_DM
        assert res1["stackup_inferred_er"] > 4.0
        assert isinstance(res1["passed"], bool)
        assert isinstance(res1["violations_count"], int)
        assert len(res1["single_ended_checks"]) == 3
        assert len(res1["diff_pair_checks"]) == 1

        for row in res1["single_ended_checks"]:
            assert SE_EXPECTED_KEYS.issubset(row.keys())
            assert len(row["worst_point_mm"]) == 2
            assert len(row["worst_point_mil"]) == 2
            assert len(row["zoom_box_mil"]) == 4

        dp0 = res1["diff_pair_checks"][0]
        assert DP_EXPECTED_KEYS.issubset(dp0.keys())
        assert dp0["pos_net"] == "USB_DP"
        assert dp0["neg_net"] == "USB_DM"
        assert dp0["target_z_diff_ohm"] == 90.0
        assert dp0["length_skew_mm"] > 3.0
        assert dp0["delay_skew_ps"] > 15.0
        assert dp0["passed"] is False
        assert res1["passed"] is False
        assert res1["violations_count"] >= 1

        # Second call on /api/impedance alias -> memory cache hit, even with smaller top_n
        st2, res2 = _post_json(
            f"{base_url}/api/impedance",
            {"board_token": token, "top_n": 1},
        )
        assert st2 == 200
        assert res2["cache_hit"] is True
        assert len(res2["single_ended_checks"]) == 1
        assert len(res2["diff_pair_checks"]) == 1

        # force_refresh bypasses cache
        st3, res3 = _post_json(
            f"{base_url}/api/v1/impedance",
            {"board_token": token, "force_refresh": True},
        )
        assert st3 == 200
        assert res3["cache_hit"] is False

        # Custom params bypass cache and filter nets / target Z0
        st4, res4 = _post_json(
            f"{base_url}/api/v1/impedance",
            {
                "board_token": token,
                "nets": ["CLK_100M"],
                "default_er": 3.8,
                "se_target_ohm": 75.0,
                "tolerance_pct": 5.0,
                "max_skew_ps": 5.0,
            },
        )
        assert st4 == 200
        assert res4["cache_hit"] is False
        assert res4["scanned_nets_count"] == 1
        assert [c["net"] for c in res4["single_ended_checks"]] == ["CLK_100M"]
        assert res4["single_ended_checks"][0]["target_z0_ohm"] == 75.0
        assert res4["diff_pair_checks"] == []

        # Cache clear also evicts impedance cache
        st_clr, clr = _post_json(f"{base_url}/api/v1/cache/clear", {"board_token": token})
        assert st_clr == 200
        assert clr["cleared_impedance"] >= 1

        # Validation errors -> 400 / 404
        for bad_body in (
            {"board_token": token, "nets": "CLK_100M"},
            {"board_token": token, "nets": [123]},
            {"board_token": token, "default_er": 0.5},
            {"board_token": token, "se_target_ohm": 0},
            {"board_token": token, "tolerance_pct": -5},
            {"board_token": token, "max_skew_ps": -1},
            {"board_token": token, "top_n": 0},
        ):
            st_err, err = _post_json(f"{base_url}/api/v1/impedance", bad_body)
            assert st_err == 400, (bad_body, st_err, err)
            assert err["ok"] is False

        st_404, _ = _post_json(f"{base_url}/api/v1/impedance", {"board_token": "does_not_exist"})
        assert st_404 == 404


def test_analyze_embeds_impedance_parse_warnings_and_widen_trace_coords(enable_trace_widening) -> None:
    assert CACHE_SCHEMA_VERSION.endswith(":bridge_v12")
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st, _, body = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=KICAD_V03_BOARD.encode("utf-8"),
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "analyze_v03.kicad_pcb",
            },
        )
        assert st == 200
        insp = json.loads(body.decode("utf-8"))
        token = insp["board_token"]

        # Full analyze with return-path + impedance enabled
        st_ana, ana = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "net": "VCC_3V3",
                "source_refs": ["U1"],
                "sink_refs": ["U2"],
                "voltage_v": 3.3,
                "current_a": 2.0,
                "dx_mm": 0.25,
                "skip_return_path": False,
            },
        )
        assert st_ana == 200, ana
        assert ana["ok"] is True
        assert ana["parse_warnings"] == insp["parse_warnings"]
        assert len(ana["parse_warnings"]) >= 1

        imp = ana["impedance"]
        assert isinstance(imp, dict)
        for key in (
            "passed",
            "violations_count",
            "scanned_nets_count",
            "stackup_inferred_er",
            "single_ended_checks",
            "diff_pair_checks",
        ):
            assert key in imp
        assert imp["scanned_nets_count"] == 3
        assert len(imp["single_ended_checks"]) == 3
        assert len(imp["diff_pair_checks"]) == 1

        # Subsequent /api/v1/impedance call reuses the impedance cache populated by /api/v1/analyze
        st_imp, imp_direct = _post_json(f"{base_url}/api/v1/impedance", {"board_token": token})
        assert st_imp == 200
        assert imp_direct["cache_hit"] is True

        # widen_trace patches carry full endpoint & width coordinates in both mm and mil
        widen_patches = [p for p in ana["patches"] if p["kind"] in {"widen_trace", "shove_trace"}]
        assert len(widen_patches) >= 1, f"Expected widen_trace patch, got {ana['patches']}"
        wp = widen_patches[0]
        assert wp["native_supported"] is False
        widths = wp["routes_mm"][0]["widths"]
        assert widths[0] == widths[-1] == wp["current_width_mm"] < max(widths)
        assert len(wp["start_mm"]) == 2
        assert len(wp["end_mm"]) == 2
        assert len(wp["start_mil"]) == 2
        assert len(wp["end_mil"]) == 2
        assert wp["current_width_mm"] == 0.3
        assert wp["target_width_mm"] > wp["current_width_mm"]
        assert wp["target_width_mil"] > 0

        # skip_return_path=True skips impedance scan cleanly
        st_skip, ana_skip = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "net": "VCC_3V3",
                "source_refs": ["U1"],
                "sink_refs": ["U2"],
                "voltage_v": 3.3,
                "current_a": 2.0,
                "dx_mm": 0.25,
                "skip_return_path": True,
            },
        )
        assert st_skip == 200
        assert ana_skip["impedance"] is None
        assert ana_skip["parse_warnings"] == insp["parse_warnings"]


def test_what_if_widen_trace_reduces_ir_drop_without_mutating_cached_board(enable_trace_widening) -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st, _, body = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=KICAD_V03_BOARD.encode("utf-8"),
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "whatif_v03.kicad_pcb",
            },
        )
        assert st == 200
        token = json.loads(body.decode("utf-8"))["board_token"]

        # Snapshot cached BoardGeometry before any what-if calls
        cached_entry = server.board_cache.get(token)
        assert cached_entry is not None
        board_snapshot = copy.deepcopy(cached_entry.board)

        # Analyze first so entry.last_patches contains the generated widen_trace patch
        st_ana, ana = _post_json(
            f"{base_url}/api/v1/analyze",
            {
                "board_token": token,
                "net": "VCC_3V3",
                "source_refs": ["U1"],
                "sink_refs": ["U2"],
                "voltage_v": 3.3,
                "current_a": 2.0,
                "dx_mm": 0.25,
                "skip_return_path": True,
            },
        )
        assert st_ana == 200
        widen_patches = [p for p in ana["patches"] if p["kind"] in {"widen_trace", "shove_trace"}]
        assert widen_patches

        # 1. Explicit candidate_patches widen_trace reduces IR drop on both what-if routes
        for route in ("/api/v1/what-if", "/api/what-if"):
            st_wf, wf = _post_json(
                f"{base_url}{route}",
                {
                    "board_token": token,
                    "net": "VCC_3V3",
                    "source_refs": ["U1"],
                    "sink_refs": ["U2"],
                    "voltage_v": 3.3,
                    "current_a": 2.0,
                    "dx_mm": 0.25,
                    "candidate_patches": [
                        {
                            "patch_id": "w_custom_1",
                            "kind": "widen_trace",
                            "net": "VCC_3V3",
                            "layer": "F.Cu",
                            "start_mm": widen_patches[0]["start_mm"],
                            "end_mm": widen_patches[0]["end_mm"],
                            "target_width_mm": 1.5,
                        }
                    ],
                },
            )
            assert st_wf == 200, wf
            assert wf["ok"] is True
            assert wf["applied_patches_count"] == 1
            assert wf["widened_traces_count"] == 1
            assert wf["injected_vias_count"] == 0
            assert wf["after"]["max_drop_mv"] < wf["before"]["max_drop_mv"]
            assert wf["delta"]["max_drop_mv"] < 0

        # 2. patch_ids referencing the generated widen_trace patch from /api/v1/analyze
        st_pid, wf_pid = _post_json(
            f"{base_url}/api/v1/what-if",
            {
                "board_token": token,
                "net": "VCC_3V3",
                "source_refs": ["U1"],
                "sink_refs": ["U2"],
                "voltage_v": 3.3,
                "current_a": 2.0,
                "dx_mm": 0.25,
                "patch_ids": [widen_patches[0]["patch_id"]],
            },
        )
        assert st_pid == 200, wf_pid
        assert wf_pid["applied_patches_count"] == 1
        assert wf_pid["widened_traces_count"] == 1
        assert wf_pid["after"]["max_drop_mv"] < wf_pid["before"]["max_drop_mv"]

        # 3. Combined candidate_patches (widen_trace + add_current_via) and legacy candidate_vias
        st_combo, wf_combo = _post_json(
            f"{base_url}/api/v1/what-if",
            {
                "board_token": token,
                "net": "VCC_3V3",
                "source_refs": ["U1"],
                "sink_refs": ["U2"],
                "voltage_v": 3.3,
                "current_a": 2.0,
                "dx_mm": 0.25,
                "candidate_patches": [
                    {
                        "patch_id": "w_combo_1",
                        "kind": "widen_trace",
                        "net": "VCC_3V3",
                        "layer": "F.Cu",
                        "start_mm": widen_patches[0]["start_mm"],
                        "end_mm": widen_patches[0]["end_mm"],
                        "target_width_mm": 1.2,
                    },
                    {
                        "patch_id": "v_combo_1",
                        "kind": "add_current_via",
                        "net": "VCC_3V3",
                        "x_mm": 10.0,
                        "y_mm": -5.0,
                        "drill_mm": 0.3,
                        "pad_mm": 0.6,
                        "start_layer": "F.Cu",
                        "end_layer": "B.Cu",
                    },
                ],
            },
        )
        assert st_combo == 200, wf_combo
        assert wf_combo["applied_patches_count"] == 2
        assert wf_combo["widened_traces_count"] == 1
        assert wf_combo["injected_vias_count"] == 1
        assert wf_combo["after"]["max_drop_mv"] < wf_combo["before"]["max_drop_mv"]

        # Legacy via-only path still exposes applied_patches_count & widened_traces_count == 0
        st_leg, wf_leg = _post_json(
            f"{base_url}/api/v1/what-if",
            {
                "board_token": token,
                "net": "VCC_3V3",
                "source_refs": ["U1"],
                "sink_refs": ["U2"],
                "voltage_v": 3.3,
                "current_a": 2.0,
                "dx_mm": 0.25,
                "candidate_vias": [
                    {"x_mm": 10.0, "y_mm": -5.0, "drill_mm": 0.3, "pad_mm": 0.6},
                ],
            },
        )
        assert st_leg == 200, wf_leg
        assert wf_leg["injected_vias_count"] == 1
        assert wf_leg["applied_patches_count"] == 1
        assert wf_leg["widened_traces_count"] == 0

        # 4. Cached BoardGeometry must be completely unmutated after all what-if runs
        assert cached_entry.board.traces == board_snapshot.traces
        assert cached_entry.board.vias == board_snapshot.vias
        assert cached_entry.board.traces_on_net("VCC_3V3")[0].width_mm == 0.3

        # 5. Malformed candidate_patches -> 400
        for bad_patches in (
            "not-a-list",
            [{"kind": "unknown_patch", "net": "VCC_3V3"}],
            [
                {
                    "kind": "widen_trace",
                    "net": "VCC_3V3",
                    "layer": "F.Cu",
                    "start_mm": [2, -5],
                    "end_mm": [18, -5],
                }
            ],
        ):
            st_err, err = _post_json(
                f"{base_url}/api/v1/what-if",
                {
                    "board_token": token,
                    "net": "VCC_3V3",
                    "source_refs": ["U1"],
                    "sink_refs": ["U2"],
                    "candidate_patches": bad_patches,
                },
            )
            assert st_err == 400, (bad_patches, st_err, err)
            assert err["ok"] is False


def test_analyze_schur_coupled_roi_and_contact_calibration() -> None:
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    with _serve(server) as (_, base_url):
        st, _, body = _http(
            f"{base_url}/api/v1/inspect",
            method="POST",
            data=KICAD_V03_BOARD.encode("utf-8"),
            headers={
                "Content-Type": "application/octet-stream",
                "X-Filename": "schur_bridge.kicad_pcb",
            },
        )
        assert st == 200
        token = json.loads(body.decode("utf-8"))["board_token"]

        base_req = {
            "board_token": token,
            "net": "VCC_3V3",
            "source_refs": ["U1"],
            "sink_refs": ["U2"],
            "voltage_v": 3.3,
            "current_a": 2.0,
            "dx_mm": 0.5,
            "skip_return_path": True,
        }
        st0, res0 = _post_json(f"{base_url}/api/v1/analyze", base_req)
        assert st0 == 200, res0
        assert res0["roi_refinement"] is None
        assert res0["contact_calibration"] is None

        schur_req = {
            **base_req,
            "roi_bc_mode": "schur",
            "calibrate_vias": True,
            "port_radius_mm": 0.25,
        }
        st1, res1 = _post_json(f"{base_url}/api/v1/analyze", schur_req)
        assert st1 == 200, res1
        assert res1["cache"]["hit"] is False
        assert isinstance(res1["contact_calibration"], dict)
        roi = res1["roi_refinement"]
        assert isinstance(roi, dict)
        assert roi["bc_mode"] == "schur"
        assert roi["roi_count"] >= 1
        assert isinstance(roi["rois"], list) and len(roi["rois"]) == roi["roi_count"]
        for key in (
            "interface_size",
            "interface_residual_a",
            "coarse_sink_drop_mv",
            "coupled_sink_drop_mv",
        ):
            assert key in roi, (key, roi)

        # Second identical request hits cache and preserves Schur + calibration payloads.
        st2, res2 = _post_json(f"{base_url}/api/v1/analyze", schur_req)
        assert st2 == 200, res2
        assert res2["cache"]["hit"] is True
        assert res2["roi_refinement"] == roi
        assert res2["contact_calibration"] == res1["contact_calibration"]

        # Validation errors for invalid roi_bc_mode or out-of-range port_radius_mm.
        for bad in (
            {**base_req, "roi_bc_mode": "invalid_mode"},
            {**base_req, "port_radius_mm": 0.001},
            {**base_req, "port_radius_mm": 9.9},
        ):
            st_err, err = _post_json(f"{base_url}/api/v1/analyze", bad)
            assert st_err == 400, (bad, st_err, err)
            assert err["ok"] is False
