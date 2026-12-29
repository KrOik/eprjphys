"""Stage 3 end-to-end contract tests for HTTP Bridge, Pipeline, Power Tree, and ResultPages.

Covers all 6 FE/BE/Bridge contract fixes:
1. `pipeline.intent_to_dict` / `intent_from_dict` preserving all Stage 2B fields
   on `rails[]`, `devices[]`, `regulators[]`, `series_links[]`, and `loads[]`.
2. `POST /api/v1/integrity` supporting `action="autofill"` and `action="hydrate"`
   without `files` via `autofill_preview()`, while keeping `action="hydrate"` WITH
   `files` working identically for Touchstone/SPICE/PDN model hydration.
3. `http_bridge._build_rails_payload()` & `/api/v1/inspect` exposing
   `suggested_current_a`, `supply_limit_a`, `field_provenance`,
   `voltage_provenance`, and `current_provenance`.
4. `http_bridge._handle_thermal()` passing `entry._pins` as `pinout` to
   `thermal_catalog()`.
5. `solvers/power_tree.solve_power_tree()` carrying `dropout_v`, `input_range_v`,
   `dc_accuracy_pct_or_v`, `loop_bandwidth_hz`, `iout_max_a`, and `field_provenance`
   on `regulators[]` output rows.
6. `server/result_pages.ResultPages.channel()` preserving `profile` and
   `profile_source` on multi-lane summary rows (`lazy_lanes: true`).
"""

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

from eprjphys.core.component_models import LoadGroupIntent
from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    RegulatorIntent,
    SeriesLinkIntent,
)
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
)
from eprjphys.demo import demo_board_bytes
from eprjphys.pipeline import (
    intent_from_dict,
    intent_to_dict,
    preview_autofill,
    preview_hydrate,
)
from eprjphys.server import thermal_study
from eprjphys.server.http_bridge import _build_rails_payload, create_bridge_server
from eprjphys.server.result_pages import ResultPages
from eprjphys.solvers.power_tree import solve_power_tree


