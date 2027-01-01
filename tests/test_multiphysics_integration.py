"""End-to-end multiphysics integration tests (HTTP Bridge + CLI + MCP) on eprjphys_demo."""

from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import shapely

from eprjphys.adapters.step_faces import StepContactFaces, StepFoot
from eprjphys.cli.main import main as cli_main
from eprjphys.core.vault_crypto import local_client_scope
from eprjphys.demo import demo_board_bytes
from eprjphys.server.bridge.server import BridgeServer

_IBIS_DEMO_TEXT = """\
[IBIS Ver] 7.2
[File Name] demo_drv.ibs
[Date] 2026-12-30
[Component] DemoDriver
[Manufacturer] EprjPhys Test
[Package]
R_pkg 0.25 0.20 0.30
L_pkg 1.5nH 1.2nH 2.0nH
C_pkg 0.8pF 0.6pF 1.1pF
[Pin] signal_name model_name
1 IO_SIG FastDrv
[Model] FastDrv
Model_type I/O
C_comp 1.2pF 1.0pF 1.5pF
Vinh = 2.0
Vinl = 0.8
[Voltage Range] 3.3 3.0 3.6
[Pullup Reference] 3.3 3.0 3.6
[Pulldown Reference] 0.0 0.0 0.0
[POWER Clamp Reference] 3.3 3.0 3.6
[GND Clamp Reference] 0.0 0.0 0.0
[Pulldown]
-3.3 -100m -80m -120m
0.0 0.0 0.0 0.0
0.4 16m 12m 20m
1.65 48m 38m 58m
3.3 75m 60m 90m
6.6 120m 100m 140m
[Pullup]
-3.3 100m 80m 120m
0.0 0.0 0.0 0.0
0.4 -15m -11m -19m
1.65 -44m -34m -54m
3.3 -70m -56m -84m
6.6 -115m -95m -135m
[GND Clamp]
-3.3 -200m -180m -220m
-0.7 -10m -8m -12m
0.0 0.0 0.0 0.0
3.3 0.0 0.0 0.0
[POWER Clamp]
-3.3 200m 180m 220m
-0.7 10m 8m 12m
0.0 0.0 0.0 0.0
3.3 0.0 0.0 0.0
[Ramp]
dV/dt_r 1.98/0.40n 1.80/0.55n 2.16/0.30n
dV/dt_f 1.98/0.38n 1.80/0.52n 2.16/0.28n
R_load = 50.0
[End]
"""


def _http_json(
    base_url: str,
    path: str,
    payload: dict[str, Any],
    *,
    method: str = "POST",
    timeout: float = 120.0,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return int(err.code), json.loads(err.read().decode("utf-8"))


@pytest.fixture(scope="module")
def bridge_session():
    with local_client_scope(enabled=True):
        server = BridgeServer("127.0.0.1", 0, quiet=True)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        host, port = server.server_address
        base_url = f"http://{host}:{port}"
        try:
            status, insp = _http_json(base_url, "/api/v1/inspect", {"sample": "builtin"})
            assert status == 200 and insp["ok"] is True
            yield base_url, insp["board_token"], insp
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5.0)


@pytest.mark.integration
def test_01_transient_thermal_cn_joule_http(bridge_session):
    base_url, token, _ = bridge_session
    status, resp = _http_json(
        base_url,
        "/api/v1/board/thermal",
        {
            "board_token": token,
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
            "devices": [
                {
                    "refdes": "LDO1",
                    "dissipation_w": 0.25,
                    "use_package_model": True,
                    "theta_jb_c_per_w": 15.0,
                    "theta_jc_c_per_w": 5.0,
                }
            ],
            "joule": True,
            "net": "+5V",
            "current_a": 0.5,
            "source_refs": ["USB1"],
            "sink_refs": ["LDO1"],
            "transient": {
                "waveform": "pwm",
                "period_s": 4.0,
                "duty_cycle": 0.5,
                "cycles": 2,
                "dt_s": 1.0,
            },
            "time_scheme": "crank_nicolson",
            "time_step_check": True,
            "estimate_pkg_capacitance": True,
        },
    )
    assert status == 200, resp
    assert resp["ok"] is True
    assert resp["stage"] == "transient"
    assert resp["time_scheme"] == "crank_nicolson"
    assert resp["joule_energy_j"] > 0.0
    assert resp["time_step_check"]["checked"] is True
    assert resp["energy"]["input_j"][-1] > 0.0
    assert resp["energy"]["joule_j"][-1] > 0.0
    assert resp["devices"][0]["junction_temp_c"] is not None
    assert resp["provenance"]["model_basis"] == "numerical"
    assert resp["provenance"]["governing_equation"] == "2.5D_FVM_ElectroThermal_Transient_PDE"
    assert resp["provenance"]["conservation"]["passed"] is True


