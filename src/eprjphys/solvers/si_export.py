"""Physical port Touchstone and positive-element SPICE macromodel synthesis."""

import base64
import io
import math
import re
import zipfile

import numpy as np
from scipy.optimize import nnls

from eprjphys.core.touchstone import MIXED_ORDER
from eprjphys.core.watermark import (
    maybe_embed_zip_watermark,
    maybe_encode_payload_seal,
)

from .frequency_stage import frequency_stage
from .progressive_hooks import check_solver_cancelled, study_progress
from .si_chain import chain_abcd, radial_cells
from .si_channel import conversion_budget, db, lane_scattering, prbs7
from .si_line_rlgc import (
    MIX,
    abcd,
    cascade,
    djordjevic_sarkar,
    modal_network,
    scattering,
    series,
    series_shunt,
    shunt,
)


def touchstone(f, s, names, ref=50.0, version="2.0", metadata="", *, mixed=False, surface="cli"):
    """Touchstone 1.x / 2.0 full matrix. Only two-port order is column-major."""
    n = len(names)
    if (
        s.shape != (len(f), n, n)
        or not np.isfinite(ref)
        or ref <= 0
        or not np.isfinite(s).all()
        or not np.isfinite(f).all()
        or np.any(np.diff(f) <= 0)
        or version not in ("1.1", "2.0")
    ):
        raise ValueError("Invalid Touchstone arguments")
    if mixed:
        if n != 4 or version != "2.0":
            raise ValueError("Mixed mode requires a four-port Touchstone 2.0 network")
        s = MIX @ s @ MIX.T
    seal = maybe_encode_payload_seal(surface=surface)
    lines = [
        f"! EprjPhys {seal}" if seal else "! EprjPhys",
        "! " + " ".join(metadata.splitlines()),
    ]
    for i, name in enumerate(names, 1):
        lines.append(f"! Port[{i}] = {' '.join(name.splitlines())}")
    if version == "2.0":
        lines.append("[Version] 2.0")
    lines.append(f"# Hz S RI R {str(float(ref)).removesuffix('.0')}")
    if version == "2.0":
        lines.append(f"[Number of Ports] {n}")
        if n == 2:
            lines.append("[Two-Port Data Order] 21_12")
        lines.append(f"[Number of Frequencies] {len(f)}")
        if mixed:
            # These are the physical references. The differential and common
            # reference impedances are implicitly 2R and R/2 in Touchstone 2.0.
            lines.append("[Mixed-Mode Order] " + MIXED_ORDER)
        lines.append("[Network Data]")
    for freq, m in zip(f, s, strict=True):
        check_solver_cancelled()
        rows = [m.T.flatten()] if n == 2 else m
        prefix = f"{freq:.14g} "
        for row in rows:
            for i in range(0, len(row), 4):
                lines.append(
                    prefix + " ".join(f"{x.real:.14g} {x.imag:.14g}" for x in row[i : i + 4])
                )
                prefix = "  "
    if version == "2.0":
        lines.append("[End]")
    return "\n".join(lines) + "\n"


def _fit(f, target, n_poles=32):
    # Positive Foster relaxation weights. Series RL, dual shunt RC.
    n_poles = int(n_poles)
    if not 4 <= n_poles <= 256:
        raise ValueError("Pole count must be in 4..256")
    s = 2j * np.pi * f
    poles = 2 * np.pi * np.geomspace(min(1e4, f[1]), max(1e13, 10 * f[-1]), n_poles)
    a = np.column_stack([s[:, None] / (s[:, None] + poles), s])
    dc = target[0].real
    b = target - dc
    scale = np.maximum(abs(b), abs(b[-1]) * 1e-6)
    design = np.vstack(((a / scale[:, None]).real, (a / scale[:, None]).imag))
    norm = np.linalg.norm(design, axis=0)
    v = nnls(design / norm, np.r_[(b / scale).real, (b / scale).imag], maxiter=500)[0] / norm
    return dc, v[-1], [(r, p) for r, p in zip(v[:-1], poles, strict=True) if r > 1e-12]


