"""Nominal lane rates with editable *screening* budgets. See docs/si-models.md."""

import re
from dataclasses import dataclass
from functools import lru_cache

from .component_catalog import ComponentSpecMatch, match_component_spec
from .ir import NetClassSpec
from .net_classification import split_compound_net_segments
from .ota_registry import get_active_ota_snapshot, get_ota_compiled, get_ota_domain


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
    terminated_swing: bool | None = None

    @property
    def nyquist_hz(self):
        return self.rate_gbps * 5e8

    @property
    def is_terminated_swing(self) -> bool:
        if self.terminated_swing is not None:
            return bool(self.terminated_swing)
        return self.rx_ohm <= 10.0 * self.tx_ohm


# Order matters. Match specific generations before a generic family.
_DATA = [
    ("pcie4", "PCI-SIG PCI Express 4.0", 16, 19, 85, "PCIE(?:GEN)?4"),
    ("pcie3", "PCI-SIG PCI Express 3.0", 8, 35, 85, "PCIE(?:GEN)?3"),
    ("pcie2", "PCI-SIG PCI Express 2.0", 5, 55, 85, "PCIE(?:GEN)?2"),
    ("pcie1", "PCI-SIG PCI Express 1.0", 2.5, 95, 85, "PCIE"),
    ("usb32gen2", "USB-IF 3.2 Gen 2", 10, 32, 90, "USB(?:32?|31)GEN2|USB10G"),
    ("usb32gen1", "USB-IF 3.2 Gen 1", 5, 62, 90, "USB3|USBSS|SSTX|SSRX"),
    (
        "usb2hs",
        "USB-IF 2.0 HS",
        0.48,
        500,
        90,
        "USB|^U?D[MP+-]\\d*$|^UD[+-](?:UP|DOWN)$|(?:HOST|HUB|OTG|TYPEC|BT|IN)\\d*D[MP+-]",
    ),
    ("usb2fs", "USB-IF 2.0 FS", 0.012, 4000, 90, "USBFS|USB11|USB2FS"),
    ("10gbasekr", "IEEE 802.3 cl.72", 10.3125, 32, 100, "10GBASEKR|10GKR"),
    ("sgmii", "Cisco SGMII 1.8", 1.25, 150, 100, "SGMII"),
    (
        "mdio",
        "IEEE 802.3 cl.22 MDIO",
        0.0025,
        10000,
        None,
        "MDIO|(?:^|(?:G?MAC|ETH|PHY|RGMII|RMII)\\d*)MDC$",
    ),
    (
        "rgmii",
        "RGMII 2.0",
        0.25,
        500,
        None,
        "RGMII|G?MAC\\d*(?:RXD|TXD|RXCLK|TXCLK|RXCTL|TXCTL|RXDV|TXEN|MCLK)",
    ),
    ("rmii", "RMII 1.2", 0.05, 2000, None, "RMII"),
    (
        "1000baset",
        "IEEE 802.3 cl.40, 125 MBd (PAM5 proxy)",
        0.125,
        1200,
        100,
        "1000BASET|MDI[PN]?[0-3]|MDI[A-D][PN]|ETH|^[A-D][PN][0-7]$",
    ),
    ("edp", "VESA DisplayPort / eDP HBR", 2.7, 100, 100, "EDP|^DP\\d*(?:AUX|TX|RX|LANE|HPD)"),
    ("hdmi20", "HDMI 2.0 TMDS", 6, 50, 100, "HDMI2"),
    (
        "hdmi14",
        "HDMI 1.4 TMDS",
        3.4,
        80,
        100,
        "HDMI|TMDS|^HTX[0-2C][PN]$|^RX(?:CLK|D[0-2])[PN]PORT$",
    ),
    ("mipidphy", "MIPI D-PHY 1.2", 2.5, 95, 100, "MIPI|DPHY|CSI2|DSI"),
    (
        "serdes",
        "High-Speed SerDes / FPGA MGT",
        6.25,
        50,
        100,
        "SERDES|GTX(?:CLK|RX|TX)|MGT(?:CLK|RX|TX)",
    ),
    (
        "lvds",
        "TIA/EIA-644, example rate",
        1,
        250,
        100,
        "LVDS|^(?:L|IO)\\d+B\\d+[PN]$|^(?:D[AB]\\d+|FCLK|LCLK)[PN]$",
    ),
    ("ddr4addr", "JEDEC JESD79-4 DDR4-3200", 1.6, 125, None, "DDR4.*(?:A[0-9]|ADDR|CMD)"),
    ("ddr4dq", "JEDEC JESD79-4 DDR4-3200", 3.2, 90, None, "DDR4"),
    ("ddr3addr", "JEDEC JESD79-3 DDR3-1600", 0.8, 220, None, "DDR3?.*(?:A[0-9]|ADDR|CMD)"),
    ("ddr3dq", "JEDEC JESD79-3 DDR3-1600", 1.6, 140, None, "DDR|^S?DQ"),
    ("qspi", "Quad SPI, example SDR", 0.1, 800, None, "QSPI|QUADSPI|FSPI"),
    (
        "sdio",
        "SD Association SDR104",
        0.208,
        550,
        None,
        "SDIO|SDMMC|EMMC|SDC\\d*-?(?:CLK|CMD|D[0-7])|^SD-?(?:CLK|CMD|D[0-7])$",
    ),
    (
        "i2s",
        "I2S / SAI Audio Bus",
        0.0123,
        3000,
        None,
        "(?<!SP)I2S|SAI\\d*(?:MCLK|SCLK|BCLK|LRCLK|SDI|SDO)|PCM-?(?:CLK|SYNC|IN|OUT|DIN|DOUT)",
    ),
    ("spi", "Standard SPI", 0.025, 2000, None, "SPI|SDO-?CLK"),
    ("rs485", "TIA/EIA-485 Differential Bus", 0.01, 15000, 120, "RS485|EIA485|^485[AB]$"),
    (
        "can",
        "ISO 11898 CAN / CAN-FD",
        0.005,
        30000,
        120,
        "^CAN\\d*[HL]$|^CAN\\d*(?:HI|LO|TX|RX)$|^CANFD",
    ),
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
        terminated_swing=z is not None,
    )
    for n, std, r, tr, z, _ in _DATA
}
_NORMALIZE_RE = re.compile(r"[^A-Z0-9+-]")
_COMPILED_DATA: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (name, name.upper(), re.compile(pattern)) for name, *_, pattern in _DATA
)
GENERIC = InterfaceProfile("generic", "Generic NRZ estimate", 1, 150)


