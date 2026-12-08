"""Zero-dependency local CORS/PNA HTTP bridge for JLC EDA Pro 4.1+ extensions.

Binds by default to `127.0.0.1:49620` using Python stdlib `ThreadingHTTPServer`,
caches parsed `BoardGeometry` instances by SHA-256 `board_token` in a thread-safe
LRU cache, and exposes `/health`, `/api/v1/inspect`, and `/api/v1/analyze`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import importlib.util
import json
import math
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np

from eprjphys import __version__
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.core.intent import PowerIntent, draft_power_intent_from_board
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.patching.models import PatchKind
from eprjphys.solvers.dc_ir_25d import DcIr25DResult, solve_dc_ir_from_board
from eprjphys.solvers.return_path import scan_board_return_paths
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import check_via_currents

DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 49620
MAX_BODY_BYTES: int = 100 * 1024 * 1024  # 100 MiB
ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".epro2", ".epcb2", ".epru"})
MM_TO_MIL: float = 1.0 / MIL_TO_MM  # 39.37007874015748
DEFAULT_ZOOM_HALF_SPAN_MIL: float = 120.0
MAX_HEATMAP_DIM: int = 128

_NATIVE_VIA_PATCH_KINDS: frozenset[PatchKind] = frozenset(
    {
        PatchKind.ADD_CURRENT_VIA,
        PatchKind.ADD_THERMAL_VIA,
        PatchKind.ADD_STITCHING_VIA,
    }
)


class BoardTokenNotFoundError(KeyError):
    """Raised when an unknown or LRU-evicted board_token is requested."""


@dataclass(slots=True)
class CachedBoardEntry:
    board_token: str
    filename: str
    board: BoardGeometry
    intent: PowerIntent
    intent_dict: dict[str, Any]


class BoardCache:
    """Thread-safe in-memory LRU cache of parsed boards keyed by SHA-256 token."""

    def __init__(self, max_entries: int = 4) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        self._max_entries = int(max_entries)
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, CachedBoardEntry] = OrderedDict()

    def get(self, token: str) -> CachedBoardEntry | None:
        with self._lock:
            entry = self._entries.get(token)
            if entry is not None:
                self._entries.move_to_end(token)
            return entry

    def put(self, entry: CachedBoardEntry) -> None:
        with self._lock:
            self._entries[entry.board_token] = entry
            self._entries.move_to_end(entry.board_token)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def _mm_to_mil(val_mm: float) -> float:
    return round(float(val_mm) * MM_TO_MIL, 2)


def _zoom_box_mil(
    x_mm: float,
    y_mm: float,
    half_span_mil: float = DEFAULT_ZOOM_HALF_SPAN_MIL,
) -> list[float]:
    """Return `[left, right, top, bottom]` in mils around `(x_mm, y_mm)`."""
    xm = float(x_mm) * MM_TO_MIL
    ym = float(y_mm) * MM_TO_MIL
    return [
        round(xm - half_span_mil, 2),
        round(xm + half_span_mil, 2),
        round(ym + half_span_mil, 2),
        round(ym - half_span_mil, 2),
    ]


def _sanitize_upload_filename(raw_name: str | None) -> str:
    """Strip path components and enforce allowed JLC EDA file extensions."""
    candidate = (raw_name or "").strip().replace("\\", "/")
    basename = Path(candidate).name if candidate else "board.epro2"
    if basename in {"", ".", ".."}:
        raise ValueError("Uploaded filename is invalid.")
    suffix = Path(basename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise ValueError(f"Unsupported file extension '{suffix or '<none>'}'; expected {allowed}.")
    # Allow only safe ASCII/word/dot/dash/space characters inside temp directory.
    safe_stem = "".join(ch if (ch.isalnum() or ch in "._- ") else "_" for ch in Path(basename).stem)
    safe_stem = safe_stem.strip() or "board"
    return f"{safe_stem}{suffix}"


def _solver_stack_status() -> dict[str, bool]:
    pkgs = ("numpy", "scipy", "shapely", "yaml", "pyamg", "skfem", "scikit_fem", "pyclipper")
    found = {name: importlib.util.find_spec(name) is not None for name in pkgs}
    return {
        "numpy": found["numpy"],
        "scipy": found["scipy"],
        "shapely": found["shapely"],
        "pyyaml": found["yaml"],
        "pyamg": found["pyamg"],
        "scikit_fem": found["skfem"] or found["scikit_fem"],
        "pyclipper": found["pyclipper"],
    }


def _board_bbox_list(board: BoardGeometry) -> list[float]:
    bbox = board.bounding_box_mm()
    if bbox is None:
        return [0.0, 0.0, 0.0, 0.0]
    return [round(float(v), 3) for v in bbox]


def _build_rails_payload(
    board: BoardGeometry,
    intent: PowerIntent,
) -> tuple[list[dict[str, Any]], str | None]:
    """Build rail choices with `analyzable` flags and pick the best default rail net."""
    from eprjphys.cli.main import _pick_default_rail

    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    rails_out: list[dict[str, Any]] = []
    seen_nets: set[str] = set()

    for rail in intent.rails:
        seen_nets.add(rail.net)
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(rail.net) if p.refdes))
        analyzable = (rail.net in copper_nets) and (len(pad_refs) >= 2)
        src_refs = (
            [r for r in rail.source_refs if r in pad_refs]
            or (pad_refs[:1] if pad_refs else [])
        )
        load_refs = [r for r in rail.load_refs if r in pad_refs and r not in src_refs]
        if not load_refs:
            load_refs = [r for r in pad_refs if r not in src_refs]
        rails_out.append(
            {
                "net": rail.net,
                "source_refs": src_refs,
                "load_refs": load_refs,
                "nominal_voltage_v": (
                    float(rail.nominal_voltage_v) if rail.nominal_voltage_v is not None else 3.3
                ),
                "max_current_a": (
                    float(rail.max_current_a) if rail.max_current_a is not None else 1.0
                ),
                "analyzable": analyzable,
            }
        )

    # Ensure analyzable copper nets are still selectable even if not named like power rails.
    if not any(item["analyzable"] for item in rails_out):
        for net_name in sorted(copper_nets):
            if net_name in seen_nets:
                continue
            pad_refs = list(
                dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes)
            )
            if len(pad_refs) >= 2:
                rails_out.append(
                    {
                        "net": net_name,
                        "source_refs": [pad_refs[0]],
                        "load_refs": pad_refs[1:],
                        "nominal_voltage_v": 3.3,
                        "max_current_a": 1.0,
                        "analyzable": True,
                    }
                )

    default_rail: str | None = None
    try:
        picked_net, *_ = _pick_default_rail(board, intent)
        default_rail = picked_net
    except ValueError:
        first_ok = next((r["net"] for r in rails_out if r["analyzable"]), None)
        default_rail = first_ok or (rails_out[0]["net"] if rails_out else None)

    return rails_out, default_rail


def _downsample_grid_2d(
    grid: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    max_dim: int = MAX_HEATMAP_DIM,
) -> tuple[np.ndarray, float, float]:
    """Block-max downsample a 2D field to `<= max_dim` per axis while preserving NaN voids."""
    ny, nx = grid.shape
    sy = max(1, math.ceil(ny / max_dim))
    sx = max(1, math.ceil(nx / max_dim))
    if sy == 1 and sx == 1:
        return grid, dx_mm, dy_mm

    out_ny = math.ceil(ny / sy)
    out_nx = math.ceil(nx / sx)
    out = np.full((out_ny, out_nx), np.nan, dtype=np.float64)
    for r in range(out_ny):
        r0 = r * sy
        r1 = min(ny, r0 + sy)
        for c in range(out_nx):
            c0 = c * sx
            c1 = min(nx, c0 + sx)
            block = grid[r0:r1, c0:c1]
            valid = block[np.isfinite(block)]
            if valid.size > 0:
                out[r, c] = float(np.max(valid))
    return out, dx_mm * sx, dy_mm * sy


def _flatten_grid_rounded(grid: np.ndarray) -> list[float | None]:
    flat = grid.ravel()
    result: list[float | None] = []
    for val in flat:
        fval = float(val)
        result.append(round(fval, 2) if math.isfinite(fval) else None)
    return result


def _build_heatmaps_payload(
    ir_res: DcIr25DResult,
    coupled_res: CoupledElectroThermal25DResult | None,
) -> list[dict[str, Any]]:
    x0 = float(ir_res.x_coords_mm[0]) - 0.5 * float(ir_res.dx_mm)
    y0 = float(ir_res.y_coords_mm[0]) - 0.5 * float(ir_res.dy_mm)
    thermal_by_layer: dict[str, np.ndarray] = {}
    if coupled_res is not None:
        th = coupled_res.thermal_result
        for idx, lname in enumerate(th.layer_names):
            thermal_by_layer[lname] = th.temperature_c[idx]

    heatmaps: list[dict[str, Any]] = []
    for idx, lname in enumerate(ir_res.layer_names):
        v_map = ir_res.voltage_v[idx]
        drop_mv = (ir_res.reference_voltage_v - v_map) * 1.0e3
        j_map = ir_res.current_density_a_per_mm2[idx]

        drop_ds, dx_ds, dy_ds = _downsample_grid_2d(drop_mv, ir_res.dx_mm, ir_res.dy_mm)
        j_ds, _, _ = _downsample_grid_2d(j_map, ir_res.dx_mm, ir_res.dy_mm)
        ny_ds, nx_ds = drop_ds.shape

        temp_flat: list[float | None] | None = None
        if lname in thermal_by_layer:
            t_ds, _, _ = _downsample_grid_2d(
                thermal_by_layer[lname], ir_res.dx_mm, ir_res.dy_mm
            )
            if t_ds.shape == (ny_ds, nx_ds):
                temp_flat = _flatten_grid_rounded(t_ds)

        heatmaps.append(
            {
                "layer": lname,
                "nx": int(nx_ds),
                "ny": int(ny_ds),
                "origin_mm": [round(x0, 3), round(y0, 3)],
                "dx_mm": round(float(dx_ds), 4),
                "dy_mm": round(float(dy_ds), 4),
                "drop_mv": _flatten_grid_rounded(drop_ds),
                "j_a_mm2": _flatten_grid_rounded(j_ds),
                "temp_c": temp_flat,
            }
        )
    return heatmaps


def _inspect_board_bytes(
    cache: BoardCache,
    raw_bytes: bytes,
    raw_filename: str | None,
) -> dict[str, Any]:
    if not raw_bytes:
        raise ValueError("Uploaded board payload is empty.")
    safe_name = _sanitize_upload_filename(raw_filename)
    board_token = hashlib.sha256(raw_bytes).hexdigest()

    entry = cache.get(board_token)
    if entry is None:
        with tempfile.TemporaryDirectory(prefix="eprjphys_bridge_") as tmpdir:
            tmp_path = Path(tmpdir) / safe_name
            tmp_path.write_bytes(raw_bytes)
            board = load_jlc_board(tmp_path)
        intent = draft_power_intent_from_board(board)
        entry = CachedBoardEntry(
            board_token=board_token,
            filename=safe_name,
            board=board,
            intent=intent,
            intent_dict=asdict(intent),
        )
        cache.put(entry)

    board = entry.board
    rails_payload, default_rail = _build_rails_payload(board, entry.intent)
    layers = [layer.name for layer in board.copper_layers()]
    return {
        "ok": True,
        "board_token": entry.board_token,
        "filename": entry.filename,
        "board_summary": {
            "board_name": board.name,
            "layers": layers,
            "bbox_mm": _board_bbox_list(board),
            "counts": {
                "copper_layers": len(layers),
                "nets": len(board.nets),
                "traces": len(board.traces),
                "vias": len(board.vias),
                "polygons": len(board.polygons),
                "pads": len(board.pads),
                "keepouts": len(board.keepouts),
            },
        },
        "rails": rails_payload,
        "default_rail": default_rail,
    }


def _resolve_cached_rail_inputs(
    entry: CachedBoardEntry,
    req: dict[str, Any],
) -> tuple[str, list[str], list[str], float, float]:
    from eprjphys.cli.main import _pick_default_rail

    board = entry.board
    intent = entry.intent
    net_raw = req.get("net")
    net_str = str(net_raw).strip() if isinstance(net_raw, str) and net_raw.strip() else None

    if net_str is None:
        target_net, auto_src, auto_snk, auto_v, auto_i = _pick_default_rail(board, intent)
    else:
        target_net = net_str
        matching = next((r for r in intent.rails if r.net == net_str), None)
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net_str) if p.refdes))
        auto_src = (
            [r for r in matching.source_refs if r in pad_refs] if matching is not None else []
        ) or (pad_refs[:1] if pad_refs else [])
        auto_snk = (
            [r for r in matching.load_refs if r in pad_refs and r not in auto_src]
            if matching is not None
            else []
        ) or [r for r in pad_refs if r not in auto_src]
        auto_v = (
            float(matching.nominal_voltage_v)
            if (matching and matching.nominal_voltage_v is not None)
            else 3.3
        )
        auto_i = (
            float(matching.max_current_a)
            if (matching and matching.max_current_a is not None)
            else 1.0
        )

    req_src = req.get("source_refs")
    req_snk = req.get("sink_refs")
    srcs = [str(s).strip() for s in req_src if str(s).strip()] if isinstance(req_src, list) else []
    snks = [str(s).strip() for s in req_snk if str(s).strip()] if isinstance(req_snk, list) else []
    final_src = srcs or auto_src
    final_snk = snks or auto_snk
    if not final_src or not final_snk:
        raise ValueError(
            f"Net '{target_net}' requires non-empty source_refs and sink_refs "
            f"(resolved sources={final_src}, sinks={final_snk})."
        )

    v_raw = req.get("voltage_v")
    i_raw = req.get("current_a")
    voltage_v = float(v_raw) if v_raw is not None else auto_v
    current_a = float(i_raw) if i_raw is not None else auto_i
    if current_a <= 0.0:
        raise ValueError("current_a must be positive.")
    return target_net, final_src, final_snk, voltage_v, current_a


def _analyze_cached_board(cache: BoardCache, req: dict[str, Any]) -> dict[str, Any]:
    t0 = time.perf_counter()
    token = str(req.get("board_token") or "").strip()
    if not token:
        raise ValueError("Missing required field 'board_token'.")
    entry = cache.get(token)
    if entry is None:
        raise BoardTokenNotFoundError(
            f"Unknown or evicted board_token '{token}'. Re-run /api/v1/inspect."
        )

    target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(entry, req)
    dx_mm = float(req.get("dx_mm", 0.5))
    if dx_mm <= 0.0:
        raise ValueError("dx_mm must be positive.")
    coupled = bool(req.get("coupled", False))
    skip_return_path = bool(req.get("skip_return_path", False))
    top_n = max(1, int(req.get("top_n", 10)))
    ambient_temp_c = float(req.get("ambient_temp_c", 25.0))
    explicit_sinks = isinstance(req.get("sink_refs"), list) and len(req["sink_refs"]) > 0

    board = entry.board
    coupled_res: CoupledElectroThermal25DResult | None = None
    if coupled:
        coupled_res = solve_coupled_electro_thermal_from_board(
            board,
            target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=voltage_v,
            total_current_a=current_a,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            ambient_temp_c=ambient_temp_c,
            top_n_hotspots=top_n,
            auto_coarsen=True,
            ignore_disconnected_sinks=not explicit_sinks,
        )
        ir_res = coupled_res.final_ir_result
        via_rep = coupled_res.via_check
    else:
        ir_res = solve_dc_ir_from_board(
            board,
            target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=voltage_v,
            total_current_a=current_a,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            temp_c=ambient_temp_c,
            top_n_hotspots=top_n,
            auto_coarsen=True,
            ignore_disconnected_sinks=not explicit_sinks,
        )
        via_rep = check_via_currents(
            ir_res.via_currents,
            ambient_temp_c=ambient_temp_c,
            top_n=top_n,
        )

    rp_rep = None if skip_return_path else scan_board_return_paths(board)

    # Generate Shapely-verified additive patches from solver outputs.
    ir_hs = [
        IrDropHotspot(
            net=target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            current_density_a_per_mm2=h.current_density_a_per_mm2,
            ir_drop_mv=h.ir_drop_mv,
        )
        for h in ir_res.hotspots
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=h.layer,
                x_mm=h.x_mm,
                y_mm=h.y_mm,
                temp_c=h.temperature_c,
                temp_rise_c=h.temp_rise_c,
                net=target_net,
            )
            for h in coupled_res.thermal_result.hotspots
        ]
        if coupled_res is not None
        else []
    )
    via_pad_lookup = {
        (round(v.x_mm, 3), round(v.y_mm, 3)): v.pad_mm for v in ir_res.via_currents
    }
    ov_specs = [
        OverloadedViaSpec(
            net=v.net or target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            drill_mm=v.drill_mm,
            pad_mm=max(
                via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0),
                v.drill_mm + 0.25,
            ),
        )
        for v in via_rep.top_overloaded
        if v.status in {"WARNING", "OVERLOAD"}
    ]
    patch_res = generate_additive_patches(
        board,
        ir_hotspots=ir_hs,
        thermal_hotspots=th_hs,
        overloaded_vias=ov_specs,
        return_path_crossings=rp_rep.crossings[:top_n] if rp_rep is not None else (),
    )

    hotspots_payload = [
        {
            "rank": h.rank,
            "layer": h.layer,
            "x_mm": round(float(h.x_mm), 3),
            "y_mm": round(float(h.y_mm), 3),
            "x_mil": _mm_to_mil(h.x_mm),
            "y_mil": _mm_to_mil(h.y_mm),
            "zoom_box_mil": _zoom_box_mil(h.x_mm, h.y_mm),
            "current_density_a_mm2": round(float(h.current_density_a_per_mm2), 3),
            "drop_mv": round(float(h.ir_drop_mv), 3),
            "reason": (
                f"Peak |J|={h.current_density_a_per_mm2:.1f} A/mm^2, "
                f"IR drop={h.ir_drop_mv:.2f} mV on {h.layer}"
            ),
        }
        for h in ir_res.hotspots[:top_n]
    ]

    vias_payload = []
    for v in via_rep.top_overloaded[:top_n]:
        pad_mm = via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0)
        vias_payload.append(
            {
                "via_id": v.via_id,
                "net": v.net or target_net,
                "x_mm": round(float(v.x_mm), 3),
                "y_mm": round(float(v.y_mm), 3),
                "x_mil": _mm_to_mil(v.x_mm),
                "y_mil": _mm_to_mil(v.y_mm),
                "zoom_box_mil": _zoom_box_mil(v.x_mm, v.y_mm),
                "current_a": round(float(v.abs_current_a), 4),
                "max_current_a": round(float(v.rated_current_a), 4),
                "utilization": round(float(v.utilization), 3),
                "drill_mm": round(float(v.drill_mm), 3),
                "pad_mm": round(float(pad_mm), 3),
            }
        )

    rp_payload = []
    if rp_rep is not None:
        for cr in rp_rep.crossings[:top_n]:
            mx = 0.5 * (cr.start_mm[0] + cr.end_mm[0])
            my = 0.5 * (cr.start_mm[1] + cr.end_mm[1])
            stitch_pt = cr.suggested_stitching_via_mm
            rp_payload.append(
                {
                    "net": cr.net,
                    "layer": cr.layer,
                    "ref_layer": cr.ref_layer,
                    "kind": cr.kind.value,
                    "severity": round(float(cr.severity_score), 3),
                    "x_mm": round(float(mx), 3),
                    "y_mm": round(float(my), 3),
                    "x_mil": _mm_to_mil(mx),
                    "y_mil": _mm_to_mil(my),
                    "zoom_box_mil": _zoom_box_mil(mx, my),
                    "stitch_via_mil": (
                        {
                            "x_mil": _mm_to_mil(stitch_pt[0]),
                            "y_mil": _mm_to_mil(stitch_pt[1]),
                        }
                        if stitch_pt is not None
                        else None
                    ),
                    "message": cr.note,
                }
            )

    patches_payload = []
    for p in patch_res.patches:
        native_ok = p.kind in _NATIVE_VIA_PATCH_KINDS
        if native_ok:
            px_mm = float(p.params["x_mm"])
            py_mm = float(p.params["y_mm"])
            drill_mm = float(p.params.get("drill_mm", 0.3))
            pad_mm = float(p.params.get("pad_mm", max(drill_mm * 2.0, 0.5)))
            hole_mil = max(round(drill_mm * MM_TO_MIL, 2), 4.0)
            diameter_mil = max(round(pad_mm * MM_TO_MIL, 2), round(hole_mil + 4.0, 2))
            if diameter_mil <= hole_mil:
                diameter_mil = round(hole_mil + 4.0, 2)
        else:
            start = p.params.get("start_mm", (0.0, 0.0))
            end = p.params.get("end_mm", (0.0, 0.0))
            px_mm = 0.5 * (float(start[0]) + float(end[0]))
            py_mm = 0.5 * (float(start[1]) + float(end[1]))
            hole_mil = None
            diameter_mil = None

        patches_payload.append(
            {
                "patch_id": p.patch_id,
                "kind": p.kind.value,
                "net": p.net,
                "layer": p.layer,
                "description": p.rationale or f"{p.kind.value} on {p.net} ({p.layer})",
                "x_mil": _mm_to_mil(px_mm),
                "y_mil": _mm_to_mil(py_mm),
                "hole_mil": hole_mil,
                "diameter_mil": diameter_mil,
                "zoom_box_mil": _zoom_box_mil(px_mm, py_mm),
                "native_supported": native_ok,
            }
        )

    downgraded_payload = [
        {
            "candidate_id": d.candidate_id,
            "kind": d.kind.value,
            "net": d.net,
            "layer": d.layer,
            "x_mm": round(float(d.x_mm), 3),
            "y_mm": round(float(d.y_mm), 3),
            "x_mil": _mm_to_mil(d.x_mm),
            "y_mil": _mm_to_mil(d.y_mm),
            "zoom_box_mil": _zoom_box_mil(d.x_mm, d.y_mm),
            "blocking_reason": d.blocking_reason,
            "advice": d.advice,
        }
        for d in patch_res.downgrade_advice
    ]

    max_drop_mv = float(ir_res.max_ir_drop_v) * 1.0e3
    min_voltage_v = float(ir_res.reference_voltage_v - ir_res.max_ir_drop_v)
    peak_temp_c = (
        round(float(coupled_res.thermal_result.peak_temp_c), 3)
        if coupled_res is not None
        else None
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "ok": True,
        "summary": {
            "net": target_net,
            "voltage_v": round(voltage_v, 4),
            "current_a": round(current_a, 4),
            "max_drop_mv": round(max_drop_mv, 3),
            "min_voltage_v": round(min_voltage_v, 5),
            "peak_j_a_per_mm2": round(float(ir_res.peak_current_density_a_per_mm2), 3),
            "peak_temp_c": peak_temp_c,
            "solver_backend": ir_res.solver_used,
            "overloaded_vias_count": int(via_rep.overloaded_count),
            "split_crossings_count": int(rp_rep.total_crossings) if rp_rep is not None else 0,
            "proposed_patches_count": len(patches_payload),
            "skipped_sinks": list(ir_res.skipped_sinks),
            "elapsed_ms": elapsed_ms,
        },
        "bbox_mm": _board_bbox_list(board),
        "layers": [layer.name for layer in board.copper_layers()],
        "hotspots": hotspots_payload,
        "overloaded_vias": vias_payload,
        "return_path_violations": rp_payload,
        "patches": patches_payload,
        "downgraded": downgraded_payload,
        "heatmaps": _build_heatmaps_payload(ir_res, coupled_res),
    }


class BridgeServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server carrying the shared LRU `BoardCache`."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        cache: BoardCache | None = None,
        max_body_bytes: int = MAX_BODY_BYTES,
        quiet: bool = False,
    ) -> None:
        self.board_cache: BoardCache = cache if cache is not None else BoardCache(max_entries=4)
        self.max_body_bytes: int = int(max_body_bytes)
        self.quiet: bool = quiet
        super().__init__(server_address, _BridgeRequestHandler)


class _BridgeRequestHandler(BaseHTTPRequestHandler):
    server: BridgeServer

    def log_message(self, fmt: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Filename")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(
        self,
        status: int,
        exc: Exception | str,
        error_type: str | None = None,
    ) -> None:
        if isinstance(exc, Exception):
            msg = str(exc)
            etype = error_type or type(exc).__name__
        else:
            msg = exc
            etype = error_type or "BridgeError"
        self._send_json(status, {"ok": False, "error": msg, "error_type": etype})

    def _read_chunked_body(self) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            line = self.rfile.readline(65536)
            if not line:
                raise ValueError("Unexpected EOF while reading chunked request body.")
            size_token = line.split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_token, 16)
            except ValueError as exc:
                raise ValueError(f"Invalid chunk size line: {line!r}") from exc
            if chunk_size < 0:
                raise ValueError("Negative chunk size in chunked request body.")
            if chunk_size == 0:
                # Drain optional trailers until blank line.
                while True:
                    trailer = self.rfile.readline(65536)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            total += chunk_size
            if total > self.server.max_body_bytes:
                raise OverflowError(
                    f"Chunked request body exceeds limit ({self.server.max_body_bytes} bytes)."
                )
            data = self.rfile.read(chunk_size)
            if len(data) != chunk_size:
                raise ValueError("Truncated chunk in chunked request body.")
            chunks.append(data)
            crlf = self.rfile.read(2)
            if crlf != b"\r\n":
                raise ValueError("Missing CRLF terminator after chunk data.")
        return b"".join(chunks)

    def _read_body(self) -> bytes:
        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer_encoding:
            return self._read_chunked_body()
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return b""
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0:
            raise ValueError("Content-Length must be non-negative.")
        if length > self.server.max_body_bytes:
            raise OverflowError(
                f"Request body ({length} bytes) exceeds limit ({self.server.max_body_bytes} bytes)."
            )
        return self.rfile.read(length) if length > 0 else b""

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "service": "eprjphys",
                    "version": __version__,
                    "solver_stack": _solver_stack_status(),
                    "cached_boards": len(self.server.board_cache),
                },
            )
            return
        self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            body = self._read_body()
            if path == "/api/v1/inspect":
                self._handle_inspect(body)
                return
            if path == "/api/v1/analyze":
                self._handle_analyze(body)
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}", "NotFound")
        except OverflowError as exc:
            self._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, exc)
        except BoardTokenNotFoundError as exc:
            self._send_error_json(HTTPStatus.NOT_FOUND, exc)
        except (ValueError, json.JSONDecodeError, binascii.Error) as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, exc)
        except Exception as exc:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)

    def _handle_inspect(self, body: bytes) -> None:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype == "application/json":
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object with filename and content_base64.")
            raw_b64 = data.get("content_base64")
            if not isinstance(raw_b64, str) or not raw_b64.strip():
                raise ValueError("Missing required string field 'content_base64'.")
            if "," in raw_b64[:80] and raw_b64.lstrip().lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            raw_bytes = base64.b64decode(raw_b64, validate=True)
            filename = data.get("filename") or self.headers.get("X-Filename")
        else:
            raw_bytes = body
            filename = self.headers.get("X-Filename") or "board.epro2"

        payload = _inspect_board_bytes(self.server.board_cache, raw_bytes, filename)
        self._send_json(HTTPStatus.OK, payload)

    def _handle_analyze(self, body: bytes) -> None:
        if not body:
            raise ValueError("Missing JSON request body for /api/v1/analyze.")
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Analyze payload must be a JSON object.")
        payload = _analyze_cached_board(self.server.board_cache, data)
        self._send_json(HTTPStatus.OK, payload)


def create_bridge_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    cache: BoardCache | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
    quiet: bool = False,
) -> BridgeServer:
    """Instantiate a configured `BridgeServer` (pass `port=0` for an ephemeral test port)."""
    return BridgeServer(
        (host, int(port)),
        cache=cache,
        max_body_bytes=max_body_bytes,
        quiet=quiet,
    )


def run_bridge_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    quiet: bool = False,
) -> int:
    """Start the local HTTP bridge server and block until interrupted (Ctrl+C)."""
    server = create_bridge_server(host=host, port=port, quiet=quiet)
    bound_host, bound_port = server.server_address[:2]
    print(
        json.dumps(
            {
                "ok": True,
                "service": "eprjphys",
                "version": __version__,
                "url": f"http://{bound_host}:{bound_port}",
                "health": f"http://{bound_host}:{bound_port}/health",
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