@contextmanager
def _running_bridge(tmp_path: Path) -> Iterator[tuple[str, Any]]:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        cache_dir=tmp_path / "cache",
        quiet=True,
    )
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}", server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "POST",
    payload: dict[str, Any] | None = None,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    hdrs = dict(headers or {})
    if raw_body is not None:
        body = raw_body
    elif payload is not None:
        body = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    else:
        body = None
    req = urllib.request.Request(f"{base_url}{path}", data=body, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _mini_power_tree_board() -> BoardGeometry:
    outline = BoardOutline(
        exterior_mm=((0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0)),
    )
    stackup = [
        StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
        StackupLayer(
            name="Core",
            index=1,
            kind="dielectric",
            thickness_m=1.53e-3,
            material="FR4",
            permittivity=4.4,
        ),
        StackupLayer(name="BottomLayer", index=2, kind="copper", thickness_m=35e-6),
    ]
    polygons = [
        CopperPolygon(
            net="5V",
            layer="TopLayer",
            exterior_mm=((1.0, 1.0), (14.0, 1.0), (14.0, 19.0), (1.0, 19.0)),
        ),
        CopperPolygon(
            net="3V3",
            layer="TopLayer",
            exterior_mm=((16.0, 1.0), (29.0, 1.0), (29.0, 19.0), (16.0, 19.0)),
        ),
        CopperPolygon(
            net="GND",
            layer="BottomLayer",
            exterior_mm=((1.0, 1.0), (29.0, 1.0), (29.0, 19.0), (1.0, 19.0)),
        ),
    ]
    pads = [
        Pad(
            refdes="J1",
            pin="1",
            net="5V",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=10.0,
            width_mm=1.6,
            height_mm=1.6,
            drill_mm=0.8,
        ),
        Pad(
            refdes="J1",
            pin="2",
            net="GND",
            layer="BottomLayer",
            x_mm=4.0,
            y_mm=14.0,
            width_mm=1.6,
            height_mm=1.6,
            drill_mm=0.8,
        ),
        Pad(
            refdes="U1",
            pin="3",
            net="5V",
            layer="TopLayer",
            x_mm=12.0,
            y_mm=10.0,
            width_mm=1.4,
            height_mm=1.4,
        ),
        Pad(
            refdes="U1",
            pin="2",
            net="3V3",
            layer="TopLayer",
            x_mm=18.0,
            y_mm=10.0,
            width_mm=1.4,
            height_mm=1.4,
        ),
        Pad(
            refdes="U1",
            pin="1",
            net="GND",
            layer="BottomLayer",
            x_mm=15.0,
            y_mm=14.0,
            width_mm=1.4,
            height_mm=1.4,
            drill_mm=0.6,
        ),
        Pad(
            refdes="U2",
            pin="1",
            net="3V3",
            layer="TopLayer",
            x_mm=26.0,
            y_mm=10.0,
            width_mm=1.4,
            height_mm=1.4,
        ),
        Pad(
            refdes="U2",
            pin="2",
            net="GND",
            layer="BottomLayer",
            x_mm=26.0,
            y_mm=14.0,
            width_mm=1.4,
            height_mm=1.4,
            drill_mm=0.6,
        ),
    ]
    components = [
        Component(
            refdes="J1",
            component_id="c1",
            value="USB_5V",
            footprint="CONN_2P",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=12.0,
        ),
        Component(
            refdes="U1",
            component_id="c2",
            value="AMS1117-3.3",
            footprint="SOT-223",
            layer="TopLayer",
            x_mm=15.0,
            y_mm=10.0,
        ),
        Component(
            refdes="U2",
            component_id="c3",
            value="STM32F103C8T6",
            footprint="LQFP-48",
            layer="TopLayer",
            x_mm=26.0,
            y_mm=12.0,
        ),
    ]
    nets = {
        "5V": NetInfo(name="5V", is_power=True),
        "3V3": NetInfo(name="3V3", is_power=True),
        "GND": NetInfo(name="GND", is_ground=True),
    }
    return BoardGeometry(
        name="mini_tree",
        outline=outline,
        stackup=stackup,
        nets=nets,
        pads=pads,
        polygons=polygons,
        components=components,
    )


# ---------------------------------------------------------------------------
# Bug #1: intent_to_dict / intent_from_dict round-trip of all Stage 2B fields
# ---------------------------------------------------------------------------


def test_intent_roundtrip_preserves_all_stage2b_fields() -> None:
    rail_fp = {
        "nominal_voltage_v": {
            "value": 3.3,
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "AMS1117-3.3 fixed 3.3 V output",
        },
        "suggested_current_a": {
            "value": 0.35,
            "source": "power_tree_derived",
            "confidence": "medium",
            "basis": "Sum of downstream loads (U2 0.35 A)",
        },
    }
    dev_fp = {
        "theta_ja_c_per_w": {
            "value": 62.0,
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "AMS1117 SOT-223 RthJA",
        },
        "estimated_dissipation_w": {
            "value": 0.595,
            "source": "power_tree_derived",
            "confidence": "medium",
            "basis": "(5.0-3.3)*0.35 W",
        },
    }
    reg_fp = {
        "dropout_v": {
            "value": 1.1,
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "AMS1117 DS",
        },
        "input_range_v": {
            "value": [4.5, 15.0],
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "AMS1117 DS",
        },
        "iout_max_a": {
            "value": 1.0,
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "AMS1117 DS",
        },
    }
    link_fp = {
        "resistance_ohm": {
            "value": 0.12,
            "source": "datasheet_catalog",
            "confidence": "medium",
            "basis": "BLM18PG121SN1",
        },
    }
    load_fp = {
        "current_a": {
            "value": 0.35,
            "source": "datasheet_catalog",
            "confidence": "medium",
            "basis": "STM32F103 active",
        },
        "vtol_pct": {
            "value": 5.0,
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "STM32F103 DS",
        },
    }

    intent = PowerIntent(
        schema_version="0.2",
        ambient_temp_c=25.0,
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="3V3",
                nominal_voltage_v=3.3,
                max_current_a=None,
                suggested_current_a=0.35,
                supply_limit_a=1.0,
                source_refs=["U1"],
                load_refs=["U2"],
                field_provenance=rail_fp,
            )
        ],
        devices=[
            DevicePowerIntent(
                refdes="U1",
                dissipation_w=None,
                estimated_dissipation_w=0.595,
                power_source="power_tree_derived",
                power_confidence="medium",
                power_basis="LDO (5.0-3.3)V * 0.35A",
                theta_ja_c_per_w=62.0,
                thermal_source="datasheet_catalog",
                thermal_basis="AMS1117-3.3 DS SOT-223",
                tj_max_c=125.0,
                field_provenance=dev_fp,
            )
        ],
        regulators=[
            RegulatorIntent(
                refdes="U1",
                output_net="3V3",
                voltage_v=3.3,
                kind="ldo",
                input_net="5V",
                dropout_v=1.1,
                input_range_v=[4.5, 15.0],
                dc_accuracy_pct_or_v="1.5%",
                loop_bandwidth_hz=30e3,
                iout_max_a=1.0,
                field_provenance=reg_fp,
            )
        ],
        series_links=[
            SeriesLinkIntent(
                refdes="FB1",
                input_net="3V3",
                output_net="3V3A",
                resistance_ohm=0.12,
                esl_h=1.2e-9,
                field_provenance=link_fp,
            )
        ],
        loads=[
            LoadGroupIntent(refdes="U2", net="3V3", current_a=0.35),
        ],
        analysis={
            "inference": {
                "method": "auto_power_v1",
                "load_provenance": {"U2.3V3": load_fp},
            }
        },
    )

    serialized = intent_to_dict(intent, include_notes=True)

    # Verify intent_to_dict preserved every Stage 2B field.
    r_out = serialized["rails"][0]
    assert r_out["suggested_current_a"] == pytest.approx(0.35)
    assert r_out["supply_limit_a"] == pytest.approx(1.0)
    assert r_out["field_provenance"] == rail_fp

    d_out = serialized["devices"][0]
    assert d_out["estimated_dissipation_w"] == pytest.approx(0.595)
    assert d_out["power_source"] == "power_tree_derived"
    assert d_out["power_confidence"] == "medium"
    assert d_out["power_basis"] == "LDO (5.0-3.3)V * 0.35A"
    assert d_out["thermal_source"] == "datasheet_catalog"
    assert d_out["thermal_basis"] == "AMS1117-3.3 DS SOT-223"
    assert d_out["field_provenance"] == dev_fp

    reg_out = serialized["regulators"][0]
    assert reg_out["dropout_v"] == pytest.approx(1.1)
    assert reg_out["input_range_v"] == [4.5, 15.0]
    assert reg_out["dc_accuracy_pct_or_v"] == "1.5%"
    assert reg_out["loop_bandwidth_hz"] == pytest.approx(30e3)
    assert reg_out["iout_max_a"] == pytest.approx(1.0)
    assert reg_out["field_provenance"] == reg_fp

    link_out = serialized["series_links"][0]
    assert link_out["field_provenance"] == link_fp

    load_out = serialized["loads"][0]
    assert load_out["field_provenance"] == load_fp

    # Round-trip through intent_from_dict (full payload).
    parsed, _ = intent_from_dict(serialized)
    assert parsed.rails[0].suggested_current_a == pytest.approx(0.35)
    assert parsed.rails[0].supply_limit_a == pytest.approx(1.0)
    assert parsed.rails[0].field_provenance == rail_fp
    assert parsed.devices[0].estimated_dissipation_w == pytest.approx(0.595)
    assert parsed.devices[0].power_source == "power_tree_derived"
    assert parsed.devices[0].power_confidence == "medium"
    assert parsed.devices[0].power_basis == "LDO (5.0-3.3)V * 0.35A"
    assert parsed.devices[0].thermal_source == "datasheet_catalog"
    assert parsed.devices[0].thermal_basis == "AMS1117-3.3 DS SOT-223"
    assert parsed.devices[0].field_provenance == dev_fp
    assert parsed.regulators[0].dropout_v == pytest.approx(1.1)
    assert parsed.regulators[0].input_range_v == [4.5, 15.0]
    assert parsed.regulators[0].iout_max_a == pytest.approx(1.0)
    assert parsed.regulators[0].field_provenance == reg_fp
    assert parsed.series_links[0].field_provenance == link_fp

    # Round-trip loads[].field_provenance even when `analysis` is omitted from POST body.
    no_analysis_payload = {k: v for k, v in serialized.items() if k != "analysis"}
    parsed_no_analysis, _ = intent_from_dict(no_analysis_payload)
    reserialized = intent_to_dict(parsed_no_analysis)
    assert reserialized["loads"][0]["field_provenance"] == load_fp