@pytest.mark.integration
def test_02_dc_grid_review_with_loop_gnd_http(bridge_session):
    base_url, token, _ = bridge_session
    status, resp = _http_json(
        base_url,
        "/api/v1/study/dc-via/preview",
        {
            "board_token": token,
            "net": "+5V",
            "voltage_v": 5.0,
            "current_a": 0.5,
            "dx_mm": 1.0,
            "source_refs": ["USB1"],
            "sink_refs": ["LDO1"],
            "grid_review": {
                "levels": 3,
                "max_grid_cells": 200_000,
                "relative_tolerance": 0.10,
                "include_loop_gnd": True,
            },
        },
    )
    assert status == 200, resp
    assert resp["ok"] is True
    assert resp["mode"] == "dc_grid_review"
    gr = resp["grid_review"]
    assert gr["include_loop_gnd"] is True
    assert len(gr["levels"]) == 3
    assert "loop_drop_mv" in gr["metrics"]
    assert "convergence" in gr["metrics"]["max_ir_drop_mv"]
    assert gr["provenance"]["model_basis"] == "numerical"


@pytest.mark.integration
def test_03_copper_pulse_coupled_diffusion_and_via_barrel_http(bridge_session):
    base_url, token, _ = bridge_session
    status, resp = _http_json(
        base_url,
        "/api/v1/study/dc-via/preview",
        {
            "board_token": token,
            "net": "+5V",
            "voltage_v": 5.0,
            "current_a": 2.0,
            "dx_mm": 1.0,
            "source_refs": ["USB1"],
            "sink_refs": ["LDO1"],
            "copper_pulse": {
                "model_mode": "coupled_diffusion",
                "waveform": "pulse_train",
                "period_ms": 10.0,
                "duty_cycle": 0.5,
                "pulse_count": 2,
                "initial_c": 25.0,
                "rise_limit_k": 40.0,
                "assume_nominal_copper": True,
                "verify_pulse_grid": True,
            },
        },
    )
    assert status == 200, resp
    assert resp["ok"] is True
    assert resp["mode"] == "copper_pulse"
    cp = resp["copper_pulse"]
    assert cp["model_mode"] == "coupled_diffusion"
    assert cp["waveform"] == "pulse_train"
    assert cp["barrel_count"] >= 1
    assert cp["barrel_status"] == "estimated_1d_radial"
    assert cp["spatial_convergence"] in ("stable", "unstable")
    assert cp["energy_audit"]["energy_rel_error"] < 1e-4
    assert cp["provenance"]["model_basis"] == "numerical"


@pytest.mark.integration
def test_04_foil_ac_1d_and_2d_mqs_http(bridge_session):
    base_url, token, _ = bridge_session
    # 1D analytical still works identically
    st_1d, resp_1d = _http_json(
        base_url,
        "/api/v1/impedance",
        {
            "foil_ac": {
                "width_mm": 10.0,
                "thickness_um": 70.0,
                "gap_um": 200.0,
                "frequency_hz": 1e6,
                "current_rms_a": 3.0,
            }
        },
    )
    assert st_1d == 200, resp_1d
    assert resp_1d["ok"] is True
    assert resp_1d["foil_ac"]["scope"] == "ideal_smooth_copper_20c"

    # 2D MQS FEM on routed demo trace
    st_2d, resp_2d = _http_json(
        base_url,
        "/api/v1/impedance",
        {
            "board_token": token,
            "foil_ac_2d": {
                "net": "PA0",
                "frequency_hz": 1e7,
                "current_rms_a": 0.5,
                "temp_c": 25.0,
                "roughness_model": "huray",
                "roughness": "hvlp",
                "include_fields": True,
            },
        },
    )
    assert st_2d == 200, resp_2d
    assert resp_2d["ok"] is True
    f2d = resp_2d["foil_ac_2d"]
    assert f2d["scope"] == "2d_mqs_eddy_fem"
    assert f2d["trace_rac_ohm_m"] >= f2d["trace_rdc_ohm_m"]
    assert f2d["energy_rel_error"] <= 1e-6
    assert f2d["provenance"]["model_basis"] == "numerical"
    assert len(f2d["fields"]["j_mag_a_per_mm2"]) >= 2


