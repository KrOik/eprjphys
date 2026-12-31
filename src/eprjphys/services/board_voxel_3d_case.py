"""Canonical case specification, strict validation, and net-aware 3D voxelization.

Shared across all four PCB multiphysics workflows (``steady_thermal``,
``transient_thermal``, ``dc_ir``, ``electrothermal``) and ``bundle3d``.
Provides:
- ``MultiphysicsCaseSpec`` JSON-serializable schema + SHA-256 ``case_digest``.
- ``InputValidationError`` and ``MemoryBudgetExceededError``.
- Deterministic pre-run memory budget estimation + ``low_precision_opt_in`` scaling.
- Canonical bottom-to-top copper stackup normalization (JLC EDA & KiCad).
- Strict heat-source validation & exact cell-rectangle overlap rasterization.
- Net-aware 3D copper/via rasterization with cross-net conflict isolation.
- Explicit power port validation & single-net-aware exploratory auto-port fallback.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon

from eprjphys import __version__ as _EPRJPHYS_VERSION
from eprjphys.adapters import load_board
from eprjphys.core.ir import BoardGeometry, StackupLayer

CASE_SCHEMA_VERSION = "eprjphys.multiphysics_case.v1"

VALID_WORKFLOWS: frozenset[str] = frozenset(
    {"steady_thermal", "transient_thermal", "dc_ir", "electrothermal", "bundle3d"}
)
VALID_TIME_SCHEMES: frozenset[str] = frozenset({"backward_euler", "crank_nicolson"})
VALID_WAVEFORMS: frozenset[str] = frozenset({"step", "pulse", "cooling", "piecewise"})

_TOP_LAYER_TOKENS: frozenset[str] = frozenset(
    {"toplayer", "top", "fcu", "front", "component", "comp", "l1top"}
)
_BOT_LAYER_TOKENS: frozenset[str] = frozenset(
    {"bottomlayer", "bottom", "bot", "bcu", "back", "solder"}
)
_INNER_TOKEN_RE = re.compile(r"^(?:in|inner)([0-9]+)(?:cu)?$")


class InputValidationError(ValueError):
    """Explicit engineering input validation error with a machine-readable code."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "INVALID_INPUT",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details = dict(details or {})


class MemoryBudgetExceededError(RuntimeError):
    """Raised pre-allocation when the requested 3D voxel mesh exceeds memory_budget_mb."""

    def __init__(
        self,
        message: str,
        *,
        estimated_bytes: int,
        budget_bytes: int,
        requested_grid: tuple[int, int, int],
    ) -> None:
        super().__init__(message)
        self.estimated_bytes = int(estimated_bytes)
        self.budget_bytes = int(budget_bytes)
        self.requested_grid = tuple(int(v) for v in requested_grid)


def _norm_layer_token(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.strip().lower())


def _is_finite_real(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _require_positive_finite(val: Any, name: str, *, error_code: str = "INVALID_PARAMETER") -> float:
    if not _is_finite_real(val) or float(val) <= 0.0:
        raise InputValidationError(
            f"{name} must be a finite number > 0, got {val!r}",
            error_code=error_code,
        )
    return float(val)


def _require_nonneg_finite(val: Any, name: str, *, error_code: str = "INVALID_PARAMETER") -> float:
    if not _is_finite_real(val) or float(val) < 0.0:
        raise InputValidationError(
            f"{name} must be a finite number >= 0, got {val!r}",
            error_code=error_code,
        )
    return float(val)


def _require_finite_real(val: Any, name: str, *, error_code: str = "INVALID_PARAMETER") -> float:
    if not _is_finite_real(val):
        raise InputValidationError(
            f"{name} must be a finite real number, got {val!r}",
            error_code=error_code,
        )
    return float(val)


def estimate_voxel_memory_bytes(
    nx: int,
    ny: int,
    nz: int,
    workflow: str = "steady_thermal",
    n_steps: int = 1,
    full_history: bool = False,
    *,
    include_runtime_overhead: bool = False,
) -> int:
    """Deterministically estimate peak memory bytes before grid or matrix allocation."""
    n = max(int(nx), 1) * max(int(ny), 1) * max(int(nz), 1)
    wf = str(workflow).strip().lower()
    voxel_bytes = 256 * n
    sparse_bytes = (384 if wf in {"transient_thermal", "electrothermal", "bundle3d"} else 200) * n
    solver_bytes = 64 * n
    steps = max(int(n_steps), 1)
    history_bytes = (steps * 8 * n) if full_history else (steps * 128)
    overhead = (24 * 1024 * 1024) if include_runtime_overhead else 0
    return int(voxel_bytes + sparse_bytes + solver_bytes + history_bytes + overhead)


def enforce_memory_budget(
    nx: int,
    ny: int,
    nz: int,
    *,
    workflow: str,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    n_steps: int = 1,
    full_history: bool = False,
) -> tuple[int, int, list[str]]:
    """Validate mesh dimensions against memory_budget_mb before allocating arrays."""
    if isinstance(nx, bool) or isinstance(ny, bool) or not isinstance(nx, int) or not isinstance(ny, int):
        raise InputValidationError(
            f"nx and ny must be integers >= 2, got nx={nx!r}, ny={ny!r}",
            error_code="INVALID_MESH_DIMENSIONS",
        )
    if nx < 2 or ny < 2 or nz < 2:
        raise InputValidationError(
            f"Grid dimensions must satisfy nx >= 2, ny >= 2, nz >= 2; got ({nx}, {ny}, {nz})",
            error_code="INVALID_MESH_DIMENSIONS",
        )
    budget_mb = _require_positive_finite(memory_budget_mb, "memory_budget_mb", error_code="INVALID_MEMORY_BUDGET")
    budget_bytes = int(budget_mb * 1024.0 * 1024.0)
    est = estimate_voxel_memory_bytes(
        nx, ny, nz, workflow=workflow, n_steps=n_steps, full_history=full_history
    )
    if est <= budget_bytes:
        return nx, ny, []

    if not low_precision_opt_in:
        raise MemoryBudgetExceededError(
            (
                f"Estimated voxel memory {est / (1024 * 1024):.2f} MiB for "
                f"{nx}x{ny}x{nz} ({workflow}) exceeds budget {budget_mb:.2f} MiB. "
                "Set low_precision_opt_in=True to allow aspect-preserving downscaling."
            ),
            estimated_bytes=est,
            budget_bytes=budget_bytes,
            requested_grid=(nx, ny, nz),
        )

    # Deterministically find the largest aspect-preserving (nx_eff, ny_eff) >= (4, 4)
    min_nx = min(4, nx)
    min_ny = min(4, ny)
    lo, hi = 1, max(nx, ny)
    best: tuple[int, int] | None = None
    aspect = nx / max(ny, 1)
    # Binary search scale factor s in (0, 1] over discrete candidate steps
    steps_candidates: list[tuple[int, int]] = []
    for k in range(max(nx, ny), 3, -1):
        if nx >= ny:
            cx = k
            cy = max(min_ny, int(round(k / aspect)))
        else:
            cy = k
            cx = max(min_nx, int(round(k * aspect)))
        cx = min(max(cx, min_nx), nx)
        cy = min(max(cy, min_ny), ny)
        if not steps_candidates or steps_candidates[-1] != (cx, cy):
            steps_candidates.append((cx, cy))
    if (min_nx, min_ny) not in steps_candidates:
        steps_candidates.append((min_nx, min_ny))

    for cx, cy in steps_candidates:
        c_est = estimate_voxel_memory_bytes(
            cx, cy, nz, workflow=workflow, n_steps=n_steps, full_history=full_history
        )
        if c_est <= budget_bytes:
            best = (cx, cy)
            break

    if best is None:
        min_est = estimate_voxel_memory_bytes(
            min_nx, min_ny, nz, workflow=workflow, n_steps=n_steps, full_history=full_history
        )
        raise MemoryBudgetExceededError(
            (
                f"Minimum voxel grid {min_nx}x{min_ny}x{nz} requires "
                f"{min_est / (1024 * 1024):.3f} MiB, exceeding budget {budget_mb:.3f} MiB."
            ),
            estimated_bytes=min_est,
            budget_bytes=budget_bytes,
            requested_grid=(nx, ny, nz),
        )

    return best[0], best[1], ["low_precision_opt_in_applied"]


def _compute_path_sha256(path: Path) -> str:
    h = hashlib.sha256()
    if path.is_file():
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
        return h.hexdigest()
    if path.is_dir():
        for child in sorted(p for p in path.rglob("*") if p.is_file()):
            rel = child.relative_to(path).as_posix().encode("utf-8")
            h.update(rel + b"\0")
            with child.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 16), b""):
                    h.update(chunk)
        return h.hexdigest()
    return hashlib.sha256(str(path).encode("utf-8")).hexdigest()


