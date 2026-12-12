"""Regression checks for the design experiments. No change to the default production graph."""

from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def cut(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts import benchmark_cut_cell

    return benchmark_cut_cell


@pytest.fixture
def contact(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts import benchmark_via_contact

    return benchmark_via_contact


@pytest.mark.parametrize("angle", [0, 30, 45, 60, 135])
def test_strip_affine_patch_with_rotated_tensor(cut, angle):
    for h in (0.5, 0.125):
        for ratio in (1.0, 0.2):
            assert abs(cut.strip_error(angle, h, ratio)) < 1e-9


def test_cut_response_is_passive_conservative_and_respects_disconnection(cut):
    sides = [(0, 0), (0, 1)]
    for radius in (0.0, 0.43, 0.5):
        block = cut.tile_response(cut.neck(radius), sides, 1)
        np.testing.assert_allclose(block.sum(axis=1), 0, atol=1e-11)
        np.testing.assert_allclose(block, block.T, atol=1e-11)
        assert np.min(np.linalg.eigvalsh(block)) > -1e-11
        if radius == 0:
            assert block[0, 0] == pytest.approx(1)
        elif radius == 0.5:
            np.testing.assert_allclose(block, 0, atol=1e-11)
        else:
            assert 0 < block[0, 0] < 1


def test_rounded_neck_orientation_difference_decreases_with_refinement(cut):
    differences = []
    for divisions in (8, 16, 32):
        axis = cut.bridge_conductance(0, divisions)
        diagonal = cut.bridge_conductance(45, divisions)
        differences.append(abs(diagonal / axis - 1))
    assert differences[0] > differences[1] > differences[2]
    assert differences[2] < 0.002


def test_local_dual_probe_and_interface_update(cut):
    result = cut.patch_study()
    assert result.marked == (2, 2)
    assert result.eta > 0
    assert 0 < result.corrected_current < result.coarse_current < 0.5
    assert result.corrected_drop > result.coarse_drop
    assert result.mismatch_before > 0.1
    assert result.mismatch_after < 1e-11
    assert result.rebuild_error < 1e-11
    identity = cut.patch_study(divisions=1)
    assert identity.corrected_drop == pytest.approx(identity.coarse_drop, abs=1e-11)


def test_single_cell_radius_and_negative_resistance_guard(contact):
    ratio = contact.effective_radius_mm(np.array([[0, 0]]), 1.0)
    assert ratio == pytest.approx(0.1985, abs=0.0001)
    dc = contact.study(0.2)
    with pytest.raises(ValueError, match="Enlarge"):
        contact.contact_ohm(dc, dc.src_cell_ids, 0.1)


def test_coupon_contacts_and_two_via_split(contact):
    calibrated = []
    split = []
    for h in (0.5, 0.2, 0.125):
        dc = contact.study(h)
        original = dc.solve_with_temperature(solver="spsolve")
        baseline = contact.measure(dc, via=False, ports=False)
        assert baseline.resistance_mohm == pytest.approx(
            original.effective_resistance_ohm * 1e3, rel=1e-7
        )
        both = contact.measure(dc, via=True, ports=True)
        two = contact.measure(contact.study(h, second_via=True), via=True, ports=True)
        for m in (baseline, both, two):
            assert sum(m.currents_a) == pytest.approx(1, abs=1e-9)
            assert m.kcl_a < 1e-10
            assert m.power_error_w < 1e-11
        assert len(two.currents_a) == 2
        assert 0.5 < two.currents_a[0] < 1
        calibrated.append(both.resistance_mohm)
        split.append(two.currents_a[0])
    assert np.ptp(calibrated) / calibrated[-1] < 5e-4
    assert np.ptp(split) < 1e-5
