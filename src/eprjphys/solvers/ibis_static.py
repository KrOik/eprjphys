"""IBIS 7.2 static small-signal, non-linear DC load-line, and board lane boundary solvers."""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Literal

import numpy as np
from scipy.optimize import brentq

from eprjphys.core.watermark import build_payload, seal_structured_dict
from eprjphys.solvers.ibis_parser import (
    VALID_CORNERS,
    ComponentSpec,
    CornerName,
    IbisDocument,
    IbisModelSpec,
    IVTable,
    PinEntry,
    parse_ibis,
)
from eprjphys.solvers.multiphysics_core import (
    ConservationAudit,
    PhysicsProvenance,
    copper_resistivity,
)

from .si_channel import lane_scattering, terminated_transfer
from .si_route import Lane, build_lane


def _number(token, unit):
    m = re.fullmatch(
        r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?)([munp]?)" + unit + "?", token
    )
    if not m:
        raise ValueError("Unsupported IBIS unit or missing value")
    x = float(m[1]) * {"": 1, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12}[m[2]]
    mantissa = re.split(r"[Ee]", m[1], maxsplit=1)[0]
    if not math.isfinite(x) or abs(x) > 100 or (x == 0 and re.search(r"[1-9]", mantissa)):
        raise ValueError("Outside static subset")
    return x


def _typ(cols, unit):
    if len(cols) != 3:
        raise ValueError("Expected typ min max")
    for col in cols[1:]:
        if col != "NA":
            _number(col, unit)
    return _number(cols[0], unit)


def _parse(text, model):
    if not isinstance(text, str) or len(text) > 160_000:
        raise ValueError("Expected one bounded IBIS text excerpt")
    lines = [s for raw in text.splitlines() if (s := raw.split("|")[0].strip())]
    if (
        not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", model)
        or len(lines) < 4
        or lines[0].split() != ["[Model]", model]
        or lines[1].split() != ["Model_type", "Output"]
    ):
        raise ValueError("Expected one named Output static extract with Voltage Range")
    offset = 2
    c_comp = None
    if lines[offset].split()[0] == "C_comp":
        tokens = lines[offset].split()[1:]
        c_comp = _typ(tokens, "F")
        if any(not 0 <= _number(v, "F") <= 1e-9 for v in tokens if v != "NA"):
            raise ValueError("C_comp outside 0 to 1 nF supported range")
        offset += 1
    if lines[offset].split()[:2] != ["[Voltage", "Range]"]:
        raise ValueError("Expected default [Voltage Range], no alternate supply references")
    vdd = _typ(lines[offset].split()[2:], "V")
    if not 0 < vdd <= 12:
        raise ValueError("Invalid supply")
    tables = {}
    row = None
    for s in lines[offset + 1 :]:
        if s in ("[Pullup]", "[Pulldown]", "[GND Clamp]", "[POWER Clamp]") and s not in tables:
            row = tables[s] = []
            continue
        if row is None or s.startswith("["):
            raise ValueError("Unsupported or repeated IBIS section")
        v, *i = s.split()
        x = _number(v, "V")
        if row and x - row[-1][0] < 1e-12:
            raise ValueError("Require strictly ascending voltage")
        row.append((x, _typ(i, "A")))
    if not {"[Pullup]", "[Pulldown]"} <= tables.keys() or any(
        not 2 <= len(t) <= 100 for t in tables.values()
    ):
        raise ValueError("Incomplete I-V tables")
    return vdd, c_comp, tables


def _local(rows, x):
    # A tabulated point inside a straight segment is not a kink. Use a few
    # ULPs for VDD-pad subtraction, rather than a fixed dead zone on each edge.
    for k, (a, i) in enumerate(rows):
        if abs(x - a) <= 4 * max(math.ulp(x), math.ulp(a)):
            if k == 0 or k == len(rows) - 1:
                break
            left_x, left_i = rows[k - 1]
            right_x, right_i = rows[k + 1]
            left = (i - left_i) / (a - left_x)
            right = (right_i - i) / (right_x - a)
            if math.isclose(left, right, rel_tol=1e-10, abs_tol=1e-15):
                return i, (left + right) / 2
            break
        if x < a:
            if k:
                b, j = rows[k - 1]
                slope = (i - j) / (a - b)
                return j + (x - b) * slope, slope
            break
    raise ValueError("Bias outside table, at endpoint, or at an ambiguous slope change")


def _passive_elements(elements):
    if not elements:
        raise ValueError("Empty interconnect is not an extracted route")
    for kind, part in elements:
        if kind == "tap":
            _passive_elements(part)
        elif kind in ("cap", "res", "ind", "block", "fringe"):
            values = part if kind == "fringe" else (part,)
            if any(not math.isfinite(v) or v < 0 for v in values) or (
                kind == "block" and part == 0
            ):
                raise ValueError("Interconnect requires finite, passive lumped elements")


def _complex_pair(value):
    return [float(value.real), float(value.imag)]


