"""Ground return-path HTTP bridge, CLI, MCP, performance, and copper preview integration tests."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import threading
import urllib.request
from collections import namedtuple
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from scipy.sparse import bmat, csc_matrix, diags
from scipy.sparse.linalg import spsolve
from shapely.geometry import box

from conftest import McpSyncTestClient
from eprjphys.cli.main import main as cli_main
from eprjphys.core.ir import TraceSegment
from eprjphys.core.telemetry import TelemetryTracker, get_telemetry_tracker
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.demo import demo_board_bytes
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers import (
    BoardDiscretization,
    CopperCellEdit,
    DcViaStudy,
    RebuildRequiredError,
    ReturnStudy,
)
from eprjphys.solvers import return_geometry as geometry
from eprjphys.solvers.copper_preview import _trace_cells
from eprjphys.solvers.field_operator import BranchResponse
from eprjphys.solvers.gnd_return import (
    _ViaTransfer,
    parse_gnd_scan_config,
    solve_gnd_return_noise_scan,
)
from eprjphys.solvers.return_linear import KrylovSweep, ReturnPattern, local_inverse
from helpers.board_builders import board_case
from helpers.solver_fixtures import dc_model, scan_config

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pytest

pytestmark = pytest.mark.integration


# ===========================================================================
# Source: test_gnd_return_bridge_and_cli.py
# ===========================================================================

REPO_ROOT = Path(__file__).resolve().parents[3]


DEMO_BOARD = REPO_ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"


IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"


@contextmanager
def _running_bridge() -> Iterator[str]:
    server = create_bridge_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30.0) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_http_bridge_gnd_return_identify_scan_and_cache() -> None:
    raw = demo_board_bytes()
    with _running_bridge() as base_url:
        st, inspected = _http_json(
            f"{base_url}/api/v1/inspect?filename=demo.epro2",
            method="POST",
            body=raw,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert st == 200 and inspected["ok"] is True
        token = inspected["board_token"]

        # 1. Auto-identify GND ports
        st_id, ident = _http_json(
            f"{base_url}/api/v1/gnd-return/identify",
            method="POST",
            body=json.dumps({"board_token": token}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_id == 200 and ident["ok"] is True
        assert ident["primary_gnd_net"] == "GND"
        assert verify_structured_dict(ident).surface == "ext_ui"
        assert len(ident["aggressors"]) >= 1
        assert len(ident["victims"]) >= 1

        # 2. Run 2.5D scan with custom injected aggressor parameter
        aggs = list(ident["aggressors"])
        aggs[0]["current_peak_a"] = 1.25
        scan_req = {
            "board_token": token,
            "n_points": 17,
            "dx_mm": 2.0,
            "aggressors": aggs,
            "victims": ident["victims"],
        }
        st_sc, scan_1 = _http_json(
            f"{base_url}/api/v1/gnd-return/scan",
            method="POST",
            body=json.dumps(scan_req).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_sc == 200 and scan_1["ok"] is True
        assert scan_1["gnd_net"] == "GND"
        assert verify_structured_dict(scan_1).surface == "ext_ui"
        assert len(scan_1["field_snapshots"]["frames"]) == len(scan_1["frequencies_hz"])
        assert scan_1["curves"]["layer_share"]["layer_series"]
        assert scan_1["curves"]["impedance_components"]["series"]
        assert scan_1["curves"]["transfer_z"]["series"]
        assert scan_1["curves"]["noise_spectrum"]["victim_series_mv"]
        assert scan_1["curves"]["tr_sweep"]["series"]
        assert scan_1["curves"]["spatial_profile"]["voltage_mv_series"]

        # 3. Repeat exact request hits LRU cache
        st_sc2, scan_2 = _http_json(
            f"{base_url}/api/v1/gnd-return/scan",
            method="POST",
            body=json.dumps(scan_req).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_sc2 == 200 and scan_2["cache_hit"] is True


def test_http_bridge_dc_via_study_and_return_study_preview(
    tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[dict[str, Any]] = []

    def capture(self: Any, event: str, **kwargs: Any) -> bool:
        if event in {"cli.command", "mcp.tool_call", "bridge.request"}:
            events.append(kwargs["properties"])
        return True

    monkeypatch.setattr(TelemetryTracker, "track", capture)
    raw = demo_board_bytes()
    with _running_bridge() as base_url:
        st, inspected = _http_json(
            f"{base_url}/api/v1/inspect?filename=demo.epro2",
            method="POST",
            body=raw,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert st == 200 and inspected["ok"] is True
        token = inspected["board_token"]

        # 1. DcViaStudy fast preview (cold build -> warm cache hit)
        rails = inspected.get("rails") or []
        rail_net = (
            rails[0]["net"]
            if rails and isinstance(rails[0], dict) and rails[0].get("net")
            else (inspected.get("suggested_net") or "3V3")
        )
        dc_req = {
            "board_token": token,
            "net": rail_net,
            "dx_mm": 0.5,
            "ambient_temp_c": 25.0,
            "candidate_vias": [],
        }
        st1, dc1 = _http_json(
            f"{base_url}/api/v1/study/dc-via/preview",
            method="POST",
            body=json.dumps(dc_req).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st1 == 200
        # Either ok (valid DC load case) or rebuild_required (if floating sinks on demo rail)
        assert "study_cache_hit" in dc1
        if dc1["ok"]:
            assert dc1["study_cache_hit"] is False
            assert dc1["saved_mv"] == 0.0
            st2, dc2 = _http_json(
                f"{base_url}/api/v1/study/dc-via/preview",
                method="POST",
                body=json.dumps(dc_req).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            assert st2 == 200 and dc2["ok"] is True
            assert dc2["study_cache_hit"] is True

        # 2. ReturnStudy full-band sweep preview (cold build -> warm cache hit)
        st_id, ident = _http_json(
            f"{base_url}/api/v1/gnd-return/identify",
            method="POST",
            body=json.dumps({"board_token": token}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_id == 200 and ident["ok"] is True
        decaps = ident.get("decaps") or []
        cap_edit = {decaps[0]["refdes"]: 22.0} if decaps else {}

        # Use the dominant copper layer so ref/agg/vic share one GND island.
        layers_info = ident.get("gnd_copper_layers") or []
        best_layer = (
            max(layers_info, key=lambda item: float(item.get("copper_area_mm2", 0.0)))["layer"]
            if layers_info
            else ident["reference_anchor"]["layer"]
        )
        ref = ident["reference_anchor"]
        ret_req = {
            "board_token": token,
            "dx_mm": 2.0,
            "n_points": 9,
            "full_sweep": True,
            "reference_point": {"layer": best_layer, "x_mm": ref["x_mm"], "y_mm": ref["y_mm"]},
            "aggressors": [
                {
                    **ident["aggressors"][0],
                    "layer": best_layer,
                    "x_mm": ref["x_mm"] + 4.0,
                    "y_mm": ref["y_mm"],
                }
            ],
            "victims": [
                {
                    **ident["victims"][0],
                    "layer": best_layer,
                    "x_mm": ref["x_mm"] + 8.0,
                    "y_mm": ref["y_mm"],
                }
            ],
            "capacitance_nf": cap_edit,
        }
        sr1, r1 = _http_json(
            f"{base_url}/api/v1/study/return/preview",
            method="POST",
            body=json.dumps(ret_req).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert sr1 == 200 and r1["ok"] is True, r1
        assert r1["mode"] == "return_study_sweep"
        assert r1["study_cache_hit"] is False
        assert len(r1["frequencies_hz"]) >= 9
        assert len(r1["updated_loop_mohm"]) == len(r1["frequencies_hz"])
        assert r1["max_residual"] < 1e-8

        # Second call with a different capacitance value hits cached ReturnStudy!
        assert "field_snapshots" not in r1
        ret_req2 = dict(ret_req, include_fields=True)
        ret_req2["capacitance_nf"] = {decaps[0]["refdes"]: 0.0} if decaps else {}
        sr2, r2 = _http_json(
            f"{base_url}/api/v1/study/return/preview",
            method="POST",
            body=json.dumps(ret_req2).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert sr2 == 200 and r2["ok"] is True, r2
        assert r2["study_cache_hit"] is True
        fields = r2["field_snapshots"]
        assert len(fields["before"]) == len(fields["after"]) == len(r2["frequencies_hz"])
        assert r2["max_residual"] < 1e-8
        assert verify_structured_dict(r2).surface == "ext_ui"
        _, changed = _http_json(
            f"{base_url}/api/v1/study/return/preview",
            method="POST",
            body=json.dumps({**ret_req, "ambient_temp_c": 45}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert changed["ok"] and not changed["study_cache_hit"]

    client = McpSyncTestClient(telemetry_tracker=get_telemetry_tracker())
    for domain, action, request, metric in (
        ("power", "via-study", dc_req, "updated_drop_mv"),
        ("signal", "return-study", ret_req, "updated_loop_mohm"),
    ):
        config = {k: v for k, v in request.items() if k != "board_token"}
        cfg = tmp_path / "edits.json"
        cfg.write_text(json.dumps(config), encoding="utf-8")
        output = tmp_path / "preview.json"
        assert (
            cli_main(
                [domain, action, str(DEMO_BOARD), "--config", str(cfg), "--out-json", str(output)]
            )
            == 0
        )
        cli = json.loads(capsys.readouterr().out)
        assert cli == json.loads(output.read_text(encoding="utf-8"))
        assert verify_structured_dict(cli).surface == "cli"
        mcp = client.call_dict(
            f"eprjphys_{domain}_{action.replace('-', '_')}",
            {"board_path": str(DEMO_BOARD), "config": config},
        )
        assert mcp["ok"] and mcp[metric] == cli[metric]
        assert verify_structured_dict(mcp).surface == "mcp"
        assert "board_token" not in mcp
        assert any(e.get("action") == action for e in events)
        assert any(e.get("tool") == f"eprjphys_{domain}_{action.replace('-', '_')}" for e in events)

    assert any(e.get("study_cache_hit") for e in events)
    serialized = json.dumps(events)
    for private in (str(DEMO_BOARD.name), token, rail_net, "capacitance_nf", "x_mm"):
        assert private not in serialized


def test_cli_and_mcp_signal_gndnoise(tmp_path: Path, capsys: Any) -> None:
    out_file = tmp_path / "gnd_scan.json"
    rc = cli_main(
        [
            "signal",
            "ground-noise",
            str(DEMO_BOARD),
            "--points",
            "15",
            "--dx-mm",
            "2.0",
            "--out-json",
            str(out_file),
        ]
    )
    assert rc == 0
    stdout_payload = json.loads(capsys.readouterr().out)
    assert stdout_payload["gnd_net"] == "GND"
    assert out_file.is_file()
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["summary"]["gnd_net"] == "GND"
    assert verify_structured_dict(saved).surface == "cli"
    assert verify_structured_dict(stdout_payload).surface == "cli"

    client = McpSyncTestClient()
    mcp_res = client.call_dict(
        "eprjphys_signal_ground_noise",
        {"board_path": str(DEMO_BOARD), "identify_only": True},
    )
    assert mcp_res["ok"] is True
    assert mcp_res["primary_gnd_net"] == "GND"
    assert verify_structured_dict(mcp_res).surface == "mcp"
    assert isinstance(mcp_res.get("board_ref"), str) and mcp_res["board_ref"].startswith("c_")

    custom_intent = tmp_path / "custom-intent.yaml"
    custom_intent.write_text(
        DEMO_BOARD.with_name("power-intent.yaml").read_text(encoding="utf-8")
        + "\nc_at_bias:\n  C15: 2.2e-8\n",
        encoding="utf-8",
    )
    biased = client.call_dict(
        "eprjphys_signal_ground_noise",
        {
            "board_path": str(DEMO_BOARD),
            "intent_path": str(custom_intent),
            "identify_only": True,
            "response_detail": "full",
        },
    )
    c15 = next(c for c in biased["decaps"] if c["refdes"] == "C15")
    assert abs(c15["capacitance_nf"] - 22.0) < 1e-6


def test_iframe_has_sidebar_gnd_workbench_and_valid_js() -> None:
    html = IFRAME_HTML.read_text(encoding="utf-8")
    for marker in (
        'data-tool-view="gnd_return"',
        'id="gndWorkbenchPanel"',
        "gnd-standalone-active",
        "const GndCharts",
        "const GndWorkbench",
        "/api/v1/gnd-return/identify",
        "/api/v1/gnd-return/scan",
        "/api/v1/study/dc-via/preview",
        "/api/v1/study/return/preview",
        "btnDcViaStudy",
        "gndReturnPreviewStrip",
        "exportCsv",
    ):
        assert marker in html, f"Missing marker in assembled iframe/index.html: {marker}"

    node_bin = shutil.which("node")
    if node_bin:
        start = html.index("<script>") + len("<script>")
        end = html.rindex("</script>")
        js_code = html[start:end]
        proc = subprocess.run(
            [node_bin, "--check"],
            input=js_code,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


def test_board_study_endpoints_and_mcp(tmp_path, monkeypatch):
    from eprjphys.core.telemetry import reset_default_tracker
    from eprjphys.naming import BOARD_STUDIES

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    client = McpSyncTestClient()
    with _running_bridge() as base:
        _, inspect = _http_json(
            base + "/api/v1/inspect?filename=demo.epro2",
            method="POST",
            body=demo_board_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        for cmd in BOARD_STUDIES:
            if cmd.study == "tradeoff":
                config: dict[str, Any] = {
                    "pair": ["USB_D+_PA12", "USB_D-_PA11"],
                    "candidates": [{"width_mm": 0.25, "gap_mm": 0.20}],
                }
            elif cmd.study == "fabband":
                config = {"compare": False}
            elif cmd.study in {"waveform", "netlist", "pdntarget"}:
                config = {"points": 65}
            else:
                config = {}
            if cmd.study == "waveform":
                config.update(
                    nets=["USB_D+_PA12", "USB_D-_PA11"],
                    profile="usb2hs",
                    equalization="auto",
                    rj_ps=1,
                    dj_ps=2,
                    dfe_taps=2,
                )
            body = {"board_token": inspect["board_token"], "config": config}
            _, res = _http_json(
                f"{base}/api/v1/{cmd.domain}/{cmd.study}",
                method="POST",
                body=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
            )
            assert res["ok"] and res["study"] == cmd.study
            assert verify_structured_dict(res).surface == "ext_ui"
            mcp = client.call_dict(
                cmd.mcp,
                {
                    "board_path": str(DEMO_BOARD),
                    "config": {k: v for k, v in config.items() if k != "nets"},
                    **({"nets": config["nets"]} if "nets" in config else {}),
                    "response_detail": "full",
                },
            )
            assert mcp["ok"] and mcp["study"] == cmd.study, mcp.get("error")
            if cmd.study == "waveform":
                assert res["lanes"][0]["sbr"]["jitter_radius_ui"] > 0
                assert res["lanes"][0]["equalization"]["mode"] == "auto"
                assert res["lanes"][0]["mixed_mode"]["order"] == ["d1", "c1", "d2", "c2"]
                assert res["max_lane_scd21_db"] == mcp["max_lane_scd21_db"]
        wave_cfg = {"points": 65}
        direct = client.call_dict(
            "eprjphys_signal_waveform",
            {"board_path": str(DEMO_BOARD), "config": wave_cfg, "response_detail": "full"},
        )
        assert direct["ok"] and direct["lanes"][0]["eye"]["height_mv"] > 0
        _, channel = _http_json(
            base + "/api/v1/signal/channel",
            method="POST",
            body=json.dumps({"board_token": inspect["board_token"], "config": wave_cfg}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert channel["study"] == "channel"
    reset_default_tracker()


def test_stitch_endpoints_use_cached_board(tmp_path, monkeypatch):
    from eprjphys.core.telemetry import reset_default_tracker

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    with _running_bridge() as base:
        _, inspect = _http_json(
            base + "/api/v1/inspect?filename=demo.epro2",
            method="POST",
            body=demo_board_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        for route in ("coverage", "plan"):
            body = {"board_token": inspect["board_token"], "steps": ["return"], "pixel_mm": 0.2}
            _, res = _http_json(
                f"{base}/api/v1/stitch/{route}",
                method="POST",
                body=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
            )
            assert res["ok"] and verify_structured_dict(res).surface == "ext_ui"
            if route == "plan":
                assert res["dry_run"] and res["steps_mask"] == 4
            else:
                assert res["unserved_count"] > 0 and res["layers"]
    reset_default_tracker()


def test_http_bridge_analyze_shares_mountings_and_forwards_return_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eprjphys.solvers import gnd_return as gnd

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")

    server = create_bridge_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    try:
        st, inspected = _http_json(
            f"{base_url}/api/v1/inspect?filename=demo.epro2",
            method="POST",
            body=demo_board_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert st == 200 and inspected["ok"] is True
        token = inspected["board_token"]
        entry = server.board_cache.get(token)
        assert entry is not None

        # 1. Run /api/v1/analyze to populate entry.mountings and return_path_cache.
        st_an, analyzed = _http_json(
            f"{base_url}/api/v1/analyze",
            method="POST",
            body=json.dumps({"board_token": token, "dx_mm": 2.0}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_an == 200 and analyzed["ok"] is True
        assert entry.mountings._board is entry.board
        assert len(entry.mountings._paths) > 0
        assert server.return_path_cache.get(entry.geometry_hash) is not None

        # 2. Subsequent /api/v1/gnd-return/scan with force_refresh=False reuses cached geometry.
        scan_calls: list[list[str] | None] = []
        orig_scan = gnd.scan_return_geometry

        def record_scan(board, nets=None, **kwargs):
            scan_calls.append(list(nets) if nets is not None else None)
            return orig_scan(board, nets, **kwargs)

        monkeypatch.setattr(gnd, "scan_return_geometry", record_scan)

        scan_req = {
            "board_token": token,
            "n_points": 17,
            "dx_mm": 2.0,
            "force_refresh": False,
        }
        st_s1, scan_1 = _http_json(
            f"{base_url}/api/v1/gnd-return/scan",
            method="POST",
            body=json.dumps(scan_req).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_s1 == 200 and scan_1["ok"] is True
        assert len(scan_1["local_returns"]) > 0
        assert scan_calls == []

        # 3. force_refresh=True bypasses return_path_cache and matches cached results.
        st_s2, scan_2 = _http_json(
            f"{base_url}/api/v1/gnd-return/scan",
            method="POST",
            body=json.dumps({**scan_req, "force_refresh": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_s2 == 200 and scan_2["ok"] is True
        assert len(scan_calls) == 1
        assert scan_2["local_returns"] == scan_1["local_returns"]

        # 4. Changing geometry_hash invalidates cached return_geometry.
        entry.geometry_hash = f"edited_{entry.geometry_hash}"
        st_s3, scan_3 = _http_json(
            f"{base_url}/api/v1/gnd-return/scan",
            method="POST",
            body=json.dumps({**scan_req, "n_points": 19, "force_refresh": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert st_s3 == 200 and scan_3["ok"] is True
        assert len(scan_calls) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


# ===========================================================================
# Source: test_gnd_return_performance.py
# ===========================================================================


def test_exhausted_projection_releases_inactive_factors(monkeypatch):
    # A capacitive island needs multiple expansion points. Force misses
    # without tying the test to a particular solver's roundoff.
    pattern = ReturnPattern(
        4,
        np.array([0, 2, 1]),
        np.array([1, 3, 2]),
        np.array([True, False, False, False]),
        2,
        [True],
    )
    sweep = KrylovSweep(pattern)
    monkeypatch.setattr(sweep, "_extend", lambda _: False)
    rhs = np.array([[0], [1], [0], [-1]], complex)
    for f in range(1, 9):
        weights = np.array([1, 2, 1j * f])
        matrix = pattern.assemble(weights)
        voltage, _, residual = sweep.solve(matrix, rhs, weights, f)
        assert residual < 1e-9
        assert np.all(np.isfinite(voltage))
        if f == 3:
            assert len(sweep._shifts) == 3
    assert sweep.direct_only and not sweep._shifts
    assert sweep.basis is None and sweep.seed is not None


def test_direct_batches_preserve_dc_order_and_short_refinements(monkeypatch):
    from eprjphys.solvers import gnd_return as gnd

    seen = []
    monkeypatch.setattr(gnd, "_frequency_point", lambda state, f, sweep: f * 2)
    for batch in ([0, 1, 2, 3, 4], [1.3, 1.6]):
        points = gnd._ordered_sweep(None, batch, None, seen.append, direct_threads=3)
        assert list(points) == [(f, f * 2) for f in batch]
    assert seen == [0, 1, 2, 3, 4, 1.3, 1.6]


def test_one_geometry_scan_per_sweep_and_no_rescan_of_supplied_report(monkeypatch):
    from eprjphys.solvers import gnd_return as gnd
    from helpers.board_builders import board_case
    from helpers.solver_fixtures import scan_config

    board = board_case()
    reports = []
    probes = []

    def inspect_routes(board, nets):
        reports.append(SimpleNamespace(crossings=[]))
        return reports[-1]

    def probe(board, selected, freq, **kwargs):
        probes.append(selected)
        return [{"status": "unavailable"} for _ in selected]

    monkeypatch.setattr(gnd, "scan_return_geometry", inspect_routes)
    monkeypatch.setattr(gnd, "evaluate_crossings", probe)
    gnd.solve_gnd_return_noise_scan(board, scan_config())
    assert len(reports) == 1
    crossings = [
        SimpleNamespace(net=f"CLK{i}", kind=SimpleNamespace(value="split"), layer="Top")
        for i in range(14)
    ]
    cached = SimpleNamespace(crossings=crossings)
    gnd.solve_gnd_return_noise_scan(board, scan_config(), return_geometry=cached)
    assert len(reports) == 1
    assert probes == [[], crossings[:12]]


@pytest.mark.parametrize("grounded", [True, False])
def test_floating_projection_reuses_graph_and_matches_block_assembly(grounded):
    u = np.array([1, 3, 5, 7, 0, 0, 1, 2, 3, 4, 4])
    v = np.array([2, 4, 6, 8, 1, 1, 3, 4, 5, 6, 3])
    pattern = ReturnPattern(9, u, v, (np.arange(9) == 0) & grounded, 4, [True] * 7)
    inc = pattern.incidence
    modes = inc @ pattern.modes
    prev = None
    for frequency in (1e-9, 1e4, 3e8):
        y = np.r_[np.full(4, 2e3 - 4j), (0.02 + 1j) * frequency * np.arange(1, 8) * 1e-12]
        full = pattern.assemble(y)
        weighted = modes.multiply(y[pattern.live, None])
        mixed = inc[:, pattern.local].T.tocsr() @ weighted
        block = full[pattern.local, :][:, pattern.local]
        expected = bmat([[block, mixed], [mixed.T, modes.T @ weighted]], format="csc")
        projected = pattern.project(full, y)
        np.testing.assert_array_equal(projected.toarray(), expected.toarray())
        if prev is not None:
            assert np.shares_memory(prev.indices, projected.indices)
            assert np.shares_memory(prev.indptr, projected.indptr)
            assert not np.shares_memory(prev.data, projected.data)
        prev = projected


def test_via_transfer_reversed_planes_and_stub_fallback():
    active = np.ones((3, 6, 6), bool)
    active[1] = False
    segments = [
        SimpleNamespace(l_a=a, l_b=b, edge_start=start, edge_end=end)
        for a, b, start, end in [(0, 2, 0, 2), (2, 0, 2, 3), (1, 2, 3, 4)]
    ]
    plan = _ViaTransfer.build([SimpleNamespace(segments=segments)], active)
    assert plan.transfer(np.array([1 + 4j, 2, 3 + 4j, 12j])) == (0, 5)
    assert plan.transfer(np.array([0, 0, 0, 12j])) == (12, 12)
    assert plan.transfer(np.array([1 + 4j, 2, 0, 12j])) == (5, 5)


def test_geodesic_precompute_and_demand_share_exact_seeds(monkeypatch):
    scene = object.__new__(geometry._FastCopperScene)
    keys = [("GND", "L1"), ("GND", "L2")]
    scene.fill = {key: box(0, 0, 2, 2) for key in keys}
    scene._dist_cache = {}
    scene.grid = SimpleNamespace(shape=(2, 2), pixel_mm=0.1)
    Via = namedtuple("Via", "net x_mm y_mm drill_mm pad_mm")
    scene.connected = {Via("GND", x, 1, 0.2, 0.4): ("L1", "L2") for x in (1, 2.4)}
    scene.mask = lambda key: np.ones((2, 2), bool)
    scene.entries = lambda key, via, source: (np.array([[0, 0]]), np.zeros(1))
    calls = []

    def measure(mask, rc, pitch, initial_offsets):
        calls.append(len(rc))
        return np.zeros_like(mask, dtype=float)

    monkeypatch.setattr(geometry, "geodesic_distance_mm", measure)
    scene.precompute_ground_distances(keys)
    for key in keys:
        assert not np.any(scene.distances(key))
    assert calls == [1, 1]


def test_solve_gnd_return_noise_scan_return_geometry_parity_and_delta_nets(monkeypatch):
    from pathlib import Path

    from eprjphys.orchestration.board_cache import load_board_cached
    from eprjphys.solvers import gnd_return as gnd
    from eprjphys.solvers.operator_cache import CachedDiscretization

    demo_path = (
        Path(__file__).resolve().parents[3] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
    )
    board = load_board_cached(demo_path)
    full_report = geometry.scan_return_geometry(board)
    assert len(full_report.scanned_nets) >= 2
    assert full_report.crossings

    port_cache = gnd.GndPortCache()
    base_cfg = gnd.GndReturnScanConfig(dx_mm=2.0, n_points=17)
    grid = CachedDiscretization(board, base_cfg.dx_mm, base_cfg.max_ac_cells)

    # 1. Exact parity with default local_freq and explicit cursor_freq_hz override.
    orig_scan = gnd.scan_return_geometry
    for cursor_hz in (None, 1.0e6):
        cfg = gnd.GndReturnScanConfig(dx_mm=2.0, n_points=17, cursor_freq_hz=cursor_hz)
        uncached = gnd.solve_gnd_return_noise_scan(
            board, cfg, discretization=grid, port_cache=port_cache
        )
        scan_calls: list[list[str] | None] = []

        def record_scan(b, nets=None, _calls=scan_calls, _orig=orig_scan, **kwargs):
            _calls.append(list(nets) if nets is not None else None)
            return _orig(b, nets, **kwargs)

        monkeypatch.setattr(gnd, "scan_return_geometry", record_scan)
        cached = gnd.solve_gnd_return_noise_scan(
            board,
            cfg,
            discretization=grid,
            port_cache=port_cache,
            return_geometry=full_report,
        )
        monkeypatch.setattr(gnd, "scan_return_geometry", orig_scan)
        assert scan_calls == []
        assert cached.local_returns == uncached.local_returns
        assert len(cached.local_returns) > 0

    # 2. Active aggressor referencing a non-high-speed net absent from cached report:
    #    only the missing delta net should be scanned and results must match uncached bit-for-bit.
    ident = port_cache.identify(board, gnd_net=None, intent=None)
    scanned_set = set(full_report.scanned_nets)
    extra_net = next(
        t.net
        for t in board.traces
        if t.net
        and t.net != ident.primary_gnd_net
        and t.net not in scanned_set
        and not gnd.is_config_or_control_net(t.net)
        and not gnd._is_dc_supply_rail_net(board, t.net)
    )
    from dataclasses import replace as dc_replace

    aggs = list(ident.aggressors)
    aggs[0] = dc_replace(aggs[0], associated_net=extra_net)
    delta_cfg = gnd.GndReturnScanConfig(
        dx_mm=2.0, n_points=17, aggressors=aggs, victims=list(ident.victims)
    )
    uncached_delta = gnd.solve_gnd_return_noise_scan(
        board, delta_cfg, discretization=grid, port_cache=port_cache
    )

    delta_calls: list[list[str] | None] = []
    orig_scan = gnd.scan_return_geometry

    def record_delta_scan(b, nets=None, **kwargs):
        delta_calls.append(list(nets) if nets is not None else None)
        return orig_scan(b, nets, **kwargs)

    monkeypatch.setattr(gnd, "scan_return_geometry", record_delta_scan)
    cached_delta = gnd.solve_gnd_return_noise_scan(
        board,
        delta_cfg,
        discretization=grid,
        port_cache=port_cache,
        return_geometry=full_report,
    )
    assert delta_calls == [[extra_net]]
    assert cached_delta.local_returns == uncached_delta.local_returns


# ===========================================================================
# Source: test_copper_preview.py
# ===========================================================================


@pytest.mark.parametrize("size", [4, 80])
def test_augmented_block_multiple_rhs_and_signed_delta(size):
    rng = np.random.default_rng(140)
    a = np.diag(np.arange(1, size + 1, dtype=complex))
    rhs = rng.normal(size=(size, 2)) + 1j
    response = BranchResponse(csc_matrix(a), rhs)
    u = np.r_[np.arange(size), size, size + 1, -1]
    v = np.r_[np.full(size, size), size + 1, 0, size + 1]
    inc = np.eye(size + 3)[u, :-1].T - np.eye(size + 3)[v, :-1].T
    offset = rng.normal(size=(len(u), 2))
    for scale in (1, 0.7):
        d = np.eye(len(u), dtype=complex) * scale * (1 + 2j)
        d[0, 0] = -0.05
        d[0, 1] = d[1, 0] = 0.03j
        trial, residual = response.evaluate(u, v, d, offset, new_nodes=2)
        direct = np.linalg.solve(
            np.pad(a, (0, 2)) + inc @ d @ inc.T,
            np.pad(rhs, ((0, 2), (0, 0))) - inc @ d @ offset,
        )
        np.testing.assert_allclose(trial, direct, atol=1e-9)
        assert residual < 1e-9


@pytest.mark.parametrize("width", [0.66, 1.2])
def test_widen_across_grid_corner_matches_rebuilt_cells(width):
    board = board_case()
    board.polygons.pop()
    trace = TraceSegment("GND", "Bot", (3.5, 2.5), (14.5, 3.5), 0.25)
    board.traces.append(trace)
    changed = replace(board, traces=[replace(trace, width_mm=width)])
    mesh = BoardDiscretization(board, 1.0).copper("GND")
    rebuilt = BoardDiscretization(changed, 1.0).copper("GND")
    actual = np.where(mesh.copper_mask, mesh.conductance_scale, 0.0)
    for pos, scale in _trace_cells(mesh, trace, width).items():
        actual[pos] = scale
    expected = np.where(rebuilt.copper_mask, rebuilt.conductance_scale, 0.0)
    np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("widen", [False, True])
def test_local_sheet_changes_against_rebuild(monkeypatch, widen):
    board, cfg = board_case(), scan_config()
    if widen:
        trace = TraceSegment("GND", "Bot", (3.5, 2.5), (14.5, 3.5), 0.25)
        board.polygons.pop()
        board.traces.append(trace)
        changed = replace(board, traces=[replace(trace, width_mm=0.66)])
        edits = dict(trace_widths_mm={trace: 0.66})
    else:
        changed = replace(board, polygons=board.polygons.copy())
        hole = ((7, 3), (10, 3), (10, 4), (7, 4), (7, 3))
        board.polygons[0] = replace(board.polygons[0], holes_mm=(hole,))
        edits = dict(copper_cells=[CopperCellEdit("Top", c + 0.5, 3.5) for c in range(7, 10)])
    grid = BoardDiscretization(board, 1.0)
    ref_grid = BoardDiscretization(changed, 1.0)
    dc = DcViaStudy(dc_model(board, grid), "GND")
    full = dc_model(changed, ref_grid).solve_with_temperature()
    freqs = [0.0, 0.00001, 17e6, 250e6]
    cfg.aggressors[0].trace_path_mm = [(3.5, 2.5), (14.5, 3.5)]
    ac = ReturnStudy(board, freqs, cfg, discretization=grid)
    ref = ReturnStudy(changed, freqs, cfg, discretization=ref_grid).preview_sweep(
        include_fields=True
    )
    for target in ("field_operator", "return_linear"):
        monkeypatch.setattr(f"eprjphys.solvers.{target}.splu", lambda *a, **k: pytest.fail("LU"))
    trial = dc.preview(**edits)
    assert trial.saved_mv > 0
    assert trial.updated_loss_w == pytest.approx(full.joule_power_w, rel=1e-8)
    assert trial.updated_drop_mv == pytest.approx(full.max_ir_drop_v * 1e3, rel=1e-8)
    result = ac.preview_sweep(**edits, include_fields=True)
    np.testing.assert_allclose(result.updated_loop_ohm, ref.baseline_loop_ohm, rtol=1e-8)
    np.testing.assert_allclose(result.updated_transfer_ohm, ref.baseline_transfer_ohm, rtol=1e-8)
    assert result.max_residual < 1e-9
    for i in range(len(freqs)):
        for layer in ("Top", "Bot"):
            actual = result.field_snapshots["after"][i]["layers"][layer]
            expected = ref.field_snapshots["before"][i]["layers"][layer]
            np.testing.assert_allclose(
                np.frombuffer(base64.b64decode(actual), "<f4"),
                np.frombuffer(base64.b64decode(expected), "<f4"),
                atol=1e-6,
                rtol=1e-5,
            )
    assert dc.preview().saved_mv == 0
    with pytest.raises(RebuildRequiredError):
        dc.preview(copper_cells=[CopperCellEdit("Bot", 1000, 0)])


def test_reciprocal_port_matrix_uses_transpose_for_complex_network():
    n = 256
    a = diags([-1, 3 + 0.4j, -1], [-1, 0, 1], shape=(n, n), format="csc")
    b = np.zeros((n, 2), complex)
    b[-10, 0], b[-1, 1] = 1, 1j
    op = BranchResponse(a, b, inverse=local_inverse(a))
    u = np.arange(n - 20, n - 1)
    v = u + 1
    incidence = csc_matrix(
        (
            np.tile([1, -1], len(u)),
            (np.stack((u, v), axis=1).ravel(), np.repeat(np.arange(len(u)), 2)),
        ),
        shape=(n, len(u)),
    )
    for scale in (0.2j, 0.1, -0.15):
        x, residual = op.evaluate(u, v, np.full(u.shape, scale))
        assert op._ports is not None and op._responses is None
        reference = spsolve(a + scale * (incidence @ incidence.T), b)
        np.testing.assert_allclose(x, reference, atol=2e-12)
        assert residual < 1e-10


def test_coupled_patch_compresses_many_faces_to_shared_old_endpoints():
    rng = np.random.default_rng(614)
    n, count, new = 80, 126, 6
    matrix = np.diag(np.arange(2, n + 2) + 0.1j)
    rhs = rng.standard_normal((n, 2)) + 0.5j
    op = BranchResponse(csc_matrix(matrix), rhs, inverse=local_inverse(csc_matrix(matrix)))
    u = np.arange(count) % 14
    v = n + np.arange(count) % new
    inc = (np.eye(n + new)[u] - np.eye(n + new)[v]).T
    bias = rng.normal(size=(count, 2))
    delta = np.eye(count, dtype=complex) * (0.3 + 0.5j)
    delta[1, 2] = delta[2, 1] = -0.03j
    for scale in [1, 0.8]:
        x, error = op.evaluate(u, v, scale * delta, bias, new_nodes=new)
        assert op._ports.shape == (14, 14) and op._responses is None
        expected = np.linalg.solve(
            np.pad(matrix, (0, new)) + scale * inc @ delta @ inc.T,
            np.pad(rhs, ((0, new), (0, 0))) - scale * inc @ delta @ bias,
        )
        np.testing.assert_allclose(x, expected, atol=1e-11)
        assert error < 1e-10


def test_seeded_cap_preview_retains_explicit_order_and_reuses_anchors(monkeypatch):
    cfg = scan_config()
    board = board_case()
    freqs = [0, 1e6, 1e4, 1e6, 2e6, 17e6, 44e6, 200e6]
    change = {"C1": 33e-9}
    ref = ReturnStudy(board, freqs, cfg).preview_sweep(capacitance_f=change)
    study = ReturnStudy(board, freqs, replace(cfg, sweep_solver="krylov"))
    monkeypatch.setattr("eprjphys.solvers.return_linear.splu", lambda *a: pytest.fail("LU"))
    current = study.preview_sweep(capacitance_f=change)
    assert list(current.frequencies_hz) == freqs
    assert current.max_residual < 1e-8
    np.testing.assert_allclose(current.updated_loop_ohm, ref.updated_loop_ohm, atol=1e-8)
    np.testing.assert_allclose(current.updated_transfer_ohm, ref.updated_transfer_ohm, atol=1e-8)


def test_bridge_width_binding_cache_and_sub_millihertz(enable_trace_widening):
    from eprjphys.server.http_bridge import CachedBoardEntry, _preview_return

    assert parse_gnd_scan_config({"dx_mm": 0.1}).dx_mm == 0.1
    board, cfg = board_case(), replace(scan_config(), f_min_hz=1e-6)
    result = solve_gnd_return_noise_scan(board, cfg).to_dict()
    assert result["frequencies_hz"][:2] == [0, 1e-6]
    assert result["curves"]["transfer_z"]["frequencies_hz"] == result["frequencies_hz"]
    trace = TraceSegment("GND", "Bot", (3.5, 2.5), (14.5, 3.5), 0.25)
    board.polygons.pop()
    board.traces.append(trace)
    entry = CachedBoardEntry("test", "board", board, None)
    patch = dict(
        kind="widen_trace",
        layer="Bot",
        target_width_mm=0.55,
        segments_mm=[[trace.end_mm, trace.start_mm]],
    )
    req = dict(
        frequency_hz=1e-6,
        gnd_net="GND",
        dx_mm=1.0,
        candidate_patches=[patch],
        reference_point=dict(layer="Top", x_mm=1.5, y_mm=3.5),
        aggressors=[cfg.aggressors[0].to_dict()],
        victims=[cfg.victims[0].to_dict()],
    )
    first = _preview_return(entry, req)
    assert first["ok"] and first["candidate_count"] == 1 and not first["study_cache_hit"]
    assert first["frequencies_hz"] == [1e-6]
    patch["target_width_mm"] = 0.7
    second = _preview_return(entry, req)
    assert second["study_cache_hit"] and second["updated_loop_mohm"] != first["updated_loop_mohm"]
    patch["segments_mm"] = [[[100, 0], [110, 0]]]
    assert _preview_return(entry, req)["rebuild_required"]


def test_capacitive_modes_use_separated_complex_anchors(monkeypatch):
    from eprjphys.adapters import load_board
    from eprjphys.solvers import gnd_return as gnd

    board = load_board("src/eprjphys/demo/eprjphys_demo.epro2")
    cfg = gnd.GndReturnScanConfig(dx_mm=2, sweep_solver="krylov", n_points=33)
    original = gnd._assemble_and_solve_frequency

    def compare(*args, **kwargs):
        trial = original(*args, **kwargs)
        reference = original(*args, **dict(kwargs, sweep=None))
        for actual, expected in zip(trial[:6], reference[:6], strict=True):
            np.testing.assert_allclose(actual, expected, rtol=2e-6, atol=5e-8)
        return trial

    monkeypatch.setattr(gnd, "_assemble_and_solve_frequency", compare)
    res = gnd.solve_gnd_return_noise_scan(board, cfg)
    anchors = res.summary["anchor_frequencies_hz"]
    assert len(anchors) in (3, 4)
    assert anchors[0] == cfg.f_min_hz < anchors[1] < anchors[2] == cfg.f_max_hz
    assert res.summary["reduced_points"] >= 24
    assert res.summary["max_leakage_a_per_amp"] == 0
    assert res.summary["max_kcl_residual_a"] < 1e-8
