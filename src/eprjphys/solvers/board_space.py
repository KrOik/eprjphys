"""Saved outline and per-face hull coverage. No inference of usable placement sites."""

from __future__ import annotations

from functools import cached_property

import shapely as sh

from eprjphys.core.pcb_geometry import canonical_layer
from eprjphys.core.query_index import table_page

from .placement_geometry import outline_shape
from .placement_scene import NeighborhoodIndex, SceneIndex

_FACES = ("Top Layer", "Bottom Layer")


def _summarize(shapes, area):
    if not shapes or area.is_empty:
        return 0, 0.0, 0.0
    # Clip the actual envelopes, including components anchored in a neighboring tile.
    clipped = sh.intersection(shapes, area)
    sizes = sh.area(clipped)
    inside = clipped[sizes > 0]
    if not len(inside):
        return 0, 0.0, 0.0
    union = float(sh.area(sh.union_all(inside)))
    return len(inside), union, max(0.0, float(sizes.sum()) - union)


class BoardSpace:
    def __init__(self, index):
        self.index = index
        outline = index.board.outline
        self.polygon = outline_shape(outline)
        self.rings = []
        state = "missing"
        if outline:
            for points in (outline.exterior_mm, *outline.cutouts_mm):
                closed = len(points) > 1 and points[-1] == points[0]
                self.rings.append(points[:-1] if closed else points)
            state = "invalid" if self.polygon is None else "valid"
        self.info = dict(
            status=state,
            cutouts=max(0, len(self.rings) - 1),
            area_mm2=round(self.polygon.area, 6) if self.polygon is not None else None,
            bounds_mm=[round(x, 6) for x in self.polygon.bounds]
            if self.polygon is not None
            else None,
        )

    def _info(self):
        bounds = self.info["bounds_mm"]
        return dict(self.info, bounds_mm=list(bounds) if bounds else None)

    @cached_property
    def scene(self):
        if isinstance(self.index, NeighborhoodIndex):
            return self.index.scene
        return SceneIndex(self.index)

    @cached_property
    def edges(self):
        return [
            (i, k, a, ring[(k + 1) % len(ring)])
            for i, ring in enumerate(self.rings)
            for k, a in enumerate(ring)
        ]

    def outline(self, **paging):
        def row(i):
            ring, k, start, end = self.edges[i]
            xy = (*start, *end)
            return [ring, k, *(xy if paging["full"] else (round(v, 6) for v in xy))]

        return dict(
            outline=self._info(),
            ring_zero="outer",
            **table_page(
                "outline", "ring edge x0_mm y0_mm x1_mm y1_mm", len(self.edges), row, **paging
            ),
        )

    def measure(self, bounds, layer, **paging):
        face = canonical_layer(layer, board=self.index.board) if layer else None
        if face and face not in _FACES:
            raise ValueError("For space, select Top Layer or Bottom Layer.")
        area = self.polygon
        if bounds:
            window = sh.box(*bounds)
            area = window if area is None else area.intersection(window)
        if area is None:
            raise ValueError("No valid outline. Supply bbox_mm to measure a rectangular window.")
        faces = [face] if face else list(_FACES)
        scene = self.scene
        parts = {side: [] for side in faces}
        for i in sorted(scene.part_tree.query(area)):
            ref = scene.refs[i]
            side = canonical_layer(self.index.parts[ref].layer, board=self.index.board)
            if side in parts:
                parts[side].append(scene.hulls[ref])

        def row(i):
            side = faces[i]
            count, occupied, excess = _summarize(parts[side], area)
            regions = [r.shape for r in scene.solids if r.kind == "keepout" and side in r.layers]
            keepouts, covered, _ = _summarize(regions, area)
            pct = round(100 * occupied / area.area, 4) if area.area > 0 else None
            return [
                side,
                count,
                round(occupied, 6),
                round(excess, 6),
                pct,
                keepouts,
                round(covered, 6),
            ]

        return dict(
            outline=self._info(),
            region=dict(
                scope="clipped_to_pcb" if self.polygon is not None else "unclipped_window",
                bbox_mm=list(bounds) if bounds else None,
                area_mm2=round(area.area, 6),
            ),
            unresolved_hulls=len(scene.unresolved),
            unknown_face_count=sum(
                canonical_layer(p.layer, board=self.index.board) not in _FACES
                for p in self.index.board.components
            ),
            omitted_keepouts=scene.omitted["keepout"],
            guidance="Same-face convex hulls including DNP. Keepouts can overlap hulls. "
            "Coverage cannot establish usable assembly or routing area.",
            **table_page(
                "space",
                "layer parts hull_union_mm2 overlap_excess_mm2 coverage_pct "
                "keepouts keepout_union_mm2",
                len(faces),
                row,
                **paging,
            ),
        )
