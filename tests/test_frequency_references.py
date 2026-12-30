"""Complex-frequency calibration fixtures, not hardware or manufacturing bounds."""

from dataclasses import replace

import numpy as np
import pytest
from scipy.sparse.linalg import spsolve
from scipy.special import jv, yv

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.units import CU_RHO_20C
from eprjphys.solvers.gnd_return import (
    GndReturnScanConfig,
    _build_frequency_pattern,
    _build_gnd_mesh,
    _frequency_system,
)
from eprjphys.solvers.impedance import _resolve_layer_transmission_geometry
from eprjphys.solvers.pdn_ic_target import evaluate_pdn_targets
from eprjphys.solvers.si_channel import lane_scattering
from eprjphys.solvers.si_crosstalk import scan_crosstalk
from eprjphys.solvers.si_line_rlgc import MIX, LineSpec, line_abcd, scattering
from eprjphys.solvers.si_pair import PairSection
from eprjphys.solvers.si_route import Lane
from eprjphys.solvers.si_via_ladder import ViaSpec, pad_capacitance, plate_impedance, via_scattering

MU = 4e-7 * np.pi
EPS = 8.8541878128e-12
C = 299792458.0
F = np.geomspace(1e7, 20e9, 161)


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def _rms_pct(actual, reference):
    return float(100 * np.linalg.norm(actual - reference) / np.linalg.norm(reference))


def _analytic_line(f, line):
    """Independent log-uniform Debye quadrature and travelling-wave reflection sum."""
    u, w = np.polynomial.legendre.leggauss(128)
    a, b = np.log(1e4), np.log(1e13)
    poles = np.exp((a + b) / 2 + u * (b - a) / 2)

    def debye(freq):
        return (b - a) / 2 * np.sum(w / (1 + 1j * np.asarray(freq)[..., None] / poles), axis=-1)

    at_1g = debye(1e9)
    eps = line.er * (1 - line.tan_delta * (debye(f) - at_1g.real) / at_1g.imag)
    s = 2j * np.pi * f
    rho = CU_RHO_20C
    area = line.t_mm * line.width_mm * 1e-6
    dc = rho / area
    skin_time = (area / ((line.t_mm + line.width_mm) * 1e-3)) ** 2 * MU / rho
    z = dc * np.sqrt(1 + s * skin_time) + s * line.z0_ohm * np.sqrt(line.er) / C
    y = s * eps / (line.z0_ohm * C * np.sqrt(line.er))
    impedance = np.sqrt(z / y)
    r = (impedance - 50) / (impedance + 50)
    transit = np.exp(-np.sqrt(z * y) * line.length_mm * 1e-3)
    return (
        np.stack([r * (1 - transit**2), transit * (1 - r**2)], axis=-1)
        / (1 - (transit * r) ** 2)[:, None]
    )


def _line_and_conversion():
    line = LineSpec(60, 50, 4.2, er=4.2, roughness="smooth", microstrip=False)
    partner = replace(line, length_mm=62, z0_ohm=54, width_mm=0.155)
    exact = _analytic_line(F, line)
    expected_n = _analytic_line(F, partner)
    physical = scattering(line_abcd(F, line))[:, :, 0]

    # Only one leg changes length, impedance and loss. No extra skew tail.
    def solve(p, n):
        modes = [[("line", p)], [("line", n)]]
        lane = Lane(("P", "N"), modes, 0, [], [], [], [PairSection(modes)])
        return MIX @ lane_scattering(F, lane) @ MIX.T

    mixed = solve(line, partner)
    actual = np.stack([mixed[:, 0, 0], mixed[:, 2, 0], mixed[:, 3, 0], mixed[:, 2, 1]], axis=1)
    expected = np.column_stack(
        [
            (exact + expected_n) / 2,
            ((exact[:, 1] - expected_n[:, 1]) / 2)[:, None].repeat(2, axis=1),
        ]
    )
    skewed = solve(line, replace(partner, length_mm=62.1))
    # Effective Dk and nominal Z held constant: vary dielectric loss tangent only.
    varied = scattering(line_abcd(F, replace(line, tan_delta=line.tan_delta * 1.2)))[:, :, 0]
    return {
        "linear_channel": (_rms_pct(physical, exact), _rms_pct(varied[:, 1], physical[:, 1])),
        "mixed_mode": (_rms_pct(actual, expected), _rms_pct(skewed[:, 3, 0], mixed[:, 3, 0])),
    }


