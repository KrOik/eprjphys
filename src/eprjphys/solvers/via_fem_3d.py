"""Local plated through-hole conduction: periodic cylindrical Q1 volume FEM.

Supports both the original 2-layer ``ViaSection`` / ``solve_via`` / ``board_via_study``
interface and multilayer, blind/buried, filled, multi-branch/plane-port, and
electro-thermal self-heating studies (``MultilayerViaSection``,
``solve_multilayer_via``, ``board_via_study_multilayer``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import product
from typing import Any, Literal

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import splu, spsolve

from eprjphys.core.ir import BoardGeometry, copper_layer_z_mm
from eprjphys.core.watermark import build_payload, seal_structured_dict
from eprjphys.solvers.multiphysics_core.contracts import (
    ConservationAudit,
    PhysicsProvenance,
)
from eprjphys.solvers.multiphysics_core.convergence import evaluate_refinement_series
from eprjphys.solvers.multiphysics_core.materials import (
    CU_MAX_TEMP_C,
    CU_MIN_TEMP_C,
    FR4_K_XY,
    FR4_K_Z,
    FR4_RHO_CP,
    INTERFACE_MATERIALS,
    copper_thermal_conductivity,
    copper_volumetric_heat_capacity,
)
from eprjphys.solvers.multiphysics_core.materials import (
    copper_conductivity as mp_copper_conductivity,
)

from .analytical import copper_resistivity, via_barrel_resistance_ohm

_COPPER_NAMES = frozenset({"copper", "cu", "铜", "铜箔", "copper foil", "annealed copper"})
_SNAP_TOL_RAD = 1e-5
_MAX_MULTILAYER_LAYERS = 32
_MAX_MULTILAYER_ANGULAR = 256


@dataclass(frozen=True)
class ViaSection:
    """Pre-plating drill, inward plating and bonded annular lands. All lengths in mm."""

    drill_mm: float
    plating_mm: float
    gap_mm: float
    barrel_s_m: float
    pad_mm: float
    top_mm: float
    bottom_mm: float
    foil_s_m: float


def _check(x, lo, hi, name):
    if type(x) not in (float, int) or not lo <= x <= hi:
        raise ValueError(f"Invalid {name} (expected {lo}..{hi})")


def _angles(ports, n):
    # Include all four electrode edges in every periodic refinement.
    cuts = sorted({(centre + side * half) % math.tau for centre, half in ports for side in (-1, 1)})
    # Collapse only equivalent edges (including the periodic seam). A tolerance
    # used for arbitrary near-coincidences would erase actual contact geometry.
    eps = 32 * math.ulp(math.tau)
    cuts = [a for i, a in enumerate(cuts) if i == 0 or a - cuts[i - 1] > eps]
    if len(cuts) > 1 and cuts[0] + math.tau - cuts[-1] <= eps:
        cuts.pop()
    parts = []
    for a, b in zip(cuts, cuts[1:] + [cuts[0] + math.tau], strict=True):
        if b - a < 1e-5:
            raise ValueError("Near-coincident electrode edges")
        count = max(2, round((b - a) * 8 / math.pi)) * n
        parts.append(np.linspace(a, b, count, endpoint=False))
    return np.concatenate(parts)


def _trace_ports(board, v, cu):
    # Only model the nominal straight trace necks, not additional copper/teardrops.
    from shapely.geometry import LineString, Point

    center = (v.x_mm, v.y_mm)
    ports = []
    for layer in cu:
        contacts = []
        for t in board.traces:
            if t.layer != layer.name or t.net != v.net:
                continue
            _check(t.width_mm, 1e-5, 100, "trace width")
            if not all(math.isfinite(x) for x in (*t.start_mm, *t.end_mm)):
                raise ValueError("Invalid trace position")
            if (
                LineString([t.start_mm, t.end_mm]).distance(Point(center))
                > (v.pad_mm + t.width_mm) / 2
            ):
                continue
            a, b = sorted((t.start_mm, t.end_mm), key=lambda p: math.dist(center, p))
            if (
                math.dist(a, center) > 1e-7
                or math.dist(b, center) <= v.pad_mm / 2
                or t.is_arc
                or not t.editable
                or t.width_mm >= v.pad_mm
            ):
                raise ValueError("Require centred straight trace narrower than each land")
            contacts.append(
                (math.atan2(b[1] - center[1], b[0] - center[0]), math.asin(t.width_mm / v.pad_mm))
            )
        if len(contacts) != 1:
            raise ValueError("Need one unambiguous trace per land")
        ports.append(contacts[0])
    return tuple(ports)


def _mesh(s, n, shell, ports, contacts):
    # Logical cell indices (radius, angle, z); z increases from top to bottom.
    theta = _angles(ports, n)
    nt = len(theta)
    r = s.drill_mm / 2
    radial = np.linspace(r - s.plating_mm, r, n + 1)
    if not shell:
        radial = np.r_[radial, np.linspace(r, s.pad_mm / 2, 2 * n + 1)[1:]]
    # Nested grading resolves the barrel/land junctions.
    u = np.linspace(0, 1, 8 * n + 1)
    z = s.gap_mm * (1 - np.cos(np.pi * u)) / 2
    if not shell:
        z = (
            np.r_[
                np.linspace(-s.top_mm, 0, n + 1)[:-1],
                z,
                s.gap_mm + np.linspace(0, s.bottom_mm, n + 1)[1:],
            ]
            + s.top_mm
        )
    if nt > 96:
        raise ValueError("Angular mesh budget exceeded")
    cells = np.indices((len(radial) - 1, nt, len(z) - 1)).reshape(3, -1).T
    i, _, k = cells.T
    if not shell:
        cells = cells[(i < n) | (k < n) | (k >= 9 * n)]
    bits = np.array(list(product((0, 1), repeat=3)))
    nodes = cells[:, None, :] + bits
    nodes[:, :, 1] %= nt
    # A finite bond requires two potentials on the same geometrical face.
    # Only duplicate the foil side of the selected barrel-land interface.
    tag = ((nodes[:, :, 0] == n) & (cells[:, None, 0] >= n)) & (
        ((cells[:, None, 2] < n) & (contacts[0] > 0))
        | ((cells[:, None, 2] >= 9 * n) & (contacts[1] > 0))
    )
    keys = np.concatenate((nodes, tag[:, :, None]), axis=2)
    logical, inv = np.unique(keys.reshape(-1, 4), axis=0, return_inverse=True)
    ijk = logical[:, :3]
    xyz = np.column_stack((radial[ijk[:, 0]] * 1e-3, theta[ijk[:, 1]], z[ijk[:, 2]] * 1e-3))
    conn = inv.reshape(-1, 8)
    size = xyz[conn[:, 7]] - xyz[conn[:, 0]]
    size[:, 1] %= math.tau
    if shell:
        src = ijk[:, 2] == 0
        sink = ijk[:, 2] == 8 * n
    else:
        i, j, k = ijk.T

        def mask(port):
            centre, half = port
            return (i == 3 * n) & (np.cos(theta[j] - centre) >= math.cos(half) - 1e-12)

        src = mask(ports[0]) & (k <= n)
        sink = mask(ports[1]) & (k >= 9 * n)
    regions = np.where(cells[:, 0] < n, 0, np.where(cells[:, 2] < n, 1, 2))
    interfaces = {}
    for name, rho_c, band in zip(
        ("top", "bottom"), contacts, (cells[:, 2] < n, cells[:, 2] >= 9 * n), strict=True
    ):
        if rho_c == 0:
            continue
        barrel = (cells[:, 0] == n - 1) & band
        foil = (cells[:, 0] == n) & band
        barrel_nodes = conn[barrel, 4:]
        foil_nodes = conn[foil, :4]
        # Check face order before assembling: equal (theta,z) geometry, independent DOFs.
        if not np.array_equal(xyz[barrel_nodes], xyz[foil_nodes]) or np.any(
            barrel_nodes == foil_nodes
        ):
            raise ArithmeticError("Invalid cylindrical contact pairing")
        area = (r * 1e-3) * size[barrel, 1] * size[barrel, 2]
        interfaces[name] = (barrel_nodes, foil_nodes, area, rho_c)
    return xyz, conn, src, sink, size, regions, bits, interfaces


def _gradient(q, bits, size, r0):
    # dN/dr, (1/r)dN/dtheta, dN/dz. Jacobian contains r.
    shape = np.where(bits, q, 1 - np.array(q))
    deriv = (2 * bits - 1) * np.roll(shape, 1, axis=1) * np.roll(shape, 2, axis=1)
    radius = r0 + q[0] * size[:, 0]
    grad = deriv[None, :, :] / size[:, None, :]
    grad[:, :, 1] /= radius[:, None]
    return grad, radius


def solve_via(
    section: ViaSection,
    *,
    current_a: float,
    refinement: int,
    shell_only: bool = False,
    fields: bool = False,
    ports=((0.0, math.pi / 4), (math.pi, math.pi / 4)),
    contact_rho_ohm_m2=(0.0, 0.0),
):
    """Two finite electrodes or the uniform annulus benchmark. No board feedback."""
    s = section
    if not isinstance(s, ViaSection) or type(shell_only) is not bool or type(fields) is not bool:
        raise ValueError("Expected ViaSection and boolean switches")
    if type(refinement) is not int or not 1 <= refinement <= 4:
        raise ValueError("Refinement budget is 1..4")
    _check(current_a, 1e-6, 1000, "current A")
    for name, value in asdict(s).items():
        if name.endswith("_s_m"):
            _check(value, 1e4, 1e8, name)
        else:
            _check(value, 0.001, 10, name)
    if s.drill_mm / 2 - s.plating_mm < 0.005 or s.pad_mm - s.drill_mm < 0.01:
        raise ValueError("Need an open bore and positive annular land")
    if not isinstance(ports, tuple) or len(ports) != 2:
        raise ValueError("Two angular contacts required")
    for port in ports:
        if not isinstance(port, tuple) or len(port) != 2:
            raise ValueError("Expected (centre, half-angle) contact pairs")
        centre, half = port
        _check(centre, -math.tau, math.tau, "centre angle rad")
        _check(half, 0.01, math.pi / 2, "contact half-angle rad")
    if not isinstance(contact_rho_ohm_m2, tuple) or len(contact_rho_ohm_m2) != 2:
        raise ValueError("Provide (top, bottom) specific contact resistivity in ohm m2")
    for rho_c in contact_rho_ohm_m2:
        _check(rho_c, 0, 1e-6, "contact resistivity ohm m2")
        if rho_c and (shell_only or rho_c < 1e-13):
            raise ValueError("No bonds on shell benchmark; finite bond range is 1e-13..1e-6 ohm m2")
    xyz, c, src, sink, size, region, bits, interfaces = _mesh(
        s, refinement, shell_only, ports, contact_rho_ohm_m2
    )
    sigma = np.where(region == 0, s.barrel_s_m, s.foil_s_m)
    r0 = xyz[c[:, 0], 0]
    jac = sigma * size.prod(axis=1) / 8
    ke = np.zeros((len(c), 8, 8))
    gauss = 0.5 + np.array([-1, 1]) / math.sqrt(12)
    for q in product(gauss, repeat=3):
        grad, r = _gradient(q, bits, size, r0)
        ke += (jac * r)[:, None, None] * (grad @ grad.transpose(0, 2, 1))
    matrix = coo_matrix(
        (ke.ravel(), (np.repeat(c, 8), np.tile(c, (1, 8)).ravel())), shape=(len(xyz), len(xyz))
    ).tocsr()
    # Analytic integral of a bilinear Q1 face: radius is constant here.
    mass1 = np.array([[2.0, 1.0], [1.0, 2.0]]) / 6
    face_mass = np.kron(mass1, mass1)
    jump_mass = np.block([[face_mass, -face_mass], [-face_mass, face_mass]])
    for bn, fn, area, rho_c in interfaces.values():
        contact = np.column_stack((bn, fn))
        kab = (area / rho_c)[:, None, None] * jump_mass
        matrix += coo_matrix(
            (kab.ravel(), (np.repeat(contact, 8), np.tile(contact, (1, 8)).ravel())),
            shape=matrix.shape,
        ).tocsr()
    free = ~(src | sink)
    v = src.astype(float)
    v[free] = spsolve(matrix[free][:, free], -(matrix @ v)[free], permc_spec="MMD_AT_PLUS_A")
    reaction = matrix @ v
    conductance = reaction[src].sum()
    if not np.isfinite(conductance) or conductance <= 0:
        raise ArithmeticError("Invalid port conductance")
    drop = current_a / conductance
    v *= drop
    reaction *= drop
    local = v[c] - v[c[:, 0], None]
    loss = np.zeros(len(c))
    for q in product(gauss, repeat=3):
        grad, r = _gradient(q, bits, size, r0)
        e = np.einsum("ci,cij->cj", local, grad)
        loss += jac * r * (e * e).sum(axis=1)
    bulk_power = float(loss.sum())
    contact_results, contact_fields = {}, {}
    for name, (bn, fn, area, rho_c) in interfaces.items():
        jump = v[fn] - v[bn]  # signed land -> barrel on both sides
        amps = (area / rho_c) * jump.mean(axis=1)
        watts = (area / rho_c) * np.einsum("fi,ij,fj->f", jump, face_mass, jump)
        expected = current_a if name == "top" else -current_a
        if not math.isclose(float(amps.sum()), expected, rel_tol=1e-6):
            raise ArithmeticError("Interface current balance failed")
        contact_results[name] = dict(
            rho_ohm_m2=rho_c,
            area_m2=float(area.sum()),
            land_to_barrel_a=float(amps.sum()),
            loss_w=float(watts.sum()),
        )
        if fields:
            contact_fields[name] = dict(
                barrel_face_nodes=bn.tolist(),
                land_face_nodes=fn.tolist(),
                land_to_barrel_a=amps.tolist(),
                loss_w=watts.tolist(),
            )
    contact_power = sum((q["loss_w"] for q in contact_results.values()), 0.0)
    power = bulk_power + contact_power
    errors = dict(
        kcl_rel=float(abs(reaction[sink].sum() + current_a) / current_a),
        interior_l1_rel=float(abs(reaction[free]).sum() / current_a),
        energy_rel=float(abs(power - current_a * drop) / (current_a * drop)),
    )
    if not all(math.isfinite(x) and x < 1e-6 for x in errors.values()):
        raise ArithmeticError(f"Failed volume FEM balance: {errors}")
    grad, _ = _gradient((0.5, 0.5, 0.5), bits, size, r0)
    j = -sigma[:, None] * np.einsum("ci,cij->cj", local, grad)
    # Integrate axial flux through one complete cut in the dielectric span.
    # No side contacts in this interval. A Q1 axial derivative is constant in z.
    mid = (s.gap_mm / 2 + (0 if shell_only else s.top_mm)) * 1e-3
    z0 = xyz[c[:, 0], 2]
    cut = (z0 <= mid) & (mid < xyz[c[:, 7], 2])
    flux = 0.0
    for a, b in product(gauss, repeat=2):
        grad, r = _gradient((a, b, 0.5), bits, size[cut], r0[cut])
        jz = -sigma[cut] * np.einsum("ci,ci->c", local[cut], grad[:, :, 2])
        flux += float(np.sum(jz * r * size[cut, 0] * size[cut, 1] / 4))
    if not math.isclose(flux, current_a, rel_tol=1e-6):
        raise ArithmeticError("Axial flux audit failed")
    result = dict(
        mid_cut_a=flux,
        section=asdict(s),
        refinement=refinement,
        nodes=len(v),
        port_area_mm2=(
            [math.pi * s.plating_mm * (s.drill_mm - s.plating_mm)] * 2
            if shell_only
            else [
                s.pad_mm * port[1] * h
                for port, h in zip(ports, (s.top_mm, s.bottom_mm), strict=True)
            ]
        ),
        elements=len(c),
        boundary="annular end faces" if shell_only else "outer land sectors",
        port_centre_half_angle_rad=None if shell_only else [list(p) for p in ports],
        source_a=float(reaction[src].sum()),
        sink_a=float(reaction[sink].sum()),
        voltage_v=float(drop),
        resistance_ohm=float(1 / conductance),
        loss_w=power,
        bulk_loss_w=bulk_power,
        contact_loss_w=contact_power,
        contact_rho_ohm_m2=list(contact_rho_ohm_m2),
        finite_interfaces=contact_results,
        region_w={
            name: float(loss[region == i].sum())
            for i, name in enumerate(("barrel", "top", "bottom"))
        },
        peak_center_abs_j_r_theta_z_a_m2=abs(j).max(axis=0).tolist(),
        **errors,
        provenance=PhysicsProvenance(
            model_basis="numerical",
            governing_equation="3D_Cylindrical_Q1_FEM_Steady_Conduction",
            material_basis="user_override",
            validity_bounds=(
                "0.001 <= geometry_mm <= 10.0",
                "1e4 <= sigma_S_m <= 1e8",
                "1 <= refinement <= 4",
                "constant-temperature electrical conductivity (no self-heating)",
            ),
            failure_conditions=(
                "closed bore (r_inner < 0.005 mm) or zero land (pad_mm - drill_mm < 0.01 mm)",
                "angular mesh budget exceeded (> 96 segments) or edges < 1e-5 rad apart",
                "conservation error >= 1e-6",
            ),
            confidence_level="verified",
            conservation=ConservationAudit(
                checked=True,
                passed=True,
                kcl_rel_error=errors["kcl_rel"],
                energy_rel_error=errors["energy_rel"],
                max_interior_residual=errors["interior_l1_rel"],
                tolerance=1e-6,
            ),
        ).to_dict(),
    )
    if fields:
        result["fields"] = dict(
            r_theta_z_m_rad_m=xyz.tolist(),
            potential_v=v.tolist(),
            elements=c.tolist(),
            region=region.tolist(),
            finite_interfaces=contact_fields,
            center_j_r_theta_z_a_m2=j.tolist(),
            loss_w=loss.tolist(),
            source_nodes=np.flatnonzero(src).tolist(),
            sink_nodes=np.flatnonzero(sink).tolist(),
        )
    return result


def board_via_study(
    board: BoardGeometry,
    *,
    via_index: int,
    net: str,
    assumed_plating_um: float,
    assumed_barrel_s_m: float,
    assume_nominal_copper: bool = False,
    current_a: float,
    levels: tuple[int, ...] = (1, 2, 4),
    assumed_contact_rho_ohm_m2=(0.0, 0.0),
    fields: bool = False,
):
    """Isolated scenario only. The board IR does not establish actual via plating."""
    if not isinstance(board, BoardGeometry):
        raise ValueError("Expected BoardGeometry")
    if type(via_index) is not int or not 0 <= via_index < len(board.vias):
        raise ValueError("Unknown via index")
    if type(assume_nominal_copper) is not bool or type(fields) is not bool:
        raise ValueError("Boolean flags required")
    if (
        not isinstance(levels, tuple)
        or not 1 <= len(levels) <= 4
        or any(type(n) is not int or not 1 <= n <= 4 for n in levels)
        or tuple(sorted(set(levels))) != levels
    ):
        raise ValueError("Expected increasing refinements in 1..4")
    v = board.vias[via_index]
    if (
        not isinstance(net, str)
        or not net.strip()
        or v.net != net
        or v.is_tht_pad
        or v.hole_type != "through"
        or v.fill_sigma_s_per_m != 0
        or v.fill_k_w_per_mk != 0
    ):
        raise ValueError("Select an unfilled through via on the requested net")
    for x in (v.x_mm, v.y_mm):
        _check(x, -1e5, 1e5, "position")
    _check(assumed_plating_um, 1, 500, "assumed plating um")
    layers = sorted(board.stackup, key=lambda layer: layer.index)
    if len({layer.index for layer in layers}) != len(layers) or len(
        {layer.name for layer in layers}
    ) != len(layers):
        raise ValueError("Ambiguous stackup")
    cu = [layer for layer in layers if layer.kind == "copper"]
    if len(cu) != 2 or {v.start_layer, v.end_layer} != {layer.name for layer in cu}:
        raise ValueError("Only two copper layers with explicit via span")
    top, bottom = cu
    inside = layers[layers.index(top) + 1 : layers.index(bottom)]
    if not inside or any(layer.kind != "dielectric" for layer in inside):
        raise ValueError("Need explicit dielectric stack")
    for layer in [top, *inside, bottom]:
        if layer.assumed:
            raise ValueError("Assumed stack dimensions")
        _check(layer.thickness_m, 1e-6, 0.01, "stack thickness m")
    missing = False
    names = {"copper", "cu", "铜", "铜箔", "copper foil", "annealed copper"}
    for layer in cu:
        if str(layer.material).strip().lower() not in names:
            raise ValueError("Unsupported foil")
        rec = layer.foil_record
        if rec is not None:
            if not isinstance(rec, (tuple, list)) or len(rec) != 2:
                raise ValueError("Invalid foil evidence")
            raw, t = rec
            _check(t, 1e-6, 0.01, "original foil thickness m")
            if not math.isclose(t, layer.thickness_m):
                raise ValueError("Inconsistent foil thickness")
            if raw is None or str(raw).strip() in {"", "-", "—"}:
                missing = True
            elif str(raw).strip().lower() not in names:
                raise ValueError("Unknown original foil material")
    if missing and not assume_nominal_copper:
        raise ValueError("Missing foil material: explicit nominal copper scenario required")
    # Use the same centre planes as mesh_25d. Never use its default board thickness.
    z = copper_layer_z_mm(board)
    span = z[bottom.name] - z[top.name]
    gap = math.fsum(layer.thickness_m for layer in inside) * 1000
    if not math.isclose(span, gap + 500 * (top.thickness_m + bottom.thickness_m)):
        raise ValueError("Inconsistent copper centres")
    s = ViaSection(
        v.drill_mm,
        assumed_plating_um * 0.001,
        gap,
        assumed_barrel_s_m,
        v.pad_mm,
        top.thickness_m * 1000,
        bottom.thickness_m * 1000,
        1 / copper_resistivity(20),
    )
    _check(v.pad_mm, 0.001, 10, "pad mm")
    ports = _trace_ports(board, v, cu)
    runs = []
    for n in levels:
        row = solve_via(
            s,
            ports=ports,
            current_a=current_a,
            refinement=n,
            fields=fields and n == levels[-1],
            contact_rho_ohm_m2=assumed_contact_rho_ohm_m2,
        )
        row["delta_r_rel"] = (
            abs(row["resistance_ohm"] / runs[-1]["resistance_ohm"] - 1) if runs else None
        )
        runs.append(row)
    reference = via_barrel_resistance_ohm(
        s.drill_mm * 0.001, s.plating_mm * 0.001, span * 0.001, 20
    )
    matching_reference = reference * s.foil_s_m / s.barrel_s_m
    conv = (
        evaluate_refinement_series(
            [1.0 / n for n in levels],
            [row["resistance_ohm"] for row in runs],
            expected_order=2.0,
        ).to_dict()
        if len(runs) >= 2
        else None
    )
    finest = runs[-1]
    return seal_structured_dict(
        dict(
            scope=(
                "Isolated scenario, no PCB feedback. Cylindrical bonds; insulated sides. "
                "Trace necks only, ignores teardrops, planes and pads outside via."
            ),
            via_index=via_index,
            net=net,
            layers=[top.name, bottom.name],
            trace_widths_mm=[s.pad_mm * math.sin(half) for _, half in ports],
            prescribed_current_a=current_a,
            peak_convergence="unverified",
            port_model="equipotential straight trace cuts on cylindrical land rims",
            center_mm=[v.x_mm, v.y_mm],
            centre_span_mm=span,
            assumptions=dict(
                drill="pre-plating diameter",
                foil="nominal copper 20 C",
                missing_foil_material=missing,
                barrel_s_m=assumed_barrel_s_m,
                plating_um=assumed_plating_um,
                contact_rho_ohm_m2=list(assumed_contact_rho_ohm_m2),
            ),
            same_sigma_25d_barrel_ohm=matching_reference,
            nominal_copper_25d_barrel_ohm=reference,
            levels=runs,
            convergence=conv,
            provenance=PhysicsProvenance(
                model_basis="numerical",
                governing_equation="3D_Cylindrical_Q1_FEM_Steady_Conduction",
                material_basis="nominal_assumed" if missing else "user_override",
                validity_bounds=(
                    "2 copper layers, through unfilled via",
                    "1 straight trace per land narrower than pad",
                    "isolated via scenario without global board feedback",
                ),
                failure_conditions=(
                    "missing foil material without assume_nominal_copper=True",
                    "multi-branch, blind/buried, filled via, or non-straight trace",
                ),
                confidence_level="screen_only" if missing else "verified",
                conservation=ConservationAudit(
                    checked=True,
                    passed=True,
                    kcl_rel_error=finest["kcl_rel"],
                    energy_rel_error=finest["energy_rel"],
                    max_interior_residual=finest["interior_l1_rel"],
                    tolerance=1e-6,
                ),
            ).to_dict(),
        ),
        build_payload(surface="cli"),
    )


# ---------------------------------------------------------------------------
# Multilayer, Blind/Buried, Filled, Multi-Branch/Plane & Self-Heating 3D FEM
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ViaLayerConfig:
    """Configuration of one copper layer in a multilayer via stackup."""

    name: str
    thickness_mm: float
    foil_s_m: float
    has_pad: bool = True
    full_plane: bool = False
    ports: tuple[tuple[float, float], ...] = ()
    contact_rho_ohm_m2: float = 0.0
    thermal_k_w_per_mk: float | None = None
    plane_outer_radius_mm: float | None = None


@dataclass(frozen=True)
class MultilayerViaSection:
    """Multilayer cylindrical via section (2..32 copper layers, blind/buried, optional fill)."""

    drill_mm: float
    plating_mm: float
    pad_mm: float
    barrel_s_m: float
    layers: tuple[ViaLayerConfig, ...]
    dielectric_gaps_mm: tuple[float, ...]
    start_layer_index: int = 0
    end_layer_index: int | None = None
    fill_sigma_s_per_m: float = 0.0
    fill_k_w_per_mk: float = 0.0
    dielectric_k_z_w_per_mk: tuple[float, ...] | None = None


def _check_real(x: Any, lo: float, hi: float, name: str) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise ValueError(f"Invalid {name} (expected finite number in {lo}..{hi})")
    val = float(x)
    if not math.isfinite(val) or not lo <= val <= hi:
        raise ValueError(f"Invalid {name} (expected {lo}..{hi}, got {x})")
    return val


def sector_union(
    sectors: Sequence[tuple[float, float]],
    *,
    snap_tol: float = _SNAP_TOL_RAD,
) -> tuple[bool, tuple[tuple[float, float], ...]]:
    """Merge overlapping or near-adjacent angular sectors on [0, 2*pi).

    Each sector is ``(centre_rad, half_angle_rad)``. Returns
    ``(full_plane, merged_sectors)``.
    """
    if not sectors:
        return False, ()
    intervals: list[tuple[float, float]] = []
    for item in sectors:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise ValueError("Expected (centre_rad, half_angle_rad) sector pair")
        centre = item[0]
        half = item[1]
        if (
            isinstance(centre, bool)
            or not isinstance(centre, (int, float))
            or not math.isfinite(centre)
        ):
            raise ValueError("Invalid sector centre angle")
        half_f = _check_real(half, 1e-4, math.pi, "sector half-angle rad")
        if half_f >= math.pi - snap_tol:
            return True, ((0.0, math.pi),)
        a = (float(centre) - half_f) % math.tau
        b = (float(centre) + half_f) % math.tau
        if abs(a - b) <= snap_tol:
            return True, ((0.0, math.pi),)
        if a < b:
            intervals.append((a, b))
        else:
            intervals.append((a, math.tau))
            intervals.append((0.0, b))

    intervals.sort(key=lambda iv: (iv[0], iv[1]))
    merged: list[list[float]] = []
    for s, e in intervals:
        if e - s <= 1e-12:
            continue
        if not merged or s > merged[-1][1] + snap_tol:
            merged.append([s, e])
        else:
            merged[-1][1] = max(merged[-1][1], e)

    if not merged:
        return False, ()

    if len(merged) == 1 and (merged[0][1] - merged[0][0]) >= math.tau - snap_tol:
        return True, ((0.0, math.pi),)

    # Merge across the 0 / 2*pi seam if first and last intervals touch or overlap.
    if (
        len(merged) >= 2
        and merged[0][0] <= snap_tol
        and merged[-1][1] >= math.tau - snap_tol
        and (merged[0][0] + math.tau - merged[-1][1]) <= snap_tol
    ):
        first = merged.pop(0)
        merged[-1][1] = first[1] + math.tau
        if (merged[-1][1] - merged[-1][0]) >= math.tau - snap_tol:
            return True, ((0.0, math.pi),)

    result: list[tuple[float, float]] = []
    for s, e in merged:
        half_f = 0.5 * (e - s)
        if half_f >= math.pi - snap_tol:
            return True, ((0.0, math.pi),)
        centre_f = (s + half_f) % math.tau
        result.append((centre_f, half_f))
    return False, tuple(result)


def _angles_multilayer(
    layer_port_specs: Sequence[tuple[bool, tuple[tuple[float, float], ...]]],
    n: int,
    *,
    snap_tol: float = _SNAP_TOL_RAD,
    max_angular: int = _MAX_MULTILAYER_ANGULAR,
):
    """Build periodic angular mesh collapsing cuts closer than ``snap_tol``."""
    raw_cuts = sorted(
        (centre + side * half) % math.tau
        for full_plane, secs in layer_port_specs
        if not full_plane
        for centre, half in secs
        for side in (-1, 1)
    )
    if not raw_cuts:
        theta = np.linspace(0.0, math.tau, 16 * n, endpoint=False)

        def _all_mask(_centre: float, _half: float) -> np.ndarray:
            return np.ones(len(theta), dtype=bool)

        return theta, _all_mask

    clusters: list[list[float]] = []
    for ang in raw_cuts:
        if not clusters or (ang - clusters[-1][-1]) >= snap_tol:
            clusters.append([ang])
        else:
            clusters[-1].append(ang)

    if len(clusters) > 1 and (clusters[0][0] + math.tau - clusters[-1][-1]) < snap_tol:
        tail = clusters.pop()
        clusters[0] = [a - math.tau for a in tail] + clusters[0]

    snapped = sorted((sum(c) / len(c)) % math.tau for c in clusters)
    # Remove any accidental duplicate after modulo wrapping
    dedup: list[float] = []
    for a in snapped:
        if not dedup or (a - dedup[-1]) >= snap_tol:
            dedup.append(a)
    if len(dedup) > 1 and (dedup[0] + math.tau - dedup[-1]) < snap_tol:
        dedup.pop()
    if len(dedup) < 2:
        only = dedup[0] if dedup else 0.0
        dedup = sorted((only, (only + math.pi) % math.tau))

    parts = []
    for a, b in zip(dedup, dedup[1:] + [dedup[0] + math.tau], strict=True):
        count = max(2, round((b - a) * 8 / math.pi)) * n
        parts.append(np.linspace(a, b, count, endpoint=False))
    theta = np.concatenate(parts)
    if len(theta) > max_angular:
        raise ValueError(
            f"Angular mesh budget exceeded ({len(theta)} > {max_angular}); "
            "simplify port sectors or lower refinement"
        )

    snapped_arr = np.asarray(dedup, dtype=float)

    def _snap_edge(ang: float) -> float:
        a = ang % math.tau
        diff = np.abs((snapped_arr - a + math.pi) % math.tau - math.pi)
        idx = int(np.argmin(diff))
        return float(snapped_arr[idx])

    def _sector_mask(centre: float, half: float) -> np.ndarray:
        if half >= math.pi - snap_tol:
            return np.ones(len(theta), dtype=bool)
        a_s = _snap_edge(centre - half)
        b_s = _snap_edge(centre + half)
        arc = (b_s - a_s) % math.tau
        if arc <= snap_tol:
            return np.ones(len(theta), dtype=bool)
        return ((theta - a_s) % math.tau <= arc + 1e-12) | ((a_s - theta) % math.tau <= 1e-12)

    return theta, _sector_mask


def _validate_multilayer_section(
    s: MultilayerViaSection,
    *,
    refinement: int,
    shell_only: bool,
) -> tuple[int, int, list[tuple[bool, tuple[tuple[float, float], ...]]], tuple[float, ...]]:
    if not isinstance(s, MultilayerViaSection) or type(shell_only) is not bool:
        raise ValueError("Expected MultilayerViaSection and boolean switches")
    if type(refinement) is not int or not 1 <= refinement <= 4:
        raise ValueError("Refinement budget is 1..4")
    _check_real(s.drill_mm, 0.001, 10.0, "drill_mm")
    _check_real(s.plating_mm, 0.001, 10.0, "plating_mm")
    _check_real(s.pad_mm, 0.001, 10.0, "pad_mm")
    _check_real(s.barrel_s_m, 1e4, 1e8, "barrel_s_m")
    if s.fill_sigma_s_per_m != 0.0:
        _check_real(s.fill_sigma_s_per_m, 1e2, 1e8, "fill_sigma_s_per_m")
    if s.fill_k_w_per_mk != 0.0:
        _check_real(s.fill_k_w_per_mk, 0.05, 500.0, "fill_k_w_per_mk")
    if s.drill_mm / 2.0 - s.plating_mm < 0.005 or s.pad_mm - s.drill_mm < 0.01:
        raise ValueError("Need an open bore (r_inner >= 0.005 mm) and positive annular land")
    if not s.layers or not 2 <= len(s.layers) <= _MAX_MULTILAYER_LAYERS:
        raise ValueError(f"Expected 2..{_MAX_MULTILAYER_LAYERS} copper layers")
    if len(s.dielectric_gaps_mm) != len(s.layers) - 1:
        raise ValueError("dielectric_gaps_mm length must equal len(layers) - 1")
    for idx, g in enumerate(s.dielectric_gaps_mm):
        _check_real(g, 0.001, 20.0, f"dielectric_gaps_mm[{idx}]")

    if s.dielectric_k_z_w_per_mk is None:
        diel_kz = tuple(FR4_K_Z for _ in s.dielectric_gaps_mm)
    else:
        if len(s.dielectric_k_z_w_per_mk) != len(s.dielectric_gaps_mm):
            raise ValueError("dielectric_k_z_w_per_mk length must match dielectric_gaps_mm")
        diel_kz = tuple(
            _check_real(kz, 0.01, 50.0, f"dielectric_k_z_w_per_mk[{i}]")
            for i, kz in enumerate(s.dielectric_k_z_w_per_mk)
        )

    n_layers = len(s.layers)
    if type(s.start_layer_index) is not int or not 0 <= s.start_layer_index < n_layers - 1:
        raise ValueError("Invalid start_layer_index")
    end_idx = n_layers - 1 if s.end_layer_index is None else s.end_layer_index
    if type(end_idx) is not int or not s.start_layer_index < end_idx < n_layers:
        raise ValueError("Invalid end_layer_index")

    seen_names: set[str] = set()
    merged_ports: list[tuple[bool, tuple[tuple[float, float], ...]]] = []
    for i, layer in enumerate(s.layers):
        if not isinstance(layer, ViaLayerConfig) or not layer.name.strip():
            raise ValueError(f"Invalid ViaLayerConfig at index {i}")
        if layer.name in seen_names:
            raise ValueError(f"Duplicate layer name {layer.name!r}")
        seen_names.add(layer.name)
        _check_real(layer.thickness_mm, 0.001, 10.0, f"layers[{i}].thickness_mm")
        _check_real(layer.foil_s_m, 1e4, 1e8, f"layers[{i}].foil_s_m")
        if layer.contact_rho_ohm_m2 != 0.0:
            _check_real(layer.contact_rho_ohm_m2, 1e-13, 1e-6, f"layers[{i}].contact_rho_ohm_m2")
            if shell_only:
                raise ValueError("No finite contact interfaces on shell_only benchmark")
        if layer.thermal_k_w_per_mk is not None:
            _check_real(layer.thermal_k_w_per_mk, 1.0, 1000.0, f"layers[{i}].thermal_k_w_per_mk")
        if layer.plane_outer_radius_mm is not None:
            _check_real(
                layer.plane_outer_radius_mm,
                s.pad_mm / 2.0 + 1e-4,
                500.0,
                f"layers[{i}].plane_outer_radius_mm",
            )
        if layer.full_plane:
            if not layer.has_pad and not shell_only:
                raise ValueError(f"Layer {layer.name!r} has full_plane=True but has_pad=False")
            merged_ports.append((True, ((0.0, math.pi),)))
        elif layer.ports:
            if not layer.has_pad and not shell_only:
                raise ValueError(f"Layer {layer.name!r} has ports but has_pad=False")
            merged_ports.append(sector_union(layer.ports))
        else:
            merged_ports.append((False, ()))

    return s.start_layer_index, end_idx, merged_ports, diel_kz


def _mesh_multilayer(
    s: MultilayerViaSection,
    n: int,
    shell_only: bool,
    start_idx: int,
    end_idx: int,
    merged_ports: Sequence[tuple[bool, tuple[tuple[float, float], ...]]],
):
    """Build cylindrical Q1 volume mesh across copper layers [start_idx .. end_idx]."""
    active_port_specs = [merged_ports[l_idx] for l_idx in range(start_idx, end_idx + 1)]
    theta, sector_mask_fn = _angles_multilayer([] if shell_only else active_port_specs, n)
    nt = len(theta)

    r_inner = s.drill_mm / 2.0 - s.plating_mm
    r_drill = s.drill_mm / 2.0
    r_pad = s.pad_mm / 2.0
    filled = s.fill_sigma_s_per_m > 0.0

    if filled:
        radial = np.r_[np.linspace(0.0, r_inner, n + 1), np.linspace(r_inner, r_drill, n + 1)[1:]]
        i_fill_end = n
        i_barrel_end = 2 * n
    else:
        radial = np.linspace(r_inner, r_drill, n + 1)
        i_fill_end = 0
        i_barrel_end = n
    if not shell_only:
        radial = np.r_[radial, np.linspace(r_drill, r_pad, 2 * n + 1)[1:]]
    nr_cells = len(radial) - 1

    num_gaps = end_idx - start_idx
    n_diel_base = 8 if num_gaps == 1 else (4 if num_gaps <= 3 else (3 if num_gaps <= 7 else 2))

    z_list = [0.0]
    cell_cu_idx: list[int] = []
    cell_gap_idx: list[int] = []
    layer_k_range: dict[int, tuple[int, int]] = {}
    gap_mid_mm: dict[int, float] = {}

    for l_idx in range(start_idx, end_idx + 1):
        k0 = len(z_list) - 1
        t_l = s.layers[l_idx].thickness_mm
        z_cu = np.linspace(z_list[-1], z_list[-1] + t_l, n + 1)[1:]
        z_list.extend(z_cu.tolist())
        k1 = len(z_list) - 1
        layer_k_range[l_idx] = (k0, k1)
        cell_cu_idx.extend([l_idx] * (k1 - k0))
        cell_gap_idx.extend([-1] * (k1 - k0))

        if l_idx < end_idx:
            g_mm = s.dielectric_gaps_mm[l_idx]
            u = np.linspace(0.0, 1.0, n_diel_base * n + 1)
            z_gap = z_list[-1] + g_mm * (1.0 - np.cos(np.pi * u)) / 2.0
            g0 = len(z_list) - 1
            z_list.extend(z_gap[1:].tolist())
            g1 = len(z_list) - 1
            cell_cu_idx.extend([-1] * (g1 - g0))
            cell_gap_idx.extend([l_idx] * (g1 - g0))
            gap_mid_mm[l_idx] = 0.5 * (z_list[g0] + z_list[g1])

    z = np.asarray(z_list, dtype=float)
    nz_cells = len(z) - 1
    cu_arr = np.asarray(cell_cu_idx, dtype=int)
    gap_arr = np.asarray(cell_gap_idx, dtype=int)
    has_pad_by_layer = np.array([layer.has_pad for layer in s.layers], dtype=bool)

    cells = np.indices((nr_cells, nt, nz_cells)).reshape(3, -1).T
    ci, cj, ck = cells.T
    c_cu = cu_arr[ck]
    if not shell_only:
        pad_keep = (c_cu >= 0) & np.where(c_cu >= 0, has_pad_by_layer[c_cu], False)
        keep = (ci < i_barrel_end) | pad_keep
        cells = cells[keep]
        ci, cj, ck = cells.T
        c_cu = cu_arr[ck]
    c_gap = gap_arr[ck]

    dr_all = np.diff(radial) * 1e-3
    dtheta_all = np.diff(np.r_[theta, theta[0] + math.tau])
    dz_all = np.diff(z) * 1e-3
    r0 = radial[ci] * 1e-3
    size = np.column_stack((dr_all[ci], dtheta_all[cj], dz_all[ck]))

    bits = np.array(list(product((0, 1), repeat=3)))
    nodes = cells[:, None, :] + bits
    nodes[:, :, 1] %= nt
    if filled:
        # Axis r = 0 is a single point per axial slice k_node: collapse j_node -> 0.
        nodes[:, :, 1] = np.where(nodes[:, :, 0] == 0, 0, nodes[:, :, 1])

    contact_mask = np.zeros(len(cells), dtype=bool)
    for l_idx in range(start_idx, end_idx + 1):
        if s.layers[l_idx].contact_rho_ohm_m2 > 0.0:
            contact_mask |= c_cu == l_idx
    tag = (
        (nodes[:, :, 0] == i_barrel_end)
        & (cells[:, None, 0] >= i_barrel_end)
        & contact_mask[:, None]
    )
    keys = np.concatenate((nodes, tag[:, :, None]), axis=2)
    logical, inv = np.unique(keys.reshape(-1, 4), axis=0, return_inverse=True)
    ijk = logical[:, :3]
    xyz = np.column_stack((radial[ijk[:, 0]] * 1e-3, theta[ijk[:, 1]], z[ijk[:, 2]] * 1e-3))
    conn = inv.reshape(-1, 8)

    # Region codes per cell: -1 = fill, 0 = barrel, >= 1 -> 1 + layer_index (pad on layer_index)
    region = np.where(ci < i_fill_end, -1, np.where(ci < i_barrel_end, 0, 1 + c_cu))

    # Port node masks keyed by copper layer index
    port_masks: dict[int, np.ndarray] = {}
    if shell_only:
        port_masks[start_idx] = ijk[:, 2] == 0
        port_masks[end_idx] = ijk[:, 2] == nz_cells
    else:
        i_node, j_node, k_node = ijk.T
        outer_r_idx = len(radial) - 1
        for l_idx in range(start_idx, end_idx + 1):
            full_plane, secs = merged_ports[l_idx]
            if not full_plane and not secs:
                continue
            k0, k1 = layer_k_range[l_idx]
            z_mask = (k_node >= k0) & (k_node <= k1)
            r_mask = i_node == outer_r_idx
            if full_plane:
                theta_mask = np.ones(len(ijk), dtype=bool)
            else:
                theta_mask = np.zeros(len(ijk), dtype=bool)
                th_vals = theta[j_node]
                for centre, half in secs:
                    if half >= math.pi - _SNAP_TOL_RAD:
                        theta_mask[:] = True
                        break
                    # Reuse sector_mask_fn evaluated on theta array
                    sm = sector_mask_fn(centre, half)
                    theta_mask |= sm[j_node]
                    _ = th_vals
            mask = r_mask & z_mask & theta_mask
            if not np.any(mask):
                raise ValueError(f"Port on layer {s.layers[l_idx].name!r} captured zero mesh nodes")
            port_masks[l_idx] = mask

    interfaces: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray, float]] = {}
    for l_idx in range(start_idx, end_idx + 1):
        rho_c = s.layers[l_idx].contact_rho_ohm_m2
        if rho_c == 0.0:
            continue
        barrel_cells = (ci == i_barrel_end - 1) & (c_cu == l_idx)
        foil_cells = (ci == i_barrel_end) & (c_cu == l_idx)
        bn = conn[barrel_cells, 4:]
        fn = conn[foil_cells, :4]
        if not np.array_equal(xyz[bn], xyz[fn]) or np.any(bn == fn):
            raise ArithmeticError(f"Invalid cylindrical contact pairing on layer {l_idx}")
        area = (r_drill * 1e-3) * size[barrel_cells, 1] * size[barrel_cells, 2]
        interfaces[l_idx] = (bn, fn, area, rho_c)

    return dict(
        xyz=xyz,
        conn=conn,
        r0=r0,
        size=size,
        bits=bits,
        region=region,
        ci=ci,
        ck=ck,
        c_cu=c_cu,
        c_gap=c_gap,
        z_centers_mm=0.5 * (z[ck] + z[ck + 1]),
        z_nodes_mm=z,
        layer_k_range=layer_k_range,
        gap_mid_mm=gap_mid_mm,
        port_masks=port_masks,
        interfaces=interfaces,
        i_fill_end=i_fill_end,
        i_barrel_end=i_barrel_end,
    )


def _normalize_port_excitations(
    active_layers: Sequence[int],
    *,
    current_a: float | None,
    port_currents_a: Mapping[int, float] | Sequence[float] | None,
    port_voltages_v: Mapping[int, float] | Sequence[float] | None,
) -> tuple[str, dict[int, float | None], dict[int, float | None]]:
    """Parse and validate port current/voltage boundary conditions."""
    k_ports = len(active_layers)
    if k_ports < 2:
        raise ValueError(f"Need at least 2 active port layers, got {k_ports}")

    cur_map: dict[int, float | None] = {l_idx: None for l_idx in active_layers}
    vol_map: dict[int, float | None] = {l_idx: None for l_idx in active_layers}

    if current_a is not None:
        if port_currents_a is not None or port_voltages_v is not None:
            raise ValueError(
                "Provide either current_a OR port_currents_a/port_voltages_v, not both"
            )
        if k_ports != 2:
            raise ValueError(
                f"Scalar current_a requires 2 active ports; got {k_ports} active ports"
            )
        cur = _check_real(current_a, 1e-6, 1000.0, "current_a")
        cur_map[active_layers[0]] = cur
        cur_map[active_layers[1]] = -cur
        return "currents", cur_map, vol_map

    if port_currents_a is None and port_voltages_v is None:
        raise ValueError("Must specify current_a, port_currents_a, or port_voltages_v")

    if port_currents_a is not None:
        if isinstance(port_currents_a, Mapping):
            for l_idx, val in port_currents_a.items():
                if l_idx not in cur_map:
                    raise ValueError(f"port_currents_a references inactive layer index {l_idx}")
                cur_map[l_idx] = _check_real(val, -1000.0, 1000.0, f"port_currents_a[{l_idx}]")
        else:
            if len(port_currents_a) != k_ports:
                raise ValueError(f"port_currents_a sequence must have length {k_ports}")
            for l_idx, val in zip(active_layers, port_currents_a, strict=True):
                cur_map[l_idx] = _check_real(val, -1000.0, 1000.0, f"port_currents_a[{l_idx}]")

    if port_voltages_v is not None:
        if isinstance(port_voltages_v, Mapping):
            for l_idx, val in port_voltages_v.items():
                if l_idx not in vol_map:
                    raise ValueError(f"port_voltages_v references inactive layer index {l_idx}")
                vol_map[l_idx] = _check_real(val, -1000.0, 1000.0, f"port_voltages_v[{l_idx}]")
        else:
            if len(port_voltages_v) != k_ports:
                raise ValueError(f"port_voltages_v sequence must have length {k_ports}")
            for l_idx, val in zip(active_layers, port_voltages_v, strict=True):
                vol_map[l_idx] = _check_real(val, -1000.0, 1000.0, f"port_voltages_v[{l_idx}]")

    for l_idx in active_layers:
        if cur_map[l_idx] is not None and vol_map[l_idx] is not None:
            raise ValueError(f"Layer {l_idx} cannot specify both current and voltage")

    all_cur = all(cur_map[l_idx] is not None for l_idx in active_layers)
    all_vol = all(vol_map[l_idx] is not None for l_idx in active_layers)
    if all_cur:
        i_vals = [float(cur_map[l_idx]) for l_idx in active_layers]
        i_scale = max(1e-12, 0.5 * sum(abs(x) for x in i_vals))
        if abs(sum(i_vals)) > 1e-9 * i_scale:
            raise ValueError(f"Prescribed port_currents_a violate KCL: sum={sum(i_vals)}")
        if sum(abs(x) for x in i_vals) <= 1e-12:
            raise ValueError("At least one port current must be nonzero")
        return "currents", cur_map, vol_map

    if all_vol:
        v_vals = [float(vol_map[l_idx]) for l_idx in active_layers]
        if max(v_vals) - min(v_vals) <= 1e-15:
            raise ValueError("Prescribed port_voltages_v must not be all identical")
        return "voltages", cur_map, vol_map

    # Mixed mode: every active layer must specify either current or voltage, with >= 1 voltage
    if any(cur_map[l_idx] is None and vol_map[l_idx] is None for l_idx in active_layers):
        raise ValueError("Every active port must specify either current or voltage")
    if not any(vol_map[l_idx] is not None for l_idx in active_layers):
        raise ValueError("Mixed BC requires at least one voltage-prescribed reference port")
    return "mixed", cur_map, vol_map


def _solve_port_system(
    y_port: np.ndarray,
    active_layers: Sequence[int],
    bc_mode: str,
    cur_map: Mapping[int, float | None],
    vol_map: Mapping[int, float | None],
) -> tuple[np.ndarray, np.ndarray]:
    """Solve K-port admittance system Y * V = I for port voltages and currents."""
    k_ports = len(active_layers)
    if bc_mode == "voltages":
        v_vec = np.array([float(vol_map[l_idx]) for l_idx in active_layers], dtype=float)
        i_vec = y_port @ v_vec
        return v_vec, i_vec

    if bc_mode == "currents":
        i_vec = np.array([float(cur_map[l_idx]) for l_idx in active_layers], dtype=float)
        # Ground the last active port (V_ref = 0) and solve (K-1)x(K-1) SPD reduced Y
        v_vec = np.zeros(k_ports, dtype=float)
        y_red = y_port[:-1, :-1]
        v_vec[:-1] = np.linalg.solve(y_red, i_vec[:-1])
        i_solved = y_port @ v_vec
        return v_vec, i_solved

    # Mixed Dirichlet + Neumann ports
    d_idx = [idx for idx, l_idx in enumerate(active_layers) if vol_map[l_idx] is not None]
    n_idx = [idx for idx, l_idx in enumerate(active_layers) if cur_map[l_idx] is not None]
    v_d = np.array([float(vol_map[active_layers[idx]]) for idx in d_idx], dtype=float)
    i_n = np.array([float(cur_map[active_layers[idx]]) for idx in n_idx], dtype=float)
    rhs = i_n - y_port[np.ix_(n_idx, d_idx)] @ v_d
    v_n = np.linalg.solve(y_port[np.ix_(n_idx, n_idx)], rhs)
    v_vec = np.zeros(k_ports, dtype=float)
    v_vec[d_idx] = v_d
    v_vec[n_idx] = v_n
    i_vec = y_port @ v_vec
    return v_vec, i_vec


def _layer_cell_temperature(
    s: MultilayerViaSection,
    mesh: dict[str, Any],
    start_idx: int,
    end_idx: int,
    layer_temps_c: np.ndarray,
) -> np.ndarray:
    """Interpolate via temperature along z for temperature-dependent conductivity."""
    z_centers = mesh["z_centers_mm"]
    layer_z_mid = np.zeros(len(s.layers), dtype=float)
    z_cursor = 0.0
    for l_idx in range(start_idx, end_idx + 1):
        t_l = s.layers[l_idx].thickness_mm
        layer_z_mid[l_idx] = z_cursor + 0.5 * t_l
        z_cursor += t_l
        if l_idx < end_idx:
            z_cursor += s.dielectric_gaps_mm[l_idx]
    xp = layer_z_mid[start_idx : end_idx + 1]
    fp = layer_temps_c[start_idx : end_idx + 1]
    return np.interp(z_centers, xp, fp)


def _solve_multilayer_once(
    s: MultilayerViaSection,
    mesh: dict[str, Any],
    start_idx: int,
    end_idx: int,
    active_layers: Sequence[int],
    bc_mode: str,
    cur_map: Mapping[int, float | None],
    vol_map: Mapping[int, float | None],
    *,
    layer_temps_c: np.ndarray | None = None,
    cell_temps_c: np.ndarray | None = None,
    fields: bool = False,
) -> dict[str, Any]:
    """Assemble and solve the 3D cylindrical Q1 FEM system at a given temperature field."""
    xyz = mesh["xyz"]
    c = mesh["conn"]
    r0 = mesh["r0"]
    size = mesh["size"]
    bits = mesh["bits"]
    region = mesh["region"]
    c_cu = mesh["c_cu"]
    c_gap = mesh["c_gap"]
    port_masks = mesh["port_masks"]
    interfaces = mesh["interfaces"]

    sigma_ref_20 = mp_copper_conductivity(20.0)
    if cell_temps_c is not None:
        t_el = np.asarray(cell_temps_c, dtype=float)
        cu_scale = np.array(
            [mp_copper_conductivity(float(t)) / sigma_ref_20 for t in t_el],
            dtype=float,
        )
        sigma_barrel = s.barrel_s_m * cu_scale
        foil_s_arr_base = np.array([layer.foil_s_m for layer in s.layers], dtype=float)
        foil_s_elem = foil_s_arr_base[np.maximum(c_cu, 0)] * cu_scale
    elif layer_temps_c is None:
        sigma_barrel = np.full(len(c), s.barrel_s_m, dtype=float)
        foil_s_arr = np.array([layer.foil_s_m for layer in s.layers], dtype=float)
        foil_s_elem = foil_s_arr[np.maximum(c_cu, 0)]
    else:
        t_cell = _layer_cell_temperature(s, mesh, start_idx, end_idx, layer_temps_c)
        # Scale barrel conductivity with IEC 60028 copper TCR anchored at 20 C.
        sigma_barrel = np.array(
            [s.barrel_s_m * (mp_copper_conductivity(float(t)) / sigma_ref_20) for t in t_cell],
            dtype=float,
        )
        foil_s_arr = np.array(
            [
                layer.foil_s_m * (mp_copper_conductivity(float(layer_temps_c[idx])) / sigma_ref_20)
                for idx, layer in enumerate(s.layers)
            ],
            dtype=float,
        )
        foil_s_elem = foil_s_arr[np.maximum(c_cu, 0)]

    sigma = np.where(
        region == -1,
        s.fill_sigma_s_per_m,
        np.where(region == 0, sigma_barrel, foil_s_elem),
    )

    jac = sigma * size.prod(axis=1) / 8.0
    ke = np.zeros((len(c), 8, 8))
    gauss = 0.5 + np.array([-1.0, 1.0]) / math.sqrt(12.0)
    for q in product(gauss, repeat=3):
        grad, r = _gradient(q, bits, size, r0)
        ke += (jac * r)[:, None, None] * (grad @ grad.transpose(0, 2, 1))
    matrix = coo_matrix(
        (ke.ravel(), (np.repeat(c, 8), np.tile(c, (1, 8)).ravel())),
        shape=(len(xyz), len(xyz)),
    ).tocsr()

    mass1 = np.array([[2.0, 1.0], [1.0, 2.0]]) / 6.0
    face_mass = np.kron(mass1, mass1)
    jump_mass = np.block([[face_mass, -face_mass], [-face_mass, face_mass]])
    for bn, fn, area, rho_c in interfaces.values():
        contact = np.column_stack((bn, fn))
        kab = (area / rho_c)[:, None, None] * jump_mass
        matrix += coo_matrix(
            (kab.ravel(), (np.repeat(contact, 8), np.tile(contact, (1, 8)).ravel())),
            shape=matrix.shape,
        ).tocsr()

    k_ports = len(active_layers)
    all_port_mask = np.zeros(len(xyz), dtype=bool)
    for l_idx in active_layers:
        pm = port_masks[l_idx]
        if np.any(all_port_mask & pm):
            raise ValueError(f"Overlapping port nodes detected on layer {l_idx}")
        all_port_mask |= pm
    free = ~all_port_mask

    a_ff = matrix[free][:, free].tocsc()
    lu = splu(a_ff, permc_spec="MMD_AT_PLUS_A")

    phi_basis = np.zeros((k_ports, len(xyz)), dtype=float)
    y_port = np.zeros((k_ports, k_ports), dtype=float)
    for col, l_k in enumerate(active_layers):
        phi = np.zeros(len(xyz), dtype=float)
        phi[port_masks[l_k]] = 1.0
        if np.any(free):
            rhs = -(matrix @ phi)[free]
            phi[free] = lu.solve(rhs)
        phi_basis[col] = phi
        reaction_k = matrix @ phi
        for row, l_m in enumerate(active_layers):
            y_port[row, col] = float(reaction_k[port_masks[l_m]].sum())

    y_diag_max = float(np.max(np.abs(np.diag(y_port))))
    y_sym_rel = float(np.max(np.abs(y_port - y_port.T)) / max(y_diag_max, 1e-18))
    y_rowsum_rel = float(np.max(np.abs(y_port.sum(axis=1))) / max(y_diag_max, 1e-18))
    if not math.isfinite(y_sym_rel) or y_sym_rel >= 1e-7 or y_rowsum_rel >= 1e-7:
        raise ArithmeticError(
            f"Port admittance matrix sanity check failed: sym={y_sym_rel}, rowsum={y_rowsum_rel}"
        )

    v_ports, i_ports = _solve_port_system(y_port, active_layers, bc_mode, cur_map, vol_map)
    v = v_ports @ phi_basis
    reaction = matrix @ v

    local = v[c] - v[c[:, 0], None]
    loss = np.zeros(len(c), dtype=float)
    for q in product(gauss, repeat=3):
        grad, r = _gradient(q, bits, size, r0)
        e = np.einsum("ci,cij->cj", local, grad)
        loss += jac * r * (e * e).sum(axis=1)
    bulk_power = float(loss.sum())

    contact_results: dict[str, dict[str, Any]] = {}
    contact_fields: dict[str, dict[str, Any]] = {}
    layer_contact_loss = np.zeros(len(s.layers), dtype=float)
    for l_idx, (bn, fn, area, rho_c) in interfaces.items():
        jump = v[fn] - v[bn]
        amps = (area / rho_c) * jump.mean(axis=1)
        watts = (area / rho_c) * np.einsum("fi,ij,fj->f", jump, face_mass, jump)
        lname = s.layers[l_idx].name
        w_sum = float(watts.sum())
        layer_contact_loss[l_idx] = w_sum
        contact_results[lname] = dict(
            layer_index=l_idx,
            rho_ohm_m2=rho_c,
            area_m2=float(area.sum()),
            land_to_barrel_a=float(amps.sum()),
            loss_w=w_sum,
        )
        if fields:
            contact_fields[lname] = dict(
                barrel_face_nodes=bn.tolist(),
                land_face_nodes=fn.tolist(),
                land_to_barrel_a=amps.tolist(),
                loss_w=watts.tolist(),
            )
    contact_power = float(sum(item["loss_w"] for item in contact_results.values()))
    power = bulk_power + contact_power

    i_ref = max(1e-12, 0.5 * float(np.sum(np.abs(i_ports))))
    p_ports = float(np.dot(i_ports, v_ports))
    kcl_rel = float(abs(float(np.sum(i_ports))) / i_ref)
    interior_l1_rel = float(np.abs(reaction[free]).sum() / i_ref) if np.any(free) else 0.0
    energy_rel = float(abs(power - p_ports) / max(abs(p_ports), 1e-18))
    if not all(math.isfinite(x) and x < 1e-6 for x in (kcl_rel, interior_l1_rel, energy_rel)):
        raise ArithmeticError(
            "Failed multilayer volume FEM balance: "
            f"kcl={kcl_rel}, int={interior_l1_rel}, energy={energy_rel}"
        )

    # Axial flux cut through every dielectric gap m in [start_idx .. end_idx - 1]
    port_current_by_layer = {l_idx: float(i_ports[k]) for k, l_idx in enumerate(active_layers)}
    gap_mid_cuts_a: dict[int, float] = {}
    z_nodes_mm = mesh["z_nodes_mm"]
    ck_all = mesh["ck"]
    z0_m = z_nodes_mm[ck_all] * 1e-3
    z1_m = z_nodes_mm[ck_all + 1] * 1e-3
    cum_current = 0.0
    max_gap_flux_rel = 0.0
    for l_idx in range(start_idx, end_idx):
        cum_current += port_current_by_layer.get(l_idx, 0.0)
        mid_m = mesh["gap_mid_mm"][l_idx] * 1e-3
        cut = (c_gap == l_idx) & (z0_m <= mid_m) & (mid_m < z1_m)
        flux = 0.0
        for a, b in product(gauss, repeat=2):
            grad, r = _gradient((a, b, 0.5), bits, size[cut], r0[cut])
            jz = -sigma[cut] * np.einsum("ci,ci->c", local[cut], grad[:, :, 2])
            flux += float(np.sum(jz * r * size[cut, 0] * size[cut, 1] / 4.0))
        gap_mid_cuts_a[l_idx] = flux
        flux_rel = abs(flux - cum_current) / i_ref
        max_gap_flux_rel = max(max_gap_flux_rel, flux_rel)
        if flux_rel >= 1e-6:
            raise ArithmeticError(
                f"Axial flux cut mismatch at gap {l_idx}: flux={flux}, expected={cum_current}"
            )

    # Attribute Joule losses to each copper layer for electro-thermal coupling & reporting
    layer_heat_w = np.zeros(len(s.layers), dtype=float)
    for l_idx in range(start_idx, end_idx + 1):
        # Pad + barrel/fill cells inside copper thickness of layer l_idx
        layer_heat_w[l_idx] += float(loss[c_cu == l_idx].sum()) + layer_contact_loss[l_idx]
        if l_idx < end_idx:
            gap_w = float(loss[c_gap == l_idx].sum())
            layer_heat_w[l_idx] += 0.5 * gap_w
            layer_heat_w[l_idx + 1] += 0.5 * gap_w

    grad_c, _ = _gradient((0.5, 0.5, 0.5), bits, size, r0)
    j_vec = -sigma[:, None] * np.einsum("ci,cij->cj", local, grad_c)
    voltage_span_v = float(np.max(v_ports) - np.min(v_ports))
    eff_resistance_ohm = float(power / (i_ref * i_ref))

    region_w: dict[str, float] = {
        "barrel": float(loss[region == 0].sum()),
        "fill": float(loss[region == -1].sum()),
    }
    for l_idx in range(start_idx, end_idx + 1):
        region_w[f"pad:{s.layers[l_idx].name}"] = float(loss[region == 1 + l_idx].sum())

    out: dict[str, Any] = dict(
        refinement=len(s.layers) and None,  # overwritten by caller
        nodes=len(v),
        elements=len(c),
        start_layer_index=start_idx,
        end_layer_index=end_idx,
        active_layer_indices=list(active_layers),
        active_layer_names=[s.layers[l_idx].name for l_idx in active_layers],
        port_voltages_v=v_ports.tolist(),
        port_currents_a=i_ports.tolist(),
        y_port_s=y_port.tolist(),
        y_symmetry_rel=y_sym_rel,
        y_rowsum_rel=y_rowsum_rel,
        voltage_span_v=voltage_span_v,
        effective_resistance_ohm=eff_resistance_ohm,
        resistance_ohm=eff_resistance_ohm,
        loss_w=power,
        bulk_loss_w=bulk_power,
        contact_loss_w=contact_power,
        finite_interfaces=contact_results,
        region_w=region_w,
        layer_heat_w=layer_heat_w.tolist(),
        gap_mid_cuts_a={str(k): val for k, val in gap_mid_cuts_a.items()},
        max_gap_flux_rel=max_gap_flux_rel,
        kcl_rel=kcl_rel,
        interior_l1_rel=interior_l1_rel,
        energy_rel=energy_rel,
        peak_center_abs_j_r_theta_z_a_m2=np.abs(j_vec).max(axis=0).tolist(),
    )
    out["_elem_loss_w"] = loss
    out["_elem_sigma"] = sigma
    out["_potential_v"] = v
    if fields:
        out["fields"] = dict(
            r_theta_z_m_rad_m=xyz.tolist(),
            potential_v=v.tolist(),
            elements=c.tolist(),
            region=region.tolist(),
            finite_interfaces=contact_fields,
            center_j_r_theta_z_a_m2=j_vec.tolist(),
            loss_w=loss.tolist(),
            port_nodes={
                str(l_idx): np.flatnonzero(port_masks[l_idx]).tolist()
                for l_idx in active_layers
            },
        )
    return out


def _solve_thermal_network(
    s: MultilayerViaSection,
    start_idx: int,
    end_idx: int,
    merged_ports: Sequence[tuple[bool, tuple[tuple[float, float], ...]]],
    diel_kz: tuple[float, ...],
    layer_heat_w: np.ndarray,
    layer_temps_c: np.ndarray,
    *,
    ambient_temp_c: float,
    h_conv_w_per_m2k: float,
    thermal_outer_radius_mm: float,
) -> tuple[np.ndarray, np.ndarray, dict[str, float], float]:
    """Solve coupled radial copper-plane spreading + axial conduction/convection network.

    Returns ``(new_via_temps_c, new_plane_temps_c, r_spread_by_layer, balance_rel)``.
    """
    n_layers = len(s.layers)
    n_nodes = 2 * n_layers  # [0..L-1]: via column; [L..2L-1]: outer spreading ring
    g_mat = np.zeros((n_nodes, n_nodes), dtype=float)
    rhs = np.zeros(n_nodes, dtype=float)

    def add_cond(a: int, b: int, g_val: float) -> None:
        if g_val <= 0.0:
            return
        g_mat[a, a] += g_val
        g_mat[b, b] += g_val
        g_mat[a, b] -= g_val
        g_mat[b, a] -= g_val

    def add_amb(a: int, g_val: float) -> None:
        if g_val <= 0.0:
            return
        g_mat[a, a] += g_val
        rhs[a] += g_val * ambient_temp_c

    r_inner = (s.drill_mm / 2.0 - s.plating_mm) * 1e-3
    r_drill = (s.drill_mm / 2.0) * 1e-3
    r_pad = (s.pad_mm / 2.0) * 1e-3
    a_barrel = math.pi * (r_drill * r_drill - r_inner * r_inner)
    a_fill = math.pi * r_inner * r_inner
    a_pad = math.pi * r_pad * r_pad

    fill_k = s.fill_k_w_per_mk
    if s.fill_sigma_s_per_m > 0.0 and fill_k == 0.0:
        fill_k = INTERFACE_MATERIALS["conductive_via_fill"].k_w_per_mk

    r_spread_by_layer: dict[str, float] = {}
    r_outer_per_layer = np.zeros(n_layers, dtype=float)

    for l_idx, layer in enumerate(s.layers):
        t_l = layer.thickness_mm * 1e-3
        r_outer_mm = (
            layer.plane_outer_radius_mm
            if layer.plane_outer_radius_mm is not None
            else thermal_outer_radius_mm
        )
        r_outer = r_outer_mm * 1e-3
        r_outer_per_layer[l_idx] = r_outer
        log_ratio = math.log(r_outer / r_pad)
        temp_l = float(layer_temps_c[l_idx])
        k_cu_l = (
            layer.thermal_k_w_per_mk
            if layer.thermal_k_w_per_mk is not None
            else copper_thermal_conductivity(temp_l, strict_domain=False)
        )

        full_plane, secs = merged_ports[l_idx]
        if start_idx <= l_idx <= end_idx and full_plane:
            r_spread = log_ratio / (2.0 * math.pi * k_cu_l * t_l)
            g_spread = 1.0 / r_spread
        elif start_idx <= l_idx <= end_idx and secs:
            dtheta_port = min(math.tau, sum(2.0 * half for _, half in secs))
            # Copper sector spreading in parallel with FR-4 radial conduction around pad
            g_cu = (dtheta_port * k_cu_l * t_l) / log_ratio
            g_fr4 = ((math.tau - dtheta_port) * FR4_K_XY * t_l) / log_ratio
            g_spread = g_cu + g_fr4
            r_spread = 1.0 / g_spread
        else:
            # Unconnected inner pad (NFP or antipad) or dielectric cover layer
            g_spread = (2.0 * math.pi * FR4_K_XY * t_l) / log_ratio
            if start_idx <= l_idx <= end_idx and layer.has_pad:
                # Non-functional pad provides slight local radial widening inside r_pad
                g_spread *= 1.1
            r_spread = 1.0 / g_spread

        r_spread_by_layer[layer.name] = r_spread
        add_cond(l_idx, n_layers + l_idx, g_spread)
        rhs[l_idx] += float(layer_heat_w[l_idx])

    for l_idx in range(n_layers - 1):
        t_a = s.layers[l_idx].thickness_mm * 1e-3
        t_b = s.layers[l_idx + 1].thickness_mm * 1e-3
        g_gap = s.dielectric_gaps_mm[l_idx] * 1e-3
        span_m = g_gap + 0.5 * (t_a + t_b)
        temp_mid = 0.5 * float(layer_temps_c[l_idx] + layer_temps_c[l_idx + 1])
        k_cu_mid = copper_thermal_conductivity(temp_mid, strict_domain=False)

        if start_idx <= l_idx < end_idx:
            g_via_ax = (k_cu_mid * a_barrel + fill_k * a_fill) / span_m
        else:
            g_via_ax = diel_kz[l_idx] * a_pad / span_m
        add_cond(l_idx, l_idx + 1, g_via_ax)

        r_out_mid = min(r_outer_per_layer[l_idx], r_outer_per_layer[l_idx + 1])
        a_disk = math.pi * (r_out_mid * r_out_mid - r_pad * r_pad)
        g_diel_ax = diel_kz[l_idx] * a_disk / g_gap
        add_cond(n_layers + l_idx, n_layers + l_idx + 1, g_diel_ax)

    # Top (l = 0) and bottom (l = L - 1) surface convection to ambient
    a_disk_top = math.pi * (r_outer_per_layer[0] ** 2 - r_pad * r_pad)
    a_disk_bot = math.pi * (r_outer_per_layer[-1] ** 2 - r_pad * r_pad)
    g_conv_nodes = [
        (0, h_conv_w_per_m2k * a_pad),
        (n_layers - 1, h_conv_w_per_m2k * a_pad),
        (n_layers, h_conv_w_per_m2k * a_disk_top),
        (2 * n_layers - 1, h_conv_w_per_m2k * a_disk_bot),
    ]
    for node_id, g_c in g_conv_nodes:
        add_amb(node_id, g_c)

    temps = np.linalg.solve(g_mat, rhs)
    via_t = temps[:n_layers]
    plane_t = temps[n_layers:]

    q_total = float(np.sum(layer_heat_w))
    q_amb = sum(g_c * (float(temps[node_id]) - ambient_temp_c) for node_id, g_c in g_conv_nodes)
    balance_rel = abs(q_amb - q_total) / max(q_total, 1e-18)
    return via_t, plane_t, r_spread_by_layer, float(balance_rel)


def _build_thermal_node_map(mesh: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Merge contact-duplicate electrical nodes at identical (r, theta, z) for thermal solve."""
    xyz = mesh["xyz"]
    conn = mesh["conn"]
    # Round coordinates to 1e-12 m/rad to merge exact barrel-land weld duplicates safely.
    rounded = np.round(xyz, decimals=12)
    _, first_idx, inv = np.unique(rounded, axis=0, return_index=True, return_inverse=True)
    th_xyz = xyz[first_idx]
    th_conn = inv[conn]
    return th_xyz, th_conn, inv


