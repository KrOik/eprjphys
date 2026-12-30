"""Copper pulse thermal risk: adiabatic screening and coupled 2.5D electro-thermal diffusion."""

import math
from collections import Counter

import numpy as np
import shapely

from eprjphys.core.ir import copper_layer_z_mm
from eprjphys.core.units import CU_ALPHA_20C, CU_RHO_20C, mm_to_m

from .dc_grid_review import RESIDUAL_LIMIT, _partition
from .dc_ir_core import CachedDCIRModel, resolve_board_terminals
from .dc_types import DisconnectedSinksError
from .mesh_25d import GridLimitError
from .multiphysics_core import (
    CU_MAX_TEMP_C,
    CU_MIN_TEMP_C,
    CU_RHO_CP_20C,
    CU_RHO_CP_ALPHA,
    FR4_K_XY,
    FR4_K_Z,
    FR4_RHO_CP,
    ConservationAudit,
    PhysicsProvenance,
    copper_resistivity,
    copper_thermal_conductivity,
    copper_volumetric_heat_capacity,
    evaluate_refinement_series,
)
from .thermal_25d import (
    RHO_CP_CU_J_PER_M3K,
    CachedThermalModel,
    ThermalLayerSpec,
    ThermalMaterialProps,
    compute_board_outline_and_edge,
    compute_board_thermal_copper_fill,
)
from .via_check import via_barrel_area_m2

LIMIT_C = 100.0  # Adiabatic model cutoff, not a PCB rating or copper melting point.
COUPLED_LIMIT_C = CU_MAX_TEMP_C  # 250.0 C valid upper bound of IEC 60028 copper model.


def adiabatic_rise(j_a_mm2, duration_s, initial_c, alpha=CU_ALPHA_20C):
    """Integrate Cv dT/dt = J² rho20 [1 + alpha (T - 20)]. None above cutoff."""
    if not all(math.isfinite(x) for x in (j_a_mm2, duration_s, initial_c, alpha)) or (
        j_a_mm2 < 0 or duration_s <= 0 or not 20 <= initial_c < LIMIT_C or alpha < 0
    ):
        raise ValueError("铜热模型输入超出范围")
    density = j_a_mm2 * 1e6
    dose = density * density * duration_s * CU_RHO_20C / RHO_CP_CU_J_PER_M3K
    headroom = LIMIT_C - initial_c
    if alpha == 0:
        return dose if dose <= headroom else None
    factor = 1 + alpha * (initial_c - 20)
    if alpha * dose > math.log1p(alpha * headroom / factor):
        return None
    return factor * math.expm1(alpha * dose) / alpha


def _inputs(config):
    if not isinstance(config, dict):
        raise ValueError("copper_pulse 配置必须是字典")
    model_mode = config.get("model_mode", "adiabatic_screen")
    if model_mode not in {"adiabatic_screen", "coupled_diffusion"}:
        raise ValueError("model_mode 仅支持 adiabatic_screen 或 coupled_diffusion")
    if type(config.get("assume_nominal_copper", False)) is not bool:
        raise ValueError("assume_nominal_copper 必须是布尔值")

    if model_mode == "adiabatic_screen":
        if set(config) - {"assume_nominal_copper", "model_mode"} != {
            "waveform",
            "duration_ms",
            "initial_c",
            "rise_limit_k",
        }:
            raise ValueError("需要 waveform、duration_ms、initial_c、rise_limit_k")
        if config["waveform"] != "single_square":
            raise ValueError("仅接受单次恒流方波，不支持 RMS、重复脉冲或变流波形")
        for key, low, high in (
            ("duration_ms", 0.1, 100),
            ("initial_c", 20, 99.9),
            ("rise_limit_k", 0.1, 80),
        ):
            value = config[key]
            if type(value) not in (int, float) or not low <= value <= high:
                raise ValueError(f"{key} 应在 {low}–{high} 之间")
        return {
            "model_mode": "adiabatic_screen",
            "waveform": "single_square",
            "duration_ms": float(config["duration_ms"]),
            "initial_c": float(config["initial_c"]),
            "rise_limit_k": float(config["rise_limit_k"]),
            "assume_nominal_copper": bool(config.get("assume_nominal_copper", False)),
        }

    # coupled_diffusion mode
    allowed_opt = {
        "assume_nominal_copper",
        "model_mode",
        "verify_pulse_grid",
        "include_diffusion",
        "include_convection",
        "include_radiation",
        "thermal_props",
        "duration_ms",
        "period_ms",
        "duty_cycle",
        "pulse_count",
        "tau_ms",
        "steady_ratio",
        "segments",
    }
    unknown = set(config) - allowed_opt - {"waveform", "initial_c", "rise_limit_k"}
    if unknown:
        raise ValueError("存在不支持的脉冲参数：" + ", ".join(sorted(unknown)))
    waveform = config.get("waveform")
    if waveform not in {"single_square", "pulse_train", "inrush_exp", "piecewise"}:
        raise ValueError(
            "coupled_diffusion 仅支持 single_square、pulse_train、inrush_exp 或 piecewise 波形"
        )
    for bkey in (
        "verify_pulse_grid",
        "include_diffusion",
        "include_convection",
        "include_radiation",
    ):
        if bkey in config and type(config[bkey]) is not bool:
            raise ValueError(f"{bkey} 必须是布尔值")
    if "initial_c" not in config or "rise_limit_k" not in config:
        raise ValueError("需要 initial_c 和 rise_limit_k")
    initial_c = config["initial_c"]
    rise_limit_k = config["rise_limit_k"]
    if (
        type(initial_c) not in (int, float)
        or not math.isfinite(initial_c)
        or not -40.0 <= initial_c <= 200.0
    ):
        raise ValueError("initial_c 应在 -40–200 °C 之间")
    if (
        type(rise_limit_k) not in (int, float)
        or not math.isfinite(rise_limit_k)
        or not 0.1 <= rise_limit_k <= 200.0
    ):
        raise ValueError("rise_limit_k 应在 0.1–200 K 之间")

    if waveform == "single_square":
        if any(k in config for k in ("period_ms", "duty_cycle", "pulse_count")):
            raise ValueError("single_square 不接受 period_ms、duty_cycle 或 pulse_count")
        dur = config.get("duration_ms")
        if type(dur) not in (int, float) or not math.isfinite(dur) or not 0.1 <= dur <= 1000.0:
            raise ValueError("duration_ms 应在 0.1–1000 ms 之间")
        return {
            "model_mode": "coupled_diffusion",
            "waveform": "single_square",
            "duration_ms": float(dur),
            "initial_c": float(initial_c),
            "rise_limit_k": float(rise_limit_k),
            "assume_nominal_copper": bool(config.get("assume_nominal_copper", False)),
        }

    if waveform == "inrush_exp":
        dur = config.get("duration_ms")
        tau = config.get("tau_ms")
        steady = config.get("steady_ratio", 0.0)
        if type(dur) not in (int, float) or not math.isfinite(dur) or not 0.1 <= dur <= 1000.0:
            raise ValueError("inrush_exp duration_ms 应在 0.1–1000 ms 之间")
        if type(tau) not in (int, float) or not math.isfinite(tau) or not 0.01 <= tau <= 1000.0:
            raise ValueError("inrush_exp tau_ms 应在 0.01–1000 ms 之间")
        if (
            type(steady) not in (int, float)
            or not math.isfinite(steady)
            or not 0.0 <= steady <= 1.0
        ):
            raise ValueError("inrush_exp steady_ratio 应在 [0, 1] 之间")
        return {
            "model_mode": "coupled_diffusion",
            "waveform": "inrush_exp",
            "duration_ms": float(dur),
            "tau_ms": float(tau),
            "steady_ratio": float(steady),
            "initial_c": float(initial_c),
            "rise_limit_k": float(rise_limit_k),
            "assume_nominal_copper": bool(config.get("assume_nominal_copper", False)),
        }

    if waveform == "piecewise":
        raw_segs = config.get("segments")
        if not isinstance(raw_segs, (list, tuple)) or not raw_segs or len(raw_segs) > 40:
            raise ValueError("piecewise segments 需为 1–40 项的非空列表")
        cleaned_segs: list[tuple[float, float]] = []
        tot_ms = 0.0
        for idx, item in enumerate(raw_segs):
            if not isinstance(item, dict):
                raise ValueError(f"segments[{idx}] 必须是包含 duration_ms 与 current_ratio 的对象")
            d_i = item.get("duration_ms")
            r_i = item.get("current_ratio")
            if type(d_i) not in (int, float) or not math.isfinite(d_i) or d_i <= 0.0:
                raise ValueError(f"segments[{idx}].duration_ms 必须为正有限数")
            if (
                type(r_i) not in (int, float)
                or not math.isfinite(r_i)
                or not 0.0 <= r_i <= 1.0
            ):
                raise ValueError(f"segments[{idx}].current_ratio 应在 [0, 1] 之间")
            cleaned_segs.append((float(d_i), float(r_i)))
            tot_ms += float(d_i)
        if not 0.1 <= tot_ms <= 1000.0:
            raise ValueError("piecewise 总时长应在 0.1–1000 ms 之间")
        return {
            "model_mode": "coupled_diffusion",
            "waveform": "piecewise",
            "duration_ms": float(tot_ms),
            "total_duration_ms": float(tot_ms),
            "segments": tuple(cleaned_segs),
            "initial_c": float(initial_c),
            "rise_limit_k": float(rise_limit_k),
            "assume_nominal_copper": bool(config.get("assume_nominal_copper", False)),
        }

    # pulse_train
    for k in ("period_ms", "duty_cycle", "pulse_count"):
        if k not in config:
            raise ValueError("pulse_train 需要 period_ms、duty_cycle 和 pulse_count")
    period_ms = config["period_ms"]
    duty_cycle = config["duty_cycle"]
    pulse_count = config["pulse_count"]
    if (
        type(period_ms) not in (int, float)
        or not math.isfinite(period_ms)
        or not 0.1 <= period_ms <= 1000.0
    ):
        raise ValueError("period_ms 应在 0.1–1000 ms 之间")
    if (
        type(duty_cycle) not in (int, float)
        or not math.isfinite(duty_cycle)
        or not 0.0 < duty_cycle <= 1.0
    ):
        raise ValueError("duty_cycle 应在 (0, 1] 之间")
    if type(pulse_count) is not int or not 1 <= pulse_count <= 200:
        raise ValueError("pulse_count 应为 1–200 的整数")
    total_ms = float(period_ms) * int(pulse_count)
    if not 0.1 <= total_ms <= 1000.0:
        raise ValueError("脉冲串总时长 period_ms * pulse_count 应在 0.1–1000 ms 之间")
    on_ms = float(period_ms) * float(duty_cycle)
    if "duration_ms" in config and config["duration_ms"] is not None:
        dur = config["duration_ms"]
        if type(dur) not in (int, float) or not math.isfinite(dur) or dur <= 0.0:
            raise ValueError("duration_ms 必须为正有限数")
        if not (
            math.isclose(dur, total_ms, rel_tol=1e-4)
            or math.isclose(dur, on_ms, rel_tol=1e-4)
        ):
            raise ValueError("pulse_train 中 duration_ms 应等于总时长或单脉宽")
        eff_dur = float(dur)
    else:
        eff_dur = total_ms
    return {
        "model_mode": "coupled_diffusion",
        "waveform": "pulse_train",
        "duration_ms": eff_dur,
        "total_duration_ms": total_ms,
        "period_ms": float(period_ms),
        "duty_cycle": float(duty_cycle),
        "pulse_count": int(pulse_count),
        "initial_c": float(initial_c),
        "rise_limit_k": float(rise_limit_k),
        "assume_nominal_copper": bool(config.get("assume_nominal_copper", False)),
    }


