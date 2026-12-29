"""Cross-solver parity tests for passive value parsing and ground net classification."""

from __future__ import annotations

import math

import pytest

from eprjphys.core import is_ground_net_name as core_is_ground_net_name
from eprjphys.core.engineering_values import parse_engineering_value
from eprjphys.core.intent import is_ground_net_name
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.net_classification import is_ground_like_net, is_ground_net
from eprjphys.core.ota_registry import ota_pack_scope
from eprjphys.core.passive_fields import reactive, resistance
from eprjphys.solvers.declarative_assertions import _Circuit, _ground_nets
from eprjphys.solvers.gnd_return import (
    _is_plausible_ground_net,
    parse_capacitance_farads,
    parse_resistance_ohms,
)
from eprjphys.solvers.loop_ir import _detect_return_gnd_net
from eprjphys.solvers.return_geometry import _is_ground_net as return_geom_is_ground_net
from eprjphys.solvers.si_route import parse_series_resistance_ohm


def _comp(value: str = "", attrs: dict[str, str] | None = None) -> Component:
    return Component(
        "R1", "R1", "TopLayer", 0.0, 0.0, footprint="R0402", value=value, attributes=attrs or {}
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1Meg", 1e6),
        ("1meg", 1e6),
        ("4K7", 4700.0),
        ("4k7", 4700.0),
        ("0R", 0.0),
        ("2R2", 2.2),
        ("100mΩ", 0.1),
        ("33R", 33.0),
        ("10k", 1e4),
        ("1MΩ", 1e6),
    ],
)
def test_resistance_cross_solver_parity(text: str, expected: float) -> None:
    core_val = resistance(text)
    gnd_val = parse_resistance_ohms(text)
    si_val, assumed = parse_series_resistance_ohm(_comp(text))
    eng_val = parse_engineering_value(text)

    assert core_val is not None and math.isclose(core_val, expected, rel_tol=1e-12)
    assert gnd_val is not None and math.isclose(gnd_val, expected, rel_tol=1e-12)
    assert not assumed and math.isclose(si_val, expected, rel_tol=1e-12)
    assert eng_val is not None and math.isclose(eng_val, expected, rel_tol=1e-12)


def test_resistance_modes_and_edge_cases() -> None:
    # SMD package code guard in search/series-resistor parsing vs bare parsing
    assert resistance("0402", reject_smd_package_code=True) is None
    assert resistance("0603", reject_smd_package_code=True) is None
    assert resistance("0402", reject_smd_package_code=False) == pytest.approx(402.0)
    assert parse_series_resistance_ohm(_comp("0402")) == (22.0, True)

    # Descriptive BOM strings require search=True
    assert resistance(
        "RES 33R 1% 0402", search=True, reject_smd_package_code=True
    ) == pytest.approx(33.0)
    assert resistance(
        "RES 4K7 1% 0402", search=True, reject_smd_package_code=True
    ) == pytest.approx(4700.0)
    assert resistance(
        "RES 1Meg 5% 0402", search=True, reject_smd_package_code=True
    ) == pytest.approx(1e6)
    assert parse_series_resistance_ohm(_comp("RES 33R 1% 0402")) == (33.0, False)
    assert parse_series_resistance_ohm(_comp("RES 1Meg 5% 0402")) == (1e6, False)
    assert parse_series_resistance_ohm(
        _comp("", {"Description": "Thick Film 27Ω 1% 0402"})
    ) == (27.0, False)

    # allow_bare=False rejects bare numbers while accepting unit-qualified values
    assert resistance("51", allow_bare=False) is None
    assert resistance("51", allow_bare=True) == pytest.approx(51.0)
    assert resistance("51R", allow_bare=False) == pytest.approx(51.0)

    # milli_m=True treats uppercase MΩ / M as milliohms for ESR/DCR, while Meg stays 1e6
    assert resistance("100MΩ", milli_m=True) == pytest.approx(0.1)
    assert resistance("100MΩ", milli_m=False) == pytest.approx(1e8)
    assert resistance("100mΩ", milli_m=True) == pytest.approx(0.1)
    assert resistance("1Meg", milli_m=True) == pytest.approx(1e6)

    # Strict engineering value rejection preserved for declarative assertions
    for bad in ("-5V", "STM32F103", "1.2.3", "10k5k", "", None, True):
        assert parse_engineering_value(bad) is None


def test_capacitance_parity_and_calibrated_fallbacks() -> None:
    for text, expected in (("100nF", 100e-9), ("4u7", 4.7e-6), ("47uF", 47e-6)):
        assert reactive(text) == pytest.approx(expected)
        c_f, _, _ = parse_capacitance_farads(text, "C_0603")
        assert c_f == pytest.approx(expected)

    # Calibrated 0402 fallback (0.50 nH, 35.0 mOhm)
    c_0402, esl_0402, esr_0402 = parse_capacitance_farads("100nF", "C_0402")
    assert c_0402 == pytest.approx(100e-9)
    assert esl_0402 == pytest.approx(0.50e-9)
    assert esr_0402 == pytest.approx(0.035)


