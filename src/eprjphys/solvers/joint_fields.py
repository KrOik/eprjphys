"""One baseline per load case and frequency, shared by all candidate subsets."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, replace

import numpy as np
from shapely import box

from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.solvers.copper_preview import CopperCellEdit
from eprjphys.solvers.dc_ir_core import CachedDCIRModel
from eprjphys.solvers.decap_mounting import extract_mountings
from eprjphys.solvers.field_operator import RebuildRequiredError
from eprjphys.solvers.field_whatif import DcPreview, DcViaStudy, ReturnStudy, ReturnSweepPreview
from eprjphys.solvers.gnd_return import (
    _board_layer_z_positions_mm,
    parse_gnd_scan_config,
)
from eprjphys.solvers.joint_impedance import (
    PdnSweep,
    bound_capacitors,
    install_mlcc,
    mask_points,
    summarize_band,
)
from eprjphys.solvers.mesh_25d import (
    BoardDiscretization,
    CopperMesh,
    _to_polygon_geom,
    build_board_layer_specs,
)


@dataclass(slots=True)
class JointEvaluation:
    dc: dict[str, DcPreview]
    ac: ReturnSweepPreview | None
    bands: dict
    currents: dict

    @property
    def drop_mv(self):
        return sum(x.updated_drop_mv for x in self.dc.values())

    def summary(self):
        return dict(
            drop_mv=self.drop_mv,
            net_drop_mv={n: x.updated_drop_mv for n, x in self.dc.items()},
            loss_w=sum(x.updated_loss_w for x in self.dc.values()),
            residual=max(
                [x.residual for x in self.dc.values()] + ([self.ac.max_residual] if self.ac else [])
            ),
            **self.bands,
        )


def _sample_ac(ac, targets):
    """Freeze one grid for every candidate; never move past a mask corner."""
    knots = [mask_points(targets[k])[:, 0] for k in ("loop_mask", "transfer_mask") if k in targets]
    keys = {"frequencies_hz", "frequency_hz"} & ac.keys()
    if "band_hz" in ac and (keys or {"f_min_hz", "f_max_hz"} & ac.keys()):
        raise ValueError("Specify band_hz or f_min_hz/f_max_hz or AC samples, not both.")
    if len(keys) > 1 or keys and {"f_min_hz", "f_max_hz", "n_points"} & ac.keys():
        raise ValueError("Specify AC samples or a frequency range, not both.")
    if keys:
        raw = ac["frequencies_hz"] if "frequencies_hz" in ac else [ac["frequency_hz"]]
        if (
            not isinstance(raw, (list, tuple))
            or not raw
            or len(raw) > 81
            or any(type(v) not in (int, float) for v in raw)
        ):
            raise ValueError("Specify a list of numeric AC frequencies.")
        freq = np.asarray(raw, float)
    else:
        if "band_hz" in ac:
            band = ac["band_hz"]
            if (
                not isinstance(band, (list, tuple))
                or len(band) != 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in band)
            ):
                raise ValueError("band_hz must be a two-element [f_min_hz, f_max_hz] list.")
            lo, hi = float(band[0]), float(band[1])
        else:
            lo = ac.get("f_min_hz", min((k[0] for k in knots), default=1e6))
            hi = ac.get("f_max_hz", max((k[-1] for k in knots), default=1e8))
        points = ac.get("n_points", 21)
        if (
            isinstance(lo, bool)
            or isinstance(hi, bool)
            or not 0 < lo <= hi <= 1e9
            or type(points) is not int
            or not 2 <= points <= 81
        ):
            raise ValueError("Invalid AC frequency range or n_points (2..81).")
        freq = np.geomspace(lo, hi, points) if lo != hi else np.array([lo])
    freq = np.unique(np.concatenate([freq, *knots]))
    if not np.isfinite(freq).all() or min(freq) <= 0 or max(freq) > 1e9 or len(freq) > 81:
        raise ValueError("Expect 1..81 positive AC samples up to 1 GHz, including mask knots.")
    return freq


class JointFields:
    """Evaluate simultaneous changes, not an additive sum of singleton improvements.

    The forward DC model can include a separate, same-current ground return path.
    Its sum of peak drops is conservative for a multi-load rail. AC power sheets
    model pours, not free-standing power traces. The PDN screen includes rail loss.
    """

    def __init__(self, board: BoardGeometry, terminals, config, *, intent=None):
        self.board = board
        self.terminals = terminals
        self.net, src, loads, self.volts, self.amps = terminals
        self.ground = config.get("gnd_net", "GND")
        self.temp = config.get("temp_c", 25.0)
        self.targets = config.get("targets", {})
        self.dx = config.get("dx_mm", 0.5)
        if not (
            np.isfinite([self.dx, self.volts, self.amps, self.temp]).all()
            and 0.025 <= self.dx <= 5
            and self.amps > 0
            and self.volts > 0
            and -55 <= self.temp <= 200
        ):
            raise ValueError("Invalid joint study grid, rail, current or temperature.")
        if not src or not loads or set(src) & set(loads):
            raise ValueError("Use distinct source and load pads.")
        self.grid = BoardDiscretization(board, self.dx)
        self._geometry = {}
        self._mountings = {}
        self._buried = {}
        self.dc = {}
        nets = [self.net]
        if config.get("include_return_dc") and self.net != self.ground:
            nets.append(self.ground)
        for net in nets:
            model = CachedDCIRModel.from_board(
                board,
                net,
                source_refs=src,
                sink_refs=loads,
                v_source=self.volts if net == self.net else 0.0,
                total_current_a=self.amps,
                sink_currents=config.get("sink_currents"),
                sink_weights=config.get("sink_weights"),
                discretization=self.grid,
            )
            if not np.isclose(model.total_sink_current, self.amps, atol=1e-12, rtol=1e-9):
                raise ValueError("Sink currents must sum to the specified rail current.")
            self.dc[net] = DcViaStudy(model, net, self.temp)
            self.dc[net]._response.enable_sequential(16 * 1024**2)

        self.caps = bound_capacitors(board, self.ground, self.net, self.volts, self.temp, intent)
        self.vias = defaultdict(list)
        self.pours = defaultdict(list)
        self.sites = defaultdict(dict)
        self.z = _board_layer_z_positions_mm(board, 1.6)
        for v in board.vias:
            self.vias[v.net].append(v)
        for p in board.pads:
            if p.refdes in self.caps:
                self.sites[p.refdes].setdefault(p.net, p)
        rails = {c.power_net for c in self.caps.values()} | {self.net, self.ground}
        for p in board.polygons:
            if p.net in rails:
                self.pours[p.net, p.layer].append(_to_polygon_geom(p))
        self.pdn = None
        if "pdn" in config or "pdn_mask" in self.targets or config["budget"].get("M", 0):
            self.pdn = PdnSweep(
                board,
                self.net,
                src,
                loads,
                self.caps,
                config.get("pdn", {}),
                self.targets.get("pdn_mask"),
            )
        self.ac = None
        if "ac" in config or {"loop_mask", "transfer_mask"} & self.targets.keys():
            ac = dict(config.get("ac", {}))
            if "decaps" in ac or ac.get("include_decaps") is False:
                raise ValueError("Use routed capacitor sites and the joint BOM catalog.")
            supported = {
                "frequency_hz",
                "frequencies_hz",
                "band_hz",
                "f_min_hz",
                "f_max_hz",
                "n_points",
                "reference_point",
                "victims",
                "aggressors",
                "sweep_solver",
                "max_ac_cells",
                "include_skin_effect",
                "include_inductance",
                "include_plane_capacitance",
                "include_decaps",
                "include_trace_mutual",
            }
            if ac.keys() - supported:
                raise ValueError("Use joint AC sampler, port and fixed-lattice options only.")
            if any(not isinstance(ac[k], bool) for k in ac if k.startswith("include_")):
                raise ValueError("AC inclusion flags must be boolean.")
            for key in ("aggressors", "victims"):
                if key in ac and (
                    not isinstance(ac[key], list) or any(not isinstance(p, dict) for p in ac[key])
                ):
                    raise ValueError("Supply AC ports as objects.")
            frequencies = _sample_ac(ac, self.targets)
            ac_gnd_cfg = {k: v for k, v in ac.items() if k != "band_hz"}
            cfg = parse_gnd_scan_config(
                {
                    **ac_gnd_cfg,
                    "gnd_net": self.ground,
                    "dx_mm": self.dx,
                    "ambient_temp_c": self.temp,
                }
            )
            cfg.dx_mm = self.dx
            cfg.decaps = list(self.caps.values())
            self.ac = ReturnStudy.for_sweep(
                board, cfg, frequencies_hz=frequencies, discretization=self.grid
            )
            if "transfer_mask" in self.targets and not self.ac.victim_ids:
                raise ValueError("A transfer mask requires a connected victim port.")
            for _, op in self.ac._systems.values():
                op.enable_sequential(64 * 1024**2 // len(frequencies))

    def _edited_traces(self, widths, edits):
        replacements = {old: new for old, new in edits if old is not None}
        tracks = [
            replace(t, width_mm=widths[t]) if t in widths else replacements.get(t, t)
            for t in self.board.traces
        ]
        tracks.extend(new for old, new in edits if old is None)
        return tracks

    def _changed_caps(self, vias, parts, widths, edits, polygons=()):
        changed = {ref: install_mlcc(self.caps[ref], p) for ref, p in parts.items()}
        # If a nearer physical via changes an existing mounting pair, remove its old
        # admittance and stamp the new pair. Unrelated rail models remain untouched.
        if (vias or edits or widths or polygons) and (self.pdn or self.ac):
            affected = (
                {v.net for v in vias}
                | {t.net for _, t in edits}
                | {t.net for t in widths}
                | {p.net for p in polygons}
            )
            # A capacitor value changes the series model, never the physical
            # fanout. Cache by the complete via/LINE/FILL geometry (not by net or
            # width alone); populate only sites active in at least one trial.
            key = (tuple(vias), frozenset(widths.items()), tuple(edits), tuple(polygons))
            if key not in self._mountings and len(self._mountings) >= 64:
                self._mountings.pop(next(iter(self._mountings)))
            cached = self._mountings.setdefault(key, {})
            recheck_refs = []
            active = []
            recheck_pairs = []
            for ref, site in self.caps.items():
                cap = changed.get(ref, site)
                # A ground barrel may also move the contact of a decap on a
                # neighbouring power plane in the shared AC matrix.
                if not cap.capacitance_f or affected.isdisjoint((site.power_net, self.ground)):
                    continue
                if site.power_net != self.net and not self.ac:
                    continue
                active.append(ref)
                if ref in cached:
                    continue
                pads = self.sites[ref]
                recheck_refs.append(ref)
                recheck_pairs.append((pads[site.power_net], pads[self.ground]))
            if recheck_refs:
                patched_board = replace(
                    self.board,
                    vias=[*self.board.vias, *vias],
                    traces=self._edited_traces(widths, edits),
                    polygons=[*self.board.polygons, *polygons],
                )
                physical = extract_mountings(patched_board, self.z, recheck_pairs)
                cached.update(zip(recheck_refs, physical, strict=True))
            for ref in active:
                delta, area, pc, gc, details = cached[ref]
                site = self.caps[ref]
                cap = changed.get(ref, site)
                if (pc, gc) != (site.power_contact, site.ground_contact) or not math.isclose(
                    delta, site.mounting_esl_h, rel_tol=1e-12, abs_tol=1e-18
                ):
                    changed[ref] = replace(
                        cap,
                        esl_h=cap.esl_h - cap.mounting_esl_h + delta,
                        mounting_esl_h=delta,
                        mounting_area_mm2=area,
                        power_contact=pc,
                        ground_contact=gc,
                        mounting=details,
                    )
        return changed

    def _on_solid_copper(self, via):
        """Skip rasterization only if both added lands are wholly redundant.

        Require both continuous fill and a saturated stencil, including cells
        touched by a sub-cell disk's bounding box. A center hit alone is unsafe.
        """
        if via in self._buried:
            return self._buried[via]
        mesh = self.grid.copper(via.net)
        x, y, r = via.x_mm, via.y_mm, via.pad_mm / 2
        square = box(x - r, y - r, x + r, y + r)
        rows = np.abs(mesh.y_coords_mm - y) <= r + self.dx / 2 + 1e-9
        cols = np.abs(mesh.x_coords_mm - x) <= r + self.dx / 2 + 1e-9
        result = True
        for layer in (via.start_layer, via.end_layer):
            li = mesh.layer_names.index(layer)
            stencil = np.ix_(rows, cols)
            if (
                not any(p.covers(square) for p in self.pours[via.net, layer])
                or not mesh.copper_mask[li][stencil].all()
                or (
                    mesh.conductance_scale is not None
                    and not (mesh.conductance_scale[li][stencil] == 1).all()
                )
            ):
                result = False
                break
        self._buried[via] = result
        return result

    def _copper_edits(self, net, vias, widths, edits=(), polygons=()):
        """Re-rasterize geometry, not an electrical solve, once per distinct layout.

        At junctions the production rasterizer combines both swept traces, solid
        teardrop copper fills, and the actual area of wide parts including new
        annuli. A width-only stencil would miss this. Cache just the changed
        cells; all BOM trials share these stamps.
        """
        barrels = frozenset(v for v in vias if v.net == net and not self._on_solid_copper(v))
        traces = frozenset((tr, w) for tr, w in widths.items() if tr.net == net)
        routes = tuple((old, new) for old, new in edits if new.net == net)
        fills = tuple(p for p in polygons if p.net == net)
        if not barrels and not traces and not routes and not fills:
            return ()
        key = net, barrels, traces, routes, fills
        if key in self._geometry:
            return self._geometry[key]
        baseline = self.grid.copper(net)
        trial = replace(
            self.board,
            traces=self._edited_traces(widths, routes),
            polygons=[*self.board.polygons, *fills],
            vias=[
                *self.board.vias,
                *(
                    Via(
                        net,
                        v.x_mm,
                        v.y_mm,
                        v.drill_mm,
                        v.pad_mm,
                        v.start_layer,
                        v.end_layer,
                        v.plating_m,
                    )
                    for v in vias
                    if v in barrels
                ),
            ],
        )
        layers, holes = build_board_layer_specs(trial, net)
        fresh = CopperMesh.from_specs(
            layers,
            holes,
            dx_mm=self.dx,
            dy_mm=self.dx,
            bounds_mm=self.grid.bounds_mm,
            max_grid_cells=self.grid.max_grid_cells,
        )
        mask = fresh.copper_mask
        if np.any(baseline.copper_mask & ~mask):
            raise RebuildRequiredError("The proposal removes copper.")
        added = mask & ~baseline.copper_mask
        if added.any() and (
            added[tuple(fresh.copper_coords[fresh.u_via].T)].any()
            or added[tuple(fresh.copper_coords[fresh.v_via].T)].any()
        ):
            raise RebuildRequiredError("New cells change a barrel contact stencil.")
        if added.any() and net in self.dc:
            model = self.dc[net]._model
            layer_idx = {name: i for i, name in enumerate(fresh.layer_names)}
            for term in (
                *model.source_terms,
                *(entry[0] for entry in model.active_sink_entries),
            ):
                li = layer_idx.get(term.layer)
                if li is None:
                    continue
                t_nodes, _ = fresh.resolve_terminal_nodes(li, term.region)
                if len(t_nodes) and added[tuple(fresh.copper_coords[t_nodes].T)].any():
                    raise RebuildRequiredError("New cells change a terminal contact stencil.")
        old = 1.0 if baseline.conductance_scale is None else baseline.conductance_scale
        new = 1.0 if fresh.conductance_scale is None else fresh.conductance_scale
        changed = added | (mask & (old != new))
        if np.count_nonzero(changed) > 1024:
            raise RebuildRequiredError("Oversized copper delta.")
        cells = tuple(
            CopperCellEdit(
                baseline.layer_names[li],
                float(baseline.x_coords_mm[c]),
                float(baseline.y_coords_mm[r]),
                1.0
                if fresh.conductance_scale is None
                else float(fresh.conductance_scale[li, r, c]),
            )
            for li, r, c in np.argwhere(changed)
        )
        if len(self._geometry) >= 256:
            self._geometry.pop(next(iter(self._geometry)))
        self._geometry[key] = cells
        return cells

    def evaluate(
        self,
        vias=(),
        widths=None,
        parts=None,
        *,
        edits=(),
        polygons=(),
        curves=False,
        sharing=False,
    ):
        widths = widths or {}
        dc, currents, bands = {}, {}, {}
        for net, study in self.dc.items():
            selected = [v for v in vias if v.net == net]
            cells = self._copper_edits(net, selected, widths, edits, polygons)
            row = study.preview(selected, copper_cells=cells)
            dc[net] = row
            currents[net] = {
                **{vid: after for vid, _, after in row.existing_via_peak_a},
                **{v.via_id: a for v, a in zip(selected, row.added_via_peak_a, strict=True)},
            }

        changed = self._changed_caps(vias, parts or {}, widths, edits, polygons)
        sweep = None
        if self.ac:
            # Power planes in the AC model only contain actual fills; without two
            # landed sheets a barrel has no AC stamp (still present in DC and PDN).
            plane_vias = []
            planes = self.ac._setup.mesh.planes
            if self.net != self.ground and self.net in planes.rails:
                for v in vias:
                    if v.net == self.net:
                        plane_vias.append(v)
            if not changed.keys() <= set(self.ac.decap_refdes):
                raise RebuildRequiredError("No AC binding for the changed mounting pair.")
            sweep = self.ac.preview_sweep(
                vias=[v for v in vias if v.net == self.ground],
                power_vias=plane_vias,
                copper_cells=self._copper_edits(self.ground, vias, widths, edits, polygons),
                decap_models=changed,
                include_barrel_peaks=sharing,
            )
            for name, matrix in (
                ("loop", sweep.updated_loop_ohm),
                ("transfer", sweep.updated_transfer_ohm),
            ):
                if not matrix.size:
                    continue
                envelope = np.max(np.abs(matrix).reshape(len(sweep.frequencies_hz), -1), axis=1)
                band = summarize_band(
                    sweep.frequencies_hz, envelope, self.targets.get(name + "_mask")
                )
                if curves:
                    band.update(frequencies_hz=list(sweep.frequencies_hz), z_ohm=envelope.tolist())
                bands[name] = band
        if self.pdn:
            resistance = sum(t.updated_loss_w for t in dc.values()) / self.amps**2
            bands["pdn"] = self.pdn.evaluate(changed, resistance, curves=curves)
        return JointEvaluation(dc, sweep, bands, currents)

    def cache_stats(self):
        systems = [s._response for s in self.dc.values()]
        if self.ac:
            systems.extend(op for _, op in self.ac._systems.values())
        return dict(
            baseline_systems=len(systems),
            cached_copper_deltas=len(self._geometry),
            reused_columns=sum(op.sequence.column_hits for op in systems if op.sequence),
            bordered_updates=sum(op.sequence.extensions for op in systems if op.sequence),
        )