@pytest.mark.integration
def test_05_ibis_boundary_http(bridge_session):
    base_url, token, _ = bridge_session
    status, resp = _http_json(
        base_url,
        "/api/v1/study/ibis-boundary",
        {
            "board_token": token,
            "net": "PA0",
            "ibis_text": _IBIS_DEMO_TEXT,
            "model_name": "FastDrv",
            "corners": ["min", "typ", "max"],
            "load_ohm": 50.0,
            "load_v": 0.0,
            "frequency_hz": 1e8,
        },
    )
    assert status == 200, resp
    assert resp["ok"] is True
    assert resp["mode"] == "ibis_boundary"
    assert set(resp["corners"]) == {"min", "typ", "max"}
    assert resp["corners"]["typ"]["v_oh_v"] > resp["corners"]["typ"]["v_ol_v"]
    assert resp["lane_dc"]["r_dc_path_ohm"] > 0.0
    assert resp["provenance"]["model_basis"] == "numerical"
    assert resp["provenance"]["conservation"]["passed"] is True

    # JSON string-keyed port excitations coerce cleanly to integer layer indices
    st_pc, pc_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "net": "$1N2054",
            "assume_nominal_copper": True,
            "port_currents_a": {"0": 1.0, "1": -1.0},
            "levels": [1],
        },
    )
    assert st_pc == 200, pc_resp
    st_pv, pv_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "net": "$1N2054",
            "assume_nominal_copper": True,
            "port_voltages_v": {"0": 0.01, "1": 0.0},
            "levels": [1],
        },
    )
    assert st_pv == 200, pv_resp
    st_bad_key, bad_key_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "assume_nominal_copper": True,
            "port_currents_a": {"top": 1.0},
            "levels": [1],
        },
    )
    assert st_bad_key == 400 and bad_key_resp["error_code"] == "INVALID_PARAM"


@pytest.mark.integration
def test_06_via_3d_multilayer_fem_http(bridge_session):
    base_url, token, _ = bridge_session
    # Without explicit assume_nominal_copper=True, demo board's '-' foil record must be rejected
    st_refuse, err_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 0,
            "current_a": 1.0,
            "assume_nominal_copper": False,
        },
    )
    assert st_refuse == 400 and err_resp["ok"] is False

    # Explicit assume_nominal_copper=True + coupled self-heating succeeds
    status, resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 0,
            "current_a": 1.0,
            "assume_nominal_copper": True,
            "coupled_thermal": True,
            "ambient_temp_c": 25.0,
            "levels": [1, 2],
        },
    )
    assert status == 200, resp
    assert resp["ok"] is True
    assert resp["mode"] == "via_3d"
    assert resp["coupled_thermal"] is True
    assert len(resp["levels"]) == 2
    assert resp["levels"][-1]["delta_t_via_k"] > 0.0
    assert resp["provenance"]["model_basis"] == "numerical"
    assert resp["provenance"]["conservation"]["passed"] is True

    # JSON string-keyed port excitations coerce cleanly to integer layer indices
    st_pc, pc_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "net": "$1N2054",
            "assume_nominal_copper": True,
            "port_currents_a": {"0": 1.0, "1": -1.0},
            "levels": [1],
        },
    )
    assert st_pc == 200, pc_resp
    st_pv, pv_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "net": "$1N2054",
            "assume_nominal_copper": True,
            "port_voltages_v": {"0": 0.01, "1": 0.0},
            "levels": [1],
        },
    )
    assert st_pv == 200, pv_resp
    st_bad_key, bad_key_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "assume_nominal_copper": True,
            "port_currents_a": {"top": 1.0},
            "levels": [1],
        },
    )
    assert st_bad_key == 400 and bad_key_resp["error_code"] == "INVALID_PARAM"


@pytest.mark.integration
def test_07_thermal_volume_3d_robin_http(bridge_session):
    base_url, token, _ = bridge_session
    status, resp = _http_json(
        base_url,
        "/api/v1/study/thermal-volume",
        {
            "board_token": token,
            "refdes": "LDO1",
            "power_w": 0.5,
            "side_mm": 6.0,
            "ambient_c": 25.0,
            "lateral_bc": "robin_25d",
            "assume_nominal_materials": True,
            "levels": [1, 2],
        },
    )
    assert status == 200, resp
    assert resp["ok"] is True
    assert resp["mode"] == "thermal_volume"
    assert resp["lateral_bc"] == "robin_25d"
    assert resp["global_25d_summary"] is not None
    assert resp["peak_temp_c"] > 25.0
    assert len(resp["levels"]) == 2
    assert resp["provenance"]["model_basis"] == "numerical"
    assert resp["provenance"]["conservation"]["passed"] is True

    # JSON string-keyed port excitations coerce cleanly to integer layer indices
    st_pc, pc_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "net": "$1N2054",
            "assume_nominal_copper": True,
            "port_currents_a": {"0": 1.0, "1": -1.0},
            "levels": [1],
        },
    )
    assert st_pc == 200, pc_resp
    st_pv, pv_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "net": "$1N2054",
            "assume_nominal_copper": True,
            "port_voltages_v": {"0": 0.01, "1": 0.0},
            "levels": [1],
        },
    )
    assert st_pv == 200, pv_resp
    st_bad_key, bad_key_resp = _http_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "assume_nominal_copper": True,
            "port_currents_a": {"top": 1.0},
            "levels": [1],
        },
    )
    assert st_bad_key == 400 and bad_key_resp["error_code"] == "INVALID_PARAM"


