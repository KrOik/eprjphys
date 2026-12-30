"""Touchstone networks returned in physical single-ended port coordinates."""

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .watermark import maybe_encode_payload_seal

# Unit power waves. Reference impedances for D/C are 2R and R/2 respectively.
MIXED_ORDER = "D1,2 C1,2 D3,4 C3,4"
MIX = np.kron(np.eye(2), np.array([[1.0, -1], [1, 1]]) / np.sqrt(2))


@dataclass
class Touchstone:
    frequency_hz: np.ndarray
    z: np.ndarray
    names: list[str]

    def roles(self):
        def role(name):
            s = name.lower()
            if "short" in s or "gnd" in s or "vss" in s:
                return "short"
            if "die" in s or "bump" in s:
                return "die_probe"
            if "ball" in s or "pcb" in s or "bga" in s:
                return "pcb_balls"
            return "open"

        return [role(name) for name in self.names]

    def interpolate(self, f):
        return np.array(
            [np.interp(f, self.frequency_hz, y) for y in self.z.reshape(len(self.z), -1).T]
        ).T.reshape(len(f), len(self.names), -1)

    def die_impedance(self, f, board_z, roles=None):
        roles = roles or self.roles()
        if (
            len(roles) != len(self.names)
            or set(roles) - {"pcb_balls", "short", "open", "die_probe"}
            or roles.count("die_probe") != 1
            or "pcb_balls" not in roles
        ):
            raise ValueError("Specify one die_probe and at least one pcb_balls port")
        z = self.interpolate(f)
        die = roles.index("die_probe")
        balls = [i for i, r in enumerate(roles) if r == "pcb_balls"]
        loads = balls + [i for i, r in enumerate(roles) if r == "short"]
        m = z[:, loads][:, :, loads].copy()
        # One shared pad voltage gives a full rank-one termination, not independent loads.
        zb = np.asarray(board_z)
        if zb.shape not in ((len(f),), (len(f), len(balls), len(balls))):
            raise ValueError(
                "PCB termination must be a shared impedance or one matrix per frequency"
            )
        m[:, : len(balls), : len(balls)] += zb[:, None, None] if zb.ndim == 1 else zb
        amps = np.linalg.solve(m, z[:, loads, die, None])
        return z[:, die, die] - (z[:, die, :][:, loads][:, None, :] @ amps)[:, 0, 0]


def _mixed_basis(order, refs):
    """Read the declared mode permutation, port pairing and differential sign."""
    labels = re.sub(r"\s*,\s*", ",", order).upper().split()
    if len(refs) != 4 or len(labels) != 4:
        raise ValueError("Mixed-mode networks require four labels and four ports")
    basis = np.zeros((4, 4))
    for k, label in enumerate(labels):
        match = re.fullmatch(r"([DC])([1-4]),([1-4])", label)
        if not match:
            raise ValueError("Mixed-mode order requires paired D and C labels")
        a, b = int(match[2]) - 1, int(match[3]) - 1
        if a == b or refs[a] != refs[b]:
            raise ValueError("Mixed-mode pair requires distinct ports with equal references")
        basis[k, a] = 1
        basis[k, b] = -1 if match[1] == "D" else 1
    if not np.array_equal(basis @ basis.T, 2 * np.eye(4)):
        raise ValueError("Mixed-mode order must contain two complete orthogonal pairs")
    return basis / np.sqrt(2)


