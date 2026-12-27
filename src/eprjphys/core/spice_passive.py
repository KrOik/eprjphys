"""Bounded two-terminal SPICE subset. No simulator, file directives or Python evaluation."""

import ast
import math
import operator
import re
from dataclasses import dataclass

import numpy as np

_SCALE = dict(t=1e12, g=1e9, meg=1e6, k=1e3, m=0.001, u=1e-6, n=1e-9, p=1e-12, f=1e-15)
_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: math.pow,
}


def number(expr, params=None):
    params_low = {str(k).lower(): v for k, v in params.items()} if params else None

    def suffix(m):
        pfx = m[2] or ""
        rest = m[3] or ""
        pfx_low = pfx.lower()
        rest_low = rest.lower()
        # Distinguish unit "1F"/"0.5F"/"1farad" (Farads, scale=1) from SPICE femto ("1f", "100fF").
        is_farad = (pfx == "F" and not rest) or (pfx_low + rest_low).startswith("farad")
        scale = 1.0 if pfx_low == "f" and is_farad else _SCALE.get(pfx_low, 1)
        return str(float(m[1]) * scale)

    s = re.sub(
        r"(?<![\w.])((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(meg|[tgkmunpf])?([a-z]*)\b",
        suffix,
        str(expr).strip().strip("{}").replace("^", "**"),
        flags=re.I,
    )
    if len(s) > 512:
        raise ValueError("SPICE expression too long")

    def visit(n):
        if isinstance(n, ast.Constant) and type(n.value) in (float, int):
            return float(n.value)
        if isinstance(n, ast.Name) and params_low and n.id.lower() in params_low:
            return params_low[n.id.lower()]
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](visit(n.left), visit(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            return (-1 if isinstance(n.op, ast.USub) else 1) * visit(n.operand)
        raise ValueError(f"Invalid SPICE expression {expr!r}")

    try:
        val = visit(ast.parse(s, mode="eval").body)
    except (SyntaxError, ArithmeticError) as e:
        raise ValueError("Invalid passive expression") from e
    if not math.isfinite(val):
        raise ValueError("Nonfinite passive value")
    return val


@dataclass
class DiodeModel:
    is_a: float = 1e-14
    n: float = 1
    rs: float = 0
    bv: float = math.inf
    ibv: float = 0.001
    cjo: float = 0
    vj: float = 1
    m: float = 0.5
    fc: float = 0.5
    tt: float = 0

    def __post_init__(self):
        if (
            min(self.n, self.is_a, self.vj, self.ibv, self.bv) <= 0
            or min(self.rs, self.tt, self.cjo) < 0
            or not 0 <= self.fc < 1
        ):
            raise ValueError("Invalid diode parameters")

    def point(self, current_a, temp_c=25):
        vt = self.n * 8.617333262e-5 * (273.15 + temp_c)
        if current_a <= -self.is_a:
            if not math.isfinite(self.bv):
                raise ValueError("DISCONNECTED: reverse-biased diode")
            v = -self.bv - vt * math.log(-current_a / self.ibv)
            g = -current_a / vt
        else:
            v = vt * math.log1p(current_a / self.is_a)
            g = (current_a + self.is_a) / vt
        x = v / self.vj
        cj = self.cjo * (
            (1 - x) ** (-self.m)
            if x < self.fc
            else (1 - self.fc) ** (-self.m) * (1 + self.m * (x - self.fc) / (1 - self.fc))
        )
        return v + self.rs * current_a, self.rs + 1 / g, cj + self.tt * g

    def current(self, voltage_v, temp_c=25):
        vt = self.n * 8.617333262e-5 * (273.15 + temp_c)
        v = (
            min(voltage_v, vt * math.log1p(max(0, voltage_v) / max(self.rs * self.is_a, 1e-300)))
            if self.rs
            else voltage_v
        )
        for _ in range(100):
            a = self.is_a * math.exp(min(690, v / vt))
            b = self.ibv * math.exp(min(690, (-v - self.bv) / vt))
            i = a - self.is_a - b
            step = (v + self.rs * i - voltage_v) / (1 + self.rs * (a + b) / vt)
            if abs(step) < 1e-13:
                return i
            v -= step
        raise ValueError("Diode bias failed to converge")

    def impedance(self, f_hz, current_a=0, temp_c=25):
        _, r, c = self.point(current_a, temp_c)
        return self.rs + 1 / (1 / (r - self.rs) + 2j * np.pi * np.asarray(f_hz) * c)


@dataclass
class PassiveNetwork:
    branches: list
    models: dict

    def impedance(self, f_hz, current_a=0):
        f = np.atleast_1d(np.asarray(f_hz, float))
        if not np.all((f > 0) & np.isfinite(f)):
            raise ValueError("Need positive finite frequencies")
        nodes = {"p": 0}
        for _, a, b, *_ in self.branches:
            for node in (a, b):
                if node != "n":
                    nodes.setdefault(node, len(nodes))
        size = len(nodes) + len(self.branches)
        if size > 512 or not self.branches:
            raise ValueError("Empty or oversized passive network")
        out = []
        for start in range(0, len(f), max(1, 500000 // size**2)):
            freq = f[start : start + max(1, 500000 // size**2)]
            s = 2j * np.pi * freq
            matrix = np.zeros((len(s), size, size), complex)
            for j, (kind, a, b, val, attrs) in enumerate(self.branches, len(nodes)):
                for node, sign in ((a, 1), (b, -1)):
                    if node != "n":
                        matrix[:, nodes[node], j] += sign
                        matrix[:, j, nodes[node]] += sign
                if kind == "d":
                    z = self.models[val].impedance(freq, current_a)
                elif kind == "c":
                    z = 1 / (s * val)
                elif kind == "l":
                    z = s * val
                else:
                    z = val
                z = z + attrs.get("rser", 0) + s * attrs.get("lser", 0)
                y = s * attrs.get("cpar", 0) + 1 / attrs.get("rpar", math.inf)
                matrix[:, j, j] = -z / (1 + z * y)
            rhs = np.zeros((len(s), size, 1))
            rhs[:, 0] = 1
            out.extend(np.linalg.solve(matrix, rhs)[:, 0, 0])
        return np.array(out)

    def fit(self, f_hz):
        z = self.impedance(f_hz)
        w = 2 * np.pi * np.asarray(f_hz)
        a = np.column_stack([w, -1 / w])
        scale = np.linalg.norm(a, axis=0)
        inductance, invc = np.linalg.lstsq(a / scale, z.imag, rcond=None)[0] / scale
        cap = 1 / invc if invc > 0 and invc / w.min() > 1e-10 * np.max(abs(z)) else None
        return dict(esr_ohm=float(z.real.mean()), esl_h=max(0.0, inductance), nominal_f=cap)


def parse_spice(text: str, subckt=None) -> PassiveNetwork:
    if len(text) > 1_000_000:
        raise ValueError("SPICE input too large")
    blocks = {}
    models = {}
    root = []
    block = root
    for line in re.sub(r"\r?\n[ \t]*\+", " ", text).splitlines():
        line = re.split(r"[;$]", line)[0].strip()
        if not line or line.startswith("*"):
            continue
        line = re.sub(r"\s*=\s*", "=", re.sub(r"params:", "", line, flags=re.I))
        line = re.sub(r"\{[^{}]*\}", lambda m: re.sub(r"\s", "", m[0]), line)
        if line[:7].lower() == ".model ":
            line = re.sub(r"[(),]", " ", line)
        words = line.split()
        op = words[0].lower()
        if op == ".subckt":
            sub_name = words[1].lower() if len(words) >= 2 else ""
            if block is not root or len(words) < 4 or sub_name in blocks:
                raise ValueError("Invalid subcircuit")
            block = []
            blocks[sub_name] = ([w.lower() for w in words[2:4]], words[4:], block)
        elif op == ".ends":
            block = root
        elif op == ".model" and len(words) >= 3 and words[2].lower() == "d":
            opts = {
                (k.lower() if k.lower() != "is" else "is_a"): number(v)
                for k, v in (x.split("=") for x in words[3:])
            }
            models[words[1].lower()] = DiodeModel(**opts)
        elif op == ".end":
            continue
        elif op == ".param" or op[0] in "rlcdxv":
            block.append(words)
        else:
            raise ValueError(f"Unsupported or unsafe SPICE directive/device {words[0]!r}")
    branches = []
    count = 0

    def params(opts, base):
        result = {}
        for item in opts:
            k, v = item.split("=")
            result[k.lower()] = number(v, base | result)
        return result

    def expand(body, scope, ports, prefix, depth):
        nonlocal count
        if depth > 16:
            raise ValueError("Recursive subcircuit")
        for row in body:
            count += 1
            if count > 2048:
                raise ValueError("Expansion limit exceeded")
            if row[0].lower() == ".param":
                scope.update(params(row[1:], scope))
                continue
            name, u, v, val, *extra = row
            name_low = name.lower()
            a, b = (ports.get(n.lower(), prefix + n.lower()) for n in (u, v))
            kind = name_low[0]
            attr = params(extra, scope)
            if kind == "x":
                pins, defaults, items = blocks[val.lower()]
                expand(
                    items,
                    scope | params(defaults, scope) | attr,
                    dict(zip(pins, (a, b), strict=True)),
                    prefix + name_low + "/",
                    depth + 1,
                )
                continue
            if (
                set(attr) - {"rser", "lser", "rpar", "cpar"}
                or min(attr.values(), default=0) < 0
                or attr.get("rpar") == 0
            ):
                raise ValueError("Invalid passive parasitics")
            if kind == "d":
                val_low = val.lower()
                if val_low not in models:
                    raise ValueError("Missing diode model")
                val = val_low
            else:
                val = number(val, scope)
                if val < 0 or (kind == "c" and not val) or (kind == "v" and val):
                    raise ValueError("Only passive RLC and zero-volt probes allowed")
            branches.append((kind, a, b, val, attr))

    if blocks:
        global_params = {}
        for row in root:
            if row[0].lower() == ".param":
                global_params.update(params(row[1:], global_params))
            else:
                raise ValueError("Unexpected top-level device")
        pins, defaults, body = blocks[subckt.lower() if subckt else next(iter(blocks))]
        expand(
            body,
            global_params | params(defaults, global_params),
            dict(zip(pins, ("p", "n"), strict=True)),
            "",
            0,
        )
    else:
        expand(root, {}, {"1": "p", "0": "n"}, "", 0)
    return PassiveNetwork(branches, models)