def _line_model(f, line, density, n_poles=32):
    sample = np.r_[0.0, np.geomspace(min(1e4, f[1]), f[-1], 160)]
    z, y = series_shunt(sample, line)
    from .si_line_rlgc import C0, MU0

    speed = C0 / math.sqrt(line.eps_eff)
    ss = 2j * np.pi * sample
    lc = 0.85 * line.z0_ohm / speed
    cc = 0.6 / (line.z0_ohm * speed)
    r, inductance, rl = _fit(sample, z - ss * lc, n_poles=n_poles)
    inductance += lc
    pole = 2 * np.pi * max(80e9, line.z0_ohm / (2 * MU0 * line.h_mm * 1e-3))
    extra = (
        min(0.15 * line.eps_eff, max(0, line.er - line.eps_eff))
        / (speed * line.z0_ohm * line.eps_eff)
        if line.microstrip
        else 0
    )
    _, c, rc = _fit(
        sample,
        y - ss * cc - ss * extra / (1 + 0.02 * ss / pole + (ss / pole) ** 2),
        n_poles=n_poles,
    )
    c += cc
    length = line.length_mm * 0.001
    n = max(1, math.ceil(density * f[-1] * line.delay_s))
    dx = length / n
    s = 2j * np.pi * f
    series_z = (r + sum((v * s / (p + s) for v, p in rl), 0)) * dx
    shunt_y = sum((v * s / (p + s) for v, p in rc), 0) * dx
    shunt_y += s * extra * dx / (1 + 0.02 * s / pole + (s / pole) ** 2)
    if min(inductance, c) <= 0:
        raise ValueError("Fit lacks a lossless propagation term")
    delay = math.sqrt(inductance * c) * dx
    z0 = math.sqrt(inductance / c)
    co, si = np.cosh(s * delay / 2), np.sinh(s * delay / 2)
    half = abcd(co, z0 * si, si / z0, co)
    cell = half @ series(series_z / 2) @ shunt(shunt_y) @ series(series_z / 2) @ half
    return np.linalg.matrix_power(cell, n), (n, dx, delay, z0, r, rl, rc, extra, pole)


