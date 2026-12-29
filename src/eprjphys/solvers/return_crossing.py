"""KCL-neutral image ports and independent single-barrel trials on the return lattice."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from shapely.geometry import Point

from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.mesh_25d import (
    ViaSpec,
    via_stencils,
)
from eprjphys.solvers.mesh_geometry import to_polygon_geom
from eprjphys.solvers.return_geometry import BoardReturnPathCrossing, _ForeignObstacleIndex
from eprjphys.solvers.return_voids import compute_gap_defect_roi

if TYPE_CHECKING:
    from eprjphys.solvers.gnd_field_assembly import GndMesh


def crossing_defect_roi(crossing: BoardReturnPathCrossing) -> dict:
    """Populate tight localized defect coordinates and padded zoom_box_mil for a crossing."""
    extra_pts = [(v.x_mm, v.y_mm) for v in getattr(crossing, "antipad_vias", ()) or ()]
    return compute_gap_defect_roi(
        crossing.start_mm,
        crossing.end_mm,
        float(crossing.length_mm),
        extra_points_mm=extra_pts,
    )


@dataclass(frozen=True, slots=True)
class ImageNetwork:
    """Frequency-specific AC solve and via law in physical node coordinates."""

    mesh: GndMesh
    gnd: str
    frequency_hz: float
    floating: np.ndarray
    solve: Callable[[np.ndarray], np.ndarray]
    via_impedance: Callable[[float, float, float], complex]


def _image_port(mesh, crossing, n):
    """Project +1 A downstream and -1 A upstream onto the two local reference banks."""
    names = mesh.layer_names
    layers = (crossing.ref_layer, crossing.end_ref_layer or crossing.ref_layer)
    direction = np.subtract(crossing.end_mm, crossing.start_mm, dtype=float)
    length = np.linalg.norm(direction)
    if length:
        direction /= length
    elif not crossing.end_ref_layer:
        raise ValueError("missing_reference_transition")
    signal_layers = crossing.layer.split("->")
    src = np.zeros(n)
    ports = []
    for sign, layer, point, sig in zip(
        (-1, 1),
        layers,
        (crossing.start_mm, crossing.end_mm),
        (signal_layers[0], signal_layers[-1]),
        strict=True,
    ):
        li = names.index(layer)
        h = abs(mesh.layer_z_mm[li] - mesh.layer_z_mm[names.index(sig)])
        pitch = max(mesh.dx_mm, mesh.dy_mm)
        width = max(h, crossing.trace_width_mm / 2, pitch / 2)
        # Prefer the actual reference under the projected trace. A transition may terminate
        # on a power plane. Such a port can only close through physical AC branches.
        nodes = np.where(mesh.node_id[li] >= 0, mesh.node_id[li], mesh.planes.nodes[li])
        rows, cols = np.nonzero(nodes >= 0)
        dx = mesh.x_coords_mm[cols] - point[0]
        dy = mesh.y_coords_mm[rows] - point[1]
        along = sign * (dx * direction[0] + dy * direction[1])
        d2 = dx**2 + dy**2
        eligible = d2 <= (1.6 * pitch + max(0.6, crossing.trace_width_mm)) ** 2
        if length:
            eligible &= along >= -1e-8
        if not eligible.any():
            raise ValueError("no_local_reference")
        near = int(np.argmin(np.where(eligible, d2, np.inf)))
        rails = mesh.planes.rail_id[li, rows, cols]
        eligible &= rails == rails[near]
        if length:
            eligible &= along <= along[near] + 0.6 * pitch
        else:
            eligible &= d2 <= (math.sqrt(d2[near]) + pitch) ** 2
        idx = nodes[rows[eligible], cols[eligible]]
        kernel = 1 / (width**2 + d2[eligible])
        src[idx] += sign * kernel / kernel.sum()
        ports.append(int(nodes[rows[near], cols[near]]))
    if ports[0] == ports[1] or not np.isclose(abs(src).sum(), 2):
        raise ValueError("unresolved_image_ports")
    return src, ports


def _probe_node(mesh, probe, ports):
    if probe is None:
        for node in reversed(ports):
            if node < mesh.n_gnd_nodes:
                return node
        raise ValueError("no_ground_probe")
    name, x, y = probe
    li = mesh.layer_names.index(name)
    r, c = np.nonzero(mesh.active_mask[li])
    if not len(r):
        raise ValueError("no_ground_probe")
    d = np.hypot(mesh.x_coords_mm[c] - x, mesh.y_coords_mm[r] - y)
    nearest = int(d.argmin())
    if d[nearest] > max(mesh.dx_mm, mesh.dy_mm):
        raise ValueError("probe_outside_copper")
    return int(mesh.node_id[li, r[nearest], c[nearest]])


def _candidate(network, crossing, pours, obstacles, board):
    """Require real ground at both contacts. A single via cannot bridge a planar gap alone."""
    mesh, gnd = network.mesh, network.gnd
    x, y = crossing.suggested_stitching_via_mm
    pt = Point(x, y)
    if crossing.stitching_net != gnd:
        raise ValueError("not_ground_stitch")
    covered = [
        name for name in mesh.layer_names if any(geom.covers(pt) for geom in pours.get(name, ()))
    ]
    if len(covered) < 2 or crossing.ref_layer not in covered:
        raise ValueError("insufficient_ground_contacts")
    if obstacles.blocks_point(pt, gnd, mesh.layer_names) or any(
        math.hypot(v.x_mm - x, v.y_mm - y) < (crossing.candidate_pad_mm + v.pad_mm) / 2
        for v in board.vias
    ):
        raise ValueError("candidate_obstructed")
    spec = ViaSpec(
        x,
        y,
        crossing.candidate_drill_mm,
        covered[0],
        covered[-1],
        pad_mm=crossing.candidate_pad_mm,
        net=gnd,
    )
    mask = mesh.copper_mask.copy()
    for li, name in enumerate(mesh.layer_names):
        if name not in covered:
            mask[li] = False
    u, v, (meta,) = via_stencils(
        [spec],
        mesh.layer_names,
        mesh.layer_z_mm,
        mesh.x_coords_mm,
        mesh.y_coords_mm,
        mesh.dx_mm,
        mesh.dy_mm,
        mask,
        mesh.node_id,
    )
    if not len(u) or len(meta.segments) + 1 != len(covered):
        raise ValueError("unresolved_via_contacts")
    if len(u) > 64:
        raise ValueError("too_many_via_contacts")
    z = np.empty(len(u), complex)
    for seg in meta.segments:
        z[seg.edge_start : seg.edge_end] = len(seg.u_cells) * network.via_impedance(
            spec.drill_mm, seg.seg_len_m, spec.plating_m
        )
    return u, v, z, covered


def _metrics(voltage, source, probe, omega, planes, cut):
    loop = source @ voltage
    transfer = voltage[probe]
    # Signed AC flux out of one bank, not the sum of absolute capacitor currents.
    displacement = 1j * omega * planes.cap_f * (voltage[planes.cap_u] - voltage[planes.cap_v])
    return {
        "loop_nh": float(loop.imag * 1e9 / omega),
        "reactance": "capacitive" if loop.imag < 0 else "inductive",
        "loop_mohm": float(abs(loop) * 1e3),
        "transfer_mohm": float(abs(transfer) * 1e3),
        "transfer_real_mohm": float(transfer.real * 1e3),
        "transfer_imag_mohm": float(transfer.imag * 1e3),
        "displacement_ma_per_a": float(abs(cut @ displacement) * 1e3),
    }


def _cut(mesh, crossing):
    """Select the upstream bank of the split or the departing reference layer."""
    coords = np.vstack((mesh.active_coords, mesh.planes.coords))
    bank = coords[:, 0] == mesh.layer_names.index(crossing.ref_layer)
    if not crossing.end_ref_layer:
        a, b = np.asarray(crossing.start_mm), np.asarray(crossing.end_mm)
        mid = (a + b) / 2
        d = b - a
        bank &= (mesh.x_coords_mm[coords[:, 2]] - mid[0]) * d[0] + (
            mesh.y_coords_mm[coords[:, 1]] - mid[1]
        ) * d[1] < 0
    flag = bank.astype(float)
    return flag[mesh.planes.cap_u] - flag[mesh.planes.cap_v]


def solve_image_ports(
    board: BoardGeometry,
    crossings: Sequence[BoardReturnPathCrossing],
    network: ImageNetwork,
    probe: tuple[str, float, float] | None,
) -> list[dict]:
    """Apply equal and opposite image currents to a pre-factored physical AC network."""
    mesh, gnd, freq = network.mesh, network.gnd, network.frequency_hz
    out = [
        {
            "frequency_hz": freq,
            "status": "geometry_only",
            **crossing_defect_roi(c),
            "defect_roi": crossing_defect_roi(c),
        }
        for c in crossings
    ]
    n = len(network.floating)
    pours = {}
    for poly in board.polygons:
        if poly.net == gnd:
            pours.setdefault(poly.layer, []).append(to_polygon_geom(poly))
    obstacles = _ForeignObstacleIndex(board)

    def location(node):
        li, r, c = mesh.active_coords[node]
        return [mesh.layer_names[li], float(mesh.x_coords_mm[c]), float(mesh.y_coords_mm[r])]

    for crossing, result in zip(crossings, out, strict=True):
        try:
            src, ports = _image_port(mesh, crossing, n)
            probe_id = _probe_node(mesh, probe, ports)
            if network.floating[src != 0].any() or network.floating[probe_id]:
                raise ValueError("floating_reference")
            baseline = network.solve(src[:, None].astype(complex))[:, 0]
            cut = _cut(mesh, crossing)
            omega = 2 * math.pi * freq
            before = _metrics(baseline, src, probe_id, omega, mesh.planes, cut)
            result.update(
                status="baseline_only",
                before=before,
                probe=location(probe_id),
                reference=location(mesh.ref_gnd_nodes[0]),
                dx_mm=mesh.dx_mm,
                reference_layers=[crossing.ref_layer, crossing.end_ref_layer or crossing.ref_layer],
            )
            u, v, z, covered = _candidate(network, crossing, pours, obstacles, board)
            if network.floating[np.r_[u, v]].any():
                raise ValueError("floating_via_contact")
            incidence = np.zeros((n, len(u)), complex)
            incidence[u, np.arange(len(u))] = 1
            incidence[v, np.arange(len(v))] = -1
            response = network.solve(incidence)
            small = np.diag(z) + response[u] - response[v]
            if np.linalg.cond(small) > 1e10:
                raise ValueError("ill_conditioned_via")
            currents = np.linalg.solve(small, baseline[u] - baseline[v])
            updated = baseline - response @ currents
            if (
                not np.isfinite(updated).all()
                or np.max(abs((updated[u] - updated[v]) / z - currents)) > 1e-7
            ):
                raise ValueError("unbalanced_via")
            after = _metrics(updated, src, probe_id, omega, mesh.planes, cut)
            result.update(
                status="compared",
                after=after,
                via={
                    "net": gnd,
                    "layers": covered,
                    "drill_mm": crossing.candidate_drill_mm,
                    "pad_mm": crossing.candidate_pad_mm,
                },
                saved_loop_nh=before["loop_nh"] - after["loop_nh"],
                saved_transfer_mohm=before["transfer_mohm"] - after["transfer_mohm"],
            )
        except (ValueError, np.linalg.LinAlgError) as exc:
            result["reason"] = str(exc)
    return out