def _build_profile_from_ota(entry: dict, rx_search: dict) -> InterfaceProfile:
    n = entry["name"]
    z = entry.get("zdiff_ohm")
    r = entry["rate_gbps"]
    rx_cfg = rx_search.get(n)
    return InterfaceProfile(
        name=n,
        standard=entry["standard"],
        rate_gbps=r,
        rise_ps=entry["rise_ps"],
        target_z0_ohm=entry.get("target_z0_ohm", (z or 100) / 2),
        target_zdiff_ohm=z,
        tolerance_pct=entry.get("tolerance_pct", 10),
        tx_ohm=(z or 100) / 2,
        rx_ohm=z / 2 if z else 1e6,
        rx_pf=0.45 if z else 3,
        max_loss_db=entry.get("max_loss_db", 6),
        min_return_db=entry.get("min_return_db", 10),
        max_skew_ps=entry.get("max_skew_ps", min(80, 100 / r)),
        min_eye_mv=entry.get("min_eye_mv", 200),
        min_eye_ui=entry.get("min_eye_ui", 0.5),
        swing_mv=entry.get("swing_mv", 800),
        equalization="auto" if rx_cfg else "off",
        ctle_max_db=rx_cfg[0] if rx_cfg else 12.0,
        dfe_taps=int(rx_cfg[1]) if rx_cfg else 5,
        terminated_swing=z is not None,
    )


# Datasheet-catalog entry / category -> standard interface profile mapping.
_CATALOG_ENTRY_PROFILE: dict[str, str] = {
    # Ethernet PHYs & Switches (IEEE 802.3 1000BASE-T / 100BASE-TX 100-ohm MDI)
    "eth_rtl8370n": "1000baset",
    "eth_rtl8367s": "1000baset",
    "eth_rtl8305nb": "1000baset",
    "eth_rtl8211f_e": "1000baset",
    "eth_rtl8153b": "1000baset",
    "eth_rtl8156bg": "1000baset",
    "eth_jl1111": "1000baset",
    "eth_w5500": "1000baset",
    # USB Hubs / Bridges / Muxes
    "usb_vl822": "usb32gen1",
    "usb_vl160": "usb32gen1",
    "usb_ch634x": "usb32gen1",
    "usb_sl21a": "usb2hs",
    "usb_ch334": "usb2hs",
    "usb_fsusb42_ch484m": "usb2hs",
    "usb_ch340_ch341": "usb2fs",
    # Industrial differential transceivers
    "xcvr_max3485": "rs485",
    "xcvr_tja1042_1051": "can",
    "xcvr_sn65hvd230": "can",
    # Serial NOR Flash & Audio DAC / Receiver
    "mem_w25q": "qspi",
    "dac_cs4398": "i2s",
    "dac_cs4344": "i2s",
    "aud_ms8416": "i2s",
}


