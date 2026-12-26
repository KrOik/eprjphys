"""Unit tests for independent two-terminal DC path self-heating (path_heating.py)."""

from __future__ import annotations

import math

import pytest
import shapely as sh

from eprjphys.solvers.path_heating import _K_W_MK, _RHO_OHM_M, local_heating


def test_local_heating_input_validation_and_empty_geometry() -> None:
    island = sh.box(0.0, 0.0, 6.0, 2.0)
    start = sh.box(0.0, 0.0, 1.0, 2.0)
    end = sh.box(5.0, 0.0, 6.0, 2.0)

    with pytest.raises(ValueError, match="copper_um"):
        local_heating(island, start, end, demand_a=2.0, copper_um=0.0, rise_c=10.0)
    with pytest.raises(ValueError, match="copper_um"):
        local_heating(island, start, end, demand_a=2.0, copper_um=-35.0, rise_c=10.0)
    with pytest.raises(ValueError, match="demand_a"):
        local_heating(island, start, end, demand_a=-1.0, copper_um=35.0, rise_c=10.0)
    with pytest.raises(ValueError, match="rise_c"):
        local_heating(island, start, end, demand_a=2.0, copper_um=35.0, rise_c=0.0)
    with pytest.raises(ValueError, match="copper_um"):
        local_heating(island, start, end, demand_a=2.0, copper_um=math.nan, rise_c=10.0)

    empty_res = local_heating(sh.Polygon(), start, end, demand_a=2.0, copper_um=35.0, rise_c=10.0)
    assert empty_res["status"] == "unchecked"
    assert empty_res["window_mm"] is None


def test_local_heating_kohlrausch_relation_on_uniform_strip() -> None:
    island = sh.box(0.0, 0.0, 6.0, 2.0)
    start = sh.box(0.0, 0.0, 1.0, 2.0)
    end = sh.box(5.0, 0.0, 6.0, 2.0)
    res = local_heating(island, start, end, demand_a=5.0, copper_um=35.0, rise_c=20.0)
    assert res["status"] in {"review", "blocked"}
    for mesh in res["meshes"]:
        v = mesh["drop_mv"] * 1e-3
        expected_equal = v**2 / (8.0 * _RHO_OHM_M * _K_W_MK)
        assert mesh["equal_pad_rise_c"] == pytest.approx(expected_equal, rel=1e-4)
        assert mesh["one_sink_rise_c"] == pytest.approx(4.0 * expected_equal, rel=1e-4)