@pytest.mark.integration
def test_08_step_contact_ocp_degradation_and_monkeypatch_http(bridge_session, monkeypatch):
    base_url, token, _ = bridge_session
    step_b64 = base64.b64encode(b"ISO-10303-21;\nEND-ISO-10303-21;\n").decode("ascii")

    # 1) When OCP is absent, .step upload degrades gracefully to HTTP 503 OCP_NOT_INSTALLED
    import eprjphys.adapters.step_faces as _sf_mod
    import eprjphys.services.step_contact as _sc_mod

    def _raise_no_ocp(*args, **kwargs):
        raise RuntimeError(_sf_mod._OCP_INSTALL_MSG)

    with monkeypatch.context() as mp:
        mp.setattr(_sf_mod, "read_step_contact_faces", _raise_no_ocp)
        mp.setattr(_sc_mod, "read_step_contact_faces", _raise_no_ocp)
        st_no_ocp, err_no_ocp = _http_json(
            base_url,
            "/api/v1/study/step-contact",
            {
                "board_token": token,
                "refdes": "LED1",
                "step_base64": step_b64,
                "power_w": 0.5,
            },
        )
    assert st_no_ocp == 503, err_no_ocp
    assert err_no_ocp["ok"] is False
    assert err_no_ocp["error_code"] == "OCP_NOT_INSTALLED"
    assert "pip install cadquery-ocp-novtk" in err_no_ocp["install_hint"]

    # 2) Pure non-OCP pre-extracted JSON payload works end-to-end
    pre_faces = [
        {"solid_id": 1, "z_mm": 0.0, "box_mm": [-1.15, -0.35, -0.55, 0.35]},
        {"solid_id": 2, "z_mm": 0.0, "box_mm": [0.45, -0.35, 1.05, 0.35]},
    ]
    st_sug, sug_resp = _http_json(
        base_url,
        "/api/v1/study/step-contact",
        {
            "board_token": token,
            "refdes": "LED1",
            "pre_extracted_faces": pre_faces,
        },
    )
    assert st_sug == 200, sug_resp
    assert sug_resp["mode"] == "alignment_suggestion"
    assert sug_resp["requires_confirmation"] is True
    sug = sug_resp["suggestion"]
    draft_pairs = sug["draft_selection"]["solid_pins"]
    assert len(draft_pairs) == 2

    st_pre_ok, pre_resp = _http_json(
        base_url,
        "/api/v1/study/step-contact",
        {
            "board_token": token,
            "refdes": "LED1",
            "pre_extracted_faces": pre_faces,
            "solid_pins": [[sp["solid_id"], sp["pin"]] for sp in draft_pairs],
            "void_fraction": 0.1,
            "power_w": 0.6,
            "pad_temps_c": {"1": 45.0, "2": 50.0},
        },
    )
    assert st_pre_ok == 200, pre_resp
    assert pre_resp["mode"] == "step_contact"
    assert pre_resp["non_isothermal_conductance"]["energy_conservation_error_w"] < 1e-9
    assert len(pre_resp["heat_sources"]) == 2

    # Dict solid_pins ({solid_id: pin}) accepted; malformed inputs return 400 INVALID_PARAM
    st_dict_sp, dict_sp_resp = _http_json(
        base_url,
        "/api/v1/study/step-contact",
        {
            "board_token": token,
            "refdes": "LED1",
            "pre_extracted_faces": pre_faces,
            "solid_pins": {str(sp["solid_id"]): sp["pin"] for sp in draft_pairs},
            "power_w": 0.6,
        },
    )
    assert st_dict_sp == 200 and dict_sp_resp["mode"] == "step_contact", dict_sp_resp
    for bad_sp in ("1=1", [{"solid_id": 1}], {}):
        st_bad_sp, bad_sp_resp = _http_json(
            base_url,
            "/api/v1/study/step-contact",
            {
                "board_token": token,
                "refdes": "LED1",
                "pre_extracted_faces": pre_faces,
                "solid_pins": bad_sp,
            },
        )
        assert st_bad_sp == 400 and bad_sp_resp["error_code"] == "INVALID_PARAM", bad_sp_resp

    # 3) Monkeypatched OCP reader over real .step upload verifies full B-Rep contract
    fake_faces = StepContactFaces(
        sha256="deadbeef" * 8,
        backend="ocp-mock-8.0",
        feet=(
            StepFoot(solid_id=1, z_mm=0.0, polygon=shapely.box(-1.15, -0.35, -0.55, 0.35)),
            StepFoot(solid_id=2, z_mm=0.0, polygon=shapely.box(0.45, -0.35, 1.05, 0.35)),
        ),
        lowest_mm=0.0,
        solid_count=2,
        deflection_mm=0.002,
        allow_curved_edges=True,
    )
    import eprjphys.adapters.step_faces as step_faces_mod
    import eprjphys.services.step_contact as step_contact_mod

    monkeypatch.setattr(
        step_faces_mod,
        "read_step_contact_faces",
        lambda *args, **kwargs: fake_faces,
    )
    monkeypatch.setattr(
        step_contact_mod,
        "read_step_contact_faces",
        lambda *args, **kwargs: fake_faces,
    )
    st_mp, mp_resp = _http_json(
        base_url,
        "/api/v1/study/step-contact",
        {
            "board_token": token,
            "refdes": "LED1",
            "step_base64": step_b64,
            "solid_pins": [[sp["solid_id"], sp["pin"]] for sp in draft_pairs],
            "void_fraction": 0.15,
            "power_w": 0.8,
            "pad_temps_c": {"1": 40.0, "2": 48.0},
        },
    )
    assert st_mp == 200, mp_resp
    assert mp_resp["mode"] == "step_contact"
    assert mp_resp["report"]["ocp"] == "ocp-mock-8.0"
    assert mp_resp["non_isothermal_conductance"]["provenance"]["conservation"]["passed"] is True
    assert len(mp_resp["heat_sources"]) == 2