# ---------------------------------------------------------------------------
# Bug #2: /api/v1/integrity autofill & hydrate without files vs with files
# ---------------------------------------------------------------------------


def test_pipeline_preview_autofill_and_hydrate_dispatch() -> None:
    board = _mini_power_tree_board()
    af = preview_autofill(board)
    assert af["ok"] is True
    assert isinstance(af["autofill_provenance"], dict)
    assert isinstance(af["victim_candidates"], list)
    assert isinstance(af["draft_intent"], dict)
    assert af["intent"] == af["draft_intent"]
    assert isinstance(af["regulators"], list)
    assert isinstance(af["loads"], list)
    assert isinstance(af["switchers"], list)

    # preview_hydrate with empty/None files + board delegates cleanly to autofill_preview.
    hyd_none = preview_hydrate(None, None, None, board=board)
    assert hyd_none["ok"] is True
    assert "autofill_provenance" in hyd_none
    assert "victim_candidates" in hyd_none
    assert "draft_intent" in hyd_none

    hyd_empty = preview_hydrate([], None, None, board=board)
    assert hyd_empty["ok"] is True
    assert "autofill_provenance" in hyd_empty

    # Without board, empty files still raises ValueError.
    with pytest.raises(ValueError, match="Select 1..128 model files"):
        preview_hydrate([], None, None)