def ibis_channel(text, *, model, corner, high_v, low_v, lane, frequency_hz, rx_ohm):
    """Incremental RX at externally held die-pad biases. See docs/ibis-static.md."""
    if (
        corner != "typ"
        or not isinstance(lane, Lane)
        or len(lane.nets) != 1
        or len(lane.modes) != 1
        or lane.sections is not None
    ):
        raise ValueError("Only typical single-ended lanes")
    vdd, c_comp, tables = _parse(text, model)
    if any(type(x) not in (float, int) for x in (high_v, low_v, rx_ohm, frequency_hz)) or not (
        0 <= low_v < high_v <= vdd and 1 <= rx_ohm <= 1e6 and 0 <= frequency_hz <= 1e10
    ):
        raise ValueError("Invalid operating points or receiver")
    f = np.array([frequency_hz], float)
    _passive_elements(lane.modes[0])
    # Quiet supply rails: a scalar die capacitance shunts the pad, before the
    # interconnect, not the load. Leave the caller's extracted route unchanged.
    excitation_lane = replace(lane, modes=[[("cap", c_comp), *lane.modes[0]]]) if c_comp else lane
    matrix = lane_scattering(f, excitation_lane)
    if not np.isfinite(matrix).all() or np.linalg.svd(matrix[0], compute_uv=False)[0] > 1 + 1e-8:
        raise ValueError("Interconnect is nonfinite or active at the requested frequency")
    states = {}
    for state, pad, active in (("high", high_v, "[Pullup]"), ("low", low_v, "[Pulldown]")):
        currents = {}
        g = 0.0
        for key, rows in tables.items():
            if key != active and "Clamp" not in key:
                continue
            upper = key in ("[Pullup]", "[POWER Clamp]")
            current, slope = _local(rows, vdd - pad if upper else pad)
            currents[key] = current
            g += -slope if upper else slope
        if not 1e-9 < g < 1e6:
            raise ValueError("Nonpositive or ill-conditioned incremental conductance")
        profile = SimpleNamespace(tx_ohm=1 / g, rx_ohm=rx_ohm, rx_pf=0.0, is_terminated_swing=False)
        h = terminated_transfer(f, matrix, 50.0, profile)[0]
        if not np.isfinite(h):
            raise ValueError("Invalid transfer")
        open_pad = 1 / (1 + 2j * math.pi * frequency_hz * (c_comp or 0) / g)
        states[state] = dict(
            pad_v=pad,
            into_pad_a=math.fsum(currents.values()),
            components_a=currents,
            tx_ohm=1 / g,
            rx_per_open_source_v_v=_complex_pair(h / open_pad),
            rx_per_intrinsic_source_v_v=_complex_pair(h),
            open_pad_per_intrinsic_source_v_v=_complex_pair(open_pad),
        )
    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="IBIS_7_2_Incremental_SmallSignal_Norton_ABCD",
        material_basis="user_override",
        validity_bounds=(
            "0 <= low_v < high_v <= vdd",
            "0 <= frequency_hz <= 10 GHz",
            "1 Ohm <= rx_ohm <= 1 MOhm",
            "Single-ended passive interconnect, default supply reference, typical corner only",
        ),
        failure_conditions=(
            "Bias point at I-V table endpoint or slope discontinuity",
            "Non-passive or active interconnect",
            "Cannot be used for DC load-line, package RLC, or transient V-T signoff",
        ),
        confidence_level="screen_only",
        conservation=ConservationAudit(
            checked=True,
            passed=True,
            notes=("Incremental linear Norton + passive ABCD two-port at externally held bias.",),
        ),
    )
    return seal_structured_dict(
        dict(
            model=model,
            corner=corner,
            vdd_v=vdd,
            frequency_hz=frequency_hz,
            rx_ohm=rx_ohm,
            states=states,
            c_comp_f=c_comp,
            lane_warnings=list(lane.warnings),
            scope=(
                "Externally fixed die biases; quiet AC rails; optional scalar die C_comp, "
                "omitted if not supplied. Package excluded. Ratios are incremental. "
                "Not a DC load-line, transient, or signoff result."
            ),
            provenance=provenance.to_dict(),
        ),
        build_payload(surface="cli"),
    )


# ---------------------------------------------------------------------------
# Full IBIS 7.2 Non-Linear DC Load-Line & Board Lane Coupling Solver
# ---------------------------------------------------------------------------

_MIN_EXTRAP_CONDUCTANCE_S: float = 1e-12


def _eval_iv_table(
    table: IVTable,
    corner: CornerName,
    v_table: float,
    *,
    upper_branch: bool,
    min_extrap_conductance: float = _MIN_EXTRAP_CONDUCTANCE_S,
) -> tuple[float, float]:
    """Piecewise-linear interpolation inside [V_min, V_max] and clamped-slope extrapolation outside.

    Returns ``(current_a, dI_dV_table)``.
    """
    vs = table.voltages
    currents = table.currents(corner)
    if v_table < vs[0]:
        raw_slope = (currents[1] - currents[0]) / (vs[1] - vs[0])
        slope = (
            min(raw_slope, -min_extrap_conductance)
            if upper_branch
            else max(raw_slope, min_extrap_conductance)
        )
        return currents[0] + (v_table - vs[0]) * slope, slope
    if v_table > vs[-1]:
        raw_slope = (currents[-1] - currents[-2]) / (vs[-1] - vs[-2])
        slope = (
            min(raw_slope, -min_extrap_conductance)
            if upper_branch
            else max(raw_slope, min_extrap_conductance)
        )
        return currents[-1] + (v_table - vs[-1]) * slope, slope

    idx = bisect_right(vs, v_table)
    if idx >= len(vs):
        idx = len(vs) - 1
    elif idx == 0:
        idx = 1
    v0, v1 = vs[idx - 1], vs[idx]
    i0, i1 = currents[idx - 1], currents[idx]
    slope = (i1 - i0) / (v1 - v0)
    return i0 + (v_table - v0) * slope, slope


def _eval_model_tables(
    model: IbisModelSpec,
    table_keys: tuple[Literal["[Pullup]", "[Pulldown]", "[POWER Clamp]", "[GND Clamp]"], ...],
    corner: CornerName,
    v_pad: float,
) -> tuple[float, float, dict[str, float]]:
    """Evaluate total into-pad current (A), incremental dI/dV_pad (S), and per-table components."""
    total_i = 0.0
    total_g = 0.0
    components: dict[str, float] = {}
    table_map: dict[str, IVTable | None] = {
        "[Pullup]": model.pullup,
        "[Pulldown]": model.pulldown,
        "[POWER Clamp]": model.power_clamp,
        "[GND Clamp]": model.gnd_clamp,
    }
    for key in table_keys:
        table = table_map[key]
        if table is None:
            continue
        upper = key in ("[Pullup]", "[POWER Clamp]")
        v_ref = model.reference_voltage(key, corner)
        v_table = (v_ref - v_pad) if upper else (v_pad - v_ref)
        cur, d_dvtable = _eval_iv_table(table, corner, v_table, upper_branch=upper)
        g_pad = (-d_dvtable) if upper else d_dvtable
        components[key] = float(cur)
        total_i += cur
        total_g += g_pad
    return float(total_i), float(total_g), components


