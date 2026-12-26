"""Unit tests for offline net classification, interface profiles, diff-pair & GND return sync."""

from __future__ import annotations

import pytest

from eprjphys.core.interface_profiles import match_interface_profile
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.net_classification import (
    classify_high_speed_net_name,
    is_non_high_speed_net,
    split_compound_net_segments,
)
from eprjphys.solvers.gnd_return import (
    _auto_detect_decaps,
    _is_mechanical_component,
    auto_identify_gnd_noise_setup,
)
from eprjphys.solvers.impedance import (
    detect_differential_pairs,
    infer_target_diff_impedance_ohm,
)


# ---------------------------------------------------------------------------
# 1. net_classification: false-positive cleanup & pin-mux compound net names
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "net",
    [
        "MIC1P",
        "MIC1N",
        "MIC2+",
        "MIC2-",
        "SPK_P",
        "SPK_N",
        "SPK1+",
        "SPK1-",
        "LINEIN",
        "LINEIN_L",
        "HP_L",
        "HP_R",
        "LOUTP",
        "LOUTN",
        "LPAP",
        "LPAN",
        "OPIN_UP",
        "OPIP_UP",
        "XTAL_P",
        "XTAL_N",
        "XTALP",
        "XTALN",
        "OSC_IN",
        "OSC_OUT",
    ],
)
def test_analog_audio_and_crystal_excluded_from_high_speed(net: str) -> None:
    assert is_non_high_speed_net(net, has_complementary_mate=True) is True
    assert classify_high_speed_net_name(net, board_net_names={net}, marked=True) is False


def test_analog_mic_and_crystal_excluded_even_with_complementary_mate() -> None:
    board_nets = {
        "MIC1P",
        "MIC1N",
        "SPK_P",
        "SPK_N",
        "XTAL_P",
        "XTAL_N",
        "OSC_IN",
        "OSC_OUT",
        "USB_D+",
        "USB_D-",
    }
    for fp in ("MIC1P", "MIC1N", "SPK_P", "SPK_N", "XTAL_P", "XTAL_N", "OSC_IN", "OSC_OUT"):
        assert classify_high_speed_net_name(fp, board_net_names=board_nets) is False
    assert classify_high_speed_net_name("USB_D+", board_net_names=board_nets) is True
    assert classify_high_speed_net_name("USB_D-", board_net_names=board_nets) is True


@pytest.mark.parametrize(
    "net",
    ["SWCLK", "SW_CLK", "SWDIO", "PA14/SWCLK", "PA13/SWDIO", "JTAG_TCK", "JTAG_TMS"],
)
def test_debug_ports_excluded_unless_explicitly_marked(net: str) -> None:
    assert is_non_high_speed_net(net) is True
    assert classify_high_speed_net_name(net, marked=False) is False
    assert classify_high_speed_net_name(net, marked=True) is True


def test_compound_pin_mux_segments_and_classification() -> None:
    assert split_compound_net_segments("PB11/UD+") == ("PB11", "UD+")
    assert split_compound_net_segments("PA14/SWCLK") == ("PA14", "SWCLK")
    assert split_compound_net_segments("/sheet/CLK_OE") == ("CLK_OE",)

    board_nets = {"PB11/UD+", "PB10/UD-", "PA14/SWCLK", "EMMC_D2/FSPI_D2", "PB3/SPI2_SCK"}
    assert classify_high_speed_net_name("PB11/UD+", board_net_names=board_nets) is True
    assert classify_high_speed_net_name("PB10/UD-", board_net_names=board_nets) is True
    assert classify_high_speed_net_name("EMMC_D2/FSPI_D2", board_net_names=board_nets) is True
    assert classify_high_speed_net_name("PB3/SPI2_SCK", board_net_names=board_nets) is True
    assert classify_high_speed_net_name("PA14/SWCLK", board_net_names=board_nets) is False