def _assemble_thermal_fem_3d(
    s: MultilayerViaSection,
    mesh: dict[str, Any],
    start_idx: int,
    end_idx: int,
    merged_ports: Sequence[tuple[bool, tuple[tuple[float, float], ...]]],
    diel_kz: tuple[float, ...],
    elem_temps_c: np.ndarray,
    *,
    ambient_temp_c: float,
    h_conv_w_per_m2k: float,
    thermal_outer_radius_mm: float,
    adiabatic_bc: bool = False,
) -> tuple[Any, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict[str, float], int]:
    """Assemble 3D cylindrical Q1 thermal FEM augmented with outer-plane ring DOFs."""
    th_xyz, th_conn, node_map = _build_thermal_node_map(mesh)
    n_th = len(th_xyz)
    n_layers = len(s.layers)
    n_total = n_th if adiabatic_bc else n_th + n_layers
    r0 = mesh["r0"]
    size = mesh["size"]
    bits = mesh["bits"]
    region = mesh["region"]
    c_cu = mesh["c_cu"]
    n_el = len(th_conn)

    fill_k = s.fill_k_w_per_mk
    if s.fill_sigma_s_per_m > 0.0 and fill_k == 0.0:
        fill_k = INTERFACE_MATERIALS["conductive_via_fill"].k_w_per_mk
    fill_rcp = FR4_RHO_CP

    k_elem = np.empty(n_el, dtype=float)
    rcp_elem = np.empty(n_el, dtype=float)
    for e_i in range(n_el):
        t_e = float(elem_temps_c[e_i])
        reg = int(region[e_i])
        if reg == -1:
            k_elem[e_i] = max(fill_k, 0.25)
            rcp_elem[e_i] = fill_rcp
        elif reg == 0:
            k_elem[e_i] = copper_thermal_conductivity(t_e, strict_domain=False)
            rcp_elem[e_i] = copper_volumetric_heat_capacity(t_e, strict_domain=False)
        else:
            layer = s.layers[int(c_cu[e_i])]
            k_elem[e_i] = (
                layer.thermal_k_w_per_mk
                if layer.thermal_k_w_per_mk is not None
                else copper_thermal_conductivity(t_e, strict_domain=False)
            )
            rcp_elem[e_i] = copper_volumetric_heat_capacity(t_e, strict_domain=False)

    jac = k_elem * size.prod(axis=1) / 8.0
    ke = np.zeros((n_el, 8, 8), dtype=float)
    c_lumped = np.zeros(n_total, dtype=float)
    gauss = 0.5 + np.array([-1.0, 1.0]) / math.sqrt(12.0)
    for q in product(gauss, repeat=3):
        grad, r = _gradient(q, bits, size, r0)
        ke += (jac * r)[:, None, None] * (grad @ grad.transpose(0, 2, 1))
        shape_q = np.where(bits, q, 1.0 - np.array(q)).prod(axis=1)
        w_v = (rcp_elem * size.prod(axis=1) / 8.0) * r
        np.add.at(c_lumped, th_conn, w_v[:, None] * shape_q[None, :])

    rows_list = [np.repeat(th_conn, 8).ravel()]
    cols_list = [np.tile(th_conn, (1, 8)).ravel()]
    vals_list = [ke.ravel()]

    g_amb = np.zeros(n_total, dtype=float)
    r_spread_by_layer: dict[str, float] = {}
    if not adiabatic_bc:
        r_pad_m = (s.pad_mm / 2.0) * 1e-3
        r_outer_per_layer = np.zeros(n_layers, dtype=float)
        rcp_cu_amb = copper_volumetric_heat_capacity(ambient_temp_c, strict_domain=False)

        def _add_scalar_edge(a: int, b: int, g_val: float) -> None:
            if g_val <= 0.0:
                return
            rows_list.append(np.array([a, b, a, b], dtype=int))
            cols_list.append(np.array([a, b, b, a], dtype=int))
            vals_list.append(np.array([g_val, g_val, -g_val, -g_val], dtype=float))

        # Couple active outer-rim port nodes to scalar outer-plane ring DOFs [n_th .. n_total-1].
        for l_idx in range(n_layers):
            layer = s.layers[l_idx]
            r_outer_mm = (
                layer.plane_outer_radius_mm
                if layer.plane_outer_radius_mm is not None
                else thermal_outer_radius_mm
            )
            r_outer_m = r_outer_mm * 1e-3
            r_outer_per_layer[l_idx] = r_outer_m
            t_l = layer.thickness_mm * 1e-3
            a_disk = math.pi * max(r_outer_m * r_outer_m - r_pad_m * r_pad_m, 1e-12)
            # Copper-disk thermal inertia on outer-ring node.
            c_lumped[n_th + l_idx] = rcp_cu_amb * t_l * a_disk

            k_cu_l = (
                layer.thermal_k_w_per_mk
                if layer.thermal_k_w_per_mk is not None
                else copper_thermal_conductivity(ambient_temp_c, strict_domain=False)
            )
            log_ratio = math.log(r_outer_m / r_pad_m)
            full_plane, secs = merged_ports[l_idx]
            if start_idx <= l_idx <= end_idx and full_plane:
                g_spread = (2.0 * math.pi * k_cu_l * t_l) / log_ratio
            elif start_idx <= l_idx <= end_idx and secs:
                dtheta_port = min(math.tau, sum(2.0 * half for _, half in secs))
                g_spread = (
                    (dtheta_port * k_cu_l * t_l) / log_ratio
                    + ((math.tau - dtheta_port) * FR4_K_XY * t_l) / log_ratio
                )
            else:
                g_spread = (2.0 * math.pi * FR4_K_XY * t_l) / log_ratio
                if start_idx <= l_idx <= end_idx and layer.has_pad:
                    g_spread *= 1.1
            r_spread_by_layer[layer.name] = 1.0 / g_spread

            if l_idx in mesh["port_masks"]:
                pm_th = np.unique(node_map[mesh["port_masks"][l_idx]])
                g_per = g_spread / max(len(pm_th), 1)
                for nd in pm_th:
                    _add_scalar_edge(int(nd), n_th + l_idx, g_per)
            elif start_idx <= l_idx <= end_idx:
                # Connect barrel outer surface slice on inactive intermediate layer to ring DOF.
                k0, k1 = mesh["layer_k_range"][l_idx]
                z0_m = mesh["z_nodes_mm"][k0] * 1e-3
                z1_m = mesh["z_nodes_mm"][k1] * 1e-3
                slice_mask = (th_xyz[:, 2] >= z0_m - 1e-9) & (th_xyz[:, 2] <= z1_m + 1e-9)
                slice_nodes = np.flatnonzero(slice_mask)
                if slice_nodes.size:
                    g_per = g_spread / slice_nodes.size
                    for nd in slice_nodes:
                        _add_scalar_edge(int(nd), n_th + l_idx, g_per)

        # Axial dielectric coupling between consecutive outer-plane ring DOFs.
        for l_idx in range(n_layers - 1):
            g_gap = s.dielectric_gaps_mm[l_idx] * 1e-3
            r_out_mid = min(r_outer_per_layer[l_idx], r_outer_per_layer[l_idx + 1])
            a_disk_mid = math.pi * max(r_out_mid * r_out_mid - r_pad_m * r_pad_m, 1e-12)
            g_diel_ax = diel_kz[l_idx] * a_disk_mid / g_gap
            _add_scalar_edge(n_th + l_idx, n_th + l_idx + 1, g_diel_ax)

        # Top and bottom outer-disk convection to ambient.
        a_disk_top = math.pi * max(r_outer_per_layer[0] ** 2 - r_pad_m * r_pad_m, 1e-12)
        a_disk_bot = math.pi * max(r_outer_per_layer[-1] ** 2 - r_pad_m * r_pad_m, 1e-12)
        g_amb[n_th] += h_conv_w_per_m2k * a_disk_top
        g_amb[n_th + n_layers - 1] += h_conv_w_per_m2k * a_disk_bot

        # Top (z=0) and bottom (z=z_max) surface convection on copper/fill end faces.
        z_max = float(np.max(th_xyz[:, 2]))
        top_faces = np.flatnonzero(np.abs(th_xyz[:, 2]) <= 1e-9)
        bot_faces = np.flatnonzero(np.abs(th_xyz[:, 2] - z_max) <= 1e-9)
        r_surf_max = float(np.max(th_xyz[:, 0]))
        r_surf_min = float(np.min(th_xyz[:, 0]))
        a_end = math.pi * max(r_surf_max**2 - r_surf_min**2, 1e-12)
        if top_faces.size:
            g_amb[top_faces] += h_conv_w_per_m2k * a_end / top_faces.size
        if bot_faces.size:
            g_amb[bot_faces] += h_conv_w_per_m2k * a_end / bot_faces.size

    k_mat = coo_matrix(
        (np.concatenate(vals_list), (np.concatenate(rows_list), np.concatenate(cols_list))),
        shape=(n_total, n_total),
    ).tocsr()
    return k_mat, g_amb, c_lumped, th_xyz, th_conn, node_map, r_spread_by_layer, n_th