def _active_tables_for_state(
    model: IbisModelSpec,
    state: Literal["high", "low"],
) -> tuple[Literal["[Pullup]", "[Pulldown]", "[POWER Clamp]", "[GND Clamp]"], ...]:
    mt = model.model_type
    clamps: list[Literal["[Pullup]", "[Pulldown]", "[POWER Clamp]", "[GND Clamp]"]] = []
    if model.power_clamp is not None:
        clamps.append("[POWER Clamp]")
    if model.gnd_clamp is not None:
        clamps.append("[GND Clamp]")

    if mt in ("Output", "I/O", "3-state"):
        drive = "[Pullup]" if state == "high" else "[Pulldown]"
        return (drive, *clamps)
    if mt in ("Open_drain", "I/O_open_drain"):
        return tuple(clamps) if state == "high" else ("[Pulldown]", *clamps)
    if mt in ("Open_source", "I/O_open_source"):
        return ("[Pullup]", *clamps) if state == "high" else tuple(clamps)
    if mt in ("Input", "Terminator"):
        return tuple(clamps)
    raise ValueError(f"Unsupported Model_type {mt!r} for DC load-line solver")


def _resolve_model_arg(
    spec: IbisModelSpec | IbisDocument | str,
    model_name: str | None = None,
) -> IbisModelSpec:
    if isinstance(spec, IbisModelSpec):
        return spec
    if isinstance(spec, IbisDocument):
        return spec.resolve_model(model_name)[0]
    if isinstance(spec, str):
        doc = parse_ibis(spec)
        return doc.resolve_model(model_name)[0]
    raise ValueError(
        f"Expected IbisModelSpec, IbisDocument, or IBIS text; got {type(spec).__name__}"
    )