class _Circuit:
    def __init__(self, f, density, poles=32):
        self.f = f
        self.lines = []
        self.cells = []
        self.count = 0
        self.density = density
        self.poles = poles
        self.cache = {}
        self.fringe_fits = {}

    def node(self):
        self.count += 1
        return f"n{self.count}"

    def part(self, kind, a, b, value):
        self.lines.append(f"{kind}{len(self.lines) + 1} {a} {b} {value:.14g}")

    def line(self, p, a, b):
        if p not in self.cache:
            matrix, (n, dx, delay, z0, r, rl, rc, extra, resonance) = _line_model(
                self.f, p, self.density, n_poles=self.poles
            )
            name = f"cell{len(self.cache)}"
            self.cache[p] = matrix, n, name
            self.cells.extend(
                [
                    f".subckt {name} a b",
                    f"T1 a 0 i 0 Z0={z0:.14g} TD={delay / 2:.14g}",
                    f"T2 o 0 b 0 Z0={z0:.14g} TD={delay / 2:.14g}",
                ]
            )
            for port in ("i", "o"):
                self.cells.append(f"R{port} {port} {port}0 {r * dx / 2:.14g}")
                for j, (v, pole) in enumerate(rl):
                    nodes = f"{port}{j} {port}{j + 1}"
                    self.cells.extend(
                        [
                            f"R{port}{j} {nodes} {v * dx / 2:.14g}",
                            f"L{port}{j} {nodes} {v * dx / (2 * pole):.14g}",
                        ]
                    )
            if extra:
                self.cells.extend(
                    [
                        f"Rdisp i{len(rl)} a1 {0.02 / (resonance * extra * dx):.14g}",
                        f"Ldisp a1 a2 {1 / (resonance**2 * extra * dx):.14g}",
                        f"Cdisp a2 0 {extra * dx:.14g}",
                    ]
                )
            for j, (v, pole) in enumerate(rc):
                self.cells.extend(
                    [
                        f"Rsh{j} i{len(rl)} x{j} {1 / (v * dx):.14g}",
                        f"Csh{j} x{j} 0 {v * dx / pole:.14g}",
                    ]
                )
            self.cells.extend([f"Vlink i{len(rl)} o{len(rl)} 0", f".ends {name}"])
        m, n, name = self.cache[p]
        for j in range(n):
            out = b if j == n - 1 else self.node()
            self.lines.append(f"X{len(self.lines) + 1} {a} {out} {name}")
            a = out
        return m

    def fringe(self, a, cap, loss):
        # Fit a unit capacitance once per dielectric participation. Rebuild
        # the response from the emitted positive RC branches for the audit.
        if loss not in self.fringe_fits:
            freq = np.r_[0.0, np.geomspace(min(1e4, self.f[1]), self.f[-1], 160)]
            y = 2j * np.pi * freq * djordjevic_sarkar(freq, 1.0, loss)
            self.fringe_fits[loss] = _fit(freq, y, n_poles=self.poles)
        _, c, rc = self.fringe_fits[loss]
        s = 2j * np.pi * self.f
        admittance = s * (cap * c)
        if c:
            self.part("C", a, "0", cap * c)
        for conductance, pole in rc:
            node = self.node()
            self.part("R", a, node, 1 / (cap * conductance))
            self.part("C", node, "0", cap * conductance / pole)
            admittance += cap * conductance * s / (s + pole)
        return shunt(admittance)

    def chain(self, chain, a, b):
        result = np.broadcast_to(np.eye(2), (len(self.f), 2, 2))
        for kind, p in chain:
            out = self.node()
            if kind == "line":
                m = self.line(p, a, out)
            elif kind == "fringe":
                m = self.fringe(a, *p)
                out = a
            elif kind in ("tap", "stub"):
                branch = self.chain(p, a, out) if kind == "tap" else self.line(p, a, out)
                m = shunt(branch[:, 1, 0] / branch[:, 0, 0])
                out = a
            else:
                m = chain_abcd(self.f, [(kind, p)])
                if kind == "plate":
                    spec, height = p
                    prev = a
                    loss_tan = max(spec.stub_tan_delta, 0.015) if not spec.returns_mm else 0.0
                    for inductance, c in radial_cells(spec, height):
                        node = self.node()
                        self.part("L", prev, node, inductance)
                        if c:
                            self.part("C", node, out, c)
                            if loss_tan > 0:
                                # Shunt conductance matching midband cavity loss
                                g_cav = 2 * math.pi * 1e9 * c * loss_tan
                                if g_cav > 0:
                                    self.part("R", node, out, 1 / g_cav)
                        prev = node
                    if spec.returns_mm:
                        self.part("R", prev, out, 0.002 / len(spec.returns_mm))
                    else:
                        self.part("R", prev, out, 1e9)
                elif kind == "cap":
                    self.part("C", a, "0", p)
                    out = a
                else:
                    self.part({"res": "R", "ind": "L", "block": "C"}[kind], a, out, p)
            result = result @ m
            a = out
        self.part("V", a, b, 0)
        return result

    def transformer(self, side, nodes, basis):
        # V_modal = B V_phys and I_phys = B^T I_modal. Give every interface
        # a unique set of sense nodes, including intermediate modal changes.
        if basis is None:
            return nodes
        p, n = nodes
        ports = []
        for m, (a, b) in zip("dc", basis, strict=True):
            k = side + m
            self.lines.extend(
                [
                    f"E{k}1 t{k} 0 {p} 0 {a:.16g}",
                    f"E{k}2 {k} t{k} {n} 0 {b:.16g}",
                    f"V{k} {k} q{k} 0",
                    f"F{k}1 {p} 0 V{k} {a:.16g}",
                    f"F{k}2 {n} 0 V{k} {b:.16g}",
                ]
            )
            ports.append("q" + k)
        return ports

    def pair(self, sections, ref):
        left = ("pi", "ni")
        result = None
        for i, section in enumerate(sections):
            right = ("po", "no") if i == len(sections) - 1 else (self.node(), self.node())
            inputs = self.transformer(f"i{i}", left, section.basis)
            outputs = self.transformer(f"o{i}", right, section.basis)
            legs = [
                scattering(self.chain(chain, a, b), ref)
                for chain, a, b in zip(section.chains, inputs, outputs, strict=True)
            ]
            block = modal_network(*legs, basis=section.basis)
            result = block if result is None else cascade(result, block)
            left = right
        return result


