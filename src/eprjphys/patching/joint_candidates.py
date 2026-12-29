"""Geometry and BOM eligibility for simultaneous, fixed-lattice edits."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
from shapely import LineString, Point, Polygon

from eprjphys.core.evidence import mounting_review
from eprjphys.core.ir import TraceSegment
from eprjphys.patching.copper_routes import strap_patch, widen_patch
from eprjphys.patching.corridor import Scene
from eprjphys.patching.generator import (
    PatchConstraints,
    _BoardSpatialIndex,
    _check_via_free_space,
)
from eprjphys.patching.line_edits import fill_polygons, line_edits, same_line
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled
from eprjphys.patching.return_repair import iter_joint_return_sites
from eprjphys.patching.stitch_planner import _Placement, _snap, iter_joint_stitch_sites
from eprjphys.solvers.joint_impedance import TDK_FITS, series_model
from eprjphys.solvers.mesh_25d import ViaSpec
from eprjphys.solvers.stitch_coverage import CopperScene, pad_shape


@dataclass(frozen=True, slots=True)
class Candidate:
    slot: str
    patch: AdditivePatch
    trace: TraceSegment | None = None
    via: ViaSpec | None = None
    evidence_meta: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def width(self):
        return self.patch.params["target_width_mm"]

    def conflicts(self, other, clearance):
        if self.slot == other.slot == "M":
            return self.patch.params["refdes"] == other.patch.params["refdes"]
        if self.slot == "M" or other.slot == "M":
            return False
        if self.via and other.via:
            a, b = self.via, other.via
            return (
                math.hypot(a.x_mm - b.x_mm, a.y_mm - b.y_mm) < (a.pad_mm + b.pad_mm) / 2 + clearance
            )
        if self.trace and self.trace == other.trace:
            return True
        if self.slot == other.slot == "W" and self.patch.layer != other.patch.layer:
            return False
        if self.patch.net == other.patch.net:
            # Two different strap widths at one throat spend the same slot.
            if self.slot == other.slot == "W":
                return any(
                    same_line(p, q)
                    or (
                        PatchKind.ADD_COPPER_STRAP in (self.patch.kind, other.patch.kind)
                        and LineString((p.start_mm, p.end_mm)).distance(
                            LineString((q.start_mm, q.end_mm))
                        )
                        < (p.width_mm + q.width_mm) / 2
                    )
                    for _, p in line_edits(self.patch)
                    for _, q in line_edits(other.patch)
                )
            return False

        def bodies(item):
            if item.via:
                yield Point(item.via.x_mm, item.via.y_mm), item.via.pad_mm / 2
            else:
                for _, t in line_edits(item.patch):
                    yield LineString((t.start_mm, t.end_mm)), t.width_mm / 2
                for poly in fill_polygons(item.patch):
                    yield Polygon(poly.exterior_mm), 0.0

        return any(
            a.distance(b) < r + s + clearance for a, r in bodies(self) for b, s in bodies(other)
        )


def _voltage(study):
    model = study._model
    values = study._voltages(study._response.base)
    nodes = model.mesh.cell_id
    return np.where((nodes >= 0) & model.active_copper_flags[nodes], values[nodes], np.nan)


def _auto_vias(fields, net):
    """Rank shared metal by the open-circuit drop that can drive a new barrel."""
    mesh = fields.grid.copper(net)
    if len(mesh.layer_names) < 2:
        return
    if net in fields.dc:
        top, bottom = _voltage(fields.dc[net])[[0, -1]]
        signal = np.abs(top - bottom)
    else:
        ac = fields.ac
        m = ac._setup.mesh
        a, b = m.node_id[[0, -1]]
        signal = np.full(a.shape, np.nan)
        valid = (a >= 0) & (b >= 0)
        signal[valid] = np.max(
            [
                np.max(np.abs(op.base[a[valid]] - op.base[b[valid]]), axis=1)
                for _, op in ac._systems.values()
            ],
            axis=0,
        )
    rr, cc = np.nonzero(np.isfinite(signal))
    order = np.argsort(-signal[rr, cc], kind="stable")
    for j in order[:4096]:
        yield dict(
            net=net, x_mm=float(mesh.x_coords_mm[cc[j]]), y_mm=float(mesh.y_coords_mm[rr[j]])
        )


def _auto_widths(fields, factor):
    """Shortlist real bottlenecks by terminal difference; use aspect as tie-breaker."""
    traces = fields.board.traces
    scores = []
    for net, study in fields.dc.items():
        volts = _voltage(study)
        m = study._model.mesh

        def potential(xy, layer, mesh=m, values=volts):
            r = np.argmin(abs(mesh.y_coords_mm - xy[1]))
            c = np.argmin(abs(mesh.x_coords_mm - xy[0]))
            return values[mesh.layer_names.index(layer), r, c]

        for i, t in enumerate(traces):
            if t.net != net or t.layer not in m.layer_names or t.width_mm <= 0:
                continue
            dv = abs(potential(t.start_mm, t.layer) - potential(t.end_mm, t.layer))
            scores.append(
                (-float(np.nan_to_num(dv)), -math.dist(t.start_mm, t.end_mm) / t.width_mm, i)
            )
    if fields.ac and fields.ground not in fields.dc:
        scores.extend(
            (0.0, -math.dist(t.start_mm, t.end_mm) / t.width_mm, i)
            for i, t in enumerate(traces)
            if t.net == fields.ground and t.width_mm > 0
        )
    for _, _, i in sorted(scores):
        yield dict(trace_index=i, target_width_mm=traces[i].width_mm * factor)


def _auto_straps(fields):
    """Probe high-field cells of actual filled layers; a voltage slope alone
    is not sufficient: the geometric planner must find a narrow chord."""
    for net, study in fields.dc.items():
        mesh = study._model.mesh
        levels = {p.layer for p in fields.board.polygons if p.net == net}
        if not levels:
            continue
        volts = _voltage(study)
        for k, layer in enumerate(mesh.layer_names):
            if layer not in levels:
                continue
            image = volts[k]
            slope = np.zeros_like(image)
            for axis in (0, 1):
                diff = np.nan_to_num(np.abs(np.diff(image, axis=axis)))
                current = slope if axis == 0 else slope.T
                step = diff if axis == 0 else diff.T
                np.maximum(current[:-1], step, out=current[:-1])
                np.maximum(current[1:], step, out=current[1:])
            rr, cc = np.nonzero(np.isfinite(image) & (slope > 1e-12))
            seen = set()
            for j in np.argsort(-slope[rr, cc], kind="stable")[:256]:
                x, y = float(mesh.x_coords_mm[cc[j]]), float(mesh.y_coords_mm[rr[j]])
                key = round(x * 2), round(y * 2)
                if key not in seen:
                    seen.add(key)
                    yield dict(net=net, layer=layer, x_mm=x, y_mm=y, target_width_mm=0.6)
                if len(seen) >= 24:
                    break


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError("Expected a finite number for candidate geometry.")
    return float(value)


def _keys(item, allowed, required=()):
    if not isinstance(item, dict) or item.keys() - set(allowed) or not set(required) <= item.keys():
        raise ValueError(f"Check candidate fields; expected {', '.join(allowed)}.")


class GeometryCandidates:
    """Build the same screened copper edits for individual trials and joint search."""

    def __init__(self, board, net, ground, nets):
        self.board = board
        self.net = net
        self.ground = ground
        self.nets = nets
        self.scene = CopperScene(self.board, ground_nets=[ground])
        if self.scene.warnings:
            raise ValueError("Reconcile board outline and copper coordinates first.")
        self.place = _Placement(self.scene, "joint")
        rules = self.board.design_rules
        self.clearance = max(self.place.clearance, self.place.hole_clearance)
        self.constraints = PatchConstraints(
            clearance_mm=self.place.clearance,
            min_trace_width_mm=(rules and rules.min_trace_width_mm) or 0.15,
            # No invisible holes may be carved out of a foreign sheet during a rank update.
            allow_inner_plane_antipad=False,
            antipad_clearance_mm=max(0.20, self.place.clearance),
        )
        self.index = _BoardSpatialIndex(self.board)
        self.routes = Scene(self.board, self.constraints)
        self.parts = {c.refdes: c for c in self.board.components}
        self.part_count = Counter(c.refdes for c in self.board.components)

    def explicit(self, request, ident):
        """A client can request an outcome, never supply its own clearance or route ledger."""
        if not isinstance(request, dict):
            raise ValueError("Provide a geometry request object.")
        item = dict(request)
        kind = item.pop("kind", None)
        if kind == PatchKind.WIDEN_TRACE:
            if item.pop("net", self.net) != self.net:
                return None, "unmodelled_net"
            return self._width(item, ident)
        if kind == PatchKind.ADD_COPPER_STRAP:
            return self._strap(item, ident)
        if kind == PatchKind.ADD_CURRENT_VIA:
            return self._via(item, ident)
        raise ValueError(
            "Request widen_trace, add_copper_strap or add_current_via. "
            "Use patch_refs for generated routes and joint_synthesis for MLCCs."
        )

    def _via(self, item, ident):
        _keys(
            item,
            ("net", "x_mm", "y_mm", "drill_mm", "pad_mm", "start_layer", "end_layer"),
            ("x_mm", "y_mm"),
        )
        net = item.get("net", self.net)
        if net not in self.nets:
            return None, "unmodelled_net"
        layers = self.scene.layers
        if (
            len(layers) < 2
            or item.get("start_layer", layers[0]) != layers[0]
            or item.get("end_layer", layers[-1]) != layers[-1]
        ):
            return None, "through_vias_only"
        xy = _snap(_number(item["x_mm"]), _number(item["y_mm"]))
        pt = Point(xy)
        rules = self.board.design_rules
        pad, drill = self.place.sizes[0]
        pad = _number(item.get("pad_mm", pad))
        drill = _number(item.get("drill_mm", drill))
        if (
            drill < ((rules and rules.min_via_drill_mm) or 0.15) - 1e-9
            or pad < ((rules and rules.min_via_pad_mm) or 0.3) - 1e-9
            or pad - drill < 0.15 - 1e-9
            or pad > 5
        ):
            return None, "via_size"
        if not all(
            self.index.point_on_same_net_copper(net, layer, pt) for layer in (layers[0], layers[-1])
        ):
            return None, "unrouted_landing"
        if not self.place.clear(net, xy, (pad, drill)):
            return None, "hole_keepout_or_antipad"
        cfg = self.constraints
        if self.index.violates_board_edge_clearance(
            pt.buffer(pad / 2), cfg.board_edge_clearance_mm
        ):
            return None, "board_edge"
        ok, why = _check_via_free_space(
            self.index, x_mm=xy[0], y_mm=xy[1], net=net, pad_mm=pad, layers=layers, constraints=cfg
        )
        if not ok:
            return None, why
        # An antipad on an inner plane has its own, typically larger keepout radius.
        antipad = pt.buffer(pad / 2 + cfg.antipad_clearance_mm)
        if any(
            self.index.intersects_foreign_polygon(layer, net, antipad) for layer in layers[1:-1]
        ):
            return None, "inner_antipad"
        via = ViaSpec(*xy, drill, layers[0], layers[-1], pad_mm=pad, net=net, via_id=ident)
        kind = PatchKind.ADD_STITCHING_VIA if net == self.ground else PatchKind.ADD_CURRENT_VIA
        patch = AdditivePatch(
            ident,
            kind,
            net,
            f"{layers[0]}->{layers[-1]}",
            dict(
                x_mm=xy[0],
                y_mm=xy[1],
                drill_mm=drill,
                pad_mm=pad,
                start_layer=layers[0],
                end_layer=layers[-1],
            ),
            fallback_advice="",
        )
        return Candidate("K", patch, via=via), None

    def _width(self, item, ident):
        if widening_disabled(PatchKind.WIDEN_TRACE):
            return None, "unsupported_kind"
        _keys(item, ("trace_index", "target_width_mm"), ("trace_index", "target_width_mm"))
        i = item["trace_index"]
        if type(i) is not int or not 0 <= i < len(self.board.traces):
            return None, "unknown_trace"
        t = self.board.traces[i]
        w = _number(item["target_width_mm"])
        if t.net not in self.nets or t.layer not in self.scene.layers:
            return None, "unmodelled_net"
        if w - t.width_mm < self.constraints.min_trace_widen_delta_mm - 1e-9:
            return None, "not_wider"
        patch, why = widen_patch(self.routes, [t], t, w, ident)
        if not patch:
            return None, why
        patch.params["trace_index"] = i
        return Candidate("W", patch, trace=t), None

    def _strap(self, item, ident):
        _keys(
            item,
            ("net", "layer", "x_mm", "y_mm", "target_width_mm"),
            ("layer", "x_mm", "y_mm", "target_width_mm"),
        )
        net = item.get("net", self.net)
        layer = item["layer"]
        if net not in self.nets or layer not in self.scene.layers:
            return None, "unmodelled_net"
        xy = (_number(item["x_mm"]), _number(item["y_mm"]))
        width = _number(item["target_width_mm"])
        if width < self.constraints.min_trace_width_mm:
            return None, "below_min_width"
        patch = strap_patch(self.routes, net, layer, xy, width, ident)
        if not patch:
            return None, "no_clear_strap"
        return Candidate("W", patch), None

    def _routed_pad(self, pad):
        # Scene.contacts contains the pad itself: a query against it alone would
        # incorrectly qualify a pair of disconnected net-labelled rectangles.
        if pad.drill_mm or pad.layer not in self.scene.layers:
            return False
        land = pad_shape(pad)
        sheet = self.scene.fill.get((pad.net, pad.layer))
        if sheet is not None and sheet.intersects(land):
            return True
        if any(
            t.net == pad.net
            and t.layer == pad.layer
            and land.distance(LineString([t.start_mm, t.end_mm])) <= t.width_mm / 2
            for t in self.board.traces
        ):
            return True
        return any(
            v.net == pad.net
            and pad.layer in ends
            and len(ends) > 1
            and land.distance(Point(v.x_mm, v.y_mm)) <= v.pad_mm / 2
            for v, ends in self.scene.connected.items()
        )

    def mlcc(self, item, ident, *, caps, catalog, volts, temp):
        _keys(item, ("refdes", "mpn"), ("refdes", "mpn"))
        ref = item["refdes"]
        if not isinstance(ref, str):
            raise ValueError("Specify a capacitor designator.")
        site = caps.get(ref)
        pads = [p for p in self.board.pads if p.refdes == ref]
        if (
            not site
            or site.power_net != self.net
            or self.part_count[ref] != 1
            or len(pads) != 2
            or {p.net for p in pads} != {site.power_net, site.gnd_net}
            or any(not self._routed_pad(p) for p in pads)
        ):
            return None, "no_routed_site"
        component = self.parts[ref]
        if (
            not component.dnp
            and component.attributes.get("model", component.attributes.get("MPN")) == item["mpn"]
        ):
            return None, "same_mpn"
        try:
            part = series_model(item["mpn"], catalog, component, volts, temp)
        except ValueError as exc:
            if str(exc).startswith("Missing MLCC model:"):
                return None, "missing_mlcc_model"
            if str(exc) not in {"footprint_mismatch", "outside_rating"}:
                raise
            return None, str(exc)
        part["gnd_net"] = site.gnd_net
        patch = AdditivePatch(
            ident, PatchKind.FIT_MLCC, site.power_net, site.layer, part, fallback_advice=""
        )
        return Candidate(
            "M", patch, evidence_meta=mounting_review(site, model_source=part["model_source"])
        ), None


class CandidatePool(GeometryCandidates):
    """Only through vias on two existing landings, single trace primitives and routed BOM sites."""

    def __init__(self, fields, config):
        self.fields = fields
        self.items = []
        self.blocked = Counter()
        self.blocked_details = []
        nets = list(fields.dc)
        if fields.ac and fields.ground not in nets:
            nets.append(fields.ground)
        super().__init__(fields.board, fields.net, fields.ground, nets)
        self.catalog = config.get("catalog", {})
        self.limit = config.get("auto_limit", 8)
        if not isinstance(self.catalog, dict) or len(self.catalog) > 128:
            raise ValueError("Provide at most 128 catalog entries.")
        if type(self.limit) is not int or not 1 <= self.limit <= 64:
            raise ValueError("auto_limit must be 1..64 candidates per family.")
        self.shortlisted = False
        self._collect(config)
        self.exclusions = [set() for _ in self.items]
        for i, candidate in enumerate(self.items):
            for j in range(i):
                if candidate.conflicts(self.items[j], self.clearance):
                    self.exclusions[i].add(j)
                    self.exclusions[j].add(i)

    def _collect(self, config):
        raw = config.get("candidates", {})
        _keys(raw, ("vias", "widths", "straps", "mlcc"))
        for slot, name, build in (
            ("K", "vias", self._via),
            ("W", "widths", self._width),
            ("W", "straps", self._strap),
            ("M", "mlcc", self._cap),
        ):
            if name == "widths" and widening_disabled(PatchKind.WIDEN_TRACE):
                continue
            if not config["budget"].get(slot):
                continue
            if name in raw:
                if not isinstance(raw[name], list) or len(raw[name]) > 128:
                    raise ValueError(f"Specify at most 128 explicit {name}.")
                streams = [raw[name]]
            elif slot == "K":
                source = config.get("via_source", "field")
                streams = []
                if source != "stitch":
                    streams.extend(_auto_vias(self.fields, n) for n in self.nets)
                if source != "field":
                    if self.fields.ground in self.nets:
                        streams.append(iter_joint_return_sites(self.scene, self.fields.ground))
                    streams.extend(iter_joint_stitch_sites(self.scene, n) for n in self.nets)
            elif name == "straps":
                streams = [] if "widths" in raw else [_auto_straps(self.fields)]
            elif slot == "W":
                if "straps" in raw:
                    continue
                streams = [_auto_widths(self.fields, self.constraints.widen_factor)]
            else:
                streams = [
                    [
                        dict(refdes=ref, mpn=mpn)
                        for ref, site in self.fields.caps.items()
                        if site.power_net == self.fields.net
                        for mpn in (self.catalog or TDK_FITS)
                    ]
                ]
            seen = set()
            for stream in streams:
                count = 0
                for index, item in enumerate(stream):
                    if name not in raw and count >= self.limit:
                        self.shortlisted = True
                        break
                    ident = f"joint-{slot.lower()}-{len(self.items) + 1:04d}"
                    candidate, reason = build(item, ident)
                    if candidate is None:
                        self.blocked[reason] += 1
                        if len(self.blocked_details) < 32:
                            self.blocked_details.append(
                                dict(
                                    slot=slot,
                                    family=name,
                                    index=index,
                                    input=dict(item),
                                    explicit=name in raw,
                                    reason=reason,
                                )
                            )
                        continue
                    p = candidate.patch
                    key = (p.kind, p.net, p.layer, repr(p.params))
                    if key in seen:
                        self.blocked["duplicate"] += 1
                        if len(self.blocked_details) < 32:
                            self.blocked_details.append(
                                dict(
                                    slot=slot,
                                    family=name,
                                    index=index,
                                    input=dict(item),
                                    explicit=name in raw,
                                    reason="duplicate",
                                )
                            )
                        continue
                    seen.add(key)
                    self.items.append(candidate)
                    count += 1

    def _cap(self, item, ident):
        return self.mlcc(
            item,
            ident,
            caps=self.fields.caps,
            catalog=self.catalog,
            volts=self.fields.volts,
            temp=self.fields.temp,
        )
