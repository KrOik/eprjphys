"""Integration tests for P2 calibration suite and --reference-json CLI/MCP wiring."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.cli.main import main as cli_main
from eprjphys.pipeline import run_bench


def _write_reference_json(path: Path, *, actual_ir_mv: float, actual_z0_ohm: float) -> Path:
    payload = {
        "cases": [
            {
                "case_id": "siwave_dc_ir_demo",
                "domain": "dc_ir",
                "solver_source": "ANSYS_SIwave",
                "description": "Synthetic DC IR reference comparison",
                "metrics": [
                    {
                        "name": "max_ir_drop_mv",
                        "expected": 50.0,
                        "unit": "mV",
                        "tolerance": {"max_rel_err_pct": 5.0},
                    }
                ],
            },
            {
                "case_id": "polar_z0_demo",
                "domain": "impedance",
                "solver_source": "Polar_Si9000",
                "description": "Synthetic Z0 reference comparison",
                "metrics": [
                    {
                        "name": "z0_ohm",
                        "expected": 50.0,
                        "unit": "ohm",
                        "tolerance": {"max_rel_err_pct": 5.0},
                    }
                ],
            },
        ],
        "actuals_by_case": {
            "siwave_dc_ir_demo": {"max_ir_drop_mv": actual_ir_mv},
            "polar_z0_demo": {"z0_ohm": actual_z0_ohm},
        },
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def test_pipeline_run_bench_includes_jlc_and_2r_calibration() -> None:
    res = run_bench()
    # Backward-compatible keys
    assert res["benchmark"] == "1oz_straight_trace_50mm_x_2mm_3A"
    assert res["relative_error_pct"] <= 1.0
    assert res["electro_thermal_converged"] is True
    assert "analytical_ir_drop_mv" in res
    assert "fvm_ir_drop_mv" in res
    assert "steady_temp_c" in res

    # New P2 calibration suites
    assert res["passed"] is True
    assert res["jlc_impedance_calibration"]["passed"] is True
    assert res["thermal_2r_calibration"]["passed"] is True
    assert res["via_barrel_analytical_calibration"]["passed"] is True
    assert res["thermal_1d_conduction_calibration"]["passed"] is True
    if res.get("skfem_lshape_busbar_calibration") is not None:
        assert res["skfem_lshape_busbar_calibration"]["passed"] is True
    assert "reference_calibration" not in res


def test_cli_kit_calibrate_builtin_and_reference_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli_main(["kit", "benchmark"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is True
    assert out["jlc_impedance_calibration"]["passed"] is True
    assert out["thermal_2r_calibration"]["passed"] is True

    # Passing external reference JSON (within 5% tolerance)
    pass_json = _write_reference_json(
        tmp_path / "ref_pass.json",
        actual_ir_mv=51.0,
        actual_z0_ohm=49.2,
    )
    rc = cli_main(["kit", "benchmark", "--reference-json", str(pass_json)])
    assert rc == 0
    out_pass = json.loads(capsys.readouterr().out)
    assert out_pass["passed"] is True
    assert out_pass["reference_calibration"]["passed"] is True
    assert out_pass["reference_calibration"]["total_cases"] == 2
    assert out_pass["reference_calibration"]["passed_cases"] == 2

    # Failing external reference JSON (IR drop off by 20%, exceeds 5% tolerance)
    fail_json = _write_reference_json(
        tmp_path / "ref_fail.json",
        actual_ir_mv=60.0,
        actual_z0_ohm=49.5,
    )
    rc = cli_main(["kit", "benchmark", "--reference-json", str(fail_json)])
    assert rc == 1
    captured = capsys.readouterr()
    assert json.loads(captured.err)["ok"] is False
    out_fail = json.loads(captured.out)
    assert out_fail["passed"] is False
    assert out_fail["reference_calibration"]["passed"] is False
    assert out_fail["reference_calibration"]["passed_cases"] == 1


@pytest.mark.integration
def test_mcp_kit_calibrate_builtin_and_reference_json(tmp_path: Path) -> None:
    client = McpSyncTestClient()
    res = client.call_dict("eprjphys_kit_benchmark", {})
    assert res["ok"] is True
    assert res["passed"] is True
    assert res["jlc_impedance_calibration"]["passed"] is True
    assert res["thermal_2r_calibration"]["passed"] is True

    pass_json = _write_reference_json(
        tmp_path / "mcp_ref_pass.json",
        actual_ir_mv=50.5,
        actual_z0_ohm=50.2,
    )
    res_pass = client.call_dict("eprjphys_kit_benchmark", {"reference_json": str(pass_json)})
    assert res_pass["ok"] is True
    assert res_pass["passed"] is True
    assert res_pass["reference_calibration"]["passed"] is True

    fail_json = _write_reference_json(
        tmp_path / "mcp_ref_fail.json",
        actual_ir_mv=50.5,
        actual_z0_ohm=62.0,
    )
    res_fail = client.call_dict("eprjphys_kit_benchmark", {"reference_json": str(fail_json)})
    assert res_fail["ok"] is True
    assert res_fail["passed"] is False
    assert res_fail["reference_calibration"]["passed"] is False
