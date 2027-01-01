"""Shared DC field contracts, hot-spot extraction and opt-in multiscale controls."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np


class DisconnectedSinksError(ValueError):
    """Current terminals have no path to a voltage source in the copper graph."""


@dataclass(frozen=True, slots=True)
class TerminalSpec:
    """Voltage source (Dirichlet) or current sink (Neumann) boundary terminal."""

    name: str
    layer: str
    region: Any
    voltage_v: float | None = None
    current_a: float | None = None


@dataclass(frozen=True, slots=True)
class ViaCurrentResult:
    """Solved vertical current and Joule dissipation for a single via."""

    via_id: str
    net: str
    x_mm: float
    y_mm: float
    start_layer: str
    end_layer: str
    drill_mm: float
    pad_mm: float
    plating_m: float
    barrel_length_m: float
    resistance_ohm: float
    current_a: float
    joule_power_w: float
    connected: bool = True
    segment_currents_a: dict[tuple[str, str], float] = field(default_factory=dict)
    # Barrel heat stays in joule_power_w; radial sheet losses are accounted separately.
    contact_power_w: float = 0.0

    @property
    def abs_current_a(self) -> float:
        return abs(self.current_a)


@dataclass(frozen=True, slots=True)
class CurrentHotspot:
    """Ranked local current-density bottleneck hotspot."""

    rank: int
    layer: str
    x_mm: float
    y_mm: float
    current_density_a_per_mm2: float
    voltage_v: float
    ir_drop_mv: float
    local_joule_w_per_mm2: float


@dataclass(frozen=True, slots=True)
class DcBalance:
    """Independent KCL, terminal work and power-map checks in physical units."""

    max_node_imbalance_a: float
    port_imbalance_a: float
    work_error_w: float
    power_map_error_w: float
    passed: bool


@dataclass(slots=True)
class DcIr25DResult:
    """Full 2.5D multi-layer DC IR-Drop solution."""

    layer_names: tuple[str, ...]
    layer_thicknesses_m: tuple[float, ...]
    layer_z_mm: tuple[float, ...]
    x_coords_mm: np.ndarray
    y_coords_mm: np.ndarray
    dx_mm: float
    dy_mm: float
    copper_mask: np.ndarray
    active_mask: np.ndarray
    voltage_v: np.ndarray
    current_density_a_per_mm2: np.ndarray
    joule_power_map_w: np.ndarray
    max_ir_drop_v: float
    sink_avg_ir_drop_v: float
    effective_resistance_ohm: float
    total_current_a: float
    source_current_a: float
    joule_power_w: float
    peak_current_density_a_per_mm2: float
    active_cell_count: int
    island_count: int
    island_cell_count: int
    via_currents: list[ViaCurrentResult]
    hotspots: list[CurrentHotspot]
    solver_used: str
    residual_norm: float
    reference_voltage_v: float
    skipped_sinks: tuple[str, ...] = ()
    sink_voltages_v: dict[str, float] = field(default_factory=dict)
    component_ir_drops_mv: dict[str, float] = field(default_factory=dict)
    roi_refinement: Any = None
    # Per-cell in-plane conductance factor (1.0 = full copper cell). Width-true trace scaling
    # stores the trace's copper width / cell size here; edge conductance between two cells is
    # `sigma * t * harmonic_mean(scale_a, scale_b)` (times dy/dx for x edges).
    conductance_scale: np.ndarray | None = None

    balance: DcBalance | None = None
    # Voltage of every copper node (cut-cell pieces included), same sign as voltage_v.
    node_voltage_v: np.ndarray | None = None
    contact_calibration: dict[str, Any] | None = None
    # Fragment share of the heat raster, excluding barrel heat outside copper.
    node_joule_power_w: np.ndarray | None = None
    # Signed 2D in-plane current density components in A/mm^2, aligned with board (x, y).
    current_density_x_a_per_mm2: np.ndarray | None = None
    current_density_y_a_per_mm2: np.ndarray | None = None

    @property
    def Jx(self) -> np.ndarray | None:  # noqa: N802
        return self.current_density_x_a_per_mm2

    @property
    def Jy(self) -> np.ndarray | None:  # noqa: N802
        return self.current_density_y_a_per_mm2

    def layer_voltage(self, layer: str) -> np.ndarray:
        return self.voltage_v[self.layer_names.index(layer)]

    def layer_current_density(self, layer: str) -> np.ndarray:
        return self.current_density_a_per_mm2[self.layer_names.index(layer)]


def _extract_top_hotspots(
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    j_mag: np.ndarray,
    voltage_v: np.ndarray,
    joule_map_w: np.ndarray,
    v_ref: float,
    top_n: int,
    min_separation_mm: float,
) -> list[CurrentHotspot]:
    """Extract Top-N spatially separated current-density bottleneck hotspots."""
    if top_n <= 0:
        return []
    valid = np.isfinite(j_mag) & (j_mag > 0.0)
    if not np.any(valid):
        return []

    coords = np.argwhere(valid)
    vals = j_mag[valid]
    order = np.lexsort((coords[:, 2], coords[:, 1], coords[:, 0], -np.round(vals, 6)))
    cell_area_mm2 = dx_mm * dy_mm
    sep_sq = min_separation_mm * min_separation_mm

    hotspots: list[CurrentHotspot] = []
    selected: list[tuple[int, float, float]] = []

    for pos in order:
        l_idx, r, c = int(coords[pos, 0]), int(coords[pos, 1]), int(coords[pos, 2])
        x_val = float(x_coords_mm[c])
        y_val = float(y_coords_mm[r])

        too_close = False
        for sl, sx, sy in selected:
            if sl == l_idx and ((x_val - sx) ** 2 + (y_val - sy) ** 2) < sep_sq:
                too_close = True
                break
        if too_close:
            continue

        v_here = float(voltage_v[l_idx, r, c])
        hotspots.append(
            CurrentHotspot(
                rank=len(hotspots) + 1,
                layer=layer_names[l_idx],
                x_mm=x_val,
                y_mm=y_val,
                current_density_a_per_mm2=float(j_mag[l_idx, r, c]),
                voltage_v=v_here,
                ir_drop_mv=float((v_ref - v_here) * 1.0e3),
                local_joule_w_per_mm2=float(joule_map_w[l_idx, r, c] / cell_area_mm2),
            )
        )
        selected.append((l_idx, x_val, y_val))
        if len(hotspots) >= top_n:
            break

    return hotspots


RoiBcMode = Literal["flux_matched", "dirichlet", "schur"]


@dataclass(frozen=True, slots=True)
class RoiBox:
    """Axis-aligned 2D region of interest in board coordinates (mm)."""

    xmin_mm: float
    ymin_mm: float
    xmax_mm: float
    ymax_mm: float
    reason: str = "hotspot"
    coarse_peak_j_a_per_mm2: float = 0.0
    hotspot_layer: str = ""

    @property
    def width_mm(self) -> float:
        return self.xmax_mm - self.xmin_mm

    @property
    def height_mm(self) -> float:
        return self.ymax_mm - self.ymin_mm


@dataclass(slots=True)
class RoiSubmodelResult:
    """Refined local 2.5D FVM solution for a single hotspot ROI."""

    roi_index: int
    roi_box: RoiBox
    dx_fine_mm: float
    dy_fine_mm: float
    coarse_peak_j_a_per_mm2: float
    fine_peak_j_a_per_mm2: float
    coarse_roi_drop_mv: float
    fine_roi_drop_mv: float
    delta_v_correction_mv: float
    fine_joule_power_w: float
    coarse_joule_power_w: float
    bc_mode: str
    fine_result: DcIr25DResult
    hotspots: list[CurrentHotspot]
    interface_currents_a: tuple[float, ...] = ()
    interface_voltages_v: tuple[float, ...] = ()
    fem_3d_result: DcFem3DResult | None = None

    @property
    def refinement_reasons(self) -> tuple[str, ...]:
        """Local changes are resolution indicators, not certified global error bounds."""
        reasons = []
        if not np.isfinite(self.fine_result.residual_norm) or self.fine_result.residual_norm > 1e-8:
            reasons.append("linear_residual")
        for name, a, b, rel, absolute in (
            ("drop_mv", self.coarse_roi_drop_mv, self.fine_roi_drop_mv, 0.05, 0.01),
            ("peak_j", self.coarse_peak_j_a_per_mm2, self.fine_peak_j_a_per_mm2, 0.1, 0.01),
            ("loss_w", self.coarse_joule_power_w, self.fine_joule_power_w, 0.05, 1e-9),
        ):
            if not (
                math.isfinite(a)
                and math.isfinite(b)
                and math.isclose(a, b, rel_tol=rel, abs_tol=absolute)
            ):
                reasons.append(name)
        return tuple(reasons)

    def to_summary_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "roi_index": self.roi_index,
            "refine_again": bool(self.refinement_reasons),
            "refinement_reasons": list(self.refinement_reasons),
            "bounds_mm": [
                round(self.roi_box.xmin_mm, 3),
                round(self.roi_box.ymin_mm, 3),
                round(self.roi_box.xmax_mm, 3),
                round(self.roi_box.ymax_mm, 3),
            ],
            "reason": self.roi_box.reason,
            "hotspot_layer": self.roi_box.hotspot_layer,
            "dx_fine_mm": round(self.dx_fine_mm, 4),
            "coarse_peak_j_a_per_mm2": round(self.coarse_peak_j_a_per_mm2, 3),
            "fine_peak_j_a_per_mm2": round(self.fine_peak_j_a_per_mm2, 3),
            "coarse_roi_drop_mv": round(self.coarse_roi_drop_mv, 3),
            "fine_roi_drop_mv": round(self.fine_roi_drop_mv, 3),
            "delta_v_correction_mv": round(self.delta_v_correction_mv, 3),
            "bc_mode": self.bc_mode,
        }
        if self.fem_3d_result is not None:
            out["fem_3d"] = self.fem_3d_result.to_summary_dict()
        return out


@dataclass(slots=True)
class RoiRefinedIrResult:
    """Two-level coarse + ROI-refined 2.5D DC IR-Drop result."""

    coarse_result: DcIr25DResult
    rois: list[RoiSubmodelResult]
    coarse_max_ir_drop_mv: float
    refined_max_ir_drop_mv: float
    total_delta_v_correction_mv: float
    coarse_peak_j_a_per_mm2: float
    refined_peak_j_a_per_mm2: float
    dx_coarse_mm: float
    dx_fine_mm: float
    unresolved_indices: tuple[int, ...] = ()
    # With Schur coupling, full output fields are distinct from the original coarse state.
    coupled_result: DcIr25DResult | None = None
    interface_size: int = 0
    interface_residual_a: float = 0.0
    probe_count: int = 0
    # (row, column, absolute first-order change in load drop, V), descending.
    dual_indicators: tuple[tuple[int, int, float], ...] = ()

    def to_summary_dict(self) -> dict[str, Any]:
        out = {
            "roi_count": len(self.rois),
            "unresolved_indices": list(self.unresolved_indices),
            "dx_coarse_mm": round(self.dx_coarse_mm, 4),
            "dx_fine_mm": round(self.dx_fine_mm, 4),
            "coarse_max_ir_drop_mv": round(self.coarse_max_ir_drop_mv, 3),
            "refined_max_ir_drop_mv": round(self.refined_max_ir_drop_mv, 3),
            "total_delta_v_correction_mv": round(self.total_delta_v_correction_mv, 3),
            "coarse_peak_j_a_per_mm2": round(self.coarse_peak_j_a_per_mm2, 3),
            "refined_peak_j_a_per_mm2": round(self.refined_peak_j_a_per_mm2, 3),
            "rois": [r.to_summary_dict() for r in self.rois],
        }
        if self.coupled_result is not None:
            dc = self.coupled_result
            max_eta = max((p[2] for p in self.dual_indicators), default=0.0)
            out.update(
                bc_mode="schur",
                interface_size=self.interface_size,
                interface_residual_a=self.interface_residual_a,
                interface_residual_pa=self.interface_residual_a * 1e12,
                probe_count=self.probe_count,
                max_eta_v=max_eta,
                max_eta_uv=1e6 * max_eta,
                coarse_sink_drop_mv=1e3 * self.coarse_result.sink_avg_ir_drop_v,
                coupled_sink_drop_mv=1e3 * dc.sink_avg_ir_drop_v,
                coupled_power_w=dc.joule_power_w,
                coarse_power_w=self.coarse_result.joule_power_w,
                max_via_delta_a=max(
                    (
                        abs(a.current_a - b.current_a)
                        for a, b in zip(
                            self.coarse_result.via_currents, dc.via_currents, strict=True
                        )
                    ),
                    default=0.0,
                ),
                balance_passed=bool(dc.balance and dc.balance.passed),
            )
        fem_3d_rois = [r.fem_3d_result for r in self.rois if r.fem_3d_result is not None]
        if fem_3d_rois:
            out["fem_3d_roi_count"] = len(fem_3d_rois)
            out["max_vertical_drop_mv"] = round(
                max(r.vertical_voltage_drop_v for r in fem_3d_rois) * 1.0e3, 4
            )
            out["peak_j_3d_a_per_mm2"] = round(
                max(r.peak_current_density_3d_a_per_mm2 for r in fem_3d_rois), 3
            )
            out["fem_3d_balance_passed"] = all(r.balance.passed for r in fem_3d_rois)
        return out


@dataclass(frozen=True, slots=True)
class ContactCalibration:
    """DC only. A missing port radius retains the original terminal boundary conditions.

    Non-uniform or interrupted electrode supports stay on their native model and are
    reported. Set strict=True to reject such contacts rather than mix hypotheses.
    """

    vias: bool = True
    port_radius_mm: float | None = None
    strict: bool = False

    def __post_init__(self) -> None:
        r = self.port_radius_mm
        if r is not None and (not math.isfinite(r) or r <= 0):
            raise ValueError("port_radius_mm must be positive and finite.")


def dc_options(
    roi_bc_mode: str,
    calibrate_vias: bool,
    port_radius_mm: float | None,
) -> dict[str, Any]:
    """Translate front-end values once, leaving the default solver call unchanged."""
    if roi_bc_mode not in ("flux_matched", "dirichlet", "schur"):
        raise ValueError("Unknown ROI boundary mode.")
    opts: dict[str, Any] = {}
    if roi_bc_mode != "flux_matched":
        opts["roi_bc_mode"] = roi_bc_mode
    if calibrate_vias or port_radius_mm is not None:
        opts["contact_calibration"] = ContactCalibration(
            vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
        )
    return opts


@dataclass(frozen=True, slots=True)
class CoupledRoiConfig:
    """Integer nested refinement. Omit boxes to mark cells by load-drop dual flux."""

    rois: tuple[RoiBox | tuple[float, float, float, float], ...] | None = None
    factor: int = 4
    max_rois: int = 3
    max_probes: int = 64
    min_eta_v: float = 1e-12
    halo_cells: int = 0
    max_fine_cells: int = 120_000
    max_interface_dofs: int = 512

    def __post_init__(self) -> None:
        for field_name in (
            "factor",
            "max_rois",
            "max_probes",
            "max_fine_cells",
            "max_interface_dofs",
            "halo_cells",
        ):
            value = getattr(self, field_name)
            if type(value) is not int or value < (0 if field_name == "halo_cells" else 1):
                raise ValueError(f"Invalid integer budget: {field_name}.")
        if self.factor < 2:
            raise ValueError("ROI factor must be at least two.")
        if not math.isfinite(self.min_eta_v) or self.min_eta_v < 0:
            raise ValueError("min_eta_v must be nonnegative and finite.")
        if self.rois is not None:
            boxes = tuple(
                item if isinstance(item, RoiBox) else RoiBox(*item, reason="explicit")
                for item in self.rois
            )
            for b in boxes:
                if not (
                    all(map(math.isfinite, (b.xmin_mm, b.xmax_mm, b.ymin_mm, b.ymax_mm)))
                    and b.width_mm > 0
                    and b.height_mm > 0
                ):
                    raise ValueError("Invalid ROI bounds.")
            object.__setattr__(self, "rois", boxes)

    @classmethod
    def from_spacing(
        cls, dx: float, dy: float, dx_fine: float | None, dy_fine: float | None = None, **kwargs
    ) -> CoupledRoiConfig:
        factors = [2]
        for h, hf in ((dx, dx_fine), (dy, dy_fine)):
            if hf is not None:
                if not math.isfinite(hf) or not 0 < hf < h:
                    raise ValueError("Fine spacing must be positive and below coarse spacing.")
                factors.append(math.ceil(h / hf - 1e-10))
        return cls(factor=max(factors) if len(factors) > 1 else 4, **kwargs)


Roi3DBcMode = Literal["flux_matched", "dirichlet"]


@dataclass(frozen=True, slots=True)
class Roi3DConfig:
    """Configuration for local 3D volumetric DC FEM ROI submodels."""

    dx_mm: float | None = None
    dy_mm: float | None = None
    nz_copper: int = 4
    nz_via: int = 4
    max_dofs_3d: int = 50_000
    bc_mode: Roi3DBcMode = "flux_matched"
    strict_dof_limit: bool = False

    def __post_init__(self) -> None:
        for name in ("dx_mm", "dy_mm"):
            val = getattr(self, name)
            if val is not None and (not math.isfinite(val) or val <= 0.0):
                raise ValueError(f"{name} must be positive and finite.")
        for name, lo in (("nz_copper", 1), ("nz_via", 1), ("max_dofs_3d", 8)):
            val = getattr(self, name)
            if type(val) is not int or val < lo:
                raise ValueError(f"{name} must be an integer >= {lo}.")
        if self.bc_mode not in ("flux_matched", "dirichlet"):
            raise ValueError(f"Unsupported 3D ROI bc_mode: {self.bc_mode!r}")


@dataclass(slots=True)
class DcFem3DResult:
    """3D volumetric steady-state DC conduction FEM solution for a local ROI."""

    roi_box: RoiBox
    layer_names: tuple[str, ...]
    layer_thicknesses_m: tuple[float, ...]
    layer_z_mm: tuple[float, ...]
    dx_mm: float
    dy_mm: float
    nz_copper: int
    nz_via: int
    n_dofs: int
    n_elements: int
    effective_resistance_ohm: float
    max_voltage_drop_v: float
    vertical_voltage_drop_v: float
    peak_current_density_3d_a_per_mm2: float
    via_peak_current_density_3d_a_per_mm2: float
    joule_power_w: float
    total_current_a: float
    source_current_a: float
    bc_mode: str
    solver_used: str
    residual_norm: float
    balance: DcBalance
    node_coords_mm: np.ndarray
    node_voltage_v: np.ndarray
    element_centers_mm: np.ndarray
    element_j_mag_a_per_mm2: np.ndarray
    element_joule_power_w: np.ndarray

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "bounds_mm": [
                round(self.roi_box.xmin_mm, 3),
                round(self.roi_box.ymin_mm, 3),
                round(self.roi_box.xmax_mm, 3),
                round(self.roi_box.ymax_mm, 3),
            ],
            "dx_mm": round(self.dx_mm, 4),
            "dy_mm": round(self.dy_mm, 4),
            "nz_copper": self.nz_copper,
            "nz_via": self.nz_via,
            "n_dofs": self.n_dofs,
            "n_elements": self.n_elements,
            "effective_resistance_mohm": round(self.effective_resistance_ohm * 1.0e3, 4),
            "max_voltage_drop_mv": round(self.max_voltage_drop_v * 1.0e3, 4),
            "vertical_voltage_drop_mv": round(self.vertical_voltage_drop_v * 1.0e3, 4),
            "peak_current_density_3d_a_per_mm2": round(
                self.peak_current_density_3d_a_per_mm2, 3
            ),
            "via_peak_current_density_3d_a_per_mm2": round(
                self.via_peak_current_density_3d_a_per_mm2, 3
            ),
            "joule_power_w": round(self.joule_power_w, 6),
            "total_current_a": round(self.total_current_a, 6),
            "bc_mode": self.bc_mode,
            "solver_used": self.solver_used,
            "balance_passed": self.balance.passed,
        }