def _compact(lane, f, reference, ref, density, poles=32):
    circuit = _Circuit(f, density, poles=poles)
    pair = len(lane.modes) == 2
    if pair:
        from .si_pair import PairSection

        sections = lane.sections or [PairSection(lane.modes, MIX[:2, :2])]
        m = circuit.pair(sections, ref)
        ports = "pi ni po no"
        if lane.sections is None and lane.skew_ps:
            node = "no" if lane.skew_ps > 0 else "po"
            ports = ports.replace(node, "tail")
            delay = abs(lane.skew_ps) * 1e-12
            circuit.lines.append(f"Tskew {node} 0 tail 0 Z0={ref} TD={delay:.14g}")
            phase = np.ones((len(f), 4), complex)
            phase[:, 3 if node == "no" else 2] = np.exp(-2j * np.pi * f * delay)
            m *= phase[:, :, None] * phase[:, None, :]
        actual, expected = (MIX @ m @ MIX.T)[:, 2, 0], (MIX @ reference @ MIX.T)[:, 2, 0]
    else:
        ports = "pi po"
        m = scattering(circuit.chain(lane.modes[0], "pi", "po"), ref)
        actual, expected = m[:, 1, 0], reference[:, 1, 0]
    error = float(np.max(abs(db(actual[1:]) - db(expected[1:]))))
    lib = "\n".join(
        [
            "* EprjPhys passive RL/RC loss cells",
            *circuit.cells,
            f".subckt lane {ports}",
            *circuit.lines,
            ".ends lane",
            "",
        ]
    )
    return lib, error


def compact_spice(lane, f, ref=50.0, *, poles=32, fidelity_budget_db=0.2):
    if not math.isfinite(fidelity_budget_db) or fidelity_budget_db <= 0:
        raise ValueError("fidelity_budget_db must be positive")
    exact = lane_scattering(f, lane, ref)
    best = None
    for density in (8, 16, 32, 64):
        lib, error = _compact(lane, f, exact, ref, density, poles=poles)
        if best is None or error < best[1]:
            best = lib, error
        if error < fidelity_budget_db:
            break
    return best


def _bench(pair, ref, fmax, profile, sim, ac):
    ui = 1e-9 / profile.rate_gbps
    tr = min(profile.rise_ps * 1e-12, ui * 0.8)
    bits = prbs7()
    rs_ohm = float(getattr(profile, "tx_ohm", ref))
    rl_ohm = float(getattr(profile, "rx_ohm", ref))
    rx_pf = float(getattr(profile, "rx_pf", 0.0))
    is_term = getattr(profile, "is_terminated_swing", rl_ohm <= 10.0 * rs_ohm)
    se_scale = 2.0 if is_term else 1.0
    lines = ["* EprjPhys differential" if pair else "* EprjPhys single ended", ".include lane.lib"]
    for side, sign in [("p", 1), ("n", -1)] if pair else [("p", 1)]:
        lines.extend([f"Rs{side} s{side} {side}i {rs_ohm:g}", f"Rl{side} {side}o 0 {rl_ohm:g}"])
        if rx_pf > 0:
            lines.append(f"Cl{side} {side}o 0 {rx_pf * 1e-12:.14g}")
        source = f"V{side} s{side} 0"
        if ac:
            ac_amp = 1 if pair else se_scale
            lines.append(f"{source} AC {ac_amp:g} {0 if sign == 1 else 180}")
        else:
            lines.append(source + " PWL(")
            v_init = sign * (bits[-1] - 0.5) * profile.swing_mv * 0.001 * (1 if pair else se_scale)
            lines.append(f"+ 0 {v_init:g}")
            for i, bit in enumerate(bits):
                v = sign * (bit - 0.5) * profile.swing_mv * 0.001 * (1 if pair else se_scale)
                lines.append(f"+ {i * ui + tr:.12g} {v:g} {(i + 1) * ui:.12g} {v:g}")
            lines.append("+ )")
    lines.append("Xlane pi ni po no lane" if pair else "Xlane pi po lane")
    lines.append(f".ac dec 40 1e4 {fmax:.12g}" if ac else f".tran {ui / 64:.12g} {127 * ui:.12g}")
    if sim in ("xyce", "ngspice"):
        measure = "V(po,no)" if pair else "V(po)"
        lines.append(f".print {'ac' if ac else 'tran'} {measure}")
    return "\n".join([*lines, ".end", ""])


