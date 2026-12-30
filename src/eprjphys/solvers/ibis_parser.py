"""Full IBIS 7.2 `.ibs` parser for components, packages, pins, I-V, Ramp, and V-T tables."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

CornerName = Literal["typ", "min", "max"]
VALID_CORNERS: tuple[CornerName, ...] = ("typ", "min", "max")

_IBIS_SCALE: dict[str, float] = {
    "": 1.0,
    "T": 1e12,
    "G": 1e9,
    "M": 1e6,
    "k": 1e3,
    "K": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}

_NUMBER_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)\s*"
    r"([TGMkKmunpf])?(?:V|v|A|a|F|H|h|s|S|Hz|hz|ohms?|Ohms?|OHMS?|Ω)?$"
)

_KEYWORD_LINE_RE = re.compile(r"^\[([^\]]+)\](.*)$")

_CANONICAL_MODEL_TYPES: dict[str, str] = {
    "output": "Output",
    "i/o": "I/O",
    "3-state": "3-state",
    "open_drain": "Open_drain",
    "open_sink": "Open_drain",
    "open_source": "Open_source",
    "input": "Input",
    "terminator": "Terminator",
    "i/o_open_drain": "I/O_open_drain",
    "i/o_open_sink": "I/O_open_drain",
    "i/o_open_source": "I/O_open_source",
    "output_ecl": "Output_ECL",
    "input_ecl": "Input_ECL",
    "i/o_ecl": "I/O_ECL",
    "3-state_ecl": "3-state_ECL",
}


def parse_ibis_number(token: str) -> float:
    """Parse an IBIS numeric token with SI suffixes (T, G, M, k, m, u, n, p, f) and units."""
    clean = str(token).strip()
    if not clean:
        raise ValueError("Empty IBIS numeric token")
    m = _NUMBER_RE.fullmatch(clean)
    if not m:
        raise ValueError(f"Invalid IBIS numeric token: {token!r}")
    mantissa_str, suffix, _ = m.group(1), m.group(2) or "", None
    scale = _IBIS_SCALE[suffix]
    val = float(mantissa_str) * scale
    if not math.isfinite(val):
        raise ValueError(f"Non-finite IBIS numeric value: {token!r}")
    return val


def _is_na(token: str) -> bool:
    return token.strip().upper() == "NA"


@dataclass(frozen=True, slots=True)
class CornerTriple:
    """IBIS (typ, min, max) triple with explicit NA-to-typ fallback tracking."""

    typ: float
    min: float
    max: float
    min_fallback: bool = False
    max_fallback: bool = False

    def for_corner(self, corner: CornerName) -> float:
        if corner not in VALID_CORNERS:
            raise ValueError(f"Invalid IBIS corner {corner!r}; expected one of {VALID_CORNERS}")
        return float(getattr(self, corner))

    def has_fallback(self, corner: CornerName) -> bool:
        if corner == "min":
            return self.min_fallback
        if corner == "max":
            return self.max_fallback
        return False


def _parse_triple(
    tokens: list[str],
    context: str,
    fallbacks: list[str],
) -> CornerTriple:
    if len(tokens) != 3:
        raise ValueError(
            f"{context}: expected 3 columns (typ min max), got {len(tokens)}: {tokens}"
        )
    if _is_na(tokens[0]):
        raise ValueError(f"{context}: typ column cannot be NA")
    typ_val = parse_ibis_number(tokens[0])
    min_fb = _is_na(tokens[1])
    if min_fb:
        min_val = typ_val
        fallbacks.append(f"{context}:min->typ")
    else:
        min_val = parse_ibis_number(tokens[1])
    max_fb = _is_na(tokens[2])
    if max_fb:
        max_val = typ_val
        fallbacks.append(f"{context}:max->typ")
    else:
        max_val = parse_ibis_number(tokens[2])
    return CornerTriple(
        typ=typ_val,
        min=min_val,
        max=max_val,
        min_fallback=min_fb,
        max_fallback=max_fb,
    )


@dataclass(frozen=True, slots=True)
class IVTable:
    """IBIS I-V lookup table with strictly ascending voltage axis."""

    name: str
    voltages: tuple[float, ...]
    i_typ: tuple[float, ...]
    i_min: tuple[float, ...]
    i_max: tuple[float, ...]
    corner_fallbacks: tuple[str, ...] = ()

    def currents(self, corner: CornerName) -> tuple[float, ...]:
        if corner == "typ":
            return self.i_typ
        if corner == "min":
            return self.i_min
        if corner == "max":
            return self.i_max
        raise ValueError(f"Invalid IBIS corner {corner!r}")


@dataclass(frozen=True, slots=True)
class RampSpec:
    """IBIS [Ramp] 20%-80% transition dV/dt and load resistance."""

    dv_r_v: CornerTriple
    dt_r_s: CornerTriple
    dv_f_v: CornerTriple
    dt_f_s: CornerTriple
    r_load_ohm: float = 50.0
    corner_fallbacks: tuple[str, ...] = ()

    def slew_rate_v_per_s(self, corner: CornerName, edge: Literal["rising", "falling"]) -> float:
        dv = self.dv_r_v.for_corner(corner) if edge == "rising" else self.dv_f_v.for_corner(corner)
        dt = self.dt_r_s.for_corner(corner) if edge == "rising" else self.dt_f_s.for_corner(corner)
        return dv / dt if dt > 0.0 else math.inf

    def dv_v(self, corner: CornerName, edge: Literal["rising", "falling"]) -> float:
        return (
            self.dv_r_v.for_corner(corner) if edge == "rising" else self.dv_f_v.for_corner(corner)
        )

    def dt_s(self, corner: CornerName, edge: Literal["rising", "falling"]) -> float:
        return (
            self.dt_r_s.for_corner(corner) if edge == "rising" else self.dt_f_s.for_corner(corner)
        )


@dataclass(frozen=True, slots=True)
class WaveformTable:
    """IBIS [Rising Waveform] or [Falling Waveform] V-T table."""

    kind: Literal["rising", "falling"]
    r_fixture_ohm: float
    v_fixture: CornerTriple
    times_s: tuple[float, ...]
    v_typ: tuple[float, ...]
    v_min: tuple[float, ...]
    v_max: tuple[float, ...]
    c_fixture_f: float = 0.0
    l_fixture_h: float = 0.0
    r_dut_ohm: float = 0.0
    l_dut_h: float = 0.0
    c_dut_f: float = 0.0
    corner_fallbacks: tuple[str, ...] = ()

    def voltages(self, corner: CornerName) -> tuple[float, ...]:
        if corner == "typ":
            return self.v_typ
        if corner == "min":
            return self.v_min
        if corner == "max":
            return self.v_max
        raise ValueError(f"Invalid IBIS corner {corner!r}")


@dataclass(frozen=True, slots=True)
class PinEntry:
    """IBIS [Pin] mapping entry with optional per-pin R/L/C overrides."""

    pin: str
    signal_name: str
    model_name: str
    r_pin_ohm: float | None = None
    l_pin_h: float | None = None
    c_pin_f: float | None = None


@dataclass(frozen=True, slots=True)
class PackageSpec:
    """IBIS [Package] lumped R_pkg, L_pkg, C_pkg typ/min/max triples."""

    r_pkg: CornerTriple
    l_pkg: CornerTriple
    c_pkg: CornerTriple
    corner_fallbacks: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ComponentSpec:
    """IBIS [Component] definition."""

    name: str
    manufacturer: str | None = None
    package: PackageSpec | None = None
    pins: dict[str, PinEntry] = field(default_factory=dict)
    pins_by_signal: dict[str, tuple[PinEntry, ...]] = field(default_factory=dict)
    corner_fallbacks: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelSelectorSpec:
    """IBIS [Model Selector] mapping selector name to candidate models."""

    name: str
    entries: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class IbisModelSpec:
    """Complete parsed IBIS [Model] specification."""

    name: str
    model_type: str
    polarity: str = "Non-Inverting"
    enable: str = "Active-High"
    vinl_v: float | None = None
    vinh_v: float | None = None
    vmeas_v: float | None = None
    cref_f: float | None = None
    rref_ohm: float | None = None
    vref_v: float | None = None
    c_comp: CornerTriple | None = None
    temperature_range_c: CornerTriple | None = None
    voltage_range: CornerTriple | None = None
    pullup_ref: CornerTriple | None = None
    pulldown_ref: CornerTriple | None = None
    power_clamp_ref: CornerTriple | None = None
    gnd_clamp_ref: CornerTriple | None = None
    pullup: IVTable | None = None
    pulldown: IVTable | None = None
    power_clamp: IVTable | None = None
    gnd_clamp: IVTable | None = None
    ramp: RampSpec | None = None
    rising_waveforms: tuple[WaveformTable, ...] = ()
    falling_waveforms: tuple[WaveformTable, ...] = ()
    corner_fallbacks: tuple[str, ...] = ()

    def reference_voltage(
        self,
        table_key: Literal["[Pullup]", "[Pulldown]", "[POWER Clamp]", "[GND Clamp]"],
        corner: CornerName,
    ) -> float:
        """Resolve IBIS 7.2 reference voltage for a given table and corner."""
        if table_key == "[Pullup]":
            triple = self.pullup_ref or self.voltage_range
            if triple is None:
                raise ValueError(
                    f"Model {self.name!r} has no [Pullup Reference] or [Voltage Range]"
                )
            return triple.for_corner(corner)
        if table_key == "[Pulldown]":
            triple = self.pulldown_ref
            return 0.0 if triple is None else triple.for_corner(corner)
        if table_key == "[POWER Clamp]":
            triple = self.power_clamp_ref or self.pullup_ref or self.voltage_range
            if triple is None:
                raise ValueError(
                    f"Model {self.name!r} has no [POWER Clamp Reference], "
                    "[Pullup Reference], or [Voltage Range]"
                )
            return triple.for_corner(corner)
        if table_key == "[GND Clamp]":
            triple = self.gnd_clamp_ref or self.pulldown_ref
            return 0.0 if triple is None else triple.for_corner(corner)
        raise ValueError(f"Unknown IBIS I-V table key: {table_key!r}")

    def effective_c_comp_f(self, corner: CornerName) -> float | None:
        return None if self.c_comp is None else self.c_comp.for_corner(corner)

    def fallbacks_for_corner(self, corner: CornerName) -> tuple[str, ...]:
        if corner == "typ":
            return ()
        tag = f":{corner}->typ"
        return tuple(w for w in self.corner_fallbacks if tag in w)


@dataclass(frozen=True, slots=True)
class IbisDocument:
    """Top-level parsed IBIS 7.2 `.ibs` document."""

    ibis_ver: str
    file_name: str | None = None
    file_rev: str | None = None
    components: dict[str, ComponentSpec] = field(default_factory=dict)
    model_selectors: dict[str, ModelSelectorSpec] = field(default_factory=dict)
    models: dict[str, IbisModelSpec] = field(default_factory=dict)
    corner_fallbacks: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def resolve_model(
        self,
        model_name: str | None = None,
        *,
        component_name: str | None = None,
        pin_name: str | None = None,
        signal_name: str | None = None,
    ) -> tuple[IbisModelSpec, ComponentSpec | None, PinEntry | None, tuple[str, ...]]:
        """Resolve an IbisModelSpec (including [Model Selector] and [Pin] lookup)."""
        notes: list[str] = []
        comp: ComponentSpec | None = None
        pin_entry: PinEntry | None = None

        if component_name is not None:
            if component_name not in self.components:
                raise ValueError(f"Component {component_name!r} not found in IBIS file")
            comp = self.components[component_name]
        elif len(self.components) == 1:
            comp = next(iter(self.components.values()))

        target_model_name = model_name
        if comp is not None:
            if pin_name is not None:
                if pin_name not in comp.pins:
                    raise ValueError(f"Pin {pin_name!r} not found on component {comp.name!r}")
                pin_entry = comp.pins[pin_name]
                if target_model_name is None:
                    target_model_name = pin_entry.model_name
            elif signal_name is not None and signal_name in comp.pins_by_signal:
                matches = comp.pins_by_signal[signal_name]
                pin_entry = matches[0]
                if len(matches) > 1:
                    notes.append(
                        f"signal_{signal_name}_matched_multiple_pins:using_{pin_entry.pin}"
                    )
                if target_model_name is None:
                    target_model_name = pin_entry.model_name

        if target_model_name is None:
            if len(self.models) == 1:
                target_model_name = next(iter(self.models))
            else:
                raise ValueError(
                    f"Ambiguous IBIS model selection ({len(self.models)} models present); "
                    "specify model_name"
                )

        if target_model_name in self.model_selectors:
            sel = self.model_selectors[target_model_name]
            if not sel.entries:
                raise ValueError(f"[Model Selector] {target_model_name!r} has no entries")
            chosen = sel.entries[0][0]
            if len(sel.entries) > 1:
                notes.append(
                    f"model_selector:{target_model_name}->selected_first:{chosen}"
                )
            target_model_name = chosen

        if target_model_name not in self.models:
            raise ValueError(f"IBIS model {target_model_name!r} not found")

        return self.models[target_model_name], comp, pin_entry, tuple(notes)


def _strip_comments_and_split(text: str) -> list[tuple[int, str]]:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Expected non-empty IBIS text")
    comment_char = "|"
    out: list[tuple[int, str]] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped:
            continue
        m_cc = re.match(r"^\[Comment\s+Char\]\s+(\S)", stripped, re.IGNORECASE)
        if m_cc:
            comment_char = m_cc.group(1)
            continue
        code = raw.split(comment_char, 1)[0].strip()
        if code:
            out.append((lineno, code))
    return out


def _split_subparam(line: str) -> tuple[str, str]:
    if "=" in line:
        name, val = line.split("=", 1)
        return name.strip(), val.strip()
    parts = line.split(None, 1)
    return parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")


def _parse_iv_table(
    name: str,
    rows: list[tuple[int, str]],
    fallbacks: list[str],
) -> IVTable:
    if len(rows) < 2:
        raise ValueError(f"{name}: expected at least 2 I-V table rows, got {len(rows)}")
    vs: list[float] = []
    it: list[float] = []
    im: list[float] = []
    ix: list[float] = []
    min_na = 0
    max_na = 0
    for lineno, line in rows:
        cols = line.split()
        if len(cols) != 4:
            raise ValueError(
                f"{name} line {lineno}: expected 4 columns (V I_typ I_min I_max), got {cols}"
            )
        if _is_na(cols[0]) or _is_na(cols[1]):
            raise ValueError(f"{name} line {lineno}: voltage and I_typ cannot be NA")
        v_val = parse_ibis_number(cols[0])
        typ_i = parse_ibis_number(cols[1])
        if _is_na(cols[2]):
            min_i = typ_i
            min_na += 1
        else:
            min_i = parse_ibis_number(cols[2])
        if _is_na(cols[3]):
            max_i = typ_i
            max_na += 1
        else:
            max_i = parse_ibis_number(cols[3])
        vs.append(v_val)
        it.append(typ_i)
        im.append(min_i)
        ix.append(max_i)

    # Check strict monotonicity (ascending or descending) and normalize to ascending.
    diffs = [b - a for a, b in zip(vs, vs[1:], strict=False)]
    if all(d > 1e-15 for d in diffs):
        pass
    elif all(d < -1e-15 for d in diffs):
        vs.reverse()
        it.reverse()
        im.reverse()
        ix.reverse()
    else:
        raise ValueError(f"{name}: voltage column must be strictly monotonic")

    table_fb: list[str] = []
    n_rows = len(vs)
    if min_na > 0:
        msg = f"{name}:min->typ ({min_na}/{n_rows} rows)"
        table_fb.append(msg)
        fallbacks.append(msg)
    if max_na > 0:
        msg = f"{name}:max->typ ({max_na}/{n_rows} rows)"
        table_fb.append(msg)
        fallbacks.append(msg)

    return IVTable(
        name=name,
        voltages=tuple(vs),
        i_typ=tuple(it),
        i_min=tuple(im),
        i_max=tuple(ix),
        corner_fallbacks=tuple(table_fb),
    )


def _parse_ramp_pair(token: str) -> tuple[float, float]:
    if "/" not in token:
        raise ValueError(f"[Ramp]: expected dV/dt format, got {token!r}")
    dv_tok, dt_tok = token.split("/", 1)
    dv = parse_ibis_number(dv_tok)
    dt = parse_ibis_number(dt_tok)
    if dv <= 0.0 or dt <= 0.0:
        raise ValueError(f"[Ramp]: dV and dt must be positive, got {token!r}")
    return dv, dt


def _parse_ramp(rows: list[tuple[int, str]], fallbacks: list[str]) -> RampSpec:
    dv_r: CornerTriple | None = None
    dt_r: CornerTriple | None = None
    dv_f: CornerTriple | None = None
    dt_f: CornerTriple | None = None
    r_load = 50.0
    ramp_fb: list[str] = []

    for lineno, line in rows:
        name, rest = _split_subparam(line)
        key = name.lower()
        if key in ("dv/dt_r", "dv/dt_f"):
            cols = rest.split()
            if len(cols) != 3 or _is_na(cols[0]):
                raise ValueError(f"[Ramp] line {lineno}: invalid {name} columns: {cols}")
            dv_t, dt_t = _parse_ramp_pair(cols[0])
            min_fb = _is_na(cols[1])
            if min_fb:
                dv_m, dt_m = dv_t, dt_t
                msg = f"[Ramp] {name}:min->typ"
                ramp_fb.append(msg)
                fallbacks.append(msg)
            else:
                dv_m, dt_m = _parse_ramp_pair(cols[1])
            max_fb = _is_na(cols[2])
            if max_fb:
                dv_x, dt_x = dv_t, dt_t
                msg = f"[Ramp] {name}:max->typ"
                ramp_fb.append(msg)
                fallbacks.append(msg)
            else:
                dv_x, dt_x = _parse_ramp_pair(cols[2])
            dv_triple = CornerTriple(dv_t, dv_m, dv_x, min_fb, max_fb)
            dt_triple = CornerTriple(dt_t, dt_m, dt_x, min_fb, max_fb)
            if key == "dv/dt_r":
                dv_r, dt_r = dv_triple, dt_triple
            else:
                dv_f, dt_f = dv_triple, dt_triple
        elif key == "r_load":
            r_load = parse_ibis_number(rest.split()[0])
            if r_load <= 0.0:
                raise ValueError(f"[Ramp] line {lineno}: R_load must be positive")

    if dv_r is None or dt_r is None or dv_f is None or dt_f is None:
        raise ValueError("[Ramp] requires both dV/dt_r and dV/dt_f")
    return RampSpec(
        dv_r_v=dv_r,
        dt_r_s=dt_r,
        dv_f_v=dv_f,
        dt_f_s=dt_f,
        r_load_ohm=r_load,
        corner_fallbacks=tuple(ramp_fb),
    )


def _parse_waveform(
    kind: Literal["rising", "falling"],
    rows: list[tuple[int, str]],
    fallbacks: list[str],
) -> WaveformTable:
    label = "[Rising Waveform]" if kind == "rising" else "[Falling Waveform]"
    r_fixture: float | None = None
    v_fixture_typ: float | None = None
    v_fixture_min: float | None = None
    v_fixture_max: float | None = None
    v_fix_min_fb = False
    v_fix_max_fb = False
    c_fixture = 0.0
    l_fixture = 0.0
    r_dut = 0.0
    l_dut = 0.0
    c_dut = 0.0

    times: list[float] = []
    vt: list[float] = []
    vm: list[float] = []
    vx: list[float] = []
    min_na = 0
    max_na = 0
    wf_fb: list[str] = []

    subparam_names = {
        "r_fixture",
        "v_fixture",
        "v_fixture_min",
        "v_fixture_max",
        "c_fixture",
        "l_fixture",
        "r_dut",
        "l_dut",
        "c_dut",
    }

    for lineno, line in rows:
        name, rest = _split_subparam(line)
        key = name.lower()
        if key in subparam_names:
            tok = rest.split()[0] if rest else ""
            if key == "r_fixture":
                r_fixture = parse_ibis_number(tok)
                if r_fixture <= 0.0:
                    raise ValueError(f"{label} line {lineno}: R_fixture must be > 0")
            elif key == "v_fixture":
                v_fixture_typ = parse_ibis_number(tok)
            elif key == "v_fixture_min":
                if _is_na(tok):
                    v_fix_min_fb = True
                else:
                    v_fixture_min = parse_ibis_number(tok)
            elif key == "v_fixture_max":
                if _is_na(tok):
                    v_fix_max_fb = True
                else:
                    v_fixture_max = parse_ibis_number(tok)
            elif key == "c_fixture":
                c_fixture = 0.0 if _is_na(tok) else parse_ibis_number(tok)
            elif key == "l_fixture":
                l_fixture = 0.0 if _is_na(tok) else parse_ibis_number(tok)
            elif key == "r_dut":
                r_dut = 0.0 if _is_na(tok) else parse_ibis_number(tok)
            elif key == "l_dut":
                l_dut = 0.0 if _is_na(tok) else parse_ibis_number(tok)
            elif key == "c_dut":
                c_dut = 0.0 if _is_na(tok) else parse_ibis_number(tok)
            continue

        cols = line.split()
        if len(cols) != 4:
            raise ValueError(
                f"{label} line {lineno}: expected 4 columns (time V_typ V_min V_max), got {cols}"
            )
        if _is_na(cols[0]) or _is_na(cols[1]):
            raise ValueError(f"{label} line {lineno}: time and V_typ cannot be NA")
        t_val = parse_ibis_number(cols[0])
        if times and t_val <= times[-1]:
            raise ValueError(f"{label} line {lineno}: time axis must be strictly ascending")
        typ_v = parse_ibis_number(cols[1])
        if _is_na(cols[2]):
            min_v = typ_v
            min_na += 1
        else:
            min_v = parse_ibis_number(cols[2])
        if _is_na(cols[3]):
            max_v = typ_v
            max_na += 1
        else:
            max_v = parse_ibis_number(cols[3])
        times.append(t_val)
        vt.append(typ_v)
        vm.append(min_v)
        vx.append(max_v)

    if r_fixture is None or v_fixture_typ is None:
        raise ValueError(f"{label} requires R_fixture and V_fixture")
    if len(times) < 2:
        raise ValueError(f"{label} requires at least 2 waveform data rows")

    if v_fixture_min is None:
        v_fixture_min = v_fixture_typ
        if v_fix_min_fb:
            msg = f"{label} V_fixture:min->typ"
            wf_fb.append(msg)
            fallbacks.append(msg)
    if v_fixture_max is None:
        v_fixture_max = v_fixture_typ
        if v_fix_max_fb:
            msg = f"{label} V_fixture:max->typ"
            wf_fb.append(msg)
            fallbacks.append(msg)

    n_rows = len(times)
    if min_na > 0:
        msg = f"{label}:min->typ ({min_na}/{n_rows} rows)"
        wf_fb.append(msg)
        fallbacks.append(msg)
    if max_na > 0:
        msg = f"{label}:max->typ ({max_na}/{n_rows} rows)"
        wf_fb.append(msg)
        fallbacks.append(msg)

    return WaveformTable(
        kind=kind,
        r_fixture_ohm=r_fixture,
        v_fixture=CornerTriple(
            typ=v_fixture_typ,
            min=v_fixture_min,
            max=v_fixture_max,
            min_fallback=v_fix_min_fb,
            max_fallback=v_fix_max_fb,
        ),
        times_s=tuple(times),
        v_typ=tuple(vt),
        v_min=tuple(vm),
        v_max=tuple(vx),
        c_fixture_f=c_fixture,
        l_fixture_h=l_fixture,
        r_dut_ohm=r_dut,
        l_dut_h=l_dut,
        c_dut_f=c_dut,
        corner_fallbacks=tuple(wf_fb),
    )


def parse_ibis(text: str) -> IbisDocument:
    """Parse a full IBIS 7.2 `.ibs` document."""
    lines = _strip_comments_and_split(text)
    if not lines:
        raise ValueError("Empty IBIS document after comment stripping")

    # Group lines into sections by [Keyword].
    sections: list[tuple[str, str, int, list[tuple[int, str]]]] = []
    for lineno, line in lines:
        m = _KEYWORD_LINE_RE.match(line)
        if m:
            kw_raw = m.group(1).strip()
            kw_norm = " ".join(kw_raw.lower().split())
            arg = m.group(2).strip()
            sections.append((kw_norm, arg, lineno, []))
        else:
            if not sections:
                raise ValueError(f"Line {lineno}: data outside any [Keyword] section: {line!r}")
            sections[-1][3].append((lineno, line))

    ibis_ver: str | None = None
    file_name: str | None = None
    file_rev: str | None = None
    doc_fallbacks: list[str] = []
    doc_warnings: list[str] = []

    components: dict[str, ComponentSpec] = {}
    model_selectors: dict[str, ModelSelectorSpec] = {}
    models: dict[str, IbisModelSpec] = {}

    # Component builder state
    cur_comp_name: str | None = None
    cur_comp_mfg: str | None = None
    cur_comp_pkg: PackageSpec | None = None
    cur_comp_pins: dict[str, PinEntry] = {}
    cur_comp_fb: list[str] = []

    def _flush_component() -> None:
        nonlocal cur_comp_name, cur_comp_mfg, cur_comp_pkg, cur_comp_pins, cur_comp_fb
        if cur_comp_name is None:
            return
        by_sig: dict[str, list[PinEntry]] = {}
        for p in cur_comp_pins.values():
            by_sig.setdefault(p.signal_name, []).append(p)
        components[cur_comp_name] = ComponentSpec(
            name=cur_comp_name,
            manufacturer=cur_comp_mfg,
            package=cur_comp_pkg,
            pins=dict(cur_comp_pins),
            pins_by_signal={k: tuple(v) for k, v in by_sig.items()},
            corner_fallbacks=tuple(cur_comp_fb),
        )
        cur_comp_name = None
        cur_comp_mfg = None
        cur_comp_pkg = None
        cur_comp_pins = {}
        cur_comp_fb = []

    # Model builder state
    cur_model: dict[str, object] | None = None

    def _flush_model() -> None:
        nonlocal cur_model
        if cur_model is None:
            return
        m_name = str(cur_model["name"])
        m_type = cur_model.get("model_type")
        if not isinstance(m_type, str) or not m_type:
            raise ValueError(f"[Model] {m_name!r} is missing Model_type")

        vr: CornerTriple | None = cur_model.get("voltage_range")  # type: ignore[assignment]
        pu_ref: CornerTriple | None = cur_model.get("pullup_ref")  # type: ignore[assignment]
        pd_ref: CornerTriple | None = cur_model.get("pulldown_ref")  # type: ignore[assignment]
        pc_ref: CornerTriple | None = cur_model.get("power_clamp_ref")  # type: ignore[assignment]
        gc_ref: CornerTriple | None = cur_model.get("gnd_clamp_ref")  # type: ignore[assignment]

        pu: IVTable | None = cur_model.get("pullup")  # type: ignore[assignment]
        pd: IVTable | None = cur_model.get("pulldown")  # type: ignore[assignment]
        pc: IVTable | None = cur_model.get("power_clamp")  # type: ignore[assignment]
        gc: IVTable | None = cur_model.get("gnd_clamp")  # type: ignore[assignment]

        if m_type in ("Output", "I/O", "3-state"):
            if pu is None or pd is None:
                raise ValueError(f"[Model] {m_name!r} ({m_type}) requires [Pullup] and [Pulldown]")
        elif m_type == "Open_drain":
            if pd is None:
                raise ValueError(f"[Model] {m_name!r} (Open_drain) requires [Pulldown]")
        elif m_type == "Open_source":
            if pu is None:
                raise ValueError(f"[Model] {m_name!r} (Open_source) requires [Pullup]")
        elif m_type == "Input" and gc is None and pc is None:
            raise ValueError(
                f"[Model] {m_name!r} (Input) requires [GND Clamp] and/or [POWER Clamp]"
            )

        if (pu is not None or m_type in ("Output", "I/O", "3-state", "Open_source")) and (
            vr is None and pu_ref is None
        ):
            raise ValueError(
                f"[Model] {m_name!r} requires [Voltage Range] or [Pullup Reference]"
            )
        if pc is not None and vr is None and pu_ref is None and pc_ref is None:
            raise ValueError(
                f"[Model] {m_name!r} has [POWER Clamp] without supply reference or [Voltage Range]"
            )

        # Combine split C_comp_* if scalar C_comp is absent.
        c_comp: CornerTriple | None = cur_model.get("c_comp")  # type: ignore[assignment]
        split_keys = ("c_comp_pullup", "c_comp_pulldown", "c_comp_power_clamp", "c_comp_gnd_clamp")
        split_vals = [cur_model[k] for k in split_keys if k in cur_model]
        if c_comp is None and split_vals:
            c_comp = CornerTriple(
                typ=sum(x.typ for x in split_vals),  # type: ignore[union-attr]
                min=sum(x.min for x in split_vals),  # type: ignore[union-attr]
                max=sum(x.max for x in split_vals),  # type: ignore[union-attr]
                min_fallback=any(x.min_fallback for x in split_vals),  # type: ignore[union-attr]
                max_fallback=any(x.max_fallback for x in split_vals),  # type: ignore[union-attr]
            )

        m_fb: list[str] = list(cur_model["fallbacks"])  # type: ignore[arg-type]
        models[m_name] = IbisModelSpec(
            name=m_name,
            model_type=m_type,
            polarity=str(cur_model.get("polarity", "Non-Inverting")),
            enable=str(cur_model.get("enable", "Active-High")),
            vinl_v=cur_model.get("vinl_v"),  # type: ignore[arg-type]
            vinh_v=cur_model.get("vinh_v"),  # type: ignore[arg-type]
            vmeas_v=cur_model.get("vmeas_v"),  # type: ignore[arg-type]
            cref_f=cur_model.get("cref_f"),  # type: ignore[arg-type]
            rref_ohm=cur_model.get("rref_ohm"),  # type: ignore[arg-type]
            vref_v=cur_model.get("vref_v"),  # type: ignore[arg-type]
            c_comp=c_comp,
            temperature_range_c=cur_model.get("temperature_range_c"),  # type: ignore[arg-type]
            voltage_range=vr,
            pullup_ref=pu_ref,
            pulldown_ref=pd_ref,
            power_clamp_ref=pc_ref,
            gnd_clamp_ref=gc_ref,
            pullup=pu,
            pulldown=pd,
            power_clamp=pc,
            gnd_clamp=gc,
            ramp=cur_model.get("ramp"),  # type: ignore[arg-type]
            rising_waveforms=tuple(cur_model["rising_waveforms"]),  # type: ignore[arg-type]
            falling_waveforms=tuple(cur_model["falling_waveforms"]),  # type: ignore[arg-type]
            corner_fallbacks=tuple(m_fb),
        )
        cur_model = None

    for kw, arg, lineno, body in sections:
        if kw == "end":
            _flush_component()
            _flush_model()
            break
        if kw == "ibis ver":
            ibis_ver = arg or (body[0][1] if body else "")
            if not ibis_ver:
                raise ValueError(f"Line {lineno}: [IBIS Ver] missing version string")
            continue
        if kw == "file name":
            file_name = arg or (body[0][1] if body else None)
            continue
        if kw == "file rev":
            file_rev = arg or (body[0][1] if body else None)
            continue
        if kw in ("date", "source", "notes", "disclaimer", "copyright"):
            continue

        if kw == "component":
            _flush_model()
            _flush_component()
            if not arg:
                raise ValueError(f"Line {lineno}: [Component] missing component name")
            cur_comp_name = arg
            continue

        if kw == "manufacturer":
            if cur_comp_name is not None:
                cur_comp_mfg = arg or (body[0][1] if body else None)
            continue

        if kw == "package":
            if cur_comp_name is None:
                raise ValueError(f"Line {lineno}: [Package] outside [Component]")
            pkg_r = pkg_l = pkg_c = None
            for _b_lineno, b_line in body:
                pname, prest = _split_subparam(b_line)
                pkey = pname.lower()
                cols = prest.split()
                if pkey == "r_pkg":
                    pkg_r = _parse_triple(cols, "[Package] R_pkg", cur_comp_fb)
                elif pkey == "l_pkg":
                    pkg_l = _parse_triple(cols, "[Package] L_pkg", cur_comp_fb)
                elif pkey == "c_pkg":
                    pkg_c = _parse_triple(cols, "[Package] C_pkg", cur_comp_fb)
            if pkg_r is None or pkg_l is None or pkg_c is None:
                raise ValueError(f"Line {lineno}: [Package] must define R_pkg, L_pkg, and C_pkg")
            doc_fallbacks.extend(cur_comp_fb)
            cur_comp_pkg = PackageSpec(
                r_pkg=pkg_r,
                l_pkg=pkg_l,
                c_pkg=pkg_c,
                corner_fallbacks=tuple(cur_comp_fb),
            )
            continue

        if kw == "pin":
            if cur_comp_name is None:
                raise ValueError(f"Line {lineno}: [Pin] outside [Component]")
            for p_lineno, p_line in body:
                cols = p_line.split()
                # Skip optional header row if written on its own line.
                if (
                    len(cols) >= 3
                    and cols[0].lower() in ("pin", "pin_name")
                    and cols[1].lower() == "signal_name"
                ):
                    continue
                if len(cols) not in (3, 6):
                    raise ValueError(f"[Pin] line {p_lineno}: expected 3 or 6 columns, got {cols}")
                pin_id, sig_name, mod_name = cols[0], cols[1], cols[2]
                r_pin = l_pin = c_pin = None
                if len(cols) == 6:
                    r_pin = None if _is_na(cols[3]) else parse_ibis_number(cols[3])
                    l_pin = None if _is_na(cols[4]) else parse_ibis_number(cols[4])
                    c_pin = None if _is_na(cols[5]) else parse_ibis_number(cols[5])
                cur_comp_pins[pin_id] = PinEntry(
                    pin=pin_id,
                    signal_name=sig_name,
                    model_name=mod_name,
                    r_pin_ohm=r_pin,
                    l_pin_h=l_pin,
                    c_pin_f=c_pin,
                )
            continue

        if kw == "model selector":
            _flush_component()
            _flush_model()
            if not arg:
                raise ValueError(f"Line {lineno}: [Model Selector] missing selector name")
            entries: list[tuple[str, str]] = []
            for _s_lineno, s_line in body:
                parts = s_line.split(None, 1)
                if not parts:
                    continue
                entries.append((parts[0], parts[1].strip() if len(parts) > 1 else ""))
            if not entries:
                raise ValueError(f"Line {lineno}: [Model Selector] {arg!r} has no entries")
            model_selectors[arg] = ModelSelectorSpec(name=arg, entries=tuple(entries))
            continue

        if kw == "model":
            _flush_component()
            _flush_model()
            if not arg:
                raise ValueError(f"Line {lineno}: [Model] missing model name")
            cur_model = {
                "name": arg,
                "rising_waveforms": [],
                "falling_waveforms": [],
                "fallbacks": [],
            }
            for m_lineno, m_line in body:
                sname, srest = _split_subparam(m_line)
                skey = sname.lower()
                if skey == "model_type":
                    raw_mt = srest.split()[0] if srest else ""
                    canon = _CANONICAL_MODEL_TYPES.get(raw_mt.lower())
                    if canon is None:
                        raise ValueError(
                            f"[Model] {arg!r} line {m_lineno}: unsupported Model_type {raw_mt!r}"
                        )
                    cur_model["model_type"] = canon
                elif skey == "polarity":
                    cur_model["polarity"] = srest.split()[0]
                elif skey == "enable":
                    cur_model["enable"] = srest.split()[0]
                elif skey == "vinl":
                    cur_model["vinl_v"] = parse_ibis_number(srest.split()[0])
                elif skey == "vinh":
                    cur_model["vinh_v"] = parse_ibis_number(srest.split()[0])
                elif skey == "vmeas":
                    cur_model["vmeas_v"] = parse_ibis_number(srest.split()[0])
                elif skey == "cref":
                    cur_model["cref_f"] = parse_ibis_number(srest.split()[0])
                elif skey == "rref":
                    cur_model["rref_ohm"] = parse_ibis_number(srest.split()[0])
                elif skey == "vref":
                    cur_model["vref_v"] = parse_ibis_number(srest.split()[0])
                elif skey in (
                    "c_comp",
                    "c_comp_pullup",
                    "c_comp_pulldown",
                    "c_comp_power_clamp",
                    "c_comp_gnd_clamp",
                ):
                    m_fb: list[str] = cur_model["fallbacks"]  # type: ignore[assignment]
                    triple = _parse_triple(srest.split(), sname, m_fb)
                    for val in (triple.typ, triple.min, triple.max):
                        if val < 0.0:
                            raise ValueError(f"[Model] {arg!r}: {sname} must be >= 0, got {val}")
                    cur_model[skey] = triple
            continue

        # Model-scoped keywords
        if cur_model is not None:
            m_fb = cur_model["fallbacks"]  # type: ignore[assignment]

            def _inline_or_body_tokens(
                _arg: str = arg,
                _body: list[tuple[int, str]] = body,
            ) -> list[str]:
                if _arg:
                    return _arg.split()
                if _body:
                    return _body[0][1].split()
                return []

            if kw == "voltage range":
                vr = _parse_triple(_inline_or_body_tokens(), "[Voltage Range]", m_fb)
                if vr.typ <= 0.0 or vr.min <= 0.0 or vr.max <= 0.0:
                    raise ValueError(f"[Voltage Range] must be > 0, got {vr}")
                cur_model["voltage_range"] = vr
                continue
            if kw == "temperature range":
                cur_model["temperature_range_c"] = _parse_triple(
                    _inline_or_body_tokens(), "[Temperature Range]", m_fb
                )
                continue
            if kw == "pullup reference":
                cur_model["pullup_ref"] = _parse_triple(
                    _inline_or_body_tokens(), "[Pullup Reference]", m_fb
                )
                continue
            if kw == "pulldown reference":
                cur_model["pulldown_ref"] = _parse_triple(
                    _inline_or_body_tokens(), "[Pulldown Reference]", m_fb
                )
                continue
            if kw == "power clamp reference":
                cur_model["power_clamp_ref"] = _parse_triple(
                    _inline_or_body_tokens(), "[POWER Clamp Reference]", m_fb
                )
                continue
            if kw == "gnd clamp reference":
                cur_model["gnd_clamp_ref"] = _parse_triple(
                    _inline_or_body_tokens(), "[GND Clamp Reference]", m_fb
                )
                continue
            if kw == "pullup":
                if cur_model.get("pullup") is not None:
                    raise ValueError(f"[Model] {cur_model['name']!r}: duplicate [Pullup]")
                cur_model["pullup"] = _parse_iv_table("[Pullup]", body, m_fb)
                continue
            if kw == "pulldown":
                if cur_model.get("pulldown") is not None:
                    raise ValueError(f"[Model] {cur_model['name']!r}: duplicate [Pulldown]")
                cur_model["pulldown"] = _parse_iv_table("[Pulldown]", body, m_fb)
                continue
            if kw == "power clamp":
                if cur_model.get("power_clamp") is not None:
                    raise ValueError(f"[Model] {cur_model['name']!r}: duplicate [POWER Clamp]")
                cur_model["power_clamp"] = _parse_iv_table("[POWER Clamp]", body, m_fb)
                continue
            if kw == "gnd clamp":
                if cur_model.get("gnd_clamp") is not None:
                    raise ValueError(f"[Model] {cur_model['name']!r}: duplicate [GND Clamp]")
                cur_model["gnd_clamp"] = _parse_iv_table("[GND Clamp]", body, m_fb)
                continue
            if kw == "ramp":
                cur_model["ramp"] = _parse_ramp(body, m_fb)
                continue
            if kw == "rising waveform":
                wf = _parse_waveform("rising", body, m_fb)
                cur_model["rising_waveforms"].append(wf)  # type: ignore[union-attr]
                continue
            if kw == "falling waveform":
                wf = _parse_waveform("falling", body, m_fb)
                cur_model["falling_waveforms"].append(wf)  # type: ignore[union-attr]
                continue

        # Preserve forward compatibility for informational or non-DC keywords.
        doc_warnings.append(f"ignored_keyword:[{kw}]")

    _flush_component()
    _flush_model()

    for m in models.values():
        doc_fallbacks.extend(m.corner_fallbacks)

    if not models:
        raise ValueError("IBIS document contains no [Model] definitions")

    return IbisDocument(
        ibis_ver=ibis_ver or "7.2",
        file_name=file_name,
        file_rev=file_rev,
        components=components,
        model_selectors=model_selectors,
        models=models,
        corner_fallbacks=tuple(dict.fromkeys(doc_fallbacks)),
        warnings=tuple(dict.fromkeys(doc_warnings)),
    )


def parse_ibis_file(path: str | Path) -> IbisDocument:
    """Read and parse an IBIS `.ibs` file from disk."""
    return parse_ibis(Path(path).read_text(encoding="utf-8", errors="replace"))