def _radial(f, spec):
    """Continuous radial TEM line with a resistive via fence, not an LC ladder."""
    h = spec.spans_mm[0] * 1e-3
    k = 2 * np.pi * f * np.sqrt(spec.er) / C
    s = 2j * np.pi * f

    def basis(radius):
        x = k * radius
        factor = 2 * np.pi * x / (s * MU * h)
        return jv(0, x), yv(0, x), factor * jv(1, x), factor * yv(1, x)

    outer = spec.returns_mm[0] * 1e-3
    j0, y0, j1, y1 = basis(outer)
    load = 0.002 / len(spec.returns_mm)
    ratio = -(j0 - load * j1) / (y0 - load * y1)
    j0, y0, j1, y1 = basis(spec.antipad_mm * 0.5e-3)
    z = (j0 + ratio * y0) / (j1 + ratio * y1)
    barrel = MU * h / (2 * np.pi) * np.log(spec.antipad_mm / spec.drill_mm)
    # Independent nodal solution, same calibrated pad C on both sides.
    ypad = s * pad_capacitance(spec)
    branch = 1 / (z + s * barrel)
    matrix = branch[:, None, None] * np.array([[1, -1], [-1, 1]]) + (ypad + 1 / 50)[
        :, None, None
    ] * np.eye(2)
    v = np.linalg.solve(matrix, np.broadcast_to([[2 / 50], [0]], (len(f), 2, 1)))[:, :, 0]
    return z, v - [1, 0]


def _via():
    spec = ViaSpec(spans_mm=(0.45,), returns_mm=(0.9,))
    reference, exact = _radial(F, spec)
    radial = plate_impedance(F, spec, 0.45)
    actual = via_scattering(F, spec)[:, :, 0]
    varied = via_scattering(F, replace(spec, returns_mm=(0.99,)))[:, :, 0]
    return {
        "via_ladder": (_rms_pct(actual, exact), _rms_pct(varied[:, 1], actual[:, 1])),
        "radial_plate": (
            _rms_pct(radial, reference),
            _rms_pct(plate_impedance(F, replace(spec, returns_mm=(0.99,)), 0.45), radial),
        ),
    }


def _parallel_plate(dx_mm, er=4.0):
    """Uniform edge-pair source and opposite edge probe excite only TM_m0."""
    outline = ((0, 0), (500, 0), (500, 5), (0, 5))
    thickness, gap = 35e-6, 0.4e-3
    board = BoardGeometry(
        "cavity",
        stackup=[
            StackupLayer("G", 0, "copper", thickness),
            StackupLayer("D", 1, "dielectric", gap, permittivity=er, loss_tangent=0.02),
            StackupLayer("P", 2, "copper", thickness),
        ],
        nets={"GND": NetInfo("GND", is_ground=True), "VDD": NetInfo("VDD", is_power=True)},
        polygons=[CopperPolygon("GND", "G", outline), CopperPolygon("VDD", "P", outline)],
    )
    cfg = GndReturnScanConfig(
        dx_mm=dx_mm, include_skin_effect=False, ambient_temp_c=20, include_trace_mutual=False
    )
    mesh = _build_gnd_mesh(board, "GND", [], {}, cfg)
    # Only fix one common potential. An ideal differential short at the
    # reference cell would change the boundary condition of the cavity.
    mesh.ref_cav_nodes = np.empty(0, int)
    g = mesh.node_id[0]
    p = mesh.planes.nodes[1]
    assert np.array_equal(g >= 0, p >= 0)
    left = g[:, 1] >= 0
    x0, x1 = g[left, 1], g[left, -2]
    y0, y1 = p[left, 1], p[left, -2]
    pattern = _build_frequency_pattern(mesh, cfg, use_cav=True, include_ac_caps=True)
    freq = np.linspace(120e6, 180e6, 121)
    response = []
    for hz in freq:
        sys = _frequency_system(mesh, hz, x0, y0, [], cfg, pattern=pattern)
        voltage = spsolve(sys.matrix, sys.rhs.mean(axis=1))
        response.append((voltage[x1] - voltage[y1]).mean())
    omega = 2 * np.pi * freq
    z = (2 * 1.7241e-8 / thickness + 1j * omega * MU * gap) / 0.005
    y = omega * (0.02 + 1j) * EPS * er * 0.005 / gap
    gamma = np.sqrt(z * y)
    exact = np.sqrt(z / y) * np.cosh(gamma * dx_mm / 2000) ** 2 / np.sinh(gamma * 0.5)
    return freq, np.asarray(response), exact


def _cavity():
    freq, coarse, coarse_ref = _parallel_plate(5)
    _, fine, exact = _parallel_plate(2.5)
    _, _, varied = _parallel_plate(2.5, 4.04)
    coarse_err = _rms_pct(coarse, coarse_ref)
    fine_err = _rms_pct(fine, exact)
    assert fine_err < 0.3 * coarse_err
    assert abs(freq[np.argmax(abs(fine))] - 1 / (2 * 0.5 * np.sqrt(MU * EPS * 4))) <= 0.5e6
    return {"plane_cavity": (fine_err, _rms_pct(varied, exact))}


