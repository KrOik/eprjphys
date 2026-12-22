"""Deterministic cardinality-first search. No submodularity assumption for resonances."""

from __future__ import annotations

import math
from collections import Counter
from itertools import combinations, product

from eprjphys.patching.line_edits import fill_polygons, line_edits
from eprjphys.solvers.field_operator import RebuildRequiredError
from eprjphys.solvers.joint_impedance import mask_points


def validate_config(config):
    if not isinstance(config, dict) or not isinstance(config.get("budget"), dict):
        raise ValueError("Provide a joint budget with K, W and/or M.")
    names = {
        "budget",
        "targets",
        "weights",
        "ac",
        "pdn",
        "catalog",
        "candidates",
        "auto_limit",
        "via_source",
        "include_return_dc",
        "dx_mm",
        "temp_c",
        "gnd_net",
        "sink_currents",
        "sink_weights",
        "max_exact_sets",
        "swap_passes",
        "include_curves",
        "include_singleton_summary",
        "singleton_top_n",
    }
    if config.keys() - names:
        raise ValueError("Unknown joint study option.")
    if config.get("via_source", "field") not in ("field", "stitch", "hybrid"):
        raise ValueError("Use field, stitch or hybrid for via_source.")
    budget = config["budget"]
    if budget.keys() - set("KWM") or any(
        type(v) is not int or not 0 <= v <= 32 for v in budget.values()
    ):
        raise ValueError("Use nonnegative integer K, W, M (at most 32 each).")
    if sum(budget.values()) > 48:
        raise ValueError("The maximum joint batch size is 48.")
    for k, upper in (("max_exact_sets", 10000), ("swap_passes", 20), ("singleton_top_n", 64)):
        v = config.get(k, 0)
        if type(v) is not int or not 0 <= v <= upper:
            raise ValueError(f"Expected {k} between 0 and {upper}.")
    for k in ("include_curves", "include_return_dc", "include_singleton_summary"):
        if k in config and not isinstance(config[k], bool):
            raise ValueError(f"Expected a boolean for {k}.")
    for k in ("targets", "weights", "ac", "pdn", "candidates", "catalog"):
        if k in config and not isinstance(config[k], dict):
            raise ValueError(f"Provide an object for {k}.")
    targets = config.get("targets", {})
    for k, v in targets.items():
        if k == "drop_mv":
            if type(v) not in (int, float) or not 0 < v < math.inf:
                raise ValueError("drop_mv must be positive and finite.")
        elif k in {"pdn_mask", "loop_mask", "transfer_mask"}:
            mask_points(v)
        else:
            raise ValueError(f"Unknown joint target {k}.")
    weights = config.get("weights", {})
    for k, v in weights.items():
        if k not in {"dc", "loop", "transfer", "pdn", "antiresonance"} or (
            type(v) not in (int, float) or not 0 <= v <= 1e6
        ):
            raise ValueError("Expected finite, nonnegative DC/AC/PDN weights.")


def _metrics(row):
    out = {"dc": row["drop_mv"]}
    for name in ("loop", "transfer", "pdn"):
        if name in row:
            out[name] = row[name]["peak_ohm"]
    if "pdn" in row:
        peaks = row["pdn"]["local_peaks"]
        out["antiresonance"] = peaks[0]["ohm"] if peaks else 0.0
    return out