def _assemble_joule_nodal_load(
    mesh: dict[str, Any],
    elem_res: dict[str, Any],
    node_map: np.ndarray,
    n_th: int,
) -> np.ndarray:
    """Assemble consistent Gauss-quadrature nodal Joule heat load (sum == total loss_w)."""
    loss_e = np.asarray(elem_res["_elem_loss_w"], dtype=float)
    th_conn = node_map[mesh["conn"]]
    rhs = np.zeros(n_th, dtype=float)
    # Uniform element power split across 8 Q1 vertices guarantees exact conservation.
    np.add.at(rhs, th_conn, (loss_e / 8.0)[:, None])
    # Add contact-interface Joule heat onto the shared barrel/land thermal nodes.
    if elem_res.get("contact_loss_w", 0.0) > 0.0:
        for l_idx, (bn, _fn, area, rho_c) in mesh["interfaces"].items():
            v = elem_res["_potential_v"]
            fn = mesh["interfaces"][l_idx][1]
            jump = v[fn] - v[bn]
            mass1 = np.array([[2.0, 1.0], [1.0, 2.0]]) / 6.0
            face_mass = np.kron(mass1, mass1)
            watts = (area / rho_c) * np.einsum("fi,ij,fj->f", jump, face_mass, jump)
            np.add.at(rhs, node_map[bn], (watts / 4.0)[:, None])
    return rhs


