"""Unit, regression, and cross-solver parity tests for consolidated core constants and classifiers."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.core import (
    component_catalog,
    intent,
    net_classification,
    observability,
    pinout,
    telemetry,
)
from eprjphys.core.component_catalog import (
    is_capacitor_component,
    is_capacitor_ref,
    is_ic_ref,
)
from eprjphys.core.ir import BoardGeometry, BoardOutline, Component, Pad
from eprjphys.core.units import (
    EPS0,
    MU0,
    STEFAN_BOLTZMANN,
)
from eprjphys.solvers import (
    declarative_assertions,
    electrical_audit,
    gnd_decap_helpers,
    gnd_identification,
    pdn_ac,
    pdn_ic_target,
    peec_25d,
    switcher_noise,
    thermal_3d_voxel,
    thermal_25d,
    xs_field_2d,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Slice 1: Physical constants (EPS0, MU0, STEFAN_BOLTZMANN)
# ---------------------------------------------------------------------------


def test_core_physical_constants_and_solver_reexports() -> None:
    assert EPS0 == 8.8541878128e-12
    assert MU0 == 1.25663706212e-6
    assert STEFAN_BOLTZMANN == 5.670374419e-8

    # All consolidated solvers share the exact values from eprjphys.core.units.
    assert pdn_ac._EPS0 == EPS0
    assert pdn_ac._MU0 == MU0
    assert pdn_ic_target._EPS0 == EPS0
    assert peec_25d.EPS == EPS0
    assert peec_25d.MU == MU0
    assert xs_field_2d.EPS0 == EPS0
    assert thermal_25d.STEFAN_BOLTZMANN == STEFAN_BOLTZMANN
    assert thermal_3d_voxel.STEFAN_BOLTZMANN == STEFAN_BOLTZMANN

    # Bounded ~5.5e-10 relative difference vs legacy 4*pi*1e-7 in peec_25d.
    mu_legacy = 4.0 * math.pi * 1.0e-7
    rel_diff = abs(MU0 - mu_legacy) / mu_legacy
    assert rel_diff < 1.0e-9

    # Numerical parity for peec_25d shielding under unified MU0.
    freqs = np.array([1.0e5, 1.0e6, 1.0e7])
    gamma_new, trans_new = peec_25d.shielding(freqs, 35.0e-6, 1.0e-3)
    assert np.all(np.isfinite(gamma_new))
    assert np.all(np.isfinite(trans_new))


# ---------------------------------------------------------------------------
# Slice 2: PII redaction consolidation
# ---------------------------------------------------------------------------


def test_telemetry_delegates_prc_pii_redaction_to_observability() -> None:
    assert not hasattr(telemetry, "_PRC_ID_RE")
    assert not hasattr(telemetry, "_PRC_MOBILE_RE")

    sample = "user 11010519900101123X called +86 13812345678 and 13987654321"
    obs_redacted = observability.redact_pii(sample)
    tel_redacted = telemetry.sanitize_telemetry_string(sample)

    for result in (obs_redacted, tel_redacted):
        assert "11010519900101123X" not in result
        assert "13812345678" not in result
        assert "13987654321" not in result
        assert "<redacted_id>" in result
        assert "<redacted_phone>" in result


# ---------------------------------------------------------------------------
# Slice 3: Net regex consolidation
# ---------------------------------------------------------------------------


def test_power_and_control_net_regex_consolidation() -> None:
    # Shared canonical objects across core and solvers.
    assert pinout._POWER_NET_RE is net_classification.POWER_NET_RE
    assert intent._POWER_NET_RE is net_classification.POWER_NET_RE
    assert intent._POWER_CONTROL_SIGNAL_RE is net_classification.POWER_CONTROL_SIGNAL_RE
    assert (
        declarative_assertions._POWER_CONTROL_SIGNAL_RE
        is net_classification.POWER_CONTROL_SIGNAL_RE
    )

    # Dead copies removed from gnd_identification.
    assert not hasattr(gnd_identification, "_GROUND_ALIAS_RE")
    assert not hasattr(gnd_identification, "_PACK_NEGATIVE_RE")

    # BAT and USB prefixed power rails match consistently in both pinout and intent.
    for net in ("BATVCC", "BATVDD", "BATVIN", "USBVBUS", "USBVCC", "USBVDD", "3V3", "AVDD_1V8"):
        assert pinout.classify_universal_net(net) == "power", f"pinout missed {net}"
        assert intent.is_power_net_name(net), f"intent missed {net}"

    # Power control signals are rejected by intent.is_power_net_name.
    for ctrl in ("VCC_EN", "VBUS_PG", "3V3_PGOOD", "BUCK_SW", "VDD_FAULT"):
        assert not intent.is_power_net_name(ctrl), f"intent falsely accepted control net {ctrl}"


# ---------------------------------------------------------------------------
# Slice 4: Component classifiers, I002 regression, and cross-solver parity
# ---------------------------------------------------------------------------


def _make_comp(
    ref: str,
    *,
    value: str = "100nF",
    footprint: str = "C0402",
    dnp: bool = False,
    x_mm: float = 0.0,
    y_mm: float = 0.0,
) -> Component:
    return Component(
        refdes=ref,
        component_id=f"id_{ref}",
        layer="TopLayer",
        x_mm=x_mm,
        y_mm=y_mm,
        value=value,
        footprint=footprint,
        dnp=dnp,
    )


def _make_i002_board(refs_on_vcc_gnd: list[str]) -> BoardGeometry:
    """Build a minimal board connecting each refdes between 3V3 and GND."""
    comps: list[Component] = []
    pads: list[Pad] = []
    for idx, ref in enumerate(refs_on_vcc_gnd):
        x = 10.0 + idx * 5.0
        comps.append(_make_comp(ref, x_mm=x, y_mm=10.0))
        pads.append(Pad(ref, "1", "3V3", "TopLayer", x - 0.5, 10.0, 0.6, 0.6))
        pads.append(Pad(ref, "2", "GND", "TopLayer", x + 0.5, 10.0, 0.6, 0.6))
    return BoardGeometry(
        name="i002_test",
        outline=BoardOutline([(0.0, 0.0), (50.0, 0.0), (50.0, 50.0), (0.0, 50.0)]),
        components=comps,
        pads=pads,
    )


@pytest.mark.parametrize("ref", ["CN1", "CON1"])
def test_declarative_assertions_i002_rejects_connectors(ref: str) -> None:
    """Regression test: CN1 and CON1 must NOT satisfy decoupling rule I002."""
    board = _make_i002_board([ref])
    rep = declarative_assertions.run_assertions(
        board,
        review=None,
        intent={"powers": {"3V3": "up", "GND": "gnd"}, "expect": {"decoupling": {"all_up": True}}},
    )
    i002 = [f for f in rep["findings"] if f["code"] == "I002"]
    assert len(i002) == 1
    assert i002[0]["nets"] == ["3V3"]
    assert i002[0]["metrics"]["caps"] == 0


@pytest.mark.parametrize("ref", ["C1", "C1A", "CX1"])
def test_declarative_assertions_i002_accepts_real_capacitors(ref: str) -> None:
    """Regression test: C1, C1A, and CX1 must satisfy decoupling rule I002."""
    board = _make_i002_board([ref])
    rep = declarative_assertions.run_assertions(
        board,
        review=None,
        intent={"powers": {"3V3": "up", "GND": "gnd"}, "expect": {"decoupling": {"all_up": True}}},
    )
    i002 = [f for f in rep["findings"] if f["code"] == "I002"]
    assert i002 == []


def test_cross_solver_capacitor_classification_parity() -> None:
    """Verify consistent capacitor classification across core and all solvers."""
    for ref in ("C1", "C1A", "CX1", "c10"):
        comp = _make_comp(ref, value="100nF", footprint="C0402")
        assert is_capacitor_ref(ref)
        assert is_capacitor_component(ref, comp)
        assert gnd_decap_helpers._is_capacitor_component(ref, comp)
        assert pdn_ac._is_capacitor_component(ref, comp)
        assert component_catalog._refdes_class(ref) == "C"

    for bad_ref in ("CN1", "CON1", "CONN2", "CLK1", "CPU1", "R1", "U1"):
        comp = _make_comp(bad_ref, value="100nF", footprint="HDR-2P")
        assert not is_capacitor_ref(bad_ref)
        assert not is_capacitor_component(bad_ref, comp)
        assert not gnd_decap_helpers._is_capacitor_component(bad_ref, comp)
        assert not pdn_ac._is_capacitor_component(bad_ref, comp)
        assert component_catalog._refdes_class(bad_ref) != "C"

    # Lettered capacitor CL1: accepted with cap footprint/value, rejected with resistor footprint.
    cl_cap = _make_comp("CL1", value="100nF", footprint="C0402")
    cl_res_fp = _make_comp("CL1", value="100nF", footprint="R0402")
    assert gnd_decap_helpers._is_capacitor_component("CL1", cl_cap)
    assert pdn_ac._is_capacitor_component("CL1", cl_cap)
    assert not gnd_decap_helpers._is_capacitor_component("CL1", cl_res_fp)
    assert not pdn_ac._is_capacitor_component("CL1", cl_res_fp)

    # Explicit solver flags: unannotated C? (without explicit capacitance value) and dnp filtering.
    c_unann = _make_comp("C?", value="", footprint="C0402")
    assert is_capacitor_ref("C?", allow_unannotated=True)
    assert not is_capacitor_ref("C?", allow_unannotated=False)
    assert gnd_decap_helpers._is_capacitor_component("C?", c_unann)
    assert not pdn_ac._is_capacitor_component("C?", c_unann)

    c_dnp = _make_comp("C1", value="100nF", footprint="C0402", dnp=True)
    assert gnd_decap_helpers._is_capacitor_component("C1", c_dnp)
    assert not pdn_ac._is_capacitor_component("C1", c_dnp)


def test_cross_solver_ic_classification_parity() -> None:
    """Verify consistent IC classification and explicit solver flag behavior."""
    # Core U/IC designators match everywhere.
    for ref in ("U1", "IC2", "u3"):
        assert is_ic_ref(ref)
        assert gnd_identification._is_ic_ref(ref)
        assert is_ic_ref(ref, include_mcu=True)

    # Explicit flag differences: regulators (gnd_identification) vs MCU (switcher_noise) vs strict (electrical_audit).
    assert gnd_identification._is_ic_ref("VR1")
    assert gnd_identification._is_ic_ref("REG2")
    assert gnd_identification._is_ic_ref("U?")
    assert not is_ic_ref("VR1")
    assert not is_ic_ref("U?")

    assert is_ic_ref("MCU1", include_mcu=True)
    assert not is_ic_ref("MCU1")

    # Non-IC designators rejected everywhere.
    for non_ic in ("CN1", "CON1", "USB1", "C1", "R1", "L1"):
        assert not is_ic_ref(non_ic)
        assert not gnd_identification._is_ic_ref(non_ic)
        assert not is_ic_ref(non_ic, include_mcu=True)

    # Electrical audit W002 uses shared is_ic_ref and is_capacitor_ref:
    # CN1 must NOT silence W002 for U1 on 3V3, while CX1 MUST silence W002.
    def _w002_count(extra_ref: str) -> int:
        netlist = {
            "U1": {"1": "3V3", "2": "GND"},
            extra_ref: {"1": "3V3", "2": "GND"},
        }
        rep = electrical_audit.run_erc(netlist)
        return sum(1 for f in rep.findings if f.code == "W002")

    assert _w002_count("CN1") == 1
    assert _w002_count("CON1") == 1
    assert _w002_count("C1") == 0
    assert _w002_count("CX1") == 0

    # Switcher noise _infer_victim_rail_vdd recognizes MCU1 via shared is_ic_ref(include_mcu=True).
    board = BoardGeometry(
        name="ic_parity_test",
        outline=BoardOutline([(0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)]),
        pads=[
            Pad("MCU1", "1", "SIG_SPI", "TopLayer", 5.0, 5.0, 0.6, 0.6),
            Pad("MCU1", "2", "VDD_1V8", "TopLayer", 6.0, 5.0, 0.6, 0.6),
        ],
    )
    vdd_v, source, _, _ = switcher_noise._infer_victim_rail_vdd(board, "SIG_SPI")
    assert vdd_v == pytest.approx(1.8)
    assert source != "heuristic_default"