class Search:
    """Rank entire feasible sets, retaining only scalar summaries for rejected trials."""

    def __init__(self, fields, pool, config):
        self.fields = fields
        self.pool = pool
        self.items = pool.items
        self.budget = {s: config["budget"].get(s, 0) for s in "KWM"}
        self.targets = config.get("targets", {})
        self.weights = config.get("weights", {})
        self.exact_limit = config.get("max_exact_sets", 256)
        self.passes = config.get("swap_passes", 4)
        self.cache = {}
        self.singleton_top_n = (
            config.get("singleton_top_n", 16)
            if config.get("include_singleton_summary", True) else 0
        )
        self.singleton_rows = {}
        self.rejected = Counter()
        self.swap_count = 0
        self.exact = False
        self.base = fields.evaluate().summary()
        self.scale = {k: max(v, 1e-12) for k, v in _metrics(self.base).items()}
        if "pdn" in self.scale:
            self.scale["antiresonance"] = self.scale["pdn"]
        if self.weights.keys() - self.scale.keys():
            raise ValueError("A requested metric has no connected port or enabled study.")
        if not any(self.weights.get(k, 1) > 0 for k in self.scale):
            raise ValueError("Enable at least one objective weight.")
        self.cache[()] = self._score(self.base)

    def _score(self, row):
        ratios = {}
        for k, limit in self.targets.items():
            if k == "drop_mv":
                ratios[k] = row["drop_mv"] / limit
            else:
                ratios[k] = row[k.removesuffix("_mask")]["worst_ratio"]
        penalties = [max(0.0, r - 1) for r in ratios.values()]
        merit = sum(self.weights.get(k, 1.0) * v / self.scale[k] for k, v in _metrics(row).items())
        if not all(math.isfinite(x) for x in (*penalties, merit)):
            raise ValueError("Non-finite joint result.")
        return max(penalties, default=0.0), sum(penalties), merit

    def evaluate(self, selection, *, curves=False, sharing=False):
        group = [self.items[i] for i in selection]
        return self.fields.evaluate(
            [a.via for a in group if a.via],
            {},
            {a.patch.params["refdes"]: a.patch.params for a in group if a.slot == "M"},
            edits=tuple(edit for a in group if a.slot == "W" for edit in line_edits(a.patch)),
            polygons=tuple(poly for a in group if a.slot == "W" for poly in fill_polygons(a.patch)),
            curves=curves,
            sharing=sharing,
        )

    def legal(self, selection):
        if len(set(selection)) != len(selection):
            return False
        counts = Counter(self.items[i].slot for i in selection)
        return all(counts[k] <= v for k, v in self.budget.items()) and not any(
            self.pool.exclusions[i].intersection(selection) for i in selection
        )

    def score(self, selection):
        key = tuple(sorted(selection))
        if key not in self.cache:
            if not self.legal(key):
                return None
            try:
                # Preserve forward order for the bordered inverse even when memoizing by set.
                summary = self.evaluate(selection).summary()
                self.cache[key] = self._score(summary)
                if len(key) == 1 and self.singleton_top_n:
                    self.singleton_rows[key[0]] = summary
            except RebuildRequiredError as exc:
                self.rejected[str(exc)] += 1
                self.cache[key] = None
                if len(key) == 1 and self.singleton_top_n:
                    self.singleton_rows[key[0]] = str(exc)
        return self.cache[key]

    def key(self, selection):
        peak, total, merit = self.score(selection)
        # Once feasible, fewer changes beat all weight preferences.
        size = len(selection)
        return (
            peak,
            total,
            size if self.targets and peak == 0 else 0,
            round(merit, 12),
            size,
            tuple(sorted(selection)),
        )

    def best(self, choices):
        return min((s for s in choices if self.score(s) is not None), key=self.key, default=None)

    def _attained(self, s):
        return bool(self.targets) and self.score(s)[0] == 0.0

    def _alternatives(self, chosen):
        for i in range(len(self.items)):
            if i not in chosen:
                yield (*chosen, i)

    def _neighbors(self, current):
        yield from self._alternatives(current)
        for j in range(len(current)):
            rest = current[:j] + current[j + 1 :]
            yield rest
            yield from self._alternatives(rest)

    def _by_size(self):
        # Stratify by engineering budget; never enumerate the full power set first.
        groups = [[i for i, item in enumerate(self.items) if item.slot == s] for s in self.budget]
        counts = [
            range(min(len(g), k) + 1) for g, k in zip(groups, self.budget.values(), strict=True)
        ]
        for sizes in sorted(product(*counts), key=sum):
            if sum(sizes) < 2:
                continue
            for k in combinations(groups[0], sizes[0]):
                for w in combinations(groups[1], sizes[1]):
                    for m in combinations(groups[2], sizes[2]):
                        yield k + w + m

    def solve(self):
        if self._attained(()):
            self.exact = True
            return (), ()
        singles = sorted(
            (s for s in self._alternatives(()) if self.score(s) is not None), key=self.key
        )
        independent = ()
        for s in singles:
            proposed = independent + s
            if self.legal(proposed):
                independent = proposed
        if self.score(independent) is None:
            independent = None
        current = ()
        while not self._attained(current):
            trial = self.best(self._alternatives(current))
            if trial is None or self.key(trial) >= self.key(current):
                break
            current = trial
        # Keep the independent Top-K as an additional seed, not a sum of marginal gains.
        if independent is not None:
            current = min(current, independent, key=self.key)
        for _ in range(self.passes):
            trial = self.best(self._neighbors(current))
            if trial is None or self.key(trial) >= self.key(current):
                break
            current = trial
            self.swap_count += 1
        result = current
        # Certify small searches by cardinality. A non-improving singleton can be
        # part of the winning pair, especially when two resonances trade places.
        if self.exact_limit:
            tested = 0
            for choice in self._by_size():
                if self._attained(result) and len(choice) > len(result):
                    break
                if tested >= self.exact_limit:
                    break
                tested += 1
                if not self.legal(choice):
                    continue
                if self.score(choice) is not None and self.key(choice) < self.key(result):
                    result = choice
            else:
                self.exact = True
            if self._attained(result) and (
                len(result) <= 1 or (tested < self.exact_limit and not self.exact)
            ):
                self.exact = True
        # Reorder *within* the winner and re-solve the actual trajectory for attribution.
        order = ()
        while len(order) < len(result):
            partial = self.best((*order, i) for i in result if i not in order)
            if partial is None:
                raise RebuildRequiredError("No evaluable forward trajectory for the winning batch.")
            order = partial
        return order, independent