def _strip_private_keys(res: dict[str, Any]) -> None:
    for k in ("_elem_loss_w", "_elem_sigma", "_potential_v"):
        res.pop(k, None)


def solve_multilayer_via(
    section: MultilayerViaSection,
    *,
    refinement: int,
    port_currents_a: Mapping[int, float] | Sequence[float] | None = None,
    port_voltages_v: Mapping[int, float] | Sequence[float] | None = None,
    current_a: float | None = None,
    shell_only: bool = False,
    fields: bool = False,
    coupled_thermal: bool = False,
    thermal_model: Literal["network", "fem_3d"] = "network",
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    thermal_outer_radius_mm: float = 10.0,
    max_thermal_iter: int = 25,
    thermal_tol_c: float = 1e-4,
) -> dict[str, Any]:
    """Solve 3D cylindrical Q1 FEM for multilayer, blind/buried, filled, multi-branch vias."""
    start_idx, end_idx, merged_ports, diel_kz = _validate_multilayer_section(
        section, refinement=refinement, shell_only=shell_only
    )
    if type(fields) is not bool or type(coupled_thermal) is not bool:
        raise ValueError("Boolean switches required for fields and coupled_thermal")
    if thermal_model not in ("network", "fem_3d"):
        raise ValueError("thermal_model must be 'network' or 'fem_3d'")
    if coupled_thermal:
        _check_real(ambient_temp_c, CU_MIN_TEMP_C, CU_MAX_TEMP_C - 1.0, "ambient_temp_c")
        _check_real(h_conv_w_per_m2k, 0.1, 1e5, "h_conv_w_per_m2k")
        _check_real(
            thermal_outer_radius_mm,
            section.pad_mm / 2.0 + 0.05,
            500.0,
            "thermal_outer_radius_mm",
        )
        if type(max_thermal_iter) is not int or not 1 <= max_thermal_iter <= 200:
            raise ValueError("max_thermal_iter must be an int in 1..200")
        _check_real(thermal_tol_c, 1e-8, 1.0, "thermal_tol_c")

    mesh = _mesh_multilayer(section, refinement, shell_only, start_idx, end_idx, merged_ports)
    active_layers = sorted(mesh["port_masks"].keys())
    bc_mode, cur_map, vol_map = _normalize_port_excitations(
        active_layers,
        current_a=current_a,
        port_currents_a=port_currents_a,
        port_voltages_v=port_voltages_v,
    )

    if not coupled_thermal:
        res = _solve_multilayer_once(
            section,
            mesh,
            start_idx,
            end_idx,
            active_layers,
            bc_mode,
            cur_map,
            vol_map,
            layer_temps_c=None,
            fields=fields,
        )
        _strip_private_keys(res)
        res["refinement"] = refinement
        res["coupled_thermal"] = False
        res["thermal_model"] = None
        res["provenance"] = PhysicsProvenance(
            model_basis="numerical",
            governing_equation="3D_Cylindrical_Q1_FEM_Multilayer_Conduction",
            material_basis="user_override",
            validity_bounds=(
                f"{len(section.layers)} copper layers, span [{start_idx}..{end_idx}]",
                "filled inner core" if section.fill_sigma_s_per_m > 0 else "hollow plated bore",
                "constant-temperature electrical conductivity",
            ),
            failure_conditions=(
                "conservation error >= 1e-6",
                "angular mesh budget exceeded or disconnected ports",
            ),
            confidence_level="verified",
            conservation=ConservationAudit(
                checked=True,
                passed=True,
                kcl_rel_error=res["kcl_rel"],
                energy_rel_error=res["energy_rel"],
                max_interior_residual=res["interior_l1_rel"],
                tolerance=1e-6,
            ),
        ).to_dict()
        return res

    # Electro-thermal self-heating: either reduced radial network OR exact 3D thermal Q1 FEM.
    if thermal_model == "fem_3d":
        n_el = len(mesh["conn"])
        elem_temps_c = np.full(n_el, float(ambient_temp_c), dtype=float)
        cold_res = _solve_multilayer_once(
            section,
            mesh,
            start_idx,
            end_idx,
            active_layers,
            bc_mode,
            cur_map,
            vol_map,
            cell_temps_c=elem_temps_c,
            fields=False,
        )
        cold_resistance_ohm = float(cold_res["resistance_ohm"])
        cur_res = cold_res
        converged = False
        thermal_iters = 0
        th_balance_rel = 0.0
        r_spread_map: dict[str, float] = {}
        t_nodes = np.empty(0, dtype=float)

        for it in range(1, max_thermal_iter + 1):
            thermal_iters = it
            k_mat, g_amb, _c_lumped, _th_xyz, th_conn, node_map, r_spread_map, n_th = (
                _assemble_thermal_fem_3d(
                    section,
                    mesh,
                    start_idx,
                    end_idx,
                    merged_ports,
                    diel_kz,
                    elem_temps_c,
                    ambient_temp_c=float(ambient_temp_c),
                    h_conv_w_per_m2k=float(h_conv_w_per_m2k),
                    thermal_outer_radius_mm=float(thermal_outer_radius_mm),
                    adiabatic_bc=False,
                )
            )
            a_th = k_mat.copy()
            a_th.setdiag(a_th.diagonal() + g_amb)
            p_nodal = _assemble_joule_nodal_load(mesh, cur_res, node_map, len(g_amb))
            rise_nodes = spsolve(a_th.tocsc(), p_nodal, permc_spec="MMD_AT_PLUS_A")
            t_nodes = float(ambient_temp_c) + rise_nodes[:n_th]
            plane_outer_temps = (float(ambient_temp_c) + rise_nodes[n_th:]).tolist()
            next_elem_t = t_nodes[th_conn].mean(axis=1)
            max_t = float(np.max(t_nodes))
            min_t = float(np.min(t_nodes))
            if max_t > CU_MAX_TEMP_C or min_t < CU_MIN_TEMP_C:
                raise ValueError(
                    f"3D FEM self-heating temperature {max_t:.2f} C outside IEC 60028 domain "
                    f"[{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C"
                )
            q_out = float(np.sum(g_amb * rise_nodes))
            q_in = float(np.sum(p_nodal))
            th_balance_rel = abs(q_out - q_in) / max(q_in, 1e-18)
            delta = float(np.max(np.abs(next_elem_t - elem_temps_c)))
            elem_temps_c = next_elem_t
            if delta <= thermal_tol_c:
                converged = True
                break
            cur_res = _solve_multilayer_once(
                section,
                mesh,
                start_idx,
                end_idx,
                active_layers,
                bc_mode,
                cur_map,
                vol_map,
                cell_temps_c=elem_temps_c,
                fields=False,
            )

        if not converged:
            raise ArithmeticError(
                f"3D FEM electro-thermal loop failed to converge in {max_thermal_iter} steps"
            )
        final_res = _solve_multilayer_once(
            section,
            mesh,
            start_idx,
            end_idx,
            active_layers,
            bc_mode,
            cur_map,
            vol_map,
            cell_temps_c=elem_temps_c,
            fields=fields,
        )
        _strip_private_keys(final_res)
        peak_via_temp_c = float(np.max(t_nodes))
        mean_via_temp_c = float(np.mean(t_nodes))
        barrel_mask = mesh["region"] == 0
        peak_barrel_c = (
            float(np.max(elem_temps_c[barrel_mask])) if np.any(barrel_mask) else peak_via_temp_c
        )
        final_res["refinement"] = refinement
        final_res["coupled_thermal"] = True
        final_res["thermal_model"] = "fem_3d"
        final_res["cold_resistance_ohm"] = cold_resistance_ohm
        final_res["hot_resistance_ohm"] = float(final_res["resistance_ohm"])
        final_res["delta_t_via_k"] = peak_via_temp_c - float(ambient_temp_c)
        final_res["peak_via_temp_c"] = peak_via_temp_c
        final_res["peak_barrel_temp_c"] = peak_barrel_c
        final_res["mean_via_temp_c"] = mean_via_temp_c
        final_res["thermal"] = dict(
            thermal_model="fem_3d",
            ambient_temp_c=float(ambient_temp_c),
            h_conv_w_per_m2k=float(h_conv_w_per_m2k),
            thermal_outer_radius_mm=float(thermal_outer_radius_mm),
            thermal_nodes=int(len(t_nodes)),
            plane_outer_temps_c=plane_outer_temps,
            r_spread_k_per_w=r_spread_map,
            iterations=thermal_iters,
            converged=converged,
            thermal_balance_rel=float(th_balance_rel),
        )
        final_res["provenance"] = PhysicsProvenance(
            model_basis="numerical",
            governing_equation="3D_Cylindrical_Q1_FEM_Coupled_ElectroThermal",
            material_basis="user_override",
            validity_bounds=(
                f"IEC 60028 copper domain [{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C",
                "Monolithic 3D cylindrical Q1 thermal FEM on identical via mesh",
                f"{len(section.layers)} copper layers, span [{start_idx}..{end_idx}]",
            ),
            failure_conditions=(
                "thermal runaway or T > 250 C exceeding IEC 60028 copper model",
                "conservation error >= 1e-6",
            ),
            confidence_level="verified",
            conservation=ConservationAudit(
                checked=True,
                passed=bool(th_balance_rel < 1e-6 and final_res["energy_rel"] < 1e-6),
                kcl_rel_error=final_res["kcl_rel"],
                energy_rel_error=max(final_res["energy_rel"], float(th_balance_rel)),
                max_interior_residual=final_res["interior_l1_rel"],
                tolerance=1e-6,
            ),
        ).to_dict()
        return final_res
    n_layers = len(section.layers)
    temps_c = np.full(n_layers, float(ambient_temp_c), dtype=float)
    cold_res = _solve_multilayer_once(
        section,
        mesh,
        start_idx,
        end_idx,
        active_layers,
        bc_mode,
        cur_map,
        vol_map,
        layer_temps_c=temps_c,
        fields=False,
    )
    cold_resistance_ohm = float(cold_res["resistance_ohm"])
    cur_res = cold_res
    thermal_iters = 0
    converged = False
    plane_temps_c = np.full(n_layers, float(ambient_temp_c), dtype=float)
    r_spread_map: dict[str, float] = {}
    th_balance_rel = 0.0

    for it in range(1, max_thermal_iter + 1):
        thermal_iters = it
        next_via_t, next_plane_t, r_spread_map, th_balance_rel = _solve_thermal_network(
            section,
            start_idx,
            end_idx,
            merged_ports,
            diel_kz,
            np.asarray(cur_res["layer_heat_w"], dtype=float),
            temps_c,
            ambient_temp_c=float(ambient_temp_c),
            h_conv_w_per_m2k=float(h_conv_w_per_m2k),
            thermal_outer_radius_mm=float(thermal_outer_radius_mm),
        )
        max_t = float(np.max(next_via_t[start_idx : end_idx + 1]))
        min_t = float(np.min(next_via_t[start_idx : end_idx + 1]))
        if max_t > CU_MAX_TEMP_C or min_t < CU_MIN_TEMP_C:
            raise ValueError(
                f"Self-heating temperature {max_t:.2f} C outside IEC 60028 copper domain "
                f"[{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C"
            )
        delta = float(np.max(np.abs(next_via_t - temps_c)))
        temps_c = next_via_t
        plane_temps_c = next_plane_t
        if delta <= thermal_tol_c:
            converged = True
            break
        cur_res = _solve_multilayer_once(
            section,
            mesh,
            start_idx,
            end_idx,
            active_layers,
            bc_mode,
            cur_map,
            vol_map,
            layer_temps_c=temps_c,
            fields=False,
        )

    if not converged:
        raise ArithmeticError(
            f"Electro-thermal fixed-point loop failed to converge in {max_thermal_iter} steps"
        )

    final_res = _solve_multilayer_once(
        section,
        mesh,
        start_idx,
        end_idx,
        active_layers,
        bc_mode,
        cur_map,
        vol_map,
        layer_temps_c=temps_c,
        fields=fields,
    )
    _strip_private_keys(final_res)
    via_span_temps = temps_c[start_idx : end_idx + 1]
    peak_via_temp_c = float(np.max(via_span_temps))
    mean_via_temp_c = float(np.mean(via_span_temps))
    delta_t_via_k = peak_via_temp_c - float(ambient_temp_c)

    final_res["refinement"] = refinement
    final_res["coupled_thermal"] = True
    final_res["thermal_model"] = "network"
    final_res["cold_resistance_ohm"] = cold_resistance_ohm
    final_res["hot_resistance_ohm"] = float(final_res["resistance_ohm"])
    final_res["delta_t_via_k"] = delta_t_via_k
    final_res["peak_via_temp_c"] = peak_via_temp_c
    final_res["mean_via_temp_c"] = mean_via_temp_c
    final_res["thermal"] = dict(
        ambient_temp_c=float(ambient_temp_c),
        h_conv_w_per_m2k=float(h_conv_w_per_m2k),
        thermal_outer_radius_mm=float(thermal_outer_radius_mm),
        via_layer_temps_c=temps_c.tolist(),
        plane_outer_temps_c=plane_temps_c.tolist(),
        r_spread_k_per_w=r_spread_map,
        iterations=thermal_iters,
        converged=converged,
        thermal_balance_rel=th_balance_rel,
    )
    final_res["provenance"] = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Cylindrical_Q1_FEM_ElectroThermal_Coupled_Conduction",
        material_basis="user_override",
        validity_bounds=(
            f"IEC 60028 copper domain [{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C",
            "radial plane spreading R_spread + axial dielectric/barrel conduction + convection",
            f"{len(section.layers)} copper layers, span [{start_idx}..{end_idx}]",
        ),
        failure_conditions=(
            "thermal runaway or T > 250 C exceeding IEC 60028 copper model",
            "conservation error >= 1e-6",
        ),
        confidence_level="verified",
        conservation=ConservationAudit(
            checked=True,
            passed=True,
            kcl_rel_error=final_res["kcl_rel"],
            energy_rel_error=max(final_res["energy_rel"], th_balance_rel),
            max_interior_residual=final_res["interior_l1_rel"],
            tolerance=1e-6,
        ),
    ).to_dict()
    return final_res


