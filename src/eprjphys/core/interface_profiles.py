"""Nominal lane rates with editable *screening* budgets. See docs/si-models.md."""

import re
from dataclasses import dataclass

from .ir import NetClassSpec


@dataclass(frozen=True, slots=True)
class InterfaceProfile:
    name: str
    standard: str
    rate_gbps: float
    rise_ps: float
    target_z0_ohm: float = 50
    target_zdiff_ohm: float | None = None
    tolerance_pct: float = 10
    tx_ohm: float = 50
    rx_ohm: float = 50
    rx_pf: float = 0.45
    max_loss_db: float = 6
    min_return_db: float = 10
    max_skew_ps: float = 15
    min_eye_mv: float = 200
    min_eye_ui: float = 0.5
    swing_mv: float = 800
    budget_source: str = "estimate"
    # Engineering search limits, not protocol compliance masks or PHY presets.
    equalization: str = "off"
    ctle_max_db: float = 12.0
    dfe_taps: int = 5
    dfe_limit: float = 0.35
    rj_ps: float = 0.0  # receiver sampling jitter, RMS
    dj_ps: float = 0.0  # bounded sampling jitter, peak-to-peak
    eye_ber: float = 1e-6
    max_scd21_db: float = -20.0
    max_sdc21_db: float = -20.0

    @property
    def nyquist_hz(self):
        return self.rate_gbps * 5e8


# Order matters. Match specific generations before a generic family.
_DATA = [
    ("pcie4", "PCI-SIG PCI Express 4.0", 16, 19, 85, "PCIE(?:GEN)?4"),
    ("pcie3", "PCI-SIG PCI Express 3.0", 8, 35, 85, "PCIE(?:GEN)?3"),
    ("pcie2", "PCI-SIG PCI Express 2.0", 5, 55, 85, "PCIE(?:GEN)?2"),
    ("pcie1", "PCI-SIG PCI Express 1.0", 2.5, 95, 85, "PCIE"),
    ("usb32gen2", "USB-IF 3.2 Gen 2", 10, 32, 90, "USB(?:32?|31)GEN2|USB10G"),
    ("usb32gen1", "USB-IF 3.2 Gen 1", 5, 62, 90, "USB3|USBSS|SSTX|SSRX"),
    ("usb2hs", "USB-IF 2.0 HS", 0.48, 500, 90, "USB|^D[MP+-]$"),
    ("10gbasekr", "IEEE 802.3 cl.72", 10.3125, 32, 100, "10GBASEKR|10GKR"),
    ("sgmii", "Cisco SGMII 1.8", 1.25, 150, 100, "SGMII"),
    ("rgmii", "RGMII 2.0", 0.25, 500, None, "RGMII"),
    (
        "1000baset",
        "IEEE 802.3 cl.40, 125 MBd (PAM5 proxy)",
        0.125,
        1200,
        100,
        "1000BASET|MDI[0-3]|ETH",
    ),
    ("hdmi20", "HDMI 2.0 TMDS", 6, 50, 100, "HDMI2"),
    ("hdmi14", "HDMI 1.4 TMDS", 3.4, 80, 100, "HDMI|TMDS"),
    ("mipidphy", "MIPI D-PHY 1.2", 2.5, 95, 100, "MIPI|DPHY|CSI2|DSI"),
    ("lvds", "TIA/EIA-644, example rate", 1, 250, 100, "LVDS"),
    ("ddr4addr", "JEDEC JESD79-4 DDR4-3200", 1.6, 125, None, "DDR4.*(?:A[0-9]|ADDR|CMD)"),
    ("ddr4dq", "JEDEC JESD79-4 DDR4-3200", 3.2, 90, None, "DDR4"),
    ("ddr3addr", "JEDEC JESD79-3 DDR3-1600", 0.8, 220, None, "DDR3?.*(?:A[0-9]|ADDR|CMD)"),
    ("ddr3dq", "JEDEC JESD79-3 DDR3-1600", 1.6, 140, None, "DDR|^DQ"),
    ("qspi", "Quad SPI, example SDR", 0.1, 800, None, "QSPI|QUADSPI"),
    ("sdio", "SD Association SDR104", 0.208, 550, None, "SDIO|SDMMC"),
]
# Maximum asymptotic shelf boost (dB), postcursor tap count.
_RX_SEARCH = {
    "pcie3": (9, 3),
    "pcie4": (12, 5),
    "usb32gen1": (6, 3),
    "usb32gen2": (9, 5),
    "10gbasekr": (12, 5),
    "hdmi20": (9, 3),
}
PROFILES = {
    n: InterfaceProfile(
        n,
        std,
        r,
        tr,
        (z or 100) / 2,
        z,
        tx_ohm=(z or 100) / 2,
        rx_ohm=z / 2 if z else 1e6,
        rx_pf=0.45 if z else 3,
        max_skew_ps=min(80, 100 / r),
        equalization="auto" if n in _RX_SEARCH else "off",
        ctle_max_db=_RX_SEARCH.get(n, (12, 5))[0],
        dfe_taps=_RX_SEARCH.get(n, (12, 5))[1],
    )
    for n, std, r, tr, z, _ in _DATA
}
GENERIC = InterfaceProfile("generic", "Generic NRZ estimate", 1, 150)


def match_interface_profile(net="", net_class="", device=""):
    for text in (net_class, net, device):
        normalized = re.sub("[^A-Z0-9+-]", "", text.upper())
        for name, *_, pattern in _DATA:
            if normalized == name.upper() or re.search(pattern, normalized):
                return PROFILES[name]
    return None


def parse_net_class(name, nets, values=None):
    values = values or {}
    se = values.get("target_z0_ohm") or values.get("impedance")
    diff = values.get("target_zdiff_ohm") or values.get("diffImpedance")
    for m in re.finditer(r"(?i)(diff|se)[_ -]*(\d{2,3})|(\d{2,3})Z(?:[_ -]*(diff))?", name):
        if m[4] or (m[1] or "").lower() == "diff":
            diff = m[2] or m[3]
        else:
            se = m[2] or m[3]
    profile = match_interface_profile(net_class=name)

    def ohms(v):
        match = re.fullmatch(r"(?i)\s*(\d+(?:\.\d+)?)\s*(?:ohms?|Ω)?\s*", str(v))
        return float(match[1]) if match and 0 < float(match[1]) < 1000 else None

    return NetClassSpec(
        name,
        ohms(se),
        ohms(diff),
        values.get("interface_profile") or (profile.name if profile else None),
        tuple(sorted(set(nets))),
    )
