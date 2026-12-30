"""Query saved obstacles in a window without picking an anchor or a candidate move."""

from __future__ import annotations

from array import array
from threading import Lock

import shapely as sh

from eprjphys.core.pcb_geometry import canonical_layer
from eprjphys.core.query_index import table_page

from .placement_scene import _bounds, _Feature

FEATURE_KINDS = ("hull", "keepout", "pad", "via", "track", "fill")
_KEYS = ("kind", "index", "net")
DEFAULT_FEATURE_COLUMNS = "kind index net layers bounds_mm refdes pad conductive"
_COLUMNS = (
    DEFAULT_FEATURE_COLUMNS + " xy_mm start_mm end_mm width_mm drill_mm pad_mm prohibit_types"
)


class BoardFeatures:
    """Reuse the placement indexes. Only the last selection of tree positions is retained."""

    def __init__(self, index, scene):
        self.board = index.board
        self.scene = scene
        self._parts = {p.refdes: i for i, p in enumerate(self.board.components)}
        self._cache = None
        self._lock = Lock()

    def _item(self, kind, pos):
        if kind == "hull":
            ref = self.scene.refs[pos]
            i = self._parts[ref]
            part = self.board.components[i]
            return _Feature(
                kind,
                i,
                "",
                frozenset([canonical_layer(part.layer, board=self.board)]),
                self.scene.hulls[ref],
                {"xy_mm": [part.x_mm, part.y_mm]},
                owner=ref,
            )
        if kind in ("track", "via"):
            return self.scene.line_at(self.board, pos)
        return self.scene.solids[pos]

    def _key_row(self, kind, pos):
        # Reading an ID or net never needs a track buffer or a new via polygon.
        if kind == "hull":
            return [kind, self._parts[self.scene.refs[pos]], None]
        if kind in ("track", "via"):
            _, index = self.scene.lines[pos]
            records = self.board.traces if kind == "track" else self.board.vias
            return [kind, index, records[index].net]
        item = self.scene.solids[pos]
        return [kind, item.index, None if kind == "keepout" else item.net]

    def _candidates(self, window, kinds):
        scene = self.scene
        if "hull" in kinds:
            for pos in sorted(scene.part_tree.query(window, predicate="intersects")):
                yield "hull", int(pos)
        if kinds.intersection(("pad", "fill", "keepout")):
            for pos in sorted(scene.solid_tree.query(window, predicate="intersects")):
                kind = scene.solids[pos].kind
                if kind in kinds:
                    yield kind, int(pos)
        if kinds.intersection(("track", "via")):
            # Line tree entries are broad-phase boxes. Check the buffered geometry below.
            for pos in sorted(scene.line_tree.query(window)):
                kind, _ = scene.lines[pos]
                if kind in kinds:
                    yield kind, int(pos)

    def _select(self, bounds, kinds, refs, nets, layer, needle):
        groups = {kind: array("I") for kind in FEATURE_KINDS if kind in kinds}
        window = sh.box(*bounds)
        x0, y0, x1, y1 = bounds

        def inside(x, y):
            return x0 <= x <= x1 and y0 <= y <= y1

        for kind, pos in self._candidates(window, kinds):
            if kind in ("track", "via"):
                if refs:
                    continue
                _, i = self.scene.lines[pos]
                record = self.board.traces[i] if kind == "track" else self.board.vias[i]
                if nets and record.net not in nets:
                    continue
                # A center or endpoint in the window guarantees intersection. For a
                # line crossing from outside or a grazing disk we still need the shape.
                if not layer and not needle:
                    hit = (
                        inside(*record.start_mm) or inside(*record.end_mm)
                        if kind == "track"
                        else inside(record.x_mm, record.y_mm)
                    )
                    if hit:
                        groups[kind].append(pos)
                        continue
            elif not (refs or nets or layer or needle):
                groups[kind].append(pos)
                continue
            item = self._item(kind, pos)
            if (refs and item.owner not in refs) or (nets and item.net not in nets):
                continue
            if layer and all(name.casefold() != layer for name in item.layers):
                continue
            if needle and not any(
                needle in (s or "").casefold()
                for s in (kind, item.owner, item.net, item.details.get("pad"), *item.layers)
            ):
                continue
            if kind in ("track", "via") and not item.shape.intersects(window):
                continue
            groups[kind].append(pos)
        return groups

    def _row(self, groups, i, full, keys_only):
        for kind, positions in groups.items():
            if i < len(positions):
                if keys_only:
                    return self._key_row(kind, positions[i])
                item = self._item(kind, positions[i])
                break
            i -= len(positions)
        else:
            raise IndexError(i)
        details = item.details
        drill = details.get("drill_mm")
        xy = details.get("xy_mm")
        if kind == "pad":
            pad = self.board.pads[item.index]
            drill = pad.drill_mm
            xy = [pad.x_mm, pad.y_mm]

        def length(x):
            return x if full or x is None else round(x, 6)

        def point(coords):
            return None if coords is None else [length(x) for x in coords]

        return [
            kind,
            item.index,
            item.net if kind not in ("keepout", "hull") else None,
            sorted(item.layers),
            list(item.shape.bounds) if full else _bounds(item.shape),
            item.owner,
            details.get("pad"),
            item.conductive if kind not in ("keepout", "hull") else None,
            point(xy),
            point(details.get("start_mm")),
            point(details.get("end_mm")),
            length(details.get("width_mm")),
            length(drill),
            length(details.get("pad_mm")),
            list(details["prohibit_types"]) if kind == "keepout" else None,
        ]

    def _groups(self, bounds, kinds, refs, nets, layer, needle):
        face = canonical_layer(layer, board=self.board).casefold() if layer else None
        if face and not any(name.casefold() == face for name in self.scene.layers):
            # An unknown layer cannot establish that a physical window is empty.
            raise ValueError("Unknown physical layer. Omit layer to inspect all feature layers.")
        key = (
            bounds,
            frozenset(kinds or FEATURE_KINDS),
            frozenset(refs),
            frozenset(nets),
            face,
            needle,
        )
        with self._lock:
            if self._cache is None or self._cache[0] != key:
                self._cache = key, self._select(*key)
            return self._cache[1]

    def _counts(self, groups):
        omitted = dict(self.scene.omitted)
        missing = len(self.board.components) - len(self.scene.refs)
        if missing:
            omitted["hull"] = missing
        return dict(
            feature_counts={kind: len(ids) for kind, ids in groups.items()},
            omitted_board_features=omitted,
        )

    def counts(self, bounds, layer):
        """Count the closed rectangle. Coverage may additionally clip to a board outline."""
        return self._counts(self._groups(bounds, (), (), (), layer, ""))

    def query(self, bounds, kinds, refs, nets, layer, needle, **paging):
        groups = self._groups(bounds, kinds, refs, nets, layer, needle)
        summary = self._counts(groups)
        if paging.get("projection") is None:
            paging["projection"] = DEFAULT_FEATURE_COLUMNS.split()
        cols = paging["projection"]
        keys_only = isinstance(cols, list) and all(name in _KEYS for name in cols)
        page = table_page(
            "features",
            " ".join(_KEYS) if keys_only else _COLUMNS,
            sum(summary["feature_counts"].values()),
            lambda i: self._row(groups, i, paging["full"], keys_only),
            **paging,
        )
        return {**summary, **page}