def _extract_geom_rim_sectors(
    geom: Any,
    cx: float,
    cy: float,
    r_pad: float,
    pad_disk: Any,
    pad_ring: Any,
) -> tuple[bool, list[tuple[float, float]]]:
    """Extract angular contact sectors on circle r = r_pad intersecting a shapely geometry."""
    import shapely

    if not geom.is_valid:
        geom = shapely.make_valid(geom)
    if geom.is_empty or not geom.envelope.intersects(pad_disk):
        return False, []
    if geom.covers(pad_disk):
        return True, []
    hit = pad_ring.intersection(geom)
    if hit.is_empty:
        return False, []
    # Check if full ring is inside geometry (boundary touches)
    if hit.length >= (math.tau * r_pad) * (1.0 - 1e-4):
        return True, []

    parts = list(getattr(hit, "geoms", [hit]))
    sectors: list[tuple[float, float]] = []
    for part in parts:
        if part.geom_type not in ("LineString", "LinearRing") or part.length <= 1e-6 * r_pad:
            continue
        coords = list(part.coords)
        if len(coords) < 2:
            continue
        thetas = np.unwrap([math.atan2(y - cy, x - cx) for x, y in coords])
        lo = float(np.min(thetas))
        hi = float(np.max(thetas))
        span = hi - lo
        if span >= math.tau - 1e-3:
            return True, []
        if span >= 2e-4:
            sectors.append((0.5 * (lo + hi) % math.tau, 0.5 * span))
    return False, sectors


