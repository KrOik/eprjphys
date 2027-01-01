"""Integration tests for board topology across CLI, MCP, and live HTTP bridge."""

from __future__ import annotations

import base64
import csv
import json
import re
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.adapters.topology import load_project_topology
from eprjphys.cli.main import main
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.core.watermark import extract_watermark, verify_structured_dict
from eprjphys.mcp.context import McpRuntimeContext
from helpers.bridge_harness import http_json, running_bridge

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "tests/fixtures/public"
TOOL = "eprjphys_board_topology"
ROUTE = "/api/v1/topology/extract"


@pytest.fixture(autouse=True)
def _use_isolated_home(isolated_home, monkeypatch):
    for key in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    reset_default_tracker()
    get_telemetry_tracker().set_privacy(enabled=True)


def test_cli_and_mcp_decoupling_radius_share_the_same_project_scope(capsys):
    board = PUBLIC / "mini_4layer.eprj3"
    args = ["board", "topology", str(board), "--decap-proximity-mm", "5.08", "--full"]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    graph = load_project_topology(board, decap_proximity_mm=5.08)
    assert result["decap_proximity_mm"] == graph.decap_proximity_mm == 5.08
    assert result["nodes"] == graph.to_canonical_dict()["nodes"]

    client = McpSyncTestClient(telemetry_tracker=get_telemetry_tracker())
    first = client.call_dict(
        TOOL,
        {
            "board_path": str(board),
            "decap_proximity_mm": 5.08,
            "view": "devices",
            "columns": ["refdes", "local_decouplers"],
            "limit": 1,
        },
    )
    assert first["rows"] == [["J1", 0]]
    source = {"board_ref": first["board_ref"]}
    default = client.call_dict(TOOL, {**source, "view": "devices"})
    assert default["columns"] == ["refdes", "category", "model", "layer", "x_mm", "y_mm"]
    selected = client.call_dict(
        TOOL, {**source, "view": "devices", "columns": ["local_decouplers"]}
    )
    assert selected["rows"] == [[1], [1]]
    assert not client.call_dict(TOOL, {**source, "view": "devices", "cursor": first["nextCursor"]})[
        "ok"
    ]
    for radius, counts in ((5.08, [0, 1]), (0.5, [0, 0]), (100, [1, 1]), (None, [1, 1])):
        options = {} if radius is None else {"decap_proximity_mm": radius}
        full = client.call_dict(TOOL, {**source, **options, "response_detail": "full"})
        assert full["decap_proximity_mm"] == (radius or 10)
        assert [len(n["local_decoupling_refs"]) for n in full["nodes"]] == counts
    for invalid in (0.1, 101, True, "10"):
        assert not client.call_dict(TOOL, {**source, "decap_proximity_mm": invalid})["ok"]


def test_cli_mcp_and_watermarks(enable_auto_watermark, tmp_path, capsys, monkeypatch):
    _ = enable_auto_watermark
    get_telemetry_tracker().set_privacy(enabled=True)
    get_telemetry_tracker().set_watermark(enabled=True)
    board = PUBLIC / "mini_4layer.eprj3"
    opts = {"domain": "power"}
    outputs = [tmp_path / f"topology.{ext}" for ext in ("md", "csv", "json")]
    args = ["board", "topology", str(board), "--pretty", "--domain", "power"]
    for path in outputs:
        args.extend(["--out-" + path.suffix[1:], str(path)])
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    for path in outputs:
        assert extract_watermark(path).mac_valid is True
    sealed = json.loads(outputs[-1].read_text(encoding="utf-8"))
    assert verify_structured_dict(sealed)
    assert result["content_hash"] == sealed["content_hash"]
    with outputs[1].open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows and all(row["total_components"].isdigit() for row in rows)
    tracker = get_telemetry_tracker()
    client = McpSyncTestClient(telemetry_tracker=tracker)
    compact = client.call_dict(TOOL, {"board_path": str(board), **opts})
    assert compact["ok"] and re.fullmatch("c_[0-9a-f]{10}", compact["board_ref"])
    assert "nodes" not in compact and compact["summary"] == result["summary"]
    full = client.call_dict(
        TOOL, {"board_ref": compact["board_ref"], "response_detail": "full", **opts}
    )
    assert full["nodes"] == result["nodes"] and full["board_ref"] == compact["board_ref"]
    small_client = McpSyncTestClient(
        runtime=McpRuntimeContext(
            max_inline_chars=512,
            handles=client.runtime.handles,
            telemetry_tracker=tracker,
        )
    )
    small = small_client.call_dict(
        TOOL,
        {"board_ref": compact["board_ref"], "response_detail": "full"},
        resolve_spill=False,
    )
    assert small["truncated"] is True and small["artifact_id"].startswith("a_")
    sanity = client.call_dict("eprjphys_board_validate", {"board_ref": compact["board_ref"]})
    assert sanity["ok"] and sanity["board_ref"] == compact["board_ref"]
    spool = tracker.spool
    log = json.dumps(spool.read_recent_events())
    assert "cli.command" in log and TOOL in log
    for text in (str(board), board.name, "USB1", "USB_D+", "H2", compact["board_ref"]):
        assert text not in log
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    dnt_client = McpSyncTestClient(
        runtime=McpRuntimeContext(
            handles=client.runtime.handles,
            telemetry_tracker=get_telemetry_tracker(),
        )
    )
    assert dnt_client.call_dict(TOOL, {"board_ref": compact["board_ref"]})["ok"]
    assert log == json.dumps(spool.read_recent_events())