def _pdn():
    board = BoardGeometry(
        "lumped",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"GND": NetInfo("GND", is_ground=True), "VCC": NetInfo("VCC", is_power=True)},
        pads=[
            Pad("C1", "1", "VCC", "Top", 1.0, 2.0, 0.4, 0.4),
            Pad("C1", "2", "GND", "Top", 1.0, 1.0, 0.4, 0.4),
            Pad("U1", "1", "VCC", "Top", 3.0, 1.0, 0.4, 0.4),
        ],
        components=[Component("C1", "C1", "Top", 1.0, 1.5, value="100nF", footprint="0402")],
    )
    intent = PowerIntent(
        rails=[PowerRailIntent("VCC", 3.3, 1, load_refs=["U1"])], c_at_bias={"C1": 1e-7}
    )
    result = evaluate_pdn_targets(board, intent)["ics"][0]
    f = np.asarray(result["frequency_hz"])
    actual = np.asarray(result["z_ri_ohm"]) @ np.array([1, 1j])
    s = 2j * np.pi * f
    z1 = 0.01 + s * 1e-9

    def exact(c):
        z2 = 0.035 + s * (0.5e-9 + 2e-7 * 2e-4 * np.log(11)) + 1 / (s * c)
        return z1 * z2 / (z1 + z2)

    return {"pdn": (_rms_pct(actual, exact(1e-7)), _rms_pct(exact(0.9e-7), exact(1e-7)))}


def _coupled():
    length = 40.0
    board = BoardGeometry(
        "weak_lines",
        stackup=[
            StackupLayer("G1", 0, "copper", 35e-6),
            StackupLayer("D1", 1, "dielectric", 0.2e-3, permittivity=4.0),
            StackupLayer("S", 2, "copper", 35e-6),
            StackupLayer("D2", 3, "dielectric", 0.2e-3, permittivity=4.0),
            StackupLayer("G2", 4, "copper", 35e-6),
        ],
    )
    g = _resolve_layer_transmission_geometry(board, "S")

    def peaks(gap):
        board.traces = [
            TraceSegment(n, "S", (0.0, y), (length, y), 0.15)
            for n, y in (("CLK", 0.0), ("DATA", gap + 0.15))
        ]
        result = scan_crosstalk(board, ["CLK"], rise_ps=50, refine=False)
        even, odd, *_ = g.coupled(0.15, gap)
        ref = np.sqrt(even * odd)
        # Before the first round trip, the exact port voltage is the difference
        # of the two modal reflection coefficients, divided by two.
        expected = 50 * ((even - ref) / (even + ref) - (odd - ref) / (odd + ref))
        return result["max_next_pct"], expected

    actual, exact = peaks(0.30)
    varied, _ = peaks(0.33)
    return {"coupled_lines": (100 * abs(actual / exact - 1), 100 * abs(varied / actual - 1))}


def _mount():
    """Closed double integral for two parallel, regularized vertical filaments."""
    from eprjphys.solvers.decap_mounting import Fanout, partial_matrix_nh

    length = 1.6

    def solve(pitch):
        paths = [
            Fanout(((x, 0.0),), (), 0.3, ("B", x, 0.0), length, "pour", "land")
            for x in [0.0, pitch]
        ]
        m = partial_matrix_nh(paths, {"Top": 0, "B": length}, "Top")
        assert np.linalg.eigvalsh(m).min() > 0
        return m[0, 0] + m[1, 1] - m[0, 1] - m[1, 0]

    def integral(d):
        a = np.sqrt(d * d + 0.15**2)
        return 0.2 * (length * np.arcsinh(length / a) - np.hypot(length, a) + a)

    target = 2 * (integral(0) - integral(1.0))
    return {
        "mounting_esl": (100 * abs(solve(1.0) / target - 1), 100 * abs(solve(1.1) / solve(1.0) - 1))
    }


@pytest.mark.parametrize("case", [_cavity, _via, _line_and_conversion, _pdn, _coupled, _mount])
def test_complex_calibration(case):
    for level, (error, spread) in case().items():
        accuracy = tags(level)["accuracy"]
        assert error <= accuracy["benchmark"]["max_error_pct"]
        assert accuracy["uncertainty_kind"] == "fixture_input_sensitivity"
        assert accuracy["benchmark"]["observed_error_pct"] == pytest.approx(
            error, rel=1e-3, abs=1e-9
        )
        assert round(spread, 2) == pytest.approx(accuracy["typical_uncertainty_pct"], abs=0.01)
