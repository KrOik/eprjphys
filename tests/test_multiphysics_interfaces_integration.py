"""Integration tests for M3 multiphysics interfaces (Services, CLI, Bridge, MCP, Export/Recompute)."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path

import pytest

from conftest import open_mcp_session, parse_call_tool_dict
from eprjphys.cli.main import main as cli_main
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    NetInfo,
    StackupLayer,
    TraceSegment,
)
from eprjphys.server.bridge.common import SolveSemaphore
from eprjphys.server.bridge.server import BridgeServer
from eprjphys.services.board_full_signoff_report import generate_board_full_signoff_report
from eprjphys.services.board_voxel_3d_case import InputValidationError, MemoryBudgetExceededError
from eprjphys.services.multiphysics_cli import main as mp_cli_main
from eprjphys.services.power_service import (
    SolverCancelledError,
    recompute_power_multiphysics_case,
    run_power_multiphysics,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.worker_runner import current_cancel

DAPLINK_BOARD = Path("tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2")
MINI_2LAYER_BOARD = Path("tests/fixtures/public/mini_2layer.epro2")
MINI_4LAYER_BOARD = Path("tests/fixtures/public/mini_4layer.eprj3")


def _make_kicad_rail_board(tmp_path: Path) -> Path:
    src = """(kicad_pcb (version 20240108) (generator pcbnew)
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "VCC")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 24 16) (layer "Edge.Cuts") (width 0.1))
  (segment (start 2 5) (end 22 5) (width 1.2) (layer "F.Cu") (net 1))
  (segment (start 2 11) (end 22 11) (width 1.2) (layer "F.Cu") (net 2))
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 6 5)
    (fp_text reference "U1" (at 0 -1) (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VCC"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 18 5)
    (fp_text reference "U2" (at 0 -1) (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VCC"))
  )
)
"""
    p = tmp_path / "rail_board.kicad_pcb"
    p.write_text(src, encoding="utf-8")
    return p


def _explicit_vcc_ports() -> list[dict[str, object]]:
    return [
        {"id": "src_1", "kind": "source", "net": "VCC", "layer": "F.Cu", "x_mm": 4.0, "y_mm": -5.0},
        {"id": "snk_1", "kind": "sink", "net": "VCC", "layer": "F.Cu", "x_mm": 20.0, "y_mm": -5.0},
    ]


# ---------------------------------------------------------------------------
# 1. Unified power_service (4 workflows + bundle3d + errors + cancel + recompute)
# ---------------------------------------------------------------------------


def test_power_service_all_workflows_and_ui_payload_alignment(tmp_path: Path) -> None:
    board_path = _make_kicad_rail_board(tmp_path)
    ports = _explicit_vcc_ports()

    st = run_power_multiphysics(
        board_path,
        workflow="steady_thermal",
        component_powers_w={"U1": 1.2},
        # Matches UI sending both component_powers_w and matching explicit_component heat_sources
        heat_sources=[{"id": "U1", "provenance": "explicit_component", "refdes": "U1", "power_w": 1.2}],
        nx=12,
        ny=12,
    )
    assert st["ok"] is True
    assert st["run_state"] == "completed"
    assert st["converged"] is True
    assert st["verification_basis"] == "numerical_conservation"
    assert st["completeness"] == "partial"  # nominal_assumed default materials
    assert st["usage_limits"]
    assert st["case_digest"] == st["case_spec"]["case_digest"]
    assert st["requested_params"]["nx"] == 12
    assert st["applied_params"]["nx"] == 12
    assert st["result"]["t_max_c"] > 25.0
    assert st["result"]["t_rise_k"] > 0.0
    assert len(st["result"]["hotspot_mm"]) == 3
    assert st["result"]["hotspot_region"]["nearest_refdes"] in {"U1", "U2"}
    assert st["result"]["energy_err_rel"] < 1e-10
    assert st["result"]["pcg_iters"] >= 1
    assert "total" in st["result"]["stage_timings_s"]

    tr = run_power_multiphysics(
        board_path,
        workflow="transient_thermal",
        component_powers_w={"U1": 1.2},
        nx=10,
        ny=10,
        t_end_s=4.0,
        n_steps=4,
        waveform="pulse",
        t_on_s=2.0,
        time_scheme="crank_nicolson",
    )
    assert tr["ok"] is True and tr["converged"] is True
    assert tr["applied_params"]["time_scheme"] == "crank_nicolson"
    assert tr["result"]["energy_err_rel"] < 1e-10

    dc = run_power_multiphysics(
        board_path,
        workflow="dc_ir",
        current_a=2.0,
        ports=ports,
        port_mode="explicit",
        nx=12,
        ny=12,
        materials={"material_basis": "design_verified"},
    )
    assert dc["ok"] is True and dc["converged"] is True
    assert dc["completeness"] == "complete"
    assert dc["result"]["v_drop_v"] > 0.0
    assert dc["result"]["p_joule_w"] > 0.0
    assert dc["result"]["kcl_err_rel"] < 1e-10

    # Matches UI sending ports=[] with port_mode="auto_exploratory"
    et = run_power_multiphysics(
        board_path,
        workflow="electrothermal",
        component_powers_w={"U1": 0.5},
        current_a=1.5,
        ports=[],
        port_mode="auto_exploratory",
        allow_auto_ports=True,
        nx=10,
        ny=10,
    )
    assert et["ok"] is True and et["converged"] is True
    assert et["verification_basis"] == "screen_only"
    assert et["result"]["v_drop_v"] > 0.0
    assert et["result"]["t_rise_k"] > 0.0

    # Recompute exact round-trip + cross-board mismatch guard
    recomp = recompute_power_multiphysics_case(
        board_path,
        {"case_spec": st["case_spec"], "case_digest": st["case_digest"], "result_summary": st["result"]},
    )
    assert recomp["ok"] is True
    assert recomp["comparison"]["matches_digest"] is True
    assert recomp["comparison"]["board_sha256_match"] is True
    assert abs(recomp["comparison"]["deltas"]["t_max_c"]) < 1e-12

    # Bundle3d workflow via run_power_multiphysics
    b3d = run_power_multiphysics(
        board_path,
        workflow="bundle3d",
        component_powers_w={"U1": 1.2},
        current_a=1.5,
        ports=ports,
        port_mode="explicit",
        nx=8,
        ny=8,
        n_steps=4,
    )
    assert b3d["ok"] is True
    assert b3d["case_spec"]["workflow"] == "bundle3d"
    assert b3d["result"]["t_max_c"] > 25.0
    assert b3d["result"]["v_drop_v"] > 0.0

    # Different board SHA-256 on same component U1 (modified board revision) -> mismatch detected!
    rev2_path = tmp_path / "rail_board_rev2.kicad_pcb"
    rev2_path.write_text(
        board_path.read_text(encoding="utf-8").replace("(width 1.2)", "(width 1.6)", 1),
        encoding="utf-8",
    )
    mismatch_st = recompute_power_multiphysics_case(
        rev2_path,
        {"case_spec": st["case_spec"], "case_digest": st["case_digest"], "result_summary": st["result"]},
    )
    assert mismatch_st["comparison"]["board_sha256_match"] is False
    assert mismatch_st["comparison"]["matches_digest"] is False
    assert "board_sha256_mismatch" in mismatch_st["warnings"]


def test_power_service_validation_memory_budget_and_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(InputValidationError) as exc_val:
        run_power_multiphysics(
            DAPLINK_BOARD,
            workflow="steady_thermal",
            component_powers_w={"MISSING_PART": 1.0},
        )
    assert exc_val.value.error_code == "UNMAPPED_COMPONENT"
    assert getattr(exc_val.value, "user_message", "")

    with pytest.raises(MemoryBudgetExceededError) as exc_mem:
        run_power_multiphysics(
            DAPLINK_BOARD,
            workflow="steady_thermal",
            component_powers_w={"U1": 1.0},
            nx=256,
            ny=256,
            memory_budget_mb=1.0,
            low_precision_opt_in=False,
        )
    assert getattr(exc_mem.value, "error_code", "") == "MEMORY_BUDGET_EXCEEDED"
    assert getattr(exc_mem.value, "user_message", "")

    ev = threading.Event()
    ev.set()
    token = current_cancel.set(ev)
    try:
        cancelled = run_power_multiphysics(
            DAPLINK_BOARD,
            workflow="steady_thermal",
            component_powers_w={"U1": 1.0},
            nx=10,
            ny=10,
        )
    finally:
        current_cancel.reset(token)
    assert cancelled["ok"] is False
    assert cancelled["run_state"] == "cancelled"
    assert cancelled["error_code"] == "CANCELLED"

    import eprjphys.services.board_voxel_3d_mesh as mesh_mod

    def _raise_cancelled(*_a, **_kw):
        raise SolverCancelledError("cancelled by test")

    monkeypatch.setattr(mesh_mod, "solve_board_voxel_3d_thermal", _raise_cancelled)
    cancelled_exc = run_power_multiphysics(
        DAPLINK_BOARD,
        workflow="steady_thermal",
        component_powers_w={"U1": 1.0},
        nx=10,
        ny=10,
    )
    assert cancelled_exc["ok"] is False
    assert cancelled_exc["run_state"] == "cancelled"
    assert cancelled_exc["error_code"] == "CANCELLED"


# ---------------------------------------------------------------------------
# 2. Main CLI (`eprjphys power multiphysics`) & `multiphysics_cli`
# ---------------------------------------------------------------------------


def test_main_cli_power_multiphysics_and_case_roundtrip(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    case_file = tmp_path / "exported_case.json"
    rc = cli_main(
        [
            "power",
            "multiphysics",
            str(DAPLINK_BOARD),
            "--workflow",
            "steady_thermal",
            "--power",
            "U1=1.2",
            "--nx",
            "12",
            "--ny",
            "12",
            "--case-out",
            str(case_file),
            "--format",
            "json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["run_state"] == "completed"
    assert out["applied_params"]["nx"] == 12
    assert case_file.is_file()

    rc_recomp = cli_main(
        [
            "power",
            "multiphysics",
            str(DAPLINK_BOARD),
            "--case-in",
            str(case_file),
            "--format",
            "json",
        ]
    )
    assert rc_recomp == 0
    recomp = json.loads(capsys.readouterr().out)
    assert recomp["comparison"]["matches_digest"] is True
    assert recomp["comparison"]["board_sha256_match"] is True

    rc_md = cli_main(
        [
            "power",
            "multiphysics",
            str(DAPLINK_BOARD),
            "--workflow",
            "transient_thermal",
            "--power",
            "U1=1.0",
            "--nx",
            "8",
            "--ny",
            "8",
            "--t-end-s",
            "4.0",
            "--n-steps",
            "4",
            "--waveform",
            "pulse",
            "--t-on-s",
            "2.0",
            "--time-scheme",
            "crank_nicolson",
            "--format",
            "md",
        ]
    )
    assert rc_md == 0
    md_out = capsys.readouterr().out
    assert "transient_thermal" in md_out and "case_digest" in md_out

    # Invalid refdes must exit non-zero with structured error
    rc_bad = cli_main(
        [
            "power",
            "multiphysics",
            str(DAPLINK_BOARD),
            "--workflow",
            "steady_thermal",
            "--power",
            "NONEXISTENT=1.0",
        ]
    )
    assert rc_bad != 0
    err_txt = capsys.readouterr().err
    assert "UNMAPPED_COMPONENT" in err_txt


def test_multiphysics_cli_dc_ir_and_case_export_recompute(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board_path = _make_kicad_rail_board(tmp_path)
    ports_json = json.dumps(_explicit_vcc_ports())
    case_out = tmp_path / "dc_ir_case.json"

    rc = mp_cli_main(
        [
            "dc-ir",
            str(board_path),
            "--nx",
            "12",
            "--ny",
            "12",
            "--current-a",
            "2.0",
            "--ports-json",
            ports_json,
            "--case-out",
            str(case_out),
            "--format",
            "json",
        ]
    )
    assert rc == 0
    dc_out = json.loads(capsys.readouterr().out)
    assert dc_out["v_drop_v"] > 0.0
    assert dc_out["kcl_err_rel"] < 1e-10
    assert case_out.is_file()

    rc2 = mp_cli_main(
        [
            "dc-ir",
            str(board_path),
            "--case-in",
            str(case_out),
            "--format",
            "json",
        ]
    )
    assert rc2 == 0
    recomp = json.loads(capsys.readouterr().out)
    assert recomp["comparison"]["matches_digest"] is True


# ---------------------------------------------------------------------------
# 3. Bridge HTTP endpoints + cancellation + run_state + recompute
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_bridge_multiphysics_voxel_recompute_and_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = BridgeServer(
        host="127.0.0.1", port=0, quiet=True, cache_dir=tmp_path / "bridge_cache"
    )
    server.solve_semaphore = SolveSemaphore(1)
    loop = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    loop.start()

    def post(path: str, data: dict[str, object], request_id: str | None = None) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json", "X-EprjPhys-Client-Id": "mp-test"}
        if request_id:
            headers["X-Request-Id"] = request_id
        conn = HTTPConnection(*server.server_address[:2], timeout=15)
        try:
            conn.request("POST", "/api/v1/" + path, json.dumps(data), headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    try:
        board_path = _make_kicad_rail_board(tmp_path)
        import base64

        b64_rail = base64.b64encode(board_path.read_bytes()).decode("ascii")
        st_i1, info1 = post("inspect", {"filename": "rail_board.kicad_pcb", "content_base64": b64_rail})
        assert st_i1 == 200
        tok1 = info1["board_token"]

        b64_mini = base64.b64encode(MINI_2LAYER_BOARD.read_bytes()).decode("ascii")
        st_i2, info2 = post("inspect", {"filename": "mini_2layer.epro2", "content_base64": b64_mini})
        assert st_i2 == 200
        tok2 = info2["board_token"]

        # Steady thermal solve via Bridge
        st_s, res_s = post(
            "study/multiphysics-voxel",
            {
                "board_token": tok1,
                "workflow": "steady_thermal",
                "component_powers_w": {"U1": 1.2},
                "heat_sources": [{"id": "U1", "provenance": "explicit_component", "refdes": "U1", "power_w": 1.2}],
                "nx": 10,
                "ny": 10,
            },
            request_id="solve-mp-steady",
        )
        assert st_s == 200
        assert res_s["ok"] is True
        assert res_s["run_state"] == "completed"
        assert res_s["request_id"] == "solve-mp-steady"
        assert res_s["board_geometry_hash"] == info1["geometry_hash"]
        assert res_s["result"]["t_max_c"] > 25.0

        # Invalid explicit port returns HTTP 400 with structured error_code + user_message + run_state="failed"
        st_err, res_err = post(
            "study/multiphysics-voxel",
            {
                "board_token": tok1,
                "workflow": "dc_ir",
                "current_a": 1.5,
                "port_mode": "explicit",
                "ports": [],
                "nx": 10,
                "ny": 10,
            },
        )
        assert st_err == 400
        assert res_err["ok"] is False
        assert res_err["run_state"] == "failed"
        assert res_err["error_code"] == "MISSING_PORT"
        assert res_err["user_message"]

        # Recompute round-trip on matching board_token
        st_r, res_r = post(
            "study/multiphysics-voxel/recompute",
            {
                "board_token": tok1,
                "case_spec": res_s["case_spec"],
                "case_digest": res_s["case_digest"],
                "original_result": res_s["result"],
            },
        )
        assert st_r == 200
        assert res_r["board_geometry_hash"] == info1["geometry_hash"]
        assert res_r["comparison"]["matches_digest"] is True
        assert res_r["comparison"]["board_sha256_match"] is True
        assert abs(res_r["comparison"]["deltas"]["t_max_c"]) < 1e-12

        # Recompute on different board_token catches SHA mismatch
        st_r2, res_r2 = post(
            "study/multiphysics-voxel/recompute",
            {
                "board_token": tok2,
                "case_spec": res_s["case_spec"],
                "case_digest": res_s["case_digest"],
                "original_result": res_s["result"],
            },
        )
        assert st_r2 == 400 or res_r2["comparison"]["board_sha256_match"] is False

        # Live cancellation via /api/v1/jobs/cancel + X-Request-Id
        started = threading.Event()
        import eprjphys.services.board_voxel_3d_mesh as mesh_mod

        def slow_solve(*args, **kwargs):
            started.set()
            ev = current_cancel.get()
            assert ev is not None
            assert ev.wait(5.0)
            check_solver_cancelled()
            raise AssertionError("Should have cancelled")

        monkeypatch.setattr(mesh_mod, "solve_board_voxel_3d_thermal", slow_solve)
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                post,
                "study/multiphysics-voxel",
                {
                    "board_token": tok1,
                    "workflow": "steady_thermal",
                    "component_powers_w": {"U1": 1.0},
                    "nx": 10,
                    "ny": 10,
                },
                "solve-mp-cancel-1",
            )
            assert started.wait(3.0)
            st_c, res_c = post("jobs/cancel", {"request_id": "solve-mp-cancel-1"})
            assert st_c == 200 and res_c["matched"] is True
            status_killed, payload_killed = fut.result(timeout=5.0)
            assert status_killed == 409
            assert payload_killed["ok"] is False
            assert payload_killed["error_code"] == "CANCELLED"
            assert payload_killed["run_state"] == "cancelled"
            assert server.solve_semaphore.acquire(timeout=1.0)
            server.solve_semaphore.release()
    finally:
        server.shutdown()
        loop.join(timeout=3.0)
        server.server_close()


# ---------------------------------------------------------------------------
# 4. MCP tool (`eprjphys_power_multiphysics`)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.integration
async def test_mcp_power_multiphysics_solve_and_recompute() -> None:
    async with open_mcp_session() as (session, _app):
        res = await session.call_tool(
            "eprjphys_power_multiphysics",
            {
                "board_path": str(DAPLINK_BOARD),
                "workflow": "steady_thermal",
                "component_powers_w": {"U1": 1.2},
                "nx": 10,
                "ny": 10,
            },
        )
        assert not res.is_error
        data = parse_call_tool_dict(res)
        assert data["ok"] is True
        assert data["run_state"] == "completed"
        assert data["board_ref"].startswith("c_")
        assert data["result"]["t_max_c"] > 25.0

        # Recompute via exported case_json on board_ref
        case_bundle = {
            "case_spec": data["case_spec"],
            "case_digest": data["case_digest"],
            "result_summary": data["result"],
        }
        recomp_res = await session.call_tool(
            "eprjphys_power_multiphysics",
            {
                "board_ref": data["board_ref"],
                "case_json": json.dumps(case_bundle),
            },
        )
        assert not recomp_res.is_error
        recomp_data = parse_call_tool_dict(recomp_res)
        assert recomp_data["comparison"]["matches_digest"] is True

        # Validation error propagates cleanly as McpToolError with error_code
        bad = await session.call_tool(
            "eprjphys_power_multiphysics",
            {
                "board_path": str(DAPLINK_BOARD),
                "workflow": "steady_thermal",
                "component_powers_w": {"NO_SUCH_REF": 1.0},
            },
        )
        assert bad.is_error
        bad_data = parse_call_tool_dict(bad)
        assert bad_data["error_code"] == "UNMAPPED_COMPONENT"


# ---------------------------------------------------------------------------
# 5. board_full_signoff_report stackup derivation
# ---------------------------------------------------------------------------


def test_board_full_signoff_report_derives_stackup_thickness() -> None:
    def _make_board(diel_thickness_m: float) -> BoardGeometry:
        return BoardGeometry(
            name=f"board_{diel_thickness_m:.4f}",
            source_eda="jlc-eprj3",
            stackup=[
                StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35e-6),
                StackupLayer(
                    name="Core",
                    index=2,
                    kind="dielectric",
                    thickness_m=diel_thickness_m,
                    material="FR4",
                ),
                StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=35e-6),
            ],
            nets={"VCC": NetInfo(name="VCC", is_power=True)},
            outline=BoardOutline(
                exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 40.0), (0.0, 40.0))
            ),
            components=[Component(refdes="U1", component_id="c1", layer="TopLayer", x_mm=25.0, y_mm=20.0)],
            traces=[
                TraceSegment(
                    net="VCC",
                    layer="TopLayer",
                    start_mm=(5.0, 20.0),
                    end_mm=(45.0, 20.0),
                    width_mm=1.0,
                )
            ],
        )

    rep_thin = generate_board_full_signoff_report(_make_board(0.73e-3))
    rep_thick = generate_board_full_signoff_report(_make_board(2.33e-3))
    assert rep_thin["stackup_source"] == "board_stackup"
    assert rep_thick["stackup_source"] == "board_stackup"
    assert rep_thin["thickness_mm"] == pytest.approx(0.8, abs=1e-3)
    assert rep_thick["thickness_mm"] == pytest.approx(2.4, abs=1e-3)
    assert rep_thick["vibration"]["f_num_hz"][0] > rep_thin["vibration"]["f_num_hz"][0] * 2.5
    assert rep_thin["board_sha256"] != rep_thick["board_sha256"]
    assert rep_thin["requested_params"]["nx_modal"] == 48
    assert rep_thin["applied_params"]["thickness_mm"] == pytest.approx(0.8, abs=1e-3)


def test_run_power_multiphysics_rejects_invalid_time_params() -> None:
    import math
    from eprjphys.services.board_voxel_3d_case import InputValidationError
    from eprjphys.services.power_service import run_power_multiphysics

    for bad_t in (0.0, -5.0, math.nan, math.inf):
        with pytest.raises(InputValidationError) as exc_info:
            run_power_multiphysics(
                DAPLINK_BOARD,
                workflow="transient_thermal",
                component_powers_w={"U1": 1.0},
                t_end_s=bad_t,
                n_steps=4,
                nx=8,
                ny=8,
            )
        assert exc_info.value.error_code == "INVALID_TIME_END"

    for bad_n in (0, -2, True):
        with pytest.raises(InputValidationError) as exc_info:
            run_power_multiphysics(
                DAPLINK_BOARD,
                workflow="transient_thermal",
                component_powers_w={"U1": 1.0},
                t_end_s=1.0,
                n_steps=bad_n,
                nx=8,
                ny=8,
            )
        assert exc_info.value.error_code == "INVALID_TIME_STEPS"


def test_multiphysics_cli_bundle3d_case_export_and_recompute(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from eprjphys.services.multiphysics_cli import main as mp_cli_main
    from eprjphys.services.power_service import recompute_power_multiphysics_case

    case_out = tmp_path / "bundle3d_case.json"
    rc1 = mp_cli_main(
        [
            "bundle3d",
            str(MINI_2LAYER_BOARD),
            "--nx",
            "8",
            "--ny",
            "8",
            "--case-out",
            str(case_out),
            "--format",
            "json",
        ]
    )
    capsys.readouterr()
    assert rc1 == 0
    assert case_out.is_file()
    bundle = json.loads(case_out.read_text(encoding="utf-8"))
    assert bundle["case_spec"]["workflow"] == "bundle3d"
    assert bundle["result_summary"]["t_max_voxel_c"] > 25.0

    # Empty/missing board SHA or non-64-hex digest must never falsely pass matches_digest
    bad_digest_recomp = recompute_power_multiphysics_case(
        MINI_2LAYER_BOARD,
        bundle,
        case_digest="not-a-sha256",
    )
    assert bad_digest_recomp["comparison"]["matches_digest"] is False

    missing_board_sha_spec = json.loads(json.dumps(bundle))
    missing_board_sha_spec["case_spec"]["board"]["file_sha256"] = ""
    bad_sha_recomp = recompute_power_multiphysics_case(
        MINI_2LAYER_BOARD,
        missing_board_sha_spec,
    )
    assert bad_sha_recomp["comparison"]["board_sha256_match"] is False
    assert bad_sha_recomp["comparison"]["matches_digest"] is False

    rc2 = mp_cli_main(
        [
            "bundle3d",
            str(MINI_2LAYER_BOARD),
            "--case-in",
            str(case_out),
            "--format",
            "json",
        ]
    )
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0
    assert out2["comparison"]["matches_digest"] is True