# ---------------------------------------------------------------------------
# 2. interface_profiles: RGMII, RMII, MDIO, SDIO/eMMC, USB2HS, I2S, etc.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("net", "expected_profile"),
    [
        # RGMII / GMAC
        ("GMAC0_RXD0", "rgmii"),
        ("GMAC0_TXD3", "rgmii"),
        ("GMAC0_RXCLK", "rgmii"),
        ("GMAC0_TXCLK", "rgmii"),
        ("GMAC0_RXCTL", "rgmii"),
        ("GMAC0_TXCTL", "rgmii"),
        ("GMAC0_MCLKINOUT", "rgmii"),
        ("GMAC1_RXDV_CRS", "rgmii"),
        ("GMAC1_TXEN", "rgmii"),
        ("MAC1_TXCLK", "rgmii"),
        # MDIO (must NOT fall into rgmii or GENERIC 1 Gbps)
        ("GMAC0_MDIO", "mdio"),
        ("GMAC0_MDC", "mdio"),
        ("GMAC1_MDIO", "mdio"),
        ("ETH_MDC", "mdio"),
        # RMII
        ("RMII_TXD0", "rmii"),
        ("RMII_REFCLK", "rmii"),
        # 1000BASE-T MDI variants
        ("MDIN0_PHY0", "1000baset"),
        ("MDIP3_PHY1", "1000baset"),
        ("P0MDIAN", "1000baset"),
        ("P7MDIDP", "1000baset"),
        # SDIO / eMMC
        ("EMMC_CLKOUT", "sdio"),
        ("EMMC-CLK", "sdio"),
        ("EMMC_D2/FSPI_D2", "sdio"),
        ("SD_CLK", "sdio"),
        ("SD_CMD", "sdio"),
        ("SD_D0", "sdio"),
        ("SDC0-CLK", "sdio"),
        # USB 2.0 HS including pin-muxed compound names
        ("PB11/UD+", "usb2hs"),
        ("PB10/UD-", "usb2hs"),
        ("UD+_UP", "usb2hs"),
        ("UD-_DOWN", "usb2hs"),
        ("USB_DP", "usb2hs"),
        ("USB_D+", "usb2hs"),
        ("HOST0_DM", "usb2hs"),
        ("TYPEC0_OTG_DP", "usb2hs"),
        # I2S / SAI / PCM audio bus
        ("I2S0_MCLK", "i2s"),
        ("I2S0_SCLK", "i2s"),
        ("SAI1_MCLK_M0", "i2s"),
        ("BT-PCM-CLK", "i2s"),
        # DisplayPort / SerDes / FPGA LVDS / SPI
        ("DP1_TX2P", "edp"),
        ("DP_AUX_N", "edp"),
        ("MGT_TX0_115_P", "serdes"),
        ("GTX_RX1_N", "serdes"),
        ("L10_B12_P", "lvds"),
        ("IO14_B34_N", "lvds"),
        ("PB3/SPI2_SCK", "spi"),
    ],
)
def test_interface_profile_matching(net: str, expected_profile: str) -> None:
    prof = match_interface_profile(net=net)
    assert prof is not None, f"Expected {expected_profile!r} for {net!r}, got None"
    assert prof.name == expected_profile


def test_mdio_and_i2s_rates_are_low_speed() -> None:
    mdio = match_interface_profile(net="GMAC0_MDIO")
    i2s = match_interface_profile(net="I2S0_SCLK")
    rmii = match_interface_profile(net="RMII_TXD0")
    assert mdio is not None and mdio.rate_gbps < 0.01
    assert i2s is not None and i2s.rate_gbps < 0.05
    assert rmii is not None and rmii.rate_gbps == pytest.approx(0.05)


# ---------------------------------------------------------------------------
# 3. impedance: diff-pair exclusion & compound pin-mux pairing
# ---------------------------------------------------------------------------
def test_detect_differential_pairs_excludes_mic_crystal_and_pairs_compound_usb() -> None:
    nets = [
        "MIC1P",
        "MIC1N",
        "SPK_P",
        "SPK_N",
        "XTAL_P",
        "XTAL_N",
        "OSC_IN",
        "OSC_OUT",
        "PB11/UD+",
        "PB10/UD-",
        "PA1/ETH_TXP",
        "PA2/ETH_TXN",
    ]
    pairs = detect_differential_pairs(nets)
    by_name = {name: (p, n) for name, p, n in pairs}
    assert by_name == {
        "ETH_TX": ("PA1/ETH_TXP", "PA2/ETH_TXN"),
        "UD": ("PB11/UD+", "PB10/UD-"),
    }
    assert infer_target_diff_impedance_ohm("UD", "PB11/UD+", "PB10/UD-") == 90.0
    assert infer_target_diff_impedance_ohm("ETH_TX", "PA1/ETH_TXP", "PA2/ETH_TXN") == 100.0