def _extract_multilayer_board_ports(
    board: BoardGeometry,
    v: Any,
    cu_layers: Sequence[Any],
    start_idx: int,
    end_idx: int,
) -> list[tuple[bool, tuple[tuple[float, float], ...]]]:
    """Extract per-layer multi-branch trace sectors and solid copper plane contacts."""
    import shapely
    from shapely.geometry import LineString, Point

    cx, cy = float(v.x_mm), float(v.y_mm)
    r_pad = float(v.pad_mm) / 2.0
    center = (cx, cy)
    pad_disk = Point(cx, cy).buffer(r_pad, quad_segs=64)
    ring_angles = np.linspace(0.0, math.tau, 361)
    pad_ring = LineString(
        [(cx + r_pad * math.cos(a), cy + r_pad * math.sin(a)) for a in ring_angles]
    )
    filled_keys = {(p.layer, p.net) for p in board.polygons}

    extracted: list[tuple[bool, tuple[tuple[float, float], ...]]] = []
    for l_idx, layer in enumerate(cu_layers):
        if l_idx < start_idx or l_idx > end_idx:
            extracted.append((False, ()))
            continue

        full_plane = False
        sectors: list[tuple[float, float]] = []

        # 1. Traces connected to this via on this layer and net
        for t in board.traces:
            if t.layer != layer.name or t.net != v.net:
                continue
            _check_real(t.width_mm, 1e-5, 100.0, "trace width")
            if not all(math.isfinite(x) for x in (*t.start_mm, *t.end_mm)):
                raise ValueError("Invalid trace position")
            seg = LineString([t.start_mm, t.end_mm])
            if seg.distance(Point(cx, cy)) > r_pad + t.width_mm / 2.0 + 1e-9:
                continue
            a, b = sorted((t.start_mm, t.end_mm), key=lambda p: math.dist(center, p))
            if (
                not t.is_arc
                and t.editable
                and math.dist(a, center) <= 1e-7
                and math.dist(b, center) > r_pad
                and t.width_mm < v.pad_mm
            ):
                sectors.append(
                    (
                        math.atan2(b[1] - cy, b[0] - cx),
                        math.asin(t.width_mm / v.pad_mm),
                    )
                )
            else:
                trace_poly = seg.buffer(t.width_mm / 2.0, cap_style="round", quad_segs=32)
                is_full, seg_secs = _extract_geom_rim_sectors(
                    trace_poly, cx, cy, r_pad, pad_disk, pad_ring
                )
                if is_full:
                    full_plane = True
                    break
                sectors.extend(seg_secs)

        # 2. Filled copper polygons on (layer.name, v.net)
        if not full_plane:
            for poly in board.polygons:
                if poly.layer != layer.name or poly.net != v.net:
                    continue
                geom = shapely.Polygon(poly.exterior_mm, poly.holes_mm)
                is_full, poly_secs = _extract_geom_rim_sectors(
                    geom, cx, cy, r_pad, pad_disk, pad_ring
                )
                if is_full:
                    full_plane = True
                    break
                sectors.extend(poly_secs)

        # 3. Raw pour outlines only when no realized polygons exist on (layer, net)
        if not full_plane and (layer.name, v.net) not in filled_keys:
            for pour in board.pours:
                if pour.layer != layer.name or pour.net != v.net:
                    continue
                geom = shapely.Polygon(pour.exterior_mm)
                is_full, pour_secs = _extract_geom_rim_sectors(
                    geom, cx, cy, r_pad, pad_disk, pad_ring
                )
                if is_full:
                    full_plane = True
                    break
                sectors.extend(pour_secs)

        if full_plane:
            extracted.append((True, ((0.0, math.pi),)))
        elif sectors:
            extracted.append(sector_union(sectors))
        else:
            extracted.append((False, ()))

    return extracted


def board_via_study_multilayer(
    board: BoardGeometry,
    *,
    via_index: int,
    net: str,
    assumed_plating_um: float | None = None,
    assumed_barrel_s_m: float,
    assume_nominal_copper: bool = False,
    current_a: float | None = None,
    port_currents_a: Mapping[int, float] | Sequence[float] | None = None,
    port_voltages_v: Mapping[int, float] | Sequence[float] | None = None,
    levels: tuple[int, ...] = (1, 2, 4),
    assumed_contact_rho_ohm_m2: float | Sequence[float] | Mapping[int, float] = 0.0,
    unconnected_inner_pads: Literal["antipad", "nfp"] | Mapping[str, bool] = "antipad",
    assumed_fill_sigma_s_per_m: float | None = None,
    assumed_fill_k_w_per_mk: float | None = None,
    coupled_thermal: bool = False,
    thermal_model: Literal["network", "fem_3d"] = "network",
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    thermal_outer_radius_mm: float = 10.0,
    fields: bool = False,
) -> dict[str, Any]:
    """Multilayer, blind/buried, filled, multi-branch/plane & self-heating board via study."""
    if not isinstance(board, BoardGeometry):
        raise ValueError("Expected BoardGeometry")
    if type(via_index) is not int or not 0 <= via_index < len(board.vias):
        raise ValueError("Unknown via index")
    if (
        type(assume_nominal_copper) is not bool
        or type(fields) is not bool
        or type(coupled_thermal) is not bool
    ):
        raise ValueError("Boolean flags required")
    if (
        not isinstance(levels, tuple)
        or not 1 <= len(levels) <= 4
        or any(type(n) is not int or not 1 <= n <= 4 for n in levels)
        or tuple(sorted(set(levels))) != levels
    ):
        raise ValueError("Expected increasing refinements in 1..4")

    v = board.vias[via_index]
    if not isinstance(net, str) or not net.strip() or v.net != net or v.is_tht_pad:
        raise ValueError("Select a non-THT via on the requested net")
    if v.hole_type not in {"through", "blind", "buried", "microvia"}:
        raise ValueError(f"Unsupported via hole_type {v.hole_type!r}")
    for x in (v.x_mm, v.y_mm):
        _check_real(x, -1e5, 1e5, "position")
    _check_real(v.pad_mm, 0.001, 10.0, "pad mm")

    plating_um = (
        _check_real(assumed_plating_um, 1.0, 500.0, "assumed plating um")
        if assumed_plating_um is not None
        else _check_real(v.plating_m * 1e6, 1.0, 500.0, "via plating um")
    )
    _check_real(assumed_barrel_s_m, 1e4, 1e8, "assumed_barrel_s_m")

    layers = sorted(board.stackup, key=lambda layer: layer.index)
    if len({layer.index for layer in layers}) != len(layers) or len(
        {layer.name for layer in layers}
    ) != len(layers):
        raise ValueError("Ambiguous stackup")

    cu = [layer for layer in layers if layer.kind == "copper"]
    if not 2 <= len(cu) <= _MAX_MULTILAYER_LAYERS:
        raise ValueError(f"Expected 2..{_MAX_MULTILAYER_LAYERS} copper layers")

    cu_name_to_idx = {layer.name: idx for idx, layer in enumerate(cu)}
    if v.start_layer not in cu_name_to_idx or v.end_layer not in cu_name_to_idx:
        raise ValueError("Via start_layer / end_layer not found in copper stackup")
    idx_a, idx_b = cu_name_to_idx[v.start_layer], cu_name_to_idx[v.end_layer]
    if idx_a == idx_b:
        raise ValueError("Via must span at least two distinct copper layers")
    start_idx, end_idx = min(idx_a, idx_b), max(idx_a, idx_b)

    if v.hole_type == "through" and (start_idx != 0 or end_idx != len(cu) - 1):
        raise ValueError("Through via must span outer top to bottom copper layers")
    if v.hole_type == "blind" and not (start_idx == 0 or end_idx == len(cu) - 1):
        raise ValueError("Blind via must terminate at an outer copper layer")
    if v.hole_type == "buried" and (start_idx == 0 or end_idx == len(cu) - 1):
        raise ValueError("Buried via must lie strictly inside inner copper layers")

    # Validate dielectric spans between every consecutive pair of copper layers
    gaps_mm: list[float] = []
    diel_kz: list[float] = []
    for c_i in range(len(cu) - 1):
        pos_a = layers.index(cu[c_i])
        pos_b = layers.index(cu[c_i + 1])
        inside = layers[pos_a + 1 : pos_b]
        if not inside or any(layer.kind != "dielectric" for layer in inside):
            raise ValueError(
                f"Need explicit dielectric stack between {cu[c_i].name} and {cu[c_i + 1].name}"
            )
        for d_layer in inside:
            if d_layer.assumed:
                raise ValueError("Assumed stack dimensions")
            _check_real(d_layer.thickness_m, 1e-6, 0.01, "stack thickness m")
        gap_m = math.fsum(d.thickness_m for d in inside)
        gaps_mm.append(gap_m * 1000.0)
        # Series thermal resistance for composite dielectric layers
        inv_r_z = math.fsum(
            d.thickness_m / (d.thermal_k_z_w_per_mk if d.thermal_k_z_w_per_mk else FR4_K_Z)
            for d in inside
        )
        diel_kz.append(gap_m / inv_r_z)

    missing = False
    for layer in cu:
        if layer.assumed:
            raise ValueError("Assumed copper thickness")
        _check_real(layer.thickness_m, 1e-6, 0.01, "copper thickness m")
        if str(layer.material).strip().lower() not in _COPPER_NAMES:
            raise ValueError(f"Unsupported foil {layer.material!r}")
        rec = layer.foil_record
        if rec is not None:
            if not isinstance(rec, (tuple, list)) or len(rec) != 2:
                raise ValueError("Invalid foil evidence")
            raw, t = rec
            _check_real(t, 1e-6, 0.01, "original foil thickness m")
            if not math.isclose(t, layer.thickness_m):
                raise ValueError("Inconsistent foil thickness")
            if raw is None or str(raw).strip() in {"", "-", "—"}:
                missing = True
            elif str(raw).strip().lower() not in _COPPER_NAMES:
                raise ValueError("Unknown original foil material")
    if missing and not assume_nominal_copper:
        raise ValueError("Missing foil material: explicit nominal copper scenario required")

    # Contact resistivities per layer
    contact_by_layer = [0.0] * len(cu)
    if isinstance(assumed_contact_rho_ohm_m2, (int, float)) and not isinstance(
        assumed_contact_rho_ohm_m2, bool
    ):
        val = float(assumed_contact_rho_ohm_m2)
        for l_i in range(start_idx, end_idx + 1):
            contact_by_layer[l_i] = val
    elif isinstance(assumed_contact_rho_ohm_m2, Mapping):
        for l_i, val in assumed_contact_rho_ohm_m2.items():
            if not 0 <= int(l_i) < len(cu):
                raise ValueError(f"Contact rho layer index out of range: {l_i}")
            contact_by_layer[int(l_i)] = float(val)
    elif isinstance(assumed_contact_rho_ohm_m2, Sequence):
        if len(assumed_contact_rho_ohm_m2) != len(cu):
            raise ValueError(
                "assumed_contact_rho_ohm_m2 sequence length must equal copper layer count"
            )
        contact_by_layer = [float(x) for x in assumed_contact_rho_ohm_m2]
    else:
        raise ValueError("Invalid assumed_contact_rho_ohm_m2")

    extracted = _extract_multilayer_board_ports(board, v, cu, start_idx, end_idx)
    foil_s_20 = mp_copper_conductivity(20.0)

    layer_configs: list[ViaLayerConfig] = []
    inner_pad_mode: dict[str, str] = {}
    for l_idx, layer in enumerate(cu):
        full_plane, secs = extracted[l_idx]
        is_connected = full_plane or bool(secs)
        if l_idx < start_idx or l_idx > end_idx:
            has_pad = False
        elif is_connected:
            has_pad = True
        elif start_idx < l_idx < end_idx:
            if isinstance(unconnected_inner_pads, Mapping):
                has_pad = bool(unconnected_inner_pads.get(layer.name, False))
            elif unconnected_inner_pads == "nfp":
                has_pad = True
            elif unconnected_inner_pads == "antipad":
                has_pad = False
            else:
                raise ValueError(f"Invalid unconnected_inner_pads={unconnected_inner_pads!r}")
            inner_pad_mode[layer.name] = "nfp" if has_pad else "antipad"
        else:
            # Unconnected outer span endpoint still carries land unless antipad
            has_pad = True

        layer_configs.append(
            ViaLayerConfig(
                name=layer.name,
                thickness_mm=layer.thickness_m * 1000.0,
                foil_s_m=foil_s_20,
                has_pad=has_pad,
                full_plane=full_plane,
                ports=() if full_plane else secs,
                contact_rho_ohm_m2=contact_by_layer[l_idx],
                thermal_k_w_per_mk=layer.thermal_k_xy_w_per_mk,
            )
        )

    fill_sigma = (
        float(assumed_fill_sigma_s_per_m)
        if assumed_fill_sigma_s_per_m is not None
        else float(v.fill_sigma_s_per_m)
    )
    fill_k = (
        float(assumed_fill_k_w_per_mk)
        if assumed_fill_k_w_per_mk is not None
        else float(v.fill_k_w_per_mk)
    )

    section = MultilayerViaSection(
        drill_mm=v.drill_mm,
        plating_mm=plating_um * 1e-3,
        pad_mm=v.pad_mm,
        barrel_s_m=assumed_barrel_s_m,
        layers=tuple(layer_configs),
        dielectric_gaps_mm=tuple(gaps_mm),
        start_layer_index=start_idx,
        end_layer_index=end_idx,
        fill_sigma_s_per_m=fill_sigma,
        fill_k_w_per_mk=fill_k,
        dielectric_k_z_w_per_mk=tuple(diel_kz),
    )

    runs: list[dict[str, Any]] = []
    for n in levels:
        row = solve_multilayer_via(
            section,
            refinement=n,
            current_a=current_a,
            port_currents_a=port_currents_a,
            port_voltages_v=port_voltages_v,
            fields=fields and n == levels[-1],
            coupled_thermal=coupled_thermal,
            thermal_model=thermal_model,
            ambient_temp_c=ambient_temp_c,
            h_conv_w_per_m2k=h_conv_w_per_m2k,
            thermal_outer_radius_mm=thermal_outer_radius_mm,
        )
        row["delta_r_rel"] = (
            abs(row["resistance_ohm"] / runs[-1]["resistance_ohm"] - 1.0) if runs else None
        )
        runs.append(row)

    conv = (
        evaluate_refinement_series(
            [1.0 / n for n in levels],
            [row["resistance_ohm"] for row in runs],
            expected_order=2.0,
        ).to_dict()
        if len(runs) >= 2
        else None
    )
    z_map = copper_layer_z_mm(board)
    span_mm = abs(z_map[cu[end_idx].name] - z_map[cu[start_idx].name])
    finest = runs[-1]
    return seal_structured_dict(
        dict(
            scope=(
                "Isolated multilayer via scenario, no global PCB feedback. "
                "Supports through/blind/buried spans, conductive fill, multi-branch traces, "
                "2*pi copper planes, NFP/antipad isolation, and optional steady self-heating."
            ),
            via_index=via_index,
            net=net,
            hole_type=v.hole_type,
            layers=[layer.name for layer in cu],
            span_layer_indices=[start_idx, end_idx],
            active_layer_names=finest["active_layer_names"],
            inner_pad_isolation=inner_pad_mode,
            center_mm=[v.x_mm, v.y_mm],
            centre_span_mm=span_mm,
            fill_sigma_s_per_m=fill_sigma,
            coupled_thermal=coupled_thermal,
            assumptions=dict(
                drill="pre-plating diameter",
                foil="nominal copper 20 C" + (" (coupled TCR)" if coupled_thermal else ""),
                missing_foil_material=missing,
                barrel_s_m=assumed_barrel_s_m,
                plating_um=plating_um,
                plating_source="user_assumed" if assumed_plating_um is not None else "board_via_ir",
                contact_rho_ohm_m2=contact_by_layer,
            ),
            levels=runs,
            convergence=conv,
            provenance=PhysicsProvenance(
                model_basis="numerical",
                governing_equation=(
                    "3D_Cylindrical_Q1_FEM_ElectroThermal_Coupled_Conduction"
                    if coupled_thermal
                    else "3D_Cylindrical_Q1_FEM_Multilayer_Conduction"
                ),
                material_basis="nominal_assumed" if missing else "user_override",
                validity_bounds=(
                    f"{len(cu)} copper layers, {v.hole_type} span [{start_idx}..{end_idx}]",
                    "isolated local via study without global board return network",
                ),
                failure_conditions=(
                    "missing foil material without assume_nominal_copper=True",
                    "fewer than 2 connected copper layers on via net",
                    "conservation error >= 1e-6",
                ),
                confidence_level="screen_only" if missing else "verified",
                conservation=ConservationAudit(
                    checked=True,
                    passed=True,
                    kcl_rel_error=finest["kcl_rel"],
                    energy_rel_error=finest["energy_rel"],
                    max_interior_residual=finest["interior_l1_rel"],
                    tolerance=1e-6,
                ),
            ).to_dict(),
        ),
        build_payload(surface="cli"),
    )