def _copper_enthalpy_j_per_m3(temp_c: np.ndarray | float, ref_c: float) -> np.ndarray | float:
    """Exact integral of rho_cp_cu(T) from ref_c to temp_c in J/m^3."""
    dt = temp_c - ref_c
    return CU_RHO_CP_20C * (
        dt + 0.5 * CU_RHO_CP_ALPHA * ((temp_c - 20.0) ** 2 - (ref_c - 20.0) ** 2)
    )


def _make_fr4_column_grid(thickness_m: float, n_cells: int = 16, *, one_sided: bool) -> np.ndarray:
    if one_sided:
        r = 1.45
        d0 = thickness_m * (r - 1.0) / (r**n_cells - 1.0)
        return np.array([d0 * (r**i) for i in range(n_cells)], dtype=np.float64)
    half = n_cells // 2
    r = 1.45
    d0 = (0.5 * thickness_m) * (r - 1.0) / (r**half - 1.0)
    h_dz = np.array([d0 * (r**i) for i in range(half)], dtype=np.float64)
    return np.concatenate([h_dz, h_dz[::-1]])


def _fr4_schur_operator(
    dz: np.ndarray,
    k_z: float,
    rho_cp: float,
    dt_s: float,
    *,
    one_sided: bool,
    h_bot: float = 0.0,
):
    m = len(dz)
    if k_z <= 1e-11:
        return {
            "active": False,
            "a00": 0.0,
            "a01": 0.0,
            "a11": 0.0,
            "phi_top": np.zeros(m, dtype=np.float64),
            "phi_bot": np.zeros(m, dtype=np.float64),
            "hist_mat": np.zeros((m, m), dtype=np.float64),
            "c": np.zeros(m, dtype=np.float64),
            "g_top": 0.0,
            "g_bot": 0.0,
        }
    c = rho_cp * dz
    g_mid = k_z / (0.5 * (dz[:-1] + dz[1:]))
    g_top = k_z / (0.5 * dz[0])
    if one_sided:
        g_bot = 0.0 if h_bot <= 0.0 else 1.0 / (0.5 * dz[-1] / k_z + 1.0 / h_bot)
    else:
        g_bot = k_z / (0.5 * dz[-1])
    mat = np.zeros((m, m), dtype=np.float64)
    for i in range(m):
        mat[i, i] = c[i] / dt_s
        if i > 0:
            mat[i, i] += g_mid[i - 1]
            mat[i, i - 1] -= g_mid[i - 1]
        if i < m - 1:
            mat[i, i] += g_mid[i]
            mat[i, i + 1] -= g_mid[i]
    mat[0, 0] += g_top
    mat[-1, -1] += g_bot
    mat_inv = np.linalg.inv(mat)
    phi_top = mat_inv[:, 0] * g_top
    if one_sided:
        phi_bot = np.zeros(m, dtype=np.float64)
        a01 = 0.0
        a11 = 0.0
    else:
        phi_bot = mat_inv[:, -1] * g_bot
        a01 = -g_top * float(phi_bot[0])
        a11 = g_bot * (1.0 - float(phi_bot[-1]))
    a00 = g_top * (1.0 - float(phi_top[0]))
    hist_mat = (c / dt_s)[:, None] * mat_inv.T
    return {
        "active": True,
        "a00": float(a00),
        "a01": float(a01),
        "a11": float(a11),
        "phi_top": phi_top,
        "phi_bot": phi_bot,
        "hist_mat": hist_mat,
        "c": c,
        "g_top": float(g_top),
        "g_bot": float(g_bot),
    }


def _step_via_barrel_1d_radial(
    vias_state: list[dict],
    current_by_via: list[float],
    dt_s: float,
    *,
    initial_c: float,
    k_fr4_xy: float,
    rho_cp_fr4: float,
    include_diffusion: bool,
):
    """Advance 1D cylindrical radial FR-4 + copper barrel model for all vias over dt_s."""
    for st, i_seg in zip(vias_state, current_by_via, strict=True):
        a_b = st["a_barrel"]
        r_b = st["r_b"]
        n_r = st["n_r"]
        u_b = st["u_barrel"]
        t_mid = min(max(initial_c + u_b, CU_MIN_TEMP_C), COUPLED_LIMIT_C)
        rho_cu = copper_resistivity(t_mid, strict_domain=False)
        q_gen = (i_seg * i_seg * rho_cu / a_b) if i_seg != 0.0 else 0.0
        c_b = copper_volumetric_heat_capacity(t_mid, strict_domain=False) * a_b

        # Adiabatic envelope (parallel integration without radial cooling)
        u_ad = st["u_adiab"]
        t_ad = min(max(initial_c + u_ad, CU_MIN_TEMP_C), COUPLED_LIMIT_C)
        rho_ad = copper_resistivity(t_ad, strict_domain=False)
        c_ad = copper_volumetric_heat_capacity(t_ad, strict_domain=False) * a_b
        q_ad = (i_seg * i_seg * rho_ad / a_b) if i_seg != 0.0 else 0.0
        # 2-step midpoint on adiabatic envelope
        u_ad_mid = u_ad + 0.5 * dt_s * q_ad / c_ad
        t_ad_mid = min(max(initial_c + u_ad_mid, CU_MIN_TEMP_C), COUPLED_LIMIT_C)
        rho_ad2 = copper_resistivity(t_ad_mid, strict_domain=False)
        c_ad2 = copper_volumetric_heat_capacity(t_ad_mid, strict_domain=False) * a_b
        q_ad2 = (i_seg * i_seg * rho_ad2 / a_b) if i_seg != 0.0 else 0.0
        u_ad_new = u_ad + dt_s * q_ad2 / c_ad2
        st["u_adiab"] = u_ad_new
        st["peak_adiab"] = max(st["peak_adiab"], u_ad_new)

        if not include_diffusion or k_fr4_xy <= 1e-11:
            u_new = u_ad_new
            st["u_barrel"] = u_new
            st["peak_rise_k"] = max(st["peak_rise_k"], u_new)
            continue

        # 1D radial cylindrical FVM: node 0 is copper barrel, nodes 1..n_r are FR-4 rings
        centers = st["r_centers"]
        areas = st["ring_areas"]
        c_rings = rho_cp_fr4 * areas
        g_rad = np.empty(n_r, dtype=np.float64)
        g_rad[0] = (2.0 * math.pi * k_fr4_xy) / math.log(centers[0] / r_b)
        g_rad[1:] = (2.0 * math.pi * k_fr4_xy) / np.log(centers[1:] / centers[:-1])

        n_tot = 1 + n_r
        mat = np.zeros((n_tot, n_tot), dtype=np.float64)
        rhs = np.zeros(n_tot, dtype=np.float64)
        mat[0, 0] = c_b / dt_s + g_rad[0]
        mat[0, 1] = -g_rad[0]
        rhs[0] = (c_b / dt_s) * u_b + q_gen
        t_fr4 = st["u_fr4"]
        for m in range(n_r):
            idx = m + 1
            mat[idx, idx] = c_rings[m] / dt_s + g_rad[m]
            mat[idx, idx - 1] = -g_rad[m]
            if m < n_r - 1:
                mat[idx, idx] += g_rad[m + 1]
                mat[idx, idx + 1] = -g_rad[m + 1]
            rhs[idx] = (c_rings[m] / dt_s) * t_fr4[m]
        sol = np.linalg.solve(mat, rhs)
        # 1 midpoint correction for rho(T_mid)
        u_mid = 0.5 * (u_b + float(sol[0]))
        t_mid2 = min(max(initial_c + u_mid, CU_MIN_TEMP_C), COUPLED_LIMIT_C)
        rho2 = copper_resistivity(t_mid2, strict_domain=False)
        c_b2 = copper_volumetric_heat_capacity(t_mid2, strict_domain=False) * a_b
        q2 = (i_seg * i_seg * rho2 / a_b) if i_seg != 0.0 else 0.0
        mat[0, 0] = c_b2 / dt_s + g_rad[0]
        rhs[0] = (c_b2 / dt_s) * u_b + q2
        sol = np.linalg.solve(mat, rhs)
        st["u_barrel"] = float(sol[0])
        st["u_fr4"] = sol[1:]
        st["peak_rise_k"] = max(st["peak_rise_k"], float(sol[0]))