def parse_touchstone(text, ports=None, *, scattering_ref=None):
    unit, kind, fmt, ref = "ghz", "s", "ma", 50
    names = {}
    keywords = {}
    values = []
    mode = "network data"
    for raw in text.splitlines():
        line, _, comment = raw.partition("!")
        if match := re.search(r"port\s*\[(\d+)\]\s*=\s*(.+)", comment, re.I):
            names[int(match[1])] = match[2].strip()
        line = line.strip().lower()
        if not line:
            continue
        if line.startswith("#"):
            opts = line[1:].split()
            if "r" in opts:
                ref = float(opts[opts.index("r") + 1])
                opts = opts[: opts.index("r")]
            unit, kind, fmt = (opts + [unit, kind, fmt][len(opts) :])[:3]
        elif line.startswith("["):
            key, rest = line[1:].split("]", 1)
            if key in ("noise data", "end"):
                break
            keywords[key] = rest.strip()
            mode = key
        elif mode in ("reference", "mixed-mode order"):
            keywords[mode] += " " + line
        elif mode == "network data":
            values.extend(float(v) for v in line.split())
    n = int(keywords.get("number of ports", ports or max(names, default=1)))
    if not 1 <= n <= 256 or kind not in ("s", "z", "y") or fmt not in ("ri", "ma", "db"):
        raise ValueError("Unsupported network format")
    form = keywords.get("matrix format", "full")
    if form not in ("full", "upper", "lower"):
        raise ValueError("Invalid matrix format")
    indices = [
        (i, j)
        for i in range(n)
        for j in range(n)
        if form == "full" or (i >= j if form == "lower" else i <= j)
    ]
    if n == 2 and form == "full" and keywords.get("two-port data order", "21_12") == "21_12":
        indices[1], indices[2] = indices[2], indices[1]
    data = np.asarray(values).reshape(-1, 1 + 2 * len(indices))
    if (
        not len(data)
        or len(data) != int(keywords.get("number of frequencies", len(data)))
        or not np.isfinite(data).all()
    ):
        raise ValueError("Invalid network data length or nonfinite sample")
    f = data[:, 0] * {"hz": 1, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}[unit]
    if f[0] < 0 or np.any(np.diff(f) <= 0):
        raise ValueError("Frequencies must increase")
    a, b = data[:, 1::2], data[:, 2::2]
    v = (
        a + 1j * b
        if fmt == "ri"
        else (10 ** (a / 20) if fmt == "db" else a) * np.exp(1j * np.deg2rad(b))
    )
    z = np.zeros((len(f), n, n), complex)
    for k, (i, j) in enumerate(indices):
        z[:, i, j] = v[:, k]
        if form != "full":
            z[:, j, i] = v[:, k]
    refs = np.broadcast_to(np.array(keywords.get("reference", str(ref)).split(), float), (n,))
    if not np.isfinite(refs).all() or np.any(refs <= 0):
        raise ValueError("Nonpositive or nonfinite port reference")
    if scattering_ref is not None and not (np.isfinite(scattering_ref) and scattering_ref > 0):
        raise ValueError("Invalid scattering reference")
    if "mixed-mode order" in keywords:
        if kind != "s":
            raise ValueError("Mixed-mode import supports S parameters only")
        basis = _mixed_basis(keywords["mixed-mode order"], refs)
        z = basis.T @ z @ basis
    if scattering_ref is not None and kind == "s":
        # Transform waves directly: ideal throughs have no invertible Z matrix.
        if np.all(refs == scattering_ref):
            return f, z
        ratio = np.sqrt(refs / scattering_ref)
        a, b = (ratio + 1 / ratio) / 2, (ratio - 1 / ratio) / 2
        return f, np.linalg.solve(np.diag(a) + z * b, np.diag(b) + z * a)
    if kind == "s":
        eye = np.eye(n)
        z = np.linalg.solve(eye - z, eye + z) * np.sqrt(np.outer(refs, refs))
    elif kind == "y":
        z = np.linalg.inv(z)
    if kind != "s" and keywords.get("version", "1.0") == "1.0":
        z *= ref
    if scattering_ref is not None:
        identity = np.eye(n) * scattering_ref
        return f, np.linalg.solve(z + identity, z - identity)
    return Touchstone(f, z, [names.get(i, str(i)) for i in range(1, n + 1)])


def read_touchstone(path: Path):
    match = re.search(r"\.[syz](\d+)p$", path.name, re.I)
    return parse_touchstone(path.read_text(encoding="utf-8-sig"), int(match[1]) if match else None)


def write_touchstone(path: Path, network: Touchstone, kind="Z", ref=50.0):
    n = len(network.names)
    seal = maybe_encode_payload_seal(surface="cli")
    lines = [
        *([f"! {seal}"] if seal else []),
        "[Version] 2.0",
        f"# Hz {kind} RI R {ref:g}",
        f"[Number of Ports] {n}",
    ]
    if n == 2:
        lines.append("[Two-Port Data Order] 12_21")
    lines.extend([f"[Number of Frequencies] {len(network.z)}", "[Network Data]"])
    for i, name in enumerate(network.names, 1):
        lines.append(f"! Port[{i}] = {' '.join(name.splitlines())}")
    z = network.z
    if kind == "S":
        r = np.eye(n) * ref
        z = np.linalg.solve(z + r, z - r)
    elif kind == "Y":
        z = np.linalg.inv(z)
    for freq, row in zip(network.frequency_hz, z, strict=True):
        lines.append(f"{freq:.16g} " + " ".join(f"{v.real:.16g} {v.imag:.16g}" for v in row.flat))
    path.write_text("\n".join([*lines, "[End]", ""]), encoding="utf-8")


def write_one_port(path: Path, f_hz, z_ohm, ref=50.0):
    net = Touchstone(np.asarray(f_hz), np.asarray(z_ohm).reshape(-1, 1, 1), ["probe"])
    write_touchstone(path, net, "S" if path.suffix.lower() == ".s1p" else "Z", ref)