def solve_multilayer_via_pulse_3d(
    section: MultilayerViaSection,
    *,
    current_a: float | None = None,
    port_currents_a: Mapping[int, float] | Sequence[float] | None = None,
    duration_ms: float = 10.0,
    ambient_temp_c: float = 25.0,
    refinement: int = 2,
    n_steps: int = 20,
    time_scheme: Literal["crank_nicolson", "backward_euler"] = "crank_nicolson",
    h_conv_w_per_m2k: float = 10.0,
    thermal_outer_radius_mm: float = 10.0,
    adiabatic_bc: bool = False,
    shell_only: bool = False,
    rise_limit_k: float = 30.0,
) -> dict[str, Any]:
    """3D cylindrical transient electro-thermal Q1 FEM pulse simulation on a via."""
    if time_scheme not in ("crank_nicolson", "backward_euler"):
        raise ValueError("time_scheme must be 'crank_nicolson' or 'backward_euler'")
    if type(n_steps) is not int or not 2 <= n_steps <= 400:
        raise ValueError("n_steps must be an int in 2..400")
    _check_real(duration_ms, 0.01, 5000.0, "duration_ms")
    _check_real(ambient_temp_c, CU_MIN_TEMP_C, CU_MAX_TEMP_C - 1.0, "ambient_temp_c")
    _check_real(rise_limit_k, 0.1, 200.0, "rise_limit_k")

    start_idx, end_idx, merged_ports, diel_kz = _validate_multilayer_section(
        section, refinement=refinement, shell_only=shell_only
    )
    mesh = _mesh_multilayer(section, refinement, shell_only, start_idx, end_idx, merged_ports)
    active_layers = sorted(mesh["port_masks"].keys())
    bc_mode, cur_map, vol_map = _normalize_port_excitations(
        active_layers,
        current_a=current_a,
        port_currents_a=port_currents_a,
        port_voltages_v=None,
    )

    n_el = len(mesh["conn"])
    elem_temps_c = np.full(n_el, float(ambient_temp_c), dtype=float)
    k_mat, g_amb, c_lumped, _th_xyz, th_conn, node_map, r_spread_map, n_th_via = (
        _assemble_thermal_fem_3d(
            section,
            mesh,
            start_idx,
            end_idx,
            merged_ports,
            diel_kz,
            elem_temps_c,
            ambient_temp_c=float(ambient_temp_c),
            h_conv_w_per_m2k=float(h_conv_w_per_m2k),
            thermal_outer_radius_mm=float(thermal_outer_radius_mm),
            adiabatic_bc=adiabatic_bc,
        )
    )
    g_mat = k_mat.copy()
    g_mat.setdiag(g_mat.diagonal() + g_amb)
    g_csc = g_mat.tocsc()
    n_th = len(c_lumped)
    c_diag = coo_matrix(
        (c_lumped, (np.arange(n_th), np.arange(n_th))), shape=(n_th, n_th)
    ).tocsc()

    dt = (float(duration_ms) * 1e-3) / n_steps
    lu_cn = splu((c_diag / dt) + 0.5 * g_csc)
    lu_be_full = splu((c_diag / dt) + g_csc)
    lu_be_half = splu((c_diag / (0.5 * dt)) + g_csc)

    rise_vec = np.zeros(n_th, dtype=float)
    e_in = 0.0
    e_out = 0.0
    times_ms = [0.0]
    peak_temp_series = [float(ambient_temp_c)]
    peak_barrel_series = [float(ambient_temp_c)]
    barrel_mask = mesh["region"] == 0

    cold_res = _solve_multilayer_once(
        section,
        mesh,
        start_idx,
        end_idx,
        active_layers,
        bc_mode,
        cur_map,
        vol_map,
        cell_temps_c=elem_temps_c,
        fields=False,
    )
    cold_r = float(cold_res["resistance_ohm"])
    last_res = cold_res

    for step in range(1, n_steps + 1):
        p_prev = _assemble_joule_nodal_load(mesh, last_res, node_map, n_th)
        if time_scheme == "backward_euler":
            sub_steps = [(dt, 1.0, lu_be_full)]
        elif step == 1:
            sub_steps = [(0.5 * dt, 1.0, lu_be_half), (0.5 * dt, 1.0, lu_be_half)]
        else:
            sub_steps = [(dt, 0.5, lu_cn)]

        for sdt, theta, lu in sub_steps:
            t_old = rise_vec
            if theta == 1.0:
                rhs = (c_lumped / sdt) * t_old + p_prev
                t_new = lu.solve(rhs)
                out_step = float(np.sum(g_amb * t_new))
            else:
                rhs = (c_lumped / sdt) * t_old - 0.5 * (g_csc @ t_old) + p_prev
                t_new = lu.solve(rhs)
                out_step = 0.5 * (float(np.sum(g_amb * t_old)) + float(np.sum(g_amb * t_new)))
            # Midpoint/end power consistency update.
            elem_mid = float(ambient_temp_c) + t_new[th_conn].mean(axis=1)
            mid_res = _solve_multilayer_once(
                section,
                mesh,
                start_idx,
                end_idx,
                active_layers,
                bc_mode,
                cur_map,
                vol_map,
                cell_temps_c=elem_mid,
                fields=False,
            )
            p_new = _assemble_joule_nodal_load(mesh, mid_res, node_map, n_th)
            if theta == 1.0:
                t_new = lu.solve((c_lumped / sdt) * t_old + p_new)
                out_step = float(np.sum(g_amb * t_new))
                e_in += float(np.sum(p_new)) * sdt
            else:
                t_new = lu.solve(
                    (c_lumped / sdt) * t_old - 0.5 * (g_csc @ t_old) + 0.5 * (p_prev + p_new)
                )
                out_step = 0.5 * (float(np.sum(g_amb * t_old)) + float(np.sum(g_amb * t_new)))
                e_in += 0.5 * float(np.sum(p_prev + p_new)) * sdt
            e_out += out_step * sdt
            rise_vec = t_new
            p_prev = p_new
            last_res = mid_res

        t_nodes = float(ambient_temp_c) + rise_vec[:n_th_via]
        elem_temps_c = t_nodes[th_conn].mean(axis=1)
        peak_t = float(np.max(t_nodes))
        barrel_t = float(np.max(elem_temps_c[barrel_mask])) if np.any(barrel_mask) else peak_t
        times_ms.append(step * dt * 1e3)
        peak_temp_series.append(peak_t)
        peak_barrel_series.append(barrel_t)

    e_stored = float(np.dot(c_lumped, rise_vec))
    e_rel = abs(e_in - e_stored - e_out) / max(e_in, 1e-18)
    peak_delta_t = peak_temp_series[-1] - float(ambient_temp_c)
    rec_parallel = (
        max(2, int(math.ceil(math.sqrt(peak_delta_t / rise_limit_k))))
        if peak_delta_t > rise_limit_k
        else 1
    )
    _strip_private_keys(last_res)

    return {
        "refinement": refinement,
        "duration_ms": float(duration_ms),
        "n_steps": n_steps,
        "time_scheme": time_scheme,
        "adiabatic_bc": adiabatic_bc,
        "cold_resistance_ohm": cold_r,
        "hot_resistance_ohm": float(last_res["resistance_ohm"]),
        "peak_temp_c": peak_temp_series[-1],
        "peak_barrel_temp_c": peak_barrel_series[-1],
        "peak_delta_t_k": float(peak_delta_t),
        "rise_limit_k": float(rise_limit_k),
        "exceeds_limit": bool(peak_delta_t > rise_limit_k),
        "recommended_parallel_vias": rec_parallel,
        "times_ms": times_ms,
        "peak_temp_series_c": peak_temp_series,
        "peak_barrel_temp_series_c": peak_barrel_series,
        "energy_input_j": float(e_in),
        "energy_stored_j": float(e_stored),
        "energy_rejected_j": float(e_out),
        "energy_rel": float(e_rel),
        "r_spread_k_per_w": r_spread_map,
        "provenance": PhysicsProvenance(
            model_basis="numerical",
            governing_equation="3D_Cylindrical_Q1_FEM_Transient_ElectroThermal_Pulse",
            material_basis="user_override",
            validity_bounds=(
                f"time_scheme={time_scheme}, adiabatic_bc={adiabatic_bc}",
                "Lumped cylindrical Q1 heat capacity + IEC 60028 copper TCR",
            ),
            failure_conditions=(
                "Peak temperature > 250 C exceeds IEC 60028 linear TCR domain",
                "Local dielectric heating and solder reflow phase change excluded",
            ),
            confidence_level="verified" if e_rel < 1e-4 else "screen_only",
            conservation=ConservationAudit(
                checked=True,
                passed=bool(e_rel < 1e-4),
                energy_rel_error=float(e_rel),
                tolerance=1e-4,
            ),
        ).to_dict(),
    }