def test_cli_multiphysics_commands_end_to_end(tmp_path: Path):
    board_file = tmp_path / "demo.epro2"
    board_file.write_bytes(demo_board_bytes())
    ibis_file = tmp_path / "demo.ibs"
    ibis_file.write_text(_IBIS_DEMO_TEXT, encoding="utf-8")

    out_foil = tmp_path / "foil.json"
    assert (
        cli_main(
            [
                "signal",
                "foil-ac",
                str(board_file),
                "--net",
                "PA0",
                "--frequency-hz",
                "10000000",
                "--out-json",
                str(out_foil),
            ]
        )
        == 0
    )
    foil_res = json.loads(out_foil.read_text(encoding="utf-8"))
    assert foil_res["foil_ac_2d"]["scope"] == "2d_mqs_eddy_fem"

    out_ibis = tmp_path / "ibis.json"
    assert (
        cli_main(
            [
                "signal",
                "ibis-boundary",
                str(board_file),
                "--net",
                "PA0",
                "--ibis-path",
                str(ibis_file),
                "--out-json",
                str(out_ibis),
            ]
        )
        == 0
    )
    assert json.loads(out_ibis.read_text(encoding="utf-8"))["mode"] == "ibis_boundary"

    out_via = tmp_path / "via.json"
    assert (
        cli_main(
            [
                "power",
                "via-3d",
                str(board_file),
                "--via-index",
                "0",
                "--assume-nominal-copper",
                "--levels",
                "1,2",
                "--out-json",
                str(out_via),
            ]
        )
        == 0
    )
    assert json.loads(out_via.read_text(encoding="utf-8"))["mode"] == "via_3d"

    out_tv = tmp_path / "tv.json"
    assert (
        cli_main(
            [
                "power",
                "thermal-volume",
                str(board_file),
                "--refdes",
                "LDO1",
                "--assume-nominal-materials",
                "--levels",
                "1,2",
                "--out-json",
                str(out_tv),
            ]
        )
        == 0
    )
    assert json.loads(out_tv.read_text(encoding="utf-8"))["mode"] == "thermal_volume"


def test_physics_advanced_studies_js_scene_contract():
    js_path = (
        Path(__file__).resolve().parent.parent
        / "jlc-extension"
        / "iframe"
        / "src"
        / "js"
        / "physics_advanced_studies.js"
    )
    src = js_path.read_text(encoding="utf-8")
    assert "lastInspect" not in src
    assert "ensureBoardScene" in src
    assert "extrapolated_value" in src
    assert "/^V(\\d+)$/" in src
    assert "v?.x ?? v?.x_mm" in src
    assert "c?.x ?? c?.x_mm" in src
