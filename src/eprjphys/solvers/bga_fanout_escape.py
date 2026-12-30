"""BGA escape routing channel capacity, layer-count estimator, and HDI trade-off planner.

Computes exact tracks-per-channel capacity, ring-by-ring perimeter escape counts for
standard dog-bone through-hole vs HDI microvia-in-pad fanouts, and recommends minimum
signal layer count with explicit manufacturing feasibility diagnostics.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.solvers.multiphysics_core import PhysicsProvenance, validate_positive_finite


@dataclass(frozen=True, slots=True)
class BgaEscapeSpec:
    """Geometric and design-rule specification for a BGA escape fanout study."""

    rows: int = 16
    cols: int = 16
    pitch_mm: float = 0.80
    pad_mm: float = 0.40
    trace_width_mm: float = 0.10
    clearance_mm: float = 0.10
    dogbone_via_pad_mm: float = 0.45
    dogbone_via_drill_mm: float = 0.20
    # Fraction of interior balls assigned to power/GND (escape vertically, not laterally).
    pwr_gnd_ratio: float = 0.25
    # Optional unpopulated central array rows x cols (0 = full matrix).
    depop_rows: int = 0
    depop_cols: int = 0
    # HDI stacked microvia capability
    hdi_microvia_pad_mm: float = 0.25
    hdi_microvia_drill_mm: float = 0.10

    def __post_init__(self) -> None:
        if (
            type(self.rows) is not int
            or type(self.cols) is not int
            or self.rows < 2
            or self.cols < 2
        ):
            raise ValueError("rows and cols must be integers >= 2")
        for name in (
            "pitch_mm", "pad_mm", "trace_width_mm", "clearance_mm",
            "dogbone_via_pad_mm", "dogbone_via_drill_mm",
            "hdi_microvia_pad_mm", "hdi_microvia_drill_mm",
        ):
            validate_positive_finite(float(getattr(self, name)), name)
        if self.pad_mm >= self.pitch_mm:
            raise ValueError("pad_mm must be < pitch_mm")
        if not (0.0 <= self.pwr_gnd_ratio < 1.0):
            raise ValueError("pwr_gnd_ratio must be in [0, 1)")
        if self.depop_rows < 0 or self.depop_cols < 0:
            raise ValueError("depop_rows and depop_cols must be >= 0")
        if self.depop_rows >= self.rows or self.depop_cols >= self.cols:
            raise ValueError("depop dimensions must be strictly smaller than array size")


def _ring_ball_count(rows: int, cols: int, ring_idx: int) -> int:
    """Exact number of balls on rectangular ring ``ring_idx`` (0 = outermost)."""
    r = rows - 2 * ring_idx
    c = cols - 2 * ring_idx
    if r <= 0 or c <= 0:
        return 0
    if r == 1:
        return c
    if c == 1:
        return r
    return 2 * r + 2 * c - 4


def evaluate_bga_escape(spec: BgaEscapeSpec) -> dict[str, Any]:
    """Evaluate exact channel capacity and minimum signal layers for dog-bone vs HDI."""
    # Exact tracks per channel between adjacent SMD ball pads (top layer).
    gap_pad_mm = spec.pitch_mm - spec.pad_mm
    tracks_per_pad_channel = max(
        0,
        int(
            math.floor((gap_pad_mm - spec.clearance_mm) / (spec.trace_width_mm + spec.clearance_mm))
        ),
    )
    # Inner-layer tracks per channel between adjacent through-hole via pads.
    gap_via_mm = spec.pitch_mm - spec.dogbone_via_pad_mm
    tracks_per_via_channel = (
        max(
            0,
            int(
                math.floor(
                    (gap_via_mm - spec.clearance_mm) / (spec.trace_width_mm + spec.clearance_mm)
                )
            ),
        )
        if gap_via_mm > 0.0
        else 0
    )

    # Check dog-bone diagonal pitch feasibility: center-to-center via-to-pad clearance.
    diag_dist_mm = 0.5 * math.sqrt(2.0) * spec.pitch_mm
    dogbone_gap_mm = diag_dist_mm - 0.5 * (spec.pad_mm + spec.dogbone_via_pad_mm)
    dogbone_feasible = dogbone_gap_mm >= spec.clearance_mm - 1.0e-12

    # HDI via-in-pad feasibility (microvia fits cleanly inside ball pad).
    hdi_vip_feasible = spec.hdi_microvia_pad_mm <= spec.pad_mm + 1.0e-12

    total_balls = spec.rows * spec.cols - spec.depop_rows * spec.depop_cols
    outer_ring_balls = _ring_ball_count(spec.rows, spec.cols, 0)
    interior_balls = max(0, total_balls - outer_ring_balls)
    signal_interior_balls = int(math.ceil(interior_balls * (1.0 - spec.pwr_gnd_ratio)))
    signal_total_balls = outer_ring_balls + signal_interior_balls

    # Top layer escapes outer ring + tracks_per_pad_channel across all 4 perimeter sides.
    side_gaps = 2 * (spec.cols - 1) + 2 * (spec.rows - 1)
    top_escape_std = outer_ring_balls + side_gaps * tracks_per_pad_channel
    inner_escape_std = side_gaps * (1 + tracks_per_via_channel)

    remaining_std = max(0, signal_total_balls - top_escape_std)
    extra_layers_std = (
        math.ceil(remaining_std / max(inner_escape_std, 1)) if remaining_std > 0 else 0
    )
    min_signal_layers_std = 1 + extra_layers_std

    # HDI microvia-in-pad uses smaller via pad -> wider inner channels.
    gap_hdi_mm = spec.pitch_mm - spec.hdi_microvia_pad_mm
    tracks_per_hdi_channel = max(
        0,
        int(
            math.floor((gap_hdi_mm - spec.clearance_mm) / (spec.trace_width_mm + spec.clearance_mm))
        ),
    )
    inner_escape_hdi = side_gaps * (1 + tracks_per_hdi_channel)
    top_escape_hdi = outer_ring_balls + side_gaps * tracks_per_pad_channel
    remaining_hdi = max(0, signal_total_balls - top_escape_hdi)
    extra_layers_hdi = (
        math.ceil(remaining_hdi / max(inner_escape_hdi, 1)) if remaining_hdi > 0 else 0
    )
    min_signal_layers_hdi = 1 + extra_layers_hdi

    # Recommended stackup layer count (even, including reference planes).
    rec_pcb_layers_std = max(
        2, 2 * math.ceil(min_signal_layers_std / 2) + (2 if min_signal_layers_std >= 3 else 0)
    )
    rec_pcb_layers_hdi = max(
        2, 2 * math.ceil(min_signal_layers_hdi / 2) + (2 if min_signal_layers_hdi >= 3 else 0)
    )

    n_rings = (min(spec.rows, spec.cols) + 1) // 2
    rings = [
        {"ring_index": r_i, "ball_count": _ring_ball_count(spec.rows, spec.cols, r_i)}
        for r_i in range(n_rings)
    ]

    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="BGA_Channel_Pitch_Clearance_Capacity_and_Ring_Escape",
        material_basis="user_override",
        validity_bounds=(
            f"{spec.rows}x{spec.cols} pitch={spec.pitch_mm} mm, w={spec.trace_width_mm} mm, "
            f"s={spec.clearance_mm} mm",
            f"dogbone_feasible={dogbone_feasible}, hdi_vip_feasible={hdi_vip_feasible}",
        ),
        failure_conditions=(
            "Severe pin-swap restrictions or differential-pair coupling rules reduce channel count",
            "Assumes uniform perimeter escape in all four cardinal directions",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "analytical",
        "confidence_level": "screen_only",
        "total_balls": total_balls,
        "signal_balls_est": signal_total_balls,
        "outer_ring_balls": outer_ring_balls,
        "tracks_per_pad_channel": tracks_per_pad_channel,
        "tracks_per_via_channel": tracks_per_via_channel,
        "tracks_per_hdi_channel": tracks_per_hdi_channel,
        "dogbone_gap_mm": float(dogbone_gap_mm),
        "dogbone_feasible": bool(dogbone_feasible),
        "hdi_vip_feasible": bool(hdi_vip_feasible),
        "min_signal_layers_standard": min_signal_layers_std,
        "min_signal_layers_hdi": min_signal_layers_hdi,
        "recommended_pcb_layers_standard": rec_pcb_layers_std,
        "recommended_pcb_layers_hdi": rec_pcb_layers_hdi,
        "hdi_layer_savings": max(0, rec_pcb_layers_std - rec_pcb_layers_hdi),
        "rings": rings,
        "provenance": provenance,
    }


__all__ = ["BgaEscapeSpec", "evaluate_bga_escape"]