def _init_via_barrel_states(dc_vias, total_duration_s: float, k_fr4_xy: float, rho_cp_fr4: float):
    alpha_fr4 = max(k_fr4_xy, 1e-12) / rho_cp_fr4
    diff_len = max(6.0 * math.sqrt(alpha_fr4 * total_duration_s), 0.2e-3)
    n_r = 20
    states = []
    for v in dc_vias:
        r_b = 0.5 * mm_to_m(v.drill_mm)
        a_b = via_barrel_area_m2(mm_to_m(v.drill_mm), v.plating_m)
        r_max = r_b + diff_len
        edges = np.geomspace(r_b, r_max, n_r + 1)
        centers = np.sqrt(edges[:-1] * edges[1:])
        ring_areas = math.pi * (edges[1:] ** 2 - edges[:-1] ** 2)
        states.append(
            {
                "via": v,
                "r_b": r_b,
                "a_barrel": a_b,
                "n_r": n_r,
                "r_edges": edges,
                "r_centers": centers,
                "ring_areas": ring_areas,
                "u_barrel": 0.0,
                "u_fr4": np.zeros(n_r, dtype=np.float64),
                "u_adiab": 0.0,
                "peak_rise_k": 0.0,
                "peak_adiab": 0.0,
            }
        )
    return states


