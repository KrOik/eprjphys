"""Quasi-static SI impedance, edge-coupled diff-pair and board-level skew scanner tests."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    NetInfo,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.payload import dumps_canonical
from eprjphys.solvers import (
    BoardImpedanceReport,
    detect_differential_pairs,
    edge_coupled_diff_impedance,
    infer_target_diff_impedance_ohm,
    microstrip_z0_ohm,
    propagation_delay_ps,
    scan_board_impedance,
    stripline_z0_ohm,
)
from eprjphys.solvers.impedance import _resolve_layer_transmission_geometry

MINI_EPRJ3 = Path(__file__).parent / "fixtures" / "public" / "mini_4layer.eprj3"
C0 = 299_792_458.0
T_1OZ = 0.035


# ---------------------------------------------------------------------------
# Analytical primitives
# ---------------------------------------------------------------------------
def test_microstrip_50_ohm_reference() -> None:
    z0, eps_eff = microstrip_z0_ohm(0.36, 0.2, T_1OZ, 4.2)
    assert 46.0 <= z0 <= 54.0
    assert 2.9 < eps_eff < 3.5  # (er + 1) / 2 < eps_eff < er
    assert (4.2 + 1.0) / 2.0 < eps_eff < 4.2


def test_microstrip_monotonic_in_w_h_er() -> None:
    zs_w = [microstrip_z0_ohm(w, 0.2, T_1OZ, 4.2)[0] for w in (0.1, 0.2, 0.36, 0.6, 1.0)]
    assert all(a > b for a, b in zip(zs_w, zs_w[1:], strict=False))
    zs_h = [microstrip_z0_ohm(0.36, h, T_1OZ, 4.2)[0] for h in (0.1, 0.2, 0.4, 0.8)]
    assert all(a < b for a, b in zip(zs_h, zs_h[1:], strict=False))
    zs_er = [microstrip_z0_ohm(0.36, 0.2, T_1OZ, er)[0] for er in (3.0, 3.5, 4.2, 4.8)]
    assert all(a > b for a, b in zip(zs_er, zs_er[1:], strict=False))
    # Thicker copper widens the effective width -> lower impedance.
    assert microstrip_z0_ohm(0.2, 0.2, 0.07, 4.2)[0] < microstrip_z0_ohm(0.2, 0.2, 0.0, 4.2)[0]


def test_microstrip_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        microstrip_z0_ohm(0.0, 0.2, T_1OZ)
    with pytest.raises(ValueError):
        microstrip_z0_ohm(0.2, -0.1, T_1OZ)
    with pytest.raises(ValueError):
        microstrip_z0_ohm(0.2, 0.2, -0.01)


def test_symmetric_stripline_reference_and_monotonicity() -> None:
    # w = 0.15 mm, 0.2 mm dielectric each side, 1 oz -> ~50 ohm (Wadell / IPC-2141).
    b = 2 * 0.2 + T_1OZ
    z0, eps_eff = stripline_z0_ohm(0.15, b, T_1OZ, 4.2)
    assert 45.0 <= z0 <= 55.0
    assert eps_eff == pytest.approx(4.2)

    zs_w = [stripline_z0_ohm(w, b, T_1OZ, 4.2)[0] for w in (0.08, 0.12, 0.15, 0.25)]
    assert all(a > b_ for a, b_ in zip(zs_w, zs_w[1:], strict=False))
    zs_b = [stripline_z0_ohm(0.15, bb, T_1OZ, 4.2)[0] for bb in (0.3, 0.435, 0.6, 1.0)]
    assert all(a < b_ for a, b_ in zip(zs_b, zs_b[1:], strict=False))
    zs_er = [stripline_z0_ohm(0.15, b, T_1OZ, er)[0] for er in (3.0, 4.2, 4.8)]
    assert all(a > b_ for a, b_ in zip(zs_er, zs_er[1:], strict=False))
    # Homogeneous: Z0 scales exactly with 1/sqrt(er).
    assert zs_er[0] / zs_er[1] == pytest.approx(math.sqrt(4.2 / 3.0), rel=1e-9)


def test_asymmetric_stripline_offset() -> None:
    t = T_1OZ
    # Centered offset reduces exactly to symmetric stripline.
    b_sym = 0.4 + t
    assert stripline_z0_ohm(0.15, b_sym, t, 4.2, h1_mm=0.2)[0] == pytest.approx(
        stripline_z0_ohm(0.15, b_sym, t, 4.2)[0], rel=1e-12
    )
    # Pushing the far plane away raises Z0 but stays below the microstrip-like limit.
    z_near = stripline_z0_ohm(0.15, 0.2 + 0.2 + t, t, 4.2, h1_mm=0.2)[0]
    z_off = stripline_z0_ohm(0.15, 0.2 + 0.6 + t, t, 4.2, h1_mm=0.2)[0]
    z_sym_far = stripline_z0_ohm(0.15, 2 * 0.6 + t, t, 4.2)[0]
    assert z_near < z_off < z_sym_far
    with pytest.raises(ValueError):
        stripline_z0_ohm(0.15, 0.4, t, 4.2, h1_mm=0.4)


def test_propagation_delay_exact() -> None:
    assert propagation_delay_ps(100.0, 1.0) == pytest.approx(0.1 / C0 * 1e12, rel=1e-12)
    assert propagation_delay_ps(50.0, 4.0) == pytest.approx(0.05 * 2.0 / C0 * 1e12, rel=1e-12)
    # ~ 6.1 ps/mm on FR4 microstrip, ~6.8 ps/mm stripline.
    _, eps_ms = microstrip_z0_ohm(0.36, 0.2, T_1OZ, 4.2)
    assert 5.5 < propagation_delay_ps(1.0, eps_ms) < 6.5
    assert propagation_delay_ps(1.0, 4.2) == pytest.approx(6.836, abs=1e-3)


# ---------------------------------------------------------------------------
# Edge-coupled differential impedance
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("topology", ["microstrip", "stripline"])
def test_edge_coupled_bounds_and_convergence(topology: str) -> None:
    w, h, t = 0.15, 0.2, T_1OZ
    if topology == "microstrip":
        z0, _ = microstrip_z0_ohm(w, h, t, 4.2)
    else:
        z0, _ = stripline_z0_ohm(w, 2 * h + t, t, 4.2)

    prev_diff = 0.0
    for s in (0.08, 0.1, 0.15, 0.2, 0.3, 0.5, 1.0, 2.0):
        z_even, z_odd, z_diff, _ = edge_coupled_diff_impedance(
            w, s, h, t, 4.2, topology=topology
        )
        assert z_odd < z0 < z_even
        assert z_diff == pytest.approx(2.0 * z_odd)
        assert z_diff < 2.0 * z0
        assert z_diff > prev_diff  # monotonic approach from below
        prev_diff = z_diff
    _, _, z_far, _ = edge_coupled_diff_impedance(w, 20.0, h, t, 4.2, topology=topology)
    assert z_far == pytest.approx(2.0 * z0, rel=1e-6)


def test_edge_coupled_asymmetric_stripline_and_bad_topology() -> None:
    z_even, z_odd, z_diff, eps = edge_coupled_diff_impedance(
        0.12, 0.15, 0.15, 0.0175, 4.0,
        topology="asymmetric_stripline", b_mm=0.15 + 0.4 + 0.0175, h1_mm=0.15,
    )
    assert z_odd < z_even and z_diff == pytest.approx(2 * z_odd) and eps == 4.0
    with pytest.raises(ValueError):
        edge_coupled_diff_impedance(0.1, 0.1, 0.1, 0.035, topology="coplanar")


def test_usb_90_and_pcie_100_ohm_geometries() -> None:
    # 1 oz outer layer over 0.2 mm FR4 prepreg.
    _, _, z_usb, _ = edge_coupled_diff_impedance(0.2, 0.1, 0.2, T_1OZ, 4.2)
    _, _, z_pcie, _ = edge_coupled_diff_impedance(0.2, 0.15, 0.2, T_1OZ, 4.2)
    assert abs(z_usb - 90.0) / 90.0 < 0.10
    assert abs(z_pcie - 100.0) / 100.0 < 0.10
    assert infer_target_diff_impedance_ohm("USB") == 90.0
    assert infer_target_diff_impedance_ohm("USB3_SSTX") == 90.0
    assert infer_target_diff_impedance_ohm("D") == 90.0
    assert infer_target_diff_impedance_ohm("DP/DM") == 90.0
    for name in ("PCIE_TX0", "ETH_TX", "HDMI_D0", "MIPI_CSI_D0", "LVDS_CLK", "DDR_CK", "XYZ"):
        assert infer_target_diff_impedance_ohm(name) == 100.0


# ---------------------------------------------------------------------------
# Differential pair naming
# ---------------------------------------------------------------------------
def test_detect_differential_pairs_families() -> None:
    nets = [
        "USB_DM", "USB_DP", "PCIE_TX0_N", "PCIE_TX0_P", "LVDS_CLK+", "LVDS_CLK-",
        "D+", "D-", "ETH_TXP", "ETH_TXN", "eth_rxp", "eth_rxn", "MIPI_DP", "MIPI_DN",
        "CLKP", "CLKN", "GND", "PGND", "+3V3", "VCC_P", "VCC_N", "VDD+", "VDD-",
        "UNPAIRED_P", "SPI_MOSI",
    ]
    pairs = detect_differential_pairs(nets)
    by_name = {name: (p, n) for name, p, n in pairs}
    assert by_name["USB"] == ("USB_DP", "USB_DM")
    assert by_name["PCIE_TX0"] == ("PCIE_TX0_P", "PCIE_TX0_N")
    assert by_name["LVDS_CLK"] == ("LVDS_CLK+", "LVDS_CLK-")
    assert by_name["D"] == ("D+", "D-")
    assert by_name["ETH_TX"] == ("ETH_TXP", "ETH_TXN")
    assert by_name["eth_rx"] == ("eth_rxp", "eth_rxn")
    assert by_name["MIPI"] == ("MIPI_DP", "MIPI_DN")
    assert by_name["CLK"] == ("CLKP", "CLKN")

    members = [n for _, p, q in pairs for n in (p, q)]
    assert len(members) == len(set(members))  # never double-matched
    for rejected in ("GND", "PGND", "+3V3", "VCC_P", "VCC_N", "VDD+", "VDD-", "UNPAIRED_P"):
        assert rejected not in members
    # Deterministic regardless of input order.
    assert detect_differential_pairs(list(reversed(nets))) == pairs


# ---------------------------------------------------------------------------
# Stackup extraction
# ---------------------------------------------------------------------------
def _stackup_4layer(er: float = 4.2) -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("PP1", 2, "dielectric", 0.2e-3, "PP", permittivity=er),
        StackupLayer("Inner1_GND", 3, "copper", 35e-6),
        StackupLayer("Core", 4, "dielectric", 1.0e-3, "FR4", permittivity=er),
        StackupLayer("Inner2_PWR", 5, "copper", 35e-6),
        StackupLayer("PP2", 6, "dielectric", 0.2e-3, "PP", permittivity=er),
        StackupLayer("BottomLayer", 7, "copper", 35e-6),
    ]


def test_resolve_layer_geometry_4layer() -> None:
    board = BoardGeometry(name="b4", stackup=_stackup_4layer(4.3))
    top = _resolve_layer_transmission_geometry(board, "TopLayer")
    assert top.topology == "microstrip"
    assert top.h_mm == pytest.approx(0.2) and top.t_mm == pytest.approx(0.035)
    assert top.er == pytest.approx(4.3) and top.reference_layers == ("Inner1_GND",)

    inner = _resolve_layer_transmission_geometry(board, "Inner1_GND")
    assert inner.topology == "asymmetric_stripline"
    assert inner.h1_mm == pytest.approx(0.2) and inner.h2_mm == pytest.approx(1.0)
    assert inner.b_mm == pytest.approx(1.235)


def test_resolve_layer_geometry_without_dielectrics() -> None:
    two = BoardGeometry(
        name="b2",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", 35e-6),
            StackupLayer("BottomLayer", 2, "copper", 35e-6),
        ],
    )
    g2 = _resolve_layer_transmission_geometry(two, "TopLayer", default_er=4.5)
    assert g2.topology == "microstrip" and g2.inferred
    assert g2.h_mm == pytest.approx(1.6 - 0.07) and g2.er == 4.5

    six = BoardGeometry(
        name="b6",
        stackup=[StackupLayer(f"L{i}", i, "copper", 35e-6) for i in range(1, 7)],
    )
    g_top = _resolve_layer_transmission_geometry(six, "L1")
    g_in = _resolve_layer_transmission_geometry(six, "L3")
    assert g_top.topology == "microstrip" and g_top.h_mm == pytest.approx(0.2)
    assert g_in.topology == "stripline" and g_in.b_mm is not None and g_in.inferred
    # Unknown layer falls back gracefully.
    assert _resolve_layer_transmission_geometry(six, "Nope").topology == "microstrip"


# ---------------------------------------------------------------------------
# Synthetic 4-layer board scan
# ---------------------------------------------------------------------------
def _seg(net: str, a: tuple[float, float], b: tuple[float, float], w: float,
         layer: str = "TopLayer") -> TraceSegment:
    return TraceSegment(net=net, layer=layer, start_mm=a, end_mm=b, width_mm=w)


def _synthetic_board() -> BoardGeometry:
    traces = [
        # (good) 50 ohm single-ended clock.
        _seg("SYS_CLK", (0.0, 0.0), (30.0, 0.0), 0.36),
        # (a) wrong width -> ~75 ohm.
        _seg("SPI_CLK", (0.0, 10.0), (30.0, 10.0), 0.12),
        # (b) mid-net width change -> impedance step at (15, 20).
        _seg("SDIO_CLK", (0.0, 20.0), (15.0, 20.0), 0.36),
        _seg("SDIO_CLK", (15.0, 20.0), (30.0, 20.0), 0.12),
        # (c) PCIe pair, 100 ohm geometry (w=0.2, gap=0.15) but N is 10 mm longer.
        _seg("PCIE_TX0_P", (0.0, 30.0), (30.0, 30.0), 0.2),
        _seg("PCIE_TX0_N", (0.0, 30.35), (40.0, 30.35), 0.2),
        # (d) USB pair coupled for 10 mm, then splits far apart for 30 mm (equal length).
        _seg("USB_DP", (0.0, 40.0), (10.0, 40.0), 0.2),
        _seg("USB_DP", (10.0, 40.0), (40.0, 40.0), 0.2),
        _seg("USB_DM", (0.0, 40.3), (10.0, 40.3), 0.2),
        _seg("USB_DM", (10.0, 40.3), (40.0, 46.3), 0.2),
        # (good) Ethernet pair, matched, 100 ohm geometry.
        _seg("ETH_TXP", (0.0, 60.0), (25.0, 60.0), 0.2),
        _seg("ETH_TXN", (0.0, 60.35), (25.0, 60.35), 0.2),
        # Non high-speed and power nets are ignored.
        _seg("GPIO1", (0.0, 70.0), (20.0, 70.0), 0.1),
        _seg("+3V3", (0.0, 80.0), (20.0, 80.0), 1.0),
    ]
    # Rebalance USB lengths: DM's diverging leg is longer; trim DP tail to match exactly.
    dm_len = 10.0 + math.hypot(30.0, 6.0)
    traces[7] = _seg("USB_DP", (10.0, 40.0), (dm_len, 40.0), 0.2)
    return BoardGeometry(
        name="synthetic_4layer",
        stackup=_stackup_4layer(4.2),
        nets={"+3V3": NetInfo("+3V3", is_power=True)},
        traces=traces,
    )


def _scan(board: BoardGeometry, **kw: object) -> BoardImpedanceReport:
    return scan_board_impedance(board, **kw)  # type: ignore[arg-type]


def test_scan_synthetic_board_catches_all_violations() -> None:
    report = _scan(_synthetic_board())
    se = {c.net: c for c in report.single_ended_checks}
    dp = {c.pair_name: c for c in report.diff_pair_checks}

    assert "GPIO1" not in report.scanned_nets and "+3V3" not in report.scanned_nets
    assert set(dp) == {"PCIE_TX0", "USB", "ETH_TX"}

    # Good SE clock.
    assert se["SYS_CLK"].passed and abs(se["SYS_CLK"].deviation_pct) < 10.0
    assert se["SYS_CLK"].topology == "microstrip"
    assert se["SYS_CLK"].delay_ps == pytest.approx(
        propagation_delay_ps(30.0, se["SYS_CLK"].eps_eff), rel=1e-9
    )

    # (a) impedance violation from wrong width.
    spi = se["SPI_CLK"]
    assert not spi.passed and spi.z0_ohm > 55.0 and spi.deviation_pct > 10.0

    # (b) mid-net impedance step.
    sdio = se["SDIO_CLK"]
    assert not sdio.passed and sdio.max_step_ohm > 15.0
    assert sdio.worst_point_mm == pytest.approx((15.0, 20.0))
    assert "突变" in sdio.note

    # (c) PCIe skew violation.
    pcie = dp["PCIE_TX0"]
    assert pcie.target_z_diff_ohm == 100.0
    assert pcie.gap_mm == pytest.approx(0.15, abs=1e-6)
    assert abs(pcie.deviation_pct) < 10.0
    assert pcie.z_odd_ohm < pcie.z_even_ohm
    assert pcie.length_skew_mm == pytest.approx(10.0)
    assert pcie.delay_skew_ps > pcie.max_skew_ps == 15.0
    assert pcie.coupled_ratio == pytest.approx(1.0)
    assert not pcie.passed and "延时差" in pcie.note

    # (d) USB gap widening / uncoupled violation (lengths matched).
    usb = dp["USB"]
    assert usb.target_z_diff_ohm == 90.0
    assert usb.length_skew_mm == pytest.approx(0.0, abs=1e-9)
    assert usb.delay_skew_ps < 1.0
    assert usb.coupled_ratio < 0.5
    # Mean gap over coupled samples: 0.1 mm parallel run plus the flare inside the window.
    assert usb.gap_mm is not None and 0.1 <= usb.gap_mm < 0.6
    assert usb.z_diff_ohm > usb.target_z_diff_ohm * 1.1
    assert not usb.passed and "并行" in usb.note

    # Good ETH pair.
    eth = dp["ETH_TX"]
    assert eth.passed and eth.delay_skew_ps == pytest.approx(0.0, abs=1e-9)

    # Diff-pair members are judged differentially, not against 50 ohm.
    assert se["ETH_TXP"].passed

    assert report.violations_count == 4
    assert not report.passed

    # Worst-first ordering: failures before passes.
    flags = [c.passed for c in report.diff_pair_checks]
    assert flags == sorted(flags)
    flags_se = [c.passed for c in report.single_ended_checks]
    assert flags_se == sorted(flags_se)


def test_scan_explicit_nets_and_top_n() -> None:
    board = _synthetic_board()
    report = _scan(board, nets=["SPI_CLK", "GPIO1"])
    assert report.scanned_nets == ["GPIO1", "SPI_CLK"]
    assert report.diff_pair_checks == []

    tight = _scan(board, top_n=1)
    assert len(tight.single_ended_checks) == 1 and len(tight.diff_pair_checks) == 1
    assert tight.violations_count == 4
    assert "未列出" in tight.note

    relaxed = _scan(board, max_skew_ps=100.0, nets=["PCIE_TX0_P", "PCIE_TX0_N"])
    assert relaxed.diff_pair_checks[0].passed


def test_compact_dict_canonical_and_deterministic() -> None:
    board = _synthetic_board()
    d1 = _scan(board).to_compact_dict(top_n=2)
    d2 = _scan(_synthetic_board()).to_compact_dict(top_n=2)
    assert dumps_canonical(d1) == dumps_canonical(d2)
    assert list(d1) == sorted(d1)
    assert d1["board"] == "synthetic_4layer"
    assert d1["passed"] is False and d1["violations_count"] == 4
    assert len(d1["single_ended"]) == 2 and d1["single_ended_omitted"] > 0
    assert len(d1["diff_pairs"]) == 2 and d1["diff_pairs_omitted"] == 1
    first_dp = d1["diff_pairs"][0]
    assert first_dp["passed"] is False
    for key in ("z_diff_ohm", "delay_skew_ps", "coupled_ratio", "worst_point_mm"):
        assert key in first_dp
    # Quantized floats (no long float tails).
    assert round(first_dp["z_diff_ohm"], 3) == first_dp["z_diff_ohm"]


def test_scan_empty_board() -> None:
    report = _scan(BoardGeometry(name="empty", stackup=_stackup_4layer()))
    assert report.passed is False and report.violations_count == 0
    assert report.scanned_nets == []
    assert "没有找到已布线的高速网络" in report.note
    payload = report.to_compact_dict()
    assert payload["passed"] is False
    assert payload["single_ended"] == [] and payload["diff_pairs"] == []


def test_scan_explicit_unrouted_or_partial_missing_nets_fails_closed() -> None:
    board = BoardGeometry(
        name="compliant_clk_only",
        stackup=_stackup_4layer(4.2),
        traces=[_seg("SYS_CLK", (0.0, 0.0), (30.0, 0.0), 0.36)],
    )

    # Compliant routed high-speed net still passes.
    good = _scan(board)
    assert good.scanned_nets == ["SYS_CLK"]
    assert good.violations_count == 0
    assert good.passed is True

    # Explicitly requesting unrouted high-speed nets must fail closed.
    missing_all = _scan(board, nets=["USB_DP", "USB_DM"])
    assert missing_all.scanned_nets == []
    assert missing_all.violations_count == 0
    assert missing_all.passed is False
    assert "USB_DM" in missing_all.note and "USB_DP" in missing_all.note

    # Partially missing explicit nets must also fail closed even if routed nets pass.
    missing_some = _scan(board, nets=["SYS_CLK", "USB_DP"])
    assert missing_some.scanned_nets == ["SYS_CLK"]
    assert missing_some.violations_count == 0
    assert missing_some.passed is False
    assert "USB_DP" in missing_some.note


# ---------------------------------------------------------------------------
# Public fixture
# ---------------------------------------------------------------------------
def test_scan_public_mini_4layer_fixture() -> None:
    board = load_jlc_board(MINI_EPRJ3)
    report = scan_board_impedance(board)
    assert report.board_name == "mini_4layer_board"
    assert report.scanned_nets == ["USB_DP"]  # USB_DM is not routed in the fixture
    assert report.diff_pair_checks == []
    assert report.stackup_inferred_er == pytest.approx(4.5)

    (usb,) = report.single_ended_checks
    assert usb.layer == "TopLayer" and usb.topology == "microstrip"
    assert usb.er == pytest.approx(4.5)
    assert usb.dielectric_h_mm == pytest.approx(0.1016, rel=1e-4)
    assert usb.width_mm == pytest.approx(0.254)
    assert 35.0 < usb.z0_ohm < 65.0
    assert usb.max_step_ohm == pytest.approx(0.0, abs=1e-9)
    assert usb.delay_ps == pytest.approx(propagation_delay_ps(usb.length_mm, usb.eps_eff))

    inner = _resolve_layer_transmission_geometry(board, "Inner10_GND")
    assert inner.topology == "asymmetric_stripline"
    assert inner.reference_layers == ("TopLayer", "Inner2_PWR")

    assert dumps_canonical(report.to_compact_dict()) == dumps_canonical(
        scan_board_impedance(load_jlc_board(MINI_EPRJ3)).to_compact_dict()
    )


# ---------------------------------------------------------------------------
# V0.3 Wave 2 SI heuristic & Codex P1 regressions
# ---------------------------------------------------------------------------
def test_infer_target_diff_impedance_usb_dp_dm_without_usb_token() -> None:
    # Single-arg backward compatibility.
    assert infer_target_diff_impedance_ohm("USB") == 90.0
    assert infer_target_diff_impedance_ohm("DS5") == 100.0
    # USB 2.0 pairs lacking "USB" in stem infer 90 ohm from _DP/_DM or D+/D-.
    assert infer_target_diff_impedance_ohm("DS5", "DS5_DP", "DS5_DM") == 90.0
    assert infer_target_diff_impedance_ohm("PORT1", pos_net="PORT1_D+", neg_net="PORT1_D-") == 90.0
    # 100-ohm protocol families still take precedence over generic suffixes.
    assert infer_target_diff_impedance_ohm("HDMI_D0", "HDMI_D0_DP", "HDMI_D0_DM") == 100.0
    assert infer_target_diff_impedance_ohm("MIPI", "MIPI_DP", "MIPI_DN") == 100.0
    assert infer_target_diff_impedance_ohm("LED", "LED+", "LED-") == 100.0

    # End-to-end scan uses pos_net/neg_net when inferring 90 ohm for DS5_DP/DS5_DM.
    board = BoardGeometry(
        name="usb_hub",
        stackup=_stackup_4layer(4.2),
        traces=[
            _seg("DS5_DP", (0.0, 10.0), (25.0, 10.0), 0.2),
            _seg("DS5_DM", (0.0, 10.3), (25.0, 10.3), 0.2),
        ],
    )
    report = scan_board_impedance(board)
    assert len(report.diff_pair_checks) == 1
    dp = report.diff_pair_checks[0]
    assert dp.pair_name == "DS5"
    assert dp.target_z_diff_ohm == 90.0
    assert dp.passed


def test_active_low_control_nets_excluded_unless_explicit_or_paired() -> None:
    control_nets = [
        "EN_N",
        "BUCK_EN_N",
        "RST_N",
        "MCU_RST_N",
        "SYS_RESET_N",
        "PMIC_INT_N",
        "ETH_IRQ_N",
        "SPI_CS_N",
        "USB_FAULT_N",
        "BUCK_PG_N",
        "AMP_SHDN_N",
        "INA_ALERT_N",
        "EEPROM_WP_N",
        "BUF_OE_N",
    ]
    traces = [
        _seg(net, (0.0, float(idx) * 2.0), (20.0, float(idx) * 2.0), 0.12)
        for idx, net in enumerate(control_nets)
    ]
    # Add a true SE high-speed clock and a legitimately paired _P/_N control-like stem.
    traces.extend(
        [
            _seg("SYS_CLK", (0.0, 40.0), (25.0, 40.0), 0.36),
            _seg("FOO_EN_P", (0.0, 50.0), (25.0, 50.0), 0.2),
            _seg("FOO_EN_N", (0.0, 50.35), (25.0, 50.35), 0.2),
        ]
    )
    board = BoardGeometry(name="ctrl_filter", stackup=_stackup_4layer(4.2), traces=traces)

    default_report = scan_board_impedance(board)
    for net in control_nets:
        assert net not in default_report.scanned_nets
    assert set(default_report.scanned_nets) == {"SYS_CLK", "FOO_EN_P", "FOO_EN_N"}
    assert [dp.pair_name for dp in default_report.diff_pair_checks] == ["FOO_EN"]
    assert default_report.passed

    # Explicit nets=... still scans active-low control nets when requested.
    explicit_report = scan_board_impedance(board, nets=["MCU_RST_N", "SPI_CS_N"])
    assert explicit_report.scanned_nets == ["MCU_RST_N", "SPI_CS_N"]


def test_incomplete_diff_pair_unrouted_mate_not_failing_se() -> None:
    from eprjphys.core.ir import Pad

    board = BoardGeometry(
        name="incomplete_pair",
        stackup=_stackup_4layer(4.2),
        nets={
            "DS5_DP": NetInfo("DS5_DP"),
            "DS5_DM": NetInfo("DS5_DM"),  # present on board, but unrouted
            "PCIE_TX1_P": NetInfo("PCIE_TX1_P"),
            "STEP_DP": NetInfo("STEP_DP"),
            "STEP_DM": NetInfo("STEP_DM"),
        },
        pads=[
            Pad("U1", "1", "PCIE_TX1_N", "TopLayer", 10.0, 20.0, 0.5, 0.5),  # unrouted mate
        ],
        traces=[
            # Narrow ~75 ohm trace: would fail 50 ohm SE if not recognized as incomplete diff pair.
            _seg("DS5_DP", (0.0, 5.0), (20.0, 5.0), 0.12),
            _seg("PCIE_TX1_P", (0.0, 15.0), (20.0, 15.0), 0.12),
            # Incomplete pair WITH a mid-net impedance step still flags the step.
            _seg("STEP_DP", (0.0, 25.0), (10.0, 25.0), 0.36),
            _seg("STEP_DP", (10.0, 25.0), (20.0, 25.0), 0.12),
        ],
    )
    report = scan_board_impedance(board)
    by_net = {c.net: c for c in report.single_ended_checks}
    assert report.diff_pair_checks == []

    for net in ("DS5_DP", "PCIE_TX1_P"):
        chk = by_net[net]
        assert chk.passed is True
        assert chk.suggested_width_mm is None
        assert "差分对不完整" in chk.note

    step_chk = by_net["STEP_DP"]
    assert step_chk.passed is False
    assert step_chk.suggested_width_mm is None
    assert "差分对不完整" in step_chk.note
    assert "突变" in step_chk.note
    assert report.violations_count == 1
    assert report.passed is False
    assert [u["kind"] for u in report.unresolved_sections] == [
        "incomplete_diff_pair",
        "incomplete_diff_pair",
        "incomplete_diff_pair",
    ]
    assert [(u["pair_name"], u["routed_net"], u["missing_net"]) for u in report.unresolved_sections] == [
        ("DS5", "DS5_DP", "DS5_DM"),
        ("PCIE_TX1", "PCIE_TX1_P", "PCIE_TX1_N"),
        ("STEP", "STEP_DP", "STEP_DM"),
    ]
    assert "DS5_DM" in report.note and "PCIE_TX1_N" in report.note and "STEP_DM" in report.note
    assert "补齐" in report.note


def test_usb_diff_pair_naming_variants_target_90_ohm() -> None:
    variant_pairs = [
        ("D+", "D-"),
        ("D+1", "D-1"),
        ("D_P", "D_N"),
        ("DP", "DN"),
        ("D_PLUS", "D_MINUS"),
        ("D_POS", "D_NEG"),
        ("UD+", "UD-"),
        ("UDP", "UDM"),
        ("HSDP", "HSDM"),
    ]
    for pos, neg in variant_pairs:
        detected = detect_differential_pairs([pos, neg])
        assert len(detected) == 1, f"Failed to pair ({pos}, {neg}): {detected}"
        pair_name, p_net, n_net = detected[0]
        target = infer_target_diff_impedance_ohm(pair_name, p_net, n_net)
        assert target == 90.0, f"Expected 90 ohm for ({pos}, {neg}), got {target}"


def test_non_regex_typec_pinout_detects_usb_diff_pair_and_90_ohm() -> None:
    from eprjphys.core.ir import Component, Pad

    board = BoardGeometry(
        name="typec_non_regex",
        stackup=_stackup_4layer(4.2),
        nets={"PA11": NetInfo("PA11"), "PA12": NetInfo("PA12")},
        components=[
            Component(
                refdes="J1",
                component_id="j1",
                layer="TopLayer",
                x_mm=0.0,
                y_mm=0.0,
                value="TYPE-C-16P",
                footprint="USB-C-SMD_TYPE-C-16P",
            )
        ],
        pads=[
            Pad("J1", "A6", "PA12", "TopLayer", 0.0, 0.0, 0.4, 0.4),
            Pad("J1", "A7", "PA11", "TopLayer", 0.0, 0.4, 0.4, 0.4),
        ],
        traces=[
            _seg("PA12", (0.0, 0.0), (15.0, 0.0), 0.25),
            _seg("PA11", (0.0, 0.45), (15.0, 0.45), 0.25),
        ],
    )
    report = scan_board_impedance(board)
    assert len(report.diff_pair_checks) == 1
    dp = report.diff_pair_checks[0]
    assert {dp.pos_net, dp.neg_net} == {"PA11", "PA12"}
    assert dp.target_z_diff_ohm == 90.0


def test_non_regex_shared_usb_ic_and_coupled_traces_detect_90_ohm() -> None:
    from eprjphys.core.ir import Component, Pad

    board = BoardGeometry(
        name="ch340_coupled_non_regex",
        stackup=_stackup_4layer(4.2),
        nets={"NET_10": NetInfo("NET_10"), "NET_11": NetInfo("NET_11")},
        components=[
            Component(
                refdes="U3",
                component_id="u3",
                layer="TopLayer",
                x_mm=0.0,
                y_mm=0.0,
                value="CH340N",
                footprint="SOP-8",
            )
        ],
        pads=[
            Pad("U3", "1", "NET_10", "TopLayer", 0.0, 0.0, 0.4, 0.4),
            Pad("U3", "2", "NET_11", "TopLayer", 0.0, 0.4, 0.4, 0.4),
        ],
        traces=[
            _seg("NET_10", (0.0, 0.0), (18.0, 0.0), 0.24),
            _seg("NET_11", (0.0, 0.42), (18.0, 0.42), 0.24),
        ],
    )
    report = scan_board_impedance(board)
    assert len(report.diff_pair_checks) == 1
    dp = report.diff_pair_checks[0]
    assert {dp.pos_net, dp.neg_net} == {"NET_10", "NET_11"}
    assert dp.target_z_diff_ohm == 90.0




def test_crossing_and_endpoints_do_not_inflate_parallel_coverage():
    from eprjphys.core.ir import Pad

    board = _synthetic_board()
    board.traces = [
        _seg("USB_DP", (0, 0), (10, 0), 0.2),
        _seg("USB_DM", (5, -5), (5, 5), 0.2),
    ]
    board.pads = [Pad("J1", str(i), "USB_DP", "TopLayer", i, 0, 0.4, 0.4) for i in range(3)]
    check = _scan(board).diff_pair_checks[0]
    assert check.coupled_ratio == 0
    assert check.section_stats["endpoint_review_required"]
    assert check.section_stats["skew_scope"] == "total_net_copper"
    assert check.section_stats["uncoupled_mm"] == 10
    assert check.length_skew_mm == 0
    board.traces.append(_seg("USB_DM", (10, 0.35), (5, 0.35), 0.2))
    check = _scan(board).diff_pair_checks[0]
    assert check.coupled_ratio == pytest.approx(0.5)
    assert check.gap_mm == pytest.approx(0.15)


def test_asymmetric_stripline_in2_reference_layer_order_and_field2d_consistency() -> None:
    """In2 (h_above=1.06mm > h_below=0.20mm) must pair reference_layers with (h1, h2)."""
    copper_only_stackup = [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("In1", 2, "copper", 35e-6),
        StackupLayer("In2", 3, "copper", 35e-6),
        StackupLayer("BottomLayer", 4, "copper", 35e-6),
    ]
    explicit_stackup = [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("PP1", 2, "dielectric", 0.20e-3, "PP", permittivity=4.2),
        StackupLayer("In1", 3, "copper", 35e-6),
        StackupLayer("Core", 4, "dielectric", 1.06e-3, "FR4", permittivity=4.2),
        StackupLayer("In2", 5, "copper", 35e-6),
        StackupLayer("PP2", 6, "dielectric", 0.20e-3, "PP", permittivity=4.2),
        StackupLayer("BottomLayer", 7, "copper", 35e-6),
    ]

    for stackup in (explicit_stackup, copper_only_stackup):
        board = BoardGeometry(name="b4_in2", stackup=stackup)
        g_in1 = _resolve_layer_transmission_geometry(board, "In1", default_er=4.2)
        g_in2 = _resolve_layer_transmission_geometry(board, "In2", default_er=4.2)

        assert g_in1.topology == "asymmetric_stripline"
        assert g_in1.h1_mm == pytest.approx(0.20, abs=1e-6)
        assert g_in1.h2_mm == pytest.approx(1.06, abs=1e-6)
        assert g_in1.reference_layers == ("TopLayer", "In2")

        assert g_in2.topology == "asymmetric_stripline"
        assert g_in2.h1_mm == pytest.approx(0.20, abs=1e-6)
        assert g_in2.h2_mm == pytest.approx(1.06, abs=1e-6)
        assert g_in2.reference_layers == ("BottomLayer", "In1")

    # Equal spacing preserves stackup order without swapping.
    sym_board = BoardGeometry(
        name="b3_sym",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", 35e-6),
            StackupLayer("D1", 2, "dielectric", 0.20e-3, "FR4", permittivity=4.2),
            StackupLayer("Mid", 3, "copper", 35e-6),
            StackupLayer("D2", 4, "dielectric", 0.20e-3, "FR4", permittivity=4.2),
            StackupLayer("BottomLayer", 5, "copper", 35e-6),
        ],
    )
    g_sym = _resolve_layer_transmission_geometry(sym_board, "Mid", default_er=4.2)
    assert g_sym.topology == "stripline"
    assert g_sym.reference_layers == ("TopLayer", "BottomLayer")

    def _plane(layer: str) -> CopperPolygon:
        return CopperPolygon(
            net="GND",
            layer=layer,
            exterior_mm=((-5.0, -5.0), (35.0, -5.0), (35.0, 15.0), (-5.0, 15.0)),
        )

    def _run_case(stackup: list[StackupLayer], sig_layer: str, ref_layer: str):
        board = BoardGeometry(
            name="in2_ref_order",
            stackup=stackup,
            nets={"SYS_CLK": NetInfo("SYS_CLK"), "GND": NetInfo("GND", is_ground=True)},
            traces=[_seg("SYS_CLK", (0.0, 5.0), (30.0, 5.0), 0.25, layer=sig_layer)],
            polygons=[_plane(ref_layer)],
        )
        report = scan_board_impedance(
            board,
            default_er=4.2,
            solver="field_2d",
            auto_detect_stackup=False,
        )
        assert len(report.single_ended_checks) == 1
        return report.single_ended_checks[0]

    # Near-side-only ground pour on In2 (BottomLayer at 0.20 mm): ~51 ohm, PASS.
    in2_near_explicit = _run_case(explicit_stackup, "In2", "BottomLayer")
    in2_near_copper = _run_case(copper_only_stackup, "In2", "BottomLayer")
    assert 45.0 <= in2_near_explicit.z0_ohm <= 55.0
    assert in2_near_copper.z0_ohm == pytest.approx(in2_near_explicit.z0_ohm, rel=1e-3)
    assert in2_near_explicit.passed is True
    assert in2_near_copper.passed is True

    # Far-side-only ground pour on In2 (In1 at 1.06 mm): ~125 ohm, FAIL.
    in2_far_explicit = _run_case(explicit_stackup, "In2", "In1")
    in2_far_copper = _run_case(copper_only_stackup, "In2", "In1")
    assert in2_far_explicit.z0_ohm > 100.0
    assert in2_far_copper.z0_ohm == pytest.approx(in2_far_explicit.z0_ohm, rel=1e-3)
    assert in2_far_explicit.passed is False
    assert in2_far_copper.passed is False

    # Mirror invariance: In1 with TopLayer (near) / In2 (far) matches In2 mirrored.
    in1_near_explicit = _run_case(explicit_stackup, "In1", "TopLayer")
    in1_near_copper = _run_case(copper_only_stackup, "In1", "TopLayer")
    in1_far_explicit = _run_case(explicit_stackup, "In1", "In2")
    in1_far_copper = _run_case(copper_only_stackup, "In1", "In2")

    assert in2_near_explicit.z0_ohm == pytest.approx(in1_near_explicit.z0_ohm, rel=1e-3)
    assert in2_near_copper.z0_ohm == pytest.approx(in1_near_copper.z0_ohm, rel=1e-3)
    assert in2_far_explicit.z0_ohm == pytest.approx(in1_far_explicit.z0_ohm, rel=1e-3)
    assert in2_far_copper.z0_ohm == pytest.approx(in1_far_copper.z0_ohm, rel=1e-3)


def _ref_plane(layer: str, net: str = "GND") -> CopperPolygon:
    return CopperPolygon(
        net=net,
        layer=layer,
        exterior_mm=((-5.0, -5.0), (35.0, -5.0), (35.0, 15.0), (-5.0, 15.0)),
    )


def test_auto_solver_fails_closed_without_reference_copper_and_preserves_formula_mode() -> None:
    board = BoardGeometry(
        name="no_ref_ground",
        stackup=_stackup_4layer(4.2),
        nets={"CLK_100M": NetInfo("CLK_100M")},
        traces=[_seg("CLK_100M", (0.0, 5.0), (25.0, 5.0), 0.36)],
    )

    rep_auto = scan_board_impedance(board, solver="auto", auto_detect_stackup=False)
    rep_f2d = scan_board_impedance(board, solver="field_2d", auto_detect_stackup=False)

    assert rep_auto.passed is False
    assert rep_f2d.passed is False
    assert rep_auto.single_ended_checks == []
    assert len(rep_auto.unresolved_sections) == 1
    assert rep_auto.unresolved_sections[0]["net"] == "CLK_100M"
    assert rep_auto.unresolved_sections[0]["available"] is False
    assert "reference ground" in rep_auto.unresolved_sections[0]["reason"].lower()
    assert "No reference ground" in rep_auto.note
    assert rep_auto.unresolved_sections == rep_f2d.unresolved_sections

    # Explicit formula / closed_form modes remain pure stackup theoretical calculators.
    for mode in ("formula", "closed_form"):
        rep_formula = scan_board_impedance(board, solver=mode, auto_detect_stackup=False)
        assert rep_formula.passed is True
        assert rep_formula.unresolved_sections == []
        assert len(rep_formula.single_ended_checks) == 1


def test_auto_solver_keeps_intact_microstrip_on_formula_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import eprjphys.solvers.impedance as imp_mod

    calls = 0
    orig_scan_field = imp_mod._scan_field_section

    def _spy(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_scan_field(*args, **kwargs)

    monkeypatch.setattr(imp_mod, "_scan_field_section", _spy)

    board = BoardGeometry(
        name="intact_microstrip",
        stackup=_stackup_4layer(4.2),
        nets={"CLK_100M": NetInfo("CLK_100M"), "GND": NetInfo("GND", is_ground=True)},
        traces=[_seg("CLK_100M", (0.0, 5.0), (25.0, 5.0), 0.36)],
        polygons=[_ref_plane("Inner1_GND")],
    )
    report = scan_board_impedance(board, solver="auto", auto_detect_stackup=False)
    assert report.passed is True
    assert report.unresolved_sections == []
    assert len(report.single_ended_checks) == 1
    assert calls == 0


def test_auto_solver_routes_coplanar_only_microstrip_to_field_2d() -> None:
    # No lower reference plane, only same-layer coplanar ground pours on both sides.
    coplanar_bottom = CopperPolygon(
        net="GND",
        layer="TopLayer",
        exterior_mm=((-5.0, -5.0), (35.0, -5.0), (35.0, 4.6), (-5.0, 4.6)),
    )
    coplanar_top = CopperPolygon(
        net="GND",
        layer="TopLayer",
        exterior_mm=((-5.0, 5.4), (35.0, 5.4), (35.0, 15.0), (-5.0, 15.0)),
    )
    board = BoardGeometry(
        name="coplanar_only",
        stackup=_stackup_4layer(4.2),
        nets={"CLK_100M": NetInfo("CLK_100M"), "GND": NetInfo("GND", is_ground=True)},
        traces=[_seg("CLK_100M", (0.0, 5.0), (25.0, 5.0), 0.36)],
        polygons=[coplanar_bottom, coplanar_top],
    )
    rep_auto = scan_board_impedance(board, solver="auto", auto_detect_stackup=False)
    rep_f2d = scan_board_impedance(board, solver="field_2d", auto_detect_stackup=False)
    assert rep_auto.unresolved_sections == []
    assert len(rep_auto.single_ended_checks) == 1
    assert rep_auto.single_ended_checks[0].z0_ohm == pytest.approx(
        rep_f2d.single_ended_checks[0].z0_ohm, rel=1e-4
    )


def test_auto_solver_stripline_missing_single_reference_routes_to_field_2d(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import eprjphys.solvers.impedance as imp_mod

    sym_stackup = [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("D1", 2, "dielectric", 0.20e-3, "FR4", permittivity=4.2),
        StackupLayer("Mid", 3, "copper", 35e-6),
        StackupLayer("D2", 4, "dielectric", 0.20e-3, "FR4", permittivity=4.2),
        StackupLayer("BottomLayer", 5, "copper", 35e-6),
    ]

    calls = 0
    orig_scan_field = imp_mod._scan_field_section

    def _spy(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_scan_field(*args, **kwargs)

    monkeypatch.setattr(imp_mod, "_scan_field_section", _spy)

    def _make_board(planes: list[CopperPolygon]) -> BoardGeometry:
        return BoardGeometry(
            name="sym_stripline",
            stackup=sym_stackup,
            nets={"CLK_100M": NetInfo("CLK_100M"), "GND": NetInfo("GND", is_ground=True)},
            traces=[_seg("CLK_100M", (0.0, 5.0), (25.0, 5.0), 0.15, layer="Mid")],
            polygons=planes,
        )

    # Intact dual-reference symmetric stripline stays on closed-form path.
    rep_both = scan_board_impedance(
        _make_board([_ref_plane("TopLayer"), _ref_plane("BottomLayer")]),
        solver="auto",
        auto_detect_stackup=False,
    )
    assert rep_both.passed is True
    assert calls == 0
    z_both = rep_both.single_ended_checks[0].z0_ohm

    # Missing upper reference plane (BottomLayer absent) routes to 2D field solver.
    rep_missing_upper = scan_board_impedance(
        _make_board([_ref_plane("TopLayer")]),
        solver="auto",
        auto_detect_stackup=False,
    )
    assert calls > 0
    assert rep_missing_upper.unresolved_sections == []
    assert rep_missing_upper.single_ended_checks[0].z0_ohm > z_both + 10.0

    # Missing lower reference plane (TopLayer absent) also routes to 2D field solver.
    calls = 0
    rep_missing_lower = scan_board_impedance(
        _make_board([_ref_plane("BottomLayer")]),
        solver="auto",
        auto_detect_stackup=False,
    )
    assert calls > 0
    assert rep_missing_lower.unresolved_sections == []
    assert rep_missing_lower.single_ended_checks[0].z0_ohm > z_both + 10.0
    rep_missing_lower_f2d = scan_board_impedance(
        _make_board([_ref_plane("BottomLayer")]),
        solver="field_2d",
        auto_detect_stackup=False,
    )
    assert rep_missing_lower.single_ended_checks[0].z0_ohm == pytest.approx(
        rep_missing_lower_f2d.single_ended_checks[0].z0_ohm, rel=1e-4
    )


@pytest.mark.parametrize("width_mm", [0.10, 0.36])
def test_incomplete_diff_pair_fails_closed_regardless_of_single_line_z0(width_mm: float) -> None:
    board = BoardGeometry(
        name="usb_half_routed",
        stackup=_stackup_4layer(4.2),
        nets={
            "USB_DP": NetInfo("USB_DP"),
            "USB_DN": NetInfo("USB_DN"),
            "GND": NetInfo("GND", is_ground=True),
        },
        traces=[_seg("USB_DP", (0.0, 5.0), (25.0, 5.0), width_mm)],
        polygons=[_ref_plane("Inner1_GND")],
    )
    for solver in ("formula", "auto"):
        report = scan_board_impedance(board, solver=solver, auto_detect_stackup=False)
        assert report.passed is False
        assert report.violations_count == 0
        assert report.diff_pair_checks == []
        assert len(report.single_ended_checks) == 1
        se = report.single_ended_checks[0]
        assert se.net == "USB_DP"
        assert se.passed is True
        assert se.suggested_width_mm is None
        assert len(report.unresolved_sections) == 1
        unresolved = report.unresolved_sections[0]
        assert unresolved["kind"] == "incomplete_diff_pair"
        assert unresolved["pair_name"] == "USB"
        assert unresolved["routed_net"] == "USB_DP"
        assert unresolved["missing_net"] == "USB_DN"
        assert "USB_DN" in unresolved["fix_suggestion"]
        assert "USB_DP" in report.note and "USB_DN" in report.note
        compact = report.to_compact_dict()
        assert compact["passed"] is False
        assert compact["unresolved_sections"] == report.unresolved_sections
        assert dumps_canonical(compact) == dumps_canonical(
            scan_board_impedance(board, solver=solver, auto_detect_stackup=False).to_compact_dict()
        )