@pytest.mark.integration
def test_http_bridge_integrity_autofill_hydrate_and_inspect_rails(tmp_path: Path) -> None:
    with _running_bridge(tmp_path) as (base_url, _server):
        status, insp = _http_json(
            base_url,
            "/api/v1/inspect?filename=demo.epro2",
            method="POST",
            raw_body=demo_board_bytes(),
        )
        assert status == 200
        token = insp["board_token"]
        assert isinstance(insp["rails"], list) and insp["rails"]
        for rail in insp["rails"]:
            assert "suggested_current_a" in rail
            assert "supply_limit_a" in rail
            assert "field_provenance" in rail

        # Bug #2a: action="hydrate" without `files` returns 200 with autofill_preview fields.
        st_hyd, resp_hyd = _http_json(
            base_url,
            "/api/v1/integrity",
            payload={"board_token": token, "action": "hydrate"},
        )
        assert st_hyd == 200
        assert resp_hyd["ok"] is True
        assert resp_hyd["board_token"] == token
        assert isinstance(resp_hyd["autofill_provenance"], dict)
        assert isinstance(resp_hyd["victim_candidates"], list)
        assert isinstance(resp_hyd["draft_intent"], dict)
        assert isinstance(resp_hyd["intent"], dict)
        assert isinstance(resp_hyd["regulators"], list)
        assert isinstance(resp_hyd["loads"], list)
        assert isinstance(resp_hyd["switchers"], list)

        # Bug #2b: action="hydrate" with empty `files: []` also returns 200.
        st_empty, resp_empty = _http_json(
            base_url,
            "/api/v1/integrity",
            payload={"board_token": token, "action": "hydrate", "files": []},
        )
        assert st_empty == 200
        assert "autofill_provenance" in resp_empty
        assert "victim_candidates" in resp_empty

        # Bug #2c: action="autofill" returns 200 with the same autofill_preview structure.
        st_af, resp_af = _http_json(
            base_url,
            "/api/v1/integrity",
            payload={"board_token": token, "action": "autofill"},
        )
        assert st_af == 200
        assert resp_af["ok"] is True
        assert isinstance(resp_af["autofill_provenance"], dict)
        assert isinstance(resp_af["victim_candidates"], list)
        assert isinstance(resp_af["draft_intent"], dict)

        # Bug #2d: action="hydrate" WITH `files` still hydrates Touchstone/PDN JSON identically.
        pdn_file = {
            "name": "bench.pdn.json",
            "text": json.dumps(
                {
                    "sources": [{"refdes": "J1", "net": "5V", "voltage": 5.0, "confirmed": True}],
                    "capacitors": {"C99": {"nominal_f": 1e-5}},
                }
            ),
        }
        st_files, resp_files = _http_json(
            base_url,
            "/api/v1/integrity",
            payload={"board_token": token, "action": "hydrate", "files": [pdn_file]},
        )
        assert st_files == 200
        assert resp_files["ok"] is True
        assert "C99" in resp_files["intent"]["models"]["capacitors"]
        assert all(
            not r.get("confirmed")
            for r in resp_files["intent"]["regulators"]
            if r.get("refdes") == "J1" and r.get("output_net") == "5V"
        )

        # Invalid non-list `files` still returns HTTP 400.
        st_bad, _ = _http_json(
            base_url,
            "/api/v1/integrity",
            payload={"board_token": token, "action": "hydrate", "files": "not-a-list"},
        )
        assert st_bad == 400

        status, invalid_model = _http_json(
            base_url,
            "/api/v1/integrity",
            payload={
                "board_token": token,
                "action": "hydrate",
                "files": [{"name": "capacitor.zzz", "text": "unsupported"}],
            },
        )
        assert status == 400
        assert "capacitor.zzz" in invalid_model["user_message"]
        assert "JSON/YAML 功率树、Touchstone 或 SPICE" in invalid_model["user_message"]
        assert invalid_model["technical_detail"] == "Unsupported power intent input .zzz"


