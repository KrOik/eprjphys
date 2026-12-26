"""Physical package contacts and reciprocal heat transfer."""

import json
from dataclasses import asdict

import numpy as np
import pytest
import shapely

from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, StackupLayer
from eprjphys.solvers.pdn_multirail import device_intents_to_heat_sources
from eprjphys.solvers.plugin_contract import _coerce_heat_sources
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    extract_device_heat_sources_from_board,
    solve_thermal_25d,
)


@pytest.mark.parametrize("theta", [None, 42.0])
def test_only_mounting_face_lands_receive_heat(theta):
    triangle = CopperPolygon("A", "Top", ((1, 1), (2, 1), (1, 2)))
    board = BoardGeometry(
        name="lands",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("Top", "Bot"))],
        pads=[
            Pad("U1", "1", "A", "Top", 1.5, 1.5, 2, 2, copper_polygons=(triangle,)),
            Pad("U1", "2", "B", "Top", 4.5, 1.5, 1, 1),
            Pad("U1", "3", "C", "Top", 3.5, 1.5, 1, 1, is_placeholder=True),
            Pad("U1", "4", "D", "Bot", 2.5, 1.5, 1, 1),
        ],
    )
    device = DevicePowerIntent(refdes="U1", dissipation_w=0.001, theta_jb_c_per_w=theta)
    (source,) = extract_device_heat_sources_from_board(board, intent=PowerIntent(devices=[device]))
    (other,) = device_intents_to_heat_sources(board, [device])
    assert other.contact_wkb_hex == source.contact_wkb_hex
    (restored,) = _coerce_heat_sources(json.loads(json.dumps([asdict(source)])))
    assert restored == source
    assert shapely.from_wkb(restored.contact_wkb_hex).area == pytest.approx(1.5)
    result = solve_thermal_25d(
        [ThermalLayerSpec(n, 35e-6, 1.0) for n in ("Top", "Bot")],
        np.arange(6) + 0.5,
        np.arange(4) + 0.5,
        1,
        1,
        heat_sources=[restored],
    )
    assert np.argwhere(result.power_map_w != 0).tolist() == [[0, 1, 1], [0, 1, 4]]
    assert result.power_map_w.sum() == pytest.approx(0.001)
    if theta is None:
        assert result.power_map_w[0, 1, 1] == pytest.approx(0.001 / 3)


def test_epad_uses_actual_polygon_and_cutouts():
    ep = CopperPolygon(
        "GND",
        "Top",
        ((1, 1), (4, 1), (4, 4), (1, 4)),
        holes_mm=(((2, 2), (3, 2), (3, 3), (2, 3)),),
    )
    pads = [Pad("U1", str(i), "A", "Top", i, 0.5, 0.3, 0.3) for i in range(1, 5)]
    pads.append(Pad("U1", "EP", "GND", "Top", 2.5, 2.5, 3, 3, copper_polygons=(ep,)))
    board = BoardGeometry(name="ep", stackup=[StackupLayer("Top", 0, "copper", 35e-6)], pads=pads)
    device = DevicePowerIntent(refdes="U1", dissipation_w=0.001, package_family="QFN-4x4-EP")
    (source,) = extract_device_heat_sources_from_board(board, intent=PowerIntent(devices=[device]))
    land = shapely.from_wkb(source.contact_wkb_hex)
    # EPAD (8.0 mm^2 with center cutout) + 4 peripheral electrical leads (4 * 0.09 = 0.36 mm^2)
    assert land.area == pytest.approx(8.36)
    assert not land.contains(shapely.Point(2.5, 2.5))
    assert land.contains(shapely.Point(1, 0.5))


def test_hot_board_feeds_bare_package_without_clipping():
    source = HeatSourceSpec(
        "U1",
        "Top",
        (5, 5, 10, 10),
        0.0001,
        theta_jb_c_per_w=20,
        theta_jc_c_per_w=5,
        body_area_mm2=100,
    )
    result = solve_thermal_25d(
        [ThermalLayerSpec("Top", 35e-6, 1.0)],
        np.arange(10) + 0.5,
        np.arange(10) + 0.5,
        1,
        1,
        heat_sources=[source],
        materials=ThermalMaterialProps(
            h_conv_top_w_per_m2k=10,
            h_conv_bottom_w_per_m2k=10,
            include_radiation=False,
            use_temp_dependent_convection=False,
        ),
        joule_power_map_w=np.full((1, 10, 10), 0.0005),
        initial_temp_c=np.full((1, 10, 10), 40.0),
    )
    (dev,) = result.device_results
    assert dev.heat_to_board_w < 0
    assert dev.heat_to_top_w == pytest.approx((dev.junction_temp_c - 25) / 1005)
    assert dev.heat_to_board_w + dev.heat_to_top_w == pytest.approx(source.power_w)
