"""Guard distributed PDN stamps, reduced sweep output and exact SI section reuse."""

from dataclasses import replace

import numpy as np
import pytest
from scipy.sparse import csr_matrix

from eprjphys.solvers import impedance, pdn_ac, xs_field_2d


def test_wide_contact_and_source_are_linear_size_and_schur_equivalent():
    n = 930
    inc = np.zeros((n, 3))
    inc[0, 0] = 1
    inc[:, 1] = 1 / n
    inc[-2:, 2] = [-1, 1]
    base = np.array([0, 100, 50])
    contact = np.full((1, n), -1 / (n - 1))
    contact[0, 0] = 1
    rhs, fixed = pdn_ac._stamp_port_branches(inc, base, csr_matrix(contact))
    assert fixed.shape == (n + 2, n + 2)
    assert fixed.nnz <= 4 * n + 6
    np.testing.assert_array_equal(rhs[:n], inc)
    assert not rhs[n:].any()
    for z in (1e-5 + 2e-6j, 0.3 + 1.5j):
        # Test the action of the Schur complement without building a dense reference.
        v = np.linspace(-1, 2, n)
        currents = np.array([(contact @ v)[0] / z, (inc[:, 1] @ v) * base[1]])
        matrix = fixed.astype(complex)
        matrix[n, n] = -z
        actual = matrix @ np.r_[v, currents]
        expected = inc @ (base * (inc.T @ v)) + contact.T @ ((contact @ v) / z)
        np.testing.assert_allclose(actual[:n], expected, rtol=1e-12, atol=1e-10)
        np.testing.assert_allclose(actual[n:], 0, atol=1e-12)


@pytest.mark.parametrize("ports", [slice(0, 1), slice(-2, None)])
def test_selected_pdn_response_keeps_other_port_loading_across_batches(ports):
    n = 16
    anchors = np.array([1e5, 1e6, 1e7, 1e8])
    freq = np.geomspace(1e5, 1e8, 2201)
    # Exercise both RL and admittance intervals.
    matrix = np.eye(n) + np.full((n, n), 0.02)
    cu = matrix * (0.12 + 1j * np.array([0.01, 0.1, 1, -0.5]))[:, None, None]
    delta = (1 + 1j * freq[:, None] / 1e6) * np.arange(n)
    full = pdn_ac._interpolate_copper_response(freq, anchors, cu, delta)
    selected = pdn_ac._interpolate_copper_response(freq, anchors, cu, delta, ports=ports)
    np.testing.assert_allclose(selected, full[:, ports, ports], rtol=1e-12, atol=1e-13)


def test_scan_cache_distinguishes_section_material_geometry_backend_and_resolution(monkeypatch):
    calls = []

    def solve(xs, **kwargs):
        calls.append((xs, kwargs))
        return {"z0_ohm": len(calls)}

    cache = impedance._scan_field_section
    cache.cache_clear()
    monkeypatch.setattr(xs_field_2d, "solve_cross_section", solve)
    xs = xs_field_2d.CrossSection2D(0.17, 0.12, gap_mm=0.15)
    try:
        assert cache(xs, "fvm", 6) == cache(replace(xs), "fvm", 6)
        cache(replace(xs, gap_mm=0.15000001), "fvm", 6)
        cache(replace(xs, er=4.1), "fvm", 6)
        cache(xs, "fem", 6)
        cache(xs, "fvm", 7)
        assert len(calls) == 5
    finally:
        cache.cache_clear()