# ---------------------------------------------------------------------------
# Bug #4: _build_rails_payload includes suggested_current_a & provenance
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_build_rails_payload_exposes_suggested_current_and_provenance() -> None:
    board = _mini_power_tree_board()
    v_prov = {
        "value": 3.3,
        "source": "datasheet_catalog",
        "confidence": "high",
        "basis": "AMS1117-3.3",
    }
    i_prov = {
        "value": 0.42,
        "source": "power_tree_derived",
        "confidence": "medium",
        "basis": "U2 load",
    }
    inf_v_prov = {
        "value": 5.0,
        "source": "net_name",
        "confidence": "high",
        "basis": "Net name 5V",
    }
    inf_i_prov = {
        "value": 0.45,
        "source": "power_tree_derived",
        "confidence": "medium",
        "basis": "Reflected 3V3",
    }

    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="3V3",
                nominal_voltage_v=3.3,
                max_current_a=None,
                suggested_current_a=0.42,
                supply_limit_a=1.0,
                source_refs=["U1"],
                load_refs=["U2"],
                field_provenance={
                    "nominal_voltage_v": v_prov,
                    "suggested_current_a": i_prov,
                },
            ),
            PowerRailIntent(
                net="5V",
                nominal_voltage_v=5.0,
                max_current_a=None,
                suggested_current_a=0.45,
                supply_limit_a=2.0,
                source_refs=["J1"],
                load_refs=["U1"],
            ),
        ],
        analysis={
            "inference": {
                "voltage_provenance": {"5V": inf_v_prov},
                "current_provenance": {"5V": inf_i_prov},
            }
        },
    )

    rails, _default = _build_rails_payload(board, intent)
    by_net = {r["net"]: r for r in rails}

    r33 = by_net["3V3"]
    assert r33["suggested_current_a"] == pytest.approx(0.42)
    assert r33["supply_limit_a"] == pytest.approx(1.0)
    assert r33["field_provenance"]["nominal_voltage_v"] == v_prov
    assert r33["field_provenance"]["suggested_current_a"] == i_prov
    assert r33["voltage_provenance"] == v_prov
    assert r33["current_provenance"] == i_prov

    r5 = by_net["5V"]
    assert r5["suggested_current_a"] == pytest.approx(0.45)
    assert r5["supply_limit_a"] == pytest.approx(2.0)
    assert r5["voltage_provenance"] == inf_v_prov
    assert r5["current_provenance"] == inf_i_prov


# ---------------------------------------------------------------------------
# Thermal pinout pass-through in /api/v1/board/thermal
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_http_bridge_thermal_catalog_passes_entry_pinout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[Any] = []
    real_catalog = thermal_study.thermal_catalog

    def spy_thermal_catalog(board: Any, *, pinout: Any = None, **kwargs: Any) -> dict[str, Any]:
        captured.append(pinout)
        return real_catalog(board, pinout=pinout, **kwargs)

    monkeypatch.setattr(thermal_study, "thermal_catalog", spy_thermal_catalog)

    with _running_bridge(tmp_path) as (base_url, server):
        status, insp = _http_json(
            base_url,
            "/api/v1/inspect?filename=demo.epro2",
            method="POST",
            raw_body=demo_board_bytes(),
        )
        assert status == 200
        token = insp["board_token"]
        entry = server.board_cache.get(token)
        assert entry is not None
        sentinel_pins = entry._pins
        assert sentinel_pins is not None

        st_th, resp_th = _http_json(
            base_url,
            "/api/v1/board/thermal",
            payload={"board_token": token, "catalog": True},
        )
        assert st_th == 200
        assert resp_th["ok"] is True
        assert captured == [sentinel_pins]


