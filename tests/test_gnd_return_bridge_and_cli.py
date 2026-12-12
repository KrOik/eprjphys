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

from eprjphys.cli.main import main as cli_main
from eprjphys.demo import demo_board_bytes
from eprjphys.mcp import server as mcp_server
from eprjphys.server.http_bridge import create_bridge_server

if TYPE_CHECKING:
    from collections.abc import Iterator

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


def test_cli_and_mcp_signal_gndnoise(tmp_path: Path, capsys: Any) -> None:
    out_file = tmp_path / "gnd_scan.json"
    rc = cli_main(
        [
            "signal",
            "gndnoise",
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

    mcp_res = mcp_server.dispatch_tool(
        "eprjphys_signal_gndnoise",
        {"board_path": str(DEMO_BOARD), "identify_only": True},
    )
    assert mcp_res["ok"] is True
    assert mcp_res["primary_gnd_net"] == "GND"
    assert isinstance(mcp_res.get("board_ref"), str) and mcp_res["board_ref"].startswith("c_")


def test_iframe_has_sidebar_gnd_workbench_and_valid_js() -> None:
    html = IFRAME_HTML.read_text(encoding="utf-8")
    for marker in (
        'id="btnRailGndReturn"',
        'id="gndWorkbenchPanel"',
        "gnd-standalone-active",
        "const GndCharts",
        "const GndWorkbench",
        "/api/v1/gnd-return/identify",
        "/api/v1/gnd-return/scan",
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