def _compute_board_geometry_sha256(board: Any) -> str:
    payload = {
        "name": str(getattr(board, "name", "")),
        "source_eda": str(getattr(board, "source_eda", "")),
        "stackup": [
            (str(getattr(ly, "name", "")), str(getattr(ly, "kind", "")), float(getattr(ly, "thickness_m", 0.0) or 0.0))
            for ly in (getattr(board, "stackup", None) or [])
        ],
        "nets": sorted(str(k) for k in (getattr(board, "nets", None) or {}).keys()),
        "n_polygons": len(getattr(board, "polygons", None) or []),
        "n_pours": len(getattr(board, "pours", None) or []),
        "n_traces": len(getattr(board, "traces", None) or []),
        "n_pads": len(getattr(board, "pads", None) or []),
        "n_vias": len(getattr(board, "vias", None) or []),
        "components": [
            (
                str(getattr(c, "refdes", "")),
                str(getattr(c, "layer", "")),
                round(float(getattr(c, "x_mm", 0.0) or 0.0), 6),
                round(float(getattr(c, "y_mm", 0.0) or 0.0), 6),
            )
            for c in (getattr(board, "components", None) or [])
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def resolve_board_input(
    board_or_path: str | Path | BoardGeometry,
    *,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
) -> tuple[BoardGeometry, dict[str, Any]]:
    """Load a board from disk or accept an in-memory BoardGeometry with metadata."""
    if isinstance(board_index, bool) or not isinstance(board_index, int) or board_index < 0:
        raise InputValidationError(
            f"board_index must be a non-negative integer, got {board_index!r}",
            error_code="INVALID_BOARD_INDEX",
        )

    if isinstance(board_or_path, (str, Path)):
        p = Path(board_or_path)
        if not p.exists():
            raise InputValidationError(
                f"Board file not found: {p}",
                error_code="BOARD_NOT_FOUND",
            )
        board = load_board(p)
        filename = board_filename or p.name
        digest = board_sha256 or _compute_path_sha256(p)
    elif hasattr(board_or_path, "stackup") and hasattr(board_or_path, "components"):
        board = board_or_path  # type: ignore[assignment]
        filename = board_filename or str(getattr(board, "name", "") or "in_memory_board")
        digest = board_sha256 or _compute_board_geometry_sha256(board)
    else:
        raise InputValidationError(
            f"Expected board file path or BoardGeometry, got {type(board_or_path).__name__}",
            error_code="INVALID_BOARD_INPUT",
        )

    return board, {
        "filename": str(filename),
        "file_sha256": str(digest),
        "board_index": int(board_index),
        "source_eda": str(getattr(board, "source_eda", "unknown") or "unknown"),
    }


def board_bounds_mm(board: Any) -> tuple[float, float, float, float]:
    """Return (x0, x1, y0, y1) in mm from board outline or copper geometry."""
    pts = list(board.outline.exterior_mm) if getattr(board, "outline", None) and board.outline.exterior_mm else []
    if pts:
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        return min(xs), max(xs), min(ys), max(ys)
    if hasattr(board, "bounding_box_mm"):
        bb = board.bounding_box_mm()
        if bb is not None:
            return float(bb[0]), float(bb[2]), float(bb[1]), float(bb[3])
    return 0.0, 40.0, 0.0, 30.0


def normalize_copper_stackup(
    board: Any,
) -> tuple[list[StackupLayer], float, float, float, float, float]:
    """Normalize copper stackup strictly bottom-to-top (iz=0 Bottom -> iz=nz-1 Top).

    Returns ``(cu_layers_bot_to_top, x0, y0, lx_mm, ly_mm, lz_mm)``.
    """
    x0, x1, y0, y1 = board_bounds_mm(board)
    lx_mm = max(x1 - x0, 5.0)
    ly_mm = max(y1 - y0, 5.0)
    stackup = list(getattr(board, "stackup", None) or [])
    ordered = sorted(stackup, key=lambda item: int(getattr(item, "index", 0) or 0))
    lz_mm = max(
        sum(float(getattr(ly, "thickness_m", 0.0) or 0.0) * 1e3 for ly in ordered),
        0.4,
    )
    cu_raw = [ly for ly in ordered if str(getattr(ly, "kind", "")) == "copper"]

    if len(cu_raw) >= 2:
        first_tok = _norm_layer_token(str(getattr(cu_raw[0], "name", "")))
        last_tok = _norm_layer_token(str(getattr(cu_raw[-1], "name", "")))
        if first_tok in _TOP_LAYER_TOKENS or last_tok in _BOT_LAYER_TOKENS:
            cu_bot_to_top = list(reversed(cu_raw))
        else:
            cu_bot_to_top = cu_raw
    elif len(cu_raw) == 1:
        tok = _norm_layer_token(str(getattr(cu_raw[0], "name", "")))
        if tok in _BOT_LAYER_TOKENS:
            cu_bot_to_top = [
                cu_raw[0],
                StackupLayer(name="TopLayer", index=int(getattr(cu_raw[0], "index", 1)) + 1, kind="copper", thickness_m=35e-6),
            ]
        else:
            cu_bot_to_top = [
                StackupLayer(name="BottomLayer", index=max(int(getattr(cu_raw[0], "index", 1)) - 1, 0), kind="copper", thickness_m=35e-6),
                cu_raw[0],
            ]
    else:
        cu_bot_to_top = [
            StackupLayer(name="BottomLayer", index=1, kind="copper", thickness_m=35e-6),
            StackupLayer(name="TopLayer", index=2, kind="copper", thickness_m=35e-6),
        ]

    return cu_bot_to_top, float(x0), float(y0), float(lx_mm), float(ly_mm), float(lz_mm)


def resolve_layer_index(
    layer_name: str | None,
    cu_layers: Sequence[StackupLayer],
    *,
    allow_none: bool = False,
    default_iz: int | None = None,
) -> int:
    """Resolve JLC or KiCad layer names to canonical bottom-to-top index (0..nz-1)."""
    nz = len(cu_layers)
    if layer_name is None or not str(layer_name).strip():
        if allow_none and default_iz is not None:
            return min(max(int(default_iz), 0), nz - 1)
        raise InputValidationError(
            "Copper layer name is missing or empty",
            error_code="INVALID_LAYER",
        )

    raw = str(layer_name).strip()
    exact_map: dict[str, int] = {}
    norm_map: dict[str, int] = {}
    for iz, ly in enumerate(cu_layers):
        nm = str(getattr(ly, "name", "")).strip()
        if nm:
            exact_map[nm] = iz
            norm_map[_norm_layer_token(nm)] = iz

    if raw in exact_map:
        return exact_map[raw]

    tok = _norm_layer_token(raw)
    if tok in norm_map:
        return norm_map[tok]

    if tok in _TOP_LAYER_TOKENS:
        return nz - 1
    if tok in _BOT_LAYER_TOKENS:
        return 0

    m = _INNER_TOKEN_RE.match(tok)
    if m:
        k = int(m.group(1))
        # Try matching inner layer by name prefix (e.g. Inner1_GND, Inner10_GND, In1.Cu)
        for iz, ly in enumerate(cu_layers):
            ltok = _norm_layer_token(str(getattr(ly, "name", "")))
            if ltok.startswith(f"inner{k}") or ltok.startswith(f"in{k}"):
                return iz
        # Fall back to k-th inner layer from top if valid (1 <= k <= nz - 2)
        if 1 <= k <= nz - 2:
            return (nz - 1) - k

    raise InputValidationError(
        f"Unknown or unmapped copper layer {layer_name!r}; available layers: "
        f"{[str(getattr(ly, 'name', '')) for ly in cu_layers]}",
        error_code="INVALID_LAYER",
        details={"layer": raw, "available_layers": [str(getattr(ly, "name", "")) for ly in cu_layers]},
    )


def _rasterize_polygon_mask(
    exterior_mm: Any,
    holes_mm: Any,
    xx_grid: np.ndarray,
    yy_grid: np.ndarray,
) -> np.ndarray | None:
    if not exterior_mm or len(exterior_mm) < 3:
        return None
    try:
        poly = Polygon(exterior_mm, holes=holes_mm or None)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty:
            return None
        return np.asarray(shapely.contains_xy(poly, xx_grid, yy_grid), dtype=bool)
    except Exception:
        return None


@dataclass(frozen=True)
class StackupZGeometry:
    """Physical bottom-to-top stackup Z thicknesses and copper layer centers."""

    t_cu_nom_m: np.ndarray
    t_cu_m: np.ndarray
    dz_gap_m: np.ndarray
    dz_bot_outer_m: float
    dz_top_outer_m: float
    dz_span_m: np.ndarray
    dz_diel_slice_m: np.ndarray
    z_centers_m: np.ndarray
    z_centers_mm: np.ndarray
    total_z_m: float
    copper_thickness_scale: float


def compute_stackup_z_geometry(
    board: Any,
    cu_layers: Sequence[StackupLayer],
    lz_mm: float,
    copper_thickness_scale: float = 1.0,
) -> StackupZGeometry:
    """Extract explicit bottom-to-top copper and dielectric thicknesses in meters.

    Excludes ``solder_mask`` and ``silkscreen`` from core FR-4 dielectric gaps and
    outer dielectric thicknesses. Computes fallback ``dz_gap`` from nominal 1.0x
    copper thicknesses before applying ``copper_thickness_scale`` so 2 oz sweeps
    scale copper thickness without shrinking dielectric gaps.
    """
    nz = len(cu_layers)
    t_cu_nom_m = np.array(
        [max(float(getattr(ly, "thickness_m", 35e-6) or 35e-6), 1e-9) for ly in cu_layers],
        dtype=np.float64,
    )
    t_cu_m = t_cu_nom_m * float(copper_thickness_scale)

    stackup = list(getattr(board, "stackup", None) or [])
    ordered = sorted(stackup, key=lambda item: int(getattr(item, "index", 0) or 0))
    cu_raw = [ly for ly in ordered if str(getattr(ly, "kind", "")) == "copper"]

    if len(cu_raw) >= 2 and len(cu_raw) == nz:
        first_tok = _norm_layer_token(str(getattr(cu_raw[0], "name", "")))
        last_tok = _norm_layer_token(str(getattr(cu_raw[-1], "name", "")))
        ordered_b2t = (
            list(reversed(ordered))
            if (first_tok in _TOP_LAYER_TOKENS or last_tok in _BOT_LAYER_TOKENS)
            else ordered
        )
        cu_pos = [
            idx
            for idx, ly in enumerate(ordered_b2t)
            if str(getattr(ly, "kind", "")) == "copper"
        ]
        dz_bot_outer_m = float(
            sum(
                max(float(getattr(ly, "thickness_m", 0.0) or 0.0), 0.0)
                for ly in ordered_b2t[: cu_pos[0]]
                if str(getattr(ly, "kind", "")) == "dielectric"
            )
        )
        dz_top_outer_m = float(
            sum(
                max(float(getattr(ly, "thickness_m", 0.0) or 0.0), 0.0)
                for ly in ordered_b2t[cu_pos[-1] + 1 :]
                if str(getattr(ly, "kind", "")) == "dielectric"
            )
        )
        dz_fallback = max(
            (float(lz_mm) * 1e-3 - float(np.sum(t_cu_nom_m))) / max(nz - 1, 1),
            1e-6,
        )
        raw_gaps = [
            float(
                sum(
                    max(float(getattr(ly, "thickness_m", 0.0) or 0.0), 0.0)
                    for ly in ordered_b2t[cu_pos[iz] + 1 : cu_pos[iz + 1]]
                    if str(getattr(ly, "kind", "")) == "dielectric"
                )
            )
            for iz in range(nz - 1)
        ]
        dz_gap_m = np.array(
            [max(g, 1e-6) if g > 0.0 else dz_fallback for g in raw_gaps],
            dtype=np.float64,
        )
    else:
        dz_bot_outer_m = 0.0
        dz_top_outer_m = 0.0
        dz_fallback = max(
            (float(lz_mm) * 1e-3 - float(np.sum(t_cu_nom_m))) / max(nz - 1, 1),
            1e-6,
        )
        dz_gap_m = np.full(max(nz - 1, 0), dz_fallback, dtype=np.float64)

    dz_span_m = (
        0.5 * t_cu_m[:-1] + dz_gap_m + 0.5 * t_cu_m[1:]
        if nz > 1
        else np.zeros(0, dtype=np.float64)
    )
    dz_diel_slice_m = np.zeros(nz, dtype=np.float64)
    if nz == 1:
        dz_diel_slice_m[0] = dz_bot_outer_m + dz_top_outer_m
    else:
        dz_diel_slice_m[0] = dz_bot_outer_m + 0.5 * dz_gap_m[0]
        if nz > 2:
            dz_diel_slice_m[1:-1] = 0.5 * (dz_gap_m[:-1] + dz_gap_m[1:])
        dz_diel_slice_m[-1] = 0.5 * dz_gap_m[-1] + dz_top_outer_m

    z_centers_m = np.zeros(nz, dtype=np.float64)
    z_centers_m[0] = dz_bot_outer_m + 0.5 * t_cu_m[0]
    for iz in range(nz - 1):
        z_centers_m[iz + 1] = z_centers_m[iz] + dz_span_m[iz]
    z_centers_mm = z_centers_m * 1e3
    total_z_m = float(dz_bot_outer_m + np.sum(t_cu_m) + np.sum(dz_gap_m) + dz_top_outer_m)

    return StackupZGeometry(
        t_cu_nom_m=t_cu_nom_m,
        t_cu_m=t_cu_m,
        dz_gap_m=dz_gap_m,
        dz_bot_outer_m=dz_bot_outer_m,
        dz_top_outer_m=dz_top_outer_m,
        dz_span_m=dz_span_m,
        dz_diel_slice_m=dz_diel_slice_m,
        z_centers_m=z_centers_m,
        z_centers_mm=z_centers_mm,
        total_z_m=total_z_m,
        copper_thickness_scale=float(copper_thickness_scale),
    )


def _axis_aligned_rect_bounds(exterior_mm: Any, holes_mm: Any) -> tuple[float, float, float, float] | None:
    if holes_mm or not exterior_mm:
        return None
    pts = list(exterior_mm)
    if len(pts) == 5 and abs(float(pts[0][0]) - float(pts[-1][0])) < 1e-12 and abs(float(pts[0][1]) - float(pts[-1][1])) < 1e-12:
        pts = pts[:-1]
    if len(pts) != 4:
        return None
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    ux = sorted(set(round(v, 12) for v in xs))
    uy = sorted(set(round(v, 12) for v in ys))
    if len(ux) != 2 or len(uy) != 2:
        return None
    x0_r, x1_r = min(xs), max(xs)
    y0_r, y1_r = min(ys), max(ys)
    for px, py in zip(xs, ys):
        if (abs(px - x0_r) > 1e-9 and abs(px - x1_r) > 1e-9) or (abs(py - y0_r) > 1e-9 and abs(py - y1_r) > 1e-9):
            return None
    # Verify distinct 4 corners
    corners = {(round(px, 9), round(py, 9)) for px, py in zip(xs, ys)}
    if len(corners) != 4:
        return None
    return x0_r, x1_r, y0_r, y1_r


def _clip_segment_to_box(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    xmin: float,
    xmax: float,
    ymin: float,
    ymax: float,
) -> tuple[float, float, float, float] | None:
    dx_s = bx - ax
    dy_s = by - ay
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx_s, ax - xmin),
        (dx_s, xmax - ax),
        (-dy_s, ay - ymin),
        (dy_s, ymax - ay),
    ):
        if abs(p) <= 1e-15:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    return (ax + t0 * dx_s, ay + t0 * dy_s, ax + t1 * dx_s, ay + t1 * dy_s)


