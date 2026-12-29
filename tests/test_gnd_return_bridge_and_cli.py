"""End-to-end tests for GND return HTTP bridge, CLI, MCP, and independent sidebar UI."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from conftest import McpSyncTestClient
from eprjphys.cli.main import main as cli_main
from eprjphys.core.telemetry import TelemetryTracker, get_telemetry_tracker
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.demo import demo_board_bytes
from eprjphys.server.http_bridge import create_bridge_server

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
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


@pytest.mark.integration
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


@pytest.mark.integration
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


@pytest.mark.integration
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


@pytest.mark.node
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


@pytest.mark.integration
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


@pytest.mark.integration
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


@pytest.mark.integration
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

