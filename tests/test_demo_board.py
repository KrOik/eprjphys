"""Built-in official example board: package data, inspect/intent loading, and analysis loop."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import DEMO_BOARD_FILENAME, demo_board_bytes, demo_board_path, demo_intent_text
from eprjphys.pipeline import run_integrity
from eprjphys.server import http_bridge
from eprjphys.server.bridge.handlers_board import _integrity_sweep_config
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.vcs.archive import read_board_bytes


@contextmanager
def _running_bridge() -> Iterator[str]:
    server = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def _post(base: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120.0) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_demo_board_package_data_parses_official_stm32_board() -> None:
    assert demo_board_bytes()[:2] == b"PK"
    intent = demo_intent_text()
    assert "+5V" in intent and "3V3" in intent
    board = load_board(demo_board_path())
    assert len(board.copper_layers()) == 2
    assert {"+5V", "3V3", "GND", "USB_D+_PA12", "USB_D-_PA11"} <= set(board.nets)
    assert len(board.components) >= 30
    assert len(board.vias) >= 100
    assert not board.nets["PA14/SWCLK"].is_high_speed


@pytest.mark.parametrize("dx_mm", [0.2, 0.5])
def test_demo_3v3_impedance_closes_physical_return_at_requested_pitch(dx_mm):
    config = _integrity_sweep_config(
        dict(
            net="3V3", source_ref="LDO1", load_ref="U1", dx_mm=dx_mm,
            f_min_hz=1_000, f_max_hz=1_250_000, n_points=101,
            step_a=0.1, slew_a_per_us=0.1, loop_bandwidth_hz=12_500,
        )
    )
    result = run_integrity(demo_board_path(), "zprofile", config=config)
    assert result["status"] == "INCOMPLETE", result["warnings"]
    assert result["dc"]["ideal_return"] is False
    assert not result["dc"].get("excluded_loads")
    (profile,) = result["profiles"]
    assert (profile["net"], profile["source_ref"], profile["refdes"]) == ("3V3", "LDO1", "U1")
    assert profile["mesh"]["dc_dx_mm"] == profile["mesh"]["dx_mm"] == dx_mm
    freq = np.asarray(profile["frequency_hz"])
    z = np.asarray(profile["z_ohm"])
    assert freq.size == z.size == 101
    assert (freq[0], freq[-1]) == (1_000, 1_250_000)
    assert np.all(np.diff(freq) > 0) and np.all(np.isfinite(z)) and np.all(z > 0)


@pytest.fixture()
def demo_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Any:
    # Debug clocks are excluded from automatic high-speed detection. Only the
    # stitching scenarios opt this signal in, before inspection hashes the board.
    high_speed_net = getattr(request, "param", None)
    if high_speed_net:
        load = http_bridge.load_jlc_board

        def load_marked_board(*args: Any, **kwargs: Any) -> Any:
            board = load(*args, **kwargs)
            board.nets[high_speed_net] = replace(
                board.nets[high_speed_net], is_high_speed=True, high_speed_inferred=False
            )
            return board

        monkeypatch.setattr(http_bridge, "load_jlc_board", load_marked_board)

    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    with _running_bridge() as base:
        status, inspected = _post(base, "/api/v1/inspect", {"sample": "builtin"})
        assert status == 200, inspected
        status, analysis = _post(
            base,
            "/api/v1/analyze",
            {"board_token": inspected["board_token"], "coupled": True},
        )
        assert status == 200, analysis
        yield base, tmp_path, inspected, analysis


@pytest.mark.integration
def test_builtin_sample_inspect_loads_intent_and_exports_copy(demo_analysis: Any) -> None:
    _, tmp_path, inspected, _ = demo_analysis
    assert inspected["default_rail"] == "+5V"
    rail_5v = next(r for r in inspected["rails"] if r["net"] == "+5V")
    assert rail_5v["nominal_voltage_v"] == pytest.approx(5.0)
    assert rail_5v["max_current_a"] == pytest.approx(1.0)
    assert rail_5v["current_is_default"] is False
    assert rail_5v["source_refs"] == ["USB1"]
    assert rail_5v["load_refs"] == ["LDO1"]

    rail_3v3 = next(r for r in inspected["rails"] if r["net"] == "3V3")
    assert rail_3v3["nominal_voltage_v"] == pytest.approx(3.3)
    assert rail_3v3["max_current_a"] == pytest.approx(0.5)
    assert rail_3v3["source_refs"] == ["LDO1"]
    assert rail_3v3["load_refs"] == ["U1"]

    sample = inspected["sample"]
    assert sample["kind"] == "builtin"
    assert sample["export_filename"] == DEMO_BOARD_FILENAME
    export = Path(sample["export_path"])
    assert export.name == DEMO_BOARD_FILENAME
    assert export.read_bytes() == demo_board_bytes()
    assert export.parent == (tmp_path / "demo").resolve()

    ws = inspected["workspace"]
    assert ws["managed"] is True
    intent_path = Path(ws["intent_path"])
    assert intent_path.read_bytes().startswith(b"EPV1")
    assert read_board_bytes(intent_path).decode("utf-8") == demo_intent_text()


@pytest.mark.integration
@pytest.mark.parametrize("demo_analysis", ["PA14/SWCLK"], indirect=True)
def test_demo_board_analysis_reports_structured_findings_and_patches(demo_analysis: Any) -> None:
    _, _, _, analysis = demo_analysis
    findings = analysis["findings"]
    assert findings
    for f in findings:
        assert f["headline"] and f["measured_text"] and f["limit_text"]
        if f["category"] == "return_path" and not f["fix_patch_ids"]:
            assert not (f["fix_steps"] or f["fix_suggestion"] or f["fix_native"])
        else:
            assert f["fix_steps"]

    patches = analysis["patches"]
    assert patches
    stitching = [p for p in patches if p["kind"] == "add_stitching_via"]
    (patch,) = stitching
    assert patch["hole_mil"] >= 12 and patch["diameter_mil"] >= 25
    assert patch["dual_layer_copper"] and patch["signal_net"] == "PA14/SWCLK"
    (fixed,) = (f for f in findings if patch["patch_id"] in f["fix_patch_ids"])
    assert fixed["rule_code"] == "SI_MISSING_STITCH"
    assert (fixed["x_mm"], fixed["y_mm"]) == (24.13, 20.066)
    assert fixed["fix_steps"] == [patch["action_text"]]
    for row in analysis["return_path_violations"]:
        if row["id"] == fixed["id"]:
            assert row["stitch_via_mil"] == {k: patch[k] for k in ("x_mil", "y_mil")}
        else:
            assert row["stitch_via_mil"] is None
    assert all(p["kind"] != "add_stitching_via" for p in analysis["downgraded"])


@pytest.mark.integration
@pytest.mark.parametrize("demo_analysis", ["PA14/SWCLK"], indirect=True)
def test_demo_board_what_if_patch_preview_improves_metrics(demo_analysis: Any) -> None:
    base, _, inspected, analysis = demo_analysis
    native_ids = [p["patch_id"] for p in analysis["patches"] if p["kind"] == "add_stitching_via"]
    assert len(native_ids) == 1
    status, what_if = _post(
        base,
        "/api/v1/what-if",
        {"board_token": inspected["board_token"], "patch_ids": native_ids, "coupled": True},
    )
    assert status == 200, what_if
    assert not what_if["skipped_patches"]
    assert what_if["injected_vias_count"] == 1
    # HTTP reports groups of crossings within the default 3 mm radius.
    # The same single transition must disappear from the grouped report.
    before_count = what_if["before"]["split_crossings_count"]
    assert before_count == analysis["summary"]["split_crossings_count"]
    assert before_count == 16
    assert what_if["after"]["split_crossings_count"] == 15


@pytest.mark.integration
def test_builtin_sample_rejects_unknown_sample_name(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    with _running_bridge() as base:
        status, body = _post(base, "/api/v1/inspect", {"sample": "other"})
    assert status == 400
    assert body["ok"] is False