@dataclass
class NetAwareVoxelMasks:
    """Net-aware 3D copper, via, fractional coverage, and cross-net conflict masks."""

    cu_mask: np.ndarray
    via_mask: np.ndarray
    via_z_link: np.ndarray
    net_grid: np.ndarray
    multi_net_conflict: np.ndarray
    conflict_nets: dict[tuple[int, int, int], set[int]]
    net_name_to_id: dict[str, int]
    id_to_net_name: dict[int, str]
    has_labeled_nets: bool
    cross_net_voxel_conflicts: int
    warnings: list[str] = field(default_factory=list)
    cu_area_frac_thermal: np.ndarray | None = None
    cu_area_frac_net: np.ndarray | None = None
    cu_area_frac_net_area: np.ndarray | None = None
    trace_dir_weight_x: np.ndarray | None = None
    trace_dir_weight_y: np.ndarray | None = None
    via_hole_area_gap: np.ndarray | None = None
    via_barrel_area_gap: np.ndarray | None = None
    via_fill_k_area_gap: np.ndarray | None = None
    via_fill_rcp_area_gap: np.ndarray | None = None
    via_z_link_net: dict[tuple[int, int, int, int], tuple[float, float]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        nz, ny, nx = self.cu_mask.shape
        if self.cu_area_frac_thermal is None:
            self.cu_area_frac_thermal = self.cu_mask.astype(np.float64)
        if self.cu_area_frac_net is None:
            self.cu_area_frac_net = np.where(self.multi_net_conflict, 0.0, self.cu_area_frac_thermal)
        if self.cu_area_frac_net_area is None:
            self.cu_area_frac_net_area = self.cu_area_frac_net.copy()
        if self.trace_dir_weight_x is None:
            self.trace_dir_weight_x = np.zeros((nz, ny, max(nx - 1, 0)), dtype=np.float64)
        if self.trace_dir_weight_y is None:
            self.trace_dir_weight_y = np.zeros((nz, max(ny - 1, 0), nx), dtype=np.float64)
        n_gaps = max(nz - 1, 1)
        if self.via_hole_area_gap is None:
            self.via_hole_area_gap = np.zeros((n_gaps, ny, nx), dtype=np.float64)
        if self.via_barrel_area_gap is None:
            self.via_barrel_area_gap = np.zeros((n_gaps, ny, nx), dtype=np.float64)
        if self.via_fill_k_area_gap is None:
            self.via_fill_k_area_gap = np.zeros((n_gaps, ny, nx), dtype=np.float64)
        if self.via_fill_rcp_area_gap is None:
            self.via_fill_rcp_area_gap = np.zeros((n_gaps, ny, nx), dtype=np.float64)


def build_net_aware_3d_masks(
    board: Any,
    cu_layers: Sequence[StackupLayer],
    x0: float,
    y0: float,
    lx_mm: float,
    ly_mm: float,
    nx: int,
    ny: int,
) -> NetAwareVoxelMasks:
    """Rasterize pours/polygons/traces/pads/vias with exact area fractions, trace paths, and via barrels."""
    nz = len(cu_layers)
    cu_mask = np.zeros((nz, ny, nx), dtype=bool)
    via_mask = np.zeros((nz, ny, nx), dtype=bool)
    via_z_link = np.zeros((max(nz - 1, 1), ny, nx), dtype=bool)
    net_grid = np.zeros((nz, ny, nx), dtype=np.int32)
    multi_net_conflict = np.zeros((nz, ny, nx), dtype=bool)
    conflict_nets: dict[tuple[int, int, int], set[int]] = {}

    # Collect deterministic sorted net names across board and primitives
    net_names: set[str] = set()
    for nm in (getattr(board, "nets", None) or {}).keys():
        s = str(nm).strip()
        if s:
            net_names.add(s)
    for grp in ("polygons", "pours", "traces", "pads", "vias"):
        for obj in getattr(board, grp, None) or []:
            s = str(getattr(obj, "net", "") or "").strip()
            if s:
                net_names.add(s)

    sorted_nets = sorted(net_names)
    net_name_to_id = {nm: idx for idx, nm in enumerate(sorted_nets, start=1)}
    id_to_net_name = {idx: nm for nm, idx in net_name_to_id.items()}
    has_labeled_nets = bool(net_name_to_id)

    dx_mm = lx_mm / nx
    dy_mm = ly_mm / ny
    cell_area = dx_mm * dy_mm
    cell_x0 = x0 + np.arange(nx, dtype=np.float64) * dx_mm
    cell_x1 = cell_x0 + dx_mm
    cell_y0 = y0 + np.arange(ny, dtype=np.float64) * dy_mm
    cell_y1 = cell_y0 + dy_mm
    cell_boxes = shapely.box(
        cell_x0[None, :], cell_y0[:, None], cell_x1[None, :], cell_y1[:, None]
    )

    th_cov = np.zeros((nz, ny, nx), dtype=bool)
    th_acc = np.zeros((nz, ny, nx), dtype=np.float64)
    th_count = np.zeros((nz, ny, nx), dtype=np.int32)
    th_first = np.empty((nz, ny, nx), dtype=object)
    th_multi: dict[tuple[int, int, int], list[Any]] = {}

    area_cov = np.zeros((nz, ny, nx), dtype=bool)
    area_acc = np.zeros((nz, ny, nx), dtype=np.float64)
    area_count = np.zeros((nz, ny, nx), dtype=np.int32)
    area_first = np.empty((nz, ny, nx), dtype=object)
    area_multi: dict[tuple[int, int, int], list[Any]] = {}

    trace_dir_weight_x = np.zeros((nz, ny, max(nx - 1, 0)), dtype=np.float64)
    trace_dir_weight_y = np.zeros((nz, max(ny - 1, 0), nx), dtype=np.float64)

    n_gaps = max(nz - 1, 1)
    via_hole_area_gap = np.zeros((n_gaps, ny, nx), dtype=np.float64)
    via_barrel_area_gap = np.zeros((n_gaps, ny, nx), dtype=np.float64)
    via_fill_k_area_gap = np.zeros((n_gaps, ny, nx), dtype=np.float64)
    via_fill_rcp_area_gap = np.zeros((n_gaps, ny, nx), dtype=np.float64)
    via_z_link_net: dict[tuple[int, int, int, int], tuple[float, float]] = {}

    def _apply_net_at_voxel(iz: int, iy: int, ix: int, nid: int) -> None:
        cu_mask[iz, iy, ix] = True
        if nid <= 0:
            return
        cur = int(net_grid[iz, iy, ix])
        if cur == 0:
            net_grid[iz, iy, ix] = nid
        elif cur != nid:
            key = (iz, iy, ix)
            s = conflict_nets.setdefault(key, set())
            if cur > 0:
                s.add(cur)
            s.add(nid)
            net_grid[iz, iy, ix] = -1
            multi_net_conflict[iz, iy, ix] = True

    def _apply_net_slice_bbox(
        iz: int, iy0: int, iy1: int, ix0: int, ix1: int, hits: np.ndarray, nid: int
    ) -> None:
        if not np.any(hits):
            return
        cu_mask[iz, iy0:iy1, ix0:ix1] |= hits
        if nid <= 0:
            return
        cur = net_grid[iz, iy0:iy1, ix0:ix1]
        empty_mask = hits & (cur == 0)
        if np.any(empty_mask):
            cur[empty_mask] = nid
        conflict_mask = hits & (cur != 0) & (cur != nid)
        if np.any(conflict_mask):
            ys_idx, xs_idx = np.nonzero(conflict_mask)
            for dy_i, dx_i in zip(ys_idx.tolist(), xs_idx.tolist()):
                iy_i = iy0 + dy_i
                ix_i = ix0 + dx_i
                prev = int(cur[dy_i, dx_i])
                key = (iz, iy_i, ix_i)
                s = conflict_nets.setdefault(key, set())
                if prev > 0:
                    s.add(prev)
                s.add(nid)
                cur[dy_i, dx_i] = -1
                multi_net_conflict[iz, iy_i, ix_i] = True

    def _accum_coverage_slice(
        iz: int,
        iy0: int,
        iy1: int,
        ix0: int,
        ix1: int,
        areas: np.ndarray,
        hits: np.ndarray,
        prim_obj: Any,
        *,
        is_area_2d: bool,
    ) -> None:
        full = hits & (areas >= (1.0 - 1e-12) * cell_area)
        partial = hits & (~full)

        # Thermal accumulation (all primitives)
        cov_sub = th_cov[iz, iy0:iy1, ix0:ix1]
        acc_sub = th_acc[iz, iy0:iy1, ix0:ix1]
        cnt_sub = th_count[iz, iy0:iy1, ix0:ix1]
        need_track = partial & (~cov_sub)
        if np.any(full):
            cov_sub[full] = True
            acc_sub[full] = cell_area
        if np.any(need_track):
            first_mask = need_track & (cnt_sub == 0)
            multi_mask = need_track & (cnt_sub >= 1)
            if np.any(first_mask):
                acc_sub[first_mask] = areas[first_mask]
                ys_f, xs_f = np.nonzero(first_mask)
                for dy_i, dx_i in zip(ys_f.tolist(), xs_f.tolist()):
                    th_first[iz, iy0 + dy_i, ix0 + dx_i] = prim_obj
            if np.any(multi_mask):
                ys_m, xs_m = np.nonzero(multi_mask)
                for dy_i, dx_i in zip(ys_m.tolist(), xs_m.tolist()):
                    iy_i, ix_i = iy0 + dy_i, ix0 + dx_i
                    key = (iz, iy_i, ix_i)
                    lst = th_multi.get(key)
                    if lst is None:
                        prev_obj = th_first[iz, iy_i, ix_i]
                        th_multi[key] = [prev_obj, prim_obj]
                        th_first[iz, iy_i, ix_i] = None
                    else:
                        lst.append(prim_obj)
            cnt_sub[need_track] += 1

        if not is_area_2d:
            return

        acov_sub = area_cov[iz, iy0:iy1, ix0:ix1]
        aacc_sub = area_acc[iz, iy0:iy1, ix0:ix1]
        acnt_sub = area_count[iz, iy0:iy1, ix0:ix1]
        aneed = partial & (~acov_sub)
        if np.any(full):
            acov_sub[full] = True
            aacc_sub[full] = cell_area
        if np.any(aneed):
            afirst = aneed & (acnt_sub == 0)
            amulti = aneed & (acnt_sub >= 1)
            if np.any(afirst):
                aacc_sub[afirst] = areas[afirst]
                ys_f, xs_f = np.nonzero(afirst)
                for dy_i, dx_i in zip(ys_f.tolist(), xs_f.tolist()):
                    area_first[iz, iy0 + dy_i, ix0 + dx_i] = prim_obj
            if np.any(amulti):
                ys_m, xs_m = np.nonzero(amulti)
                for dy_i, dx_i in zip(ys_m.tolist(), xs_m.tolist()):
                    iy_i, ix_i = iy0 + dy_i, ix0 + dx_i
                    key = (iz, iy_i, ix_i)
                    lst = area_multi.get(key)
                    if lst is None:
                        prev_obj = area_first[iz, iy_i, ix_i]
                        area_multi[key] = [prev_obj, prim_obj]
                        area_first[iz, iy_i, ix_i] = None
                    else:
                        lst.append(prim_obj)
            acnt_sub[aneed] += 1

    def _record_rect_overlap(
        iz: int,
        rx0: float,
        rx1: float,
        ry0: float,
        ry1: float,
        nid: int,
        *,
        is_area_2d: bool = True,
    ) -> None:
        cx0 = max(x0, min(rx0, rx1))
        cx1 = min(x0 + lx_mm, max(rx0, rx1))
        cy0 = max(y0, min(ry0, ry1))
        cy1 = min(y0 + ly_mm, max(ry0, ry1))
        if cx1 <= cx0 or cy1 <= cy0:
            return
        ix0 = max(0, int(math.floor((cx0 - x0) / dx_mm)))
        ix1 = min(nx, int(math.ceil((cx1 - x0) / dx_mm)))
        iy0 = max(0, int(math.floor((cy0 - y0) / dy_mm)))
        iy1 = min(ny, int(math.ceil((cy1 - y0) / dy_mm)))
        if ix1 <= ix0 or iy1 <= iy0:
            return
        ow = np.maximum(0.0, np.minimum(cell_x1[ix0:ix1], cx1) - np.maximum(cell_x0[ix0:ix1], cx0))
        oh = np.maximum(0.0, np.minimum(cell_y1[iy0:iy1], cy1) - np.maximum(cell_y0[iy0:iy1], cy0))
        areas = np.outer(oh, ow)
        hits = areas > 1e-12 * cell_area
        if not np.any(hits):
            return
        _apply_net_slice_bbox(iz, iy0, iy1, ix0, ix1, hits, nid)
        _accum_coverage_slice(
            iz, iy0, iy1, ix0, ix1, areas, hits, (cx0, cy0, cx1, cy1), is_area_2d=is_area_2d
        )

    def _record_geom_overlap(
        iz: int,
        geom: Any,
        nid: int,
        *,
        is_area_2d: bool = True,
    ) -> list[tuple[int, int]]:
        if geom is None or geom.is_empty:
            return []
        gx0, gy0, gx1, gy1 = geom.bounds
        ix0 = max(0, int(math.floor((gx0 - x0) / dx_mm)))
        ix1 = min(nx, int(math.ceil((gx1 - x0) / dx_mm)))
        iy0 = max(0, int(math.floor((gy0 - y0) / dy_mm)))
        iy1 = min(ny, int(math.ceil((gy1 - y0) / dy_mm)))
        if ix1 <= ix0 or iy1 <= iy0:
            return []
        sub_boxes = cell_boxes[iy0:iy1, ix0:ix1]
        covered = np.asarray(shapely.contains_properly(geom, sub_boxes), dtype=bool)
        if np.all(covered):
            areas = np.full(sub_boxes.shape, cell_area, dtype=np.float64)
            hits = np.ones(sub_boxes.shape, dtype=bool)
        else:
            areas = np.zeros(sub_boxes.shape, dtype=np.float64)
            areas[covered] = cell_area
            rem_mask = ~covered
            if np.any(rem_mask):
                rem_boxes = sub_boxes[rem_mask]
                inter_mask = np.asarray(shapely.intersects(geom, rem_boxes), dtype=bool)
                if np.any(inter_mask):
                    rem_areas = np.zeros(rem_boxes.shape, dtype=np.float64)
                    rem_areas[inter_mask] = np.asarray(
                        shapely.area(shapely.intersection(rem_boxes[inter_mask], geom)),
                        dtype=np.float64,
                    )
                    areas[rem_mask] = rem_areas
            hits = areas > 1e-12 * cell_area
        if not np.any(hits):
            return []
        _apply_net_slice_bbox(iz, iy0, iy1, ix0, ix1, hits, nid)
        _accum_coverage_slice(
            iz, iy0, iy1, ix0, ix1, areas, hits, geom, is_area_2d=is_area_2d
        )
        ys_h, xs_h = np.nonzero(hits)
        return [(iy0 + dy_i, ix0 + dx_i) for dy_i, dx_i in zip(ys_h.tolist(), xs_h.tolist())]

    def _trace_manhattan_dda(
        iz: int,
        ax: float,
        ay: float,
        bx: float,
        by: float,
        w_mm: float,
        nid: int,
    ) -> list[tuple[int, int]]:
        dx_s = bx - ax
        dy_s = by - ay
        seg_len = math.hypot(dx_s, dy_s)
        clipped = _clip_segment_to_box(ax, ay, bx, by, x0, x0 + lx_mm, y0, y0 + ly_mm)
        if clipped is None:
            return []
        ax_c, ay_c, bx_c, by_c = clipped
        ix0 = min(max(int((ax_c - x0) / dx_mm), 0), nx - 1)
        iy0 = min(max(int((ay_c - y0) / dy_mm), 0), ny - 1)
        ix1 = min(max(int((bx_c - x0) / dx_mm), 0), nx - 1)
        iy1 = min(max(int((by_c - y0) / dy_mm), 0), ny - 1)

        if seg_len <= 1e-12 or (ix0 == ix1 and iy0 == iy1):
            _apply_net_at_voxel(iz, iy0, ix0, nid)
            return [(iy0, ix0)]

        cos_t = abs(dx_s) / seg_len
        sin_t = abs(dy_s) / seg_len
        w_dir_m = max(float(w_mm), 0.0) * 1e-3 * (cos_t + sin_t)

        dx_c = bx_c - ax_c
        dy_c = by_c - ay_c
        sx = 1 if ix1 > ix0 else (-1 if ix1 < ix0 else 0)
        sy = 1 if iy1 > iy0 else (-1 if iy1 < iy0 else 0)

        if sx != 0 and abs(dx_c) > 1e-15:
            next_xb = x0 + (ix0 + (1 if sx > 0 else 0)) * dx_mm
            t_max_x = (next_xb - ax_c) / dx_c
            t_delta_x = dx_mm / abs(dx_c)
        else:
            t_max_x = math.inf
            t_delta_x = math.inf

        if sy != 0 and abs(dy_c) > 1e-15:
            next_yb = y0 + (iy0 + (1 if sy > 0 else 0)) * dy_mm
            t_max_y = (next_yb - ay_c) / dy_c
            t_delta_y = dy_mm / abs(dy_c)
        else:
            t_max_y = math.inf
            t_delta_y = math.inf

        ix, iy = ix0, iy0
        path_cells: list[tuple[int, int]] = [(iy, ix)]
        max_steps = abs(ix1 - ix0) + abs(iy1 - iy0) + 4
        for _ in range(max_steps):
            _apply_net_at_voxel(iz, iy, ix, nid)
            if ix == ix1 and iy == iy1:
                break
            if ix != ix1 and (iy == iy1 or t_max_x <= t_max_y + 1e-12):
                nx_next = ix + sx
                if nx > 1:
                    trace_dir_weight_x[iz, iy, min(ix, nx_next)] += w_dir_m
                ix = nx_next
                t_max_x += t_delta_x
            elif iy != iy1:
                ny_next = iy + sy
                if ny > 1:
                    trace_dir_weight_y[iz, min(iy, ny_next), ix] += w_dir_m
                iy = ny_next
                t_max_y += t_delta_y
            else:
                break
            path_cells.append((iy, ix))
        _apply_net_at_voxel(iz, iy1, ix1, nid)
        return path_cells

    def _safe_layer(layer_name: Any, default_iz: int) -> int:
        if layer_name is None or not str(layer_name).strip():
            return default_iz
        return resolve_layer_index(str(layer_name), cu_layers, allow_none=True, default_iz=default_iz)

    def _rasterize_poly_obj(obj: Any) -> None:
        ext = getattr(obj, "exterior_mm", None)
        if not ext or len(ext) < 3:
            return
        holes = getattr(obj, "holes_mm", None)
        iz = _safe_layer(getattr(obj, "layer", None), nz - 1)
        nid = net_name_to_id.get(str(getattr(obj, "net", "") or "").strip(), 0)
        rect = _axis_aligned_rect_bounds(ext, holes)
        if rect is not None:
            _record_rect_overlap(iz, rect[0], rect[1], rect[2], rect[3], nid, is_area_2d=True)
            return
        try:
            poly = Polygon(ext, holes=holes or None)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if not poly.is_empty:
                _record_geom_overlap(iz, poly, nid, is_area_2d=True)
        except Exception:
            return

    for poly in getattr(board, "polygons", None) or []:
        _rasterize_poly_obj(poly)

    for pour in getattr(board, "pours", None) or []:
        _rasterize_poly_obj(pour)

    for tr in getattr(board, "traces", None) or []:
        iz = _safe_layer(getattr(tr, "layer", None), nz - 1)
        s_pt = getattr(tr, "start_mm", None)
        e_pt = getattr(tr, "end_mm", None)
        if s_pt is None or e_pt is None:
            continue
        ax, ay = float(s_pt[0]), float(s_pt[1])
        bx, by = float(e_pt[0]), float(e_pt[1])
        if not (_is_finite_real(ax) and _is_finite_real(ay) and _is_finite_real(bx) and _is_finite_real(by)):
            continue
        nid = net_name_to_id.get(str(getattr(tr, "net", "") or "").strip(), 0)
        w_mm = max(float(getattr(tr, "width_mm", 0.0) or 0.0), 0.0)
        mid_pt = getattr(tr, "arc_mid_mm", None) if getattr(tr, "is_arc", False) else None
        if mid_pt is not None:
            mx, my = float(mid_pt[0]), float(mid_pt[1])
            pts_seq = [(ax, ay), (mx, my), (bx, by)]
            path_cells = _trace_manhattan_dda(iz, ax, ay, mx, my, w_mm, nid)
            path_cells.extend(_trace_manhattan_dda(iz, mx, my, bx, by, w_mm, nid))
        else:
            pts_seq = [(ax, ay), (bx, by)]
            path_cells = _trace_manhattan_dda(iz, ax, ay, bx, by, w_mm, nid)

        if w_mm > 0.0:
            try:
                geom_tr = LineString(pts_seq).buffer(
                    0.5 * w_mm, cap_style="round", join_style="round", quad_segs=8
                )
                ov_cells = _record_geom_overlap(iz, geom_tr, nid, is_area_2d=False)
                if ov_cells and path_cells:
                    ov_set = set(ov_cells)
                    visited_stub = set(path_cells)
                    q_stub: deque[tuple[int, int]] = deque(visited_stub)
                    seg_len = math.hypot(bx - ax, by - ay)
                    cos_t = abs(bx - ax) / seg_len if seg_len > 1e-12 else 1.0
                    sin_t = abs(by - ay) / seg_len if seg_len > 1e-12 else 0.0
                    w_stub_x_m = min(dy_mm, dy_mm * sin_t + w_mm * cos_t) * 1e-3
                    w_stub_y_m = min(dx_mm, dx_mm * cos_t + w_mm * sin_t) * 1e-3
                    while q_stub:
                        cy_s, cx_s = q_stub.popleft()
                        for dy_n, dx_n in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                            ny_n, nx_n = cy_s + dy_n, cx_s + dx_n
                            if (ny_n, nx_n) in ov_set and (ny_n, nx_n) not in visited_stub:
                                visited_stub.add((ny_n, nx_n))
                                q_stub.append((ny_n, nx_n))
                                if dy_n == 0 and nx > 1:
                                    fx = min(cx_s, nx_n)
                                    if trace_dir_weight_x[iz, cy_s, fx] == 0.0:
                                        trace_dir_weight_x[iz, cy_s, fx] = w_stub_x_m
                                elif dx_n == 0 and ny > 1:
                                    fy = min(cy_s, ny_n)
                                    if trace_dir_weight_y[iz, fy, cx_s] == 0.0:
                                        trace_dir_weight_y[iz, fy, cx_s] = w_stub_y_m
            except Exception:
                pass

    for pad in getattr(board, "pads", None) or []:
        if getattr(pad, "is_placeholder", False):
            continue
        px = getattr(pad, "x_mm", None)
        py = getattr(pad, "y_mm", None)
        if px is None or py is None or not (_is_finite_real(px) and _is_finite_real(py)):
            continue
        px_f, py_f = float(px), float(py)
        raw_layer = str(getattr(pad, "layer", "") or "").strip()
        tok_layer = _norm_layer_token(raw_layer)
        is_tht_multi = tok_layer in {"multilayer", "all"} or raw_layer == "*.Cu"
        drill_mm = float(getattr(pad, "drill_mm", 0.0) or 0.0)
        is_plated_tht = drill_mm > 0.0 and bool(getattr(pad, "plated", True))
        nid = net_name_to_id.get(str(getattr(pad, "net", "") or "").strip(), 0)
        ix = min(max(int((px_f - x0) / dx_mm), 0), nx - 1)
        iy = min(max(int((py_f - y0) / dy_mm), 0), ny - 1)

        if is_tht_multi or is_plated_tht:
            iz_list = list(range(nz))
            for iz_v in iz_list:
                _apply_net_at_voxel(iz_v, iy, ix, nid)
                via_mask[iz_v, iy, ix] = True
            if nz > 1:
                via_z_link[:, iy, ix] = True
                if is_plated_tht:
                    r_in = 0.5 * drill_mm * 1e-3
                    t_pl = float(getattr(pad, "plating_m", 20e-6) or 20e-6)
                    r_out = r_in + t_pl
                    a_barrel = math.pi * (r_out * r_out - r_in * r_in)
                    a_hole = math.pi * r_out * r_out
                    for iz_g in range(nz - 1):
                        via_hole_area_gap[iz_g, iy, ix] += a_hole
                        via_barrel_area_gap[iz_g, iy, ix] += a_barrel
                        key_vn = (iz_g, iy, ix, nid)
                        pb, pfs = via_z_link_net.get(key_vn, (0.0, 0.0))
                        via_z_link_net[key_vn] = (pb + a_barrel, pfs)
        else:
            iz_single = _safe_layer(raw_layer, nz - 1)
            iz_list = [iz_single]
            _apply_net_at_voxel(iz_single, iy, ix, nid)

        cp_polys = getattr(pad, "copper_polygons", None) or ()
        if cp_polys:
            geoms_pad = []
            for cp in cp_polys:
                ext = getattr(cp, "exterior_mm", None)
                if ext and len(ext) >= 3:
                    try:
                        p = Polygon(ext, holes=getattr(cp, "holes_mm", None) or None)
                        if not p.is_valid:
                            p = p.buffer(0)
                        if not p.is_empty:
                            geoms_pad.append(p)
                    except Exception:
                        pass
            if geoms_pad:
                g_pad = geoms_pad[0] if len(geoms_pad) == 1 else shapely.unary_union(geoms_pad)
                for iz_p in iz_list:
                    _record_geom_overlap(iz_p, g_pad, nid, is_area_2d=True)
        else:
            pw = float(getattr(pad, "width_mm", 0.0) or 0.0)
            ph = float(getattr(pad, "height_mm", 0.0) or 0.0)
            if pw > 0.0 and ph > 0.0:
                rx0_p, rx1_p = px_f - 0.5 * pw, px_f + 0.5 * pw
                ry0_p, ry1_p = py_f - 0.5 * ph, py_f + 0.5 * ph
                for iz_p in iz_list:
                    _record_rect_overlap(iz_p, rx0_p, rx1_p, ry0_p, ry1_p, nid, is_area_2d=True)

    for via in getattr(board, "vias", None) or []:
        vx = getattr(via, "x_mm", None)
        vy = getattr(via, "y_mm", None)
        if vx is None or vy is None or not (_is_finite_real(vx) and _is_finite_real(vy)):
            continue
        vx_f, vy_f = float(vx), float(vy)
        nid = net_name_to_id.get(str(getattr(via, "net", "") or "").strip(), 0)
        iz_a = _safe_layer(getattr(via, "start_layer", None), 0)
        iz_b = _safe_layer(getattr(via, "end_layer", None), nz - 1)
        iz_lo, iz_hi = min(iz_a, iz_b), max(iz_a, iz_b)
        ix = min(max(int((vx_f - x0) / dx_mm), 0), nx - 1)
        iy = min(max(int((vy_f - y0) / dy_mm), 0), ny - 1)

        for iz_v in range(iz_lo, iz_hi + 1):
            _apply_net_at_voxel(iz_v, iy, ix, nid)
            via_mask[iz_v, iy, ix] = True

        pad_mm = float(getattr(via, "pad_mm", 0.0) or 0.0)
        if pad_mm > 0.0:
            g_via_pad = Point(vx_f, vy_f).buffer(0.5 * pad_mm, quad_segs=16)
            for iz_v in range(iz_lo, iz_hi + 1):
                _record_geom_overlap(iz_v, g_via_pad, nid, is_area_2d=True)

        drill_mm = float(getattr(via, "drill_mm", 0.0) or 0.0)
        for iz_g in range(iz_lo, iz_hi):
            if iz_g < via_z_link.shape[0]:
                via_z_link[iz_g, iy, ix] = True
            if drill_mm > 0.0 and iz_g < n_gaps:
                r_in = 0.5 * drill_mm * 1e-3
                t_pl = float(getattr(via, "plating_m", 20e-6) or 20e-6)
                r_out = r_in + t_pl
                a_barrel = math.pi * (r_out * r_out - r_in * r_in)
                a_fill = math.pi * r_in * r_in
                a_hole = math.pi * r_out * r_out
                fill_k = max(float(getattr(via, "fill_k_w_per_mk", 0.0) or 0.0), 0.0)
                fill_sig = max(float(getattr(via, "fill_sigma_s_per_m", 0.0) or 0.0), 0.0)
                fill_rcp = float(getattr(via, "fill_rho_cp_j_per_m3k", 0.0) or 0.0)
                if fill_rcp == 0.0 and fill_k > 0.0:
                    fill_rcp = 2.5e6 if fill_sig > 0.0 else 1.6e6
                via_hole_area_gap[iz_g, iy, ix] += a_hole
                via_barrel_area_gap[iz_g, iy, ix] += a_barrel
                via_fill_k_area_gap[iz_g, iy, ix] += fill_k * a_fill
                via_fill_rcp_area_gap[iz_g, iy, ix] += fill_rcp * a_fill
                key_vn = (iz_g, iy, ix, nid)
                pb, pfs = via_z_link_net.get(key_vn, (0.0, 0.0))
                via_z_link_net[key_vn] = (pb + a_barrel, pfs + fill_sig * a_fill)

    # Resolve multi-primitive overlap cells via one CascadedUnion per layer
    def _to_geom(item: Any) -> Any:
        if isinstance(item, tuple):
            return shapely.box(item[0], item[1], item[2], item[3])
        return item

    if th_multi:
        th_by_z: dict[int, list[tuple[int, int, list[Any]]]] = {}
        for (iz_m, iy_m, ix_m), prims in th_multi.items():
            if not th_cov[iz_m, iy_m, ix_m]:
                th_by_z.setdefault(iz_m, []).append((iy_m, ix_m, prims))
        for iz_m, entries in th_by_z.items():
            uniq: dict[int, Any] = {}
            for _, _, prims in entries:
                for p in prims:
                    pid = (1, p) if isinstance(p, tuple) else (0, id(p))
                    if pid not in uniq:
                        uniq[pid] = _to_geom(p)
            u_z = shapely.unary_union(list(uniq.values()))
            ys_m = np.array([e[0] for e in entries], dtype=np.intp)
            xs_m = np.array([e[1] for e in entries], dtype=np.intp)
            th_acc[iz_m, ys_m, xs_m] = np.asarray(
                shapely.area(shapely.intersection(cell_boxes[ys_m, xs_m], u_z)),
                dtype=np.float64,
            )

    cu_area_frac_thermal = np.clip(th_acc / cell_area, 0.0, 1.0)
    cu_area_frac_net = np.where(multi_net_conflict, 0.0, cu_area_frac_thermal)

    # Resolve 2D-area-only multi-primitive cells (reusing thermal where no traces touched cell)
    if area_multi:
        area_by_z: dict[int, list[tuple[int, int, list[Any]]]] = {}
        for (iz_m, iy_m, ix_m), prims in area_multi.items():
            if area_cov[iz_m, iy_m, ix_m] or multi_net_conflict[iz_m, iy_m, ix_m]:
                continue
            if area_count[iz_m, iy_m, ix_m] == th_count[iz_m, iy_m, ix_m]:
                area_acc[iz_m, iy_m, ix_m] = th_acc[iz_m, iy_m, ix_m]
            else:
                area_by_z.setdefault(iz_m, []).append((iy_m, ix_m, prims))
        for iz_m, entries in area_by_z.items():
            uniq_a: dict[int, Any] = {}
            for _, _, prims in entries:
                for p in prims:
                    pid = (1, p) if isinstance(p, tuple) else (0, id(p))
                    if pid not in uniq_a:
                        uniq_a[pid] = _to_geom(p)
            u_za = shapely.unary_union(list(uniq_a.values()))
            ys_m = np.array([e[0] for e in entries], dtype=np.intp)
            xs_m = np.array([e[1] for e in entries], dtype=np.intp)
            area_acc[iz_m, ys_m, xs_m] = np.asarray(
                shapely.area(shapely.intersection(cell_boxes[ys_m, xs_m], u_za)),
                dtype=np.float64,
            )

    cu_area_frac_net_area = np.where(
        multi_net_conflict, 0.0, np.clip(area_acc / cell_area, 0.0, 1.0)
    )

    n_conflicts = int(np.sum(multi_net_conflict))
    warnings = ["coarse_grid_net_collision"] if n_conflicts > 0 else []
    return NetAwareVoxelMasks(
        cu_mask=cu_mask,
        via_mask=via_mask,
        via_z_link=via_z_link,
        net_grid=net_grid,
        multi_net_conflict=multi_net_conflict,
        conflict_nets=conflict_nets,
        net_name_to_id=net_name_to_id,
        id_to_net_name=id_to_net_name,
        has_labeled_nets=has_labeled_nets,
        cross_net_voxel_conflicts=n_conflicts,
        warnings=warnings,
        cu_area_frac_thermal=cu_area_frac_thermal,
        cu_area_frac_net=cu_area_frac_net,
        cu_area_frac_net_area=cu_area_frac_net_area,
        trace_dir_weight_x=trace_dir_weight_x,
        trace_dir_weight_y=trace_dir_weight_y,
        via_hole_area_gap=via_hole_area_gap,
        via_barrel_area_gap=via_barrel_area_gap,
        via_fill_k_area_gap=via_fill_k_area_gap,
        via_fill_rcp_area_gap=via_fill_rcp_area_gap,
        via_z_link_net=via_z_link_net,
    )


def build_thermal_voxel_conductances(
    masks: NetAwareVoxelMasks | None,
    z_geom: StackupZGeometry,
    dx: float,
    dy: float,
    *,
    ny: int | None = None,
    nx: int | None = None,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    h_top: float = 18.0,
    h_bot: float = 18.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Build exact explicit Z-stackup thermal face conductances and homogenized k_xy_eff.

    When ``masks is None``, computes pure dielectric (``phi_xy = 0, G_via = 0``)
    reference conductances on the exact same Z-stackup geometry.

    Returns ``(g_x, g_y, g_z, g_top, g_bot, k_xy_eff, t_slice)``.
    """
    nz = int(z_geom.t_cu_m.size)
    if masks is not None:
        _, ny_eff, nx_eff = masks.cu_mask.shape
        phi_th = masks.cu_area_frac_thermal
        assert phi_th is not None
    else:
        if ny is None or nx is None:
            raise ValueError("ny and nx must be provided when masks is None")
        ny_eff, nx_eff = int(ny), int(nx)
        phi_th = np.zeros((nz, ny_eff, nx_eff), dtype=np.float64)

    cell_area = float(dx) * float(dy)
    t_cu = z_geom.t_cu_m[:, None, None]
    dz_diel_slice = z_geom.dz_diel_slice_m[:, None, None]
    t_slice = t_cu + dz_diel_slice

    k_eff_h = (phi_th * k_cu + (1.0 - phi_th) * k_fr4_xy) * t_cu + k_fr4_xy * dz_diel_slice
    k_xy_eff = k_eff_h / t_slice

    g_x_cell = k_eff_h * (dy / dx)
    g_y_cell = k_eff_h * (dx / dy)
    g_x = (
        2.0
        * g_x_cell[:, :, :-1]
        * g_x_cell[:, :, 1:]
        / np.maximum(g_x_cell[:, :, :-1] + g_x_cell[:, :, 1:], 1e-300)
        if nx_eff > 1
        else np.zeros((nz, ny_eff, 0), dtype=np.float64)
    )
    g_y = (
        2.0
        * g_y_cell[:, :-1, :]
        * g_y_cell[:, 1:, :]
        / np.maximum(g_y_cell[:, :-1, :] + g_y_cell[:, 1:, :], 1e-300)
        if ny_eff > 1
        else np.zeros((nz, 0, nx_eff), dtype=np.float64)
    )

    if masks is not None:
        if nx_eff > 1 and masks.trace_dir_weight_x is not None:
            w_tx = masks.trace_dir_weight_x
            if np.any(w_tx > 0.0):
                g_fr4_x = k_fr4_xy * t_slice * (dy / dx)
                g_tr_x = g_fr4_x + k_cu * t_cu * w_tx / dx
                g_x = np.maximum(g_x, np.where(w_tx > 0.0, g_tr_x, 0.0))
        if ny_eff > 1 and masks.trace_dir_weight_y is not None:
            w_ty = masks.trace_dir_weight_y
            if np.any(w_ty > 0.0):
                g_fr4_y = k_fr4_xy * t_slice * (dx / dy)
                g_tr_y = g_fr4_y + k_cu * t_cu * w_ty / dy
                g_y = np.maximum(g_y, np.where(w_ty > 0.0, g_tr_y, 0.0))

    k_z_layer = phi_th * k_cu + (1.0 - phi_th) * k_fr4_z
    if nz > 1:
        dz_gap = z_geom.dz_gap_m[:, None, None]
        dz_span = z_geom.dz_span_m[:, None, None]
        if masks is not None and masks.via_hole_area_gap is not None:
            hole_area = np.minimum(masks.via_hole_area_gap[: nz - 1], cell_area)
            a_diel_gap = np.maximum(cell_area - hole_area, 1e-12 * cell_area)
            assert masks.via_barrel_area_gap is not None and masks.via_fill_k_area_gap is not None
            c_via_th = k_cu * masks.via_barrel_area_gap[: nz - 1] + masks.via_fill_k_area_gap[: nz - 1]
            g_via_z_th = c_via_th / dz_span
        else:
            a_diel_gap = np.full((nz - 1, ny_eff, nx_eff), cell_area, dtype=np.float64)
            g_via_z_th = np.zeros((nz - 1, ny_eff, nx_eff), dtype=np.float64)

        r_half_lo = 0.5 * t_cu[:-1] / (k_z_layer[:-1] * a_diel_gap)
        r_half_hi = 0.5 * t_cu[1:] / (k_z_layer[1:] * a_diel_gap)
        r_gap = dz_gap / (k_fr4_z * a_diel_gap)
        g_z = 1.0 / (r_half_lo + r_gap + r_half_hi) + g_via_z_th
    else:
        g_z = np.zeros((0, ny_eff, nx_eff), dtype=np.float64)

    g_top = (
        cell_area
        / (
            1.0 / h_top
            + z_geom.dz_top_outer_m / k_fr4_z
            + 0.5 * z_geom.t_cu_m[nz - 1] / k_z_layer[nz - 1]
        )
        if h_top > 0.0
        else np.zeros((ny_eff, nx_eff), dtype=np.float64)
    )
    g_bot = (
        cell_area
        / (
            1.0 / h_bot
            + z_geom.dz_bot_outer_m / k_fr4_z
            + 0.5 * z_geom.t_cu_m[0] / k_z_layer[0]
        )
        if h_bot > 0.0
        else np.zeros((ny_eff, nx_eff), dtype=np.float64)
    )
    return g_x, g_y, g_z, g_top, g_bot, k_xy_eff, t_slice


def compute_thermal_voxel_capacitance(
    masks: NetAwareVoxelMasks,
    z_geom: StackupZGeometry,
    dx: float,
    dy: float,
    *,
    rho_cp_cu: float = 3.45e6,
    rho_cp_fr4: float = 1.8e6,
) -> np.ndarray:
    """Compute exact per-voxel thermal capacitance C_th [J/K] on explicit Z-stackup."""
    nz, ny, nx = masks.cu_mask.shape
    cell_area = float(dx) * float(dy)
    phi_th = masks.cu_area_frac_thermal
    assert phi_th is not None

    c_th = (
        cell_area
        * z_geom.t_cu_m[:, None, None]
        * (phi_th * rho_cp_cu + (1.0 - phi_th) * rho_cp_fr4)
    )
    c_th[0] += cell_area * z_geom.dz_bot_outer_m * rho_cp_fr4
    c_th[nz - 1] += cell_area * z_geom.dz_top_outer_m * rho_cp_fr4

    assert (
        masks.via_hole_area_gap is not None
        and masks.via_barrel_area_gap is not None
        and masks.via_fill_rcp_area_gap is not None
    )
    for iz in range(nz - 1):
        hole_area = np.minimum(masks.via_hole_area_gap[iz], cell_area)
        a_diel = np.maximum(cell_area - hole_area, 0.0)
        c_via_per_m = (
            masks.via_barrel_area_gap[iz] * rho_cp_cu
            + masks.via_fill_rcp_area_gap[iz]
        )
        c_half = 0.5 * float(z_geom.dz_gap_m[iz]) * (a_diel * rho_cp_fr4 + c_via_per_m)
        c_th[iz] += c_half
        c_th[iz + 1] += c_half
    return c_th


def build_electrical_face_conductances(
    masks: NetAwareVoxelMasks,
    z_geom: StackupZGeometry,
    dx: float,
    dy: float,
    *,
    sigma_cu: float = 5.8e7,
    sigma_fr4: float = 1.0e-12,
    t_factor_3d: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build exact directional trace + 2D area + plated-via electrical face conductances [S]."""
    nz, ny, nx = masks.cu_mask.shape
    cell_area = float(dx) * float(dy)
    t_cu = z_geom.t_cu_m[:, None, None]
    t_slice = t_cu + z_geom.dz_diel_slice_m[:, None, None]

    net_grid = masks.net_grid
    cu_mask = masks.cu_mask
    via_z_link = masks.via_z_link

    if masks.has_labeled_nets:
        same_x = (net_grid[:, :, :-1] > 0) & (net_grid[:, :, :-1] == net_grid[:, :, 1:])
        same_y = (net_grid[:, :-1, :] > 0) & (net_grid[:, :-1, :] == net_grid[:, 1:, :])
        same_z = (
            via_z_link[: nz - 1]
            & (net_grid[:-1, :, :] > 0)
            & (net_grid[:-1, :, :] == net_grid[1:, :, :])
        )
    else:
        same_x = cu_mask[:, :, :-1] & cu_mask[:, :, 1:]
        same_y = cu_mask[:, :-1, :] & cu_mask[:, 1:, :]
        same_z = via_z_link[: nz - 1] & cu_mask[:-1, :, :] & cu_mask[1:, :, :]

    if t_factor_3d is not None:
        tf_cell = np.maximum(np.asarray(t_factor_3d, dtype=np.float64), 1e-6)
        tf_fx = 0.5 * (tf_cell[:, :, :-1] + tf_cell[:, :, 1:])
        tf_fy = 0.5 * (tf_cell[:, :-1, :] + tf_cell[:, 1:, :])
        tf_fz = 0.5 * (tf_cell[:-1, :, :] + tf_cell[1:, :, :])
    else:
        tf_cell = np.ones((nz, ny, nx), dtype=np.float64)
        tf_fx = np.ones((nz, ny, max(nx - 1, 0)), dtype=np.float64)
        tf_fy = np.ones((nz, max(ny - 1, 0), nx), dtype=np.float64)
        tf_fz = np.ones((max(nz - 1, 0), ny, nx), dtype=np.float64)

    phi_area = masks.cu_area_frac_net_area
    assert phi_area is not None
    s_area_cell = phi_area * (sigma_cu / tf_cell) * t_cu
    gx_area_cell = s_area_cell * (dy / dx)
    gy_area_cell = s_area_cell * (dx / dy)

    gx_area_face = (
        2.0
        * gx_area_cell[:, :, :-1]
        * gx_area_cell[:, :, 1:]
        / np.maximum(gx_area_cell[:, :, :-1] + gx_area_cell[:, :, 1:], 1e-300)
        if nx > 1
        else np.zeros((nz, ny, 0), dtype=np.float64)
    )
    gy_area_face = (
        2.0
        * gy_area_cell[:, :-1, :]
        * gy_area_cell[:, 1:, :]
        / np.maximum(gy_area_cell[:, :-1, :] + gy_area_cell[:, 1:, :], 1e-300)
        if ny > 1
        else np.zeros((nz, 0, nx), dtype=np.float64)
    )

    w_tx = masks.trace_dir_weight_x if masks.trace_dir_weight_x is not None else np.zeros((nz, ny, max(nx - 1, 0)))
    w_ty = masks.trace_dir_weight_y if masks.trace_dir_weight_y is not None else np.zeros((nz, max(ny - 1, 0), nx))
    gx_trace_face = (sigma_cu / tf_fx) * t_cu * w_tx / dx if nx > 1 else np.zeros((nz, ny, 0), dtype=np.float64)
    gy_trace_face = (sigma_cu / tf_fy) * t_cu * w_ty / dy if ny > 1 else np.zeros((nz, 0, nx), dtype=np.float64)

    min_trace_face_g = 1e-9 * sigma_cu * float(np.min(z_geom.t_cu_m))
    gx_cu = np.maximum(np.maximum(gx_area_face, gx_trace_face), min_trace_face_g)
    gy_cu = np.maximum(np.maximum(gy_area_face, gy_trace_face), min_trace_face_g)

    gx_diel = sigma_fr4 * (dy * t_slice / dx)
    gy_diel = sigma_fr4 * (dx * t_slice / dy)
    gx = np.where(same_x, gx_cu, gx_diel)
    gy = np.where(same_y, gy_cu, gy_diel)

    if nz > 1:
        dz_gap = z_geom.dz_gap_m[:, None, None]
        gz = np.broadcast_to(sigma_fr4 * (cell_area / dz_gap), (nz - 1, ny, nx)).copy()
        if np.any(same_z):
            zs_v, ys_v, xs_v = np.nonzero(same_z)
            for iz_v, iy_v, ix_v in zip(zs_v.tolist(), ys_v.tolist(), xs_v.tolist()):
                nid = int(net_grid[iz_v, iy_v, ix_v]) if masks.has_labeled_nets else 0
                a_barrel, a_fill_sig = masks.via_z_link_net.get((iz_v, iy_v, ix_v, nid), (0.0, 0.0))
                g_via_el = (
                    sigma_cu * a_barrel / float(tf_fz[iz_v, iy_v, ix_v]) + a_fill_sig
                ) / float(z_geom.dz_gap_m[iz_v])
                if g_via_el <= 0.0:
                    g_via_el = min_trace_face_g
                gz[iz_v, iy_v, ix_v] = max(g_via_el, float(gz[iz_v, iy_v, ix_v]))
    else:
        gz = np.zeros((0, ny, nx), dtype=np.float64)

    return gx, gy, gz


@dataclass
class HeatSourceRasterResult:
    """Validated and rasterized 3D heat sources with physical footprint metrics."""

    rhs_3d: np.ndarray
    total_power_w: float
    requested_power_w: float
    mapped_power_w: float
    unmapped_power_w: float
    mapped_components: list[str]
    heat_sources_resolved: list[dict[str, Any]]
    source_mode: str
    heat_source_footprint_mm2: float
    applied_source_area_mm2: float
    warnings: list[str] = field(default_factory=list)


def _rect_overlap_weights(
    x0: float,
    y0: float,
    lx_mm: float,
    ly_mm: float,
    nx: int,
    ny: int,
    rx0: float,
    rx1: float,
    ry0: float,
    ry1: float,
) -> tuple[np.ndarray, float]:
    dx_mm = lx_mm / nx
    dy_mm = ly_mm / ny
    cell_x0 = x0 + np.arange(nx, dtype=np.float64) * dx_mm
    cell_x1 = cell_x0 + dx_mm
    cell_y0 = y0 + np.arange(ny, dtype=np.float64) * dy_mm
    cell_y1 = cell_y0 + dy_mm
    ow = np.maximum(0.0, np.minimum(cell_x1, rx1) - np.maximum(cell_x0, rx0))
    oh = np.maximum(0.0, np.minimum(cell_y1, ry1) - np.maximum(cell_y0, ry0))
    area_2d = np.outer(oh, ow)
    tot_area = float(np.sum(area_2d))
    return area_2d, tot_area


def _component_footprint_rect(
    board: Any,
    cmp_obj: Any,
    x0: float,
    y0: float,
    lx_mm: float,
    ly_mm: float,
    *,
    width_mm: float | None = None,
    height_mm: float | None = None,
) -> tuple[float, float, float, float]:
    cx = float(getattr(cmp_obj, "x_mm"))
    cy = float(getattr(cmp_obj, "y_mm"))
    ref = str(getattr(cmp_obj, "refdes", "")).strip()

    if width_mm is not None and height_mm is not None:
        w = float(width_mm)
        h = float(height_mm)
        rx0, rx1 = cx - 0.5 * w, cx + 0.5 * w
        ry0, ry1 = cy - 0.5 * h, cy + 0.5 * h
    else:
        pads = [
            pd
            for pd in (getattr(board, "pads", None) or [])
            if str(getattr(pd, "refdes", "")).strip() == ref
            and not getattr(pd, "is_placeholder", False)
            and _is_finite_real(getattr(pd, "x_mm", None))
            and _is_finite_real(getattr(pd, "y_mm", None))
        ]
        if pads:
            xs_lo = [float(pd.x_mm) - 0.5 * max(float(getattr(pd, "width_mm", 0.0) or 0.0), 0.2) for pd in pads]
            xs_hi = [float(pd.x_mm) + 0.5 * max(float(getattr(pd, "width_mm", 0.0) or 0.0), 0.2) for pd in pads]
            ys_lo = [float(pd.y_mm) - 0.5 * max(float(getattr(pd, "height_mm", 0.0) or 0.0), 0.2) for pd in pads]
            ys_hi = [float(pd.y_mm) + 0.5 * max(float(getattr(pd, "height_mm", 0.0) or 0.0), 0.2) for pd in pads]
            rx0, rx1 = min(xs_lo), max(xs_hi)
            ry0, ry1 = min(ys_lo), max(ys_hi)
            min_dim = min(2.0, 0.5 * min(lx_mm, ly_mm))
            if (rx1 - rx0) < min_dim:
                mcx = 0.5 * (rx0 + rx1)
                rx0, rx1 = mcx - 0.5 * min_dim, mcx + 0.5 * min_dim
            if (ry1 - ry0) < min_dim:
                mcy = 0.5 * (ry0 + ry1)
                ry0, ry1 = mcy - 0.5 * min_dim, mcy + 0.5 * min_dim
        else:
            w = min(2.0, 0.5 * lx_mm)
            h = min(2.0, 0.5 * ly_mm)
            rx0, rx1 = cx - 0.5 * w, cx + 0.5 * w
            ry0, ry1 = cy - 0.5 * h, cy + 0.5 * h

    # Shift inside board bounds if partially overhanging edge, then clip
    bx1 = x0 + lx_mm
    by1 = y0 + ly_mm
    rx0_c = max(x0, rx0)
    rx1_c = min(bx1, rx1)
    ry0_c = max(y0, ry0)
    ry1_c = min(by1, ry1)
    if rx1_c <= rx0_c:
        rx0_c = max(x0, min(cx - 0.5, bx1 - 1.0))
        rx1_c = min(bx1, rx0_c + 1.0)
    if ry1_c <= ry0_c:
        ry0_c = max(y0, min(cy - 0.5, by1 - 1.0))
        ry1_c = min(by1, ry0_c + 1.0)
    return rx0_c, rx1_c, ry0_c, ry1_c


def validate_and_rasterize_heat_sources(
    board: Any,
    cu_layers: Sequence[StackupLayer],
    x0: float,
    y0: float,
    lx_mm: float,
    ly_mm: float,
    nx: int,
    ny: int,
    *,
    component_powers_w: Mapping[str, Any] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    power_w: float = 3.0,
    demo_synthetic: bool | None = None,
    allow_empty: bool = False,
) -> HeatSourceRasterResult:
    """Validate heat sources strictly and rasterize onto 3D voxels with overlap weighting."""
    nz = len(cu_layers)
    rhs_3d = np.zeros((nz, ny, nx), dtype=np.float64)
    warnings: list[str] = []

    if component_powers_w is not None and heat_sources is not None:
        raise InputValidationError(
            "Provide either component_powers_w or heat_sources, not both",
            error_code="INVALID_HEAT_SOURCE",
        )

    # Validate legacy scalar power_w even when overridden so negative/NaN is caught early
    p_scalar = _require_nonneg_finite(power_w, "power_w", error_code="INVALID_POWER_VALUE")

    # Build strict component lookup and detect duplicate refdes on board
    cmp_by_ref: dict[str, Any] = {}
    dup_board_refs: set[str] = set()
    for cmp_obj in getattr(board, "components", None) or []:
        ref = str(getattr(cmp_obj, "refdes", "") or "").strip()
        if not ref:
            continue
        if ref in cmp_by_ref:
            dup_board_refs.add(ref)
        else:
            cmp_by_ref[ref] = cmp_obj

    def _validate_board_component(
        ref_raw: Any,
        p_val_raw: Any,
        w_opt: Any = None,
        h_opt: Any = None,
        x_opt: Any = None,
        y_opt: Any = None,
    ) -> dict[str, Any]:
        if not isinstance(ref_raw, str) or not ref_raw.strip():
            raise InputValidationError(
                f"Component refdes must be a non-empty string, got {ref_raw!r}",
                error_code="INVALID_HEAT_SOURCE",
            )
        ref = ref_raw.strip()
        p_val = _require_nonneg_finite(p_val_raw, f"power_w[{ref!r}]", error_code="INVALID_POWER_VALUE")
        if ref in dup_board_refs:
            raise InputValidationError(
                f"Duplicate component refdes {ref!r} exists on board; cannot resolve unambiguously",
                error_code="DUPLICATE_COMPONENT",
                details={"refdes": ref},
            )
        if ref not in cmp_by_ref:
            raise InputValidationError(
                f"Component refdes {ref!r} does not exist on board (partial matches are disallowed)",
                error_code="UNMAPPED_COMPONENT",
                details={"refdes": ref},
            )
        cmp_obj = cmp_by_ref[ref]
        cx_raw = getattr(cmp_obj, "x_mm", None)
        cy_raw = getattr(cmp_obj, "y_mm", None)
        if not (_is_finite_real(cx_raw) and _is_finite_real(cy_raw)):
            raise InputValidationError(
                f"Component {ref!r} has missing or non-finite coordinates ({cx_raw!r}, {cy_raw!r})",
                error_code="OUT_OF_BOUNDS_COMPONENT",
                details={"refdes": ref},
            )
        cx, cy = float(cx_raw), float(cy_raw)
        eps = 1e-6
        if cx < x0 - eps or cx > x0 + lx_mm + eps or cy < y0 - eps or cy > y0 + ly_mm + eps:
            raise InputValidationError(
                f"Component {ref!r} at ({cx:.3f}, {cy:.3f}) mm is outside board bounds "
                f"[{x0:.3f}, {x0 + lx_mm:.3f}] x [{y0:.3f}, {y0 + ly_mm:.3f}] mm",
                error_code="OUT_OF_BOUNDS_COMPONENT",
                details={"refdes": ref, "x_mm": cx, "y_mm": cy},
            )
        iz = resolve_layer_index(getattr(cmp_obj, "layer", None), cu_layers, allow_none=False)
        w_val = _require_positive_finite(w_opt, "width_mm", error_code="INVALID_HEAT_SOURCE") if w_opt is not None else None
        h_val = _require_positive_finite(h_opt, "height_mm", error_code="INVALID_HEAT_SOURCE") if h_opt is not None else None
        if w_val is not None and h_val is not None:
            if x_opt is not None and y_opt is not None:
                cx_fp = _require_finite_real(x_opt, "x_mm", error_code="OUT_OF_BOUNDS_COMPONENT")
                cy_fp = _require_finite_real(y_opt, "y_mm", error_code="OUT_OF_BOUNDS_COMPONENT")
                if cx_fp < x0 - eps or cx_fp > x0 + lx_mm + eps or cy_fp < y0 - eps or cy_fp > y0 + ly_mm + eps:
                    raise InputValidationError(
                        f"Component footprint center ({cx_fp:.3f}, {cy_fp:.3f}) mm is outside board bounds",
                        error_code="OUT_OF_BOUNDS_COMPONENT",
                        details={"refdes": ref, "x_mm": cx_fp, "y_mm": cy_fp},
                    )
            else:
                cx_fp, cy_fp = cx, cy
            fp_cx = round(cx_fp, 9)
            fp_cy = round(cy_fp, 9)
            fp_w = round(w_val, 9)
            fp_h = round(h_val, 9)
        else:
            rx0_c, rx1_c, ry0_c, ry1_c = _component_footprint_rect(
                board, cmp_obj, x0, y0, lx_mm, ly_mm, width_mm=w_val, height_mm=h_val
            )
            fp_cx = round(0.5 * (rx0_c + rx1_c), 9)
            fp_cy = round(0.5 * (ry0_c + ry1_c), 9)
            fp_w = round(rx1_c - rx0_c, 9)
            fp_h = round(ry1_c - ry0_c, 9)
        rx0 = max(x0, fp_cx - 0.5 * fp_w)
        rx1 = min(x0 + lx_mm, fp_cx + 0.5 * fp_w)
        ry0 = max(y0, fp_cy - 0.5 * fp_h)
        ry1 = min(y0 + ly_mm, fp_cy + 0.5 * fp_h)
        return {
            "id": ref,
            "provenance": "explicit_component",
            "refdes": ref,
            "power_w": p_val,
            "layer": str(cu_layers[iz].name),
            "iz": iz,
            "x_mm": fp_cx,
            "y_mm": fp_cy,
            "width_mm": fp_w,
            "height_mm": fp_h,
            "rect": (rx0, rx1, ry0, ry1),
            "shape": "rect",
        }

    resolved_sources: list[dict[str, Any]] = []
    mapped_components: list[str] = []

    if component_powers_w is not None:
        if not isinstance(component_powers_w, Mapping):
            raise InputValidationError(
                f"component_powers_w must be a dict mapping refdes->watts, got {type(component_powers_w).__name__}",
                error_code="INVALID_HEAT_SOURCE",
            )
        if len(component_powers_w) == 0:
            if allow_empty:
                return HeatSourceRasterResult(
                    rhs_3d=rhs_3d,
                    total_power_w=0.0,
                    requested_power_w=0.0,
                    mapped_power_w=0.0,
                    unmapped_power_w=0.0,
                    mapped_components=[],
                    heat_sources_resolved=[],
                    source_mode="none",
                    heat_source_footprint_mm2=0.0,
                    applied_source_area_mm2=0.0,
                    warnings=[],
                )
            raise InputValidationError(
                "component_powers_w is empty; synthetic fallback is disabled when component_powers_w is supplied",
                error_code="MISSING_HEAT_SOURCES",
            )
        for ref_raw, p_raw in component_powers_w.items():
            src_rec = _validate_board_component(ref_raw, p_raw)
            resolved_sources.append(src_rec)
            mapped_components.append(src_rec["refdes"])
        source_mode = "explicit_component"

    elif heat_sources is not None:
        if isinstance(heat_sources, (str, bytes, Mapping)) or not isinstance(heat_sources, Sequence):
            raise InputValidationError(
                f"heat_sources must be a list of source specs, got {type(heat_sources).__name__}",
                error_code="INVALID_HEAT_SOURCE",
            )
        if len(heat_sources) == 0:
            if allow_empty:
                return HeatSourceRasterResult(
                    rhs_3d=rhs_3d,
                    total_power_w=0.0,
                    requested_power_w=0.0,
                    mapped_power_w=0.0,
                    unmapped_power_w=0.0,
                    mapped_components=[],
                    heat_sources_resolved=[],
                    source_mode="none",
                    heat_source_footprint_mm2=0.0,
                    applied_source_area_mm2=0.0,
                    warnings=[],
                )
            raise InputValidationError(
                "heat_sources is empty; provide at least one heat source or demo_synthetic=True",
                error_code="MISSING_HEAT_SOURCES",
            )

        seen_refs: set[str] = set()
        seen_ids: set[str] = set()
        prov_kinds: set[str] = set()
        for idx_s, item in enumerate(heat_sources):
            if not isinstance(item, Mapping):
                raise InputValidationError(
                    f"heat_sources[{idx_s}] must be a dict, got {type(item).__name__}",
                    error_code="INVALID_HEAT_SOURCE",
                )
            prov_kind = str(item.get("provenance") or "").strip()
            ref_raw = item.get("refdes")
            if prov_kind == "demo_synthetic":
                if demo_synthetic is False:
                    raise InputValidationError(
                        "demo_synthetic heat source rejected when demo_synthetic=False",
                        error_code="DEMO_SYNTHETIC_FORBIDDEN",
                    )
                p_val = _require_nonneg_finite(item.get("power_w", p_scalar), "power_w", error_code="INVALID_POWER_VALUE")
                cx = _require_finite_real(
                    x0 + 0.5 * lx_mm if item.get("x_mm") is None else item.get("x_mm"),
                    f"heat_sources[{idx_s}].x_mm",
                    error_code="OUT_OF_BOUNDS_COMPONENT",
                )
                cy = _require_finite_real(
                    y0 + 0.5 * ly_mm if item.get("y_mm") is None else item.get("y_mm"),
                    f"heat_sources[{idx_s}].y_mm",
                    error_code="OUT_OF_BOUNDS_COMPONENT",
                )
                eps = 1e-6
                if cx < x0 - eps or cx > x0 + lx_mm + eps or cy < y0 - eps or cy > y0 + ly_mm + eps:
                    raise InputValidationError(
                        f"Demo heat source at ({cx:.3f}, {cy:.3f}) mm is outside board bounds",
                        error_code="OUT_OF_BOUNDS_COMPONENT",
                    )
                w = _require_positive_finite(
                    min(4.0, 0.5 * lx_mm) if item.get("width_mm") is None else item.get("width_mm"),
                    "width_mm",
                    error_code="INVALID_HEAT_SOURCE",
                )
                h = _require_positive_finite(
                    min(4.0, 0.5 * ly_mm) if item.get("height_mm") is None else item.get("height_mm"),
                    "height_mm",
                    error_code="INVALID_HEAT_SOURCE",
                )
                iz = resolve_layer_index(item.get("layer"), cu_layers, allow_none=True, default_iz=nz - 1)
                rx0 = max(x0, cx - 0.5 * w)
                rx1 = min(x0 + lx_mm, cx + 0.5 * w)
                ry0 = max(y0, cy - 0.5 * h)
                ry1 = min(y0 + ly_mm, cy + 0.5 * h)
                if rx1 <= rx0 or ry1 <= ry0:
                    raise InputValidationError(
                        "Demo heat source has zero intersection with board outline",
                        error_code="OUT_OF_BOUNDS_COMPONENT",
                    )
                rec = {
                    "id": str(item.get("id") or f"demo_patch_{idx_s}"),
                    "provenance": "demo_synthetic",
                    "refdes": None,
                    "power_w": p_val,
                    "layer": str(cu_layers[iz].name),
                    "iz": iz,
                    "x_mm": round(cx, 9),
                    "y_mm": round(cy, 9),
                    "width_mm": round(w, 9),
                    "height_mm": round(h, 9),
                    "rect": (rx0, rx1, ry0, ry1),
                    "shape": "rect",
                }
                warnings.append("demo_synthetic_source")
            elif ref_raw is not None or prov_kind == "explicit_component":
                if not isinstance(ref_raw, str) or not ref_raw.strip():
                    raise InputValidationError(
                        f"heat_sources[{idx_s}] missing valid refdes",
                        error_code="INVALID_HEAT_SOURCE",
                    )
                ref_clean = ref_raw.strip()
                if ref_clean in seen_refs:
                    raise InputValidationError(
                        f"Duplicate heat source entry for refdes {ref_clean!r}",
                        error_code="DUPLICATE_COMPONENT",
                        details={"refdes": ref_clean},
                    )
                seen_refs.add(ref_clean)
                rec = _validate_board_component(
                    ref_clean,
                    item.get("power_w"),
                    item.get("width_mm"),
                    item.get("height_mm"),
                    item.get("x_mm"),
                    item.get("y_mm"),
                )
                if item.get("id"):
                    rec["id"] = str(item["id"])
                mapped_components.append(rec["refdes"])
            else:
                # explicit_region
                p_val = _require_nonneg_finite(item.get("power_w"), f"heat_sources[{idx_s}].power_w", error_code="INVALID_POWER_VALUE")
                cx = _require_finite_real(item.get("x_mm"), f"heat_sources[{idx_s}].x_mm", error_code="OUT_OF_BOUNDS_COMPONENT")
                cy = _require_finite_real(item.get("y_mm"), f"heat_sources[{idx_s}].y_mm", error_code="OUT_OF_BOUNDS_COMPONENT")
                w = _require_positive_finite(item.get("width_mm"), f"heat_sources[{idx_s}].width_mm", error_code="INVALID_HEAT_SOURCE")
                h = _require_positive_finite(item.get("height_mm"), f"heat_sources[{idx_s}].height_mm", error_code="INVALID_HEAT_SOURCE")
                eps = 1e-6
                if cx < x0 - eps or cx > x0 + lx_mm + eps or cy < y0 - eps or cy > y0 + ly_mm + eps:
                    raise InputValidationError(
                        f"Heat source region at ({cx:.3f}, {cy:.3f}) mm is outside board bounds",
                        error_code="OUT_OF_BOUNDS_COMPONENT",
                    )
                iz = resolve_layer_index(item.get("layer"), cu_layers, allow_none=False)
                rx0 = max(x0, cx - 0.5 * w)
                rx1 = min(x0 + lx_mm, cx + 0.5 * w)
                ry0 = max(y0, cy - 0.5 * h)
                ry1 = min(y0 + ly_mm, cy + 0.5 * h)
                if rx1 <= rx0 or ry1 <= ry0:
                    raise InputValidationError(
                        "Heat source region has zero intersection with board outline",
                        error_code="OUT_OF_BOUNDS_COMPONENT",
                    )
                sid = str(item.get("id") or f"region_{idx_s + 1}")
                if sid in seen_ids:
                    raise InputValidationError(
                        f"Duplicate heat source id {sid!r}",
                        error_code="DUPLICATE_COMPONENT",
                    )
                seen_ids.add(sid)
                rec = {
                    "id": sid,
                    "provenance": "explicit_region",
                    "refdes": None,
                    "power_w": p_val,
                    "layer": str(cu_layers[iz].name),
                    "iz": iz,
                    "x_mm": round(cx, 9),
                    "y_mm": round(cy, 9),
                    "width_mm": round(w, 9),
                    "height_mm": round(h, 9),
                    "rect": (rx0, rx1, ry0, ry1),
                    "shape": "rect",
                }
            prov_kinds.add(rec["provenance"])
            resolved_sources.append(rec)
        source_mode = next(iter(prov_kinds)) if len(prov_kinds) == 1 else "mixed"

    else:
        # Neither component_powers_w nor heat_sources was supplied
        if allow_empty:
            return HeatSourceRasterResult(
                rhs_3d=rhs_3d,
                total_power_w=0.0,
                requested_power_w=0.0,
                mapped_power_w=0.0,
                unmapped_power_w=0.0,
                mapped_components=[],
                heat_sources_resolved=[],
                source_mode="none",
                heat_source_footprint_mm2=0.0,
                applied_source_area_mm2=0.0,
                warnings=[],
            )
        if demo_synthetic is False:
            raise InputValidationError(
                "Explicit component_powers_w or heat_sources are required when demo_synthetic=False",
                error_code="MISSING_HEAT_SOURCES",
            )
        # Legacy compatibility or explicit demo_synthetic=True: fixed physical center patch
        cx = round(x0 + 0.5 * lx_mm, 9)
        cy = round(y0 + 0.5 * ly_mm, 9)
        w = round(min(4.0, 0.5 * lx_mm), 9)
        h = round(min(4.0, 0.5 * ly_mm), 9)
        rx0, rx1 = max(x0, cx - 0.5 * w), min(x0 + lx_mm, cx + 0.5 * w)
        ry0, ry1 = max(y0, cy - 0.5 * h), min(y0 + ly_mm, cy + 0.5 * h)
        iz = nz - 1
        resolved_sources.append(
            {
                "id": "demo_center_patch",
                "provenance": "demo_synthetic",
                "refdes": None,
                "power_w": p_scalar,
                "layer": str(cu_layers[iz].name),
                "iz": iz,
                "x_mm": cx,
                "y_mm": cy,
                "width_mm": float(w),
                "height_mm": float(h),
                "rect": (rx0, rx1, ry0, ry1),
                "shape": "rect",
            }
        )
        source_mode = "demo_synthetic"
        warnings.append("demo_synthetic_source")

    requested_power_w = float(sum(s["power_w"] for s in resolved_sources))
    footprint_mm2 = 0.0
    applied_area_mm2 = 0.0
    serialized_sources: list[dict[str, Any]] = []

    for rec in resolved_sources:
        rx0, rx1, ry0, ry1 = rec["rect"]
        rect_area = max((rx1 - rx0) * (ry1 - ry0), 0.0)
        footprint_mm2 += rect_area
        area_2d, overlap_tot = _rect_overlap_weights(x0, y0, lx_mm, ly_mm, nx, ny, rx0, rx1, ry0, ry1)
        if overlap_tot <= 0.0:
            raise InputValidationError(
                f"Heat source {rec['id']!r} has zero overlap with grid",
                error_code="OUT_OF_BOUNDS_COMPONENT",
            )
        applied_area_mm2 += overlap_tot
        if rec["power_w"] > 0.0:
            rhs_3d[rec["iz"]] += rec["power_w"] * (area_2d / overlap_tot)

        serialized_sources.append(
            {
                "id": rec["id"],
                "provenance": rec["provenance"],
                "refdes": rec["refdes"],
                "power_w": float(rec["power_w"]),
                "layer": rec["layer"],
                "x_mm": float(rec["x_mm"]),
                "y_mm": float(rec["y_mm"]),
                "width_mm": float(rec["width_mm"]),
                "height_mm": float(rec["height_mm"]),
                "shape": rec["shape"],
            }
        )

    mapped_power_w = float(np.sum(rhs_3d))
    unmapped_power_w = float(max(0.0, requested_power_w - mapped_power_w))
    return HeatSourceRasterResult(
        rhs_3d=rhs_3d,
        total_power_w=mapped_power_w,
        requested_power_w=requested_power_w,
        mapped_power_w=mapped_power_w,
        unmapped_power_w=unmapped_power_w,
        mapped_components=mapped_components,
        heat_sources_resolved=serialized_sources,
        source_mode=source_mode,
        heat_source_footprint_mm2=float(footprint_mm2),
        applied_source_area_mm2=float(applied_area_mm2),
        warnings=list(dict.fromkeys(warnings)),
    )


@dataclass
class ResolvedPorts:
    """Validated electrical source and sink voxel terminals."""

    src_voxel: tuple[int, int, int]
    snk_voxel: tuple[int, int, int]
    port_mode: Literal["explicit", "auto_exploratory"]
    rail_verified: bool
    net_name: str | None
    ports_resolved: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)


def _connected_component_for_net(
    masks: NetAwareVoxelMasks,
    start: tuple[int, int, int],
    nid: int,
    *,
    allow_conflict: bool = False,
) -> set[tuple[int, int, int]]:
    nz, ny, nx = masks.net_grid.shape
    visited: set[tuple[int, int, int]] = {start}
    q: deque[tuple[int, int, int]] = deque([start])

    def _eligible(iz: int, iy: int, ix: int) -> bool:
        if nid > 0:
            v = int(masks.net_grid[iz, iy, ix])
            if v == nid:
                return True
            if allow_conflict and v == -1 and nid in masks.conflict_nets.get((iz, iy, ix), set()):
                return True
            return False
        return bool(masks.cu_mask[iz, iy, ix])

    while q:
        cz, cy, cx = q.popleft()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny_, nx_ = cy + dy, cx + dx
            if 0 <= ny_ < ny and 0 <= nx_ < nx and (cz, ny_, nx_) not in visited and _eligible(cz, ny_, nx_):
                visited.add((cz, ny_, nx_))
                q.append((cz, ny_, nx_))
        # Vertical via transitions require actual via_z_link
        if cz + 1 < nz and masks.via_z_link[cz, cy, cx] and (cz + 1, cy, cx) not in visited and _eligible(cz + 1, cy, cx):
            visited.add((cz + 1, cy, cx))
            q.append((cz + 1, cy, cx))
        if cz - 1 >= 0 and masks.via_z_link[cz - 1, cy, cx] and (cz - 1, cy, cx) not in visited and _eligible(cz - 1, cy, cx):
            visited.add((cz - 1, cy, cx))
            q.append((cz - 1, cy, cx))

    return visited


def pick_farthest_connected_copper(
    masks: NetAwareVoxelMasks,
) -> tuple[tuple[int, int, int], tuple[int, int, int], str | None]:
    """Select two well-separated voxels inside the largest single-net connected component."""
    nz, ny, nx = masks.net_grid.shape
    visited = np.zeros((nz, ny, nx), dtype=bool)
    best_comp: list[tuple[int, int, int]] = []
    best_nid = 0

    def _search_component(iz0: int, iy0: int, ix0: int, nid: int) -> list[tuple[int, int, int]]:
        comp: list[tuple[int, int, int]] = []
        q: deque[tuple[int, int, int]] = deque([(iz0, iy0, ix0)])
        visited[iz0, iy0, ix0] = True
        while q:
            cz, cy, cx = q.popleft()
            comp.append((cz, cy, cx))
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny_, nx_ = cy + dy, cx + dx
                if 0 <= ny_ < ny and 0 <= nx_ < nx and not visited[cz, ny_, nx_]:
                    match = (masks.net_grid[cz, ny_, nx_] == nid) if nid > 0 else bool(masks.cu_mask[cz, ny_, nx_])
                    if match:
                        visited[cz, ny_, nx_] = True
                        q.append((cz, ny_, nx_))
            if cz + 1 < nz and masks.via_z_link[cz, cy, cx] and not visited[cz + 1, cy, cx]:
                match = (masks.net_grid[cz + 1, cy, cx] == nid) if nid > 0 else bool(masks.cu_mask[cz + 1, cy, cx])
                if match:
                    visited[cz + 1, cy, cx] = True
                    q.append((cz + 1, cy, cx))
            if cz - 1 >= 0 and masks.via_z_link[cz - 1, cy, cx] and not visited[cz - 1, cy, cx]:
                match = (masks.net_grid[cz - 1, cy, cx] == nid) if nid > 0 else bool(masks.cu_mask[cz - 1, cy, cx])
                if match:
                    visited[cz - 1, cy, cx] = True
                    q.append((cz - 1, cy, cx))
        return comp

    if masks.has_labeled_nets:
        for iz in range(nz):
            for iy in range(ny):
                for ix in range(nx):
                    nid = int(masks.net_grid[iz, iy, ix])
                    if nid <= 0 or visited[iz, iy, ix]:
                        continue
                    comp = _search_component(iz, iy, ix, nid)
                    if len(comp) > len(best_comp):
                        best_comp = comp
                        best_nid = nid
    else:
        for iz in range(nz):
            for iy in range(ny):
                for ix in range(nx):
                    if not masks.cu_mask[iz, iy, ix] or visited[iz, iy, ix]:
                        continue
                    comp = _search_component(iz, iy, ix, 0)
                    if len(comp) > len(best_comp):
                        best_comp = comp
                        best_nid = 0

    if len(best_comp) < 2:
        raise InputValidationError(
            "Board has no connected single-net copper path with >= 2 voxels for auto-port selection",
            error_code="OPEN_CIRCUIT_PORTS",
        )

    p0 = best_comp[0]
    p_src = max(best_comp, key=lambda p: abs(p[0] - p0[0]) + abs(p[1] - p0[1]) + abs(p[2] - p0[2]))
    p_snk = max(
        best_comp,
        key=lambda p: abs(p[0] - p_src[0]) + abs(p[1] - p_src[1]) + abs(p[2] - p_src[2]),
    )
    if p_src == p_snk:
        raise InputValidationError(
            "Largest connected copper component has zero spatial span",
            error_code="COLOCATED_PORTS",
        )
    return p_src, p_snk, masks.id_to_net_name.get(best_nid)


def resolve_and_validate_ports(
    masks: NetAwareVoxelMasks,
    cu_layers: Sequence[StackupLayer],
    x0: float,
    y0: float,
    lx_mm: float,
    ly_mm: float,
    *,
    ports: Sequence[Mapping[str, Any]] | None = None,
    allow_auto_ports: bool = False,
) -> ResolvedPorts:
    """Validate explicit source/sink ports or run single-net-aware auto-exploratory fallback."""
    nz, ny, nx = masks.net_grid.shape
    warnings = list(masks.warnings)

    if ports is None:
        if not allow_auto_ports:
            raise InputValidationError(
                "Explicit source and sink power ports are required when allow_auto_ports=False",
                error_code="MISSING_PORT",
            )
        p_src, p_snk, net_name = pick_farthest_connected_copper(masks)
        warnings.append("auto_exploratory_ports_not_for_rail_verification")
        dx_mm = lx_mm / nx
        dy_mm = ly_mm / ny
        ports_res = [
            {
                "id": "auto_src",
                "kind": "source",
                "net": net_name or "",
                "layer": str(cu_layers[p_src[0]].name),
                "x_mm": float(x0 + (p_src[2] + 0.5) * dx_mm),
                "y_mm": float(y0 + (p_src[1] + 0.5) * dy_mm),
                "radius_mm": None,
                "refdes": None,
            },
            {
                "id": "auto_snk",
                "kind": "sink",
                "net": net_name or "",
                "layer": str(cu_layers[p_snk[0]].name),
                "x_mm": float(x0 + (p_snk[2] + 0.5) * dx_mm),
                "y_mm": float(y0 + (p_snk[1] + 0.5) * dy_mm),
                "radius_mm": None,
                "refdes": None,
            },
        ]
        return ResolvedPorts(
            src_voxel=p_src,
            snk_voxel=p_snk,
            port_mode="auto_exploratory",
            rail_verified=False,
            net_name=net_name,
            ports_resolved=ports_res,
            warnings=list(dict.fromkeys(warnings)),
        )

    if isinstance(ports, (str, bytes, Mapping)) or not isinstance(ports, Sequence):
        raise InputValidationError(
            f"ports must be a list of source/sink port dicts, got {type(ports).__name__}",
            error_code="MISSING_PORT",
        )

    src_ports = [p for p in ports if isinstance(p, Mapping) and str(p.get("kind", "")).strip().lower() == "source"]
    snk_ports = [p for p in ports if isinstance(p, Mapping) and str(p.get("kind", "")).strip().lower() == "sink"]
    if len(src_ports) != 1 or len(snk_ports) != 1:
        raise InputValidationError(
            f"Expected exactly 1 source and 1 sink port, got {len(src_ports)} source and {len(snk_ports)} sink",
            error_code="MISSING_PORT",
        )

    src_p = src_ports[0]
    snk_p = snk_ports[0]

    def _validate_port_geom(p: Mapping[str, Any], role: str) -> tuple[int, int, int, float, float, str, int]:
        net_raw = str(p.get("net") or "").strip()
        if not net_raw:
            raise InputValidationError(
                f"{role} port must specify a non-empty net name",
                error_code="WRONG_LAYER_OR_NO_COPPER",
            )
        px_raw = p.get("x_mm")
        py_raw = p.get("y_mm")
        if not (_is_finite_real(px_raw) and _is_finite_real(py_raw)):
            raise InputValidationError(
                f"{role} port coordinates must be finite numbers, got ({px_raw!r}, {py_raw!r})",
                error_code="OUT_OF_BOUNDS_PORT",
            )
        px, py = float(px_raw), float(py_raw)
        eps = 1e-6
        if px < x0 - eps or px > x0 + lx_mm + eps or py < y0 - eps or py > y0 + ly_mm + eps:
            raise InputValidationError(
                f"{role} port ({px:.3f}, {py:.3f}) mm is outside board bounds",
                error_code="OUT_OF_BOUNDS_PORT",
            )
        iz = resolve_layer_index(p.get("layer"), cu_layers, allow_none=False)
        ix = min(max(int((px - x0) / lx_mm * nx), 0), nx - 1)
        iy = min(max(int((py - y0) / ly_mm * ny), 0), ny - 1)
        nid = masks.net_name_to_id.get(net_raw, 0)
        return iz, iy, ix, px, py, net_raw, nid

    sz, sy, sx, sx_mm, sy_mm, s_net, s_nid = _validate_port_geom(src_p, "source")
    kz, ky, kx, kx_mm, ky_mm, k_net, k_nid = _validate_port_geom(snk_p, "sink")

    if s_net != k_net:
        raise InputValidationError(
            f"Cross-net ports disallowed on single-rail DC IR / electrothermal: source net {s_net!r} != sink net {k_net!r}",
            error_code="CROSS_NET_PORTS",
            details={"source_net": s_net, "sink_net": k_net},
        )

    if s_nid <= 0:
        raise InputValidationError(
            f"Net {s_net!r} has no copper geometry on board",
            error_code="WRONG_LAYER_OR_NO_COPPER",
            details={"net": s_net},
        )

    if (sz, sy, sx) == (kz, ky, kx) or (sz == kz and math.hypot(sx_mm - kx_mm, sy_mm - ky_mm) < 1e-6):
        raise InputValidationError(
            f"Source and sink ports are co-located at voxel ({sz}, {sy}, {sx})",
            error_code="COLOCATED_PORTS",
        )

    for role, (iz, iy, ix) in (("source", (sz, sy, sx)), ("sink", (kz, ky, kx))):
        val = int(masks.net_grid[iz, iy, ix])
        if val == -1:
            c_nets = [masks.id_to_net_name.get(c, str(c)) for c in sorted(masks.conflict_nets.get((iz, iy, ix), set()))]
            if s_nid in masks.conflict_nets.get((iz, iy, ix), set()):
                raise InputValidationError(
                    f"{role} port voxel ({iz}, {iy}, {ix}) suffers a coarse-grid multi-net collision among {c_nets}; refine mesh",
                    error_code="COARSE_GRID_NET_COLLISION",
                    details={"voxel": [ix, iy, iz], "conflicting_nets": c_nets},
                )
            raise InputValidationError(
                f"{role} port voxel ({iz}, {iy}, {ix}) on layer {cu_layers[iz].name} contains conflicting other nets {c_nets}",
                error_code="WRONG_LAYER_OR_NO_COPPER",
            )
        if val != s_nid:
            actual = masks.id_to_net_name.get(val, "dielectric") if val > 0 else "dielectric"
            raise InputValidationError(
                f"{role} port at ({iz}, {iy}, {ix}) on layer {cu_layers[iz].name} expects net {s_net!r}, found {actual!r}",
                error_code="WRONG_LAYER_OR_NO_COPPER",
                details={"expected_net": s_net, "found": actual, "layer": cu_layers[iz].name},
            )

    comp = _connected_component_for_net(masks, (sz, sy, sx), s_nid, allow_conflict=False)
    if (kz, ky, kx) not in comp:
        comp_with_conflict = _connected_component_for_net(masks, (sz, sy, sx), s_nid, allow_conflict=True)
        if (kz, ky, kx) in comp_with_conflict:
            raise InputValidationError(
                f"Active rail path for net {s_net!r} is blocked by a coarse-grid multi-net collision; refine mesh",
                error_code="COARSE_GRID_NET_COLLISION",
                details={"net": s_net},
            )
        raise InputValidationError(
            f"Source and sink ports on net {s_net!r} are open-circuit (no connected copper path)",
            error_code="OPEN_CIRCUIT_PORTS",
            details={"net": s_net},
        )

    ports_res = [
        {
            "id": str(src_p.get("id") or "src_1"),
            "kind": "source",
            "net": s_net,
            "layer": str(cu_layers[sz].name),
            "x_mm": sx_mm,
            "y_mm": sy_mm,
            "radius_mm": None if src_p.get("radius_mm") is None else float(src_p["radius_mm"]),
            "refdes": src_p.get("refdes"),
        },
        {
            "id": str(snk_p.get("id") or "snk_1"),
            "kind": "sink",
            "net": k_net,
            "layer": str(cu_layers[kz].name),
            "x_mm": kx_mm,
            "y_mm": ky_mm,
            "radius_mm": None if snk_p.get("radius_mm") is None else float(snk_p["radius_mm"]),
            "refdes": snk_p.get("refdes"),
        },
    ]

    return ResolvedPorts(
        src_voxel=(sz, sy, sx),
        snk_voxel=(kz, ky, kx),
        port_mode="explicit",
        rail_verified=True,
        net_name=s_net,
        ports_resolved=ports_res,
        warnings=list(dict.fromkeys(warnings)),
    )


def compute_hotspot_summary(
    field_3d: np.ndarray,
    board: Any,
    cu_layers: Sequence[StackupLayer],
    x0: float,
    y0: float,
    lx_mm: float,
    ly_mm: float,
    lz_mm: float,
    *,
    z_geom: StackupZGeometry | None = None,
) -> tuple[list[int], list[float], dict[str, Any]]:
    """Compute grid-indexed peak voxel and physical hotspot coordinates + nearest component."""
    nz, ny, nx = field_3d.shape
    max_flat = int(np.argmax(field_3d))
    iz_pk, rem = divmod(max_flat, ny * nx)
    iy_pk, ix_pk = divmod(rem, nx)
    dx_mm = lx_mm / nx
    dy_mm = ly_mm / ny
    dz_mm = lz_mm / nz
    hx = float(x0 + (ix_pk + 0.5) * dx_mm)
    hy = float(y0 + (iy_pk + 0.5) * dy_mm)
    hz = float(z_geom.z_centers_mm[iz_pk]) if z_geom is not None else float((iz_pk + 0.5) * dz_mm)
    nearest_ref: str | None = None
    cmps = list(getattr(board, "components", None) or [])
    if cmps:
        valid_cmps = [
            c
            for c in cmps
            if _is_finite_real(getattr(c, "x_mm", None)) and _is_finite_real(getattr(c, "y_mm", None))
        ]
        if valid_cmps:
            best = min(
                valid_cmps,
                key=lambda c: math.hypot(float(c.x_mm) - hx, float(c.y_mm) - hy),
            )
            nearest_ref = str(getattr(best, "refdes", "") or "").strip() or None

    layer_name = str(cu_layers[iz_pk].name) if iz_pk < len(cu_layers) else f"Layer_{iz_pk}"
    radius_mm = 0.5 * math.hypot(dx_mm, dy_mm)
    return (
        [int(ix_pk), int(iy_pk), int(iz_pk)],
        [round(hx, 4), round(hy, 4), round(hz, 4)],
        {
            "x_mm": round(hx, 4),
            "y_mm": round(hy, 4),
            "z_mm": round(hz, 4),
            "layer": layer_name,
            "radius_mm": round(radius_mm, 4),
            "nearest_refdes": nearest_ref,
        },
    )


def extract_comparison_regions(
    comparison_regions: Sequence[Mapping[str, Any]] | None,
    cu_layers: Sequence[StackupLayer],
    x0: float,
    y0: float,
    lx_mm: float,
    ly_mm: float,
    nx: int,
    ny: int,
    *,
    dt_3d: np.ndarray | None = None,
    v_3d: np.ndarray | None = None,
    v_snk: float = 0.0,
    masks: NetAwareVoxelMasks | None = None,
    active_net_name: str | None = None,
) -> list[dict[str, Any]]:
    """Extract regional thermal and/or DC-IR metrics at physical comparison probes."""
    if not comparison_regions:
        return []
    dx_mm = lx_mm / nx
    dy_mm = ly_mm / ny
    xs_c = x0 + (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
    ys_c = y0 + (np.arange(ny, dtype=np.float64) + 0.5) * dy_mm

    out: list[dict[str, Any]] = []
    for idx, reg in enumerate(comparison_regions):
        if not isinstance(reg, Mapping):
            raise InputValidationError(
                f"comparison_regions[{idx}] must be a mapping",
                error_code="INVALID_PARAMETER",
            )
        rid = str(reg.get("region_id") or f"region_{idx + 1}").strip()
        iz = resolve_layer_index(reg.get("layer"), cu_layers, allow_none=False)
        rx = _require_finite_real(reg.get("x_mm"), f"comparison_regions[{idx}].x_mm")
        ry = _require_finite_real(reg.get("y_mm"), f"comparison_regions[{idx}].y_mm")
        rad = _require_nonneg_finite(reg.get("radius_mm", 0.0), f"comparison_regions[{idx}].radius_mm")

        dist2 = (ys_c[:, None] - ry) ** 2 + (xs_c[None, :] - rx) ** 2
        sel = dist2 <= (rad * rad + 1e-12)
        if not np.any(sel):
            iy_min, ix_min = divmod(int(np.argmin(dist2)), nx)
            sel = np.zeros((ny, nx), dtype=bool)
            sel[iy_min, ix_min] = True

        entry: dict[str, Any] = {
            "region_id": rid,
            "layer": str(cu_layers[iz].name),
            "x_mm": float(rx),
            "y_mm": float(ry),
            "radius_mm": float(rad),
        }

        n_cells = int(np.sum(sel))
        if dt_3d is not None:
            vals_t = dt_3d[iz][sel]
            entry["delta_t_mean_k"] = float(np.mean(vals_t))
            entry["delta_t_max_k"] = float(np.max(vals_t))

        if v_3d is not None:
            if masks is not None:
                if masks.has_labeled_nets and active_net_name:
                    nid = masks.net_name_to_id.get(active_net_name, 0)
                    rail_mask = (masks.net_grid[iz] == nid) if nid > 0 else masks.cu_mask[iz]
                else:
                    rail_mask = masks.cu_mask[iz]
            else:
                rail_mask = np.ones((ny, nx), dtype=bool)

            sel_el = sel & rail_mask
            if not np.any(sel_el):
                if np.any(rail_mask):
                    dist2_m = np.where(rail_mask, dist2, np.inf)
                    iy_m, ix_m = divmod(int(np.argmin(dist2_m)), nx)
                    sel_el = np.zeros((ny, nx), dtype=bool)
                    sel_el[iy_m, ix_m] = True
                else:
                    sel_el = sel
            n_cells = int(np.sum(sel_el))
            vals_v = v_3d[iz][sel_el]
            entry["delta_v_region_v"] = float(np.mean(vals_v)) - float(v_snk)

        entry["n_cells"] = n_cells
        out.append(entry)
    return out


@dataclass
class MultiphysicsCaseSpec:
    """Canonical, JSON-serializable multiphysics case specification."""

    workflow: str
    board: dict[str, Any]
    materials: dict[str, Any]
    heat_sources: list[dict[str, Any]]
    electrical: dict[str, Any]
    thermal_boundaries: dict[str, Any]
    waveform: dict[str, Any]
    mesh: dict[str, Any]
    tolerances: dict[str, Any]
    schema_version: str = CASE_SCHEMA_VERSION
    case_id: str = ""
    solver_version: str = _EPRJPHYS_VERSION
    comparison_regions: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.workflow not in VALID_WORKFLOWS:
            raise InputValidationError(
                f"Invalid workflow {self.workflow!r}; expected one of {sorted(VALID_WORKFLOWS)}",
                error_code="INVALID_WORKFLOW",
            )
        if not self.case_id:
            self.case_id = self.compute_digest()

    def _canonical_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "schema_version": self.schema_version,
            "workflow": self.workflow,
            "board": self.board,
            "materials": self.materials,
            "heat_sources": self.heat_sources,
            "electrical": self.electrical,
            "thermal_boundaries": self.thermal_boundaries,
            "waveform": self.waveform,
            "mesh": self.mesh,
            "tolerances": self.tolerances,
            "solver_version": self.solver_version,
        }
        if self.comparison_regions:
            body["comparison_regions"] = self.comparison_regions
        return body

    def compute_digest(self) -> str:
        def _normalize_for_digest(obj: Any) -> Any:
            if isinstance(obj, bool):
                return obj
            if isinstance(obj, float):
                if math.isfinite(obj) and obj.is_integer() and abs(obj) < 1e15:
                    return int(obj)
                return obj
            if isinstance(obj, Mapping):
                return {str(k): _normalize_for_digest(v) for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return [_normalize_for_digest(v) for v in obj]
            return obj

        raw = json.dumps(
            _normalize_for_digest(self._canonical_body()),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        d = self._canonical_body()
        d["case_id"] = self.case_id or self.compute_digest()
        d["case_digest"] = self.compute_digest()
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MultiphysicsCaseSpec:
        if not isinstance(data, Mapping) or not data:
            raise InputValidationError(
                "Invalid or empty MultiphysicsCaseSpec",
                error_code="INVALID_CASE_SPEC",
            )
        sv = data.get("schema_version")
        if not isinstance(sv, str) or sv != CASE_SCHEMA_VERSION:
            raise InputValidationError(
                f"Invalid or missing case schema_version {sv!r}",
                error_code="INVALID_CASE_SPEC",
            )
        wf = data.get("workflow")
        if not isinstance(wf, str) or wf not in VALID_WORKFLOWS:
            raise InputValidationError(
                f"Invalid or missing workflow {wf!r}",
                error_code="INVALID_CASE_SPEC",
            )
        for req_sec in ("board", "materials", "thermal_boundaries", "mesh"):
            if not isinstance(data.get(req_sec), Mapping):
                raise InputValidationError(
                    f"Missing or invalid MultiphysicsCaseSpec section {req_sec!r}",
                    error_code="INVALID_CASE_SPEC",
                )
        return cls(
            schema_version=sv,
            case_id=str(data.get("case_id") or ""),
            workflow=wf,
            board=dict(data["board"]),
            materials=dict(data["materials"]),
            heat_sources=[dict(x) for x in (data.get("heat_sources") or [])],
            electrical=dict(data.get("electrical") or {}),
            thermal_boundaries=dict(data["thermal_boundaries"]),
            waveform=dict(data.get("waveform") or {}),
            mesh=dict(data["mesh"]),
            tolerances=dict(data.get("tolerances") or {}),
            solver_version=str(data.get("solver_version") or _EPRJPHYS_VERSION),
            comparison_regions=[dict(x) for x in (data.get("comparison_regions") or [])],
        )


def build_case_spec(
    *,
    workflow: str,
    board: Any,
    board_meta: dict[str, Any],
    cu_layers: Sequence[StackupLayer],
    x0: float,
    y0: float,
    lx_mm: float,
    ly_mm: float,
    nx: int,
    ny: int,
    nz: int,
    heat_sources: list[dict[str, Any]] | None = None,
    current_a: float = 0.0,
    port_mode: str = "explicit",
    ports: list[dict[str, Any]] | None = None,
    t_amb_c: float = 25.0,
    t_init_c: float | None = None,
    h_top_w_m2k: float = 18.0,
    h_bot_w_m2k: float = 18.0,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    rho_cp_cu: float = 3.45e6,
    rho_cp_fr4: float = 1.8e6,
    sigma_cu_s_m: float = 5.8e7,
    sigma_fr4_s_m: float = 1.0e-12,
    tcr_cu_per_k: float = 0.00393,
    t_ref_c: float = 25.0,
    copper_thickness_scale: float = 1.0,
    material_basis: str = "nominal_assumed",
    waveform_kind: str = "step",
    t_end_s: float = 0.0,
    n_steps: int = 1,
    t_on_s: float | None = None,
    duty_cycle: float | None = None,
    segments: list[dict[str, Any]] | None = None,
    time_scheme: str = "backward_euler",
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    linear_tol: float = 1e-11,
    linear_max_iter: int = 1200,
    picard_tol_k: float = 1e-4,
    max_picard: int = 20,
    picard_damping: float = 0.5,
    energy_rel_tol: float = 1e-10,
    kcl_rel_tol: float = 1e-10,
    comparison_regions: Sequence[Mapping[str, Any]] | None = None,
) -> MultiphysicsCaseSpec:
    """Build a canonical MultiphysicsCaseSpec from resolved board and solver parameters."""
    ordered_stackup = sorted(
        list(getattr(board, "stackup", None) or []),
        key=lambda ly: int(getattr(ly, "index", 0) or 0),
    )
    if not ordered_stackup:
        ordered_stackup = list(cu_layers)
    board_dict = {
        "filename": board_meta["filename"],
        "file_sha256": board_meta["file_sha256"],
        "board_index": int(board_meta["board_index"]),
        "source_eda": board_meta["source_eda"],
        "units": {
            "length": "mm",
            "thickness": "m",
            "power": "W",
            "current": "A",
            "temperature": "C",
            "time": "s",
        },
        "bounds_mm": [round(x0, 6), round(x0 + lx_mm, 6), round(y0, 6), round(y0 + ly_mm, 6)],
        "stackup": [
            {
                "index": int(getattr(ly, "index", idx + 1) or (idx + 1)),
                "name": str(getattr(ly, "name", f"Layer_{idx + 1}")),
                "kind": str(getattr(ly, "kind", "copper")),
                "thickness_m": float(getattr(ly, "thickness_m", 35e-6) or 35e-6),
                "material": str(getattr(ly, "material", "copper") or "copper"),
            }
            for idx, ly in enumerate(ordered_stackup)
        ],
    }
    materials_dict = {
        "k_cu_w_mk": float(k_cu),
        "k_fr4_xy_w_mk": float(k_fr4_xy),
        "k_fr4_z_w_mk": float(k_fr4_z),
        "rho_cp_cu_j_m3k": float(rho_cp_cu),
        "rho_cp_fr4_j_m3k": float(rho_cp_fr4),
        "sigma_cu_s_m": float(sigma_cu_s_m),
        "sigma_fr4_s_m": float(sigma_fr4_s_m),
        "tcr_cu_per_k": float(tcr_cu_per_k),
        "t_ref_c": float(t_ref_c),
        "copper_thickness_scale": float(copper_thickness_scale),
        "material_basis": str(material_basis),
    }
    electrical_dict = {
        "current_a": float(current_a),
        "port_mode": str(port_mode),
        "ports": list(ports or []),
    }
    thermal_dict = {
        "t_amb_c": float(t_amb_c),
        "t_init_c": float(t_amb_c if t_init_c is None else t_init_c),
        "h_top_w_m2k": float(h_top_w_m2k),
        "h_bot_w_m2k": float(h_bot_w_m2k),
        "edge_clamps": [],
    }
    wf_dict = {
        "kind": str(waveform_kind),
        "t_end_s": float(t_end_s),
        "n_steps": int(n_steps),
        "duty_cycle": None if duty_cycle is None else float(duty_cycle),
        "t_on_s": None if t_on_s is None else float(t_on_s),
        "segments": list(segments or []),
    }
    mesh_dict = {
        "nx": int(nx),
        "ny": int(ny),
        "nz": int(nz),
        "time_scheme": str(time_scheme),
        "memory_budget_mb": float(memory_budget_mb),
        "low_precision_opt_in": bool(low_precision_opt_in),
    }
    tol_dict = {
        "linear_tol": float(linear_tol),
        "linear_max_iter": int(linear_max_iter),
        "picard_tol_k": float(picard_tol_k),
        "max_picard": int(max_picard),
        "picard_damping": float(picard_damping),
        "energy_rel_tol": float(energy_rel_tol),
        "kcl_rel_tol": float(kcl_rel_tol),
    }
    return MultiphysicsCaseSpec(
        workflow=workflow,
        board=board_dict,
        materials=materials_dict,
        heat_sources=list(heat_sources or []),
        electrical=electrical_dict,
        thermal_boundaries=thermal_dict,
        waveform=wf_dict,
        mesh=mesh_dict,
        tolerances=tol_dict,
        comparison_regions=[dict(x) for x in (comparison_regions or [])],
    )


def compare_case_recomputation(
    original_payload: Mapping[str, Any],
    recomputed_result: Mapping[str, Any],
    *,
    board_sha256_actual: str | None = None,
) -> dict[str, Any]:
    """Compare an exported case summary against a fresh recomputation without mixing cases."""
    orig_spec = MultiphysicsCaseSpec.from_dict(original_payload.get("case_spec") or original_payload)
    orig_digest = str(original_payload.get("case_digest") or orig_spec.compute_digest())
    new_spec_raw = recomputed_result.get("case_spec") or {}
    new_digest = str(new_spec_raw.get("case_digest") or "")

    expected_board_sha = str(orig_spec.board.get("file_sha256") or "")
    board_sha_matches = (
        True
        if not expected_board_sha or not board_sha256_actual
        else expected_board_sha == board_sha256_actual
    )
    matches_digest = bool(orig_digest and new_digest and orig_digest == new_digest)

    orig_summary = dict(original_payload.get("result_summary") or original_payload.get("result") or {})
    numeric_keys = (
        "t_max_voxel_c",
        "t_end_max_c",
        "t_max_c",
        "v_drop_v",
        "v_drop_hot_v",
        "r_dc_ohm",
        "r_hot_ohm",
        "total_power_w",
        "p_joule_w",
        "energy_err_rel",
        "kcl_err_rel",
    )
    deltas: dict[str, float] = {}
    for k in numeric_keys:
        if k in orig_summary and k in recomputed_result:
            v0 = orig_summary[k]
            v1 = recomputed_result[k]
            if _is_finite_real(v0) and _is_finite_real(v1):
                deltas[k] = float(v1) - float(v0)

    return {
        "original_digest": orig_digest,
        "recomputed_digest": new_digest,
        "matches_digest": matches_digest,
        "board_sha256_matches": board_sha_matches,
        "original": orig_summary,
        "recomputed": {k: recomputed_result[k] for k in numeric_keys if k in recomputed_result},
        "deltas": deltas,
    }
