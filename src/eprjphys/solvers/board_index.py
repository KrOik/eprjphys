"""Indexed, paginated PCB directories. These rows describe the saved board only."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from functools import cached_property
from math import floor

from eprjphys.core.device_fields import display_field
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.core.pinout import natural_sort_key
from eprjphys.core.query_index import DEFAULT_PAGE_SIZE, PostingIndex, search_text, table_page

from .board_features import FEATURE_KINDS, BoardFeatures
from .pad_probes import MAX_PARTS, PadIndex, items, label, number

VIEWS = ("catalog", "pads", "nets", "tiles", "outline", "space", "features", "labels")


def _names(values, field):
    if values is None:
        return []
    names = items(values, field, MAX_PARTS)
    if any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError(f"{field} needs non-empty strings.")
    return names


def _window(bounds):
    if bounds is None:
        return None
    if not isinstance(bounds, list) or len(bounds) != 4:
        raise ValueError("bbox_mm needs [xmin, ymin, xmax, ymax].")
    x0, y0, x1, y1 = (number(x, "bbox_mm", -1e6, 1e6) for x in bounds)
    if x0 >= x1 or y0 >= y1:
        raise ValueError("bbox_mm must have positive area.")
    return x0, y0, x1, y1


def _window_positions(xs, positions, records, bounds):
    """X-sorted positions avoid scanning all lands for every small window."""
    x0, y0, x1, y1 = bounds
    left, right = bisect_left(xs, (x0,)), bisect_left(xs, (x1,))
    eligible = {i for _, i in xs[left:right] if y0 <= records[i].y_mm < y1}
    if isinstance(positions, range):
        return sorted(eligible)
    return [i for i in positions if i in eligible]


def _tile(v: float, pitch: float) -> int:
    """Compare against the same rounded edges a caller sends back, including negative XY."""
    i = floor(v / pitch)
    if v >= round((i + 1) * pitch, 9):
        return i + 1
    if v < round(i * pitch, 9):
        return i - 1
    return i


class BoardIndex:
    """Component anchors and land centers have separate spatial and electrical scopes."""

    def __init__(self, index: PadIndex):
        self.index = index
        board = index.board
        self.parts = sorted(board.components, key=lambda c: natural_sort_key(c.refdes))
        ref_sort_cache = {r: natural_sort_key(r) for r in {p.refdes for p in board.pads}}
        pin_sort_cache = {k: natural_sort_key(k) for k in {p.pin for p in board.pads}}
        self.pads = sorted(
            board.pads, key=lambda p: (ref_sort_cache[p.refdes], pin_sort_cache[p.pin])
        )
        physical = {id(p) for p in index.lands}
        self.physical = physical
        self.part_x = sorted((p.x_mm, i) for i, p in enumerate(self.parts))
        self.pad_x = sorted((p.x_mm, i) for i, p in enumerate(self.pads) if id(p) in physical)
        self.part_keys = PostingIndex(len(self.parts))
        self.pad_keys = PostingIndex(len(self.pads))
        self.part_text = []
        self.pad_text = []
        self._tiles = None
        part_nets = defaultdict(set)
        layer_fold_cache: dict[str, str] = {}
        for pos, pad in enumerate(self.pads):
            self.pad_keys.add("refs", pad.refdes, pos)
            l_fold = layer_fold_cache.get(pad.layer)
            if l_fold is None:
                l_fold = layer_fold_cache[pad.layer] = pad.layer.casefold()
            self.pad_keys.add("layer", l_fold, pos)
            self.pad_keys.add("nets", pad.net, pos)
            part_nets[pad.refdes].add(pad.net)
            self.pad_text.append((label(pad) + " " + pad.net).casefold())
        for pos, part in enumerate(self.parts):
            self.part_keys.add("refs", part.refdes, pos)
            l_fold = layer_fold_cache.get(part.layer)
            if l_fold is None:
                l_fold = layer_fold_cache[part.layer] = part.layer.casefold()
            self.part_keys.add("layer", l_fold, pos)
            for net in part_nets[part.refdes]:
                self.part_keys.add("nets", net, pos)
            self.part_text.append(
                " ".join((part.refdes, part.value, part.footprint_name, part.part_class)).casefold()
            )
        self.summary = dict(
            component_count=len(self.parts),
            physical_land_count=len(index.lands),
            excluded_pad_records=len(board.pads) - len(index.lands),
            ambiguous_ref_count=len(index.duplicates),
            warning_count=len(board.parse_warnings),
        )

    @cached_property
    def space(self):
        from .board_space import BoardSpace

        return BoardSpace(self.index)

    @cached_property
    def features(self):
        return BoardFeatures(self.index, self.space.scene)

    @cached_property
    def _label_x(self):
        return sorted((s.x_mm, i) for i, s in enumerate(self.index.board.silkscreen_texts))

    def _labels(self, bounds, layer, needle, **paging):
        # Keep source order and repeated strings. A label is data, never a part or net selector.
        texts = self.index.board.silkscreen_texts
        positions: range | list[int] = range(len(texts))
        if bounds:
            positions = _window_positions(self._label_x, positions, texts, bounds)
        if layer:
            face = layer.casefold()
            positions = [i for i in positions if texts[i].layer.casefold() == face]
        if needle:
            positions = [i for i in positions if needle in texts[i].text.casefold()]

        def row(i):
            s = texts[positions[i]]
            return [
                s.text,
                s.layer,
                round(s.x_mm, 6),
                round(s.y_mm, 6),
                round(s.angle_deg % 360, 6),
                s.origin,
                round(s.font_size_mm, 6),
            ]

        return table_page(
            "labels",
            "text layer x_mm y_mm angle_deg origin font_size_mm",
            len(positions),
            row,
            **paging,
        )

    def _part_row(self, c):
        ambiguous = c.refdes in self.index.duplicates
        n = None if ambiguous else len(self.index.by_ref.get(c.refdes, ()))
        status = "ambiguous" if ambiguous else ("ok" if n else "no_lands")
        return [
            c.refdes,
            display_field(c.value),
            display_field(c.footprint_name, c.footprint),
            c.layer,
            round(c.x_mm, 6),
            round(c.y_mm, 6),
            round(c.angle_deg % 360, 6),
            n,
            status,
            c.dnp,
        ]

    def _pad_row(self, p):
        name = label(p)
        resolved = id(p) in self.physical
        status = "ok"
        if not resolved:
            status = "unresolved"
        elif not p.is_conductive:
            status = "nonconductive"
        elif not p.pin or not p.refdes:
            status = "unresolved"
        elif self.index.raw_counts[name] > 1 or p.refdes in self.index.duplicates:
            status = "ambiguous"
        dimensions = (
            [round(x, 6) for x in (p.x_mm, p.y_mm, p.width_mm, p.height_mm, p.drill_mm)]
            if resolved
            else [None] * 5
        )
        return [name, p.net, p.layer, *dimensions, status]

    def _net_rows(self, positions):
        # Keep only counts after aggregation. A single plane can span many thousands
        # of pads, which are already held by the pad directory.
        groups = defaultdict(list)
        for i in positions:
            pad = self.pads[i]
            if not is_unassigned_net_name(pad.net):
                groups[pad.net].append(pad)
        return tuple(
            (
                net,
                len(group),
                len({p.refdes for p in group}),
                sum(id(p) not in self.physical for p in group),
            )
            for net, group in sorted(groups.items(), key=lambda item: natural_sort_key(item[0]))
        )

    @cached_property
    def _all_nets(self):
        return self._net_rows(range(len(self.pads)))

    @cached_property
    def _pad_positions(self):
        # Include duplicates and unresolved records rather than hiding ambiguous pins.
        rows = defaultdict(list)
        for i, pad in enumerate(self.pads):
            rows[label(pad)].append(i)
        return dict(rows)

    def _tile_rows(self, positions, pitch):
        # Only an unfiltered selection is a range. Retain a single pitch to bound
        # memory across arbitrary window, search and resolution changes.
        previous = self._tiles
        if isinstance(positions, range) and previous and previous[0] == pitch:
            return previous[1]
        cells = defaultdict(int)
        for i in positions:
            c = self.parts[i]
            cells[_tile(c.y_mm, pitch), _tile(c.x_mm, pitch)] += 1
        rows = tuple(
            (*(round(v * pitch, 9) for v in (x, y, x + 1, y + 1)), count)
            for (y, x), count in sorted(cells.items())
        )
        if isinstance(positions, range):
            self._tiles = (pitch, rows)
        return rows

    def query(
        self,
        *,
        view="catalog",
        columns=None,
        refs=None,
        pad_names=None,
        kinds=None,
        nets=None,
        layer=None,
        search=None,
        bbox_mm=None,
        include_feature_counts=False,
        tile_mm=None,
        offset=0,
        page_size=DEFAULT_PAGE_SIZE,
        full=False,
    ) -> dict:
        if view not in VIEWS:
            raise ValueError(f"view must be one of {VIEWS}.")
        if pad_names is not None and view != "pads":
            raise ValueError("pad_names requires view=pads.")
        if kinds is not None and view != "features":
            raise ValueError("kinds requires view=features.")
        if not isinstance(include_feature_counts, bool):
            raise ValueError("include_feature_counts must be a boolean.")
        if include_feature_counts and (view != "space" or bbox_mm is None):
            raise ValueError("include_feature_counts requires view=space and bbox_mm.")
        if tile_mm is not None and view != "tiles":
            raise ValueError("tile_mm is only valid for view=tiles.")
        if layer is not None and (not isinstance(layer, str) or not layer.strip()):
            raise ValueError("layer must be a non-empty string.")
        if type(page_size) is not int or not 1 <= page_size <= 200:
            raise ValueError("limit must be an integer from 1 to 200.")
        bounds = _window(bbox_mm)
        needle = search_text(search)
        paging = dict(offset=offset, limit=page_size, full=full, projection=columns)
        header = dict(evaluation_kind="saved_geometry", summary=self.summary.copy())
        if view == "labels":
            if refs is not None or nets is not None:
                raise ValueError("view=labels cannot be filtered by refs or nets.")
            return {**header, **self._labels(bounds, layer, needle, **paging)}
        if view == "features":
            if bounds is None:
                raise ValueError("view=features needs bbox_mm [xmin, ymin, xmax, ymax].")
            selected = _names(kinds, "kinds")
            if kinds is not None and (
                not selected
                or len(set(selected)) != len(selected)
                or not set(selected).issubset(FEATURE_KINDS)
            ):
                raise ValueError(f"Choose distinct kinds from {FEATURE_KINDS}.")
            owners, networks = _names(refs, "refs"), _names(nets, "nets")
            page = self.features.query(bounds, selected, owners, networks, layer, needle, **paging)
            return {**header, **page}
        if view in ("outline", "space"):
            if refs is not None or nets is not None or needle:
                raise ValueError(f"view={view} cannot be filtered by refs, nets or search.")
            if view == "outline":
                if layer or bounds:
                    raise ValueError("Outline returns complete rings. Omit layer and bbox_mm.")
                return {**header, **self.space.outline(**paging)}
            coverage = self.space.measure(bounds, layer, **paging)
            if include_feature_counts:
                header["feature_scope"] = "closed_bbox_xy"
                header.update(self.features.counts(bounds, layer))
            return {**header, **coverage}
        by_pad = view in ("pads", "nets")
        directory, records, text = (
            (self.pad_keys, self.pads, self.pad_text)
            if by_pad
            else (self.part_keys, self.parts, self.part_text)
        )
        parts = _names(refs, "refs")
        names = _names(pad_names, "pad_names")
        positions = directory.select(
            refs=[] if names else parts,
            nets=_names(nets, "nets"),
            layer=[layer.casefold()] if layer else [],
        )
        if names:
            # Query a small part and just the relevant pins of a large IC in one call.
            hits = {i for name in names for i in self._pad_positions.get(name, ())}
            if parts:
                hits.update(self.pad_keys.select(refs=parts))
            if not isinstance(positions, range):
                hits.intersection_update(positions)
            positions = sorted(hits)
            missing = [i for i, name in enumerate(names) if name not in self._pad_positions]
            if missing:
                header["missing_pad_indices"] = missing
        if bounds:
            xs = self.pad_x if by_pad else self.part_x
            positions = _window_positions(xs, positions, records, bounds)
        if needle:
            positions = [i for i in positions if needle in text[i]]
        if view == "catalog":
            page = table_page(
                view,
                "refdes value footprint layer x_mm y_mm angle_deg lands status dnp",
                len(positions),
                lambda i: self._part_row(records[positions[i]]),
                **paging,
            )
        elif view == "pads":
            page = table_page(
                view,
                "pad net layer x_mm y_mm width_mm height_mm drill_mm status",
                len(positions),
                lambda i: self._pad_row(records[positions[i]]),
                **paging,
            )
        elif view == "nets":
            rows = self._all_nets if isinstance(positions, range) else self._net_rows(positions)
            page = table_page(
                view, "net pads parts unresolved", len(rows), lambda i: list(rows[i]), **paging
            )
        else:
            pitch = number(10.0 if tile_mm is None else tile_mm, "tile_mm", 0.01, 1e5)
            rows = self._tile_rows(positions, pitch)
            page = table_page(
                view,
                "xmin_mm ymin_mm xmax_mm ymax_mm parts",
                len(rows),
                lambda i: list(rows[i]),
                **paging,
            )
        return {**header, **page}
