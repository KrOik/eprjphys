from dataclasses import replace

import numpy as np
import pytest

from eprjphys.solvers.xs_field_2d import C, CrossSection2D, solve_cross_section


@pytest.mark.parametrize(
    "xs",
    [
        CrossSection2D(0.25, 0.18),
        CrossSection2D(0.2, 0.17, upper_h_mm=0.17),
        CrossSection2D(0.24, 0.16, gap_mm=0.11),
    ],
)
def test_cross_section_energy_and_p2_agreement(xs, tmp_path):
    fv = solve_cross_section(xs, backend="fvm", resolution=7, fields=True, cache_dir=tmp_path)
    assert fv == solve_cross_section(
        xs, backend="fvm", resolution=7, fields=True, cache_dir=tmp_path
    )
    assert len(list(tmp_path.glob("*.json"))) == 1
    assert np.linalg.eigvalsh(fv["c_f_m"]).min() > 0
    assert np.allclose(np.array(fv["l_h_m"]) @ fv["c0_f_m"] * C**2, np.eye(len(xs.conductors())))
    assert np.min(fv["fields"]["phi_v"]) >= -1e-9
    if xs.upper_h_mm:
        assert fv["eps_eff"] == pytest.approx(xs.er)
    if xs.gap_mm:
        assert fv["z_odd_ohm"] < fv["z_even_ohm"]
    pytest.importorskip("skfem")
    fem = solve_cross_section(xs, backend="fem", resolution=5, cache_dir=tmp_path, cache_size=1)
    for key in ("z0_ohm", "z_diff_ohm"):
        if key in fv:
            assert fv[key] == pytest.approx(fem[key], rel=0.01)
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_coplanar_and_cutout():
    xs = CrossSection2D(0.2, 0.16)

    def z(section):
        return solve_cross_section(section, backend="fvm", resolution=7, cache_size=0)["z0_ohm"]

    values = [
        z(replace(xs, coplanar_mm=((-2, -0.1 - gap), (0.1 + gap, 2))))
        for gap in [0.05, 0.15, 0.4, 1.0]
    ]
    assert all(b > a for a, b in zip(values, values[1:], strict=False))
    assert values[-1] == pytest.approx(z(xs), rel=0.01)
    assert z(replace(xs, slots_mm=((-0.15, 0.15),))) > z(xs)


@pytest.mark.parametrize("backend", ["fvm", "fem"])
def test_coaxial_reference(backend):
    from eprjphys.solvers.xs_field_2d import EPS0, axisymmetric_capacitance

    if backend == "fem":
        pytest.importorskip("skfem")
    actual = axisymmetric_capacitance(0.25, 0.8, 3.5, backend=backend)
    exact = 2 * np.pi * EPS0 * 3.5 / np.log(0.8 / 0.25)
    assert actual == pytest.approx(exact, rel=0.001)


def test_unclipped_coplanar_zone_warns_instead_of_shorting_field(tmp_path):
    from eprjphys.adapters import load_board
    from eprjphys.core.intent import PowerIntent
    from eprjphys.solvers.board_studies import run_study
    from test_whatif_and_kicad import KICAD_2LAYER

    path = tmp_path / "zones.kicad_pcb"
    path.write_text(KICAD_2LAYER, encoding="utf8")
    result = run_study(
        load_board(path),
        PowerIntent(),
        "fabband",
        dict(fields=True, solver="field_2d", backend="fvm", compare=False),
    )
    assert result["section"]["warnings"] == ["overlapping_coplanar_pour_omitted"]
    assert "USB_DP" in result["note"]
