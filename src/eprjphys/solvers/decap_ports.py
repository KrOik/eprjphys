"""Conservative projection of a single capacitor onto multiple plane contacts."""

import math
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components


def contacts(cap, side):
    """Validate optional round-tripped extraction data; never infer a second ESL."""
    paths = (cap.mounting or {}).get(side, ())
    if not isinstance(paths, (list, tuple)) or not 1 <= len(paths) <= 4:
        return []
    result = []
    for path in paths:
        if not isinstance(path, dict):
            return []
        item = path.get("contact")
        w = path.get("current_fraction")
        if not isinstance(item, (list, tuple)) or len(item) != 3 or not isinstance(item[0], str):
            return []
        if not all(isinstance(v, (float, int)) and math.isfinite(v) for v in (item[1], item[2], w)):
            return []
        if not 0 <= w <= 1.00000001:
            return []
        if w > 1e-10:
            result.append((item, w))
    return result if math.isclose(sum(w for _, w in result), 1.0, abs_tol=1e-7) else []


def _map(cap, side, primary, labels, bind):
    n_labels = len(labels)
    result = defaultdict(float)
    for contact, weight in contacts(cap, side):
        index = bind(cap, contact)
        # Do not let a coarse mesh, disconnected fill, or lazily allocated ideal node
        # create a fictitious gradient or index outside the pre-sized label array.
        if (
            index is None
            or index < 0
            or index >= n_labels
            or primary < 0
            or primary >= n_labels
            or labels[index] != labels[primary]
        ):
            index = primary
        result[index] += weight
    if not result:
        return {primary: 1.0}
    total = sum(result.values())
    return {k: v / total for k, v in result.items()}


@dataclass
class DecapPorts:
    """Each row b is a signed, unit-normalized pair of distributed contacts.

    b b^T = sum_{i < j} -b_i b_j (e_i-e_j)(e_i-e_j)^T. Signed within-rail
    terms matter: simply splitting C into independent parallel branches would
    spuriously short the capacitor terminals at different locations.
    """

    u: np.ndarray
    v: np.ndarray
    owner: np.ndarray
    scale: np.ndarray
    incidence: csr_matrix

    @classmethod
    def build(cls, caps, du, dv, copper, planes, n, ground, power):
        n_gnd = len(copper.copper_coords)
        supply_nodes = n - n_gnd
        labels = np.arange(n)
        if any(len(contacts(cap, "power")) > 1 for cap in caps):
            u = np.r_[planes.h_u, planes.via_u] - n_gnd
            v = np.r_[planes.h_v, planes.via_v] - n_gnd
            graph = csr_matrix((np.ones(len(u), bool), (u, v)), shape=(supply_nodes, supply_nodes))
            labels[n_gnd:] = connected_components(graph, directed=False, return_labels=True)[1]
        rows, cols, values = [], [], []
        u, v, owner, scale = [], [], [], []
        n_plane_end = n_gnd + len(planes.coords)
        for k, (cap, i, j) in enumerate(zip(caps, du, dv, strict=True)):
            weights = _map(cap, "ground", i, copper.labels, ground)
            # Ideal supply-rail nodes (>= n_plane_end) are singletons; avoid re-querying
            # `power` on their secondary mounting contacts (which can mutate `ideal`).
            output = {j: 1.0} if j >= n_plane_end else _map(cap, "power", j, labels, power)
            weights.update({key: -w for key, w in output.items()})
            for node, w in weights.items():
                rows.append(k)
                cols.append(node)
                values.append(w)
            for a, b in combinations(weights, 2):
                u.append(a)
                v.append(b)
                owner.append(k)
                scale.append(-weights[a] * weights[b])
        incidence = csr_matrix((values, (rows, cols)), shape=(len(caps), n))
        return cls(
            np.asarray(u, int),
            np.asarray(v, int),
            np.asarray(owner, int),
            np.asarray(scale, float),
            incidence,
        )

    def admittances(self, y):
        return self.scale * y[self.owner]

    def edits(self, indices, changes):
        mapped = np.full(self.incidence.shape[0], -1, int)
        mapped[indices] = np.arange(len(indices))
        selected = mapped[self.owner] >= 0
        return (
            self.u[selected],
            self.v[selected],
            self.scale[selected] * changes[mapped[self.owner[selected]]],
        )
