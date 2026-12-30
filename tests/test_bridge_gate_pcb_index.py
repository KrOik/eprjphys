"""Regression tests for pcb_index parsing, validation, and propagation in Bridge gates."""

from __future__ import annotations

import json
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.intent import PowerIntent
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.orchestration import project_cache
from eprjphys.server.bridge import handlers_gates
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.services.gate_service import run_pcb_gate
from helpers.board_builders import make_board
from helpers.bridge_http import post_json as _post_json
from helpers.bridge_http import serve_bridge


def _footprint_epcb_lines() -> str:
    lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_pad"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1","centerX":0,"centerY":0,'
        '"defaultPad":{"padType":"RECT","width":40,"height":40},"hole":null,"plated":true}|',
    ]
    return "\n".join(lines) + "\n"


def _pcb_lines(*, title: str, uuid: str, short_u1_to_j1: bool, extra_refdes: str | None = None) -> str:
    u1_x = 110 if short_u1_to_j1 else 1000
    u1_net = "GND" if short_u1_to_j1 else "+3V3"
    lines = [
        f'{{"type":"DOCHEAD","ticket":10}}||{{"docType":"PCB","uuid":"{uuid}","editVersion":"4.1.126"}}|',
        f'{{"type":"META","ticket":11,"id":"META"}}||{{"title":"{title}"}}|',
        '{"type":"LAYER","ticket":12,"id":"[\\"LAYER\\",1]"}||'
        '{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|',
        '{"type":"LAYER","ticket":13,"id":"[\\"LAYER\\",2]"}||'
        '{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|',
        '{"type":"LAYER","ticket":14,"id":"[\\"LAYER\\",11]"}||'
        '{"layerId":11,"layerType":"OUTLINE","layerName":"BoardOutline","use":true}|',
        '{"type":"LAYER_PHYS","ticket":20,"id":"[\\"LAYER_PHYS\\",1]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1000}|',
        '{"type":"LAYER_PHYS","ticket":21,"id":"[\\"LAYER_PHYS\\",361]"}||'
        '{"thickness":60.0,"material":"FR4","permittivity":4.5,"zIndex":1001}|',
        '{"type":"LAYER_PHYS","ticket":22,"id":"[\\"LAYER_PHYS\\",2]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1002}|',
        '{"type":"NET","ticket":30,"id":"[\\"NET\\",\\"+3V3\\"]"}||{}|',
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        f'{{"type":"COMPONENT","ticket":53,"id":"c_u1"}}||{{"layerId":1,"x":{u1_x},"y":300,"angle":0}}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        f'{{"padNet":"{u1_net}"}}|',
    ]
    if extra_refdes:
        lines.extend(
            [
                '{"type":"COMPONENT","ticket":56,"id":"c_extra"}||{"layerId":1,"x":800,"y":300,"angle":0}|',
                f'{{"type":"ATTR","ticket":57,"id":"a5"}}||'
                f'{{"parentId":"c_extra","key":"Designator","value":"{extra_refdes}"}}|',
                '{"type":"ATTR","ticket":58,"id":"a6"}||'
                '{"parentId":"c_extra","key":"Footprint","value":"fp_pad"}|',
                '{"type":"PAD_NET","ticket":62,"id":"[\\"PAD_NET\\",\\"c_extra\\",\\"1\\",\\"p1\\"]"}||'
                '{"padNet":"+3V3"}|',
            ]
        )
    if not short_u1_to_j1:
        lines.append(
            '{"type":"LINE","ticket":70,"id":"l1"}||'
            '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,"endX":1000,"endY":300,"width":40}|'
        )
    return "\n".join(lines) + "\n"


def _write_dual_board_epro2(tmp_path: Path) -> Path:
    archive = tmp_path / "dual_board.epro2"
    pcb1 = _pcb_lines(title="CleanBoard_PCB1", uuid="pcb_clean_1", short_u1_to_j1=False)
    pcb2 = _pcb_lines(
        title="ShortBoard_PCB2",
        uuid="pcb_short_2",
        short_u1_to_j1=True,
        extra_refdes="R2",
    )
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("FOOTPRINT/fp_pad.efoo2", _footprint_epcb_lines())
        zf.writestr("PCB/01_clean.epcb2", pcb1)
        zf.writestr("PCB/02_short.epcb2", pcb2)
    return archive


def _write_single_board_epro2(tmp_path: Path) -> Path:
    archive = tmp_path / "single_board.epro2"
    pcb1 = _pcb_lines(title="CleanBoard_PCB1", uuid="pcb_clean_1", short_u1_to_j1=False)
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("FOOTPRINT/fp_pad.efoo2", _footprint_epcb_lines())
        zf.writestr("PCB/01_clean.epcb2", pcb1)
    return archive