def _build_pulse_schedule(parsed: dict):
    """Return list of (t0_s, t1_s, current_scale, n_substeps)."""
    wf = parsed["waveform"]
    if wf == "single_square":
        dur_ms = parsed["duration_ms"]
        n_sub = max(16, min(80, int(math.ceil(dur_ms / 0.5))))
        return [(0.0, dur_ms * 1e-3, 1.0, n_sub)]

    if wf == "inrush_exp":
        dur_s = parsed["duration_ms"] * 1e-3
        tau_s = parsed["tau_ms"] * 1e-3
        steady = parsed["steady_ratio"]
        n_slices = max(12, min(40, int(math.ceil(dur_s / max(tau_s * 0.25, dur_s / 32.0)))))
        dt_slice = dur_s / n_slices
        segs = []
        for k in range(n_slices):
            t0 = k * dt_slice
            t1 = (k + 1) * dt_slice
            t_mid = 0.5 * (t0 + t1)
            scale = steady + (1.0 - steady) * math.exp(-t_mid / tau_s)
            segs.append((t0, t1, float(scale), 2))
        return segs

    if wf == "piecewise":
        segs = []
        t_cur = 0.0
        raw_segs = parsed["segments"]
        min_sub = 16 if len(raw_segs) == 1 else 1
        max_sub = max(min_sub, 160 // max(len(raw_segs), 1))
        for d_ms, ratio in raw_segs:
            d_s = d_ms * 1e-3
            n_sub = max(min_sub, min(max_sub, int(math.ceil(d_ms / 0.5))))
            segs.append((t_cur, t_cur + d_s, float(ratio), n_sub))
            t_cur += d_s
        return segs

    period_s = parsed["period_ms"] * 1e-3
    duty = parsed["duty_cycle"]
    count = parsed["pulse_count"]
    on_s = period_s * duty
    off_s = period_s - on_s
    # Keep total substeps bounded for fast interactive response
    per_on = max(2, min(8, int(math.ceil((on_s * 1e3) / 0.5))))
    per_off = max(1, min(4, int(math.ceil((off_s * 1e3) / 1.0)))) if off_s > 0 else 0
    if count * (per_on + per_off) > 240:
        per_on = max(1, 160 // count)
        per_off = max(1, 80 // count) if off_s > 0 else 0
    segs = []
    for k in range(count):
        t0 = k * period_s
        segs.append((t0, t0 + on_s, 1.0, per_on))
        if off_s > 1e-12:
            segs.append((t0 + on_s, (k + 1) * period_s, 0.0, per_off))
    return segs


def _build_repair_suggestions(
    board, net, candidates, barrels, rise_limit_k, initial_c, duration_s, dx_mm
):
    suggestions = []
    for cand in candidates:
        if cand["status"] not in {"over_limit", "over_model"}:
            continue
        j = cand["j_a_mm2"]
        rise = cand["rise_k"]
        target_rise = 0.9 * rise_limit_k
        if rise is not None and rise > 0:
            mult = math.sqrt(rise / target_rise)
        else:
            # Invert adiabatic_rise to find target current density
            lo, hi = 0.0, j
            for _ in range(32):
                mid = 0.5 * (lo + hi)
                r_mid = adiabatic_rise(mid, duration_s, initial_c)
                if r_mid is None or r_mid > target_rise:
                    hi = mid
                else:
                    lo = mid
            mult = j / max(lo, 1e-6)
        mult = max(mult, 1.05)
        nearest_trace = None
        best_dist = float("inf")
        px, py = cand["x_mm"], cand["y_mm"]
        for tr in board.traces:
            if tr.net != net or tr.layer != cand["layer"]:
                continue
            x1, y1 = tr.start_mm
            x2, y2 = tr.end_mm
            dx_t, dy_t = x2 - x1, y2 - y1
            l2 = dx_t * dx_t + dy_t * dy_t
            t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((px - x1) * dx_t + (py - y1) * dy_t) / l2))
            dist = math.hypot(px - (x1 + t * dx_t), py - (y1 + t * dy_t)) - 0.5 * tr.width_mm
            if dist < best_dist:
                best_dist = dist
                nearest_trace = tr
        if nearest_trace is not None and best_dist <= max(1.0, 2.0 * dx_mm):
            target_w = round(nearest_trace.width_mm * mult, 3)
            suggestions.append(
                {
                    "kind": "widen_trace",
                    "layer": cand["layer"],
                    "x_mm": round(px, 3),
                    "y_mm": round(py, 3),
                    "current_width_mm": round(nearest_trace.width_mm, 3),
                    "target_width_mm": target_w,
                    "width_multiplier": round(mult, 2),
                    "summary": (
                        f"{cand['layer']} ({px:.2f}, {py:.2f}) mm 建议将线宽从 "
                        f"{nearest_trace.width_mm:.3g} mm 加宽至 >= {target_w:.3g} mm"
                    ),
                }
            )
        else:
            suggestions.append(
                {
                    "kind": "widen_copper",
                    "layer": cand["layer"],
                    "x_mm": round(px, 3),
                    "y_mm": round(py, 3),
                    "width_multiplier": round(mult, 2),
                    "summary": (
                        f"{cand['layer']} ({px:.2f}, {py:.2f}) mm 建议局部截面积扩大至 "
                        f"{mult:.2f}x"
                    ),
                }
            )

    for b in barrels:
        b_rise = b.get("peak_rise_k")
        b_status = b.get("status")
        if b_status not in {"over_limit", "over_model"}:
            continue
        target_rise = 0.9 * rise_limit_k
        if b_rise is not None and b_rise > 0:
            n_par = max(2, int(math.ceil(math.sqrt(b_rise / target_rise))))
        else:
            n_par = 2
        via_label = b["id"] or f"({b['x_mm']:.2f},{b['y_mm']:.2f})"
        suggestions.append(
            {
                "kind": "add_parallel_vias",
                "via_id": b["id"],
                "x_mm": round(b["x_mm"], 3),
                "y_mm": round(b["y_mm"], 3),
                "current_via_count": 1,
                "recommended_total_vias": n_par,
                "additional_vias": n_par - 1,
                "summary": (
                    f"过孔 {via_label} 建议并联至 {n_par} 个同规格过孔"
                    f"（增补 {n_par - 1} 个）"
                ),
            }
        )
    return suggestions


def _run_coupled_pass(
    board,
    net,
    src,
    loads,
    layers,
    parsed,
    config,
    *,
    current_a,
    dx_mm,
    max_grid_cells,
    bounds_mm=None,
):
    initial = parsed["initial_c"]
    include_diffusion = bool(config.get("include_diffusion", True))
    include_conv = bool(config.get("include_convection", True)) and include_diffusion
    include_rad = bool(config.get("include_radiation", True)) and include_conv
    tprops = config.get("thermal_props") or {}
    if not isinstance(tprops, dict):
        raise ValueError("thermal_props 必须是字典")

    dc_model = CachedDCIRModel.from_board(
        board,
        net,
        src,
        loads,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        bounds_mm=bounds_mm,
        max_grid_cells=max_grid_cells,
        auto_coarsen=False,
        ignore_disconnected_sinks=False,
        top_n_hotspots=8,
    )
    _partition(dc_model, src + loads)
    if dc_model.n_copper < 50_000 and hasattr(dc_model, "_spd_solver"):
        dc_model._spd_solver.rtol = min(float(dc_model._spd_solver.rtol), 1e-13)
    dc0 = dc_model.solve_with_temperature(temp_c=initial)

    names = {t.name for t in loads}
    if (
        not math.isfinite(dc0.joule_power_w)
        or dc0.joule_power_w < 0
        or dc0.skipped_sinks
        or set(dc0.sink_voltages_v) != names
        or not math.isclose(dc0.total_current_a, current_a, rel_tol=1e-9)
        or not dc0.balance
        or not dc0.balance.passed
        or not 0 <= dc0.residual_norm <= RESIDUAL_LIMIT
        or not dc0.hotspots
        or not math.isfinite(dc0.peak_current_density_a_per_mm2)
        or not np.isfinite(dc0.current_density_a_per_mm2[dc0.active_mask]).all()
        or not all(math.isfinite(v) and v > 0 for v in dc0.sink_voltages_v.values())
    ):
        return None, "缺少有效电流场，或电压、端口与守恒检查未通过，请核对平台电流"

    def identity(v):
        return (v.net, v.x_mm, v.y_mm, v.start_layer, v.end_layer, v.drill_mm, v.pad_mm)

    if Counter(identity(v) for v in board.vias if v.net == net) - Counter(
        identity(v) for v in dc0.via_currents
    ) or len(dc0.via_currents) != len(dc_model.mesh.via_meta):
        return None, "电流场缺少设计过孔，不能核对分流"
    if any(
        not via.connected
        or not via.segment_currents_a
        or not all(math.isfinite(v) for v in via.segment_currents_a.values())
        for via in dc0.via_currents
    ):
        return None, "存在未连接的过孔或缺少孔段电流，请核对网络"

    # Build matching CachedThermalModel on exact DC lattice
    n_layers = dc_model.n_layers
    ny, nx = dc_model.ny, dc_model.nx
    n_grid = n_layers * ny * nx
    xs, ys = dc_model.x_coords_mm, dc_model.y_coords_mm
    fill = compute_board_thermal_copper_fill(board, dc_model.layer_names, xs, ys, dx_mm, dx_mm)
    area_frac, edge_perim = compute_board_outline_and_edge(board, xs, ys, dx_mm, dx_mm)
    z_map = copper_layer_z_mm(board, default_board_thickness_mm=1.6)

    if not include_diffusion:
        k_cu_base = 1e-12
        k_fr4_xy = 1e-12
        k_fr4_z = 0.0
        h_top = 0.0
        h_bot = 0.0
    else:
        k_init_clamped = min(max(initial, CU_MIN_TEMP_C), COUPLED_LIMIT_C)
        k_cu_base = float(
            tprops.get(
                "k_cu_w_per_mk",
                copper_thermal_conductivity(k_init_clamped, strict_domain=False),
            )
        )
        k_fr4_xy = float(tprops.get("k_fr4_xy_w_per_mk", FR4_K_XY))
        k_fr4_z = float(tprops.get("k_fr4_z_w_per_mk", FR4_K_Z))
        h_top = float(tprops.get("h_conv_top_w_per_m2k", 10.0)) if include_conv else 0.0
        h_bot = float(tprops.get("h_conv_bottom_w_per_m2k", 8.0)) if include_conv else 0.0
        if k_cu_base < 0 or k_fr4_xy < 0 or k_fr4_z < 0 or h_top < 0 or h_bot < 0:
            raise ValueError("热物性参数不能为负")

    def _build_tm(k_cu_per_layer):
        th_layers = [
            ThermalLayerSpec(
                name=name,
                copper_thickness_m=layers[name].thickness_m,
                copper_fill=fill[i],
                z_mm=z_map.get(name),
                k_cu_w_per_mk=max(float(k_cu_per_layer[i]), 1e-12),
                k_diel_xy_w_per_mk=max(k_fr4_xy, 1e-12),
                k_diel_z_w_per_mk=1e-12,
            )
            for i, name in enumerate(dc_model.layer_names)
        ]
        mats = ThermalMaterialProps(
            k_cu_w_per_mk=max(float(np.mean(k_cu_per_layer)), 1e-12),
            k_fr4_xy_w_per_mk=max(k_fr4_xy, 1e-12),
            k_fr4_z_w_per_mk=1e-12,
            h_conv_top_w_per_m2k=h_top,
            h_conv_bottom_w_per_m2k=0.0 if n_layers == 1 else h_bot,
            include_radiation=include_rad,
            emissivity=0.85 if include_rad else 0.0,
        )
        tm = CachedThermalModel.from_specs(
            layers=th_layers,
            x_coords_mm=xs,
            y_coords_mm=ys,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            thermal_vias=() if (not include_diffusion or k_cu_base <= 1e-11) else board.vias,
            ambient_temp_c=initial,
            materials=mats,
            default_board_thickness_mm=1.6,
            max_grid_cells=max_grid_cells,
            board_area_fraction=area_frac,
            edge_perimeter_m=edge_perim if include_conv else None,
        )
        tm.board_sink_diag = np.zeros(tm.n_total, dtype=np.float64)
        return tm

    k_cu_layers = [k_cu_base] * n_layers
    tm = _build_tm(k_cu_layers)
    coupling = tm.bind_rail_fragments(dc_model)
    t_cu_arr = np.array([layers[n].thickness_m for n in dc_model.layer_names], dtype=np.float64)

    # Footprint area per node (primary + secondary) for 1D vertical FR-4 columns
    cell_area_m2 = mm_to_m(dx_mm) ** 2
    a_cell = (
        area_frac.ravel() * cell_area_m2
        if area_frac is not None
        else np.full(ny * nx, cell_area_m2)
    )
    a_node = np.zeros(tm.n_total, dtype=np.float64)
    for l_i in range(n_layers):
        a_node[l_i * ny * nx : (l_i + 1) * ny * nx] = a_cell
    if len(tm.sec_all_nodes):
        sec_areas = tm.node_vol_cu_m3[tm.sec_all_nodes] / t_cu_arr[tm.sec_all_layers]
        a_node[tm.sec_all_nodes] = sec_areas
        prim_flat = tm.sec_all_layers * (ny * nx) + tm.sec_all_cells
        np.subtract.at(a_node, prim_flat, sec_areas)
        np.maximum(a_node[:n_grid], 0.0, out=a_node[:n_grid])

    # Build 1D vertical FR-4 column groups
    n_fr4_z = 16
    col_groups = []
    if k_fr4_z > 1e-11:
        if n_layers == 1:
            t_diel = max(mm_to_m(1.6) - t_cu_arr[0], 1e-5)
            dz = _make_fr4_column_grid(t_diel, n_cells=n_fr4_z, one_sided=True)
            top_nodes = np.flatnonzero(a_node > 0.0)
            col_groups.append(
                {
                    "dz": dz,
                    "one_sided": True,
                    "top_nodes": top_nodes,
                    "bot_nodes": None,
                    "areas": a_node[top_nodes],
                    "t_fr4": np.zeros((len(top_nodes), n_fr4_z), dtype=np.float64),
                }
            )
        else:
            foil_parts = getattr(tm, "_foil_parts", {})
            for g in range(n_layers - 1):
                dz_m = max(mm_to_m(abs(tm.layer_z_mm[g + 1] - tm.layer_z_mm[g])), 1e-5)
                t_diel = max(dz_m - 0.5 * (t_cu_arr[g] + t_cu_arr[g + 1]), 1e-6)
                dz = _make_fr4_column_grid(t_diel, n_cells=n_fr4_z, one_sided=False)

                # Index secondary fragments per cell on layers g and g+1 with polygons & areas.
                by_cell_g: dict[int, list[tuple[int, object, float]]] = {}
                by_cell_g1: dict[int, list[tuple[int, object, float]]] = {}
                for l_idx, target_map in ((g, by_cell_g), (g + 1, by_cell_g1)):
                    if l_idx in foil_parts:
                        s_cells, s_polys, _, start_idx = foil_parts[l_idx]
                        for k_i, (c_idx, poly) in enumerate(zip(s_cells, s_polys, strict=True)):
                            sn = int(start_idx + k_i)
                            sa = float(a_node[sn])
                            if sa > 0.0:
                                target_map.setdefault(int(c_idx), []).append((sn, poly, sa))
                    elif len(tm.sec_all_nodes):
                        mask_l = tm.sec_all_layers == l_idx
                        for sn, sc in zip(
                            tm.sec_all_nodes[mask_l], tm.sec_all_cells[mask_l], strict=True
                        ):
                            sa = float(a_node[sn])
                            if sa > 0.0:
                                target_map.setdefault(int(sc), []).append((int(sn), None, sa))

                prim_area = a_cell.copy()
                top_extra: list[int] = []
                bot_extra: list[int] = []
                area_extra: list[float] = []

                all_sec_cells = sorted(set(by_cell_g) | set(by_cell_g1))
                for c_idx in all_sec_cells:
                    cell_total = float(a_cell[c_idx])
                    if cell_total <= 0.0:
                        continue
                    prim_g_node = g * ny * nx + c_idx
                    prim_g1_node = (g + 1) * ny * nx + c_idx
                    fg = by_cell_g.get(c_idx, ())
                    fg1 = by_cell_g1.get(c_idx, ())
                    if fg and not fg1:
                        used = 0.0
                        for sn, _, sa in fg:
                            take = min(sa, max(0.0, cell_total - used))
                            if take > 1e-18:
                                top_extra.append(sn)
                                bot_extra.append(prim_g1_node)
                                area_extra.append(take)
                                used += take
                        prim_area[c_idx] = max(0.0, cell_total - used)
                    elif fg1 and not fg:
                        used = 0.0
                        for sn1, _, sa1 in fg1:
                            take = min(sa1, max(0.0, cell_total - used))
                            if take > 1e-18:
                                top_extra.append(prim_g_node)
                                bot_extra.append(sn1)
                                area_extra.append(take)
                                used += take
                        prim_area[c_idx] = max(0.0, cell_total - used)
                    else:
                        # Both layers have secondary cut-cell fragments in cell c_idx:
                        # partition cell_total into disjoint (sec_g, sec_{g+1}),
                        # (sec_g, prim_{g+1}), (prim_g, sec_{g+1}), and (prim_g, prim_{g+1})
                        # columns using exact polygon overlap.
                        rem_g = [sa for _, _, sa in fg]
                        rem_g1 = [sa1 for _, _, sa1 in fg1]
                        scale_cell = cell_total / cell_area_m2
                        ov_used = 0.0
                        for i_f, (sn, poly_g, _) in enumerate(fg):
                            for j_f, (sn1, poly_g1, _) in enumerate(fg1):
                                if poly_g is not None and poly_g1 is not None:
                                    ov = float(shapely.area(shapely.intersection(poly_g, poly_g1)))
                                    ov *= 1e-6 * scale_cell
                                else:
                                    ov = 0.0
                                take = min(
                                    ov,
                                    rem_g[i_f],
                                    rem_g1[j_f],
                                    max(0.0, cell_total - ov_used),
                                )
                                if take > 1e-18:
                                    top_extra.append(sn)
                                    bot_extra.append(sn1)
                                    area_extra.append(take)
                                    rem_g[i_f] -= take
                                    rem_g1[j_f] -= take
                                    ov_used += take
                        rem_tot = sum(rem_g) + sum(rem_g1)
                        avail_rem = max(0.0, cell_total - ov_used)
                        rem_scale = (avail_rem / rem_tot) if rem_tot > avail_rem > 0.0 else (
                            0.0 if avail_rem <= 0.0 and rem_tot > 0.0 else 1.0
                        )
                        used = ov_used
                        for (sn, _, _), rg in zip(fg, rem_g, strict=True):
                            take = rg * rem_scale
                            if take > 1e-18:
                                top_extra.append(sn)
                                bot_extra.append(prim_g1_node)
                                area_extra.append(take)
                                used += take
                        for (sn1, _, _), rg1 in zip(fg1, rem_g1, strict=True):
                            take = rg1 * rem_scale
                            if take > 1e-18:
                                top_extra.append(prim_g_node)
                                bot_extra.append(sn1)
                                area_extra.append(take)
                                used += take
                        prim_area[c_idx] = max(0.0, cell_total - used)

                prim_a = g * ny * nx + np.arange(ny * nx, dtype=np.int64)
                prim_b = (g + 1) * ny * nx + np.arange(ny * nx, dtype=np.int64)
                keep_p = prim_area > 1e-18
                top_list = [prim_a[keep_p]]
                bot_list = [prim_b[keep_p]]
                area_list = [prim_area[keep_p]]
                if top_extra:
                    top_list.append(np.asarray(top_extra, dtype=np.int64))
                    bot_list.append(np.asarray(bot_extra, dtype=np.int64))
                    area_list.append(np.asarray(area_extra, dtype=np.float64))
                top_nodes = np.concatenate(top_list)
                bot_nodes = np.concatenate(bot_list)
                areas_g = np.concatenate(area_list)
                col_groups.append(
                    {
                        "dz": dz,
                        "one_sided": False,
                        "top_nodes": top_nodes,
                        "bot_nodes": bot_nodes,
                        "areas": areas_g,
                        "t_fr4": np.zeros((len(top_nodes), n_fr4_z), dtype=np.float64),
                    }
                )

    schedule = _build_pulse_schedule(parsed)
    total_duration_s = schedule[-1][1]
    via_states = _init_via_barrel_states(dc0.via_currents, total_duration_s, k_fr4_xy, FR4_RHO_CP)

    # Identify cell coordinates for hotspot candidates
    cand_coords = []
    for hot in dc0.hotspots:
        l_i = dc_model.layer_names.index(hot.layer)
        c_i = int(np.argmin(np.abs(xs - hot.x_mm)))
        r_i = int(np.argmin(np.abs(ys - hot.y_mm)))
        cand_coords.append((l_i, r_i, c_i, hot))
    cand_peak_rise = [0.0] * len(cand_coords)
    cand_end_rise = [0.0] * len(cand_coords)

    delta_t_flat = np.zeros(tm.n_total, dtype=np.float64)
    schur_cache = {}
    curve_raw = [(0.0, 0.0, initial, dc0.joule_power_w if schedule[0][2] else 0.0)]
    e_in_j = 0.0
    e_amb_out_j = 0.0
    max_kcl_err = 0.0
    max_res_norm = float(dc0.residual_norm)
    all_conv = True
    global_peak_rise_k = 0.0
    global_peak_loc = cand_coords[0][:3] if cand_coords else (0, 0, 0)
    last_dc = dc0

    # Pre-index secondary fragments per (layer, cell) for fast peak map extraction
    sec_flat_cell = tm.sec_all_layers * (ny * nx) + tm.sec_all_cells

    for t0_s, t1_s, cur_scale, n_sub in schedule:
        is_on = cur_scale > 1.0e-12
        pwr_scale = float(cur_scale * cur_scale)
        dt_s = (t1_s - t0_s) / n_sub
        for sub_i in range(n_sub):
            t_cur_s = t0_s + (sub_i + 1) * dt_s
            prev_dt = delta_t_flat.copy()
            t_prev_all = initial + prev_dt
            t_prev_grid = t_prev_all[:n_grid].reshape((n_layers, ny, nx))

            # Update k_cu(T) in CachedThermalModel if mean layer temperature drifted > 5 K
            if include_diffusion and k_cu_base > 1e-11 and "k_cu_w_per_mk" not in tprops:
                layer_means = [float(np.mean(t_prev_grid[i])) for i in range(n_layers)]
                new_k = [
                    copper_thermal_conductivity(
                        min(max(mt, CU_MIN_TEMP_C), COUPLED_LIMIT_C),
                        strict_domain=False,
                    )
                    for mt in layer_means
                ]
                if any(abs(a - b) > 0.35 for a, b in zip(new_k, k_cu_layers, strict=True)):
                    k_cu_layers = new_k
                    tm = _build_tm(k_cu_layers)
                    coupling = tm.bind_rail_fragments(dc_model)

            # Build or fetch FR-4 Schur operator for dt_s
            dt_key = round(dt_s, 12)
            if dt_key not in schur_cache:
                schur_cache[dt_key] = [
                    _fr4_schur_operator(
                        grp["dz"],
                        k_fr4_z,
                        FR4_RHO_CP,
                        dt_s,
                        one_sided=grp["one_sided"],
                        h_bot=h_bot if grp["one_sided"] else 0.0,
                    )
                    for grp in col_groups
                ]
            ops = schur_cache[dt_key]

            # Assemble FR-4 diagonal and history RHS
            tm.board_sink_diag.fill(0.0)
            hist_rhs_full = np.zeros(tm.n_total, dtype=np.float64)
            grp_hists = []
            for grp, op in zip(col_groups, ops, strict=True):
                if not op["active"]:
                    grp_hists.append(None)
                    continue
                t_hist = grp["t_fr4"] @ op["hist_mat"]
                grp_hists.append(t_hist)
                b0 = (op["g_top"] * grp["areas"]) * t_hist[:, 0]
                np.add.at(tm.board_sink_diag, grp["top_nodes"], op["a00"] * grp["areas"])
                np.add.at(hist_rhs_full, grp["top_nodes"], b0)
                if not grp["one_sided"]:
                    b1 = (op["g_bot"] * grp["areas"]) * t_hist[:, -1]
                    np.add.at(tm.board_sink_diag, grp["bot_nodes"], op["a11"] * grp["areas"])
                    np.add.at(hist_rhs_full, grp["bot_nodes"], b1)

            # Midpoint Picard loop over rho(T_mid), C_cu(T_mid), and FR-4 off-diagonal a01
            # 2 passes for ON steps (exact midpoint rho(T) & C_cu(T)), 1 pass for OFF steps
            n_picard = 2 if is_on else 1
            if any(
                not grp["one_sided"] and abs(op["a01"]) > 1e-6
                for grp, op in zip(col_groups, ops, strict=True)
            ):
                n_picard = max(n_picard, 3)

            cur_dt = prev_dt.copy()
            th_res = None
            dc_res = None
            for _pic in range(n_picard):
                t_mid_all = initial + 0.5 * (prev_dt + cur_dt)
                t_mid_clamped = np.clip(t_mid_all, CU_MIN_TEMP_C, COUPLED_LIMIT_C)
                t_mid_grid = t_mid_clamped[:n_grid].reshape((n_layers, ny, nx))
                rho_cp_mid = CU_RHO_CP_20C * (1.0 + CU_RHO_CP_ALPHA * (t_mid_clamped - 20.0))
                cap_vec = rho_cp_mid * tm.node_vol_cu_m3
                # Keep inactive/non-copper nodes nonsingular
                c_over_dt = cap_vec / dt_s

                if is_on:
                    frag_c = (
                        t_mid_clamped[tm.sec_all_nodes]
                        if len(tm.sec_all_nodes)
                        else None
                    )
                    dc_active = coupling.at_temperature(frag_c)
                    dc_res = dc_active.solve_with_temperature(temp_c=t_mid_grid)
                    j_map = dc_res.joule_power_map_w * pwr_scale
                    frag_w = coupling.losses(dc_active, dc_res, t_mid_grid)
                    if frag_w is None:
                        frag_w = np.zeros(len(tm.sec_all_nodes), dtype=np.float64)
                    else:
                        frag_w = frag_w * pwr_scale
                else:
                    j_map = np.zeros((n_layers, ny, nx), dtype=np.float64)
                    frag_w = np.zeros(len(tm.sec_all_nodes), dtype=np.float64)

                # Add FR-4 history flux + two-sided coupling (-a01 * dT_other)
                rhs_extra_grid = hist_rhs_full[:n_grid].reshape((n_layers, ny, nx)).copy()
                rhs_extra_sec = (
                    hist_rhs_full[tm.sec_all_nodes].copy()
                    if len(tm.sec_all_nodes)
                    else np.zeros(0)
                )
                for grp, op in zip(col_groups, ops, strict=True):
                    if not op["active"] or grp["one_sided"]:
                        continue
                    a01_a = op["a01"] * grp["areas"]
                    # -a01 * u_bot added to top_nodes; -a01 * u_top added to bot_nodes
                    top_n = grp["top_nodes"]
                    bot_n = grp["bot_nodes"]
                    c_top = -a01_a * cur_dt[bot_n]
                    c_bot = -a01_a * cur_dt[top_n]
                    for nodes_arr, vals_arr in ((top_n, c_top), (bot_n, c_bot)):
                        g_mask = nodes_arr < n_grid
                        if np.any(g_mask):
                            np.add.at(rhs_extra_grid.ravel(), nodes_arr[g_mask], vals_arr[g_mask])
                        if np.any(~g_mask) and len(tm.sec_all_nodes):
                            sec_pos = np.searchsorted(tm.sec_all_nodes, nodes_arr[~g_mask])
                            np.add.at(rhs_extra_sec, sec_pos, vals_arr[~g_mask])

                # Note: solve_with_joule moves _fragment_w from primary grid to sec_all_nodes,
                # so include rhs_extra_sec inside BOTH j_map and frag_w.
                tot_j_map = j_map + rhs_extra_grid
                if len(tm.sec_all_nodes):
                    np.add.at(tot_j_map.ravel(), sec_flat_cell, rhs_extra_sec)
                    tot_frag_w = frag_w + rhs_extra_sec
                else:
                    tot_frag_w = None

                th_res = tm.solve_with_joule(
                    joule_power_map_w=tot_j_map,
                    rad_tol_c=1e-4,
                    rad_max_iter=12 if include_rad else 1,
                    top_n_hotspots=0,
                    _cap_over_dt=c_over_dt,
                    _prev_delta_t=prev_dt,
                    _initial_delta_t_full=cur_dt,
                    _fragment_w=tot_frag_w,
                )
                cur_dt = tm._last_delta_t_flat.copy()

            assert th_res is not None
            delta_t_flat = cur_dt
            if not th_res.boundary_converged:
                all_conv = False
            max_res_norm = max(max_res_norm, float(th_res.residual_norm))

            if is_on and dc_res is not None:
                last_dc = dc_res
                step_p_w = float(dc_res.joule_power_w) * pwr_scale
                e_in_j += step_p_w * dt_s
                max_res_norm = max(max_res_norm, float(dc_res.residual_norm))
                if dc_res.balance is not None:
                    i_ref = max(float(current_a), 1e-12)
                    kcl_e = (
                        max(dc_res.balance.port_imbalance_a, dc_res.balance.max_node_imbalance_a)
                        / i_ref
                    )
                    max_kcl_err = max(max_kcl_err, float(kcl_e))
                via_i = [
                    max(abs(a) for a in v.segment_currents_a.values()) * float(cur_scale)
                    for v in dc_res.via_currents
                ]
                step_power_w = step_p_w
            else:
                via_i = [0.0] * len(via_states)
                step_power_w = 0.0

            # Update 1D FR-4 columns and tally bottom ambient heat loss
            for grp, op, t_hist in zip(col_groups, ops, grp_hists, strict=True):
                if not op["active"] or t_hist is None:
                    continue
                u_top = delta_t_flat[grp["top_nodes"]][:, None]
                if grp["one_sided"]:
                    grp["t_fr4"] = t_hist + op["phi_top"][None, :] * u_top
                    if op["g_bot"] > 0.0:
                        q_bot = np.sum((op["g_bot"] * grp["areas"]) * grp["t_fr4"][:, -1])
                        e_amb_out_j += float(q_bot) * dt_s
                else:
                    u_bot = delta_t_flat[grp["bot_nodes"]][:, None]
                    grp["t_fr4"] = (
                        t_hist
                        + op["phi_top"][None, :] * u_top
                        + op["phi_bot"][None, :] * u_bot
                    )

            e_amb_out_j += float(
                th_res.face_convection_heat_w + th_res.face_radiation_heat_w + th_res.edge_heat_w
            ) * dt_s

            # Update via barrels
            if via_states:
                _step_via_barrel_1d_radial(
                    via_states,
                    via_i,
                    dt_s,
                    initial_c=initial,
                    k_fr4_xy=k_fr4_xy,
                    rho_cp_fr4=FR4_RHO_CP,
                    include_diffusion=include_diffusion,
                )

            # Track peak temperatures
            peak_map = delta_t_flat[:n_grid].reshape((n_layers, ny, nx)).copy()
            if len(tm.sec_all_nodes):
                np.maximum.at(
                    peak_map.reshape(n_layers, -1),
                    (tm.sec_all_layers, tm.sec_all_cells),
                    delta_t_flat[tm.sec_all_nodes],
                )
            step_peak_rise = float(np.max(peak_map))
            if step_peak_rise > global_peak_rise_k:
                global_peak_rise_k = step_peak_rise
                idx_max = np.unravel_index(int(np.argmax(peak_map)), peak_map.shape)
                global_peak_loc = (int(idx_max[0]), int(idx_max[1]), int(idx_max[2]))

            for idx_c, (l_i, r_i, c_i, _) in enumerate(cand_coords):
                r_val = float(peak_map[l_i, r_i, c_i])
                cand_peak_rise[idx_c] = max(cand_peak_rise[idx_c], r_val)
                cand_end_rise[idx_c] = r_val

            curve_raw.append(
                (t_cur_s * 1e3, step_peak_rise, initial + step_peak_rise, step_power_w)
            )

    # Compute exact stored energies for conservation audit
    t_end_all = initial + delta_t_flat
    e_cu_stored_j = float(
        np.sum(_copper_enthalpy_j_per_m3(t_end_all, initial) * tm.node_vol_cu_m3)
    )
    e_fr4_stored_j = 0.0
    for grp in col_groups:
        e_fr4_stored_j += float(
            np.sum((FR4_RHO_CP * grp["areas"])[:, None] * grp["t_fr4"] * grp["dz"][None, :])
        )
    e_total_accounted = e_cu_stored_j + e_fr4_stored_j + e_amb_out_j
    energy_rel_err = abs(e_in_j - e_total_accounted) / max(e_in_j, 1e-15)

    # Build candidates
    candidates = []
    for idx_c, (l_i, r_i, c_i, hot) in enumerate(cand_coords):
        j = float(last_dc.current_density_a_per_mm2[l_i, r_i, c_i])
        if not math.isfinite(j):
            j = float(hot.current_density_a_per_mm2)
        p_rise = cand_peak_rise[idx_c]
        over_model = (initial + p_rise) > COUPLED_LIMIT_C
        rise_val = None if over_model else p_rise
        end_val = None if over_model else initial + p_rise
        candidates.append(
            dict(
                layer=hot.layer,
                x_mm=hot.x_mm,
                y_mm=hot.y_mm,
                thickness_um=layers[hot.layer].thickness_m * 1e6,
                j_a_mm2=j,
                j2t_a2s_mm4=j * j * (parsed["duration_ms"] * 1e-3),
                rise_k=rise_val,
                end_c=end_val,
                final_c=None if over_model else initial + cand_end_rise[idx_c],
                status="over_model"
                if over_model
                else "over_limit"
                if rise_val >= parsed["rise_limit_k"]
                else "estimate",
            )
        )
    candidates.sort(key=lambda c: (-(1e9 if c["rise_k"] is None else c["rise_k"]), -c["j_a_mm2"]))

    # Build barrels with 1D radial rise
    barrels_all = []
    for st in via_states:
        v = st["via"]
        p_rise = st["peak_rise_k"]
        over_model = (initial + p_rise) > COUPLED_LIMIT_C
        b_rise = None if over_model else p_rise
        b_end = None if over_model else initial + p_rise
        ad_rise = None if (initial + st["peak_adiab"]) > COUPLED_LIMIT_C else st["peak_adiab"]
        peak_seg_a = max(abs(a) for a in v.segment_currents_a.values())
        j_bar = peak_seg_a / (st["a_barrel"] * 1e6)
        b_status = (
            "over_model"
            if over_model
            else "over_limit"
            if b_rise >= parsed["rise_limit_k"]
            else "estimate"
        )
        barrels_all.append(
            dict(
                id=v.via_id,
                x_mm=v.x_mm,
                y_mm=v.y_mm,
                peak_segment_a=peak_seg_a,
                j_barrel_a_mm2=j_bar,
                peak_rise_k=b_rise,
                end_c=b_end,
                adiabatic_envelope_rise_k=ad_rise,
                status=b_status,
                segments=[
                    dict(layer_a=a, layer_b=b, abs_current_a=abs(float(i)))
                    for (a, b), i in v.segment_currents_a.items()
                ],
            )
        )

    # Downsample curve cleanly to <= 65 points preserving start/end/peaks
    if len(curve_raw) > 65:
        idxs = np.unique(np.round(np.linspace(0, len(curve_raw) - 1, 65)).astype(int))
        curve_pts = [curve_raw[i] for i in idxs]
    else:
        curve_pts = curve_raw
    curve = (
        []
        if (initial + global_peak_rise_k) > COUPLED_LIMIT_C
        else [
            dict(
                time_ms=round(t_ms, 6),
                rise_k=rk,
                peak_temp_c=tc,
                joule_power_w=pw,
            )
            for t_ms, rk, tc, pw in curve_pts
        ]
    )

    audit = ConservationAudit(
        checked=True,
        passed=bool(
            all_conv
            and max_kcl_err <= 1e-6
            and energy_rel_err <= 1e-4
            and max_res_norm <= RESIDUAL_LIMIT
        ),
        kcl_rel_error=float(max_kcl_err),
        energy_rel_error=float(energy_rel_err),
        max_interior_residual=float(max_res_norm),
        tolerance=1e-4,
        notes=(
            f"Cu_stored={e_cu_stored_j:.4e}J, FR4_stored={e_fr4_stored_j:.4e}J, "
            f"Amb_out={e_amb_out_j:.4e}J, E_in={e_in_j:.4e}J",
        ),
    )

    return {
        "dc0": dc0,
        "last_dc": last_dc,
        "peak_rise_k": (
            None if (initial + global_peak_rise_k) > COUPLED_LIMIT_C else global_peak_rise_k
        ),
        "global_peak_loc": global_peak_loc,
        "candidates": candidates,
        "barrels_all": barrels_all,
        "curve": curve,
        "e_in_j": e_in_j,
        "e_cu_stored_j": e_cu_stored_j,
        "e_fr4_stored_j": e_fr4_stored_j,
        "e_amb_out_j": e_amb_out_j,
        "audit": audit,
        "grid_cells": int(dc0.copper_mask.size),
        "island_count": dc0.island_count,
        "bounds_mm": (
            float(xs[0] - 0.5 * dx_mm),
            float(ys[0] - 0.5 * dx_mm),
            float(xs[-1] + 0.5 * dx_mm),
            float(ys[-1] + 0.5 * dx_mm),
        ),
    }, None


def screen_pulse(
    board,
    net,
    config,
    *,
    current_a,
    voltage_v,
    dx_mm,
    max_grid_cells,
    source_refs,
    sink_refs,
    sink_currents=None,
    sink_weights=None,
    verify_pulse_grid: bool | None = None,
):
    """No path-current shortcuts: solve at the requested plateau and initial T."""
    parsed = _inputs(config)
    model_mode = parsed["model_mode"]
    eff_verify_grid = (
        bool(config.get("verify_pulse_grid", False))
        if verify_pulse_grid is None
        else bool(verify_pulse_grid)
    )
    if type(current_a) not in (float, int) or not 0 < current_a <= 1000:
        raise ValueError("需指定方波平台电流 (0, 1000] A")
    if type(voltage_v) not in (float, int) or not math.isfinite(voltage_v):
        raise ValueError("voltage_v 必须是有限数值")
    if type(dx_mm) not in (float, int) or not math.isfinite(dx_mm) or dx_mm <= 0:
        raise ValueError("dx_mm 必须是正有限数值")
    if type(max_grid_cells) is not int or max_grid_cells < 1:
        raise ValueError("max_grid_cells 必须是正整数")
    initial = parsed["initial_c"]
    total_ms = parsed.get("total_duration_ms", parsed["duration_ms"])
    duration = total_ms / 1000.0
    if parsed["waveform"] == "pulse_train":
        effective_on_s = duration * parsed["duty_cycle"]
    elif parsed["waveform"] in ("inrush_exp", "piecewise"):
        sched_eff = _build_pulse_schedule(parsed)
        effective_on_s = sum((t1 - t0) * (sc * sc) for t0, t1, sc, _ in sched_eff)
    else:
        effective_on_s = duration
    is_coupled = model_mode == "coupled_diffusion"
    limit_c = COUPLED_LIMIT_C if is_coupled else LIMIT_C

    report = {
        "status": "unverified",
        "net": net,
        "current_a": current_a,
        "voltage_v": voltage_v,
        "dx_mm": dx_mm,
        **config,
        "model_mode": model_mode,
        "i2t_a2s": current_a**2 * effective_on_s,
        "candidates": [],
        "curve": [],
        "spatial_convergence": "not_verified",
        "material_basis": "unverified",
        "barrels": [],
        "model_limit_c": limit_c,
        "material": dict(
            rho20_ohm_m=CU_RHO_20C, alpha_per_k=CU_ALPHA_20C, capacity_j_m3k=RHO_CP_CU_J_PER_M3K
        ),
        "assumptions": (
            "2.5D 电热耦合瞬态扩散（含铜平面导热 k_Cu(T)、FR-4 垂向热扩散、"
            "ρ(T) 动态分流及 1D 孔壁径向模型），非实测结果。"
            if is_coupled
            else "标称退火铜，初温均匀，直流分布冻结，局部绝热。仅铜箔初筛，非熔断或额定值。"
        ),
    }
    if parsed["waveform"] == "pulse_train" and "duration_ms" not in report:
        report["duration_ms"] = total_ms
    layers = {layer.name: layer for layer in board.copper_layers()}
    if not layers or len(layers) != len(board.copper_layers()) or board.stackup_preset:
        return dict(report, reason="缺少唯一的原始铜层记录，或使用了叠层预设；不能替代原板铜厚")
    accepted_copper = {"cu", "copper", "copper foil", "annealed copper", "铜", "铜箔"}
    nominal_scenario = False
    for layer in layers.values():
        rec = layer.foil_record
        if rec is None:  # Explicit, canonical BoardGeometry rather than adapter defaults.
            continue
        if not isinstance(rec, (list, tuple)) or len(rec) != 2:
            return dict(report, reason=f"{layer.name}：铜箔来源记录无效")
        raw_material, raw_t = rec
        if (
            type(raw_t) not in (float, int)
            or not math.isfinite(raw_t)
            or raw_t <= 0
            or not layer.thickness_m
            or not math.isclose(raw_t, layer.thickness_m)
        ):
            return dict(
                report, reason=f"{layer.name}：没有可核对的原设计铜厚，禁止用默认 1 oz 定量"
            )
        if raw_material is not None and not isinstance(raw_material, str):
            return dict(report, reason=f"{layer.name}：导体材料记录无效")
        raw_material = (raw_material or "").strip().lower()
        # EDA physical-layer records may use a dash instead of JSON null.
        if raw_material in {"-", "—", "n/a", "unspecified", "unknown", "未指定", "未知"}:
            raw_material = ""
        if raw_material and raw_material not in accepted_copper:
            return dict(report, reason=f"{layer.name}：原设计导体材料不是已支持的铜，不能替换为铜")
        if not raw_material:
            if not config.get("assume_nominal_copper", False):
                msg = "原文件未声明导体材料。核对制造叠层；仅假设比较可勾选标称铜试算。"
                return dict(report, reason=f"{layer.name}：{msg}")
            nominal_scenario = True
    if any(
        str(layer.material).strip().lower() not in accepted_copper
        or layer.assumed
        or not layer.thickness_m
        or not math.isfinite(layer.thickness_m)
        or layer.thickness_m <= 0
        or (layer.tcr_per_c is not None and not math.isclose(layer.tcr_per_c, CU_ALPHA_20C))
        for layer in layers.values()
    ):
        return dict(report, reason="铜材料、铜厚或温度系数未确认或不符合标称模型，请核对叠层")
    report["material_basis"] = "explicit_nominal_scenario" if nominal_scenario else "design_copper"
    if not source_refs or not sink_refs or set(source_refs) & set(sink_refs):
        raise ValueError("需要互异的供电与负载端")
    selected = set(source_refs) | set(sink_refs)
    if any(
        p.net == net
        and p.refdes in selected
        and (
            p.is_placeholder
            or not p.is_netlist_pin
            or not all(math.isfinite(v) for v in (p.x_mm, p.y_mm))
            or not all(math.isfinite(v) and v > 0 for v in (p.width_mm, p.height_mm))
        )
        for p in board.pads
    ):
        return dict(report, reason="端口含占位引脚或几何不明，请核对真实焊盘")
    if any(
        v.net == net
        and (
            not v.plating_m
            or not v.drill_mm
            or not math.isfinite(v.plating_m)
            or not math.isfinite(v.drill_mm)
            or min(v.plating_m, v.drill_mm) <= 0
        )
        for v in board.vias
    ):
        return dict(report, reason="过孔尺寸或镀厚缺失，无法可靠求解分流")
    for split in (sink_currents, sink_weights):
        if split is not None and (
            not isinstance(split, dict)
            or not all(
                isinstance(k, str) and type(v) in (int, float) and math.isfinite(v) and v >= 0
                for k, v in split.items()
            )
        ):
            raise ValueError("负载分配应为有限非负数")
    if sink_currents and sink_weights:
        raise ValueError("仅能指定一种负载分配方式")
    src, loads, _ = resolve_board_terminals(
        board,
        net,
        source_refs=source_refs,
        sink_refs=sink_refs,
        v_source=voltage_v,
        total_current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
    )
    names = {t.name for t in loads}
    if (
        len({t.name for t in src + loads}) != len(src) + len(loads)
        or {t.name.rsplit(".", 1)[0] for t in src} != set(source_refs)
        or {t.name.rsplit(".", 1)[0] for t in loads} != set(sink_refs)
        or set(sink_currents or sink_weights or {}) - (names | set(sink_refs))
        or not math.isclose(math.fsum(t.current_a for t in loads), current_a, rel_tol=1e-9)
    ):
        raise ValueError("供电和负载引脚或分流总和与方波工况不符")
    report.update(
        source_pins=[p.name for p in src],
        load_pins_a={p.name: p.current_a for p in loads},
        load_split="absolute" if sink_currents else "weights" if sink_weights else "equal_pads",
    )

    if is_coupled:
        try:
            coupled, err_msg = _run_coupled_pass(
                board,
                net,
                src,
                loads,
                layers,
                parsed,
                config,
                current_a=current_a,
                dx_mm=dx_mm,
                max_grid_cells=max_grid_cells,
            )
        except GridLimitError:
            return dict(report, reason="网格超出预算，请增大步长")
        except DisconnectedSinksError:
            return dict(report, reason="负载未完全接通，请检查铜路、过孔和端口")
        if coupled is None:
            return dict(report, reason=err_msg or "求解失败")

        spatial_conv = "not_verified"
        grid_check = None
        if eff_verify_grid:
            if coupled["grid_cells"] * 4 > max_grid_cells:
                grid_check = {
                    "status": "budget_exceeded",
                    "coarse_dx_mm": dx_mm,
                    "fine_dx_mm": 0.5 * dx_mm,
                }
            else:
                try:
                    fine, _ = _run_coupled_pass(
                        board,
                        net,
                        src,
                        loads,
                        layers,
                        parsed,
                        config,
                        current_a=current_a,
                        dx_mm=0.5 * dx_mm,
                        max_grid_cells=max_grid_cells,
                        bounds_mm=coupled["bounds_mm"],
                    )
                except (GridLimitError, DisconnectedSinksError):
                    fine = None
                if (
                    fine is not None
                    and coupled["peak_rise_k"] is not None
                    and fine["peak_rise_k"] is not None
                ):
                    r1, r2 = coupled["peak_rise_k"], fine["peak_rise_k"]
                    conv = evaluate_refinement_series(
                        [dx_mm, 0.5 * dx_mm],
                        [r1, r2],
                        expected_order=2.0,
                        abs_floor=0.5,
                    )
                    within = abs(r2 - r1) <= max(0.5, 0.05 * max(abs(r1), abs(r2)))
                    spatial_conv = "stable" if within else "unstable"
                    grid_check = {
                        "status": spatial_conv,
                        "coarse_dx_mm": float(dx_mm),
                        "fine_dx_mm": float(0.5 * dx_mm),
                        "coarse_peak_rise_k": float(r1),
                        "fine_peak_rise_k": float(r2),
                        "delta_k": float(r2 - r1),
                        "rel_diff": float(abs(r2 - r1) / max(abs(r1), abs(r2), 1e-12)),
                        "gci_rel": conv.gci_rel,
                    }
                elif fine is not None:
                    spatial_conv = "unstable"
                    grid_check = {
                        "status": "unstable",
                        "coarse_dx_mm": float(dx_mm),
                        "fine_dx_mm": float(0.5 * dx_mm),
                    }

        barrels_all = coupled["barrels_all"]
        candidates = coupled["candidates"]
        peak = coupled["peak_rise_k"]
        barrel_worst = any(b["status"] == "over_model" for b in barrels_all)
        barrel_over = any(b["status"] == "over_limit" for b in barrels_all)
        if peak is None or barrel_worst:
            status = "over_model"
        elif peak >= parsed["rise_limit_k"] or barrel_over:
            status = "over_limit"
        else:
            status = "estimate"

        reasons = {
            "over_model": f"高风险，超出 {COUPLED_LIMIT_C:g} °C 模型范围，不定量",
            "over_limit": "耦合扩散估算温升（铜箔或过孔）达到或超过设定值",
            "estimate": "耦合扩散估算温升低于设定值，未经实测验证",
        }
        suggestions = _build_repair_suggestions(
            board,
            net,
            candidates,
            barrels_all,
            parsed["rise_limit_k"],
            initial,
            effective_on_s,
            dx_mm,
        )
        advice = (
            "；".join(s["summary"] for s in suggestions[:4])
            if suggestions
            else "当前脉冲温升在设定裕度内，可细化网格复核热点梯度与过孔分流。"
        )
        audit = coupled["audit"]
        prov = PhysicsProvenance(
            model_basis="numerical",
            governing_equation="2.5D_Coupled_ElectroThermal_Diffusion_FVM",
            material_basis="user_override" if nominal_scenario else "design_verified",
            validity_bounds=(
                "coupled_25d_copper_conduction_fr4_vertical_diffusion",
                "dynamic_rho_T_redistribution_iec60028",
                "1d_cylindrical_radial_via_barrel_estimate",
            ),
            failure_conditions=(
                "copper_temperature_above_250C",
                "disconnected_ports_or_mesh_budget_exceeded",
                "energy_or_kcl_conservation_failure",
            ),
            confidence_level=(
                "verified"
                if spatial_conv == "stable" and audit.passed
                else ("screen_only" if audit.passed else "unverified")
            ),
            conservation=audit,
        ).to_dict()

        prefix = "标称铜假设试算，非实板材料验证：" if nominal_scenario else ""
        out = dict(
            report,
            status=status,
            reason=prefix + reasons[status],
            barrel_count=len(barrels_all),
            barrel_status="estimated_1d_radial" if barrels_all else "none",
            barrels=sorted(barrels_all, key=lambda b: -b["peak_segment_a"])[:8],
            residual=coupled["dc0"].residual_norm,
            grid_cells=coupled["grid_cells"],
            island_count=coupled["island_count"],
            initial_loss_w=coupled["dc0"].joule_power_w,
            final_loss_w=coupled["last_dc"].joule_power_w,
            spatial_convergence=spatial_conv,
            peak_rise_k=peak,
            curve=coupled["curve"],
            candidates=candidates,
            repair_suggestions=suggestions,
            advice=advice,
            energy_audit={
                "input_j": coupled["e_in_j"],
                "cu_stored_j": coupled["e_cu_stored_j"],
                "fr4_stored_j": coupled["e_fr4_stored_j"],
                "ambient_out_j": coupled["e_amb_out_j"],
                "energy_rel_error": audit.energy_rel_error,
                "kcl_rel_error": audit.kcl_rel_error,
            },
            provenance=prov,
        )
        if grid_check is not None:
            out["spatial_grid_check"] = grid_check
        return out

    # Default adiabatic_screen path (strictly backward compatible)
    try:
        model = CachedDCIRModel.from_board(
            board,
            net,
            src,
            loads,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            max_grid_cells=max_grid_cells,
            auto_coarsen=False,
            ignore_disconnected_sinks=False,
            top_n_hotspots=8,
        )
        _partition(model, src + loads)
        dc = model.solve_with_temperature(temp_c=initial)
    except GridLimitError:
        return dict(report, reason="网格超出预算，请增大步长")
    except DisconnectedSinksError:
        return dict(report, reason="负载未完全接通，请检查铜路、过孔和端口")
    if (
        not math.isfinite(dc.joule_power_w)
        or dc.joule_power_w < 0
        or dc.skipped_sinks
        or set(dc.sink_voltages_v) != names
        or not math.isclose(dc.total_current_a, current_a, rel_tol=1e-9)
        or not dc.balance
        or not dc.balance.passed
        or not 0 <= dc.residual_norm <= RESIDUAL_LIMIT
        or not dc.hotspots
        or not math.isfinite(dc.peak_current_density_a_per_mm2)
        or not math.isclose(
            dc.hotspots[0].current_density_a_per_mm2,
            dc.peak_current_density_a_per_mm2,
            abs_tol=1e-6,
        )
        or any(
            not math.isclose(layers[name].thickness_m, t)
            for name, t in zip(dc.layer_names, dc.layer_thicknesses_m, strict=True)
        )
        or not np.isfinite(dc.current_density_a_per_mm2[dc.active_mask]).all()
        or not all(math.isfinite(v) and v > 0 for v in dc.sink_voltages_v.values())
    ):
        return dict(report, reason="缺少有效电流场，或电压、端口与守恒检查未通过，请核对平台电流")

    def identity(v):
        return (v.net, v.x_mm, v.y_mm, v.start_layer, v.end_layer, v.drill_mm, v.pad_mm)

    if Counter(identity(v) for v in board.vias if v.net == net) - Counter(
        identity(v) for v in dc.via_currents
    ) or len(dc.via_currents) != len(model.mesh.via_meta):
        return dict(report, reason="电流场缺少设计过孔，不能核对分流")
    remaining = Counter(identity(v) for v in board.vias if v.net == net)
    for v, m in zip(dc.via_currents, model.mesh.via_meta, strict=True):
        key = identity(v)
        if remaining[key] > 0:
            remaining[key] -= 1
        elif not m.via.is_tht_pad or not any(
            p.net == net
            and p.plated
            and not p.is_placeholder
            and p.drill_mm > 0
            and math.isclose(p.x_mm, v.x_mm, abs_tol=1e-8)
            and math.isclose(p.y_mm, v.y_mm, abs_tol=1e-8)
            and math.isclose(p.drill_mm, v.drill_mm, abs_tol=1e-8)
            for p in board.pads
        ):
            return dict(report, reason="孔段不能匹配实孔或有明确钻孔的通孔焊盘，不能核对分流")

        expected = {(dc.layer_names[s.l_a], dc.layer_names[s.l_b]) for s in m.segments}
        if (
            identity(v) != identity(m.via)
            or not expected
            or set(v.segment_currents_a) != expected
            or any(
                not len(nodes) or not np.all(model.active_copper_flags[nodes])
                for seg in m.segments
                for nodes in (seg.u_cells, seg.v_cells)
            )
        ):
            return dict(report, reason="孔段身份或连通证据不完整")
    if any(
        not via.connected
        or not via.segment_currents_a
        or not all(math.isfinite(v) for v in via.segment_currents_a.values())
        for via in dc.via_currents
    ):
        return dict(report, reason="存在未连接的过孔或缺少孔段电流，请核对网络")
    barrels = [
        dict(
            id=v.via_id,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            peak_segment_a=max(abs(a) for a in v.segment_currents_a.values()),
            segments=[
                dict(layer_a=a, layer_b=b, abs_current_a=abs(float(i)))
                for (a, b), i in v.segment_currents_a.items()
            ],
        )
        for v in dc.via_currents
    ]
    report.update(
        barrel_count=len(barrels),
        barrel_status="unverified" if barrels else "none",
        barrels=sorted(barrels, key=lambda b: -b["peak_segment_a"])[:8],
        residual=dc.residual_norm,
        grid_cells=int(dc.copper_mask.size),
        island_count=dc.island_count,
        initial_loss_w=dc.joule_power_w,
    )
    candidates = []
    for hot in dc.hotspots:
        j = hot.current_density_a_per_mm2
        rise = adiabatic_rise(j, duration, initial)
        candidates.append(
            dict(
                layer=hot.layer,
                x_mm=hot.x_mm,
                y_mm=hot.y_mm,
                thickness_um=layers[hot.layer].thickness_m * 1e6,
                j_a_mm2=j,
                j2t_a2s_mm4=j * j * duration,
                rise_k=rise,
                end_c=None if rise is None else initial + rise,
                status="over_model"
                if rise is None
                else "over_limit"
                if rise >= config["rise_limit_k"]
                else "estimate",
            )
        )
    peak = adiabatic_rise(dc.peak_current_density_a_per_mm2, duration, initial)
    status = (
        "over_model"
        if peak is None
        else "over_limit"
        if peak >= config["rise_limit_k"]
        else "estimate"
    )
    reasons = {
        "over_model": "高风险，超出 100 °C 模型范围，不定量",
        "over_limit": "铜箔估算温升达到或超过设定值",
        "estimate": "铜箔估算温升低于设定值，未验证实际温度",
    }
    i_ref = max(float(current_a), 1e-12)
    p_ref = max(float(dc.joule_power_w), 1e-12)
    kcl_rel = max(dc.balance.port_imbalance_a, dc.balance.max_node_imbalance_a) / i_ref
    energy_rel = max(dc.balance.work_error_w, dc.balance.power_map_error_w) / p_ref
    audit = ConservationAudit(
        checked=True,
        passed=bool(dc.balance.passed and dc.residual_norm <= RESIDUAL_LIMIT),
        kcl_rel_error=float(kcl_rel),
        energy_rel_error=float(energy_rel),
        max_interior_residual=float(dc.residual_norm),
        tolerance=1e-6,
    )
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="0D_Adiabatic_Copper_Joule_ODE_Frozen_2.5D_DC",
        material_basis="user_override" if nominal_scenario else "design_verified",
        validity_bounds=(
            "single_square_adiabatic_20_to_100C",
            "frozen_initial_dc_current_distribution",
        ),
        failure_conditions=(
            "copper_temperature_above_100C",
            "long_pulse_with_significant_diffusion_or_redistribution",
        ),
        confidence_level="screen_only",
        conservation=audit,
    ).to_dict()
    return dict(
        report,
        status=status,
        reason=("标称铜假设试算，非实板材料验证：" if nominal_scenario else "") + reasons[status],
        # Do not plot or extrapolate a trajectory beyond the support of the material model.
        curve=[]
        if peak is None
        else [
            dict(
                time_ms=config["duration_ms"] * k / 8,
                rise_k=0.0
                if k == 0
                else adiabatic_rise(dc.peak_current_density_a_per_mm2, duration * k / 8, initial),
            )
            for k in range(9)
        ],
        candidates=candidates,
        advice="核对峰值附近铜颈，试加宽或增厚并细化网格复算。换层处核对孔壁镀厚与分流。",
        provenance=prov,
    )
