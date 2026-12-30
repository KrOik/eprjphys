"""USB Type-C PD connector pin-sharing, trace self-heating & cable drop solver.

Models ``n_vbus_pins`` parallel VBUS contacts (with optional degraded contact
factor on pin 0), self-consistent fixed-point copper trace Joule heating, and
cable round-trip resistance. Verifies exact KCL, thermal closure, and global
power balance ``< 1e-12``.

``circuit_confidence`` is ``verified``; overall connector temperature rise
(vs USB-IF 30 K guideline) is tagged ``screen_only``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class UsbPdThermalSpec:
    """Parameters for USB-C PD VBUS pin sharing, trace & cable thermal check."""

    v_source_v: float = 20.0
    i_load_a: float = 5.0
    n_vbus_pins: int = 4
    r_pin_mohm: float = 25.0
    degraded_pin_factor: float = 1.0
    r_cable_roundtrip_mohm: float = 200.0
    trace_width_mm: float = 2.5
    trace_length_mm: float = 40.0
    copper_oz: float = 1.0
    r_th_pin_k_w: float = 65.0
    r_th_trace_k_w: float = 28.0
    t_ambient_c: float = 25.0


def analyze_usb_pd_thermal(spec: UsbPdThermalSpec) -> dict[str, Any]:
    """Evaluate USB-C PD pin current sharing, voltage drop & thermal rise."""
    if spec.v_source_v <= 0.0 or spec.i_load_a < 0.0 or spec.n_vbus_pins < 1:
        raise ValueError("v_source_v > 0, i_load_a >= 0, n_vbus_pins >= 1 required")
    if spec.r_pin_mohm <= 0.0 or spec.degraded_pin_factor <= 0.0:
        raise ValueError("r_pin_mohm and degraded_pin_factor must be positive")
    if spec.trace_width_mm <= 0.0 or spec.trace_length_mm <= 0.0 or spec.copper_oz <= 0.0:
        raise ValueError("Trace dimensions and copper_oz must be positive")

    r_pin_ohm = spec.r_pin_mohm * 1e-3
    r_pins_ohm = [r_pin_ohm * spec.degraded_pin_factor] + [
        r_pin_ohm for _ in range(spec.n_vbus_pins - 1)
    ]
    g_pins = [1.0 / r for r in r_pins_ohm]
    g_tot = sum(g_pins)
    r_pins_eq = 1.0 / g_tot
    i_pins = [spec.i_load_a * (g / g_tot) for g in g_pins]
    kcl_rel = abs(sum(i_pins) - spec.i_load_a) / max(spec.i_load_a, 1e-30)
    i_pin_max_a = max(i_pins)

    # Fixed-point copper trace resistance with Joule self-heating.
    area_m2 = (spec.trace_width_mm * 1e-3) * (spec.copper_oz * 35.0e-6)
    r_trace_25 = 1.724e-8 * (spec.trace_length_mm * 1e-3) / area_m2
    t_trace_c = spec.t_ambient_c
    r_trace_hot = r_trace_25
    for _ in range(80):
        r_trace_hot = r_trace_25 * (1.0 + 0.00393 * (t_trace_c - 25.0))
        p_tr = (spec.i_load_a**2) * r_trace_hot
        t_new = spec.t_ambient_c + p_tr * spec.r_th_trace_k_w
        if abs(t_new - t_trace_c) < 1e-12:
            t_trace_c = t_new
            break
        t_trace_c = 0.6 * t_new + 0.4 * t_trace_c

    r_trace_hot = r_trace_25 * (1.0 + 0.00393 * (t_trace_c - 25.0))
    p_trace_w = (spec.i_load_a**2) * r_trace_hot
    temp_balance_err_k = abs(t_trace_c - (spec.t_ambient_c + p_trace_w * spec.r_th_trace_k_w))

    r_cable_ohm = spec.r_cable_roundtrip_mohm * 1e-3
    p_pins_w = sum((ip**2) * rp for ip, rp in zip(i_pins, r_pins_ohm, strict=True))
    p_cable_w = (spec.i_load_a**2) * r_cable_ohm
    v_drop_v = spec.i_load_a * (r_pins_eq + r_trace_hot + r_cable_ohm)
    v_sink_v = spec.v_source_v - v_drop_v
    v_drop_pct = 100.0 * v_drop_v / spec.v_source_v

    p_in_w = spec.v_source_v * spec.i_load_a
    p_sink_w = v_sink_v * spec.i_load_a
    power_balance_rel = abs(p_in_w - (p_sink_w + p_pins_w + p_trace_w + p_cable_w)) / max(
        p_in_w, 1e-30
    )

    dt_pin_max_k = max(
        (ip**2) * rp * spec.r_th_pin_k_w for ip, rp in zip(i_pins, r_pins_ohm, strict=True)
    )
    dt_trace_k = t_trace_c - spec.t_ambient_c

    if dt_pin_max_k > 30.0 or v_drop_pct > 10.0:
        status = "fail"
    elif dt_pin_max_k > 20.0 or v_drop_pct > 5.0 or dt_trace_k > 30.0:
        status = "warn"
    else:
        status = "pass"

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Parallel_VBUS_Pins_Joule_TCR_Trace_Cable_Ledger",
        material_basis="generic_usb_pd_connector_and_copper",
        validity_bounds=(
            f"n_pins={spec.n_vbus_pins}, deg_factor={spec.degraded_pin_factor:.2f}",
            f"kcl_rel={kcl_rel:.3e}, power_rel={power_balance_rel:.3e}",
        ),
        failure_conditions=(
            "Assumes uniform contact cooling without pin-to-pin thermal coupling",
            "Contaminated/bent connector contacts can exceed linear resistance models",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(
            kcl_rel < 1e-12 and power_balance_rel < 1e-12 and temp_balance_err_k < 1e-11
        ),
        "kcl_rel": float(kcl_rel),
        "power_balance_rel": float(power_balance_rel),
        "temp_balance_err_k": float(temp_balance_err_k),
    }

    return {
        "model_basis": "numerical",
        "circuit_confidence": "verified",
        "confidence_level": "screen_only",
        "status": status,
        "i_pin_max_a": float(i_pin_max_a),
        "dt_pin_max_k": float(dt_pin_max_k),
        "t_trace_c": float(t_trace_c),
        "dt_trace_k": float(dt_trace_k),
        "v_sink_v": float(v_sink_v),
        "v_drop_pct": float(v_drop_pct),
        "p_pins_w": float(p_pins_w),
        "p_trace_w": float(p_trace_w),
        "p_cable_w": float(p_cable_w),
        "p_sink_w": float(p_sink_w),
        "kcl_rel": float(kcl_rel),
        "power_balance_rel": float(power_balance_rel),
        "temp_balance_err_k": float(temp_balance_err_k),
        "provenance": prov,
    }
