"""Tests for standalone EprjPhys multiphysics CLI runner."""

from __future__ import annotations

import json

from eprjphys.services.multiphysics_cli import main


def test_multiphysics_cli_benchmark_and_fixtures(capsys) -> None:
    rc = main(["benchmark", "--format", "json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["all_passed"] is True
    assert out["total"] >= 70

    rc = main(["fixtures", "--format", "json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["all_passed"] is True
    assert out["total"] >= 5


def test_multiphysics_cli_voxel_and_report(capsys, tmp_path) -> None:
    rc = main(["voxel", "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["cu_voxel_fraction"] > 0.3
    assert out["energy_err_rel"] < 1e-10

    rc = main(["report", "tests/fixtures/public/mini_4layer.eprj3", "--format", "md"])
    assert rc == 0
    md = capsys.readouterr().out
    assert "PASS" in md and "mini_4layer.eprj3" in md

    rc = main(
        [
            "voxel-transient",
            "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
            "--t-end-s",
            "6.0",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["monotone"] is True
    assert out["energy_err_rel"] < 1e-10

    rc = main(
        [
            "voxel-et",
            "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
            "--nx",
            "10",
            "--ny",
            "10",
            "--current-a",
            "2.0",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["kcl_err_rel"] < 1e-11
    assert out["energy_err_rel"] < 1e-11

    rc = main(
        [
            "redesign",
            "tests/fixtures/public/mini_4layer.eprj3",
            "--nx",
            "12",
            "--ny",
            "12",
            "--power-w",
            "3.0",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["all_conservation_passed"] is True
    assert out["max_reduction_k"] > 0.0

    vtk_out = tmp_path / "cli_out.vtk"
    rc = main(
        [
            "voxel-vtk",
            "tests/fixtures/public/mini_2layer.epro2",
            "--output",
            str(vtk_out),
            "--nx",
            "10",
            "--ny",
            "10",
        ]
    )
    assert rc == 0 and vtk_out.exists()
    out = json.loads(capsys.readouterr().out)
    assert out["vtk_roundtrip_err_k"] < 1e-5

    rc = main(["bundle3d", "tests/fixtures/public/mini_2layer.epro2", "--format", "md"])
    assert rc == 0
    md_b3d = capsys.readouterr().out
    assert "PASS" in md_b3d and "mini_2layer.epro2" in md_b3d

    rc = main(
        [
            "compare",
            "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
            "tests/fixtures/public/tutorial_demo/daplink_sanitized_v2.epro2",
            "--nx",
            "10",
            "--ny",
            "10",
            "--format",
            "md",
        ]
    )
    assert rc == 0
    md_cmp = capsys.readouterr().out
    assert "PASS" in md_cmp and "daplink_sanitized_v2.epro2" in md_cmp

    rc = main(["voxel-gci", "tests/fixtures/public/mini_2layer.epro2", "--format", "md"])
    assert rc == 0
    md_gci = capsys.readouterr().out
    assert "PASS" in md_gci and "GCI" in md_gci

    rc = main(["voxel-rc", "tests/fixtures/public/mini_2layer.epro2", "--format", "spice"])
    assert rc == 0
    spice_out = capsys.readouterr().out
    assert ".SUBCKT" in spice_out and ".ENDS" in spice_out

    rc = main(
        [
            "voxel-sens",
            "tests/fixtures/public/mini_2layer.epro2",
            "--nx",
            "10",
            "--ny",
            "10",
            "--format",
            "md",
        ]
    )
    assert rc == 0
    md_sens = capsys.readouterr().out
    assert "PASS" in md_sens and "dT_pk/dk_xy" in md_sens