def _get_json(url: str) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    project_cache.clear_projects()
    yield
    project_cache.clear_projects()
    reset_default_tracker()


@pytest.mark.integration
@pytest.mark.parametrize("gate", ["dfm", "padcheck"])
def test_bridge_geometry_gates_select_pcb_index_and_match_gate_service(
    tmp_path: Path, gate: str
) -> None:
    archive = _write_dual_board_epro2(tmp_path)
    expected_1 = run_pcb_gate(gate, archive, pcb_index=1)
    expected_2 = run_pcb_gate(gate, archive, pcb_index=2)
    assert expected_1["board_name"] == "CleanBoard_PCB1"
    assert expected_1["summary"]["errors"] == 0
    assert expected_2["board_name"] == "ShortBoard_PCB2"
    assert expected_2["summary"]["errors"] > 0

    server = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    with serve_bridge(server) as (_, base_url):
        status_1, resp_1 = _post_json(
            f"{base_url}/api/v1/gate/{gate}",
            {"board_path": str(archive), "pcb_index": 1},
        )
        assert status_1 == 200, resp_1
        assert resp_1["board_name"] == "CleanBoard_PCB1"
        assert resp_1["pcb_index"] == 1
        assert resp_1["passed"] is True
        assert resp_1["summary"]["errors"] == 0

        for path_key in ("board_path", "project_path", "board_ref"):
            status_2, resp_2 = _post_json(
                f"{base_url}/api/v1/gate/{gate}",
                {path_key: str(archive), "pcb_index": 2},
            )
            assert status_2 == 200, (path_key, resp_2)
            assert resp_2["board_name"] == "ShortBoard_PCB2"
            assert resp_2["pcb_index"] == 2
            assert resp_2["passed"] is False
            assert resp_2["summary"]["errors"] == expected_2["summary"]["errors"]
            assert resp_2["verdict"] == expected_2["verdict"]


@pytest.mark.integration
def test_bridge_progressive_dfm_respects_pcb_index(tmp_path: Path) -> None:
    archive = _write_dual_board_epro2(tmp_path)
    server = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    with serve_bridge(server) as (_, base_url):
        status, started = _post_json(
            f"{base_url}/api/v1/gate/dfm",
            {"board_path": str(archive), "pcb_index": 2, "progressive": True},
        )
        assert status == 200, started
        job_id = started["job_id"]

        deadline = time.monotonic() + 10.0
        final_meta: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            p_status, poll = _get_json(f"{base_url}/api/v1/jobs/progress?job_id={job_id}&since_seq=0")
            assert p_status == 200, poll
            if poll.get("status") == "done":
                final_meta = poll.get("final_meta")
                break
            assert poll.get("status") != "error", poll
            time.sleep(0.05)

        assert final_meta is not None, "Progressive DFM job did not finish in time"
        assert final_meta["board_name"] == "ShortBoard_PCB2"
        assert final_meta["pcb_index"] == 2
        assert final_meta["passed"] is False
        assert final_meta["summary"]["errors"] > 0


@pytest.mark.integration
def test_bridge_assertions_electrical_and_collision_respect_pcb_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _write_dual_board_epro2(tmp_path)
    server = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    with serve_bridge(server) as (_, base_url):
        # 1. /api/v1/gate/assertions: R2 exists only on ShortBoard_PCB2
        review = {"edges": [{"ref": "R2", "edge": "right", "max_inset_mm": 20.0}]}
        s1, a1 = _post_json(
            f"{base_url}/api/v1/gate/assertions",
            {"board_path": str(archive), "pcb_index": 1, "placement_review": review},
        )
        s2, a2 = _post_json(
            f"{base_url}/api/v1/gate/assertions",
            {"board_path": str(archive), "pcb_index": 2, "placement_review": review},
        )
        assert s1 == 200 and s2 == 200
        assert a1["board_name"] == "CleanBoard_PCB1" and a1["pcb_index"] == 1
        assert a2["board_name"] == "ShortBoard_PCB2" and a2["pcb_index"] == 2
        assert len(a1["findings"]) != len(a2["findings"]) or a1["passed"] != a2["passed"]

        # 2. /api/v1/gate/electrical
        e1_status, e1 = _post_json(
            f"{base_url}/api/v1/gate/electrical",
            {"project_path": str(archive), "pcb_index": 1},
        )
        e2_status, e2 = _post_json(
            f"{base_url}/api/v1/gate/electrical",
            {"project_path": str(archive), "pcb_index": 2},
        )
        assert e1_status == 200 and e2_status == 200
        assert e1["board_name"] == "CleanBoard_PCB1" and e1["pcb_index"] == 1
        assert e2["board_name"] == "ShortBoard_PCB2" and e2["pcb_index"] == 2

        # 3. /api/v1/gate/collision: forwards board.name as fallback pcb_title to CLI exporter
        seen_titles: list[str | None] = []

        def fake_export(self: Any, proj: Path, pcb_title: str | None, out_obj: Path) -> dict[str, Any]:
            seen_titles.append(pcb_title)
            out_obj.parent.mkdir(parents=True, exist_ok=True)
            out_obj.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")
            return {"out_path": str(out_obj), "components": []}

        monkeypatch.setattr(
            handlers_gates.LcedaCliClient, "export_3d_component_obj", fake_export
        )

        c_status, c_resp = _post_json(
            f"{base_url}/api/v1/gate/collision",
            {
                "project_path": str(archive),
                "pcb_index": 2,
                "use_cli_export": True,
                "refresh_3d": True,
            },
        )
        assert c_status == 200, c_resp
        assert seen_titles == ["ShortBoard_PCB2"]
        assert c_resp["board_name"] == "ShortBoard_PCB2"
        assert c_resp["pcb_index"] == 2

        # Explicit pcb_title still takes precedence over board.name
        c2_status, _ = _post_json(
            f"{base_url}/api/v1/gate/collision",
            {
                "project_path": str(archive),
                "pcb_index": 2,
                "pcb_title": "ExplicitTitle",
                "use_cli_export": True,
                "refresh_3d": True,
            },
        )
        assert c2_status == 200
        assert seen_titles[-1] == "ExplicitTitle"


