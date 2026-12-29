"""Tests for power-intent.yaml auto-persistence, 2R fields, carry-forward, and S2/S3 sync."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    RegulatorIntent,
    dumps_power_intent_yaml,
    load_power_intent,
    normalize_regulator_kind,
    parse_power_intent_dict,
)
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.vcs.manifest import default_manifest, save_manifest
from eprjphys.vcs.store import HardwareRepo

if TYPE_CHECKING:
    from collections.abc import Iterator

KICAD_INTENT_REV1 = """(kicad_pcb (version 20240108) (generator "eprjphys_intent_sync_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.5))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 24 12) (layer "Edge.Cuts"))
  (segment (start 2 6) (end 18 6) (width 0.8) (layer "F.Cu") (net 1))
  (via (at 18 6) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1))
  (footprint "Test:Reg_SOT23" (layer "F.Cu") (at 2 6 0)
    (property "Reference" "U1")
    (property "Value" "REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Test:Load_0603" (layer "F.Cu") (at 18 6 0)
    (property "Reference" "U2")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()

# Rev 2 narrows VDD_3V3 trace from 0.8mm -> 0.25mm so IR drop changes with load current
KICAD_INTENT_REV2 = KICAD_INTENT_REV1.replace("(width 0.8)", "(width 0.25)")


@contextmanager
def _running_bridge(tmp_path: Path) -> Iterator[str]:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=tmp_path / "_bridge_cache",
    )
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        finally:
            server.server_close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5.0)


def _post_json(
    base_url: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=45.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _get_json(base_url: str, path: str) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(f"{base_url}{path}", method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _post_bytes(
    base_url: str,
    path: str,
    raw: bytes,
    *,
    filename: str,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {
        "Content-Type": "application/octet-stream",
        "X-Filename": filename,
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=raw,
        method="POST",
        headers=headers,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=45.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_regulator_kind_normalization_and_device_2r_round_trip() -> None:
    # Friendly aliases normalize to switcher; valid kinds remain untouched
    assert normalize_regulator_kind("buck") == "switcher"
    assert normalize_regulator_kind("boost") == "switcher"
    assert normalize_regulator_kind("dcdc") == "switcher"
    assert normalize_regulator_kind("ldo") == "ldo"
    assert normalize_regulator_kind("source") == "source"
    assert normalize_regulator_kind("isolated") == "isolated"

    reg = RegulatorIntent(
        refdes="U1",
        output_net="VDD_3V3",
        voltage_v=3.3,
        kind="buck",
        input_net="VBUS_5V",
        efficiency_pct=92.0,
    )
    assert reg.kind == "switcher"

    dev = DevicePowerIntent(
        refdes="U2",
        dissipation_w=1.25,
        theta_ja_c_per_w=42.0,
        confirmed=True,
        note="Main MCU thermal 2R",
        layer="F.Cu",
        footprint_size_mm=(7.0, 7.0),
        package_family="QFN",
        theta_jb_c_per_w=14.5,
        theta_jc_c_per_w=8.2,
        heatsink_rth_c_per_w=18.0,
        tj_max_c=125.0,
    )
    intent = PowerIntent(
        ambient_temp_c=40.0,
        ground_nets=["GND"],
        stackup_preset="jlc_4l_7628",
        rails=[
            PowerRailIntent(
                net="VDD_3V3",
                nominal_voltage_v=3.3,
                max_current_a=1.5,
                source_refs=["U1"],
                load_refs=["U2"],
                max_ir_drop_mv=75.0,
                return_gnd_net="GND",
                confirmed=True,
            )
        ],
        devices=[dev],
        regulators=[reg],
        dismissed_items={"readiness:stackup_default": "verified manually"},
    )

    dumped = dumps_power_intent_yaml(intent, include_notes=True)
    reloaded = parse_power_intent_dict(yaml.safe_load(dumped))
    assert reloaded.ambient_temp_c == pytest.approx(40.0)
    assert reloaded.stackup_preset == "jlc_4l_7628"
    assert reloaded.dismissed_items == {"readiness:stackup_default": "verified manually"}
    assert reloaded.regulators[0].kind == "switcher"

    reloaded_dev = reloaded.devices[0]
    assert reloaded_dev.refdes == "U2"
    assert reloaded_dev.dissipation_w == pytest.approx(1.25)
    assert reloaded_dev.theta_ja_c_per_w == pytest.approx(42.0)
    assert reloaded_dev.confirmed is True
    assert reloaded_dev.layer == "F.Cu"
    assert reloaded_dev.footprint_size_mm == (7.0, 7.0)
    assert reloaded_dev.package_family == "QFN"
    assert reloaded_dev.theta_jb_c_per_w == pytest.approx(14.5)
    assert reloaded_dev.theta_jc_c_per_w == pytest.approx(8.2)
    assert reloaded_dev.heatsink_rth_c_per_w == pytest.approx(18.0)
    assert reloaded_dev.tj_max_c == pytest.approx(125.0)


@pytest.mark.integration
def test_intent_auto_persistence_2r_preservation_and_session_carry_forward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspaces"))
    repo_dir = tmp_path / "intent_project"
    repo_dir.mkdir()
    board_path = repo_dir / "board.kicad_pcb"
    board_path.write_text(KICAD_INTENT_REV1, encoding="utf-8")

    with _running_bridge(tmp_path) as base_url:
        # 1. Inspect initial board
        st, insp1 = _post_bytes(
            base_url,
            "/api/v1/inspect",
            KICAD_INTENT_REV1.encode("utf-8"),
            filename="board.kicad_pcb",
        )
        assert st == 200, insp1
        tok1 = insp1["board_token"]

        # 2. POST /api/v1/intent with save=True & empty intent_path -> auto-persists in repo_root
        intent_payload = {
            "ambient_temp_c": 35.0,
            "ground_nets": ["GND"],
            "rails": [
                {
                    "net": "VDD_3V3",
                    "nominal_voltage_v": 3.3,
                    "max_current_a": 2.4,
                    "source_refs": ["U1"],
                    "load_refs": ["U2"],
                    "max_ir_drop_mv": 60.0,
                    "confirmed": True,
                }
            ],
            "devices": [
                {
                    "refdes": "U2",
                    "dissipation_w": 1.8,
                    "theta_ja_c_per_w": 38.0,
                    "theta_jb_c_per_w": 12.0,
                    "theta_jc_c_per_w": 6.5,
                    "heatsink_rth_c_per_w": 15.0,
                    "tj_max_c": 125.0,
                    "package_family": "QFN",
                    "footprint_size_mm": [6.0, 6.0],
                    "layer": "F.Cu",
                    "confirmed": True,
                }
            ],
            "regulators": [
                {
                    "refdes": "U1",
                    "kind": "buck",
                    "input_net": "VBUS",
                    "output_net": "VDD_3V3",
                    "voltage_v": 3.3,
                }
            ],
            "dismissed_items": {"readiness:inferred_rail_current": "lab measured"},
        }
        st_save, saved = _post_json(
            base_url,
            "/api/v1/intent",
            {
                "board_token": tok1,
                "repo_root": str(repo_dir),
                "intent_path": "",
                "save": True,
                "intent": intent_payload,
            },
        )
        assert st_save == 200, saved
        expected_intent_file = repo_dir / "power-intent.yaml"
        assert expected_intent_file.is_file()

        # Verify on-disk YAML preserves all 2R fields, normalized kind, and dismissed_items
        disk_intent = load_power_intent(expected_intent_file)
        assert disk_intent.rails[0].max_current_a == pytest.approx(2.4)
        assert disk_intent.devices[0].theta_jb_c_per_w == pytest.approx(12.0)
        assert disk_intent.devices[0].theta_jc_c_per_w == pytest.approx(6.5)
        assert disk_intent.devices[0].heatsink_rth_c_per_w == pytest.approx(15.0)
        assert disk_intent.devices[0].tj_max_c == pytest.approx(125.0)
        assert disk_intent.devices[0].package_family == "QFN"
        assert disk_intent.regulators[0].kind == "switcher"
        assert "readiness:inferred_rail_current" in disk_intent.dismissed_items

        # 3. YAML mode save & invalid YAML 400 rejection
        st_yaml_bad, _ = _post_json(
            base_url,
            "/api/v1/intent",
            {
                "board_token": tok1,
                "mode": "yaml",
                "yaml_text": "rails: [broken",
                "save": False,
            },
        )
        assert st_yaml_bad == 400

        # 4. Session carry-forward across _inspect_board_bytes re-sync for the same filename/board
        st2, insp2 = _post_bytes(
            base_url,
            "/api/v1/inspect",
            KICAD_INTENT_REV2.encode("utf-8"),
            filename="board.kicad_pcb",
        )
        assert st2 == 200, insp2
        tok2 = insp2["board_token"]
        assert tok2 != tok1

        st_get, got = _get_json(base_url, f"/api/v1/intent?board_token={tok2}")
        assert st_get == 200, got
        got_intent = got["intent"]
        vdd_rails = [r for r in got_intent.get("rails", []) if r.get("net") == "VDD_3V3"]
        assert vdd_rails
        assert vdd_rails[0]["max_current_a"] == pytest.approx(2.4)
        u2_devs = [d for d in got_intent.get("devices", []) if d.get("refdes") == "U2"]
        assert u2_devs
        assert u2_devs[0]["theta_jb_c_per_w"] == pytest.approx(12.0)
        assert (
            got_intent.get("dismissed_items", {}).get("readiness:inferred_rail_current")
            == "lab measured"
        )


@pytest.mark.integration
def test_s3_signoff_and_s2_diff_reflect_edited_intent(tmp_path: Path) -> None:
    repo_dir = tmp_path / "sync_repo"
    repo_dir.mkdir()
    board_path = repo_dir / "board.kicad_pcb"
    board_path.write_text(KICAD_INTENT_REV1, encoding="utf-8")

    repo = HardwareRepo(repo_dir)
    repo.init()
    rev1 = repo.commit(board_path, "Rev 1 wide trace", author="tester")

    board_path.write_text(KICAD_INTENT_REV2, encoding="utf-8")
    rev2 = repo.commit(board_path, "Rev 2 narrow trace", author="tester")

    mf = default_manifest(board_path="board.kicad_pcb", project_name="intent-sync-test")
    save_manifest(repo_dir / "eprjphys.yaml", mf)

    low_intent = {
        "ambient_temp_c": 25.0,
        "ground_nets": ["GND"],
        "rails": [
            {
                "net": "VDD_3V3",
                "nominal_voltage_v": 3.3,
                "max_current_a": 0.2,
                "source_refs": ["U1"],
                "load_refs": ["U2"],
                "confirmed": True,
            }
        ],
    }
    high_intent = {
        "ambient_temp_c": 25.0,
        "ground_nets": ["GND"],
        "rails": [
            {
                "net": "VDD_3V3",
                "nominal_voltage_v": 3.3,
                "max_current_a": 4.0,
                "source_refs": ["U1"],
                "load_refs": ["U2"],
                "confirmed": True,
            }
        ],
    }

    with _running_bridge(tmp_path) as base_url:
        # S3 Signoff (/api/v1/ci/run) with low vs high edited intent
        st_lo, ci_lo = _post_json(
            base_url,
            "/api/v1/ci/run",
            {
                "repo_root": str(repo_dir),
                "board_path": str(board_path),
                "target": "tapeout-signoff",
                "intent": low_intent,
            },
        )
        assert st_lo == 200, ci_lo

        st_hi, ci_hi = _post_json(
            base_url,
            "/api/v1/ci/run",
            {
                "repo_root": str(repo_dir),
                "board_path": str(board_path),
                "target": "tapeout-signoff",
                "intent": high_intent,
            },
        )
        assert st_hi == 200, ci_hi

        # Extract max IR drop from S3 metrics and confirm 20x current scales IR drop significantly
        lo_drop = _extract_ir_drop_mv(ci_lo)
        hi_drop = _extract_ir_drop_mv(ci_hi)
        assert lo_drop is not None and hi_drop is not None
        assert hi_drop > lo_drop * 5.0

        # S2 Diff (/api/v1/vcs/diff) with include_physics=True reflects edited intent
        st_d_lo, diff_lo = _post_json(
            base_url,
            "/api/v1/vcs/diff",
            {
                "repo_root": str(repo_dir),
                "base_ref": rev1["commit_id"],
                "head_ref": rev2["commit_id"],
                "include_physics": True,
                "intent": low_intent,
            },
        )
        assert st_d_lo == 200, diff_lo

        st_d_hi, diff_hi = _post_json(
            base_url,
            "/api/v1/vcs/diff",
            {
                "repo_root": str(repo_dir),
                "base_ref": rev1["commit_id"],
                "head_ref": rev2["commit_id"],
                "include_physics": True,
                "intent": high_intent,
            },
        )
        assert st_d_hi == 200, diff_hi
        assert diff_hi != diff_lo


def _extract_ir_drop_mv(ci_payload: dict[str, Any]) -> float | None:
    report = ci_payload.get("report") or ci_payload
    metrics = report.get("metrics") or {}
    if isinstance(metrics, dict):
        for key in ("worst_ir_drop_mv", "max_ir_drop_mv", "ir_drop_mv"):
            if isinstance(metrics.get(key), (int, float)):
                return float(metrics[key])
    for stage in report.get("stages", []):
        if not isinstance(stage, dict):
            continue
        stage_metrics = stage.get("metrics") or {}
        if isinstance(stage_metrics, dict):
            for key in ("worst_ir_drop_mv", "max_ir_drop_mv", "ir_drop_mv"):
                if isinstance(stage_metrics.get(key), (int, float)):
                    return float(stage_metrics[key])
    return None
