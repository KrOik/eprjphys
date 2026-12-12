"""Built-in demo board: generator determinism, planted problems, and the one-click fix loop."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import DEMO_BOARD_FILENAME, demo_board_bytes, demo_board_path, demo_intent_text
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.vcs.archive import read_board_bytes

REPO_ROOT = Path(__file__).resolve().parents[1]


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


def test_demo_generator_matches_committed_files() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "make_demo_board.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_demo_board_package_data_parses_as_four_layer_board() -> None:
    assert demo_board_bytes()[:2] == b"PK"
    assert "+1V2" in demo_intent_text()
    board = load_board(demo_board_path())
    assert [layer.name for layer in board.copper_layers()] == [
        "TopLayer",
        "Inner1_GND",
        "Inner2_GND",
        "BottomLayer",
    ]
    assert {"+1V2", "GND", "USB_DP", "USB_DM"} <= set(board.nets)
    assert not board.parse_warnings


@pytest.fixture()
def demo_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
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


def test_builtin_sample_inspect_loads_intent_and_exports_copy(demo_analysis: Any) -> None:
    _, tmp_path, inspected, _ = demo_analysis
    assert inspected["default_rail"] == "+1V2"
    rail = next(r for r in inspected["rails"] if r["net"] == "+1V2")
    assert rail["nominal_voltage_v"] == pytest.approx(1.2)
    assert rail["max_current_a"] == pytest.approx(1.5)
    assert rail["current_is_default"] is False
    assert rail["source_refs"] == ["U1"]
    assert rail["load_refs"] == ["U5"]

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


def test_demo_board_reports_exactly_the_three_planted_problems(demo_analysis: Any) -> None:
    _, _, _, analysis = demo_analysis
    findings = analysis["findings"]
    by_rule: dict[str, list[dict[str, Any]]] = {}
    for f in findings:
        by_rule.setdefault(f["rule_code"], []).append(f)

    # 1) Overloaded single via on the +1V2 layer change -> one-click parallel via.
    (via,) = by_rule["PHY_VIA_LOAD"]
    assert via["severity_level"] == "error"
    assert via["fix_native"] is True
    assert via["fix_patch_ids"]

    # 2) IR-drop error on the long thin neck with a concrete target width.
    drops = [f for f in by_rule["PHY_IR_DROP"] if f["severity_level"] == "error"]
    assert drops
    assert any(any("从 0.6 mm 加宽到" in step for step in f["fix_steps"]) for f in drops), [
        f["fix_steps"] for f in drops
    ]

    # 3) USB pair changes layer with no GND return via -> one-click stitching vias.
    stitch = by_rule["SI_MISSING_STITCH"]
    assert sorted(f["net"] for f in stitch) == ["USB_DM", "USB_DP"]
    assert all(f["fix_native"] and f["fix_patch_ids"] for f in stitch)

    assert set(by_rule) == {"PHY_VIA_LOAD", "PHY_IR_DROP", "SI_MISSING_STITCH"}
    for f in findings:
        assert f["headline"] and f["measured_text"] and f["limit_text"] and f["fix_steps"]

    kinds = {p["kind"] for p in analysis["patches"]}
    assert {"widen_trace", "add_current_via", "add_stitching_via"} <= kinds
    widen = [p for p in analysis["patches"] if p["kind"] == "widen_trace"]
    assert all(p["current_width_mm"] < p["target_width_mm"] <= 2.0 for p in widen)
    stitching = [p for p in analysis["patches"] if p["kind"] == "add_stitching_via"]
    assert all(p["hole_mil"] >= 12 and p["diameter_mil"] >= 25 for p in stitching)


def test_demo_board_fix_loop_clears_all_planted_problems(demo_analysis: Any) -> None:
    base, _, inspected, analysis = demo_analysis
    patch_ids = [p["patch_id"] for p in analysis["patches"]]
    status, what_if = _post(
        base,
        "/api/v1/what-if",
        {"board_token": inspected["board_token"], "patch_ids": patch_ids, "coupled": True},
    )
    assert status == 200, what_if
    assert not what_if["skipped_patches"]
    before, after = what_if["before"], what_if["after"]
    assert before["overloaded_vias_count"] == 1
    assert before["split_crossings_count"] == 2
    assert before["max_drop_mv"] / 1200.0 >= 0.05
    assert after["overloaded_vias_count"] == 0
    assert after["split_crossings_count"] == 0
    assert after["max_drop_mv"] / 1200.0 < 0.03


def test_demo_board_native_via_fixes_alone_clear_via_and_return_path(
    demo_analysis: Any,
) -> None:
    base, _, inspected, analysis = demo_analysis
    native_ids = [p["patch_id"] for p in analysis["patches"] if p["native_supported"]]
    assert native_ids
    status, what_if = _post(
        base,
        "/api/v1/what-if",
        {"board_token": inspected["board_token"], "patch_ids": native_ids, "coupled": True},
    )
    assert status == 200, what_if
    assert what_if["after"]["overloaded_vias_count"] == 0
    assert what_if["after"]["split_crossings_count"] == 0
    assert what_if["delta"]["split_crossings_count"] == -2


def test_builtin_sample_rejects_unknown_sample_name(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    with _running_bridge() as base:
        status, body = _post(base, "/api/v1/inspect", {"sample": "other"})
    assert status == 400
    assert body["ok"] is False