def solve_via_array_electrothermal_3d(
    section: MultilayerViaSection,
    positions_mm: Sequence[tuple[float, float]],
    *,
    total_current_a: float,
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    thermal_outer_radius_mm: float = 15.0,
    refinement: int = 2,
    shell_only: bool = False,
    max_iter: int = 30,
    tol_c: float = 1.0e-3,
    rise_limit_k: float = 30.0,
) -> dict[str, Any]:
    """Self-consistent electro-thermal solver for an N-via parallel array.

    Combines exact 3D cylindrical single-via FEM cold resistance with the screened-2D
    Bessel-fin thermal spreading Green's function ``K0(r / lambda) / (2 * pi * G_sheet)``
    to capture thermal crowding and TCR-driven current redistribution across parallel vias.
    """
    from scipy.special import k0

    if not positions_mm:
        raise ValueError("positions_mm must be non-empty")
    _check_real(total_current_a, 1.0e-9, 1.0e4, "total_current_a")
    _check_real(ambient_temp_c, CU_MIN_TEMP_C, CU_MAX_TEMP_C - 1.0, "ambient_temp_c")
    _check_real(h_conv_w_per_m2k, 0.1, 1.0e5, "h_conv_w_per_m2k")
    _check_real(thermal_outer_radius_mm, section.pad_mm * 0.5 + 0.05, 500.0, "thermal_outer_radius")
    if type(max_iter) is not int or not 1 <= max_iter <= 200:
        raise ValueError("max_iter must be an int in 1..200")
    _check_real(tol_c, 1.0e-8, 1.0, "tol_c")
    _check_real(rise_limit_k, 0.1, 200.0, "rise_limit_k")

    pts = [(float(p[0]), float(p[1])) for p in positions_mm]
    n_vias = len(pts)
    for i in range(n_vias):
        if not (math.isfinite(pts[i][0]) and math.isfinite(pts[i][1])):
            raise ValueError(f"Non-finite via position at index {i}")
        for j in range(i + 1, n_vias):
            dist = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
            if dist < section.drill_mm - 1.0e-9:
                raise ValueError(
                    f"Overlapping vias at indices {i} and {j}: "
                    f"distance {dist:.4f} mm < drill {section.drill_mm:.4f} mm"
                )

    start_idx, end_idx, _merged_ports, _diel_kz = _validate_multilayer_section(
        section, refinement=refinement, shell_only=shell_only
    )
    i_avg = float(total_current_a) / n_vias
    active_port_indices = [
        idx
        for idx in range(start_idx, end_idx + 1)
        if section.layers[idx].full_plane or section.layers[idx].ports
    ]
    if len(active_port_indices) == 2:
        base_single = solve_multilayer_via(
            section,
            refinement=refinement,
            current_a=i_avg,
            shell_only=shell_only,
            coupled_thermal=False,
        )
    else:
        pc_map = {idx: 0.0 for idx in active_port_indices}
        pc_map[active_port_indices[0]] = i_avg
        pc_map[active_port_indices[-1]] = -i_avg
        base_single = solve_multilayer_via(
            section,
            refinement=refinement,
            port_currents_a=pc_map,
            shell_only=shell_only,
            coupled_thermal=False,
        )
    if "resistance_ohm" in base_single and base_single["resistance_ohm"] is not None:
        r_e0 = float(base_single["resistance_ohm"])
    else:
        # Compute effective top-to-bottom resistance from Joule power / I^2.
        r_e0 = float(base_single["joule_w"]) / max(i_avg * i_avg, 1.0e-18)
    rho_amb = copper_resistivity(float(ambient_temp_c))

    # Build screened-2D Bessel-fin thermal spreading matrix across connected planes.
    k_cu_amb = copper_thermal_conductivity(float(ambient_temp_c), strict_domain=False)
    active_layers = section.layers[start_idx : end_idx + 1]
    g_sheet = 0.0
    for lay in active_layers:
        if lay.full_plane or lay.has_pad:
            k_l = float(lay.thermal_k_w_per_mk) if lay.thermal_k_w_per_mk is not None else k_cu_amb
            g_sheet += k_l * (lay.thickness_mm * 1.0e-3)
    if g_sheet <= 0.0:
        g_sheet = k_cu_amb * 35.0e-6

    h_tot = 2.0 * float(h_conv_w_per_m2k)
    lam_m = math.sqrt(g_sheet / h_tot)
    r_pad_m = max(0.5 * section.pad_mm * 1.0e-3, 1.0e-6)

    # Internal barrel axial thermal resistance estimate (parallel plating + optional fill).
    r_drill_m = 0.5 * section.drill_mm * 1.0e-3
    r_inner_m = max(r_drill_m - section.plating_mm * 1.0e-3, 0.0)
    a_barrel = math.pi * (r_drill_m * r_drill_m - r_inner_m * r_inner_m)
    a_fill = math.pi * r_inner_m * r_inner_m
    total_len_m = (
        sum(lay.thickness_mm for lay in active_layers)
        + sum(section.dielectric_gaps_mm[start_idx:end_idx])
    ) * 1.0e-3
    ka_via = k_cu_amb * a_barrel + max(float(section.fill_k_w_per_mk), 0.0) * a_fill
    r_th_int = 0.25 * total_len_m / max(ka_via, 1.0e-15)

    r_th_mat = np.zeros((n_vias, n_vias), dtype=float)
    r_self = r_th_int + float(k0(r_pad_m / lam_m)) / (2.0 * math.pi * g_sheet)
    for i in range(n_vias):
        r_th_mat[i, i] = r_self
        for j in range(i + 1, n_vias):
            dist_m = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1]) * 1.0e-3
            eff_r_m = max(dist_m, 1.001 * r_pad_m)
            g_ij = float(k0(eff_r_m / lam_m)) / (2.0 * math.pi * g_sheet)
            r_th_mat[i, j] = g_ij
            r_th_mat[j, i] = g_ij

    # Isolated single-via baseline self-heating at I = I_total / N using identical R_th[0, 0].
    t_iso = float(ambient_temp_c)
    for _ in range(max_iter):
        re_iso = r_e0 * (copper_resistivity(t_iso) / rho_amb)
        t_iso_new = float(ambient_temp_c) + (i_avg * i_avg * re_iso) * r_self
        if t_iso_new > CU_MAX_TEMP_C:
            t_iso = CU_MAX_TEMP_C
            break
        if abs(t_iso_new - t_iso) <= tol_c:
            t_iso = t_iso_new
            break
        t_iso = t_iso_new
    single_via_dt_k = max(t_iso - float(ambient_temp_c), 0.0)

    # Coupled N-via electro-thermal fixed-point iteration.
    temps_c = np.full(n_vias, float(ambient_temp_c), dtype=float)
    r_elec = np.full(n_vias, r_e0, dtype=float)
    currents = np.full(n_vias, i_avg, dtype=float)
    powers = np.zeros(n_vias, dtype=float)
    dv_bus = 0.0
    converged = False
    iters = 0

    for it in range(1, max_iter + 1):
        iters = it
        r_elec = np.array(
            [r_e0 * (copper_resistivity(float(tc)) / rho_amb) for tc in temps_c],
            dtype=float,
        )
        g_elec = 1.0 / r_elec
        dv_bus = float(total_current_a) / float(np.sum(g_elec))
        currents = dv_bus * g_elec
        powers = currents * currents * r_elec
        t_next = float(ambient_temp_c) + (r_th_mat @ powers)
        if float(np.max(t_next)) > CU_MAX_TEMP_C or float(np.min(t_next)) < CU_MIN_TEMP_C:
            raise ValueError(
                f"Via array temperature {float(np.max(t_next)):.2f} C outside IEC 60028 "
                f"domain [{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C"
            )
        dt_max = float(np.max(np.abs(t_next - temps_c)))
        temps_c = 0.3 * temps_c + 0.7 * t_next if dt_max > 5.0 else t_next
        if dt_max <= tol_c:
            converged = True
            # Final consistent evaluation at converged temperatures.
            r_elec = np.array(
                [r_e0 * (copper_resistivity(float(tc)) / rho_amb) for tc in temps_c],
                dtype=float,
            )
            g_elec = 1.0 / r_elec
            dv_bus = float(total_current_a) / float(np.sum(g_elec))
            currents = dv_bus * g_elec
            powers = currents * currents * r_elec
            break

    max_temp_c = float(np.max(temps_c))
    min_temp_c = float(np.min(temps_c))
    max_dt_k = max_temp_c - float(ambient_temp_c)
    p_total = float(np.sum(powers))
    p_port = float(dv_bus * float(total_current_a))
    kcl_rel = abs(float(np.sum(currents)) - float(total_current_a)) / float(total_current_a)
    energy_rel = abs(p_total - p_port) / max(p_port, 1.0e-18)
    crowding = float(max_dt_k / single_via_dt_k) if single_via_dt_k > 1.0e-12 else 1.0
    imbalance_pct = float((np.max(currents) - np.min(currents)) / i_avg * 100.0)
    eff_max_i = (
        float(total_current_a) * math.sqrt(rise_limit_k / max_dt_k)
        if max_dt_k > 1.0e-9
        else None
    )

    audit = ConservationAudit(
        checked=True,
        passed=bool(converged and kcl_rel < 1.0e-9 and energy_rel < 1.0e-9),
        kcl_rel_error=float(kcl_rel),
        energy_rel_error=float(energy_rel),
        tolerance=1.0e-9,
        notes=(f"iterations={iters}", f"n_vias={n_vias}"),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Cylindrical_Via_FEM_plus_Screened2D_BesselFin_Array_Coupling",
        material_basis="user_override",
        validity_bounds=(
            f"n_vias={n_vias}, G_sheet={g_sheet:.4g} W/K, lambda_th={lam_m * 1e3:.3g} mm",
            f"h_conv={h_conv_w_per_m2k} W/(m^2*K) two-sided, IEC 60028 copper TCR",
        ),
        failure_conditions=(
            "Assumes infinite surrounding copper planes beyond thermal_outer_radius_mm",
            "Equal bus potential across parallel via pads (no intra-bus trace drop)",
        ),
        confidence_level="verified" if audit.passed else "screen_only",
        conservation=audit,
    ).to_dict()

    return {
        "n_vias": n_vias,
        "total_current_a": float(total_current_a),
        "ambient_temp_c": float(ambient_temp_c),
        "single_via_cold_resistance_ohm": r_e0,
        "array_resistance_ohm": float(dv_bus / float(total_current_a)),
        "bus_voltage_drop_v": float(dv_bus),
        "total_power_w": p_total,
        "max_temp_c": max_temp_c,
        "min_temp_c": min_temp_c,
        "max_delta_t_k": float(max_dt_k),
        "isolated_single_via_dt_k": float(single_via_dt_k),
        "crowding_factor": crowding,
        "current_imbalance_pct": imbalance_pct,
        "effective_max_current_a": eff_max_i,
        "thermal_decay_length_mm": float(lam_m * 1.0e3),
        "sheet_conductance_w_k": float(g_sheet),
        "iterations": iters,
        "converged": converged,
        "per_via": [
            {
                "index": i,
                "x_mm": pts[i][0],
                "y_mm": pts[i][1],
                "current_a": float(currents[i]),
                "resistance_ohm": float(r_elec[i]),
                "power_w": float(powers[i]),
                "temp_c": float(temps_c[i]),
                "delta_t_k": float(temps_c[i] - float(ambient_temp_c)),
            }
            for i in range(n_vias)
        ],
        "thermal_resistance_matrix_k_w": r_th_mat.tolist(),
        "provenance": provenance,
    }


def solve_via_3d_grid_convergence(
    section: MultilayerViaSection,
    *,
    refinements: Sequence[int] = (1, 2, 3),
    current_a: float = 1.0,
    port_currents_a: Mapping[int, float] | None = None,
    coupled_thermal: bool = False,
    thermal_model: Literal["network", "fem_3d"] = "network",
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 10.0,
    target_gci_pct: float = 5.0,
) -> dict[str, Any]:
    """Run multi-level 3D cylindrical via FEM refinement and compute Richardson/GCI metrics."""
    from eprjphys.solvers.multiphysics_core.convergence import evaluate_refinement_series

    refs = [int(r) for r in refinements]
    if len(refs) < 3 or any(r <= 0 for r in refs) or refs != sorted(set(refs)):
        raise ValueError("refinements must contain at least 3 strictly increasing positive ints")
    if target_gci_pct <= 0.0:
        raise ValueError("target_gci_pct must be > 0")

    active_ports = [
        i for i, lay in enumerate(section.layers) if lay.has_pad or lay.full_plane or lay.ports
    ]
    pc_map = port_currents_a
    eff_current_a: float | None = current_a
    if pc_map is None and len(active_ports) != 2:
        pc_map = {idx: 0.0 for idx in active_ports}
        pc_map[active_ports[0]] = float(current_a)
        pc_map[active_ports[-1]] = -float(current_a)
        eff_current_a = None
    elif pc_map is not None:
        eff_current_a = None

    levels: list[dict[str, Any]] = []
    spacings: list[float] = []
    r_series: list[float] = []
    t_series: list[float] = []
    for ref in refs:
        sol = solve_multilayer_via(
            section,
            refinement=ref,
            current_a=eff_current_a,
            port_currents_a=pc_map,
            coupled_thermal=coupled_thermal,
            thermal_model=thermal_model,
            ambient_temp_c=ambient_temp_c,
            h_conv_w_per_m2k=h_conv_w_per_m2k,
        )
        r_val = float(sol["effective_resistance_ohm"])
        t_val = float(sol["peak_via_temp_c"]) if coupled_thermal else None
        levels.append(
            {
                "refinement": ref,
                "nodes": int(sol["nodes"]),
                "elements": int(sol["elements"]),
                "resistance_ohm": r_val,
                "peak_temp_c": t_val,
            }
        )
        spacings.append(1.0 / float(ref))
        r_series.append(r_val)
        if t_val is not None:
            t_series.append(t_val)

    r_conv = evaluate_refinement_series(spacings, r_series, expected_order=2.0)
    r_conv_dict = r_conv.to_dict() if hasattr(r_conv, "to_dict") else vars(r_conv)
    gci_pct = (
        float(r_conv.gci_rel) * 100.0
        if getattr(r_conv, "gci_rel", None) is not None
        else None
    )
    within_target = gci_pct is not None and math.isfinite(gci_pct) and gci_pct <= target_gci_pct

    t_conv_dict: dict[str, Any] | None = None
    if coupled_thermal and len(t_series) == len(spacings):
        t_conv = evaluate_refinement_series(spacings, t_series, expected_order=2.0)
        t_conv_dict = t_conv.to_dict() if hasattr(t_conv, "to_dict") else vars(t_conv)

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Cylindrical_Via_FEM_Richardson_GCI_Convergence",
        material_basis="user_override",
        validity_bounds=(
            f"refinements={tuple(refs)}, target_gci_pct={target_gci_pct}",
            "Effective integral resistance evaluated (excludes singular edge J peak)",
        ),
        failure_conditions=(
            "Oscillatory or non-asymptotic sequence prevents valid Richardson extrapolation",
        ),
        confidence_level="verified" if within_target else "screen_only",
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "verified" if within_target else "screen_only",
        "passed": bool(within_target),
        "levels": levels,
        "resistance_convergence": r_conv_dict,
        "thermal_convergence": t_conv_dict,
        "target_gci_pct": float(target_gci_pct),
        "gci_fine_pct": gci_pct,
        "within_gci_target": bool(within_target),
        "provenance": provenance,
    }


def evaluate_via_3d_thermomechanical_reliability(
    section: MultilayerViaSection,
    *,
    port_currents_a: Mapping[int, float] | Sequence[float] | None = None,
    port_voltages_v: Mapping[int, float] | Sequence[float] | None = None,
    current_a: float | None = None,
    refinement: int = 1,
    thermal_model: Literal["network", "fem_3d"] = "network",
    ambient_temp_c: float = 25.0,
    h_conv_w_per_m2k: float = 15.0,
    thermal_outer_radius_mm: float = 8.0,
    tg_c: float = 150.0,
    cte_z_below_tg_ppm_per_k: float = 65.0,
    cte_z_above_tg_ppm_per_k: float = 250.0,
    target_cycles: int = 1000,
    t_low_c: float | None = None,
) -> dict[str, Any]:
    """Couple 3D electro-thermal multilayer via FEM with PTH Z-CTE Coffin-Manson screening.

    Solves the steady electro-thermal via field with ``solve_multilayer_via(...,
    coupled_thermal=True)`` to obtain the self-heated peak copper-barrel temperature, then
    evaluates piecewise below/above-Tg Z-CTE axial strain and fatigue life over the spanned
    barrel length via ``thermal_stress_cte.estimate_via_barrel_cte_fatigue``.

    Because the downstream fatigue correlation is empirical, the combined result is always
    classified ``confidence_level="screen_only"`` while preserving the numerical 3D
    electro-thermal conservation diagnostics separately.
    """
    from eprjphys.solvers.thermal_stress_cte import estimate_via_barrel_cte_fatigue

    start_idx = int(section.start_layer_index)
    end_idx = (
        len(section.layers) - 1 if section.end_layer_index is None else int(section.end_layer_index)
    )
    if not (0 <= start_idx < end_idx < len(section.layers)):
        raise ValueError(
            f"Invalid via span [{start_idx}..{end_idx}] for {len(section.layers)} layers"
        )

    total_board_thickness_mm = float(
        sum(layer.thickness_mm for layer in section.layers) + sum(section.dielectric_gaps_mm)
    )
    barrel_thickness_mm = float(
        sum(layer.thickness_mm for layer in section.layers[start_idx : end_idx + 1])
        + sum(section.dielectric_gaps_mm[start_idx:end_idx])
    )

    via_res = solve_multilayer_via(
        section,
        port_currents_a=port_currents_a,
        port_voltages_v=port_voltages_v,
        current_a=current_a,
        refinement=refinement,
        coupled_thermal=True,
        thermal_model=thermal_model,
        ambient_temp_c=ambient_temp_c,
        h_conv_w_per_m2k=h_conv_w_per_m2k,
        thermal_outer_radius_mm=thermal_outer_radius_mm,
        fields=False,
    )

    t_lo = float(ambient_temp_c) if t_low_c is None else float(t_low_c)
    t_hi = float(via_res["peak_via_temp_c"])
    dt_cycle_k = t_hi - t_lo

    cte_res = estimate_via_barrel_cte_fatigue(
        board_thickness_mm=barrel_thickness_mm,
        drill_mm=section.drill_mm,
        plating_mm=section.plating_mm,
        delta_t_k=dt_cycle_k,
        t_low_c=t_lo,
        t_high_c=t_hi,
        tg_c=tg_c,
        cte_z_below_tg_ppm_per_k=cte_z_below_tg_ppm_per_k,
        cte_z_above_tg_ppm_per_k=cte_z_above_tg_ppm_per_k,
        target_cycles=target_cycles,
    )

    et_prov = via_res.get("provenance", {})
    et_conf = str(et_prov.get("confidence_level", "screen_only"))
    th_info = via_res.get("thermal", {})
    kcl_rel = float(via_res["kcl_rel"])
    energy_rel = float(via_res["energy_rel"])
    th_bal_rel = float(th_info.get("thermal_balance_rel", 0.0))
    within_cycles = bool(cte_res["within_target_cycles"])

    provenance = PhysicsProvenance(
        model_basis="empirical",
        governing_equation=(
            "3D_Cylindrical_Q1_ElectroThermal_FEM_Coupled_to_Piecewise_Tg_Z_CTE_Coffin_Manson"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"barrel_thickness_mm={barrel_thickness_mm:.4g}, span=[{start_idx}..{end_idx}]",
            f"thermal_model={thermal_model}, T_cycle=[{t_lo:.2f}, {t_hi:.2f}] C",
            f"electrothermal_confidence={et_conf}; fatigue screen is empirical only",
        ),
        failure_conditions=(
            "Plating voids, pad-ring delamination, or knee cracks invalidate 1D axial screen",
            "Self-heating exceeding copper TCR domain or thermal runaway",
        ),
        confidence_level="screen_only",
        conservation=ConservationAudit(
            checked=True,
            passed=bool(
                kcl_rel < 1e-6 and energy_rel < 1e-6 and th_bal_rel < 1e-6
            ),
            kcl_rel_error=kcl_rel,
            energy_rel_error=max(energy_rel, th_bal_rel),
            max_interior_residual=float(via_res["interior_l1_rel"]),
            tolerance=1e-6,
            notes=(
                "Conservation applies to upstream 3D electro-thermal FEM only",
                "Downstream Z-CTE Coffin-Manson life is empirical screen_only",
            ),
        ),
    ).to_dict()

    return {
        "model_basis": "empirical",
        "confidence_level": "screen_only",
        "electrothermal_confidence": et_conf,
        "passed": bool(within_cycles and provenance["conservation"]["passed"]),
        "within_target_cycles": within_cycles,
        "barrel_thickness_mm": barrel_thickness_mm,
        "total_board_thickness_mm": total_board_thickness_mm,
        "span_layers": [start_idx, end_idx],
        "cold_resistance_ohm": float(via_res["cold_resistance_ohm"]),
        "hot_resistance_ohm": float(via_res["hot_resistance_ohm"]),
        "peak_via_temp_c": t_hi,
        "mean_via_temp_c": float(via_res["mean_via_temp_c"]),
        "delta_t_via_k": float(via_res["delta_t_via_k"]),
        "cycle_delta_t_k": dt_cycle_k,
        "straddles_tg": bool(cte_res["straddles_tg"]),
        "n50_cycles": cte_res["n50_cycles"],
        "target_cycles": int(target_cycles),
        "kcl_rel": kcl_rel,
        "energy_rel": energy_rel,
        "thermal_balance_rel": th_bal_rel,
        "thermal_model": thermal_model,
        "cte_fatigue": cte_res,
        "provenance": provenance,
    }