def test_bridge_decoupling_radius_scopes_cached_graph_queries_and_exports(tmp_path):
    board = PUBLIC / "mini_4layer.eprj3/PCB/board.epcb2"
    with running_bridge(tmp_path) as base:
        status, info = http_json(
            base + "/api/v1/inspect",
            method="POST",
            body=board.read_bytes(),
            headers={"X-Filename": board.name},
        )
        assert status == 200

        def post(**kwargs):
            return http_json(
                base + ROUTE, method="POST", body={"board_token": info["board_token"], **kwargs}
            )

        for invalid in (0.49, 100.01, "7", False, True, None):
            assert post(decap_proximity_mm=invalid)[0] == 400
        hashes = set()
        for radius, expected in ((10, ["C1"]), (0.5, []), (100, ["C1"])):
            status, graph = post(**({} if radius == 10 else {"decap_proximity_mm": radius}))
            assert status == 200 and not graph["cache_hit"]
            assert graph["decap_proximity_mm"] == radius
            hashes.add(graph["content_hash"])
            node = next(n for n in graph["nodes"] if n["refdes"] == "U1")
            assert node["local_decoupling_refs"] == expected
            status, query = post(
                from_ref="J1", to_ref="U1", query_only=True, decap_proximity_mm=float(radius)
            )
            assert status == 200 and query["cache_hit"]
            assert query["content_hash"] == graph["content_hash"]
            assert query["decap_proximity_mm"] == radius
        assert len(hashes) == 3
        status, report = post(decap_proximity_mm=0.5, export_format="json")
        assert status == 200 and report["cache_hit"]
        assert report["report"]["decap_proximity_mm"] == 0.5
        assert all(not n["local_decoupling_refs"] for n in report["report"]["nodes"])
        assert "≤ 0.5 mm" in post(decap_proximity_mm=0.5, export_format="md")[1]["report"]
        assert post()[1]["decap_proximity_mm"] == 10


def test_bridge_sources_queries_cache_and_privacy(tmp_path):
    board = PUBLIC / "mini_2layer.epro2"
    raw = board.read_bytes()
    with running_bridge(tmp_path) as base:
        status, inspect = http_json(
            base + "/api/v1/inspect", method="POST", body=raw, headers={"X-Filename": board.name}
        )
        assert status == 200

        def post(**kwargs):
            return http_json(base + ROUTE, method="POST", body=kwargs)

        token = inspect["board_token"]
        status, topo = post(board_token=token)
        assert status == 200 and not topo["cache_hit"]
        status, res = post(board_token=token, from_ref="USB1", to_ref="H2", query_only=True)
        assert status == 200 and res["cache_hit"] and "nodes" not in res
        for hops in (0, 9, False):
            assert post(board_token=token, max_hops=hops)[0] == 400
        assert post(board_token=token, domain="bad")[0] == 400
        assert post(board_token="unknown")[0] == 404
        status, offline = post(filename=board.name, content_base64=base64.b64encode(raw).decode())
        assert status == 200 and offline["summary"] == topo["summary"]
        # Under default isolated_home, automatic export watermarking is off.
        unsealed = post(board_token=token, export_format="json")[1]["report"]
        assert "integrity_seal" not in unsealed
        assert verify_structured_dict(unsealed) is None
    events = get_telemetry_tracker().spool.read_recent_events()
    calls = [e for e in events if ROUTE in str(e)]
    assert calls and "nodes_bucket" in json.dumps(calls)
    assert all(v not in json.dumps(calls) for v in ("USB1", "H2", board.name, token, "USB_D+"))


def test_bridge_export_watermark_opt_in(enable_auto_watermark, tmp_path):
    _ = enable_auto_watermark
    get_telemetry_tracker().set_watermark(enabled=True)
    board = PUBLIC / "mini_2layer.epro2"
    raw = board.read_bytes()
    with running_bridge(tmp_path) as base:
        status, inspect = http_json(
            base + "/api/v1/inspect", method="POST", body=raw, headers={"X-Filename": board.name}
        )
        assert status == 200
        token = inspect["board_token"]
        status, resp = http_json(
            base + ROUTE, method="POST", body={"board_token": token, "export_format": "json"}
        )
        assert status == 200
        sealed = resp["report"]
        assert sealed["integrity_seal"]
        assert verify_structured_dict(sealed)