def export_bus(
    lanes,
    profiles,
    f,
    metadata="",
    *,
    ref=50.0,
    version="2.0",
    connector_ends=(),
    surface="cli",
    poles=32,
    fidelity_budget_db=0.2,
):
    if not lanes:
        raise ValueError("No channels selected for export")
    n = sum(len(lane.nets) * 2 for lane in lanes)
    if n * n * len(f) > 8000000:
        raise ValueError("Reduce bus size or frequency points")
    data = np.zeros((len(f), n, n), complex)
    names = []
    archive = io.BytesIO()
    metrics = []
    libraries, instances = [], []
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
        for i, (lane, prof) in enumerate(zip(lanes, profiles, strict=True)):
            study_progress("study_solve", f"导出 {' / '.join(lane.nets)}", i, len(lanes))
            prefix = f"lane{i + 1}/"
            ports = [name + " " + end for end in ("in", "out") for name in lane.nets]
            m = len(ports)
            s = lane_scattering(f, lane, ref, connector_ends)
            data[:, len(names) : len(names) + m, len(names) : len(names) + m] = s
            names.extend(ports)
            output.writestr(
                prefix + f"channel.s{m}p",
                touchstone(f, s, ports, ref, version, metadata, surface=surface),
            )
            mixed = {}
            if m == 4:
                with frequency_stage("si_mixed_export", len(f)):
                    # A 1.x physical export remains 1.x. Its optional companion
                    # is always 2.0, the first version supporting mixed modes.
                    output.writestr(
                        prefix + "mixed.s4p",
                        touchstone(f, s, ports, ref, "2.0", metadata, mixed=True, surface=surface),
                    )
                    mixed["mixed_mode"] = conversion_budget(f, MIX @ s @ MIX.T, prof)
            lib, error = compact_spice(
                lane,
                f,
                ref,
                poles=poles,
                fidelity_budget_db=fidelity_budget_db,
            )
            output.writestr(prefix + "lane.lib", lib)
            if len(lanes) > 1:
                # Unique name scope for all cell subcircuits, preserving lane port order.
                libraries.append(re.sub(r"\b(lane|cell\d+)\b", rf"ch{i + 1}_\1", lib))
                nodes = " ".join(f"p{k + 1}" for k in range(len(names) - m, len(names)))
                instances.append(f"X{i + 1} {nodes} ch{i + 1}_lane")
            metrics.append(
                dict(
                    nets=lane.nets,
                    max_error_db=error,
                    within_budget=error < fidelity_budget_db,
                    fidelity_budget_db=float(fidelity_budget_db),
                    poles=int(poles),
                    spice_scope="board_only",
                    **mixed,
                    external_network_in_touchstone=bool(connector_ends),
                )
            )
            for simulator in ("ngspice", "ltspice", "xyce"):
                for ac in (True, False):
                    output.writestr(
                        prefix + simulator + ("_ac.cir" if ac else "_eye.cir"),
                        _bench(m == 4, ref, f[-1], prof, simulator, ac),
                    )
        if len(lanes) > 1:
            output.writestr(
                f"bus.s{n}p",
                touchstone(
                    f, data, names, ref, version, metadata + " independent lanes", surface=surface
                ),
            )
            ports = " ".join(f"p{k + 1}" for k in range(n))
            output.writestr(
                "bus.lib",
                "\n".join([*libraries, f".subckt bus {ports}", *instances, ".ends bus", ""]),
            )
        files = output.namelist()
    return dict(
        files=files,
        reference_impedance_ohm=float(ref),
        fidelity=metrics,
        zip_base64=base64.b64encode(
            maybe_embed_zip_watermark(
                archive.getvalue(), None, surface=surface, replace_seal_token=None
            )
        ).decode(),
        source="estimate",
        ports=names,
    )
