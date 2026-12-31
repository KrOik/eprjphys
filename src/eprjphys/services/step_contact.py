"""Planar package-to-pad thermal interface, not a die/package thermal model."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from shapely.affinity import rotate, scale, translate

from eprjphys.adapters.step_faces import (
    TOL_MM,
    Feet,
    StepContactFaces,
    StepFoot,
    read_step_contact_faces,
    read_step_feet,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.watermark import build_payload, seal_structured_dict
from eprjphys.solvers.multiphysics_core import (
    ABSOLUTE_ZERO_C,
    ConservationAudit,
    PhysicsProvenance,
    get_interface_material,
)
from eprjphys.solvers.thermal_25d import HeatSourceSpec, board_thermal_domain


@dataclass(frozen=True)
class Bond:
    material: str
    thickness_um: float
    k_w_mk: float
    void_fraction: float = 0.0

    def effective_specific_m2k_w(self) -> float:
        """Return effective specific thermal resistance in m^2*K/W accounting for voids."""
        _check(self.thickness_um, 0.1, 10000, "bond thickness µm")
        _check(self.k_w_mk, 0.001, 2000, "conductivity W/(m K)")
        _check_void_fraction(self.void_fraction)
        return (self.thickness_um * 1e-6) / (self.k_w_mk * (1.0 - self.void_fraction))

    @classmethod
    def from_material(
        cls,
        material_id: str,
        thickness_um: float,
        *,
        void_fraction: float = 0.0,
    ) -> Bond:
        """Construct a Bond using a standard material from ``multiphysics_core.materials``."""
        return bond_from_material(material_id, thickness_um, void_fraction=void_fraction)


def bond_from_material(
    material_id: str,
    thickness_um: float,
    *,
    void_fraction: float = 0.0,
) -> Bond:
    """Create a validated ``Bond`` from ``multiphysics_core.materials.INTERFACE_MATERIALS``."""
    mat = get_interface_material(material_id)
    if mat.category == "solder":
        kind = "solder"
    elif mat.category in ("tim_pad", "tim_grease"):
        kind = "tim"
    else:
        raise ValueError(
            f"Interface material {material_id!r} (category {mat.category!r}) "
            "is not a planar solder or TIM bond material"
        )
    _check(thickness_um, 0.1, 10000, "bond thickness µm")
    _check_void_fraction(void_fraction)
    return Bond(
        material=kind,
        thickness_um=float(thickness_um),
        k_w_mk=float(mat.k_w_per_mk),
        void_fraction=float(void_fraction),
    )


@dataclass(frozen=True)
class Placement:
    """Rotate about STEP origin, then translate. Board copper surface is z=0.

    When ``mirror_y`` is True (bottom-mounted component), a 180-degree flip about the
    local X-axis ``(x, y) -> (x, -y)`` is applied prior to ``yaw_deg`` CCW rotation and
    ``(x_mm, y_mm)`` translation, matching board IR bottom-layer footprint transforms.
    """

    yaw_deg: float
    x_mm: float
    y_mm: float
    z_mm: float
    mirror_y: bool = False


@dataclass(frozen=True)
class ContactSelection:
    """Reviewed STEP identity + OCP version + (one-based solid ID, intended pin) pairs.

    Re-inspect IDs after changing the export or importer. Never infer metal from shape.
    """

    step_sha256: str
    ocp: str
    solid_pins: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class PadContactPatch:
    """Effective contact region and parallel thermal conductance on one pad."""

    pin: str
    region: shapely.Geometry
    area_mm2: float
    conductance_w_k: float
    resistance_k_w: float
    specific_m2k_w: float


@dataclass(frozen=True)
class SolidPadCandidate:
    """Ranked candidate association between one STEP solid and one board pad."""

    solid_id: int
    pin: str
    overlap_area_mm2: float
    solid_area_mm2: float
    pad_area_mm2: float
    confidence: float


@dataclass(frozen=True)
class StepAlignmentSuggestion:
    """Auto-alignment pose and candidate solid-to-pad draft requiring user confirmation."""

    refdes: str
    layer: str
    is_bottom: bool
    placement: Placement
    candidates: tuple[SolidPadCandidate, ...]
    draft_selection: ContactSelection
    excluded_solid_ids: tuple[int, ...]
    unmatched_pins: tuple[str, ...]
    warnings: tuple[str, ...]
    requires_confirmation: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "refdes": self.refdes,
            "layer": self.layer,
            "is_bottom": self.is_bottom,
            "placement": asdict(self.placement),
            "candidates": [asdict(c) for c in self.candidates],
            "draft_selection": {
                "step_sha256": self.draft_selection.step_sha256,
                "ocp": self.draft_selection.ocp,
                "solid_pins": [
                    {"solid_id": sid, "pin": pin}
                    for sid, pin in self.draft_selection.solid_pins
                ],
            },
            "excluded_solid_ids": list(self.excluded_solid_ids),
            "unmatched_pins": list(self.unmatched_pins),
            "warnings": list(self.warnings),
            "requires_confirmation": self.requires_confirmation,
        }


def _transform_poly(poly: shapely.Geometry, placement: Placement) -> shapely.Geometry:
    transformed = (
        scale(poly, xfact=1.0, yfact=-1.0, origin=(0.0, 0.0)) if placement.mirror_y else poly
    )
    return translate(
        rotate(transformed, placement.yaw_deg, origin=(0.0, 0.0)),
        placement.x_mm,
        placement.y_mm,
    )


def _check_void_fraction(value: float) -> None:
    if (
        type(value) not in (int, float)
        or not math.isfinite(float(value))
        or not (0.0 <= float(value) < 0.5)
    ):
        raise ValueError("Invalid void_fraction: expected finite 0 <= void_fraction < 0.5")


def _validate_temp_c(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number")
    val = float(value)
    if not math.isfinite(val) or val <= ABSOLUTE_ZERO_C:
        raise ValueError(f"{name} must be finite and > {ABSOLUTE_ZERO_C} C")
    return val


@dataclass(frozen=True)
class StepContactInterface:
    """Interface geometry is not a solver source until the receiving grid is checked."""

    refdes: str
    layer: str
    region: shapely.Geometry
    resistance_k_w: float
    power_w: float
    pad_patches: tuple[PadContactPatch, ...] = ()
    total_specific_m2k_w: float | None = None

    def _validate_grid_and_region(
        self,
        layer_names,
        x_coords_mm,
        y_coords_mm,
        dx_mm,
        dy_mm,
        *,
        board_area_fraction=None,
    ) -> float:
        names = tuple(layer_names)
        if (
            not names
            or len(set(names)) != len(names)
            or (self.layer != names[0] and (len(names) < 2 or self.layer != names[-1]))
        ):
            raise ValueError(
                "Expected unique solver layers starting with the selected top copper "
                "(or outer bottom copper)"
            )
        axes = []
        for coords, step in ((x_coords_mm, dx_mm), (y_coords_mm, dy_mm)):
            if isinstance(step, (bool, np.bool_)) or not np.isscalar(step):
                raise ValueError("Expected a positive grid step")
            try:
                v = np.asarray(coords, dtype=float)
                step = float(step)
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid grid coordinates/step") from exc
            if (
                v.ndim != 1
                or not v.size
                or not np.all(np.isfinite(v))
                or not math.isfinite(step)
                or step <= 0
                or (
                    v.size > 1
                    and (
                        np.any(np.diff(v) <= 0)
                        or not np.allclose(np.diff(v), step, rtol=1e-9, atol=step * 1e-12)
                    )
                )
            ):
                raise ValueError("Expected a finite uniform grid at the specified pitch")
            axes.append((v, step))
        (x, dx), (y, dy) = axes
        support = shapely.box(x[0] - dx / 2, y[0] - dy / 2, x[-1] + dx / 2, y[-1] + dy / 2)
        area = self.region.area
        # Area equality alone is insufficient: a tiny, disconnected foot can be
        # completely missing. Covers the physical support; allowance is only for roundoff.
        tol = 8 * np.finfo(float).eps * max(1.0, *(abs(v) for v in support.bounds))
        if not support.buffer(tol).covers(self.region):
            raise ValueError("Solver grid does not cover the complete STEP contact")
        if board_area_fraction is not None:
            fractions = np.asarray(board_area_fraction, dtype=float)
            if (
                fractions.shape != (len(y), len(x))
                or not np.isfinite(fractions).all()
                or np.any((fractions < 0) | (fractions > 1))
            ):
                raise ValueError("Invalid solver board-area fraction map")
            # Already clipped to board polygons: do not multiply by this fraction
            # a second time. But never attach heat to absent/insufficient substrate.
            x0, y0, x1, y1 = self.region.bounds
            iy = np.flatnonzero((y + dy / 2 > y0) & (y - dy / 2 < y1))
            ix = np.flatnonzero((x + dx / 2 > x0) & (x - dx / 2 < x1))
            for j in iy:
                cols = ix[fractions[j, ix] < 1.0]
                if not cols.size:
                    continue
                cells = shapely.box(
                    x[cols] - dx / 2, y[j] - dy / 2, x[cols] + dx / 2, y[j] + dy / 2
                )
                areas = shapely.area(shapely.intersection(self.region, cells))
                available = fractions[j, cols] * dx * dy
                if np.any(
                    (areas > 0) & ((available == 0) | (areas > available * (1 + 1e-9) + tol**2))
                ):
                    raise ValueError("Contact maps to missing or insufficient board area")
        return float(area)

    def _aggregated_pad_patches(self) -> tuple[PadContactPatch, ...]:
        if self.pad_patches:
            by_pin: dict[str, list[PadContactPatch]] = {}
            for patch in self.pad_patches:
                by_pin.setdefault(patch.pin, []).append(patch)
            merged: list[PadContactPatch] = []
            for pin, items in by_pin.items():
                if len(items) == 1:
                    merged.append(items[0])
                else:
                    region = shapely.union_all([it.region for it in items])
                    g_sum = math.fsum(it.conductance_w_k for it in items)
                    area_sum = math.fsum(it.area_mm2 for it in items)
                    spec = (area_sum * 1e-6) / g_sum if g_sum > 0 else items[0].specific_m2k_w
                    merged.append(
                        PadContactPatch(
                            pin=pin,
                            region=region,
                            area_mm2=area_sum,
                            conductance_w_k=g_sum,
                            resistance_k_w=1.0 / g_sum,
                            specific_m2k_w=spec,
                        )
                    )
            return tuple(merged)

        g_total = 1.0 / self.resistance_k_w
        area = float(self.region.area)
        spec = (
            float(self.total_specific_m2k_w)
            if self.total_specific_m2k_w is not None
            else self.resistance_k_w * area * 1e-6
        )
        return (
            PadContactPatch(
                pin="all",
                region=self.region,
                area_mm2=area,
                conductance_w_k=g_total,
                resistance_k_w=float(self.resistance_k_w),
                specific_m2k_w=spec,
            ),
        )

    def effective_interface_conductances(
        self,
        pad_temps_c: Mapping[str, float] | None = None,
        *,
        package_temp_c: float | None = None,
        power_w: float | None = None,
    ) -> dict[str, Any]:
        """Compute parallel pad conductances and non-isothermal heat splitting.

        Given per-pad board temperatures ``T_pad,i``:
        - If ``package_temp_c`` is None, solves the star-node energy balance
          ``sum_i G_i * (T_pkg - T_pad,i) = Q_total`` for ``T_pkg`` and returns
          signed per-pad heat flows ``Q_i = G_i * (T_pkg - T_pad,i)``.
        - If ``package_temp_c`` is supplied, evaluates ``Q_i = G_i * (T_pkg - T_pad,i)``
          directly and reports ``Q_total = sum_i Q_i``.
        """
        patches = self._aggregated_pad_patches()
        g_total = math.fsum(p.conductance_w_k for p in patches)
        r_total = 1.0 / g_total

        if power_w is not None:
            if isinstance(power_w, bool) or not isinstance(power_w, (int, float)):
                raise ValueError("power_w must be a real number")
            q_target = float(power_w)
            if not math.isfinite(q_target) or q_target <= 0.0:
                raise ValueError("power_w must be positive finite")
        else:
            q_target = float(self.power_w)

        per_pad: dict[str, dict[str, Any]] = {}
        has_backflow = False

        if pad_temps_c is None:
            if package_temp_c is not None:
                _validate_temp_c(package_temp_c, "package_temp_c")
            t_pkg: float | None = None if package_temp_c is None else float(package_temp_c)
            q_sum = 0.0
            for p in patches:
                q_i = q_target * (p.conductance_w_k / g_total)
                q_sum += q_i
                per_pad[p.pin] = {
                    "area_mm2": float(p.area_mm2),
                    "conductance_w_k": float(p.conductance_w_k),
                    "resistance_k_w": float(p.resistance_k_w),
                    "pad_temp_c": None,
                    "heat_w": float(q_i),
                    "share_fraction": float(p.conductance_w_k / g_total),
                }
            q_total = q_sum
            abs_err = abs(q_sum - q_target)
            rel_err = abs_err / max(abs(q_target), 1e-12)
            model_basis = "analytical"
        else:
            missing = [p.pin for p in patches if p.pin not in pad_temps_c]
            if missing:
                raise ValueError(f"Missing pad temperatures for pins: {missing}")
            temps = {
                p.pin: _validate_temp_c(pad_temps_c[p.pin], f"pad_temps_c[{p.pin!r}]")
                for p in patches
            }
            if package_temp_c is not None:
                t_pkg = _validate_temp_c(package_temp_c, "package_temp_c")
                q_list = [p.conductance_w_k * (t_pkg - temps[p.pin]) for p in patches]
                q_total = math.fsum(q_list)
                expected_total = g_total * t_pkg - math.fsum(
                    p.conductance_w_k * temps[p.pin] for p in patches
                )
                abs_err = abs(q_total - expected_total)
                denom = max(math.fsum(abs(q) for q in q_list), abs(expected_total), 1e-12)
            else:
                weighted_t = math.fsum(p.conductance_w_k * temps[p.pin] for p in patches)
                t_pkg = (q_target + weighted_t) / g_total
                q_list = [p.conductance_w_k * (t_pkg - temps[p.pin]) for p in patches]
                q_total = math.fsum(q_list)
                abs_err = abs(q_total - q_target)
                denom = max(abs(q_target), 1e-12)
            rel_err = abs_err / denom
            model_basis = "analytical"
            for p, q_i in zip(patches, q_list, strict=True):
                if q_i < 0.0:
                    has_backflow = True
                per_pad[p.pin] = {
                    "area_mm2": float(p.area_mm2),
                    "conductance_w_k": float(p.conductance_w_k),
                    "resistance_k_w": float(p.resistance_k_w),
                    "pad_temp_c": float(temps[p.pin]),
                    "heat_w": float(q_i),
                    "share_fraction": float(q_i / q_total) if abs(q_total) > 1e-15 else 0.0,
                }

        notes = [
            "Parallel 1D thermal conductance network over B-Rep pad intersections.",
        ]
        if has_backflow:
            notes.append(
                "Negative pad heat_w indicates heat flowing from an externally heated pad "
                "into the package interface node; use heat_source_for_grid() for monolithic "
                "coupled 2.5D solves with signed backflow."
            )

        conservation = ConservationAudit(
            checked=True,
            passed=abs_err < 1e-9,
            energy_rel_error=rel_err,
            tolerance=1e-9,
            notes=tuple(notes),
        )
        provenance = PhysicsProvenance(
            model_basis=model_basis,
            governing_equation="NonIsothermal_Parallel_Pad_Thermal_Network",
            material_basis="user_override",
            validity_bounds=(
                "Planar B-Rep contact areas with uniform effective specific resistance per layer",
                "Isothermal package interface hot-side node T_pkg",
                "Energy conservation sum_i Q_i = Q_total verified within < 1e-9 W",
            ),
            failure_conditions=(
                "Missing pad temperatures for selected pins",
                "Non-uniform voiding or solder meniscus filleting not modeled",
            ),
            confidence_level="verified",
            conservation=conservation,
        )
        return {
            "refdes": self.refdes,
            "layer": self.layer,
            "total_conductance_w_k": float(g_total),
            "total_resistance_k_w": float(r_total),
            "package_temp_c": t_pkg,
            "total_power_w": float(q_total),
            "energy_conservation_error_w": float(abs_err),
            "per_pad": per_pad,
            "provenance": provenance.to_dict(),
        }

    def heat_source_for_grid(
        self, layer_names, x_coords_mm, y_coords_mm, dx_mm, dy_mm, *, board_area_fraction=None
    ) -> HeatSourceSpec:
        """Bind to this exact uniform grid and (if supplied to the solver) its board mask."""
        area = self._validate_grid_and_region(
            layer_names,
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
            board_area_fraction=board_area_fraction,
        )
        return HeatSourceSpec(
            name=f"{self.refdes}:STEP contact hot side",
            layer=self.layer,
            region=self.region,
            power_w=self.power_w,
            theta_jb_c_per_w=self.resistance_k_w,
            body_area_mm2=area,
            contact_wkb_hex=self.region.wkb_hex,
            contact_clipped_to_board=True,
        )

    def to_per_pad_heat_sources(
        self,
        layer_names,
        x_coords_mm,
        y_coords_mm,
        dx_mm,
        dy_mm,
        *,
        pad_temps_c: Mapping[str, float] | None = None,
        package_temp_c: float | None = None,
        power_w: float | None = None,
        board_area_fraction=None,
    ) -> tuple[HeatSourceSpec, ...]:
        """Bind per-pad heat sources to the checked grid with non-isothermal heat splitting."""
        self._validate_grid_and_region(
            layer_names,
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
            board_area_fraction=board_area_fraction,
        )
        patches = self._aggregated_pad_patches()
        conductance_report = self.effective_interface_conductances(
            pad_temps_c=pad_temps_c,
            package_temp_c=package_temp_c,
            power_w=power_w,
        )
        per_pad = conductance_report["per_pad"]
        sources = []
        for p in patches:
            q_i = float(per_pad[p.pin]["heat_w"])
            sources.append(
                HeatSourceSpec(
                    name=f"{self.refdes}:{p.pin}:STEP contact",
                    layer=self.layer,
                    region=p.region,
                    power_w=q_i,
                    theta_jb_c_per_w=p.resistance_k_w,
                    body_area_mm2=p.area_mm2,
                    contact_wkb_hex=p.region.wkb_hex,
                    contact_clipped_to_board=True,
                )
            )
        return tuple(sources)


def _solid_pin_map(selection, feet, pins):
    if (
        not isinstance(selection, ContactSelection)
        or selection.step_sha256 != feet.sha256
        or selection.ocp != feet.backend
    ):
        raise ValueError(
            "Explicit reviewed solid-to-pin map for this STEP digest/OCP version required"
        )
    entries = selection.solid_pins
    if not isinstance(entries, tuple) or not 1 <= len(entries) <= 2048:
        raise ValueError("Expected explicit solid-to-pin assignments")
    by_solid = {}
    for entry in entries:
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise ValueError("Invalid solid-to-pin assignment")
        n, p = entry
        if type(n) is not int or not 1 <= n <= feet.solid_count or p not in pins:
            raise ValueError("Unknown solid ID or pad pin in contact selection")
        destinations = by_solid.setdefault(n, set())
        if p in destinations:
            raise ValueError("Duplicate solid-to-pin assignment")
        destinations.add(p)
    if {p for destinations in by_solid.values() for p in destinations} != set(pins):
        raise ValueError("Every selected pin needs an explicit solid assignment")
    return by_solid


def _check(value, lo, hi, key):
    if type(value) not in (int, float) or not math.isfinite(float(value)) or not lo <= value <= hi:
        raise ValueError(f"Invalid {key}: expected {lo}..{hi}")


def _lands(board, refdes, pins, *, layer_name: str | None = None):
    if (
        not isinstance(refdes, str)
        or not refdes.strip()
        or not isinstance(pins, tuple)
        or not 1 <= len(pins) <= 256
        or not all(isinstance(p, str) and p.strip() for p in pins)
        or len(set(pins)) != len(pins)
    ):
        raise ValueError("Choose unique pad pins on one component")
    cu = sorted(board.copper_layers(), key=lambda s: s.index)
    if not cu or len({s.index for s in cu}) != len(cu) or len({s.name for s in cu}) != len(cu):
        raise ValueError("Need unambiguous top copper")
    if layer_name is None:
        layer = cu[0].name
    else:
        outer = {cu[0].name}
        if len(cu) >= 2:
            outer.add(cu[-1].name)
        if layer_name not in outer:
            raise ValueError("Layer must be an outer copper layer")
        layer = layer_name
    if (
        not board.outline
        or len(board.outline.exterior_mm) < 3
        or not shapely.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm).is_valid
    ):
        raise ValueError("Missing or invalid board outline")
    if shapely.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm).area <= 1e-6:
        raise ValueError("Unresolved board outline")
    domain = board_thermal_domain(board)
    lands = []
    for pin in pins:
        matches = [p for p in board.pads if (p.refdes, p.pin) == (refdes, pin)]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous pad")
        p = matches[0]
        if (
            p.layer != layer
            or p.is_placeholder
            or not p.is_netlist_pin
            or not p.is_conductive
            or p.drill_mm
            or p.drill_outline_mm
            or not p.copper_polygons
        ):
            raise ValueError("Require explicit undrilled top pad polygons")
        polys = []
        for cp in p.copper_polygons:
            poly = shapely.Polygon(cp.exterior_mm, cp.holes_mm)
            if (
                cp.layer != layer
                or cp.net != p.net
                or not poly.is_valid
                or poly.is_empty
                or not math.isfinite(poly.area)
                or poly.area <= 0
            ):
                raise ValueError("Bad pad polygon")
            polys.append(poly)
        land = shapely.union_all(polys)
        if not domain.covers(land) or any(land.intersection(a).area > 1e-12 for a in lands):
            raise ValueError("Ambiguous pad overlap or land outside board")
        lands.append(land)
    area = shapely.union_all(lands)
    for obj in [*board.vias, *board.pads]:
        if obj.drill_mm:
            _check(obj.x_mm, -1e5, 1e5, "hole x")
            _check(obj.y_mm, -1e5, 1e5, "hole y")
        _check(obj.drill_mm, 0, 100, "drill mm")
        if obj.drill_mm and area.distance(shapely.Point(obj.x_mm, obj.y_mm)) <= obj.drill_mm / 2:
            raise ValueError("Drilled contact not supported")
        outline = getattr(obj, "drill_outline_mm", ())
        if outline and area.intersects(shapely.Polygon(outline)):
            raise ValueError("Slot in contact not supported")
    return layer, lands


def _regions(geom):
    if isinstance(geom, shapely.Polygon):
        if geom.area > 1e-12:
            yield geom
    elif hasattr(geom, "geoms"):
        for sub in geom.geoms:
            yield from _regions(sub)


def suggest_step_alignment_and_selection(
    board: BoardGeometry,
    refdes: str,
    faces: Feet | StepContactFaces | Sequence[StepFoot],
    *,
    pins: tuple[str, ...] | None = None,
    bond_thickness_mm: float = 0.0,
    z_tolerance_mm: float = TOL_MM,
    min_overlap_ratio: float = 0.05,
    step_sha256: str = "",
    ocp: str = "",
) -> StepAlignmentSuggestion:
    """Compute candidate Placement and ranked solid-to-pad matches for explicit confirmation.

    Reads the component's ``(x_mm, y_mm, angle_deg)`` and outer layer (setting
    ``mirror_y=True`` on bottom-layer parts), projects coplanar lowest STEP faces
    onto pad copper, and ranks ``(solid_id, pin, overlap_area_mm2, confidence)``
    candidates while guarding against silent misassignment of plastic mold bodies.
    """
    if not isinstance(refdes, str) or not refdes.strip():
        raise ValueError("Component refdes must be non-empty")
    _check(bond_thickness_mm, 0.0, 10.0, "bond_thickness_mm")
    _check(z_tolerance_mm, 1e-9, 1.0, "z_tolerance_mm")
    _check(min_overlap_ratio, 0.0, 1.0, "min_overlap_ratio")

    comps = [c for c in board.components if c.refdes == refdes]
    if len(comps) != 1:
        raise ValueError(f"Component {refdes!r} missing or ambiguous on board")
    comp = comps[0]

    cu = sorted(board.copper_layers(), key=lambda s: s.index)
    if not cu or len({s.index for s in cu}) != len(cu) or len({s.name for s in cu}) != len(cu):
        raise ValueError("Need unambiguous outer copper layers")
    if comp.layer == cu[0].name:
        layer = cu[0].name
        is_bottom = False
    elif len(cu) >= 2 and comp.layer == cu[-1].name:
        layer = cu[-1].name
        is_bottom = True
    else:
        raise ValueError(f"Component {refdes!r} is on non-outer layer {comp.layer!r}")

    eligible_pads = [
        p
        for p in board.pads
        if p.refdes == refdes
        and p.layer == layer
        and not p.is_placeholder
        and p.is_netlist_pin
        and p.is_conductive
    ]
    if not eligible_pads:
        raise ValueError(f"No conductive pads found for {refdes!r} on {layer!r}")

    pad_by_pin: dict[str, Any] = {}
    for p in eligible_pads:
        if p.pin in pad_by_pin:
            raise ValueError(f"Ambiguous duplicate pad {refdes!r}:{p.pin!r}")
        pad_by_pin[p.pin] = p

    if pins is not None:
        if not isinstance(pins, tuple) or not pins or len(set(pins)) != len(pins):
            raise ValueError("pins must be a non-empty tuple of unique pin names")
        missing_pins = [pin for pin in pins if pin not in pad_by_pin]
        if missing_pins:
            raise ValueError(f"Selected pins missing on {refdes!r} ({layer!r}): {missing_pins}")
        target_pins = pins
    else:
        target_pins = tuple(pad_by_pin.keys())

    pad_lands: dict[str, shapely.Geometry] = {}
    for pin in target_pins:
        p = pad_by_pin[pin]
        if p.copper_polygons:
            polys = [shapely.Polygon(cp.exterior_mm, cp.holes_mm) for cp in p.copper_polygons]
            land = shapely.union_all(polys)
        elif p.width_mm > 0 and p.height_mm > 0:
            land = shapely.box(
                p.x_mm - p.width_mm / 2.0,
                p.y_mm - p.height_mm / 2.0,
                p.x_mm + p.width_mm / 2.0,
                p.y_mm + p.height_mm / 2.0,
            )
        else:
            raise ValueError(f"Pad {refdes!r}:{pin!r} lacks usable polygon geometry")
        if not land.is_valid or land.is_empty or land.area <= 0.0:
            raise ValueError(f"Invalid pad geometry on {refdes!r}:{pin!r}")
        pad_lands[pin] = land

    if isinstance(faces, StepContactFaces):
        sha = step_sha256 or faces.sha256
        backend = ocp or faces.backend
        lowest = float(faces.lowest_mm)
        foot_items = list(faces.feet)
    elif isinstance(faces, Feet):
        sha = step_sha256 or faces.sha256
        backend = ocp or faces.backend
        lowest = float(faces.lowest_mm)
        foot_items = [
            StepFoot(solid_id=sid, z_mm=z, polygon=poly)
            for sid, (z, poly) in zip(faces.face_solid_ids, faces.faces, strict=True)
        ]
    else:
        foot_items = list(faces)
        if not foot_items or not all(isinstance(f, StepFoot) for f in foot_items):
            raise ValueError(
                "faces must be Feet, StepContactFaces, or a non-empty Sequence[StepFoot]"
            )
        lowest = min(float(f.z_mm) for f in foot_items)
        sha = step_sha256 or "synthetic"
        backend = ocp or "synthetic"

    placement = Placement(
        yaw_deg=float(comp.angle_deg),
        x_mm=float(comp.x_mm),
        y_mm=float(comp.y_mm),
        z_mm=float(bond_thickness_mm) - lowest,
        mirror_y=is_bottom,
    )

    per_solid: dict[int, list[shapely.Geometry]] = {}
    all_solid_ids = sorted({f.solid_id for f in foot_items})
    for f in foot_items:
        if abs(float(f.z_mm) - lowest) <= z_tolerance_mm:
            per_solid.setdefault(f.solid_id, []).append(_transform_poly(f.polygon, placement))

    solid_geoms: dict[int, shapely.Geometry] = {
        sid: shapely.union_all(polys) for sid, polys in per_solid.items()
    }

    raw_overlaps: dict[tuple[int, str], float] = {}
    solid_total_pad_overlap: dict[int, float] = {sid: 0.0 for sid in solid_geoms}
    solid_touched_pins: dict[int, list[str]] = {sid: [] for sid in solid_geoms}

    for sid, s_geom in solid_geoms.items():
        for pin, land in pad_lands.items():
            ov = float(s_geom.intersection(land).area)
            if ov > 1e-12:
                raw_overlaps[(sid, pin)] = ov
                solid_total_pad_overlap[sid] += ov
                solid_touched_pins[sid].append(pin)

    candidates: list[SolidPadCandidate] = []
    warnings: list[str] = []
    suspected_body_solids: set[int] = set()

    for sid, s_geom in solid_geoms.items():
        s_area = float(s_geom.area)
        touched = solid_touched_pins[sid]
        if len(touched) > 1:
            suspected_body_solids.add(sid)
            warnings.append(
                f"Solid {sid} overlaps multiple distinct pads ({', '.join(touched)}); "
                "withheld from draft selection as a likely shared mold body unless confirmed."
            )
        elif len(touched) == 1:
            pin = touched[0]
            ov = raw_overlaps[(sid, pin)]
            if s_area > 0.0 and (ov / s_area) < min_overlap_ratio:
                suspected_body_solids.add(sid)
                warnings.append(
                    f"Solid {sid} has low pad-to-solid overlap ratio ({ov / s_area:.3f} < "
                    f"{min_overlap_ratio:.3f}) on pad {pin!r}; withheld from draft selection."
                )

    for (sid, pin), ov in raw_overlaps.items():
        s_area = float(solid_geoms[sid].area)
        p_area = float(pad_lands[pin].area)
        total_ov = solid_total_pad_overlap[sid]
        solid_cov = ov / max(s_area, 1e-12)
        pad_cov = ov / max(p_area, 1e-12)
        exclusivity = ov / max(total_ov, 1e-12)
        confidence = min(1.0, max(0.0, (0.6 * solid_cov + 0.4 * min(1.0, pad_cov)) * exclusivity))
        candidates.append(
            SolidPadCandidate(
                solid_id=sid,
                pin=pin,
                overlap_area_mm2=ov,
                solid_area_mm2=s_area,
                pad_area_mm2=p_area,
                confidence=confidence,
            )
        )

    candidates.sort(key=lambda c: (-c.confidence, -c.overlap_area_mm2, c.solid_id, c.pin))

    draft_pairs: list[tuple[int, str]] = []
    assigned_solids: set[int] = set()
    matched_pins: set[str] = set()
    for c in candidates:
        if c.solid_id in suspected_body_solids or c.solid_id in assigned_solids:
            continue
        solid_cov = c.overlap_area_mm2 / max(c.solid_area_mm2, 1e-12)
        if solid_cov >= min_overlap_ratio and c.confidence >= 0.35:
            draft_pairs.append((c.solid_id, c.pin))
            assigned_solids.add(c.solid_id)
            matched_pins.add(c.pin)

    draft_pairs.sort(key=lambda pair: (pair[0], pair[1]))
    excluded = tuple(sid for sid in all_solid_ids if sid not in assigned_solids)
    unmatched = tuple(pin for pin in target_pins if pin not in matched_pins)
    if unmatched:
        warnings.append(f"Unmatched pads requiring review: {', '.join(unmatched)}.")

    return StepAlignmentSuggestion(
        refdes=refdes,
        layer=layer,
        is_bottom=is_bottom,
        placement=placement,
        candidates=tuple(candidates),
        draft_selection=ContactSelection(
            step_sha256=sha,
            ocp=backend,
            solid_pins=tuple(draft_pairs),
        ),
        excluded_solid_ids=excluded,
        unmatched_pins=unmatched,
        warnings=tuple(warnings),
        requires_confirmation=True,
    )


def step_contact(
    board: BoardGeometry,
    step_path: Path,
    *,
    refdes: str,
    pins: tuple[str, ...],
    placement: Placement,
    bonds: tuple[Bond, ...],
    specific_m2k_w: float,
    power_w: float,
    selection: ContactSelection | None = None,
    allow_partial_pins: bool = False,
    layer: str | None = None,
    allow_curved_edges: bool = False,
    deflection_mm: float = 0.002,
):
    """Return a sealed audit and a grid-bindable, isothermal hot-side contact boundary.

    Only the external contact is represented. The existing 2R node is used as
    the contact hot side, never as an estimate of semiconductor junction T.
    """
    if type(allow_partial_pins) is not bool:
        raise ValueError("allow_partial_pins must be an explicit boolean")
    if type(allow_curved_edges) is not bool:
        raise ValueError("allow_curved_edges must be an explicit boolean")
    if not isinstance(placement, Placement):
        raise ValueError("Explicit STEP placement required")
    if type(placement.mirror_y) is not bool:
        raise ValueError("placement.mirror_y must be an explicit boolean")
    _check(placement.yaw_deg, -360, 360, "yaw deg")
    for v in (placement.x_mm, placement.y_mm, placement.z_mm):
        _check(v, -1e5, 1e5, "placement mm")
    _check(specific_m2k_w, 0, 1, "sum of specific interface resistances m² K/W")
    _check(power_w, 1e-9, 1000, "power W")
    if not isinstance(bonds, tuple) or not 1 <= len(bonds) <= 8:
        raise ValueError("Expected 1..8 explicit bond layers")
    for b in bonds:
        if not isinstance(b, Bond) or b.material not in ("solder", "tim"):
            raise ValueError("Specify solder or tim layers")
        _check(b.thickness_um, 0.1, 10000, "bond thickness µm")
        _check(b.k_w_mk, 0.001, 2000, "conductivity W/(m K)")
        _check_void_fraction(b.void_fraction)
    thickness = math.fsum(b.thickness_um for b in bonds) * 0.001
    specific = specific_m2k_w + math.fsum(b.effective_specific_m2k_w() for b in bonds)
    resolved_layer, lands = _lands(board, refdes, pins, layer_name=layer)
    feet = (
        read_step_contact_faces(
            step_path,
            allow_curved_edges=True,
            deflection_mm=deflection_mm,
        )
        if allow_curved_edges
        else read_step_feet(step_path)
    )
    by_solid = _solid_pin_map(selection, feet, pins)
    if feet.lowest_mm + placement.z_mm < thickness - TOL_MM:
        raise ValueError("Solid intrudes into the specified bond stack")
    active, lifted, active_ids = [], [], []
    for solid_id, (z, poly) in zip(feet.face_solid_ids, feet.faces, strict=True):
        if solid_id not in by_solid:
            continue
        gap = z + placement.z_mm - thickness
        if abs(gap) > TOL_MM:
            lifted.append(gap)
            continue
        active_ids.append(solid_id)
        active.append(_transform_poly(poly, placement))
    if not active:
        raise ValueError("No selected downward face meets bond thickness")
    footprint = shapely.union_all(active)
    per_solid = {}
    for solid_id, poly in zip(active_ids, active, strict=True):
        per_solid.setdefault(solid_id, []).append(poly)
    by_solid_geometry = {s: shapely.union_all(pp) for s, pp in per_solid.items()}
    patches = []
    missed = []
    for pin, land in zip(pins, lands, strict=True):
        intended = []
        for s, face in by_solid_geometry.items():
            if pin in by_solid[s]:
                intended.append(face)
            elif face.intersection(land).area > 1e-12:
                raise ValueError(
                    "Selected foot overlaps a different selected pad than its assignment"
                )
        pieces = list(_regions(land.intersection(shapely.union_all(intended))))
        if not pieces:
            missed.append(pin)
        patches.extend((pin, p) for p in pieces)
    if missed and not allow_partial_pins:
        raise ValueError(f"Missing physical contact on assigned pads: {missed}")
    if not patches:
        raise ValueError("No positive contact area on selected pads")
    geom = shapely.union_all([p for _, p in patches])
    total = geom.area
    if total < 1e-8 or not math.isclose(total, math.fsum(p.area for _, p in patches), rel_tol=1e-9):
        raise ValueError("Unresolved contact area")
    resistance = specific / (total * 1e-6)
    distribution = []
    pad_patches = []
    for pin, p in patches:
        g = p.area * 1e-6 / specific
        distribution.append(
            dict(
                pin=pin,
                area_mm2=p.area,
                conductance_w_k=g,
                resistance_k_w=1 / g,
                isothermal_share_w=power_w * resistance * g,
                contact_wkb_hex=p.wkb_hex,
            )
        )
        pad_patches.append(
            PadContactPatch(
                pin=pin,
                region=p,
                area_mm2=float(p.area),
                conductance_w_k=float(g),
                resistance_k_w=float(1.0 / g),
                specific_m2k_w=float(specific),
            )
        )
    interface = StepContactInterface(
        refdes,
        resolved_layer,
        geom,
        resistance,
        power_w,
        pad_patches=tuple(pad_patches),
        total_specific_m2k_w=specific,
    )
    iso_sum = math.fsum(item["isothermal_share_w"] for item in distribution)
    iso_rel_err = abs(iso_sum - power_w) / max(abs(power_w), 1e-12)
    conservation = ConservationAudit(
        checked=True,
        passed=iso_rel_err < 1e-9,
        energy_rel_error=iso_rel_err,
        tolerance=1e-9,
        notes=(
            "Isothermal equal-pad-temperature conductance shares checked; use "
            "effective_interface_conductances() or heat_source_for_grid() for "
            "non-isothermal signed heat flow across pads.",
        ),
    )
    provenance = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="Parallel_1D_Robin_Thermal_Contact_Interface",
        material_basis="user_override",
        validity_bounds=(
            "Planar horizontal downward STEP faces at z + placement.z_mm == bond_mm +/- TOL_MM",
            "Uniform bond thickness and void fraction 0 <= void_fraction < 0.5 per layer",
            "Undrilled outer copper pad polygons within valid board outline",
            "Interface hot-side node only; does not model semiconductor die junction",
        ),
        failure_conditions=(
            "Missing optional OCP dependency raises RuntimeError without bounding-box fallback",
            "Unreviewed or ambiguous solid-to-pad selection rejected",
            "Non-uniform voiding, solder fillet meniscus, or non-planar contact surfaces excluded",
        ),
        confidence_level="verified",
        conservation=conservation,
    )
    report = dict(
        step_sha256=feet.sha256,
        ocp=feet.backend,
        placement=asdict(placement),
        tolerance_mm=TOL_MM,
        layer=resolved_layer,
        refdes=refdes,
        solid_pin_map=[dict(solid_id=n, pin=p) for n, p in selection.solid_pins],
        solids_in_step=feet.solid_count,
        excluded_solid_ids=sorted(set(range(1, feet.solid_count + 1)) - set(by_solid)),
        allow_partial_pins=allow_partial_pins,
        selected_pins=list(pins),
        coverage_fraction=total / math.fsum(p.area for p in lands),
        all_pins_touched=not missed,
        missed_pins=missed,
        coplanar_faces=len(active),
        lifted_gaps_mm=lifted,
        footprint_mm2=footprint.area,
        overlap_removed_mm2=max(0.0, math.fsum(p.area for p in active) - footprint.area),
        pad_area_mm2=math.fsum(p.area for p in lands),
        effective_area_mm2=total,
        bonds=[asdict(b) for b in bonds],
        specific_interfaces_m2k_w=specific_m2k_w,
        total_specific_m2k_w=specific,
        resistance_k_w=resistance,
        power_w=power_w,
        isothermal_drop_k=power_w * resistance,
        patches=distribution,
        provenance=provenance.to_dict(),
        scope=(
            "Explicitly assigned foot solids and outer copper pads; nominal wetted, "
            "exposed uniform bond (with optional void_fraction scaling). "
            "Equal pad temperatures for isothermal shares only. Interface node, not die junction."
        ),
    )
    return seal_structured_dict(report, build_payload(surface="cli")), interface


def solve_step_contact_3d_thermal(
    board: BoardGeometry,
    interface: StepContactInterface,
    *,
    power_w: float | None = None,
    side_mm: float = 6.0,
    ambient_c: float = 25.0,
    top_h_w_m2k: float = 10.0,
    bottom_h_w_m2k: float = 10.0,
    lateral_bc: str = "robin_25d",
    levels: tuple[int, ...] = (1, 2),
    nx_base: int = 12,
    include_vias: bool = True,
    include_radiation: bool = True,
    emissivity: float = 0.85,
    assume_nominal_materials: bool = False,
    max_iter: int = 12,
    tol_k: float = 1.0e-3,
    damping: float = 0.7,
) -> dict[str, Any]:
    """Self-consistently couple STEP voided contact network with 3D steady ROI thermal FVM.

    Iterates between:
      1. 3D board conduction using exact STEP B-Rep contact polygons as per-pad heat sources.
      2. Parallel 1D thermal bond star-node ``sum_i (T_pkg - T_pad,i) / R_bond,i = P_total``.
    """
    from eprjphys.solvers.thermal_volume import board_roi_thermal_3d

    if not isinstance(interface, StepContactInterface):
        raise ValueError("Expected StepContactInterface")
    if max_iter < 1 or max_iter > 50:
        raise ValueError("max_iter must be in 1..50")
    _check(tol_k, 1.0e-6, 1.0, "tol_k")
    _check(damping, 0.1, 1.0, "damping")

    q_total = float(interface.power_w if power_w is None else power_w)
    _check(q_total, 1.0e-9, 1000.0, "power_w")

    patches = interface._aggregated_pad_patches()
    pad_geoms = {p.pin: p.region for p in patches}
    g_total = math.fsum(p.conductance_w_k for p in patches)
    q_map = {p.pin: q_total * (p.conductance_w_k / g_total) for p in patches}

    trace: list[dict[str, float | int]] = []
    last_roi: dict[str, Any] | None = None
    last_cond: dict[str, Any] | None = None
    prev_temps: dict[str, float] | None = None
    converged = False

    # When M <= 16, compute the exact M x M thermal resistance matrix R_ij = dT_pad,i / dQ_j
    # so the coupled star-node system (R + diag(R_bond)) Q - 1*(T_pkg - T_amb) = 0, sum Q = P
    # solves unconditionally even when R_bond << R_board (solder bond limit!).
    m_pads = len(patches)
    pin_order = [p.pin for p in patches]
    r_bond_vec = np.array([p.resistance_k_w for p in patches], dtype=float)
    use_response_matrix = m_pads <= 16 and not include_radiation

    if use_response_matrix:
        import numpy as _np

        r_mat = _np.zeros((m_pads, m_pads), dtype=float)
        # Share the exact same 2.5D global solve? Solve each unit basis with roi.
        for j, pin_j in enumerate(pin_order):
            unit_q = {pin: (1.0 if pin == pin_j else 0.0) for pin in pin_order}
            roi_j = board_roi_thermal_3d(
                board,
                refdes=interface.refdes,
                pins=tuple(pin_order),
                side_mm=side_mm,
                pad_powers_w=unit_q,
                pad_source_geometries=pad_geoms,
                ambient_c=ambient_c,
                top_h_w_m2k=top_h_w_m2k,
                bottom_h_w_m2k=bottom_h_w_m2k,
                lateral_bc=lateral_bc,  # type: ignore[arg-type]
                levels=levels,
                nx_base=nx_base,
                include_vias=include_vias,
                include_radiation=False,
                emissivity=emissivity,
                assume_nominal_materials=assume_nominal_materials,
            )
            # Only positive-power pads appear in roi_j["pad_temperatures_c"]? Check fields!
            t_col_map = roi_j["pad_temperatures_c"]
            if len(t_col_map) == m_pads:
                for i, pin_i in enumerate(pin_order):
                    r_mat[i, j] = float(t_col_map[pin_i]["mean_c"]) - ambient_c
            else:
                # Re-solve with tiny epsilon on non-excited pads to read every pad mean temp.
                eps = 1.0e-6
                eps_q = {pin: (1.0 if pin == pin_j else eps) for pin in pin_order}
                roi_j = board_roi_thermal_3d(
                    board,
                    refdes=interface.refdes,
                    pins=tuple(pin_order),
                    side_mm=side_mm,
                    pad_powers_w=eps_q,
                    pad_source_geometries=pad_geoms,
                    ambient_c=ambient_c,
                    top_h_w_m2k=top_h_w_m2k,
                    bottom_h_w_m2k=bottom_h_w_m2k,
                    lateral_bc=lateral_bc,  # type: ignore[arg-type]
                    levels=levels,
                    nx_base=nx_base,
                    include_vias=include_vias,
                    include_radiation=False,
                    emissivity=emissivity,
                    assume_nominal_materials=assume_nominal_materials,
                )
                for i, pin_i in enumerate(pin_order):
                    r_mat[i, j] = float(roi_j["pad_temperatures_c"][pin_i]["mean_c"]) - ambient_c

        # Solve linear star-node Schur system: (R + diag(R_bond)) Q - 1*dT_pkg = 0, sum Q = P.
        aug = _np.zeros((m_pads + 1, m_pads + 1), dtype=float)
        aug[:m_pads, :m_pads] = r_mat + _np.diag(r_bond_vec)
        aug[:m_pads, m_pads] = -1.0
        aug[m_pads, :m_pads] = 1.0
        rhs = _np.zeros(m_pads + 1, dtype=float)
        rhs[m_pads] = q_total
        sol = _np.linalg.solve(aug, rhs)
        q_vec = sol[:m_pads]
        # Handle rare negative-backflow edge case by pinning strictly non-negative if requested.
        if _np.any(q_vec < 0.0):
            q_vec = _np.maximum(q_vec, 0.0)
            q_vec *= q_total / float(_np.sum(q_vec))
        q_map = {pin: float(q_vec[i]) for i, pin in enumerate(pin_order)}
        last_roi = board_roi_thermal_3d(
            board,
            refdes=interface.refdes,
            pins=tuple(pin_order),
            side_mm=side_mm,
            pad_powers_w=q_map,
            pad_source_geometries=pad_geoms,
            ambient_c=ambient_c,
            top_h_w_m2k=top_h_w_m2k,
            bottom_h_w_m2k=bottom_h_w_m2k,
            lateral_bc=lateral_bc,  # type: ignore[arg-type]
            levels=levels,
            nx_base=nx_base,
            include_vias=include_vias,
            include_radiation=False,
            emissivity=emissivity,
            assume_nominal_materials=assume_nominal_materials,
        )
        pad_temps = {
            pin: float(last_roi["pad_temperatures_c"][pin]["mean_c"]) for pin in pin_order
        }
        last_cond = interface.effective_interface_conductances(
            pad_temps_c=pad_temps, power_w=q_total
        )
        converged = True
        trace.append(
            {
                "iter": 1,
                "package_temp_c": float(last_cond["package_temp_c"]),
                "max_pad_dt_k": 0.0,
                "max_dq_rel": 0.0,
            }
        )
    else:
        for it in range(1, max_iter + 1):
            roi = board_roi_thermal_3d(
                board,
                refdes=interface.refdes,
                pins=tuple(pin_order),
                side_mm=side_mm,
                pad_powers_w=q_map,
                pad_source_geometries=pad_geoms,
                ambient_c=ambient_c,
                top_h_w_m2k=top_h_w_m2k,
                bottom_h_w_m2k=bottom_h_w_m2k,
                lateral_bc=lateral_bc,  # type: ignore[arg-type]
                levels=levels,
                nx_base=nx_base,
                include_vias=include_vias,
                include_radiation=include_radiation,
                emissivity=emissivity,
                assume_nominal_materials=assume_nominal_materials,
            )
            pad_temps = {
                pin: float(roi["pad_temperatures_c"][pin]["mean_c"]) for pin in q_map
            }
            cond = interface.effective_interface_conductances(
                pad_temps_c=pad_temps, power_w=q_total
            )
            q_next_raw = {
                pin: max(0.0, float(row["heat_w"])) for pin, row in cond["per_pad"].items()
            }
            q_sum_raw = math.fsum(q_next_raw.values())
            if q_sum_raw > 0.0:
                q_next = {pin: val * (q_total / q_sum_raw) for pin, val in q_next_raw.items()}
            else:
                q_next = dict(q_map)

            dt_max = (
                max(abs(pad_temps[pin] - prev_temps[pin]) for pin in q_map)
                if prev_temps is not None
                else math.inf
            )
            dq_rel = max(abs(q_next[pin] - q_map[pin]) for pin in q_map) / q_total
            trace.append(
                {
                    "iter": it,
                    "package_temp_c": float(cond["package_temp_c"]),
                    "max_pad_dt_k": float(dt_max) if math.isfinite(dt_max) else -1.0,
                    "max_dq_rel": float(dq_rel),
                }
            )
            last_roi = roi
            last_cond = cond
            prev_temps = pad_temps
            if it > 1 and dt_max <= tol_k and dq_rel <= 1.0e-3:
                converged = True
                q_map = q_next
                break
            eff_damp = min(damping, 0.25 if dq_rel > 0.2 else damping)
            q_map = {
                pin: (1.0 - eff_damp) * q_map[pin] + eff_damp * q_next[pin]
                for pin in q_map
            }

    assert last_roi is not None and last_cond is not None
    # Recompute exact star-node audit using final converged pad temperatures & powers.
    final_pad_temps = {
        pin: float(last_roi["pad_temperatures_c"][pin]["mean_c"]) for pin in q_map
    }
    t_pkg = float(last_cond["package_temp_c"])
    q_star = {
        p.pin: p.conductance_w_k * (t_pkg - final_pad_temps[p.pin]) for p in patches
    }
    sum_err = abs(math.fsum(q_star.values()) - q_total)
    max_node_err_k = max(
        abs(t_pkg - (final_pad_temps[p.pin] + q_star[p.pin] * p.resistance_k_w))
        for p in patches
    )
    per_pad_out: dict[str, dict[str, float]] = {}
    for p in patches:
        qi = float(q_star[p.pin])
        per_pad_out[p.pin] = {
            "area_mm2": float(p.area_mm2),
            "conductance_w_k": float(p.conductance_w_k),
            "resistance_k_w": float(p.resistance_k_w),
            "pad_temp_c": float(final_pad_temps[p.pin]),
            "heat_w": qi,
            "bond_drop_k": float(qi * p.resistance_k_w),
            "share_fraction": qi / q_total,
        }

    audit = ConservationAudit(
        checked=True,
        passed=bool(converged and sum_err < 1.0e-9 and max_node_err_k <= tol_k),
        energy_rel_error=float(sum_err / q_total),
        max_interior_residual=float(max_node_err_k),
        tolerance=1.0e-6,
        notes=(
            f"iterations={len(trace)}",
            f"converged={converged}",
            f"lateral_bc={lateral_bc}",
        ),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="STEP_Voided_Bond_StarNode_Coupled_3D_FVM",
        material_basis=last_roi["provenance"]["material_basis"],
        validity_bounds=(
            f"Isothermal package interface node T_pkg, {len(patches)} STEP contact pads",
            f"Coupled with multilayer via-aware 3D ROI ({lateral_bc})",
        ),
        failure_conditions=(
            "Internal semiconductor junction temperature excluded without 2R die model",
            "Strongly asymmetric external board heat backflow clipped to non-negative heat_w",
        ),
        confidence_level="verified" if audit.passed else "screen_only",
        conservation=audit,
    ).to_dict()

    return {
        "refdes": interface.refdes,
        "layer": interface.layer,
        "power_w": q_total,
        "ambient_c": float(ambient_c),
        "package_temp_c": t_pkg,
        "theta_pkg_to_ambient_k_w": float((t_pkg - ambient_c) / q_total),
        "total_bond_resistance_k_w": float(interface.resistance_k_w),
        "converged": converged,
        "iterations": len(trace),
        "iteration_trace": trace,
        "energy_conservation_error_w": float(sum_err),
        "max_star_node_err_k": float(max_node_err_k),
        "per_pad": per_pad_out,
        "roi_3d": {
            "bounds_mm": last_roi["bounds_mm"],
            "lateral_bc": last_roi["lateral_bc"],
            "vias_in_roi": last_roi["vias_in_roi"],
            "via_heat_w": last_roi["via_heat_w"],
            "source_surface_c": last_roi["source_surface_c"],
            "peak_temp_c": last_roi["peak_temp_c"],
            "source_to_ambient_k_w": last_roi["source_to_ambient_k_w"],
            "convergence": last_roi["convergence"],
        },
        "provenance": provenance,
    }


def solve_step_contact_3d_transient(
    board: BoardGeometry,
    interface: StepContactInterface,
    *,
    power_w: float | None = None,
    package_capacitance_j_per_k: float = 0.0,
    side_mm: float = 6.0,
    ambient_c: float = 25.0,
    top_h_w_m2k: float = 10.0,
    bottom_h_w_m2k: float = 10.0,
    lateral_bc: str = "robin_25d",
    lateral_coupling: str = "transient_25d",
    refinement: int = 1,
    nx_base: int = 12,
    include_vias: bool = True,
    include_radiation: bool = False,
    emissivity: float = 0.85,
    assume_nominal_materials: bool = False,
    duration_s: float = 5.0,
    dt_s: float = 0.25,
    waveform: str = "step",
    heat_s: float | None = None,
    period_s: float | None = None,
    duty_cycle: float | None = None,
    max_iter: int = 10,
    tol_k: float = 1.0e-3,
) -> dict[str, Any]:
    """Couple STEP voided bond network + package heat capacity with 3D transient thermal FVM.

    For ``M <= 8`` pads, builds the exact discrete step-response matrix ``S[k, i, j]`` via
    ``board_roi_thermal_3d_transient`` (Backward Euler for exact discrete time invariance) and
    marches the Backward-Euler package ODE coupled through the Volterra pulse kernel:

    ``(H0 + diag(R_bond)) q[n] - 1 * dT_pkg[n] = -hist[n]``
    ``1^T q[n] + (C_pkg / dt) * dT_pkg[n] = P[n] + (C_pkg / dt) * dT_pkg[n - 1]``
    """
    from eprjphys.solvers.thermal_volume import (
        _transient_power_scale,
        board_roi_thermal_3d_transient,
    )

    if not isinstance(interface, StepContactInterface):
        raise ValueError("Expected StepContactInterface")
    _check(float(package_capacitance_j_per_k), 0.0, 1.0e4, "package_capacitance_j_per_k")
    _check(float(duration_s), 1.0e-6, 1.0e6, "duration_s")
    _check(float(dt_s), 1.0e-7, float(duration_s), "dt_s")
    if max_iter < 1 or max_iter > 30:
        raise ValueError("max_iter must be in 1..30")
    _check(float(tol_k), 1.0e-6, 1.0, "tol_k")

    q_total = float(interface.power_w if power_w is None else power_w)
    _check(q_total, 1.0e-9, 1000.0, "power_w")

    patches = interface._aggregated_pad_patches()
    m_pads = len(patches)
    pin_order = [p.pin for p in patches]
    pad_geoms = {p.pin: p.region for p in patches}
    r_bond_vec = np.array([p.resistance_k_w for p in patches], dtype=float)
    g_bond_vec = np.array([p.conductance_w_k for p in patches], dtype=float)
    c_pkg = float(package_capacitance_j_per_k)

    n_steps = max(1, int(round(float(duration_s) / float(dt_s))))
    dt = float(duration_s) / n_steps
    times_s = np.linspace(0.0, float(duration_s), n_steps + 1)

    p_series = np.array(
        [
            q_total
            * _transient_power_scale(
                float(times_s[n] - 0.5 * dt),
                waveform=waveform,
                heat_s=heat_s,
                period_s=period_s,
                duty_cycle=duty_cycle,
            )
            for n in range(1, n_steps + 1)
        ],
        dtype=float,
    )

    lateral_coupling_actual = lateral_coupling
    board_energy_rel = 0.0
    if m_pads <= 8:
        coupling_method = "volterra_step_response"
        s_tensor = np.zeros((n_steps + 1, m_pads, m_pads), dtype=float)
        for j, pin_j in enumerate(pin_order):
            unit_q = {pin: (1.0 if pin == pin_j else 0.0) for pin in pin_order}
            roi_j = board_roi_thermal_3d_transient(
                board,
                refdes=interface.refdes,
                pins=tuple(pin_order),
                side_mm=side_mm,
                pad_powers_w=unit_q,
                pad_source_geometries=pad_geoms,
                ambient_c=ambient_c,
                top_h_w_m2k=top_h_w_m2k,
                bottom_h_w_m2k=bottom_h_w_m2k,
                lateral_bc=lateral_bc,  # type: ignore[arg-type]
                lateral_coupling=lateral_coupling,  # type: ignore[arg-type]
                refinement=refinement,
                nx_base=nx_base,
                include_vias=include_vias,
                include_radiation=include_radiation,
                emissivity=emissivity,
                assume_nominal_materials=assume_nominal_materials,
                duration_s=float(duration_s),
                dt_s=dt,
                waveform="step",
                time_scheme="backward_euler",
            )
            lateral_coupling_actual = str(
                roi_j.get("lateral_coupling_actual", lateral_coupling)
            )
            board_energy_rel = max(board_energy_rel, float(roi_j["energy_rel"]))
            for i, pin_i in enumerate(pin_order):
                series = np.asarray(roi_j["pad_temps_c_series"][pin_i], dtype=float) - ambient_c
                if series.size != n_steps + 1:
                    t_src = np.asarray(roi_j["times_s"], dtype=float)
                    series = np.interp(times_s, t_src, series)
                s_tensor[:, i, j] = series

        # Discrete pulse kernel dS[k] = S[k] - S[k - 1], k = 1..n_steps
        ds_kernel = s_tensor[1:] - s_tensor[:-1]  # shape (n_steps, M, M)
        h0 = ds_kernel[0]

        sys_mat = np.zeros((m_pads + 1, m_pads + 1), dtype=float)
        sys_mat[:m_pads, :m_pads] = h0 + np.diag(r_bond_vec)
        sys_mat[:m_pads, m_pads] = -1.0
        sys_mat[m_pads, :m_pads] = 1.0
        sys_mat[m_pads, m_pads] = c_pkg / dt

        q_hist = np.zeros((n_steps, m_pads), dtype=float)
        dt_pkg_series = np.zeros(n_steps + 1, dtype=float)
        pad_dt_series = np.zeros((n_steps + 1, m_pads), dtype=float)

        for n in range(n_steps):
            hist = np.zeros(m_pads, dtype=float)
            for m in range(n):
                hist += ds_kernel[n - m] @ q_hist[m]
            rhs = np.zeros(m_pads + 1, dtype=float)
            rhs[:m_pads] = -hist
            rhs[m_pads] = float(p_series[n]) + (c_pkg / dt) * dt_pkg_series[n]
            sol = np.linalg.solve(sys_mat, rhs)
            q_n = sol[:m_pads]
            dt_pkg_n = float(sol[m_pads])
            q_hist[n] = q_n
            dt_pkg_series[n + 1] = dt_pkg_n
            pad_dt_series[n + 1] = h0 @ q_n + hist
        converged = True
    else:
        coupling_method = "picard_waveform_relaxation"
        q_share = g_bond_vec / float(np.sum(g_bond_vec))
        q_hist = np.outer(p_series, q_share)
        dt_pkg_series = np.zeros(n_steps + 1, dtype=float)
        pad_dt_series = np.zeros((n_steps + 1, m_pads), dtype=float)
        converged = False
        for it in range(1, max_iter + 1):
            q_mean = {pin: float(np.mean(q_hist[:, i])) for i, pin in enumerate(pin_order)}
            if sum(q_mean.values()) <= 0.0:
                q_mean = {pin: q_total * float(q_share[i]) for i, pin in enumerate(pin_order)}
            roi = board_roi_thermal_3d_transient(
                board,
                refdes=interface.refdes,
                pins=tuple(pin_order),
                side_mm=side_mm,
                pad_powers_w=q_mean,
                pad_source_geometries=pad_geoms,
                ambient_c=ambient_c,
                top_h_w_m2k=top_h_w_m2k,
                bottom_h_w_m2k=bottom_h_w_m2k,
                lateral_bc=lateral_bc,  # type: ignore[arg-type]
                lateral_coupling=lateral_coupling,  # type: ignore[arg-type]
                refinement=refinement,
                nx_base=nx_base,
                include_vias=include_vias,
                include_radiation=include_radiation,
                emissivity=emissivity,
                assume_nominal_materials=assume_nominal_materials,
                duration_s=float(duration_s),
                dt_s=dt,
                waveform=waveform,  # type: ignore[arg-type]
                heat_s=heat_s,
                period_s=period_s,
                duty_cycle=duty_cycle,
                time_scheme="backward_euler",
            )
            lateral_coupling_actual = str(
                roi.get("lateral_coupling_actual", lateral_coupling)
            )
            board_energy_rel = float(roi["energy_rel"])
            new_pad_dt = np.zeros_like(pad_dt_series)
            for i, pin_i in enumerate(pin_order):
                series = np.asarray(roi["pad_temps_c_series"][pin_i], dtype=float) - ambient_c
                t_src = np.asarray(roi["times_s"], dtype=float)
                new_pad_dt[:, i] = (
                    series if series.size == n_steps + 1 else np.interp(times_s, t_src, series)
                )
            g_sum = float(np.sum(g_bond_vec))
            new_dt_pkg = np.zeros(n_steps + 1, dtype=float)
            q_next = np.zeros_like(q_hist)
            for n in range(n_steps):
                denom = (c_pkg / dt) + g_sum
                num = (
                    float(p_series[n])
                    + (c_pkg / dt) * new_dt_pkg[n]
                    + float(np.dot(g_bond_vec, new_pad_dt[n + 1]))
                )
                new_dt_pkg[n + 1] = num / denom
                q_next[n] = g_bond_vec * (new_dt_pkg[n + 1] - new_pad_dt[n + 1])
            err_k = float(np.max(np.abs(new_dt_pkg - dt_pkg_series)))
            dt_pkg_series = new_dt_pkg
            pad_dt_series = new_pad_dt
            q_hist = 0.5 * q_hist + 0.5 * q_next
            if it > 1 and err_k <= float(tol_k):
                converged = True
                break

    pkg_temps_c = ambient_c + dt_pkg_series
    e_in_pkg = float(np.sum(p_series) * dt)
    e_stored_pkg = float(c_pkg * dt_pkg_series[-1])
    e_to_board = float(np.sum(q_hist) * dt)
    pkg_energy_err_j = abs(e_in_pkg - e_stored_pkg - e_to_board)
    pkg_energy_rel = pkg_energy_err_j / max(abs(e_in_pkg), 1.0e-12)
    max_star_err_k = float(
        np.max(
            np.abs(
                dt_pkg_series[1:, None]
                - (pad_dt_series[1:] + q_hist * r_bond_vec[None, :])
            )
        )
    )

    audit = ConservationAudit(
        checked=True,
        passed=bool(
            converged
            and pkg_energy_rel < 1.0e-6
            and board_energy_rel < 1.0e-2
            and max_star_err_k <= max(float(tol_k), 1.0e-6)
        ),
        energy_rel_error=float(pkg_energy_rel),
        max_interior_residual=max_star_err_k,
        tolerance=1.0e-6,
        notes=(
            f"method={coupling_method}",
            f"lateral_bc={lateral_bc}",
            f"lateral_coupling={lateral_coupling_actual}",
            f"board_energy_rel={board_energy_rel:.3e}",
        ),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="STEP_Voided_Bond_Cpkg_ODE_Coupled_3D_Transient_FVM",
        material_basis="step_interface_plus_board_stackup",
        validity_bounds=(
            f"Uniform dt={dt:.4g} s, n_steps={n_steps}, M={m_pads} STEP pads",
            f"coupling_method={coupling_method}, lateral_coupling={lateral_coupling_actual}",
            f"C_pkg={c_pkg:.4g} J/K, waveform={waveform}",
        ),
        failure_conditions=(
            "Linearized board response required for exact Volterra superposition",
            "Internal die-to-case 2R transient not included unless embedded in bond/C_pkg",
        ),
        confidence_level="verified" if audit.passed else "screen_only",
        conservation=audit,
    ).to_dict()

    return {
        "refdes": interface.refdes,
        "layer": interface.layer,
        "power_w": q_total,
        "ambient_c": float(ambient_c),
        "package_capacitance_j_per_k": c_pkg,
        "duration_s": float(duration_s),
        "dt_s": dt,
        "waveform": waveform,
        "times_s": times_s.tolist(),
        "package_temp_c_series": pkg_temps_c.tolist(),
        "final_package_temp_c": float(pkg_temps_c[-1]),
        "peak_package_temp_c": float(np.max(pkg_temps_c)),
        "pad_temps_c_series": {
            pin: (ambient_c + pad_dt_series[:, i]).tolist() for i, pin in enumerate(pin_order)
        },
        "final_pad_temps_c": {
            pin: float(ambient_c + pad_dt_series[-1, i]) for i, pin in enumerate(pin_order)
        },
        "pad_heat_w_series": {
            pin: q_hist[:, i].tolist() for i, pin in enumerate(pin_order)
        },
        "final_pad_heat_w": {
            pin: float(q_hist[-1, i]) for i, pin in enumerate(pin_order)
        },
        "package_energy_in_j": e_in_pkg,
        "package_energy_stored_j": e_stored_pkg,
        "package_energy_to_board_j": e_to_board,
        "package_energy_rel": float(pkg_energy_rel),
        "board_energy_rel": float(board_energy_rel),
        "max_star_node_err_k": max_star_err_k,
        "converged": converged,
        "coupling_method": coupling_method,
        "lateral_bc": lateral_bc,
        "lateral_coupling": lateral_coupling,
        "lateral_coupling_actual": lateral_coupling_actual,
        "provenance": provenance,
    }


def extract_step_contact_compact_rc(
    board: BoardGeometry,
    interface: StepContactInterface,
    *,
    power_step_w: float | None = None,
    package_capacitance_j_per_k: float = 0.05,
    side_mm: float = 8.0,
    ambient_c: float = 25.0,
    top_h_w_m2k: float = 10.0,
    bottom_h_w_m2k: float = 10.0,
    lateral_bc: str = "robin_25d",
    lateral_coupling: str = "transient_25d",
    refinement: int = 1,
    nx_base: int = 10,
    include_vias: bool = True,
    include_radiation: bool = False,
    emissivity: float = 0.85,
    assume_nominal_materials: bool = False,
    duration_s: float = 2.0,
    dt_s: float = 0.25,
    n_stages: int = 4,
    subckt_name: str = "STEP_PKG_THERMAL",
) -> dict[str, Any]:
    """Run 3D transient STEP-contact step response and synthesize Foster/Cauer compact RC.

    Couples ``solve_step_contact_3d_transient(..., waveform="step")`` directly to
    ``thermal_compact_rc.extract_thermal_compact_model_from_step`` to yield a SPICE-ready
    equivalent thermal network (``spice_foster`` and exact Lanczos ``spice_cauer``) while
    preserving the underlying 3D Volterra/FVM conservation metrics.
    """
    from eprjphys.solvers.thermal_compact_rc import extract_thermal_compact_model_from_step

    q_step = float(interface.power_w if power_step_w is None else power_step_w)
    _check(q_step, 1.0e-9, 1000.0, "power_step_w")

    tr = solve_step_contact_3d_transient(
        board,
        interface,
        power_w=q_step,
        package_capacitance_j_per_k=package_capacitance_j_per_k,
        side_mm=side_mm,
        ambient_c=ambient_c,
        top_h_w_m2k=top_h_w_m2k,
        bottom_h_w_m2k=bottom_h_w_m2k,
        lateral_bc=lateral_bc,
        lateral_coupling=lateral_coupling,
        refinement=refinement,
        nx_base=nx_base,
        include_vias=include_vias,
        include_radiation=include_radiation,
        emissivity=emissivity,
        assume_nominal_materials=assume_nominal_materials,
        duration_s=duration_s,
        dt_s=dt_s,
        waveform="step",
    )

    times_s = np.asarray(tr["times_s"], dtype=float)
    z_th_k_w = (np.asarray(tr["package_temp_c_series"], dtype=float) - float(ambient_c)) / q_step
    compact = extract_thermal_compact_model_from_step(
        times_s,
        z_th_k_w,
        n_stages=n_stages,
        subckt_name=subckt_name,
    )

    tr_cons = tr.get("provenance", {}).get("conservation", {})
    tr_ok = bool(tr_cons.get("passed", False))
    compact_ok = bool(compact.get("passed", False))
    overall_ok = tr_ok and compact_ok
    conf = "verified" if overall_ok else "screen_only"

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "STEP_Contact_3D_Transient_FVM_to_NNLS_Foster_and_Exact_Lanczos_Cauer_RC"
        ),
        material_basis="step_interface_plus_board_stackup",
        validity_bounds=(
            f"duration_s={duration_s:.4g}, dt_s={tr['dt_s']:.4g}, n_stages={n_stages}",
            f"foster_rel_rmse={compact['rel_rmse']:.3e}, "
            f"cauer_freq_rel_err={compact['foster_cauer_check']['max_freq_rel_err']:.3e}",
            f"package_energy_rel={tr['package_energy_rel']:.3e}, "
            f"board_energy_rel={tr['board_energy_rel']:.3e}",
        ),
        failure_conditions=(
            "Radiation or temperature-dependent nonlinearities break linear Z_th superposition",
            "Short duration_s relative to slow board time constant biases steady R_th_dc",
        ),
        confidence_level=conf,
        conservation=ConservationAudit(
            checked=True,
            passed=tr_ok,
            energy_rel_error=float(tr["package_energy_rel"]),
            max_interior_residual=float(tr["max_star_node_err_k"]),
            tolerance=1.0e-6,
            notes=(
                f"coupling_method={tr['coupling_method']}",
                f"board_energy_rel={tr['board_energy_rel']:.3e}",
                f"compact_passed={compact_ok}",
            ),
        ),
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": conf,
        "passed": overall_ok,
        "refdes": tr["refdes"],
        "layer": tr["layer"],
        "power_step_w": q_step,
        "ambient_c": float(ambient_c),
        "package_capacitance_j_per_k": float(package_capacitance_j_per_k),
        "duration_s": float(duration_s),
        "dt_s": float(tr["dt_s"]),
        "times_s": tr["times_s"],
        "z_th_k_w": z_th_k_w.tolist(),
        "package_temp_c_series": tr["package_temp_c_series"],
        "package_energy_rel": float(tr["package_energy_rel"]),
        "board_energy_rel": float(tr["board_energy_rel"]),
        "max_star_node_err_k": float(tr["max_star_node_err_k"]),
        "coupling_method": tr["coupling_method"],
        "r_th_dc_k_w": compact["r_th_dc_k_w"],
        "rel_rmse": compact["rel_rmse"],
        "foster_stages": compact["foster_stages"],
        "cauer_stages": compact["cauer_stages"],
        "foster_cauer_check": compact["foster_cauer_check"],
        "spice_foster": compact["spice_foster"],
        "spice_cauer": compact["spice_cauer"],
        "compact_passed": compact_ok,
        "transient_conservation_passed": tr_ok,
        "provenance": provenance,
    }


def run_step_transient_contact_from_file(
    step_path: str | Path,
    *,
    power_w: float = 8.0,
    tim_thickness_mm: float = 0.20,
    void_area_fraction: float = 0.12,
    pressure_kpa: float = 100.0,
    duration_s: float = 5.0,
    fallback_contact_x_mm: float = 12.0,
    fallback_contact_y_mm: float = 12.0,
) -> dict[str, Any]:
    """Extract real STEP contact patches (via adapters) and run 3D thermal/Cauer pipeline."""
    from eprjphys.solvers.step_transient_contact_3d import (
        StepTransientContactSpec,
        solve_step_transient_contact_3d,
    )

    contact_source = "parametric_fallback"
    contact_x_mm = float(fallback_contact_x_mm)
    contact_y_mm = float(fallback_contact_y_mm)
    step_face_count = 0
    contact_area_mm2 = contact_x_mm * contact_y_mm

    p = Path(step_path)
    if p.exists():
        try:
            feet = read_step_feet(p)
            if feet.faces:
                step_face_count = len(feet.faces)
                total_area = sum(float(poly.area) for _, poly in feet.faces)
                if total_area > 0.0:
                    contact_area_mm2 = total_area
                    side = math.sqrt(total_area)
                    contact_x_mm = side
                    contact_y_mm = side
                    contact_source = "step_brep_extracted"
        except Exception:
            contact_source = "parametric_fallback_ocp_unavailable"

    return solve_step_transient_contact_3d(
        StepTransientContactSpec(
            contact_x_mm=contact_x_mm,
            contact_y_mm=contact_y_mm,
            contact_source=contact_source,
            step_face_count=step_face_count,
            contact_area_mm2=contact_area_mm2,
            power_w=power_w,
            tim_thickness_mm=tim_thickness_mm,
            void_area_fraction=void_area_fraction,
            pressure_kpa=pressure_kpa,
            duration_s=duration_s,
        )
    )


def run_step_multibody_thermal_from_file(
    step_path: str | Path,
    *,
    power_w: float = 3.5,
    t_amb_c: float = 25.0,
    tim_thickness_um: float = 75.0,
    tim_k_w_mk: float = 3.0,
    fallback_area_mm2: float = 0.58,
) -> dict[str, Any]:
    """Extract B-Rep contact area from a STEP file and solve 6-node thermal assembly."""
    from eprjphys.solvers.step_multibody_thermal_assembly import (
        StepMultibodyThermalSpec,
        solve_step_multibody_thermal_assembly,
    )

    area_mm2 = float(fallback_area_mm2)
    face_count = 0
    contact_source = "parametric_fallback"
    p = Path(step_path)
    if p.exists():
        try:
            feet = read_step_feet(p)
            if feet.faces:
                face_count = len(feet.faces)
                total = sum(float(poly.area) for _, poly in feet.faces)
                if total > 0.0:
                    area_mm2 = total
                    contact_source = "step_brep_extracted"
        except Exception:
            contact_source = "parametric_fallback_ocp_unavailable"

    res = solve_step_multibody_thermal_assembly(
        StepMultibodyThermalSpec(
            power_w=power_w,
            t_amb_c=t_amb_c,
            contact_area_mm2=area_mm2,
            tim_thickness_um=tim_thickness_um,
            tim_k_w_mk=tim_k_w_mk,
        )
    )
    res["contact_source"] = contact_source
    res["step_face_count"] = face_count
    res["contact_area_mm2"] = area_mm2
    return res


def run_step_void_map_thermal_from_file(
    step_path: str | Path,
    *,
    power_w: float = 4.0,
    void_fraction: float = 0.2,
    t_sink_c: float = 40.0,
) -> dict[str, Any]:
    """Extract STEP contact footprint bounds and run 3D TIM/solder void map FVM."""
    from eprjphys.solvers.step_contact_void_map_3d import (
        StepVoidMap3DSpec,
        solve_step_void_map_3d,
    )

    die_x, die_y = 5.0, 5.0
    face_count = 0
    contact_source = "parametric_fallback"
    p = Path(step_path)
    if p.exists():
        try:
            feet = read_step_feet(p)
            if feet.faces:
                face_count = len(feet.faces)
                union = shapely.union_all([poly for _, poly in feet.faces])
                minx, miny, maxx, maxy = union.bounds
                if maxx > minx and maxy > miny:
                    die_x = float(maxx - minx)
                    die_y = float(maxy - miny)
                    contact_source = "step_brep_extracted"
        except Exception:
            contact_source = "parametric_fallback_ocp_unavailable"

    res = solve_step_void_map_3d(
        StepVoidMap3DSpec(
            die_x_mm=die_x,
            die_y_mm=die_y,
            power_w=power_w,
            void_fraction=void_fraction,
            t_sink_c=t_sink_c,
        )
    )
    res["contact_source"] = contact_source
    res["step_face_count"] = face_count
    res["die_bounds_mm"] = [die_x, die_y]
    return res