# ---------------------------------------------------------------------------
# Bug #5: power_tree dc.regulators[] carries Stage 2B regulator metadata
# ---------------------------------------------------------------------------


def test_power_tree_regulators_include_stage2b_specs_and_provenance() -> None:
    board = _mini_power_tree_board()
    ldo_fp = {
        "dropout_v": {
            "value": 1.1,
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "AMS1117 DS",
        },
        "input_range_v": {
            "value": [4.5, 15.0],
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "AMS1117 DS",
        },
        "iout_max_a": {
            "value": 1.0,
            "source": "datasheet_catalog",
            "confidence": "high",
            "basis": "AMS1117 DS",
        },
    }
    intent = PowerIntent(
        ground_nets=["GND"],
        regulators=[
            RegulatorIntent(refdes="J1", output_net="5V", voltage_v=5.0, kind="source"),
            RegulatorIntent(
                refdes="U1",
                output_net="3V3",
                voltage_v=3.3,
                kind="ldo",
                input_net="5V",
                dropout_v=1.1,
                input_range_v=[4.5, 15.0],
                dc_accuracy_pct_or_v="1.5%",
                loop_bandwidth_hz=30e3,
                iout_max_a=1.0,
                field_provenance=ldo_fp,
                confirmed=False,
            ),
        ],
        loads=[LoadGroupIntent(refdes="U2", net="3V3", current_a=0.25, ground_net="GND")],
    )

    res, _fields, _temp = solve_power_tree(board, intent, dx_mm=1.0)
    by_ref = {row["refdes"]: row for row in res["regulators"]}

    u1 = by_ref["U1"]
    assert u1["dropout_v"] == pytest.approx(1.1)
    assert u1["input_range_v"] == [4.5, 15.0]
    assert u1["dc_accuracy_pct_or_v"] == "1.5%"
    assert u1["loop_bandwidth_hz"] == pytest.approx(30e3)
    assert u1["iout_max_a"] == pytest.approx(1.0)
    assert u1["field_provenance"] == ldo_fp

    # Source regulator without dropout/input_range emits None / {} cleanly.
    j1 = by_ref["J1"]
    assert j1["dropout_v"] is None
    assert j1["input_range_v"] is None
    assert j1["field_provenance"] == {}


# ---------------------------------------------------------------------------
# Bug #6: result_pages.channel preserves profile & profile_source on multi-lane
# ---------------------------------------------------------------------------


def test_result_pages_channel_preserves_profile_on_multi_lane_summary() -> None:
    pages = ResultPages()
    lanes = [
        {
            "nets": ["USB_DP", "USB_DM"],
            "verdict": "PASS",
            "insertion_loss_db": 0.42,
            "skew_ps": 1.2,
            "eye": {"height_mv": 320.0},
            "profile": {
                "name": "USB 2.0 HS",
                "standard": "USB 2.0",
                "source": "interface_profile",
                "basis": "Matched CH334 PHY",
            },
            "profile_source": "interface_profile",
            "tdr": {"z_ohm": [90.0, 89.5]},
            "sbr": {"bits": [1, 0, 1]},
        },
        {
            "nets": ["ETH_TXP", "ETH_TXN"],
            "verdict": "WARN",
            "insertion_loss_db": 1.15,
            "skew_ps": 3.5,
            "eye": {"height_mv": 280.0},
            "profile": {
                "name": "1000BASE-T",
                "standard": "IEEE 802.3",
                "source": "interface_profile",
                "basis": "Matched RTL8211F PHY",
            },
            "tdr": {"z_ohm": [100.0, 99.0]},
            "sbr": {"bits": [0, 1, 0]},
        },
    ]

    summarized = pages.channel("vault1", "tok1", {"lanes": lanes, "skipped": []})
    assert "lane_page_id" in summarized
    assert len(summarized["lanes"]) == 2

    row0, row1 = summarized["lanes"]
    assert row0["profile"] == lanes[0]["profile"]
    assert row0["profile_source"] == "interface_profile"
    assert "tdr" not in row0 and "sbr" not in row0

    assert row1["profile"] == lanes[1]["profile"]
    assert "profile_source" not in row1
    assert "tdr" not in row1

    # Full lane remains intact in page storage.
    assert pages.read("vault1", "tok1", "channel", summarized["lane_page_id"], 0) == lanes[0]
    assert pages.read("vault1", "tok1", "channel", summarized["lane_page_id"], 1) == lanes[1]
