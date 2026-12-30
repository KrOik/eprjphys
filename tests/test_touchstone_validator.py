"""Tests for Touchstone 1.1 exporter, parser & passivity/reciprocity/causality validator."""

from __future__ import annotations

import numpy as np

from eprjphys.solvers.touchstone_validator import (
    export_and_validate_mtl_touchstone,
    export_touchstone,
    parse_touchstone,
    validate_sparam_network,
)


def test_touchstone_roundtrip_all_formats_2p_and_4p() -> None:
    freqs = np.linspace(1e8, 5e9, 5)
    for n_ports in (2, 4):
        mats = np.zeros((5, n_ports, n_ports), dtype=np.complex128)
        for i in range(5):
            a = 0.05 * np.exp(-1j * 0.2 * i) * np.eye(n_ports)
            b = 0.8 * np.exp(-1j * 0.5 * i) * np.eye(n_ports)[::-1]
            mats[i] = a + b
        for fmt in ("RI", "MA", "DB"):
            txt = export_touchstone(freqs, mats, z0_ohm=50.0, fmt=fmt)
            parsed = parse_touchstone(txt)
            assert parsed["n_ports"] == n_ports
            assert np.allclose(parsed["freqs_hz"], freqs, rtol=1e-9)
            assert np.max(np.abs(parsed["s_matrices"] - mats)) < 1e-9


def test_mtl_s4p_validation_and_synthetic_failures() -> None:
    res = export_and_validate_mtl_touchstone(n_lines=2, n_freqs=24, fmt="RI")
    assert res["extension"] == ".s4p"
    assert res["passive"] is True
    assert res["reciprocal"] is True
    assert res["causal_ok"] is True
    assert res["roundtrip_max_err"] < 1e-9

    freqs = np.linspace(1e8, 2e9, 4)
    active = np.array([[[0.0, 1.5], [1.5, 0.0]] for _ in range(4)], dtype=np.complex128)
    assert validate_sparam_network(freqs, active)["passive"] is False

    isolator = np.array([[[0.0, 0.0], [0.9, 0.0]] for _ in range(4)], dtype=np.complex128)
    v_iso = validate_sparam_network(freqs, isolator)
    assert v_iso["passive"] is True
    assert v_iso["reciprocal"] is False