def test_ground_classification_cross_solver_parity() -> None:
    assert core_is_ground_net_name is is_ground_net_name

    board = BoardGeometry(
        name="gnd_parity",
        stackup=[StackupLayer("BottomLayer", 0, "copper", 35e-6)],
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "AGND": NetInfo("AGND"),
            "CUSTOM_REF": NetInfo("CUSTOM_REF", is_ground=True),
            "AVSS-12.0V": NetInfo("AVSS-12.0V"),
            "VSS_N5V": NetInfo("VSS_N5V"),
            "RTN": NetInfo("RTN"),
            "COM": NetInfo("COM"),
            "BAT-": NetInfo("BAT-"),
            "VCC_3V3": NetInfo("VCC_3V3", is_power=True),
        },
        polygons=[
            CopperPolygon("AGND", "BottomLayer", ((0, 0), (10, 0), (10, 10), (0, 10))),
            CopperPolygon("AVSS-12.0V", "BottomLayer", ((0, 0), (10, 0), (10, 10), (0, 10))),
            CopperPolygon("VSS_N5V", "BottomLayer", ((0, 0), (10, 0), (10, 10), (0, 10))),
        ],
        traces=[TraceSegment("VCC_3V3", "BottomLayer", (0, 0), (5, 0), 0.5)],
        pads=[
            Pad("U1", "1", "VCC_3V3", "BottomLayer", 1.0, 1.0, 0.5, 0.5),
            Pad("U1", "2", "AGND", "BottomLayer", 2.0, 1.0, 0.5, 0.5),
        ],
    )

    # Canonical ground names
    for name in ("GND", "AGND", "PGND", "DGND", "COM"):
        assert is_ground_net(name)
        assert is_ground_like_net(name)
        assert is_ground_net_name(name)
        assert return_geom_is_ground_net(name, board)
        assert _is_plausible_ground_net(board, name)

    # Voltage-tagged negative rails rejected everywhere (even with alias/pack flags)
    for neg_rail in ("AVSS-12.0V", "VSS_N5V"):
        assert not is_ground_net(neg_rail)
        assert not is_ground_net(neg_rail, board, include_aliases=True, include_pack_negative=True)
        assert not is_ground_like_net(neg_rail)
        assert not is_ground_net_name(neg_rail)
        assert not return_geom_is_ground_net(neg_rail, board)
        assert not _is_plausible_ground_net(board, neg_rail)

    # Unassigned nets rejected everywhere
    for empty in ("", "No Net", "unconnected-(U1-Pad1)"):
        assert not is_ground_net(empty, board, include_aliases=True, include_pack_negative=True)
        assert not is_ground_like_net(empty)
        assert not is_ground_net_name(empty)
        assert not return_geom_is_ground_net(empty, board)
        assert not _is_plausible_ground_net(board, empty)

    # Opt-in aliases and pack-negative terminals
    assert not is_ground_net("RTN")
    assert is_ground_net("RTN", include_aliases=True)
    assert _is_plausible_ground_net(board, "RTN")

    assert not is_ground_net("BAT-")
    assert is_ground_net("BAT-", include_pack_negative=True)
    assert _is_plausible_ground_net(board, "BAT-")

    # Explicit board.nets[net].is_ground honored across board-aware solvers
    assert is_ground_net("CUSTOM_REF", board)
    assert return_geom_is_ground_net("CUSTOM_REF", board)
    assert _is_plausible_ground_net(board, "CUSTOM_REF")

    # loop_ir selects AGND and never selects voltage-tagged negative rails
    assert _detect_return_gnd_net(board, "VCC_3V3", {"U1"}) == "AGND"

    # declarative_assertions._ground_nets agrees with is_ground_net
    circuit = _Circuit(
        pins={
            "U1": {
                "1": "VCC_3V3",
                "2": "AGND",
                "3": "AVSS-12.0V",
                "4": "VSS_N5V",
                "5": "COM",
            }
        },
        values={},
        source="netlist",
    )
    inferred_gnds, source = _ground_nets({}, board, circuit)
    assert source == "inferred"
    assert {"GND", "AGND", "CUSTOM_REF", "COM"}.issubset(inferred_gnds)
    assert "AVSS-12.0V" not in inferred_gnds
    assert "VSS_N5V" not in inferred_gnds

    # OTA ground pattern inherited consistently across all migrated entry points
    pack = {
        "schema_version": 1,
        "pack_id": "test-gnd-parity-ota",
        "revision": "1.0",
        "domains": {
            "interfaces_and_nets": {
                "net_patterns": {
                    "ground": [r"^CUSTOM_OTA_REF$"],
                }
            }
        },
    }
    assert not is_ground_net("CUSTOM_OTA_REF")
    with ota_pack_scope(pack):
        assert is_ground_net("CUSTOM_OTA_REF")
        assert is_ground_like_net("CUSTOM_OTA_REF")
        assert is_ground_net_name("CUSTOM_OTA_REF")
        assert return_geom_is_ground_net("CUSTOM_OTA_REF", board)
        assert _is_plausible_ground_net(board, "CUSTOM_OTA_REF")
        ota_circuit = _Circuit(
            pins={"U1": {"1": "CUSTOM_OTA_REF", "2": "AVSS-12.0V"}},
            values={},
            source="netlist",
        )
        ota_gnds, _ = _ground_nets({}, None, ota_circuit)
        assert ota_gnds == {"CUSTOM_OTA_REF"}