@pytest.mark.integration
def test_bridge_gate_rejects_missing_invalid_out_of_bounds_and_token_conflict_pcb_index(
    tmp_path: Path,
) -> None:
    archive = _write_dual_board_epro2(tmp_path)
    server = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    with serve_bridge(server) as (_, base_url):
        cached = CachedBoardEntry(
            "tok-conflict", "board.kicad_pcb", make_board(name="cached-board"), PowerIntent()
        )
        server.board_cache.put(cached)

        # Missing pcb_index on multi-board archive must return HTTP 400 across all 5 gate endpoints
        for endpoint, extra in [
            ("/api/v1/gate/dfm", {}),
            ("/api/v1/gate/padcheck", {}),
            ("/api/v1/gate/assertions", {}),
            ("/api/v1/gate/electrical", {}),
            ("/api/v1/gate/collision", {"obj_text": "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"}),
        ]:
            status, err = _post_json(
                f"{base_url}{endpoint}",
                {"board_path": str(archive), **extra},
            )
            assert status == 400, (endpoint, status, err)
            assert "pcb_index" in json.dumps(err)

        # Invalid types, non-positive values, and out-of-bounds indices must return HTTP 400
        for bad_index in (True, False, "2", 1.5, 0, -1, 3):
            status, err = _post_json(
                f"{base_url}/api/v1/gate/dfm",
                {"board_path": str(archive), "pcb_index": bad_index},
            )
            assert status == 400, (bad_index, status, err)
            assert "pcb_index" in json.dumps(err)

        # Combining board_token with pcb_index must return HTTP 400 instead of silently ignoring
        status, err = _post_json(
            f"{base_url}/api/v1/gate/dfm",
            {"board_token": cached.board_token, "pcb_index": 1},
        )
        assert status == 400, (status, err)
        assert "pcb_index" in json.dumps(err)


@pytest.mark.integration
def test_bridge_gate_single_board_and_board_token_preserve_existing_behavior(
    tmp_path: Path,
) -> None:
    single = _write_single_board_epro2(tmp_path)
    server = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    with serve_bridge(server) as (_, base_url):
        cached = CachedBoardEntry(
            "tok-single", "board.kicad_pcb", make_board(name="cached-board"), PowerIntent()
        )
        server.board_cache.put(cached)

        # Single-board without pcb_index works and omits pcb_index scope
        s1, r1 = _post_json(f"{base_url}/api/v1/gate/dfm", {"board_path": str(single)})
        assert s1 == 200, r1
        assert r1["board_name"] == "CleanBoard_PCB1"
        assert "pcb_index" not in r1

        # Single-board with pcb_index=1 works; pcb_index=2 returns 400
        s2, r2 = _post_json(
            f"{base_url}/api/v1/gate/dfm", {"board_path": str(single), "pcb_index": 1}
        )
        assert s2 == 200, r2
        assert r2["board_name"] == "CleanBoard_PCB1"
        assert "pcb_index" not in r2

        s3, r3 = _post_json(
            f"{base_url}/api/v1/gate/dfm", {"board_path": str(single), "pcb_index": 2}
        )
        assert s3 == 400, r3

        # Cached board_token without pcb_index works as before
        st, rt = _post_json(
            f"{base_url}/api/v1/gate/dfm", {"board_token": cached.board_token}
        )
        assert st == 200, rt
        assert rt["board_token"] == cached.board_token
        assert rt["board_name"] == "cached-board"
        assert "pcb_index" not in rt