def _validate_real_nonneg(value: float, name: str, *, allow_inf: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {type(value).__name__}")
    val = float(value)
    if allow_inf and math.isinf(val) and val > 0:
        return val
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{name} must be finite and >= 0, got {value}")
    return val


def _solve_state_dc_operating_point(
    driver: IbisModelSpec,
    state: Literal["high", "low"],
    corner: CornerName,
    *,
    load_ohm: float,
    load_v: float,
    series_r_ohm: float,
    rx_model: IbisModelSpec | None,
    bracket_lo: float,
    bracket_hi: float,
) -> dict[str, Any]:
    active_keys = _active_tables_for_state(driver, state)
    rx_keys: tuple[Literal["[Pullup]", "[Pulldown]", "[POWER Clamp]", "[GND Clamp]"], ...] = (
        "[POWER Clamp]",
        "[GND Clamp]",
    )
    g_load = 0.0 if math.isinf(load_ohm) else 1.0 / load_ohm

    def evaluate(v_rx: float) -> tuple[float, float, dict[str, Any]]:
        i_load = 0.0 if math.isinf(load_ohm) else (v_rx - load_v) / load_ohm
        if rx_model is not None:
            i_rx_clamp, g_rx_clamp, rx_comp = _eval_model_tables(rx_model, rx_keys, corner, v_rx)
        else:
            i_rx_clamp, g_rx_clamp, rx_comp = 0.0, 0.0, {}
        i_line = i_rx_clamp + i_load
        g_rx_total = g_rx_clamp + g_load
        v_pad = v_rx + series_r_ohm * i_line
        i_drv, g_drv, drv_comp = _eval_model_tables(driver, active_keys, corner, v_pad)
        residual = i_drv + i_line
        df_dv_rx = g_drv * (1.0 + series_r_ohm * g_rx_total) + g_rx_total
        info = {
            "v_pad": float(v_pad),
            "v_rx": float(v_rx),
            "i_drv": float(i_drv),
            "g_drv": float(g_drv),
            "drv_components": drv_comp,
            "i_line": float(i_line),
            "i_load": float(i_load),
            "i_rx_clamp": float(i_rx_clamp),
            "rx_components": rx_comp,
            "df_dv_rx": float(df_dv_rx),
        }
        return float(residual), float(df_dv_rx), info

    def f_only(v_rx: float) -> float:
        return evaluate(v_rx)[0]

    lo = float(bracket_lo)
    hi = float(bracket_hi)
    f_lo = f_only(lo)
    f_hi = f_only(hi)

    # Expand bracket symmetrically if root lies outside initial window.
    for _ in range(16):
        if f_lo <= 0.0 <= f_hi:
            break
        span = max(hi - lo, 2.0)
        if f_lo > 0.0:
            lo -= span
            f_lo = f_only(lo)
        if f_hi < 0.0:
            hi += span
            f_hi = f_only(hi)
    if f_lo > 0.0 or f_hi < 0.0:
        raise ValueError(
            f"DC load-line failed to bracket root for {driver.name!r} ({state}, {corner}): "
            f"F({lo:.3g})={f_lo:.3g}, F({hi:.3g})={f_hi:.3g}"
        )

    is_floating = False
    if abs(f_lo) == 0.0 and abs(f_hi) == 0.0:
        # Degenerate zero-conductance plateau (Open_drain high, load_ohm=inf, 0-slope clamps).
        is_floating = True
        v_rx_sol = 0.5 * (bracket_lo + bracket_hi)
    else:
        v_rx_sol = float(brentq(f_only, lo, hi, xtol=1e-14, rtol=1e-14, maxiter=200))
        # Guarded Newton polish to reach machine precision inside piecewise-linear segment.
        cur_res, cur_df, _ = evaluate(v_rx_sol)
        for _ in range(8):
            if abs(cur_res) <= 1e-15 or cur_df <= 0.0:
                break
            v_cand = v_rx_sol - cur_res / cur_df
            if not (lo <= v_cand <= hi):
                break
            cand_res, cand_df, _ = evaluate(v_cand)
            if abs(cand_res) < abs(cur_res):
                v_rx_sol = v_cand
                cur_res, cur_df = cand_res, cand_df
            else:
                break

    res_final, _, info = evaluate(v_rx_sol)
    v_pad_sol = info["v_pad"]
    i_drv = info["i_drv"]
    g_drv = info["g_drv"]
    i_line = info["i_line"]
    i_load = info["i_load"]
    i_rx_clamp = info["i_rx_clamp"]

    kcl_driver_res = abs(i_drv + i_line)
    kcl_rx_res = abs(-i_line + i_rx_clamp + i_load)
    kcl_res = max(kcl_driver_res, kcl_rx_res, abs(res_final))

    is_high_z = is_floating or (g_drv <= 1e-15)
    r_out_ohm = None if is_high_z else float(1.0 / g_drv)
    r_out_total_ohm = None if is_high_z else float(1.0 / g_drv + series_r_ohm)

    return {
        "pad_v": float(v_pad_sol),
        "rx_v": float(v_rx_sol),
        "into_pad_a": float(i_drv),
        "load_current_a": float(i_load),
        "line_current_a": float(i_line),
        "rx_clamp_current_a": float(i_rx_clamp),
        "g_out_s": float(g_drv),
        "r_out_ohm": r_out_ohm,
        "r_out_total_ohm": r_out_total_ohm,
        "is_high_z": bool(is_high_z),
        "components_a": info["drv_components"],
        "rx_components_a": info["rx_components"],
        "kcl_driver_residual_a": float(kcl_driver_res),
        "kcl_receiver_residual_a": float(kcl_rx_res),
        "kcl_residual_a": float(kcl_res),
    }


def solve_ibis_dc_operating_point(
    model_spec: IbisModelSpec | IbisDocument | str,
    *,
    corner: CornerName = "typ",
    load_ohm: float = 50.0,
    load_v: float = 0.0,
    series_r_ohm: float = 0.0,
    receiver_clamp_model: IbisModelSpec | IbisDocument | str | None = None,
    model_name: str | None = None,
    receiver_model_name: str | None = None,
    vih_v: float | None = None,
    vil_v: float | None = None,
) -> dict[str, Any]:
    """Solve non-linear IBIS 7.2 DC operating points (V_OH, V_OL, I_OH, I_OL, R_out) via KCL."""
    if corner not in VALID_CORNERS:
        raise ValueError(f"Invalid corner {corner!r}; expected one of {VALID_CORNERS}")

    load_r = _validate_real_nonneg(load_ohm, "load_ohm", allow_inf=True)
    if load_r == 0.0:
        raise ValueError("load_ohm must be > 0 (or math.inf for open circuit)")
    if (
        isinstance(load_v, bool)
        or not isinstance(load_v, (int, float))
        or not math.isfinite(float(load_v))
    ):
        raise ValueError(f"load_v must be finite, got {load_v}")
    v_load = float(load_v)
    r_series = _validate_real_nonneg(series_r_ohm, "series_r_ohm", allow_inf=False)

    driver = _resolve_model_arg(model_spec, model_name)
    rx_model = (
        _resolve_model_arg(receiver_clamp_model, receiver_model_name)
        if receiver_clamp_model is not None
        else None
    )

    # Determine reference supply window for bracketing.
    try:
        v_pu_ref = driver.reference_voltage("[Pullup]", corner)
    except ValueError:
        v_pu_ref = (
            driver.reference_voltage("[POWER Clamp]", corner)
            if driver.power_clamp is not None
            else 3.3
        )
    v_pd_ref = driver.reference_voltage("[Pulldown]", corner)
    v_gc_ref = driver.reference_voltage("[GND Clamp]", corner)
    try:
        v_pc_ref = driver.reference_voltage("[POWER Clamp]", corner)
    except ValueError:
        v_pc_ref = v_pu_ref

    bracket_lo = min(v_gc_ref, v_pd_ref, v_load) - 2.0
    bracket_hi = max(v_pu_ref, v_pc_ref, v_load) + 2.0
    if rx_model is not None:
        rx_gc = rx_model.reference_voltage("[GND Clamp]", corner)
        try:
            rx_pc = rx_model.reference_voltage("[POWER Clamp]", corner)
        except ValueError:
            rx_pc = v_pu_ref
        bracket_lo = min(bracket_lo, rx_gc - 2.0)
        bracket_hi = max(bracket_hi, rx_pc + 2.0)

    high_res = _solve_state_dc_operating_point(
        driver,
        "high",
        corner,
        load_ohm=load_r,
        load_v=v_load,
        series_r_ohm=r_series,
        rx_model=rx_model,
        bracket_lo=bracket_lo,
        bracket_hi=bracket_hi,
    )
    low_res = _solve_state_dc_operating_point(
        driver,
        "low",
        corner,
        load_ohm=load_r,
        load_v=v_load,
        series_r_ohm=r_series,
        rx_model=rx_model,
        bracket_lo=bracket_lo,
        bracket_hi=bracket_hi,
    )

    # Static noise margins: explicit args > receiver model Vinh/Vinl > driver model Vinh/Vinl.
    eff_vih = (
        float(vih_v)
        if vih_v is not None
        else (
            rx_model.vinh_v
            if (rx_model is not None and rx_model.vinh_v is not None)
            else driver.vinh_v
        )
    )
    eff_vil = (
        float(vil_v)
        if vil_v is not None
        else (
            rx_model.vinl_v
            if (rx_model is not None and rx_model.vinl_v is not None)
            else driver.vinl_v
        )
    )
    nm_h = (high_res["rx_v"] - eff_vih) if eff_vih is not None else None
    nm_l = (eff_vil - low_res["rx_v"]) if eff_vil is not None else None
    nm_pass = (
        bool(nm_h >= 0.0 and nm_l >= 0.0)
        if (nm_h is not None and nm_l is not None)
        else None
    )

    fallbacks = list(driver.fallbacks_for_corner(corner))
    if rx_model is not None:
        for fb in rx_model.fallbacks_for_corner(corner):
            fallbacks.append(f"receiver:{fb}")
    warnings: list[str] = [f"corner_fallback:{fb}" for fb in fallbacks]
    if driver.model_type == "Input":
        warnings.append("driver_model_is_input_clamps_only")
    if high_res["is_high_z"]:
        warnings.append("high_state_high_impedance_clamps_only")
    if low_res["is_high_z"]:
        warnings.append("low_state_high_impedance_clamps_only")

    max_kcl_res = max(high_res["kcl_residual_a"], low_res["kcl_residual_a"])
    i_ref = max(
        abs(high_res["into_pad_a"]),
        abs(low_res["into_pad_a"]),
        abs(high_res["load_current_a"]),
        abs(low_res["load_current_a"]),
        1e-6,
    )
    kcl_rel = max_kcl_res / i_ref
    kcl_tol = 1e-10
    conservation = ConservationAudit(
        checked=True,
        passed=bool(max_kcl_res <= kcl_tol or kcl_rel <= kcl_tol),
        kcl_rel_error=float(kcl_rel),
        tolerance=kcl_tol,
        notes=(
            f"Max KCL nodal residual = {max_kcl_res:.3e} A (rel={kcl_rel:.3e}).",
            "IBIS sign convention: positive current flows into component pad.",
        ),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="IBIS_7_2_PiecewiseLinear_DC_LoadLine_KCL",
        material_basis="user_override",
        validity_bounds=(
            f"Corner={corner}, Model_type={driver.model_type}",
            "Piecewise-linear I-V interpolation inside range; clamped-slope extrapolation outside",
            "Steady-state DC equilibrium (excludes C_comp, package L/C, and reflections)",
        ),
        failure_conditions=(
            "Non-passive negative differential resistance region causing multiple operating points",
            "Missing min/max corner data triggers explicit fallback to typ",
            "Floating Open_drain high state without DC pull-up resistor yields indeterminate V_OH",
        ),
        confidence_level="verified" if not fallbacks else "screen_only",
        conservation=conservation,
    )

    return seal_structured_dict(
        dict(
            model=driver.name,
            model_type=driver.model_type,
            corner=corner,
            v_pu_ref_v=float(v_pu_ref),
            v_pd_ref_v=float(v_pd_ref),
            load_ohm=None if math.isinf(load_r) else float(load_r),
            load_v=float(v_load),
            series_r_ohm=float(r_series),
            receiver_model=None if rx_model is None else rx_model.name,
            v_oh_v=high_res["pad_v"],
            v_ol_v=low_res["pad_v"],
            v_rx_oh_v=high_res["rx_v"],
            v_rx_ol_v=low_res["rx_v"],
            i_oh_a=high_res["into_pad_a"],
            i_ol_a=low_res["into_pad_a"],
            r_out_oh_ohm=high_res["r_out_ohm"],
            r_out_ol_ohm=low_res["r_out_ohm"],
            r_out_total_oh_ohm=high_res["r_out_total_ohm"],
            r_out_total_ol_ohm=low_res["r_out_total_ohm"],
            swing_pad_v=float(high_res["pad_v"] - low_res["pad_v"]),
            swing_rx_v=float(high_res["rx_v"] - low_res["rx_v"]),
            max_kcl_residual_a=float(max_kcl_res),
            vih_v=eff_vih,
            vil_v=eff_vil,
            noise_margin_high_v=nm_h,
            noise_margin_low_v=nm_l,
            noise_margin_pass=nm_pass,
            states={"high": high_res, "low": low_res},
            corner_fallbacks=fallbacks,
            warnings=warnings,
            provenance=provenance.to_dict(),
        ),
        build_payload(surface="cli"),
    )


def _extract_lane_dc_metrics(lane: Lane, temp_c: float) -> dict[str, Any]:
    """Sum R_dc,path over series segments in Lane.modes[0] (excluding shunt taps)."""
    if (
        not isinstance(lane, Lane)
        or len(lane.nets) != 1
        or len(lane.modes) != 1
        or lane.sections is not None
    ):
        raise ValueError("Board IBIS boundary requires a single-ended Lane")
    _passive_elements(lane.modes[0])
    rho = copper_resistivity(temp_c)
    r_trace_ohm = 0.0
    r_res_ohm = 0.0
    total_length_mm = 0.0
    trace_delay_s = 0.0
    segment_count = 0
    resistor_count = 0
    has_dc_block = False

    for kind, part in lane.modes[0]:
        if kind == "line":
            r_seg = rho * (part.length_mm * 1e-3) / ((part.width_mm * 1e-3) * (part.t_mm * 1e-3))
            r_trace_ohm += r_seg
            total_length_mm += part.length_mm
            trace_delay_s += part.delay_s
            segment_count += 1
        elif kind == "res":
            r_res_ohm += float(part)
            resistor_count += 1
        elif kind == "block":
            has_dc_block = True

    return {
        "rho_ohm_m": float(rho),
        "r_trace_ohm": float(r_trace_ohm),
        "r_series_resistor_ohm": float(r_res_ohm),
        "r_dc_path_ohm": float(r_trace_ohm + r_res_ohm),
        "total_length_mm": float(total_length_mm),
        "trace_delay_s": float(trace_delay_s),
        "segment_count": int(segment_count),
        "resistor_count": int(resistor_count),
        "has_dc_block": bool(has_dc_block),
    }


def _resolve_package_rlc(
    comp: ComponentSpec | None,
    pin_entry: PinEntry | None,
    corner: CornerName,
) -> tuple[float, float, float, list[str]]:
    fallbacks: list[str] = []
    if comp is None or comp.package is None:
        r_pkg = pin_entry.r_pin_ohm if (pin_entry and pin_entry.r_pin_ohm is not None) else 0.0
        l_pkg = pin_entry.l_pin_h if (pin_entry and pin_entry.l_pin_h is not None) else 0.0
        c_pkg = pin_entry.c_pin_f if (pin_entry and pin_entry.c_pin_f is not None) else 0.0
        return float(r_pkg), float(l_pkg), float(c_pkg), fallbacks

    pkg = comp.package
    if pin_entry and pin_entry.r_pin_ohm is not None:
        r_pkg = pin_entry.r_pin_ohm
    else:
        r_pkg = pkg.r_pkg.for_corner(corner)
        if pkg.r_pkg.has_fallback(corner):
            fallbacks.append(f"[Package] R_pkg:{corner}->typ")

    if pin_entry and pin_entry.l_pin_h is not None:
        l_pkg = pin_entry.l_pin_h
    else:
        l_pkg = pkg.l_pkg.for_corner(corner)
        if pkg.l_pkg.has_fallback(corner):
            fallbacks.append(f"[Package] L_pkg:{corner}->typ")

    if pin_entry and pin_entry.c_pin_f is not None:
        c_pkg = pin_entry.c_pin_f
    else:
        c_pkg = pkg.c_pkg.for_corner(corner)
        if pkg.c_pkg.has_fallback(corner):
            fallbacks.append(f"[Package] C_pkg:{corner}->typ")

    return float(r_pkg), float(l_pkg), float(c_pkg), fallbacks


def _resolve_doc_or_model(
    spec: IbisModelSpec | IbisDocument | str,
    *,
    model_name: str | None = None,
    component_name: str | None = None,
    pin_name: str | None = None,
    signal_name: str | None = None,
) -> tuple[IbisModelSpec, ComponentSpec | None, PinEntry | None, tuple[str, ...]]:
    if isinstance(spec, IbisModelSpec):
        return spec, None, None, ()
    if isinstance(spec, str):
        doc = parse_ibis(spec)
    elif isinstance(spec, IbisDocument):
        doc = spec
    else:
        raise ValueError(
            f"Expected IbisModelSpec, IbisDocument, or IBIS text; got {type(spec).__name__}"
        )
    return doc.resolve_model(
        model_name,
        component_name=component_name,
        pin_name=pin_name,
        signal_name=signal_name,
    )


def solve_board_ibis_boundary(
    board: Any,
    net: str,
    driver_model: IbisModelSpec | IbisDocument | str,
    *,
    model_name: str | None = None,
    component_name: str | None = None,
    pin_name: str | None = None,
    receiver_model: IbisModelSpec | IbisDocument | str | None = None,
    receiver_model_name: str | None = None,
    corners: Sequence[CornerName] = ("min", "typ", "max"),
    load_ohm: float = 50.0,
    load_v: float = 0.0,
    frequency_hz: float = 1e8,
    rx_ohm: float | None = None,
    include_package: bool = True,
    temp_c: float = 20.0,
    vih_v: float | None = None,
    vil_v: float | None = None,
    lane: Lane | None = None,
) -> dict[str, Any]:
    """Couple extracted PCB Lane (si_route.build_lane) with IBIS driver/package/ramp corners."""
    if not corners:
        raise ValueError("corners must be a non-empty sequence")
    for c in corners:
        if c not in VALID_CORNERS:
            raise ValueError(f"Invalid corner {c!r}; expected one of {VALID_CORNERS}")
    if (
        isinstance(frequency_hz, bool)
        or not isinstance(frequency_hz, (int, float))
        or not (0.0 <= float(frequency_hz) <= 1e10)
    ):
        raise ValueError(f"frequency_hz must be in [0, 10 GHz], got {frequency_hz}")
    freq = float(frequency_hz)

    eff_rx_ac_ohm = float(load_ohm if rx_ohm is None else rx_ohm)
    if math.isinf(eff_rx_ac_ohm):
        eff_rx_ac_ohm = 1e6
    if not (1.0 <= eff_rx_ac_ohm <= 1e9):
        raise ValueError(
            f"AC receiver termination rx_ohm must be in [1, 1e9] Ohm, got {eff_rx_ac_ohm}"
        )

    extracted_lane = build_lane(board, net) if lane is None else lane
    lane_dc = _extract_lane_dc_metrics(extracted_lane, temp_c)

    driver_spec, comp_spec, pin_entry, resolve_notes = _resolve_doc_or_model(
        driver_model,
        model_name=model_name,
        component_name=component_name,
        pin_name=pin_name,
        signal_name=net,
    )
    rx_spec: IbisModelSpec | None = None
    if receiver_model is not None:
        rx_spec, _, _, _ = _resolve_doc_or_model(receiver_model, model_name=receiver_model_name)

    all_warnings: list[str] = [*extracted_lane.warnings, *resolve_notes]
    all_fallbacks: list[str] = []
    if lane_dc["has_dc_block"]:
        all_warnings.append("dc_blocking_capacitor_in_lane")
    if include_package and (comp_spec is None or comp_spec.package is None) and pin_entry is None:
        all_warnings.append("no_package_in_ibis_assumed_zero")

    corner_results: dict[str, dict[str, Any]] = {}
    max_kcl_err = 0.0
    max_kcl_rel = 0.0
    all_passive = True
    all_kcl_passed = True

    for corner in corners:
        r_pkg_ohm, l_pkg_h, c_pkg_f, pkg_fb = (
            _resolve_package_rlc(comp_spec, pin_entry, corner)
            if include_package
            else (0.0, 0.0, 0.0, [])
        )
        c_comp_f = driver_spec.effective_c_comp_f(corner)
        rx_c_comp_f = rx_spec.effective_c_comp_f(corner) if rx_spec is not None else None

        dc_load_r = math.inf if lane_dc["has_dc_block"] else load_ohm
        dc_series_r = 0.0 if lane_dc["has_dc_block"] else (lane_dc["r_dc_path_ohm"] + r_pkg_ohm)
        dc_res = solve_ibis_dc_operating_point(
            driver_spec,
            corner=corner,
            load_ohm=dc_load_r,
            load_v=load_v,
            series_r_ohm=dc_series_r,
            receiver_clamp_model=None if lane_dc["has_dc_block"] else rx_spec,
            vih_v=vih_v,
            vil_v=vil_v,
        )

        # Coupled AC network: die C_comp -> package (R_pkg, L_pkg, C_pkg) -> extracted PCB lane.
        prefix: list[tuple[str, float]] = []
        if c_comp_f and c_comp_f > 0.0:
            prefix.append(("cap", c_comp_f))
        if include_package:
            if r_pkg_ohm > 0.0:
                prefix.append(("res", r_pkg_ohm))
            if l_pkg_h > 0.0:
                prefix.append(("ind", l_pkg_h))
            if c_pkg_f > 0.0:
                prefix.append(("cap", c_pkg_f))
        coupled_lane = (
            replace(extracted_lane, modes=[[*prefix, *extracted_lane.modes[0]]])
            if prefix
            else extracted_lane
        )

        # Evaluate AC transfer at requested frequency_hz and at Ramp knee frequencies if available.
        eval_freqs = [freq]
        ramp_info: dict[str, Any] | None = None
        if driver_spec.ramp is not None:
            dv_r = driver_spec.ramp.dv_v(corner, "rising")
            dt_r = driver_spec.ramp.dt_s(corner, "rising")
            dv_f = driver_spec.ramp.dv_v(corner, "falling")
            dt_f = driver_spec.ramp.dt_s(corner, "falling")
            f_knee_r = min(0.4 / dt_r, 1e10)
            f_knee_f = min(0.4 / dt_f, 1e10)
            eval_freqs.extend([f_knee_r, f_knee_f])
            min_dt = min(dt_r, dt_f)
            delay_ratio = lane_dc["trace_delay_s"] / min_dt if min_dt > 0.0 else 0.0
            ramp_info = {
                "rising_dv_v": float(dv_r),
                "rising_dt_s": float(dt_r),
                "rising_slew_v_per_ns": float((dv_r / dt_r) * 1e-9),
                "falling_dv_v": float(dv_f),
                "falling_dt_s": float(dt_f),
                "falling_slew_v_per_ns": float((dv_f / dt_f) * 1e-9),
                "r_load_ohm": float(driver_spec.ramp.r_load_ohm),
                "knee_freq_rising_hz": float(f_knee_r),
                "knee_freq_falling_hz": float(f_knee_f),
                "flight_to_edge_ratio": float(delay_ratio),
                "electrically_long_trace": bool(delay_ratio > 0.25),
            }

        f_arr = np.array(eval_freqs, dtype=float)
        s_mat = lane_scattering(f_arr, coupled_lane)
        max_sv = float(np.linalg.svd(s_mat, compute_uv=False).max())
        is_passive = bool(np.isfinite(s_mat).all() and max_sv <= 1.0 + 1e-8)
        if not is_passive:
            all_passive = False

        rx_pf = (rx_c_comp_f * 1e12) if rx_c_comp_f else 0.0
        ac_states: dict[str, dict[str, Any]] = {}
        for st_name in ("high", "low"):
            r_out = dc_res["states"][st_name]["r_out_ohm"]
            tx_ohm = 1e9 if r_out is None else max(1e-6, float(r_out))
            profile = SimpleNamespace(
                tx_ohm=tx_ohm,
                rx_ohm=eff_rx_ac_ohm,
                rx_pf=rx_pf,
                is_terminated_swing=False,
            )
            h_vec = terminated_transfer(f_arr, s_mat, 50.0, profile)
            h_main = complex(h_vec[0])
            st_ac: dict[str, Any] = {
                "tx_ohm": r_out,
                "rx_per_intrinsic_source_v_v": _complex_pair(h_main),
                "transfer_mag": float(abs(h_main)),
                "transfer_db": float(20.0 * math.log10(max(abs(h_main), 1e-15))),
            }
            if ramp_info is not None:
                st_ac["knee_transfer_mag_rising"] = float(abs(h_vec[1]))
                st_ac["knee_transfer_mag_falling"] = float(abs(h_vec[2]))
            ac_states[st_name] = st_ac

        vt_summary: dict[str, list[dict[str, Any]]] = {"rising": [], "falling": []}
        for kind_name, wf_list in (
            ("rising", driver_spec.rising_waveforms),
            ("falling", driver_spec.falling_waveforms),
        ):
            for wf in wf_list:
                vs = wf.voltages(corner)
                vt_summary[kind_name].append(
                    {
                        "r_fixture_ohm": float(wf.r_fixture_ohm),
                        "v_fixture_v": float(wf.v_fixture.for_corner(corner)),
                        "v_start_v": float(vs[0]),
                        "v_end_v": float(vs[-1]),
                        "v_min_v": float(min(vs)),
                        "v_max_v": float(max(vs)),
                        "duration_s": float(wf.times_s[-1] - wf.times_s[0]),
                    }
                )

        c_fb = list(dict.fromkeys([*dc_res["corner_fallbacks"], *pkg_fb]))
        all_fallbacks.extend(c_fb)
        for fb in pkg_fb:
            all_warnings.append(f"corner_fallback:{fb}")
        all_warnings.extend(dc_res["warnings"])

        dc_audit = dc_res["provenance"]["conservation"]
        if not dc_audit["passed"]:
            all_kcl_passed = False
        max_kcl_err = max(max_kcl_err, float(dc_res["max_kcl_residual_a"]))
        if dc_audit["kcl_rel_error"] is not None:
            max_kcl_rel = max(max_kcl_rel, float(dc_audit["kcl_rel_error"]))

        corner_results[corner] = {
            "corner": corner,
            "package": {
                "included": bool(include_package),
                "r_pkg_ohm": float(r_pkg_ohm),
                "l_pkg_h": float(l_pkg_h),
                "c_pkg_f": float(c_pkg_f),
            },
            "c_comp_f": c_comp_f,
            "rx_c_comp_f": rx_c_comp_f,
            "series_r_total_ohm": float(dc_series_r),
            "v_oh_v": dc_res["v_oh_v"],
            "v_ol_v": dc_res["v_ol_v"],
            "v_rx_oh_v": dc_res["v_rx_oh_v"],
            "v_rx_ol_v": dc_res["v_rx_ol_v"],
            "i_oh_a": dc_res["i_oh_a"],
            "i_ol_a": dc_res["i_ol_a"],
            "r_out_oh_ohm": dc_res["r_out_oh_ohm"],
            "r_out_ol_ohm": dc_res["r_out_ol_ohm"],
            "r_out_total_oh_ohm": dc_res["r_out_total_oh_ohm"],
            "r_out_total_ol_ohm": dc_res["r_out_total_ol_ohm"],
            "noise_margin_high_v": dc_res["noise_margin_high_v"],
            "noise_margin_low_v": dc_res["noise_margin_low_v"],
            "noise_margin_pass": dc_res["noise_margin_pass"],
            "max_kcl_residual_a": dc_res["max_kcl_residual_a"],
            "ac_transfer": ac_states,
            "max_scattering_singular_value": max_sv,
            "lane_passive": is_passive,
            "ramp": ramp_info,
            "waveforms": vt_summary,
            "corner_fallbacks": c_fb,
        }

    # Envelope across evaluated corners
    v_oh_vals = [r["v_oh_v"] for r in corner_results.values()]
    v_ol_vals = [r["v_ol_v"] for r in corner_results.values()]
    v_rx_oh_vals = [r["v_rx_oh_v"] for r in corner_results.values()]
    v_rx_ol_vals = [r["v_rx_ol_v"] for r in corner_results.values()]
    nm_h_vals = [
        r["noise_margin_high_v"]
        for r in corner_results.values()
        if r["noise_margin_high_v"] is not None
    ]
    nm_l_vals = [
        r["noise_margin_low_v"]
        for r in corner_results.values()
        if r["noise_margin_low_v"] is not None
    ]
    envelope = {
        "v_oh_min_v": float(min(v_oh_vals)),
        "v_oh_max_v": float(max(v_oh_vals)),
        "v_ol_min_v": float(min(v_ol_vals)),
        "v_ol_max_v": float(max(v_ol_vals)),
        "v_rx_oh_min_v": float(min(v_rx_oh_vals)),
        "v_rx_oh_max_v": float(max(v_rx_oh_vals)),
        "v_rx_ol_min_v": float(min(v_rx_ol_vals)),
        "v_rx_ol_max_v": float(max(v_rx_ol_vals)),
        "noise_margin_high_min_v": float(min(nm_h_vals)) if nm_h_vals else None,
        "noise_margin_low_min_v": float(min(nm_l_vals)) if nm_l_vals else None,
        "all_corners_passive": bool(all_passive),
    }

    unique_fallbacks = list(dict.fromkeys(all_fallbacks))
    unique_warnings = list(dict.fromkeys(all_warnings))

    conservation = ConservationAudit(
        checked=True,
        passed=bool(all_kcl_passed and all_passive),
        kcl_rel_error=float(max_kcl_rel),
        tolerance=1e-10,
        notes=(
            f"Max DC KCL residual across {list(corners)} = {max_kcl_err:.3e} A.",
            f"Channel passivity (max singular value <= 1): {all_passive}.",
        ),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="IBIS_7_2_PiecewiseLinear_DC_LoadLine_KCL_and_ABCD_Channel",
        material_basis="design_verified" if not unique_warnings else "nominal_assumed",
        validity_bounds=(
            f"Net={net}, Temp={temp_c:g} C, Corners={list(corners)}",
            "Series DC resistance sums LineSpec (rho*L/(W*t)) and series resistors; taps excluded",
            "AC couples C_comp + Package RLC + PCB Lane at frequency_hz and Ramp knee frequencies",
        ),
        failure_conditions=(
            "Full transient non-linear reflection/convolution is not solved (screen_only)",
            "Missing min/max IBIS columns fall back explicitly to typ",
            "Electrically long traces (flight/edge > 0.25) need transient simulation for ringing",
        ),
        confidence_level="screen_only",
        conservation=conservation,
    )

    return seal_structured_dict(
        dict(
            net=net,
            driver_model=driver_spec.name,
            driver_model_type=driver_spec.model_type,
            component=None if comp_spec is None else comp_spec.name,
            pin=None if pin_entry is None else pin_entry.pin,
            receiver_model=None if rx_spec is None else rx_spec.name,
            temp_c=float(temp_c),
            frequency_hz=float(freq),
            load_ohm=None if math.isinf(load_ohm) else float(load_ohm),
            load_v=float(load_v),
            rx_ac_ohm=float(eff_rx_ac_ohm),
            lane_dc=lane_dc,
            route=list(extracted_lane.route),
            vias=list(extracted_lane.vias),
            lane_warnings=list(extracted_lane.warnings),
            corners=corner_results,
            envelope=envelope,
            corner_fallbacks=unique_fallbacks,
            warnings=unique_warnings,
            provenance=provenance.to_dict(),
        ),
        build_payload(surface="cli"),
    )