def _profile_name_for_catalog_match(spec: ComponentSpecMatch | None) -> str | None:
    if spec is None:
        return None
    if spec.entry_id in _CATALOG_ENTRY_PROFILE:
        return _CATALOG_ENTRY_PROFILE[spec.entry_id]
    cat = spec.category
    if cat == "eth_phy":
        return "1000baset"
    if cat == "usb_bridge":
        return "usb2hs"
    if cat == "audio":
        return "i2s"
    if cat == "memory":
        text = f"{spec.canonical_name} {spec.notes}".upper()
        if "DDR4" in text:
            return "ddr4dq"
        if "DDR" in text:
            return "ddr3dq"
        if "QSPI" in text or "QUAD" in text or "25Q" in text:
            return "qspi"
        return "spi"
    if cat == "transceiver":
        text = f"{spec.canonical_name} {spec.notes}".upper()
        if "485" in text:
            return "rs485"
        if "CAN" in text:
            return "can"
    return None


def _resolve_profile_by_name(
    name: str,
    ota_by_name: dict[str, InterfaceProfile],
    ota_rx: dict,
) -> InterfaceProfile | None:
    if name in ota_by_name:
        return ota_by_name[name]
    base = PROFILES.get(name)
    if base is None:
        return None
    if ota_rx and name in ota_rx:
        ctle, dfe = ota_rx[name]
        return InterfaceProfile(
            **{
                **{f: getattr(base, f) for f in base.__dataclass_fields__},
                "equalization": "auto",
                "ctle_max_db": ctle,
                "dfe_taps": int(dfe),
            }
        )
    return base


def _active_ota_key() -> tuple[str, str]:
    snap = get_active_ota_snapshot()
    return (snap.manifest.revision, snap.sha256)


@lru_cache(maxsize=16)
def _ota_profile_tables(
    _ota_key: tuple[str, str],
) -> tuple[
    tuple[tuple[str, str, re.Pattern[str]], ...],
    dict[str, InterfaceProfile],
    dict[str, tuple[float, int]],
]:
    ota = get_ota_domain("interfaces_and_nets")
    ota_profiles = ota.get("interface_profiles") or ()
    raw_compiled = get_ota_compiled("interfaces_and_nets").get("interface_profiles") or ()
    ota_compiled = tuple((name, name.upper(), pat) for name, pat in raw_compiled)
    ota_rx_raw = ota.get("rx_search") or {}
    ota_rx = {k: (v[0], int(v[1])) for k, v in ota_rx_raw.items()} if ota_rx_raw else {}
    merged_rx = {**_RX_SEARCH, **ota_rx} if ota_rx else _RX_SEARCH
    ota_by_name = (
        {p["name"]: _build_profile_from_ota(p, merged_rx) for p in ota_profiles}
        if ota_profiles
        else {}
    )
    return ota_compiled, ota_by_name, ota_rx


@lru_cache(maxsize=8192)
def _match_interface_profile_cached(
    net: str,
    net_class: str,
    device: str,
    ota_key: tuple[str, str],
) -> InterfaceProfile | None:
    ota_compiled, ota_by_name, ota_rx = _ota_profile_tables(ota_key)

    for text in (net_class, net, device):
        if not text:
            continue
        segs = split_compound_net_segments(text)
        candidates = (*segs, text) if len(segs) > 1 else (text,)
        for cand in candidates:
            normalized = _NORMALIZE_RE.sub("", cand.upper())
            if not normalized:
                continue
            for name, upper_name, pat in ota_compiled:
                if normalized == upper_name or pat.search(normalized):
                    return ota_by_name[name]
            for name, upper_name, pat in _COMPILED_DATA:
                if normalized == upper_name or pat.search(normalized):
                    return _resolve_profile_by_name(name, ota_by_name, ota_rx)

    if device:
        spec = match_component_spec(mpn=device, value=device, description=device)
        prof_name = _profile_name_for_catalog_match(spec)
        if prof_name:
            return _resolve_profile_by_name(prof_name, ota_by_name, ota_rx)
    return None


def match_interface_profile(net="", net_class="", device=""):
    return _match_interface_profile_cached(
        net or "",
        net_class or "",
        device or "",
        _active_ota_key(),
    )


def match_interface_profile_for_component(
    comp,
    *,
    net: str = "",
    net_class: str = "",
) -> InterfaceProfile | None:
    """Match an :class:`InterfaceProfile` from net/class first, then component catalog."""
    if net or net_class:
        by_net = match_interface_profile(net=net, net_class=net_class)
        if by_net is not None:
            return by_net
    if comp is None:
        return None
    if isinstance(comp, str):
        spec = match_component_spec(mpn=comp, value=comp, description=comp)
    else:
        spec = match_component_spec(component=comp)
    prof_name = _profile_name_for_catalog_match(spec)
    if not prof_name:
        return None
    _, ota_by_name, ota_rx = _ota_profile_tables(_active_ota_key())
    return _resolve_profile_by_name(prof_name, ota_by_name, ota_rx)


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
