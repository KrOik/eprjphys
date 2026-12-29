"""Check real Joule heating and retain open-circuit detection in the return graph."""

import pytest

from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry, BoardOutline, CopperPolygon, Pad, StackupLayer
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.http_bridge import create_bridge_server
from test_bridge_v03 import _post_json, _serve


@pytest.fixture
def thermal_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(server) as (_, url):
        yield server, url


@pytest.mark.parametrize(
    ("net", "voltage", "source", "load", "amps"),
    [("+5V", 5, "USB1", "LDO1", 0.3), ("3V3", 3.3, "LDO1", "U1", 0.004)],
)
def test_demo_return_copper_heats_at_default_and_finer_spacing(
    thermal_bridge,
    net,
    voltage,
    source,
    load,
    amps,
):
    _, url = thermal_bridge
    status, inspected = _post_json(url + "/api/v1/inspect", {"sample": "builtin"})
    assert status == 200, inspected
    endpoint = url + "/api/v1/board/thermal"
    request = dict(
        board_token=inspected["board_token"],
        ambient_temp_c=25,
        devices=[dict(refdes="U1", dissipation_w=0.3)],
        stage="temperature",
        joule=True,
        net=net,
        source_refs=[source],
        sink_refs=[load],
        voltage_v=voltage,
        current_a=amps,
    )
    status, supply_only = _post_json(endpoint, dict(request, dx_mm=0.5, include_loop_gnd=False))
    assert status == 200, supply_only
    assert supply_only["ground_joule_power_w"] == 0
    assert supply_only["return_net"] is None

    for pitch in (0.5, 0.25):
        status, coupled = _post_json(endpoint, dict(request, dx_mm=pitch, include_loop_gnd=True))
        assert status == 200, coupled
        assert coupled["dx_mm"] == pytest.approx(pitch)
        assert coupled["return_net"] == "GND"
        assert coupled["ground_joule_power_w"] > 0
        assert coupled["supply_joule_power_w"] > 0
        assert coupled["joule_power_w"] == pytest.approx(
            coupled["ground_joule_power_w"] + coupled["supply_joule_power_w"]
        )
        assert coupled["heat_balance_ok"] and coupled["feedback_converged"]
        if pitch == 0.5:
            assert coupled["joule_power_w"] > supply_only["joule_power_w"]


def _rectangle(x0, y0, x1, y1):
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


@pytest.mark.parametrize("loads", [["U2"], ["U1", "U2"]])
def test_subcell_ground_gap_rejects_a_load_with_no_return(thermal_bridge, loads):
    server, url = thermal_bridge
    board = BoardGeometry(
        "Open return",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        outline=BoardOutline(_rectangle(0, 0, 6, 3)),
        polygons=[
            CopperPolygon("3V3", "Top", _rectangle(0.5, 0.75, 5.5, 1.25)),
            # The 20 µm insulating gap is wholly inside one 0.5 mm cell.
            CopperPolygon("GND", "Top", _rectangle(0.5, 1.75, 3.19, 2.25)),
            CopperPolygon("GND", "Top", _rectangle(3.21, 1.75, 5.5, 2.25)),
        ],
        pads=[
            Pad(ref, pin, net, "Top", x, y, 0.4, 0.4)
            for ref, x in (("J1", 1), ("U1", 2), ("U2", 5))
            for pin, net, y in (("1", "3V3", 1), ("2", "GND", 2))
        ],
    )
    with vault_key_scope(server.ephemeral_vault_key):
        server.board_cache.put(CachedBoardEntry("open", "open.epro2", board, PowerIntent()))

    endpoint = url + "/api/v1/board/thermal"
    request = dict(
        board_token="open",
        stage="temperature",
        devices=[],
        dx_mm=0.5,
        joule=True,
        current_a=0.3,
        net="3V3",
        source_refs=["J1"],
        sink_refs=loads,
    )
    status, supply_only = _post_json(endpoint, dict(request, include_loop_gnd=False))
    assert status == 200, supply_only

    status, open_loop = _post_json(endpoint, dict(request, include_loop_gnd=True))
    assert status == 400, open_loop
    assert open_loop["error_code"] == "GROUND_RETURN_DISCONNECTED"
    assert "回流网络 GND" in open_loop["user_message"]
    assert "负载 U2" in open_loop["user_message"]
    assert "不连通" in open_loop["user_message"]