# ---------------------------------------------------------------------------
# 4. gnd_return: non-standard capacitors, mechanical parts & sensitive nets
# ---------------------------------------------------------------------------
def test_gnd_return_handles_unnumbered_caps_cx_and_excludes_mechanical_parts() -> None:
    assert _is_mechanical_component("H1") is True
    assert _is_mechanical_component("铜柱M3*5+6") is True
    assert _is_mechanical_component("FID1") is True
    assert _is_mechanical_component("PAD1") is True
    assert (
        _is_mechanical_component(
            "M3",
            Component("M3", "STANDOFF_M3", "Top", 1.0, 1.0, value="铜柱M3*5+6"),
        )
        is True
    )
    assert _is_mechanical_component("U1", Component("U1", "QFN-32", "Top", 5.0, 5.0)) is False

    board = BoardGeometry(
        name="offline_sync_board",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("FR4", 1, "dielectric", 0.2e-3, permittivity=4.2),
            StackupLayer("Bottom", 2, "copper", 35e-6),
        ],
        components=[
            Component("C?", "C0402", "Top", 5.0, 5.0, value="100nF"),
            Component("CX1", "C0603", "Top", 8.0, 5.0, value="1uF"),
            Component("铜柱M3*5+6", "MOUNT_M3", "Top", 1.0, 1.0, value="铜柱"),
            Component("U1", "QFN-32", "Top", 12.0, 10.0, value="STM32F4"),
            Component("U2", "SOP-8", "Top", 18.0, 10.0, value="MIC_AMP"),
        ],
        pads=[
            Pad("C?", "1", "+3V3", "Top", 4.5, 5.0, 0.5, 0.5),
            Pad("C?", "2", "GND", "Top", 5.5, 5.0, 0.5, 0.5),
            Pad("CX1", "1", "+3V3", "Top", 7.5, 5.0, 0.5, 0.5),
            Pad("CX1", "2", "GND", "Top", 8.5, 5.0, 0.5, 0.5),
            Pad("铜柱M3*5+6", "1", "GND", "Top", 1.0, 1.0, 2.0, 2.0),
            Pad("U1", "1", "GND", "Top", 12.0, 10.0, 0.5, 0.5),
            Pad("U1", "2", "+3V3", "Top", 12.5, 10.0, 0.5, 0.5),
            Pad("U1", "3", "PA14/SWCLK", "Top", 13.0, 10.0, 0.5, 0.5),
            Pad("U2", "1", "GND", "Top", 18.0, 10.0, 0.5, 0.5),
            Pad("U2", "2", "MIC1P", "Top", 18.5, 10.0, 0.5, 0.5),
            Pad("U2", "3", "MIC1N", "Top", 19.0, 10.0, 0.5, 0.5),
        ],
        polygons=[
            CopperPolygon("GND", "Bottom", ((0.0, 0.0), (25.0, 0.0), (25.0, 20.0), (0.0, 20.0)))
        ],
        traces=[
            TraceSegment("PA14/SWCLK", "Top", (13.0, 10.0), (15.0, 10.0), 0.2),
            TraceSegment("MIC1P", "Top", (18.5, 10.0), (20.5, 10.0), 0.2),
            TraceSegment("MIC1N", "Top", (18.5, 10.5), (20.5, 10.5), 0.2),
        ],
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "+3V3": NetInfo("+3V3", is_power=True),
            "PA14/SWCLK": NetInfo("PA14/SWCLK"),
            "MIC1P": NetInfo("MIC1P"),
            "MIC1N": NetInfo("MIC1N"),
        },
    )

    decaps = _auto_detect_decaps(board, "GND", ("Top", "Bottom"))
    assert {d.refdes for d in decaps} == {"C?", "CX1"}

    ident = auto_identify_gnd_noise_setup(board)
    agg_refs = {a.refdes for a in ident.aggressors}
    vic_refs = {v.refdes for v in ident.victims}
    assert "铜柱M3*5+6" not in agg_refs
    assert "铜柱M3*5+6" not in vic_refs
    # Neither PA14/SWCLK nor MIC1P/MIC1N should be flagged as high_speed_io aggressors.
    hs_aggs = [a for a in ident.aggressors if a.kind == "high_speed_io"]
    assert hs_aggs == []
    # U2 (MIC_AMP) should be identified as an analog victim.
    assert any(v.refdes == "U2" and v.kind == "analog_ref" for v in ident.victims)
    assert any(a.enabled for a in ident.aggressors)
    assert not any(a.enabled and a.refdes == "U2" for a in ident.aggressors)
